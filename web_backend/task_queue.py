"""Single-process SQLite-backed multi-slot PDF scheduler and prescan coordinator."""
from __future__ import annotations

import fcntl
import shutil
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from .extraction import (
    cancel_queued_extractions,
    extraction_pending,
    shutdown_extraction_workers,
    wait_for_extractions,
)
from .logging_config import logger
from .metrics import (
    MODEL_CAPACITY,
    RUN_AVAILABLE_SLOTS,
    RUN_CAPACITY,
    RUN_DURATION,
    RUNS_QUEUED,
    RUNS_TOTAL,
)
from .model_settings import CONCURRENCY
from .orchestrator import (
    prescan_pdf_markers,
    process_pdf_run,
    shutdown_stage1_executor,
    stage1_pending,
    wait_for_stage1,
)
from .page1_layout import PIPELINE_STOPPING
from .store import ScanStore


class TaskQueue:
    def __init__(
        self,
        store: ScanStore,
        data_dir: Path,
        on_record: Callable[[str, str], None],
        *,
        max_concurrent_runs: int | None = None,
    ):
        self.store = store
        self.data_dir = data_dir
        self.on_record = on_record
        self.max_concurrent_runs = max(
            1,
            int(max_concurrent_runs if max_concurrent_runs is not None else CONCURRENCY.max_concurrent_runs),
        )
        self.wakeup = threading.Event()
        self.prescan_wakeup = threading.Event()
        self.stopping = threading.Event()
        self.lock_file = None
        self.thread: threading.Thread | None = None
        self._prescan_thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._active_lock = threading.Lock()
        self._active_runs: dict[str, tuple[int, Future[None]]] = {}

    @property
    def model_concurrency_limit(self) -> int:
        return self.max_concurrent_runs * 3

    def active_run_count(self) -> int:
        with self._active_lock:
            return len(self._active_runs)

    def available_slots(self) -> int:
        return max(0, self.max_concurrent_runs - self.active_run_count())

    def is_run_active(self, run_id: str) -> bool:
        with self._active_lock:
            return run_id in self._active_runs

    def notify_new_work(self) -> None:
        self.wakeup.set()
        self.prescan_wakeup.set()

    def _sync_slot_metrics(self) -> None:
        RUN_CAPACITY.set(self.max_concurrent_runs)
        MODEL_CAPACITY.set(self.model_concurrency_limit)
        RUN_AVAILABLE_SLOTS.set(self.available_slots())
        RUNS_QUEUED.set(self.store.queued_run_count())

    def start(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock_file = (self.data_dir / "scheduler.lock").open("a+")
        try:
            fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.lock_file.close()
            self.lock_file = None
            raise RuntimeError("已有 PDF 调度器运行；请使用单个后端进程") from exc

        self.stopping.clear()
        PIPELINE_STOPPING.clear()
        self.store.rebase_run_paths(self.data_dir)
        self.store.recover_interrupted_runs()
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_concurrent_runs,
            thread_name_prefix="pdf-worker",
        )
        self._sync_slot_metrics()
        self.thread = threading.Thread(target=self._run, name="pdf-scheduler", daemon=True)
        self.thread.start()
        self._prescan_thread = threading.Thread(target=self._run_prescan, name="pdf-prescan", daemon=True)
        self._prescan_thread.start()
        self.notify_new_work()
        logger.info(
            "PDF scheduler started",
            extra={
                "event": "scheduler_started",
                "max_concurrent_runs": self.max_concurrent_runs,
                "model_concurrency_limit": self.model_concurrency_limit,
            },
        )

    def stop(self) -> None:
        self.stopping.set()
        PIPELINE_STOPPING.set()
        self.wakeup.set()
        self.prescan_wakeup.set()

        if self.thread:
            self.thread.join(timeout=15)
        if self._prescan_thread:
            self._prescan_thread.join(timeout=10)
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None

        shutdown_stage1_executor()
        shutdown_extraction_workers(timeout=15.0)
        PIPELINE_STOPPING.clear()

        if self.thread and self.thread.is_alive():
            logger.error("Scheduler did not stop before timeout", extra={"event": "scheduler_shutdown_timeout"})
            return
        if self.lock_file:
            self.lock_file.close()
            self.lock_file = None

    def _run(self) -> None:
        owns_executor = False
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self.max_concurrent_runs,
                thread_name_prefix="pdf-worker",
            )
            owns_executor = True
        try:
            while not self.stopping.is_set():
                try:
                    self.wakeup.clear()
                    self._sync_slot_metrics()
                    while not self.stopping.is_set() and self.available_slots() > 0:
                        claimed = self.store.claim_next_queued_attempt(self.max_concurrent_runs)
                        if claimed is None:
                            break
                        run_id, attempt_id = claimed
                        self._dispatch_attempt(run_id, attempt_id)
                    self._sync_slot_metrics()
                    self.wakeup.wait(2.0)
                except Exception:
                    logger.exception("Scheduler coordinator error", extra={"event": "scheduler_error"})
                    self.wakeup.wait(1.0)
        finally:
            if owns_executor and self._executor is not None:
                self._executor.shutdown(wait=True, cancel_futures=True)
                self._executor = None

    def _dispatch_attempt(self, run_id: str, attempt_id: int) -> None:
        executor = self._executor
        if executor is None:
            self.store.finish_attempt(run_id, attempt_id, interrupted=True)
            return

        with self._active_lock:
            future = executor.submit(self._execute_run, run_id, attempt_id)
            self._active_runs[run_id] = (attempt_id, future)
        self._sync_slot_metrics()

        def on_done(done: Future[None]) -> None:
            with self._active_lock:
                current = self._active_runs.get(run_id)
                if current is not None and current[0] == attempt_id:
                    self._active_runs.pop(run_id, None)
            try:
                done.result()
            except Exception:
                logger.exception("PDF worker crashed unexpectedly", extra={"run_id": run_id})
            finally:
                self._sync_slot_metrics()
                self.wakeup.set()

        future.add_done_callback(on_done)

    def _safe_delete_run_dir(self, deleted_path: str) -> None:
        resolved = Path(deleted_path).resolve()
        if resolved.parent == (self.data_dir / "runs").resolve():
            shutil.rmtree(resolved, ignore_errors=True)

    def _schedule_deferred_deletion(self, run_id: str) -> None:
        """Delete run rows/files asynchronously once detached Stage 1 / extraction finish."""
        def cleanup() -> None:
            wait_for_stage1(run_id, timeout=60.0)
            wait_for_extractions(run_id, timeout=60.0)
            deleted = self.store.finalize_requested_deletion(run_id)
            if deleted:
                self._safe_delete_run_dir(deleted)

        threading.Thread(target=cleanup, name=f"delete-run-{run_id[:8]}", daemon=True).start()

    def _execute_run(self, run_id: str, attempt_id: int) -> None:
        started = time.perf_counter()
        failure: str | None = None
        try:
            try:
                process_pdf_run(self.store, run_id, self.on_record, attempt_id=attempt_id)
            except TypeError:
                process_pdf_run(self.store, run_id, self.on_record)
        except Exception as exc:
            logger.exception("PDF run failed", extra={"event": "run_failed", "run_id": run_id})
            failure = f"{type(exc).__name__}: {exc}"

        try:
            # 1) Wait for automatic field extractions belonging to this run.
            run = self.store.get_run(run_id)
            if failure is None and run and run["status"] == "extracting" and not self.stopping.is_set():
                while not self.stopping.is_set():
                    if self.store.cancellation_requested(run_id, attempt_id=attempt_id):
                        cancel_queued_extractions(run_id)
                        break
                    for record_id in self.store.unstarted_extractions(run_id):
                        if self.store.cancellation_requested(run_id, attempt_id=attempt_id):
                            break
                        self.on_record(run_id, record_id)
                    if self.store.pending_auto_extraction_count(run_id) == 0:
                        break
                    time.sleep(0.25)

            # 2) Do NOT block the PDF slot on Page 1 metadata: it finishes asynchronously
            # inside the K-bounded Stage 1 executor while the next queued PDF starts immediately.

            # 3) Atomically write final status and close the attempt record.
            final_status = self.store.finish_attempt(
                run_id,
                attempt_id,
                failure=failure,
                interrupted=self.stopping.is_set(),
            )
            while final_status is None and not self.stopping.is_set():
                # An automatic record arrived just before finish_attempt; drain it cleanly.
                if self.store.cancellation_requested(run_id, attempt_id=attempt_id):
                    cancel_queued_extractions(run_id)
                    final_status = self.store.finish_attempt(run_id, attempt_id)
                    break
                for record_id in self.store.unstarted_extractions(run_id):
                    self.on_record(run_id, record_id)
                time.sleep(0.25)
                final_status = self.store.finish_attempt(
                    run_id, attempt_id, failure=failure, interrupted=self.stopping.is_set(),
                )

            if final_status in {"completed", "partial_failed", "failed", "interrupted", "cancelled"}:
                outcome = (
                    "failed"
                    if final_status in {"failed", "partial_failed", "interrupted"}
                    else "cancelled"
                    if final_status == "cancelled"
                    else "success"
                )
                RUNS_TOTAL.labels(outcome).inc()
                RUN_DURATION.observe(time.perf_counter() - started)

            # 4) Execute deferred directory deletion only after all background work exits.
            if not self.stopping.is_set():
                current = self.store.get_run(run_id)
                if current and current.get("delete_when_done"):
                    cancel_queued_extractions(run_id)
                    if stage1_pending(run_id) > 0 or extraction_pending(run_id):
                        self._schedule_deferred_deletion(run_id)
                    else:
                        deleted = self.store.finalize_requested_deletion(run_id)
                        if deleted:
                            self._safe_delete_run_dir(deleted)
        except Exception:
            logger.exception("Run finalization error", extra={"event": "run_finalization_error", "run_id": run_id})
            self.store.finish_attempt(run_id, attempt_id, failure="后台收尾失败", interrupted=self.stopping.is_set())

    def _run_prescan(self) -> None:
        while not self.stopping.is_set():
            try:
                self.prescan_wakeup.clear()
                # Yield briefly so a queued PDF with a free execution slot is claimed first.
                if self.available_slots() > 0:
                    time.sleep(0.05)
                pending = self.store.queued_prescans()
                if not pending:
                    self.prescan_wakeup.wait(2.0)
                    continue
                for run_id, pdf_path, run_dir in pending:
                    if self.stopping.is_set():
                        break
                    # Only prescan runs that are actually waiting behind full slots.
                    if self.available_slots() > 0:
                        break
                    if self.store.cancellation_requested(run_id):
                        continue
                    prescan_pdf_markers(pdf_path, run_dir / "spire_markers.json", self.store, run_id)
            except Exception:
                logger.exception("Prescan worker error", extra={"event": "prescan_error"})
                self.prescan_wakeup.wait(1.0)

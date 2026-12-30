"""Single-process multi-slot PDF scheduler and prescan coordinator.

Coordinates both the central PostgreSQL shared store (authenticated users) and
the physically isolated local guest SQLite store under a single K-slot cap
(strictly <= K concurrent PDFs and <= 3K model calls).
"""
from __future__ import annotations

import fcntl
import inspect
import shutil
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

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
from .queue_estimator import queue_order_key
from .store import ScanStore


class TaskQueue:
    def __init__(
        self,
        store: ScanStore | None,
        data_dir: Path,
        on_record: Callable[..., None],
        *,
        max_concurrent_runs: int | None = None,
        guest_store: ScanStore | None = None,
        guest_runs_subdir: str = "guest_runs",
        guest_ttl_seconds: int = 86400,
    ):
        self.store = store
        self.guest_store = guest_store if guest_store is not store else None
        self.guest_runs_subdir = guest_runs_subdir
        self.guest_ttl_seconds = max(300, int(guest_ttl_seconds))
        self.data_dir = data_dir
        self.on_record = on_record
        try:
            self._on_record_accepts_store = len(inspect.signature(on_record).parameters) >= 3
        except (TypeError, ValueError):
            self._on_record_accepts_store = False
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
        self._active_runs: dict[str, tuple[int, Future[None], ScanStore]] = {}
        self._last_cleanup_tick = 0.0

    def _stores(self) -> list[tuple[ScanStore, str]]:
        pairs: list[tuple[ScanStore, str]] = []
        if self.store is not None:
            pairs.append((self.store, "runs"))
        if self.guest_store is not None:
            pairs.append((self.guest_store, self.guest_runs_subdir))
        return pairs

    def _invoke_on_record(self, target_store: ScanStore, run_id: str, record_id: str) -> None:
        if self._on_record_accepts_store:
            self.on_record(target_store, run_id, record_id)
        else:
            self.on_record(run_id, record_id)

    @property
    def model_concurrency_limit(self) -> int:
        return self.max_concurrent_runs * 3

    def active_run_count(self) -> int:
        with self._active_lock:
            return len(self._active_runs)

    def _active_count_for_store(self, target_store: ScanStore) -> int:
        with self._active_lock:
            return sum(1 for _, _, st in self._active_runs.values() if st is target_store)

    def available_slots(self) -> int:
        return max(0, self.max_concurrent_runs - self.active_run_count())

    def is_run_active(self, run_id: str) -> bool:
        with self._active_lock:
            return run_id in self._active_runs

    def queued_run_count(self) -> int:
        return sum(st.queued_run_count() for st, _ in self._stores())

    def notify_new_work(self) -> None:
        self.wakeup.set()
        self.prescan_wakeup.set()

    def _sync_slot_metrics(self) -> None:
        RUN_CAPACITY.set(self.max_concurrent_runs)
        MODEL_CAPACITY.set(self.model_concurrency_limit)
        RUN_AVAILABLE_SLOTS.set(self.available_slots())
        RUNS_QUEUED.set(self.queued_run_count())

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
        for target_store, runs_subdir in self._stores():
            target_store.rebase_run_paths(self.data_dir, runs_subdir=runs_subdir)
            target_store.recover_interrupted_runs()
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

    def _run_periodic_maintenance(self) -> None:
        now = time.monotonic()
        if now - self._last_cleanup_tick < 300.0:
            return
        self._last_cleanup_tick = now
        if self.guest_store is not None:
            try:
                removed_dirs = self.guest_store.purge_expired_guest_runs(self.guest_ttl_seconds)
                guest_root = (self.data_dir / self.guest_runs_subdir).resolve()
                for raw_dir in removed_dirs:
                    target = Path(raw_dir).resolve()
                    if target.parent == guest_root:
                        shutil.rmtree(target, ignore_errors=True)
            except Exception:
                logger.exception("Guest cleanup error", extra={"event": "guest_cleanup_error"})
        if self.store is not None:
            try:
                self.store.purge_expired_auth_sessions()
            except Exception:
                logger.exception("Session cleanup error", extra={"event": "session_cleanup_error"})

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
                        claimed_any = False
                        stores = self._stores()
                        if len(stores) > 1:
                            candidates: list[tuple[tuple[Any, ...], ScanStore, str]] = []
                            for target_store, runs_subdir in stores:
                                peek = target_store.peek_next_queued()
                                if peek is not None:
                                    created_at, next_run_id = peek
                                    candidates.append((queue_order_key(created_at, next_run_id), target_store, runs_subdir))
                            candidates.sort(key=lambda item: item[0])
                            ordered_stores = [(st, sub) for _, st, sub in candidates]
                        else:
                            ordered_stores = stores
                        for target_store, runs_subdir in ordered_stores:
                            if self.stopping.is_set() or self.available_slots() <= 0:
                                break
                            other_active = self.active_run_count() - self._active_count_for_store(target_store)
                            store_cap = max(0, self.max_concurrent_runs - other_active)
                            if store_cap <= 0:
                                continue
                            claimed = target_store.claim_next_queued_attempt(
                                store_cap,
                                concurrency_limit=self.max_concurrent_runs,
                                external_active=other_active,
                            )
                            if claimed is not None:
                                run_id, attempt_id = claimed
                                self._dispatch_attempt(target_store, runs_subdir, run_id, attempt_id)
                                claimed_any = True
                                break
                        if not claimed_any:
                            break
                    self._run_periodic_maintenance()
                    self._sync_slot_metrics()
                    self.wakeup.wait(2.0)
                except Exception:
                    logger.exception("Scheduler coordinator error", extra={"event": "scheduler_error"})
                    self.wakeup.wait(1.0)
        finally:
            if owns_executor and self._executor is not None:
                self._executor.shutdown(wait=True, cancel_futures=True)
                self._executor = None

    def _dispatch_attempt(
        self, target_store: ScanStore, runs_subdir: str, run_id: str, attempt_id: int
    ) -> None:
        executor = self._executor
        if executor is None:
            target_store.finish_attempt(run_id, attempt_id, interrupted=True)
            return

        with self._active_lock:
            future = executor.submit(
                self._execute_run, target_store, runs_subdir, run_id, attempt_id
            )
            self._active_runs[run_id] = (attempt_id, future, target_store)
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

    def _safe_delete_run_dir(self, deleted_path: str, runs_subdir: str) -> None:
        resolved = Path(deleted_path).resolve()
        if resolved.parent == (self.data_dir / runs_subdir).resolve():
            shutil.rmtree(resolved, ignore_errors=True)

    def _schedule_deferred_deletion(
        self, target_store: ScanStore, runs_subdir: str, run_id: str
    ) -> None:
        """Delete run rows/files asynchronously once detached Stage 1 / extraction finish."""
        def cleanup() -> None:
            wait_for_stage1(run_id, timeout=60.0)
            wait_for_extractions(run_id, timeout=60.0)
            run_row = target_store.get_run(run_id)
            doc_id = run_row.get("document_id") if run_row else None
            deleted = target_store.finalize_requested_deletion(run_id)
            if deleted:
                self._safe_delete_run_dir(deleted, runs_subdir)
                if doc_id:
                    target_store.finalize_orphan_document(str(doc_id))

        threading.Thread(target=cleanup, name=f"delete-run-{run_id[:8]}", daemon=True).start()

    def _execute_run(
        self, target_store: ScanStore, runs_subdir: str, run_id: str, attempt_id: int
    ) -> None:
        started = time.perf_counter()
        failure: str | None = None

        def on_record_for_store(r_id: str, rec_id: str) -> None:
            self._invoke_on_record(target_store, r_id, rec_id)

        try:
            try:
                process_pdf_run(target_store, run_id, on_record_for_store, attempt_id=attempt_id)
            except TypeError:
                process_pdf_run(target_store, run_id, on_record_for_store)
        except Exception as exc:
            logger.exception("PDF run failed", extra={"event": "run_failed", "run_id": run_id})
            failure = f"{type(exc).__name__}: {exc}"

        try:
            # 1) Wait for automatic field extractions belonging to this run.
            run = target_store.get_run(run_id)
            if failure is None and run and run["status"] == "extracting" and not self.stopping.is_set():
                while not self.stopping.is_set():
                    if target_store.cancellation_requested(run_id, attempt_id=attempt_id):
                        cancel_queued_extractions(run_id)
                        break
                    for record_id in target_store.unstarted_extractions(run_id):
                        if target_store.cancellation_requested(run_id, attempt_id=attempt_id):
                            break
                        on_record_for_store(run_id, record_id)
                    if target_store.pending_auto_extraction_count(run_id) == 0:
                        break
                    time.sleep(0.25)

            # 2) Do NOT block the PDF slot on Page 1 metadata: it finishes asynchronously
            # inside the K-bounded Stage 1 executor while the next queued PDF starts immediately.

            # 3) Atomically write final status and close the attempt record.
            final_status = target_store.finish_attempt(
                run_id,
                attempt_id,
                failure=failure,
                interrupted=self.stopping.is_set(),
            )
            while final_status is None and not self.stopping.is_set():
                if target_store.cancellation_requested(run_id, attempt_id=attempt_id):
                    cancel_queued_extractions(run_id)
                    final_status = target_store.finish_attempt(run_id, attempt_id)
                    break
                for record_id in target_store.unstarted_extractions(run_id):
                    on_record_for_store(run_id, record_id)
                time.sleep(0.25)
                final_status = target_store.finish_attempt(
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
                current = target_store.get_run(run_id)
                if current and current.get("delete_when_done"):
                    cancel_queued_extractions(run_id)
                    doc_id = current.get("document_id")
                    if stage1_pending(run_id) > 0 or extraction_pending(run_id):
                        self._schedule_deferred_deletion(target_store, runs_subdir, run_id)
                    else:
                        deleted = target_store.finalize_requested_deletion(run_id)
                        if deleted:
                            self._safe_delete_run_dir(deleted, runs_subdir)
                            if doc_id:
                                target_store.finalize_orphan_document(str(doc_id))
        except Exception:
            logger.exception("Run finalization error", extra={"event": "run_finalization_error", "run_id": run_id})
            target_store.finish_attempt(
                run_id, attempt_id, failure="后台收尾失败", interrupted=self.stopping.is_set()
            )

    def _run_prescan(self) -> None:
        while not self.stopping.is_set():
            try:
                self.prescan_wakeup.clear()
                if self.available_slots() > 0:
                    time.sleep(0.05)
                pending_all: list[tuple[tuple[Any, ...], ScanStore, str, Path, Path]] = []
                for target_store, _ in self._stores():
                    for created_at, run_id, pdf_path, run_dir in target_store.queued_prescans_with_created_at():
                        pending_all.append(
                            (queue_order_key(created_at, run_id), target_store, run_id, pdf_path, run_dir)
                        )
                if not pending_all:
                    self.prescan_wakeup.wait(2.0)
                    continue
                pending_all.sort(key=lambda item: item[0])
                for _, target_store, run_id, pdf_path, run_dir in pending_all:
                    if self.stopping.is_set() or self.available_slots() > 0:
                        break
                    if target_store.cancellation_requested(run_id):
                        continue
                    prescan_pdf_markers(pdf_path, run_dir / "spire_markers.json", target_store, run_id)
            except Exception:
                logger.exception("Prescan worker error", extra={"event": "prescan_error"})
                self.prescan_wakeup.wait(1.0)

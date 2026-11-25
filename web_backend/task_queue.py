"""Single-process SQLite-backed scheduler that runs one PDF at a time."""
from __future__ import annotations

import fcntl
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from .logging_config import logger
from .metrics import RUNS_QUEUED
from .orchestrator import process_pdf_run
from .store import ScanStore


class TaskQueue:
    def __init__(self, store: ScanStore, data_dir: Path, on_record: Callable[[str, str], None]):
        self.store = store
        self.data_dir = data_dir
        self.on_record = on_record
        self.wakeup = threading.Event()
        self.stopping = threading.Event()
        self.lock_file = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock_file = (self.data_dir / "scheduler.lock").open("a+")
        try:
            fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.lock_file.close()
            self.lock_file = None
            raise RuntimeError("已有 PDF 调度器运行；请使用单个后端进程") from exc
        self.store.rebase_run_paths(self.data_dir)
        self.store.recover_interrupted_runs()
        self.thread = threading.Thread(target=self._run, name="pdf-scheduler", daemon=True)
        self.thread.start()
        logger.info("PDF scheduler started", extra={"event": "scheduler_started"})

    def stop(self) -> None:
        self.stopping.set()
        self.wakeup.set()
        if self.thread:
            self.thread.join(timeout=15)
        if self.thread and self.thread.is_alive():
            logger.error("Scheduler did not stop before timeout", extra={"event": "scheduler_shutdown_timeout"})
            return
        if self.lock_file:
            self.lock_file.close()
            self.lock_file = None

    def _run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.wakeup.clear()
                RUNS_QUEUED.set(self.store.queued_run_count())
                run_id = self.store.claim_next_queued_run()
                if run_id is None:
                    self.wakeup.wait(2)
                    continue
                RUNS_QUEUED.set(self.store.queued_run_count())
                started = time.perf_counter()
                process_pdf_run(self.store, run_id, self.on_record)
                RUNS_QUEUED.set(self.store.queued_run_count())
                run = self.store.get_run(run_id)
                if run and run["status"] == "extracting":
                    while not self.stopping.is_set():
                        # Recover records saved before a queue submission was interrupted.
                        for record_id in self.store.unstarted_extractions(run_id):
                            self.on_record(run_id, record_id)
                        pending, failed = self.store.extraction_counts(run_id)
                        if not pending:
                            current = self.store.get_run(run_id)
                            self.store.update_run(run_id, status="partial_failed" if failed or (current and current.get("error")) else "completed")
                            break
                        time.sleep(0.5)
                    run = self.store.get_run(run_id)
                    if self.stopping.is_set() and run and run["status"] == "extracting":
                        self.store.update_run(run_id, status="interrupted", error="后端中断，请重新上传 PDF")
                run = self.store.get_run(run_id)
                if run:
                    result = run["status"]
                    if result in {"completed", "partial_failed", "failed", "interrupted", "cancelled"}:
                        from .metrics import RUN_DURATION, RUNS_TOTAL
                        outcome = "failed" if result in {"failed", "partial_failed", "interrupted"} else "cancelled" if result == "cancelled" else "success"
                        RUNS_TOTAL.labels(outcome).inc()
                        RUN_DURATION.observe(time.perf_counter() - started)
                if run and not self.stopping.is_set():
                    deleted = self.store.finalize_requested_deletion(run_id)
                    if deleted:
                        resolved = Path(deleted).resolve()
                        if resolved.parent == (self.data_dir / "runs").resolve():
                            shutil.rmtree(resolved, ignore_errors=True)
            except Exception:
                logger.exception("Scheduler error", extra={"event": "scheduler_error"})
                if "run_id" in locals() and run_id:
                    self.store.update_run(run_id, status="failed", error="后台调度失败")
                self.stopping.set()

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from PIL import Image

from qwen_fai_cluster_detector import safe_name
from spire_fai_markers import count_estimated_fai_points, generate_seed_candidates, load_page_markers

from .extraction import extract_page1_metadata
from .page1_layout import PIPELINE_STOPPING
from .store import ScanStore
from .model_settings import CONCURRENCY, get_enabled_proxy_url
from .logging_config import logger
from .metrics import PRESCAN_ACTIVE, RUNS_ACTIVE, STAGE_DURATION


PROJECT_DIR = Path(__file__).resolve().parents[1]
PIPELINE_PATH = PROJECT_DIR / "qwen_module_fai_pipeline.py"
SPIRE_PATH = PROJECT_DIR / "spire_fai_markers.py"
POPPLER_BIN = Path(
    "/Users/macsuper/.cache/codex-runtimes/codex-primary-runtime/"
    "dependencies/bin/override"
)

_STAGE1_EXECUTOR = ThreadPoolExecutor(
    max_workers=CONCURRENCY.max_concurrent_runs,
    thread_name_prefix="stage1-modules",
)
_STAGE1_PENDING: dict[str, int] = {}
_STAGE1_LOCK = threading.Lock()
_STAGE1_COND = threading.Condition(_STAGE1_LOCK)

# Cap simultaneous Poppler renders to avoid 4x full-page memory bursts when
# four large drawings are claimed at the same instant.
_RENDER_SEMAPHORE = threading.Semaphore(max(1, min(2, CONCURRENCY.max_concurrent_runs)))


def _worker_environment(*, model: bool = False) -> dict[str, str]:
    """Strip DB credentials, JWT secrets, and auth config from PDF/VLM subprocesses."""
    allowed = {
        "PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "LC_CTYPE",
        "PYTHONPATH", "PYTHONHOME", "PYTHONIOENCODING", "PYTHONUTF8",
        "PYTHONDONTWRITEBYTECODE", "VIRTUAL_ENV", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
        "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
    }
    if model:
        allowed.update({
            "CLAW_VIEW_ENDPOINT", "CLAW_VIEW_MODEL", "CLAW_VIEW_RECOVERY_ENDPOINT",
            "CLAW_VIEW_RECOVERY_MODEL", "CLAW_VIEW_API_KEY", "LOCAL_VLM_API_KEY",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
        })
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env["PYTHON_DOTENV_DISABLED"] = "1"
    if model:
        env["CLAW_VIEW_PROXY_URL"] = get_enabled_proxy_url() or ""
        if env.get("CLAW_VIEW_API_KEY"):
            env["LOCAL_VLM_API_KEY"] = env["CLAW_VIEW_API_KEY"]
    return env


class _InFlightMarkerJob:
    def __init__(self, *, prescan_only: bool) -> None:
        self.done = threading.Event()
        self.result: Path | None = None
        self.prescan_only = prescan_only
        self.cancel_event = threading.Event()


_MARKER_JOBS_LOCK = threading.Lock()
_MARKER_JOBS: dict[str, _InFlightMarkerJob] = {}


def stage1_pending(run_id: str) -> int:
    with _STAGE1_LOCK:
        return _STAGE1_PENDING.get(run_id, 0)


def wait_for_stage1(run_id: str, timeout: float | None = None) -> bool:
    """Wait until all Page-1 Stage 1 / metadata tasks for run_id finish."""
    deadline = None if timeout is None else time.monotonic() + timeout
    with _STAGE1_COND:
        while _STAGE1_PENDING.get(run_id, 0) > 0:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            _STAGE1_COND.wait(timeout=remaining)
        return True


def configure_stage1_executor(max_workers: int) -> None:
    """Recreate the Stage 1 executor and render cap for a new capacity (primarily for tests)."""
    global _STAGE1_EXECUTOR, _RENDER_SEMAPHORE
    target = max(1, int(max_workers))
    old = _STAGE1_EXECUTOR
    _STAGE1_EXECUTOR = ThreadPoolExecutor(max_workers=target, thread_name_prefix="stage1-modules")
    _RENDER_SEMAPHORE = threading.Semaphore(max(1, min(2, target)))
    old.shutdown(wait=True)


def shutdown_stage1_executor() -> None:
    """Wait for active Stage 1 background tasks to exit during backend shutdown."""
    global _STAGE1_EXECUTOR
    old = _STAGE1_EXECUTOR
    old.shutdown(wait=True)
    _STAGE1_EXECUTOR = ThreadPoolExecutor(
        max_workers=CONCURRENCY.max_concurrent_runs,
        thread_name_prefix="stage1-modules",
    )


def _decrement_stage1_pending(run_id: str) -> None:
    with _STAGE1_COND:
        remaining = _STAGE1_PENDING.get(run_id, 1) - 1
        if remaining > 0:
            _STAGE1_PENDING[run_id] = remaining
        else:
            _STAGE1_PENDING.pop(run_id, None)
        _STAGE1_COND.notify_all()


def submit_stage1(store: ScanStore, run_id: str, page_path: Path, output_dir: Path,
                  page_index: int, page_total: int, spire_markers: Path | None,
                  *, pdf_path: Path | None = None, attempt_id: int | None = None) -> None:
    with _STAGE1_LOCK:
        _STAGE1_PENDING[run_id] = _STAGE1_PENDING.get(run_id, 0) + 1
    try:
        future = _STAGE1_EXECUTOR.submit(
            _run_stage1, store, run_id, page_path, output_dir,
            page_index, page_total, spire_markers, pdf_path=pdf_path, attempt_id=attempt_id,
        )
    except Exception:
        _decrement_stage1_pending(run_id)
        raise

    def finished(done):
        _decrement_stage1_pending(run_id)
        try:
            done.result()
        except (RunCancelled, PipelineStopping):
            pass
        except Exception:
            logger.exception("Stage 1 background task failed", extra={"run_id": run_id})

    future.add_done_callback(finished)


def submit_page1_metadata(
    store: ScanStore, run_id: str, modules: list[dict], output_dir: Path,
    *, pdf_path: Path | None = None, page_path: Path | None = None,
    attempt_id: int | None = None,
) -> None:
    with _STAGE1_LOCK:
        _STAGE1_PENDING[run_id] = _STAGE1_PENDING.get(run_id, 0) + 1
    try:
        future = _STAGE1_EXECUTOR.submit(
            _extract_page1_metadata_safely, store, run_id, modules, output_dir,
            pdf_path=pdf_path, page_path=page_path, attempt_id=attempt_id,
        )
    except Exception:
        _decrement_stage1_pending(run_id)
        raise

    def finished(done):
        _decrement_stage1_pending(run_id)
        try:
            done.result()
        except (RunCancelled, PipelineStopping):
            pass
        except Exception:
            logger.exception("Page 1 metadata background task failed", extra={"run_id": run_id})

    future.add_done_callback(finished)


def _extract_page1_metadata_safely(
    store: ScanStore, run_id: str, modules: list[dict], output_dir: Path,
    *, pdf_path: Path | None = None, page_path: Path | None = None,
    attempt_id: int | None = None, branch_started: float | None = None,
) -> None:
    started = branch_started if branch_started is not None else time.perf_counter()
    ensure_active(store, run_id, attempt_id=attempt_id)
    try:
        filled = extract_page1_metadata(
            store, run_id, modules, output_dir, pdf_path=pdf_path, page_path=page_path,
        )
        if filled:
            run_log(run_id, f"page 1 metadata filled: {', '.join(filled)}")
    except (RunCancelled, PipelineStopping):
        raise
    except Exception as exc:
        run_log(run_id, f"page 1 metadata extraction failed: {type(exc).__name__}: {exc}")
    finally:
        if not PIPELINE_STOPPING.is_set() and not store.cancellation_requested(run_id, attempt_id=attempt_id):
            store.record_metadata_time(run_id, time.perf_counter() - started, attempt_id=attempt_id)


def _run_stage1(store: ScanStore, run_id: str, page_path: Path, output_dir: Path,
                page_index: int, page_total: int, spire_markers: Path | None,
                *, pdf_path: Path | None = None, attempt_id: int | None = None) -> None:
    branch_started = time.perf_counter()
    ensure_active(store, run_id, attempt_id=attempt_id)
    stage_dir = output_dir / "stage1_parallel"
    stage_dir.mkdir(parents=True, exist_ok=True)
    event_path = stage_dir / "events.jsonl"
    command = build_pipeline_command(page_path, stage_dir, event_path, page_index, page_total, spire_markers)
    command.append("--stage1-only")
    with (stage_dir / "pipeline.log").open("w", encoding="utf-8") as log_handle:
        process = subprocess.Popen(
            command, cwd=PROJECT_DIR, env=_worker_environment(model=True),
            stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            while process.poll() is None:
                ensure_active(store, run_id, attempt_id=attempt_id)
                time.sleep(0.25)
            ensure_active(store, run_id, attempt_id=attempt_id)
        finally:
            stop_process(process)
    events = [json.loads(line) for line in event_path.read_text().splitlines()] if event_path.exists() else []
    event = next((item for item in events if item.get("type") == "stage1_complete"), None)
    if event is None:
        with Image.open(page_path) as image:
            width, height = image.size
        fallback = stage_dir / "fallback.png"
        shutil.copyfile(page_path, fallback)
        event = {"page_index": page_index, "page_width": width, "page_height": height,
                 "visualization_path": str(page_path), "modules": [{"id": 1,
                 "description": "未分区", "bbox_pixels": [0, 0, width, height],
                 "bbox_normalized": [0, 0, 1000, 1000], "crop_path": "fallback.png"}]}
        run_log(run_id, f"page {page_index}: Stage 1 failed; using whole-page module; see {stage_dir / 'pipeline.log'}")
    for module in event.get("modules", []):
        module["crop_path"] = str(Path("stage1_parallel") / module["crop_path"])
    ensure_active(store, run_id, attempt_id=attempt_id)
    store.save_stage1_progress(run_id, event)
    run_log(run_id, f"page {page_index}: Stage 1 modules ready")
    if page_index == 1:
        _extract_page1_metadata_safely(
            store, run_id, event.get("modules", []), output_dir,
            pdf_path=pdf_path, page_path=page_path,
            attempt_id=attempt_id, branch_started=branch_started,
        )


def executable(name: str) -> str:
    bundled = POPPLER_BIN / name
    return str(bundled) if bundled.is_file() else name


def run_log(run_id: str, message: str, *, component: str = "BACKEND") -> None:
    """Emit a structured business event for stdout collectors such as ELK."""
    logger.info(message, extra={"event": "run_progress", "run_id": run_id, "component": component})


def stream_pipeline_output(
    process: subprocess.Popen[str],
    log_handle: object,
    run_id: str,
    page_index: int,
) -> None:
    """Tee pipeline stdout to its durable log and the launcher terminal."""
    stdout = process.stdout
    if stdout is None:
        return
    for line in stdout:
        text = line.rstrip("\n")
        if not text:
            continue
        log_handle.write(line)  # type: ignore[union-attr]
        log_handle.flush()  # type: ignore[union-attr]
        run_log(run_id, f"page {page_index}: {text}", component="PIPELINE")


def validate_pdf(path: Path) -> None:
    if path.stat().st_size < 5:
        raise ValueError("上传文件不是有效 PDF")
    with path.open("rb") as handle:
        header = handle.read(5)
    if header != b"%PDF-":
        raise ValueError("上传文件不是有效 PDF")


class RunCancelled(Exception):
    """The user requested that this run stop."""


class PipelineStopping(Exception):
    """The backend process is shutting down gracefully."""


def ensure_active(store: ScanStore, run_id: str, *, attempt_id: int | None = None) -> None:
    if PIPELINE_STOPPING.is_set():
        raise PipelineStopping()
    if store.cancellation_requested(run_id, attempt_id=attempt_id):
        raise RunCancelled()


def stop_process(process: subprocess.Popen) -> None:
    """Terminate the process group, including OCR or other child processes."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def render_pdf(
    pdf_path: Path, pages_dir: Path, store: ScanStore, run_id: str,
    *, attempt_id: int | None = None,
) -> list[Path]:
    pages_dir.mkdir(parents=True, exist_ok=True)
    prefix = pages_dir / "page"
    command = [
        executable("pdftoppm"),
        "-png",
        "-cropbox",
        "-r",
        os.environ.get("CLAW_VIEW_PDF_DPI", "180"),
        str(pdf_path),
        str(prefix),
    ]
    semaphore = _RENDER_SEMAPHORE
    acquired = False
    while not acquired:
        ensure_active(store, run_id, attempt_id=attempt_id)
        acquired = semaphore.acquire(timeout=0.25)
    try:
        ensure_active(store, run_id, attempt_id=attempt_id)
        process = subprocess.Popen(
            command, env=_worker_environment(), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
        try:
            while True:
                try:
                    _stdout, stderr = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    ensure_active(store, run_id, attempt_id=attempt_id)
            ensure_active(store, run_id, attempt_id=attempt_id)
            if process.returncode != 0:
                raise RuntimeError(stderr.strip() or "PDF 页面渲染失败")
        finally:
            stop_process(process)
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
    finally:
        semaphore.release()
    return sorted(
        pages_dir.glob("page-*.png"),
        key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
    )


def _can_reuse_markers(path: Path) -> bool:
    """Reuse cached markers from prescan or resume unless written by a legacy schema (< v2)."""
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    version = data.get("schema_version")
    if version is not None and version < 2:
        return False
    return True


def _run_marker_subprocess(
    pdf_path: Path,
    output: Path,
    should_stop: Callable[[], bool],
) -> Path | None:
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(SPIRE_PATH), str(pdf_path), "--output", str(output)]
    with (output.parent / "spire_extraction.log").open("w", encoding="utf-8") as log_handle:
        process = subprocess.Popen(
            command,
            cwd=PROJECT_DIR,
            env=_worker_environment(),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            while process.poll() is None:
                if should_stop():
                    return None
                time.sleep(0.25)
            if should_stop():
                return None
            if process.returncode == 0 and output.is_file():
                return output
            return None
        finally:
            stop_process(process)


def prepare_spire_markers(
    pdf_path: Path, output: Path, store: ScanStore, run_id: str,
    *, attempt_id: int | None = None,
) -> Path | None:
    """Extract once per PDF in a cancellable native-library subprocess."""
    ensure_active(store, run_id, attempt_id=attempt_id)
    job = _InFlightMarkerJob(prescan_only=False)
    with _MARKER_JOBS_LOCK:
        existing = _MARKER_JOBS.get(run_id)
        if existing is None:
            _MARKER_JOBS[run_id] = job
            owns_job = True
        else:
            existing.prescan_only = False
            job = existing
            owns_job = False

    if not owns_job:
        return _await_marker_job(job, store, run_id, attempt_id=attempt_id)

    try:
        result = _run_marker_subprocess(
            pdf_path,
            output,
            should_stop=lambda: (
                PIPELINE_STOPPING.is_set()
                or job.cancel_event.is_set()
                or store.cancellation_requested(run_id, attempt_id=attempt_id)
            ),
        )
        ensure_active(store, run_id, attempt_id=attempt_id)
        job.result = result
        if result is not None:
            run_log(run_id, "PDF marker extraction complete")
        else:
            run_log(run_id, "PDF marker extraction unavailable; Stage 2 cannot generate FAI seeds. See spire_extraction.log")
        return result
    finally:
        job.done.set()
        with _MARKER_JOBS_LOCK:
            if _MARKER_JOBS.get(run_id) is job:
                _MARKER_JOBS.pop(run_id, None)


def _await_marker_job(
    job: _InFlightMarkerJob,
    store: ScanStore,
    run_id: str,
    *,
    attempt_id: int | None = None,
) -> Path | None:
    try:
        while not job.done.wait(timeout=0.25):
            ensure_active(store, run_id, attempt_id=attempt_id)
        ensure_active(store, run_id, attempt_id=attempt_id)
        return job.result
    except (RunCancelled, PipelineStopping):
        job.cancel_event.set()
        raise


def prescan_pdf_markers(
    pdf_path: Path, output: Path, store: ScanStore, run_id: str,
) -> bool:
    """Low-priority background text-layer prescan shared with the formal run."""
    if PIPELINE_STOPPING.is_set() or store.cancellation_requested(run_id):
        return False
    if _can_reuse_markers(output):
        counted = count_estimated_fai_points(output)
        if counted is not None:
            store.set_prescan_result(run_id, counted[0], counted[1])
            return True
    job = _InFlightMarkerJob(prescan_only=True)
    with _MARKER_JOBS_LOCK:
        if run_id in _MARKER_JOBS:
            return False
        _MARKER_JOBS[run_id] = job

    PRESCAN_ACTIVE.inc()
    try:
        if not pdf_path.is_file():
            store.set_prescan_result(run_id, None, None)
            return False
        result = _run_marker_subprocess(
            pdf_path,
            output,
            should_stop=lambda: (
                PIPELINE_STOPPING.is_set()
                or job.cancel_event.is_set()
                or store.cancellation_requested(run_id)
            ),
        )
        job.result = result
        if PIPELINE_STOPPING.is_set() or store.cancellation_requested(run_id):
            return False
        if result is None:
            store.set_prescan_result(run_id, None, None)
            return False
        dpi = float(os.environ.get("CLAW_VIEW_PDF_DPI", "180"))
        counted = count_estimated_fai_points(result, dpi=dpi)
        if counted is None:
            store.set_prescan_result(run_id, None, None)
            return False
        store.set_prescan_result(run_id, counted[0], counted[1])
        run_log(run_id, f"PDF prescan complete: estimated {counted[0]} FAI point(s) across {counted[1]} page(s)")
        return True
    except Exception:
        logger.warning("PDF prescan failed", exc_info=True, extra={"run_id": run_id})
        store.set_prescan_result(run_id, None, None)
        return False
    finally:
        job.done.set()
        with _MARKER_JOBS_LOCK:
            if _MARKER_JOBS.get(run_id) is job:
                _MARKER_JOBS.pop(run_id, None)
        PRESCAN_ACTIVE.dec()


def _acquire_spire_markers(
    pdf_path: Path,
    saved_markers: Path,
    store: ScanStore,
    run_id: str,
    *,
    attempt_id: int | None = None,
) -> tuple[Path | None, bool]:
    """Reuse completed/in-flight prescan markers or extract once for the formal scan."""
    if _can_reuse_markers(saved_markers):
        return saved_markers, True

    with _MARKER_JOBS_LOCK:
        inflight = _MARKER_JOBS.get(run_id)
        if inflight is not None:
            inflight.prescan_only = False

    if inflight is not None:
        shared = _await_marker_job(inflight, store, run_id, attempt_id=attempt_id)
        if shared is not None and _can_reuse_markers(shared):
            run_log(run_id, "PDF marker extraction reused from in-flight prescan")
            return shared, True

    if _can_reuse_markers(saved_markers):
        return saved_markers, True

    # Fall back to standard prepare_spire_markers (also keeps unit-test mocks working).
    if attempt_id is not None:
        try:
            markers = prepare_spire_markers(pdf_path, saved_markers, store, run_id, attempt_id=attempt_id)
        except TypeError:
            markers = prepare_spire_markers(pdf_path, saved_markers, store, run_id)
    else:
        markers = prepare_spire_markers(pdf_path, saved_markers, store, run_id)
    return markers, False


def inspection_candidates(
    pages: list[Path], markers: Path | None, *, check_active: Callable[[], None] | None = None,
) -> list[tuple[int, str]] | None:
    """Plan all automatic points before per-page resume filtering. None means unknown."""
    if markers is None:
        return None
    try:
        candidates = []
        has_readable_page = False
        for index, path in enumerate(pages, 1):
            if check_active:
                check_active()
            with Image.open(path) as image:
                size = image.size
            hints = load_page_markers(markers, index, size)
            if hints["status"] in {"no_text", "error"}:
                continue  # The original pipeline still reports these page errors.
            if hints["status"] != "ok":
                return None
            has_readable_page = True
            for seed in generate_seed_candidates(hints, size)["candidates"]:
                # Match stage2_generate_module_seeds and --skip-candidates-file.
                marker_id = re.sub(r"[^A-Za-z0-9_-]", "_", seed["marker_id"])
                key = f"page_{index:04d}_FAI_{safe_name(seed['fai_number'])}_{marker_id}"
                candidates.append((index, key))
        if not has_readable_page or len(set(candidates)) != len(candidates):
            return None
        return candidates
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, Image.DecompressionBombError):
        logger.warning("Could not determine inspection point count", exc_info=True)
        return None


def build_pipeline_command(
    page_path: Path,
    output_dir: Path,
    events_file: Path,
    page_index: int,
    page_total: int,
    spire_markers: Path | None = None,
) -> list[str]:
    command = [
        sys.executable,
        str(PIPELINE_PATH),
        str(page_path),
        "--output",
        str(output_dir),
        "--events-file",
        str(events_file),
        "--page-index",
        str(page_index),
        "--page-total",
        str(page_total),
        "--recovery-workers",
        "1",
    ]
    if spire_markers is not None:
        command.extend(["--spire-markers", str(spire_markers)])
    option_map = {
        "CLAW_VIEW_ENDPOINT": "--endpoint",
        "CLAW_VIEW_MODEL": "--model",
        "CLAW_VIEW_RECOVERY_ENDPOINT": "--recovery-endpoint",
        "CLAW_VIEW_RECOVERY_MODEL": "--recovery-model",
    }
    for environment_key, option in option_map.items():
        value = os.environ.get(environment_key)
        if value:
            command.extend([option, value])
    return command


def consume_new_events(
    events_file: Path,
    offset: int,
    store: ScanStore,
    run_id: str,
    logger: Callable[[str], None] | None = None,
    on_record_ready: Callable[[str, str], None] | None = None,
    *,
    attempt_id: int | None = None,
) -> int:
    if not events_file.exists():
        return offset
    with events_file.open("r", encoding="utf-8") as handle:
        handle.seek(offset)
        while line := handle.readline():
            ensure_active(store, run_id, attempt_id=attempt_id)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            event_type = event.get("type")
            if event_type == "stage1_complete":
                store.save_stage1_progress(run_id, event)
                if logger:
                    logger(f"Stage 1 complete: {event.get('module_count', 0)} module(s)")
            elif event_type == "stage2_module_started":
                store.update_run(
                    run_id,
                    attempt_id=attempt_id,
                    current_module=int(event.get("module_index", 0)),
                )
                if logger:
                    logger(
                        "Stage 2 module %s/%s started"
                        % (event.get("module_index", "?"), event.get("module_total", "?"))
                    )
            elif event_type == "stage2_module_complete":
                store.save_stage2_progress(run_id, event)
                store.update_run(
                    run_id,
                    attempt_id=attempt_id,
                    current_module=int(event.get("module_index", 0)),
                )
                if logger:
                    logger(
                        "Stage 2 module %s complete: %s FAI cluster(s)"
                        % (
                            event.get("module_index", "?"),
                            event.get("valid_cluster_count", 0),
                        )
                    )
            elif event_type in {"refinement_started", "refinement_round", "refinement_finished"}:
                store.update_refinement(run_id, event)
            elif event_type == "refined_crop_ready":
                refined_path = Path(event["output_dir"]) / event["refined_crop_path"]
                if not refined_path.is_file():
                    continue
                event["refined_crop_path_absolute"] = str(refined_path.resolve())
                record_id = store.upsert_refined_record(run_id, event)
                if record_id is None:
                    raise RunCancelled()
                if not record_id:
                    continue
                if on_record_ready:
                    on_record_ready(run_id, record_id)
                if logger:
                    logger(
                        "refined ready: FAI %s (%s)"
                        % (event.get("fai_number", "—"), event.get("candidate_key", "?"))
                    )
        return handle.tell()


def process_pdf_run(
    store: ScanStore,
    run_id: str,
    on_record_ready: Callable[[str, str], None] | None = None,
    *,
    attempt_id: int | None = None,
) -> None:
    run = store.get_run(run_id)
    if not run:
        return
    run_dir = Path(run["run_dir"])
    RUNS_ACTIVE.inc()
    try:
        log = lambda message: run_log(run_id, message)
        run_log(run_id, f"run started: {run['pdf_name']}")
        ensure_active(store, run_id, attempt_id=attempt_id)
        store.update_run(run_id, attempt_id=attempt_id, status="rendering", error=None)
        pdf_path = Path(run["pdf_path"])
        validate_pdf(pdf_path)
        preprocess_started = time.perf_counter()
        run_log(run_id, f"rendering PDF: {pdf_path.name}")
        render_started = time.perf_counter()
        saved_pages = sorted((run_dir / "pages").glob("page-*.png"),
                             key=lambda path: int(path.stem.rsplit("-", 1)[-1]))
        if run.get("resume_requested") and run.get("total_pages") and len(saved_pages) == run["total_pages"]:
            pages = saved_pages
        else:
            if run.get("resume_requested") and saved_pages and store.list_records(run_id):
                raise RuntimeError("已保存的页面不完整，无法安全恢复已有截图坐标")
            if attempt_id is not None:
                try:
                    pages = render_pdf(pdf_path, run_dir / "pages", store, run_id, attempt_id=attempt_id)
                except TypeError:
                    pages = render_pdf(pdf_path, run_dir / "pages", store, run_id)
            else:
                pages = render_pdf(pdf_path, run_dir / "pages", store, run_id)
        STAGE_DURATION.labels("render").observe(time.perf_counter() - render_started)
        if not pages:
            raise RuntimeError("PDF 中没有可处理的页面")
        run_log(
            run_id,
            f"PDF rendered: {len(pages)} page(s) in {time.perf_counter() - render_started:.1f}s",
        )
        store.update_run(run_id, attempt_id=attempt_id, status="processing", total_pages=len(pages))
        page_sizes: list[tuple[int, int, int]] = []
        for idx, page_path in enumerate(pages, start=1):
            try:
                with Image.open(page_path) as loaded_page:
                    width, height = loaded_page.size
                page_sizes.append((idx, width, height))
            except (OSError, ValueError):
                continue
        store.ensure_page_dimensions(run_id, page_sizes)
        hint_started = time.perf_counter()
        run_log(run_id, "reading PDF text-layer FAI/SPC markers with PyMuPDF")
        saved_markers = run_dir / "spire_markers.json"
        spire_markers, reused_markers = _acquire_spire_markers(
            pdf_path, saved_markers, store, run_id, attempt_id=attempt_id,
        )
        STAGE_DURATION.labels("spire_markers").observe(time.perf_counter() - hint_started)
        candidates = inspection_candidates(
            pages, spire_markers, check_active=lambda: ensure_active(store, run_id, attempt_id=attempt_id),
        )
        ensure_active(store, run_id, attempt_id=attempt_id)
        if candidates is not None:
            store.prepare_inspection(run_id, candidates, attempt_id=attempt_id)
        store.record_preprocess_time(run_id, attempt_id, time.perf_counter() - preprocess_started, len(pages))
        page_issues = []

        for page_index, page_path in enumerate(pages, start=1):
            page_started = time.perf_counter()
            ensure_active(store, run_id, attempt_id=attempt_id)
            if on_record_ready:
                for record_id in store.unstarted_extractions(run_id):
                    on_record_ready(run_id, record_id)
            store.update_run(
                run_id,
                attempt_id=attempt_id,
                current_page=page_index,
                current_module=0,
                status="processing",
            )
            run_log(run_id, f"page {page_index}/{len(pages)} started")
            output_dir = run_dir / "pipeline" / f"page_{page_index:04d}"
            events_file = output_dir / "ui_events.jsonl"
            output_dir.mkdir(parents=True, exist_ok=True)
            previous_summary = {}
            if run.get("resume_requested"):
                try:
                    previous_summary = json.loads((output_dir / "pipeline_results.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
            if page_index == 1:
                with store.connect() as db:
                    progress = db.execute("SELECT stage1_modules FROM page_progress WHERE run_id = ? AND page_index = ?",
                                          (run_id, page_index)).fetchone()
                existing_modules = json.loads(progress[0] or '[]') if progress else []
                if not existing_modules:
                    if attempt_id is not None:
                        submit_stage1(
                            store, run_id, page_path, output_dir, page_index, len(pages),
                            spire_markers, pdf_path=pdf_path, attempt_id=attempt_id,
                        )
                    else:
                        submit_stage1(
                            store, run_id, page_path, output_dir, page_index, len(pages),
                            spire_markers, pdf_path=pdf_path,
                        )
                elif store.needs_page1_metadata(run_id):
                    if attempt_id is not None:
                        submit_page1_metadata(
                            store, run_id, existing_modules, output_dir,
                            pdf_path=pdf_path, page_path=page_path, attempt_id=attempt_id,
                        )
                    else:
                        submit_page1_metadata(
                            store, run_id, existing_modules, output_dir,
                            pdf_path=pdf_path, page_path=page_path,
                        )
            saved_keys = store.page_candidate_keys(run_id, page_index) if run.get("resume_requested") else []
            submitted_count = previous_summary.get("stage3", {}).get("submitted_crop_count", 0)
            results = previous_summary.get("stage3", {}).get("results", [])
            expected_keys = {item.get("candidate_key") for item in results if item.get("candidate_key")}
            saved_complete = (len(results) == submitted_count and len(expected_keys) == len(results)
                              and expected_keys.issubset(saved_keys))
            if previous_summary.get("status") == "ok" and saved_complete and (reused_markers or submitted_count > 0):
                run_log(run_id, f"page {page_index}: reusing completed results")
                continue
            if previous_summary.get("status") == "partial_error":
                if results and saved_complete and all(item.get("status") in {"finished", "max_rounds_exhausted", "boundary_exhausted"} for item in results):
                    if previous_summary.get("message"):
                        page_issues.append(f"第 {page_index} 页：{previous_summary['message']}")
                    run_log(run_id, f"page {page_index}: reusing existing FAI results")
                    continue
            if run.get("resume_requested"):
                events_file.write_text('', encoding='utf-8')
                (output_dir / "pipeline_results.json").write_text('{"status":"processing"}', encoding='utf-8')
            log_path = output_dir / "pipeline.log"
            command = build_pipeline_command(
                page_path, output_dir, events_file, page_index, len(pages), spire_markers
            )
            command.append("--seeds-only")
            if run.get("resume_requested"):
                skip_file = output_dir / "resume_skip_candidates.json"
                skip_file.write_text(json.dumps(saved_keys), encoding='utf-8')
                command.extend(["--skip-candidates-file", str(skip_file)])
            with log_path.open("w", encoding="utf-8") as log_handle:
                process = subprocess.Popen(
                    command,
                    cwd=PROJECT_DIR,
                    env=_worker_environment(model=True),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    start_new_session=True,
                )
                output_thread = threading.Thread(
                    target=stream_pipeline_output,
                    args=(process, log_handle, run_id, page_index),
                    name=f"run-{run_id}-page-{page_index}-log",
                    daemon=True,
                )
                output_thread.start()
                offset = 0
                try:
                    while process.poll() is None:
                        ensure_active(store, run_id, attempt_id=attempt_id)
                        offset = consume_new_events(
                            events_file, offset, store, run_id, log, on_record_ready,
                            attempt_id=attempt_id,
                        )
                        time.sleep(0.25)
                    ensure_active(store, run_id, attempt_id=attempt_id)
                    consume_new_events(
                        events_file, offset, store, run_id, log, on_record_ready,
                        attempt_id=attempt_id,
                    )
                finally:
                    stop_process(process)
                    output_thread.join(timeout=5)
                    if process.stdout:
                        process.stdout.close()
                run_log(run_id, f"page {page_index}/{len(pages)} pipeline exited with code {process.returncode}")
            summary_path = output_dir / "pipeline_results.json"
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                summary = {}
            if summary.get("status") not in {None, "ok"} or process.returncode != 0:
                detail = summary.get("message") or "图纸处理未完整结束，请检查本页 pipeline.log。"
                page_issues.append(f"第 {page_index} 页：{detail}")
                store.update_run(run_id, attempt_id=attempt_id, error="\n".join(page_issues))
            STAGE_DURATION.labels("page_pipeline").observe(time.perf_counter() - page_started)
            # A partial pipeline result still yields valid refined rows. Continue pages.

        if page_issues and not store.list_records(run_id):
            store.update_run(run_id, attempt_id=attempt_id, status="failed", error="\n".join(page_issues))
            return
        store.update_run(
            run_id,
            attempt_id=attempt_id,
            status="extracting",
            current_page=len(pages),
            error="\n".join(page_issues) or None,
        )
        run_log(run_id, "page recognition complete; waiting for field extraction")
    except PipelineStopping:
        run_log(run_id, "shutdown requested; interrupting run")
    except RunCancelled:
        run_log(run_id, "cancellation requested")
    except Exception as exc:
        store.update_run(run_id, attempt_id=attempt_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        logger.error(
            f"run failed: {type(exc).__name__}: {exc}",
            extra={
                "event": "run_failed",
                "component": "ORCHESTRATOR",
                "run_id": run_id,
                "error_type": type(exc).__name__,
            },
        )
    finally:
        if attempt_id is None:
            # Standalone invocation (outside TaskQueue) finalizes cancellation/deletion directly.
            store.finish_cancellation(run_id)
            deleted_dir = store.finalize_requested_deletion(run_id)
            if deleted_dir:
                shutil.rmtree(deleted_dir, ignore_errors=True)
        RUNS_ACTIVE.dec()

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
from spire_fai_markers import generate_seed_candidates, load_page_markers

from .extraction import extract_page1_metadata
from .store import ScanStore
from .model_settings import get_enabled_proxy_url
from .logging_config import logger
from .metrics import RUNS_ACTIVE, STAGE_DURATION


PROJECT_DIR = Path(__file__).resolve().parents[1]
PIPELINE_PATH = PROJECT_DIR / "qwen_module_fai_pipeline.py"
SPIRE_PATH = PROJECT_DIR / "spire_fai_markers.py"
POPPLER_BIN = Path(
    "/Users/macsuper/.cache/codex-runtimes/codex-primary-runtime/"
    "dependencies/bin/override"
)

_STAGE1_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stage1-modules")
_STAGE1_PENDING: dict[str, int] = {}
_STAGE1_LOCK = threading.Lock()


def stage1_pending(run_id: str) -> int:
    with _STAGE1_LOCK:
        return _STAGE1_PENDING.get(run_id, 0)


def submit_stage1(store: ScanStore, run_id: str, page_path: Path, output_dir: Path,
                  page_index: int, page_total: int, spire_markers: Path | None,
                  *, pdf_path: Path | None = None) -> None:
    with _STAGE1_LOCK:
        _STAGE1_PENDING[run_id] = _STAGE1_PENDING.get(run_id, 0) + 1
    future = _STAGE1_EXECUTOR.submit(_run_stage1, store, run_id, page_path, output_dir,
                                     page_index, page_total, spire_markers, pdf_path=pdf_path)
    def finished(done):
        with _STAGE1_LOCK:
            remaining = _STAGE1_PENDING.get(run_id, 1) - 1
            if remaining:
                _STAGE1_PENDING[run_id] = remaining
            else:
                _STAGE1_PENDING.pop(run_id, None)
        try:
            done.result()
        except RunCancelled:
            pass
        except Exception:
            logger.exception("Stage 1 background task failed", extra={"run_id": run_id})
    future.add_done_callback(finished)


def submit_page1_metadata(
    store: ScanStore, run_id: str, modules: list[dict], output_dir: Path,
    *, pdf_path: Path | None = None, page_path: Path | None = None,
) -> None:
    with _STAGE1_LOCK:
        _STAGE1_PENDING[run_id] = _STAGE1_PENDING.get(run_id, 0) + 1
    future = _STAGE1_EXECUTOR.submit(
        _extract_page1_metadata_safely, store, run_id, modules, output_dir,
        pdf_path=pdf_path, page_path=page_path,
    )

    def finished(done):
        with _STAGE1_LOCK:
            remaining = _STAGE1_PENDING.get(run_id, 1) - 1
            if remaining:
                _STAGE1_PENDING[run_id] = remaining
            else:
                _STAGE1_PENDING.pop(run_id, None)
        try:
            done.result()
        except RunCancelled:
            pass
        except Exception:
            logger.exception("Page 1 metadata background task failed", extra={"run_id": run_id})

    future.add_done_callback(finished)


def _extract_page1_metadata_safely(
    store: ScanStore, run_id: str, modules: list[dict], output_dir: Path,
    *, pdf_path: Path | None = None, page_path: Path | None = None,
) -> None:
    ensure_active(store, run_id)
    try:
        filled = extract_page1_metadata(
            store, run_id, modules, output_dir, pdf_path=pdf_path, page_path=page_path,
        )
        if filled:
            run_log(run_id, f"page 1 metadata filled: {', '.join(filled)}")
    except RunCancelled:
        raise
    except Exception as exc:
        run_log(run_id, f"page 1 metadata extraction failed: {type(exc).__name__}: {exc}")


def _run_stage1(store: ScanStore, run_id: str, page_path: Path, output_dir: Path,
                page_index: int, page_total: int, spire_markers: Path | None,
                *, pdf_path: Path | None = None) -> None:
    ensure_active(store, run_id)
    stage_dir = output_dir / "stage1_parallel"
    stage_dir.mkdir(parents=True, exist_ok=True)
    event_path = stage_dir / "events.jsonl"
    command = build_pipeline_command(page_path, stage_dir, event_path, page_index, page_total, spire_markers)
    command.append("--stage1-only")
    with (stage_dir / "pipeline.log").open("w", encoding="utf-8") as log_handle:
        process = subprocess.Popen(command, cwd=PROJECT_DIR, env={**os.environ,
            "CLAW_VIEW_PROXY_URL": get_enabled_proxy_url() or ""}, stdout=log_handle,
            stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while process.poll() is None:
                ensure_active(store, run_id)
                time.sleep(0.25)
            ensure_active(store, run_id)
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
    ensure_active(store, run_id)
    store.save_stage1_progress(run_id, event)
    run_log(run_id, f"page {page_index}: Stage 1 modules ready")
    if page_index == 1:
        _extract_page1_metadata_safely(
            store, run_id, event.get("modules", []), output_dir, pdf_path=pdf_path, page_path=page_path,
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
    if path.stat().st_size < 5 or path.read_bytes()[:5] != b"%PDF-":
        raise ValueError("上传文件不是有效 PDF")


class RunCancelled(Exception):
    """The user requested that this run stop."""


def ensure_active(store: ScanStore, run_id: str) -> None:
    if store.cancellation_requested(run_id):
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


def render_pdf(pdf_path: Path, pages_dir: Path, store: ScanStore, run_id: str) -> list[Path]:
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
    ensure_active(store, run_id)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        while True:
            try:
                _stdout, stderr = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                ensure_active(store, run_id)
        ensure_active(store, run_id)
        if process.returncode != 0:
            raise RuntimeError(stderr.strip() or "PDF 页面渲染失败")
    finally:
        stop_process(process)
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()
    return sorted(
        pages_dir.glob("page-*.png"),
        key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
    )


def _can_reuse_markers(path: Path) -> bool:
    """Reuse cached markers on resume unless written by a legacy schema (< v2)."""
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


def prepare_spire_markers(pdf_path: Path, output: Path, store: ScanStore, run_id: str) -> Path | None:
    """Extract once per PDF in a cancellable native-library subprocess."""
    ensure_active(store, run_id)
    command = [sys.executable, str(SPIRE_PATH), str(pdf_path), "--output", str(output)]
    with (output.parent / "spire_extraction.log").open("w", encoding="utf-8") as log_handle:
        process = subprocess.Popen(command, cwd=PROJECT_DIR, stdout=log_handle, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        try:
            while process.poll() is None:
                ensure_active(store, run_id)
                time.sleep(0.25)
            ensure_active(store, run_id)
            if process.returncode == 0 and output.is_file():
                run_log(run_id, "PDF marker extraction complete")
                return output
            run_log(run_id, "PDF marker extraction unavailable; Stage 2 cannot generate FAI seeds. See spire_extraction.log")
            return None
        finally:
            stop_process(process)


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
    ]
    if spire_markers is not None:
        command.extend(["--spire-markers", str(spire_markers)])
    option_map = {
        "CLAW_VIEW_ENDPOINT": "--endpoint",
        "CLAW_VIEW_MODEL": "--model",
        "CLAW_VIEW_RECOVERY_ENDPOINT": "--recovery-endpoint",
        "CLAW_VIEW_RECOVERY_MODEL": "--recovery-model",
        "CLAW_VIEW_API_KEY": "--api-key",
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
) -> int:
    if not events_file.exists():
        return offset
    with events_file.open("r", encoding="utf-8") as handle:
        handle.seek(offset)
        while line := handle.readline():
            ensure_active(store, run_id)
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
) -> None:
    run = store.get_run(run_id)
    if not run:
        return
    run_dir = Path(run["run_dir"])
    RUNS_ACTIVE.inc()
    try:
        log = lambda message: run_log(run_id, message)
        run_log(run_id, f"run started: {run['pdf_name']}")
        ensure_active(store, run_id)
        store.update_run(run_id, status="rendering", error=None)
        pdf_path = Path(run["pdf_path"])
        validate_pdf(pdf_path)
        run_log(run_id, f"rendering PDF: {pdf_path.name}")
        render_started = time.perf_counter()
        saved_pages = sorted((run_dir / "pages").glob("page-*.png"),
                             key=lambda path: int(path.stem.rsplit("-", 1)[-1]))
        if run.get("resume_requested") and run.get("total_pages") and len(saved_pages) == run["total_pages"]:
            pages = saved_pages
        else:
            if run.get("resume_requested") and saved_pages and store.list_records(run_id):
                raise RuntimeError("已保存的页面不完整，无法安全恢复已有截图坐标")
            pages = render_pdf(pdf_path, run_dir / "pages", store, run_id)
        STAGE_DURATION.labels("render").observe(time.perf_counter() - render_started)
        if not pages:
            raise RuntimeError("PDF 中没有可处理的页面")
        run_log(
            run_id,
            f"PDF rendered: {len(pages)} page(s) in {time.perf_counter() - render_started:.1f}s",
        )
        store.update_run(run_id, status="processing", total_pages=len(pages))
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
        reused_markers = bool(run.get("resume_requested") and _can_reuse_markers(saved_markers))
        spire_markers = saved_markers if reused_markers else prepare_spire_markers(pdf_path, saved_markers, store, run_id)
        STAGE_DURATION.labels("spire_markers").observe(time.perf_counter() - hint_started)
        candidates = inspection_candidates(pages, spire_markers, check_active=lambda: ensure_active(store, run_id))
        ensure_active(store, run_id)
        if candidates is not None:
            store.prepare_inspection(run_id, candidates)
        page_issues = []

        for page_index, page_path in enumerate(pages, start=1):
            page_started = time.perf_counter()
            ensure_active(store, run_id)
            if on_record_ready:
                for record_id in store.unstarted_extractions(run_id):
                    on_record_ready(run_id, record_id)
            store.update_run(
                run_id,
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
                    submit_stage1(store, run_id, page_path, output_dir, page_index, len(pages),
                                  spire_markers, pdf_path=pdf_path)
                elif store.needs_page1_metadata(run_id):
                    submit_page1_metadata(store, run_id, existing_modules, output_dir,
                                          pdf_path=pdf_path, page_path=page_path)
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
                    env={
                        **os.environ,
                        "CLAW_VIEW_PROXY_URL": get_enabled_proxy_url() or "",
                    },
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
                        ensure_active(store, run_id)
                        offset = consume_new_events(
                            events_file, offset, store, run_id, log, on_record_ready
                        )
                        time.sleep(0.25)
                    ensure_active(store, run_id)
                    consume_new_events(events_file, offset, store, run_id, log, on_record_ready)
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
                store.update_run(run_id, error="\n".join(page_issues))
            STAGE_DURATION.labels("page_pipeline").observe(time.perf_counter() - page_started)
            # A partial pipeline result still yields valid refined rows. Continue pages.

        if page_issues and not store.list_records(run_id):
            store.update_run(run_id, status="failed", error="\n".join(page_issues))
            return
        store.update_run(run_id, status="extracting", current_page=len(pages),
                         error="\n".join(page_issues) or None)
        run_log(run_id, "page recognition complete; waiting for field extraction")
    except RunCancelled:
        run_log(run_id, "cancellation requested")
    except Exception as exc:
        store.update_run(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        run_log(run_id, f"run failed: {type(exc).__name__}: {exc}")
    finally:
        store.finish_cancellation(run_id)
        deleted_dir = store.finalize_requested_deletion(run_id)
        if deleted_dir:
            shutil.rmtree(deleted_dir, ignore_errors=True)
        RUNS_ACTIVE.dec()

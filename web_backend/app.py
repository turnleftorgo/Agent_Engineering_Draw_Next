from __future__ import annotations

import json
import hashlib
import os
import re
import shutil
import tempfile
import time
import threading
import uuid
import zipfile
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from PIL import Image, ImageDraw
from openpyxl import Workbook
from openpyxl.drawing.fill import Blip
from openpyxl.drawing.geometry import PresetGeometry2D
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.drawing.picture import PictureFrame
from openpyxl.drawing.spreadsheet_drawing import OneCellAnchor
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.utils.units import pixels_to_EMU, points_to_pixels

from .orchestrator import run_log, stage1_pending, wait_for_stage1
from .extraction import (
    cancel_queued_extractions,
    cancel_record_extraction,
    extraction_pending,
    page1_metadata_extracting_fields,
    queue_record_extraction,
    wait_for_extractions,
)
from .model_settings import CONCURRENCY
from .store import CropHistoryError, ScanStore
from .logging_config import logger, request_id_context
from .metrics import HTTP_DURATION, HTTP_REQUESTS
from .task_queue import TaskQueue
from spire_fai_markers import generate_seed_candidates, load_page_markers, select_seed_in_region


PROJECT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_DIR / "web_data"
RUNS_DIR = DATA_DIR / "runs"
BACKEND_INSTANCE_ID = uuid.uuid4().hex
STORE = ScanStore(DATA_DIR / "claw_view.sqlite3", BACKEND_INSTANCE_ID)

TASK_QUEUE = TaskQueue(STORE, DATA_DIR, lambda run_id, record_id: _queue_extraction_safely(run_id, record_id))


@asynccontextmanager
async def lifespan(_app):
    TASK_QUEUE.start()
    try:
        yield
    finally:
        TASK_QUEUE.stop()


app = FastAPI(title="Claw View local scan API", lifespan=lifespan)
cors_origins = [
    origin.strip()
    for origin in os.environ.get(
        "CLAW_VIEW_CORS_ORIGINS",
        "http://127.0.0.1:3030,http://localhost:3030",
    ).split(",")
    if origin.strip()
]
@app.middleware("http")
async def observe_http(request, call_next):
    if request.url.path == "/metrics":
        return await call_next(request)
    request_id = uuid.uuid4().hex
    context_token = request_id_context.set(request_id)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        route = getattr(request.scope.get("route"), "path", "unmatched")
        elapsed = time.perf_counter() - started
        HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
        HTTP_DURATION.labels(request.method, route).observe(elapsed)
        if route != "/api/health":
            logger.info(
                "HTTP request completed",
                extra={"event": "http_request", "method": request.method, "route": route,
                       "status_code": status, "duration_ms": round(elapsed * 1000, 1)},
            )
        request_id_context.reset(context_token)


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


_UPLOAD_MATCH_LOCK = threading.Lock()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CropUpdate(BaseModel):
    bbox: list[int]


class CropHistorySelect(BaseModel):
    index: int


class ManualAuditDetectRequest(BaseModel):
    bbox: list[int]
    module_index: int | None = None
    candidate_key: str | None = None


class RecordFieldUpdate(BaseModel):
    field: str
    value: str | None


class MetadataUpdate(BaseModel):
    field: str
    value: str | None


def public_record(record: dict[str, Any]) -> dict[str, Any]:
    value = dict(record)
    run_id = value["run_id"]
    value["crop_url"] = f"/api/runs/{run_id}/records/{value['id']}/crop"
    value["page_url"] = f"/api/runs/{run_id}/pages/{value['page_index']}"
    for key in ("model_crop_path", "user_crop_path", "effective_crop_path", "source_page_path"):
        value.pop(key, None)
    return value


def _configured_capacity() -> int:
    return int(getattr(TASK_QUEUE, "max_concurrent_runs", CONCURRENCY.max_concurrent_runs))


def _notify_queue_new_work() -> None:
    TASK_QUEUE.wakeup.set()
    prescan_wakeup = getattr(TASK_QUEUE, "prescan_wakeup", None)
    if prescan_wakeup is not None:
        prescan_wakeup.set()


def _schedule_orphan_deletion_cleanup(run_id: str, resolved_run_dir: Path) -> None:
    """Finish deleting a non-slot run once its in-flight extraction/Stage 1 work exits."""
    def cleanup() -> None:
        wait_for_stage1(run_id, timeout=60.0)
        wait_for_extractions(run_id, timeout=60.0)
        deleted = STORE.finalize_requested_deletion(run_id)
        if deleted:
            target = Path(deleted).resolve()
            if target.parent == RUNS_DIR.resolve():
                shutil.rmtree(target, ignore_errors=True)

    threading.Thread(target=cleanup, name=f"delete-run-{run_id[:8]}", daemon=True).start()


@app.get("/api/health")
def health() -> dict[str, Any]:
    if not TASK_QUEUE.thread or not TASK_QUEUE.thread.is_alive() or TASK_QUEUE.stopping.is_set():
        raise HTTPException(status_code=503, detail="PDF 调度器不可用")
    capacity = _configured_capacity()
    active_fn = getattr(TASK_QUEUE, "active_run_count", None)
    active = int(active_fn()) if callable(active_fn) else STORE.active_run_count()
    queued = STORE.queued_run_count()
    return {
        "status": "ok",
        "backend_instance_id": BACKEND_INSTANCE_ID,
        "max_concurrent_runs": capacity,
        "active_runs": active,
        "available_slots": max(0, capacity - active),
        "queued_runs": queued,
        "model_concurrency_limit": capacity * 3,
    }


@app.post("/api/runs")
def create_run(pdf: UploadFile = File(...)) -> dict[str, Any]:
    if not TASK_QUEUE.thread or not TASK_QUEUE.thread.is_alive() or TASK_QUEUE.stopping.is_set():
        raise HTTPException(status_code=503, detail="PDF 调度器不可用")
    if not pdf.filename or not pdf.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="请选择 PDF 文件")
    run_id = uuid.uuid4().hex
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    pdf_path = run_dir / "source.pdf"
    try:
        limit = int(os.environ.get("CLAW_VIEW_MAX_PDF_BYTES", str(256 * 1024 * 1024)))
        size = 0
        digest = hashlib.sha256()
        with pdf_path.open("wb") as destination:
            while chunk := pdf.file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail="PDF 文件超过大小限制")
                digest.update(chunk)
                destination.write(chunk)
        with pdf_path.open("rb") as source:
            is_pdf = source.read(5) == b"%PDF-"
        if not is_pdf:
            raise HTTPException(status_code=400, detail="上传文件不是有效 PDF")
        with _UPLOAD_MATCH_LOCK:
            existing = STORE.latest_matching_pdf(digest.hexdigest())
            if existing:
                shutil.rmtree(run_dir, ignore_errors=True)
                return {"run_id": existing["id"], "status": existing["status"],
                        "backend_instance_id": BACKEND_INSTANCE_ID, "restored": True}
            STORE.create_run(run_id, pdf.filename, pdf_path, run_dir, digest.hexdigest())
    except Exception:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    logger.info("PDF accepted", extra={"event": "pdf_accepted", "run_id": run_id})
    _notify_queue_new_work()
    run_log(run_id, f"frontend uploaded PDF: {pdf.filename}", component="API")
    return {
        "run_id": run_id,
        "status": "queued",
        "backend_instance_id": BACKEND_INSTANCE_ID,
        "restored": False,
    }


@app.post("/api/runs/{run_id}/resume")
def resume_run(run_id: str) -> dict[str, str]:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    if stage1_pending(run_id) or extraction_pending(run_id) or STORE.is_attempt_active(run_id):
        raise HTTPException(status_code=409, detail="上一轮页面处理仍在结束，请稍后重试")
    if not Path(run['pdf_path']).is_file():
        raise HTTPException(status_code=404, detail="原 PDF 文件不存在，无法继续")
    if run['status'] not in {'cancelled', 'interrupted', 'partial_failed', 'failed'}:
        raise HTTPException(status_code=409, detail="当前任务状态无法继续")
    cancel_queued_extractions(run_id)
    if not STORE.resume_run(run_id):
        raise HTTPException(status_code=409, detail="当前任务状态无法继续")
    _notify_queue_new_work()
    return {"status": "queued"}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    capacity = _configured_capacity()
    run = STORE.get_run_snapshot(run_id, max_concurrent_runs=capacity)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    queue_wait = run.get("queue_wait")
    if run["status"] == "queued":
        run["queue_position"] = queue_wait["ahead_total"] if queue_wait is not None else STORE.queue_ahead(run_id)
    else:
        run["queue_position"] = None
    run.pop("pdf_path", None)
    run.pop("run_dir", None)
    run.pop("browser_id", None)  # Existing databases may retain the retired column.
    run["records"] = [public_record(item) for item in run["records"]]
    progress = run["progress"]
    pending_auto = int(progress.pop("pending_auto_extractions", 0))
    pending_stage1 = stage1_pending(run_id)
    progress["stage1_pending"] = pending_stage1
    progress["finalizing_metadata"] = bool(
        run["status"] in {"extracting", "completed", "partial_failed"}
        and pending_stage1 > 0
        and pending_auto == 0
    )
    progress["metadata_extracting_fields"] = (
        []
        if run["status"] in {"cancelling", "cancelled"}
        else page1_metadata_extracting_fields(run_id)
    )
    for page in progress["pages"]:
        page_index = page["page_index"]
        page["overview_url"] = f"/api/runs/{run_id}/progress/{page_index}/overview"
        for module_index, stage1_module in enumerate(page["stage1_modules"], start=1):
            stage1_module["crop_url"] = (
                f"/api/runs/{run_id}/progress/{page_index}/modules/"
                f"{module_index}/source"
            )
        for module in page["stage2_modules"].values():
            module["visualization_url"] = (
                f"/api/runs/{run_id}/progress/{page_index}/modules/"
                f"{module['module_index']}"
            )
            module.pop("visualization_path", None)
    return run


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str) -> dict[str, str]:
    status = STORE.request_cancellation(
        run_id, has_background_stage1=stage1_pending(run_id) > 0,
    )
    if status is None:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    if status in {"cancelling", "cancelled"}:
        cancel_queued_extractions(run_id)
        _notify_queue_new_work()
    return {"status": status}


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str) -> dict[str, str]:
    existing_run = STORE.get_run(run_id)
    if existing_run is None:
        return {"status": "not_found"}
    resolved_run_dir = Path(existing_run["run_dir"]).resolve()
    if resolved_run_dir.parent != RUNS_DIR.resolve():
        raise HTTPException(status_code=400, detail="扫描缓存路径无效")
    background_busy = bool(
        stage1_pending(run_id) > 0
        or extraction_pending(run_id)
        or STORE.is_attempt_active(run_id)
    )
    run_dir, deferred = STORE.request_run_deletion(run_id, defer=background_busy)
    if run_dir is None:
        return {"status": "not_found"}
    if deferred:
        cancel_queued_extractions(run_id)
        _notify_queue_new_work()
        if not STORE.is_attempt_active(run_id):
            _schedule_orphan_deletion_cleanup(run_id, resolved_run_dir)
    else:
        shutil.rmtree(resolved_run_dir, ignore_errors=True)
    return {"status": "scheduled" if deferred else "deleted"}


@app.patch("/api/runs/{run_id}/records/{record_id}")
def update_record(run_id: str, record_id: str, request: RecordFieldUpdate) -> dict[str, Any]:
    if not STORE.get_record(run_id, record_id):
        raise HTTPException(status_code=404, detail="检验记录不存在")
    try:
        record = STORE.update_record_fields(run_id, record_id, {request.field: request.value})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return public_record(record) if record else {}


@app.delete("/api/runs/{run_id}/records/{record_id}")
def delete_record(run_id: str, record_id: str) -> dict[str, str]:
    deleted = STORE.delete_record(run_id, record_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    cancelled = cancel_record_extraction(record_id)
    run_log(
        run_id,
        f"frontend deleted record: record={record_id}, fai={deleted.get('fai') or '—'}, cancelled_queued={cancelled}",
        component="API",
    )
    return {"status": "deleted", "record_id": record_id}


@app.post("/api/runs/{run_id}/pages/{page_index}/audit/detect")
def detect_manual_audit_record(
    run_id: str, page_index: int, request: ManualAuditDetectRequest
) -> dict[str, Any]:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    if run["status"] in {"cancelling", "cancelled"}:
        raise HTTPException(status_code=409, detail="任务已取消，无法识别截图")
    if len(request.bbox) != 4:
        raise HTTPException(status_code=422, detail="bbox 必须有四个整数")
    pages = sorted(
        (Path(run["run_dir"]) / "pages").glob("page-*.png"),
        key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
    )
    if page_index < 1 or page_index > len(pages):
        raise HTTPException(status_code=404, detail="PDF 页面不存在")
    page_path = pages[page_index - 1]
    with Image.open(page_path) as loaded:
        page = loaded.convert("RGB")
    width, height = page.size
    x1, y1, x2, y2 = [round(float(value)) for value in request.bbox]
    x1, x2 = sorted((max(0, min(width, x1)), max(0, min(width, x2))))
    y1, y2 = sorted((max(0, min(height, y1)), max(0, min(height, y2))))
    if x2 - x1 < 12 or y2 - y1 < 12:
        raise HTTPException(status_code=422, detail="手动画框区域过小")

    # A unique PDF marker is a targeting hint, not a prerequisite for saving a manual row.
    bbox = [x1, y1, x2, y2]
    hints = load_page_markers(Path(run["run_dir"]) / "spire_markers.json", page_index, page.size)
    try:
        plan = generate_seed_candidates(hints, page.size)
        seed = select_seed_in_region(plan["candidates"], bbox)
    except (ValueError, KeyError):
        seed = None
    marker_bbox = None
    if seed:
        marker_bbox = [round(v) for v in seed["marker_bbox_full_image"]]
        bbox = [min(x1, marker_bbox[0]), min(y1, marker_bbox[1]),
                max(x2, marker_bbox[2]), max(y2, marker_bbox[3])]

    progress = STORE.get_progress(run_id)
    page_progress = next((item for item in progress["pages"] if item["page_index"] == page_index), None)
    modules = page_progress["stage1_modules"] if page_progress else []
    module_index = request.module_index if request.module_index and 1 <= request.module_index <= len(modules) else 0
    if not module_index:
        best_overlap = 0
        for index, module in enumerate(modules, start=1):
            box = module.get("bbox_pixels")
            if not isinstance(box, list) or len(box) != 4:
                continue
            overlap = max(0, min(bbox[2], box[2]) - max(bbox[0], box[0])) * max(
                0, min(bbox[3], box[3]) - max(bbox[1], box[1])
            )
            if overlap > best_overlap:
                best_overlap, module_index = overlap, index

    candidate_key = request.candidate_key or f"manual_{uuid.uuid4().hex}"
    if not re.fullmatch(r"manual[-_][A-Za-z0-9_-]{1,93}", candidate_key):
        candidate_key = "manual_" + hashlib.sha256(candidate_key.encode()).hexdigest()
    # Concurrent submissions may share an idempotency key. Never overwrite the winner's PNG.
    crop_path = Path(run["run_dir"]) / "manual_crops" / f"p{page_index}-{uuid.uuid4().hex}.png"
    crop_path.parent.mkdir(parents=True, exist_ok=True)
    crop = page.crop(tuple(bbox))
    if marker_bbox:
        mx1, my1, mx2, my2 = marker_bbox
        pad_marker = max(3, round(max(mx2 - mx1, my2 - my1) * 0.08))
        ImageDraw.Draw(crop).rectangle(
            (max(0, mx1 - bbox[0] - pad_marker), max(0, my1 - bbox[1] - pad_marker),
             min(crop.width - 1, mx2 - bbox[0] + pad_marker), min(crop.height - 1, my2 - bbox[1] + pad_marker)),
            outline=(220, 0, 0), width=max(2, round(min(crop.size) * 0.004)),
        )
    crop.save(crop_path)
    record_id = STORE.create_manual_record(run_id, {
        "candidate_key": candidate_key,
        "page_index": page_index,
        "module_index": module_index,
        "module": f"MODULE {module_index}" if module_index else None,
        "page_width": width,
        "page_height": height,
        "bbox": bbox,
        "marker_bbox": marker_bbox,
        "fai": seed["fai_number"] if seed else None,
        "spc": None,
        "description": None,
        "crop_path": str(crop_path.resolve()),
        "source_page_path": str(page_path.resolve()),
    })
    record = STORE.get_record(run_id, record_id)
    if not record or record["model_crop_path"] != str(crop_path.resolve()):
        crop_path.unlink(missing_ok=True)
        if not record:
            raise HTTPException(status_code=404, detail="检验记录不存在")
        if record["model_bbox"] != bbox:
            raise HTTPException(status_code=409, detail="手动选框编号已用于其他区域，请重新框选")
        if record["extraction_status"] != "not_started":
            return public_record(record)
    _queue_extraction_safely(run_id, record_id, priority=True)
    return _current_public_record(run_id, record_id)


def _current_public_record(run_id: str, record_id: str) -> dict[str, Any]:
    record = STORE.get_record(run_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    return public_record(record)


@app.post("/api/runs/{run_id}/records/{record_id}/extraction/retry")
def retry_manual_extraction(run_id: str, record_id: str) -> dict[str, Any]:
    record = _current_public_record(run_id, record_id)
    if STORE.cancellation_requested(run_id):
        raise HTTPException(status_code=409, detail="任务已取消，无法识别截图")
    if record["is_manual"] and record["extraction_status"] in {"queued", "processing"}:
        return record
    if not record["is_manual"] or record["extraction_status"] not in {"failed", "needs_review"}:
        raise HTTPException(status_code=409, detail="当前记录无法重新识别")
    _queue_extraction_safely(run_id, record_id, priority=True, retry_version=record["crop_version"])
    return _current_public_record(run_id, record_id)


@app.patch("/api/runs/{run_id}/metadata")
def update_metadata(run_id: str, request: MetadataUpdate) -> dict[str, str]:
    if not STORE.get_run(run_id):
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    try:
        STORE.update_run_metadata(run_id, request.field, request.value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "ok"}


class NamedExcelImage(ExcelImage):
    """ExcelImage subclass that stores its media under a custom /xl/media/ filename."""

    def __init__(self, img: str | Path, media_name: str) -> None:
        super().__init__(str(img))
        self._media_name = media_name

    @property
    def path(self) -> str:
        return f"/xl/media/{self._media_name}"


def _export_base_name(pdf_name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(pdf_name).stem).strip("._") or "inspection"


def _sanitize_export_stem(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", text)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return cleaned[:80].strip("._")


def _sanitize_media_stem(stem: str, fallback: str) -> str:
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem)
    ascii_stem = re.sub(r"_+", "_", ascii_stem).strip("._")
    ascii_stem = ascii_stem[:80].strip("._")
    return ascii_stem or fallback


def _allocate_unique_name(stem: str, ext: str, used_keys: set[str]) -> str:
    candidate = f"{stem}.{ext}"
    if candidate.casefold() not in used_keys:
        used_keys.add(candidate.casefold())
        return candidate
    suffix = 2
    while True:
        candidate = f"{stem}_{suffix}.{ext}"
        if candidate.casefold() not in used_keys:
            used_keys.add(candidate.casefold())
            return candidate
        suffix += 1


def _resolve_record_crop_path(run_dir: Path, record: dict[str, Any]) -> Path | None:
    raw_path = record.get("effective_crop_path")
    if not raw_path:
        return None
    try:
        image_path = Path(raw_path).resolve()
    except OSError:
        return None
    if run_dir not in image_path.parents or not image_path.is_file():
        return None
    return image_path


def _plan_export_images(
    run: dict[str, Any], records: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Assign unified SPC-first export names shared by Excel and the ZIP archive."""
    run_dir = Path(run["run_dir"]).resolve()
    used_export_keys: set[str] = set()
    used_media_keys: set[str] = set()
    planned: dict[str, dict[str, Any]] = {}
    for number, record in enumerate(records, start=1):
        image_path = _resolve_record_crop_path(run_dir, record)
        if image_path is None:
            continue
        spc_stem = _sanitize_export_stem(record.get("spc"))
        fai_stem = _sanitize_export_stem(record.get("fai"))
        row_fallback = f"ROW_{number:03d}"
        if spc_stem:
            stem = spc_stem
        elif fai_stem:
            stem = fai_stem if fai_stem.upper().startswith("FAI_") else f"FAI_{fai_stem}"
        else:
            stem = row_fallback
        ext = image_path.suffix.lstrip(".").lower() or "png"
        export_name = _allocate_unique_name(stem, ext, used_export_keys)
        ascii_fai = _sanitize_media_stem(fai_stem, "")
        media_fallback = (
            (ascii_fai if ascii_fai.upper().startswith("FAI_") else f"FAI_{ascii_fai}")
            if ascii_fai
            else row_fallback
        )
        media_stem = _sanitize_media_stem(stem, media_fallback)
        if media_stem == stem and export_name.casefold() not in used_media_keys:
            media_name = export_name
            used_media_keys.add(media_name.casefold())
        else:
            media_name = _allocate_unique_name(media_stem, ext, used_media_keys)
        planned[record["id"]] = {
            "path": image_path,
            "export_name": export_name,
            "media_name": media_name,
        }
    return planned


def _build_named_excel_image(
    image_path: Path,
    cell_ref: str,
    pic_id: int,
    display_name: str,
    media_name: str,
    max_width: float = 250,
    max_height: float = 48,
    *,
    cell_width_px: float,
    cell_height_px: float,
) -> tuple[NamedExcelImage, OneCellAnchor]:
    image = NamedExcelImage(image_path, media_name)
    if image.width and image.height:
        scale = min(max_width / image.width, max_height / image.height)
        image.width *= scale
        image.height *= scale
    row_idx, col_idx = coordinate_to_tuple(cell_ref.upper())
    anchor = OneCellAnchor()

    # 计算图片水平和垂直居中的偏移量
    offset_x = max(0, (cell_width_px - image.width) / 2)
    offset_y = max(0, (cell_height_px - image.height) / 2)

    # 将像素偏移量转换为 Excel 使用的 EMU 单位
    anchor._from.colOff = pixels_to_EMU(offset_x)
    anchor._from.rowOff = pixels_to_EMU(offset_y)

    anchor._from.row = row_idx - 1
    anchor._from.col = col_idx - 1

    anchor.ext.width = pixels_to_EMU(image.width)
    anchor.ext.height = pixels_to_EMU(image.height)
    pic = PictureFrame()
    pic.nvPicPr.cNvPr.id = pic_id
    pic.nvPicPr.cNvPr.name = display_name
    pic.nvPicPr.cNvPr.descr = display_name
    pic.blipFill.blip = Blip(cstate="print")
    pic.spPr.prstGeom = PresetGeometry2D(prst="rect")
    pic.spPr.ln = None
    anchor.pic = pic
    return image, anchor


@app.get("/api/runs/{run_id}/export.xlsx")
def export_run_xlsx(run_id: str) -> StreamingResponse:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    records = STORE.list_records(run_id)
    planned_images = _plan_export_images(run, records)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Inspection"
    headers = [
        "No.", "Project", "Revision", "Author", "Date", "Module", "Page",
        "FAI", "SPC", "Description", "Nominal", "USL", "LSL", "100%",
        "DC", "Points", "SPC截图",
    ]
    sheet.append(headers)
    header_fill = PatternFill("solid", fgColor="A8C7E4")
    thin = Side(style="thin", color="222222")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True, size=10)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
    widths = [7, 18, 14, 18, 13, 24, 9, 9, 12, 34, 14, 10, 10, 10, 10, 22, 38]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width
    pic_id = 0
    for number, record in enumerate(records, start=1):
        row = number + 1
        sheet.append([
            number, record.get("project"), record.get("revision"), record.get("author"),
            record.get("drawing_date"), record.get("module"), f"page {record['page_index']}",
            record.get("fai"), record.get("spc"), record.get("description"),
            record.get("nominal"), record.get("usl"), record.get("lsl"),
            record.get("hundred_percent"), record.get("dc"), record.get("points"), None,
        ])
        sheet.row_dimensions[row].height = 52
        for cell in sheet[row]:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        image_item = planned_images.get(record["id"])
        if image_item is not None:
            pic_id += 1
            image, anchor = _build_named_excel_image(
                image_item["path"],
                f"Q{row}",
                pic_id,
                image_item["export_name"],
                image_item["media_name"],
                cell_width_px=round(sheet.column_dimensions["Q"].width * 7),
                cell_height_px=points_to_pixels(sheet.row_dimensions[row].height),
            )
            sheet.add_image(image, anchor)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    base_name = _export_base_name(run["pdf_name"])
    filename = f"{base_name}_inspection.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/api/runs/{run_id}/export-images.zip")
def export_run_images_zip(run_id: str) -> StreamingResponse:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    records = STORE.list_records(run_id)
    planned_images = _plan_export_images(run, records)
    if not planned_images:
        raise HTTPException(status_code=404, detail="当前任务没有可导出的截图文件")
    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    try:
        with zipfile.ZipFile(spool, mode="w", compression=zipfile.ZIP_STORED) as archive:
            for item in planned_images.values():
                archive.write(item["path"], arcname=item["export_name"])
        content_length = spool.tell()
        spool.seek(0)
    except Exception:
        spool.close()
        raise

    def iter_archive():
        try:
            while chunk := spool.read(64 * 1024):
                yield chunk
        finally:
            spool.close()

    base_name = _export_base_name(run["pdf_name"])
    filename = f"{base_name}_images.zip"
    run_log(run_id, f"exported images archive: {len(planned_images)} image(s)", component="API")
    return StreamingResponse(
        iter_archive(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename={filename}; filename*=UTF-8''{quote(filename)}",
            "Content-Length": str(content_length),
        },
    )


@app.get("/api/runs/{run_id}/progress/{page_index}/modules/{module_index}/source")
def get_stage1_module_crop(run_id: str, page_index: int, module_index: int) -> FileResponse:
    """Return the Stage 1 module crop even before Stage 2 FAI detection finishes."""
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    with STORE.connect() as db:
        row = db.execute(
            """SELECT stage1_modules FROM page_progress
            WHERE run_id = ? AND page_index = ?""",
            (run_id, page_index),
        ).fetchone()
    modules = json.loads(row[0]) if row else []
    if module_index < 1 or module_index > len(modules):
        raise HTTPException(status_code=404, detail="模块不存在")
    crop_path = modules[module_index - 1].get("crop_path")
    if not crop_path:
        raise HTTPException(status_code=404, detail="模块截图尚未生成")
    path = (Path(run["run_dir"]) / "pipeline" / f"page_{page_index:04d}" / crop_path).resolve()
    if Path(run["run_dir"]).resolve() not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="模块截图不存在")
    return FileResponse(path, media_type="image/png")


@app.get("/api/runs/{run_id}/pages/{page_index}")
def get_page(run_id: str, page_index: int) -> FileResponse:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    pages = sorted(
        (Path(run["run_dir"]) / "pages").glob("page-*.png"),
        key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
    )
    if page_index < 1 or page_index > len(pages):
        raise HTTPException(status_code=404, detail="PDF 页面不存在")
    return FileResponse(pages[page_index - 1], media_type="image/png")


@app.get("/api/runs/{run_id}/records/{record_id}/crop")
def get_crop(run_id: str, record_id: str) -> FileResponse:
    record = STORE.get_record(run_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    path = Path(record["effective_crop_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="截图文件不存在")
    return FileResponse(path, media_type="image/png")


@app.get("/api/runs/{run_id}/progress/{page_index}/overview")
def get_overview(run_id: str, page_index: int) -> FileResponse:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    with STORE.connect() as db:
        row = db.execute(
            """SELECT overview_path FROM page_progress
            WHERE run_id = ? AND page_index = ?""",
            (run_id, page_index),
        ).fetchone()
    if not row or not row[0] or not Path(row[0]).is_file():
        raise HTTPException(status_code=404, detail="Stage 1 总览尚未生成")
    path = Path(row[0]).resolve()
    if Path(run["run_dir"]).resolve() not in path.parents:
        raise HTTPException(status_code=403, detail="无权访问该文件")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/runs/{run_id}/progress/{page_index}/modules/{module_index}")
def get_module_visualization(run_id: str, page_index: int, module_index: int) -> FileResponse:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    with STORE.connect() as db:
        row = db.execute(
            """SELECT stage2_modules FROM page_progress
            WHERE run_id = ? AND page_index = ?""",
            (run_id, page_index),
        ).fetchone()
    modules = json.loads(row[0]) if row else {}
    module = modules.get(str(module_index))
    path = Path(module["visualization_path"]).resolve() if module and module.get("visualization_path") else None
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="模块 FAI 总览尚未生成")
    if Path(run["run_dir"]).resolve() not in path.parents:
        raise HTTPException(status_code=403, detail="无权访问该文件")
    return FileResponse(path, media_type="image/jpeg")


@app.put("/api/runs/{run_id}/records/{record_id}/crop")
def update_crop(run_id: str, record_id: str, request: CropUpdate) -> dict[str, Any]:
    record = STORE.get_record(run_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    if len(request.bbox) != 4:
        raise HTTPException(status_code=422, detail="bbox 必须有四个整数")
    x1, y1, x2, y2 = request.bbox
    width, height = int(record["page_width"]), int(record["page_height"])
    x1, x2 = sorted((max(0, min(width, x1)), max(0, min(width, x2))))
    y1, y2 = sorted((max(0, min(height, y1)), max(0, min(height, y2))))
    if x2 - x1 < 8 or y2 - y1 < 8:
        raise HTTPException(status_code=422, detail="截图区域过小")

    # Keep the Stage 2 FAI marker in every user-adjusted crop so its red frame
    # and identity context remain available to both the user and Qwen.
    marker_bbox = record.get("marker_bbox")
    marker_rect: tuple[int, int, int, int] | None = None
    if isinstance(marker_bbox, list) and len(marker_bbox) == 4:
        mx1, my1, mx2, my2 = (
            max(0, min(width, round(float(value)))) for value in marker_bbox
        )
        if mx1 < mx2 and my1 < my2:
            marker_rect = (mx1, my1, mx2, my2)
            marker_pad = max(3, round(max(mx2 - mx1, my2 - my1) * 0.08))
            x1 = max(0, min(x1, mx1 - marker_pad))
            y1 = max(0, min(y1, my1 - marker_pad))
            x2 = min(width, max(x2, mx2 + marker_pad))
            y2 = min(height, max(y2, my2 + marker_pad))

    final_bbox = [x1, y1, x2, y2]
    current_effective_path = Path(record["effective_crop_path"])
    if record.get("effective_bbox") == final_bbox and current_effective_path.is_file():
        return public_record(record)

    source_path = Path(record["source_page_path"])
    run = STORE.get_run(run_id)
    if not run or not source_path.is_file():
        raise HTTPException(status_code=404, detail="原始 PDF 页面不存在")
    revision_dir = Path(run["run_dir"]) / "user_crops"
    revision_dir.mkdir(parents=True, exist_ok=True)
    crop_path = revision_dir / f"{record_id}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}.png"
    with Image.open(source_path) as image:
        crop = image.convert("RGB").crop((x1, y1, x2, y2))
        if marker_rect is not None:
            mx1, my1, mx2, my2 = marker_rect
            marker_pad = max(3, round(max(mx2 - mx1, my2 - my1) * 0.08))
            left = max(0, mx1 - x1 - marker_pad)
            top = max(0, my1 - y1 - marker_pad)
            right = min(crop.width - 1, mx2 - x1 + marker_pad)
            bottom = min(crop.height - 1, my2 - y1 + marker_pad)
            if left < right and top < bottom:
                stroke = max(2, round(min(crop.size) * 0.004))
                ImageDraw.Draw(crop).rectangle(
                    (left, top, right, bottom), outline=(220, 0, 0), width=stroke
                )
        crop.save(crop_path)
    crop_sha256 = hashlib.sha256(crop_path.read_bytes()).hexdigest()
    new_version = STORE.save_user_crop(record_id, final_bbox, crop_path, crop_sha256=crop_sha256)
    cancel_record_extraction(record_id, before_version=new_version)
    queued = _queue_extraction_safely(run_id, record_id, priority=True, expected_version=new_version)
    updated = STORE.get_record(run_id, record_id)
    run_log(
        run_id,
        f"frontend saved crop override: record={record_id}, bbox={final_bbox}",
        component="API",
    )
    if queued:
        run_log(run_id, f"Qwen extraction queued after crop save: record={record_id}", component="API")
    return public_record(updated) if updated else {}


@app.post("/api/runs/{run_id}/records/{record_id}/crop/history")
def select_crop_history(
    run_id: str, record_id: str, request: CropHistorySelect
) -> dict[str, Any]:
    run = STORE.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    try:
        updated, interrupted_active = STORE.select_crop_revision(
            run_id, record_id, request.index, Path(run["run_dir"])
        )
    except CropHistoryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    cancelled = (
        cancel_record_extraction(record_id, before_version=int(updated["crop_version"]))
        if interrupted_active
        else 0
    )
    run_log(
        run_id,
        f"frontend switched crop history: record={record_id}, index={request.index}, cancelled_queued={cancelled}",
        component="API",
    )
    return public_record(updated)


def _queue_extraction_safely(
    run_id: str, record_id: str, *, priority: bool = False,
    retry_version: int | None = None, expected_version: int | None = None,
) -> bool:
    try:
        return queue_record_extraction(
            STORE, run_id, record_id,
            priority=priority, retry_version=retry_version, expected_version=expected_version,
        )
    except Exception as exc:
        record = STORE.get_record(run_id, record_id)
        if record:
            STORE.set_extraction_status(
                record_id,
                int(record.get("crop_version") or 0),
                "failed",
                error=f"{type(exc).__name__}: {exc}",
            )
        run_log(
            run_id,
            f"Qwen extraction could not be queued for {record_id}: {type(exc).__name__}: {exc}",
            component="API",
        )
        return False


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "web_backend.app:app",
        host="127.0.0.1",
        port=int(os.environ.get("CLAW_VIEW_BACKEND_PORT", "8010")),
        reload=True,
        access_log=False,
    )

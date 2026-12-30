from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.drawing.fill import Blip
from openpyxl.drawing.geometry import PresetGeometry2D
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.drawing.picture import PictureFrame
from openpyxl.drawing.spreadsheet_drawing import OneCellAnchor
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.utils.units import pixels_to_EMU, points_to_pixels
from PIL import Image, ImageDraw
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from spire_fai_markers import generate_seed_candidates, load_page_markers, select_seed_in_region

from .auth import (
    AuthError,
    SessionIdentity,
    establish_session,
    guest_ttl_seconds,
    read_session_from_request,
    revoke_session,
)
from .extraction import (
    cancel_queued_extractions,
    cancel_record_extraction,
    extraction_pending,
    page1_metadata_extracting_fields,
    queue_record_extraction,
    wait_for_extractions,
)
from .logging_config import (
    actor_context,
    get_ops_log_path,
    logger,
    read_ops_logs,
    request_id_context,
    set_actor_context,
)
from .metrics import HTTP_DURATION, HTTP_REQUESTS
from .model_settings import CONCURRENCY
from .orchestrator import run_log, stage1_pending, wait_for_stage1
from .postgres import DocumentEventHub
from .store import CropHistoryError, ScanStore, VersionConflictError
from .task_queue import TaskQueue


PROJECT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_DIR / "web_data"
RUNS_DIR = DATA_DIR / "runs"
GUEST_RUNS_DIR = DATA_DIR / "guest_runs"
BACKEND_INSTANCE_ID = uuid.uuid4().hex
DATABASE_URL = os.environ.get("CLAW_VIEW_DATABASE_URL", "").strip() or None

EVENT_HUB = DocumentEventHub(DATABASE_URL)
STORE: ScanStore | None = (
    ScanStore(
        DATA_DIR / "claw_view.sqlite3",
        BACKEND_INSTANCE_ID,
        database_url=DATABASE_URL,
        event_hub=EVENT_HUB,
    )
    if DATABASE_URL
    else None
)
GUEST_STORE = ScanStore(DATA_DIR / "guest_tmp" / "guest.sqlite3", BACKEND_INSTANCE_ID)


def _queue_extraction_for_store(target_store: ScanStore, run_id: str, record_id: str) -> None:
    _queue_extraction_safely(target_store, run_id, record_id)


TASK_QUEUE = TaskQueue(
    STORE,
    DATA_DIR,
    _queue_extraction_for_store,
    guest_store=GUEST_STORE,
    guest_runs_subdir="guest_runs",
    guest_ttl_seconds=guest_ttl_seconds(),
)


@asynccontextmanager
async def lifespan(_app):
    EVENT_HUB.start()
    TASK_QUEUE.start()
    try:
        yield
    finally:
        TASK_QUEUE.stop()
        EVENT_HUB.stop()
        if STORE is not None:
            STORE.close()
        GUEST_STORE.close()


app = FastAPI(title="Claw View API", lifespan=lifespan)

cors_origins = [
    origin.strip()
    for origin in os.environ.get(
        "CLAW_VIEW_CORS_ORIGINS",
        "http://127.0.0.1:3030,http://localhost:3030",
    ).split(",")
    if origin.strip() and origin.strip() != "*"
]


_QUIET_OPS_GET_ROUTES = frozenset({
    "/api/health",
    "/api/auth/me",
    "/api/runs/{run_id}",
    "/api/admin/logs",
    "/api/admin/logs/runs/{run_id}",
    "/api/runs/{run_id}/pages/{page_index}",
    "/api/runs/{run_id}/records/{record_id}/crop",
    "/api/runs/{run_id}/progress/{page_index}/overview",
    "/api/runs/{run_id}/progress/{page_index}/modules/{module_index}",
    "/api/runs/{run_id}/progress/{page_index}/modules/{module_index}/source",
})


@app.middleware("http")
async def observe_http(request: Request, call_next):
    if request.url.path == "/metrics":
        return await call_next(request)
    request_id = uuid.uuid4().hex
    context_token = request_id_context.set(request_id)
    actor_token = actor_context.set({})
    started = time.perf_counter()
    status = 500
    unhandled_exc: Exception | None = None
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "private, no-store")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response
    except Exception as exc:
        unhandled_exc = exc
        raise
    finally:
        route = getattr(request.scope.get("route"), "path", "unmatched")
        elapsed = time.perf_counter() - started
        HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
        HTTP_DURATION.labels(request.method, route).observe(elapsed)
        if route != "/api/health" or status >= 400:
            is_noisy_ok = request.method == "GET" and route in _QUIET_OPS_GET_ROUTES and status < 400
            extra = {
                "event": "http_request",
                "component": "API",
                "method": request.method,
                "route": route,
                "status_code": status,
                "duration_ms": round(elapsed * 1000, 1),
                "ops_log": not is_noisy_ok,
            }
            if status >= 500:
                exc_info = (
                    (type(unhandled_exc), unhandled_exc, unhandled_exc.__traceback__)
                    if unhandled_exc is not None
                    else None
                )
                logger.error("HTTP request failed", extra=extra, exc_info=exc_info)
            elif status >= 400:
                logger.warning("HTTP request rejected", extra=extra)
            else:
                logger.info("HTTP request completed", extra=extra)
        actor_context.reset(actor_token)
        request_id_context.reset(context_token)


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(content=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


_UPLOAD_MATCH_LOCK = threading.Lock()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-Claw-Context", "X-Claw-Version", "X-Claw-Proxy-Secret"],
)


class SessionInitRequest(BaseModel):
    jwt: str | None = None
    username: str | None = None
    user_name: str | None = None
    display_name: str | None = None
    email: str | None = None
    groups: str | list[str] | None = None
    user: str | None = None
    theme: str | None = None


class CropUpdate(BaseModel):
    bbox: list[int]
    expected_row_version: int | None = None


class CropHistorySelect(BaseModel):
    index: int
    expected_row_version: int | None = None


class ManualAuditDetectRequest(BaseModel):
    bbox: list[int]
    module_index: int | None = None
    candidate_key: str | None = None


class RecordFieldUpdate(BaseModel):
    field: str
    value: str | None
    expected_version: int | None = None


class MetadataUpdate(BaseModel):
    field: str
    value: str | None
    expected_version: int | None = None


class VerifyDocumentRequest(BaseModel):
    status: str = "verified"


def _parse_version_header(request: Request, explicit: int | None = None) -> int | None:
    if explicit is not None:
        return int(explicit)
    raw = (request.headers.get("x-claw-version") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="版本標頭格式無效") from exc


def _require_session(request: Request, *, require_context: bool = True) -> SessionIdentity:
    identity = read_session_from_request(
        request,
        central_store=STORE,
        data_dir=DATA_DIR,
        require_context=require_context,
    )
    if identity is None:
        raise HTTPException(status_code=401, detail="工作階段無效或已過期，請重新進入")
    set_actor_context(identity.username, is_admin=identity.is_admin, is_guest=identity.is_guest)
    return identity


def _require_admin(request: Request, *, detail: str = "僅管理員可存取運維日誌") -> SessionIdentity:
    session = _require_session(request, require_context=True)
    if not session.is_admin:
        raise HTTPException(status_code=403, detail=detail)
    return session


def _admin_zero_owner(session: SessionIdentity) -> str:
    return f"admin_zero:{(session.username or '').strip().lower()}"


def _resolve_run_context(
    request: Request, run_id: str
) -> tuple[SessionIdentity, ScanStore, Path, dict[str, Any]]:
    """Enforce strict physical separation between ephemeral SQLite and Central PostgreSQL."""
    session = _require_session(request, require_context=True)
    if session.is_guest:
        if not session.guest_session_id or not GUEST_STORE.guest_owns_run(run_id, session.guest_session_id):
            raise HTTPException(status_code=404, detail="扫描任务不存在")
        run = GUEST_STORE.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="扫描任务不存在")
        return session, GUEST_STORE, GUEST_RUNS_DIR, {
            "run": run,
            "document": None,
            "document_id": None,
            "display_filename": str(run["pdf_name"]),
            "has_personal_history": False,
            "shared_user_count": 1,
            "can_edit": True,
            "is_shared": False,
            "zero_degree_test": False,
        }

    # Admin zero-degree test runs live strictly in ephemeral local storage (zero PostgreSQL touches).
    if session.is_admin and GUEST_STORE.guest_owns_run(run_id, _admin_zero_owner(session)):
        run = GUEST_STORE.get_run(run_id)
        if run is not None:
            return session, GUEST_STORE, GUEST_RUNS_DIR, {
                "run": run,
                "document": None,
                "document_id": None,
                "display_filename": str(run["pdf_name"]),
                "has_personal_history": False,
                "shared_user_count": 1,
                "can_edit": True,
                "is_shared": False,
                "zero_degree_test": True,
            }

    if STORE is None:
        raise HTTPException(status_code=503, detail="中央資料庫 PostgreSQL 尚未啟用")
    access = STORE.get_user_run_access(
        run_id, username=session.username or "", is_admin=session.is_admin
    )
    if access is None:
        if STORE.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="扫描任务不存在")
        raise HTTPException(status_code=403, detail="無權限存取未上傳的他人圖紙")
    access["is_shared"] = True
    access["zero_degree_test"] = False
    return session, STORE, RUNS_DIR, access


def public_record(record: dict[str, Any], *, is_admin: bool = False) -> dict[str, Any]:
    value = dict(record)
    run_id = value["run_id"]
    value["crop_url"] = f"/api/runs/{run_id}/records/{value['id']}/crop"
    value["page_url"] = f"/api/runs/{run_id}/pages/{value['page_index']}"
    for key in ("model_crop_path", "user_crop_path", "effective_crop_path", "source_page_path"):
        value.pop(key, None)
    if not is_admin:
        value.pop("last_modified_by", None)
    return value


def _configured_capacity() -> int:
    return int(getattr(TASK_QUEUE, "max_concurrent_runs", CONCURRENCY.max_concurrent_runs))


def _notify_queue_new_work() -> None:
    TASK_QUEUE.wakeup.set()
    prescan_wakeup = getattr(TASK_QUEUE, "prescan_wakeup", None)
    if prescan_wakeup is not None:
        prescan_wakeup.set()


def _schedule_orphan_deletion_cleanup(
    target_store: ScanStore, runs_root: Path, run_id: str, document_id: str | None = None
) -> None:
    """Finish deleting a non-slot run once its in-flight extraction/Stage 1 work exits."""
    def cleanup() -> None:
        wait_for_stage1(run_id, timeout=60.0)
        wait_for_extractions(run_id, timeout=60.0)
        deleted = target_store.finalize_requested_deletion(run_id)
        if deleted:
            target = Path(deleted).resolve()
            if target.parent == runs_root.resolve():
                shutil.rmtree(target, ignore_errors=True)
            if document_id:
                target_store.finalize_orphan_document(document_id)

    threading.Thread(target=cleanup, name=f"delete-run-{run_id[:8]}", daemon=True).start()


def _conflict_response(exc: VersionConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content=exc.to_dict())


# ----------------------------------------------------------------------
# Health & Authentication
# ----------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict[str, Any]:
    if not TASK_QUEUE.thread or not TASK_QUEUE.thread.is_alive() or TASK_QUEUE.stopping.is_set():
        raise HTTPException(status_code=503, detail="PDF 调度器不可用")
    capacity = _configured_capacity()
    active_fn = getattr(TASK_QUEUE, "active_run_count", None)
    active = int(active_fn()) if callable(active_fn) else (
        (STORE.active_run_count() if STORE is not None else 0) + GUEST_STORE.active_run_count()
    )
    queued_fn = getattr(TASK_QUEUE, "queued_run_count", None)
    queued = int(queued_fn()) if callable(queued_fn) else (
        (STORE.queued_run_count() if STORE is not None else 0) + GUEST_STORE.queued_run_count()
    )
    return {
        "status": "ok",
        "backend_instance_id": BACKEND_INSTANCE_ID,
        "max_concurrent_runs": capacity,
        "active_runs": active,
        "available_slots": max(0, capacity - active),
        "queued_runs": queued,
        "model_concurrency_limit": capacity * 3,
        "central_db_ready": STORE is not None,
        "database_driver": (
            "postgresql" if (STORE is not None and STORE.is_postgres)
            else "sqlite" if STORE is not None
            else "guest_only"
        ),
    }


@app.post("/api/auth/session")
def init_auth_session(
    request: Request, response: Response, body: SessionInitRequest | None = None
) -> dict[str, Any]:
    payload = body.model_dump(exclude_unset=True) if body is not None else {}
    try:
        identity = establish_session(
            request,
            response,
            payload,
            central_store=STORE,
            data_dir=DATA_DIR,
        )
    except AuthError as exc:
        logger.warning(
            "Session authentication failed",
            extra={
                "event": "auth_failed",
                "component": "AUTH",
                "status_code": exc.status_code,
                "detail": exc.detail,
            },
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    set_actor_context(identity.username, is_admin=identity.is_admin, is_guest=identity.is_guest)
    if not identity.is_guest and (payload.get("jwt") or payload.get("username") or payload.get("user_name")):
        logger.info(
            "Authenticated session established",
            extra={
                "event": "auth_session_created",
                "component": "AUTH",
                "detail": {"auth_source": identity.auth_source},
            },
        )
    return identity.to_public_dict()


@app.get("/api/auth/me")
def get_auth_me(request: Request) -> dict[str, Any]:
    session = _require_session(request, require_context=True)
    return session.to_public_dict()


@app.post("/api/auth/logout")
def logout_auth_session(request: Request, response: Response) -> dict[str, str]:
    revoke_session(request, response, central_store=STORE)
    return {"status": "ok"}


# ----------------------------------------------------------------------
# History & Shared PDF Upload
# ----------------------------------------------------------------------

@app.get("/api/runs")
def list_runs_history(
    request: Request,
    q: str = Query(default="", max_length=120),
    owner: str = Query(default="", max_length=128),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    session = _require_session(request, require_context=True)
    if session.is_guest:
        return {
            "items": [],
            "total": 0,
            "limit": limit,
            "offset": offset,
            "has_more": False,
            "owners": [],
        }
    if STORE is None:
        raise HTTPException(status_code=503, detail="中央資料庫 PostgreSQL 尚未啟用")
    return STORE.list_history(
        username=session.username or "",
        is_admin=session.is_admin,
        query=q,
        owner=owner if session.is_admin else "",
        limit=limit,
        offset=offset,
    )


@app.delete("/api/history/{document_id}")
def remove_user_history(request: Request, document_id: str) -> dict[str, Any]:
    session = _require_session(request, require_context=True)
    if session.is_guest:
        raise HTTPException(status_code=403, detail="訪客模式無個人歷史紀錄")
    if STORE is None:
        raise HTTPException(status_code=503, detail="中央資料庫 PostgreSQL 尚未啟用")
    removed = STORE.hide_user_history(session.username or "", document_id)
    if not removed:
        raise HTTPException(status_code=404, detail="找不到該筆個人歷史紀錄")
    return {"status": "removed", "document_id": document_id}


@app.post("/api/runs")
def create_run(
    request: Request,
    pdf: UploadFile = File(...),
    zero_degree_test: bool = Form(default=False),
) -> dict[str, Any]:
    if not TASK_QUEUE.thread or not TASK_QUEUE.thread.is_alive() or TASK_QUEUE.stopping.is_set():
        raise HTTPException(status_code=503, detail="PDF 调度器不可用")
    session = _require_session(request, require_context=True)
    if zero_degree_test and not session.is_admin:
        raise HTTPException(status_code=403, detail="僅管理員可使用 0 度測試模式")
    if not pdf.filename or not pdf.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="请选择 PDF 文件")

    # Guest uploads and Admin zero-degree test runs are physically isolated in local
    # ephemeral SQLite + guest_runs/ (skip SHA-256 matching & zero central PostgreSQL I/O).
    if session.is_guest or (session.is_admin and zero_degree_test):
        owner_key = session.guest_session_id if session.is_guest else _admin_zero_owner(session)
        if not owner_key:
            raise HTTPException(status_code=401, detail="訪客工作階段無效")
        is_zero_mode = bool(session.is_admin and zero_degree_test)
        run_id = uuid.uuid4().hex
        run_dir = GUEST_RUNS_DIR / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        pdf_path = run_dir / "source.pdf"
        try:
            digest_hex, _ = _stream_and_validate_pdf(pdf, pdf_path, compute_sha256=not is_zero_mode)
            GUEST_STORE.create_run(
                run_id,
                pdf.filename,
                pdf_path,
                run_dir,
                None if is_zero_mode else digest_hex,
                guest_session_id=owner_key,
            )
        except Exception:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise
        logger.info(
            "Admin zero-degree test PDF accepted" if is_zero_mode else "Guest PDF accepted",
            extra={
                "event": "admin_zero_degree_test" if is_zero_mode else "guest_pdf_accepted",
                "component": "ORCHESTRATOR",
                "run_id": run_id,
                "pdf_name": pdf.filename,
                "zero_degree_test": is_zero_mode,
                "restored": False,
                "reanalyzed": False,
            },
        )
        _notify_queue_new_work()
        run_log(
            run_id,
            f"{'admin zero-degree test' if is_zero_mode else 'guest'} uploaded PDF: {pdf.filename}",
            component="API",
        )
        return {
            "run_id": run_id,
            "document_id": None,
            "status": "queued",
            "backend_instance_id": BACKEND_INSTANCE_ID,
            "restored": False,
            "reanalyzed": False,
            "zero_degree_test": is_zero_mode,
            "is_shared": False,
            "is_guest": session.is_guest,
        }

    # Authenticated user (including Admin without zero_degree_test): global SHA-256 deduplication in PostgreSQL.
    if STORE is None:
        raise HTTPException(status_code=503, detail="中央資料庫 PostgreSQL 尚未啟用")
    run_id = uuid.uuid4().hex
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    pdf_path = run_dir / "source.pdf"
    try:
        digest_hex, file_size = _stream_and_validate_pdf(pdf, pdf_path)
        with _UPLOAD_MATCH_LOCK:
            doc, run, restored = STORE.register_or_match_document(
                sha256=digest_hex,
                file_size=file_size,
                relative_storage_path=f"runs/{run_id}/source.pdf",
                uploaded_filename=pdf.filename,
                username=session.username or "",
                new_run_id=run_id,
                pdf_path=pdf_path,
                run_dir=run_dir,
                force_reanalyze=False,
            )
        if restored:
            # Repair missing or corrupted source PDF on disk while preserving shared records.
            target_pdf = Path(run["pdf_path"])
            needs_repair = not target_pdf.is_file()
            if not needs_repair:
                try:
                    with target_pdf.open("rb") as existing_src:
                        needs_repair = hashlib.file_digest(existing_src, "sha256").hexdigest() != digest_hex
                except OSError:
                    needs_repair = True
            if needs_repair:
                target_pdf.parent.mkdir(parents=True, exist_ok=True)
                tmp_repair = target_pdf.parent / f".repair-{uuid.uuid4().hex}.pdf"
                shutil.copyfile(pdf_path, tmp_repair)
                os.replace(tmp_repair, target_pdf)
            shutil.rmtree(run_dir, ignore_errors=True)
            logger.info(
                "Shared PDF matched existing document",
                extra={
                    "event": "pdf_matched",
                    "component": "API",
                    "run_id": run["id"],
                    "document_id": doc["id"],
                    "pdf_name": pdf.filename,
                    "zero_degree_test": False,
                    "restored": True,
                    "reanalyzed": False,
                },
            )
            return {
                "run_id": run["id"],
                "document_id": doc["id"],
                "status": run["status"],
                "backend_instance_id": BACKEND_INSTANCE_ID,
                "restored": True,
                "reanalyzed": False,
                "zero_degree_test": False,
                "is_shared": True,
                "is_guest": False,
                "data_version": run["data_version"],
                "verification_status": run["verification_status"],
            }
    except Exception:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise

    logger.info(
        "Shared PDF accepted",
        extra={
            "event": "pdf_accepted",
            "component": "ORCHESTRATOR",
            "run_id": run_id,
            "document_id": doc["id"],
            "pdf_name": pdf.filename,
            "zero_degree_test": False,
            "restored": False,
            "reanalyzed": False,
        },
    )
    _notify_queue_new_work()
    run_log(run_id, f"user uploaded PDF: {pdf.filename}", component="API")
    return {
        "run_id": run_id,
        "document_id": doc["id"],
        "status": "queued",
        "backend_instance_id": BACKEND_INSTANCE_ID,
        "restored": False,
        "reanalyzed": False,
        "zero_degree_test": False,
        "is_shared": True,
        "is_guest": False,
        "data_version": run["data_version"],
        "verification_status": run["verification_status"],
    }


def _stream_and_validate_pdf(
    pdf: UploadFile, destination_path: Path, *, compute_sha256: bool = True
) -> tuple[str, int]:
    limit = int(os.environ.get("CLAW_VIEW_MAX_PDF_BYTES", str(256 * 1024 * 1024)))
    size = 0
    digest = hashlib.sha256() if compute_sha256 else None
    with destination_path.open("wb") as destination:
        while chunk := pdf.file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise HTTPException(status_code=413, detail="PDF 文件超过大小限制")
            if digest is not None:
                digest.update(chunk)
            destination.write(chunk)
    with destination_path.open("rb") as source:
        is_pdf = source.read(5) == b"%PDF-"
    if not is_pdf:
        raise HTTPException(status_code=400, detail="上传文件不是有效 PDF")
    return (digest.hexdigest() if digest is not None else ""), size


# ----------------------------------------------------------------------
# Run Snapshot, Realtime SSE, Lifecycle & Verification
# ----------------------------------------------------------------------

@app.get("/api/runs/{run_id}")
def get_run(request: Request, run_id: str) -> dict[str, Any]:
    session, target_store, _, access = _resolve_run_context(request, run_id)
    capacity = _configured_capacity()
    peer_stores = tuple(
        store for store in (STORE, GUEST_STORE)
        if store is not None and store is not target_store
    )
    run = target_store.get_run_snapshot(
        run_id, max_concurrent_runs=capacity, peer_stores=peer_stores
    )
    if not run:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    queue_wait = run.get("queue_wait")
    if run["status"] == "queued":
        run["queue_position"] = (
            queue_wait["ahead_total"] if queue_wait is not None else target_store.queue_ahead(run_id)
        )
    else:
        run["queue_position"] = None
    run["pdf_name"] = access["display_filename"]
    run["document_id"] = access["document_id"]
    run["is_shared"] = bool(access["is_shared"])
    run["zero_degree_test"] = bool(access.get("zero_degree_test"))
    run["can_edit"] = bool(access["can_edit"])
    run["shared_user_count"] = int(access["shared_user_count"])
    if not session.is_admin:
        run["verified_by"] = None
    run.pop("pdf_path", None)
    run.pop("run_dir", None)
    run.pop("browser_id", None)
    run.pop("guest_session_id", None)
    run["records"] = [public_record(item, is_admin=session.is_admin) for item in run["records"]]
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


@app.get("/api/runs/{run_id}/events")
async def stream_run_events(request: Request, run_id: str) -> StreamingResponse:
    session, _, _, _ = _resolve_run_context(request, run_id)

    async def event_generator():
        yield ": connected\n\n"
        if session.is_guest:
            while not await request.is_disconnected():
                await asyncio.sleep(25.0)
                yield ": keepalive\n\n"
            return

        loop = asyncio.get_running_loop()
        queue = EVENT_HUB.subscribe(run_id, loop)
        try:
            while not await request.is_disconnected():
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=25.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                # Never leak usernames or field contents over SSE.
                safe = {
                    "event": payload.get("event", "document_changed"),
                    "run_id": run_id,
                    "data_version": payload.get("data_version"),
                }
                yield f"data: {json.dumps(safe, separators=(',', ':'))}\n\n"
        finally:
            EVENT_HUB.unsubscribe(run_id, loop, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/runs/{run_id}/resume")
def resume_run(request: Request, run_id: str) -> dict[str, str]:
    _, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    if stage1_pending(run_id) or extraction_pending(run_id) or target_store.is_attempt_active(run_id):
        raise HTTPException(status_code=409, detail="上一轮页面处理仍在结束，请稍后重试")
    if not Path(run["pdf_path"]).is_file():
        raise HTTPException(status_code=404, detail="原 PDF 文件不存在，无法继续")
    if run["status"] not in {"cancelled", "interrupted", "partial_failed", "failed"}:
        raise HTTPException(status_code=409, detail="当前任务状态无法继续")
    cancel_queued_extractions(run_id)
    if not target_store.resume_run(run_id):
        raise HTTPException(status_code=409, detail="当前任务状态无法继续")
    _notify_queue_new_work()
    return {"status": "queued"}


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(
    request: Request, run_id: str, force: bool = Query(default=False)
) -> dict[str, Any]:
    session, target_store, _, access = _resolve_run_context(request, run_id)
    if force and not session.is_admin:
        raise HTTPException(status_code=403, detail="僅管理員可強制全域停止共享任務")
    if (
        access["is_shared"]
        and not force
        and (access["shared_user_count"] > 1 or EVENT_HUB.subscriber_count(run_id) > 1)
    ):
        return {"status": "detached"}
    status = target_store.request_cancellation(
        run_id, has_background_stage1=stage1_pending(run_id) > 0,
    )
    if status is None:
        raise HTTPException(status_code=404, detail="扫描任务不存在")
    if status in {"cancelling", "cancelled"}:
        cancel_queued_extractions(run_id)
        _notify_queue_new_work()
    return {"status": status}


@app.delete("/api/runs/{run_id}")
def delete_run(request: Request, run_id: str) -> dict[str, str]:
    _, target_store, runs_root, access = _resolve_run_context(request, run_id)
    if access["is_shared"]:
        raise HTTPException(
            status_code=403,
            detail="系統已鎖定禁止刪除中央共享任務",
        )
    existing_run = access["run"]
    resolved_run_dir = Path(existing_run["run_dir"]).resolve()
    if resolved_run_dir.parent != runs_root.resolve():
        raise HTTPException(status_code=400, detail="扫描缓存路径无效")
    background_busy = bool(
        stage1_pending(run_id) > 0
        or extraction_pending(run_id)
        or target_store.is_attempt_active(run_id)
    )
    doc_id = access.get("document_id")
    run_dir, deferred = target_store.request_run_deletion(run_id, defer=background_busy)
    if run_dir is None:
        return {"status": "not_found"}
    if deferred:
        cancel_queued_extractions(run_id)
        _notify_queue_new_work()
        if not target_store.is_attempt_active(run_id):
            _schedule_orphan_deletion_cleanup(target_store, runs_root, run_id, doc_id)
    else:
        shutil.rmtree(resolved_run_dir, ignore_errors=True)
        if doc_id:
            target_store.finalize_orphan_document(str(doc_id))
    return {"status": "scheduled" if deferred else "deleted"}


@app.delete("/api/admin/documents/{document_id}")
def admin_delete_document(request: Request, document_id: str) -> dict[str, Any]:
    _require_session(request, require_context=True)
    raise HTTPException(status_code=403, detail="系統已鎖定禁止刪除中央共享圖紙")


@app.post("/api/runs/{run_id}/verify")
def verify_run(
    request: Request, run_id: str, body: VerifyDocumentRequest
) -> dict[str, Any]:
    session, target_store, _, access = _resolve_run_context(request, run_id)
    if session.is_guest or not access["is_shared"]:
        raise HTTPException(status_code=403, detail="訪客模式或 0 度測試不支援校驗標記")
    try:
        result = target_store.set_verification_status(
            run_id, body.status, actor_username=session.username or ""
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="扫描任务不存在") from exc
    if not session.is_admin:
        result["verified_by"] = None
    return result


@app.get("/api/runs/{run_id}/changes")
def get_run_changes(
    request: Request,
    run_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    session, target_store, _, _ = _resolve_run_context(request, run_id)
    if session.is_guest or not session.is_admin:
        raise HTTPException(status_code=403, detail="僅管理員可查看完整修改紀錄")
    return {"items": target_store.list_change_logs(run_id, limit=limit, offset=offset)}


@app.post("/api/runs/{run_id}/changes/{change_id}/restore")
def restore_run_change(request: Request, run_id: str, change_id: int) -> dict[str, Any]:
    session, target_store, _, _ = _resolve_run_context(request, run_id)
    if session.is_guest or not session.is_admin:
        raise HTTPException(status_code=403, detail="僅管理員可恢復修改紀錄")
    try:
        return target_store.restore_change_log(
            run_id, change_id, actor_username=session.username or ""
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ----------------------------------------------------------------------
# Collaborative Editing, Manual Audit, Crops & Records
# ----------------------------------------------------------------------

@app.patch("/api/runs/{run_id}/records/{record_id}")
def update_record(
    request: Request, run_id: str, record_id: str, body: RecordFieldUpdate
) -> Any:
    session, target_store, _, _ = _resolve_run_context(request, run_id)
    if not target_store.get_record(run_id, record_id):
        raise HTTPException(status_code=404, detail="检验记录不存在")
    expected_ver = _parse_version_header(request, body.expected_version)
    expected_map = {body.field: expected_ver} if expected_ver is not None else None
    try:
        record = target_store.update_record_fields(
            run_id,
            record_id,
            {body.field: body.value},
            expected_versions=expected_map,
            actor_username=None if session.is_guest else session.username,
        )
    except VersionConflictError as exc:
        return _conflict_response(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return public_record(record, is_admin=session.is_admin) if record else {}


@app.delete("/api/runs/{run_id}/records/{record_id}")
def delete_record(request: Request, run_id: str, record_id: str) -> Any:
    session, target_store, _, _ = _resolve_run_context(request, run_id)
    expected_row_ver = _parse_version_header(request)
    try:
        deleted = target_store.delete_record(
            run_id,
            record_id,
            expected_row_version=expected_row_ver,
            actor_username=None if session.is_guest else session.username,
        )
    except VersionConflictError as exc:
        return _conflict_response(exc)
    if not deleted:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    cancelled = cancel_record_extraction(record_id)
    run_log(
        run_id,
        f"frontend deleted record: record={record_id}, fai={deleted.get('fai') or '—'}, cancelled_queued={cancelled}",
        component="API",
    )
    return {
        "status": "deleted",
        "record_id": record_id,
        "data_version": deleted.get("data_version"),
    }


@app.post("/api/runs/{run_id}/pages/{page_index}/audit/detect")
def detect_manual_audit_record(
    request: Request, run_id: str, page_index: int, body: ManualAuditDetectRequest
) -> dict[str, Any]:
    session, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    if run["status"] in {"cancelling", "cancelled"}:
        raise HTTPException(status_code=409, detail="任务已取消，无法识别截图")
    if len(body.bbox) != 4:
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
    x1, y1, x2, y2 = [round(float(value)) for value in body.bbox]
    x1, x2 = sorted((max(0, min(width, x1)), max(0, min(width, x2))))
    y1, y2 = sorted((max(0, min(height, y1)), max(0, min(height, y2))))
    if x2 - x1 < 12 or y2 - y1 < 12:
        raise HTTPException(status_code=422, detail="手动画框区域过小")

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
        bbox = [
            min(x1, marker_bbox[0]), min(y1, marker_bbox[1]),
            max(x2, marker_bbox[2]), max(y2, marker_bbox[3]),
        ]

    progress = target_store.get_progress(run_id)
    page_progress = next((item for item in progress["pages"] if item["page_index"] == page_index), None)
    modules = page_progress["stage1_modules"] if page_progress else []
    module_index = body.module_index if body.module_index and 1 <= body.module_index <= len(modules) else 0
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

    candidate_key = body.candidate_key or f"manual_{uuid.uuid4().hex}"
    if not re.fullmatch(r"manual[-_][A-Za-z0-9_-]{1,93}", candidate_key):
        candidate_key = "manual_" + hashlib.sha256(candidate_key.encode()).hexdigest()
    crop_path = Path(run["run_dir"]) / "manual_crops" / f"p{page_index}-{uuid.uuid4().hex}.png"
    crop_path.parent.mkdir(parents=True, exist_ok=True)
    crop = page.crop(tuple(bbox))
    if marker_bbox:
        mx1, my1, mx2, my2 = marker_bbox
        pad_marker = max(3, round(max(mx2 - mx1, my2 - my1) * 0.08))
        ImageDraw.Draw(crop).rectangle(
            (
                max(0, mx1 - bbox[0] - pad_marker),
                max(0, my1 - bbox[1] - pad_marker),
                min(crop.width - 1, mx2 - bbox[0] + pad_marker),
                min(crop.height - 1, my2 - bbox[1] + pad_marker),
            ),
            outline=(220, 0, 0),
            width=max(2, round(min(crop.size) * 0.004)),
        )
    crop.save(crop_path)
    record_id = target_store.create_manual_record(
        run_id,
        {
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
        },
        actor_username=None if session.is_guest else session.username,
    )
    record = target_store.get_record(run_id, record_id)
    if not record or record["model_crop_path"] != str(crop_path.resolve()):
        crop_path.unlink(missing_ok=True)
        if not record:
            raise HTTPException(status_code=404, detail="检验记录不存在")
        if record["model_bbox"] != bbox:
            raise HTTPException(status_code=409, detail="手动选框编号已用于其他区域，请重新框选")
        if record["extraction_status"] != "not_started":
            return public_record(record, is_admin=session.is_admin)
    _queue_extraction_safely(target_store, run_id, record_id, priority=True)
    return _current_public_record(target_store, run_id, record_id, is_admin=session.is_admin)


def _current_public_record(
    target_store: ScanStore, run_id: str, record_id: str, *, is_admin: bool = False
) -> dict[str, Any]:
    record = target_store.get_record(run_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    return public_record(record, is_admin=is_admin)


@app.post("/api/runs/{run_id}/records/{record_id}/extraction/retry")
def retry_manual_extraction(request: Request, run_id: str, record_id: str) -> dict[str, Any]:
    session, target_store, _, _ = _resolve_run_context(request, run_id)
    record = _current_public_record(target_store, run_id, record_id, is_admin=session.is_admin)
    if target_store.cancellation_requested(run_id):
        raise HTTPException(status_code=409, detail="任务已取消，无法识别截图")
    if record["is_manual"] and record["extraction_status"] in {"queued", "processing"}:
        return record
    if not record["is_manual"] or record["extraction_status"] not in {"failed", "needs_review"}:
        raise HTTPException(status_code=409, detail="当前记录无法重新识别")
    _queue_extraction_safely(
        target_store, run_id, record_id, priority=True, retry_version=record["crop_version"]
    )
    return _current_public_record(target_store, run_id, record_id, is_admin=session.is_admin)


@app.patch("/api/runs/{run_id}/metadata")
def update_metadata(request: Request, run_id: str, body: MetadataUpdate) -> Any:
    session, target_store, _, _ = _resolve_run_context(request, run_id)
    expected_ver = _parse_version_header(request, body.expected_version)
    try:
        return target_store.update_run_metadata(
            run_id,
            body.field,
            body.value,
            expected_version=expected_ver,
            actor_username=None if session.is_guest else session.username,
        )
    except VersionConflictError as exc:
        return _conflict_response(exc)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="扫描任务不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ----------------------------------------------------------------------
# Export Excel & ZIP (Uses each user's own uploaded filename)
# ----------------------------------------------------------------------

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
    offset_x = max(0, (cell_width_px - image.width) / 2)
    offset_y = max(0, (cell_height_px - image.height) / 2)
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
def export_run_xlsx(request: Request, run_id: str) -> StreamingResponse:
    _, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    records = target_store.list_records(run_id)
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
    base_name = _export_base_name(access["display_filename"])
    filename = f"{base_name}_inspection.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/api/runs/{run_id}/export-images.zip")
def export_run_images_zip(request: Request, run_id: str) -> StreamingResponse:
    _, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    records = target_store.list_records(run_id)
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

    base_name = _export_base_name(access["display_filename"])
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


# ----------------------------------------------------------------------
# Authorized Images & Crop History
# ----------------------------------------------------------------------

@app.get("/api/runs/{run_id}/progress/{page_index}/modules/{module_index}/source")
def get_stage1_module_crop(
    request: Request, run_id: str, page_index: int, module_index: int
) -> FileResponse:
    _, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    with target_store.connect() as db:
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
def get_page(request: Request, run_id: str, page_index: int) -> FileResponse:
    _, _, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    pages = sorted(
        (Path(run["run_dir"]) / "pages").glob("page-*.png"),
        key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
    )
    if page_index < 1 or page_index > len(pages):
        raise HTTPException(status_code=404, detail="PDF 页面不存在")
    return FileResponse(pages[page_index - 1], media_type="image/png")


@app.get("/api/runs/{run_id}/records/{record_id}/crop")
def get_crop(request: Request, run_id: str, record_id: str) -> FileResponse:
    _, target_store, _, _ = _resolve_run_context(request, run_id)
    record = target_store.get_record(run_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    path = Path(record["effective_crop_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="截图文件不存在")
    return FileResponse(path, media_type="image/png")


@app.get("/api/runs/{run_id}/progress/{page_index}/overview")
def get_overview(request: Request, run_id: str, page_index: int) -> FileResponse:
    _, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    with target_store.connect() as db:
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
def get_module_visualization(
    request: Request, run_id: str, page_index: int, module_index: int
) -> FileResponse:
    _, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    with target_store.connect() as db:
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
def update_crop(
    request: Request, run_id: str, record_id: str, body: CropUpdate
) -> Any:
    session, target_store, _, access = _resolve_run_context(request, run_id)
    record = target_store.get_record(run_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="检验记录不存在")
    if len(body.bbox) != 4:
        raise HTTPException(status_code=422, detail="bbox 必须有四个整数")
    x1, y1, x2, y2 = body.bbox
    width, height = int(record["page_width"]), int(record["page_height"])
    x1, x2 = sorted((max(0, min(width, x1)), max(0, min(width, x2))))
    y1, y2 = sorted((max(0, min(height, y1)), max(0, min(height, y2))))
    if x2 - x1 < 8 or y2 - y1 < 8:
        raise HTTPException(status_code=422, detail="截图区域过小")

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
        return public_record(record, is_admin=session.is_admin)

    source_path = Path(record["source_page_path"])
    run = access["run"]
    if not source_path.is_file():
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
    expected_row_ver = _parse_version_header(request, body.expected_row_version)
    try:
        new_version = target_store.save_user_crop(
            record_id,
            final_bbox,
            crop_path,
            crop_sha256=crop_sha256,
            expected_row_version=expected_row_ver,
            actor_username=None if session.is_guest else session.username,
        )
    except VersionConflictError as exc:
        crop_path.unlink(missing_ok=True)
        return _conflict_response(exc)
    except Exception:
        crop_path.unlink(missing_ok=True)
        raise
    cancel_record_extraction(record_id, before_version=new_version)
    queued = _queue_extraction_safely(
        target_store, run_id, record_id, priority=True, expected_version=new_version
    )
    updated = target_store.get_record(run_id, record_id)
    run_log(
        run_id,
        f"frontend saved crop override: record={record_id}, bbox={final_bbox}",
        component="API",
    )
    if queued:
        run_log(run_id, f"Qwen extraction queued after crop save: record={record_id}", component="API")
    return public_record(updated, is_admin=session.is_admin) if updated else {}


@app.post("/api/runs/{run_id}/records/{record_id}/crop/history")
def select_crop_history(
    request: Request, run_id: str, record_id: str, body: CropHistorySelect
) -> Any:
    session, target_store, _, access = _resolve_run_context(request, run_id)
    run = access["run"]
    expected_row_ver = _parse_version_header(request, body.expected_row_version)
    try:
        updated, interrupted_active = target_store.select_crop_revision(
            run_id,
            record_id,
            body.index,
            Path(run["run_dir"]),
            expected_row_version=expected_row_ver,
            actor_username=None if session.is_guest else session.username,
        )
    except VersionConflictError as exc:
        return _conflict_response(exc)
    except CropHistoryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    cancelled = (
        cancel_record_extraction(record_id, before_version=int(updated["crop_version"]))
        if interrupted_active
        else 0
    )
    run_log(
        run_id,
        f"frontend switched crop history: record={record_id}, index={body.index}, cancelled_queued={cancelled}",
        component="API",
    )
    return public_record(updated, is_admin=session.is_admin)


# ----------------------------------------------------------------------
# Admin Ops Logs (JSONL runtime logs + per-run subprocess log tails)
# ----------------------------------------------------------------------

def _tail_text_file(path: Path, *, max_lines: int = 200, max_bytes: int = 24576) -> dict[str, Any]:
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size > max_bytes:
            handle.seek(size - max_bytes)
            raw = handle.read()
            # Drop potentially truncated leading partial line.
            newline_pos = raw.find(b"\n")
            if newline_pos != -1:
                raw = raw[newline_pos + 1 :]
            truncated = True
        else:
            raw = handle.read()
            truncated = False
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
        truncated = True
    return {
        "content": "\n".join(lines),
        "line_count": len(lines),
        "size_bytes": size,
        "truncated": truncated,
    }


def _resolve_admin_run_dir(run_id: str) -> tuple[dict[str, Any] | None, Path | None]:
    run: dict[str, Any] | None = None
    allowed_roots: list[Path] = []
    if STORE is not None:
        run = STORE.get_run(run_id)
        if run is not None:
            allowed_roots.append(RUNS_DIR.resolve())
    if run is None:
        run = GUEST_STORE.get_run(run_id)
        if run is not None:
            allowed_roots.append(GUEST_RUNS_DIR.resolve())
    if run is None:
        return None, None
    raw_dir = Path(str(run.get("run_dir") or ""))
    try:
        resolved = raw_dir.resolve()
    except OSError:
        return run, None
    if not resolved.is_dir():
        return run, None
    if not any(resolved == root or root in resolved.parents for root in allowed_roots):
        return run, None
    return run, resolved


@app.get("/api/admin/logs")
def get_admin_ops_logs(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    level: str = Query(default="", max_length=16),
    component: str = Query(default="", max_length=32),
    event: str = Query(default="", max_length=64),
    run_id: str = Query(default="", max_length=64),
    q: str = Query(default="", max_length=120),
) -> dict[str, Any]:
    _require_admin(request)
    payload = read_ops_logs(
        limit=limit,
        level=level,
        component=component,
        event=event,
        run_id=run_id,
        query=q,
    )
    payload["system"] = health()
    return payload


@app.get("/api/admin/logs/runs/{run_id}")
def get_admin_run_subprocess_logs(
    request: Request,
    run_id: str,
    max_lines: int = Query(default=200, ge=20, le=500),
) -> dict[str, Any]:
    _require_admin(request)
    run, run_dir = _resolve_admin_run_dir(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="找不到對應的掃描任務")
    files: list[dict[str, Any]] = []
    if run_dir is not None:
        spire_log = run_dir / "spire_extraction.log"
        if spire_log.is_file():
            files.append({
                "name": "spire_extraction.log",
                **_tail_text_file(spire_log, max_lines=max_lines),
            })
        pipeline_dir = run_dir / "pipeline"
        if pipeline_dir.is_dir():
            for page_dir in sorted(pipeline_dir.glob("page_*")):
                page_log = page_dir / "pipeline.log"
                if page_log.is_file():
                    files.append({
                        "name": f"{page_dir.name}/pipeline.log",
                        **_tail_text_file(page_log, max_lines=max_lines),
                    })
    return {
        "run_id": run_id,
        "pdf_name": run.get("pdf_name"),
        "status": run.get("status"),
        "error": run.get("error"),
        "files": files,
    }


@app.get("/api/admin/logs/download")
def download_admin_ops_logs(request: Request) -> Response:
    _require_admin(request)
    log_path = get_ops_log_path()
    headers = {
        "Content-Disposition": 'attachment; filename="claw_view_ops_runtime.jsonl"',
        "Cache-Control": "private, no-store",
    }
    if not log_path.is_file():
        return Response(content=b"", media_type="application/x-ndjson", headers=headers)
    return FileResponse(
        log_path,
        media_type="application/x-ndjson",
        filename="claw_view_ops_runtime.jsonl",
        headers=headers,
    )


def _queue_extraction_safely(
    target_store: ScanStore,
    run_id: str,
    record_id: str,
    *,
    priority: bool = False,
    retry_version: int | None = None,
    expected_version: int | None = None,
) -> bool:
    try:
        return queue_record_extraction(
            target_store,
            run_id,
            record_id,
            priority=priority,
            retry_version=retry_version,
            expected_version=expected_version,
        )
    except Exception as exc:
        record = target_store.get_record(run_id, record_id)
        if record:
            target_store.set_extraction_status(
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

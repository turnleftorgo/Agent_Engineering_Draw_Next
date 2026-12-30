"""Structured application logs written to stdout and rotating JSONL ops files."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parents[1]
request_id_context: ContextVar[str | None] = ContextVar("request_id", default=None)
actor_context: ContextVar[dict[str, str] | None] = ContextVar("actor_context", default=None)

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "jwt",
    "cookie",
    "authorization",
    "api_key",
    "apikey",
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_JWT_PARAM_RE = re.compile(r"((?:[?&]|^)jwt=)[^&\s]+", re.IGNORECASE)
_CRED_URL_RE = re.compile(r"(postgres(?:ql)?://[^:/@\s]+:)([^@\s]+)(@)", re.IGNORECASE)


def set_actor_context(
    username: str | None,
    *,
    is_admin: bool = False,
    is_guest: bool = False,
) -> None:
    role = "guest" if is_guest else ("admin" if is_admin else "user")
    info = {
        "username": "guest" if is_guest else (username or "unknown"),
        "role": role,
    }
    box = actor_context.get()
    if box is not None:
        box.clear()
        box.update(info)
    else:
        actor_context.set(info)


def _ops_log_enabled() -> bool:
    raw = os.getenv("CLAW_VIEW_OPS_LOG_ENABLED", "true").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def get_ops_log_path() -> Path:
    configured = os.getenv("CLAW_VIEW_OPS_LOG_PATH", "").strip()
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            path = PROJECT_DIR / path
        return path
    return PROJECT_DIR / "web_data" / "logs" / "ops_runtime.jsonl"


def _scrub_text(value: str) -> str:
    text = _BEARER_RE.sub(r"\1***", value)
    text = _JWT_PARAM_RE.sub(r"\1***", text)
    text = _CRED_URL_RE.sub(r"\1***\3", text)
    return text


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return str(value)[:256]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            lowered = key_str.lower()
            if any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS):
                cleaned[key_str] = "***"
            else:
                cleaned[key_str] = _sanitize_value(item, depth=depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:50]]
    return _scrub_text(str(value))


def _infer_component(event: str) -> str:
    ev = (event or "").lower()
    if ev.startswith(("http_", "export", "record_", "metadata_")):
        return "API"
    if ev.startswith(("auth_", "session_")):
        return "AUTH"
    if ev.startswith(("extraction_", "page1_metadata")):
        return "EXTRACTION"
    if ev.startswith(("scheduler_", "guest_cleanup", "session_cleanup", "prescan")):
        return "SCHEDULER"
    if ev.startswith(("postgres_", "db_", "notify_")):
        return "DB"
    if ev.startswith(("run_", "pdf_", "admin_reanalyze")):
        return "ORCHESTRATOR"
    return "BACKEND"


class JsonFormatter(logging.Formatter):
    fields = (
        "request_id",
        "username",
        "role",
        "run_id",
        "document_id",
        "pdf_name",
        "record_id",
        "stage",
        "page_index",
        "model",
        "duration_ms",
        "result",
        "status_code",
        "method",
        "route",
        "component",
        "force_reanalyze",
        "zero_degree_test",
        "restored",
        "reanalyzed",
        "error_type",
        "detail",
    )

    def format(self, record: logging.LogRecord) -> str:
        event = str(getattr(record, "event", "application_log"))
        actor = actor_context.get()
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "service": "vision-ironman",
            "event": event,
            "component": getattr(record, "component", None) or _infer_component(event),
            "message": _scrub_text(record.getMessage()),
        }
        for field in self.fields:
            if field == "component":
                continue
            value = getattr(record, field, None)
            if value is None and field == "request_id":
                value = request_id_context.get()
            elif value is None and actor is not None and field in ("username", "role"):
                value = actor.get(field)
            if value is not None:
                payload[field] = _sanitize_value(value)
        if record.exc_info and record.exc_info[1] is not None:
            exc_type = type(record.exc_info[1]).__name__
            payload.setdefault("error_type", exc_type)
            payload["exception"] = _scrub_text(f"{exc_type}: {record.exc_info[1]}")
            payload["traceback"] = [
                {"file": frame.filename, "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(record.exc_info[2])
            ]
        return json.dumps(payload, ensure_ascii=False, default=str)


class OpsJsonlHandler(logging.Handler):
    """Thread-safe rotating JSONL file handler modeled on retrieval_trace logging."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._file_handler: RotatingFileHandler | None = None
        self._active_path: Path | None = None

    def _ensure_handler(self) -> RotatingFileHandler | None:
        if not _ops_log_enabled():
            return None
        target = get_ops_log_path()
        if self._file_handler is not None and self._active_path == target:
            return self._file_handler
        if self._file_handler is not None:
            try:
                self._file_handler.close()
            except Exception:
                pass
            self._file_handler = None
            self._active_path = None
        target.parent.mkdir(parents=True, exist_ok=True)
        max_bytes = max(1024 * 64, int(os.getenv("CLAW_VIEW_OPS_LOG_MAX_BYTES", "10485760")))
        backup_count = max(1, int(os.getenv("CLAW_VIEW_OPS_LOG_BACKUP_COUNT", "5")))
        handler = RotatingFileHandler(
            target,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        self._file_handler = handler
        self._active_path = target
        return handler

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "ops_log", True) is False:
            return
        try:
            line = self.format(record)
            with self._lock:
                handler = self._ensure_handler()
                if handler is None:
                    return
                wrapped = logging.LogRecord(
                    name=record.name,
                    level=record.levelno,
                    pathname=record.pathname,
                    lineno=record.lineno,
                    msg=line,
                    args=(),
                    exc_info=None,
                )
                handler.emit(wrapped)
        except Exception:
            # Never break business requests because of disk/logging failure.
            return

    def close(self) -> None:
        with self._lock:
            if self._file_handler is not None:
                try:
                    self._file_handler.close()
                except Exception:
                    pass
                self._file_handler = None
                self._active_path = None
        super().close()


def _ops_log_files(base_path: Path) -> list[Path]:
    files: list[Path] = []
    if base_path.is_file():
        files.append(base_path)
    backup_count = max(1, int(os.getenv("CLAW_VIEW_OPS_LOG_BACKUP_COUNT", "5")))
    for idx in range(1, backup_count + 1):
        rotated = Path(f"{base_path}.{idx}")
        if rotated.is_file():
            files.append(rotated)
    return files


def read_ops_logs(
    *,
    limit: int = 100,
    level: str | None = None,
    component: str | None = None,
    event: str | None = None,
    run_id: str | None = None,
    query: str | None = None,
    max_scan_lines: int = 5000,
) -> dict[str, Any]:
    """Read recent structured ops logs newest-first across rotating JSONL files."""
    clamped_limit = max(1, min(int(limit or 100), 500))
    level_filter = (level or "").strip().upper()
    if level_filter in {"", "ALL"}:
        level_filter = ""
    component_filter = (component or "").strip().upper()
    if component_filter in {"", "ALL"}:
        component_filter = ""
    event_filter = (event or "").strip().lower()
    run_filter = (run_id or "").strip().lower()
    query_filter = (query or "").strip().lower()

    base_path = get_ops_log_path()
    files = _ops_log_files(base_path)
    items: list[dict[str, Any]] = []
    counts = {"total": 0, "info": 0, "warning": 0, "error": 0}
    scanned = 0

    for file_path in files:
        if scanned >= max_scan_lines:
            break
        try:
            with file_path.open("r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except OSError:
            continue
        for raw_line in reversed(lines):
            if scanned >= max_scan_lines:
                break
            text = raw_line.strip()
            if not text:
                continue
            try:
                entry = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            scanned += 1
            entry_level = str(entry.get("level") or "INFO").upper()
            if scanned <= 1000:
                counts["total"] += 1
                if entry_level in {"ERROR", "CRITICAL"}:
                    counts["error"] += 1
                elif entry_level == "WARNING":
                    counts["warning"] += 1
                else:
                    counts["info"] += 1

            if len(items) >= clamped_limit:
                if scanned >= 1000:
                    break
                continue

            if level_filter:
                if level_filter == "ERROR":
                    if entry_level not in {"ERROR", "CRITICAL"}:
                        continue
                elif entry_level != level_filter:
                    continue
            if component_filter:
                if str(entry.get("component") or "").upper() != component_filter:
                    continue
            if event_filter:
                if event_filter not in str(entry.get("event") or "").lower():
                    continue
            if run_filter:
                if run_filter not in str(entry.get("run_id") or "").lower():
                    continue
            if query_filter:
                haystack = " ".join(
                    str(entry.get(k) or "")
                    for k in (
                        "message",
                        "event",
                        "component",
                        "username",
                        "pdf_name",
                        "run_id",
                        "document_id",
                        "route",
                        "error_type",
                        "exception",
                        "model",
                        "detail",
                    )
                ).lower()
                if query_filter not in haystack:
                    continue
            items.append(entry)

    file_size = base_path.stat().st_size if base_path.is_file() else 0
    return {
        "items": items,
        "returned": len(items),
        "scanned": scanned,
        "counts": counts,
        "log_file": base_path.name,
        "file_size_bytes": file_size,
        "rotated_file_count": max(0, len(files) - (1 if base_path.is_file() else 0)),
        "enabled": _ops_log_enabled(),
    }


def configure_logging() -> logging.Logger:
    root_logger = logging.getLogger("claw_view")
    formatter = JsonFormatter()
    has_stream = any(isinstance(h, logging.StreamHandler) and not isinstance(h, OpsJsonlHandler) for h in root_logger.handlers)
    if not has_stream:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)
    has_ops = any(isinstance(h, OpsJsonlHandler) for h in root_logger.handlers)
    if not has_ops:
        ops_handler = OpsJsonlHandler()
        ops_handler.setFormatter(formatter)
        root_logger.addHandler(ops_handler)
    level = os.getenv("CLAW_VIEW_LOG_LEVEL", "INFO").upper()
    root_logger.setLevel(getattr(logging, level, logging.INFO))
    root_logger.propagate = False
    return root_logger


logger = configure_logging()

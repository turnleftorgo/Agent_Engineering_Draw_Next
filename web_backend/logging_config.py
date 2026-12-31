"""Structured application logs written to stdout and rolling JSONL ops files."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import traceback
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, TextIO

PROJECT_DIR = Path(__file__).resolve().parents[1]
request_id_context: ContextVar[str | None] = ContextVar("request_id", default=None)
actor_context: ContextVar[dict[str, str] | None] = ContextVar("actor_context", default=None)

DEFAULT_OPS_LOG_RETENTION_DAYS = 7
DEFAULT_OPS_LOG_MAX_BYTES = 10 * 1024 * 1024  # 10 MB per shard
DEFAULT_OPS_LOG_MAX_TOTAL_BYTES = 500 * 1024 * 1024  # 500 MB hard disk-safety cap
_ARCHIVE_DIR_NAME = "archive"
_BUCKET_FORMAT = "%Y-%m-%d-%H"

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


def _parse_int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return max(minimum, default)
    try:
        parsed = int(raw)
    except ValueError:
        return max(minimum, default)
    return max(minimum, parsed)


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


def get_ops_log_retention_days() -> int:
    return _parse_int_env("CLAW_VIEW_OPS_LOG_RETENTION_DAYS", DEFAULT_OPS_LOG_RETENTION_DAYS, minimum=1)


def get_ops_log_max_bytes() -> int:
    return _parse_int_env("CLAW_VIEW_OPS_LOG_MAX_BYTES", DEFAULT_OPS_LOG_MAX_BYTES, minimum=1024)


def get_ops_log_max_total_bytes() -> int:
    return _parse_int_env(
        "CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES",
        DEFAULT_OPS_LOG_MAX_TOTAL_BYTES,
        minimum=1024,
    )


def _ops_archive_dir(base_path: Path) -> Path:
    return base_path.parent / _ARCHIVE_DIR_NAME


def _hour_bucket(dt: datetime) -> datetime:
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return utc_dt.replace(minute=0, second=0, microsecond=0)


def _archive_pattern(base_path: Path) -> re.Pattern[str]:
    stem = base_path.stem
    suffix = base_path.suffix or ".jsonl"
    return re.compile(
        rf"^{re.escape(stem)}\.(\d{{4}}-\d{{2}}-\d{{2}}-\d{{2}})(?:\.(\d+))?{re.escape(suffix)}$"
    )


def _legacy_pattern(base_path: Path) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(base_path.name)}\.(\d+)$")


def _list_archive_entries(base_path: Path) -> list[tuple[datetime, int, Path]]:
    """Return archived hourly shards sorted chronologically (oldest -> newest)."""
    archive_dir = _ops_archive_dir(base_path)
    if not archive_dir.is_dir():
        return []
    pattern = _archive_pattern(base_path)
    entries: list[tuple[datetime, int, Path]] = []
    try:
        with os.scandir(archive_dir) as it:
            for item in it:
                if not item.is_file():
                    continue
                match = pattern.match(item.name)
                if not match:
                    continue
                try:
                    bucket_dt = datetime.strptime(match.group(1), _BUCKET_FORMAT).replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                part_num = int(match.group(2)) if match.group(2) is not None else 0
                entries.append((bucket_dt, part_num, Path(item.path)))
    except OSError:
        return []
    entries.sort(key=lambda row: (row[0], row[1], row[2].name))
    return entries


def _list_legacy_entries(base_path: Path) -> list[tuple[int, Path]]:
    """Return legacy RotatingFileHandler backups (.1, .2, ...) sorted newest-first (.1 first)."""
    parent = base_path.parent
    if not parent.is_dir():
        return []
    pattern = _legacy_pattern(base_path)
    entries: list[tuple[int, Path]] = []
    try:
        with os.scandir(parent) as it:
            for item in it:
                if not item.is_file():
                    continue
                match = pattern.match(item.name)
                if not match:
                    continue
                idx = int(match.group(1))
                if idx >= 1:
                    entries.append((idx, Path(item.path)))
    except OSError:
        return []
    entries.sort(key=lambda row: row[0])
    return entries


def _detect_file_bucket(path: Path) -> datetime | None:
    """Infer the UTC hour bucket of an existing active JSONL file."""
    try:
        stat = path.stat()
    except OSError:
        return None
    if stat.st_size <= 0:
        return None
    try:
        with path.open("rb") as handle:
            if stat.st_size > 8192:
                handle.seek(stat.st_size - 8192)
            tail = handle.read().decode("utf-8", errors="replace")
        for raw_line in reversed(tail.splitlines()):
            text = raw_line.strip()
            if not text:
                continue
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            ts = parsed.get("timestamp")
            if isinstance(ts, str) and ts.strip():
                try:
                    dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
                    return _hour_bucket(dt)
                except ValueError:
                    continue
    except OSError:
        pass
    return _hour_bucket(datetime.fromtimestamp(stat.st_mtime, timezone.utc))


def _next_archive_path(base_path: Path, bucket: datetime) -> Path:
    """Return a strictly monotonic archive destination path for the given UTC hour bucket."""
    archive_dir = _ops_archive_dir(base_path)
    archive_dir.mkdir(parents=True, exist_ok=True)
    stem = base_path.stem
    suffix = base_path.suffix or ".jsonl"
    bucket_str = bucket.strftime(_BUCKET_FORMAT)

    existing_parts = [part for b_dt, part, _ in _list_archive_entries(base_path) if b_dt == bucket]
    if not existing_parts:
        candidate = archive_dir / f"{stem}.{bucket_str}{suffix}"
        if not candidate.exists():
            return candidate
        next_part = 1
    else:
        next_part = max(existing_parts) + 1

    while True:
        candidate = archive_dir / f"{stem}.{bucket_str}.{next_part:03d}{suffix}"
        if not candidate.exists():
            return candidate
        next_part += 1


def _prune_ops_archives(
    base_path: Path,
    current_bucket: datetime,
    *,
    pending_bytes: int = 0,
) -> None:
    """Delete shards outside the N-day (N*24h) window and enforce the total-size safety cap."""
    retention_hours = get_ops_log_retention_days() * 24
    cutoff_bucket = current_bucket - timedelta(hours=retention_hours - 1)
    max_total_bytes = get_ops_log_max_total_bytes()

    kept_archives: list[tuple[datetime, int, Path, int]] = []
    for bucket_dt, part_num, file_path in _list_archive_entries(base_path):
        if bucket_dt < cutoff_bucket:
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        try:
            size = file_path.stat().st_size
        except OSError:
            continue
        kept_archives.append((bucket_dt, part_num, file_path, size))

    kept_legacy: list[tuple[int, Path, int]] = []
    for idx, file_path in _list_legacy_entries(base_path):
        try:
            stat = file_path.stat()
        except OSError:
            continue
        mtime_utc = datetime.fromtimestamp(stat.st_mtime, timezone.utc)
        if mtime_utc < cutoff_bucket:
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        kept_legacy.append((idx, file_path, stat.st_size))

    try:
        active_size = base_path.stat().st_size if base_path.is_file() else 0
    except OSError:
        active_size = 0

    total_bytes = (
        active_size
        + max(0, pending_bytes)
        + sum(size for _, _, _, size in kept_archives)
        + sum(size for _, _, size in kept_legacy)
    )
    if total_bytes <= max_total_bytes:
        return

    # Evict strictly oldest-first: legacy backups (.5 -> .1), then oldest hourly shards.
    eviction_order: list[tuple[Path, int]] = [
        (file_path, size) for _, file_path, size in sorted(kept_legacy, key=lambda row: row[0], reverse=True)
    ]
    eviction_order.extend((file_path, size) for _, _, file_path, size in kept_archives)

    for file_path, size in eviction_order:
        if total_bytes <= max_total_bytes:
            break
        try:
            file_path.unlink(missing_ok=True)
            total_bytes -= size
        except OSError:
            continue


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
    """Thread-safe hourly-rolling JSONL handler with 7-day (168h) retention and disk-cap protection."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._stream: TextIO | None = None
        self._active_path: Path | None = None
        self._active_inode: tuple[int, int] | None = None
        self._active_bucket: datetime | None = None
        self._active_size: int = 0
        self._last_pruned_bucket: datetime | None = None

    def _close_stream_locked(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._active_inode = None
        self._active_size = 0

    def _reset_target_locked(self) -> None:
        self._close_stream_locked()
        self._active_path = None
        self._active_bucket = None
        self._last_pruned_bucket = None

    def _open_active_locked(self, target: Path, bucket: datetime) -> TextIO:
        target.parent.mkdir(parents=True, exist_ok=True)
        stream = target.open("a", encoding="utf-8")
        stat = os.fstat(stream.fileno())
        self._stream = stream
        self._active_path = target
        self._active_inode = (stat.st_dev, stat.st_ino)
        self._active_bucket = bucket
        self._active_size = stat.st_size
        return stream

    def _stream_detached_locked(self, target: Path) -> bool:
        if self._stream is None or self._active_inode is None:
            return True
        try:
            stat = target.stat()
        except OSError:
            return True
        return (stat.st_dev, stat.st_ino) != self._active_inode

    def _archive_active_locked(
        self,
        target: Path,
        archive_bucket: datetime,
        current_bucket: datetime,
    ) -> None:
        self._close_stream_locked()
        try:
            size = target.stat().st_size if target.is_file() else 0
        except OSError:
            size = 0
        if size > 0:
            retention_hours = get_ops_log_retention_days() * 24
            cutoff_bucket = current_bucket - timedelta(hours=retention_hours - 1)
            if archive_bucket < cutoff_bucket:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                dest = _next_archive_path(target, archive_bucket)
                try:
                    os.replace(target, dest)
                except OSError:
                    # Fallback if target disappeared concurrently.
                    pass
        self._active_bucket = current_bucket

    def _prepare_stream_locked(
        self,
        target: Path,
        current_bucket: datetime,
        incoming_bytes: int,
    ) -> TextIO:
        if self._active_path != target:
            self._reset_target_locked()
        elif self._stream is not None and self._stream_detached_locked(target):
            self._close_stream_locked()
            self._active_bucket = None

        needs_prune = False

        # First open after startup, path change, or external file removal.
        if self._stream is None:
            existing_bucket = _detect_file_bucket(target)
            if existing_bucket is not None and existing_bucket < current_bucket:
                self._archive_active_locked(target, existing_bucket, current_bucket)
                needs_prune = True
                self._open_active_locked(target, current_bucket)
            else:
                # Adopt existing bucket if clock moved slightly backward; otherwise current_bucket.
                adopted_bucket = (
                    existing_bucket
                    if existing_bucket is not None and existing_bucket > current_bucket
                    else current_bucket
                )
                self._open_active_locked(target, adopted_bucket)
                if self._last_pruned_bucket != current_bucket:
                    needs_prune = True

        # Hour rollover (ignore minor backward clock skew by keeping effective bucket monotonic).
        assert self._active_bucket is not None
        effective_bucket = max(self._active_bucket, current_bucket)
        if current_bucket > self._active_bucket:
            self._archive_active_locked(target, self._active_bucket, effective_bucket)
            self._open_active_locked(target, effective_bucket)
            needs_prune = True

        # Per-shard size rollover within the same hour.
        max_bytes = get_ops_log_max_bytes()
        if self._active_size > 0 and self._active_size + incoming_bytes > max_bytes:
            self._archive_active_locked(target, self._active_bucket, effective_bucket)
            self._open_active_locked(target, effective_bucket)
            needs_prune = True

        if needs_prune or self._last_pruned_bucket != effective_bucket:
            _prune_ops_archives(target, effective_bucket, pending_bytes=incoming_bytes)
            self._last_pruned_bucket = effective_bucket

        assert self._stream is not None
        return self._stream

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "ops_log", True) is False:
            return
        if not _ops_log_enabled():
            return
        try:
            line = self.format(record)
            payload = line + "\n"
            incoming_bytes = len(payload.encode("utf-8"))
            record_dt = datetime.fromtimestamp(record.created, timezone.utc)
            current_bucket = _hour_bucket(record_dt)
            target = get_ops_log_path()
            with self._lock:
                stream = self._prepare_stream_locked(target, current_bucket, incoming_bytes)
                stream.write(payload)
                stream.flush()
                self._active_size += incoming_bytes
        except Exception:
            # Never break business requests because of disk/logging failure.
            return

    def flush(self) -> None:
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.flush()
                except Exception:
                    pass

    def close(self) -> None:
        with self._lock:
            self._reset_target_locked()
        super().close()


def _ops_log_files(base_path: Path) -> list[Path]:
    """Return active + archived + legacy log files ordered newest-first."""
    files: list[Path] = []
    if base_path.is_file():
        files.append(base_path)
    archives = _list_archive_entries(base_path)
    for _, _, file_path in reversed(archives):
        files.append(file_path)
    for _, file_path in _list_legacy_entries(base_path):
        files.append(file_path)
    return files


def iter_ops_log_files_chronological(base_path: Path) -> list[Path]:
    """Return all retained ops log files ordered oldest-first for export."""
    files: list[Path] = []
    for _, file_path in reversed(_list_legacy_entries(base_path)):
        files.append(file_path)
    for _, _, file_path in _list_archive_entries(base_path):
        files.append(file_path)
    if base_path.is_file():
        files.append(base_path)
    return files


def iter_ops_log_download_chunks(base_path: Path, *, chunk_size: int = 65536) -> Iterator[bytes]:
    """Stream all retained JSONL log files in chronological order as a single NDJSON stream."""
    files = iter_ops_log_files_chronological(base_path)
    for file_path in files:
        last_byte: bytes = b""
        try:
            with file_path.open("rb") as handle:
                while True:
                    chunk = handle.read(chunk_size)
                    if not chunk:
                        break
                    last_byte = chunk[-1:]
                    yield chunk
        except OSError:
            continue
        if last_byte and last_byte != b"\n":
            yield b"\n"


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
    """Read recent structured ops logs newest-first across active and archived JSONL files."""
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

    try:
        active_size = base_path.stat().st_size if base_path.is_file() else 0
    except OSError:
        active_size = 0
    total_size = 0
    for file_path in files:
        try:
            total_size += file_path.stat().st_size
        except OSError:
            continue

    return {
        "items": items,
        "returned": len(items),
        "scanned": scanned,
        "counts": counts,
        "log_file": base_path.name,
        "file_size_bytes": active_size,
        "total_size_bytes": total_size,
        "rotated_file_count": max(0, len(files) - (1 if base_path.is_file() else 0)),
        "retention_days": get_ops_log_retention_days(),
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

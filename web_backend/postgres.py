"""PostgreSQL adapter, versioned SQL migrator, and single-connection NOTIFY hub.

Importing this module leaves psycopg optional so isolated guest mode and offline
SQLite tests run cleanly without a PostgreSQL client installed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from .logging_config import logger


NOTIFY_CHANNEL = "claw_document_changed"
ADVISORY_NAMESPACE = 1129070935
MIGRATION_LOCK_ID = 1
QUEUE_CLAIM_LOCK_ID = 2
LEGACY_WRITE_LOCK_ID = 3

_MIGRATION_SCRIPTS = ("postgres_001.sql",)


class PostgresRow:
    """Match the sqlite3.Row interface used across store, estimator, and API."""

    __slots__ = ("_indexes", "_values")

    def __init__(self, indexes: dict[str, int], values: Sequence[Any]) -> None:
        self._indexes = indexes
        self._values = values

    def keys(self):
        return self._indexes.keys()

    def __getitem__(self, key: int | str | slice):
        return self._values[self._indexes[key] if isinstance(key, str) else key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def _row_factory(cursor):
    indexes = {col.name: idx for idx, col in enumerate(cursor.description or ())}
    return lambda values: PostgresRow(indexes, values)


# Standard single-quoted string literals, double-quoted identifiers, SQL comments,
# and `?` parameter placeholders. Values are never interpolated into SQL text.
_SQL_TOKENS = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?\*/|\?""", re.S)


def _bind_markers(query: str) -> str:
    return _SQL_TOKENS.sub(
        lambda match: "%s" if match[0] == "?" else match[0],
        query.replace("%", "%%"),
    )


def jsonb_param(value: Any) -> Any:
    """Wrap Python dicts/lists for PostgreSQL JSONB parameters."""
    if value is None:
        return None
    from psycopg.types.json import Jsonb

    return Jsonb(value)


class PostgresConnection:
    """Thin sqlite3-compatible facade over a psycopg connection."""

    def __init__(self, connection: Any) -> None:
        self.raw = connection

    def execute(self, query: str, params: Sequence[Any] = ()):
        if params:
            return self.raw.execute(_bind_markers(query), params)
        if query.strip().upper() == "BEGIN IMMEDIATE":
            return self.raw.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                (ADVISORY_NAMESPACE, LEGACY_WRITE_LOCK_ID),
            )
        return self.raw.execute(query)

    def executemany(self, query: str, rows: Iterable[Sequence[Any]]) -> None:
        with self.raw.cursor() as cursor:
            cursor.executemany(_bind_markers(query), rows)

    def executescript(self, script: str) -> None:
        self.raw.execute(script, prepare=False)


def _pool_bounds() -> tuple[int, int]:
    try:
        min_size = max(1, int(os.environ.get("CLAW_VIEW_DB_POOL_MIN", "2")))
    except ValueError:
        min_size = 2
    try:
        max_size = max(min_size, int(os.environ.get("CLAW_VIEW_DB_POOL_MAX", "15")))
    except ValueError:
        max_size = max(min_size, 15)
    return min_size, max_size


def create_pool(database_url: str):
    """Open a psycopg connection pool and apply versioned SQL migrations."""
    from psycopg_pool import ConnectionPool

    min_size, max_size = _pool_bounds()
    pool = ConnectionPool(
        database_url,
        kwargs={"row_factory": _row_factory},
        min_size=min_size,
        max_size=max_size,
        timeout=30,
        open=False,
    )
    try:
        pool.open(wait=True, timeout=30)
        with pool.connection() as connection:
            _migrate(PostgresConnection(connection))
    except BaseException:
        pool.close()
        raise
    return pool


def _migrate(db: PostgresConnection) -> None:
    """Serialize schema migrations under an advisory transaction lock."""
    db.execute(
        "SELECT pg_advisory_xact_lock(?, ?)",
        (ADVISORY_NAMESPACE, MIGRATION_LOCK_ID),
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS claw_schema_migrations (
            version INTEGER PRIMARY KEY,
            digest TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    applied = dict(db.execute("SELECT version, digest FROM claw_schema_migrations").fetchall())
    if not set(applied) <= set(range(1, len(_MIGRATION_SCRIPTS) + 1)):
        raise RuntimeError("PostgreSQL schema version is newer than this application")
    for version, filename in enumerate(_MIGRATION_SCRIPTS, start=1):
        script = Path(__file__).with_name(filename).read_text(encoding="utf-8")
        digest = hashlib.sha256(script.encode("utf-8")).hexdigest()
        if version in applied:
            if applied[version] != digest:
                raise RuntimeError(f"PostgreSQL migration {version} ({filename}) checksum mismatch")
            continue
        db.executescript(script)
        db.execute(
            "INSERT INTO claw_schema_migrations(version, digest) VALUES (?, ?)",
            (version, digest),
        )


class DocumentEventHub:
    """Single-connection PostgreSQL LISTEN/NOTIFY fan-out to async SSE subscribers.

    Maintains at most ONE dedicated autocommit PostgreSQL connection outside the
    application pool, coalesces rapid notifications per run_id (200 ms), and
    falls back cleanly to in-process fan-out when running without PostgreSQL.
    """

    def __init__(self, database_url: str | None = None, *, debounce_seconds: float = 0.2) -> None:
        self.database_url = (database_url or "").strip() or None
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]]] = {}
        self._pending_coalesced: dict[str, tuple[dict[str, Any], threading.Timer]] = {}
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.database_url:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping.clear()
            self._thread = threading.Thread(
                target=self._listen_loop,
                name="pg-notify-listener",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            for _, timer in self._pending_coalesced.values():
                timer.cancel()
            self._pending_coalesced.clear()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

    def subscribe(
        self, run_id: str, loop: asyncio.AbstractEventLoop
    ) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        with self._lock:
            self._subscribers.setdefault(run_id, set()).add((loop, queue))
        return queue

    def unsubscribe(
        self, run_id: str, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[dict[str, Any]]
    ) -> None:
        with self._lock:
            subs = self._subscribers.get(run_id)
            if subs is not None:
                subs.discard((loop, queue))
                if not subs:
                    self._subscribers.pop(run_id, None)

    def subscriber_count(self, run_id: str) -> int:
        with self._lock:
            return len(self._subscribers.get(run_id, ()))

    def publish_local(self, payload: dict[str, Any], *, immediate: bool = False) -> None:
        """Schedule (or immediately dispatch) a lightweight change event."""
        run_id = str(payload.get("run_id") or "")
        if not run_id:
            return
        if immediate or self.debounce_seconds <= 0:
            self._dispatch_run_event(run_id, payload)
            return
        with self._lock:
            existing = self._pending_coalesced.get(run_id)
            if existing is not None:
                prev_payload, timer = existing
                timer.cancel()
                prev_ver = int(prev_payload.get("data_version") or 0)
                next_ver = int(payload.get("data_version") or 0)
                merged = payload if next_ver >= prev_ver else prev_payload
            else:
                merged = payload
            timer = threading.Timer(self.debounce_seconds, self._flush_coalesced, args=(run_id,))
            timer.daemon = True
            self._pending_coalesced[run_id] = (merged, timer)
            timer.start()

    def _flush_coalesced(self, run_id: str) -> None:
        with self._lock:
            item = self._pending_coalesced.pop(run_id, None)
        if item is not None:
            self._dispatch_run_event(run_id, item[0])

    def _dispatch_run_event(self, run_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subscribers.get(run_id, ()))
        for loop, queue in targets:
            self._enqueue(loop, queue, payload)

    def _broadcast_resync(self) -> None:
        with self._lock:
            all_targets = [
                (run_id, list(subs)) for run_id, subs in self._subscribers.items()
            ]
        for run_id, targets in all_targets:
            payload = {"event": "resync", "run_id": run_id}
            for loop, queue in targets:
                self._enqueue(loop, queue, payload)

    @staticmethod
    def _enqueue(
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[dict[str, Any]],
        payload: dict[str, Any],
    ) -> None:
        if loop.is_closed():
            return

        def put() -> None:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass

        try:
            loop.call_soon_threadsafe(put)
        except RuntimeError:
            pass

    def _listen_loop(self) -> None:
        import psycopg

        backoff = 0.5
        ever_connected = False
        while not self._stopping.is_set():
            conn = None
            try:
                conn = psycopg.connect(self.database_url, autocommit=True)
                conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                logger.info(
                    "PostgreSQL NOTIFY listener connected",
                    extra={"event": "pg_notify_connected", "channel": NOTIFY_CHANNEL},
                )
                if ever_connected:
                    self._broadcast_resync()
                ever_connected = True
                backoff = 0.5
                while not self._stopping.is_set():
                    for notify in conn.notifies(timeout=1.0):
                        if self._stopping.is_set():
                            break
                        try:
                            data = json.loads(notify.payload)
                        except (TypeError, ValueError):
                            continue
                        if isinstance(data, dict) and data.get("run_id"):
                            self.publish_local(data)
            except Exception as exc:
                if not self._stopping.is_set():
                    logger.warning(
                        "PostgreSQL NOTIFY listener disconnected, retrying",
                        extra={
                            "event": "pg_notify_disconnected",
                            "error_type": type(exc).__name__,
                            "retry_seconds": backoff,
                        },
                    )
                    self._stopping.wait(backoff)
                    backoff = min(10.0, backoff * 2)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

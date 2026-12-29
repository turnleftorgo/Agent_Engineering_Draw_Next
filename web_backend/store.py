from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .model_settings import CONCURRENCY
from .queue_estimator import estimate_queue_wait


INSPECTION_SAMPLE_SIZE = 10
MAX_CROP_HISTORY = 3
TERMINAL_EXTRACTION_STATUSES = {"completed", "needs_review", "failed"}


class CropHistoryError(ValueError):
    """Domain error for crop history operations with an explicit HTTP status."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_manual_crop(original_path: str) -> bool:
    # The original path survives recrops and history switches, including legacy rows.
    return Path(original_path).parent.name == "manual_crops"


class ScanStore:
    """SQLite persistence with nullable columns reserved for future extraction."""

    def __init__(self, database_path: Path, backend_instance_id: str | None = None) -> None:
        self.database_path = database_path
        self.backend_instance_id = backend_instance_id or uuid.uuid4().hex
        database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _match_module(marker: Any, modules: list[dict[str, Any]]) -> int | None:
        if not isinstance(marker, list) or len(marker) != 4:
            return None
        x, y = (marker[0] + marker[2]) / 2, (marker[1] + marker[3]) / 2
        matches = []
        for index, module in enumerate(modules, 1):
            box = module.get("bbox_pixels")
            if isinstance(box, list) and len(box) == 4 and box[0] <= x < box[2] and box[1] <= y < box[3]:
                matches.append(((box[2] - box[0]) * (box[3] - box[1]), index))
        return min(matches)[1] if matches else None

    def _initialize(self) -> None:
        with self.connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    pdf_name TEXT NOT NULL,
                    pdf_path TEXT NOT NULL,
                    run_dir TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_pages INTEGER NOT NULL DEFAULT 0,
                    current_page INTEGER NOT NULL DEFAULT 0,
                    current_module INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    delete_when_done INTEGER NOT NULL DEFAULT 0,
                    project TEXT,
                    revision TEXT,
                    author TEXT,
                    drawing_date TEXT,
                    project_user_set INTEGER NOT NULL DEFAULT 0,
                    revision_user_set INTEGER NOT NULL DEFAULT 0,
                    author_user_set INTEGER NOT NULL DEFAULT 0,
                    drawing_date_user_set INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    candidate_key TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    project TEXT,
                    revision TEXT,
                    author TEXT,
                    drawing_date TEXT,
                    module TEXT,
                    module_index INTEGER,
                    page_index INTEGER NOT NULL,
                    fai TEXT,
                    spc TEXT,
                    description TEXT,
                    nominal TEXT,
                    usl TEXT,
                    lsl TEXT,
                    hundred_percent TEXT,
                    dc TEXT,
                    points TEXT,
                    page_width INTEGER NOT NULL,
                    page_height INTEGER NOT NULL,
                    model_bbox TEXT NOT NULL,
                    user_bbox TEXT,
                    model_crop_path TEXT NOT NULL,
                    user_crop_path TEXT,
                    marker_bbox TEXT,
                    source_page_path TEXT NOT NULL,
                    crop_sha256 TEXT,
                    crop_version INTEGER NOT NULL DEFAULT 0,
                    extraction_status TEXT NOT NULL DEFAULT 'not_started',
                    extraction_error TEXT,
                    extraction_result TEXT,
                    extraction_model TEXT,
                    recovery_status TEXT,
                    user_edited_fields TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(run_id, page_index, candidate_key),
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                CREATE TABLE IF NOT EXISTS crop_revisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    record_id TEXT NOT NULL,
                    bbox TEXT NOT NULL,
                    crop_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(record_id) REFERENCES records(id)
                );
                CREATE INDEX IF NOT EXISTS idx_records_run ON records(run_id);
                CREATE TABLE IF NOT EXISTS inspection_points (
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    page_index INTEGER NOT NULL,
                    candidate_key TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    started_tick REAL,
                    PRIMARY KEY(run_id, page_index, candidate_key)
                );
                CREATE TABLE IF NOT EXISTS inspection_timing (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id),
                    completed_in_attempt INTEGER NOT NULL DEFAULT 0,
                    sample_tick REAL,
                    seconds_per_point REAL
                );
                CREATE TABLE IF NOT EXISTS run_attempts (
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    attempt_id INTEGER NOT NULL,
                    concurrency_limit INTEGER NOT NULL,
                    active_load INTEGER NOT NULL,
                    queued_at TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    preprocess_seconds REAL,
                    metadata_seconds REAL,
                    seconds_per_point REAL,
                    page_count INTEGER,
                    completed_points INTEGER NOT NULL DEFAULT 0,
                    finished_at TEXT,
                    result TEXT,
                    PRIMARY KEY(run_id, attempt_id)
                );
                CREATE INDEX IF NOT EXISTS idx_run_attempts_finished ON run_attempts(finished_at DESC);
                CREATE INDEX IF NOT EXISTS idx_run_attempts_active ON run_attempts(finished_at) WHERE finished_at IS NULL;
                CREATE TABLE IF NOT EXISTS deleted_candidates (
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    page_index INTEGER NOT NULL,
                    candidate_key TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, page_index, candidate_key)
                );
                CREATE TABLE IF NOT EXISTS page_progress (
                    run_id TEXT NOT NULL,
                    page_index INTEGER NOT NULL,
                    page_width INTEGER NOT NULL,
                    page_height INTEGER NOT NULL,
                    overview_path TEXT,
                    stage1_modules TEXT NOT NULL DEFAULT '[]',
                    stage2_modules TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(run_id, page_index),
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                CREATE TABLE IF NOT EXISTS active_refinements (
                    run_id TEXT NOT NULL,
                    page_index INTEGER NOT NULL,
                    candidate_key TEXT NOT NULL,
                    module_index INTEGER,
                    fai_number TEXT,
                    round_number INTEGER NOT NULL DEFAULT 0,
                    bbox TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, page_index, candidate_key),
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                """
            )
            record_columns = {
                row[1] for row in db.execute("PRAGMA table_info(records)").fetchall()
            }
            if "module_index" not in record_columns:
                db.execute("ALTER TABLE records ADD COLUMN module_index INTEGER")
            for column, declaration in (
                ("crop_sha256", "TEXT"),
                ("crop_version", "INTEGER NOT NULL DEFAULT 0"),
                ("extraction_status", "TEXT NOT NULL DEFAULT 'not_started'"),
                ("extraction_error", "TEXT"),
                ("extraction_result", "TEXT"),
                ("extraction_model", "TEXT"),
                ("recovery_status", "TEXT"),
                ("user_edited_fields", "TEXT NOT NULL DEFAULT '[]'"),
                ("active_crop_index", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in record_columns:
                    db.execute(f"ALTER TABLE records ADD COLUMN {column} {declaration}")
            crop_rev_columns = {
                row[1] for row in db.execute("PRAGMA table_info(crop_revisions)").fetchall()
            }
            for column, declaration in (
                ("source", "TEXT NOT NULL DEFAULT 'user'"),
                ("history_index", "INTEGER"),
                ("crop_sha256", "TEXT"),
                ("extraction_status", "TEXT"),
            ):
                if column not in crop_rev_columns:
                    db.execute(f"ALTER TABLE crop_revisions ADD COLUMN {column} {declaration}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_crop_revisions_record_history "
                "ON crop_revisions(record_id, history_index)"
            )
            self._backfill_crop_history(db)
            run_columns = {
                row[1] for row in db.execute("PRAGMA table_info(runs)").fetchall()
            }
            if "current_module" not in run_columns:
                db.execute(
                    "ALTER TABLE runs ADD COLUMN current_module INTEGER NOT NULL DEFAULT 0"
                )
            if "delete_when_done" not in run_columns:
                db.execute(
                    "ALTER TABLE runs ADD COLUMN delete_when_done INTEGER NOT NULL DEFAULT 0"
                )
            for column in ("project", "revision", "author", "drawing_date"):
                if column not in run_columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {column} TEXT")
            for column in (
                "project_user_set", "revision_user_set", "author_user_set",
                "drawing_date_user_set",
            ):
                if column not in run_columns:
                    db.execute(
                        f"ALTER TABLE runs ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
                    )
            if "backend_instance_id" not in run_columns:
                db.execute("ALTER TABLE runs ADD COLUMN backend_instance_id TEXT")
            if "pdf_sha256" not in run_columns:
                db.execute("ALTER TABLE runs ADD COLUMN pdf_sha256 TEXT")
            if "resume_requested" not in run_columns:
                db.execute("ALTER TABLE runs ADD COLUMN resume_requested INTEGER NOT NULL DEFAULT 0")
            for column, declaration in (
                ("estimated_points", "INTEGER"),
                ("estimated_pages", "INTEGER"),
                ("prescan_status", "TEXT NOT NULL DEFAULT 'pending'"),
                ("attempt_id", "INTEGER NOT NULL DEFAULT 0"),
                ("plan_ready", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in run_columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {column} {declaration}")
            if "plan_ready" not in run_columns:
                db.execute(
                    """UPDATE runs SET plan_ready = 1
                       WHERE id IN (
                           SELECT run_id FROM inspection_timing
                           UNION
                           SELECT run_id FROM inspection_points
                       )"""
                )
            db.execute("CREATE INDEX IF NOT EXISTS idx_runs_queue_fifo ON runs(status, created_at, id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_runs_pdf_sha256 ON runs(pdf_sha256)")

    @staticmethod
    def _backfill_crop_history(db: sqlite3.Connection) -> None:
        """Populate active 3-slot history indices for legacy manually-edited records."""
        legacy_records = db.execute(
            """SELECT id, model_bbox, model_crop_path, user_bbox, user_crop_path,
                      created_at, updated_at
               FROM records
               WHERE user_bbox IS NOT NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM crop_revisions cr
                     WHERE cr.record_id = records.id AND cr.history_index IS NOT NULL
                 )"""
        ).fetchall()
        for record in legacy_records:
            revs = db.execute(
                """SELECT id, bbox, crop_path, created_at
                   FROM crop_revisions WHERE record_id = ? ORDER BY id ASC""",
                (record["id"],),
            ).fetchall()
            timeline: list[tuple[str, int | None, str, str, str]] = [
                ("model", None, record["model_bbox"], record["model_crop_path"], record["created_at"])
            ]
            if revs:
                for rev in revs:
                    timeline.append(("user", rev["id"], rev["bbox"], rev["crop_path"], rev["created_at"]))
            elif record["user_crop_path"]:
                timeline.append(("user", None, record["user_bbox"], record["user_crop_path"], record["updated_at"]))

            window = timeline[-MAX_CROP_HISTORY:]
            for idx, (source, rev_id, bbox_json, crop_path, created_at) in enumerate(window):
                if rev_id is not None:
                    db.execute(
                        "UPDATE crop_revisions SET history_index = ?, source = ? WHERE id = ?",
                        (idx, source, rev_id),
                    )
                else:
                    db.execute(
                        """INSERT INTO crop_revisions
                           (record_id, bbox, crop_path, created_at, source, history_index)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (record["id"], bbox_json, crop_path, created_at, source, idx),
                    )
            db.execute(
                "UPDATE records SET active_crop_index = ? WHERE id = ?",
                (max(0, len(window) - 1), record["id"]),
            )

    def recover_interrupted_runs(self) -> None:
        """Fail non-resumable in-flight work after the scheduler lock is acquired."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = utc_now()
            db.execute(
                """UPDATE run_attempts SET finished_at = ?, result = 'interrupted'
                   WHERE finished_at IS NULL""",
                (now,),
            )
            db.execute(
                "UPDATE runs SET backend_instance_id = ? WHERE status = 'queued'",
                (self.backend_instance_id,),
            )
            db.execute(
                """UPDATE runs SET status = 'interrupted',
                          error = '后端中断，请重新上传 PDF', updated_at = ?
                   WHERE status IN ('rendering', 'processing', 'extracting', 'cancelling')""",
                (now,),
            )
            db.execute(
                """UPDATE records SET extraction_status = 'failed',
                          extraction_error = '后端中断，请重新上传 PDF', updated_at = ?
                   WHERE extraction_status IN ('queued', 'processing')""",
                (now,),
            )
            db.execute(
                "DELETE FROM active_refinements WHERE run_id IN (SELECT id FROM runs WHERE status = 'interrupted')"
            )

    def rebase_run_paths(self, data_dir: Path) -> None:
        """Translate saved run paths when the same data directory is mounted elsewhere."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for run in db.execute("SELECT id, run_dir FROM runs").fetchall():
                old = Path(run['run_dir'])
                new = (data_dir / 'runs' / run['id']).resolve()
                if old == new or not (new / 'source.pdf').is_file():
                    continue

                def translate(value: str | None) -> str | None:
                    if not value:
                        return value
                    try:
                        return str(new / Path(value).relative_to(old))
                    except ValueError:
                        return value

                db.execute("UPDATE runs SET run_dir=?, pdf_path=? WHERE id=?",
                           (str(new), str(new / 'source.pdf'), run['id']))
                for row in db.execute("SELECT id,model_crop_path,user_crop_path,source_page_path FROM records WHERE run_id=?", (run['id'],)).fetchall():
                    db.execute("UPDATE records SET model_crop_path=?,user_crop_path=?,source_page_path=? WHERE id=?",
                               (translate(row['model_crop_path']), translate(row['user_crop_path']),
                                translate(row['source_page_path']), row['id']))
                    for revision in db.execute("SELECT id,crop_path FROM crop_revisions WHERE record_id=?", (row['id'],)).fetchall():
                        db.execute("UPDATE crop_revisions SET crop_path=? WHERE id=?", (translate(revision['crop_path']), revision['id']))
                for page in db.execute("SELECT page_index,overview_path,stage2_modules FROM page_progress WHERE run_id=?", (run['id'],)).fetchall():
                    try:
                        modules = json.loads(page['stage2_modules'] or '{}')
                        for module in modules.values():
                            if module.get('visualization_path'):
                                module['visualization_path'] = translate(module['visualization_path'])
                        encoded = json.dumps(modules)
                    except (TypeError, ValueError, AttributeError):
                        encoded = page['stage2_modules']
                    db.execute("UPDATE page_progress SET overview_path=?,stage2_modules=? WHERE run_id=? AND page_index=?",
                               (translate(page['overview_path']), encoded, run['id'], page['page_index']))

    def create_run(self, run_id: str, pdf_name: str, pdf_path: Path, run_dir: Path, pdf_sha256: str | None = None) -> None:
        now = utc_now()
        with self.connect() as db:
            db.execute(
                """INSERT INTO runs
                (id, pdf_name, pdf_path, run_dir, status, backend_instance_id, created_at, updated_at, pdf_sha256)
                VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)""",
                (run_id, pdf_name, str(pdf_path), str(run_dir), self.backend_instance_id, now, now, pdf_sha256),
            )

    def latest_matching_pdf(self, digest: str) -> dict[str, Any] | None:
        # Read candidate metadata without holding a write transaction while
        # hashing legacy PDFs from disk (which can take seconds on large files).
        with self.connect() as db:
            candidates = [
                (str(row["id"]), str(row["pdf_path"]), row["pdf_sha256"])
                for row in db.execute(
                    """SELECT id, pdf_path, pdf_sha256 FROM runs
                       WHERE delete_when_done = 0
                       ORDER BY created_at DESC, id DESC"""
                ).fetchall()
            ]
        for run_id, raw_path, saved in candidates:
            path = Path(raw_path)
            if not path.is_file():
                continue
            if not saved:
                try:
                    with path.open("rb") as source:
                        saved = hashlib.file_digest(source, "sha256").hexdigest()
                except OSError:
                    continue
                with self.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        "UPDATE runs SET pdf_sha256 = ? WHERE id = ? AND (pdf_sha256 IS NULL OR pdf_sha256 = '')",
                        (saved, run_id),
                    )
            if saved == digest:
                return self.get_run(run_id)
        return None

    def resume_run(self, run_id: str) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM runs WHERE id = ? AND delete_when_done = 0", (run_id,)).fetchone()
            if not row or row['status'] not in {'cancelled', 'interrupted', 'partial_failed', 'failed'}:
                return False
            if db.execute(
                "SELECT 1 FROM run_attempts WHERE run_id = ? AND finished_at IS NULL LIMIT 1",
                (run_id,),
            ).fetchone():
                return False
            now = utc_now()
            db.execute("""UPDATE records SET extraction_status = 'not_started', extraction_error = NULL,
                       crop_version = crop_version + 1, updated_at = ?
                       WHERE run_id = ? AND extraction_status IN ('failed', 'cancelled', 'queued', 'processing')""",
                       (now, run_id))
            db.execute("""UPDATE runs SET status = 'queued', resume_requested = 1, error = NULL,
                       prescan_status = CASE WHEN plan_ready = 0 AND prescan_status = 'failed' THEN 'pending' ELSE prescan_status END,
                       backend_instance_id = ?, updated_at = ? WHERE id = ?""",
                       (self.backend_instance_id, now, run_id))
            # Monotonic samples only make sense within one uninterrupted attempt.
            db.execute("DELETE FROM inspection_timing WHERE run_id = ?", (run_id,))
            return True

    def page_candidate_keys(self, run_id: str, page_index: int) -> list[str]:
        with self.connect() as db:
            rows = db.execute("SELECT candidate_key, model_crop_path FROM records WHERE run_id = ? AND page_index = ?",
                              (run_id, page_index)).fetchall()
            deleted = db.execute(
                "SELECT candidate_key FROM deleted_candidates WHERE run_id = ? AND page_index = ?",
                (run_id, page_index),
            ).fetchall()
        keys = [row['candidate_key'] for row in rows if Path(row['model_crop_path']).is_file()]
        seen = set(keys)
        for row in deleted:
            key = row['candidate_key']
            if key not in seen:
                seen.add(key)
                keys.append(key)
        return keys

    def prepare_inspection(
        self, run_id: str, candidates: list[tuple[int, str]], *, attempt_id: int | None = None,
    ) -> None:
        """Install the full plan before any resume skips or extraction submissions."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            query = "SELECT total_pages FROM runs WHERE id = ? AND status = 'processing'"
            params: list[Any] = [run_id]
            if attempt_id is not None:
                query += " AND attempt_id = ?"
                params.append(attempt_id)
            run_row = db.execute(query, params).fetchone()
            if not run_row:
                return
            # Keep first successes across recrops. Older runs only have the record status.
            completed = set(map(tuple, db.execute(
                """SELECT page_index, candidate_key FROM inspection_points
                       WHERE run_id = ? AND state = 'completed'
                   UNION SELECT page_index, candidate_key FROM records
                       WHERE run_id = ? AND extraction_status IN ('completed', 'needs_review')""",
                (run_id, run_id),
            )))
            deleted = set(map(tuple, db.execute(
                "SELECT page_index, candidate_key FROM deleted_candidates WHERE run_id = ?",
                (run_id,),
            )))
            planned_items = [item for item in set(candidates) if item not in deleted]
            db.execute("DELETE FROM inspection_points WHERE run_id = ?", (run_id,))
            db.executemany(
                """INSERT INTO inspection_points(run_id, page_index, candidate_key, state)
                   VALUES (?, ?, ?, ?)""",
                ((run_id, page, key, 'completed' if (page, key) in completed else 'pending')
                 for page, key in planned_items),
            )
            db.execute("INSERT OR REPLACE INTO inspection_timing(run_id) VALUES (?)", (run_id,))
            db.execute(
                """UPDATE runs SET plan_ready = 1, estimated_points = ?,
                          estimated_pages = total_pages, prescan_status = 'ready'
                   WHERE id = ?""",
                (len(planned_items), run_id),
            )

    def queued_prescans(self) -> list[tuple[str, Path, Path]]:
        """Return queued runs waiting for background text-layer prescan."""
        with self.connect() as db:
            rows = db.execute(
                """SELECT id, pdf_path, run_dir FROM runs
                   WHERE status = 'queued' AND delete_when_done = 0
                     AND plan_ready = 0 AND prescan_status = 'pending'
                   ORDER BY created_at ASC, id ASC"""
            ).fetchall()
            return [(str(row["id"]), Path(row["pdf_path"]), Path(row["run_dir"])) for row in rows]

    def set_prescan_result(
        self, run_id: str, estimated_points: int | None, estimated_pages: int | None = None,
    ) -> None:
        """Persist prescan estimate without overwriting a finalized scan plan."""
        status = "ready" if estimated_points is not None else "failed"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """UPDATE runs
                   SET estimated_points = ?, estimated_pages = ?, prescan_status = ?, updated_at = ?
                   WHERE id = ? AND plan_ready = 0 AND delete_when_done = 0
                     AND status IN ('queued', 'rendering', 'processing')""",
                (estimated_points, estimated_pages, status, utc_now(), run_id),
            )

    @staticmethod
    def _start_inspection_point(db: sqlite3.Connection, run_id: str, page_index: int, key: str) -> None:
        # An existing crop on resume goes directly to extraction, without a refinement event.
        db.execute(
            """UPDATE inspection_points SET started_tick = ?, state = 'pending'
               WHERE run_id = ? AND page_index = ? AND candidate_key = ?
                 AND state != 'completed' AND started_tick IS NULL""",
            (time.monotonic(), run_id, page_index, key),
        )

    @staticmethod
    def _finish_inspection_point(db: sqlite3.Connection, record: sqlite3.Row) -> None:
        identity = (record["run_id"], record["page_index"], record["candidate_key"])
        timing = db.execute(
            """SELECT p.started_tick, t.completed_in_attempt, t.sample_tick
               FROM inspection_points p JOIN inspection_timing t ON t.run_id = p.run_id
               WHERE p.run_id = ? AND p.page_index = ? AND p.candidate_key = ?
                 AND p.state != 'completed'""", identity,
        ).fetchone()
        if timing is None:
            return  # Manual row, repeated crop or a run without a usable plan.
        db.execute(
            """UPDATE inspection_points SET state = 'completed'
               WHERE run_id = ? AND page_index = ? AND candidate_key = ?""", identity,
        )
        count = timing["completed_in_attempt"] + 1
        # Completions 1, 11, 21, ... measure actual throughput across overlapping stages.
        if (count - 1) % INSPECTION_SAMPLE_SIZE == 0:
            tick = time.monotonic()
            start = timing["started_tick"] if count == 1 else timing["sample_tick"]
            size = 1 if count == 1 else INSPECTION_SAMPLE_SIZE
            seconds = (tick - start) / size if start is not None and tick > start else None
            db.execute(
                """UPDATE inspection_timing SET completed_in_attempt = ?, sample_tick = ?,
                       seconds_per_point = ? WHERE run_id = ?""",
                (count, tick, seconds, record["run_id"]),
            )
            live_load = int(
                db.execute("SELECT COUNT(*) FROM run_attempts WHERE finished_at IS NULL").fetchone()[0]
            )
            db.execute(
                """UPDATE run_attempts
                   SET seconds_per_point = COALESCE(?, seconds_per_point),
                       completed_points = ?,
                       active_load = CASE WHEN ? > 0 THEN ? ELSE active_load END
                   WHERE run_id = ? AND finished_at IS NULL""",
                (seconds, count, live_load, live_load, record["run_id"]),
            )
        else:
            db.execute("UPDATE inspection_timing SET completed_in_attempt = ? WHERE run_id = ?",
                       (count, record["run_id"]))
            db.execute(
                """UPDATE run_attempts SET completed_points = ?
                   WHERE run_id = ? AND finished_at IS NULL""",
                (count, record["run_id"]),
            )

    @staticmethod
    def _inspection_progress(db: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
        row = db.execute(
            """SELECT r.status, t.completed_in_attempt, t.seconds_per_point,
                      COUNT(p.candidate_key) AS total, COALESCE(SUM(p.state = 'completed'), 0) AS completed,
                      COALESCE(SUM(p.state = 'failed'), 0) AS failed
               FROM inspection_timing t JOIN runs r ON r.id = t.run_id
               LEFT JOIN inspection_points p ON p.run_id = t.run_id
               WHERE t.run_id = ? GROUP BY t.run_id""", (run_id,),
        ).fetchone()
        if not row:
            return None
        remaining = row["total"] - row["completed"] - row["failed"]
        seconds = row["seconds_per_point"]
        estimate = None
        if row["status"] in {"processing", "extracting"} and remaining > 0 and seconds is not None:
            estimate = max(1, round(remaining * seconds))
        return {
            "total": row["total"], "completed": row["completed"], "failed": row["failed"],
            "estimated_seconds": estimate,
            "sample_size": (INSPECTION_SAMPLE_SIZE if row["completed_in_attempt"] > INSPECTION_SAMPLE_SIZE
                            else 1) if seconds is not None else 0,
        }

    def queued_run_count(self) -> int:
        with self.connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM runs WHERE status = 'queued' AND delete_when_done = 0").fetchone()[0])

    def active_run_count(self) -> int:
        with self.connect() as db:
            return int(
                db.execute(
                    """SELECT COUNT(*) FROM (
                           SELECT run_id AS id FROM run_attempts WHERE finished_at IS NULL
                           UNION
                           SELECT id FROM runs
                           WHERE status IN ('rendering', 'processing', 'extracting', 'cancelling')
                       )"""
                ).fetchone()[0]
            )

    def is_attempt_active(self, run_id: str) -> bool:
        with self.connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM run_attempts WHERE run_id = ? AND finished_at IS NULL LIMIT 1",
                    (run_id,),
                ).fetchone()
                is not None
            )

    def queue_ahead(self, run_id: str) -> int | None:
        """Return the number of queued or active PDFs ahead of this task."""
        with self.connect() as db:
            row = db.execute(
                "SELECT created_at, status FROM runs WHERE id = ? AND delete_when_done = 0", (run_id,)
            ).fetchone()
            if not row or row["status"] != "queued":
                return None
            count = db.execute(
                """SELECT COUNT(*) FROM runs r
                   LEFT JOIN run_attempts a ON a.run_id = r.id AND a.attempt_id = r.attempt_id AND a.finished_at IS NULL
                   WHERE r.id <> ? AND (
                       a.started_at IS NOT NULL
                       OR r.status IN ('rendering', 'processing', 'extracting', 'cancelling')
                       OR (r.status = 'queued' AND r.delete_when_done = 0 AND (r.created_at < ? OR (r.created_at = ? AND r.id < ?)))
                   )""",
                (run_id, row["created_at"], row["created_at"], run_id),
            ).fetchone()[0]
            return int(count)

    def claim_next_queued_attempt(self, max_concurrent_runs: int | None = None) -> tuple[str, int] | None:
        """Atomically claim the oldest queued PDF and register a new attempt slot."""
        capacity = max(1, int(max_concurrent_runs if max_concurrent_runs is not None else CONCURRENCY.max_concurrent_runs))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active_load = int(
                db.execute("SELECT COUNT(*) FROM run_attempts WHERE finished_at IS NULL").fetchone()[0]
            )
            if active_load >= capacity:
                return None
            row = db.execute(
                """SELECT id, attempt_id, updated_at, created_at
                   FROM runs
                   WHERE status = 'queued' AND delete_when_done = 0
                   ORDER BY created_at ASC, id ASC
                   LIMIT 1"""
            ).fetchone()
            if not row:
                return None
            now = utc_now()
            run_id = str(row["id"])
            next_attempt = int(row["attempt_id"] or 0) + 1
            queued_at = str(row["updated_at"] or row["created_at"] or now)
            changed = db.execute(
                """UPDATE runs
                   SET status = 'rendering', attempt_id = ?, error = NULL, updated_at = ?
                   WHERE id = ? AND status = 'queued' AND delete_when_done = 0""",
                (next_attempt, now, run_id),
            ).rowcount
            if not changed:
                return None
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, next_attempt, capacity, active_load + 1, queued_at, now),
            )
            return run_id, next_attempt

    def claim_next_queued_run(self, max_concurrent_runs: int | None = None) -> str | None:
        """Backward-compatible wrapper returning only the claimed run_id."""
        claimed = self.claim_next_queued_attempt(max_concurrent_runs)
        return claimed[0] if claimed else None

    def record_preprocess_time(
        self, run_id: str, attempt_id: int | None, seconds: float, page_count: int,
    ) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if attempt_id is not None:
                db.execute(
                    """UPDATE run_attempts
                       SET preprocess_seconds = ?, page_count = ?
                       WHERE run_id = ? AND attempt_id = ? AND finished_at IS NULL""",
                    (max(0.0, float(seconds)), int(page_count), run_id, attempt_id),
                )
            else:
                db.execute(
                    """UPDATE run_attempts
                       SET preprocess_seconds = ?, page_count = ?
                       WHERE run_id = ? AND finished_at IS NULL""",
                    (max(0.0, float(seconds)), int(page_count), run_id),
                )

    def record_metadata_time(
        self, run_id: str, seconds: float, *, attempt_id: int | None = None,
    ) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if attempt_id is not None:
                db.execute(
                    """UPDATE run_attempts
                       SET metadata_seconds = ?
                       WHERE run_id = ? AND attempt_id = ?""",
                    (max(0.0, float(seconds)), run_id, attempt_id),
                )
            else:
                db.execute(
                    """UPDATE run_attempts
                       SET metadata_seconds = ?
                       WHERE run_id = ? AND attempt_id = (
                           SELECT MAX(attempt_id) FROM run_attempts WHERE run_id = ?
                       )""",
                    (max(0.0, float(seconds)), run_id, run_id),
                )

    @staticmethod
    def _pending_auto_extraction_count(db: sqlite3.Connection, run_id: str) -> int:
        rows = db.execute(
            """SELECT model_crop_path, user_crop_path
               FROM records
               WHERE run_id = ? AND extraction_status IN ('not_started', 'queued', 'processing')""",
            (run_id,),
        ).fetchall()
        return sum(
            1
            for row in rows
            if not _is_manual_crop(str(row["model_crop_path"])) and not row["user_crop_path"]
        )

    def pending_auto_extraction_count(self, run_id: str) -> int:
        with self.connect() as db:
            return self._pending_auto_extraction_count(db, run_id)

    def finish_attempt(
        self,
        run_id: str,
        attempt_id: int,
        *,
        failure: str | None = None,
        interrupted: bool = False,
    ) -> str | None:
        """Atomically write terminal run state and close the attempt slot."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT status, error FROM runs WHERE id = ? AND attempt_id = ?",
                (run_id, attempt_id),
            ).fetchone()
            open_attempt = db.execute(
                "SELECT 1 FROM run_attempts WHERE run_id = ? AND attempt_id = ? AND finished_at IS NULL",
                (run_id, attempt_id),
            ).fetchone()
            if not run or not open_attempt:
                return "stale"

            error = run["error"]
            if run["status"] in {"cancelling", "cancelled"}:
                final_status = "cancelled"
            elif interrupted:
                final_status = "interrupted"
                error = "后端中断，请重新上传 PDF"
            elif failure:
                final_status = "failed"
                error = failure
            elif run["status"] == "extracting":
                if self._pending_auto_extraction_count(db, run_id) > 0:
                    return None
                failed_count = int(
                    db.execute(
                        "SELECT COUNT(*) FROM records WHERE run_id = ? AND extraction_status = 'failed'",
                        (run_id,),
                    ).fetchone()[0]
                )
                final_status = "partial_failed" if (failed_count > 0 or error) else "completed"
            elif run["status"] in {"completed", "partial_failed", "failed", "interrupted"}:
                final_status = str(run["status"])
            else:
                final_status = "failed"
                error = error or "扫描未正常结束"

            now = utc_now()
            db.execute(
                "UPDATE runs SET status = ?, error = ?, updated_at = ? WHERE id = ? AND attempt_id = ?",
                (final_status, error, now, run_id, attempt_id),
            )
            db.execute("DELETE FROM active_refinements WHERE run_id = ?", (run_id,))
            db.execute(
                """UPDATE run_attempts
                   SET finished_at = ?,
                       result = ?,
                       seconds_per_point = COALESCE(
                           seconds_per_point,
                           (SELECT seconds_per_point FROM inspection_timing WHERE run_id = ?)
                       ),
                       completed_points = MAX(
                           completed_points,
                           COALESCE((SELECT completed_in_attempt FROM inspection_timing WHERE run_id = ?), 0)
                       )
                   WHERE run_id = ? AND attempt_id = ? AND finished_at IS NULL""",
                (now, final_status, run_id, run_id, run_id, attempt_id),
            )
            return final_status

    def extraction_counts(self, run_id: str) -> tuple[int, int]:
        with self.connect() as db:
            row = db.execute(
                """SELECT COALESCE(SUM(extraction_status IN ('queued','processing')), 0),
                          COALESCE(SUM(extraction_status = 'failed'), 0)
                   FROM records WHERE run_id = ?""",
                (run_id,),
            ).fetchone()
            return int(row[0]), int(row[1])

    def unstarted_extractions(self, run_id: str) -> list[str]:
        with self.connect() as db:
            rows = db.execute("SELECT id FROM records WHERE run_id = ? AND extraction_status = 'not_started' ORDER BY sequence", (run_id,)).fetchall()
            return [str(row[0]) for row in rows]

    def update_run(self, run_id: str, *, attempt_id: int | None = None, **fields: Any) -> None:
        allowed = {
            "status",
            "total_pages",
            "current_page",
            "current_module",
            "error",
        }
        values = {key: value for key, value in fields.items() if key in allowed}
        values["updated_at"] = utc_now()
        assignments = ", ".join(f"{key} = ?" for key in values)
        where = "id = ? AND status NOT IN ('cancelling', 'cancelled')"
        params: list[Any] = [*values.values(), run_id]
        if attempt_id is not None:
            where += " AND attempt_id = ?"
            params.append(attempt_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(f"UPDATE runs SET {assignments} WHERE {where}", params)
            if cursor.rowcount and "total_pages" in values:
                if attempt_id is not None:
                    db.execute(
                        "UPDATE run_attempts SET page_count = ? WHERE run_id = ? AND attempt_id = ? AND finished_at IS NULL",
                        (values["total_pages"], run_id, attempt_id),
                    )
                else:
                    db.execute(
                        "UPDATE run_attempts SET page_count = ? WHERE run_id = ? AND finished_at IS NULL",
                        (values["total_pages"], run_id),
                    )
            if cursor.rowcount and values.get("status") == "extracting":
                # The page pipeline is over. A failed page may never have emitted a crop.
                db.execute(
                    """UPDATE inspection_points SET state = 'failed', started_tick = NULL
                       WHERE run_id = ? AND state = 'pending' AND NOT EXISTS (
                           SELECT 1 FROM records r WHERE r.run_id = inspection_points.run_id
                             AND r.page_index = inspection_points.page_index
                             AND r.candidate_key = inspection_points.candidate_key)""", (run_id,),
                )
            if cursor.rowcount and values.get("status") in {"completed", "partial_failed", "failed", "interrupted", "cancelled"}:
                db.execute("DELETE FROM active_refinements WHERE run_id = ?", (run_id,))

    def request_cancellation(self, run_id: str, *, has_background_stage1: bool = False) -> str | None:
        """Atomically claim cancellation and prevent queued/in-flight extraction writes."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            status = row["status"]
            pending = db.execute(
                "SELECT 1 FROM records WHERE run_id = ? AND extraction_status IN ('queued', 'processing') LIMIT 1",
                (run_id,),
            ).fetchone()
            has_open_attempt = db.execute(
                "SELECT 1 FROM run_attempts WHERE run_id = ? AND finished_at IS NULL LIMIT 1",
                (run_id,),
            ).fetchone() is not None
            if status == 'queued':
                status = 'cancelled'
            elif status in {'rendering', 'processing'}:
                status = 'cancelling'
            elif status == 'extracting':
                status = 'cancelling' if has_open_attempt else 'cancelled'
            elif status in {'completed', 'partial_failed', 'failed'} and (pending or has_background_stage1):
                status = 'cancelled'
            elif status not in {'cancelling', 'cancelled'}:
                return status
            now = utc_now()
            db.execute("UPDATE runs SET status = ?, updated_at = ? WHERE id = ?", (status, now, run_id))
            db.execute(
                "UPDATE records SET extraction_status = 'cancelled', extraction_error = NULL, updated_at = ? "
                "WHERE run_id = ? AND extraction_status IN ('queued', 'processing')", (now, run_id),
            )
            db.execute("DELETE FROM active_refinements WHERE run_id = ?", (run_id,))
            return status

    def cancellation_requested(self, run_id: str, *, attempt_id: int | None = None) -> bool:
        with self.connect() as db:
            row = db.execute(
                "SELECT status, delete_when_done, attempt_id FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not row:
                return True
            if attempt_id is not None and int(row["attempt_id"] or 0) != attempt_id:
                return True
            return row["status"] in {"cancelling", "cancelled"} or bool(row["delete_when_done"])

    def finish_cancellation(self, run_id: str, *, attempt_id: int | None = None) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if attempt_id is not None:
                db.execute(
                    "UPDATE runs SET status = 'cancelled', updated_at = ? WHERE id = ? AND attempt_id = ? AND status = 'cancelling'",
                    (utc_now(), run_id, attempt_id),
                )
            else:
                db.execute(
                    "UPDATE runs SET status = 'cancelled', updated_at = ? WHERE id = ? AND status = 'cancelling'",
                    (utc_now(), run_id),
                )
            db.execute("DELETE FROM active_refinements WHERE run_id = ?", (run_id,))

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def get_run_snapshot(
        self, run_id: str, *, max_concurrent_runs: int | None = None,
    ) -> dict[str, Any] | None:
        """Read the table, progress, and queue wait at the same committed SQLite version."""
        capacity = max(1, int(max_concurrent_runs if max_concurrent_runs is not None else CONCURRENCY.max_concurrent_runs))
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            progress = self._get_progress(db, run_id)
            progress["pending_auto_extractions"] = self._pending_auto_extraction_count(db, run_id)
            return {
                **dict(row),
                "records": self._list_records(db, run_id),
                "progress": progress,
                "queue_wait": estimate_queue_wait(db, run_id, capacity) if row["status"] == "queued" else None,
            }

    @staticmethod
    def _delete_run_rows(db: sqlite3.Connection, run_id: str) -> str | None:
        row = db.execute("SELECT run_dir FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return None
        db.execute(
            "DELETE FROM crop_revisions WHERE record_id IN "
            "(SELECT id FROM records WHERE run_id = ?)",
            (run_id,),
        )
        for table in (
            "records", "active_refinements", "page_progress",
            "inspection_points", "inspection_timing", "deleted_candidates", "run_attempts",
        ):
            db.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
        db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        return str(row["run_dir"])

    def request_run_deletion(self, run_id: str, *, defer: bool = False) -> tuple[str | None, bool]:
        """Delete a terminal run or defer cleanup until active work exits."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT run_dir, status FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not row:
                return None, False
            has_open_attempt = db.execute(
                "SELECT 1 FROM run_attempts WHERE run_id = ? AND finished_at IS NULL LIMIT 1",
                (run_id,),
            ).fetchone() is not None
            if defer or has_open_attempt or row["status"] in {"rendering", "processing", "extracting", "cancelling"}:
                db.execute(
                    """UPDATE runs
                       SET delete_when_done = 1,
                           status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE status END,
                           updated_at = ?
                       WHERE id = ?""",
                    (utc_now(), run_id),
                )
                return str(row["run_dir"]), True
            return self._delete_run_rows(db, run_id), False

    def finalize_requested_deletion(self, run_id: str) -> str | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT delete_when_done FROM runs
                   WHERE id = ?
                     AND status NOT IN ('rendering', 'processing', 'extracting', 'cancelling')""",
                (run_id,),
            ).fetchone()
            if not row or not row["delete_when_done"]:
                return None
            if db.execute(
                "SELECT 1 FROM run_attempts WHERE run_id = ? AND finished_at IS NULL LIMIT 1",
                (run_id,),
            ).fetchone():
                return None
            return self._delete_run_rows(db, run_id)

    def upsert_refined_record(self, run_id: str, event: dict[str, Any]) -> str | None:
        page_index = int(event["page_index"])
        candidate_key = str(event["candidate_key"])
        record_id = f"{run_id}-p{page_index}-{candidate_key}"
        now = utc_now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            metadata = db.execute(
                "SELECT project, revision, author, drawing_date, status FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if not metadata or metadata['status'] in {'cancelling', 'cancelled'}:
                return None
            if db.execute(
                "SELECT 1 FROM deleted_candidates WHERE run_id = ? AND page_index = ? AND candidate_key = ?",
                (run_id, page_index, candidate_key),
            ).fetchone():
                return ""
            page = db.execute("SELECT stage1_modules FROM page_progress WHERE run_id = ? AND page_index = ?",
                              (run_id, page_index)).fetchone()
            modules = json.loads(page[0] or "[]") if page else []
            module_index = self._match_module(event.get("marker_bbox_full_image"), modules)
            if not modules:
                module_index = int(event.get("module_index") or 0) or None
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM records WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            db.execute(
                """INSERT INTO records (
                    id, run_id, candidate_key, sequence,
                    project, revision, author, drawing_date, module, module_index,
                    page_index, fai, spc, description,
                    nominal, usl, lsl, hundred_percent, dc, points,
                    page_width, page_height, model_bbox, model_crop_path,
                    marker_bbox, source_page_path, recovery_status, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, NULL, ?,
                    ?, ?, ?, ?,
                    NULL, NULL, NULL, NULL, NULL, NULL,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(run_id, page_index, candidate_key) DO UPDATE SET
                    module_index = excluded.module_index,
                    page_width = excluded.page_width,
                    page_height = excluded.page_height,
                    model_bbox = excluded.model_bbox,
                    model_crop_path = excluded.model_crop_path,
                    marker_bbox = excluded.marker_bbox,
                    source_page_path = excluded.source_page_path,
                    recovery_status = excluded.recovery_status,
                    updated_at = excluded.updated_at
                """,
                (
                    record_id,
                    run_id,
                    event["candidate_key"],
                    sequence,
                    *(tuple(metadata[key] for key in ("project", "revision", "author", "drawing_date"))),
                    module_index,
                    int(event["page_index"]),
                    event.get("fai_number"),
                    event.get("spc_code"),
                    None,
                    int(event["page_width"]),
                    int(event["page_height"]),
                    json.dumps(event["final_bbox_full_image"]),
                    event["refined_crop_path_absolute"],
                    json.dumps(event.get("marker_bbox_full_image")),
                    event["page_image"],
                    event.get("status"),
                    now,
                    now,
                ),
            )
        return record_id

    def update_refinement(self, run_id: str, event: dict[str, Any]) -> None:
        page_index = int(event["page_index"])
        candidate_key = str(event["candidate_key"])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if event["type"] == "refinement_finished":
                db.execute(
                    "DELETE FROM active_refinements WHERE run_id = ? AND page_index = ? AND candidate_key = ?",
                    (run_id, page_index, candidate_key),
                )
                if event.get("status") == "error":
                    db.execute(
                        """UPDATE inspection_points SET state = 'failed', started_tick = NULL
                           WHERE run_id = ? AND page_index = ? AND candidate_key = ? AND state = 'pending'""",
                        (run_id, page_index, candidate_key),
                    )
                return
            bbox = event.get("bbox")
            if not isinstance(bbox, list) or len(bbox) != 4:
                return
            if event["type"] == "refinement_started":
                self._start_inspection_point(db, run_id, page_index, candidate_key)
            db.execute(
                """INSERT INTO active_refinements (
                    run_id, page_index, candidate_key, module_index, fai_number,
                    round_number, bbox, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, page_index, candidate_key) DO UPDATE SET
                    round_number = excluded.round_number,
                    bbox = excluded.bbox,
                    updated_at = excluded.updated_at
                WHERE excluded.round_number >= active_refinements.round_number""",
                (
                    run_id, page_index, candidate_key,
                    event.get("module_index"), event.get("fai_number"),
                    int(event.get("round") or 0), json.dumps(bbox), utc_now(),
                ),
            )

    def save_stage1_progress(self, run_id: str, event: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not run or run[0] in {'cancelling', 'cancelled', 'interrupted'}:
                return
            db.execute(
                """INSERT INTO page_progress(
                    run_id, page_index, page_width, page_height,
                    overview_path, stage1_modules, stage2_modules
                ) VALUES (?, ?, ?, ?, ?, ?, '{}')
                ON CONFLICT(run_id, page_index) DO UPDATE SET
                    page_width = excluded.page_width,
                    page_height = excluded.page_height,
                    overview_path = excluded.overview_path,
                    stage1_modules = excluded.stage1_modules
                """,
                (
                    run_id,
                    int(event["page_index"]),
                    int(event["page_width"]),
                    int(event["page_height"]),
                    event.get("visualization_path"),
                    json.dumps(event.get("modules", [])),
                ),
            )
            modules = event.get("modules", [])
            rows = db.execute("SELECT id, marker_bbox FROM records WHERE run_id = ? AND page_index = ?",
                              (run_id, int(event["page_index"]))).fetchall()
            for row in rows:
                try:
                    marker = json.loads(row["marker_bbox"] or "null")
                    if marker is None:
                        continue
                    index = self._match_module(marker, modules)
                except (TypeError, ValueError):
                    index = None
                db.execute("UPDATE records SET module_index = ? WHERE id = ?", (index, row["id"]))

    def ensure_page_dimensions(
        self, run_id: str, page_sizes: list[tuple[int, int, int]]
    ) -> None:
        if not page_sizes:
            return
        with self.connect() as db:
            db.executemany(
                """INSERT INTO page_progress(run_id, page_index, page_width, page_height)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(run_id, page_index) DO UPDATE SET
                       page_width = excluded.page_width,
                       page_height = excluded.page_height""",
                ((run_id, int(page_index), int(width), int(height)) for page_index, width, height in page_sizes),
            )

    def save_stage2_progress(self, run_id: str, event: dict[str, Any]) -> None:
        page_index = int(event["page_index"])
        module_index = str(int(event["module_index"]))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT stage2_modules FROM page_progress WHERE run_id = ? AND page_index = ?",
                (run_id, page_index),
            ).fetchone()
            modules = json.loads(row[0]) if row else {}
            existing = modules.get(module_index)
            incoming_clusters = list(event.get("valid_clusters", []))
            incoming_count = int(event.get("valid_cluster_count", 0))
            if isinstance(existing, dict):
                merged_clusters: list[dict[str, Any]] = []
                seen_keys: set[str] = set()
                for cluster in [*existing.get("valid_clusters", []), *incoming_clusters]:
                    key = cluster.get("recovery_key") if isinstance(cluster, dict) else None
                    if key and key in seen_keys:
                        continue
                    if key:
                        seen_keys.add(key)
                    merged_clusters.append(cluster)
                valid_clusters = merged_clusters
                valid_cluster_count = max(
                    int(existing.get("valid_cluster_count", 0)),
                    len(merged_clusters),
                    incoming_count,
                )
            else:
                valid_clusters = incoming_clusters
                valid_cluster_count = incoming_count
            modules[module_index] = {
                "module_index": int(event["module_index"]),
                "module_total": int(event.get("module_total") or 0),
                "module_bbox_full_image": event["module_bbox_full_image"],
                "module_width": int(event["module_width"]),
                "module_height": int(event["module_height"]),
                "status": event.get("status", "ok"),
                "tile_failures": event.get("tile_failures", []),
                "tile_conflicts": event.get("tile_conflicts", []),
                "valid_cluster_count": valid_cluster_count,
                "valid_clusters": valid_clusters,
                "page_metadata": event.get("page_metadata"),
                "visualization_path": event.get("visualization_path"),
            }
            if row:
                db.execute(
                    """UPDATE page_progress SET stage2_modules = ?
                    WHERE run_id = ? AND page_index = ?""",
                    (json.dumps(modules), run_id, page_index),
                )
            else:
                db.execute(
                    """INSERT INTO page_progress(
                        run_id, page_index, page_width, page_height, stage2_modules
                    ) VALUES (?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        page_index,
                        int(event["page_width"]),
                        int(event["page_height"]),
                        json.dumps(modules),
                    ),
                )

    def get_progress(self, run_id: str) -> dict[str, Any]:
        with self.connect() as db:
            return self._get_progress(db, run_id)

    def _get_progress(self, db: sqlite3.Connection, run_id: str) -> dict[str, Any]:
        run_row = db.execute(
            "SELECT status, total_pages, current_page FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        run_status = str(run_row["status"]) if run_row else ""
        total_pages = int(run_row["total_pages"] or 0) if run_row else 0
        current_page = int(run_row["current_page"] or 0) if run_row else 0
        rows = db.execute(
            "SELECT * FROM page_progress WHERE run_id = ? ORDER BY page_index",
            (run_id,),
        ).fetchall()
        refined_count = db.execute(
            "SELECT COUNT(*) FROM records WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
        active_rows = db.execute(
            "SELECT * FROM active_refinements WHERE run_id = ? ORDER BY page_index, candidate_key",
            (run_id,),
        ).fetchall()
        refinements_by_page: dict[int, list[dict[str, Any]]] = {}
        for raw in active_rows:
            active = dict(raw)
            active["bbox"] = json.loads(active["bbox"])
            refinements_by_page.setdefault(active["page_index"], []).append(active)
        pages: list[dict[str, Any]] = []
        stage2_count_by_page: dict[int, int] = {}
        module_count = 0
        candidate_count = 0
        for raw in rows:
            row = dict(raw)
            stage1_modules = json.loads(row["stage1_modules"] or "[]")
            stage2_modules = json.loads(row["stage2_modules"] or "{}")
            module_count += len(stage1_modules)
            page_stage2_count = sum(
                int(item.get("valid_cluster_count", 0))
                for item in stage2_modules.values()
            )
            stage2_count_by_page[int(row["page_index"])] = page_stage2_count
            candidate_count += page_stage2_count
            pages.append(
                {
                    "page_index": row["page_index"],
                    "page_width": row["page_width"],
                    "page_height": row["page_height"],
                    "has_overview": bool(row["overview_path"]),
                    "stage1_modules": stage1_modules,
                    "stage2_modules": stage2_modules,
                    "active_refinements": refinements_by_page.get(row["page_index"], []),
                }
            )

        has_plan = (
            db.execute(
                "SELECT 1 FROM inspection_timing WHERE run_id = ?", (run_id,)
            ).fetchone()
            is not None
        )
        points_by_page: dict[int, dict[str, int]] = {}
        if has_plan:
            for pt_row in db.execute(
                """SELECT page_index,
                          COUNT(*) AS total,
                          COALESCE(SUM(state = 'completed'), 0) AS completed,
                          COALESCE(SUM(state = 'failed'), 0) AS failed,
                          COALESCE(SUM(state = 'pending'), 0) AS pending
                   FROM inspection_points
                   WHERE run_id = ?
                   GROUP BY page_index""",
                (run_id,),
            ).fetchall():
                points_by_page[int(pt_row["page_index"])] = {
                    "total": int(pt_row["total"]),
                    "completed": int(pt_row["completed"]),
                    "failed": int(pt_row["failed"]),
                    "pending": int(pt_row["pending"]),
                }

        auto_records_by_page: dict[int, dict[str, int]] = {}
        for rec_row in db.execute(
            "SELECT page_index, model_crop_path, extraction_status FROM records WHERE run_id = ?",
            (run_id,),
        ).fetchall():
            if _is_manual_crop(rec_row["model_crop_path"]):
                continue
            p_idx = int(rec_row["page_index"])
            stats = auto_records_by_page.setdefault(
                p_idx, {"total": 0, "extracted": 0, "failed": 0, "pending": 0}
            )
            stats["total"] += 1
            st = rec_row["extraction_status"]
            if st in {"completed", "needs_review"}:
                stats["extracted"] += 1
            elif st == "failed":
                stats["failed"] += 1
            elif st in {"not_started", "queued", "processing"}:
                stats["pending"] += 1

        page_indices = (
            set(range(1, total_pages + 1))
            | set(stage2_count_by_page)
            | set(points_by_page)
            | set(auto_records_by_page)
            | set(refinements_by_page)
        )
        page_summaries: dict[str, dict[str, Any]] = {}
        for p_idx in sorted(page_indices):
            has_active = bool(refinements_by_page.get(p_idx))
            if has_plan:
                pts = points_by_page.get(p_idx)
                page_fai_total = pts["total"] if pts else 0
                page_refined = pts["completed"] if pts else 0
                page_failed = pts["failed"] if pts else 0
                page_pending = pts["pending"] if pts else 0
                if page_fai_total > 0:
                    page_completed = page_pending == 0 and not has_active
                else:
                    page_completed = not has_active and (
                        run_status in {"extracting", "completed", "partial_failed"}
                        or current_page > p_idx
                    )
            else:
                rec_stats = auto_records_by_page.get(
                    p_idx, {"total": 0, "extracted": 0, "failed": 0, "pending": 0}
                )
                s2_count = stage2_count_by_page.get(p_idx, 0)
                page_fai_total = max(s2_count, rec_stats["total"])
                page_refined = rec_stats["extracted"]
                page_failed = rec_stats["failed"]
                if page_fai_total > 0:
                    has_unarrived = s2_count > rec_stats["total"]
                    page_completed = (
                        not has_active
                        and not has_unarrived
                        and rec_stats["pending"] == 0
                        and (
                            page_refined + page_failed >= page_fai_total
                            or run_status in {"completed", "partial_failed"}
                        )
                    )
                else:
                    page_completed = not has_active and (
                        run_status in {"extracting", "completed", "partial_failed"}
                        or current_page > p_idx
                    )
            page_summaries[str(p_idx)] = {
                "fai_total": page_fai_total,
                "refined_count": page_refined,
                "failed_count": page_failed,
                "page_completed": page_completed,
            }

        percent = round(refined_count / candidate_count * 100) if candidate_count else 0
        return {
            "inspection": self._inspection_progress(db, run_id),
            "stage1_module_count": module_count,
            "candidate_count": candidate_count,
            "refined_count": refined_count,
            "percent": min(100, percent),
            "pages": pages,
            "page_summaries": page_summaries,
        }

    def list_records(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            return self._list_records(db, run_id)

    def _list_records(self, db: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT * FROM records WHERE run_id = ?", (run_id,)
        ).fetchall()
        counts = {
            row["record_id"]: int(row["cnt"])
            for row in db.execute(
                """SELECT cr.record_id, COUNT(*) AS cnt
                   FROM crop_revisions cr
                   JOIN records r ON r.id = cr.record_id
                   WHERE r.run_id = ? AND cr.history_index IS NOT NULL
                   GROUP BY cr.record_id""",
                (run_id,),
            ).fetchall()
        }
        records = [
            self._serialize_record(dict(row), history_count=counts.get(row["id"], 1))
            for row in rows
        ]

        def fai_key(item: dict[str, Any]) -> tuple[int, float | str, int]:
            value = (item.get("fai") or "").strip()
            try:
                return (0, float(value), item["sequence"])
            except ValueError:
                return (1, value.lower(), item["sequence"])

        return sorted(records, key=fai_key)

    def get_record(self, run_id: str, record_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM records WHERE run_id = ? AND id = ?",
                (run_id, record_id),
            ).fetchone()
            if not row:
                return None
            count = int(
                db.execute(
                    "SELECT COUNT(*) FROM crop_revisions WHERE record_id = ? AND history_index IS NOT NULL",
                    (record_id,),
                ).fetchone()[0]
            )
        return self._serialize_record(dict(row), history_count=count)

    def delete_record(self, run_id: str, record_id: str) -> dict[str, Any] | None:
        """Atomically delete one inspection row and tombstone its candidate key."""
        now = utc_now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id, page_index, candidate_key, fai FROM records WHERE run_id = ? AND id = ?",
                (run_id, record_id),
            ).fetchone()
            if not row:
                return None
            page_index = int(row["page_index"])
            candidate_key = str(row["candidate_key"])
            db.execute("DELETE FROM crop_revisions WHERE record_id = ?", (record_id,))
            db.execute("DELETE FROM records WHERE run_id = ? AND id = ?", (run_id, record_id))
            db.execute(
                "DELETE FROM active_refinements WHERE run_id = ? AND page_index = ? AND candidate_key = ?",
                (run_id, page_index, candidate_key),
            )
            removed = db.execute(
                "DELETE FROM inspection_points WHERE run_id = ? AND page_index = ? AND candidate_key = ?",
                (run_id, page_index, candidate_key),
            )
            if removed.rowcount:
                db.execute(
                    """UPDATE runs
                       SET estimated_points = (SELECT COUNT(*) FROM inspection_points WHERE run_id = ?)
                       WHERE id = ?""",
                    (run_id, run_id),
                )
            db.execute(
                """INSERT OR REPLACE INTO deleted_candidates(run_id, page_index, candidate_key, deleted_at)
                   VALUES (?, ?, ?, ?)""",
                (run_id, page_index, candidate_key, now),
            )
            return dict(row)

    def create_manual_record(self, run_id: str, event: dict[str, Any]) -> str:
        """Persist a user-selected region even when the FAI is still unknown."""
        candidate_key = str(event["candidate_key"])
        page_index = int(event["page_index"])
        record_id = f"{run_id}-p{page_index}-{candidate_key}"
        now = utc_now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT project, revision, author, drawing_date FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            db.execute(
                "DELETE FROM deleted_candidates WHERE run_id = ? AND page_index = ? AND candidate_key = ?",
                (run_id, page_index, candidate_key),
            )
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM records WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            db.execute(
                """INSERT INTO records (
                    id, run_id, candidate_key, sequence,
                    project, revision, author, drawing_date, module, module_index,
                    page_index, fai, spc, description, nominal, usl, lsl,
                    hundred_percent, dc, points, page_width, page_height,
                    model_bbox, model_crop_path, marker_bbox, source_page_path,
                    created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(run_id, page_index, candidate_key) DO NOTHING""",
                (
                    record_id, run_id, candidate_key, sequence,
                    *(tuple(run) if run else (None, None, None, None)),
                    event.get("module"), int(event.get("module_index") or 0),
                    int(event["page_index"]), event.get("fai"), event.get("spc"),
                    event.get("description"), event.get("nominal"), event.get("usl"),
                    event.get("lsl"), event.get("hundred_percent"), event.get("dc"),
                    event.get("points"), int(event["page_width"]),
                    int(event["page_height"]), json.dumps(event["bbox"]),
                    str(event["crop_path"]),
                    json.dumps(event.get("marker_bbox")) if event.get("marker_bbox") else None,
                    str(event["source_page_path"]), now, now,
                ),
            )
        return record_id

    def update_record_fields(self, run_id: str, record_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "project", "revision", "author", "drawing_date", "module", "fai",
            "spc", "description", "nominal", "usl", "lsl", "hundred_percent",
            "dc", "points",
        }
        values = {key: value for key, value in fields.items() if key in allowed}
        if not values:
            raise ValueError("没有可更新的检验字段")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT user_edited_fields FROM records WHERE run_id = ? AND id = ?",
                (run_id, record_id),
            ).fetchone()
            if not row:
                return None
            edited = set(json.loads(row[0] or "[]"))
            edited.update(values)
            values["user_edited_fields"] = json.dumps(sorted(edited))
            values["updated_at"] = utc_now()
            assignments = ", ".join(f"{key} = ?" for key in values)
            db.execute(
                f"UPDATE records SET {assignments} WHERE run_id = ? AND id = ?",
                (*values.values(), run_id, record_id),
            )
        return self.get_record(run_id, record_id)

    def update_run_metadata(self, run_id: str, field: str, value: str | None) -> None:
        allowed = {"project", "revision", "author", "drawing_date"}
        if field not in allowed:
            raise ValueError("不允许修改该图纸资料字段")
        lock_field = f"{field}_user_set"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                f"UPDATE runs SET {field} = ?, {lock_field} = 1 WHERE id = ?",
                (value, run_id),
            )
            db.execute(
                f"UPDATE records SET {field} = ?, updated_at = ? WHERE run_id = ?",
                (value, utc_now(), run_id),
            )

    def pending_page1_metadata_fields(self, run_id: str) -> list[str]:
        with self.connect() as db:
            row = db.execute(
                """SELECT status, project, revision, author, drawing_date,
                          project_user_set, revision_user_set, author_user_set, drawing_date_user_set
                   FROM runs WHERE id = ?""",
                (run_id,),
            ).fetchone()
        if not row or row["status"] in {"cancelling", "cancelled"}:
            return []
        return [
            field
            for field in ("project", "revision", "author", "drawing_date")
            if not int(row[f"{field}_user_set"] or 0) and not (row[field] and str(row[field]).strip())
        ]

    def needs_page1_metadata(self, run_id: str) -> bool:
        return bool(self.pending_page1_metadata_fields(run_id))

    def fill_page1_metadata(self, run_id: str, fields: dict[str, str]) -> list[str]:
        """Fill blank, non-user-locked top-level metadata from Page 1 extraction."""
        mapping = {
            "project": "project",
            "revision": "revision",
            "author": "author",
            "date": "drawing_date",
            "drawing_date": "drawing_date",
        }
        normalized: dict[str, str] = {}
        for raw_key, raw_value in fields.items():
            db_field = mapping.get(raw_key)
            if db_field and isinstance(raw_value, str) and raw_value.strip():
                normalized[db_field] = raw_value.strip()
        if not normalized:
            return []
        now = utc_now()
        filled: list[str] = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                """SELECT status, project, revision, author, drawing_date,
                          project_user_set, revision_user_set, author_user_set, drawing_date_user_set
                   FROM runs WHERE id = ?""",
                (run_id,),
            ).fetchone()
            if not run or run["status"] in {"cancelling", "cancelled"}:
                return []
            for field, value in normalized.items():
                lock_field = f"{field}_user_set"
                if int(run[lock_field] or 0) or (run[field] and str(run[field]).strip()):
                    continue
                cursor = db.execute(
                    f"""UPDATE runs SET {field} = ?, updated_at = ?
                        WHERE id = ? AND {lock_field} = 0
                          AND ({field} IS NULL OR TRIM({field}) = '')""",
                    (value, now, run_id),
                )
                if not cursor.rowcount:
                    continue
                filled.append(field)
                rows = db.execute(
                    f"""SELECT id, user_edited_fields FROM records
                        WHERE run_id = ? AND ({field} IS NULL OR TRIM({field}) = '')""",
                    (run_id,),
                ).fetchall()
                for rec in rows:
                    edited = set(json.loads(rec["user_edited_fields"] or "[]"))
                    if field in edited:
                        continue
                    db.execute(
                        f"UPDATE records SET {field} = ?, updated_at = ? WHERE id = ?",
                        (value, now, rec["id"]),
                    )
        return filled

    def consolidate_page1_metadata(
        self, run_id: str, module_total: int
    ) -> dict[str, Any]:
        """Fill top-level metadata only from consistent, evidenced module candidates."""
        def candidate_value(module: dict[str, Any], field: str) -> str | None:
            metadata = module.get("page_metadata") or {}
            item = metadata.get(field) if isinstance(metadata, dict) else None
            if not isinstance(item, dict):
                return None
            value, evidence = item.get("value"), item.get("evidence")
            if (
                item.get("status") == "found"
                and isinstance(value, str) and value.strip()
                and isinstance(evidence, str) and evidence.strip()
            ):
                return value.strip()
            return None

        def normalized(value: str) -> str:
            return " ".join(value.split()).casefold()

        with self.connect() as db:
            progress = db.execute(
                "SELECT stage2_modules FROM page_progress WHERE run_id = ? AND page_index = 1",
                (run_id,),
            ).fetchone()
            if not progress:
                return {"status": "collecting", "filled": [], "conflicts": []}
            modules = json.loads(progress["stage2_modules"] or "{}")
            if module_total <= 0 or len(modules) < module_total:
                return {"status": "collecting", "filled": [], "conflicts": []}
            run = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not run:
                return {"status": "missing_run", "filled": [], "conflicts": []}

            filled: list[str] = []
            conflicts: list[str] = []

            def fill_if_empty(db_field: str, value: str) -> bool:
                lock_field = f"{db_field}_user_set"
                if run[db_field] is not None and str(run[db_field]).strip():
                    return False
                if int(run[lock_field] or 0):
                    return False
                cursor = db.execute(
                    f"""UPDATE runs SET {db_field} = ?
                    WHERE id = ? AND {lock_field} = 0
                    AND ({db_field} IS NULL OR TRIM({db_field}) = '')""",
                    (value, run_id),
                )
                if not cursor.rowcount:
                    return False
                db.execute(
                    f"""UPDATE records SET {db_field} = ?, updated_at = ?
                    WHERE run_id = ? AND ({db_field} IS NULL OR TRIM({db_field}) = '')""",
                    (value, utc_now(), run_id),
                )
                return True

            project_values = {
                normalized(value): value
                for module in modules.values()
                if (value := candidate_value(module, "project")) is not None
            }
            if len(project_values) > 1:
                conflicts.append("project")
            elif project_values:
                project_value = next(iter(project_values.values()))
                if fill_if_empty("project", project_value):
                    filled.append("project")

            # These values describe one revision-history row and must never be
            # assembled independently from different module candidates.
            row_candidates: dict[tuple[str, str, str], tuple[str, str, str]] = {}
            for module in modules.values():
                revision = candidate_value(module, "revision")
                author = candidate_value(module, "author")
                date = candidate_value(module, "date")
                if revision and author and date:
                    key = (normalized(revision), normalized(author), normalized(date))
                    row_candidates[key] = (revision, author, date)
            if len(row_candidates) > 1:
                conflicts.append("revision_author_date")
            elif row_candidates:
                revision, author, date = next(iter(row_candidates.values()))
                row_values = {
                    "revision": revision,
                    "author": author,
                    "drawing_date": date,
                }
                has_mismatch = any(
                    run[field] is not None
                    and str(run[field]).strip()
                    and normalized(str(run[field])) != normalized(value)
                    for field, value in row_values.items()
                )
                if has_mismatch:
                    conflicts.append("revision_author_date")
                else:
                    for field, value in row_values.items():
                        if fill_if_empty(field, value):
                            filled.append(field)
            return {
                "status": "complete",
                "filled": filled,
                "conflicts": conflicts,
            }

    def save_user_crop(
        self,
        record_id: str,
        bbox: list[int],
        crop_path: Path,
        crop_sha256: str | None = None,
    ) -> int:
        now = utc_now()
        serialized = json.dumps(bbox)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record = db.execute(
                "SELECT * FROM records WHERE id = ?", (record_id,)
            ).fetchone()
            if not record:
                raise CropHistoryError(404, "检验记录不存在")

            window = db.execute(
                """SELECT id, history_index FROM crop_revisions
                   WHERE record_id = ? AND history_index IS NOT NULL
                   ORDER BY history_index ASC""",
                (record_id,),
            ).fetchall()

            current_status = record["extraction_status"]
            terminal_status = (
                current_status if current_status in TERMINAL_EXTRACTION_STATUSES else None
            )

            if not window:
                model_sha = record["crop_sha256"] if record["user_bbox"] is None else None
                db.execute(
                    """INSERT INTO crop_revisions
                       (record_id, bbox, crop_path, created_at, source, history_index, crop_sha256, extraction_status)
                       VALUES (?, ?, ?, ?, 'model', 0, ?, ?)""",
                    (
                        record_id,
                        record["model_bbox"],
                        record["model_crop_path"],
                        record["created_at"],
                        model_sha,
                        terminal_status,
                    ),
                )
                window_len = 1
            else:
                active_index = max(
                    0, min(len(window) - 1, int(record["active_crop_index"] or 0))
                )
                if terminal_status is not None:
                    db.execute(
                        "UPDATE crop_revisions SET extraction_status = ? WHERE id = ?",
                        (terminal_status, window[active_index]["id"]),
                    )
                if active_index < len(window) - 1:
                    db.execute(
                        "UPDATE crop_revisions SET history_index = NULL "
                        "WHERE record_id = ? AND history_index > ?",
                        (record_id, active_index),
                    )
                window_len = active_index + 1

            if window_len >= MAX_CROP_HISTORY:
                evict_max = window_len - MAX_CROP_HISTORY
                shift = evict_max + 1
                db.execute(
                    "UPDATE crop_revisions SET history_index = NULL "
                    "WHERE record_id = ? AND history_index IS NOT NULL AND history_index <= ?",
                    (record_id, evict_max),
                )
                db.execute(
                    "UPDATE crop_revisions SET history_index = history_index - ? "
                    "WHERE record_id = ? AND history_index IS NOT NULL",
                    (shift, record_id),
                )
                next_index = MAX_CROP_HISTORY - 1
            else:
                next_index = window_len

            db.execute(
                """INSERT INTO crop_revisions
                   (record_id, bbox, crop_path, created_at, source, history_index, crop_sha256)
                   VALUES (?, ?, ?, ?, 'user', ?, ?)""",
                (record_id, serialized, str(crop_path), now, next_index, crop_sha256),
            )

            next_status = (
                "not_started"
                if current_status in {"queued", "processing"}
                else current_status
            )
            next_version = int(record["crop_version"] or 0) + 1
            db.execute(
                """UPDATE records
                   SET user_bbox = ?, user_crop_path = ?, active_crop_index = ?,
                       crop_version = ?, extraction_status = ?, updated_at = ?
                   WHERE id = ?""",
                (serialized, str(crop_path), next_index, next_version, next_status, now, record_id),
            )
            return next_version

    def select_crop_revision(
        self, run_id: str, record_id: str, target_index: int, run_dir: Path
    ) -> tuple[dict[str, Any], bool]:
        """Atomically switch a record to a revision in its active 3-slot history window."""
        now = utc_now()
        resolved_run_dir = run_dir.resolve()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record = db.execute(
                "SELECT * FROM records WHERE run_id = ? AND id = ?",
                (run_id, record_id),
            ).fetchone()
            if not record:
                raise CropHistoryError(404, "检验记录不存在")

            window = db.execute(
                """SELECT * FROM crop_revisions
                   WHERE record_id = ? AND history_index IS NOT NULL
                   ORDER BY history_index ASC""",
                (record_id,),
            ).fetchall()
            if len(window) < 2:
                raise CropHistoryError(409, "没有可切换的历史截图版本")
            if target_index < 0 or target_index >= len(window):
                raise CropHistoryError(422, "截图版本索引无效")

            current_index = max(
                0, min(len(window) - 1, int(record["active_crop_index"] or 0))
            )
            if target_index == current_index:
                return self._serialize_record(dict(record), history_count=len(window)), False

            current_status = record["extraction_status"]
            if current_status in TERMINAL_EXTRACTION_STATUSES:
                db.execute(
                    "UPDATE crop_revisions SET extraction_status = ? WHERE id = ?",
                    (current_status, window[current_index]["id"]),
                )

            target = window[target_index]
            try:
                target_path = Path(target["crop_path"]).resolve()
            except OSError as exc:
                raise CropHistoryError(404, "历史截图文件不存在") from exc
            if resolved_run_dir not in target_path.parents or not target_path.is_file():
                raise CropHistoryError(404, "历史截图文件不存在")

            target_sha256 = target["crop_sha256"]
            if not target_sha256:
                target_sha256 = hashlib.sha256(target_path.read_bytes()).hexdigest()
                db.execute(
                    "UPDATE crop_revisions SET crop_sha256 = ? WHERE id = ?",
                    (target_sha256, target["id"]),
                )

            if target["source"] == "model":
                next_user_bbox = None
                next_user_crop_path = None
            else:
                next_user_bbox = target["bbox"]
                next_user_crop_path = str(target_path)

            interrupted_active = current_status in {"queued", "processing"}
            next_status = current_status
            next_error = record["extraction_error"]
            if interrupted_active:
                target_saved_status = target["extraction_status"]
                if target_saved_status in TERMINAL_EXTRACTION_STATUSES:
                    next_status = target_saved_status
                else:
                    next_status = "cancelled"
                next_error = None

            db.execute(
                """UPDATE records
                   SET user_bbox = ?, user_crop_path = ?, active_crop_index = ?,
                       crop_version = crop_version + 1, crop_sha256 = ?,
                       extraction_status = ?, extraction_error = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    next_user_bbox,
                    next_user_crop_path,
                    target_index,
                    target_sha256,
                    next_status,
                    next_error,
                    now,
                    record_id,
                ),
            )
            updated = db.execute(
                "SELECT * FROM records WHERE id = ?", (record_id,)
            ).fetchone()
            return self._serialize_record(dict(updated), history_count=len(window)), interrupted_active

    def prepare_extraction(
        self, record_id: str, crop_sha256: str, model: str, *,
        expected_version: int | None = None, retry: bool = False,
    ) -> dict[str, Any] | None:
        """Claim a changed crop, or an explicit retry of the current manual crop."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT records.*, runs.status AS run_status FROM records JOIN runs ON runs.id = records.run_id WHERE records.id = ?", (record_id,)
            ).fetchone()
            if not row or row["run_status"] in {"cancelling", "cancelled"}:
                return None
            if expected_version is not None and row["crop_version"] != expected_version:
                return None
            is_manual = _is_manual_crop(row["model_crop_path"])
            if retry:
                if not is_manual or row["extraction_status"] not in {"failed", "needs_review"}:
                    return None
            elif row["crop_sha256"] == crop_sha256 and row["extraction_status"] != "not_started":
                return None
            version = int(row["crop_version"] or 0) + 1
            self._start_inspection_point(db, row["run_id"], row["page_index"], row["candidate_key"])
            db.execute(
                """UPDATE records SET crop_sha256 = ?, crop_version = ?,
                    extraction_status = 'queued', extraction_error = NULL,
                    extraction_result = NULL, extraction_model = ?, updated_at = ?
                WHERE id = ?""",
                (crop_sha256, version, model, utc_now(), record_id),
            )
            result = dict(row)
            result.update(
                crop_sha256=crop_sha256,
                crop_version=version,
                extraction_status="queued",
                extraction_model=model,
                is_manual=is_manual,
                effective_crop_path=row["user_crop_path"] or row["model_crop_path"],
            )
            return result

    def set_extraction_status(
        self, record_id: str, version: int, status: str, *,
        error: str | None = None, result: dict[str, Any] | None = None,
    ) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                """UPDATE records SET extraction_status = ?, extraction_error = ?,
                    extraction_result = ?, updated_at = ?
                WHERE id = ? AND crop_version = ? AND extraction_status != 'cancelled'
                  AND EXISTS (SELECT 1 FROM runs WHERE runs.id = records.run_id
                              AND runs.status NOT IN ('cancelling', 'cancelled'))""",
                (
                    status,
                    error,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    utc_now(),
                    record_id,
                    version,
                ),
            )
            if cursor.rowcount and status == "failed":
                db.execute(
                    """UPDATE inspection_points SET state = 'failed', started_tick = NULL
                       WHERE state = 'pending' AND (run_id, page_index, candidate_key) = (
                           SELECT run_id, page_index, candidate_key FROM records WHERE id = ?)""",
                    (record_id,),
                )
                db.execute(
                    """UPDATE crop_revisions
                       SET extraction_status = 'failed'
                       WHERE record_id = ? AND history_index = (
                           SELECT active_crop_index FROM records WHERE id = ?
                       )""",
                    (record_id, record_id),
                )
            return cursor.rowcount == 1

    def apply_extraction(
        self, record_id: str, version: int, crop_sha256: str,
        fields: dict[str, str], result: dict[str, Any], status: str,
    ) -> bool:
        """Apply extracted values only to blank fields and only for current crop."""
        allowed = {
            "fai", "spc", "description", "nominal", "usl", "lsl",
            "hundred_percent", "dc", "points",
        }
        now = utc_now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT records.crop_sha256, records.crop_version, records.extraction_status, runs.status AS run_status "
                "FROM records JOIN runs ON runs.id = records.run_id WHERE records.id = ?",
                (record_id,),
            ).fetchone()
            if not row or row['run_status'] in {'cancelling', 'cancelled'} or row['extraction_status'] == 'cancelled' or row["crop_version"] != version or row["crop_sha256"] != crop_sha256:
                return False
            current = db.execute(
                "SELECT * FROM records WHERE id = ?", (record_id,)
            ).fetchone()
            # A user can identify the target while an unmarked crop is in flight.
            # Never merge a different FAI's dimensions into that row.
            if (not current["marker_bbox"] and _is_manual_crop(current["model_crop_path"])
                    and current["fai"] and fields.get("fai") and fields["fai"] != current["fai"]):
                status = "needs_review"
                fields = {}
            edited = set(json.loads(current["user_edited_fields"] or "[]"))
            updates = {
                key: value for key, value in fields.items()
                if key in allowed
                and key not in edited
                and value
                and not current[key]
            }
            assignments = [f"{key} = ?" for key in updates]
            assignments.extend([
                "extraction_status = ?", "extraction_error = NULL",
                "extraction_result = ?", "updated_at = ?",
            ])
            db.execute(
                f"UPDATE records SET {', '.join(assignments)} WHERE id = ? AND crop_version = ?",
                (
                    *updates.values(), status,
                    json.dumps(result, ensure_ascii=False), now,
                    record_id, version,
                ),
            )
            db.execute(
                """UPDATE crop_revisions
                   SET extraction_status = ?, crop_sha256 = COALESCE(crop_sha256, ?)
                   WHERE record_id = ? AND history_index = (
                       SELECT active_crop_index FROM records WHERE id = ?
                   )""",
                (status, crop_sha256, record_id, record_id),
            )
            if status in {"completed", "needs_review"} and row["run_status"] in {"processing", "extracting"}:
                self._finish_inspection_point(db, current)
            return True

    @staticmethod
    def _serialize_record(row: dict[str, Any], *, history_count: int = 1) -> dict[str, Any]:
        for key in ("model_bbox", "user_bbox", "marker_bbox"):
            row[key] = json.loads(row[key]) if row.get(key) else None
        row["effective_bbox"] = row["user_bbox"] or row["model_bbox"]
        row["effective_crop_path"] = row["user_crop_path"] or row["model_crop_path"]
        row["is_manual"] = _is_manual_crop(row["model_crop_path"])
        row["user_override"] = row["user_bbox"] is not None
        count = history_count if history_count >= 2 else 1
        active_index = int(row.get("active_crop_index") or 0)
        row["crop_history_count"] = count
        row["crop_history_index"] = 0 if count == 1 else max(0, min(count - 1, active_index))
        if row.get("extraction_result"):
            try:
                row["extraction_result"] = json.loads(row["extraction_result"])
            except json.JSONDecodeError:
                row["extraction_result"] = None
        row["user_edited_fields"] = json.loads(row.get("user_edited_fields") or "[]")
        return row

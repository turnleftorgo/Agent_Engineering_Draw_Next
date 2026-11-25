from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
            ):
                if column not in record_columns:
                    db.execute(f"ALTER TABLE records ADD COLUMN {column} {declaration}")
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
            db.execute("CREATE INDEX IF NOT EXISTS idx_runs_pdf_sha256 ON runs(pdf_sha256)")

    def recover_interrupted_runs(self) -> None:
        """Fail non-resumable in-flight work after the scheduler lock is acquired."""
        with self.connect() as db:
            now = utc_now()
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
        import hashlib
        with self.connect() as db:
            rows = db.execute("SELECT * FROM runs WHERE delete_when_done = 0 ORDER BY created_at DESC, id DESC").fetchall()
            for row in rows:
                path = Path(row['pdf_path'])
                if not path.is_file():
                    continue
                saved = row['pdf_sha256']
                if not saved:
                    try:
                        with path.open('rb') as source:
                            saved = hashlib.file_digest(source, 'sha256').hexdigest()
                    except OSError:
                        continue
                    db.execute("UPDATE runs SET pdf_sha256 = ? WHERE id = ?", (saved, row['id']))
                if saved == digest:
                    return dict(row)
        return None

    def resume_run(self, run_id: str) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM runs WHERE id = ? AND delete_when_done = 0", (run_id,)).fetchone()
            if not row or row['status'] not in {'cancelled', 'interrupted', 'partial_failed', 'failed'}:
                return False
            db.execute("""UPDATE records SET extraction_status = 'not_started', extraction_error = NULL,
                       crop_version = crop_version + 1, updated_at = ?
                       WHERE run_id = ? AND extraction_status IN ('failed', 'cancelled', 'queued', 'processing')""",
                       (utc_now(), run_id))
            db.execute("""UPDATE runs SET status = 'queued', resume_requested = 1, error = NULL,
                       backend_instance_id = ?, updated_at = ? WHERE id = ?""",
                       (self.backend_instance_id, utc_now(), run_id))
            return True

    def page_candidate_keys(self, run_id: str, page_index: int) -> list[str]:
        with self.connect() as db:
            rows = db.execute("SELECT candidate_key, model_crop_path FROM records WHERE run_id = ? AND page_index = ?",
                              (run_id, page_index)).fetchall()
        return [row['candidate_key'] for row in rows if Path(row['model_crop_path']).is_file()]

    def queued_run_count(self) -> int:
        with self.connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM runs WHERE status = 'queued'").fetchone()[0])

    def queue_ahead(self, run_id: str) -> int | None:
        """Return the number of queued or active PDFs ahead of this task."""
        with self.connect() as db:
            row = db.execute(
                "SELECT created_at, status FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not row or row["status"] != "queued":
                return None
            count = db.execute(
                """SELECT COUNT(*) FROM runs WHERE status IN ('rendering', 'processing', 'extracting', 'cancelling')
                   OR (status = 'queued' AND (created_at < ? OR (created_at = ? AND id < ?)))""",
                (row["created_at"], row["created_at"], run_id),
            ).fetchone()[0]
            return int(count)

    def claim_next_queued_run(self) -> str | None:
        """Atomically claim the oldest queued task for the sole scheduler worker."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id FROM runs WHERE status = 'queued' AND delete_when_done = 0 ORDER BY created_at, id LIMIT 1"
            ).fetchone()
            if not row:
                return None
            changed = db.execute(
                "UPDATE runs SET status = 'rendering', updated_at = ? WHERE id = ? AND status = 'queued'",
                (utc_now(), row["id"]),
            ).rowcount
            return str(row["id"]) if changed else None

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

    def update_run(self, run_id: str, **fields: Any) -> None:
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
        with self.connect() as db:
            cursor = db.execute(
                f"UPDATE runs SET {assignments} WHERE id = ? AND status NOT IN ('cancelling', 'cancelled')",
                (*values.values(), run_id),
            )
            if cursor.rowcount and values.get("status") in {"completed", "partial_failed", "failed", "interrupted", "cancelled"}:
                db.execute("DELETE FROM active_refinements WHERE run_id = ?", (run_id,))

    def request_cancellation(self, run_id: str) -> str | None:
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
            if status == 'queued':
                status = 'cancelled'
            elif status in {'rendering', 'processing'}:
                status = 'cancelling'
            elif status == 'extracting':
                status = 'cancelled'
            elif status in {'completed', 'failed'} and pending:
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

    def cancellation_requested(self, run_id: str) -> bool:
        with self.connect() as db:
            row = db.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            return not row or row['status'] in {'cancelling', 'cancelled'}

    def finish_cancellation(self, run_id: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE runs SET status = 'cancelled', updated_at = ? WHERE id = ? AND status = 'cancelling'", (utc_now(), run_id))
            db.execute("DELETE FROM active_refinements WHERE run_id = ?", (run_id,))

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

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
        for table in ("records", "active_refinements", "page_progress"):
            db.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
        db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        return str(row["run_dir"])

    def request_run_deletion(self, run_id: str) -> tuple[str | None, bool]:
        """Delete a terminal run or defer cleanup until an active run exits."""
        with self.connect() as db:
            row = db.execute(
                "SELECT run_dir, status FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not row:
                return None, False
            if row["status"] == "queued":
                return self._delete_run_rows(db, run_id), False
            if row["status"] in {"rendering", "processing", "extracting", "cancelling"}:
                db.execute(
                    "UPDATE runs SET delete_when_done = 1, updated_at = ? WHERE id = ?",
                    (utc_now(), run_id),
                )
                return str(row["run_dir"]), True
            return self._delete_run_rows(db, run_id), False

    def finalize_requested_deletion(self, run_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT delete_when_done FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not row or not row["delete_when_done"]:
                return None
            return self._delete_run_rows(db, run_id)

    def upsert_refined_record(self, run_id: str, event: dict[str, Any]) -> str | None:
        record_id = f"{run_id}-p{event['page_index']}-{event['candidate_key']}"
        now = utc_now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            metadata = db.execute(
                "SELECT project, revision, author, drawing_date, status FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if not metadata or metadata['status'] in {'cancelling', 'cancelled'}:
                return None
            page = db.execute("SELECT stage1_modules FROM page_progress WHERE run_id = ? AND page_index = ?",
                              (run_id, int(event["page_index"]))).fetchone()
            modules = json.loads(page[0] or "[]") if page else []
            module_index = self._match_module(event.get("marker_bbox_full_image"), modules)
            if not modules:
                module_index = int(event.get("module_index") or 0) or None
            sequence = db.execute(
                "SELECT COUNT(*) FROM records WHERE run_id = ?", (run_id,)
            ).fetchone()[0] + 1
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
            if event["type"] == "refinement_finished":
                db.execute(
                    "DELETE FROM active_refinements WHERE run_id = ? AND page_index = ? AND candidate_key = ?",
                    (run_id, page_index, candidate_key),
                )
                return
            bbox = event.get("bbox")
            if not isinstance(bbox, list) or len(bbox) != 4:
                return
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

    def save_stage2_progress(self, run_id: str, event: dict[str, Any]) -> None:
        page_index = int(event["page_index"])
        module_index = str(int(event["module_index"]))
        with self.connect() as db:
            row = db.execute(
                "SELECT stage2_modules FROM page_progress WHERE run_id = ? AND page_index = ?",
                (run_id, page_index),
            ).fetchone()
            modules = json.loads(row[0]) if row else {}
            modules[module_index] = {
                "module_index": int(event["module_index"]),
                "module_total": int(event.get("module_total") or 0),
                "module_bbox_full_image": event["module_bbox_full_image"],
                "module_width": int(event["module_width"]),
                "module_height": int(event["module_height"]),
                "status": event.get("status", "ok"),
                "tile_failures": event.get("tile_failures", []),
                "tile_conflicts": event.get("tile_conflicts", []),
                "valid_cluster_count": int(event.get("valid_cluster_count", 0)),
                "valid_clusters": event.get("valid_clusters", []),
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
        module_count = 0
        candidate_count = 0
        for raw in rows:
            row = dict(raw)
            stage1_modules = json.loads(row["stage1_modules"] or "[]")
            stage2_modules = json.loads(row["stage2_modules"] or "{}")
            module_count += len(stage1_modules)
            candidate_count += sum(
                int(item.get("valid_cluster_count", 0))
                for item in stage2_modules.values()
            )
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
        percent = round(refined_count / candidate_count * 100) if candidate_count else 0
        return {
            "stage1_module_count": module_count,
            "candidate_count": candidate_count,
            "refined_count": refined_count,
            "percent": min(100, percent),
            "pages": pages,
        }

    def list_records(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM records WHERE run_id = ?", (run_id,)
            ).fetchall()
        records = [self._serialize_record(dict(row)) for row in rows]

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
        return self._serialize_record(dict(row)) if row else None

    def create_manual_record(self, run_id: str, event: dict[str, Any]) -> str:
        """Persist a user-selected region associated with a Spire FAI marker."""
        candidate_key = str(event["candidate_key"])
        record_id = f"{run_id}-p{int(event['page_index'])}-{candidate_key}"
        now = utc_now()
        with self.connect() as db:
            run = db.execute(
                "SELECT project, revision, author, drawing_date FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            sequence = db.execute(
                "SELECT COUNT(*) FROM records WHERE run_id = ?", (run_id,)
            ).fetchone()[0] + 1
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
            db.execute(
                f"UPDATE runs SET {field} = ?, {lock_field} = 1 WHERE id = ?",
                (value, run_id),
            )
            db.execute(
                f"UPDATE records SET {field} = ?, updated_at = ? WHERE run_id = ?",
                (value, utc_now(), run_id),
            )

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
        self, record_id: str, bbox: list[int], crop_path: Path
    ) -> None:
        now = utc_now()
        serialized = json.dumps(bbox)
        with self.connect() as db:
            db.execute(
                """UPDATE records
                SET user_bbox = ?, user_crop_path = ?, updated_at = ?
                WHERE id = ?""",
                (serialized, str(crop_path), now, record_id),
            )
            db.execute(
                """INSERT INTO crop_revisions(record_id, bbox, crop_path, created_at)
                VALUES (?, ?, ?, ?)""",
                (record_id, serialized, str(crop_path), now),
            )

    def prepare_extraction(
        self, record_id: str, crop_sha256: str, model: str
    ) -> dict[str, Any] | None:
        """Create a new extraction version only when effective crop pixels change."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT records.*, runs.status AS run_status FROM records JOIN runs ON runs.id = records.run_id WHERE records.id = ?", (record_id,)
            ).fetchone()
            if (not row or row['run_status'] in {'cancelling', 'cancelled'} or
                    (row["crop_sha256"] == crop_sha256 and row["extraction_status"] != 'not_started')):
                return None
            version = int(row["crop_version"] or 0) + 1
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
                effective_crop_path=row["user_crop_path"] or row["model_crop_path"],
            )
            return result

    def set_extraction_status(
        self, record_id: str, version: int, status: str, *,
        error: str | None = None, result: dict[str, Any] | None = None,
    ) -> bool:
        with self.connect() as db:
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
            updates = {
                key: value for key, value in fields.items()
                if key in allowed
                and key not in set(json.loads(current["user_edited_fields"] or "[]"))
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
            return True

    @staticmethod
    def _serialize_record(row: dict[str, Any]) -> dict[str, Any]:
        for key in ("model_bbox", "user_bbox", "marker_bbox"):
            row[key] = json.loads(row[key]) if row.get(key) else None
        row["effective_bbox"] = row["user_bbox"] or row["model_bbox"]
        row["effective_crop_path"] = row["user_crop_path"] or row["model_crop_path"]
        row["user_override"] = row["user_bbox"] is not None
        if row.get("extraction_result"):
            try:
                row["extraction_result"] = json.loads(row["extraction_result"])
            except json.JSONDecodeError:
                row["extraction_result"] = None
        row["user_edited_fields"] = json.loads(row.get("user_edited_fields") or "[]")
        return row

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

import web_backend.app as app_module
from web_backend import extraction, orchestrator
from web_backend.store import ScanStore


class DeleteRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.store = ScanStore(self.root / "db.sqlite", "test-backend")
        self.enterContext(patch.object(app_module, "STORE", self.store))
        self.enterContext(patch.object(app_module, "RUNS_DIR", self.runs))
        from tests._auth_helper import login_admin
        self.client = TestClient(app_module.app)
        login_admin(self.client)

    def _create_run(self, run_id: str = "run-1", status: str = "processing") -> Path:
        run_dir = self.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = run_dir / "source.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\ntest")
        self.store.create_run(run_id, "drawing.pdf", pdf_path, run_dir)
        self.store.update_run(run_id, status=status)
        return run_dir

    @staticmethod
    def _save_png(path: Path, color: tuple[int, int, int]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (40, 20), color).save(path, format="PNG")
        return path

    def _upsert_crop(
        self,
        run_id: str,
        run_dir: Path,
        *,
        candidate_key: str,
        page_index: int = 1,
        fai: str | None = None,
        spc: str | None = None,
        color: tuple[int, int, int] = (255, 0, 0),
    ) -> tuple[str, Path]:
        crop_path = self._save_png(run_dir / "crops" / f"{candidate_key}.png", color)
        page_path = self._save_png(run_dir / "pages" / f"page-{page_index}.png", (255, 255, 255))
        record_id = self.store.upsert_refined_record(
            run_id,
            {
                "page_index": page_index,
                "candidate_key": candidate_key,
                "fai_number": fai,
                "spc_code": spc,
                "page_width": 1000,
                "page_height": 800,
                "final_bbox_full_image": [10, 10, 50, 30],
                "refined_crop_path_absolute": str(crop_path.resolve()),
                "page_image": str(page_path.resolve()),
                "status": "finished",
            },
        )
        assert record_id
        return record_id, crop_path

    def test_delete_record_api_cleans_related_tables_and_returns_404_when_missing(self) -> None:
        run_dir = self._create_run("run-api", status="processing")
        self.store.prepare_inspection("run-api", [(1, "k1"), (1, "k2")])
        r1, _ = self._upsert_crop("run-api", run_dir, candidate_key="k1", fai="1", spc="A")
        r2, _ = self._upsert_crop("run-api", run_dir, candidate_key="k2", fai="2", spc="B")
        user_crop = self._save_png(run_dir / "user_crops" / f"{r1}-001.png", (0, 255, 0))
        self.store.save_user_crop(r1, [0, 0, 30, 20], user_crop)
        self.store.update_refinement(
            "run-api",
            {"type": "refinement_started", "page_index": 1, "candidate_key": "k1", "bbox": [0, 0, 20, 20]},
        )

        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            resp = self.client.delete(f"/api/runs/run-api/records/{r1}")
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["status"], "deleted")
            self.assertEqual(resp.json()["record_id"], r1)

            repeat = self.client.delete(f"/api/runs/run-api/records/{r1}")
            self.assertEqual(repeat.status_code, 404)
            self.assertEqual(repeat.json()["detail"], "检验记录不存在")

            snapshot = self.client.get("/api/runs/run-api")
            self.assertEqual(snapshot.status_code, 200)
            body = snapshot.json()
            self.assertEqual([item["id"] for item in body["records"]], [r2])
            self.assertEqual(body["progress"]["inspection"]["total"], 1)
            self.assertEqual(body["progress"]["inspection"]["failed"], 0)

        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM crop_revisions WHERE record_id = ?", (r1,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM active_refinements WHERE run_id = 'run-api' AND candidate_key = 'k1'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inspection_points WHERE run_id = 'run-api' AND candidate_key = 'k1'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM deleted_candidates WHERE run_id = 'run-api' AND candidate_key = 'k1'").fetchone()[0], 1)

        # Deleting the run cascades deleted_candidates too.
        self.store.update_run("run-api", status="completed")
        self.store.request_run_deletion("run-api")
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM deleted_candidates WHERE run_id = 'run-api'").fetchone()[0], 0)

    def test_delete_cancels_queued_extraction_and_blocks_inflight_writeback(self) -> None:
        run_dir = self._create_run("run-extract", status="processing")
        r1, _ = self._upsert_crop("run-extract", run_dir, candidate_key="k1", fai="1", color=(10, 10, 10))
        r2, _ = self._upsert_crop("run-extract", run_dir, candidate_key="k2", fai="2", color=(20, 20, 20))
        started = threading.Event()
        release = threading.Event()
        calls: list[Path] = []

        def fake_model(image_path: Path, *_args):
            calls.append(image_path)
            started.set()
            release.wait(5)
            return '{"fields":{"fai":{"status":"found","value":"99"},"spc":{"status":"found","value":"Z"}}}'

        try:
            with patch.object(extraction, "_call_model", side_effect=fake_model), \
                 patch.object(app_module, "STORE", self.store), \
                 patch.object(app_module, "RUNS_DIR", self.runs):
                self.assertTrue(extraction.queue_record_extraction(self.store, "run-extract", r1))
                self.assertTrue(started.wait(3))
                self.assertTrue(extraction.queue_record_extraction(self.store, "run-extract", r2))

                # Delete queued r2 before the worker picks it up, and delete in-flight r1.
                self.assertEqual(self.client.delete(f"/api/runs/run-extract/records/{r2}").status_code, 200)
                self.assertEqual(self.client.delete(f"/api/runs/run-extract/records/{r1}").status_code, 200)

                release.set()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    with extraction._FUTURES_LOCK:
                        if not extraction._FUTURES:
                            break
                    time.sleep(0.02)

                self.assertEqual(len(calls), 1)
                self.assertEqual(self.store.list_records("run-extract"), [])
        finally:
            release.set()

    def test_deleted_automatic_record_does_not_resurrect_on_resume_or_late_event(self) -> None:
        run_dir = self._create_run("run-resume", status="processing")
        self.store.prepare_inspection("run-resume", [(1, "k1"), (1, "k2")])
        r1, crop1 = self._upsert_crop("run-resume", run_dir, candidate_key="k1", fai="1")
        r2, _ = self._upsert_crop("run-resume", run_dir, candidate_key="k2", fai="2")
        self.store.delete_record("run-resume", r1)

        # Resume candidate skip set retains k1 via deleted_candidates tombstone.
        keys = self.store.page_candidate_keys("run-resume", 1)
        self.assertEqual(set(keys), {"k1", "k2"})

        # A late refined_crop_ready event for deleted k1 is skipped without cancelling the run.
        output_dir = run_dir / "pipeline" / "page_0001"
        output_dir.mkdir(parents=True, exist_ok=True)
        events_file = output_dir / "ui_events.jsonl"
        rel_crop = Path("..") / ".." / "crops" / crop1.name
        events_file.write_text(
            json.dumps(
                {
                    "type": "refined_crop_ready",
                    "output_dir": str(output_dir),
                    "refined_crop_path": str(rel_crop),
                    "page_index": 1,
                    "candidate_key": "k1",
                    "fai_number": "1",
                    "page_width": 1000,
                    "page_height": 800,
                    "final_bbox_full_image": [10, 10, 50, 30],
                    "page_image": str(run_dir / "pages" / "page-1.png"),
                    "status": "finished",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        queued_records: list[str] = []
        orchestrator.consume_new_events(
            events_file, 0, self.store, "run-resume", on_record_ready=lambda _run, rec: queued_records.append(rec)
        )
        self.assertEqual(queued_records, [])
        self.assertEqual([item["id"] for item in self.store.list_records("run-resume")], [r2])

        # Resume skips completed page even though k1 was deleted, and plan excludes k1.
        self.store.update_run("run-resume", status="interrupted", total_pages=1)
        (run_dir / "spire_markers.json").write_text('{"schema_version": 2, "pages": []}', encoding="utf-8")
        (output_dir / "pipeline_results.json").write_text(
            json.dumps(
                {
                    "status": "ok",
                    "stage3": {
                        "submitted_crop_count": 2,
                        "results": [
                            {"candidate_key": "k1", "status": "finished"},
                            {"candidate_key": "k2", "status": "finished"},
                        ],
                    },
                }
            ),
            encoding="utf-8",
        )
        self.assertTrue(self.store.resume_run("run-resume"))
        with patch.object(orchestrator, "render_pdf", side_effect=AssertionError("should reuse pages")), \
             patch.object(orchestrator, "prepare_spire_markers", side_effect=AssertionError("should reuse markers")), \
             patch.object(orchestrator, "inspection_candidates", return_value=[(1, "k1"), (1, "k2")]), \
             patch.object(orchestrator, "build_pipeline_command", side_effect=AssertionError("should skip completed page")), \
             patch.object(orchestrator, "submit_stage1"):
            orchestrator.process_pdf_run(self.store, "run-resume")

        self.assertEqual([item["id"] for item in self.store.list_records("run-resume")], [r2])
        progress = self.store.get_progress("run-resume")["inspection"]
        self.assertEqual(progress["total"], 1)
        self.assertEqual(progress["failed"], 0)

    def test_delete_updates_excel_and_zip_exports_and_renumbers(self) -> None:
        run_dir = self._create_run("run-export", status="processing")
        r1, _ = self._upsert_crop("run-export", run_dir, candidate_key="k1", fai="1", spc="A", color=(255, 0, 0))
        self._upsert_crop("run-export", run_dir, candidate_key="k2", fai="2", spc="A", color=(0, 255, 0))
        self._upsert_crop("run-export", run_dir, candidate_key="k3", fai="3", spc="B", color=(0, 0, 255))

        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            self.assertEqual(self.client.delete(f"/api/runs/run-export/records/{r1}").status_code, 200)

            xlsx_resp = self.client.get("/api/runs/run-export/export.xlsx")
            self.assertEqual(xlsx_resp.status_code, 200)
            wb = load_workbook(BytesIO(xlsx_resp.content))
            ws = wb.active
            rows = list(ws.iter_rows(min_row=2, values_only=True))
            self.assertEqual(len(rows), 2)
            self.assertEqual([(row[0], row[7], row[8]) for row in rows], [(1, "2", "A"), (2, "3", "B")])

            zip_resp = self.client.get("/api/runs/run-export/export-images.zip")
            self.assertEqual(zip_resp.status_code, 200)
            with zipfile.ZipFile(BytesIO(zip_resp.content)) as zf:
                self.assertEqual(zf.namelist(), ["A.png", "B.png"])

    def test_delete_manual_record_allows_recreation_and_keeps_monotonic_sequence(self) -> None:
        run_dir = self._create_run("run-manual", status="completed")
        crop_path = self._save_png(run_dir / "manual_crops" / "manual-pending-1.png", (0, 128, 255))
        page_path = self._save_png(run_dir / "pages" / "page-1.png", (255, 255, 255))
        payload = {
            "candidate_key": "manual-pending-1",
            "page_index": 1,
            "module_index": 1,
            "module": "MODULE 1",
            "page_width": 1000,
            "page_height": 800,
            "bbox": [10, 10, 60, 40],
            "marker_bbox": [12, 12, 24, 24],
            "fai": "10",
            "crop_path": str(crop_path),
            "source_page_path": str(page_path),
        }
        first_id = self.store.create_manual_record("run-manual", payload)
        first = self.store.get_record("run-manual", first_id)
        self.assertIsNotNone(first)
        self.assertEqual(first["sequence"], 1)

        second_id = self.store.create_manual_record("run-manual", {**payload, "candidate_key": "manual-pending-2", "fai": "20"})
        self.assertEqual(self.store.get_record("run-manual", second_id)["sequence"], 2)

        # Delete first manual record, then recreate with the same candidate_key.
        self.assertIsNotNone(self.store.delete_record("run-manual", first_id))
        recreated_id = self.store.create_manual_record("run-manual", payload)
        recreated = self.store.get_record("run-manual", recreated_id)
        self.assertIsNotNone(recreated)
        self.assertEqual(recreated["sequence"], 3)
        with self.store.connect() as db:
            tombstone = db.execute(
                "SELECT COUNT(*) FROM deleted_candidates WHERE run_id = 'run-manual' AND candidate_key = 'manual-pending-1'"
            ).fetchone()[0]
        self.assertEqual(tombstone, 0)


if __name__ == "__main__":
    unittest.main()

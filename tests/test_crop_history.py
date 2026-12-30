from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient
from PIL import Image

import web_backend.app as app_module
from web_backend import extraction
from web_backend.store import ScanStore


class CropHistoryTests(unittest.TestCase):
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

    def _create_run(self, run_id: str = "run-1", status: str = "completed") -> Path:
        run_dir = self.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = run_dir / "source.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\ntest")
        self.store.create_run(run_id, "drawing.pdf", pdf_path, run_dir)
        self.store.update_run(run_id, status=status)
        return run_dir

    @staticmethod
    def _save_patterned_page(path: Path, width: int = 300, height: int = 200) -> Path:
        """Create a page image where different crop regions yield distinct PNG bytes."""
        path.parent.mkdir(parents=True, exist_ok=True)
        image = Image.new("RGB", (width, height), (255, 255, 255))
        pixels = image.load()
        for y in range(height):
            for x in range(width):
                pixels[x, y] = ((x * 3) % 256, (y * 5) % 256, ((x + y) * 7) % 256)
        image.save(path, format="PNG")
        return path

    def _create_record(
        self,
        run_id: str,
        run_dir: Path,
        *,
        candidate_key: str = "k1",
        fai: str = "202",
        spc: str = "SPC_A",
        model_bbox: list[int] | None = None,
        marker_bbox: list[int] | None = None,
    ) -> tuple[str, Path, Path]:
        page_path = self._save_patterned_page(run_dir / "pages" / "page-1.png")
        box = model_bbox or [20, 20, 100, 90]
        crop_path = run_dir / "crops" / f"{candidate_key}_model.png"
        crop_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(page_path) as page:
            page.crop(tuple(box)).save(crop_path, format="PNG")
        record_id = self.store.upsert_refined_record(
            run_id,
            {
                "page_index": 1,
                "candidate_key": candidate_key,
                "fai_number": fai,
                "spc_code": spc,
                "page_width": 300,
                "page_height": 200,
                "final_bbox_full_image": box,
                "marker_bbox_full_image": marker_bbox,
                "refined_crop_path_absolute": str(crop_path.resolve()),
                "page_image": str(page_path.resolve()),
                "status": "finished",
            },
        )
        assert record_id
        return record_id, crop_path, page_path

    def test_rolling_three_versions_model_return_and_record_isolation(self) -> None:
        run_dir = self._create_run("run-roll", status="completed")
        box_a = [20, 20, 100, 90]
        box_b = [30, 20, 120, 100]
        box_c = [40, 25, 140, 110]
        box_d = [50, 30, 160, 120]
        r1, model_a_path, _ = self._create_record("run-roll", run_dir, candidate_key="k1", fai="202", model_bbox=box_a)
        r2, _, _ = self._create_record("run-roll", run_dir, candidate_key="k2", fai="203", model_bbox=[10, 10, 80, 70])

        with (
            patch.object(app_module, "STORE", self.store),
            patch.object(app_module, "RUNS_DIR", self.runs),
            patch.object(app_module, "_queue_extraction_safely", return_value=False),
        ):
            # Untouched record has 1 version and cannot switch.
            snap = self.client.get("/api/runs/run-roll").json()
            rec1 = next(r for r in snap["records"] if r["id"] == r1)
            self.assertEqual((rec1["crop_history_count"], rec1["crop_history_index"]), (1, 0))
            self.assertFalse(rec1["user_override"])
            err = self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 0})
            self.assertEqual(err.status_code, 409)
            self.assertEqual(err.json()["detail"], "没有可切换的历史截图版本")

            # Edit 1 -> [A, B], 2/2.
            res_b = self.client.put(f"/api/runs/run-roll/records/{r1}/crop", json={"bbox": box_b})
            self.assertEqual(res_b.status_code, 200, res_b.text)
            body_b = res_b.json()
            self.assertEqual((body_b["crop_history_count"], body_b["crop_history_index"]), (2, 1))
            self.assertEqual(body_b["effective_bbox"], box_b)
            self.assertTrue(body_b["user_override"])
            bytes_b = self.client.get(f"/api/runs/run-roll/records/{r1}/crop").content

            # Switch back to A -> 1/2, user_override=False, history buttons still retained.
            sw_a = self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 0})
            self.assertEqual(sw_a.status_code, 200, sw_a.text)
            body_a = sw_a.json()
            self.assertEqual((body_a["crop_history_count"], body_a["crop_history_index"]), (2, 0))
            self.assertEqual(body_a["effective_bbox"], box_a)
            self.assertFalse(body_a["user_override"])
            self.assertEqual(
                self.client.get(f"/api/runs/run-roll/records/{r1}/crop").content,
                model_a_path.read_bytes(),
            )

            # Idempotent switch to same index keeps crop_version unchanged.
            same = self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 0})
            self.assertEqual(same.status_code, 200)
            self.assertEqual(same.json()["crop_version"], body_a["crop_version"])

            # Switch forward back to B -> 2/2.
            sw_b = self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 1})
            self.assertEqual(sw_b.status_code, 200)
            self.assertEqual(sw_b.json()["effective_bbox"], box_b)
            self.assertTrue(sw_b.json()["user_override"])
            self.assertEqual(self.client.get(f"/api/runs/run-roll/records/{r1}/crop").content, bytes_b)

            # Edit 2 -> [A, B, C], 3/3.
            res_c = self.client.put(f"/api/runs/run-roll/records/{r1}/crop", json={"bbox": box_c})
            self.assertEqual((res_c.json()["crop_history_count"], res_c.json()["crop_history_index"]), (3, 2))

            # Edit 3 -> [B, C, D], 3/3 (A rolled out of navigable window, file preserved).
            res_d = self.client.put(f"/api/runs/run-roll/records/{r1}/crop", json={"bbox": box_d})
            self.assertEqual((res_d.json()["crop_history_count"], res_d.json()["crop_history_index"]), (3, 2))
            self.assertEqual(res_d.json()["effective_bbox"], box_d)
            self.assertTrue(model_a_path.is_file())

            # Verify slot 0 is B, slot 1 is C, slot 2 is D.
            self.assertEqual(
                self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 0}).json()["effective_bbox"],
                box_b,
            )
            self.assertEqual(
                self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 1}).json()["effective_bbox"],
                box_c,
            )
            self.assertEqual(
                self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": 2}).json()["effective_bbox"],
                box_d,
            )

            # Out-of-range index returns 422.
            for bad_idx in (-1, 3):
                bad = self.client.post(f"/api/runs/run-roll/records/{r1}/crop/history", json={"index": bad_idx})
                self.assertEqual(bad.status_code, 422)
                self.assertEqual(bad.json()["detail"], "截图版本索引无效")

            # Record r2 remains untouched.
            rec2 = next(r for r in self.client.get("/api/runs/run-roll").json()["records"] if r["id"] == r2)
            self.assertEqual((rec2["crop_history_count"], rec2["crop_history_index"]), (1, 0))

        # Historical DB rows are preserved (A + B + C + D = 4 rows, 3 active).
        with self.store.connect() as db:
            total_rows = db.execute("SELECT COUNT(*) FROM crop_revisions WHERE record_id = ?", (r1,)).fetchone()[0]
            active_rows = db.execute(
                "SELECT COUNT(*) FROM crop_revisions WHERE record_id = ? AND history_index IS NOT NULL", (r1,)
            ).fetchone()[0]
        self.assertEqual(total_rows, 4)
        self.assertEqual(active_rows, 3)

    def test_branch_truncation_from_middle_and_origin(self) -> None:
        run_dir = self._create_run("run-branch", status="completed")
        box_a = [20, 20, 100, 90]
        box_b = [30, 20, 120, 100]
        box_c = [40, 25, 140, 110]
        box_d = [45, 30, 145, 115]
        box_e = [25, 25, 110, 95]
        r1, _, _ = self._create_record("run-branch", run_dir, candidate_key="k1", model_bbox=box_a)

        with (
            patch.object(app_module, "STORE", self.store),
            patch.object(app_module, "RUNS_DIR", self.runs),
            patch.object(app_module, "_queue_extraction_safely", return_value=False),
        ):
            self.client.put(f"/api/runs/run-branch/records/{r1}/crop", json={"bbox": box_b})
            self.client.put(f"/api/runs/run-branch/records/{r1}/crop", json={"bbox": box_c})
            # Back to B (index 1), then create D -> [A, B, D]
            self.client.post(f"/api/runs/run-branch/records/{r1}/crop/history", json={"index": 1})
            res_d = self.client.put(f"/api/runs/run-branch/records/{r1}/crop", json={"bbox": box_d})
            self.assertEqual((res_d.json()["crop_history_count"], res_d.json()["crop_history_index"]), (3, 2))
            self.assertEqual(
                self.client.post(f"/api/runs/run-branch/records/{r1}/crop/history", json={"index": 0}).json()["effective_bbox"],
                box_a,
            )
            self.assertEqual(
                self.client.post(f"/api/runs/run-branch/records/{r1}/crop/history", json={"index": 1}).json()["effective_bbox"],
                box_b,
            )
            self.assertEqual(
                self.client.post(f"/api/runs/run-branch/records/{r1}/crop/history", json={"index": 2}).json()["effective_bbox"],
                box_d,
            )

            # Back to A (index 0), then create E -> [A, E] (drops B and D from active window)
            self.client.post(f"/api/runs/run-branch/records/{r1}/crop/history", json={"index": 0})
            res_e = self.client.put(f"/api/runs/run-branch/records/{r1}/crop", json={"bbox": box_e})
            self.assertEqual((res_e.json()["crop_history_count"], res_e.json()["crop_history_index"]), (2, 1))
            self.assertEqual(
                self.client.post(f"/api/runs/run-branch/records/{r1}/crop/history", json={"index": 0}).json()["effective_bbox"],
                box_a,
            )

    def test_noop_crop_deduplication_after_marker_clamping(self) -> None:
        run_dir = self._create_run("run-noop", status="completed")
        # marker [50, 50, 70, 70], pad = max(3, round(20 * 0.08)) = 3 -> [47, 47, 73, 73]
        marker = [50, 50, 70, 70]
        initial = [47, 47, 73, 73]
        r1, _, _ = self._create_record(
            "run-noop", run_dir, candidate_key="k1", model_bbox=initial, marker_bbox=marker
        )

        with (
            patch.object(app_module, "STORE", self.store),
            patch.object(app_module, "RUNS_DIR", self.runs),
            patch.object(app_module, "_queue_extraction_safely", return_value=False) as mock_queue,
        ):
            # Exact same bbox -> no revision created.
            r_same = self.client.put(f"/api/runs/run-noop/records/{r1}/crop", json={"bbox": initial})
            self.assertEqual(r_same.status_code, 200)
            self.assertEqual(r_same.json()["crop_history_count"], 1)
            mock_queue.assert_not_called()

            # Trying to shrink inside marker gets clamped back to initial -> still no revision.
            r_shrink = self.client.put(f"/api/runs/run-noop/records/{r1}/crop", json={"bbox": [52, 52, 68, 68]})
            self.assertEqual(r_shrink.status_code, 200)
            self.assertEqual(r_shrink.json()["effective_bbox"], initial)
            self.assertEqual(r_shrink.json()["crop_history_count"], 1)
            mock_queue.assert_not_called()

    def test_switch_cancels_queued_and_blocks_inflight_without_deadlock_or_llm_recall(self) -> None:
        run_dir = self._create_run("run-extract", status="extracting")
        r_blocker, _, _ = self._create_record(
            "run-extract", run_dir, candidate_key="blocker", fai="1", model_bbox=[10, 10, 60, 50]
        )
        r_target, _, _ = self._create_record(
            "run-extract", run_dir, candidate_key="target", fai="2", model_bbox=[20, 20, 100, 90]
        )
        # Mark r_target's initial model crop A as already extracted, plus user-edited field.
        self.store.prepare_extraction(r_target, "sha-a-init", "test-model")
        rec_before = self.store.get_record("run-extract", r_target)
        assert rec_before
        self.store.apply_extraction(
            r_target,
            int(rec_before["crop_version"]),
            "sha-a-init",
            {"nominal": "12.5"},
            {"fields": {}},
            "completed",
        )
        self.store.update_record_fields("run-extract", r_target, {"description": "手工备注"})

        blocker_started = threading.Event()
        blocker_release = threading.Event()
        target_started = threading.Event()
        target_release = threading.Event()
        called_paths: list[str] = []

        def fake_call_model(image_path: Path, *args):
            called_paths.append(image_path.name)
            if "blocker" in image_path.name:
                blocker_started.set()
                blocker_release.wait(5)
                return '{"fields":{"nominal":{"value":"1.0","status":"found","evidence":"x","confidence":1.0}}}'
            target_started.set()
            target_release.wait(5)
            return (
                '{"fields":{'
                '"description":{"value":"模型覆盖","status":"found","evidence":"x","confidence":1.0},'
                '"usl":{"value":"+0.99","status":"found","evidence":"x","confidence":1.0}'
                "}}"
            )

        try:
            with (
                patch.object(app_module, "STORE", self.store),
                patch.object(app_module, "RUNS_DIR", self.runs),
                patch.object(extraction, "_call_model", side_effect=fake_call_model),
            ):
                # 1. Case A: switch while new crop B is QUEUED behind blocker -> queued future cancelled, LLM never called for B.
                self.assertTrue(extraction.queue_record_extraction(self.store, "run-extract", r_blocker))
                self.assertTrue(blocker_started.wait(3))

                res_b = self.client.put(
                    f"/api/runs/run-extract/records/{r_target}/crop",
                    json={"bbox": [30, 20, 120, 100]},
                )
                self.assertEqual(res_b.status_code, 200)
                self.assertEqual(res_b.json()["extraction_status"], "queued")

                sw_back = self.client.post(
                    f"/api/runs/run-extract/records/{r_target}/crop/history",
                    json={"index": 0},
                )
                self.assertEqual(sw_back.status_code, 200)
                self.assertEqual(sw_back.json()["extraction_status"], "completed")
                self.assertEqual(self.store.unstarted_extractions("run-extract"), [])

                blocker_release.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with extraction._FUTURES_LOCK:
                        if not extraction._FUTURES:
                            break
                    time.sleep(0.01)

                # Only blocker ever called the model; B was cancelled cleanly before hitting model.
                self.assertEqual(len(called_paths), 1)
                self.assertEqual(self.store.extraction_counts("run-extract"), (0, 0))

                # 2. Case B: switch while new crop C is IN-FLIGHT ('processing') -> status exits immediately, late writeback ignored.
                res_c = self.client.put(
                    f"/api/runs/run-extract/records/{r_target}/crop",
                    json={"bbox": [40, 25, 140, 110]},
                )
                self.assertEqual(res_c.status_code, 200)
                self.assertTrue(target_started.wait(3))

                sw_back_2 = self.client.post(
                    f"/api/runs/run-extract/records/{r_target}/crop/history",
                    json={"index": 0},
                )
                self.assertEqual(sw_back_2.status_code, 200)
                # Scheduler will NOT deadlock: pending count is immediately 0 and not_started is empty.
                self.assertEqual(sw_back_2.json()["extraction_status"], "completed")
                self.assertEqual(self.store.extraction_counts("run-extract"), (0, 0))
                self.assertEqual(self.store.unstarted_extractions("run-extract"), [])

                # Release stale in-flight extraction; it must NOT overwrite fields or status.
                target_release.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with extraction._FUTURES_LOCK:
                        if not extraction._FUTURES:
                            break
                    time.sleep(0.01)

                final_rec = self.store.get_record("run-extract", r_target)
                assert final_rec
                self.assertEqual(final_rec["description"], "手工备注")
                self.assertIsNone(final_rec["usl"])
                self.assertEqual(final_rec["nominal"], "12.5")

                # Switching back to C does NOT re-call the model.
                calls_before = len(called_paths)
                sw_c = self.client.post(
                    f"/api/runs/run-extract/records/{r_target}/crop/history",
                    json={"index": 1},
                )
                self.assertEqual(sw_c.status_code, 200)
                self.assertEqual(len(called_paths), calls_before)
                self.assertEqual(sw_c.json()["description"], "手工备注")
        finally:
            blocker_release.set()
            target_release.set()

    def test_exports_follow_switched_crop_version(self) -> None:
        run_dir = self._create_run("run-export", status="completed")
        box_a = [20, 20, 100, 90]
        box_b = [40, 30, 150, 120]
        r1, model_a_path, _ = self._create_record(
            "run-export", run_dir, candidate_key="k1", fai="202", spc="S202", model_bbox=box_a
        )

        with (
            patch.object(app_module, "STORE", self.store),
            patch.object(app_module, "RUNS_DIR", self.runs),
            patch.object(app_module, "_queue_extraction_safely", return_value=False),
        ):
            self.client.put(f"/api/runs/run-export/records/{r1}/crop", json={"bbox": box_b})
            bytes_b = self.client.get(f"/api/runs/run-export/records/{r1}/crop").content
            bytes_a = model_a_path.read_bytes()
            self.assertNotEqual(bytes_a, bytes_b)

            # Switch to A -> ZIP and XLSX must both contain A's bytes.
            self.client.post(f"/api/runs/run-export/records/{r1}/crop/history", json={"index": 0})
            zip_a = self.client.get("/api/runs/run-export/export-images.zip")
            self.assertEqual(zip_a.status_code, 200)
            with zipfile.ZipFile(BytesIO(zip_a.content)) as archive:
                self.assertEqual(archive.read("S202.png"), bytes_a)

            xlsx_a = self.client.get("/api/runs/run-export/export.xlsx")
            self.assertEqual(xlsx_a.status_code, 200)
            with zipfile.ZipFile(BytesIO(xlsx_a.content)) as archive:
                self.assertEqual(archive.read("xl/media/S202.png"), bytes_a)

            # Switch to B -> ZIP and XLSX must both contain B's bytes.
            self.client.post(f"/api/runs/run-export/records/{r1}/crop/history", json={"index": 1})
            zip_b = self.client.get("/api/runs/run-export/export-images.zip")
            with zipfile.ZipFile(BytesIO(zip_b.content)) as archive:
                self.assertEqual(archive.read("S202.png"), bytes_b)
            xlsx_b = self.client.get("/api/runs/run-export/export.xlsx")
            with zipfile.ZipFile(BytesIO(xlsx_b.content)) as archive:
                self.assertEqual(archive.read("xl/media/S202.png"), bytes_b)

    def test_legacy_backfill_rebase_and_missing_file_guard(self) -> None:
        db_path = self.root / "legacy.sqlite"
        old_data_dir = self.root / "old_data"
        old_run_dir = old_data_dir / "runs" / "run-legacy"
        old_run_dir.mkdir(parents=True)
        (old_run_dir / "source.pdf").write_bytes(b"%PDF-1.4\nlegacy")
        page_path = self._save_patterned_page(old_run_dir / "pages" / "page-1.png")

        # Create 5 distinct PNGs (model + 4 legacy user revisions).
        crop_paths: list[Path] = []
        boxes = [
            [10, 10, 60, 60],
            [15, 10, 70, 65],
            [20, 15, 80, 75],
            [25, 20, 90, 85],
            [30, 25, 100, 95],
        ]
        for idx, box in enumerate(boxes):
            p = old_run_dir / ("crops" if idx == 0 else "user_crops") / f"crop_{idx}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(page_path) as page:
                page.crop(tuple(box)).save(p, format="PNG")
            crop_paths.append(p)

        # Build a pre-migration legacy schema (no history_index / active_crop_index columns).
        with sqlite3.connect(db_path) as db:
            db.executescript(
                """
                CREATE TABLE runs (
                    id TEXT PRIMARY KEY, pdf_name TEXT NOT NULL, pdf_path TEXT NOT NULL,
                    run_dir TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE records (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, candidate_key TEXT NOT NULL, sequence INTEGER NOT NULL,
                    page_index INTEGER NOT NULL, fai TEXT, page_width INTEGER NOT NULL, page_height INTEGER NOT NULL,
                    model_bbox TEXT NOT NULL, user_bbox TEXT, model_crop_path TEXT NOT NULL, user_crop_path TEXT,
                    marker_bbox TEXT, source_page_path TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE crop_revisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, record_id TEXT NOT NULL,
                    bbox TEXT NOT NULL, crop_path TEXT NOT NULL, created_at TEXT NOT NULL
                );
                """
            )
            db.execute(
                "INSERT INTO runs VALUES ('run-legacy', 'a.pdf', ?, ?, 'completed', '2026-01-01', '2026-01-01')",
                (str(old_run_dir / "source.pdf"), str(old_run_dir)),
            )
            db.execute(
                """INSERT INTO records VALUES (
                    'rec-1', 'run-legacy', 'k1', 1, 1, '10', 300, 200,
                    '[10,10,60,60]', '[30,25,100,95]', ?, ?, NULL, ?, '2026-01-01', '2026-01-05'
                )""",
                (str(crop_paths[0]), str(crop_paths[4]), str(page_path)),
            )
            for idx in range(1, 5):
                db.execute(
                    "INSERT INTO crop_revisions(record_id, bbox, crop_path, created_at) VALUES ('rec-1', ?, ?, ?)",
                    (str(boxes[idx]).replace(" ", ""), str(crop_paths[idx]), f"2026-01-0{idx + 1}"),
                )

        # Re-open with ScanStore -> automatic migration + backfill of last 3 versions (boxes[2], [3], [4]).
        migrated_store = ScanStore(db_path, "migrated")
        rec = migrated_store.get_record("run-legacy", "rec-1")
        assert rec
        self.assertEqual((rec["crop_history_count"], rec["crop_history_index"]), (3, 2))
        self.assertEqual(rec["effective_bbox"], boxes[4])

        # Move data_dir to a new mount location and run rebase_run_paths().
        new_data_dir = self.root / "new_data"
        shutil.move(str(old_data_dir), str(new_data_dir))
        migrated_store.rebase_run_paths(new_data_dir)
        new_run_dir = new_data_dir / "runs" / "run-legacy"

        # Switching to index 0 (boxes[2]) succeeds using rebased paths.
        switched, _ = migrated_store.select_crop_revision("run-legacy", "rec-1", 0, new_run_dir)
        self.assertEqual(switched["effective_bbox"], boxes[2])
        self.assertEqual(switched["crop_history_index"], 0)

        # Missing file on disk returns 404 without corrupting active slot.
        missing_file = new_run_dir / "user_crops" / "crop_3.png"
        missing_file.unlink()
        with patch.object(app_module, "STORE", migrated_store), patch.object(app_module, "RUNS_DIR", new_data_dir / "runs"):
            from tests._auth_helper import login_admin
            migrated_client = TestClient(app_module.app)
            login_admin(migrated_client)
            resp = migrated_client.post("/api/runs/run-legacy/records/rec-1/crop/history", json={"index": 1})
            self.assertEqual(resp.status_code, 404)
            self.assertEqual(resp.json()["detail"], "历史截图文件不存在")
        still = migrated_store.get_record("run-legacy", "rec-1")
        assert still
        self.assertEqual(still["crop_history_index"], 0)


if __name__ == "__main__":
    unittest.main()

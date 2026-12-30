from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

import web_backend.app as app_module
from web_backend.store import ScanStore


DRAWING_NS = {
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
}
RELS_NS = {
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


class ExportImagesAndSpcNamingTests(unittest.TestCase):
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

    def _create_run(self, run_id: str, pdf_name: str = "613-32672.pdf") -> Path:
        run_dir = self.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = run_dir / "source.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\ntest")
        self.store.create_run(run_id, pdf_name, pdf_path, run_dir)
        return run_dir

    @staticmethod
    def _save_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (120, 40)) -> bytes:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color).save(path, format="PNG")
        return path.read_bytes()

    def _insert_record(
        self,
        run_id: str,
        *,
        record_id: str,
        sequence: int,
        page_index: int = 1,
        fai: str | None = None,
        spc: str | None = None,
        model_crop_path: Path,
        user_crop_path: Path | None = None,
    ) -> None:
        with self.store.connect() as db:
            db.execute(
                """INSERT INTO records (
                    id, run_id, candidate_key, sequence, page_index, fai, spc,
                    page_width, page_height, model_bbox, model_crop_path,
                    user_crop_path, source_page_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1000, 800, '[0,0,100,40]', ?, ?, ?, '2026-12-28', '2026-12-28')""",
                (
                    record_id,
                    run_id,
                    record_id,
                    sequence,
                    page_index,
                    fai,
                    spc,
                    str(model_crop_path),
                    str(user_crop_path) if user_crop_path else None,
                    str(model_crop_path),
                ),
            )

    def test_export_excel_and_zip_share_spc_names_fallbacks_and_dedup(self) -> None:
        run_dir = self._create_run("run-naming", "613-32672.pdf")
        crops_dir = run_dir / "pipeline" / "page_0001" / "crop2_refined"
        cases = [
            # Sorted order by Store.list_records(): numeric FAI 1, 2, 3, 4, 10, 11, then None
            ("r1", 1, "1", "AB", (255, 0, 0), "AB.png"),
            ("r2", 2, "2", "AB", (0, 255, 0), "AB_2.png"),
            ("r3", 3, "3", "ab", (0, 0, 255), "ab_3.png"),
            ("r4", 4, "4", " A / B:1 ", (255, 255, 0), "A_B_1.png"),
            ("r5", 5, "10", None, (255, 0, 255), "FAI_10.png"),
            ("r6", 6, "11", "   ", (0, 255, 255), "FAI_11.png"),
            ("r7", 7, None, None, (128, 128, 128), "ROW_007.png"),
        ]
        expected_bytes: dict[str, bytes] = {}
        for rec_id, seq, fai, spc, color, expected_name in cases:
            crop_path = crops_dir / f"{rec_id}.png"
            expected_bytes[expected_name] = self._save_png(crop_path, color)
            self._insert_record(
                "run-naming",
                record_id=rec_id,
                sequence=seq,
                fai=fai,
                spc=spc,
                model_crop_path=crop_path,
            )

        expected_order = [item[5] for item in cases]

        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            zip_response = self.client.get("/api/runs/run-naming/export-images.zip")
            self.assertEqual(zip_response.status_code, 200, zip_response.text)
            self.assertEqual(zip_response.headers["content-type"], "application/zip")
            self.assertIn("613-32672_images.zip", zip_response.headers["content-disposition"])
            self.assertEqual(int(zip_response.headers["content-length"]), len(zip_response.content))

            with zipfile.ZipFile(BytesIO(zip_response.content)) as zf:
                self.assertEqual(zf.namelist(), expected_order)
                for name in expected_order:
                    self.assertEqual(zf.read(name), expected_bytes[name])

            xlsx_response = self.client.get("/api/runs/run-naming/export.xlsx")
            self.assertEqual(xlsx_response.status_code, 200, xlsx_response.text)
            self.assertIn("613-32672_inspection.xlsx", xlsx_response.headers["content-disposition"])

            wb = load_workbook(BytesIO(xlsx_response.content))
            ws = wb.active
            for row_idx in range(2, len(cases) + 2):
                # Q column stays image-only without injecting filename text into the cell.
                self.assertIsNone(ws[f"Q{row_idx}"].value)

            with zipfile.ZipFile(BytesIO(xlsx_response.content)) as xf:
                media_files = [name for name in xf.namelist() if name.startswith("xl/media/")]
                self.assertEqual(media_files, [f"xl/media/{name}" for name in expected_order])
                for name in expected_order:
                    self.assertEqual(xf.read(f"xl/media/{name}"), expected_bytes[name])

                drawing_root = ET.fromstring(xf.read("xl/drawings/drawing1.xml"))
                cnvprs = drawing_root.findall(".//xdr:cNvPr", DRAWING_NS)
                self.assertEqual([node.attrib["id"] for node in cnvprs], [str(i) for i in range(1, len(cases) + 1)])
                self.assertEqual([node.attrib["name"] for node in cnvprs], expected_order)
                self.assertEqual([node.attrib["descr"] for node in cnvprs], expected_order)

                rels_root = ET.fromstring(xf.read("xl/drawings/_rels/drawing1.xml.rels"))
                targets = [rel.attrib["Target"] for rel in rels_root.findall("rel:Relationship", RELS_NS)]
                self.assertEqual(targets, [f"/xl/media/{name}" for name in expected_order])

    def test_user_override_crop_is_exported_in_zip_and_excel(self) -> None:
        run_dir = self._create_run("run-override")
        model_crop = run_dir / "pipeline" / "page_0001" / "crop2_refined" / "old.png"
        user_crop = run_dir / "user_crops" / "r1-001.png"
        self._save_png(model_crop, (200, 10, 10))
        user_bytes = self._save_png(user_crop, (10, 10, 220))
        self._insert_record(
            "run-override",
            record_id="r1",
            sequence=1,
            fai="5",
            spc="CD",
            model_crop_path=model_crop,
            user_crop_path=user_crop,
        )

        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            zip_response = self.client.get("/api/runs/run-override/export-images.zip")
            self.assertEqual(zip_response.status_code, 200)
            with zipfile.ZipFile(BytesIO(zip_response.content)) as zf:
                self.assertEqual(zf.namelist(), ["CD.png"])
                self.assertEqual(zf.read("CD.png"), user_bytes)

            xlsx_response = self.client.get("/api/runs/run-override/export.xlsx")
            self.assertEqual(xlsx_response.status_code, 200)
            with zipfile.ZipFile(BytesIO(xlsx_response.content)) as xf:
                self.assertEqual(xf.read("xl/media/CD.png"), user_bytes)

    def test_non_ascii_spc_keeps_utf8_display_and_ascii_safe_excel_media(self) -> None:
        run_dir = self._create_run("run-unicode")
        crop = run_dir / "pipeline" / "page_0001" / "crop2_refined" / "u1.png"
        crop_bytes = self._save_png(crop, (30, 150, 90))
        self._insert_record(
            "run-unicode",
            record_id="u1",
            sequence=1,
            fai="12",
            spc="关键尺寸",
            model_crop_path=crop,
        )

        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            zip_response = self.client.get("/api/runs/run-unicode/export-images.zip")
            self.assertEqual(zip_response.status_code, 200)
            with zipfile.ZipFile(BytesIO(zip_response.content)) as zf:
                self.assertEqual(zf.namelist(), ["关键尺寸.png"])
                self.assertEqual(zf.read("关键尺寸.png"), crop_bytes)

            xlsx_response = self.client.get("/api/runs/run-unicode/export.xlsx")
            self.assertEqual(xlsx_response.status_code, 200)
            with zipfile.ZipFile(BytesIO(xlsx_response.content)) as xf:
                self.assertIn("xl/media/FAI_12.png", xf.namelist())
                self.assertEqual(xf.read("xl/media/FAI_12.png"), crop_bytes)
                drawing_root = ET.fromstring(xf.read("xl/drawings/drawing1.xml"))
                cnvpr = drawing_root.find(".//xdr:cNvPr", DRAWING_NS)
                self.assertIsNotNone(cnvpr)
                self.assertEqual(cnvpr.attrib["name"], "关键尺寸.png")

    def test_missing_crop_and_out_of_run_dir_paths_are_skipped(self) -> None:
        run_dir = self._create_run("run-safety")
        valid_crop = run_dir / "pipeline" / "page_0001" / "crop2_refined" / "ok.png"
        valid_bytes = self._save_png(valid_crop, (40, 80, 120))
        missing_crop = run_dir / "pipeline" / "page_0001" / "crop2_refined" / "missing.png"
        outside_crop = self.root / "outside_secret.png"
        self._save_png(outside_crop, (0, 0, 0))

        self._insert_record("run-safety", record_id="ok", sequence=1, fai="1", spc="A", model_crop_path=valid_crop)
        self._insert_record("run-safety", record_id="miss", sequence=2, fai="2", spc="B", model_crop_path=missing_crop)
        self._insert_record("run-safety", record_id="evil", sequence=3, fai="3", spc="EVIL", model_crop_path=outside_crop)

        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            zip_response = self.client.get("/api/runs/run-safety/export-images.zip")
            self.assertEqual(zip_response.status_code, 200)
            with zipfile.ZipFile(BytesIO(zip_response.content)) as zf:
                self.assertEqual(zf.namelist(), ["A.png"])
                self.assertEqual(zf.read("A.png"), valid_bytes)

            xlsx_response = self.client.get("/api/runs/run-safety/export.xlsx")
            self.assertEqual(xlsx_response.status_code, 200)
            wb = load_workbook(BytesIO(xlsx_response.content))
            self.assertEqual(wb.active.max_row, 4)
            with zipfile.ZipFile(BytesIO(xlsx_response.content)) as xf:
                media_files = [name for name in xf.namelist() if name.startswith("xl/media/")]
                self.assertEqual(media_files, ["xl/media/A.png"])

    def test_missing_run_and_empty_images_return_404(self) -> None:
        self._create_run("run-empty")
        with patch.object(app_module, "STORE", self.store), patch.object(app_module, "RUNS_DIR", self.runs):
            missing = self.client.get("/api/runs/does-not-exist/export-images.zip")
            self.assertEqual(missing.status_code, 404)

            empty = self.client.get("/api/runs/run-empty/export-images.zip")
            self.assertEqual(empty.status_code, 404)
            self.assertEqual(empty.json()["detail"], "当前任务没有可导出的截图文件")


if __name__ == "__main__":
    unittest.main()

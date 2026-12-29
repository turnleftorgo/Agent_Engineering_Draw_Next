import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from web_backend import orchestrator


class InspectionPlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.markers = self.root / "spire_markers.json"
        self.page = self.root / "page-1.png"
        Image.new("RGB", (300, 200)).save(self.page)

    def plan(self, *entries):
        self.markers.write_text(json.dumps({"pages": entries}))
        return orchestrator.inspection_candidates([self.page] * len(entries), self.markers)

    def test_full_plan_matches_automatic_keys_before_resume_filtering(self):
        first = {"page_index": 1, "status": "ok", "size_points": [150, 100], "markers": [
            {"kind": "FAI", "id": "p001_001", "value": "01", "bbox": [5, 5, 15, 15]},
            {"kind": "FAI", "id": "duplicate", "value": "01", "bbox": [6, 5, 16, 15]},
            {"kind": "FAI", "id": "other:position", "value": "01", "bbox": [45, 5, 55, 15]},
            {"kind": "FAI", "id": "missing", "value": None, "bbox": [65, 5, 75, 15]},
            {"kind": "FAI", "id": "conflict1", "value": "2", "bbox": [85, 5, 95, 15]},
            {"kind": "FAI", "id": "conflict2", "value": "3", "bbox": [85, 5, 95, 15]},
            {"kind": "SPC", "id": "spc", "value": "A", "bbox": [5, 15, 15, 25]},
        ]}
        second = {**first, "page_index": 2, "markers": [
            {"kind": "FAI", "id": "p002_001", "value": "01", "bbox": [5, 5, 15, 15]},
        ]}
        with patch("PIL.Image.Image.load", side_effect=AssertionError("decoded page pixels")):
            self.assertEqual(self.plan(first, second), [
                (1, "page_0001_FAI_01_p001_001"), (1, "page_0001_FAI_01_other_position"),
                (2, "page_0002_FAI_01_p002_001"),
            ])

    def test_unreadable_pages_do_not_hide_other_valid_points(self):
        no_text = {"page_index": 1, "status": "no_text"}
        error = {"page_index": 2, "status": "error"}
        self.assertIsNone(self.plan(no_text, error))
        self.assertEqual(self.plan(no_text, error, {
            "page_index": 3, "status": "ok", "size_points": [300, 200], "markers": [
                {"kind": "FAI", "id": "p003_001", "value": "7", "bbox": [2, 2, 8, 8]},
            ],
        }), [(3, "page_0003_FAI_7_p003_001")])

    def test_zero_points_is_distinct_from_unknown_total(self):
        self.assertIsNone(orchestrator.inspection_candidates([self.page], None))
        self.assertIsNone(orchestrator.inspection_candidates([self.page], self.markers))
        self.markers.write_text("{")
        self.assertIsNone(orchestrator.inspection_candidates([self.page], self.markers))
        self.assertEqual(self.plan({"page_index": 1, "status": "ok",
                                    "size_points": [300, 200], "markers": []}), [])
        self.assertIsNone(orchestrator.inspection_candidates([self.page, self.page], self.markers))

    def test_cancellation_interrupts_planning_between_pages(self):
        self.plan({"page_index": 1, "status": "ok", "size_points": [300, 200], "markers": []})
        check = Mock(side_effect=[None, orchestrator.RunCancelled()])
        with self.assertRaises(orchestrator.RunCancelled):
            orchestrator.inspection_candidates([self.page, self.page], self.markers, check_active=check)


if __name__ == "__main__":
    unittest.main()

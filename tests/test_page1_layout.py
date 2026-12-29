import tempfile
import unittest
from pathlib import Path

import fitz
from PIL import Image

from web_backend.page1_layout import crop_page1_metadata


class Page1LayoutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.doc = fitz.open()
        self.addCleanup(self.doc.close)
        self.page = self.doc.new_page(width=680, height=540)

    def crop(self):
        pdf = self.root / "source.pdf"
        png = self.root / "page.png"
        self.doc.save(pdf)
        self.page.get_pixmap(matrix=fitz.Matrix(2, 2)).save(png)
        return crop_page1_metadata(pdf, png, self.root)

    def text(self, x, y, value, color=(0, 0, 0)):
        self.page.insert_text((x, y), value, fontsize=9, color=color)

    def revision_header(self):
        self.text(60, 74, "REV")
        self.text(60.1, 74, "REV")  # overprinted CAD label
        self.text(104, 74, "ECO#")
        self.text(164, 74, "DESCRIPTION OF REVISION")

    def title(self):
        self.text(70, 316, "DRAFTER", (1, 0, 0))
        self.text(70, 334, "DATE 01/10/19", (1, 0, 0))
        self.text(202, 312, "TITLE")
        self.text(225, 360, "A MULTILINE", (0, 0, 1))
        self.text(225, 382, "PROJECT", (0, 0, 1))
        self.text(202, 420, "DRAWING NUMBER")
        self.text(420, 420, "REV.")
        self.text(424, 445, "02", (0, 1, 0))

    def test_mixed_vector_and_text_rows_and_separate_title(self):
        self.revision_header()
        # The full-width rule is made of separate cell edges. Later rules are missing.
        for y in (90, 135):
            for left, right in [(48, 92), (92, 150), (150, 430)]:
                self.page.draw_line((left, y), (right, y))
        self.text(60, 109, "01")
        self.text(161, 109, "INITIAL RELEASE")
        self.text(302, 130, "FIRST 01/14/25", (1, 0, 0))
        self.text(60, 155, "02")
        self.text(161, 155, "CHANGE")
        self.text(302, 180, "A_B 05/19/25", (0, 0, 1))
        self.title()
        revision, title = self.crop()
        with Image.open(revision) as crop:
            colors = set(crop.getdata())
            self.assertIn((255, 0, 0), colors)
            self.assertIn((0, 0, 255), colors)
            self.assertLess(crop.height, 430)
        with Image.open(title) as crop:
            colors = set(crop.getdata())
            self.assertIn((0, 0, 255), colors)
            self.assertIn((0, 255, 0), colors)
            self.assertNotIn((255, 0, 0), colors)

    def test_vector_borders_enclose_signatures_even_without_text_dates(self):
        self.revision_header()
        self.page.draw_rect((49, 90, 426, 156))
        self.text(60, 106, "A")
        self.page.draw_rect((365, 130, 407, 150), fill=(0, 0, 1))
        revision, title = self.crop()
        self.assertIsNone(title)
        with Image.open(revision) as crop:
            self.assertIn((0, 0, 255), set(crop.getdata()))
            self.assertLess(crop.width, 880)

    def test_rotated_cropbox_without_vector_borders(self):
        self.page.set_cropbox(fitz.Rect(60, 30, 620, 510))
        self.page.set_rotation(90)
        # Insert upright text near the left edge of the displayed page.
        for x, y, text in [(3, 26, "REV"), (45, 26, "ECO#"), (108, 26, "DESCRIPTION OF REVISION"),
                           (4, 54, "A"), (165, 76, "SIGNER"), (250, 76, "05/19/25")]:
            point = fitz.Point(x, y) * self.page.derotation_matrix
            self.page.insert_text(point, text, fontsize=9, rotate=90, color=(0, 0, 1) if y == 76 else (0, 0, 0))
        revision, title = self.crop()
        self.assertIsNone(title)
        with Image.open(revision) as crop:
            self.assertIn((0, 0, 255), set(crop.getdata()))
            self.assertLess(crop.height, 250)

    def test_single_labels_and_stale_crops_do_not_count(self):
        self.text(20, 41, "REV")
        self.text(104, 150, "ECO#")
        self.text(164, 150, "DESCRIPTION OF REVISION")
        self.text(202, 420, "DRAWING NUMBER")
        self.text(420, 420, "REV.")
        self.text(424, 445, "02")
        (self.root / "metadata_revision.png").touch()
        self.assertEqual(self.crop(), (None, None))

    def test_title_survives_unconfirmed_revision_header(self):
        self.revision_header()
        self.title()
        revision, title = self.crop()
        self.assertIsNone(revision)
        self.assertTrue(title.is_file())

    def test_no_text_never_uses_other_pages(self):
        self.doc.new_page()
        self.page = self.doc[1]
        self.revision_header()
        self.title()
        self.page = self.doc[0]
        self.assertEqual(self.crop(), (None, None))


if __name__ == "__main__":
    unittest.main()

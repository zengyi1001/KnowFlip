import unittest
from dataclasses import replace

import pymupdf as pdf

from tools.crop_trial import boundaries, plan, render


def sample(rule=False):
    with pdf.open() as doc:
        page = doc.new_page(width=365, height=35)
        for y in (12, 27):
            page.insert_text(
                (3, y),
                "The team studied the effects of a changing climate on these ecosystems.",
                fontsize=10,
            )
        if rule:
            page.draw_line((25, 0), (25, 35))
        lines = [
            line for b in page.get_text("rawdict")["blocks"] for line in b["lines"]
        ]
        return page.get_pixmap(matrix=pdf.Matrix(3, 3)), page.rect, lines


class CropTrialTests(unittest.TestCase):
    def test_round_trip_and_growth(self):
        view = plan(*sample(), 300)
        self.assertEqual(len(view.pieces), 4)
        self.assertGreater(view.scale, view.old_scale * 1.25)
        with pdf.open(stream=render(view, 3, 11), filetype="pdf") as doc:
            self.assertEqual(len(doc[0].get_image_info()), 5)
        with self.assertRaisesRegex(ValueError, "reconstructed"):
            render(replace(view, pieces=view.pieces[:-1]), 3, 11)

    def test_refuse_crossing_ink_or_rotated_text(self):
        self.assertIsNone(plan(*sample(True), 300))
        pix, box, lines = sample()
        lines[0]["dir"] = (0, -1)
        self.assertIsNone(plan(pix, box, lines, 300))

    def test_split_spans_and_script_barrier(self):
        _, box, lines = sample()
        span = lines[0]["spans"][0]
        letters = span["chars"][:8]
        self.assertEqual("".join(c["c"] for c in letters), "The team")
        spans = [{"size": 10, "chars": [c]} for c in letters]
        line = {"spans": spans}
        self.assertTrue(boundaries([line], box, 10))
        spans[3]["size"] = 6
        self.assertFalse(boundaries([line], box, 10))

    def test_no_break_based_on_geometry_alone(self):
        pix, box, lines = sample()
        for line in lines:
            for span in line["spans"]:
                for c in span["chars"]:
                    if c["c"] == " ":
                        c["c"] = "="
        self.assertIsNone(plan(pix, box, lines, 300))

import unittest
from unittest.mock import patch

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout
from paperflow.parser import page_items, visible_drawings
from paperflow.quality import VerificationError
from paperflow.study import StudyOptions


def placed_figure():
    with pdf.open() as doc, pdf.open() as source:
        chart = source.new_page(width=400, height=400)
        chart.draw_rect((20, 70, 380, 340), fill=(0.9, 0.9, 1))
        chart.draw_line((30, 240), (350, 240))
        chart.insert_text((30, 40), "Hidden words")
        chart.insert_text((75, 130), "Visible label")
        page = doc.new_page(width=500, height=600)
        page.insert_text(
            (50, 40), "This paper discusses the visible labels in a chart."
        )
        page.show_pdf_page(
            (pdf.Rect(50, 110, 450, 310)), source, 0, clip=pdf.Rect(0, 80, 400, 280)
        )
        page.insert_text((50, 334), "Figure 2: An explanation of the chart.")
        page.draw_line((100, 400), (380, 400))
        return doc.tobytes()


def sample():
    with pdf.open() as doc:
        for i in range(1, 4):
            page = doc.new_page(width=500, height=600)
            page.insert_text(
                (50, 60), f"The first observation is from sample group {i}."
            )
            page.insert_text(
                (50, 200), "A treatment increased the measured response by 15%."
            )
        return doc.tobytes()


def incomplete(page):
    items = page_items(page)
    return items[:1] if page.number == 1 else items


class Clipping(unittest.TestCase):
    def test_clip_figure_without_losing_rules_or_duplicating_caption(self):
        data = placed_figure()
        with pdf.open(stream=data) as doc:
            boxes = [path["rect"] for path in visible_drawings(doc[0])]
            self.assertIn(pdf.Rect(80, 270, 400, 270), boxes)
            self.assertIn(pdf.Rect(100, 400, 380, 400), boxes)
        edition, outputs, report = checked_generate(data)
        (figure,) = [b for b in edition.blocks if b.kind == "figure"]
        self.assertLessEqual(figure.anchor.bbox[3], 310)
        self.assertIn("Visible label", figure.text)
        self.assertNotIn("Hidden", figure.text)
        inv = report["inventory"]
        self.assertEqual(inv["uncovered_word_centers"], 0)
        self.assertEqual(inv["clip_filtered_words"], 2)
        self.assertEqual(inv["clip_filtered_pages"], [1])
        self.assertEqual(inv["caption_overlap_pages"], [])
        with pdf.open(stream=outputs["reading"].data) as doc:
            self.assertEqual(doc[0].get_text().count("Figure 2"), 1)

    def test_caption_intrusion_is_reported(self):
        def expand(page):
            return [
                (r + (0, 0, 0, 40) if kind == "figure" else r, kind, t)
                for r, kind, t in page_items(page)
            ]

        with patch("paperflow.parser.page_items", expand):
            _, _, report = checked_generate(placed_figure())
        self.assertEqual(report["inventory"]["caption_overlap_pages"], [1])
        self.assertIn("caption_overlap", {i["code"] for i in report["issues"]})

    def test_only_rotated_margin_identifiers_reflow(self):
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=600)
            page.insert_text((24, 350), "DOI: 10.1234/abcd", rotate=90)
            page.insert_text((478, 350), "Response rate over time", rotate=90)
            page.insert_text((50, 60), "Observations are grouped by subject.")
            data = doc.tobytes()
        edition, outputs, _ = checked_generate(data)
        kinds = {b.text: b.kind for b in edition.blocks}
        self.assertEqual(kinds["DOI: 10.1234/abcd"], "margin_note")
        self.assertEqual(kinds["Response rate over time"], "facsimile")
        with pdf.open(stream=outputs["reading"].data) as doc:
            self.assertIn("DOI: 10.1234/abcd", doc[0].get_text())

    @patch("paperflow.parser.page_items", incomplete)
    def test_only_missing_page_falls_back_before_study(self):
        data = sample()
        for originals in (True, False):
            edition, _, report = checked_generate(
                data,
                Layout(originals=originals),
                options=StudyOptions(concise=True, summaries=True),
            )
            self.assertGreater(
                report["inventory_before_fallback"]["uncovered_word_centers"], 0
            )
            self.assertEqual(report["inventory"]["uncovered_word_centers"], 0)
            pages = [
                i["pages"] for i in report["issues"] if i["code"] == "page_fallback"
            ]
            self.assertEqual(pages, [[2]])
            self.assertEqual(report["status"], "review")
            for name in ("reading", "concise"):
                self.assertEqual(report["outputs"][name]["verified_crops"], 1)
            crops = [b.anchor for b in edition.blocks if b.kind == "facsimile"]
            self.assertEqual([(a.page, a.bbox) for a in crops], [(2, (0, 0, 500, 600))])
            for row in report["study"]["evidence"] + report["study"]["removed"]:
                self.assertNotEqual(row["page"], 2)
        with self.assertRaisesRegex(VerificationError, "严格模式"):
            checked_generate(data, strict=True)

    @patch("paperflow.parser.page_items", incomplete)
    def test_failed_fallback_blocks_delivery(self):
        with (
            patch(
                "paperflow.application.preserve_uncovered_pages",
                lambda _, paper, pages: paper,
            ),
            self.assertRaisesRegex(VerificationError, "原页回退"),
        ):
            checked_generate(sample())

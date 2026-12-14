import unittest
from unittest.mock import patch

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.panels import dense_items, panels
from paperflow.parser import (
    block_text,
    justified_prose,
    page_items,
    reconnect_rows,
    visible_drawings,
)
from paperflow.quality import VerificationError
from paperflow.study import StudyOptions


class PanelTests(unittest.TestCase):
    def test_white_strips_must_precede_text_and_never_cover_it(self):
        for before in (True, False):
            with pdf.open() as doc:
                p = doc.new_page(width=500, height=700)
                for i in range(4):
                    y = 70 + i * 26
                    p.insert_text(
                        (60, y),
                        "The catalogue describes the distribution of historical records.",
                    )
                    p.draw_rect(
                        (50, y - 15, 450, y + 10),
                        color=None,
                        fill=(1, 1, 1),
                        overlay=not before,
                    )
                self.assertEqual(bool(list(visible_drawings(p))), not before)
                self.assertEqual(
                    any(k == "figure" for r, k, t in page_items(p)), not before
                )

    def test_legend_stays_with_plot_and_ambiguous_labels_fall_back(self):
        marks = [pdf.Rect(10, 40, 215, 120)] * 200 + [pdf.Rect(221, 40, 235, 120)]
        marks += [pdf.Rect(244, 40, 440, 120)] * 200 + [pdf.Rect(448, 40, 462, 120)]
        a, b = panels(marks)
        self.assertEqual((a.x1, b.x0, b.x1), (235, 244, 462))
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=600)
            paths = [{"rect": r} for r in marks]
            self.assertEqual(len(dense_items(page, paths, [])), 2)
            items = dense_items(page, paths, [(pdf.Rect(8, 30, 75, 55), "partial")])
            self.assertEqual(items, [(page.rect, "facsimile", "")])
            items = dense_items(page, paths, [(pdf.Rect(150, 45, 270, 55), "shared")])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0][0], a | b)

    def test_last_word_detached_after_a_stretched_sentence_space(self):
        def line(y, text, start=0, end=300):
            return {
                "bbox": (start, y, end, y + 10),
                "dir": (1, 0),
                "spans": [
                    {"text": text, "size": 10, "font": "Book", "origin": (start, y + 9)}
                ],
            }

        start = [
            line(0, "The city archives contain numerous documents about trade."),
            line(13, "The documents refer to trade over several centuries.", end=280),
        ]
        end = [
            line(26, "particular the coastal routes are clearly mapped."),
            line(39, "Further evidence comes from signed receipts."),
        ]
        rect = pdf.Rect(0, 0, 300, 49)
        self.assertTrue(justified_prose(start + [line(13, "In", 289)] + end, rect))
        for changed in [
            line(13, "13", 289),
            line(13, "Total", 295),
            line(13, "Σ", 289),
        ]:
            self.assertFalse(justified_prose(start + [changed] + end, rect))
        self.assertFalse(
            justified_prose(
                start + [line(13, "In", 289)] + [line(26, "A = 2")] + end, rect
            )
        )

    def test_small_gap_before_raised_footnote_is_not_a_detached_power(self):
        def run(text, x, width, size=10, y=20):
            return {
                "text": text,
                "size": size,
                "origin": (x, y),
                "bbox": (x, y - size, x + width, y),
                "flags": int(y < 20),
            }

        def measure(word, gap):
            return block_text(
                [
                    {
                        "spans": [
                            run(word, 0, 20),
                            run(" ", 20, gap, 7),
                            run("2", 20 + gap, 4, 7, 16),
                            run(".", 24 + gap, 3),
                        ]
                    }
                ]
            )

        self.assertEqual(measure("table", 3), "table^(2).")
        self.assertEqual(measure("table", 7), "table ^(2).")
        self.assertEqual(measure("x", 3), "x ^(2).")

    def test_double_spacing_requires_a_recurring_right_edge(self):
        rows = [
            (
                pdf.Rect(76 if i == 0 else 40, y, 488, y + 13),
                "paragraph",
                "The paper describes data and"
                if not i
                else "results across the entire region",
            )
            for i, y in enumerate((40, 68, 96, 124, 152))
        ]
        self.assertEqual(len(reconnect_rows(rows[:4], 12)), 4)
        self.assertEqual(len(reconnect_rows(rows, 12)), 1)
        rows[1] = (rows[1][0], "heading", "Results")
        self.assertEqual(len(reconnect_rows(rows, 12)), 5)

    def test_real_dense_page_avoids_clustering_and_preserves_both_editions(self):
        with pdf.open() as doc:
            p = doc.new_page(width=500, height=700)
            p.insert_text(
                (50, 40), "The following charts show recorded monthly passenger counts."
            )
            page = doc.new_page(width=500, height=700)
            for i in range(3):
                y = 70 + i * 205
                page.insert_text((55, y), f"Figure {i + 1}. Monthly observations.")
                for x in (40, 260):
                    page.draw_rect((x, y + 12, x + 200, y + 187), fill=(0.8, 0.9, 1))
                    page.draw_line((x, y + 12), (x + 200, y + 187))
            # Duplicate real strokes in the content stream to exercise the
            # normal path threshold without constructing thousands of objects.
            xref = page.get_contents()[-1]
            doc.update_stream(xref, doc.xref_stream(xref) * 5001)
            data = doc.tobytes(deflate=True)
        with patch.object(
            pdf.Page,
            "cluster_drawings",
            autospec=True,
            side_effect=lambda page, **kw: (
                [] if page.number == 0 else self.fail("unbounded clustering")
            ),
        ):
            _, outputs, report = checked_generate(
                data, options=StudyOptions(concise=True)
            )
        self.assertIn("dense_vectors", [i["code"] for i in report["issues"]])
        for name in ("reading", "concise"):
            self.assertEqual(report["outputs"][name]["verified_crops"], 3)
            with pdf.open(stream=outputs[name].data) as d:
                self.assertEqual(
                    sum(p.get_text().count("Figure") for p in list(d)[:-2]), 3
                )
                self.assertEqual(
                    sum(
                        "Figure" in p.get_text()
                        for p in list(d)[:-2]
                        if not p.get_images()
                    ),
                    0,
                )
        with self.assertRaises(VerificationError):
            checked_generate(data, strict=True)

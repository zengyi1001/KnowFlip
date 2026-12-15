import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block
from paperflow.application import checked_generate
from paperflow.margins import Margins
from paperflow.mobile import PagePlan, place_margins
from paperflow.parser import PDFParser
from paperflow.study import StudyOptions
from tools.evaluate_pdf import evaluate, pages
from tools.real_benchmark import header_coverage


def issue(
    title="Proceedings of the Annual Climate Conference",
    numbers=None,
    *,
    watermark=False,
    y=674,
    body_y=104,
):
    with pdf.open() as doc:
        for n, text in enumerate(numbers or [f"061102-{i}" for i in range(1, 5)], 1):
            page = doc.new_page(width=500, height=720)
            page.insert_text((40, 42), title, fontsize=9)
            page.insert_text(
                (42, body_y), f"We measured the water level in region {n}."
            )
            if watermark:
                page.insert_text(
                    (75, 450),
                    "ACME 2024",
                    fontsize=60,
                    morph=(pdf.Point(75, 450), pdf.Matrix(45)),
                    fill_opacity=0.1,
                )
            x = 250 - pdf.get_text_length(text, fontsize=10) / 2
            page.insert_text((x, y), text, fontsize=10)
        return doc.tobytes()


class PageFurniture(unittest.TestCase):
    def test_ambiguous_titles_require_independent_prose_pages(self):
        def detected(pattern):
            margins = Margins()
            blocks = []
            for n, style in enumerate(pattern):
                pg = SimpleNamespace(rect=pdf.Rect(0, 0, 500, 720), number=n)
                kind = "heading" if style == "H" else "paragraph"
                title = "Water Research" if style != "X" else "Different Issue"
                items = [(pdf.Rect(45, 28, 135, 39), kind, title)]
                if style == "F":
                    items.append((pdf.Rect(45, 38.95, 375, 425), "figure", ""))
                else:
                    items.append(
                        (pdf.Rect(45, 85, 330, 98), "paragraph", "Full sentence.")
                    )
                margins.observe(pg, items, len(blocks))
                blocks.extend(Block(str(n) + k, k, t) for _, k, t in items)
            margins.apply(blocks)
            return [i // 2 for i, b in enumerate(blocks) if b.kind == "running_header"]

        self.assertEqual(detected("HHHHH"), [])
        self.assertEqual(detected("PPFPP"), [])
        self.assertEqual(detected("HFPPPPH"), list(range(7)))
        self.assertEqual(detected("PPPXPPPP"), [4, 5, 6, 7])

    def test_shared_pages_reserve_both_footer_links(self):
        plans = [PagePlan(1), PagePlan(1, break_y=88), PagePlan(2)]
        self.assertTrue(place_margins(plans, [], {1: "133", 2: "134"}))
        self.assertEqual([p.journal_page for p in plans], ["133", "", "134"])
        self.assertFalse(place_margins([PagePlan(1, break_y=88)], [], {1: "133"}))

    def test_expected_headers_include_missing_and_duplicate_origins(self):
        case = {"header_sha256": hashlib.sha256(b"Research").hexdigest(), "pages": 3}
        heads = {n: {"source": s, "text": "Research"} for n, s in enumerate([1, 3, 3])}
        self.assertEqual(
            header_coverage(case, {"running_headers": heads}),
            {"total": 3, "failed": [2, 3]},
        )

    def test_poppler_index_reconstruction_is_recorded_only_on_source(self):
        result = SimpleNamespace(
            stdout=b"text\f",
            stderr=b"Internal Error: xref num 33 not found but needed, try to reconstruct\n",
        )
        with patch("tools.evaluate_pdf.subprocess.run", return_value=result):
            path = Path("test.pdf")
            with self.assertRaises(ValueError):
                pages(path)
            warnings = []
            self.assertEqual(pages(path, source_warnings=warnings), ["text"])
            self.assertEqual(warnings, [result.stderr.decode().strip()])
            result.stderr += b"Additional error"
            with self.assertRaises(ValueError):
                pages(path, source_warnings=[])

    def test_wide_heading_and_number_in_each_edition(self):
        paper, files, report = checked_generate(
            issue(), options=StudyOptions(concise=True)
        )
        self.assertEqual(paper.title, "We measured the water level in region 1.")
        for name, file in files.items():
            info = report["outputs"][name]
            self.assertEqual(len(info["running_headers"]), 4)
            self.assertEqual(len(info["journal_pages"]), 4)
            with pdf.open(stream=file.data) as doc:
                for n, row in info["running_headers"].items():
                    self.assertEqual(row["region"], "wide")
                    p = doc[int(n) - 1]
                    self.assertNotIn("KnowFlip", p.get_text())
                    self.assertIn(
                        "Annual Climate Conference",
                        p.get_textbox(pdf.Rect(0, 0, 216, 33)),
                    )
                    self.assertIn(
                        f"061102-{row['source']}",
                        p.get_textbox(pdf.Rect(120, 500, 224, 528)),
                    )
                    self.assertNotIn("061102", p.get_textbox(pdf.Rect(0, 34, 320, 496)))

    def test_short_heading_and_diagonal_mark_can_share_a_line(self):
        _, files, report = checked_generate(issue("Hydrology", watermark=True))
        heads = report["outputs"]["reading"]["running_headers"]
        self.assertEqual(len(heads), 4)
        with pdf.open(stream=files["reading"].data) as doc:
            for n, row in heads.items():
                self.assertEqual(row["region"], "left")
                p = doc[int(n) - 1]
                self.assertIn("ACME 2024", p.get_textbox(pdf.Rect(98, 0, 222, 33)))
                self.assertIn("Hydrology", p.get_textbox(pdf.Rect(14, 0, 96, 33)))

    def test_inset_and_decorated_numbers_require_consistent_sequence(self):
        for numbers, y in [
            (["1", "2", "3", "4"], 640),
            ([f"- {i} -" for i in range(11, 15)], 674),
        ]:
            p = PDFParser().parse(issue(numbers=numbers, y=y))
            self.assertEqual([b.text for b in p.blocks if b.kind == "folio"], numbers)
        for numbers in (
            ["-1", "-2", "-3", "-4"],
            ["- 1 -", "- 2 -", "- 4 -", "- 5 -"],
            ["2031", "2032", "2033", "2034"],
            ["061102-1", "061102-2", "061103-3", "061103-4"],
            ["- 1 -", "- 2 -", "- 3 -"],
        ):
            paper = PDFParser().parse(issue(numbers=numbers))
            self.assertFalse(any(b.kind == "folio" for b in paper.blocks), numbers)

    def test_adjacent_or_infrequent_or_complete_text_stays_in_body(self):
        for data in (
            issue(body_y=64),
            issue(numbers=["1", "2", "3"]),
            issue("Values may change."),
        ):
            paper = PDFParser().parse(data)
            self.assertFalse(any(b.kind == "running_header" for b in paper.blocks))

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_readback_in_fixed_regions(self):
        data = issue()
        _, files, report = checked_generate(data)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "original.pdf"
            reader = Path(directory) / "reader.pdf"
            source.write_bytes(data)
            reader.write_bytes(files["reading"].data)
            result = evaluate(source, reader, report)
            for key in ("reading_running_headers", "reading_journal_pages"):
                self.assertEqual(result[key], {"total": 4, "failed": []})
            info = report["outputs"]["reading"]
            info["journal_pages"]["1"]["source"] = 3
            info["running_headers"]["2"]["region"] = "center"
            info["running_headers"]["3"]["region"] = "unknown"
            result = evaluate(source, reader, report)
            self.assertEqual(result["reading_journal_pages"]["failed"], ["1"])
            self.assertEqual(result["reading_running_headers"]["failed"], ["2", "3"])

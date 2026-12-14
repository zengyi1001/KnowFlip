import shutil
import tempfile
import unittest
from pathlib import Path

import pymupdf as pdf

from paperflow import Artifact, Block, SourceAnchor
from paperflow.application import checked_generate
from paperflow.contents import recognize_contents
from paperflow.mobile import Layout, MobilePDF, write
from paperflow.quality import VerificationError, validate_pdf
from paperflow.study import StudyOptions
from tools.evaluate_pdf import evaluate


def source_pdf():
    with pdf.open() as doc:
        page = doc.new_page(width=520, height=800)
        write(page, 38, 48, "Contents", 19)
        write(page, 38, 82, "1. Fieldwork . . . . . . . . 2", 12)
        write(
            page,
            38,
            110,
            "1.1. Methods and recommendations for the final survey ........ 2",
            12,
        )
        write(page, 38, 140, "2. Results .... 3", 12)
        page = doc.new_page(width=520, height=800)
        write(page, 38, 48, "1. Fieldwork", 19)
        for i in range(16):
            write(
                page,
                38,
                90 + 32 * i,
                f"Station {i} reported the number of observations after each session.",
                11,
            )
        write(
            page, 38, 640, "1.1. Methods and recommendations for the final survey", 16
        )
        write(
            page, 38, 705, "Every station reported the same number of observations.", 11
        )
        page = doc.new_page(width=520, height=800)
        write(page, 38, 48, "2. Results", 19)
        write(page, 38, 90, "We find that observation time decreased by 12%.", 11)
        doc.subset_fonts()
        return doc.tobytes()


class Contents(unittest.TestCase):
    def test_only_exact_unique_later_titles_are_linked(self):
        def block(page, text, kind="heading"):
            return Block(
                str(page), kind, text, anchor=SourceAnchor(page, (10, 10, 450, 50))
            )

        rows = [
            block(1, "第二章 结论……3", "paragraph"),
            block(1, "2. Data .... 2"),
            block(1, "2. Data .... 6"),
            block(1, "Limit .... 3"),
            block(1, "A board .... 3"),
            block(3, "Aboard"),
            block(1, "Contents .... 1"),
            block(1, "Contents"),
            block(2, "2. Data"),
            block(2, "2. Data"),
            block(3, "第二章 结论"),
            block(3, "Limitations"),
        ]
        first, *others = recognize_contents(rows)
        self.assertEqual(first.kind, "contents_entry")
        self.assertEqual(first.text, "第二章 结论 3")
        self.assertEqual(others, rows[1:])

    def test_each_heading_gets_its_reflow_page(self):
        data = source_pdf()
        for originals in (True, False):
            paper, outputs, report = checked_generate(
                data,
                Layout(size=15, originals=originals),
                options=StudyOptions(summaries=True, concise=True),
            )
            self.assertEqual(sum(b.kind == "contents_entry" for b in paper.blocks), 3)
            for name, artifact in outputs.items():
                info = report["outputs"][name]
                self.assertEqual(info["contents_links"], 3)
                areas = info["contents_areas"]["1"]
                self.assertLess(areas[0][0], areas[1][0])
                with pdf.open(stream=artifact.data) as doc:
                    links = doc[0].get_links()[int(originals) :]
                    for link, (dest, top, bottom, title) in zip(
                        links, areas, strict=True
                    ):
                        self.assertEqual(link["page"], dest - 1)
                        self.assertGreaterEqual(bottom - top, 32)
                        self.assertIn(
                            title[:12], " ".join(doc[dest - 1].get_text().split())
                        )
                    self.assertNotIn("....", doc[0].get_text())

    def test_bad_link_target_or_area_stops_delivery(self):
        data = source_pdf()
        paper, _, report = checked_generate(data, Layout(originals=False))
        renderer = MobilePDF(data, Layout(originals=False))
        artifact = renderer.render(paper)
        for fault in ("target", "area", "missing"):
            with self.subTest(fault=fault), pdf.open(stream=artifact.data) as doc:
                page = doc[0]
                link = page.get_links()[0]
                if fault == "missing":
                    page.delete_link(link)
                else:
                    if fault == "target":
                        link["page"] = len(doc) - 1
                    else:
                        link["from"] = pdf.Rect(5, 5, 15, 15)
                    page.update_link(link)
                with self.assertRaises(VerificationError):
                    validate_pdf(
                        "reading",
                        Artifact("application/pdf", doc.tobytes()),
                        report,
                        trace=renderer.trace,
                        paper=paper,
                    )

    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "requires Poppler"
    )
    def test_poppler_matches_visible_row_and_destination(self):
        data = source_pdf()
        _, outputs, report = checked_generate(data)
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "original.pdf"
            file = Path(tmp) / "study.pdf"
            original.write_bytes(data)
            file.write_bytes(outputs["reading"].data)
            self.assertEqual(
                evaluate(original, file, report)["reading_contents"],
                {"total": 3, "failed": []},
            )
            report["outputs"]["reading"]["contents_areas"]["1"][0][0] += 1
            self.assertEqual(
                evaluate(original, file, report)["reading_contents"]["failed"], ["1/1"]
            )

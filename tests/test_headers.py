import shutil
import tempfile
import unittest
from pathlib import Path

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.parser import PDFParser
from paperflow.study import StudyOptions
from tools.evaluate_pdf import evaluate, searchability


def journal(count=6, offset=0, gap=250, body_y=79):
    with pdf.open() as doc:
        for n in range(1, count + 1):
            page = doc.new_page(width=486, height=720)
            number = str(n + offset)
            left, right = (
                (number, "Field Journal") if n % 2 == 0 else ("Ocean Tides", number)
            )
            page.insert_text((60, 64), left, fontsize=8)
            page.insert_text((60 + gap, 64), right, fontsize=8)
            page.insert_text(
                (60, body_y),
                f"We observed a change on the coast at site {n}.",
                fontsize=10,
            )
        return doc.tobytes()


class RunningHeaders(unittest.TestCase):
    def test_alternating_titles_preserved_without_contaminating_sentences(self):
        for y in (79, 105):
            paper, files, report = checked_generate(
                journal(body_y=y), options=StudyOptions(concise=True)
            )
            self.assertEqual(
                paper.title, "We observed a change on the coast at site 1."
            )
            self.assertEqual(
                [b.text for b in paper.blocks if b.kind == "paragraph"],
                [
                    f"We observed a change on the coast at site {i}."
                    for i in range(1, 7)
                ],
            )
            for name, output in files.items():
                meta = report["outputs"][name]
                self.assertEqual(len(meta["running_headers"]), 6)
                with pdf.open(stream=output.data) as doc:
                    for index, row in meta["running_headers"].items():
                        n = row["source"]
                        page = doc[int(index) - 1]
                        self.assertIn(
                            row["text"], page.get_textbox(pdf.Rect(98, 0, 222, 33))
                        )
                        body = page.get_textbox(pdf.Rect(0, 34, 320, 496))
                        self.assertIn(f"site {n}.", body)
                        self.assertNotIn(row["text"], body)
                        self.assertIn(
                            len(meta["origins"]) + n - 1,
                            [link["page"] for link in page.get_links()],
                        )

    def test_insufficient_repetition_or_inconsistent_geometry_stays_in_place(self):
        for data in (
            journal(count=4),
            journal(offset=1),
            journal(gap=102),
            journal(body_y=75),
        ):
            paper = PDFParser().parse(data)
            self.assertFalse(any(b.kind == "running_header" for b in paper.blocks))
            self.assertTrue(any("Field Journal" in b.text for b in paper.blocks))

    def test_retrieval_is_page_local_deduplicated_and_optional(self):
        a, b = "甲" * 85, "B" * 40
        result = searchability([a, b, "short"], {1: a + b})
        self.assertEqual(
            (result["matched"], result["total"], result["percent"]), (1, 2, 50.0)
        )
        self.assertEqual(result["pages"][1]["matched"], 0)
        self.assertEqual(result["pages"][2]["total"], 0)
        self.assertIsNone(searchability(["short"], {1: "short"})["percent"])

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_verifies_header_region_and_physical_source(self):
        data = journal()
        _, files, report = checked_generate(data)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.pdf"
            reader = Path(directory) / "reader.pdf"
            source.write_bytes(data)
            reader.write_bytes(files["reading"].data)

            def checked():
                return evaluate(source, reader, report)["reading_running_headers"]

            self.assertEqual(checked(), {"total": 6, "failed": []})
            rows = report["outputs"]["reading"]["running_headers"]
            rows["1"]["source"] = 2
            rows["3"]["text"] = "Ocean Tides 1"
            self.assertEqual(checked()["failed"], ["1", "3"])

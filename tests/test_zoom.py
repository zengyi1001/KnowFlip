import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pymupdf as pdf
from test_table_detail import wide

from paperflow import Artifact
from paperflow.application import checked_generate
from paperflow.math_flow import equation_space
from paperflow.mobile import Layout, MobilePDF, write
from paperflow.quality import VerificationError, validate_pdf
from paperflow.sample import example
from paperflow.zoom import bands, header_mark
from tools.real_benchmark import run_case
from tools.release_check import blockers
from tools.verify_details import check_tables


class DetailPages(unittest.TestCase):
    def test_header_rule_and_logo_keep_body_without_extra_sheet(self):
        with pdf.open() as doc:
            page = doc.new_page(width=600, height=800)
            rect = pdf.Rect(48, 20, 552, 68)
            page.draw_rect(pdf.Rect(50, 22, 120, 57))
            self.assertFalse(header_mark(page, rect))
            page.draw_line((50, 65), (550, 65))
            self.assertTrue(header_mark(page, rect))
            page.draw_rect(pdf.Rect(320, 22, 378, 47))
            self.assertFalse(header_mark(page, rect))

    def test_return_survives_no_originals_and_bad_link_is_rejected(self):
        data = example()
        layout = Layout(originals=False)
        paper, _, report = checked_generate(data, layout)
        renderer = MobilePDF(data, layout)
        result = renderer.render(paper)
        with pdf.open(stream=result.data) as doc:
            sheet = doc[-1]
            self.assertIn("返回正文", sheet.get_text())
            self.assertEqual(sheet.get_links()[0]["page"], 0)
            self.assertEqual(
                sheet.get_image_info(hashes=True)[0]["digest"],
                doc[0].get_image_info(hashes=True)[0]["digest"],
            )
            sheet.delete_link(sheet.get_links()[0])
            broken = Artifact("application/pdf", doc.tobytes())
        with self.assertRaisesRegex(VerificationError, "返回链接"):
            validate_pdf("reading", broken, report, trace=renderer.trace, paper=paper)

    def test_split_table_with_following_text_reconstructs(self):
        with pdf.open(stream=wide()) as d:
            d[0].insert_text((60, 235), "More text follows the table on the same page.")
            source = d.tobytes()
        paper, out, report = checked_generate(source)
        r = report["outputs"]["reading"]
        self.assertEqual(len(r["detail_pages"]), 1)
        self.assertEqual(len(r["crop_areas"]["1"]), 1)
        meta = r["detail_pages"]["2"][0]
        self.assertIn("split", meta)
        self.assertLess(
            r["type_size_390"]["1"][0]["enlarged"]["below_10"],
            r["type_size_390"]["1"][0]["below_10"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "a.pdf").write_bytes(source)
            (path / "b.pdf").write_bytes(out["reading"].data)
            (path / "body.json").write_text(paper.to_json())

            def check():
                return check_tables(
                    path / "a.pdf", path / "b.pdf", path / "body.json", report
                )["reading_detail_ink"]

            self.assertEqual(check(), {"total": 1, "failed": []})
            meta["split"]["key_width"] += 1
            self.assertEqual(check()["failed"], ["2/1"])

    def test_tall_table_bands_keep_all_rows_and_jump_to_corresponding_half(self):
        with pdf.open() as doc:
            page = doc.new_page()
            for y in range(80, 630, 15):
                page.insert_text(
                    (60, y),
                    "Alpha   |   description of structure and measurements      5.0      5.2",
                    fontsize=8,
                )
            for y in range(60, 641, 15):
                page.draw_line((60, y), (535, y), width=0.4)
            page.insert_text((60, 658), "Table 1. Parameter definitions.", fontsize=11)
            page.insert_text(
                (60, 735),
                "These observations identify parameters for subsequent analysis.",
            )
            source = doc.tobytes()
        paper, out, report = checked_generate(source)
        meta = report["outputs"]["reading"]["detail_pages"]
        self.assertEqual([item[0]["band"] for item in meta.values()], [0, 1])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.pdf").write_bytes(source)
            (root / "b.pdf").write_bytes(out["reading"].data)
            (root / "body.json").write_text(paper.to_json())

            def check():
                return check_tables(
                    root / "a.pdf", root / "b.pdf", root / "body.json", report
                )["reading_detail_ink"]

            self.assertEqual(check(), {"total": 2, "failed": []})
            meta["3"][0]["cuts"][1] += 1
            self.assertTrue(check()["failed"])
            del meta["3"]
            meta["2"][0]["cuts"][1] -= 1
            self.assertIn("body-1/1", check()["failed"])

    def test_tall_diagram_without_white_gutters_stays_intact(self):
        with pdf.open() as doc:
            page = doc.new_page(width=290, height=420)
            page.draw_line((50, 0), (50, 420), width=0.2)
            self.assertIsNone(bands(page.get_pixmap(), page.rect))

    def test_nested_subscript_is_not_flattened_or_an_entire_picture(self):
        with pdf.open() as doc:
            p = doc.new_page()
            x = write(p, 36, 60, "The term in this calculation is X", 12)
            x = write(p, x, 63, "a", 8)
            x = write(p, x, 65, "i", 5)
            write(p, x, 60, " and it is compared to another coefficient.", 12)
            data = doc.tobytes()
        for size in [11, 13, 15]:
            paper, files, r = checked_generate(data, Layout(size))
            self.assertEqual(
                [b.kind for b in paper.blocks],
                ["math_context", "formula", "math_context"],
            )
            rect = pdf.Rect(paper.blocks[1].anchor.bbox)
            self.assertLess(rect.width, 24)
            self.assertLess(rect.x0, 196)
            self.assertGreater(rect.x1, 207)
            self.assertGreaterEqual(
                r["outputs"]["reading"]["crop_areas"]["1"][0]["scale"], size / 12 - 0.01
            )
            with pdf.open(stream=files["reading"].data) as output:
                text = "".join(output[0].get_text().split())
                self.assertIn("calculation", text)
                self.assertIn("coefficient", text)
                self.assertNotIn("_(ai)", text)
                self.assertEqual(len(output[0].get_image_info()), 1)

    def test_equation_tag_requires_a_white_separator(self):
        with pdf.open() as doc:
            pg = doc.new_page()
            pg.insert_text((45, 80), "E = mc", fontsize=12)
            pg.insert_text((402, 80), "(12)", fontsize=11)
            rect = pdf.Rect(44, 65, 425, 88)

            def spec():
                return equation_space(pg, rect, "E = mc (12)", 0.72, 304)

            self.assertIn("blank", spec()[0])
            pg.draw_line((120, 78), (267, 78), width=0.2)
            self.assertIsNone(spec())

    @unittest.skipUnless(shutil.which("pdftohtml"), "Requires Poppler")
    def test_public_release_audits_both_pdfs_without_editor(self):
        data = example()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.pdf").write_bytes(data)
            case = {
                "id": "sample",
                "pages": 1,
                "sha256": hashlib.sha256(data).hexdigest(),
                "order": {},
                "split": "release",
            }
            result = run_case(
                case,
                SimpleNamespace(
                    sources=root, output=root, fetch=False, audit_only=False
                ),
            )
            self.assertEqual(result["stage"], "complete", result)
            self.assertEqual(set(result["pages"]), {"reading", "flashcards"})
            self.assertEqual(blockers(case, result), [])
            del result["checks"]["reading_detail_ink"]
            self.assertEqual(blockers(case, result), ["reading_detail_ink"])

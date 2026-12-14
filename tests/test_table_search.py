import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf
from test_table_detail import wide

from paperflow.application import checked_generate
from paperflow.mobile import MATH, Layout, MobilePDF, repair_math_font, write
from paperflow.quality import VerificationError, validate_pdf
from paperflow.study import StudyOptions
from paperflow.table_search import TableSearchError, index_table, source_words
from tools.verify_details import check_tables, table_words


def samples():
    with pdf.open() as doc:
        p = doc.new_page(width=600, height=750)
        p.insert_text((60, 50), "A separate measurement is reported below.")
        p.insert_text((60, 90), "Table 3: Observations at high tide.")
        for y in (100, 190, 235, 280):
            p.draw_line((60, y), (540, y))
        for x in (60, 180, 280, 390, 540):
            p.draw_line((x, 100), (x, 280))
        write(p, 80, 156, "样本", 11)
        p.insert_text((230, 180), "North", rotate=90)
        p.insert_text((340, 120), "South", rotate=270)
        p.insert_text((80, 217), "Harbor")
        p.insert_text((210, 217), "13.45")
        p.insert_text((310, 217), "13.45")
        p.insert_text((420, 217), "10", fontsize=11)
        p.insert_text((432.3, 212), "20", fontsize=7)
        p.insert_text((80, 255), "Invisible", render_mode=3)
        p.insert_text((200, 255), "White", color=(1, 1, 1))
        p.insert_text((310, 255), "Covered")
        p.draw_rect((300, 240, 375, 266), color=None, fill=(0, 0, 0))
        p.insert_text((411, 255), "Blank")
        p.draw_rect((400, 240, 490, 266), color=None, fill=(1, 1, 1))
        p.insert_text((60, 310), "The eastern station was relocated.")
        return doc.tobytes()


class TableSearchTests(unittest.TestCase):
    def test_visual_identity_both_editions_rotations_and_occlusion(self):
        source = samples()
        opts = StudyOptions(concise=True)
        layout = Layout(originals=False)
        _, outputs, report = checked_generate(source, layout, options=opts)
        with patch("paperflow.mobile.index_table", return_value=[]):
            _, old, _ = checked_generate(source, layout, options=opts)
        for name, result in outputs.items():
            info = report["outputs"][name]
            self.assertFalse(
                any(
                    i["code"] in ("overlap", "table_search_fallback")
                    for i in report["issues"]
                )
            )
            (grid,) = info["crop_areas"]["1"]
            self.assertEqual(grid["search_words"], 8)
            with (
                pdf.open(stream=result.data) as doc,
                pdf.open(stream=old[name].data) as previous,
            ):
                page = doc[0]
                self.assertEqual(
                    page.get_pixmap().digest, previous[0].get_pixmap().digest
                )
                for word in ("Invisible", "White", "Covered", "Blank"):
                    self.assertFalse(page.search_for(word))
                for word in ("样本", "North", "South", "Harbor"):
                    (hit,) = page.search_for(word)
                    self.assertIn(hit, pdf.Rect(grid["box"]))
                first, second = page.search_for("13.45")
                self.assertLess(first.x1, second.x0)
                self.assertAlmostEqual(first.y0, second.y0, places=2)
                self.assertEqual(len(page.search_for("Observations")), 1)
                (base,) = page.search_for("10")
                (exponent,) = page.search_for("20")
                self.assertLess(exponent.y1, base.y1)
                self.assertFalse(page.search_for("1020"))
                self.assertIn("^(20)", page.get_text())
                self.assertEqual(len(page.search_for("eastern")), 1)

    def test_split_spaced_operators_and_type_size_change_within_one_word(self):
        with pdf.open() as doc:
            p = doc.new_page()
            p.insert_text((30, 45), "x", fontsize=10)
            p.insert_text((37, 45), "+", fontsize=10)
            p.insert_text((45, 45), "y", fontsize=10)
            p.insert_text((30, 80), "var", fontsize=8, fontname="cour")
            p.insert_text((44.4, 80), ",", fontsize=10)
            words = [text for runs in source_words(p, p.rect) for text, *_ in runs]
            self.assertEqual(words, ["x", "+", "y", "var", ","])

    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "requires Poppler"
    )
    def test_wide_negative_exponent_retains_height_and_copy_marker(self):
        with (
            pdf.open() as doc,
            pdf.open() as output,
            tempfile.TemporaryDirectory() as folder,
        ):
            page = doc.new_page(width=200, height=120)
            page.insert_text((30, 60), "10", fontsize=11)
            writer = pdf.TextWriter(page.rect)
            origin = pdf.Point(42.3, 56)
            writer.append(origin, "−4", font=MATH, fontsize=7)
            writer.write_text(page)
            target = output.new_page(width=200, height=120)
            words = index_table(
                target,
                page,
                page.rect,
                page.get_pixmap(),
                1,
                target.rect,
                (pdf.Font("helv"),),
            )
            self.assertEqual([w.copy_text for w in words], ["10", "^(−4)"])
            self.assertLess(words[1].height, words[1].size)
            result = Path(folder) / "exponent.pdf"
            output.save(result)
            self.assertEqual([w for w, _ in table_words(result, 1)], ["10", "^(−4)"])
            self.assertEqual([w for w, _ in table_words(result, 1, True)], ["10", "−4"])

    def test_math_letters_across_surrogate_range_and_repeated_fix(self):
        with pdf.open() as doc:
            page = doc.new_page(width=320, height=528)
            writer = pdf.TextWriter(page.rect)
            text = "𝑛𝜌𝛾𝑒𝑡"
            writer.append((30, 60), text, font=MATH, fontsize=11)
            writer.write_text(page, render_mode=3)
            repair_math_font(doc, page)
            repair_math_font(doc, page)
            doc.subset_fonts()
            result = doc.tobytes(garbage=3, deflate=True)
        with pdf.open(stream=result) as doc:
            self.assertEqual(doc[0].get_text().strip(), text)
            self.assertEqual(
                "".join(chr(c[0]) for t in doc[0].get_texttrace() for c in t["chars"]),
                text,
            )
        if shutil.which("pdftotext"):
            with tempfile.TemporaryDirectory() as folder:
                output = Path(folder) / "math.pdf"
                output.write_bytes(result)
                self.assertEqual("".join(w for w, _ in table_words(output, 1)), text)

    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "requires Poppler"
    )
    def test_external_audit_sees_raised_number_but_not_hidden_cells(self):
        data = samples()
        paper, outputs, report = checked_generate(data, Layout(originals=False))
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            src = base / "source.pdf"
            document = base / "reading.json"
            result = base / "reading.pdf"
            src.write_bytes(data)
            document.write_text(paper.to_json())
            result.write_bytes(outputs["reading"].data)
            check = check_tables(src, result, document, report)["reading_table_search"]
            self.assertEqual(check["failed"], [])
            self.assertEqual(check["localized"], 8)
            self.assertGreater(check["source_words"], check["localized"])

    def test_no_duplicate_search_layer_in_detail_and_no_index_for_chart(self):
        for caption, expected in (
            ("Table 2: Measurements.", 2),
            ("Figure 2: Measurements.", 0),
        ):
            _, out, report = checked_generate(wide(caption=caption))
            with pdf.open(stream=out["reading"].data) as doc:
                self.assertEqual(
                    len(doc[0].search_for("Observations by region")), expected
                )
                areas = report["outputs"]["reading"]["crop_areas"]["1"]
                self.assertEqual(
                    sum("search_words" in item for item in areas), int(bool(expected))
                )

    def test_shifted_word_is_rejected_without_losing_visible_grid(self):
        source = wide()
        paper, _, report = checked_generate(source)
        renderer = MobilePDF(source)
        artifact = renderer.render(paper)
        search = renderer.trace[0].table_search
        (key,) = search
        _, words = search[key]
        words[0] = replace(words[0], x=words[0].x + 5)
        with self.assertRaisesRegex(VerificationError, "表格检索"):
            validate_pdf("reading", artifact, report, trace=renderer.trace, paper=paper)

        def shifted(*args):
            words = index_table(*args)
            words[0] = replace(words[0], x=words[0].x + 5)
            return words

        for error in (shifted, TableSearchError("test")):
            with patch("paperflow.mobile.index_table", side_effect=error):
                _, outputs, retry = checked_generate(source)
            self.assertIn("table_search_fallback", [i["code"] for i in retry["issues"]])
            self.assertEqual(retry["outputs"]["reading"]["verified_crops"], 2)
            with pdf.open(stream=outputs["reading"].data) as doc:
                self.assertFalse(doc[0].search_for("Observations by region"))

    def test_other_validation_errors_are_still_fatal(self):
        with (
            patch(
                "paperflow.application.validate_pdf",
                side_effect=VerificationError("bad image"),
            ),
            self.assertRaisesRegex(VerificationError, "bad image"),
        ):
            checked_generate(wide())

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_checks_position_and_duplicate_values_independently(self):
        data = wide()
        paper, outputs, report = checked_generate(data)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            src = base / "source.pdf"
            document = base / "reading.json"
            result = base / "reading.pdf"
            src.write_bytes(data)
            document.write_text(paper.to_json())
            result.write_bytes(outputs["reading"].data)

            def audit():
                return check_tables(src, result, document, report)[
                    "reading_table_search"
                ]

            ok = audit()
            self.assertFalse(ok["failed"])
            self.assertEqual(ok["localized"], ok["source_words"])
            grid = report["outputs"]["reading"]["crop_areas"]["1"][0]
            grid["search_words"] += 1
            self.assertEqual(audit()["failed"], ["1/1"])
            grid["search_words"] -= 1
            grid["box"][0] += 12
            self.assertEqual(audit()["failed"], ["1/1"])

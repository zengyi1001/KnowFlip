import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Paper
from paperflow.application import checked_generate
from paperflow.mobile import Layout, MobilePDF, simple_scripts, wrap
from paperflow.quality import VerificationError, validate_pdf
from paperflow.script_pairs import preserve_pairs, script_boxes
from paperflow.study import Sentence, StudyOptions, classify
from tools.evaluate_pdf import evaluate, pages, script_checks
from tools.verify_details import check_formulas


def example():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 50), "The next example has two scripts on one variable.")
        page.insert_text((30, 90), "An input x", fontsize=12)
        page.insert_text((83, 85), "t+1", fontsize=8)
        page.insert_text((83, 93), "m", fontsize=8)
        page.insert_text((107, 90), " and a second observation.", fontsize=12)
        page.insert_text((30, 155), "The next paragraph stays outside the formula.")
        return doc.tobytes()


def wide_prose(prefix="An input x", rule=False):
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 50), "Measurements are made for each observation.")
        page.insert_text((30, 90), prefix, fontsize=12)
        x = 30 + pdf.get_text_length(prefix, fontsize=12)
        page.insert_text((x, 85), "t+1", fontsize=8)
        page.insert_text((x, 93), "m", fontsize=8)
        page.insert_text(
            (x + 14, 90),
            " and a second observation are needed to finish the calculation.",
            fontsize=12,
        )
        if rule:
            page.draw_line((x, 86), (x + 11, 86))
        page.insert_text((30, 155), "The next paragraph must remain separate.")
        return doc.tobytes()


class PairedScripts(unittest.TestCase):
    def test_both_editions_preserve_one_unbroken_image(self):
        raw = example()
        paper, outputs, report = checked_generate(
            raw, options=StudyOptions(concise=True)
        )
        self.assertEqual(
            [b.kind for b in paper.blocks], ["paragraph", "formula", "paragraph"]
        )
        self.assertEqual(report["inventory"]["stacked_scripts"], 1)
        self.assertEqual(report["inventory"]["split_scripts"], 0)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / "input.pdf"
            source.write_bytes(raw)
            document = root / "reading.json"
            document.write_text(paper.to_json())
            reading = root / "study.pdf"
            reading.write_bytes(outputs["reading"].data)
            (root / "study.concise.pdf").write_bytes(outputs["concise"].data)
            audit = check_formulas(source, reading, document, report)
            for edition in ("reading", "concise"):
                result = audit[edition + "_formula_pixels"]
                self.assertEqual(result["total"], 1)
                self.assertFalse(result["failed"])

    def test_source_audit_detects_split_even_if_all_word_centers_match(self):
        with patch(
            "paperflow.parser.preserve_pairs",
            side_effect=lambda items, _, **kwargs: items,
        ):
            _, _, report = checked_generate(example())
            self.assertEqual(report["inventory"]["uncovered_word_centers"], 0)
            self.assertEqual(report["inventory_before_fallback"]["split_scripts"], 1)
            self.assertEqual(report["inventory"]["split_scripts"], 0)
            self.assertEqual(report["outputs"]["reading"]["verified_crops"], 1)
            self.assertEqual(
                [i["pages"] for i in report["issues"] if i["code"] == "math_fallback"],
                [[1]],
            )
            with self.assertRaises(VerificationError):
                checked_generate(example(), strict=True)

    def test_uncertain_or_unrelated_content_cannot_be_merged(self):
        with pdf.open(stream=example()) as doc:
            blocks = doc[0].get_text("dict")["blocks"]
        left, top, low = next(script_boxes(blocks))
        first = (left | top, "paragraph", "x^(t+1)")
        second = (low, "paragraph", "m")
        other = (pdf.Rect(340, 75, 380, 90), "paragraph", "unrelated")
        for items in (
            [first, other, second],
            [first, (low, "heading", "title")],
            [first, second, (low, "figure", "")],
            [first, (low + (0, 0, 0, 80), "paragraph", "m")],
            [(left | top | low, "paragraph", "already together"), other],
        ):
            with self.subTest(items=items):
                self.assertEqual(preserve_pairs(items, blocks), items)
        blocks[2]["lines"][0]["spans"][0]["origin"] = (83, 90)
        self.assertFalse(list(script_boxes(blocks)))

    def test_native_pair_is_indivisible_and_only_enabled_by_geometry(self):
        for size in (11, 13, 15):
            paper, outputs, report = checked_generate(
                wide_prose(), Layout(size, 1.4), options=StudyOptions(concise=True)
            )
            self.assertEqual(len(paper.blocks), 3)
            middle = paper.blocks[1]
            self.assertEqual(middle.kind, "paragraph")
            self.assertTrue(middle.has_paired_scripts)
            self.assertTrue(simple_scripts(middle))
            self.assertEqual(
                middle.text,
                "An input x^(t+1)_(m) and a second observation are needed to finish the calculation.",
            )
            self.assertEqual(classify(Sentence(middle, middle.text, 0))[0], "P0")
            self.assertEqual(paper, Paper.from_json(paper.to_json()))
            old = json.loads(paper.to_json())
            del old["blocks"][1]["has_paired_scripts"]
            self.assertFalse(simple_scripts(Paper.from_json(json.dumps(old)).blocks[1]))
            for width in (25, 46, 73, 110):
                lines = list(wrap(middle.text, size, False, width, scripts=True))
                self.assertTrue(any("x^(t+1)_(m)" in l for l in lines))
            self.assertFalse(
                any(
                    issue["code"] in ("small", "overlap", "split_scripts")
                    for issue in report["issues"]
                )
            )
            for name, artifact in outputs.items():
                info = report["outputs"][name]
                self.assertEqual(info["verified_script_pairs"], 1)
                self.assertEqual(info["verified_crops"], 0)
                high, low = info["script_runs"]["1"]
                self.assertEqual(high[1:], low[1:])
                with pdf.open(stream=artifact.data) as doc:
                    self.assertIn("x^(t+1)_(m)", "".join(doc[0].get_text().split()))

    def test_ambiguous_base_literal_or_bar_retains_ink(self):
        for prefix, bar in (
            ("An input (", False),
            ("Literal x^(a) and b", False),
            ("An input x", True),
        ):
            with self.subTest(prefix=prefix):
                paper, _, report = checked_generate(wide_prose(prefix, bar))
                self.assertEqual(paper.blocks[1].kind, "formula")
                self.assertEqual(
                    report["outputs"]["reading"]["verified_script_pairs"], 0
                )

    def test_displaced_script_cannot_pass_even_when_copy_text_is_unchanged(self):
        raw = wide_prose()
        paper, _, report = checked_generate(raw)
        renderer = MobilePDF(raw, Layout())
        artifact = renderer.render(paper)
        runs = renderer.trace[0].scripts
        lower = runs[1]
        runs[1] = replace(lower, x=lower.x + 3)
        with self.assertRaises(VerificationError):
            validate_pdf("reading", artifact, report, trace=renderer.trace, paper=paper)
        runs[1] = lower
        runs[:] = [replace(r, paired=False) for r in runs]
        with self.assertRaisesRegex(VerificationError, "成对上下标"):
            validate_pdf("reading", artifact, report, trace=renderer.trace, paper=paper)
        runs[:] = [replace(r, paired=True) for r in runs]
        with pdf.open(stream=artifact.data) as doc:
            for ref in doc[0].get_contents():
                content = doc.xref_stream(ref)
                if b"/ActualText" in content:
                    doc.update_stream(ref, b"q 1 0 0 1 2 0 cm\n" + content + b"\nQ")
                    break
            altered = replace(artifact, data=doc.tobytes())
        with self.assertRaisesRegex(VerificationError, "上下标"):
            validate_pdf("reading", altered, report, trace=renderer.trace, paper=paper)

    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "requires Poppler"
    )
    def test_poppler_reopens_copy_and_visible_marks_in_both_editions(self):
        raw = wide_prose()
        _, outputs, report = checked_generate(raw, options=StudyOptions(concise=True))
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "input.pdf"
            reading = Path(d) / "study.pdf"
            source.write_bytes(raw)
            reading.write_bytes(outputs["reading"].data)
            reading.with_suffix(".concise.pdf").write_bytes(outputs["concise"].data)
            checks = evaluate(source, reading, report)
            for name in ("reading_scripts", "concise_scripts"):
                self.assertEqual(checks[name]["total"], 3)
                self.assertFalse(checks[name]["failed"])

            info = report["outputs"]["reading"]
            copied = pages(reading)
            altered = [t.replace("_(m)", "extra_(m)") for t in copied]
            self.assertFalse(dict(script_checks(reading, info, altered))["1/2"])
            info["verified_script_pairs"] = 0
            self.assertFalse(dict(script_checks(reading, info, copied))["inventory"])

    def test_overlapping_paragraph_boxes_cannot_hide_a_separate_lower_marker(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text(
                (30, 76),
                "A very long preceding line extends to the right of the variable.",
            )
            page.insert_text((30, 90), "An input x", fontsize=12)
            x = 30 + pdf.get_text_length("An input x", fontsize=12)
            page.insert_text((x, 85), "t+1", fontsize=8)
            page.insert_text((x, 91.4), "m", fontsize=8)
            page.insert_text(
                (x + 6.7, 90), " and a second observation are needed.", fontsize=12
            )
            page.insert_text((30, 155), "The next paragraph stays outside the formula.")
            raw = doc.tobytes()
        with patch(
            "paperflow.parser.preserve_pairs",
            side_effect=lambda items, *_, **kwargs: items,
        ):
            _, _, before = checked_generate(raw)
            self.assertEqual(before["inventory"]["split_scripts"], 0)
            self.assertEqual(before["inventory_before_fallback"]["detached_scripts"], 1)
            self.assertEqual(before["inventory"]["detached_scripts"], 0)
            self.assertIn("math_fallback", [i["code"] for i in before["issues"]])
            with self.assertRaises(VerificationError):
                checked_generate(raw, strict=True)
        paper, _, after = checked_generate(raw)
        self.assertEqual(after["inventory"]["detached_scripts"], 0)
        self.assertEqual(after["outputs"]["reading"]["verified_script_pairs"], 1)
        self.assertIn("x^(t+1)_(m)", paper.blocks[0].text)
        self.assertEqual(
            paper.blocks[-1].text, "The next paragraph stays outside the formula."
        )

    def test_text_alone_cannot_join_or_crop_adjacent_unrelated_paragraphs(self):
        from paperflow.parser import block_text
        from paperflow.script_pairs import ScriptedText

        a = (pdf.Rect(30, 30, 390, 50), "paragraph", ScriptedText("This input x^(t)"))
        b = (
            pdf.Rect(30, 56, 390, 76),
            "paragraph",
            ScriptedText("_(2) unrelated text"),
        )
        self.assertEqual(preserve_pairs([a, b], [], block_text=block_text), [a, b])

    def test_recovery_reopens_both_delivered_bitmaps_and_fails_on_wrong_clip(self):
        raw = wide_prose()
        with patch(
            "paperflow.parser.preserve_pairs", side_effect=lambda items, *_, **kw: items
        ):
            paper, outputs, report = checked_generate(
                raw, options=StudyOptions(concise=True)
            )
        self.assertEqual(paper, Paper.from_json(paper.to_json()))
        self.assertTrue(paper.blocks[1].formula_clip)
        self.assertEqual(len(report["math_recovery"]), 1)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source, document, reading = (
                root / "original.pdf",
                root / "reading.json",
                root / "study.pdf",
            )
            source.write_bytes(raw)
            document.write_text(paper.to_json())
            reading.write_bytes(outputs["reading"].data)
            reading.with_suffix(".concise.pdf").write_bytes(outputs["concise"].data)
            checks = check_formulas(source, reading, document, report)
            self.assertEqual(len(checks), 2)
            for check in checks.values():
                self.assertEqual(check, {"total": 1, "failed": []})
            data = json.loads(paper.to_json())
            data["blocks"][1]["formula_clip"][0] += 6
            document.write_text(json.dumps(data))
            for check in check_formulas(source, reading, document, report).values():
                self.assertEqual(check["failed"], [paper.blocks[1].id])

    def test_unresolved_join_falls_back_and_is_blocked_if_still_split(self):
        with (
            patch(
                "paperflow.parser.preserve_pairs",
                side_effect=lambda items, *_, **kw: items,
            ),
            patch(
                "paperflow.application.recover_math",
                side_effect=lambda source, paper, *_: (paper, []),
            ),
        ):
            paper, _, report = checked_generate(example())
            self.assertEqual([b.kind for b in paper.blocks], ["facsimile"])
            self.assertEqual(report["inventory"]["split_scripts"], 0)
            self.assertIn("page_fallback", [i["code"] for i in report["issues"]])
            with (
                patch(
                    "paperflow.application.preserve_uncovered_pages",
                    side_effect=lambda source, paper, _: paper,
                ),
                self.assertRaisesRegex(VerificationError, "数学标记"),
            ):
                checked_generate(example())

    def test_stretched_brace_requires_one_aligned_lhs_and_no_foreign_ink(self):
        from paperflow.parser import join_cases

        left = (pdf.Rect(30, 40, 54, 51), "paragraph", "f(x)=")
        brace = (pdf.Rect(56, 59, 64, 69), "paragraph", "{")
        body = (
            pdf.Rect(64, 25, 190, 66),
            "facsimile",
            "positive branch\nnegative branch",
        )
        items = [body, left, brace]
        self.assertEqual(
            join_cases(items),
            [(pdf.Rect(30, 25, 190, 69), "formula", "f(x)=\n{\n" + body[2])],
        )
        for ambiguous in (
            items[1:],
            items + [left],
            items + [(pdf.Rect(35, 55, 50, 62), "caption", "label")],
        ):
            self.assertEqual(join_cases(ambiguous), ambiguous)

    def test_math_tail_inside_a_prose_box_uses_ink_not_a_phantom_glyph(self):
        from paperflow.parser import block_text, join_display_rows

        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text((25, 51), "The preceding prose must remain searchable.")
            page.insert_text((25, 68), "x =")
            page.draw_line((47, 63), (58, 57))
            page.insert_text((59, 68), "y + z")
            lines = [
                line for b in page.get_text("dict")["blocks"] for line in b["lines"]
            ]
            first, second, _ = lines
            prior = pdf.Rect(first["bbox"]) | pdf.Rect(second["bbox"])
            data = [{"bbox": tuple(prior), "lines": [first, second]}]
            lead = (prior, "paragraph", block_text([first, second]))
            formula = (pdf.Rect(58, 51, 100, 72), "formula", "y + z")
            parts = join_display_rows(page, [lead, formula], data)
            self.assertEqual([k for _, k, _ in parts], ["math_context", "formula"])
            self.assertEqual(parts[1][2], "x =\ny + z")
            self.assertEqual(parts[1][0].x0, 25)
            self.assertLess(parts[1][0].width, prior.width)
            unrelated = [
                lead,
                formula,
                (pdf.Rect(30, 58, 59, 72), "caption", "caption"),
            ]
            self.assertEqual(join_display_rows(page, unrelated, data), unrelated)

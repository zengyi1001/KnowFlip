import json
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

import pymupdf as pdf

from paperflow import Block, Paper
from paperflow.application import checked_generate
from paperflow.mobile import Layout, MobilePDF, simple_scripts, wrap, write
from paperflow.quality import VerificationError, validate_pdf
from paperflow.study import StudyOptions
from tools.evaluate_pdf import evaluate, pages, script_checks, source_script_line


def sample():
    with pdf.open() as doc:
        page = doc.new_page()
        x = write(page, 40, 60, "The peak was 10", 12)
        x = write(page, x, 55, "−20", 8)
        x = write(page, x, 60, " units for CO", 12)
        x = write(page, x, 63, "2", 8)
        write(page, x, 60, " gas.", 12)
        write(page, 40, 100, "Literal code x^(20) and call_(2).", 12)
        x = write(page, 40, 140, "Mixed x^(20) and H", 12)
        x = write(page, x, 143, "2", 8)
        write(page, x, 140, "O.", 12)
        doc.subset_fonts()
        return doc.tobytes()


def move_exponent(artifact):
    with pdf.open(stream=artifact.data) as doc:
        for ref in doc[0].get_contents():
            data = doc.xref_stream(ref)
            if b"/ActualText" in data:
                doc.update_stream(ref, b"q 1 0 0 1 0 -7 cm\n" + data + b"\nQ")
                return replace(artifact, data=doc.tobytes())
    raise AssertionError("Missing exponent")


class Scripts(unittest.TestCase):
    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "Poppler"
    )
    def test_label_script_diagnostic_is_separate_from_strict_grade(self):
        data = sample()
        _, outputs, report = checked_generate(data, options=StudyOptions(concise=True))
        flat = "The peak was 10−20 units for CO2 gas."
        labels = {
            "source_sha256": report["source_sha256"],
            "items": [{"action": "keep", "text": flat, "page": 1}],
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "source.pdf"
            src.write_bytes(data)
            read = root / "study.pdf"
            read.write_bytes(outputs["reading"].data)
            (root / "study.concise.pdf").write_bytes(outputs["concise"].data)
            checks = evaluate(src, read, report, labels=labels)
            self.assertEqual(checks["label_keep"]["failed"], [1])
            self.assertEqual(checks["label_keep"]["verified_scripts"], [1])
            self.assertFalse(checks["label_keep"]["needs_review"])
            # The copied marker alone cannot rescue a failed ink check.
            report["outputs"]["concise"]["script_runs"]["1"][0][1] += 15
            checks = evaluate(src, read, report, labels=labels)
            self.assertEqual(checks["label_keep"]["needs_review"], [1])

    def test_script_matching_requires_an_unambiguous_base_and_direction(self):
        def line(y=95, x=150, h=14):
            return ET.fromstring(
                f'<page><text left="90" top="100" width="60" height="20">Value</text>'
                f'<text left="{x}" top="{y}" width="10" height="{h}">2</text></page>'
            ).findall("text")

        self.assertEqual(source_script_line(line(), "Value2"), "Value^(2)")
        self.assertEqual(source_script_line(line(y=108), "Value2"), "Value_(2)")
        for spans in (line(y=103), line(x=185), line(h=20), line() * 2):
            self.assertIsNone(source_script_line(spans, "Value2"))

    def test_only_source_geometry_can_enable_scripts(self):
        for size in (11, 13, 15):
            edition, outputs, report = checked_generate(
                sample(), Layout(size, 1.4), options=StudyOptions(concise=True)
            )
            self.assertEqual(
                [b.has_scripts for b in edition.blocks], [True, False, False]
            )
            self.assertEqual(edition, Paper.from_json(edition.to_json()))
            legacy = json.loads(edition.to_json())
            for block in legacy["blocks"]:
                block.pop("has_scripts")
            self.assertFalse(
                any(b.has_scripts for b in Paper.from_json(json.dumps(legacy)).blocks)
            )
            for name, artifact in outputs.items():
                self.assertEqual(report["outputs"][name]["verified_scripts"], 2)
                with pdf.open(stream=artifact.data) as doc:
                    page = doc[0]
                    text = page.get_text()
                    self.assertIn("10^(−20)", text)
                    self.assertIn("CO_(2)", text)
                    visible = "".join(
                        chr(c[0]) for s in page.get_texttrace() for c in s["chars"]
                    )
                    self.assertIn("10−20", visible)
                    self.assertIn("CO2", visible)
                    self.assertIn("call_(2)", visible)
                    self.assertIn("H_(2)O", visible)

    def test_wrap_keeps_the_base_with_its_payload(self):
        for text, cluster in [
            ("填充量_(甲)，数值", "量_(甲)"),
            ("A" * 60 + "Γ_(12)", "Γ_(12)"),
            ("K" * 40 + "x^(−19)", "x^(−19)"),
            ("10^(−20)", "10^(−20)"),
        ]:
            lines = list(wrap(text, 13, False, 36, scripts=True))
            self.assertEqual("".join(lines), text)
            self.assertTrue(any(cluster in line for line in lines))
        self.assertEqual(
            list(wrap("10^(−20)", 13, False, 32, scripts=True)), ["10^(−20)"]
        )

    def test_caption_footnote_after_space_survives_line_wrap(self):
        text = "Table 1. Exceptions ^(†) appear in bold."
        self.assertTrue(simple_scripts(Block("a", "caption", text, has_scripts=True)))
        self.assertFalse(simple_scripts(Block("a", "caption", text)))
        self.assertFalse(
            simple_scripts(Block("a", "paragraph", text, has_scripts=True))
        )
        for width in range(30, 150):
            lines = list(wrap(text, 13, False, width, scripts=True))
            self.assertEqual("".join("".join(lines).split()), "".join(text.split()))

    def test_an_unbalanced_payload_never_styles_only_a_prefix(self):
        with pdf.open() as doc:
            page = doc.new_page()
            x = write(page, 40, 70, "The value x", 12)
            x = write(page, x, 65, "a)b", 8)
            write(page, x, 70, " remains.", 12)
            edition, _, report = checked_generate(doc.tobytes())
        self.assertFalse(edition.blocks[0].has_scripts)
        self.assertEqual(report["outputs"]["reading"]["verified_scripts"], 0)

    def test_ambiguous_scripts_remain_explicit(self):
        for text in (
            "x^(a_(1))",
            "x_(i)^(t)",
            "^(2)",
            "x ^(2)",
            "x_(a b)",
            "x_(abcdefghijklmn)",
        ):
            self.assertFalse(
                simple_scripts(Block("p", "paragraph", text, has_scripts=True))
            )

    def test_missing_script_trace_cannot_disable_validation(self):
        data = sample()
        edition, _, report = checked_generate(data)
        renderer = MobilePDF(data)
        artifact = renderer.render(edition)
        renderer.trace[0].scripts.clear()
        with self.assertRaisesRegex(VerificationError, "上下标"):
            validate_pdf(
                "reading", artifact, report, trace=renderer.trace, paper=edition
            )

    def test_correct_copy_text_cannot_hide_a_displaced_exponent(self):
        data = sample()
        edition, _, report = checked_generate(data)
        renderer = MobilePDF(data)
        damaged = move_exponent(renderer.render(edition))
        with pdf.open(stream=damaged.data) as doc:
            self.assertIn("^(−20)", doc[0].get_text())
        with self.assertRaisesRegex(VerificationError, "上下标"):
            validate_pdf(
                "reading", damaged, report, trace=renderer.trace, paper=edition
            )

    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "Poppler"
    )
    def test_poppler_checks_copy_and_physical_glyphs_independently(self):
        _, outputs, report = checked_generate(sample())
        info = report["outputs"]["reading"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "paper.pdf"
            original = outputs["reading"]
            path.write_bytes(original.data)
            raw = pages(path)
            self.assertTrue(all(ok for _, ok in script_checks(path, info, raw)))
            missing = [raw[0].replace("^(−20)", "−20")]
            self.assertFalse(dict(script_checks(path, info, missing))["1/1"])
            path.write_bytes(move_exponent(original).data)
            self.assertFalse(dict(script_checks(path, info, pages(path)))["1/1"])

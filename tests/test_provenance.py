import json
import shutil
import tempfile
import unittest
from pathlib import Path

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.provenance import trace_quote
from paperflow.sample import example
from paperflow.study import StudyOptions
from tools.entailment_probe import neighbors
from tools.evaluate_pdf import evaluate, traced_match


class TraceTests(unittest.TestCase):
    def test_quote_preserves_lexical_break_and_multiple_joins(self):
        quote = "A double-\nblind experi-\nment checks calibra-\ntion."
        sentence = "A double-blind experiment checks calibration."
        trace = trace_quote("Title.\n" + quote, "Title. " + sentence, sentence)
        self.assertEqual(
            trace, {"quote": quote, "joins": [quote.index("-\nm"), quote.index("-\nt")]}
        )
        row = {"text": sentence, "line_break_trace": trace}
        self.assertTrue(traced_match(row, "Title.\n" + quote.replace("\n", " \r\n  ")))
        for page in (
            quote.replace("-\nm", "-m"),
            sentence,
            quote.replace("blind", "open"),
            quote.replace("-\nt", "−\nt"),
        ):
            self.assertFalse(traced_match(row, page))
        for joins in (
            [],
            [True],
            [1.0],
            [1],
            trace["joins"] * 2,
            trace["joins"][::-1],
            trace["joins"][:1],
            [quote.index("-"), *trace["joins"]],
        ):
            self.assertFalse(
                traced_match(
                    dict(row, line_break_trace=dict(trace, joins=joins)), quote
                )
            )

    def test_no_unexplained_alignment_or_ambiguous_excerpt(self):
        self.assertIsNone(trace_quote("pre-test", "pretest", "pretest"))
        self.assertIsNone(trace_quote("pre-\ntest", "pretests", "pretest"))
        self.assertIsNone(
            trace_quote("pre-\ntest pretest", "pretest pretest", "pretest")
        )
        self.assertFalse(traced_match({"text": "pretest"}, "pre-\ntest"))
        self.assertFalse(
            traced_match({"text": "pretest", "line_break_trace": None}, "pretest")
        )

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_pdf_quote_is_checked_against_physical_source(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text(
                (54, 80),
                "We find that the inter-\nvention reduces the mean error by sixteen percent.",
                fontsize=12,
            )
            data = doc.tobytes()
        _, outputs, report = checked_generate(
            data, options=StudyOptions(summaries=True)
        )
        (row,) = report["study"]["evidence"]
        self.assertIn("inter-\nvention", row["line_break_trace"]["quote"])
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "original.pdf"
            reading = Path(directory) / "reading.pdf"
            source.write_bytes(data)
            reading.write_bytes(outputs["reading"].data)
            result = evaluate(source, reading, report)
            self.assertTrue(result["source_evidence"]["failed"])
            self.assertEqual(
                result["source_evidence_trace"], {"total": 1, "failed": [], "traced": 1}
            )
            strict = result["source_evidence"]
            self.assertEqual(strict["verified_line_breaks"], strict["failed"])
            self.assertEqual(strict["needs_review"], [])
            row["line_break_trace"]["joins"] = [0]
            changed = evaluate(source, reading, report)
            self.assertTrue(changed["source_evidence_trace"]["failed"])
            altered = changed["source_evidence"]
            self.assertEqual(altered["line_break_matches"], strict["failed"])
            self.assertEqual(altered["verified_line_breaks"], [])
            self.assertEqual(altered["needs_review"], strict["failed"])
            del row["line_break_trace"]
            missing = evaluate(source, reading, report)["source_evidence"]
            self.assertEqual(missing["needs_review"], strict["failed"])


class OfflineExperimentTests(unittest.TestCase):
    def test_local_probe_rejects_other_sources_and_rewrites(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paper, _, report = checked_generate(
                example(), options=StudyOptions(concise=True, summaries=True)
            )
            (root / "reading.json").write_text(paper.to_json(), encoding="utf-8")
            for values in ({"source_sha256": "0" * 64}, {"rewritten": True}):
                (root / "study.quality.json").write_text(
                    json.dumps({**report, **values}), encoding="utf-8"
                )
                with self.assertRaisesRegex(ValueError, "matching source hash"):
                    list(neighbors(root))

"""Regression cases found by checking delivered files with a second PDF engine."""

import shutil
import tempfile
import unittest
from pathlib import Path

import pymupdf as pdf

from paperflow import Block, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import wrap
from paperflow.parser import page_items
from paperflow.reading import ReadingEdition
from paperflow.sample import example
from paperflow.study import StudyOptions, study, vocabulary
from tools.evaluate_pdf import cut_character_recall, evaluate


def document(*rows):
    return Paper(
        "Research",
        tuple(
            Block(
                str(i),
                "paragraph",
                text,
                (str(i),),
                SourceAnchor(1, (15, i * 50, 300, i * 50 + 25)),
            )
            for i, text in enumerate(rows)
        ),
    )


class EvaluationTest(unittest.TestCase):
    def test_cut_recall_requires_both_editions_and_weights_by_length(self):
        decisions = {
            (1, "short"): (1, "cut"),
            (1, "longersentence."): (2, "cut"),
            (1, "untouched"): (3, "keep"),
        }
        checks = {
            k: {"failed": []}
            for k in ("label_source_unique", "label_reading_unique", "label_cut")
        }
        for check in checks.values():
            check["failed"] = [2]
            self.assertEqual(
                cut_character_recall(decisions, checks),
                {"matched": 5, "total": 20, "percent": 25.0},
            )
            check["failed"] = []
        self.assertIsNone(cut_character_recall({}, checks)["percent"])
        self.assertIsNone(cut_character_recall(decisions, {}))

    def test_card_blank_stays_together(self):
        lines = list(wrap("text ______ answer", 16, False, 75))
        self.assertTrue(any("______" in line for line in lines), lines)

    def test_wide_diagram_keeps_top_label(self):
        with pdf.open() as d:
            page = d.new_page()
            page.insert_text(
                (50, 60),
                "Body text for a diagram with a short label above it.",
                fontsize=12,
            )
            page.insert_text((200, 96), "A-Loop", fontsize=7)
            page.draw_rect((90, 100, 500, 250))
            items = page_items(page)
            self.assertEqual(
                [kind for _, kind, t in items if "A-Loop" in t], ["figure"]
            )
            self.assertTrue(
                any("Body text" in t and kind == "paragraph" for _, kind, t in items)
            )

    def test_discretionary_and_lexical_hyphens(self):
        result = ReadingEdition().process(
            document(
                "Calibration yields con\xad\nsistent observations.",
                "The double-\nblind study used two sites.",
            )
        )
        self.assertIn("consistent", result.blocks[0].text)
        self.assertIn("double-blind", result.blocks[1].text)

    def test_distinct_definitions_beat_repeated_transitions(self):
        papers = document(
            "• Reliability addresses the consistency of repeated measurements.",
            "• Validity addresses whether the measurements capture their intended construct.",
            *[
                f"The laboratory therefore needs another calibration procedure in phase {i}."
                for i in range(9)
            ],
        )
        full, _, cards = study(papers, StudyOptions(summaries=True, flashcards=True))
        notes = [b.text for b in full.blocks if b.kind == "summary"]
        self.assertEqual(len(notes), 2)
        self.assertIn("Reliability", notes[0])
        self.assertIn("Validity", notes[1])
        self.assertTrue(cards)
        self.assertNotIn("needs", {c.answer.lower() for c in cards})

    def test_repetition_does_not_imply_redundancy(self):
        text = "Vapor pressure determines the condensation threshold."
        paper = document(
            "We find a sharp transition. "
            + text
            + " For example, the next passage repeats this explanation.",
            *[
                "The pressure threshold and condensation mechanism are measured in the vapor."
                for _ in range(8)
            ],
        )
        _, short, _ = study(paper, StudyOptions(concise=True))
        self.assertIn(text, short.to_json())
        self.assertNotIn("the next passage", short.to_json())

    def test_technical_gloss_and_stem_ambiguity(self):
        self.assertFalse(list(vocabulary("called calling")))
        self.assertIn(
            ("instrumentation", "instrumentation", "插桩、运行监测"),
            list(vocabulary("compiler instrumentation", technical=True)),
        )
        self.assertNotIn("插桩", str(list(vocabulary("musical instrumentation"))))

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_reads_delivery_and_detects_wrong_evidence(self):
        data = example()
        _, outputs, report = checked_generate(
            data, options=StudyOptions(True, True, True, True)
        )
        with tempfile.TemporaryDirectory() as name:
            source = Path(name) / "original.pdf"
            reading = Path(name) / "reading.pdf"
            source.write_bytes(data)
            for key, artifact in outputs.items():
                file = (
                    reading if key == "reading" else reading.with_suffix(f".{key}.pdf")
                )
                file.write_bytes(artifact.data)
            results = evaluate(source, reading, report)
            self.assertGreater(results["summary_notes"]["total"], 0)
            self.assertGreater(results["card_qa"]["total"], 0)
            self.assertFalse(any(r["failed"] for r in results.values()), results)
            report["study"]["evidence"][0]["text"] = "An invented conclusion."
            again = evaluate(source, reading, report)
            self.assertTrue(again["source_evidence"]["failed"])
            self.assertTrue(again["summary_notes"]["failed"])

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_editorial_labels_are_source_bound_and_missing_cuts_are_visible(self):
        data = example()
        _, outputs, report = checked_generate(data, options=StudyOptions(concise=True))
        self.assertEqual(
            [row["text"] for row in report["study"]["removed"]], ["下面进入下一节。"]
        )
        kept = {
            "page": 1,
            "action": "keep",
            "text": "气体受到压缩后，部分冷却并坍缩，孕育出高温、明亮的年轻恒星。",
        }
        removed = {
            "page": 1,
            "action": "cut",
            "text": "下面进入下一节。",
        }
        labels = {"source_sha256": report["source_sha256"], "items": [kept, removed]}
        with tempfile.TemporaryDirectory() as name:
            source = Path(name) / "source.pdf"
            reading = Path(name) / "study.pdf"
            source.write_bytes(data)
            reading.write_bytes(outputs["reading"].data)
            reading.with_suffix(".concise.pdf").write_bytes(outputs["concise"].data)

            def score(rows):
                return evaluate(
                    source, reading, report, labels={**labels, "items": rows}
                )

            success = score([kept, removed])
            self.assertFalse(any(r["failed"] for r in success.values()), success)
            failures = score([dict(kept, action="cut"), dict(removed, action="keep")])
            self.assertEqual(success["label_cut"]["characters"]["percent"], 100)
            self.assertEqual(failures["label_cut"]["characters"]["matched"], 0)
            self.assertEqual(failures["label_cut"]["failed"], [1])
            self.assertEqual(failures["label_keep"]["failed"], [2])
            self.assertTrue(score([kept])["label_cut_coverage"]["failed"])

            def reviewed(*items):
                return evaluate(
                    source,
                    reading,
                    report,
                    labels={**labels, "items": [kept]},
                    review={**labels, "items": list(items)},
                )

            compared = reviewed(kept, removed)
            self.assertEqual(
                compared["review_agreement"], {"total": 1, "failed": [], "overlap": [1]}
            )
            self.assertEqual(compared["review_keep"]["total"], 0)
            self.assertEqual(compared["review_cut"], {"total": 1, "failed": []})
            self.assertTrue(compared["label_cut_coverage"]["failed"])
            self.assertEqual(compared["label_keep"], success["label_keep"])
            conflict = reviewed(dict(kept, action="cut"), dict(removed, action="keep"))
            self.assertEqual(conflict["review_agreement"]["failed"], [1])
            self.assertEqual(conflict["review_cut"]["total"], 0)
            self.assertEqual(conflict["review_keep"]["failed"], [2])
            self.assertEqual(
                reviewed(dict(removed, text="不存在的原句。"))["review_cut"]["failed"],
                [1],
            )
            with self.assertRaisesRegex(ValueError, "requires frozen"):
                evaluate(source, reading, report, review=labels)
            with self.assertRaisesRegex(ValueError, "do not match"):
                evaluate(
                    source,
                    reading,
                    report,
                    labels=labels,
                    review={**labels, "source_sha256": "0" * 64},
                )

            self.assertTrue(
                score([dict(kept, text="不存在的原句。")])["label_source_unique"][
                    "failed"
                ]
            )
            with self.assertRaisesRegex(ValueError, "Duplicate label"):
                score([kept, kept])
            with self.assertRaisesRegex(ValueError, "do not match"):
                evaluate(
                    source,
                    reading,
                    report,
                    labels={**labels, "source_sha256": "0" * 64},
                )

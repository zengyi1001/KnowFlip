import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import Layout, display_groups
from paperflow.profile import Profile
from paperflow.quality import VerificationError
from paperflow.reading import ReadingEdition, paragraphs
from paperflow.study import Plan, StudyOptions, split, study
from tools.evaluate_pdf import evaluate, vocabulary_checks

OPTIONS = StudyOptions(vocabulary=True)
PROFILE = Profile(words="custom", glossary="GPU=显卡\nscheduler=调度器\n内存=存储空间")


def example():
    with pdf.open() as doc:
        for line in (
            "The proof shows that these GPU bindings carry no",
            "code and can be removed by the scheduler.",
        ):
            doc.new_page().insert_text((36, 100), line, fontsize=11)
        return doc.tobytes()


def annotate(*rows):
    blocks = tuple(
        Block(str(i), kind, text, (str(i),), SourceAnchor(page, (0, 0, 50, 50)))
        for i, (page, kind, text) in enumerate(rows)
    )
    plan = Plan()
    edition, short, cards = study(
        Paper("Test", blocks), OPTIONS, plan=plan, profile=PROFILE
    )
    assert short.blocks == blocks and not cards
    assert tuple(b for b in edition.blocks if b.kind != "vocabulary") == blocks
    return edition.blocks, plan.terms


class VocabularyFlow(unittest.TestCase):
    def test_technical_abbreviations_keep_their_objects_before_notes(self):
        for pair in (
            "conv. filters",
            "eq. (4.3)",
            "Figs. 2 and 3",
            "Ref. [7]",
            "Sect. 2",
        ):
            line = "We discuss " + pair + " in detail."
            self.assertEqual(list(split(line)), [line])
            self.assertEqual(list(paragraphs(line, limit=5)), [line])
        self.assertEqual(
            len(list(split("We measured time in sec. Another trial followed."))), 2
        )
        text = (
            "Our GPU "
            + "assesses " * 38
            + "conv. filter sizes. The analysis continues."
        )
        paper = Paper(
            "Test",
            (Block("1", "paragraph", text, ("1",), SourceAnchor(1, (0, 0, 100, 100))),),
        )
        original = ReadingEdition().process(paper)
        annotated, _, _ = study(original, OPTIONS, profile=PROFILE)
        self.assertTrue(annotated.blocks[0].text.endswith("filter sizes."))
        self.assertEqual(annotated.blocks[1].kind, "vocabulary")

    def test_continuation_links_and_independent_switch(self):
        data = example()
        for originals in (True, False):
            layout = Layout(originals=originals)
            edition, outputs, report = checked_generate(
                data, layout, options=OPTIONS, profile=PROFILE
            )
            plain, _, _ = checked_generate(data, layout)
            self.assertEqual(edition.blocks[:2], plain.blocks)
            a, b = report["study"]["terms"]
            self.assertEqual((a["page"], a["display_page"], b["page"]), (1, 2, 2))
            self.assertEqual(a["after_id"], b["id"])
            self.assertEqual(edition.blocks[2].anchor, plain.blocks[0].anchor)
            self.assertIn("原文第 1 页", edition.blocks[2].text)
            meta = report["outputs"]["reading"]
            with pdf.open(stream=outputs["reading"].data) as doc:
                links = [
                    link["page"] - len(meta["origins"]) + 1
                    for p in range(len(meta["origins"]))
                    for link in doc[p].get_links()
                    if link["from"].y0 < 494
                ]
                self.assertEqual(links, [1, 2] if originals else [])
                self.assertIn("GPU", doc[a["reading_page"] - 1].get_text())
                self.assertIn("显卡", doc[a["note_page"] - 1].get_text())

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_finished_pdf_annotation_audit(self):
        data = example()
        _, outputs, report = checked_generate(data, options=OPTIONS, profile=PROFILE)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            reading = Path(folder) / "study.pdf"
            source.write_bytes(data)
            reading.write_bytes(outputs["reading"].data)
            checks = evaluate(source, reading, report)
            for key in ("source_terms", "vocabulary_notes"):
                self.assertEqual(checks[key]["total"], 2)
                self.assertFalse(checks[key]["failed"])
            report["study"]["terms"][0]["page"] = 2
            altered = evaluate(source, reading, report)
            self.assertTrue(altered["vocabulary_notes"]["failed"])
            self.assertTrue(altered["source_terms"]["failed"])
            report["study"]["terms"] = []
            self.assertTrue(
                evaluate(source, reading, report)["vocabulary_count"]["failed"]
            )

    def test_formula_and_chinese_continuation(self):
        blocks, terms = annotate(
            (1, "paragraph", "The GPU throughput is given by"),
            (1, "formula", "x = y + z"),
            (1, "paragraph", "where y is the scheduler delay."),
            (1, "paragraph", "内存占用随"),
            (1, "folio", "1"),
            (2, "paragraph", "输入的长度而变化。"),
        )
        self.assertEqual(
            [b.id for b in blocks],
            ["0", "1", "2", "0.words", "2.words", "3", "4", "5", "3.words"],
        )
        self.assertEqual([t["word"] for t in terms], ["GPU", "scheduler", "内存"])
        self.assertNotIn("原文第", blocks[3].text)
        self.assertIn("原文第 1 页", blocks[-1].text)

    def test_diagram_caption_and_equation_continuations(self):
        blocks, _ = annotate(
            (1, "paragraph", "GPU tasks are mapped to"),
            (2, "paragraph", "the following graph:"),
            (2, "figure", "A → B"),
            (2, "caption", "Figure 1. Mapping."),
            (2, "paragraph", "The scheduler cost is"),
            (2, "formula", "x = a + f"),
            (2, "paragraph", "_(1)(b)."),
        )
        self.assertEqual(
            [b.id for b in blocks],
            ["0", "1", "2", "3", "0.words", "4", "5", "6", "4.words"],
        )

    def test_boundaries(self):
        for left, kind, right in [
            ("Use a GPU.", "paragraph", "a new sentence"),
            ("Use a GPU", "heading", "Methods"),
            ("Use a GPU", "paragraph", "1Data from our lab"),
            ("Use a GPU", "paragraph", "References"),
            ("Use a GPU", "figure", "plot"),
        ]:
            blocks, _ = annotate((1, "paragraph", left), (2, kind, right))
            self.assertEqual(blocks[1].kind, "vocabulary")
        blocks, _ = annotate((1, "paragraph", "Use a GPU"), (3, "paragraph", "here."))
        self.assertEqual(blocks[1].kind, "vocabulary")

    def test_delayed_annotation_does_not_split_fallback_box(self):
        blocks, _ = annotate(
            (1, "paragraph", "The GPU runs"),
            (2, "paragraph", "in parallel."),
            (2, "paragraph", "Unsupported glyph \U0001faf6."),
        )
        parts = [*blocks[:-1], replace(blocks[-1], source_ids=blocks[1].source_ids)]
        groups = [list(run) for _, run in display_groups(parts, lambda b: b.source_ids)]
        self.assertEqual(groups, [parts[:1], parts[1:]])

    def test_misplaced_or_modified_notes_are_rejected(self):
        def altered(*args, **kw):
            edition, short, cards = study(*args, **kw)
            a, b, n, m = edition.blocks
            return replace(edition, blocks=(a, n, b, m)), short, cards

        with (
            patch("paperflow.application.study", side_effect=altered),
            self.assertRaisesRegex(VerificationError, "词注"),
        ):
            checked_generate(example(), options=OPTIONS, profile=PROFILE)

    def test_poppler_excludes_vocabulary_from_evidence(self):
        terms = [
            {
                "id": "a",
                "page": 1,
                "display_page": 2,
                "word": "GPU",
                "meaning": "显卡",
                "note_page": 2,
            }
        ]
        printed = "生词·原文第1页·GPU显卡"
        output = ["GPU", "code" + printed]
        for note, ok in [
            (printed, True),
            (printed * 2, False),
            ("", False),
            (printed[:-1], False),
        ]:
            body = {1: "GPU", 2: "code" + note}
            self.assertEqual(list(vocabulary_checks(terms, body, output)), [("a", ok)])
            if ok:
                self.assertEqual(body, {1: "GPU", 2: "code"})
        for changes in (
            {"page": 2},
            {"note_page": 1},
            {"display_page": 1},
            {"meaning": "内存"},
        ):
            changed = [{**terms[0], **changes}]
            self.assertEqual(
                list(vocabulary_checks(changed, {2: printed}, output)), [("a", False)]
            )

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_editorial import FOCUS, OPTIONS, cuts, render, source

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, abridge, study
from tools.evaluate_pdf import evaluate

A = "The forest also borders the northern estuary."
B = "The river winds past the old village."
JOINED = "The forest also borders the northern estuary, and the river winds past the old village."
COPY = f"{A} {B}"
MARKED = "In short, the forest also borders the northern estuary. " + B
HEAD = "The region includes several different climate zones."
TAIL = "Travel times fell by 10% during the survey."
LONG = "The historic ferry route passes through a forest of mature pine trees."


class ParagraphTests(unittest.TestCase):
    def test_exact_marked_and_expanded(self):
        for prior, repeat in [(COPY, COPY), (COPY, MARKED), (JOINED, COPY)]:
            for options in [OPTIONS, StudyOptions(True, True, True, True)]:
                with self.subTest(prior=prior, repeat=repeat, options=options):
                    plan = Plan()
                    _, short, _ = study(
                        source(HEAD, prior, repeat, TAIL),
                        options,
                        plan=plan,
                        profile=FOCUS,
                    )
                    self.assertEqual(plan.removed, {"2:1", "2:2"})
                    self.assertEqual(
                        [b.text for b in short.blocks], [HEAD, prior, TAIL]
                    )
                    self.assertEqual(plan.cut_support["2:1"], ("1:1",))
                    self.assertEqual(
                        plan.cut_support["2:2"], ("1:1" if prior == JOINED else "1:2",)
                    )
                    self.assertTrue(set(plan.cut_support["2:2"]) <= plan.reserved)

    def test_retention_vetoes_and_budget(self):
        # A four-sentence chapter can lose at most two sentences.
        triple = COPY + " " + LONG
        combined = JOINED[:-1] + ", and " + LONG[0].lower() + LONG[1:]
        plan = Plan()
        study(source(combined, triple), OPTIONS, plan=plan, profile=FOCUS)
        self.assertEqual(plan.paragraphs, [("1:1", "1:2", "1:3")])
        self.assertFalse(plan.removed)
        self.assertFalse(
            cuts(HEAD, COPY, COPY, TAIL, supported=lambda s: s.uid != "1:1")
        )
        self.assertFalse(
            cuts(HEAD, COPY, COPY, TAIL, supported=lambda s: s.uid != "2:2")
        )
        self.assertFalse(cuts(HEAD, COPY, COPY, "We compare both of these cases."))
        self.assertFalse(cuts(HEAD, COPY, COPY, "下文将对两者进一步分析。"))
        self.assertFalse(
            cuts(HEAD, COPY, COPY, "We investigate this relationship further.")
        )
        for profile in [
            Profile(),
            replace(FOCUS, keep=("2:1",)),
            replace(FOCUS, keep=("2:2",)),
        ]:
            plan = Plan()
            study(source(HEAD, COPY, COPY, TAIL), OPTIONS, plan=plan, profile=profile)
            self.assertFalse(plan.removed)

    def test_original_box_split_and_changed_qualifier(self):
        p = source(HEAD, COPY, A, B, TAIL)
        first, second = p.blocks[2:4]
        second = replace(second, source_ids=first.source_ids, anchor=first.anchor)
        for text, expected in [
            (B, {"2:1", "3:1"}),
            (B[:-1] + " only in winter.", set()),
        ]:
            plan = Plan()
            paper = replace(
                p, blocks=(*p.blocks[:3], replace(second, text=text), p.blocks[4])
            )
            study(paper, OPTIONS, plan=plan, profile=FOCUS)
            self.assertEqual(plan.removed, expected)

    def test_partial_overlap_does_not_strip_a_sentence(self):
        for changed in [
            B.replace("village", "market"),
            B[:-1] + " in 2022.",
            "Only in summer.",
            "Wait.",
            "The river does not cross the village.",
        ]:
            self.assertFalse(cuts(HEAD, LONG + " " + B, LONG + " " + changed, TAIL))
        self.assertFalse(cuts(HEAD, LONG + " " + B, B + " " + LONG, TAIL))
        self.assertFalse(cuts(HEAD, COPY, "#New setting", COPY, TAIL))
        self.assertFalse(cuts(HEAD, COPY, COPY + " " + TAIL, TAIL))
        self.assertFalse(cuts(HEAD, COPY.replace("river", "river only"), COPY, TAIL))

    def test_reference_to_two_sentences_and_cross_page_boundaries(self):
        self.assertFalse(
            cuts(HEAD, LONG, A, LONG, B, "We contrast the former with the latter.")
        )
        self.assertEqual(
            cuts(HEAD, LONG, A, LONG, B, "Both syntax and semantics are presented."),
            {"3:1"},
        )
        # A top-level chapter with a nested subsection on the second page.
        for boundary, expected in [("#1.1 Climate", set()), (A, {"4:1"})]:
            p = source("#1. Region", LONG, boundary, B, LONG, TAIL)
            rows = tuple(
                replace(b, anchor=replace(b.anchor, page=2)) if i >= 2 else b
                for i, b in enumerate(p.blocks)
            )
            plan = Plan()
            study(replace(p, blocks=rows), OPTIONS, plan=plan, profile=FOCUS)
            self.assertEqual(plan.removed, expected)

    def test_faulty_links_and_partial_deletion_restore_before_publication(self):
        for kind in ("wrong", "partial", "future"):

            def bad(*args, kind=kind, **kwargs):
                edition, short, extra = study(*args, **kwargs)
                plan = kwargs["plan"]
                a, b = sorted(plan.removed)
                if kind == "partial":
                    plan.removed.remove(b)
                    short = abridge(args[0], plan.removed)
                else:
                    plan.cut_support[a] = (
                        plan.cut_support[b] if kind == "wrong" else ("p1-4.1:1",)
                    )
                plan.paragraphs.clear()
                return edition, short, extra

            with patch("paperflow.application.study", side_effect=bad):
                _, _, report = checked_generate(
                    render(HEAD, COPY, MARKED, TAIL), options=OPTIONS, profile=FOCUS
                )
            self.assertFalse(report["study"]["removed"])
            self.assertIn("fallback", [i["code"] for i in report["issues"]])

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_occurrences_support_and_restore(self):
        for prior, repeat in [(COPY, COPY), (COPY, MARKED), (JOINED, COPY)]:
            data = render(HEAD, prior, repeat, TAIL)
            _, outputs, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
            first, second = report["study"]["removed"]
            self.assertEqual(first["paragraph"], second["paragraph"])
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                src = root / "paper.pdf"
                src.write_bytes(data)
                read = root / "study.pdf"
                read.write_bytes(outputs["reading"].data)
                (root / "study.concise.pdf").write_bytes(outputs["concise"].data)
                checks = evaluate(src, read, report)
                self.assertFalse({k: v for k, v in checks.items() if v["failed"]})
                _, outputs, restored = checked_generate(
                    data, options=OPTIONS, profile=replace(FOCUS, keep=(second["id"],))
                )
                self.assertFalse(restored["study"]["removed"])
                (root / "study.concise.pdf").write_bytes(outputs["concise"].data)
                read.write_bytes(outputs["reading"].data)
                checks = evaluate(src, read, restored)
                self.assertFalse({k: v for k, v in checks.items() if v["failed"]})

    def test_nonadjacent_repeat_is_atomic_even_after_a_background_paragraph(self):
        prior = LONG + " " + B
        self.assertEqual(cuts(HEAD, prior, A, prior, TAIL), {"3:1", "3:2"})
        for changed in (
            B.replace("old", "new"),
            B[:-1] + " only in winter.",
            "The river never reaches the village.",
        ):
            self.assertFalse(cuts(HEAD, prior, A, LONG + " " + changed, TAIL))
        for intervening in (
            TAIL,
            "This relationship depends on the location.",
            "#2. Another setting",
        ):
            self.assertFalse(cuts(HEAD, prior, intervening, prior, TAIL))
        plan = Plan()
        study(
            source(HEAD, prior, A, prior, TAIL),
            OPTIONS,
            plan=plan,
            profile=replace(FOCUS, keep=("3:2",)),
        )
        self.assertFalse(plan.removed)

    def test_nonadjacent_copy_restores_both_original_sentences(self):
        prior = LONG + " " + B
        raw = render(HEAD, prior, A, prior, TAIL)
        _, _, report = checked_generate(raw, options=OPTIONS, profile=FOCUS)
        removed = report["study"]["removed"]
        self.assertEqual([r["text"] for r in removed], [LONG, B])
        self.assertEqual(len({r["paragraph"] for r in removed}), 1)
        _, _, restored = checked_generate(
            raw, options=OPTIONS, profile=replace(FOCUS, keep=(removed[0]["id"],))
        )
        self.assertFalse(restored["study"]["removed"])

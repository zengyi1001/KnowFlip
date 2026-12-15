import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import LATIN, MobilePDF, wrap, write
from paperflow.profile import Profile
from paperflow.quality import VerificationError, validate_pdf
from paperflow.reading import ReadingEdition
from paperflow.study import Plan, StudyOptions, study
from tools.compare_compression import measure
from tools.evaluate_pdf import evaluate

FOCUS = Profile(compression="focus")
OPTIONS = StudyOptions(concise=True)


def source(*rows):
    return Paper(
        "Article",
        tuple(
            Block(
                str(i),
                "heading" if row.startswith("#") else "paragraph",
                row.removeprefix("#"),
                (str(i),),
                SourceAnchor(1, (36, 50 + i * 25, 520, 62 + i * 25)),
            )
            for i, row in enumerate(rows)
        ),
    )


def render(*rows):
    with pdf.open() as doc:
        page = doc.new_page(width=660, height=720)
        for i, row in enumerate(rows):
            write(
                page,
                36,
                50 + 30 * i,
                row.removeprefix("#"),
                17 if row.startswith("#") else 11,
            )
        doc.subset_fonts()
        return doc.tobytes()


def cuts(*rows, **kwargs):
    plan = Plan()
    study(source(*rows), OPTIONS, profile=FOCUS, plan=plan, **kwargs)
    return plan.removed


class EditorialTests(unittest.TestCase):
    def test_candidate_inventory_distinguishes_protection_from_page_savings(self):
        data = render(
            "#1. Sediment transport",
            "This chapter outlines sediment transport.",
            "A gravel bed separates the estuary from the upper catchment.",
            "We monitored three sites for eight years.",
            "For example, grain size fell sharply downstream.",
            "The difference disappeared during winter.",
            "This section reviews sediment transport under extreme pressure.",
        )
        trials = measure(data)["trials"]
        focus = trials["focus"]
        counts = focus["sentence_counts"]
        self.assertEqual(counts["candidates"], 1)
        self.assertEqual(counts["protected"], 5)
        self.assertEqual(counts["candidates_retained"], 0)
        self.assertEqual(focus["deleted_sentences"], 1)
        self.assertEqual(focus["page_delta"], 0)
        self.assertEqual(trials["safe"]["sentence_counts"]["candidates"], 0)
        self.assertEqual(trials["focus_fold"]["sentence_counts"], counts)

    def test_recap_requires_both_clauses_in_author_order(self):
        left = "The western road crosses a small stream."
        right = "The eastern road borders the ancient forest."
        recap = "In other words, the western road crosses a small stream, and the eastern road borders the ancient forest."
        tail = "Our measurements show a seasonal effect."
        combined = f"{left} {right} {recap}"
        for options in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = Plan()
            study(source(combined, tail), options, profile=FOCUS, plan=plan)
            self.assertEqual(plan.removed, {"0:3"})
            self.assertEqual(plan.cut_support["0:3"], ("0:1", "0:2"))
            self.assertTrue({"0:1", "0:2"} <= plan.reserved)
        for rows in (
            (right, left, recap),
            (left, right, recap.replace("forest", "estuary")),
            (left, right, recap.replace(", and ", ", or ")),
            (left, "A footpath.", right, recap),
        ):
            self.assertFalse(cuts(" ".join(rows), tail))
        self.assertFalse(cuts(combined, tail, supported=lambda s: s.text != left))
        self.assertFalse(cuts(combined, "The same routes are closed in winter."))

    def test_missing_recap_clause_triggers_automatic_restoration(self):
        text = "东部沿海分布着大片盐沼地。北侧林地紧邻古老河床遗迹。"
        recap = "换言之，东部沿海分布着大片盐沼地，北侧林地紧邻古老河床遗迹。"
        data = render(text + recap, "我们调查了沿岸的自然植被。")

        def broken(*args, **kwargs):
            result = study(*args, **kwargs)
            plan = kwargs["plan"]
            (uid,) = plan.removed
            plan.cut_support[uid] = plan.cut_support[uid][:1]
            return result

        with patch("paperflow.application.study", side_effect=broken):
            _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertTrue(report["study"]["restored"])
        self.assertFalse(report["study"]["removed"])

    def test_checked_chapter_opening_and_manual_restore(self):
        for title, intro, fact in (
            (
                "Ocean currents",
                "This section describes the ocean currents.",
                "We find that the maximum speed dropped by 15%.",
            ),
            ("遗址分布", "本章将简要介绍遗址分布。", "调查人员在东岸发现了三处旧址。"),
        ):
            with self.subTest(title=title):
                data = render(
                    "#1. " + title,
                    intro,
                    fact,
                    "The survey covered the entire coastal region.",
                )
                _, o, r = checked_generate(data, options=OPTIONS, profile=FOCUS)
                (row,) = r["study"]["removed"]
                self.assertEqual(row["text"], intro)
                self.assertIn(title, row["support"][0]["text"])
                with pdf.open(stream=o["concise"].data) as doc:
                    text = " ".join(doc[0].get_text().split())
                    self.assertIn(fact, text)
                    self.assertNotIn(intro, text)
                for profile in (Profile(), replace(FOCUS, keep=(row["id"],))):
                    _, _, report = checked_generate(
                        data, options=OPTIONS, profile=profile
                    )
                    self.assertFalse(report["study"]["removed"])

    def test_every_topic_needs_a_heading_and_order(self):
        intro = "This chapter provides an overview of rainfall and runoff."

        def attempt(left, right):
            return cuts(
                "#1. Climate",
                intro,
                "The observations cover a full season.",
                left,
                "We show that the pattern persists.",
                right,
                "The effect is limited to valleys.",
            )

        self.assertEqual(attempt("#1.1 Rainfall", "#1.2 Runoff"), {"1:1"})
        self.assertFalse(attempt("#1.1 Rainfall", "#1.2 Evaporation"))
        self.assertFalse(attempt("#1.1 Runoff", "#1.2 Rainfall"))

    def test_pure_navigation_is_distinct_from_scope(self):
        for line in (
            "This section is organized as follows.",
            "We now turn to the next section.",
        ):
            self.assertEqual(
                cuts(
                    "We compared survey times.",
                    line,
                    "Annual rainfall increased by 5%.",
                ),
                {"1:1"},
            )

    def test_keep_context_and_measurements(self):
        for text in (
            "This section describes the rainfall during winter.",
            "This section reviews the rainfall in 2019.",
            "This section reviews rainfall under dry conditions.",
            "This section outlines how rainfall declined after logging.",
            "For example, rainfall fell sharply after the storm.",
            "For example, seasonal flows vary across sites.",
            "As noted above, annual rainfall shapes the landscape.",
            "例如，低温下的生长速度高于对照组。",
            "如前所述，秋季各监测点的样本数量存在差异。",
        ):
            self.assertFalse(
                cuts(
                    "#1. Rainfall",
                    "Our measurements cover three regions.",
                    text,
                    "We show a positive trend.",
                ),
                text,
            )
        self.assertFalse(
            cuts(
                "#1. Rainfall",
                "This section describes rainfall.",
                "These processes are related.",
                "We report a seasonal pattern.",
            )
        )

    def test_restatement_needs_identical_retained_source_in_the_same_section(self):
        initial = "A coastal path connects the scattered villages along the shore."
        phrase = "As previously noted, a coastal path connects the scattered villages along the shore."
        tail = "Travel times fell by 10% during the survey."
        self.assertEqual(cuts(initial, phrase, tail), {"1:1"})
        self.assertFalse(cuts(initial, phrase.replace("shore", "estuary"), tail))
        self.assertFalse(cuts(initial, "#Fieldwork", tail, phrase, tail))
        self.assertFalse(
            cuts(
                initial,
                phrase,
                tail,
                supported=lambda s: s.index == 0 and s.text != initial,
            )
        )
        self.assertFalse(cuts(initial, phrase, "Consequently, travel times fell."))

    def test_duplicate_same_page_preserves_first_even_with_annotations(self):
        repeated = "The coastal route passes through a forest of mature pine trees."
        rows = (
            "We measured travel patterns throughout the year.",
            repeated,
            "The area contains several small towns.",
            repeated,
            "Our results show a decrease in visits of 12%.",
        )
        for options in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = Plan()
            _, short, _ = study(source(*rows), options, profile=FOCUS, plan=plan)
            self.assertEqual(plan.removed, {"3:1"})
            self.assertEqual([b.id for b in short.blocks if b.text == repeated], ["1"])
            self.assertEqual(plan.cut_support["3:1"], ("1:1",))
        self.assertFalse(
            cuts(rows[0], repeated, "#Context", rows[2], repeated, rows[4])
        )
        self.assertFalse(
            cuts(
                rows[0],
                repeated,
                rows[2],
                repeated,
                "The latter requires further study.",
            )
        )

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_counts_repeats_and_checks_retained_basis(self):
        line = "The coastal route passes through a forest of mature pine trees."
        data = render(
            "We measured travel patterns throughout the year.",
            line,
            "The area contains several small towns.",
            line,
            line,
            "Our results show a decrease in visits of 12%.",
        )
        _, outputs, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        removed = report["study"]["removed"]
        self.assertEqual([r["occurrences"] for r in removed], [3, 3])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "paper.pdf"
            src.write_bytes(data)
            read = root / "study.pdf"
            read.write_bytes(outputs["reading"].data)
            (root / "study.concise.pdf").write_bytes(outputs["concise"].data)
            checks = evaluate(src, read, report)
            self.assertFalse({k: v for k, v in checks.items() if v["failed"]})
            removed[0]["occurrences"] = 2
            removed[1]["support"][0]["text"] = "Nonexistent content."
            checks = evaluate(src, read, report)
            for name in ("reading", "concise", "source"):
                self.assertTrue(checks[name + "_cuts"]["failed"])
                self.assertTrue(checks[name + "_cut_support"]["failed"])

    def test_final_pdf_cannot_use_missing_support(self):
        data = render(
            "#1. Surveys",
            "This section describes surveys.",
            "Our survey includes twelve stations.",
            "The regional boundary changed over time.",
        )
        edition, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        _, short, _ = study(edition, OPTIONS, profile=FOCUS)
        renderer = MobilePDF(data, concise=True)
        artifact = renderer.render(short)
        report["study"]["removed"][0]["support"][0]["text"] = "Missing heading"
        with self.assertRaisesRegex(VerificationError, "检索删句依据"):
            validate_pdf("concise", artifact, report, trace=renderer.trace, paper=short)

    def test_missing_basis_falls_back(self):
        data = render(
            "#1. Seasons",
            "This section describes seasons.",
            "The average rainfall varies with altitude.",
            "Our survey covers the entire region.",
        )

        def broken(*args, **kwargs):
            result = study(*args, **kwargs)
            plan = kwargs["plan"]
            plan.cut_support[next(iter(plan.removed))] = ("missing:1",)
            return result

        with patch("paperflow.application.study", side_effect=broken):
            _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertTrue(report["study"]["restored"])
        self.assertFalse(report["study"]["removed"])
        self.assertIn("fallback", [x["code"] for x in report["issues"]])

    def test_closing_punctuation_moves_with_its_citation_or_word(self):
        for suffix in ("[38].", "[3, 8],", "conclusions.", "3.14).", "error!"):
            width = LATIN.text_length("tokens " + suffix[:-1], fontsize=13) + 0.5
            self.assertEqual(
                list(wrap("tokens " + suffix, 13, False, width)), ["tokens", suffix]
            )

    def test_local_line_break_evidence_and_joined_counterexample(self):
        paper = source(
            "We compare single-phase measurements. The single-\nphase instrument is portable.",
            "Coastal and inland samples cover all sites. The coastal-\ninland gradient changes.",
            "A greenhouse is visible. The green and house labels are separate. The green-\nhouse is empty.",
            "A transfor-\nmation of the stream.",
        )
        text = " ".join(b.text for b in ReadingEdition().process(paper).blocks)
        self.assertEqual(text.count("single-phase"), 2)
        self.assertIn("coastal-inland", text)
        self.assertEqual(text.count("greenhouse"), 2)
        self.assertIn("transformation", text)

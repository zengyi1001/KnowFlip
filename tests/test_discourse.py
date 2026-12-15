"""Whole-document planning and preservation, including backwards dependencies."""

import os
import unittest
from unittest.mock import patch

from test_argument import SERIES, SUMMARY
from test_editorial import OPTIONS, render, source

from paperflow import discourse, semantic
from paperflow import study as st
from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.report import html_report

LOCAL = Profile(compression="semantic")
OPENING = "We investigate the problem of coastal bus congestion."
CLAIM = "We propose a network of electric buses for the coastal district."
METHOD = "We use controlled experiments to evaluate the bus network."
EVIDENCE = "The experiments show that delays fell by 25 percent."
LIMIT = "Our study cannot establish the effects during winter."
EARLY = "Local buses carry residents across the city every morning."
LATE = "Every morning local buses carry residents across the city."


def outline(data):
    result = dict.fromkeys(discourse.ROLES, 0)
    for chapter in data["chapters"]:
        for n, role, _ in chapter["sentences"]:
            if role:
                result[role] = n
    return result


def approve(port, model, task, data, timeout, stats):
    stats["calls"] += 1
    if task == semantic.OVERVIEW:
        return outline(data)
    return {
        {
            semantic.PROPOSE: "entails",
            semantic.VERIFY: "repeat",
            semantic.ROLE: "dispensable",
            semantic.CONTINUITY: "intact",
            semantic.RUN_CONTEXT: "dispensable",
            semantic.TRANSITION_CHECK: "intact",
        }[task.removeprefix(semantic.GLOBAL_CHECK)]: True
    }


def candidate_plan(paper):
    p = st.Plan()
    p.paper_map = discourse.analyze(paper, list(st.chapters(paper, ())), None)
    p.reserved.update(p.paper_map.protected)
    p.decisions = {s.uid: st.classify(s) for s, _, _ in st.context_rows(paper.blocks)}
    p.chapter_ids.append(tuple(p.decisions))
    p.chapters.append({})
    return p


@patch.dict(os.environ, PAPERFLOW_LOCAL_PORT="18764")
class PaperTests(unittest.TestCase):
    def test_no_chapter_decisions_before_the_overview(self):
        paper = source(
            OPENING,
            "#1 Introduction",
            CLAIM,
            "#2 Method",
            METHOD,
            "#3 Results",
            EVIDENCE,
            "#4 Conclusion",
            LIMIT,
        )
        plan = st.Plan()

        def first(port, model, task, data, timeout, stats):
            if not stats["calls"]:
                self.assertEqual(task, semantic.OVERVIEW)
                self.assertFalse(plan.decisions or plan.removed)
                self.assertEqual(len(data["chapters"]), 5)
                self.assertEqual(data["chapters"][-1]["sentences"][0][-1], LIMIT)
            return approve(port, model, task, data, timeout, stats)

        with patch.object(semantic, "request", side_effect=first):
            st.study(paper, OPTIONS, profile=LOCAL, plan=plan)
        self.assertTrue(plan.paper_map.model_selected)
        self.assertEqual(set(plan.paper_map.core), set(discourse.ROLES))
        self.assertTrue(plan.paper_map.protected.issubset(plan.reserved))

    def test_referenced_earlier_evidence_vetoes_an_otherwise_valid_cut(self):
        for tail, allowed in (
            ("The authors discuss land use and zoning.", True),
            ("The second trial was an outlier and determines our conclusion.", False),
        ):
            paper = source(
                "#1 Results",
                SUMMARY,
                SERIES,
                "#2 Discussion",
                OPENING,
                METHOD,
                CLAIM,
                tail,
            )
            plan = candidate_plan(paper)
            with patch.object(semantic, "request", side_effect=approve):
                semantic.select_cuts(paper.blocks, plan, ())
            self.assertEqual("2:1" in plan.removed, allowed)
            if not allowed:
                self.assertEqual(plan.paper_map.dependencies["2:1"], "7:1")

    def test_distant_repeat_and_later_reference(self):
        for end in (
            "The satellite survey covers the entire coastal area.",
            "Our estimate relies on the earlier observation that local buses carry residents across the city.",
        ):
            paper = source(
                "#1 Transport",
                EARLY,
                CLAIM,
                "#2 Geography",
                METHOD,
                "#3 Mobility",
                LATE,
                EVIDENCE,
                "#4 Conclusions",
                end,
            )
            plan = candidate_plan(paper)
            with patch.object(semantic, "request", side_effect=approve) as client:
                semantic.select_cuts(paper.blocks, plan, ())
            if "earlier" in end:
                self.assertIn("6:1", plan.paper_map.dependencies)
                self.assertNotIn("6:1", plan.removed)
            else:
                self.assertEqual(plan.semantic["6:1"].role, "cross_repeat")
                self.assertEqual(plan.cut_support["6:1"], ("1:1",))
                self.assertTrue(semantic.verify_cuts(paper.blocks, plan))
                ctx = next(
                    c.args[3]["paper_context"]
                    for c in client.call_args_list
                    if "paper_context" in c.args[3]
                )
                self.assertIn(["claim", CLAIM], ctx["core"])
                plan.cut_support["6:1"] = ("2:1",)
                self.assertFalse(semantic.verify_cuts(paper.blocks, plan))

    def test_conclusion_is_not_elided_as_a_distant_repeat(self):
        paper = source("#1 Transport", EARLY, CLAIM, "#2 Conclusions", LATE, EVIDENCE)
        plan = candidate_plan(paper)
        self.assertNotIn("4:1", semantic.windows(paper.blocks, plan)[0])

    def test_bad_overview_does_not_authorize_any_model_edits(self):
        paper = source(
            "#1 Objectives", OPENING, CLAIM, "#2 Data", METHOD, SERIES, SUMMARY
        )
        for invalid in (True, 99999, "rewrite"):
            plan = st.Plan()
            result = dict.fromkeys(discourse.ROLES, 0)
            result["question"] = invalid
            with patch.object(semantic, "request", return_value=result) as client:
                st.study(paper, OPTIONS, profile=LOCAL, plan=plan)
            self.assertEqual(client.call_count, 1)
            self.assertEqual(plan.semantic_stats["status"], "invalid")
            self.assertFalse(plan.semantic)

    def test_unaligned_text_and_bibliography_never_enter_outline(self):
        paper = source(
            "#1 Question",
            OPENING,
            CLAIM,
            "#2 Findings",
            EVIDENCE,
            LIMIT,
            "#References",
            "Some author published a competing idea.",
        )
        view = discourse.analyze(
            paper, list(st.chapters(paper, ())), lambda s: s.text != CLAIM
        )
        self.assertNotIn("2:1", view.rows)
        self.assertNotIn("7:1", view.rows)
        self.assertTrue(all(uid in view.rows for uid in view.samples.values()))

    def test_long_single_chapter_includes_middle_and_end(self):
        paper = source("#1 Discussion", *([EARLY] * 65), METHOD, *([EARLY] * 63), LIMIT)
        view = discourse.analyze(paper, list(st.chapters(paper, ())), None)
        self.assertTrue(view.multi_part)
        self.assertTrue({"66:1", "130:1"}.issubset(view.samples.values()))

    def test_report_quotes_are_original_and_escaped(self):
        data = render(
            "#1 Introduction",
            OPENING,
            CLAIM,
            "#2 Method",
            METHOD,
            "#3 Results",
            EVIDENCE,
            LIMIT,
        )
        with patch.object(semantic, "request", side_effect=approve):
            _, _, report = checked_generate(data, options=OPTIONS, profile=LOCAL)
        view = report["study"]["paper_map"]
        self.assertGreaterEqual(view["represented"], 2)
        for row in view["core"].values():
            self.assertIn(row["text"], (OPENING, CLAIM, METHOD, EVIDENCE, LIMIT))
            self.assertIn(row["id"], view["sample_ids"])
        next(iter(view["core"].values()))["text"] = "<script>alert(1)</script>"
        self.assertIn(b"&lt;script&gt;", html_report(report))

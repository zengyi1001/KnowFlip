"""Guard the reasoning path even if a model approves every omission."""

import os
import unittest
from unittest.mock import patch

from test_editorial import OPTIONS, render, source

from paperflow import semantic
from paperflow.application import checked_generate
from paperflow.argument import primary_evidence, replicate
from paperflow.profile import Profile
from paperflow.study import Plan, classify, context_rows

SERIES = "The accuracy scores for the three runs were 88%, 90%, and 92%."
MEAN = "Mean accuracy across the three runs was 90%."
SUMMARY = MEAN[:-1] + ", ranging from 88% to 92%."
TRANSITION = "Next, we examine the satellite measurements."
BEFORE = "The team measured water temperature using calibrated instruments."
AFTER = "The satellite records the temperature every morning."


def approve(port, model, task, data, timeout, stats):
    stats["calls"] += 1
    return {
        {
            semantic.ROLE: "dispensable",
            semantic.RUN_CONTEXT: "dispensable",
            semantic.CONTINUITY: "intact",
            semantic.TRANSITION_CHECK: "intact",
            semantic.PROPOSE: "entails",
            semantic.VERIFY: "repeat",
        }[task]: True
    }


def assess(*texts, reply=approve, keep=(), omit=(), digest="a", reserved=()):
    blocks = source(*texts).blocks
    plan = Plan()
    plan.decisions = {s.uid: classify(s) for s, _, _ in context_rows(blocks)}
    plan.reserved.update(reserved)
    plan.chapters.append({})
    plan.chapter_ids.append(tuple(plan.decisions))
    with patch.object(semantic, "request", side_effect=reply):
        semantic.select_cuts(blocks, plan, keep, omit, digest)
    return plan, blocks


@patch.dict(os.environ, PAPERFLOW_LOCAL_PORT="18764")
class ArgumentTests(unittest.TestCase):
    def test_elide_transition_not_thinking_process(self):
        plan, blocks = assess(BEFORE, TRANSITION, AFTER)
        self.assertEqual(plan.removed, {"1:1"})
        self.assertEqual(plan.cut_support["1:1"], ("0:1", "2:1"))
        self.assertTrue(semantic.verify_cuts(blocks, plan))
        for sentence in (
            "We argue that the satellite measurements are biased.",
            "Next, we examine why the satellite measurements failed.",
            "The remainder of this section builds the estimator from the bottom up.",
            "This section develops a new approach for the satellite measurements.",
            "Next, we examine the satellite measurements only under direct sunlight.",
            "A sequence of steps interleaves the two.",
            "本节介绍自顶向下的分析思路。",
            "因此，误差只能来自测量过程。",
        ):
            with self.subTest(sentence=sentence):
                plan, _ = assess(BEFORE, sentence, AFTER)
                self.assertNotIn("1:1", plan.removed)
                self.assertFalse(any(r["id"] == "1:1" for r in plan.suggestions))

    def test_series_requires_matching_metric_count_design_and_range(self):
        self.assertEqual(replicate(SERIES, SUMMARY), "runs")
        self.assertEqual(replicate(SERIES, MEAN), "runs_review")
        for change in (
            SUMMARY.replace("accuracy", "recall"),
            SUMMARY.replace("three", "four"),
            SUMMARY.replace("90%", "91%"),
            SUMMARY.replace("92%", "95%"),
            SUMMARY.replace("three runs", "three independent runs"),
            SUMMARY.replace("runs", "sites"),
            SUMMARY[:-1] + " on the validation set.",
        ):
            self.assertIsNone(replicate(SERIES, change))
            plan, _ = assess(change, SERIES)
            self.assertNotIn("1:1", plan.removed)
        self.assertIsNone(replicate(SERIES.replace("runs", "methods"), SUMMARY))
        self.assertEqual(
            replicate(
                "Accuracy across four runs was 88%, 89%, 91%, and 92%.",
                SUMMARY.replace("three", "four"),
            ),
            "runs_review",
        )

    def test_zh_aggregate_and_revalidation(self):
        avg = "三次实验的平均准确率为90%，范围为88%至92%。"
        series = "三次实验的准确率分别为88%、90%和92%。"
        plan, blocks = assess(avg, series)
        self.assertEqual(plan.removed, {"1:1"})
        self.assertTrue(semantic.verify_cuts(blocks, plan))
        self.assertFalse(
            semantic.verify_cuts(source(avg.replace("90", "91"), series).blocks, plan)
        )
        plan, _ = assess(avg, series, "第三次实验出现异常，需进一步分析。")
        self.assertFalse(plan.removed)

    def test_only_evidence_variation_dependency_and_reserved_are_protected(self):
        for texts in (
            (BEFORE, SERIES, AFTER),
            (SUMMARY, SERIES, "The last trial was an outlier."),
            (SUMMARY, SERIES, "These measurements explain the error."),
            (SUMMARY, "#2 Other", SERIES),
            (SUMMARY, SERIES, "The variance is central to the analysis."),
        ):
            plan, _ = assess(*texts)
            self.assertFalse(plan.removed)
        plan, _ = assess(SUMMARY, SERIES, reserved=("1:1",))
        self.assertFalse(plan.removed)

    def test_manual_choice_does_not_transfer_to_another_document(self):
        plan, _ = assess(MEAN, SERIES)
        self.assertFalse(plan.removed)
        self.assertEqual(plan.suggestions[0]["semantic"], "runs_review")
        keys = (plan.suggestions[0]["choice"],)
        self.assertFalse(assess(MEAN, SERIES, omit=keys, digest="b")[0].removed)
        self.assertEqual(assess(MEAN, SERIES, omit=keys)[0].removed, {"1:1"})
        self.assertFalse(assess(MEAN, SERIES, omit=keys, keep=("1:1",))[0].removed)

    def test_context_veto_and_optional_background(self):
        def veto(*args):
            if args[2] == semantic.CONTINUITY:
                return {"intact": False}
            return approve(*args)

        self.assertFalse(assess(SUMMARY, SERIES, reply=veto)[0].removed)
        p, _ = assess(
            BEFORE, "For example, coastal residents favor wooden boats.", AFTER
        )
        self.assertFalse(p.removed)
        self.assertEqual(p.suggestions[0]["semantic"], "supplement")

    def test_use_aggregate_for_study_without_hiding_anomaly_evidence(self):
        avg = "三次实验的平均准确率为90%，范围为88%至92%。"
        series = "三次实验的准确率分别为88%、90%和92%。"
        for extra in [(), ("第三次实验出现异常，需进一步分析。",)]:
            paper = source(avg, series, *extra)
            sentences = [s for s, _, _ in context_rows(paper.blocks)]
            selected = primary_evidence(paper.blocks, sentences)
            self.assertIn(sentences[0], selected)
            self.assertEqual(sentences[1] in selected, bool(extra))

    def test_real_pdf_keeps_claims_reasoning_and_aggregate(self):
        data = render(
            "#1 Evaluation",
            "We propose an optical sensor for monitoring the estuary.",
            "We show that the sensor reduces the measurement error.",
            "One limitation is that the sensor fails during storms.",
            BEFORE,
            TRANSITION,
            AFTER,
            SUMMARY,
            SERIES,
            "We conclude that the sensor is suitable for coastal monitoring.",
        )

        def result(keep=()):
            with patch.object(semantic, "request", side_effect=approve):
                return checked_generate(
                    data,
                    options=OPTIONS,
                    profile=Profile(compression="semantic", keep=keep),
                )[2]

        report = result()
        rows = report["study"]["removed"]
        self.assertEqual({r["text"] for r in rows}, {SERIES, TRANSITION})
        self.assertEqual(
            report["models"]["semantic"]["removed_roles"], {"transition": 1, "runs": 1}
        )
        self.assertEqual(
            next(r for r in rows if r["semantic"] == "runs")["support"][0]["text"],
            SUMMARY,
        )
        restored = result(tuple(r["id"] for r in rows))
        self.assertFalse(restored["study"]["removed"])
        self.assertEqual(
            restored["study"]["retained_chars"], report["study"]["body_chars"]
        )

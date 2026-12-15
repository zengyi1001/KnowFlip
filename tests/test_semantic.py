"""No model, paid endpoint, or private paper is required for these tests."""

import json
import os
import unittest
from unittest.mock import patch

from test_editorial import OPTIONS, render, source

from paperflow import ConversionError, semantic
from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.report import html_report, summary
from paperflow.study import Plan, StudyOptions, study

LOCAL = Profile(compression="semantic")
ROWS = (
    "#1 Background",
    "We propose a city transport network for regional travel.",
    "We show that the buses carry local residents across the city every morning.",
    "We observed that the project reduced fuel costs by 20 percent.",
    "The buses carry local residents across the city each morning.",
    "Every morning the buses carry local residents across the city.",
    "The city buses carry residents across the city each morning.",
    "Local buses carry city residents across the city every morning.",
    "One limitation is the lack of evening service.",
    "The network does not serve any local hospitals.",
    "We conclude that travel was faster during the trial.",
)


def yes(port, model, task, data, timeout, stats):
    stats["calls"] += 1
    return {"entails": True} if task == semantic.PROPOSE else {"repeat": True}


@patch.dict(os.environ, PAPERFLOW_LOCAL_PORT="18764")
class SemanticTests(unittest.TestCase):
    def run_plan(self, reply=yes, profile=LOCAL):
        plan = Plan()
        with patch.object(semantic, "request", side_effect=reply):
            study(source(*ROWS), OPTIONS, plan=plan, profile=profile)
        return plan

    def test_render_source_bound_cuts_and_restore(self):
        data = render(*ROWS)
        with patch.object(semantic, "request", side_effect=yes):
            _, _, report = checked_generate(data, options=OPTIONS, profile=LOCAL)
            rows = report["study"]["removed"]
            self.assertTrue(rows)
            ids = {row["id"] for row in rows}
            for row in rows:
                self.assertIn(row["text"], ROWS[4:8])
                self.assertEqual(row["semantic"], "repeat")
                self.assertNotIn(row["support"][0]["id"], ids)
            self.assertEqual(len(rows), report["models"]["semantic"]["removed"])
            self.assertIn(summary(report)["semantic"], html_report(report).decode())
            self.assertFalse(
                ids.intersection(r["id"] for r in report["study"]["suggestions"])
            )
            profile = Profile(compression="semantic", keep=tuple(ids))
            _, _, restored = checked_generate(data, options=OPTIONS, profile=profile)
            self.assertEqual(restored["study"]["removed"], [])
            self.assertTrue(ids.issubset(restored["study"]["restored"]))

    def test_pair_is_reconstructed_and_protected(self):
        plan = self.run_plan()
        blocks = source(*ROWS).blocks
        self.assertTrue(semantic.verify_cuts(blocks, plan))
        uid = next(iter(plan.semantic))
        plan.cut_support[uid] = ("3:1",)
        self.assertFalse(semantic.verify_cuts(blocks, plan))

    def test_veto_bad_schema_and_partial_failure(self):
        for reply, status in (
            (lambda *args: {"entails": False}, "complete"),
            (
                lambda *args: (
                    {"entails": True}
                    if args[2] == semantic.PROPOSE
                    else {"repeat": False}
                ),
                "complete",
            ),
            (lambda *args: {"entails": 1}, "invalid"),
            (lambda *args: {"entails": True, "rewrite": "replace"}, "invalid"),
            ([{"entails": True}, {"repeat": True}, TimeoutError()], "timeout"),
            (ConnectionRefusedError(), "unavailable"),
        ):
            with self.subTest(status=status):
                plan = self.run_plan(reply)
                self.assertEqual(plan.semantic_stats["status"], status)
                self.assertFalse(plan.removed)

    def test_partial_overlap_needs_manual_consent_bound_to_the_source(self):
        with (
            patch.object(semantic, "AUTO_COVERAGE", 1.1),
            patch.object(semantic.st, "secondary_material", return_value=()),
        ):
            plan = self.run_plan()
            self.assertFalse(plan.removed)
            row = next(r for r in plan.suggestions if r.get("semantic"))
            wrong = self.run_plan(
                profile=Profile(compression="semantic", omit=("0" * 32,))
            )
            self.assertFalse(wrong.removed)
            selected = self.run_plan(
                profile=Profile(compression="semantic", omit=(row["choice"],))
            )
            self.assertEqual(selected.removed, {row["id"]})
            self.assertTrue(semantic.verify_cuts(source(*ROWS).blocks, selected))
            selected.approved.clear()
            self.assertFalse(semantic.verify_cuts(source(*ROWS).blocks, selected))

    def test_budget_cannot_bypass_verification(self):
        with patch.object(semantic, "MAX_CALLS", 1):
            plan = self.run_plan()
        self.assertEqual(plan.semantic_stats["calls"], 1)
        self.assertEqual(plan.semantic_stats["status"], "budget")
        self.assertFalse(plan.removed)

    def test_model_is_opt_in_and_cannot_receive_a_url(self):
        with patch.object(semantic, "HTTPConnection") as conn:
            study(source(*ROWS), OPTIONS, profile=Profile(compression="focus"))
            study(source(*ROWS), StudyOptions(summaries=True), profile=LOCAL)
            with self.assertRaises(ConversionError):
                checked_generate(
                    render(*ROWS), options=OPTIONS, profile=LOCAL, reviewer=object()
                )
            with patch.dict(os.environ, PAPERFLOW_LOCAL_PORT="https://example.org"):
                _, _, report = checked_generate(
                    render(*ROWS), options=OPTIONS, profile=LOCAL
                )
                self.assertEqual(report["models"]["semantic"]["status"], "unconfigured")
                self.assertIn("semantic", [row["code"] for row in report["issues"]])
            conn.assert_not_called()

    def test_loopback_no_redirect_and_actual_token_counts(self):
        with patch.object(semantic, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 302
            plan = Plan()
            study(source(*ROWS), OPTIONS, profile=LOCAL, plan=plan)
            self.assertFalse(plan.removed)
            conn.assert_called_once_with("127.0.0.1", 18764, timeout=20)
            response.status = 200
            response.read.return_value = json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"entails":false}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 7},
                }
            ).encode()
            plan = Plan()
            study(source(*ROWS), OPTIONS, profile=LOCAL, plan=plan)
            stats = plan.semantic_stats
            self.assertGreater(stats["calls"], 0)
            self.assertEqual(stats["prompt_tokens"], 120 * stats["calls"])
            self.assertEqual(stats["completion_tokens"], 7 * stats["calls"])

    def test_topic_overlap_cannot_replace_a_method_or_a_condition(self):
        paper = source(
            "#1 Training",
            "Each training batch contained approximately 25,000 tokens.",
            "Sentence pairs were batched together by approximate sequence length.",
            "The sentence pairs were batched only when the sample was complete.",
            "The sentence pairs were batched by length in 2020.",
            "The sentence pairs were batched for the training run.",
            "So the sentence pairs remained together throughout the trial.",
            "#2 Other",
            "Sentence pairs were batched together by approximate sequence length.",
        )
        plan = Plan()
        plan.decisions = {
            s.uid: semantic.st.classify(s)
            for s, _, _ in semantic.st.context_rows(paper.blocks)
        }
        pairs, _ = semantic.windows(paper.blocks, plan)
        self.assertTrue(set(pairs).isdisjoint({"2:1", "3:1", "4:1", "5:1", "7:1"}))

import unittest
from dataclasses import replace
from unittest.mock import patch

from test_editorial import FOCUS, OPTIONS, cuts, render, source

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, study

A = "The southern road crosses a dense forest."
B = "The western road borders a small lake."
AB = "The southern road crosses a dense forest, and the western road borders a small lake."
TAIL = "We measured seasonal rainfall at seven sites."


class BackgroundTests(unittest.TestCase):
    def test_split_background_matches_across_blocks_and_with_notes(self):
        for options in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = Plan()
            _, short, _ = study(
                source(A, B, AB, TAIL), options, plan=plan, profile=FOCUS
            )
            self.assertEqual(plan.removed, {"2:1"})
            self.assertEqual(plan.cut_support["2:1"], ("0:1", "1:1"))
            self.assertTrue({"0:1", "1:1"} <= plan.reserved)
            self.assertEqual([b.text for b in short.blocks], [A, B, TAIL])
        self.assertEqual(cuts(A, B + " " + AB, TAIL), {"1:2"})

    def test_boundaries_conditions_and_antecedents(self):
        for rows in [
            (A, B, AB.replace("western", "eastern"), TAIL),
            (A, B, AB.replace(", and ", ", but "), TAIL),
            (A, B, AB.replace("lake.", "lake in winter."), TAIL),
            (A, B, AB.replace("forest", "forest only in summer"), TAIL),
            (B, A, AB, TAIL),
            (A, "Wait.", B, AB, TAIL),
            (A, B, "#Other basin", AB, TAIL),
            (A, B, AB, "These routes are closed during the winter."),
            (
                A,
                "Polish artisans decorate the wooden cases.",
                A[:-1] + ", and polish artisans decorate the wooden cases.",
                TAIL,
            ),
        ]:
            with self.subTest(rows=rows):
                self.assertFalse(cuts(*rows))
        self.assertFalse(cuts(A, B, AB, TAIL, supported=lambda s: s.text != A))
        p = source(A, B, AB, TAIL)
        rows = list(p.blocks)
        rows[2] = replace(rows[2], anchor=replace(rows[2].anchor, page=3))
        plan = Plan()
        study(replace(p, blocks=tuple(rows)), OPTIONS, plan=plan, profile=FOCUS)
        self.assertFalse(plan.removed)

    def test_unmarked_recap_verifies_all_three_sources_in_pdf(self):
        clauses = [
            "湖泊东侧分布着大片天然盐沼地",
            "湖泊北侧紧邻一片古老河床遗迹",
            "湖泊西侧连接着狭窄的淡水河道",
        ]
        recap = "，".join(clauses) + "。"
        data = render(
            *(s + "。" for s in clauses), recap, "我们测量了七处站点的年降水量。"
        )
        _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        (row,) = report["study"]["removed"]
        self.assertEqual(row["text"], recap)
        self.assertEqual(
            [s["text"] for s in row["support"]], [s + "。" for s in clauses]
        )
        for mode in (Profile(), Profile(compression="focus", keep=[row["id"]])):
            _, _, restored = checked_generate(data, options=OPTIONS, profile=mode)
            self.assertFalse(restored["study"]["removed"])

        def bad(*args, **kwargs):
            result = study(*args, **kwargs)
            links = kwargs["plan"].cut_support
            links[row["id"]] = links[row["id"]][::-1]
            return result

        with patch("paperflow.application.study", side_effect=bad):
            _, _, fallback = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertFalse(fallback["study"]["removed"])
        self.assertIn("fallback", [i["code"] for i in fallback["issues"]])

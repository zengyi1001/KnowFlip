"""Deletion requires locally checkable evidence, including across mobile splits."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from test_display_refs import display, plan_for
from test_editorial import FOCUS, OPTIONS, cuts, render, source

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, study

PRIOR = "Atlas stores an index; Cedar scans the input."
CUE = "There is a trade-off."
AFTER = "Atlas saves time at the cost of memory, whereas Cedar uses a small buffer."
COMPARE = f"{PRIOR} {CUE} {AFTER}"
HEAD = "We measured the runtime of both systems."
TAIL = "Our results show an increase of 12%."
DATA = "We also studied the river sediment near the coast."
REDIRECT = "See Section 2 for more details."
TITLE = "#2 River sediment transport"
ROWS = ("#1 Measurements", HEAD, DATA + " " + REDIRECT, TITLE, TAIL)
FIGURE = "An overview of the model is depicted in Figure 1."
CAPTION = "Figure 1: Model overview. The encoder receives the input."


def planned(paper, profile=FOCUS, options=OPTIONS, **kwargs):
    plan = Plan()
    study(paper, options, plan=plan, profile=profile, **kwargs)
    return plan


class ContextCuts(unittest.TestCase):
    def test_tradeoff_is_an_assertion_even_when_the_cost_follows(self):
        for text in [
            COMPARE,
            COMPARE.replace(CUE, "Their difference is one of trade-off."),
            COMPARE.replace(CUE, "There is no tradeoff."),
            "方案甲使用缓存；方案乙直接读取。两者之间存在权衡。方案甲提高了读取效率，代价是增加存储开销，而方案乙节省空间。",
        ]:
            with self.subTest(text=text):
                plan = planned(source(HEAD, text, TAIL))
                self.assertFalse(plan.removed)
                self.assertEqual(plan.decisions["1:2"][0], "P0")

    def test_repeated_interpretation_is_still_protected(self):
        statement = "The two approaches involve a trade-off in memory usage."
        self.assertFalse(cuts(HEAD, statement, DATA, statement, TAIL))

    def test_detail_requires_context_and_unique_later_heading(self):
        for options in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = planned(source(*ROWS), options=options)
            self.assertEqual(plan.removed, {"2:2"})
            self.assertEqual(plan.cut_support["2:2"], ("3", "2:1"))
        for rows in (
            (*ROWS, TITLE, TAIL),
            (*ROWS[:3], "#2 Sediment removal", TAIL),
            (*ROWS[:3], "#2 River sediments", TAIL),
            (*ROWS[:3], TITLE),
            (*ROWS[:2], DATA, REDIRECT, TITLE, TAIL),
            (*ROWS[:2], DATA + " " + REDIRECT + " " + TAIL, TITLE, TAIL),
            (*ROWS[:3], "This explains the disagreement.", TITLE, TAIL),
            (TITLE, TAIL, *ROWS[:3]),
            (*ROWS[:2], DATA + " See section 2 of [18] for more details.", TITLE, TAIL),
            (
                *ROWS[:2],
                DATA + " See section 2 for more details on the failed trial.",
                TITLE,
                TAIL,
            ),
        ):
            with self.subTest(rows=rows):
                self.assertFalse(cuts(*rows))
        self.assertFalse(cuts(*ROWS, supported=lambda s: s.uid != "2:1"))
        zh = (
            "#1 引言",
            "我们采用了随机采样程序。",
            "研究人员采集了河流沉积物样本。详情见第2节。",
            "#第2节 河流沉积物",
            "实验使用了两组样本。",
        )
        self.assertEqual(cuts(*zh), {"2:2"})

    def test_deictic_reference_and_mobile_split(self):
        sentence = "We discuss the sampling strategy raised here in Section 2."
        p = source(*ROWS[:2], DATA, sentence, "#2 Sampling strategy", TAIL)
        group = p.blocks[2]
        line = replace(p.blocks[3], source_ids=group.source_ids, anchor=group.anchor)
        paper = replace(p, blocks=(*p.blocks[:3], line, *p.blocks[4:]))
        self.assertEqual(planned(paper).removed, {"3:1"})
        self.assertFalse(planned(p).removed)
        for title in (
            "Sampling",
            "Sampling strategy under pressure",
            "Negative sampling strategy",
        ):
            self.assertFalse(
                cuts(*ROWS[:2], DATA + " " + sentence, "#2 " + title, TAIL)
            )

    def test_overview_requires_identical_caption_and_same_page(self):
        for cue, title in [
            (FIGURE, CAPTION),
            ("模型概览如图1所示。", "图1：模型概览。输入先经过编码器。"),
        ]:
            blocks = display(cue, title)
            blocks[7:10] = [blocks[8], blocks[9], blocks[7]]
            plan = plan_for(blocks)
            self.assertEqual(plan.removed, {"7:1"})
            self.assertEqual(plan.cut_support["7:1"], ("9",))
            text = blocks[9]
            for bad in (
                [*blocks[:9], replace(text, anchor=replace(text.anchor, page=2))],
                [
                    *blocks[:8],
                    replace(blocks[8], text="Figure 1: Model overview for adults."),
                    text,
                ],
                [*blocks[:9], replace(blocks[7], id="extra"), text],
                [
                    *blocks[:9],
                    replace(text, text=cue + " These results could be wrong."),
                ],
                [*blocks[:9], replace(text, text=cue + " We also inspect Figure 3.")],
            ):
                self.assertFalse(plan_for(bad).removed)

    def test_integrity_gate_and_restore(self):
        for rows in [
            ROWS,
            (
                "#1 Introduction",
                HEAD,
                "我们研究区域性气候变化。详细内容请参见第2节。",
                "#第2节 区域性气候变化",
                TAIL,
            ),
        ]:
            data = render(*rows)
            _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
            (row,) = report["study"]["removed"]
            self.assertEqual(len(row["support"]), 2)
            for mode in (Profile(), replace(FOCUS, keep=(row["id"],))):
                _, _, restored = checked_generate(data, options=OPTIONS, profile=mode)
                self.assertFalse(restored["study"]["removed"])

            def corrupt(*args, **kwargs):
                output = study(*args, **kwargs)
                plan = kwargs["plan"]
                (uid,) = plan.removed
                plan.cut_support[uid] = plan.cut_support[uid][::-1]
                return output

            with patch("paperflow.application.study", side_effect=corrupt):
                _, _, fallback = checked_generate(data, options=OPTIONS, profile=FOCUS)
            self.assertFalse(fallback["study"]["removed"])
            self.assertIn("fallback", [i["code"] for i in fallback["issues"]])

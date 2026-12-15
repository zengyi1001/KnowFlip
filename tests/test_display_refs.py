import unittest
from dataclasses import replace
from unittest.mock import patch

import pymupdf as pdf
from test_editorial import FOCUS, OPTIONS, cuts, source
from test_outline import BODY, LEAD

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, study

POINTER = "Our results are summarized in Table 1."
CLAIM = "Annual rainfall increased by 17% in coastal regions."
TITLE = "Table 1: Average rainfall across the region."


def display(text=POINTER, title=TITLE, claim=CLAIM):
    p = source(*LEAD, text + " " + claim, "", title, BODY[1], BODY[3])
    blocks = list(p.blocks)
    blocks[8] = replace(blocks[8], kind="figure")
    blocks[9] = replace(blocks[9], kind="caption")
    return blocks


def plan_for(blocks, profile=FOCUS, options=OPTIONS):
    plan = Plan()
    study(replace(source(), blocks=tuple(blocks)), options, profile=profile, plan=plan)
    return plan


class DisplayTests(unittest.TestCase):
    def test_real_scope_and_claims_survive_roadmap_intros(self):
        for sentence in (
            "The remainder of this section excludes all coastal stations.",
            "This section examines why inland plants die in winter.",
            "The remainder of this paper ignores all negative samples.",
            "This section examines how early closure damages nesting birds.",
        ):
            with self.subTest(sentence=sentence):
                self.assertNotIn("7:1", cuts(*LEAD, sentence, *BODY))

    def test_same_page_display_in_both_orders_and_languages(self):
        for text, title in (
            (POINTER, TITLE),
            ("We present these results in Figure 2.", "Fig. 2: Rainfall by season"),
            (
                "The descriptive statistics are summarized in Table 1.",
                "Table 1. Descriptive statistics",
            ),
            ("实验结果如图2所示。", "图2：沿海地区的降雨量"),
        ):
            for order in (False, True):
                with self.subTest(text=text, order=order):
                    blocks = display(text, title)
                    if order:
                        blocks[8:10] = reversed(blocks[8:10])
                    plan = plan_for(
                        blocks, options=StudyOptions(True, True, True, True)
                    )
                    self.assertEqual(plan.removed, {"7:1"})
                    self.assertEqual(plan.cut_support["7:1"], ("9",))
                    self.assertFalse(plan_for(blocks, Profile()).removed)
                    self.assertFalse(
                        plan_for(
                            blocks, Profile(compression="focus", keep=["7:1"])
                        ).removed
                    )

    def test_missing_ambiguous_or_different_target_and_dependent_sentence(self):
        blocks = display()
        c = blocks[9]
        for rows in [
            display(title="Table 10: Number of sampling sites."),
            display(title="Figure 1: Average rainfall."),
            display(title="Table 1.2 Regional rainfall"),
            display(title="Table 1 shows the coastal measurements."),
            display(title="Table 1: (a) Average rainfall."),
            display(text="Our results are summarized in Table 1 only for summer."),
            display(text="The descriptive statistics are summarized in Table 1."),
            display(claim="These results require independent verification."),
            display(claim="We compare the observations in Table 2."),
            blocks + [replace(c, id="extra")],
            blocks[:8] + blocks[9:],
            blocks[:9] + [replace(c, anchor=replace(c.anchor, page=2))] + blocks[10:],
            blocks[:8] + [replace(blocks[1], id="extra")] + blocks[8:],
        ]:
            with self.subTest(title=rows[7].text):
                self.assertFalse(plan_for(rows).removed)

    def test_real_pdf_caption_trace_and_tampered_support(self):
        with pdf.open() as doc:
            page = doc.new_page(width=620, height=720)
            for i, line in enumerate(LEAD):
                page.insert_text(
                    (40, 48 + 30 * i), line.lstrip("#"), fontsize=17 if not i else 11
                )
            page.insert_text((40, 282), POINTER + " " + CLAIM, fontsize=10)
            page.draw_rect((45, 325, 490, 445), fill=(0.3, 0.5, 0.65))
            page.insert_text((40, 476), TITLE)
            page.insert_text((40, 505), BODY[1])
            data = doc.tobytes()

        _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        (row,) = report["study"]["removed"]
        self.assertEqual(row["text"], POINTER)
        self.assertEqual(row["support"][0]["text"], TITLE)
        self.assertTrue(row["support"][0]["reading_page"])

        def bad(*args, **kwargs):
            result = study(*args, **kwargs)
            kwargs["plan"].cut_support.clear()
            return result

        with patch("paperflow.application.study", side_effect=bad):
            _, _, fallback = checked_generate(data, options=OPTIONS, profile=FOCUS)
            self.assertFalse(fallback["study"]["removed"])
            self.assertIn("fallback", [i["code"] for i in fallback["issues"]])

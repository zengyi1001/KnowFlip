import unittest
from unittest.mock import patch

from test_editorial import FOCUS, OPTIONS, cuts, render, source

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, study

INTRO = "The remainder of the article is arranged as follows."
DATA = "In Section 2 we describe the data and we define sample statistics."
RESULTS = "Section 3 presents our main results."
END = "Finally, Section 4 concludes the paper."
LEAD = [
    "#1 Introduction",
    "We compare river temperatures across the continent.",
    "Participants sampled water each morning.",
    "Laboratories measured the mercury content of each sample.",
    "We recorded differences in water levels.",
    "The readings covered an entire calendar year.",
    "Our analysis excluded two damaged instruments.",
]
BODY = [
    "#2 Data and sample statistics",
    "The samples were kept at a constant temperature.",
    "#3 Results",
    "The annual average fell sharply at four sites.",
    "#4 Concluding remarks",
    "The difference disappeared at high tide.",
]
ROWS = (*LEAD, INTRO, DATA, RESULTS, END, *BODY)


class OutlineTests(unittest.TestCase):
    def test_match_titles_independently_of_study_options(self):
        for options in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = Plan()
            study(source(*ROWS), options, plan=plan, profile=FOCUS)
            self.assertEqual(plan.removed, {"7:1", "8:1", "9:1", "10:1"})
            self.assertEqual(plan.cut_support["8:1"], ("11",))
            self.assertEqual(plan.cut_support["9:1"], ("13",))
            self.assertEqual(plan.cut_support["10:1"], ("15",))
            self.assertFalse(plan.removed & plan.reserved)
        plan = Plan()
        study(source(*ROWS), OPTIONS, plan=plan, profile=Profile())
        self.assertEqual(plan.removed, {"7:1"})

    def test_unknown_terms_qualifications_and_claims_survive(self):
        for sentence in (
            "Section 3 reports and discusses the empirical estimation results.",
            "Section 3 reports the results for coastal sites.",
            "Section 3 presents the results only in summer.",
            "Section 3 presents the results of 23 experiments.",
            "Section 3 shows why the difference is significant.",
            "Section 3 presents no results.",
            "Section 3 describes our results and their limitations.",
            "Section 3 reports the results [12].",
            "Section 3 concludes that dry summers increase demand.",
        ):
            with self.subTest(sentence=sentence):
                self.assertNotIn("9:1", cuts(*LEAD, INTRO, DATA, sentence, END, *BODY))
        self.assertNotIn(
            "8:1",
            cuts(
                *LEAD,
                INTRO,
                DATA,
                RESULTS,
                END,
                "#2 Sample statistics and data",
                *BODY[1:],
            ),
        )
        self.assertNotIn("8:1", cuts(*ROWS, "#2 Data and sample statistics"))
        self.assertNotIn("8:1", cuts(*LEAD, DATA, RESULTS, END, *BODY))
        self.assertNotIn("8:1", cuts(*LEAD, INTRO, DATA, END, *BODY))
        self.assertNotIn("8:1", cuts(*ROWS, supported=lambda s: s.text != DATA))
        self.assertNotIn(
            "9:1",
            cuts(
                *LEAD, INTRO, DATA, RESULTS, "These results need confirmation.", *BODY
            ),
        )

    def test_methods_self_reference_and_chinese_rows(self):
        for intro, one, two, h1, h2 in (
            (
                INTRO,
                "In section 2 we outline the methods we used in our study.",
                "Section 3 presents the results.",
                "#2 Method",
                "#3 Results",
            ),
            (
                "本文的结构安排如下。",
                "第2节介绍研究方法。",
                "第3节给出实验结果。",
                "#第2节 研究方法",
                "#第3节 实验结果",
            ),
        ):
            rows = (*LEAD, intro, one, two, h1, BODY[1], h2, BODY[3])
            self.assertTrue({"8:1", "9:1"} <= cuts(*rows))
            changed = one.replace("in our study", "only in our study").replace(
                "研究方法", "低温下的研究方法"
            )
            self.assertNotIn(
                "8:1", cuts(*LEAD, intro, changed, two, h1, BODY[1], h2, BODY[3])
            )

    def test_report_and_restoration_recheck_surviving_targets(self):
        data = render(*ROWS)
        _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        rows = report["study"]["removed"]
        self.assertEqual([r["text"] for r in rows], [INTRO, DATA, RESULTS, END])
        self.assertEqual(rows[-1]["support"][0]["text"], BODY[-2][1:])
        _, _, restored = checked_generate(
            data,
            options=OPTIONS,
            profile=Profile(compression="focus", keep=[r["id"] for r in rows]),
        )
        self.assertFalse(restored["study"]["removed"])

        def bad(*args, **kwargs):
            result = study(*args, **kwargs)
            plan = kwargs["plan"]
            plan.cut_support[rows[-1]["id"]] = plan.cut_support[rows[1]["id"]]
            return result

        with patch("paperflow.application.study", side_effect=bad):
            _, _, fallback = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertEqual(fallback["study"]["removed"], [])
        self.assertIn("fallback", [i["code"] for i in fallback["issues"]])

    def test_inline_roman_outline_requires_consistent_numbering_and_titles(self):
        first = "The paper is structured as follows: Section II presents the methods."
        second = "Section III discusses the results."
        body = ("#II. Methods", BODY[1], "#III. Results", BODY[3])
        rows = (*LEAD, first, second, *body)
        self.assertEqual(cuts(*rows), {"7:1", "8:1"})
        self.assertFalse(cuts(*LEAD, first, *body))
        self.assertFalse(cuts(*LEAD, first, RESULTS, *BODY))
        self.assertNotIn(
            "7:1", cuts(*LEAD, first, second, "#II. Methods and data", *body[1:])
        )
        self.assertNotIn(
            "7:1",
            cuts(
                *LEAD, first.replace("methods.", "methods for drought."), second, *body
            ),
        )
        data = render(*rows)
        _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertEqual(
            [r["text"] for r in report["study"]["removed"]], [first, second]
        )

        def bad(*args, **kwargs):
            result = study(*args, **kwargs)
            kwargs["plan"].cut_support.clear()
            return result

        with patch("paperflow.application.study", side_effect=bad):
            _, _, fallback = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertFalse(fallback["study"]["removed"])
        self.assertIn("fallback", [i["code"] for i in fallback["issues"]])

    def test_passive_example_requires_an_exact_topic(self):
        one = "An example is given in Section 3."
        body = (*BODY[:2], "#3 Example: Stream gauge", *BODY[3:])
        self.assertIn("9:1", cuts(*LEAD, INTRO, DATA, one, *body))
        self.assertNotIn("9:1", cuts(*LEAD, INTRO, DATA, one, *BODY))
        self.assertNotIn(
            "9:1",
            cuts(
                *LEAD,
                INTRO,
                DATA,
                "An example is given in Section 3 for high tide.",
                *body,
            ),
        )

    def test_keeping_only_lead_restores_the_first_row(self):
        profile = Profile(compression="focus", keep=["7:1"])
        plan = Plan()
        _, short, _ = study(source(*ROWS), OPTIONS, plan=plan, profile=profile)
        self.assertEqual(plan.removed, {"9:1", "10:1"})
        self.assertIn("8:1", plan.restored)
        self.assertEqual([b.text for b in short.blocks][7:9], [INTRO, DATA])

    def test_named_target_requires_exact_opening_across_chapters(self):
        lead = "The paper is structured as follows: Section 2 introduces the survey protocol Nimbus."
        opening = "We first describe the survey protocol Nimbus and its design."
        rows = (*LEAD, lead, RESULTS, "#2 Introduction to Nimbus", opening, *BODY[2:])
        for options in (OPTIONS, StudyOptions(True, True, True, True)):
            plan = Plan()
            _, short, _ = study(source(*rows), options, plan=plan, profile=FOCUS)
            self.assertIn("7:1", plan.removed)
            self.assertEqual(plan.cut_support["7:1"], ("9", "10:1"))
            self.assertIn("10:1", plan.reserved)
            self.assertIn(opening, [b.text for b in short.blocks])
        for n, changed in (
            (7, lead.replace("survey", "revised survey")),
            (7, lead[:-1] + " only in winter."),
            (8, "These results must be reproduced."),
            (9, "#2 Introduction to Cirrus"),
            (10, opening.replace("survey protocol", "measurement protocol")),
            (10, opening.replace("Nimbus", "Nimbus-like")),
            (10, opening.replace("first", "never")),
        ):
            self.assertNotIn("7:1", cuts(*rows[:n], changed, *rows[n + 1 :]), changed)
        self.assertNotIn("7:1", cuts(*rows, supported=lambda s: s.text != opening))
        self.assertNotIn("7:1", cuts(*rows, "#2 Introduction to Nimbus"))

    def test_named_target_is_revalidated_and_restorable(self):
        first = (
            "This paper is arranged as follows: Section 2 presents the model Aurora."
        )
        opening = "The model Aurora is a framework for snow measurements."
        data = render(*LEAD, first, RESULTS, "#2 Aurora", opening, *BODY[2:])
        _, _, q = checked_generate(data, options=OPTIONS, profile=FOCUS)
        row = next(r for r in q["study"]["removed"] if r["text"] == first)
        self.assertEqual([r["text"] for r in row["support"]], ["2 Aurora", opening])
        for profile in (Profile(), Profile(compression="focus", keep=(row["id"],))):
            _, _, q = checked_generate(data, options=OPTIONS, profile=profile)
            self.assertNotIn(first, [r["text"] for r in q["study"]["removed"]])

        def broken(*args, **kwargs):
            ret = study(*args, **kwargs)
            plan = kwargs["plan"]
            plan.cut_support[row["id"]] = plan.cut_support[row["id"]][:1]
            return ret

        with patch("paperflow.application.study", side_effect=broken):
            _, _, q = checked_generate(data, options=OPTIONS, profile=FOCUS)
        self.assertEqual(q["study"]["removed"], [])
        self.assertIn("fallback", [i["code"] for i in q["issues"]])

    def test_abbreviated_outline_with_retained_detail(self):
        first = "In Sect. 2, we describe our sensor configurations."
        detail = "The details of sampling and validation are then presented in Sect. 3, and the discussion continues."
        title = "#2 SENSOR CONFIGURATIONS"
        rows = (*LEAD, INTRO, first, detail, title, *BODY[1:])
        self.assertEqual(cuts(*rows), {"7:1", "8:1"})
        for qualifier in ("no", "novel", "failed", "two", "necessary"):
            changed = f"In Sect. 2, we describe {qualifier} configurations."
            matching = f"#2 {qualifier.title()} configurations"
            self.assertNotIn(
                "8:1", cuts(*LEAD, INTRO, changed, detail, matching, *BODY[1:])
            )
        for n, replacement in (
            (8, first[:-1] + " under low pressure."),
            (9, detail.replace("3,", "4,")),
            (9, detail.replace("3,", "3.2,")),
            (10, title + " AND CALIBRATION"),
        ):
            self.assertNotIn("8:1", cuts(*rows[:n], replacement, *rows[n + 1 :]))

    def test_roman_closing_number_separates_a_following_sentence(self):
        from paperflow.study import split

        first = "We detail in section IV the mechanism of coastal erosion."
        second = "Experiments are given in section V."
        tail = "The final section discusses important limitations."
        self.assertEqual(list(split(second + " " + tail)), [second, tail])
        short = second.replace("section V.", "Sect. V.")
        self.assertEqual(list(split(short + " " + tail)), [short, tail])
        self.assertEqual(
            list(split("In Sect. IV, we introduce the study.")),
            ["In Sect. IV, we introduce the study."],
        )
        name = "The survey by V. Smith covered all seasons."
        self.assertEqual(list(split(name)), [name])
        body = ("#IV. Coastal erosion", BODY[1], "#V. Experimental results", BODY[3])
        self.assertEqual(
            cuts(*LEAD, INTRO, first, second + " " + tail, *body), {"7:1", "9:1"}
        )
        for next_text in (
            "These experiments involved four sites.",
            "They lasted a week.",
        ):
            self.assertNotIn(
                "9:1", cuts(*LEAD, INTRO, first, second + " " + next_text, *body)
            )

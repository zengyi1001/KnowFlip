import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf
from test_display_refs import CLAIM, plan_for
from test_editorial import FOCUS, OPTIONS, cuts, render, source
from test_outline import BODY, LEAD

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.study import study
from tools.evaluate_pdf import evaluate

ACTION = (
    "We begin by assessing the reliability of coastal monitoring networks at low tide."
)
RECAP = "So far, we assessed the reliability of coastal monitoring networks."
NEXT = "We now compare the sensors during spring tides."
TOPICS = "This section discusses practical implications and open questions."
TOPIC = "The study evaluated a new monitoring framework."
IMPACT = "The change has practical implications for coastal safety."
QUESTION = "Long-term stability remains an open question."
REF = "The experimental results are shown in Figure 2."
CAPTION = "Figure 2: Coastal erosion by season."
CONTEXT = "We studied coastal erosion on remote islands."


def experiment(action=ACTION, recap=RECAP, new=NEXT, heading="#2.2 Networks"):
    return (
        "#2 Evaluation",
        "#2.1 Baselines",
        action,
        BODY[1],
        heading,
        recap + " " + new,
        BODY[3],
        BODY[5],
    )


def discussion(
    topics=TOPICS, intro=TOPIC, first=IMPACT, last=QUESTION, heading="#3.2 Research"
):
    return (
        "#3 Discussion",
        intro + " " + topics,
        "#3.1 Operations",
        first,
        BODY[1],
        heading,
        last,
        BODY[3],
    )


def floating(text=REF, caption=CAPTION, context=CONTEXT, claim=CLAIM, after=BODY[1]):
    blocks = list(
        source(*LEAD, "", caption, context, text + " " + claim, after, BODY[3]).blocks
    )
    blocks[7] = replace(blocks[7], kind="figure")
    blocks[8] = replace(blocks[8], kind="caption")
    return blocks


class GroundedCuts(unittest.TestCase):
    def test_three_independent_sources_for_recap(self):
        plan = plan_for(source(*experiment()).blocks)
        self.assertEqual(plan.removed, {"5:1"})
        self.assertEqual(plan.cut_support["5:1"], ("4", "2:1", "5:2"))
        for uid in ("2:1", "5:1", "5:2"):
            self.assertFalse(
                cuts(*experiment(), supported=lambda s, uid=uid: s.uid != uid)
            )

    def test_scope_action_and_section_boundaries(self):
        for rows in (
            experiment(action=ACTION.replace("assessing", "testing")),
            experiment(action=ACTION.replace("coastal", "inland")),
            experiment(action=ACTION.replace("at low tide", "only at low tide")),
            experiment(recap=RECAP[:-1] + " in summer."),
            experiment(new="These sensors were placed underwater."),
            experiment(heading="#3.2 Networks"),
            experiment(heading="#2.3 Networks"),
            experiment() + ("#2.1 Baselines", ACTION),
        ):
            with self.subTest(rows=rows):
                self.assertFalse(cuts(*rows))

    def test_distinct_child_sections_and_topic_order(self):
        for topics in (
            TOPICS,
            "This section explores how the framework applies to practical implications and discusses open questions.",
        ):
            rows = discussion(topics)
            plan = plan_for(source(*rows).blocks)
            self.assertEqual(plan.removed, {"1:2"})
            self.assertEqual(plan.cut_support["1:2"], ("0", "1:1", "3:1", "6:1"))
            self.assertFalse(plan_for(source(*rows).blocks, Profile()).removed)
            self.assertFalse(
                plan_for(
                    source(*rows).blocks, Profile(compression="focus", keep=["1:2"])
                ).removed
            )
            for uid in ("1:1", "3:1", "6:1"):
                self.assertFalse(cuts(*rows, supported=lambda s, uid=uid: s.uid != uid))

    def test_partial_or_speculative_discussion(self):
        for rows in (
            discussion(last=BODY[3]),
            discussion(first="We asked whether this has practical implications."),
            discussion(
                last="It is incorrect that durability remains an open question."
            ),
            discussion(heading="#4.2 Durability"),
            discussion(heading=BODY[5]),
            discussion(topics=TOPICS[:-1] + " for winter only."),
            discussion(
                topics="This section examines how the model applies to practical implications and discusses open questions."
            ),
            discussion() + ("#3.1 Operations", IMPACT),
        ):
            with self.subTest(rows=rows):
                self.assertNotIn("1:2", cuts(*rows))

    def test_attached_display_and_surviving_locator(self):
        plan = plan_for(floating())
        self.assertEqual(plan.cut_support["10:1"], ("8", "9:1"))
        positive = floating(
            claim="Rainfall not only increased but also peaked earlier."
        )
        self.assertEqual(plan_for(positive).removed, {"10:1"})
        active = "Figure 2 shows the results."
        repeat = "The coastal erosion measurements (Figure 2) include four islands."
        self.assertEqual(
            plan_for(floating(active, after=repeat)).cut_support["10:1"], ("8", "11:1")
        )
        for after in (
            BODY[1],
            repeat.replace("(", "(not "),
            repeat.replace("erosion", "wind"),
            repeat.replace("Figure 2", "Figure 2a"),
        ):
            self.assertFalse(plan_for(floating(active, after=after)).removed)

    def test_chinese_table_requires_dataset_context(self):
        for word in ("数据集", "调查"):
            blocks = floating(
                "研究团队整理了气候" + word + "。数据集相关统计情况如表4所示。",
                "表4：数据集统计",
                claim="沿海地区降水量增加了百分之十。",
            )
            self.assertEqual("10:2" in plan_for(blocks).removed, word == "数据集")

    def test_chinese_reference_in_following_paragraph(self):
        blocks = floating(
            "研究团队整理了气候数据集。数据集相关统计情况如表4所示。",
            "表4：数据集统计",
            claim="",
            after="表中数据包括四个站点的记录。",
        )
        self.assertFalse(plan_for(blocks).removed)

    def test_caption_ambiguity_geometry_and_dependent_claims(self):
        rows = floating()
        image, caption = rows[7:9]
        for blocks in (
            floating(caption=CAPTION.replace("2", "3")),
            floating(context=BODY[3]),
            floating(context="We did not study coastal erosion."),
            floating(claim="Coastal erosion increased as shown in Table 3."),
            floating(claim="These observations require independent verification."),
            floating(claim="The figure also shows the monthly averages."),
            floating(text=REF[:-1] + " for summer."),
            floating(caption=CAPTION + " Left panel shows May."),
            rows + [replace(caption, id="extra", kind="facsimile")],
            rows + [replace(caption, id="extra", text="Figure 5: Temperature.")],
            rows[:7]
            + [replace(image, anchor=replace(image.anchor, page=2))]
            + rows[8:],
            rows[:7]
            + [replace(image, anchor=replace(image.anchor, bbox=(36, 60, 520, 80)))]
            + rows[8:],
        ):
            with self.subTest(
                caption=blocks[8].text, claim=blocks[10].text, context=blocks[9].text
            ):
                self.assertFalse(plan_for(blocks).removed)

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_poppler_diagnoses_cut_support_without_waiving_strict_check(self):
        with pdf.open() as doc:
            page = doc.new_page(width=740, height=800)
            for i, text in enumerate(discussion()):
                page.insert_text(
                    (30, 50 + i * 65),
                    text.lstrip("#").replace("implications for", "impli-\ncations for"),
                    fontsize=16 if text.startswith("#") else 11,
                )
            data = doc.tobytes()
        _, outputs, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        (row,) = report["study"]["removed"]
        key = row["id"] + "/3"
        link = row["support"][2]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src, read = root / "source.pdf", root / "study.pdf"
            src.write_bytes(data)
            read.write_bytes(outputs["reading"].data)
            (root / "study.concise.pdf").write_bytes(outputs["concise"].data)
            strict = evaluate(src, read, report)["source_cut_support"]
            self.assertEqual(strict["failed"], [key])
            self.assertEqual(strict["verified_line_breaks"], [key])
            self.assertEqual(strict["needs_review"], [])
            link["line_break_trace"]["joins"] = [0]
            altered = evaluate(src, read, report)["source_cut_support"]
            self.assertEqual(altered["verified_line_breaks"], [])
            self.assertEqual(altered["needs_review"], [key])
            link["page"] = 0
            invalid = evaluate(src, read, report)
            for name in (
                "source_cut_support",
                "source_cut_support_trace",
                "reading_cut_support",
                "concise_cut_support",
            ):
                self.assertEqual(invalid[name]["failed"], [key])

    def test_incomplete_support_reverts_to_safe_pdf(self):
        data = render(*discussion())
        _, _, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        (row,) = report["study"]["removed"]
        self.assertEqual(len(row["support"]), 4)

        def missing(*args, **kwargs):
            result = study(*args, **kwargs)
            support = kwargs["plan"].cut_support
            if row["id"] in support:
                support[row["id"]] = support[row["id"]][:-1]
            return result

        with patch("paperflow.application.study", side_effect=missing):
            _, _, fallback = checked_generate(data, options=OPTIONS, profile=FOCUS)
            self.assertFalse(fallback["study"]["removed"])
            self.assertIn("fallback", [issue["code"] for issue in fallback["issues"]])

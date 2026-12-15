import shutil
import unittest
from dataclasses import replace
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.editorial import enumeration_basis
from paperflow.mobile import write
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, study
from tools.compare_compression import check_restoration, measure

FOCUS = Profile(compression="focus")
LEAD = "Our survey compares Atlas and Beacon across the same regions."
CUE = "Atlas and Beacon differ in two respects."
FIRST = "First, Atlas uses photographs whereas Beacon uses weather reports."
SECOND = "Second, Beacon samples the coast whereas Atlas samples the valleys."
LAST = "The difference disappeared in the winter months."


def document(*texts):
    with pdf.open() as doc:
        page = doc.new_page(width=680, height=720)
        write(page, 32, 48, "1. Survey design", 18)
        for i, text in enumerate(texts):
            write(page, 32, 100 + i * 15, text, 11)
        doc.subset_fonts()
        return doc.tobytes()


class EnumerationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler")
    def test_restore_audit_detects_wrong_page_and_missing_text(self):
        data = document(LEAD, CUE, FIRST, SECOND, LAST)
        result = measure(data, verify_restoration=True)
        self.assertEqual(
            result["restoration"],
            {"checked_pages": 1, "checked_crops": 0, "restored_sentences": 1},
        )
        _, _, report = checked_generate(
            data, options=StudyOptions(concise=True), profile=FOCUS
        )
        (row,) = report["study"]["removed"]
        with self.assertRaisesRegex(ValueError, "source page"):
            check_restoration(data, [dict(row, page=2)])
        with (
            patch(
                "tools.compare_compression.pages",
                side_effect=[["complete"], ["partial"]],
            ),
            self.assertRaisesRegex(ValueError, "PDF text"),
        ):
            check_restoration(data, [row])
        self.assertEqual(check_restoration(data, [])["checked_pages"], 0)

    def test_qualified_comparison_remains_even_with_an_ordered_list(self):
        self.assertEqual(enumeration_basis(CUE, [LEAD], [FIRST, SECOND]), (-1, 1, 2))
        for cue, items in [
            (CUE.replace("two", "three"), [FIRST, SECOND]),
            (CUE[:-1] + " only at low tide.", [FIRST, SECOND]),
            (CUE, [SECOND, FIRST]),
            (CUE, [FIRST, FIRST]),
            (CUE, [FIRST, SECOND, "Third, the collectors differ."]),
            (CUE, [FIRST, SECOND[:-1]]),
            (CUE, [FIRST, SECOND.replace("Beacon", "Satellite")]),
            (
                CUE,
                [
                    FIRST,
                    "Second, Atlas and Beacon sampled together whereas Delta worked alone.",
                ],
            ),
            (CUE, [FIRST, "Second, Atlas and Beacon measured the same temperature."]),
            (
                "The two methods differ in two ways.",
                [FIRST, SECOND.replace("Beacon", "Satellite")],
            ),
        ]:
            with self.subTest(cue=cue, items=items):
                self.assertFalse(enumeration_basis(cue, [LEAD], items))

    def test_study_toggles_retain_evidence_and_do_not_test_list_counts(self):
        data = document(LEAD, CUE, FIRST, SECOND, LAST)
        for options in (
            StudyOptions(concise=True),
            StudyOptions(True, True, True, True),
        ):
            _, out, report = checked_generate(data, options=options, profile=FOCUS)
            (row,) = report["study"]["removed"]
            self.assertEqual(row["text"], CUE)
            self.assertEqual([s["text"] for s in row["support"]], [LEAD, FIRST, SECOND])
            self.assertNotIn(CUE, [e["text"] for e in report["study"]["evidence"]])
            for name in ("reading", "concise"):
                with pdf.open(stream=out[name].data) as doc:
                    text = "".join(doc[0].get_text().split())
                    self.assertEqual("".join(CUE.split()) in text, name == "reading")
                    for kept in [LEAD, FIRST, SECOND, LAST]:
                        self.assertIn("".join(kept.split()), text)
            for profile in (Profile(), replace(FOCUS, keep=(row["id"],))):
                _, _, report = checked_generate(data, options=options, profile=profile)
                self.assertFalse(report["study"]["removed"])

    def test_keep_if_the_authors_text_is_split_or_unverified(self):
        for separate in (True, False):
            lines = [LEAD, CUE, FIRST, SECOND]
            if not separate:
                lines = [" ".join(lines)]
            blocks = tuple(
                Block(
                    str(n),
                    "paragraph",
                    line,
                    (str(n),),
                    SourceAnchor(1, (12, 30, 600, 65)),
                )
                for n, line in enumerate(lines)
            )
            plan = Plan()
            study(
                Paper("Survey", blocks),
                StudyOptions(concise=True),
                profile=FOCUS,
                plan=plan,
                supported=None if separate else lambda s: s.text != SECOND,
            )
            self.assertFalse(plan.removed)

    def test_corrupt_support_triggers_atomic_restoration(self):
        def wrong_order(*args, **kwargs):
            result = study(*args, **kwargs)
            plan = kwargs["plan"]
            (uid,) = plan.removed
            plan.cut_support[uid] = tuple(reversed(plan.cut_support[uid]))
            return result

        with patch("paperflow.application.study", side_effect=wrong_order):
            _, _, report = checked_generate(
                document(LEAD, CUE, FIRST, SECOND, LAST),
                options=StudyOptions(concise=True),
                profile=FOCUS,
            )
        self.assertTrue(report["study"]["restored"])
        self.assertFalse(report["study"]["removed"])
        self.assertIn("fallback", [i["code"] for i in report["issues"]])

    def test_named_chinese_list_requires_topic_order_and_both_descriptions(self):
        lead = "研究组比较了不同地形中植被测量的误差。"
        cue = "我们考虑了两种方式来实现植被测量：人工观测和航拍观测。"
        left = "在人工观测中，每个测点由专人记录。"
        right = "另一种航拍观测中，研究人员使用无人机采集图像。"
        for title, prev, a, b, expected in (
            (cue, lead, left, right, True),
            (cue, lead, right, left, False),
            (cue, lead, left, right.replace("航拍", "卫星"), False),
            (cue, lead.replace("植被", "地形"), left, right, False),
            (cue.replace("两种", "仅有两种"), lead, left, right, False),
        ):
            _, _, report = checked_generate(
                document(prev, title, a, b),
                options=StudyOptions(concise=True),
                profile=FOCUS,
            )
            self.assertEqual(
                [x["text"] for x in report["study"]["removed"]],
                [title] if expected else [],
            )

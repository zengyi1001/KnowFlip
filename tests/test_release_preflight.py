import unittest

import pymupdf as pdf

from paperflow import Block, SourceAnchor
from paperflow.application import checked_generate
from paperflow.parser import PDFParser
from paperflow.quality import decision_audit
from paperflow.study import Plan, Sentence, StudyOptions, classify, protection_signals
from tools.section_review import locations, section


def journal(*, count=8, break_at=None, alternate=True):
    with pdf.open() as doc:
        for n in range(count):
            page = doc.new_page(width=550, height=750)
            folio = str(51 + n + (n == break_at))
            left, right = (
                (folio, "The ecology of northern islands")
                if (n % 2 or not alternate)
                else ("C. Møller & J. Davis", folio)
            )
            page.insert_text((50, 46), left, fontsize=9)
            page.insert_text(
                (500 - pdf.get_text_length(right, fontsize=9), 46), right, fontsize=9
            )
            page.insert_text(
                (50, 96),
                f"Bird migration is observed in region {n + 1} during spring.",
                fontsize=11,
            )
        return doc.tobytes()


class ReleasePreflight(unittest.TestCase):
    def test_offset_journal_headers_do_not_become_sections(self):
        paper, _, report = checked_generate(
            journal(), options=StudyOptions(concise=True)
        )
        self.assertEqual(sum(b.kind == "running_header" for b in paper.blocks), 8)
        for name in ("reading", "concise"):
            headers = report["outputs"][name]["running_headers"]
            self.assertEqual(
                sorted(v["source"] for v in headers.values()), list(range(1, 9))
            )
            for entry in headers.values():
                self.assertIn(str(entry["source"] + 50), entry["text"])

    def test_gap_short_run_or_fixed_side_cannot_confirm_offset(self):
        for args in ({"count": 7}, {"break_at": 3}, {"alternate": False}):
            with self.subTest(args=args):
                paper = PDFParser().parse(journal(**args))
                self.assertFalse(any(b.kind == "running_header" for b in paper.blocks))

    def test_reasons_overlap_without_changing_levels(self):
        for text, expected in (
            (
                "in a rural population [9]",
                {"句界或完整性待核对", "含数字", "引文或括号标记"},
            ),
            ("Only the forest had 17 species.", {"限定、否定或不确定性", "含数字"}),
            ("在干燥环境中，观测值可能下降。", {"限定、否定或不确定性", "观察或变化"}),
            ("The value of x_(i) ≠ y.", {"数学符号或上下标", "逻辑标记或证明用语"}),
        ):
            with self.subTest(text=text):
                signals = list(protection_signals(text))
                self.assertTrue(expected.issubset(signals))
                self.assertEqual(
                    classify(Sentence(Block("p", "paragraph", text), text, 0)),
                    ("P1", signals[0]),
                )

    def test_audit_preserves_reference_from_filtered_sentence(self):
        b = Block(
            "b",
            "paragraph",
            "The temperature dropped. This matters.",
            anchor=SourceAnchor(2, (1, 2, 3, 4)),
        )
        plan = Plan(decisions={"b:1": ("P1", "小结或闪卡依据")})
        audit = decision_audit([b], plan)
        self.assertEqual(audit["sentences"]["b:1"]["referenced_by"], ["b:2"])
        self.assertEqual(audit["signals"]["后句可能指代本句"], 1)
        self.assertNotIn(b.text, str(audit))

    def test_both_sources_in_a_shared_page(self):
        meta = {"origins": [1, 2, 3], "continuations": {"1": {"page": 2}}}
        self.assertEqual(locations(meta), {1: [1], 2: [1, 2], 3: [3]})
        meta["continuations"]["1"]["page"] = 3
        with self.assertRaises(ValueError):
            locations(meta)

    def test_section_excludes_generated_content_but_preserves_non_text(self):
        anchor = SourceAnchor(1, (0, 0, 50, 50))
        items = [
            Block(str(i), kind, "Text.", anchor=anchor)
            for i, kind in enumerate(
                [
                    "heading",
                    "paragraph",
                    "running_header",
                    "summary",
                    "formula",
                    "heading",
                    "heading",
                ]
            )
        ]
        rows = section(items, "0", "5")
        self.assertEqual([r["id"] for r in rows], ["0", "1:1", "4"])
        self.assertTrue(all(r["label"] is None for r in rows))
        with self.assertRaises(ValueError):
            section(items, "0", "6")

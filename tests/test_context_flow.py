import unittest
from dataclasses import replace
from unittest.mock import patch

import pymupdf as pdf
from test_editorial import FOCUS, OPTIONS, render, source
from test_script_pairs import wide_prose

from paperflow import ConversionError
from paperflow.application import checked_generate
from paperflow.mobile import write
from paperflow.profile import Profile
from paperflow.salience import AUTO, contexts, role
from paperflow.study import Sentence
from tools.evaluate_pdf import source_text
from tools.verify_details import matches_source_ink

ROWS = (
    "#1. River systems",
    "We measured seasonal flooding in seven regions.",
    "The coastal drainage network spans the entire region.",
    "The coastal drainage network is explained below.",
    "For example, the coastal drainage network includes marshes and ponds.",
    "Flooding rose by 12 percent in the coastal drainage network.",
    "The main result applies only to coastal catchments.",
    "The coastal drainage network joins three isolated river basins.",
)


class ContextSelection(unittest.TestCase):
    def test_retained_anchors_and_document_bound_review(self):
        raw = render(*ROWS)

        def run(profile, data=raw):
            return checked_generate(data, options=OPTIONS, profile=profile)[2]["study"]

        before = run(FOCUS)
        self.assertFalse(before["removed"])
        (item,) = before["suggestions"]
        self.assertEqual(item["text"], ROWS[4])
        self.assertTrue(item["support"])
        selected = replace(FOCUS, omit=(item["choice"],))
        after = run(selected)
        (cut,) = after["removed"]
        self.assertEqual(cut["text"], item["text"])
        self.assertEqual(cut["support"], item["support"])
        self.assertEqual(
            after["body_chars"] - after["retained_chars"], len(item["text"])
        )
        self.assertFalse(run(replace(selected, keep=(item["id"],)))["removed"])
        self.assertFalse(run(replace(selected, compression="safe"))["removed"])
        self.assertFalse(
            run(selected, render(*ROWS, "The collection covers eight seasons."))[
                "removed"
            ]
        )
        with self.assertRaises(ConversionError):
            Profile.parse({"omit": [item["id"]]})

    def test_rank_is_bounded_and_scope_is_not_a_guide(self):
        paper = source(*ROWS)
        sentences = [Sentence(b, b.text, 0) for b in paper.blocks[1:]]
        graph = dict(contexts(sentences))
        c = graph[sentences[2].uid]
        self.assertTrue(c.anchors)
        self.assertEqual(role(ROWS[3], c), AUTO)
        self.assertNotEqual(
            role("We now turn to drainage under severe drought.", c), AUTO
        )
        self.assertNotEqual(
            role("We now turn to the case when flooding occurs.", c), AUTO
        )
        self.assertIsNone(role(ROWS[6], c))
        repeated = [
            Sentence(replace(s.block, id=str(i)), s.text, 0)
            for i, s in enumerate(sentences * 23)
        ]
        ids = [uid for uid, _ in contexts(repeated)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), len(repeated))

    def test_approved_context_remains_subject_to_verification(self):
        raw = render(*ROWS[:4], *ROWS[5:])
        before = checked_generate(raw, options=OPTIONS, profile=FOCUS)[2]["study"]
        (item,) = before["suggestions"]
        selected = replace(FOCUS, omit=(item["choice"],))
        study = checked_generate(raw, options=OPTIONS, profile=selected)[2]["study"]
        self.assertEqual(study["removed"][0]["choice"], item["choice"])
        with patch("paperflow.quality.secondary_material", return_value=()):
            report = checked_generate(raw, options=OPTIONS, profile=selected)[2]
        self.assertIn("fallback", [r["code"] for r in report["issues"]])
        self.assertFalse(report["study"]["removed"])


class SourceInk(unittest.TestCase):
    def test_parenthesized_index_and_literal(self):
        with pdf.open() as doc:
            page = doc.new_page()
            x = write(page, 36, 60, "We study the coefficient T", 12)
            x = write(page, x, 63, "(n)", 8)
            write(page, x, 60, " in the model.", 12)
            write(page, 36, 100, "Literal code T_((n)) is retained.", 12)
            paper, outputs, report = checked_generate(doc.tobytes(), options=OPTIONS)
        self.assertTrue(paper.blocks[0].has_scripts)
        self.assertFalse(paper.blocks[1].has_scripts)
        self.assertEqual(source_text("T_((n))"), "T(n)")
        for name, artifact in outputs.items():
            self.assertEqual(report["outputs"][name]["verified_scripts"], 1)
            with pdf.open(stream=artifact.data) as d:
                self.assertIn("T_((n))", "".join(d[0].get_text().split()))
                visible = "".join(
                    chr(c[0]) for s in d[0].get_texttrace() for c in s["chars"]
                )
                self.assertIn("T(n)", visible)
                self.assertIn("T_((n))", visible)

    def test_multi_level_subscript_keeps_ink(self):
        with pdf.open() as doc:
            page = doc.new_page()
            write(
                page,
                36,
                135,
                "This paragraph provides the surrounding context for the equation.",
                12,
            )
            x = write(page, 36, 60, "The term in this calculation is X", 12)
            x = write(page, x, 63, "a", 8)
            x = write(page, x, 65, "i", 5)
            write(page, x, 60, " and it is compared to another coefficient.", 12)
            paper, _, _ = checked_generate(doc.tobytes())
            self.assertTrue(any(b.kind == "formula" for b in paper.blocks))

    def test_stacked_ink_rejects_missing_or_reordered_strips(self):
        raw = wide_prose()
        with patch(
            "paperflow.parser.preserve_pairs", side_effect=lambda items, *_, **kw: items
        ):
            paper, out, report = checked_generate(raw, options=OPTIONS)
        with pdf.open(stream=raw) as original:
            for name, artifact in out.items():
                n, rows = next(iter(report["outputs"][name]["crop_areas"].items()))
                crop = rows[0]
                self.assertGreater(len(crop["flow"]), 1)
                block = next(b for b in paper.blocks if b.id == crop["id"])
                anchor = {"bbox": block.anchor.bbox, "formula_clip": block.formula_clip}
                with pdf.open(stream=artifact.data) as d:
                    target = d[int(n) - 1].get_image_info(hashes=True)
                    self.assertTrue(
                        matches_source_ink(original[0], target, anchor, crop)
                    )
                    for flow in (crop["flow"][1:], crop["flow"][::-1], []):
                        self.assertFalse(
                            matches_source_ink(
                                original[0], target, anchor, dict(crop, flow=flow)
                            )
                        )

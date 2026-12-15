import hashlib
import unittest
from dataclasses import replace

import pymupdf as pdf
from test_editorial import FOCUS, OPTIONS, cuts, source

from paperflow import Block, Paper, SourceAnchor
from paperflow.mobile import CROP_WIDTH, Layout, MobilePDF
from paperflow.parser import isolated_accent
from paperflow.study import Plan, study


class ReadingTests(unittest.TestCase):
    def test_wide_equation_does_not_depend_on_spare_page_space(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text((42, 64), "a+b=c")
            original = doc.tobytes()
        block = Block(
            "a", "formula", "a+b=c", ("a",), SourceAnchor(1, (40, 40, 440, 72))
        )
        for size in (11, 13, 15):
            output = MobilePDF(original, Layout(size=size)).render(
                Paper(
                    "Test", (block,), source_hash=hashlib.sha256(original).hexdigest()
                )
            )
            with pdf.open(stream=output.data) as d:
                image = pdf.Rect(d[0].get_image_info()[0]["bbox"])
                self.assertGreater(image.width, CROP_WIDTH - 5)
                self.assertGreaterEqual(image.x0, 7.99)
                self.assertLessEqual(image.x1, 312.01)

    @unittest.skipUnless(hasattr(pdf, "TEXT_ACCURATE_BBOXES"), "requires glyph bounds")
    def test_accent_requires_aligned_glyphs_and_clear_edges(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text((120, 70), "¯", fontsize=10)
            page.insert_text((120, 72), "F", fontname="tiro", fontsize=10)

            def span(text, x, y, right):
                return {
                    "text": text,
                    "origin": (x, y),
                    "size": 10,
                    "font": "Roman",
                    "flags": 0,
                    "bbox": (x, y - 8, right, y + 2),
                }

            spans = [
                span("Our measurements", 24, 72, 115),
                span(" ", 115, 72, 120),
                span("¯", 120, 70, 126),
                span("F", 120, 72, 126),
                span(" ", 126, 72, 132),
                span("are useful", 132, 72, 200),
            ]
            rect = pdf.Rect(24, 62, 200, 74)
            self.assertIsNone(
                isolated_accent(
                    page, [*spans[:3], dict(spans[3], text="G"), *spans[4:]], rect
                )
            )
            found = isolated_accent(page, spans, rect)
            self.assertIsNotNone(found)
            _, box = found
            page.draw_line((115, 69), (121, 69), width=1)
            self.assertIsNone(isolated_accent(page, spans, rect))
            self.assertLess(box.width, 20)


class StructuralCuts(unittest.TestCase):
    def test_run_in_labels_are_ordered_verified_and_reversible(self):
        rows = (
            "#1 Instrumentation",
            "Sensor array: the hardware captures signals at regular intervals.",
            "The sensor array supports two features: sampling and logging.",
            "Sampling. The array samples the optical channels at a fixed frequency.",
            "Logging. The array stores a timestamp with each new observation.",
            "The measurements vary across seasons.",
        )
        plan = Plan()
        study(source(*rows), OPTIONS, plan=plan, profile=FOCUS)
        self.assertEqual(plan.removed, {"2:1"})
        self.assertEqual(plan.cut_support["2:1"], ("1:1", "3:1", "4:1"))
        for change in [
            rows[:4],
            (*rows[:3], rows[4], rows[3]),
            (*rows[:3], rows[3].replace("samples", "cannot sample"), *rows[4:]),
            (*rows[:2], rows[2].replace("two", "three"), *rows[3:]),
            (*rows[:4], "#2 Other", *rows[4:]),
        ]:
            self.assertFalse(cuts(*change))
        self.assertFalse(cuts(*rows, supported=lambda s: s.text != "Sampling."))
        for profile in (
            replace(FOCUS, keep=("2:1",)),
            replace(FOCUS, compression="safe"),
        ):
            plan = Plan()
            study(source(*rows), OPTIONS, plan=plan, profile=profile)
            self.assertFalse(plan.removed)

    def test_all_child_sections_must_match_in_order(self):
        rows = (
            "#1 Study area",
            "We recorded temperatures in two seasons.",
            "The rest of this section presents the study area. Section 1.1 covers the rivers; and Section 1.2 discusses the coast.",
            "#1.1 Rivers",
            "River water was sampled at noon.",
            "#1.2 Coast",
            "Coastal readings were collected in the evening.",
        )
        self.assertEqual(cuts(*rows), {"2:1"})
        for constraint in (
            "from the bottom up",
            "in reverse order",
            "from north to south",
            "only at high tide",
        ):
            self.assertFalse(
                cuts(
                    *rows[:2],
                    rows[2].replace("area.", f"area {constraint}."),
                    *rows[3:],
                )
            )
        for change in [
            rows[:5],
            (*rows, "#1.3 Islands"),
            (*rows, "#1.2 Duplicate"),
            (*rows[:2], rows[2].replace("area.", "area only in winter."), *rows[3:]),
            (*rows[:3], rows[5], rows[4], rows[3], rows[6]),
        ]:
            self.assertFalse(cuts(*change))
        self.assertFalse(cuts(*rows, supported=lambda s: "coast" not in s.text))

    def test_qualified_results_require_both_title_and_affirmative_evidence(self):
        rows = (
            "#1 Introduction",
            "Our fieldwork took place in a mountain valley.",
            "We also monitored the adjacent floodplain.",
            "The paper is organized as follows.",
            "Section 2 presents the methods.",
            "Section 3 reports the experimental measurement results.",
            "#2 Methods",
            "We sampled eight streams during the dry season.",
            "#3 Experimental results",
            "Table 3 presents the measured values of water temperature.",
        )
        self.assertIn("5:1", cuts(*rows))
        for replacement in (
            "Table 3 presents the measured values of a hypothetical example.",
            "Table 3 reports no measured values.",
            "Table 3 presents the simulated values of water temperature.",
        ):
            self.assertNotIn("5:1", cuts(*rows[:-1], replacement))
        self.assertNotIn("5:1", cuts(*rows[:-1], "#4 Examples", rows[-1]))
        self.assertNotIn("5:1", cuts(*rows, supported=lambda s: s.text != rows[-1]))

    def test_only_a_confirmed_final_heading_closes_a_roadmap(self):
        rows = (
            "#1 Introduction",
            "We measured temperatures throughout the year.",
            "The instruments are described in Section 2. Section 3 concludes the article.",
            "#2 Instruments",
            "We used infrared sensors for all measurements.",
            "#3 Conclusions",
            "The fluctuations were larger at night.",
        )
        self.assertIn("2:2", cuts(*rows))
        self.assertFalse(cuts(*rows, "#4 Additional work"))
        self.assertFalse(cuts(*rows[:-2], "#3 Open questions", rows[-1]))
        self.assertFalse(cuts(*rows[:2], rows[2].replace("2.", "1."), *rows[3:]))


class EquationFragments(unittest.TestCase):
    def test_detached_limits_share_the_display_and_do_not_cross_prose(self):
        from paperflow.parser import join_display_fragments
        from paperflow.quality import stray_math

        expr = (pdf.Rect(50, 90, 360, 111), "formula", "s = a + b")
        parts = [
            (pdf.Rect(x, 105, x + 5, 117), "paragraph", value)
            for x, value in [(80, "2"), (112, "3α")]
        ]
        items = [expr, *parts]
        blocks = [
            Block(str(i), k, t, anchor=SourceAnchor(1, tuple(r)))
            for i, (r, k, t) in enumerate(items)
        ]
        self.assertEqual(list(stray_math(blocks)), blocks[1:])
        self.assertEqual(
            join_display_fragments(items),
            [(pdf.Rect(50, 90, 360, 117), "formula", "s = a + b\n2\n3α")],
        )
        for obstacle in (
            (pdf.Rect(70, 112, 100, 120), "caption", "Label"),
            (pdf.Rect(39, 114, 61, 125), "paragraph", "However"),
        ):
            mixed = [*items, obstacle]
            self.assertEqual(join_display_fragments(mixed), mixed)
        outside = (pdf.Rect(70, 115, 76, 126), "paragraph", "2")
        self.assertEqual(join_display_fragments([expr, outside]), [expr, outside])
        foreign = replace(blocks[1], anchor=SourceAnchor(2, blocks[1].anchor.bbox))
        self.assertFalse(list(stray_math([blocks[0], foreign])))

    def test_stacked_radical_bridges_only_the_same_math_row(self):
        from paperflow.parser import join_display_fragments

        a = (pdf.Rect(20, 40, 98, 72), "formula", "L = ∫")
        root = (pdf.Rect(102, 42, 142, 70), "paragraph", "dz\np")
        b = (pdf.Rect(115, 53, 230, 74), "formula", "x^(2) + z")
        self.assertEqual(len(join_display_fragments([a, root, b])), 1)
        self.assertEqual(
            len(join_display_fragments([a, root, (b[0] + (0, 35, 0, 35), *b[1:])])), 2
        )
        self.assertEqual(
            len(join_display_fragments([a, (root[0], "paragraph", "Next"), b])), 3
        )

    def test_quantified_left_side_is_part_of_the_cases(self):
        from paperflow.parser import join_cases

        lhs = (pdf.Rect(50, 48, 138, 59), "paragraph", "active ≔∀i∈I.")
        body = (pdf.Rect(150, 30, 320, 70), "formula", "ready\notherwise")
        brace = (pdf.Rect(140, 64, 150, 75), "paragraph", "{")
        self.assertEqual(
            join_cases([body, lhs, brace]),
            [
                (
                    pdf.Rect(50, 30, 320, 75),
                    "formula",
                    "active ≔∀i∈I.\n{\nready\notherwise",
                )
            ],
        )
        self.assertEqual(
            len(join_cases([body, (lhs[0], "paragraph", "The result."), brace])), 3
        )

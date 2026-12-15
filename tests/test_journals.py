import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import Layout, MobilePDF, wrap
from paperflow.parser import (
    block_text,
    join_math_words,
    join_overlapping_formulas,
    justified_prose,
    math_lines,
    page_items,
    reading_order,
    separate_math_prose,
    stacked_mark,
    unify_graphics,
)
from paperflow.study import (
    Plan,
    Sentence,
    StudyOptions,
    classify,
    study,
    study_end,
    vocabulary,
)
from tools.evaluate_pdf import normalize, order_diagnostics, reading_order_checks
from tools.real_benchmark import cohort, prepare
from tools.verify_details import check_accents, check_formulas


def journal():
    with pdf.open() as doc:
        for n in range(3):
            p = doc.new_page(width=500, height=600)
            p.insert_text(
                (45, 70), "The observations concern precipitation over the lake."
            )
            p.insert_text(
                (60, 250), "The estimate increased by 14% in the eastern basin."
            )
            p.insert_text(
                (75, 450),
                "ACME 2024",
                fontsize=64,
                morph=(pdf.Point(75, 450), pdf.Matrix(45)),
                fill_opacity=0.1,
            )
            p.insert_text((30, 560), "Copyright Scientific Society", fontsize=8)
            p.insert_text((450, 588), str(n + 171), fontsize=8)
        return doc.tobytes()


class Journals(unittest.TestCase):
    def test_watermark_and_offset_page_number_do_not_copy_body(self):
        edition, outputs, report = checked_generate(journal())
        self.assertEqual(report["outputs"]["reading"]["verified_crops"], 0)
        self.assertEqual(sum(b.kind == "running_note" for b in edition.blocks), 3)
        with pdf.open(stream=outputs["reading"].data) as doc:
            for i in range(3):
                text = " ".join(doc[i].get_text().split())
                self.assertEqual(text.count("ACME 2024"), 1)
                self.assertEqual(text.count("eastern basin"), 1)
                self.assertIn(f"刊页 {171 + i}", text)
                self.assertIn(f"原文第 {1 + i} 页", text)
                self.assertEqual(doc[i].get_links()[0]["page"], 3 + i)

    def test_short_running_notes_do_not_get_a_page_to_themselves(self):
        source = journal()
        anchor = SourceAnchor(1, (30, 40, 400, 460))
        for kind in ("paragraph", "recovered_text"):
            rows = (
                Block("body", kind, ("ordinary " * 96).strip(), ("body",), anchor),
                Block("note1", "running_note", "Annual meeting", ("note1",), anchor),
                Block(
                    "note2",
                    "running_note",
                    "Copyright Scientific Society",
                    ("note2",),
                    anchor,
                ),
            )
            paper = Paper(
                "Example", rows, source_hash=hashlib.sha256(source).hexdigest()
            )
            writer = MobilePDF(source)
            writer.render(paper)
            self.assertEqual(len(writer.trace), 2)
            self.assertEqual(writer.trace[-1].ids, ["body", "body", "note1", "note2"])
            self.assertEqual(
                " ".join(" ".join(pg.lines) for pg in writer.trace).count("ordinary"),
                96,
            )

    def test_diagonal_bounding_box_cannot_mask_a_lost_sentence(self):
        def broken(page):
            return [item for item in page_items(page) if "eastern basin" not in item[2]]

        with patch("paperflow.parser.page_items", broken):
            _, _, report = checked_generate(journal())
        self.assertTrue(report["inventory_before_fallback"]["uncovered_word_centers"])
        self.assertEqual(
            [i["pages"] for i in report["issues"] if i["code"] == "page_fallback"],
            [[1, 2, 3]],
        )

    def test_math_extension_overlay_needs_ink_overlap_not_a_specific_letter(self):
        mark = {
            "text": " b",
            "font": "CMEX10",
            "size": 10,
            "origin": (51, 50),
            "bbox": (51, 42, 56, 52),
        }
        base = {
            "text": "m",
            "font": "CMMI10",
            "size": 10,
            "origin": (50, 50),
            "bbox": (50, 42, 59, 52),
        }

        def detected(a, b=base):
            return stacked_mark({"spans": [a, b]})

        self.assertTrue(detected(mark))
        self.assertTrue(detected(dict(mark, text="x", font="ABCDEF+LMEX10")))
        self.assertTrue(detected(dict(mark, text="\u0302", font="Other")))
        for change in (
            {"font": "Times-Roman"},
            {"bbox": (45, 42, 50.5, 52)},
            {"text": "  "},
            {"origin": (51, 20)},
            {"bbox": (51, 42, 51, 49)},
        ):
            self.assertFalse(detected(dict(mark, **change)))
        self.assertFalse(
            stacked_mark(
                {"spans": [{"text": "A coo\u0308perative study of the fo\u0302ret."}]}
            )
        )

    def test_wide_accent_line_is_excluded_from_study_and_rendered_as_ink(self):
        with pdf.open() as doc:
            p = doc.new_page()
            p.insert_text(
                (40, 60), "We study measurements of the river sediment over time."
            )
            p.insert_text((40, 76), "The final estimates are")
            p.insert_text((158, 76), "b", fontname="cour")
            p.insert_text((156, 76), "m", fontname="tiro")
            p.insert_text((168, 76), "and the estimates are unbiased.")
            p.insert_text((40, 92), "Annual rainfall increased by ten percent.")
            data = doc.tobytes()
        original = pdf.Page.get_text

        def as_tex(page, *args, **kwargs):
            result = original(page, *args, **kwargs)
            if isinstance(result, dict):
                for block in result.get("blocks", []):
                    for line in block.get("lines", []):
                        for span in line["spans"]:
                            if (
                                span.get("font") == "Courier"
                                and span.get("text", "").strip() == "b"
                            ):
                                span["font"] = "CMEX10"
                            elif span.get("text", "").strip() == "m":
                                span["font"] = "CMMI10"
            return result

        with patch.object(pdf.Page, "get_text", as_tex):
            edition, outputs, report = checked_generate(
                data,
                options=StudyOptions(vocabulary=True, summaries=True, concise=True),
            )
        self.assertEqual(
            [b.kind for b in edition.blocks],
            ["math_context", "math_context", "formula", "math_context", "math_context"],
        )
        self.assertFalse(report["study"]["removed"])
        self.assertFalse(report["study"]["evidence"])
        expected = sum(len(b.text) for b in edition.blocks if b.kind == "math_context")
        self.assertEqual(report["study"]["body_chars"], expected)
        self.assertEqual(report["study"]["retained_chars"], expected)
        for name in ("reading", "concise"):
            self.assertEqual(report["outputs"][name]["verified_crops"], 1)
            with pdf.open(stream=outputs[name].data) as target:
                text = " ".join(target[0].get_text().split())
                self.assertIn("measurements of the river sediment", text)
                self.assertIn("Annual rainfall", text)
                self.assertEqual(text.count("final estimates"), 1)
                self.assertEqual(text.count("estimates are unbiased"), 1)
                self.assertNotIn("bm", text)
                rect = pdf.Rect(report["outputs"][name]["crop_areas"]["1"][0]["box"])
                lead = target[0].search_for("final estimates")[0]
                trail = target[0].search_for("and the")[0]
                self.assertLess(lead.x1, rect.x0)
                self.assertGreater(trail.x0, rect.x1)
                self.assertLess(abs(lead.y0 - trail.y0), 1)
                self.assertLess(rect.width, 36)

        with TemporaryDirectory() as folder, patch.object(pdf.Page, "get_text", as_tex):
            root = Path(folder)
            original_pdf = root / "original.pdf"
            original_pdf.write_bytes(data)
            document = root / "reading.json"
            document.write_text(edition.to_json())
            reading = root / "study.pdf"
            reading.write_bytes(outputs["reading"].data)
            reading.with_suffix(".concise.pdf").write_bytes(outputs["concise"].data)

            def audit():
                return check_accents(original_pdf, reading, document, report, 1)

            def all_formulas():
                return check_formulas(original_pdf, reading, document, report)

            self.assertEqual(
                all_formulas()["reading_formula_pixels"], {"total": 1, "failed": []}
            )
            checks = audit()
            self.assertEqual(checks["reading_accents"], {"total": 1, "failed": []})
            self.assertFalse(checks["source_accents"]["failed"])
            self.assertFalse(checks["concise_accents"]["failed"])
            # Report digest alone cannot establish what the PDF displays.
            crop = report["outputs"]["reading"]["crop_areas"]["1"][0]
            scale = crop["scale"]
            crop["scale"] *= 0.9
            self.assertEqual(audit()["reading_accents"]["failed"], ["1/1"])
            self.assertEqual(
                all_formulas()["reading_formula_pixels"]["failed"], [crop["id"]]
            )
            crop["scale"] = scale
            crop["box"][0] += 4
            self.assertEqual(audit()["reading_accents"]["failed"], ["1/1"])
            report["outputs"]["concise"]["crop_areas"]["1"].clear()
            self.assertEqual(audit()["concise_accents"]["failed"], ["1/1"])
            self.assertEqual(
                all_formulas()["concise_formula_pixels"]["failed"], [crop["id"]]
            )
            report["study"]["proofs"] = [{"blocks": [crop["id"]]}]
            self.assertNotIn("concise_formula_pixels", all_formulas())
            report["outputs"]["reading"]["crop_areas"]["1"].append(crop)
            self.assertEqual(
                all_formulas()["reading_formula_pixels"]["failed"], [crop["id"]]
            )

    def test_prose_around_math_requires_a_real_clear_seam(self):
        def row(text, y):
            bbox = (20, y, 250, y + 12)
            return {
                "dir": (1.0, 0.0),
                "bbox": bbox,
                "spans": [
                    {
                        "font": "Helvetica",
                        "text": text,
                        "bbox": bbox,
                        "origin": (20, y + 10),
                        "size": 10,
                        "flags": 0,
                    }
                ],
            }

        lines = [
            row("Several trials were conducted.", 40),
            row("ˆV = 0", 51),
            row("Lower bounds remain valid.", 64),
        ]
        box = pdf.Rect(20, 40, 250, 76)
        item = (box, "formula", block_text(lines))
        with pdf.open() as doc:
            page = doc.new_page()

            def split(paths=()):
                return list(
                    separate_math_prose(page, [item], [{"lines": lines}], paths)
                )

            pieces = split()
            self.assertEqual(
                [p[1] for p in pieces], ["math_context", "formula", "math_context"]
            )
            self.assertEqual("\n".join(p[2] for p in pieces), item[2])
            self.assertEqual(pieces[1][0], pdf.Rect(20, 53, 250, 64))
            self.assertEqual(split([{"rect": pdf.Rect(40, 44, 50, 58)}]), [item])
            page.draw_line((50, 52), (70, 52))
            page.draw_line((30, 65), (50, 65))
            self.assertEqual(split(), [item])
            self.assertEqual(box.y0, 40)

    def test_inline_math_flows_at_all_phone_sizes_without_hiding_neighbors(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text((40, 76), "A wider sample of estimates")
            page.insert_text((185, 76), "¯")
            page.insert_text((185, 78), "V", fontname="tiro")
            page.insert_text((199, 78), "supports this interpretation of the results.")
            data = doc.tobytes()
        for size in (11, 13, 15):
            with self.subTest(size=size):
                edition, outputs, report = checked_generate(
                    data,
                    layout=Layout(size=size, spacing=1.4, originals=False),
                    options=StudyOptions(concise=True),
                )
                self.assertEqual(
                    [b.kind for b in edition.blocks],
                    ["math_context", "formula", "math_context"],
                )
                for name in ("reading", "concise"):
                    info = report["outputs"][name]
                    self.assertEqual(info["verified_crops"], 1)
                    self.assertFalse(
                        any(
                            i["code"] in ("fallback", "page_fallback", "overlap")
                            for i in report["issues"]
                        )
                    )
                    with pdf.open(stream=outputs[name].data) as out:
                        text = normalize(out[0].get_text())
                        for phrase in (
                            "A wider sample of estimates",
                            "supports this interpretation of the results.",
                        ):
                            self.assertEqual(text.count(normalize(phrase)), 1)
                        self.assertNotIn("¯", text)
                        self.assertNotIn("V", text)

    def test_math_row_break_needs_an_unambiguous_intact_spelling(self):
        def context(uid, text, area, page=1):
            return Block(uid, "math_context", text, anchor=SourceAnchor(page, area))

        top = context("a", "Measure all ten-", (30, 30, 200, 41))
        bottom = context("b", "sors here.", (5, 42, 200, 55))
        sample = Block(
            "c",
            "paragraph",
            "The tensors agree.",
            anchor=SourceAnchor(2, (30, 40, 100, 70)),
        )
        merged = join_math_words([top, bottom, sample])
        self.assertEqual(merged[0].text, "Measure all tensors here.")
        self.assertEqual(merged[0].anchor.bbox, (5, 30, 200, 55))
        self.assertEqual(merged[1:], [sample])
        for items in [
            [top, bottom],
            [
                top,
                bottom,
                sample,
                context("d", "Both ten-sors occur.", (5, 60, 50, 70)),
            ],
            [top, context("b", "sors here.", (5, 42, 200, 55), 2), sample],
            [top, context("b", "sors here.", (225, 42, 360, 55)), sample],
            [top, context("b", "sors here.", (5, 100, 200, 113)), sample],
        ]:
            self.assertEqual(join_math_words(items), items)

    def test_inline_crop_excludes_neighbor_ink_only_beyond_clear_boundary(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text((40, 76), "A wider sample of estimates")
            page.insert_text((185, 76), "¯")
            page.insert_text((185, 78), "V", fontname="tiro")
            page.insert_text((199, 78), "supports this interpretation.")

            def formula():
                return next(
                    box for box, kind, _ in page_items(page) if kind == "formula"
                )

            box = formula()
            page.draw_line((186, box.y1 + 1), (192, box.y1 + 1), width=0.45)
            trimmed = formula()
            self.assertEqual(trimmed.y1, box.y1 - 1)
            self.assertEqual(trimmed.y0, box.y0)
            page.draw_line((186, box.y1), (192, box.y1), width=0.8)
            self.assertEqual(formula().y1, box.y1)

    def test_order_diagnostic_requires_each_context_and_keeps_strict_failure(self):
        source = "Initial find-\ning confirmed. Alpha. Second finding reported. Gamma."
        order = {"1": ["Alpha", "finding", "Gamma"]}
        intact = normalize(source.replace("-\n", ""))
        for text, explained in [
            (intact, True),
            (intact.replace("Initial", "Second"), False),
            (intact.replace("finding", "findingfinding", 1), False),
            (intact.replace("Gamma", ""), False),
            (
                intact.replace("Secondfindingreported.", "") + "Secondfindingreported.",
                False,
            ),
        ]:
            with self.subTest(text=text):
                checks = dict(
                    reading_order_checks(order, {1: text}, [normalize(source)])
                )
                result = {"failed": [k for k, ok in checks.items() if not ok]}
                order_diagnostics(order, {1: text}, [source], result)
                self.assertIn("1/2", result["failed"])
                self.assertEqual("1/2" in result["verified_line_breaks"], explained)
                self.assertEqual("1/2" in result["needs_review"], not explained)

    def test_tighter_math_crop_requires_a_clear_boundary(self):
        rows = [
            {
                "bbox": (20, 40, 170, 52),
                "spans": [
                    {
                        "text": "Surrounding prose.",
                        "size": 10,
                        "origin": (20, 50),
                        "flags": 0,
                    }
                ],
            },
            {
                "bbox": (20, 50.8, 170, 63),
                "spans": [{"text": "ˆV", "size": 10, "origin": (20, 61), "flags": 0}],
            },
        ]
        with pdf.open() as doc:
            page = doc.new_page()
            self.assertEqual(list(math_lines(rows, [], page))[1][0].y0, 53)
            page.draw_line((45, 52), (90, 52), width=1)
            self.assertAlmostEqual(
                list(math_lines(rows, [], page))[1][0].y0, 50.8, places=4
            )

    def test_stacked_notation_preserves_surrounding_searchable_text(self):
        for font in ("tiro", "helv"):
            with self.subTest(font=font), pdf.open() as doc:
                p = doc.new_page()
                p.insert_text((40, 60), "Some surrounding text for an equation.")
                p.insert_text((40, 75), "¯")
                p.insert_text(
                    (40, 78), "V represents the rate measured here.", fontname=font
                )
                p.insert_text((40, 94), "The measurement continued the next day.")
                p.insert_text((40, 155), "We sampled ~30 measurements in the region.")
                self.assertEqual(
                    [t[1] for t in page_items(p)],
                    ["math_context", "formula", "math_context", "paragraph"],
                )
                _, outputs, report = checked_generate(doc.tobytes())
                self.assertEqual(report["outputs"]["reading"]["verified_crops"], 1)
                with pdf.open(stream=outputs["reading"].data) as edition:
                    text = " ".join(edition[0].get_text().split())
                    self.assertIn("surrounding text", text)
                    self.assertIn("measurement continued", text)
                    self.assertNotIn("¯V", text)
                    self.assertIn("~30", text)

    def test_split_fraction_cannot_duplicate_the_preceding_row(self):
        def line(text, y):
            return {
                "bbox": (20, y, 210, y + 12),
                "spans": [
                    {"text": text, "size": 12, "flags": 0, "origin": (20, y + 10)}
                ],
            }

        rows = [
            line("¯V", 40),
            line("Unaffected sentence.", 58),
            line("Before the fraction", 76),
            line("Numerator", 90),
        ]
        fraction = pdf.Rect(125, 82, 245, 109)
        fragments = list(math_lines(rows, [fraction]))
        result = unify_graphics([*fragments, (fraction, "formula", "denominator")], 300)
        self.assertEqual(
            [k for r, k, t in result], ["formula", "math_context", "formula"]
        )
        self.assertEqual(result[1][2], "Unaffected sentence.")
        self.assertFalse(result[1][0].intersects(result[2][0]))
        self.assertIn("Before the fraction", result[2][2])
        self.assertIn("denominator", result[2][2])

    def test_formula_covers_nested_fragments_exactly_once(self):
        formula = (pdf.Rect(12, 50, 238, 180), "formula", "integral")
        nested = (pdf.Rect(24, 66, 46, 78), "paragraph", "2N")
        edge = (pdf.Rect(232, 80, 254, 96), "paragraph", "x")
        caption = (pdf.Rect(22, 98, 75, 114), "caption", "Figure 1")
        items = unify_graphics([formula, nested, edge, caption], 320)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0][2], "integral\n2N")
        self.assertIn(edge, items)
        self.assertIn(caption, items)

    def test_rescan_late_overlaps_without_mixing_adjacent_lines_or_columns(self):
        # A tall third region fills the gap between the two halves and
        # extends upwards into a box that a single sweep already visited.
        left = (pdf.Rect(20, 60, 110, 91), "formula", "left")
        right = (pdf.Rect(153, 60, 210, 91), "formula", "right")
        middle = (pdf.Rect(102, 68, 160, 103), "formula", "middle")
        other = (pdf.Rect(235, 60, 290, 91), "formula", "column")
        lower = (pdf.Rect(12, 102, 105, 122), "formula", "lower")
        result = join_overlapping_formulas([right, left, middle, other, lower])
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0][0], pdf.Rect(20, 60, 210, 103))
        self.assertCountEqual(result[0][2].splitlines(), ["left", "right", "middle"])
        self.assertIn(other, result)
        self.assertIn(lower, result)
        self.assertEqual(join_overlapping_formulas(result), result)

    def test_display_prefix_and_extension_delimiter_move_with_their_equation(self):
        right = (pdf.Rect(104, 50, 210, 115), "formula", "terms")
        lhs = (pdf.Rect(55, 60, 102, 76), "paragraph", "R(T) ≤")
        close = (pdf.Rect(210.5, 70, 217, 79), "formula", "\x13")
        text = (pdf.Rect(22, 87, 101, 101), "paragraph", "Total value =")
        distant = (pdf.Rect(15, 90, 80, 105), "paragraph", "R(T) =")
        display, *others = unify_graphics([right, lhs, close, text, distant], 320)
        self.assertEqual(display[0], pdf.Rect(55, 50, 217, 115))
        self.assertIn("R(T) ≤", display[2])
        self.assertCountEqual(others, [text, distant])

    def test_opaque_rotated_text_remains_a_crop(self):
        with pdf.open() as doc:
            p = doc.new_page(width=500, height=600)
            p.insert_text(
                (75, 450),
                "AXIS LABEL",
                fontsize=64,
                morph=(pdf.Point(75, 450), pdf.Matrix(45)),
            )
            self.assertEqual(page_items(p)[0][1], "facsimile")

    def test_justified_words_not_tables_or_equations(self):
        def line(y, text, start=0, end=200):
            return {
                "dir": (1.0, 0.0),
                "bbox": (start, y, end, y + 10),
                "spans": [
                    {
                        "size": 10,
                        "font": "Latin",
                        "flags": 0,
                        "origin": (start, y + 8),
                        "text": text,
                    }
                ],
            }

        body = [line(i * 14, "Ordinary prose in a long column.") for i in range(3)]
        row = [
            line(42, "stretched", 0, 64),
            line(42, "spaces", 73, 127),
            line(42, "between", 136, 200),
        ]
        bounds = pdf.Rect(0, 0, 200, 52)
        self.assertTrue(justified_prose(body + row, bounds))
        self.assertFalse(justified_prose(row, bounds))
        for item in (
            line(42, "scores", 100, 127),
            line(42, "24.3", 73, 127),
            line(42, "x + y", 73, 127),
            line(42, "part", 61, 130),
        ):
            self.assertFalse(justified_prose(body + [row[0], item, row[2]], bounds))

    def test_bylines_sort_left_to_right_with_small_baseline_variation(self):
        items = [
            (pdf.Rect(i * 100, 10 + y, i * 100 + 80, 75), "paragraph", i)
            for i, y in enumerate([0.3, 0.1, 1.2, 0])
        ]
        self.assertEqual([item[2] for item in reading_order(items, 500)], [0, 1, 2, 3])

    def test_narrow_abstract_below_both_columns(self):
        left = (pdf.Rect(40, 30, 230, 76), "paragraph", "Left")
        right = (pdf.Rect(270, 31, 460, 80), "paragraph", "Right")
        for title in ("Abstract", "摘 要"):
            head = (pdf.Rect(230, 86, 270, 99), "heading", title)
            self.assertEqual(
                reading_order([right, head, left], 500), [left, right, head]
            )
            right[0].y1 = 100
            self.assertEqual(
                reading_order([right, head, left], 500), [left, head, right]
            )
            right[0].y1 = 80

    def test_unheaded_references_and_authors_excluded_from_learning(self):
        texts = [
            ("heading", "I. METHODS"),
            ("paragraph", "We measured the annual changes in surface area."),
            ("paragraph", "ACKNOWLEDGEMENTS"),
            ("paragraph", "The authors acknowledge support."),
            (
                "paragraph",
                "[1] Field, A. (1988). [2] Smith, M. (1990). [3] Leaf, A. (1992).",
            ),
            ("heading", "V. Baker, A. Green"),
            ("paragraph", "We report a second discovery from a cited paper."),
        ]
        blocks = tuple(
            Block(str(i), k, t, (str(i),), SourceAnchor(1, (0, 0, 300, 20)))
            for i, (k, t) in enumerate(texts)
        )
        self.assertEqual(study_end(blocks), 2)
        plan = Plan()
        source = Paper("Survey", blocks)
        _, short, _ = study(
            source,
            StudyOptions(summaries=True, flashcards=True, concise=True),
            plan=plan,
        )
        self.assertEqual(len(plan.chapters), 1)
        self.assertEqual(short, source)
        self.assertTrue(all(s.block.id == "1" for s in plan.summaries))
        plain = [
            Block(
                "1",
                "paragraph",
                "[1] This reasoning is disputed. [2] Another version exists. [3] Further details follow.",
            )
        ]
        self.assertEqual(study_end(plain), 1)
        self.assertEqual(study_end([blocks[4], *plain, blocks[0], blocks[1]]), 4)
        self.assertEqual(study_end([blocks[2], blocks[1]]), 2)

    def test_technical_background_not_an_editorial_aside(self):
        text = "Dust particles contribute to a diffuse background across the image."
        self.assertEqual(
            classify(Sentence(Block("x", "paragraph", text), text, 0))[0], "P1"
        )
        self.assertIn(
            ("relativity", "relativity", "相对论"),
            list(vocabulary("general relativity")),
        )
        self.assertIn("[17–19]", list(wrap("Data [17–19]", 12, False, 48)))

    def test_order_requires_searchable_text_and_manifest_excludes_leakage(self):
        order = {"1": ["alpha", "beta", "gamma"]}
        checks = list(
            reading_order_checks(order, {1: "betagammaalpha"}, ["alphabetagamma"])
        )
        self.assertEqual([ok for _, ok in checks], [True, False, False])
        duplicated = reading_order_checks(
            order, {1: "alphaalphabetagamma"}, ["alphabetagamma"]
        )
        self.assertFalse(next(duplicated)[1])
        with self.assertRaisesRegex(ValueError, "one source"):
            list(
                reading_order_checks(
                    order, {1: "alphabetagamma"}, ["alphaalphabetagamma"]
                )
            )
        case = {
            "id": "one",
            "url": "first",
            "sha256": "abc",
            "order": order,
            "split": "dev",
        }
        with self.assertRaisesRegex(ValueError, "Duplicate sha256"):
            cohort([case, dict(case, id="two", url="next", split="holdout")], "dev")
        with TemporaryDirectory() as folder:
            (Path(folder) / "one.pdf").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                prepare(case, Path(folder), False)

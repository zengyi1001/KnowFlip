import unittest
from unittest.mock import Mock

import pymupdf as pdf

from paperflow import Block, ConversionError, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import write
from paperflow.parser import join_algorithm_rows, page_items, unify_graphics
from paperflow.profile import Profile
from paperflow.study import Plan, StudyOptions, study, vocabulary


def paragraphs(*rows):
    return Paper(
        "Science",
        tuple(
            Block(
                str(i),
                "paragraph",
                text,
                (str(i),),
                SourceAnchor(page, (12, i * 30, 420, i * 30 + 24)),
            )
            for i, (page, text) in enumerate(rows)
        ),
    )


class Fidelity(unittest.TestCase):
    def test_distinguish_prose_references_from_figure_labels(self):
        rows = [
            ("Figure 2 shows why the first measurement failed.", 12, "paragraph"),
            ("Fig. 2.1 depicts the observation sites.", 12, "paragraph"),
            ("Table 3 reports the difference between groups.", 12, "paragraph"),
            ("表 3 中的数据来自第二次采样。", 12, "paragraph"),
            ("图4显示两组结果一致。", 12, "paragraph"),
            ("Table 3: Results by condition", 12, "caption"),
            ("Figure 2. Selected locations", 12, "caption"),
            ("Figure 2 Island study", 12, "caption"),
            ("图4：三次采样结果", 12, "caption"),
            ("Table 3 shows the sample sizes.", 9, "caption"),
        ]
        with pdf.open() as doc:
            page = doc.new_page()
            for n, (text, size, _) in enumerate(rows):
                write(page, 45, 50 + 55 * n, text, size)
            blocks = page_items(page)
            self.assertEqual(
                [kind for _, kind, _ in blocks], [kind for _, _, kind in rows]
            )

    def test_split_pseudocode_retains_each_numbered_row_once(self):
        upper = (pdf.Rect(30, 20, 285, 78), "figure", "7\nx ← a\n8\nreturn x")
        repeated = (pdf.Rect(33, 69, 130, 80), "heading", "8\nreturn x")
        middle = (pdf.Rect(33, 82, 160, 94), "heading", "9\nfunction count(a)")
        lower = (pdf.Rect(30, 96, 285, 144), "figure", "10\ny ← a\n11\nreturn y")
        page = Mock(rect=pdf.Rect(0, 0, 320, 520))
        union = "\n".join(row[2] for row in (upper, middle, lower))
        page.get_textbox.return_value = union
        for rows in ([upper, repeated, middle, lower], [upper, middle, lower]):
            self.assertEqual(
                join_algorithm_rows(rows, page),
                [(upper[0] | lower[0], "figure", union)],
            )
        for changed in (
            (middle[0], "paragraph", middle[2]),
            (middle[0], "heading", "9\nResults"),
            (pdf.Rect(300, 82, 390, 94), "heading", middle[2]),
        ):
            rows = [upper, changed, lower]
            self.assertEqual(join_algorithm_rows(rows, page), rows)
        rows = [upper, repeated, middle, lower]
        for corrupt in (
            union.replace("9\n", "12\n"),
            union.replace("count", "sum"),
            union.replace("8\n", "8\n8\n"),
        ):
            page.get_textbox.return_value = corrupt
            self.assertEqual(join_algorithm_rows(rows, page), rows)

    def test_math_tail_merges_only_when_overlapping(self):
        equation = (pdf.Rect(120, 50, 260, 68), "formula", "A = B")
        tag = (pdf.Rect(253, 55, 460, 67), "paragraph", "β\n(3b)")
        nearby = (pdf.Rect(253, 70, 460, 83), "paragraph", "β\n(4)")
        merged = unify_graphics([equation, tag, nearby], 500)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0][0], equation[0] | tag[0])
        self.assertEqual(merged[1], nearby)

    def test_overhanging_index_keeps_the_whole_glyph_in_the_equation(self):
        equation = (pdf.Rect(55, 40, 260, 56), "formula", "v = w")
        tail = (pdf.Rect(256, 47, 262, 56), "paragraph", "𝑘")
        self.assertEqual(
            unify_graphics([tail, equation], 500),
            [(equation[0] | tail[0], "formula", "v = w\n𝑘")],
        )
        for separate in (
            (pdf.Rect(259, 47, 265, 56), "paragraph", "x"),
            (pdf.Rect(256, 40, 262, 56), "paragraph", "x"),
            (pdf.Rect(256, 43, 262, 52), "paragraph", "x"),
            (tail[0], "caption", "x"),
            (tail[0], "paragraph", "of"),
        ):
            self.assertEqual(
                unify_graphics([equation, separate], 500), [equation, separate]
            )

    def test_footer_sequence_and_cross_page_proof(self):
        from paperflow.mobile import write

        with pdf.open() as doc:
            for i in range(1, 5):
                page = doc.new_page(width=500, height=720)
                if i == 1:
                    write(page, 40, 22, "1. Traversal", 16)
                write(
                    page,
                    40,
                    60,
                    "Proof. Every path traverses the ordered vertices of the connected graph,"
                    if i == 1
                    else "The traversal ends after visiting every reachable vertex □"
                    if i == 2
                    else "A separate discussion of the observations follows.",
                    11,
                )
                if i == 1:
                    write(
                        page,
                        40,
                        95,
                        "Each edge is visited once in the traversal of the graph:",
                        11,
                    )
                write(page, 248, 695, str(i if i < 4 else 9), 11)
            doc.subset_fonts()
            data = doc.tobytes()
        edition, outputs, report = checked_generate(
            data, options=StudyOptions(concise=True), profile=Profile(fold=True)
        )
        self.assertEqual(
            [b.text for b in edition.blocks if b.kind == "folio"], ["1", "2", "3"]
        )
        self.assertEqual(edition.blocks[-1].kind, "paragraph")
        with pdf.open(stream=outputs["reading"].data) as d:
            self.assertNotIn("1", d[0].get_text(clip=pdf.Rect(0, 34, 320, 497)).split())
        self.assertEqual(len(report["study"]["proofs"]), 1)
        stats = report["study"]["compression"]
        self.assertEqual(stats["deleted_chars"], 0)
        self.assertEqual(
            stats["folded_chars"],
            sum(
                len(b.text)
                for b in edition.blocks
                if b.kind == "paragraph" and b.anchor.page <= 2
            ),
        )
        # The proof fits on the preceding page even before folding.
        self.assertEqual(report["outputs"]["reading"]["continuations"]["1"]["page"], 2)
        self.assertNotIn("1", report["outputs"]["concise"]["continuations"])
        self.assertEqual(stats["reading_body_pages"], 2)
        self.assertEqual(stats["concise_body_pages"], 2)
        self.assertEqual(stats["page_delta"], 0)

    def test_compound_and_discretionary_hyphens_in_one_block(self):
        from paperflow.quality import comparable
        from paperflow.reading import normalize

        raw = "A sensor-\naligned transfor-\nmation is un-\nrelated."
        expected = "A sensor-aligned transformation is unrelated."
        self.assertEqual(normalize(raw), expected)
        self.assertEqual(comparable(raw), comparable(expected))

    def test_mixed_spelling_needs_independent_local_evidence(self):
        from paperflow.reading import lexical_hyphens, normalize

        passage = (
            "The re-entry rate predicts re-entry costs. A re-\nentry was recorded."
        )
        other = (2, "Another study uses reentry instead.")
        keep = lexical_hyphens(paragraphs((1, passage), other))
        self.assertIn("re-entry", keep)
        self.assertIn("A re-entry was recorded.", normalize(passage, keep_hyphens=keep))
        for rows in (
            ((1, passage.replace("re-entry costs", "new costs")), other),
            ((1, passage + " Here we use reentry."), other),
            ((1, passage), other, (3, "Another re-\nentry.")),
        ):
            self.assertNotIn("re-entry", lexical_hyphens(paragraphs(*rows)))

    def test_preserve_procedures_even_in_examples(self):
        from paperflow.study import Sentence, classify

        for text in (
            "In practice, we compute an estimate after every cycle.",
            "For example, temperatures were recorded at dawn.",
            "例如，我们采用抽样调查获取参与者的反馈。",
        ):
            block = paragraphs((1, text)).blocks[0]
            self.assertIn(classify(Sentence(block, text, 0))[0], ("P0", "P1"))

    def test_silent_e_plural_never_invents_a_stem(self):
        self.assertNotIn("chang", [k for k, _, _ in vocabulary("changes")])

    def test_scientific_phrases_select_a_single_sense_per_span(self):
        for phrase, meaning in (
            ("inverse square root", "平方根的倒数"),
            ("Inverse-square law", "平方反比定律"),
            ("inverse matrices", "逆矩阵"),
            ("inverse function theorem", "反函数定理"),
            ("95% confidence intervals", "置信区间"),
            ("stochastic gradient descent", "随机梯度下降"),
            ("STANDARD ERRORS", "标准误"),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(
                    [v for _, _, v in vocabulary(phrase, technical=True, curated=True)],
                    [meaning],
                )
        text = "inverse square root and its inverse"
        self.assertEqual(
            [k for k, _, _ in vocabulary(text, technical=True, curated=True)],
            ["inverse square root", "inverse"],
        )
        for text in (
            "inverse square rootless",
            "learning rate_limit",
            "random variable2",
            "standard error\xad",
        ):
            self.assertFalse(any(" " in k for k, _, _ in vocabulary(text)))

    def test_custom_phrases_mask_only_their_own_spans(self):
        plan = Plan()
        paper = paragraphs(
            (1, "The stochastic gradient descent procedure is efficient."),
            (2, "A gradient was measured for the graph."),
        )
        study(
            paper,
            StudyOptions(vocabulary=True),
            plan=plan,
            profile=Profile(glossary="stochastic gradient descent=用户释义"),
        )
        selected = [
            (t["word"], t["meaning"], t["page"])
            for t in plan.terms
            if "gradient" in t["word"] or "stochastic" in t["word"]
        ]
        self.assertEqual(
            selected,
            [("stochastic gradient descent", "用户释义", 1), ("gradient", "梯度", 2)],
        )

    def test_phrases_longest_and_word_boundaries(self):
        plan = Plan()
        study(
            paragraphs(
                (1, "Deep learning rate estimates and DEEP LEARNING applications."),
                (2, "Deep learningrates are unrelated."),
            ),
            StudyOptions(vocabulary=True),
            plan=plan,
            profile=Profile(
                words="custom",
                glossary="learning rate=学习率\nDeep   learning rate=复合术语\ndeep learning=深度学习",
            ),
        )
        self.assertEqual([t["meaning"] for t in plan.terms], ["复合术语", "深度学习"])
        with self.assertRaises(ConversionError):
            Profile(glossary="Deep learning=甲\ndeep  learning=乙")

    def test_transient_effect_and_reasoning(self):
        for result, scope in [
            (
                "The response increased by 18% after exposure.",
                "The advantage gradually faded during follow-up.",
            ),
            ("平均效率提高了百分之十。", "这种优势在高温下逐渐消失。"),
        ]:
            plan = Plan()
            source = paragraphs(
                (1, "We propose a new approach to the problem."),
                (1, result),
                (1, scope),
                (1, "For example, vibration causes the seal to fail."),
            )
            _, short, _ = study(
                source,
                StudyOptions(summaries=True, concise=True),
                plan=plan,
                profile=Profile(compression="focus"),
            )
            self.assertEqual([x.text for x in plan.summaries], [result, scope])
            self.assertEqual(short, source)

    def test_navigation_with_conditions_remains_in_body(self):
        text = (
            "We tested the complete range of operating temperatures. "
            "The article is structured as follows. "
            "We now turn to the next section only if the reading exceeds the threshold. "
            "A reference panel supplies the calibration signal before each cycle. "
            "We find that the error increased by 15%."
        )
        _, short, _ = study(
            paragraphs((1, text)),
            StudyOptions(concise=True),
            profile=Profile(compression="focus"),
        )
        self.assertEqual(
            short.blocks[0].text,
            text.replace("The article is structured as follows. ", ""),
        )

    def test_ordered_comparisons_survive_introductory_phrasing(self):
        from paperflow.study import Sentence, classify

        for text in (
            "We discuss three strategies for commuting, from least costly to most flexible.",
            "For example, the samples span warm regions ranked by humidity.",
            "例如，光谱从紫色延伸到红色。",
            "本章将介绍各组按距离升序排列的特征。",
        ):
            b = paragraphs((1, text)).blocks[0]
            self.assertIn(classify(Sentence(b, text, 0))[0], ("P0", "P1"))

    def test_sequence_only_after_confirmed_core_antecedent(self):
        from paperflow.study import Sentence, repeats_topic

        intro = "Our definition specifies two constraints on seasonal sampling."
        cue = "We now discuss these constraints in turn."
        b = paragraphs((1, intro + " " + cue)).blocks[0]
        candidates = {(b.id, 0): Sentence(b, intro, 0)}
        self.assertTrue(repeats_topic(Sentence(b, cue, 1), candidates))
        self.assertFalse(repeats_topic(Sentence(b, cue, 1), {}))
        for text in (
            cue.replace("constraints", "limitations"),
            cue.replace("in turn.", "in turn under winter conditions."),
        ):
            self.assertFalse(repeats_topic(Sentence(b, text, 1), candidates))

    def test_repeated_prose_is_recoverable(self):
        sentence = "Visitors traditionally enter the building through the courtyard."
        source = paragraphs(
            (1, "We find that attendance grew by 30%."),
            (1, sentence),
            (2, sentence),
            (2, "We show that capacity remains limited."),
        )
        plan = Plan()
        opts = StudyOptions(concise=True)
        _, short, _ = study(
            source, opts, plan=plan, profile=Profile(compression="focus")
        )
        self.assertEqual([b.text for b in short.blocks].count(sentence), 1)
        self.assertEqual(plan.removed, {"2:1"})
        self.assertEqual(
            study(source, opts, profile=Profile(compression="focus", keep=("2:1",)))[1],
            source,
        )

    def test_conditional_pair_and_comparison(self):
        for a, b in [
            (
                "(1) A trial is valid when participants complete every task.",
                "(2) A trial fails when participants skip a task.",
            ),
            (
                "The nearest alternative uses fixed intervals for all stations.",
                "Adaptive sampling addresses these limitations: sensors adjust intervals locally.",
            ),
        ]:
            plan = Plan()
            study(
                paragraphs(
                    (1, "We introduce a survey of the literature."), (1, a + " " + b)
                ),
                StudyOptions(summaries=True),
                plan=plan,
            )
            self.assertEqual([x.text for x in plan.summaries], [a, b])

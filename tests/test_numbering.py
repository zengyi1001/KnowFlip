import unittest

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout
from paperflow.numbering import list_starts
from paperflow.parser import page_items
from paperflow.study import StudyOptions


def line(text, y, x=50, size=11, bold=False, width=90):
    return {
        "dir": (1, 0),
        "bbox": (x, y, x + width, y + size),
        "spans": [{"text": text, "size": size, "flags": 16 if bold else 0}],
    }


def marked(*groups):
    starts = list_starts([{"lines": lines} for lines in groups], 11)
    return [id(row) in starts for group in groups for row in group]


class NumberedItems(unittest.TestCase):
    def test_bilingual_runs_and_columns(self):
        self.assertEqual(
            marked(
                [line("方法如下：", 10, 40)],
                [line("1． 首项", 26)],
                [line("2． 末项", 43, 300)],
                [line("2． 次项", 48, 51)],
                [line("3． 末项", 76)],
                [line("1. New section", 98)],
            ),
            [False, True, False, True, True, False],
        )

    def test_sections_contents_and_gaps(self):
        for first, second in [
            (line("1. Methods", 10), line("2. Results", 28)),
            (line("1. Theory", 10, bold=True), line("2. Tests", 26, bold=True)),
            (line("1. Analysis", 10, size=15), line("2. Examples", 26, size=15)),
            (line("1. Theory ...….... 5", 10), line("2. Data .... 6", 26)),
            (line("1.1 Title", 10), line("2.2 More", 26)),
            (line("1. Step", 10), line("3. Step", 26)),
            (line("1. Step", 10), line("2. Step", 130)),
        ]:
            with self.subTest(first=first):
                self.assertFalse(any(marked([first], [second])))
        self.assertFalse(
            any(
                marked(
                    [line("1. Methods", 10)],
                    [line("Start here", 25, 65)],
                    [line("2. Tests", 55)],
                )
            )
        )
        self.assertEqual(
            marked([line("1. First", 10), line("2. Second", 24)]), [True, True]
        )

    def test_hanging_second_item_across_equation(self):
        self.assertEqual(
            marked(
                [line("1. First", 10)],
                [line("x = y", 25, 120), line("2. A long condition", 40, width=300)],
                [line("continued.", 54, 64)],
            ),
            [True, False, True, False],
        )

    def test_source_and_both_editions_keep_items_out_of_outline(self):
        with pdf.open() as doc:
            page = doc.new_page()
            for x, y, text, size in [
                (40, 50, "1. Methods", 16),
                (40, 90, "The experiment has two phases:", 11),
                (55, 109, "1. Record every value.", 11),
                (55, 131, "2. Verify each observation.", 11),
                (40, 180, "2. Findings", 16),
                (40, 209, "Two different values were observed in the sample.", 11),
                (40, 252, "2.1 Details", 13),
                (40, 280, "The following equalities hold:", 11),
                (55, 299, "1. x = y", 11),
                (55, 321, "2. y = z", 11),
            ]:
                page.insert_text((x, y), text, fontsize=size)
            self.assertEqual(sum(k == "formula" for _, k, _ in page_items(page)), 2)
            raw = doc.tobytes()
        paper, outputs, _ = checked_generate(
            raw, Layout(), options=StudyOptions(concise=True)
        )
        items = [b for b in paper.blocks if b.kind == "list_item"]
        self.assertEqual(
            [b.text for b in items],
            ["1. Record every value.", "2. Verify each observation."],
        )
        self.assertEqual(
            [
                b.kind
                for b in paper.blocks
                if b.text.startswith(("1. Methods", "2. Findings", "2.1 Details"))
            ],
            ["heading"] * 3,
        )
        for artifact in outputs.values():
            with pdf.open(stream=artifact.data) as out:
                titles = [r[1] for r in out.get_toc()]
                self.assertIn("2. Findings", titles)
                body = " ".join(" ".join(p.get_text().split()) for p in list(out)[:-1])
                for item in items:
                    self.assertNotIn(item.text, titles)
                    self.assertEqual(body.count(item.text), 1)

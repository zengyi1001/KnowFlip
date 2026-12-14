import unittest

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.parser import reconnect_rows, split_prose_row
from paperflow.reading import normalize
from paperflow.study import StudyOptions


def rows():
    lines = [
        "We monitored an extensive collection of tempera-",
        "ture readings throughout the summer and winter",
        "months at three nearby recording stations.",
        "some lower case text starts another paragraph.",
    ]
    return [
        (pdf.Rect(40, 50 + i * 18, 310, 60 + i * 18), "paragraph", t)
        for i, t in enumerate(lines)
    ]


class ReconnectRows(unittest.TestCase):
    def test_recurring_edge_and_lowercase_continuation(self):
        items = rows()
        first, second = reconnect_rows(items, 10)
        self.assertEqual(first[0], items[0][0] | items[2][0])
        self.assertEqual(second, items[-1])
        self.assertIn("tempera-\nture", first[2])
        self.assertIn("temperature readings", normalize(first[2]))
        self.assertEqual(reconnect_rows(items[:2], 10), items[:2])

    def test_no_crossing_columns_or_equations(self):
        items = rows()
        rect, _, text = items[1]
        for b, kind, word in (
            (rect + (302, 0, 302, 0), "paragraph", text),
            (rect + (12, 0, 0, 0), "paragraph", text),
            (rect + (0, 10, 0, 10), "paragraph", text),
            (rect, "math_context", text),
            (rect, "paragraph", "ture with x = y in the primary branch."),
            (rect, "paragraph", "ture and a literal x_(y) call."),
            (rect, "paragraph", "The next paragraph starts here."),
        ):
            with self.subTest(kind=kind):
                result = reconnect_rows([items[0], (b, kind, word), *items[2:]], 10)
                self.assertEqual(result[0], items[0])

    def test_stretched_space_must_be_on_one_baseline_in_the_same_column(self):
        def part(text, x, right, font="Roman", y=76):
            return {
                "bbox": (x, 68, right, 78),
                "dir": (1.0, 0.0),
                "spans": [{"size": 10, "font": font, "origin": (x, y), "text": text}],
            }

        prior = rows()[0]
        left = part("ture series.", 40, 90)
        text = "The observation period lasted for three seasons."
        self.assertTrue(split_prose_row([left, part(text, 98, 310)], prior, 10))
        for right in (
            part(text, 108, 310),
            part(text, 98, 310, "Italic"),
            part(text, 98, 310, y=72),
            part("rate 34.9 units", 98, 310),
            part(text, 98, 262),
            part("x - y = 0", 98, 310),
        ):
            self.assertFalse(split_prose_row([left, right], prior, 10))
        self.assertFalse(split_prose_row([left, part(text, 98, 310)], rows()[1], 10))

    def test_pdf_numeric_prose_reflow_preserves_meaningful_hyphen(self):
        with pdf.open() as doc:
            page = doc.new_page()
            for i, line in enumerate(
                (
                    "The winter values compared with the field-",
                    "based series from sensors near the western",
                    "coast showed a pronounced seasonal change.",
                    "The field-based series ends after 8 years.",
                )
            ):
                # Fixed pitch and equal-length rows, each in its own PDF block.
                page.insert_text((50, 60 + 22 * i), line, fontname="cour", fontsize=11)
            original = doc.tobytes()
        paper, outputs, report = checked_generate(
            original, options=StudyOptions(concise=True)
        )
        self.assertIn("field-based series", paper.blocks[0].text)
        self.assertNotIn("source_alignment", [x["code"] for x in report["issues"]])
        with pdf.open(stream=outputs["concise"].data) as d:
            body = "".join(d[0].get_text().split())
            self.assertEqual(body.count("field-basedseries"), 2)
            self.assertIn("8years.", body)

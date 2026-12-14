import unittest
from unittest.mock import patch

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.parser import page_items, table_bands


class TableBandsTests(unittest.TestCase):
    def test_same_width_tables_do_not_swallow_intervening_title(self):
        with pdf.open() as doc:
            page = doc.new_page(width=550, height=650)
            for n, y in enumerate((80, 205), 1):
                for offset in (0, 20, 70):
                    page.draw_line((45, y + offset), (262, y + offset), width=0.6)
                page.draw_line((144, y), (144, y + 70), width=0.5)
                page.insert_text(
                    (50, y + 14), "Region                      Survey count"
                )
                page.insert_text((50, y + 40), f"Sample {n}                   {n * 35}")
                page.insert_text(
                    (40, y + 90), f"Table {n}. Summary of rainfall by region."
                )
            page.insert_text(
                (40, 360), "All sites report annual rainfall in millimeters."
            )
            items = page_items(page)
            data = doc.tobytes()
        self.assertEqual([kind for _, kind, _ in items[:4]], ["figure", "caption"] * 2)
        for i in (0, 2):
            rect, _, text = items[i]
            self.assertIn(f"Sample {1 + i // 2}", text)
            self.assertNotIn("Table", text)
            self.assertLess(rect.y1, items[i + 1][0].y0)
        _, _, report = checked_generate(data)
        self.assertFalse(report["inventory"]["caption_overlap_pages"])
        self.assertEqual(report["outputs"]["reading"]["verified_crops"], 2)

    def test_other_column_and_sparse_rules_do_not_trigger_a_split(self):
        lines = [pdf.Rect(40, y, 260, y + 0.5) for y in (40, 70, 95, 135, 165, 195)]

        def bands(captions, lines=lines):
            return list(table_bands(lines, 700, captions))

        cap = pdf.Rect(36, 104, 272, 120)
        self.assertEqual(bands([cap]), [lines[:3], lines[3:]])
        self.assertEqual(bands([cap + (270, 0, 270, 0)]), [lines])
        self.assertEqual(bands([]), [lines])
        self.assertEqual(bands([cap], lines[1:]), [lines[1:]])
        self.assertEqual(bands([cap], lines[:-1]), [lines[:-1]])

    def test_stretched_pixels_keep_row_labels_and_column_headings_together(self):
        with pdf.open() as doc:
            page = doc.new_page(width=550, height=650)
            pixel = pdf.Pixmap(pdf.csGRAY, pdf.IRect(0, 0, 1, 1), False)
            pixel.clear_with(0)

            def rule(x, y, w, h):
                page.insert_image(
                    (x, y, x + w, y + h), pixmap=pixel, keep_proportion=False
                )

            rule(72, 35, 390, 0.5)
            for i, y in enumerate((100, 280), 1):
                page.insert_text(
                    (94, y - 3), f"Table {i}: Rainfall by site.", fontsize=10
                )
                for n in range(5):
                    rule(72, y + 30 * n, 390, 0.5)
                    if n:
                        for x in (72, 160, 300, 461):
                            for j in (0, 15):
                                rule(x, y + 30 * (n - 1) + j, 0.5, 14.7)
                        rule(160, y + 30 * n - 15, 302.1, 0.5)
                        page.insert_text((82, y + 30 * n - 12), chr(64 + n))
                        page.insert_text((190, y + 30 * n - 20), "Coastal")
                        page.insert_text((320, y + 30 * n - 20), str(20 * n + i))
                        page.insert_text((190, y + 30 * n - 5), "Inland")
                        page.insert_text((320, y + 30 * n - 5), str(30 * n + i))
                for x, name in zip(
                    (80, 170, 310), ("Group", "Location", "Rainfall"), strict=True
                ):
                    page.insert_text((x, y + 10), name, fontsize=10)
            page.insert_text((72, 248), "We excluded all flooded stations.")
            page.insert_text((72, 450), "Rainfall varied by region.")
            items = page_items(page)
            data = doc.tobytes()
        self.assertEqual(
            [kind for _, kind, _ in items], ["caption", "figure", "paragraph"] * 2
        )
        for n in (1, 4):
            rect, _, text = items[n]
            self.assertGreaterEqual(rect.width, 390)
            self.assertGreaterEqual(rect.height, 120)
            self.assertNotIn("Table", text)
            self.assertIn("Rainfall", text)
            self.assertIn("D", text.split())
            self.assertIn("Inland", text)
        _, _, report = checked_generate(data)
        self.assertEqual(report["outputs"]["reading"]["verified_crops"], 2)
        self.assertFalse(report["inventory"]["caption_overlap_pages"])

        self.assertEqual(report["inventory"]["bitmap_tables"], 2)
        self.assertEqual(report["inventory"]["fragmented_tables"], 0)
        with patch("paperflow.parser.bitmap_tables", return_value=()):
            _, _, fallback = checked_generate(data)
        self.assertEqual(fallback["inventory_before_fallback"]["fragmented_tables"], 2)
        self.assertEqual(fallback["inventory"]["fragmented_tables"], 0)
        self.assertIn("page_fallback", [r["code"] for r in fallback["issues"]])

    def test_image_rules_without_column_support_do_not_enclose_prose(self):
        with pdf.open() as doc:
            page = doc.new_page()
            pixel = pdf.Pixmap(pdf.csGRAY, pdf.IRect(0, 0, 1, 1), False)
            pixel.clear_with(0)
            for y in (100, 180, 260):
                page.insert_image(
                    (40, y, 440, y + 1), pixmap=pixel, keep_proportion=False
                )
                page.insert_text((45, y + 30), "The survey covered several islands.")
            for x in (40, 200, 439):
                page.insert_image(
                    (x, 100, x + 1, 170), pixmap=pixel, keep_proportion=False
                )
            self.assertEqual(
                [kind for _, kind, _ in page_items(page)], ["paragraph"] * 3
            )

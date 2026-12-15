import io
import json
import unittest
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, ConversionError, Paper
from paperflow.application import convert
from paperflow.mobile import MEASURE, Layout, glyph, wrap
from paperflow.parser import PDFParser
from paperflow.reading import ModelRewrite, ReadingEdition, normalize
from paperflow.sample import example
from paperflow.web import app


def technical_paper():
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((50, 60), "Two Column Study", fontsize=20)
        for x, y, word in [
            (50, 110, "First"),
            (320, 110, "Third"),
            (50, 180, "Second"),
            (320, 180, "Fourth"),
        ]:
            page.insert_text((x, y), word + " observation with reference [7].")
        page.insert_text((50, 240), "E = mc2")
        page.draw_rect((50, 280, 480, 350))
        page.draw_line((200, 280), (200, 350))
        page.insert_text((72, 300), "Measured")
        page.insert_text((222, 300), "15.3%")
        page = doc.new_page()
        page.insert_text((70, 100), "Peak flux was 10", fontsize=12)
        x = 70 + pdf.get_text_length("Peak flux was 10", fontsize=12)
        page.insert_text((x, 95), "20", fontsize=8)
        page.insert_text((x + 11, 100), "units.", fontsize=12)
        page.insert_text((70, 140), "References", fontname="hebo")
        page.insert_text((70, 170), "[7] An example reference.")
        return doc.tobytes()


class ReadingTest(unittest.TestCase):
    def test_legacy_and_anchored_document_round_trip(self):
        legacy = Paper.from_json(
            '{"title":"Paper","blocks":[{"id":"x","kind":"paragraph","text":"a"}]}'
        )
        self.assertEqual(legacy, Paper("Paper", (Block("x", "paragraph", "a"),)))
        paper = PDFParser().parse(technical_paper())
        self.assertEqual(paper, Paper.from_json(paper.to_json()))
        edition = ReadingEdition().process(paper)
        self.assertEqual(
            {b.id for b in paper.blocks}, {b.source_ids[0] for b in edition.blocks}
        )
        self.assertEqual(
            [b.text.split()[0] for b in edition.blocks if "observation" in b.text],
            ["First", "Second", "Third", "Fourth"],
        )
        self.assertTrue(any("10^(20)" in b.text for b in edition.blocks))
        self.assertTrue(
            any(b.kind == "formula" and b.anchor.page == 1 for b in edition.blocks)
        )
        self.assertTrue(
            any(b.kind == "figure" and "15.3%" in b.text for b in edition.blocks)
        )

    def test_pdf_crops_do_not_leak_other_text_and_originals_link_back(self):
        _, result = convert(technical_paper())
        with pdf.open(stream=result.data) as doc:
            first = doc[0]
            self.assertEqual(first.rect.width, 320)
            self.assertEqual(first.get_text().count("First observation"), 1)
            self.assertGreaterEqual(len(first.get_images()), 2)
            self.assertEqual(first.get_links()[0]["page"], len(doc) - 2)
            self.assertEqual(doc[-2].get_links()[0]["page"], 0)
            self.assertIn("15.3%", doc[-2].get_text())
            self.assertIn("10^(20)", doc[1].get_text().replace(" ", ""))

    def test_chinese_output_and_width_limits(self):
        _, result = convert(example(), Layout(size=15, spacing=1.9, originals=False))
        with pdf.open(stream=result.data) as doc:
            self.assertGreater(len(doc), 1)
            self.assertIn("星系旋臂", doc[0].get_text())
            for page in doc:
                # Disabling the appendix still allows local detail sheets.
                self.assertFalse(
                    any(link["from"].y0 >= 494 for link in page.get_links())
                )
                for word in page.get_text("words"):
                    self.assertTrue(pdf.Rect(word[:4]) in page.rect)
        text = "𝑖-band observa-\ntion with 5𝜎.\n星系\n结构。"
        self.assertEqual(normalize(text), "i-band observation with 5σ. 星系结构。")
        equation = "measured flux of 6.6 × 10^(−14) erg cm^(−2)"
        for width in range(170, 277, 10):
            wrapped = list(wrap(equation, 15, False, width))
            self.assertTrue(any("10^(−14)" in line for line in wrapped))
        token = "X" * 500
        lines = list(wrap(token, 15, False, MEASURE))
        self.assertEqual("".join(lines), token)
        for line in lines:
            self.assertLessEqual(sum(glyph(c, False)[1] for c in line) * 15, MEASURE)

    def test_scans_invalid_and_encrypted_inputs_fail(self):
        with pdf.open() as doc:
            page = doc.new_page()
            page.draw_rect((20, 20, 400, 400))
            for data in (b"not pdf", b"%PDF-broken", doc.tobytes()):
                with self.assertRaises(ConversionError):
                    convert(data)
            encrypted = doc.tobytes(
                encryption=pdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader"
            )
            with self.assertRaisesRegex(ConversionError, "加密"):
                convert(encrypted)

    def test_rewrite_validates_numbers_citations_and_skips_references(self):
        sentence = "This test shows that increasing the duration does not improve the measured rate of 12% [1]."
        rewrite = ModelRewrite("https://example.invalid/completions", "sample", None)
        paper = Paper(
            "title",
            (
                Block("a", "paragraph", sentence),
                Block("b", "heading", "References"),
                Block("c", "paragraph", sentence),
            ),
        )
        for edited in [
            sentence.replace("12", "13"),
            sentence.replace("[1]", "[2]"),
            "brief",
        ]:
            with (
                patch("paperflow.reading.urlopen", return_value=self.response(edited)),
                self.assertRaises(ConversionError),
            ):
                rewrite(sentence)
        edited = sentence.replace("test", "experiment")
        with patch(
            "paperflow.reading.urlopen", return_value=self.response(edited)
        ) as request:
            result = ReadingEdition(rewrite).process(paper)
            request.assert_called_once()
            self.assertEqual(result.blocks[0].text, edited)
            self.assertEqual(result.blocks[-1].text, sentence)

    @staticmethod
    def response(text):
        return io.BytesIO(
            json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        )


class WebTest(unittest.TestCase):
    def test_upload_preview_download_and_discard(self):
        client = app.test_client()
        with client.get("/") as response:
            self.assertIn("KnowFlip", response.get_data(as_text=True))
        result = client.post(
            "/api/convert?originals=0",
            data=technical_paper(),
            content_type="application/pdf",
        )
        self.assertEqual(result.status_code, 200, result.data)
        headers = {"X-Document": result.json["id"]}
        url = "/api/document"
        self.assertEqual(client.get(url).status_code, 404)
        self.assertEqual(client.get(url + "/0", headers=headers).status_code, 404)
        self.assertEqual(client.get(url + "/1", headers=headers).mimetype, "image/png")
        with pdf.open(stream=client.get(url, headers=headers).data) as doc:
            self.assertEqual(len(doc), result.json["pages"])
            self.assertEqual({l["page"] for l in doc[0].get_links()}, {2})
            self.assertEqual(doc[2].get_links()[0]["page"], 0)
        client.delete(url, headers=headers)
        self.assertEqual(client.get(url, headers=headers).status_code, 404)

    def test_invalid_uploads_return_actionable_errors(self):
        client = app.test_client()
        for path in ("/api/convert", "/api/convert?size=80"):
            result = client.post(path, data=b"invalid", content_type="application/pdf")
            self.assertEqual(result.status_code, 422)
            self.assertIn("error", result.json)

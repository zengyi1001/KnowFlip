import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, ConversionError, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import CROP_WIDTH, MEASURE, Layout, MobilePDF
from paperflow.sample import example
from paperflow.web import app
from paperflow.worker import crop_image
from tools.compare_layout import compare
from tools.evaluate_pdf import image_checks


def illustrated():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((35, 55), "The data cover all four research stations.")
        for i, top in enumerate((100, 310), 1):
            page.draw_rect((30, top, 560, top + 106), fill=(0.92, 0.94, 1))
            page.insert_text((45, top + 24), f"Survey group {i}")
            page.draw_line((44, top + 66), (510, top + 80))
            page.insert_text((40, top + 124), f"Figure {i}. Sampling locations.")
        return doc.tobytes()


class DetailTests(unittest.TestCase):
    def test_comparison_is_bound_to_edition_and_pdf_bytes(self):
        data = illustrated()
        with tempfile.TemporaryDirectory() as folder:

            def build(name):
                _, out, report = checked_generate(data)
                file = Path(folder) / (name + ".pdf")
                file.write_bytes(out["reading"].data)
                file.with_suffix(".quality.json").write_text(json.dumps(report))
                return file

            with patch("paperflow.mobile.CROP_WIDTH", MEASURE):
                old = build("old")
            new = build("new")
            stats = compare(old, new)["reading"]
            self.assertEqual(stats["crops"], 2)
            self.assertEqual(stats["wider_over_one_percent"], 2)
            self.assertEqual(stats["narrower_count"], 0)
            with self.assertRaisesRegex(ValueError, "Crop order"):
                compare(old, new, pagination=True)
            new.write_bytes(old.read_bytes())
            with self.assertRaisesRegex(ValueError, "Hash mismatch"):
                compare(old, new)

    def test_adjacent_crops_share_page_slack_and_leave_caption_in_place(self):
        # At a full 304 pt width the pair would push the caption onto page two.
        with pdf.open() as doc:
            page = doc.new_page(width=540, height=870)
            blocks = []
            for n, top in enumerate((12, 402)):
                rect = pdf.Rect(20, top, 520, top + 365)
                page.draw_rect(rect)
                blocks.append(
                    Block(str(n), "figure", "", (str(n),), SourceAnchor(1, tuple(rect)))
                )
            page.insert_text((20, 805), "Figure 1. Paired observations.")
            blocks.append(
                Block(
                    "c",
                    "caption",
                    "Figure 1. Paired observations.",
                    ("c",),
                    SourceAnchor(1, (20, 790, 200, 810)),
                )
            )
            original = doc.tobytes()
        paper = Paper(
            "Results", tuple(blocks), source_hash=hashlib.sha256(original).hexdigest()
        )
        with patch("paperflow.mobile.CROP_WIDTH", MEASURE):
            baseline = MobilePDF(original)
            baseline.render(paper)
        renderer = MobilePDF(original)
        artifact = renderer.render(paper)
        self.assertEqual(
            [p.ids for p in baseline.trace], [p.ids for p in renderer.trace]
        )
        self.assertEqual(len(renderer.trace), 1)
        with pdf.open(stream=artifact.data) as result:
            boxes = [pdf.Rect(item["bbox"]) for item in result[0].get_image_info()]
            self.assertEqual(len(boxes), 2)
            for box in boxes:
                self.assertTrue(MEASURE + 1 < box.width < CROP_WIDTH - 1, box)
            self.assertLess(boxes[0].y1, boxes[1].y0)
            self.assertLess(boxes[1].y1, result[0].search_for("Paired")[0].y0)

    @patch.dict(app.config, ENABLE_CONCISE=True)
    def test_web_detail_matches_each_verified_crop_without_appendix(self):
        client = app.test_client()
        res = client.post(
            "/api/convert?originals=0&concise=1",
            data=illustrated(),
            content_type="application/pdf",
        )
        self.assertEqual(res.status_code, 200, res.json)
        headers = {"X-Document": res.json["id"]}
        self.addCleanup(client.delete, "/api/document", headers=headers)
        report = client.get("/api/quality", headers=headers).json
        for name in ("reading", "concise"):
            rows = report["outputs"][name]["crop_areas"]["1"]
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]["digest"], rows[1]["digest"])
            url = f"/api/document/1?edition={name}&crop="
            for n, row in enumerate(rows, 1):
                response = client.get(url + str(n), headers=headers)
                self.assertEqual(response.mimetype, "image/png", response.status_code)
                pix = pdf.Pixmap(response.data)
                self.assertEqual(pix.digest.hex(), row["digest"])
                self.assertEqual([pix.width, pix.height], row["pixels"])
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            for key in ("0", "-1", "3", "unknown"):
                self.assertEqual(
                    client.get(url + key, headers=headers).status_code, 404
                )
        client.delete("/api/document", headers=headers)
        self.assertEqual(client.get(url + "1", headers=headers).status_code, 404)

    def test_unchanged_pixels_only_and_no_appendix_extraction(self):
        _, out, report = checked_generate(example())
        with (
            pdf.open(stream=out["reading"].data) as doc,
            self.assertRaises(ConversionError),
        ):
            crop_image(doc[0], 1, "0" * 32)
        client = app.test_client()
        body = client.post("/api/convert?sample=1", content_type="application/pdf").json
        headers = {"X-Document": body["id"]}
        self.addCleanup(client.delete, "/api/document", headers=headers)
        last = report["outputs"]["reading"]["pages"]
        self.assertEqual(
            client.get(f"/api/document/{last}?crop=1", headers=headers).status_code, 404
        )

    @unittest.skipUnless(shutil.which("pdftohtml"), "requires Poppler")
    def test_poppler_detects_wrong_hitbox_size_and_count(self):
        _, out, report = checked_generate(illustrated(), Layout(originals=False))
        info = report["outputs"]["reading"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "paper.pdf"
            path.write_bytes(out["reading"].data)
            self.assertEqual(
                dict(image_checks(path, info)),
                {"inventory": True, "1/1": True, "1/2": True},
            )
            first, second = info["crop_areas"]["1"]
            first["box"][1] += 7
            second["pixels"][0] += 1
            info["verified_crops"] += 1
            self.assertFalse(any(dict(image_checks(path, info)).values()))
            self.assertEqual(list(path.parent.iterdir()), [path])

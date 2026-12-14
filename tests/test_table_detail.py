import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout, detail_label
from paperflow.study import StudyOptions
from paperflow.table_detail import magnify, verify_bands
from paperflow.worker import crop_image
from tools.evaluate_pdf import evaluate
from tools.verify_details import check_tables


def wide(
    *, merged=False, divider=True, numeric=True, caption="Table 2. Field measurements."
):
    with pdf.open() as d:
        p = d.new_page(width=600, height=710)
        p.insert_text(
            (60, 56), "We recorded the observations at twelve stations.", fontsize=11
        )
        p.insert_text((60, 106), caption, fontsize=10)
        for y in [116, 138, 192]:
            p.draw_line((60, y), (540, y), width=0.5)
        for x in [150, 345] if divider else [150]:
            p.draw_line((x, 116), (x, 192), width=0.4)
        if merged:
            p.insert_text((308, 128), "Combined observations", fontsize=9)
        else:
            for x in (156, 351):
                p.insert_text((x, 128), "Observations by region", fontsize=8)
        for row in range(3):
            y = 152 + row * 15
            p.insert_text((65, y), f"Station {row + 1}", fontsize=8)
            for pos in (156, 351):
                for j in range(6):
                    p.insert_text(
                        (pos + 31 * j, y),
                        str(pos + row * 6 + j) if numeric else "unit",
                        fontsize=6,
                    )
        return d.tobytes()


class TableDetail(unittest.TestCase):
    def test_detail_keeps_original_and_can_be_reassembled(self):
        data = wide()
        options = StudyOptions(concise=True)
        with patch("paperflow.mobile.magnify", return_value=None):
            _, baseline, old = checked_generate(data, options=options)
        _, files, report = checked_generate(data, options=options)
        for name, artifact in files.items():
            info = report["outputs"][name]
            self.assertEqual(info["origins"], old["outputs"][name]["origins"])
            original, detail = info["crop_areas"]["1"]
            self.assertEqual(original, old["outputs"][name]["crop_areas"]["1"][0])
            self.assertEqual(original["id"], detail["id"])
            self.assertEqual(detail["kind"], "table_detail")
            self.assertGreater(original["pixels"][0], 2300)
            self.assertLess(original["box"][3], detail["box"][1])
            self.assertLess(detail["box"][3], 493)
            with (
                pdf.open(stream=artifact.data) as d,
                pdf.open(stream=baseline[name].data) as before,
                pdf.open(stream=data) as src,
            ):
                body = pdf.Rect(0, 34, 320, 528)
                self.assertEqual(
                    d[0].get_text(clip=body), before[0].get_text(clip=body)
                )
                pg = d[0]
                img = crop_image(pg, 2, detail["digest"])
                meta = detail["detail"]
                zoom = meta["zoom"]
                table = src[0].get_pixmap(
                    clip=pdf.Rect(meta["clip"]), matrix=pdf.Matrix(zoom, zoom)
                )
                a, b = meta["rows"]
                key, cut = meta["key_width"], meta["split"]
                self.assertTrue(verify_bands(table, img, key, cut, a, b))
                for x, y in [(2, b + 2), (key + 2, b + 2), (2, a + 2)]:
                    old_pixel = img.pixel(x, y)
                    img.set_pixel(x, y, (127, 88, 113))
                    self.assertFalse(verify_bands(table, img, key, cut, a, b))
                    img.set_pixel(x, y, old_pixel)
                self.assertFalse(verify_bands(table, img, key, cut, b, a))

    def test_ambiguous_or_unlabelled_tables_keep_only_full_view(self):
        for data in [
            wide(merged=True),
            wide(divider=False),
            wide(numeric=False),
            wide(caption="Figure 2. Field measurements."),
        ]:
            _, _, report = checked_generate(data, Layout(originals=False))
            self.assertEqual(report["outputs"]["reading"]["verified_crops"], 1)
        with pdf.open(stream=wide()) as d:
            self.assertIsNone(
                magnify(d[0], pdf.Rect(59, 115, 541, 193), 304, 120, detail_label())
            )

    @unittest.skipUnless(
        shutil.which("pdftohtml") and shutil.which("pdftotext"), "requires Poppler"
    )
    def test_poppler_checks_both_areas(self):
        data = wide()
        paper, files, report = checked_generate(data)
        with tempfile.TemporaryDirectory() as root:
            original = Path(root) / "source.pdf"
            result = Path(root) / "study.pdf"
            original.write_bytes(data)
            result.write_bytes(files["reading"].data)
            document = Path(root) / "reading.json"
            document.write_text(paper.to_json())

            def verify():
                return check_tables(original, result, document, report)[
                    "reading_table_pixels"
                ]

            self.assertEqual(verify(), {"total": 1, "failed": []})
            report["outputs"]["reading"]["crop_areas"]["1"][1]["detail"][
                "key_width"
            ] += 1
            self.assertEqual(verify()["failed"], ["1/2"])
            checked = evaluate(original, result, report)
            self.assertEqual(checked["reading_crop_areas"], {"total": 3, "failed": []})

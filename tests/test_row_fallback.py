import unittest
from dataclasses import replace

import pymupdf as pdf

from paperflow import Block, SourceAnchor
from paperflow.application import checked_generate
from paperflow.fallback import recover_rows
from paperflow.mobile import Layout, joined_lines, paragraph_runs
from paperflow.study import StudyOptions


def source(spacing=16):
    with pdf.open() as doc:
        page = doc.new_page(width=680, height=720)
        for n, text in enumerate(
            (
                "The sensor records each measurement in the northern catchment.",
                "The variable V controls the recorded water pressure and the duration of each completed cycle in the field.",
                "The embankments prevent flooding at high tide.",
            )
        ):
            page.insert_text((32, 70 + spacing * n), text, fontname="tiro", fontsize=11)
            if n == 1:
                # A single visible symbol may encode a base and a variant selector.
                tag = text.replace("V", "V\ufe00").encode("utf-16-be").hex()
                ref = page.get_contents()[-1]
                doc.update_stream(
                    ref,
                    f"/Span <</ActualText <FEFF{tag}>>> BDC\n".encode()
                    + doc.xref_stream(ref)
                    + b"\nEMC",
                )
        return doc.tobytes()


class RowTests(unittest.TestCase):
    def test_readable_lines_survive_a_missing_glyph(self):
        data = source()
        edition, out, report = checked_generate(
            data, options=StudyOptions(concise=True)
        )
        self.assertEqual(len(edition.blocks), 1)
        self.assertIn("\ufe00", edition.blocks[0].text)
        self.assertIn("glyph", [r["code"] for r in report["issues"]])
        for name, artifact in out.items():
            result = report["outputs"][name]
            (row,) = result["crop_areas"]["1"]
            self.assertEqual(row["kind"], "glyph_line")
            with pdf.open(stream=artifact.data) as doc:
                text = "".join(doc[0].get_text().split())
                self.assertEqual(text.count("sensorrecords"), 1)
                self.assertNotIn("Thevariable", text)
                self.assertEqual(text.count("embankments"), 1)
                self.assertEqual(len(doc[0].get_image_info()), 1)
        self.assertEqual(report["study"]["body_chars"], len(edition.blocks[0].text))
        self.assertFalse(report["study"]["removed"])

    def test_never_restore_modified_material_from_the_source(self):
        data = source()
        edition, _, _ = checked_generate(data)
        b = edition.blocks[0]
        for text in (
            b.text.split("The embankments")[0],
            b.text.replace("high tide", "low tide"),
            b.text.replace("water pressure", "waterpressure"),
        ):
            changed = replace(edition, blocks=(replace(b, text=text),))
            self.assertEqual(recover_rows(data, changed, 13), changed)

    def test_touching_rows_are_one_crop(self):
        _, _, report = checked_generate(source(spacing=13))
        (row,) = report["outputs"]["reading"]["crop_areas"]["1"]
        self.assertEqual(row["kind"], "paragraph")

    def test_joined_lines_keep_all_source_ids_and_boundaries(self):
        a = Block(
            "a", "paragraph", "测量结束。", ("raw",), SourceAnchor(1, (30, 20, 650, 70))
        )
        b = replace(a, id="b", text="浓度为 CO_(2)。", has_scripts=True)
        c = replace(
            a, id="c", text="Further observations follow.", source_ids=("other",)
        )
        lines = list(joined_lines([a, b], 13))
        self.assertEqual(lines, [("测量结束。浓度为 CO_(2)。", ["a", "b"], True)])
        self.assertEqual(list(paragraph_runs([a, b, c], Layout())), [[a, b], [c]])
        for boundary in (
            replace(b, kind="vocabulary"),
            replace(b, text="(1) List item."),
            replace(b, text="Call x_(2)", has_scripts=False),
            replace(b, text="word " * 800),
        ):
            self.assertEqual(
                list(paragraph_runs([a, boundary], Layout())), [[a], [boundary]]
            )

import unittest
from unittest.mock import patch

import pymupdf as pdf

from paperflow import ConversionError
from paperflow.application import checked_generate
from paperflow.encoding import verified_glyphs
from paperflow.parser import narrow_han_fonts, unify_graphics
from paperflow.quality import VerificationError
from paperflow.study import StudyOptions


def broken(*, clean=True):
    with pdf.open() as doc:
        p = doc.new_page()
        p.insert_text((50, 95), "128.60", fontsize=12, fontname="helv")
        xref = p.get_fonts()[0][0]
        cmap = doc.get_new_xref()
        doc.update_object(cmap, "<<>>")
        doc.update_stream(
            cmap,
            b"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CMapName /SourceBad def
/CMapType 2 def
1 begincodespacerange
<00> <ff>
endcodespacerange
1 beginbfrange
<20> <7e> <4e00>
endbfrange
endcmap
CMapName currentdict /CMap defineresource pop
end end""",
        )
        doc.xref_set_key(xref, "ToUnicode", f"{cmap} 0 R")
        if clean:
            p.insert_text(
                (50, 120), "可正常检索的中文句子", fontname="china-s", fontsize=12
            )
            p.insert_text(
                (50, 150),
                "Methods preserved for a separate experiment.",
                fontname="tiro",
                fontsize=12,
            )
        return doc.tobytes()


class EncodingTests(unittest.TestCase):
    def test_wrong_to_unicode_map_cannot_become_content(self):
        source = broken()
        with pdf.open(stream=source) as doc:
            wrong = doc[0].get_text().splitlines()[0]
            self.assertRegex(wrong, r"^[一-鿿]{6}$")
        edition, outputs, report = checked_generate(
            source, options=StudyOptions(summaries=True, concise=True)
        )
        self.assertEqual(
            [i["pages"] for i in report["issues"] if i["code"] == "font_mapping"], [[1]]
        )
        self.assertEqual(report["status"], "review")
        self.assertNotIn(wrong, edition.to_json())
        self.assertNotIn(wrong, str(report["study"]))
        for kind in ("reading", "concise"):
            self.assertEqual(report["outputs"][kind]["verified_crops"], 1)
            with pdf.open(stream=outputs[kind].data) as doc:
                self.assertNotIn(wrong, doc[0].get_text())
                self.assertIn("可正常检索", doc[0].get_text())
        with self.assertRaises(VerificationError):
            checked_generate(source, strict=True)

    def test_chart_text_cannot_reintroduce_untrusted_characters(self):
        with pdf.open(stream=broken()) as doc:
            wrong = doc[0].get_text().splitlines()[0]
            doc[0].draw_rect((42, 75, 105, 103))
            edition, _, report = checked_generate(doc.tobytes())
            self.assertNotIn(wrong, edition.to_json())
            self.assertEqual(report["outputs"]["reading"]["verified_crops"], 1)
            self.assertIn("font_mapping", [i["code"] for i in report["issues"]])

    def test_bad_map_only_is_not_reflowable(self):
        with self.assertRaisesRegex(ConversionError, "字体映射"):
            checked_generate(broken(clean=False))

    def test_ordinary_text_and_vertical_typesetting(self):
        def run(t, width):
            return {"text": t, "font": "Book", "size": 10, "bbox": (0, 0, width, 11)}

        def check(*spans, direction=(1.0, 0.0)):
            return narrow_han_fonts([{"lines": [{"dir": direction, "spans": spans}]}])

        self.assertFalse(check(run("普通中文", 40), run("Latin中文", 35)))
        self.assertFalse(check(run("普通中文", 20), direction=(0.0, 1.0)))
        self.assertFalse(check(run("中文", 10)))
        self.assertFalse(check(run("普通中文", 20), run("正常汉字", 40)))
        self.assertEqual(check(run("甲乙", 10), run("丙丁", 11)), {"Book"})

    def test_nearly_enclosed_first_line_needs_a_continuation(self):
        a = (pdf.Rect(20, 60, 150, 74), "paragraph", "Let the variable be x")
        b = (pdf.Rect(20, 62, 220, 95), "formula", "_(j) = 8")
        merged = unify_graphics([a, b], 300)
        self.assertEqual(merged, [(a[0] | b[0], "formula", a[2] + b[2])])
        self.assertEqual(len(unify_graphics([a, (b[0], "formula", "x = 8")], 300)), 2)
        self.assertEqual(
            len(unify_graphics([a, (pdf.Rect(20, 66, 220, 95), "formula", b[2])], 300)),
            2,
        )

    def test_verified_glyphs_reject_any_change_to_geometry_or_font(self):
        font = pdf.Font("helv")

        def span(text):
            return {
                "font": "Body",
                "dir": (1, 0),
                "type": 0,
                "chars": [
                    (
                        ord(c),
                        font.has_glyph(ord(c)),
                        (i * 8, 100),
                        (i * 8, 90, i * 8 + 8, 100),
                    )
                    for i, c in enumerate(text)
                ],
            }

        new = span("Data 83")
        old = dict(
            new, chars=[(0x4E00 + i, *c[1:]) for i, c in enumerate(new["chars"])]
        )
        self.assertTrue(verified_glyphs([old], [new], "Body", font))
        for invalid in (
            dict(new, font="Other"),
            span("Data 82"),
            span("Data 8"),
            dict(new, chars=[(*c[:2], (50, 51), c[3]) for c in new["chars"]]),
            dict(new, chars=[(ord("X"), *c[1:]) for c in new["chars"]]),
        ):
            self.assertFalse(verified_glyphs([old], [invalid], "Body", font))
        self.assertFalse(verified_glyphs([old, new], [new, new], "Body", font))
        self.assertFalse(verified_glyphs([old], [new], "Other", font))

    def test_recovered_text_is_protected_and_counted_without_becoming_evidence(self):
        source = broken()
        sentence = (
            "The experiment confirms a change of 128.60 units in the estimated slope."
        )
        with pdf.open(stream=source) as doc:
            box = doc[0].get_text("dict")["blocks"][0]["bbox"]
        with patch("paperflow.parser.recover_prose", return_value={box: sentence}):
            edition, outputs, report = checked_generate(
                source,
                options=StudyOptions(
                    vocabulary=True, summaries=True, concise=True, flashcards=True
                ),
            )
            recovered = [b for b in edition.blocks if b.kind == "recovered_text"]
            self.assertEqual([b.text for b in recovered], [sentence])
            self.assertIn("font_recovery", [i["code"] for i in report["issues"]])
            self.assertEqual(report["status"], "review")
            stats = report["study"]
            self.assertEqual(
                stats["body_chars"],
                sum(
                    len(b.text)
                    for b in edition.blocks
                    if b.kind in ("paragraph", "recovered_text")
                ),
            )
            self.assertNotIn("128.60", str(stats["evidence"] + stats["removed"]))
            self.assertNotIn("experiment", [t["word"] for t in stats["terms"]])
            for key in ("reading", "concise"):
                with pdf.open(stream=outputs[key].data) as out:
                    self.assertIn("128.60", out[0].get_text())
            with self.assertRaises(VerificationError):
                checked_generate(source, strict=True)

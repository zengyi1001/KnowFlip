import shutil
import tempfile
import unittest
from pathlib import Path

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout, MobilePDF
from paperflow.quality import VerificationError, validate_pdf
from paperflow.review import Reviewer
from tools.compare_layout import pagination_stats
from tools.evaluate_pdf import normalize, pages, source_body


def adjacent(count=2, *, figure=False):
    with pdf.open() as doc:
        for n in range(1, count + 1):
            leaf = doc.new_page()
            leaf.insert_text(
                (50, 120), f"Field observations in basin {n} covered all seasons."
            )
        if figure:
            leaf.draw_rect((40, 165, 422, 245))
            leaf.draw_line((200, 165), (200, 245))
            leaf.insert_text((70, 205), "Samples")
            leaf.insert_text((255, 205), "35")
        doc.set_toc([[1, "Basin two", 2]])
        return doc.tobytes()


class Continuations(unittest.TestCase):
    def test_outlines_backlinks_footer_and_lower_crop(self):
        source = adjacent(figure=True)
        _, files, report = checked_generate(source)
        meta = report["outputs"]["reading"]
        self.assertEqual(meta["origins"], [1])
        lower = meta["continuations"]["1"]
        self.assertEqual(lower["page"], 2)
        self.assertGreater(meta["crop_areas"]["1"][0]["box"][1], lower["y"])
        self.assertEqual(meta["mapped_bookmarks"], 1)
        with pdf.open(stream=files["reading"].data) as d:
            self.assertEqual(d.get_toc()[0], [1, "Basin two", 1])
            self.assertEqual([link["page"] for link in d[0].get_links()], [2, 3, 1, 1])
            for page in (1, 2, 3):
                self.assertEqual(d[page].get_links()[0]["page"], 0)
            self.assertIn(
                "basin 2", d[0].get_text(clip=pdf.Rect(0, lower["y"], 320, 494))
            )

    def test_third_source_starts_fresh_and_no_appendix_has_no_links(self):
        for size, spacing in ((11, 1.4), (13, 1.65), (15, 1.9)):
            with self.subTest(size=size):
                _, files, report = checked_generate(
                    adjacent(3), Layout(size, spacing, False)
                )
                meta = report["outputs"]["reading"]
                self.assertEqual(meta["origins"], [1, 3])
                self.assertEqual(list(meta["continuations"]), ["1"])
                with pdf.open(stream=files["reading"].data) as d:
                    self.assertFalse(any(page.get_links() for page in d))

    def test_bad_divider_rejected_even_if_whole_page_text_identical(self):
        source = adjacent()
        paper, _, report = checked_generate(source)
        renderer = MobilePDF(source)
        rendered = renderer.render(paper)
        renderer.trace[0].break_y = 49
        with self.assertRaisesRegex(VerificationError, "跨页文字"):
            validate_pdf("reading", rendered, report, trace=renderer.trace, paper=paper)

    def test_measure_layout_savings_and_reject_wrong_source(self):
        source = adjacent(figure=True)
        _, files, report = checked_generate(source)
        meta = report["outputs"]["reading"]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "shared.pdf"
            path.write_bytes(files["reading"].data)
            stats = pagination_stats(path, path, meta, meta)
            self.assertEqual(stats["unchanged_crops"], 1)
            self.assertEqual(stats["empty_lower_half"], [1, 1])
            with self.assertRaisesRegex(ValueError, "Text or appendix"):
                pagination_stats(path, path, meta, dict(meta, continuations={}))

    def test_optional_reviewer_gets_both_sources_in_order(self):
        def vision(task, payload, images):
            self.assertEqual(payload["source_pages"], [1, 2])
            self.assertEqual(len(images), 3)
            return {"issues": []}

        _, _, report = checked_generate(adjacent(), reviewer=Reviewer(vision=vision))
        self.assertEqual(report["models"]["vision_samples"][0]["source_pages"], [1, 2])

    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler required")
    def test_poppler_reconstructs_each_source_and_rejects_moved_boundary(self):
        _, files, report = checked_generate(adjacent())
        meta = report["outputs"]["reading"]
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "reader.pdf"
            file.write_bytes(files["reading"].data)
            output = pages(file, "-x", 0, "-y", 34, "-W", 320, "-H", 460)
            body = source_body(file, meta, output)
            for i in (1, 2):
                self.assertEqual(
                    body[i],
                    normalize(f"Field observations in basin {i} covered all seasons."),
                )
            meta["continuations"]["1"]["y"] = 49
            with self.assertRaises(ValueError):
                source_body(file, meta, output)

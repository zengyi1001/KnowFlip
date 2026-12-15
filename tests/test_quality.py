import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Artifact, Block, ConversionError, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import MobilePDF
from paperflow.parser import PDFParser
from paperflow.quality import VerificationError, content_check, validate_pdf
from paperflow.reading import ReadingEdition
from paperflow.report import html_report
from paperflow.review import Reviewer, uid_lists
from paperflow.sample import example
from paperflow.study import Plan, StudyOptions, study
from paperflow.web import app


def make_paper(rows):
    return Paper(
        "Example",
        tuple(
            Block(
                str(i),
                kind,
                text,
                (str(i),),
                SourceAnchor(1, (10, 10 + i * 30, 400, 34 + i * 30)),
            )
            for i, (kind, text) in enumerate(rows)
        ),
    )


class RegressionTest(unittest.TestCase):
    def test_inline_titles_are_not_summary_or_card_evidence(self):
        paper = make_paper(
            [
                ("heading", "1. Related work"),
                (
                    "paragraph",
                    "Reversible effect semantics. We show that this model supports dynamic composition.",
                ),
                (
                    "paragraph",
                    "Algebraic effects as capabilities. The evaluation reveals important differences between the two models.",
                ),
            ]
        )
        full, _, cards = study(paper, StudyOptions(summaries=True, flashcards=True))
        extracts = [b.text for b in full.blocks if b.kind == "summary"]
        self.assertTrue(extracts)
        self.assertTrue(cards)
        for text in extracts + [c.evidence.text for c in cards]:
            self.assertNotIn("Reversible effect semantics.", text)
            self.assertNotIn("Algebraic effects as capabilities.", text)

    def test_protect_definitions_and_evidence_without_enabling_summary(self):
        paper = make_paper(
            [
                ("heading", "1. Introduction"),
                (
                    "paragraph",
                    "A library can combine independent components. The shared environment may change.",
                ),
                ("heading", "1.1. Two dimensions"),
                (
                    "paragraph",
                    "• Temporal composability addresses the time dimension. This requires complete rollback.",
                ),
                (
                    "paragraph",
                    "• Spatial composability addresses the space dimension. Dependencies must be declared.",
                ),
                (
                    "paragraph",
                    "Plugin systems are a canonical instance of dynamic composition.",
                ),
                (
                    "paragraph",
                    "For example, consider another hypothetical system. In other words, this repeats the previous point.",
                ),
                (
                    "paragraph",
                    "We show that these requirements are necessary. However, the technique does not work under concurrency.",
                ),
                ("paragraph", "Performance improves by 23% [4]."),
            ]
        )
        annotated, short, cards = study(paper, StudyOptions(False, True, True, True))
        self.assertEqual(short, study(paper, StudyOptions(concise=True))[1])
        kept = " ".join(b.text for b in short.blocks)
        for word in (
            "Temporal composability",
            "Spatial composability",
            "requires complete",
            "must be declared",
            "necessary",
            "does not",
            "23% [4]",
        ):
            self.assertIn(word, kept)
        for block in annotated.blocks:
            if block.kind == "summary":
                self.assertIn(block.text.split("·  ", 1)[1], kept)
        for card in cards:
            self.assertIn(card.evidence.text, kept)
        self.assertLess(len(kept), len(" ".join(b.text for b in paper.blocks)))


class DeliveryTest(unittest.TestCase):
    def test_classification_accounts_for_excluded_fragments(self):
        source = make_paper(
            [
                ("paragraph", "A preliminary paragraph outside the chapter."),
                ("heading", "1. Results"),
                ("paragraph", "A short fragment falls here. Yes."),
                ("paragraph", "The unmatched sentence must survive."),
                ("heading", "References"),
                ("paragraph", "A bibliographic item appears here."),
            ]
        )
        options = StudyOptions(concise=True)
        plan = Plan()
        edition, short, _ = study(
            source,
            options,
            plan=plan,
            supported=lambda sentence: "unmatched" not in sentence.text,
        )
        report = {"issues": []}
        content_check(source, edition, short, plan, options, report, {}, False)
        self.assertEqual(
            report["study"]["decision_coverage"],
            {
                "total": 5,
                "classified": 1,
                "filtered": 1,
                "outside_chapters": 2,
                "unaligned": 1,
            },
        )
        self.assertEqual(short, source)

    def test_rendered_text_links_and_pixel_mutations_block_release(self):
        source = example()
        renderer = MobilePDF(source)
        paper = ReadingEdition().process(PDFParser().parse(source))
        clean = renderer.render(paper)
        for fault in ("text", "link", "pixels", "out_of_bounds", "missing_block"):
            with self.subTest(fault=fault), pdf.open(stream=clean.data) as d:
                page = d[0]
                intended = paper
                if fault == "text":
                    page.insert_text((120, 225), "Changed interpretation")
                elif fault == "link":
                    page.delete_link(page.get_links()[0])
                elif fault == "pixels":
                    page.delete_image(page.get_images()[0][0])
                elif fault == "out_of_bounds":
                    page.insert_text((-6, 53), "outside")
                else:
                    intended = replace(
                        paper,
                        blocks=paper.blocks + (replace(paper.blocks[0], id="lost"),),
                    )
                with self.assertRaises(VerificationError):
                    validate_pdf(
                        "reading",
                        Artifact("application/pdf", d.tobytes()),
                        {
                            "source_pages": 1,
                            "layout": {"originals": True},
                            "issues": [],
                            "outputs": {},
                        },
                        trace=renderer.trace,
                        paper=intended,
                    )

    def test_evidence_searchable_by_source_in_both_final_pdfs(self):
        _, _, report = checked_generate(
            example(), options=StudyOptions(True, True, True, True)
        )
        count = len(report["study"]["evidence"])
        self.assertGreater(count, 0)
        for key in ("reading", "concise"):
            self.assertEqual(report["outputs"][key]["searchable_evidence"], count)

    def test_disallowed_cut_restores_content_and_rechecks(self):
        from paperflow import application

        normal = application.study

        def broken(paper, *args, **kwargs):
            edition, short, cards = normal(paper, *args, **kwargs)
            return edition, replace(short, blocks=short.blocks[1:]), cards

        with patch("paperflow.application.study", side_effect=broken):
            _, _, report = checked_generate(
                example(), options=StudyOptions(concise=True)
            )
        self.assertIn("fallback", [i["code"] for i in report["issues"]])
        self.assertFalse(report["study"]["removed"])
        self.assertTrue(report["study"]["restored"])

    def test_model_can_only_select_ids_and_critic_restores(self):
        def planner(task, payload):
            ids = list(payload["sentences"])
            return {"summary": [ids[0]], "core": [], "optional": payload["eligible"]}

        def critic(task, payload):
            return {"restore": payload["deletions"], "reject": [], "missing": []}

        def vision(task, payload, images):
            self.assertTrue(all(i.startswith(b"\x89PNG") for i in images))
            return {"issues": ["uncertain"]}

        _, _, report = checked_generate(
            example(),
            options=StudyOptions(summaries=True, concise=True),
            reviewer=Reviewer(planner, critic, vision),
        )
        self.assertTrue(report["study"]["restored"])
        self.assertTrue(report["models"]["vision_samples"])
        self.assertEqual(report["status"], "review")

        def invalid(*args):
            return {"summary": ["invented"], "core": [], "optional": []}

        with self.assertRaises(ConversionError):
            checked_generate(example(), reviewer=Reviewer(invalid, critic))
        with self.assertRaises(ConversionError):
            uid_lists({"restore": ["a", "a"]}, {"restore": ["a"]})

    def test_report_counts_each_edition_and_omits_inactive_cuts(self):
        _, _, report = checked_generate(example())
        text = html_report(report).decode()
        reading = report["outputs"]["reading"]
        self.assertIn(
            f"正文 {len(reading['origins'])} 页 + 放大 1 页 + 原文附录 {report['source_pages']} 页",
            text,
        )
        self.assertNotIn('id="cuts"', text)
        self.assertNotIn('href="#cuts"', text)
        self.assertNotIn("删去 0", text)

    @patch.dict(app.config, ENABLE_CONCISE=True)
    def test_private_reports_and_escaping(self):
        client = app.test_client()
        post = client.post(
            "/api/convert?sample=1&concise=1&flashcards=1&summaries=1",
            content_type="application/pdf",
        )
        headers = {"X-Document": post.json["id"]}
        self.assertEqual(client.get("/api/quality").status_code, 404)
        quality = client.get("/api/quality", headers=headers).json
        self.assertTrue(quality["study"]["evidence"])
        counts = post.json["quality"]
        self.assertEqual(counts["pages"], sum(post.json["editions"].values()))
        self.assertEqual(counts["source_pages"], quality["source_pages"])
        self.assertEqual(
            counts["reading_appendix"], quality["outputs"]["reading"]["appendix"]
        )
        self.assertIn("张卡片", counts["page_labels"]["flashcards"])
        self.assertIn('id="cuts"', html_report(quality).decode())
        for label in counts["page_labels"].values():
            self.assertIn(label, html_report(quality).decode())
        for key, item in quality["outputs"].items():
            body = client.get("/api/document?edition=" + key, headers=headers).data
            self.assertEqual(hashlib.sha256(body).hexdigest(), item["sha256"])
        report = client.get("/api/quality?format=html", headers=headers)
        self.assertIn("attachment", report.headers["Content-Disposition"])
        self.assertIn("no-store", report.headers["Cache-Control"])
        quality["study"]["chapters"][0]["title"] = "<script>alert(1)</script>"
        self.assertNotIn(b"<script>", html_report(quality))
        self.assertIn(b"&lt;script&gt;", html_report(quality))
        client.delete("/api/document", headers=headers)
        self.assertEqual(client.get("/api/quality", headers=headers).status_code, 404)

    def test_equation_and_table_regions_preserve_graphics(self):
        with pdf.open() as d:
            pg = d.new_page()
            pg.insert_text((44, 54), "1. Proof", fontsize=20)
            pg.insert_text((52, 95), "The following rule must hold for both operands.")
            pg.insert_text((140, 155), "a = b")
            pg.insert_text((176, 155), "= c")
            pg.insert_text((490, 155), "(54)")
            for y in (202, 231, 260):
                pg.draw_line((50, y), (490, y))
            pg.insert_text((70, 220), "Pressure")
            pg.insert_text((70, 247), "22.4")
            pg.insert_text((50, 286), "Table 1. Measurements")
            src = d.tobytes()
        parsed = PDFParser().parse(src)
        self.assertTrue(
            any(
                b.kind == "formula" and "(54)" in b.text and "a = b" in b.text
                for b in parsed.blocks
            )
        )
        self.assertTrue(
            any(
                b.kind == "figure" and "Pressure" in b.text and "22.4" in b.text
                for b in parsed.blocks
            )
        )
        _, _, report = checked_generate(src)
        self.assertEqual(report["inventory"]["uncovered_paths"], 0)
        self.assertEqual(report["outputs"]["reading"]["verified_crops"], 2)

    def test_bookmarks_and_post_delivery_file_verification(self):
        from paperflow.quality import verify_files

        with pdf.open(stream=example()) as doc:
            doc.set_toc([[1, "1 旋臂的结构", 1], [1, "2 密度波与恒星形成", 1]])
            source = doc.tobytes()
        _, outputs, quality = checked_generate(source)
        self.assertEqual(quality["outputs"]["reading"]["mapped_bookmarks"], 2)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "paper.pdf"
            src.write_bytes(source)
            path = Path(tmp) / "reading.pdf"
            path.write_bytes(outputs["reading"].data)
            verify_files(quality, src, {"reading": path})
            path.write_bytes(b"modified")
            with self.assertRaises(VerificationError):
                verify_files(quality, src, {"reading": path})
            with self.assertRaises(VerificationError):
                verify_files(quality, src, {})

    def test_missing_vector_rule_detected_independently(self):
        with pdf.open() as d:
            pg = d.new_page()
            pg.insert_text((60, 70), "The values must remain constant.")
            pg.draw_line((50, 130), (480, 130))
            source = d.tobytes()
        _, _, quality = checked_generate(source)
        self.assertIn("vector", [item["code"] for item in quality["issues"]])
        self.assertEqual(quality["inventory"]["uncovered_paths"], 1)
        with self.assertRaises(VerificationError):
            checked_generate(source, strict=True)

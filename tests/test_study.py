import itertools
import unittest
from dataclasses import replace
from unittest.mock import patch

import pymupdf as pdf

from paperflow import Block, ConversionError, Paper, SourceAnchor
from paperflow.application import generate
from paperflow.sample import example
from paperflow.study import StudyOptions, split, study, vocabulary
from paperflow.web import app


def fixture():
    rows = [
        ("heading", "Research notes"),
        ("heading", "1. Foundations"),
        (
            "paragraph",
            "Heterogeneous datasets improve inference. For example, the paper is organized as follows. We find a 17% gain [2]. However, this does not generalize.",
        ),
        ("heading", "1.1 Methods"),
        ("formula", "x = 7"),
        ("figure", "chart"),
        ("caption", "Figure 1. Results"),
        ("heading", "2. Experiments"),
        (
            "paragraph",
            "We propose a stochastic gradient estimator. This introductory material is repeated here. The result is only valid for small inputs.",
        ),
        ("heading", "References"),
        ("paragraph", "[1] Uncommon epistemology. This incidental line must stay."),
    ]
    return Paper(
        "Research notes",
        tuple(
            Block(str(i), kind, text, (str(i),), SourceAnchor(i + 1, (1, 2, 30, 50)))
            for i, (kind, text) in enumerate(rows)
        ),
    )


class StudyTest(unittest.TestCase):
    def test_all_switch_combinations_are_independent(self):
        paper = fixture()
        full, abridged, deck = study(paper, StudyOptions(True, True, True, True))
        self.assertLess(len(abridged.to_json()), len(paper.to_json()))
        self.assertGreaterEqual(len(deck), 2)
        for flags in itertools.product([True, False], repeat=4):
            with self.subTest(flags=flags):
                options = StudyOptions(*flags)
                edition, short, cards = study(paper, options)
                self.assertEqual(short, abridged if options.concise else paper)
                self.assertEqual(cards, deck if options.flashcards else [])
                self.assertEqual(
                    tuple(
                        b
                        for b in edition.blocks
                        if b.kind not in ("overview", "summary", "vocabulary")
                    ),
                    paper.blocks,
                )
                for kind, enabled in (
                    ("overview", options.summaries),
                    ("summary", options.summaries),
                    ("vocabulary", options.vocabulary),
                ):
                    expected = [b for b in full.blocks if b.kind == kind]
                    self.assertTrue(expected)
                    self.assertEqual(
                        [b for b in edition.blocks if b.kind == kind],
                        expected if enabled else [],
                    )

    def test_extracts_only_source_sentences_preserves_caveats_and_media(self):
        paper = fixture()
        edition, short, cards = study(paper, StudyOptions(True, True, True, True))
        self.assertEqual(sum(b.kind == "overview" for b in edition.blocks), 2)
        for b in edition.blocks:
            if b.kind == "summary":
                source = paper.blocks[int(b.source_ids[0])]
                self.assertIn(b.text.split("·  ")[-1], source.text)
                self.assertEqual(b.anchor, source.anchor)
        self.assertEqual(short.blocks[-2:], paper.blocks[-2:])
        self.assertEqual(
            [b for b in short.blocks if b.kind != "paragraph"],
            [b for b in paper.blocks if b.kind != "paragraph"],
        )
        self.assertIn("17% gain [2].", short.to_json())
        self.assertIn("does not generalize", short.to_json())
        self.assertNotIn("For example", short.to_json())
        for b in short.blocks:
            original = iter(split(paper.blocks[int(b.id)].text))
            for s in split(b.text):
                self.assertIn(s, original)
        for c in cards:
            self.assertNotIn("___", c.question)
            self.assertTrue(c.question.endswith("？"))
            self.assertEqual(c.answer, c.evidence.text)
            self.assertNotIn(c.answer.lower(), c.question.lower())
            self.assertIn(c.evidence.text, c.evidence.block.text)

    def test_fallback_single_chapter_and_glosses(self):
        text = (
            "We demonstrate heterogeneous embeddings. Ephemeral signals do not persist."
        )
        para = Block("p", "paragraph", text, ("p",), SourceAnchor(1, (0, 0, 123, 234)))
        edition, _, cards = study(
            Paper("Demo", (para, replace(para, id="other"))),
            StudyOptions(True, True, False, True),
        )
        self.assertEqual(sum(b.kind == "overview" for b in edition.blocks), 1)
        self.assertEqual(sum(b.kind == "vocabulary" for b in edition.blocks), 1)
        self.assertTrue(cards)
        self.assertTrue(list(vocabulary("mitochondria")))
        with self.assertRaises(ConversionError):
            StudyOptions(concise="false")

    def test_chinese_flashcard_links_and_layout(self):
        edition, outputs = generate(
            example(), options=StudyOptions(True, True, True, True)
        )
        self.assertEqual(sum(b.kind == "overview" for b in edition.blocks), 2)
        self.assertIn("密度波", edition.to_json())
        with pdf.open(stream=outputs["flashcards"].data) as doc:
            self.assertEqual(len(doc) % 2, 0)
            self.assertEqual(len(doc.get_toc()), 2)
            for i, page in enumerate(doc):
                self.assertIn("原文要点" if i % 2 else "想一想", page.get_text())
                self.assertEqual(page.get_links()[0]["page"], i - 1 if i % 2 else i + 1)
                self.assertTrue(
                    all(pdf.Rect(w[:4]) in page.rect for w in page.get_text("words"))
                )
        with pdf.open(stream=outputs["concise"].data) as doc:
            self.assertIn("精简阅读版", doc[0].get_text())
            self.assertNotIn("章节小结", "".join(pg.get_text() for pg in doc))
            self.assertTrue(doc[0].get_links())

    def test_default_web_offers_only_reading_and_cards(self):
        client = app.test_client()
        home = client.get("/").get_data(as_text=True)
        for label in (
            "精简",
            "删句",
            "删减",
            "收起证明",
            "速读",
            'name="concise"',
            'id="restore"',
        ):
            self.assertNotIn(label, home)
        self.assertEqual(client.get("/static/index.html").status_code, 404)
        url = "/api/convert?sample=1&summaries=1&vocabulary=1&flashcards=1"
        self.assertEqual(
            client.post(url + "&concise=1", content_type="application/pdf").status_code,
            422,
        )
        result = client.post(
            url,
            data={"profile": '{"compression":"semantic","fold":true,"depth":"brief"}'},
            content_type="multipart/form-data",
        )
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(set(result.json["editions"]), {"reading", "flashcards"})
        headers = {"X-Document": result.json["id"]}
        self.addCleanup(client.delete, "/api/document", headers=headers)
        self.assertEqual(
            client.get("/api/document?edition=concise", headers=headers).status_code,
            404,
        )
        report = client.get("/api/quality", headers=headers).json
        self.assertNotIn("semantic", report["models"])
        self.assertFalse(report["options"]["concise"])
        html = client.get("/api/quality?format=html", headers=headers).get_data(
            as_text=True
        )
        for label in ("精简", "删句", "删减", "候选句分级", "收起证明"):
            self.assertNotIn(label, html)

    @patch.dict(app.config, ENABLE_CONCISE=True)
    def test_web_combined_download_discard_and_flag_validation(self):
        client = app.test_client()

        def post(query):
            return client.post(
                "/api/convert?sample=1&" + query, content_type="application/pdf"
            )

        self.assertEqual(post("flashcards=yes").status_code, 422)
        response = post("concise=1&flashcards=1&vocabulary=1&summaries=1")
        self.assertEqual(response.status_code, 200, response.data)
        editions = response.json["editions"]
        self.assertEqual(set(editions), {"reading", "concise", "flashcards"})
        headers = {"X-Document": response.json["id"]}
        url = "/api/document"
        for name, count in editions.items():
            with pdf.open(
                stream=client.get(url + "?edition=" + name, headers=headers).data
            ) as doc:
                self.assertEqual(len(doc), count)
        self.assertEqual(
            client.get(url + "/2?edition=flashcards", headers=headers).mimetype,
            "image/png",
        )
        self.assertEqual(
            client.get(url + "?edition=unknown", headers=headers).status_code, 404
        )
        client.delete(url, headers=headers)
        self.assertEqual(
            client.get(url + "?edition=flashcards", headers=headers).status_code, 404
        )

import io
import json
import unittest

import pymupdf as pdf

from paperflow import Block, ConversionError, Paper, SourceAnchor
from paperflow.application import checked_generate
from paperflow.mobile import Layout, write
from paperflow.profile import Profile
from paperflow.proofs import fold_proofs
from paperflow.sample import example
from paperflow.study import MEASURED, Plan, StudyOptions, study
from paperflow.web import app


def paper(rows):
    return Paper(
        "Software architecture",
        tuple(
            Block(
                str(i),
                kind,
                text,
                (str(i),),
                SourceAnchor(1, (12, 30 * i, 450, 30 * i + 22)),
            )
            for i, (kind, text) in enumerate(rows)
        ),
    )


class ReadingTools(unittest.TestCase):
    def test_reference_numbers_are_not_measurements(self):
        self.assertFalse(MEASURED.search("Dependency changed (Section 2.4)."))
        self.assertFalse(MEASURED.search("In [13], the algorithm changed."))
        self.assertTrue(MEASURED.search("Error fell from 8 to 4 units."))
        self.assertTrue(MEASURED.search("平均耗时下降了百分之五。"))

    def test_large_glossary_roundtrip(self):
        lines = [f"word{i}\t术语{i}" for i in range(501)]
        self.assertEqual(len(Profile(glossary="\n".join(lines[:500])).entries()), 500)
        with self.assertRaises(ConversionError):
            Profile(glossary="\n".join(lines))

    def test_unseen_domains_and_user_override(self):
        source = paper(
            [
                ("heading", "1. Overview"),
                (
                    "paragraph",
                    "GPU concurrency requires a scheduler and thread synchronization.",
                ),
                ("paragraph", "A runtime wrapper adds metadata to the registry."),
                (
                    "paragraph",
                    "Serialization and polymorphism allow stable interfaces.",
                ),
                (
                    "paragraph",
                    "The compiler uses decorators to encode these instructions.",
                ),
            ]
        )
        plan = Plan()
        study(
            source,
            StudyOptions(vocabulary=True),
            plan=plan,
            profile=Profile(glossary="GPU=图形处理器\nscheduler\t任务调度器"),
        )
        terms = {x["word"].lower(): x["meaning"] for x in plan.terms}
        self.assertEqual(terms["gpu"], "图形处理器")
        self.assertEqual(terms["scheduler"], "任务调度器")
        self.assertEqual(terms["decorators"], "装饰器")
        self.assertEqual(terms["polymorphism"], "多态性")
        self.assertEqual(terms["serialization"], "序列化")
        small = Plan()
        study(
            source,
            StudyOptions(vocabulary=True),
            plan=small,
            profile=Profile(words="custom", glossary="gpu=显卡"),
        )
        self.assertEqual([x["meaning"] for x in small.terms], ["显卡"])

    def test_corpus_sense_depends_on_context_and_respects_custom_terms(self):
        def terms(text, glossary=""):
            plan = Plan()
            study(
                paper([("paragraph", text)]),
                StudyOptions(vocabulary=True),
                plan=plan,
                profile=Profile(glossary=glossary),
            )
            return {t["word"].lower(): t["meaning"] for t in plan.terms}

        self.assertEqual(
            terms("Parallel corpora support bilingual alignment.")["corpora"], "语料库"
        )
        text = "This corpus is used for sentiment analysis."
        self.assertEqual(terms(text)["corpus"], "语料库")
        self.assertEqual(terms(text, "corpus=自定释义")["corpus"], "自定释义")
        for other in (
            "The language of habeas corpus.",
            "Speech and the corpus callosum.",
            "A small corpus of paintings.",
        ):
            self.assertNotEqual(terms(other).get("corpus"), "语料库")

    def test_depth_controls_do_not_change_the_body(self):
        source = paper(
            [
                ("heading", "1. Findings"),
                *[
                    (
                        "paragraph",
                        f"The experimental treatment increased absorption by {i} percent.",
                    )
                    for i in range(1, 24)
                ],
            ]
        )
        counts = []
        for level in ("brief", "standard", "detailed"):
            full, _, _ = study(
                source, StudyOptions(summaries=True), profile=Profile(depth=level)
            )
            counts.append(sum(b.kind == "summary" for b in full.blocks))
            self.assertEqual(
                tuple(b for b in full.blocks if b.kind in ("heading", "paragraph")),
                source.blocks,
            )
        self.assertEqual(counts, [2, 3, 5])

    def test_manual_restore_does_not_add_other_cuts(self):
        data = example()
        opts = StudyOptions(concise=True)
        _, _, first = checked_generate(data, options=opts)
        ids = [item["id"] for item in first["study"]["removed"]]
        self.assertTrue(ids)
        _, _, after = checked_generate(
            data, options=opts, profile=Profile(keep=tuple(ids))
        )
        self.assertFalse(after["study"]["removed"])
        self.assertEqual(set(after["study"]["restored"]), set(ids))

    def test_summary_links_point_to_evidence_not_chapter(self):
        with pdf.open() as d:
            for n in range(3):
                page = d.new_page()
                if n == 0:
                    page.insert_text((40, 50), "1. Observations", fontsize=21)
                page.insert_text(
                    (40, 122), f"We find that demand grows by {n + 1} percent."
                )
            data = d.tobytes()
        _, outputs, r = checked_generate(data, options=StudyOptions(summaries=True))
        row = r["outputs"]["reading"]
        self.assertGreater(row["citation_links"], 0)
        with pdf.open(stream=outputs["reading"].data) as d:
            links = [
                l["page"] - len(row["origins"]) + 1
                for l in d[0].get_links()
                if l["from"].y0 < 494
            ]
            self.assertEqual(links, [v["page"] for v in r["study"]["evidence"]])
            self.assertIn(2, links)
        _, _, plain = checked_generate(
            data, Layout(originals=False), options=StudyOptions(summaries=True)
        )
        self.assertEqual(plain["outputs"]["reading"]["citation_links"], 0)

    def test_fold_only_delimited_proofs_and_never_hide_evidence(self):
        proof = (
            "Proof. "
            + "Each path has positive length and traverses a finite set of distinct nodes. "
            * 2
        )
        report = {
            "layout": {"originals": True},
            "study": {"evidence": [], "removed": [], "restored": {}, "chapters": []},
        }
        source = paper(
            [
                ("paragraph", "Theorem 1. All paths terminate."),
                ("paragraph", proof),
                ("formula", "x > 0 □"),
            ]
        )
        self.assertEqual(fold_proofs(source, report).blocks[-1].kind, "proof_note")
        for middle in ("heading", "figure", "caption"):
            with self.subTest(middle=middle):
                other = paper(
                    [("paragraph", proof), (middle, "Results"), ("formula", "x > 0 □")]
                )
                self.assertEqual(fold_proofs(other, report), other)
        fallback = paper(
            [("paragraph", proof), ("facsimile", ""), ("formula", "x > 0 □")]
        )
        self.assertEqual(fold_proofs(fallback, report), fallback)
        report["study"]["evidence"] = [{"id": "1:1"}]
        self.assertEqual(fold_proofs(source, report), source)
        report["layout"]["originals"] = False
        with self.assertRaises(ConversionError):
            fold_proofs(source, report)

    def test_folded_pdf_link_back_to_intact_original(self):
        with pdf.open() as d:
            page = d.new_page()
            write(page, 42, 54, "1. Traversal", 18)
            write(
                page,
                42,
                90,
                "We find that all paths terminate. We show that each length is bounded.",
                11,
            )
            write(
                page,
                42,
                125,
                "Proof. For every n ∈ G, each step follows an edge v = f(n) to a different node:",
                11,
            )
            write(page, 42, 160, "The finite graph eventually runs out of nodes □", 11)
            d.subset_fonts()
            data = d.tobytes()
        _, out, report = checked_generate(
            data, options=StudyOptions(concise=True), profile=Profile(fold=True)
        )
        self.assertEqual(len(report["study"]["proofs"]), 1)
        with pdf.open(stream=out["concise"].data) as short:
            self.assertIn("展开证明", short[0].get_text())
            self.assertNotIn("each step follows", short[0].get_text())
            self.assertIn("each step follows", short[-1].get_text())
            self.assertEqual(short[0].get_links()[1]["page"], len(short) - 1)

    def test_multipart_preferences_validation_and_isolation(self):
        client = app.test_client()
        for bad in (
            {"words": "unknown"},
            {"glossary": "GPU=甲\ngpu=乙"},
            {"fold": 1},
            {"keep": ["not a sentence"]},
        ):
            self.assertEqual(
                client.post(
                    "/api/convert?sample=1",
                    data={"profile": json.dumps(bad)},
                    content_type="multipart/form-data",
                ).status_code,
                422,
            )
        for glossary in ("星系=自定义释义", ""):
            res = client.post(
                "/api/convert?vocabulary=1",
                data={
                    "document": (io.BytesIO(example()), "sample.pdf"),
                    "profile": json.dumps({"glossary": glossary, "words": "custom"}),
                },
            )
            self.assertEqual(res.status_code, 200, res.data)
            headers = {"X-Document": res.json["id"]}
            r = client.get("/api/quality", headers=headers).json
            self.assertEqual(r["study"]["vocabulary"], int(bool(glossary)))
            client.delete("/api/document", headers=headers)

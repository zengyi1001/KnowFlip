import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pymupdf as pdf

from tools.layout_fusion import fuse
from tools.mobile_probe import probe
from tools.mobile_probe import summarize as mobile_summary
from tools.redundancy_trial import retrieve, summarize


def prediction(engine, *labels):
    return {
        "engine": engine,
        "schema": 1,
        "settings": {},
        "documents": [
            {
                "id": "sample",
                "sha256": "a" * 64,
                "pages": [
                    [
                        {"box": [0, 0, 1, 1], "order": i, "label": label}
                        for i, label in enumerate(labels)
                    ]
                ],
            }
        ],
    }


class TechnicalTrialTests(unittest.TestCase):
    def test_projection_only_changes_label(self):
        native = prediction("paperflow", "facsimile")
        provider = prediction("visual", "paragraph_title", "inline_formula")
        result = fuse(native, [provider])
        item = native["documents"][0]["pages"][0][0]
        self.assertEqual(item["label"], "facsimile")
        self.assertEqual(
            result["documents"][0]["pages"], [[dict(item, label="heading")]]
        )

    def test_abstain_on_conflict_low_coverage_or_failure(self):
        native = prediction("paperflow", "formula")
        text = prediction("first", "text")
        small = prediction("second", "text")
        small["documents"][0]["pages"][0][0]["box"][2] = 0.69
        failed = prediction("offline")
        failed["documents"][0]["failure"] = "missing"
        for providers in (
            [text, prediction("second", "figure")],
            [prediction("visual", "text", "figure")],
            [small],
            [failed],
        ):
            with self.subTest(providers=providers):
                self.assertEqual(
                    fuse(native, providers)["documents"][0]["pages"],
                    native["documents"][0]["pages"],
                )

    def test_reject_unpaired_layout(self):
        for key, value in (("sha256", "b" * 64), ("pages", []), ("id", "other")):
            visual = prediction("visual", "text")
            visual["documents"][0][key] = value
            with self.assertRaises(ValueError):
                fuse(prediction("paperflow", "formula"), [visual])

    def test_retrieve_nearest_prior_in_each_scope(self):
        s = SimpleNamespace(text="The sediment contains numerous mineral deposits.")
        pairs = list(retrieve([(1, s), (1, s), (2, s)]))
        self.assertEqual(
            [(a, b, set(scopes)) for a, b, _, scopes in pairs],
            [(0, 1, {"local", "document"}), (1, 2, {"document"})],
        )
        blank = SimpleNamespace(text="")
        self.assertEqual(
            next(iter(retrieve([(1, s)] + [(1, blank)] * 8 + [(1, s)])))[-1],
            ["document"],
        )

    def test_scores_are_directional(self):
        row = {
            "scopes": ["document"],
            "forward": 0.95,
            "reverse": 0.89,
            "level": "P0",
            "evidence": True,
            "characters": 8,
            "cross_section": True,
        }
        result = summarize([row, dict(row, reverse=0.95)])
        self.assertEqual(result["local"]["candidates"], 0)
        self.assertEqual(result["document"]["one_way"], 2)
        self.assertEqual(result["document"]["protected_or_evidence"], 1)
        self.assertEqual(result["document"]["flagged_characters"], 8)

    def test_mobile_estimate_checks_actual_bitmap_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "in.pdf"
            reading = root / "study.pdf"
            with pdf.open() as doc:
                page = doc.new_page(width=300, height=100)
                page.insert_text((10, 30), "AB", fontsize=10)
                page.insert_text((10, 50), "C", fontsize=6)
                pix = page.get_pixmap()
                doc.save(source)
            with pdf.open() as doc:
                page = doc.new_page(width=400, height=200)
                page.insert_image(pdf.Rect(0, 0, 150, 50), pixmap=pix)
                doc.save(reading)
            src_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            raw = {
                "source_hash": src_hash,
                "blocks": [
                    {"id": "x", "anchor": {"page": 1, "bbox": [0, 0, 300, 100]}}
                ],
            }
            (root / "reading.json").write_text(json.dumps(raw))
            crop = {
                "kind": "formula",
                "id": "x",
                "digest": pix.digest.hex(),
                "box": [0, 0, 150, 50],
            }
            meta = {
                "sha256": hashlib.sha256(reading.read_bytes()).hexdigest(),
                "verified_crops": 1,
                "crop_areas": {"1": [crop]},
            }
            report = {
                "source_sha256": src_hash,
                "outputs": {"reading": meta},
                "issues": [],
            }
            quality = root / "study.quality.json"
            quality.write_text(json.dumps(report))
            edition = probe(source, reading)["reading"]
            counts = edition["kinds"]["formula"]
            self.assertEqual((counts["below"], counts["below_full_width"]), (3, 1))
            self.assertEqual(counts["small_among_at_least_9pt"], 2)
            self.assertEqual(edition["pages_below_without_warning"], 1)
            self.assertEqual(edition["regions"][0]["source_lines"], 2)
            totals = mobile_summary(
                {"a": {"reading": edition}, "b": {"reading": edition}}
            )
            self.assertEqual(
                totals["reading"]["small_full_width_among_at_least_9pt"], 0
            )
            self.assertEqual(totals["reading"]["characters"], 6)
            raw["blocks"][0]["formula_clip"] = [10, 38]
            (root / "reading.json").write_text(json.dumps(raw))
            self.assertEqual(
                probe(source, reading)["reading"]["kinds"]["formula"]["characters"], 2
            )
            with self.assertRaisesRegex(ValueError, "hashes"):
                probe(reading, reading)
            crop["box"][2] = 160
            quality.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "matching"):
                probe(source, reading)

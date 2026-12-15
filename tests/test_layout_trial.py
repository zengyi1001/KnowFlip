"""No ML packages, downloads or private PDFs are needed for these tests."""

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import pymupdf as pdf

from tools.layout_compare import compare
from tools.layout_engines import Native, PPLayout, Region, pp_regions, region
from tools.layout_score import (
    PROBES,
    annotations,
    evaluate,
    phrase_points,
    score_points,
)
from tools.layout_trial import run
from tools.real_benchmark import MANIFEST


class LayoutTrial(unittest.TestCase):
    def test_frozen_probes_are_disjoint_and_bound_to_sources(self):
        cases = json.loads(MANIFEST.read_bytes())
        probes = json.loads(PROBES.read_bytes())
        data = annotations(probes, cases)
        self.assertEqual(sum(len(doc) for doc in data.values()), 12)
        self.assertEqual(
            sum(len(p) for doc in data.values() for p, _, _ in doc.values()), 102
        )
        self.assertEqual(
            sum(len(edges) for doc in data.values() for _, _, edges in doc.values()), 90
        )
        for change in (
            {"sha256": "changed"},
            {"page": 1},
            {"chains": [[1, 2], [2, 1]]},
            {"chains": [[0, 1]]},
            {"chains": [[1, 2], [1, 2]]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                annotations([{**probes[0], **change}], cases)

    def test_model_prediction_order_is_not_confidence_order(self):
        regions = pp_regions(
            [
                [21, 0.98, 400, 0, 800, 800, 9],
                [7, 0.8, 0, 0, 400, 800, 3],
                [0, 0.1, 1, 1, 2, 2, 1],
            ],
            0.5,
        )
        self.assertEqual([r.label for r in regions], ["figure_title", "table"])
        self.assertEqual(regions[0].box, (0, 0, 0.5, 1))
        checks, pairs = score_points(
            regions, [(0.1, 0.4), (0.5, 0.4)], ["caption", "table"], [(1, 2), (2, 1)]
        )
        self.assertEqual([c["state"] for c in checks], ["matched", "matched"])
        self.assertEqual([p["state"] for p in pairs], ["ordered", "reversed"])

    def test_same_block_overlap_and_unresolved_are_not_success(self):
        a = Region((0, 0, 0.6, 1), 1, "figure")
        b = Region((0.5, 0, 0.9, 1), 1, "text")
        checks, pairs = score_points(
            [a, b],
            [(0.2, 0.3), (0.3, 0.3), (0.55, 0.3), (0.7, 0.3), (0.95, 0.3), None],
            ["table", "formula"],
            [(1, 2), (1, 3), (1, 4), (1, 5), (1, 6)],
        )
        self.assertEqual([r["state"] for r in checks], ["generic_figure", "wrong_role"])
        self.assertEqual(
            [p["state"] for p in pairs],
            ["same_region", "overlap", "tie", "missing", "source_unresolved"],
        )
        self.assertEqual(
            phrase_points([("a", (0, 0)), ("ab", (0.2, 0.3))], ["a", "a ab", "z"]),
            [None, (0.2, 0.3), None],
        )

    def test_recovered_text_and_paired_regressions(self):
        regions = [Region((0, 0, 1, 1), 0, "recovered_text")]
        rows, _ = score_points(regions, [(0.5, 0.5)], ["text"], [])
        self.assertEqual(rows[0]["state"], "matched")

        def report(states):
            roles = [{"point": i, "state": state} for i, state in enumerate(states, 1)]
            return {
                "schema": 1,
                "pages": 1,
                "labels_sha256": "same",
                "engine": "test",
                "role_mapping": {},
                "documents": [{"id": "a", "pages": [{"page": 1, "roles": roles}]}],
            }

        left = report(["matched", "missing", "matched", "wrong_role"])
        right = report(["matched", "matched", "overlap", "wrong_role"])
        outcome = compare(left, right)
        self.assertEqual(
            outcome["paired"]["roles"],
            {"both": 1, "neither": 1, "baseline_only": 1, "candidate_only": 1},
        )
        self.assertEqual([r["target"] for r in outcome["differences"]], [2, 3])
        for invalid in (
            report(["matched"]),
            {**right, "labels_sha256": "changed"},
            {**right, "role_mapping": {"text": []}},
        ):
            with self.assertRaises(ValueError):
                compare(left, invalid)

    def test_invalid_box_and_untrusted_weights_fail_closed(self):
        for box in ((0, 0, 0, 2), (3, 3, 2, 5), (0, 0, float("nan"), 10)):
            with self.assertRaises(ValueError):
                region(box, 100, 100, 1, "text")
        with self.assertRaises(ValueError):
            PPLayout(PROBES)

    @unittest.skipUnless(shutil.which("pdftotext"), "requires Poppler")
    def test_real_geometry_no_text_leak_and_failure_accounting(self):
        with tempfile.TemporaryDirectory() as folder, pdf.open() as doc:
            base = Path(folder)
            page = doc.new_page(width=300, height=400)
            page.insert_text((40, 70), "Private paragraph alpha.")
            page.insert_text((40, 270), "Private paragraph beta.")
            data = doc.tobytes()
            f = base / "fixture.pdf"
            f.write_bytes(data)
            case = {
                "id": "fixture",
                "sha256": hashlib.sha256(data).hexdigest(),
                "pages": 1,
                "order": {"1": ["alpha", "beta"]},
            }
            report = {
                "schema": 1,
                "engine": "native",
                "load_seconds": 0,
                "peak_mib": 0,
                "settings": {},
                "documents": list(run([case], base, Native())),
            }
            score = evaluate([case], [], base, report)
            self.assertEqual(score["metrics"]["phrase_pairs"], {"ordered": 1})
            self.assertNotIn("Private", json.dumps([report, score]))
            engine = Mock()
            engine.predict.side_effect = RuntimeError("Private")
            failed = list(run([case], base, engine))
            self.assertNotIn("Private", str(failed))
            result = evaluate([case], [], base, {**report, "documents": failed})
            self.assertEqual(result["metrics"]["phrase_pairs"], {"missing": 1})
            self.assertEqual(result["metrics"]["documents"]["failed"], 1)
            with self.assertRaises(ValueError):
                evaluate([case], [], base, {**report, "documents": []})
            f.write_bytes(data + b" ")
            self.assertEqual(next(run([case], base, engine))["failure"], "source")
            engine.predict.assert_called_once()
            with self.assertRaises(ValueError):
                evaluate([case], [], base, report)

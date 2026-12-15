import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow.sample import example
from tools import release_check as rc
from tools.check_web_load import check


def result():
    checks = {
        name: {"total": 1, "failed": 0}
        for name in (
            "source_page_count",
            "reading_appendix",
            "concise_appendix",
            "source_evidence",
            "source_evidence_trace",
            "reading_evidence",
            "concise_evidence",
            "card_qa",
        )
    }
    return {
        "stage": "complete",
        "pages": {"reading": 2, "concise": 2, "flashcards": 2},
        "checks": checks,
        "evidence": 1,
        "cards": 1,
        "deleted_chars": 0,
    }


class ReleaseCheck(unittest.TestCase):
    def test_web_load_matches_public_editions(self):
        result = check(example())
        self.assertEqual(len(result["jobs"]), 2)
        for job in result["jobs"]:
            self.assertEqual(set(job["pages"]), {"reading", "flashcards"})
            self.assertTrue(all(n > 0 for n in job["pages"].values()))
            self.assertNotIn("source/focus", job["warnings"])

    def test_frozen_cohort_has_no_duplicates_or_regression_overlap(self):
        cases = json.loads(rc.RELEASE.read_bytes())
        regression = json.loads(rc.MANIFEST.read_bytes())
        rc.validate(cases, regression)
        self.assertEqual(sum(c["pages"] for c in cases), 374)
        for field in ("sha256", "url", "id"):
            for other in (regression[-1], cases[-1]):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    rc.validate(
                        [{**cases[0], field: other[field]}, *cases[1:]], regression
                    )
        with self.assertRaises(ValueError):
            rc.validate([dict(cases[0], id="../bad"), *cases[1:]], regression)

    @unittest.skipUnless(shutil.which("pdfinfo"), "requires Poppler")
    def test_preflight_rejects_missing_changed_or_wrong_length(self):
        with (
            tempfile.TemporaryDirectory() as d,
            pdf.open() as doc,
            patch.object(rc, "run_case") as convert,
        ):
            root = Path(d)
            doc.new_page()
            data = doc.tobytes()
            case = {
                "id": "sample",
                "sha256": hashlib.sha256(data).hexdigest(),
                "pages": 1,
            }
            with self.assertRaisesRegex(ValueError, "Missing"):
                rc.verify_inputs([case], root)
            path = root / "sample.pdf"
            path.write_bytes(data)
            rc.verify_inputs([case], root)
            with self.assertRaisesRegex(ValueError, "Page count"):
                rc.verify_inputs([dict(case, pages=2)], root)
            path.write_bytes(data + b" ")
            with self.assertRaisesRegex(ValueError, "changed"):
                rc.verify_inputs([case], root)
            convert.assert_not_called()

    def test_verified_break_does_not_excuse_a_lost_cut_or_crop(self):
        row = result()
        checks = row["checks"]
        checks["source_evidence"]["failed"] = 1
        self.assertEqual(rc.blockers({"pages": 1}, row), [])
        self.assertEqual(checks["source_evidence"]["failed"], 1)
        checks["source_evidence_trace"]["failed"] = 1
        checks["source_cuts"] = {"total": 1, "failed": 1}
        checks["source_cuts_trace"] = {"total": 1, "failed": 0}
        checks["reading_formula_pixels"] = {"total": 3, "failed": 1}
        del checks["reading_appendix"]
        self.assertEqual(
            set(rc.blockers({"pages": 1}, row)),
            {
                "source_evidence",
                "source_evidence_trace",
                "reading_appendix",
                "reading_formula_pixels",
                "source_cuts",
            },
        )
        row["deleted_chars"] = 23
        self.assertIn("concise_cuts", rc.blockers({"pages": 1}, row))

    def test_unresolved_script_pair_blocks_automatic_acceptance(self):
        row = result()
        for code in ("split_scripts", "detached_scripts"):
            row["warnings"] = {"source/" + code: 1}
            self.assertEqual(rc.blockers({"pages": 1}, row), [code])

    def test_review_required_and_partial_failure_retained(self):
        self.assertEqual(rc.review_pages(10), [1, 3, 5, 7, 10])
        self.assertEqual(rc.review_pages(2), [1, 2])
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(
                rc, "run_case", side_effect=[result(), {"stage": "convert"}, result()]
            ),
        ):
            root = Path(d)
            case = {"pages": 1}
            self.assertEqual(
                rc.evaluate_cohort([case], root, root / "a", "digest", "rev"),
                "needs_review",
            )
            with self.assertRaises(FileExistsError):
                rc.evaluate_cohort([case], root, root / "a", "digest", "rev")
            self.assertEqual(
                rc.evaluate_cohort([case, case], root, root / "b", "digest", "rev"),
                "blocked",
            )
            data = json.loads((root / "b" / "review.json").read_text())
            self.assertEqual(data["revision"], "rev")
            self.assertEqual(data["cases"][0]["blockers"], ["convert"])
            self.assertIsNone(data["cases"][1]["manual_review"]["order"])

    def test_recovered_regions_need_both_editions_and_extra_review_pages(self):
        row = result()
        row.update(recovered_regions=2, recovery_pages=[2, 3, 9])
        self.assertEqual(
            set(rc.blockers({"pages": 1}, row)),
            {"reading_formula_pixels", "concise_formula_pixels"},
        )
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(rc, "run_case", return_value=row),
        ):
            out = Path(d) / "test"
            rc.evaluate_cohort([{"pages": 10}], Path(d), out, "digest", "rev")
            review = json.loads((out / "review.json").read_text())
            self.assertEqual(
                review["cases"][0]["source_pages_for_review"], [1, 2, 3, 5, 7, 9, 10]
            )

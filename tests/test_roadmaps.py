import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_editorial import FOCUS, OPTIONS, cuts, render, source

from paperflow.application import checked_generate
from paperflow.profile import Profile
from paperflow.report import html_report
from paperflow.study import Plan, StudyOptions, study
from tools.evaluate_pdf import evaluate
from tools.real_benchmark import frozen_labels

ROWS = (
    "#1 Climate",
    "#1.1 River basins",
    "We measured seasonal flooding in seven regions.",
    "Section 1.2 reviews river basins.",
    "#1.2 Sampling sites",
    "This section reviews river basins (Section 1.1).",
    "All surveyors recorded rainfall every morning.",
    "The difference was limited to the dry season.",
)


class Roadmaps(unittest.TestCase):
    def test_reprise_retains_exact_number_topic_and_roadmap(self):
        data = render(*ROWS)
        _, files, report = checked_generate(data, options=OPTIONS, profile=FOCUS)
        (row,) = report["study"]["removed"]
        self.assertEqual(row["text"], ROWS[5])
        self.assertEqual(
            [q["text"] for q in row["support"]],
            [ROWS[i].lstrip("#") for i in (1, 3, 4)],
        )
        self.assertTrue(all(q["reading_page"] for q in row["support"]))
        for profile in (Profile(), Profile(compression="focus", keep=(row["id"],))):
            _, _, other = checked_generate(data, options=OPTIONS, profile=profile)
            self.assertEqual(other["study"]["removed"], [])
        if shutil.which("pdftotext"):
            with tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                src, reader = base / "source.pdf", base / "study.pdf"
                src.write_bytes(data)
                for version, output in files.items():
                    (
                        reader if version == "reading" else base / "study.concise.pdf"
                    ).write_bytes(output.data)
                checks = evaluate(src, reader, report)
                self.assertEqual(
                    checks["concise_cut_support"], {"total": 3, "failed": []}
                )
                self.assertTrue(all(not v["failed"] for v in checks.values()))
        row["support"][0]["text"] = "<b>Rainfall & sampling</b>"
        markup = html_report(report).decode()
        self.assertIn("精简版中保留的依据", markup)
        self.assertIn("&lt;b&gt;Rainfall &amp; sampling&lt;/b&gt;", markup)
        self.assertNotIn("<b>Rainfall", markup)

    def test_missing_or_mismatched_context_preserves_sentence(self):
        for pos, replacement in (
            (1, "#1.1 Lake basins"),
            (3, "Section 1.2 compares river basins."),
            (3, "Section 1.3 reviews river basins."),
            (3, "Section 1.2 reviews river basins only under heavy rainfall."),
            (3, "If sampling is reliable, Section 1.2 reviews river basins."),
            (3, "Section 1.2 reviews river basins and reservoirs."),
            (5, "This section reviews river basins (Section 1.3)."),
            (5, "This section reviews river basins [12]."),
            (5, "This section reviews river basins (Section 1.1) in 2021."),
            (6, "These basins are unique to the northern region."),
        ):
            with self.subTest(replacement=replacement):
                rows = list(ROWS)
                rows[pos] = replacement
                self.assertFalse(cuts(*rows))
        self.assertFalse(cuts(*ROWS, "#1.1 River basins"))
        self.assertFalse(cuts(*ROWS, supported=lambda s: s.text != ROWS[3]))
        self.assertFalse(cuts(*ROWS[:6]))
        self.assertFalse(cuts(*ROWS[:4], ROWS[3], *ROWS[4:]))

    def test_forward_pointer_in_english_and_chinese(self):
        for cue, title in [
            ("Section 1.2 covers sampling sites.", "#1.2 Sampling Sites"),
            ("第1.2节介绍流域采样位置。", "#第1.2节 流域采样位置"),
        ]:
            rows = ("#1 Climate", ROWS[2], cue, ROWS[6], title, ROWS[7])
            plan = Plan()
            study(
                source(*rows),
                StudyOptions(True, True, True, True),
                plan=plan,
                profile=FOCUS,
            )
            self.assertEqual(plan.removed, {"2:1"})
            self.assertEqual(plan.cut_support["2:1"], ("4",))
            self.assertNotIn("2:1", plan.reserved)
            self.assertFalse(cuts(*rows[:4], title + " X", rows[-1]))
            self.assertFalse(cuts(*rows[:4], title, title, rows[-1]))

    def test_tampered_numbered_evidence_restores_text(self):
        def broken(*args, **kwargs):
            result = study(*args, **kwargs)
            plan = kwargs["plan"]
            (uid,) = plan.removed
            plan.cut_support[uid] = plan.cut_support[uid][1:]
            return result

        with patch("paperflow.application.study", side_effect=broken):
            _, _, report = checked_generate(
                render(*ROWS), options=OPTIONS, profile=FOCUS
            )
        self.assertEqual(report["study"]["removed"], [])
        self.assertIn("fallback", [i["code"] for i in report["issues"]])

    def test_prose_after_roadmap_prefix_may_be_essential(self):
        for text in (
            "We discuss two strategies for flood defence along the north coast.",
            "The remainder of this paper examines a response under low pressure.",
            "This section examines whether the harbour remains open during storms.",
        ):
            self.assertFalse(cuts(ROWS[2], text, ROWS[6], ROWS[7]))

    def test_frozen_label_offset_and_hash_must_match(self):
        span = {
            "page": 1,
            "start": 1,
            "stop": 4,
            "action": "keep",
            "sha256": hashlib.sha256(b"abc").hexdigest(),
        }
        case = {"sha256": "digest", "labels": [span]}
        with patch("tools.real_benchmark.pages", return_value=["X a b c Y"]):
            self.assertEqual(
                frozen_labels(case, Path("unused"))["items"][0]["text"], "abc"
            )
            self.assertIsNone(
                frozen_labels(case, Path("unused"), field="review_labels")
            )
            both = dict(case, review_labels=[dict(span, action="cut")])
            self.assertEqual(
                frozen_labels(both, Path("unused"), field="review_labels")["items"][0][
                    "action"
                ],
                "cut",
            )
            self.assertEqual(
                frozen_labels(both, Path("unused"))["items"][0]["action"], "keep"
            )
            for changed in (
                {"start": -1},
                {"start": 0},
                {"stop": 6},
                {"page": 2},
                {"start": True},
            ):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    frozen_labels(
                        dict(case, labels=[dict(span, **changed)]), Path("unused")
                    )

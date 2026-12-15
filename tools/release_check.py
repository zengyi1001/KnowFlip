"""Verify the 0.3 inputs offline. Only --evaluate opens the cohort for conversion."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from .real_benchmark import MANIFEST, prepare, run_case

RELEASE = MANIFEST.with_name("release-0.3.json")


def validate(cases, regression):
    if not 10 <= len(cases) <= 15 or {c["language"] for c in cases} != {"zh", "en"}:
        raise ValueError("Expected a bilingual cohort of 10–15 papers")
    for field in ("id", "url", "sha256"):
        seen = {row[field] for row in regression}
        for row in cases:
            if row[field] in seen:
                raise ValueError(f"Repeated or previously used {field}: {row['id']}")
            seen.add(row[field])
    for c in cases:
        if (
            not re.fullmatch("[a-z][a-z0-9-]*", c["id"])
            or not re.fullmatch("[a-f0-9]{64}", c["sha256"])
            or not re.fullmatch(
                r"https://(arxiv\.org/pdf/|aclanthology\.org/)[\w./-]+", c["url"]
            )
            or type(c["pages"]) is not int
            or not 1 <= c["pages"] <= 150
        ):
            raise ValueError(f"Invalid source record: {c['id']}")


def verify_inputs(cases, sources, fetch=False):
    for case in cases:
        try:
            path = prepare(case, sources, fetch)
            if path.stat().st_size > 25 * 1024**2:
                raise ValueError("Oversized input")
            info = subprocess.check_output(
                ["pdfinfo", str(path.resolve())],
                env={**os.environ, "LC_ALL": "C"},
                timeout=30,
            )
            match = re.search(rb"^Pages:\s+(\d+)\s*$", info, re.MULTILINE)
            if not match or int(match[1]) != case["pages"]:
                raise ValueError("Page count mismatch")
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"{case['id']}: {exc}") from exc


def review_pages(n):
    """Preselect endpoints and quartiles without using predictions."""
    return sorted({1 + i * (n - 1) // 4 for i in range(5)})


def blockers(case, row):
    if row["stage"] != "complete":
        return [row["stage"]]
    checks = row["checks"]
    # Retain strict quote differences, even when physical line joins explain them.
    failed = {key for key, c in checks.items() if c["failed"]}
    for name in ("source_evidence", "source_cut_support"):
        traced = checks.get(name + "_trace")
        if (
            name in failed
            and traced
            and not traced["failed"]
            and traced["total"] == checks[name]["total"]
        ):
            failed.discard(name)
    required = {
        "source_page_count": 1,
        "reading_appendix": case["pages"],
        "source_evidence": row["evidence"],
        "source_evidence_trace": row["evidence"],
        "reading_evidence": row["evidence"],
        "card_qa": row["cards"],
    }
    if row.get("detail_regions"):
        required["reading_detail_ink"] = row["detail_regions"]
    if "concise" in row.get("pages", {}):
        required["concise_appendix"] = case["pages"]
        required["concise_evidence"] = row["evidence"]
    # A count mismatch may signal a duplicate, even with a valid text trace.
    if row["deleted_chars"]:
        cut_count = checks.get("source_cuts", {}).get("total", 0)
        for key in ("source_cuts", "source_cuts_trace", "reading_cuts", "concise_cuts"):
            required[key] = cut_count
    for name, count in required.items():
        if count <= 0 or checks.get(name, {}).get("total") != count:
            failed.add(name)
    for name in (
        ("reading_formula_pixels", "concise_formula_pixels")
        if "concise" in row.get("pages", {})
        else ("reading_formula_pixels",)
    ):
        if checks.get(name, {}).get("total", 0) < row.get("recovered_regions", 0):
            failed.add(name)
    for code in ("split_scripts", "detached_scripts", "stray_math"):
        if row.get("warnings", {}).get("source/" + code):
            failed.add(code)
    return sorted(failed)


def evaluate_cohort(cases, sources, output, fingerprint, revision):
    output.mkdir(parents=True, exist_ok=False)
    args = SimpleNamespace(
        sources=sources, output=output, fetch=False, audit_only=False
    )
    report = {
        "manifest_sha256": fingerprint,
        "revision": revision,
        "status": "incomplete",
        "cases": [],
    }
    path = output / "review.json"

    def save():
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        temp.replace(path)

    save()
    for case in cases:
        row = run_case(dict(case, split="release", order={}), args)
        row["blockers"] = blockers(case, row)
        row["source_pages_for_review"] = sorted(
            set(review_pages(case["pages"])).union(row.get("recovery_pages", ()))
        )
        row["manual_review"] = dict.fromkeys(
            (
                "order",
                "content",
                "math_and_figures",
                "enlargements",
                "summaries",
                "terms",
                "cards",
                "mobile",
            )
        )
        report["cases"].append(row)
        save()
    report["status"] = (
        "blocked" if any(r["blockers"] for r in report["cases"]) else "needs_review"
    )
    save()
    return report["status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument(
        "--fetch", action="store_true", help="Download only missing public sources"
    )
    parser.add_argument(
        "--evaluate",
        type=Path,
        metavar="NEW_DIRECTORY",
        help="Convert and audit every paper. Requires a clean candidate commit.",
    )
    args = parser.parse_args()
    try:
        raw = RELEASE.read_bytes()
        cases = json.loads(raw)
        validate(cases, json.loads(MANIFEST.read_bytes()))
        fingerprint = hashlib.sha256(raw).hexdigest()
        verify_inputs(cases, args.sources, args.fetch)
        print(
            json.dumps(
                {
                    "status": "inputs_verified",
                    "manifest_sha256": fingerprint,
                    "languages": Counter(c["language"] for c in cases),
                    "pages": sum(c["pages"] for c in cases),
                }
            )
        )
        if args.evaluate:
            if subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=RELEASE.parent
            ):
                raise ValueError(
                    "Commit candidate changes before evaluating the reserved cohort"
                )
            rev = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=RELEASE.parent, text=True
            ).strip()
            status = evaluate_cohort(
                cases, args.sources, args.evaluate, fingerprint, rev
            )
            print(status, args.evaluate / "review.json")
            return int(status == "blocked")
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())

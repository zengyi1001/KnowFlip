"""Reproduce a hash-locked public PDF cohort locally. No network unless --fetch."""

import argparse
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter
from urllib.request import urlopen
from xml.etree.ElementTree import ParseError

if __package__:
    from .evaluate_pdf import evaluate, normalize, pages
    from .verify_details import check_accents, check_formulas, check_tables
else:
    from evaluate_pdf import evaluate, normalize, pages
    from verify_details import check_accents, check_formulas, check_tables

SPLITS = ("dev", "holdout", "validation", "roadmap", "roadmap-test", "vision", "layout")
MANIFEST = Path(__file__).resolve().parents[1] / "benchmarks" / "papers.json"


def cohort(cases, split):
    for field in ("id", "sha256", "url"):
        if len({c[field] for c in cases}) != len(cases):
            raise ValueError(f"Duplicate {field} in benchmark manifest")
    if any(c["split"] not in SPLITS or not c["order"] for c in cases):
        raise ValueError("Every case requires a split and reading-order anchors")
    selected = [c for c in cases if c["split"] == split]
    if not selected:
        raise ValueError("Empty cohort")
    return selected


def prepare(case, sources, fetch):
    path = sources / (case["id"] + ".pdf")
    if fetch and not path.exists():
        with urlopen(case["url"], timeout=180) as response:
            data = response.read(25 * 1024 * 1024 + 1)
        if hashlib.sha256(data).hexdigest() != case["sha256"]:
            raise ValueError("Download does not match the frozen source")
        sources.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)
    if (
        not path.exists()
        or hashlib.sha256(path.read_bytes()).hexdigest() != case["sha256"]
    ):
        raise ValueError("Missing or changed input PDF")
    return path


def frozen_labels(case, source, *, field="labels"):
    """Resolve fixed offsets in normalized Poppler source text, never conversion output."""
    if field not in case:
        return None
    # evaluate() scores any recovered cross-reference as an audit failure.
    raw = [normalize(text) for text in pages(source, source_warnings=[])]
    items = []
    for span in case[field]:
        page, start, stop = (span[k] for k in ("page", "start", "stop"))
        if not (
            all(type(v) is int for v in (page, start, stop))
            and 1 <= page <= len(raw)
            and 0 <= start < stop <= len(raw[page - 1])
        ):
            raise ValueError("Invalid label location")
        text = raw[page - 1][start:stop]
        if hashlib.sha256(text.encode()).hexdigest() != span["sha256"]:
            raise ValueError("Label text differs from the frozen source")
        items.append({"page": page, "text": text, "action": span["action"]})
    return {"source_sha256": case["sha256"], "items": items}


def header_coverage(case, info):
    """Count expected original pages, including ones missed by the parser."""
    rows = {}
    for item in info.get("running_headers", {}).values():
        page = item["source"]
        rows.setdefault(page, []).append(
            hashlib.sha256(normalize(item["text"]).encode()).hexdigest()
        )
    expected = range(1, case["pages"] + 1)
    return {
        "total": case["pages"],
        "failed": [n for n in expected if rows.get(n) != [case["header_sha256"]]],
    }


def run_case(case, args):
    row = {
        "id": case["id"],
        "sha256": case["sha256"],
        "split": case["split"],
        "stage": "source",
    }
    public = case.get("split") == "release"
    folder = args.output / case["id"]
    try:
        source = prepare(case, args.sources, args.fetch)
        pdf = folder / "study.pdf"
        if not args.audit_only:
            row["stage"] = "convert"
            folder.mkdir(parents=True, exist_ok=False)
            started = perf_counter()
            result = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("_benchmark_worker.py"))],
                input=json.dumps([str(source), str(pdf), public]).encode(),
                check=False,
                capture_output=True,
                timeout=180,
            )
            row["seconds"] = round(perf_counter() - started, 2)
            if sys.platform in ("linux", "darwin"):
                import resource

                peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
                row["peak_mib"] = round(
                    peak / (1024**2 if sys.platform == "darwin" else 1024), 1
                )
            if result.returncode:
                (folder / "error.log").write_bytes(result.stderr)
                row["returncode"] = result.returncode
                return row
        row["stage"] = "report"
        report = json.loads(pdf.with_suffix(".quality.json").read_bytes())
        if (
            report["source_pages"] != case["pages"]
            or report["source_sha256"] != case["sha256"]
        ):
            raise ValueError("Unexpected source pages or file hash")
        if (
            report["options"]
            != {
                "vocabulary": True,
                "summaries": True,
                "concise": not public,
                "flashcards": True,
            }
            or set(report["outputs"])
            != (
                {"reading", "flashcards"}
                if public
                else {"reading", "concise", "flashcards"}
            )
            or report["preferences"]
            != {
                "compression": "safe" if public else "focus",
                "depth": "standard",
                "fold": False,
                "words": "auto",
            }
            or report["rewritten"]
            or report["layout"] != {"size": 13, "spacing": 1.65, "originals": True}
        ):
            raise ValueError("Inconsistent evaluation settings")
        study = report["study"]
        row.update(
            pages={key: item["pages"] for key, item in report["outputs"].items()},
            warnings={
                i["edition"] + "/" + i["code"]: len(i["pages"])
                for i in report["issues"]
            },
            chapters=len(study["chapters"]),
            cards=study["cards"],
            deleted_chars=0 if public else study["compression"]["deleted_chars"],
            detail_regions=sum(
                map(len, report["outputs"]["reading"].get("detail_pages", {}).values())
            ),
            detail_pages=len(report["outputs"]["reading"].get("detail_pages", {})),
            verified_crops=report["outputs"]["reading"]["verified_crops"],
            recovery_pages=sorted(
                {
                    n
                    for i in report["issues"]
                    if i["code"] in ("math_fallback", "page_fallback")
                    for n in i["pages"]
                }
            ),
            recovered_regions=len(report.get("math_recovery", ())),
            math_paragraph_chars=sum(
                r["paragraph_chars"] for r in report.get("math_recovery", ())
            ),
            evidence=len(study["evidence"]),
        )
        row["stage"] = "audit"
        checks = evaluate(
            source,
            pdf,
            report,
            order=case["order"],
            labels=frozen_labels(case, source),
            review=frozen_labels(case, source, field="review_labels"),
        )
        checks.update(check_tables(source, pdf, folder / "reading.json", report))
        checks.update(check_formulas(source, pdf, folder / "reading.json", report))
        if "math_accents" in case:
            checks.update(
                check_accents(
                    source, pdf, folder / "reading.json", report, case["math_accents"]
                )
            )
        if "header_sha256" in case:
            for edition in ("reading",) if public else ("reading", "concise"):
                checks[edition + "_header_coverage"] = header_coverage(
                    case, report["outputs"][edition]
                )
        if not args.audit_only:
            (folder / "audit.json").write_text(json.dumps(checks, indent=2) + "\n")
        row["checks"] = {
            key: {"total": item["total"], "failed": len(item["failed"])}
            for key, item in checks.items()
        }
        if counts := checks.get("label_cut", {}).get("characters"):
            row["cut_character_recall"] = counts
        if metric := checks.get("reading_evidence", {}).get("searchability"):
            row["searchability"] = {k: v for k, v in metric.items() if k != "pages"}
        row["line_break_matches"] = len(
            checks["source_evidence"].get("line_break_matches", ())
        )
        row["evidence_review"] = {
            key: len(checks["source_evidence"][key])
            for key in ("verified_line_breaks", "needs_review")
        }
        row["stage"] = "complete"
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ParseError,
        subprocess.SubprocessError,
    ) as error:
        row["error"] = str(error)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument("--sources", type=Path, default=Path("artifacts/papers"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Download missing public inputs and verify hashes",
    )
    parser.add_argument(
        "--audit-only",
        action="store_true",
        help="Recheck existing conversions with the current independent evaluator",
    )
    args = parser.parse_args()
    selected = cohort(json.loads(MANIFEST.read_bytes()), args.split)
    args.output.mkdir(parents=True, exist_ok=True)
    summary = args.output / ("reaudit.json" if args.audit_only else "results.json")
    if summary.exists():
        parser.error("Use a fresh output directory to keep earlier results")
    rows = []
    # A fresh parent for each CLI process isolates its children’s peak RSS.
    for case in selected:
        with ProcessPoolExecutor(max_workers=1) as pool:
            row = pool.submit(run_case, case, args).result()
        rows.append(row)
        failed = {
            k: v["failed"] for k, v in row.get("checks", {}).items() if v["failed"]
        }
        review = row.get("evidence_review", {})
        detail = ""
        if any(review.values()):
            detail = (
                f"已按原页断行核实 {review['verified_line_breaks']} 条，"
                f"仍需核对 {review['needs_review']} 条出处"
            )
        print(
            row["id"],
            row["stage"],
            row.get("error", ""),
            failed or "",
            detail,
            flush=True,
        )
    with summary.open("x") as handle:
        json.dump(rows, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return int(
        any(
            r["stage"] != "complete" or any(v["failed"] for v in r["checks"].values())
            for r in rows
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())

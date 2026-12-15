"""Score geometry without exposing labels to the renderer or prediction backend."""

import argparse
import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path

from .evaluate_pdf import normalize
from .layout_engines import Region
from .real_benchmark import MANIFEST, prepare

PROBES = MANIFEST.with_name("layout-probes.json")
ROLES = {
    "heading": {"heading", "doc_title", "paragraph_title", "section_header", "title"},
    "caption": {"caption", "figure_title"},
    "figure": {"figure", "image", "chart", "picture"},
    "table": {"table"},
    "text": {"paragraph", "text", "math_context", "recovered_text", "list_item"},
    "formula": {"formula", "display_formula"},
}


def annotations(rows, cases):
    files = {c["id"]: c for c in cases}
    result = defaultdict(dict)
    for row in rows:
        key, n = row["id"], row["page"]
        case = files[key]
        if (
            row["sha256"] != case["sha256"]
            or type(n) is not int
            or not 1 <= n <= case["pages"]
            or n in result[key]
            or str(n) in case["order"]
        ):
            raise ValueError("Invalid or reused probe page")
        width, height = row["size"]
        points = row["points"]
        if len({(x, y) for x, y, _ in points}) != len(points):
            raise ValueError("Duplicate probe point")
        if not points or any(
            role not in ROLES or not 0 <= x < width or not 0 <= y < height
            for x, y, role in points
        ):
            raise ValueError("Invalid role or point")
        edges = []
        for chain in row["chains"]:
            if (
                len(chain) < 2
                or len(set(chain)) != len(chain)
                or any(type(i) is not int or not 1 <= i <= len(points) for i in chain)
            ):
                raise ValueError("Bad reading-order chain")
            edges.extend(pairwise(chain))
        if not edges or len(set(edges)) != len(edges):
            raise ValueError("Missing or duplicate order edge")
        pending = set(edges)
        while pending:
            destinations = {j for _, j in pending}
            rest = {(a, b) for a, b in pending if a in destinations}
            if rest == pending:
                raise ValueError("Cyclic reading-order labels")
            pending = rest
        result[key][n] = (
            [(x / width, y / height) for x, y, _ in points],
            [r for _, _, r in points],
            edges,
        )
    return result


def source_points(path, count):
    # Poppler runs separately from either model. Preserve its word order only
    # for finding the source phrase, never as the expected order between labels.
    out = subprocess.run(
        ["pdftotext", "-raw", "-cropbox", "-bbox", path.resolve(), "-"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    root = ET.fromstring(
        re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"\xef\xbf\xbd", out.stdout)
    )
    pages = []
    for page in root.iterfind(".//{*}page"):
        width, height = float(page.get("width")), float(page.get("height"))
        words = []
        for node in page.iterfind(".//{*}word"):
            text = normalize(node.text or "")
            if not text:
                continue
            x, y, right, bottom = [
                float(node.get(k)) for k in ("xMin", "yMin", "xMax", "yMax")
            ]
            words.append(
                (text, ((x + right) / (2 * width), (y + bottom) / (2 * height)))
            )
        pages.append(words)
    if len(pages) != count:
        raise ValueError("Unexpected Poppler page count")
    return pages, bool(out.stderr)


def phrase_points(words, phrases):
    text = "".join(t for t, _ in words)
    positions = [p for t, p in words for _ in t]
    result = []
    for phrase in phrases:
        needle = normalize(phrase)
        start = text.find(needle)
        if not needle or start < 0 or text.find(needle, start + 1) >= 0:
            result.append(None)
        else:
            result.append(positions[start + len(needle) // 2])
    return result


def locate(regions, point):
    if point is None:
        return "source_unresolved"
    found = [r for r in regions if r.contains(point)]
    if len(found) == 1:
        return found[0]
    return "overlap" if found else "missing"


def relation(a, b):
    if "source_unresolved" in (a, b):
        return "source_unresolved"
    if "missing" in (a, b):
        return "missing"
    if "overlap" in (a, b):
        return "overlap"
    if a is b:
        return "same_region"
    if a.order == b.order:
        return "tie"
    return "ordered" if a.order < b.order else "reversed"


def score_points(regions, points, roles, edges):
    hits = [locate(regions, p) for p in points]
    checks = []
    for i, role in enumerate(roles):
        hit = hits[i]
        if isinstance(hit, str):
            state = hit
        elif hit.label in ROLES[role]:
            state = "matched"
        elif role == "table" and hit.label == "figure":
            state = "generic_figure"
        else:
            state = "wrong_role"
        checks.append(
            {
                "point": i + 1,
                "role": role,
                "label": hit.label if isinstance(hit, Region) else None,
                "state": state,
            }
        )
    pairs = [
        {"pair": [a, b], "state": relation(hits[a - 1], hits[b - 1])} for a, b in edges
    ]
    return checks, pairs


def evaluate(cases, probes, sources, predictions):
    annotations_by_id = annotations(probes, cases)
    documents = predictions["documents"]
    indexed = {d["id"]: d for d in documents}
    if (
        predictions["schema"] != 1
        or len(indexed) != len(documents)
        or set(indexed) != {c["id"] for c in cases}
    ):
        raise ValueError("Expected one prediction for every document")
    metrics = defaultdict(Counter)
    documents_out = []
    for case in cases:
        key = case["id"]
        doc = indexed[key]
        if case["sha256"] != doc["sha256"]:
            raise ValueError("Mismatched prediction source")
        path = prepare(case, sources, False)
        words, warn = source_points(path, case["pages"])
        failed = "failure" in doc
        regions = (
            [[] for _ in words]
            if failed
            else [[Region(**r) for r in page] for page in doc["pages"]]
        )
        details = {
            "id": key,
            "failure": doc.get("failure"),
            "source_warning": warn,
            "seconds": doc.get("seconds"),
            "pages": [],
        }
        metrics["documents"]["failed" if failed else "complete"] += 1
        for n, (boxes, units) in enumerate(zip(regions, words, strict=True), 1):
            coverage = Counter()
            for _, point in units:
                hit = locate(boxes, point)
                coverage[hit if isinstance(hit, str) else "unique"] += 1
            metrics["word_centers"].update(coverage)
            page = {"page": n, "regions": len(boxes), "word_centers": dict(coverage)}
            if n in annotations_by_id[key]:
                checks, pairs = score_points(boxes, *annotations_by_id[key][n])
                metrics["roles"].update(r["state"] for r in checks)
                for row in checks:
                    metrics["role_" + row["role"]][row["state"]] += 1
                metrics["probe_pairs"].update(p["state"] for p in pairs)
                page.update(roles=checks, probe_pairs=pairs)
            if phrases := case["order"].get(str(n)):
                points = phrase_points(units, phrases)
                _, pairs = score_points(
                    boxes, points, [], pairwise(range(1, len(points) + 1))
                )
                metrics["phrase_pairs"].update(p["state"] for p in pairs)
                page["phrase_pairs"] = pairs
            details["pages"].append(page)
        documents_out.append(details)
    return {
        "schema": 1,
        "engine": predictions["engine"],
        "settings": predictions["settings"],
        "role_mapping": {key: sorted(names) for key, names in ROLES.items()},
        "labels_sha256": hashlib.sha256(
            json.dumps([cases, probes], sort_keys=True).encode()
        ).hexdigest(),
        "load_seconds": predictions["load_seconds"],
        "peak_mib": predictions["peak_mib"],
        "seconds": round(sum(d["seconds"] or 0 for d in documents_out), 4),
        "pages": sum(len(d["pages"]) for d in documents_out),
        "metrics": dict(metrics),
        "documents": documents_out,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", required=True, type=Path)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = evaluate(
        json.loads(MANIFEST.read_bytes()),
        json.loads(PROBES.read_bytes()),
        args.sources,
        json.loads(args.predictions.read_bytes()),
    )
    with args.output.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2, allow_nan=False)
    print(json.dumps({k: v for k, v in report.items() if k != "documents"}, indent=2))
    return int(bool(report["metrics"]["documents"]["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())

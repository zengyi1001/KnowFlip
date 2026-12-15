"""Freeze known regression sections and local source-page navigation for review."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from paperflow import Paper
from paperflow.study import split

from .compare_layout import inspect
from .real_benchmark import MANIFEST

# First heading included, following heading excluded. IDs are local block IDs.
# No annotation or predicted decision is used when selecting these ranges.
SECTIONS = {
    "dsh": ("dev", [("p4-8.1", "p5-4.1"), ("p70-6.1", "p71-4.1")], [39, 46]),
    "geometry": ("dev", [("p6-5.1", "p8-4.1")], [1, 23]),
    "gravity": ("dev", [("p5-3.1", "p5-6.1")], [1]),
    "sentiment": ("dev", [("p8-6.1", "p8-8.1")], [2, 11]),
    "supersymmetry": ("review", [("p13-1.1", "p13-18.1")], [4]),
    "time": ("review", [("p1-6.1", "p2-3.1")], [2, 3, 13]),
    "corpus": ("review", [("p3-8.1", "p4-3.1")], [4]),
    "adam": ("review", [("p5-10.1", "p6-5.1")], [2, 6]),
}


def locations(meta):
    result = defaultdict(list)
    for n, source in enumerate(meta["origins"], 1):
        result[source].append(n)
        if lower := meta.get("continuations", {}).get(str(n)):
            if lower["page"] != source + 1:
                raise ValueError("Invalid continuation")
            result[lower["page"]].append(n)
    return dict(result)


def section(blocks, start, end):
    positions = {b.id: i for i, b in enumerate(blocks) if b.kind == "heading"}
    first, stop = positions[start], positions[end]
    if stop <= first or any(b.kind == "heading" for b in blocks[first + 1 : stop]):
        raise ValueError("Section boundaries changed")
    rows = []
    for b in blocks[first:stop]:
        if b.kind in {
            "overview",
            "summary",
            "vocabulary",
            "folio",
            "running_header",
            "running_note",
            "watermark",
        }:
            continue
        # Show all non-paragraph material as a whole for visual fact review.
        # A crop or formula is never a sentence-level deletion candidate.
        parts = list(split(b.text)) if b.kind == "paragraph" else [b.text]
        for n, text in enumerate(parts, 1):
            rows.append(
                {
                    "id": f"{b.id}:{n}" if b.kind == "paragraph" else b.id,
                    "page": b.anchor.page,
                    "kind": b.kind,
                    "text": text,
                    "label": None,
                    "reason": None,
                    "dependencies": [],
                }
            )
    if len(rows) < 2:
        raise ValueError("Empty section")
    return rows


def prepare(key, folder, source, expected):
    report = inspect(folder / "study.pdf")
    paper = Paper.from_json((folder / "reading.json").read_text())
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if (
        digest != report["source_sha256"]
        or digest != paper.source_hash
        or (expected and digest != expected)
    ):
        raise ValueError("Different source")
    if report["rewritten"] or report["preferences"]["compression"] != "focus":
        raise ValueError("Expected verbatim focus edition")
    group, bounds, risk = SECTIONS[key]
    sections = [section(paper.blocks, *pair) for pair in bounds]
    selection = {
        "group": group,
        "sha256": digest,
        "bounds": bounds,
        "sections": sections,
        "risk": risk,
    }
    selection["selection_sha256"] = hashlib.sha256(
        json.dumps(selection, sort_keys=True).encode()
    ).hexdigest()
    pages = sorted(set(risk) | {r["page"] for rows in sections for r in rows})
    mapping = {}
    for edition in ("reading", "concise"):
        meta = report["outputs"][edition]
        by_source = locations(meta)
        mapping[edition] = {
            "sha256": meta["sha256"],
            "pages": {n: by_source.get(n, []) for n in pages},
        }
    return selection, mapping


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("index", "sources", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    index = json.loads(args.index.read_bytes())
    expected = {d["id"]: d["sha256"] for d in json.loads(MANIFEST.read_bytes())}
    selected = {}
    links = {}
    for key in SECTIONS:
        source = args.sources / (key + ".pdf")
        selected[key], links[key] = prepare(
            key, Path(index[key]).parent, source, expected.get(key)
        )
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    for name, data in (("source-review", selected), ("page-map", links)):
        with (args.output / (name + ".json")).open("x") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()

"""Compare identical source rectangles in two local, hash-checked mobile editions."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import pymupdf as pdf

from .compare_layout import inspect
from .mobile_probe import glyphs

KINDS = {
    "formula",
    "facsimile",
    "math_context",
    "paragraph",
    "encoding_crop",
    "glyph_line",
}


def inventory(folder, report, edition):
    doc = json.loads((folder / "reading.json").read_bytes())
    if doc["source_hash"] != report["source_sha256"]:
        raise ValueError("Wrong document")
    blocks = {b["id"]: b for b in doc["blocks"]}
    regions = {}
    missing = 0
    for rows in report["outputs"][edition]["crop_areas"].values():
        for crop in rows:
            if crop["kind"] not in KINDS:
                continue
            if crop["id"] not in blocks:
                missing += 1
                continue
            anchor = blocks[crop["id"]]["anchor"]
            rect = pdf.Rect(anchor["bbox"])
            key = (anchor["page"], tuple(rect))
            if key in regions:
                raise ValueError("Duplicate source region")
            # The reflow canvas is measured at four source pixels per point.
            # Original crops have one point of padding at either edge.
            span = crop["pixels"][0] / 4 if "flow" in crop else rect.width + 2
            regions[key] = pdf.Rect(crop["box"]).width / span, crop["kind"]
    return regions, missing


def compare(source, before, after, width=390):
    reports = [inspect(folder / "study.pdf") for folder in (before, after)]
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if any(r["source_sha256"] != digest for r in reports):
        raise ValueError("The two editions must share an original")
    output = {}
    with pdf.open(source) as original:
        for edition in ("reading", "concise"):
            if any(edition not in report["outputs"] for report in reports):
                continue
            (old, skip_old), (new, skip_new) = [
                inventory(folder, r, edition)
                for folder, r in zip((before, after), reports, strict=True)
            ]
            stats = Counter(
                old_regions=len(old),
                new_regions=len(new),
                unmapped_old=skip_old,
                unmapped_new=skip_new,
            )
            last = 0
            for key in sorted(old):
                n, bbox = key
                if last != n:
                    page = original[n - 1]
                    if page.rotation:
                        page.remove_rotation()
                    chars = list(glyphs(page))
                    last = n
                rect = pdf.Rect(bbox)
                sizes = [s for center, s, _ in chars if s >= 9 and center in rect]
                if key not in new:
                    stats["unmatched_chars"] += len(sizes)
                    continue
                x, kind = old[key]
                y, _ = new[key]
                stats["matched"] += 1
                stats["smaller"] += y < x - 0.0001
                stats["larger"] += y > x + 0.0001
                stats["chars"] += len(sizes)
                for cutoff in (10, 12):
                    for name, scale in (("old", x), ("new", y)):
                        below = sum(scale * width / 320 * s < cutoff for s in sizes)
                        stats[name + str(cutoff)] += below
                        if kind == "formula":
                            stats["formula_" + name + str(cutoff)] += below
            output[edition] = dict(stats)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--width", type=int, default=390)
    args = parser.parse_args()
    print(
        json.dumps(compare(args.source, args.before, args.after, args.width), indent=2)
    )

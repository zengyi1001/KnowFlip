"""Estimate nominal source type size inside delivered bitmaps at fit-to-width.

Measures text-layer character centers, not OCR, visible ink height or human comfort.
The full-width counterfactual keeps each recorded source rectangle indivisible.
"""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf as pdf

from .compare_layout import inspect


def glyphs(page):
    rows = page.get_text(
        "rawdict", flags=pdf.TEXTFLAGS_RAWDICT & ~pdf.TEXT_PRESERVE_IMAGES
    )
    line_id = 0
    for block in rows["blocks"]:
        for line in block.get("lines", ()):
            line_id += 1
            for span in line["spans"]:
                for char in span["chars"]:
                    if char["c"].strip():
                        l, t, r, b = char["bbox"]
                        yield ((l + r) / 2, (t + b) / 2), span["size"], line_id


def probe(source, reading, width=390, cutoff=12):
    report = inspect(reading)
    raw = json.loads(reading.with_name("reading.json").read_bytes())
    if (
        raw["source_hash"] != report["source_sha256"]
        or hashlib.sha256(source.read_bytes()).hexdigest() != raw["source_hash"]
    ):
        raise ValueError("Input hashes differ")
    blocks = {b["id"]: b for b in raw["blocks"]}
    results = {}
    with pdf.open(source) as original:
        for edition in ("reading", "concise"):
            if edition not in report["outputs"]:
                continue
            meta = report["outputs"][edition]
            path = (
                reading if edition == "reading" else reading.with_suffix(".concise.pdf")
            )
            grouped = defaultdict(Counter)
            observed = set()
            warnings = {
                p
                for issue in report["issues"]
                if issue["edition"] == edition and issue["code"] == "small"
                for p in issue["pages"]
            }
            cached = None
            rows = []
            with pdf.open(path) as delivered:
                for number, areas in meta["crop_areas"].items():
                    if not areas:
                        continue
                    page = delivered[int(number) - 1]
                    images = page.get_image_info(hashes=True)
                    for crop in areas:
                        kind = crop["kind"]
                        counts = grouped[kind]
                        counts["images"] += 1
                        target = pdf.Rect(crop["box"])
                        matches = [
                            im
                            for im in images
                            if im["digest"].hex() == crop["digest"]
                            and max(
                                abs(x - y)
                                for x, y in zip(im["bbox"], target, strict=True)
                            )
                            < 0.2
                        ]
                        if len(matches) != 1:
                            raise ValueError("No unique matching PDF image")
                        block = blocks.get(crop["id"])
                        if not block or kind == "table_detail":
                            counts["unmapped"] += 1
                            continue
                        anchor = block["anchor"]
                        if anchor["page"] != cached:
                            cached = anchor["page"]
                            src = original[cached - 1]
                            if src.rotation:
                                src.remove_rotation()
                            chars = list(glyphs(src))
                        rect = pdf.Rect(anchor["bbox"]) & src.rect
                        # Sample the source content box without raster bleed.
                        if kind == "formula" and block.get("formula_clip"):
                            top, bottom = block["formula_clip"]
                            rect &= pdf.Rect(rect.x0, top, rect.x1, bottom)
                        sizes = [
                            (size, line) for point, size, line in chars if point in rect
                        ]
                        if not sizes:
                            counts["no_text"] += 1
                            continue
                        actual = (
                            pdf.Rect(matches[0]["bbox"]).width / page.rect.width * width
                        )
                        # Reflow stacks source strips at four pixels per point.
                        # The original box no longer has the aspect of the image.
                        source_width = (
                            matches[0]["width"] / 4 if crop.get("flow") else rect.width
                        )
                        small = full = 0
                        for size, _ in sizes:
                            below = size * actual / source_width < cutoff
                            still_small = size * width / source_width < cutoff
                            small += below
                            full += still_small
                            if size >= 9:
                                counts["at_least_9pt"] += 1
                                counts["small_among_at_least_9pt"] += below
                                counts["small_full_width_among_at_least_9pt"] += (
                                    still_small
                                )
                        counts["characters"] += len(sizes)
                        counts["below"] += small
                        counts["below_full_width"] += full
                        if small:
                            observed.add(int(number))
                        rows.append(
                            {
                                "page": int(number),
                                "id": crop["id"],
                                "kind": kind,
                                "characters": len(sizes),
                                "source_lines": len({line for _, line in sizes}),
                                "below": small,
                                "below_full_width": full,
                            }
                        )
            if sum(x["images"] for x in grouped.values()) != meta["verified_crops"]:
                raise ValueError("Incomplete image inventory")
            results[edition] = {
                "kinds": dict(grouped),
                "pages_below": len(observed),
                "pages_warned": len(warnings),
                "pages_below_without_warning": len(observed - warnings),
                "regions": rows,
            }
    return results


def summarize(docs):
    totals = defaultdict(Counter)
    for doc in docs.values():
        for edition, data in doc.items():
            totals[edition]["documents"] += 1
            for name in ("pages_below", "pages_warned", "pages_below_without_warning"):
                totals[edition][name] += data[name]
            for counts in data["kinds"].values():
                totals[edition].update(counts)
    return dict(totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("sources", "index", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--width", type=int, default=390)
    parser.add_argument("--cutoff", type=int, default=12)
    args = parser.parse_args()
    if min(args.width, args.cutoff) <= 0:
        parser.error("Width and cutoff must be positive")
    docs = {}
    for key, entry in json.loads(args.index.read_bytes()).items():
        if Path(key).name != key:
            raise ValueError("Invalid input ID")
        docs[key] = probe(
            args.sources / (key + ".pdf"),
            Path(entry).with_name("study.pdf"),
            args.width,
            args.cutoff,
        )
    totals = summarize(docs)
    with args.output.open("x") as f:
        json.dump(
            {
                "width": args.width,
                "cutoff": args.cutoff,
                "documents": docs,
                "summary": totals,
            },
            f,
            indent=2,
        )
    print(json.dumps(totals))


if __name__ == "__main__":
    main()

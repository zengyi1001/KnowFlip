"""Offline proof of larger line views for mixed prose and math in verified crops."""

import argparse
import hashlib
import itertools
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import pymupdf as pdf

from paperflow.mobile import ACCENT, MUTED, RULE, WIDTH, write

from .compare_layout import inspect

GAP = re.compile(r"[a-zA-Z]{2}[,.;:]?(?= [a-zA-Z]{2})")
MARGIN = 14
AVAILABLE = WIDTH - 2 * MARGIN


@dataclass
class View:
    pix: pdf.Pixmap
    pieces: list
    font: float
    scale: float
    old_scale: float
    count: int


def boundaries(chars, box, size):
    """Use spaces within prose runs, never a visual gap alone."""
    gaps = defaultdict(list)
    for line in chars:
        # TeX and other producers often put spaces in separate PDF spans.
        # Preserve paint order and break the run at any script or baseline shift.
        letters = ((c, span["size"]) for span in line["spans"] for c in span["chars"])

        def baseline(item):
            c, font_size = item
            if abs(font_size - size) <= 0.06 * size:
                return round(c["origin"][1], 1)
            return None

        for base, run in itertools.groupby(letters, baseline):
            if base is None:
                continue
            group = [c for c, _ in run]
            text = "".join(c["c"] for c in group)
            if len(text) != len(group):
                continue
            for m in GAP.finditer(text):
                space = group[m.end()]
                left = group[m.end() - 1]["bbox"][2]
                right = group[m.end() + 1]["bbox"][0]
                if (
                    pdf.Rect(space["bbox"]) in box
                    and 0.08 * size <= right - left <= 0.85 * size
                ):
                    gaps[base].append((left, right))
    return gaps


def inside(c, box):
    x, y, r, b = c["bbox"]
    return ((x + r) / 2, (y + b) / 2) in box


def plan(pix, box, lines, old_width):
    """Abstain on uncertain baselines, non-prose, columns or missing white seams."""
    chars = [
        (c, s["size"])
        for line in lines
        for s in line["spans"]
        for c in s["chars"]
        if c["c"].strip() and inside(c, box)
    ]
    if len(chars) < 60 or any(l["dir"] != (1, 0) for l in lines):
        return
    size = median(s for c, s in chars)
    w, h = pix.width, pix.height
    if not size or pix.n != 3 or pix.alpha or w * h > 4_000_000:
        return
    gaps = boundaries(lines, box, size)
    baselines = sorted(gaps)
    if len(baselines) < 2 or any(
        not 1.03 * size <= b - a <= 1.9 * size for a, b in itertools.pairwise(baselines)
    ):
        return
    sx, sy = w / box.width, h / box.height
    if abs(sx - sy) > 0.05 * sx or size * sx * old_width / w * 390 / WIDTH >= 12:
        return
    em = size * sx
    pixels = pix.samples
    blank = b"\xff" * (w * 3)
    edges = [0]
    for a, b in itertools.pairwise(baselines):
        y = (a - box.y0) * sy
        end = (b - box.y0) * sy
        options = [
            i
            for i in range(max(1, round(y)), min(h, round(end - 0.48 * em)))
            if pixels[i * w * 3 : (i + 1) * w * 3] == blank
        ]
        if not options:
            return
        edges.append(min(options, key=lambda i: abs(i - y - 0.29 * em)))
    edges.append(h)
    if min(b - a for a, b in itertools.pairwise(edges)) < 0.75 * em:
        return
    pieces = []
    for i, base in enumerate(baselines):
        top, bot = edges[i : i + 2]
        row = []
        for c, s in chars:
            x0, y0, x1, y1 = c["bbox"]
            if top <= ((y0 + y1) * 0.5 - box.y0) * sy < bot:
                if (
                    abs(c["origin"][1] - base)
                    > (0.18 if s > 0.88 * size else 0.55) * size
                ):
                    return
                row.append((x0, x1))
        row.sort()
        if not row or any(
            b[0] - a[1] > 1.65 * size for a, b in itertools.pairwise(row)
        ):
            return
        if row[0][0] - box.x0 > 2.5 * size:
            return
        cuts = []
        for left, right in gaps[base]:
            if any(a < right and b > left for a, b in row):
                continue
            for x in range(
                max(2, round((left - box.x0) * sx)),
                min(w - 1, round((right - box.x0) * sx)),
            ):
                if 0.30 * w < x < 0.70 * w and all(
                    pixels[(y * w + x - 1) * 3 : (y * w + x + 1) * 3] == b"\xff" * 6
                    for y in range(top, bot)
                ):
                    cuts.append(x)
        if not cuts:
            if i != len(baselines) - 1 or row[-1][1] - box.x0 > box.width * 0.64:
                return
            cut = int(0.65 * w)
            if not all(
                pixels[(y * w + cut) * 3 : (y + 1) * w * 3] == blank[cut * 3 :]
                for y in range(top, bot)
            ):
                return
            pieces.append((0, top, cut, bot))
            continue
        cut = min(cuts, key=lambda x: abs(x - w / 2))
        pieces.extend([(0, top, cut, bot), (cut, top, w, bot)])
    scale = min(13 / em, AVAILABLE / max(b[2] - b[0] for b in pieces))
    if scale * em * 390 / WIDTH < 12 or scale < 1.25 * old_width / w:
        return
    return View(pix, pieces, em, scale, old_width / w, len(chars))


def extract(pix, rect):
    x, y, r, b = rect
    return pdf.Pixmap(
        pdf.csRGB,
        r - x,
        b - y,
        b"".join(
            pix.samples_mv[(i * pix.width + x) * 3 : (i * pix.width + r) * 3]
            for i in range(y, b)
        ),
        False,
    )


def verify(page, view, placements):
    """Rebuild the original RGB crop from the serialized PDF in paint order."""
    images = page.get_image_info(xrefs=True)
    if len(images) != len(view.pieces) + 1 or images[0]["digest"] != view.pix.digest:
        raise ValueError("Preview image inventory mismatch")
    w, h = view.pix.width, view.pix.height
    data = bytearray(b"\xff" * w * h * 3)
    last = images[0]["bbox"][3]
    for entry, rect, target in zip(images[1:], view.pieces, placements, strict=True):
        x, y, r, b = rect
        tile = pdf.Pixmap(page.parent, entry["xref"])
        box = pdf.Rect(entry["bbox"])
        if (
            (tile.width, tile.height, tile.n) != (r - x, b - y, 3)
            or box.y0 < last
            or box not in page.rect
            or any(abs(a - b) > 0.05 for a, b in zip(box, target))
        ):
            raise ValueError("Invalid serialized tile")
        last = box.y1
        buf = tile.samples
        for j in range(tile.height):
            offset = ((y + j) * w + x) * 3
            data[offset : offset + tile.stride] = buf[
                j * tile.stride : (j + 1) * tile.stride
            ]
    if data != view.pix.samples:
        raise ValueError("Original pixels cannot be reconstructed")


def render(view, source_page, number):
    pix = view.pix
    before = pix.width * view.old_scale
    height = pix.height * view.old_scale
    top = 58 + height + 56
    positions = []
    for x, y, r, b in view.pieces:
        target = pdf.Rect(
            MARGIN, top, MARGIN + (r - x) * view.scale, top + (b - y) * view.scale
        )
        positions.append(target)
        top = target.y1 + max(2, view.scale * view.font * 0.28)
    if top + 26 > 14400:
        raise ValueError("Preview exceeds the PDF page limit")
    with pdf.open() as doc:
        page = doc.new_page(width=WIDTH, height=top + 26)
        write(page, MARGIN, 21, "KnowFlip", 11, ACCENT, True)
        write(
            page,
            WIDTH - 141,
            21,
            f"原稿 {source_page} 页    阅读版 {number} 页",
            9,
            MUTED,
        )
        page.draw_line((MARGIN, 31), (WIDTH - MARGIN, 31), color=RULE)
        write(page, MARGIN, 48, "当前排版", 10, MUTED)
        left = (WIDTH - before) / 2
        page.insert_image(pdf.Rect(left, 58, left + before, 58 + height), pixmap=pix)
        page.draw_line((MARGIN, 72 + height), (WIDTH - MARGIN, 72 + height), color=RULE)
        write(page, MARGIN, 96 + height, "分行放大试样", 11, ACCENT, True)
        for rect, target in zip(view.pieces, positions, strict=True):
            page.insert_image(target, pixmap=extract(pix, rect))
        write(page, MARGIN, top + 13, "局部预览    保留原图字形与上下标", 8, MUTED)
        doc.subset_fonts()
        out = doc.tobytes(garbage=4, deflate=True)
    with pdf.open(stream=out, filetype="pdf") as doc:
        verify(doc[0], view, positions)
    return out


def trial(source, folder, out):
    reading = folder / "study.pdf"
    report = inspect(reading)
    raw = json.loads((folder / "reading.json").read_bytes())
    if (
        hashlib.sha256(source.read_bytes()).hexdigest() != raw["source_hash"]
        or raw["source_hash"] != report["source_sha256"]
    ):
        raise ValueError("Unpaired source")
    blocks = {b["id"]: b for b in raw["blocks"]}
    rows = []
    counts = Counter()
    with pdf.open(source) as src, pdf.open(reading) as doc:
        for number, areas in report["outputs"]["reading"]["crop_areas"].items():
            page = doc[int(number) - 1]
            for crop in areas:
                if crop["kind"] not in ("formula", "facsimile"):
                    continue
                counts["crops"] += 1
                b = blocks.get(crop["id"])
                if not b:
                    continue
                a = b["anchor"]
                original = src[a["page"] - 1]
                if original.rotation:
                    continue
                box = (pdf.Rect(a["bbox"]) + (-1, -1, 1, 1)) & original.rect
                if crop["kind"] == "formula" and b.get("formula_clip"):
                    top, bottom = b["formula_clip"]
                    box &= pdf.Rect(box.x0, top, box.x1, bottom)
                area = pdf.Rect(crop["box"])
                if box.height < 16 or box.width < 220:
                    continue
                entries = [
                    e
                    for e in page.get_image_info(xrefs=True)
                    if e["digest"].hex() == crop["digest"]
                    and max(abs(x - y) for x, y in zip(e["bbox"], area)) < 0.2
                ]
                if len(entries) != 1:
                    raise ValueError("Mismatched delivered crop")
                pix = pdf.Pixmap(doc, entries[0]["xref"])
                if pix.digest.hex() != crop["digest"]:
                    raise ValueError("Image digest mismatch")
                text = original.get_text(
                    "rawdict",
                    clip=box,
                    flags=pdf.TEXTFLAGS_RAWDICT & ~pdf.TEXT_PRESERVE_IMAGES,
                )
                lines = [
                    line for block in text["blocks"] for line in block.get("lines", ())
                ]
                view = plan(pix, box, lines, area.width)
                if not view:
                    continue
                name = f"sample-{len(rows) + 1}.pdf"
                data = render(view, a["page"], number)
                with (out / name).open("xb") as f:
                    f.write(data)
                rows.append(
                    {
                        "file": name,
                        "id": crop["id"],
                        "source_page": a["page"],
                        "page": int(number),
                        "characters": view.count,
                        "old_px": round(view.font * view.old_scale * 390 / WIDTH, 1),
                        "new_px": round(view.font * view.scale * 390 / WIDTH, 1),
                    }
                )
    return {
        "sha256": raw["source_hash"],
        "crops": counts["crops"],
        "verified": len(rows),
        "samples": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sources", "index", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    docs = {}
    for key, path in json.loads(args.index.read_bytes()).items():
        if not re.fullmatch("[a-zA-Z0-9_-]+", key):
            raise ValueError("Unexpected input key")
        dest = args.output / key
        dest.mkdir()
        doc = trial(args.sources / (key + ".pdf"), Path(path).parent, dest)
        docs[key] = doc
        print(key, doc["verified"], doc["crops"], flush=True)
    (args.output / "report.json").write_text(json.dumps(docs, indent=2))


if __name__ == "__main__":
    main()

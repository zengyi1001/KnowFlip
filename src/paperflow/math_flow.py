"""Wrap mixed prose as original ink. Never split a mathematical run."""

import itertools
import re
from collections import defaultdict
from statistics import median

import pymupdf as pdf

from .table_detail import DENSITY

GAP = re.compile(r"[a-zA-Z]{2}[,.;:]?(?= [a-zA-Z]{2})")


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


def flow(page, box, old, available, limit):
    """Measure in source pixels once. Keep whole images on any ambiguity."""
    if box.width > 900 or box.height > 200 or box.width * box.height > 110000:
        return
    lines = [
        line
        for block in page.get_text(
            "rawdict",
            clip=box + (-2, -3, 2, 3),
            flags=pdf.TEXTFLAGS_RAWDICT & ~pdf.TEXT_PRESERVE_IMAGES,
        )["blocks"]
        for line in block.get("lines", [])
    ]
    chars = [
        (c, s["size"])
        for line in lines
        for s in line["spans"]
        for c in s["chars"]
        if c["c"].strip() and inside(c, box)
    ]
    if len(chars) < 32 or len(chars) > 2500 or any(l["dir"] != (1, 0) for l in lines):
        return
    size = median(s for c, s in chars)
    if not 7 <= size <= 16 or size * old >= 10:
        return
    gaps = boundaries(lines, box, size)
    bases = sorted(
        {round(c["origin"][1], 1) for c, s in chars if abs(s - size) < 0.06 * size}
    )
    if (
        not gaps
        or not bases
        or any(
            not 1.02 * size <= b - a <= 1.94 * size
            for a, b in itertools.pairwise(bases)
        )
    ):
        return
    image = page.get_pixmap(matrix=pdf.Matrix(DENSITY, DENSITY), clip=box)
    pieces = partition(image, bases, gaps, chars, size)
    if not pieces:
        return
    width = max(x1 - x for x, y, x1, y1 in pieces)
    height = sum(y1 - y for x, y, x1, y1 in pieces)
    scale = min(13 / size, available * DENSITY / width, limit * DENSITY / height, 1.5)
    if scale >= old * 1.22 and scale * size >= 10:
        return pieces, width, height, scale


def partition(image, bases, gaps, chars, size):
    w, h = image.width, image.height
    data = image.samples
    white = b"\xff" * (w * 3)
    edges = [0]
    for a, b in itertools.pairwise(bases):
        y = a * DENSITY - image.y
        choices = [
            i
            for i in range(
                max(1, round(y)), min(h, round((b - size * 0.48) * DENSITY - image.y))
            )
            if data[i * w * 3 : (i + 1) * w * 3] == white
        ]
        if not choices:
            return
        edges.append(min(choices, key=lambda i: abs(i - y - 0.29 * size * DENSITY)))
    edges.append(h)
    pieces = []
    for base, (top, bot) in zip(bases, itertools.pairwise(edges), strict=True):
        row = []
        for c, s in chars:
            x, y, r, b = c["bbox"]
            if top <= (y + b) * 0.5 * DENSITY - image.y < bot:
                if (
                    abs(c["origin"][1] - base)
                    > (0.18 if s > 0.88 * size else 0.55) * size
                ):
                    return
                row.append((x, r))
        row.sort()
        if (
            not row
            or any(b[0] - a[1] > 1.65 * size for a, b in itertools.pairwise(row))
            or bot - top < 0.7 * size * DENSITY
        ):
            return
        if (row[0][0] * DENSITY - image.x) > 2.5 * size * DENSITY:
            return
        cuts = []
        for left, right in gaps[base]:
            if any(a < right and b > left for a, b in row):
                continue
            for x in range(
                round(left * DENSITY - image.x), round(right * DENSITY - image.x)
            ):
                if 0.28 * w < x < 0.72 * w and all(
                    data[(i * w + x - 1) * 3 : (i * w + x + 1) * 3] == b"\xff" * 6
                    for i in range(top, bot)
                ):
                    cuts.append(x)
        # A short final row may keep all its ink on one line.
        tail = round(0.64 * w)
        if bot == h and all(
            data[(i * w + tail) * 3 : (i + 1) * w * 3] == white[tail * 3 :]
            for i in range(top, bot)
        ):
            pieces.append((0, top, tail, bot))
        elif cuts:
            cut = min(cuts, key=lambda x: abs(x - w / 2))
            pieces.extend([(0, top, cut, bot), (cut, top, w, bot)])
        else:
            return
    if len(pieces) > len(bases):
        return pieces


def compose(image, pieces, width, height):
    """Stack exact RGB strips. Every seam has been checked for blank ink."""
    samples = image.samples_mv
    rows = []
    if isinstance(pieces, dict):
        a, b = pieces["blank"]
        for y in range(height):
            start = y * image.stride
            rows.extend(
                [
                    samples[start : start + a * 3],
                    samples[start + b * 3 : start + image.stride],
                ]
            )
        return pdf.Pixmap(pdf.csRGB, width, height, b"".join(rows), False)
    for x, y, r, b in pieces:
        pad = b"\xff" * (3 * (width - r + x))
        for i in range(y, b):
            rows.extend(
                [samples[(i * image.width + x) * 3 : (i * image.width + r) * 3], pad]
            )
    return pdf.Pixmap(pdf.csRGB, width, height, b"".join(rows), False)


def clear_edges(page, rect):
    """Find a white seam near each line edge instead of copying ink from adjacent rows."""
    if rect.width > 1200 or rect.height < 6:
        return None
    edges = []
    for y, direction in ((rect.y0, 1), (rect.y1, -1)):
        band = pdf.Rect(rect.x0 - 1, y - 2, rect.x1 + 1, y + 2)
        pix = page.get_pixmap(clip=band, matrix=pdf.Matrix(4, 4), colorspace=pdf.csGRAY)
        data = pix.samples
        choices = []
        for row in range(1, pix.height - 1):
            pos = (pix.y + row + 0.5) / 4
            if (
                -1 <= (pos - y) * direction <= 0.8
                and min(
                    data[(row - 1) * pix.stride : (row + 2) * pix.stride], default=0
                )
                == 255
            ):
                choices.append(pos)
        edges.append(
            min(choices, key=lambda v: abs(v - y)) if choices else y - direction
        )
    return tuple(edges)


def equation_space(page, rect, text, normal, available):
    """Contract only a verified empty strip before a separate equation number."""
    tags = re.findall(r"(?<!\S)\(\d{1,4}(?:\.\d+)?[a-z]?\)(?=\s|$)", text)
    if len(tags) != 1 or normal >= 1.18 or rect.height > 110 or rect.width > 900:
        return
    words = page.get_text("words", clip=rect)
    if len(words) < 2:
        return
    tail = max(words, key=lambda w: w[2])
    if tail[4] != tags[0] or tail[2] < rect.x1 - 6 or tail[0] < rect.x1 - 50:
        return
    left = max(w[2] for w in words if w is not tail)
    if tail[0] - left < max(44, 0.18 * rect.width):
        return
    image = page.get_pixmap(matrix=pdf.Matrix(DENSITY, DENSITY), clip=rect)
    a = round((left + 7) * DENSITY) - image.x
    b = round((tail[0] - 7) * DENSITY) - image.x
    if not 0 < a < b < image.width:
        return
    width = image.width - b + a
    scale = min(1.35, available * DENSITY / width)
    if scale < normal * 1.15:
        return
    data = image.samples
    for i in range(image.height):
        start = i * image.stride
        if data[start + 3 * a : start + 3 * b] != b"\xff" * (3 * (b - a)):
            return
    return {"blank": [a, b]}, width, image.height, scale

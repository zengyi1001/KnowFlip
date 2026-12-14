"""Narrow glyph fallback only after the study and deletion plans are frozen."""

import re
from dataclasses import replace
from itertools import groupby, pairwise

import pymupdf as pdf

from . import SourceAnchor
from .mobile import MEASURE, display_groups, glyph
from .parser import block_text
from .reading import normalize


def missing(text):
    return any(glyph(char, False)[0] is None for char in text)


def narrow_line(page, bounds, text, font_size, size):
    """Keep only a line-sized span around unsupported glyphs, at a visible word gap."""
    target = MEASURE * font_size / size
    if bounds.width <= target or bounds.width > 4 * target:
        return None
    tokens = text.split()
    if len(tokens) > 80 or bounds.height > 48:
        return None
    words = page.get_text(
        "words",
        clip=bounds + (-0.1, -0.1, 0.1, 0.1),
        flags=pdf.TEXTFLAGS_WORDS & ~pdf.TEXT_PRESERVE_LIGATURES,
    )
    if (
        len(words) != len(tokens)
        or any(
            normalize(word[4]) != re.sub(r"[_^]\(([^()]+)\)", r"\1", token)
            for token, word in zip(tokens, words, strict=True)
        )
        or any(a[2] > b[0] for a, b in pairwise(words))
    ):
        return None
    # Crossing a fraction, a rule, or italic overhang would corrupt the symbol.
    # Confirm that the crop's one-point padding fits inside a clear strip.
    gaps = {0: bounds.x0, len(tokens): bounds.x1}
    for i in range(1, len(tokens)):
        a, b = words[i - 1][2], words[i][0]
        if b - a < 3:
            continue
        x = (a + b) / 2
        band = pdf.Rect(x - 1.15, bounds.y0 - 1, x + 1.15, bounds.y1 + 1)
        ink = page.get_pixmap(clip=band, matrix=pdf.Matrix(4, 4), colorspace=pdf.csGRAY)
        if min(ink.samples, default=0) == 255:
            gaps[i] = x
    bad = [i for i, t in enumerate(tokens) if missing(t)]
    if not bad:
        return None
    spans = [
        (x1 - x0, i, j)
        for i, x0 in gaps.items()
        if i <= bad[0]
        for j, x1 in gaps.items()
        if j > bad[-1] and x1 - x0 <= target * 1.1
    ]
    if not spans:
        return None
    _, i, j = max(spans)
    return [
        (
            pdf.Rect(gaps[a], bounds.y0, gaps[b], bounds.y1),
            " ".join(tokens[a:b]),
            a == i,
        )
        for a, b in ((0, i), (i, j), (j, len(tokens)))
        if b > a
    ]


def row_parts(blocks, lines, page, size):
    """The mobile renderer pads crops by one point. Keep touching rows together."""
    if not 2 <= len(lines) <= 48 or any(
        not line["spans"] or line["dir"] != (1, 0) for line in lines
    ):
        return ()
    runs = []
    for line in lines:
        box = pdf.Rect(line["bbox"])
        if box.is_empty or (runs and box.y0 < runs[-1][0].y0):
            return ()
        unavailable = missing(normalize(block_text([line])))
        if runs and (
            box.y0 - runs[-1][0].y1 < 1.25
            or runs[-1][1][-1]["spans"][-1]["text"].rstrip().endswith(("-", "\xad"))
        ):
            runs[-1][0].include_rect(box)
            runs[-1][1].append(line)
            runs[-1][2] |= unavailable
        else:
            runs.append([box, [line], unavailable])
    if len({r[2] for r in runs}) < 2:
        return ()
    first = blocks[0]
    fragments = []
    for bounds, pieces, crop in runs:
        text = normalize(block_text(pieces))
        if not text or missing(text) != crop:
            return ()
        if crop and len(pieces) == 1:
            font_size = max(s["size"] for s in pieces[0]["spans"])
            narrowed = narrow_line(page, bounds, text, font_size, size)
            if narrowed:
                fragments.extend(narrowed)
                continue
        fragments.append((bounds, text, crop))
    parts = []
    # Never union narrowed image boxes. A wider neighbour could reintroduce
    # text that is already present in an adjacent reflowed fragment.
    for top, group in groupby(fragments, key=lambda r: r[0].y0 if r[2] else None):
        rect = pdf.Rect()
        rows = []
        for bounds, text, _ in group:
            rect |= bounds
            rows.append(text)
        parts.append(
            replace(
                first,
                id=f"{first.id}.row{len(parts) + 1}",
                kind="glyph_line" if top is not None else "glyph_context",
                anchor=SourceAnchor(first.anchor.page, tuple(rect)),
                text=normalize("\n".join(rows)),
                has_scripts=any(b.has_scripts for b in blocks),
            )
        )

    # In particular, do not bring back any removed sentence, or guess a word at
    # a hyphenated boundary. Whitespace between editorial splits may differ.
    def characters(items):
        return re.sub(r"(?<=[。！？]) +", "", " ".join(b.text for b in items))

    return tuple(parts) if characters(parts) == characters(blocks) else ()


def recover_rows(source, paper, size):
    """Only unique, unchanged PDF blocks qualify. Otherwise use the full box."""
    if not any(b.kind == "paragraph" and missing(b.text) for b in paper.blocks):
        return paper
    result = []
    cached = None
    flags = (
        pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES & ~pdf.TEXT_PRESERVE_LIGATURES
    )
    with pdf.open(stream=source, filetype="pdf") as doc:
        for _, group in display_groups(
            paper.blocks,
            key=lambda b: (
                b.source_ids if b.source_ids and b.kind == "paragraph" else (b.id,)
            ),
        ):
            blocks = list(group)
            paragraphs = [b for b in blocks if b.kind == "paragraph"]
            if not any(missing(b.text) for b in paragraphs) or any(
                b.anchor != paragraphs[0].anchor for b in paragraphs
            ):
                result.extend(blocks)
                continue
            anchor = paragraphs[0].anchor
            if cached != anchor.page:
                page = doc[anchor.page - 1]
                if page.rotation:
                    page.remove_rotation()
                originals = page.get_text("dict", flags=flags)["blocks"]
                cached = anchor.page
            matches = [b for b in originals if tuple(b["bbox"]) == anchor.bbox]
            parts = ()
            if len(matches) == 1:
                parts = row_parts(paragraphs, matches[0]["lines"], page, size)
            if parts:
                # As for the whole-box fallback, annotations follow the source box.
                result.extend(parts)
                result.extend(b for b in blocks if b.kind == "vocabulary")
            else:
                result.extend(blocks)
    return replace(paper, blocks=tuple(result))

"""Keep a variable together with two superposed scripts from different PDF rows."""

import re
from itertools import pairwise

import pymupdf as pdf

# A single measured run can contain indexed groups like (i) or f(x).
# Nested markers, extra levels and unmatched parentheses remain explicit.
SCRIPT = re.compile(r"[_^]\((?:[^()\s_^]|\([^()\s_^]{1,10}\)){1,12}\)")


class ScriptedText(str):
    """Only measured shifts opt in to typesetting, never literal source syntax."""


class PairedText(ScriptedText):
    """Every consecutive pair has an independently measured common base."""


def script_boxes(blocks):
    """Find a raised suffix followed in paint order by a lowered prefix.

    Require both measured shifts relative to a full-size base glyph. Use the
    last part of the base span, which may contain a whole sentence.
    """
    lines = (line for block in blocks for line in block.get("lines", ()))
    for a, b in pairwise(lines):
        if (
            a["dir"] != (1, 0)
            or b["dir"] != (1, 0)
            or len(a["spans"]) < 2
            or not b["spans"]
        ):
            continue
        base, high = a["spans"][-2:]
        low = b["spans"][0]
        size = base["size"]
        y = base["origin"][1]
        if not (
            high["flags"] & pdf.TEXT_FONT_SUPERSCRIPT
            and 0 < size
            and 0.5 * size <= high["size"] <= 0.86 * size
            and abs(low["size"] - high["size"]) <= 0.04 * size
            and 0.15 * size <= y - high["origin"][1] <= 0.65 * size
            and 0.1 * size <= low["origin"][1] - y <= 0.5 * size
            and base["text"].strip()
            and low["text"].strip()
            and high["text"].strip()
        ):
            continue
        left, top, bottom = (pdf.Rect(s["bbox"]) for s in (base, high, low))
        if (
            abs(left.x1 - top.x0) <= 0.35 * size
            and min(top.x1, bottom.x1) - max(top.x0, bottom.x0)
            >= 0.45 * min(top.width, bottom.width)
            > 0
            and abs(top.x0 - bottom.x0) <= size * 0.25
        ):
            left.x0 = max(left.x0, left.x1 - 0.55 * size)
            yield left, top, bottom


def contains(box, part):
    return (
        box.x0 <= part.x0 + 0.3
        and box.y0 <= part.y0 + 0.3
        and box.x1 >= part.x1 - 0.3
        and box.y1 >= part.y1 - 0.3
    )


def paired_rows(group, blocks, block_text):
    """Recover only consecutive, verbatim source blocks joined by a measured pair."""
    if any(kind not in ("paragraph", "list_item") for _, kind, _ in group):
        return
    sources = {}
    for i, b in enumerate(blocks):
        key = tuple(b["bbox"])
        sources[key] = -1 if key in sources else i
    indices = [sources.get(tuple(rect), -1) for rect, _, _ in group]
    if indices[0] < 0 or indices != list(range(indices[0], indices[0] + len(group))):
        return
    rows = []
    pairs = []
    for index, (_, _, text) in zip(indices, group, strict=True):
        lines = blocks[index]["lines"]
        if (
            not lines
            or any(l["dir"] != (1, 0) or not l["spans"] for l in lines)
            or block_text(lines) != text
        ):
            return
        if rows:
            # Never turn a fraction, a detached index or a literal marker
            # into two scripts. Require an alphabetic base and measured offsets.
            edge = [rows[-1], lines[0]]
            if not any(script_boxes([{"lines": edge}])):
                return
            base, high = rows[-1]["spans"][-2:]
            low = lines[0]["spans"][0]
            if not base["text"][-1:].isalpha():
                return
            pairs.append(f"^({high['text'].strip()})_({low['text'].strip()})")
            rows[-1] = dict(rows[-1], spans=rows[-1]["spans"] + lines[0]["spans"])
            lines = lines[1:]
        rows.extend(lines)
    text = block_text(rows)
    if (
        not isinstance(text, ScriptedText)
        or re.search(r"[\ufe00-\ufe0f]", text)
        or not re.search(r"[a-zA-Z]{4}|[一-鿿]{3}", text)
    ):
        return
    markers = list(SCRIPT.finditer(text))
    if (
        len(markers) != text.count("^(") + text.count("_(")
        or any(not m.start() or text[m.start() - 1].isspace() for m in markers)
        or [a[0] + b[0] for a, b in pairwise(markers) if a.end() == b.start()] != pairs
    ):
        return
    return PairedText(text)


def detached_join(left, right):
    """A real raised suffix and a lowered prefix in separate text blocks."""
    return bool(re.search(r"\^\([^()]+\)$", left) and re.match(r"^_\([^()]+\)", right))


def preserve_pairs(items, blocks, *, block_text=None, paths=()):
    """Reflow verified wide prose runs and preserve compact uncertain joins as ink."""
    if not 2 <= len(items) <= 512:
        return items
    groups = []
    for parts in script_boxes(blocks):
        owners = []
        for part in parts:
            owners.append(
                {i for i, (box, _, _) in enumerate(items) if contains(box, part)}
            )
        if not all(owners) or set.intersection(*owners):
            continue
        indices = set.union(*owners)
        # A third, unrelated block between two owners must never be swallowed.
        if max(indices) - min(indices) + 1 == len(indices):
            groups.append((min(indices), max(indices)))
    if groups:
        items = repair_runs(items, blocks, groups, paths, block_text, allow_crop=True)
    # A paragraph's bounding box includes the blank area after its short
    # last line. Both scripts can fit that box even when the lower marker
    # belongs to the next paragraph. Try text reconstruction only: these
    # candidates alone never authorize a new crop.
    groups = []
    if block_text:
        for i, (a, b) in enumerate(pairwise(items)):
            if (
                isinstance(a[2], ScriptedText)
                and isinstance(b[2], ScriptedText)
                and detached_join(a[2], b[2])
            ):
                groups.append((i, i + 1))
    if groups:
        return repair_runs(items, blocks, groups, paths, block_text, allow_crop=False)
    return items


def repair_runs(items, blocks, groups, paths, block_text, *, allow_crop):
    # Resolve overlapping intervals together, e.g. two equations on one row.
    runs = []
    for start, end in sorted(groups):
        if runs and start <= runs[-1][1]:
            runs[-1] = (runs[-1][0], max(end, runs[-1][1]))
        else:
            runs.append((start, end))
    result = []
    cursor = 0
    for start, end in runs:
        if end - start > 6:
            continue
        group = items[start : end + 1]
        if any(
            kind
            not in ("formula", "facsimile", "paragraph", "list_item", "math_context")
            or not text
            for _, kind, text in group
        ):
            continue
        rect = pdf.Rect()
        for box, _, _ in group:
            rect.include_rect(box)
        if (
            block_text
            and rect.height <= 220
            and rect.width > 276
            and not any(
                (path["rect"] + (-0.1, -0.1, 0.1, 0.1)).intersects(rect)
                for path in paths
            )
            and (joined := paired_rows(group, blocks, block_text))
        ):
            result.extend(items[cursor:start])
            result.append((rect, group[0][1], joined))
            cursor = end + 1
            continue
        if (
            not allow_crop
            or rect.height > 58
            or any(
                not start <= i <= end
                and (box & rect).height > 1
                and (box & rect).width > 1
                for i, (box, _, _) in enumerate(items)
            )
        ):
            continue
        result.extend(items[cursor:start])
        result.append((rect, "formula", "\n".join(text for _, _, text in group)))
        cursor = end + 1
    return result + items[cursor:]

"""Bounded layout handling for complex plots and paragraph backgrounds."""

import pymupdf as pdf

DENSE_LIMIT = 5000


def white_rows(page, drawings):
    """Only ignore horizontal white strips painted *before* their own text."""
    if not 3 <= len(drawings) <= 150:
        return False
    first = drawings[0]["rect"]
    if any(
        path["type"] != "f"
        or path["fill"] != (1, 1, 1)
        or len(path["items"]) != 1
        or path["items"][0][0] != "re"
        or box.width < page.rect.width * 0.6
        or not 10 <= box.height <= 52
        or abs(first.x0 - box.x0) > 1
        or abs(first.x1 - box.x1) > 1
        for path in drawings
        for box in [path["rect"]]
    ):
        return False
    if page.get_image_info():
        return False
    log = page.get_bboxlog()
    if len(log) > 3000:
        return False
    for strip in drawings:
        box = strip["rect"]
        if not any(
            kind == "fill-text" and seq > strip["seqno"] and box.intersects(bounds)
            for seq, (kind, bounds) in enumerate(log)
        ) or any(
            kind != "fill-path" and box.intersects(bounds)
            for kind, bounds in log[: strip["seqno"]]
        ):
            return False
    return True


def bands(rects, axis, gap):
    """Split on empty strips. Include paths with zero width or height."""
    runs = []
    far = 0
    for box in sorted(rects, key=lambda b: b[axis]):
        if not runs or box[axis] > far + gap:
            runs.append([box])
            far = box[axis + 2]
        else:
            runs[-1].append(box)
            far = max(far, box[axis + 2])
    return runs


def bounds(group):
    return pdf.Rect(
        min(b.x0 for b in group),
        min(b.y0 for b in group),
        max(b.x1 for b in group),
        max(b.y1 for b in group),
    )


def panels(group):
    """Separate aligned plots only at a clear central gap, keeping colour keys."""
    whole = bounds(group)
    parts = bands(group, 0, 4)
    # Two substantial x-runs with at most one narrow legend after each.
    # Never split at the first gap between a plot and its own colour key.
    large = [
        i
        for i, part in enumerate(parts)
        if bounds(part).width >= 0.36 * whole.width and len(part) >= 100
    ]
    if (
        len(large) == 2
        and large[0] == 0
        and large[1] <= 2
        and len(parts) - large[1] <= 2
    ):
        split = large[1]
        a = bounds([r for band in parts[:split] for r in band])
        b = bounds([r for band in parts[split:] for r in band])
        if (
            min(a.width, b.width) >= whole.width * 0.4
            and min(a.height, b.height) >= whole.height * 0.8
            and b.x0 - a.x1 <= whole.width * 0.15
        ):
            return [a, b]
    return [whole]


def dense_items(page, paths, blocks):
    """Skip quadratic clustering. Ambiguous layouts retain the whole source page."""
    fallback = [(page.rect, "facsimile", "")]
    rects = [p["rect"] for p in paths]
    rects.extend(pdf.Rect(m["bbox"]) for m in page.get_image_info())
    groups = bands(rects, 1, 4)
    if len(groups) > 32 or len(blocks) > 500:
        return fallback
    rows = []
    for group in groups:
        box = bounds(group)
        # Isolated horizontal separators are still inventoried by quality.py.
        if len(group) == 1 and box.height < 1 and box.width > page.rect.width * 0.6:
            continue
        if box.width < 20 or box.height < 12 or box not in page.rect:
            return fallback
        rows.append((box, group))
    if not rows:
        return fallback
    ordered = []
    occupied = [box for box, _ in rows]
    for box, group in rows:
        labels = [b for b in blocks if b[0].intersects(box)]
        if any(r not in box for r, *_ in labels):
            return fallback
        figures = [box] if labels else panels(group)
        ordered.append((box.y0, [(r, "figure", "") for r in figures]))
    for rect, text in blocks:
        if any(rect in box for box, _ in rows):
            continue
        if any(r.y0 < rect.y1 and rect.y0 < r.y1 for r in occupied):
            return fallback
        if rect.height > page.rect.height * 0.3:
            return fallback
        occupied.append(rect)
        kind = (
            "paragraph"
            if text.isdecimal() and rect.y0 > page.rect.height * 0.92
            else "caption"
        )
        ordered.append((rect.y0, [(rect, kind, text)]))
    return [item for _, items in sorted(ordered, key=lambda r: r[0]) for item in items]

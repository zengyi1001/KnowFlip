"""Supplement an intact wide table with two larger, lossless column views."""

import re
from collections import defaultdict

import pymupdf as pdf

TABLE = re.compile(r"^(?:Table|表)\s*\d+[.:：、\s]", re.IGNORECASE)
NUMERIC = re.compile(r"[+−-]?\d+(?:\.\d+)?%?")
DENSITY = 4
LABEL = 18
GAP = 10


def bitmap_tables(images, bounds):
    """Some PDF writers stretch one pixel into each horizontal or vertical rule."""
    rows = {}
    columns = {}
    for image in images:
        if image["width"] != 1 or image["height"] != 1:
            continue
        r = pdf.Rect(image["bbox"])
        if 0 < r.height < 2 and r.width > bounds.width * 0.32:
            rows.setdefault((round(r.x0), round(r.x1)), []).append(r)
        elif 0 < r.width < 2 and r.height > 2:
            columns.setdefault(round(r.x0), []).append(r)
    if not rows or len(columns) < 2:
        return
    # Join column strokes split at each row. Avoid bridging unrelated
    # horizontal rules such as a page header, footer or another table.
    dividers = []
    for x, lines in columns.items():
        lines.sort(key=lambda r: r.y0)
        top, bottom = lines[0].y0, lines[0].y1
        for line in lines[1:]:
            if line.y0 > bottom + 2:
                dividers.append((x, top, bottom))
                top = line.y0
            bottom = max(bottom, line.y1)
        dividers.append((x, top, bottom))
    grids = []
    for (left, right), lines in rows.items():
        if len(lines) < 3:
            continue
        lines.sort(key=lambda r: r.y0)
        start = 0
        for i, line in enumerate(lines):
            if i + 1 < len(lines):
                below = lines[i + 1]
                if below.y0 - line.y1 <= 3:
                    continue
                active = [
                    x
                    for x, y0, y1 in dividers
                    if left - 1 <= x <= right + 1
                    and y0 <= line.y1 + 2
                    and y1 >= below.y0 - 2
                ]
                if active and max(active) - min(active) >= line.width * 0.15:
                    continue
            first = lines[start]
            if i - start >= 2 and 24 < line.y1 - first.y0 < bounds.height * 0.76:
                grids.append(first | line)
            start = i + 1
    # Partial rules can form their own grid beside a multi-row cell.
    # Preserve tiny differences at the outer edge when taking the union.
    outer = []
    for grid in sorted(grids, key=lambda r: -r.get_area()):
        for box in outer:
            if grid in box + (-1, -1, 1, 1):
                box.include_rect(grid)
                break
        else:
            outer.append(grid)
    yield from outer


def fine_print(page, rect, width):
    """Aim for readable numbers when the user zooms into a wide vector graphic."""
    if rect.width < 330 or rect.width < rect.height * 2.5:
        return False
    if any(
        rect.intersects(img["bbox"])
        and not (
            img["width"] == img["height"] == 1
            and min(pdf.Rect(img["bbox"]).width, pdf.Rect(img["bbox"]).height) < 2
        )
        for img in page.get_image_info()
    ):
        return False
    return (
        sum(
            1
            for word in page.get_text("words", clip=rect)
            if (word[3] - word[1]) * width < 6.5 * rect.width
            and NUMERIC.fullmatch(word[4])
        )
        >= 12
    )


def dividers(page, rect):
    """Only cut along ruled boundaries spanning both columns and column titles."""
    rules = defaultdict(list)
    for path in page.get_drawings():
        box = path["rect"]
        if (
            box.width > 0.8
            or box.height < 3
            or box.y0 < rect.y0
            or box.y1 > rect.y1
            or not rect.x0 < box.x0 < rect.x1
        ):
            continue
        rules[round(box.x0, 1)].append((box.y0, box.y1))
    for x, segments in sorted(rules.items()):
        end = rect.y0
        for top, bottom in sorted(segments):
            if top - end > max(6, rect.height * 0.09):
                break
            end = max(end, bottom)
        else:
            if end >= rect.y1 - 6:
                yield x


def columns(page, rect):
    if any(rect.intersects(img["bbox"]) for img in page.get_image_info()):
        return None
    # Reject tokens touching a boundary, including rotated headings and units.
    words = page.get_text("words", clip=rect)
    if not 12 <= len(words) <= 1200:
        return None
    rules = [x for x in dividers(page, rect) if x > rect.x0 + 3 and x < rect.x1 - 3]
    if len(rules) < 2 or not 0.07 < (rules[0] - rect.x0) / rect.width < 0.32:
        return None
    stub = rules[0]
    middle = min(rules[1:], key=lambda x: abs(x - (rect.x1 + stub) / 2))
    if not 0.3 < (middle - stub) / (rect.x1 - stub) < 0.7:
        return None
    if any(w[0] - 1 < x < w[2] for x in (stub, middle) for w in words):
        return None
    # A key on the left and at least two numeric entries on each side
    # must share the baseline in multiple rows.
    rows = defaultdict(lambda: [0, 0, 0])
    for x, _, _, bottom, text, *_ in words:
        if x < stub:
            rows[round(bottom)][0] += 1
        elif NUMERIC.fullmatch(text):
            rows[round(bottom)][1 + int(x > middle)] += 1
    if sum(bool(k and a >= 2 and b >= 2) for k, a, b in rows.values()) < 2:
        return None
    return stub, middle


def magnify(page, rect, width, available, label):
    """Return a supplement only if both full-height halves fit without repagination."""
    if rect.width < 330 or rect.width < rect.height * 2.5 or available < 100:
        return None
    # Bound memory even for documents with an unusually large page box.
    if (available - LABEL - GAP) * rect.width < 2 * rect.height * width * 1.3:
        return None
    cuts = columns(page, rect)
    if not cuts:
        return None
    stub, middle = cuts
    widest = max(middle - rect.x0, stub - rect.x0 + rect.x1 - middle)
    scale = min((width - 2) / widest, (available - LABEL - GAP - 2) / (2 * rect.height))
    if scale < 1.3 * width / rect.width:
        return None
    zoom = scale * DENSITY
    src = page.get_pixmap(matrix=pdf.Matrix(zoom, zoom), clip=rect)
    # Retain the label column's right rule in the repeated key. Never
    # resample a cell or rebuild a number from extracted PDF text.
    left = round(stub * zoom) - src.x + 1
    cut = round(middle * zoom) - src.x + 1
    height = src.height
    second = left + src.width - cut
    if not 0 < left < cut < src.width or max(cut, second) > width * DENSITY:
        return None
    top = LABEL * DENSITY
    lower = top + height + GAP * DENSITY
    if lower + height > available * DENSITY:
        return None
    target = pdf.Pixmap(
        pdf.csRGB, pdf.IRect(0, 0, width * DENSITY, lower + height), False
    )
    target.clear_with(255)
    target.copy(label, pdf.IRect(0, 0, target.width, top))
    for x, y, start, stop in (
        (0, top, 0, cut),
        (0, lower, 0, left),
        (left, lower, cut, src.width),
    ):
        src.set_origin(x - start, y)
        target.copy(src, pdf.IRect(x, y, x + stop - start, y + height))
    if not verify_bands(src, target, left, cut, top, lower):
        return None
    return (
        target,
        scale,
        {
            "source_pixels": [src.width, height],
            "key_width": left,
            "split": cut,
            "rows": [top, lower],
            "zoom": zoom,
            "clip": list(rect),
        },
    )


def verify_bands(original, enlarged, key, cut, top, lower):
    """Reassemble each source scanline and verify both occurrences of the key."""
    width = original.width
    if not (
        0 < key < cut < width
        and 0 <= top < top + original.height <= lower
        and lower + original.height <= enlarged.height
        and max(cut, key + width - cut) <= enlarged.width
        and original.n == enlarged.n == 3
    ):
        return False
    a, b = original.samples_mv, enlarged.samples_mv
    for y in range(original.height):
        i = y * original.stride
        u = (top + y) * enlarged.stride
        v = (lower + y) * enlarged.stride
        if (
            a[i : i + cut * 3] != b[u : u + cut * 3]
            or a[i : i + key * 3] != b[v : v + key * 3]
            or a[i + cut * 3 : i + width * 3]
            != b[v + key * 3 : v + (key + width - cut) * 3]
        ):
            return False
    return True

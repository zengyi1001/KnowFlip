"""Extract a coordinate-backed reading order from text PDFs."""

import hashlib
import itertools
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import replace
from statistics import median
from xml.etree import ElementTree

import pymupdf as pdf

from . import Block, ConversionError, Paper, SourceAnchor
from .encoding import recover_prose
from .margins import Margins
from .math_flow import clear_edges
from .numbering import list_starts
from .panels import DENSE_LIMIT, dense_items, white_rows
from .script_pairs import SCRIPT, PairedText, ScriptedText, preserve_pairs
from .table_detail import bitmap_tables

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 150
MAX_CHARS = 600_000


def clipped_drawings(page):
    """Respect nested PDF clipping rectangles before clustering chart paths."""
    clips = []
    for path in page.get_drawings(extended=True):
        level = path["level"]
        while clips and clips[-1][0] >= level:
            clips.pop()
        if path["type"] == "clip":
            # MuPDF's scissor already incorporates enclosing clip bounds.
            clips.append((level, path["scissor"]))
            continue
        if path["type"] == "group":
            continue
        if clips:
            r = path["rect"]
            bounds = clips[-1][1]
            # Keep zero-height and zero-width strokes (e.g. table rules).
            clipped = pdf.Rect(
                max(r.x0, bounds.x0),
                max(r.y0, bounds.y0),
                min(r.x1, bounds.x1),
                min(r.y1, bounds.y1),
            )
            if not clipped.is_valid:
                continue
            path["rect"] = clipped
        yield path


def visible_drawings(page):
    paths = list(clipped_drawings(page))
    if not white_rows(page, paths):
        yield from paths


TABLE_TITLE = re.compile(
    r"^(?:Table|表)\s*\d+(?:[.:：|]\s*|\s+)(?!\d)\S", re.IGNORECASE
)


def table_bands(lines, page_height, captions):
    """Do not bridge the caption between two independently ruled tables."""
    start = 0
    for i, (line, following) in enumerate(itertools.pairwise(lines)):
        gap = following.y0 - line.y1
        if gap >= page_height * 0.33 or (
            gap >= 10
            and i - start >= 2
            and len(lines) - i >= 4
            and any(
                line.y1 + 1 <= rect.y0 < rect.y1 <= following.y0 - 1
                and rect.x0 <= line.x0 + line.width * 0.15
                and line.x0 <= (rect.x0 + rect.x1) / 2 <= line.x1
                and rect.width <= line.width * 1.35
                for rect in captions
            )
        ):
            yield lines[start : i + 1]
            start = i + 1
    yield lines[start:]


def table_contains(box, rect):
    # Line boxes include font ascenders and can overshoot a rule. Require
    # the line centre inside, keeping an adjacent title out of the image text.
    return rect in box + (-2, -3, 2, 3) and box.y0 < (rect.y0 + rect.y1) / 2 < box.y1


def separate_table_caption(block, tables):
    """A single PDF text block may contain a caption and multiple rows."""
    lines = block["lines"]
    if len(lines) < 3 or not TABLE_TITLE.match(line_text(lines[0])):
        return block
    for box in tables:
        if not table_contains(box, pdf.Rect(lines[-1]["bbox"])):
            continue
        split = len(lines) - 1
        while split and table_contains(box, pdf.Rect(lines[split - 1]["bbox"])):
            split -= 1
        if not split or len(lines) - split < 2:
            continue
        rect = pdf.Rect()
        for line in lines[:split]:
            rect |= pdf.Rect(line["bbox"])
        if rect.y1 <= box.y0 + 4 and rect.y0 < box.y0 - 4:
            return dict(block, lines=lines[:split], bbox=tuple(rect))
    return block


def regions(page, paths=None, blocks=None, *, tables=None):
    """Coalesce touching chart elements and keep their labels with the graphic."""
    bounds = page.rect
    drawings = [
        path
        for path in (visible_drawings(page) if paths is None else paths)
        if path["rect"].get_area() < bounds.get_area() * 0.90
    ]
    images = page.get_image_info()
    boxes = [pdf.Rect(image["bbox"]) for image in images]
    if tables is None:
        tables = list(bitmap_tables(images, bounds))
    boxes.extend(pdf.Rect(table) for table in tables)
    boxes.extend(page.cluster_drawings(drawings=drawings, x_tolerance=6, y_tolerance=6))
    # Thin horizontal rules often have zero area. Reconstruct ruled tables
    # independently of MuPDF's filled drawing clusters.
    rules = {}
    for path in drawings:
        r = path["rect"]
        if r.height < 2 and r.width > bounds.width * 0.32:
            rules.setdefault((round(r.x0 / 4), round(r.x1 / 4)), []).append(r)
    captions = []
    if any(len(lines) >= 6 for lines in rules.values()):
        if blocks is None:
            blocks = page.get_text("dict", flags=TEXT_FLAGS)["blocks"]
        captions = [
            pdf.Rect(block["bbox"])
            for block in blocks
            if TABLE_TITLE.match(block_text(block["lines"]))
        ]
    for lines in rules.values():
        lines.sort(key=lambda r: r.y0)
        for group in table_bands(lines, bounds.height, captions):
            top, line = group[0], group[-1]
            if len(group) >= 3 and 24 < line.y1 - top.y0 < bounds.height * 0.76:
                boxes.append(
                    pdf.Rect(
                        min(top.x0, line.x0) - 1,
                        top.y0 - 1,
                        max(top.x1, line.x1) + 1,
                        line.y1 + 1,
                    )
                )
    result = []
    for box in boxes:
        box &= bounds
        if (
            box.width < 15
            or box.height < 10
            or box.get_area() > bounds.get_area() * 0.9
        ):
            continue
        for other in result[:]:
            if (box + (-3, -3, 3, 3)).intersects(other):
                box |= other
                result.remove(other)
        result.append(box)
    return result


def reading_order(items, width):
    # Full-width headings / figures split the page into independent column bands.
    left = [b for b in items if b[0].x1 <= width * 0.52 and b[0].width > width * 0.21]
    right = [b for b in items if b[0].x0 >= width * 0.48 and b[0].width > width * 0.21]
    items.sort(key=lambda b: (b[0].y0, b[0].x0))
    # Text columns with the same top can differ by a fraction of a point.
    # Keep side-by-side bylines left to right, without reordering stacked content.
    start = 0
    while start < len(items):
        stop = start + 1
        while stop < len(items) and items[stop][0].y0 - items[start][0].y0 < 1.5:
            stop += 1
        row = sorted(items[start:stop], key=lambda b: b[0].x0)
        if all(a[0].x1 <= b[0].x0 for a, b in itertools.pairwise(row)):
            items[start:stop] = row
        start = stop
    if not any(
        min(a[0].y1, b[0].y1) > max(a[0].y0, b[0].y0) for a in left for b in right
    ):
        return items
    result, band = [], []
    for item in items:
        rect = item[0]
        # A short abstract label can sit entirely inside the centre gutter.
        # It separates the bylines above only if neither column crosses it.
        abstract = (
            item[1] == "heading"
            and abs(rect.x0 + rect.x1 - width) < 0.05 * width
            and re.fullmatch(r"Abstract|摘\s*要", item[2], re.IGNORECASE)
            and all(other[0].y1 <= rect.y0 for other in band)
        )
        if (
            abstract
            or (rect.x0 < width * 0.45 and rect.x1 > width * 0.55)
            or (
                abs(rect.x0 + rect.x1 - width) < 0.05 * width
                and item is items[-1]
                and re.fullmatch(r"(?:\d+[-–])?\d+", item[2])
            )
        ):
            result.extend(sorted(band, key=lambda b: b[0].x0 >= width * 0.48))
            result.append(item)
            band = []
        else:
            band.append(item)
    return result + sorted(band, key=lambda b: b[0].x0 >= width * 0.48)


def block_text(lines):
    marked = []
    text = "\n".join(line_text(line, marked) for line in lines if line["spans"]).strip()
    # Only opt in when every marker was introduced by a measured shift and
    # its exact payload round-trips. A literal call_(x) or unmatched parenthesis
    # in a raised run must not be silently reinterpreted.
    if marked and marked == SCRIPT.findall(text):
        raw = "".join(s["text"] for line in lines for s in line["spans"])
        if not re.search(r"[_^][\s\u2060\xad]*\(", raw):
            return ScriptedText(text)
    return text


def line_text(line, marked=None):
    """Mark raised and lowered runs explicitly so 10 to the 20th never becomes 1020."""
    spans = line["spans"]
    normal = max(spans, key=lambda s: s["size"])
    pieces = []
    previous = ""
    for i, span in enumerate(spans):
        text = span["text"]
        marker = ""
        shift = span["origin"][1] - normal["origin"][1]
        if (
            text.strip()
            and span["size"] < 0.94 * normal["size"]
            and not re.fullmatch(r"[_^]\(.*\)", text.strip())
        ):
            if span["flags"] & pdf.TEXT_FONT_SUPERSCRIPT and text.strip() not in (
                "′",
                "′′",
                "°",
                "◦",
            ):
                marker = "^"
            elif shift > normal["size"] * 0.10:
                marker = "_"
        # A much smaller, isolated blank can be inserted by the extractor
        # just before a raised footnote. Bind only a measured numeric marker
        # between a word and punctuation, never a detached algebraic power.
        if (
            marker == "^"
            and re.fullmatch(r"[1-9][0-9]?", text)
            and 2 <= i < len(spans) - 1
            and spans[i - 1]["text"] == " "
            and abs(spans[i - 1]["size"] - span["size"]) < 0.1
            and re.search(r"[a-zA-Z]{3,}$", spans[i - 2]["text"])
            and 0 <= span["bbox"][0] - spans[i - 2]["bbox"][2] <= normal["size"] * 0.4
            and re.match(r"[.,;:]", spans[i + 1]["text"])
            and abs(spans[i + 1]["origin"][1] - normal["origin"][1]) < 0.5
        ):
            pieces.pop()
        # A TeX italic correction may become a synthetic single space.
        # Bind only when the space has the script font size and its entire
        # width fits the measured side bearing of a single-letter variable.
        if (
            marker
            and i >= 2
            and pieces
            and pieces[-1] == " "
            and spans[i - 1]["text"] == " "
            and abs(spans[i - 1]["size"] - span["size"]) < 0.1
            and abs(spans[i - 2]["size"] - normal["size"]) < 0.1
            and re.search(r"\b[A-Za-z]$", spans[i - 2]["text"])
            and 0 <= span["bbox"][0] - spans[i - 2]["bbox"][2] <= normal["size"] * 0.16
        ):
            pieces.pop()
        if marker and marker == previous:
            pieces[-1] = pieces[-1][:-1] + text.strip() + ")"
            if marked is not None:
                marked[-1] = pieces[-1]
        elif marker:
            pieces.append(marker + "(" + text.strip() + ")")
            if marked is not None:
                marked.append(pieces[-1])
        else:
            pieces.append(text)
        previous = marker
    return "".join(pieces).strip()


def separate_columns(blocks, width):
    # MuPDF sometimes emits both columns of a row as a single block.
    for block in blocks:
        lines = block["lines"]
        if len(lines) == 2:
            left, right = sorted(lines, key=lambda line: line["bbox"][0])
            a, b = pdf.Rect(left["bbox"]), pdf.Rect(right["bbox"])
            if (
                a.x1 <= width / 2 <= b.x0
                and min(a.width, b.width) > width * 0.21
                and abs(a.y0 - b.y0) < 2
            ):
                yield {"lines": [left], "bbox": a}
                yield {"lines": [right], "bbox": b}
                continue
        yield block


def join_overlapping_formulas(items):
    """A union can grow back into a previously visited equation fragment.
    Revisit the resulting boxes until no two crops share a row of ink.
    """
    while True:
        merged = []
        for rect, kind, text in items:
            if kind == "formula":
                for j, (other, k, t) in enumerate(merged):
                    if k != "formula":
                        continue
                    # Tiny extension-font delimiters can be a separate box
                    # less than a point from the newly enlarged display.
                    delimiter = (
                        len(text) == 1
                        and ord(text) < 32
                        and other.y0 <= rect.y0 < rect.y1 <= other.y1
                        and 0 <= rect.x0 - other.x1 < 1
                    )
                    if not delimiter:
                        if not rect.intersects(other):
                            continue
                        common = rect & other
                        if common.width < 2 or common.height < max(
                            4, 0.35 * min(rect.height, other.height)
                        ):
                            continue
                    if abs(rect.y0 - other.y0) < 3 and rect.x0 < other.x0:
                        text, t = t, text
                    merged[j] = (rect | other, kind, t + "\n" + text)
                    break
                else:
                    merged.append((rect, kind, text))
            else:
                merged.append((rect, kind, text))
        if len(merged) == len(items):
            return merged
        items = merged


def join_cases(items):
    """A stretchable brace may be encoded at its bottom baseline only."""
    consumed = set()
    result = list(items)
    for i, (brace, kind, text) in enumerate(items):
        if kind not in ("paragraph", "formula") or text != "{" or brace.width > 20:
            continue
        bodies = [
            j
            for j, (r, k, t) in enumerate(items)
            if k in ("formula", "facsimile")
            and -1 <= r.x0 - brace.x1 <= 4
            and r.height >= 1.7 * brace.height
            and r.y0 - 4 <= brace.y0 <= r.y1
            and brace.y1 <= r.y1 + max(4, min(6, brace.height / 2))
            and "\n" in t
        ]
        if len(bodies) != 1:
            continue
        j = bodies[0]
        body = items[j][0]
        left = [
            l
            for l, (r, k, t) in enumerate(items)
            if k in ("paragraph", "formula")
            and 0 <= brace.x0 - r.x1 <= 8
            and body.y0 <= r.y0 < r.y1 <= body.y1
            and len(t) <= 48
            and (t.endswith(("=", "≔", ":=")) or re.search(r"(?:≔|:=)\s*[∀∃].+\.$", t))
        ]
        if len(left) != 1:
            continue
        l = left[0]
        group = {l, i, j}
        rect = body | brace | items[l][0]
        if group & consumed or any(
            m not in group and touches_rect(rect, r)
            for m, (r, _, _) in enumerate(items)
        ):
            continue
        result[j] = (rect, "formula", "\n".join(items[m][2] for m in (l, i, j)))
        consumed.update((i, l))
    return [r for i, r in enumerate(result) if i not in consumed]


def join_display_fragments(items):
    """Reassemble connected glyphs around a display before assigning reading IDs.

    A numerator, limit or radical can be a separate text block with its
    center outside the formula. Never discard the fragment or print it twice.
    """
    if not 2 <= len(items) <= 512:
        return items

    def fragment(box, kind, t):
        if not (0 < box.height <= 36 and 0 < box.width <= 65):
            return False
        if kind == "heading":
            return bool(re.fullmatch(r"\d+\n[pxX∑√]", t))
        if kind != "paragraph":
            return False
        if re.fullmatch(r'[0-9]{1,3}[α-ω]?|[A-Zα-ω{}∑∫√]|["\u201c]?[Zp]', t):
            return True
        return bool(
            len(t) <= 16
            and not re.search(r"[A-Za-z]{3}|[一-鿿]", t)
            and re.search(r"[∑∫√∇≤≥−+]|[α-ω].*[<>]|\n[Xp](?:\s|$)|^v\nu\nu\n", t)
        )

    small = {i for i, item in enumerate(items) if fragment(*item)}
    if not small:
        return items
    anchors = {
        i
        for i, (r, k, t) in enumerate(items)
        if k == "formula" and r.height >= 12 and re.search(r"[=≔∑∫∇√≤≥]|[_^]\(", t)
    }
    links = {}
    for i in small:
        a, _, text = items[i]
        for j in small | anchors:
            if j == i or abs(i - j) > 10:
                continue
            b = items[j][0]
            overlap = a & b
            embedded = (
                overlap.width >= min(a.width, b.width) * 0.10
                and overlap.height >= min(a.height, b.height) * 0.25
                and overlap.height >= 2
            )
            # A stacked radical can bridge the numerator and denominator.
            bridge = (
                "\n" in text
                and bool(re.search(r"\n[pXt](?:\s|$)", text))
                and 0 <= max(a.x0 - b.x1, b.x0 - a.x1) <= 5
                and min(a.y1, b.y1) - max(a.y0, b.y0) >= 0.65 * min(a.height, b.height)
            )
            if embedded or bridge:
                links.setdefault(i, set()).add(j)
                links.setdefault(j, set()).add(i)
    result = list(items)
    while links:
        pending = {next(iter(links))}
        group = set()
        while pending:
            i = pending.pop()
            group.add(i)
            pending.update(links.pop(i, set()) - group)
        if (
            not group & anchors
            or len(group) > 12
            or max(group) - min(group) + 1 != len(group)
        ):
            continue
        rect = pdf.Rect()
        for j in group:
            rect |= items[j][0]
        if any(
            touches_rect(rect, r) for j, (r, _, _) in enumerate(items) if j not in group
        ):
            continue
        text = "\n".join(items[j][2] for j in sorted(group))
        for j in group:
            result[j] = None
        result[min(group)] = (rect, "formula", text)
    return [x for x in result if x is not None]


def touches_rect(a, b):
    common = a & b
    return common.width > 1 and common.height > 2


def unify_graphics(items, width):
    """Keep diagram labels and coincident equation fragments in the same crop."""
    result = []
    rest = sorted(items, key=lambda item: item[0].y0)

    def formula_part(item):
        _rect, kind, text = item
        return kind in ("formula", "facsimile") or (
            len(text) < 100
            and (
                re.fullmatch(r"\(\d+\)", text)
                or re.search(r"[≃≔→∈𝛼-𝟿]|[_^]\(", text)
                and len(re.findall("[a-zA-Z]{4,}", text)) < 3
            )
        )

    # Some text layers group the last subscript with the right-margin tag.
    # Require both geometric overlap and a short mathematical fragment.
    for index, (box, kind, text) in enumerate(rest):
        if (
            kind == "paragraph"
            and box.x1 > width * 0.72
            and re.fullmatch(r"[A-Za-zΑ-Ωα-ω𝛼-𝟿]{1,3}\s+\(\d+(?:\.\d+)*[a-z]?\)", text)
            and any(
                k == "formula" and box.intersects(r) and r.x0 < box.x0
                for r, k, _ in rest
            )
        ):
            rest[index] = (box, "formula", text)

    while rest:
        item = rest.pop(0)
        rect, kind, text = item
        display = formula_part(item)
        figure = kind == "figure"
        if not display and not figure:
            result.append(item)
            continue
        joined = False
        for candidate in rest[:]:
            other, k, t = candidate
            gap = other.y0 - rect.y1
            if gap > 13:
                break
            # Never join separate columns just because they share a baseline.
            horizontal = max(other.x0 - rect.x1, rect.x0 - other.x1)
            tag = re.fullmatch(r"\(\d+\)", t.strip()) and other.x0 > width * 0.72
            if figure:
                merge = (
                    horizontal < 9
                    and gap < 12
                    and k not in ("caption", "heading", "encoding_crop")
                    and len(t) < 48
                    and other.width < rect.width + 90
                )
            else:
                merge = (
                    formula_part(candidate)
                    and (horizontal < 12 or tag)
                    and (
                        gap < -2
                        or gap <= 6
                        and (kind == "formula" or k == "formula" or tag)
                    )
                )
            if merge:
                rect = rect | other
                text += "\n" + t
                if k == "formula":
                    kind = "formula"
                rest.remove(candidate)
                joined = True
        if joined:
            kind = (
                "figure" if figure else "formula" if kind == "formula" else "facsimile"
            )

        result.append((rect, kind, text))
    # A later merge can grow a formula around fragments the first sweep
    # already visited. Keep their source strings but paint the pixels once.
    result = join_overlapping_formulas(join_cases(result))
    fragments = {"formula", "facsimile", "paragraph", "math_context"}
    for index in sorted(
        (i for i, (_, kind, _) in enumerate(result) if kind == "formula"),
        key=lambda i: result[i][0].get_area(),
        reverse=True,
    ):
        rect, kind, text = result[index]
        if kind is None:
            continue
        for j, (other, child, t) in enumerate(result):
            # A displayed left-hand side can arrive separately, just
            # outside a large box containing the rest of an inequality.
            if (
                child == "paragraph"
                and re.fullmatch(r"[A-Za-zΑ-Ωα-ω][A-Za-zΑ-Ωα-ω(), ]{0,17}[≔=≤≥]", t)
                and 0 <= rect.x0 - other.x1 <= 4
                and rect.y0 <= other.y0 < other.y1 <= rect.y1
            ):
                rect = rect | other
                text = t + "\n" + text
                result[j] = (other, None, "")
                continue
            # A final subscript can overhang the box by a fraction of a glyph.
            # Require lower alignment and substantial overlap with a single row.
            if (
                child == "paragraph"
                and re.fullmatch(r"[a-zA-Z0-9Α-Ωα-ω\U0001D400-\U0001D7FF]", t)
                and re.search(r"[=∈≔→]|[_^]\(", text)
                and rect.width >= 3 * rect.height
                and 0 < other.height <= 0.72 * rect.height
                and 0 < other.width <= other.height
                and 0 < other.x1 - rect.x1 <= min(3, other.width / 2)
                and abs(other.y1 - rect.y1) <= 1
            ):
                rect = rect | other
                text += "\n" + t
                result[j] = (other, None, "")
                continue
            # A raised index can extend just above the first line of the crop.
            # Require a continuation marker and a shared horizontal extent.
            if (
                child == "paragraph"
                and len(t) < 100
                and text.startswith(("_(", "^("))
                and rect.x0 <= other.x0 < other.x1 <= rect.x1
                and 0 < rect.y0 - other.y0 <= min(3, other.height * 0.2)
                and other.y1 <= rect.y1
            ):
                rect = rect | other
                text = t + text
                result[j] = (other, None, "")
                continue
            if (
                j != index
                and child in fragments
                and other in rect + (-0.05, -0.05, 0.05, 0.05)
                and (child == "formula" or len(t) < 100)
            ):
                text += "\n" + t
                result[j] = (other, None, "")
        result[index] = (rect, kind, text)
    return [item for item in result if item[1] is not None]


def justified_prose(lines, rect):
    """Recognize isolated lines split at stretched word spaces inside prose."""
    if sum(l["bbox"][2] - l["bbox"][0] >= rect.width * 0.8 for l in lines) < 3:
        return False
    groups = []
    for line in lines:
        if not groups or abs(groups[-1][-1]["bbox"][1] - line["bbox"][1]) >= 2:
            groups.append([])
        groups[-1].append(line)
    for index, row in enumerate(groups):
        if len(row) == 1:
            continue
        if not all(line.get("spans") for line in row):
            return False
        first = row[0]["spans"][0]
        size = first["size"]
        # One stretched space after a full stop can detach the first word
        # of the next sentence. Check both baselines and the following row.
        if (
            len(row) == 2
            and index + 1 < len(groups)
            and not re.search(r"[=∫∑√≈]|[_^]\(", block_text(lines))
        ):
            a, b = (pdf.Rect(line["bbox"]) for line in row)
            following = pdf.Rect(groups[index + 1][0]["bbox"])
            if (
                a.width >= rect.width * 0.8
                and abs(b.x1 - rect.x1) < 2
                and 0 < b.x0 - a.x1 <= size
                and len(re.findall(r"[A-Za-z]{3,}", line_text(row[0]))) >= 6
                and line_text(row[0]).endswith(".")
                and re.fullmatch(r"[A-Z][a-z]{1,9}", line_text(row[1]))
                and len(groups[index + 1]) == 1
                and abs(following.x0 - rect.x0) < 2
                and following.width >= rect.width * 0.8
                and size <= following.y0 - a.y0 <= 1.7 * size
                and all(line["dir"] == (1, 0) for line in row)
                and all(
                    span["font"] == first["font"]
                    and abs(span["size"] - size) < 0.3
                    and abs(span["origin"][1] - first["origin"][1]) < 0.5
                    for line in row
                    for span in line["spans"]
                )
            ):
                continue
        if (
            len(row) < 3
            or row[0]["bbox"][0] > rect.x0 + 2
            or row[-1]["bbox"][2] < rect.x1 - 2
            or any(
                line["dir"] != (1.0, 0.0)
                or not re.fullmatch(r"[A-Za-zÀ-ÿ ’',.()\-]+", line_text(line))
                or any(
                    span["font"] != first["font"]
                    or abs(span["size"] - size) > 0.3
                    or abs(span["origin"][1] - first["origin"][1]) > 0.5
                    for span in line["spans"]
                )
                for line in row
            )
            or any(
                not 0 < b["bbox"][0] - a["bbox"][2] <= size * 1.2
                for a, b in itertools.pairwise(row)
            )
        ):
            return False
    return True


def extension_font(name):
    return re.fullmatch(
        r"(?:[A-Z]{6}\+)?(?:CMEX\d+|LMEX\d+(?:-Regular)?|LMMathExtension\d+-Regular)",
        name,
        re.IGNORECASE,
    )


def extension_overlay(mark, base):
    """Some TeX extension fonts expose a wide accent as an ASCII letter.
    The two glyphs may have the same baseline. Never guess the accent from
    that letter: preserve the actual ink when both occupy the same space.
    """
    if (
        not extension_font(mark.get("font", ""))
        or len(mark["text"].strip()) != 1
        or not base["text"].strip()
    ):
        return False
    left, _, right, _ = mark["bbox"]
    x0, _, x1, _ = base["bbox"]
    width = min(right - left, x1 - x0)
    return (
        width > 0
        and min(right, x1) - max(left, x0) >= 0.4 * width
        and abs(mark["origin"][1] - base["origin"][1]) <= base["size"]
    )


def nested_script(spans):
    """A second measured script level cannot be painted on a single baseline."""
    if len(spans) < 3:
        return False
    base = max(spans, key=lambda s: s["size"])
    size = base["size"]
    for a, b in itertools.pairwise(spans):
        if not (
            a["text"].strip()
            and b["text"].strip()
            and max(a["size"], b["size"]) < 0.91 * size
            and min(a["size"], b["size"]) < 0.88 * max(a["size"], b["size"])
            and abs(b["bbox"][0] - a["bbox"][2]) <= 0.35 * size
        ):
            continue
        y = base["origin"][1]
        if (
            abs(a["origin"][1] - y) > 0.1 * size
            and abs(b["origin"][1] - a["origin"][1]) > 0.1 * size
        ):
            return True
    return False


def stacked_mark(line):
    """TeX often prints a separate raised accent before its base letter."""
    if nested_script(line["spans"]):
        return True
    # Same-font runs sometimes collapse the two glyphs into one span.
    if re.search(
        r"[¯˜˙ˆˇ\u20d7\u0338]|(?<!\w)[\u0302\u0303\u0304\u0305\u0307\u0308]",
        "".join(s["text"] for s in line["spans"]),
    ):
        return True
    for a, b in itertools.pairwise(line["spans"]):
        if extension_overlay(a, b):
            return True
        if (
            a["text"].strip() in {"¯", "˜", "ˆ", "˙", "¨", "ˇ", "^", "~"}
            and b["text"].strip()
            and a["origin"][1] < b["origin"][1] - b["size"] * 0.08
            and a["bbox"][0] < b["bbox"][2]
            and b["bbox"][0] < a["bbox"][2]
        ):
            return True
    return False


def white_seam(page, rect, y):
    # Guard the proposed crop edge at four pixels per point. Normal line
    # boxes can overlap even with a white strip between the painted glyphs.
    if page is None or rect.width > 2000 or rect.height < 6:
        return False
    area = pdf.Rect(rect.x0 - 1, y - 0.25, rect.x1 + 1, y + 0.25) & page.rect
    if area.is_empty:
        return False
    strip = page.get_pixmap(matrix=pdf.Matrix(4, 4), clip=area, colorspace=pdf.csGRAY)
    return strip.height >= 2 and strip.width > 0 and min(strip.samples) >= 250


def math_lines(lines, neighbors, page=None):
    # Recover only the affected lines. The two prose fragments may be parts of
    # the same sentence, so neither may supply evidence or be deleted alone.
    # Keep overlapping rows (e.g. fractions) indivisible. Bounding boxes can
    # include leading above or below the ink even for regular lines.
    rows = []
    for line in lines:
        rect = pdf.Rect(line["bbox"])
        if rows and rows[-1][0].y1 - rect.y0 > min(2, rect.height * 0.16):
            rows[-1][0].include_rect(rect)
            rows[-1][1].append(line)
        else:
            rows.append((rect, [line]))

    def needs_crop(row):
        rect, group = row
        return any(map(stacked_mark, group)) or any(
            (rect & other).height > 2 and (rect & other).width > 2
            for other in neighbors
        )

    previous = None
    for marked, group in itertools.groupby(rows, key=needs_crop):
        rect = pdf.Rect()
        parts = []
        for bounds, row in group:
            rect |= bounds
            parts.extend(row)
        if marked and previous:
            overlap = previous.y1 - rect.y0
            if 0 < overlap <= 1 or (
                1 < overlap <= 2 and white_seam(page, rect, previous.y1)
            ):
                # The mobile renderer adds one point of padding at the top.
                rect.y0 = previous.y1 + 1
        previous = rect
        yield rect, "formula" if marked else "math_context", block_text(parts)


def plain_math_prose(text):
    """A detached fragment may reflow, but must never become study evidence."""
    return (
        bool(re.search(r"[A-Za-z]{4}|[\u4e00-\u9fff]{3}", text))
        and bool(
            re.fullmatch(
                r"[A-Za-z0-9\u4e00-\u9fff ,.;:!?‘’“”'()，。！？、：；（）–—-]+", text
            )
        )
        and not re.search(r"\b[b-hj-zB-HJ-Z]\b", text)
    )


def prose_edge(line):
    spans = [s for s in line["spans"] if s["text"].strip()]
    return (
        bool(spans)
        and plain_math_prose(line_text(line))
        and len({s["font"] for s in spans}) == 1
        and all(
            abs(s["origin"][1] - spans[0]["origin"][1]) < 0.25
            and abs(s["size"] - spans[0]["size"]) < 0.25
            for s in spans
        )
    )


def separate_math_prose(page, items, blocks, paths):
    """Recover complete outer lines after all formula unions and sorting.

    Only accept a verbatim sequence from one source block. A display assembled
    from different columns, a broken fraction or an uncertain boundary stays
    intact. Never introduce independent sentences at a mathematical boundary.
    """
    starts = {}
    for block in blocks:
        lines = block["lines"]
        for i, line in enumerate(lines):
            if line["spans"]:
                key = line_text(line)
                if key in starts:
                    starts[key] = None
                else:
                    starts[key] = lines, i
    for item in items:
        rect, kind, text = item
        match = starts.get(text.partition("\n")[0])
        if (
            kind != "formula"
            or not match
            or not re.search(r"[A-Za-z]{4}|[\u4e00-\u9fff]{3}", text)
        ):
            yield item
            continue
        rows, i = match
        lines = rows[i : i + text.count("\n") + 1]
        if (
            len(lines) > 64
            or not all(l["dir"] == (1.0, 0.0) and l["spans"] for l in lines)
            or not (
                any(map(stacked_mark, lines))
                or (len(lines) > 1 and re.search(r"[_^]\(", text))
            )
            or block_text(lines) != text
            or any(
                pdf.Rect(l["bbox"]) not in rect + (-0.1, -3, 0.1, 0.1) for l in lines
            )
            or any((p["rect"] + (-0.2, -0.2, 0.2, 0.2)).intersects(rect) for p in paths)
        ):
            yield item
            continue
        if len(lines) == 1:
            yield from inline_edges(page, item, lines[0])
            continue

        def bounds(group):
            box = pdf.Rect()
            for row in group:
                box |= pdf.Rect(row["bbox"])
            return box

        core = pdf.Rect(rect)
        start, end = 0, len(lines)
        for n, row in enumerate(lines[:-1], 1):
            if not prose_edge(row):
                break
            y = row["bbox"][3]
            # A tall subsequent radical may project into the current row.
            if bounds(lines[n:]).y0 >= y - 1.5 and white_seam(page, rect, y):
                core.y0, start = y + 1, n
        for n in range(len(lines) - 1, start, -1):
            if not prose_edge(lines[n]):
                break
            y = lines[n]["bbox"][1] + 1
            if bounds(lines[start:n]).y1 <= y + 1.5 and white_seam(page, rect, y):
                core.y1, end = y - 1, n
        if core.height < 6 or (start == 0 and end == len(lines)):
            yield item
            continue
        if start:
            yield bounds(lines[:start]), "math_context", block_text(lines[:start])
        yield core, kind, block_text(lines[start:end])
        if end < len(lines):
            yield bounds(lines[end:]), "math_context", block_text(lines[end:])


def isolated_accent(page, spans, rect):
    """Try a tight glyph box when another row intrudes into the font padding."""
    if not hasattr(pdf, "TEXT_ACCURATE_BBOXES") or page is None:
        return
    for i in range(2, len(spans) - 3):
        mark, base = spans[i : i + 2]
        if (
            spans[i - 1]["text"] != " "
            or spans[i + 2]["text"] != " "
            or not re.fullmatch(r"[¯˜˙ˆˇ¨^~]", mark["text"])
            or not re.fullmatch(r"[a-zA-Zα-ωΑ-Ω]", base["text"])
            or not prose_edge({"spans": spans[: i - 1]})
            or not prose_edge({"spans": spans[i + 3 :]})
            or mark["origin"][1] >= base["origin"][1]
            or not pdf.Rect(mark["bbox"]).intersects(pdf.Rect(base["bbox"]))
        ):
            continue
        pair = pdf.Rect(mark["bbox"]) | pdf.Rect(base["bbox"])
        left = max(s["bbox"][2] for s in spans[: i - 1])
        right = min(s["bbox"][0] for s in spans[i + 3 :])
        if min(pair.x0 - left, right - pair.x1) < 2 or pair.width > 40:
            continue
        region = pdf.Rect((left + pair.x0) / 2, rect.y0, (right + pair.x1) / 2, rect.y1)
        # XML preserves MuPDF's precise glyph quads. Dict bboxes use font
        # metrics which can overlap a descender on the previous line.
        tp = page.get_textpage(clip=region, flags=TEXT_FLAGS | pdf.TEXT_ACCURATE_BBOXES)
        try:
            glyphs = ElementTree.fromstring(tp.extractXML()).iter("char")
            bounds = []
            for node in glyphs:
                if not node.get("c", "").strip():
                    continue
                coords = list(map(float, node.attrib["quad"].split()))
                if len(coords) != 8:
                    return
                quad = pdf.Quad(list(zip(coords[::2], coords[1::2], strict=True)))
                if not quad.is_rectangular:
                    return
                bounds.append(
                    (
                        node.get("c"),
                        float(node.attrib["x"]),
                        float(node.attrib["y"]),
                        quad.rect,
                    )
                )
        except (ElementTree.ParseError, KeyError, ValueError):
            return
        ink = pdf.Rect()
        selected = []
        for s in (mark, base):
            matches = [
                r
                for ch, x, y, r in bounds
                if ch == s["text"]
                and abs(x - s["origin"][0]) < 0.01
                and abs(y - s["origin"][1]) < 0.01
            ]
            if len(matches) != 1 or matches[0].is_empty:
                return
            selected.append(matches[0])
            ink |= matches[0]
        if ink not in region:
            return
        region.y0 = max(region.y0, ink.y0 - 0.18)
        region.y1 = min(region.y1, ink.y1 + 0.8)
        if not 8 <= region.height <= 10.2 or region not in page.rect:
            return
        if any(r.intersects(region) and r not in selected for _, _, _, r in bounds):
            return
        # All supported sizes use the same 1.5x inline scale in this height
        # range. Check the actual rounded bitmap on all four sides.
        pix = page.get_pixmap(
            matrix=pdf.Matrix(6, 6), clip=region, colorspace=pdf.csGRAY
        )
        data = pix.samples
        if (
            min(
                data[: pix.stride]
                + data[-pix.stride :]
                + data[:: pix.stride]
                + data[pix.stride - 1 :: pix.stride]
            )
            != 255
        ):
            return
        return i, region + (1, 1, -1, -1)


def split_script_spaces(page, rect, spans):
    """Use measured character boxes when the spaces belong to the base-font span."""
    if not nested_script(spans) or rect.width > 1200 or len(spans) > 48:
        return spans
    rows = page.get_text("rawdict", clip=rect + (-1, -1, 1, 1), flags=TEXT_FLAGS)[
        "blocks"
    ]
    raw = [
        line["spans"]
        for block in rows
        for line in block.get("lines", ())
        if line["dir"] == (1, 0) and len(line["spans"]) == len(spans)
    ]
    candidates = [
        row
        for row in raw
        if all(
            s["origin"] == r["origin"]
            and s["text"] == "".join(c["c"] for c in r["chars"])
            for s, r in zip(spans, row, strict=True)
        )
    ]
    if len(candidates) != 1:
        return spans
    size = max(s["size"] for s in spans)
    out = []
    for span, source in zip(spans, candidates[0], strict=True):
        if span["size"] != size or " " not in span["text"]:
            out.append(span)
            continue
        chars = source["chars"]
        for match in re.finditer(r"[^ ]+| ", span["text"]):
            group = chars[match.start() : match.end()]
            box = pdf.Rect()
            for c in group:
                box.include_rect(c["bbox"])
            out.append(
                dict(span, text=match[0], origin=group[0]["origin"], bbox=tuple(box))
            )
    return out


def inline_edges(page, item, line):
    """Split at explicit spaces only. Keep the entire math run and punctuation."""
    rect, kind, text = item
    spans = (
        split_script_spaces(page, rect, line["spans"])
        if page is not None and 6 <= rect.height <= 20
        else line["spans"]
    )
    if not (6 <= rect.height <= 20 and 4 <= len(spans) <= 100):
        yield item
        return
    left, right = 0, len(spans)
    box = pdf.Rect(rect)

    # Require a real empty strip at the padded edge, including pixel rounding.
    def clear(x):
        area = pdf.Rect(x - 0.5, rect.y0 - 1, x + 0.5, rect.y1 + 1)
        return (
            area in page.rect
            and min(
                page.get_pixmap(
                    matrix=pdf.Matrix(4, 4), clip=area, colorspace=pdf.csGRAY
                ).samples
            )
            >= 250
        )

    for n in range(1, len(spans) - 1):
        if spans[n]["text"] != " ":
            continue
        before = max(s["bbox"][2] for s in spans[:n])
        after = min(s["bbox"][0] for s in spans[n + 1 :])
        if after - before < 2:
            continue
        x = (before + after) / 2
        if prose_edge({"spans": spans[:n]}) and clear(x):
            box.x0, left = x + 1, n + 1
        elif prose_edge({"spans": spans[n + 1 :]}) and clear(x):
            box.x1, right = x - 1, n
            break
    if box.width > 120 and (isolated := isolated_accent(page, spans, rect)):
        left, box = isolated
        right = left + 2
    parts = [
        line_text({"spans": group}) if group else ""
        for group in (spans[:left], spans[left:right], spans[right:])
    ]
    if (
        left >= right
        or not 3 <= box.width <= 120
        or not (left or right < len(spans))
        or not stacked_mark({"spans": spans[left:right]})
        or " ".join(filter(None, parts)) != text
    ):
        yield item
        return
    # The one-point bitmap padding may capture a neighboring descender.
    # Withdraw only the padding, and only if the true edge is clear.
    if box.height >= 8 and box.y0 == rect.y0:
        if white_seam(page, box, box.y0) and not white_seam(page, box, box.y0 - 1):
            box.y0 += 1
        if white_seam(page, box, box.y1) and not white_seam(page, box, box.y1 + 1):
            box.y1 -= 1
    if left:
        yield pdf.Rect(rect.x0, box.y0, box.x0 - 1, box.y1), "math_context", parts[0]
    yield box, kind, parts[1]
    if right < len(spans):
        yield pdf.Rect(box.x1 + 1, box.y0, rect.x1, box.y1), "math_context", parts[2]


def narrow_han_fonts(blocks):
    """Flag a possible Latin-to-Han character map using physical advances.

    Require repeated evidence within a single horizontal font on this page.
    Mixed-script runs and vertical typesetting do not establish the signal.
    """
    narrow = Counter()
    total = Counter()
    for block in blocks:
        for line in block["lines"]:
            if line["dir"] != (1.0, 0.0):
                continue
            for span in line["spans"]:
                text = span["text"]
                if not re.fullmatch(r"[一-鿿]+", text):
                    continue
                total[span["font"]] += len(text)
                width = span["bbox"][2] - span["bbox"][0]
                if 0 < width < 0.75 * span["size"] * len(text):
                    narrow[span["font"]] += len(text)
    return {font for font, n in narrow.items() if n >= 4 and n >= total[font] * 0.8}


def split_prose_row(lines, prior, size):
    """A stretched word space may split a single continuation line in two."""
    if not prior or len(lines) != 2 or not all(line["spans"] for line in lines):
        return False
    box, kind, text = prior
    if kind != "paragraph" or not re.search(r"[a-z]-$", text):
        return False
    left, right = lines
    a, b = pdf.Rect(left["bbox"]), pdf.Rect(right["bbox"])
    first = left["spans"][0]
    words = " ".join(line_text(line) for line in lines)
    return (
        box.width >= 17 * size
        and -2.5 * size <= a.x0 - box.x0 <= 1
        and 1.3 * size <= a.y0 - box.y0 <= 2.2 * size
        and abs(b.x1 - box.x1) <= 2
        and 0 < b.x0 - a.x1 <= size
        and all(line["dir"] == (1.0, 0.0) for line in lines)
        and all(
            span["font"] == first["font"]
            and abs(span["size"] - size) < 0.4
            and abs(span["origin"][1] - first["origin"][1]) < 0.5
            for line in lines
            for span in line["spans"]
        )
        and bool(re.fullmatch(r"[a-z][A-Za-z0-9 ’',.()\-]+", words))
        and len(re.findall(r"[A-Za-z]{3,}", words)) >= 6
        and not re.search(r"\d[.,]\d", words)
    )


def display_break(page, rect, top, bottom):
    if not 0 < bottom - top < 10:
        return None
    band = pdf.Rect(rect.x0 - 1, top - 2, rect.x1 + 1, bottom + 1)
    pix = page.get_pixmap(clip=band, matrix=pdf.Matrix(4, 4), colorspace=pdf.csGRAY)
    pixels = pix.samples
    gaps = [
        (pix.y + n + 0.5) / 4
        for n in range(2, pix.height - 2)
        if min(pixels[(n - 2) * pix.stride : (n + 3) * pix.stride], default=0) == 255
    ]
    return min(gaps, key=lambda v: abs(v - top), default=None)


def display_parts(page, items, sources, i):
    box, _, text = items[i]
    prior, _, lead = items[i - 1]
    common = prior & box
    if not (
        abs(prior.y1 - box.y1) < 5
        and common.height > 0.6 * box.height
        and common.width > 0.9 * box.width
        and prior.height > box.height + 5
        and prior.width < 1200
        and prior.height < 220
    ):
        return
    lines = sources.get(tuple(prior), ())
    if not lines or block_text(lines) != lead:
        return
    rect = prior | box
    if any(
        touches_rect(rect, r)
        for n, (r, _, _) in enumerate(items)
        if n not in (i - 1, i)
    ):
        return
    prefix = pdf.Rect(lines[0]["bbox"])
    for j, line in enumerate(lines[1:], 1):
        start = pdf.Rect(line["bbox"])
        if not (
            box.y0 <= start.y0 < box.y1
            and 0 <= box.x0 - start.x1 <= 24
            and re.search(r"[=≔≤≥←→]", block_text([line]))
        ):
            prefix.include_rect(start)
            continue
        seam = (
            display_break(page, rect, prefix.y1, start.y0)
            if prefix.y1 >= box.y0
            else None
        )
        if seam is None:
            return [(rect, "formula", lead + "\n" + text)]
        # Drop only the white margin once the row has been isolated.
        tail = pdf.Rect(box)
        for row in lines[j:]:
            tail.include_rect(row["bbox"])
        tail.y0 = seam + 1
        return [
            (prefix, "math_context", block_text(lines[:j])),
            (tail, "formula", block_text(lines[j:]) + "\n" + text),
        ]


def join_display_rows(page, items, blocks):
    """Recover a display whose left side was grouped with preceding prose.

    The bounding box of a paragraph can include an entire formula on its
    last line. Extension-font glyphs can have a baseline on the *previous*
    line, so require a measured blank strip before splitting off prose.
    """
    sources = {tuple(b["bbox"]): b["lines"] for b in blocks if "lines" in b}
    result = []
    for i, item in enumerate(items):
        if (
            i
            and item[1] == "formula"
            and items[i - 1][1] == "paragraph"
            and (parts := display_parts(page, items, sources, i))
        ):
            result[-1:] = parts
            continue
        result.append(item)
    return result


def reconnect_rows(items, size):
    """Recover prose when line spacing made each physical line its own block."""

    # Look for a recurring right edge in one column, not just two nearby words.
    # Keep the original line break for lexical hyphen resolution and provenance.
    def plain(item):
        rect, kind, text = item
        return (
            kind == "paragraph"
            and "\n" not in text
            and not isinstance(text, ScriptedText)
            and 0.8 * size <= rect.height <= 1.35 * size
            and not re.search(r"[_^]\(|https?://|\.{3}|[=∑∫√≤≥]", text)
        )

    def prose(item):
        rect, _, text = item
        return (
            plain(item)
            and rect.width >= 17 * size
            and len(re.findall(r"[A-Za-z]{2,}", text)) >= 4
        )

    edges = sorted(item[0].x1 for item in items if prose(item))
    if len(edges) < 3:
        return items
    # Some word processors use double spacing and a three-em first indent.
    # Require several matching full-width line pairs before relaxing both.
    double = (
        sum(
            prose(a)
            and prose(b)
            and min(a[0].width, b[0].width) >= 28 * size
            and abs(a[0].x1 - b[0].x1) <= 2
            and abs(a[0].x0 - b[0].x0) <= 2
            and 2.2 * size < b[0].y0 - a[0].y0 <= 2.4 * size
            for a, b in itertools.pairwise(items)
        )
        >= 3
    )
    indent, spacing = (3.2, 2.4) if double else (2.5, 2.2)
    # A short last row, a paragraph indent or a change of column stops a run.
    result = []
    previous = None
    for item in items:
        rect, kind, text = item
        if previous and plain(item) and re.match(r"[a-z]", text):
            prior, _, line = previous
            if (
                -indent * size <= rect.x0 - prior.x0 <= 1
                and rect.x1 <= prior.x1 + 3
                and rect.width >= 3 * size
                and abs(rect.height - prior.height) <= size * 0.18
                and 1.3 * size <= rect.y0 - prior.y0 <= spacing * size
                and not re.search(r"[.!?;:][’”\"')]*$", line)
                and bisect_right(edges, prior.x1 + 2) - bisect_left(edges, prior.x1 - 2)
                >= 3
            ):
                box, _, lead = result[-1]
                result[-1] = (box | rect, kind, lead + "\n" + text)
            else:
                result.append(item)
        else:
            result.append(item)
        previous = item if prose(item) else None
    return result


ALGORITHM_OP = re.compile(r"←|↦|:=|\b(?:function|procedure|await|return|yield)\b")
ALGORITHM_LINE = re.compile(r"(?m)^(\d{1,4})\s*$")


def join_algorithm_rows(items, page):
    """Reconnect ruled code fragments separated by misclassified line numbers."""
    out = []
    for item in items:
        out.append(item)
        bottom, kind, text = item
        if kind != "figure" or not ALGORITHM_OP.search(text):
            continue
        # Require aligned graphics with a small gap occupied by code only.
        j = len(out) - 2
        while j >= 0 and out[j][1] == "heading" and len(out) - j <= 5:
            j -= 1
        if j < 0 or j == len(out) - 2 or out[j][1] != "figure":
            continue
        top, _, first = out[j]
        if not (
            ALGORITHM_OP.search(first)
            and abs(top.x0 - bottom.x0) <= 2
            and abs(top.x1 - bottom.x1) <= 2
            and 0 < bottom.y0 - top.y1 < 64
            and bottom.y1 - top.y0 < page.rect.height * 0.6
        ):
            continue
        before = ALGORITHM_LINE.findall(first)
        after = ALGORITHM_LINE.findall(text)
        if len(before) < 2 or len(after) < 2:
            continue
        rows = out[j + 1 : -1]
        if not all(
            re.fullmatch(r"\d{1,4}\n[^\n]+", label)
            and ALGORITHM_OP.search(label)
            and top.x0 <= rect.x0 < rect.x1 <= top.x1
            and top.y1 - rect.height <= rect.y0 < rect.y1 <= bottom.y0 + 2
            for rect, _, label in rows
        ):
            continue
        # A clipped boundary row can already be present in the upper text layer.
        # Check the union in paint order, including every intervening line number.
        box = top | bottom
        combined = page.get_textbox(box).strip()
        numbers = [int(n) for n in ALGORITHM_LINE.findall(combined)]
        if (
            combined.startswith(first)
            and combined.endswith(text)
            and all(combined.count(label) == 1 for _, _, label in rows)
            and numbers
            and all(b == a + 1 for a, b in itertools.pairwise(numbers))
        ):
            out[j:] = [(box, "figure", combined)]
    return out


TEXT_FLAGS = (
    pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES & ~pdf.TEXT_PRESERVE_LIGATURES
)


def header_pair(page, blocks):
    """Look for a page number and a distant label glued to the first prose block."""
    if not blocks or len(lines := blocks[0]["lines"]) < 2:
        return None
    first, second = lines[:2]
    left, right = (pdf.Rect(line["bbox"]) for line in (first, second))
    box = left | right
    if not (
        box.y1 <= page.rect.height * 0.16
        and box.height <= 15
        and abs(left.y0 - right.y0) <= 1
        and abs(left.y1 - right.y1) <= 1
        and right.x0 - left.x1 >= page.rect.width * 0.3
        and (len(lines) == 2 or lines[2]["bbox"][1] >= box.y1 + 1)
        and all(line["dir"] == (1, 0) and line["spans"] for line in (first, second))
    ):
        return None
    a, b = line_text(first).strip(), line_text(second).strip()
    number = str(page.number + 1)
    label = b if a == number else a if b == number else ""
    if re.fullmatch(r"[A-Za-z一-鿿][A-Za-z一-鿿 .,'’-]{2,38}", label):
        key = (label, a == number, round(box.y0 / page.rect.height, 2))
    else:
        # Printed journal numbers can start much later than physical page one.
        # Only accept a freestanding line, with a separately verified mirrored run.
        if len(lines) != 2 or not 0.012 <= box.y0 / page.rect.height <= 0.075:
            return None
        num_left = a.isdecimal()
        folio, label = (a, b) if num_left else (b, a)
        if (
            not re.fullmatch(r"[1-9][0-9]{0,4}", folio)
            or 1900 <= int(folio) <= 2099
            or not re.fullmatch(r"[^\W\d_](?:[^\W\d_]|[ .,'’&–-]){2,63}", label)
        ):
            return None
        key = (label, num_left, int(folio) - page.number, tuple(round(x) for x in box))
    return key, box, a + " " + b


def running_headers(doc):
    if len(doc) < 3:
        return {}
    groups = {}
    offset_heads = {}
    for page in doc:
        if page.rotation:
            continue
        clip = pdf.Rect(0, 0, page.rect.width, page.rect.height * 0.23)
        blocks = page.get_text("dict", flags=TEXT_FLAGS, clip=clip)["blocks"]
        if candidate := header_pair(page, blocks):
            key, box, _ = candidate
            if len(key) == 3:
                groups.setdefault(key, []).append(page.number)
            elif all(block["bbox"][1] >= box.y1 + 14 for block in blocks[1:]):
                offset_heads[page.number] = key
    result = {n: key for key, pages in groups.items() if len(pages) >= 3 for n in pages}
    for n, left in offset_heads.items():
        right = offset_heads.get(n + 1)
        if not right or left[1] == right[1] or left[2:] != right[2:]:
            continue
        # Four consecutive repeats on each side, with no missing pages.
        run = {n + i: (left, right)[i % 2] for i in range(8)}
        if all(offset_heads.get(page) == key for page, key in run.items()):
            result.update(run)
    return result


# A prose reference can start a paragraph immediately above the real caption.
# Require a predicate after the number. Colons, full stops and title-like
# fragments keep their caption styling and attachment to the illustration.
FIGURE_REFERENCE = re.compile(
    r"^(?:(?:Fig(?:ure)?\.?|Table)\s*\d+(?:\.\d+)*\s*"
    r"(?:is|are|shows?|illustrates?|gives?|provides?|reports?|contains?|depicts?|"
    r"presents?|lists?|summarizes?|compares?|displays?|demonstrates?)\b"
    r"|[图表]\s*\d+(?:\.\d+)*\s*(?:中(?:的|所示|给出|列出)|所示|显示|展示|表明|给出|列出|为))",
    re.IGNORECASE,
)


def page_items(page, header=None):
    paths = list(visible_drawings(page))
    blocks = page.get_text("dict", flags=TEXT_FLAGS)["blocks"]
    # Some word processors append a left-aligned line containing only a
    # space to a centred page number. Measure the visible line instead.
    for block in blocks:
        if block["bbox"][1] > page.rect.height * 0.92 and len(block["lines"]) > 1:
            ink = [line for line in block["lines"] if line_text(line).strip()]
            if len(ink) == 1 and line_text(ink[0]).strip().isdecimal():
                block.update(lines=ink, bbox=ink[0]["bbox"])
    if len(paths) > DENSE_LIMIT:
        if narrow_han_fonts(blocks):
            return [(page.rect, "facsimile", "")]
        return dense_items(
            page,
            paths,
            [
                (pdf.Rect(b["bbox"]), text)
                for b in blocks
                if (text := block_text(b["lines"]))
            ],
        )
    grids = list(bitmap_tables(page.get_image_info(), page.rect))
    graphics = regions(page, paths, blocks, tables=grids)
    tables = [box for box in graphics if box in grids]
    prefix = []
    if header and (candidate := header_pair(page, blocks)) and candidate[0] == header:
        _, box, text = candidate
        rest = blocks[0]["lines"][2:]
        if (
            (rest or len(blocks) > 1)
            and not any(box.intersects(area) for area in graphics)
            and all(line["bbox"][1] >= box.y1 + 1 for line in rest)
            and all(block["bbox"][1] >= box.y1 + 1 for block in blocks[1:])
        ):
            bounds = pdf.Rect()
            for line in rest:
                bounds |= pdf.Rect(line["bbox"])
            if rest:
                blocks[0] = dict(blocks[0], bbox=tuple(bounds), lines=rest)
            else:
                blocks.pop(0)
            prefix = [(box, "running_header", text)]
    sizes = Counter()
    for block in blocks:
        for line in block["lines"]:
            for span in line["spans"]:
                sizes[round(span["size"], 1)] += len(span["text"])
    body = sizes.most_common(1)[0][0] if sizes else 12
    if len(blocks) > 2500:
        raise ConversionError("单页文本块过多，请先简化版面。")
    items = []
    watermarks = []
    suspect = narrow_han_fonts(blocks)
    uncertain = []
    columns = list(separate_columns(blocks, page.rect.width))
    starts = list_starts(columns, body)
    for block in columns:
        if tables:
            block = separate_table_caption(block, tables)
        lines = block["lines"]
        rect = pdf.Rect(block["bbox"])
        spans = [s for line in lines for s in line["spans"]]
        text = block_text(lines)
        if not text or rect.is_empty:
            continue
        if suspect and (
            invalid := [
                pdf.Rect(s["bbox"])
                for s in spans
                if s["font"] in suspect and re.search(r"[一-鿿]", s["text"])
            ]
        ):
            # Copy visible glyphs, never the suspect string, into derived material.
            uncertain.extend(invalid)
            if not any(rect in (box + (-2, -2, 2, 2)) for box in graphics):
                items.append((rect, "encoding_crop", ""))
            continue
        # A large translucent diagonal label crosses unrelated paragraphs and
        # figures. Preserve its text separately instead of copying the whole box.
        if (
            len(lines) == 1
            and len(text) <= 80
            and min(map(abs, lines[0]["dir"])) > 0.25
            and rect.width > page.rect.width * 0.3
            and all(s["size"] >= 32 and s.get("alpha", 255) <= 65 for s in spans)
        ):
            watermarks.append((rect, "watermark", text))
            continue
        # TeX displays, simultaneous cells and non-horizontal text need their original layout.
        same_row = any(
            abs(a["bbox"][1] - b["bbox"][1]) < 2 for a, b in itertools.pairwise(lines)
        )
        if same_row and justified_prose(lines, rect):
            same_row = False
        elif same_row and items and split_prose_row(lines, items[-1], body):
            same_row = False
            text = text.replace("\n", " ")
        math = re.search(r"[=∑∫√∏⎛]|[+−×÷≤≥].*[+−×÷≤≥]", text)
        if any(rect in (box + (-2, -2, 2, 2)) for box in graphics) or any(
            table_contains(table, rect) for table in tables
        ):
            continue
        numbered = re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Za-z\u4e00-\u9fff]", text)
        if (
            numbered
            and len(text) <= 150
            and spans[0]["size"] < 0.8 * max(s["size"] for s in spans)
        ):
            # A small isolated exponent/denominator is not a section number.
            kind = "formula"
        elif (
            len(lines) == 1
            and lines[0]["dir"] in ((0.0, -1.0), (0.0, 1.0))
            and (rect.x1 <= page.rect.width * 0.08 or rect.x0 >= page.rect.width * 0.92)
            and not math
            and text.isascii()
            and text.isprintable()
            and re.match(r"^(?:arxiv|doi|issn|isbn|pmid)[: ]+.*\d", text, re.IGNORECASE)
            and not any(rect.intersects(box) for box in graphics)
        ):
            kind = "margin_note"
        elif (
            (same_row and not numbered)
            or lines[0]["dir"] != (1.0, 0.0)
            or (math and len(text) < 125)
            or "�" in text
        ):
            kind = "formula" if math else "facsimile"
        elif re.match(r"^(?:Fig(?:ure)?\.?|Table|图|表)\s*\d", text, re.IGNORECASE):
            narrative = (
                FIGURE_REFERENCE.match(text)
                and median(s["size"] for s in spans) >= body * 0.94
                and not all(s["flags"] & 16 for s in spans)
            )
            kind = "paragraph" if narrative else "caption"
        elif (
            re.match(r"^[IVX]+\.\s", text)
            and len(re.findall(r"\^\(\d+(?:,\d+)*\)", text)) >= 2
            and text.count(",") >= 2
        ):
            kind = "paragraph"
        elif len(text) <= 150 and (
            median(s["size"] for s in spans) >= body * 1.13
            or all(s["flags"] & 16 for s in spans)
            or numbered
            or re.match(
                r"^(?:第[零一二三四五六七八九十百0-9]+章|[一二三四五六七八九十]+、|chapter\s+\d+\b|[IVX]+\.\s+)",
                text,
                re.IGNORECASE,
            )
            or re.match(r"^(?:Abstract\b|References\b|摘要|参考文献)", text)
        ):
            # Preserve crop boundaries and source IDs even when later markers
            # share a text block with an equation or an earlier item.
            kind = "list_item" if id(lines[0]) in starts else "heading"
        else:
            kind = "paragraph"
        # An isolated TeX extension glyph can be the radical or closing
        # delimiter of a larger display, even if its text layer says "p".
        if (
            kind == "paragraph"
            and len(text) == 1
            and all(
                not span["text"].strip() or extension_font(span["font"])
                for span in spans
            )
        ):
            kind = "formula"
        if kind in ("paragraph", "heading", "caption", "list_item") and any(
            map(stacked_mark, lines)
        ):
            if (
                kind == "paragraph"
                and all(line["spans"] for line in lines)
                and all(
                    a["bbox"][1] <= b["bbox"][1] + 2
                    for a, b in itertools.pairwise(lines)
                )
            ):
                neighbors = [
                    pdf.Rect(o["bbox"])
                    for o in columns
                    if o is not block and rect.intersects(o["bbox"])
                ]
                items.extend(math_lines(lines, neighbors, page))
                continue
            kind = "formula"
        items.append((rect, kind, text))
    # The top label of a loop can be just outside even a full-width diagram.
    # Wide crops accept only small label-like runs directly above a path.
    for box in graphics:
        wide = box.width > page.rect.width * 0.45
        for rect, kind, text in items:
            if wide and not (
                0 <= box.y0 - rect.y1 <= 6
                and box.x0 <= rect.x0 < rect.x1 <= box.x1
                and rect.height < body
                and re.fullmatch(r"[A-Za-z][\w-]{1,18}", text)
            ):
                continue
            if (
                kind in ("paragraph", "facsimile")
                and len(text) < 45
                and rect.width < box.width + 90
                and (box + (-8, -13, 8, 13)).intersects(rect)
            ):
                box.include_rect(rect)
    if graphics:
        items = [it for it in items if not any(it[0] in box for box in graphics)]
        layer = page.get_textpage(flags=pdf.TEXTFLAGS_WORDS)
        for box in graphics:
            if any(box.intersects(bbox) for bbox in uncertain):
                items.append((box, "encoding_crop", ""))
                continue
            if box in tables:
                text = block_text(
                    [
                        line
                        for block in blocks
                        for line in block["lines"]
                        if table_contains(box, pdf.Rect(line["bbox"]))
                    ]
                )
            else:
                text = page.get_textbox(box, textpage=layer).strip()
            items.append((box, "figure", text))
    # A proof rule's horizontal bar extends beyond its text bbox. Join the bar,
    # premises, conclusion and adjacent label before cropping.
    rules = [
        path["rect"]
        for path in paths
        if path["rect"].height <= 1 and path["rect"].width >= 35
    ]
    for bar in rules:
        adjacent = [
            item
            for item in items
            if item[1] in ("formula", "facsimile", "paragraph")
            and item[0].height <= 55
            and item[0].y0 + 2 < bar.y0 < item[0].y1 - 2
            and abs(item[0].x0 - bar.x0) < 8
            and abs(item[0].x1 - bar.x1) < 8
            and re.search(r"[⇒→=∈∉⊤⟶≠∧]", item[2])
        ]
        if len(adjacent) != 1:
            continue
        item = adjacent[0]
        items.remove(item)
        rect = item[0] | (bar + (-1, -1, 1, 1))
        text = item[2]
        for label in items[:]:
            r, kind, t = label
            if (
                kind == "paragraph"
                and len(t) <= 24
                and r.y0 <= bar.y0 <= r.y1
                and 0 <= r.x0 - bar.x1 < 14
            ):
                items.remove(label)
                rect |= r
                text += " " + t
        items.append((rect, "formula", text))
    ordered = reading_order(unify_graphics(items, page.rect.width), page.rect.width)
    ordered = join_algorithm_rows(ordered, page)
    ordered = reconnect_rows(ordered, body)
    if any(k == "formula" for _, k, _ in ordered):
        ordered = list(separate_math_prose(page, ordered, columns, paths))
    ordered = preserve_pairs(ordered, columns, block_text=block_text, paths=paths)
    ordered = join_display_rows(page, ordered, columns)
    ordered = join_display_fragments(ordered)
    if watermarks:
        pos = len(ordered)
        if ordered and re.fullmatch(r"[0-9]{1,5}", ordered[-1][2]):
            pos -= 1
        ordered[pos:pos] = watermarks
    return prefix + ordered


def recover_blocks(page, source, items):
    suspect = narrow_han_fonts(page.get_text("dict", flags=TEXT_FLAGS)["blocks"])
    if len(suspect) != 1:
        return
    recovered = recover_prose(page, source, next(iter(suspect)), page_items)
    if not recovered:
        return
    graphics = regions(page)
    counts = Counter(tuple(box) for box, _, _ in items)
    for i, (box, kind, _) in enumerate(items):
        if (
            kind == "encoding_crop"
            and counts[tuple(box)] == 1
            and (text := recovered.get(tuple(box)))
            and not any(box.intersects(area) for area in graphics)
        ):
            items[i] = box, "recovered_text", text


def join_math_words(blocks):
    """Reunite a word split at a formula row without guessing the spelling."""
    if not any(b.kind == "math_context" and b.text.endswith("-") for b in blocks):
        return blocks
    spellings = set(
        re.findall(
            r"\b[a-z]+(?:-[a-z]+)*\b",
            " ".join(
                b.text
                for b in blocks
                if b.kind in ("heading", "paragraph", "math_context", "list_item")
            ).lower(),
        )
    )
    result = []
    for b in blocks:
        if result and b.kind == "math_context" and not b.has_scripts:
            a = result[-1]
            if (
                a.kind == "math_context"
                and not a.has_scripts
                and a.anchor.page == b.anchor.page
                and (left := re.search(r"\b([a-z]{2,})-$", a.text))
                and (right := re.match(r"[a-z]{2,}\b", b.text))
            ):
                x, y = pdf.Rect(a.anchor.bbox), pdf.Rect(b.anchor.bbox)
                word = left[1] + right[0]
                if (
                    -1 <= y.y0 - x.y1 <= 4
                    and (abs(x.x0 - y.x0) < 1 or abs(x.x1 - y.x1) < 1)
                    and min(x.height, y.height) <= 20
                    and word in spellings
                    and left[0] + right[0] not in spellings
                ):
                    result[-1] = replace(
                        a,
                        text=a.text[:-1] + b.text,
                        anchor=replace(a.anchor, bbox=tuple(x | y)),
                    )
                    continue
        result.append(b)
    return result


class PDFParser:
    def __init__(self, ocr_language=None):
        if ocr_language not in (None, "eng", "chi_sim", "eng+chi_sim"):
            raise ConversionError("不支持此 OCR 语言。")
        self.ocr_language = ocr_language
        self.ocr_pages = {}

    def recognize(self, page):
        if page.rect.get_area() > 3_000_000:
            raise ConversionError("扫描页面过大，请缩小页面尺寸。")
        try:
            layer = page.get_textpage_ocr(
                language=self.ocr_language, full=True, dpi=180
            )
        except (RuntimeError, OSError, ValueError) as exc:
            raise ConversionError(
                "本地 OCR 无法运行，请安装对应的 Tesseract 语言包。"
            ) from exc
        self.ocr_pages[page.number + 1] = layer.extractText()
        return [
            (pdf.Rect(*b[:4]), "paragraph", b[4].strip())
            for b in layer.extractBLOCKS()
            if b[6] == 0 and b[4].strip()
        ]

    def parse(self, source: bytes) -> Paper:
        self.ocr_pages.clear()
        if not source or len(source) > MAX_BYTES or b"%PDF-" not in source[:1024]:
            raise ConversionError("请提供不超过 25 MB 的有效 PDF 文件。")
        try:
            with pdf.open(stream=source, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise ConversionError("PDF 已加密，请先解除密码保护。")
                if not 1 <= len(doc) <= MAX_PAGES:
                    raise ConversionError(
                        f"每次支持 1 至 {MAX_PAGES} 页，请拆分后重试。"
                    )
                blocks = []
                headers = running_headers(doc)
                margins = Margins()
                footnotes = {}
                chars = 0
                for page in doc:
                    if page.rotation:
                        page.remove_rotation()
                    header = headers.get(page.number)
                    items = page_items(page, header) if header else page_items(page)
                    if any(kind == "encoding_crop" for _, kind, _ in items):
                        recover_blocks(page, source, items)
                    if (
                        self.ocr_language
                        and page.get_images()
                        and not re.search(r"[^\W\d_]", "".join(t for _, _, t in items))
                    ):
                        items = self.recognize(page)
                    if not any(re.search(r"[^\W\d_]", text) for _, _, text in items):
                        if page.get_images() or page.get_drawings():
                            items = [(page.rect, "facsimile", "")]
                        elif not items:
                            continue
                    margins.observe(page, items, len(blocks))
                    for index, (rect, kind, text) in enumerate(items):
                        y = rect.y0 / page.rect.height
                        if (
                            kind == "paragraph"
                            and y > 0.9
                            and 6 <= len(text) <= 180
                            and re.search(
                                r"©|\(c\)|copyright|许可出版|论文集",
                                text,
                                re.IGNORECASE,
                            )
                        ):
                            key = (text, round(y, 2))
                            footnotes.setdefault(key, []).append(
                                (page.number, len(blocks))
                            )
                        chars += len(text)
                        if chars > MAX_CHARS or len(blocks) >= 12000:
                            raise ConversionError("文档内容过多，请拆分后重试。")
                        anchor = SourceAnchor(page.number + 1, tuple(rect))
                        # Do not shrink the measured anchor to the raster
                        # seam. Script containment uses the original glyph
                        # extents, while paint and pixel checks use the clip.
                        clip = None
                        if kind == "formula" and any(
                            neighbor[1] == "math_context"
                            for neighbor in items[max(0, index - 1) : index + 2]
                        ):
                            clip = clear_edges(page, rect)
                        blocks.append(
                            Block(
                                f"p{anchor.page}-{index + 1}",
                                kind,
                                str(text),
                                anchor=anchor,
                                has_scripts=isinstance(text, ScriptedText),
                                has_paired_scripts=isinstance(text, PairedText),
                                formula_clip=clip,
                            )
                        )
                for group in footnotes.values():
                    if len({page for page, _ in group}) >= 3:
                        for _, idx in group:
                            blocks[idx] = replace(blocks[idx], kind="running_note")
                margins.apply(blocks)
                blocks = join_math_words(blocks)
                readable = [
                    b
                    for b in blocks
                    if b.kind in ("heading", "paragraph", "math_context", "list_item")
                    and re.search(r"[^\W\d_]", b.text)
                ]
                if not readable:
                    if any(b.kind == "encoding_crop" for b in blocks):
                        raise ConversionError(
                            "疑似 PDF 字体映射异常，没有可可靠重排的正文。请核对原件或重新识别。"
                        )
                    raise ConversionError("未提取到可重排文字。扫描件请先运行 OCR。")
                title = (
                    doc.metadata.get("title")
                    or (blocks[0].text if blocks[0].kind != "running_header" else "")
                    or readable[0].text
                )
                return Paper(
                    " ".join(title.split())[:200],
                    tuple(blocks),
                    2,
                    hashlib.sha256(source).hexdigest(),
                )
        except (RuntimeError, pdf.FileDataError, ValueError, IndexError) as exc:
            if isinstance(exc, ConversionError):
                raise
            raise ConversionError("无法解析 PDF，请检查文件是否完整。") from exc

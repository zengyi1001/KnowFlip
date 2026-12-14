"""Position a non-painting text layer over the original table image.

Only the main crop gets a text layer. Do not copy a PDF form or an entire
source text block: either can expose material beyond the printed grid.
"""

import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby

import pymupdf as pdf

from . import ConversionError


class TableSearchError(ConversionError):
    """Discard the unfinished PDF before retrying without a search layer."""


@dataclass(frozen=True)
class SearchWord:
    text: str
    x: float
    baseline: float
    width: float
    size: float
    angle: int
    marker: str
    height: float

    @property
    def copy_text(self):
        return self.marker or self.text


def mark_copy_text(page, marker):
    # Each TextWriter creates its own stream. Keep explicit, unambiguous
    # copy text even in readers that discard baseline information.
    doc = page.parent
    ref = page.get_contents()[-1]
    actual = marker.encode("utf-16-be").hex()
    tag = f"/Span <</ActualText <FEFF{actual}>>> BDC\n".encode("ascii")
    doc.update_stream(ref, tag + doc.xref_stream(ref) + b"\nEMC\n")


def ruled(page, rect):
    """Require a captioned figure to have at least three aligned horizontal rules."""
    lines = set()
    for path in page.get_drawings():
        r = path["rect"]
        if (
            r.height < 2
            and abs(r.x0 - rect.x0) < 5
            and abs(r.x1 - rect.x1) < 5
            and rect.y0 <= r.y0 <= rect.y1
        ):
            lines.add(round(r.y0))
    return len(lines) >= 3 and max(lines) - min(lines) >= rect.height * 0.8


def spelling(text):
    # Expand only common typographic ligatures. NFKC would flatten units,
    # exponents and circled numbers as well.
    return "".join(
        unicodedata.normalize("NFKC", c) if "ﬀ" <= c <= "ﬆ" else c for c in text
    )


def source_words(page, grid):
    """Match each word to the visible characters actually drawn at that location."""
    rows = defaultdict(list)
    # A filled rectangle or image painted over a text run can hide values.
    # A simple ink test alone would accept a solid black rectangle.
    covers = [
        (i, pdf.Rect(box))
        for i, (kind, box) in enumerate(page.get_bboxlog())
        if kind in ("fill-path", "fill-shade", "fill-image")
        and grid.intersects(box)
        and min(pdf.Rect(box).width, pdf.Rect(box).height) > 1
    ]
    angles = {(1, 0): 0, (0, -1): 90, (0, 1): 270}
    for span in page.get_texttrace():
        if not grid.intersects(span["bbox"]):
            continue
        if (
            span["type"] != 0
            or span["opacity"] < 0.95
            or span["dir"] not in angles
            or span["wmode"]
            or span["font"].startswith("CMEX")
        ):
            continue
        color = span["color"]
        if span["colorspace"] not in (1, 3) or min(color) > 0.8:
            continue
        angle = angles[span["dir"]]
        rotation = pdf.Matrix(angle)
        previous = None
        for code, gid, origin, bbox in span["chars"]:
            # MuPDF maps the second character of a ligature to a zero-width
            # continuation at the same origin. Only accept known ligatures.
            if (
                gid == -1
                and previous
                and previous[0] == origin
                and code in (102, 105, 108)
            ):
                combined = previous[1] + chr(code)
                if combined in ("ff", "fi", "fl", "ffi", "ffl"):
                    previous[1] = combined
                continue
            previous = None
            if gid <= 0 or code < 32 or code > 0x10FFFF:
                continue
            c = chr(code)
            if c.isspace() or not c.isprintable() or c == "�":
                continue
            rect = pdf.Rect(bbox)
            center = (rect.tl + rect.br) / 2
            if center in grid and not any(
                i > span["seqno"] and rect.intersects(box) for i, box in covers
            ):
                previous = [origin, c]
                baseline = (pdf.Point(origin) * rotation).y
                rows[int(center.y)].append((center, rect, previous, baseline, angle))
    if not rows:
        return
    for *bbox, word, _, _, _ in page.get_text("words"):
        box = pdf.Rect(bbox)
        if not (
            box in grid + (-3, -3, 3, 3)
            and 1 <= box.height <= 400
            and 0 < len(word) <= 128
        ):
            continue
        chars = [
            (rect, glyph[1], baseline, angle)
            for y in range(int(box.y0), int(box.y1) + 1)
            for point, rect, glyph, baseline, angle in rows.get(y, ())
            if point in box
        ]
        if not chars or len({part[3] for part in chars}) != 1:
            continue
        angle = chars[0][3]
        rotation = pdf.Matrix(angle)
        chars.sort(key=lambda entry: (entry[0] * rotation).x0)
        text = spelling(word)
        if text != spelling("".join(c for _, c, _, _ in chars)):
            continue
        # A single extracted word may contain an exponent or a footnote.
        # Preserve the separate baselines instead of indexing 10² as 102.
        # A word can also bridge spaced math operators or a change of
        # type size. Compare adjacent glyphs, not the union of the run.
        parts = []
        previous_box = None
        for rect, char, baseline, _ in chars:
            glyph_box = rect * rotation
            if (
                previous_box is None
                or abs(parts[-1][2] - baseline) > 0.08 * glyph_box.height
                or abs(previous_box.height - glyph_box.height) > 0.1 * glyph_box.height
                or glyph_box.x0 - previous_box.x1 > 0.1 * glyph_box.height
            ):
                parts.append((pdf.Rect(), [], baseline))
            parts[-1][0].include_rect(rect)
            parts[-1][1].append(char)
            previous_box = glyph_box
        if all(not r.is_empty and r in grid + (-1, -1, 1, 1) for r, _, _ in parts):
            runs = []
            for j, (rect, letters, baseline) in enumerate(parts):
                part = spelling("".join(letters))
                marker = ""
                # Mark a short, attached, smaller run only. Keep commas and
                # other same-sized punctuation at their measured positions.
                if (
                    j
                    and not angle
                    and len(part) <= 12
                    and not set(part).intersection("()^_")
                ):
                    prior, _, base = parts[j - 1]
                    shift = (baseline - base) / prior.height
                    if (
                        0.45 <= rect.height / prior.height <= 0.87
                        and 0.15 <= abs(shift) <= 0.7
                        and -0.2 * prior.height
                        <= rect.x0 - prior.x1
                        <= 0.35 * prior.height
                    ):
                        marker = ("^" if shift < 0 else "_") + "(" + part + ")"
                        # Separate an actual closing parenthesis from the
                        # marker so PDF readers won't deduplicate the pair.
                        if j + 1 < len(parts) and parts[j + 1][1][0].startswith(")"):
                            marker += " "
                runs.append((part, rect & grid, angle, marker))
            yield runs


def has_ink(pixels, rect):
    """Reject blank source boxes, including text covered by white paint."""
    buf = pixels.samples_mv
    rect = rect.irect
    left = (rect.x0 - pixels.x) * pixels.n
    width = rect.width * pixels.n
    for row in range(rect.y0 - pixels.y, rect.y1 - pixels.y):
        x = row * pixels.stride + left
        if min(buf[x : x + width]) < 192:
            return True
    return False


def locate(text, box, angle, marker, pixels, zoom, area, fonts):
    font = next(
        (font for font in fonts if all(font.has_glyph(ord(c)) for c in text)), None
    )
    if font is None:
        return
    pixel_box = (box * pdf.Matrix(zoom, zoom)) & pixels.irect
    if pixel_box.is_empty or not has_ink(pixels, pixel_box):
        return
    rotation = pdf.Matrix(angle)
    ink = pixel_box * pdf.Rect(pixels.irect).torect(area) * rotation
    frame = area * rotation
    width = ink.width
    length = font.text_length(text, fontsize=1)
    if length <= 0:
        return
    size = width / length
    if not 0.5 * ink.height <= size <= 1.7 * ink.height:
        return
    # Keep the hit centred on the physical glyphs, including super/subscripts.
    # The substitute search font has different ascent from the source.
    center = (ink.y0 + ink.y1) / 2
    # Wide signs can inflate a script to the size of its base. Keep the
    # source height in that case and stretch only the horizontal advance.
    height = ink.height if marker and size > 1.2 * ink.height else size
    y = center + height * (font.ascender + font.descender) / 2
    if (
        y - height * font.ascender < frame.y0 - 2
        or y - height * font.descender > frame.y1 + 2
    ):
        return
    return font, SearchWord(text, ink.x0, y, width, size, angle, marker, height)


def index_table(page, source, grid, pixels, zoom, area, fonts):
    """Use the snapped raster origin, so a hit highlights the source word."""
    runs = []
    for parts in source_words(source, grid):
        placed = [locate(*part, pixels, zoom, area, fonts) for part in parts]
        if all(placed):
            runs.extend(placed)
    try:
        # Keep source order when a vertical header sits between horizontal cells.
        for (angle, marker), group in groupby(
            runs, key=lambda run: (run[1].angle, run[1].marker)
        ):
            if marker:
                # ActualText replaces the whole stream. Each script needs its own.
                for font, w in group:
                    writer = pdf.TextWriter(page.rect)
                    origin = pdf.Point(w.x, w.baseline)
                    writer.append(origin, w.text, font=font, fontsize=w.height)
                    writer.write_text(
                        page,
                        render_mode=3,
                        morph=(origin, pdf.Matrix(w.size / w.height, 1)),
                    )
                    mark_copy_text(page, marker)
                continue
            writer = pdf.TextWriter(page.rect)
            for font, w in group:
                writer.append((w.x, w.baseline), w.text, font=font, fontsize=w.size)
            writer.write_text(
                page, render_mode=3, morph=(pdf.Point(0, 0), pdf.Matrix(angle))
            )
    except (ValueError, RuntimeError) as error:
        raise TableSearchError("无法写入表格检索文字。") from error
    return [w for _, w in runs]

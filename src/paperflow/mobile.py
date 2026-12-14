"""Single-column PDF typesetting and bidirectional page references."""

import hashlib
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import groupby, pairwise
from pathlib import Path

import pymupdf as pdf

from . import Artifact, ConversionError, Paper
from . import zoom as detail_pages
from .contents import heading_index
from .margins import FOLIO
from .math_flow import compose, equation_space, flow
from .script_pairs import SCRIPT
from .table_detail import DENSITY, LABEL, TABLE, bitmap_tables, fine_print, magnify
from .table_search import index_table, mark_copy_text, ruled

WIDTH, HEIGHT, EDGE = 320, 528, 22
MEASURE = WIDTH - EDGE * 2
CROP_WIDTH = WIDTH - 16
BOTTOM = HEIGHT - 35
INK = (0.10, 0.115, 0.18)
MUTED = (0.32, 0.36, 0.44)
ACCENT = (0.30, 0.25, 0.84)
RULE = (0.86, 0.87, 0.92)
LATIN = pdf.Font("helv")
BOLD = pdf.Font("hebo")
CJK = pdf.Font("cjk")
SYMBOL = pdf.Font("symb")
MATH = pdf.Font(
    fontfile=str(Path(__file__).with_name("data") / "DejaVuMathTeXGyre.ttf")
)


@dataclass(frozen=True)
class Layout:
    size: int = 13
    spacing: float = 1.65
    originals: bool = True

    def __post_init__(self):
        if (
            self.size not in (11, 13, 15)
            or self.spacing not in (1.4, 1.65, 1.9)
            or type(self.originals) is not bool
        ):
            raise ConversionError("请选择有效的字号、行距和原页选项。")


@lru_cache(maxsize=8192)
def glyph(char, bold):
    for font in (BOLD if bold else LATIN, CJK, SYMBOL, MATH):
        if font.has_glyph(ord(char)):
            return font, font.text_length(char, fontsize=1)
    return None, 1


def write(page, x, baseline, text, size, color=INK, bold=False):
    writer = pdf.TextWriter(page.rect)
    for font, chars in groupby(text, lambda c: glyph(c, bold)[0]):
        run = "".join(chars)
        if font is None:
            raise ConversionError("缺少字形，请尝试其他 PDF。")
        writer.append((x, baseline), run, font=font, fontsize=size)
        x += font.text_length(run, fontsize=size)
    writer.write_text(page, color=color)
    return x


SCRIPT_SCALE = 0.72


def simple_scripts(block):
    """Only a geometry-verified pair may stack two adjacent annotations."""
    if not block.has_scripts:
        return False
    text = block.text
    runs = list(SCRIPT.finditer(text))
    return (
        bool(runs)
        and len(runs) == text.count("^(") + text.count("_(")
        and all(
            m.start()
            and len(m[0]) <= 15
            and (
                not text[m.start() - 1].isspace()
                or (block.kind == "caption" and m[0] in {"^(†)", "^(‡)", "^(*)"})
            )
            for m in runs
        )
        and all(
            a.end() != b.start()
            or (
                block.has_paired_scripts
                and a[0].startswith("^")
                and b[0].startswith("_")
            )
            for a, b in pairwise(runs)
        )
    )


@dataclass(frozen=True)
class ScriptRun:
    marker: str
    x: float
    baseline: float
    size: float
    bold: bool
    paired: bool = False


def write_line(page, x, baseline, text, size, color, bold, scripts):
    if scripts is None:
        return write(page, x, baseline, text, size, color, bold)
    pos = 0
    matches = iter(SCRIPT.finditer(text))
    for match in matches:
        if match.start() > pos:
            x = write(page, x, baseline, text[pos : match.start()], size, color, bold)
        marker = match[0]
        scripts.append(ScriptRun(marker, x, baseline, size, bold))
        if text.startswith("_(", match.end()):
            second = next(matches)
            scripts[-1] = replace(scripts[-1], paired=True)
            scripts.append(ScriptRun(second[0], x, baseline, size, bold, True))
            # Paint both rows in one marked span so copying preserves the
            # relationship even in readers that reorder overlapping glyphs.
            writer = pdf.TextWriter(page.rect)
            right = x
            for payload, shift in ((marker[2:-1], -0.45), (second[0][2:-1], 0.30)):
                end = x
                for font, chars in groupby(payload, lambda c: glyph(c, bold)[0]):
                    run = "".join(chars)
                    writer.append(
                        (end, baseline + size * shift),
                        run,
                        font=font,
                        fontsize=size * SCRIPT_SCALE,
                    )
                    end += font.text_length(run, fontsize=size * SCRIPT_SCALE)
                right = max(right, end)
            writer.write_text(page, color=color)
            mark_copy_text(page, marker + second[0])
            x = right
            pos = second.end()
            continue
        shift = -0.36 if marker.startswith("^") else 0.20
        x = write(
            page,
            x,
            baseline + size * shift,
            marker[2:-1],
            size * SCRIPT_SCALE,
            color,
            bold,
        )
        # MuPDF collapses the last two adjacent closing delimiters at
        # the same ActualText position. Separate them only in copy text.
        mark_copy_text(page, marker.replace("))", ")\u200a)"))
        pos = match.end()
    if pos < len(text):
        x = write(page, x, baseline, text[pos:], size, color, bold)
    return x


TOKEN = re.compile(
    r"(?:\[\d+(?:[,–-]\s*\d+)*\]|_{6}|"
    r"(?:[+−-]?\d+(?:[.,]\d+)*%?|[a-zA-Z]+(?:['’-][a-zA-Z]+)*)(?:[\^_]\([^()\s]+\))*)"
    r"[.,:;!?\)\]”’]*|."
)


def wrap(text, size, bold, measure, *, scripts=False, inline_width=None):
    """Break words only when necessary. A base and its script remain indivisible."""
    units = text
    if scripts:
        # Tokenize the bases, then restore the payload for each glyph. This
        # works for CJK, symbols and even the tail of a very long Latin word.
        units = []
        pos = 0
        for m in SCRIPT.finditer(text):
            if pos and m.start() == pos:
                units[-1] += m[0]
            else:
                units.extend(text[pos : m.start() - 1])
                units.append(text[m.start() - 1 : m.end()])
            pos = m.end()
        units.extend(text[pos:])
        text = "".join(u[0] for u in units)

    def width(unit):
        if inline_width is not None and unit == "\ufffc":
            return inline_width
        advance = glyph(unit[0], bold)[1]
        if len(unit) > 1:
            advance += SCRIPT_SCALE * max(
                sum(glyph(c, bold)[1] for c in marker[2:-1])
                for marker in SCRIPT.findall(unit[1:])
            )
        return advance * size

    line = []
    used = 0
    for match in TOKEN.finditer(text):
        token = units[match.start() : match.end()]
        advances = [width(unit) for unit in token]
        if used + sum(advances) > measure and line:
            if match[0] in "，。！？、；：）】”" and len(line) > 1:
                yield "".join(line[:-1])
                line = line[-1:]
                used = width(line[0])
            else:
                yield "".join(line).rstrip()
                line, used = [], 0
        # A measured caption footnote may use a space as its base.
        if not line and match[0] == " " and token[0] == " ":
            continue
        for unit, advance in zip(token, advances):
            if used + advance > measure and line:
                yield "".join(line)
                line, used = [], 0
            line.append(unit)
            used += advance
    if line:
        yield "".join(line).rstrip()


def display_groups(blocks, key):
    """Attached notes must not split the source box used for glyph fallback."""
    current = None

    def group_key(block):
        nonlocal current
        if block.kind != "vocabulary":
            current = key(block)
        return current

    return groupby(blocks, group_key)


def paragraph_runs(blocks, layout):
    """Rejoin editorial splits from a single source paragraph for display only."""
    if len(blocks) == 1:
        yield blocks
        return
    run = []
    used = 0
    # Keep useful breathing points in paragraphs longer than one screen.
    capacity = MEASURE * (BOTTOM - 45) / (layout.size * layout.spacing)
    for block in blocks:
        if (
            block.kind != "paragraph"
            or not block.source_ids
            or (re.search(r"[_^]\(", block.text) and not simple_scripts(block))
        ):
            if run:
                yield run
                run = []
            yield [block]
            continue
        width = sum(glyph(c, False)[1] for c in block.text) * layout.size
        if run and (
            block.anchor != run[-1].anchor
            or block.source_ids != run[-1].source_ids
            or used + width > capacity
            or re.match(r"(?:[•‣▪–-]|\(?\d+[.)、]|\([a-z]\))", block.text)
        ):
            yield run
            run = []
        used = used + width if run else width
        run.append(block)
    if run:
        yield run


def joined_lines(parts, size):
    """Map each wrapped line to every contributing ID, even across page breaks."""
    text = parts[0].text
    for b in parts[1:]:
        text += ("" if text.endswith(("。", "！", "？")) else " ") + b.text
    joined = replace(
        parts[0],
        text=text,
        has_scripts=any(b.has_scripts for b in parts),
        has_paired_scripts=any(b.has_paired_scripts for b in parts),
    )
    scripts = simple_scripts(joined)
    part = 0
    remaining = len("".join(parts[0].text.split()))
    for line in wrap(text, size, False, MEASURE, scripts=scripts):
        start = part
        count = len("".join(line.split()))
        while count > remaining:
            count -= remaining
            part += 1
            remaining = len("".join(parts[part].text.split()))
        remaining -= count
        yield line, [b.id for b in parts[start : part + 1]], scripts
        if not remaining and part + 1 < len(parts):
            part += 1
            remaining = len("".join(parts[part].text.split()))


@dataclass
class PagePlan:
    origin: int
    lines: list[str] = field(default_factory=list)
    scripts: list[ScriptRun] = field(default_factory=list)
    flows: dict = field(default_factory=dict)
    crops: list = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    citations: list = field(default_factory=list)
    contents: list = field(default_factory=list)
    sheets: list = field(default_factory=list)
    legibility: dict = field(default_factory=dict)
    density: dict = field(default_factory=dict)
    table_detail: dict = field(default_factory=dict)
    table_search: dict = field(default_factory=dict)
    journal_page: str = ""
    watermark: tuple = ()
    header: tuple = ()  # block ID, text, header region
    # At most one break, between blocks. The line index also works when the
    # top of the page consists entirely of graphics.
    break_y: int = 0
    break_line: int = 0

    @property
    def sources(self):
        return (self.origin, self.origin + 1) if self.break_y else (self.origin,)


DEFAULT_LAYOUT = Layout()


HEADER_REGIONS = {"center": (98, 222), "left": (14, 96), "wide": (14, 216)}


def head_width(text):
    return sum(glyph(c, False)[1] for c in text) * 9


@lru_cache(maxsize=1)
def detail_label():
    with pdf.open() as doc:
        page = doc.new_page(width=CROP_WIDTH, height=LABEL)
        write(page, 4, 12, "分栏放大  ·  从左到右，重复显示行名", 9, MUTED)
        return page.get_pixmap(matrix=pdf.Matrix(DENSITY, DENSITY))


def place_margins(trace, headers, folios):
    """A shared page needs both footer links. Prefer the last unshared footer."""
    single = {pg.origin: pg for pg in trace if not pg.break_y}
    for source, text in folios.items():
        if source not in single:
            return False
        single[source].journal_page = text
    for b in headers:
        pages = [pg for pg in trace if b.anchor.page in pg.sources and not pg.header]
        if not pages:
            return False
        target = next((pg for pg in pages if pg.origin == b.anchor.page), pages[0])
        width = head_width(b.text)
        if target.watermark and width > 68:
            return False
        slot = "left" if target.watermark else "wide" if width > 110 else "center"
        target.header = (b.id, b.text, slot)
        target.ids.append(b.id)
    return True


def inline_runs(items):
    """Rejoin fragments of the same source row, never adjacent display math."""

    def neighbor(i, step):
        if not 0 <= i + step < len(items):
            return False
        a, b = items[i][0], items[i + step][0]
        if (
            b.kind != "math_context"
            or items[i + step][2]
            or a.anchor.page != b.anchor.page
        ):
            return False
        x, y = pdf.Rect(a.anchor.bbox), pdf.Rect(b.anchor.bbox)
        gap = y.x0 - x.x1 if step == 1 else x.x0 - y.x1
        if not (6 <= x.height <= 20 and 3 <= x.width <= 120):
            return False
        if y.height > x.height and x in y:
            # A repaired word may span another line on the outside of the
            # row. Its context box then contains the entire formula.
            return x.y0 == y.y0 if step == 1 else x.y1 == y.y1
        return x.y0 == y.y0 and x.y1 == y.y1 and abs(gap - 1) < 0.01

    result = []
    i = 0
    while i < len(items):
        block, index, *_ = items[i]
        if block.kind == "formula":
            left = neighbor(i, -1) and result and result[-1][0] == items[i - 1][0]
            right = neighbor(i, 1)
            if left or right:
                prefix = result.pop()[0] if left else None
                suffix = items[i + 1][0] if right else None
                result.append((block, index, False, (prefix, suffix)))
                i += 1 + int(right)
                continue
        result.append(items[i])
        i += 1
    return result


def note_lines(block, layout):
    heading = block.kind == "overview"
    size = (
        11
        if heading
        else (
            layout.size
            if block.kind == "summary" and not block.text.startswith("原文第 ")
            else layout.size - 2
        )
    )
    scripts = simple_scripts(block)
    lines = list(wrap(block.text, size, heading, MEASURE - 16, scripts=scripts))
    return size, scripts, lines


def reserve_neighbors(items, layout):
    """Keep heading groups, captioned charts and journal footers together."""
    size = layout.size - 2
    height = 0
    page = None
    for i in reversed(range(len(items))):
        block, _, image, *_ = items[i]
        if page != block.anchor.page:
            page, height = block.anchor.page, 0
        if not image and block.kind == "heading" and i + 1 < len(items):
            following_block = items[i + 1][0]
            if (
                following_block.kind
                in ("paragraph", "list_item", "recovered_text", "math_context")
                and not items[i + 1][2]
                and following_block.anchor.page == page
            ):
                # The body keeps up to three opening lines together. Include
                # the inter-block gap and possible extra leading for scripts.
                leading = layout.size * max(layout.spacing, 1.75)
                items[i] = (*items[i], 7 + 3 * leading)
        if not image and block.kind == "overview" and i + 1 < len(items):
            note = items[i + 1][0]
            if note.kind == "summary" and not items[i + 1][2]:
                # The next note reserves its first four lines as one unit.
                # Reserve exactly the same amount before placing its heading.
                font, _, lines = note_lines(note, layout)
                keep = (
                    len(lines)
                    if block.text.startswith("章节导读")
                    else min(4, len(lines))
                )
                following = max(44, 2 + keep * (font * 1.55))
                items[i] = (*items[i], following)
                if (
                    i
                    and items[i - 1][0].kind == "heading"
                    and not items[i - 1][2]
                    and items[i - 1][0].anchor.page == page
                ):
                    font, _, lines = note_lines(block, layout)
                    items[i - 1] = (
                        *items[i - 1],
                        7 + len(lines) * (font * 1.55) + following,
                    )
        if not image and block.kind == "caption" and i + 1 < len(items):
            figure = items[i + 1][0]
            # For a short caption above a chart, reserve its original crop at
            # the minimum scale. Later crop growth uses only free page space.
            if (
                figure.kind == "figure"
                and figure.anchor.page == page
                and 0 <= figure.anchor.bbox[1] - block.anchor.bbox[3] <= 32
            ):
                rect = pdf.Rect(figure.anchor.bbox) + (-1, -1, 1, 1)
                height_needed = min(1.5, MEASURE / rect.width) * rect.height
                if height_needed < (BOTTOM - 45) * 0.75:
                    items[i] = (*items[i], height_needed + 10)
        if not image and block.kind == "running_note":
            rows = sum(
                1
                for _ in wrap(
                    block.text, size, False, MEASURE, scripts=simple_scripts(block)
                )
            )
            height += rows * size * 1.3 + (10 if height else 0)
            continue
        if (
            height
            and height <= (BOTTOM - 45) / 3
            and not image
            and block.kind in ("paragraph", "recovered_text")
        ):
            # The paragraph has a seven-point gap. No gap is needed below
            # the last footer line. Keep both measurement passes identical.
            items[i] = (*items[i], height + 7)
        height = 0


def repair_math_font(doc, page):
    """Fix non-BMP destinations in MuPDF's generated math ToUnicode map.

    A five-digit Unicode scalar in a CMap is not a UTF-16BE string. Use
    explicit array destinations so a range can cross a low-byte boundary.
    Only inspect our own writer font, before the source appendix is attached.
    """

    def expand(m):
        first = int(m[1], 16)
        count = int(m[2], 16) - first + 1 if m[2] else 1
        start = int(m[3], 16)
        if count < 1 or start + count > 0x1D800:
            return m[0]
        values = [
            b"<" + chr(n).encode("utf-16-be").hex().encode("ascii") + b">"
            for n in range(start, start + count)
        ]
        if not m[2]:
            return b"<" + m[1] + b"> " + values[0]
        return b"<" + m[1] + b"> <" + m[2] + b"> [" + b" ".join(values) + b"]"

    for xref, _, _, name, _, encoding in page.get_fonts():
        if name != MATH.name or encoding != "Identity-H":
            continue
        kind, ref = doc.xref_get_key(xref, "ToUnicode")
        if kind != "xref":
            continue
        key = int(ref.split()[0])
        original = doc.xref_stream(key)
        fixed = re.sub(
            rb"(?im)^<([0-9a-f]{4})> (?:<([0-9a-f]{4})> )?<(1d[4-7][0-9a-f]{2})>$",
            expand,
            original,
        )
        if fixed != original:
            doc.update_stream(key, fixed)


class MobilePDF:
    def __init__(
        self,
        source: bytes,
        layout=DEFAULT_LAYOUT,
        rewritten=False,
        concise=False,
        *,
        table_search=True,
    ):
        self.trace = []
        self.source = source
        self.table_search = table_search
        self.concise = concise
        self.layout = layout
        self.rewritten = rewritten

    def render(self, paper: Paper) -> Artifact:
        if paper.source_hash != hashlib.sha256(self.source).hexdigest():
            raise ConversionError("原文件与文档标识不匹配。")
        with (
            pdf.open(stream=self.source, filetype="pdf") as original,
            pdf.open() as out,
        ):
            for page in original:
                if page.rotation:
                    page.remove_rotation()
            items = []
            # A long paragraph may have several reading blocks with one source box.
            # Fall back to the original box once, never once per split sentence.
            for index, (_, group) in enumerate(
                display_groups(
                    paper.blocks,
                    key=lambda b: (
                        b.source_ids[0]
                        if b.kind
                        not in ("summary", "overview", "glyph_line", "glyph_context")
                        and b.source_ids
                        else b.id
                    ),
                )
            ):
                blocks = list(group)
                notes = [b for b in blocks if b.kind == "vocabulary"]
                if any(
                    glyph(c, b.kind == "heading")[0] is None
                    for b in blocks
                    for c in b.text
                ):
                    items.append((blocks[0], index, True))
                    for note in notes:
                        items.append((note, index, False))
                else:
                    for run in paragraph_runs(blocks, self.layout):
                        items.append(
                            (run[0], index, False, run if len(run) > 1 else None)
                        )
            items = inline_runs(items)
            reserve_neighbors(items, self.layout)
            # Keep a running head outside the body so adjacent prose can
            # still share a page. Long labels remain small inline text.
            content_pages = {
                b.anchor.page
                for b in paper.blocks
                if b.kind
                not in (
                    "running_header",
                    "folio",
                    "watermark",
                    "vocabulary",
                    "summary",
                    "overview",
                )
            }
            marked = {b.anchor.page for b in paper.blocks if b.kind == "watermark"}
            headers = [
                block
                for block, _, image, *_ in items
                if block.kind == "running_header"
                and not image
                and block.anchor.page in content_pages
                and head_width(block.text)
                <= (
                    68
                    if block.anchor.page in marked
                    else HEADER_REGIONS["wide"][1] - HEADER_REGIONS["wide"][0] - 6
                )
            ]
            if headers:
                header_ids = {b.id for b in headers}
                items = [item for item in items if item[0].id not in header_ids]
            # Plan at the standard text width first. Reuse every page break,
            # including heading, note and orphan reservations, when widening crops.
            measure = _Typesetter(
                original, None, self.layout, self.rewritten, self.concise
            )
            folios = {
                b.anchor.page: b.text
                for b in paper.blocks
                if b.kind == "folio" and b.text != str(b.anchor.page)
            }
            isolated = {
                b.anchor.page
                for b in paper.blocks
                if b.kind in ("watermark", "contents_entry", "facsimile")
            }
            for item in items:
                measure.add(*item)
            measure.allocate()
            if not place_margins(measure.trace, headers, folios):
                raise ConversionError("无法将页眉页脚放到对应原页。")
            # Freeze the single-source crop sizes. Try the same content with
            # adjacent sources and keep it only if a whole page is saved.
            if len(original) > 1:
                trial = _Typesetter(
                    original, None, self.layout, self.rewritten, self.concise
                )
                trial.flows = measure.flows
                trial.isolated = isolated
                trial.scales = measure.scales
                for item in items:
                    trial.add(*item)
                    if len(trial.pages) >= len(measure.pages):
                        break
                else:
                    if place_margins(trial.trace, headers, folios):
                        measure = trial
            typesetter = _Typesetter(
                original, out, self.layout, self.rewritten, self.concise
            )
            for a, b in pairwise(paper.blocks):
                figure, caption = (a, b) if a.kind == "figure" else (b, a)
                if (
                    figure.kind == "figure"
                    and caption.kind == "caption"
                    and TABLE.match(caption.text)
                    and caption.anchor.page == figure.anchor.page
                ):
                    typesetter.tables[figure.id] = (figure.anchor.bbox, caption.id)
            typesetter.table_search = self.table_search
            typesetter.header_pages = {
                n
                for n, pg in enumerate(measure.trace, 1)
                if pg.header and pg.header[2] != "center"
            }
            typesetter.flows = measure.flows
            typesetter.scales = measure.scales
            typesetter.isolated = measure.isolated
            for item in items:
                typesetter.add(*item)
            if not place_margins(typesetter.trace, headers, folios):
                raise ConversionError("排版后页眉页脚位置异常。")
            if typesetter.pages != measure.pages or any(
                a.ids != b.ids
                or a.sources != b.sources
                or a.header != b.header
                or a.journal_page != b.journal_page
                for a, b in zip(typesetter.trace, measure.trace, strict=True)
            ):
                raise ConversionError("图文放大改变了分页，请核对原文。")
            self.trace = typesetter.trace
            for i, pg in enumerate(self.trace):
                if any(
                    any(0x1D400 <= ord(c) < 0x1D800 for c in w.text)
                    for _, words in pg.table_search.values()
                    for w in words
                ):
                    repair_math_font(out, out[i])
            typesetter.finish(paper)
            out.set_metadata(
                {
                    "title": paper.title,
                    "creator": "ReadPetal",
                    "subject": paper.source_hash,
                }
            )
            out.subset_fonts()
            return Artifact("application/pdf", out.tobytes(garbage=3, deflate=True))


class _Typesetter:
    def __init__(self, original, out, layout, rewritten, concise=False):
        self.concise = concise
        self.original = original
        self.out = out
        self.layout = layout
        self.rewritten = rewritten
        self.pages = []
        self.trace = []
        self.toc = []
        self.header_pages = set()
        self.tables = {}
        self.table_search = False
        self.flows = {}
        self.extra_pixels = 8_000_000
        self.origin = 0
        self.scales = {}
        self.isolated = None
        self.growth = []
        self.spare = BOTTOM

    def allocate(self):
        """Share unused vertical space proportionally across this page's crops."""
        total = sum(extra for _, _, _, extra in self.growth)
        if total:
            fraction = min(1, max(0, self.spare - 0.01) / total)
            for bid, base, target, _ in self.growth:
                self.scales[bid] = base + (target - base) * fraction
        self.growth.clear()
        self.spare = BOTTOM

    def reserve(self, height):
        free = BOTTOM - (self.y + height)
        if free < 0:
            self.new_page()
        elif self.growth:
            self.spare = min(self.spare, free)

    def new_page(self):
        if len(self.pages) >= 1000:
            raise ConversionError("重排页数过多，请拆分文件。")
        self.pages.append(self.origin)
        self.trace.append(PagePlan(self.origin))
        self.y = 45
        if self.out is None:
            self.allocate()
            return
        self.page = self.out.new_page(width=WIDTH, height=HEIGHT)
        if len(self.pages) not in self.header_pages:
            write(self.page, EDGE, 24, "ReadPetal", 9, ACCENT, True)
        label = (
            "模型改写 · 需核对"
            if self.rewritten
            else ("精简阅读版" if self.concise else "移动阅读版")
        )
        self.edition_label = label
        self.page.draw_line((EDGE, 33), (WIDTH - EDGE, 33), color=RULE, width=0.6)

    def add(self, block, index, as_image=False, parts=None, footer=0):
        if block.kind == "folio":
            if self.origin != block.anchor.page or not FOLIO.fullmatch(block.text):
                raise ConversionError("页码和原文来源不一致。")
            self.trace[-1].ids.append(block.id)
            return
        if (
            block.kind == "watermark"
            and not as_image
            and block.anchor.page == self.origin
            and not self.trace[-1].watermark
            and sum(glyph(c, False)[1] for c in block.text) * 9 <= 110
        ):
            self.trace[-1].watermark = (block.id, block.text)
            self.trace[-1].ids.append(block.id)
            return
        if block.kind in ("summary", "vocabulary"):
            self.note(block)
            return
        if block.anchor.page != self.origin:
            previous, self.origin = self.origin, block.anchor.page
            if not (
                previous
                and self.origin == previous + 1
                and block.kind == "paragraph"
                and not as_image
                and self.isolated is not None
                and previous not in self.isolated
                and self.origin not in self.isolated
                and not self.trace[-1].break_y
                and self.trace[-1].ids
            ):
                self.new_page()
        elif block.kind == "heading" and self.trace[-1].break_y:
            # Keep heading destinations unambiguous for outlines and printed TOCs.
            self.new_page()
        if block.kind in ("overview", "proof_note"):
            self.note(block, footer)
            return
        title = index == 0 and block.kind == "heading"
        heading = block.kind == "heading"
        caption = block.kind in (
            "caption",
            "margin_note",
            "watermark",
            "running_note",
            "running_header",
        )
        size = self.layout.size
        if title:
            size += 6
        elif heading:
            size += 2
        elif caption:
            size -= 2
        if block.kind == "contents_entry" and not as_image:
            self.contents_row(block)
            return
        if block.kind == "formula" and parts:
            self.inline_formula(block, *parts)
            return
        if as_image or block.kind in (
            "figure",
            "facsimile",
            "formula",
            "encoding_crop",
        ):
            self.clip(block)
            return
        indent = 9 if heading and not title else 0
        if parts:
            lines = list(joined_lines(parts, size))
        else:
            scripts = simple_scripts(block)
            lines = [
                (line, [block.id], scripts)
                for line in wrap(
                    block.text, size, heading, MEASURE - indent, scripts=scripts
                )
            ]
        leading = size * (1.3 if heading or caption else self.layout.spacing)
        if any(b.has_paired_scripts for b in (parts or [block])):
            leading = max(leading, 1.75 * size)
        required = len(lines) * leading
        if heading:
            required += footer or self.layout.size * 2.4
        if self.trace[-1].origin != self.origin and not self.trace[-1].break_y:
            # Keep a visible boundary and at least three lines of space.
            self.reserve(8 + 3 * leading)
            if self.trace[-1].origin != self.origin:
                plan = self.trace[-1]
                plan.break_y = round(self.y + 2)
                plan.break_line = len(plan.lines)
                if self.out is not None:
                    self.page.draw_line(
                        (EDGE, plan.break_y),
                        (WIDTH - EDGE, plan.break_y),
                        color=RULE,
                        width=0.65,
                    )
                self.y += 8
        if heading and footer and required <= BOTTOM - 45:
            self.reserve(required)
        else:
            self.reserve(min(required, 3 * leading))
        if heading:
            footer = 0
        if heading and block.text:
            self.toc.append([1, block.text[:100], len(self.pages)])
        if indent and self.out is not None:
            self.page.draw_rect(
                (EDGE, self.y + 2, EDGE + 3, self.y + size + 1), fill=ACCENT, color=None
            )
        for n, (line, ids, scripts) in enumerate(lines):
            remaining = len(lines) - n
            if footer and remaining == (len(lines) if len(lines) <= 3 else 2):
                self.reserve(remaining * leading + footer)
            else:
                self.reserve(2 * leading if remaining == 2 else leading)
            self.trace[-1].lines.append(line)
            self.trace[-1].ids.extend(ids)
            if self.out is None:
                self.y += leading
                continue
            write_line(
                self.page,
                EDGE + indent,
                self.y + size,
                line,
                size,
                MUTED if caption else INK,
                heading,
                self.trace[-1].scripts if scripts else None,
            )
            self.y += leading
        self.y += 7 if not caption else 10

    def contents_row(self, block):
        title, printed = block.text.rsplit(" ", 1)
        number = re.match(r"\d+(?:\.\d+)*", title)
        depth = min(3, number[0].count(".")) if number else 0
        indent = depth * 9
        bold = depth == 0
        size = max(11, self.layout.size - (0 if bold else 1))
        leading = size * 1.35
        lines = list(wrap(title, size, bold, MEASURE - indent - 36))
        height = max(32, len(lines) * leading + 12)
        self.reserve(height)
        if self.out is None:
            self.trace[-1].ids.append(block.id)
            self.y += height
            return
        top = self.y
        baseline = top + (height - len(lines) * leading) / 2 + size
        for line in lines:
            write(
                self.page,
                EDGE + indent,
                baseline,
                line,
                size,
                INK if bold else MUTED,
                bold,
            )
            baseline += leading
        width = BOLD.text_length(printed, fontsize=size)
        write(
            self.page,
            WIDTH - EDGE - width,
            baseline - leading,
            printed,
            size,
            ACCENT,
            True,
        )
        self.y += height
        self.page.draw_line(
            (EDGE, self.y), (WIDTH - EDGE, self.y), color=RULE, width=0.5
        )
        plan = self.trace[-1]
        plan.ids.append(block.id)
        plan.lines.extend([*lines, printed])
        plan.contents.append(
            (block.id, title, int(printed), pdf.Rect(EDGE, top, WIDTH - EDGE, self.y))
        )

    def note(self, block, following=0):
        heading = block.kind == "overview"
        size, scripts, lines = note_lines(block, self.layout)
        leading = size * 1.55
        self.reserve(
            min(4, len(lines)) * leading + ((following or 44) if heading else 0)
        )
        for line in lines:
            self.reserve(leading)
            if self.out is None:
                self.trace[-1].ids.append(block.id)
                self.y += leading
                continue
            if (
                block.kind in ("summary", "proof_note", "vocabulary")
                and self.layout.originals
            ):
                marks = self.trace[-1].citations
                if marks and marks[-1][0] == block.id:
                    marks[-1][2].y1 = self.y + leading
                else:
                    marks.append(
                        (
                            block.id,
                            block.anchor.page,
                            pdf.Rect(EDGE, self.y, WIDTH - EDGE, self.y + leading),
                        )
                    )
            self.page.draw_rect(
                (EDGE, self.y, WIDTH - EDGE, self.y + leading),
                color=None,
                fill=(0.95, 0.95, 1),
            )
            self.page.draw_line(
                (EDGE, self.y), (EDGE, self.y + leading), color=ACCENT, width=1.5
            )
            self.trace[-1].lines.append(line)
            self.trace[-1].ids.append(block.id)
            write_line(
                self.page,
                EDGE + 8,
                self.y + size * 1.15,
                line,
                size,
                INK if block.kind == "summary" else ACCENT,
                heading,
                self.trace[-1].scripts if scripts else None,
            )
            self.y += leading
        self.y += 2 if heading else 7

    def source_rect(self, block):
        rect = (pdf.Rect(block.anchor.bbox) + (-1, -1, 1, 1)) & self.original[
            self.origin - 1
        ].rect
        if block.kind == "formula" and block.formula_clip:
            rect &= pdf.Rect(
                rect.x0, block.formula_clip[0], rect.x1, block.formula_clip[1]
            )
        return rect

    def inline_formula(self, block, prefix, suffix):
        """Wrap an indivisible source bitmap at the surrounding text size."""
        size = self.layout.size
        rect = self.source_rect(block)
        if rect.is_empty:
            raise ConversionError(f"第 {self.origin} 页的公式范围无效。")
        scale = min(1.5, size * 1.4 / rect.height)
        if rect.height > size and ("_(" in block.text or "^(" in block.text):
            # Extra script levels extend the box, not the base glyph. Match
            # the base to prose and let the row grow with the intact indices.
            sizes = detail_pages.type_sizes(self.original[self.origin - 1], rect)
            if sizes and 6 <= max(sizes) <= 18:
                scale = max(
                    scale, min(1.5, size / max(sizes), size * 2.15 / rect.height)
                )
        width, height = rect.width * scale, rect.height * scale
        leading = max(size * self.layout.spacing, height + 2)
        text = (
            (prefix.text + " " if prefix else "")
            + "\ufffc"
            + (" " + suffix.text if suffix else "")
        )
        lines = list(wrap(text, size, False, MEASURE, inline_width=width))
        self.reserve(min(3, len(lines)) * leading)
        following = False
        for i, line in enumerate(lines):
            self.reserve(leading * (2 if i == len(lines) - 2 else 1))
            plan = self.trace[-1]
            before, mark, after = line.partition("\ufffc")
            x = EDGE
            baseline = self.y + (leading + size * 0.68) / 2
            if before:
                plan.ids.append(suffix.id if following else prefix.id)
                plan.lines.append(before)
                if self.out is not None:
                    x = write(self.page, x, baseline, before, size)
            if mark:
                following = True
                plan.ids.append(block.id)
                if self.out is not None:
                    self.place_crop(
                        block, rect, scale, x, self.y + (leading - height) / 2
                    )
                x += width
            if after:
                plan.ids.append(suffix.id)
                plan.lines.append(after)
                if self.out is not None:
                    write(self.page, x, baseline, after, size)
            self.y += leading
        self.y += 7

    def clip(self, block):
        source_index = self.origin - 1
        rect = self.source_rect(block)
        if rect.is_empty:
            raise ConversionError(f"第 {self.origin} 页的图形范围无效。")
        # An image rule defines the actual edge. An extra point here can
        # repeat the bottom of a caption printed flush against the top rule.
        table = False
        if block.kind == "figure":
            page = self.original[source_index]
            if any(
                tuple(grid) == tuple(block.anchor.bbox)
                for grid in bitmap_tables(page.get_image_info(), page.rect)
            ):
                rect = pdf.Rect(block.anchor.bbox) & page.rect
                table = True
            elif self.out is not None and block.id in self.tables:
                table = ruled(page, rect)
        limit = min((BOTTOM - 60) / rect.height, 1.5)
        # Reserve the full safe image width for display math before pagination.
        # Spare page height must not decide whether an equation is legible.
        available = CROP_WIDTH if block.kind == "formula" else MEASURE
        normal = min(available / rect.width, limit)
        if (
            block.kind in ("formula", "facsimile", "math_context", "paragraph")
            and normal < 1.18
            and (len(block.text) >= 36 or "(" in block.text)
        ):
            if block.id not in self.flows:
                source = self.original[source_index]
                spec = None
                if block.kind in ("formula", "facsimile") and re.search(
                    r"[=≔∂∑∫⊢→↦⇀≥≤⊧∈∘_^]", block.text
                ):
                    spec = equation_space(source, rect, block.text, normal, CROP_WIDTH)
                self.flows[block.id] = spec or flow(
                    source, rect, normal, CROP_WIDTH, BOTTOM - 60
                )
            if spec := self.flows[block.id]:
                self.flow_crop(block, rect, spec)
                return
        scale = self.scales.get(block.id, normal)
        if scale > normal:
            # Rounding a shallow formula outward by a pixel can force the
            # fitted bitmap to be narrower despite the extra height.
            pixels = (rect * pdf.Matrix(scale * DENSITY, scale * DENSITY)).irect
            fit = min(rect.width / pixels.width, rect.height / pixels.height)
            if (
                pixels.width * fit * scale < rect.width * normal
                or pixels.height * fit * scale < rect.height * normal
            ):
                scale = normal
        self.reserve(rect.height * scale)
        if self.out is None:
            self.trace[-1].ids.append(block.id)
            self.y += rect.height * scale
            target = min(CROP_WIDTH / rect.width, limit, 1)
            if self.isolated is None and target > normal:
                self.growth.append(
                    (block.id, normal, target, rect.height * (target - normal))
                )
                self.spare = min(self.spare, BOTTOM - self.y)
            self.y += 7
            return
        self.trace[-1].ids.append(block.id)
        self.place_crop(
            block, rect, scale, (WIDTH - rect.width * scale) / 2, self.y, table=table
        )
        self.y += rect.height * scale + 7

    def flow_crop(self, block, rect, spec):
        pieces, width, height, scale = spec
        w, h = width * scale / DENSITY, height * scale / DENSITY
        self.reserve(h)
        plan = self.trace[-1]
        plan.ids.append(block.id)
        if self.out is not None:
            source = self.original[self.origin - 1]
            pix = source.get_pixmap(matrix=pdf.Matrix(DENSITY, DENSITY), clip=rect)
            pixels = compose(pix, pieces, width, height)
            area = pdf.Rect((WIDTH - w) / 2, self.y, (WIDTH + w) / 2, self.y + h)
            plan.flows[block.id] = pieces
            plan.crops.append(
                (block.id, block.kind, tuple(area), pixels.digest.hex(), scale)
            )
            self.page.insert_image(area, pixmap=pixels)
        self.y += h + 7

    def place_crop(self, block, rect, scale, left, top, *, table=False):
        width, height = rect.width * scale, rect.height * scale
        # A clipped PDF form still exposes text outside its visible bounds to search
        # and screen readers. Rasterize only the figure, retaining the vector appendix.
        zoom = scale * DENSITY
        source = self.original[self.origin - 1]
        if (
            block.kind == "figure"
            and self.extra_pixels > 0
            and fine_print(source, rect, CROP_WIDTH)
        ):
            # Cap aggregate extra bitmap work per edition. This never affects
            # the reserved box, page order or DPI of the original appendix.
            bounds = (rect * pdf.Matrix(zoom * 2, zoom * 2)).irect
            cost = bounds.width * bounds.height
            if cost <= self.extra_pixels:
                zoom *= 2
                self.extra_pixels -= cost
        pixels = source.get_pixmap(matrix=pdf.Matrix(zoom, zoom), clip=rect)
        # Rendering snaps edges to whole pixels. Center the actual pixel aspect
        # ratio inside the reserved box before recording coordinates for audit.
        fit = min(width / pixels.width, height / pixels.height)
        w, h = pixels.width * fit, pixels.height * fit
        x, y = left + (width - w) / 2, top + (height - h) / 2
        area = pdf.Rect(x, y, x + w, y + h)
        plan = self.trace[-1]
        plan.density[len(plan.crops)] = zoom
        plan.crops.append(
            (block.id, block.kind, tuple(area), pixels.digest.hex(), scale)
        )
        self.page.insert_image(area, pixmap=pixels)
        if table and self.table_search:
            words = index_table(
                self.page,
                source,
                pdf.Rect(block.anchor.bbox),
                pixels,
                zoom,
                area,
                (LATIN, CJK, SYMBOL, MATH),
            )
            if words:
                plan = self.trace[-1]
                plan.table_search[len(plan.lines)] = (block.id, words)
                plan.lines.append(" ".join(w.copy_text for w in words))

    def add_table_detail(self, plan, page, tables, furniture):
        if not plan.crops or plan.break_y or self.extra_pixels <= 0:
            return
        bid, kind, _, _, _ = plan.crops[-1]
        if kind != "figure" or bid not in tables:
            return
        # The enlargement must immediately follow the table or its caption.
        # Do not place it below a later paragraph, heading or study note.
        box, caption = tables[bid]
        if any(
            key != caption and key not in furniture
            for key in plan.ids[plan.ids.index(bid) + 1 :]
        ):
            return
        # Inspect the already rendered page, including captions underneath.
        end = max(
            [crop[2][3] for crop in plan.crops]
            + [b[3] for b in page.get_text("blocks")]
        )
        top = end + 12
        if top + 100 > BOTTOM:
            return
        source = self.original[plan.origin - 1]
        rect = pdf.Rect(box) & source.rect
        result = magnify(source, rect, CROP_WIDTH, BOTTOM - top, detail_label())
        if result:
            pix, scale, meta = result
            if pix.width * pix.height > self.extra_pixels:
                return
            self.extra_pixels -= pix.width * pix.height
            x = (WIDTH - CROP_WIDTH) / 2
            area = pdf.Rect(x, top, x + CROP_WIDTH, top + pix.height / DENSITY)
            page.insert_image(area, pixmap=pix)
            plan.table_detail = meta
            plan.crops.append(
                (bid, "table_detail", tuple(area), pix.digest.hex(), scale)
            )

    def finish(self, paper):
        count = len(self.pages)
        headings = heading_index(paper.blocks)
        locations = {}
        for i, plan in enumerate(self.trace):
            for bid in plan.ids:
                locations.setdefault(bid, i)
        # Retain native chapter hierarchy. A generated heading may otherwise
        # be a numbered item or a row in the source's printed contents.
        starts = {}
        for i, plan in enumerate(self.trace, 1):
            for source in plan.sources:
                starts.setdefault(source, i)
        outline = self.original.get_toc()
        if outline and all(
            page in starts and title.strip() for _, title, page in outline
        ):
            anchors = {
                (self.pages[dest - 1], "".join(text.casefold().split())): dest
                for _, text, dest in self.toc
            }
            self.toc = [
                [
                    level,
                    title,
                    anchors.get(
                        (page, "".join(title.casefold().split())), starts[page]
                    ),
                ]
                for level, title, page in outline
            ]
        tables = self.tables
        furniture = {
            b.id
            for b in paper.blocks
            if b.kind in ("folio", "watermark", "running_header")
        }
        for index, plan in enumerate(self.trace):
            self.add_table_detail(plan, self.out[index], tables, furniture)
        if not self.concise:
            detail_pages.sheets(self, paper, detail_label)
        appendix_start = len(self.out)
        if appendix_start > count:
            self.toc.append([1, "局部放大", count + 1])
        for plan in self.trace:
            for group in plan.sheets:
                item = group[0]
                page = self.out[item["page"] - 1]
                title = "分栏放大" if "split" in item else "横向放大"
                if "band" in item:
                    title += f"  {item['band'] + 1}/{len(item['cuts']) - 1}"
                    if item["band"] < len(item["cuts"]) - 2:
                        title += "  ·  下页继续"
                write(page, 16, 24, title, 11, INK)
                write(page, 191, 24, f"返回正文第 {item['body']} 页", 11, ACCENT)
                page.draw_line((16, 33), (304, 33), color=RULE, width=0.6)
                origins = "、".join(
                    str(n) for n in dict.fromkeys(r["source"] for r in group)
                )
                write(page, 16, 516, f"原文第 {origins} 页", 9, MUTED)
                if "split" not in item:
                    write(page, 177, 516, "请顺时针旋转手机阅读", 10, MUTED)
        if self.layout.originals:
            for index in range(len(self.original)):
                page = self.out.new_page(width=WIDTH, height=HEIGHT)
                write(page, EDGE, 23, f"原文 {index + 1}", 9, MUTED)
                page.show_pdf_page(
                    pdf.Rect(8, 35, WIDTH - 8, HEIGHT - 10), self.original, index
                )
                if index + 1 in starts:
                    write(page, WIDTH - 83, 23, "返回阅读版", 10, ACCENT)
                    page.insert_link(
                        {
                            "kind": pdf.LINK_GOTO,
                            "from": pdf.Rect(WIDTH - 100, 0, WIDTH, 35),
                            "page": starts[index + 1] - 1,
                        }
                    )
            self.toc.append([1, "原文对照", appendix_start + 1])
        for index, plan in enumerate(self.trace):
            page = self.out[index]
            label = self.edition_label
            if plan.sheets and not self.rewritten:
                page.draw_rect(
                    pdf.Rect(228, 6, 298, 29), color=None, fill=(0.94, 0.93, 1)
                )
                write(page, 241, 21, "点按放大", 11, ACCENT)
            else:
                write(page, WIDTH - EDGE - len(label) * 8, 24, label, 8, MUTED)
            if plan.header:
                _, text, slot = plan.header
                x = (WIDTH - head_width(text)) / 2 if slot == "center" else EDGE
                if slot == "wide":
                    x = min(x, HEADER_REGIONS[slot][1] - 3 - head_width(text))
                write(page, x, 24, text, 9, MUTED)
            if plan.watermark:
                text = plan.watermark[1]
                width = sum(glyph(c, False)[1] for c in text) * 9
                write(page, (WIDTH - width) / 2, 24, text, 9, MUTED)
            if plan.journal_page:
                write(page, 130, HEIGHT - 15, f"刊页 {plan.journal_page}", 9, MUTED)
            for k, source in enumerate(plan.sources):
                prefix = ("上段 · ", "下段 · ")[k] if plan.break_y else ""
                write(
                    page,
                    EDGE + 112 * k,
                    HEIGHT - 15,
                    f"{prefix}原文第 {source} 页",
                    9,
                    ACCENT if self.layout.originals else MUTED,
                )
                if self.layout.originals:
                    page.insert_link(
                        {
                            "kind": pdf.LINK_GOTO,
                            "from": pdf.Rect(
                                112 * k, HEIGHT - 34, 112 * k + 110, HEIGHT
                            ),
                            "page": appendix_start + source - 1,
                        }
                    )
            for _, source_page, box in self.trace[index].citations:
                page.insert_link(
                    {
                        "kind": pdf.LINK_GOTO,
                        "from": box,
                        "page": appendix_start + source_page - 1,
                    }
                )
            for _, title, printed, box in self.trace[index].contents:
                targets = headings.get((printed, title), ())
                if len(targets) != 1 or targets[0] not in locations:
                    raise ConversionError("目录条目无法定位到唯一标题。")
                page.insert_link(
                    {
                        "kind": pdf.LINK_GOTO,
                        "from": box,
                        "page": locations[targets[0]],
                    }
                )
            for box, target in detail_pages.forward(plan):
                detail_pages.goto(page, box, target)
            write(page, WIDTH - 68, HEIGHT - 15, f"{index + 1} / {count}", 9, MUTED)
        if self.toc:
            self.out.set_toc(self.toc)

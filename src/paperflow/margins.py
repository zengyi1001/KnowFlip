"""Identify recurring page furniture using text, position and sequence together."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import groupby

# Require matching delimiters on both sides. A minus sign alone can be data.
FOLIO = re.compile(
    r"(?:(?P<dash>[-–—]) *(?P<boxed>[1-9][0-9]{0,4}) *(?P=dash)|"
    r"(?P<prefix>[0-9]{5,7}[-–])?(?P<number>[1-9][0-9]{0,4}))"
)


@dataclass(frozen=True)
class PageNumber:
    index: int
    x: float
    y: float
    style: str
    offset: int
    length: int
    separated: bool


def page_number(page, items, index):
    """Require a longer sequence for inset, decorated or off-centre numbers."""
    if len(items) < 2:
        return None
    rect, kind, text = items[-1]
    if kind not in ("paragraph", "heading") or not (match := FOLIO.fullmatch(text)):
        return None
    x = (rect.x0 + rect.x1) / (2 * page.rect.width)
    y = rect.y0 / page.rect.height
    style = match["dash"] or match["prefix"] or ""
    number = int(match["boxed"] or match["number"])
    if not style and 1900 <= number <= 2099:
        return None  # Sequences of years are also common in tabular data.
    original = (
        not style
        and y > 0.92
        and (abs(x - 0.5) < 0.02 or (y > 0.96 and (x < 0.15 or x > 0.85)))
    )
    if original:
        gap = 8 if y <= 0.96 else 0
    elif (
        y >= 0.86
        and abs(x - 0.5) < 0.04
        and rect.height <= 18
        and (y >= 0.90 or (not style and number == page.number + 1))
    ):
        gap = 12
    else:
        return None
    clearance = rect.y0 - max(r.y1 for r, _, _ in items[:-1])
    separated = clearance > gap
    if not separated and (
        original or clearance < 3 or style or number != page.number + 1
    ):
        return None
    return PageNumber(
        index + len(items) - 1,
        x,
        y,
        style,
        number - page.number,
        3 if original else 4,
        separated,
    )


def running_title(page, items):
    """An isolated title, separate from existing paired title/page headers."""
    if len(items) < 2:
        return None
    rect, kind, text = items[0]
    if (
        kind not in ("paragraph", "heading")
        or not 4 <= len(text) <= 70
        or not 0.012 <= rect.y0 / page.rect.height <= 0.075
        or rect.height > 16
        or rect.width > page.rect.width * 0.8
        or not re.fullmatch(r"[A-Za-z一-鿿][A-Za-z一-鿿0-9 ,&:’'·–-]+", text)
        or any(
            r.y0 < rect.y1 + 14 and not (k == "figure" and r.y0 >= rect.y1 - 0.2)
            for r, k, _ in items[1:]
        )
        or not any(
            k in ("paragraph", "heading", "figure", "facsimile", "formula", "caption")
            and (k not in ("paragraph", "heading") or not FOLIO.fullmatch(value))
            for _, k, value in items[1:]
        )
    ):
        return None
    # A figure's crop box can touch the header and its smaller type can
    # affect the page's heading threshold. Neither can establish a run.
    strong = kind == "paragraph" and all(r.y0 >= rect.y1 + 14 for r, _, _ in items[1:])
    return (
        text,
        round(rect.x0),
        round(rect.y0),
        round(rect.x1),
        round(rect.y1),
    ), strong


class Margins:
    def __init__(self):
        self.numbers = {}
        self.titles = defaultdict(dict)

    def observe(self, page, items, index):
        if number := page_number(page, items, index):
            self.numbers[page.number] = number
        if title := running_title(page, items):
            key, strong = title
            self.titles[key][page.number] = (index, strong)

    def matches(self, n, candidate):
        # An inset page number close to the last line is only credible in
        # a longer run of aligned physical page numbers with clear gaps.
        length = candidate.length if candidate.separated else 7
        for start in range(n - length + 1, n + 1):
            group = [self.numbers.get(j) for j in range(start, start + length)]
            if not all(
                row is not None
                and row.style == candidate.style
                and row.offset == candidate.offset
                and abs(row.y - candidate.y) < (0.01 if candidate.separated else 0.002)
                and abs(row.x - candidate.x) < (0.02 if candidate.separated else 0.005)
                for row in group
            ):
                continue
            if sum(row.separated for row in group) >= min(3, length):
                return True
        return False

    def apply(self, blocks):
        for n, f in self.numbers.items():
            if self.matches(n, f):
                blocks[f.index] = replace(blocks[f.index], kind="folio")
        for sequence in self.titles.values():
            # Use only consecutive pages, with at least four consecutive
            # unambiguous matches in the same run. Never bridge a missing page.
            for _, run in groupby(enumerate(sequence), key=lambda row: row[1] - row[0]):
                matches = [sequence[n] for _, n in run]
                if any(
                    strong and len(list(group)) >= 4
                    for strong, group in groupby(matches, key=lambda pair: pair[1])
                ):
                    for index, _ in matches:
                        blocks[index] = replace(blocks[index], kind="running_header")

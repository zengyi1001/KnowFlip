"""Local layout evidence for numbered items, before heading classification."""

import re

import pymupdf as pdf

from .contents import LEADER

MARKER = re.compile(r"^([1-9]\d{0,2})[.．]\s+\S")


def list_starts(blocks, body):
    """Return the identities of lines beginning a supported enumeration.

    PDF text blocks can contain just the first line of an item, or combine
    several items. Inspect physical rows before classifying any single block.
    A marker alone (including a section number) is never sufficient.
    """
    if body <= 0:
        return set()
    lines = [
        (line, group)
        for group, block in enumerate(blocks)
        for line in block["lines"]
        if line["dir"] == (1, 0) and line["spans"]
    ]
    lines.sort(key=lambda pair: pair[0]["bbox"][1])
    starts = set()
    previous = {}
    for i, (line, group) in enumerate(lines):
        spans = line["spans"]
        first = spans[0]
        if (
            first["flags"] & pdf.TEXT_FONT_BOLD
            or not 0.9 * body <= first["size"] <= 1.08 * body
        ):
            continue
        text = "".join(s["text"] for s in spans).strip()
        marker = MARKER.match(text)
        if not marker or LEADER.search(text):
            continue
        x, y, *_ = line["bbox"]
        number = int(marker[1])
        # Keep nearby columns independent. A gap of many lines or a reset
        # starts a new run. A decimal subsection does not match MARKER.
        column = int(x / (0.25 * body))
        prior = max(
            (
                p
                for key in (column - 1, column, column + 1)
                if (p := previous.get(key)) and abs(p[0] - x) <= 0.25 * body
            ),
            key=lambda p: p[3],
            default=None,
        )
        previous[column] = (x, y, number, i)
        if (
            not prior
            or prior[2] + 1 != number
            or not 0.8 * body <= y - prior[1] <= 8 * body
        ):
            continue
        j = prior[3]
        lead, old_group = lines[j]
        # Require a shared compact text block, hanging continuation, or
        # an indented run following a lead-in. Avoid pairs of left-aligned
        # independent headings separated by ordinary body text.
        compact = old_group == group and y - prior[1] < 1.7 * body

        # Either item may wrap. A short section name followed by a
        # first-line paragraph indent is insufficient evidence.
        def wraps(idx):
            left, top, right, _ = lines[idx][0]["bbox"]
            if right - left < 14 * body:
                return False
            for row, _ in lines[idx + 1 : idx + 7]:
                x0, y0, x1, _ = row["bbox"]
                if y0 - top > 1.8 * body:
                    break
                if (
                    0.8 * body <= y0 - top
                    and abs(x0 - left) <= 3 * body
                    and x1 - x0 >= 2 * body
                ):
                    return x0 - left >= 0.65 * body
            return False

        introduced = any(
            0 <= x - row["bbox"][0] <= 3 * body
            and 0.8 * body <= prior[1] - row["bbox"][1] <= 2.5 * body
            and row["spans"][-1]["text"].rstrip().endswith((":", "："))
            for row, _ in lines[max(0, j - 6) : j]
        )
        if compact or introduced or id(lead) in starts or wraps(j) or wraps(i):
            starts.update((id(lead), id(line)))
    return starts

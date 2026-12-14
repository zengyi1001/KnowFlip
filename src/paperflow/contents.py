"""Identify printed contents only when a later heading confirms title and page."""

import re
from collections import defaultdict
from dataclasses import replace

LEADER = re.compile(r"(?:(?:[.．·]\s*){4,}|(?:…\s*){2,})(?P<number>[1-9][0-9]{0,2})$")


def heading_index(blocks):
    index = defaultdict(list)
    for block in blocks:
        if block.kind == "heading" and block.anchor:
            index[block.anchor.page, block.text].append(block.id)
    return index


def recognize_contents(blocks):
    """Remove decorative leaders only. Preserve literal titles and printed numbers."""
    headings = heading_index(blocks)
    for block in blocks:
        if (
            block.kind in ("paragraph", "heading")
            and block.anchor
            and len(block.text) <= 512
            and (match := LEADER.search(block.text))
        ):
            title = block.text[: match.start()].rstrip()
            number = match["number"]
            if (
                title
                and len(title) <= 150
                and int(number) > block.anchor.page
                and len(headings.get((int(number), title), ())) == 1
            ):
                block = replace(block, kind="contents_entry", text=f"{title} {number}")
        yield block

"""Attach extractive evidence for discretionary ASCII hyphens, before PDF rendering."""

import re

from .reading import lexical_hyphens, normalize

BREAK = re.compile(r"(?<=[a-z])-\n(?=[a-z])")


def trace_quote(raw, reflowed, sentence):
    """Align a full block, tolerating only spacing and physical word breaks."""
    target = "".join(reflowed.split())
    phrase = "".join(sentence.split())
    start = target.find(phrase)
    if not phrase or start < 0 or target.find(phrase, start + 1) >= 0:
        return None
    positions = []
    joins = []
    for index, char in enumerate(raw):
        if char.isspace():
            continue
        if target.startswith(char, len(positions)):
            positions.append(index)
        elif BREAK.match(raw, index):
            joins.append(index)
        else:
            return None
    if len(positions) != len(target):
        return None
    left = positions[start]
    right = positions[start + len(phrase) - 1] + 1
    offsets = [i - left for i in joins if left < i < right]
    if offsets:
        return {"quote": raw[left:right], "joins": offsets}


def attach_traces(paper, original, study):
    rows = [*study["evidence"], *study["removed"]]
    for row in study["removed"]:
        rows.extend(row.get("support", ()))
    if not rows:
        return
    blocks = {b.id: b for b in paper.blocks if BREAK.search(b.text)}
    if not blocks:
        return
    sources = {b.id: b.source_ids[0] for b in original.blocks}
    keep = lexical_hyphens(paper)
    for row in rows:
        block = blocks.get(sources.get(row["id"].rsplit(":", 1)[0]))
        if block and block.anchor.page == row["page"]:
            text = normalize(block.text, keep_hyphens=keep)
            trace = trace_quote(block.text, text, row["text"])
            if trace:
                row["line_break_trace"] = trace

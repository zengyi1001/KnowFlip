"""Recover disconnected math components before any study text is selected."""

from dataclasses import replace
from itertools import groupby, pairwise

import pymupdf as pdf

from . import Block, SourceAnchor
from .math_flow import clear_edges
from .parser import TEXT_FLAGS, block_text, touches_rect
from .reading import normalize
from .script_pairs import contains, detached_join, script_boxes

FLOW = {"paragraph", "list_item", "math_context"}
INK = FLOW | {"formula", "facsimile"}


def detached_edges(blocks):
    for a, b in pairwise(blocks):
        if (
            a.kind in FLOW
            and b.kind in FLOW
            and a.anchor.page == b.anchor.page
            and a.has_scripts
            and b.has_scripts
            and detached_join(a.text, b.text)
        ):
            yield a, b


def split_rows(block, lines, neighbors):
    """Keep intact rows outside the join in the text layer, never as study candidates."""
    if (
        block.kind != "paragraph"
        or not 2 <= len(lines) <= 48
        or any(line["dir"] != (1, 0) or not line["spans"] for line in lines)
        or block_text(lines) != block.text
    ):
        return [block]
    groups = []
    for line in lines:
        box = pdf.Rect(line["bbox"])
        if groups and (
            box.y0 < groups[-1][0].y1 - 1
            or groups[-1][1][-1]["spans"][-1]["text"].rstrip().endswith(("-", "\xad"))
        ):
            groups[-1][0].include_rect(box)
            groups[-1][1].append(line)
        else:
            groups.append((box, [line]))
    out = []
    for _, items in groupby(
        groups, key=lambda g: any(touches_rect(g[0], r) for r in neighbors)
    ):
        rect = pdf.Rect()
        rows = []
        for box, pieces in items:
            rect.include_rect(box)
            rows.extend(pieces)
        text = block_text(rows)
        out.append(
            replace(
                block,
                id=f"{block.id}-part{len(out)}",
                kind="math_context",
                text=text,
                anchor=SourceAnchor(block.anchor.page, tuple(rect)),
            )
        )
    if len(out) < 2 or "\n".join(b.text for b in out) != block.text:
        return [block]
    return out


def seeds_for(blocks, source_blocks, edges):
    boxes = [pdf.Rect(b.anchor.bbox) for b in blocks]
    positions = {b.id: i for i, b in enumerate(blocks)}
    seeds = set()
    for parts in script_boxes(source_blocks):
        if any(contains(r, parts[0] | parts[1] | parts[2]) for r in boxes):
            continue
        owners = [{i for i, r in enumerate(boxes) if contains(r, p)} for p in parts]
        if all(owners):
            group = set.union(*owners)
            seeds.add((min(group), max(group)))
    for a, b in edges:
        left, right = positions[a.source_ids[0]], positions[b.source_ids[0]]
        if right == left + 1 and touches_rect(boxes[left], boxes[right]):
            seeds.add((left, right))
    return seeds


def regions(blocks, seeds):
    """Close each seed over overlapping source rows, never a disjoint column."""
    boxes = [pdf.Rect(b.anchor.bbox) for b in blocks]
    done = -1
    for start, end in sorted(seeds):
        if end <= done:
            continue
        rect = pdf.Rect()
        members = set()
        pending = {start}
        while pending:
            for i in pending:
                rect.include_rect(boxes[i])
            members.update(pending)
            pending = {
                i
                for i, r in enumerate(boxes)
                if i not in members and touches_rect(rect, r)
            }
        first, last = min(members), max(members)
        if (
            end not in members
            or first <= done
            or last - first + 1 != len(members)
            or len(members) > 16
            or rect.height > 420
            or any(b.kind not in INK or not b.text for b in blocks[first : last + 1])
        ):
            continue
        yield first, last, rect
        done = last


def recover_math(source, paper, original, pages):
    by_page = {}
    for a, b in detached_edges(original.blocks):
        by_page.setdefault(a.anchor.page, []).append((a, b))
    output, changes = [], []
    with pdf.open(stream=source, filetype="pdf") as doc:
        for n, group in groupby(paper.blocks, key=lambda b: b.anchor.page):
            blocks = list(group)
            if n not in pages:
                output.extend(blocks)
                continue
            page = doc[n - 1]
            if page.rotation:
                page.remove_rotation()
            source_blocks = page.get_textpage(flags=pdf.TEXTFLAGS_WORDS).extractDICT()[
                "blocks"
            ]
            if not 2 <= len(blocks) <= 512:
                output.extend(blocks)
                continue
            seeds = seeds_for(blocks, source_blocks, by_page.get(n, ()))
            originals = {
                tuple(r["bbox"]): r["lines"]
                for r in page.get_text("dict", flags=TEXT_FLAGS)["blocks"]
                if "lines" in r
            }
            pieces = [[b] for b in blocks]
            original_runs = list(regions(blocks, seeds))
            for start, end, _ in original_runs:
                for i in range(start, end + 1):
                    block = blocks[i]
                    neighbors = [
                        pdf.Rect(blocks[j].anchor.bbox)
                        for j in range(start, end + 1)
                        if j != i
                    ]
                    pieces[i] = split_rows(
                        block, originals.get(block.anchor.bbox, ()), neighbors
                    )
            offsets = []
            flat = []
            for part in pieces:
                offsets.append(len(flat))
                flat.extend(part)
            parent = {b.id: blocks[i] for i, part in enumerate(pieces) for b in part}
            whole = blocks
            blocks = flat
            narrowed = {
                (offsets[first] + len(pieces[first]) - 1, offsets[last])
                for first, last in seeds
            }
            runs = list(regions(blocks, narrowed))
            # A marker hidden in the empty part of a long paragraph may fall
            # outside the narrowed row. Recheck all measured triples, including
            # those that did not cause the initial warning.
            triples = (a | b | c for a, b, c in script_boxes(source_blocks))
            lost = any(
                any(contains(rect, box) for _, _, rect in original_runs)
                and not any(contains(rect, box) for _, _, rect in runs)
                and not any(contains(pdf.Rect(b.anchor.bbox), box) for b in blocks)
                for box in triples
            )
            if lost or any(
                not any(a <= i <= j <= z for a, z, _ in runs) for i, j in narrowed
            ):
                blocks = whole
                parent = {b.id: b for b in whole}
                runs = original_runs
            cursor = 0
            for first, last, rect in runs:
                run = blocks[first : last + 1]
                output.extend(blocks[cursor:first])
                block = Block(
                    run[0].id,
                    "formula",
                    "\n".join(b.text for b in run),
                    anchor=SourceAnchor(n, tuple(rect)),
                    formula_clip=clear_edges(page, rect),
                )
                output.append(block)
                changes.append(
                    {
                        "page": n,
                        "id": block.id + ".1",
                        "bbox": list(rect),
                        "blocks": [parent[b.id].id for b in run],
                        "paragraph_chars": sum(
                            len(normalize(b.text))
                            for b in run
                            if parent[b.id].kind == "paragraph"
                        ),
                    }
                )
                cursor = last + 1
            output.extend(blocks[cursor:])
    return replace(paper, blocks=tuple(output)), changes

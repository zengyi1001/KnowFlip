"""Reversible proof folding in the reading stream, with the full originals attached."""

import re
from dataclasses import replace

from . import Block
from .quality import require

START = re.compile(r"^(?:Proof\.|证明[。:：])(?:\s|$|(?=[一-鿿]))")
END = re.compile(r"[□∎]\s*$")
BOUNDARY = re.compile(
    r"^(?:Theorem|Definition|Proof|Corollary|Lemma|Proposition|Remark|Example|Claim|Algorithm)\b|^(?:定义|定理|引理|推论|证明|例题|算法)",
    re.IGNORECASE,
)


def fold_proofs(paper, report, reserved=()):
    """Only fold a consecutive, delimited, single-proof span. Never cut a source box."""
    require(report["layout"]["originals"], "收起证明需要附上原文对照。")
    study = report["study"]
    protected = {
        x["id"].rsplit(":", 1)[0] for x in study["evidence"] + study["removed"]
    }
    protected.update(uid.rsplit(":", 1)[0] for uid in study["restored"])
    protected.update(c["block"] for c in study["chapters"])
    protected.update(uid.rsplit(":", 1)[0] for uid in reserved)
    blocks = paper.blocks
    recovered = {r["id"]: r["paragraph_chars"] for r in report.get("math_recovery", ())}

    def end_of_proof(start):
        first = blocks[start]
        if not START.match(first.text) or (
            start and first.source_ids == blocks[start - 1].source_ids
        ):
            return None
        for j in range(start, min(len(blocks), start + 64)):
            b = blocks[j]
            if (
                b.kind
                not in ("paragraph", "formula", "math_context", "facsimile", "folio")
                or (b.kind == "facsimile" and not b.text)
                or b.id in protected
                or b.anchor.page - first.anchor.page > 3
                or (j > start and BOUNDARY.match(b.text))
                or re.search(
                    r"(?:^|[.。]\s*)(?:Theorem|Definition|Corollary|Lemma|Proposition)\s+\d",
                    b.text,
                )
            ):
                return None
            if "□" in b.text or "∎" in b.text:
                if (
                    not END.search(b.text)
                    or len(re.findall("[□∎]", b.text)) != 1
                    or (
                        j + 1 < len(blocks) and blocks[j + 1].source_ids == b.source_ids
                    )
                ):
                    return None
                # Include an immediately trailing folio when the end page
                # would otherwise consist solely of that page number.
                if (
                    b.anchor.page != first.anchor.page
                    and j + 1 < len(blocks)
                    and blocks[j + 1].kind == "folio"
                    and blocks[j + 1].anchor.page == b.anchor.page
                ):
                    return j + 2
                return j + 1
        return None

    out = []
    spans = []
    i = 0
    while i < len(blocks):
        end = end_of_proof(i)
        if not end or sum(len(b.text) for b in blocks[i:end]) < 100:
            out.append(blocks[i])
            i += 1
            continue
        group = blocks[i:end]
        first = group[0]
        a, b = first.anchor.page, group[-1].anchor.page
        pages = str(a) if a == b else f"{a}–{b}"
        note = Block(
            first.id + ".proof",
            "proof_note",
            f"展开证明  ·  原文第 {pages} 页",
            first.source_ids,
            first.anchor,
        )
        out.append(note)
        spans.append(
            {
                "id": note.id,
                "page": a,
                "end_page": b,
                "blocks": [block.id for block in group],
                "body_chars": sum(
                    len(block.text)
                    if block.kind in ("paragraph", "math_context")
                    else recovered.get(block.id, 0)
                    for block in group
                ),
                "label": note.text,
            }
        )
        i = end
    # Expanding every marker must reconstruct exactly the entire verified short edition.
    lookup = {block.id: block for block in blocks}
    original_ids = {span["id"]: span["blocks"] for span in spans}
    restored = [
        lookup[idx] for block in out for idx in original_ids.get(block.id, [block.id])
    ]
    require(tuple(restored) == blocks, "证明折叠后无法还原原文次序。")
    study["proofs"] = spans
    study["folded_chars"] = sum(item["body_chars"] for item in spans)
    return replace(paper, blocks=tuple(out))

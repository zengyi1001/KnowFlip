"""Model inputs in reading order. Only verified paragraph spans can be cited."""

import json
import re

from .study import Sentence, printable, split

# Leave room for the private bridge envelope under its 64 KiB limit.
MAX_BYTES = 62000
MAX_CHAPTERS = 4
MAX_TERMS = 28


def size(data):
    return len(json.dumps(data, ensure_ascii=False).encode())


def inputs(original, plan, options, supported):
    refs = {}
    chapters = []
    for i, body in enumerate(plan.study_bodies):
        rows = []
        refs[i] = {}
        for block in body:
            if block.kind == "paragraph":
                for n, text in enumerate(split(block.text)):
                    sentence = Sentence(block, text, n)
                    row = {"text": text}
                    if not supported(sentence):
                        plan.unverified.add(block.anchor.page)
                    elif len(text) <= 450 and printable(text):
                        key = len(refs[i])
                        row["id"] = key
                        refs[i][key] = sentence
                    rows.append(row)
            elif (
                block.kind
                in ("heading", "list_item", "caption", "recovered_text", "math_context")
                and block.text
                and block is not body[0]
            ):
                rows.append({"text": block.text})
        plan.chapter_ids[i] = tuple(s.uid for s in refs[i].values())
        plan.chapters[i]["candidates"] = len(refs[i])
        if refs[i]:
            chapters.append(
                {
                    "id": i,
                    "title": plan.chapters[i]["title"][:120],
                    "sentences": rows,
                    "summary": options.summaries,
                    "cards": options.flashcards,
                }
            )
    # Share the paper's framing across batches. Exclude the author/address block.
    context = {
        "title": original.title[:200],
        "outline": [c["title"][:80] for c in plan.chapters[:40]],
    }
    if plan.abstract_blocks:
        context["abstract"] = " ".join(
            b.text for b in plan.abstract_blocks if b.kind == "paragraph"
        )[:1800]
    elif chapters:
        first = plan.study_bodies[0][0]
        abstract = []
        active = False
        for block in original.blocks:
            if block.id == first.id:
                break
            if re.match(r"^(abstract\b|摘\s*要)", block.text, re.IGNORECASE):
                active = True
            elif block.kind == "heading":
                active = False
            if active and block.kind == "paragraph":
                abstract.append(block.text)
        context["abstract"] = " ".join(abstract)[:1800]
    if chapters:
        context["opening"] = " ".join(r["text"] for r in chapters[0]["sentences"][:5])[
            :720
        ]
        context["closing"] = " ".join(
            r["text"] for r in chapters[-1]["sentences"][-5:]
        )[-720:]
    return context, chapters, refs


def attach_paper_guide(calls, plan, refs, supported, *, independent=False):
    """Make a bounded evidence packet, even when all chapters require splitting."""
    abstract = []
    for block in plan.abstract_blocks:
        if block.kind == "paragraph":
            for i, text in enumerate(split(block.text)):
                s = Sentence(block, text, i)
                if (
                    12 <= len(text) <= 450
                    and printable(text)
                    and supported(s)
                    and not re.search(r"https?://", text)
                ):
                    abstract.append(s)
    groups = [("Abstract", abstract)]
    for i, chapter in enumerate(plan.chapters):
        body = [
            s
            for s in refs[i].values()
            if len(s.text) >= 12 and s.block not in plan.abstract_blocks
        ]
        if body:
            groups.append((chapter["title"][:80], body))
    # Do not turn the abstract alone into a purported whole-paper overview.
    if not abstract or len(groups) < 2:
        return {}
    available = [b for b in calls if isinstance(b, dict) and b.get("chapters")]
    if independent:
        available = [{}]
    if not available:
        return {}
    batch = min(available, key=size)
    sections = [{"title": title, "passages": []} for title, _ in groups]
    room = min(14000, MAX_BYTES - size(batch)) - size({"paper_guide": sections}) - 100
    selected = {}
    # Each round draws from the opening, closing, then interior of a section.
    # IDs are distinct from the per-chapter sentence numbers.
    for n in range(max(len(rows) for _, rows in groups)):
        for j, (_, rows) in enumerate(groups):
            if n >= len(rows):
                continue
            index = n // 2 if n % 2 == 0 else -(n // 2 + 1)
            s = rows[index]
            key = 10000 + len(selected)
            row = {"id": key, "text": s.text}
            cost = size(row) + 2
            if cost > room:
                continue
            room -= cost
            selected[key] = s
            passages = sections[j]["passages"]
            passages.insert((n + 1) // 2, row)
        if room < 40:
            break
    if not sections[0]["passages"]:
        return {}
    sections = [s for s in sections if s["passages"]]
    if len(sections) < 2:
        return {}
    # Prefer the earliest call that can carry the same coverage.
    batch = next(
        b for b in available if size({**b, "paper_guide": sections}) <= MAX_BYTES
    )
    batch["paper_guide"] = sections
    if independent:
        calls.insert(0, batch)
    return selected


def parts(chapter, limit):
    """Keep every row in order, or skip a chapter that cannot fit safely."""
    groups = []
    group = []
    used = 0
    for row in chapter["sentences"]:
        cost = size(row) + 2
        if cost > limit:
            return []
        if used + cost > limit:
            groups.append(group)
            group, used = [], 0
        group.append(row)
        used += cost
    if group:
        groups.append(group)
    return groups


def batches(context, chapters, terms):
    """Yield whole-chapter calls, or one ordered group of long-section calls."""
    base = {"paper": context}
    if any(c["summary"] for c in chapters):
        base["summary_requirements"] = (
            "请综合本章全文，用中文说明核心问题、作者观点、理由和适用条件。"
        )
    pending = []
    offset = 0

    def ready():
        nonlocal offset
        batch = {**base, "chapters": pending.copy()}
        pending.clear()
        room = MAX_BYTES - size(batch) - 20
        for term in terms[offset : offset + MAX_TERMS]:
            room -= size(term) + 2
            if room < 0:
                break
            batch.setdefault("terms", []).append(term)
            offset += 1
        return batch

    for chapter in chapters:
        if pending and (
            len(pending) == MAX_CHAPTERS
            or size({**base, "chapters": [*pending, chapter]}) > MAX_BYTES
        ):
            yield ready()
        if size({**base, "chapters": [chapter]}) <= MAX_BYTES:
            pending.append(chapter)
            continue
        groups = parts(chapter, MAX_BYTES - size(base) - 1500)
        if groups:
            yield [
                {
                    **base,
                    "chapters": [
                        {
                            **chapter,
                            "sentences": group,
                            "part": i + 1,
                            "total": len(groups),
                        }
                    ],
                }
                for i, group in enumerate(groups)
            ]
    if pending:
        yield ready()
    for n in range(offset, len(terms), MAX_TERMS):
        yield {"terms": terms[n : n + MAX_TERMS]}

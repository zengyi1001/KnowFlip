"""Find text-only pointers grounded in a numbered figure or table."""

import re
from collections import defaultdict

LABEL = r"(?P<kind>Table|Fig(?:ure)?\.?|图|表)\s*(?P<number>[1-9]\d{0,2})(?!\d)"
CAPTION = re.compile(LABEL, re.IGNORECASE)
TITLE = re.compile(r"(?:[:：|]\s*|\.\s+)([^（(\s].*)")
# Full sentences only. A claim, comparison, panel or quantitative modifier
# cannot be discarded just because the same display number occurs nearby.
POINTER = re.compile(
    r"(?:(?:We (?:present|show|report|summarize) (?:our|the|these) results in |"
    r"(?:(?:Our|The|These) results|The (?P<topic>descriptive statistics|summary statistics)) "
    r"are (?:presented|shown|reported|summarized|depicted) in )" + LABEL + r"\.)",
    re.IGNORECASE,
)
ZH_POINTER = re.compile(
    r"(?:实验|试验)?结果(?:见|如|汇总于|列于)" + LABEL + r"(?:所示)?。"
)


def key(match):
    return (
        "table" if match["kind"].lower() in ("table", "表") else "figure",
        match["number"],
    )


OVERVIEW = re.compile(
    r"(?:An overview of (?:the|our) (?P<object>model|system|architecture|method|framework) "
    r"is (?:depicted|shown|presented) in |(?:The|Our) "
    r"(?P<subject>model|system|architecture|method|framework) overview is (?:shown|presented) in )"
    + LABEL
    + r"\.",
    re.IGNORECASE,
)
ZH_OVERVIEW = re.compile(
    r"(?P<object>模型|系统|架构|方法|框架)(?:概览|概述)(?:见|如)"
    + LABEL
    + r"(?:所示)?。"
)


def overview(text):
    if m := OVERVIEW.fullmatch(text):
        return key(m), (m["object"] or m["subject"]).casefold() + " overview"
    if m := ZH_OVERVIEW.fullmatch(text):
        return key(m), text[:4]


def overview_support(blocks, index, caption, title, identity, split):
    """A figure can float above the section it introduces. Stay on that
    page, stop at other displays and require a literal caption title."""
    if identity[0] != "figure":
        return
    short = re.split(r"\. |。", title, maxsplit=1)[0].rstrip(".").casefold()
    for block in blocks[index + 1 : index + 6]:
        if (
            not block.anchor
            or block.anchor.page != caption.anchor.page
            or block.kind
            not in (
                "heading",
                "paragraph",
            )
        ):
            return
        if block.kind == "heading":
            continue
        sentences = list(split(block.text))
        if any(key(m) != identity for m in CAPTION.finditer(block.text)):
            return
        if not sentences or not (ref := overview(sentences[0])):
            continue
        if (
            ref == (identity, short)
            and len(sentences) >= 2
            and not pointer(sentences[1])
            and not re.search(
                r"\b(?:panel|row|column|left|right|above|below)\b|左图|右图|上图|下图",
                block.text,
                re.IGNORECASE,
            )
        ):
            yield f"{block.id}:1", (caption.id,)
        return


# Floats may precede the paragraph by several blocks. A numeric match by
# itself cannot say which experiment a short pointer is referring to.
FLOAT_RESULT = re.compile(
    r"(?:The (?:experimental results|results of (?:this|the) experiment) "
    r"are (?:shown|illustrated|reported|presented|summarized|plotted) in "
    + LABEL
    + r"\.)",
    re.IGNORECASE,
)
ACTIVE_RESULT = re.compile(
    LABEL + r" (?:contains|shows|summarizes|presents|reports) (?:the|our) results\.",
    re.IGNORECASE,
)
STATISTICS = re.compile(
    r"(?P<subject>数据集|样本|语料库)(?:相关|的)?统计(?:情况|信息)?(?:如|见)"
    + LABEL
    + r"(?:所示)?。"
)
PANEL = re.compile(
    r"\b(?:panels?|rows?|columns?|left|right|above|below)\b|左图|右图|上图|下图|子图|分图",
    re.IGNORECASE,
)


DISPLAY_DEPENDENCY = re.compile(
    r"^(?:The (?:figure|table|plot|chart)\b|As (?:shown|seen) there|Therein\b|图中|表中|由图|由表|该图|该表)",
    re.IGNORECASE,
)


DISPUTED = re.compile(
    r"\b(?:no|not(?! only\b[^.!?]*\bbut\b)|never|unlike|except|rather|neither|without|whether|denies)\b|并非|不含|不包括|不涉及",
    re.IGNORECASE,
)


def floating_pointer(text):
    if match := FLOAT_RESULT.fullmatch(text) or ACTIVE_RESULT.fullmatch(text):
        return key(match), ""
    if (match := STATISTICS.fullmatch(text)) and key(match)[0] == "table":
        return key(match), match["subject"] + "统计"


def title_phrases(text):
    # Require adjacent words, not a bag of frequent scientific terms.
    return {
        m[1].casefold()
        for m in re.finditer(
            r"(?=(?<![\w-])([a-zA-Z][a-zA-Z-]{3,} [a-zA-Z][a-zA-Z-]{3,})(?![\w-]))",
            text,
        )
        if not set(m[1].lower().split()).intersection(
            {
                "with",
                "from",
                "this",
                "that",
                "these",
                "their",
                "using",
                "results",
                "experimental",
                "experiment",
                "experiments",
                "model",
                "models",
                "method",
                "methods",
                "figure",
                "table",
            }
        )
    }


def attached(image, caption):
    if image.kind != "figure" or image.anchor.page != caption.anchor.page:
        return False
    a, _, b, bottom = image.anchor.bbox
    x, top, y, _ = caption.anchor.bbox
    return (
        -2 <= top - bottom <= 24
        and min(b, y) - max(a, x) >= 0.5 * min(b - a, y - x) > 0
    )


def floating_support(blocks, index, identity, title, split, labels):
    """Require an attached caption plus a separate, surviving sentence."""
    caption = blocks[index]
    if not index or not attached(blocks[index - 1], caption) or PANEL.search(title):
        return
    name = re.split(r"\. |。", title, maxsplit=1)[0].rstrip(".")
    subjects = title_phrases(name)
    if labels.count(identity) != 1:
        return
    others = len(labels) > 1
    run = []
    for offset, b in enumerate(blocks[index + 1 : index + 16], index + 1):
        if b.anchor.page != caption.anchor.page:
            break
        if b.kind != "paragraph":
            run = []
            continue
        parts = list(split(b.text))
        for j, text in enumerate(parts):
            uid = f"{b.id}:{j + 1}"
            before = run[-10:]
            run.append((uid, text))
            ref = floating_pointer(text)
            if not ref or ref[0] != identity or PANEL.search(b.text) or len(parts) < 2:
                continue
            next_text = parts[j + 1] if j + 1 < len(parts) else ""
            if (
                not next_text
                and offset + 1 < len(blocks)
                and blocks[offset + 1].kind == "paragraph"
            ):
                next_text = blocks[offset + 1].text
            if DISPLAY_DEPENDENCY.match(next_text):
                continue
            if ref[1]:
                if (
                    not others
                    and name == ref[1]
                    and j
                    and ref[1][:-2] in before[-1][1]
                    and not DISPUTED.search(before[-1][1])
                ):
                    yield uid, (caption.id, before[-1][0])
                continue
            if j + 1 == len(parts) or pointer(parts[j + 1]):
                continue
            # With competing displays or locators, do not lose the only
            # association. Require the same explicit locator elsewhere.
            if others or ACTIVE_RESULT.fullmatch(text) or CAPTION.search(next_text):
                if basis := repeated_locator(blocks, offset, identity, name, split):
                    yield uid, (caption.id, basis)
                continue
            if DISPUTED.search(next_text):
                continue
            if subjects.intersection(title_phrases(next_text)) and next_text.endswith(
                "."
            ):
                yield uid, (caption.id, f"{b.id}:{j + 2}")
                continue
            for prior_id, prior in reversed(before):
                if CAPTION.search(prior) or DISPUTED.search(prior):
                    break
                if subjects.intersection(title_phrases(prior)) and prior.endswith("."):
                    yield uid, (caption.id, prior_id)
                    break


def repeated_locator(blocks, index, identity, name, split):
    # Require two title words in the clause with the actual printed
    # reference, not a panel, comparison, bare number or a second pointer.
    names = {s.casefold() for s in re.findall(r"\b[A-Za-z][A-Za-z-]{4,}\b", name)}
    names.difference_update(
        {
            "results",
            "these",
            "other",
            "experiment",
            "experiments",
            "shown",
            "figure",
            "table",
            "about",
            "experimental",
            "summary",
        }
    )
    for b in blocks[index + 1 : index + 4]:
        if b.kind != "paragraph" or b.anchor.page != blocks[index].anchor.page:
            break
        for j, text in enumerate(split(b.text)):
            if (
                pointer(text)
                or PANEL.search(text)
                or not text.endswith(".")
                or DISPUTED.search(text)
            ):
                continue
            for clause in re.split(r"[,;]", text):
                for label in CAPTION.finditer(clause):
                    if (
                        key(label) != identity
                        or not clause[: label.start()].endswith("(")
                        or not clause[label.end() :].startswith(")")
                    ):
                        continue
                    terms = set(
                        re.findall(
                            r"\b[A-Za-z][A-Za-z-]{4,}\b",
                            clause[: label.start()].lower(),
                        )
                    )
                    if len(terms & names) >= 2:
                        return f"{b.id}:{j + 1}"


def pointer(text):
    if match := POINTER.fullmatch(text):
        return key(match), (match["topic"] or "").casefold()
    if match := ZH_POINTER.fullmatch(text):
        return key(match), ""
    return overview(text) or floating_pointer(text)


def display_support(blocks, split, printable):
    """A retained caption must be unique and physically attached to its display."""
    captions = defaultdict(list)
    labels = defaultdict(list)
    for i, b in enumerate(blocks):
        if b.kind not in ("caption", "facsimile") or not (
            match := CAPTION.match(b.text)
        ):
            continue
        suffix = b.text[match.end() :]
        identity = key(match)
        if b.kind == "caption":
            captions[identity].append((i, suffix))
        if TITLE.fullmatch(suffix):
            labels[b.anchor.page, identity[0]].append(identity)
    for identity, matches in captions.items():
        if len(matches) != 1:
            continue
        i, suffix = matches[0]
        caption = blocks[i]
        title = TITLE.fullmatch(suffix)
        if not title or not printable(caption.text):
            continue
        yield from floating_support(
            blocks,
            i,
            identity,
            title[1],
            split,
            labels[caption.anchor.page, identity[0]],
        )
        # One display and one caption in either order, with no intervening
        # paragraph, section boundary, page break or second display.
        for step in (-1, 1):
            j = i + step
            if not 0 <= j < len(blocks) or blocks[j].kind not in (
                "figure",
                "facsimile",
            ):
                continue
            page = caption.anchor.page
            if blocks[j].anchor.page != page:
                continue
            if j == i - 1 and blocks[j].kind == "figure":
                yield from overview_support(
                    blocks, i, caption, title[1], identity, split
                )
            for n in (i - step, j + step):
                if not 0 <= n < len(blocks):
                    continue
                block = blocks[n]
                if block.kind != "paragraph" or block.anchor.page != page:
                    continue
                sentences = list(split(block.text))
                if len(sentences) < 2 or not any(not pointer(t) for t in sentences):
                    continue
                if any(key(m) != identity for m in CAPTION.finditer(block.text)):
                    continue
                if re.search(
                    r"\b(?:panel|row|column|left|right|above|below)\b|左图|右图|上图|下图",
                    block.text,
                    re.IGNORECASE,
                ):
                    continue
                for index, text in enumerate(sentences):
                    ref = pointer(text)
                    if ref is None or overview(text) or floating_pointer(text):
                        continue
                    label, topic = ref
                    if label != identity:
                        continue
                    if topic and topic != title[1].rstrip(".").casefold():
                        continue
                    yield f"{block.id}:{index + 1}", (caption.id,)

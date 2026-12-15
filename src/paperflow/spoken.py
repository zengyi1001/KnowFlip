"""Conservative transcript display edits. The timed recognition stays immutable."""

import re
from collections import defaultdict
from functools import lru_cache

HAN = r"[一-鿿]"
TERM = re.compile(r"[一-鿿]{3,15}")
# Only explicit credits, named works and standalone list items. Never use the
# rest of the description as transcript text or as an LLM prompt.
CREDITS = re.compile(
    r"(?:作者|嘉宾|主持人|主播|主讲人|受访者)[：:]\s*([一-鿿]{3,4})(?=$|[\s，。、（(])",
    re.MULTILINE,
)
WORK = re.compile(r"《([一-鿿]{3,15})》")
PERSON = re.compile(r"(?:^|[，、：\s])([一-鿿]{3})(?:回忆录|自传|传记)")
LIST = re.compile(r"(?m)^\s*[-*•]\s+([一-鿿]{4,15})[ \t]*$")
FILLER = re.compile(r"(^|[，。！？；])呃+[，、](?=[一-鿿]{2})")
STUTTER = re.compile(
    r"(^|[，。！？；]|然后|因为|就是|比如说|所以)([我你他她它])\2+(?=[一-鿿])"
)
RESTART = re.compile(
    r"(^|[，。！？；])(然后|因为|或者|这个|那个|就是|所以)\2+(?=[一-鿿])"
)
ADVERB = re.compile(r"(^|[，。！？；我你他她它]|的时候|然后)就{2,}(?=[一-鿿])")
QUOTES = re.compile('[“”「」『』《》"]')


def protected_lines(lines):
    """Skip whole cues touching a quotation, including across cue breaks."""
    closing = {"“": "”", "「": "」", "『": "』", "《": "》", '"': '"'}
    stack = []
    for _, text in lines:
        protected = bool(stack)
        for mark in QUOTES.findall(text):
            protected = True
            if stack and stack[-1] == mark:
                stack.pop()
            elif mark in closing:
                stack.append(closing[mark])
        yield protected


def terms(notes):
    if not isinstance(notes, str):
        return []
    return list(
        dict.fromkeys(
            word
            for pattern in (CREDITS, PERSON, WORK, LIST)
            for word in pattern.findall(notes[:24000])
        )
    )[:80]


def replacements(known, lines):
    if not known:
        return {}
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError:
        return {}

    @lru_cache(maxsize=4096)
    def sounds(word):
        return tuple(lazy_pinyin(word, style=Style.TONE3, neutral_tone_with_five=True))

    # Require the same initial character, the same pronunciation including
    # tones and one substitution (including a repeated given name). Abstain on ties.
    index = defaultdict(set)
    for word in known:
        index[word[0], len(word)].add(word)
    by_initial = defaultdict(set)
    for c, n in index:
        by_initial[c].add(n)
    candidates = defaultdict(set)
    for _, line in lines:
        for i, ch in enumerate(line):
            for n in by_initial.get(ch, ()):
                word = line[i : i + n]
                if not TERM.fullmatch(word) or len(word) != n or word in known:
                    continue
                for target in index[ch, n]:
                    if sounds(word) == sounds(target):
                        candidates[word].add(target)
    mapping = {}
    for word, matches in candidates.items():
        if len(matches) != 1:
            continue
        target = next(iter(matches))
        changes = sum(x != y for x, y in zip(target, word, strict=True))
        if changes == 1 or (
            len(word) == 3 and word[1] == word[2] and target[1] == target[2]
        ):
            mapping[word] = target
    return mapping


def arrange(lines, known):
    protected = list(protected_lines(lines))
    mapping = replacements(
        known, (line for i, line in enumerate(lines) if not protected[i])
    )
    matcher = (
        re.compile("|".join(sorted(mapping, key=len, reverse=True)))
        if mapping
        else None
    )
    output = []
    edits = []
    applied = {}

    def replace(match):
        word = match[0]
        applied[word] = mapping[word]
        return mapping[word]

    for i, (t, raw) in enumerate(lines):
        if protected[i]:
            output.append([t, raw])
            continue
        text = raw
        if matcher:
            text = matcher.sub(replace, text)
        if re.search(HAN, text):
            text = re.sub(r"(?<=[一-鿿])[,﹐]\s*(?=[一-鿿])", "，", text)
            text = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿])", "", text)
            text = FILLER.sub(r"\1", text)
            text = RESTART.sub(r"\1\2", text)
            text = STUTTER.sub(r"\1\2", text)
            text = ADVERB.sub(r"\1就", text)
            text = re.sub(
                r"(?<=[一-鿿])(?=[a-zA-Z])|(?<=[a-zA-Z])(?=[一-鿿])", " ", text
            )
        if raw != text:
            edits.append(i)
        output.append([t, text])
    return output, {"edited": edits, "names": applied}

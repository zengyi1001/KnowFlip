"""Build a source-bound whole-paper view before any chapter proposes deletions."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from itertools import pairwise

from . import study as st
from .argument import ARGUMENT, RUN_DEPENDENCY, SERIES, ZH_SERIES
from .salience import tokens

ROLES = ("question", "claim", "reason", "evidence", "limit")
QUESTION = re.compile(
    r"\b(?:problem|challenge|research question|we ask|aims? to|objective|goal|gap|investigate)\b|问题|挑战|目标|目的|探讨|研究动机",
    re.IGNORECASE,
)
METHOD = re.compile(
    r"\b(?:we (?:use|develop|derive|design|construct|build|apply)|method|approach|protocol|strategy|based on|reason|because|therefore|proof)\b|方法|采用|推导|因为|所以|论证",
    re.IGNORECASE,
)
LIMIT = re.compile(
    r"\b(?:limitations?|fails?|failed|cannot|restricted to|only if|counterexample|exception|remains? (?:unclear|unknown|open))\b|局限|限制|前提|反例|例外|不适用|尚不|未能|失败",
    re.IGNORECASE,
)
DATA = re.compile(
    r"\b(?:(?:experiments?|case study|evaluation|measurements?|results?) (?:shows?|substantiates?|indicates?|confirms?|demonstrates?|reveals?)|we (?:observed|measured|found|achieved)|achieves?|outperforms?)\b|(?:实验|测量|实证|结果|观察)(?:结果)?(?:表明|显示|发现)|观察到|测得",
    re.IGNORECASE,
)
BACKLINK = re.compile(
    r"\b(?:earlier|previously|above|aforementioned|rel(?:y|ies) on|depends? on|recall|as (?:shown|described|noted)|using the|based on the|according to|this (?:example|observation|case)|that (?:example|observation|case))\b|前文|上述|前述|如前|基于|依据|依赖|上文|前面|据此|该例|这一例|先前",
    re.IGNORECASE,
)
CONCLUSION = re.compile(
    r"\b(?:abstract|conclusions?|summary|limitations?|concluding remarks)\b|摘要|结论|局限|总结",
    re.IGNORECASE,
)


SCOPE = re.compile(
    r"\b(?:our (?:study|results?|experiments?|analysis|data|findings|method)|this (?:study|work|paper|experiment)|"
    r"evidence|generaliz\w*|validity|applicability|limitation of|sample size|our evaluation)\b|本研究|本工作|本文|我们的|样本|推广|适用范围",
    re.IGNORECASE,
)


def rhetorical_role(text):
    if re.search(
        r"\b(?:would|future|we plan to)\b|未来|有待", text, re.IGNORECASE
    ) and not LIMIT.search(text):
        return ""
    if re.search(
        r"\bwe (?:propose|introduce|present|develop|formalize)\b|本文提出|我们提出",
        text,
        re.IGNORECASE,
    ):
        return "claim"
    if LIMIT.search(text):
        return "limit"
    if QUESTION.search(text):
        return "question"
    if re.search(
        r"\bwe (?:use|used|apply|employ|train|evaluate|conduct|perform|compare|design|implement)\b|采用|我们使用|我们通过|我们设计",
        text,
        re.IGNORECASE,
    ):
        return "reason"
    if st.MEASURED.search(text) or DATA.search(text):
        return "evidence"
    if st.RESULT.search(text):
        return "claim"
    if METHOD.search(text) or ARGUMENT.search(text):
        return "reason"
    return ""


@dataclass
class PaperMap:
    title: str
    rows: dict
    chapter: dict
    headings: dict
    samples: dict
    dependencies: dict
    scanned: int
    core: dict = field(default_factory=dict)
    selected: set = field(default_factory=set)

    @cached_property
    def multi_part(self):
        return len(set(self.chapter.values())) > 1 or len(self.rows) > 64

    @property
    def model_selected(self):
        return bool(self.selected)

    def role(self, uid):
        text = self.rows[uid].text
        role = rhetorical_role(text)
        if role == "limit" and not SCOPE.search(text) and self.has_scope:
            return ""
        return role

    @cached_property
    def has_scope(self):
        return any(
            LIMIT.search(self.rows[u].text) and SCOPE.search(self.rows[u].text)
            for u in self.samples.values()
        )

    @property
    def protected(self):
        return set(self.core.values()) | set(self.dependencies)

    def overview(self):
        return {
            "title": self.title,
            "chapters": [
                {
                    "heading": self.headings[ch],
                    "sentences": [
                        [n, self.role(uid), self.rows[uid].text]
                        for n, uid in self.samples.items()
                        if self.chapter[uid] == ch
                    ],
                }
                for ch in dict.fromkeys(self.chapter[u] for u in self.samples.values())
            ],
        }

    def bind(self, answer):
        if (
            type(answer) is not dict
            or set(answer) != set(ROLES)
            or any(
                type(n) is not int or (n and n not in self.samples)
                for n in answer.values()
            )
        ):
            raise ValueError
        chosen = {
            role: self.samples[n]
            for role, n in answer.items()
            if n and self.role(self.samples[n]) == role
        }
        if chosen:
            self.core.update(chosen)
            self.selected.update(chosen)

    def context(self, uid):
        # Give the local judge the paper's intent and the current chapter.
        # All quotations have passed source alignment. No generated summaries.
        if uid not in self.chapter:
            return {}
        ch = self.chapter[uid]
        quotes = {}
        for role, origin in self.core.items():
            if origin not in quotes:
                quotes[origin] = role
        local = next(
            (
                self.rows[u].text
                for u in self.samples.values()
                if self.chapter[u] == ch
                and u != uid
                and u not in quotes
                and self.role(u)
            ),
            None,
        )
        return {
            "title": self.title,
            "chapter": self.headings[ch],
            "chapter_reference": local,
            "core": [[role, self.rows[u].text] for u, role in quotes.items()],
        }

    def audit(self):
        def source(uid):
            s = self.rows[uid]
            return {"id": uid, "page": s.block.anchor.page, "text": s.text}

        return {
            "scanned": self.scanned,
            "aligned": len(self.rows),
            "chapters": len(set(self.chapter.values())),
            "represented": len({self.chapter[u] for u in self.samples.values()}),
            "sample_count": len(self.samples),
            "sample_ids": list(self.samples.values()),
            "model_selected": self.model_selected,
            "selected_roles": sorted(self.selected),
            "core": {role: source(uid) for role, uid in self.core.items()},
            "dependencies": [
                {"id": u, "needed_by": v} for u, v in self.dependencies.items()
            ],
        }


def dependencies(rows, chapter, words):
    """Look backwards across chapter boundaries, including long-distance evidence."""
    by_word = defaultdict(list)
    runs = []
    links = {}
    for uid, s in rows.items():
        if RUN_DEPENDENCY.search(s.text) or re.search(
            r"\b(?:individual|per[- ]run|single) (?:runs?|trials?|measurements?)\b|逐次|各次实验",
            s.text,
            re.IGNORECASE,
        ):
            for target in runs:
                links.setdefault(target, uid)
            runs.clear()
        if SERIES.fullmatch(s.text) or ZH_SERIES.fullmatch(s.text):
            runs.append(uid)
        if BACKLINK.search(s.text):
            grams = set(pairwise(tokens(s.text)))
            hits = Counter()
            for word in sorted(words[uid]):
                if len(by_word[word]) <= 32:
                    hits.update(by_word[word])
            for target, n in hits.most_common(8):
                if (
                    n >= 2
                    and chapter[uid] != chapter[target]
                    and (
                        n >= 4
                        or not grams.isdisjoint(pairwise(tokens(rows[target].text)))
                    )
                ):
                    links.setdefault(target, uid)
        for word in words[uid]:
            if len(by_word[word]) <= 32:
                by_word[word].append(uid)
    return links


def analyze(paper, bodies, supported):
    """Index every available paragraph, including front matter skipped by chapters()."""
    body_of = {b.id: body[0].id for body in bodies for b in body}
    headings = {
        body[0].id: body[0].text[:120] if body[0].kind == "heading" else "正文"
        for body in bodies
    }
    headings[None] = "前言与摘要"
    rows = {}
    chapter = {}
    sections = defaultdict(list)
    scanned = 0
    for s, _, _ in st.context_rows(paper.blocks[: st.study_end(paper.blocks)]):
        scanned += 1
        if supported and not supported(s):
            continue
        rows[s.uid] = s
        ch = body_of.get(s.block.id)
        chapter[s.uid] = ch
        sections[ch].append(s.uid)
    words = {uid: set(tokens(s.text)) for uid, s in rows.items()}
    counts = Counter(w for group in words.values() for w in group)
    title = set(tokens(paper.title))
    links = dependencies(rows, chapter, words)
    # Pool several roles per chapter, then allocate space round-robin so that
    # a long introduction cannot displace the conclusion.
    ranked = {}
    roles = {}
    for ch, ids in sections.items():
        terms = title | set(tokens(headings[ch]))
        scored = []
        for uid in ids:
            t = rows[uid].text
            if (
                not (12 <= len(t) <= 420 and st.complete(t))
                or st.NAVIGATION.fullmatch(t)
                or SERIES.fullmatch(t)
                or ZH_SERIES.fullmatch(t)
            ):
                continue
            role = rhetorical_role(t)
            roles[uid] = role
            score = (
                4 * bool(role)
                + 3 * bool(st.RESULT.search(t))
                + 5 * bool(role == "limit" and SCOPE.search(t))
                + 4
                * bool(
                    re.search(
                        r"\bwe (?:propose|introduce|present|identify|implement|address)|case study (?:shows|substantiates)|本文提出|我们提出",
                        t,
                        re.IGNORECASE,
                    )
                )
                + 2 * bool(role == "evidence" and re.search(r"\d", t))
                - 2 * bool(st.CITATION_MARKER.search(t))
                + min(3, len(words[uid] & terms))
                + min(3, sum(counts[w] >= 3 for w in words[uid]) / 4)
                - 3 * bool(st.depends_on_previous(t))
                - 3 * bool(re.search(r"[_^]\(|[∃∀∫]", t))
            )
            scored.append((uid, score))
        scored.sort(key=lambda x: -x[1])
        # Include interior passages of long chapters as well as their opening.
        # Prefer distinct roles, then fill remaining slots with high-ranked text.
        segment = {uid: k // 64 for k, uid in enumerate(ids)}
        by_segment = {}
        by_role = {}
        for uid, _ in scored:
            by_segment.setdefault(segment[uid], uid)
            if roles[uid]:
                by_role.setdefault(roles[uid], uid)
        ranked[ch] = (
            list(
                dict.fromkeys(
                    [
                        next(iter(by_role.values()), scored[0][0]),
                        *by_segment.values(),
                        *by_role.values(),
                        *(uid for uid, _ in scored),
                    ]
                )
            )
            if scored
            else []
        )
    pool = []
    remaining = 9000
    order = sorted(
        ranked, key=lambda ch: not (ch is None or CONCLUSION.search(headings[ch]))
    )
    # First cover all parts of the argument. Use the remaining bytes to improve
    # representation in longer chapters instead of sending full pages repeatedly.
    for rank in range(32):
        for ch in order:
            ids = ranked[ch]
            if rank >= len(ids) or rank >= 5 + len(sections[ch]) // 64:
                continue
            uid = ids[rank]
            cost = len(rows[uid].text.encode()) + (
                len(headings[ch].encode()) if rank == 0 else 0
            )
            if cost <= remaining:
                pool.append(uid)
                remaining -= cost
    selected = set(pool)
    samples = dict(enumerate((uid for uid in rows if uid in selected), 1))
    view = PaperMap(paper.title[:160], rows, chapter, headings, samples, links, scanned)
    for uid in pool:
        if role := view.role(uid):
            view.core.setdefault(role, uid)
    return view


def distant_match(i, rows, sources, words, by_word, view):
    """Only earlier, strongly overlapping text can support a cross-chapter cut."""
    s = sources[i]
    if (
        not view
        or s.uid not in view.chapter
        or len(words[i]) < 4
        or st.depends_on_previous(s.text)
        or CONCLUSION.search(view.headings[view.chapter[s.uid]])
        or rhetorical_role(s.text) in ("question", "claim", "limit")
    ):
        return None
    hits = Counter()
    for word in sorted(words[i]):
        if len(by_word[word]) <= 64:
            hits.update(by_word[word])
    best = None
    for j, count in hits.most_common(12):
        if (
            j >= i
            or count < 4
            or count * 3 < 2 * len(words[i])
            or rows[i][1] == rows[j][1]
            or sources[j].uid not in view.chapter
            or view.chapter[s.uid] == view.chapter[sources[j].uid]
            or st.depends_on_previous(sources[j].text)
            or not st.complete(sources[j].text)
        ):
            continue
        score = (
            count,
            len(set(pairwise(tokens(s.text))) & set(pairwise(tokens(sources[j].text)))),
            j,
        )
        best = max(best, score) if best else score
    return best

"""Local, deterministic sentence selection. Similarity supplies context, not entailment."""

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from itertools import combinations

# Common discourse words must not create a spurious topic match.
FUNCTION = frozenset(
    [
        "the",
        "this",
        "that",
        "these",
        "those",
        "from",
        "there",
        "some",
        "into",
        "their",
        "them",
        "have",
        "has",
        "had",
        "been",
        "being",
        "for",
        "with",
        "about",
        "more",
        "than",
        "such",
        "other",
        "section",
        "sections",
        "chapter",
        "paper",
        "study",
        "here",
        "above",
        "below",
        "following",
        "follows",
        "also",
        "then",
        "can",
        "may",
        "our",
        "are",
        "was",
        "were",
        "and",
        "which",
        "what",
        "where",
        "how",
        "given",
        "give",
        "gives",
        "one",
        "each",
        "all",
        "will",
        "next",
        "very",
        "both",
        "two",
        "three",
        "they",
        "when",
        "its",
        "through",
    ]
)


def tokens(text):
    for word in re.findall(r"[a-zA-Z]{3,}|[一-鿿]{2,}", text.lower()):
        if word in FUNCTION:
            continue
        if word[0].isascii():
            yield (
                word[:-1]
                if len(word) > 4
                and word.endswith("s")
                and not word.endswith(("ss", "is", "us"))
                else word
            )
        else:
            yield from (word[i : i + 2] for i in range(len(word) - 1))


@dataclass(frozen=True)
class Context:
    anchors: tuple
    coverage: float
    importance: float
    repeated: int


def contexts(rows):
    """Section graph with IDF-weighted edges and local evidence selection.

    Bound memory and time even on documents without headings. Windows overlap
    so a support sentence on the far side of a window boundary is not lost.
    """
    for start in range(0, len(rows), 64):
        left = max(0, start - 12)
        subset = rows[left : start + 76]
        if len(subset) < 3:
            continue
        yield from rank(subset, start - left, start - left + 64)


def rank(rows, lo, hi):
    terms = [tuple(tokens(s.text)) for s in rows]
    sets = [set(t) for t in terms]
    freq = Counter(w for words in sets for w in words)
    weights = {
        w: (1 + math.log((len(rows) + 1) / (n + 1))) ** 2 for w, n in freq.items()
    }

    def mass(words):
        return math.fsum(weights[w] for w in words)

    norms = [math.sqrt(mass(words)) or 1 for words in sets]
    grams = [set(zip(t, t[1:], t[2:])) for t in terms]
    graph = [{} for _ in rows]
    for i, j in combinations(range(len(rows)), 2):
        shared = sets[i] & sets[j]
        if shared:
            sim = mass(shared) / (norms[i] * norms[j])
            graph[i][j] = graph[j][i] = sim
    degree = [sum(neighbors.values()) or 1 for neighbors in graph]
    score = [1.0] * len(rows)
    for _ in range(12):
        score = [
            0.15 + 0.85 * sum(v * score[j] / degree[j] for j, v in neighbors.items())
            for neighbors in graph
        ]
    for i in range(lo, min(hi, len(rows))):
        # Greedily cover different parts of the candidate with up to two
        # independently retained context sentences in the same section.
        remaining = sets[i].copy()
        links = []
        repeated = set()
        for _ in range(2):
            gain, j = max(
                (
                    (
                        mass(remaining & sets[j])
                        / norms[j]
                        * (1 + 0.2 * score[j])
                        / (1 + abs(j - i) * 0.06),
                        j,
                    )
                    for j in graph[i]
                    if abs(j - i) <= 12
                ),
                default=(0, None),
            )
            if not gain:
                break
            links.append(rows[j].uid)
            remaining -= sets[j]
            repeated.update(grams[i] & grams[j])
        if links:
            yield (
                rows[i].uid,
                Context(
                    tuple(links),
                    1 - mass(remaining) / mass(sets[i]),
                    score[i],
                    len(repeated),
                ),
            )


FRAME = re.compile(
    r"\b(?:this (?:section|chapter|subsection)|the remainder|below|above|the following|we (?:now |next )?(?:turn|discuss|outline|review|explore|consider)|in (?:two|three|four|several) (?:respects|parts|ways|steps|stages|phases)|the (?:next|following) (?:section|chapter)|the argument|this discussion)\b|本节|本章|下文|接下来|以下",
    re.IGNORECASE,
)
ILLUSTRATION = re.compile(
    r"\b(?:for example|for instance|illustration|applications? (?:in|include)|such as|as an example|in practice|typically|commonly|traditionally|analogous to|by way of|like ours|as an analogy)\b|例如|比如|举例|常见的例子",
    re.IGNORECASE,
)
RISK = re.compile(
    r"\b(?:consequently|thresholds?|assumption|concludes?|conclusion|despite|observes?|demonstrates?|shows?|comparisons?|compares?|contrast|if|but|not|no|only|never|without|cannot|unless|except|however|because|since|although|when|while|so|hence|thus|therefore|provided|under|against|instead|always|neither|nor|before|after|fails?|limited|limits?|limitations?|risks?|safety|compared|observed|evidence|causes?|increases?|decreases?|results?|measured?|significant|conditions?|constraints?|claim|must|may|might|would|could|should|sufficient|unique|different|higher|lower|faster|slower|changed?|vary|fell|rose|declined?)\b|不|未|仅|因|但|条件|当|如果|风险|可能|实验|数据|变化|增加|减少|下降|高于|低于|局限|结论",
    re.IGNORECASE,
)

# Automatic decisions require an editorial predicate and no embedded claim.
# Candidates with unique material require an explicit, document-bound choice.
GUIDE = re.compile(
    r"(?:(?:the |an? )?[a-z -]{3,72} (?:is|are) (?:explained|discussed|outlined|reviewed|illustrated) (?:below|later)"
    r"|(?:the |one |a )[a-z -]{3,70} (?:carries|frames|motivates) (?:the |our )?(?:argument|discussion)"
    r"|we (?:now |next )?(?:turn to|move on to|return to|revisit) (?:the )?[a-z -]{4,74})\."
    r"|(?:下文|接下来)(?:我们)?(?:将)?(?:详细)?(?:解释|讨论|回顾|介绍)[一-鿿]{4,32}。",
    re.IGNORECASE,
)
SCOPE = re.compile(
    r"\b(?:which|where|who|whom|why|whether|how|that|from|to be|with|during|by|for|all|each|any|using|can|different|special|new|proves?|through|depends?|of the form)\b|在|由|按|当|与|对|从|到|至",
    re.IGNORECASE,
)


AUTO = "篇章过渡，保留同节相关原句"


def role(text, c):
    if (
        RISK.search(text)
        or len(text) < (12 if text.endswith("。") else 25)
        or c.importance > 1.65
    ):
        return
    if GUIDE.fullmatch(text) and not SCOPE.search(text) and c.coverage >= 0.22:
        return AUTO
    if re.search(
        r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b", text, re.IGNORECASE
    ):
        return
    if FRAME.search(text) and c.coverage >= 0.12:
        return "导读或回顾"
    if ILLUSTRATION.search(text) and c.coverage >= 0.1 and c.importance <= 1.05:
        return "举例或补充"
    if (
        len(text.split()) >= 7
        and c.coverage >= 0.42
        and (c.repeated or c.importance <= 1.05)
    ):
        return "主题重合"


def choice(digest, uid, text):
    return hashlib.sha256(f"{digest}|{uid}|{text}".encode()).hexdigest()[:32]

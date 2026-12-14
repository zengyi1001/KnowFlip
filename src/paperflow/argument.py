"""Evidence for omissions that change detail but preserve the argument."""

import re
from dataclasses import dataclass
from decimal import Decimal

from . import study as st


@dataclass(frozen=True)
class Candidate:
    index: int
    role: str
    anchors: tuple[str, ...]
    coverage: float = 0.0
    manual: bool = False

    @property
    def is_series(self):
        return self.role in ("runs", "runs_review")


# Repeated runs of the same metric only. Never infer that a list across
# populations, methods, time points or datasets consists of replicates.
VALUE = r"(?:100|[0-9]{1,2})(?:\.[0-9]{1,6})?%"
METRIC = r"accuracy|precision|recall|error rate"
ZH_METRIC = r"准确率|精确率|召回率|错误率"
SERIES = re.compile(
    rf"(?:the )?(?P<metric>{METRIC})(?: scores?| values?)? (?:across|for|in) (?:the )?(?P<count>[3-9]|three|four|five|six|seven|eight|nine) (?P<design>(?:independent )?(?:runs|trials|replicates)) (?:was|were) (?P<values>{VALUE}(?:, {VALUE}){{1,7}},? and {VALUE})\.",
    re.IGNORECASE,
)
ZH_SERIES = re.compile(
    rf"(?P<count>[3-9三四五六七八九])次(?P<design>(?:独立|重复)?实验)(?:中|的)?(?P<metric>{ZH_METRIC})分别为(?P<values>{VALUE}(?:[、，]{VALUE}){{1,7}}[、，和及]{VALUE})。"
)
AVERAGE = re.compile(
    rf"(?:the )?(?:mean|average) (?P<metric>{METRIC}) (?:across|for|in) (?:the )?(?P<count>[3-9]|three|four|five|six|seven|eight|nine) (?P<design>(?:independent )?(?:runs|trials|replicates)) was (?P<mean>{VALUE})(?:, (?:ranging from|with a range of) (?P<low>{VALUE}) to (?P<high>{VALUE}))?\.",
    re.IGNORECASE,
)
ZH_AVERAGE = re.compile(
    rf"(?P<count>[3-9三四五六七八九])次(?P<design>(?:独立|重复)?实验)(?:中|的)?平均(?P<metric>{ZH_METRIC})为(?P<mean>{VALUE})(?:，(?:范围为|最低为)(?P<low>{VALUE})(?:至|，最高为)(?P<high>{VALUE}))?。"
)
COUNTS = {
    name: i
    for group in (
        ["three", "four", "five", "six", "seven", "eight", "nine"],
        "三四五六七八九",
        "3456789",
    )
    for i, name in enumerate(group, 3)
}


def replicate(series, summary):
    """Return a role only when a neighbouring aggregate numerically checks out."""
    values = SERIES.fullmatch(series) or ZH_SERIES.fullmatch(series)
    if not values:
        return None
    avg = AVERAGE.fullmatch(summary) or ZH_AVERAGE.fullmatch(summary)
    if not avg or any(
        values[k].lower() != avg[k].lower() for k in ("metric", "design")
    ):
        return None
    n = COUNTS[values["count"].lower()]
    data = [Decimal(x[:-1]) for x in re.findall(VALUE, values["values"])]
    if (
        n != len(data)
        or n != COUNTS[avg["count"].lower()]
        or max(data) > 100
        or sum(data) != n * Decimal(avg["mean"][:-1])
    ):
        return None
    if avg["low"] is None:
        return "runs_review"
    if min(data) == Decimal(avg["low"][:-1]) and max(data) == Decimal(avg["high"][:-1]):
        # For three values, the reader can also recover the middle value.
        # Longer series may hide the distribution even with matching extrema.
        return "runs" if n == 3 or min(data) == max(data) else "runs_review"
    return None


TRANSITION = re.compile(
    r"(?:(?:the )?(?:rest|remainder) of (?:this|the) (?:chapter|section|paper) (?:covers|discusses|presents|builds|describes|examines|reviews)|"
    r"we (?:will )?(?:now |next |then )?(?:turn (?:our attention )?to|move on to|return to|proceed to|begin with|take up|revisit|discuss|outline|describe|give|present|examine)|"
    r"(?:this|the following) (?:subsection|section|chapter) (?:discusses|outlines|reviews|presents|examines|gives|takes up|develops)|"
    r"let us (?:now )?(?:turn to|consider|discuss)|(?:next|in what follows), we (?:turn to|consider|discuss|examine)) [a-z -]{3,100}\."
    r"|(?:下文|接下来|下面|随后|本节|本章)(?:，)?(?:我们)?(?:将|再|来)?(?:简要|详细|进一步)?(?:转向|回到|介绍|讨论|考察|回顾|说明)[一-鿿]{2,28}。",
    re.IGNORECASE,
)
SUPPLEMENT = re.compile(
    r"^(?:for (?:example|instance|illustration)|as (?:an example|an illustration)|historically|traditionally|as an aside), |^(?:例如|比如|举例来说|顺便一提|从历史上看)[，、]",
    re.IGNORECASE,
)
RISK = re.compile(
    r"\b(?:why|how|whether|that|who|which|where|when|despite|although|instead|except|but|unlike|failure|consequence\w*|assumption\w*|first|second|last|before|after|future|plan|claim|argue|show|prove|demonstrate|new|novel|better|worse|higher|lower|difference|variance|variability|outliers?|trend|spread|instability|fluctuation\w*|respectively)\b|"
    r"为何|如何|是否|首先|其次|最后|之前|之后|尽管|但是|相比|认为|主张|结果|表现|差异|方差|波动|异常|离群|稳定性|趋势|分别",
    re.IGNORECASE,
)


ARGUMENT = re.compile(
    r"\b(?:bottom[- ]up|top[- ]down|from the (?:bottom|top)|step by step|in order|"
    r"by (?:induction|contradiction|construction)|counterexample|justification|"
    r"premise|rationale|hypothesis|limitation|reasoning|insight|perspective|"
    r"open (?:research )?(?:question|problem)|remain(?:s)? (?:unclear|unknown)|unresolved|sequences?|steps?|interleav\w*|preced\w*|in turn|in parallel|in series|respectively|"
    r"the (?:two|three|former|latter)|both|either|neither|ordering|ordered|"
    r"(?:we|authors?) (?:believe|think|maintain|contend|argue|suggest|claim)|"
    r"in our (?:view|opinion)|consequently|implies|therefore|accordingly|thus|hence)\b|"
    r"次序|序列|步骤|并行|串行|前者|后者|自底向上|自顶向下|从上到下|从下到上|依次|顺序|逐步|反例|原因|思路|理由|观点|主张|认为|由此|因此|所以|因而|从而|故而|推导|推理",
    re.IGNORECASE,
)


def optional_role(sentence):
    """These are proposals, never permission to delete a claim or an inferential step."""
    text = sentence.text
    if (
        not st.complete(text)
        or sentence.block.has_scripts
        or sentence.block.has_paired_scripts
        or st.protected_tokens(text)
        or st.classify(sentence)[0] != "P1"
        or any(
            r.search(text)
            for r in (
                ARGUMENT,
                st.QUALIFIER,
                st.REASONING,
                st.LOGIC_MARKER,
                st.OBSERVATION,
                st.REVERSAL,
                st.CITATION_MARKER,
                RISK,
            )
        )
        or any(
            fn(text)
            for fn in (
                st.pointer,
                st.outline_topic,
                st.topics,
                st.retrospective,
                st.discussion_topics,
            )
        )
    ):
        return None
    if TRANSITION.fullmatch(text) and not re.search(
        r"\b(?:is|are|was|were|has|have|does|do|will|found|find|suggest|reveals?|shows?|indicates?|proves?|demonstrates?)\b",
        text,
        re.IGNORECASE,
    ):
        return "transition"
    if SUPPLEMENT.match(text) and re.fullmatch(r"[a-zA-Z一-鿿 ,.'’—–，。、-]+", text):
        return "supplement"
    # Unmarked background can be unique. Ask the model about its role only
    # after the repeat search failed, and never silently discard such prose.
    if (
        not st.IMPORTANT.search(text)
        and not st.REFERENCE_BACK.search(text)
        and (len(text.split()) >= 6 or re.search("[一-鿿]{8}", text))
    ):
        return "detail"
    return None


RUN_DEPENDENCY = re.compile(
    r"\b(?:spread|trends?|variance|variability|outliers?|deviations?|fluctuat\w*|unstable|stability|"
    r"extremes?|anomal\w*|significan\w*|thresholds?|exceptions?|(?:first|second|third|last|best|worst) (?:run|trial)|"
    r"(?:run|trial|replicate) [0-9]|individual (?:results|scores))\b|"
    r"方差|标准差|离群|波动|异常|显著|阈值|趋势|稳定性|单次|第.{1,4}次|最佳|最差",
    re.IGNORECASE,
)


def contextual(i, rows, sources):
    s, section, _ = rows[i]
    # No jumps over intervening filtered sentences, section or page breaks.
    neighbors = {
        j: sources[j]
        for j in (i - 1, i + 1)
        if j in sources
        and rows[j][1] == section
        and sources[j].block.anchor.page == s.block.anchor.page
        and st.complete(sources[j].text)
    }
    if SERIES.fullmatch(s.text) or ZH_SERIES.fullmatch(s.text):
        if s.block.has_scripts or s.block.has_paired_scripts:
            return None
        # Look beyond the immediate summary for subsequent analysis of the spread.
        if any(
            RUN_DEPENDENCY.search(other.text)
            for other, sec, _ in rows[max(0, i - 2) : i + 4]
            if sec == section and other.uid != s.uid
        ):
            return None
        matches = [
            (other.uid, role)
            for other in neighbors.values()
            if (role := replicate(s.text, other.text))
        ]
        if len(matches) == 1:
            anchor, role = matches[0]
            return Candidate(i, role, (anchor,), manual=role == "runs_review")
        return None
    role = optional_role(s)
    if (
        not role
        or i + 1 not in neighbors
        or (role != "transition" and i - 1 not in neighbors)
    ):
        return None
    return Candidate(
        i,
        role,
        tuple(row.uid for row in neighbors.values()),
        manual=role != "transition",
    )


def primary_evidence(body, sentences):
    """Prefer the matched summary over its run list for highlights and cards."""
    if not any(
        SERIES.fullmatch(s.text) or ZH_SERIES.fullmatch(s.text) for s in sentences
    ):
        return sentences
    rows = list(st.context_rows(body))
    known = {s.uid for s in sentences}
    sources = {i: r for i, (r, _, _) in enumerate(rows) if r.uid in known}
    secondary = set()
    for i, s in sources.items():
        if SERIES.fullmatch(s.text) or ZH_SERIES.fullmatch(s.text):
            match = contextual(i, rows, sources)
            if match and match.role == "runs":
                secondary.add(s.uid)
    return [s for s in sentences if s.uid not in secondary]

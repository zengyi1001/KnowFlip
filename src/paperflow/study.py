"""Local study aids. Always select evidence from the unmodified reading edition."""

import gzip
import json
import math
import re
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import groupby, islice
from pathlib import Path

from . import Block, ConversionError, Paper
from .display_refs import display_support, floating_pointer, pointer
from .editorial import (
    ADDRESSES,
    COMPARISON,
    DETAIL,
    DISCUSSION_EVIDENCE,
    NAMED_LIST,
    NEW_ACTION,
    OUTLINE_LEAD,
    PREVIEW,
    RESTATEMENT,
    ROMAN,
    ROMAN_TITLE,
    SCOPE,
    SECTION_OPENING,
    SECTION_TITLE,
    announces,
    detail_matches,
    discussion_topics,
    enumeration_basis,
    heading_support,
    matches_byline,
    named_outline,
    outline_matches,
    outline_number,
    outline_topic,
    recap_clauses,
    recap_matches,
    retrospective,
    section_reference,
    topics,
)
from .mobile import glyph
from .neural_terms import GLOSSES, gloss, neural_context
from .profile import DEFAULT_PROFILE
from .reading import continues_abbreviation
from .reading import protected as protected_tokens
from .salience import AUTO, choice, contexts, role


@dataclass(frozen=True)
class StudyOptions:
    vocabulary: bool = False
    summaries: bool = False
    concise: bool = False
    flashcards: bool = False

    def __post_init__(self):
        if any(type(value) is not bool for value in vars(self).values()):
            raise ConversionError("学习选项需要使用布尔值。")


@dataclass(frozen=True)
class Sentence:
    block: Block
    text: str
    index: int

    @property
    def uid(self):
        return f"{self.block.id}:{self.index + 1}"


@dataclass
class Plan:
    # Only local source IDs can be selected by a reviewer.
    terms: list = field(default_factory=list)
    answers: set = field(default_factory=set)
    reserved: set = field(default_factory=set)
    chapters: list = field(default_factory=list)
    decisions: dict = field(default_factory=dict)
    summaries: list = field(default_factory=list)
    cards: list = field(default_factory=list)
    restored: dict = field(default_factory=dict)
    removed: set = field(default_factory=set)
    paragraphs: list = field(default_factory=list)
    suggestions: list = field(default_factory=list)
    approved: dict = field(default_factory=dict)
    contextual: dict = field(default_factory=dict)
    cut_support: dict = field(default_factory=dict)
    numbered: dict = field(default_factory=dict)
    unverified: set = field(default_factory=set)
    chapter_paragraphs: set = field(default_factory=set)
    unaligned: set = field(default_factory=set)
    paper_map: object | None = None
    semantic: dict = field(default_factory=dict)
    semantic_stats: dict = field(default_factory=dict)
    paper_guide: dict | None = None
    abstract_blocks: tuple = ()
    study_bodies: list = field(default_factory=list)
    chapter_ids: list = field(default_factory=list)


@dataclass(frozen=True)
class Card:
    chapter: str
    question: str
    answer: str
    evidence: Sentence
    source: str = "local"
    supporting: tuple[Sentence, ...] = ()

    @property
    def pages(self):
        return list(
            dict.fromkeys(
                s.block.anchor.page for s in (self.evidence, *self.supporting)
            )
        )


# Short scientific senses that generic dictionaries often miss.
SPECIAL = {
    "harness": "运行框架、控制装置",
    "topology": "拓扑、连接结构",
    "underdeveloped": "尚不成熟的",
    "temporal": "时间上的",
    "spatial": "空间上的",
    "formalize": "形式化",
    "reclamation": "回收、再利用",
    "extensible": "可扩展的",
    "orchestration": "编排、协调",
    "deactivation": "停用",
    "activation": "激活",
    "commutativity": "可交换性",
    "mediation": "中介、调解",
    "calculus": "演算、微积分",
    "equivalence": "等价性",
    "instantiate": "实例化",
    "reactive": "响应式的",
    "observable": "可观测的",
    "plugin": "插件",
    "declaratively": "以声明方式",
    "deterministic": "确定性的",
    "predicate": "谓词",
    "semantics": "语义",
    "algorithmic": "算法的",
    "性能瓶颈": "限制整体性能的环节",
    "卷积": "将两个函数按相对位移加权叠加的运算",
    "神经网络": "由相互连接的计算单元构成的模型",
    "机器学习": "让模型从数据中学习规律的方法",
    "线粒体": "参与细胞能量代谢的细胞器",
    "光谱": "光按波长或频率展开后的分布",
    "光合作用": "利用光能合成有机物的过程",
    "量子纠缠": "多个粒子的量子状态无法独立描述的现象",
    "置信区间": "按指定置信水平估计总体参数的区间",
    "贝叶斯": "依据观测数据更新先验概率的统计方法",
    "渐近": "在极限过程中逐渐接近",
    "同态": "保持指定运算或结构的映射",
    "均值": "多个数值的平均值",
    "方差": "衡量数值偏离均值程度的量",
    "向量": "由多个有序分量组成的数学对象",
    "稀疏": "大部分分量为零或近于零",
    "嵌入": "将对象映射到向量空间中的表示",
    "归一化": "把数据转换到统一尺度的处理",
    "消融": "去除或禁用部分组件",
    "偏差": "估计结果与目标值的系统性差异",
    "spatiotemporal": "时空的",
    "composability": "可组合性",
    "coeffect": "余效应",
    "revertible": "可恢复的",
    "paradigm": "范式、典型模式",
    "canonical": "规范的、典型的",
    "idempotent": "幂等的",
    "concurrent": "并发的",
    "ephemeral": "短暂的",
    "stochastic": "随机的",
    "heterogeneous": "异质的、异构的",
    "reproducibility": "可复现性",
    "entropy": "熵",
    "orthogonal": "正交的",
    "robust": "稳健的",
    "scalability": "可扩展性",
    "latency": "延迟",
    "asymptotic": "渐近的",
    "algorithm": "算法",
    "heuristic": "启发式的",
    "embedding": "嵌入、嵌入表示",
    "granularity": "粒度",
    "convergence": "收敛",
    "gradient": "梯度",
    "inference": "推断、推理",
    "transformer": "变换器",
    "semantic": "语义的",
    "declarative": "声明式的",
    "invariant": "不变量",
    "nonlinear": "非线性的",
    "anisotropy": "各向异性",
    "eigenvalue": "特征值",
    "supernova": "超新星",
    "quasar": "类星体",
    "neural": "神经的",
    "旋臂": "旋涡星系中呈螺旋状的明亮结构",
    "密度波": "介质密度变化形成的波",
    "角速度": "单位时间内转过的角度",
    "坍缩": "物质向内收缩的过程",
    "熵": "衡量不确定性或无序程度的量",
    "幂等性": "多次执行与执行一次效果相同的性质",
    "梯度": "函数增长最快方向及其变化率的向量表示",
    "泛化": "将学到的规律用于新样本",
    "过拟合": "过度适应训练数据而难以适用于新数据",
    "异构": "组成部分具有不同结构",
    "鲁棒性": "面对干扰仍能保持性能的能力",
    "消融实验": "移除部分组件以检验其作用的实验",
    "自注意力": "基于同一序列中各位置的关联加权信息的机制",
    "反向传播": "从输出向前逐层计算梯度的方法",
    "时空": "时间与空间",
    "正交": "两个向量的内积为零",
    "并发": "多个任务在同一时段内推进",
    "可组合性": "将组件组合为更大系统的能力",
    "递归": "利用较小规模的同类问题求解",
}
CHINESE = re.compile(
    "|".join(sorted((k for k in SPECIAL if not k.isascii()), key=len, reverse=True))
)
ENGLISH = re.compile(r"(?<![A-Za-z])[A-Za-z]{5,28}(?![A-Za-z])")
REFERENCE = re.compile(
    r"(?:\d+\.?\s*)?(?:references|bibliography|参考文献)[:：]?", re.IGNORECASE
)
TOP = re.compile(
    r"^(?:第[零一二三四五六七八九十百\d]+章|[一二三四五六七八九十]+、|(?:chapter\s+)?\d{1,3}(?![.\d]\d)(?:[.、:：]\s*|\s+)|[IVX]+\.\s+)",
    re.IGNORECASE,
)
CONTENTS = re.compile(r"contents|table of contents|目\s*录", re.IGNORECASE)
RESULT = re.compile(
    r"\b(?:we (?:find|propose|introduce|show|prove|present|demonstrate|formalize)|results? (?:show|indicate|suggest)|conclude|therefore|outperforms?|defined as|improves?)\b|提出|证明|发现|结果|表明|说明|因此|结论|提高|降低|定义为",
    re.IGNORECASE,
)
QUALIFIER = re.compile(
    r"\b(?:not|no|never|without|only|unless|except|limitations?|however|cannot|limited|if|may|might|failed?)\b|不|未|仅|限制|局限|然而|但是|可能|除非|条件|风险|如果",
    re.IGNORECASE,
)
# Whole sentences only. A following clause may introduce a substantive claim.
NAVIGATION = re.compile(
    r"(?:(?:(?:this|the) (?:paper|article|chapter|section)|the (?:remainder|rest) of "
    r"(?:this|the) (?:paper|article|chapter|section)) is (?:organi[sz]ed|structured|arranged) as follows"
    r"|we (?:will )?(?:now )?(?:turn|move on|proceed) to the (?:next|following) (?:chapter|section))\."
    r"|(?:本[文章节](?:的?(?:其余|剩余)部分)?(?:的)?(?:结构|内容)?安排如下"
    r"|(?:接下来|下面|现在)(?:我们)?(?:进入|转到|转向)下一[章节])。",
    re.IGNORECASE,
)
FILLER = re.compile(
    r"^(?:for (?:example|instance)|as (?:mentioned|noted)|in other words|generally speaking|it is worth (?:noting|mentioning)|in this (?:section|chapter)|the rest of|例如|举例|换句话说|众所周知|值得注意的是|一般来说|下文|本章将|如前所述)",
    re.IGNORECASE,
)
STOP = {
    "about",
    "above",
    "after",
    "their",
    "there",
    "these",
    "those",
    "through",
    "which",
    "where",
    "other",
    "while",
    "would",
    "could",
    "should",
    "using",
    "first",
    "second",
    "under",
    "every",
    "following",
    "system",
    "different",
    "simple",
    "however",
    "between",
    "before",
    "given",
    "value",
    "because",
    "being",
    "therefore",
    "shown",
    "since",
    "still",
    "paper",
    "section",
    "called",
    "based",
    "often",
    "shall",
    "example",
    "study",
    "needs",
    "makes",
    "takes",
    "itself",
    "requires",
    "means",
    "another",
    "thing",
    "result",
    "results",
    "applies",
    "both",
    "either",
    "across",
    "instead",
    "cases",
    "single",
    "parts",
    "known",
    "several",
    "rather",
    "against",
    "level",
    "thereby",
    "whose",
    "along",
    "shortfall",
    "whereas",
    "differ",
    "leaving",
    "theorem",
    "definition",
    "premise",
    "shows",
    "mentioned",
}


TECHNICAL = {
    "instrumentation": "插桩、运行监测",
    "inversion": "反转、逆变换",
    "override": "覆盖、重写",
    "intercept": "拦截",
    "allocator": "分配器",
    "vacuous": "空泛的、无实质约束的",
    "reordering": "重排",
    "iterate": "迭代",
    "staleness": "过时、失效程度",
    "unread": "未读取的",
    "expressive": "表达能力强的",
    "reclaim": "回收",
    "monolithic": "单体式的",
    "compilation": "编译",
    "kernel": "内核、核心",
    "serialization": "序列化",
    "oriented": "面向某对象的",
    "injector": "注入器",
    "orchestrate": "编排、协调",
    "generality": "通用性、一般性",
    "programmatic": "以编程方式实现的",
    "dispatch": "分派、调度",
    "teardown": "清理、拆除",
    "readable": "可读取的、易读的",
    "inverse": "逆操作、逆元",
    "disabling": "禁用",
    "decidable": "可判定的",
    "categorically": "从范畴论角度",
    "semiring": "半环",
    "quotienting": "取商",
    "ergonomic": "便于使用的、符合人体工学的",
    "caveat": "注意事项、限制条件",
}


@lru_cache(maxsize=1)
def dictionary():
    with gzip.open(
        Path(__file__).with_name("data") / "glosses.json.gz", "rt", encoding="utf8"
    ) as f:
        return {**json.load(f), **SPECIAL}


@lru_cache(maxsize=1)
def chinese_terms():
    return {
        part
        for gloss in dictionary().values()
        for part in gloss.split("、")
        if 2 <= len(part) <= 6
    }


def key_fragment(text, match):
    # A word split across PDF blocks is not a dictionary headword.
    return match.end() < len(text) and text[match.end()] == "\xad"


@lru_cache(maxsize=1)
def computing():
    path = Path(__file__).with_name("data") / "computing.tsv"
    return {
        **TECHNICAL,
        **dict(row.split("\t") for row in path.read_text(encoding="utf8").splitlines()),
    }


# Keep these out of the single-word dictionary: that dictionary also
# supplies flashcard answer candidates and inflection lookups.
PHRASES = {
    "inverse square root": "平方根的倒数",
    "inverse square law": "平方反比定律",
    "inverse function theorem": "反函数定理",
    "inverse function": "反函数",
    "inverse matrix": "逆矩阵",
    "inverse problem": "反问题",
    "inverse probability weighting": "逆概率加权",
    "standard deviation": "标准差",
    "standard error": "标准误",
    "confidence interval": "置信区间",
    "random variable": "随机变量",
    "stochastic gradient descent": "随机梯度下降",
    "gradient descent": "梯度下降",
    "learning rate": "学习率",
    "neural network": "神经网络",
    "convolutional neural network": "卷积神经网络",
    "convolutional layer": "卷积层",
    "convolution kernel": "卷积核",
    "kernel size": "卷积核大小",
    "kernel width": "卷积核宽度",
    "residual network": "残差网络",
    "residual learning": "残差学习",
    "residual block": "残差块",
    "fully connected layer": "全连接层",
    "receptive field": "感受野",
    "activation function": "激活函数",
    "weight decay": "权重衰减",
    "data augmentation": "数据增强",
    "validation set": "验证集",
    "training set": "训练集",
    "test set": "测试集",
    "mini batch": "小批量样本",
    "loss function": "损失函数",
    "max pooling": "最大池化",
    "average pooling": "平均池化",
}
PHRASE_FORMS = {
    **{term: term for term in PHRASES},
    **{
        term + "s": term
        for term in PHRASES
        if not term.endswith(
            (
                "matrix",
                "weighting",
                "descent",
                "pooling",
                "batch",
                "learning",
                "decay",
                "augmentation",
            )
        )
    },
    "inverse matrices": "inverse matrix",
    "mini batches": "mini batch",
}
PHRASE = re.compile(
    r"(?<![a-z0-9_])("
    + "|".join(
        key.replace(" ", r"[\s‐‑-]+")
        for key in sorted(PHRASE_FORMS, key=len, reverse=True)
    )
    + r")(?![a-z0-9_\xad])",
    re.IGNORECASE | re.ASCII,
)


def vocabulary(text, *, technical=False, curated=False, neural=False):
    lexicon = dictionary()
    domain = computing() if technical else {}
    covered = 0
    for match in sorted(
        [*PHRASE.finditer(text), *ENGLISH.finditer(text), *CHINESE.finditer(text)],
        key=lambda m: m.start(),
    ):
        if match.start() < covered:
            continue
        word = match[0]
        if match.re is PHRASE:
            key = PHRASE_FORMS[re.sub(r"[\s‐‑-]+", " ", match[1].lower())]
            if (
                key in {"residual network", "residual block", "residual learning"}
                and not neural
            ):
                continue
            if key in {"kernel size", "kernel width"} and not re.search(
                r"\b(?:convolutions?|convolutional|convnets?)\b", text, re.IGNORECASE
            ):
                continue
            covered = match.end()
            yield key, word, PHRASES[key]
            continue
        if word.isupper() or word.lower() in STOP or key_fragment(text, match):
            continue
        key = word.lower()
        if (
            key in ("corpus", "corpora")
            and re.search(
                r"\b(?:linguistics?|annotated|parallel|bilingual|spoken|"
                r"text|speech|language|sentiment analysis|tokenization|lexical)\b|语料库",
                text[max(0, match.start() - 80) : match.end() + 80],
                re.IGNORECASE,
            )
            and not re.search(
                r"\b(?:habeas\s+corpus|corpus\s+(?:callosum|luteum|christi|delicti))\b",
                text,
                re.IGNORECASE,
            )
        ):
            yield "corpus", word, "语料库"
            continue
        if key == "relativity" and re.search(
            r"\b(?:general|special) relativity\b", text, re.IGNORECASE
        ):
            yield key, word, "相对论"
            continue
        if key in {"changed", "changing"}:
            continue
        forms = [key]
        if key.endswith("ies"):
            forms.append(key[:-3] + "y")
        for ending in ("s", "es", "ed", "ing"):
            # Silent-e plurals already had their final s stripped. A
            # second guess (changes -> chang) can produce an unrelated noun.
            if ending == "s" and key.endswith("ss"):
                continue
            if ending == "es" and not key.endswith(
                ("ses", "xes", "zes", "ches", "shes", "oes")
            ):
                continue
            if key.endswith(ending):
                forms.append(key[: -len(ending)])
                if ending in ("ed", "ing") and (
                    len(forms[-1]) >= 5
                    or forms[-1] + "e" in SPECIAL
                    or forms[-1] + "e" in domain
                ):
                    forms.append(forms[-1] + "e")
        if neural and (term := next((t for t in forms if t in GLOSSES), None)):
            if meaning := gloss(term, text):
                yield term, word, meaning
            continue
        for base in sorted(forms, key=lambda t: t not in SPECIAL and t not in domain):
            if base in domain:
                if base == "categorically" and not re.search(
                    r"monad|functor|categor(y|ies)", text, re.IGNORECASE
                ):
                    break
                yield base, word, domain[base]
                break
            if base in lexicon and (not curated or base in SPECIAL):
                yield base, word, lexicon[base]
                break


def printable(text):
    return all(glyph(c, False)[0] for c in text)


def split(text):
    start = cursor = balance = 0
    for m in re.finditer(r"[。！？]+[”’」』]*|[.!?]+[\"’”]*(?=\s|$)", text):
        fragment = text[cursor : m.end()]
        balance += fragment.count("(") - fragment.count(")")
        cursor = m.end()
        if balance > 0 or continues_abbreviation(text, m.end()):
            continue
        part = text[start : m.end()].strip()
        if re.search(
            r"(?:\bet al|\bFig|\bEq|\bDr|\bProf|\b[A-Z]|e\.g|i\.e|vs)\.$", part
        ) and not re.search(r"\b(?:[Ss]ection|[Ss]ect\.) [IVX]\.$", part):
            continue
        if part.count("(") > part.count(")"):
            continue
        if part:
            yield part
        start = m.end()
        balance = 0
    if tail := text[start:].strip():
        yield tail


def study_end(blocks):
    """Find explicit references or a consecutive run of numbered, dated entries."""
    end = len(blocks)
    for i, block in enumerate(blocks):
        if REFERENCE.fullmatch(block.text):
            end = i
            break
        if (
            i >= len(blocks) // 3
            and block.kind == "paragraph"
            and re.match(r"^\[1\]\s", block.text)
        ):
            prefix = " ".join(b.text for b in blocks[i : i + 6])[:1800]
            parts = re.split(r"\[(\d+)\]", prefix)
            if parts[1:6:2] == ["1", "2", "3"] and all(
                re.search(r"\b(?:18|19|20)\d\d\b", entry)
                and re.search(r"[,，.。]", entry)
                for entry in parts[2:7:2]
            ):
                end = i
                break
    # Only a terminal acknowledgments section, never one before the main paper.
    for i in range(end - 1, max(0, end - 12), -1):
        if re.fullmatch(
            r"acknowledg(?:e)?ments?|致\s*谢", blocks[i].text, re.IGNORECASE
        ):
            return i
        if blocks[i].kind == "heading":
            break
    return end


def abstract_region(paper, bodies):
    """Find an explicit opening abstract, including a run-in label."""
    starts = {body[0].id for body in bodies}
    region = []
    for b in paper.blocks:
        if region:
            if b.id in starts or b.kind == "heading":
                break
            if b.kind == "paragraph":
                region.append(b)
        elif (
            b.kind in ("heading", "paragraph")
            and re.match(
                r"^(?:abstract|摘\s*要)(?:\s*$|\s*[:：—–.．-]|\s+(?=\S))",
                b.text.strip(),
                re.IGNORECASE,
            )
            and (
                b.kind != "heading"
                or re.fullmatch(
                    r"(?:abstract|摘\s*要)\s*[:：]?", b.text.strip(), re.IGNORECASE
                )
            )
        ):
            region.append(b)
        elif b.id in starts and b is not paper.blocks[0]:
            break
    return tuple(region)


def chapters(paper, outline):
    """Prefer matched PDF chapter bookmarks over numbered lists in body text."""

    def key(s):
        return re.sub(r"\s+", "", s).casefold()

    marks = {(page, key(title)) for level, title, page in outline if level == 1}
    headings = []
    end = study_end(paper.blocks)
    for i, b in enumerate(paper.blocks[:end]):
        if (
            b.kind == "heading"
            and not re.search(r"(?:\.\s*){3}|…|[。；;!?]$|[a-z]\.$", b.text)
            and not CONTENTS.fullmatch(b.text)
        ):
            headings.append(i)
    matched = [
        i
        for i in headings
        if (paper.blocks[i].anchor.page, key(paper.blocks[i].text)) in marks
    ]
    numbered = [i for i in headings if TOP.match(paper.blocks[i].text)]
    named = [i for i in headings if key(paper.blocks[i].text) != key(paper.title)]
    starts = matched if len(matched) >= 2 else (numbered or named or [0])
    for i, j in zip(starts, starts[1:] + [end]):
        body = paper.blocks[i:j]
        if body:
            yield body


def terms(text):
    for m in ENGLISH.finditer(text):
        if m[0].lower() not in STOP:
            yield m[0].lower()
    for m in re.finditer(r"[\u4e00-\u9fff]{2,}", text):
        for a, b in zip(m[0], m[0][1:]):
            if (
                a not in "在的了是有和中与为将以对把及于等而这"
                and b not in "的了是和与为于"
            ):
                yield a + b


def ranked(body):
    evidence = []
    frequencies = Counter()
    # When one glyph cannot be typeset, the mobile renderer reproduces
    # the entire source box, including its other split paragraphs, as an image.
    images = {
        b.source_ids[0] if b.source_ids else b.id
        for b in body
        if b.kind == "paragraph" and not printable(b.text)
    }
    for block in body:
        if (
            block.kind != "paragraph"
            or (block.source_ids[0] if block.source_ids else block.id) in images
        ):
            continue
        for i, text in enumerate(split(block.text)):
            if len(text) > 450 or not (
                re.search(r"[一-鿿]{5}|[a-zA-Z]{3} .{12}", text)
                or DETAIL.fullmatch(text)
                or CLOSING.fullmatch(text)
            ):
                continue
            if re.search(r"(?:\.\s*){3}|https?://|^\[\d+\]", text):
                continue
            evidence.append(Sentence(block, text, i))
            frequencies.update(set(terms(text)))
    heading = set(terms(body[0].text)) if body[0].kind == "heading" else set()

    def score(s):
        t = s.text
        keys = set(terms(t))
        central = sum(math.log1p(frequencies[k]) for k in keys) / max(1, len(keys))
        return (
            central
            + 1.5 * min(2, len(heading & keys))
            + 3
            * bool(
                RESULT.search(t)
                and not re.search(r"\btherefore\b|因此", t, re.IGNORECASE)
            )
            + 3
            * bool(
                LIST.match(t)
                and re.search(
                    r"\b(?:addresses|means|refers to|is defined as)\b|是指|定义为",
                    t,
                    re.IGNORECASE,
                )
            )
            + 2.5
            * bool(
                re.search(
                    r"\b(?:is confluent|terminates|neither .{2,60} nor|necessary and sufficient|remains an open|main finding|we establish)\b|充要条件|主要发现|局限性",
                    t,
                    re.IGNORECASE,
                )
            )
            + 0.9 * (s.block.anchor.page == body[0].anchor.page)
            - 2 * bool(re.search(r"[∃∀⊕↦]|^\(\d+\)|•.+•", t))
            + 2.5
            * bool(
                re.search(
                    r"\b(?:we (?:have (?:shown|presented|established)|implement|identify|give|combine|model|formalize)|case study|defined as|definition of)\b|本文|实证|案例研究",
                    t,
                    re.IGNORECASE,
                )
            )
            - 1.4 * bool(REFERENCE_BACK.search(t))
            - 1.2
            * bool(
                re.search(
                    r"\b(?:section|lemma|figure|table|algorithm) \d", t, re.IGNORECASE
                )
            )
            + 0.6 * (s.index == 0)
            - 3 * bool(FILLER.search(t))
            - 2 * bool(re.search(r"[_^]\(|[=∑∫]", t))
            - 2 * (not t[0].isupper() and t[0].isascii())
            - 2 * (len(t) > 290)
            - 2 * (not re.search(r"[。.!?！？][”’\"]?$", t))
        )

    return sorted(evidence, key=score, reverse=True), frequencies


def complete(text):
    # Brief nominal headings often share a PDF paragraph with the actual claim.
    if (
        re.fullmatch(r"[A-Za-z ’'–-]+[.!?]", text)
        and len(text.split()) <= 6
        and not RESULT.search(text)
        and not re.search(
            r"\b(?:is|are|was|were|has|have|can|must|may|do|does|will|should|"
            r"\w+(?:ed|izes|ates|ifies)|requires?|depends?|supports?|fails?|reduces?|"
            r"changes?|remains?|persists?|holds?|uses?|shows?|finds?)\b",
            text,
            re.IGNORECASE,
        )
    ):
        return False
    return bool(
        re.search(r'[。.!?！？][”’」』"]?$', text) and not re.match(r"[a-z]", text)
    )


# A measured outcome and a nearby constraint should be read together.
MEASURED = re.compile(
    r"\d\s*[%％]|百分之|"
    r"\b(?:rose|fell|changed|decreased|increased|improved|reduced|dropped)\s+"
    r"(?:(?:by|to|from|about|approximately|nearly)\s+){0,3}[+-]?\d|"
    r"(?:上升|减少|增加|提高|降低)(?:了|至|约|到|近){0,3}\d",
    re.IGNORECASE,
)
# A transient effect or reversal limits the scope of the initial finding.
REVERSAL = re.compile(
    r"\b(?:effect|benefit|difference|gain|advantage|improvement|association|response)s?\s+"
    r"(?:(?:had|was|were|eventually|gradually|rapidly|completely)\s+){0,3}"
    r"(?:disappear\w*|vanish\w*|fad(?:e[ds]?|ing)|revers\w*|diminish\w*|lost|short-lived|transient)\b|"
    r"(?:效果|差异|收益|优势|改善|关联).{0,16}(?:消失|逆转|减弱|不再显著)",
    re.IGNORECASE,
)
LIMITATION = re.compile(
    r"\b(?:does not|do not|did not|cannot|could not|no (?:significant |measurable )?(?:benefit|change|improvement|difference|effect)|"
    r"limited to|only (?:in|for|when|under)|failed to|not significant|not generaliz\w+)\b|"
    r"未能|不能|无法|未见|没有显著|仅限|仅适用|无显著|不适用|尚不能",
    re.IGNORECASE,
)


# A comparison needs the actual distinction, and paired cases often
# state the failure condition only in the second item.
DISTINCTION = re.compile(
    r"\b(?:clos(?:e[sd]?|ing)|overcom(?:es?|ing)|address(?:es|ed|ing)?|resolv(?:es?|ed|ing)) "
    r"(?:(?:both|these|those|the|this|such|two|all) ){0,3}(?:gaps?|limitations?|shortcomings?|drawbacks?)\s*[:—]|"
    r"(?:弥补|克服|解决)(?:上述|这些|这两项)?(?:局限|不足|缺陷|问题)[：:]",
    re.IGNORECASE,
)


def result_pairs(candidates, sections, order, budget):
    # Quantitative outcomes look ahead two sentences. Longer comparisons
    # must stay inside a single original text block.
    ordered = sorted(candidates, key=lambda s: (order.get(s.block.id, 0), s.index))
    pairs = {}
    for i, outcome in enumerate(ordered):
        if re.match(r"^[（(]1[）)]", outcome.text) and i + 1 < len(ordered):
            other = ordered[i + 1]
            if (
                re.match(r"^[（(]2[）)]", other.text)
                and outcome.block.source_ids
                and outcome.block.source_ids == other.block.source_ids
                and len(outcome.text) + len(other.text) <= budget
                and re.search(
                    r"\b(?:when|if|under)\b|若|当", outcome.text, re.IGNORECASE
                )
                and re.search(
                    r"\b(?:fails?|cannot|neither|unable|impossible)\b|失败|不能|无法",
                    other.text,
                    re.IGNORECASE,
                )
            ):
                pairs[outcome.uid] = other.uid
        if re.search(
            r"\b(?:closest|nearest) (?:precedent|analogue|alternative|approach|competitor)\b|最接近的",
            outcome.text,
            re.IGNORECASE,
        ):
            for other in ordered[i + 1 : i + 9]:
                if (
                    not outcome.block.source_ids
                    or other.block.source_ids != outcome.block.source_ids
                ):
                    break
                if (
                    DISTINCTION.search(other.text)
                    and len(outcome.text) + len(other.text) <= budget
                ):
                    pairs[outcome.uid] = other.uid
                    break
        if not MEASURED.search(outcome.text):
            continue
        for scope in ordered[i + 1 : i + 3]:
            if (
                sections.get(outcome.block.id) == sections.get(scope.block.id)
                and order.get(scope.block.id, 0) - order.get(outcome.block.id, 0) <= 3
                and len(outcome.text) + len(scope.text) <= budget
                and (LIMITATION.search(scope.text) or REVERSAL.search(scope.text))
            ):
                pairs[outcome.uid] = scope.uid
                break
    return pairs


def highlights(sentences, body=(), depth="standard"):
    # Give different parts of a long chapter space in the selection.
    # The heading itself never becomes evidence.
    sections = {}
    titles = {}
    section = ""
    order = {}
    for index, b in enumerate(body):
        order[b.id] = index
        if b.kind == "heading" and (
            not section or re.match(r"^(?:\d+\.\d+(?!\.\d)|第.+节)", b.text)
        ):
            section = b.id
            titles[section] = set(terms(b.text))
        sections[b.id] = section
    chosen = []
    finished = [s for s in sentences if complete(s.text)]
    candidates = [s for s in finished if not FILLER.search(s.text)] or finished
    if len(candidates) > 12:
        substantive = [
            s
            for s in candidates
            if len(s.text.split()) >= 7
            or re.search("[一-鿿]", s.text)
            or RESULT.search(s.text)
        ]
        if len(substantive) >= 6:
            candidates = substantive
    # Prefer a full clause to an inline subtitle, especially in long chapters.
    # Keep short claims and compact Chinese statements eligible.
    candidates.sort(
        key=lambda s: bool(
            len(s.text.split()) < 10
            and not re.search(r"[一-鿿0-9]", s.text)
            and not RESULT.search(s.text)
            and not CORE.search(s.text)
        )
    )
    limit = 2 if len(sentences) <= 15 else 3
    if len(sentences) > 40 and depth != "brief":
        limit = min(6, 3 + len(sentences) // 60)
    if depth == "detailed":
        limit = min(10, max(limit + 2, len(sentences) // 25))
    elif depth == "brief":
        limit = 2
    budget = max(530, limit * 200)
    pairs = result_pairs(candidates, sections, order, budget)
    # Keep the first two strongest statements. Then discourage repetition
    # of the same paragraph, subtopic and vocabulary.
    seen_sections = Counter()
    keywords = {s.uid: set(terms(s.text)) for s in candidates}

    paired_ends = set(pairs.values())

    def priority(item):
        rank, s = item
        sec = sections.get(s.block.id, "")
        keys = keywords[s.uid]
        novelty = max(
            (
                len(keys & keywords[q.uid]) / max(1, len(keys | keywords[q.uid]))
                for q in chosen
            ),
            default=0,
        )
        coverage = 0 if len(chosen) < 2 else 1.6 * seen_sections[sec]
        match = bool(keys & titles.get(sec, set()))
        return (
            rank / (10 + rank)
            + coverage
            - 1.65 * (not chosen and s.uid in pairs)
            - 4.0 * bool(chosen and pairs.get(chosen[-1].uid) == s.uid)
            - 1.15 * bool(s.uid not in paired_ends and DISTINCTION.search(s.text))
            + 0.32 * novelty
            - 0.5
            * bool(
                re.search(
                    r"\b(?:addresses|defined as|we call|we show|we find|while .+ model|confluent|in contrast to|as opposed to|the closest (?:precedent|analogue|approach)|whereas|we have presented|we give (?:a|an|the)|we conclude)\b|定义为|研究表明|我们发现",
                    s.text,
                    re.IGNORECASE,
                )
            )
            + 0.6
            * bool(
                re.search(
                    r"\b(?:its shortfall|the same|its own)\b", s.text, re.IGNORECASE
                )
            )
            + 1.0
            * bool(re.match(r"^(?:phase|step|part)\s+\d+[:.]", s.text, re.IGNORECASE))
            + 0.6 * any(q.block.id == s.block.id for q in chosen)
            - 0.16 * match
            + 0.9
            * bool(
                re.match(
                    r"^(?:the (?:first|second|third) is|they|it|their|this|these)\b",
                    s.text,
                    re.IGNORECASE,
                )
            )
        )

    remaining = list(enumerate(candidates))
    while remaining and len(chosen) < limit:
        size = sum(len(s.text) for s in chosen)
        remaining = [
            (i, s)
            for i, s in remaining
            if len(s.text) + size <= budget and all(q.text != s.text for q in chosen)
        ]
        if not remaining:
            break
        _, current = min(remaining, key=priority)
        chosen.append(current)
        seen_sections[sections.get(current.block.id, "")] += 1
    return sorted(chosen, key=lambda s: (order.get(s.block.id, 0), s.index))


def local_question(text, cue):
    """Conservative offline review prompts. The back is the intact finding."""
    clause = re.match(r"(如果|若|当)(.{5,35}?)[，,]", text)
    if clause:
        return f"{clause[1]}{clause[2]}，会发生什么？"
    definition = re.match(
        r"^[•\s]*([A-Za-z][a-zA-Z -]{2,48}?) (?:refers to|is defined as|means|addresses)\b"
        r"|^([一-鿿]{2,14})(?:定义为|是指)",
        text,
        re.IGNORECASE,
    )
    if definition and not re.match(r"^(?:our|this|their) ", text, re.IGNORECASE):
        return f"如何理解「{definition[1] or definition[2]}」这一概念？"
    if match := re.search(
        r"(?:^|，)([一-鿿]{2,10})(?:对应着?|指的是|是指)([^，。]+)", text
    ):
        return f"「{match[1]}」具体指什么？"
    if match := re.match(r"([^，。]{3,24}?)(?:之后|后)，", text):
        return f"{match[1]}后，会出现什么变化？"
    if match := re.search(r"不同([^，。]{2,18}?)有不同的([^，。]{2,10})", text):
        return f"不同{match[1]}在哪个方面存在差异？"
    if match := re.search(
        r"\b(?:propose|introduce|present) (?:an? |the )?([A-Z][\w-]+(?: [A-Z][\w-]+){1,6})\b",
        text,
    ):
        return f"作者提出「{match[1]}」是为了解决什么问题？"
    if re.search(
        r"\bwe (?:propose|introduce|use|extract|fine-tune|train|select)\b",
        text,
        re.IGNORECASE,
    ):
        return f"围绕「{cue}」，作者采用了什么方法？"
    if re.search(
        r"\bwe (?:show|find|demonstrate|prove)\b|我们发现|结果表明", text, re.IGNORECASE
    ):
        return f"关于「{cue}」，作者得出了什么结论？"
    if LIMITATION.search(text):
        return f"关于「{cue}」，研究指出了什么限制？"
    if MEASURED.search(text):
        return f"关于「{cue}」，研究报告了什么结果？"
    if re.search("导致|因为|使得|从而|因此|形成|影响", text):
        return f"「{cue}」与哪些因素或过程有关？"
    return f"关于「{cue}」，作者提出了什么要点？"


def make_cards(title, sentences, freq, previous, technical=False):
    used = set()
    prompts = set()
    for s in sentences:
        if (
            not complete(s.text)
            or len(s.text) > 245
            or len(s.text) < 12
            or COMPARISON.fullmatch(s.text)
            or re.search(r"[=∑∫]|[_^]\(", s.text)
        ):
            continue
        if FILLER.search(s.text) or re.search(
            r"就像|打个比方|\bby analogy\b", s.text, re.IGNORECASE
        ):
            continue
        candidates = {
            m[0] for m in ENGLISH.finditer(s.text) if m[0].lower() not in STOP
        }
        candidates.update(m[0] for m in CHINESE.finditer(s.text))
        for phrase in re.findall(r"[一-鿿]{2,}", s.text):
            for i in range(len(phrase) - 1):
                for width in range(2, min(6, len(phrase) - i) + 1):
                    token = phrase[i : i + width]
                    if token in chinese_terms():
                        candidates.add(token)
        candidates = {
            t
            for t in candidates
            if t.lower() not in used
            and t
            not in (
                "一种",
                "我们",
                "研究",
                "本文",
                "结果",
                "可以",
                "通过",
                "发现",
                "实验",
                "提出",
                "方法",
            )
        }
        if not candidates:
            continue

        def weight(t):
            return (
                t.lower() not in previous,
                t.lower() in SPECIAL
                or technical
                and t.lower().rstrip("s") in computing(),
                len(t) if not t.isascii() else 0,
                freq[t.lower()],
                len(t),
                t,
            )

        cue = max(candidates, key=weight)
        domain_terms = CHINESE.findall(s.text)
        question = local_question(
            s.text, max(domain_terms, key=len) if domain_terms else cue
        )
        if question in prompts or "___" in question or "___" in s.text:
            continue
        used.add(cue.lower())
        previous.add(cue.lower())
        prompts.add(question)
        yield Card(title, question, s.text, s)
        if len(used) == 4:
            break


CORE = re.compile(
    r"\b(?:definitions?|defines?|defined|denote[sd]?|refers? to|means?|consists? of|describes?|"
    r"is (?:what|a type of|a form of)|involves?|consist|addresses|invariants?|first|second|third|witness|recovery|propagate|preserves?|stages?|mechanisms?|theorems?|lemmas?|propositions?|corollary|proof|axiom|hypothes[ie]s|assum\w+|"
    r"must|shall|requires?|required|depends?|necessary|sufficient|constraints?|essential|crucial|"
    r"trade[- ]?offs?|key|novel|contributions?|conclusions?|implies|guarantee\w*|iff|provided that|whereas)\b|"
    r"权衡|取舍|定义|指的是|称为|是指|是由|意味着|包括|分别|核心|关键|必要|充分|前提|假设|必须|需要|"
    r"定理|引理|推论|若|当且仅当|证明|贡献|主要|结论|依赖|约束|仅当|成立|[∃∀⇒⇔]",
    re.IGNORECASE,
)
IMPORTANT = re.compile(
    r"\b(?:argument|applies|applicable|divides?|merges?|realizes?|differs?|instead|rather than|between|results?|data|measure\w*|evidence|datasets?|experiments?|evaluation|methods?|"
    r"algorithm|training|baseline|approach|model|risk|despite|although|but|except|unlikely|"
    r"neither|nor|never|caution|limitations?|can['’]t|\w+n['’]t)\b|"
    r"[:：]|[→⊆≃Α-Ωα-ω]|实验|评估|方法|步骤|算法|尽管|注意|验证|数据|重要|风险|比较|[\[\]【】±]|"
    r"\([^)]*(?:et al\.|[A-Z][a-z]+,)[^)]*\)",
    re.IGNORECASE,
)
REFERENCE_BACK = re.compile(
    r"^(?:it|this|thus|these|they|those|its|such|hence|however|therefore)\b|^(?:这|该|其|上述|由此|因此|然而|它)",
    re.IGNORECASE,
)
FORMAL = re.compile(
    r"^(?:proof|theorem|lemma|definition|corollary|proposition|algorithm|证明|定义|定理|引理|推论|算法)",
    re.IGNORECASE,
)
LIST = re.compile(r"^(?:[•▪‣–-]|\(?\d+[.)、]|\([a-z]\))")
CONTEXT = re.compile(
    r"\b(?:illustrat\w*|instance|historical\w*|typically|usually|generally|commonly|analogy|similar\w*|intuitive\w*|in practice|for example|in particular|in fact|as noted|previously|often|roughly|consider|notably|recall|alternatively|another|in contrast|familiar|traditionally)\b|例如|比如|一般|通常|往往|常常|类比|举例|直观|历史|通常|可见|就像|事实上|众所周知",
    re.IGNORECASE,
)


REASONING = re.compile(
    r"\b(?:because|since|consequently|thereby|so that|making|decouples?|enables?|prevents?|"
    r"causes?|contributes? to|leads? to|results? in|can|could|would|should|when|whenever|depends? on|"
    r"in order to|implies|imply|ensures?|benefits?|harms?|safety|necessary|suffices?|"
    r"from\b.{1,100}\bto|ascending|descending|ranked|ordered by|"
    r"due to|owing to|inhibits?|while|more .{1,40} than|less .{1,40} than|to this end|"
    r"(?:we|they) (?:(?:also|further|then) )?(?:use|apply|add|compute|observe|compare|estimate|measure|obtain)|"
    r"(?:is|are|was|were) (?!organi[sz]ed as follows)[a-z]+ed|one is|come from|modif(?:y|ies)|"
    r"increases?|decreases?|reduces?|yields?|determines?)\b|"
    r"从.{1,50}到|由.{1,20}至|升序|降序|排序|"
    r"采用|通过|使用|计算|测量|观察到|由于|因为|故而|所以|导致|使得|从而|进而|取决于|除非|只要|当.+时|必须|否则|能够|显著|增加|减少",
    re.IGNORECASE,
)
SIGNPOST = "导读需核对相邻标题"
RECAP = "重述需与前文核对"
# Examples may contain the only observation, even without numbers or citations.
OBSERVATION = re.compile(
    r"\b(?:rise|rose|risen|fell|fall|decline|grew|grow|shrank|shrink|remain|persist|vary|varie|"
    r"record|predict|detect|occur|appear|disappear|recover|observe|correlate|exceed|change|"
    r"report|affect|represent|trigger|identify|found|produce|survive|fail|contain|differ|"
    r"account|control|increase|decrease|reduce|retain|lack|respond|maintain|prefer|exhibit)"
    r"(?:s|ed|d|ing)?\b|"
    r"上升|下降|消失|变化|保持|高于|低于|检测|识别|差异|显现|仍然|出现|超过|占比|达到|相关",
    re.IGNORECASE,
)

UNCERTAIN = "作用未明确，保守保留"
CONTEXT_ONLY = "辅助表述缺少独立的重复依据"
EXAMPLE = "举例或补充可能包含独立事实"


LOGIC_MARKER = re.compile(
    r"[;；∧∨⊲Γ∘|≠]|\b(?:induction|inverse|witnessed|decomposes|rule|rules|proof|proves|precisely)\b",
)
CITATION_MARKER = re.compile(
    r"\[[^\]]+\]|\([^)]*(?:et al\.|[A-Z][a-z]+,)[^)]*\)", re.IGNORECASE
)


def protection_signals(text):
    """Independent reasons for the former combined P1 guard, in display order."""
    if not complete(text):
        yield "句界或完整性待核对"
    if QUALIFIER.search(text):
        yield "限定、否定或不确定性"
    if CITATION_MARKER.search(text):
        yield "引文或括号标记"
    if re.search(r"\d", text):
        yield "含数字"
    if re.search(r"[=≠≤≥∑∫<>]|[_^]\(", text):
        yield "数学符号或上下标"
    if any(
        token.startswith(("https://", "http://")) for token in protected_tokens(text)
    ):
        yield "链接"
    if REVERSAL.search(text):
        yield "对比或转折"
    if OBSERVATION.search(text):
        yield "观察或变化"
    if REASONING.search(text):
        yield "推理或适用关系"
    if LOGIC_MARKER.search(text):
        yield "逻辑标记或证明用语"
    if IMPORTANT.search(text):
        yield "技术关键词或结构标记"


def classify(s):
    text = s.text
    if s.block.has_paired_scripts and ")_(" in text:
        return "P0", "保留含成对上下标的公式"
    if pointer(text) and not FORMAL.match(s.block.text):
        return "P1", "图表导读需核对相邻图表及题注"
    if outline_topic(text) and not FORMAL.match(s.block.text):
        return "P1", "编号导读需核对完整章节安排"
    if ADDRESSES.fullmatch(text):
        # “addresses” here labels metadata, not a research contribution.
        return "P1", "作者单位需逐项核对"
    # "describes" in a chapter signpost is editorial, not a definition.
    signpost = topics(text)
    claim = (
        re.sub(
            r"^(this (?:subsection|section|chapter)) describes ",
            r"\1 ",
            text,
            flags=re.IGNORECASE,
        )
        if signpost
        else text
    )
    if preview := PREVIEW.fullmatch(text):
        # "describe" can introduce a later section. Keep every protection on
        # the object of the verb, and require the full action again below.
        claim = re.sub(r"^describe ", "", preview[1] or preview[2])
    if (
        CORE.search(claim)
        or RESULT.search(text)
        or LIST.match(text)
        or FORMAL.match(s.block.text)
    ):
        return "P0", "定义、主张或必要条件"
    # A rhetorical prefix alone says nothing about the value of the clause.
    unprefixed = re.sub(r"^(?:For (?:example|instance), |例如，)", "", text)
    if NAVIGATION.fullmatch(unprefixed) or re.fullmatch(
        r"the (?:next|following) (?:passage|paragraph|section) repeats (?:this|the previous) (?:explanation|point)\.",
        unprefixed,
        re.IGNORECASE,
    ):
        return "P3", "篇章结构过渡"
    if signpost:
        return "P1", SIGNPOST
    if SCOPE.search(text) and re.match(
        r"^(?:this (?:section|chapter)|本[章节])", text, re.IGNORECASE
    ):
        return "P1", "导读包含范围或顺序"
    if guard := next(protection_signals(text), None):
        return "P1", guard
    if re.fullmatch(
        r"(?:For (?:example|instance), )?[Cc]onsider (?:another|a) hypothetical (?:example|system|case)\.",
        text,
    ):
        return "P3", "假设示例的过渡句"
    if RESTATEMENT.match(text):
        return "P1", RECAP
    if re.match(
        r"^(?:As (?:noted|mentioned)|如前所述|In this (?:section|chapter))",
        text,
        re.IGNORECASE,
    ):
        return "P1", "缺少独立的重复依据"
    if FILLER.search(text):
        return "P1", EXAMPLE
    if re.fullmatch(
        r"(?:we (?:discuss|review|outline) (?:two|three|four|several) (?:ways|approaches|strategies)"
        r"|these (?:two|three|four) approaches address different aspects of (?:the|this) problem)\.",
        text,
        re.IGNORECASE,
    ):
        return ("P3", "章节导读或过渡")
    if CONTEXT.search(text):
        return "P1", CONTEXT_ONLY
    return "P1", UNCERTAIN


# Explicit references can occur inside the following sentence, e.g. "We
# compare both of these ...". Keep the older initial-pronoun guard as well.
BACKLINK = re.compile(
    r"^(?:Because of this|For this reason|In that case|The same|In contrast|By contrast|"
    r"Accordingly|Consequently|Nevertheless|Conversely)\b|"
    r"\b(?:this|that|such|these|those) (?:comparison|observation|pattern|difference|contrast|"
    r"argument|example|approach|finding|distinction|relationship|result|case|assumption)s?\b|"
    r"^(?:为此|由此可见|据此|同样|相较之下|与此相反|相反|正因如此)|"
    r"上述|该结论|这一(?:现象|差异|关系|假设)",
    re.IGNORECASE,
)


PAIR_REFERENCE = re.compile(
    # "Both syntax and semantics" names its two objects explicitly.
    r"^(?:Both(?! [\w-]+ and [\w-]+\b)|Neither(?! [\w-]+ nor [\w-]+\b)|"
    r"The two|Together)\b|"
    r"\b(?:the former|the latter|(?:each|both|one|neither|either|all) of (?:these|those|them))\b|"
    r"前者|后者|二者|两者|这两",
    re.IGNORECASE,
)


def depends_on_previous(text):
    return bool(
        REFERENCE_BACK.search(text)
        or BACKLINK.search(text)
        or PAIR_REFERENCE.search(text)
    )


def physical_paragraphs(blocks):
    """Undo mobile splitting without joining separate PDF source boxes."""

    def origin(b):
        if b.kind == "paragraph":
            return (b.source_ids or (b.id,), b.anchor)
        return None

    for key, group in groupby(blocks, origin):
        yield (
            [
                Sentence(b, text, i)
                for b in group
                for i, text in enumerate(split(b.text))
            ]
            if key
            else []
        )


def paragraph_links(prior, current):
    """Align adjacent paragraphs exactly. Also allow an author to expand
    one coordinated sentence into complete sentences in the second copy."""
    links = {}
    pos = 0
    for old in prior:
        if pos == len(current):
            return {}
        new = current[pos]
        if new.text == old.text or (pos == 0 and recap_matches(new.text, [old.text])):
            links[new.uid] = (old.uid,)
            pos += 1
            continue
        n = len(recap_clauses(old.text))
        part = current[pos : pos + n]
        if (
            not n
            or len(part) != n
            or not recap_matches(old.text, [x.text for x in part])
        ):
            return {}
        links.update((x.uid, (old.uid,)) for x in part)
        pos += n
    return links if pos == len(current) else {}


def paragraph_candidates(blocks):
    """A matching sentence in a changed paragraph is unsafe even after a gap.

    A non-prose block resets the window. Only allow a distant whole copy
    across short, independent background, with no competing partial match.
    """
    recent = deque(maxlen=4)
    for current in physical_paragraphs(blocks):
        if not current:
            recent.clear()
            continue
        if recent and len(current) >= 2:
            texts = {s.text for s in current}
            prior = recent[-1]
            overlap = any(s.text in texts for s in prior) or RESTATEMENT.match(
                current[0].text
            )
            matches = [
                i
                for i, group in enumerate(recent)
                if any(s.text in texts for s in group)
            ]
            if overlap or (not matches and recap_clauses(prior[0].text)):
                yield prior, current, overlap
            elif matches:
                i = matches[-1]
                exact = [s.text for s in current]
                safe = all(
                    [s.text for s in recent[j]] == exact for j in matches
                ) and all(
                    len(recent[j]) <= 3
                    and all(
                        classify(s)[1] == UNCERTAIN
                        and not depends_on_previous(s.text)
                        and complete(s.text)
                        and not protected_tokens(s.text)
                        for s in recent[j]
                    )
                    for j in range(i + 1, len(recent))
                )
                yield recent[i] if safe else [], current, True
        recent.append(current)


def paragraph_support(blocks):
    """Report a whole recap or veto piecemeal deletion of a changed copy."""
    for prior, current, overlap in paragraph_candidates(blocks):
        members = tuple(x.uid for x in current)
        links = {}
        if (
            prior
            and len(prior) <= 6
            and len(current) <= 6
            and 0 <= current[0].block.anchor.page - prior[0].block.anchor.page <= 1
            and all(
                classify(x)[1] in (UNCERTAIN, CONTEXT_ONLY, RECAP)
                and not depends_on_previous(x.text)
                and (len(x.text) >= 20 or len(re.findall(r"[一-鿿]", x.text)) >= 12)
                for x in prior + current
            )
        ):
            links = paragraph_links(prior, current)
        if links or overlap:
            yield members, links


def retain_paragraphs(plan):
    # Apply after the chapter budget, evidence selection and reviewer veto.
    # A user can restore the whole unit by selecting any one of its sentences.
    for members in plan.paragraphs:
        if not plan.removed.issuperset(members):
            for uid in plan.removed.intersection(members):
                plan.removed.remove(uid)
                plan.restored[uid] = "保留完整复述段落"


def context_rows(blocks):
    """Track references even if the referring sentence was filtered out."""
    previous = deque(maxlen=2)
    section = None
    for block in blocks:
        if block.kind == "heading":
            section = block.id
            previous.clear()
        if block.kind == "paragraph":
            for i, text in enumerate(split(block.text)):
                row = Sentence(block, text, i)
                refs = ()
                if previous and depends_on_previous(text):
                    refs = (
                        tuple(previous)
                        if PAIR_REFERENCE.search(text)
                        else (previous[-1],)
                    )
                yield row, section, refs
                previous.append(row.uid)


def protect_context(body, sentences, plan, introductions=()):
    candidates = {s.uid for s in sentences}
    opened = set()
    for row, section, refs in context_rows(body):
        for uid in refs:
            if uid in candidates and plan.decisions[uid][0] in ("P2", "P3"):
                plan.decisions[uid] = ("P1", "后句依赖")
        uid = row.uid
        if uid in candidates and section not in opened and uid not in introductions:
            if plan.decisions[uid][0] in ("P2", "P3"):
                plan.decisions[uid] = ("P1", "小节首句")
            opened.add(section)


SEQUENCE = re.compile(
    r"We (?:now |next )?(?:discuss|consider|examine|review|analy[sz]e|describe|explore) "
    r"(?:each of )?(?:these|those) ([a-zA-Z -]{3,80}) in turn\."
)


def repeats_topic(sentence, by_position):
    """A sequencing cue must introduce no new topic beyond its immediate antecedent."""
    match = SEQUENCE.fullmatch(sentence.text)
    if not match or not sentence.index:
        return False
    previous = by_position.get((sentence.block.id, sentence.index - 1))
    if not previous or classify(previous)[0] != "P0":
        return False
    words = set(re.findall(r"[a-zA-Z-]+", previous.text.casefold()))
    topics = set(match[1].casefold().split()) - {"each", "along", "of", "the"}
    return bool(topics) and all(t in words or t + "s" in words for t in topics)


def background_support(blocks):
    """Compare the actual preceding sentences, including unranked fragments."""
    previous = deque(maxlen=4)
    for block in blocks:
        if block.kind != "paragraph":
            previous.clear()
            continue
        for i, text in enumerate(split(block.text)):
            row = Sentence(block, text, i)
            n = len(recap_clauses(text))
            if n and n <= len(previous):
                basis = list(previous)[-n:]
                if (
                    classify(row)[1] in (RECAP, UNCERTAIN, CONTEXT_ONLY)
                    and block.anchor.page - basis[0].block.anchor.page <= 1
                    and all(
                        complete(x.text)
                        and not REFERENCE_BACK.search(x.text)
                        and not FORMAL.match(x.block.text)
                        and not LIST.match(x.text)
                        for x in basis
                    )
                    and recap_matches(text, [x.text for x in basis])
                ):
                    yield row.uid, tuple(x.uid for x in basis)
            previous.append(row)


def enumeration_support(body):
    """Use original PDF paragraph boundaries, including sentences skipped by ranking."""
    for _, group in groupby(
        body, key=lambda b: (b.kind, b.source_ids or (b.id,), b.anchor)
    ):
        blocks = list(group)
        if blocks[0].kind != "paragraph":
            continue
        rows = [Sentence(b, t, j) for b in blocks for j, t in enumerate(split(b.text))]
        for i, s in enumerate(rows):
            if not (COMPARISON.fullmatch(s.text) or NAMED_LIST.fullmatch(s.text)):
                continue
            # Skip long lists whose end cannot be checked within a small window.
            if len(rows) - i > 9:
                continue
            offsets = enumeration_basis(
                s.text,
                [x.text for x in rows[max(0, i - 2) : i]],
                [x.text for x in rows[i + 1 :]],
            )
            if offsets:
                yield s.uid, tuple(rows[i + n].uid for n in offsets)


def named_destination(text, blocks, position, title):
    """Require both the name in the title and the full phrase in the opening."""
    entity = named_outline(text)
    if not entity:
        return None
    phrase, name = entity
    if not re.fullmatch(
        r"(?:(?:a (?:short |brief )?)?introduction to )?" + re.escape(name),
        title,
        re.IGNORECASE,
    ):
        return None
    if position + 1 >= len(blocks):
        return None
    block = blocks[position + 1]
    if block.kind != "paragraph" or not printable(block.text):
        return None
    opening = next(split(block.text), "")
    if (
        len(opening) <= 450
        and complete(opening)
        and re.search(r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-])", opening)
        and not re.search(
            r"\b(?:not|never|except|unless|unlike|without|instead)\b",
            opening,
            re.IGNORECASE,
        )
    ):
        return Sentence(block, opening, 0)


RESULT_MAP = re.compile(
    r"(?:In )?(?:Section|Sect\.) \d+,? (?:we )?(?:reports?|presents?|discusses)"
    r"(?: and (?:reports?|presents?|discusses))? (?:the |our )?"
    r"(empirical|experimental) (estimation|measurement|simulation) results\.",
    re.IGNORECASE,
)
RESULT_EVIDENCE = {
    "estimation": r"estimated (?:parameters|values|coefficients|effects)|estimates of",
    "measurement": r"measured (?:parameters|values|responses|signals)|measurements of",
    "simulation": r"simulated (?:values|responses|signals)|simulations of",
}


def result_destination(text, blocks, pos, title):
    """A qualifier absent from a title needs affirmative evidence in that section."""
    match = RESULT_MAP.fullmatch(text)
    if (
        not match
        or title.casefold().removeprefix("the ") != match[1].casefold() + " results"
    ):
        return
    description = RESULT_EVIDENCE[match[2].casefold()]
    evidence = re.compile(
        r"(?:Note: )?(?:This (?:figure|table)|(?:Figure|Table) \d+) (?:shows|reports|presents) "
        r"(?:the )?(?:" + description + r")\b",
        re.IGNORECASE,
    )
    for b in islice(blocks, pos + 1, None):
        if b.kind == "heading":
            break
        if b.kind != "paragraph" or not printable(b.text):
            continue
        for j, t in enumerate(split(b.text)):
            if (
                evidence.match(t)
                and complete(t)
                and len(t) <= 240
                and not QUALIFIER.search(t)
                and not REVERSAL.search(t)
                and not re.search(
                    r"\b(?:hypothetical|illustrative|synthetic|example|unrelated|assumed|expected)\b",
                    t,
                    re.IGNORECASE,
                )
            ):
                return Sentence(b, t, j)


CLOSING = re.compile(
    r"(?:Section|Sect\.) (\d+) concludes the (?:paper|article)\.", re.IGNORECASE
)


def closing_pointer(blocks, titles):
    """Recognize the last consecutive pair even when a roadmap crosses pages."""
    for i, b in enumerate(blocks):
        if b.kind != "paragraph" or not re.search(
            r"concludes the (?:paper|article)\.", b.text, re.IGNORECASE
        ):
            continue
        lines = list(split(b.text))
        for j, t in enumerate(lines):
            if not j or not (m := CLOSING.fullmatch(t)):
                continue
            n = int(m[1])
            if n < 3 or not re.search(
                r" in (?:Section|Sect\.) " + str(n - 1) + r"\.$",
                lines[j - 1],
                re.IGNORECASE,
            ):
                continue
            prior = titles.get(str(n - 1), ())
            final = titles.get(str(n), ())
            if (
                len(prior) == len(final) == 1
                and i < prior[0][0] < final[0][0]
                and printable(prior[0][1].text)
                and printable(final[0][1].text)
                and outline_matches("conclusion", final[0][2])
                and not titles.get(str(n + 1))
            ):
                yield (
                    Sentence(b, t, j).uid,
                    (
                        Sentence(b, lines[j - 1], j - 1).uid,
                        prior[0][1].id,
                        final[0][1].id,
                    ),
                )


def outline_support(blocks, titles, supported=None):
    """Resolve consecutive outline rows, allowing a single in-paragraph aside."""
    run = []
    lead = None
    aside = False
    for i, b in enumerate(blocks):
        if b.kind != "paragraph":
            lead = None
            continue
        for j, text in enumerate(split(b.text)):
            if opener := OUTLINE_LEAD.match(text):
                lead, run, aside = b, [], False
                text = text[opener.end() :]
                if not text:
                    continue
            if lead is None:
                continue
            number = outline_number(text)
            if not number:
                if (
                    len(run) >= 2
                    and j
                    and not aside
                    and not re.search(r"\bsection\b|第.+节", text, re.IGNORECASE)
                ):
                    aside = True
                    continue
                lead = None
                continue
            ordinal = int(number) if number.isdecimal() else ROMAN.get(number)
            if not ordinal or b.anchor.page - lead.anchor.page > 1:
                lead = None
                continue
            # Earlier contents listings do not count as destinations.
            matches = [entry for entry in titles.get(number, ()) if entry[0] > i]
            if len(matches) != 1:
                lead = None
                continue
            pos, target, title = matches[0]
            if run and (
                ordinal != run[-1][0] + 1
                or pos <= run[-1][1]
                or number.isdecimal() != run[-1][2]
            ):
                lead = None
                continue
            topic = outline_topic(text)
            link = None
            if printable(target.text) and (
                basis := result_destination(text, blocks, pos, title)
            ):
                if not supported or supported(basis):
                    link = (Sentence(b, text, j).uid, (target.id, basis.uid))
            elif topic and printable(target.text):
                uid = Sentence(b, text, j).uid
                if outline_matches(topic, title):
                    link = (uid, (target.id,))
                elif (opening := named_destination(text, blocks, pos, title)) and (
                    not supported or supported(opening)
                ):
                    link = (uid, (target.id, opening.uid))
            run.append((ordinal, pos, number.isdecimal(), link))
            if len(run) == 2 and run[0][3]:
                yield run[0][3]
            if len(run) >= 2 and link:
                yield link


def detail_support(blocks, titles, supported):
    positions = {b.id: i for i, b in enumerate(blocks)}
    for group in physical_paragraphs(blocks):
        if len(group) < 2:
            continue
        prior, row = group[-2:]
        match = DETAIL.fullmatch(row.text)
        if not match or FORMAL.match(group[0].text) or LIST.match(group[0].text):
            continue
        number = match["see"] or match["for"] or match["named"] or match["zh"]
        targets = titles.get(number, ())
        if len(targets) != 1:
            continue
        dest, heading, title = targets[0]
        if (
            dest > positions[row.block.id]
            and dest + 1 < len(blocks)
            and (
                blocks[dest + 1].kind == "paragraph"
                or (
                    blocks[dest + 1].kind == "formula"
                    and title.casefold() in blocks[dest + 1].text.casefold()
                )
            )
            and printable(heading.text)
            and complete(prior.text)
            and detail_matches(match, title, prior.text)
            and (not supported or supported(prior))
        ):
            yield row.uid, (heading.id, prior.uid)


def discussion_support(blocks, titles):
    """Validate an overview against distinct, explicit statements in child sections."""
    for number, entries in titles.items():
        if len(entries) != 1:
            continue
        pos, owner, title = entries[0]
        if (
            title.casefold() not in ("discussion", "discussion and future work")
            or pos + 2 >= len(blocks)
            or not printable(owner.text)
        ):
            continue
        intro = blocks[pos + 1]
        if intro.kind != "paragraph" or intro.anchor.page != owner.anchor.page:
            continue
        sentences = list(split(intro.text))
        if (
            len(sentences) != 2
            or not complete(sentences[0])
            or not (parsed := discussion_topics(sentences[1]))
        ):
            continue
        subject, parts = parsed
        if subject and not re.search(
            r"\b" + subject + r"\b", sentences[0], re.IGNORECASE
        ):
            continue
        pending = set(parts)
        evidence = {}
        sections = set()
        sub = 0
        for i in range(pos + 2, min(pos + 242, len(blocks))):
            b = blocks[i]
            if not 0 <= b.anchor.page - owner.anchor.page <= 8:
                break
            if b.kind == "heading":
                sub += 1
                sibling = titles.get(f"{number}.{sub}", ())
                if len(sibling) != 1 or sibling[0][0] != i:
                    break
                continue
            if not sub:
                break
            if b.kind != "paragraph":
                continue
            for j, t in enumerate(split(b.text)):
                if not complete(t) or re.search(
                    r"\b(?:not|no|never|neither|unless|if|denies|mistaken|incorrect|hypothetically|yet to|supposedly|rejected)\b|[?？]",
                    t,
                    re.IGNORECASE,
                ):
                    continue
                hits = [
                    topic
                    for topic in parts
                    if topic in pending
                    and (
                        match := re.search(DISCUSSION_EVIDENCE[topic], t, re.IGNORECASE)
                    )
                    and not re.search(r"\bwhether\b", t[: match.start()], re.IGNORECASE)
                ]
                if len(hits) == 1:
                    topic = hits[0]
                    pending.remove(topic)
                    evidence[topic] = f"{b.id}:{j + 1}"
                    sections.add(sub)
            if not pending:
                if len(sections) >= 2:
                    yield (
                        f"{intro.id}:2",
                        (owner.id, f"{intro.id}:1", *(evidence[t] for t in parts)),
                    )
                break


def retrospective_support(blocks, titles, supported):
    """Require two numbered siblings, an earlier original and the new action."""
    for number, rows in titles.items():
        if len(rows) != 1 or "." not in number:
            continue
        pos, owner, _ = rows[0]
        if pos + 1 >= len(blocks) or not printable(owner.text):
            continue
        block = blocks[pos + 1]
        if block.kind != "paragraph" or block.anchor.page != owner.anchor.page:
            continue
        parts = list(split(block.text))
        if len(parts) < 2 or not (previous := retrospective(parts[0])):
            continue
        following = Sentence(block, parts[1], 1)
        if (
            not NEW_ACTION.match(following.text)
            or not complete(following.text)
            or depends_on_previous(following.text)
            or (supported and not supported(following))
        ):
            continue
        parent, _, ordinal = number.rpartition(".")
        matches = []
        # Do not cross a chapter or a gap in the subsection sequence.
        cursor = int(ordinal)
        for i in range(pos - 1, max(-1, pos - 81), -1):
            prior = blocks[i]
            if not 0 <= block.anchor.page - prior.anchor.page <= 2:
                break
            if prior.kind != "heading":
                continue
            cursor -= 1
            sibling = titles.get(f"{parent}.{cursor}", ())
            if len(sibling) != 1 or sibling[0][0] != i:
                break
            first = blocks[i + 1]
            if first.kind != "paragraph":
                continue
            opening = next(split(first.text), "")
            if previous.fullmatch(opening) and not re.search(
                r"\b(?:only|never|not|unless|except|if|but|without|failed|although|however|rather)\b",
                opening,
                re.IGNORECASE,
            ):
                matches.append(Sentence(first, opening, 0))
        if len(matches) == 1 and (not supported or supported(matches[0])):
            yield f"{block.id}:1", (owner.id, matches[0].uid, following.uid)


# A list of short run-in headings isn't necessarily eligible for ranking.
# Validate these against the original directly, including labels like "Costs.".
RUN_IN = re.compile(
    r"The ([a-z][a-z-]*(?: [a-z][a-z-]*){0,3}) "
    r"(?:provides|supports|underlies|offers) (two|three|four) "
    r"(?:capabilities|features|functions|services|options): ([a-z, -]+)\."
)
SECTION_MAP = re.compile(
    r"The (?:rest|remainder) of this (?:section|chapter) "
    r"(?:builds|presents|describes|introduces|reviews|covers) the ([a-z][a-z -]{2,60}?)"
    r"\."
)


def run_in_support(blocks, supported):
    """Bind every advertised name to its ordered, expanded paragraph heading."""
    for i, block in enumerate(blocks):
        if (
            not i
            or block.kind != "paragraph"
            or not (match := RUN_IN.fullmatch(block.text))
        ):
            continue
        subject, count, listing = match.groups()
        labels = re.split(r",? and |, ", listing)
        if (
            len(labels) != {"two": 2, "three": 3, "four": 4}[count]
            or len(set(labels)) != len(labels)
            or any(
                not re.fullmatch(r"[a-z][a-z-]*(?: [a-z][a-z-]*){0,3}", label)
                for label in labels
            )
            or QUALIFIER.search(block.text)
            or REVERSAL.search(block.text)
        ):
            continue
        prior = blocks[i - 1]
        if prior.kind != "paragraph" or prior.anchor.page != block.anchor.page:
            continue
        opener = next(split(prior.text), "")
        if not re.match(
            r"(?:\(\d\) )?(?:the )?" + re.escape(subject) + r": ", opener, re.IGNORECASE
        ):
            continue
        links = [Sentence(prior, opener, 0)]
        for b in blocks[i + 1 : i + 17]:
            if b.kind == "folio":
                continue
            if b.kind != "paragraph" or not 0 <= b.anchor.page - block.anchor.page <= 2:
                break
            first, _, rest = b.text.partition(". ")
            if first.casefold() not in labels:
                if (
                    len(links) == 1
                    or re.fullmatch(r"[A-Z][a-z-]*(?: [a-z][a-z-]*){0,3}", first)
                    and rest
                ):
                    break
                continue
            if (
                first.casefold() != labels[len(links) - 1]
                or len(rest) < 40
                or not re.search(
                    r"\b" + re.escape(subject.split()[-1]) + r"\b",
                    b.text,
                    re.IGNORECASE,
                )
                or re.search(
                    r"\b(?:not|never|no|unlike|instead|cannot|unsupported|lacks?|without)\b",
                    next(split(rest), ""),
                    re.IGNORECASE,
                )
            ):
                break
            links.append(Sentence(b, first + ".", 0))
            if len(links) == len(labels) + 1:
                if all(
                    printable(s.block.text) and (not supported or supported(s))
                    for s in links
                ):
                    yield f"{block.id}:1", tuple(s.uid for s in links)
                break


def section_map_support(blocks, titles):
    """Require the owner and every consecutive child in the very next sentence."""
    owner = None
    for i, b in enumerate(blocks):
        if b.kind == "heading":
            owner = SECTION_TITLE.fullmatch(b.text)
        if (
            not owner
            or b.kind != "paragraph"
            or not b.text.startswith(("The rest of this ", "The remainder of this "))
        ):
            continue
        sentences = list(split(b.text))
        if len(sentences) != 2 or not (m := SECTION_MAP.fullmatch(sentences[0])):
            continue
        number = owner[1] or owner[2]
        if (
            len(titles[number]) != 1
            or m[1] != owner[3].casefold()
            or not complete(sentences[1])
            or SCOPE.search(m[1])
            or REASONING.search(m[1])
            or QUALIFIER.search(sentences[0])
            or not printable(titles[number][0][1].text)
        ):
            continue
        refs = re.findall(r"(?:^|; )(?:and )?Section (\d+(?:\.\d+)*) ", sentences[1])
        if (
            not 2 <= len(refs) <= 8
            or len(refs) != sentences[1].count("Section ")
            or refs != [f"{number}.{n + 1}" for n in range(len(refs))]
        ):
            continue
        children = []
        for child in blocks[i + 1 : i + 251]:
            if child.kind != "heading":
                continue
            sub = SECTION_TITLE.fullmatch(child.text)
            if not sub or not (key := sub[1] or sub[2]).startswith(number + "."):
                break
            if key.count(".") == number.count(".") + 1:
                children.append((key, child))
        else:
            if i + 251 < len(blocks):
                continue
        if [key for key, _ in children] == refs and all(
            len(titles[key]) == 1 and printable(child.text) for key, child in children
        ):
            yield (
                f"{b.id}:1",
                (
                    titles[number][0][1].id,
                    f"{b.id}:2",
                    *(child.id for _, child in children),
                ),
            )


def numbered_support(blocks, supported=None):
    """Resolve numeric cross-references against unique headings in the whole paper."""
    end = study_end(blocks)
    titles = {}
    for i, b in enumerate(blocks[:end]):
        if b.kind == "heading" and (match := SECTION_TITLE.fullmatch(b.text)):
            titles.setdefault(match[1] or match[2], []).append((i, b, match[3]))
        elif b.kind == "heading" and (roman := ROMAN_TITLE.fullmatch(b.text)):
            titles.setdefault(roman[1], []).append((i, b, roman[2]))
    yield from closing_pointer(blocks[:end], titles)
    yield from run_in_support(blocks[:end], supported)
    yield from section_map_support(blocks[:end], titles)
    yield from discussion_support(blocks[:end], titles)
    yield from retrospective_support(blocks[:end], titles, supported)
    yield from display_support(blocks[:end], split, printable)
    yield from detail_support(blocks[:end], titles, supported)
    yield from outline_support(blocks[:end], titles, supported)
    current = None
    for i, b in enumerate(blocks[:end]):
        if b.kind == "heading":
            current = SECTION_TITLE.fullmatch(b.text)
            continue
        if b.kind != "paragraph":
            continue
        for j, text in enumerate(split(b.text)):
            parsed = section_reference(text)
            if not parsed:
                continue
            number, topic, verb = parsed
            if len(titles.get(number, [])) != 1 or SCOPE.search(topic):
                continue
            dest, heading, title = titles[number][0]
            if title.casefold() != topic.casefold() or not printable(heading.text):
                continue
            uid = Sentence(b, text, j).uid
            # Never empty an entire subsection by removing its only sentence.
            if not j and text == b.text.strip():
                tail = next(
                    (blocks[k] for k in range(i + 1, end) if blocks[k].kind != "folio"),
                    None,
                )
                if tail is None or tail.kind != "paragraph":
                    continue
            if not verb:
                if dest > i:
                    yield uid, (heading.id,)
                continue
            if not current or j or dest >= i:
                continue
            section = current[1] or current[2]
            if section == number or len(titles[section]) != 1:
                continue
            start, owner, _ = titles[section][0]
            if not printable(owner.text) or any(
                block.kind != "folio" for block in blocks[start + 1 : i]
            ):
                continue
            # The earlier roadmap must identify this exact section and action.
            # It cannot come from a contents entry, caption or generated note.
            candidates = [
                Sentence(prior, sentence, k).uid
                for prior in blocks[max(0, start - 100) : start]
                if prior.kind == "paragraph"
                and 0 <= b.anchor.page - prior.anchor.page <= 3
                for k, sentence in enumerate(split(prior.text))
                if announces(sentence, section, verb, topic)
            ]
            if len(candidates) == 1:
                yield uid, (heading.id, candidates[0], owner.id)


def paired_support(blocks):
    """Resolve repeated metadata and previews against actual retained sentences."""
    bylines = []
    openings = {}
    previews = []
    for i, block in enumerate(blocks[: study_end(blocks)]):
        if block.kind != "paragraph":
            continue
        page = block.anchor.page
        rows = [Sentence(block, t, j) for j, t in enumerate(split(block.text))]
        if page == 1 and len(rows) == 1 and not block.has_scripts:
            if ADDRESSES.fullmatch(block.text):
                sources = [r.uid for r in bylines if matches_byline(block.text, r.text)]
                if len(sources) == 1:
                    yield rows[0].uid, tuple(sources)
            elif i < 10 and "," in block.text:
                bylines.append(rows[0])
        if rows and (match := SECTION_OPENING.fullmatch(rows[0].text)):
            openings.setdefault(match[1] or match[2], []).append((i, rows[0]))
        for j, row in enumerate(rows):
            match = PREVIEW.fullmatch(row.text)
            if not match or protected_tokens(row.text):
                continue
            # An isolated "then" could be procedural. Require an explicitly
            # editorial sequence in the very same paragraph.
            if row.text.startswith("We ") and not (
                j
                and j + 1 < len(rows)
                and re.match(
                    r"^(?:After outlining|We (?:first |begin by )(?:review|outline|discuss))",
                    rows[j - 1].text,
                )
                and rows[j + 1].text.startswith("We conclude with ")
            ):
                continue
            previews.append((i, row, match[1] or match[2]))
    for i, row, phrase in previews:
        matches = openings.get(phrase, [])
        if len(matches) != 1:
            continue
        k, target = matches[0]
        if (
            i < k <= i + 100
            and 0 <= target.block.anchor.page - row.block.anchor.page <= 5
            and (
                not row.text.startswith(("In the next", "下一节"))
                or not any(b.kind == "heading" for b in blocks[i + 1 : k - 1])
            )
        ):
            yield row.uid, (target.uid,)


def contextual_decisions(body, sentences, order, first_copy, profile, plan):
    """Find redundancy in source order, independently of summary scores."""
    classifications = {s.uid: classify(s) for s in sentences}
    by_id = {s.uid: s for s in sentences}
    enumerations = {
        uid: links
        for uid, links in enumeration_support(body)
        if uid in classifications
        and classifications[uid][0] != "P0"
        and all(target in classifications for target in links)
    }
    numbered = {
        uid: links
        for uid, links in plan.numbered.items()
        if uid in classifications
        and classifications[uid][0] != "P0"
        # Only a named forward destination may cite another chapter.
        # Require the full retained context to pass alignment and glyph checks.
        and (
            RUN_IN.fullmatch(by_id[uid].text)
            or RESULT_MAP.fullmatch(by_id[uid].text)
            or named_outline(by_id[uid].text)
            or all(":" not in target or target in classifications for target in links)
        )
    }
    pairs = {
        uid: links
        for uid, links in paired_support(body)
        if uid in classifications
        and classifications[uid][0] != "P0"
        and all(target in classifications for target in links)
    }
    introductions = {}
    repeats = {
        uid: links
        for uid, links in background_support(body)
        if uid in classifications and all(target in classifications for target in links)
    }
    whole = {}
    partial = set()
    if profile.compression == "focus":
        for members, links in paragraph_support(body):
            if links and all(
                uid in classifications and links[uid][0] in classifications
                for uid in members
            ):
                whole.update(links)
                plan.paragraphs.append(members)
            else:
                partial.update(members)
    duplicates = {}
    seen = {}
    # No support outside the current subsection for contextual restatements.
    readable_headings = {
        b.id for b in body if b.kind == "heading" and printable(b.text)
    }
    grouped = {}
    for sentence in sentences:
        grouped.setdefault(sentence.block.id, []).append(sentence)
    positions = {(s.block.id, s.index): s for s in sentences}
    for block in body:
        if block.kind == "heading":
            seen.clear()
        group = grouped.get(block.id, [])
        group.sort(key=lambda s: s.index)
        for s in group:
            if classifications[s.uid][1] == SIGNPOST:
                targets = heading_support(s, body, order[block.id])
                if targets and readable_headings.issuperset(targets):
                    introductions[s.uid] = targets
            match = RESTATEMENT.match(s.text)
            if match and classifications[s.uid][1] == RECAP:
                phrase = s.text[match.end() :]
                prior = seen.get(phrase) or seen.get(phrase[:1].upper() + phrase[1:])
                if (
                    prior
                    and not REFERENCE_BACK.search(prior.text)
                    and complete(prior.text)
                    and recap_matches(s.text, [prior.text])
                ):
                    repeats[s.uid] = (prior.uid,)
            prior = seen.setdefault(s.text, s)
            if prior is not s and prior.block.anchor.page <= s.block.anchor.page:
                duplicates[s.uid] = prior
    # Same-page repeats require a retained copy in this very subsection.
    # The independent audit counts occurrences instead of testing absence.
    repeated = {t for t, n in Counter(x.text for x in sentences).items() if n > 1}
    counts = Counter((s.block.anchor.page, s.text) for s in sentences)
    verified_copies = set()
    for s in sentences:
        page = s.block.anchor.page
        level, reason = classifications[s.uid]
        if s.uid in plan.reserved:
            if level != "P0":
                level, reason = "P1", "保留前文导读的原句依据"
                if plan.paper_map and s.uid in plan.paper_map.protected:
                    reason = "全文观点、推理或后文依据"
        elif s.uid in whole:
            level, reason = "P2", "前段已按原顺序保留整段表述"
            verified_copies.add(s.uid)
            plan.cut_support[s.uid] = whole[s.uid]
        elif s.uid in partial and reason in (UNCERTAIN, CONTEXT_ONLY, RECAP):
            level, reason = "P1", "段落仅部分重复"
        elif profile.compression == "focus" and s.uid in pairs:
            level = "P2"
            reason = (
                "作者与单位已按原顺序完整保留"
                if ADDRESSES.fullmatch(s.text)
                else "后文章节已逐字重述导读内容"
            )
            plan.cut_support[s.uid] = pairs[s.uid]
        elif profile.compression == "focus" and s.uid in numbered:
            level = "P3"
            if RUN_IN.fullmatch(s.text):
                reason = "前段已说明主题，后续段首按原序逐项展开"
            elif RESULT_MAP.fullmatch(s.text):
                reason = "目标节标题与图表说明已共同保留结果类型"
            elif SECTION_MAP.fullmatch(s.text):
                reason = "本节标题与紧随的分节说明已列出全部子节"
            elif discussion_topics(s.text):
                reason = "讨论导读的各个主题均有对应的原文论述"
            elif retrospective(s.text):
                reason = "已保留同章前节的实验操作和本节的新操作"
            elif DETAIL.fullmatch(s.text):
                reason = "段末导读的前句和目标节标题均已保留"
            elif floating_pointer(s.text):
                reason = "同页题注与保留的正文均能定位图表主题"
            elif pointer(s.text):
                reason = "同页图表及题注已标明内容位置"
            else:
                reason = "编号导读已由对应标题或前文逐项说明"
            plan.cut_support[s.uid] = numbered[s.uid]
        elif profile.compression == "focus" and s.uid in enumerations:
            level, reason = "P2", "原段已逐项展开并保留列举内容"
            plan.cut_support[s.uid] = enumerations[s.uid]
        elif profile.compression == "focus" and s.uid in introductions:
            level, reason = "P3", "相邻标题已列出全部导读主题"
            plan.cut_support[s.uid] = introductions[s.uid]
        elif (
            profile.compression == "focus"
            and s.uid in repeats
            and level != "P0"
            and not protected_tokens(s.text)
            and complete(s.text)
        ):
            level, reason = "P2", "本节已有相同表述"
            plan.cut_support[s.uid] = repeats[s.uid]
        elif (
            profile.compression == "focus"
            and reason in (UNCERTAIN, CONTEXT_ONLY)
            and s.uid in duplicates
            and (
                duplicates[s.uid].block.anchor.page == page or counts[page, s.text] == 1
            )
            and (len(s.text) >= 45 or len(re.findall(r"[一-鿿]", s.text)) >= 16)
            and not depends_on_previous(s.text)
        ):
            prior = duplicates[s.uid]
            verified_copies.add(s.uid)
            level, reason = (
                "P3",
                "同页本节已有完全相同的原句"
                if prior.block.anchor.page == page
                else "本节前页已有完全相同的原句",
            )
            plan.cut_support[s.uid] = (prior.uid,)
        elif (
            profile.compression == "focus" and reason == UNCERTAIN and len(s.text) < 190
        ) and repeats_topic(s, positions):
            level, reason = "P3", "相邻原句已列出逐项导读的主题"
            plan.cut_support[s.uid] = (positions[s.block.id, s.index - 1].uid,)
        plan.decisions[s.uid] = level, reason
    for s in sentences:
        if (
            s.text in repeated
            and s.uid not in verified_copies
            and (
                s.block.anchor.page == first_copy[s.text].block.anchor.page
                or counts[s.block.anchor.page, s.text] > 1
            )
            and plan.decisions[s.uid][0] in ("P2", "P3")
        ):
            plan.decisions[s.uid] = ("P1", "保留重复原句的首次出现")
    # Avoid deleting an isolated statement on its own, or stripping every
    # complete sentence out of a paragraph just because its terms recur.
    for group in grouped.values():
        if all(plan.decisions[x.uid][0] in ("P2", "P3") for x in group):
            lead = group[0]
            if plan.decisions[lead.uid][0] == "P2" and lead.uid not in plan.cut_support:
                plan.decisions[lead.uid] = ("P1", "段落主要表述")
    protect_context(body, sentences, plan, introductions.keys() | numbered.keys())
    # A cited sentence must survive both deletion and later proof folding.
    for s in sentences:
        if plan.decisions[s.uid][0] not in ("P2", "P3"):
            continue
        for target in plan.cut_support.get(s.uid, ()):
            # The opening that confirms a named topic may be in a later chapter.
            if ":" in target:
                plan.reserved.add(target)
            if target in plan.decisions and plan.decisions[target][0] in ("P2", "P3"):
                plan.decisions[target] = ("P1", "保留重复表述的原句")
    return (
        introductions.keys()
        | repeats.keys()
        | enumerations.keys()
        | numbered.keys()
        | pairs.keys()
        | whole.keys()
    )


def excluded_material(blocks):
    blocked = {uid for members, _ in paragraph_support(blocks) for uid in members}
    proof = False
    for b in blocks:
        if b.kind == "heading":
            proof = False
        if re.match(r"^(?:Proof\.|证明[。:：])", b.text):
            proof = True
        if proof:
            blocked.update(f"{b.id}:{i}" for i, _ in enumerate(split(b.text), 1))
            if re.search(r"[□∎]", b.text):
                proof = False
    return blocked


def secondary_material(blocks):
    """Score original sections before abridgement, including excluded sentences."""
    blocked = excluded_material(blocks)
    for _, group in groupby(context_rows(blocks), key=lambda item: item[1]):
        rows = list(group)
        incoming = {uid for _, _, refs in rows for uid in refs}
        sentences = [s for s, _, _ in rows if len(s.text) <= 450]
        counts = Counter(s.text for s in sentences)
        graph = dict(contexts(sentences))
        for s, _, _ in rows:
            uid = s.uid
            c = graph.get(uid)
            if (
                not c
                or uid in incoming
                or uid in blocked
                or counts[s.text] != 1
                or not complete(s.text)
                or protected_tokens(s.text)
                or classify(s)[0] != "P1"
                or topics(s.text)
                or RESTATEMENT.match(s.text)
                or pointer(s.text)
                or outline_topic(s.text)
                or retrospective(s.text)
                or discussion_topics(s.text)
                or not re.fullmatch(r"[a-zA-Z一-鿿 ,.'’—–，。-]+", s.text)
            ):
                continue
            reason = role(s.text, c)
            if not reason:
                continue
            if reason != AUTO and (
                next(protection_signals(s.text), None)
                or SCOPE.search(s.text)
                and reason == "导读或回顾"
            ):
                continue
            yield uid, (c, reason)


def select_secondary(sentences, plan, proposals, profile, digest, capacity):
    by_id = {s.uid: s for s in sentences}

    def quote(uid):
        s = by_id[uid]
        return {"id": uid, "text": s.text, "page": s.block.anchor.page}

    # Determine independent choices before consulting user preferences.
    # Toggling a choice must never cause a different sentence to disappear.
    locked = set()
    eligible = [(uid, *proposals[uid]) for uid in by_id if uid in proposals]
    eligible.sort(
        key=lambda p: (
            p[2] != AUTO,
            -p[1].repeated,
            p[1].importance - p[1].coverage,
        )
    )
    for uid, context, reason in eligible:
        if capacity <= 0:
            break
        if (
            uid in locked
            or uid in plan.reserved
            or plan.decisions[uid][0] != "P1"
            or uid in plan.cut_support
            or uid in plan.numbered
            or uid in plan.restored
            or not all(
                link in by_id
                and link not in locked
                and plan.decisions[link][0] in ("P0", "P1")
                for link in context.anchors
            )
        ):
            continue
        locked.update([uid, *context.anchors])
        capacity -= 1
        if reason != AUTO:
            key = choice(digest, uid, by_id[uid].text)
            if key not in profile.omit or uid in profile.keep:
                plan.suggestions.append(
                    dict(
                        quote(uid),
                        reason=reason,
                        choice=key,
                        support=[quote(x) for x in context.anchors],
                    )
                )
                continue
            plan.approved[uid] = key
        plan.decisions[uid] = ("P2", reason)
        plan.cut_support[uid] = context.anchors
        plan.reserved.update(context.anchors)
        plan.contextual[uid] = context
        plan.removed.add(uid)


def decide(
    body, options, plan, reviewer, supported, profile, technical, proposals, digest
):
    plan.chapter_paragraphs.update(b.id for b in body if b.kind == "paragraph")
    sentences, frequencies = ranked(body)
    if supported:
        invalid = {s.uid for s in sentences if not supported(s)}
        plan.unaligned.update(invalid)
        plan.unverified.update(
            s.block.anchor.page for s in sentences if s.uid in invalid
        )
        sentences = [s for s in sentences if s.uid not in invalid]
    first = body[0]
    title = first.text if first.kind == "heading" else "正文"
    order = {b.id: i for i, b in enumerate(body)}
    first_copy = {}
    for s in sorted(sentences, key=lambda s: (order[s.block.id], s.index)):
        first_copy.setdefault(s.text, s)
    signposts = contextual_decisions(body, sentences, order, first_copy, profile, plan)
    unique = [
        s
        for s in sentences
        if first_copy[s.text] is s
        and not NAVIGATION.fullmatch(s.text)
        and s.uid not in signposts
    ]
    from .argument import primary_evidence

    unique = primary_evidence(body, unique)
    chosen = highlights(unique, body, profile.depth)
    cards = (
        list(make_cards(title, unique, frequencies, plan.answers, technical))
        if options.flashcards or options.concise
        else []
    )
    if reviewer and sentences:
        chosen = reviewer.select(sentences, chosen, plan)
        if profile.depth == "brief":
            chosen = chosen[:2]
    evidence = {s.uid for s in chosen} | {card.evidence.uid for card in cards}
    plan.reserved.update(evidence)
    for s in sentences:
        if s.uid in evidence and plan.decisions[s.uid][0] != "P0":
            plan.decisions[s.uid] = ("P1", "小结或闪卡依据")
    if options.concise:
        eligible = [
            s for s in reversed(sentences) if plan.decisions[s.uid][0] in ("P2", "P3")
        ]
        eligible.sort(key=lambda s: plan.decisions[s.uid][0], reverse=True)
        limit = min(max(0, len(sentences) - 1), math.ceil(len(sentences) * 0.35))
        plan.removed.update(s.uid for s in eligible[:limit])
        if proposals:
            select_secondary(
                sentences, plan, proposals, profile, digest, limit - len(eligible)
            )
        for uid in set(profile.keep) & plan.removed:
            plan.removed.remove(uid)
            plan.restored[uid] = "手动保留"
    if reviewer and sentences:
        chosen = reviewer.review(sentences, chosen, plan)
    plan.chapter_ids.append(tuple(s.uid for s in sentences))
    plan.chapters.append(
        {
            "title": title,
            "block": first.id,
            "page": first.anchor.page,
            "candidates": len(sentences),
            "decision_reasons": dict(
                Counter(plan.decisions[s.uid][1] for s in sentences)
            ),
            "summary_ids": [s.uid for s in chosen],
        }
    )
    plan.summaries.extend(chosen)
    if options.flashcards:
        plan.cards.extend(cards)
    return chosen


def retain_outline_context(blocks, plan):
    """A surviving 'as follows' must introduce at least its first numbered row."""
    pending = False
    for block in blocks:
        if block.kind != "paragraph":
            pending = False
            continue
        for i, text in enumerate(split(block.text)):
            uid = f"{block.id}:{i + 1}"
            if (
                pending
                and uid in plan.removed
                and uid in plan.numbered
                and outline_number(text)
            ):
                plan.removed.remove(uid)
                plan.restored[uid] = "保留导读开场句指向的首项"
            pending = uid not in plan.removed and bool(OUTLINE_LEAD.fullmatch(text))


def abridge(paper, removed):
    result = []
    for b in paper.blocks:
        if b.kind != "paragraph":
            result.append(b)
            continue
        parts = list(split(b.text))
        keep = [t for i, t in enumerate(parts, 1) if f"{b.id}:{i}" not in removed]
        if len(keep) == len(parts):
            result.append(b)
        elif keep:
            text = "".join(
                t if i == 0 or keep[i - 1][-1] in "。？！" else " " + t
                for i, t in enumerate(keep)
            )
            result.append(replace(b, text=text))
    return replace(paper, blocks=tuple(result))


def vocabulary_target(blocks, start, stop, before):
    """Keep one short stretch of connected prose or display math uninterrupted."""
    target = start
    page = blocks[start].anchor.page
    for index in range(start + 1, min(stop, start + 7)):
        left, right = blocks[target], blocks[index]
        if right.id in before or right.anchor.page not in (page, page + 1):
            break
        if right.kind in ("folio", "watermark", "running_header"):
            continue
        if right.kind == "figure" and left.text.rstrip().endswith((":", "：")):
            # Do not separate a diagram from either its lead-in or its caption.
            if index + 1 < stop and blocks[index + 1].kind == "caption":
                caption = blocks[index + 1]
                if caption.anchor.page != right.anchor.page or caption.id in before:
                    break
                return index + 1
            return index
        if right.kind not in ("paragraph", "formula"):
            break
        if left.kind == "paragraph" and re.search(
            r"""[.!?。！？]["'”’」』）)]*(?:\^\(\d+\))?$""", left.text.rstrip()
        ):
            break
        if left.kind == "formula" and re.match(r"[A-Z][a-z]+\s", right.text):
            break
        if right.kind == "paragraph":
            if re.match(r"[•‣▪∗©]|\d+[A-Za-z]|[\d-]+$|https?://", right.text):
                break
            # Equations often continue with a detached subscript or denominator.
            if not (
                right.text[:1].islower()
                or re.match(r"[一-鿿_^(，,∼∇]|\[\d|@@?\w|\d+\s*[→∇)]", right.text)
                or left.text.endswith(("-", "\xad"))
                or re.search(r"\b(?:of|to|into|and|or|the|by|with)$", left.text)
            ):
                break
        target = index
    return target


def vocabulary_text(terms):
    first = terms[0]
    prefix = "生词  ·  "
    if first.get("display_page", first["page"]) != first["page"]:
        prefix += f"原文第 {first['page']} 页  ·  "
    return prefix + "   /   ".join(
        t["word"] + "  " + t["meaning"] + ("（AI）" if t["source"] == "dsh" else "")
        for t in terms
    )


def term_matcher(profile, technical, neural):
    custom = profile.entries()
    if any(not printable(v) for v in custom.values()):
        raise ConversionError("术语表含无法显示的字形，请修改后重试。")
    # Match custom entries first, including short acronyms and hyphenated words.
    pattern = None
    if custom:
        words = [
            re.escape(k)
            if not k.isascii()
            else r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])"
            for k in sorted(custom, key=len, reverse=True)
        ]
        pattern = re.compile("|".join(words), re.IGNORECASE)

    def matches(text):
        if pattern:
            for m in pattern.finditer(text):
                key = m[0].casefold()
                if key in custom:
                    yield key, m[0], custom[key], "custom"
            # Exclude exactly the matched spans, even when a custom phrase
            # was already annotated elsewhere. Never join the surrounding words.
            text = pattern.sub("\x00", text)
        if profile.words != "custom":
            for key, word, meaning in vocabulary(
                text,
                technical=technical,
                neural=neural,
                curated=(technical or neural) and profile.words == "auto",
            ):
                if word.casefold() in custom or key in custom:
                    continue
                origin = (
                    "technical"
                    if technical and key in computing()
                    else "special"
                    if key in SPECIAL or key in PHRASES or (neural and key in GLOSSES)
                    else "general"
                )
                yield key, word, meaning, origin

    return matches


def study(
    paper: Paper,
    options: StudyOptions,
    outline=(),
    *,
    plan=None,
    model_only=False,
    reviewer=None,
    supported=None,
    profile=DEFAULT_PROFILE,
):
    plan = Plan() if plan is None else plan
    semantic = options.concise and profile.compression == "semantic"
    if semantic:
        if reviewer:
            raise ConversionError("本地语义精简不能与外部模型复核同时启用。")
        profile = replace(profile, compression="focus")
    technical = bool(
        re.search(
            r"\b(?:software|programming|compiler|algorithms?|computation|runtime)\b|软件|编程|算法|编译器",
            paper.title + " " + " ".join(b.text for b in paper.blocks[:25]),
            re.IGNORECASE,
        )
    )
    neural = options.vocabulary and neural_context(
        paper.title
        + " "
        + " ".join(
            b.text for b in paper.blocks[:25] if b.kind in ("heading", "paragraph")
        )
    )
    before, after = {}, {}
    if options.summaries or options.flashcards or options.concise or reviewer:
        bodies = list(chapters(paper, outline))
        if model_only and options.summaries:
            plan.abstract_blocks = abstract_region(paper, bodies)
            if (
                plan.abstract_blocks
                and len(bodies) > 1
                and bodies[0][0] == plan.abstract_blocks[0]
            ):
                bodies = bodies[1:]
        if semantic:
            from .semantic import prepare

            prepare(paper, bodies, plan, supported)
        plan.numbered = dict(numbered_support(paper.blocks, supported))
        proposals = (
            dict(secondary_material(paper.blocks))
            if options.concise and profile.compression == "focus" and not reviewer
            else {}
        )
        for body in bodies:
            first = body[0]
            if model_only:
                # DSH builds guides and cards from the ordered body, independently
                # of the local extractive highlighter and its depth preference.
                plan.study_bodies.append(body)
                plan.chapter_ids.append(())
                plan.chapters.append(
                    {
                        "title": first.text if first.kind == "heading" else "正文",
                        "block": first.id,
                        "page": first.anchor.page,
                        "summary_ids": [],
                        "candidates": 0,
                        "decision_reasons": {},
                    }
                )
                continue
            chosen = decide(
                body,
                options,
                plan,
                reviewer,
                supported,
                profile,
                technical,
                proposals,
                paper.source_hash,
            )
            if options.summaries and chosen:
                notes = [
                    Block(
                        first.id + ".overview",
                        "overview",
                        "本章要点  ·  原文摘录",
                        first.source_ids,
                        first.anchor,
                    )
                ]
                notes.extend(
                    Block(
                        f"{first.id}.summary{n}",
                        "summary",
                        f"原文第 {s.block.anchor.page} 页  ·  {s.text}",
                        s.block.source_ids,
                        s.block.anchor,
                        has_scripts=s.block.has_scripts,
                    )
                    for n, s in enumerate(chosen)
                )
                (after if first.kind == "heading" else before)[first.id] = notes
    seen = set()
    matches = term_matcher(profile, technical, neural) if options.vocabulary else None
    annotated = []
    pending = {}
    last_target = -1
    end = study_end(paper.blocks)
    for index, b in enumerate(paper.blocks):
        annotated.extend(before.get(b.id, ()))
        annotated.append(b)
        annotated.extend(after.get(b.id, ()))
        if (
            options.vocabulary
            and index < end
            and b.kind == "paragraph"
            and not re.search(r"(?:\.\s*){3}|https?://", b.text)
        ):
            notes = []
            for key, word, meaning, origin in matches(b.text):
                if key not in seen and printable(word + meaning):
                    notes.append(
                        {
                            "word": word,
                            "meaning": meaning,
                            "source": origin,
                            "page": b.anchor.page,
                            "id": b.id,
                        }
                    )
                    seen.add(key)
                if len(notes) == 3:
                    break
            if notes:
                # Never let a later annotation overtake an earlier one.
                last_target = max(
                    last_target, vocabulary_target(paper.blocks, index, end, before)
                )
                if last_target != index:
                    for term in notes:
                        term["display_page"] = paper.blocks[last_target].anchor.page
                        term["after_id"] = paper.blocks[last_target].id
                plan.terms.extend(notes)
                pending.setdefault(last_target, []).append(
                    Block(
                        b.id + ".words",
                        "vocabulary",
                        vocabulary_text(notes),
                        b.source_ids,
                        b.anchor,
                    )
                )
        annotated.extend(pending.pop(index, ()))
    if semantic:
        from .semantic import select_cuts

        select_cuts(paper.blocks, plan, profile.keep, profile.omit, paper.source_hash)
    retain_paragraphs(plan)
    if plan.removed and plan.numbered:
        retain_outline_context(paper.blocks, plan)
    short = abridge(paper, plan.removed)
    if plan.removed:
        # Keep a real source target for every surviving running footer.
        present = {
            b.anchor.page
            for b in short.blocks
            if b.kind not in ("folio", "watermark", "running_header") and b.anchor
        }
        orphans = {
            b.anchor.page for b in short.blocks if b.kind in ("folio", "running_header")
        } - present
        if orphans:
            for b in paper.blocks:
                if b.anchor and b.anchor.page in orphans and b.kind == "paragraph":
                    for i, _ in enumerate(split(b.text), 1):
                        uid = f"{b.id}:{i}"
                        if uid in plan.removed:
                            plan.removed.remove(uid)
                            plan.restored[uid] = "保留该页正文"
            if plan.numbered:
                retain_outline_context(paper.blocks, plan)
            short = abridge(paper, plan.removed)
    return (
        replace(paper, blocks=tuple(annotated)),
        short,
        plan.cards,
    )

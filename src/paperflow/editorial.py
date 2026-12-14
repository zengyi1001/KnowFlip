"""Structural evidence for deletion-only reading. No text generation."""

import re
from itertools import pairwise

# Accept nominal signposts, not sentences containing findings or qualifications.
INTRO = re.compile(
    r"(?:(?:this (?:subsection|section|chapter)|the following (?:section|chapter)) "
    r"(?:describes|outlines|surveys|reviews|discusses|covers|provides (?:a |an )?(?:(?:brief|short|concise) )?overview of)"
    r"|(?:in this (?:section|chapter),? )?we (?:now |next |briefly )?(?:describe|review|outline|discuss|turn to|give an overview of)) "
    r"(?:the |our )?([a-zA-Z -]{3,96})"
    r"(?:[—–]the (two|three|four) (?:[a-z]+ )?(?:topics|themes|pillars|foundations|subjects|areas|concepts) "
    r"(?:of|underlying|in) (?:our|this) (?:work|study|paper|chapter))?\.",
    re.IGNORECASE,
)
ZH_INTRO = re.compile(
    r"(?:本[章节](?:将|主要)?|(?:下面|接下来)我们(?:将)?)(?:简要)?(?:介绍|概述|讨论|回顾|说明)"
    r"([一-鿿、]{2,42})。"
)
PREFIX = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s*|[IVX]+\.\s*|第[一二三四五六七八九十百\d]+[章节]\s*)"
)
SCOPE = re.compile(
    r"\b(?:under|during|after|before|among|versus|against|by|only|with|without|when|where|if|as|which|"
    r"that|than|from|is|are|has|have|will|may|must|can|should|not|never|"
    r"greater|higher|lower|least|most|each|then|ordered|restricted|limited|better|worse|effects? of)\b"
    r"|由|前提|超过|之后|之前|若|必须|低于|高于|依据|当|仅|未|无|不|排序|顺序|导致|影响|条件|差异|范围|按|从|到|至",
    re.IGNORECASE,
)
RESTATEMENT = re.compile(
    r"^(?:As (?:already |previously )?(?:noted|mentioned|stated|discussed)(?: above| earlier)?, |"
    r"In other words, |To put it another way, |Put differently, |In short, |"
    r"换句话说，|换言之，|简言之，|也就是说，|To reiterate, |To repeat, |如(?:上文|前面|前文|前)(?:所述|提到|所说)，|再次强调，)"
)


def recap_clauses(text):
    """Recognize coordination without treating adversatives as conjunctions."""
    marker = RESTATEMENT.match(text)
    phrase = text[marker.end() :] if marker else text
    if phrase.endswith("。"):
        pieces = phrase[:-1].split("，")
    elif phrase.endswith("."):
        pieces = phrase[:-1].split(", and ")
    else:
        return ()
    if not 2 <= len(pieces) <= 4:
        return ()
    return tuple(part + phrase[-1] for part in pieces)


def recap_matches(text, originals):
    """Require original order, exact words and only unambiguous case changes."""
    marker = RESTATEMENT.match(text)
    if len(originals) == 1 and marker:
        parts = (text[marker.end() :],)
    else:
        parts = recap_clauses(text)
    return (
        bool(parts)
        and len(parts) == len(originals)
        and all(
            (len(part) >= 20 or len(re.findall(r"[一-鿿]", part)) >= 12)
            and (
                original == part
                or (
                    re.match(r"(?:the|a|an|our|we|both|each|all) ", part)
                    and original == part[:1].upper() + part[1:]
                )
            )
            for original, part in zip(originals, parts, strict=True)
        )
    )


def topics(text):
    match = INTRO.fullmatch(text)
    if (
        match
        and not SCOPE.search(match[1])
        and not re.search(r"\b(?:how|why|to)\b", match[1], re.IGNORECASE)
    ):
        if re.fullmatch(
            r"(?:next|following) (?:chapter|section)", match[1], re.IGNORECASE
        ):
            return ()
        noun = re.sub(
            r" (?:for|of) our (?:models?|study|experiments?)$",
            "",
            match[1],
            flags=re.IGNORECASE,
        )
        noun = re.sub(
            r" (?:process|regime|procedure|framework|setup)$",
            "",
            noun,
            flags=re.IGNORECASE,
        )
        parts = re.split(r" and ", noun, flags=re.IGNORECASE)
        if (
            match[2]
            and len(parts) != {"two": 2, "three": 3, "four": 4}[match[2].lower()]
        ):
            return ()
        # A coordinated list can use a shared plural head, e.g. lake and river systems.
        if len(parts) > 1:
            parts[-1] = re.sub(
                r" (?:systems|methods|models|theories|techniques)$",
                "",
                parts[-1],
                flags=re.IGNORECASE,
            )
        if all(re.fullmatch(r"[A-Za-z][A-Za-z -]{2,}", part) for part in parts):
            return tuple(parts)
    zh = ZH_INTRO.fullmatch(text)
    if zh and not SCOPE.search(zh[1]):
        parts = re.split(r"、|与|和|及", zh[1])
        if all(len(part) >= 2 for part in parts):
            return tuple(parts)
    return ()


def matches_topic(topic, heading):
    part = topic.casefold()
    title = PREFIX.sub("", heading).strip().casefold()
    return title == part or (part.isascii() and title == part + "s")


def heading_support(sentence, body, position):
    """Require exact topic headings in author order, close to the signpost."""
    pending = list(topics(sentence.text))
    if not pending:
        return ()
    first = position
    while first > 0 and body[first].kind != "heading" and position - first < 8:
        first -= 1
    matched = []
    for block in body[first : position + 32]:
        if (
            block.kind != "heading"
            or abs(block.anchor.page - sentence.block.anchor.page) > 2
        ):
            continue
        if matches_topic(pending[0], block.text):
            matched.append(block.id)
            pending.pop(0)
            if not pending:
                return tuple(matched)
    return ()


# Enumerations are eligible only when their original paragraph supplies
# the subject and each promised comparison. Counts alone are insufficient.
COMPARISON = re.compile(
    r"(?:(?P<n>Two|Three) (?:traits|features|differences) (?:separate|distinguish) "
    r"these (?:systems|methods|approaches|models) from (?P<other>[A-Z][\w-]+)|"
    r"(?:The two (?:paradigms|approaches|methods|systems|models)|"
    r"(?P<left>[A-Z][\w-]+) and (?P<right>[A-Z][\w-]+)) "
    r"(?:then )?differ (?:in|on|along) (?P<count>two|three) (?:ways|respects|axes|aspects))\."
)
ORDINAL = re.compile(r"^(?:(First|Second|Third|Fourth|Finally),|\(([1-9])\))\s+")
CONTRAST = re.compile(
    r"\b(?:whereas|unlike|instead|in contrast|versus|rather than|but)\b", re.IGNORECASE
)
NAMED_LIST = re.compile(
    r"(?:本文|我们|本研究)(?:考虑了|讨论|介绍)(?:以下)?(?:两|二)种(?:方式|方法|方案)"
    r"(?:来实现(?P<topic>[A-Za-z一-鿿]{2,18}))?[：:]"
    r"(?P<a>[一-鿿]{2,12})(?:和|与|、)(?P<b>[一-鿿]{2,12})。"
)


def enumeration_basis(text, lead, following):
    """Return offsets of the retained evidence relative to a list introduction."""
    if not lead or len(following) < 2 or not lead[-1].endswith((".", "。")):
        return ()
    if match := NAMED_LIST.fullmatch(text):
        if match["topic"] and match["topic"] not in lead[-1]:
            return ()
        if match["a"] == match["b"] or any(
            not re.match(
                r"(?:首先|其次|另外一种|另一种|其次，)?(?:在|对于)?"
                + term
                + r"(?:中|时|下|，|采用|通过)",
                item,
            )
            or not item.endswith("。")
            or len(item) < len(term) + 10
            for term, item in zip((match["a"], match["b"]), following[:2], strict=True)
        ):
            return ()
        if len(following) > 2 and re.match(
            r"^(?:第三|另外一种|另一种|最后)", following[2]
        ):
            return ()
        return (-1, 1, 2)

    match = COMPARISON.fullmatch(text)
    if not match:
        return ()
    count = 3 if (match["n"] or match["count"]).lower() == "three" else 2
    first = ORDINAL.match(following[0])
    if not first:
        return ()
    expected = ("First", "Second", "Third") if first[1] else ("1", "2", "3")
    basis = []
    names = (
        {match["other"]}
        if match["other"]
        else {match["left"], match["right"]}
        if match["left"]
        else set()
    )
    if match["left"] and len(names) != 2:
        return ()
    if match["other"] and not re.search(
        r"\b(?:[A-Z]{2,}|[A-Z][a-z]+[A-Z]\w*|systems|methods|approaches|models)\b",
        lead[-1],
    ):
        return ()
    shared = None
    for i, item in enumerate(following, 1):
        number = ORDINAL.match(item)
        if not number:
            continue
        if len(basis) >= count or (number[1] or number[2]) != expected[len(basis)]:
            return ()
        claim = item[number.end() :]
        if not claim.endswith(".") or not CONTRAST.search(claim):
            return ()
        exact = set(re.findall(r"(?<![\w-])[A-Z][a-zA-Z0-9]{1,}(?![\w-])", claim))
        if not names.issubset(exact):
            return ()
        if match["left"] and not any(
            (match["left"] in claim[: m.start()] and match["right"] in claim[m.end() :])
            or (
                match["right"] in claim[: m.start()]
                and match["left"] in claim[m.end() :]
            )
            for m in CONTRAST.finditer(claim)
        ):
            return ()
        # An acronym can occur as a hyphenated modifier in a later list item.
        recurring = set(re.findall(r"\b[A-Z][a-zA-Z0-9]+\b", claim)) - {
            "First",
            "Second",
            "Third",
            "The",
            "In",
            "For",
            "This",
            "By",
            "On",
            "Unlike",
        }
        shared = recurring if shared is None else shared & recurring
        basis.append(i)
    if len(basis) != count:
        return ()
    # Resolve unnamed pairs through two recurring names, also present in the lead-in.
    if not names:
        for n in (1, 2):
            if n > len(lead):
                break
            prior = set(re.findall(r"[\w-]+", " ".join(lead[-n:])))
            if len(shared & prior) >= 2:
                return (*range(-n, 0), *basis)
        return ()
    return (-1, *basis)


# The only numeric tokens permitted here are physical section identifiers.
# A bare pointer is checked against its destination. A statement about the
# current section also needs a retained, numbered roadmap saying the same thing.
NUMBER = r"[1-9]\d{0,2}(?:\.\d{1,3}){0,4}"
SECTION_TITLE = re.compile(rf"^(?:第({NUMBER})节\s*|({NUMBER})\.?\s+)(.+)$")
EN_TOPIC = r"[a-zA-Z][a-zA-Z -]{2,78}"
ZH_TOPIC = r"[一-鿿]{2,32}"
POINTER = re.compile(
    rf"(?:Section ({NUMBER}) (?:reviews|discusses|outlines|covers|surveys) (?:the )?({EN_TOPIC})\."
    rf"|第({NUMBER})节(?:介绍|讨论|概述|回顾)({ZH_TOPIC})。)"
)
REPRISE = re.compile(
    rf"(?:This (?:sub)?section (reviews|discusses|presents|implements|realizes|covers|outlines|surveys) "
    rf"({EN_TOPIC}) \(Section ({NUMBER})\)\."
    rf"|本节(介绍|实现|讨论|回顾|概述)({ZH_TOPIC})[(（]第({NUMBER})节[)）]。)"
)


def section_reference(text):
    """Return the referenced number, topic and (for a reprise) exact action."""
    if match := POINTER.fullmatch(text):
        number, topic, cn, zh = match.groups()
        return number or cn, topic or zh, ""
    if match := REPRISE.fullmatch(text):
        verb, topic, number, action, zh, cn = match.groups()
        return number or cn, topic or zh, verb or action


def announces(text, number, verb, topic):
    """A standalone roadmap clause, not an embedded or conditional mention."""
    key = re.escape(number)
    phrase = re.escape(topic)
    if verb.isascii():
        pattern = (
            rf"(?:^|; )(?:and )?Section {key} {verb} {phrase}(?=[.;,]| over it[.;])"
        )
    else:
        pattern = rf"(?:^|；)第{key}节{verb}{phrase}(?=。|；)"
    return bool(re.search(pattern, text)) and not re.search(
        r"\b(?:unless|except|if|only|not|never|instead|without|limited|may|might|under)\b|若|除非|条件|可能|仅|不|未",
        text,
        re.IGNORECASE,
    )


# An author address footnote sometimes repeats the entire byline. Preserve the
# exact affiliation spelling and order. Only author capitalization and separators
# between records may differ.
ADDRESSES = re.compile(r"Authors?[’'] addresses: ([^.:@\d]+)\.")
AUTHOR = re.compile(r"([^,;]+), (.+)")


def matches_byline(text, byline):
    match = ADDRESSES.fullmatch(text)
    if not match:
        return False
    entries = re.split(r"; (?=[^,;]+, )", match[1])
    if not 2 <= len(entries) <= 16:
        return False
    remaining = byline.removesuffix(".")
    for entry in entries:
        fields = AUTHOR.fullmatch(entry)
        if not fields:
            return False
        name, institution = fields.groups()
        if not (
            2 <= len(name.split()) <= 8
            and name[0].isupper()
            and all(c.isalpha() or c in " -'’" for c in name)
            and institution[0].isupper()
            and "," not in institution
        ):
            return False
        prefix = name + ", " + institution
        upper = name.upper() + ", " + institution
        if remaining.startswith(prefix):
            remaining = remaining[len(prefix) :]
        elif remaining.startswith(upper):
            remaining = remaining[len(upper) :]
        else:
            return False
        if remaining and not remaining.startswith((" ", "; ")):
            return False
        remaining = remaining.removeprefix(";").removeprefix(" ")
    return not remaining


# Only editorial framing can differ. Never drop method steps merely because
# they repeat the same action in two places.
PREVIEW = re.compile(
    r"(?:In (?:a later|the next|the following) section, we (?:will )?|We (?:will next|then) )"
    r"((?:describe|review|discuss|outline|provide|survey) [^:;!?]{36,380}\.)"
    r"|(?:下一节|后文)(?:我们)?将((?:介绍|讨论|回顾|概述)[^：；！？]{16,140}。)"
)
SECTION_OPENING = re.compile(
    r"(?:\d+(?:\.\d+)*\.? [A-Z][a-zA-Z -]{2,55} )?"
    r"In this section,? we (.+\.)|本节(?:我们)?(.+。)"
)


# Whole-paper outlines have a different grammar from assertions in the
# scientific argument. Require an explicit lead-in and ordered destinations
# separately in study.py. A verb like "define" can only introduce a noun.
OUTLINE_LEAD = re.compile(
    r"(?:the (?:rest|remainder) of )?(?:this|the) (?:paper|article) is "
    r"(?:organi[sz]ed|structured|arranged) as follows(?:\.$|: )|"
    r"本文(?:的?(?:其余|剩余)部分)?的?(?:结构|内容)?安排如下(?:。$|：)",
    re.IGNORECASE,
)
ROMAN = {
    v: i
    for i, v in enumerate(
        ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"], 1
    )
}
ROMAN_TITLE = re.compile(r"^([IVX]{1,4})\. (.+)$")
OUTLINE_ROW = re.compile(
    r"(?:(?:Finally|Lastly), )?(?:(?:In )?(?:Section|Sect\.) ([1-9][0-9]?|[IVX]{1,4})\b|第([1-9][0-9]?)节)",
    re.IGNORECASE,
)
OUTLINE_PASSIVE = re.compile(
    r"(An example|Examples|Experiments|Results|Conclusions) (?:is|are) (?:shown|presented|given|reported) "
    r"in (?:section|sect\.) ([1-9][0-9]?|[IVX]{1,4})\.",
    re.IGNORECASE,
)


# A retained row can establish the sequence even when its subject is too
# specific to cut, or the rest of the sentence continues on the next page.
OUTLINE_CONTEXT = re.compile(
    r"(?:We (?:detail|describe|present|review) in |"
    r"The (?:details|results) of [A-Za-z -]{3,100} are (?:then )?(?:presented|reported) in )"
    r"(?:section|sect\.) ([1-9][0-9]?|[IVX]{1,4})(?=[ ,]|\.$)",
    re.IGNORECASE,
)


def outline_number(text):
    if row := OUTLINE_ROW.match(text):
        return (row[1] or row[2]).upper()
    if row := OUTLINE_PASSIVE.fullmatch(text):
        return row[2].upper()
    if row := OUTLINE_CONTEXT.match(text):
        return row[1].upper()


# A closed vocabulary of editorial topics prevents subject matter, technical
# qualifiers and relations from slipping through as a generic chapter pointer.
OUTLINE_TOPIC = (
    r"(?:background|related work|literature review|data(?:sets?)?|"
    r"(?:research |experimental )?(?:design|methods?|methodology|setup)|"
    r"experiments?|implementation|evaluation|(?:empirical |experimental )?results?|"
    r"discussion|conclusions?|future work|(?:(?:network|summary|descriptive|sample) )?statistics)"
)
OUTLINE_ACTION = (
    r"(?:describes?|introduces?|discuss(?:es)?|outlines?|presents?|reports?|"
    r"reviews?|defines?|covers?)"
)
OUTLINE_SUBJECT = re.compile(
    rf"(?:(?:we )?{OUTLINE_ACTION} (?:and {OUTLINE_ACTION} )?)"
    rf"(?:(?:the|our) )?(?:main )?({OUTLINE_TOPIC})"
    rf"(?: and (?:we {OUTLINE_ACTION} )?(?:the )?(?:conducted )?({OUTLINE_TOPIC}))?\.",
    re.IGNORECASE,
)
OUTLINE_ZH = re.compile(
    r"(?:介绍|讨论|概述|回顾|给出)(相关工作|研究背景|文献综述|数据集|研究方法|实验设计|实验结果|实验设置|数据与方法|结果与讨论|结论与展望)。"
)


# Match an editorial verb and a nominal object. The heading must reproduce
# that object in full, or the destination must explicitly introduce the name.
QUALIFIED_TOPIC = re.compile(
    r"\b(?:no|none|failed|negative|positive|first|last|second|third|new|novel|"
    r"necessary|required|sufficient|key|main|all|any|some|few|several|one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.IGNORECASE,
)
NAMED_TOPIC = re.compile(
    r"(?:we )?(?:describe|describes|present|presents|introduce|introduces|review|reviews) "
    r"(?:(?:the|our) )?([a-z][a-z-]{1,39} "
    r"(?:configurations?|architectures?|datasets?|models?|protocols?|algorithms?|experiments?|implementations?))\."
)
NAMED_ENTITY = re.compile(
    r"(?i:(?:we )?(?:describes?|presents?|introduces?|reviews?) (?:the )?)"
    r"((?:[a-z]+ ){0,2}(?:language|dataset|model|protocol|algorithm|framework|method) ([A-Z][A-Za-z-]{2,39}))\."
)


# A pointer at the end of a paragraph is not evidence by itself. Match a
# distinctive phrase in the preceding claim or an explicit topic in the title.
DETAIL = re.compile(
    rf"(?:See [Ss]ection (?P<see>{NUMBER}) for (?:more|further) details"
    rf"|For (?:more|further) details, see [Ss]ection (?P<for>{NUMBER})"
    rf"|We (?:take up|discuss|consider) the (?P<topic>[a-z]+(?:[- ][a-z]+){{0,3}}) "
    rf"(?:this suggests|raised here) in [Ss]ection (?P<named>{NUMBER}))\."
    rf"|(?:详情|详细内容|更多细节)(?:请)?(?:参见|见)第(?P<zh>{NUMBER})节。"
)


def detail_matches(match, title, prior):
    if not prior.endswith((".", "。")):
        return False
    if topic := match["topic"]:
        if SCOPE.search(topic) or QUALIFIED_TOPIC.search(topic):
            return False
        # Only an explicit topic title or a title naming its participants.
        return bool(
            re.fullmatch(
                re.escape(topic) + r"(?: with [a-zA-Z -]+)?", title, re.IGNORECASE
            )
        )
    if match["zh"]:
        return bool(re.fullmatch(r"[一-鿿]{4,32}", title) and title in prior)
    words = re.findall(r"[a-zA-Z]+(?:-[a-zA-Z]+)*", title.casefold())
    # A generic heading ("more details", "the method") cannot establish context.
    for first, second in pairwise(words):
        phrase = first + " " + second
        if min(len(first), len(second)) < 4 or phrase in {
            "more details",
            "further details",
            "this section",
        }:
            continue
        if re.search(
            r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-])", prior, re.IGNORECASE
        ):
            return True
    return False


def named_outline(text):
    if lead := OUTLINE_LEAD.match(text):
        text = text[lead.end() :]
    prefix = OUTLINE_ROW.match(text)
    if not prefix or prefix[2]:
        return None
    rest = text[prefix.end() :].removeprefix(",").lstrip()
    match = NAMED_ENTITY.fullmatch(rest)
    if match and not (SCOPE.search(match[1]) or QUALIFIED_TOPIC.search(match[1])):
        return match[1], match[2]


def outline_topic(text):
    """Recognize pure structural pointers, excluding extra assertions."""
    if lead := OUTLINE_LEAD.match(text):
        text = text[lead.end() :]
    if passive := OUTLINE_PASSIVE.fullmatch(text):
        return passive[1].casefold().removeprefix("an ")
    prefix = OUTLINE_ROW.match(text)
    if not prefix:
        return None
    rest = text[prefix.end() :].removeprefix(",").lstrip().casefold()
    if entity := named_outline(text):
        return entity[0]
    if (named := NAMED_TOPIC.fullmatch(rest)) and not (
        SCOPE.search(named[1]) or QUALIFIED_TOPIC.search(named[1])
    ):
        return named[1]
    if prefix[2]:
        if rest in ("总结全文。", "给出结论。"):
            return "结论"
        match = OUTLINE_ZH.fullmatch(rest)
        return match[1] if match else None
    if rest in (
        "concludes.",
        "concludes the paper.",
        "we conclude.",
        "we shall conclude.",
        "we conclude the paper.",
    ):
        return "conclusion"
    # Discard only the generic self-reference after "methods", never a
    # method name, subset, condition or description of the experiment.
    if re.fullmatch(
        r"we (?:describe|present|outline) (?:the |our )?methods? we (?:use|used|employ|employed)"
        r" in (?:our|this|the) (?:study|work|paper|analysis|investigation|experiments|investigations|analyses)"
        r"(?: and (?:experiments|analyses|investigations))?\.",
        rest,
    ):
        return "methods"
    if re.fullmatch(
        r"(?:we )?(?:discuss(?:es)?|reviews?) (?:important|relevant) related work\.",
        rest,
    ):
        return "related work"
    match = OUTLINE_SUBJECT.fullmatch(rest)
    if match:
        return " and ".join(group for group in match.groups() if group)
    return None


def outline_matches(topic, title):
    title = re.sub(r"^the ", "", title.casefold())
    if topic in ("method", "methods"):
        return title in ("method", "methods")
    if topic in ("example", "examples"):
        return title == topic or title.startswith(topic + ": ")
    if topic == "experiments" and title == "experimental results":
        return True
    if topic == "conclusion":
        return title in ("conclusion", "conclusions", "concluding remarks")
    return topic == title


# A subsection can briefly recall the procedure in an earlier sibling
# before introducing a new procedure. Do not match a result, scope or
# comparison, even if it repeats every term in the earlier paragraph.
REVIEW_ACTIONS = {
    "evaluated": "evaluating",
    "analyzed": "analyzing",
    "analysed": "analysing",
    "examined": "examining",
    "assessed": "assessing",
    "tested": "testing",
    "compared": "comparing",
}
LOOKBACK = re.compile(
    r"(?:Up (?:until|to) now|So far|Thus far|Previously), we (?:have )?"
    r"(?P<action>[a-z]+) the (?:performance|accuracy|efficiency|behavior|behaviour|"
    r"scalability|stability|reliability) of (?:[a-zA-Z][a-zA-Z-]* ){1,5}"
    r"(?:models|systems|methods|algorithms|networks|estimators|classifiers|protocols)\."
)
NEW_ACTION = re.compile(
    r"(?:(?:In this (?:part of the experiments|subsection|section)|Next|Now), we |We (?:now |next )?)"
    r"(?:combine|compare|consider|turn to|introduce|evaluate|examine|test|assess|analy[sz]e|investigate|study) "
)


def retrospective(text):
    """Return a literal, case-preserving matcher for the prior action and subject."""
    match = LOOKBACK.fullmatch(text)
    if not match or match["action"] not in REVIEW_ACTIONS:
        return None
    subject = text[match.end("action") : -1]
    if (
        SCOPE.search(subject)
        or QUALIFIED_TOPIC.search(subject)
        or re.search(
            r"\b(?:failed|failing|successful|poor|superior|inferior|and|or|for|vs|to)\b",
            subject,
            re.IGNORECASE,
        )
    ):
        return None
    action = match["action"]
    return re.compile(
        rf"We (?:{action}|(?:begin|start) (?:with|by) {REVIEW_ACTIONS[action]})"
        + re.escape(subject)
        + r"(?:\.| (?:at|using|on|with|in) [^;:?!]{2,190}\.)"
    )


# Closed editorial topics: a clause describing an actual finding, a restriction,
# or a specific unresolved question is never just a discussion outline.
DISCUSSION = re.compile(
    r"This (?:section|chapter) (?:examines|considers|discusses|reviews|explores) "
    r"(?:how (?:the|our) (model|system|approach|framework|paradigm|method) "
    r"(?:extends|applies) to (?:broader )?)?"
    r"([a-z ,]{8,130})\."
)
DISCUSSION_EVIDENCE = {
    "design tensions": r"\b(?:is (?:itself )?a (?:trade-off|design tension)|creates a design tension)\b",
    "open problems": r"\b(?:remains?|is) (?:an )?open problems?\b",
    "open questions": r"\b(?:remains?|is) (?:an )?open questions?\b",
    "limitations": r"\b(?:has (?:several|two|three) limitations|a limitation of|one limitation is)\b",
    "future work": r"\b(?:future work (?:will|should|could)|direction for future work)\b",
    "practical implications": r"\b(?:has practical implications|a practical implication)\b",
}
for field in ("engineering", "ethical", "practical", "operational", "environmental"):
    DISCUSSION_EVIDENCE[field + " concerns"] = (
        rf"\b(?:is an? {field} concern|raises {field} concerns)\b"
    )


def discussion_topics(text):
    match = DISCUSSION.fullmatch(text)
    if not match:
        return None
    parts = re.split(
        r",? and (?:(?:discusses|reviews|examines) (?:the )?)?|, ",
        match[2].removeprefix("the "),
    )
    if (
        2 <= len(parts) <= 4
        and len(parts) == len(set(parts))
        and all(part in DISCUSSION_EVIDENCE for part in parts)
    ):
        return match[1], parts

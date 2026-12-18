"""Produce a connected radio script from the original, then audit it in context."""

import re

from . import ConversionError, direction
from .dialogue import near_duplicate, validate, validate_turn
from .episode import (
    AMOUNT,
    RULES,
    bigrams,
    clean_line,
    missing_answer,
    outline,
    request,
    units,
)
from .podcast_progress import advance

VOICE = (
    RULES
    + """
两位专业电台搭档在向听众转述刚听完的节目。原文是他们听到的录音，嘉宾不在现场。仅用第三人称讲录音中的经历。不得把某段话安到具体人名头上，转写没有可靠的发言人标签。不要用“我、你、咱”代替录音中的人。不确定的专名、转写自相矛盾的年份、次数、时长和金额全部省略。不要给发言人起名。不要把揣测、计划写成事实。不能编因果。
写得像两个聪明的朋友认真聊天，明快、自然、克制，普通话，不儿化。有人复盘一个具体的小故事，另一人听着想到了什么，插一句质疑、猜想或者追问，前者补上细节。随时交换主导权。问题一定要在下一句得到回应。允许停顿和极短回应。不要连续问问题，不要用反问代替回答，不要把陈述句末尾换成问号。不要轮流念报告或罗列产品清单。切忌反复用“这位嘉宾、发言人、讲述者、受访者、原节目里、听说”等词。不要每一节都说节目名。
节目按顺序播出，每节只挑一个最有趣的矛盾、具体经历或有启发的观点说透。重视能展示思考方式的反例，尤其是错误怎么被发现、人在其中做了什么。开头从具体细节进入并自然报一次节目名，最后留住原节目收尾的想法或行动。换话题时自然地接上，不生造联系。不要标题、欢迎词、动作、片尾声明。
"""
)
FORMAT = """
输出 JSON 对象。turns 数组按节目顺序，每组包含两个简体中文口语句段，女声一句男声一句，每句最多六十字。一节四组，共约二百五十个汉字，长短句交错。每组在 sources 填写直接支撑该组内容的本节一到三个原文整数编号。禁止写不存在的编号。所有节都必须覆盖。
{"turns":[{"section":节序号,"女声":"中文台词","男声":"中文台词","sources":[原文编号]}]}"""
DRAFT = VOICE + FORMAT
CHECK = (
    VOICE
    + """
现在做终审。先将草稿逐句与所引用的原文比对，检查事实主客体、数字、前提和否定、不同人说的话、发现错误和造成错误的是谁。有错直接改，不清楚就舍弃。修正来源编号。再听两位搭档是否真的在聊天，删掉没被接住的问题、套话、重复和自问自答。把过于书面的句子改回日常说法。稿件要像一段连贯的电台对谈。只交付修正后的完整台词。
"""
    + FORMAT
)


def groups(sections, rows):
    """Keep neighbouring topics in one call and leave room for the review draft."""
    group = []
    size = 0
    for i, (ids, _) in enumerate(sections, 1):
        weight = sum(len(rows[k][1].encode()) + 32 for k in ids)
        if group and (size + weight > 43000 or len(group) >= 4):
            yield group
            group = []
            size = 0
        group.append((i, ids))
        size += weight
    if group:
        yield group


def parse_pairs(pairs, rows, group, previous):
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("请输出完整的 turns 数组")
    by_section = {i: [] for i, _ in group}
    allowed = dict(group)
    context = {k for _, ids in group for k in ids}
    last = 0
    texts = [t["text"] for t in previous]
    for pair in pairs:
        n = pair.get("section") if isinstance(pair, dict) else None
        if type(n) is not int or n not in allowed or n < last:
            raise ValueError("请按给出的节序号依次输出，不可重新编号")
        last = n
        refs = pair.get("sources")
        if (
            not isinstance(refs, list)
            or not 1 <= len(refs) <= 4
            or not all(type(k) is int and k in context for k in refs)
        ):
            raise ValueError(
                f"第{n}节每组要有本节原文编号，范围{allowed[n][0]}至{allowed[n][-1]}"
            )
        source = " ".join(rows[k][1] for k in refs)
        for role in ("女声", "男声"):
            text = clean_line(pair.get(role), source)
            if re.search(
                r"[我你咱](?:们)?(?:当时|去年|今年|就|自己|曾经|当初)?(?:家|去过|买|跑了|下载|参加|在做|做项目|做了|用过|用的|装了|申请|开车|设计了|为了|花了|创建了|研究了|创办了)|<\||[（）]",
                text,
            ):
                raise ValueError(f"第{n}节请用第三人称谈他人的经历")
            if any(near_duplicate(text, old) for old in texts):
                raise ValueError(f"第{n}节有重复台词")
            texts.append(text)
            by_section[n].append({"text": text, "sources": refs})
    for i, part in by_section.items():
        # Topic boundaries are estimates. A story can start in the preceding
        # block but each chapter must still cover its own part of the episode.
        if not any(k in allowed[i] for t in part for k in t["sources"]):
            raise ValueError(f"请覆盖第{i}节的原文内容")
        if not 4 <= len(part) <= 14:
            raise ValueError(f"第{i}节需包含四组对谈")
    return by_section


ON_AIR = (
    RULES
    + """
你是一位优秀的中文电台编剧。把下面的事实核对稿改编为真正的双人聊天。必须进行口语重写，严禁轮流念资料。两人都是听过原节目的编辑。用第三人称还原原声嘉宾的亲身经历，不能说成自己或者搭档的经历，不要猜具体名字。保留事实、条件、否定和意见归属，不得增添细节或数字。
每节都有短问句、有具体回答、有接话。要让搭档好奇地打断、追问、表达理解，听出在认真倾听对方。一句短的一句长的交错出现，偶尔两人交换主导权。口语自然，专业但有活力，不用儿化，不戏谑。不写‘听说’‘这说明’‘这位嘉宾’等套话。不说教，避免自问自答。不要孤立地看待每组，上一组的追问应在下一组得到解答。
每节至少有一个问号，句子长短不一，不要提前念出答案。保留每组原有事实，组序号不能变。每组写两句，一女一男。只返回 JSON：
{"turns":[{"id":组序号,"女声":"分享细节","男声":"接话或简短追问？"},{"id":组序号,"女声":"回应，讲出下一个细节","男声":"追问或补充具体见解"}]}"""
)


def broadcast(parts, group, rows, previous, send, language, goal, progress, style=None):
    facts = []
    for i, lines in parts.items():
        for a, b in zip(lines[::2], lines[1::2], strict=True):
            facts.append(
                {
                    "id": len(facts) + 1,
                    "节": i,
                    "内容": a["text"] + b["text"],
                    "sources": a["sources"],
                }
            )
    material = {
        "事实核对稿": [{k: v for k, v in f.items() if k != "sources"} for f in facts],
        "目标": f"请交付{len(facts)}组，编号一一对应。总共约{goal}字，每节至少一个真问题和一句简短接话。不要念序号。",
    }
    if style:
        material["播音基调"] = style
    pair_goal = round(goal / max(1, len(facts)))
    for attempt in range(3):
        try:
            response = request(
                send,
                "review",
                ON_AIR + (direction.WRITE if style else ""),
                material,
                language,
            )
            pairs = response.get("turns")
            if (
                not isinstance(pairs, list)
                or len(pairs) != len(facts)
                or not all(
                    isinstance(t, dict) and type(t.get("id")) is int for t in pairs
                )
            ):
                raise ValueError("按编号返回全部组，每组都要有女声和男声。")
            labels = [t.get("id") for t in pairs]
            by_id = labels == [f["id"] for f in facts]
            # Some providers echo section labels. Require an exact sequence
            # and local textual correspondence before binding by position.
            if not by_id and (
                labels != [f["节"] for f in facts]
                or any(
                    len(
                        bigrams(str(t.get("女声")) + str(t.get("男声")))
                        & bigrams(f["内容"])
                    )
                    < 3
                    for t, f in zip(pairs, facts, strict=True)
                )
            ):
                raise ValueError("按编号返回全部组，每组都要有女声和男声。")
            final = parse_pairs(
                [
                    dict(t, section=f["节"], sources=f["sources"])
                    for t, f in zip(pairs, facts, strict=True)
                ],
                rows,
                group,
                previous,
            )
            count = sum(units(t["text"]) for lines in final.values() for t in lines)
            questions = sum(
                "？" in t["text"] for lines in final.values() for t in lines
            )
            if not 0.75 * goal <= count <= 1.35 * goal or questions < max(
                1, len(group) - 1
            ):
                raise ValueError(
                    f"刚才有{count}字、{questions}句提问。请改到{goal}字，每节至少一处追问。"
                )
            return final
        except ValueError as exc:
            if attempt == 2:
                raise ConversionError(f"对话衔接未通过检查。{exc}") from None
            progress("正在调整口语节奏…")
            material["revision"] = (
                f"第{attempt + 1}次调整。{exc} 每组两句合计约{pair_goal}个汉字，"
                "每句至少两个汉字。短问句后用较长的一句讲清原稿中的具体细节，"
                "也可两句都用陈述句。不要删去依据或添加事实。"
            )


LISTEN = (
    RULES
    + """
你是中文电台的审校员，台词来自两个旁听者。逐句核对每一句成品台词与给出的原声转写。只返回需要修改的台词，不要重写全稿。
优先排查：
原话是个人感受、主观判断、可能性，却写成大家都同意的事实。把一个人的经历安到另一人头上。把时间、因果、肯定和否定弄反。原文里从没出现的细节，听不清的名字，以及根据有歧义的转写推断出的数量。
检查每个问号。若刚刚已讲清答案，不能再原样问一遍。若后一句已转到新话题，或根本没有回答这个问题，用一句有实质内容的简短反应代替问题，不能编造答案。把空泛附和、僵硬总结改成简短具体的接话。不要改原意，不要增加解释或说教，保留专业而自然的普通话语气。
只返回 {"turns":[{"id":台词编号,"text":"这句改后的完整台词","sources":[支持该句的原文编号]}]}。每条最多六十个字。无需改动则返回空数组。不要把事实核验过程说出来。
"""
)


def keep_exchange(original, proposal, following, closes_topic):
    """Protect the hosts' roles and the next speaker's answer during copy edits."""
    if re.search(r"[我你咱]|<\||[（）]", proposal):
        return False
    if "？" not in original:
        return "？" not in proposal
    if "？" in proposal:
        # Questions can contain a factual premise. Don't introduce a new
        # participant in a paraphrase, even if the event itself is unchanged.
        actors = r"本人|自己|家人|家里人|夫妻|朋友|同事|家属|[一-鿿]{1,3}(?:哥|姐|老师|先生|女士)|[她他]们?"
        return set(re.findall(actors, proposal)) <= set(re.findall(actors, original))
    # An editor may replace a dangling question with a grounded observation
    # as long as it does not anticipate the following reply.
    overlap = bigrams(proposal) & bigrams(following)
    return len(overlap) < 2 and (
        closes_topic
        or (len(proposal) >= 8 and bool(bigrams(original) & bigrams(proposal)))
    )


def reviewed_edits(reply, turns, rows, ids, start, end, boundaries, pending):
    edits = reply["turns"]
    if not isinstance(edits, list):
        raise TypeError
    seen = set()
    changes = {}
    for edit in edits:
        i = edit.get("id") if isinstance(edit, dict) else None
        if type(i) is not int or not start <= i < end or i in seen:
            raise ValueError
        seen.add(i)
        if pending is not None and i not in pending:
            continue
        refs = edit.get("sources")
        if (
            not isinstance(refs, list)
            or not 1 <= len(refs) <= 5
            or not all(type(n) is int and n in ids for n in refs)
        ):
            raise ValueError
        updated = clean_line(edit.get("text"), " ".join(rows[k][1] for k in refs))
        following = turns[i + 1]["text"] if i + 1 < len(turns) else ""
        if keep_exchange(turns[i]["text"], updated, following, i + 1 in boundaries):
            changes[i] = {"text": updated, "sources": refs}
    return changes


def audit_issues(turns, start, end, ids, rows):
    texts = [t["text"] for t in turns[:start]]
    issues = {}
    for i in range(start, end):
        try:
            text, _ = validate_turn(turns[i], i, ids, rows, texts, full=True)
        except ValueError as exc:
            issues[i] = str(exc)
        else:
            if text != turns[i]["text"]:
                turns[i] = dict(turns[i], text=text)
            texts.append(text)
    return issues


def audit(
    turns, rows, send, language, progress, *, boundaries=(), style=None, candidates=None
):
    # Check actual spoken lines after the conversational rewrite. Do not supply
    # the draft or tentative notes to the reviewer as source material.
    corrected = list(turns)
    start = 0
    while start < len(turns):
        ids = set()
        end = start
        while end < len(turns):
            more = ids.union(turns[end]["sources"])
            if end > start and (
                end - start >= 32 or sum(len(rows[n][1].encode()) for n in more) > 38000
            ):
                break
            ids = more
            end += 1
        progress(f"DSH 正在检查归因和追问 · {start + 1}–{end}")
        batch = {
            "原文": {n: rows[n][1] for n in sorted(ids)},
            "下一句只供衔接": turns[end]["text"] if end < len(turns) else "",
            "台词": [dict(id=i, **turns[i]) for i in range(start, end)],
        }
        if style:
            batch["播音基调"] = style
            for line in batch["台词"]:
                line["节"] = 1 + sum(0 < x <= line["id"] for x in boundaries)
        cues = {}
        pending = None
        for attempt in range(3):
            try:
                reply = request(
                    send,
                    "review",
                    LISTEN + (direction.CUES if style else ""),
                    batch,
                    language,
                )
                # A malformed review cannot partially change the next attempt.
                changes = reviewed_edits(
                    reply, corrected, rows, ids, start, end, boundaries, pending
                )
            except (TypeError, KeyError, ValueError):
                reason = (
                    "请核对台词 id 和原文编号，不能重复、越界或添加没有依据的数字。"
                )
            else:
                for i, change in changes.items():
                    corrected[i] = change
                    cues.pop(i, None)
                if style:
                    for i, event in direction.suggestions(reply, start, end).items():
                        if pending is None or i in changes:
                            cues[i] = event
                pending = audit_issues(corrected, start, end, ids, rows)
                if not pending:
                    break
                reason = "请仅修正列出的台词，保留原意、观点归属和依据。避免用他说、她说或主持人标签开头。"
            if attempt == 2:
                detail = (
                    next(iter(pending.values())) if pending else "台词或出处编号无效。"
                )
                raise ConversionError(
                    f"第 {start + 1}–{end} 句复核失败。{detail}"
                ) from None
            progress(f"正在自动修正第 {start + 1}–{end} 句 · {attempt + 1}/2")
            batch = {
                **batch,
                "台词": [dict(line, **corrected[line["id"]]) for line in batch["台词"]],
                "revision": f"第{attempt + 1}次反馈。{reason}",
            }
            if pending:
                batch["需要修改"] = [
                    {"id": i, "原因": why} for i, why in pending.items()
                ]
        if style and candidates is not None:
            for i, event in cues.items():
                candidates[corrected[i]["text"]] = event
        start = end
    return corrected


def balance(turns, chapters):
    """Hand off at a sentence boundary when one host carries most of a topic."""
    out = []
    positions = [c["index"] for c in chapters] + [len(turns)]
    total = 0
    for chapter, start, end in zip(
        chapters, positions[:-1], positions[1:], strict=True
    ):
        chapter["index"] = len(out)
        lines = turns[start:end]

        start_at = len(out)

        def weight(options, parity=start_at):
            return sum(
                (-1) ** ((parity + i) % 2) * units(t["text"])
                for i, t in enumerate(options)
            )

        delta = weight(lines)
        selected = lines
        best = abs(delta) + 0.45 * abs(total + delta)
        if abs(delta) > sum(units(t["text"]) for t in lines) * 0.22:
            for i, t in enumerate(lines):
                for m in re.finditer("。", t["text"]):
                    left, right = t["text"][: m.end()], t["text"][m.end() :]
                    if min(units(left), units(right)) < 10:
                        continue
                    option = (
                        lines[:i]
                        + [dict(t, text=left), dict(t, text=right)]
                        + lines[i + 1 :]
                    )
                    d = weight(option)
                    cost = abs(d) + 0.45 * abs(total + d) + 20
                    if cost < best:
                        best, selected, delta = cost, option, d
        out.extend(selected)
        total += delta
    return out


def review_hints(script):
    """Find places worth rechecking. Never treat lexical overlap as proof."""
    from .audio_contract import read_number

    turns = script["turns"]
    for i, t in enumerate(turns):
        following = turns[i + 1]["text"] if i + 1 < len(turns) else ""
        text = t["text"]
        if missing_answer(text, following) and (
            "几个" not in text or re.search(r"有几个|哪几个|几个[？?]", text)
        ):
            yield i, "追问的数量没有明确回答"
        if script["source_language"] != "zh":
            continue
        support = " ".join(script["evidence"][str(n)]["text"] for n in t["sources"])
        source = re.sub(r"[0-9]+", read_number, support)
        # Temporal qualifiers and idioms are not durations or counts.
        claim = re.sub("上半年|下半年|一次到位", "", text)
        if any(amount not in source for amount in AMOUNT.findall(claim)):
            yield i, "数量与转写用词不完全一致"
        if units(text) >= 22 and len(bigrams(text) & bigrams(source)) < 3:
            yield i, "与引用段落的共同用词较少"


def review_sections(script):
    positions = [ch["index"] for ch in script["chapters"]]
    return sorted(
        {sum(start <= i for start in positions) for i, _ in review_hints(script)}
    )


class AssemblyError(ConversionError):
    """No individual model response is known to be at fault."""


def compose(data, rows, sections, send, language, progress):
    if len(sections) < 5:
        raise ConversionError("整期有效内容不足，请核对文字稿。")
    advance(progress, "script", "正在编排整期提纲…")
    title, topics, style = outline(
        data["title"], sections, send, language, directed=True
    )
    delivery = direction.WRITE if style else ""
    turns, chapters = [], []
    for group in groups(sections, rows):
        label = f"第{group[0][0]}至{group[-1][0]}节"
        goal = round(
            (2040 - sum(units(t["text"]) for t in turns))
            * len(group)
            / (len(sections) - len(chapters))
        )
        goal = max(160 * len(group), min(370 * len(group), goal))
        material = {
            "节目名": data["title"],
            "全期选题参考": topics,
            "前面刚聊到": [t["text"] for t in turns[-3:]],
            "本次录音": [
                {"节序号": i, "原文": {k: rows[k][1] for k in ids}} for i, ids in group
            ],
            "要求": f"仅写{label}。共{len(group) * 4}组对话，每节约四组。正文约{goal}个汉字，不计标点。请避免人名、阿拉伯数字、方言和嘉宾自述。保留原节目真实的细节，避免干巴巴的介绍。",
        }
        if style:
            material["播音基调"] = style
        progress("DSH 正在编写对话 · " + label)
        try:
            draft = request(send, "compose", DRAFT + delivery, material, language)[
                "turns"
            ]
        except (ValueError, KeyError, TypeError):
            draft = []
        material["草稿"] = draft
        progress("DSH 正在核对原文与接话 · " + label)
        for attempt in range(4):
            reply = None
            try:
                reply = request(send, "review", CHECK + delivery, material, language)
                parts = parse_pairs(reply.get("turns"), rows, group, turns)
                length = sum(units(t["text"]) for p in parts.values() for t in p)
                if not 0.74 * goal <= length <= 1.34 * goal:
                    raise ValueError(f"本次实际{length}字，请调整到{goal}字左右")
                break
            except ValueError as exc:
                if attempt == 3:
                    raise ConversionError(f"{label}未通过复核。{exc}") from None
                progress(f"{label}自动修正 · {attempt + 1}/3")
                material["revision"] = f"第{attempt + 1}次反馈。{exc}"
                if isinstance(reply, dict) and isinstance(reply.get("turns"), list):
                    material["草稿"] = reply["turns"]
        progress("DSH 正在整理双人接话 · " + label)
        parts = broadcast(
            parts, group, rows, turns, send, language, goal, progress, style
        )
        for i, part in parts.items():
            chapters.append({"index": len(turns), "title": topics[i - 1]})
            turns.extend(part)
    candidates = {}
    turns = audit(
        turns,
        rows,
        send,
        language,
        progress,
        boundaries={c["index"] for c in chapters} | {len(turns)},
        style=style,
        candidates=candidates,
    )
    # A handoff may expose a new lead-in, repeat a short line or exceed
    # the turn limit. Only use it when the complete edited script still passes.
    balanced_chapters = [dict(c) for c in chapters]
    balanced = balance(turns, balanced_chapters)
    for candidate, layout in ((balanced, balanced_chapters), (turns, chapters)):
        try:
            script = validate(
                {"title": title, "turns": candidate}, range(len(rows)), rows, full=True
            )
        except ValueError as exc:
            if candidate is turns:
                raise AssemblyError(f"整期复核未通过。{exc}") from None
        else:
            chapters = layout
            break
    script.update(
        chapters=chapters,
        full=True,
        source_language=language,
        writer="dsh",
        checked_sections=len(chapters),
    )
    direction.apply(script, style, candidates)
    script["review_sections"] = review_sections(script)
    return script

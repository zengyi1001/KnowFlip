"""Editorial tone and optional acoustic events, separate from spoken words."""

import re

PLAN = """
先判断节目题材、事件严重性、当事人的处境，再选择全期基调和各节语气。轻松适合朋友闲聊或无害的趣事，平实适合知识分享和个人经历，严肃适合有风险或争议的议题，沉重适合伤亡、重大损失和悲痛。综合节目允许分节转调，不要让前一段的笑意带到严肃话题。
在原 JSON 顶层增加 direction 对象。genre 选 生活、访谈、知识、新闻、公共议题、综合 之一。tone 和 sections 各项仅用 轻松、平实、严肃、沉重。sections 按原顺序每节一项，短对谈只有一项。
示例结构 {"direction":{"genre":"综合","tone":"平实","sections":["轻松","严肃"]}}。"""
WRITE = """
遵循播音基调和当前话题的语气。轻松时允许俏皮但不挖苦，平实则像认真倾听的朋友。严肃时追问具体事实，语气沉稳。沉重时给对方留白，不煽情、不玩笑。语气只影响措辞和断句，不能改动事实或虚构反应。台词内不要写动作、音效、标签或笑声拟声词。"""
CUES = """
在完成原任务后，可在同一 JSON 顶层增加独立的 cues 数组。没有自然的情绪转折就返回空数组。只在极少数恰当的句中停顿处安排声音，不改台词、不刻意造笑点。每节至多一次，通常整分钟没有音效。laughter 仅用于轻松段落中的无害趣事或自嘲，绝不嘲笑别人。sigh 仅用于明确的个人遗憾、徒劳或无奈。breathing 仅用于较长解释的自然换气。严肃、沉重或敏感内容不用笑声或叹息。不用咳嗽、清嗓。不为第一句或结束语加效果。
若有建议，返回结构如 {"turns":[],"cues":[{"id":7,"cue":"sigh","boundary":1}]}。turns 按原任务填写，不可省略。id 是台词编号（无编号时从零计数）。boundary 是本句中逗号、句号、问号和感叹号合计出现的第几处，从 1 开始。必须在句中，后面仍有至少六个字。不要为建议音效而重写台词。"""
TONES = ("轻松", "平实", "严肃", "沉重")
GENRES = ("生活", "访谈", "知识", "新闻", "公共议题", "综合")
EVENTS = ("laughter", "sigh", "breathing")
SENSITIVE = re.compile(
    r"伤亡|丧失亲人|去世|死亡|遇难|病重|重病|癌症|自杀|地震|灾难|战争|家暴|霸凌|"
    r"受伤|受害|性侵|侵害|纠纷|维权|官司|失业|裁员|悼念|"
    r"\b(?:death|died|victims?|abuse|suicide|war|cancer|lawsuit|layoffs?)\b",
    re.IGNORECASE,
)


def plan(raw, topics):
    """Only allow recognized enums back into prompts. Fail quiet on old hosts."""
    if not isinstance(raw, dict):
        return None
    tone = raw.get("tone")
    genre = raw.get("genre")
    moods = raw.get("sections")
    if (
        tone not in TONES
        or genre not in GENRES
        or not isinstance(moods, list)
        or len(moods) != len(topics)
        or any(m not in TONES for m in moods)
    ):
        return None
    levels = []
    for topic, mood in zip(topics, moods, strict=True):
        if (
            SENSITIVE.search(topic)
            or genre in ("新闻", "公共议题")
            or tone in ("严肃", "沉重")
        ):
            mood = max((mood, tone, "严肃"), key=TONES.index)
        levels.append(mood)
    return {"genre": genre, "tone": tone, "sections": levels}


def suggestions(reply, start, end):
    """Accept at most one anchored suggestion per final line."""
    items = reply.get("cues") if isinstance(reply, dict) else None
    result = {}
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            i = item.get("id")
            cue = item.get("cue")
            boundary = item.get("boundary")
            if (
                type(i) is int
                and start <= i < end
                and cue in EVENTS
                and type(boundary) is int
                and 1 <= boundary <= 12
            ):
                result.setdefault(i, (cue, boundary))
    return result


def apply(script, direction, candidates):
    """Apply after corrections and speaker handoffs. Never alter the transcript."""
    if not direction:
        return
    script["direction"] = direction
    turns = script["turns"]
    chapters = script.get("chapters") or [{"index": 0, "title": script["title"]}]
    total = sum(len(t["text"]) for t in turns)
    budget = max(1, min(6, total // 400))
    previous = -300
    used = set()
    effects = set()
    section = 0
    offset = 0
    for i, t in enumerate(turns):
        if section + 1 < len(chapters) and i == chapters[section + 1]["index"]:
            section += 1
        tone = direction["sections"][section]
        text = t["text"]
        offset += len(text)
        if (
            not budget
            or section in used
            or i in (0, len(turns) - 1)
            or offset - previous < 280
        ):
            continue
        event = candidates.get(text)
        if not event:
            continue
        cue, boundary = event
        breaks = [m.end() for m in re.finditer("[，。？！]", text)]
        if boundary > len(breaks):
            continue
        after = text[: breaks[boundary - 1]]
        if not 3 <= len(after) <= 60 or len(text) - len(after) < 6:
            continue
        nearby = "".join(row["text"] for row in turns[i - 1 : i + 2])
        evidence = "".join(script["evidence"][str(n)]["text"] for n in t["sources"])
        if cue == "breathing":
            if len(text) < 28 or min(len(after), len(text) - len(after)) < 8:
                continue
        elif (
            tone in ("严肃", "沉重")
            or cue in effects
            or SENSITIVE.search(nearby + evidence)
            or (cue == "laughter" and tone != "轻松")
        ):
            continue
        t.update(cue=cue, cue_after=after)
        effects.add(cue)
        previous = offset
        used.add(section)
        budget -= 1

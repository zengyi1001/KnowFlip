"""Evidence for spoken papers is anchored to original pages, never media time."""

import re

from . import ConversionError, direction
from . import paper_editor as editor
from .dialogue import batches, valid_text, validate
from .episode import bounded, request, units
from .podcast_progress import advance
from .study import study_end

BASE = editor.BASE + editor.ARGUMENT
EXTRACT = (
    BASE
    + """
通读本段，挑出三至五处最值得听的原文。优先提取作者明确提出的问题、现有方案的限制、方法的具体步骤、对照条件、结果和局限。
格式 {"points":[{"id":原文整数编号,"text":"中文要点"}]}。"""
)
DIALOGUE_BASE = (
    BASE
    + editor.HOSTS
    + direction.WRITE
    + """
女主持已报过论文，正文继续由她讲。不要再报题或介绍作者。输出简体中文。
首段按开场衔接要求展开，后续各段不重复引入场景。接下去顺着作者的思路聊。有人提一种旧办法，搭档指出它具体卡在哪，再接着说新办法改了什么。让听众能跟着一次操作或推导看清原理。只有末段才收束，结果用最有说服力的证据回答最初的问题。
每次换话题都由女主讲承接。听完上一句再接话，允许补充、反驳、举证、改主意。别固定一问一答，别让一方一直考另一方。不要空泛附和、照念目录、重复背景或做作表演。
素材编号仅来自本段原文。提纲、备课意见、已播和待播台词只用于衔接，不可引用。保留每句的一到三个直接支撑它的原文整数编号。用日常中文解释术语，少用数字，不写动作或角色名。
"""
)
DIALOGUE = (
    DIALOGUE_BASE
    + """返回 {"title":"能填入关于什么的论文的中文主题短语，包含论文核心专名，不超过二十四字，不带关于、论文、书名号和标点","turns":[{"speaker":"女","text":"中文台词","sources":[0]},{"speaker":"男","text":"简短追问","sources":[0]}]}。speaker 必须是女或男，一句只表达一个意思，通常十五至四十字，最长六十字，女主讲收尾。台词内不用双引号，返回合法 JSON。"""
)
REVIEW = """
你负责最后事实核查。连读报题和开场，检查女主讲在搭档接话前有没有引入场景并说明具体后果。逐句核对原文及来源编号，区分实测与估计、投入和耗时、相关和因果。不得为了衔接合并不同案例、混淆对象、虚构团队或引用常识充当实验结论。注意技术词在本学科的含义。
不改变正确台词的语气和角色。保留上下文的接话，避免反问接反问、重复介绍和连续机械问答。交付本段修订后的完整台词及准确的论文主题短语。"""
STYLES = {
    "professional": "语气认真自然，普通话，清楚解释专业概念，避免戏谑和夸张。",
    "relaxed": "语气轻松友好，用通俗的短问和回应讲解，敏感内容保持克制，不开玩笑。",
}


def collect(paper):
    passages = []
    for index, block in enumerate(paper.blocks[: study_end(paper.blocks)]):
        if not block.anchor:
            continue
        # The PDF parser keeps text-based tables as a single visual block.
        # Preserve the heading and cells together, or omit the table entirely.
        if block.kind == "figure" and index:
            previous = paper.blocks[index - 1]
            if (
                previous.anchor
                and previous.anchor.page == block.anchor.page
                and re.match(
                    r"^(?:table\s+(?:[ivxlcdm]+|[0-9]+)\b|表\s*[一二三四五六七八九十0-9]+)",
                    previous.text.strip(),
                    re.IGNORECASE,
                )
            ):
                table = " | ".join(
                    s.strip() for s in block.text.splitlines() if s.strip()
                )
                if 30 <= len(table) <= 700 and "@" not in table and "|" in table:
                    passages.append([block.anchor.page, table])
            continue
        if block.kind not in ("paragraph", "heading", "caption"):
            continue
        text = re.sub(r"\S+@\S+", "", " ".join(block.text.split())).strip()
        if not text:
            continue
        # Keep institutional lines separate from author names and contact details.
        if block.anchor.page == 1 and len(passages) < 22 and len(text) < 185:
            lines = [s.strip() for s in block.text.splitlines() if s.strip()]
            if any(editor.ORG.fullmatch(s) for s in lines):
                passages.extend([1, s] for s in lines if "@" not in s)
                continue
        for part in re.findall(r".{1,700}(?:[。！？]|[.?!] | |$)|.{1,700}", text):
            passages.append([block.anchor.page, part.strip()])
    return {"title": (paper.title or "论文")[:180], "passages": passages}


def normalize(value):
    bad = ConversionError(
        "论文正文不足或来源无效，请检查原文、扫描页识别或重新生成阅读版。"
    )
    if not isinstance(value, dict):
        raise bad
    title, rows = value.get("title"), value.get("passages")
    if (
        not isinstance(title, str)
        or not 1 <= len(title) <= 180
        or not isinstance(rows, list)
        or not 2 <= len(rows) <= 20000
    ):
        raise bad
    size = 0
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            raise bad
        page, text = row
        if (
            type(page) is not int
            or not 1 <= page <= 150
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 710
        ):
            raise bad
        size += len(text)
    if not 160 <= size <= 600000:
        raise bad
    return {"title": title, "passages": rows}


def language(data):
    text = " ".join(t for _, t in data["passages"])
    han = len(re.findall("[一-鿿]", text))
    words = len(re.findall(r"[a-zA-Z]{2,}", text))
    if han >= 100 and han >= words:
        return "zh"
    if (
        words >= 65
        and len(
            set(
                re.findall(
                    r"\b(?:the|to|of|and|for|is|are|in|we|a|on|with|as|this|that)\b",
                    text.lower(),
                )
            )
        )
        >= 4
    ):
        return "en"
    raise ConversionError("论文解读需要足够的中英文正文。请检查原页或开启扫描页识别。")


def excerpts(rows, title, send, lang, progress):
    """Read oversized papers in bounded chunks, then return to the cited paragraphs."""
    chunks = list(batches(rows))
    # For medium papers retain every original paragraph for topic selection.
    if len(chunks) <= 5 and len(rows) <= 340:
        progress(f"整理原文与页码 · {len(rows)} 段")
        return [item for chunk in chunks for item in chunk]
    if len(chunks) + 14 > 120:
        raise ConversionError("论文超过单次编稿上限，请按部分拆分。")
    chosen = {}
    for i, items in enumerate(chunks):
        progress(f"正在通读论文 · {i + 1}/{len(chunks)}")
        allowed = {x["id"]: x for x in items}
        material = {"title": title, "passages": items}
        for attempt in range(2):
            if attempt:
                material["revision"] = "每条要点使用本批 passages 中已有的整数 id。"
            try:
                result = request(send, "extract", EXTRACT, material, lang)
                points = result.get("points") if isinstance(result, dict) else None
                if not isinstance(points, list):
                    continue
                ids = [p.get("id") for p in points if isinstance(p, dict)]
                if ids and all(type(n) is int and n in allowed for n in ids):
                    for point in [p for p in points if isinstance(p, dict)][:5]:
                        n = point["id"]
                        chosen[n] = dict(allowed[n])
                        if valid_text(point.get("text"), 160):
                            chosen[n]["note"] = point["text"]
                    break
            except ValueError:
                pass
        else:
            raise ConversionError(f"第 {i + 1} 部分缺少可靠原文编号，请重试。")
    # Keep the opening motivation and final qualifications available even
    # when the extractor preferred technical details in those chunks.
    for n in (*range(min(6, len(rows))), *range(max(0, len(rows) - 3), len(rows))):
        if len(rows[n][1]) >= 100:
            chosen[n] = {"id": n, "text": rows[n][1]}
    for n in editor.context_ids(rows):
        chosen[n] = {"id": n, "text": rows[n][1]}
    if len(chosen) < 12:
        # Expand evidence around selected passages without inventing IDs.
        for n in list(chosen):
            for j in (n - 1, n + 1):
                if 0 <= j < len(rows):
                    chosen[j] = {"id": j, "text": rows[j][1]}
    return [chosen[n] for n in sorted(chosen)]


def attach(script, rows):
    script["source_kind"] = "paper"
    for key in script["evidence"]:
        page, text = rows[int(key)]
        script["evidence"][key] = {"page": page, "text": text}
    return script


def brief(data, question, scenes, hosts, i, goal):
    scene = scenes[i]
    ids = scene["sources"]
    paragraphs = [{"id": n, "text": data["passages"][n][1]} for n in ids]
    batch = {
        "论文标题": data["title"],
        "全期问题": question,
        "节目编排": [s["focus"] for s in scenes],
        "本段": scene["title"],
        "本段论证依据": scene.get("evidence", {}),
        "备课意见": {k: [v[n] for n in ids if n in v] for k, v in hosts.items()},
        "原文": editor.digest(paragraphs, budget=27500)
        if len(scenes) > 1
        else paragraphs,
        "要求": (
            f"只写第{i + 1}/{len(scenes)}段，约{goal}个汉字，不计标点。按内容分配轮次，"
            "讲完本段论点立即推进，不念提纲，不在段末小结。整期至少三处自然追问，单段最多二十四句。"
            if len(scenes) > 1
            else "用十二至十六句，约四百字，至少两次自然追问和一句短回应，解释问题、思路、结果与局限。"
        ),
    }

    if i == 0:
        batch["开场衔接"] = editor.LEAD_IN
    if len(scenes) > 1:
        roles = scene["evidence"]
        instructions = []
        if "问题" in roles:
            instructions.append("用一个具体困难点明研究问题，已经讲过就直接往下聊。")
        if "已有做法" in roles:
            instructions.append("一人尝试论文里的已有做法，让另一人指出具体限制。")
        if "方法" in roles:
            instructions.append(
                "选一个关键步骤，讲清它接收什么、怎么处理、解决了哪个困难。别罗列组件。"
            )
        if "结果" in roles:
            instructions.append(
                "挑最能回答问题的结果。讲到具体案例时，交代它最后做成了什么，再讲比较条件和能得出的结论。"
            )
        if "局限" in roles:
            instructions.append(
                "把证据边界放在结论旁边，避免把估计或个案说成普遍效果。"
            )
        batch["本段写法"] = "".join(instructions)
    return batch


def retry_draft(style, batch):
    """Retry a malformed scene with fewer nested fields and less dialogue history."""
    short = dict(batch)
    short["已写台词"] = batch["已写台词"][-4:]
    short["revision"] = "只写本段，八到十二句，每句不超过五十字。"
    schema = (
        '只返回合法 JSON 对象 {"turns":[["女","一句中文台词",1],["男","简短接话",2]]}。'
        "每行是一维数组，说话人、台词、一个原文整数编号。不要嵌套编号数组。"
        "台词中不要用双引号。用中文表达数字和单位，保留比较条件。"
    )
    return DIALOGUE_BASE + STYLES[style] + schema, short


def clean_draft(reply):
    lines = reply.get("turns") if isinstance(reply, dict) else None
    if isinstance(lines, list) and 2 <= len(lines) <= 30:
        lines = [
            {"speaker": row[0], "text": row[1], "sources": row[2:]}
            if isinstance(row, list)
            and 3 <= len(row) <= 5
            and all(type(n) is int for n in row[2:])
            else row
            for row in lines
        ]
    if (
        isinstance(lines, list)
        and 2 <= len(lines) <= 30
        and all(
            isinstance(t, dict)
            and t.get("speaker") in ("女", "男")
            and valid_text(t.get("text"), 86)
            for t in lines
        )
    ):
        return [
            {
                "speaker": t["speaker"],
                "text": t["text"],
                "sources": [
                    n for n in t["sources"][:3] if type(n) is int and 0 <= n < 20000
                ]
                if isinstance(t.get("sources"), list)
                else [],
            }
            for t in lines
        ]
    return []


def direct(script, tones, cues):
    topics = [chapter["title"] for chapter in script["chapters"]]
    levels = [t if t in ("严肃", "沉重") else "平实" for t in tones]
    mood = direction.plan(
        {"genre": "知识", "tone": "平实", "sections": levels},
        topics,
    )
    # Keep academic delivery restrained. Let the dialogue and pauses carry emphasis.
    direction.apply(
        script, mood, {k: v for k, v in cues.items() if v[0] == "breathing"}
    )
    return script


def short_review(data, batch, draft, send, lang, progress, prompt):
    rows = data["passages"]
    allowed = {p["id"] for p in batch["原文"]}
    batch["草稿"] = draft
    progress("正在核对对话与原文出处…")
    for attempt in range(3):
        reply = None
        try:
            reply = request(
                send, "review", prompt + REVIEW + direction.CUES, batch, lang
            )
            if not isinstance(reply, dict) or not isinstance(reply.get("turns"), list):
                raise TypeError("需要完整对话")
            section = validate(reply, allowed, rows, speakers=True)
            editor.check_lead(section["turns"])
            notes = editor.review_notes(section["turns"], rows)
            if editor.unit_error(notes) is not None or (notes and attempt == 0):
                batch["重点修订"] = notes
                raise ValueError("请逐条检查重点修订意见，台词序号从零开始")
            intro = editor.opening(data, section["title"])
            script = validate(
                {"title": section["title"], "turns": [intro] + section["turns"]},
                range(len(rows)),
                rows,
                speakers=True,
            )
            script.update(
                full=False,
                chapters=[{"index": 0, "title": script["title"]}],
                checked_sections=1,
                source_language=lang,
            )
            cues = {
                section["turns"][i]["text"]: event
                for i, event in direction.suggestions(
                    reply, 0, len(section["turns"])
                ).items()
            }
            return direct(attach(script, rows), ["平实"], cues)
        except (ValueError, TypeError) as exc:
            if attempt == 2:
                raise ConversionError(f"短篇解读复核未通过。{exc}") from None
            batch["revision"] = f"第{attempt + 1}次反馈。{exc}"[:160]
            batch["草稿"] = clean_draft(reply) or batch["草稿"]


def compose(data, send, progress, style):
    rows = data["passages"]
    lang = language(data)
    send = bounded(send)
    full = sum(units(text) for _, text in rows) >= 3800
    items = excerpts(rows, data["title"], send, lang, progress)
    if not full and editor.size(items) > 40000:
        # Symbols or extremely long technical tokens can defeat the word budget.
        while editor.size(items) > 40000:
            items = items[::2] + ([] if len(items) % 2 else items[-1:])
    if full:
        question, scenes = editor.plan(
            data["title"], items, send, lang, progress, keep=editor.context_ids(rows)
        )
        hosts = editor.perspectives(question, scenes, rows, send, lang, progress)
    else:
        question, hosts = data["title"], {}
        scenes = [
            {
                "title": "论文解读",
                "focus": "研究问题、方法原理、相对变化和证据边界",
                "sources": [i["id"] for i in items],
                "weight": 1,
            }
        ]
    count = len(scenes)
    total = sum(s["weight"] for s in scenes)
    goals = [round(1700 * s["weight"] / total) for s in scenes]
    prompt = DIALOGUE + STYLES[style]
    drafts = []
    for i, goal in enumerate(goals):
        advance(progress, "script", f"正在编写双人对谈 · {i + 1}/{count}")
        batch = brief(data, question, scenes, hosts, i, goal)
        batch["已写台词"] = [
            [t["speaker"], t["text"]] for part in drafts for t in part
        ][-42:]
        for attempt in range(2 if full else 1):
            try:
                instruction, material = (
                    retry_draft(style, batch) if attempt else (prompt, batch)
                )
                draft = clean_draft(
                    request(send, "compose", instruction, material, lang)
                )
            except ValueError:
                draft = []
            if not full or draft:
                break
        else:
            raise ConversionError(f"第{i + 1}段初稿格式不完整。")
        drafts.append(draft)
    if not full:
        return short_review(data, batch, drafts[0], send, lang, progress, prompt)
    topic, chapters, lines, ids, tones = editor.rewrite(
        data, question, scenes, drafts, send, lang, progress, STYLES[style]
    )
    intro = editor.opening(data, topic)
    cues = {}
    lines = editor.audit(
        lines,
        ids,
        rows,
        send,
        lang,
        progress,
        evidence=editor.argument_sources(scenes),
        chapters=chapters,
        question=question,
        intro=intro["text"],
        cues=cues,
    )
    lines, chapters = editor.trim_question_echoes(
        lines, chapters, editor.argument_sources(scenes)
    )
    script = validate(
        {
            "title": "论文解读 · " + (question if len(question) <= 36 else topic),
            "turns": [intro] + lines,
        },
        range(len(rows)),
        rows,
        full=True,
        speakers=True,
    )
    script.update(
        full=True,
        chapters=chapters,
        checked_sections=len(chapters),
        source_language=lang,
    )
    return direct(attach(script, rows), tones, cues)

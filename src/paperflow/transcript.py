"""Timed transcript source. Re-layout and saved projects never fetch media again."""

import re

from . import ConversionError
from .share import LABELS, parse
from .spoken import TERM, arrange


def normalize(data):
    bad = ConversionError("文字稿格式异常，请重新导入单集。")
    if not isinstance(data, dict):
        raise bad
    share = parse(data.get("url"))
    known = data.get("terms", [])
    if (
        not isinstance(known, list)
        or len(known) > 80
        or not all(isinstance(t, str) and TERM.fullmatch(t) for t in known)
    ):
        raise bad
    lines = data.get("lines")
    title = data.get("title")
    if (
        share.kind not in LABELS
        or share.url != data["url"]
        or data.get("origin") not in ("字幕", "本机转写")
        or not isinstance(title, str)
        or not 1 <= len(title) <= 180
        or not title.strip()
        or not isinstance(lines, list)
        or not 1 <= len(lines) <= 20000
    ):
        raise bad
    clean = []
    length = 0
    for row in lines:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise bad
        t, text = row
        if (
            type(t) not in (int, float)
            or not 0 <= t <= 10800
            or not isinstance(text, str)
            or len(text) > 8000
            or (clean and t < clean[-1][0])
        ):
            raise bad
        text = " ".join(text.split())
        if text:
            length += len(text)
            clean.append([round(t, 3), text])
    if not 1 <= length <= 250000:
        raise ConversionError("文字稿为空或篇幅过长，请换一条单集链接。")
    return {
        "url": share.url,
        "title": " ".join(title.split()),
        "origin": data["origin"],
        "lines": clean,
        "terms": known,
    }


def stamp(t):
    m, s = divmod(int(t), 60)
    return f"{m // 60:02}:{m % 60:02}:{s:02}" if m >= 60 else f"{m:02}:{s:02}"


def paragraphs(lines):
    """Keep every cue in order. Break near sentence boundaries and long pauses."""
    start = previous = 0
    text = ""
    for t, line in lines:
        if text and (
            (t - previous > 9 and len(text) >= 20)
            or t - previous > 22
            or (len(text) >= 12 and text.endswith(("？", "?")))
            or (
                len(text) >= 35
                and len(text) + len(line) > 135
                and text.endswith(("。", "！", "？"))
            )
            or t - start >= 40
            or len(text) >= 280
            or (t - start >= 15 and re.search("[。？！.!?]$", text))
        ):
            yield start, text
            text = ""
        if not text:
            start = t
        elif not re.search("[一-鿿，。！？]$", text) and not re.match(
            "[，。！？,.?!]", line
        ):
            text += " "
        text += line
        previous = t
    if text:
        yield start, text


def chapters(lines):
    chunks = []
    size = 0
    for t, text in paragraphs(lines):
        if not chunks or t - chunks[-1][0][0] >= 360 or size + len(text) > 4800:
            chunks.append([])
            size = 0
        chunks[-1].append((t, text))
        size += len(text)
    return chunks


def vocabulary_notes(title, groups, profile):
    from .study import neural_context, printable, term_matcher

    sample = title + " " + " ".join(text for group in groups[:2] for _, text in group)
    matches = term_matcher(
        profile,
        bool(
            re.search(
                r"software|programming|algorithm|软件|编程|算法", sample, re.IGNORECASE
            )
        ),
        neural_context(sample),
    )
    seen = set()
    notes = {}
    for n, group in enumerate(groups):
        for k, (t, text) in enumerate(group):
            key = f"{n}-{k}"
            for token, word, meaning, origin in matches(text):
                if token in seen or not printable(word + meaning):
                    continue
                seen.add(token)
                notes.setdefault(key, []).append(
                    {
                        "id": key,
                        "time": stamp(t),
                        "word": word,
                        "meaning": meaning,
                        "source": origin,
                    }
                )
                if len(notes[key]) == 3:
                    break
    return notes


def guides(title, groups, send, study, terms):
    """Use the opt-in, bounded DSH channel. Model output never replaces speech."""
    import time
    from http.client import HTTPException

    from . import Block
    from .model_study import (
        CALL_BUDGET,
        MAX_BATCHES,
        MAX_BYTES,
        MODEL_BUDGET,
        ModelFailure,
        card_for,
        chinese,
        guide_for,
        rows,
        size,
    )
    from .study import Sentence

    accepted = {}
    cards = []
    card_sections = set()
    contexts = []
    for i, term in enumerate(terms):
        if term["source"] == "custom":
            continue
        n, k = map(int, term["id"].split("-"))
        text = groups[n][k][1]
        word = term["word"]
        start = text.index(word)
        contexts.append(
            {
                "id": i,
                "word": word,
                "context": text[max(0, start - 90) : start + len(word) + 90],
            }
        )
    sections = groups if study.summaries or study.flashcards else []
    explained = 0
    failed = set()
    deadline = time.monotonic() + MODEL_BUDGET
    for step in range(max((len(sections) + 2) // 3, (len(contexts) + 19) // 20)):
        begin = step * 3
        remaining = deadline - time.monotonic()
        if begin >= MAX_BATCHES * 3 or remaining < 5:
            failed.add("budget")
            break
        batch = {}
        if begin < len(sections):
            batch.update(media=title, chapters=[])
        if selected := contexts[step * 20 : step * 20 + 20]:
            batch["terms"] = selected
        refs = {}
        for n, group in enumerate(sections[begin : begin + 3], begin):
            refs[n] = {
                k: Sentence(Block(f"{n}-{k}", "paragraph", text), text, 0)
                for k, (_, text) in enumerate(group)
            }
            batch["chapters"].append(
                {
                    "id": n,
                    "summary": study.summaries,
                    "cards": study.flashcards,
                    "sentences": [
                        {"id": k, "text": b.text} for k, b in refs[n].items()
                    ],
                }
            )
        if size(batch) > MAX_BYTES:
            failed.add("budget")
            continue
        try:
            reply = send(batch, min(remaining, CALL_BUDGET))
            if not isinstance(reply, dict):
                failed.add("format")
                continue
            allowed = {c["id"]: c for c in selected}
            for i, item in rows(reply.get("terms"), allowed):
                if chinese(item.get("meaning"), 32, allowed[i]["context"]):
                    terms[i].update(meaning=item["meaning"], source="dsh")
                    explained += 1
            for n, answer in rows(reply.get("chapters"), refs):
                if study.summaries and (
                    result := guide_for(answer.get("guide"), refs[n])
                ):
                    text, cited = result
                    accepted[n] = text, [int(b.block.id.split("-")[1]) for b in cited]
                if study.flashcards and isinstance(answer.get("cards"), list):
                    for choice in answer["cards"][:3]:
                        card = card_for(
                            f"第 {n + 1} 节 · {stamp(groups[n][0][0])}", refs[n], choice
                        )
                        if card and not any(
                            card.question == c.question or card.answer == c.answer
                            for c in cards
                        ):
                            cards.append(card)
                            card_sections.add(n)
        except ModelFailure as exc:
            failed.add(str(exc))
        except TimeoutError:
            failed.add("timeout")
        except (OSError, HTTPException):
            failed.add("provider")
        except (ValueError, RecursionError):
            failed.add("format")
    if (
        (study.summaries and len(accepted) != len(groups))
        or (study.flashcards and len(card_sections) != len(groups))
        or explained < len(contexts)
    ) and not failed:
        failed.add("validation")
    return (
        accepted,
        cards,
        {
            "terms": explained,
            "cards": len(cards),
            "card_chapters": len(card_sections),
            "chapters": len(groups),
            "summaries": len(accepted),
            "partial": bool(failed),
            "failures": sorted(failed),
            "requested": [k for k, v in vars(study).items() if v],
        },
    )


def render(source, layout, model=None, *, tidy=False, study=None, profile=None):
    import json

    import pymupdf as pdf

    from . import Artifact
    from .mobile import (
        ACCENT,
        BOTTOM,
        EDGE,
        HEIGHT,
        INK,
        MEASURE,
        MUTED,
        RULE,
        WIDTH,
        glyph,
        wrap,
        write,
    )

    try:
        data = normalize(json.loads(source))
    except ConversionError:
        raise
    except (ValueError, RecursionError):
        raise ConversionError("无法读取单集，请重新导入。") from None
    share = parse(data["url"])
    lines = data["lines"]
    edits = {}
    if tidy and data["origin"] == "本机转写":
        lines, edits = arrange(lines, data["terms"])
    groups = chapters(lines)
    from .cards import render_cards
    from .profile import Profile
    from .study import StudyOptions

    study = study or StudyOptions(summaries=bool(model))
    annotations = (
        vocabulary_notes(data["title"], groups, profile or Profile())
        if study.vocabulary
        else {}
    )
    terms = [row for group in annotations.values() for row in group]
    notes, cards, stats = (
        guides(data["title"], groups, model, study, terms) if model else ({}, [], None)
    )
    quoted = {s.uid for c in cards for s in (c.evidence, *c.supporting)}
    timecodes = {}
    outline = []
    sections = []
    evidence = []
    timestamps = {}
    origin = data["origin"]
    source_label = LABELS[share.kind] + "  /  " + origin
    if edits:
        source_label += "  /  整理稿"

    def printable(text):
        return "".join(c if glyph(c, False)[0] else "□" for c in text)

    with pdf.open() as doc:

        def new_page():
            if len(doc) >= 800:
                raise ConversionError("文字稿过长，请选择较短的单集。")
            page = doc.new_page(width=WIDTH, height=HEIGHT)
            page.draw_line(
                (EDGE, HEIGHT - 28), (WIDTH - EDGE, HEIGHT - 28), color=RULE, width=0.6
            )
            write(page, EDGE, HEIGHT - 12, "KnowFlip", 9, MUTED, True)
            write(page, WIDTH - EDGE - 18, HEIGHT - 12, str(len(doc)), 9, MUTED)
            return page, 34

        page, y = new_page()
        write(page, EDGE, y, source_label, 10, ACCENT, True)
        y += 27
        for line in wrap(printable(data["title"]), 18, True, MEASURE):
            write(page, EDGE, y, line, 18, INK, True)
            y += 25
        y += 4
        write(
            page,
            EDGE,
            y,
            "转写和专名校对可能有误，请对照原声。"
            if edits
            else "自动转写可能有误，请对照原声。"
            if origin == "本机转写"
            else "字幕文字稿，请对照原视频或音频。",
            10,
            MUTED,
        )
        y += 29
        for i, group in enumerate(groups):
            start = stamp(group[0][0])
            label = f"第 {i + 1} 节  ·  {start}" if len(groups) > 1 else "文字稿"
            if y + 100 > BOTTOM:
                page, y = new_page()
            section = {"title": label, "reading_page": len(doc), "summary_ids": []}
            sections.append(section)
            outline.append({"title": label, "page": len(doc), "level": 1})
            if len(groups) > 1:
                write(page, EDGE, y, label, 14, INK, True)
                y += 24
            if i in notes:
                note, _ids = notes[i]
                section["ai_summary"] = note
                write(page, EDGE, y, "本节导读  ·  AI", 10, ACCENT, True)
                y += 20
                for line in wrap(note, 12, False, MEASURE):
                    if y > BOTTOM:
                        page, y = new_page()
                    write(page, EDGE, y, line, 12, ACCENT)
                    y += 19
                y += 10
            for j, (t, text) in enumerate(group):
                leading = layout.size * layout.spacing
                if y + 20 + leading > BOTTOM:
                    page, y = new_page()
                url = share.at(int(t))
                box = (EDGE, y - 12, EDGE + 115, y + 4)
                write(page, EDGE, y, stamp(t) + "   /   返回来源", 10, ACCENT, True)
                page.insert_link(
                    {"kind": pdf.LINK_URI, "uri": url, "from": pdf.Rect(box)}
                )
                timestamps.setdefault(len(doc), []).append((y, url, stamp(t)))
                key = f"{i}-{j}"
                uid = key + ":1"
                if uid in quoted:
                    timecodes[uid] = stamp(t)
                    evidence.append(
                        {
                            "id": uid,
                            "kind": "flashcard",
                            "text": text,
                            "time": stamp(t),
                            "reading_page": len(doc),
                        }
                    )
                for term in annotations.get(key, []):
                    term["reading_page"] = len(doc)
                if i in notes and j in notes[i][1]:
                    section["summary_ids"].append(key)
                    evidence.append(
                        {
                            "id": key,
                            "kind": "summary",
                            "text": text,
                            "time": stamp(t),
                            "reading_page": len(doc),
                        }
                    )
                y += 20
                for line in wrap(text, layout.size, False, MEASURE):
                    if y > BOTTOM:
                        page, y = new_page()
                    write(page, EDGE, y, line, layout.size, INK)
                    y += leading
                for term in annotations.get(key, []):
                    for line in wrap(
                        term["word"] + " · " + term["meaning"], 10, False, MEASURE
                    ):
                        if y > BOTTOM:
                            page, y = new_page()
                        write(page, EDGE, y, line, 10, ACCENT)
                        y += 16
                y += 10
        doc.set_toc([[1, r["title"], r["page"]] for r in outline])
        doc.set_metadata({"title": data["title"], "creator": "KnowFlip"})
        doc.subset_fonts()
        result = doc.tobytes(garbage=3, deflate=True)
        total = len(doc)
    with pdf.open(stream=result) as check:
        # Only the spoken text uses the chosen body size. Exclude headings,
        # guides, page furniture and timestamp labels from the comparison.
        body = "".join(
            span["text"]
            for page in check
            for block in page.get_text("dict")["blocks"]
            for line in block["lines"]
            for span in line["spans"]
            if abs(span["size"] - layout.size) < 0.1
        )
        expected = "".join(text for _, text in lines)
        if "".join(body.split()) != "".join(expected.split()):
            raise ConversionError("PDF 正文与文字稿不一致，已停止生成。")
        for n, page in enumerate(check, 1):
            if [x.get("uri") for x in page.get_links()] != [
                x[1] for x in timestamps.get(n, [])
            ]:
                raise ConversionError("来源链接未能正确写入 PDF，请重试。")
    report = {
        "status": "review",
        "issues": [],
        "source_pages": 0,
        "media": {"label": source_label, "cues": len(lines), **edits},
        "options": {
            "vocabulary": study.vocabulary,
            "summaries": study.summaries and bool(model),
            "concise": False,
            "flashcards": bool(cards),
        },
        "study": {
            "chapters": sections,
            "evidence": evidence,
            "vocabulary": len(terms),
            "terms": terms,
            "deck": [
                {
                    "source": "dsh",
                    "chapter": c.chapter,
                    "question": c.question,
                    "answer": c.answer,
                    "source_ids": [s.uid for s in (c.evidence, *c.supporting)],
                }
                for c in cards
            ],
            "removed": [],
            "reduction_percent": 0,
        },
        "outputs": {
            "reading": {
                "pages": total,
                "outline": outline,
                "appendix": 0,
                "origins": [],
                "timestamps": timestamps,
            }
        },
    }
    if stats:
        report["models"] = {"dsh": stats}
    outputs = {"reading": Artifact("application/pdf", result)}
    if cards:
        outputs["flashcards"] = render_cards(cards, timecodes=timecodes)
        report["outputs"]["flashcards"] = {
            "pages": 2 * len(cards),
            "appendix": 0,
            "origins": [],
            "outline": [],
        }
    return None, outputs, report

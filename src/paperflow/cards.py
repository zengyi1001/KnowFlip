"""Paired, internally linked question/answer pages for offline review."""

import pymupdf as pdf

from . import Artifact, ConversionError
from .mobile import ACCENT, EDGE, HEIGHT, INK, MEASURE, MUTED, WIDTH, glyph, wrap, write


def fit(text, size, height, bold=False):
    while size >= 9:
        lines = list(wrap(text, size, bold, MEASURE))
        if len(lines) * size * 1.52 <= height:
            return lines, size
        size -= 1
    return None


def render_cards(cards, *, timecodes=None):
    prepared = []
    for c in cards:
        front = fit(c.question, 19, 298)
        ai = c.source == "dsh"
        back = fit(c.evidence.text, 12 if ai else 16, 140 if ai else 298)
        answer = fit(c.answer, 17, 142, True) if ai else back
        if front and back and answer:
            prepared.append((c, front, back, answer))
    if not prepared:
        raise ConversionError("没有找到适合制卡的正文句子，请关闭闪卡或更换论文。")
    if len(prepared) > 500:
        raise ConversionError("闪卡超过 500 张，请按章节拆分生成。")
    with pdf.open() as doc:
        toc = []
        links = []
        for n, (card, front, back, answer) in enumerate(prepared):
            title = "".join(c for c in card.chapter if glyph(c, False)[0])
            if not toc or title != toc[-1][1]:
                toc.append([1, title or "复习闪卡", len(doc) + 1])
            for reveal in (False, True):
                page = doc.new_page(width=WIDTH, height=HEIGHT)
                accent = (0.03, 0.40, 0.35) if reveal else ACCENT
                bg = (0.94, 0.98, 0.97) if reveal else (0.96, 0.95, 1)
                page.draw_rect(page.rect, fill=bg, color=None)
                write(page, EDGE, 32, "KnowFlip", 11, accent, True)
                write(
                    page, WIDTH - 88, 32, f"{n + 1:02} / {len(prepared):02}", 11, MUTED
                )
                page.draw_line((EDGE, 47), (WIDTH - EDGE, 47), color=accent, width=0.65)
                label = (
                    title
                    if reveal or card.answer.lower() not in title.lower()
                    else "章节复习"
                )
                heading = list(wrap(label, 10, False, MEASURE))
                for i, line in enumerate(heading[:2]):
                    write(page, EDGE, 66 + 14 * i, line, 10, MUTED)
                ai = card.source == "dsh"
                label = (
                    ("知识点解读  ·  AI" if ai else "原文要点") if reveal else "想一想"
                )
                write(page, EDGE, 108, label, 12, accent, True)
                y = 121
                if reveal and ai:
                    for line in answer[0]:
                        y += answer[1] * 1.5
                        write(page, EDGE, y, line, answer[1], INK, True)
                    y += 15
                    page.draw_line(
                        (EDGE, y), (WIDTH - EDGE, y), color=accent, width=0.5
                    )
                    y += 18
                    write(page, EDGE, y, "原文依据", 10, accent, True)
                lines, size = back if reveal else front
                for line in lines:
                    y += size * 1.52
                    write(page, EDGE, y, line, size, MUTED if reveal and ai else INK)
                write(
                    page,
                    EDGE,
                    456,
                    "原节目 "
                    + "、".join(
                        dict.fromkeys(
                            timecodes[s.uid] for s in (card.evidence, *card.supporting)
                        )
                    )
                    if timecodes is not None
                    else "原文第 " + "、".join(map(str, card.pages)) + " 页",
                    10,
                    MUTED,
                )
                label = "返回题面" if reveal else "查看答案"
                box = pdf.Rect(EDGE, 474, WIDTH - EDGE, 509)
                page.draw_rect(box, fill=accent, color=None)
                write(page, (WIDTH - 48) / 2, 496, label, 12, (1, 1, 1))
                links.append((page.number, box, 2 * n + (0 if reveal else 1)))
        for i, rect, dest in links:
            doc[i].insert_link({"kind": pdf.LINK_GOTO, "page": dest, "from": rect})
        doc.set_toc(toc)
        doc.set_metadata({"title": "KnowFlip 复习闪卡", "creator": "KnowFlip"})
        doc.subset_fonts()
        return Artifact("application/pdf", doc.tobytes(garbage=3, deflate=True))

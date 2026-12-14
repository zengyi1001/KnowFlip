"""Checks performed against the source PDF, edition plans and serialized output."""

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import pairwise

import pymupdf as pdf

from . import ConversionError, __version__, zoom
from .display_refs import pointer
from .editorial import (
    ADDRESSES,
    COMPARISON,
    NAMED_LIST,
    PREVIEW,
    RESTATEMENT,
    discussion_topics,
    matches_topic,
    outline_topic,
    recap_matches,
    retrospective,
    topics,
)
from .math_recovery import detached_edges
from .mobile import HEADER_REGIONS, HEIGHT, SCRIPT, WIDTH, glyph, simple_scripts
from .panels import DENSE_LIMIT
from .parser import visible_drawings
from .reading import join_line_breaks, lexical_hyphens, protected
from .salience import AUTO, choice
from .script_pairs import contains, script_boxes
from .study import (
    CONTEXT_ONLY,
    RECAP,
    RUN_IN,
    SECTION_MAP,
    UNCERTAIN,
    Sentence,
    background_support,
    classify,
    context_rows,
    depends_on_previous,
    enumeration_support,
    numbered_support,
    paired_support,
    paragraph_support,
    protection_signals,
    repeats_topic,
    secondary_material,
    split,
    vocabulary_text,
)
from .table_detail import bitmap_tables


class VerificationError(ConversionError):
    """Reject a result before any artifact is published."""


def require(condition, description):
    if not condition:
        raise VerificationError(description)


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def comparable(text, *, keep_hyphens=False):
    # PDF text layers omit our explicit markers for raised / lowered glyphs.
    plain = SCRIPT.sub(lambda m: m[0][2:-1], text)
    return compact(
        join_line_breaks(plain.replace("\u2060", "").replace("\xad", ""), keep_hyphens)
    )


def stray_math(blocks):
    """Look for detached limits and case braces independently of crop hashes."""
    for i, block in enumerate(blocks):
        if block.kind not in ("paragraph", "heading") or not re.fullmatch(
            r"[{}]|\d{1,3}[α-ω]?|[A-Za-zα-ω+−]{1,4}\s+[X∑]|\d+\s+p", block.text.strip()
        ):
            continue
        box = pdf.Rect(block.anchor.bbox)
        if box.height > 36 or box.width > 35 or box.is_empty:
            continue
        for other in blocks[max(0, i - 8) : i + 9]:
            if other.anchor.page != block.anchor.page or other.kind not in (
                "formula",
                "facsimile",
            ):
                continue
            body = pdf.Rect(other.anchor.bbox)
            if body.height < 1.25 * box.height or body.width < 3 * box.width:
                continue
            intersection = box & body
            if (
                block.text == "{"
                and abs(body.x0 - box.x1) <= 4
                and body.y0 <= box.y0 < body.y1
            ):
                yield block
                break
            if (
                other.kind == "formula"
                and intersection.width >= box.width * 0.8
                and intersection.height >= box.height * 0.28
                and re.search(r"[=≔∑∫∇√≤≥]|[_^]\(", other.text)
            ):
                yield block
                break


def issue(report, code, detail, pages=(), edition="source"):
    report["issues"].append(
        {
            "code": code,
            "detail": detail,
            "edition": edition,
            "pages": sorted(set(pages)),
        }
    )


def inventory(source, raw, original, options, layout, ocr):
    """Inventory visible source words and images separately from block classification."""
    by_page = defaultdict(list)
    watermark_words = defaultdict(list)
    crops = defaultdict(list)
    anchors_by_page = defaultdict(list)
    vectors = Counter()
    vector_count = 0
    dense = []
    for b in raw.blocks:
        if b.kind in ("figure", "formula", "facsimile", "encoding_crop"):
            anchors_by_page[b.anchor.page].append(pdf.Rect(b.anchor.bbox))
            crops[b.anchor.page].append(pdf.Rect(b.anchor.bbox) + (-2, -2, 2, 2))
        bounds = pdf.Rect(b.anchor.bbox) + (-1, -1, 1, 1)
        if b.kind == "watermark":
            watermark_words[b.anchor.page].append((bounds, compact(b.text)))
        else:
            by_page[b.anchor.page].append(bounds)
    require(len({b.id for b in raw.blocks}) == len(raw.blocks), "原始块编号重复。")
    require(
        {x.id for x in raw.blocks} == {x.source_ids[0] for x in original.blocks},
        "阅读版缺少来源块。",
    )
    caption_overlap = set()
    captions = defaultdict(list)
    table_count = 0
    broken_tables = Counter()
    for block in raw.blocks:
        if block.kind == "caption":
            captions[block.anchor.page].append(pdf.Rect(block.anchor.bbox))
    report = {
        "schema": 1,
        "paperflow_version": __version__,
        "source_sha256": hashlib.sha256(source).hexdigest(),
        "options": asdict(options),
        "layout": asdict(layout),
        "issues": [],
        "outputs": {},
        "scope": "按解析后正文和可提取的 PDF 图文核对。无法证明语义完整性或所有图形的识别率。",
    }
    require(original.source_hash == report["source_sha256"], "原文摘要校验失败。")
    keep_hyphens = lexical_hyphens(raw)
    layers = {}
    uncovered = Counter()
    pairs = 0
    split_pairs = Counter()
    clipped_words = Counter()
    graphics = Counter()
    scans = []
    total = 0
    image_count = 0
    with pdf.open(stream=source, filetype="pdf") as doc:
        report["source_pages"] = len(doc)
        outline = doc.get_toc()
        report["bookmarks"] = [
            {"title": title, "level": level, "page": page}
            for level, title, page in outline
        ]
        heading_keys = {
            (b.anchor.page, compact(b.text).casefold())
            for b in raw.blocks
            if b.kind == "heading"
        }
        missing = [
            page
            for _, title, page in outline
            if (page, compact(title).casefold()) not in heading_keys
        ]
        if missing:
            issue(
                report,
                "headings",
                "部分书签无法精确匹配标题，请核对章首位置。",
                [p for p in missing if p > 0],
            )
        for i, page in enumerate(doc, 1):
            if page.rotation:
                page.remove_rotation()
            # The default low-level text page can include text hidden outside
            # a placed PDF's crop. Keep a separate audit of those differences.
            layer = page.get_textpage(flags=pdf.TEXTFLAGS_WORDS)
            raw_text = layer.extractText()
            layers[i] = comparable(ocr.get(i, raw_text), keep_hyphens=keep_hyphens)
            boxes = by_page[i]
            words = layer.extractWORDS()
            total += len(words)
            raw_count = len(
                page.get_textpage(
                    flags=pdf.TEXTFLAGS_WORDS & ~pdf.TEXT_MEDIABOX_CLIP
                ).extractWORDS()
            )
            if raw_count > len(words):
                clipped_words[i] = raw_count - len(words)
            # A small spatial grid avoids comparing every word with every block.
            grid = defaultdict(list)
            height = max(1, page.rect.height / 40)
            for box in boxes:
                for row in range(
                    max(0, int(box.y0 / height)), min(40, int(box.y1 / height)) + 1
                ):
                    grid[row].append(box)
            # Check one enclosing anchor, not three separately covered centers.
            # Undo the one-point word tolerance before comparing script extents.
            for parts in script_boxes(layer.extractDICT()["blocks"]):
                pairs += 1
                bounds = parts[0] | parts[1] | parts[2]
                if not any(
                    contains(box + (1, 1, -1, -1), bounds)
                    for box in grid[int(bounds.y0 / height)]
                ):
                    split_pairs[i] += 1
            for x0, y0, x1, y1, word, *_ in words:
                point = pdf.Point((x0 + x1) / 2, (y0 + y1) / 2)
                if not any(
                    point in box for box in grid[int(point.y / height)]
                ) and not any(
                    point in box and compact(word) in label
                    for box, label in watermark_words[i]
                ):
                    uncovered[i] += 1
            for count, path in enumerate(visible_drawings(page), 1):
                if count == DENSE_LIMIT + 1:
                    dense.append(i)
                rect = path["rect"]
                # Ignore small decorations. Include zero-height table rules.
                if max(rect.width, rect.height) < 20:
                    continue
                vector_count += 1
                if not any(
                    box.x0 <= rect.x0 <= rect.x1 <= box.x1
                    and box.y0 <= rect.y0 <= rect.y1 <= box.y1
                    for box in crops[i]
                ):
                    vectors[i] += 1
            images = page.get_image_info()
            grids = [
                t & page.rect
                for t in bitmap_tables(images, page.rect)
                if t.intersects(page.rect)
            ]
            table_count += len(grids)
            # A set of fragments can cover every word yet separate row labels
            # from the data. Require one crop containing the entire grid.
            anchors = anchors_by_page[i]
            for table in grids:
                if not any(table in anchor for anchor in anchors):
                    broken_tables[i] += 1
            # Bitmap tables are printed exactly to their outer rules. Other
            # crops retain their conservative padding for the overlap check.
            for area in captions[i]:
                if any(
                    (area & (anchor if anchor in grids else box)).get_area()
                    > area.get_area() * 0.3
                    for anchor, box in zip(anchors, crops[i], strict=True)
                ):
                    caption_overlap.add(i)
            for info in images:
                rect = pdf.Rect(info["bbox"]) & page.rect
                if rect.is_empty or min(rect.width, rect.height) < 10:
                    continue
                image_count += 1
                if rect.get_area() > 0.9 * page.rect.get_area() and not words:
                    scans.append(i)
                if not any(rect in box for box in crops[i]):
                    graphics[i] += 1
    # Inspect the final text stream as well. A large anchor can contain the
    # next block's subscript even when the two blocks render separately.
    stray = Counter(b.anchor.page for b in stray_math(original.blocks))
    if stray:
        issue(
            report,
            "stray_math",
            "疑似公式边界外的分母、上下限或分段括号，请对照原页核对。",
            stray,
        )
    detached = Counter(left.anchor.page for left, _ in detached_edges(original.blocks))
    report["inventory"] = {
        "blocks": dict(Counter(b.kind for b in raw.blocks)),
        "words": total,
        "stacked_scripts": pairs,
        "split_scripts": sum(split_pairs.values()),
        "detached_scripts": sum(detached.values()),
        "stray_math": sum(stray.values()),
        "uncovered_word_centers": sum(uncovered.values()),
        "clip_filtered_words": sum(clipped_words.values()),
        "clip_filtered_pages": sorted(clipped_words),
        "caption_overlap_pages": sorted(caption_overlap),
        "images": image_count,
        "bitmap_tables": table_count,
        "fragmented_tables": sum(broken_tables.values()),
        "vector_paths": vector_count,
        "uncovered_paths": sum(vectors.values()),
        "uncovered_images": sum(graphics.values()),
        "ocr_pages": sorted(ocr),
    }
    encoding_pages = {b.anchor.page for b in raw.blocks if b.kind == "encoding_crop"}
    if encoding_pages:
        issue(
            report,
            "font_mapping",
            "部分汉字的字宽异常，数字或字母可能被错读。相关区域已保留原图，不参与学习选句。请对照原页。",
            encoding_pages,
        )
    recovered = {b.anchor.page for b in raw.blocks if b.kind == "recovered_text"}
    if recovered:
        issue(
            report,
            "font_recovery",
            "部分正文根据内嵌字体恢复，已核对字形编号与位置。请对照原页复核字词和间距，恢复段落不参与学习选句。",
            recovered,
        )
    if detached:
        issue(
            report,
            "detached_scripts",
            "相邻段落分别以高位标记结尾、低位标记开头，可能是断开的分式或上下标，请核对原页。",
            detached,
        )
    if split_pairs:
        issue(
            report,
            "split_scripts",
            "同一变量的上下标可能被拆到不同段落，请对照原页核对公式。",
            split_pairs,
        )
    if broken_tables:
        issue(
            report,
            "fragmented_table",
            "表格未能在同一个区域内完整保留。",
            broken_tables,
        )
    if caption_overlap:
        issue(
            report,
            "caption_overlap",
            "图注与截图区域重叠，可能重复或截断，请核对原图。",
            caption_overlap,
        )
    if dense:
        issue(
            report,
            "dense_vectors",
            "此页矢量图形密集，已按图组或整页保留。并排图按从左到右的顺序上下排列，请放大核对坐标轴、图例与图注。",
            dense,
        )
    if vectors:
        issue(
            report,
            "vector",
            "存在未被截图完整覆盖的线条或矢量路径，请核对表格、页眉及装饰线。",
            vectors,
        )
    if uncovered:
        issue(
            report,
            "source_words",
            "部分原文字词的中心落在解析区域之外，需核对缺失。",
            uncovered,
        )
    if graphics:
        issue(
            report,
            "source_images",
            "部分原始位图未完全落入单个解析区域，请核对背景图和扫描页。",
            graphics,
        )
    if scans or ocr:
        issue(
            report, "scan", "扫描页的文字识别、图形和上下标需人工复核。", [*scans, *ocr]
        )
    return report, layers, outline


def verify_context(blocks, plan):
    """Rebuild paragraph membership and dependencies from the original."""
    sections = {}
    sentences = {}
    for row, section, refs in context_rows(blocks):
        require(plan.removed.isdisjoint(refs), "后句依赖已删原句。")
        sections[row.uid] = (section, len(sections))
        sentences[row.block.id, row.index] = row
    groups = {}
    for members, links in paragraph_support(blocks):
        affected = plan.removed.intersection(members)
        if not affected:
            continue
        if links:
            require(
                len(affected) == len(members)
                and all(plan.cut_support.get(uid) == links[uid] for uid in members),
                "复述段落删减不完整或原句顺序不符。",
            )
            groups.update(dict.fromkeys(members, members[0]))
        else:
            for uid in affected:
                bid, index = uid.rsplit(":", 1)
                require(
                    classify(sentences[bid, int(index) - 1])[1]
                    not in (UNCERTAIN, CONTEXT_ONLY, RECAP),
                    "段落仅部分重复，无法删减。",
                )
    return sections, sentences, groups


def decision_audit(blocks, plan):
    """Keep overlapping source signals distinct from the final editorial decision."""
    incoming = defaultdict(list)
    rows = {}
    for sentence, _, refs in context_rows(blocks):
        for target in refs:
            incoming[target].append(sentence.uid)
        uid = sentence.uid
        if uid not in plan.decisions:
            continue
        level, reason = plan.decisions[uid]
        rows[uid] = {
            "page": sentence.block.anchor.page,
            "level": level,
            "reason": reason,
            "signals": list(protection_signals(sentence.text)),
            "removed": uid in plan.removed,
        }
    totals = Counter()
    for uid, row in rows.items():
        if uid in incoming:
            row["referenced_by"] = incoming[uid]
            row["signals"].append("后句可能指代本句")
        totals.update(row["signals"])
    require(rows.keys() == plan.decisions.keys(), "删句分级缺少来源。")
    return {"signals": dict(totals), "sentences": rows}


def content_check(original, edition, short, plan, options, report, layers, rewritten):
    blocks = {b.id: b for b in original.blocks}
    require(len(blocks) == len(original.blocks), "阅读块编号重复。")
    body = [
        b for b in edition.blocks if b.kind not in ("summary", "overview", "vocabulary")
    ]
    require([b.id for b in body] == list(blocks), "正文有缺失、重复或顺序变化。")
    for b in body:
        old = blocks[b.id]
        require(
            b == old
            or (
                rewritten
                and b.kind == "paragraph"
                and b.anchor == old.anchor
                and protected(old.text) == protected(b.text)
            ),
            "阅读版出现未授权改写。",
        )
    ref = {b.id: b for b in short.blocks}
    require(
        [b.id for b in short.blocks] == [k for k in blocks if k in ref],
        "精简版原句次序异常。",
    )
    numbered = dict(numbered_support(original.blocks)) if plan.removed else {}
    mode = report.get("preferences", {}).get("compression")
    focus = mode in ("focus", "semantic")
    if plan.paper_map:
        require(
            plan.removed.isdisjoint(plan.paper_map.protected),
            "精简版丢失全文论证依据。",
        )
    if plan.removed.intersection(plan.semantic):
        from .semantic import verify_cuts

        require(
            mode == "semantic" and verify_cuts(original.blocks, plan),
            "语义删减缺少有效的保留依据。",
        )
    deleted = []
    kept = set()
    before = after = sum(r["paragraph_chars"] for r in report.get("math_recovery", ()))
    coverage = Counter()
    frequencies = Counter()
    for b in original.blocks:
        target = ref.get(b.id)
        if b.kind != "paragraph":
            require(b == target, "精简版丢失标题、图表或公式，或更改了恢复的正文。")
            # Reflowed prose on either side of a cropped formula is still
            # visible body text, even though it cannot supply study evidence.
            if b.kind in ("recovered_text", "math_context", "list_item"):
                before += len(b.text)
                after += len(b.text)
            continue
        before += len(b.text)
        after += len(target.text) if target else 0
        remaining = []
        for j, t in enumerate(split(b.text)):
            s = Sentence(b, t, j)
            if options.concise:
                frequencies[b.anchor.page, t] += 1
                if s.uid in plan.decisions:
                    coverage["classified"] += 1
                elif b.id not in plan.chapter_paragraphs:
                    coverage["outside_chapters"] += 1
                elif s.uid in plan.unaligned:
                    coverage["unaligned"] += 1
                else:
                    coverage["filtered"] += 1
            if s.uid not in plan.removed:
                kept.add(s.uid)
                remaining.append(t)
                continue
            level, reason = plan.decisions[s.uid]
            original_level = classify(s)[0]
            # verify_cuts has already reconstructed the complete replicate series
            # and recomputed the aggregate. Chinese 分别 otherwise triggers P0.
            series = s.uid in plan.semantic and plan.semantic[s.uid].is_series
            require(
                level in ("P2", "P3")
                and (original_level != "P0" or series)
                and (original_level != "P1" or (focus and plan.cut_support.get(s.uid)))
                and (
                    not (
                        (protected(t) and not series)
                        or RUN_IN.fullmatch(t)
                        or SECTION_MAP.fullmatch(t)
                        or outline_topic(t)
                        or s.uid in numbered
                        or retrospective(t)
                        or (discussion_topics(t) and not topics(t))
                    )
                    or (
                        s.uid in numbered
                        and plan.cut_support.get(s.uid) == numbered[s.uid]
                        and focus
                    )
                )
                and comparable(t) in layers[b.anchor.page],
                "精简版误删了受保护的内容。",
            )
            deleted.append(
                {
                    "id": s.uid,
                    "level": level,
                    "page": b.anchor.page,
                    "text": t,
                    "reason": reason,
                }
            )
        require(
            (target is None and not remaining)
            or (
                target
                and target.anchor == b.anchor
                and target.source_ids == b.source_ids
                and target.kind == b.kind
                and list(split(target.text)) == remaining
            ),
            "精简版有改写、错序或来源偏差。",
        )
    require(len(deleted) == len(plan.removed), "删句清单不完整。")
    # Bind each contextual deletion to the original, surviving text. Never
    # trust an ID alone or take the support from a generated study note.
    removed_counts = Counter((row["page"], row["text"]) for row in deleted)
    backgrounds = dict(background_support(original.blocks)) if deleted else {}
    enumerations = dict(enumeration_support(original.blocks)) if deleted else {}
    pairs = dict(paired_support(original.blocks)) if deleted else {}
    if deleted:
        sections, sentences, groups = verify_context(original.blocks, plan)
    proposals = dict(secondary_material(original.blocks)) if plan.contextual else {}
    for row in deleted:
        uid = row["id"]
        if uid in plan.semantic:
            row["semantic"] = plan.semantic[uid].role
            if uid in plan.approved:
                key = choice(original.source_hash, uid, row["text"])
                require(plan.approved[uid] == key, "语义删减的选择码与原句不符。")
                row["choice"] = key
                row["reason"] = "手动删去 · " + row["reason"]
        if uid in plan.contextual:
            context = plan.contextual[uid]
            require(
                focus
                and proposals.get(uid) == (context, row["reason"])
                and plan.cut_support.get(uid) == context.anchors
                and uid not in plan.reserved,
                "辅助说明缺少可核验的保留上下文。",
            )
            if row["reason"] != AUTO:
                key = choice(original.source_hash, uid, row["text"])
                require(plan.approved.get(uid) == key, "缺少对应原句的选择码。")
                row["choice"] = key
                row["reason"] = "手动删去 · " + row["reason"]
            row["selection"] = asdict(context)
        bid, index = uid.rsplit(":", 1)
        sentence = sentences[bid, int(index) - 1]
        if uid in groups:
            row["paragraph"] = groups[uid]
        elif uid in backgrounds:
            require(
                plan.cut_support.get(row["id"]) == backgrounds[row["id"]],
                "重述缺少完整、有序的相邻原句依据。",
            )
        if ADDRESSES.fullmatch(row["text"]) or PREVIEW.fullmatch(row["text"]):
            require(
                row["id"] in pairs
                and plan.cut_support.get(row["id"]) == pairs[row["id"]]
                and focus,
                "重复内容缺少完整的保留依据。",
            )
        if COMPARISON.fullmatch(row["text"]) or NAMED_LIST.fullmatch(row["text"]):
            require(
                row["id"] in enumerations
                and plan.cut_support.get(row["id"]) == enumerations[row["id"]],
                "列举导读缺少完整、有序的原文依据。",
            )
        links = []
        for uid in plan.cut_support.get(row["id"], ()):
            if uid in blocks:
                block = blocks[uid]
                require(
                    (
                        block.kind == "heading"
                        or (block.kind == "caption" and pointer(row["text"]))
                    )
                    and block == ref.get(uid),
                    "导读缺少对应标题或题注。",
                )
                text = block.text
            else:
                require(uid in kept, "删减依据已被移除。")
                bid, index = uid.rsplit(":", 1)
                block = blocks[bid]
                text = list(split(block.text))[int(index) - 1]
                require(text in ref[bid].text, "精简正文无法找到保留依据。")
            page = block.anchor.page
            require(comparable(text) in layers[page], "删减依据未能定位原文。")
            links.append({"id": uid, "page": page, "text": text})
        if (
            row["id"] not in plan.contextual
            and row["id"] not in plan.semantic
            and row["id"] not in groups
            and row["id"] not in backgrounds
            and row["id"] not in enumerations
            and row["id"] not in pairs
            and row["id"] not in numbered
            and classify(sentence)[1] in (UNCERTAIN, CONTEXT_ONLY)
        ):
            require(
                len(links) == 1
                and (
                    (
                        links[0]["text"] == row["text"]
                        and links[0]["id"] in kept
                        and sections[links[0]["id"]][0] == sections[row["id"]][0]
                        and sections[links[0]["id"]][1] < sections[row["id"]][1]
                        and not depends_on_previous(row["text"])
                    )
                    or (
                        repeats_topic(sentence, sentences)
                        and links[0]["id"]
                        == sentences[sentence.block.id, sentence.index - 1].uid
                    )
                ),
                "删句缺少同一小节的原句依据。",
            )
        if RESTATEMENT.match(row["text"]):
            require(
                all(link["id"] in kept for link in links)
                and recap_matches(row["text"], [link["text"] for link in links]),
                "重述与保留原句不符。",
            )
        subjects = topics(row["text"])
        if subjects and not (row["id"] in numbered and discussion_topics(row["text"])):
            require(
                len(links) == len(subjects)
                and all(
                    link["id"] in blocks and matches_topic(topic, link["text"])
                    for topic, link in zip(subjects, links, strict=True)
                ),
                "导读的对应标题不完整。",
            )
        key = row["page"], row["text"]
        if frequencies[key] > 1:
            copies = frequencies[key]
            require(
                any(
                    link["page"] == row["page"] and link["text"] == row["text"]
                    for link in links
                )
                and copies > removed_counts[key]
                and layers[row["page"]].count(comparable(row["text"])) == copies,
                "同页重复原句数量无法核对。",
            )
            row["occurrences"] = copies
        if links:
            row["support"] = links
            pages = "、".join(str(n) for n in sorted({link["page"] for link in links}))
            row["reason"] += f"（原文第 {pages} 页）"
    terms = defaultdict(list)
    for term in plan.terms:
        source = blocks.get(term["id"])
        require(
            options.vocabulary
            and source
            and source.kind == "paragraph"
            and term["word"] in source.text
            and term["page"] == source.anchor.page,
            "词注与原文不一致。",
        )
        terms[source.id].append(term)
    expected_notes = iter(terms.items())
    previous = None
    for note in edition.blocks:
        if note.kind != "vocabulary":
            previous = note
            continue
        uid, rows = next(expected_notes, (None, None))
        require(
            uid
            and previous
            and note.id == uid + ".words"
            and note.anchor == blocks[uid].anchor
            and note.source_ids == blocks[uid].source_ids
            and note.text == vocabulary_text(rows)
            and all(
                row.get("after_id", uid) == previous.id
                and row.get("display_page", row["page"]) == previous.anchor.page
                for row in rows
            ),
            "词注内容、顺序或位置异常。",
        )
    require(next(expected_notes, None) is None, "词注缺失。")
    summary_blocks = [b for b in edition.blocks if b.kind == "summary"]
    if options.summaries:
        expected = []
        cited = {s.uid: s for s in plan.summaries}
        if plan.paper_guide:
            lead = plan.paper_guide
            ids = lead["summary_ids"]
            abstract_ids = {b.id for b in plan.abstract_blocks}
            require(
                ids
                and cited[ids[0]].block.id in abstract_ids
                and any(cited[uid].block.id not in abstract_ids for uid in ids),
                "全文导读缺少摘要或正文依据。",
            )
            expected.append(
                (lead["block"] + ".summary0", cited[ids[0]], lead["ai_summary"])
            )
        for i, chapter in enumerate(plan.chapters):
            ids = chapter["summary_ids"]
            guide = chapter.get("ai_summary")
            if guide:
                require(
                    ids and set(ids) <= set(plan.chapter_ids[i]),
                    "章节导读引用了其他章节。",
                )
            for n, uid in enumerate(ids[:1] if guide else ids):
                expected.append((chapter["block"] + f".summary{n}", cited[uid], guide))
        require(len(summary_blocks) == len(expected), "导读或摘录缺失。")
        for block, (bid, s, guide) in zip(summary_blocks, expected, strict=True):
            require(
                block.id == bid
                and block.anchor == s.block.anchor
                and block.source_ids == s.block.source_ids
                and (
                    block.text == guide
                    if guide
                    else block.text.endswith("·  " + s.text)
                ),
                "导读或摘录与出处不一致。",
            )
    for c in plan.cards:
        require(
            c.question.endswith(("？", "?"))
            and c.answer
            and c.answer not in c.question
            and "___" not in c.question + c.answer
            and (
                c.source == "local"
                and c.answer == c.evidence.text
                or c.source == "dsh"
                and len(c.answer) >= 10
                and c.answer != c.evidence.text
            ),
            "知识卡缺少独立问题、答案或原文依据。",
        )
    evidence = []
    for kind, entries in (
        ("summary", {s.uid: s for s in plan.summaries}.values()),
        ("flashcard", [c.evidence for c in plan.cards]),
        (
            "card_support",
            list({s.uid: s for c in plan.cards for s in c.supporting}.values()),
        ),
    ):
        for s in entries:
            page = s.block.anchor.page
            require(
                s.uid in kept and s.text in blocks[s.block.id].text,
                "精简版缺少小结或闪卡依据。",
            )
            require(
                comparable(s.text) in layers[page], "小结或闪卡无法对应原文页文字。"
            )
            evidence.append({"kind": kind, "id": s.uid, "page": page, "text": s.text})
    starts = {c["block"]: c for c in plan.chapters}
    chapter = None
    for b in original.blocks:
        if b.id in starts:
            chapter = starts[b.id]
            chapter["removed_count"] = 0
        if chapter is not None and b.kind == "paragraph" and plan.removed:
            chapter["removed_count"] += sum(
                f"{b.id}:{i}" in plan.removed for i, _ in enumerate(split(b.text), 1)
            )
    report["study"] = {
        **({"paper_guide": plan.paper_guide} if plan.paper_guide else {}),
        "chapters": plan.chapters,
        "evidence": evidence,
        "levels": dict(Counter(x[0] for x in plan.decisions.values())),
        "decision_reasons": dict(Counter(x[1] for x in plan.decisions.values())),
        "removed": deleted,
        "suggestions": plan.suggestions,
        "restored": plan.restored,
        "body_chars": before,
        "retained_chars": after,
        "reduction_percent": round(100 * (before - after) / max(1, before), 2),
        "summaries": len(summary_blocks),
        "cards": len(plan.cards),
        "deck": [
            {
                "source": c.source,
                "source_ids": [s.uid for s in (c.evidence, *c.supporting)],
                "pages": c.pages,
                "question": c.question,
                "answer": c.answer,
                "page": c.evidence.block.anchor.page,
                "chapter": c.chapter,
                "text": c.evidence.text,
            }
            for c in plan.cards
        ],
        "protected_evidence": len(evidence),
        "vocabulary": len(plan.terms),
    }
    if options.concise:
        require(
            coverage["classified"] == len(plan.decisions), "删句分级清单与正文不一致。"
        )
        report["study"]["decision_audit"] = decision_audit(original.blocks, plan)
        report["study"]["decision_coverage"] = {
            "total": coverage.total(),
            "classified": coverage["classified"],
            "outside_chapters": coverage["outside_chapters"],
            "filtered": coverage["filtered"],
            "unaligned": coverage["unaligned"],
        }
    if options.summaries and any(not c["summary_ids"] for c in plan.chapters):
        issue(
            report,
            "no_summary",
            "部分章节没有完整、可核对的摘录。",
            [c["page"] for c in plan.chapters if not c["summary_ids"]],
        )
    if options.concise and not deleted:
        issue(report, "no_cuts", "未找到可以稳妥删除的句子，精简版保留完整正文。")
    if rewritten:
        issue(report, "rewrite", "启用了模型改写，需要核对语义与限定条件。")


def paired_origins(runs):
    """Check the two annotations have one attachment point on the same line."""
    pairs = []
    it = iter(runs)
    for high in it:
        if not high.paired:
            continue
        low = next(it, None)
        require(
            low
            and low.paired
            and high.marker.startswith("^")
            and low.marker.startswith("_")
            and (low.x, low.baseline, low.size) == (high.x, high.baseline, high.size),
            "成对上下标没有对齐同一个基字符。",
        )
        pairs.append((high.x, high.baseline, high.size))
    return pairs


def text_boxes(lines, pairs):
    """MuPDF can split one line at the backwards x movement of a lower script.

    Join only that seam, after the actual paint positions have been checked.
    All surrounding text and image boxes still participate in overlap checks.
    """
    prior = None
    bounds = None
    for line in lines:
        box = pdf.Rect(line["bbox"])
        first = line["spans"][0] if line["spans"] else None
        if (
            prior
            and first
            and any(
                abs(prior["origin"][0] - x) < 0.15
                and abs(first["origin"][0] - x) < 0.15
                and abs(prior["origin"][1] - (y - 0.45 * size)) < 0.15
                and abs(first["origin"][1] - (y + 0.30 * size)) < 0.15
                and abs(prior["size"] - 0.72 * size) < 0.1
                and abs(first["size"] - 0.72 * size) < 0.1
                for x, y, size in pairs
            )
        ):
            bounds.include_rect(box)
        else:
            if bounds is not None:
                yield bounds
            bounds = box
        prior = line["spans"][-1] if line["spans"] else None
    if bounds is not None:
        yield bounds


def verify_scripts(page, runs):
    """ActualText can be correct even when the visible exponent is missing."""
    if not runs:
        return
    painted = [
        (code, point, span["size"])
        for span in page.get_texttrace()
        if span["type"] == 0 and span["opacity"] > 0.95
        for code, gid, point, _ in span["chars"]
        if gid > 0
    ]
    # Use physical paint order and check glyphs independently of text extraction.
    chars = iter(painted)
    for run in runs:
        x = run.x
        shift = -0.36 if run.marker[0] == "^" else 0.20
        if run.paired:
            shift = -0.45 if run.marker[0] == "^" else 0.30
        y = run.baseline + run.size * shift
        size = run.size * 0.72
        for char in run.marker[2:-1]:
            require(
                any(
                    code == ord(char)
                    and abs(px - x) < 0.2
                    and abs(py - y) < 0.2
                    and abs(actual - size) < 0.1
                    for code, (px, py), actual in chars
                ),
                f"第 {page.number + 1} 页上下标字形或位置异常。",
            )
            x += glyph(char, run.bold)[1] * size


def verify_table_search(page, planned):
    """The extra text may only locate words in the corresponding original crop."""
    if not planned.table_search:
        return {}
    grids = {
        bid: pdf.Rect(box) for bid, kind, box, *_ in planned.crops if kind == "figure"
    }
    chars = iter(
        (code, gid, x, y, span["size"], bbox, span["dir"])
        for span in page.get_texttrace()
        if span["type"] == 3
        for code, gid, (x, y), bbox in span["chars"]
    )
    indexed = {}
    for idx, (bid, words) in planned.table_search.items():
        area = grids.get(bid)
        require(
            area is not None
            and bid not in indexed
            and words
            and 0 <= idx < len(planned.lines)
            and planned.lines[idx] == " ".join(w.copy_text for w in words),
            "表格检索文字与原图记录不符。",
        )
        for word in words:
            rotation = pdf.Matrix(word.angle)
            last = word.x
            for c in word.text:
                char = next(chars, None)
                require(char is not None, "表格检索文字缺失。")
                code, gid, x, y, size, bbox, direction = char
                x, y = pdf.Point(x, y) * rotation
                require(
                    code == ord(c)
                    and gid > 0
                    and pdf.Point(direction) * rotation == pdf.Point(1, 0)
                    and abs(x - last) < 0.2
                    and abs(y - word.baseline) < 0.2
                    and abs(size - word.size) < 0.1
                    and pdf.Rect(bbox) * rotation
                    in area * rotation + (-0.5, -2, 0.5, 2),
                    "表格检索字符或位置不符。",
                )
                last = (pdf.Rect(bbox) * rotation).x1
            require(abs(last - word.x - word.width) < 0.2, "表格检索范围不符。")
        indexed[bid] = (area, len(words))
    require(next(chars, None) is None, "存在未登记的表格检索文字。")
    return indexed


def validate_pdf(name, artifact, report, *, trace=(), paper=None, cards=()):
    """Read back the final bytes, including every link, raster crop and body line."""
    warnings = defaultdict(list)
    origins = [p.origin for p in trace]
    starts = {}
    continuations = {}
    for i, pg in enumerate(trace):
        for source in pg.sources:
            starts.setdefault(source, i)
    anchors = (
        {b.id: b.anchor.page for b in paper.blocks if b.kind != "summary"}
        if trace
        else {}
    )
    if name == "reading":
        for term in report.get("study", {}).get("terms", []):
            anchors[term["id"] + ".words"] = term.get("display_page", term["page"])
    appendix = report["source_pages"] if trace and report["layout"]["originals"] else 0
    count = crops = links = 0
    body_text = defaultdict(str)
    mapped_bookmarks = 0
    contents_areas = {}
    crop_areas = defaultdict(list)
    sheets = [group for pg in trace for group in pg.sheets]
    offset = len(trace) + len(sheets)
    expected = offset + appendix if trace else 2 * len(cards)
    if trace:
        if appendix:
            citations = {bid: source for pg in trace for bid, source, _ in pg.citations}
            require(
                citations
                == {
                    block.id: block.anchor.page
                    for block in paper.blocks
                    if block.kind in ("summary", "proof_note", "vocabulary")
                },
                "小结、词注或证明缺少原文链接。",
            )
        ids = {i for pg in trace for i in pg.ids}
        clipped = {c[0] for pg in trace for c in pg.crops}
        seen = {
            b.source_ids[0]
            for b in paper.blocks
            if b.id in clipped
            and b.kind not in ("overview", "summary", "vocabulary")
            and b.source_ids
        }
        require(
            all(
                b.id in ids or (b.kind == "paragraph" and b.source_ids[0] in seen)
                for b in paper.blocks
            ),
            "排版遗漏内容块。",
        )
        require(
            [i for pg in trace for i in pg.ids if i in clipped]
            == [b.id for b in paper.blocks if b.id in clipped],
            "图像区域重复或顺序异常。",
        )
        expected_entries = [
            b.id
            for b in paper.blocks
            if b.kind == "contents_entry" and b.id not in clipped
        ]
        require(
            [row[0] for pg in trace for row in pg.contents] == expected_entries,
            "目录链接与目录条目不一致。",
        )
        heading_pages = {}
        for n, pg in enumerate(trace, 1):
            for bid in pg.ids:
                heading_pages.setdefault(bid, n)
        headings = defaultdict(list)
        for b in paper.blocks:
            if b.kind == "heading":
                headings[b.anchor.page, b.text].append(heading_pages[b.id])
        watermarks = {pg.watermark[0]: pg.watermark[1] for pg in trace if pg.watermark}
        headers = [pg.header[:2] for pg in trace if pg.header]
        head_ids = {bid for bid, _ in headers}
        require(
            headers
            == [
                (b.id, b.text)
                for b in paper.blocks
                if b.id in head_ids and b.kind == "running_header"
            ],
            "页眉文字或顺序与原文不符。",
        )
        require(
            all(
                b.kind == "watermark" and b.text == watermarks[b.id]
                for b in paper.blocks
                if b.id in watermarks
            ),
            "页眉或水印文字与来源不符。",
        )
        require(
            [(pg.origin, pg.journal_page) for pg in trace if pg.journal_page]
            == [
                (b.anchor.page, b.text)
                for b in paper.blocks
                if b.kind == "folio" and b.text != str(b.anchor.page)
            ],
            "印刷页码与来源不符。",
        )
        text_blocks = [
            b
            for b in paper.blocks
            if b.kind != "folio"
            and b.id not in head_ids
            and b.id not in watermarks
            and b.id not in clipped
            and not (b.kind == "paragraph" and b.source_ids[0] in seen)
        ]
        # Derive the inventory from the edition, before trusting the writer's trace.
        require(
            [run.marker for pg in trace for run in pg.scripts]
            == [
                marker
                for b in text_blocks
                if b.kind != "contents_entry" and simple_scripts(b)
                for marker in SCRIPT.findall(b.text)
            ],
            "排版计划遗漏或改变了上下标。",
        )
        require(
            [r.marker for pg in trace for r in pg.scripts if r.paired]
            == [
                marker
                for b in text_blocks
                if b.has_paired_scripts and simple_scripts(b)
                for high, low in pairwise(SCRIPT.finditer(b.text))
                if high.end() == low.start()
                for marker in (high[0], low[0])
            ],
            "成对上下标的排版与原文不符。",
        )
        require(
            compact("".join(b.text for b in text_blocks))
            == compact(
                "".join(
                    line
                    for pg in trace
                    for idx, line in enumerate(pg.lines)
                    if idx not in pg.table_search
                )
            ),
            "排版计划与源文字不一致。",
        )
    with pdf.open(stream=artifact.data, filetype="pdf") as d:
        require(len(d) == expected and not d.is_repaired, "输出文件损坏或页数不符。")
        for i, page in enumerate(d):
            page_no = i + 1
            count += 1
            require(page.rect == pdf.Rect(0, 0, WIDTH, HEIGHT), "输出页面尺寸错误。")
            annotations = page.get_links()
            targets = [l.get("page", -1) for l in annotations]
            links += len(targets)
            if not trace:
                desired = [i ^ 1]
            elif i < len(trace):
                desired = []
                if appendix:
                    for k, source in enumerate(trace[i].sources):
                        desired.append(offset + source - 1)
                        require(
                            k < len(annotations)
                            and annotations[k]["kind"] == pdf.LINK_GOTO
                            and annotations[k]["from"]
                            == pdf.Rect(k * 112, HEIGHT - 34, k * 112 + 110, HEIGHT),
                            f"第 {page_no} 页原文跳转区域异常。",
                        )
                desired.extend(offset + src - 1 for _, src, _ in trace[i].citations)
                for _, title, printed, area in trace[i].contents:
                    dest = headings.get((printed, title), ())
                    require(
                        len(dest) == 1 and len(desired) < len(annotations),
                        "目录链接缺失或目标不唯一。",
                    )
                    link = annotations[len(desired)]
                    require(
                        link["kind"] == pdf.LINK_GOTO
                        and area in page.rect
                        and max(
                            abs(x - y) for x, y in zip(link["from"], area, strict=True)
                        )
                        < 0.2,
                        f"第 {page_no} 页目录点击区域异常。",
                    )
                    desired.append(dest[0] - 1)
                    contents_areas.setdefault(str(page_no), []).append(
                        [dest[0], area.y0, area.y1, title]
                    )
                for area, target in zoom.forward(trace[i]):
                    require(
                        len(annotations) > len(desired)
                        and annotations[len(desired)]["kind"] == pdf.LINK_GOTO
                        and zoom.close_rect(area, annotations[len(desired)]["from"]),
                        "放大链接位置异常。",
                    )
                    desired.append(target - 1)
            elif i < offset:
                group = sheets[i - len(trace)]
                zoom.verify_sheet(page, group, require)
                desired = [group[0]["body"] - 1]
                require(
                    len(annotations) == 1
                    and annotations[0]["kind"] == pdf.LINK_GOTO
                    and zoom.close_rect(annotations[0]["from"], zoom.BACK),
                    "放大页返回链接异常。",
                )
            else:
                source = i - offset + 1
                desired = [starts[source]] if source in starts else []
            require(
                targets == desired and all(0 <= j < len(d) for j in targets),
                f"第 {page_no} 页链接目标异常。",
            )
            pix = page.get_pixmap(
                matrix=pdf.Matrix(0.5, 0.5),
                colorspace=pdf.csGRAY,
                clip=pdf.Rect(8, 34, 312, 499),
            )
            if min(pix.samples) > 210:
                if i < len(trace) and trace[i].lines:
                    raise VerificationError(f"第 {page_no} 页只有页眉页脚。")
                warnings["blank"].append(page_no)
            if trace and i >= len(trace):
                continue
            layer = page.get_textpage(clip=pdf.Rect(-32, -32, WIDTH + 32, HEIGHT + 32))
            words = layer.extractWORDS()
            require(
                all(pdf.Rect(w[:4]) in (page.rect + (-1, -1, 1, 1)) for w in words),
                f"第 {page_no} 页有文字越界。",
            )
            if not trace:
                card = cards[i // 2]
                content = compact(layer.extractText())
                require(
                    compact(card.evidence.text if i % 2 else card.question) in content
                    and (not i % 2 or compact(card.answer) in content),
                    f"第 {page_no} 页闪卡文字不完整。",
                )
                continue
            planned = trace[i]
            verify_scripts(page, planned.scripts)
            indexed = verify_table_search(page, planned)
            footer = "".join(b[4] for b in layer.extractBLOCKS() if b[1] >= 500)
            require(
                all(f"原文第{n}页" in compact(footer) for n in planned.sources),
                f"第 {page_no} 页来源页码异常。",
            )
            if planned.header:
                _, label, region = planned.header
                left, right = HEADER_REGIONS[region]
                require(
                    compact(page.get_textbox(pdf.Rect(left, 0, right, 33)))
                    == compact(label),
                    f"第 {page_no} 页页眉文字异常。",
                )
            if planned.watermark:
                require(
                    compact(page.get_textbox(pdf.Rect(98, 0, 222, 33)))
                    == compact(planned.watermark[1]),
                    f"第 {page_no} 页页眉或水印文字异常。",
                )
            if planned.journal_page:
                require(
                    compact(page.get_textbox(pdf.Rect(120, 500, 224, 528)))
                    == compact(f"刊页{planned.journal_page}"),
                    f"第 {page_no} 页印刷页码异常。",
                )
            # MuPDF can emit synthetic spaces between glyph runs. Compare in paint order.
            lines = layer.extractBLOCKS()
            text = "".join(b[4] for b in lines if b[1] > 33 and b[3] < 501)
            require(
                compact(text) == compact("".join(planned.lines)),
                f"第 {page_no} 页渲染文字与计划不一致。",
            )
            require(
                all(
                    anchors[bid] in planned.sources
                    for bid in planned.ids
                    if bid in anchors
                ),
                f"第 {page_no} 页内容来源异常。",
            )
            if planned.break_y:
                y = planned.break_y
                cut = planned.break_line
                require(
                    45 < y < 493 and 0 <= cut < len(planned.lines), "跨页分界异常。"
                )
                for k, (top, bottom, expected_lines) in enumerate(
                    ((34, y, planned.lines[:cut]), (y, 500, planned.lines[cut:]))
                ):
                    src = planned.sources[k]
                    part = compact(
                        page.get_text("text", clip=pdf.Rect(0, top, WIDTH, bottom))
                    )
                    label = page.get_textbox(
                        pdf.Rect(112 * k, 500, 112 * k + 110, HEIGHT)
                    )
                    require(
                        part == compact("".join(expected_lines))
                        and compact(label) == ("上段·", "下段·")[k] + f"原文第{src}页",
                        f"第 {page_no} 页跨页文字或来源标记异常。",
                    )
                    body_text[src] += part
                upper = compact("".join(planned.lines[:cut]))
                continuations[str(page_no)] = {
                    "page": planned.sources[1],
                    "y": y,
                    "upper_chars": len(
                        upper.replace("\u2060", "").replace("\u00ad", "")
                    ),
                }
            else:
                body_text[planned.origin] += compact(text)
            images = page.get_image_info(hashes=True)
            require(len(images) == len(planned.crops), f"第 {page_no} 页图片数量不符。")
            rectangles = []
            for info, (bid, kind, box, digest, scale) in zip(
                images, planned.crops, strict=True
            ):
                area = pdf.Rect(info["bbox"])
                require(
                    area in page.rect
                    and max(abs(a - b) for a, b in zip(area, box)) < 0.2
                    and info["digest"].hex() == digest,
                    f"第 {page_no} 页原图裁切或像素异常。",
                )
                # Index by actual PDF paint order. The web reader extracts
                # this exact verified image, never an arbitrary source region.
                if planned.break_y:
                    require(
                        area.y1 <= planned.break_y
                        if anchors[bid] == planned.origin
                        else area.y0 >= planned.break_y,
                        f"第 {page_no} 页原图来源异常。",
                    )
                crop_areas[str(page_no)].append(
                    {
                        "id": bid,
                        "kind": kind,
                        "box": list(area),
                        "pixels": [info["width"], info["height"]],
                        "digest": digest,
                    }
                )
                if kind == "formula" or bid in planned.flows:
                    # The fitted PDF box loses precision on shallow crops. Keep
                    # the original raster scale for independent reconstruction.
                    crop_areas[str(page_no)][-1]["scale"] = scale
                    if bid in planned.flows:
                        crop_areas[str(page_no)][-1]["flow"] = planned.flows[bid]
                if kind == "figure" and bid in indexed:
                    crop_areas[str(page_no)][-1]["search_words"] = indexed[bid][1]
                if kind == "table_detail":
                    crop_areas[str(page_no)][-1]["detail"] = planned.table_detail
                crops += 1
                rectangles.append(area)
                metric = planned.legibility.get(len(crop_areas[str(page_no)]) - 1, {})
                enlarged = metric.get("enlarged", metric)
                if (
                    enlarged.get("chars")
                    and enlarged["below_10"] * 3 >= enlarged["chars"]
                    and not metric.get("inline_table")
                ):
                    warnings["fine_type"].append(page_no)
                if scale < 0.72:
                    warnings["small"].append(page_no)
                if kind in ("paragraph", "glyph_line"):
                    warnings["glyph"].append(page_no)
            visible_lines = [
                line
                for block in layer.extractDICT()["blocks"]
                for line in block.get("lines", [])
                if 34 < line["bbox"][1] < 496
                and not any(
                    pdf.Rect(line["bbox"]) in area + (-0.5, -2, 0.5, 2)
                    and all(
                        span.get("char_flags", 0) & 24 == 0 for span in line["spans"]
                    )
                    for area, _ in indexed.values()
                )
            ]
            boxes = rectangles + list(
                text_boxes(visible_lines, paired_origins(planned.scripts))
            )
            for x, y in pairwise(sorted(boxes, key=lambda r: r.y0)):
                if (x & y).height > 0.45 * min(x.height, y.height) and (
                    x & y
                ).width > 5:
                    warnings["overlap"].append(page_no)
        toc = d.get_toc()
        if trace and report.get("bookmarks"):
            destinations = {
                (level, title, source)
                for level, title, dest in toc
                if 1 <= dest <= len(origins)
                for source in trace[dest - 1].sources
            }
            mapped_bookmarks = sum(
                (item["level"], item["title"], item["page"]) in destinations
                for item in report["bookmarks"]
            )
            if mapped_bookmarks != len(report["bookmarks"]):
                issue(report, "outline", "部分书签目标未映射到对应原页。", edition=name)
        require(all(1 <= t[2] <= len(d) for t in toc), "书签目标无效。")
    # The concise edition has no inserted study notes. Recheck the surviving
    # basis here, after optional proof folding and page layout have finished.
    if name == "concise" and trace:
        removed = report.get("study", {}).get("removed", [])
        totals = Counter((row["page"], compact(row["text"])) for row in removed)
        for row in removed:
            for link in row.get("support", ()):
                require(
                    compact(link["text"]) in body_text[link["page"]],
                    "精简版成品无法检索删句依据。",
                )
            if "occurrences" in row:
                page, phrase = row["page"], compact(row["text"])
                require(
                    body_text[page].count(phrase)
                    == row["occurrences"] - totals[page, phrase]
                    > 0,
                    "精简版重复原句保留数量异常。",
                )
    searchable = None
    if trace and not (name == "reading" and report.get("rewritten")):
        evidence = report.get("study", {}).get("evidence", [])
        missing = [
            e["page"]
            for e in evidence
            if compact(e["text"]) not in body_text[e["page"]]
        ]
        searchable = len(evidence) - len(missing)
        if missing:
            issue(
                report,
                "evidence_image",
                "部分引用在输出正文文字层无法检索，请对照原页检查截图。",
                missing,
            )
    for code, pages in warnings.items():
        issue(
            report,
            code,
            {
                "blank": "疑似空白页，请对照原文。",
                "small": "宽图或公式缩放较多，建议放大核对。",
                "fine_type": "按 390 像素屏宽估算，部分图文仍有较多小字。请手动缩放并对照原页。",
                "glyph": "缺少可排版字形，保留了原文截图。",
                "overlap": "文字或图形区域疑似重叠，请核对。",
            }[code],
            pages,
            name,
        )
    if name == "reading":
        locations = {}
        for n, pg in enumerate(trace, 1):
            for bid in pg.ids:
                locations.setdefault(bid, n)
        for row in report.get("study", {}).get("terms", []):
            row["note_page"] = locations[row["id"] + ".words"]
            row["reading_page"] = locations.get(row["id"], starts[row["page"]] + 1)
        for field in ("removed", "evidence", "suggestions"):
            for row in report.get("study", {}).get(field, []):
                row["reading_page"] = locations.get(row["id"].rsplit(":", 1)[0])
                for link in row.get("support", ()):
                    link["reading_page"] = locations.get(link["id"].rsplit(":", 1)[0])
        if lead := report.get("study", {}).get("paper_guide"):
            lead["reading_page"] = locations[lead["block"] + ".overview"]
        for chapter in report.get("study", {}).get("chapters", []):
            chapter["reading_page"] = locations.get(chapter["block"])
    report["outputs"][name] = {
        "running_headers": {
            str(n): {
                "source": anchors[pg.header[0]],
                "text": pg.header[1],
                "region": pg.header[2],
            }
            for n, pg in enumerate(trace, 1)
            if pg.header
        },
        "journal_pages": {
            str(n): {"source": pg.origin, "text": pg.journal_page}
            for n, pg in enumerate(trace, 1)
            if pg.journal_page
        },
        "contents_areas": contents_areas,
        "contents_links": sum(len(rows) for rows in contents_areas.values()),
        "citation_links": sum(len(pg.citations) for pg in trace),
        "citation_areas": {
            str(n): [[src, box.y0, box.y1] for _, src, box in pg.citations]
            for n, pg in enumerate(trace, 1)
            if pg.citations
        },
        "outline": [{"level": l, "title": t, "page": dest} for l, t, dest in toc],
        "detail_pages": {str(group[0]["page"]): group for group in sheets},
        "type_size_390": {
            str(n): p.legibility for n, p in enumerate(trace, 1) if p.legibility
        },
        "pages": count,
        "origins": origins,
        "continuations": continuations,
        "appendix": appendix,
        "links": links,
        "verified_crops": crops,
        "verified_scripts": sum(len(pg.scripts) for pg in trace),
        "verified_script_pairs": sum(len(paired_origins(pg.scripts)) for pg in trace),
        "script_runs": {
            str(n): [
                [run.marker, round(run.x, 3), round(run.baseline, 3), run.size]
                for run in pg.scripts
            ]
            for n, pg in enumerate(trace, 1)
            if pg.scripts
        },
        "crop_areas": dict(crop_areas),
        "mapped_bookmarks": mapped_bookmarks,
        "searchable_evidence": searchable,
        "bytes": len(artifact.data),
        "sha256": hashlib.sha256(artifact.data).hexdigest(),
    }


def verify_files(report, source, outputs):
    """Compare delivered bytes against a trusted report, never follow paths inside it."""

    def sha(path):
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    require(
        isinstance(report, dict) and report.get("schema") == 1, "质量报告版本无效。"
    )
    require(sha(source) == report.get("source_sha256"), "原文件与质量报告不一致。")
    rows = report.get("outputs")
    require(
        isinstance(rows, dict) and rows.keys() == outputs.keys(),
        "提供的版本与报告中的文件清单不符。",
    )
    for name, path in outputs.items():
        row = rows[name]
        require(
            isinstance(row, dict) and sha(path) == row.get("sha256"),
            f"{name} 文件与质量报告不一致。",
        )

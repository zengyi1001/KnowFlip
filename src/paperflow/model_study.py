"""Optional, evidence-bound study enrichment. Never changes source paragraphs."""

import json
import re
import socket
import time
from collections import defaultdict
from dataclasses import replace
from http.client import HTTPConnection, HTTPException

from . import Block
from .cards import fit
from .chapter_context import MAX_BYTES, attach_paper_guide, batches, inputs, size
from .study import Card, printable, split, vocabulary_text

MAX_BATCHES = 4
MODEL_BUDGET = 210
CALL_BUDGET = 98


class ModelFailure(OSError):
    pass


class LocalConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.host)


def dsh_client(path, key, *, cache_only=False):
    def send(batch, timeout):
        # Only the private host bridge knows the model route and credentials.
        conn = LocalConnection(path, timeout=timeout)
        try:
            payload = {"key": key, "batch": batch}
            if cache_only:
                payload["cacheOnly"] = True
            body = json.dumps(payload, ensure_ascii=False).encode()
            conn.request("POST", "/", body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status != 200:
                    code = json.loads(response.read(256) or b"{}").get("failure")
                    raise ModelFailure(
                        code
                        if code
                        in (
                            "length",
                            "empty",
                            "format",
                            "provider",
                            "unavailable",
                            "timeout",
                            "changed",
                            "expired",
                            "budget",
                        )
                        else "provider"
                    )
                return json.loads(response.read(131072))
        finally:
            conn.close()

    return send


def rows(value, allowed):
    seen = set()
    if isinstance(value, list):
        for item in value:
            index = item.get("id") if isinstance(item, dict) else None
            if type(index) is int and index in allowed and index not in seen:
                seen.add(index)
                yield index, item


def chinese(text, limit, source):
    if (
        not isinstance(text, str)
        or not 1 <= len(text) <= limit
        or not text.isprintable()
        or not re.search("[一-鿿]", text)
        or re.search(r"https?://|[<>`]|^[=+@-]", text)
        or not printable(text)
    ):
        return False
    # Reject invented quantities even if the reply looks plausible.
    numbers = r"[-+]?\d+(?:\.\d+)?%?"
    return set(re.findall(numbers, text)) <= set(re.findall(numbers, source))


# Local checks catch common overgeneralisations. They cannot establish
# semantic entailment, so keep the underlying quotes visible in all cases.
SCOPE_MARKERS = (
    (
        (
            r"(?<!组成)部分(?!内容|介绍|讨论|构成)|有些|某些|"
            r"\b(?:some of the|a subset of|a fraction of|partially)\b"
        ),
        r"部分|有些|有的|某些|一些|少数|一批|子集|比例|一小群",
    ),
    (
        r"仅限于?|仅在|仅对|只适用于?|\b(?:limited to|only when|only for|only in)\b",
        r"仅|只|限于|局限|限定|才|限在",
    ),
    (
        r"不适用|无法推广|未能|无显著|未见显著|\b(?:did not|cannot|does not apply|not significant)\b",
        r"不|未|无|没有|难以|失败|并非",
    ),
)


def supported_summary(summary, source, limit=160):
    if not chinese(summary, limit, source):
        return False
    return all(
        not re.search(original, source, re.IGNORECASE) or re.search(qualifier, summary)
        for original, qualifier in SCOPE_MARKERS
    )


def references(value, refs, limit):
    if not isinstance(value, dict):
        return None
    ids = value.get("sources")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= limit
        or not all(type(i) is int and i in refs for i in ids)
        or len(set(ids)) != len(ids)
    ):
        return None
    return [refs[i] for i in ids]


def chinese_prose(text, limit, source):
    """Require Chinese explanations while allowing terms such as BERT or Top-K."""
    if not chinese(text, limit, source):
        return False
    han = len(re.findall("[一-鿿]", text))
    foreign = re.findall(r"[^\W\d_一-鿿]+", text)
    return (
        han >= 4
        and han >= 2 * len(foreign)
        and not re.search(r"(?:[A-Za-z]+[ ]+){4}[A-Za-z]+", text)
        and not re.search(r"[ぁ-ヿ가-힣]", text)
    )


def copied(text, refs):
    """Reject a verbatim sentence even if punctuation or its citation changes."""

    def normalize(value):
        return re.sub(r"[\W_]", "", value).casefold()

    originals = {normalize(s.text) for s in refs.values()}
    return any(normalize(sentence) in originals for sentence in split(text))


def metric_evidence(text, cited, refs):
    """Link an uncited metric identifier only to a unique same-section match.

    Keep ordinary quantities tied to the original citations. In particular,
    finding a metric name must never license an unrelated number in its row.
    """
    pattern = r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*@\d+(?![A-Za-z0-9_])"
    source = " ".join(s.text for s in cited)
    names = set(re.findall(pattern, source))
    for name in dict.fromkeys(re.findall(pattern, text)):
        if name in names:
            continue
        matches = [s for s in refs.values() if name in re.findall(pattern, s.text)]
        if len(matches) != 1 or len(cited) >= 8:
            return None
        if matches[0] not in cited:
            cited.append(matches[0])
        source += " " + name
    return source


def guide_for(value, refs):
    """Keep the first sentence and the author's position in one paragraph."""
    cited = references(value, refs, 8)
    if not cited:
        return None
    topic, claim = value.get("topic"), value.get("claim")
    if not isinstance(topic, str) or not isinstance(claim, str):
        return None
    source = metric_evidence(topic + " " + claim, cited, refs)
    if not source:
        return None
    if not chinese_prose(topic, 80, source) or not chinese_prose(claim, 130, source):
        return None
    if len(topic) < 7 or len(claim) < 10 or topic == claim:
        return None
    guide = (
        topic.rstrip("。！？?!")
        + ("？" if topic.endswith(("?", "？")) else "。")
        + claim.rstrip("。")
        + "。"
    )
    if (
        not supported_summary(guide, source)
        or re.search(r"___|未(?:提及|述|说明)|未提供|^主题[：:]|观点[：:]", guide)
        or guide in source
        or copied(guide, refs)
    ):
        return None
    return guide, cited


def overview_evidence(text, cited, refs):
    """Resolve a missing acronym citation without granting its embedded digits.

    Require one exact parenthesized definition in the verified input. Do not
    infer either the abstract or the body citation from a definition alone.
    """
    pattern = r"(?<![A-Za-z0-9_])[A-Za-z]+\d+[A-Za-z]+(?![A-Za-z0-9_])"
    source = " ".join(s.text for s in cited)
    known = set(re.findall(pattern, source))
    for name in dict.fromkeys(re.findall(pattern, text)):
        if name in known:
            continue
        definition = rf"(?:\(\s*{name}\s*\)|（\s*{name}\s*）)"
        matches = [s for s in refs.values() if re.search(definition, s.text)]
        if not matches:
            return None
        if len(matches) > 1:
            # An abstract and the body can both introduce the same expansion.
            # Never choose between different meanings of a short name.
            pattern_prefix = r"\b([A-Za-z]+(?:[- ]+[A-Za-z]+){2})\s*"
            expansions = [
                re.search(pattern_prefix + definition, s.text) for s in matches
            ]
            if not all(expansions) or len({m[1].lower() for m in expansions}) != 1:
                return None
        if matches[0] not in cited:
            if len(cited) >= 8:
                return None
            cited.append(matches[0])
    # Validate ordinary quantities against the original citations only.
    return re.sub(pattern, "ID", text), re.sub(pattern, "ID", source)


def paper_guide_for(value, refs, abstract_blocks):
    cited = references(value, refs, 8)
    if not cited:
        return None
    abstract = [s for s in cited if s.block in abstract_blocks]
    body = [s for s in cited if s.block not in abstract_blocks]
    if not abstract or not body:
        return None
    text = value.get("text")
    if not isinstance(text, str):
        return None
    text = re.sub(r"\s+", " ", text).strip()
    if not 120 <= len(text) <= 400 or not printable(text):
        return None
    evidence = overview_evidence(text, cited, refs)
    if not evidence:
        return None
    prose, source = evidence
    if (
        not chinese_prose(prose, 400, source)
        or not supported_summary(prose, source, 400)
        or copied(text, refs)
        or re.search(r"___|^全文导读|^摘要[：:]", text)
    ):
        return None
    return text, sorted(cited, key=lambda s: s.block not in abstract_blocks)


def card_for(title, refs, choice):
    cited = references(choice, refs, 3)
    if not cited:
        return None
    sentence = cited[0]
    source = " ".join(s.text for s in cited)
    question, answer = choice.get("question"), choice.get("answer")
    if (
        not chinese_prose(question, 64, source)
        or not chinese_prose(answer, 90, source)
        or not question.endswith(("？", "?"))
        or len(question) < 7
        or len(answer) < 10
        or answer in question
        or answer in source
        or copied(answer, refs)
        or re.search(r"__|填空|补全|上述|本章|下列|原文中|文中提到", question + answer)
        or not supported_summary(question + answer, source)
        or not fit(question, 19, 298)
        or not fit(answer, 17, 142, True)
        or not fit(sentence.text, 12, 140)
    ):
        return None
    return Card(title, question, answer, sentence, "dsh", tuple(cited[1:]))


def combine(parts, refs, request):
    """Synthesize only after every part returns a grounded note."""
    notes, sources = [], {}
    for part in parts:
        section = part["chapters"][0]
        index = section["id"]
        reply = request(part)
        if reply is None:
            return None
        item = dict(rows(reply.get("chapters"), {index})).get(index, {})
        allowed = {
            r["id"]: refs[index][r["id"]] for r in section["sentences"] if "id" in r
        }
        cited = references(item, allowed, 6)
        text = item.get("note")
        if not cited or not chinese_prose(text, 380, " ".join(s.text for s in cited)):
            return None
        notes.append({"text": text, "sources": item["sources"]})
        for key in item["sources"]:
            sources[key] = allowed[key]
    final = {k: v for k, v in section.items() if k not in ("part", "total")}
    final.update(
        notes=notes,
        sentences=[{"id": k, "text": s.text} for k, s in sorted(sources.items())],
    )
    refs[index] = sources
    return {**parts[0], "chapters": [final]}


def enrich(original, edition, plan, options, send, supported):
    blocks = {block.id: block for block in original.blocks}
    terms = []
    for index, term in enumerate(plan.terms):
        if term["source"] == "custom":
            continue
        text = blocks[term["id"]].text
        start = text.index(term["word"])
        terms.append(
            {
                "id": index,
                "word": term["word"],
                "context": text[max(0, start - 90) : start + len(term["word"]) + 90],
            }
        )

    context, chapters, refs = inputs(original, plan, options, supported)
    stats = {
        "terms": 0,
        "summaries": 0,
        "cards": 0,
        "batches": 0,
        "partial": False,
        "chapters": len(plan.chapters),
        "card_chapters": 0,
        "failures": [],
        "requested": [
            k for k in ("summaries", "flashcards", "vocabulary") if getattr(options, k)
        ],
    }
    replacements, answers, questions, guides = {}, set(), set(), {}
    deadline = time.monotonic() + MODEL_BUDGET

    def failed(reason):
        if reason not in stats["failures"]:
            stats["failures"].append(reason)

    def request(batch):
        remaining = deadline - time.monotonic()
        if remaining < 5 or stats["batches"] >= MAX_BATCHES or size(batch) > MAX_BYTES:
            failed("budget")
            return None
        stats["batches"] += 1
        try:
            reply = send(batch, min(CALL_BUDGET, remaining))
            if isinstance(reply, dict):
                return reply
            failed("format")
        except ModelFailure as exc:
            failed(str(exc))
        except TimeoutError:
            failed("timeout")
        except (OSError, HTTPException):
            failed("provider")
        except (ValueError, RecursionError):
            failed("format")
        return None

    calls, vocabulary = [], []
    for batch in batches(context, chapters, terms):
        if isinstance(batch, dict) and set(batch) == {"terms"}:
            vocabulary.append(batch)
        else:
            calls.append(batch)
    paper_refs = {}

    def record_overview(reply):
        overview = paper_guide_for(
            reply.get("paper_guide"), paper_refs, plan.abstract_blocks
        )
        if overview:
            text, cited = overview
            start = plan.abstract_blocks[0]
            plan.paper_guide = {
                "title": "全文导读",
                "block": start.id + ".paper",
                "page": start.anchor.page,
                "ai_summary": text,
                "summary_ids": [s.uid for s in cited],
            }
            plan.summaries.extend(cited)
            stats["paper_guide"] = "ready"

    retry_overview = None
    if options.summaries and plan.abstract_blocks:
        # Keep simple papers single-call. Isolate a crowded overview from the
        # chapter/card/term reply when it fits within the four-call budget.
        cost = sum(len(c) + 1 if isinstance(c, list) else 1 for c in calls)
        crowded = any(isinstance(c, list) or size(c) > 16000 for c in calls)
        if not crowded or cost >= MAX_BATCHES:
            paper_refs = attach_paper_guide(calls[:MAX_BATCHES], plan, refs, supported)
        if not paper_refs:
            paper_refs = attach_paper_guide(
                calls, plan, refs, supported, independent=True
            )
        stats["paper_guide"] = "missing" if paper_refs else "insufficient"
    # Chapter work takes priority over overflow vocabulary. When the overview
    # takes its own slot, combine pairs of term-only batches within the same
    # byte ceiling to retain vocabulary coverage.
    if calls and isinstance(calls[0], dict) and set(calls[0]) == {"paper_guide"}:
        packed = []
        for index, batch in enumerate(vocabulary):
            if index % 2:
                pair = {"terms": packed[-1]["terms"] + batch["terms"]}
                if size(pair) <= MAX_BYTES:
                    packed[-1] = pair
                    continue
            packed.append(batch)
        vocabulary = packed

    def repair_overview():
        # Retry just the overview once, without replaying other learning tasks.
        if (
            retry_overview
            and stats["batches"] < MAX_BATCHES
            and deadline - time.monotonic() >= 5
            and not any(
                k in stats["failures"]
                for k in (
                    "changed",
                    "expired",
                    "provider",
                    "budget",
                    "unavailable",
                    "timeout",
                )
            )
        ):
            stats["paper_guide_retry"] = True
            reply = request({"paper_guide": retry_overview, "retry_guide": True})
            if reply:
                record_overview(reply)

    # The separator leaves the remaining calls for term definitions.
    for batch in [*calls, None, *vocabulary]:
        if batch is None:
            repair_overview()
            continue
        if stats["batches"] >= MAX_BATCHES:
            failed("budget")
            break
        if isinstance(batch, list):
            if len(batch) + 1 > MAX_BATCHES - stats["batches"]:
                failed("budget")
                continue
            batch = combine(batch, refs, request)
            if not batch:
                continue
        reply = request(batch)
        if reply is None:
            if "paper_guide" in batch and any(
                code in stats["failures"] for code in ("format", "length", "empty")
            ):
                retry_overview = batch["paper_guide"]
            if any(
                k in stats["failures"] for k in ("length", "format", "empty", "timeout")
            ) and not any(
                k in stats["failures"]
                for k in ("provider", "changed", "unavailable", "budget")
            ):
                continue
            break
        if "paper_guide" in batch:
            record_overview(reply)
            if not plan.paper_guide:
                retry_overview = batch["paper_guide"]
        batch_terms = batch.get("terms", [])
        batch_chapters = batch.get("chapters", [])
        allowed = {t["id"]: t for t in batch_terms}
        for i, item in rows(reply.get("terms"), allowed):
            meaning = item.get("meaning")
            if chinese(meaning, 32, allowed[i]["context"]):
                plan.terms[i].update(meaning=meaning, source="dsh")
                stats["terms"] += 1
        targets = {c["id"]: c for c in batch_chapters}
        for i, item in rows(reply.get("chapters"), targets):
            chapter = plan.chapters[i]
            guide = (
                guide_for(item.get("guide"), refs[i]) if targets[i]["summary"] else None
            )
            if guide:
                text, cited = guide
                chapter["ai_summary"] = text
                base = chapter["block"]
                first = blocks[base]
                evidence = cited[0].block
                guides[base] = (
                    Block(
                        base + ".overview",
                        "overview",
                        "章节导读  ·  AI",
                        first.source_ids,
                        first.anchor,
                    ),
                    Block(
                        base + ".summary0",
                        "summary",
                        text,
                        evidence.source_ids,
                        evidence.anchor,
                    ),
                )
                plan.summaries.extend(cited)
                chapter["summary_ids"] = [s.uid for s in cited]
                stats["summaries"] += 1
            if not options.flashcards:
                continue
            generated = []
            choices = item.get("cards")
            if not isinstance(choices, list):
                continue
            for choice in choices[:3]:
                card = card_for(chapter["title"], refs[i], choice)
                if (
                    card
                    and card.answer.casefold() not in answers
                    and card.question.casefold() not in questions
                ):
                    questions.add(card.question.casefold())
                    answers.add(card.answer.casefold())
                    generated.append(card)
                if len(generated) == 3:
                    break
            if generated:
                chapter["ai_cards"] = len(generated)
                stats["cards"] += len(generated)
                plan.cards.extend(generated)
                stats["card_chapters"] += 1

    stats["partial"] = (
        stats.get("paper_guide") in ("missing", "insufficient")
        or stats["terms"] < len(terms)
        or (options.summaries and stats["summaries"] < max(1, len(plan.chapters)))
        or (options.flashcards and stats["card_chapters"] < max(1, len(plan.chapters)))
    )
    if stats["partial"] and not stats["failures"]:
        failed("validation" if stats["batches"] else "no_text")
    grouped = defaultdict(list)
    for term in plan.terms:
        grouped[term["id"]].append(term)
    for uid, notes in grouped.items():
        replacements[uid + ".words"] = vocabulary_text(notes)

    rendered = []
    for b in edition.blocks:
        if plan.paper_guide and b.id == plan.abstract_blocks[0].id:
            entry = plan.paper_guide
            first = next(
                s.block for s in paper_refs.values() if s.uid == entry["summary_ids"][0]
            )
            rendered.extend(
                (
                    Block(
                        entry["block"] + ".overview",
                        "overview",
                        "全文导读  ·  AI",
                        b.source_ids,
                        b.anchor,
                    ),
                    Block(
                        entry["block"] + ".summary0",
                        "summary",
                        entry["ai_summary"],
                        first.source_ids,
                        first.anchor,
                    ),
                )
            )
        notes = guides.get(b.id, ())
        if b.kind != "heading":
            rendered.extend(notes)
        rendered.append(
            replace(b, text=replacements[b.id]) if b.id in replacements else b
        )
        if b.kind == "heading":
            rendered.extend(notes)
    return replace(edition, blocks=tuple(rendered)), stats

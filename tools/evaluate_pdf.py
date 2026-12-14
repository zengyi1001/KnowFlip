"""Independent Poppler audit for a ReadPetal conversion, without the production parser."""

import argparse
import hashlib
import json
import re
import struct
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path


def pages(path, *flags, source_warnings=None):
    out = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", "-raw", *map(str, flags), path.resolve(), "-"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    if out.stderr:
        # Leave strict scoring in force even when Poppler recovered the source
        # index. Retain diagnostic measurements for this particular warning only.
        error = out.stderr.decode("utf-8", errors="replace")
        if source_warnings is None or not re.fullmatch(
            r"Internal Error: xref num [0-9]+ not found but needed, try to reconstruct\r?\n?",
            error,
        ):
            raise ValueError(error[:500])
        source_warnings.append(error.strip())
    return out.stdout.decode("utf-8").removesuffix("\f").split("\f")


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\s\u2060\u00ad]", "", text)


def source_body(file, info, output):
    """Re-read both physical regions and require a lossless split in paint order."""
    origins = info["origins"]
    breaks = info.get("continuations", {})
    if not set(breaks) <= {str(n) for n in range(1, len(origins) + 1)}:
        raise ValueError("Unknown page in continuation map")
    body = defaultdict(str)
    for n, (source, text) in enumerate(
        zip(origins, output[: len(origins)], strict=True), 1
    ):
        if str(n) not in breaks:
            body[source] += normalize(text)
            continue
        row = breaks[str(n)]
        y = row["y"]
        if row["page"] != source + 1 or type(y) is not int or not 45 < y < 493:
            raise ValueError(f"Invalid continuation on page {n}")

        def region(top, bottom, n=n):
            (part,) = pages(
                file,
                "-f",
                n,
                "-l",
                n,
                "-x",
                0,
                "-y",
                top,
                "-W",
                320,
                "-H",
                bottom - top,
            )
            return normalize(part)

        upper, lower = region(34, y), region(y, 494)
        if (
            len(upper) != row["upper_chars"]
            or not lower
            or upper + lower != normalize(text)
        ):
            raise ValueError(f"Missing or duplicated text at page break {n}")
        body[source] += upper
        body[source + 1] += lower
    return body


def source_text(text):
    return normalize(re.sub(r"[_^]\(((?:[^()]|\([^()]+\))+)\)", r"\1", text))


# Keep this independent of the production reflow and trace implementation.
WORD_BREAK = re.compile(r"(?<=[a-z])-[ \t]*\r?\n[ \t]*(?=[a-z])")


def traced_match(row, page):
    """Require Poppler to see the physical breaks at the quoted positions."""
    text = source_text(row["text"])
    if not text:
        return False
    if "line_break_trace" not in row:
        return text in normalize(page)
    trace = row["line_break_trace"]
    if not isinstance(trace, dict):
        return False
    quote, joins = trace.get("quote"), trace.get("joins")
    if (
        not isinstance(quote, str)
        or not isinstance(joins, list)
        or not joins
        or not all(type(i) is int for i in joins)
        or sorted(set(joins)) != joins
        or not set(joins) <= {m.start() for m in WORD_BREAK.finditer(quote)}
        or "\0" in quote
        or "\0" in page
    ):
        return False
    # Mark all physical breaks before normalization. An in-line hyphen must
    # never be accepted as a line break, even in an otherwise exact quote.
    marked = WORD_BREAK.sub("\0", quote)
    if source_text(marked) not in normalize(WORD_BREAK.sub("\0", page)):
        return False
    omitted = set(joins)
    return (
        source_text("".join(c for i, c in enumerate(quote) if i not in omitted)) == text
    )


def verify_hash(path, digest):
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
            raise ValueError(f"Hash mismatch for {path.name}")


def image_checks(file, info):
    """Read embedded image dimensions and visible placement with Poppler."""
    expected = info["crop_areas"]
    count = len(info["origins"])
    # pdftohtml writes image files even with -stdout. Keep the entire run
    # inside a private temporary directory, excluding the original appendix.
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(
            [
                "pdftohtml",
                "-q",
                "-xml",
                "-zoom",
                "2",
                "-l",
                str(count),
                file.resolve(),
                "audit.xml",
            ],
            cwd=folder,
            check=True,
            capture_output=True,
            timeout=120,
        )
        root = ET.parse(Path(folder) / "audit.xml")
        pages = {
            int(p.attrib["number"]): p.findall("image") for p in root.findall("page")
        }
        actual = sum(map(len, pages.values()))
        yield (
            "inventory",
            (
                set(pages) == set(range(1, count + 1))
                and set(expected) <= set(map(str, pages))
                and sum(map(len, expected.values())) == actual == info["verified_crops"]
            ),
        )
        for number, images in pages.items():
            rows = expected.get(str(number), [])
            if len(rows) != len(images):
                yield str(number), False
                continue
            for i, (row, image) in enumerate(zip(rows, images, strict=True), 1):
                key = f"{number}/{i}"
                attr = image.attrib
                name = Path(attr["src"]).name
                with (Path(folder) / name).open("rb") as handle:
                    header = handle.read(24)
                x, y, right, bottom = row["box"]
                # Poppler rounds each XML coordinate to a whole rendered pixel.
                yield (
                    key,
                    (
                        header.startswith(b"\x89PNG\r\n\x1a\n")
                        and len(header) == 24
                        and list(struct.unpack(">II", header[16:])) == row["pixels"]
                        and all(
                            abs(float(attr[field]) / 2 - value) <= 0.55
                            for field, value in zip(
                                ("left", "top", "width", "height"),
                                (x, y, right - x, bottom - y),
                                strict=True,
                            )
                        )
                    ),
                )


def script_checks(file, info, output):
    """Poppler exposes copy text via pdftotext and painted glyphs via pdftohtml."""
    expected = info["script_runs"]
    count = len(info["origins"])
    result = subprocess.run(
        [
            "pdftohtml",
            "-q",
            "-xml",
            "-nomerge",
            "-i",
            "-stdout",
            "-zoom",
            "2",
            "-l",
            str(count),
            file.resolve(),
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    document = ET.fromstring(result.stdout)
    pages = {p.get("number"): p for p in document.findall("page")}
    sizes = {f.get("id"): float(f.get("size")) / 2 for f in document.iter("fontspec")}
    # Two marks on the same letter must share an origin. Check both the
    # count and contiguous copy syntax in addition to the individual glyphs.
    pairs = {
        (number, i)
        for number, rows in expected.items()
        for i, (high, low) in enumerate(pairwise(rows), 1)
        if high[0].startswith("^") and low[0].startswith("_") and high[1:] == low[1:]
    }
    yield (
        "inventory",
        (
            len(pairs) == info.get("verified_script_pairs", 0)
            and set(expected) <= set(pages)
            and sum(map(len, expected.values())) == info["verified_scripts"]
        ),
    )
    for number, rows in expected.items():
        if number not in pages:
            continue
        copy = normalize(output[int(number) - 1])
        offset = 0
        drawn = pages[number].findall("text")
        used = set()
        for index, (marker, x, baseline, size) in enumerate(rows, 1):
            token = normalize(marker)
            start = copy.find(token, offset)
            attached = (number, index - 1) not in pairs or start == offset
            if start >= 0:
                offset = start + len(token)
            # Compare the ink box centre to the base's baseline. Font ascenders
            # differ across Latin, Greek and CJK, so allow for metric variation.
            payload = normalize(marker[2:-1])
            visible = ""
            for i, span in enumerate(drawn):
                if i in used or abs(float(span.get("left")) / 2 - x) > 0.55:
                    continue
                center = (float(span.get("top")) + float(span.get("height")) / 2) / 2
                relative = (center - baseline) / size
                raised = -0.95 < relative < -0.35
                lowered = -0.23 < relative < 0.23
                if abs(sizes[span.get("font")] / size - 0.72) > 0.06 or not (
                    raised if marker[0] == "^" else lowered
                ):
                    continue
                text = normalize("".join(span.itertext()))
                if not text or not payload.startswith(visible + text):
                    continue
                visible += text
                used.add(i)
                if visible == payload:
                    break
                x = (float(span.get("left")) + float(span.get("width"))) / 2
            yield f"{number}/{index}", start >= 0 and attached and visible == payload


def source_script_line(spans, text):
    """Recover numeric script directions from adjacent source ink boxes only."""
    flat = "".join(normalize("".join(span.itertext())) for span in spans)
    if not text or flat.count(text) != 1 or source_text(text) != text:
        return None
    start = flat.index(text)
    end = start + len(text)
    pos = 0
    changes = []
    previous = None
    for span in spans:
        value = normalize("".join(span.itertext()))
        if not value:
            continue
        left, top, width, height = (
            float(span.get(key)) for key in ("left", "top", "width", "height")
        )
        center = top + height / 2
        if (
            previous
            and start < pos
            and pos + len(value) <= end
            and re.fullmatch(r"[+−-]?[0-9]{1,4}", value)
        ):
            right, base, size = previous
            # Decline remote fragments, normal digits and uncertain baselines.
            if (
                size > 0
                and 0.5 <= height / size <= 0.82
                and -0.12 <= (left - right) / size <= 0.50
            ):
                dy = (center - base) / size
                if 0.15 <= abs(dy) <= 0.70:
                    changes.append((pos - start, value, "^" if dy < 0 else "_"))
        previous = left + width, center, height
        pos += len(value)
        if pos >= end:
            break
    if not changes:
        return None
    for index, value, direction in reversed(changes):
        text = text[:index] + direction + "(" + value + ")" + text[index + len(value) :]
    return text


def script_diagnostics(source, decisions, bodies, report, checks, cuts):
    """Explain strict mismatches separately. Never upgrade the strict score."""
    keep = checks["label_keep"]
    failed = set(keep["failed"])
    verified = []
    cache = {}
    for (page, text), (idx, action) in decisions.items():
        if (
            action != "keep"
            or idx not in failed
            or idx in checks["label_source_unique"]["failed"]
            or any((p == page and source_text(t) == text) for p, t in cuts)
            or any(
                name not in bodies
                or checks.get(name + "_scripts", {"failed": [True]})["failed"]
                for name in ("reading", "concise")
            )
        ):
            continue
        if page not in cache:
            result = subprocess.run(
                [
                    "pdftohtml",
                    "-xml",
                    "-i",
                    "-q",
                    "-nomerge",
                    "-f",
                    str(page),
                    "-l",
                    str(page),
                    "-zoom",
                    "2",
                    "-stdout",
                    source.resolve(),
                ],
                capture_output=True,
                check=True,
                timeout=120,
            )
            root = ET.fromstring(result.stdout)
            cache[page] = root.findall(f"./page[@number='{page}']/text")
        expected = source_script_line(cache[page], text)
        if not expected:
            continue
        for name in ("reading", "concise"):
            body = bodies[name].get(page, "")
            info = report["outputs"][name]
            markers = Counter(
                normalize(row[0])
                for key, rows in info["script_runs"].items()
                if info["origins"][int(key) - 1] == page
                for row in rows
            )
            if (
                body.count(expected) != 1
                or source_text(body).count(text) != 1
                or not Counter(re.findall(r"[_^]\([^()]+\)", expected)) <= markers
            ):
                break
        else:
            verified.append(idx)
    keep["verified_scripts"] = verified
    keep["needs_review"] = sorted(failed.difference(verified))


def contents_checks(file, info, raw, output):
    """Read actual link text and destinations with Poppler, independently of PyMuPDF."""
    areas = info["contents_areas"]
    origins = info["origins"]
    numbers = list(map(int, areas))
    if not numbers:
        return
    result = subprocess.run(
        [
            "pdftohtml",
            "-q",
            "-xml",
            "-i",
            "-stdout",
            "-zoom",
            "1",
            "-f",
            str(min(numbers)),
            "-l",
            str(max(numbers)),
            file.resolve(),
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    document = ET.fromstring(result.stdout)
    xml_pages = {int(page.attrib["number"]): page for page in document.findall("page")}
    for number in numbers:
        # Preserve row boundaries so a new section number cannot extend the printed page.
        if number not in xml_pages or not 1 <= number <= len(origins):
            yield f"{number}/page", False
            continue
        source_rows = [
            normalize(line) for line in raw[origins[number - 1] - 1].splitlines()
        ]
        for index, (target, top, bottom, title) in enumerate(areas[str(number)], 1):
            key = f"{number}/{index}"
            if not number < target <= len(origins):
                yield key, False
                continue
            parts = []
            for text in xml_pages[number].findall("text"):
                center = float(text.attrib["top"]) + float(text.attrib["height"]) / 2
                if top <= center < bottom:
                    for link in text.iter("a"):
                        parts.append(
                            (
                                link.attrib["href"].rsplit("#", 1)[-1],
                                "".join(link.itertext()),
                            )
                        )
            printed = str(origins[target - 1])
            title = normalize(title)
            source_row = (
                re.escape(source_text(title)) + r"[.·]{4,}" + printed + r"(?!\d)"
            )
            # Verify the full heading starts on the linked mobile page.
            landing = normalize(output[target - 1])
            following = (
                normalize(output[target])
                if target < len(origins) and origins[target] == origins[target - 1]
                else ""
            )
            start = (landing + following).find(title)
            yield (
                key,
                (
                    bool(parts)
                    and all(dest == str(target) for dest, _ in parts)
                    and normalize("".join(t for _, t in parts)) == title + printed
                    and any(re.search(source_row, line) for line in source_rows)
                    and 0 <= start < len(landing)
                ),
            )


def load_labels(labels, report):
    """Bind editorial judgments to the source, never to a generated block ID."""
    if (
        not isinstance(labels, dict)
        or labels.get("source_sha256") != report["source_sha256"]
    ):
        raise ValueError("Labels do not match this source PDF")
    if "concise" not in report["outputs"] or report.get("rewritten"):
        raise ValueError(
            "Labels require the original reading edition and a concise edition"
        )
    items = labels.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("Provide at least one labelled sentence")
    decisions = {}
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise TypeError(f"Invalid label at row {i}")
        page, text, action = item.get("page"), item.get("text"), item.get("action")
        if (
            type(page) is not int
            or not 1 <= page <= report["source_pages"]
            or not isinstance(text, str)
            or not normalize(text)
            or action not in ("cut", "keep")
        ):
            raise ValueError(f"Invalid label at row {i}")
        key = (page, normalize(text))
        if key in decisions:
            raise ValueError(f"Duplicate label at row {i}")
        decisions[key] = (i, action)
    return decisions


def reading_order_checks(order, body, raw):
    """Check a frozen sequence in the reflowed text, not screenshots or appendix."""
    for number, phrases in order.items():
        page = int(number)
        if not 1 <= page <= len(raw) or len(phrases) < 3:
            raise ValueError("Invalid source page or too few reading-order anchors")
        cursor = 0
        for i, phrase in enumerate(phrases, 1):
            key = f"{page}/{i}"
            needle = normalize(phrase)
            if not needle or raw[page - 1].count(needle) != 1:
                raise ValueError(f"Expected one source occurrence: {key}")
            position = body.get(page, "").find(needle, cursor)
            yield key, position >= 0 and body[page].count(needle) == 1
            if position >= 0:
                cursor = position + len(needle)


def order_contexts(text, prev, needle, following):
    start = text.index(prev) + len(prev)
    stop = text.index(following)
    if start >= stop or text[start:stop].count(needle) != 1:
        return []
    return [
        (
            m.start() >= start,
            m.end() <= stop,
            text[max(0, m.start() - 12) : m.end() + 12],
        )
        for m in re.finditer(re.escape(needle), text)
    ]


def order_diagnostics(order, body, source_pages, result):
    """Explain repeats caused by physical line breaks. Keep strict scores intact."""
    failed = set(result["failed"])
    verified = []
    for number, phrases in order.items():
        page = int(number)
        if not any(key.startswith(f"{page}/") for key in failed):
            continue
        source = normalize(WORD_BREAK.sub("", source_pages[page - 1]))
        delivered = source_text(body.get(page, ""))
        anchors = list(map(normalize, phrases))
        for i, needle in enumerate(anchors):
            key = f"{page}/{i + 1}"
            if key not in failed or not 0 < i < len(anchors) - 1:
                continue
            prev, following = anchors[i - 1], anchors[i + 1]
            if any(
                t.count(a) != 1 for t in (source, delivered) for a in (prev, following)
            ):
                continue

            # The extra occurrence must have a distinct, matching context.
            # Require one occurrence between both neighboring anchors on both
            # pages. A duplicate row, deleted line or swapped excerpt must fail.
            expected = order_contexts(source, prev, needle, following)
            if (
                len(expected) >= 2
                and len({row[2] for row in expected}) == len(expected)
                and order_contexts(delivered, prev, needle, following) == expected
            ):
                verified.append(key)
    result["verified_line_breaks"] = verified
    result["needs_review"] = sorted(failed.difference(verified))


def cut_matches(name, text, row, cuts):
    phrase = normalize(row["text"])
    if "occurrences" not in row:
        return (phrase in text) == (name == "reading")
    total = row["occurrences"]
    removed = cuts[row["page"], phrase]
    return total > removed > 0 and text.count(phrase) == (
        total if name == "reading" else total - removed
    )


def vocabulary_checks(terms, body, output):
    """Read each annotation at its placement, then exclude it from body evidence."""
    groups = defaultdict(list)
    for term in terms:
        groups[term["id"]].append(term)
    for uid, rows in groups.items():
        first = rows[0]
        page = first["page"]
        display = first.get("display_page", page)
        note_page = first.get("note_page")
        prefix = "生词·" + (f"原文第{page}页·" if page != display else "")
        text = prefix + "/".join(
            normalize(
                t["word"]
                + t["meaning"]
                + ("（AI）" if t.get("source") == "dsh" else "")
            )
            for t in rows
        )
        valid = (
            display in (page, page + 1)
            and all(
                row["page"] == page
                and row.get("display_page", page) == display
                and row.get("note_page") == note_page
                for row in rows
            )
            and body.get(display, "").count(text) == 1
            and (
                note_page is None
                or (
                    1 <= note_page <= len(output)
                    and prefix + normalize(first["word"])
                    in normalize(output[note_page - 1])
                )
            )
        )
        if valid:
            body[display] = body[display].replace(text, "", 1)
        yield uid, valid


def searchability(raw, body):
    """Exact page-local text retrieval, not a pass rate for visual fidelity."""
    size = 40

    def windows(text):
        return {text[i : i + size] for i in range(len(text) - size + 1)}

    counts = []
    for number, page in enumerate(raw, 1):
        expected = windows(page)
        found = expected.intersection(windows(body.get(number, "")))
        counts.append({"source": number, "matched": len(found), "total": len(expected)})
    total = sum(row["total"] for row in counts)
    matched = sum(row["matched"] for row in counts)
    return {
        "window_chars": size,
        "matched": matched,
        "total": total,
        "percent": round(100 * matched / total, 2) if total else None,
        "pages": counts,
    }


def cut_character_recall(decisions, checks):
    """Count only labelled source text confirmed in both editions."""
    failures = set()
    for key in ("label_source_unique", "label_reading_unique", "label_cut"):
        if key not in checks:
            return None
        failures.update(checks[key]["failed"])
    lengths = {
        index: len(text)
        for (_, text), (index, action) in decisions.items()
        if action == "cut"
    }
    total = sum(lengths.values())
    matched = sum(size for index, size in lengths.items() if index not in failures)
    return {
        "matched": matched,
        "total": total,
        "percent": round(100 * matched / total, 2) if total else None,
    }


def review_labels(labels, report, decisions, raw, bodies, cuts):
    """Audit a second labelling pass without changing any frozen result.

    Return original row numbers. A keep/cut conflict must fail even if the
    resulting PDF happens to agree with one labeller. Never double count.
    """
    baseline = defaultdict(set)
    for (page, text), (_, action) in decisions.items():
        baseline[page, source_text(text)].add(action)
    reviewed = load_labels(labels, report)
    seen = set()
    shared = []
    disputed = []
    new = {}
    for (page, text), (idx, action) in reviewed.items():
        key = (page, source_text(text))
        if key in seen:
            raise ValueError(f"Duplicate source text in review at row {idx}")
        seen.add(key)
        prior = baseline[key]
        if prior:
            shared.append(idx)
            if prior != {action}:
                disputed.append(idx)
        else:
            new[page, text] = idx, action
    results = {
        "review_agreement": {
            "total": len(shared),
            "failed": disputed,
            "overlap": shared,
        }
    }
    for decision in ("keep", "cut"):
        failed = []
        total = 0
        for (page, text), (idx, action) in new.items():
            if action != decision:
                continue
            total += 1
            reading = bodies.get("reading", {}).get(page, "")
            concise = bodies.get("concise", {}).get(page, "")
            count = cuts[page, text]
            present = (
                page <= len(raw)
                and raw[page - 1].count(source_text(text)) == 1
                and reading.count(text) == 1
                and bool(concise)
            )
            if not present or (
                (count != 1 or text in concise)
                if decision == "cut"
                else (count != 0 or concise.count(text) != 1)
            ):
                failed.append(idx)
        results["review_" + decision] = {"total": total, "failed": failed}
    return results


def evaluate(source, reading, report, *, labels=None, order=None, review=None):
    verify_hash(source, report["source_sha256"])
    decisions = load_labels(labels, report) if labels is not None else {}
    if review is not None and not decisions:
        raise ValueError("A second review requires frozen labels")
    source_warnings = []
    source_pages = pages(source, source_warnings=source_warnings)
    raw = [normalize(p) for p in source_pages]
    study = report["study"]
    evidence = study["evidence"]
    checks = {}

    def check(name, pairs):
        flags = list(pairs)
        checks[name] = {
            "total": len(flags),
            "failed": [key for key, ok in flags if not ok],
        }

    cuts = Counter((row["page"], normalize(row["text"])) for row in study["removed"])
    if decisions:
        check(
            "label_source_unique",
            (
                (idx, raw[page - 1].count(source_text(text)) == 1)
                for (page, text), (idx, _) in decisions.items()
            ),
        )
        # Do not treat an unlabelled deletion as an editorial success.
        check(
            "label_cut_coverage",
            (
                (row["id"], (row["page"], normalize(row["text"])) in decisions)
                for row in study["removed"]
            ),
        )
    if source_warnings:
        checks["source_xref"] = {"total": 1, "failed": source_warnings}
    check("source_page_count", [("original", len(raw) == report["source_pages"])])
    check(
        "source_evidence",
        (
            (
                f"{e['kind']}/{e['id']}",
                1 <= e["page"] <= len(raw)
                and source_text(e["text"]) in raw[e["page"] - 1],
            )
            for e in evidence
        ),
    )
    for name, rows in (
        ("source_evidence_trace", evidence),
        ("source_cuts_trace", study["removed"]),
    ):
        check(
            name,
            (
                (
                    f"{e['kind']}/{e['id']}" if "kind" in e else e["id"],
                    1 <= e["page"] <= len(raw)
                    and traced_match(e, source_pages[e["page"] - 1]),
                )
                for e in rows
            ),
        )
        checks[name]["traced"] = sum("line_break_trace" in e for e in rows)

    # Preserve the strict result. Diagnose a narrower class of discrepancies
    # without forgiving dropped minus signs, in-line hyphens or lexical changes.
    def diagnose_breaks(name):
        strict = checks[name]
        unresolved = set(checks[name + "_trace"]["failed"])
        strict["verified_line_breaks"] = [
            key for key in strict["failed"] if key not in unresolved
        ]
        strict["needs_review"] = sorted(unresolved)

    diagnose_breaks("source_evidence")
    strict = checks["source_evidence"]
    if strict["failed"]:
        joined = [normalize(WORD_BREAK.sub("", p)) for p in source_pages]
        checks["source_evidence"]["line_break_matches"] = [
            f"{e['kind']}/{e['id']}"
            for e in evidence
            if f"{e['kind']}/{e['id']}" in checks["source_evidence"]["failed"]
            and 1 <= e["page"] <= len(joined)
            and source_text(e["text"]) in joined[e["page"] - 1]
        ]
    check(
        "source_cuts",
        (
            (
                e["id"],
                raw[e["page"] - 1].count(source_text(e["text"])) == e["occurrences"]
                if "occurrences" in e
                else source_text(e["text"]) in raw[e["page"] - 1],
            )
            for e in study["removed"]
        ),
    )
    support = [
        (f"{row['id']}/{i}", link)
        for row in study["removed"]
        for i, link in enumerate(row.get("support", ()), 1)
    ]
    if support:
        check(
            "source_cut_support_trace",
            (
                (
                    key,
                    1 <= link["page"] <= len(raw)
                    and traced_match(link, source_pages[link["page"] - 1]),
                )
                for key, link in support
            ),
        )
        check(
            "source_cut_support",
            (
                (
                    key,
                    1 <= link["page"] <= len(raw)
                    and source_text(link["text"]) in raw[link["page"] - 1],
                )
                for key, link in support
            ),
        )
        diagnose_breaks("source_cut_support")
    labelled_bodies = {}
    for name, info in report["outputs"].items():
        if name not in ("reading", "concise", "flashcards"):
            raise ValueError("Unknown edition")
        file = reading if name == "reading" else reading.with_suffix(f".{name}.pdf")
        verify_hash(file, info["sha256"])
        if name == "flashcards":
            cards = [e for e in evidence if e["kind"] == "flashcard"]
            sides = pages(file, "-x", 0, "-y", 115, "-W", 320, "-H", 324)
            footers = pages(file, "-x", 0, "-y", 440, "-W", 320, "-H", 29)
            check(
                "card_count",
                [
                    (
                        "sides",
                        len(sides) == len(footers) == 2 * len(cards) == info["pages"],
                    )
                ],
            )
            if checks["card_count"]["failed"]:
                continue
            answers = []
            for i, card in enumerate(cards):
                front, back = map(normalize, sides[2 * i : 2 * i + 2])
                sentence = normalize(card["text"])
                row = study["deck"][i]
                answer = normalize(row["answer"])
                expected = (
                    answer + "原文依据" + sentence
                    if row["source"] == "dsh"
                    else sentence
                )
                valid = bool(
                    answer
                    and front == normalize(row["question"])
                    and front.endswith("?")
                    and "___" not in front
                    and answer not in front
                    and back == expected
                    and sentence == normalize(row["text"])
                    and row["page"] == card["page"]
                    and (row["source"] == "dsh" or answer == sentence)
                )
                answers.append((i + 1, valid))
            check("card_qa", answers)
            check(
                "card_source_labels",
                (
                    (
                        i + 1,
                        normalize(page)
                        == "原文第"
                        + "、".join(map(str, study["deck"][i // 2]["pages"]))
                        + "页",
                    )
                    for i, page in enumerate(footers)
                ),
            )
            continue
        origins = info["origins"]
        output = pages(file, "-x", 0, "-y", 34, "-W", 320, "-H", 460)
        check(
            name + "_page_count",
            [
                (
                    "pages",
                    len(output)
                    == info["pages"]
                    == len(origins)
                    + len(info.get("detail_pages", {}))
                    + info["appendix"],
                )
            ],
        )
        if checks[name + "_page_count"]["failed"]:
            continue
        if "crop_areas" in info and (info["crop_areas"] or info["verified_crops"]):
            check(name + "_crop_areas", image_checks(file, info))
        if info.get("verified_scripts") or info.get("script_runs"):
            check(name + "_scripts", script_checks(file, info, output))
        if info.get("contents_links") or info.get("contents_areas"):
            rows = list(contents_checks(file, info, source_pages, output))
            check(name + "_contents", rows)
            check(
                name + "_contents_count",
                [("links", len(rows) == info["contents_links"])],
            )
        if headers := info.get("running_headers"):
            # Older reports only used a centred heading. Never accept a
            # caller-supplied arbitrary rectangle for matching body text.
            regions = {"center": (98, 124), "left": (14, 82), "wide": (14, 202)}
            readings = {}
            verified = []
            for number, header in headers.items():
                n = int(number)
                origin_page = header["source"]
                label = normalize(header["text"])
                region = header.get("region", "center")
                if region not in regions:
                    verified.append((number, False))
                    continue
                if region not in readings:
                    x, width = regions[region]
                    readings[region] = pages(
                        file,
                        "-l",
                        len(origins),
                        "-x",
                        x,
                        "-y",
                        1,
                        "-W",
                        width,
                        "-H",
                        32,
                    )
                verified.append(
                    (
                        number,
                        1 <= n <= len(origins)
                        and 1 <= origin_page <= len(raw)
                        and origin_page
                        in (
                            origins[n - 1],
                            info.get("continuations", {}).get(number, {}).get("page"),
                        )
                        and bool(label)
                        and label in raw[origin_page - 1]
                        and normalize(readings[region][n - 1]) == label,
                    )
                )
            check(name + "_running_headers", verified)
        if journal := info.get("journal_pages"):
            printed = pages(
                file, "-l", len(origins), "-x", 120, "-y", 500, "-W", 104, "-H", 28
            )
            verified = []
            for number, folio in journal.items():
                n = int(number)
                origin_page = folio["source"]
                label = normalize(folio["text"])
                verified.append(
                    (
                        number,
                        1 <= n <= len(origins)
                        and 1 <= origin_page <= len(raw)
                        and origin_page == origins[n - 1]
                        and bool(label)
                        and any(
                            normalize(line) == label
                            for line in source_pages[origin_page - 1].splitlines()
                        )
                        and normalize(printed[n - 1]) == "刊页" + label,
                    )
                )
            check(name + "_journal_pages", verified)
        body = source_body(file, info, output)
        if info.get("continuations"):
            footers = pages(
                file, "-l", len(origins), "-x", 0, "-y", 500, "-W", 244, "-H", 28
            )
            check(
                name + "_continuations",
                (
                    (
                        n,
                        normalize(footers[int(n) - 1])
                        == f"上段·原文第{row['page'] - 1}页下段·原文第{row['page']}页",
                    )
                    for n, row in info["continuations"].items()
                ),
            )
        if info["appendix"]:
            appendix = pages(
                file,
                "-f",
                len(origins) + len(info.get("detail_pages", {})) + 1,
                "-x",
                0,
                "-y",
                34,
                "-W",
                320,
                "-H",
                494,
            )
            check(
                name + "_appendix",
                (
                    (i, normalize(a) == b)
                    for i, (a, b) in enumerate(zip(appendix, raw, strict=True), 1)
                ),
            )
        if name == "concise" and study.get("proofs"):
            # The original proof remains in the appendix. Require one printed
            # marker per span even when several proofs start on the same page.
            markers = []
            for proof in study["proofs"]:
                label = normalize(proof["label"])
                start = proof["page"]
                markers.append(
                    (
                        proof["id"],
                        info["appendix"] == len(raw)
                        and label in body[start]
                        and 1 <= start <= proof["end_page"] <= len(raw),
                    )
                )
                body[start] = body[start].replace(label, "", 1)
            check("proof_markers", markers)
        if name == "reading" and (study.get("terms") or study.get("vocabulary")):
            terms = study.get("terms", [])
            check("vocabulary_count", [("terms", len(terms) == study["vocabulary"])])
            check(
                "vocabulary_notes",
                vocabulary_checks(terms, body, output[: len(origins)]),
            )
            joined = [normalize(WORD_BREAK.sub("", p)) for p in source_pages]
            matches = []
            breaks = []
            for term in terms:
                key = f"{term['id']}/{term['word']}"
                word = normalize(term["word"])
                n = term["page"] - 1
                valid = bool(word) and 0 <= n < len(raw)
                literal = valid and word in raw[n]
                if valid and not literal and word in joined[n]:
                    breaks.append(key)
                matches.append((key, literal or (valid and word in joined[n])))
            check("source_terms", matches)
            checks["source_terms"]["line_break_matches"] = breaks
        if name == "reading" and report["options"]["summaries"]:
            # Remove study notes before checking that the actual body contains their evidence.
            notes = []
            guided = set()
            guides = (
                [study["paper_guide"]] if study.get("paper_guide") else []
            ) + study["chapters"]
            for chapter in guides:
                if guide := chapter.get("ai_summary"):
                    guided.update(chapter["summary_ids"])
                    text = normalize(guide)
                    loc = chapter["page"]
                    notes.append((chapter["block"], text in body[loc]))
                    body[loc] = body[loc].replace(text, "", 1)
            for e in evidence:
                if e["kind"] != "summary" or e["id"] in guided:
                    continue
                prefix = f"原文第{e['page']}页·" + normalize(e["text"])
                page = next((key for key, text in body.items() if prefix in text), None)
                notes.append((e["id"], page is not None))
                if page is not None:
                    body[page] = body[page].replace(prefix, "", 1)
            check("summary_notes", notes)
        if decisions:
            labelled_bodies[name] = body
        if order and name == "reading":
            check("reading_order", reading_order_checks(order, body, raw))
            order_diagnostics(order, body, source_pages, checks["reading_order"])
        if decisions and name == "reading":
            check(
                "label_reading_unique",
                (
                    (idx, body[page].count(text) == 1)
                    for (page, text), (idx, _) in decisions.items()
                ),
            )
        if decisions and name == "concise":
            # A folded proof or a missing crop must never count as a successful cut.
            check(
                "label_keep",
                (
                    (idx, (page, text) not in cuts and body[page].count(text) == 1)
                    for (page, text), (idx, action) in decisions.items()
                    if action == "keep"
                ),
            )
            check(
                "label_cut",
                (
                    (idx, (page, text) in cuts and text not in body[page])
                    for (page, text), (idx, action) in decisions.items()
                    if action == "cut"
                ),
            )
        if name == "reading" and report.get("rewritten"):
            continue
        check(
            name + "_evidence",
            (
                (f"{e['kind']}/{e['id']}", normalize(e["text"]) in body[e["page"]])
                for e in evidence
            ),
        )
        if name == "reading" and not any(
            checks.get(key, {}).get("failed")
            for key in (
                "source_page_count",
                "summary_notes",
                "vocabulary_notes",
                "vocabulary_count",
            )
        ):
            checks["reading_evidence"]["searchability"] = searchability(raw, body)
        if support:
            check(
                name + "_cut_support",
                (
                    (key, normalize(link["text"]) in body.get(link["page"], ""))
                    for key, link in support
                ),
            )
        check(
            name + "_cuts",
            (
                (
                    e["id"],
                    cut_matches(name, body[e["page"]], e, cuts),
                )
                for e in study["removed"]
            ),
        )
    if decisions and checks.get("label_keep", {}).get("failed"):
        script_diagnostics(source, decisions, labelled_bodies, report, checks, cuts)
    if decisions and (metric := cut_character_recall(decisions, checks)):
        checks["label_cut"]["characters"] = metric
    if review is not None:
        checks.update(
            review_labels(review, report, decisions, raw, labelled_bodies, cuts)
        )
    return checks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("reading", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--labels", type=Path, help="Local source-bound keep/cut labels (JSON)"
    )
    parser.add_argument(
        "--review-labels",
        type=Path,
        help="Second pass on the same PDF, scored separately from --labels",
    )
    opts = parser.parse_args()
    if opts.review_labels and not opts.labels:
        parser.error("--review-labels requires --labels")
    report = opts.report or opts.reading.with_suffix(".quality.json")
    annotations = json.loads(opts.labels.read_bytes()) if opts.labels else None
    if opts.labels and not isinstance(annotations, dict):
        parser.error("--labels expects a JSON object")
    results = evaluate(
        opts.source,
        opts.reading,
        json.loads(report.read_bytes()),
        labels=annotations,
        review=json.loads(opts.review_labels.read_bytes())
        if opts.review_labels
        else None,
    )
    data = json.dumps(results, indent=2, ensure_ascii=False)
    if opts.output:
        opts.output.write_text(data + "\n", encoding="utf-8")
    print(data)
    raise SystemExit(int(any(r["failed"] for r in results.values())))

"""Cross-check table enlargements and math accents against the original page.

Uses MuPDF for rasterization with a separate reconstruction path. Poppler
independently verifies image size and placement in evaluate_pdf.py.
"""

import hashlib
import json
import re
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from functools import lru_cache
from itertools import pairwise

import pymupdf as pdf


def reconstructed(original, delivered, before, detail, anchor, *, separate=False):
    """Compare originals row by row without the production crop or split functions."""
    meta = detail["detail"]
    key, cut = meta["key_width"], meta["split"]
    top, lower = meta["rows"]
    zoom = meta["zoom"]
    clip = pdf.Rect(anchor["bbox"]) & original.rect
    if not (
        0 < zoom <= 10
        and 0 < clip.width * zoom <= 3000
        and 0 < clip.height * zoom <= 1000
        and list(clip) == meta["clip"]
        and before["kind"] == "figure"
        and before["id"] == detail["id"]
        and (separate or before["box"][3] < detail["box"][1])
        and detail["box"][3] <= (501 if separate else 493)
        and zoom / 4 >= 1.3 * (before["box"][2] - before["box"][0]) / (clip.width + 2)
    ):
        return False
    src = original.get_pixmap(matrix=pdf.Matrix(zoom, zoom), clip=clip)
    w, h = src.width, src.height
    if not (
        [w, h] == meta["source_pixels"]
        and delivered.digest.hex() == detail["digest"]
        and delivered.n == 3
        and 0 < key < cut < w
        and 0 < top < top + h <= lower
        and lower + h <= delivered.height
        and max(cut, w - cut + key) <= delivered.width
    ):
        return False
    pixels = delivered.samples
    rows = hashlib.sha256()
    for y in range(h):
        start = (top + y) * delivered.stride
        end = (lower + y) * delivered.stride
        upper = pixels[start : start + 3 * cut]
        bottom = pixels[end : end + 3 * (key + w - cut)]
        if upper[: 3 * key] != bottom[: 3 * key]:
            return False
        rows.update(upper + bottom[3 * key :])
    return rows.digest() == hashlib.sha256(src.samples).digest()


def hidden_text_boxes(file, page):
    """ActualText has no height in pdftotext. Recover the literal glyph boxes."""
    data = subprocess.run(
        [
            "pdftohtml",
            "-xml",
            "-hidden",
            "-nomerge",
            "-q",
            "-i",
            "-zoom",
            "2",
            "-f",
            str(page),
            "-l",
            str(page),
            "-stdout",
            file.resolve(),
        ],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    boxes = []
    for row in ET.fromstring(data).findall("./page/text"):
        x, y, w, h = [
            float(row.get(key)) / 2 for key in ("left", "top", "width", "height")
        ]
        boxes.append(("".join(row.itertext()), pdf.Rect(x, y, x + w, y + h)))
    return boxes


def table_words(file, page, projected=False):
    """Read physical positions with Poppler, independently of the PDF writer."""
    data = subprocess.run(
        [
            "pdftotext",
            "-enc",
            "UTF-8",
            "-cropbox",
            "-raw",
            "-bbox",
            "-f",
            str(page),
            "-l",
            str(page),
            file.resolve(),
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout
    # Some papers have control codes in unrelated embedded fonts. Replace
    # them with a nonmatching character; never join the text on either side.
    root = ET.fromstring(
        re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"\xef\xbf\xbd", data)
    )
    words = []
    glyphs = None
    for w in root.iterfind(".//{*}word"):
        box = pdf.Rect(*(float(w.get(key)) for key in ("xMin", "yMin", "xMax", "yMax")))
        text = unicodedata.normalize("NFC", w.text or "").strip()
        text = "".join(
            unicodedata.normalize("NFKC", c) if "ﬀ" <= c <= "ﬆ" else c for c in text
        )
        if not text:
            continue
        if projected and (m := re.fullmatch(r"([_^])\(([^()]+)\)", text)):
            if glyphs is None:
                glyphs = hidden_text_boxes(file, page)
            matches = [
                r
                for word, r in glyphs
                if word == m[2]
                and abs(r.x0 - box.x0) < 0.6
                and r.y0 - 0.5 <= box.y0 <= r.y1 + 0.5
            ]
            if len(matches) == 1 and words:
                box = matches[0]
                # Do not validate a number at the opposite baseline.
                delta = (box.y0 + box.y1) / 2 - words[-1][1].y
                if (delta < 0 and m[1] == "^") or (delta > 0 and m[1] == "_"):
                    text = m[2]
        words.append((text, (box.tl + box.br) / 2))
    return words


def check_search_words(original, result, anchor, crop):
    """One-to-one word matching. Separate indexing precision from coverage."""
    src = pdf.Rect(anchor["bbox"])
    dest = pdf.Rect(crop["box"])
    candidates = defaultdict(list)
    for text, point in original:
        if point in src:
            candidates[text].append(point)
    total = sum(map(len, candidates.values()))
    count = matched = 0
    if src.is_empty or dest.is_empty:
        return False, total, matched
    for text, point in result:
        if point not in dest:
            continue
        count += 1
        if not candidates[text]:
            continue
        position = point * dest.torect(src)
        nearest = min(candidates[text], key=lambda p: abs(p - position))
        if abs(nearest - position) <= 3:
            matched += 1
            candidates[text].remove(nearest)
    return count == matched == crop["search_words"] and count > 0, total, matched


def check_enlargements(source, file, info, figures):
    """Match the actual detail ink, physical gain, and both links to the body."""
    failures = []
    count = 0

    series = defaultdict(list)

    def near(a, b):
        return max(abs(x - y) for x, y in zip(a, b, strict=True)) < 0.2

    with pdf.open(source) as original, pdf.open(file) as doc:
        for key in sorted(info["detail_pages"], key=int):
            items = info["detail_pages"][key]
            sheet = doc[int(key) - 1]
            images = sheet.get_image_info(xrefs=True)
            back = sheet.get_links()
            if not items or len(images) != len(items):
                failures.append(key)
                continue
            for image, item in zip(images, items, strict=True):
                count += 1
                body = item["body"]
                crop = info["crop_areas"][str(body)][item["index"]]
                page = doc[body - 1]
                before = page.get_image_info(xrefs=True)[item["index"]]
                base = pdf.Rect(before["bbox"])
                matches = before["digest"] == image["digest"]
                if "band" in item:
                    part = item["band"]
                    seq = series[body, item["index"]]
                    full = pdf.Pixmap(doc, before["xref"])
                    strip = pdf.Pixmap(doc, image["xref"])
                    start = sum(length for _, length in seq)
                    end = start + strip.height
                    seq.append((int(key), strip.height))
                    data = full.samples
                    i, j = start * full.stride, end * full.stride
                    matches = (
                        part == len(seq) - 1
                        and int(key) == seq[0][0] + part
                        and full.width == strip.width
                        and strip.samples == data[i:j]
                        and (
                            not start
                            or data[i - 3 * full.stride : i + 3 * full.stride]
                            == b"\xff" * (6 * full.stride)
                        )
                        and item["cuts"][part : part + 2] == [start, end]
                        and item["cuts"][-1] == full.height
                        and (end == full.height) == (part == len(item["cuts"]) - 2)
                    )
                    if end == full.height:
                        del series[body, item["index"]]
                    base.y0, base.y1 = (
                        base.y0 + base.height * y / full.height for y in (start, end)
                    )
                rect = pdf.Rect(image["bbox"])
                origin = info["origins"][body - 1]
                lower = info.get("continuations", {}).get(str(body))
                if lower and crop["box"][1] >= lower["y"]:
                    origin = lower["page"]
                ok = (
                    item["source"] == origin
                    and item["page"] == int(key)
                    and len(back) == 1
                    and back[0]["page"] == body - 1
                    and any(
                        link["page"] == int(key) - 1 and near(link["from"], base)
                        for link in page.get_links()
                    )
                    and rect in sheet.rect
                    and near(rect, item["box"])
                    and image["digest"].hex() == item["digest"]
                )
                if "split" in item:
                    anchor = figures[crop["id"]]
                    src = original[origin - 1]
                    if src.rotation:
                        src.remove_rotation()
                    detail = dict(item, detail=item["split"], id=crop["id"])
                    ok = (
                        ok
                        and origin == anchor["page"]
                        and reconstructed(
                            src,
                            pdf.Pixmap(doc, image["xref"]),
                            crop,
                            detail,
                            anchor,
                            separate=True,
                        )
                    )
                else:
                    a, b, c, d, _, _ = image["transform"]
                    ok = (
                        ok
                        and a == d == 0
                        and b < 0 < c
                        and matches
                        and rect.height >= base.width * 1.21
                        and abs(rect.height / base.width - rect.width / base.height)
                        < 0.01
                    )
                if not ok:
                    failures.append(f"{key}/{item['index'] + 1}")
    failures.extend(f"body-{n}/{index + 1}" for n, index in series)
    return {"total": count, "failed": failures}


def check_tables(source, reading, document, report):
    """The caller has already verified file hashes using the main evaluator."""
    checks = {}
    positions = lru_cache(maxsize=64)(table_words)
    for edition in ("reading", "concise"):
        info = report["outputs"].get(edition, {})
        candidates = [
            (int(n), i, items)
            for n, items in info.get("crop_areas", {}).items()
            for i, item in enumerate(items)
            if item["kind"] == "table_detail"
        ]
        projected = [
            (int(n), i, item)
            for n, items in info.get("crop_areas", {}).items()
            for i, item in enumerate(items)
            if "search_words" in item
        ]
        if not candidates and not projected and not info.get("detail_pages"):
            continue
        blocks = json.loads(document.read_bytes())
        if blocks["source_hash"] != report["source_sha256"]:
            raise ValueError("Mismatched reading document")
        figures = {
            b["id"]: b["anchor"] for b in blocks["blocks"] if b["kind"] == "figure"
        }
        file = reading if edition == "reading" else reading.with_suffix(".concise.pdf")
        if info.get("detail_pages"):
            checks[edition + "_detail_ink"] = check_enlargements(
                source, file, info, figures
            )
        if projected:
            failed = []
            total = matched = 0
            for n, i, item in projected:
                anchor = figures[item["id"]]
                origin = info["origins"][n - 1]
                lower = info.get("continuations", {}).get(str(n))
                if lower and item["box"][1] >= lower["y"]:
                    origin = lower["page"]
                ok, words, hits = check_search_words(
                    positions(source, origin), positions(file, n, True), anchor, item
                )
                if not ok or origin != anchor["page"] or item["kind"] != "figure":
                    failed.append(f"{n}/{i + 1}")
                total += words
                matched += hits
            checks[edition + "_table_search"] = {
                "total": len(projected),
                "failed": failed,
                "source_words": total,
                "localized": matched,
            }
        if not candidates:
            continue
        failed = []
        with pdf.open(source) as src, pdf.open(file) as out:
            for n, i, items in candidates:
                detail = items[i]
                anchor = figures[detail["id"]]
                pg = out[n - 1]
                art = pg.get_image_info(xrefs=True)[i]
                page = src[anchor["page"] - 1]
                if page.rotation:
                    page.remove_rotation()
                if not (
                    i > 0
                    and anchor["page"] == info["origins"][n - 1]
                    and art["xref"]
                    and reconstructed(
                        page, pdf.Pixmap(out, art["xref"]), items[i - 1], detail, anchor
                    )
                ):
                    failed.append(f"{n}/{i + 1}")
        checks[edition + "_table_pixels"] = {"total": len(candidates), "failed": failed}
    return checks


def accent_points(page):
    """Locate overlapping extension-font accents from the original spans.

    Limit this audit to measured italic variables and separate wide hats.
    The frozen count makes detector drift visible.
    """
    for block in page.get_text(
        "dict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES
    )["blocks"]:
        for line in block.get("lines", []):
            for a, b in pairwise(line["spans"]):
                if not a["text"].strip() or not b["text"].strip():
                    continue
                if not (
                    (a["font"].startswith("CMEX") and b["font"].startswith("CMMI"))
                    or a["text"].strip() == "\u0302"
                ):
                    continue
                mark = pdf.Rect(a["bbox"])
                base = pdf.Rect(b["bbox"])
                if (mark & base).width >= 0.4 * min(mark.width, base.width) > 0:
                    yield (base.tl + base.br) / 2


def matches_flow(original, rect, area, target, crop):
    """Rebuild the output independently from contiguous original scanlines."""
    pieces, scale = crop["flow"], crop.get("scale")
    if not (
        (
            (isinstance(pieces, list) and 2 <= len(pieces) <= 128)
            or (isinstance(pieces, dict) and set(pieces) == {"blank"})
        )
        and type(scale) in (float, int)
        and 0 < scale <= 1.5
        and rect.width <= 900
        and rect.height <= 200
        and area.width <= 305
        and area.height <= 434
    ):
        return False
    source = original.get_pixmap(matrix=pdf.Matrix(4, 4), clip=rect)
    w, h = source.width, source.height
    data = source.samples
    width = round(area.width * 4 / scale)
    height = round(area.height * 4 / scale)
    if not (
        0 < width <= w
        and h <= height <= 2 * h
        and abs(width * scale / 4 - area.width) < 0.002
        and abs(height * scale / 4 - area.height) < 0.002
    ):
        return False
    result = bytearray()
    if isinstance(pieces, dict):
        gap = pieces["blank"]
        if not (
            isinstance(gap, list) and len(gap) == 2 and all(type(n) == int for n in gap)
        ):
            return False
        left, right = gap
        if not (0 < left < right < w and width == w - (right - left) and height == h):
            return False
        for start in range(0, len(data), source.stride):
            row = data[start : start + source.stride]
            if row[3 * left : 3 * right].strip(b"\xff"):
                return False
            result.extend(row[: 3 * left] + row[3 * right :])
        pieces = []
    x = y = 0
    last = 0
    for piece in pieces:
        if not (
            isinstance(piece, (tuple, list))
            and len(piece) == 4
            and all(type(n) == int for n in piece)
        ):
            return False
        a, b, r, d = piece
        if not (a == x and b == y and x < r <= w and r - x <= width and y < d <= h):
            return False
        if x and (last != d or r != w):
            return False
        if not x and y and data[y * w * 3 : (y + 1) * w * 3] != b"\xff" * (w * 3):
            return False
        for j in range(y, d):
            row = data[j * w * 3 : (j + 1) * w * 3]
            if x and row[x * 3 - 3 : x * 3 + 3] != b"\xff" * 6:
                return False
            result.extend(row[x * 3 : r * 3])
            result.extend(b"\xff" * 3 * (width - r + x))
        x, last = r, d
        if r == w:
            x, y = 0, d
    if x:
        if last != h or any(
            data[(j * w + x) * 3 : (j + 1) * w * 3] != b"\xff" * 3 * (w - x)
            for j in range(y, h)
        ):
            return False
    elif pieces and y != h:
        return False
    if len(result) != width * height * 3:
        return False
    recovered = pdf.Pixmap(pdf.csRGB, width, height, bytes(result), False)
    placed = [
        a
        for a in target
        if all(abs(x - y) < 0.1 for x, y in zip(a["bbox"], area, strict=True))
    ]
    return (
        len(placed) == 1
        and placed[0]["digest"] == recovered.digest
        and crop["digest"] == recovered.digest.hex()
        and crop["pixels"] == [width, height]
    )


def matches_source_ink(original, target, anchor, crop):
    """Reconstruct the source pixels from the placed size and original box."""
    area = pdf.Rect(crop["box"])
    rect = (pdf.Rect(anchor["bbox"]) + (-1, -1, 1, 1)) & original.rect
    if clip := anchor.get("formula_clip"):
        if len(clip) != 2 or not (
            0 <= clip[0] - (anchor["bbox"][1] - 1) <= 1.8
            and 0 <= (anchor["bbox"][3] + 1) - clip[1] <= 1.8
        ):
            return False
        # A bounded adjustment alone cannot prove it did not clip a mark.
        # Independently require source whitespace at both changed edges.
        for y, default in zip(
            clip, (anchor["bbox"][1] - 1, anchor["bbox"][3] + 1), strict=True
        ):
            if y != default:
                band = original.get_pixmap(
                    clip=pdf.Rect(rect.x0, y - 0.25, rect.x1, y + 0.25),
                    matrix=pdf.Matrix(4, 4),
                    colorspace=pdf.csGRAY,
                )
                if min(band.samples, default=0) != 255:
                    return False
        rect &= pdf.Rect(rect.x0, clip[0], rect.x1, clip[1])
    if not rect.is_valid or rect.is_empty or area.is_empty:
        return False
    if "flow" in crop:
        return matches_flow(original, rect, area, target, crop)
    scale = max(area.width / rect.width, area.height / rect.height)
    if "scale" in crop:
        # Bound the recorded scale by the observed physical placement before
        # rendering. Verify both fitted dimensions and the original ink below.
        recorded = crop["scale"]
        if type(recorded) not in (int, float) or not (
            abs(recorded - scale) * min(rect.width, rect.height) < 0.001
        ):
            return False
        scale = recorded
    else:
        # Historical reports only recorded the fitted PDF box.
        for exact in (1.5, 1.0, 276 / rect.width, 304 / rect.width, 433 / rect.height):
            if abs(scale - exact) * max(rect.width, rect.height) < 0.001:
                scale = exact
                break
    if not (
        0 < scale <= 1.501 and scale * rect.width <= 305 and scale * rect.height <= 434
    ):
        return False
    image = original.get_pixmap(matrix=pdf.Matrix(4 * scale, 4 * scale), clip=rect)
    fit = scale * min(rect.width / image.width, rect.height / image.height)
    placed = [
        a
        for a in target
        if all(abs(x - y) < 0.1 for x, y in zip(a["bbox"], area, strict=True))
    ]
    return (
        len(placed) == 1
        and abs(image.width * fit - area.width) < 0.002
        and abs(image.height * fit - area.height) < 0.002
        and placed[0]["digest"] == image.digest
        and crop["pixels"] == [image.width, image.height]
        and crop["digest"] == image.digest.hex()
    )


def check_accents(source, reading, document, report, expected):
    """Check each source coordinate, including marks absent from output metadata."""
    blocks = json.loads(document.read_bytes())
    if blocks["source_hash"] != report["source_sha256"]:
        raise ValueError("Mismatched reading document")
    # The source anchor remains untrimmed for accent ownership. Reconstruct
    # painted pixels with exactly the same bounded seam as the formula audit.
    anchors = {
        b["id"]: {**b["anchor"], "formula_clip": b.get("formula_clip")}
        for b in blocks["blocks"]
        if b.get("anchor")
    }
    with pdf.open(source) as original:
        points = {p.number + 1: list(accent_points(p)) for p in original}
        total = sum(map(len, points.values()))
        checks = {
            "source_accents": {
                "total": 1,
                "failed": [] if total == expected else ["count"],
            }
        }
        for name in ("reading", "concise"):
            info = report["outputs"].get(name)
            if not info:
                continue
            candidates = defaultdict(list)
            for n, rows in info["crop_areas"].items():
                for crop in rows:
                    if crop["kind"] == "table_detail":
                        continue
                    anchor = anchors[crop["id"]]
                    candidates[anchor["page"]].append((int(n), anchor, crop))
            failed = []
            verified = {}
            file = reading if name == "reading" else reading.with_suffix(".concise.pdf")
            with pdf.open(file) as delivered:
                for page, marks in points.items():
                    for i, point in enumerate(marks, 1):
                        matches = [
                            item
                            for item in candidates[page]
                            if pdf.Rect(item[1]["bbox"]).contains(point)
                        ]
                        if len(matches) != 1:
                            failed.append(f"{page}/{i}")
                            continue
                        n, anchor, crop = matches[0]
                        key = n, crop["id"]
                        if key not in verified:
                            targets = delivered[n - 1].get_image_info(hashes=True)
                            verified[key] = matches_source_ink(
                                original[page - 1], targets, anchor, crop
                            )
                        if not verified[key]:
                            failed.append(f"{page}/{i}")
            checks[name + "_accents"] = {"total": total, "failed": failed}
    return checks


def check_formulas(source, reading, document, report):
    """Audit every declared formula against its original crop, including inline math.

    Independent of the layout trace. Missing, repeated and unexpected formula IDs
    must fail even if the image inventory and the report lost the same row.
    """
    data = json.loads(document.read_bytes())
    if data["source_hash"] != report["source_sha256"]:
        raise ValueError("Mismatched reading document")
    anchors = {}
    extra = {
        block["id"]: block["anchor"]
        for block in data["blocks"]
        if block["kind"] in ("facsimile", "math_context", "paragraph")
    }
    for block in data["blocks"]:
        if block["kind"] == "formula":
            if block["id"] in anchors:
                raise ValueError("Duplicate formula ID")
            anchors[block["id"]] = {
                **block["anchor"],
                "formula_clip": block.get("formula_clip"),
            }
    for recovery in report.get("math_recovery", ()):
        anchor = anchors.get(recovery["id"])
        if (
            not anchor
            or anchor["page"] != recovery["page"]
            or anchor["bbox"] != recovery["bbox"]
        ):
            raise ValueError("Recovered formula missing or moved")
    folded = {
        bid for proof in report["study"].get("proofs", []) for bid in proof["blocks"]
    }
    checks = {}
    with pdf.open(source) as original:
        for name in ("reading", "concise"):
            info = report["outputs"].get(name)
            if not info:
                continue
            expected = set(anchors)
            if name == "concise":
                expected.difference_update(folded)
            placements = defaultdict(list)
            for key, crops in info["crop_areas"].items():
                for crop in crops:
                    if crop.get("flow") and crop["id"] in extra:
                        expected.add(crop["id"])
                    if crop["kind"] == "formula" or crop.get("flow"):
                        placements[crop["id"]].append((int(key), crop))
            if not expected and not placements:
                continue
            file = reading if name == "reading" else reading.with_suffix(".concise.pdf")
            failed = set(placements).symmetric_difference(expected)
            with pdf.open(file) as delivered:
                targets = {}
                for bid in expected.intersection(placements):
                    if len(placements[bid]) != 1:
                        failed.add(bid)
                        continue
                    n, crop = placements[bid][0]
                    anchor = anchors[bid] if bid in anchors else extra[bid]
                    if not 1 <= n <= min(len(info["origins"]), len(delivered)):
                        failed.add(bid)
                        continue
                    origin = info["origins"][n - 1]
                    continuation = info.get("continuations", {}).get(str(n))
                    if continuation and crop["box"][1] >= continuation["y"]:
                        origin = continuation["page"]
                    if origin != anchor["page"] or not 1 <= origin <= len(original):
                        failed.add(bid)
                        continue
                    if n not in targets:
                        targets[n] = delivered[n - 1].get_image_info(hashes=True)
                    page = original[origin - 1]
                    if page.rotation:
                        page.remove_rotation()
                    if not matches_source_ink(page, targets[n], anchor, crop):
                        failed.add(bid)
            ids = expected.union(placements)
            checks[name + "_formula_pixels"] = {
                "total": len(ids - extra.keys()),
                "failed": sorted(failed - extra.keys()),
            }
            if additional := ids.intersection(extra):
                checks[name + "_prose_flow_pixels"] = {
                    "total": len(additional),
                    "failed": sorted(failed.intersection(additional)),
                }
    return checks

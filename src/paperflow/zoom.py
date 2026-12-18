"""Offline detail sheets. Reuse the body's image XObjects without re-encoding."""

from collections import Counter
from itertools import pairwise

import pymupdf as pdf

from .table_detail import DENSITY, magnify

OPEN = (224, 0, 320, 34)
BACK = (164, 0, 320, 38)
SPAN = 464
GUTTER = 12


def type_sizes(page, rect):
    """Nominal font sizes of visible nonspace centers, including small indices."""
    rows = page.get_text(
        "rawdict",
        clip=rect + (-8, -10, 8, 10),
        flags=pdf.TEXTFLAGS_RAWDICT & ~pdf.TEXT_PRESERVE_IMAGES,
    )
    result = Counter()
    for block in rows["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                for c in span["chars"]:
                    x, y, r, b = c["bbox"]
                    if c["c"].strip() and ((x + r) / 2, (y + b) / 2) in rect:
                        result[round(span["size"], 3)] += 1
    return result


def measure(sizes, scale):
    return dict(
        chars=sum(sizes.values()),
        **{
            f"below_{limit}": sum(
                n for s, n in sizes.items() if s * scale * 390 / 320 < limit
            )
            for limit in (10, 12)
        },
    )


def goto(page, area, target):
    page.insert_link(
        {"kind": pdf.LINK_GOTO, "from": pdf.Rect(area), "page": target - 1}
    )


def bands(pix, area):
    """Partition a tall RGB crop on white gutters only, retaining every row."""
    if pix.n != 3 or pix.alpha:
        return
    rows, stride = pix.height, pix.stride
    data = pix.samples
    white = b"\xff" * stride
    seams = []
    run = 0
    for y in range(rows):
        if data[y * stride : (y + 1) * stride] == white:
            run += 1
        else:
            if run >= 6:
                seams.append(y - run // 2)
            run = 0
    # Use as few pages as possible without dropping below a useful gain.
    for parts in (2, 3):
        if len(seams) < parts - 1:
            continue
        cuts = (
            [0]
            + [
                min(seams, key=lambda y: abs(y - i * rows / parts))
                for i in range(1, parts)
            ]
            + [rows]
        )
        lengths = [b - a for a, b in pairwise(cuts)]
        if min(lengths) < rows / (parts * 2):
            continue
        gain = min(SPAN / area.width, 288 * rows / (area.height * max(lengths)), 2.25)
        if gain < 1.4:
            continue
        return (
            gain,
            cuts,
            [
                pdf.Pixmap(
                    pdf.csRGB, pix.width, b - a, data[a * stride : b * stride], False
                )
                for a, b in pairwise(cuts)
            ],
        )


def header_mark(source, rect):
    """A vector logo at one end of a page-wide header rule, above the text."""
    if rect.y1 > source.rect.height * 0.1 or rect.width < 0.6 * source.rect.width:
        return False
    if any(rect.intersects(image["bbox"]) for image in source.get_image_info()):
        return False
    rule = False
    marks = pdf.Rect()
    for drawing in source.get_drawings():
        bounds = drawing["rect"]
        if bounds not in rect:
            continue
        if bounds.width >= rect.width * 0.9 and bounds.height <= 1:
            rule = True
        else:
            marks |= bounds
    return (
        rule
        and not marks.is_empty
        and (
            marks.x1 <= rect.x0 + rect.width / 3 or marks.x0 >= rect.x1 - rect.width / 3
        )
    )


def sheets(writer, paper, label):
    """Plan sheets per body page so each return link has one exact destination."""
    blocks = {b.id: b for b in paper.blocks}
    doc = writer.out
    for number, plan in enumerate(writer.trace, 1):
        if not plan.crops:
            continue
        images = doc[number - 1].get_image_info(xrefs=True)
        group = []
        occupied = 0
        for index, (bid, kind, box, digest, scale) in enumerate(plan.crops):
            if kind == "table_detail":
                continue
            block = blocks[bid]
            source = writer.original[block.anchor.page - 1]
            rect = pdf.Rect(block.anchor.bbox) & source.rect
            if block.formula_clip:
                rect &= pdf.Rect(
                    rect.x0, block.formula_clip[0], rect.x1, block.formula_clip[1]
                )
            sizes = type_sizes(source, rect)
            area = pdf.Rect(box)
            image = images[index]
            # Physical placement after integer raster rounding. A flow canvas
            # has exactly four pixels per original point.
            actual = (
                area.width
                * (DENSITY if bid in plan.flows else plan.density[index])
                / image["width"]
            )
            stats = measure(sizes, actual)
            plan.legibility[index] = stats
            # Do not add a sheet solely for the occasional small script.
            small = stats["below_12"] and (
                stats["below_12"] * 3 >= stats["chars"]
                or stats["below_10"] * 5 >= stats["chars"]
            )
            if area.width < 190 or not (scale < 0.8 or small):
                continue
            if (
                kind == "figure"
                and not sizes
                and bid not in writer.tables
                and header_mark(source, rect)
            ):
                # Keep the original in the body. A separate sheet is redundant.
                continue
            if kind == "figure" and bid in writer.tables:
                if plan.table_detail and plan.crops[-1][0] == bid:
                    stats["inline_table"] = True
                    continue
                if writer.extra_pixels > 0:
                    result = magnify(source, rect, 304, 450, label())
                    if result:
                        pix, table_scale, meta = result
                        cost = pix.width * pix.height
                        if cost <= writer.extra_pixels:
                            writer.extra_pixels -= cost
                            stats["enlarged"] = measure(sizes, table_scale)
                            group = []
                            occupied = 0
                            plan.sheets.append(
                                [
                                    {
                                        "index": index,
                                        "source": block.anchor.page,
                                        "split": meta,
                                        "pix": pix,
                                        "digest": pix.digest.hex(),
                                    }
                                ]
                            )
                            continue
            # Use the long axis only where it genuinely improves legibility.
            gain = min(SPAN / area.width, 288 / area.height, 2.25)
            if gain < 1.22:
                cost = image["width"] * image["height"]
                result = None
                if small and cost <= writer.extra_pixels:
                    result = bands(pdf.Pixmap(doc, image["xref"]), area)
                if not result:
                    stats["limited"] = True
                    continue
                gain, cuts, strips = result
                writer.extra_pixels -= cost
                group = []
                occupied = 0
                stats["enlarged"] = measure(sizes, actual * gain)
                for part, pix in enumerate(strips):
                    plan.sheets.append(
                        [
                            {
                                "index": index,
                                "source": block.anchor.page,
                                "band": part,
                                "cuts": cuts,
                                "pix": pix,
                                "digest": pix.digest.hex(),
                                "width": area.width * gain,
                                "height": area.height
                                * gain
                                * pix.height
                                / image["height"],
                                "gain": gain,
                            }
                        ]
                    )
                continue
            thickness = area.height * gain
            if not group or occupied + GUTTER + thickness > 288:
                group = []
                plan.sheets.append(group)
                occupied = 0
            if group:
                occupied += GUTTER
            group.append(
                {
                    "index": index,
                    "source": block.anchor.page,
                    "xref": image["xref"],
                    "digest": digest,
                    "width": area.width * gain,
                    "height": thickness,
                    "gain": gain,
                }
            )
            stats["enlarged"] = measure(sizes, actual * gain)
            occupied += thickness
        for group in plan.sheets:
            target = doc.new_page(width=320, height=528)
            total = sum(item.get("height", 0) for item in group) + GUTTER * (
                len(group) - 1
            )
            x = (320 - total) / 2
            for item in group:
                item["page"] = len(doc)
                item["body"] = number
                if "split" in item:
                    pix = item.pop("pix")
                    h = pix.height / DENSITY
                    box = pdf.Rect(8, 269 - h / 2, 312, 269 + h / 2)
                    target.insert_image(box, pixmap=pix)
                else:
                    half = item.pop("width") / 2
                    box = pdf.Rect(x, 269 - half, x + item.pop("height"), 269 + half)
                    if "band" in item:
                        target.insert_image(
                            box,
                            pixmap=item.pop("pix"),
                            rotate=90,
                            keep_proportion=False,
                        )
                    else:
                        target.insert_image(
                            box, xref=item.pop("xref"), rotate=90, keep_proportion=False
                        )
                    x = box.x1 + GUTTER
                item["box"] = tuple(box)
            goto(target, BACK, number)


def forward(plan):
    if plan.sheets:
        yield OPEN, plan.sheets[0][0]["page"]
        for group in plan.sheets:
            for item in group:
                box = pdf.Rect(plan.crops[item["index"]][2])
                if "band" in item:
                    cuts = item["cuts"]
                    start, end = cuts[item["band"] : item["band"] + 2]
                    box.y0, box.y1 = (
                        box.y0 + box.height * y / cuts[-1] for y in (start, end)
                    )
                yield tuple(box), item["page"]


def close_rect(a, b):
    return max(abs(x - y) for x, y in zip(a, b, strict=True)) < 0.2


def verify_sheet(page, group, require):
    images = page.get_image_info(hashes=True)
    require(len(images) == len(group), "放大页图片数量不符。")
    require(
        f"返回正文第{group[0]['body']}页" in "".join(page.get_text().split()),
        "放大页缺少返回提示。",
    )
    for image, item in zip(images, group, strict=True):
        box = pdf.Rect(image["bbox"])
        a, b, c, d, _, _ = image["transform"]
        require(
            item["page"] == page.number + 1
            and box in pdf.Rect(7, 36, 313, 502)
            and close_rect(box, item["box"])
            and image["digest"].hex() == item["digest"]
            and (
                (a > 0 and d > 0 and not b and not c)
                if "split" in item
                else (b < 0 and c > 0 and not a and not d)
            ),
            "放大页图像内容、方向或位置异常。",
        )

"""Compare matched mobile editions before and after a crop or pagination change."""

import argparse
import hashlib
import json
import unicodedata
from collections import defaultdict
from pathlib import Path
from statistics import median

import pymupdf as pdf


def inspect(path):
    report = json.loads(path.with_suffix(".quality.json").read_bytes())
    for name in ("reading", "concise"):
        if name not in report["outputs"]:
            continue
        file = path if name == "reading" else path.with_suffix(".concise.pdf")
        with file.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != report["outputs"][name]["sha256"]:
            raise ValueError(f"Hash mismatch for {file.name}")
    return report


def page_inventory(path, meta):
    """Read in physical order, including text and images on both sides of a break."""
    text, crops = defaultdict(str), []
    sparse = 0
    with pdf.open(path) as doc:
        if (
            len(doc)
            != len(meta["origins"])
            + len(meta.get("detail_pages", {}))
            + meta["appendix"]
        ):
            raise ValueError("Page count differs from report")
        for i, source in enumerate(meta["origins"]):
            page = doc[i]
            lower = meta.get("continuations", {}).get(str(i + 1))
            edge = lower["y"] if lower else 500
            if lower and (lower["page"] != source + 1 or not 45 < edge < 493):
                raise ValueError("Invalid source break")
            end = 45
            regions = [(source, 34, edge)]
            if lower:
                regions.append((lower["page"], edge, 500))
            for n, top, bottom in regions:
                blocks = page.get_text("blocks", clip=pdf.Rect(0, top, 320, bottom))
                for b in blocks:
                    text[n] += "".join(unicodedata.normalize("NFKC", b[4]).split())
                    end = max(end, b[3])
            for item in page.get_image_info(hashes=True):
                area = pdf.Rect(item["bbox"])
                if area.y0 < edge < area.y1:
                    raise ValueError("Source break crosses an image")
                crops.append(
                    (
                        source + int(area.y0 >= edge),
                        item["digest"],
                        area.width,
                        area.height,
                    )
                )
                end = max(end, area.y1)
            sparse += end < 269  # midpoint of the 45..493 pt body
    if len(crops) != meta["verified_crops"]:
        raise ValueError("Crop count differs from report")
    return text, crops, sparse


def pagination_stats(a, b, first, last):
    old, prior, left = page_inventory(a, first)
    new, current, right = page_inventory(b, last)
    if old != new or first["appendix"] != last["appendix"]:
        raise ValueError("Text or appendix changed across pagination")
    for x, y in zip(prior, current, strict=True):
        if x[:2] != y[:2] or abs(x[2] - y[2]) > 0.01 or abs(x[3] - y[3]) > 0.01:
            raise ValueError("Crop order, origin, pixels or size changed")
    return {
        "body_pages": [len(first["origins"]), len(last["origins"])],
        "empty_lower_half": [left, right],
        "continuations": len(last.get("continuations", {})),
        "unchanged_crops": len(prior),
    }


def compare(before, after, *, pagination=False):
    old, new = inspect(before), inspect(after)
    for key in ("source_sha256", "layout", "options", "preferences", "rewritten"):
        if old[key] != new[key]:
            raise ValueError(f"Not comparable: different {key}")
    if old["outputs"].keys() != new["outputs"].keys():
        raise ValueError("Edition sets differ")
    results = {}
    for name in ("reading", "concise"):
        if name not in old["outputs"]:
            continue
        first, last = (data["outputs"][name] for data in (old, new))
        a, b = (
            p if name == "reading" else p.with_suffix(".concise.pdf")
            for p in (before, after)
        )
        if pagination:
            results[name] = pagination_stats(a, b, first, last)
            continue
        if first["origins"] != last["origins"] or first["appendix"] != last["appendix"]:
            raise ValueError(f"{name}: changed pagination or source order")
        gains = []
        with pdf.open(a) as left, pdf.open(b) as right:
            for index in range(len(first["origins"])):
                prev, now = left[index], right[index]
                if prev.get_text().split() != now.get_text().split():
                    raise ValueError(f"{name} page {index + 1}: text changed")
                for prior, current in zip(
                    prev.get_image_info(), now.get_image_info(), strict=True
                ):
                    size = pdf.Rect(prior["bbox"]).width
                    gains.append(100 * (pdf.Rect(current["bbox"]).width / size - 1))
        if (
            len(gains) != first["verified_crops"]
            or len(gains) != last["verified_crops"]
        ):
            raise ValueError(f"{name}: crop count differs from report")
        results[name] = {
            "body_pages": len(first["origins"]),
            "crops": len(gains),
            "wider_over_one_percent": sum(g > 1 for g in gains),
            # Ignore PDF floating-point jitter of up to 0.01%.
            "narrower_count": sum(g < -0.01 for g in gains),
            "median_width_gain_percent": round(median(gains), 2) if gains else None,
            "byte_delta": b.stat().st_size - a.stat().st_size,
            "small_pages_before_after": [
                sum(
                    len(i["pages"])
                    for i in data["issues"]
                    if i["edition"] == name and i["code"] == "small"
                )
                for data in (old, new)
            ],
        }
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument(
        "--pagination",
        action="store_true",
        help="Allow page breaks to change but require identical text by source and unchanged crops",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            compare(args.before, args.after, pagination=args.pagination), indent=2
        )
    )

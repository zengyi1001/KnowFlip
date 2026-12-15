"""Repeatable, offline PDF acceptance corpus with independent expected facts."""

import argparse
import json
import time
from pathlib import Path

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import write
from paperflow.quality import compact
from paperflow.study import StudyOptions


def cases():
    # Each case carries hand-written expected fragments, in reading order.
    texts = {
        "computing": [
            "A transaction must be atomic.",
            "The rollback constraint is necessary.",
            "We find a 19% gain [4].",
        ],
        "mathematics": [
            "Definition. A map is injective if distinct inputs have distinct outputs.",
            "Theorem. This conclusion requires a finite domain.",
            "Proof. Apply induction on n.",
        ],
        "physics": [
            "The detector measures energy in electron volts.",
            "Observed flux was 15.6 units.",
            "Uncertainty is not negligible.",
        ],
        "clinical": [
            "The observational study included 80 participants.",
            "The risk was 6% [2].",
            "Association does not establish causation.",
        ],
        "economics": [
            "The baseline includes regional controls.",
            "The coefficient was -0.24 [3].",
            "The effect is only valid under the stated assumptions.",
        ],
        "chinese": [
            "本文提出一种计算方法。",
            "只有在输入稳定的条件下，该结论才成立。",
            "实验结果表明，误差降低了百分之二十。",
        ],
    }
    for key, expected in texts.items():
        with pdf.open() as d:
            p = d.new_page()
            write(
                p, 40, 50, "第一章 研究方法" if key == "chinese" else "1. Findings", 18
            )
            for i, line in enumerate(expected):
                write(p, 40, 95 + i * 30, line, 11)
            write(
                p,
                40,
                206,
                "For example, the following passage repeats some context.",
                11,
            )
            if key == "mathematics":
                p.insert_text((90, 260), "a + b = b + a")
            if key == "economics":
                for y in (240, 270, 300):
                    p.draw_line((40, y), (520, y))
                p.insert_text((65, 260), "Estimated effect")
                p.insert_text((65, 287), "-0.24")
            if key == "physics":
                p.insert_text((80, 263), "10", fontsize=12)
                p.insert_text((94, 258), "20", fontsize=8)
                expected = [*expected, "10^(20)"]
            d.subset_fonts()
            yield key, d.tobytes(), expected
    with pdf.open() as d:
        p = d.new_page(width=600, height=760)
        p.insert_text((40, 50), "1. Evidence", fontsize=17)
        expected = []
        for x, labels in ((40, ("Left A", "Left B")), (320, ("Right A", "Right B"))):
            for i, label in enumerate(labels):
                line = label + " result must be preserved."
                p.insert_text((x, 96 + 36 * i), line)
                expected.append(line)
        yield "columns", d.tobytes(), expected
    with pdf.open() as d:
        p = d.new_page()
        p.insert_text((40, 130), "Optical signals require calibration.", fontsize=22)
        image = p.get_pixmap(matrix=pdf.Matrix(2, 2))
        with pdf.open() as scan:
            pg = scan.new_page()
            pg.insert_image(pg.rect, pixmap=image)
            yield "scan", scan.tobytes(), ["Optical signals require calibration."]


def check(key, data, expected):
    start = time.monotonic()
    _, outputs, report = checked_generate(
        data,
        options=StudyOptions(True, True, True, True),
        ocr_language="eng" if key == "scan" else None,
    )
    if key == "scan" and report["inventory"]["ocr_pages"] != [1]:
        raise AssertionError("OCR was not exercised")
    if (
        key in ("mathematics", "economics")
        and not report["outputs"]["concise"]["verified_crops"]
    ):
        raise AssertionError(f"{key}: diagram or formula missing")
    for name in ("reading", "concise"):
        with pdf.open(stream=outputs[name].data) as d:
            pages = len(report["outputs"][name]["origins"])
            rendered = compact("".join(d[i].get_text() for i in range(pages)))
            cursor = 0
            for marker in expected:
                position = rendered.find(compact(marker), cursor)
                if position < 0:
                    raise AssertionError(
                        f"{key}: {name} missing or out of order: {marker}"
                    )
                cursor = position + len(compact(marker))
    study = report["study"]
    if not study["cards"] or not study["summaries"]:
        raise AssertionError(f"{key}: missing study aids")
    return {
        "case": key,
        "seconds": round(time.monotonic() - start, 3),
        "facts": len(expected),
        "checked_pages": sum(x["pages"] for x in report["outputs"].values()),
        "cuts": len(study["removed"]),
        "review": [i["code"] for i in report["issues"]],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--skip-ocr", action="store_true")
    args = parser.parse_args()
    results = [
        check(k, data, e)
        for k, data, e in cases()
        if not (args.skip_ocr and k == "scan")
    ]
    payload = json.dumps(results, indent=2)
    print(payload)
    if args.output:
        args.output.write_text(payload, encoding="utf8")

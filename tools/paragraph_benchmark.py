"""Local paired development cases. Check exact PDF body order, including duplicates."""

import json

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout, write
from paperflow.profile import Profile
from paperflow.quality import compact
from paperflow.study import StudyOptions

# Each case supplies a source paragraph, its potential repeat, the next
# sentence and the expected number of removed sentences in focus mode.
A = "The main gallery has a wooden ceiling."
B = "The rear wall has a narrow window."
C = "沿海平原南侧分布着大片天然林地。"
D = "沿海平原西侧连接着古老的河道。"
E = "The larger archives are housed in the western wing."
F = "The curator has a separate office."
AFTER = "We measured the ambient temperature at nine sites."
ZH_AFTER = "我们记录了多个站点的温度。"
GALLERY = A + " " + B
ARCHIVE = E + " " + F
CASES = {
    "adjacent": (GALLERY, GALLERY, AFTER, 2),
    "recap": (
        GALLERY,
        "In short, the main gallery has a wooden ceiling. " + B,
        AFTER,
        2,
    ),
    "coordination": (
        "The main gallery has a wooden ceiling, and the rear wall has a narrow window.",
        GALLERY,
        AFTER,
        2,
    ),
    "coast": (C + D, C + D, ZH_AFTER, 2),
    "coast_recap": (C + D, "换言之，" + C + D, ZH_AFTER, 2),
    "coast_coordination": (C[:-1] + "，" + D, C + D, ZH_AFTER, 2),
    "negation": (ARCHIVE, E + " The curator has no separate office.", AFTER, 0),
    "scope": (ARCHIVE, E + " The curator has an office only in May.", AFTER, 0),
    "reversed": (ARCHIVE, F + " " + E, AFTER, 0),
    "reference": (ARCHIVE, ARCHIVE, "Both of these spaces have skylights.", 0),
    "different_place": (C + D, C + D.replace("西侧", "东侧"), ZH_AFTER, 0),
    "condition": (C + D, "换言之，" + C + "仅在雨季，" + D, ZH_AFTER, 0),
    "measurement": (C + D, C + D + "林地覆盖率为42%。", ZH_AFTER, 0),
    "backlink": (C + D, C + D, "下文将对两者的土壤特性进行分析。", 0),
}


def trial(prior, repeat, tail, expected, mode):
    heading = "Local observations"
    lead = "Survey teams visited the region in March."
    rows = [lead, prior, repeat, tail]
    with pdf.open() as document:
        page = document.new_page(width=660, height=720)
        write(page, 36, 48, heading, 18)
        for i, text in enumerate(rows):
            write(page, 36, 100 + 30 * i, text, 11)
        document.subset_fonts()
        source = document.tobytes()

    def convert(keep=()):
        _, outputs, report = checked_generate(
            source,
            Layout(originals=False),
            options=StudyOptions(concise=True),
            profile=Profile(compression=mode, keep=keep),
        )
        with pdf.open(stream=outputs["concise"].data) as result:
            body = compact(
                "".join(p.get_text(clip=pdf.Rect(0, 34, 320, 497)) for p in result)
            )
        return body, report["study"]["removed"]

    count = expected if mode == "focus" else 0
    body, removed = convert()
    full = compact(heading + "".join(rows))
    target = compact(heading + lead + prior + tail) if count else full
    correct = body == target and len(removed) == count
    if count:
        correct = correct and compact("".join(r["text"] for r in removed)) == compact(
            repeat
        )
    restored = None
    if removed:
        original, remaining = convert((removed[-1]["id"],))
        restored = not remaining and original == full
    return {
        "expected": count,
        "removed": len(removed),
        "exact": correct,
        "restored": restored,
    }


if __name__ == "__main__":
    results = {
        mode: {name: trial(*case, mode) for name, case in CASES.items()}
        for mode in ("safe", "focus")
    }
    print(json.dumps(results, indent=2))
    if any(
        not row["exact"] or row["restored"] is False
        for series in results.values()
        for row in series.values()
    ):
        raise SystemExit("Inspect paragraph repetition, order and restoration")

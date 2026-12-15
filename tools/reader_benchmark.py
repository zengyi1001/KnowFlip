"""Measure retention and abstract coverage separately on new short, synthetic papers."""

import json

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import write
from paperflow.profile import Profile
from paperflow.quality import compact
from paperflow.study import StudyOptions

# The two starred sentences per case are the result and its scope.
CASES = {
    "Flood modelling": [
        "The western stations continuously monitor rainfall and river flow.",
        "We compared runoff estimates against gauges in adjacent catchments.",
        "The monitoring period covered consecutive wet and dry seasons.",
        "*Median runoff error decreased from 24% to 12% after calibration.",
        "For example, a regional network can share the same software.",
        "*This result does not apply to ungauged rivers.",
        "Further observations could improve the calibration procedure.",
    ],
    "Software scheduling": [
        "Server workloads vary across hosts and time zones.",
        "The scheduler selects a queue according to the earliest deadline.",
        "Our implementation isolates serialization from request processing.",
        "*We find that median latency fell by 18% under moderate load.",
        "For example, queue names can help with operational maintenance.",
        "*There was no improvement under heavy load.",
        "The current prototype provides an interface for monitoring.",
    ],
    "湿地恢复": [
        "本文研究了湿地恢复与候鸟栖息的关系。",
        "研究人员在湖岸的多个地点定期记录鸟群数量。",
        "观测涵盖了迁徙季和非迁徙季。",
        "*调查结果表明，迁徙季的水鸟数量增加了百分之十五。",
        "例如，沿岸也有志愿者参与记录。",
        "*这一变化不能证明湿地恢复是唯一原因。",
        "后续研究将继续跟踪周边湖区。",
    ],
}

# Previously inspected examples are regression cases now.
CASES.update(
    {
        "Building insulation": [
            "The renovation project covers several types of dwellings.",
            "We measured annual heat demand across matched apartments.",
            "Occupancy was tracked using resident surveys.",
            "*Heating energy use dropped by 16% after retrofitting.",
            "*The difference was not significant in corner apartments.",
            "Local records offer further guidance on construction dates.",
        ],
        "农业灌溉": [
            "试验在坡地和河谷两类地块进行。",
            "研究人员比较了两种灌溉方案。",
            "*与对照组相比，试验组平均节水率为百分之十二。",
            "*在极端干旱年份，作物产量未见明显改善。",
            "灌溉记录由参与研究的农户提供。",
            "下一步计划在更多地区进行验证。",
        ],
        # Moved from observation after vocabulary review.
        "Museum lighting": [
            "Conservators recorded pigment changes on painted panels.",
            "The panels were photographed under uniform illumination.",
            "*Mean colour error fell from 14 to 8 units after calibration.",
            "*No significant difference was observed on varnished panels.",
            "A photographic archive accompanies the survey.",
        ],
        "Educational assessment": [
            "We compared two approaches to vocabulary instruction.",
            "Participants completed a reading test after the course.",
            "*Mean recall scores rose from 43 to 61 points.",
            "*The gain disappeared after six weeks.",
            "Attendance varied between classes throughout the semester.",
            "We also recorded the time spent on each exercise.",
        ],
    }
)

# New observation cohort. Freeze expected facts before the first run.
# Rotate into CASES before using any misses for development.
HOLDOUT = {
    "Coastal acoustics": [
        "We compared sonar detections with independent visual records.",
        "The observers covered offshore reefs during daylight.",
        "*Detection sensitivity increased by 13% with the wider array.",
        "*The advantage vanished in turbulent water.",
        "Recordings were archived separately for each voyage.",
    ],
    "材料疲劳": [
        "研究人员采用相同的制备工艺制作试件。",
        "试件分为涂层组和对照组。",
        "*涂层组的平均疲劳寿命提高了百分之九。",
        "*上述结果仅适用于室温环境。",
        "所有试件均使用同一台设备加载。",
    ],
}


def measure(title, lines):
    facts = [x[1:] for x in lines if x.startswith("*")]
    with pdf.open() as doc:
        page = doc.new_page()
        write(page, 40, 52, title, 18)
        for i, line in enumerate(lines):
            write(page, 40, 95 + 36 * i, line.lstrip("*"), 11)
        doc.subset_fonts()
        _, outputs, report = checked_generate(
            doc.tobytes(),
            options=StudyOptions(True, True, True, True),
            profile=Profile(compression="focus"),
        )
    study = report["study"]
    quotes = [q["text"] for q in study["evidence"] if q["kind"] == "summary"]
    with pdf.open(stream=outputs["concise"].data) as doc:
        body = compact(
            "".join(
                doc[i].get_text()
                for i in range(len(report["outputs"]["concise"]["origins"]))
            )
        )
    missing = [x for x in facts if compact(x) not in body]
    return {
        "title": title,
        "split": "regression" if title in CASES else "holdout",
        "facts": facts,
        "missing_from_body": missing,
        "missing_from_summary": [
            x for x in facts if not any(compact(x) in compact(q) for q in quotes)
        ],
        "quotes": quotes,
        "terms": study["terms"],
        "cards": study["cards"],
        "cuts": len(study["removed"]),
    }


if __name__ == "__main__":
    results = [measure(title, lines) for title, lines in (CASES | HOLDOUT).items()]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if any(r["missing_from_summary"] for r in results if r["title"] in CASES):
        raise SystemExit("Outcome or caveat missing in regression set")
    if any(
        r["missing_from_body"] or not r["cards"] or not r["quotes"] for r in results
    ):
        raise SystemExit(1)

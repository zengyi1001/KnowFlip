"""Local, labelled deletion regression set. Evaluate actual PDF output and restoration."""

import json

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout, write
from paperflow.profile import Profile
from paperflow.quality import compact
from paperflow.study import StudyOptions

# A leading minus marks a cut in both modes. A tilde marks a focus-only cut.
# Cases are for development, not an independent estimate of performance.
CASES = {
    "Sediment transport": (
        "~This chapter outlines sediment transport.",
        "A gravel bed separates the estuary from the upper catchment.",
        "We monitored three sites for eight years.",
        "For example, grain size fell sharply downstream.",
        "The difference disappeared during winter.",
        "This section reviews sediment transport under extreme pressure.",
    ),
    "声学特征": (
        "~本节将简要介绍声学特征。",
        "观察员在每个测点连续记录环境噪声。",
        "例如，低频信号在夜间出现明显波动。",
        "本节将介绍不同样本按频率排序的方式。",
        "研究发现各测点的振幅存在差异。",
    ),
    "Museum collections": (
        "The museum houses a collection of antique navigational instruments.",
        "Each display case contains one of the original drawings.",
        "~As previously noted, the museum houses a collection of antique navigational instruments.",
        "As previously noted, the museum houses a collection of modern navigational instruments.",
        "The exhibition includes signed photographs of the original crew.",
    ),
    "植物群落": (
        "沿海平原的天然植被中分布着大面积耐盐灌木林。",
        "每个采样点均有专人登记植被类型。",
        "~如前所述，沿海平原的天然植被中分布着大面积耐盐灌木林。",
        "如前所述，内陆平原的天然植被中分布着大面积耐盐灌木林。",
        "实验表明，盐度是影响多样性的关键因素。",
    ),
    "Water monitoring": (
        "We compared two sensors across the coastal network.",
        "The inlet filter traps suspended particles before each independent reading.",
        "-The paper is organized as follows.",
        "Our results show a reduction in calibration error by 16%.",
        "For example, the filter failed in salt water.",
        "The improvement disappeared at low tide.",
    ),
    "Rail operations": (
        "We measured passenger flows at twelve stations.",
        "Station managers control access to each platform during the morning rush.",
        "-We now turn to the next section.",
        "We find that waiting times fell by 22% on weekdays.",
        "The improvement does not extend to weekends.",
        "For example, queues persist near the central market.",
        "These queues explain the difference between routes.",
    ),
    "光学测量": (
        "本文比较两种成像方案。",
        "研究人员保留每次曝光前的背景信号。",
        "每台相机配备独立的滤光片。",
        "-本文的其余部分安排如下。",
        "实验结果表明，平均误差降低了百分之十。",
        "例如，强光下的样本未达到要求。",
        "这一结论仅适用于室内。",
    ),
    "Field surveys": (
        "We present a survey of stream habitats across four provinces.",
        "Observers inspect the river bank before entering the channel.",
        "A second observer records the position of each nest.",
        "The observer logs the direction of flow at every crossing.",
        "The monitoring team marks each point with a metal tag.",
        "The search covers the entire width of the channel.",
        "We find that nesting density increased by 13%.",
        "The increase was limited to the eastern valley.",
        "-We will now proceed to the next chapter.",
    ),
    "Transit planning": (
        "We compared commuting patterns across the region.",
        "We discuss three approaches to commuting, from least expensive to most reliable.",
        "The eastern corridor showed an increase in demand of 17%.",
        "-We now move on to the following section.",
        "For example, cycling accounted for only a fraction of winter trips.",
        "The study excludes commuters working outside the region.",
        "The difference disappeared after the holiday period.",
    ),
    "Archives": (
        "We compared the catalogues of regional museums.",
        "The inventory lists damaged books separately from the rest of the collection.",
        "-The rest of this paper is organised as follows.",
        "The archive contains additional records from a separate donor.",
        "These records account for the increase in titles.",
        "We find that catalogue coverage increased by 14%.",
    ),
    "Collection routes": (
        "The curators give maps to the archivists.",
        "The archivists send maps to the collectors.",
        "~In other words, the curators give maps to the archivists, and the archivists send maps to the collectors.",
        "In other words, the archivists give maps to the curators.",
        "For example, the collectors own the original sketches.",
        "The catalogue lists every transaction.",
    ),
    "沿海地形": (
        "东部沿海的低地分布着大片天然盐沼。",
        "山脊北侧的林地紧邻古老的河床。",
        "~换句话说，东部沿海的低地分布着大片天然盐沼，山脊北侧的林地紧邻古老的河床。",
        "换句话说，西部沿海的低地分布着大片天然盐沼。",
        "例如，数条支流穿过北部林地。",
        "一般来说，浅滩集中在支流的入海口。",
        "我们调查了沿岸的自然植被。",
    ),
    "River crossings": (
        "The bridge connects remote villages on the northern shore.",
        "~In other words, the bridge connects remote villages on the northern shore.",
        "In other words, the bridge connects remote villages on the northeastern shore.",
        "In practice, the ferry serves the outer islands.",
        "For instance, the southern route crosses a narrow strait.",
        "We measured traffic at the terminal.",
    ),
    "Weather stations": (
        "The two stations cover the same valley in the summer.",
        "~Cedar and Linden differ in two respects.",
        "First, Cedar records humidity whereas Linden records pressure.",
        "Second, Linden operates at night whereas Cedar closes at sunset.",
        "The records are incomplete during winter storms.",
    ),
    "Survey contrast": (
        "Atlas and Beacon monitor the same river.",
        "Atlas and Beacon differ in two ways.",
        "First, Atlas samples the coast whereas Beacon covers the hills.",
        "Second, Atlas and Beacon use boats whereas Grove uses aircraft.",
        "The coverage changes when the river freezes.",
    ),
    "观测方案": (
        "研究人员比较两组样本的土壤测温误差。",
        "~本文考虑了两种方式来实现土壤测温：接触测温和红外测温。",
        "在接触测温中，探头直接接触土壤表面。",
        "另一种红外测温中，探头与土壤表面保持固定距离。",
        "这两种方法均不适用于积雪覆盖的区域。",
    ),
    "地形调查": (
        "研究人员记录了山地河流两岸的海拔。",
        "我们介绍两种方案：平地采样和山地采样。",
        "在山地采样中，观察员沿等高线布置样方。",
        "在平地采样中，观察员使用随机生成的坐标。",
        "采样仅限于晴天。",
    ),
    "Archive storage": (
        "The curators store the drawings in wooden cases.",
        "In other words, the curators store the drawings in wooden cases.",
        "The same cases also house the collection of maps.",
        "The conservators usually handle the maps with gloves.",
        "We recorded the dimensions of every case.",
    ),
}


def trial(title, rows, mode):
    rows = tuple(
        ("-" if mode == "focus" else "") + row[1:] if row.startswith("~") else row
        for row in rows
    )
    with pdf.open() as doc:
        page = doc.new_page(width=650, height=720)
        write(page, 32, 48, title, 18)
        for i, row in enumerate(rows):
            write(page, 32, 100 + i * 15, row.removeprefix("-"), 11)
        doc.subset_fonts()
        data = doc.tobytes()

    def convert(keep=()):
        _, outputs, report = checked_generate(
            data,
            Layout(originals=False),
            options=StudyOptions(concise=True),
            profile=Profile(compression=mode, keep=keep),
        )
        with pdf.open(stream=outputs["concise"].data) as result:
            body = compact(
                "".join(p.get_text(clip=pdf.Rect(0, 34, 320, 497)) for p in result)
            )
        return body, report["study"]["removed"]

    body, cuts = convert()
    restored, remaining = convert(tuple(row["id"] for row in cuts))
    expected = {compact(row[1:]) for row in rows if row.startswith("-")}
    required = {compact(row) for row in rows if not row.startswith("-")}
    actual = {compact(row["text"]) for row in cuts}

    def expected_body(removed):
        return compact(
            title
            + "".join(
                row.removeprefix("-")
                for row in rows
                if compact(row.removeprefix("-")) not in removed
            )
        )

    if remaining or restored != expected_body(set()):
        raise AssertionError(f"{title}: restoration failed")
    if body != expected_body(actual) or len(cuts) != len(actual):
        raise AssertionError(f"{title}: removal log and output differ")
    return {
        "expected_cuts": len(expected),
        "correct_cuts": len(expected & actual),
        "unexpected_cuts": len(actual - expected),
        "required": len(required),
        "missing_required": sum(t not in body for t in required),
        "restored": len(cuts),
    }


if __name__ == "__main__":
    results = {
        mode: {title: trial(title, rows, mode) for title, rows in CASES.items()}
        for mode in ("safe", "focus")
    }
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if any(
        row["missing_required"]
        or row["unexpected_cuts"]
        or row["correct_cuts"] != row["expected_cuts"]
        for series in results.values()
        for row in series.values()
    ):
        raise SystemExit("Deletion regression: inspect the per-case counts")

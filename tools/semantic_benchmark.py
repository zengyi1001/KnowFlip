"""Opt-in local model check. Synthetic paired excerpts, no PDF or remote provider."""

import json
from collections import Counter

from paperflow import Block, SourceAnchor
from paperflow.semantic import select_cuts, verify_cuts
from paperflow.study import Plan, classify, context_rows

# Test the semantic stage alone, holding the first sentence fixed as evidence.
# Each pair has the same topic. Only the first variant is redundant.
CASES = [
    (
        "transport",
        "The buses carry local residents across the city every morning.",
        "Every morning the buses carry local residents across the city.",
        "Every evening the buses carry local residents across the city.",
    ),
    (
        "ecology",
        "Young seals gather along the northern shore during winter.",
        "During winter young seals gather along the northern shore.",
        "Young seals gather along the northern shore to avoid predators.",
    ),
    (
        "training",
        "Each training batch contained approximately twenty thousand tokens.",
        "Each training batch held roughly twenty thousand tokens.",
        "Training batches grouped sentence pairs by approximate sequence length.",
    ),
    (
        "astronomy",
        "The telescope records the brightness of nearby stars every hour.",
        "Every hour the telescope records the brightness of nearby stars.",
        "The telescope records the brightness of nearby stars every hour at night.",
    ),
    (
        "sampling",
        "研究团队每周在河口采集一次水样。",
        "每周研究团队在河口采集一次水样。",
        "研究团队每周在河口采集一次水样并测定盐度。",
    ),
    (
        "storage",
        "观测站将每日气温记录保存在本地数据库中。",
        "每日气温记录由观测站保存在本地数据库中。",
        "观测站将每日气温记录保存在远程数据库中。",
    ),
]


def run():
    totals = Counter()
    results = []
    for name, evidence, repeat, novel in CASES:
        for expected, candidate in ((True, repeat), (False, novel)):
            blocks = tuple(
                Block(
                    str(i),
                    "paragraph",
                    text,
                    (str(i),),
                    SourceAnchor(1, (10, 10 + i * 20, 400, 25 + i * 20)),
                )
                for i, text in enumerate((evidence, candidate))
            )
            plan = Plan()
            plan.decisions = {s.uid: classify(s) for s, _, _ in context_rows(blocks)}
            plan.reserved.add("0:1")
            plan.chapters.append({})
            plan.chapter_ids.append(tuple(plan.decisions))
            select_cuts(blocks, plan, ())
            stats = plan.semantic_stats
            if stats["status"] != "complete":
                raise SystemExit(
                    "本地语义服务未完成评测，请检查 PAPERFLOW_LOCAL_PORT 和服务状态。"
                )
            if not verify_cuts(blocks, plan):
                raise RuntimeError("来源核对失败")
            for key in ("calls", "submitted", "prompt_tokens", "completion_tokens"):
                totals[key] += stats[key]
            totals["suggested"] += stats["suggested"]
            removed = "1:1" in plan.removed
            totals["correct_cuts" if expected else "unexpected_cuts"] += int(removed)
            results.append(
                {
                    "case": name,
                    "expected_cut": expected,
                    "submitted": stats["submitted"],
                    "removed": removed,
                }
            )
    return {"pairs": len(CASES), "totals": dict(totals), "results": results}


if __name__ == "__main__":
    report = run()
    print(json.dumps(report, indent=2))
    if report["totals"]["unexpected_cuts"] or not report["totals"]["correct_cuts"]:
        raise SystemExit(1)

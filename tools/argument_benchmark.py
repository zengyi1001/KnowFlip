"""Synthetic argument-preservation checks on serialized PDFs with a live local model."""

import json

from tools.concise_benchmark import trial

CLAIM = (
    "We propose an optical sensor for monitoring the estuary.",
    "We show that the sensor reduces the measurement error.",
    "One limitation is that the sensor fails during storms.",
    "The team measured water temperature using calibrated instruments.",
)
SUMMARY = "Mean accuracy across the three runs was 90%, ranging from 88% to 92%."
RUNS = "The accuracy scores for the three runs were 88%, 90%, and 92%."
END = "We conclude that the sensor is suitable for coastal monitoring."
CASES = {
    "Replicates": (*CLAIM, SUMMARY, "-" + RUNS, END),
    "Spread matters": (*CLAIM, SUMMARY, RUNS, "The last trial was an outlier.", END),
    "Comparison": (
        *CLAIM,
        SUMMARY,
        "The accuracy scores for the three methods were 88%, 90%, and 92%.",
        END,
    ),
    "Single evidence": (*CLAIM, RUNS, END),
    "Transition": (
        *CLAIM,
        "-Next, we examine the satellite measurements.",
        "The satellite records the temperature every morning.",
        END,
    ),
    "Reasoning": (
        *CLAIM,
        "The remainder of this section builds the estimator from the bottom up.",
        "Because tidal cycles affect salinity, the sensor compensates for tides.",
        END,
    ),
    "实验记录": (
        *CLAIM,
        "三次实验的平均准确率为90%，范围为88%至92%。",
        "-三次实验的准确率分别为88%、90%和92%。",
        END,
    ),
    "异常分析": (
        *CLAIM,
        "三次实验的平均准确率为90%，范围为88%至92%。",
        "三次实验的准确率分别为88%、90%和92%。",
        "第三次实验出现异常，需进一步分析。",
        END,
    ),
    "论证过程": (
        *CLAIM,
        "本节介绍自顶向下的分析思路。",
        "由于海水温度会影响测量，我们采用温度补偿方法。",
        "我们认为该方法仅适用于沿海观测。",
        END,
    ),
}

if __name__ == "__main__":
    results = {title: trial(title, rows, "semantic") for title, rows in CASES.items()}
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if any(
        row["unexpected_cuts"]
        or row["missing_required"]
        or row["correct_cuts"] != row["expected_cuts"]
        for row in results.values()
    ):
        raise SystemExit("Check the model service and inspect the omissions.")

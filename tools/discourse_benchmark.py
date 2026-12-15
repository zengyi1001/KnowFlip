"""Live local model check. Only the remote chapter changes between editions."""

import json

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout, write
from paperflow.profile import Profile
from paperflow.quality import compact
from paperflow.study import StudyOptions
from tools.argument_benchmark import CLAIM, END, RUNS, SUMMARY


def source(last):
    sections = (
        (
            "1 Results",
            (
                *CLAIM,
                SUMMARY,
                RUNS,
                "The observer recorded temperatures on paper.",
                END,
            ),
        ),
        (
            "2 Discussion",
            (
                "Environmental factors require further work.",
                "Weather conditions varied during the survey.",
                "The region is prone to severe storms.",
                "We measured wind speed every morning.",
                last,
                END,
            ),
        ),
    )
    with pdf.open() as doc:
        for title, body in sections:
            page = doc.new_page(width=660, height=720)
            write(page, 36, 50, title, 17)
            for i, text in enumerate(body):
                write(page, 36, 94 + i * 26, text, 11)
        doc.subset_fonts()
        return doc.tobytes()


def check(last, dependent):
    _, outputs, report = checked_generate(
        source(last),
        Layout(originals=False),
        options=StudyOptions(concise=True),
        profile=Profile(compression="semantic"),
    )
    view = report["study"]["paper_map"]
    stats = report["models"]["semantic"]
    if (
        stats["status"] != "complete"
        or view["represented"] != 2
        or not view["model_selected"]
    ):
        raise RuntimeError("Check local model service and chapter coverage.")
    with pdf.open(stream=outputs["concise"].data) as doc:
        text = compact("".join(p.get_text(clip=pdf.Rect(0, 34, 320, 497)) for p in doc))
    if any(compact(t) not in text for t in (*CLAIM, SUMMARY, last, END)):
        raise AssertionError("Lost required argument or aggregate evidence.")
    if (compact(RUNS) in text) != dependent:
        raise AssertionError("Incorrect decision on replicate measurements.")
    cuts = [r["text"] for r in report["study"]["removed"]]
    if cuts != ([] if dependent else [RUNS]):
        raise AssertionError("Unexpected removal log.")
    if dependent and not any(
        r["id"].startswith("p1-") and r["needed_by"].startswith("p2-")
        for r in view["dependencies"]
    ):
        raise AssertionError("Missing link to the later chapter.")
    return {
        "retained_runs": dependent,
        "calls": stats["calls"],
        "dependencies": view["dependencies"],
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "independent": check(
                    "The observer also recorded the tide each morning.", False
                ),
                "dependent": check(
                    "The second trial was an outlier and determines our conclusion.",
                    True,
                ),
            },
            indent=2,
        )
    )

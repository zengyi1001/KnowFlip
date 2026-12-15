"""Measure actual page savings on one local PDF, with annotations disabled."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from paperflow.application import checked_generate
from paperflow.parser import MAX_BYTES
from paperflow.profile import Profile
from paperflow.study import StudyOptions

if __package__:
    from .evaluate_pdf import normalize, pages, source_body
else:
    from evaluate_pdf import normalize, pages, source_body


def check_restoration(source, removed):
    """Re-run the local focus profile with every cut restored and proofs visible."""
    if not removed:
        return {"restored_sentences": 0, "checked_pages": 0, "checked_crops": 0}
    ids = tuple(row["id"] for row in removed)
    _, outputs, report = checked_generate(
        source,
        options=StudyOptions(concise=True),
        profile=Profile(compression="focus", keep=ids),
    )
    study = report["study"]
    if (
        study["removed"]
        or len(set(ids)) != len(ids)
        or set(study["restored"]) != set(ids)
    ):
        raise ValueError("Restored sentence IDs do not match the focus cuts")
    left, right = (report["outputs"][name] for name in ("reading", "concise"))
    if (
        left["origins"] != right["origins"]
        or left.get("continuations", {}) != right.get("continuations", {})
        or left["crop_areas"] != right["crop_areas"]
        or left["script_runs"] != right["script_runs"]
    ):
        raise ValueError("Restoration changed pagination, images or scripts")
    count = len(left["origins"])
    bodies = []
    with TemporaryDirectory() as folder:
        for name in ("reading", "concise"):
            path = Path(folder) / (name + ".pdf")
            path.write_bytes(outputs[name].data)
            raw = pages(path, "-l", count, "-x", 0, "-y", 34, "-W", 320, "-H", 460)
            bodies.append([normalize(text) for text in raw])
        by_page = source_body(path, right, raw)
    if len(bodies[0]) != count or bodies[0] != bodies[1]:
        raise ValueError("Restored PDF text differs from the reading edition")
    for row in removed:
        if by_page.get(row["page"], "").count(normalize(row["text"])) != row.get(
            "occurrences", 1
        ):
            raise ValueError("Cannot locate the restored sentence on its source page")
    return {
        "restored_sentences": len(ids),
        "checked_pages": count,
        "checked_crops": left["verified_crops"],
    }


def measure(source, *, verify_restoration=False):
    rows = {}
    original = None
    previous = None
    for label, mode, fold in (
        ("safe", "safe", False),
        ("focus", "focus", False),
        ("focus_fold", "focus", True),
    ):
        started = perf_counter()
        _, outputs, report = checked_generate(
            source,
            options=StudyOptions(concise=True),
            profile=Profile(compression=mode, fold=fold),
        )
        elapsed = perf_counter() - started
        del outputs
        study = report["study"]
        stats = study["compression"]
        baseline = (stats["reading_body_pages"], study["body_chars"])
        if original is not None and original != baseline:
            raise ValueError("Baseline changed between trials")
        original = baseline
        cuts = [row["id"] for row in study["removed"]]
        if fold and cuts != previous:
            raise ValueError("Proof folding changed the deletion plan")
        previous = cuts
        if label == "focus":
            focus_cuts = study["removed"]
        coverage = study["decision_coverage"]
        levels = study["levels"]
        candidates = levels.get("P2", 0) + levels.get("P3", 0)
        if (
            sum(levels.values()) != coverage["classified"]
            or candidates < len(cuts)
            or sum(
                coverage[k]
                for k in ("classified", "outside_chapters", "filtered", "unaligned")
            )
            != coverage["total"]
        ):
            raise ValueError("Sentence inventory is inconsistent")
        rows[label] = {
            **stats,
            "sentence_counts": {
                **coverage,
                "protected": coverage["classified"] - candidates,
                "candidates": candidates,
                "candidates_retained": candidates - len(cuts),
            },
            "decision_reasons": study["decision_reasons"],
            "deleted_sentences": len(cuts),
            "deleted_percent": study["reduction_percent"],
            "proofs": len(study.get("proofs", [])),
            "seconds": round(elapsed, 2),
            "issues": [x["code"] for x in report["issues"]],
        }
    result = {
        "trials": rows,
        "extra_pages_saved_by_folding": rows["focus"]["concise_body_pages"]
        - rows["focus_fold"]["concise_body_pages"],
    }
    if verify_restoration:
        result["restoration"] = check_restoration(source, focus_cuts)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument(
        "--verify-restoration",
        action="store_true",
        help="Restore focus cuts and compare PDF bodies with Poppler",
    )
    args = parser.parse_args()
    with args.source.open("rb") as handle:
        print(
            json.dumps(
                measure(
                    handle.read(MAX_BYTES + 1),
                    verify_restoration=args.verify_restoration,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )

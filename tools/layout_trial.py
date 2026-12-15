"""Offline layout experiments. Predictions contain geometry, never paper text."""

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from .layout_engines import DoclingLayout, Native, PPLayout
from .real_benchmark import MANIFEST


def peak_memory():
    if sys.platform not in ("linux", "darwin"):
        return None
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024**2 if sys.platform == "darwin" else 1024), 1)


def run(cases, sources, engine):
    for case in cases:
        entry = {"id": case["id"], "sha256": case["sha256"]}
        stage = "source"
        try:
            data = (sources / (case["id"] + ".pdf")).read_bytes()
            if hashlib.sha256(data).hexdigest() != case["sha256"]:
                raise ValueError("Source hash mismatch")
            stage = "predict"
            start = perf_counter()
            pages = engine.predict(data)
            if len(pages) != case["pages"]:
                raise ValueError("Wrong page count")
            entry.update(
                seconds=round(perf_counter() - start, 4),
                pages=[[asdict(r) for r in p] for p in pages],
            )
        except Exception as exc:  # noqa: BLE001 - isolate third-party failures per paper
            # A failed case must remain in the denominator. Do not echo parser
            # exceptions that could include source content or private paths.
            entry.update(failure=stage, error=type(exc).__name__)
        yield entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("native", "pp", "docling"), required=True)
    parser.add_argument("--sources", required=True, type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if (args.engine != "native") != (args.model is not None):
        parser.error("Supply --model only for pp or docling")
    if args.output.exists():
        parser.error("Choose a new output path")
    cases = json.loads(MANIFEST.read_text())
    start = perf_counter()
    engine = (
        Native()
        if args.engine == "native"
        else {"pp": PPLayout, "docling": DoclingLayout}[args.engine](args.model)
    )
    report = {
        "schema": 1,
        "engine": engine.name,
        "settings": engine.settings,
        "load_seconds": round(perf_counter() - start, 4),
        "documents": [],
    }
    for item in run(cases, args.sources, engine):
        report["documents"].append(item)
        print(item["id"], item.get("failure", item.get("seconds")), flush=True)
    report["peak_mib"] = peak_memory()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(report, f, allow_nan=False)
    return int(any("failure" in d for d in report["documents"]))


if __name__ == "__main__":
    sys.exit(main())

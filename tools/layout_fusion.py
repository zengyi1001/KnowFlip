"""Project semantic roles onto fixed native boxes in an offline ablation.

No probe coordinates, answers, source text or reading order are inputs to voting.
The output is for layout_score only, never for the production renderer.
"""

import argparse
import json
from collections import Counter
from pathlib import Path
from time import perf_counter

from .layout_engines import Region
from .layout_score import ROLES
from .layout_trial import peak_memory

ROLE = {label: role for role, labels in ROLES.items() for label in labels}
MIN_COVERAGE = 0.7


def vote(native, regions):
    """Allow one visual paragraph to own multiple native fragments.

    Explicit nested inline math annotations are not paragraph classifications.
    An unsupported outer type or competing role forces abstention.
    """
    x, y, r, b = native.box
    area = (r - x) * (b - y)
    roles = set()
    for item in regions:
        if item.label == "inline_formula":
            continue
        x0, y0, x1, y1 = item.box
        overlap = max(0, min(r, x1) - max(x, x0)) * max(0, min(b, y1) - max(y, y0))
        if overlap >= area * MIN_COVERAGE:
            roles.add(ROLE.get(item.label))
    return next(iter(roles)) if len(roles) == 1 else None


def project(page, others, counts):
    output = []
    for raw in page:
        region = Region(**raw)
        roles = {vote(region, boxes) for boxes in others}
        label = region.label
        if label not in ROLE and label not in ("encoding_crop", "facsimile"):
            counts["excluded"] += 1
        elif None in roles:
            counts["abstained"] += 1
        elif len(roles) != 1:
            counts["conflict"] += 1
        elif (chosen := next(iter(roles))) == ROLE.get(label):
            counts["confirmed"] += 1
        else:
            counts["changed"] += 1
            label = chosen
        output.append({**raw, "label": label})
    return output


def fuse(native, providers):
    inputs = [native, *providers]
    names = [p["engine"] for p in inputs]
    if names[0] != "paperflow" or not providers or len(names) != len(set(names)):
        raise ValueError("Expected native and independent visual predictions")
    ids = [d["id"] for d in native["documents"]]
    indexed = []
    for source in inputs:
        docs = source["documents"]
        mapping = {d["id"]: d for d in docs}
        if (
            source["schema"] != 1
            or len(ids) != len(mapping)
            or len(mapping) != len(docs)
            or set(ids) != mapping.keys()
        ):
            raise ValueError("Missing or duplicate documents")
        indexed.append(mapping)
    counts = Counter()
    results = []
    for key in ids:
        base, *others = [p[key] for p in indexed]
        if any(d["sha256"] != base["sha256"] for d in others):
            raise ValueError("Source hashes differ")
        if "failure" in base:
            results.append(base)
            continue
        if any("failure" in d for d in others):
            counts["fallback_documents"] += 1
            results.append({**base, "seconds": 0})
            continue
        start = perf_counter()
        pages = []
        for page, *candidates in zip(
            base["pages"], *(d["pages"] for d in others), strict=True
        ):
            votes = [[Region(**r) for r in p] for p in candidates]
            pages.append(project(page, votes, counts))
        results.append({**base, "pages": pages, "seconds": perf_counter() - start})
    return {
        "schema": 1,
        "engine": "projection-" + "-".join(names[1:]),
        "settings": {
            "inputs": {p["engine"]: p["settings"] for p in inputs},
            "coverage": MIN_COVERAGE,
            "counts": dict(counts),
            "timing": "projection only, excludes provider inference",
        },
        "documents": results,
        "load_seconds": 0,
        "peak_mib": peak_memory(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path)
    parser.add_argument("providers", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = fuse(
        json.loads(args.native.read_bytes()),
        [json.loads(p.read_bytes()) for p in args.providers],
    )
    with args.output.open("x") as f:
        json.dump(result, f, allow_nan=False)
    print(result["settings"]["counts"])


if __name__ == "__main__":
    main()

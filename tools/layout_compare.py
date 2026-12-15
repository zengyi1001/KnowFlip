"""Paired diagnostic, not a production selector. Only compare identical labels."""

import argparse
import json
from collections import Counter
from pathlib import Path


def observations(report):
    values = {}
    for doc in report["documents"]:
        for page in doc["pages"]:
            for kind in ("roles", "probe_pairs", "phrase_pairs"):
                for row in page.get(kind, []):
                    target = row["point"] if kind == "roles" else tuple(row["pair"])
                    key = (kind, doc["id"], page["page"], target)
                    if key in values:
                        raise ValueError("Duplicate observation")
                    values[key] = row["state"]
    return values


def compare(baseline, candidate):
    if any(
        baseline[key] != candidate[key]
        for key in ("schema", "labels_sha256", "role_mapping", "pages")
    ):
        raise ValueError("Incompatible evaluations")
    left, right = observations(baseline), observations(candidate)
    if not left or left.keys() != right.keys():
        raise ValueError("Different observation sets")
    totals = {kind: Counter() for kind in ("roles", "probe_pairs", "phrase_pairs")}
    differences = []
    for key, before in left.items():
        kind, document, page, target = key
        after = right[key]
        success = "matched" if kind == "roles" else "ordered"
        if before == success and after == success:
            group = "both"
        elif before == success:
            group = "baseline_only"
        elif after == success:
            group = "candidate_only"
        else:
            group = "neither"
        totals[kind][group] += 1
        if before != after:
            differences.append(
                {
                    "id": document,
                    "page": page,
                    "kind": kind,
                    "target": target,
                    "before": before,
                    "after": after,
                }
            )
    return {
        "baseline": baseline["engine"],
        "candidate": candidate["engine"],
        "labels_sha256": baseline["labels_sha256"],
        "paired": totals,
        "differences": differences,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = compare(
        json.loads(args.baseline.read_bytes()), json.loads(args.candidate.read_bytes())
    )
    with args.output.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result["paired"]))


if __name__ == "__main__":
    main()

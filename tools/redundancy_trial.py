"""Offline retrieval experiment. Reports source IDs and scores, never edits a paper."""

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

from paperflow import Paper
from paperflow.study import chapters, classify, ranked, terms

from .entailment_probe import CASES, compare, scorer


def sentences(paper, report):
    if (
        not paper.source_hash
        or report["source_sha256"] != paper.source_hash
        or report["rewritten"]
    ):
        raise ValueError("Mismatched or rewritten edition")
    paper = replace(
        paper,
        blocks=tuple(
            b
            for b in paper.blocks
            if b.kind not in {"summary", "overview", "vocabulary"}
        ),
    )
    outline = [(r["level"], r["title"], r["page"]) for r in report["bookmarks"]]
    removed = {r["id"] for r in report["study"]["removed"]}
    section = 0
    for chapter in chapters(paper, outline):
        section += 1
        rows = defaultdict(list)
        for s in ranked(chapter)[0]:
            if (
                s.uid not in removed
                and re.fullmatch(r"[A-Za-z].{35,360}[.?!]", s.text)
                and not re.search("[一-鿿]", s.text)
            ):
                rows[s.block.id].append(s)
        for block in chapter:
            if block.kind == "heading":
                section += 1
            for s in sorted(rows[block.id], key=lambda row: row.index):
                yield section, s


def retrieve(rows):
    """Both windows use the same binary TF-IDF vectors and top-one cutoff."""
    keys = [set(terms(s.text)) for _, s in rows]
    freq = Counter(k for words in keys for k in words)
    weights = {
        k: (1 + math.log((1 + len(rows)) / (1 + n))) ** 2 for k, n in freq.items()
    }
    norm = [math.sqrt(math.fsum(weights[k] for k in words)) for words in keys]
    postings = defaultdict(list)
    for i, words in enumerate(keys):
        common = Counter(j for k in words for j in postings[k])
        for k in words:
            postings[k].append(i)
        best = {}
        for j, n in common.items():
            if n < 2:
                continue
            score = math.fsum(weights[k] for k in words & keys[j]) / (norm[i] * norm[j])
            if score < 0.25:
                continue
            for scope in ("document", "local"):
                if scope == "local" and (i - j > 8 or rows[i][0] != rows[j][0]):
                    continue
                best[scope] = max(best.get(scope, (-1, -1)), (score, j))
        for score, j in sorted(set(best.values())):
            yield j, i, score, [k for k, v in best.items() if v == (score, j)]


def trial(folder, score):
    paper = Paper.from_json((folder / "reading.json").read_text())
    report = json.loads((folder / "study.quality.json").read_bytes())
    rows = list(sentences(paper, report))
    study = report["study"]
    evidence = {r["id"] for r in study["evidence"]}
    pairs = []
    for j, i, similarity, scopes in retrieve(rows):
        a, b = rows[j][1], rows[i][1]
        result = compare(score, a.text, b.text)
        pairs.append(
            {
                "prior": a.uid,
                "candidate": b.uid,
                "scopes": scopes,
                "cross_section": rows[j][0] != rows[i][0],
                "similarity": similarity,
                "characters": len(b.text),
                "level": classify(b)[0],
                "evidence": b.uid in evidence,
                **result,
            }
        )
    return {
        "sha256": paper.source_hash,
        "sentences": len(rows),
        "coverage": study["decision_coverage"],
        "levels": study["levels"],
        "removed": len(study["removed"]),
        "pairs": pairs,
    }


def summarize(pairs):
    out = {}
    for scope in ("local", "document"):
        selected = [p for p in pairs if scope in p["scopes"]]
        forward = [p for p in selected if p["forward"] >= 0.9]
        both = [p for p in forward if p["reverse"] >= 0.9]
        out[scope] = {
            "candidates": len(selected),
            "one_way": len(forward),
            "both": len(both),
            "cross_section": sum(p["cross_section"] for p in both),
            "protected_or_evidence": sum(
                p["level"] == "P0" or p["evidence"] for p in both
            ),
            "flagged_characters": sum(p["characters"] for p in both),
        }
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("model", "index", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output file")
    score = scorer(args.model)
    docs = {}
    for key, path in json.loads(args.index.read_bytes()).items():
        doc = trial(Path(path).parent, score)
        if any(d["sha256"] == doc["sha256"] for d in docs.values()):
            raise ValueError("Repeated input")
        docs[key] = doc
        print(key, doc["sentences"], len(doc["pairs"]), flush=True)
    controls = {
        name: {k: compare(score, a, s) for k, s in (("paraphrase", b), ("changed", c))}
        for name, (a, b, c) in CASES.items()
    }
    summary = summarize([p for d in docs.values() for p in d["pairs"]])
    print(summary)
    with args.output.open("x") as f:
        json.dump(
            {"documents": docs, "controls": controls, "summary": summary}, f, indent=2
        )


if __name__ == "__main__":
    main()

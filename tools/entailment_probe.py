"""Optional offline experiment. Can entailment scores alone identify redundant prose?"""

import argparse
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

# Premise, paraphrase, near miss. No production thresholds depend on this set.
CASES = {
    "roles": (
        "The archivists supplied drawings to the curators.",
        "The curators received drawings from the archivists.",
        "The curators supplied drawings to the archivists.",
    ),
    "direction": (
        "The river flows from the lake to the marsh.",
        "Water travels downstream from the lake into the marsh.",
        "The river flows from the marsh to the lake.",
    ),
    "condition": (
        "The detector works only in darkness.",
        "Darkness is necessary for the detector to work.",
        "The detector works in daylight.",
    ),
    "scope": (
        "Some nests were empty in spring.",
        "At least one nest was empty during spring.",
        "All nests were empty in spring.",
    ),
    "order": (
        "The team scanned the tiles before washing them.",
        "Washing followed the scan of the tiles.",
        "The team washed the tiles before scanning them.",
    ),
    "negation": (
        "The assay did not detect lead.",
        "No lead was detected by the assay.",
        "The assay detected lead.",
    ),
    "uncertainty": (
        "The storm may have damaged the bridge.",
        "Storm damage to the bridge is possible.",
        "The storm damaged the bridge.",
    ),
    "location": (
        "The samples came from the northern shore.",
        "The northern shore was the source of the samples.",
        "The samples came from the northeastern shore.",
    ),
    "association": (
        "Shade was associated with slower growth.",
        "Slower growth correlated with shade.",
        "Shade caused slower growth.",
    ),
    "quantity": (
        "Surveyors inspected sixteen bridges.",
        "Sixteen bridges were inspected by surveyors.",
        "Surveyors inspected sixty bridges.",
    ),
    "exception": (
        "All valleys except the eastern one flooded.",
        "The eastern valley escaped the flood.",
        "All valleys flooded.",
    ),
    "population": (
        "The treatment relieved pain in adult mice.",
        "Adult mice experienced pain relief after treatment.",
        "The treatment relieved pain in young mice.",
    ),
}


def scorer(folder):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    weights = folder / "model_qint8_arm64.onnx"
    tokenizer = folder / "tokenizer.json"
    for path, digest in (
        (weights, "ef41fe8474f6070373f97fbe8362461d55108f387723280fcdb64f8015133db2"),
        (tokenizer, "5124ef2ead1a10a717703bc436de7f353da76d6340e4587719b42b1693707964"),
    ):
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise ValueError(f"Unexpected model file {path.name}")
    tok = Tokenizer.from_file(str(tokenizer))
    tok.no_padding()
    tok.no_truncation()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    session = ort.InferenceSession(
        str(weights), opts, providers=["CPUExecutionProvider"]
    )

    def score(premise, hypothesis):
        pair = tok.encode(premise, hypothesis)
        if len(pair.ids) > 512:
            raise ValueError("Input too long to score without truncation")
        inputs = {
            "input_ids": np.array([pair.ids], dtype=np.int64),
            "attention_mask": np.array([pair.attention_mask], dtype=np.int64),
        }
        logits = session.run(None, inputs)[0][0]
        values = np.exp(logits - logits.max())
        return float(values[1] / values.sum())

    return score


def neighbors(folder):
    """Sample near matches within sections. Never send scores to the cut planner."""
    from paperflow import Paper
    from paperflow.profile import Profile
    from paperflow.study import (
        CONTEXT_ONLY,
        EXAMPLE,
        RECAP,
        UNCERTAIN,
        Plan,
        Sentence,
        StudyOptions,
        chapters,
        classify,
        split,
        study,
        terms,
    )

    report = json.loads((folder / "study.quality.json").read_bytes())
    paper = Paper.from_json((folder / "reading.json").read_text(encoding="utf-8"))
    if (
        report["rewritten"]
        or not paper.source_hash
        or paper.source_hash != report["source_sha256"]
    ):
        raise ValueError("Expected original reading text and matching source hash")
    paper = replace(
        paper,
        blocks=tuple(
            b
            for b in paper.blocks
            if b.kind not in ("vocabulary", "overview", "summary")
        ),
    )
    outline = [(m["level"], m["title"], m["page"]) for m in report["bookmarks"]]
    # Reconstruct a fixed local selection, regardless of the user's study switches.
    plan = Plan()
    study(
        paper,
        StudyOptions(concise=True, flashcards=True, summaries=True),
        outline,
        plan=plan,
        profile=Profile(compression="focus"),
    )
    for chapter in chapters(paper, outline):
        previous = []
        for block in chapter:
            if block.kind == "heading":
                previous.clear()
            if block.kind != "paragraph":
                continue
            for index, text in enumerate(split(block.text)):
                current = Sentence(block, text, index)
                if (
                    current.uid not in plan.decisions
                    or current.uid in plan.removed
                    or not re.fullmatch(r"[A-Za-z].{35,360}[.?!]", text)
                ):
                    continue
                words = set(terms(text))
                if (
                    words
                    and previous
                    and current.uid not in plan.reserved
                    and classify(current)[1]
                    in (UNCERTAIN, CONTEXT_ONLY, RECAP, EXAMPLE)
                ):
                    overlap, prior = max(
                        previous,
                        key=lambda pair: len(pair[0] & words) / len(pair[0] | words),
                    )
                    if overlap & words:
                        yield prior, current
                previous = [*previous[-7:], (words, current)]


def compare(score, left, right):
    return {"forward": score(left, right), "reverse": score(right, left)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--edition",
        type=Path,
        help="Local folder with reading.json and study.quality.json",
    )
    args = parser.parse_args()
    score = scorer(args.folder)
    if args.edition:
        result = [
            {"prior": a.uid, "candidate": b.uid, **compare(score, a.text, b.text)}
            for a, b in neighbors(args.edition)
        ]
    else:
        result = {
            kind: {
                "paraphrase": compare(score, original, good),
                "changed": compare(score, original, bad),
            }
            for kind, (original, good, bad) in CASES.items()
        }
    print(json.dumps(result, indent=2))

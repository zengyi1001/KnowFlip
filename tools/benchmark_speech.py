"""Offline, aggregate-only metrics for timed speech and independent references."""

import argparse
import itertools
import json
import re
import unicodedata
from pathlib import Path


def normalize(text):
    # Preserve names, numeral forms and traditional/simplified differences.
    return "".join(
        c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum()
    )


def distance(reference, hypothesis):
    """Levenshtein distance via the bit-vector recurrence, including insertions."""
    if not reference:
        return len(hypothesis)
    masks = {}
    for i, char in enumerate(reference):
        masks[char] = masks.get(char, 0) | (1 << i)
    score = len(reference)
    high = 1 << (score - 1)
    positive, negative = -1, 0
    for char in hypothesis:
        eq = masks.get(char, 0)
        vertical = eq | negative
        horizontal = (((eq & positive) + positive) ^ positive) | eq
        plus = negative | ~(horizontal | positive)
        minus = positive & horizontal
        score += bool(plus & high) - bool(minus & high)
        plus = (plus << 1) | 1
        minus <<= 1
        positive = minus | ~(vertical | plus)
        negative = plus & vertical
    return score


def metrics(lines, reference=None):
    times = [row[0] for row in lines]
    text = "".join(row[1] for row in lines)
    plain = normalize(text)
    if not plain or any(b < a for a, b in itertools.pairwise(times)):
        raise ValueError("Empty or out-of-order transcript")
    result = {
        "cues": len(lines),
        "characters": len(plain),
        "last_start_s": round(times[-1], 2),
        "largest_start_gap_s": round(
            max((b - a for a, b in itertools.pairwise(times)), default=0), 2
        ),
        "sentence_marks": len(re.findall(r"[。？！?!]|\.(?!\d)", text)),
    }
    if reference is not None:
        target = normalize(reference)
        if not target:
            raise ValueError("Empty reference")
        edits = distance(target, plain)
        result.update(
            reference_characters=len(target),
            edits=edits,
            cer_percent=round(100 * edits / len(target), 2),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcripts", nargs="+", type=Path)
    parser.add_argument(
        "--reference", type=Path, help="Independent plain text in playback order"
    )
    args = parser.parse_args()
    target = args.reference.read_text(encoding="utf8") if args.reference else None
    for index, path in enumerate(args.transcripts, 1):
        data = json.loads(path.read_bytes())
        lines = data if isinstance(data, list) else data["lines"]
        print(json.dumps({"run": index, **metrics(lines, target)}))


if __name__ == "__main__":
    main()

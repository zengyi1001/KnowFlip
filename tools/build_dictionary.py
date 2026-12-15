"""Build the offline glosses from skywind3000/ECDICT (MIT), ecdict.csv."""

import csv
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

source = Path(sys.argv[1])
if (
    hashlib.sha256(source.read_bytes()).hexdigest()
    != "d1ecbdf9ee2b920afb6f430ca6b6bb9f559588cf0dff86e04bd255f9390843cc"
):
    raise ValueError("Expected the ecdict.csv snapshot documented in README.md")

words = {}
with source.open(encoding="utf8", newline="") as stream:
    for row in csv.DictReader(stream):
        word = row["word"]
        if not re.fullmatch("[a-z]{5,28}", word) or "0:" in row["exchange"]:
            continue
        rank = min(int(row[k] or 0) or 999999 for k in ("bnc", "frq"))
        if rank < 6500 or row["oxford"] or int(row["collins"] or 0) >= 3:
            continue
        if rank == 999999 and not row["definition"] and not row["tag"]:
            continue
        glosses = []
        for line in row["translation"].split(r"\n"):
            if "网络" in line or "人名" in line or "地名" in line:
                continue
            line = re.sub(r"\[[^\]]+\]|（[^）]*）|\([^)]*\)|[a-z]+\.", "", line)
            for part in re.split(r"[,，、;；]", line):
                part = part.strip()
                if re.fullmatch(r"[\u4e00-\u9fff]{1,10}", part) and part not in glosses:
                    glosses.append(part)
            if glosses:
                break
        if glosses:
            words[word] = "、".join(glosses[:2])

target = Path(__file__).resolve().parents[1] / "src/paperflow/data/glosses.json.gz"
target.write_bytes(
    gzip.compress(
        json.dumps(words, ensure_ascii=False, sort_keys=True).encode(), mtime=0
    )
)
print(len(words), target.stat().st_size)

"""Run a benchmark case in a child process with a time and memory boundary."""

import json
import sys
from pathlib import Path

from paperflow.application import checked_generate
from paperflow.parser import MAX_BYTES
from paperflow.profile import Profile
from paperflow.report import html_report
from paperflow.study import StudyOptions


def write_case(source, pdf, public):
    options = StudyOptions(
        vocabulary=True, summaries=True, concise=not public, flashcards=True
    )
    with source.open("rb") as handle:
        edition, outputs, report = checked_generate(
            handle.read(MAX_BYTES + 1),
            options=options,
            profile=Profile(compression="safe" if public else "focus"),
        )
    pdf.with_suffix(".quality.json").write_text(json.dumps(report), encoding="utf-8")
    (pdf.parent / "report.html").write_bytes(html_report(report))
    (pdf.parent / "reading.json").write_text(edition.to_json(), encoding="utf-8")
    for name, artifact in outputs.items():
        target = pdf if name == "reading" else pdf.with_suffix(f".{name}.pdf")
        target.write_bytes(artifact.data)


if __name__ == "__main__":
    source, pdf, public = json.load(sys.stdin)
    write_case(Path(source), Path(pdf), public)

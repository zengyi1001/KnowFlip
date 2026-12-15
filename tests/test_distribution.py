import unittest

import pymupdf as pdf

from paperflow.application import checked_generate
from paperflow.mobile import Layout
from paperflow.sample import example
from paperflow.study import StudyOptions


class DistributionTests(unittest.TestCase):
    def test_chapter_stays_with_its_summary(self):
        for size in (11, 13, 15):
            _, outputs, report = checked_generate(
                example(),
                layout=Layout(size=size),
                options=StudyOptions(
                    vocabulary=True, summaries=True, concise=True, flashcards=True
                ),
            )
            for edition in ("reading", "concise"):
                with pdf.open(stream=outputs[edition].data) as doc:
                    pages = [
                        doc[i].get_text()
                        for i in range(len(report["outputs"][edition]["origins"]))
                    ]
                    for label in ("旋臂的结构", "密度波与恒星形成"):
                        page = next(p for p in pages if label in p)
                        remaining = page.split(label, 1)[1]
                        if edition == "reading":
                            self.assertIn("本章要点", remaining)
                            self.assertIn("原文第 1 页  ·", remaining)
                        else:
                            self.assertIn(
                                "在星系盘中" if label == "旋臂的结构" else "一种解释",
                                remaining,
                            )

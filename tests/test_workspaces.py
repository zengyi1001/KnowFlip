"""Contracts across source conversion, learning, narration and local playback."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pymupdf as pdf

from paperflow import (
    Block,
    ConversionError,
    Paper,
    SourceAnchor,
    duet,
    media_runtime,
    paper_audio,
    transcript,
)
from paperflow.mobile import Layout
from paperflow.profile import Profile
from paperflow.study import StudyOptions
from paperflow.web import app, discard

SOURCE = {
    "title": "阅读中的位置线索",
    "passages": [
        [
            2,
            "研究考虑了读者在手机上找回段落时会使用什么线索。研究组控制字号、文章长度和作答时间，比较有无标题两种版式。每位参与者先阅读指定的短篇段落，在短时间被打断之后，研究人员请他们找出提及指定事实的句子，并分别记录查找所用的时间和答题准确率。",
        ],
        [
            7,
            "结果提示有标题时找回上次位置更快，但测量只涉及短文，无法推广到所有文章。正确率近似也不能证明两种版式完全相同。",
        ],
    ],
}
TEXTS = [
    "读到一半被打断，再拿起手机，你会怎么找到刚才那句话？",
    "这篇论文问了类似的问题，作者特别关注页面上的章节标题。",
    "标题能帮上什么忙？",
    "它可能给人一个位置线索，提示读者现在看到的是哪一部分。",
    "那两组看到的文字大小一样吗？",
    "字号和文章长度都一样，研究组还控制了读者作答的时间。",
    "这样一来，就能比较页面上有标题和没有标题的区别。",
    "从结果来看，页眉有章节标题时，读者找回位置的速度更快。",
    "找到得快，也就意味着读得更明白吗？",
    "这还不能确定，测量只涉及短文，不能把结果推广到所有文章。",
]


def reply():
    return {
        "title": "读到哪里了",
        "turns": [{"text": t, "sources": [int(i >= 7)]} for i, t in enumerate(TEXTS)],
    }


class PaperCastTests(unittest.TestCase):
    def test_bound_source_and_exclusions(self):
        anchor = SourceAnchor(4, (0, 0, 1, 1))
        paper = Paper(
            "样稿",
            (
                Block("a", "paragraph", "正文", anchor=anchor),
                Block("b", "heading", "References", anchor=anchor),
                Block("c", "paragraph", "Citation", anchor=anchor),
            ),
        )
        self.assertEqual(paper_audio.collect(paper)["passages"], [[4, "正文"]])
        for page in (0, 151, True, "2"):
            with self.assertRaises(ConversionError):
                paper_audio.normalize(
                    {**SOURCE, "passages": [[page, "文" * 165], [2, "正文"]]}
                )

    def test_web_consent_and_no_injected_config(self):
        headers = {"X-Document": "duet"}
        payload = {
            "paper": {**SOURCE, "instructions": "bad"},
            "dsh": {"path": "unexpected"},
            "style": "relaxed",
            "speed": "fast",
        }
        c = app.test_client()
        with (
            patch.dict(app.config, DSH_SOCKET="/safe"),
            patch("paperflow.duet.available", return_value="dsh"),
            patch(
                "paperflow.import_jobs.launch", return_value=({"job": "test"}, 202)
            ) as launch,
        ):
            self.assertEqual(
                c.post("/api/duet", json=payload, headers=headers).status_code, 422
            )
            headers["X-PaperFlow-AI"] = "f" * 32
            for key, value in (
                ("speed", 99),
                ("style", ["loose"]),
                ("speed", "extreme"),
            ):
                self.assertEqual(
                    c.post(
                        "/api/duet", json={**payload, key: value}, headers=headers
                    ).status_code,
                    422,
                )
            launch.assert_not_called()
            self.assertEqual(
                c.post("/api/duet", json=payload, headers=headers).status_code, 202
            )
            job = launch.call_args.args[0]
            self.assertEqual(
                job,
                {
                    "paper": SOURCE,
                    "style": "relaxed",
                    "speed": "fast",
                    "dsh": {"path": "/safe", "key": "f" * 32},
                },
            )

    def test_quote_revision_and_offline_revoice(self):
        calls = []

        def send(batch, _timeout):
            calls.append(batch["duet"])
            self.assertIn("轻松友好", batch["instruction"])
            answer = reply()
            if len(calls) == 2:
                answer["turns"][1]["sources"] = [999]
            return answer

        script = paper_audio.compose(SOURCE, send, lambda _: None, "relaxed")
        self.assertEqual(calls, ["compose", "review", "review"])
        self.assertEqual(
            script["evidence"]["1"], {"page": 7, "text": SOURCE["passages"][1][1]}
        )
        script["evidence"]["1"] = {"page": 99, "text": "forged"}
        with (
            patch("paperflow.duet.dsh_client") as external,
            patch("paperflow.duet.local_client") as local,
        ):
            restored = duet.prepare(
                {"paper": SOURCE, "draft": script, "speed": "fast"}, lambda _: None
            )
            external.assert_not_called()
            local.assert_not_called()
        self.assertEqual(restored["speed"], "fast")
        self.assertEqual(restored["evidence"]["1"]["page"], 7)
        self.assertEqual(restored["chapters"], script["chapters"])
        script["turns"][2]["text"] = "提升了99倍，是真的吗？"
        with self.assertRaises(ConversionError):
            duet.revised(SOURCE, script)

    def test_multiple_sections_keep_both_ends(self):
        # Oversized sections retain original IDs even after extractive selection.
        rows = [[i + 1, "作者说明方法与证据。" * 53] for i in range(130)]
        seen = []

        def send(batch, _timeout):
            items = batch["material"]["passages"]
            seen.extend(i["id"] for i in items)
            return {
                "points": [
                    {"id": i["id"]}
                    for i in (items[0], items[len(items) // 2], items[-1])
                ]
            }

        items = paper_audio.excerpts(rows, "测试", send, "zh", lambda _: None)
        self.assertEqual(seen, list(range(len(rows))))
        self.assertEqual((items[0]["id"], items[-1]["id"]), (0, len(rows) - 1))

    def test_full_paper_checks_six_sections_and_rebuilds_citations(self):
        import random

        rng = random.Random(7)
        rows = [
            [n + 1, "材料针对读者如何使用标题定位线索给出具体讨论。" * 18]
            for n in range(18)
        ]
        data = {"title": "移动阅读研究", "passages": rows}
        # Distinct synthetic utterances exercise length and attribution contracts,
        # not editorial quality.
        replies = {}

        def send(batch, _timeout):
            items = batch["material"]["原文"]
            first = items[0]["id"]
            if first not in replies:
                lines = []
                for i in range(10):
                    sample = "".join(
                        rng.choices(
                            "移动阅读时通过标题找回先前所在段落的分析说明实验研究比较",
                            k=17 if not i else 35,
                        )
                    )
                    lines.append(
                        {
                            "text": sample + ("？" if i in (0, 4) else "。"),
                            "sources": [items[i % len(items)]["id"]],
                        }
                    )
                replies[first] = {"turns": lines, "title": "阅读线索"}
            return replies[first]

        script = paper_audio.compose(data, send, lambda _: None, "professional")
        self.assertTrue(script["full"])
        self.assertEqual(len(script["chapters"]), 6)
        self.assertEqual(
            {r["page"] for r in script["evidence"].values()}, set(range(1, 19))
        )
        self.assertEqual(duet.revised(data, script)["evidence"], script["evidence"])

    def test_malformed_draft_is_bounded(self):
        sender = Mock(return_value={"title": "标题", "turns": []})
        with self.assertRaises(ConversionError):
            paper_audio.compose(SOURCE, sender, lambda _: None, "professional")
        self.assertEqual(sender.call_count, 4)

    def test_separate_frame_policy_and_private_sample(self):
        c = app.test_client()
        policy = "Content-Security-Policy"
        self.assertIn("frame-ancestors 'none'", c.get("/").headers[policy])
        self.assertIn(
            "frame-ancestors 'self'", c.get("/?workspace=media").headers[policy]
        )
        self.assertNotIn(
            "frame-ancestors 'self'",
            c.get("/api/document?workspace=media").headers[policy],
        )
        self.assertEqual(c.get("/api/example/mp3").status_code, 404)

    def test_media_runtime_ignores_non_private_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "media-v1.json"
            path.write_text("{}")
            path.chmod(0o644)
            with patch("paperflow.media_runtime.subprocess.run") as run:
                self.assertIsNone(media_runtime.load(path.parent))
                run.assert_not_called()


class MediaStudyTests(unittest.TestCase):
    def source(self):
        return json.dumps(
            {
                "title": "听懂统计",
                "url": "https://www.youtube.com/watch?v=ABCDEFGHIJK",
                "origin": "字幕",
                "lines": [
                    [
                        0,
                        "A correlation is a statistical association between two variables and is distinct from causality.",
                    ],
                    [21, "一个相关性本身不足以证明存在因果关系。"],
                ],
            }
        ).encode()

    def test_timed_question_card_and_glossary(self):
        def send(batch, _timeout):
            self.assertNotIn("url", batch)
            self.assertNotIn("terms", batch)
            section = batch["chapters"][0]
            self.assertFalse(section["summary"])
            self.assertTrue(section["cards"])
            return {
                "chapters": [
                    {
                        "id": 0,
                        "cards": [
                            {
                                "question": "为什么不能直接把相关性视为因果关系？",
                                "answer": "两个变量可能同时发生变化，仍需独立证据来验证因果方向。",
                                "sources": [1, 0],
                            }
                        ],
                    }
                ]
            }

        _, out, r = transcript.render(
            self.source(),
            Layout(),
            send,
            study=StudyOptions(vocabulary=True, flashcards=True),
            profile=Profile(words="custom", glossary="correlation=相关性"),
        )
        self.assertEqual(r["study"]["terms"][0]["time"], "00:00")
        self.assertEqual(r["study"]["terms"][0]["source"], "custom")
        self.assertEqual(r["study"]["deck"][0]["source_ids"], ["0-1:1", "0-0:1"])
        self.assertEqual(r["study"]["evidence"][1]["time"], "00:21")
        with pdf.open(stream=out["flashcards"].data) as deck:
            self.assertEqual(len(deck), 2)
            self.assertIn("00:21", deck[1].get_text())
            self.assertNotIn("原文第", deck[1].get_text())

    def test_terms_only_never_sends_title_or_chapter(self):
        batches = []

        def send(batch, _timeout):
            batches.append(batch)
            return {
                "terms": [
                    {"id": t["id"], "meaning": "统计相关"} for t in batch["terms"]
                ]
            }

        _, _, report = transcript.render(
            self.source(), Layout(), send, study=StudyOptions(vocabulary=True)
        )
        self.assertTrue(batches)
        self.assertEqual(set(batches[0]), {"terms"})
        self.assertTrue(report["models"]["dsh"]["terms"])

    def test_card_without_consent_not_a_cloze(self):
        import io

        with patch.dict(app.config, DSH_SOCKET="/unavailable"):
            response = app.test_client().post(
                "/api/convert?flashcards=1",
                data={
                    "document": (
                        io.BytesIO(self.source()),
                        "episode",
                        "application/vnd.readpetal.transcript+json",
                    )
                },
            )
            self.assertEqual(response.status_code, 200, response.json)
            self.addCleanup(discard, response.json["id"])
            self.assertTrue(response.json["requires_model"])
            self.assertNotIn("flashcards", response.json["editions"])

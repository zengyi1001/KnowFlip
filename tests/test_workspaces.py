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
            self.assertIn("具体后果", batch["material"]["开场衔接"])
            answer = reply()
            for i, turn in enumerate(answer["turns"]):
                turn["speaker"] = "男" if i in (2, 4, 8) else "女"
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
        self.assertEqual(restored["turns"], script["turns"])
        self.assertEqual(
            [t["speaker"] for t in restored["turns"][:4]], ["女", "女", "女", "男"]
        )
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

    def test_opening_uses_only_front_matter_not_a_company_in_the_abstract(self):
        from paperflow import paper_editor

        anchor = SourceAnchor(1, (0, 0, 1, 1))
        p = Paper(
            "移动端阅读",
            (
                Block("a", "heading", "移动端阅读", anchor=anchor),
                Block(
                    "b", "paragraph", "作者甲\n示范大学\na@example.org", anchor=anchor
                ),
                Block("c", "paragraph", "Example Institute", anchor=anchor),
                Block("d", "paragraph", "Abstract—A study", anchor=anchor),
                Block("e", "paragraph", "Other Inc.", anchor=anchor),
            ),
        )
        source = paper_audio.collect(p)
        self.assertNotIn("@", str(source))
        intro = paper_editor.opening(source, "移动阅读")
        self.assertEqual(
            intro,
            {
                "speaker": "女",
                "text": "今天我们来讨论一篇论文，题目是《移动端阅读》。作者来自示范大学和Example Institute。",
                "sources": [0, 2, 3],
            },
        )
        self.assertNotIn("来自", paper_editor.opening(SOURCE, "阅读位置")["text"])
        self.assertNotIn(
            "来自",
            paper_editor.opening(
                dict(source, passages=source["passages"][4:]), "阅读位置"
            )["text"],
        )

    def test_voice_balance_suggestions_do_not_change_speakers(self):
        from paperflow import paper_editor as e

        lines = [
            {"speaker": role, "text": text, "sources": [0]}
            for role, text in [
                ("女", "先从实际应用看起。"),
                ("男", "多大的样本？"),
                ("女", "这个数据只涵盖本地。"),
                ("男", "能推广到别处吗？"),
                ("女", "还要拿外地的结果来对照。"),
                ("男", "那对照在哪里？"),
            ]
        ]
        notes = e.review_notes(lines, SOURCE["passages"])
        self.assertIn("提问都落在男声", str(notes[2]))
        lines[2]["text"] = "本地数据能说明其他地方的情况吗？"
        self.assertNotIn(
            "提问都落在男声", str(e.review_notes(lines, SOURCE["passages"]))
        )

    def test_repeated_questions_are_trimmed_only_with_their_answer_and_evidence(self):
        from paperflow import paper_editor as e

        lines = [
            {"speaker": role, "text": text, "sources": [0]}
            for role, text in [
                ("女", "采样过程需要保留原始记录。"),
                ("男", "那采样记录也要留在本地吗？"),
                ("女", "要把采样记录放在本地吗？"),
                ("男", "采样记录需要留在本地吗？"),
                ("女", "是的，本地可以追溯每一次测量。"),
                ("女", "换一个环境，还需考虑气压。"),
            ]
        ]
        chapters = [{"index": 0}, {"index": 6}]
        self.assertTrue(e.repeated_exchanges(lines))
        # Never shorten a paper below the minimum length.
        self.assertEqual(e.trim_question_echoes(lines, chapters, {}), (lines, chapters))
        with patch.object(e, "check_pace"):
            kept, updated = e.trim_question_echoes(lines, chapters, {})
            self.assertEqual(kept, lines[:2] + lines[4:])
            self.assertEqual(updated[1]["index"], 4)
            self.assertEqual(chapters[1]["index"], 6)
            lines[2]["sources"] = [1]
            self.assertEqual(e.trim_question_echoes(lines, chapters, {})[0], lines)
            lines[2]["sources"] = [0]
            lines[2]["text"] = "如果采样记录包含隐私信息，还要留在本地吗？"
            self.assertEqual(e.trim_question_echoes(lines, chapters, {})[0], lines)

    def test_editor_refuses_invalid_ids_and_serial_interview(self):
        from paperflow import paper_editor

        scene = {
            "title": "研究发现",
            "focus": "回到例子",
            "evidence": {"方法": [True, 0]},
        }
        with self.assertRaisesRegex(ValueError, "原始整数"):
            paper_editor.parse_plan(
                {"question": "为什么呢", "ids": [scene] * 3}, {0, 1}
            )
        draft = reply()
        for i, line in enumerate(draft["turns"]):
            line["text"] = line["text"][:-1] + ("？" if i % 2 == 0 else "。")
        notes = paper_editor.review_notes(draft["turns"], SOURCE["passages"])
        self.assertIn("单向问答", str(notes))
        with self.assertRaises(ConversionError):
            paper_editor.audit(
                draft["turns"],
                [0, 1],
                SOURCE["passages"],
                Mock(return_value={"turns": [{"id": 999, "text": "没有依据"}]}),
                "zh",
                lambda _: None,
            )

    def test_effort_is_not_elapsed_time(self):
        from paperflow import paper_editor

        rows = [[8, "We measured 24.00 person-hours over 22.58 hours."]]
        lines = [{"text": "项目用了二十四小时。", "sources": [0]}]
        notes = paper_editor.review_notes(lines, rows)
        self.assertEqual(paper_editor.unit_error(notes), 0)
        lines[0]["text"] = "投入二十四人时，前后经过二十二个多小时。"
        self.assertFalse(paper_editor.review_notes(lines, rows))
        with self.assertRaisesRegex(ConversionError, "人时"):
            paper_editor.audit(
                [{"text": "项目用了二十四小时。", "sources": [0]}]
                + [{"text": t, "sources": [0]} for t in TEXTS],
                [0],
                rows,
                Mock(return_value={"turns": []}),
                "zh",
                lambda _: None,
            )

    def test_table_text_requires_caption_and_bounded_cells(self):
        anchor = SourceAnchor(3, (0, 0, 1, 1))

        def collect(title, body):
            paper = Paper(
                "试验",
                (
                    Block("a", "caption", title, anchor=anchor),
                    Block("b", "figure", body, anchor=anchor),
                ),
            )
            return paper_audio.collect(paper)["passages"]

        cells = "Method\nBaseline\nElapsed (hours)\nTest\n3.50"
        self.assertEqual(
            collect("Table II: Details", cells)[1], [3, cells.replace("\n", " | ")]
        )
        self.assertEqual(len(collect("Table II: Details", cells * 30)), 1)
        self.assertEqual(len(collect("Figure II: Details", cells)), 1)

    def test_argument_plan_preserves_method_and_comparison_in_any_order(self):
        from paperflow import paper_editor as editor

        roles = ["结果", "问题", "已有做法", "方法", "方法", "局限"]
        plan = {
            "question": "什么条件下有效？",
            "ids": [
                {
                    "title": "阅读研究",
                    "focus": "说明观察条件",
                    "evidence": {role: [i * 2, i * 2 + 1]},
                }
                for i, role in enumerate(roles)
            ],
        }
        _, scenes = editor.parse_plan(plan, set(range(12)))
        self.assertEqual(len(scenes), 4)
        self.assertIn("结果", scenes[0]["evidence"])
        evidence = editor.argument_sources(scenes)
        self.assertEqual(evidence["方法"], [6, 7, 8, 9])
        lines = [{"sources": [n]} for n in (1, 3, 7, 10)]
        with self.assertRaisesRegex(ValueError, "已有做法"):
            editor.check_coverage(lines, evidence)
        plan["ids"].pop(2)
        _, scenes = editor.parse_plan(plan, set(range(12)))
        editor.check_coverage(lines, editor.argument_sources(scenes))
        plan["ids"] = [s for s in plan["ids"] if "方法" not in s["evidence"]]
        with self.assertRaisesRegex(ValueError, "方法"):
            editor.parse_plan(plan, set(range(12)))

    def test_female_lead_controls_every_topic_and_key_claim(self):
        from paperflow import paper_editor as editor

        lines = [
            {"speaker": speaker, "text": text, "sources": [i]}
            for i, (speaker, text) in enumerate(
                [
                    ("女", "这项研究关心的是读者被打断后，怎样找回刚才读到的那句话。"),
                    ("男", "标题能帮上忙吗？"),
                    ("女", "作者用同一篇文章做了两种排版，只改变是否显示标题。"),
                    ("女", "他们记录了读者找回位置需要的时间。"),
                    ("男", "正确率也提高了吗？"),
                    ("女", "有标题时找得更快，正确率则没有显示出明显差别。"),
                ]
            )
        ]
        chapters = [{"index": 0}, {"index": 4}]
        editor.check_lead(lines, chapters, {"问题": [0], "方法": [2], "结果": [5]})
        with self.assertRaisesRegex(ValueError, "结果"):
            editor.check_lead(lines, chapters, {"结果": [4]})
        with self.assertRaisesRegex(ValueError, "第2个话题"):
            editor.check_lead(lines, [{"index": 0}, {"index": 5}])
        with self.assertRaisesRegex(ValueError, "最后"):
            editor.check_lead(lines[:-1], chapters)
        with self.assertRaisesRegex(ValueError, "男声讲得太多"):
            editor.check_lead(
                [*lines[:4], dict(lines[4], text="需要进一步讨论" * 10), lines[-1]],
                chapters,
            )

    def test_legacy_revoice_and_incomplete_assignments(self):
        original = reply()
        self.assertEqual(
            [line["speaker"] for line in duet.revised(SOURCE, original)["turns"][:2]],
            ["女", "男"],
        )
        original["turns"][0]["speaker"] = "女"
        with self.assertRaisesRegex(ConversionError, "标记"):
            duet.revised(SOURCE, original)

    def test_editor_handles_echoed_schema_without_swapping_hosts(self):
        from paperflow import paper_editor as editor

        group = {
            "title": "试验过程",
            "lines": [
                ["男声台词", "怎样进行比较？", 1],
                ["女声台词", "两组文章长度相同。", 2],
            ],
        }
        result = {"title": "阅读试验", "turns": [group] * 3}
        _, _, lines = editor.unfold(result, {1, 2})
        self.assertEqual(
            lines[0], {"speaker": "男", "text": "怎样进行比较？", "sources": [1]}
        )
        group["lines"][1][0] = "嘉宾"
        with self.assertRaises(ValueError):
            editor.unfold(result, {1, 2})

    def test_technical_lists_and_excess_length_are_flagged(self):
        from paperflow import paper_editor as editor

        lines = [{"text": "它支持查找、配置、审批、重试和重放。", "sources": [0]}]
        self.assertIn("技术清单", str(editor.review_notes(lines, SOURCE["passages"])))
        with self.assertRaisesRegex(ValueError, "过长"):
            editor.check_pace(["怎么判断？" + "甲" * 49] * 40)

    def test_body_must_connect_problem_to_finding_at_the_ends(self):
        from paperflow import paper_editor as editor

        lines = [{"speaker": "女", "sources": [i]} for i in range(12)]
        evidence = {"问题": [0], "结果": [10]}
        editor.check_ends(lines, evidence)
        lines[0]["sources"], lines[5]["sources"] = [5], [0]
        editor.check_coverage(lines, evidence)
        with self.assertRaisesRegex(ValueError, "开场"):
            editor.check_ends(lines, evidence)
        lines[0]["sources"] = [0]
        lines[10]["speaker"] = "男"
        with self.assertRaisesRegex(ValueError, "最后"):
            editor.check_ends(lines, evidence)

    def test_lead_establishes_the_problem_before_first_handoff(self):
        from paperflow import paper_editor as editor

        lines = [
            {"speaker": "女", "sources": [1]},
            {"speaker": "男", "sources": [2]},
            {"speaker": "女", "sources": [2]},
            {"speaker": "女", "sources": [3]},
        ]
        with self.assertRaisesRegex(ValueError, "男声首次接话前"):
            editor.check_ends(lines, {"问题": [2], "结果": [3]})
        lines.insert(1, {"speaker": "女", "sources": [2]})
        editor.check_ends(lines, {"问题": [2], "结果": [3]})

    def test_plan_keeps_full_evidence_within_byte_budget(self):
        from paperflow import paper_editor as editor

        rows = [[1, "x" * 630] for _ in range(16)]
        for i, h in [(0, "Abstract—"), (7, "One example "), (13, "VIII. Conclusion")]:
            rows[i][1] = h + rows[i][1] + " "
        rows[13][1] = "VIII. Conclusion"
        keep = editor.context_ids(rows)
        self.assertTrue({0, 1, 7, 8, 14, 15} <= keep)
        items = [{"id": i, "text": r[1]} for i, r in enumerate(rows)]
        notes = editor.digest(items, budget=9000, keep=keep)
        self.assertLessEqual(editor.size(notes), 9000)
        for i in keep:
            self.assertEqual(notes[i], items[i])

    def test_paper_direction_anchors_only_breaths_on_final_text(self):
        line = "他们给两组人同一篇文章，只有其中一组在读到一半时看到了标题。"
        s = {
            "title": "研究",
            "turns": [
                {"text": "开篇。"},
                {"text": line, "sources": [0]},
                {"text": "结尾。"},
            ],
            "chapters": [{"title": "实验", "index": 0}],
            "evidence": {"0": {"text": "素材"}},
        }
        paper_audio.direct(s, ["平实"], {line: ("laughter", 1)})
        self.assertNotIn("cue", s["turns"][1])
        paper_audio.direct(s, ["严肃"], {line: ("breathing", 1)})
        self.assertEqual(s["turns"][1]["cue_after"], "他们给两组人同一篇文章，")
        self.assertEqual(s["direction"]["sections"], ["严肃"])

    def test_compact_retry_preserves_legible_speaker_and_references(self):
        material = {"已写台词": [["女", "开头"]] * 6, "原文": [{"id": 13}]}
        prompt, short = paper_audio.retry_draft("professional", material)
        self.assertIn(paper_audio.STYLES["professional"], prompt)
        self.assertNotIn('"speaker":', prompt)
        self.assertEqual(len(short["已写台词"]), 4)
        self.assertEqual(len(material["已写台词"]), 6)
        self.assertEqual(short["原文"], material["原文"])
        turns = [["女", "先看作者怎样处理。", 13], ["男", "这样就行了吗？", 13]]
        self.assertEqual(
            paper_audio.clean_draft({"turns": turns})[1],
            {"speaker": "男", "text": "这样就行了吗？", "sources": [13]},
        )
        turns[0][-1] = True
        self.assertFalse(paper_audio.clean_draft({"turns": turns}))

    def test_overlong_turn_preserves_words_and_speaker_at_sentence_boundary(self):
        from paperflow import paper_editor as e

        text = (
            "跟着研究往下看，" * 6
            + "方法是这样的。"
            + "把同一篇文章，" * 7
            + "交给不同的读者。"
        )
        g = {"title": "小节", "lines": [["女", text, 2], ["男", "怎么做呢？", 3]]}
        r = {"title": "试验", "turns": [g] * 3}
        _, chapters, lines = e.unfold(r, {2, 3})
        self.assertEqual("".join(t["text"] for t in lines[:2]), text)
        self.assertTrue(
            all(t["speaker"] == "女" and t["sources"] == [2] for t in lines[:2])
        )
        self.assertEqual(chapters[1]["index"], 4)
        g["lines"][0][1] = "长句" * 50
        with self.assertRaisesRegex(ValueError, "单句过长"):
            e.unfold(r, {2, 3})

    def test_spoken_counts_must_match_their_own_source(self):
        from paperflow import paper_editor as e

        self.assertFalse(list(e.numerical_notes("一千四百次下载", "1,400 downloads")))
        self.assertTrue(list(e.numerical_notes("二百七十次下载", "370 downloads")))
        self.assertFalse(list(e.numerical_notes("三百二十次下载", "320 downloads")))
        self.assertFalse(
            list(
                e.numerical_notes(
                    "实际投入八人时，历时九小时。", "8 person-hours in 9 hours."
                )
            )
        )

    def test_continuity_windows_preserve_global_ids_roles_and_neighbor_evidence(self):
        import random

        from paperflow import paper_editor as e

        rng = random.Random(12)
        rows = [[1, "先找到记录中的标题。"], [2, "读者利用标题恢复了位置。"]]
        lines = [
            {
                "speaker": "男" if i in (3, 7, 11, 15, 18) else "女",
                "text": "".join(
                    rng.choices("标题位置读者如何找回上次中断时的关键线索", k=19)
                )
                + "。",
                "sources": [0],
            }
            for i in range(20)
        ]
        lines[16]["text"] = "那先前的标题能帮读者找到位置吗？"
        lines[17]["text"] = "这个标题真的能帮读者找到位置吗？"
        calls = []

        def fix(batch, timeout):
            part = batch["material"]
            calls.append(part)
            if "疑似重复" not in part:
                return {"turns": []}
            self.assertIn(1, part["原文"])
            if part["台词"][0]["id"] == 0:
                self.assertEqual(len(part["台词"]), 16)
                self.assertEqual(part["只读下文"][0], lines[16])
                return {"turns": []}
            self.assertEqual(part["台词"][0]["id"], 16)
            self.assertEqual(part["只读上文"][-1], lines[15])
            if "revision" not in part:
                return {"turns": [{"id": 15, "text": "越界改写", "sources": [1]}]}
            return {
                "turns": [
                    {
                        "id": 17,
                        "speaker": "男",
                        "text": "实验里读者确实靠标题找回了位置。",
                        "sources": [1],
                    }
                ]
            }

        with patch.object(e, "check_pace"):
            result = e.audit(
                lines, [0], rows, fix, "zh", lambda _: None, chapters=[{"index": 0}]
            )
        self.assertEqual(result[:17], lines[:17])
        self.assertEqual(result[17]["speaker"], "女")
        self.assertEqual(result[17]["sources"], [1])
        self.assertEqual(result[18:], lines[18:])
        self.assertIn("超出范围", calls[-1]["revision"])

    def test_review_retries_only_bad_rows_and_preserves_prior_repairs(self):
        from paperflow import paper_editor as e

        lines = reply()["turns"]
        rows = [[1, "158 examples"], [2, "a second measurement"]]
        lines[0]["text"] = "文中列出一百八十五个例子。"
        lines[1]["text"] = "不支持的数字是84。"
        fixed = "读者被打断后，能否记住上次读到哪里？"
        calls = []

        def check(batch, _timeout):
            part = batch["material"]
            calls.append(part)
            if len(calls) == 1:
                return {"turns": [{"id": 2, "text": fixed, "sources": [0]}]}
            self.assertEqual(set(part["重点修订"]), {0, 1})
            self.assertEqual(part["台词"][2]["text"], fixed)
            return {
                "turns": [
                    {"id": 0, "text": "文中列出一百五十八个例子。", "sources": [0]},
                    {"id": 1, "text": "研究组如何选择样本？", "sources": [0]},
                ]
            }

        with patch.object(e, "check_pace"):
            result = e.audit(lines, [0, 1], rows, check, "zh", lambda _: None)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result[2]["text"], fixed)
        self.assertIn("一百五十八", result[0]["text"])

    def test_repeat_unit_mismatch_gets_only_relevant_sources(self):
        from paperflow import paper_editor as e

        lines = reply()["turns"]
        rows = [[1, "12 person-hours"], [2, "controls"]]
        lines[1]["text"] = "实施总共花了十二小时。"
        answers = []

        def send(batch, _timeout):
            answers.append(batch)
            if len(answers) == 3:
                self.assertEqual(list(batch["material"]["原文"]), [0])
                self.assertEqual([t["id"] for t in batch["material"]["台词"]], [1])
                return {
                    "turns": [
                        {
                            "id": 1,
                            "text": "这是参与者实际投入的工作量。",
                            "sources": [0],
                        }
                    ]
                }
            return {
                "turns": [{"id": 1, "text": "实际的投入是十二小时。", "sources": [0]}]
            }

        with patch.object(e, "check_pace"):
            result = e.audit(lines, [0, 1], rows, send, "zh", lambda _: None)
        self.assertEqual(len(answers), 3)
        self.assertNotIn("十二小时", result[1]["text"])

    def test_full_paper_plans_cross_page_topics_then_edits_and_checks(self):
        import random

        rng = random.Random(7)
        rows = [
            [n + 1, "材料针对读者如何使用标题定位线索给出具体讨论。" * 18]
            for n in range(18)
        ]
        data = {"title": "移动阅读研究", "passages": rows}
        groups = [[16, 17, 0, 1], [2, 3, 4, 5], [6, 7, 8, 9, 10, 11], [12, 13, 14, 15]]
        replies = {}
        feedback = []
        calls = []
        edit = "要理解手机上的位置线索，先看看读者中断后再回来时做了什么。"

        def send(batch, _timeout):
            self.assertLess(len(json.dumps(batch, ensure_ascii=False).encode()), 64000)
            part = batch["material"]
            stage = batch["duet"]
            calls.append(stage)
            if stage == "plan":
                self.assertEqual([r["id"] for r in part["材料"]], list(range(18)))
                return {
                    "question": "中断之后怎么找回位置？",
                    "ids": [
                        {
                            "title": "阅读线索",
                            "focus": "寻找位置线索",
                            "evidence": {["问题", "已有做法", "方法", "结果"][i]: g},
                        }
                        for i, g in enumerate(groups)
                    ],
                }
            if stage == "extract":
                self.assertNotIn("备课意见", part)
                return {"points": [{"id": 16, "text": "阅读的中断"}]}
            if "各段初稿" in part:
                self.assertEqual(part["论证依据"]["已有做法"], groups[1])
                chapters = [
                    {"title": "阅读线索", "lines": ls} for ls in part["各段初稿"]
                ]
                if "revision" not in part:
                    return {"title": "阅读研究", "turns": chapters[:1]}
                feedback.append(part["revision"])
                return {"title": "阅读研究", "turns": chapters}
            if "核查范围" in part:
                self.assertEqual(part["核心问题"], "中断之后怎么找回位置？")
                self.assertIn(
                    "今天我们来讨论一篇",
                    part["上一句（仅供衔接，不改写、不计入台词编号）"],
                )
                self.assertIn("具体后果", str(part["重点修订"][0]))
                self.assertIn("cues", batch["instruction"])
                self.assertEqual(len(part["台词"]), 50)
                self.assertEqual(part["台词"][0]["speaker"], "女")
                self.assertIn("提问都落在男声", str(part["重点修订"]))
                if "revision" in part:
                    self.assertEqual(part["台词"][0]["text"], edit)
                    return {
                        "turns": [
                            {
                                "id": 6,
                                "text": "换成你，读到一半被打断，回来后先看哪里？",
                                "sources": [0],
                            },
                            {"id": 7, "text": "我会先找刚才那个标题。", "sources": [1]},
                        ]
                    }
                return {
                    "turns": [{"id": 0, "speaker": "男", "text": edit, "sources": [16]}]
                }
            items = part["原文"]
            first = items[0]["id"]
            if stage == "compose":
                self.assertEqual("开场衔接" in part, first == 16)
                if first == 16:
                    self.assertEqual(set(part["备课意见"]), {"女", "男"})
                lines = []
                for i in range(20 if first == 6 else 10):
                    sample = "".join(
                        rng.choices(
                            "移动阅读时通过标题找回先前所在段落的分析说明实验研究比较",
                            k=17 if not i else 39,
                        )
                    )
                    lines.append(
                        {
                            "speaker": "男" if i in (2, 7, 12, 17) else "女",
                            "text": (sample[:18] if i in (2, 7, 12, 17) else sample)
                            + ("？" if i in (2, 7, 12, 17) else "。"),
                            "sources": [items[i % len(items)]["id"]],
                        }
                    )
                replies[first] = {"turns": lines, "title": "阅读线索"}
                return replies[first]
            self.fail("Unexpected model stage")

        events = []
        script = paper_audio.compose(data, send, events.append, "professional")
        self.assertTrue(script["full"])
        self.assertEqual(
            calls, ["plan", "extract", "extract"] + ["compose"] * 4 + ["review"] * 4
        )
        self.assertEqual(script["turns"][7]["speaker"], "女")
        self.assertTrue(script["turns"][7]["text"].endswith("？"))
        self.assertEqual(script["turns"][8]["text"], "我会先找刚才那个标题。")
        self.assertEqual([c["index"] for c in script["chapters"]], [0, 11, 21, 41])
        self.assertEqual(script["turns"][0]["speaker"], "女")
        self.assertTrue(script["turns"][0]["text"].startswith("今天我们来讨论一篇"))
        self.assertEqual(script["turns"][1]["text"], edit)
        self.assertEqual(script["turns"][1]["speaker"], "女")
        self.assertEqual(script["turns"][-1]["speaker"], "女")
        self.assertEqual(duet.revised(data, script)["turns"], script["turns"])
        self.assertEqual(script["turns"][1]["sources"], [16])
        self.assertEqual(
            {r["page"] for r in script["evidence"].values()}, set(range(1, 19))
        )
        self.assertEqual(duet.revised(data, script)["evidence"], script["evidence"])
        self.assertEqual(len(feedback), 1)
        self.assertIn("三到五个", feedback[0])
        self.assertTrue(any("整稿" in e for e in events))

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

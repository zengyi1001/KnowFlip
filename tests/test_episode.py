from services.soulx import voice as engine

"""Offline whole-programme coverage, narration length and replay contracts."""

import unittest
from importlib.util import find_spec
from unittest.mock import patch

from paperflow import ConversionError, dialogue, duet, episode


def source():
    topics = [
        "城市自然观察",
        "在线学习课程",
        "旧书公益交换",
        "全球志愿服务",
        "民间艺术调查",
        "大学社团交流",
        "暑期博物展览",
    ]
    exchanges = [
        (
            "关于{}，最开始大家为什么愿意把周末的时间拿出来做这件事？",
            "{}的负责人说，学校刚好有一间空教室，几个朋友就约好碰头。",
        ),
        (
            "筹备{}时，一直找不到能帮忙核对资料的人，进度就慢了下来。",
            "后来他们联系到以前参加过{}的同学，重新整理了之前留下的笔记。",
        ),
        (
            "{}收到的报名表里，有没有哪件事让发起人觉得出乎意料？",
            "最早报名{}的那群人里，许多都没有相关的经验，却愿意从头学起。",
        ),
        (
            "原先为{}写的说明放在网站上，外地的伙伴也能看见了。",
            "为了让{}在别的地方也能开展，团队把踩过的坑专门列了出来。",
        ),
    ]
    return {
        "title": "开源活动的全年回顾",
        "origin": "字幕",
        "url": "https://changelog.com/podcast/622",
        "lines": [
            [i * 95, (question.format(theme) + answer.format(theme)) * 3]
            for i, (question, answer) in enumerate(exchanges * len(topics))
            for theme in [topics[i // 4]]
        ],
    }


class TestEpisode(unittest.TestCase):
    def test_dense_and_sparse_markers(self):
        for text in ["一个故事" * 80, "Some words about what we do. " * 23]:
            rows = [[0, text] for _ in range(110)]
            self.assertTrue(episode.is_long(rows))
            spans = episode.ranges(rows)
            self.assertEqual([n for span in spans for n in span], list(range(110)))
            self.assertTrue(all(len(span) >= 4 for span in spans))
            self.assertGreaterEqual(len(spans), 7)
        self.assertFalse(episode.is_long([[0, "访谈" * 260], [60, "结尾"]]))

    def test_partial_transcript_is_not_silently_treated_as_a_short_show(self):
        with self.assertRaises(ConversionError):
            episode.is_long([[0, "介绍" * 250], [3900, "结束"]])
        rows = [[i * 300, "长段落需要分开。" * 60] for i in range(10)]
        parts = episode.passages(rows)
        self.assertGreaterEqual(len(parts), 20)
        self.assertEqual("".join(t for _, t in parts), "".join(t for _, t in rows))
        self.assertEqual({i for i, _ in parts}, {i for i, _ in rows})

    def test_script_covers_start_middle_end_and_edit(self):
        data = source()
        rows = dialogue.blocks(data["lines"])
        blocks = episode.ranges(rows)
        calls = []

        def send(batch, timeout):
            self.assertNotIn(data["url"], str(batch))
            self.assertTrue(batch["episode"])
            stage = batch["duet"]
            calls.append(stage)
            if stage == "extract":
                return {
                    "points": [
                        {
                            "id": batch["material"]["passages"][0]["id"],
                            "text": "社区开发活动",
                        }
                    ]
                }
            if stage == "plan":
                return {
                    "question": "团队一年中做了些什么？",
                    "ids": ["开源项目的经历"] * len(blocks),
                }
            if stage == "review":
                question, answer = batch["material"]["原稿"].split("。")[0:2]
                if "？" in question:
                    question, answer = question.split("？")
                    question += "？"
                return {"turns": [{"女声": question, "男声": answer + "。"}]}
            return {}

        script = dialogue.write_script(data, send, lambda _: None)
        self.assertTrue(script["full"])
        self.assertEqual(len(script["chapters"]), len(blocks))
        self.assertEqual(len(script["turns"]), 8 * len(blocks))
        self.assertEqual(set(script["evidence"]), {str(n) for n in range(len(rows))})
        self.assertEqual(
            [t["speaker"] for t in script["turns"]], ["女", "男"] * (len(blocks) * 4)
        )
        self.assertEqual(calls.count("extract"), len(blocks))
        self.assertEqual(calls.count("plan"), 1)
        with patch("paperflow.duet.local_client", side_effect=AssertionError):
            edited = duet.revised(data, script)
        self.assertEqual(edited["chapters"], script["chapters"])
        script["turns"][-1]["sources"] = [10000]
        with self.assertRaises(ConversionError):
            duet.revised(data, script)

    def test_dsh_checked_before_and_after_conversation(self):
        data = source()
        calls = []

        def send(batch, timeout):
            stage = batch["duet"]
            material = batch["material"]
            calls.append(stage)
            self.assertNotIn(data["url"], str(batch))
            if stage == "extract":
                return {
                    "points": [
                        {"id": material["passages"][0]["id"], "text": "社区活动的经验"}
                    ]
                }
            if stage == "plan":
                return {
                    "direction": {
                        "genre": "访谈",
                        "tone": "平实",
                        "sections": ["轻松"] * len(material["sections"]),
                    },
                    "question": "年度活动回顾",
                    "ids": ["社区故事"] * len(material["sections"]),
                }
            self.assertEqual(material["播音基调"]["tone"], "平实")
            if stage == "compose":
                return {"turns": [{"女声": "未经审校的台词"}]}
            self.assertEqual(stage, "review")
            pairs = []
            if "本次录音" in material:
                self.assertIn("草稿", material)
                for section in material["本次录音"]:
                    for n, raw in section["原文"].items():
                        a, b = raw[: len(raw) // 3].split(
                            "？" if "？" in raw else "。", 1
                        )
                        pairs.append(
                            {
                                "section": section["节序号"],
                                "女声": a + ("？" if "？" in raw else "。"),
                                "男声": [
                                    "回到当初，",
                                    "一开始呢，",
                                    "后来呢，",
                                    "当时啊，",
                                    "具体来说，",
                                    "还有一点，",
                                    "也有例外，",
                                ][section["节序号"] - 1]
                                + b,
                                "sources": [n],
                            }
                        )
            elif "事实核对稿" in material:
                for group in material["事实核对稿"]:
                    raw = group["内容"]
                    mark = "？" if "？" in raw else "。"
                    a, b = raw.split(mark, 1)
                    pairs.append({"id": group["id"], "女声": a + mark, "男声": b})
            else:
                self.assertIn("台词", material)
                self.assertTrue(material["原文"])
                self.assertNotIn("草稿", material)
                return {
                    "turns": [],
                    "cues": [{"id": 1, "cue": "laughter", "boundary": 1}],
                }
            return {"turns": pairs}

        result = dialogue.write_script(data, send, lambda _: None, dsh=True)
        self.assertEqual(result["writer"], "dsh")
        self.assertEqual(result["turns"][1]["cue"], "laughter")
        self.assertEqual(result["checked_sections"], len(result["chapters"]))
        self.assertNotIn("未经审校的台词", str(result))
        self.assertGreater(calls.count("review"), 2 * calls.count("compose"))
        self.assertEqual(len(result["evidence"]), len(data["lines"]))

    def test_runtime_guard_and_chapter_timing(self):
        for seconds in (299.99, 900.01):
            with self.assertRaises(ConversionError):
                engine.verify_duration(seconds, True)
        for seconds in (300, 540, 900):
            engine.verify_duration(seconds, True)
        engine.verify_duration(58, False)
        self.assertLess(
            engine.pause_after("怎么回事？", "一切都从他们的问题开始。", False),
            engine.pause_after("怎么回事？", "一切都从他们的问题开始。", True),
        )
        self.assertIn("二零二五年", engine.spoken("2025年"))
        self.assertEqual(engine.spoken("从 0 到 1"), "从 零 到 一")
        self.assertEqual(
            engine.spoken("256 色和 12.5%"), "二百五十六 色和 百分之十二点五"
        )
        self.assertEqual(
            engine.spoken("2010 年共 1,003 次"), "二零一零 年共 一千零三 次"
        )
        self.assertEqual(engine.spoken("这个Logo"), "这个标志")
        with self.assertRaises(ValueError):
            episode.check_length(["只有十个字。"] * 40)
        with self.assertRaises(ValueError):
            episode.checked_chapters([{"index": 4, "title": "专题讨论"}], 4)
        with self.assertRaises(ValueError):
            episode.clean_line("他们说有761个人。", "几个人")

    def test_retry_excludes_ungrounded_claims(self):
        for line in [
            "你跑了二十五年，怎么坚持的？",
            "他们跑了七百公里。",
            "甲补充说活动很有意义。",
        ]:
            with self.assertRaises(ValueError):
                episode.pair_texts(
                    {"turns": [{"女声": line, "男声": "他每周都会抽空运动。"}]},
                    "有位嘉宾出门运动。",
                )
        self.assertFalse(
            episode.questionable("他们跑了七百公里。", "一年跑了七百公里。")
        )
        self.assertTrue(
            dialogue.near_duplicate("他们跑了七百公里。", "他们跑了七百公里！")
        )

    def test_conversation_roles_and_evidence(self):
        lines = [
            ("上次聊到他们第一次去做志愿者，讲了个挺有意思的细节。", "什么细节？"),
            ("他们本来已经找到场地了，可大家怎么都凑不齐。", "我还以为是没人想去呢。"),
            ("倒也没有。你想，换个地方会怎样？", "等会儿，是不是太远了？"),
            (
                "还真是。换到学校旁边，走几步就到了。",
                "原来是这样，难怪他还专门提到回家要多久。",
            ),
        ]
        rows = [[15, "".join(a + b for a, b in lines)]]
        pairs = [{"id": 0, "女声": a, "男声": b} for a, b in lines]

        def read():
            return episode.read_conversation(
                {"turns": pairs}, [0], rows, [], 180, "zh", allowed={0}
            )

        turns = read()
        self.assertEqual(turns[3]["text"], "我还以为是没人想去呢。")
        self.assertTrue(all(t["sources"] == [0] for t in turns))
        pairs[1]["男声"] = "我上次参加了这场志愿活动。"
        with self.assertRaises(ValueError):
            read()
        pairs[1]["男声"] = lines[1][1]
        pairs[3]["id"] = 3
        with self.assertRaises(ValueError):
            read()

    def test_quantitative_questions_need_answers(self):
        question = "这一趟究竟节省了多少时间？"
        self.assertTrue(episode.missing_answer(question, "比之前快了一些。"))
        self.assertFalse(episode.missing_answer(question, "他没说具体数字。"))
        self.assertFalse(episode.missing_answer(question, "大概有十分钟。"))
        self.assertFalse(episode.missing_answer("为什么？", "那天刚好下雨。"))

    def test_male_host_uses_standard_mandarin_for_locatives(self):
        line = "那儿的儿童从哪儿来？在这儿数一数。"
        self.assertEqual(
            engine.spoken(line, "男"), "那里的儿童从哪里来？在这里数一数。"
        )
        self.assertEqual(engine.spoken(line, "女"), line)
        self.assertEqual(engine.spoken(line), line)
        self.assertEqual(
            engine.spoken("这儿歌是给女儿的。", "男"), "这儿歌是给女儿的。"
        )
        self.assertIn("标准普通话", engine.delivery(line, "", "男"))

    def test_radio_hosts_keep_their_direction_across_turns(self):
        for line, previous in [
            ("后来呢？", ""),
            ("真的吗？", "问了。"),
            ("问了。", "他问了吗？"),
            ("等等，还有一件事。", "这样啊。"),
        ]:
            male = engine.delivery(line, previous, "男")
            female = engine.delivery(line, previous, "女")
            self.assertNotEqual(male, female)
            for cue in (male, female):
                self.assertIn("电台", cue)
                self.assertIn("知识访谈", cue)
                self.assertNotRegex(cue, "带笑|笑意|忍不住|有点意外")
                self.assertNotIn("轻声", cue)
                self.assertNotIn("低沉", cue)
        for role in ("女", "男"):
            self.assertEqual(
                engine.delivery(engine.CREDIT, "", role),
                engine.delivery(engine.CREDIT, "还有吗？", role),
            )

    def test_conversation_direction_and_timing(self):
        question = "后来他问了吗？"
        self.assertNotEqual(
            engine.delivery("问了。", question, "男"),
            engine.delivery("问了。", "他在犹豫。", "男"),
        )
        self.assertLess(
            engine.pause_after(question, "等会儿，他问的谁？", False),
            engine.pause_after(question, "后来他给维护者发了一封邮件。", False),
        )
        self.assertNotIn(
            "照着这个提示做", engine.delivery("试一下。", "照着这个提示做", "女")
        )
        self.assertFalse(episode.questionable("我倒觉得还有一种可能。", ""))
        self.assertTrue(episode.questionable("我换了新手机。", ""))

    @unittest.skipUnless(find_spec("numpy"), "media runtime")
    def test_custom_voice_uses_fixed_speakers_and_context(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        import numpy as np

        voice = engine.ConversationalVoice.__new__(engine.ConversationalVoice)
        voice.model = Mock()
        voice.model.generate_custom_voice.return_value = [
            SimpleNamespace(sample_rate=engine.RATE, audio=np.ones(256))
        ]
        for role, speaker in [("女", "serena"), ("男", "aiden")]:
            wave = voice.synthesize(role, "问了。", "他问了吗？")
            params = voice.model.generate_custom_voice.call_args.kwargs
            self.assertEqual(len(wave), 256)
            self.assertEqual(params["speaker"], speaker)
            self.assertEqual(params["language"], "chinese")
            self.assertEqual(params["text"], "问了。")
            self.assertEqual(
                params["instruct"], engine.delivery("问了。", "他问了吗？", role)
            )
        voice.model.generate_custom_voice.return_value = []
        with self.assertRaises(ConversionError):
            voice.synthesize("女", "问了。", "")

    def test_max_calls_counts_retries(self):
        send = episode.bounded(lambda *_: True)
        for _ in range(120):
            self.assertTrue(send({}, 90))
        with self.assertRaises(ConversionError):
            send({}, 90)

    def test_source_overlap_and_repeated_claims(self):
        rows = [
            [0, "使用客户端时，可以通过操作系统接口打开文档。"],
            [42, "嘉宾分享了在郊外骑车的故事。"],
        ]
        part = [
            {"text": text, "sources": [0]}
            for text in [
                "提到客户端，有什么例子？",
                "可以通过操作系统接口打开文档。",
                "嘉宾换了一台新电脑。",
                "无法通过操作系统接口打开文档。",
            ]
        ]
        self.assertEqual(episode.filter_pairs(part, rows, "zh"), part[:2])
        self.assertFalse(
            episode.relevant("大家正在办公室讨论项目。", rows[1][1], "", "zh")
        )
        self.assertTrue(
            episode.relevant(
                "这句依据来自英文原文。", "Here is the English source.", "", "en"
            )
        )
        with patch("services.soulx.voice.english_words", return_value={"word"}):
            self.assertEqual(engine.spoken("word Qxyz"), "word Q X Y Z")

    def test_recover_short_episode_from_unused_source(self):
        rows = [[0, "为什么愿意参加这次志愿活动？因为离家很近。每天只要步行就能到。"]]
        parts = [[]]

        def send(batch, _):
            self.assertEqual(batch["material"]["原稿"], rows[0][1])
            return {
                "turns": [
                    {
                        "追问": "为什么愿意参加这次志愿活动？",
                        "解释": "因为离家很近。",
                        "细节": "每天只要步行就能到。",
                    }
                ]
            }

        episode.enrich(
            parts, [([0], {0: "志愿活动"})], rows, send, "zh", lambda _: None
        )
        self.assertEqual(len(parts[0]), 2)
        self.assertEqual(parts[0][-1]["sources"], [0])

    def test_missing_final_third(self):
        data = source()
        rows = dialogue.blocks(data["lines"])

        def send(batch, _):
            ids = batch["material"]["passages"]
            return {
                "points": [{"text": "团队介绍了开源活动", "id": ids[0]["id"]}]
                if ids[-1]["id"] < len(rows) * 0.66
                else []
            }

        with self.assertRaises(ConversionError):
            episode.read_sections(rows, data["title"], send, "zh", lambda _: None)

    @unittest.skipUnless(find_spec("av") and find_spec("numpy"), "media runtime")
    def test_real_codec_thirteen_minutes_and_short_audio_rejection(self):
        import numpy as np

        script = {
            "title": "测试对谈",
            "full": True,
            "chapters": [{"title": "后半段话题", "index": 20}],
            "turns": [
                {"speaker": "女" if i % 2 == 0 else "男", "text": "测试一句话。"}
                for i in range(40)
            ],
        }
        # Keep only the synthesized wave fake. Encode and decode the full MP3.
        with patch(
            "services.soulx.voice.render_turn", return_value=np.zeros(engine.RATE * 19)
        ):
            audio = engine.mix(script, None, lambda _: None)
        self.assertGreater(len(audio), 8 * 1024**2)
        self.assertLess(len(audio), 12 * 1024**2)
        self.assertGreater(script["turns"][20]["start"], 380)
        self.assertTrue(780 < script["duration"] < 800)
        with (
            patch(
                "services.soulx.voice.render_turn", return_value=np.zeros(engine.RATE)
            ),
            self.assertRaisesRegex(ConversionError, "5 到 15 分钟"),
        ):
            engine.mix(script, None, lambda _: None)

    def test_fails_closed_on_empty_material(self):
        with self.assertRaises(ConversionError):
            dialogue.write_script(source(), lambda *_: {"points": []}, lambda _: None)

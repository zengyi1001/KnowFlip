import copy
import unittest
from unittest.mock import patch

from paperflow import ConversionError, direction, episode_editor
from services.soulx import soulx


def scene(tone="轻松", source="一次有趣的误会。"):
    return {
        "title": "假期回顾",
        "turns": [
            {"text": x, "speaker": "男" if i % 2 else "女", "sources": [0]}
            for i, x in enumerate(
                [
                    "他们看到什么了？",
                    "原本想画只猫，结果画成了小老虎。",
                    "那倒是个有趣的发现。",
                    "听说最后他们决定，就把这只小老虎留下来了。",
                ]
            )
        ],
        "evidence": {"0": {"text": source}},
    }, {"genre": "生活", "tone": tone, "sections": [tone]}


class DirectionTests(unittest.TestCase):
    def test_plan_is_closed_and_can_raise_severity(self):
        style = {"genre": "综合", "tone": "平实", "sections": ["轻松", "平实", "严肃"]}
        names = ["假期回顾", "劳动维权的成本", "信用记录"]
        self.assertEqual(
            direction.plan(style, names)["sections"], ["轻松", "严肃", "严肃"]
        )
        for raw in [
            None,
            "轻松",
            {},
            dict(style, genre="其他"),
            dict(style, tone=[]),
            dict(style, sections=["轻松"]),
            dict(style, sections=["轻松", {}, None]),
        ]:
            self.assertIsNone(direction.plan(raw, names))
        self.assertEqual(
            direction.plan(dict(style, tone="沉重"), names)["sections"], ["沉重"] * 3
        )

    def test_unsafe_or_misaligned_cues_are_ignored(self):
        item = {"id": 3, "cue": "laughter", "boundary": 1}
        for k, v in [
            ("id", True),
            ("id", 1),
            ("id", 5),
            ("cue", []),
            ("cue", "coughing"),
            ("cue", "<|sigh|>"),
            ("boundary", True),
            ("boundary", 0),
            ("boundary", 13),
        ]:
            self.assertEqual(
                direction.suggestions({"cues": [{**item, k: v}]}, 2, 5), {}
            )
        self.assertEqual(
            direction.suggestions({"cues": [item, dict(item, cue="sigh")]}, 2, 5),
            {3: ("laughter", 1)},
        )
        for tone, source, event, n in [
            ("严肃", "普通讨论", "laughter", 1),
            ("沉重", "普通讨论", "sigh", 1),
            ("平实", "普通讨论", "laughter", 1),
            ("轻松", "受伤", "laughter", 1),
            ("轻松", "a terrible accident caused two victims", "sigh", 1),
            ("轻松", "普通讨论", "breathing", 1),
            ("轻松", "普通讨论", "sigh", 2),
        ]:
            script, style = scene(tone, source)
            direction.apply(
                script, style, {t["text"]: (event, n) for t in script["turns"]}
            )
            self.assertFalse(any("cue" in t for t in script["turns"]))

    def test_audit_keeps_words_and_assigns_by_corrected_line(self):
        script, style = scene()
        original = copy.deepcopy(script)

        def send(batch, timeout):
            self.assertIn("cues", batch["instruction"])
            self.assertEqual(batch["material"]["播音基调"], style)
            self.assertEqual(batch["material"]["台词"][1]["节"], 1)
            return {"turns": [], "cues": [{"id": 1, "cue": "laughter", "boundary": 1}]}

        candidates = {}
        turns = episode_editor.audit(
            script["turns"],
            [[0, "趣事"]],
            send,
            "zh",
            self.fail_if_error,
            style=style,
            candidates=candidates,
        )
        self.assertEqual(turns, original["turns"])
        direction.apply(script, style, candidates)
        self.assertEqual(
            soulx.inputs(turns)[1], "[S2]原本想画只猫，<|laughter|>结果画成了小老虎。"
        )
        self.assertEqual([soulx.without_cue(t) for t in turns], original["turns"])
        self.assertEqual(script["evidence"], original["evidence"])

    @staticmethod
    def fail_if_error(progress):
        assert "检查归因" in progress

    def test_boundaries_survive_pronunciation_and_forbid_arbitrary_tokens(self):
        t = {
            "speaker": "女",
            "text": "测试了AI，效果还是挺不错的。",
            "cue": "sigh",
            "cue_after": "测试了AI，",
        }
        self.assertIn("人工智能，<|sigh|>", soulx.inputs([t])[0])
        for other in [
            dict(t, cue_after="更新后，"),
            dict(t, cue="abcdef"),
            dict(t, cue_after="测试了AI"),
        ]:
            self.assertNotIn("<|", soulx.inputs([other])[0])
        for raw in ("[S2]你好。", "<|laughter|>你好。"):
            with self.assertRaises(ConversionError):
                soulx.inputs([dict(t, text=raw)])

    def test_spacing_and_per_episode_laughter_cap(self):
        script, style = scene()
        style["sections"] = ["轻松"] * 4
        script["chapters"] = [{"index": i} for i in [0, 5, 10, 15]]
        turns = []
        candidates = {}
        for i in range(20):
            line = f"第{i}个故事，" + "一段比较长的解释，" * 7
            turns.append({"text": line, "sources": [0]})
            if i in [4, 5, 10, 15]:
                candidates[line] = ("laughter" if i <= 10 else "sigh", 1)
        script["turns"] = turns
        direction.apply(script, style, candidates)
        self.assertEqual([i for i, t in enumerate(turns) if "cue" in t], [4, 15])

    def test_failed_tagged_voice_gets_clean_retake(self):
        script, style = scene()
        t = script["turns"][1]
        direction.apply(script, style, {t["text"]: ("laughter", 1)})
        calls = []

        def render(group, notify):
            calls.append(soulx.inputs(group))
            return [t["text"] for t in group]

        with (
            patch("services.soulx.voice.shape", side_effect=lambda x: x),
            patch(
                "services.soulx.voice.readback",
                side_effect=[(score, "") for score in [1, 0.55, 0.96, 1, 1, 1]],
            ),
        ):
            list(soulx.dialogue(script, render, object(), lambda _: None))
        self.assertIn("<|laughter|>", calls[0][1])
        self.assertNotIn("<|", calls[1][0])
        self.assertNotIn("cue", t)

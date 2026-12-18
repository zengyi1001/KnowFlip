import os
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from paperflow import ConversionError
from services.soulx import soulx
from services.soulx import voice as engine


def scene():
    return {
        "title": "录音的细节",
        "turns": [
            {"speaker": "女", "text": "这段录音能听到两个人在说话吗？"},
            {"speaker": "男", "text": "从这儿开始，能听到两个人的声音。"},
        ],
    }


class SoulXTest(unittest.TestCase):
    def test_ras_probe_is_not_the_token_and_disabled_ras_draws_once(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from services.soulx.soulx_mlx import sample_token

        rng = Mock()
        rng.choice.side_effect = [0, 1, 0]
        param = SimpleNamespace(use_ras=True, win_size=5, tau_r=0.6)
        args = (rng, [0, 1], [0.5, 0.5], [1, 1, 0], [], 100, 99, param, True)
        self.assertEqual(sample_token(*args), 1)
        self.assertEqual(rng.choice.call_count, 2)
        param.use_ras = False
        self.assertEqual(sample_token(*args), 0)
        self.assertEqual(rng.choice.call_count, 3)

    @unittest.skipUnless(find_spec("numpy"), "media runtime")
    def test_ras_repetition_fallback_does_not_unmask_early_eos(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        import numpy as np

        from services.soulx.soulx_mlx import sample_token

        rng = Mock()
        rng.choice.side_effect = [0, 1]
        param = SimpleNamespace(use_ras=True, win_size=4, tau_r=0.75)
        raw = np.array([-3000, -3001, 9000], dtype=np.float32)
        token = sample_token(rng, [0], [1.0], raw, [100, 100], 100, 99, param, False)
        self.assertEqual(token, 1)
        self.assertEqual(rng.choice.call_args.args, (2,))
        self.assertAlmostEqual(sum(rng.choice.call_args.kwargs["p"]), 1.0)

    def test_render_keeps_question_and_reply_together_and_respects_topic_edges(self):
        turns = [{"text": f"这是第{i}个话题。"} for i in range(19)]
        turns[7]["text"] = "那接下来呢？"
        groups = list(soulx.turn_groups(turns, [{"index": 13}]))
        self.assertEqual([start for start, _ in groups], [0, 7, 13])
        self.assertEqual(groups[1][1][:2], turns[7:9])
        self.assertEqual([t for _, group in groups for t in group], turns)
        for t in turns:
            t["text"] += "？"
        self.assertEqual([len(g) for _, g in soulx.turn_groups(turns, [])], [8, 8, 3])

    @unittest.skipUnless(find_spec("numpy"), "media runtime")
    def test_g_rate_is_unchanged_and_does_not_compress_fast_replies(self):
        import numpy as np

        self.assertAlmostEqual(soulx.FEMALE_RATE, 4.968)
        x = np.ones(engine.RATE, dtype=np.float32)
        with patch.object(soulx, "tempo") as tempo:
            self.assertIs(soulx.pace(x, "女", "那我还有一个问题。"), x)
            self.assertIs(soulx.pace(x, "男", "等一下。"), x)
            tempo.assert_not_called()

    def test_reaction_timing_depends_on_the_speakers_and_sentence(self):
        q = {"speaker": "女", "text": "标准会跟着改吗？"}
        quick = {"speaker": "男", "text": "等一下，怎么会？"}
        answer = {"speaker": "男", "text": "我原先也以为会变。"}
        more = dict(answer, speaker="女")
        gap = engine.dialogue_pause
        self.assertLess(gap(q, quick, "平实"), gap(q, answer, "平实"))
        self.assertLess(gap(q, answer, "平实"), gap(q, more, "平实"))
        self.assertLess(gap(q, more, "平实"), gap(q, more, "严肃"))

    def test_mandarin_inputs_are_bound_to_validated_roles(self):
        script = scene()
        lines = soulx.inputs(engine.with_credit(script["turns"]))
        self.assertTrue(lines[0].startswith("[S1]"))
        self.assertTrue(lines[1].startswith("[S2]从这里"))
        self.assertTrue(lines[2].endswith(engine.CREDIT))
        self.assertIn("这儿", script["turns"][1]["text"])
        for text in ["这里<|sigh|>停一下", "一段\n话", "两段\r话"]:
            with self.assertRaises(ConversionError):
                soulx.inputs([{"speaker": "男", "text": text}])

    def test_paper_lead_keeps_voice_across_consecutive_turns(self):
        lines = soulx.inputs(
            [
                {"speaker": "女", "text": "今天我们来讨论一篇论文。"},
                {"speaker": "女", "text": "作者遇到的难题是团队之间的协作。"},
                {"speaker": "男", "text": "各自用自己的工具不行吗？"},
                {"speaker": "女", "text": "可以，问题出在怎么交接。"},
            ]
        )
        self.assertEqual([line[:4] for line in lines], ["[S1]", "[S1]", "[S2]", "[S1]"])

    def test_names_are_checked_even_when_a_long_line_scores_well(self):
        self.assertTrue(
            soulx.pronunciation_mismatch("在《城市笔记》里", "读书", "在城市日记里")
        )
        self.assertFalse(
            soulx.pronunciation_mismatch("在《城市笔记》里", "读书", "在城市笔记里")
        )
        self.assertGreater(
            soulx.take_quality(0.95, False), soulx.take_quality(0.98, True)
        )
        self.assertGreater(
            soulx.take_quality(0.97, True), soulx.take_quality(0.48, False)
        )
        script = scene()
        script["title"] = "录音工作室的回忆"
        script["turns"][0]["text"] = "我想听听录音工作室那一期。"
        script["chapters"] = [{"index": 0, "title": "工作室"}]

        def render(group, notify):
            return [t["text"] for t in group]

        attempts = [
            (0.96, "我想听听录音办公室那一期"),
            (0.88, "我想听听录音办公室那一期"),
            (1, ""),
            (1, ""),
        ]
        with (
            patch("services.soulx.voice.shape", side_effect=lambda x: x),
            patch("services.soulx.voice.readback", side_effect=attempts),
        ):
            results = list(soulx.dialogue(script, render, object(), lambda _: None))
        self.assertEqual(script["review_sections"], [1])
        self.assertTrue(script["turns"][0]["check_pronunciation"])
        self.assertEqual(results[0][1], 0.96)

    def test_added_erhua_is_separate_from_lexical_er(self):
        self.assertTrue(
            soulx.pronunciation_mismatch("还有一件事", "体验", "还有一件事儿")
        )
        self.assertFalse(soulx.pronunciation_mismatch("他的女儿", "体验", "他的女儿"))

    def test_damaged_tokenizer_stops_before_any_model_import(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {}):
            home = Path(tmp)
            model = home / "cache/s3tokenizer/speech_tokenizer_v2_25hz.onnx"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"broken")
            with self.assertRaisesRegex(ConversionError, "分词器"):
                soulx.load_engine(home)

    def test_short_group_failure_and_single_turn_retake_keep_order(self):
        script = scene()
        script["turns"] *= 5
        calls = []

        def render(group, notify):
            calls.append(len(group))
            if len(calls) == 1:
                raise ValueError("no speech EOS")
            for i in range(len(group)):
                notify(i)
            return [turn["text"] for turn in group]

        statuses = []
        with (
            patch("services.soulx.voice.shape", side_effect=lambda x: x),
            patch(
                "services.soulx.voice.readback",
                side_effect=[(s, "") for s in [0.7, 0.97] + [1] * 10],
            ),
        ):
            waves = list(soulx.dialogue(script, render, object(), statuses.append))
        self.assertEqual(calls, [8, 8, 1, 3])
        self.assertEqual(
            [x for x, _ in waves],
            [t["text"] for t in engine.with_credit(script["turns"])],
        )
        self.assertEqual(waves[0][1], 0.97)
        self.assertTrue(statuses[-1].endswith("11/11"))

    @unittest.skipUnless(find_spec("av") and find_spec("numpy"), "media runtime")
    def test_mp3_timecodes_and_failed_retake_gate(self):
        import numpy as np

        script = scene()
        samples = np.sin(np.arange(24000) * 0.085) * 0.2
        clips = iter([(samples, 0.95)] * 3)
        audio = engine.mix(script, None, lambda _: None, dialogue=clips)
        self.assertGreater(len(audio), 20000)
        self.assertLess(script["turns"][1]["start"], 1.3)
        self.assertGreater(script["duration"], 4)
        self.assertEqual(script["credit"], engine.CREDIT)
        with self.assertRaisesRegex(ConversionError, "第 1 句"):
            engine.mix(scene(), None, lambda _: None, dialogue=iter([(samples, 0.42)]))

import json
import os
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from paperflow import ConversionError, duet, soulx


def scene():
    return {
        "title": "录音的细节",
        "turns": [
            {"speaker": "女", "text": "这段录音能听到两个人在说话吗？"},
            {"speaker": "男", "text": "从这儿开始，能听到两个人的声音。"},
        ],
    }


class SoulXTest(unittest.TestCase):
    def test_mandarin_inputs_are_bound_to_validated_roles(self):
        script = scene()
        lines = soulx.inputs(duet.with_credit(script["turns"]))
        self.assertTrue(lines[0].startswith("[S1]"))
        self.assertTrue(lines[1].startswith("[S2]从这里"))
        self.assertTrue(lines[2].endswith(duet.CREDIT))
        self.assertIn("这儿", script["turns"][1]["text"])
        for text in ["这里<|sigh|>停一下", "一段\n话", "两段\r话"]:
            with self.assertRaises(ConversionError):
                soulx.inputs([{"speaker": "男", "text": text}])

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
            patch("paperflow.duet.shape", side_effect=lambda x: x),
            patch("paperflow.duet.readback", side_effect=attempts),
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

    def test_partial_install_does_not_silently_use_other_voices(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"READPETAL_SOULX_HOME": tmp}),
        ):
            self.assertIsNone(duet.available(True))
            with (
                patch("paperflow.duet.prepare", return_value=scene()),
                self.assertRaises(ConversionError),
            ):
                duet.produce({}, lambda _: None)

    def test_isolated_worker_replaces_current_pid_with_validated_script_only(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"READPETAL_SOULX_HOME": tmp}),
        ):
            folder = Path(tmp)
            with (
                patch("paperflow.duet.prepare", return_value=scene()),
                patch("os.execve", side_effect=SystemExit) as run,
                self.assertRaises(SystemExit),
            ):
                duet.produce({"dsh": {"key": "private"}}, lambda _: None, folder)
            binary, args, env = run.call_args.args
            self.assertEqual(binary, str(folder / "env/bin/python"))
            self.assertEqual(args[:4], [binary, "-m", "paperflow.soulx", tmp])
            self.assertEqual(json.loads((folder / "script.json").read_text()), scene())
            self.assertNotIn("private", args)
            self.assertTrue((Path(env["PYTHONPATH"]) / "paperflow/soulx.py").is_file())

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
            patch("paperflow.duet.shape", side_effect=lambda x: x),
            patch(
                "paperflow.duet.readback",
                side_effect=[(s, "") for s in [0.7, 0.97] + [1] * 10],
            ),
        ):
            waves = list(soulx.dialogue(script, render, object(), statuses.append))
        self.assertEqual(calls, [8, 8, 1, 3])
        self.assertEqual(
            [x for x, _ in waves],
            [t["text"] for t in duet.with_credit(script["turns"])],
        )
        self.assertEqual(waves[0][1], 0.97)
        self.assertTrue(statuses[-1].endswith("11/11"))

    @unittest.skipUnless(find_spec("av") and find_spec("numpy"), "media runtime")
    def test_mp3_timecodes_and_failed_retake_gate(self):
        import numpy as np

        script = scene()
        samples = np.sin(np.arange(24000) * 0.085) * 0.2
        clips = iter([(samples, 0.95)] * 3)
        audio = duet.mix(script, None, lambda _: None, dialogue=clips)
        self.assertGreater(len(audio), 20000)
        self.assertLess(script["turns"][1]["start"], 1.3)
        self.assertGreater(script["duration"], 4)
        self.assertEqual(script["credit"], duet.CREDIT)
        with self.assertRaisesRegex(ConversionError, "第 1 句"):
            duet.mix(scene(), None, lambda _: None, dialogue=iter([(samples, 0.42)]))

import copy
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from paperflow import ConversionError, duet, episode_editor, soulx
from tools.dsh_podcast import selection


class TestEditorialReview(unittest.TestCase):
    def setUp(self):
        self.rows = [
            [0, "是审稿人发现遗漏。那份初稿漏掉了图片标号。"],
            [18, "作者逐一核对数据后补回了标号。没有重新测量。"],
            [42, "随后通过审核。"],
        ]
        self.pairs = [
            {
                "女声": "为什么要改稿？",
                "男声": "初稿漏掉了图片标号，审稿人提了出来。",
                "sources": [0],
                "section": 1,
            },
            {
                "女声": "作者拿到意见，先逐一核对数据。",
                "男声": "然后补回了标号？",
                "sources": [1],
                "section": 1,
            },
            {
                "女声": "对，数据没有重新测量。",
                "男声": "这一点很容易听错。",
                "sources": [1],
                "section": 1,
            },
        ]

    def check(self, pairs):
        return episode_editor.parse_pairs(pairs, self.rows, [(1, [0, 1])], [])[1]

    def test_sequences_and_coverage(self):
        part = self.check(self.pairs)
        self.assertEqual(len(part), 6)
        self.assertEqual(
            part[2], {"text": "作者拿到意见，先逐一核对数据。", "sources": [1]}
        )
        for bad in [None, [], self.pairs[:1], self.pairs[::-1] + self.pairs[:1]]:
            with self.assertRaises(ValueError):
                self.check(bad)
        with self.assertRaisesRegex(ValueError, "请覆盖第2节"):
            more = [dict(p, section=2) for p in self.pairs[1:]]
            episode_editor.parse_pairs(
                [*self.pairs[:2], more[-1]], self.rows, [(1, [0, 1]), (2, [2])], []
            )
        with self.assertRaises(ValueError):
            episode_editor.parse_pairs(self.pairs, self.rows, [(1, [0, 1])], part)

    def test_audit_only_corrects_supplied_evidence(self):
        turns = self.check(self.pairs)

        def apply(edits):
            def send(batch, timeout):
                self.assertEqual(set(batch["material"]["原文"]), {0, 1})
                return {"turns": edits}

            return episode_editor.audit(turns, self.rows, send, "zh", lambda s: None)

        fixed = {"id": 1, "text": "审稿人看出原稿少了图片标号。", "sources": [0]}
        self.assertEqual(apply([fixed])[1]["text"], fixed["text"])
        self.assertEqual(apply([]), turns)
        with self.assertRaises(ConversionError):
            apply([fixed, fixed])
        for invalid in [
            dict(fixed, id=-1),
            dict(fixed, id=True),
            dict(fixed, sources=[2]),
            dict(fixed, text="少了36个图片标号。"),
            None,
        ]:
            with self.assertRaises(ConversionError):
                apply([invalid])

    def test_preserve_speaker_and_question(self):
        for bad in [
            "你看过这些图吗？",
            "王老师指出这个问题了吗？",
            "他自己发现的吗？",
            "标注不全。",
        ]:
            self.assertFalse(
                episode_editor.keep_exchange(
                    "家里人发现的吗？", bad, "原来的标注不全。", False
                )
            )
        self.assertTrue(
            episode_editor.keep_exchange(
                "过程顺利吗？", "修改过程顺利吗？", "中间有波折。", False
            )
        )
        self.assertFalse(
            episode_editor.keep_exchange(
                "怎么改的？", "图中少了标号。", "图中少了标号。", True
            )
        )

    def test_balance_retains_wording_sources_and_chapter_offsets(self):
        line = "一个地方的资料应该归档存放。另一份材料则应该尽快转交负责核查的部门。"
        turns = [
            {"text": t, "sources": [i]}
            for i, t in enumerate([line, "明白。", line, "可以。"])
        ]
        chapters = [{"index": 0}, {"index": 2}]
        out = episode_editor.balance(turns, chapters)
        self.assertGreater(len(out), 4)
        self.assertEqual(
            "".join(t["text"] for t in out), "".join(t["text"] for t in turns)
        )
        self.assertEqual(out[chapters[1]["index"]]["sources"], [2])
        self.assertEqual(out[1]["sources"], [0])

    def test_correct_model_selection(self):
        patch = "- id: agent-default-model\n  config:\n    provider: deepseek-account\n    model: 'deepseek-flash'\n    extra: omitted\n- id: other\n    model: unrelated\n"
        self.assertEqual(
            selection(patch),
            {"provider": "deepseek-account", "model": "deepseek-flash"},
        )
        for invalid in [
            "",
            patch.replace("deepseek-account", "other"),
            patch.replace("agent-default-model", "other"),
        ]:
            with self.assertRaises(SystemExit):
                selection(invalid)

    def test_dsh_selection_in_worker(self):
        job = {"transcript": {}, "dsh": {"path": "a", "key": "b"}}
        with (
            patch.object(duet, "normalize", return_value={}),
            patch.object(duet, "source_language", return_value="zh"),
            patch.object(duet, "dsh_client") as client,
            patch.object(duet, "local_client") as local,
            patch.object(duet, "write_script", return_value={}) as writer,
        ):
            progress = [].append
            duet.prepare(job, progress)
            writer.assert_called_once_with({}, client.return_value, progress, dsh=True)
            local.assert_not_called()

    def test_review_hints_do_not_rewrite_dialogue(self):
        s = {
            "source_language": "zh",
            "turns": [
                {"text": "这次跑了三公里。", "sources": [0]},
                {"text": "路程花了多久？", "sources": [0]},
                {"text": "他拿了块奖牌。", "sources": [1]},
                {"text": "另外一场一共跑了八公里。", "sources": [1]},
            ],
            "evidence": {
                "0": {"text": "跑了3公里"},
                "1": {"text": "这一场跑了六公里，拿了奖牌。"},
            },
            "chapters": [{"index": 0}, {"index": 2}],
        }
        original = copy.deepcopy(s)
        self.assertEqual(episode_editor.review_sections(s), [1, 2])
        self.assertEqual([i for i, _ in episode_editor.review_hints(s)], [1, 3])
        s["source_language"] = "en"
        self.assertEqual(episode_editor.review_sections(s), [1])
        self.assertEqual(s["turns"], original["turns"])

    def test_outside_section_and_numbers_are_rejected(self):
        for k, v in [
            ("section", True),
            ("section", 2),
            ("女声", "出现了14张图片吗？"),
            ("sources", [True]),
            ("sources", [2]),
            ("男声", "我当时研究了整件事。"),
        ]:
            changed = copy.deepcopy(self.pairs)
            changed[0][k] = v
            with self.assertRaises(ValueError):
                self.check(changed)

    def test_no_unaudited_draft_fallback(self):
        with patch.object(
            episode_editor, "outline", return_value=("年度回顾", ["社团活动"] * 5, None)
        ):

            def send(batch, timeout):
                self.assertIn("原文", batch["material"]["本次录音"][0])
                if batch["duet"] == "review":
                    self.assertIn("草稿", batch["material"])
                    return {"turns": []}
                return {"turns": self.pairs}

            with self.assertRaisesRegex(ConversionError, "未通过复核"):
                episode_editor.compose(
                    {"title": "年度回顾"},
                    self.rows,
                    [([0, 1], {})] * 5,
                    send,
                    "zh",
                    lambda _: None,
                )

    @unittest.skipUnless(find_spec("av") and find_spec("numpy"), "media runtime")
    def test_female_tempo_without_pitch_shift(self):
        import numpy as np

        signal = np.sin(np.arange(72000) * 2 * np.pi * 225 / 24000).astype("float32")
        self.assertIs(soulx.pace(signal, "男"), signal)
        tiny = signal[:12000]
        self.assertIs(soulx.pace(tiny, "女"), tiny)
        out = soulx.pace(signal, "女")
        self.assertTrue(0.87 < len(out) / len(signal) < 0.94)
        peak = np.argmax(abs(np.fft.rfft(out[6000:30000])))
        self.assertAlmostEqual(peak, 225, delta=2)

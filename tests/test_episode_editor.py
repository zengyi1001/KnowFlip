import copy
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from paperflow import ConversionError, duet, episode_editor
from services.soulx import soulx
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

    def test_batch_repair_before_later_review_preserves_verified_edits(self):
        turns = self.check(self.pairs) + [
            {"text": f"讨论的是{chr(0x4E00 + i) * 7}文件。", "sources": [1]}
            for i in range(28)
        ]
        prompts = []

        def send(batch, timeout):
            m = batch["material"]
            prompts.append(m)
            if len(prompts) == 1:
                return {
                    "turns": [
                        {"id": 1, "text": "她说，初稿漏掉了图片标号。", "sources": [0]},
                        {"id": 2, "text": "作者逐一核查了所有数据。", "sources": [1]},
                    ]
                }
            if len(prompts) == 2:
                self.assertEqual([x["id"] for x in m["需要修改"]], [1])
                self.assertIn("她说", m["台词"][1]["text"])
                return {
                    "turns": [
                        {
                            "id": 1,
                            "text": "按她的说法，初稿漏了图片标号。",
                            "sources": [0],
                        },
                        {"id": 2, "text": "作者根本没核对。", "sources": [1]},
                    ]
                }
            return {"turns": []}

        reviewed = episode_editor.audit(turns, self.rows, send, "zh", lambda _: None)
        self.assertEqual([m["台词"][0]["id"] for m in prompts], [0, 0, 32])
        self.assertEqual(reviewed[1]["text"], "按她的说法，初稿漏了图片标号。")
        self.assertEqual(reviewed[2]["text"], "作者逐一核查了所有数据。")
        self.assertEqual(turns, self.check(self.pairs) + turns[6:])

    def test_unresolved_review_is_bounded_and_error_identifies_batch(self):
        prompts = []

        def send(batch, timeout):
            prompts.append(batch)
            return {
                "turns": [{"id": 1, "text": "他说，审稿人提了建议。", "sources": [0]}]
            }

        with self.assertRaisesRegex(ConversionError, "第 1–6 句"):
            episode_editor.audit(
                self.check(self.pairs), self.rows, send, "zh", lambda _: None
            )
        self.assertEqual(len(prompts), 3)

    def test_bad_reference_does_not_commit_other_edits_on_retry(self):
        turns = self.check(self.pairs)
        prompts = []

        def send(batch, timeout):
            prompts.append(batch)
            if len(prompts) == 1:
                return {
                    "turns": [
                        {"id": 1, "text": "初稿漏掉了图片标号。", "sources": [0]},
                        {"id": 2, "text": "作者逐一核对数据。", "sources": [77]},
                    ]
                }
            return {"turns": []}

        self.assertEqual(
            episode_editor.audit(turns, self.rows, send, "zh", lambda _: None), turns
        )
        self.assertEqual(len(prompts), 2)
        self.assertIn("revision", prompts[1]["material"])

    def test_assembly_rejection_does_not_evict_last_review(self):
        job = {"transcript": {}, "dsh": {"path": "a", "key": "b"}}
        with (
            patch.object(duet, "normalize", return_value={}),
            patch.object(duet, "source_language", return_value="zh"),
            patch.object(duet, "dsh_client"),
            patch.object(duet.recovery, "Journal") as journal,
            patch.object(
                duet,
                "write_script",
                side_effect=episode_editor.AssemblyError("总长度不足"),
            ),
            self.assertRaisesRegex(ConversionError, "总长度不足"),
        ):
            duet.prepare(job, lambda _: None, folder="local")
        journal.return_value.reject_last.assert_not_called()

    def test_broadcast_retry_budgets_each_exchange(self):
        parts = {1: self.check(self.pairs)}
        prompts = []

        def send(batch, timeout):
            prompts.append(batch["material"].get("revision"))
            if len(prompts) == 1:
                return {"turns": []}
            return {"turns": [dict(p, id=i) for i, p in enumerate(self.pairs, 1)]}

        goal = sum(episode_editor.units(t["text"]) for t in parts[1])
        result = episode_editor.broadcast(
            parts, [(1, [0, 1])], self.rows, [], send, "zh", goal, lambda _: None
        )
        self.assertEqual(result, parts)
        self.assertIsNone(prompts[0])
        self.assertIn(f"每组两句合计约{round(goal / 3)}个汉字", prompts[1])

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
        line = "我们再来看看这个问题的另一面。"
        self.assertIs(soulx.pace(signal, "男", line), signal)
        tiny = signal[:12000]
        self.assertIs(soulx.pace(tiny, "女", line), tiny)
        self.assertIs(soulx.pace(signal, "女", "是啊。"), signal)
        fast = signal[:48000]
        self.assertIs(soulx.pace(fast, "女", line), fast)
        out = soulx.pace(signal, "女", line)
        # Measure voiced duration, excluding the tempo filter's tail padding.
        active = np.flatnonzero(abs(out) > 0.005)
        seconds = (active[-1] - active[0] + 1) / 24000
        self.assertAlmostEqual(14 / seconds, 4.97, delta=0.12)
        peak = np.argmax(abs(np.fft.rfft(out[6000:30000])))
        self.assertAlmostEqual(peak, 225, delta=2)

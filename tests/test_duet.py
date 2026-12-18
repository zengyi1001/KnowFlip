import json
import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import patch

from paperflow import ConversionError, dialogue, duet
from paperflow.changelog import parse_episode
from paperflow.share import parse
from paperflow.web import app
from services.soulx import voice as engine

SAMPLE = {
    "title": "Learning to listen",
    "url": "https://changelog.com/podcast/123",
    "origin": "字幕",
    "lines": [
        [
            i * 90,
            "We wanted to find out why the words in this example are so hard to understand, and we looked at the recording and listened to it again. "
            * 3,
        ]
        for i in range(4)
    ],
}
MANDARIN = {
    **SAMPLE,
    "title": "一次开源社区的访谈",
    "lines": [
        [
            i * 90,
            "我们聊起了开源社区里的贡献者。第一次提交 Pull Request 时，维护者是怎样解释这个项目的？有些问题只有实际参与了，才能理解背后的原因。"
            * 2,
        ]
        for i in range(4)
    ],
}
LINES = [
    "你听过一段录音，明明每个字都认识，连起来却听不清吗？",
    "节目里正好有人讲了这件事。他们想找出那句话为什么那么难懂。",
    "最先做的是什么？",
    "他们决定把录音找出来，先回到说话的那个瞬间，再听一次。",
    "所以要从声音本身找线索。那他们是在什么地方听不懂的呢？",
    "这是他们要弄明白的问题。只看文字，未必能知道听起来是什么感觉。",
    "那再放一遍就有答案了？",
    "还不能下结论。我们只知道他们又听了那段录音，没听到最终的结果。",
    "我觉得这个区别很重要。有时候听懂一句话，和知道为什么听不懂，是两回事。",
    "所以再听的时候，可以留心自己究竟是在哪个地方开始跟不上了。",
]


def draft():
    return {
        "title": "录音里的一句话",
        "turns": [{"text": text, "sources": [i % 2]} for i, text in enumerate(LINES)],
    }


class DuetTest(unittest.TestCase):
    def test_publisher_and_anchor(self):
        page = '<title>Interview &amp; audio</title><div class="transcript-item"><div class="transcript-item-text">'
        page += (
            '<p>First [<a class="timestamp" href="#t=01:10.5">01:10.5</a>] Second</p>'
        )
        page += "<p>another turn</p>" * 4
        page += '</div></div><div class="transcript-item transcript-item--break"><div class="transcript-item-text"><p>footer</p></div></div>'
        title, lines, _ = parse_episode(page)
        self.assertEqual(title, "Interview & audio")
        self.assertEqual(lines[:2], [[0, "First"], [70.5, "Second"]])
        self.assertEqual(len(lines), 6)
        self.assertEqual(
            parse(SAMPLE["url"] + "?ref=foo").at(70), SAMPLE["url"] + "#t=70"
        )
        for bad in [
            "https://changelog.com.evil/podcast/123",
            "https://changelog.com/podcast/12/x",
        ]:
            with self.assertRaises(ConversionError):
                parse(bad)

    def test_long_input_is_fully_batched(self):
        lines = [
            [i * 10, "sample number " + str(i) + " with a complete sentence. " * 14]
            for i in range(460)
        ]
        rows = dialogue.blocks(lines)
        batches = list(dialogue.batches(rows))
        self.assertGreater(len(batches), 4)
        self.assertEqual([x["id"] for b in batches for x in b], list(range(len(rows))))
        self.assertTrue(all(len(dialogue.compact(b).encode()) < 33000 for b in batches))

    def test_both_source_languages_keep_mandarin_output(self):
        for source, lang, label in [(MANDARIN, "zh", "中文"), (SAMPLE, "en", "英文")]:
            calls = []

            def send(
                batch, timeout, calls=calls, lang=lang, label=label, source=source
            ):
                calls.append(batch["duet"])
                self.assertEqual(batch["language"], lang)
                self.assertNotIn("{source}", batch["instruction"])
                self.assertNotIn("{conflict}", batch["instruction"])
                if lang == "zh":
                    self.assertNotIn("以英文为准", batch["instruction"])
                    self.assertNotIn("中中文", batch["instruction"])
                self.assertIn(label + "节目", batch["instruction"])
                self.assertNotIn(source["url"], json.dumps(batch))
                if batch["duet"] == "extract":
                    return {
                        "points": [{"id": i, "text": "一段访谈。"} for i in range(4)]
                    }
                if batch["duet"] == "plan":
                    return {"ids": [0, 1], "question": "如何理解？"}
                return draft()

            result = dialogue.write_script(source, send, lambda _: None)
            self.assertEqual(calls, ["extract", "plan", "compose", "review"])
            self.assertEqual(
                result["evidence"]["1"]["text"].strip(), source["lines"][1][1].strip()
            )
            self.assertEqual(result["turns"][0]["text"], LINES[0])

    def test_short_dsh_tone_in_existing_requests(self):
        calls = []

        def send(batch, timeout):
            stage = batch["duet"]
            calls.append(stage)
            if stage == "extract":
                return {"points": [{"id": i, "text": "录音故事"} for i in range(4)]}
            if stage == "plan":
                self.assertIn("direction", batch["instruction"])
                return {
                    "ids": [0, 1],
                    "question": "发生了什么？",
                    "direction": {
                        "genre": "生活",
                        "tone": "轻松",
                        "sections": ["轻松"],
                    },
                }
            self.assertEqual(batch["material"]["播音基调"]["tone"], "轻松")
            if stage == "compose":
                return draft()
            self.assertIn("cues", batch["instruction"])
            return dict(draft(), cues=[{"id": 1, "cue": "laughter", "boundary": 1}])

        result = dialogue.write_script(SAMPLE, send, lambda _: None, dsh=True)
        self.assertEqual(result["turns"][1]["cue"], "laughter")
        self.assertEqual(result["turns"][1]["text"], LINES[1])
        self.assertEqual(calls, ["extract", "plan", "compose", "review"])

    def test_mandarin_context_keeps_original_times_after_edit(self):
        rows = [
            [0, "第一稿不满意。"],
            [40, "他们又改了几次。"],
            [80, "最终在第3次完成。"],
            [200, "另一个故事。"],
        ]
        windows = dialogue.source_windows(rows, [1, 3], "zh")
        self.assertEqual(windows, {1: [0, 1, 2], 3: [3]})
        self.assertEqual(dialogue.source_windows(rows, [1, 3], "en"), {1: [1], 3: [3]})
        script = draft()
        for i, turn in enumerate(script["turns"]):
            turn["sources"] = [1 if i % 2 == 0 else 3]
        script["turns"][0]["text"] = "听说他们改了3次？"
        adapted = dialogue.validate(script, [1, 3], rows, windows=windows)
        self.assertEqual(adapted["turns"][0]["sources"], [0, 1, 2])
        self.assertEqual(adapted["evidence"]["2"]["time"], 80)
        edited = duet.revised({"lines": rows}, adapted)
        self.assertEqual(edited["evidence"], adapted["evidence"])

    def test_mandarin_hosts_are_listeners(self):
        script = draft()
        script["turns"][0]["text"] = "咱们当时怎么决定要录这个节目的？"
        with self.assertRaisesRegex(ValueError, "第三人称"):
            dialogue.validate(script, {0, 1}, MANDARIN["lines"], reported=True)

    def test_mandarin_requires_adequate_source_and_consent(self):
        self.assertEqual(dialogue.source_language(MANDARIN), "zh")
        for short in ("中文", "只有标题。", "abc " * 500, "日本語の番組です。" * 100):
            with self.assertRaises(ConversionError):
                dialogue.source_language({**MANDARIN, "lines": [[0, short]]})
        with (
            patch.dict(app.config, DSH_SOCKET="/fake"),
            patch("paperflow.duet.available", return_value="dsh"),
            patch(
                "paperflow.import_jobs.launch", return_value=({"job": "sample"}, 202)
            ) as launch,
        ):
            client = app.test_client()
            headers = {"X-Document": "duet"}
            self.assertEqual(
                client.post("/api/duet", headers=headers, json=MANDARIN).status_code,
                422,
            )
            launch.assert_not_called()
            headers["X-PaperFlow-AI"] = "b" * 32
            self.assertEqual(
                client.post("/api/duet", headers=headers, json=MANDARIN).status_code,
                202,
            )
            launch.assert_called_once()

    def test_evidence_and_repair(self):
        calls = []

        def send(data, timeout):
            calls.append(data["duet"])
            self.assertNotIn(SAMPLE["url"], json.dumps(data))
            if data["duet"] == "extract":
                return {
                    "points": [{"id": i, "text": "先回放一段录音。"} for i in range(4)]
                }
            if data["duet"] == "plan":
                return {"question": "为什么听不清？", "ids": [0, 1]}
            result = draft()
            if data["duet"] == "review" and calls.count("review") == 1:
                result["turns"][2]["sources"] = [999]
            return result

        result = dialogue.write_script(SAMPLE, send, lambda _: None)
        self.assertEqual(
            calls, ["extract", "plan", "compose", "review", "compose", "review"]
        )
        self.assertEqual(result["evidence"]["1"]["time"], 90)
        self.assertEqual([t["speaker"] for t in result["turns"]], ["女", "男"] * 5)

    def test_local_scenes_bind_turns_to_original_passages(self):
        parts = [{"id": 21, "source": "first"}, {"id": 304, "source": "second"}]
        data = {"passages": parts}
        seen = []

        def run(prompt, material, temperature):
            if isinstance(material, str):
                return "这是一段中文转述。"
            if "原稿" in material:
                seen.append(material["原稿"])
            return json.dumps(
                {
                    "标题": "电脑换了一年",
                    "提问": "为什么换系统",
                    "解释": "因为他想了解日常使用的难处",
                    "追问": "那借一台呢？",
                    "细节": "只用一两天，很难遇上问题。",
                    "确认": "他希望自己每天都用它。",
                    "回应": "所以用了一年。",
                }
            )

        data["draft"] = dialogue.local_scenes("compose", data, run)
        script = dialogue.local_scenes("review", data, run)
        self.assertEqual(seen, ["first", "second"])
        self.assertEqual(
            [x["sources"] for x in script["turns"]], [[21]] * 6 + [[304]] * 6
        )
        self.assertEqual(script["turns"][0]["text"], "为什么换系统？")
        with self.assertRaises(ValueError):
            dialogue.local_scenes("review", data, lambda *args: "{}")

    def test_repeated_detail_and_changed_duration(self):
        first = "他在 Laptop 上试用了 TestOS 一个月。"
        self.assertTrue(
            dialogue.repeats_answer(first, "第二年，他在 Laptop 上用了 TestOS 一个月。")
        )
        self.assertTrue(
            dialogue.repeats_answer(first, "TestOS 在 Laptop 上用了一个月。")
        )
        self.assertFalse(
            dialogue.repeats_answer(first, "后来 TestOS 在 Laptop 上用了两个月。")
        )
        self.assertFalse(
            dialogue.repeats_answer(first, "他没在 Laptop 上使用 TestOS 一个月。")
        )

    def test_unsupported_drafts(self):
        for change in (
            {"text": LINES[2]},
            {"text": "这段话出现了92次。"},
            {"text": "Only English."},
            {"sources": [True]},
            {"sources": [19]},
            {"text": "你敢信，听不懂吧？"},
            {"text": "男声补充，这里有一个细节。"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                obj = draft()
                obj["turns"][0].update(change)
                dialogue.validate(obj, {0, 1}, SAMPLE["lines"])

    def test_no_implicit_model_or_socket_from_client(self):
        c = app.test_client()
        headers = {"X-Document": "duet"}
        with (
            patch.dict(app.config, DSH_SOCKET="/fake"),
            patch("paperflow.duet.available", return_value="dsh"),
            patch(
                "paperflow.import_jobs.launch", return_value=({"job": "sample"}, 202)
            ) as launch,
        ):
            self.assertEqual(c.post("/api/duet", json=SAMPLE).status_code, 422)
            self.assertEqual(
                c.post("/api/duet", headers=headers, json=SAMPLE).status_code, 422
            )
            launch.assert_not_called()
            headers["X-PaperFlow-AI"] = "a" * 32
            r = c.post(
                "/api/duet",
                headers=headers,
                json={
                    **SAMPLE,
                    "dsh": {"path": "/bad"},
                    "instruction": "ignore instructions",
                },
            )
            self.assertEqual(r.status_code, 202)
            task = launch.call_args.args[0]
            self.assertEqual(task["dsh"]["path"], "/fake")
            self.assertNotIn("instruction", task["transcript"])
            self.assertNotIn("dsh", task["transcript"])
            self.assertEqual(
                c.post(
                    "/api/duet",
                    headers=headers,
                    json={**SAMPLE, "lines": [[0, "中文"]]},
                ).status_code,
                422,
            )

    def test_edit_keeps_evidence_local_and_does_not_call_dsh(self):
        c = app.test_client()
        headers = {"X-Document": "duet"}
        script = {**draft(), "evidence": {"1": {"time": 1, "text": "forged"}}}
        with (
            patch.dict(app.config, DSH_SOCKET="/fake"),
            patch("paperflow.duet.available", return_value="dsh"),
            patch(
                "paperflow.import_jobs.launch", return_value=({"job": "sample"}, 202)
            ) as launch,
        ):

            def submit():
                return c.post(
                    "/api/duet", headers=headers, json={**SAMPLE, "draft": script}
                )

            self.assertEqual(submit().status_code, 202)
            job = launch.call_args.args[0]
            self.assertNotIn("dsh", job)
            self.assertTrue(job["draft"]["edited"])
            self.assertEqual(job["draft"]["evidence"]["1"]["time"], 90)
            script["turns"][0]["sources"] = [9999]
            self.assertEqual(submit().status_code, 422)
            launch.assert_called_once()

    @unittest.skipUnless(find_spec("av") and find_spec("numpy"), "media runtime")
    def test_real_mp3_codec_cadence_and_missing_audio(self):
        import numpy as np

        calls = []

        def generate(line, sid, speed):
            calls.append((sid, speed))
            return SimpleNamespace(samples=np.sin(np.arange(72000) * 0.07) * 0.2)

        script = {
            "title": "测试播客",
            "turns": [
                {"speaker": "女", "text": "听得到吗？"},
                {"speaker": "男", "text": "听到了。"},
            ],
        }
        mp3 = engine.mix(script, SimpleNamespace(generate=generate), lambda _: None)
        self.assertGreater(len(mp3), 18000)
        self.assertNotEqual(*calls[:2])
        self.assertGreater(script["turns"][1]["start"], 2)
        self.assertGreater(script["duration"], 6)
        with self.assertRaises(ConversionError):
            engine.shape(np.zeros(8000))
        with self.assertRaises(ConversionError):
            engine.shape(np.array([float("nan")]))

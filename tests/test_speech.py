import json
import unittest
from importlib.util import find_spec
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from paperflow import ConversionError, media, speech, spoken, transcript
from paperflow.mobile import Layout


class Transfers(unittest.TestCase):
    def response(self, status, body, total, tag='"v1"', span=None):
        r = MagicMock()
        r.status = status
        r.length = total
        r.read1.side_effect = [body, b""]
        r.getheader.side_effect = {"ETag": tag, "Content-Range": span}.get
        r.__enter__.return_value = r
        return r

    @patch("paperflow.media.time.sleep")
    @patch("paperflow.media.HTTPSConnection")
    def test_partial_transfer_only_with_matching_validator(self, connection, sleep):
        for tag, span, status, allowed in [
            ('"v1"', "bytes 3-5/6", 206, True),
            ('"v2"', "bytes 3-5/6", 206, False),
            ('"v1"', "bytes 2-5/6", 206, False),
            ('"v1"', None, 200, False),
        ]:
            with self.subTest(tag=tag, span=span, status=status):
                sink = BytesIO()
                c = connection.return_value
                c.getresponse.side_effect = [
                    self.response(200, b"abc", 6),
                    self.response(status, b"def", 3, tag, span),
                ]

                def receive(sink=sink):
                    media.get("https://media.xyzcdn.net/a", media.AUDIO, file=sink)

                if allowed:
                    receive()
                    self.assertEqual(sink.getvalue(), b"abcdef")
                    headers = c.request.call_args.kwargs["headers"]
                    self.assertEqual(headers["Range"], "bytes=3-")
                    self.assertEqual(headers["If-Range"], '"v1"')
                else:
                    with self.assertRaises(ConversionError):
                        receive()
                    self.assertEqual(sink.getvalue(), b"abc")

    @patch("paperflow.media.HTTPSConnection")
    def test_weak_etag_never_resumes(self, connection):
        c = connection.return_value
        c.getresponse.return_value = self.response(200, b"abc", 6, 'W/"v1"')
        with self.assertRaises(ConversionError):
            media.get("https://media.xyzcdn.net/a", media.AUDIO, file=BytesIO())
        self.assertEqual(c.getresponse.call_count, 1)


class Recognition(unittest.TestCase):
    @unittest.skipUnless(find_spec("numpy"), "media runtime")
    def test_bounded_windows_reassemble_exact_samples(self):
        import numpy as np

        signal = np.arange(speech.RATE * 195 + 777, dtype=np.int16)
        raw = signal.tobytes()
        offset = 0
        for start, block in speech.windows(
            raw[i : i + 8892] for i in range(0, len(raw), 8892)
        ):
            self.assertEqual(offset, start)
            self.assertLessEqual(len(block), speech.WINDOW * speech.RATE)
            np.testing.assert_array_equal(
                block * 32768, signal[start : start + len(block)]
            )
            offset += len(block)
        self.assertEqual(offset, len(signal))
        with patch("paperflow.speech.MAX_TIME", 1), self.assertRaises(ConversionError):
            list(speech.windows([raw]))

    def test_missing_long_utterance_is_not_silently_skipped(self):
        model = MagicMock()
        model.create_stream.return_value.result = SimpleNamespace(
            text="", tokens=[], timestamps=[]
        )
        spans = [{"start": 0, "end": 11 * speech.RATE}]
        with self.assertRaisesRegex(ConversionError, "连续语音"):
            list(speech.chinese_segments(model, MagicMock(), spans))

    @unittest.skipUnless(find_spec("faster_whisper"), "media runtime")
    def test_silence_then_fallback_to_whisper_with_absolute_times(self):
        signal = bytearray(2 * speech.RATE)
        progress = []
        with (
            patch(
                "paperflow.speech.decode",
                return_value=[
                    (0, signal, 6),
                    (2 * speech.RATE, signal, 6),
                    (4 * speech.RATE, signal, 6),
                ],
            ),
            patch(
                "faster_whisper.vad.get_speech_timestamps",
                side_effect=[
                    [],
                    [{"start": 0, "end": len(signal)}],
                    [{"start": 0, "end": len(signal)}],
                ],
            ),
            patch("faster_whisper.WhisperModel") as factory,
            patch("paperflow.speech.chinese_model", return_value=None),
        ):
            model = factory.return_value
            model.detect_language.return_value = ("zh", 0.90, [])
            model.transcribe.return_value = (
                [SimpleNamespace(start=0.5, text="回答。")],
                None,
            )
            lines = speech.transcribe(None, progress.append, "问题", "local")
        self.assertEqual(lines, [(2.5, "回答。"), (4.5, "回答。")])
        self.assertIn("正在检测语音 · 33%", progress)
        factory.assert_called_once()
        self.assertTrue(factory.call_args.kwargs["local_files_only"])

    def test_token_timing_and_unknown_alignment(self):
        result = SimpleNamespace(
            text="可以吗？可以。",
            tokens=list("可以吗？可以。"),
            timestamps=[0, 0.1, 0.2, 0.3, 0.9, 1, 1.1],
        )
        self.assertEqual(
            list(speech.timed_sentences(result)), [(0, "可以吗？"), (0.9, "可以。")]
        )
        result.timestamps = []
        self.assertEqual(list(speech.timed_sentences(result)), [(0, result.text)])

    def test_schema_description_only(self):
        meta = media.Meta()
        meta.feed(
            '<script type="application/ld+json">{"@type":"PodcastEpisode","description":"嘉宾：陈小林"}</script><script>junk</script>'
        )
        self.assertEqual(spoken.terms(meta.notes), ["陈小林"])
        self.assertEqual(spoken.terms("这段介绍随意提到陈小林"), [])

    @unittest.skipUnless(find_spec("pypinyin"), "media runtime")
    def test_ambiguous_names_and_quotes(self):
        lines = [[0, "陈小琳来了。"], [3, "“陈小琳”是原文。"]]
        out, _ = spoken.arrange(lines, ["陈小林"])
        self.assertEqual(out[0][1], "陈小林来了。")
        self.assertEqual(out[1], lines[1])
        self.assertEqual(spoken.arrange(lines, ["陈小磷", "陈小林"])[0], lines)

    def test_disfluencies_and_multi_cue_quote(self):
        lines = [
            [0, "然后然后我我我就就来试一试。"],
            [1, "我告诉你你不能这么做，非常非常重要。"],
            [2, "原话是“呃，我我不信。"],
            [3, "因为因为这是陈小琳说的。"],
            [4, "所以我我相信。”"],
            [5, "因为因为我没看到，不能说没有。"],
        ]
        out, changes = spoken.arrange(lines, ["陈小林"])
        self.assertEqual(out[0], [0, "然后我就来试一试。"])
        self.assertEqual(out[1:5], lines[1:5])
        self.assertEqual(out[5], [5, "因为我没看到，不能说没有。"])
        self.assertEqual(changes, {"edited": [0, 5], "names": {}})

    def test_no_erasure_of_claims_or_emphasis(self):
        lines = [
            [0, "呃，我我认为不是30%，而是3.5%。"],
            [2, "嗯。"],
            [3, "不不不，我从没说过。"],
            [5, "“我我我”不是术语。"],
            [6, "呃逆是一种现象。"],
        ]
        out, changes = spoken.arrange(lines, [])
        self.assertEqual(out[0][1], "我认为不是30%，而是3.5%。")
        self.assertEqual(lines[0][1], "呃，我我认为不是30%，而是3.5%。")
        self.assertEqual(changes["edited"], [0])
        self.assertEqual(out[1:], lines[1:])

    def test_tidy_and_raw_regenerate_from_one_source(self):
        doc = {
            "title": "样例",
            "origin": "本机转写",
            "url": "https://www.youtube.com/watch?v=ABCDEFGHIJK",
            "lines": [[1, "呃，我认为这个结论需要检验。"]],
        }
        source = json.dumps(doc).encode()
        for toggle in [True, False, True]:
            _, _, report = transcript.render(source, Layout(), tidy=toggle)
            self.assertEqual(report["media"].get("edited", []), [0] if toggle else [])
        doc["origin"] = "字幕"
        _, _, report = transcript.render(json.dumps(doc).encode(), Layout(), tidy=True)
        self.assertNotIn("edited", report["media"])

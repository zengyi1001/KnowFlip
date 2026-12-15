import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf

from paperflow import ConversionError, import_jobs, media, share, transcript
from paperflow.mobile import Layout
from paperflow.web import app, discard

VIDEO = "https://www.youtube.com/watch?v=ABCDEFGHIJK"
FEED = "https://anchor.fm/s/0123/podcast/rss"
SAMPLE = {
    "url": VIDEO,
    "title": "话题讨论",
    "origin": "字幕",
    "lines": [
        [0, "先理解因果之间的区别，再去收集证据。"],
        [21, "相关性本身不足以证明因果关系。"],
        [370.2, "The second section starts here."],
    ],
}


def source(**updates):
    return json.dumps({**SAMPLE, **updates}).encode()


class ShareTests(unittest.TestCase):
    def test_supported_and_normalized(self):
        for message, kind, expected in [
            ("分享 https://youtu.be/ABCDEFGHIJK?si=test 试听", "youtube", VIDEO),
            ("https://www.youtube.com/shorts/ABCDEFGHIJK", "youtube", VIDEO),
            (
                "来听 https://www.xiaoyuzhoufm.com/episode/0123456789abcdef01234567?token=test。",
                "xyz",
                "https://www.xiaoyuzhoufm.com/episode/0123456789abcdef01234567",
            ),
            (
                "节目 https://podcasts.apple.com/cn/podcast/标题/id123?i=456&tracking=a",
                "apple",
                "https://podcasts.apple.com/cn/podcast/id123?i=456",
            ),
            (
                "见 https://m.bilibili.com/video/BV1oQ4y1R7tq?p=2&share=abc",
                "bili",
                "https://www.bilibili.com/video/BV1oQ4y1R7tq/?p=2",
            ),
            ("【视频】https://b23.tv/xyz123", "short", "https://b23.tv/xyz123"),
            (FEED, "rss", FEED),
            (
                "论文 https://arxiv.org/abs/2505.13975?utm=x",
                "arxiv",
                "https://arxiv.org/pdf/2505.13975",
            ),
        ]:
            with self.subTest(kind=kind):
                self.assertEqual(share.parse(message), share.Share(kind, expected))

    def test_no_ambiguous_or_unknown_import(self):
        with patch("paperflow.import_jobs.start") as start:
            for val in (
                None,
                "",
                VIDEO + " " + FEED,
                "https://youtube.com.other.org/watch?v=ABCDEFGHIJK",
                "https://podcasts.apple.com/us/podcast/id1",
                "https://www.bilibili.com/video/BV1oQ4y1R7tq?p=0",
                "https://example.org/movie.mp4",
                "https://www.youtube.com/playlist?list=123",
            ):
                self.assertEqual(
                    app.test_client()
                    .post("/api/import/share", json={"url": val})
                    .status_code,
                    422,
                )
            start.assert_not_called()

    def test_access_path(self):
        c = app.test_client()
        with patch(
            "paperflow.arxiv.download", return_value=("example.pdf", b"%PDF-1.7")
        ) as fetch:
            res = c.post(
                "/api/import/share",
                json={"url": "转发 https://arxiv.org/abs/2505.13975?tracking=x"},
            )
            self.assertEqual(res.headers["X-Paper-Name"], "example.pdf")
            fetch.assert_called_once_with("https://arxiv.org/pdf/2505.13975")
        self.assertEqual(
            c.post("/api/import/share", data={"url": VIDEO}).status_code, 422
        )

    @patch("paperflow.media.HTTPSConnection")
    def test_boundaries(self, conn):
        resp = conn.return_value.getresponse.return_value.__enter__.return_value
        resp.status = 302
        resp.getheader.return_value = "https://example.org/not-a-supported-host"
        with self.assertRaises(ConversionError):
            media.get(FEED, media.FEEDS)
        self.assertEqual(conn.call_count, 1)
        resp.status = 200
        resp.length = media.MAX_AUDIO + 1
        with self.assertRaises(ConversionError):
            media.get(FEED, media.FEEDS, file=BytesIO())
        resp.read1.assert_not_called()

    def test_shortlink_does_not_switch_platform(self):
        with (
            patch("paperflow.media.get", return_value=VIDEO),
            self.assertRaises(ConversionError),
        ):
            media.import_media("https://b23.tv/xyzz123", None, None, lambda _: None)

    def test_captions(self):
        text = b"WEBVTT\n\n00:00:03.500 --> 00:00:09.000\n<i>Hi &amp; bye</i>\n"
        self.assertEqual(list(media.captions(text, "vtt")), [(3.5, "Hi & bye")])
        self.assertEqual(
            list(media.captions(b"1\r\n01:01:01,250 --> 01:01:04,500\r\nHello", "srt")),
            [(3661.25, "Hello")],
        )
        self.assertEqual(
            list(
                media.captions(
                    b'{"events":[{"tStartMs":250,"segs":[{"utf8":"Hi"}]}]}', "json3"
                )
            ),
            [(0.25, "Hi")],
        )
        self.assertEqual(
            list(media.captions(b'{"body":[{"from":9,"content":"Hi"}]}', "bili")),
            [(9, "Hi")],
        )

    @patch("paperflow.media.transcribe")
    @patch("paperflow.media.resolve")
    def test_caption_priority_and_cleanup(self, resolve, transcribe):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            resolve.return_value = ("test", [(0, "test")], None)
            result = media.import_media(VIDEO, None, folder, lambda _: None)
            self.assertEqual(result["origin"], "字幕")
            transcribe.assert_not_called()
            resolve.return_value = ("test", None, "https://example.org/audio")
            transcribe.side_effect = ConversionError("interrupted")
            (folder / "model.bin").touch()
            with (
                patch.dict("os.environ", {"READPETAL_WHISPER_MODEL": tmp}),
                patch("paperflow.media.get"),
                self.assertRaisesRegex(ConversionError, "interrupted"),
            ):
                media.import_media(VIDEO, None, folder, lambda _: None)
            self.assertFalse((folder / "audio").exists())

    def test_cancel_and_concurrency(self):
        client = app.test_client()
        with patch.object(import_jobs.Job, "run"):
            res = client.post("/api/import/share", json={"url": VIDEO})
            self.assertEqual(res.status_code, 202)
            headers = {"X-Document": res.json["job"]}
            self.assertEqual(
                client.post("/api/import/share", json={"url": VIDEO}).status_code, 422
            )
            self.assertEqual(
                client.get("/api/import/job", headers=headers).status_code, 202
            )
            self.assertEqual(
                client.delete("/api/import/job", headers=headers).status_code, 204
            )
            self.assertEqual(
                client.get("/api/import/job", headers=headers).status_code, 404
            )


class TranscriptTests(unittest.TestCase):
    def test_schema(self):
        for lines in (
            [],
            [[1, " "]],
            [[0, "a"], [-1, "b"]],
            [[5, "a"], [3, "c"]],
            [[float("nan"), "a"]],
            [[10801, "a"]],
        ):
            with self.assertRaises(ConversionError):
                transcript.normalize({**SAMPLE, "lines": lines})
        with self.assertRaises(ConversionError):
            transcript.render(source(url="https://example.org"), Layout())

    def test_pdf_body_and_links(self):
        for size in (11, 13, 15):
            _, out, report = transcript.render(source(), Layout(size=size))
            self.assertEqual(len(report["study"]["chapters"]), 2)
            with pdf.open(stream=out["reading"].data) as d:
                self.assertEqual(len(d.get_toc()), 2)
                self.assertEqual(
                    [x["uri"] for p in d for x in p.get_links()],
                    [VIDEO + "&t=" + str(t) + "s" for t in (0, 21, 370)],
                )
                self.assertIn(
                    "相关性本身不足以证明因果关系",
                    "".join("".join(p.get_text() for p in d).split()),
                )

    def test_dsh_bound_to_section(self):
        def send(batch, timeout):
            self.assertNotIn("url", batch)
            return {
                "chapters": [
                    {
                        "id": i,
                        "guide": {
                            "topic": "这段讨论怎样判断因果关系。",
                            "claim": "观察到的相关性仍然需要其他证据支持。",
                            "sources": [ref],
                        },
                    }
                    for i, ref in [(0, 1), (1, 2)]
                ]
            }

        _, _, report = transcript.render(source(), Layout(), send)
        self.assertEqual(report["models"]["dsh"]["summaries"], 1)
        self.assertTrue(report["models"]["dsh"]["partial"])
        self.assertEqual(report["study"]["evidence"][0]["time"], "00:21")

    def test_worker_reflow_never_refetches(self):
        client = app.test_client()
        res = client.post(
            "/api/convert?size=15",
            data={
                "document": (
                    BytesIO(source()),
                    "episode",
                    "application/vnd.readpetal.transcript+json",
                )
            },
        )
        self.assertEqual(res.status_code, 200, res.json)
        key = res.json["id"]
        self.addCleanup(discard, key)
        self.assertEqual(
            client.get("/api/document/1", headers={"X-Document": key}).mimetype,
            "image/png",
        )
        report = client.get("/api/quality", headers={"X-Document": key}).json
        self.assertEqual(report["media"]["cues"], 3)
        self.assertNotIn("models", report)

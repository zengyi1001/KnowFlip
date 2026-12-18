"""Loopback-only provider contracts. No model downloads or external requests."""

import base64
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from paperflow import ConversionError
from paperflow import audio_provider as provider
from paperflow import audio_settings as settings
from paperflow.web import app
from services.soulx import server

KEY = "fixture-private-key"
CLIP = (b"\xff\xf3\x84\xc0" + bytes(188)) * 25
SPEECH = {
    "model": "demo",
    "protocol": "speech",
    "female": "A",
    "male": "B",
    "token": KEY,
}


def script():
    return {
        "title": "do not forward",
        "turns": [
            {"speaker": "女", "text": "前一句。", "sources": [0]},
            {"speaker": "男", "text": "后一句。", "sources": [1]},
        ],
        "evidence": {"0": "private"},
        "speed": "fast",
    }


class AudioProvider(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(tmp) / "config.json"
        self.enterContext(patch.object(settings, "location", return_value=self.path))
        self.calls = []
        self.status = 200
        self.output = CLIP
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                case.calls.append((self.path, self.headers.get("Authorization"), obj))
                self.send_response(case.status)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(case.output)))
                self.end_headers()
                self.wfile.write(case.output)

        self.http = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        thread = threading.Thread(
            target=self.http.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        self.addCleanup(self.http.shutdown)
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        self.config = dict(SPEECH, base_url=self.url)

    def test_reject_unsafe_endpoint(self):
        for url in (
            "http://example.org/v1",
            "http://127.0.0.1.evil.test",
            "http://[::1]@foo",
            "https://a?key=abc",
            "https://a/../v1",
            "https://u:p@x",
            "https://x#key",
            "https://x:99999",
            "https://x:0",
            "https://x/v1/audio/speech",
            "https://x\n.evil",
            "https://x/%2e",
        ):
            with self.subTest(url=url), self.assertRaises(ConversionError):
                settings.endpoint(url)
        self.assertEqual(
            settings.endpoint("http://[::1]:8000/v1/"), "http://[::1]:8000/v1"
        )
        self.assertEqual(
            settings.endpoint("https://Example.org/v1/"), "https://example.org/v1"
        )

    def test_global_private_and_revision_bound(self):
        client = app.test_client()
        url = "/api/audio/settings"
        headers = {"X-Document": "voice-settings-v1"}
        self.assertEqual(
            client.post(url, json=self.config, headers=headers).status_code, 422
        )
        with patch.dict(app.config, PAPERFLOW_DESKTOP=True, DSH_SOCKET="fixture"):
            self.assertEqual(client.post(url, json=self.config).status_code, 422)
            response = client.post(url, json=self.config, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(self.calls)
            self.assertTrue(response.json["has_token"])
            self.assertNotIn(KEY, response.text)
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            for page in ("/", "/?workspace=media"):
                html = client.get(page).text
                self.assertIn(response.json["revision"], html)
                self.assertNotIn(KEY, html)
            old = response.json
            with self.assertRaises(ConversionError):
                settings.save(dict(old, base_url="https://different.example/v1"))
            new = settings.save(dict(old, model="new"))
            self.assertEqual(settings.read()["token"], KEY)
            with self.assertRaises(ConversionError):
                provider.generate(script(), old["revision"], print)
            with self.assertRaises(ConversionError):
                settings.save(dict(old, clear=True))
            self.assertFalse(self.calls)
            reset = settings.save(
                dict(new, base_url="https://other.example", remove_token=True)
            )
            self.assertFalse(reset["has_token"])
            settings.save(dict(reset, clear=True))
            self.assertFalse(self.path.exists())

    def test_speech_minimizes_data_retains_timing_and_resumes(self):
        config = settings.save(self.config)
        for _ in range(2):
            result = provider.generate(
                script(), config["revision"], lambda _: None, self.path.parent
            )
            self.assertEqual(base64.b64decode(result["mp3"]), CLIP * 3)
            self.assertEqual(result["script"]["turns"][1]["start"], 0.6)
            self.assertEqual(result["script"]["duration"], 1.8)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual([x[2]["voice"] for x in self.calls], ["A", "B", "A"])
        for path, auth, body in self.calls:
            self.assertEqual(path, "/v1/audio/speech")
            self.assertEqual(auth, "Bearer " + KEY)
            self.assertEqual(
                body.keys(), {"model", "voice", "input", "response_format", "speed"}
            )
            self.assertEqual(body["speed"], 1.08)

    def test_voice_job_records_real_worker_steps_without_polling(self):
        import os

        from test_workspaces import SOURCE, reply

        from paperflow import import_jobs

        config = settings.save(self.config)
        job = import_jobs.Job()
        request = {
            "paper": SOURCE,
            "draft": reply(),
            "audio_revision": config["revision"],
        }
        # Point only the child at an isolated home with a loopback speech fixture.
        child_config = self.path.parent / ".local/share/knowflip/audio-v1.json"
        child_config.parent.mkdir(mode=0o700, parents=True)
        self.path.rename(child_config)
        original = job.cancelled.wait
        with (
            patch.dict(os.environ, HOME=str(self.path.parent)),
            patch.object(
                job.cancelled,
                "wait",
                side_effect=lambda seconds: (
                    False if seconds == 300 else original(seconds)
                ),
            ),
        ):
            job.run(request, duet=True)
        self.assertTrue(job.result and job.result.get("mp3"), job.error)
        self.assertEqual(job.events[-1]["kind"], "done")
        self.assertEqual(
            {x["phase"] for x in job.events}, {"script", "voice", "verify"}
        )
        self.assertEqual(
            sum("正在配音" in e["text"] for e in job.events), len(reply()["turns"]) + 1
        )
        self.assertNotIn(KEY, str(job.events))
        self.assertNotIn(SOURCE["title"], str(job.events))

    def test_dialogue_keeps_source_and_title_private(self):
        config = settings.save(
            dict(self.config, protocol="dialogue", model=server.MODEL)
        )
        self.output = (
            json.dumps(
                {
                    "timing": [{"start": 0}, {"start": 0.3}],
                    "duration": 0.6,
                    "mp3": base64.b64encode(CLIP).decode(),
                }
            ).encode()
            + b"\n"
        )
        from paperflow.podcast_progress import Timeline

        messages = ["正在合成 SoulX 双人对谈 · 1/2", "secret input"]
        self.output = (
            b"".join(
                (json.dumps({"progress": message}) + "\n").encode()
                for message in messages
            )
            + self.output
        )
        journal = Timeline(self.path.parent)
        journal.record("voice", "正在连接配音服务…")
        result = provider.generate(script(), config["revision"], journal)
        self.assertEqual(journal.phase, "verify")
        self.assertIn(messages[0], str(journal.events))
        self.assertNotIn(messages[1], str(journal.events))
        self.assertEqual(result["script"]["evidence"], script()["evidence"])
        path, _, data = self.calls[0]
        self.assertEqual(path, "/v1/audio/dialogue")
        self.assertEqual(
            server.clean(data)["turns"][0], {"speaker": "女", "text": "前一句。"}
        )
        self.assertNotIn("evidence", data)
        self.assertNotIn("title", data)
        self.output = self.output.replace(b"0.3", b"1.3")
        with self.assertRaises(ConversionError):
            provider.generate(script(), config["revision"], lambda _: None)

    def test_no_redirect_no_secret_no_retry(self):
        cfg = settings.save(self.config)
        for code in (302, 401, 429, 500, 200):
            self.status = code
            self.output = KEY.encode()
            with self.assertRaises(ConversionError) as err:
                provider.generate(script(), cfg["revision"], lambda _: None)
            self.assertNotIn(KEY, str(err.exception))
        self.assertEqual(len(self.calls), 5)

    def test_truncated_and_incompatible_frames_rejected(self):
        for raw in (
            CLIP[:-2],
            b"ID3",
            CLIP + CLIP.replace(b"\x84", b"\x80"),
            bytes(128),
        ):
            with self.assertRaises(ConversionError):
                provider.frames(raw)

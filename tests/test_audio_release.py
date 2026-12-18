"""Contracts for the standard desktop package without network or model credentials."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_workspaces import SOURCE, reply

from paperflow import ConversionError, duet, import_jobs, recovery
from paperflow.web import app
from services.soulx import audio_setup


class DesktopAudio(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(app.config, PAPERFLOW_DESKTOP=True, DSH_SOCKET="/fixture")
        )
        self.enterContext(patch.object(import_jobs, "runtime", None))
        self.enterContext(patch.object(audio_setup, "supported", return_value=True))
        self.launch = self.enterContext(
            patch.object(import_jobs, "launch", return_value=({"job": "fixture"}, 202))
        )
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch(
                "paperflow.audio_settings.location",
                return_value=Path(tmp) / "audio.json",
            )
        )
        self.client = app.test_client()

    def test_script_only_is_decided_on_desktop(self):
        headers = {"X-Document": "duet"}
        payload = {"paper": SOURCE, "script_only": False, "install_audio": True}
        self.assertEqual(
            self.client.post("/api/duet", headers=headers, json=payload).status_code,
            422,
        )
        self.launch.assert_not_called()
        headers["X-PaperFlow-AI"] = "a" * 32
        self.assertEqual(
            self.client.post("/api/duet", headers=headers, json=payload).status_code,
            202,
        )
        job = self.launch.call_args.args[0]
        self.assertTrue(job["script_only"])
        self.assertNotIn("install_audio", job)
        self.assertIn("dsh", job)

    def test_script_only_draft_remains_editable_without_credentials(self):
        response = self.client.post(
            "/api/duet",
            headers={"X-Document": "duet"},
            json={"paper": SOURCE, "draft": reply()},
        )
        self.assertEqual(response.status_code, 202)
        job = self.launch.call_args.args[0]
        self.assertNotIn("dsh", job)
        with patch.object(duet, "dsh_client") as request:
            result = duet.produce(job, lambda _: None)
            request.assert_not_called()
        self.assertTrue(result["script_only"])
        self.assertNotIn("mp3", result)
        self.assertEqual(result["script"]["evidence"]["1"]["page"], 7)
        worker = import_jobs.Job()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def finish(*args):
                recovery.write(folder / "result", result)
                return True

            with patch.object(worker, "_invoke", side_effect=finish):
                self.assertEqual(worker._process(job, True, folder), result)
                with (
                    patch.object(worker.cancelled, "wait", return_value=False),
                    self.assertRaises(recovery.StopJob),
                ):
                    worker._process({}, True, folder)

    def test_no_overwrite_or_network_when_configured(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(audio_setup, "environment") as setup,
        ):
            config = Path(tmp) / "media-v1.json"
            config.write_text("existing")
            with self.assertRaisesRegex(ConversionError, "未覆盖"):
                audio_setup.install(Path(tmp), lambda _: None)
            setup.assert_not_called()
            self.assertEqual(config.read_text(), "existing")

    def test_download_integrity_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run:
            root = Path(tmp)
            item = {
                "url": "https://github.com/fixture",
                "size": 2,
                "sha256": hashlib.sha256(b"ok").hexdigest(),
                "path": "test",
            }
            for changes in (
                {"path": "../outside"},
                {"url": "http://github.com/a"},
                {"url": "https://example.org/a"},
            ):
                with self.assertRaises(ConversionError):
                    audio_setup.fetch(root, {**item, **changes})
            run.assert_not_called()
            run.side_effect = lambda *a, **kw: (root / "test.partial").write_bytes(
                b"no"
            )
            with self.assertRaisesRegex(ConversionError, "校验失败"):
                audio_setup.fetch(root, item)
            self.assertFalse(list(root.iterdir()))
            run.side_effect = lambda *a, **kw: (root / "test.partial").write_bytes(
                b"ok"
            )
            audio_setup.fetch(root, item)
            audio_setup.fetch(root, item)
            self.assertEqual(run.call_count, 2)
            self.assertEqual((root / "test").read_bytes(), b"ok")

    def test_interrupted_transfer_resumes_and_still_requires_hash(self):
        item = {
            "url": "https://github.com/example",
            "sha256": hashlib.sha256(b"abc").hexdigest(),
            "size": 3,
            "path": "asset",
        }
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run:
            root = Path(tmp)
            part = root / "asset.partial"

            def interrupt(cmd, **kwargs):
                part.write_bytes(b"a")
                raise subprocess.CalledProcessError(28, cmd)

            run.side_effect = interrupt
            with self.assertRaises(ConversionError):
                audio_setup.fetch(root, item)
            self.assertEqual(part.read_bytes(), b"a")

            def resume(cmd, **kwargs):
                self.assertIn("--continue-at", cmd)
                with part.open("ab") as f:
                    f.write(b"bc")

            run.side_effect = resume
            audio_setup.fetch(root, item)
            self.assertFalse(part.exists())
            self.assertEqual((root / "asset").read_bytes(), b"abc")

    def test_manifest_and_dependencies_are_locked(self):
        entries = json.loads(audio_setup.MANIFEST.read_text())
        self.assertEqual(len(entries), len({a["path"] for a in entries}))
        for a in entries:
            self.assertRegex(a["sha256"], r"^[a-f0-9]{64}$")
            self.assertNotIn("..", Path(a["path"]).parts)
            self.assertFalse(Path(a["path"]).is_absolute())
            self.assertIn(audio_setup.urlsplit(a["url"]).hostname, audio_setup.HOSTS)
        for name in ("media", "voice"):
            text = (audio_setup.DATA / (name + ".lock")).read_text()
            for line in text.replace(chr(92) + "\n", "").splitlines():
                self.assertRegex(
                    line, r"^[\w.-]+==[\w.+-]+(\s+--hash=sha256:[0-9a-f]{64})+$"
                )

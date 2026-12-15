import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import dsh_local


class IsolatedHost(unittest.TestCase):
    def test_supported_host_and_pinned_instance_must_match(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {}, clear=True),
        ):
            directory = Path(tmp)

            def host(version):
                (directory / "package.json").write_text(
                    json.dumps({"name": "@deepseek-ai/dsh", "version": version})
                )
                dsh_local.check_runtime(directory)

            host("0.2.3-alpha.2")
            host("0.3.0-rc.1")
            host("0.3.0-rc.2")
            host("0.3.0")
            host("0.3.10")
            for invalid in ("0.3.0-alpha.1", "0.3.0-rc.0", "0.4.0-rc.1", "0.4.0"):
                with self.assertRaises(SystemExit):
                    host(invalid)
            os.environ["PAPERFLOW_DSH_VERSION"] = "0.3.0-rc.1"
            with self.assertRaises(SystemExit):
                host("0.2.3-alpha.2")
            host("0.3.0-rc.1")

    def test_versioned_profiles_isolate_the_runtime_and_storage(self):
        paths = ("ROOT", "PROFILE", "WORK", "RUNNING", "RUNTIME")
        with patch.multiple(
            dsh_local, **{key: getattr(dsh_local, key) for key in paths}
        ):
            legacy = dsh_local.ROOT
            dsh_local.select_profile("0.3.0-rc.1")
            web = dsh_local.ROOT
            self.assertNotEqual(web, legacy)
            self.assertEqual(dsh_local.RUNTIME, web / "runtime")
            dsh_local.select_profile("0.3.0")
            self.assertNotIn(dsh_local.ROOT, (web, legacy))
            self.assertEqual(dsh_local.RUNTIME, dsh_local.ROOT / "runtime")
            for key in ("PROFILE", "WORK", "RUNNING"):
                self.assertTrue(getattr(dsh_local, key).is_relative_to(dsh_local.ROOT))
            with self.assertRaises(SystemExit):
                dsh_local.select_profile("../../other")
            dsh_local.select_profile(None)
            self.assertEqual(dsh_local.ROOT, legacy)

    def test_environment_does_not_inherit_other_instances(self):
        with patch.dict(
            os.environ,
            {
                "DSH_HOME": "/other",
                "DSH_AGENTS_HOME": "/other",
                "DSH_WEB_URL": "http://other",
                "PAPERFLOW_MODEL": "other",
            },
        ):
            env = dsh_local.environment()
        for name in ("DSH_HOME", "DSH_AGENTS_HOME", "HOME", "TMPDIR"):
            self.assertTrue(Path(env[name]).is_relative_to(dsh_local.ROOT))
        self.assertNotIn("DSH_WEB_URL", env)
        self.assertNotIn("PAPERFLOW_MODEL", env)
        self.assertEqual(env["DSH_TELEMETRY_DISABLED"], "1")

    def test_live_port_and_profile_lock_are_never_taken_over(self):
        import fcntl

        with tempfile.TemporaryDirectory() as home, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            root = Path(home) / ".local/share/paperflow-dev"
            modules = root / "home/.dsh/profiles/web/node_modules"
            modules.mkdir(parents=True)
            (modules / "dsh-readpetal").symlink_to(dsh_local.PLUGIN)
            (root / "runtime").mkdir()

            def run():
                return subprocess.run(
                    [
                        sys.executable,
                        dsh_local.__file__,
                        "serve",
                        "--no-open",
                        "--port",
                        str(listener.getsockname()[1]),
                    ],
                    check=False,
                    env={**os.environ, "HOME": home, "PAPERFLOW_DSH_VERSION": ""},
                    capture_output=True,
                    text=True,
                    timeout=10,
                )

            result = run()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("无法绑定", result.stderr)
            with (root / "instance.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertIn("拒绝重复启动", run().stderr)
            listener.settimeout(2)
            with socket.create_connection(listener.getsockname(), timeout=2) as client:
                peer, _ = listener.accept()
                with peer:
                    client.sendall(b"ok")
                    self.assertEqual(peer.recv(2), b"ok")

import json
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from integrations.dsh.bootstrap import prepare, runtime

ROOT = Path(__file__).resolve().parents[1]


class PluginInstallTests(unittest.TestCase):
    def test_github_manifest_and_engine_only(self):
        pkg = json.loads((ROOT / "package.json").read_bytes())
        old = json.loads((ROOT / "integrations/dsh/package.json").read_bytes())
        self.assertEqual(pkg["name"], "dsh-readpetal")
        self.assertEqual(pkg["name"], old["name"])
        self.assertIn(
            f"name: {pkg['name']}",
            (ROOT / "integrations/dsh/cordis.patch.yml").read_text(),
        )
        self.assertEqual(pkg["engines"], old["engines"])
        self.assertEqual(pkg["dsh"]["client"], old["dsh"]["client"])
        self.assertNotIn("scripts", pkg)
        self.assertNotIn("bin", pkg)
        for item in [
            pkg["main"],
            pkg["exports"]["./client"],
            pkg["dsh"]["bundle"]["patch"],
            "integrations/dsh/bootstrap.py",
            "integrations/dsh/macos.lock",
        ]:
            name = item.removeprefix("./")
            self.assertIn(name, pkg["files"])
            self.assertTrue((ROOT / name).is_file())
        self.assertIn("src/paperflow/*.py", pkg["files"])
        self.assertFalse((ROOT / "src/paperflow/__main__.py").exists())
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertNotIn("scripts", project["project"])

    def test_corrupt_runtime_is_never_extracted(self):
        def download(command, **kwargs):
            Path(command[command.index("--output") + 1]).write_bytes(b"tampered")

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("platform.machine", return_value="arm64"),
            patch("subprocess.run", side_effect=download),
            patch("tarfile.open") as extract,
        ):
            with self.assertRaisesRegex(OSError, "integrity"):
                runtime(Path(tmp))
            extract.assert_not_called()
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_failure_is_retryable_and_cache_tracks_dependencies(self):
        def install(command, **options):
            self.assertIn("--require-hashes", command)
            self.assertIn("--only-binary=:all:", command)
            self.assertIn("--no-deps", command)
            self.assertTrue(options["check"])
            staged = Path(command[command.index("--target") + 1])
            self.assertEqual(staged.parent.parent, root)
            staged.mkdir()
            if not succeeded:
                raise subprocess.CalledProcessError(1, command)
            (staged / "done").touch()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "private cache"
            lock = Path(tmp) / "dependencies"
            lock.write_text("one")
            succeeded = False
            with patch("subprocess.run", side_effect=install) as installer:
                with self.assertRaises(subprocess.CalledProcessError):
                    prepare(root, lock)
                self.assertFalse(list(root.iterdir()))
                succeeded = True
                cached = prepare(root, lock)
                self.assertTrue((cached / "done").is_file())
                self.assertEqual(prepare(root, lock), cached)
                self.assertEqual(installer.call_count, 2)
                lock.write_text("two")
                self.assertNotEqual(prepare(root, lock), cached)
                self.assertEqual(installer.call_count, 3)

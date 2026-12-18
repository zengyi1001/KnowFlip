"""Verify what desktop users install, independently of the working checkout."""

import json
import re
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    def test_markdown_links(self):
        for path in [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]:
            body = path.read_text()
            links = re.findall(r'\]\(([^)]+)\)|href="([^"]+)"', body)
            for md, html in links:
                link = urlsplit(md or html)
                if link.scheme:
                    self.assertEqual(link.scheme, "https")
                    continue
                ref = (
                    (path.parent / unquote(link.path)).resolve() if link.path else path
                )
                self.assertTrue(
                    ref.is_relative_to(ROOT) and ref.is_file(), (path, link)
                )
                if link.fragment:
                    headings = re.findall(r"^#+ (.+)$", ref.read_text(), re.MULTILINE)
                    ids = [
                        re.sub(r"[^\w -]", "", s.lower()).strip().replace(" ", "-")
                        for s in headings
                    ]
                    self.assertIn(unquote(link.fragment), ids)
        for name in ("README.md", "docs/install.md"):
            self.assertIn("github:zengyi1001/KnowFlip", (ROOT / name).read_text())

    def test_release_metadata(self):
        import tomllib

        from paperflow import __version__

        for path in ("package.json", "integrations/dsh/package.json"):
            package = json.loads((ROOT / path).read_text())
            self.assertEqual(package["version"], __version__)
            self.assertEqual(package["license"], "AGPL-3.0-only")
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        self.assertEqual(project["license"], "AGPL-3.0-only")
        self.assertIn("END OF TERMS AND CONDITIONS", (ROOT / "LICENSE").read_text())
        ref = "main" if "-" in __version__ else f"v{__version__}"
        for name in ("NOTICE.md", "src/paperflow/templates/index.html"):
            self.assertIn(f"zengyi1001/KnowFlip/tree/{ref}", (ROOT / name).read_text())

    def test_desktop_tarball(self):
        with tempfile.TemporaryDirectory() as folder:
            packed = json.loads(
                subprocess.check_output(
                    [
                        "npm",
                        "pack",
                        "--ignore-scripts",
                        "--json",
                        "--pack-destination",
                        folder,
                    ],
                    cwd=ROOT,
                )
            )[0]
            expected = {"package.json", "README.md", "LICENSE", "NOTICE.md"}
            expected.update(
                "integrations/dsh/" + name
                for name in (
                    "bootstrap.py",
                    "macos.lock",
                    "index.js",
                    "client.js",
                    "model.js",
                    "cordis.patch.yml",
                )
            )
            expected.update(p.name for p in ROOT.glob("LICENSE*") if p.is_file())
            for pat in (
                "*.py",
                "templates/index.html",
                "templates/settings.html",
                "static/*.js",
                "static/style.css",
                "static/settings.css",
                "static/readpetal.svg",
                "static/spiral.jpg",
                "static/preview-before.jpg",
                "static/preview-after.jpg",
                "data/DejaVu-LICENSE.txt",
                "data/DejaVuMathTeXGyre.ttf",
                "data/ECDICT-LICENSE.txt",
                "data/computing.tsv",
                "data/glosses.json.gz",
            ):
                files = list((ROOT / "src/paperflow").glob(pat))
                self.assertTrue(files, pat)
                expected.update(p.relative_to(ROOT).as_posix() for p in files)
            with tarfile.open(Path(folder) / packed["filename"]) as archive:
                self.assertEqual(
                    set(archive.getnames()), {"package/" + name for name in expected}
                )
                self.assertEqual(len(archive.getmembers()), len(expected))
                for item in archive:
                    self.assertTrue(item.isfile())
                    data = archive.extractfile(item).read()
                    self.assertEqual(
                        data, (ROOT / item.name.removeprefix("package/")).read_bytes()
                    )

"""Optional, separately provisioned media worker for the minimal desktop engine."""

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Runtime:
    python: str
    env: dict
    voice: bool


def load(root=None):
    """Only desktop startup calls this. No request fields select code or paths."""
    root = root or Path.home() / ".local/share/knowflip"
    config = root / "media-v1.json"
    try:
        for path in (root, config):
            info = path.lstat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077 or path.is_symlink():
                return None
        if not config.is_file() or config.stat().st_size > 8192:
            return None
        settings = json.loads(config.read_text())
        keys = {"environment", "soulx", "sensevoice", "whisper"}
        if (
            not isinstance(settings, dict)
            or set(settings) != keys
            or not all(
                isinstance(v, str) and Path(v).is_absolute() and Path(v).is_dir()
                for v in settings.values()
            )
        ):
            return None
        home = Path(settings["environment"])
        python = home / "bin/python"
        if not (home / "pyvenv.cfg").is_file() or not os.access(python, os.X_OK):
            return None
        # Do not import media packages in the desktop server or PDF renderer.
        env = {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "LANG": "en_US.UTF-8",
            "HOME": str(Path.home()),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PYTHONNOUSERSITE": "1",
            "PYTHONSAFEPATH": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "READPETAL_SOULX_HOME": settings["soulx"],
            "READPETAL_SENSEVOICE_MODEL": settings["sensevoice"],
            "READPETAL_WHISPER_MODEL": settings["whisper"],
        }
        check = subprocess.run(
            [
                python,
                "-c",
                "from paperflow.duet import available; print(available(True))",
            ],
            env=env,
            cwd="/",
            timeout=8,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return Runtime(str(python), env, check.stdout.strip() == b"dsh")
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return None

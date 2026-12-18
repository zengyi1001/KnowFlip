"""Build a local Apple silicon copy of the pinned upstream inference module."""

import subprocess
import sys
from pathlib import Path

REVISION = "5ac9c0e1cfe596396200c7d38e3fd53b7b3fbf4b"


def prepare(home):
    source = home / "upstream"
    revision = subprocess.check_output(
        ["git", "-C", source, "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != REVISION:
        raise ValueError(f"请切换到 SoulX-Podcast {REVISION} 后重试。")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from services.soulx.soulx_adapter import adapt

    adapt(home)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())

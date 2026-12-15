"""Build a local Apple silicon copy of the pinned upstream inference module."""

import shutil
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
    engine = home / "engine" / "soulxpodcast"
    module = Path("models/soulxpodcast.py")
    content = (source / "soulxpodcast" / module).read_text()
    changes = {
        ".cuda()": ".cpu()",
        'with torch.amp.autocast("cuda", dtype=torch.float16 if self.config.hf_config.fp16_flow else torch.float32):': "with torch.inference_mode():",
        "            generated_wavs.append(wav)": """            if not torch.isfinite(wav).all() or wav.numel() < 2400:
                raise ValueError(f"Invalid generated speech at turn {i+1}")
            generated_wavs.append(wav)
            if kwargs.get("on_turn"):
                kwargs["on_turn"](i)""",
    }
    for before, after in changes.items():
        if before not in content:
            raise ValueError("上游推理代码与预期不符，请检查本地修改。")
        content = content.replace(before, after)
    shutil.copytree(
        source / "soulxpodcast",
        engine,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (engine / module).write_text(content)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())

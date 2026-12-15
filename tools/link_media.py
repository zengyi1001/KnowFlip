"""Explicitly register an existing media environment for this user's DSH plugin."""

import argparse
import json
import os
from pathlib import Path

from paperflow.media_runtime import load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("environment", "soulx", "sensevoice", "whisper"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument(
        "--check", action="store_true", help="Validate without registering"
    )
    args = parser.parse_args()
    check = args.check
    del args.check
    folders = {
        k: str(v.expanduser().resolve(strict=True)) for k, v in vars(args).items()
    }
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        data = json.dumps(folders, ensure_ascii=False)
        conf = Path(folder) / "media-v1.json"
        conf.touch(mode=0o600)
        conf.write_text(data)
        runtime = load(conf.parent)
        if not runtime or not runtime.voice:
            raise SystemExit("语音环境未通过检查，未写入桌面配置。")
    if check:
        print("本机语音环境检查通过。")
        return
    root = Path.home() / ".local/share/knowflip"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        root.is_symlink()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise SystemExit("请确认配置目录属于当前用户，且仅本人可访问。")
    dest = root / "media-v1.json"
    try:
        with os.fdopen(
            os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as output:
            output.write(data)
    except FileExistsError:
        raise SystemExit("已有配置，未覆盖。") from None
    print("已登记语音环境，下次启动插件时生效。")


if __name__ == "__main__":
    main()

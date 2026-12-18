"""Initialize an independent local runtime and optionally pair it with KnowFlip."""

import argparse
import json
import os
import secrets
from pathlib import Path

from paperflow import audio_settings

from .audio_setup import private
from .server import MODEL, ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "media-v1.json")
    parser.add_argument(
        "--connect",
        action="store_true",
        help="Pair only if no audio service is configured",
    )
    parser.add_argument("--port", type=int, default=17863)
    args = parser.parse_args()
    os.umask(0o077)
    private(ROOT)
    conf = ROOT / "runtime.json"
    if not conf.exists():
        audio_settings.private(args.manifest)
        data = json.loads(args.manifest.read_bytes())
        runtime = {k: data[k] for k in ("environment", "soulx", "sensevoice")}
        if (
            not all(
                Path(v).is_absolute() and Path(v).is_dir() for v in runtime.values()
            )
            or not (Path(runtime["soulx"]) / "env/bin/python").is_file()
        ):
            raise SystemExit("请检查模型和运行环境路径。")
        with conf.open("x") as out:
            json.dump(runtime, out)
    token = ROOT / "token"
    if not token.exists():
        with token.open("x") as out:
            out.write(secrets.token_urlsafe(42))
    audio_settings.private(token)
    if args.connect:
        if audio_settings.location().exists():
            raise SystemExit("已有音频设置，未覆盖。请在工作台中切换。")
        audio_settings.save(
            {
                "protocol": "dialogue",
                "model": MODEL,
                "base_url": f"http://127.0.0.1:{args.port}/v1",
                "token": token.read_text().strip(),
            }
        )
    print("服务配置已就绪。请单独启动服务。")


if __name__ == "__main__":
    main()

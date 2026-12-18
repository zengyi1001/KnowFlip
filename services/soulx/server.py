"""Single-user G voice server. No DSH, no access to projects or model credentials."""

import argparse
import hmac
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from paperflow import recovery

MODEL = "SoulX-Podcast-1.7B"
ROOT = Path.home() / ".local/share/knowflip-soulx"


def clean(data):
    if data["model"] != MODEL or data["speed"] not in ("slow", "normal", "fast"):
        raise ValueError
    turns = data["turns"]
    if not isinstance(turns, list) or not 1 <= len(turns) <= 320:
        raise ValueError
    for item in turns:
        if item["speaker"] not in ("女", "男") or not set(item) <= {
            "speaker",
            "text",
            "cue",
            "cue_after",
        }:
            raise ValueError
        if not all(isinstance(v, str) and 0 < len(v) <= 200 for v in item.values()):
            raise ValueError
    chapters = [
        {"index": i} for i in data["chapters"] if type(i) is int and 0 <= i < len(turns)
    ]
    sections = data["sections"]
    if not isinstance(sections, list) or not all(
        x in ("平实", "严肃", "沉重", "轻松") for x in sections
    ):
        raise ValueError
    return {
        "title": "中文双人播客",
        "turns": turns,
        "chapters": chapters,
        "direction": {"sections": sections},
        "speed": data["speed"],
        "full": data["full"] is True,
    }


def synthesize(runtime, folder, send):
    home = Path(runtime["soulx"])
    root = Path(__file__).resolve().parents[2]
    env = {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "HOME": str(Path.home()),
        "PYTHONPATH": os.pathsep.join((str(root), str(root / "src"))),
        "PYTHONSAFEPATH": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "READPETAL_SOULX_HOME": str(home),
        "READPETAL_SENSEVOICE_MODEL": runtime["sensevoice"],
    }
    packages = Path(runtime["environment"]) / "lib/python3.12/site-packages"
    cmd = [home / "env/bin/python", "-m", "services.soulx.soulx", folder, packages]
    for attempt in range(3):
        for name in ("error", "retry", "result", "progress"):
            (folder / name).unlink(missing_ok=True)
        with subprocess.Popen(
            cmd,
            env=env,
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as child:
            try:
                while child.poll() is None:
                    try:
                        child.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        status = folder / "progress"
                        send(
                            {
                                "progress": ("自动续跑 · " if attempt else "")
                                + (
                                    status.read_text()
                                    if status.exists()
                                    else "正在准备本机音色…"
                                )
                            }
                        )
            finally:
                if child.poll() is None:
                    child.kill()
        if (folder / "error").exists():
            break
        if child.returncode == 0 and (folder / "result").exists():
            result = recovery.read(folder / "result")
            turns = result["script"]["turns"]
            send(
                {
                    "mp3": result["mp3"],
                    "duration": result["script"]["duration"],
                    "timing": [
                        {
                            k: v
                            for k, v in t.items()
                            if k
                            in ("start", "similarity", "check_pronunciation", "cue")
                        }
                        for t in turns
                    ],
                }
            )
            return True
    send({"error": "synthesis_failed"})
    return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send(self, record):
        self.wfile.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")

    def do_POST(self):
        if self.path != "/v1/audio/dialogue":
            return self.send_error(404)
        if self.headers.get("Origin") or not hmac.compare_digest(
            self.headers.get("Authorization", "").encode(),
            b"Bearer " + self.server.token,
        ):
            return self.send_error(401)
        try:
            length = int(self.headers["Content-Length"])
            if (
                not 0 < length <= 256 * 1024
                or self.headers.get_content_type() != "application/json"
            ):
                raise ValueError
            script = clean(json.loads(self.rfile.read(length)))
        except (ValueError, TypeError, KeyError, RecursionError):
            return self.send_error(400)
        if not self.server.busy.acquire(False):
            return self.send_error(409)
        try:
            cache = self.server.cache
            recovery.cleanup(cache)
            folder = cache / recovery.digest([MODEL, script])
            folder.mkdir(parents=True, mode=0o700, exist_ok=True)
            recovery.write(folder / "script.json", script)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if synthesize(self.server.runtime, folder, self.send):
                shutil.rmtree(folder, ignore_errors=True)
        except (BrokenPipeError, ConnectionResetError):
            shutil.rmtree(folder, ignore_errors=True)
        finally:
            self.server.busy.release()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default=17863, type=int)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root
    for file in (root, root / "runtime.json", root / "token"):
        if (
            file.is_symlink()
            or file.stat().st_uid != os.getuid()
            or file.stat().st_mode & 0o077
        ):
            raise SystemExit("请检查服务目录权限。")
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.token = (root / "token").read_bytes().strip()
        if len(server.token) < 32:
            raise SystemExit("请设置独立的服务 Token。")
        server.runtime = json.loads((root / "runtime.json").read_bytes())
        server.busy = threading.Lock()
        server.cache = root / "cache"
        recovery.cleanup(server.cache)
        server.serve_forever()


if __name__ == "__main__":
    main()

"""Run an isolated developer workbench with the installed macOS DSH model service."""

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
from pathlib import Path

DSH = Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh")
ROOT = Path(__file__).resolve().parents[1]
SERVICES = {
    "timer",
    "llm",
    "deepseek-llm-api-extensions",
    "agent-default-model",
    "credentials",
    "deepseek-account",
    "deepseek-auth",
    "llm-deepseek-account",
    "llm-pi-ai",
    "authorization",
}


def selection(patch):
    for section in re.split(r"(?=^- id: )", patch, flags=re.MULTILINE):
        if not section.startswith("- id: agent-default-model\n"):
            continue
        model = dict(
            re.findall(
                r'^    (provider|model|reasoningEffort): [\'"]?([a-zA-Z0-9._/-]+)[\'"]?\s*$',
                section,
                re.MULTILINE,
            )
        )
        if model.get("provider") == "deepseek-account" and model.get("model"):
            return model
    raise SystemExit("此调试入口仅支持桌面版已配置的 DeepSeek 账号模型。")


def profile(home, env, desktop):
    model = selection((desktop / "profiles/desktop/cordis.patch.yml").read_text())
    defaults = subprocess.check_output(
        [DSH, "--profile", "web", "--dump-default-config"], cwd=home, env=env, text=True
    )
    entries = []
    for section in re.split(r"(?=^- id: )", defaults, flags=re.MULTILINE):
        match = re.match(r"^- id: ([a-z-]+)\n  name: '(@deepseek-ai/[a-z-]+)'", section)
        if not match or match[1] not in SERVICES:
            continue
        item = {"id": match[1], "name": match[2]}
        if match[1] == "credentials":
            # DSH resolves its own account in place. Never read or copy the store.
            item["config"] = {
                "path": str(desktop / ".credentials.yaml"),
                "watch": False,
            }
        if match[1] == "agent-default-model":
            item["config"] = model
        entries.append(item)
    if {e["id"] for e in entries} != SERVICES:
        raise SystemExit("本机 DSH 模型组件与调试入口不兼容。")
    folder = home / "profiles/voice"
    plugin = folder / "node_modules/paperflow-podcast"
    plugin.mkdir(parents=True)
    (folder / "package.json").write_text(
        json.dumps(
            {
                "name": "dsh-profile-voice",
                "private": True,
                "dependencies": {},
                "dsh": {"profile": {"bundles": []}},
            }
        )
    )
    (folder / "cordis.yml").write_text("[]\n")
    (plugin / "package.json").write_text(
        json.dumps({"name": "paperflow-podcast", "type": "module", "main": "index.mjs"})
    )
    shutil.copyfile(Path(__file__).with_suffix(".mjs"), plugin / "index.mjs")
    entries.append({"id": "paperflow-podcast", "name": "paperflow-podcast"})
    (folder / "cordis.patch.yml").write_text(json.dumps([{"insert": entries}]))


def main():
    from werkzeug.serving import make_server

    from paperflow.web import app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=53155)
    args = parser.parse_args()
    if not 1024 <= args.port < 65536:
        parser.error("请指定 1024 至 65535 之间的端口")
    with socket.socket() as check:
        try:
            check.bind(("127.0.0.1", args.port))
        except OSError:
            parser.error(f"本机端口 {args.port} 已被占用，请使用其他端口")
    os.umask(0o077)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="pf-") as sandbox:
        home = Path(sandbox)
        sock = str(home / "web.sock")
        env = {
            k: os.environ[k]
            for k in ("HOME", "LANG", "PATH", "TMPDIR")
            if k in os.environ
        }
        env.update(
            DSH_HOME=sandbox,
            DSH_TELEMETRY_DISABLED="1",
            PAPERFLOW_INTEGRATION=str(ROOT / "integrations/dsh"),
            PAPERFLOW_SOCKET=sock,
            PAPERFLOW_PORT=str(args.port),
        )
        profile(home, env, Path.home() / ".dsh")
        app.config["DSH_SOCKET"] = sock + ".ai"
        app.config["DEMO_AUDIO"] = os.environ.get("KNOWFLIP_DEMO_AUDIO")
        with make_server("unix://" + sock, 0, app, threaded=True) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            child = subprocess.Popen([DSH, "--profile", "voice"], cwd=sandbox, env=env)
            try:
                while child.poll() is None and not stop.wait(0.5):
                    pass
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                server.shutdown()
                t.join()
            if not stop.is_set():
                raise SystemExit(child.returncode)


if __name__ == "__main__":
    main()

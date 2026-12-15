"""Launch KnowFlip in its own local DSH Web home (macOS/Linux)."""

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path.home() / ".local/share/paperflow-dev"
PLUGIN = Path(__file__).resolve().parents[1] / "integrations/dsh"
RUNTIME = ROOT / "runtime"
WORK = ROOT / "work"
PROFILE = ROOT / "home/.dsh/profiles/web"
HOST = "127.0.0.1"
RUNNING = ROOT / "run/serving"


def environment():
    home = ROOT / "home"
    return {
        "HOME": str(home),
        "DSH_HOME": str(home / ".dsh"),
        "DSH_AGENTS_HOME": str(home / ".agents"),
        "DSH_TELEMETRY_DISABLED": "1",
        "PATH": os.environ["PATH"],
        "LANG": os.environ.get("LANG") or "en_US.UTF-8",
        "TMPDIR": str(ROOT / "run"),
    }


def dsh(*args):
    return ["node", str(RUNTIME / "lib/bin.js"), *args]


def version(directory):
    package = json.loads((directory / "package.json").read_bytes())
    if package["name"] != "@deepseek-ai/dsh":
        raise SystemExit("需要 npm 安装的 DSH CLI。")
    return package["version"]


def supported_versions():
    spec = json.loads((PLUGIN / "package.json").read_bytes())["engines"]["dsh"]
    return tuple(v.strip() for v in spec.split("||"))


def compatible(value):
    # Pin the isolated runtime to a concrete version, never a range or a path.
    specs = supported_versions()
    if not re.fullmatch(r"0\.\d+\.\d+(?:-(?:alpha|rc)\.\d+)?", value):
        return False
    if value in specs:
        return True
    return ">=0.3.0-rc.1 <0.4.0-0" in specs and bool(
        re.fullmatch(r"0\.3\.(?:0(?:-rc\.[1-9]\d*)?|[1-9]\d*)", value)
    )


def check_runtime(directory):
    installed = version(directory)
    selected = os.environ.get("PAPERFLOW_DSH_VERSION")
    allowed = (selected,) if selected else supported_versions()
    if not compatible(installed) or (selected and installed != selected):
        raise SystemExit(
            f"检测到 DSH {installed}，当前实例需要 {' 或 '.join(allowed)}。请核对 PATH 和实例版本。"
        )


def setup():
    if not RUNTIME.exists():
        binary = shutil.which("dsh")
        if not binary:
            raise SystemExit("未找到 dsh。")
        source = Path(binary).resolve().parents[1]
        check_runtime(source)
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            copy = Path(temp) / "runtime"
            shutil.copytree(source, copy, symlinks=True)
            copy.rename(RUNTIME)
    check_runtime(RUNTIME)
    print(f"KnowFlip 使用 DSH {version(RUNTIME)}", flush=True)
    subprocess.run(
        dsh("--profile", "web", "--dump-default-config"),
        check=True,
        cwd=WORK,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(
        dsh("plugin", "--profile", "web", "add", f"link:{PLUGIN}"),
        check=True,
        cwd=WORK,
    )


def select_profile(selected):
    """Reuse the CLI package but never the running Web profile or instance lock."""
    global ROOT, PROFILE, WORK, RUNNING, RUNTIME
    if selected and not compatible(selected):
        raise SystemExit(
            f"不支持该 DSH 版本，可选 {' 或 '.join(supported_versions())}。"
        )
    suffix = f"-{selected}" if selected else ""
    ROOT = ROOT.with_name("paperflow-dev" + suffix)
    RUNTIME = ROOT / "runtime"
    PROFILE = ROOT / "home/.dsh/profiles/web"
    WORK = ROOT / "work"
    RUNNING = ROOT / "run/serving"


def serve(port, no_open):
    from werkzeug.serving import make_server

    from paperflow.web import app

    if (
        not RUNTIME.exists()
        or (PROFILE / "node_modules/dsh-readpetal").resolve() != PLUGIN
    ):
        raise SystemExit("请先在当前仓库执行 python tools/dsh_local.py setup。")
    # A conflicting listener belongs to somebody else. Never stop or reuse it.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError as exc:
            raise SystemExit(
                f"无法绑定 {HOST}:{port}，请用 --port 指定其他端口。"
            ) from exc

    check_runtime(RUNTIME)
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    # Avoid the short sockaddr_un path limit on macOS. The temporary directory
    # has mode 0700 and is removed when either half of the stack exits.
    with tempfile.TemporaryDirectory(prefix="pf-", dir="/tmp") as temp:
        path = str(Path(temp) / "web.sock")
        app.config["DSH_SOCKET"] = path + ".ai"
        with make_server("unix://" + path, 0, app, threaded=True) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                child = subprocess.Popen(
                    dsh(
                        "web",
                        "--host",
                        HOST,
                        "--port",
                        str(port),
                        *(["--no-open"] if no_open else []),
                    ),
                    cwd=WORK,
                    env={**os.environ, "PAPERFLOW_SOCKET": path},
                )
                try:
                    RUNNING.write_text(f"{HOST}:{port}\n")
                    print(f"KnowFlip → http://{HOST}:{port}/readpetal/", flush=True)
                    while child.poll() is None:
                        if stop.wait(0.3) or not RUNNING.exists():
                            stop.set()
                            break
                finally:
                    RUNNING.unlink(missing_ok=True)
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait()
                if not stop.is_set():
                    raise SystemExit(child.returncode)
            finally:
                server.shutdown()
                thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "serve", "stop"))
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    selected = os.environ.get("PAPERFLOW_DSH_VERSION")
    select_profile(selected)
    if args.port is None:
        args.port = 3198
    if not 1 <= args.port <= 65535:
        parser.error("端口范围为 1–65535。")
    os.umask(0o077)
    for directory in (ROOT, WORK, ROOT / "run", ROOT / "home"):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / "instance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            if args.action == "stop":
                # The supervisor owns the child. Never select processes by name,
                # PID file or port, even if another project has reused our port.
                if not RUNNING.exists():
                    raise SystemExit("实例正在安装、启动或退出。")
                RUNNING.unlink()
                for _ in range(150):
                    time.sleep(0.1)
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    print("KnowFlip 专用 DSH 已停止。")
                    return
                raise SystemExit("停止请求已发出，专用实例仍在退出。")
            raise SystemExit(
                "KnowFlip 专用 DSH 正在运行或安装，拒绝重复启动。"
            ) from exc
        RUNNING.unlink(missing_ok=True)
        if args.action == "stop":
            print("KnowFlip 专用 DSH 未运行。")
            return
        clean = environment()
        if selected:
            clean["PAPERFLOW_DSH_VERSION"] = selected
        os.environ.clear()
        os.environ.update(clean)
        if args.action == "setup":
            setup()
        else:
            serve(args.port, args.no_open)


if __name__ == "__main__":
    main()

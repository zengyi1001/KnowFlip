"""Optional standalone voice service provisioning. Only the bundled manifest selects downloads."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

from paperflow import ConversionError, media_runtime

from .soulx_adapter import adapt

DATA = Path(__file__).parent / "data"
MANIFEST = DATA / "audio-assets.json"
HOSTS = {
    "raw.githubusercontent.com",
    "www.modelscope.cn",
    "github.com",
    "huggingface.co",
}


def supported():
    return (
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and sys.version_info[:2] == (3, 12)
    )


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ConversionError("语音目录权限异常，请检查本机 KnowFlip 目录。")


def matches(path, entry):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != entry["size"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"]


def pending_file(dest):
    return dest.with_name(dest.name + ".partial")


def fetch(home, entry, progress=None):
    dest = home / entry["path"]
    url = urlsplit(entry["url"])
    if (
        url.scheme != "https"
        or url.hostname not in HOSTS
        or not dest.resolve().is_relative_to(home.resolve())
    ):
        raise ConversionError("语音组件清单无效，请重新安装服务。")
    if matches(dest, entry):
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = pending_file(dest)
    if part.is_symlink() or (part.is_file() and part.stat().st_size >= entry["size"]):
        if matches(part, entry):
            part.replace(dest)
            return
        part.unlink()
    stopped = threading.Event()

    def watch():
        while not stopped.wait(2):
            try:
                progress(part.stat().st_size)
            except FileNotFoundError:
                continue  # The downloader may have just published the file.

    monitor = threading.Thread(target=watch, daemon=True) if progress else None
    if monitor:
        monitor.start()
    try:
        for attempt in range(2):
            resume = part.is_file() and part.stat().st_size > 0
            try:
                subprocess.run(
                    [
                        "/usr/bin/curl",
                        "-q",
                        "-fsSL",
                        "--proto",
                        "=https",
                        "--connect-timeout",
                        "20",
                        "--retry",
                        "2",
                        "--speed-limit",
                        "1024",
                        "--speed-time",
                        "90",
                        "--max-time",
                        "3600",
                        "--max-filesize",
                        str(max(entry["size"], 1)),
                        *(["--continue-at", "-"] if resume else []),
                        "-o",
                        str(part),
                        entry["url"],
                    ],
                    check=True,
                    stdin=subprocess.DEVNULL,
                    timeout=10890,
                )
            except subprocess.CalledProcessError as error:
                if resume and not attempt and error.returncode in (22, 33, 36):
                    # The mirror rejected the byte range. Restart just this file.
                    part.unlink(missing_ok=True)
                    continue
                raise
            if matches(part, entry):
                part.replace(dest)
                return
            part.unlink(missing_ok=True)
            if not resume or attempt:
                raise ConversionError(
                    "文件校验失败，未启用语音组件。请检查网络后重试。"
                )
    except subprocess.SubprocessError:
        raise ConversionError(
            f"无法从 {url.hostname} 下载。请检查网络后重试，已校验的文件会保留。"
        ) from None
    finally:
        stopped.set()
        if monitor:
            monitor.join()


def environment(folder, name):
    lock = DATA / (name + ".lock")
    stamp = folder / ".verified"
    fingerprint = hashlib.sha256(lock.read_bytes()).hexdigest()
    python = folder / "bin/python"
    if python.is_file() and stamp.is_file() and stamp.read_text() == fingerprint:
        return
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", "--copies", str(folder)],
        check=True,
        timeout=120,
    )
    cmd = [
        python,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--no-input",
    ]
    try:
        subprocess.run(
            [
                *cmd,
                "install",
                "--only-binary=:all:",
                "--no-deps",
                "--force-reinstall",
                "--require-hashes",
                "--index-url",
                "https://pypi.org/simple",
                "--timeout",
                "35",
                "--retries",
                "2",
                "-r",
                lock,
            ],
            check=True,
            timeout=7200,
            env=dict(os.environ, PIP_CONFIG_FILE=os.devnull),
        )
    except subprocess.SubprocessError:
        raise ConversionError(
            "无法安装 PyPI 依赖。请检查网络和 macOS 兼容性后重试。"
        ) from None
    subprocess.run([*cmd, "check"], check=True, timeout=60)
    stamp.write_text(fingerprint)


def files(folder):
    return {
        p.relative_to(folder): hashlib.sha256(p.read_bytes()).digest()
        for p in folder.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }


def components(home):
    sense = home / "sensevoice"
    sense.mkdir(exist_ok=True)
    with tarfile.open(home / "sense.tar.bz2") as bundle:
        for name in ("tokens.txt", "model.int8.onnx"):
            item = next(m for m in bundle if m.isfile() and Path(m.name).name == name)
            with (
                bundle.extractfile(item) as source,
                (sense / name).open("wb") as output,
            ):
                shutil.copyfileobj(source, output)
    soulx = home / "soulx"
    # Build only inside a private new installation, before publishing the config.
    engine = soulx / "engine"
    with tempfile.TemporaryDirectory(dir=soulx) as tmp:
        staged = Path(tmp) / "engine"
        adapt(soulx, staged)
        if engine.exists() or engine.is_symlink():
            # A retry after a failed probe may reuse an identical engine only.
            if engine.is_symlink() or files(engine) != files(staged):
                raise ConversionError(
                    "发现不同的本机配音代码，已保留原目录。请检查后重试。"
                )
        else:
            staged.rename(engine)
    return {
        "environment": str(home / "media"),
        "soulx": str(soulx),
        "sensevoice": str(sense),
        "whisper": str(home / "whisper"),
    }


def install(root, report):
    import fcntl

    if not supported():
        raise ConversionError("语音组件需要 Apple 芯片 Mac 和Python 3.12。")
    private(root)
    with (root / ".install.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConversionError("另一个进程正在安装，请稍后重试。") from None
        config = root / "media-v1.json"
        if config.exists() or config.is_symlink():
            raise ConversionError("检测到已有语音配置，未覆盖。请检查配置后重试。")
        home = root / "components-v1"
        private(home)
        assets = json.loads(MANIFEST.read_text())
        pending = sum(a["size"] for a in assets if not matches(home / a["path"], a))
        if shutil.disk_usage(home).free < pending + 6 * 1024**3:
            raise ConversionError("空间不足，请预留至少 12 GB 可用空间后重试。")
        report("正在安装转写组件 · PyPI")
        environment(home / "media", "media")
        report("正在安装配音组件 · PyPI")
        environment(home / "soulx/env", "voice")
        for i, asset in enumerate(assets, 1):
            stage = f"下载与校验 {i}/{len(assets)} · {urlsplit(asset['url']).hostname}"
            report(stage)

            def progress(size, label=stage, total=asset["size"]):
                report(f"{label} · {size / 1e6:.1f} / {total / 1e6:.1f} MB")

            fetch(home, asset, progress if asset["size"] > 1024**2 else None)
        report("正在检查配音和转写环境…")
        settings = components(home)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            draft = Path(tmp) / config.name
            draft.write_text(json.dumps(settings))
            draft.chmod(0o600)
            worker = media_runtime.load(Path(tmp))
            if not worker:
                raise ConversionError(
                    "语音环境自检未通过，未启用。请检查运行环境后重试。"
                )
            subprocess.run(
                [
                    worker.python,
                    "-c",
                    "import faster_whisper, av, sherpa_onnx, mlx.core, yt_dlp",
                ],
                env=worker.env,
                check=True,
                timeout=100,
            )
            subprocess.run(
                [
                    home / "soulx/env/bin/python",
                    "-I",
                    "-c",
                    "import torch, transformers, diffusers, s3tokenizer, librosa",
                ],
                check=True,
                timeout=120,
            )
            os.link(draft, config)


def main():
    os.umask(0o077)
    install(Path.home() / ".local/share/knowflip-soulx", print)


if __name__ == "__main__":
    main()

"""Run the Git plugin with DSH's Python, without writing to the host runtime."""

import hashlib
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCK = HERE / "macos.lock"
SOURCE = HERE.parents[1] / "src"


# The signed DSH interpreter can bootstrap packages but macOS will not load
# third-party native extensions in it. Run the engine in its own interpreter.
RUNTIMES = {
    "arm64": (
        "aarch64",
        "3bd0bed8be496ce15ab7cd4e6d0426a43d72c238c3e101a618f078b8204ce937",
    ),
    "x86_64": (
        "x86_64",
        "d09ad35535460dab4e0138ff7773c6d28694efa012898b5ae82d278e9d6f157d",
    ),
}


def runtime(root):
    arch, expected = RUNTIMES[platform.machine()]
    target = root / expected
    exe = target / "bin/python3"
    if exe.is_file():
        return exe
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    url = (
        "https://github.com/astral-sh/python-build-standalone/releases/download/"
        f"20261211/cpython-3.12.16%2B20261211-{arch}-apple-darwin-install_only_stripped.tar.gz"
    )
    with tempfile.TemporaryDirectory(dir=root) as work:
        archive = Path(work) / "runtime.tar.gz"
        subprocess.run(
            [
                "/usr/bin/curl",
                "-q",
                "-fsSL",
                "--proto",
                "=https",
                "--connect-timeout",
                "15",
                "--max-time",
                "100",
                "--output",
                str(archive),
                url,
            ],
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=105,
        )
        with archive.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                raise OSError("Runtime integrity check failed")
        with tarfile.open(archive) as bundle:
            bundle.extractall(work, filter="data")
        publish(Path(work) / "python", target)
    return exe


def publish(staged, target):
    try:
        staged.rename(target)
    except OSError:
        if not target.is_dir():
            raise


def prepare(root, lock=LOCK):
    # A complete install is published with one rename. Concurrent hosts may
    # prepare the same lock, but neither can import a partially installed wheel.
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    target = root / f"{sys.implementation.cache_tag}-{platform.machine()}-{digest}"
    if target.is_dir():
        return target
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as work:
        staged = Path(work) / "packages"
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "--isolated",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "--no-input",
                "--timeout",
                "15",
                "--retries",
                "1",
                "install",
                "--index-url",
                "https://pypi.org/simple",
                "--only-binary=:all:",
                "--require-hashes",
                "--no-deps",
                "--no-compile",
                "--target",
                str(staged),
                "-r",
                str(lock),
            ],
            check=True,
            timeout=120,
            cwd=work,
            env={**os.environ, "PIP_CONFIG_FILE": os.devnull},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        publish(staged, target)
    return target


def launch():
    os.umask(0o077)
    if (
        sys.platform != "darwin"
        or sys.version_info[:2] != (3, 12)
        or platform.machine() not in RUNTIMES
    ):
        raise SystemExit(10)
    root = Path(sys.argv[1])
    try:
        python = runtime(root)
        libs = prepare(root)
    except (OSError, tarfile.TarError, subprocess.SubprocessError):
        raise SystemExit(11) from None

    # Inherit only the pinned dependencies and packaged source in the driver
    # and its rendering workers. Never import from /tmp or user site-packages.
    os.environ.update(
        PYTHONPATH=os.pathsep.join((str(SOURCE), str(libs))),
        PYTHONSAFEPATH="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    os.execv(python, [str(python), "-S", "-m", "paperflow.desktop"])


if __name__ == "__main__":
    launch()

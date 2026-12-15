"""One cancellable media child per workstation. No media or job history database."""

import atexit
import json
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import ConversionError

runtime = None
lock = threading.Lock()
jobs = {}
LIMIT = 3600


class Job:
    def __init__(self):
        self.cancelled = threading.Event()
        self.status = "正在识别链接…"
        self.result = None
        self.error = None
        self.deadline = time.monotonic() + LIMIT
        self.last_poll = time.monotonic()
        self.thread = None

    def run(self, request, duet=False):
        try:
            with tempfile.TemporaryDirectory(prefix="readpetal-") as tmp:
                folder = Path(tmp)
                module = "paperflow.duet" if duet else "paperflow.media"
                with subprocess.Popen(
                    [runtime.python if runtime else sys.executable, "-m", module, tmp],
                    env=runtime.env if runtime else None,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ) as child:
                    try:
                        child.stdin.write(
                            json.dumps(request, ensure_ascii=False).encode()
                        )
                        child.stdin.close()
                        while child.poll() is None:
                            if self.cancelled.wait(0.25):
                                return
                            if time.monotonic() - self.last_poll > 180:
                                self.error = "工作台已断开，任务已停止，请重试。"
                                return
                            if time.monotonic() > self.deadline:
                                self.error = "任务超时，请选择较短的单集。"
                                return
                            if (folder / "progress").exists():
                                self.status = (folder / "progress").read_text()
                    finally:
                        if child.poll() is None:
                            child.kill()
                if (folder / "error").exists():
                    self.error = (folder / "error").read_text()
                elif child.returncode or not (folder / "result").exists():
                    self.error = "媒体任务中断，请重试。"
                else:
                    self.result = json.loads((folder / "result").read_text())
                if duet and self.error and (folder / "script.json").is_file():
                    # The user can retry a voice failure without paying to rewrite.
                    self.result = {
                        "error": self.error,
                        "script": json.loads((folder / "script.json").read_text()),
                    }
                    self.error = None
        except (ValueError, OSError):
            self.error = "无法启动或读取媒体任务，请重试。"
        finally:
            self.cancelled.wait(300)
            expire(self)


def expire(job):
    with lock:
        for key in list(jobs):
            if jobs[key] is job:
                jobs.pop(key)


def start(share, episode):
    return launch({"url": share.url, "episode": episode})


def launch(request, *, duet=False):
    with lock:
        if len(jobs) >= 8 or any(
            j.result is None and not j.error for j in jobs.values()
        ):
            raise ConversionError("正在处理其他音视频，请稍后重试。")
        key = secrets.token_urlsafe(24)
        job = jobs[key] = Job()
        if duet:
            job.status = "正在准备双人播客…"
        job.thread = threading.Thread(target=job.run, args=(request, duet), daemon=True)
        job.thread.start()
        return {"job": key}, 202


def poll(key, cancel=False):
    with lock:
        job = jobs.get(key)
        if not job:
            return {"error": "任务已结束或过期，请重新导入。"}, 404
        if cancel:
            job.cancelled.set()
            jobs.pop(key)
            return "", 204
        job.last_poll = time.monotonic()
        if job.error:
            job.cancelled.set()
            jobs.pop(key)
            raise ConversionError(job.error)
        if job.result is not None:
            return job.result, 200
        return {"progress": job.status}, 202


@atexit.register
def stop():
    with lock:
        pending = list(jobs.values())
        for job in pending:
            job.cancelled.set()
    for job in pending:
        job.thread.join(timeout=2)

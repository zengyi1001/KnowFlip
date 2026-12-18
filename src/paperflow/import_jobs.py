"""One cancellable media child per workstation. No media or job history database."""

import atexit
import json
import secrets
import subprocess
import sys
import threading
import time

from . import ConversionError, recovery
from .podcast_progress import Timeline

runtime = None
resume_root = None
lock = threading.Lock()
jobs = {}
active = set()
LIMIT = 3600


class Job:
    def __init__(self):
        self.cancelled = threading.Event()
        self.discard = threading.Event()
        self.status = "正在识别链接…"
        self.events = []
        self.event_stamp = None
        self.result = None
        self.error = None
        self.deadline = time.monotonic() + LIMIT
        self.last_poll = time.monotonic()
        self.thread = None

    def _refresh(self, folder, prefix=""):
        path = folder / "podcast-events.json"
        if not path.exists():
            return
        stamp = path.stat().st_mtime_ns
        if self.event_stamp != stamp:
            history = Timeline(folder)
            if history.events:
                self.status = prefix + history.events[-1]["text"]
                self.events = history.events
                self.event_stamp = stamp

    def _invoke(self, request, duet, folder, prefix):
        worker = None if duet else runtime
        module = "paperflow.duet" if duet else "paperflow.media"
        with subprocess.Popen(
            [worker.python if worker else sys.executable, "-m", module, str(folder)],
            env=worker.env if worker else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as child:
            try:
                try:
                    child.stdin.write(json.dumps(request, ensure_ascii=False).encode())
                    child.stdin.close()
                except BrokenPipeError:
                    return False
                while child.poll() is None:
                    if self.cancelled.wait(0.25):
                        return False
                    if time.monotonic() - self.last_poll > 180:
                        raise recovery.StopJob("工作台已断开。请重新打开同一内容继续。")
                    if time.monotonic() > self.deadline:
                        raise recovery.StopJob("任务超时，请重新打开同一内容继续。")
                    if duet:
                        self._refresh(folder, prefix)
                    elif (folder / "progress").exists():
                        self.status = prefix + (folder / "progress").read_text()
            finally:
                if child.poll() is None:
                    child.kill()
            return child.returncode == 0

    def _process(self, request, duet, folder):
        retries = 2 if duet else 0
        for attempt in range(retries + 1):
            if self.cancelled.is_set():
                return
            for name in ("result", "retry", "error", "progress"):
                (folder / name).unlink(missing_ok=True)
            prefix = f"自动续跑 {attempt}/{retries} · " if attempt else ""
            if duet:
                journal = Timeline(folder)
                phase = "script" if "draft" in request else "source"
                label = (
                    "准备核对已有稿件"
                    if "draft" in request
                    else "准备论文原文"
                    if "paper" in request
                    else "准备节目文字稿"
                )
                if journal.events:
                    journal.record(
                        phase,
                        prefix + label if prefix else "再次启动，检查本机断点…",
                        "resume",
                    )
                else:
                    journal.record(phase, label, "start")
                self._refresh(folder)
            ok = self._invoke(request, duet, folder, prefix)
            if self.cancelled.is_set():
                return
            if (folder / "error").exists():
                reason = (folder / "error").read_text()
                break
            if ok and (folder / "result").is_file():
                result = recovery.read(folder / "result")
                if isinstance(result, dict) and (
                    not duet
                    or (
                        result.get("script")
                        and (
                            result.get("mp3")
                            or (
                                request.get("script_only") and result.get("script_only")
                            )
                        )
                    )
                ):
                    (folder / "complete").touch()
                    return result
            reason = (
                (folder / "retry").read_text()
                if (folder / "retry").exists()
                else "媒体任务中断。"
            )
            if attempt < retries:
                delay = 2 ** (attempt + 1)
                journal = Timeline(folder)
                journal.record(
                    journal.phase,
                    f"任务中断，{delay} 秒后自动续跑 · {attempt + 1}/{retries}",
                    "retry",
                )
                self._refresh(folder)
                self.status = f"{reason}{delay} 秒后从断点继续…"
                if self.cancelled.wait(delay):
                    return
        script = recovery.read(folder / "script.json") if duet else None
        if script and recovery.read(folder / "script.sha") == recovery.digest(script):
            return {"error": reason + " 可用现有稿件重试配音。", "script": script}
        if duet and not (folder / "error").exists():
            reason += "请用相同设置再次生成，继续未完成的进度。"
        raise recovery.StopJob(reason)

    def run(self, request, duet=False):
        try:
            with lock:
                active.add(self)
            with recovery.workspace(
                request, resume_root if duet else None, self.discard
            ) as folder:
                result = None
                try:
                    result = self._process(request, duet, folder)
                finally:
                    if duet and not self.discard.is_set():
                        history = Timeline(folder)
                        # The checkpoint can also expire on a quota failure.
                        if result and not result.get("error"):
                            history.record(
                                history.phase,
                                "对谈稿生成完成"
                                if request.get("script_only")
                                else "播客生成完成",
                                "done",
                            )
                        elif self.cancelled.is_set():
                            history.record(history.phase, "任务暂停", "pause")
                        else:
                            history.record(history.phase, "本次生成未完成", "error")
                        self.events = history.events
            self.result = result
        except recovery.StopJob as exc:
            self.error = str(exc)
        except (ValueError, OSError):
            self.error = "无法启动或读取媒体任务，请检查本机存储与运行环境。"
        finally:
            with lock:
                active.discard(self)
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
        if (
            active
            or len(jobs) >= 8
            or any(j.result is None and not j.error for j in jobs.values())
        ):
            raise ConversionError("正在处理其他音视频，请稍后重试。")
        key = secrets.token_urlsafe(24)
        job = jobs[key] = Job()
        if duet:
            job.status = "正在准备双人播客…"
        job.thread = threading.Thread(target=job.run, args=(request, duet), daemon=True)
        job.thread.start()
        return {"job": key}, 202


def poll(key, cancel=False, *, pause=False):
    with lock:
        job = jobs.get(key)
        if not job:
            return {"error": "任务已结束或过期，请重新导入。"}, 404
        if cancel:
            if not pause:
                job.discard.set()
            job.cancelled.set()
            jobs.pop(key)
            return "", 204
        job.last_poll = time.monotonic()
        if job.error:
            job.cancelled.set()
            jobs.pop(key)
            if job.events:
                return {"error": job.error, "timeline": job.events}, 422
            raise ConversionError(job.error)
        if job.result is not None:
            data, code = job.result, 200
        else:
            data, code = {"progress": job.status}, 202
        if job.events:
            data = {**data, "timeline": job.events}
        return data, code


@atexit.register
def stop():
    with lock:
        pending = list(jobs.values())
        for job in pending:
            job.cancelled.set()
    for job in pending:
        job.thread.join(timeout=2)

"""Private per-input checkpoints. Never serialize the host grant or source job."""

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path

TTL = 24 * 3600
LIMIT = 120
VERSION = "duet-1"


class StopJob(Exception):
    """An authorization, budget or configuration issue requires a user action."""


class RetryJob(Exception):
    """Recover a transport error outside validators that catch ValueError."""


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def atomic(path, data):
    tmp = path.with_suffix(".partial")
    tmp.write_bytes(data)
    tmp.replace(path)


def write(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False).encode())


def read(path):
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None


def cleanup(root):
    if not root.exists() or root.is_symlink():
        return
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        return
    for directory in root.iterdir():
        if (
            re.fullmatch("[0-9a-f]{64}", directory.name)
            and not directory.is_symlink()
            and directory.is_dir()
            and time.time() - directory.stat().st_mtime > TTL
        ):
            shutil.rmtree(directory, ignore_errors=True)


def identity(request):
    from .model_study import dsh_client

    data = {k: v for k, v in request.items() if k != "dsh"}
    if "dsh" in request:
        try:
            info = dsh_client(**request["dsh"])({"duet": "checkpoint-route"}, 5)
        except (OSError, HTTPException, ValueError):
            raise StopJob(
                "无法确认 DSH 默认模型，请检查登录状态或重启 DSH 后重试。"
            ) from None
        if not isinstance(info, dict) or not re.fullmatch(
            "[a-f0-9]{64}", str(info.get("route"))
        ):
            raise StopJob("请重启 DSH 加载新版播客组件。")
        data["route"] = info["route"]
    # Keep old completed projects and revoicing intact, but never resume a
    # half-rendered previous-version script when a fresh editorial run is requested.
    version = (
        "paper-editor-7" if "paper" in request and "draft" not in request else VERSION
    )
    return digest([version, data])


@contextmanager
def workspace(request, root, discard):
    if root is None:
        with tempfile.TemporaryDirectory(prefix="readpetal-") as tmp:
            yield Path(tmp)
        return
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cleanup(root)
    folder = root / identity(request)
    for directory in (root, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise StopJob("本机恢复目录权限异常，无法安全保存进度。")
    # The desktop accepts one worker at a time. Keep incomplete jobs only.
    try:
        yield folder
    finally:
        if discard.is_set() or (folder / "complete").exists():
            shutil.rmtree(folder, ignore_errors=True)


class Journal:
    """Replay exact batches. Count before dispatch, including timeouts and retries."""

    def __init__(self, folder, send, progress):
        self.folder, self.send, self.progress = folder, send, progress
        self.used = folder / "requests"
        self.replayed = 0
        self.last = None
        self.format_failure = None

    def __call__(self, batch, timeout):
        from .model_study import ModelFailure

        previous, self.format_failure = self.format_failure, None
        token = digest(batch)
        path = self.folder / (token + ".reply")
        self.last = path
        saved = read(path)
        # Replay a rejected format only when its fallback is still available.
        # Retrying the first request can otherwise change the rest of the episode.
        fallback = saved.get("fallback") if isinstance(saved, dict) else None
        if isinstance(fallback, str) and re.fullmatch("[0-9a-f]{64}", fallback):
            other = read(self.folder / (fallback + ".reply"))
            if isinstance(other, dict) and isinstance(other.get("reply"), dict):
                raise ValueError("请按要求返回完整的 JSON。")
        if isinstance(saved, dict) and isinstance(saved.get("reply"), dict):
            self.replayed += 1
            self.progress(f"正在恢复已完成的编稿 · {self.replayed} 批")
            return saved["reply"]
        count = self.used.stat().st_size if self.used.exists() else 0
        if count >= LIMIT:
            (self.folder / "complete").touch()
            raise StopJob("已达到 120 次编稿请求上限，请缩短材料后重试。")
        with self.used.open("ab") as stream:
            stream.write(b".")
        # Invalidate only the rejected reply in the host cache. This field
        # never becomes part of the prompt or material sent to the provider.
        if isinstance(saved, dict) and "retry" in saved:
            batch = dict(batch, recovery=saved["retry"])
        try:
            reply = self.send(batch, timeout)
        except ModelFailure as exc:
            if str(exc) in ("unavailable", "changed", "expired", "budget"):
                raise StopJob("DSH 模型或授权已变化，请重新确认后继续生成。") from None
            if str(exc) in ("length", "format"):
                if (
                    batch.get("duet") == "compose"
                    and batch.get("episode")
                    and isinstance(batch.get("material"), dict)
                ):
                    self.format_failure = (path, batch["material"].get("本段"))
                raise ValueError("请按要求返回完整的 JSON。") from None
            raise RetryJob("模型暂时未响应。") from None
        except (OSError, HTTPException):
            raise RetryJob("与编稿模型的连接中断。") from None
        write(path, {"reply": reply})
        if (
            previous
            and previous[0] != path
            and previous[1]
            and batch.get("duet") == "compose"
            and isinstance(batch.get("material"), dict)
            and batch["material"].get("本段") == previous[1]
            and batch["material"].get("revision")
        ):
            write(previous[0], {"fallback": token})
        return reply

    def reject_last(self):
        if self.last is not None:
            write(self.last, {"retry": self.used.stat().st_size})


def resume_script(job, folder, prepare, progress):
    path = folder / "script.json"
    script = read(path)
    if (
        isinstance(script, dict)
        and script.get("turns")
        and read(folder / "script.sha") == digest(script)
    ):
        progress("已从断点恢复核对过的稿件")
        return script
    script = prepare(job, progress, folder=folder)
    write(path, script)
    write(folder / "script.sha", digest(script))
    return script

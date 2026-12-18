"""One private, revisioned audio endpoint per local user. Never return a bearer key."""

import json
import os
import re
import secrets
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

from . import ConversionError

LOCK = threading.Lock()
STALE = "音频模型配置已更改，请刷新工作台后重新确认。"


def location():
    return Path.home() / ".local/share/knowflip/audio-v1.json"


def endpoint(value):
    message = "请填写服务的 Base URL，例如 https://api.example.com/v1。本机可用 http://127.0.0.1:端口/v1。"
    if (
        not isinstance(value, str)
        or len(value) > 512
        or not re.fullmatch(r"[A-Za-z0-9:/._\[\]~-]+", value)
    ):
        raise ConversionError(message)
    try:
        url = urlsplit(value)
        port = url.port
        host = url.hostname or ""
    except ValueError:
        raise ConversionError(message) from None
    local = host in ("localhost", "127.0.0.1", "::1")
    authority = ("[" + host + "]" if ":" in host else host) + (
        f":{port}" if port else ""
    )
    if (
        not host
        or url.netloc.lower() != authority
        or (url.scheme != "https" and not (local and url.scheme == "http"))
        or not re.fullmatch(r"[a-z0-9.-]+|::1", host)
        or ".." in host
        or any(p in (".", "..") for p in url.path.split("/"))
        or url.path.rstrip("/").endswith(("/audio/speech", "/audio/dialogue"))
    ):
        raise ConversionError(message)
    return f"{url.scheme}://{authority}" + url.path.rstrip("/")


def validate(data):
    if not isinstance(data, dict) or data.get("protocol") not in ("speech", "dialogue"):
        raise ConversionError("请选择音频服务接口。")
    result = {"base_url": endpoint(data.get("base_url")), "protocol": data["protocol"]}
    for key in (
        ["model", "female", "male"] if data["protocol"] == "speech" else ["model"]
    ):
        text = data.get(key)
        if not isinstance(text, str) or not re.fullmatch(r"[\w./:@+-]{1,160}", text):
            raise ConversionError("请检查 Model ID 和两位主播的音色 ID。")
        result[key] = text
    if result.get("male") and result["male"] == result["female"]:
        raise ConversionError("请为两位主播选择不同的音色。")
    token = data.get("token", "")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{0,4096}", token):
        raise ConversionError("Token 含无效字符或过长。")
    return {**result, "token": token}


def private(path):
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ConversionError("音频设置权限异常，请检查用户目录。")


def read():
    path = location()
    if not path.exists():
        return {}
    try:
        private(path.parent)
        private(path)
        if not path.is_file() or path.stat().st_size > 16384:
            raise ValueError
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not re.fullmatch(
            "[a-f0-9]{32}", str(data.get("revision"))
        ):
            raise ValueError
        return {**validate(data), "revision": data["revision"]}
    except (OSError, ValueError, RecursionError):
        raise ConversionError("无法读取音频设置，请检查配置文件和权限。") from None


def public():
    data = read()
    return {
        **{k: v for k, v in data.items() if k != "token"},
        "has_token": bool(data.get("token")),
    }


def require(revision):
    data = read()
    if not data or data["revision"] != revision:
        raise ConversionError(STALE)
    return data


def save(data):
    if not isinstance(data, dict):
        raise ConversionError("音频设置无效。")
    with LOCK:
        old = read()
        if data.get("revision") != old.get("revision"):
            raise ConversionError(STALE)
        path = location()
        try:
            if data.get("clear") is True:
                path.unlink(missing_ok=True)
                return public()
            item = validate(data)
            if (
                not item["token"]
                and old.get("token")
                and data.get("remove_token") is not True
            ):
                if (
                    item["base_url"] != old["base_url"]
                    or item["protocol"] != old["protocol"]
                ):
                    raise ConversionError(
                        "更换服务后，请重新填写 Token 或勾选移除已保存的 Token。"
                    )
                item["token"] = old["token"]
            item["revision"] = secrets.token_hex(16)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            private(path.parent)
            with tempfile.TemporaryDirectory(dir=path.parent) as folder:
                temp = Path(folder) / "settings"
                temp.touch(mode=0o600)
                temp.write_text(json.dumps(item, ensure_ascii=False))
                temp.replace(path)
            return public()
        except OSError:
            raise ConversionError("无法保存音频设置，请检查本机目录权限。") from None

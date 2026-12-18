"""Bounded speech and multi-turn HTTP clients. No redirects, proxy or credential replay."""

import base64
import json
import math
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from . import ConversionError, audio_settings, recovery
from .audio_contract import CREDIT, SPEEDS, verify_duration
from .podcast_progress import advance, voice_label

MAX_BYTES = 24 * 1024**2
INVALID = "音频服务返回的音频或时间点无效，请检查接口和输出格式。"


@contextmanager
def request(config, path, body):
    if audio_settings.require(config["revision"]) != config:
        raise ConversionError(audio_settings.STALE)
    url = urlsplit(config["base_url"])
    connection = HTTPSConnection if url.scheme == "https" else HTTPConnection
    host = (
        "127.0.0.1"
        if url.hostname == "localhost" and url.scheme == "http"
        else url.hostname
    )
    conn = connection(host, url.port, timeout=120)
    headers = {"Content-Type": "application/json"}
    if config["token"]:
        headers["Authorization"] = "Bearer " + config["token"]
    try:
        conn.request(
            "POST",
            url.path + "/audio/" + path,
            json.dumps(body, ensure_ascii=False).encode(),
            headers,
        )
        with conn.getresponse() as response:
            if response.status != 200:
                message = {
                    401: "音频服务认证失败，请检查 Token。",
                    403: "没有使用该音频服务的权限。",
                    404: "找不到音频接口，请检查 Base URL 和接口类型。",
                    409: "音频服务正在处理另一项任务，请稍后重试。",
                    429: "音频服务限流或余额不足，请稍后重试。",
                }.get(
                    response.status,
                    f"音频服务请求失败（HTTP {response.status}），请检查模型和音色。",
                )
                raise ConversionError(message)
            yield response
    except (OSError, HTTPException, OverflowError):
        raise ConversionError(
            "无法连接音频服务或请求中断，请检查地址和服务状态。"
        ) from None
    finally:
        conn.close()


def frames(data):
    """Validate Layer III framing and remove per-file tags and seek tables before joining."""
    pos = 0
    if data.startswith(b"ID3"):
        if len(data) < 10 or max(data[6:10]) > 127:
            raise ConversionError(INVALID)
        pos = 10 + sum(n << (7 * i) for i, n in enumerate(data[9:5:-1]))
    end = len(data) - (128 if data[-128:-125] == b"TAG" else 0)
    fmt = None
    start = pos
    count = 0
    while pos + 4 <= end:
        a, b, c, d = data[pos : pos + 4]
        version = (b >> 3) & 3
        index = c >> 4
        sample = (c >> 2) & 3
        if (
            a != 255
            or b & 0xE6 != 0xE2
            or version == 1
            or index in (0, 15)
            or sample == 3
        ):
            raise ConversionError(INVALID)
        mpeg1 = version == 3
        rate = (44100, 48000, 32000)[sample] // {3: 1, 2: 2, 0: 4}[version]
        mono = d >> 6 == 3
        if fmt and fmt != (rate, mono):
            raise ConversionError(INVALID)
        fmt = (rate, mono)
        kbps = (
            (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
            if mpeg1
            else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        )[index]
        size = (144000 if mpeg1 else 72000) * kbps // rate + ((c >> 1) & 1)
        marker = (
            pos
            + 4
            + (0 if b & 1 else 2)
            + ((17 if mono else 32) if mpeg1 else (9 if mono else 17))
        )
        if pos == start and data[marker : marker + 4] in (b"Xing", b"Info"):
            start += size
        else:
            count += 1152 if mpeg1 else 576
        pos += size
    if pos != end or not fmt or count < fmt[0] * 0.1:
        raise ConversionError(INVALID)
    return data[start:end], count / fmt[0], fmt


def speech(script, config, progress, folder):
    turns = script["turns"]
    closing = {
        "text": CREDIT,
        "speaker": "男" if turns[-1]["speaker"] == "女" else "女",
    }
    audio = bytearray()
    elapsed = 0.0
    fmt = None
    for i, turn in enumerate([*turns, closing]):
        progress(f"正在配音 · {i + 1}/{len(turns) + 1}")
        body = {
            "model": config["model"],
            "input": turn["text"],
            "voice": config["female" if turn["speaker"] == "女" else "male"],
            "response_format": "mp3",
            "speed": SPEEDS[script.get("speed", "normal")],
        }
        path = (
            folder / ("track-" + recovery.digest([config["revision"], body]) + ".mp3")
            if folder
            else None
        )
        cached = path and path.is_file()
        if cached:
            data = path.read_bytes()
        else:
            with request(config, "speech", body) as response:
                data = response.read(3 * 1024**2 + 1)
                if len(data) > 3 * 1024**2 or response.length:
                    raise ConversionError(INVALID)
        raw, duration, current = frames(data)
        if (
            (fmt and current != fmt)
            or len(audio) + len(raw) > MAX_BYTES
            or duration > 90
        ):
            raise ConversionError(INVALID)
        if path and not cached:
            recovery.atomic(path, data)
        fmt = current
        turn["start"] = round(elapsed, 3)
        elapsed += duration
        audio.extend(raw)
    return audio, elapsed


def dialogue(script, config, progress):
    turns = script["turns"]
    body = {
        "model": config["model"],
        "full": bool(script.get("full")),
        "speed": script.get("speed", "normal"),
        "chapters": [c["index"] for c in script.get("chapters", [])],
        "sections": script.get("direction", {}).get("sections", []),
        "turns": [
            {k: t[k] for k in ("text", "speaker", "cue", "cue_after") if k in t}
            for t in turns
        ],
    }
    with request(config, "dialogue", body) as response:
        budget = MAX_BYTES * 4 // 3 + 1024**2
        last_check = time.monotonic()
        while budget > 0:
            line = response.readline(budget)
            if not line:
                break
            budget -= len(line)
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ConversionError(INVALID)
            if "progress" in item:
                if time.monotonic() - last_check >= 3:
                    audio_settings.require(config["revision"])
                    last_check = time.monotonic()
                progress(voice_label(item["progress"]))
                continue
            if "error" in item:
                raise ConversionError("双人配音未通过检查，请稍后重试或调整稿件。")
            data = base64.b64decode(item["mp3"], validate=True)
            if len(data) > MAX_BYTES:
                raise ConversionError(INVALID)
            advance(progress, "verify", "正在检查 MP3 格式、时长与台词时间点…")
            _, actual, _ = frames(data)
            duration = float(item["duration"])
            timing = item["timing"]
            if (
                not math.isfinite(duration)
                or abs(duration - actual) > 0.25
                or len(timing) != len(turns)
            ):
                raise ConversionError(INVALID)
            last = -1
            for i, (t, meta) in enumerate(zip(turns, timing, strict=True)):
                start = meta["start"]
                if not 0 <= start < duration or start <= last:
                    raise ConversionError(INVALID)
                last = t["start"] = start
                score = meta.get("similarity")
                if score is not None and 0 <= score <= 1:
                    t["similarity"] = score
                if "cue" not in meta:
                    t.pop("cue", None)
                    t.pop("cue_after", None)
                if meta.get("check_pronunciation"):
                    t["check_pronunciation"] = True
                    for j, c in reversed(
                        list(enumerate(script.get("chapters", []), 1))
                    ):
                        if c["index"] <= i:
                            script["review_sections"] = sorted(
                                set(script.get("review_sections", [])) | {j}
                            )
                            break
            return data, duration
    raise ConversionError(INVALID)


def generate(script, revision, progress, folder=None):
    config = audio_settings.require(revision)
    try:
        if config["protocol"] == "dialogue":
            data, duration = dialogue(script, config, progress)
        else:
            data, duration = speech(script, config, progress, folder)
            advance(progress, "verify", "正在检查音频时长…")
    except ConversionError:
        raise
    except (
        TypeError,
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        raise ConversionError(INVALID) from None
    verify_duration(duration, script.get("full", False))
    script.update(
        duration=round(duration, 3),
        credit=CREDIT,
        engine=config["model"],
        synthetic=True,
    )
    return {"script": script, "mp3": base64.b64encode(data).decode("ascii")}

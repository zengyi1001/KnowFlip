"""Bounded local audio decoding, silence-aware windows and timed recognition."""

import os
import re
import sys
from pathlib import Path

from . import ConversionError

RATE = 16000
WINDOW = 90
MAX_TIME = 3 * 3600
FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,mp3,ogg,matroska,webm,aac,flac,wav"


def quiet_cut(samples):
    """Pick a low-energy 60 ms interval near the end, retaining both sides."""
    import numpy as np

    frame = RATE // 50
    lookback = RATE * 8
    region = samples[-lookback:].reshape(-1, frame)
    power = np.mean(region * region, axis=1)
    smooth = power[:-2] + power[1:-1] + power[2:]
    return len(samples) - lookback + (int(smooth.argmin()) + 1) * frame + frame // 2


def windows(pcm):
    """An absolute sample clock avoids rounding drift between chunks."""
    import numpy as np

    limit = WINDOW * RATE * 2
    pending = bytearray()
    start = 0
    for block in pcm:
        pending.extend(block)
        if start + len(pending) // 2 > MAX_TIME * RATE:
            raise ConversionError("目前支持 3 小时以内的单集。")
        while len(pending) >= limit:
            audio = np.frombuffer(pending, dtype="<i2", count=limit // 2).astype(
                np.float32
            )
            audio /= 32768
            cut = quiet_cut(audio)
            del pending[: cut * 2]
            yield start, audio[:cut]
            start += cut
    if pending:
        audio = np.frombuffer(pending, dtype="<i2").astype(np.float32)
        yield start, audio / 32768


def decode(path):
    import av

    with (
        path.open("rb") as src,
        av.open(
            src, options={"protocol_whitelist": "", "format_whitelist": FORMATS}
        ) as container,
    ):
        if not container.streams.audio:
            raise ConversionError("没有可用音轨。")
        stream = container.streams.audio[0]
        duration = (
            float(stream.duration * stream.time_base) if stream.duration else None
        )
        if duration and duration > MAX_TIME + 1:
            raise ConversionError("目前支持 3 小时以内的单集。")
        converter = av.AudioResampler(format="s16", layout="mono", rate=RATE)

        def pcm():
            for frame in container.decode(audio=0):
                for block in converter.resample(frame):
                    yield block.to_ndarray().tobytes()
            for block in converter.resample(None):
                yield block.to_ndarray().tobytes()

        end = 0
        for start, audio in windows(pcm()):
            end = (start + len(audio)) / RATE
            yield start, audio, duration
        if end < 1:
            raise ConversionError("音频过短，无法转写。")
        if duration and end < duration - max(2, duration * 0.001):
            raise ConversionError("音轨提前结束，未交付残缺文字稿，请重新导入。")


def chinese_model():
    root = Path(
        os.environ.get("READPETAL_SENSEVOICE_MODEL")
        or Path(sys.prefix) / "share/readpetal/sensevoice"
    )
    if not (root / "model.int8.onnx").is_file() or not (root / "tokens.txt").is_file():
        return None
    try:
        import sherpa_onnx
    except ImportError:
        return None
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(root / "model.int8.onnx"),
        tokens=str(root / "tokens.txt"),
        num_threads=3,
        language="zh",
        use_itn=True,
    )


def timed_sentences(result):
    """Split only at matching punctuation with a real next-token timestamp."""
    text = result.text.strip()
    tokens, times = result.tokens, result.timestamps
    if len(tokens) != len(times):
        yield 0, text
        return
    breaks = [
        times[i + 1] for i, t in enumerate(tokens[:-1]) if t in ("。", "！", "？")
    ]
    pieces = re.split(r"(?<=[。！？])(?=.)", text)
    if len(breaks) != len(pieces) - 1 or breaks != sorted(breaks):
        yield 0, text
        return
    yield from zip([0, *breaks], pieces, strict=True)


def chinese_segments(model, audio, spans):
    for span in spans:
        begin, end = span["start"], span["end"]
        stream = model.create_stream()
        stream.accept_waveform(RATE, audio[begin:end])
        model.decode_stream(stream)
        result = stream.result
        if not result.text.strip() and end - begin >= RATE * 10:
            raise ConversionError("连续语音未能转写，已停止生成，请检查音轨。")
        offsets = list(timed_sentences(result))
        if any(not 0 <= delay < (end - begin) / RATE for delay, _ in offsets):
            offsets = [(0, result.text)]
        for delay, text in offsets:
            if text.strip():
                yield begin / RATE + delay, text.strip()


def transcribe(path, progress, title, model_path):
    from faster_whisper import WhisperModel
    from faster_whisper.vad import get_speech_timestamps

    progress("正在本机解码音频…")
    lines = []
    whisper = chinese = None
    language = prompt = None
    for start, audio, duration in decode(path):
        spans = get_speech_timestamps(
            audio,
            min_silence_duration_ms=650,
            max_speech_duration_s=22,
            speech_pad_ms=240,
            min_speech_duration_ms=120,
        )
        end = (start + len(audio)) / RATE
        amount = (
            f"{min(99, int(100 * end / duration))}%"
            if duration
            else f"{int(end) // 60} 分钟"
        )
        if not spans:
            progress(f"正在检测语音 · {amount}")
            continue
        if whisper is None and chinese is None:
            progress("正在识别语种…")
            whisper = WhisperModel(
                model_path,
                device="cpu",
                compute_type="int8",
                cpu_threads=4,
                local_files_only=True,
            )
            first = spans[0]["start"]
            lang, confidence, _ = whisper.detect_language(
                audio=audio[first : first + 30 * RATE]
            )
            language = lang if confidence > 0.65 else None
            if language == "zh":
                chinese = chinese_model()
                if chinese is not None:
                    whisper = None
                else:
                    prompt = f"以下是《{title}》的简体中文逐字稿，包含标点符号。"
        if chinese is not None:
            source = chinese_segments(chinese, audio, spans)
        else:
            segments, _ = whisper.transcribe(
                audio,
                language=language,
                initial_prompt=prompt,
                beam_size=3,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            source = ((seg.start, seg.text) for seg in segments)
        before = len(lines)
        for offset, text in source:
            if text.strip():
                lines.append((start / RATE + offset, text.strip()))
        if (
            len(lines) == before
            and sum(s["end"] - s["start"] for s in spans) >= 10 * RATE
        ):
            raise ConversionError("连续语音未能转写，已停止生成，请检查音轨。")
        label = "中文转写" if chinese is not None else "本机转写"
        progress(f"正在{label} · {amount}")
    return lines

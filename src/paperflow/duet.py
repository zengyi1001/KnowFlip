"""Local two-voice production worker. Timed evidence lives alongside the MP3."""

import base64
import io
import json
import os
import re
import sys
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from . import ConversionError
from .dialogue import blocks, local_client, source_language, validate, write_script
from .model_study import dsh_client
from .transcript import normalize

RATE = 24000
SPEEDS = {"slow": 0.93, "normal": 1.0, "fast": 1.08}
CREDIT = "本期为人工智能改编的中文对谈，两位主播均为合成声音。"
VOICES = {"女": (5, 1.16), "男": (61, 1.11)}


def location(name):
    return Path(
        os.environ.get("READPETAL_" + name.upper() + "_MODEL")
        or Path(sys.prefix) / "share" / "readpetal" / name
    )


def available(dsh=False):
    from importlib.util import find_spec

    if os.environ.get("READPETAL_SOULX_HOME"):
        home = Path(os.environ["READPETAL_SOULX_HOME"])
        if not os.access(home / "env/bin/python", os.X_OK):
            return None
        deps = ("av", "numpy", "mlx_lm", "sherpa_onnx")
        files = (
            "env/bin/python",
            "engine/soulxpodcast/models/soulxpodcast.py",
            "upstream/example/podcast_script/script_mandarin.json",
            "upstream/example/audios/female_mandarin.wav",
            "upstream/example/audios/male_mandarin.wav",
            "cache/s3tokenizer/speech_tokenizer_v2_25hz.onnx",
            "base/config.json",
            "base/tokenizer.json",
            "base/soulxpodcast_config.json",
            "base/model.safetensors.index.json",
            *(f"base/model-{i:05d}-of-00003.safetensors" for i in range(1, 4)),
            location("sensevoice").resolve() / "model.int8.onnx",
            location("sensevoice").resolve() / "tokens.txt",
            "base/flow.pt",
            "base/hift.pt",
            "base/campplus.onnx",
        )
    elif os.environ.get("READPETAL_QWEN_TTS_MODEL"):
        home = location("qwen_tts")
        deps = ("av", "numpy", "mlx_audio")
        files = (
            "config.json",
            "model.safetensors",
            "speech_tokenizer/model.safetensors",
            "speech_tokenizer/config.json",
            "tokenizer_config.json",
        )
    else:
        home = location("kokoro")
        deps = ("av", "numpy", "sherpa_onnx")
        files = (
            "voices.bin",
            "tokens.txt",
            "model.int8.onnx",
            "lexicon-zh.txt",
            "lexicon-us-en.txt",
        )
    if not all((home / f).is_file() for f in files) or not all(
        find_spec(dep) for dep in deps
    ):
        return None
    if dsh:
        return "dsh"
    if (location("qwen") / "config.json").is_file() and find_spec("mlx_lm"):
        return "local"
    return None


# MLX overrides language="chinese" for dialect speakers (e.g. Dylan → Beijing).
RADIO_VOICES = {"女": "serena", "男": "aiden"}


def delivery(text, previous, role):
    """Direct the exchange using cues, without quoting the preceding script."""
    base = (
        "专业电台双人知识访谈。标准普通话，面对搭档自然交流，认真亲切，精神饱满。"
        + (
            "青年男主持，使用全国通用的标准普通话，字音准确，不加儿化音。中音明亮清晰，声音扎实，表达坦诚。"
            if role == "男"
            else "女主持，声音明朗温暖，吐字清晰，表达从容。"
        )
        + "正常交谈音量，节奏流畅，语调有自然起伏，重音清楚而克制。"
    )
    if text == CREDIT:
        return base + "清晰平实地读节目说明。"
    if not previous:
        return base + "开场亲切、利落，语气专注，像在邀请搭档一起思考。"
    if text.endswith(("？", "?")):
        return base + (
            "顺着搭档的话简短确认，重音放在疑问处，尾音轻收。"
            if len(text) < 17
            else "真诚地向搭档提问，在问题的重点处稍微提亮，句尾自然收住。"
        )
    if previous.endswith(("？", "?")):
        return base + "自然接住搭档的问题，直接作答，重点清楚，语气笃定。"
    if len(text) < 14:
        return base + "专注地听完后简短接话，声音明快，句尾收稳。"
    return base + "接着搭档的话讲下去，突出关键细节，转折处稍停，句尾自然落下。"


class ConversationalVoice:
    """Opt-in local MLX CustomVoice, using only the model's stock voices."""

    def __init__(self, home):
        from mlx_audio.tts.utils import load_model

        if not (home / "model.safetensors").is_file():
            raise ConversionError("找不到本地双人语音模型，请检查模型目录。")
        self.model = load_model(str(home.resolve()))

    def synthesize(self, role, line, previous):
        import numpy as np

        parts = []
        for chunk in self.model.generate_custom_voice(
            text=line,
            speaker=RADIO_VOICES[role],
            language="chinese",
            instruct=delivery(line, previous, role),
            temperature=0.69,
            top_p=0.9,
            max_tokens=min(490, 60 + len(line) * 6),
        ):
            if chunk.sample_rate != RATE:
                raise ConversionError("双人语音采样率不符。")
            parts.append(np.asarray(chunk.audio).reshape(-1))
        if not parts:
            raise ConversionError("本地语音模型未返回音频。")
        return np.concatenate(parts)


def speaker():
    if os.environ.get("READPETAL_QWEN_TTS_MODEL"):
        return ConversationalVoice(location("qwen_tts"))
    import sherpa_onnx as so

    home = location("kokoro")
    model = so.OfflineTtsKokoroModelConfig(
        model=str(home / "model.int8.onnx"),
        voices=str(home / "voices.bin"),
        tokens=str(home / "tokens.txt"),
        lexicon=",".join(
            str(home / ("lexicon-" + lang + ".txt")) for lang in ("zh", "us-en")
        ),
    )
    config = so.OfflineTtsConfig(
        model=so.OfflineTtsModelConfig(kokoro=model, num_threads=3),
        max_num_sentences=1,
        silence_scale=0.82,
    )
    if not config.validate():
        raise ConversionError("请检查本机双人语音模型。")
    tts = so.OfflineTts(config)
    if tts.num_speakers != 103 or tts.sample_rate != RATE:
        raise ConversionError("需要中文 Kokoro 1.1 多音色模型。")
    return tts


@lru_cache(maxsize=1)
def english_words(path):
    try:
        with path.open(encoding="utf-8") as f:
            return frozenset(line.partition(" ")[0].lower() for line in f)
    except OSError:
        return None


def pronounce_word(match):
    # Kokoro silently skips unknown words. Spell short unknown names instead.
    word = match[0]
    lexicon = english_words(location("kokoro") / "lexicon-us-en.txt")
    if lexicon and word.lower() not in lexicon and 2 <= len(word) <= 10:
        return " ".join(word.upper())
    return word


DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")


def read_number(match):
    raw = match[0]
    integer, _, fraction = raw.rstrip("%").partition(".")
    if len(integer) > 4 or integer.startswith("0"):
        result = integer.translate(DIGITS)
    else:
        result = ""
        for index, digit in enumerate(integer):
            if digit == "0":
                if result and not result.endswith("零"):
                    result += "零"
                continue
            result += (
                digit.translate(DIGITS)
                + ("", "十", "百", "千")[len(integer) - 1 - index]
            )
        result = result.rstrip("零")
        if result.startswith("一十"):
            result = result[1:]
    if fraction:
        result += "点" + fraction.translate(DIGITS)
    return ("百分之" if raw.endswith("%") else "") + result


def spoken(text, role=None):
    # Change only common locatives for the male narrator. Keep the script and
    # lexical 儿 (儿童, 女儿, etc.) intact.
    if role == "男":
        text = re.sub(
            r"([这那哪])儿(?=$|开始|出发|[，。！？、,.!?\s]|[的有是能会在要看说做数来去没呢啊吗])",
            r"\1里",
            text,
        )
    text = re.sub(r"(?<![A-Za-z])logo(?![A-Za-z])", "标志", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<![A-Za-z])apps?(?![A-Za-z])", "应用", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?<!\d)(?:19|20)\d{2}(?=\s*年)",
        lambda m: m[0].translate(DIGITS),
        text,
    )

    text = re.sub(r"(?<=[0-9]),(?=[0-9]{3}(?![0-9]))", "", text)
    text = re.sub(r"[0-9]+(?:\.[0-9]+)?%?", read_number, text)
    text = re.sub(r"(?<![a-zA-Z])AI(?![a-zA-Z])", "人工智能", text)
    text = re.sub(
        r"(?<![a-zA-Z])[A-Z]{2,6}(?![a-zA-Z])", lambda m: " ".join(m[0]), text
    )
    text = re.sub("[a-zA-Z]+", pronounce_word, text)
    text = re.sub("[“”「」《》]", "", text)
    return re.sub("[—…；：]+", "，", text)


def shape(samples):
    """Trim only edges, match active speech level and leave headroom for plosives."""
    import numpy as np

    x = np.asarray(samples, dtype=np.float32)
    if not np.isfinite(x).all() or len(x) > RATE * 42:
        raise ConversionError("语音长度异常，请重新生成。")
    voiced = np.flatnonzero(abs(x) > 0.005)
    if len(voiced) < 480:
        raise ConversionError("有一句未能合成，请重新生成。")
    x = x[max(0, voiced[0] - 1080) : voiced[-1] + 2040].copy()
    frames = x[: len(x) // 480 * 480].reshape(-1, 480)
    power = np.mean(frames**2, axis=1)
    active = power[power > power.max() * 0.01]
    gain = 0.19 / max(0.015, float(active.mean() ** 0.5))
    x = 0.91 * np.tanh(x * gain)
    x[:180] *= np.linspace(0, 1, 180)
    x[-300:] *= np.linspace(1, 0, 300)
    return x


def render_turn(tts, role, text, previous=""):
    sid, speed = VOICES[role]
    line = spoken(text, role)
    if isinstance(tts, ConversationalVoice):
        x = shape(tts.synthesize(role, line, previous))
    else:
        # Short reactions can cut in faster. Leave space around a long explanation.
        speed += 0.045 if len(line) < 17 else -0.035 if len(line) > 47 else 0
        if line.endswith(("？", "?")):
            speed -= 0.045
        elif re.search(r"\d|[a-zA-Z]{3}", line):
            speed -= 0.04
        audio = tts.generate(line, sid=sid, speed=speed)
        x = shape(audio.samples)
    if len(x) / RATE < len(re.findall("[一-鿿]", line)) / 9:
        raise ConversionError("合成语音可能缺字，请检查台词。")
    return x


def readback(verifier, audio, text, role=None):
    """A second local recognizer flags gross omissions, not exact homophones."""
    if verifier is None:
        return None, ""
    import numpy as np

    stream = verifier.create_stream()
    x = np.interp(np.arange(0, len(audio), 1.5), np.arange(len(audio)), audio)
    stream.accept_waveform(16000, x.astype(np.float32))
    verifier.decode_stream(stream)
    target, heard = (
        re.sub("[^一-鿿]", "", s) for s in (spoken(text, role), stream.result.text)
    )
    if len(target) < 9:
        return None, heard
    return round(SequenceMatcher(None, target, heard, autojunk=False).ratio(), 3), heard


def check_spoken(verifier, audio, text, role=None):
    return readback(verifier, audio, text, role)[0]


def pause_after(text, following, chapter):
    if chapter:
        return 530
    # shape() already preserves up to 130 ms of air around a change of voice.
    if following.startswith(("等会", "等一下", "等等", "不对", "哎")):
        return 12
    if len(following) < 13:
        return 45 if text.endswith(("？", "?")) else 72
    if text.endswith(("？", "?")):
        return 175 if len(text) < 20 else 240
    if following.startswith(("那", "可", "所以", "但", "对，")):
        return 150
    return 310 if len(text) > 37 else 220


def verify_duration(seconds, full):
    if full and not 300 <= seconds <= 900:
        raise ConversionError(
            f"对谈实测 {seconds:.0f} 秒，超出 5 到 15 分钟范围，请调整台词后再配音。"
        )


def single_voice(tts, role, text, previous, verifier):
    import numpy as np

    x = render_turn(tts, role, text, previous)
    score = check_spoken(verifier, x, text, role)
    if score is not None and score < 0.76:
        # Retry complex lines clause by clause, retaining the better read.
        if isinstance(tts, ConversationalVoice):
            retry = render_turn(tts, role, text, previous)
            alt = check_spoken(verifier, retry, text, role)
            if alt > score:
                x, score = retry, alt
        pieces = (
            []
            if isinstance(tts, ConversationalVoice)
            else re.split(r"(?<=[，。？！；])(?=.)", text)
        )
        if 1 < len(pieces) <= 6 and min(map(len, pieces)) >= 4:
            retry = np.concatenate([render_turn(tts, role, p) for p in pieces])
            alt = check_spoken(verifier, retry, text, role)
            if alt > score:
                x, score = retry, alt
    return x, score


def with_credit(turns):
    return [*turns, {"speaker": "女" if len(turns) % 2 == 0 else "男", "text": CREDIT}]


def mix(script, tts, progress, verifier=None, *, dialogue=None):
    import av
    import numpy as np

    buf = io.BytesIO()
    turns = script["turns"]
    chapters = {c["index"] for c in script.get("chapters", [])}
    pos = 0
    with av.open(buf, "w", format="mp3") as output:
        output.metadata.update(
            title=script["title"], artist="KnowFlip · AI 中文双人转述"
        )
        track = output.add_stream("libmp3lame", rate=RATE)
        track.codec_context.layout = "mono"
        track.codec_context.bit_rate = 96000

        def append(x):
            nonlocal pos
            f = av.AudioFrame.from_ndarray(
                x.astype(np.float32).reshape(1, -1), format="flt", layout="mono"
            )
            f.sample_rate = RATE
            f.pts = pos
            for packet in track.encode(f):
                output.mux(packet)
            pos += len(x)

        append(np.zeros(3600))
        previous = ""
        moods = script.get("direction", {}).get("sections", [])
        section = 0
        for i, turn in enumerate(with_credit(turns)):
            if i and i in chapters:
                section += 1
            if dialogue is None:
                progress(f"正在合成对谈 · {i + 1}/{len(turns) + 1}")
            turn["start"] = round(pos / RATE, 3)
            text = turn["text"]
            role = turn["speaker"]
            if dialogue is not None:
                x, score = next(dialogue)
            else:
                x, score = single_voice(tts, role, text, previous, verifier)
            if score is not None and score < 0.5:
                raise ConversionError(
                    f"第 {i + 1} 句回听差异较大，未交付音频。请重新生成。"
                )
            previous = text
            turn["similarity"] = score
            speed = SPEEDS[script.get("speed", "normal")]
            if speed != 1:
                from .soulx import tempo

                x = shape(tempo(x, speed))
            append(x)
            pause = (
                660
                if i >= len(turns) - 1
                else pause_after(text, turns[i + 1]["text"], i + 1 in chapters)
            )
            if dialogue is not None and i < len(turns) - 1 and i + 1 not in chapters:
                pause = min(pause, 85)
                if section < len(moods):
                    # Give weighty material more space without stretching vowels.
                    pause += {"严肃": 85, "沉重": 175}.get(moods[section], 0)
            append(np.zeros(24 * pause))
        for packet in track.encode(None):
            output.mux(packet)
    data = buf.getvalue()
    with av.open(io.BytesIO(data)) as check:
        count = sum(f.samples for f in check.decode(audio=0))
    if abs(count - pos) > RATE // 5 or len(data) > 12 * 1024**2:
        raise ConversionError("音频回读异常，未交付文件。")
    verify_duration(count / RATE, script.get("full", False))
    script.update(duration=round(pos / RATE, 3), credit=CREDIT)
    return data


def revised(data, draft):
    paper = "passages" in data
    rows = data["passages"] if paper else blocks(data["lines"])
    try:
        full = isinstance(draft, dict) and (
            draft.get("full") is True
            or (isinstance(draft.get("turns"), list) and len(draft["turns"]) > 26)
        )
        if full:
            from .episode import checked_chapters, passages

            if not paper:
                rows = passages(rows)
        script = validate(draft, range(len(rows)), rows, full=full)
        if full:
            script["full"] = True

            script["chapters"] = checked_chapters(
                draft.get("chapters", []), len(script["turns"])
            )
            flagged = draft.get("review_sections", [])
            if isinstance(flagged, list):
                script["review_sections"] = sorted(
                    {
                        n
                        for n in flagged
                        if type(n) is int and 1 <= n <= len(script["chapters"])
                    }
                )
    except ValueError as exc:
        raise ConversionError("请检查修改后的台词。" + str(exc)) from None
    if paper:
        from .paper_audio import attach

        attach(script, rows)
        if not full:
            script["chapters"] = [{"index": 0, "title": script["title"]}]
    if draft.get("direction"):
        from . import direction

        topics = [c["title"] for c in script.get("chapters", [])] or [script["title"]]
        mood = direction.plan(draft["direction"], topics)
        candidates = {}
        for turn in draft["turns"]:
            prefix = turn.get("cue_after")
            event = turn.get("cue")
            if (
                isinstance(prefix, str)
                and turn["text"].startswith(prefix)
                and event in direction.EVENTS
            ):
                count = len(re.findall("[，。？！]", prefix))
                if 1 <= count <= 12:
                    candidates[turn["text"]] = (event, count)
        direction.apply(script, mood, candidates)
    script["edited"] = True
    return script


def prepare(job, progress):
    from . import paper_audio

    paper = "paper" in job
    data = (
        paper_audio.normalize(job["paper"]) if paper else normalize(job["transcript"])
    )
    language = paper_audio.language(data) if paper else source_language(data)
    style = job.get("style", "professional")
    if "draft" in job:
        script = revised(data, job["draft"])
    else:
        progress("正在准备对话模型…")
        dsh = job.get("dsh")
        send = dsh_client(**dsh) if dsh else local_client(location("qwen"))
        if paper:
            script = paper_audio.compose(data, send, progress, style)
        else:

            def directed(batch, timeout):
                if batch["duet"] in ("compose", "review", "plan"):
                    batch = {
                        **batch,
                        "instruction": batch["instruction"]
                        + "\n"
                        + paper_audio.STYLES[style],
                    }
                return send(batch, timeout)

            script = write_script(
                data, directed if "style" in job else send, progress, dsh=bool(dsh)
            )
    if not paper and "url" in data and "evidence" in script:
        from .share import parse

        source = parse(data["url"])
        for row in script["evidence"].values():
            row["url"] = source.at(int(row["time"]))
    script.update(style=style, speed=job.get("speed", "normal"))
    script["source_language"] = language
    return script


def produce(job, progress, folder=None):
    from .speech import chinese_model

    script = prepare(job, progress)
    if folder is not None:
        (folder / "script.json").write_text(json.dumps(script, ensure_ascii=False))
    if home := os.environ.get("READPETAL_SOULX_HOME"):
        import site

        if folder is None:
            raise ConversionError("请通过工作台的本地任务运行 SoulX。")
        progress("正在准备 SoulX 双人播客…")
        python = str(Path(home).absolute() / "env/bin/python")
        # Keep one cancellable PID while switching to the isolated speech runtime.
        # Include editable checkouts as well as installed wheels.
        environment = dict(
            os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])
        )
        environment.setdefault(
            "READPETAL_SENSEVOICE_MODEL", str(location("sensevoice").resolve())
        )
        os.execve(
            python,
            [python, "-m", "paperflow.soulx", str(folder), *site.getsitepackages()],
            environment,
        )
    progress("正在准备两位主播的声音…")
    audio = mix(script, speaker(), progress, chinese_model())
    return {"script": script, "mp3": base64.b64encode(audio).decode("ascii")}


def main():
    folder = Path(sys.argv[1])

    def progress(label):
        temp = folder / "next"
        temp.write_text(label)
        temp.replace(folder / "progress")

    try:
        result = produce(json.load(sys.stdin), progress, folder)
        (folder / "result").write_text(json.dumps(result, ensure_ascii=False))
    except ConversionError as exc:
        (folder / "error").write_text(str(exc))
    except ImportError:
        (folder / "error").write_text("请先安装本机对话和语音组件。")
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        AttributeError,
        MemoryError,
    ):
        (folder / "error").write_text(
            "双人播客生成失败，请检查本机模型和设备内存后重试。"
        )


if __name__ == "__main__":
    main()

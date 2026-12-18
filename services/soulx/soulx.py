"""Opt-in offline SoulX-Podcast worker for Apple silicon."""

import base64
import hashlib
import json
import os
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

from paperflow import ConversionError
from paperflow.direction import EVENTS
from paperflow.recovery import RetryJob

TAGS = {name: f"<|{name}|>" for name in EVENTS}


def inputs(turns):
    from .voice import spoken

    lines = []
    for turn in turns:
        role = turn["speaker"]
        if re.search(r"[<>\r\n]|\[S[0-9]+\]", turn["text"]):
            raise ConversionError("请移除对谈里的语音控制标记或换行。")
        text = spoken(turn["text"], role)
        cue = turn.get("cue")
        after = turn.get("cue_after")
        if (
            isinstance(cue, str)
            and cue in TAGS
            and isinstance(after, str)
            and 3 <= len(after) <= 60
            and after[-1] in "，。？！"
            and turn["text"].startswith(after)
            and len(turn["text"]) - len(after) >= 6
        ):
            # Find the boundary *after* expanding numbers and abbreviations.
            prefix = spoken(after, role)
            if text.startswith(prefix):
                text = prefix + TAGS[cue] + text[len(prefix) :]
        lines.append({"女": "[S1]", "男": "[S2]"}[role] + text)
    return lines


def load_engine(home):
    os.environ.update(
        XDG_CACHE_HOME=str(home / "cache"),
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        PYTORCH_ENABLE_MPS_FALLBACK="1",
        TOKENIZERS_PARALLELISM="false",
        NUMBA_CACHE_DIR=str(home / "cache" / "numba"),
    )
    # s3tokenizer otherwise tries to replace a damaged cache over the network.
    tokenizer = home / "cache/s3tokenizer/speech_tokenizer_v2_25hz.onnx"
    with tokenizer.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != "d43342aa12163a80bf07bffb94c9de2e120a8df2f9917cd2f642e7f4219c6f71":
        raise ConversionError("本机 SoulX 语音分词器校验失败，请重新安装。")
    sys.path.insert(0, str(home / "engine"))
    import torch

    torch.set_num_threads(6)
    torch.set_num_interop_threads(1)
    import soulxpodcast.models.soulxpodcast as sx
    from soulxpodcast.utils.infer_utils import initiate_model, process_single_input

    from .soulx_mlx import Metal

    sx.HFLLMEngine = Metal
    model, dataset = initiate_model(7, str(home / "base"), "hf", False)
    if torch.backends.mps.is_available():
        model.flow.to("mps")
        model.flow.register_forward_pre_hook(
            lambda mod, args: tuple(x.to("mps") for x in args)
        )
        model.flow.register_forward_hook(
            lambda mod, args, out: tuple(x.cpu() for x in out)
        )
    example = home / "upstream" / "example"
    spec = json.loads((example / "podcast_script/script_mandarin.json").read_text())
    prompts = [spec["speakers"][key]["prompt_text"] for key in ("S1", "S2")]
    wavs = [
        str(example / "audios" / f"{voice}_mandarin.wav")
        for voice in ("female", "male")
    ]

    def render(turns, on_turn):
        batch = process_single_input(dataset, inputs(turns), wavs, prompts, False, [])
        if list(batch["spk_ids"]) != [int(t["speaker"] == "男") for t in turns]:
            raise ConversionError("双人声线分配异常，请检查对谈。")
        batch["sampling_params"].max_tokens = 900

        # Use one joint history, changing sampling only for the current role.
        def finished(i):
            on_turn(i)
            if i + 1 < len(turns):
                direction(i + 1)

        def direction(i):
            params = batch["sampling_params"]
            params.temperature, params.top_p = (
                (0.72, 0.93) if turns[i]["speaker"] == "女" else (0.62, 0.90)
            )

        direction(0)
        result = model.forward_longform(**batch, on_turn=finished)
        clips = result["generated_wavs"]
        if len(clips) != len(turns):
            raise ConversionError("双人语音轮次不完整，请重新生成。")
        return [w.cpu().float().numpy().reshape(-1) for w in clips]

    return render


def pronunciation_mismatch(text, title, heard):
    """Screen for added erhua, named works and phrases shared with the title."""
    if heard.count("儿") > text.count("儿"):
        return True
    names = set(re.findall("《([一-鿿]{2,30})》", text))
    for match in SequenceMatcher(
        None, text, title, autojunk=False
    ).get_matching_blocks():
        names.update(re.findall("[一-鿿]{4,}", text[match.a : match.a + match.size]))
    missing = [name for name in names if name not in heard]
    if not missing:
        return False
    # ASR frequently substitutes homophones in names.
    try:
        from pypinyin import lazy_pinyin
    except ImportError:
        return True
    sounds = " " + " ".join(lazy_pinyin(heard)) + " "
    return any(
        " " + " ".join(lazy_pinyin(name)) + " " not in sounds for name in missing
    )


def take_quality(score, missed):
    # Once a line clears the ASR threshold, prefer an intact name.
    if score is None:
        return True, not missed, 0
    return score >= 0.76, not missed if score >= 0.76 else False, score


# G listening preset. Measure the rendered turn before applying any user speed.
FEMALE_RATE = 4.6 * 1.08


def pace(samples, role, text):
    """Match the host's Mandarin cadence while keeping short replies intact."""
    from .voice import RATE, spoken

    if role != "女" or len(samples) < RATE * 0.8:
        return samples
    import numpy as np

    voiced = np.flatnonzero(np.abs(samples) > 0.005)
    if not len(voiced):
        return samples
    seconds = (voiced[-1] - voiced[0] + 1) / RATE
    if seconds < 0.8:
        return samples

    # Estimate spoken units after expanding numbers and acronyms. Keep a
    # little more space for mixed-language names and technical terms.
    line = spoken(text, role)
    words = re.findall("[A-Za-z]+", line)
    units = len(re.findall("[一-鿿]", line)) + sum(
        max(1, len(re.findall("[aeiouy]+", word.lower()))) for word in words
    )
    if units < 4:
        return samples
    target = FEMALE_RATE
    if line.rstrip().endswith(("？", "?")):
        target += 0.13
    if units < 13:
        target += 0.13
    if words:
        target -= 0.14
    if units / seconds >= target:
        return samples
    # shape() keeps up to 45 ms before and 85 ms after speech. Include
    # that time in the turn's pace, with a smaller allowance on short turns.
    rate = units / (seconds + min(0.13, seconds * 0.03))
    factor = min(1.32, 0.18 + 0.82 * target / rate)
    return tempo(samples, float(factor) if factor > 1.02 else 1.0, presence=True)


def tempo(samples, speed, *, presence=False):
    import av
    import numpy as np

    from .voice import RATE

    graph = av.filter.Graph()
    filters = [graph.add_abuffer(sample_rate=RATE, format="flt", layout="mono")]
    if speed != 1:
        filters.append(graph.add("atempo", str(speed)))
    if presence:
        # G audition's clarity curve. The final shape() matches speech levels.
        filters.append(graph.add("highpass", "f=80"))
        for hz, width, gain in (
            (320, 1, -1.2),
            (1750, 0.86, 1.8),
            (3250, 1.1, 2),
            (7200, 1.4, -1.1),
        ):
            filters.append(graph.add("equalizer", f"f={hz}:t=q:w={width}:g={gain}"))
    graph.link_nodes(*filters, graph.add("abuffersink"))
    graph.configure()
    # Give the overlap window some space past the final syllable. shape()
    # trims the surplus silence before ASR and chapter timestamping.
    data = np.pad(np.asarray(samples, dtype=np.float32), (0, RATE // 15))
    frame = av.AudioFrame.from_ndarray(data.reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate, frame.pts = RATE, 0
    graph.push(frame)
    graph.push(None)
    output = []
    while True:
        try:
            output.append(graph.pull().to_ndarray().reshape(-1))
        except av.error.EOFError:
            break
    if not output:
        raise ConversionError("女声调速未产生音频，请检查本机音频组件。")
    return np.concatenate(output)


def without_cue(turn):
    return {k: v for k, v in turn.items() if k not in ("cue", "cue_after")}


def clear_cue(turn):
    turn.pop("cue", None)
    turn.pop("cue_after", None)


def _read_group(path, count):
    from zipfile import BadZipFile

    import numpy as np

    try:
        with np.load(path, allow_pickle=False) as data:
            meta = json.loads(str(data["meta"]))
            if len(meta) != count:
                return
            result = []
            for i, (score, missed, removed) in enumerate(meta):
                wave = data[str(i)]
                if (
                    wave.ndim != 1
                    or not len(wave)
                    or wave.dtype != np.float32
                    or not np.isfinite(wave).all()
                    or (score is not None and not 0.5 <= score <= 1)
                ):
                    return
                result.append((wave, score, missed, removed))
            return result
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, EOFError):
        return None


def _save_group(path, clips):
    import numpy as np

    temp = path.with_suffix(".partial")
    with temp.open("wb") as f:
        np.savez(
            f,
            meta=json.dumps([row[1:] for row in clips]),
            **{
                str(i): np.asarray(row[0], dtype=np.float32)
                for i, row in enumerate(clips)
            },
        )
    temp.replace(path)


def turn_groups(turns, chapters):
    """Keep replies in their question's acoustic context when a batch fills."""
    starts = {chapter["index"] for chapter in chapters}
    start = 0
    while start < len(turns):
        end = min(start + 8, len(turns))
        if end < len(turns):
            cuts = [
                i
                for i in range(end, start + 4, -1)
                if not turns[i - 1]["text"].rstrip().endswith(("？", "?"))
            ]
            if cuts:
                end = next((i for i in cuts if i in starts), cuts[0])
        yield start, turns[start:end]
        start = end


def dialogue(script, render, verifier, progress, folder=None):
    from paperflow.recovery import digest

    from .voice import with_credit

    turns = with_credit(script["turns"])
    for start, group in turn_groups(turns, script.get("chapters", [])):
        # Checkpoints store processed audio. Avoid mixing different cadences.
        key = digest(["G-2-ras", FEMALE_RATE, group])
        path = folder / f"speech-{start}-{key}.npz" if folder else None
        clips = _read_group(path, len(group)) if path else None
        if clips is not None:
            progress(f"已恢复配音 · {start + len(group)}/{len(turns)}")
        else:

            def notify(i, *_, start=start):
                progress(f"正在合成 SoulX 双人对谈 · {start + i + 1}/{len(turns)}")

            clips = list(
                _record(
                    group, render, verifier, script["title"], start, notify, progress
                )
            )
            if any(score is not None and score < 0.5 for _, score, _, _ in clips):
                raise RetryJob(f"第 {start + 1} 句起的配音回读差异较大。")
            if path:
                _save_group(path, clips)
        for i, (x, score, missed, removed) in enumerate(clips):
            turn = group[i]
            if removed:
                clear_cue(turn)
            if missed:
                turn["check_pronunciation"] = True
                for number, chapter in reversed(
                    list(enumerate(script.get("chapters", []), 1))
                ):
                    if chapter["index"] <= start + i:
                        script["review_sections"] = sorted(
                            set(script.get("review_sections", [])) | {number}
                        )
                        break
            yield x, score


def _record(group, render, verifier, title, start, notify, progress):
    from .voice import readback, shape

    def assess(samples, turn):
        x = shape(pace(samples, turn["speaker"], turn["text"]))
        score, heard = readback(verifier, x, turn["text"], turn["speaker"])
        return x, score, pronunciation_mismatch(turn["text"], title, heard)

    try:
        clips = render(group, notify)
    except ValueError:
        for turn in group:
            clear_cue(turn)
        clips = render(group, notify)
    for i, (clip, turn) in enumerate(zip(clips, group, strict=True)):
        try:
            x, score, missed = assess(clip, turn)
        except ConversionError:
            x, score, missed = None, 0, True
        if missed or (score is not None and score < 0.76):
            progress(f"正在复录第 {start + i + 1} 句…")
            retry, alt, still_missing = assess(
                render([without_cue(turn)], lambda *_: None)[0], turn
            )
            if x is None or take_quality(alt, still_missing) > take_quality(
                score, missed
            ):
                clear_cue(turn)
                x, score, missed = retry, alt, still_missing
        yield x, score, missed, "cue" not in turn


def main():
    folder = Path(sys.argv[1])
    # The speech venv owns torch/transformers. Reuse MLX, ASR and PyAV from
    # the calling application's ABI-compatible environment.
    sys.path.extend(sys.argv[2:])

    def progress(status):
        temp = folder / "progress.new"
        temp.write_text(status)
        temp.replace(folder / "progress")

    try:
        from paperflow.speech import chinese_model

        from .voice import mix

        home = Path(os.environ["READPETAL_SOULX_HOME"]).resolve()
        script = json.loads((folder / "script.json").read_text())
        verifier = chinese_model()
        if verifier is None:
            raise ConversionError("请配置本机 SenseVoice，用于检查合成语音。")
        render = load_engine(home)
        waves = dialogue(script, render, verifier, progress, folder)
        audio = mix(script, None, progress, dialogue=waves)
        script.update(engine="SoulX-Podcast-1.7B", synthetic=True)
        result = {"script": script, "mp3": base64.b64encode(audio).decode("ascii")}
        (folder / "result").write_text(json.dumps(result, ensure_ascii=False))
    except RetryJob as exc:
        (folder / "retry").write_text(str(exc))
    except ConversionError as exc:
        (folder / "error").write_text(str(exc))
    except Exception:
        (folder / "retry").write_text("SoulX 本机合成中断。")
        raise


if __name__ == "__main__":
    main()

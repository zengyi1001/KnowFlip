"""Opt-in offline SoulX-Podcast worker for Apple silicon."""

import base64
import hashlib
import json
import os
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

from . import ConversionError
from .direction import EVENTS

TAGS = {name: f"<|{name}|>" for name in EVENTS}


def inputs(turns):
    from .duet import spoken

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
        result = model.forward_longform(**batch, on_turn=on_turn)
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


def pace(samples, role):
    """Shorten the female host's turns without resampling her pitch."""
    from .duet import RATE

    if role != "女" or len(samples) < RATE * 0.8:
        return samples
    return tempo(samples, 1.06 if len(samples) < RATE * 2 else 1.12)


def tempo(samples, speed):
    import av
    import numpy as np

    from .duet import RATE

    graph = av.filter.Graph()
    graph.link_nodes(
        graph.add_abuffer(sample_rate=RATE, format="flt", layout="mono"),
        graph.add("atempo", str(speed)),
        graph.add("abuffersink"),
    )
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


def dialogue(script, render, verifier, progress):
    from .duet import readback, shape, with_credit

    turns = with_credit(script["turns"])

    def assess(samples, turn):
        x = shape(pace(samples, turn["speaker"]))
        score, heard = readback(verifier, x, turn["text"], turn["speaker"])
        return x, score, pronunciation_mismatch(turn["text"], script["title"], heard)

    # Keep shared acoustic history within an exchange. Limit recovery to a
    # short group so an early stop cannot invalidate the previous chapters.
    for start in range(0, len(turns), 8):
        group = turns[start : start + 8]

        def notify(i, *_, start=start):
            progress(f"正在合成 SoulX 双人对谈 · {start + i + 1}/{len(turns)}")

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
        from .duet import mix
        from .speech import chinese_model

        home = Path(os.environ["READPETAL_SOULX_HOME"]).resolve()
        script = json.loads((folder / "script.json").read_text())
        verifier = chinese_model()
        if verifier is None:
            raise ConversionError("请配置本机 SenseVoice，用于检查合成语音。")
        render = load_engine(home)
        waves = dialogue(script, render, verifier, progress)
        audio = mix(script, None, progress, dialogue=waves)
        script.update(engine="SoulX-Podcast-1.7B", synthetic=True)
        result = {"script": script, "mp3": base64.b64encode(audio).decode("ascii")}
        (folder / "result").write_text(json.dumps(result, ensure_ascii=False))
    except ConversionError as exc:
        (folder / "error").write_text(str(exc))
    except Exception:
        (folder / "error").write_text("SoulX 本地合成失败，请检查语音环境与模型文件。")
        raise


if __name__ == "__main__":
    main()

"""Dialogue editor and audio service client. Timed evidence lives alongside the MP3."""

import json
import os
import re
import sys
from pathlib import Path

from . import ConversionError, recovery
from .dialogue import blocks, local_client, source_language, validate, write_script
from .model_study import dsh_client
from .podcast_progress import Timeline, advance
from .transcript import normalize


def location(name):
    return Path(
        os.environ.get("READPETAL_" + name.upper() + "_MODEL")
        or Path(sys.prefix) / "share" / "readpetal" / name
    )


def available(dsh=False):
    return "script" if dsh else None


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
        # Old paper drafts have no speaker labels. Never infer by parity
        # once the writer has assigned a voice to a turn.
        turns = draft.get("turns") if isinstance(draft, dict) else None
        assigned = (
            paper
            and isinstance(turns, list)
            and any(isinstance(t, dict) and "speaker" in t for t in turns)
        )
        script = validate(draft, range(len(rows)), rows, full=full, speakers=assigned)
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


def prepare(job, progress, *, folder=None):
    from . import episode_editor, paper_audio

    paper = "paper" in job
    data = (
        paper_audio.normalize(job["paper"]) if paper else normalize(job["transcript"])
    )
    language = paper_audio.language(data) if paper else source_language(data)
    style = job.get("style", "professional")
    if "draft" in job:
        advance(progress, "script", "正在核对已有稿件与出处…")
        script = revised(data, job["draft"])
    else:
        progress("正在准备对话模型…")
        dsh = job.get("dsh")
        send = dsh_client(**dsh) if dsh else local_client(location("qwen"))
        journal = None
        if dsh and folder is not None:
            journal = send = recovery.Journal(folder, send, progress)
        try:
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
        except episode_editor.AssemblyError:
            # Never discard an unrelated review because the whole show failed.
            raise
        except (ConversionError, ValueError) as exc:
            if journal:
                journal.reject_last()
                reason = (
                    str(exc) if isinstance(exc, ConversionError) else "编稿未通过核对。"
                )
                raise recovery.RetryJob(reason) from None
            raise
    if not paper and "url" in data and "evidence" in script:
        from .share import parse

        source = parse(data["url"])
        for row in script["evidence"].values():
            row["url"] = source.at(int(row["time"]))
    script.update(style=style, speed=job.get("speed", "normal"))
    script["source_language"] = language
    return script


def produce(job, progress, folder=None):

    script = (
        prepare(job, progress)
        if folder is None
        else recovery.resume_script(job, folder, prepare, progress)
    )
    advance(progress, "script", f"对谈稿已就绪 · {len(script['turns'])} 句", "ready")
    if job.get("script_only"):
        script["credit"] = "本稿由人工智能改编，请结合原文核对。"
        return {"script": script, "script_only": True}
    from . import audio_provider

    advance(progress, "voice", "正在连接配音服务…")
    return audio_provider.generate(script, job.get("audio_revision"), progress, folder)


def main():
    folder = Path(sys.argv[1])

    progress = Timeline(folder)
    try:
        result = produce(json.load(sys.stdin), progress, folder)
        (folder / "result").write_text(json.dumps(result, ensure_ascii=False))
    except recovery.RetryJob as exc:
        (folder / "retry").write_text(str(exc))
    except (ConversionError, recovery.StopJob) as exc:
        (folder / "error").write_text(str(exc))
    except ImportError:
        (folder / "error").write_text("无法加载编稿组件。")
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        AttributeError,
        MemoryError,
    ):
        (folder / "error").write_text("双人播客生成失败，请检查模型配置后重试。")


if __name__ == "__main__":
    main()

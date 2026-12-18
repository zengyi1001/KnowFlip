"""Local, bounded podcast events. Only the worker writes while it is running."""

import re
import time

from . import recovery

LIMIT = 256
PHASES = ("source", "script", "voice", "verify")


def advance(progress, phase, label, kind="step"):
    """Keep the plain progress callback for callers outside the desktop worker."""
    if isinstance(progress, Timeline):
        progress.record(phase, label, kind)
    else:
        progress(label)


def voice_label(value):
    # A remote service can echo any input. Only persist known status messages.
    if isinstance(value, str) and re.fullmatch(
        r"(?:自动续跑 · )?(?:正在准备本机音色…|正在复录第 [0-9]{1,4} 句…|"
        r"(?:正在合成 SoulX 双人对谈|正在合成对谈|已恢复配音) · [0-9]{1,4}/[0-9]{1,4})",
        value,
    ):
        return value
    return "正在合成双人对谈…"


class Timeline:
    def __init__(self, folder):
        self.path = folder / "podcast-events.json"
        rows = recovery.read(self.path)
        self.events = (
            [
                e
                for e in rows[-LIMIT:]
                if isinstance(e, dict)
                and e.get("phase") in PHASES
                and isinstance(e.get("at"), int)
                and isinstance(e.get("text"), str)
                and isinstance(e.get("kind"), str)
            ]
            if isinstance(rows, list)
            else []
        )

    @property
    def phase(self):
        return self.events[-1]["phase"] if self.events else "source"

    def __call__(self, label):
        self.record(self.phase, label)

    def record(self, phase, label, kind="step"):
        row = {"phase": phase, "text": label[:96], "kind": kind}
        if (
            self.events
            and kind == "step"
            and all(self.events[-1][k] == v for k, v in row.items())
        ):
            return
        row["at"] = int(time.time() * 1000)
        self.events.append(row)
        # Keep the start and transitions ahead of per-sentence updates.
        if len(self.events) > LIMIT:
            drop = next(
                (
                    i
                    for i in range(1, len(self.events) - 1)
                    if self.events[i]["phase"] == self.events[i - 1]["phase"]
                    and self.events[i]["kind"] == "step"
                ),
                1,
            )
            self.events.pop(drop)
        recovery.write(self.path, self.events)

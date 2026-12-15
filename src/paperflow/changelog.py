"""Read publisher-provided transcript paragraphs with coarse time anchors."""

import re
from html.parser import HTMLParser

from . import ConversionError


class Episode(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.lines = []
        self.in_title = self.content = self.paragraph = self.skip = False
        self.clock = 0
        self.parts = []
        self.in_stamp = self.after_stamp = False
        self.break_item = False

    def flush(self):
        text = " ".join("".join(self.parts).split())
        self.parts.clear()
        if text:
            self.lines.append([self.clock, text])

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "div":
            classes = (a.get("class") or "").split()
            if "transcript-item" in classes:
                self.break_item = "transcript-item--break" in classes
            self.content = "transcript-item-text" in classes and not self.break_item
        if not self.content:
            return
        if tag == "p":
            self.paragraph = True
        if tag == "a" and "data-play" in a:
            self.skip = True
        if tag == "a" and a.get("class") == "timestamp":
            stamp = (a.get("href") or "").removeprefix("#t=")
            if re.fullmatch(r"(?:\d{1,2}:)?\d{1,2}:\d\d(?:\.\d+)?", stamp):
                seconds = 0
                for value in stamp.split(":"):
                    seconds = 60 * seconds + float(value)
                if self.parts:
                    self.parts[-1] = self.parts[-1].removesuffix("[")
                self.flush()
                self.in_stamp = True
                self.clock = max(self.clock, seconds)

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.content and self.paragraph and not self.skip and not self.in_stamp:
            if self.after_stamp:
                data = data.removeprefix("]")
                self.after_stamp = False
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.in_stamp:
            self.in_stamp = False
            self.after_stamp = True
        if tag in ("p", "div") and self.content:
            self.flush()
            self.paragraph = self.skip = False
            if tag == "div":
                self.content = False


def parse_episode(page):
    p = Episode()
    p.feed(page)
    if not p.clock or len(p.lines) < 5:
        raise ConversionError("这期节目暂无带时间标记的公开文字稿，请换一集。")
    return p.title, p.lines, None

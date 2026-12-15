"""Recognize one public share. Never send the surrounding message or tracking fields."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from . import ConversionError, arxiv

FEEDS = (
    "anchor.fm",
    "feeds.megaphone.fm",
    "feeds.simplecast.com",
    "feeds.buzzsprout.com",
    "feeds.transistor.fm",
    "feeds.fireside.fm",
    "feeds.npr.org",
    "rss.art19.com",
    "feeds.publicradio.org",
    "feeds.soundon.fm",
    "feed.xyzfm.space",
)
LABELS = {
    "changelog": "Changelog",
    "xyz": "小宇宙",
    "bili": "哔哩哔哩",
    "youtube": "YouTube",
    "apple": "Apple Podcasts",
    "rss": "播客 RSS",
}
LINK = re.compile(r"""https?://[^\s<>"'【】「」《》。，；！？、）]+""", re.IGNORECASE)
BAD = "请粘贴一条 arXiv、小宇宙、Apple 播客、B 站、YouTube 或受支持的播客 RSS 链接。"


@dataclass(frozen=True)
class Share:
    kind: str
    url: str

    def at(self, sec):
        if self.kind == "changelog":
            return self.url + f"#t={sec}"
        if self.kind == "bili":
            return self.url + ("&" if "?" in self.url else "?") + f"t={sec}"
        if self.kind == "youtube":
            return self.url + f"&t={sec}s"
        return self.url


def parse(message):
    if not isinstance(message, str) or len(message) > 8192:
        raise ConversionError(BAD)
    links = LINK.findall(message)
    if len(links) > 1:
        raise ConversionError("检测到多个链接，请每次只导入一条。")
    url = links[0].rstrip(".,;!)]}") if links else message.strip()
    if arxiv.LINK.fullmatch(url):
        return Share("arxiv", "https://arxiv.org/pdf/" + arxiv.paper_id(url))
    try:
        u = urlsplit(url)
        if (
            u.scheme not in ("http", "https")
            or not u.hostname
            or u.hostname != u.netloc.lower()
        ):
            raise ValueError
        host = u.hostname
        query = parse_qs(u.query, max_num_fields=80)
    except ValueError:
        raise ConversionError(BAD) from None

    def param(key):
        values = query.get(key, [])
        return values[0] if len(values) == 1 else ""

    path = u.path.rstrip("/")
    if host == "changelog.com" and re.fullmatch(
        r"/(?:podcast|practicalai|gotime|jsparty|friends)/[1-9]\d{0,5}", path
    ):
        return Share("changelog", "https://changelog.com" + path)
    if host in ("www.xiaoyuzhoufm.com", "xiaoyuzhoufm.com") and re.fullmatch(
        r"/episode/[0-9a-fA-F]{24}", path
    ):
        return Share("xyz", "https://www.xiaoyuzhoufm.com" + path)
    if host in ("b23.tv", "bili2233.cn") and re.fullmatch(r"/[A-Za-z0-9]{4,24}", path):
        return Share("short", "https://" + host + path)
    if host in ("www.bilibili.com", "m.bilibili.com", "bilibili.com") and re.fullmatch(
        r"/video/(BV[a-zA-Z0-9]{10}|av[0-9]{1,15})", path
    ):
        part = param("p") if "p" in query else "1"
        if re.fullmatch("[1-9][0-9]{0,3}", part):
            return Share("bili", "https://www.bilibili.com" + path + "/?p=" + part)
    if host in ("youtube.com", "m.youtube.com", "www.youtube.com", "youtu.be"):
        video = (
            path[1:]
            if host == "youtu.be"
            else param("v")
            if path == "/watch"
            else path[8:]
            if path.startswith("/shorts/")
            else ""
        )
        if re.fullmatch(r"[a-zA-Z0-9_-]{11}", video):
            return Share("youtube", "https://www.youtube.com/watch?v=" + video)
    if host == "podcasts.apple.com":
        m = re.fullmatch(r"/([a-z]{2})/podcast/(?:[^/]+/)?id([0-9]{1,15})", path)
        if m and re.fullmatch("[0-9]{1,15}", param("i")):
            return Share(
                "apple",
                f"https://podcasts.apple.com/{m[1]}/podcast/id{m[2]}?i=" + param("i"),
            )
        raise ConversionError("请在 Apple 播客中分享具体单集，而非整个节目。")
    if (
        host in FEEDS
        and re.fullmatch(r"/[a-zA-Z0-9._/-]{1,250}", path)
        and ".." not in path
    ):
        return Share("rss", "https://" + host + path)
    raise ConversionError(BAD)

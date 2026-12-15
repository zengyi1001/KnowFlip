"""Public media retrieval and offline transcription. Runs in an expendable child."""

import html
import json
import os
import re
import sys
import time
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from . import ConversionError
from .share import FEEDS, parse
from .speech import MAX_TIME, transcribe

AUDIO = (
    *FEEDS,
    "media.xyzcdn.net",
    "tk.wavpub.com",
    "media-one-free-volc.wavpub.com",
    "media.xyzfm.space",
    "d3ctxlq1ktw2nl.cloudfront.net",
    "traffic.megaphone.fm",
    "traffic.libsyn.com",
    "cdn.simplecast.com",
    "audio.simplecast.com",
    "media.transistor.fm",
    "www.buzzsprout.com",
    "podcast.audio",
    "art19.com",
    "chrt.fm",
    "podtrac.com",
    "pdst.fm",
    "podcastcdn.com",
    "npr.org",
    "omny.fm",
    "podcasts.files.bbci.co.uk",
)
VIDEO = (
    "bilivideo.com",
    "bilivideo.cn",
    "hdslb.com",
    "bilibili.com",
    "youtube.com",
    "googlevideo.com",
    "biliapi.net",
)
MAX_AUDIO = 192 * 1024**2
TEXT_LIMIT = 4 * 1024**2
REDIRECTS = (301, 302, 303, 307, 308)


def get(url, hosts, *, file=None, referer=None, location=False, progress=None):
    """Resume only byte-identical audio. Never combine data across redirects."""
    limit = MAX_AUDIO if file else TEXT_LIMIT
    deadline = time.monotonic() + (900 if file else 35)
    retries = 0
    offset = 0
    total = etag = None
    last_percent = -1
    for _ in range(11):
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or u.netloc != u.hostname
            or not u.hostname
            or not any(u.hostname == h or u.hostname.endswith("." + h) for h in hosts)
            or not url.isascii()
            or len(url) > 8192
        ):
            raise ConversionError(
                "当前暂不支持这个媒体来源，请换用节目官方的公开分享链接。"
            )
        if time.monotonic() > deadline:
            raise ConversionError("下载超时，请重试。")
        headers = {
            "User-Agent": "Mozilla/5.0 KnowFlip/0.4",
            "Accept-Encoding": "identity",
        }
        if referer:
            headers["Referer"] = referer
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": etag})
        conn = HTTPSConnection(u.hostname, timeout=15)
        try:
            conn.request(
                "GET",
                (u.path or "/") + ("?" + u.query if u.query else ""),
                headers=headers,
            )
            with conn.getresponse() as response:
                if (
                    not offset
                    and response.status in REDIRECTS
                    and response.getheader("Location")
                ):
                    url = urljoin(url, response.getheader("Location"))
                    if location:
                        return url
                    continue
                if file and response.status in (502, 503, 504):
                    raise HTTPException("temporary service failure")
                if offset:
                    if (
                        response.status != 206
                        or response.getheader("ETag") != etag
                        or response.getheader("Content-Range")
                        != f"bytes {offset}-{total - 1}/{total}"
                    ):
                        raise ConversionError("音轨已变化或暂不支持续传，请重新导入。")
                else:
                    if location or response.status != 200:
                        raise ConversionError(
                            "无法获取公开内容，请检查链接是否仍有效，或稍后重试。"
                        )
                    total = response.length
                    etag = response.getheader("ETag")
                    if total is not None and total > limit:
                        raise ConversionError(
                            "音频超过 192 MiB，请选择较短的单集。"
                            if file
                            else "来源数据过大。"
                        )
                data = bytearray()
                while True:
                    chunk = response.read1(65536)
                    if time.monotonic() > deadline:
                        raise ConversionError("下载超时，请重试。")
                    if not chunk:
                        break
                    offset += len(chunk)
                    if offset > limit or (total is not None and offset > total):
                        raise ConversionError("媒体文件过大或长度异常，请更换单集。")
                    if file:
                        file.write(chunk)
                        if progress and total:
                            percent = int(offset * 100 / total)
                            if percent > last_percent:
                                progress(f"正在下载公开音轨 · {percent}%")
                                last_percent = percent
                    else:
                        data.extend(chunk)
                if total is not None and offset != total:
                    raise HTTPException("incomplete")
                return bytes(data)
        except (OSError, HTTPException) as exc:
            if not file or retries >= 5:
                raise ConversionError("下载不完整，请检查网络后重试。") from exc
            if offset and not (
                total
                and offset < total
                and etag
                and re.fullmatch(r'"[^"\r\n]+"', etag)
                and file.tell() == offset
            ):
                raise ConversionError("来源无法安全续传，请重新导入。") from exc
            retries += 1
            if progress:
                progress(f"正在恢复音轨下载 · 第 {retries} 次重试…")
            time.sleep(min(2 ** (retries - 1), 8))
        finally:
            conn.close()
    raise ConversionError("媒体地址多次跳转，请使用原始分享链接。")


class Meta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.in_title = False
        self.in_schema = False
        self.notes = ""
        self.title = ""

    def handle_data(self, data):
        if self.in_schema and len(data) < 256000:
            try:
                schema = json.loads(data)
            except (ValueError, RecursionError):
                return
            if (
                isinstance(schema, dict)
                and schema.get("@type") == "PodcastEpisode"
                and isinstance(schema.get("description"), str)
            ):
                self.notes = schema["description"][:24000]
        if self.in_title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_schema = False
        if tag == "title":
            self.in_title = False

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "script" and d.get("type") == "application/ld+json":
            self.in_schema = True
        if tag == "meta":
            self.fields[d.get("property")] = d.get("content")


def captions(data, fmt):
    if fmt == "json3":
        for event in json.loads(data)["events"]:
            line = "".join(s.get("utf8", "") for s in event.get("segs", [])).strip()
            if line:
                yield event["tStartMs"] / 1000, line
    elif fmt == "bili":
        for item in json.loads(data)["body"]:
            yield item["from"], item["content"]
    else:
        for cue in re.split(r"\n[ \t]*\n", data.decode("utf-8-sig").replace("\r", "")):
            match = re.search(
                r"(?m)^(?:(\d+):)?(\d\d):(\d\d)[.,](\d{3})\s+-->[^\n]*\n", cue
            )
            if match:
                h, m, s, ms = map(int, match.groups("0"))
                yield (
                    h * 3600 + m * 60 + s + ms / 1000,
                    html.unescape(re.sub("<[^>]+>", "", cue[match.end() :])).strip(),
                )


def rss(share, episode=None):
    from defusedxml import ElementTree

    root = ElementTree.fromstring(get(share.url, FEEDS))
    items = root.findall("./channel/item")
    if not items:
        raise ConversionError("这个订阅源没有可用单集。")
    if episode is None and len(items) > 1:
        return {
            "episodes": [
                {"title": (x.findtext("title") or "未命名单集")[:180], "id": item_id(x)}
                for x in items[:100]
            ]
        }
    item = (
        items[0]
        if episode is None
        else next((x for x in items[:100] if item_id(x) == episode), None)
    )
    if item is None:
        raise ConversionError("订阅源已更新，请重新选择单集。")
    title = item.findtext("title") or root.findtext("./channel/title")
    for t in item.findall("{https://podcastindex.org/namespace/1.0}transcript"):
        if t.get("type") in ("text/vtt", "application/x-subrip"):
            try:
                lines = list(captions(get(t.get("url", ""), AUDIO), "vtt"))
                if lines:
                    return title, lines, None
            except (ValueError, OSError, HTTPException):
                continue
    audio = item.find("enclosure")
    return title, None, audio.get("url") if audio is not None else None


def item_id(item):
    import hashlib

    audio = item.find("enclosure")
    identity = item.findtext("guid") or (
        audio.get("url") if audio is not None else None
    )
    if not identity:
        identity = (item.findtext("title") or "") + (item.findtext("pubDate") or "")
    return hashlib.sha256(identity.encode()).hexdigest()


def video(share):
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "listsubtitles": True,
        "socket_timeout": 12,
        "retries": 0,
        "extractor_retries": 0,
        "cachedir": False,
        "proxy": "",
        "logger": Quiet(),
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(share.url, download=False)
    except DownloadError:
        raise ConversionError(
            "平台未提供可公开访问的字幕或音轨，可能需要登录。请换一条公开链接。"
        ) from None
    if (
        not info
        or info.get("_type", "video") != "video"
        or info.get("is_live")
        or info.get("availability") not in (None, "public", "unlisted")
    ):
        raise ConversionError("请使用一条公开、非直播的视频链接。")
    if (info.get("duration") or 0) > MAX_TIME:
        raise ConversionError("目前支持 3 小时以内的单集。")
    for field in ("subtitles", "automatic_captions"):
        tracks = info.get(field) or {}
        for lang in sorted(
            tracks,
            key=lambda k: (
                not k.endswith("-orig"),
                not k.startswith(info.get("language") or "zh"),
                not k.startswith("en"),
            ),
        ):
            if lang in ("danmaku", "live_chat"):
                continue
            for track in tracks[lang]:
                fmt = track.get("ext")
                if fmt not in ("json3", "vtt", "srt", "json"):
                    continue
                if "tlang" in parse_qs(urlsplit(track.get("url", "")).query):
                    continue
                try:
                    data = (
                        track["data"].encode()
                        if track.get("data")
                        else get(track["url"], VIDEO)
                    )
                    lines = list(captions(data, "bili" if fmt == "json" else fmt))
                    if lines:
                        return info["title"], lines, None
                except (ValueError, OSError, HTTPException, KeyError):
                    continue
    audio = [
        f
        for f in info.get("formats", [])
        if f.get("protocol") == "https"
        and f.get("vcodec") == "none"
        and not f.get("has_drm")
    ]
    return (
        info.get("title"),
        None,
        min(audio, key=lambda f: abs((f.get("abr") or f.get("tbr") or 0) - 80))["url"]
        if audio
        else None,
    )


class Quiet:
    def debug(self, *args, **kwargs):
        pass

    warning = error = info = debug


def resolve(share, episode):
    if share.kind == "changelog":
        from .changelog import parse_episode

        return parse_episode(get(share.url, ("changelog.com",)).decode())
    if share.kind == "xyz":
        meta = Meta()
        meta.feed(get(share.url, ("www.xiaoyuzhoufm.com",)).decode())
        title = meta.title.partition(" | ")[0].strip() or meta.fields.get("og:title")
        return title, None, meta.fields.get("og:audio"), meta.notes
    if share.kind == "apple":
        region = share.url.split("/")[3]
        show, track = share.url.split("/id")[-1].split("?i=")
        url = f"https://itunes.apple.com/lookup?id={show}&entity=podcastEpisode&limit=200&country={region}"
        for item in json.loads(get(url, ("itunes.apple.com",)))["results"]:
            if (
                item.get("kind") == "podcast-episode"
                and str(item.get("trackId")) == track
            ):
                return item.get("trackName"), None, item.get("episodeUrl")
        raise ConversionError("未在此地区最近 200 集中找到该单集，请核对分享链接。")
    if share.kind == "rss":
        return rss(share, episode)
    if share.kind in ("bili", "youtube"):
        return video(share)
    raise ConversionError("请使用单集分享链接。")


def import_media(message, episode, folder, progress):
    share = parse(message)
    progress("正在获取公开单集信息…")
    if share.kind == "short":
        url = get(share.url, ("b23.tv", "bili2233.cn"), location=True)
        share = parse(url)
        if share.kind != "bili":
            raise ConversionError("短链接未指向 B 站视频，请复制视频页链接。")
    details = resolve(share, episode)
    if isinstance(details, dict):
        return details
    title, lines, audio, *notes = details
    origin = "字幕"
    if not lines:
        if not audio:
            raise ConversionError("该单集没有可用的公开字幕或音轨，请换一条链接。")
        model_path = os.environ.get("READPETAL_WHISPER_MODEL") or str(
            Path(sys.prefix) / "share" / "readpetal" / "whisper"
        )
        if not model_path or not (Path(model_path) / "model.bin").is_file():
            raise ConversionError("本机尚未安装离线语音模型，请配置转写组件后重试。")
        progress("正在下载公开音轨…")
        media = folder / "audio"
        try:
            with media.open("wb") as file:
                get(
                    audio,
                    VIDEO if share.kind in ("bili", "youtube") else AUDIO,
                    file=file,
                    progress=progress,
                    referer="https://www.bilibili.com/"
                    if share.kind == "bili"
                    else None,
                )
            lines = transcribe(media, progress, (title or "")[:100], model_path)
        finally:
            media.unlink(missing_ok=True)
        origin = "本机转写"
    if not lines:
        raise ConversionError("没有识别到清晰语音，未生成文字稿。")
    from .spoken import terms
    from .transcript import normalize

    return normalize(
        {
            "url": share.url,
            "title": (title or "未命名单集")[:180],
            "origin": origin,
            "terms": terms(notes[0]) if notes else [],
            "lines": lines,
        }
    )


def main():
    folder = Path(sys.argv[1])

    def progress(label):
        temp = folder / "next"
        temp.write_text(label)
        temp.replace(folder / "progress")

    try:
        job = json.load(sys.stdin)
        data = import_media(job["url"], job.get("episode"), folder, progress)
        (folder / "result").write_text(json.dumps(data, ensure_ascii=False))
    except ConversionError as exc:
        (folder / "error").write_text(str(exc))
    except ImportError:
        (folder / "error").write_text("缺少音视频转写组件，请安装后重试。")
    except (HTTPException, OSError):
        (folder / "error").write_text("未能读取公开媒体，请检查网络或换一条单集链接。")
    except (ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError):
        (folder / "error").write_text(
            "该平台返回的内容暂时无法解析，请换一条公开单集链接。"
        )


if __name__ == "__main__":
    main()

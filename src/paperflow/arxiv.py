"""Fetch a public paper by identifier, never by a caller-supplied host or path."""

import re
import time
from http.client import HTTPException, HTTPSConnection

from . import ConversionError
from .parser import MAX_BYTES

LINK = re.compile(
    r"(?:https?://)?(?:www\.)?arxiv\.org/(?:pdf|abs|html)/"
    r"(?P<id>(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z.-]{0,35}/[0-9]{7})(?:v[1-9][0-9]{0,4})?)"
    r"(?:\.pdf)?/?(?:[?#][^\s]*)?",
    re.ASCII | re.IGNORECASE,
)
TOO_LARGE = "文件超过 25 MB，请下载并拆分后导入。"
TIMEOUT = "下载超时，请重试或下载 PDF 后从本机导入。"


def paper_id(link):
    match = LINK.fullmatch(link.strip()) if isinstance(link, str) else None
    if not match:
        raise ConversionError("请输入 arXiv 的 PDF、摘要或 HTML 页面链接。")
    return match["id"].lower()


def _read_pdf(response, deadline):
    if response.status == 404:
        raise ConversionError("未找到这篇论文，请核对 arXiv 链接和版本号。")
    if response.status == 429:
        raise ConversionError("arXiv 请求过于频繁，请稍后重试。")
    if response.status != 200:
        raise ConversionError("arXiv 暂时无法提供论文，请稍后重试或从本机导入。")
    if response.length is not None and response.length > MAX_BYTES:
        raise ConversionError(TOO_LARGE)
    data = bytearray()
    while True:
        chunk = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
        if time.monotonic() > deadline:
            raise ConversionError(TIMEOUT)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > MAX_BYTES:
            raise ConversionError(TOO_LARGE)
        if len(data) >= 5 and not data.startswith(b"%PDF-"):
            raise ConversionError("链接未返回 PDF，请核对论文链接。")
    if response.length or len(data) < 5:
        raise ConversionError("论文下载不完整，请重试。")
    return bytes(data)


def download(link):
    identifier = paper_id(link)
    deadline = time.monotonic() + 45
    # Fixed TLS origin. Do not forward cookies, URL parameters or follow redirects.
    conn = HTTPSConnection("arxiv.org", timeout=12)
    try:
        conn.request(
            "GET", "/pdf/" + identifier, headers={"User-Agent": "ReadPetal/0.3"}
        )
        with conn.getresponse() as response:
            return identifier.replace("/", "-") + ".pdf", _read_pdf(response, deadline)
    except TimeoutError as exc:
        raise ConversionError(TIMEOUT) from exc
    except (OSError, HTTPException) as exc:
        raise ConversionError("无法连接 arXiv，请检查网络或从本机导入 PDF。") from exc
    finally:
        conn.close()

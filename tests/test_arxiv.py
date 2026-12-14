import unittest
from io import BytesIO
from unittest.mock import patch

from paperflow import ConversionError, arxiv
from paperflow.web import app, imports


class Response(BytesIO):
    def __init__(self, data=b"%PDF-1.7", status=200, length=None):
        super().__init__(data)
        self.status = status
        self.length = length

    def read1(self, size):
        chunk = super().read1(min(size, 3))
        if self.length is not None:
            self.length -= len(chunk)
        return chunk


class ArxivImport(unittest.TestCase):
    link = "https://arxiv.org/pdf/2505.13975"
    endpoint = "/api/import/arxiv"

    def test_paper_links(self):
        for link, expected in (
            (self.link, "2505.13975"),
            ("https://arxiv.org/abs/2505.13975v2#page=2", "2505.13975v2"),
            ("arxiv.org/html/2303.08774v1", "2303.08774v1"),
            ("http://www.arxiv.org/pdf/1001.1234.pdf", "1001.1234"),
            ("https://arxiv.org/abs/hep-th/9901001v4", "hep-th/9901001v4"),
        ):
            self.assertEqual(arxiv.paper_id(link), expected)

    @patch("paperflow.arxiv.HTTPSConnection")
    def test_invalid_links_never_connect(self, connection):
        client = app.test_client()
        for bad in (
            None,
            [],
            3,
            "",
            "https://example.org/paper.pdf",
            "https://arxiv.org.example.org/pdf/2505.13975",
            "https://arxiv.org@localhost/pdf/2505.13975",
            "file:///paper.pdf",
            self.link + "/../other",
            self.link + "%0a",
            "https://arxiv.org/search/",
            self.link + "v0",
        ):
            with self.subTest(bad=bad):
                response = client.post(self.endpoint, json={"url": bad})
                self.assertEqual(response.status_code, 422)
        self.assertEqual(
            client.post(self.endpoint, data={"url": self.link}).status_code, 422
        )
        connection.assert_not_called()

    @patch("paperflow.arxiv.HTTPSConnection")
    def test_fetch_only_id_and_return_attachment(self, connection):
        client = app.test_client()
        conn = connection.return_value
        conn.getresponse.return_value = Response(length=8)
        response = client.post(
            self.endpoint, json={"url": self.link + "v3.pdf?private=abc#page=4"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"%PDF-1.7")
        self.assertEqual(response.headers["X-Paper-Name"], "2505.13975v3.pdf")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Content-Disposition"], "attachment")
        connection.assert_called_once_with("arxiv.org", timeout=12)
        self.assertEqual(conn.request.call_args.args, ("GET", "/pdf/2505.13975v3"))
        conn.close.assert_called_once()

    @patch("paperflow.arxiv.HTTPSConnection")
    def test_failures_and_concurrency(self, connection):
        client = app.test_client()
        with imports, imports:
            self.assertEqual(
                client.post(self.endpoint, json={"url": self.link}).status_code, 503
            )
            connection.assert_not_called()
        conn = connection.return_value
        conn.getresponse.side_effect = [
            TimeoutError(),
            OSError(),
            Response(status=302),
            Response(status=404),
            Response(status=429),
            Response(),
        ]
        for message in ("超时", "无法连接", "暂时", "未找到", "频繁"):
            error = client.post(self.endpoint, json={"url": self.link})
            self.assertEqual(error.status_code, 422)
            self.assertIn(message, error.json["error"])
        self.assertEqual(
            client.post(self.endpoint, json={"url": self.link}).status_code, 200
        )
        self.assertEqual(conn.close.call_count, 6)

    @patch("paperflow.arxiv.MAX_BYTES", 8)
    def test_stream_limits_and_incomplete_files(self):
        for response, error in (
            (Response(length=12), "25 MB"),
            (Response(b"%PDF-1234"), "25 MB"),
            (Response(b"<html>"), "PDF"),
            (Response(b"%PDF-", length=8), "不完整"),
            (Response(b""), "不完整"),
        ):
            with self.assertRaisesRegex(ConversionError, error):
                arxiv._read_pdf(response, float("inf"))
        with self.assertRaisesRegex(ConversionError, "超时"):
            arxiv._read_pdf(Response(), 0)
        self.assertEqual(arxiv._read_pdf(Response(), float("inf")), b"%PDF-1.7")

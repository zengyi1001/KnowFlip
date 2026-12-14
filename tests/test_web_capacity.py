import subprocess
import unittest
from unittest.mock import patch

from paperflow.sample import example
from paperflow.web import app, slots


class WebCapacity(unittest.TestCase):
    def test_timeout_overload_bad_pdf_and_recovery(self):
        data = example()
        with app.test_client() as client:

            def send(body):
                return client.post(
                    "/api/convert", data=body, content_type="application/pdf"
                )

            with patch(
                "paperflow.web.subprocess.run",
                side_effect=subprocess.TimeoutExpired("worker", 90),
            ):
                for _ in range(3):
                    failure = send(data)
                    self.assertEqual(failure.status_code, 422)
                    self.assertIn("超时", failure.json["error"])
            with slots, slots:
                self.assertIn("任务较多", send(data).json["error"])
            self.assertEqual(send(b"%PDF-invalid").status_code, 422)
            result = send(data)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(
                client.delete(
                    "/api/document", headers={"X-Document": result.json["id"]}
                ).status_code,
                204,
            )

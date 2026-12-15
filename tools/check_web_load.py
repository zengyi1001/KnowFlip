"""Exercise both Web conversion slots locally, with no server or PDF files exported."""

import argparse
import io
import json
import resource
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from paperflow.web import app


def check(data):
    start = Barrier(2)

    def run():
        with app.test_client() as client:
            start.wait(timeout=10)
            t = time.monotonic()
            result = client.post(
                "/api/convert?summaries=1&vocabulary=1&flashcards=1",
                data={
                    "document": (io.BytesIO(data), "input.pdf"),
                },
            )
            if result.status_code != 200:
                raise RuntimeError(result.get_json()["error"])
            meta = result.get_json()
            headers = {"X-Document": meta["id"]}
            try:
                if set(meta["editions"]) != {"reading", "flashcards"}:
                    raise RuntimeError(
                        f"Unexpected editions: {sorted(meta['editions'])}"
                    )
                for name in meta["editions"]:
                    resp = client.get("/api/document?edition=" + name, headers=headers)
                    if resp.status_code != 200 or not resp.data.startswith(b"%PDF-"):
                        raise RuntimeError("Missing PDF")
            finally:
                client.delete("/api/document", headers=headers)
            if client.get("/api/document", headers=headers).status_code != 404:
                raise RuntimeError("Document still available")
            return {
                "seconds": round(time.monotonic() - t, 2),
                "pages": meta["editions"],
                "warnings": {
                    f"{issue['edition']}/{issue['code']}": len(issue["pages"])
                    for issue in meta["quality"]["issues"]
                },
            }

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run) for _ in range(2)]
        results = [j.result() for j in jobs]
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return {
        "jobs": results,
        "max_child_rss_mib": round(
            child / (1024**2 if sys.platform == "darwin" else 1024), 1
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    args = parser.parse_args()
    print(json.dumps(check(args.pdf.read_bytes())))

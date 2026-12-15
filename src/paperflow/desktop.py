"""Private, parent-owned WSGI service for the installed DSH desktop plugin."""

import os
import sys
import tempfile
import threading
from pathlib import Path

from werkzeug.serving import make_server

from .web import app


def main():
    os.umask(0o077)
    from . import import_jobs, media_runtime

    app.config["PAPERFLOW_DESKTOP"] = True
    import_jobs.runtime = media_runtime.load()
    with tempfile.TemporaryDirectory(prefix="pf-", dir="/tmp") as home:
        socket = Path(home) / "web.sock"
        app.config["DSH_SOCKET"] = str(socket) + ".ai"
        with make_server(f"unix://{socket}", 0, app, threaded=True) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                print(socket, flush=True)
                # Disposing the plugin or exiting Electron closes the parent's pipe.
                sys.stdin.buffer.read(1)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()

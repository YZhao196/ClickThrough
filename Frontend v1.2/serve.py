#!/usr/bin/env python3
"""Serve Frontend v1.2 with byte ranges, so the replay video can seek.

`python -m http.server` does not implement Range requests, and a browser cannot
seek a WebM without them: the video plays from the start and every marker click
resets to zero. This is the same idea as the engine's artifact route, kept tiny.

    python "Frontend v1.2/serve.py" 8770
"""

from __future__ import annotations

import argparse
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class RangeHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if not self.headers.get("Range"):
            return super().do_GET()
        self._range()

    def do_HEAD(self) -> None:  # noqa: N802 (http.server API)
        if not self.headers.get("Range"):
            return super().do_HEAD()
        self._range()

    def _range(self) -> None:
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().do_GET() if self.command == "GET" else super().do_HEAD()
        try:
            size = os.path.getsize(path)
            handle = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return

        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if not match:
            handle.close()
            self.send_error(400, "Bad range")
            return
        first, last = match.groups()
        start = int(first) if first else 0
        end = int(last) if last else size - 1
        if start >= size or start > end:
            handle.close()
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        end = min(end, size - 1)
        length = end - start + 1
        handle.seek(start)

        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(handle.read(length))
        handle.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", type=int, default=8770)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), RangeHandler)
    print(f"Frontend v1.2 on http://127.0.0.1:{args.port}/index.html", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

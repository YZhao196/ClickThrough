"""A stand-in for a real app's dev server.

This file exists so the folder-and-goal path can be developed and tested without
a Node toolchain. It plays the role `npm run dev` plays for a real application:
it binds a port, prints the URL it is serving on, and keeps running until it is
killed.

The port is chosen by the operating system and *printed*, rather than fixed, on
purpose. A launcher that can only find an app on a port it was told about is not
a launcher — real dev servers pick their port, or fall back to the next free one,
and say so in their output. Parsing that output is the part worth exercising.

Nothing here belongs to the product. It is an application the product is pointed
at, and the product must be able to be pointed at one it has never seen.
"""

from __future__ import annotations

import http.server
import pathlib
import socketserver
import sys


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(pathlib.Path(__file__).parent), **kwargs)

    def log_message(self, *args) -> None:
        pass  # a quiet dev server; the product reads the page, not the log


def main() -> int:
    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as httpd:
        host, port = httpd.server_address[:2]
        # Printed, not passed: this line is what a launcher has to find.
        print(f"serving on http://{host}:{port}/", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Serve the built site (_build/site) on this machine.

    pixi run serve                  # port 8000, or the next free port if 8000 is taken
    pixi run serve --port 9000      # exactly this port

It prints the address to open.  Stop it with Ctrl-C.
"""
from __future__ import annotations

import argparse
import errno
import functools
import http.server
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "_build" / "site"
HOST = "127.0.0.1"
DEFAULT_PORT = 8000


class Handler(http.server.SimpleHTTPRequestHandler):
    # Text files as UTF-8 text, so that the browser shows ſ, æ and ☉ instead of downloading them.
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".md": "text/plain; charset=utf-8",
        ".tex": "text/plain; charset=utf-8",
        ".toml": "text/plain; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
        ".woff2": "font/woff2",
    }


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_port = False


def in_use(port: int) -> bool:
    """Is something already answering on this port?  (Binding alone can succeed next to a
    server bound to all interfaces, which would then quietly take its local traffic.)"""
    try:
        with socket.create_connection((HOST, port), timeout=0.3):
            return True
    except OSError:
        return False


def bind(port: int) -> Server | None:
    if in_use(port):
        return None
    try:
        return Server((HOST, port), functools.partial(Handler, directory=str(SITE)))
    except OSError as e:
        if e.errno in (errno.EADDRINUSE, errno.EACCES):
            return None
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, help=f"serve on exactly this port (default: {DEFAULT_PORT} or the next free one)")
    args = ap.parse_args(argv)
    if not (SITE / "index.html").exists():
        print("No site in _build/site yet: run `pixi run build` first.", file=sys.stderr)
        return 1
    if args.port is not None:
        server = bind(args.port)
        if server is None:
            print(f"Port {args.port} is in use; choose another with --port.", file=sys.stderr)
            return 1
    else:
        server = None
        for port in range(DEFAULT_PORT, DEFAULT_PORT + 50):
            server = bind(port)
            if server is not None:
                break
        if server is None:
            server = Server((HOST, 0), functools.partial(Handler, directory=str(SITE)))
    port = server.server_address[1]
    note = f" (port {DEFAULT_PORT} is in use)" if args.port is None and port != DEFAULT_PORT else ""
    print(f"Serving {SITE.relative_to(ROOT)} at http://{HOST}:{port}/{note}. Stop with Ctrl-C.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

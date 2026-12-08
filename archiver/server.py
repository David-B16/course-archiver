#!/usr/bin/env python3
"""View your course archive in the browser, served from this computer.

Opening the pages straight from disk works for almost everything, but YouTube refuses to play inside pages opened
that way. This tiny web server fixes that, and lets you jump around inside long videos. It only listens on this
computer (127.0.0.1) and only shows this folder.

Run it with:  python view_archive.py    (or double-click "View archive" in the archive folder)
Uses only the Python standard library. This same file also runs inside the Course Archiver app.
"""

import mimetypes
import os
import re
import socket
import sys
import threading
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PREFERRED_PORT = 8640
TYPES = {".js": "text/javascript", ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".vtt": "text/vtt",
         ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".json": "application/json", ".svg": "image/svg+xml",
         ".pdf": "application/pdf", ".html": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8"}


class ArchiveHandler(SimpleHTTPRequestHandler):
    """Static files, plus HTTP Range requests so videos can be seeked."""

    def log_message(self, *args):
        pass

    def guess_type(self, path):
        ext = os.path.splitext(path)[1].lower()
        return TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):
        rng = self.headers.get("Range")
        path = self.translate_path(self.path)
        if not rng or not os.path.isfile(path):
            try:
                return super().do_GET()
            except (ConnectionError, socket.timeout):
                return
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        size = os.path.getsize(path)
        if not m or (not m.group(1) and not m.group(2)):
            return super().do_GET()
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else size - 1
        else:  # last N bytes
            start, end = max(0, size - int(m.group(2))), size - 1
        end = min(end, size - 1)
        if start > end or start >= size:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.end_headers()
            return
        length = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Length", str(length))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                while length > 0:
                    chunk = f.read(min(256 * 1024, length))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    length -= len(chunk)
        except (ConnectionError, socket.timeout):
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def serve(root, port=PREFERRED_PORT):
    """Start serving `root` in a background thread. Returns (server, base_url)."""
    handler = partial(ArchiveHandler, directory=str(root))
    for p in (port, 0):
        try:
            httpd = _Server(("127.0.0.1", p), handler)
            break
        except OSError:
            continue
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d/" % httpd.server_address[1]


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    httpd, url = serve(root)
    print("Your course archive is open at %s" % url)
    print("Keep this window open while you browse. Close it (or press Ctrl+C) when you're done.")
    webbrowser.open(url + "index.html")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    httpd.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())

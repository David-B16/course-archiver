"""A capture browser: a separate Edge/Chrome window that the app can read from.

You sign in there yourself (Canvas single sign-on works as usual), open a page such as a Perusall reading, and
the app records it: it scrolls through the page taking screenshots and joins them into a PDF, or asks the browser
to print it. It also lets the Coursera tab pick up your sign-in after you open Coursera through Canvas.

It talks to the browser with the Chrome DevTools Protocol, using only the Python standard library. The browser
uses its own profile folder (see PROFILE), so your everyday browser is not touched. The control port only listens
on this computer (127.0.0.1).
"""

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .core import Cancelled, Reporter, ensure_dir, lp

PORT = 9333
PROFILE = Path.home() / ".course_archiver" / "browser-profile"


class BrowserError(Exception):
    pass


# --------------------------------------------------------------------------
# Finding and starting the browser
# --------------------------------------------------------------------------

def find_browser():
    cands = []
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if base:
                cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                          os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    elif sys.platform == "darwin":
        cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium",
                 "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"]
    else:
        cands = [shutil.which(n) for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                                           "microsoft-edge", "brave-browser")]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def _http_json(path, timeout=3):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def is_running():
    try:
        _http_json("/json/version", 1)
        return True
    except Exception:
        return False


def start(url="about:blank"):
    """Open the capture browser (or a new tab in it if it is already open)."""
    if is_running():
        try:
            req = urllib.request.Request("http://127.0.0.1:%d/json/new?%s" % (PORT, urllib.parse.quote(url, safe=":/?=&%")),
                                         method="PUT")
            urllib.request.urlopen(req, timeout=3).read()
        except Exception:
            pass
        return
    exe = find_browser()
    if not exe:
        raise BrowserError("Couldn't find Microsoft Edge or Google Chrome on this computer. Install one of them, "
                           "then try again.")
    ensure_dir(PROFILE)
    args = [exe, "--remote-debugging-port=%d" % PORT, "--remote-debugging-address=127.0.0.1",
            "--remote-allow-origins=http://127.0.0.1", "--user-data-dir=" + str(PROFILE),
            "--no-first-run", "--no-default-browser-check", url]
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    for _ in range(60):
        if is_running():
            return
        time.sleep(0.25)
    raise BrowserError("The capture browser didn't start. Close all its windows and try again.")


def tabs():
    """Open pages, most recently used first: [{id, title, url, webSocketDebuggerUrl}]."""
    if not is_running():
        return []
    return [t for t in _http_json("/json/list") if t.get("type") == "page" and not t.get("url", "").startswith(
        ("devtools://", "chrome-extension://", "edge://", "chrome://"))]


def forget_signins():
    """Delete the capture browser's profile (its cookies and sign-ins). The browser must be closed."""
    if is_running():
        raise BrowserError("Close the capture browser first.")
    if PROFILE.exists():
        shutil.rmtree(lp(PROFILE), ignore_errors=True)


# --------------------------------------------------------------------------
# A minimal WebSocket client and DevTools session
# --------------------------------------------------------------------------

class WebSocket:
    def __init__(self, url, timeout=60):
        u = urllib.parse.urlparse(url)
        host, port = u.hostname, u.port or 80
        self.sock = socket.create_connection((host, port), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + ("?" + u.query if u.query else "")
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise BrowserError("The browser closed the connection.")
            head += chunk
        head, self.buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise BrowserError("The browser refused the connection: %s" % head.split(b"\r\n", 1)[0].decode("latin-1"))

    def _exact(self, n):
        out = bytearray(self.buf[:n])
        self.buf = self.buf[n:]
        while len(out) < n:
            chunk = self.sock.recv(min(1 << 20, n - len(out)))
            if not chunk:
                raise BrowserError("The browser closed the connection.")
            out += chunk
        return bytes(out)

    def _frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def send(self, text):
        self._frame(0x1, text.encode("utf-8"))

    def recv(self):
        parts = []
        while True:
            b1, b2 = self._exact(2)
            opcode, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            mask = self._exact(4) if b2 & 0x80 else None
            data = self._exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x9:
                self._frame(0xA, data)
                continue
            if opcode == 0x8:
                raise BrowserError("The browser tab was closed.")
            if opcode in (0x0, 0x1, 0x2):
                parts.append(data)
                if b1 & 0x80:
                    return b"".join(parts).decode("utf-8")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Session:
    """One DevTools connection to one tab."""

    def __init__(self, tab):
        self.ws = WebSocket(tab["webSocketDebuggerUrl"], timeout=120)
        self.n = 0
        self.ignore_busy = False  # see _wait_loaded

    def call(self, method, **params):
        self.n += 1
        my_id = self.n
        self.ws.send(json.dumps({"id": my_id, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == my_id:
                if "error" in msg:
                    raise BrowserError("%s: %s" % (method, msg["error"].get("message")))
                return msg.get("result") or {}

    def js(self, expression):
        res = self.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if res.get("exceptionDetails"):
            raise BrowserError("Page script failed: %s" % res["exceptionDetails"].get("text"))
        return (res.get("result") or {}).get("value")

    def close(self):
        self.ws.close()


def cookies_for(url):
    """Cookies the capture browser holds for a site, e.g. to reuse a Coursera sign-in."""
    t = tabs()
    if not t:
        raise BrowserError("Open the capture browser first.")
    s = Session(t[0])
    try:
        return s.call("Network.getCookies", urls=[url]).get("cookies", [])
    finally:
        s.close()


# --------------------------------------------------------------------------
# Capturing a page to PDF
# --------------------------------------------------------------------------

# Finds the element that scrolls the main content. Reading apps like Perusall scroll an inner panel, not the page.
FIND_SCROLLER = r"""(() => {
  const root = document.scrollingElement || document.documentElement;
  let best = null, area = 0;
  const reader = document.querySelector('main#viewer');  // Perusall's reading panel (its side panel scrolls too)
  const consider = (el, a) => { if (a > area) { area = a; best = el; } };
  if (root.scrollHeight > root.clientHeight + 40) consider(root, innerWidth * innerHeight * 0.9);
  for (const el of document.querySelectorAll('body *')) {
    if (el.scrollHeight <= el.clientHeight + 40 || el.clientHeight < 150) continue;
    const oy = getComputedStyle(el).overflowY;
    if (oy !== 'auto' && oy !== 'scroll') continue;
    const r = el.getBoundingClientRect();
    consider(el, Math.max(0, r.width) * Math.max(0, r.height));
  }
  if (reader) best = reader.scrollHeight > reader.clientHeight + 1 ? reader : null;
  window.__caScroller = best;
  if (!best) return null;
  const isRoot = best === root, r = best.getBoundingClientRect();
  return {height: best.scrollHeight, view: best.clientHeight, vw: innerWidth, vh: innerHeight, root: isRoot,
          x: isRoot ? 0 : r.left + best.clientLeft, y: isRoot ? 0 : r.top + best.clientTop,
          w: isRoot ? root.clientWidth : best.clientWidth, h: best.clientHeight};
})()"""

SCROLL_TO = "(() => { const e = window.__caScroller; e.scrollTop = %.1f; return e.scrollTop; })()"


def _jpeg_size(b):
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xFF:
            i += 1
            continue
        marker = b[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", b[i + 5:i + 9])
            return w, h
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
    raise BrowserError("Unreadable screenshot")


MAX_PDF_SIDE = 14400.0  # the largest page PDF readers promise to open (200 inches)


def long_page_pdf(pieces, width, height, dest):
    """Write a one-page PDF of `width` x `height` (CSS pixels), with JPEG pieces placed on it.

    pieces: [(jpeg bytes, x, y, w, h)] in CSS pixels from the top-left. Later pieces are drawn over earlier ones.
    Standard library only.
    """
    s = min(1.0, MAX_PDF_SIDE / max(height, 1), MAX_PDF_SIDE / max(width, 1))
    pw, ph = width * s, height * s
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"}
    draw, names = [], []
    n = 5
    for i, (img, x, y, w, h) in enumerate(pieces):
        iw, ih = _jpeg_size(img)
        names.append("/Im%d %d 0 R" % (i, n))
        objs[n] = (("<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB /BitsPerComponent 8 "
                    "/Filter /DCTDecode /Length %d >>\nstream\n" % (iw, ih, len(img))).encode() + img + b"\nendstream")
        draw.append("q %.3f 0 0 %.3f %.3f %.3f cm /Im%d Do Q" % (w * s, h * s, x * s, ph - (y + h) * s, i))
        n += 1
    content = "\n".join(draw).encode()
    objs[3] = ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /XObject << %s >> >> "
               "/Contents 4 0 R >>" % (pw, ph, " ".join(names))).encode()
    objs[4] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for i in sorted(objs):
        offsets[i] = len(out)
        out += b"%d 0 obj\n" % i + objs[i] + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (n)
    for i in range(1, n):
        out += b"%010d 00000 n \n" % offsets[i]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (n, xref)
    ensure_dir(Path(dest).parent)
    with open(lp(dest), "wb") as f:
        f.write(out)


def _shot(s, clip=None):
    params = {"format": "jpeg", "quality": 85}
    if clip:
        x, y, w, h = clip
        params["clip"] = {"x": x, "y": y, "width": w, "height": h, "scale": 1}
    return base64.b64decode(s.call("Page.captureScreenshot", **params)["data"])


# What is still missing from the part of the page that is on screen. Perusall leaves a page of a document empty until
# it is scrolled to, then fetches it as several image slices (img.chunk), so a page only counts when all are in.
LOADING_JS = r"""(async () => {
  const sc = window.__caScroller && window.__caScroller.isConnected ? window.__caScroller : null;
  const root = document.scrollingElement || document.documentElement;
  const box = sc && sc !== root ? sc.getBoundingClientRect() : {top: 0, bottom: innerHeight};
  const where = sc || document;
  const shown = e => { const r = e.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && r.bottom > box.top + 1 && r.top < box.bottom - 1; };
  const loaded = i => i.complete && i.naturalWidth > 0;
  let missing = 0;
  const pages = [...where.querySelectorAll('.page-container')].filter(shown);
  for (const p of pages) {
    if (!p.querySelector('img, canvas') && !p.innerText.trim()) missing += 10;
    missing += [...p.querySelectorAll('img.chunk')].filter(i => !loaded(i)).length;
  }
  const imgs = [...where.querySelectorAll('img')].filter(shown);
  missing += imgs.filter(i => !i.complete && !i.classList.contains('chunk')).length;
  const busy = [...document.querySelectorAll('.p-progressspinner, .page-loader.loading, .p-skeleton, [aria-busy="true"]')]
    .some(e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; });
  if (!missing && !busy) {  // downloaded: now make sure they are decoded and painted too
    const pause = ms => new Promise(done => setTimeout(done, ms));
    await Promise.race([Promise.all(imgs.map(i => i.decode().catch(() => 0)).concat([document.fonts.ready])), pause(3000)]);
  }
  return {missing: missing, busy: busy};
})()"""


def _wait_loaded(s, rep, patience=30):
    """Wait until everything on screen has loaded. Gives up when nothing new has arrived for `patience` seconds.

    Returns what is still missing (0: all there).
    """
    began = changed = time.time()
    before, good = None, 0
    while True:
        rep.check()
        state = s.js(LOADING_JS) or {"missing": 0, "busy": False}
        now = time.time()
        if state["missing"] != before:
            before, changed = state["missing"], now
        if state["busy"] and not state["missing"] and now - began > 10:
            s.ignore_busy = True  # a spinner that never goes away isn't about the content
        if not state["missing"] and (not state["busy"] or s.ignore_busy):
            good += 1
            if good >= 2:
                return 0
        else:
            good = 0
            if now - changed > patience:
                return state["missing"]
        time.sleep(0.25)


def _warn_missing(rep, screens):
    if screens:
        rep.log("      ! %d screen%s may be incomplete: the page took too long to load. Check your internet "
                "connection, then capture it again." % (screens, "s" if screens > 1 else ""))


def _steady_shot(s, clip=None):
    """A screenshot taken once the picture has stopped changing (late highlights, fading images)."""
    img = _shot(s, clip)
    for _ in range(6):
        time.sleep(0.35)
        again = _shot(s, clip)
        if again == img:
            break
        img = again
    return img


def _load_all(s, info, rep, max_steps):
    """Scroll through the whole page once so every part of it loads, and its length settles, before capturing."""
    pos = s.js(SCROLL_TO % 0) or 0.0
    patience = 30
    for _ in range(max_steps):
        if _wait_loaded(s, rep, patience):
            patience = 5  # the connection looks stuck: don't wait this long again on every screen
        height = s.js("window.__caScroller.scrollHeight") or info["height"]
        rep.step(0.5 * min(1.0, (pos + info["h"]) / max(1, height)), "Loading the page (%d%%)…"
                 % min(100, 100 * (pos + info["h"]) // max(1, height)))
        new = s.js(SCROLL_TO % (pos + info["h"])) or 0.0
        if new <= pos + 0.5:
            break
        pos = new
        time.sleep(0.2)


def _strips(s, info, rep, max_steps):
    """Capture the page as strips. Returns (pieces for long_page_pdf, total height, screens not fully loaded)."""
    vw, vh = info["vw"], info["vh"]
    x, y, w, h = info["x"], info["y"], info["w"], info["h"]
    s.js(SCROLL_TO % 0)
    time.sleep(0.5)
    rep.step(0.5, "Capturing screen 1…")
    unloaded = 1 if _wait_loaded(s, rep, 10) else 0
    pieces = [(_steady_shot(s), 0, 0, vw, vh)]  # the whole window: header, toolbar, side panel, first screen
    pos = 0.0
    for k in range(max_steps):
        height = s.js("window.__caScroller.scrollHeight") or info["height"]
        if pos + h >= height - 1:
            break
        new = s.js(SCROLL_TO % (pos + h)) or 0.0  # exactly one screen further: no overlap
        if new <= pos + 0.5:  # the page stopped scrolling
            break
        time.sleep(0.3)
        unloaded += 1 if _wait_loaded(s, rep, 10) else 0
        new = s.js("window.__caScroller.scrollTop") or new
        delta = new - pos
        rep.step(0.5 + 0.47 * min(1.0, (new + h) / max(1, height)), "Capturing screen %d (%d%%)…"
                 % (k + 2, min(100, 100 * (new + h) // max(1, height))))
        # Only the strip that just scrolled into view, placed right below what is already captured.
        # (Screenshot clips are measured from the top of the document, which moves when the page itself scrolls.)
        top = y + h - delta + (new if info.get("root") else 0)
        pieces.append((_steady_shot(s, (x, top, w, delta)), x, y + pos + h, w, delta))
        pos = new
    end = y + pos + h
    if not info.get("root") and vh - (y + h) > 1:  # anything under the scrolling panel (a pager, a footer) goes last
        pieces.append((_shot(s, (0, y + h, vw, vh - (y + h))), 0, end, vw, vh - (y + h)))
        end += vh - (y + h)
    return pieces, max(end, vh), unloaded


def capture(tab, dest, mode="scroll", reporter=None, max_steps=400):
    """Save the page open in `tab` as a PDF at `dest`.

    mode "scroll": one long PDF page showing the whole page exactly as it looks, like a full-page screenshot.
    The window is captured once (header, toolbars, side panels), then the part that scrolls (Perusall's reading
    panel, or the page itself) is scrolled one screen at a time and each newly shown strip is added below, so the
    document reads as one continuous strip with its highlights and comment bubbles. The page is scrolled through
    once beforehand, and every screen waits until its content has really loaded. mode "print": the browser's
    own print-to-PDF (selectable text, best for ordinary web pages). Returns the number of screens captured.
    """
    rep = reporter or Reporter()
    s = Session(tab)
    try:
        s.call("Page.bringToFront")
        s.call("Emulation.setFocusEmulationEnabled", enabled=True)  # keep loading even when another window covers it
        time.sleep(0.5)
        if mode == "print":
            _wait_loaded(s, rep)
            rep.step(0.3, "Printing the page to PDF…")
            data = s.call("Page.printToPDF", printBackground=True, preferCSSPageSize=True)["data"]
            ensure_dir(Path(dest).parent)
            with open(lp(dest), "wb") as f:
                f.write(base64.b64decode(data))
            rep.step(1.0)
            return 1
        missing = _wait_loaded(s, rep)
        info = s.js(FIND_SCROLLER)
        if not info:  # nothing scrolls: one screenshot is the whole page
            vw, vh = s.js("[innerWidth, innerHeight]")
            long_page_pdf([(_steady_shot(s), 0, 0, vw, vh)], vw, vh, dest)
            _warn_missing(rep, 1 if missing else 0)
            return 1
        _load_all(s, info, rep, max_steps)
        for attempt in range(2):
            tall = s.js("window.__caScroller.scrollHeight")
            pieces, height, unloaded = _strips(s, info, rep, max_steps)
            if s.js("window.__caScroller.scrollHeight") == tall:
                break  # otherwise the page changed size while being captured, so the strips don't line up: redo it
        rep.step(0.99, "Writing the PDF…")
        long_page_pdf(pieces, info["vw"], height, dest)
        _warn_missing(rep, unloaded)
        s.js(SCROLL_TO % 0)
        return len(pieces)
    finally:
        s.close()


def clean_title(title):
    for suffix in (" | Perusall", " - Perusall", " | Canvas", " | Coursera"):
        if title.endswith(suffix):
            title = title[: -len(suffix)]
    return title.strip() or "Captured page"

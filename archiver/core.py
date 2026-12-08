"""Shared building blocks: names, paths, the HTTP client, progress reporting and the archive manifest."""

import datetime as _dt
import html
import http.client
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import VERSION

USER_AGENT = "course-archiver/%s (personal archive)" % VERSION
MANIFEST = "_archive.json"


# --------------------------------------------------------------------------
# Progress, logging and cancelling
# --------------------------------------------------------------------------

class Cancelled(Exception):
    """Raised inside an export when the user presses Stop."""


class Reporter:
    """Sends log lines and progress to the window (or the console)."""

    def __init__(self, log=None, progress=None, stop_event=None):
        self._log = log or (lambda m: print(m, flush=True))
        self._progress = progress or (lambda f, label: None)
        self._stop = stop_event
        self.span = (0.0, 1.0)

    def log(self, msg):
        self._log(msg)

    def check(self):
        if self._stop is not None and self._stop.is_set():
            raise Cancelled()

    def set_span(self, start, end):
        self.span = (start, end)
        self._progress(start, None)

    def step(self, frac, label=None):
        """Progress inside the current span (frac between 0 and 1)."""
        a, b = self.span
        frac = max(0.0, min(1.0, frac))
        self._progress(a + (b - a) * frac, label)
        self.check()


# --------------------------------------------------------------------------
# Names and paths
# --------------------------------------------------------------------------

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {
    "LPT%d" % i for i in range(1, 10)}


def safe_name(name, maxlen=60):
    """Turn any title into a file/folder name that works on Windows, macOS and Linux."""
    name = html.unescape(str(name if name is not None else "")).strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", " ", name).strip().strip(".")
    if not name:
        name = "untitled"
    if len(name) > maxlen:
        name = name[:maxlen].rstrip(" .")
    if name.split(".")[0].upper() in WINDOWS_RESERVED:
        name = "_" + name
    return name


class Namer:
    """Hands out unique names inside one folder (case-insensitive, like Windows)."""

    def __init__(self):
        self.used = set()

    def get(self, name, ext=""):
        candidate = name + ext
        n = 2
        while candidate.lower() in self.used:
            candidate = "%s (%d)%s" % (name, n, ext)
            n += 1
        self.used.add(candidate.lower())
        return candidate


def split_ext(filename):
    stem, dot, ext = filename.rpartition(".")
    if dot and stem and 0 < len(ext) <= 8 and " " not in ext:
        return stem, "." + ext
    return filename, ""


def lp(path):
    """Long-path-safe string for Windows (paths over 260 characters)."""
    s = str(path)
    if os.name == "nt" and len(s) >= 240 and not s.startswith("\\\\?\\"):
        return "\\\\?\\" + os.path.abspath(s)
    return s


def exists(path):
    return os.path.exists(lp(path))


def file_size(path):
    try:
        return os.path.getsize(lp(path))
    except OSError:
        return 0


def ensure_dir(path):
    os.makedirs(lp(path), exist_ok=True)


def write_text(path, text):
    path = Path(path)
    ensure_dir(path.parent)
    with open(lp(path), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_json(path, data):
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False))


def read_json(path, default=None):
    try:
        with open(lp(path), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def rel_link(target, from_dir):
    """Relative, URL-encoded link from an HTML file's folder to a target file."""
    r = os.path.relpath(str(target), str(from_dir)).replace(os.sep, "/")
    return urllib.parse.quote(r, safe="/#")


def parse_url(u):
    """urlparse that never raises: course pages sometimes contain broken links such as 'http://[WATCH]: ...',
    which newer Pythons reject with ValueError. Those are treated as plain text (an empty result)."""
    try:
        return urllib.parse.urlparse(u or "")
    except ValueError:
        return urllib.parse.urlparse("")


def posix_rel(target, root):
    return os.path.relpath(str(target), str(root)).replace(os.sep, "/")


# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------

def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def parse_date(value):
    if not value:
        return None
    try:
        return _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone()
    except Exception:
        return None


def fmt_date(value, with_time=True):
    d = parse_date(value)
    if not d:
        return str(value or "")
    return d.strftime("%d %b %Y, %H:%M" if with_time else "%d %b %Y")


def today():
    return _dt.date.today().strftime("%d %b %Y")


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024


def duration(ms):
    """Coursera time commitments are in milliseconds."""
    try:
        mins = int(round(float(ms) / 60000))
    except (TypeError, ValueError):
        return ""
    if mins <= 0:
        return ""
    if mins < 60:
        return "%d min" % mins
    h, m = divmod(mins, 60)
    return "%d h %d min" % (h, m) if m else "%d h" % h


def strip_tags(s):
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


# --------------------------------------------------------------------------
# HTTP client (standard library only)
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status, url, message=""):
        short = url.split("?")[0]
        super().__init__(("HTTP %s for %s %s" % (status, short, message)).strip())
        self.status = status


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward a token or sign-in cookie to another host (e.g. file storage)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old_host = urllib.parse.urlparse(req.full_url).netloc.lower()
            new_host = urllib.parse.urlparse(newurl).netloc.lower()
            if old_host != new_host:
                for h in ("Authorization", "Cookie"):
                    new.remove_header(h)
                    new.unredirected_hdrs.pop(h, None)
        return new


class HttpClient:
    """GET requests with retries. Secret headers are only ever sent to `auth_hosts`."""

    def __init__(self, auth_headers, auth_hosts, reporter=None):
        self._auth = dict(auth_headers)
        self.auth_hosts = {h.lower() for h in auth_hosts}
        self.r = reporter or Reporter()
        self.opener = urllib.request.build_opener(_StripAuthOnRedirect)

    def _open(self, url, tries=6, accept="application/json"):
        last = None
        for attempt in range(tries):
            self.r.check()
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
            if urllib.parse.urlparse(url).netloc.lower() in self.auth_hosts:
                for k, v in self._auth.items():
                    req.add_header(k, v)
            try:
                resp = self.opener.open(req, timeout=120)
                remaining = resp.headers.get("X-Rate-Limit-Remaining")
                try:
                    if remaining is not None and float(remaining) < 100:
                        time.sleep(2)
                except ValueError:
                    pass
                return resp
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read(500).decode("utf-8", "replace")
                except Exception:
                    pass
                if e.code == 403 and "rate limit" in body.lower():
                    wait = 5 * (attempt + 1)
                    self.r.log("      (the site asked us to slow down - waiting %ds)" % wait)
                    time.sleep(wait)
                    last = e
                    continue
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(min(30, 2 ** attempt))
                    last = e
                    continue
                raise ApiError(e.code, url, body[:200]) from None
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
                    http.client.HTTPException) as e:
                last = e
                wait = min(60, 2 ** attempt * 2)
                self.r.log("      (network problem: %s - retrying in %ds)" % (e, wait))
                time.sleep(wait)
        raise ApiError("network", url, str(last))

    def get_json(self, url):
        with self._open(url) as r:
            return json.loads(r.read().decode("utf-8"))

    def get_text(self, url):
        with self._open(url, accept="*/*") as r:
            return r.read().decode("utf-8", "replace")

    def download(self, url, dest):
        dest = Path(dest)
        ensure_dir(dest.parent)
        tmp = dest.with_name(dest.name + ".part")
        for attempt in range(4):
            try:
                with self._open(url, accept="*/*") as r, open(lp(tmp), "wb") as f:
                    while True:
                        chunk = r.read(1024 * 256)
                        if not chunk:
                            break
                        f.write(chunk)
                        self.r.check()
                os.replace(lp(tmp), lp(dest))
                return True
            except (http.client.IncompleteRead, ConnectionError, socket.timeout, TimeoutError,
                    urllib.error.URLError) as e:
                self.r.log("      (download interrupted: %s - retrying)" % e)
                time.sleep(3 * (attempt + 1))
            except Cancelled:
                if exists(tmp):
                    os.remove(lp(tmp))
                raise
        if exists(tmp):
            os.remove(lp(tmp))
        return False


# --------------------------------------------------------------------------
# Archive manifest: one JSON file that lists every saved course on every platform
# --------------------------------------------------------------------------

def load_manifest(root):
    m = read_json(Path(root) / MANIFEST, None) or {}
    m.setdefault("courses", {})
    m.setdefault("extras", {})
    m.setdefault("notes", {})
    return m


def save_manifest(root, manifest):
    manifest["updated"] = _dt.datetime.now().isoformat(timespec="seconds")
    write_json(Path(root) / MANIFEST, manifest)


def update_manifest(root, fn):
    m = load_manifest(root)
    fn(m)
    save_manifest(root, m)
    return m

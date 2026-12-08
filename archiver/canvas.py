"""Canvas: saves every course you can open through the official Canvas API, using your own access token."""

import html
import json
import os
import re
import urllib.parse
from pathlib import Path

from .core import (ApiError, Cancelled, HttpClient, Namer, Reporter, ensure_dir, esc, exists, file_size, fmt_date,
                   human_size, parse_date, posix_rel, rel_link, safe_name, split_ext, strip_tags, today,
                   update_manifest, write_json, write_text)
from . import media
from .pages import CourseCtx, item_row, link_or_text, write_page

ATTR_RE = re.compile(r"""(\b(?:href|src)\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
IFRAME_RE = re.compile(r"<iframe\b([^>]*?)(?:/>|>.*?</iframe>)", re.I | re.S)
ANCHOR_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
MEDIA_ID_RE = re.compile(r"\b(m-[0-9A-Za-z_]{6,})")
VIDEO_HINT = re.compile(r"youtu\.?be|vimeo\.com|loom\.com/(?:share|embed)|drive\.google\.com/file|media_comment|"
                        r"media_objects|media_attachments_iframe|<video|<audio|"
                        + "|".join(re.escape(h) for h in media.GENERIC_HOSTS), re.I)
MEDIA_EXT = media.VIDEO_EXT | media.AUDIO_EXT
ICONS = {"Page": "📄", "Assignment": "📝", "Discussion": "💬", "File": "📎", "Quiz": "✅", "ExternalUrl": "🔗",
         "ExternalTool": "🧩", "SubHeader": ""}


def normalize_url(u):
    u = (u or "").strip()
    if not u:
        return u
    if not u.startswith("http"):
        u = "https://" + u
    p = urllib.parse.urlparse(u)
    return "%s://%s" % (p.scheme, p.netloc)


def _attr(attrs, name):
    m = re.search(r"""\b%s\s*=\s*(["'])(.*?)\1""" % re.escape(name), attrs or "", re.I | re.S)
    return html.unescape(m.group(2)).strip() if m else ""


def is_perusall(*texts):
    return any("perusall" in str(t or "").lower() for t in texts)


class Canvas(HttpClient):
    def __init__(self, base_url, token, reporter=None):
        self.base = normalize_url(base_url)
        self.host = urllib.parse.urlparse(self.base).netloc.lower()
        self.api = self.base + "/api/v1"
        super().__init__({"Authorization": "Bearer " + token.strip()}, {self.host}, reporter)

    def _url(self, path, params=None):
        url = path if path.startswith("http") else self.api + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
        return url

    def get(self, path, params=None):
        return self.get_json(self._url(path, params))

    def get_all(self, path, params=None):
        params = dict(params or {})
        params.setdefault("per_page", 100)
        url = self._url(path, params)
        out = []
        pages = 0
        while url and pages < 500:
            with self._open(url) as r:
                data = json.loads(r.read().decode("utf-8"))
                link = r.headers.get("Link", "") or ""
            if isinstance(data, dict):  # some endpoints wrap lists
                return data
            out.extend(data)
            m = re.search(r'<([^>]+)>;\s*rel="next"', link)
            url = m.group(1) if m else None
            pages += 1
        return out

    def me(self):
        return self.get("/users/self")

    def list_courses(self):
        found = {}
        inc = ["term", "syllabus_body", "total_scores", "teachers"]
        for q in ({"include[]": inc, "state[]": ["available", "completed"]},
                  {"include[]": inc, "enrollment_state": "completed"},
                  {"include[]": inc, "enrollment_state": "active"}):
            try:
                for c in self.get_all("/courses", q):
                    if c.get("id") and c["id"] not in found:
                        found[c["id"]] = c
            except ApiError:
                continue
        courses = list(found.values())
        usable = [c for c in courses if c.get("name") and not c.get("access_restricted_by_date")]
        blocked = [c for c in courses if c.get("access_restricted_by_date")]
        usable.sort(key=lambda c: ((c.get("term") or {}).get("start_at") or "", c.get("name") or ""), reverse=True)
        return usable, blocked


def course_folder_name(c):
    return safe_name(("%s - %s" % (c.get("course_code") or "", c.get("name") or "")).strip(" -"), 60)


def sub_status(sub, a=None):
    """(label, css class) describing where a submission stands."""
    sub = sub or {}
    if sub.get("excused"):
        return "excused", ""
    if sub.get("missing"):
        return "missing", "warn"
    graded = sub.get("score") is not None or sub.get("grade")
    if sub.get("late"):
        return ("graded · late" if graded else "late"), "warn"
    if graded:
        return "graded", "ok"
    if sub.get("submitted_at"):
        return "submitted", "ok"
    types = (a or {}).get("submission_types") or []
    if a is not None and (not types or "none" in types or "not_graded" in types):
        return "", ""
    return "not submitted", ""


def score_text(sub, a):
    sub = sub or {}
    pts = a.get("points_possible")
    if sub.get("score") is not None:
        s = sub["score"]
        s = int(s) if float(s).is_integer() else round(s, 2)
        return "%s / %s" % (s, pts if pts is not None else "-")
    if sub.get("grade"):
        return str(sub["grade"])
    return "– / %s" % pts if pts is not None else ""


class CanvasJob:
    """Shared state for one Canvas export run."""

    def __init__(self, root, cv, reporter, max_file_mb=0.0, skip_files=False):
        self.root = Path(root)
        self.base = self.root / "Canvas"
        self.cv = cv
        self.r = reporter
        self.max_bytes = int(max_file_mb * 1024 * 1024) if max_file_mb else 0
        self.skip_files = skip_files
        self.notes = []
        self.downloaded = 0
        self.skipped_existing = 0

    def note(self, msg):
        self.notes.append(msg)
        self.r.log("      ! " + msg)


class CanvasCourse:
    def __init__(self, job, course, folder_name):
        self.job = job
        self.cv = job.cv
        self.r = job.r
        self.root = job.root
        self.c = course
        self.cid = course["id"]
        self.title = course.get("name") or "Course %s" % self.cid
        self.dir = job.base / folder_name
        self.ctx = CourseCtx(self.root, "Canvas", self.title, self.dir)
        self.files_dir = self.dir / "files"
        self.raw = self.dir / "_raw_data"
        self.file_map = {}      # file id -> Path or None
        self.page_map = {}      # page slug -> Path
        self.assign_map = {}    # assignment id -> Path
        self.disc_map = {}      # topic id -> Path
        self.namers = {}
        self.notes = []
        self.subs = {}          # assignment id -> submission
        self.pager = {}         # Path -> (prev, next)
        self.module_of = {}     # Path -> module name
        self.front_page = None
        self.page_data = {}     # page slug -> page JSON (with body)
        self.videos = {}        # key -> video record, in the order they were found
        self._pending = []      # videos found while building the page being written
        self._media_objects = None

    # ---- utilities -------------------------------------------------------
    def namer(self, folder):
        key = str(folder).lower()
        if key not in self.namers:
            self.namers[key] = Namer()
        return self.namers[key]

    def note(self, msg):
        self.notes.append(msg)
        self.job.note("%s: %s" % (self.title, msg))

    def safe_call(self, label, fn, default=None):
        try:
            return fn()
        except (Cancelled, KeyboardInterrupt):
            raise
        except ApiError as e:
            if e.status in (401, 403, 404):
                self.note("%s not available to students (HTTP %s) - skipped" % (label, e.status))
            else:
                self.note("%s failed (%s)" % (label, e))
        except Exception as e:  # never let one section stop the whole export
            self.note("%s failed (%s: %s)" % (label, type(e).__name__, e))
        return default

    def page(self, path, title, body, kind, active=None, **kw):
        for key in self._pending:
            where = self.videos[key]["where"]
            if (title, path) not in where:
                where.append((title, path))
        self._pending = []
        write_page(self.root, path, title, body, ctx=self.ctx, kind=kind, active=active,
                   pager=self.pager.get(path), **kw)

    # ---- files -----------------------------------------------------------
    def download_file(self, meta, folder):
        fid = meta.get("id")
        if fid in self.file_map:
            return self.file_map[fid]
        name = meta.get("display_name") or meta.get("filename") or "file-%s" % fid
        url = meta.get("url")
        if self.job.skip_files:
            self.file_map[fid] = None
            return None
        if not url or meta.get("locked_for_user"):
            self.note("file '%s' is locked or has no download link - skipped" % name)
            self.file_map[fid] = None
            return None
        size = meta.get("size") or 0
        if self.job.max_bytes and size > self.job.max_bytes:
            self.note("file '%s' (%s) is larger than the size limit - skipped" % (name, human_size(size)))
            self.file_map[fid] = None
            return None
        stem, ext = split_ext(name)
        fname = self.namer(folder).get(safe_name(stem, 70), ("." + safe_name(ext[1:], 10)) if ext else "")
        dest = Path(folder) / fname
        if exists(dest) and (not size or file_size(dest) == size):
            self.job.skipped_existing += 1
            self.file_map[fid] = dest
            return dest
        self.r.log("      downloading %s (%s)" % (name, human_size(size)))
        ok = False
        try:
            ok = self.cv.download(url, dest)
        except ApiError as e:
            self.note("could not download '%s' (%s)" % (name, e.status))
        if ok:
            self.job.downloaded += 1
            self.file_map[fid] = dest
            return dest
        self.file_map[fid] = None
        return None

    def ensure_file(self, fid):
        """Download a file that is linked from a page/assignment but not listed in Files."""
        if not fid:
            return None
        if fid in self.file_map:
            return self.file_map[fid]
        meta = None
        for path in ("/courses/%s/files/%s" % (self.cid, fid), "/files/%s" % fid):
            try:
                meta = self.cv.get(path)
                break
            except ApiError:
                continue
        if not meta:
            self.file_map[fid] = None
            return None
        return self.download_file(meta, self.files_dir / "_linked from pages")

    def export_files(self):
        folders = self.safe_call("File folders", lambda: self.cv.get_all("/courses/%s/folders" % self.cid), []) or []
        fpaths = {}
        for f in folders:
            parts = (f.get("full_name") or "").split("/")[1:]  # drop the "course files" root
            fpaths[f["id"]] = self.files_dir.joinpath(*[safe_name(p, 50) for p in parts]) if parts else self.files_dir
        files = self.safe_call("Files", lambda: self.cv.get_all("/courses/%s/files" % self.cid), []) or []
        write_json(self.raw / "files.json", files)
        if files:
            self.r.log("    files: %d" % len(files))
        for i, meta in enumerate(files):
            self.r.step(0.05 + 0.45 * i / max(1, len(files)), "%s: files %d/%d" % (self.title, i + 1, len(files)))
            self.download_file(meta, fpaths.get(meta.get("folder_id"), self.files_dir))

    # ---- link rewriting ---------------------------------------------------
    def rewrite(self, body, from_dir):
        if not body:
            return ""

        def fix(m):
            prefix, quote, raw = m.group(1), m.group(2), m.group(3)
            new = self.rewrite_url(raw, from_dir)
            return m.group(0) if new is None else "%s%s%s%s" % (prefix, quote, esc(new), quote)

        return self.videoize(ATTR_RE.sub(fix, body), from_dir)

    def rewrite_url(self, raw, from_dir):
        u = html.unescape(raw.strip())
        if not u or u.startswith("#"):
            return None
        p = urllib.parse.urlparse(u)
        if p.scheme and p.scheme not in ("http", "https"):
            return None
        if p.netloc and p.netloc.lower() != self.cv.host:
            return None
        path = p.path
        m = re.search(r"/files/(\d+)", path)
        if m:
            local = self.ensure_file(int(m.group(1)))
            if local:
                return rel_link(local, from_dir)
        m = re.match(r"(?:/api/v1)?/courses/(\d+)/pages/([^/?#]+)", path)
        if m and int(m.group(1)) == self.cid:
            t = self.page_map.get(urllib.parse.unquote(m.group(2)))
            if t:
                return rel_link(t, from_dir)
        m = re.match(r"/courses/(\d+)/assignments/(\d+)", path)
        if m and int(m.group(1)) == self.cid:
            t = self.assign_map.get(int(m.group(2)))
            if t:
                return rel_link(t, from_dir)
        m = re.match(r"/courses/(\d+)/discussion_topics/(\d+)", path)
        if m and int(m.group(1)) == self.cid:
            t = self.disc_map.get(int(m.group(2)))
            if t:
                return rel_link(t, from_dir)
        m = re.match(r"/courses/(\d+)/(modules|syllabus|grades|announcements)/?$", path)
        if m and int(m.group(1)) == self.cid:
            target = {"modules": "modules.html", "syllabus": "syllabus.html", "grades": "grades.html",
                      "announcements": "announcements.html"}[m.group(2)]
            return rel_link(self.dir / target, from_dir)
        if not p.netloc and u.startswith("/"):
            return self.cv.base + u  # keep it meaningful: point back at Canvas
        return None

    def attachment_links(self, atts, folder, from_dir):
        out = []
        for att in atts or []:
            if not isinstance(att, dict):
                continue
            local = self.download_file(att, folder)
            name = att.get("display_name") or att.get("filename") or "attachment"
            if local:
                out.append('<li>📎 <a href="%s">%s</a></li>' % (rel_link(local, from_dir), esc(name)))
            else:
                out.append('<li>📎 %s <span class="tag">not downloaded</span></li>' % esc(name))
        return '<ul style="list-style:none;padding-left:0">' + "".join(out) + "</ul>" if out else ""

    # ---- videos -------------------------------------------------------------
    # Every video found in the course is recorded in self.videos and shown where it was (as a player or a
    # click-to-play card) and again on the course's Videos page. Only videos the course content points to are
    # downloaded; YouTube/Vimeo/... stay online and are shown as cards with a saved thumbnail.
    def videoize(self, body, from_dir):
        if not body or not (VIDEO_HINT.search(body) or "<a" in body):
            return body
        body = ANCHOR_RE.sub(lambda m: self._video_anchor(m, from_dir), body)
        return IFRAME_RE.sub(lambda m: self._video_iframe(m, from_dir), body)

    def _video_anchor(self, m, from_dir):
        attrs, inner = m.group(1), m.group(2)
        href, cls, ident = _attr(attrs, "href"), _attr(attrs, "class"), _attr(attrs, "id")
        mid = None
        if "instructure_inline_media_comment" in cls or "media_comment_" in ident or "/media_objects/" in href:
            found = MEDIA_ID_RE.search(ident) or MEDIA_ID_RE.search(href)
            mid = found.group(1) if found else None
        if mid:
            return self.video_block(self.media_object_record(mid, strip_tags(inner)), from_dir)
        p = urllib.parse.urlparse(href)
        if href and not p.scheme and not p.netloc and not href.startswith(("#", "/")):
            target = Path(os.path.normpath(os.path.join(str(from_dir), urllib.parse.unquote(p.path))))
            if target.suffix.lower() in MEDIA_EXT and exists(target):
                rec = self.local_record(target, strip_tags(inner) or target.stem)
                return m.group(0) + self.video_block(rec, from_dir)
            return m.group(0)
        info = media.embed_info(href)
        if info:
            rec = self.embed_record(info, strip_tags(inner))
            self._pending.append(rec["key"])
            return m.group(0) + ' <a class="tag ok" href="%s#%s">▶ play</a>' % (
                rel_link(self.dir / "videos.html", from_dir), esc(rec["key"]))
        return m.group(0)

    def _video_iframe(self, m, from_dir):
        attrs = m.group(1)
        src, title = _attr(attrs, "src"), _attr(attrs, "title")
        p = urllib.parse.urlparse(src)
        if p.netloc.lower() == self.cv.host or (not p.netloc and src.startswith("/")):
            att = re.search(r"/media_attachments_iframe/(\d+)", p.path)
            if att:
                return self.video_block(self.canvas_file_record(int(att.group(1)), title), from_dir)
            found = MEDIA_ID_RE.search(_attr(attrs, "data-media-id")) or MEDIA_ID_RE.search(src)
            if "media_objects_iframe" in p.path and found:
                return self.video_block(self.media_object_record(found.group(1), title), from_dir)
            return m.group(0)
        info = media.embed_info(src) or media.generic_embed(src)
        if not info:
            return m.group(0)
        return self.video_block(self.embed_record(info, title), from_dir)

    def video_block(self, rec, from_dir, anchor=False):
        """The HTML for one video, as shown inside a page."""
        if not anchor:
            self._pending.append(rec["key"])
        if rec["kind"] == "embed":
            thumb = rel_link(rec["thumb"], from_dir) if rec.get("thumb") else None
            return media.card_html(rec["info"], rec["title"], thumb)
        if rec["kind"] == "file":
            cues = rec.get("cues")
            if cues is None:
                cues = rec["cues"] = self.sidecar_cues(rec["local"])
            return media.player_html(rel_link(rec["local"], from_dir), cues, rec["media"])
        why = rec.get("why") or "it could not be downloaded"
        link = (' <a href="%s" target="_blank" rel="noopener">Open on Canvas ↗</a>' % esc(rec["online"])) \
            if rec.get("online") else ""
        return '<div class="box">🎬 <b>%s</b> — this Canvas video was not saved (%s).%s</div>' % (
            esc(rec["title"]), esc(why), link)

    def embed_record(self, info, title=""):
        key = info["key"]
        rec = self.videos.get(key)
        if rec:
            return rec
        meta = {}
        url = media.oembed_url(info)
        if url:
            try:
                meta = self.cv.get_json(url) or {}
            except (Cancelled, KeyboardInterrupt):
                raise
            except Exception:  # private, removed, or no internet: the card still works without it
                meta = {}
        name = media.PROVIDER_NAMES.get(info["provider"], "Video")
        if re.search(r"(?i)^(\w+ )?(embedded )?video( player)?$", (title or "").strip()):
            title = ""  # "YouTube video player" and the like say nothing
        rec = {"key": key, "kind": "embed", "info": info, "where": [], "thumb": None,
               "title": meta.get("title") or (title or "").strip() or "%s video" % name,
               "author": meta.get("author_name") or ""}
        thumb = meta.get("thumbnail_url") or info.get("thumb")
        if thumb and not self.job.skip_files:
            dest = self.dir / "media" / ("%s.jpg" % safe_name(key, 80))
            try:
                if (exists(dest) and file_size(dest) > 0) or self.cv.download(thumb, dest):
                    rec["thumb"] = dest
            except (Cancelled, KeyboardInterrupt):
                raise
            except Exception:
                pass
        self.videos[key] = rec
        return rec

    def local_record(self, path, title):
        key = "file-" + re.sub(r"[^\w-]+", "-", posix_rel(path, self.dir)).strip("-")[-80:]
        if key not in self.videos:
            self.videos[key] = {"key": key, "kind": "file", "local": path, "title": title or path.stem, "where": [],
                                "media": "audio" if path.suffix.lower() in media.AUDIO_EXT else "video"}
        return self.videos[key]

    def missing_record(self, key, title, why, online=None):
        if key not in self.videos:
            if not self.job.skip_files:
                self.note("video '%s' not saved (%s)" % (title or "Canvas video", why))
            self.videos[key] = {"key": key, "kind": "missing", "title": title or "Canvas video", "why": why,
                                "online": online, "where": []}
        return self.videos[key]

    def canvas_file_record(self, fid, title=""):
        local = self.ensure_file(fid)
        if local and local.suffix.lower() in MEDIA_EXT:
            rec = self.local_record(local, title or local.stem)
            if rec.get("cues") is None:
                rec["cues"] = self.sidecar_cues(local) or self.canvas_captions(
                    "/media_attachments/%s/media_tracks" % fid, local)
            return rec
        why = "file downloads were turned off" if self.job.skip_files else "it is locked, too large or was removed"
        return self.missing_record("canvasfile-%s" % fid, title, why,
                                   "%s/courses/%s/files/%s" % (self.cv.base, self.cid, fid))

    def media_object(self, mid):
        if self._media_objects is None:
            self._media_objects = {}
            try:
                for mo in self.cv.get_all("/courses/%s/media_objects" % self.cid):
                    if isinstance(mo, dict) and mo.get("media_id"):
                        self._media_objects[mo["media_id"]] = mo
            except (Cancelled, KeyboardInterrupt):
                raise
            except Exception:
                pass
        mo = self._media_objects.get(mid)
        if mo is None:
            try:
                mo = self.cv.get("/media_objects/%s" % mid)
            except (Cancelled, KeyboardInterrupt):
                raise
            except Exception:
                mo = None
            self._media_objects[mid] = mo if isinstance(mo, dict) else {}
        return self._media_objects[mid]

    def media_object_record(self, mid, title=""):
        key = "canvas-" + mid
        if key in self.videos:
            return self.videos[key]
        mo = self.media_object(mid)
        title = (mo.get("user_entered_title") or mo.get("title") or title or "Canvas video").strip()
        online = "%s/media_objects/%s" % (self.cv.base, mid)
        if self.job.skip_files:
            return self.missing_record(key, title, "file downloads were turned off", online)
        sources = []
        for s in mo.get("media_sources") or []:
            kind = ((s.get("content_type") or "") + " " + (s.get("fileExt") or "")).lower()
            if s.get("url") and any(k in kind for k in ("video", "audio", "mp4", "mp3", "webm", "m4a")):
                try:
                    h = int(s.get("height") or 0)
                except ValueError:
                    h = 0
                sources.append((h, "mp4" in kind, s))
        if not sources:
            return self.missing_record(key, title, "Canvas did not share a download link for it", online)
        sources.sort(key=lambda x: (x[0], x[1]))  # up to 720p (smaller files), MP4 first: it plays everywhere
        fitting = [x for x in sources if x[0] <= 720] or sources[:1]
        src = fitting[-1][2]
        is_audio = (mo.get("media_type") or "").startswith("audio") or "audio" in (src.get("content_type") or "")
        ext = "." + (src.get("fileExt") or ("mp3" if is_audio else "mp4")).strip(".").lower()[:5]
        dest = self.files_dir / "_videos" / ("%s [%s]%s" % (safe_name(title, 60), mid[2:12], ext))
        if exists(dest) and file_size(dest) > 0:
            self.job.skipped_existing += 1
        else:
            self.r.log("      downloading video %s" % title)
            ok = False
            try:
                ok = self.cv.download(src["url"], dest)
            except ApiError as e:
                self.note("could not download video '%s' (%s)" % (title, e.status))
            if not ok:
                return self.missing_record(key, title, "the download failed", online)
            self.job.downloaded += 1
        rec = {"key": key, "kind": "file", "local": dest, "title": title, "where": [],
               "media": "audio" if is_audio else "video"}
        rec["cues"] = self.sidecar_cues(dest) or self.canvas_captions("/media_objects/%s/media_tracks" % mid, dest)
        self.videos[key] = rec
        return rec

    def canvas_captions(self, api_path, video_path):
        """Captions Canvas keeps for a video; saved next to it as .vtt. Returns cues ([] if there are none)."""
        try:
            tracks = self.cv.get(api_path, {"include[]": "webvtt_content"})
        except (Cancelled, KeyboardInterrupt):
            raise
        except Exception:
            return []
        if not isinstance(tracks, list):
            return []
        tracks = [t for t in tracks if isinstance(t, dict) and (t.get("webvtt_content") or t.get("content"))]
        if not tracks:
            return []
        tracks.sort(key=lambda t: (not str(t.get("locale") or "").startswith("en"), t.get("kind") != "subtitles"))
        text = tracks[0].get("webvtt_content") or tracks[0].get("content")
        cues = media.parse_vtt(text)
        if cues:
            write_text(video_path.with_name("%s.%s.vtt" % (video_path.stem, tracks[0].get("locale") or "captions")),
                       text)
        return cues

    def sidecar_cues(self, path):
        """Subtitles saved next to a video with the same name (lecture.vtt / lecture.en.srt)."""
        try:
            for sib in sorted(path.parent.iterdir()):
                if sib.suffix.lower() in (".vtt", ".srt") and sib.name.lower().startswith(path.stem.lower()):
                    cues = media.parse_vtt(sib.read_text(encoding="utf-8", errors="replace"))
                    if cues:
                        return cues
        except OSError:
            pass
        return []

    def video_count(self):
        for p in sorted({p for p in self.file_map.values() if p and p.suffix.lower() in MEDIA_EXT}, key=str):
            if not any(r.get("local") == p for r in self.videos.values()):
                self.local_record(p, p.stem)["where"].append(("Files", self.dir / "files.html"))
        return len(self.videos)

    # ---- collect ----------------------------------------------------------
    def collect(self):
        cid = self.cid
        self.modules = self.safe_call(
            "Modules", lambda: self.cv.get_all("/courses/%s/modules" % cid,
                                               {"include[]": ["items", "content_details"]}), []) or []
        if isinstance(self.modules, dict):
            self.modules = []
        for mod in self.modules:
            if mod.get("items") is None:
                mod["items"] = self.safe_call(
                    "items of module '%s'" % mod.get("name"),
                    lambda mid=mod["id"]: self.cv.get_all("/courses/%s/modules/%s/items" % (cid, mid),
                                                          {"include[]": ["content_details"]}), []) or []
        write_json(self.raw / "modules.json", self.modules)
        self.r.step(0.55, "%s: reading pages and assignments" % self.title)

        pages = self.safe_call("Pages", lambda: self.cv.get_all("/courses/%s/pages" % cid), []) or []
        if isinstance(pages, dict):
            pages = []
        slugs = [p.get("url") for p in pages if p.get("url")]
        titles = {p.get("url"): p.get("title") for p in pages}
        for mod in self.modules:
            for it in mod.get("items", []):
                if it.get("type") == "Page" and it.get("page_url"):
                    if it["page_url"] not in slugs:
                        slugs.append(it["page_url"])
                    titles.setdefault(it["page_url"], it.get("title"))
        self.page_slugs = slugs
        self.page_titles = titles
        pdir = self.dir / "pages"
        for s in slugs:
            self.page_map[s] = pdir / self.namer(pdir).get(safe_name(titles.get(s) or s), ".html")
        for i, slug in enumerate(slugs):
            self.r.step(0.55 + 0.05 * i / max(1, len(slugs)), "%s: pages %d/%d" % (self.title, i + 1, len(slugs)))
            data = self.safe_call("page '%s'" % slug,
                                  lambda s=slug: self.cv.get("/courses/%s/pages/%s" % (cid, urllib.parse.quote(s))))
            if data:
                self.page_data[slug] = data

        self.assignments = self.safe_call(
            "Assignments", lambda: self.cv.get_all("/courses/%s/assignments" % cid,
                                                   {"include[]": ["submission"], "order_by": "due_at"}), []) or []
        if isinstance(self.assignments, dict):
            self.assignments = []
        self.groups = self.safe_call(
            "Assignment groups", lambda: self.cv.get_all("/courses/%s/assignment_groups" % cid), []) or []
        if isinstance(self.groups, dict):
            self.groups = []
        adir = self.dir / "assignments"
        for a in self.assignments:
            self.assign_map[a["id"]] = adir / self.namer(adir).get(safe_name(a.get("name")), ".html")

        self.discussions = self.safe_call(
            "Discussions", lambda: self.cv.get_all("/courses/%s/discussion_topics" % cid), []) or []
        if isinstance(self.discussions, dict):
            self.discussions = []
        ddir = self.dir / "discussions"
        for d in self.discussions:
            self.disc_map[d["id"]] = ddir / self.namer(ddir).get(safe_name(d.get("title")), ".html")

        self.announcements = self.safe_call(
            "Announcements", lambda: self.cv.get_all("/courses/%s/discussion_topics" % cid,
                                                     {"only_announcements": "true"}), []) or []
        if isinstance(self.announcements, dict):
            self.announcements = []
        self.quizzes = self.safe_call("Quizzes", lambda: self.cv.get_all("/courses/%s/quizzes" % cid), []) or []
        if isinstance(self.quizzes, dict):
            self.quizzes = []
        try:  # many courses simply have no front page (404): that is not a problem worth reporting
            fp = self.cv.get("/courses/%s/front_page" % cid)
        except ApiError:
            fp = None
        self.front_page = fp if fp and fp.get("body") else None

        for name, data in (("assignments", self.assignments), ("assignment_groups", self.groups),
                           ("discussions", self.discussions), ("announcements", self.announcements),
                           ("quizzes", self.quizzes), ("pages", pages)):
            write_json(self.raw / (name + ".json"), data)

        # Previous / next links follow the module order, like Canvas does.
        seq, seen = [], set()
        for mod in self.modules:
            for it in mod.get("items", []):
                t = it.get("type")
                target = None
                if t == "Page":
                    target = self.page_map.get(it.get("page_url"))
                elif t == "Assignment":
                    target = self.assign_map.get(it.get("content_id"))
                elif t == "Discussion":
                    target = self.disc_map.get(it.get("content_id"))
                if target and target not in seen:
                    seen.add(target)
                    seq.append((it.get("title") or target.stem, target))
                    self.module_of[target] = mod.get("name")
        for i, (_, target) in enumerate(seq):
            self.pager[target] = (seq[i - 1] if i > 0 else None, seq[i + 1] if i + 1 < len(seq) else None)

    def build_nav(self):
        d, nav = self.dir, self.ctx.add_nav
        nav("home", "Home", d / "index.html")
        if self.announcements:
            nav("announcements", "Announcements", d / "announcements.html")
        if self.c.get("syllabus_body"):
            nav("syllabus", "Syllabus", d / "syllabus.html")
        if self.modules:
            nav("modules", "Modules", d / "modules.html")
        if self.assignments:
            nav("assignments", "Assignments", d / "assignments.html")
        if self.discussions:
            nav("discussions", "Discussions", d / "discussions.html")
        if self.assignments:
            nav("grades", "Grades", d / "grades.html")
        if self.page_slugs:
            nav("pages", "Pages", d / "pages.html")
        if any(self.file_map.values()) or not self.job.skip_files:
            nav("files", "Files", d / "files.html")
        if self.quizzes:
            nav("quizzes", "Quizzes", d / "quizzes.html")
        if self.might_have_videos():
            nav("videos", "Videos", d / "videos.html")

    def might_have_videos(self):
        if any(p and p.suffix.lower() in MEDIA_EXT for p in self.file_map.values()):
            return True
        texts = [self.c.get("syllabus_body"), (self.front_page or {}).get("body")]
        texts += [p.get("body") for p in self.page_data.values()]
        texts += [a.get("description") for a in self.assignments]
        texts += [d.get("message") for d in self.discussions + self.announcements]
        texts += [q.get("description") for q in self.quizzes]
        texts += [it.get("external_url") for m in self.modules for it in m.get("items", [])]
        return any(t and VIDEO_HINT.search(t) for t in texts)

    def module_sub(self, path, extra=""):
        mod = self.module_of.get(path)
        parts = []
        if mod:
            parts.append('Module: <a href="%s">%s</a>' % (rel_link(self.dir / "modules.html", path.parent), esc(mod)))
        if extra:
            parts.append(extra)
        return " · ".join(parts)

    # ---- render sections ----------------------------------------------------
    def render_syllabus(self):
        body = self.c.get("syllabus_body")
        if not body:
            return
        path = self.dir / "syllabus.html"
        self.page(path, "Syllabus", '<div class="content">%s</div>' % self.rewrite(body, path.parent),
                  "Syllabus", "syllabus")

    def render_pages(self):
        done = 0
        for i, slug in enumerate(self.page_slugs):
            self.r.step(0.6 + 0.08 * i / max(1, len(self.page_slugs)))
            page = self.page_data.get(slug)
            path = self.page_map[slug]
            if not page:
                continue
            if page.get("locked_for_user") and not page.get("body"):
                body = '<p class="warn">This page was locked: %s</p>' % esc(page.get("lock_explanation", ""))
            else:
                body = '<div class="content">%s</div>' % self.rewrite(page.get("body") or "", path.parent)
            self.page(path, page.get("title") or slug, body, "Page", "modules" if path in self.module_of else "pages",
                      subtitle=self.module_sub(path, "Last updated " + esc(fmt_date(page.get("updated_at"), False))))
            done += 1
        path = self.dir / "pages.html"
        rows = "".join(item_row("📄", link_or_text(self.page_titles.get(s) or s, self.page_map[s], self.dir))
                       for s in sorted(self.page_slugs, key=lambda s: (self.page_titles.get(s) or s).lower())
                       if exists(self.page_map[s]))
        if self.page_slugs:
            self.page(path, "Pages", '<ul class="items">%s</ul>' % rows, "Pages", "pages", index=False)

    def rubric_html(self, assignment, assessment):
        rubric = assignment.get("rubric")
        if not rubric:
            return ""
        assessment = assessment or {}
        rows = []
        for crit in rubric:
            mine = assessment.get(crit.get("id"), {}) or {}
            ratings = "<br>".join(
                "%s (%s pts)" % (esc(r.get("description")), esc(r.get("points"))) for r in crit.get("ratings", []))
            rows.append(
                "<tr><td><b>%s</b><br><span class='meta'>%s</span></td><td>%s</td><td class='num'>%s / %s</td>"
                "<td>%s</td></tr>" % (esc(crit.get("description")), esc(crit.get("long_description") or ""), ratings,
                                      esc(mine.get("points", "–")), esc(crit.get("points")), esc(mine.get("comments") or "")))
        return ("<h2>Rubric</h2><table class='grid'><tr><th>Criterion</th><th>Ratings</th>"
                "<th class='num'>My score</th><th>Feedback</th></tr>" + "".join(rows) + "</table>")

    def render_assignments(self):
        subs_raw = []
        n = len(self.assignments)
        for i, a in enumerate(self.assignments):
            self.r.step(0.68 + 0.14 * i / max(1, n), "%s: assignments %d/%d" % (self.title, i + 1, n))
            path = self.assign_map[a["id"]]
            here = path.parent
            sub = self.safe_call(
                "my submission for '%s'" % a.get("name"),
                lambda aid=a["id"]: self.cv.get(
                    "/courses/%s/assignments/%s/submissions/self" % (self.cid, aid),
                    {"include[]": ["submission_comments", "rubric_assessment"]})) or a.get("submission") or {}
            self.subs[a["id"]] = sub
            subs_raw.append(sub)
            att_dir = here / (path.stem[:40] + " - my files")
            status, cls = sub_status(sub, a)
            facts = [
                "<b>Due</b> %s" % esc(fmt_date(a.get("due_at")) or "no due date"),
                "<b>Points</b> %s" % esc(a.get("points_possible")),
                "<b>Submitting</b> %s" % esc(", ".join(t.replace("_", " ") for t in (a.get("submission_types") or []))),
            ]
            if status:
                facts.append('<span class="tag %s">%s</span>' % (cls, esc(status)))
            parts = ['<div class="stats">%s</div>' % "".join("<span>%s</span>" % f for f in facts),
                     "<h2>Instructions</h2>",
                     '<div class="content">%s</div>' % self.rewrite(a.get("description") or "<p><i>No description.</i></p>", here)]

            mine = []
            if sub.get("submitted_at"):
                mine.append("<p><b>Submitted:</b> %s%s</p>" % (esc(fmt_date(sub.get("submitted_at"))),
                                                               " <span class='tag warn'>late</span>" if sub.get("late") else ""))
            if sub.get("score") is not None or sub.get("grade"):
                mine.append("<p><b>Grade:</b> %s (%s)</p>" % (esc(sub.get("grade")), esc(score_text(sub, a))))
            if sub.get("body"):
                mine.append('<h3>My text submission</h3><div class="content">%s</div>' % self.rewrite(sub["body"], here))
            if sub.get("url"):
                mine.append('<p><b>Submitted link:</b> <a href="%s">%s</a></p>' % (esc(sub["url"]), esc(sub["url"])))
            if sub.get("attachments"):
                mine.append("<h3>My submitted files</h3>" + self.attachment_links(sub["attachments"], att_dir, here))
            if mine:
                parts.append("<h2>My submission</h2><div class='box'>" + "".join(mine) + "</div>")

            parts.append(self.rubric_html(a, sub.get("rubric_assessment")))

            comments = sub.get("submission_comments") or []
            if comments:
                cm = []
                for c in comments:
                    cm.append(
                        '<div class="entry"><div class="meta"><b>%s</b> · %s</div><div>%s</div>%s</div>'
                        % (esc(c.get("author_name")), esc(fmt_date(c.get("created_at"))),
                           esc(c.get("comment")).replace("\n", "<br>"),
                           self.attachment_links(c.get("attachments"), att_dir, here)))
                parts.append("<h2>Feedback &amp; comments</h2>" + "".join(cm))
            if is_perusall((a.get("external_tool_tag_attributes") or {}).get("url"), a.get("name")):
                parts.append('<p class="box">📖 This is a <b>Perusall reading</b>. See the Perusall section of '
                             'your archive for notes you saved about it.</p>')
            parts.append('<p class="meta">Online: <a href="%s">%s</a></p>' % (esc(a.get("html_url")), esc(a.get("html_url"))))
            self.page(path, a.get("name") or "Assignment", "".join(parts), "Assignment",
                      "modules" if path in self.module_of else "assignments", subtitle=self.module_sub(path))
        write_json(self.raw / "my_submissions.json", subs_raw)

    def grouped_assignments(self):
        groups = sorted(self.groups, key=lambda g: g.get("position") or 0)
        by_group = {}
        for a in self.assignments:
            by_group.setdefault(a.get("assignment_group_id"), []).append(a)
        out = [(g, by_group.pop(g.get("id"), [])) for g in groups]
        leftovers = [a for lst in by_group.values() for a in lst]
        if leftovers:
            out.append(({"name": "Other"}, leftovers))
        return [(g, sorted(lst, key=lambda a: (a.get("due_at") or "9999", a.get("name") or ""))) for g, lst in out if lst]

    def render_assignment_index(self):
        if not self.assignments:
            return
        path = self.dir / "assignments.html"
        parts = []
        for g, lst in self.grouped_assignments():
            weight = g.get("group_weight")
            head = esc(g.get("name"))
            if weight:
                head += ' <span class="tag">%s%% of total</span>' % esc(weight)
            rows = []
            for a in lst:
                sub = self.subs.get(a["id"], {})
                status, cls = sub_status(sub, a)
                tags = ('<span class="tag %s">%s</span>' % (cls, esc(status))) if status else ""
                meta = "Due %s · %s" % (fmt_date(a.get("due_at"), False) or "–", score_text(sub, a))
                rows.append(item_row("📝", link_or_text(a.get("name"), self.assign_map[a["id"]], self.dir), tags, esc(meta)))
            parts.append('<details class="mod" open><summary>%s</summary><ul class="items">%s</ul></details>'
                         % (head, "".join(rows)))
        self.page(path, "Assignments", "".join(parts), "Assignments", "assignments", index=False)

    def render_entries(self, entries, people, here, att_dir):
        out = []
        for e in entries or []:
            if e.get("deleted"):
                continue
            who = people.get(e.get("user_id"), {}).get("display_name") or e.get("user_name") or "Unknown"
            atts = e.get("attachments") or ([e["attachment"]] if e.get("attachment") else [])
            out.append(
                '<div class="entry"><div class="meta"><b>%s</b> · %s</div><div class="content">%s</div>%s%s</div>'
                % (esc(who), esc(fmt_date(e.get("created_at"))), self.rewrite(e.get("message") or "", here),
                   self.attachment_links(atts, att_dir, here), self.render_entries(e.get("replies"), people, here, att_dir)))
        return "".join(out)

    def render_discussions(self):
        n = len(self.discussions)
        for i, d in enumerate(self.discussions):
            self.r.step(0.82 + 0.1 * i / max(1, n), "%s: discussions %d/%d" % (self.title, i + 1, n))
            path = self.disc_map[d["id"]]
            here = path.parent
            att_dir = here / (path.stem[:40] + " - attachments")
            author = (d.get("author") or {}).get("display_name") or d.get("user_name") or ""
            parts = ['<div class="content box">%s</div>' % self.rewrite(d.get("message") or "", here)]
            if d.get("attachments"):
                parts.append(self.attachment_links(d["attachments"], att_dir, here))
            view = self.safe_call("replies of discussion '%s'" % d.get("title"),
                                  lambda tid=d["id"]: self.cv.get("/courses/%s/discussion_topics/%s/view" % (self.cid, tid)))
            count = 0
            if view:
                write_json(self.raw / "discussion_threads" / ("%s.json" % d["id"]), view)
                people = {p.get("id"): p for p in view.get("participants", [])}
                replies = self.render_entries(view.get("view"), people, here, att_dir)
                count = replies.count('class="entry"')
                parts.append("<h2>Replies (%d)</h2>" % count + (replies or "<p class='meta'>No replies.</p>"))
            d["_reply_count"] = count
            sub = self.module_sub(path, "Posted by %s · %s" % (esc(author), esc(fmt_date(d.get("posted_at"), False))))
            self.page(path, d.get("title") or "Discussion", "".join(parts), "Discussion",
                      "modules" if path in self.module_of else "discussions", subtitle=sub)
        if self.discussions:
            path = self.dir / "discussions.html"
            rows = "".join(item_row("💬", link_or_text(d.get("title"), self.disc_map[d["id"]], self.dir), "",
                                    esc("%s replies · %s" % (d.get("_reply_count", 0), fmt_date(d.get("posted_at"), False))))
                           for d in self.discussions)
            self.page(path, "Discussions", '<ul class="items">%s</ul>' % rows, "Discussions", "discussions", index=False)

    def render_announcements(self):
        if not self.announcements:
            return
        path = self.dir / "announcements.html"
        here = path.parent
        att_dir = self.dir / "announcement attachments"
        parts = []
        for an in self.announcements:
            parts.append(
                '<h2 id="a%s">%s</h2><p class="meta">%s · %s</p><div class="content">%s</div>%s'
                % (esc(an.get("id")), esc(an.get("title")), esc(fmt_date(an.get("posted_at"))),
                   esc((an.get("author") or {}).get("display_name") or an.get("user_name") or ""),
                   self.rewrite(an.get("message") or "", here), self.attachment_links(an.get("attachments"), att_dir, here)))
        self.page(path, "Announcements", "".join(parts), "Announcements", "announcements")

    def render_quizzes(self):
        if not self.quizzes:
            return
        path = self.dir / "quizzes.html"
        parts = []
        for q in self.quizzes:
            parts.append(
                '<h2>%s</h2><p class="meta">Due %s · %s questions · %s pts · <a href="%s">open online</a></p>'
                '<div class="content">%s</div>'
                % (esc(q.get("title")), esc(fmt_date(q.get("due_at")) or "–"), esc(q.get("question_count")),
                   esc(q.get("points_possible")), esc(q.get("html_url")), self.rewrite(q.get("description") or "", path.parent)))
        self.page(path, "Quizzes",
                  "<p class='box'>Canvas does not let students export quiz questions, so only the descriptions are "
                  "saved here. Your quiz scores are on the Grades page.</p>" + "".join(parts), "Quizzes", "quizzes")

    def render_modules(self):
        if not self.modules:
            return
        path = self.dir / "modules.html"
        here = path.parent
        parts = []
        for mod in self.modules:
            items = []
            for it in mod.get("items", []):
                t = it.get("type")
                title = esc(it.get("title"))
                pad = ' style="padding-left:%.1frem"' % (0.3 + 1.4 * int(it.get("indent") or 0))
                if t == "SubHeader":
                    items.append('<li class="head"%s>%s</li>' % (pad, title))
                    continue
                link, tags, meta = None, "", ""
                if t == "Page":
                    target = self.page_map.get(it.get("page_url"))
                    link = rel_link(target, here) if target and exists(target) else None
                elif t == "Assignment":
                    target = self.assign_map.get(it.get("content_id"))
                    link = rel_link(target, here) if target else None
                    a = next((x for x in self.assignments if x["id"] == it.get("content_id")), None)
                    if a:
                        status, cls = sub_status(self.subs.get(a["id"]), a)
                        meta = "Due %s · %s" % (fmt_date(a.get("due_at"), False) or "–", score_text(self.subs.get(a["id"]), a))
                        if status:
                            tags += '<span class="tag %s">%s</span>' % (cls, esc(status))
                elif t == "Discussion":
                    target = self.disc_map.get(it.get("content_id"))
                    link = rel_link(target, here) if target else None
                elif t == "File":
                    target = self.ensure_file(it.get("content_id"))
                    link = rel_link(target, here) if target else None
                elif t == "ExternalUrl":
                    link = it.get("external_url")
                    info = media.embed_info(link)
                    if info:
                        rec = self.embed_record(info, it.get("title"))
                        rec["where"].append(("Modules: " + (mod.get("name") or ""), path))
                        tags += ' <a class="tag ok" href="videos.html#%s">▶ play</a>' % esc(rec["key"])
                label = {"ExternalTool": "external tool", "ExternalUrl": "web link"}.get(t, (t or "").lower())
                if is_perusall(it.get("title"), it.get("external_url"), it.get("html_url"),
                               (it.get("content_details") or {}).get("url")):
                    label = "Perusall reading"
                tags = '<span class="tag">%s</span>' % esc(label) + tags
                if not link and t in ("ExternalTool", "Quiz"):
                    link = it.get("html_url")
                    tags += " <span class='meta'>(online only)</span>"
                inner = '<a href="%s">%s</a>' % (esc(link), title) if link else title
                items.append('<li%s><span class="ic">%s</span><span class="grow">%s%s</span>%s</li>'
                             % (pad, ICONS.get(t, "•"), inner, tags, ('<span class="meta">%s</span>' % esc(meta)) if meta else ""))
            parts.append('<details class="mod" open id="m%s"><summary>%s</summary><ul class="items">%s</ul></details>'
                         % (esc(mod.get("id")), esc(mod.get("name")), "".join(items) or '<li class="meta">(empty)</li>'))
        tools = ("<p class='meta'><a href='#' onclick=\"document.querySelectorAll('details.mod').forEach(d=>d.open=false);"
                 "return false\">Collapse all</a> · <a href='#' onclick=\"document.querySelectorAll('details.mod')"
                 ".forEach(d=>d.open=true);return false\">Expand all</a></p>")
        self.page(path, "Modules", tools + "".join(parts), "Modules", "modules")

    def total_grade(self, enrollment):
        if not enrollment:
            return "", None
        score = enrollment.get("computed_final_score", enrollment.get("computed_current_score"))
        grade = enrollment.get("computed_final_grade") or enrollment.get("computed_current_grade") or ""
        text = ("%s %s" % (grade, "" if score is None else "(%s%%)" % score)).strip()
        return text, score

    def render_grades(self, enrollment):
        if not self.assignments:
            return
        path = self.dir / "grades.html"
        here = path.parent
        text, _ = self.total_grade(enrollment)
        top = "<div class='box'><b>Course total:</b> %s</div>" % esc(text) if text else ""
        parts = [top]
        for g, lst in self.grouped_assignments():
            got = sum(float(self.subs.get(a["id"], {}).get("score") or 0) for a in lst
                      if self.subs.get(a["id"], {}).get("score") is not None)
            out_of = sum(float(a.get("points_possible") or 0) for a in lst
                         if self.subs.get(a["id"], {}).get("score") is not None)
            pct = " · %.1f%%" % (100 * got / out_of) if out_of else ""
            weight = " · weight %s%%" % g.get("group_weight") if g.get("group_weight") else ""
            rows = []
            for a in lst:
                sub = self.subs.get(a["id"], {})
                status, cls = sub_status(sub, a)
                rows.append("<tr><td>%s</td><td>%s</td><td><span class='tag %s'>%s</span></td><td class='num'>%s</td></tr>"
                            % (link_or_text(a.get("name"), self.assign_map[a["id"]], here),
                               esc(fmt_date(a.get("due_at"), False)), cls, esc(status), esc(score_text(sub, a))))
            parts.append("<h2>%s<span class='meta' style='font-weight:400'>%s%s</span></h2>"
                         "<table class='grid'><tr><th>Assignment</th><th>Due</th><th>Status</th><th class='num'>Score</th></tr>"
                         "%s</table>" % (esc(g.get("name")), esc(pct), esc(weight), "".join(rows)))
        self.page(path, "Grades", "".join(parts), "Grades", "grades")

    def render_files_index(self):
        saved = sorted({p for p in self.file_map.values() if p}, key=lambda p: str(p).lower())
        path = self.dir / "files.html"
        if not saved:
            if self.job.skip_files:
                return
            self.page(path, "Files", "<p class='meta'>No course files were available to students.</p>", "Files",
                      "files", index=False)
            return
        by_folder = {}
        for p in saved:
            if exists(p):
                by_folder.setdefault(os.path.relpath(str(p.parent), str(self.files_dir)), []).append(p)
        parts = ["<p class='meta'>%d files saved. They are also in the <code>files</code> folder next to this page.</p>"
                 % len(saved)]
        for folder in sorted(by_folder, key=lambda f: (f != ".", f.lower())):
            label = "Course files" if folder == "." else folder.replace(os.sep, " / ")
            rows = "".join(item_row("📎", link_or_text(p.name, p, self.dir), "", esc(human_size(file_size(p))))
                           for p in by_folder[folder])
            parts.append('<details class="mod" open><summary>%s <span class="meta">(%d)</span></summary>'
                         '<ul class="items">%s</ul></details>' % (esc(label), len(by_folder[folder]), rows))
        self.page(path, "Files", "".join(parts), "Files", "files", index=False)

    def render_home(self, enrollment):
        path = self.dir / "index.html"
        here = self.dir
        text, _ = self.total_grade(enrollment)
        term = (self.c.get("term") or {}).get("name") or ""
        teachers = ", ".join(t.get("display_name") or "" for t in (self.c.get("teachers") or []) if t.get("display_name"))
        heading = " · ".join(esc(x) for x in (self.c.get("course_code"), term, teachers) if x)
        front = self.rewrite(self.front_page.get("body"), here) if self.front_page else ""
        stats = []
        if text:
            stats.append("<span>Final grade <b>%s</b></span>" % esc(text))
        for label, n in (("modules", len(self.modules)), ("assignments", len(self.assignments)),
                         ("discussions", len(self.discussions)), ("pages", len(self.page_slugs)),
                         ("files", len([p for p in self.file_map.values() if p])), ("videos", self.video_count())):
            if n:
                stats.append("<span><b>%d</b> %s</span>" % (n, label) if label != "videos" else
                             '<span><a href="videos.html"><b>%d</b> videos</a></span>' % n)
        parts = ['<div class="stats">%s</div>' % "".join(stats)]
        if front:
            parts.append('<div class="content box">%s</div>' % front)
        if self.announcements:
            rows = "".join(item_row("📣", '<a href="announcements.html#a%s">%s</a>' % (esc(an.get("id")), esc(an.get("title"))),
                                    "", esc(fmt_date(an.get("posted_at"), False)))
                           for an in self.announcements[:4])
            parts.append("<h2>Latest announcements</h2><ul class='items'>%s</ul>" % rows)
        if self.modules:
            rows = "".join(item_row("📂", '<a href="modules.html#m%s">%s</a>' % (esc(m.get("id")), esc(m.get("name"))),
                                    "", "%d items" % len(m.get("items") or []))
                           for m in self.modules)
            parts.append("<h2>Course outline</h2><ul class='items'>%s</ul>" % rows)
        if self.assignments:
            recent = sorted(self.assignments, key=lambda a: a.get("due_at") or "", reverse=True)[:6]
            rows = []
            for a in recent:
                sub = self.subs.get(a["id"], {})
                status, cls = sub_status(sub, a)
                rows.append(item_row("📝", link_or_text(a.get("name"), self.assign_map[a["id"]], here),
                                     ('<span class="tag %s">%s</span>' % (cls, esc(status))) if status else "",
                                     esc("Due %s · %s" % (fmt_date(a.get("due_at"), False) or "–", score_text(sub, a)))))
            parts.append("<h2>Latest assignments</h2><ul class='items'>%s</ul><p><a href='assignments.html'>All assignments ›</a></p>"
                         % "".join(rows))
        self.page(path, self.title, "".join(parts), "Course", "home", subtitle=heading)

    def render_videos(self):
        self.video_count()
        path = self.dir / "videos.html"
        here = self.dir
        if not self.videos:
            if "videos" in [n[0] for n in self.ctx.nav]:
                self.page(path, "Videos", "<p class='meta'>No videos were found in this course.</p>", "Videos", "videos",
                          index=False)
            return
        groups = (("Saved videos", "These were downloaded and play offline.", "file"),
                  ("Online videos", "YouTube, Vimeo and similar videos stay on their sites, so they need the internet. "
                   "Click a video to play it here.", "embed"),
                  ("Not saved", "", "missing"))
        parts = []
        for heading, blurb, kind in groups:
            recs = [r for r in self.videos.values() if r["kind"] == kind]
            if not recs:
                continue
            parts.append("<h2>%s <span class='meta' style='font-weight:400'>(%d)</span></h2>" % (esc(heading), len(recs)))
            if blurb:
                parts.append("<p class='meta'>%s</p>" % esc(blurb))
            for r in recs:
                seen, where = set(), []
                for label, target in r["where"]:
                    if (label, target) in seen:
                        continue
                    seen.add((label, target))
                    where.append(link_or_text(label, target, here))
                meta = " · ".join(x for x in (esc(r.get("author") or ""),
                                               ("Found in " + ", ".join(where)) if where else "") if x)
                parts.append('<section class="vitem" id="%s"><h3>%s</h3>%s%s</section>'
                             % (esc(r["key"]), esc(r["title"]), ("<p class='meta'>%s</p>" % meta) if meta else "",
                                self.video_block(r, here, anchor=True)))
        if any(r["kind"] == "embed" and r["info"]["provider"] == "youtube" for r in self.videos.values()):
            parts.insert(0, "<p class='box'>💡 YouTube videos only play here when the archive is opened with "
                            "<b>View archive</b> (or <b>Open my archive</b> in Course Archiver).</p>")
        self.page(path, "Videos", "".join(parts), "Videos", "videos", subtitle="%d videos" % len(self.videos))

    # ---- main -------------------------------------------------------------
    def perusall_readings(self):
        out, seen = [], set()
        for mod in self.modules:
            for it in mod.get("items", []):
                if it.get("type") in ("ExternalTool", "Assignment", "ExternalUrl") and is_perusall(
                        it.get("title"), it.get("external_url"), it.get("html_url"),
                        (it.get("content_details") or {}).get("url")):
                    a = next((x for x in self.assignments if x["id"] == it.get("content_id")), None) \
                        if it.get("type") == "Assignment" else None
                    key = (it.get("title") or "").strip().lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append({"title": it.get("title"), "module": mod.get("name"),
                                "due": (a or {}).get("due_at") or (it.get("content_details") or {}).get("due_at"),
                                "online": it.get("html_url"),
                                "canvas_page": posix_rel(self.assign_map[a["id"]], self.root) if a else None})
        for a in self.assignments:
            if is_perusall((a.get("external_tool_tag_attributes") or {}).get("url"), a.get("name")):
                key = (a.get("name") or "").strip().lower()
                if key in seen:
                    continue
                seen.add(key)
                out.append({"title": a.get("name"), "module": self.module_of.get(self.assign_map[a["id"]]),
                            "due": a.get("due_at"), "online": a.get("html_url"),
                            "canvas_page": posix_rel(self.assign_map[a["id"]], self.root)})
        return out

    def run(self, enrollment=None):
        ensure_dir(self.dir)
        write_json(self.raw / "course.json", self.c)
        self.r.step(0.02, "%s: files" % self.title)
        self.export_files()
        self.collect()
        self.build_nav()
        for fn in (self.render_syllabus, self.render_pages, self.render_assignments, self.render_discussions,
                   self.render_announcements, self.render_quizzes, self.render_modules,
                   lambda: self.render_grades(enrollment), self.render_assignment_index, self.render_files_index,
                   lambda: self.render_home(enrollment), self.render_videos):
            self.safe_call("Page building", fn)
        self.r.step(1.0)

        grade, score = self.total_grade(enrollment)
        timeline = []
        for a in self.assignments:
            sub = self.subs.get(a["id"], {})
            status, _ = sub_status(sub, a)
            timeline.append({"title": a.get("name"), "due": a.get("due_at"), "href": posix_rel(self.assign_map[a["id"]], self.root),
                             "score": score_text(sub, a), "status": status, "kind": "Assignment"})
        return {
            "platform": "Canvas", "id": self.cid, "title": self.title, "code": self.c.get("course_code") or "",
            "term": (self.c.get("term") or {}).get("name") or "", "term_start": (self.c.get("term") or {}).get("start_at") or "",
            "folder": posix_rel(self.dir, self.root), "grade": grade,
            "teachers": [t.get("display_name") for t in (self.c.get("teachers") or []) if t.get("display_name")],
            "counts": {"modules": len(self.modules), "assignments": len(self.assignments),
                       "discussions": len(self.discussions), "pages": len(self.page_slugs),
                       "files": len([p for p in self.file_map.values() if p]), "videos": self.video_count()},
            "saved": today(), "notes": self.notes, "timeline": timeline, "perusall": self.perusall_readings(),
        }


# --------------------------------------------------------------------------
# Account-level extras: personal files and inbox
# --------------------------------------------------------------------------

def export_personal_files(job):
    cv = job.cv
    out = job.base / "_Account" / "My files"
    try:
        folders = cv.get_all("/users/self/folders")
        files = cv.get_all("/users/self/files")
    except ApiError as e:
        job.note("Personal files not available (HTTP %s) - skipped" % e.status)
        return None
    if not files or isinstance(files, dict):
        return None
    job.r.log("  Personal files: %d" % len(files))
    fpaths = {}
    for f in folders if isinstance(folders, list) else []:
        parts = (f.get("full_name") or "").split("/")[1:]
        fpaths[f["id"]] = out.joinpath(*[safe_name(p, 50) for p in parts]) if parts else out
    fake = CanvasCourse(job, {"id": 0, "name": "My personal files"}, "_Account")
    saved = [p for p in (fake.download_file(m, fpaths.get(m.get("folder_id"), out)) for m in files) if p]
    rows = "".join(item_row("📎", link_or_text(os.path.relpath(str(p), str(out)), p, out), "", esc(human_size(file_size(p))))
                   for p in saved)
    path = out / "index.html"
    write_page(job.root, path, "My personal Canvas files", "<ul class='items'>%s</ul>" % rows, platform="Canvas",
               kind="Files", index=False)
    return path


def export_inbox(job):
    cv = job.cv
    out = job.base / "_Account" / "Inbox"
    convs = {}
    for scope in (None, "sent", "archived"):
        params = {"scope": scope} if scope else {}
        try:
            for c in cv.get_all("/conversations", params):
                convs[c["id"]] = c
        except ApiError as e:
            if scope is None:
                job.note("Inbox not available (HTTP %s) - skipped" % e.status)
                return None
    if not convs:
        return None
    job.r.log("  Inbox conversations: %d" % len(convs))
    namer = Namer()
    fake = CanvasCourse(job, {"id": 0, "name": "Inbox"}, "_Account")
    rows = []
    index = out / "index.html"
    for n, (cid, c) in enumerate(sorted(convs.items(), key=lambda kv: kv[1].get("last_message_at") or "", reverse=True)):
        job.r.step(n / max(1, len(convs)), "Inbox %d/%d" % (n + 1, len(convs)))
        try:
            full = cv.get("/conversations/%s" % cid, {"auto_mark_as_read": "false"})
        except ApiError as e:
            job.note("Inbox conversation %s failed (HTTP %s)" % (cid, e.status))
            continue
        people = {p.get("id"): p.get("name") for p in full.get("participants", [])}
        subject = full.get("subject") or "(no subject)"
        path = out / namer.get(safe_name(subject, 50), ".html")
        msgs = []
        for m in full.get("messages", []):
            atts = fake.attachment_links(m.get("attachments"), out / "attachments", out)
            msgs.append("<div class='entry'><div class='meta'><b>%s</b> · %s</div><div>%s</div>%s</div>"
                        % (esc(people.get(m.get("author_id"), "Unknown")), esc(fmt_date(m.get("created_at"))),
                           esc(m.get("body")).replace("\n", "<br>"), atts))
        ctx_name = full.get("context_name") or ""
        write_page(job.root, path, subject, "<p class='meta'>%s</p>" % esc(ctx_name) + "".join(msgs),
                   platform="Canvas", kind="Inbox message", crumbs=[("Inbox", index)])
        rows.append(item_row("✉️", link_or_text(subject, path, out), "",
                             esc("%s · %s" % (ctx_name, fmt_date(full.get("last_message_at") or c.get("last_message_at"), False)))))
    write_page(job.root, index, "Canvas Inbox", "<ul class='items'>%s</ul>" % "".join(rows), platform="Canvas",
               kind="Inbox", index=False)
    return index


# --------------------------------------------------------------------------
# Entry point used by the window and the command line
# --------------------------------------------------------------------------

def run_export(root, cv, courses, reporter, max_file_mb=0.0, skip_files=False, inbox=True, personal_files=True,
               owner=None):
    """Save the given Canvas courses into `root`. Returns a summary dict."""
    root = Path(root)
    ensure_dir(root)
    job = CanvasJob(root, cv, reporter, max_file_mb, skip_files)
    namer = Namer()
    existing = {}
    from .core import load_manifest
    for key, rec in load_manifest(root)["courses"].items():
        if rec.get("platform") == "Canvas":
            existing[rec.get("id")] = rec.get("folder", "").split("/")[-1]
    # Keep the folder a course had last time, so re-runs resume instead of duplicating.
    for c in courses:
        c["_folder"] = namer.get(existing.get(c["id"]) or course_folder_name(c))

    n_total = len(courses) + (1 if (inbox or personal_files) else 0)
    saved = []
    for n, c in enumerate(courses):
        reporter.set_span(n / n_total, (n + 1) / n_total)
        reporter.log("[%d/%d] %s" % (n + 1, len(courses), c.get("name")))
        enrollment = next((e for e in (c.get("enrollments") or []) if e.get("type") in ("student", "StudentEnrollment")),
                          (c.get("enrollments") or [None])[0])
        exp = CanvasCourse(job, c, c["_folder"])
        try:
            rec = exp.run(enrollment)
        except (Cancelled, KeyboardInterrupt):
            raise
        except Exception as e:
            job.note("%s: stopped early (%s: %s)" % (c.get("name"), type(e).__name__, e))
            continue
        saved.append(rec)
        update_manifest(root, lambda m, rec=rec: m["courses"].__setitem__("canvas:%s" % rec["id"], rec))

    extras = {}
    if inbox or personal_files:
        reporter.set_span(len(courses) / n_total, 1.0)
        reporter.log("Account extras")
        if personal_files and not skip_files:
            p = export_personal_files(job)
            if p:
                extras["canvas-files"] = {"platform": "Canvas", "label": "My personal Canvas files", "href": posix_rel(p, root)}
        if inbox:
            p = export_inbox(job)
            if p:
                extras["canvas-inbox"] = {"platform": "Canvas", "label": "Canvas Inbox", "href": posix_rel(p, root)}

    def finish(m):
        m["extras"].update(extras)
        m["notes"]["Canvas"] = job.notes
        if owner:
            m["owner"] = owner
        if cv.base:
            m.setdefault("sources", {})["Canvas"] = cv.base

    update_manifest(root, finish)
    return {"courses": len(saved), "downloaded": job.downloaded, "already": job.skipped_existing, "notes": len(job.notes)}

"""Coursera: saves the courses you are enrolled in (videos, transcripts, readings, slides).

Coursera has no public export, so this uses the same web API the Coursera website itself calls, signed in with
your own session cookie (CAUTH). The cookie is only sent to coursera.org and is never saved to disk.
Downloads are for your own personal use, as Coursera's terms allow.
"""

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from .core import (ApiError, Cancelled, HttpClient, Namer, duration, ensure_dir, esc, exists, file_size, human_size,
                   load_manifest, posix_rel, rel_link, safe_name, split_ext, strip_tags, today, update_manifest,
                   write_json, write_text)
from .pages import CourseCtx, item_row, link_or_text, write_page

WEB = "https://www.coursera.org"
API = WEB + "/api/"

TYPES = {
    "lecture": ("Video", "▶️", "lecture"),
    "supplement": ("Reading", "📖", "supplement"),
    "exam": ("Graded quiz", "✅", "exam"),
    "quiz": ("Practice quiz", "✅", "quiz"),
    "phasedPeer": ("Peer-graded assignment", "👥", "peer"),
    "gradedPeer": ("Peer-graded assignment", "👥", "peer"),
    "staffGraded": ("Graded assignment", "📝", "item"),
    "ungradedAssignment": ("Practice assignment", "📝", "item"),
    "discussionPrompt": ("Discussion prompt", "💬", "discussionPrompt"),
    "gradedDiscussionPrompt": ("Graded discussion prompt", "💬", "discussionPrompt"),
    "ungradedWidget": ("Interactive item", "🧩", "ungradedWidget"),
    "gradedWidget": ("Graded interactive item", "🧩", "item"),
    "ungradedLti": ("App item", "🧩", "ungradedLti"),
    "gradedLti": ("Graded app item", "🧩", "gradedLti"),
    "programming": ("Programming assignment", "💻", "programming"),
    "gradedProgramming": ("Programming assignment", "💻", "programming"),
    "ungradedProgramming": ("Practice programming", "💻", "programming"),
    "workspaceLauncher": ("Lab", "🧪", "item"),
    "notebook": ("Notebook", "💻", "item"),
    "teammateReview": ("Team review", "👥", "item"),
}

QUALITIES = ["none", "360p", "540p", "720p", "1080p"]


def type_info(t):
    return TYPES.get(t, (re.sub(r"(?<!^)(?=[A-Z])", " ", t or "item").capitalize(), "•", "item"))


def parse_course_ref(text):
    """Accept a course URL like https://www.coursera.org/learn/some-course, or just its slug."""
    text = (text or "").strip()
    m = re.search(r"coursera\.org/learn/([^/?#\s]+)", text)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{2,}", text):
        return text
    return None


def _qs(params):
    return "&".join("%s=%s" % (k, urllib.parse.quote(str(v), safe=",()~.:")) for k, v in params.items())


class Coursera(HttpClient):
    def __init__(self, cookie, reporter=None):
        cookie = (cookie or "").strip()
        if cookie.lower().startswith("cookie:"):
            cookie = cookie[7:].strip()
        if cookie and "=" not in cookie:
            cookie = "CAUTH=" + cookie
        super().__init__({"Cookie": cookie} if cookie else {}, {"www.coursera.org", "api.coursera.org"}, reporter)
        self.user_id = None

    def api(self, path, params=None):
        return self.get_json(API + path + (("?" + _qs(params)) if params else ""))

    def list_courses(self):
        """Courses this account is enrolled in: [{id, slug, name}]."""
        found, order = {}, []
        last_error = None
        for extra in ({}, {"filter": "current,preEnrolled"}):
            params = {"includes": "courseId,courses.v1", "q": "me", "showHidden": "true",
                      "fields": "courses.v1(name,slug,courseType)"}
            params.update(extra)
            try:
                data = self.api("memberships.v1", params)
            except ApiError as e:
                if e.status in (401, 403):
                    raise
                last_error = e
                continue
            for el in data.get("elements", []):
                if el.get("userId") and not self.user_id:
                    self.user_id = el["userId"]
            for c in (data.get("linked") or {}).get("courses.v1", []):
                if c.get("id") and c["id"] not in found:
                    found[c["id"]] = {"id": c["id"], "slug": c.get("slug"), "name": c.get("name") or c.get("slug")}
                    order.append(c["id"])
        if not found and last_error:
            raise last_error
        return [found[i] for i in order]

    def outline(self, slug):
        return self.api("onDemandCourseMaterials.v2/", {
            "q": "slug", "slug": slug, "includes": "modules,lessons,items", "showLockedItems": "true",
            "fields": "moduleIds,onDemandCourseMaterialModules.v1(name,slug,description,timeCommitment,lessonIds,"
                      "optional,learningObjectives),onDemandCourseMaterialLessons.v1(name,slug,timeCommitment,"
                      "elementIds,itemIds,optional),onDemandCourseMaterialItems.v2(name,slug,timeCommitment,"
                      "contentSummary,isLocked,lessonId,moduleId)"})

    def course_info(self, slug):
        data = self.api("courses.v1", {"q": "slug", "slug": slug, "includes": "partnerIds,instructorIds",
                                       "fields": "name,description,workload,partnerIds,instructorIds,"
                                                 "partners.v1(name),instructors.v1(fullName)"})
        el = (data.get("elements") or [{}])[0]
        linked = data.get("linked") or {}
        el["_partners"] = [p.get("name") for p in linked.get("partners.v1", []) if p.get("name")]
        el["_instructors"] = [p.get("fullName") for p in linked.get("instructors.v1", []) if p.get("fullName")]
        return el

    def assets(self, ids):
        if not ids:
            return {}
        data = self.api("assets.v1", {"ids": ",".join(ids), "fields": "fileExtension,name,url"})
        return {el["id"]: el for el in data.get("elements", []) if el.get("id")}


# --------------------------------------------------------------------------
# Coursera Markup Language (readings) -> HTML
# --------------------------------------------------------------------------

PASS_TAGS = {"strong", "em", "u", "b", "i", "sub", "sup", "table", "thead", "tbody", "tr", "td", "th", "li", "p",
             "blockquote", "span", "div", "br", "hr", "s", "del", "caption"}


def cml_to_html(cml, asset_link):
    """asset_link(asset_id, name) -> (href or None, label)."""
    try:
        root = ET.fromstring(cml)
    except ET.ParseError:
        return "<div class='content'>%s</div>" % esc(strip_tags(cml)).replace("\n", "<br>")

    def inner(el):
        return esc(el.text or "") + "".join(conv(c) + esc(c.tail or "") for c in el)

    def conv(el):
        tag = el.tag
        if tag == "co-content":
            return inner(el)
        if tag == "text":
            return "<p>%s</p>" % inner(el)
        if tag == "heading":
            try:
                lvl = min(6, int(el.get("level") or 1) + 1)
            except ValueError:
                lvl = 2
            return "<h%d>%s</h%d>" % (lvl, inner(el), lvl)
        if tag == "list":
            t = "ol" if (el.get("bulletType") or "").lower() in ("numbers", "numbered") else "ul"
            return "<%s>%s</%s>" % (t, inner(el), t)
        if tag == "a":
            return '<a href="%s">%s</a>' % (esc(el.get("href") or ""), inner(el))
        if tag == "code":
            return "<pre><code>%s</code></pre>" % esc("".join(el.itertext()))
        if tag == "img":
            src = el.get("src")
            if el.get("assetId"):
                href, _ = asset_link(el.get("assetId"), el.get("alt") or "image")
                src = href or src
            return '<img src="%s" alt="%s">' % (esc(src or ""), esc(el.get("alt") or ""))
        if tag == "asset":
            name = el.get("name") or "file"
            if el.get("extension") and not name.lower().endswith("." + el.get("extension").lower()):
                name += "." + el.get("extension")
            href, label = asset_link(el.get("id"), name)
            if href:
                return '<p>📎 <a href="%s">%s</a></p>' % (esc(href), esc(label))
            return '<p>📎 %s <span class="tag">not downloaded</span></p>' % esc(label)
        if tag in ("math",):
            return "<code>%s</code>" % esc("".join(el.itertext()))
        if tag in PASS_TAGS:
            return "<%s>%s</%s>" % (tag, inner(el), tag)
        return inner(el)

    return '<div class="content">%s</div>' % conv(root)


def cml_asset_ids(cml):
    return list(dict.fromkeys(re.findall(r'<asset[^>]*\bid="([^"]+)"', cml or "") +
                              re.findall(r'<img[^>]*\bassetId="([^"]+)"', cml or "")))


# --------------------------------------------------------------------------
# Subtitles -> interactive transcript
# --------------------------------------------------------------------------

def _ts(x):
    secs = 0.0
    for part in x.strip().replace(",", ".").split(":"):
        try:
            secs = secs * 60 + float(part)
        except ValueError:
            return 0.0
    return secs


def parse_vtt(text):
    cues = []
    for block in re.split(r"\n\s*\n", (text or "").replace("\r", "")):
        lines = block.strip().split("\n")
        for i, line in enumerate(lines):
            if "-->" in line:
                a, b = line.split("-->")[:2]
                txt = strip_tags(" ".join(lines[i + 1:]))
                if txt:
                    cues.append((_ts(a), _ts(b.split()[0] if b.split() else "0"), txt))
                break
    return cues


def transcript_html(cues):
    paras, cur = [], []
    for s, e, t in cues:
        cur.append('<span data-s="%.2f" data-e="%.2f">%s</span>' % (s, e, esc(t)))
        if len(cur) >= 6 and t.rstrip().endswith((".", "?", "!")):
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    return '<div class="transcript" id="tr">%s</div>' % "".join("<p>%s</p>" % p for p in paras)


PLAYER_JS = """<script>(function(){var v=document.getElementById('v'),c=document.getElementById('cap'),
t=document.getElementById('tr');if(!v||!t)return;var s=[].slice.call(t.querySelectorAll('span')),cur=null;
t.addEventListener('click',function(e){var x=e.target.closest('span');if(x){v.currentTime=+x.dataset.s;v.play();}});
v.addEventListener('timeupdate',function(){var ti=v.currentTime,f=null;for(var i=0;i<s.length;i++){
if(+s[i].dataset.s<=ti&&ti<+s[i].dataset.e){f=s[i];break;}}if(f===cur)return;if(cur)cur.classList.remove('now');
cur=f;c.textContent=f?f.textContent:'';if(f){f.classList.add('now');var r=t.getBoundingClientRect(),
q=f.getBoundingClientRect();if(q.top<r.top||q.bottom>r.bottom)t.scrollTop+=q.top-r.top-40;}});})();</script>"""


# --------------------------------------------------------------------------
# Exporter
# --------------------------------------------------------------------------

class CourseraJob:
    def __init__(self, root, cr, reporter, quality="none", lang="en", skip_files=False):
        self.root = Path(root)
        self.base = self.root / "Coursera"
        self.cr = cr
        self.r = reporter
        self.quality = quality if quality in QUALITIES else "none"
        self.lang = (lang or "en").strip() or "en"
        self.skip_files = skip_files
        self.notes = []
        self.downloaded = 0
        self.skipped_existing = 0

    def note(self, msg):
        self.notes.append(msg)
        self.r.log("      ! " + msg)


class CourseraCourse:
    def __init__(self, job, course, folder):
        self.job = job
        self.cr = job.cr
        self.r = job.r
        self.root = job.root
        self.slug = course["slug"]
        self.title = course.get("name") or self.slug
        self.dir = job.base / folder
        self.raw = self.dir / "_raw_data"
        self.notes = []
        self.namers = {}
        self.files = []  # (module index, label, Path)

    def note(self, msg):
        self.notes.append(msg)
        self.job.note("%s: %s" % (self.title, msg))

    def namer(self, folder):
        return self.namers.setdefault(str(folder).lower(), Namer())

    def safe_call(self, label, fn, default=None):
        try:
            return fn()
        except (Cancelled, KeyboardInterrupt):
            raise
        except ApiError as e:
            if e.status in (401, 403, 404):
                self.note("%s not available (HTTP %s) - skipped" % (label, e.status))
            else:
                self.note("%s failed (%s)" % (label, e))
        except Exception as e:
            self.note("%s failed (%s: %s)" % (label, type(e).__name__, e))
        return default

    def online(self, item):
        _, _, path = type_info(item["type"])
        return "%s/learn/%s/%s/%s" % (WEB, self.slug, path, item["id"])

    # ---- downloads ----------------------------------------------------------
    def fetch(self, url, dest, label):
        """Download once; re-runs skip files that are already there."""
        if self.job.skip_files:
            return None
        if exists(dest) and file_size(dest) > 0:
            self.job.skipped_existing += 1
            return dest
        self.r.log("      downloading %s" % label)
        try:
            if self.cr.download(url, dest):
                self.job.downloaded += 1
                return dest
        except ApiError as e:
            self.note("could not download '%s' (%s)" % (label, e.status))
        return None

    def save_asset(self, asset, media, mi, stem_hint=""):
        url = asset.get("url")
        if isinstance(url, dict):
            url = url.get("url")
        if not url:
            return None
        name = asset.get("name") or stem_hint or "file"
        ext = asset.get("fileExtension")
        stem, e = split_ext(name)
        if not e and ext:
            e = "." + ext
        dest = media / self.namer(media).get(safe_name(stem, 60), ("." + safe_name(e[1:], 10)) if e else "")
        got = self.fetch(url, dest, name)
        if got:
            self.files.append((mi, name, got))
        return got

    def asset_linker(self, media, here, mi):
        cache = {}

        def link(asset_id, name):
            if asset_id not in cache:
                info = self.safe_call("asset %s" % asset_id, lambda: self.cr.assets([asset_id]), {}) or {}
                a = info.get(asset_id)
                cache[asset_id] = self.save_asset(a, media, mi, name) if a else None
            p = cache[asset_id]
            return (rel_link(p, here) if p else None), (p.name if p else name)
        return link

    # ---- item types -----------------------------------------------------------
    def lecture(self, cid, item, path, media, mi):
        here = path.parent
        stem = safe_name(path.stem, 60)
        data = self.cr.api("onDemandLectureVideos.v1/%s~%s" % (cid, item["id"]),
                           {"includes": "video", "fields": "onDemandVideos.v1(sources,subtitles,subtitlesVtt,subtitlesTxt)"})
        vids = (data.get("linked") or {}).get("onDemandVideos.v1") or [{}]
        v = vids[0]
        parts = []

        video = None
        q = self.job.quality
        res = ((v.get("sources") or {}).get("byResolution") or {})
        if q != "none" and res:
            order = sorted(res, key=lambda r: int(re.sub(r"\D", "", r) or 0))
            want = int(q[:-1])
            pick = [r for r in order if int(re.sub(r"\D", "", r) or 0) <= want] or order
            src = res[pick[-1]].get("mp4VideoUrl")
            if src:
                video = self.fetch(src, media / (stem + ".mp4"), "%s (video %s)" % (item["name"], pick[-1]))
                if video:
                    self.files.append((mi, "%s (video)" % item["name"], video))

        cues = []
        lang = self.job.lang
        for key in ("subtitlesVtt", "subtitles"):
            subs = v.get(key) or {}
            chosen = lang if lang in subs else ("en" if "en" in subs else (sorted(subs)[0] if subs else None))
            if not chosen:
                continue
            url = subs[chosen]
            url = WEB + url if url.startswith("/") else url
            text = self.safe_call("subtitles for '%s'" % item["name"], lambda u=url: self.cr.get_text(u))
            if text:
                cues = parse_vtt(text)
                if cues:
                    sub_path = media / ("%s.%s.%s" % (stem, chosen, "vtt" if key == "subtitlesVtt" else "srt"))
                    write_text(sub_path, text)
                    txt_path = media / ("%s.%s.txt" % (stem, chosen))
                    write_text(txt_path, "\n".join(c[2] for c in cues))
                    self.files.append((mi, "%s (transcript)" % item["name"], txt_path))
                    break

        if video:
            parts.append('<div class="player"><video id="v" controls preload="metadata" src="%s"></video>'
                         '<div class="cap" id="cap"></div></div>' % rel_link(video, here))
        else:
            parts.append('<div class="box">🎬 The video was not downloaded%s. '
                         '<a href="%s">Watch it on Coursera</a> while you still have access.</div>'
                         % (" (choose a video quality in the app to save videos)" if q == "none" else "",
                            esc(self.online(item))))

        # slides and other lecture files
        downloads = []
        la = self.safe_call("files of '%s'" % item["name"],
                            lambda: self.cr.api("onDemandLectureAssets.v1/%s~%s/" % (cid, item["id"]),
                                                {"includes": "openCourseAssets"}), {}) or {}
        oca = (la.get("linked") or {}).get("openCourseAssets.v1") or []
        ids = [a["definition"]["assetId"] for a in oca if a.get("typeName") == "asset" and (a.get("definition") or {}).get("assetId")]
        infos = self.safe_call("asset details", lambda: self.cr.assets(ids), {}) or {}
        for aid in ids:
            if aid in infos:
                p = self.save_asset(infos[aid], media, mi)
                name = infos[aid].get("name") or "file"
                downloads.append(('<a href="%s">%s</a>' % (rel_link(p, here), esc(p.name))) if p else esc(name))
        for a in oca:
            d = a.get("definition") or {}
            if a.get("typeName") == "url" and d.get("url"):
                name = d.get("name") or d["url"].rsplit("/", 1)[-1]
                stem2, ext = split_ext(name)
                dest = media / self.namer(media).get(safe_name(stem2, 60), ext[:10])
                p = self.fetch(d["url"], dest, name)
                if p:
                    self.files.append((mi, name, p))
                downloads.append(('<a href="%s">%s</a>' % (rel_link(p, here), esc(name))) if p
                                 else '<a href="%s">%s</a> <span class="tag">online</span>' % (esc(d["url"]), esc(name)))
        if downloads:
            parts.append("<h2>Slides &amp; downloads</h2><ul>%s</ul>" % "".join("<li>📎 %s</li>" % d for d in downloads))
        if cues:
            parts.append("<h2>Transcript</h2>%s%s" % (
                '<p class="meta">Click any sentence to jump to that moment in the video.</p>' if video else "",
                transcript_html(cues)))
            if video:
                parts.append(PLAYER_JS)
        return "".join(parts), {"video": bool(video), "transcript": bool(cues)}

    def supplement(self, cid, item, path, media, mi):
        data = self.cr.api("onDemandSupplements.v1/%s~%s" % (cid, item["id"]),
                           {"includes": "asset", "fields": "openCourseAssets.v1(typeName),openCourseAssets.v1(definition)"})
        link = self.asset_linker(media, path.parent, mi)
        parts = []
        for a in (data.get("linked") or {}).get("openCourseAssets.v1", []):
            d = a.get("definition") or {}
            if a.get("typeName") == "cml" and d.get("value"):
                parts.append(cml_to_html(d["value"], link))
        return "".join(parts) or "<p class='meta'>This reading is empty.</p>", {}

    def peer(self, cid, item, path, media, mi):
        if not self.cr.user_id:
            return None, {}
        data = self.cr.api("onDemandPeerAssignmentInstructions.v1/", {
            "q": "latest", "userId": self.cr.user_id, "courseId": cid, "itemId": item["id"],
            "includes": "gradingMetadata,reviewSchemas,submissionSchemas", "fields": "instructions"})
        ins = ((data.get("elements") or [{}])[0]).get("instructions") or {}
        link = self.asset_linker(media, path.parent, mi)
        parts = []
        intro = ((ins.get("introduction") or {}).get("definition") or {}).get("value")
        if intro:
            parts.append(cml_to_html(intro, link))
        for sec in ins.get("sections") or []:
            val = ((sec.get("content") or {}).get("definition") or {}).get("value")
            if sec.get("title"):
                parts.append("<h2>%s</h2>" % esc(sec["title"]))
            if val:
                parts.append(cml_to_html(val, link))
        if not parts:
            return None, {}
        return ("<h2>Instructions</h2>" + "".join(parts) +
                '<p class="meta">Your submission and reviews stay on Coursera: '
                '<a href="%s">open this assignment online</a>.</p>' % esc(self.online(item))), {}

    def stub(self, item):
        label, icon, _ = type_info(item["type"])
        return ('<div class="box">%s This is an interactive <b>%s</b>. Coursera does not let it be saved offline. '
                '<a href="%s">Open it on Coursera</a> while you still have access, and save your answers or '
                'feedback by printing the page to PDF (Ctrl/Cmd + P).</div>' % (icon, esc(label.lower()), esc(self.online(item))))

    # ---- main -------------------------------------------------------------------
    def run(self):
        ensure_dir(self.dir)
        self.r.step(0.01, "%s: reading the outline" % self.title)
        info = self.safe_call("course details", lambda: self.cr.course_info(self.slug), {}) or {}
        outline = self.cr.outline(self.slug)
        write_json(self.raw / "outline.json", outline)
        write_json(self.raw / "course.json", info)
        el = (outline.get("elements") or [{}])[0]
        cid = el.get("id") or info.get("id")
        self.title = info.get("name") or self.title
        linked = outline.get("linked") or {}
        mods = {m["id"]: m for m in linked.get("onDemandCourseMaterialModules.v1", [])}
        lessons = {l["id"]: l for l in linked.get("onDemandCourseMaterialLessons.v1", [])}
        items = {i["id"]: i for i in linked.get("onDemandCourseMaterialItems.v2", [])}

        ctx = CourseCtx(self.root, "Coursera", self.title, self.dir)
        ctx.add_nav("home", "Course home", self.dir / "index.html")

        weeks = []  # [{mod, folder, page, lessons: [{lesson, items: [item dict]}]}]
        seq = []
        mod_ids = el.get("moduleIds") or list(mods)
        for mi, mid in enumerate(mod_ids, 1):
            m = mods.get(mid)
            if not m:
                continue
            folder = self.dir / ("%02d - %s" % (mi, safe_name(m.get("name"), 40)))
            week = {"mod": m, "n": mi, "folder": folder, "page": folder / "index.html", "lessons": []}
            for lid in m.get("lessonIds") or []:
                lesson = lessons.get(lid)
                if not lesson:
                    continue
                ids = lesson.get("itemIds") or [e.split("~", 1)[-1] for e in lesson.get("elementIds") or []]
                lst = []
                for iid in ids:
                    it = items.get(iid)
                    if not it:
                        continue
                    t = (it.get("contentSummary") or {}).get("typeName") or "item"
                    n = len(seq) + 1
                    page = folder / self.namer(folder).get("%02d %s" % (len(week_items(week)) + len(lst) + 1,
                                                                        safe_name(it.get("name"), 50)), ".html")
                    entry = {"id": iid, "name": it.get("name") or iid, "type": t, "page": page, "n": n,
                             "time": it.get("timeCommitment"), "locked": it.get("isLocked"), "week": week}
                    lst.append(entry)
                    seq.append(entry)
                week["lessons"].append({"lesson": lesson, "items": lst})
            weeks.append(week)
            ctx.add_nav("w%d" % mi, "Module %d: %s" % (mi, m.get("name")), week["page"])
        ctx.add_nav("files", "Videos & files", self.dir / "materials.html")

        stats = {"video": 0, "transcript": 0, "reading": 0}
        for k, it in enumerate(seq):
            self.r.step(0.03 + 0.9 * k / max(1, len(seq)), "%s: %d/%d %s" % (self.title, k + 1, len(seq), it["name"]))
            week = it["week"]
            media = week["folder"] / "media"
            body, extra = None, {}
            t = it["type"]
            fn = {"lecture": self.lecture, "supplement": self.supplement, "phasedPeer": self.peer,
                  "gradedPeer": self.peer}.get(t)
            if fn:
                res = self.safe_call("%s '%s'" % (type_info(t)[0].lower(), it["name"]),
                                     lambda fn=fn, it=it: fn(cid, it, it["page"], media, week["n"]))
                if res:
                    body, extra = res
            if body is None:
                body = self.stub(it)
            if t == "supplement" and body:
                stats["reading"] += 1
            stats["video"] += 1 if extra.get("video") else 0
            stats["transcript"] += 1 if extra.get("transcript") else 0
            it["saved"] = extra
            label, icon, _ = type_info(t)
            sub = '%s %s%s · <a href="%s">Module %d: %s</a> · <a href="%s">open on Coursera</a>' % (
                icon, esc(label), (" · " + esc(duration(it["time"]))) if duration(it["time"]) else "",
                rel_link(week["page"], it["page"].parent), week["n"], esc(week["mod"].get("name")), esc(self.online(it)))
            prev = (seq[k - 1]["name"], seq[k - 1]["page"]) if k > 0 else None
            nxt = (seq[k + 1]["name"], seq[k + 1]["page"]) if k + 1 < len(seq) else None
            write_page(self.root, it["page"], it["name"], body, ctx=ctx, kind=label, active="w%d" % week["n"],
                       pager=(prev, nxt), subtitle=sub, crumbs=[("Module %d" % week["n"], week["page"])])

        self.r.step(0.95, "%s: building pages" % self.title)
        for w in weeks:
            self.render_week(ctx, w, weeks)
        self.render_home(ctx, info, weeks, stats)
        self.render_materials(ctx, weeks)
        self.r.step(1.0)
        return {
            "platform": "Coursera", "id": cid, "slug": self.slug, "title": self.title,
            "code": ", ".join(info.get("_partners") or []), "term": "", "folder": posix_rel(self.dir, self.root),
            "grade": "", "teachers": info.get("_instructors") or [],
            "counts": {"modules": len(weeks), "videos": sum(1 for s in seq if s["type"] == "lecture"),
                       "readings": stats["reading"], "files": len(self.files)},
            "saved": today(), "notes": self.notes, "timeline": [],
        }

    def item_list(self, w, here):
        out = []
        for les in w["lessons"]:
            if len(w["lessons"]) > 1 or les["lesson"].get("name") != w["mod"].get("name"):
                out.append('<li class="head">%s<span class="meta" style="font-weight:400">%s</span></li>'
                           % (esc(les["lesson"].get("name")), ("&nbsp; " + esc(duration(les["lesson"].get("timeCommitment"))))
                              if duration(les["lesson"].get("timeCommitment")) else ""))
            for it in les["items"]:
                label, icon, _ = type_info(it["type"])
                tags = '<span class="tag">%s</span>' % esc(label)
                if it["type"] in ("exam", "phasedPeer", "gradedPeer", "staffGraded", "gradedProgramming", "gradedLti",
                                  "gradedDiscussionPrompt", "gradedWidget"):
                    tags += '<span class="tag warn">graded</span>'
                out.append(item_row(icon, link_or_text(it["name"], it["page"], here), tags, esc(duration(it["time"]))))
        return '<ul class="items">%s</ul>' % "".join(out)

    def render_week(self, ctx, w, weeks):
        m = w["mod"]
        here = w["folder"]
        parts = []
        if m.get("description"):
            parts.append('<div class="content">%s</div>' % m["description"])
        objectives = m.get("learningObjectives") or []
        if objectives:
            parts.append("<h2>Learning objectives</h2><ul>%s</ul>" % "".join(
                "<li>%s</li>" % esc(strip_tags(o if isinstance(o, str) else json.dumps(o))) for o in objectives))
        parts.append("<h2>Content</h2>" + self.item_list(w, here))
        i = weeks.index(w)
        prev = ("Module %d: %s" % (weeks[i - 1]["n"], weeks[i - 1]["mod"].get("name")), weeks[i - 1]["page"]) if i else None
        nxt = ("Module %d: %s" % (weeks[i + 1]["n"], weeks[i + 1]["mod"].get("name")), weeks[i + 1]["page"]) if i + 1 < len(weeks) else None
        t = duration(m.get("timeCommitment"))
        write_page(self.root, w["page"], "Module %d: %s" % (w["n"], m.get("name")), "".join(parts), ctx=ctx,
                   kind="Module", active="w%d" % w["n"], pager=(prev, nxt),
                   subtitle=("About %s of study" % esc(t)) if t else "")

    def render_home(self, ctx, info, weeks, stats):
        here = self.dir
        sub = " · ".join(esc(x) for x in [", ".join(info.get("_partners") or []), ", ".join(info.get("_instructors") or [])] if x)
        chips = ["<span><b>%d</b> modules</span>" % len(weeks)]
        for key, label in (("video", "videos saved"), ("transcript", "transcripts"), ("reading", "readings")):
            if stats[key]:
                chips.append("<span><b>%d</b> %s</span>" % (stats[key], label))
        parts = ['<div class="stats">%s</div>' % "".join(chips)]
        if info.get("description"):
            parts.append('<details class="mod"><summary>About this course</summary><div class="content">%s</div></details>'
                         % esc(info["description"]).replace("\n", "<br>"))
        for w in weeks:
            t = duration(w["mod"].get("timeCommitment"))
            counts = {}
            for les in w["lessons"]:
                for it in les["items"]:
                    lbl = type_info(it["type"])[0]
                    counts[lbl] = counts.get(lbl, 0) + 1
            summary = " · ".join("%d %s%s" % (n, l.lower(), ("zes" if l.endswith("z") else "s") if n > 1 else "")
                                 for l, n in counts.items())
            parts.append('<details class="mod"%s><summary>Module %d: %s <span class="meta" style="font-weight:400">'
                         '&nbsp;%s</span></summary><div><p class="meta">%s</p>%s<p><a href="%s">Open module ›</a></p></div></details>'
                         % (" open" if w is weeks[0] else "", w["n"], esc(w["mod"].get("name")), esc(t), esc(summary),
                            self.item_list(w, here), rel_link(w["page"], here)))
        parts.append('<p class="meta">Grades, quizzes and peer reviews stay on Coursera: '
                     '<a href="%s/learn/%s/home/welcome">open this course online</a>.</p>' % (WEB, esc(self.slug)))
        write_page(self.root, self.dir / "index.html", self.title, "".join(parts), ctx=ctx, kind="Course",
                   active="home", subtitle=sub)

    def render_materials(self, ctx, weeks):
        path = self.dir / "materials.html"
        here = self.dir
        by_mod = {}
        for mi, label, p in self.files:
            by_mod.setdefault(mi, []).append((label, p))
        parts = []
        if not self.files:
            parts.append("<p class='meta'>No files were downloaded for this course.</p>")
        for w in weeks:
            lst = by_mod.get(w["n"])
            if not lst:
                continue
            rows = "".join(item_row("🎬" if p.suffix.lower() == ".mp4" else ("📝" if p.suffix.lower() == ".txt" else "📎"),
                                    link_or_text(label, p, here), "", esc(human_size(file_size(p)))) for label, p in lst)
            parts.append('<details class="mod" open><summary>Module %d: %s</summary><ul class="items">%s</ul></details>'
                         % (w["n"], esc(w["mod"].get("name")), rows))
        write_page(self.root, path, "Videos & files", "".join(parts), ctx=ctx, kind="Files", active="files", index=False)


def week_items(week):
    return [it for les in week["lessons"] for it in les["items"]]


def run_export(root, cr, courses, reporter, quality="none", lang="en", skip_files=False):
    root = Path(root)
    ensure_dir(root)
    job = CourseraJob(root, cr, reporter, quality, lang, skip_files)
    existing = {rec.get("slug"): rec.get("folder", "").split("/")[-1]
                for rec in load_manifest(root)["courses"].values() if rec.get("platform") == "Coursera"}
    namer = Namer()
    saved = 0
    for n, c in enumerate(courses):
        reporter.set_span(n / len(courses), (n + 1) / len(courses))
        reporter.log("[%d/%d] %s" % (n + 1, len(courses), c.get("name") or c["slug"]))
        if c.get("from_link") or not c.get("name") or c.get("name") == c["slug"]:
            try:  # a course added by its link: look up its real name for the folder
                c["name"] = cr.course_info(c["slug"]).get("name") or c.get("name")
            except ApiError:
                pass
        folder = namer.get(existing.get(c["slug"]) or safe_name(c.get("name") or c["slug"], 60))
        exp = CourseraCourse(job, c, folder)
        try:
            rec = exp.run()
        except (Cancelled, KeyboardInterrupt):
            raise
        except ApiError as e:
            job.note("%s: could not open the course (%s)" % (c.get("name") or c["slug"], e))
            continue
        except Exception as e:
            job.note("%s: stopped early (%s: %s)" % (c.get("name") or c["slug"], type(e).__name__, e))
            continue
        saved += 1
        update_manifest(root, lambda m, rec=rec: m["courses"].__setitem__("coursera:%s" % rec["slug"], rec))
    update_manifest(root, lambda m: m["notes"].__setitem__("Coursera", job.notes))
    return {"courses": saved, "downloaded": job.downloaded, "already": job.skipped_existing, "notes": len(job.notes)}

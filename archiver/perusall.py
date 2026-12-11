"""Perusall: there is no student export or API, so this helper does what can be done reliably.

1. Builds a reading list for every course from your saved Canvas data (Perusall readings are linked from Canvas).
2. Lets you file away what you save by hand (PDF prints of your annotations, screenshots of scores, uploaded
   articles) and paste your own comments, so everything sits next to the right reading in the archive.
"""

import datetime as _dt
import os
import re
import shutil
import time
import urllib.parse
from pathlib import Path

from . import browser, media
from .core import (HttpClient, Namer, Reporter, ensure_dir, esc, exists, file_size, fmt_date, human_size,
                   load_manifest, lp, posix_rel, read_json, rel_link, safe_name, today, update_manifest, write_json)
from .pages import CourseCtx, item_row, link_or_text, write_page

DATA = "_perusall.json"
SCORES = "My scores"


def base(root):
    return Path(root) / "Perusall"


def scholar(title):
    return "https://scholar.google.com/scholar?q=" + urllib.parse.quote(title or "")


def load_courses(root):
    """All Perusall courses: {folder name: data}. data = {title, canvas_key, readings: [...]}."""
    out = {}
    b = base(root)
    if b.exists():
        for d in sorted(b.iterdir()):
            if d.is_dir():
                data = read_json(d / DATA)
                if data:
                    out[d.name] = data
    return out


def save_course(root, folder, data):
    write_json(base(root) / folder / DATA, data)


def new_reading(title, **kw):
    r = {"title": title, "module": "", "due": None, "online": None, "canvas_page": None, "files": [], "notes": "",
         "source": "manual"}
    r.update(kw)
    return r


def find_reading(data, title):
    key = (title or "").strip().lower()
    return next((r for r in data["readings"] if (r.get("title") or "").strip().lower() == key), None)


def sync_from_canvas(root):
    """Create or update one Perusall course per Canvas course that links Perusall readings.

    Returns (courses found, readings found). Files and notes you added are kept.
    """
    root = Path(root)
    manifest = load_manifest(root)
    existing = load_courses(root)
    by_key = {d.get("canvas_key"): f for f, d in existing.items() if d.get("canvas_key")}
    n_courses = n_readings = 0
    namer = Namer()
    for f in existing:
        namer.get(f)
    for key, rec in manifest["courses"].items():
        if rec.get("platform") != "Canvas" or not rec.get("perusall"):
            continue
        folder = by_key.get(key)
        if not folder:
            folder = namer.get(safe_name(rec.get("title"), 60))
            existing[folder] = {"title": rec.get("title"), "canvas_key": key, "readings": []}
        data = existing[folder]
        data["term"] = rec.get("term", "")
        data["code"] = rec.get("code", "")
        data["canvas_folder"] = rec.get("folder")
        for r in rec["perusall"]:
            mine = find_reading(data, r.get("title"))
            if not mine:
                mine = new_reading(r.get("title"), source="canvas")
                data["readings"].append(mine)
            for k in ("module", "due", "online", "canvas_page"):
                if r.get(k):
                    mine[k] = r[k]
            n_readings += 1
        n_courses += 1
        save_course(root, folder, data)
    build(root)
    return n_courses, n_readings


def add_course(root, title):
    existing = load_courses(root)
    for f, d in existing.items():
        if d.get("title", "").strip().lower() == title.strip().lower():
            return f
    namer = Namer()
    for f in existing:
        namer.get(f)
    folder = namer.get(safe_name(title, 60))
    save_course(root, folder, {"title": title, "readings": []})
    build(root)
    return folder


def add_reading(root, folder, title):
    data = load_courses(root)[folder]
    if not find_reading(data, title):
        data["readings"].append(new_reading(title))
        save_course(root, folder, data)
        build(root)


def _reading(data, title):
    r = find_reading(data, title)
    if r is None:
        r = new_reading(title)
        data["readings"].append(r)
    return r


def _copy_in(root, folder, title, r, paths):
    """Copy files into the reading's folder. Returns {source path: path relative to the course folder}."""
    dest_dir = base(root) / folder / safe_name(title, 50)
    ensure_dir(dest_dir)
    namer = Namer()
    for p in dest_dir.iterdir():
        namer.get(p.name)
    out = {}
    for src in paths:
        src = Path(src)
        if not src.is_file():
            continue
        dest = dest_dir / namer.get(safe_name(src.stem, 60), src.suffix[:10])
        shutil.copy2(lp(src), lp(dest))
        out[src] = posix_rel(dest, base(root) / folder)
        r["files"].append(out[src])
    return out


def attach_files(root, folder, title, paths):
    """Copy files (PDF prints, screenshots, articles) next to a reading. Returns how many were copied."""
    data = load_courses(root)[folder]
    r = _reading(data, title)
    n = len(_copy_in(root, folder, title, r, paths))
    save_course(root, folder, data)
    build(root)
    return n


# --------------------------------------------------------------------------
# Capturing a reading from the capture browser, part by part
# --------------------------------------------------------------------------
# A Perusall assignment can have several parts (documents and YouTube/Vimeo videos), shown one at a time with a
# "Part 1 of 3" pager. Documents are scrolled through and saved as PDFs; videos are kept as links that play in the
# archive's video player (Perusall's player is a YouTube or Vimeo embed).

PARTS_JS = r"""(() => {
  const txt = e => ((e && e.innerText) || '').trim();
  const pager = document.querySelector('.p-paginator-current');
  const m = /Part\s+(\d+)\s+of\s+(\d+)/i.exec(txt(pager));
  const cur = /[?&]part=(\d+)/.exec(location.search);
  const parts = [...document.querySelectorAll('ol.part-selector > li')].map((li, i) => ({
    n: parseInt(txt(li.querySelector('.part-number')), 10) || i + 1,
    title: txt(li.querySelector('.p-card-title')), sub: txt(li.querySelector('.p-card-subtitle'))}));
  return {count: m ? +m[2] : Math.max(1, parts.length), current: m ? +m[1] : (cur ? +cur[1] : 1), parts: parts};
})()"""

CURRENT_PART_JS = r"""(() => { const m = /Part\s+(\d+)\s+of/i.exec(((document.querySelector('.p-paginator-current')
  || {}).innerText) || ''); const u = /[?&]part=(\d+)/.exec(location.search); return m ? +m[1] : (u ? +u[1] : 1); })()"""

GOTO_PART_JS = r"""((n) => {
  const jump = document.querySelector('button[aria-label="Jump to part ' + n + '"]');
  if (jump) { jump.click(); return 'jump'; }
  const page = [...document.querySelectorAll('.p-paginator-page')].find(b => b.innerText.trim() === String(n));
  if (page) { page.click(); return 'page'; }
  const cur = /Part\s+(\d+)\s+of/i.exec((document.querySelector('.p-paginator-current') || {}).innerText || '');
  const btn = document.querySelector(cur && +cur[1] > n ? '.p-paginator-prev' : '.p-paginator-next');
  if (btn && !btn.disabled) { btn.click(); return 'step'; }
  return '';
})(%d)"""

FIND_VIDEO_JS = r"""(() => {
  const f = document.querySelector('.plyr iframe, iframe[id^="youtube-"], iframe[id^="vimeo-"], ' +
    'iframe[src*="youtube.com/embed"], iframe[src*="youtube-nocookie.com/embed"], iframe[src*="player.vimeo.com"]');
  if (f && f.src) return {src: f.src, title: (f.title || '').replace(/^Player for /, '')};
  const v = document.querySelector('.plyr video, video');
  const src = v && (v.currentSrc || v.src);
  return src && /^https?:/.test(src) ? {src: src, title: ''} : null;
})()"""


# Perusall changes the "Part 4 of 4" label and the address before it swaps the content, so a part only counts as open
# when both agree, nothing is loading, and the reading panel has something in it.
READER_JS = r"""(() => {
  const v = document.querySelector('main#viewer');
  const num = (re, t) => { const m = re.exec(t || ''); return m ? +m[1] : null; };
  const big = e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  return {label: num(/Part\s+(\d+)\s+of/i, (document.querySelector('.p-paginator-current') || {}).innerText),
    address: num(/[?&]part=(\d+)/, location.search), reading: /[?&]assignmentId=/.test(location.search),
    loading: [...document.querySelectorAll('.p-progressspinner, .page-loader.loading')].some(big),
    content: !!v && (!!v.querySelector('.page-container, .plyr, iframe, img, canvas, video') || v.innerText.trim().length > 200)};
})()"""


def _wait_part(s, n, rep, seconds=60):
    """Wait until part n (None: whichever is open) is really on screen. Returns False if it doesn't get there."""
    end, good, here = time.time() + seconds, 0, False
    while time.time() < end:
        rep.check()
        st = s.js(READER_JS)
        here = not st["loading"] and (n is None or (st["label"] in (None, n) and st["address"] in (None, n)))
        good = good + 1 if here and st["content"] else 0
        if good >= 2:
            return True
        if n is None and not st["reading"]:
            return True  # some other Perusall page, such as My scores
        time.sleep(0.4)
    if here:
        rep.log("      ! this part is slow to load, so it may be incomplete")
    return here


def _goto_part(s, n, rep):
    for _ in range(60):  # one click, or stepping with Next/Previous when the part isn't listed
        rep.check()
        before = s.js(CURRENT_PART_JS)
        if before == n:
            break
        if not s.js(GOTO_PART_JS % n):
            raise browser.BrowserError("Couldn't open part %d of the reading. Open the reading's "
                                       "Assignment information panel and try again." % n)
        for _ in range(60):
            time.sleep(0.5)
            if s.js(CURRENT_PART_JS) != before:
                break
    if not _wait_part(s, n, rep):
        raise browser.BrowserError("Part %d of the reading didn't load. Check your internet connection and try again." % n)


def _find_video(s, seconds):
    end = time.time() + seconds
    while True:
        v = s.js(FIND_VIDEO_JS)
        if v or time.time() >= end:
            return v
        time.sleep(0.5)


def capture_reading(tab, workdir, name, reporter=None):
    """Save every part of the Perusall reading open in `tab`.

    Returns [{n, title, sub, kind: "document" | "video", pdf: Path, screens, url}] in part order.
    """
    rep = reporter or Reporter()
    s = browser.Session(tab)
    try:
        s.call("Page.bringToFront")
        s.call("Emulation.setFocusEmulationEnabled", enabled=True)  # keep loading even when another window covers it
        rep.step(0, "Waiting for the reading to load…")
        _wait_part(s, None, rep)
        info = s.js(PARTS_JS) or {}
        for k in range(40):  # the list of parts arrives a little later, and its titles after that
            listed = info.get("parts") or []
            if int(info.get("count") or 1) < 2 or (listed and all(p["title"] for p in listed)):
                break
            if not listed and k >= 10:
                break  # the Assignment information panel is closed, so there is no list
            time.sleep(0.5)
            info = s.js(PARTS_JS) or {}
        count, start = int(info.get("count") or 1), int(info.get("current") or 1)
        meta = {p["n"]: p for p in info.get("parts") or []}
        results = []
        for n in range(1, count + 1):
            rep.set_span((n - 1) / count, n / count)
            m = meta.get(n, {})
            title = m.get("title") or (("Part %d" % n) if count > 1 else name)
            sub = m.get("sub") or ""
            rep.step(0, "Part %d of %d: %s" % (n, count, title))
            if count > 1:
                _goto_part(s, n, rep)
            # "Full video" / "Entire document": only look for a player where there is one
            video = None
            if "video" in sub.lower() or s.js("!!document.querySelector('main#viewer .plyr')"):
                video = _find_video(s, 30)
            elif not sub:
                video = _find_video(s, 2)
            if video:
                info_v = media.embed_info(video["src"])
                results.append({"n": n, "title": title if m.get("title") else (video["title"] or title), "sub": sub,
                                "kind": "video", "url": info_v["watch"] if info_v else video["src"]})
                rep.log("      part %d: video \"%s\"" % (n, results[-1]["title"]))
                continue
            # The PDFs go into the reading's own folder, so a part only needs its number and title.
            stem = ("Part %d - %s" % (n, safe_name(title, 48))) if count > 1 else (
                "%s - %s" % (safe_name(name, 45), _dt.date.today().isoformat()))
            dest = Path(workdir) / (stem + ".pdf")
            screens = browser.capture(tab, dest, mode="scroll", reporter=rep)
            results.append({"n": n, "title": title, "sub": sub, "kind": "document", "pdf": dest, "screens": screens})
            rep.log("      part %d: \"%s\" (%d screens)" % (n, title, screens))
        if count > 1 and start != count:
            try:
                _goto_part(s, start, rep)  # leave the reading where the user had it
            except browser.BrowserError:
                pass
        return results
    finally:
        s.close()


def _save_thumb(info, dest):
    """Download a video's thumbnail (YouTube directly, Vimeo through its oEmbed). Returns True if saved."""
    try:
        client = HttpClient({}, set())
        url = info.get("thumb")
        if not url and media.oembed_url(info):
            url = (client.get_json(media.oembed_url(info)) or {}).get("thumbnail_url")
        return bool(url) and bool(client.download(url, dest))
    except Exception:  # no internet or a private video: the card works without a picture
        return False


def save_capture(root, folder, title, results):
    """File a capture_reading() result under the reading: the PDFs, plus the list of parts with the videos."""
    data = load_courses(root)[folder]
    r = _reading(data, title)
    # A new capture of the reading replaces the PDFs of the previous one (files you attached yourself stay).
    previous = [p["file"] for p in r.get("parts") or [] if p.get("file")] + list(r.get("captured") or [])
    if "captured" not in r:  # single-part captures by older versions are only known by their "<reading> - <date>" name
        dated = re.compile(re.escape(safe_name(title, 45)) + r" - [0-9]{4}-[0-9]{2}-[0-9]{2}( ?[(]?[0-9]+[)]?)?[.]pdf$")
        previous += [f for f in r["files"] if dated.match(f.rsplit("/", 1)[-1])]
    for old in dict.fromkeys(previous):
        if old in r["files"]:
            r["files"].remove(old)
        try:
            os.remove(lp(base(root) / folder / old))
        except OSError:
            pass
    copied = _copy_in(root, folder, title, r, [x["pdf"] for x in results if x.get("pdf")])
    r["captured"] = list(copied.values())
    parts = []
    for x in results:
        part = {"n": x["n"], "title": x["title"], "sub": x.get("sub") or "", "kind": x["kind"]}
        if x.get("pdf"):
            part["file"] = copied.get(Path(x["pdf"]))
        if x.get("url"):
            part["url"] = x["url"]
            info = media.embed_info(x["url"])
            if info:
                thumb = base(root) / folder / safe_name(title, 50) / ("%s.jpg" % safe_name(info["key"], 60))
                if (exists(thumb) and file_size(thumb) > 0) or _save_thumb(info, thumb):
                    part["thumb"] = posix_rel(thumb, base(root) / folder)
        parts.append(part)
    r["parts"] = parts if len(parts) > 1 or any(p["kind"] == "video" for p in parts) else []
    save_course(root, folder, data)
    build(root)
    return parts


def set_notes(root, folder, title, text):
    data = load_courses(root)[folder]
    r = find_reading(data, title)
    if r is None:
        r = new_reading(title)
        data["readings"].append(r)
    r["notes"] = text
    r["notes_saved"] = _dt.date.today().isoformat()
    save_course(root, folder, data)
    build(root)


def get_notes(root, folder, title):
    r = find_reading(load_courses(root).get(folder, {"readings": []}), title)
    return (r or {}).get("notes", "")


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------

def _parts_html(parts, d):
    """The reading's parts in Perusall's order: each document's PDF, and a player for each video."""
    out = []
    for p in parts:
        head = "<b>Part %s · %s</b>%s" % (esc(p.get("n")), esc(p.get("title")),
                                         (" <span class='meta'>(%s)</span>" % esc(p["sub"])) if p.get("sub") else "")
        if p.get("kind") == "video" and p.get("url"):
            info = media.embed_info(p["url"]) or {"provider": "other", "embed": p["url"], "watch": p["url"]}
            thumb = d / p["thumb"] if p.get("thumb") and exists(d / p["thumb"]) else None
            out.append("<div class='vitem'><p>🎬 %s</p>%s</div>" % (
                head, media.card_html(info, p.get("title") or "Video", rel_link(thumb, d) if thumb else None)))
            continue
        f = d / p["file"] if p.get("file") else None
        if f and exists(f):
            out.append("<p>📄 %s<br>📎 <a href='%s'>%s</a> <span class='meta'>%s</span></p>"
                       % (head, rel_link(f, d), esc(f.name), esc(human_size(file_size(f)))))
        else:
            out.append("<p>📄 %s <span class='meta'>(not saved)</span></p>" % head)
    return "<div class='parts'>%s</div>" % "".join(out)


def _sorted_readings(data):
    return sorted(data["readings"], key=lambda r: (r.get("title") == SCORES, r.get("due") or "9999", r.get("title") or ""))


def build(root):
    """Write the Perusall pages and register the courses in the archive manifest."""
    root = Path(root)
    courses = load_courses(root)
    records = {}
    for folder, data in courses.items():
        d = base(root) / folder
        ctx = CourseCtx(root, "Perusall", data.get("title") or folder, d)
        ctx.add_nav("home", "Reading list", d / "index.html")
        ctx.add_nav("notes", "My notes & files", d / "notes.html")
        if data.get("canvas_folder"):
            ctx.add_nav("canvas", "Canvas course", root / data["canvas_folder"] / "index.html")
        readings = _sorted_readings(data)

        rows, notes_parts, timeline = [], [], []
        for r in readings:
            anchor = "r%d" % (readings.index(r) + 1)
            parts = r.get("parts") or []
            in_parts = {p.get("file") for p in parts if p.get("file")}
            files = [d / f for f in r.get("files", []) if f not in in_parts]
            n_videos = sum(1 for p in parts if p.get("kind") == "video")
            tags = ""
            if r.get("notes"):
                tags += '<span class="tag ok">my notes</span>'
            if parts:
                tags += '<span class="tag ok">%d parts</span>' % len(parts) if len(parts) > 1 else ""
                if n_videos:
                    tags += '<a class="tag ok" href="notes.html#%s">▶ %d video%s</a>' % (
                        anchor, n_videos, "s" if n_videos > 1 else "")
            if files:
                tags += '<span class="tag ok">%d file%s</span>' % (len(files), "s" if len(files) > 1 else "")
            meta = []
            if r.get("module"):
                meta.append(r["module"])
            if r.get("due"):
                meta.append("Due " + fmt_date(r["due"], False))
            title = r.get("title") or "Untitled"
            links = ['<a href="notes.html#%s">notes</a>' % anchor]
            if r.get("canvas_page"):
                links.append('<a href="%s">Canvas assignment</a>' % rel_link(root / r["canvas_page"], d))
            if title != SCORES:
                links.append('<a href="%s">find it on Google Scholar</a>' % esc(scholar(title)))
            if r.get("online"):
                links.append('<a href="%s">open online</a>' % esc(r["online"]))
            rows.append(item_row("📖" if title != SCORES else "📊",
                                 "<b>%s</b>%s<br><span class='meta'>%s</span>" % (esc(title), tags, " · ".join(links)),
                                 "", esc(" · ".join(meta))))
            if r.get("due") and title != SCORES and not r.get("canvas_page"):  # Canvas already lists those
                timeline.append({"title": title, "due": r["due"], "href": posix_rel(d / "index.html", root),
                                 "score": "", "status": "notes saved" if (r.get("notes") or files) else "",
                                 "kind": "Perusall reading"})

            body = []
            if r.get("notes"):
                body.append('<div class="box content">%s</div>' % esc(r["notes"]).replace("\n", "<br>"))
            if parts:
                body.append(_parts_html(parts, d))
            if files:
                if parts:
                    body.append("<h3>Other files</h3>")
                items = []
                for p in files:
                    if not exists(p):
                        continue
                    href = rel_link(p, d)
                    if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                        items.append('<p><a href="%s"><img src="%s" alt="%s" style="max-width:100%%;border:1px solid var(--line);'
                                     'border-radius:8px"></a></p>' % (href, href, esc(p.name)))
                    else:
                        items.append('<p>📎 <a href="%s">%s</a> <span class="meta">%s</span></p>'
                                     % (href, esc(p.name), esc(human_size(file_size(p)))))
                body.append("".join(items))
            if not body:
                body.append("<p class='meta'>Nothing saved yet. Use the Perusall tab in Course Archiver to attach a "
                            "PDF print of your annotations or paste your comments.</p>")
            notes_parts.append('<h2 id="%s">%s</h2>%s' % (anchor, esc(title), "".join(body)))

        n_saved = sum(1 for r in readings if r.get("notes") or r.get("files"))
        intro = ("<div class='stats'><span><b>%d</b> readings</span><span><b>%d</b> with my notes or files</span></div>"
                 % (len([r for r in readings if r.get("title") != SCORES]), n_saved))
        help_box = ("<p class='box'>Perusall does not let students export readings (they are licensed from "
                    "publishers), so this list keeps every title, with a search link to find the article again later. "
                    "Your own annotations and files are on the <a href='notes.html'>My notes &amp; files</a> page.</p>")
        write_page(root, d / "index.html", ctx.title, intro + help_box + "<ul class='items'>%s</ul>" % "".join(rows),
                   ctx=ctx, kind="Reading list", active="home",
                   subtitle=" · ".join(esc(x) for x in (data.get("code"), data.get("term")) if x))
        write_page(root, d / "notes.html", "My notes & files", "".join(notes_parts) or "<p class='meta'>No readings yet.</p>",
                   ctx=ctx, kind="Perusall notes", active="notes")
        records["perusall:%s" % folder] = {
            "platform": "Perusall", "id": folder, "title": ctx.title, "code": data.get("code", ""),
            "term": data.get("term", ""), "folder": posix_rel(d, root), "grade": "", "teachers": [],
            "counts": {"readings": len([r for r in readings if r.get("title") != SCORES]), "with notes": n_saved},
            "saved": today(), "notes": [], "timeline": timeline,
        }

    def apply(m):
        for k in [k for k, v in m["courses"].items() if v.get("platform") == "Perusall"]:
            del m["courses"][k]
        m["courses"].update(records)

    update_manifest(root, apply)
    from .library import rebuild
    rebuild(root)
    return len(records)

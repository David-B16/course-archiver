"""Perusall: there is no student export or API, so this helper does what can be done reliably.

1. Builds a reading list for every course from your saved Canvas data (Perusall readings are linked from Canvas).
2. Lets you file away what you save by hand (PDF prints of your annotations, screenshots of scores, uploaded
   articles) and paste your own comments, so everything sits next to the right reading in the archive.
"""

import datetime as _dt
import shutil
import urllib.parse
from pathlib import Path

from .core import (Namer, ensure_dir, esc, exists, file_size, fmt_date, human_size, load_manifest, lp, posix_rel,
                   read_json, rel_link, safe_name, today, update_manifest, write_json)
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


def attach_files(root, folder, title, paths):
    """Copy files (PDF prints, screenshots, articles) next to a reading. Returns how many were copied."""
    data = load_courses(root)[folder]
    r = find_reading(data, title)
    if r is None:
        r = new_reading(title)
        data["readings"].append(r)
    dest_dir = base(root) / folder / safe_name(title, 50)
    ensure_dir(dest_dir)
    namer = Namer()
    for p in dest_dir.iterdir():
        namer.get(p.name)
    n = 0
    for src in paths:
        src = Path(src)
        if not src.is_file():
            continue
        name = namer.get(safe_name(src.stem, 60), src.suffix[:10])
        dest = dest_dir / name
        shutil.copy2(lp(src), lp(dest))
        r["files"].append(posix_rel(dest, base(root) / folder))
        n += 1
    save_course(root, folder, data)
    build(root)
    return n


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
            files = [d / f for f in r.get("files", [])]
            tags = ""
            if r.get("notes"):
                tags += '<span class="tag ok">my notes</span>'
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
            if files:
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

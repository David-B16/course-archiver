"""The archive's front door: a home page for all platforms, a timeline of every deadline, offline search and a log."""

import datetime as _dt
import html
import json
import os
import re
from pathlib import Path

from .core import MANIFEST, esc, exists, load_manifest, lp, parse_date, rel_link, strip_tags, write_text
from .pages import PLATFORM_COLORS, write_page

PLATFORMS = ["Canvas", "Coursera", "Perusall"]


def _href(root, rel):
    return rel_link(Path(root) / rel, root)


def _course_cards(root, recs):
    cards = []
    for rec in recs:
        bits = [rec.get("code") or ""]
        if rec.get("grade"):
            bits.append("Grade " + rec["grade"])
        counts = rec.get("counts") or {}
        summary = ", ".join("%s %s" % (v, k) for k, v in counts.items() if v)
        cards.append('<a style="--plat:%s" href="%s"><b>%s</b><span>%s</span><span>%s</span></a>'
                     % (PLATFORM_COLORS.get(rec["platform"], ""), _href(root, rec["folder"] + "/index.html"),
                        esc(rec.get("title")), esc(" · ".join(b for b in bits if b)), esc(summary)))
    return '<div class="cards">%s</div>' % "".join(cards)


def build_home(root, m):
    root = Path(root)
    courses = list(m["courses"].values())
    by_plat = {p: [c for c in courses if c.get("platform") == p] for p in PLATFORMS}
    parts = []
    chips = ["<span><b>%d</b> %s course%s</span>" % (len(v), p, "" if len(v) == 1 else "s") for p, v in by_plat.items() if v]
    deadlines = sum(len(c.get("timeline") or []) for c in courses)
    if deadlines:
        chips.append("<span><b>%d</b> assignments &amp; readings</span>" % deadlines)
    parts.append('<div class="stats">%s</div>' % "".join(chips))

    tools = ['<a href="timeline.html"><b>🗓️ Timeline</b><span>Every assignment and reading by date, with your scores</span></a>',
             '<a href="search.html"><b>🔎 Search</b><span>Find any page, assignment or reading across all courses</span></a>']
    for key in sorted(m.get("extras") or {}):
        x = m["extras"][key]
        tools.append('<a style="--plat:%s" href="%s"><b>%s</b><span>%s</span></a>'
                     % (PLATFORM_COLORS.get(x.get("platform"), ""), _href(root, x["href"]), esc(x["label"]), esc(x.get("platform"))))
    n_notes = sum(len(v or []) for v in (m.get("notes") or {}).values())
    if n_notes:
        tools.append('<a href="log.html"><b>⚠️ Not saved (%d)</b><span>Parts the platforms did not let us save</span></a>' % n_notes)
    parts.append('<div class="cards">%s</div>' % "".join(tools))

    if not courses:
        parts.append("<p class='box'>Nothing saved yet. Use the Course Archiver window to save your Canvas and "
                     "Coursera courses.</p>")
    for p in PLATFORMS:
        recs = by_plat[p]
        if not recs:
            continue
        parts.append('<h2 id="%s">%s</h2>' % (p.lower(), p))
        if p == "Canvas":
            terms = {}
            for r in recs:
                terms.setdefault(r.get("term") or "Other courses", []).append(r)
            order = sorted(terms, key=lambda t: max((r.get("term_start") or "") for r in terms[t]), reverse=True)
            for t in order:
                parts.append("<h3>%s</h3>" % esc(t) + _course_cards(root, sorted(terms[t], key=lambda r: r.get("title") or "")))
        else:
            parts.append(_course_cards(root, sorted(recs, key=lambda r: r.get("title") or "")))

    owner = m.get("owner")
    upd = parse_date(m.get("updated"))
    sub = " · ".join(x for x in (esc(owner) if owner else "", "last updated " + upd.strftime("%d %b %Y") if upd else "") if x)
    write_page(root, root / "index.html", "My Course Archive", "".join(parts), subtitle=sub, index=False)


TIMELINE_JS = """<script>(function(){var s=document.getElementById('f'),b=document.getElementById('tl');
function go(){var v=s.value;b.querySelectorAll('[data-c]').forEach(function(r){r.style.display=(!v||r.dataset.c===v)?'':'none'});
b.querySelectorAll('section').forEach(function(sec){var any=[].some.call(sec.querySelectorAll('[data-c]'),function(r){
return r.style.display!=='none'});sec.style.display=any?'':'none'})}s.addEventListener('change',go);
var n=document.getElementById('now');if(n)n.scrollIntoView({block:'start'})})();</script>"""


def build_timeline(root, m):
    root = Path(root)
    rows = []
    for rec in m["courses"].values():
        for it in rec.get("timeline") or []:
            rows.append((parse_date(it.get("due")), rec, it))
    now = _dt.datetime.now().astimezone()
    dated = sorted([r for r in rows if r[0]], key=lambda r: r[0])
    undated = [r for r in rows if not r[0]]
    courses = sorted({r[1]["title"] for r in rows})
    opts = "".join('<option value="%s">%s</option>' % (esc(c), esc(c)) for c in courses)
    parts = ['<p><label>Course: <select id="f"><option value="">All courses</option>%s</select></label></p>' % opts]
    sections, cur, marked = [], None, False
    for d, rec, it in dated:
        month = d.strftime("%B %Y")
        if month != cur:
            sections.append([month, []])
            cur = month
        anchor = ""
        if not marked and d >= now:
            anchor, marked = ' id="now"', True
        sections[-1][1].append(_tl_row(root, d, rec, it, anchor))
    for month, lst in sections:
        parts.append("<section><h2>%s</h2><ul class='items'>%s</ul></section>" % (esc(month), "".join(lst)))
    if undated:
        parts.append("<section><h2>No due date</h2><ul class='items'>%s</ul></section>"
                     % "".join(_tl_row(root, None, rec, it, "") for _, rec, it in
                               sorted(undated, key=lambda r: (r[1]["title"], r[2].get("title") or ""))))
    if not rows:
        parts.append("<p class='meta'>No dated items yet.</p>")
    write_page(root, root / "timeline.html", "Timeline", '<div id="tl">%s</div>%s' % ("".join(parts), TIMELINE_JS),
               subtitle="Every assignment and Perusall reading across your courses, by due date.", index=False)


def _tl_row(root, d, rec, it, anchor):
    status = it.get("status") or ""
    cls = "warn" if "missing" in status or "late" in status else ("ok" if status in ("graded", "submitted", "notes saved") else "")
    tag = '<span class="tag %s">%s</span>' % (cls, esc(status)) if status else ""
    date = d.strftime("%a %d %b") if d else ""
    return ('<li data-c="%s"%s><span class="ic" style="flex-basis:5.5rem;text-align:left;font-size:.85rem">%s</span>'
            '<span class="grow"><a href="%s">%s</a>%s<br><span class="meta"><span style="color:%s">■</span> %s · %s</span></span>'
            '<span class="meta">%s</span></li>'
            % (esc(rec["title"]), anchor, esc(date), _href(root, it["href"]), esc(it.get("title")), tag,
               PLATFORM_COLORS.get(rec["platform"], ""), esc(rec["title"]), esc(it.get("kind")), esc(it.get("score") or "")))


SEARCH_JS = """<script src="search_index.js"></script><script>(function(){
var idx=window.ARCHIVE_INDEX||[],inp=document.getElementById('q'),out=document.getElementById('res'),
pf=document.getElementById('pf'),info=document.getElementById('info');
function norm(s){return (s||'').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g,'')}
idx.forEach(function(d){d._t=norm(d.t);d._x=norm(d.x);d._c=norm(d.c)});
function escH(s){return s.replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function snip(d,terms){var x=d.x,l=d._x,p=-1;for(var i=0;i<terms.length&&p<0;i++)p=l.indexOf(terms[i]);
if(p<0)return escH(x.slice(0,180));var a=Math.max(0,p-80),s=(a?'…':'')+x.slice(a,a+240)+'…',h=escH(s);
terms.forEach(function(t){if(t.length<2)return;h=h.replace(new RegExp('('+t.replace(/[.*+?^${}()|[\\]\\\\]/g,'\\\\$&')+')','ig'),'<mark>$1</mark>')});return h}
function run(){var q=norm(inp.value).trim(),terms=q.split(/\\s+/).filter(Boolean),plat=pf.value,res=[];
history.replaceState(null,'','?q='+encodeURIComponent(inp.value));
if(!terms.length){out.innerHTML='';info.textContent=idx.length+' pages can be searched.';return}
idx.forEach(function(d){if(plat&&d.p!==plat)return;var sc=0;for(var i=0;i<terms.length;i++){var t=terms[i],
inT=d._t.indexOf(t)>=0,inC=d._c.indexOf(t)>=0,inX=d._x.indexOf(t)>=0;if(!inT&&!inX&&!inC)return;
sc+=(inT?10:0)+(inC?2:0)+(inX?1:0)}if(d._t===q)sc+=20;res.push([sc,d])});
res.sort(function(a,b){return b[0]-a[0]});info.textContent=res.length+' result'+(res.length===1?'':'s');
out.innerHTML=res.slice(0,200).map(function(r){var d=r[1];return '<li><span class="grow"><a href="'+d.u+'">'+
escH(d.t)+'</a><span class="tag">'+escH(d.k)+'</span><br><span class="meta">'+escH(d.p)+(d.c?' · '+escH(d.c):'')+
'</span><br><span style="font-size:.92rem">'+snip(d,terms)+'</span></span></li>'}).join('')}
var q0=new URLSearchParams(location.search).get('q');if(q0)inp.value=q0;
inp.addEventListener('input',run);pf.addEventListener('change',run);run();inp.focus()})();</script>"""


def build_search(root):
    root = Path(root)
    entries = []
    meta_re = re.compile(r'<meta name="archive-(platform|course|kind)" content="([^"]*)">')
    for dirpath, dirnames, filenames in os.walk(lp(root)):
        dirnames[:] = [d for d in dirnames if d not in ("_raw_data", "media", "files")]
        for fn in filenames:
            if not fn.endswith(".html"):
                continue
            full = os.path.join(dirpath, fn)
            try:
                with open(full, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            metas = dict(meta_re.findall(text[:6000]))
            if not metas.get("kind"):
                continue
            title_m = re.search(r"<h1>(.*?)</h1>", text, re.S)
            body = text.split('<div class="body">', 1)[-1].split("</main>", 1)[0].split('<nav class="pager">', 1)[0]
            rel = os.path.relpath(full.replace("\\\\?\\", ""), str(root)).replace(os.sep, "/")
            entries.append({"t": html.unescape(strip_tags(title_m.group(1))) if title_m else fn[:-5],
                            "c": html.unescape(metas.get("course", "")), "p": metas.get("platform", ""),
                            "k": metas.get("kind", ""), "u": rel_link(root / rel, root), "x": strip_tags(body)[:4000]})
    write_text(root / "search_index.js", "window.ARCHIVE_INDEX=" + json.dumps(entries, ensure_ascii=False) + ";")
    opts = "".join('<option value="%s">%s</option>' % (p, p) for p in PLATFORMS)
    body = ('<p><input id="q" type="search" placeholder="Type to search…" style="width:100%%;padding:.6rem .8rem;'
            'font:inherit;border:1px solid var(--line);border-radius:8px;background:var(--soft);color:var(--fg)"></p>'
            '<p><select id="pf"><option value="">All platforms</option>%s</select> <span class="meta" id="info"></span></p>'
            '<ul class="items" id="res"></ul>%s' % (opts, SEARCH_JS))
    write_page(root, root / "search.html", "Search", body, index=False)
    return len(entries)


def build_log(root, m):
    parts = []
    for plat, notes in (m.get("notes") or {}).items():
        if notes:
            parts.append("<h2>%s</h2><ul>%s</ul>" % (esc(plat), "".join("<li>%s</li>" % esc(n) for n in notes)))
    intro = ("<p class='box'>These parts could not be saved, usually because the instructor hid them from students "
             "or the platform does not allow it. Everything else was saved.</p>")
    write_page(root, Path(root) / "log.html", "Not saved", intro + ("".join(parts) or "<p>No problems.</p>"), index=False)
    lines = []
    for plat, notes in (m.get("notes") or {}).items():
        lines += ["[%s] %s" % (plat, n) for n in notes or []]
    write_text(Path(root) / "export_log.txt", "\n".join(lines) or "No problems.")


def rebuild(root):
    """Rebuild every archive-wide page from the manifest. Safe to call any time."""
    root = Path(root)
    m = load_manifest(root)
    build_home(root, m)
    build_timeline(root, m)
    build_log(root, m)
    write_viewer(root)
    return build_search(root)


WIN_VIEWER = """@echo off
rem Opens your course archive in the browser (needed for YouTube videos). Keep this window open while browsing.
cd /d "%~dp0"
where py >nul 2>nul && (py view_archive.py & exit /b 0)
where python >nul 2>nul && (python view_archive.py & exit /b 0)
echo Python is not installed, so the archive opens straight from disk instead (YouTube videos won't play inside it).
start "" "index.html"
pause
"""

MAC_VIEWER = """#!/bin/sh
# Opens your course archive in the browser (needed for YouTube videos). Keep this window open while browsing.
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then exec python3 view_archive.py; fi
open index.html
"""


def write_viewer(root):
    """Put a small 'View archive' launcher in the archive, so it can be served locally (YouTube needs that)."""
    root = Path(root)
    src = Path(__file__).with_name("server.py")
    try:
        code = src.read_text(encoding="utf-8")
        write_text(root / "view_archive.py", code)
        with open(lp(root / "View archive (Windows).bat"), "w", encoding="utf-8", newline="\r\n") as f:
            f.write(WIN_VIEWER)
        mac = root / "View archive (Mac).command"
        with open(lp(mac), "w", encoding="utf-8", newline="\n") as f:
            f.write(MAC_VIEWER)
        try:
            os.chmod(lp(mac), 0o755)
        except OSError:
            pass
    except OSError:
        pass  # a read-only copy of the archive still works from disk


def has_archive(root):
    return exists(Path(root) / MANIFEST)

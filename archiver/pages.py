"""The look of every archive page: one template with a top bar, search box, course sidebar and prev/next links."""

from pathlib import Path

from .core import esc, rel_link, today, write_text
from .media import VIDEO_JS, needs_js

PLATFORM_COLORS = {"Canvas": "#c8432b", "Coursera": "#1f5fd1", "Perusall": "#14857f"}

CSS = """
:root{--fg:#1d2329;--muted:#5f6b76;--line:#dfe3e8;--bg:#fff;--soft:#f5f7f9;--panel:#fff;--accent:#1f5fd1;
--ok:#1d7a3e;--warn:#a45500;--chip:#eef2f6;--side:#f8f9fb;--shadow:0 1px 2px rgba(0,0,0,.06)}
@media (prefers-color-scheme: dark){:root{--fg:#e6edf3;--muted:#9aa5b1;--line:#2d343c;--bg:#0f1318;--soft:#161b22;
--panel:#12171d;--accent:#6aa5ff;--ok:#5cc982;--warn:#f0a35a;--chip:#1e252e;--side:#12171d;--shadow:none}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:var(--fg);
background:var(--bg);line-height:1.6;font-size:16px}
a{color:var(--accent)}
.bar{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:1rem;padding:.55rem 1.1rem;
background:var(--panel);border-bottom:1px solid var(--line)}
.brand{font-weight:700;text-decoration:none;color:var(--fg);white-space:nowrap}
.brand::before{content:"";display:inline-block;width:.7rem;height:.7rem;border-radius:3px;margin-right:.5rem;
background:var(--plat,var(--accent))}
.bar form{margin-left:auto;flex:0 1 340px}
.bar input{width:100%;padding:.4rem .7rem;border:1px solid var(--line);border-radius:6px;background:var(--soft);
color:var(--fg);font:inherit;font-size:.92rem}
.wrap{display:flex;max-width:1240px;margin:0 auto}
.side{flex:0 0 230px;padding:1.2rem .8rem 2rem 1.1rem;border-right:1px solid var(--line);background:var(--side);
min-height:calc(100vh - 50px)}
.side .ct{font-size:.8rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);margin:0 0 .6rem .5rem;
line-height:1.3}
.side a{display:block;padding:.35rem .55rem;border-radius:6px;text-decoration:none;color:var(--fg);font-size:.94rem;
line-height:1.35;margin-bottom:1px}
.side a:hover{background:var(--chip)}
.side a.on{background:var(--chip);font-weight:600;box-shadow:inset 3px 0 0 var(--plat,var(--accent))}
main{flex:1;min-width:0;padding:1.3rem 2rem 4rem;max-width:960px}
.crumbs{font-size:.86rem;color:var(--muted);margin-bottom:.4rem}
.crumbs a{text-decoration:none;color:var(--muted)}
.crumbs a:hover{color:var(--accent)}
h1{font-size:1.75rem;line-height:1.25;margin:.1rem 0 .4rem}
h2{font-size:1.22rem;margin:2rem 0 .7rem;padding-bottom:.3rem;border-bottom:1px solid var(--line)}
h3{font-size:1.05rem;margin:1.4rem 0 .5rem}
.sub{color:var(--muted);margin:0 0 1.2rem}
.meta{color:var(--muted);font-size:.88rem}
.box{background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:1rem 1.15rem;margin:1rem 0}
.content{overflow-wrap:anywhere}
.content img,.content video{max-width:100%;height:auto}
.content table{border-collapse:collapse;max-width:100%}
.content td,.content th{border:1px solid var(--line);padding:.3rem .5rem}
.content iframe{max-width:100%}
pre{background:var(--soft);border:1px solid var(--line);border-radius:6px;padding:.7rem;overflow:auto}
table.grid{border-collapse:collapse;width:100%;font-size:.93rem;margin:.5rem 0}
table.grid th,table.grid td{border-bottom:1px solid var(--line);padding:.5rem .55rem;text-align:left;vertical-align:top}
table.grid th{font-size:.8rem;text-transform:uppercase;letter-spacing:.03em;color:var(--muted);font-weight:600}
table.grid td.num,table.grid th.num{text-align:right;white-space:nowrap}
ul.items{list-style:none;padding-left:0;margin:.3rem 0}
ul.items li{display:flex;gap:.6rem;align-items:baseline;padding:.5rem .3rem;border-bottom:1px solid var(--line)}
ul.items li .grow{flex:1;min-width:0}
ul.items li.head{font-weight:600;border-bottom:none;padding-top:1rem}
.ic{flex:0 0 1.4rem;text-align:center;color:var(--muted)}
.tag{display:inline-block;font-size:.74rem;border:1px solid var(--line);border-radius:999px;padding:0 .5rem;
margin-left:.35rem;color:var(--muted);white-space:nowrap;line-height:1.5;vertical-align:1px}
.tag.ok{color:var(--ok);border-color:currentColor}
.tag.warn{color:var(--warn);border-color:currentColor}
.entry{border-left:3px solid var(--line);padding:.35rem 0 .35rem .9rem;margin:.9rem 0}
.entry .entry{margin-left:.5rem}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:.75rem;margin:.6rem 0 1rem}
.cards a{display:block;border:1px solid var(--line);border-radius:10px;padding:.85rem .95rem;text-decoration:none;
background:var(--panel);box-shadow:var(--shadow);border-top:3px solid var(--plat,var(--accent))}
.cards a:hover{border-color:var(--accent)}
.cards a b{display:block;color:var(--fg);line-height:1.35}
.cards a span{display:block;color:var(--muted);font-size:.84rem;margin-top:.2rem}
.stats{display:flex;flex-wrap:wrap;gap:.5rem;margin:.6rem 0 1rem}
.stats span{background:var(--chip);border-radius:8px;padding:.3rem .7rem;font-size:.88rem}
.stats b{font-size:1rem}
details.mod{border:1px solid var(--line);border-radius:10px;margin:.8rem 0;background:var(--panel)}
details.mod>summary{cursor:pointer;padding:.7rem 1rem;font-weight:600;background:var(--soft);border-radius:10px;
list-style-position:inside}
details.mod[open]>summary{border-bottom:1px solid var(--line);border-radius:10px 10px 0 0}
details.mod>ul.items,details.mod>div{padding:0 1rem .4rem}
.pager{display:flex;justify-content:space-between;gap:1rem;margin-top:3rem;padding-top:1rem;
border-top:1px solid var(--line)}
.pager a{text-decoration:none;max-width:48%;font-size:.93rem}
.pager a small{display:block;color:var(--muted);font-size:.78rem;text-transform:uppercase;letter-spacing:.04em}
.pager .nx{text-align:right;margin-left:auto}
.warn{color:var(--warn)}
footer{max-width:1240px;margin:0 auto;padding:1.5rem 1.1rem 2.5rem;color:var(--muted);font-size:.82rem;
border-top:1px solid var(--line)}
.player{background:#000;border-radius:10px;overflow:hidden}
.player video{display:block;width:100%;max-height:70vh}
.cap{min-height:2.6em;padding:.4rem .8rem;color:#fff;background:#111;text-align:center;font-size:1rem}
.transcript{max-height:24rem;overflow:auto;border:1px solid var(--line);border-radius:10px;padding:.8rem 1rem;
background:var(--soft);line-height:1.8}
.transcript span{cursor:pointer;border-radius:3px}
.transcript span:hover{background:var(--chip)}
.transcript span.now{background:#ffe58a;color:#111}
mark{background:#ffe58a;color:#111;border-radius:2px}
.vp{margin:1rem 0}
.player.audio{background:none}.player.audio audio{width:100%}
details.tx{margin-top:.6rem}details.tx>summary{cursor:pointer;font-weight:600;margin-bottom:.4rem}
.vcard{max-width:640px;margin:1rem 0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--panel)}
.vitem{margin:1.2rem 0 1.6rem;padding:.2rem .1rem;scroll-margin-top:5rem}.vitem h3{margin:.2rem 0}.vitem .vcard,.vitem .vp{margin-top:.5rem}
.hl{outline:3px solid var(--accent);outline-offset:6px;border-radius:10px}
.vplay{position:relative;display:block;width:100%;aspect-ratio:16/9;padding:0;border:0;background:#111;cursor:pointer}
.vplay img{width:100%;height:100%;object-fit:cover;display:block}
.vnone{display:flex;align-items:center;justify-content:center;height:100%;color:#bbb;font-size:1.1rem}
.vbtn{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);width:4.2rem;height:3rem;border-radius:12px;
background:rgba(0,0,0,.72);color:#fff;font-size:1.4rem;line-height:3rem;text-align:center}
.vplay:hover .vbtn{background:#c4302b}
.vframe{display:block;width:100%;aspect-ratio:16/9;border:0}
.vmeta{padding:.55rem .8rem;font-size:.9rem}.vmeta b{display:block}.vmeta span{color:var(--muted)}
.vwarn{margin:0;padding:.5rem .8rem;background:var(--soft);font-size:.88rem;border-top:1px solid var(--line)}
@media (max-width:820px){.wrap{display:block}.side{min-height:0;border-right:0;border-bottom:1px solid var(--line);
padding:.6rem 1rem;display:flex;flex-wrap:wrap;gap:.2rem}.side .ct{width:100%;margin:.2rem 0}
.side a{display:inline-block}main{padding:1rem 1rem 3rem}.bar form{flex-basis:50%}}
@media print{.bar,.side,.pager,footer{display:none}main{padding:0}}
"""


class CourseCtx:
    """What every page of one course shares: its folder, title and sidebar links."""

    def __init__(self, root, platform, title, folder):
        self.root = Path(root)
        self.platform = platform
        self.title = title
        self.dir = Path(folder)
        self.nav = []  # (key, label, Path)

    def add_nav(self, key, label, path):
        self.nav.append((key, label, Path(path)))


def render(root, path, title, body, ctx=None, kind="", active=None, crumbs=(), pager=None,
           subtitle="", platform=None, index=True):
    """Return the full HTML for one archive page.

    root: archive root folder; path: where this page will be written.
    crumbs: extra (label, Path) items shown after the course in the breadcrumb.
    pager: (prev, next), each None or (label, Path).
    index=False keeps the page out of the search index.
    """
    root = Path(root)
    here = Path(path).parent
    platform = platform or (ctx.platform if ctx else "")
    color = PLATFORM_COLORS.get(platform, "")
    home = rel_link(root / "index.html", here)

    trail = [("Archive", root / "index.html")]
    if platform:
        trail.append((platform, root / "index.html"))
    if ctx and Path(path) != ctx.dir / "index.html":
        trail.append((ctx.title, ctx.dir / "index.html"))
    trail += list(crumbs)
    if len(trail) == 1 and Path(path) == root / "index.html":
        trail = []
    crumb_html = " › ".join(
        '<a href="%s%s">%s</a>' % (rel_link(p, here), ("#" + platform.lower()) if lbl == platform else "", esc(lbl))
        for lbl, p in trail)

    side = ""
    if ctx and ctx.nav:
        links = "".join(
            '<a%s href="%s">%s</a>' % (' class="on"' if key == active else "", rel_link(p, here), esc(lbl))
            for key, lbl, p in ctx.nav)
        side = '<aside class="side"><p class="ct">%s</p>%s</aside>' % (esc(ctx.title), links)

    pager_html = ""
    if pager and (pager[0] or pager[1]):
        prev, nxt = pager
        a = ('<a href="%s"><small>‹ Previous</small>%s</a>' % (rel_link(prev[1], here), esc(prev[0]))) if prev else "<span></span>"
        b = ('<a class="nx" href="%s"><small>Next ›</small>%s</a>' % (rel_link(nxt[1], here), esc(nxt[0]))) if nxt else ""
        pager_html = '<nav class="pager">%s%s</nav>' % (a, b)

    metas = ""
    if index:
        metas = ('<meta name="archive-platform" content="%s"><meta name="archive-course" content="%s">'
                 '<meta name="archive-kind" content="%s">' % (esc(platform), esc(ctx.title if ctx else ""), esc(kind)))
    full_title = title if not ctx or title == ctx.title else "%s · %s" % (title, ctx.title)
    style = ":root{--plat:%s}" % color if color else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>%s</title>%s<style>%s%s</style></head><body>"
        '<header class="bar"><a class="brand" href="%s">My Course Archive</a>'
        '<form action="%s"><input type="search" name="q" placeholder="Search all saved courses…" '
        'aria-label="Search"></form></header>'
        '<div class="wrap">%s<main><nav class="crumbs">%s</nav><h1>%s</h1>%s<div class="body">%s</div>%s</main></div>'
        "<footer>Saved %s%s with Course Archiver. This is your personal offline copy.</footer>%s"
        "</body></html>"
    ) % (esc(full_title), metas, CSS, style, home, rel_link(root / "search.html", here), side, crumb_html,
         esc(title), ('<p class="sub">%s</p>' % subtitle) if subtitle else "", body, pager_html,
         ("from " + esc(platform) + " ") if platform else "", "on " + today(), VIDEO_JS if needs_js(body) else "")


def write_page(root, path, title, body, **kw):
    write_text(path, render(root, path, title, body, **kw))


def item_row(icon, title_html, tags="", meta=""):
    return ('<li><span class="ic">%s</span><span class="grow">%s%s</span>%s</li>'
            % (icon, title_html, tags, ('<span class="meta">%s</span>' % meta) if meta else ""))


def link_or_text(label, target, here):
    if target:
        return '<a href="%s">%s</a>' % (rel_link(target, here), esc(label))
    return esc(label)

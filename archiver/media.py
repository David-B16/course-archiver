"""Videos in the archive: a built-in player for downloaded videos and player cards for YouTube, Vimeo and others.

Downloaded videos (Coursera lectures, videos uploaded to Canvas) play offline in an HTML5 player with captions
and a clickable transcript. Embedded videos from YouTube, Vimeo, Loom, Google Drive and similar sites are
streamed, so they need the internet: each becomes a card with a saved thumbnail and title that plays in the
page when clicked. YouTube refuses to play inside pages opened straight from disk (file://), so open the archive
with "View archive" (or the app's "Open my archive"), which serves it from this computer.
"""

import re
import urllib.parse

from .core import esc, strip_tags

VIDEO_EXT = {".mp4", ".m4v", ".webm", ".mov", ".ogv"}
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".oga", ".aac"}

# Sites whose iframes are video players, even when we can't make a thumbnail for them.
GENERIC_HOSTS = ("kaltura", "panopto", "wistia", "dailymotion", "ted.com", "vidyard", "brightcove", "mediaspace",
                 "stream.microsoft", "sharepoint.com", "box.com/embed", "screencast", "vidgrid", "echo360")

PROVIDER_NAMES = {"youtube": "YouTube", "vimeo": "Vimeo", "loom": "Loom", "gdrive": "Google Drive", "other": "Video"}


def embed_info(url):
    """Recognise a video URL. Returns {provider, id, embed, watch, key} or None."""
    if not url:
        return None
    u = url.strip()
    if u.startswith("//"):
        u = "https:" + u
    p = urllib.parse.urlparse(u)
    host = p.netloc.lower()
    path = p.path
    q = urllib.parse.parse_qs(p.query)
    vid = None
    if "youtube.com" in host or "youtube-nocookie.com" in host or host.endswith("youtu.be"):
        if host.endswith("youtu.be"):
            vid = path.strip("/").split("/")[0]
        else:
            m = re.match(r"/(?:embed|shorts|live|v)/([\w-]{6,})", path)
            vid = m.group(1) if m else (q.get("v") or [None])[0]
        if vid and re.fullmatch(r"[\w-]{6,20}", vid):
            start = (q.get("start") or q.get("t") or [""])[0]
            start = re.sub(r"\D", "", start) if start else ""
            return {"provider": "youtube", "id": vid, "key": "youtube-" + vid,
                    "embed": "https://www.youtube.com/embed/%s?autoplay=1&rel=0%s" % (vid, "&start=" + start if start else ""),
                    "watch": "https://www.youtube.com/watch?v=%s%s" % (vid, "&t=" + start if start else ""),
                    "thumb": "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid}
    if "vimeo.com" in host:
        m = re.match(r"/(?:video/)?(\d+)(?:/(\w+))?", path)
        if m:
            vid = m.group(1)
            h = (q.get("h") or [m.group(2)])[0]
            h = h if h and re.fullmatch(r"[0-9a-f]{6,}", h) else None
            return {"provider": "vimeo", "id": vid, "key": "vimeo-" + vid,
                    "embed": "https://player.vimeo.com/video/%s?autoplay=1%s" % (vid, "&h=" + h if h else ""),
                    "watch": "https://vimeo.com/%s%s" % (vid, "/" + h if h else ""), "thumb": None}
    if "loom.com" in host:
        m = re.match(r"/(?:embed|share)/([0-9a-f]{16,})", path)
        if m:
            vid = m.group(1)
            return {"provider": "loom", "id": vid, "key": "loom-" + vid, "embed": "https://www.loom.com/embed/" + vid,
                    "watch": "https://www.loom.com/share/" + vid, "thumb": None}
    if host == "drive.google.com":
        m = re.match(r"/file/d/([\w-]{10,})", path)
        if m:
            vid = m.group(1)
            return {"provider": "gdrive", "id": vid, "key": "gdrive-" + vid,
                    "embed": "https://drive.google.com/file/d/%s/preview" % vid,
                    "watch": "https://drive.google.com/file/d/%s/view" % vid, "thumb": None}
    return None


def generic_embed(url):
    """An iframe from a known video host we can't parse further: keep it as a playable card."""
    if url and any(h in url.lower() for h in GENERIC_HOSTS):
        u = "https:" + url if url.startswith("//") else url
        return {"provider": "other", "id": u, "key": "other-" + re.sub(r"\W+", "-", u)[-60:], "embed": u, "watch": u,
                "thumb": None}
    return None


def oembed_url(info):
    if info["provider"] == "youtube":
        return "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(info["watch"], safe="")
    if info["provider"] == "vimeo":
        return "https://vimeo.com/api/oembed.json?url=" + urllib.parse.quote(info["watch"], safe="")
    return None


def card_html(info, title, thumb_href=None, anchor=None):
    name = PROVIDER_NAMES.get(info["provider"], "Video")
    img = ('<img src="%s" alt="" loading="lazy">' % esc(thumb_href)) if thumb_href else '<span class="vnone">%s</span>' % esc(name)
    return ('<div class="vcard"%s data-embed="%s" data-provider="%s">'
            '<button type="button" class="vplay" aria-label="Play %s">%s<span class="vbtn">▶</span></button>'
            '<div class="vmeta"><b>%s</b><span>%s · <a href="%s" target="_blank" rel="noopener">open on %s ↗</a></span></div></div>'
            % ((' id="%s"' % esc(anchor)) if anchor else "", esc(info["embed"]), esc(info["provider"]), esc(title), img,
               esc(title), esc(name), esc(info["watch"]), esc(name if info["provider"] != "other" else "the site")))


def player_html(src_href, cues=None, kind="video", poster=None):
    """An offline player. cues: [(start, end, text)] for captions and a clickable transcript."""
    tag = "audio" if kind == "audio" else "video"
    out = ['<div class="vp"><div class="player%s"><%s controls preload="metadata" src="%s"%s></%s>'
           % (" audio" if tag == "audio" else "", tag, esc(src_href), (' poster="%s"' % esc(poster)) if poster else "", tag)]
    if cues and tag == "video":
        out.append('<div class="cap"></div>')
    out.append("</div>")
    if cues:
        out.append('<details class="tx" open><summary>Transcript <span class="meta">(click a sentence to jump there)'
                   '</span></summary>%s</details>' % transcript_html(cues))
    out.append("</div>")
    return "".join(out)


def transcript_html(cues):
    paras, cur = [], []
    for s, e, t in cues:
        cur.append('<span data-s="%.2f" data-e="%.2f">%s</span>' % (s, e, esc(t)))
        if len(cur) >= 6 and t.rstrip().endswith((".", "?", "!")):
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    return '<div class="transcript">%s</div>' % "".join("<p>%s</p>" % p for p in paras)


def _ts(x):
    secs = 0.0
    for part in x.strip().replace(",", ".").split(":"):
        try:
            secs = secs * 60 + float(part)
        except ValueError:
            return 0.0
    return secs


def parse_vtt(text):
    """Cues from WebVTT or SRT subtitles: [(start, end, text)]."""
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


# One script for every page with videos: wires players to their transcripts and loads embeds on click.
VIDEO_JS = r"""<script>(function(){
document.querySelectorAll('.vp').forEach(function(vp){var v=vp.querySelector('video'),c=vp.querySelector('.cap'),
t=vp.querySelector('.transcript');if(!v||!t)return;var s=[].slice.call(t.querySelectorAll('span')),cur=null;
t.addEventListener('click',function(e){var x=e.target.closest('span');if(x){v.currentTime=+x.dataset.s;v.play();}});
v.addEventListener('timeupdate',function(){var ti=v.currentTime,f=null;for(var i=0;i<s.length;i++){
if(+s[i].dataset.s<=ti&&ti<+s[i].dataset.e){f=s[i];break;}}if(f===cur)return;if(cur)cur.classList.remove('now');
cur=f;if(c)c.textContent=f?f.textContent:'';if(f){f.classList.add('now');var r=t.getBoundingClientRect(),
q=f.getBoundingClientRect();if(q.top<r.top||q.bottom>r.bottom)t.scrollTop+=q.top-r.top-40;}});});
document.querySelectorAll('.vcard').forEach(function(card){var b=card.querySelector('.vplay');if(!b)return;
b.addEventListener('click',function(){
if(location.protocol==='file:'&&card.dataset.provider==='youtube'){if(card.querySelector('.vwarn'))return;
var w=document.createElement('p');w.className='vwarn';w.innerHTML='YouTube only plays inside the archive when it is '+
'opened with <b>View archive</b> (or <b>Open my archive</b> in Course Archiver). For now, use the '+
'<b>open on YouTube</b> link.';card.appendChild(w);return;}
var f=document.createElement('iframe');f.src=card.dataset.embed;f.allow='autoplay; encrypted-media; fullscreen; picture-in-picture';
f.allowFullscreen=true;f.className='vframe';b.replaceWith(f);});});
if(location.hash){var h=document.getElementById(location.hash.slice(1));if(h&&(h.classList.contains('vcard')||h.classList.contains('vitem')))h.classList.add('hl');}
})();</script>"""


def needs_js(body):
    return 'class="vcard"' in body or 'class="vp"' in body

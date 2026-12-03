#!/usr/bin/env python3
"""
make_lobby.py - builds the TERMINUS ARCADE lobby page for the games server.

It looks at every game folder (any folder with an index.html), reads each
game's title, description, icon and colour from its own page, and writes an
index.html lobby next to them. Re-run it after adding a game.

  sudo python3 make_lobby.py              # finds the 'games' container's folder by itself
  sudo python3 make_lobby.py /path/to/games

Extra links (games that run on their own port, like Dusty Gulch) and the
lobby's title live in lobby.json in the games folder - made on first run.
Python standard library only.
"""
import base64
import colorsys
import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

CONTAINER = os.environ.get("LOBBY_CONTAINER", "games")
WEBROOT = "/usr/share/nginx/html"
MARK = "<!-- built by make_lobby.py -->"
DEFAULT_CFG = {
    "title": "TERMINUS ARCADE",
    "tagline": "insert coin \u00b7 pick a game",
    "extras": [
        {"name": "Dusty Gulch", "port": 8080, "path": "/",
         "description": "Wild West showdowns, live on Terminus.", "color": "#ffb13d",
         "icon": "", "logo": "gulch"}
    ],
    "hide": [],
}


def sh(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout.strip()


def find_games_dir():
    """The host folder mounted into the games container, or None."""
    code, out = sh(["docker", "inspect", "-f",
                    '{{range .Mounts}}{{.Source}}|{{.Destination}}{{"\\n"}}{{end}}', CONTAINER])
    if code != 0:
        return None
    for line in out.splitlines():
        src, _, dst = line.partition("|")
        if dst.rstrip("/") == WEBROOT and os.path.isdir(src):
            return src
    return None


def read(path, limit=400_000):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def attr(tag, name):
    m = re.search(r'\b%s\s*=\s*("([^"]*)"|\'([^\']*)\'|([^\s>]+))' % name, tag, re.I)
    if not m:
        return None
    return html.unescape(m.group(2) or m.group(3) or m.group(4) or "")


def meta(page, key):
    for tag in re.findall(r"<meta\b[^>]*>", page, re.I):
        if (attr(tag, "name") or attr(tag, "property") or "").lower() == key:
            return attr(tag, "content")
    return None


def data_uri(path, max_bytes=300_000):
    """Embed small icons so the lobby is one file."""
    try:
        if os.path.getsize(path) > max_bytes:
            return None
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    mt = mimetypes.guess_type(path)[0] or "image/png"
    return "data:%s;base64,%s" % (mt, base64.b64encode(raw).decode())


def game_info(root, folder):
    gdir = os.path.join(root, folder)
    page = read(os.path.join(gdir, "index.html"))
    info = {"folder": folder, "name": None, "desc": None, "icon": None, "color": None}

    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
    if m:
        info["name"] = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    info["desc"] = meta(page, "description") or meta(page, "og:description")
    info["color"] = meta(page, "theme-color")

    # web app manifest: name, colour, icons
    icons = []
    for tag in re.findall(r"<link\b[^>]*>", page, re.I):
        rel = (attr(tag, "rel") or "").lower()
        href = attr(tag, "href")
        if not href or href.startswith(("http:", "https:", "//", "data:")):
            continue
        if "manifest" in rel:
            try:
                man = json.loads(read(os.path.join(gdir, href.lstrip("./"))))
            except ValueError:
                man = {}
            info["name"] = info["name"] or man.get("name") or man.get("short_name")
            info["desc"] = info["desc"] or man.get("description")
            info["color"] = info["color"] or man.get("theme_color")
            for ic in man.get("icons", []):
                size = max([int(x) for x in re.findall(r"\d+", ic.get("sizes", "0"))] or [0])
                icons.append((size, ic.get("src", "")))
        elif "icon" in rel:
            size = max([int(x) for x in re.findall(r"\d+", attr(tag, "sizes") or "")] or
                       [180 if "apple" in rel else 32])
            icons.append((size, href))
    for fn in ("icon.png", "icon.svg", "logo.png", "apple-touch-icon.png", "favicon.png", "favicon.ico"):
        if os.path.exists(os.path.join(gdir, fn)):
            icons.append((64 if fn != "favicon.ico" else 16, fn))
    for size, src in sorted(icons, key=lambda x: -x[0]):
        p = os.path.join(gdir, src.split("?")[0].lstrip("./"))
        uri = data_uri(p)
        if uri:
            info["icon"] = uri
            break

    for fn in ("logo.svg", "logo.png", "logo.webp"):
        uri = data_uri(os.path.join(gdir, fn), max_bytes=600_000)
        if uri:
            info["logo"] = uri
            break
    if not info["name"]:
        info["name"] = re.sub(r"[-_]+", " ", folder).strip().title()
    return info


def hue_color(text):
    h = int(hashlib.md5(text.encode()).hexdigest()[:4], 16) / 65535
    r, g, b = colorsys.hls_to_rgb(h, 0.6, 0.95)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


def rgb(hexc):
    h = hexc.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgba(hexc, a):
    r, g, b = rgb(hexc)
    return "rgba(%d,%d,%d,%.2f)" % (r, g, b, a)


def neon_color(c):
    """Push a colour bright and saturated enough to read as neon on black."""
    r, g, b = (x / 255 for x in rgb(c))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb(h, min(max(l, 0.55), 0.68), max(s, 0.85))
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


# ------------------------------------------------------------ neon logos
# Hand-made neon signs for the games we know. Every stroke is a "glass tube";
# the CSS gives them their glow. Matched by name (see LOGO_MATCH).
LOGO_POND = """
<svg viewBox="0 0 260 130" class="neon-svg" aria-hidden="true">
  <g fill="none" stroke-linecap="round" stroke-linejoin="round">
    <path class="tube c1" stroke-width="4" d="M62 10 C62 10 26 56 26 80 A36 36 0 0 0 98 80 C98 56 62 10 62 10 Z"/>
    <g class="swim1">
      <ellipse class="tube c2" stroke-width="2.5" cx="52" cy="78" rx="13" ry="7" transform="rotate(-20 52 78)"/>
      <path class="tube c2" stroke-width="1.6" d="M40 70 l-6 -4 M44 66 l-4 -6 M60 86 l5 5 M64 82 l6 3"/>
    </g>
    <g class="swim2">
      <path class="tube c3" stroke-width="2.5" d="M74 58 c6 -4 13 1 11 7 c4 3 1 10 -5 9 c-3 5 -11 3 -10 -3 c-6 -2 -4 -11 4 -13 z"/>
      <circle class="tube c3" stroke-width="2" cx="78" cy="66" r="2.2"/>
    </g>
    <circle class="tube c4 blip" stroke-width="2" cx="74" cy="96" r="4"/>
    <circle class="tube c4 blip d2" stroke-width="2" cx="44" cy="100" r="2.5"/>
    <path class="tube c1" stroke-width="2.5" d="M44 34 q-8 14 -10 24" opacity=".8"/>
  </g>
  <g class="neon-text">
    <text x="112" y="62" class="t c1" font-size="38">POND</text>
    <text x="112" y="100" class="t c1 flick" font-size="38">DROP</text>
    <text x="114" y="122" class="t c3 small" font-size="14" letter-spacing="5">PRIMORDIA</text>
  </g>
</svg>"""

LOGO_GULCH = """
<svg viewBox="0 0 260 130" class="neon-svg" aria-hidden="true">
  <g fill="none" stroke-linecap="round" stroke-linejoin="round">
    <path class="tube c1" stroke-width="3.5"
      d="M70 22 H214 L244 62 L214 102 H70 Q60 102 60 92 V32 Q60 22 70 22 Z"/>
    <g class="bulbs">BULBS</g>
    <path class="tube c2" stroke-width="3.5" d="M30 112 V40 q0 -10 9 -10 q9 0 9 10 V112"/>
    <path class="tube c2" stroke-width="3.5" d="M30 74 h-8 q-8 0 -8 -8 V54"/>
    <path class="tube c2" stroke-width="3.5" d="M48 84 h7 q6 0 6 -6"/>
    <path class="tube c3" stroke-width="2.5" d="M6 118 H64"/>
    <path class="tube c4 flick" stroke-width="2.5" d="M226 14 l3 7 l7 1 l-5 5 l1 7 l-6 -3 l-6 3 l1 -7 l-5 -5 l7 -1 z"/>
  </g>
  <g class="neon-text">
    <text x="78" y="58" class="t c1" font-size="30" font-style="italic">DUSTY</text>
    <text x="96" y="90" class="t c4 flick2" font-size="30" font-style="italic">GULCH</text>
  </g>
</svg>"""


def _bulbs():
    pts, out = [], []
    # walk the arrow outline and drop a bulb every ~14px
    path = [(70, 22), (214, 22), (244, 62), (214, 102), (70, 102), (60, 92), (60, 32), (70, 22)]
    for (x1, y1), (x2, y2) in zip(path, path[1:]):
        dist = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
        n = max(1, int(dist // 14))
        for i in range(n):
            t = i / n
            pts.append((x1 + (x2 - x1) * t, y1 + (y2 - y1) * t))
    for i, (x, y) in enumerate(pts):
        out.append('<circle class="bulb b%d" cx="%.1f" cy="%.1f" r="2.4"/>' % (i % 3, x, y))
    return "".join(out)


LOGO_GULCH = LOGO_GULCH.replace("BULBS", _bulbs())
LOGOS = {
    "pond": (LOGO_POND, ["#36e3ff", "#7dffcf", "#ff5ee6", "#ffe35e"]),
    "gulch": (LOGO_GULCH, ["#ffb13d", "#3dff8b", "#ff6a3d", "#ffd84a"]),
}
LOGO_MATCH = [(r"pond", "pond"), (r"gulch|dusty", "gulch")]


def builtin_logo(name, key=None):
    if not key:
        for pat, k in LOGO_MATCH:
            if re.search(pat, name or "", re.I):
                key = k
                break
    if key not in LOGOS:
        return None, None
    svg, cols = LOGOS[key]
    style = ";".join("--l%d:%s" % (i + 1, c) for i, c in enumerate(cols))
    return '<div class="logo-svg" style="%s">%s</div>' % (style, svg), cols[0]


# ------------------------------------------------------------ the city
def skyline_svg(seed="terminus"):
    """Three layers of night-time city, generated once at build time."""
    import random
    rnd = random.Random(seed)
    W, H = 1600, 620
    parts = []
    win_cols = ["#ffd27a", "#7ff3ff", "#ff7ad9", "#b48cff", "#fff1c9"]

    def layer(base_y, hmin, hmax, wmin, wmax, fill, windows, signs=False, antennas=False):
        x = -20
        g = []
        while x < W + 20:
            w = rnd.randint(wmin, wmax)
            h = rnd.randint(hmin, hmax)
            top = base_y - h
            g.append('<rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>' % (x, top, w, H - top, fill))
            if rnd.random() < 0.3:      # stepped top
                sw = int(w * rnd.uniform(.35, .7))
                g.append('<rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>'
                         % (x + (w - sw) // 2, top - rnd.randint(14, 40), sw, 60, fill))
            if antennas and rnd.random() < 0.45:
                ax = x + rnd.randint(6, w - 6)
                ah = rnd.randint(18, 60)
                g.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="2"/>' % (ax, top, ax, top - ah, fill))
                g.append('<circle cx="%d" cy="%d" r="2.6" class="beacon" style="animation-delay:%.1fs"/>'
                         % (ax, top - ah, rnd.uniform(0, 2)))
            if windows:
                cols = max(1, (w - 8) // 9)
                rows = max(1, (H - top - 30) // 12)
                for cx in range(cols):
                    for ry in range(rows):
                        if rnd.random() < windows:
                            c = rnd.choice(win_cols)
                            cls = ' class="win-f"' if rnd.random() < 0.015 else ""
                            g.append('<rect%s x="%d" y="%d" width="4" height="6" fill="%s" opacity="%.2f"/>'
                                     % (cls, x + 6 + cx * 9, top + 10 + ry * 12, c, rnd.uniform(.35, .95)))
            if signs and w > 46 and rnd.random() < 0.35:
                word = rnd.choice(["ARCADE", "HOTEL", "OPEN", "24H", "BAR", "NOODLE", "LOOT", "PIXEL", "NEON"])
                c = rnd.choice(["#ff3df2", "#36e3ff", "#ffe35e", "#7dff6b", "#ff5e5e"])
                sx = x + w - 16
                sy = top + rnd.randint(20, 60)
                g.append('<rect x="%d" y="%d" width="14" height="%d" rx="3" fill="#05020a" stroke="%s" stroke-width="1.5" class="vsign" style="--s:%s;animation-delay:%.1fs"/>'
                         % (sx - 2, sy - 12, len(word) * 13 + 8, c, c, rnd.uniform(0, 6)))
                for i, ch in enumerate(word):
                    g.append('<text x="%d" y="%d" fill="%s" class="vletter" style="--s:%s">%s</text>'
                             % (sx + 5, sy + i * 13, c, c, ch))
            x += w + rnd.randint(0, 6)
        return "".join(g)

    sun = ('<defs><linearGradient id="sun" x1="0" y1="0" x2="0" y2="1">'
           '<stop offset="0" stop-color="#ffe27a"/><stop offset=".55" stop-color="#ff5fa2"/>'
           '<stop offset="1" stop-color="#9b2cff"/></linearGradient>'
           '<mask id="sunmask"><rect width="1600" height="620" fill="#fff"/>'
           + "".join('<rect x="0" y="%d" width="1600" height="%d" fill="#000"/>' % (250 + i * 22, 3 + i * 2)
                     for i in range(8)) +
           '</mask></defs>'
           '<circle cx="800" cy="300" r="190" fill="url(#sun)" mask="url(#sunmask)" opacity=".85"/>')
    parts.append(sun)
    parts.append('<g opacity=".9">%s</g>' % layer(430, 120, 300, 50, 120, "#2a1147", 0.0))
    parts.append('<g>%s</g>' % layer(500, 140, 330, 60, 130, "#170a2c", 0.16, signs=True, antennas=True))
    parts.append('<g>%s</g>' % layer(620, 90, 260, 70, 160, "#0a0514", 0.09, signs=True, antennas=True))
    return ('<svg class="city" viewBox="0 0 %d %d" preserveAspectRatio="xMidYMax slice" aria-hidden="true">%s</svg>'
            % (W, H, "".join(parts)))


# ------------------------------------------------------------ cards
def card(g, n):
    name = html.escape(g["name"])
    desc = html.escape((g["desc"] or "").strip())
    logo_html, logo_col = (None, None) if g.get("logo") else builtin_logo(g["name"], g.get("logo_key"))
    base = g["color"] if g["color"] and re.match(r"^#[0-9a-f]{3}([0-9a-f]{3})?$", g["color"], re.I) \
        else (logo_col or hue_color(g["name"]))
    c = neon_color(base)
    style = "--c:%s;--c70:%s;--c40:%s;--c20:%s;--c10:%s" % (
        c, rgba(c, .7), rgba(c, .4), rgba(c, .2), rgba(c, .1))
    show_name = True
    if g.get("logo"):                                    # logo.svg / logo.png from the game folder
        art = '<img class="logo-img" src="%s" alt="">' % html.escape(g["logo"], quote=True)
    elif logo_html:
        art = logo_html
    elif g["icon"]:
        art = ('<div class="icon-wrap"><img src="%s" alt=""></div>'
               '<div class="neon-word">%s</div>' % (html.escape(g["icon"], quote=True), name))
        show_name = False
    else:
        flick = ' flick' if n % 2 else ' flick2'
        art = '<div class="neon-word big%s">%s</div>' % (flick, name)
        show_name = False
    if g.get("port"):
        href = 'href="#" data-port="%d" data-path="%s"' % (g["port"], html.escape(g.get("path") or "/"))
        badge = '<span class="open-sign wait">&middot;&middot;&middot;</span>'
    else:
        href = 'href="%s/"' % html.escape(g["folder"], quote=True)
        badge = '<span class="open-sign on">OPEN</span>'
    return f'''
  <a class="sign" {href} style="{style}" aria-label="{name}">
    <span class="wire l"></span><span class="wire r"></span>
    <span class="num">{n:02d}</span>
    <div class="art">{art}</div>
    {'<div class="name">%s</div>' % name if show_name else ''}
    <div class="desc">{desc or "&nbsp;"}</div>
    <div class="foot">{badge}<span class="enter">ENTER &#9656;</span></div>
  </a>'''


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0a0418">
<title>{title}</title>
{mark}
<style>
  * {{ box-sizing:border-box; }}
  html,body {{ margin:0; min-height:100%; background:#07020f; color:#e8f6ff;
    font-family:"Avenir Next","Segoe UI","Trebuchet MS","DejaVu Sans",Arial,sans-serif; }}
  body {{ overflow-x:hidden; }}
  /* ---------- the city ---------- */
  .sky {{ position:fixed; inset:0; z-index:0; pointer-events:none;
    background:linear-gradient(180deg,#05010d 0%,#1a0633 38%,#4a0f5c 62%,#b4246f 82%,#ff7a59 100%); }}
  .stars {{ position:absolute; inset:0 0 40% 0; opacity:.6;
    background-image:radial-gradient(1px 1px at 12% 18%,#fff,transparent),radial-gradient(1px 1px at 37% 8%,#fff,transparent),
      radial-gradient(1px 1px at 58% 22%,#fff,transparent),radial-gradient(1px 1px at 81% 12%,#fff,transparent),
      radial-gradient(1px 1px at 24% 33%,#cde,transparent),radial-gradient(1px 1px at 69% 30%,#cde,transparent),
      radial-gradient(1.5px 1.5px at 91% 27%,#fff,transparent),radial-gradient(1px 1px at 6% 41%,#fff,transparent); }}
  .city {{ position:absolute; left:0; bottom:16vh; width:100%; height:78vh; }}
  .city .beacon {{ fill:#ff2a4a; animation:beacon 2.2s infinite; }}
  .city .win-f {{ animation:winf 7s infinite; }}
  .city .vsign {{ filter:drop-shadow(0 0 4px var(--s)); animation:vs 9s infinite; }}
  .city .vletter {{ font:700 11px "DejaVu Sans Mono",monospace; text-anchor:middle;
    filter:drop-shadow(0 0 3px var(--s)); }}
  @keyframes beacon {{ 0%,60%,100% {{ opacity:.15 }} 70%,85% {{ opacity:1 }} }}
  @keyframes winf {{ 0%,40%,100% {{ opacity:.9 }} 45%,70% {{ opacity:.05 }} }}
  @keyframes vs {{ 0%,92%,100% {{ opacity:1 }} 93%,95% {{ opacity:.3 }} }}
  .street {{ position:absolute; left:0; right:0; bottom:0; height:16vh;
    background:linear-gradient(180deg,#140726 0%,#07020f 100%); }}
  .street::before {{ content:""; position:absolute; inset:0;
    background:repeating-linear-gradient(90deg,transparent 0 60px,rgba(255,60,200,.08) 60px 64px),
      linear-gradient(180deg,rgba(255,90,160,.25),transparent 40%); filter:blur(2px); }}
  .street::after {{ content:""; position:absolute; left:0; right:0; top:0; height:2px;
    background:linear-gradient(90deg,#ff3df2,#36e3ff,#ff3df2); box-shadow:0 0 12px #ff3df2,0 0 24px #36e3ff; opacity:.8; }}
  .fog {{ position:fixed; left:0; right:0; bottom:0; height:40vh; z-index:1; pointer-events:none;
    background:linear-gradient(0deg,rgba(40,10,70,.75),transparent); }}
  #rain {{ position:fixed; inset:0; z-index:2; pointer-events:none; }}
  .scan {{ position:fixed; inset:0; z-index:30; pointer-events:none;
    background:repeating-linear-gradient(0deg,rgba(0,0,0,.18) 0 1px,transparent 1px 3px); }}
  /* ---------- title sign ---------- */
  .wrap {{ position:relative; z-index:5; }}
  header {{ display:flex; flex-direction:column; align-items:center; padding:28px 14px 8px; }}
  .title-sign {{ position:relative; padding:18px 34px 16px; border-radius:18px; text-align:center;
    background:rgba(8,2,18,.78); border:3px solid #ff3df2;
    box-shadow:0 0 0 2px rgba(255,61,242,.25),0 0 22px #ff3df2,inset 0 0 22px rgba(255,61,242,.45); }}
  .title-sign::before,.title-sign::after {{ content:""; position:absolute; top:-40px; width:2px; height:40px;
    background:linear-gradient(#000,#555); }}
  .title-sign::before {{ left:22%; }} .title-sign::after {{ right:22%; }}
  .t1,.t2 {{ display:block; font-weight:800; letter-spacing:.14em; line-height:1.05; }}
  .t1 {{ font-size:clamp(34px,8vw,76px); color:#ffe9fd;
    text-shadow:0 0 3px #fff,0 0 10px #ff3df2,0 0 22px #ff3df2,0 0 44px #ff3df2,0 0 80px rgba(255,61,242,.6); }}
  .t2 {{ font-size:clamp(22px,5vw,46px); color:#e6feff; letter-spacing:.45em; margin-top:4px;
    text-shadow:0 0 3px #fff,0 0 10px #36e3ff,0 0 22px #36e3ff,0 0 44px #36e3ff; }}
  .dead {{ animation:dead 6s infinite; }}
  @keyframes dead {{ 0%,8%,10%,62%,64%,66%,100% {{ opacity:1 }} 9%,63%,65% {{ opacity:.15; text-shadow:none }} }}
  .sub {{ display:flex; gap:14px; align-items:center; margin-top:16px; flex-wrap:wrap; justify-content:center; }}
  .open247 {{ padding:4px 12px; border:2px solid #4dff8f; border-radius:8px; color:#eafff1; font-weight:800;
    letter-spacing:.2em; font-size:14px; text-shadow:0 0 8px #4dff8f; box-shadow:0 0 12px #4dff8f,inset 0 0 8px #4dff8f;
    animation:pulse 2.4s infinite; }}
  .tagline {{ color:#f1e4ff; letter-spacing:.32em; text-transform:uppercase; font-size:13px; font-weight:700;
    text-shadow:0 0 4px #b56dff,0 0 12px #8a3dff,0 0 22px #8a3dff; }}
  @keyframes pulse {{ 50% {{ opacity:.55 }} }}
  /* ---------- game signs ---------- */
  main {{ max-width:1180px; margin:0 auto; padding:30px 18px 60px; display:grid; gap:44px 26px;
    grid-template-columns:repeat(auto-fill,minmax(270px,1fr)); }}
  .sign {{ position:relative; display:flex; flex-direction:column; text-decoration:none; color:inherit;
    padding:18px 18px 16px; border-radius:20px; outline:none;
    background:linear-gradient(170deg,rgba(14,4,30,.88),rgba(6,2,14,.92));
    -webkit-backdrop-filter:blur(3px); backdrop-filter:blur(3px);
    border:3px solid var(--c70);
    box-shadow:0 0 10px var(--c40),inset 0 0 14px var(--c20),0 20px 40px rgba(0,0,0,.5);
    transition:transform .15s,box-shadow .15s,border-color .15s; }}
  .sign .wire {{ position:absolute; top:-32px; width:2px; height:32px; background:linear-gradient(#000,#444); }}
  .sign .wire.l {{ left:24%; }} .sign .wire.r {{ right:24%; }}
  .sign:hover,.sign:focus {{ transform:translateY(-6px); border-color:var(--c);
    box-shadow:0 0 0 2px var(--c40),0 0 26px var(--c),0 0 60px var(--c40),inset 0 0 26px var(--c40),0 26px 50px rgba(0,0,0,.6); }}
  .sign:hover .art,.sign:focus .art {{ filter:brightness(1.25) saturate(1.15); }}
  .sign:focus .enter,.sign:hover .enter {{ background:var(--c); color:#07020f; text-shadow:none; }}
  .num {{ position:absolute; top:10px; right:14px; font:700 12px "DejaVu Sans Mono",monospace;
    color:var(--c70); letter-spacing:.15em; }}
  .art {{ height:150px; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:8px;
    transition:filter .15s; }}
  .logo-svg {{ width:100%; max-width:280px; }}
  .neon-svg {{ width:100%; height:auto; display:block; overflow:visible; }}
  .neon-svg .tube {{ filter:drop-shadow(0 0 2px currentColor) drop-shadow(0 0 6px currentColor); }}
  .neon-svg .c1 {{ color:var(--l1); stroke:var(--l1); }} .neon-svg .c2 {{ color:var(--l2); stroke:var(--l2); }}
  .neon-svg .c3 {{ color:var(--l3); stroke:var(--l3); }} .neon-svg .c4 {{ color:var(--l4); stroke:var(--l4); }}
  .neon-svg .t {{ font-weight:800; fill:none; stroke-width:1.6; letter-spacing:2px;
    font-family:"Avenir Next","Segoe UI","Trebuchet MS","DejaVu Sans",Arial,sans-serif; }}
  .neon-svg text.c1 {{ fill:rgba(255,255,255,.08); filter:drop-shadow(0 0 2px var(--l1)) drop-shadow(0 0 7px var(--l1)); }}
  .neon-svg text.c3 {{ filter:drop-shadow(0 0 2px var(--l3)) drop-shadow(0 0 6px var(--l3)); }}
  .neon-svg text.c4 {{ fill:rgba(255,255,255,.08); filter:drop-shadow(0 0 2px var(--l4)) drop-shadow(0 0 7px var(--l4)); }}
  .neon-svg .small {{ font-weight:700; stroke-width:1; }}
  .neon-svg .bulb {{ fill:#fff6c2; filter:drop-shadow(0 0 3px #ffd84a); animation:chase 1.2s infinite; }}
  .neon-svg .bulb.b1 {{ animation-delay:.4s; }} .neon-svg .bulb.b2 {{ animation-delay:.8s; }}
  @keyframes chase {{ 0%,30% {{ opacity:1 }} 34%,100% {{ opacity:.18 }} }}
  .swim1 {{ animation:swim1 6s ease-in-out infinite; transform-origin:52px 78px; }}
  .swim2 {{ animation:swim2 7s ease-in-out infinite; transform-origin:78px 66px; }}
  @keyframes swim1 {{ 50% {{ transform:translate(4px,-6px) rotate(8deg); }} }}
  @keyframes swim2 {{ 50% {{ transform:translate(-5px,5px) rotate(-10deg); }} }}
  .blip {{ animation:blip 3s ease-in-out infinite; }} .blip.d2 {{ animation-delay:1.4s; }}
  @keyframes blip {{ 50% {{ transform:translateY(-10px); opacity:.4; }} }}
  .flick {{ animation:flick 5s infinite; }} .flick2 {{ animation:flick 7.5s infinite 2s; }}
  @keyframes flick {{ 0%,18%,22%,24%,56%,58%,100% {{ opacity:1 }} 20%,23%,57% {{ opacity:.2 }} }}
  .logo-img {{ max-width:90%; max-height:140px; filter:drop-shadow(0 0 10px var(--c70)); }}
  .icon-wrap {{ width:84px; height:84px; border-radius:22px; display:grid; place-items:center;
    border:2px solid var(--c); box-shadow:0 0 14px var(--c),inset 0 0 12px var(--c40); background:rgba(0,0,0,.35); }}
  .icon-wrap img {{ width:62px; height:62px; object-fit:contain; filter:drop-shadow(0 0 8px var(--c70)); }}
  .neon-word {{ font-weight:800; letter-spacing:.08em; text-align:center; color:#fff; font-size:24px; line-height:1.1;
    text-shadow:0 0 2px #fff,0 0 8px var(--c),0 0 18px var(--c),0 0 36px var(--c); text-transform:uppercase; }}
  .neon-word.big {{ font-size:clamp(28px,4vw,40px); padding:0 6px; }}
  .name {{ margin-top:6px; font-weight:800; font-size:19px; letter-spacing:.04em; color:#fff;
    text-shadow:0 0 10px var(--c40); }}
  .desc {{ margin-top:6px; color:#b9a9d6; font-size:14px; min-height:2.6em; line-height:1.35; }}
  .foot {{ display:flex; align-items:center; justify-content:space-between; margin-top:12px; gap:10px; }}
  .open-sign {{ font:800 12px "DejaVu Sans Mono",monospace; letter-spacing:.25em; padding:5px 9px 5px 11px;
    border-radius:7px; border:2px solid #555; color:#777; }}
  .open-sign.on {{ color:#eafff1; border-color:#4dff8f; text-shadow:0 0 6px #4dff8f;
    box-shadow:0 0 10px #4dff8f,inset 0 0 6px rgba(77,255,143,.5); }}
  .open-sign.off {{ color:#ffb3b3; border-color:#ff3d5a; text-shadow:0 0 6px #ff3d5a;
    box-shadow:0 0 10px rgba(255,61,90,.7); animation:dead 4s infinite; }}
  .enter {{ font-weight:800; letter-spacing:.22em; font-size:14px; padding:9px 14px; border-radius:10px;
    border:2px solid var(--c); color:#fff; text-shadow:0 0 8px var(--c); box-shadow:0 0 10px var(--c40);
    transition:background .15s,color .15s; }}
  .sign.down {{ border-color:#3a2a4a; box-shadow:0 10px 30px rgba(0,0,0,.5); }}
  .sign.down .art {{ filter:grayscale(1) brightness(.45); }}
  .sign.down .enter {{ border-color:#444; color:#777; text-shadow:none; box-shadow:none; }}
  .empty {{ grid-column:1/-1; text-align:center; color:#b9a9d6; padding:40px;
    background:rgba(8,2,18,.7); border-radius:16px; }}
  footer {{ position:relative; z-index:6; text-align:center; padding:0 12px 28px;
    font:700 11px "DejaVu Sans Mono",monospace; letter-spacing:.25em; color:#ff9ad5;
    text-shadow:0 0 8px #ff3df2; pointer-events:none; }}
  @media (max-width:600px) {{ .city {{ height:70vh; }} main {{ gap:40px; }} }}
  @media (prefers-reduced-motion:reduce) {{
    *,*::before,*::after {{ animation:none !important; transition:none !important; }}
    #rain {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="sky"><div class="stars"></div>{city}<div class="street"></div></div>
<div class="fog"></div>
<canvas id="rain"></canvas>
<div class="scan"></div>
<div class="wrap">
<header>
  <div class="title-sign">
    <span class="t1">{t1}</span>
    <span class="t2">{t2}</span>
  </div>
  <div class="sub"><span class="open247">OPEN 24/7</span><span class="tagline">{tagline}</span></div>
</header>
<main id="grid">
{cards}
</main>
<footer>{count} GAMES &middot; HOSTED ON TERMINUS &middot; {updated}</footer>
</div>
<script>
  // Games on their own port (like Dusty Gulch): same host, that port, and an OPEN/CLOSED sign
  const host = location.hostname || "localhost";
  document.querySelectorAll("[data-port]").forEach(a => {{
    const url = location.protocol + "//" + host + ":" + a.dataset.port + (a.dataset.path || "/");
    a.href = url;
    const s = a.querySelector(".open-sign");
    const ctl = new AbortController();
    setTimeout(() => ctl.abort(), 4000);
    fetch(url, {{mode: "no-cors", cache: "no-store", signal: ctl.signal}})
      .then(() => {{ s.className = "open-sign on"; s.textContent = "OPEN"; }})
      .catch(() => {{ s.className = "open-sign off"; s.textContent = "CLOSED"; a.classList.add("down"); }});
  }});
  // Arrow keys / controller d-pad move between signs (PS5 browser, keyboards)
  const signs = [...document.querySelectorAll(".sign")];
  if (signs.length) signs[0].focus({{preventScroll: true}});
  document.addEventListener("keydown", e => {{
    const i = signs.indexOf(document.activeElement);
    if (!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(e.key)) return;
    if (i < 0) {{ signs[0] && signs[0].focus(); e.preventDefault(); return; }}
    const cols = getComputedStyle(document.getElementById("grid")).gridTemplateColumns.split(" ").length;
    const step = {{ArrowLeft:-1, ArrowRight:1, ArrowUp:-cols, ArrowDown:cols}}[e.key];
    const j = Math.min(signs.length - 1, Math.max(0, i + step));
    signs[j].focus(); signs[j].scrollIntoView({{block: "nearest", behavior: "smooth"}}); e.preventDefault();
  }});
  // Rain
  (function () {{
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const c = document.getElementById("rain"), x = c.getContext("2d");
    let W, H, drops = [];
    function size() {{
      W = c.width = innerWidth; H = c.height = innerHeight;
      const n = Math.min(260, Math.round(W * H / 9000));
      drops = Array.from({{length: n}}, () => ({{x: Math.random() * W, y: Math.random() * H,
        l: 8 + Math.random() * 16, v: 7 + Math.random() * 9}}));
    }}
    size(); addEventListener("resize", size);
    let last = 0;
    function frame(t) {{
      requestAnimationFrame(frame);
      if (document.hidden || t - last < 30) return;     // ~30 fps is plenty
      last = t;
      x.clearRect(0, 0, W, H);
      x.strokeStyle = "rgba(180,200,255,.28)"; x.lineWidth = 1; x.beginPath();
      for (const d of drops) {{
        x.moveTo(d.x, d.y); x.lineTo(d.x - d.l * .18, d.y + d.l);
        d.y += d.v; d.x -= d.v * .18;
        if (d.y > H) {{ d.y = -20; d.x = Math.random() * (W + 100); }}
      }}
      x.stroke();
    }}
    requestAnimationFrame(frame);
  }})();
</script>
</body>
</html>
"""


def build(root, cfg_dir=None):
    cfg_dir = cfg_dir or root
    cfg_path = os.path.join(cfg_dir, "lobby.json")
    if os.path.exists(cfg_path):
        with open(cfg_path) as f:
            cfg = {**DEFAULT_CFG, **json.load(f)}
    else:
        cfg = DEFAULT_CFG
        with open(cfg_path, "w") as f:
            json.dump(DEFAULT_CFG, f, indent=2)
        print(f"Made {cfg_path} (edit it to change the title or extra games)")

    hide = {h.lower() for h in cfg.get("hide", [])}
    games = []
    for folder in sorted(os.listdir(root), key=str.lower):
        if folder.startswith((".", "_")) or folder.lower() in hide:
            continue
        if os.path.isfile(os.path.join(root, folder, "index.html")):
            g = game_info(root, folder)
            games.append(g)
            print(f"  game   {g['name']:<24} /{folder}/" + ("" if g["icon"] else "  (no icon - uses a letter)"))
    for ex in cfg.get("extras", []):
        icon = None
        if ex.get("icon"):
            icon = data_uri(os.path.join(cfg_dir, ex["icon"])) if not ex["icon"].startswith("data:") else ex["icon"]
        logo_file, logo_key = None, ex.get("logo") or None
        if logo_key and logo_key not in LOGOS:
            logo_file = data_uri(os.path.join(cfg_dir, logo_key), max_bytes=600_000)
            logo_key = None
        games.append({"folder": "", "name": ex["name"], "desc": ex.get("description"), "icon": icon,
                      "color": ex.get("color"), "port": ex.get("port"), "path": ex.get("path", "/"),
                      "logo": logo_file, "logo_key": logo_key})
        print(f"  extra  {ex['name']:<24} port {ex.get('port')}")

    cards = "".join(card(g, i + 1) for i, g in enumerate(games)) or \
        '<div class="empty">No games yet. Put a game folder (with an index.html) next to this page.</div>'
    words = cfg["title"].split()
    t1, t2 = (" ".join(words[:-1]), words[-1]) if len(words) > 1 else (cfg["title"], "")
    t1h = html.escape(t1)
    if len(t1) > 3:            # one tired neon letter that flickers
        k = len(t1) - 2
        t1h = html.escape(t1[:k]) + '<span class="dead">%s</span>' % html.escape(t1[k]) + html.escape(t1[k + 1:])
    out = PAGE.format(title=html.escape(cfg["title"]), tagline=html.escape(cfg["tagline"]), mark=MARK,
                      t1=t1h, t2=html.escape(t2), city=skyline_svg(cfg["title"]),
                      cards=cards, count=len(games), updated=time.strftime("%b %d %Y").upper())

    index = os.path.join(root, "index.html")
    if os.path.exists(index) and MARK not in read(index):
        shutil.copy2(index, index + ".before-lobby")
        print(f"Saved the old {index} as index.html.before-lobby")
    with open(index, "w") as f:
        f.write(out)
    os.chmod(index, 0o644)
    return index, len(games)


def main():
    if len(sys.argv) > 1:
        root = sys.argv[1]
        index, n = build(root)
        print(f"\nLobby written: {index} ({n} games)")
        return
    root = find_games_dir()
    if root:
        index, n = build(root)
        print(f"\nLobby written: {index} ({n} games)")
        print("Open http://terminus:8081/ to see it.")
        return
    # No folder mounted: the games live inside the container. Work on a copy, put the page back.
    code, _ = sh(["docker", "inspect", CONTAINER])
    if code != 0:
        sys.exit(f"Can't find the '{CONTAINER}' container. Give the games folder instead:  "
                 f"sudo python3 make_lobby.py /path/to/games")
    keep = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lobby-config")
    os.makedirs(keep, exist_ok=True)
    tmp = tempfile.mkdtemp()
    sh(["docker", "cp", f"{CONTAINER}:{WEBROOT}/.", tmp])
    index, n = build(tmp, cfg_dir=keep)
    code, out = sh(["docker", "cp", index, f"{CONTAINER}:{WEBROOT}/index.html"])
    shutil.rmtree(tmp, ignore_errors=True)
    if code != 0:
        sys.exit("Couldn't copy the lobby into the container: " + out)
    print(f"\nLobby copied into the '{CONTAINER}' container ({n} games).")
    print("Note: the games live inside the container, so if it's ever re-created, run this again.")


if __name__ == "__main__":
    main()

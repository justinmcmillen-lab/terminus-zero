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
    "tagline": "pick a game, player one",
    "extras": [
        {"name": "Dusty Gulch", "port": 8080, "path": "/",
         "description": "Wild West showdowns, live on Terminus.", "color": "#e0a040",
         "icon": ""}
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

    if not info["name"]:
        info["name"] = re.sub(r"[-_]+", " ", folder).strip().title()
    return info


def hue_color(text):
    h = int(hashlib.md5(text.encode()).hexdigest()[:4], 16) / 65535
    r, g, b = colorsys.hls_to_rgb(h, 0.6, 0.85)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


def card(g, n):
    name = html.escape(g["name"])
    desc = html.escape((g["desc"] or "").strip())
    color = g["color"] if g["color"] and re.match(r"^#[0-9a-f]{3,8}$", g["color"], re.I) else hue_color(g["name"])
    if g["icon"]:
        art = '<img src="%s" alt="">' % html.escape(g["icon"], quote=True)
    else:
        art = '<span class="letter">%s</span>' % html.escape(g["name"][:1].upper())
    if g.get("port"):
        href = 'href="#" data-port="%d" data-path="%s"' % (g["port"], html.escape(g.get("path") or "/"))
    else:
        href = 'href="%s/"' % html.escape(g["folder"], quote=True)
    status = '<span class="dot" title="checking..."></span>' if g.get("port") else \
             '<span class="dot on" title="online"></span>'
    return f'''
    <a class="card" {href} style="--c:{color}" data-n="{n:02d}">
      <div class="art">{art}</div>
      <div class="meta">
        <div class="name">{status}{name}</div>
        <div class="desc">{desc or "&nbsp;"}</div>
      </div>
      <div class="go">PLAY &#9654;</div>
    </a>'''


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#05070a">
<title>{title}</title>
{mark}
<style>
  :root {{ --bg:#05070a; --fg:#c8ffd8; --dim:#4d7a5c; --acc:#00ff88; --hot:#ff3df2; }}
  * {{ box-sizing:border-box; }}
  html,body {{ margin:0; min-height:100%; background:var(--bg); color:var(--fg);
    font:16px/1.4 ui-monospace,"DejaVu Sans Mono",Menlo,Consolas,monospace; }}
  body {{ background:
      radial-gradient(ellipse at 50% -10%, #0d3a24 0%, transparent 60%),
      radial-gradient(ellipse at 100% 110%, #2a0b3a 0%, transparent 55%), var(--bg); }}
  body::after {{ content:""; position:fixed; inset:0; pointer-events:none; z-index:9;
    background:repeating-linear-gradient(0deg, rgba(0,0,0,.22) 0 1px, transparent 1px 3px); }}
  header {{ text-align:center; padding:48px 16px 18px; }}
  h1 {{ margin:0; font-size:clamp(30px,7vw,64px); letter-spacing:.12em; color:#eafff1;
    text-shadow:0 0 6px var(--acc),0 0 22px var(--acc),0 0 48px #00ff8855; }}
  .tag {{ margin-top:10px; color:var(--dim); letter-spacing:.3em; text-transform:uppercase; font-size:13px; }}
  .press {{ margin-top:22px; color:var(--hot); letter-spacing:.35em; font-weight:700;
    text-shadow:0 0 10px var(--hot); animation:blink 1.1s steps(2,start) infinite; }}
  @keyframes blink {{ to {{ visibility:hidden; }} }}
  main {{ max-width:1100px; margin:0 auto; padding:16px 18px 40px; display:grid; gap:18px;
    grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); }}
  .card {{ position:relative; display:flex; flex-direction:column; text-decoration:none; color:inherit;
    background:linear-gradient(160deg,#0c1712,#070b0a); border:2px solid #1b2f24; border-radius:16px;
    overflow:hidden; transition:transform .12s, border-color .12s, box-shadow .12s; outline:none; }}
  .card::before {{ content:attr(data-n); position:absolute; top:10px; right:14px; color:#ffffff30;
    font-size:13px; letter-spacing:.1em; }}
  .card:hover,.card:focus {{ transform:translateY(-4px) scale(1.02); border-color:var(--c);
    box-shadow:0 0 0 1px var(--c),0 0 26px -2px var(--c); }}
  .art {{ height:150px; display:grid; place-items:center;
    background:radial-gradient(circle at 50% 60%, color-mix(in srgb,var(--c) 35%,transparent), transparent 70%); }}
  .art img {{ width:96px; height:96px; object-fit:contain; image-rendering:auto;
    filter:drop-shadow(0 0 14px color-mix(in srgb,var(--c) 70%,transparent)); }}
  .letter {{ font-size:72px; font-weight:800; color:var(--c); text-shadow:0 0 18px var(--c); }}
  .meta {{ padding:14px 16px 6px; flex:1; }}
  .name {{ font-size:20px; font-weight:700; color:#f2fff6; display:flex; align-items:center; gap:10px; }}
  .desc {{ margin-top:6px; color:#8fb59c; font-size:14px; min-height:2.8em; }}
  .go {{ margin:8px 16px 16px; padding:10px; text-align:center; border-radius:10px; font-weight:800;
    letter-spacing:.25em; color:#05070a; background:var(--c); box-shadow:0 0 16px -4px var(--c); }}
  .dot {{ width:10px; height:10px; border-radius:50%; background:#555; flex:none; }}
  .dot.on {{ background:var(--acc); box-shadow:0 0 8px var(--acc); }}
  .dot.off {{ background:#ff4d4d; box-shadow:0 0 8px #ff4d4d; }}
  .card.down {{ opacity:.55; }}
  .card.down .go {{ background:#333; color:#999; box-shadow:none; }}
  .card.down .go::after {{ content:" (OFF)"; }}
  .empty {{ grid-column:1/-1; text-align:center; color:var(--dim); padding:40px; }}
  footer {{ text-align:center; color:#2f4a3a; font-size:12px; padding:0 0 28px; letter-spacing:.15em; }}
</style>
</head>
<body>
<header>
  <h1>{title}</h1>
  <div class="tag">{tagline}</div>
  <div class="press">PRESS START</div>
</header>
<main id="grid">
{cards}
</main>
<footer>{count} GAMES &middot; HOSTED ON TERMINUS &middot; UPDATED {updated}</footer>
<script>
  // Games on their own port (like Dusty Gulch): link to this same host on that port,
  // and show a green/red light for whether they're switched on right now.
  const host = location.hostname || "localhost";
  document.querySelectorAll("[data-port]").forEach(a => {{
    const url = location.protocol + "//" + host + ":" + a.dataset.port + (a.dataset.path || "/");
    a.href = url;
    const dot = a.querySelector(".dot");
    const ctl = new AbortController();
    setTimeout(() => ctl.abort(), 4000);
    fetch(url, {{mode: "no-cors", cache: "no-store", signal: ctl.signal}})
      .then(() => {{ dot.className = "dot on"; dot.title = "online"; }})
      .catch(() => {{ dot.className = "dot off"; dot.title = "offline"; a.classList.add("down"); }});
  }});
  // Arrow keys / controller d-pad move between cards (handy on the PS5 browser)
  const cards = [...document.querySelectorAll(".card")];
  if (cards.length) cards[0].focus({{preventScroll: true}});
  document.addEventListener("keydown", e => {{
    const i = cards.indexOf(document.activeElement);
    if (i < 0 || !["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(e.key)) return;
    const cols = getComputedStyle(document.getElementById("grid")).gridTemplateColumns.split(" ").length;
    const step = {{ArrowLeft:-1, ArrowRight:1, ArrowUp:-cols, ArrowDown:cols}}[e.key];
    const j = Math.min(cards.length - 1, Math.max(0, i + step));
    cards[j].focus(); e.preventDefault();
  }});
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
        games.append({"folder": "", "name": ex["name"], "desc": ex.get("description"), "icon": icon,
                      "color": ex.get("color"), "port": ex.get("port"), "path": ex.get("path", "/")})
        print(f"  extra  {ex['name']:<24} port {ex.get('port')}")

    cards = "".join(card(g, i + 1) for i, g in enumerate(games)) or \
        '<div class="empty">No games yet. Put a game folder (with an index.html) next to this page.</div>'
    out = PAGE.format(title=html.escape(cfg["title"]), tagline=html.escape(cfg["tagline"]), mark=MARK,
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

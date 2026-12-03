#!/usr/bin/env python3
"""
TERMINUS ZERO - CardputerZero app for Terminus Zero.

Turn Terminus services on/off and watch the system, hacker style.
Sized for the Cardputer's small screen (about 40 x 10 characters).

Keys
  F or Up      move up          X, Space or Down  move down
  Z or Left    Services screen  C or Right  Monitor screen
  Enter        turn selected on/off (asks y/n before stopping)
  L            Lean mode: stop everything marked "lean" (frees RAM)
  N            Normal: start back what Lean mode stopped
  S            Scan Terminus for new apps (and drop uninstalled ones)
  B            Back up this Cardputer to Terminus (set up with setup-backup.sh)
  H or ?       help (keys, and how to set up apps started by hand)
  M or Tab     switch between Services and Monitor screens
  T            change color theme (matrix, cyber, amber, rainbow)
  R            refresh now      Q / Esc     quit

Run in a terminal:     python3 terminus_zero.py
From the launcher:     python3 terminus_zero.py --fb   (draws straight to the LCD)

Config: ~/.config/terminus-zero.json
  {"url": "http://terminus:8765", "token": "paste-token-here"}
Python standard library only.
"""
import curses
import json
import locale
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

CONFIG = os.path.expanduser(os.environ.get("TZERO_CONFIG", "~/.config/terminus-zero.json"))
THEME_FILE = os.path.join(os.path.dirname(CONFIG), "terminus-zero.theme")
LAST_BACKUP = os.path.join(os.path.dirname(CONFIG), "terminus-zero.lastbackup")
BACKUP_CMD = "/usr/local/bin/terminus-backup"
REFRESH_SECS = 10
MONITOR_SECS = 2

# Direction keys: F up, X or Space down, Z left (Services), C right (Monitor); arrow keys work too
KEYS_UP = (curses.KEY_UP, ord("f"), ord("F"))
KEYS_DOWN = (curses.KEY_DOWN, ord("x"), ord("X"), ord(" "))
KEYS_SERVICES = (curses.KEY_LEFT, ord("z"), ord("Z"))
KEYS_MONITOR = (curses.KEY_RIGHT, ord("c"), ord("C"))

locale.setlocale(locale.LC_ALL, "")
UTF8 = "utf" in (locale.getpreferredencoding(False) or "").lower()
if UTF8:
    BLOCKS = " ▁▂▃▄▅▆▇█"
    FULL, EMPTY, SHADE = "█", "░", "▒"
    DOT_ON, DOT_OFF = "◆", "◇"
    DOWN, UP, CARET = "↓", "↑", "▸"
    FADE_L, FADE_R = "▓▒░", "░▒▓"
    DEG = "°"
else:
    BLOCKS = " ..::=+*##"
    FULL, EMPTY, SHADE = "#", ".", ":"
    DOT_ON, DOT_OFF = "*", "o"
    DOWN, UP, CARET = "v", "^", ">"
    FADE_L, FADE_R = "###", "###"
    DEG = ""

# ------------------------------------------------------------------ themes
# Each colour is (256-colour number, fallback basic colour).
K, R, G, Y, B, M, C, W = (curses.COLOR_BLACK, curses.COLOR_RED, curses.COLOR_GREEN,
                          curses.COLOR_YELLOW, curses.COLOR_BLUE, curses.COLOR_MAGENTA,
                          curses.COLOR_CYAN, curses.COLOR_WHITE)
THEMES = {
    "matrix": {
        "text": (46, G), "dim": (28, G), "accent": (118, G), "title": (46, G),
        "sel": (22, G), "ok": (46, G), "bad": (196, R), "warn": (226, Y),
        "grad": [(22, G), (28, G), (34, G), (40, G), (46, G), (82, G),
                 (118, G), (154, Y), (190, Y), (226, Y), (208, R), (196, R)],
    },
    "cyber": {
        "text": (51, C), "dim": (24, B), "accent": (201, M), "title": (201, M),
        "sel": (53, M), "ok": (51, C), "bad": (197, R), "warn": (220, Y),
        "grad": [(24, B), (31, B), (38, C), (45, C), (51, C), (87, C),
                 (123, C), (141, M), (177, M), (213, M), (201, M), (197, R)],
    },
    "amber": {
        "text": (214, Y), "dim": (94, Y), "accent": (226, Y), "title": (214, Y),
        "sel": (58, Y), "ok": (220, Y), "bad": (196, R), "warn": (208, Y),
        "grad": [(94, Y), (130, Y), (136, Y), (172, Y), (178, Y), (214, Y),
                 (220, Y), (226, Y), (208, R), (202, R), (196, R)],
    },
    "rainbow": {
        "text": (255, W), "dim": (240, W), "accent": (213, M), "title": (213, M),
        "sel": (54, M), "ok": (46, G), "bad": (196, R), "warn": (226, Y),
        "grad": [(21, B), (27, B), (33, B), (39, C), (45, C), (51, C), (48, G),
                 (46, G), (118, G), (190, Y), (226, Y), (220, Y), (214, Y),
                 (208, R), (202, R), (196, R), (199, M), (201, M)],
    },
}
THEME_ORDER = ["matrix", "cyber", "amber", "rainbow"]
ROLES = ["text", "dim", "accent", "ok", "bad", "warn"]  # pairs 1..6
P_TITLE, P_SEL, P_KEY, GRAD0 = 10, 11, 12, 20


# ---------------------------------------------------------------- helpers
def rate(n):
    if n is None:
        return "-"
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024


def gb(n):
    return f"{n / 1024 ** 3:.1f}"


def mb(n):
    if n is None:
        return "  -  "
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:4.1f}G"
    return f"{n / 1024 ** 2:4.0f}M"


def uptime_str(s):
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    return f"{d}d{h}h" if d else (f"{h}h{m}m" if h else f"{m}m")


def ago(t):
    s = int(time.time() - t)
    if s < 3600:
        return f"{max(1, s // 60)}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def load_cfg():
    with open(CONFIG) as f:
        c = json.load(f)
    return c["url"].rstrip("/"), c["token"]


def api(method, path, timeout=6):
    url, token = load_cfg()
    req = urllib.request.Request(url + path, method=method, data=b"" if method == "POST" else None,
                                 headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            return {"ok": False, "error": f"HTTP {e.code}"}


# -------------------------------------------------------------------- app
class App:
    def __init__(self, scr):
        self.scr = scr
        self.data = None
        self.stats = None
        self.screen = "services"
        self.prev_screen = "services"
        self.sel = 0
        self.top = 0
        self.msg = "connecting..."
        self.last = 0
        self.tick = 0
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        scr.timeout(500)
        self.color = curses.has_colors()
        self.rich = False
        self.grad_n = 1
        try:
            self.theme = open(THEME_FILE).read().strip()
        except OSError:
            self.theme = "matrix"
        if self.theme not in THEMES:
            self.theme = "matrix"
        if self.color:
            curses.start_color()
            self.rich = getattr(curses, "COLORS", 8) >= 256
            self.apply_theme()

    # ------------------------------------------------------------ colour
    def col(self, pair):
        return pair[0] if self.rich else pair[1]

    def apply_theme(self):
        t = THEMES[self.theme]
        for i, role in enumerate(ROLES, start=1):
            curses.init_pair(i, self.col(t[role]), K)
        curses.init_pair(P_TITLE, K, self.col(t["title"]))
        curses.init_pair(P_SEL, self.col(t["accent"]) if self.rich else K,
                         self.col(t["sel"]) if self.rich else self.col(t["accent"]))
        curses.init_pair(P_KEY, K, self.col(t["text"]))
        grad = t["grad"] if self.rich else [p for p in t["grad"][::3]] + [t["grad"][-1]]
        self.grad_n = len(grad)
        for i, p in enumerate(grad):
            curses.init_pair(GRAD0 + i, self.col(p), K)
        self.scr.bkgd(" ", curses.color_pair(1))

    def next_theme(self):
        i = (THEME_ORDER.index(self.theme) + 1) % len(THEME_ORDER)
        self.theme = THEME_ORDER[i]
        if self.color:
            self.apply_theme()
        try:
            os.makedirs(os.path.dirname(THEME_FILE), exist_ok=True)
            with open(THEME_FILE, "w") as f:
                f.write(self.theme)
        except OSError:
            pass
        self.msg = f"theme -> {self.theme}"

    def c(self, role, extra=0):
        if not self.color:
            return extra | (curses.A_DIM if role == "dim" else 0)
        idx = {"text": 1, "dim": 2, "accent": 3, "ok": 4, "bad": 5, "warn": 6}[role]
        return curses.color_pair(idx) | extra

    def pair(self, n, extra=0):
        return (curses.color_pair(n) if self.color else 0) | extra

    def grad(self, frac, extra=0):
        if not self.color:
            return extra | (curses.A_BOLD if frac > 0.85 else 0)
        i = int(min(max(frac, 0), 1) * (self.grad_n - 1) + 0.5)
        return curses.color_pair(GRAD0 + i) | extra

    def level(self, pct):
        return "ok" if pct < 60 else ("warn" if pct < 85 else "bad")

    # ------------------------------------------------------------- data
    def refresh(self, quiet=False):
        try:
            self.data = api("GET", "/status")
            if "services" not in self.data:
                self.msg = "ERR " + self.data.get("error", "server error")
                self.data = None
            elif not quiet:
                self.msg = "sync ok " + time.strftime("%H:%M:%S")
        except FileNotFoundError:
            self.msg = "ERR no config " + CONFIG
        except Exception as e:  # network down, Tailscale off, etc.
            self.msg = "ERR link down: " + str(getattr(e, "reason", e))[:40]
        self.last = time.time()

    def refresh_stats(self):
        try:
            s = api("GET", "/stats", timeout=4)
            if "history" in s:
                self.stats = s
                if self.msg.startswith("ERR"):
                    self.msg = "link restored"
            else:
                self.msg = "ERR " + s.get("error", "server error")
        except FileNotFoundError:
            self.msg = "ERR no config " + CONFIG
        except Exception as e:
            self.msg = "ERR link down: " + str(getattr(e, "reason", e))[:40]
        self.last = time.time()

    # ------------------------------------------------------------ boot
    def boot(self):
        """Short fake-terminal boot. Any key skips the animation."""
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        scr.nodelay(True)
        skip = [False]

        def pause(ms):
            if skip[0]:
                return
            scr.refresh()
            curses.napms(ms)
            if scr.getch() != -1:
                skip[0] = True

        def typeout(y, text, attr):
            for i in range(len(text)):
                self.put(y, i, text[i], attr)
                if i % 3 == 0:
                    pause(4)

        def step(y, label, fn):
            dots = max(2, w - len(label) - 10)
            typeout(y, f"{CARET} {label} " + "." * dots, self.c("dim"))
            ok, tag = fn()
            self.put(y, w - 7, "[", self.c("dim"))
            self.put(y, w - 6, f"{tag:^4}", self.c("ok" if ok else "bad", curses.A_BOLD))
            self.put(y, w - 2, "]", self.c("dim"))
            pause(70)
            return ok

        banner = f"{FADE_L} TERMINUS ZERO {FADE_R}"
        self.put(0, max(0, (w - len(banner)) // 2), banner, self.c("accent", curses.A_BOLD))
        byline = "by Justin McMillen"
        self.put(1, max(0, (w - len(byline)) // 2), byline, self.c("dim"))
        pause(250)
        rows = h - 3
        y = 2

        def cfg_ok():
            try:
                load_cfg()
                return True, "OK"
            except Exception:
                return False, "FAIL"

        def link_ok():
            self.refresh()
            if self.data:
                return True, "OK"
            return False, "FAIL"

        good = True
        for label, fn in [("tty init", lambda: (True, "OK")),
                          ("load keyfile", cfg_ok),
                          ("link terminus", link_ok)]:
            if y > rows:
                break
            good = step(y, label, fn) and good
            y += 1
        if good and y <= rows:
            n = len(self.data["services"])
            step(y, "sync services", lambda: (True, str(n)))
            y += 1
        msg = "ACCESS GRANTED" if good else "LINK FAILED"
        self.put(h - 2, max(0, (w - len(msg) - 4) // 2), f"[ {msg} ]",
                 self.c("ok" if good else "bad", curses.A_BOLD | curses.A_REVERSE))
        pause(500 if good else 900)
        scr.nodelay(False)
        scr.timeout(500)
        if not good and not self.msg.startswith("ERR"):
            self.msg = "ERR link down"

    def busy(self, text):
        self.msg = text
        self.draw()
        self.scr.refresh()

    def confirm(self, question):
        self.msg = question + " [y/n]"
        self.draw()
        self.scr.timeout(-1)
        k = self.scr.getch()
        self.scr.timeout(500)
        return k in (ord("y"), ord("Y"))

    # ---------------------------------------------------------- actions
    def toggle(self):
        if not self.data or not self.data["services"]:
            return
        s = self.data["services"][self.sel]
        if s["on"]:
            if s["locked"]:
                self.msg = f"DENIED {s['name']} is locked"
                return
            if not self.confirm(f"kill {s['name']}?"):
                self.msg = "aborted"
                return
            action = "stop"
        else:
            action = "start"
        self.busy(("killing " if action == "stop" else "spawning ") + s["name"] + "...")
        try:
            r = api("POST", f"/service/{s['id']}/{action}", timeout=150)
            self.msg = (f"{s['name']} {'offline' if action == 'stop' else 'online'}"
                        if r.get("ok") else "ERR " + (r.get("error") or r.get("output", ""))[:60])
        except Exception as e:
            self.msg = "ERR " + str(e)[:50]
        self.refresh(quiet=True)

    def lean(self):
        if not self.confirm("engage lean mode?"):
            self.msg = "aborted"
            return
        self.busy("lean mode: killing games...")
        try:
            r = api("POST", "/lean", timeout=300)
            n = len(r.get("stopped", []))
            self.msg = f"lean: {n} offline" + (f", {len(r['errors'])} ERR" if r.get("errors") else "")
        except Exception as e:
            self.msg = "ERR " + str(e)[:50]
        self.refresh(quiet=True)

    def restore(self):
        self.busy("restoring services...")
        try:
            r = api("POST", "/restore", timeout=300)
            n = len(r.get("started", []))
            self.msg = f"restored {n}" + (f", {len(r['errors'])} ERR" if r.get("errors") else "")
        except Exception as e:
            self.msg = "ERR " + str(e)[:50]
        self.refresh(quiet=True)

    def scan(self):
        self.busy("scanning terminus...")
        try:
            r = api("POST", "/scan", timeout=90)
            if not r.get("ok"):
                self.msg = "ERR " + r.get("error", "scan failed")
            else:
                parts = []
                if r.get("added"):
                    parts.append("+" + ", ".join(r["added"]))
                if r.get("removed"):
                    parts.append("-" + ", ".join(r["removed"]))
                if r.get("loose"):
                    parts.append("by hand: " + ", ".join(r["loose"]))
                self.msg = "scan: " + ("; ".join(parts) if parts else "nothing new")
                if r.get("loose"):
                    self.msg = "by hand: " + ", ".join(r["loose"]) + " - see H"
        except Exception as e:
            self.msg = "ERR " + str(e)[:50]
        self.refresh(quiet=True)

    # ----------------------------------------------------------- backup
    def backup(self):
        """Back up the Cardputer to Terminus, with a live progress screen."""
        try:
            with open(CONFIG) as f:
                bk = json.load(f).get("backup")
        except (OSError, ValueError):
            bk = None
        if not bk:
            self.msg = "ERR no backup setup: bash setup-backup.sh"
            return
        if not os.path.exists(BACKUP_CMD):
            self.msg = "ERR run: sudo sh install.sh"
            return
        try:
            last = "last " + ago(os.path.getmtime(LAST_BACKUP))
        except OSError:
            last = "first one"
        if not self.confirm(f"backup? ({last})"):
            self.msg = "aborted"
            return

        cmd = [BACKUP_CMD, "--machine"]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n"] + cmd
        st = {"target": bk.get("target", "?"), "dest": bk.get("dest", "?"), "step": "starting",
              "pct": 0, "speed": "", "eta": "", "result": None, "kind": None, "t0": time.time()}
        lines = queue.Queue()
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError as e:
            self.msg = "ERR " + str(e)[:50]
            return

        def reader():
            for ln in proc.stdout:
                lines.put(ln.rstrip("\n"))
            lines.put(None)
        threading.Thread(target=reader, daemon=True).start()

        self.msg = "backing up..."
        self.scr.timeout(250)
        done = False
        while True:
            try:
                while True:
                    ln = lines.get_nowait()
                    if ln is None:
                        done = True
                        break
                    kind, _, text = ln.partition(" ")
                    if kind == "@step":
                        st["step"] = text
                    elif kind == "@pct":
                        p = (text.split() + ["0", "", ""])[:3]
                        st["pct"], st["speed"], st["eta"] = int(p[0]), p[1], p[2]
                    elif kind in ("@ok", "@warn", "@err"):
                        st["kind"], st["result"] = kind[1:], text
                    elif "password is required" in ln or "a terminal is required" in ln:
                        st["kind"], st["result"] = "err", "no sudo rule: run sudo sh install.sh"
                    elif ln.strip() and not st["result"]:
                        st["step"] = ln.strip()[:60]
            except queue.Empty:
                pass
            if done:
                proc.wait()
                if not st["result"]:
                    st["kind"] = "err"
                    st["result"] = f"backup stopped (code {proc.returncode})"
                break
            self.tick += 1
            self.draw_backup(st)
            k = self.scr.getch()
            if k in (ord("q"), ord("Q"), 27) and proc.poll() is None:
                self.msg = "cancel backup? [y/n]"
                self.draw_backup(st)
                self.scr.timeout(-1)
                if self.scr.getch() in (ord("y"), ord("Y")):
                    proc.terminate()
                    st["step"] = "cancelling..."
                self.msg = "backing up..."
                self.scr.timeout(250)

        if st["kind"] in ("ok", "warn"):
            try:
                with open(LAST_BACKUP, "w") as f:
                    f.write(st["result"] + "\n")
            except OSError:
                pass
            st["pct"] = 100
        self.msg = ("backup ok" if st["kind"] == "ok" else
                    "backup done w/ warnings" if st["kind"] == "warn" else
                    "ERR " + st["result"])[:70]
        self.draw_backup(st, finished=True)
        self.scr.timeout(-1)
        self.scr.getch()
        self.scr.timeout(500)
        self.refresh(quiet=True)

    def draw_backup(self, st, finished=False):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        state = {"ok": "DONE", "warn": "DONE!", "err": "FAILED"}.get(st["kind"], "RUNNING")
        self.title_bar("BAK", state)
        self.put(1, 0, "TO ", self.c("accent", curses.A_BOLD))
        self.put(1, 3, st["target"][: w - 4], self.c("text"))
        self.put(2, 3, st["dest"][: w - 4], self.c("dim"))
        self.put(3, 0, "DO ", self.c("accent", curses.A_BOLD))
        spin = "|/-\\"[self.tick % 4] if not finished else CARET
        self.put(3, 3, f"{spin} {st['step']}"[: w - 4], self.c("text"))
        pct = st["pct"]
        label = f" {pct:3d}%"
        self.bar(4, 0, w - len(label) - 1, pct / 100)
        self.put(4, w - len(label) - 1, label, self.c("ok" if pct == 100 else "text", curses.A_BOLD))
        el = int(time.time() - st["t0"])
        info = f"{st['speed']:<11} left {st['eta'] or '-':<8} {el // 60}:{el % 60:02d}"
        self.put(5, 0, info[: w - 1], self.c("dim"))
        if st["result"]:
            role = {"ok": "ok", "warn": "warn"}.get(st["kind"], "bad")
            text = st["result"]
            for i in range(3):          # wrap the result over up to 3 lines
                if not text or 6 + i >= h - 2:
                    break
                self.put(6 + i, 0, text[: w - 1], self.c(role, curses.A_BOLD if i == 0 else 0))
                text = text[w - 1:]
        self.prompt_line()
        self.key_bar([("ANY", "back")] if finished else [("Q", "cancel")])

    # ------------------------------------------------------ draw helpers
    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and 0 <= x < w:
            try:
                self.scr.addnstr(y, x, text, w - x - (1 if y == h - 1 else 0), attr)
            except curses.error:
                pass

    def title_bar(self, name, right=""):
        w = self.scr.getmaxyx()[1]
        self.put(0, 0, " " * w, self.pair(P_TITLE))
        self.put(0, 0, f"{FADE_L} TERMINUS ZERO//{name} ", self.pair(P_TITLE, curses.A_BOLD))
        if right:
            self.put(0, w - len(right) - 1, right, self.pair(P_TITLE, curses.A_BOLD))

    def prompt_line(self):
        h, w = self.scr.getmaxyx()
        err = self.msg.startswith(("ERR", "DENIED", "LINK"))
        p = "root@terminus:~# "
        if len(p) + len(self.msg) + 1 > w:
            p = "# "
        self.put(h - 2, 0, p, self.c("accent", curses.A_BOLD))
        text = self.msg[: w - len(p) - 1]
        self.put(h - 2, len(p), text, self.c("bad" if err else "text"))
        if self.tick % 2 == 0:
            self.put(h - 2, len(p) + len(text), FULL, self.c("text"))

    def key_bar(self, keys):
        h, w = self.scr.getmaxyx()
        x = 0
        for k, label in keys:
            if x + len(k) + len(label) + 1 > w - 1:
                break
            self.put(h - 1, x, k, self.pair(P_KEY, curses.A_BOLD))
            self.put(h - 1, x + len(k), label + " ", self.c("dim"))
            x += len(k) + len(label) + 1

    def graph(self, y, x, w, h, values, maxval=100.0, fixed_color=None):
        """Bar graph h rows tall, newest sample on the right, gradient by height."""
        vals = values[-w:]
        pad = w - len(vals)
        for i in range(pad):
            self.put(y + h - 1, x + i, BLOCKS[1], self.c("dim"))
        for i, v in enumerate(vals):
            frac = min(max(v / maxval, 0), 1)
            eighths = int(round(frac * h * 8))
            if eighths == 0:
                self.put(y + h - 1, x + pad + i, BLOCKS[1], self.c("dim"))
                continue
            for r in range(h):  # r=0 is the bottom row
                cell = min(max(eighths - r * 8, 0), 8)
                if cell:
                    top = (r + cell / 8) / h
                    attr = fixed_color if fixed_color is not None else self.grad(top)
                    self.put(y + h - 1 - r, x + pad + i, BLOCKS[cell], attr)

    def bar(self, y, x, w, frac):
        """Fill bar with a colour gradient along its length."""
        frac = min(max(frac, 0), 1)
        fill = int(round(frac * w))
        for i in range(fill):
            self.put(y, x + i, FULL, self.grad((i + 1) / w, curses.A_BOLD))
        self.put(y, x + fill, EMPTY * (w - fill), self.c("dim"))

    # ---------------------------------------------------- services screen
    def draw_services(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        d = self.data
        right = "[LEAN]" if d and d.get("lean_mode") else ("ONLINE" if d else "OFFLINE")
        self.title_bar("SVC", right)

        if d:
            m = d["mem"]
            used = m["total"] - m["available"]
            frac = used / m["total"] if m["total"] else 0
            label = f" {gb(m['available'])}G free"
            barw = max(5, w - len(label) - 5)
            self.put(1, 0, "MEM", self.c("accent", curses.A_BOLD))
            self.bar(1, 4, barw, frac)
            self.put(1, 4 + barw, label, self.c(self.level(frac * 100)))

        list_top, list_h = 2, max(1, h - 4)
        svcs = d["services"] if d else []
        if not d:
            self.put(3, 2, "-- no link to terminus --", self.c("bad"))
            self.put(4, 2, "check tailscale / wifi, R retry", self.c("dim"))
        self.sel = min(self.sel, max(0, len(svcs) - 1))
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + list_h:
            self.top = self.sel - list_h + 1
        name_w = max(4, w - 18)
        for i, s in enumerate(svcs[self.top:self.top + list_h]):
            idx = self.top + i
            y = list_top + i
            selected = idx == self.sel
            base = self.pair(P_SEL, curses.A_BOLD) if selected else self.c("text")
            if selected:
                self.put(y, 0, " " * (w - 1), base)
            self.put(y, 0, CARET if selected else " ", self.c("accent", curses.A_BOLD) | (self.pair(P_SEL) if selected else 0))
            self.put(y, 2, DOT_ON if s["on"] else DOT_OFF,
                     (self.c("ok" if s["on"] else "bad", curses.A_BOLD)) if not selected else base)
            name = s["name"][:name_w]
            self.put(y, 4, f"{name:<{name_w}}", base)
            tag = "*" if s["locked"] else ("~" if s["lean"] else " ")
            self.put(y, 4 + name_w, tag, self.c("warn") if not selected else base)
            state = "[ON ]" if s["on"] else "[OFF]"
            self.put(y, 6 + name_w, state,
                     self.c("ok" if s["on"] else "bad", curses.A_BOLD) if not selected else base)
            if s["on"]:
                self.put(y, 12 + name_w, mb(s["mem"]), self.c("dim") if not selected else base)

        self.prompt_line()
        self.key_bar([("ENT", "tgl"), ("L", "lean"), ("N", "norm"), ("S", "scan"),
                      ("B", "bak"), ("H", "help")])

    # ----------------------------------------------------- monitor screen
    def draw_monitor(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        s = self.stats
        if not s:
            self.title_bar("MONITOR", "OFFLINE")
            self.put(2, 2, "-- waiting for telemetry --", self.c("dim"))
            self.prompt_line()
            self.key_bar([("Z", "svc"), ("R", "retry"), ("H", "help"), ("Q", "quit")])
            return

        hist = s["history"]
        cpu = hist["cpu"][-1] if hist["cpu"] else 0
        memp = hist["mem"][-1] if hist["mem"] else 0
        temp = s.get("temp")
        right = f"up {uptime_str(s['uptime'])}"
        if temp is not None:
            right += f" {temp:.0f}{DEG}C"
        self.title_bar("MON", right)
        if temp is not None and temp >= 70:
            self.put(0, w - len(f"{temp:.0f}{DEG}C") - 1, f"{temp:.0f}{DEG}C",
                     self.c("bad", curses.A_BOLD | curses.A_REVERSE))

        fixed = 8   # title, cpu label, mem label, swap, disk, net, prompt, keys
        spare = max(2, h - fixed)
        cpu_h = max(1, spare // 2)
        mem_h = max(1, spare - cpu_h)
        gw = w - 1
        y = 1

        # CPU
        self.put(y, 0, "CPU", self.c("accent", curses.A_BOLD))
        self.put(y, 4, f"{cpu:3.0f}%", self.c(self.level(cpu), curses.A_BOLD))
        cores = hist.get("cores") or []
        cx = 10
        if cores:
            cw = max(3, (w - cx - 1) // len(cores) - 1)
            for c in cores:
                if cx + cw >= w:
                    break
                self.bar(y, cx, cw, c / 100)
                cx += cw + 1
        y += 1
        self.graph(y, 0, gw, cpu_h, hist["cpu"])
        y += cpu_h

        # RAM
        m = s["mem"]
        used = m["total"] - m["available"]
        self.put(y, 0, "RAM", self.c("accent", curses.A_BOLD))
        self.put(y, 4, f"{memp:3.0f}%", self.c(self.level(memp), curses.A_BOLD))
        self.put(y, 10, f"{gb(used)}/{gb(m['total'])}G", self.c("text"))
        load = f"ld {s['load'][0]:.2f}"
        self.put(y, w - len(load) - 1, load, self.c(self.level(100 * s["load"][0] / max(1, s["ncpu"]))))
        y += 1
        self.graph(y, 0, gw, mem_h, hist["mem"])
        y += mem_h

        # SWAP / DISK
        def meter(y, label, used, total, unit_fmt):
            txt = " " + unit_fmt(used, total)
            self.put(y, 0, label, self.c("accent", curses.A_BOLD))
            bw = max(3, w - 5 - len(txt) - 1)
            self.bar(y, 5, bw, used / total if total else 0)
            self.put(y, 5 + bw, txt, self.c("text"))

        if m["swap_total"]:
            meter(y, "SWP", m["swap_total"] - m["swap_free"], m["swap_total"],
                  lambda u, t: f"{gb(u)}/{gb(t)}G")
        else:
            self.put(y, 0, "SWP", self.c("accent", curses.A_BOLD))
            self.put(y, 5, "-- none --", self.c("dim"))
        y += 1
        disks = s.get("disks") or []
        root = next((d for d in disks if d["mount"] == "/"), disks[0] if disks else None)
        if root:
            meter(y, "DSK", root["used"], root["total"],
                  lambda u, t: f"{u / 1024 ** 3:.0f}/{t / 1024 ** 3:.0f}G")
        y += 1

        # NET
        rx = hist["rx"][-1] if hist["rx"] else 0
        tx = hist["tx"][-1] if hist["tx"] else 0
        self.put(y, 0, "NET", self.c("accent", curses.A_BOLD))
        x = 4
        self.put(y, x, DOWN, self.c("ok", curses.A_BOLD))
        self.put(y, x + 1, rate(rx), self.c("text"))
        x += 2 + len(rate(rx))
        self.put(y, x, UP, self.c("warn", curses.A_BOLD))
        self.put(y, x + 1, rate(tx), self.c("text"))
        x += 2 + len(rate(tx))
        if x < w - 4:
            both = [a + b for a, b in zip(hist["rx"], hist["tx"])]
            self.graph(y, x, w - x - 1, 1, both, maxval=max(both + [1]))

        self.prompt_line()
        self.key_bar([("Z", "svc"), ("T", "thm"), ("R", "rfsh"), ("B", "bak"), ("H", "help"),
                      ("Q", "quit")])

    # -------------------------------------------------------- help screen
    def draw_help(self):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        self.title_bar("HELP", "any key")
        rows = [
            [("F", "up"), ("X", "down"), ("SPC", "down")],
            [("Z", "services"), ("C", "monitor"), ("ENT", "on/off")],
            [("L", "lean"), ("N", "normal"), ("S", "scan")],
            [("T", "theme"), ("R", "refresh"), ("Q", "quit")],
            [("B", "backup"), ("M", "switch"), ("H", "help")],
        ]
        y = 1
        for row in rows:
            x = 0
            for k, label in row:
                self.put(y, x, k, self.pair(P_KEY, curses.A_BOLD))
                self.put(y, x + len(k) + 1, label, self.c("text"))
                x += 13
            y += 1
        if y < h - 3:
            self.put(y, 0, ("\u2500" if UTF8 else "-") * (w - 1), self.c("dim"))
            y += 1
        lines = [("App started by hand? On Terminus:", "warn", 0),
                 (" sudo terminus-scan", "ok", curses.A_BOLD),
                 ("then answer Y, and press S here", "dim", 0)]
        for text, role, extra in lines:
            if y >= h:
                break
            self.put(y, 0, text[: w - 1], self.c(role, extra))
            y += 1

    def draw(self):
        if self.screen == "help":
            self.draw_help()
        elif self.screen == "monitor":
            self.draw_monitor()
        else:
            self.draw_services()

    # ------------------------------------------------------------- loop
    def run(self):
        self.boot()
        while True:
            self.tick += 1
            self.draw()
            k = self.scr.getch()
            if self.screen == "help":
                if k != -1:
                    self.screen = self.prev_screen
                    self.msg = ""
                continue
            mon = self.screen == "monitor"
            if k in (ord("h"), ord("H"), ord("?")):
                self.prev_screen = self.screen
                self.screen = "help"
                continue
            if k == -1:
                if mon and time.time() - self.last > MONITOR_SECS:
                    self.refresh_stats()
                elif not mon and time.time() - self.last > REFRESH_SECS:
                    self.refresh(quiet=True)
                continue
            n = len(self.data["services"]) if self.data else 0
            if k in (ord("q"), ord("Q"), 27):
                return
            elif k in (ord("t"), ord("T")):
                self.next_theme()
            elif k in (ord("b"), ord("B")):
                self.backup()
            elif k in KEYS_SERVICES and not mon or k in KEYS_MONITOR and mon:
                continue                          # already on that screen
            elif k in (ord("m"), ord("M"), 9) + KEYS_SERVICES + KEYS_MONITOR:
                self.screen = "services" if mon else "monitor"
                self.busy("loading...")
                if self.screen == "monitor":
                    self.refresh_stats()
                    if not self.msg.startswith("ERR"):
                        self.msg = "telemetry online"
                else:
                    self.refresh()
            elif mon:
                if k in (ord("r"), ord("R")):
                    self.refresh_stats()
            elif k in KEYS_UP and n:
                self.sel = (self.sel - 1) % n
            elif k in KEYS_DOWN and n:
                self.sel = (self.sel + 1) % n
            elif k in (10, 13, curses.KEY_ENTER):
                self.toggle()
            elif k in (ord("l"), ord("L")):
                self.lean()
            elif k in (ord("n"), ord("N")):
                self.restore()
            elif k in (ord("s"), ord("S")):
                self.scan()
            elif k in (ord("r"), ord("R")):
                self.busy("resyncing...")
                self.refresh()


def main():
    if "--fb" in sys.argv:              # started from the launcher: draw straight to the LCD
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import zerofb
        return zerofb.run(App)
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda scr: App(scr).run())


if __name__ == "__main__":
    main()

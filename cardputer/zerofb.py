"""
zerofb - draws Terminus Zero straight onto the CardputerZero's screen.

When Terminus Zero is started from the launcher there is no terminal, so this
module stands in for curses: the app draws into a grid of character cells as
usual, and we paint that grid onto the LCD framebuffer with PIL and read the
keyboard with evdev (the same way Gravy does).

Used by:  python3 terminus_zero.py --fb
Needs:    python3-pil python3-numpy python3-evdev fonts-dejavu-core
"""
import curses
import glob
import os
import queue
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageFont

W, H = 320, 170          # CardputerZero LCD
FONT_SIZE = 13           # 8 x 17 px cells -> 40 x 10 characters
CELL_W, CELL_H = 8, 17
IDLE_DARK_SECS = 180     # screen goes dark after this long with no keys (any key wakes it)
LOG = os.path.expanduser("~/terminus-zero.log")


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
    except OSError:
        pass


# ------------------------------------------------------------ display
def find_fb():
    if os.path.exists("/dev/fb_lcd"):
        return "/dev/fb_lcd"
    try:
        with open("/proc/fb") as f:
            for ln in f:
                num, _, name = ln.strip().partition(" ")
                if any(w in name.lower() for w in ("st7789", "fbtft", "mipi", "dbi")):
                    return "/dev/fb%s" % num
    except OSError:
        pass
    return "/dev/fb0"


class FrameBuffer:
    def __init__(self, dev):
        real = os.path.realpath(dev)
        base = "/sys/class/graphics/" + os.path.basename(real)

        def rd(n, d):
            try:
                with open(os.path.join(base, n)) as f:
                    return f.read().strip()
            except OSError:
                return d
        self.bpp = int(rd("bits_per_pixel", "16"))
        vw, vh = (int(x) for x in rd("virtual_size", "%d,%d" % (W, H)).split(","))
        self.w, self.h = vw, vh
        self.stride = int(rd("stride", str(vw * self.bpp // 8)))
        self.rotate = (vw, vh) == (H, W)
        self.fd = open(dev, "r+b", buffering=0)

    def show(self, img):
        import numpy as np
        if self.rotate:
            img = img.transpose(Image.Transpose.ROTATE_90)
        if img.size != (self.w, self.h):
            canvas = Image.new("RGB", (self.w, self.h))
            canvas.paste(img, (0, 0))
            img = canvas
        if self.bpp == 16:
            a = np.asarray(img, dtype=np.uint16)
            px = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
            data, bpr = px.astype("<u2").tobytes(), self.w * 2
        else:
            b = np.asarray(img.convert("RGBA"), dtype=np.uint8)[..., [2, 1, 0, 3]]
            data, bpr = b.tobytes(), self.w * 4
        self.fd.seek(0)
        if self.stride == bpr:
            self.fd.write(data)
        else:
            for y in range(self.h):
                self.fd.seek(y * self.stride)
                self.fd.write(data[y * bpr:(y + 1) * bpr])

    def clear(self):
        try:
            self.show(Image.new("RGB", (W, H)))
            self.fd.close()
        except OSError:
            pass


def set_backlight(pct):
    """Only writes when the value changes, so it's cheap to call often."""
    for d in glob.glob("/sys/class/backlight/*"):
        try:
            try:
                with open(d + "/max_brightness") as f:
                    mx = max(1, int(f.read().strip() or 1))
            except (OSError, ValueError):
                mx = 1
            want = 0 if pct <= 0 else max(1, round(mx * pct / 100.0))
            with open(d + "/brightness") as f:
                cur = int(f.read().strip() or 0)
            if cur != want:
                with open(d + "/brightness", "w") as f:
                    f.write(str(want))
        except (OSError, ValueError):
            pass


def xterm_rgb(n):
    if n is None or n < 0:
        n = 0
    base = [(0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0), (0, 0, 238), (205, 0, 205),
            (0, 205, 205), (229, 229, 229), (127, 127, 127), (255, 0, 0), (0, 255, 0),
            (255, 255, 0), (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255)]
    if n < 16:
        return base[n]
    if n < 232:
        n -= 16
        v = [0, 95, 135, 175, 215, 255]
        return (v[n // 36], v[(n // 6) % 6], v[n % 6])
    g = 8 + (n - 232) * 10
    return (g, g, g)


def load_font(bold):
    name = "DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf"
    for d in ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu"):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return ImageFont.truetype(p, FONT_SIZE)
    return ImageFont.load_default()


# ------------------------------------------------------------ keyboard
NAMED = {"KEY_SPACE": 32, "KEY_ENTER": 10, "KEY_KPENTER": 10, "KEY_ESC": 27, "KEY_GRAVE": 27,
         "KEY_UP": curses.KEY_UP, "KEY_DOWN": curses.KEY_DOWN, "KEY_LEFT": curses.KEY_LEFT,
         "KEY_RIGHT": curses.KEY_RIGHT, "KEY_BACKSPACE": 127, "KEY_DELETE": 127, "KEY_TAB": 9}
PUNCT = {"KEY_MINUS": "-_", "KEY_EQUAL": "=+", "KEY_LEFTBRACE": "[{", "KEY_RIGHTBRACE": "]}",
         "KEY_BACKSLASH": "\\|", "KEY_SEMICOLON": ";:", "KEY_APOSTROPHE": "'\"",
         "KEY_COMMA": ",<", "KEY_DOT": ".>", "KEY_SLASH": "/?"}
SHIFT_DIGITS = dict(zip("1234567890", "!@#$%^&*()"))
SHIFTS = {"KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"}


def decode(name, shift, caps):
    if name in NAMED:
        return NAMED[name]
    if name in PUNCT:
        return ord(PUNCT[name][1 if shift else 0])
    if name.startswith("KEY_") and len(name) == 5:
        c = name[4]
        if c.isalpha():
            return ord(c.upper() if shift != caps else c.lower())
        if c.isdigit():
            return ord(SHIFT_DIGITS[c] if shift else c)
    return None


class Keyboard(threading.Thread):
    def __init__(self, q):
        super().__init__(daemon=True)
        self.q, self.devs = q, []
        self.shift = self.caps = False
        self.stop_flag = False

    def _open(self, evdev, ecodes):
        for p in evdev.list_devices():
            try:
                dev = evdev.InputDevice(p)
                caps = dev.capabilities().get(ecodes.EV_KEY, [])
                if ecodes.KEY_A in caps and ecodes.KEY_SPACE in caps:
                    if "tca8418" in dev.name.lower():
                        try:
                            dev.grab()   # keep keys away from the launcher while we run
                        except OSError:
                            pass
                    self.devs.append(dev)
                else:
                    dev.close()
            except OSError:
                continue

    def run(self):
        try:
            import evdev
            from evdev import ecodes
        except ImportError:
            log("python3-evdev is missing")
            return
        import select
        while not self.stop_flag:
            if not self.devs:
                self._open(evdev, ecodes)
                if not self.devs:
                    time.sleep(1)
                    continue
            try:
                r, _, _ = select.select(self.devs, [], [], 0.2)
            except (OSError, ValueError):
                self.release(close=True)
                continue
            for dev in r:
                try:
                    for ev in dev.read():
                        if ev.type != ecodes.EV_KEY:
                            continue
                        name = ecodes.KEY.get(ev.code)
                        if isinstance(name, list):
                            name = name[0]
                        if not name:
                            continue
                        if name in SHIFTS:
                            self.shift = ev.value != 0
                            continue
                        if ev.value not in (1, 2):
                            continue
                        if name == "KEY_CAPSLOCK":
                            if ev.value == 1:
                                self.caps = not self.caps
                            continue
                        k = decode(name, self.shift, self.caps)
                        if k is not None:
                            self.q.put(k)
                except BlockingIOError:
                    continue
                except OSError:
                    self.release(close=True)
                    break

    def release(self, close=False):
        for d in self.devs:
            try:
                d.ungrab()
            except OSError:
                pass
            if close:
                try:
                    d.close()
                except OSError:
                    pass
        if close:
            self.devs = []


# ------------------------------------------------------------ the "screen"
class Screen:
    """Looks like a curses window to the app; paints onto the LCD."""

    def __init__(self, fb, keys, pairs):
        self.fb, self.keys, self.pairs = fb, keys, pairs
        self.font, self.bold = load_font(False), load_font(True)
        self.cols, self.rows = W // CELL_W, H // CELL_H
        self.ox = (W - self.cols * CELL_W) // 2
        self.oy = (H - self.rows * CELL_H) // 2
        self.bg_attr = 0
        self.delay = None
        self.last = None
        self.last_key = time.time()
        self.dark = False
        self.last_light = 0.0
        self.erase()

    # curses-window methods the app uses
    def getmaxyx(self):
        return self.rows, self.cols

    def erase(self):
        self.grid = [[(" ", self.bg_attr)] * self.cols for _ in range(self.rows)]

    def bkgd(self, ch, attr):
        self.bg_attr = attr

    def addnstr(self, y, x, text, n, attr=0):
        if not (0 <= y < self.rows):
            raise curses.error("off screen")
        row = self.grid[y]
        for i, ch in enumerate(text[:n]):
            if 0 <= x + i < self.cols:
                row[x + i] = (ch, attr)

    def timeout(self, ms):
        self.delay = None if ms < 0 else ms / 1000.0

    def nodelay(self, flag):
        self.delay = 0 if flag else None

    def refresh(self):
        self._backlight_tick()
        if self.dark:
            return
        snap = tuple(tuple(r) for r in self.grid)
        if snap != self.last:
            self.fb.show(self.render())
            self.last = snap

    def getch(self):
        self.refresh()
        end = None if self.delay is None else time.time() + self.delay
        while True:
            wait = 0.5 if end is None else max(0.0, min(0.5, end - time.time()))
            try:
                k = self.keys.get(timeout=wait) if wait > 0 else self.keys.get_nowait()
            except queue.Empty:
                self._backlight_tick()
                if end is not None and time.time() >= end:
                    return -1
                continue
            self.last_key = time.time()
            if self.dark:                    # first key just wakes the screen
                self.dark = False
                self.last = None
                set_backlight(100)
                self.refresh()
                continue
            return k

    # drawing
    def _backlight_tick(self):
        now = time.time()
        if now - self.last_light < 1:
            return
        self.last_light = now
        if not self.dark and now - self.last_key > IDLE_DARK_SECS:
            self.dark = True
            set_backlight(0)
        elif not self.dark:
            set_backlight(100)       # the launcher may have dimmed it while we hold the keyboard

    def _colors(self, attr):
        pair = (attr & curses.A_COLOR) >> 8
        f, b = self.pairs.get(pair, (7, 0))
        fg, bg = xterm_rgb(f), xterm_rgb(b)
        if attr & curses.A_REVERSE:
            fg, bg = bg, fg
        if attr & curses.A_DIM:
            fg = tuple(c // 2 for c in fg)
        return fg, bg

    def render(self):
        img = Image.new("RGB", (W, H), self._colors(self.bg_attr)[1])
        d = ImageDraw.Draw(img)
        blocks = " ▁▂▃▄▅▆▇█"
        for y, row in enumerate(self.grid):
            Y = self.oy + y * CELL_H
            for x, (ch, attr) in enumerate(row):
                X = self.ox + x * CELL_W
                fg, bg = self._colors(attr)
                d.rectangle([X, Y, X + CELL_W - 1, Y + CELL_H - 1], fill=bg)
                if ch == " ":
                    continue
                if ch in blocks:     # crisp bar-graph blocks
                    hh = CELL_H * blocks.index(ch) // 8
                    d.rectangle([X, Y + CELL_H - hh, X + CELL_W - 1, Y + CELL_H - 1], fill=fg)
                elif ch == "░":  # light shade: a dotted pattern reads better than the glyph
                    for py in range(Y + 1, Y + CELL_H, 3):
                        for px in range(X + (py // 3) % 2, X + CELL_W, 2):
                            d.point((px, py), fill=fg)
                else:
                    d.text((X, Y), ch, font=self.bold if attr & curses.A_BOLD else self.font,
                           fill=fg)
        return img


def install_curses_shim(screen):
    """Point the curses calls the app makes at our screen."""
    curses.curs_set = lambda *a: 0
    curses.has_colors = lambda: True
    curses.start_color = lambda: None
    curses.use_default_colors = lambda: None
    curses.COLORS = 256
    curses.init_pair = lambda n, f, b: screen.pairs.__setitem__(n, (f, b))
    curses.color_pair = lambda n: (n & 0xFF) << 8

    def napms(ms):
        screen.refresh()
        time.sleep(ms / 1000.0)
    curses.napms = napms


def run(app_class):
    keys = queue.Queue()
    kb = Keyboard(keys)
    kb.start()
    fb = FrameBuffer(os.environ.get("TZERO_FB") or find_fb())
    set_backlight(100)
    screen = Screen(fb, keys, {})
    install_curses_shim(screen)
    log("started")
    try:
        app_class(screen).run()
    except Exception:  # noqa: BLE001
        import traceback
        log("crash:\n" + traceback.format_exc())
        raise
    finally:
        kb.stop_flag = True
        kb.release()
        fb.clear()
        log("exited")

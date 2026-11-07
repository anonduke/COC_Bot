"""
game.py - shared screen + input layer for the COC bot.

Everything in the bot talks to the game through this module, in REFERENCE
game pixels: a 1600x900 (16:9) frame of the Android screen, with (0, 0) at the
top-left of the game picture (no emulator title bar / side toolbar).

Why: the bot has to run on other machines (the server) where the monitor size,
Windows display scaling and LDPlayer window size are all different. Working in
one fixed reference frame and converting at the edges makes every coordinate
and template in the bot independent of all of that.

Two backends:
  * "adb"    (preferred) - screenshots via `adb exec-out screencap`, taps and
             swipes via `adb shell input`. Works whatever the window size,
             position, DPI scaling, or even if the window is covered. The
             mouse is never touched, so the machine stays usable.
  * "window" (fallback)  - pyautogui screenshots/clicks on LDPlayer's render
             area, found via win32 and scaled to the reference frame.
  * "auto"   (default)   - adb if an LDPlayer device is reachable, else window.

Override with environment variables (handy on the server) or edit SETTINGS:
  COC_BACKEND=adb|window|auto   COC_ADB=C:\\path\\to\\adb.exe
  COC_ADB_SERIAL=emulator-5554  COC_WINDOW_TITLE=LDPlayer

Requirement on any machine: LDPlayer's Android resolution must be 16:9
(1600x900 recommended, 1280x720 / 1920x1080 also fine). Template images in
ui/ were captured at 1600x900; the older images in misc/ heros/ troops/
buildings/ were captured at 1280x720 and are scaled automatically.
"""
import ctypes
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
from random import randint

import cv2
import numpy as np

# Must happen before pyautogui/win32 read any coordinates: makes Windows
# report real (physical) pixels even when display scaling is 125%/150%.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import pyautogui
import pytesseract

# ---------------------------------------------------------------------------
#  SETTINGS
# ---------------------------------------------------------------------------
REF_W, REF_H = 1600, 900
LEGACY_TEMPLATE_SCALE = 1.25          # 1280x720 -> 1600x900
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SETTINGS = {
    "backend": os.environ.get("COC_BACKEND", "auto"),
    "adb_path": os.environ.get("COC_ADB", ""),
    "adb_serial": os.environ.get("COC_ADB_SERIAL", ""),
    "window_title": os.environ.get("COC_WINDOW_TITLE", "LDPlayer"),
    "tesseract": os.environ.get("COC_TESSERACT", r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
}

_ADB_CANDIDATES = [
    r"C:\LDPlayer\LDPlayer9\adb.exe",
    r"D:\LDPlayer\LDPlayer9\adb.exe",
    r"E:\LDPlayer\LDPlayer9\adb.exe",
    r"C:\Program Files\LDPlayer\LDPlayer9\adb.exe",
    r"C:\LDPlayer\LDPlayer4.0\adb.exe",
]

if os.path.exists(SETTINGS["tesseract"]):
    pytesseract.pytesseract.tesseract_cmd = SETTINGS["tesseract"]

log = logging.getLogger("game")


# ---------------------------------------------------------------------------
#  ADB BACKEND
# ---------------------------------------------------------------------------
class AdbBackend:
    name = "adb"

    def __init__(self, adb_path, serial):
        self.adb = adb_path
        self.serial = serial
        self.dev_w, self.dev_h = REF_W, REF_H
        self._shell = None
        self._lock = threading.Lock()
        self._refresh_size()

    def _cmd(self, *args):
        return [self.adb, "-s", self.serial, *args]

    def _refresh_size(self):
        try:
            out = subprocess.run(self._cmd("shell", "wm", "size"), capture_output=True,
                                 text=True, timeout=10).stdout
            m = re.findall(r"(\d+)x(\d+)", out)
            if m:
                w, h = map(int, m[-1])   # last line = override size if one is set
                self.dev_w, self.dev_h = max(w, h), min(w, h)
        except Exception:
            log.warning(f"adb wm size failed: {traceback.format_exc()}")
        ratio = self.dev_w / self.dev_h
        if abs(ratio - 16 / 9) > 0.02:
            log.warning(f"LDPlayer resolution {self.dev_w}x{self.dev_h} is not 16:9 - "
                        f"coordinates may be off. Set LDPlayer to 1600x900.")
        log.info(f"ADB backend: {self.adb} serial={self.serial} device={self.dev_w}x{self.dev_h}")

    def screenshot(self):
        r = subprocess.run(self._cmd("exec-out", "screencap"), capture_output=True, timeout=15)
        b = r.stdout
        if len(b) < 16:
            raise RuntimeError(f"screencap returned {len(b)} bytes: {r.stderr[:200]!r}")
        w, h = int.from_bytes(b[0:4], "little"), int.from_bytes(b[4:8], "little")
        px = w * h * 4
        img = np.frombuffer(b[len(b) - px:], np.uint8).reshape(h, w, 4)
        img = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
        if h > w:  # portrait buffer (shouldn't happen for CoC) - rotate to landscape
            img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
        return img

    def _ensure_shell(self):
        if self._shell is None or self._shell.poll() is not None:
            self._shell = subprocess.Popen(self._cmd("shell"), stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           text=True, bufsize=1)

    def _run(self, command):
        """Run one shell command on the persistent shell and wait for it to
        finish, so Python-side sleeps between taps mean what they say."""
        with self._lock:
            for attempt in range(2):
                try:
                    self._ensure_shell()
                    self._shell.stdin.write(f"{command}; echo __ok__\n")
                    self._shell.stdin.flush()
                    deadline = time.time() + 10
                    while time.time() < deadline:
                        line = self._shell.stdout.readline()
                        if not line or "__ok__" in line:
                            break
                    return
                except Exception:
                    log.warning(f"adb shell error, restarting: {traceback.format_exc()}")
                    try:
                        self._shell.kill()
                    except Exception:
                        pass
                    self._shell = None

    def _dev(self, x, y):
        return int(round(x * self.dev_w / REF_W)), int(round(y * self.dev_h / REF_H))

    def tap(self, x, y):
        dx, dy = self._dev(x, y)
        self._run(f"input tap {dx} {dy}")

    def swipe(self, x1, y1, x2, y2, ms):
        a, b = self._dev(x1, y1)
        c, d = self._dev(x2, y2)
        self._run(f"input swipe {a} {b} {c} {d} {int(ms)}")

    def key(self, code):
        self._run(f"input keyevent {code}")


# ---------------------------------------------------------------------------
#  WINDOW BACKEND (pyautogui on the LDPlayer render area)
# ---------------------------------------------------------------------------
def _render_rect(title):
    """Screen rect (L, T, R, B) of LDPlayer's game picture, in physical px."""
    import win32gui
    top = win32gui.FindWindow(None, title)
    if not top:
        # partial title match (e.g. "LDPlayer-1" for a second instance)
        found = []

        def _cb(h, _):
            if title.lower() in win32gui.GetWindowText(h).lower() and win32gui.IsWindowVisible(h):
                found.append(h)
            return True
        win32gui.EnumWindows(_cb, None)
        top = found[0] if found else 0
    if not top:
        return None
    best = []

    def _child(h, _):
        if win32gui.GetWindowText(h) == "TheRender" or win32gui.GetClassName(h) == "RenderWindow":
            best.append(win32gui.GetWindowRect(h))
        return True
    try:
        win32gui.EnumChildWindows(top, _child, None)
    except Exception:
        pass
    if best:
        return best[0]
    # Fallback: client area minus LDPlayer's title bar / right toolbar guess
    l, t, r, b = win32gui.GetWindowRect(top)
    return l + 2, t + 34, r - 38, b - 2


class WindowBackend:
    name = "window"

    def __init__(self, title):
        self.title = title

    def rect(self):
        r = _render_rect(self.title)
        if not r:
            raise RuntimeError(f"No '{self.title}' window found")
        return r

    def activate(self):
        import pygetwindow as gw
        wins = gw.getWindowsWithTitle(self.title)
        if wins:
            w = wins[0]
            try:
                if w.isMinimized:
                    w.restore()
                w.activate()
            except Exception:
                pass
        return bool(wins)

    def screenshot(self):
        l, t, r, b = self.rect()
        img = pyautogui.screenshot(region=(l, t, r - l, b - t))
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    def _scr(self, x, y):
        l, t, r, b = self.rect()
        return int(l + x * (r - l) / REF_W), int(t + y * (b - t) / REF_H)

    def tap(self, x, y):
        sx, sy = self._scr(x, y)
        pyautogui.click(sx, sy)

    def swipe(self, x1, y1, x2, y2, ms):
        a, b = self._scr(x1, y1)
        c, d = self._scr(x2, y2)
        pyautogui.moveTo(a, b)
        pyautogui.mouseDown()
        pyautogui.moveTo(c, d, duration=ms / 1000)
        time.sleep(0.15)
        pyautogui.mouseUp()

    def key(self, code):
        if code == 4:   # Android BACK -> LDPlayer maps Esc to back
            pyautogui.press("esc")


# ---------------------------------------------------------------------------
#  BACKEND SELECTION
# ---------------------------------------------------------------------------
_backend = None
_backend_lock = threading.Lock()


def _find_adb():
    if SETTINGS["adb_path"] and os.path.exists(SETTINGS["adb_path"]):
        return SETTINGS["adb_path"]
    for p in _ADB_CANDIDATES:
        if os.path.exists(p):
            return p
    # Running LDPlayer process -> adb.exe sits next to dnplayer.exe
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            if (proc.info["name"] or "").lower() == "dnplayer.exe" and proc.info["exe"]:
                p = os.path.join(os.path.dirname(proc.info["exe"]), "adb.exe")
                if os.path.exists(p):
                    return p
    except Exception:
        pass
    return shutil.which("adb")


def _find_serial(adb):
    if SETTINGS["adb_serial"]:
        subprocess.run([adb, "connect", SETTINGS["adb_serial"]], capture_output=True, timeout=10) \
            if ":" in SETTINGS["adb_serial"] else None
        return SETTINGS["adb_serial"]
    out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15).stdout
    devs = [l.split("\t")[0] for l in out.splitlines() if l.endswith("\tdevice")]
    if not devs:
        subprocess.run([adb, "connect", "127.0.0.1:5555"], capture_output=True, timeout=10)
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15).stdout
        devs = [l.split("\t")[0] for l in out.splitlines() if l.endswith("\tdevice")]
    if not devs:
        return None
    devs.sort(key=lambda d: (not d.startswith("emulator-"), d))
    return devs[0]


def backend():
    global _backend
    with _backend_lock:
        if _backend is not None:
            return _backend
        choice = SETTINGS["backend"].lower()
        if choice in ("auto", "adb"):
            try:
                adb = _find_adb()
                serial = _find_serial(adb) if adb else None
                if adb and serial:
                    _backend = AdbBackend(adb, serial)
                    return _backend
                msg = f"ADB not available (adb={adb}, device={serial})"
                if choice == "adb":
                    raise RuntimeError(msg)
                log.warning(msg + " - falling back to window backend")
            except Exception:
                if choice == "adb":
                    raise
                log.warning(f"ADB init failed, using window backend: {traceback.format_exc()}")
        _backend = WindowBackend(SETTINGS["window_title"])
        log.info("Window backend (pyautogui) in use")
        return _backend


def reset_backend():
    """Forget the current backend (e.g. after the emulator restarted)."""
    global _backend
    with _backend_lock:
        _backend = None


# ---------------------------------------------------------------------------
#  SCREEN
# ---------------------------------------------------------------------------
def screenshot():
    """Current game frame as BGR ndarray, always REF_W x REF_H."""
    img = backend().screenshot()
    if img.shape[1] != REF_W or img.shape[0] != REF_H:
        img = cv2.resize(img, (REF_W, REF_H), interpolation=cv2.INTER_AREA)
    return img


def activate_window():
    """Bring LDPlayer to the front (only needed for zoom / window backend)."""
    try:
        import pygetwindow as gw
        wins = gw.getWindowsWithTitle(SETTINGS["window_title"])
        if not wins:
            return False
        w = wins[0]
        if w.isMinimized:
            w.restore()
        try:
            w.activate()
        except Exception:
            pass
        return True
    except Exception:
        log.warning(f"activate_window failed: {traceback.format_exc()}")
        return False


def is_ready():
    """True if the game can be reached (device/window present)."""
    try:
        screenshot()
        return True
    except Exception:
        log.error(f"Game not reachable: {traceback.format_exc()}")
        reset_backend()
        return False


# ---------------------------------------------------------------------------
#  TEMPLATES
# ---------------------------------------------------------------------------
_tpl_cache = {}


def _resolve(path):
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


def template_scale(path):
    """ui/ images were captured at 1600x900; everything older at 1280x720."""
    p = path.replace("\\", "/").lower()
    return 1.0 if p.startswith("ui/") or "/ui/" in p else LEGACY_TEMPLATE_SCALE


def _template(path, scale):
    key = (path, round(scale, 3))
    if key not in _tpl_cache:
        img = cv2.imread(_resolve(path), cv2.IMREAD_COLOR)
        if img is None:
            log.error(f"Template not found: {path}")
            _tpl_cache[key] = None
        else:
            if abs(scale - 1.0) > 1e-3:
                img = cv2.resize(img, None, fx=scale, fy=scale,
                                 interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
            _tpl_cache[key] = img
    return _tpl_cache[key]


def _paths(templates):
    return [templates] if isinstance(templates, str) else list(templates)


def match(templates, img=None, conf=0.8, region=None, scales=None):
    """Best match among one or more template paths.
    Returns (x, y, score, path) in reference px, or None below `conf`.
    region = (x, y, w, h) in reference px limits the search area."""
    if img is None:
        img = screenshot()
    ox = oy = 0
    if region:
        x, y, w, h = [int(v) for v in region]
        img = img[max(0, y):y + h, max(0, x):x + w]
        ox, oy = max(0, x), max(0, y)
    best = None
    for path in _paths(templates):
        base = template_scale(path)
        for f in (scales or (1.0,)):
            tpl = _template(path, base * f)
            if tpl is None or tpl.shape[0] > img.shape[0] or tpl.shape[1] > img.shape[1]:
                continue
            res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(res)
            if best is None or mv > best[2]:
                best = (ox + ml[0] + tpl.shape[1] // 2, oy + ml[1] + tpl.shape[0] // 2, float(mv), path)
    if best and best[2] >= conf:
        return best
    return None


def find(templates, conf=0.8, region=None, img=None, scales=None, log_miss=False):
    """Center (x, y) of the best match, or None. Never raises."""
    try:
        m = match(templates, img=img, conf=conf, region=region, scales=scales)
    except Exception:
        log.error(f"find({templates}) failed: {traceback.format_exc()}")
        return None
    if m:
        log.debug(f"found {m[3]} at ({m[0]},{m[1]}) score={m[2]:.2f}")
        return m[0], m[1]
    if log_miss:
        log.info(f"not found: {templates}")
    return None


def find_all(template, conf=0.8, region=None, img=None, min_dist=30, limit=20, scale=1.0):
    """All distinct matches of one template, as [(x, y, score)], best first.
    `scale` multiplies the template's normal scale (for UI drawn smaller)."""
    if img is None:
        img = screenshot()
    ox = oy = 0
    if region:
        x, y, w, h = [int(v) for v in region]
        img = img[y:y + h, x:x + w]
        ox, oy = x, y
    tpl = _template(template, template_scale(template) * scale)
    if tpl is None or tpl.shape[0] > img.shape[0] or tpl.shape[1] > img.shape[1]:
        return []
    res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(res >= conf)
    cands = sorted(((float(res[y, x]), x, y) for y, x in zip(ys, xs)), reverse=True)
    out = []
    for s, x, y in cands:
        cx, cy = ox + x + tpl.shape[1] // 2, oy + y + tpl.shape[0] // 2
        if all(abs(cx - a) > min_dist or abs(cy - b) > min_dist for a, b, _ in out):
            out.append((cx, cy, s))
            if len(out) >= limit:
                break
    return out


def wait_for(templates, timeout=30, conf=0.8, region=None, interval=0.5):
    """Poll until a template appears. Returns (x, y) or None on timeout."""
    end = time.time() + timeout
    while True:
        pos = find(templates, conf=conf, region=region)
        if pos:
            return pos
        if time.time() >= end:
            return None
        time.sleep(interval)


def wait_gone(templates, timeout=10, conf=0.8, region=None, interval=0.5):
    end = time.time() + timeout
    while time.time() < end:
        if not find(templates, conf=conf, region=region):
            return True
        time.sleep(interval)
    return False


# ---------------------------------------------------------------------------
#  INPUT
# ---------------------------------------------------------------------------
def tap(x, y, jitter=0):
    """Tap at reference coords. Jitter adds +-px randomness."""
    if jitter:
        x += randint(-jitter, jitter)
        y += randint(-jitter, jitter)
    x = max(0, min(REF_W - 1, int(x)))
    y = max(0, min(REF_H - 1, int(y)))
    backend().tap(x, y)
    return True


def tap_pos(pos, label="", jitter=0):
    """Tap a position returned by find(); does nothing (returns False) for
    None, so a missing image can never turn into a click somewhere random."""
    if not pos:
        if label:
            log.warning(f"tap skipped - '{label}' not found")
        return False
    return tap(pos[0], pos[1], jitter)


def tap_image(templates, conf=0.8, region=None, label=None, retries=1, delay=0.6):
    """Find + tap. Returns the tapped position or None."""
    for i in range(max(1, retries)):
        pos = find(templates, conf=conf, region=region)
        if pos:
            tap(*pos)
            return pos
        if i < retries - 1:
            time.sleep(delay)
    log.info(f"tap_image: '{label or templates}' not found")
    return None


def swipe(x1, y1, x2, y2, ms=400):
    backend().swipe(x1, y1, x2, y2, ms)


def back():
    """Android BACK key (closes menus / deselects; on a clean home screen it
    opens the 'Confirm Exit' dialog - see go_home())."""
    backend().key(4)


def zoom_out(steps=5):
    """Zoom the village/battlefield out. Only LDPlayer's Ctrl+wheel mapping
    can pinch-zoom, so this needs the LDPlayer window to be visible (not
    minimized) even with the ADB backend."""
    if not activate_window():
        log.warning("zoom_out: LDPlayer window not found")
        return False
    try:
        l, t, r, b = _render_rect(SETTINGS["window_title"])
        pyautogui.moveTo((l + r) // 2, (t + b) // 2)
        pyautogui.keyDown("ctrl")
        time.sleep(0.1)
        for _ in range(steps):
            pyautogui.scroll(-500)
            time.sleep(0.2)
        return True
    except Exception:
        log.error(f"zoom_out failed: {traceback.format_exc()}")
        return False
    finally:
        try:
            pyautogui.keyUp("ctrl")
        except Exception:
            pass


# ---------------------------------------------------------------------------
#  OCR
# ---------------------------------------------------------------------------
def crop(img, region):
    x, y, w, h = [int(v) for v in region]
    return img[y:y + h, x:x + w]


def white_text_mask(img_bgr, v_min=170, s_max=60, upscale=3):
    """Black-on-white image of the white UI text (CoC numbers/titles are white
    with a dark outline). Coloured bars/backgrounds are dropped."""
    up = cv2.resize(img_bgr, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
    hsv = cv2.cvtColor(up, cv2.COLOR_BGR2HSV)
    _, s, v = cv2.split(hsv)
    mask = cv2.bitwise_and(cv2.threshold(v, v_min, 255, cv2.THRESH_BINARY)[1],
                           cv2.threshold(s, s_max, 255, cv2.THRESH_BINARY_INV)[1])
    out = cv2.bitwise_not(mask)
    return cv2.copyMakeBorder(out, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)


def parse_number(raw):
    """'3 111 937' / '3111937' / '3,111,937' -> 3111937 (0 if nothing)."""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return 0
    if len(digits) > 9:          # storage caps are 8 digits; trim leading junk
        digits = digits[-9:]
    return int(digits)


_digit_samples = None


def _norm_glyph(m):
    v = cv2.resize(m, (16, 24), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
    n = np.sqrt((v * v).sum())
    return v / n if n else v


def _load_digits():
    global _digit_samples
    if _digit_samples is None:
        _digit_samples = []
        folder = os.path.join(BASE_DIR, "ui", "digits")
        for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            m = cv2.imread(os.path.join(folder, f), cv2.IMREAD_GRAYSCALE)
            if m is not None and f[0].isdigit():
                _digit_samples.append((f[0], _norm_glyph(m)))
    return _digit_samples


def segment_digits(part):
    """Split CoC-style number text (light fill + dark outline) into glyph
    masks, left to right. Works over any background - including snow -
    because each digit's fill is closed off by its own dark outline."""
    hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
    _, s, v = cv2.split(hsv)
    m = ((v >= 150) & (s <= 90)).astype(np.uint8) * 255
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 4)
    H, W = m.shape
    blobs = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H or a < 12 or h < 10:
            continue
        blobs.append((x, y, w, h, i))
    if not blobs:
        return []
    hmax = max(b[3] for b in blobs)
    blobs = [b for b in blobs if b[3] >= 0.75 * hmax and b[2] <= 1.4 * b[3]]
    return [((lab[y:y + h, x:x + w] == i).astype(np.uint8) * 255, x, w)
            for x, y, w, h, i in sorted(blobs)]


def read_digits(region, img=None, min_score=0.80):
    """Digit string inside `region` using the game-font samples in
    ui/digits ('' if nothing confident was read)."""
    samples = _load_digits()
    if img is None:
        img = screenshot()
    glyphs = segment_digits(crop(img, region))
    if not glyphs or not samples:
        return ""
    out = []
    for m, _, _ in glyphs:
        g = _norm_glyph(m)
        score, d = max((float((g * u).sum()), d) for d, u in samples)
        if score < min_score:
            log.debug(f"read_digits: low-confidence glyph ({score:.2f}) in {region}")
            return ""
        out.append(d)
    return "".join(out)


def ocr_number(region, img=None, v_min=170, s_max=60):
    """Read a game number inside `region`. Returns int (0 on failure).
    Uses the game-font digit matcher first (exact for CoC numbers), then
    Tesseract as a fallback."""
    try:
        if img is None:
            img = screenshot()
        digits = read_digits(region, img)
        if digits:
            return int(digits)
        pre = white_text_mask(crop(img, region), v_min=v_min, s_max=s_max, upscale=2)
        raw = pytesseract.image_to_string(
            pre, config="--oem 3 --psm 13 -c tessedit_char_whitelist=0123456789")
        return parse_number(raw)
    except Exception:
        log.error(f"ocr_number failed: {traceback.format_exc()}")
        return 0


def ocr_text(region, img=None, white=True, psm=6):
    """Lower-cased text inside `region` ('' on failure)."""
    try:
        if img is None:
            img = screenshot()
        part = crop(img, region)
        pre = white_text_mask(part) if white else cv2.cvtColor(part, cv2.COLOR_BGR2GRAY)
        return pytesseract.image_to_string(pre, config=f"--oem 3 --psm {psm}").strip().lower()
    except Exception:
        log.error(f"ocr_text failed: {traceback.format_exc()}")
        return ""


def ocr_words(region, img=None, white=True, psm=11, upscale=3):
    """Word boxes inside `region`: [(text_lower, conf, cx, cy)] in reference px."""
    if img is None:
        img = screenshot()
    part = crop(img, region)
    if white:
        pre = white_text_mask(part, upscale=upscale)
        pad = 10
    else:
        pre = cv2.resize(cv2.cvtColor(part, cv2.COLOR_BGR2GRAY), None, fx=upscale, fy=upscale)
        pad = 0
    data = pytesseract.image_to_data(pre, config=f"--oem 3 --psm {psm}",
                                     output_type=pytesseract.Output.DICT)
    out = []
    for i, t in enumerate(data["text"]):
        t = t.strip()
        if not t:
            continue
        try:
            c = float(data["conf"][i])
        except ValueError:
            c = -1
        cx = region[0] + (data["left"][i] - pad + data["width"][i] / 2) / upscale
        cy = region[1] + (data["top"][i] - pad + data["height"][i] / 2) / upscale
        out.append((t.lower(), c, int(cx), int(cy)))
    return out


# ---------------------------------------------------------------------------
#  COMMON SCREENS (home village, new Oct-2026 UI)
# ---------------------------------------------------------------------------
HOME_GOLD_REGION = (1255, 28, 272, 38)     # top-right storage numbers (Build menu closed)
HOME_ELIXIR_REGION = (1255, 90, 272, 38)
LOOT_GOLD_REGION = (80, 110, 150, 36)      # scouting screen "Available Loot"
LOOT_ELIXIR_REGION = (80, 158, 150, 36)
LOOT_DARK_REGION = (80, 206, 150, 36)
HOME_BUILDERS_REGION = (1412, 668, 84, 46)  # "2/6" above the Build button
BATTLE_BUTTON = (105, 800)
BUILD_BUTTON = (1495, 805)


def handle_popups(img=None):
    """Dismiss known blocking popups. Returns a short name of what was
    handled, or None. Never taps anything that spends gems."""
    if img is None:
        img = screenshot()
    if connection_lost(img):
        # Someone opened this village on another device (phone / other PC).
        # Never auto-reload here - that would kick them off. The bot's
        # monitor waits and calls reload_after_connection_lost() later.
        return "connection_lost"
    if find("ui/anyone_there.png", conf=0.8, img=img) or find("ui/reload_game.png", conf=0.85, img=img):
        pos = find("ui/reload_game.png", conf=0.7, img=img)
        tap(*(pos or (490, 526)))
        log.warning("'Anyone there?' popup - reloading game")
        time.sleep(12)
        return "reload"
    if find("ui/rate_popup.png", conf=0.8, img=img):
        tap_pos(find("ui/rate_later.png", conf=0.75, img=img) or (450, 527))
        log.info("'Rate Clash of Clans' popup - tapped LATER")
        time.sleep(1)
        return "rate_popup"
    if find("ui/hey_chief.png", conf=0.8, img=img):
        pos = find("ui/dialog_close.png", conf=0.7, img=img, region=(1300, 100, 300, 200))
        tap(*(pos or (1430, 193)))
        log.warning("Goblin Builder gem popup closed (no gems spent)")
        time.sleep(1)
        return "goblin"
    if find("ui/confirm_exit.png", conf=0.8, img=img):
        tap_pos(find("ui/exit_cancel.png", conf=0.7, img=img) or (623, 578))
        time.sleep(1)
        return "exit_dialog"
    return None


def connection_lost(img=None):
    """'Connection lost - Another device is connecting to this Village.'"""
    return find("ui/connection_lost.png", conf=0.8, img=img) is not None


def reload_after_connection_lost():
    """Tap RELOAD on the connection-lost popup and wait for the village."""
    img = screenshot()
    if not connection_lost(img):
        return False
    tap_pos(find("ui/reload_plain.png", conf=0.75, img=img) or (458, 526))
    log.warning("Connection-lost popup: RELOAD tapped")
    time.sleep(15)
    return True


def go_home(max_backs=6):
    """Return to a clean home-village screen (no menus, nothing selected).
    Presses BACK until the game asks 'Confirm Exit', then taps Cancel - the
    exit question only appears once nothing else is left to close."""
    for _ in range(max_backs):
        img = screenshot()
        if find("ui/confirm_exit.png", conf=0.8, img=img):
            tap_pos(find("ui/exit_cancel.png", conf=0.7, img=img) or (623, 578))
            time.sleep(1)
            return True
        popup = handle_popups(img)
        if popup == "connection_lost":
            log.warning("go_home: village opened on another device - not reloading")
            return False
        if popup:
            continue
        # BACK does not close the Build panel or info dialogs - use their X
        if find("ui/build_menu_header.png", conf=0.75, img=img):
            tap_pos(find("ui/build_menu_close.png", conf=0.7, img=img, region=(1500, 0, 100, 70))
                    or (1572, 28))
            time.sleep(1)
            continue
        x_pos = find("ui/dialog_close.png", conf=0.8, img=img, region=(1300, 0, 300, 260))
        if x_pos:
            tap(*x_pos)
            time.sleep(1)
            continue
        back()
        time.sleep(1.2)
    log.warning("go_home: could not confirm clean home screen")
    return False


def read_home_resources(img=None):
    """(gold, elixir) from the home HUD (Build menu must be closed)."""
    if img is None:
        img = screenshot()
    return ocr_number(HOME_GOLD_REGION, img), ocr_number(HOME_ELIXIR_REGION, img)


def read_free_builders(img=None):
    """(free, total) from the builder counter above the Build button, or
    (None, None) if it can't be read."""
    if img is None:
        img = screenshot()
    for v_min in (170, 140):
        pre = white_text_mask(crop(img, HOME_BUILDERS_REGION), v_min=v_min, s_max=70)
        raw = pytesseract.image_to_string(
            pre, config="--oem 3 --psm 7 -c tessedit_char_whitelist=0123456789/")
        m = re.search(r"(\d)\s*/\s*(\d{1,2})", raw)
        if m:
            free, total = int(m.group(1)), int(m.group(2))
            if free <= total <= 12:
                return free, total
    return None, None


def save_debug(name, img=None):
    """Save a frame to logs/ for troubleshooting (never raises)."""
    try:
        os.makedirs(os.path.join(BASE_DIR, "logs"), exist_ok=True)
        if img is None:
            img = screenshot()
        path = os.path.join(BASE_DIR, "logs", f"{name}_{time.strftime('%Y%m%d_%H%M%S')}.png")
        cv2.imwrite(path, img)
        return path
    except Exception:
        return None

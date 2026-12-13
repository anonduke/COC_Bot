"""
The labeler talks to the game only through this small interface, so tests can
swap in a simulated village:

    screenshot() -> BGR 1600x900      tap(x, y)      back()      swipe(x1, y1, x2, y2, ms)
    close_dialog(img) -> bool         zoom_out()     hold() (context manager)

VillageDevice - the server: drives LDPlayer through the server bot's own
                village.adb and holds its capture lock while labeling, so the
                orchestrator / farm runs treat the game as busy.
GameDevice    - this repo's game.py (dev PC).
"""
import contextlib
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time

import cv2
import numpy as np

REF_W, REF_H = 1600, 900
_CLOSE_TPL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "dialog_close.png")
VILLAGE_ROOT = os.environ.get("COC_VILLAGE_ROOT", r"C:\automation\COC_Bot")
log = logging.getLogger("autolabel")


class DeviceError(Exception):
    """adb didn't answer in time (the shell is restarted on the next call)."""


class LockBusy(Exception):
    """The bot is driving the game (its capture lock is held)."""


def _fit(img):
    if img.shape[1] != REF_W or img.shape[0] != REF_H:
        img = cv2.resize(img, (REF_W, REF_H), interpolation=cv2.INTER_AREA)
    return img


_CHAT_TPL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "chat_close.png")


def find_chat_close(img, conf=0.85):
    """The orange '<' that collapses the clan chat panel, or None."""
    tpl = cv2.imread(_CHAT_TPL, cv2.IMREAD_COLOR)
    area = img[280:540, 560:760]
    res = cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(res)
    if score < conf:
        return None
    return 560 + x + tpl.shape[1] // 2, 280 + y + tpl.shape[0] // 2


def find_close_button(img, conf=0.8):
    """Centre of a dialog's X button (top-right area), or None."""
    tpl = cv2.imread(_CLOSE_TPL, cv2.IMREAD_COLOR)
    area = img[0:300, 1250:1600]
    res = cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(res)
    if score < conf:
        return None
    return 1250 + x + tpl.shape[1] // 2, y + tpl.shape[0] // 2


class _Base:
    def close_dialog(self, img):
        """Close a dialog (its X) or the clan chat panel ('<'). True if tapped."""
        pos = find_close_button(img) or find_chat_close(img)
        if pos:
            self.tap(*pos)
            return True
        return False

    def zoom_out(self):
        pass

    @contextlib.contextmanager
    def hold(self, wait=60):
        yield

    def ensure_home(self):
        """Last-resort recovery to the home screen; True if it got there."""
        return False

    def bot_paused(self):
        """True/False if a bot shares this game and is paused/running, None
        if there is no bot."""
        return None

    def notify(self, severity, message, detail=""):
        log.log(logging.ERROR if severity == "error" else logging.INFO, f"{message} {detail}")


class VillageDevice(_Base):
    """Fast path for long labeling runs on LDPlayer:
      * taps are written straight to the touchscreen device (sendevent,
        ~0.6 s) instead of `input tap` (~2 s on this emulator)
      * one persistent adb shell for taps and captures (no process start per call)
    Falls back to the bot's village.adb calls if the touchscreen isn't found."""
    RAW = "/data/local/tmp/autolabel.raw"

    def __init__(self, root=VILLAGE_ROOT):
        if root not in sys.path:
            sys.path.insert(0, root)
        from village import adb, capture      # the server bot's own modules
        self.adb, self.capture = adb, capture
        self._shell = None
        self.touch = self._find_touchscreen()

    # -- persistent shell ----------------------------------------------------
    def _start_shell(self):
        self._shell = subprocess.Popen([self.adb.ADB, "-s", self.adb.SERIAL, "shell"],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, bufsize=1)
        self._lines = queue.Queue()
        shell, lines = self._shell, self._lines

        def pump():                     # a reader thread, so a hung adb can time out
            for line in iter(shell.stdout.readline, ""):
                lines.put(line)
            lines.put(None)
        threading.Thread(target=pump, daemon=True).start()

    def _kill_shell(self):
        if self._shell is not None:
            try:
                self._shell.kill()
            except OSError:
                pass
        self._shell = None

    def _run(self, cmd, timeout=20):
        if self._shell is None or self._shell.poll() is not None:
            self._start_shell()
        try:
            self._shell.stdin.write(f"{cmd}; echo __al_ok__\n")
            self._shell.stdin.flush()
        except OSError as e:
            self._kill_shell()
            raise DeviceError(f"adb shell died: {e}") from None
        out, end = [], time.time() + timeout
        while True:
            left = end - time.time()
            try:
                line = self._lines.get(timeout=max(0.05, left))
            except queue.Empty:
                self._kill_shell()
                raise DeviceError(f"adb didn't answer within {timeout}s: {cmd[:60]}") from None
            if line is None:
                self._kill_shell()
                raise DeviceError("adb shell closed")
            if "__al_ok__" in line:
                return "".join(out)
            out.append(line)

    def _find_touchscreen(self):
        """(device path, max_x, max_y) of the multi-touch device, or None."""
        try:
            out = self.adb.shell("getevent -pl")
        except Exception:
            return None
        for block in out.split("add device")[1:]:
            mx = re.search(r"ABS_MT_POSITION_X\s*:.*?max (\d+)", block)
            my = re.search(r"ABS_MT_POSITION_Y\s*:.*?max (\d+)", block)
            path = re.search(r"(/dev/input/event\d+)", block)
            if mx and my and path:
                return path.group(1), int(mx.group(1)), int(my.group(1))
        return None

    # -- interface -----------------------------------------------------------
    def screenshot(self):
        for _ in range(3):
            self._run(f"screencap {self.RAW}")
            raw = subprocess.run([self.adb.ADB, "-s", self.adb.SERIAL, "exec-out", f"cat {self.RAW}"],
                                 capture_output=True, timeout=20).stdout
            if len(raw) >= 16:
                w, h, fmt = np.frombuffer(raw[:12], dtype="<u4")
                n = int(w) * int(h) * 4
                if fmt == 1 and len(raw) - n in (12, 16):
                    self.size = (int(w), int(h))
                    img = cv2.cvtColor(np.frombuffer(raw[len(raw) - n:], np.uint8)
                                       .reshape(int(h), int(w), 4), cv2.COLOR_RGBA2BGR)
                    if img.mean() > 5:          # adb sometimes returns a black frame
                        return _fit(img)
            time.sleep(0.5)
        return _fit(self.adb.screencap())       # the bot's own (slower) path

    def tap(self, x, y):
        if not self.touch:
            self.adb.tap(int(x), int(y))
            return
        dev, mx, my = self.touch
        dx, dy = int(round(x * (mx + 1) / REF_W)), int(round(y * (my + 1) / REF_H))
        e = f"sendevent {dev}"
        self._run(f"{e} 3 47 0; {e} 3 57 1; {e} 3 53 {dx}; {e} 3 54 {dy}; {e} 3 58 1; "
                  f"{e} 1 330 1; {e} 0 0 0")
        time.sleep(0.05)
        self._run(f"{e} 3 58 0; {e} 3 57 4294967295; {e} 1 330 0; {e} 0 0 0")

    def back(self):
        self._run("input keyevent 4")

    def swipe(self, x1, y1, x2, y2, ms=800):
        w, h = getattr(self, "size", (REF_W, REF_H))
        sx, sy = w / REF_W, h / REF_H
        self._run(f"input swipe {int(x1 * sx)} {int(y1 * sy)} {int(x2 * sx)} {int(y2 * sy)} {int(ms)}",
                  timeout=20 + ms / 1000)

    @contextlib.contextmanager
    def hold(self, wait=60):
        """Own the game: the bot's capture lock (waits up to `wait` s for a
        running bot step to finish, then raises LockBusy rather than fight it).
        An OS lock: released by itself if this process dies."""
        try:
            lock = self.capture.capture_lock(wait=wait)
            lock.__enter__()
        except self.capture.CaptureError as e:
            raise LockBusy(str(e)) from None
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    def ensure_home(self):
        """The bot's own recovery: answers 'Anyone there?' (RELOAD GAME),
        known popups and ANR dialogs, restarts Clash if needed."""
        from village import home
        try:
            return bool(home.ensure_home(log=lambda m: log.info(f"[bot recovery] {m}")))
        except Exception as e:                 # adb errors etc.
            log.error(f"bot recovery failed: {e}")
            return False

    def bot_paused(self):
        try:
            from village.store import Store
            from village.settings import effective
            return bool(effective(Store())["automation_paused"])
        except Exception as e:
            log.warning(f"couldn't read the bot's pause setting: {e}")
            return None

    def notify(self, severity, message, detail=""):
        super().notify(severity, message, detail)
        try:                                   # shows on the bot's dashboard
            from village.store import Store
            Store().notify(severity, "autolabel", message, detail)
        except Exception:
            pass


class GameDevice(_Base):
    def __init__(self):
        import game as g          # imported here so core/tests don't need LDPlayer
        self.g = g
        if not g.is_ready():
            raise RuntimeError("Game not reachable (is LDPlayer running with ADB on?)")

    def screenshot(self):
        return self.g.screenshot()

    def tap(self, x, y):
        self.g.tap(x, y)

    def back(self):
        self.g.back()

    def swipe(self, x1, y1, x2, y2, ms=800):
        self.g.swipe(x1, y1, x2, y2, ms)

    def zoom_out(self):
        self.g.zoom_out(steps=8)


def open_device(kind="auto"):
    if kind in ("auto", "village") and os.path.isdir(os.path.join(VILLAGE_ROOT, "village")):
        return VillageDevice()
    if kind == "village":
        raise RuntimeError(f"village package not found under {VILLAGE_ROOT}")
    return GameDevice()

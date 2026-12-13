"""
autolabel.navigate - open the next Town Hall 19 village from the global
league leaderboard, and get back home, so labeling can run unattended.

    home --trophy button--> League window --Town Halls tab--> '>' until the
    TH19 icon shows --scroll to rank R--> tap the row --> popup --Visit-->
    the player's village --Return Home--> home

Screens are told apart by small templates (assets/nav_*.png), each cut from a
1600x900 frame and matching only its own screen. Rows are anchored on the
trophy icon at their right end; their rank is read from the white digits at
their left end with digit templates (assets/rank_digits.png), and ranks 1-3
(badge icons, no digits) follow from their neighbours.

Where the run is, and who was labeled, lives in <out>/league_state.json, so a
crash or restart carries on from the same rank. A player is recognised by the
column profiles of their name, clan and trophy count: top players often
share a name and clan ("STARS MAD" x5), the trophy count tells them apart.
"""
import base64
import json
import logging
import os
import time

import cv2
import numpy as np

from . import core

log = logging.getLogger("autolabel")

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

# fixed spots in the 1600x900 frame (each one is checked by a template after)
TOWN_HALLS_TAB = (795, 95)
LIST_TOP, LIST_BOTTOM = 225, 840          # visible part of the leaderboard
ROW_TAP_X = 500                           # tap a row on its name
RANK_X0, RANK_X1 = 45, 140                # rank digits column
SWIPE_DOWN = (800, 780, 800, 330)         # one slow scroll: ~5 rows further down
SWIPE_UP = (800, 330, 800, 780)

A_POPUP = (0, 0, 1600, 900)
A_LEAGUE = (1050, 40, 400, 110)           # 'Top Clans' tab label
A_TH_TAB = (560, 40, 470, 110)
A_LEAGUE_X = (1450, 30, 150, 120)
A_TH_ICON = (30, 225, 180, 140)
A_TH_NEXT = (480, 225, 140, 90)
A_RETURN = (0, 650, 260, 250)
A_BUILD = (1330, 650, 270, 250)
A_TROPHY_BTN = (0, 150, 200, 200)


class NavError(Exception):
    """The navigator couldn't reach the screen it wanted."""


_tpl_cache = {}


def _tpl(name):
    if name not in _tpl_cache:
        img = cv2.imread(os.path.join(ASSETS, f"nav_{name}.png"), cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(f"missing template assets/nav_{name}.png")
        _tpl_cache[name] = img
    return _tpl_cache[name]


def match(img, name, area=None):
    """(score, (cx, cy)) of the best match of template `name`, in frame coords."""
    t = _tpl(name)
    x0, y0 = 0, 0
    part = img
    if area:
        x0, y0, w, h = area
        part = img[y0:y0 + h, x0:x0 + w]
    if part.shape[0] < t.shape[0] or part.shape[1] < t.shape[1]:
        return 0.0, None
    res = cv2.matchTemplate(part, t, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(res)
    # the score ignores brightness: a screen dimmed behind a popup would still
    # match, but its buttons can't be tapped - so it must be about as bright
    seen = float(part[y:y + t.shape[0], x:x + t.shape[1]].mean())
    ratio = (seen + 5) / (float(t.mean()) + 5)
    if not 0.75 <= ratio <= 1.33:
        score *= 0.5
    return float(score), (x0 + x + t.shape[1] // 2, y0 + y + t.shape[0] // 2)


def found(img, name, area=None, conf=0.85):
    return match(img, name, area)[0] >= conf


def screen_of(img):
    """league_popup, league_th (Town Halls tab), league (other tab), chat,
    visit, home or unknown."""
    from .device import find_chat_close
    if found(img, "league_tabs", A_LEAGUE, 0.9):
        if found(img, "visit_league", A_POPUP, 0.9):
            return "league_popup"
        if found(img, "th_tab_on", A_TH_TAB, 0.95):
            return "league_th"
        return "league"
    if find_chat_close(img):
        return "chat"
    if found(img, "return_home", A_RETURN):
        return "visit"
    if found(img, "home_build", A_BUILD):
        return "home"
    return "unknown"


def is_th19(img):
    return found(img, "th19", A_TH_ICON, 0.85)


# -- leaderboard rows -------------------------------------------------------
def row_centers(img, conf=0.85):
    """y of every leaderboard row fully on screen (top to bottom)."""
    t = _tpl("trophy_row")
    res = cv2.matchTemplate(img[LIST_TOP:LIST_BOTTOM, 1440:1580], t, cv2.TM_CCOEFF_NORMED)
    ys = []
    for y in np.argsort(-res.max(axis=1)):
        if res[y].max() < conf:
            break
        y = int(y) + LIST_TOP + t.shape[0] // 2
        if all(abs(y - o) > 40 for o in ys):
            ys.append(y)
    return sorted(y for y in ys if y - 50 >= LIST_TOP and y + 45 <= LIST_BOTTOM)


_digits = None


def _digit_templates():
    global _digits
    if _digits is None:
        strip = cv2.imread(os.path.join(ASSETS, "rank_digits.png"), cv2.IMREAD_GRAYSCALE)
        _digits = [strip[:, i * 16:(i + 1) * 16].astype(np.float32) for i in range(10)]
    return _digits


def read_rank(img, cy, max_err=40.0):
    """Rank number of the row centred at cy, or None (badge ranks 1-3, or
    unreadable). Digits are pure white; each is one blob."""
    g = cv2.cvtColor(img[cy - 32:cy + 26, RANK_X0:RANK_X1], cv2.COLOR_BGR2GRAY)
    n, lab, st, _ = cv2.connectedComponentsWithStats((g >= 235).astype(np.uint8), 8)
    out = ""
    for i in sorted(range(1, n), key=lambda i: st[i][0]):
        x, y, w, h, a = st[i]
        if h < 14 or a < 25:
            continue
        glyph = cv2.resize(((lab[y:y + h, x:x + w] == i) * 255).astype(np.uint8), (16, 22),
                           interpolation=cv2.INTER_AREA).astype(np.float32)
        errs = [float(np.abs(glyph - t).mean()) for t in _digit_templates()]
        d = int(np.argmin(errs))
        if errs[d] > max_err:
            return None
        out += str(d)
    return int(out) if out and len(out) <= 4 else None


def row_ranks(img):
    """[(rank, cy)] for the rows on screen. Unreadable ranks are filled in
    from readable neighbours (rows are consecutive); None if the readable
    ones disagree, or none could be read."""
    ys = row_centers(img)
    read = [read_rank(img, y) for y in ys]
    base = [r - i for i, r in enumerate(read) if r is not None]
    if not base:
        if ys and is_th19(img):        # top of the list: badge rows 1, 2, 3
            return [(i + 1, y) for i, y in enumerate(ys)]
        return None
    if max(base) != min(base):
        log.warning(f"rank digits disagree: {read}")
        return None
    return [(base[0] + i, y) for i, y in enumerate(ys)]


# -- who is who ---------------------------------------------------------------
def _profile(mask, bins):
    p = mask.mean(axis=0)
    n = len(p) // bins * bins
    return (p[:n].reshape(bins, -1).mean(axis=1) * 255).astype(np.uint8)


def player_key(img, cy):
    """Column profiles of the white name, the dark clan text and the white
    trophy count. Profiles don't care about a pixel of vertical offset
    between two scroll positions."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return (_profile(g[cy - 38:cy + 2, 258:770] >= 240, 128),
            _profile(g[cy + 2:cy + 36, 290:770] < 120, 120),
            _profile(g[cy - 24:cy + 24, 1370:1475] >= 240, 35))


def key_to_json(key):
    return [base64.b64encode(np.ascontiguousarray(k).tobytes()).decode() for k in key]


def key_from_json(data):
    return tuple(np.frombuffer(base64.b64decode(d), np.uint8) for d in data)


def _block_diff(a, b, block=8):
    d = np.abs(a.astype(np.float32) - b.astype(np.float32))
    return max(float(d[i:i + block].mean()) for i in range(0, len(d), block))


def same_player(k1, k2, tol=6.0):
    """Name, clan and trophies all alike. Measured on the live list: the
    same player 0.0; the closest two different players (same name and
    clan) 32 apart on the trophies."""
    return all(len(a) == len(b) and _block_diff(a, b) < tol for a, b in zip(k1, k2))


def read_name(img, cy):
    """OCR of the player name, for logs and notes only (white text)."""
    g = cv2.cvtColor(img[cy - 34:cy - 2, 258:770], cv2.COLOR_BGR2GRAY)
    fill = np.where(g >= 240, 0, 255).astype(np.uint8)
    fill = cv2.resize(fill, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    fill = cv2.copyMakeBorder(fill, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
    try:
        return core._tesseract().image_to_string(fill, config="--oem 3 --psm 7").strip()
    except Exception:
        return ""


# -- progress -------------------------------------------------------------------
class LeagueState:
    """<out>/league_state.json: next rank to visit, pass number, every player
    labeled, and how often each rank failed this pass."""

    def __init__(self, path):
        self.path = path
        self.data = {"th": 19, "pass": 1, "next_rank": 1, "pass_started": time.time(),
                     "failures": {}, "players": []}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data.update(json.load(f))
        self._keys = [key_from_json(p["key"]) for p in self.data["players"]]

    @property
    def next_rank(self):
        return self.data["next_rank"]

    def save(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)

    def known(self, key):
        return any(same_player(key, k) for k in self._keys)

    def advance(self):
        self.data["next_rank"] += 1
        self.save()

    def new_pass(self):
        self.data["pass"] += 1
        self.data["next_rank"] = 1
        self.data["pass_started"] = time.time()
        self.data["failures"] = {}
        self.save()

    def failed(self, rank):
        """Count a failure at `rank`; returns how many so far this pass."""
        f = self.data["failures"]
        f[str(rank)] = f.get(str(rank), 0) + 1
        self.save()
        return f[str(rank)]

    def labeled(self, rank, name, key, image, status):
        self.data["players"].append({
            "rank": rank, "name": name, "key": key_to_json(key), "image": image,
            "status": status, "pass": self.data["pass"],
            "when": time.strftime("%Y-%m-%d %H:%M:%S")})
        self._keys.append(key)
        self.data["next_rank"] = rank + 1
        self.save()


class Visit:
    """What visit_rank found: status is 'visiting', 'known', 'no_visit' or
    'end' (the list has fewer rows than the rank)."""

    def __init__(self, status, rank=None, name="", key=None):
        self.status, self.rank, self.name, self.key = status, rank, name, key


class Navigator:
    def __init__(self, dev, out_dir, sleep=time.sleep, clock=time.time):
        self.dev, self.out, self.sleep, self.clock = dev, out_dir, sleep, clock

    # -- screens -------------------------------------------------------------
    def look(self):
        img = self.dev.screenshot()
        return screen_of(img), img

    def wait_for(self, wanted, timeout=10.0, poll=0.7):
        """Poll until one of the `wanted` screens shows. Returns (screen, img);
        screen is the last one seen if it timed out."""
        end = self.clock() + timeout
        while True:
            s, img = self.look()
            if s in wanted or self.clock() >= end:
                return s, img
            self.sleep(poll)

    def _stuck(self, img, what):
        os.makedirs(self.out, exist_ok=True)
        path = os.path.join(self.out, f"nav_stuck_{time.strftime('%Y%m%d_%H%M%S')}.png")
        cv2.imwrite(path, img)
        raise NavError(f"{what} (screen saved to {path})")

    def _close(self, img):
        """Close whatever covers the village: league window, chat panel, a
        dialog's X. True if something was tapped."""
        score, pos = match(img, "league_close", A_LEAGUE_X)
        if score >= 0.85:
            self.dev.tap(*pos)
            return True
        return self.dev.close_dialog(img)

    def go_home(self, tries=8):
        """Back to the home village from wherever the game is."""
        for _ in range(tries):
            s, img = self.look()
            if s == "home":
                return img
            if s == "visit":
                self.dev.tap(*match(img, "return_home", A_RETURN)[1])
                s, img = self.wait_for(("home",), timeout=30)
                if s == "home":
                    return img
            elif not self._close(img):
                self.sleep(2.0)            # loading, an animation, or an unknown popup
            self.sleep(1.0)
        s, img = self.look()
        if s == "home":
            return img
        self._stuck(img, "couldn't get back to the home village")

    def recover(self):
        """Ladder: our own way home, then the server bot's ensure_home
        (answers 'Anyone there?' / popups, restarts Clash if needed)."""
        try:
            return self.go_home()
        except NavError as e:
            log.warning(f"{e} - asking the bot's recovery to get home")
        if self.dev.ensure_home():
            return self.go_home(tries=3)
        s, img = self.look()
        self._stuck(img, "recovery failed: the game is not on its home screen")

    # -- the TH19 leaderboard ------------------------------------------------
    def open_th19(self):
        """Home -> League -> Town Halls -> TH19, list at the top. Returns the frame."""
        img = self.go_home()
        score, pos = match(img, "trophy_btn", A_TROPHY_BTN)
        if score < 0.85:
            self._stuck(img, "no league (trophy) button on the home screen")
        self.dev.tap(*pos)
        s, img = self.wait_for(("league", "league_th"), timeout=8)
        if s == "league":
            self.dev.tap(*TOWN_HALLS_TAB)
            s, img = self.wait_for(("league_th",), timeout=6)
        if s != "league_th":
            self._stuck(img, "the league's Town Halls tab didn't open")
        for _ in range(4):                 # opens at the player's own TH; 19 is the top
            if is_th19(img):
                self.sleep(0.5)
                return self.dev.screenshot()
            score, pos = match(img, "th_next", A_TH_NEXT)
            if score < 0.85:
                break
            self.dev.tap(*pos)
            self.sleep(1.2)
            img = self.dev.screenshot()
        self._stuck(img, "couldn't select Town Hall 19 in the leaderboard")

    def visit_rank(self, rank, state=None, max_swipes=80):
        """Scroll the TH19 leaderboard to `rank` and visit that player.
        Skips the visit (status 'known') if `state` already has them."""
        img = self.open_th19()
        prev = None
        unreadable = 0
        for _ in range(max_swipes):
            rows = row_ranks(img)
            if rows is None:
                unreadable += 1
                if unreadable > 3:
                    self._stuck(img, "can't read the leaderboard ranks")
                self.dev.swipe(*SWIPE_DOWN, ms=900)      # nudge and look again
                self.sleep(1.2)
                img = self.dev.screenshot()
                continue
            ranks = [r for r, _ in rows]
            hit = [y for r, y in rows if r == rank]
            if hit:
                return self._open_row(img, rank, hit[0], state)
            if ranks == prev:
                return Visit("end", rank)               # bottom of the list
            prev = ranks
            self.dev.swipe(*(SWIPE_DOWN if ranks[-1] < rank else SWIPE_UP), ms=900)
            self.sleep(1.2)
            img = self.dev.screenshot()
            if screen_of(img) != "league_th":
                self._stuck(img, "lost the leaderboard while scrolling")
        self._stuck(img, f"rank {rank} not reached after {max_swipes} scrolls")

    def _open_row(self, img, rank, cy, state):
        key = player_key(img, cy)
        name = read_name(img, cy) or "?"
        if state is not None and state.known(key):
            return Visit("known", rank, name, key)
        self.dev.tap(ROW_TAP_X, cy)
        s, pimg = self.wait_for(("league_popup",), timeout=3)
        if s != "league_popup":
            return Visit("no_visit", rank, name, key)
        self.dev.tap(*match(pimg, "visit_league", A_POPUP)[1])
        s, vimg = self.wait_for(("visit",), timeout=30)
        if s != "visit":
            self._stuck(vimg, f"visiting rank {rank} ({name!r}) didn't open their village")
        self.wait_still()
        log.info(f"visiting TH19 rank {rank}: {name!r}")
        return Visit("visiting", rank, name, key)

    def wait_still(self, timeout=12.0, tol=12.0):
        """Wait for the loading clouds to clear: two frames in a row alike."""
        end = self.clock() + timeout
        a = self.dev.screenshot()
        while self.clock() < end:
            self.sleep(0.8)
            b = self.dev.screenshot()
            if core.mean_change(a, b, (200, 110, 1200, 500)) < tol:
                return b
            a = b
        return a

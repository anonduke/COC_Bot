"""
League navigator + nonstop runner, against a simulated game drawn from the
real templates (assets/nav_*.png, rank_digits.png):

  home -> League (Overview tab) -> Town Halls tab (opens at TH18) -> '>' ->
  TH19 -> a scrolling list of players -> popup -> Visit -> village -> home

plus the things that go wrong on a real server: event popups, a dead screen
only the bot's recovery fixes, the bot holding the game, a player without a
Visit button, look-alike players, and a process that dies.
"""
import os
import sys

import cv2
import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from autolabel import core, navigate as nv, runner          # noqa: E402
from autolabel.device import LockBusy, _Base                 # noqa: E402

A = os.path.join(ROOT, "autolabel", "assets")


def tpl(name):
    return cv2.imread(os.path.join(A, name), cv2.IMREAD_COLOR)


T = {n: tpl(f"nav_{n}.png") for n in ["home_build", "trophy_btn", "league_tabs", "league_close",
                                       "th_tab_on", "th19", "th_next", "trophy_row",
                                       "visit_league", "return_home"]}
DIALOG_X = tpl("dialog_close.png")
DIGITS = cv2.imread(os.path.join(A, "rank_digits.png"), cv2.IMREAD_GRAYSCALE)

PITCH, FIRST = 107, 419             # row spacing, rank-1 row centre at the top


def paste(img, t, x, y):
    h, w = t.shape[:2]
    y0, y1, x0, x1 = max(0, y), min(img.shape[0], y + h), max(0, x), min(img.shape[1], x + w)
    if y1 > y0 and x1 > x0:
        img[y0:y1, x0:x1] = t[y0 - y:y1 - y, x0 - x:x1 - x]
    return (x + w // 2, y + h // 2)


def bars(img, x, y0, y1, text, color, xmax):
    """A stand-in for text: one bar per character, width from the character."""
    for ch in text:
        w = 3 + ord(ch) % 9
        if x + w > xmax:
            break
        img[y0:y1, x:x + w] = color
        x += w + 4


class Player:
    def __init__(self, name, clan="CLAN", cups=5000, visitable=True):
        self.name, self.clan, self.cups, self.visitable = name, clan, str(cups), visitable


class FakeLeague(_Base):
    """The game, as the navigator sees it. Coordinates are 1600x900."""

    def __init__(self, players):
        self.players = players
        self.screen = "home"
        self.tab = "overview"
        self.th = 18
        self.scroll = 0
        self.popup_rank = None
        self.visiting = None
        self.popup_over = False      # an event popup dims the screen
        self.dead = False            # a screen only ensure_home fixes
        self.busy = 0                # how many hold() calls the bot still owns
        self.paused = True
        self.visits, self.taps, self.notices = [], [], []
        self.recoveries = 0
        self.shots = 0
        self.popup_every = 0         # show an event popup every N home frames
        self._spots = {}

    # -- device interface ------------------------------------------------------
    def hold(self, wait=60):
        import contextlib
        if self.busy:
            self.busy -= 1
            raise LockBusy("another capture is already running")
        return contextlib.nullcontext()

    def ensure_home(self):
        self.recoveries += 1
        self.dead = self.popup_over = False
        self.screen = "home"
        return True

    def bot_paused(self):
        return self.paused

    def notify(self, severity, message, detail=""):
        self.notices.append((severity, message, detail))

    def back(self):
        pass

    def swipe(self, x1, y1, x2, y2, ms=800):
        if self.screen != "league" or self.tab != "th":
            return
        self.scroll += 535 if y2 < y1 else -535
        last = FIRST + PITCH * (len(self.players) - 1) + 45
        self.scroll = int(np.clip(self.scroll, 0, max(0, last - nv.LIST_BOTTOM + 5)))

    def tap(self, x, y):
        self.taps.append((x, y, self.screen))

        def hit(name):
            r = self._spots.get(name)
            return r is not None and r[0] <= x < r[2] and r[1] <= y < r[3]
        if self.dead:
            return
        if self.popup_over:
            if hit("dialog_x"):
                self.popup_over = False
            return
        if self.screen == "home" and hit("trophy_btn"):
            self.screen, self.tab, self.th, self.scroll = "league", "overview", 18, 0
        elif self.screen == "league":
            if hit("league_close"):
                self.screen = "home"
            elif self.popup_rank is not None:
                if hit("visit_league"):
                    self.visiting = self.players[self.popup_rank - 1]
                    self.visits.append(self.popup_rank)
                    self.screen = "visit"
                self.popup_rank = None
            elif self.tab == "overview" and abs(x - nv.TOWN_HALLS_TAB[0]) < 150 and y < 130:
                self.tab = "th"
            elif self.tab == "th" and hit("th_next"):
                self.th = min(19, self.th + 1)
            elif self.tab == "th":
                for r, cy in self.rows():
                    if abs(y - cy) < 45 and 250 < x < 850 and self.players[r - 1].visitable:
                        self.popup_rank = r
        elif self.screen == "visit" and hit("return_home"):
            self.screen, self.visiting = "home", None

    def rows(self):
        out = []
        for i in range(len(self.players)):
            cy = FIRST + PITCH * i - self.scroll
            if nv.LIST_TOP - 60 < cy < nv.LIST_BOTTOM + 60:
                out.append((i + 1, cy))
        return out

    def screenshot(self):
        self.shots += 1
        if self.popup_every and self.screen == "home" and self.shots % self.popup_every == 0:
            self.popup_over = True
        img = np.full((900, 1600, 3), 55, np.uint8)
        self._spots = {}

        def put(name, t, x, y):
            cx, cy = paste(img, t, x, y)
            self._spots[name] = (x, y, x + t.shape[1], y + t.shape[0])
        if self.dead:
            img[:] = 20
            return img
        if self.screen == "home":
            put("home_build", T["home_build"], 1420, 740)
            put("trophy_btn", T["trophy_btn"], 30, 200)
        elif self.screen == "visit":
            put("return_home", T["return_home"], 30, 725)
            img[300:600, 500:1100] = (60, 140, 90)      # someone's village
        elif self.screen == "league":
            img[:] = (190, 196, 200)
            put("league_tabs", T["league_tabs"], 1140, 70)
            put("league_close", T["league_close"], 1518, 64)
            if self.tab == "th":
                put("th_tab_on", T["th_tab_on"], 610, 64)
                self._draw_list(img, put)
        if self.popup_over:
            img[:] = (img * 0.35).astype(np.uint8)
            put("dialog_x", DIALOG_X, 1300, 100)
        return img

    def _draw_list(self, img, put):
        lst = np.full((900, 1600, 3), (200, 200, 200), np.uint8)
        if self.scroll == 0:                         # the TH header scrolls away
            icon = T["th19"] if self.th == 19 else 255 - T["th19"]
            paste(lst, icon, 62, 244)
            paste(lst, T["th_next"], 520, 244)
        for r, cy in self.rows():
            p = self.players[r - 1]
            lst[cy - 45:cy + 45, 42:1555] = (210, 206, 204)
            paste(lst, T["trophy_row"], 1484, cy - 27)
            if r > 3:                                # 1-3 are badges, no digits
                x = 60
                for ch in str(r):
                    g = DIGITS[:, int(ch) * 16:(int(ch) + 1) * 16] >= 128
                    sub = lst[cy - 25:cy - 3, x:x + 16]
                    sub[g] = 255
                    x += 19
            bars(lst, 262, cy - 30, cy - 8, p.name, 255, 760)
            bars(lst, 300, cy + 10, cy + 28, p.clan, 40, 760)
            bars(lst, 1380, cy - 14, cy + 14, p.cups, 255, 1470)
        img[nv.LIST_TOP:nv.LIST_BOTTOM] = lst[nv.LIST_TOP:nv.LIST_BOTTOM]
        if self.scroll == 0:
            self._spots["th_next"] = (520, 244, 520 + T["th_next"].shape[1], 244 + T["th_next"].shape[0])
        if self.popup_rank is not None:
            cy = dict(self.rows()).get(self.popup_rank, 500)
            put("visit_league", T["visit_league"], 520, cy - 23)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def league(n=8):
    ps = [Player(f"player{i:02d}", clan=f"clan{i % 3}", cups=6000 - 7 * i) for i in range(n)]
    ps[1] = Player("STARS MAD", "TON TAIPUR", 5851)          # look-alikes: same name and
    if n > 4:
        ps[4] = Player("STARS MAD", "TON TAIPUR", 5676)      # clan, different trophies
    return ps


def nav_for(dev, tmp_path):
    clk = Clock()
    return nv.Navigator(dev, str(tmp_path), sleep=clk.sleep, clock=clk), clk


# -- navigator -------------------------------------------------------------------
def test_screens_and_ranks_on_fake():
    dev = FakeLeague(league(12))
    assert nv.screen_of(dev.screenshot()) == "home"
    dev.screen, dev.tab = "league", "overview"
    assert nv.screen_of(dev.screenshot()) == "league"
    dev.tab = "th"
    img = dev.screenshot()
    assert nv.screen_of(img) == "league_th" and not nv.is_th19(img)
    dev.th = 19
    assert [r for r, _ in nv.row_ranks(dev.screenshot())] == [1, 2, 3, 4]
    dev.scroll = 535
    assert [r for r, _ in nv.row_ranks(dev.screenshot())] == [5, 6, 7, 8, 9]


def test_visit_rank_scrolls_and_opens_the_right_village(tmp_path):
    dev = FakeLeague(league(30))
    nav, _ = nav_for(dev, tmp_path)
    v = nav.visit_rank(23)
    assert v.status == "visiting" and dev.visits == [23] and dev.screen == "visit"
    assert dev.th == 19
    nav.go_home()
    assert dev.screen == "home"
    assert nav.visit_rank(2).status == "visiting" and dev.visits == [23, 2]


def test_end_of_list_and_no_visit_button(tmp_path):
    ps = league(9)
    ps[6].visitable = False
    dev = FakeLeague(ps)
    nav, _ = nav_for(dev, tmp_path)
    assert nav.visit_rank(12).status == "end"
    nav.go_home()
    assert nav.visit_rank(7).status == "no_visit"
    assert dev.visits == []


def test_known_players_and_look_alikes(tmp_path):
    dev = FakeLeague(league(8))
    nav, _ = nav_for(dev, tmp_path)
    st = nv.LeagueState(str(tmp_path / "s.json"))
    v = nav.visit_rank(2, st)
    st.labeled(2, v.name, v.key, "a.png", "complete")
    nav.go_home()
    v5 = nav.visit_rank(5, st)                   # same name + clan, other trophies
    assert v5.status == "visiting"
    nav.go_home()
    dev.players[6] = dev.players[1]               # player 2 dropped to rank 7
    assert nav.visit_rank(7, st).status == "known"
    st2 = nv.LeagueState(str(tmp_path / "s.json"))   # survives a restart
    assert st2.next_rank == 3 and st2.known(v.key)


def test_go_home_closes_event_popups_and_recover_uses_bot(tmp_path):
    dev = FakeLeague(league(5))
    nav, _ = nav_for(dev, tmp_path)
    dev.popup_over = True
    nav.go_home()
    assert not dev.popup_over and dev.screen == "home"
    dev.dead = True
    with pytest.raises(nv.NavError):
        nav.go_home()
    assert list(tmp_path.glob("nav_stuck_*.png"))
    dev.dead = True
    nav.recover()
    assert dev.recoveries == 1 and dev.screen == "home"


# -- nonstop runner --------------------------------------------------------------------
class FakeLabeler:
    def __init__(self, dev, log):
        self.dev, self.log = dev, log

    def label_village(self, note=""):
        assert self.dev.screen == "visit", "labeling while not in a village"
        p = self.dev.visiting
        self.log.append((p.name, p.cups, note))
        return {"image": f"{p.name}_{p.cups}.png", "status": "complete", "taps": 10,
                "seconds": 5.0, "objects": [{"name": "cannon"}]}


def make_runner(dev, tmp_path, **kw):
    clk = Clock()
    labeled = []
    r = runner.LeagueRunner(dev, core.Config(), str(tmp_path), sleep=clk.sleep, clock=clk,
                            labeler=lambda: FakeLabeler(dev, labeled), **kw)
    return r, labeled


def test_runner_labels_everyone_despite_trouble(tmp_path):
    ps = league(9)
    ps[3].visitable = False
    dev = FakeLeague(ps)
    dev.busy = 2                    # the bot is mid-step twice
    dev.popup_every = 7             # event popups at home now and then
    r, labeled = make_runner(dev, tmp_path, max_villages=8)
    real_one = r._one
    calls = {"n": 0}

    def flaky_one():                # the game freezes once, mid-run
        calls["n"] += 1
        if calls["n"] == 5:
            dev.dead = True
        return real_one()
    r._one = flaky_one
    assert r.run() == runner.EXIT_DONE
    assert len(labeled) == 8
    assert sorted(dev.visits) == [1, 2, 3, 5, 6, 7, 8, 9]          # rank 4 has no Visit
    assert dev.recoveries >= 1 and dev.screen == "home"
    st = nv.LeagueState(str(tmp_path / "league_state.json"))
    assert st.next_rank == 10 and len(st.data["players"]) == 8


def test_runner_new_pass_skips_known_then_waits(tmp_path):
    dev = FakeLeague(league(4))
    r, labeled = make_runner(dev, tmp_path, idle_after_empty_pass=3600)
    original = dev.bot_paused
    dev.bot_paused = lambda: (False if r.state.data["pass"] >= 3 else original())
    assert r.run() == runner.EXIT_DONE       # stopped: "bot was resumed"
    assert len(labeled) == 4                 # pass 2 found only known players
    assert r.state.data["pass"] == 3


def test_runner_skips_a_rank_that_keeps_failing(tmp_path):
    dev = FakeLeague(league(5))
    r, labeled = make_runner(dev, tmp_path, max_villages=4, skip_after=2)
    real = r.new_labeler

    def picky():
        lab = real()
        if dev.visiting is dev.players[2]:
            def boom(note=""):
                raise RuntimeError("village wouldn't load")
            lab.label_village = boom
        return lab
    r.new_labeler = picky
    assert r.run() == runner.EXIT_DONE
    assert [n for n, _, _ in labeled] == ["player00", "STARS MAD", "player03", "STARS MAD"]
    assert r.state.data["failures"] == {"3": 2}


def test_runner_gives_up_and_says_so(tmp_path):
    dev = FakeLeague(league(5))
    dev.ensure_home = lambda: False          # nothing brings the game back
    dev.dead = True
    r, _ = make_runner(dev, tmp_path, max_failures=3)
    assert r.run() == runner.EXIT_FATAL
    assert dev.notices and dev.notices[0][0] == "error"


def test_runner_stops_on_request_and_when_bot_resumes(tmp_path):
    dev = FakeLeague(league(5))
    r, labeled = make_runner(dev, tmp_path)
    runner.request_stop(str(tmp_path))
    os.utime(runner.stop_file(str(tmp_path)))
    dev.paused = False                       # someone resumed the bot
    assert r.run() == runner.EXIT_DONE and labeled == []


def test_one_labeler_at_a_time(tmp_path):
    with runner.instance_lock(str(tmp_path)):
        with pytest.raises(runner.AlreadyRunning):
            with runner.instance_lock(str(tmp_path)):
                pass
    with runner.instance_lock(str(tmp_path)):
        pass


def test_supervisor_restarts_after_crash_and_hang():
    codes = iter([1, runner.EXIT_HUNG, runner.EXIT_DONE])
    assert runner.supervise([], sleep=lambda s: None, spawn=lambda: next(codes)) == runner.EXIT_DONE
    assert runner.supervise([], sleep=lambda s: None, spawn=lambda: 1,
                            max_restarts_per_hour=3) == runner.EXIT_FATAL
    assert runner.supervise([], sleep=lambda s: None,
                            spawn=lambda: runner.EXIT_FATAL) == runner.EXIT_FATAL


def test_watchdog_fires_when_nothing_happens():
    import threading
    import time
    fired = threading.Event()
    dog = runner.Watchdog(limit=0.2, on_fire=fired.set)
    dog._stop.wait = lambda t: time.sleep(0.05) or dog._stop.is_set()   # check often
    dog.start()
    try:
        assert fired.wait(3)
    finally:
        dog.stop()


# -- base outline on bright forest scenery ---------------------------------------
def test_base_outline_leaves_out_a_bright_forest():
    rng = np.random.default_rng(1)
    hsv = np.zeros((900, 1600, 3), np.uint8)
    hsv[..., 0], hsv[..., 1] = 40, 140                      # forest: speckled green
    hsv[..., 2] = rng.integers(40, 130, (900, 1600))
    hsv = cv2.blur(hsv, (3, 3))
    diamond = np.array([[800, 60], [1400, 450], [800, 840], [200, 450]], np.int32)
    lawn = np.zeros((900, 1600), np.uint8)
    cv2.fillConvexPoly(lawn, diamond, 1)
    hsv[lawn == 1] = (45, 104, 110)                         # smooth lawn
    img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    for x in range(400, 1250, 90):                          # buildings on it
        for y in range(250, 680, 80):
            if lawn[y, x]:
                img[y - 25:y + 15, x - 20:x + 20] = (40, 90, 160)
    out = core.base_outline(img)
    assert out is not None and len(out) > 4                 # found, not the fallback
    area, true_area = cv2.contourArea(out), cv2.contourArea(diamond)
    assert true_area * 0.9 < area < true_area * 1.25
    assert cv2.pointPolygonTest(out, (100, 100), False) < 0
    assert cv2.pointPolygonTest(out, (800, 450), False) > 0


def test_base_outline_falls_back_on_non_grass_scenery():
    rng = np.random.default_rng(2)
    img = rng.integers(20, 90, (900, 1600, 3)).astype(np.uint8)     # stone / lava ground
    img[300:600, 500:1100] = (40, 60, 150)                          # buildings, no lawn
    out = core.base_outline(img)
    assert out is not None and len(out) == 4                        # the default diamond
    assert core.base_outline(img, fallback=False) is None
    spots = core.deselect_spots(out, core.Config())
    assert len(spots) >= 3 and all(cv2.pointPolygonTest(out, p, False) < 0 for p in spots)

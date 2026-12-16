"""Batch wall upgrades: several walls of one level in a single Confirm.

The Build panel lists walls as one row per level ("Wall x 73 ... 10 000 000",
"Wall x 14 ... 8 000 000", "Wall ... 6 000 000"): the count of walls at that
level and the price of ONE wall's next level. Tapping a Wall row selects one
of those walls and shows its action bar (Info, Select Row, Upgrade More,
gold Upgrade, elixir Upgrade, Wall Ring). Every tap on "Upgrade More" adds
one more wall of the same level to the selection, so

    walls = min(count, resource // price)
    tap row, tap Upgrade More (walls - 1) times, tap the gold/elixir Upgrade

opens one dialog for all of them, and one Confirm upgrades them all.

All through adb (1600x900 screenshots), like upgrader.py, whose helpers this
reuses: the panel, its rows, the dialog and its X. The caller holds the
capture lock (a farming run does).

Safety rules (same spirit as upgrader._confirm):
  * Confirm is tapped only when, on the frame the tap is based on: the dialog
    is open, its title is about walls, its level is the planned one (and not
    above the target), the price is NOT shown in red (red = gem top-up), the
    price icon has the colour of the planned resource (not a Wall Ring), and
    the resource Confirm button is where it belongs.
  * Anything else after Confirm (Goblin Builder gem offer) is dismissed with
    Android BACK, which never buys anything.
  * The Wall Ring button and gem buttons are never tapped.
"""
import os
import re
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import adb
from . import upgrader as U
from .home import ensure_home
from .resources import _wall, read_real_builder_counter, read_resources

WALL_ID = 1000010
SHOT_DIR = os.path.join(U._REPO, "data", "screens", "walls")
ROW_COST_X = (1400, 1568)            # the row's price text (one wall)
BAR_REGION = (0, 540, 1170, 900)     # x0 y0 x1 y1: wall action bar, both rows (panel open)
MORE_TAP_DELAY = 0.35
BUTTON_MATCH = 0.85
ICON_TO_TAP = (57, 50)               # price icon -> a point inside its Upgrade button
WALLS_OKAY_POS = (900, 548)          # misc/walls_dialog_okay.png
WALLS_OKAY_TAP = (972, 580)
WALLS_CANCEL_TAP = (623, 578)
MAX_ROUNDS = 12                      # batches per call (one per level/resource)
MAX_PAGES = 40

# Wall costs per level for when no game data is at hand (game 19.32):
# price shown on the row -> the level the wall reaches.
DEFAULT_COST_TO_LEVEL = {500_000: 11, 1_000_000: 12, 1_500_000: 13, 2_000_000: 14,
                         3_000_000: 15, 4_000_000: 16, 5_000_000: 17, 6_000_000: 18,
                         8_000_000: 19, 10_000_000: 20}


@dataclass
class WallRow:
    top: int
    bottom: int
    count: int
    cost: int
    to_level: int | None = None

    @property
    def mid(self):
        return (self.top + self.bottom) // 2


@dataclass
class Batch:
    """One planned batch: `walls` walls of `row`'s level, paid with `resource`."""
    row: WallRow
    resource: str
    walls: int


@dataclass
class BatchResult:
    status: str = "ok"          # ok / done / poor / no_builder / failed
    upgraded: int = 0           # walls upgraded (by the drop in resources)
    spent: dict = field(default_factory=lambda: {"gold": 0, "elixir": 0})
    reason: str = ""
    batches: list = field(default_factory=list)       # (to_level, resource, walls)
    screenshots: list = field(default_factory=list)


# --- pure helpers (unit-tested) -------------------------------------------------

_ROW = re.compile(r"^\W*wa[il1]{1,2}s?(?:\W*[xX]\W*(\d{1,3})|\b)", re.I)


def parse_wall_row(text):
    """Number of walls in a panel row title, or None if it isn't a Wall row.
    'Wall x 73' / 'Wallx73' -> 73, 'Wall' -> 1, 'Wall Breaker' -> None.
    A count OCR lost ('Wall x') counts as 1: the batch is then just smaller."""
    t = (text or "").strip()
    m = _ROW.match(t)
    if not m:
        return None
    if m.group(1):
        return int(m.group(1))
    rest = t[m.end():].strip().lower()
    if rest[:1].isalpha() and not re.match(r"x\b", rest):
        return None                         # "Wall Breaker" and the like
    return 1


def cost_to_level_map(gd=None):
    """{price of one wall: level it reaches}, from game data when given."""
    if gd is None:
        return dict(DEFAULT_COST_TO_LEVEL)
    from .catalog import step
    out = {}
    for lvl in range(1, 40):
        s = step(gd, WALL_ID, lvl)
        if s is None:
            if lvl > 5:
                break
            continue
        out.setdefault(s.cost, s.to_level)
    return out or dict(DEFAULT_COST_TO_LEVEL)


def plan(rows, resources, use=("gold", "elixir"), target=None, keep=None):
    """The next batch to do, or None.

    Cheapest level first (lowest level walls), never a level above `target`.
    `resources` = {"gold": n, "elixir": n}; `keep` = amounts to leave."""
    keep = keep or {}
    ok_rows = [r for r in rows if r.count >= 1 and r.cost > 0
               and (target is None or r.to_level is None or r.to_level <= target)]
    for row in sorted(ok_rows, key=lambda r: r.cost):
        for res in use:
            have = (resources.get(res) or 0) - (keep.get(res) or 0)
            n = min(row.count, have // row.cost) if have > 0 else 0
            if n >= 1:
                return Batch(row, res, int(n))
    return None


def all_above_target(rows, target):
    return target is not None and bool(rows) and all(
        r.to_level is not None and r.to_level > target for r in rows)


# --- reading the screen ---------------------------------------------------------

def _red_to_white(rgb):
    """The game draws a price it can't afford in red: paint those digits
    white so the white-digit reader reads them (live: 10 000 000 in red)."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    h, s, v = cv2.split(hsv)
    red = (v >= 170) & (s >= 100) & ((h <= 8) | (h >= 172))
    out = rgb.copy()
    out[red] = 255
    return out


def read_row_cost(img, top, bottom):
    """Price of one wall in a panel row: white digits when affordable, red
    when not (right after a batch spent the loot)."""
    x0, x1 = ROW_COST_X
    crop = cv2.cvtColor(img[top + 30:bottom - 4, x0:x1], cv2.COLOR_BGR2RGB)
    w = _wall()
    for picture in (crop, _red_to_white(crop)):
        try:
            digits = w._classify_digit_mask(w._storage_mask(picture))
        except cv2.error:
            continue
        if digits and len(digits) <= 9 and int(digits) > 0:
            return int(digits)
    return None


def read_row_title(img, top):
    """Row title; short names ('Wall') come out empty with --psm 7, so fall
    back to --psm 8 on a narrower crop (live: 'Wall', 'Smasher')."""
    text = U.read_row_name(img, top)
    if len(text.strip()) >= 3:
        return text
    crop = img[top + 4:top + 34, U.ROW_NAME_X[0]:1400]
    return U._tesseract().image_to_string(U._white_text(crop), config="--psm 8").strip()


COUNT_X = (69, 139)          # the "N" of "Wall x N", from ROW_NAME_X[0]


def read_row_count(img, top):
    """N of a "Wall x N" title with the storage digit reader: Tesseract
    reads this font's "11" as "1" (live: 'Wall x 11' -> 1)."""
    x0 = U.ROW_NAME_X[0]
    crop = cv2.cvtColor(img[top + 4:top + 34, x0 + COUNT_X[0]:x0 + COUNT_X[1]], cv2.COLOR_BGR2RGB)
    w = _wall()
    try:
        digits = w._classify_digit_mask(w._storage_mask(crop))
    except cv2.error:
        return None
    return int(digits) if digits and len(digits) <= 3 and int(digits) > 0 else None


def wall_rows(img, cost_levels):
    """WallRow for every Wall row visible on a settled panel frame."""
    out = []
    for top, bottom in U.detect_rows(img):
        if U.row_in_progress(img, top, bottom):
            continue
        title = read_row_title(img, top)
        count = parse_wall_row(title)
        if count is None:
            continue
        if re.search(r"[xX]", title):
            count = read_row_count(img, top) or count
        # Keep a Wall row whose price didn't read (cost 0): dropping it made
        # the scan think every wall was maxed and ended the run.
        cost = read_row_cost(img, top, bottom) or 0
        out.append(WallRow(top, bottom, count, cost, cost_levels.get(cost)))
    return out


_btn_tpl = {}


def _bar_template(name):
    if name not in _btn_tpl:
        img = cv2.imread(os.path.join(U._MISC, name), cv2.IMREAD_COLOR)
        if img is None:
            raise U.UpgradeError(f"template misc/{name} missing")
        _btn_tpl[name] = img
    return _btn_tpl[name]


def _bar_hits(img, name, threshold=BUTTON_MATCH):
    """Centres of a template's matches in the action bar, best first."""
    x0, y0, x1, y1 = BAR_REGION
    tpl = _bar_template(name)
    res = cv2.matchTemplate(img[y0:y1, x0:x1], tpl, cv2.TM_CCOEFF_NORMED)
    th, tw = tpl.shape[:2]
    ys, xs = np.where(res >= threshold)
    out = []
    for x, y in sorted(zip(xs, ys), key=lambda q: -res[q[1], q[0]]):
        c = (x0 + int(x) + tw // 2, y0 + int(y) + th // 2)
        if all(abs(c[0] - o[0]) > 15 or abs(c[1] - o[1]) > 15 for o in out):
            out.append(c)
    return out


def find_more_button(img):
    """'Upgrade More' (single wall selected): its label's centre, or None."""
    hits = _bar_hits(img, "wall_upgrade_more.png")
    return hits[0] if hits else None


def find_add_button(img):
    """'Add Wall' (+1, after Upgrade More): its label's centre, or None."""
    hits = _bar_hits(img, "wall_add_wall.png")
    return hits[0] if hits else None


def upgrade_buttons(img):
    """{"gold": (x, y), "elixir": (x, y)}: where to tap the gold / elixir
    Upgrade button, found by the price icon at its top right (same icons with
    one wall selected and in the Add Wall mode; the Wall Ring button has none).
    Each also carries the price read next to the icon: see button_price."""
    out = {}
    for kind in ("gold", "elixir"):
        hits = _bar_hits(img, f"wall_price_{kind}.png")
        if hits:
            ix, iy = hits[0]
            out[kind] = (ix - ICON_TO_TAP[0], iy + ICON_TO_TAP[1])
    return out


def button_price(img, tap):
    """Price on an Upgrade button (the total for all selected walls), or None."""
    ix, iy = tap[0] + ICON_TO_TAP[0], tap[1] - ICON_TO_TAP[1]
    crop = cv2.cvtColor(img[iy - 14:iy + 14, ix - 130:ix - 10], cv2.COLOR_BGR2RGB)
    w = _wall()
    try:
        digits = w._classify_digit_mask(w._storage_mask(crop))
    except cv2.error:
        return None
    return int(digits) if digits and len(digits) <= 10 else None


WALLS_TITLE_POS = (612, 248)         # misc/walls_dialog_title.png ("Upgrade Walls")
WALLS_TEXT_BOX = (440, 360, 1160, 450)  # "...upgrade the selected Walls for N Gold?"
_AMOUNT = re.compile(r"walls\s*for\s*([0-9OoIl|][0-9OoIl|\s,.]*?)\s*(gold|elixir)", re.I)


def walls_dialog_open(img):
    """Centre of the "Upgrade Walls" title if that dialog is open, else None."""
    return _near(img, "walls_dialog_title.png", WALLS_TITLE_POS)


def _near(img, name, pos, tol=25, threshold=0.85):
    tpl = _bar_template(name)
    res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(res)
    if score >= threshold and abs(x - pos[0]) <= tol and abs(y - pos[1]) <= tol:
        th, tw = tpl.shape[:2]
        return x + tw // 2, y + th // 2
    return None


def parse_walls_text(text):
    """'...the selected Walls for 10000000 Gold?' -> (10000000, 'gold') or None.
    Tesseract reads this font's 0 as O now and then ('1OOOO000')."""
    m = _AMOUNT.search(text or "")
    if not m:
        return None
    digits = m.group(1).translate(str.maketrans("OoIl|", "00111"))
    digits = re.sub(r"\D", "", digits)
    return (int(digits), m.group(2).lower()) if digits else None


def read_walls_dialog(img):
    """(amount, resource) asked by the Upgrade Walls dialog, or None.
    The plain read mixes digits with letters ('GO00000' for 6000000), so
    the word after "for" is read again with digits only."""
    x0, y0, x1, y1 = WALLS_TEXT_BOX
    gray = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    T = U._tesseract()
    d = T.image_to_data(bw, config="--psm 6", output_type="dict")
    words = [i for i, t in enumerate(d["text"]) if t.strip()]
    for j in range(len(words) - 2):
        if d["text"][words[j]].strip().lower() != "for":
            continue
        res = re.match(r"\W*(gold|elixir)", d["text"][words[j + 2]], re.I)
        if not res:
            continue
        k = words[j + 1]
        l, t, w, h = d["left"][k], d["top"][k], d["width"][k], d["height"][k]
        crop = bw[max(0, t - 6):t + h + 6, max(0, l - 6):l + w + 6]
        crop = cv2.copyMakeBorder(crop, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)
        digits = T.image_to_string(
            crop, config="--psm 7 -c tessedit_char_whitelist=0123456789").strip()
        if digits.isdigit():
            return int(digits), res.group(1).lower()
    return parse_walls_text(" ".join(d["text"][i] for i in words))


def confirm_problems(img, batch):
    """Why Okay must NOT be tapped on this frame ([] = all checks pass)."""
    problems = []
    if not walls_dialog_open(img):
        problems.append("the Upgrade Walls dialog is not open")
    read = read_walls_dialog(img)
    want = (batch.walls * batch.row.cost, batch.resource)
    if read != want:
        problems.append(f"dialog asks {read}, planned {want}")
    if not _near(img, "walls_dialog_okay.png", WALLS_OKAY_POS):
        problems.append("Okay button not where expected")
    return problems


# --- driving the game -----------------------------------------------------------

def _shot(img, name, result, shot_dir):
    os.makedirs(shot_dir, exist_ok=True)
    path = os.path.join(shot_dir, time.strftime("%Y%m%d_%H%M%S_") + name + ".png")
    cv2.imwrite(path, img)
    result.screenshots.append(path)
    return path


def open_panel(serial, log):
    """Home screen -> Build panel on the builders' tab. True on success."""
    adb.tap(*U.COUNTER_TAP, serial=serial)
    pos, _ = U._wait(U.panel_open, 6, serial)
    if not pos:
        log("walls: the Build panel did not open")
        return False
    return U.open_tab("builder", serial, log)


def scan_wall_rows(serial, log, cost_levels):
    """Scroll the open panel until Wall rows show; keep scrolling while the
    last visible row is a Wall row (more levels may follow below).
    Returns (rows on the current frame, frame) or ([], frame) at the end."""
    prev = None
    img = U.settled_frame(serial)
    for _ in range(MAX_PAGES):
        if U.dialog_open(img):                     # a stray dialog: close it first
            U.close_dialog(serial, log)
            img = U.settled_frame(serial)
            continue
        if not U.panel_open(img):
            log("walls: the panel closed unexpectedly")
            return [], img
        rows = wall_rows(img, cost_levels)
        all_rows = U.detect_rows(img)
        last_is_wall = bool(rows and all_rows and rows[-1].top == all_rows[-1][0])
        if rows and not last_is_wall:
            return rows, img
        strip = img[U.LIST_Y[0]:U.LIST_Y[1], 1185:1595]
        if prev is not None and np.abs(strip.astype(int) - prev.astype(int)).mean() < 2:
            return rows, img                       # end of the list
        prev = strip
        # Drag up by about half a page when wall rows are already in view,
        # so the rows above stay visible; a full page otherwise.
        lift = 200 if rows else 380
        now = adb.screencap(serial)
        if U.dialog_open(now):
            continue
        adb.swipe(U.DRAG_X, 720, U.DRAG_END_X, 720 - lift, 800, serial=serial)
        time.sleep(1.2)
        img = U.settled_frame(serial)
        if U.dialog_open(img):
            log("walls: a scroll drag opened a dialog; closing it")
            U.close_dialog(serial, log)
            img = U.settled_frame(serial)
    return [], img


def _cancel_dialog(serial, log):
    if walls_dialog_open(adb.screencap(serial)):
        adb.tap(*WALLS_CANCEL_TAP, serial=serial)
        gone, _ = U._wait(lambda im: not walls_dialog_open(im), 4, serial)
        if not gone:
            log("walls: warning: the Upgrade Walls dialog did not close")


def _confirm(batch, serial, log, result, shot_dir):
    """Guarded Okay on the open "Upgrade Walls" dialog. True = it closed
    with nothing else popping up (the caller checks what was spent)."""
    frame = adb.screencap(serial)
    tag = f"walls_{batch.walls}x_L{batch.row.to_level}_{batch.resource}"
    _shot(frame, tag + "_dialog", result, shot_dir)
    problems = confirm_problems(frame, batch)
    if problems:
        _cancel_dialog(serial, log)
        result.reason = "not confirmed: " + "; ".join(problems)
        log("walls: " + result.reason)
        return False
    adb.tap(*WALLS_OKAY_TAP, serial=serial)
    log(f"walls: tapped Okay: {batch.walls} wall(s) -> level {batch.row.to_level} "
        f"for {batch.walls * batch.row.cost:,} {batch.resource}")
    time.sleep(2.5)
    after = adb.screencap(serial)
    _shot(after, tag + "_after_okay", result, shot_dir)
    if walls_dialog_open(after) and not confirm_problems(after, batch):
        _cancel_dialog(serial, log)
        result.reason = "the Okay tap did not register; dialog cancelled, nothing spent"
        return False
    popup = U.popup_after_confirm(after)
    if popup:
        # e.g. the gem-paid Goblin Builder offer: back out, never tap in it.
        for _ in range(3):
            adb.shell(f"input keyevent {U.KEYCODE_BACK}", serial=serial)
            time.sleep(1.5)
            img = adb.screencap(serial)
            if U.panel_open(img) or U.is_home(img):
                break
        result.reason = popup + "; dismissed with BACK, nothing tapped in it"
        if "Goblin" in popup:
            result.status = "no_builder"
        log("walls: " + result.reason)
        return False
    return True


def _select_walls(batch, have, serial, log, result, shot_dir):
    """Select batch.walls walls of the row's level and open "Upgrade Walls".

    Live 2026-12-15 (game 19.32): tapping a Wall row selects one wall; its
    bar has Info / Select Row / Upgrade More over gold Upgrade / elixir
    Upgrade / Wall Ring. "Upgrade More" turns it into "Wall (Level N) x 1"
    with Remove Wall / Add Wall / Upgrade (gold) over Upgrade (elixir) / Wall
    Ring; each "Add Wall" adds one wall and the Upgrade prices show the
    total. That Upgrade opens "Upgrade Walls: ... the selected Walls for
    <total> Gold?" with Cancel / Okay. This path is used for one wall too, so
    there is a single kind of dialog to check. The total on the button is
    read back before the Upgrade tap: a whole number of walls, no more than
    planned, affordable. Returns True once the dialog is open."""
    adb.tap(U.ROW_TAP_X, batch.row.mid, serial=serial)
    time.sleep(1.8)                            # the camera moves to the wall
    img = adb.screencap(serial)
    if U.dialog_open(img):                     # some other dialog: never act on it
        U.close_dialog(serial, log)
        result.reason = "tapping the Wall row opened a dialog"
        return False
    more = find_more_button(img)
    if not more:
        _shot(img, "walls_no_more_button", result, shot_dir)
        result.reason = "no 'Upgrade More' button after selecting a wall"
        return False
    adb.tap(*more, serial=serial)
    time.sleep(1.2)
    img = adb.screencap(serial)
    add = find_add_button(img)
    if not add:
        _shot(img, "walls_no_add_button", result, shot_dir)
        result.reason = "'Upgrade More' did not show the Add Wall button"
        return False
    for _ in range(batch.walls - 1):
        adb.tap(*add, serial=serial)
        time.sleep(MORE_TAP_DELAY)
    time.sleep(0.8)
    img = adb.screencap(serial)
    _shot(img, f"walls_selected_{batch.walls}", result, shot_dir)
    buttons = upgrade_buttons(img)
    if batch.resource not in buttons:
        result.reason = f"no {batch.resource} Upgrade button under the selected walls"
        return False
    price = button_price(img, buttons[batch.resource])
    if not price or price % batch.row.cost:
        result.reason = (f"the Upgrade button price {price} is not a whole number of "
                         f"walls at {batch.row.cost:,}")
        return False
    walls = price // batch.row.cost
    if walls != batch.walls:
        log(f"walls: {walls} wall(s) selected, planned {batch.walls} (a tap was missed?)")
    if walls > batch.walls or price > (have.get(batch.resource) or 0):
        result.reason = f"selected {walls} walls for {price:,}: more than planned or affordable"
        return False
    batch.walls = walls
    adb.tap(*buttons[batch.resource], serial=serial)
    opened, _ = U._wait(walls_dialog_open, 5, serial)
    if not opened:
        result.reason = "the Upgrade button did not open the Upgrade Walls dialog"
        return False
    time.sleep(0.5)                            # open animation
    return True


def upgrade_walls(serial=adb.SERIAL, log=print, use=("gold", "elixir"), target=None,
                  gd=None, keep=None, shot_dir=SHOT_DIR, max_rounds=MAX_ROUNDS,
                  dry_run=False, max_walls=None):
    """Spend gold and/or elixir on walls, many per Confirm, cheapest level
    first, never above `target` (None = as high as the Town Hall allows).
    The caller holds the capture lock. Returns BatchResult:
      done        no wall left that can (or should) be upgraded
      poor        not enough of the resources for one more wall
      no_builder  no free (real) builder: the game would offer the Goblin
      failed      something on screen was not as expected (see reason)
      ok          stopped after max_rounds batches (or a dry run)
    dry_run: select the walls and open the dialog, check it, close it.
    max_walls: at most this many walls per batch (tests)."""
    result = BatchResult()
    cost_levels = cost_to_level_map(gd)
    for _ in range(max_rounds):
        if not ensure_home(serial, log):
            result.status, result.reason = "failed", "could not reach the home screen"
            return result
        home = adb.screencap(serial)
        res = read_resources(home)
        have = {"gold": res.gold, "elixir": res.elixir}
        if any(have[r] is None for r in use):
            result.status, result.reason = "failed", f"could not read resources ({have})"
            return result
        counter = read_real_builder_counter(home)
        if not counter or counter[0] < 1:
            result.status = "no_builder"
            result.reason = f"no free builder (counter {counter})"
            return result
        if not open_panel(serial, log):
            result.status, result.reason = "failed", "could not open the Build panel"
            return result
        try:
            rows, _ = scan_wall_rows(serial, log, cost_levels)
            if not rows:
                result.status, result.reason = "done", "no Wall row in the Build panel (walls maxed for this Town Hall)"
                return result
            if not any(r.cost for r in rows):
                result.status = "failed"
                result.reason = f"could not read the price of {len(rows)} Wall row(s)"
                _shot(adb.screencap(serial), "walls_price_unread", result, shot_dir)
                return result
            if all_above_target(rows, target):
                result.status, result.reason = "done", f"all walls are at level {target} or higher"
                return result
            batch = plan(rows, have, use, target, keep)
            log(f"walls: rows {[(r.count, r.to_level, r.cost) for r in rows]}, have {have}, "
                f"plan {batch and (batch.walls, batch.row.to_level, batch.resource)}")
            if batch is None:
                result.status = "poor"
                result.reason = "not enough " + "/".join(use) + " for one more wall"
                return result
            if max_walls:
                batch.walls = min(batch.walls, max_walls)
            if not _select_walls(batch, have, serial, log, result, shot_dir):
                result.status = "failed"
                return result
            if dry_run:
                frame = adb.screencap(serial)
                _shot(frame, f"walls_dryrun_{batch.walls}x_L{batch.row.to_level}", result, shot_dir)
                problems = confirm_problems(frame, batch)
                _cancel_dialog(serial, log)
                result.batches.append((batch.row.to_level, batch.resource, batch.walls))
                result.reason = ("dry run: dialog checks " +
                                 ("all pass" if not problems else "fail: " + "; ".join(problems)))
                log("walls: " + result.reason)
                return result
            if not _confirm(batch, serial, log, result, shot_dir):
                if result.status == "ok":
                    result.status = "failed"
                return result
        finally:
            U.close_panel(serial, log)
        # Count by what was really spent (a missed "More" tap means fewer walls).
        ensure_home(serial, log)
        after = read_resources(adb.screencap(serial))
        now = getattr(after, batch.resource)
        spent = (have[batch.resource] - now) if now is not None else None
        if spent is not None and spent > 0:
            n = int(round(spent / batch.row.cost))
        else:
            n = batch.walls if spent is None else 0
        result.spent[batch.resource] += max(0, spent or 0)
        result.upgraded += n
        result.batches.append((batch.row.to_level, batch.resource, n))
        log(f"walls: upgraded {n} wall(s) to level {batch.row.to_level} "
            f"with {batch.resource} (spent {spent})")
        if n == 0:
            result.status = "failed"
            result.reason = "Confirm closed the dialog but nothing was spent"
            return result
    result.reason = f"stopped after {max_rounds} batches"
    return result

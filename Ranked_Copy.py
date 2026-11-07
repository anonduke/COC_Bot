"""
Ranked_Copy.py - main Clash of Clans bot (home village + Builder Base) with
the Tkinter control panel.

Updated for the Oct-2026 CoC UI (Battle button bottom-left, Build button
bottom-right, army review screen before every attack) and made independent
of screen size: every coordinate below is in 1600x900 REFERENCE game pixels
and all screen access goes through game.py (ADB by default, so it works the
same on the server whatever its monitor, DPI scaling or window size).
"""
from datetime import datetime
from random import randint
import time
import math
import logging
import os
import glob
import threading
import traceback
from typing import Dict

import cv2
import numpy as np

import game as g

# Wall upgrade module (optional - bot still works if wall.py is missing)
try:
    import wall as _wall
    _wall.DEBUG = 0          # silence wall.py console output when called from here
    WALL_UPGRADE_AVAILABLE = True
except Exception:
    WALL_UPGRADE_AVAILABLE = False
    logging.warning("wall.py not found - wall upgrade feature disabled")

LOG_FILE = os.path.join(g.BASE_DIR, 'coc_bot_detailed.log')
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.DEBUG,
    format='%(asctime)s - %(levelname)s - %(funcName)s - %(message)s'
)

timestamps: Dict[str, datetime] = {
    'start': None,
    'collectResources': None,
    '_lastInteraction': None
}
CONFIG = {
    'goblin_attack': 0,
    'min_gold_to_attack': 0,
    'max_attack_attempts': 20,
    'battle_wait_timeout': 45,
    'retry_attempts': 3,
    'retry_delay': 0.5,
    'ranked_mode': False,       # Toggle for ranked battle mode
    'wall_upgrade': False,      # Toggle wall upgrade between attack runs
    'wall_check_every': 5,      # Run wall upgrade check every N successful attacks
    'event_troops': False,      # Toggle deployment of the current event troop
    'event_troop_count': 10,    # Number of event troops to deploy (varies per event)
    'builder_base': False,      # Toggle Builder Base attack mode (different flow/troops)
    'builder_cart_check_every': 5,  # Check the Builder Base elixir cart every N successful attacks
    'ai_deploy': False,         # Toggle AI-aimed spell drops (heat-map + lead-ahead targeting)
    'battle_seconds': 60,       # how long to let a normal attack run before ending it
    'ranked_battle_seconds': 120,
    'reconnect_wait_min': 10,   # someone else opened the village: wait this long, then reload
}

attack_count = 0          # counts successful attacks for wall upgrade trigger
walls_this_session = 0    # total walls upgraded in current bot session
_last_heartbeat = 0.0     # epoch time of last bot activity (used by monitor)
_monitor_stop_evt = None  # threading.Event set when bot stops
_paused_until = 0.0       # epoch time; bot actions wait while another device uses the village


# ---------------------------------------------------------------------------
#  DEPLOY COORDINATES
# ---------------------------------------------------------------------------
# These were measured on the old 1280x720 layout (screen coords with the
# window at ~(36,-4)). The battle camera is unchanged apart from the size, so
# they convert to the 1600x900 reference frame with one fixed transform -
# verified live: the goblin ring lands exactly on the red deploy border.
def _legacy(x, y):
    return int((x - 36) * 1.25), int((y + 4) * 1.25)


def _legacy_list(points):
    return [_legacy(x, y) for x, y in points]


goblins_positions = _legacy_list([
    (509, 305), (242, 327), (263, 320), (283, 308), (308, 293), (328, 277), (346, 260), (362, 249), (385, 235), (407, 217), (416, 206),
    (435, 192), (454, 177), (479, 160), (497, 143), (516, 129), (537, 110), (551, 98), (567, 86), (594, 67), (605, 58), (642, 48), (667, 46), (692, 51), (717, 57), (740, 62), (763, 74), (784, 90), (803, 105), (825, 126), (846, 144), (866, 152),
    (880, 159), (901, 168), (912, 176), (934, 189), (945, 201), (965, 218), (988, 235), (998, 242), (1023, 263), (1050, 283), (1062, 290), (1092, 318),
    (1108, 330), (1130, 358), (1131, 368), (1129, 401), (1120, 416), (1101, 433), (1084, 448), (1063, 473), (1050, 488), (1033, 501), (986, 521),
    (979, 526), (971, 540), (956, 552), (938, 565), (927, 571), (908, 578), (508, 577), (483, 573), (452, 558), (430, 541), (410, 518), (390, 506),
    (375, 497), (362, 489), (353, 484), (339, 470), (320, 462), (298, 445), (279, 422), (277, 410), (256, 395), (238, 374), (230, 337), (234, 328), (244, 320), (263, 311)
])
wallbreaker_position = _legacy_list([
    (509, 305), (328, 277), (385, 235), (435, 192), (516, 129), (605, 58), (880, 159), (1101, 433),
    (277, 410), (353, 484), (277, 410), (1129, 401)])
electro_dragon_positions = _legacy_list([
    (342, 260), (362, 245), (377, 234), (395, 223), (413, 210),
    (431, 197), (454, 181), (395, 223), (377, 234)
])
new_troop_positions = _legacy_list([
    (330, 268), (338, 262), (345, 256), (353, 250), (360, 244),
    (368, 238), (375, 232), (383, 226), (390, 220), (398, 214),
    (405, 208), (413, 202), (420, 196), (428, 190), (435, 184),
    (443, 178), (450, 172), (340, 272), (348, 265), (356, 258),
    (363, 252), (371, 246), (378, 240), (386, 234), (393, 228),
    (401, 222), (408, 216), (416, 210), (423, 204), (431, 198),
    (438, 192), (446, 186), (453, 180), (335, 264), (343, 257),
    (350, 251), (358, 245), (365, 239), (373, 233), (380, 227),
    (388, 221), (395, 215), (403, 209), (410, 203), (418, 197),
    (425, 191), (433, 185), (440, 179), (448, 173), (455, 167),
])
balloon_positions = _legacy_list([
    (342, 260), (362, 245), (377, 234), (395, 223), (413, 210),
    (431, 197), (454, 181), (377, 234), (395, 223), (413, 210),
    (395, 223), (342, 260), (362, 245), (377, 234), (395, 223)
])
warden_position = _legacy(395, 223)
archer_queen_position = _legacy(207, 353)
king_position = _legacy(347, 489)
duke_position = _legacy(347, 489)
prince_position = _legacy(395, 223)
rc_position = _legacy(640, 62)
cc_position = _legacy(207, 353)
baby_dragon_position = _legacy(395, 223)
b_hero_position = _legacy(395, 223)  # Builder Base hero deploy point

rage_spell_positions = _legacy_list([(502, 297), (632, 207), (581, 407), (702, 314)])
freeze_spell_positions = _legacy_list([(595, 409), (687, 341), (760, 273)])

# Never tap these during a battle (End Battle, Boost Army/Heroes, Next, loot
# panel, resource bars, troop bar). A deploy point inside one is skipped.
NO_TAP_ZONES = [
    (0, 0, 270, 250),        # opponent name + available loot
    (1235, 0, 365, 205),     # our resource bars
    (15, 630, 200, 75),      # End Battle
    (215, 630, 265, 80),     # Boost Army
    (490, 630, 265, 80),     # Boost Heroes
    (1320, 575, 280, 130),   # Next
    (0, 735, 1600, 165),     # troop bar
]

# Troop bar (bottom strip) and the card templates used to find each unit.
# ui/ images were captured on the new UI; older ones are kept as fallbacks.
TROOP_BAR = (0, 735, 1600, 165)
CARDS = {
    'queen':      ["ui/hero_queen.png", "heros/archer_queen.PNG"],
    'king':       ["heros/king.PNG"],
    'duke':       ["ui/hero_duke.png", "heros/duke.PNG"],
    'warden':     ["ui/hero_warden.png", "heros/warden.PNG"],
    'prince':     ["ui/hero_minion_prince.png", "heros/prince.PNG"],
    'rc':         ["heros/rc.PNG"],
    'siege':      ["troops/troop_siegebarracks.png"],
    'babydragon': ["ui/troop_babydragon.png", "troops/troop_babydragon.png"],
    'electro':    ["troops/troops_electro.png", "troops/troop_edrag.png"],
    'loon':       ["troops/troops_loon.png"],
    'rage':       ["troops/rage_spell.PNG", "troops/troop_rage.png"],
    'freeze':     ["troops/freez_spell.PNG", "troops/troop_freeze.png"],
    'event':      ["troops/eventtroops.PNG"],
    'newtroop':   ["troops/newtroop.PNG"],
    'wallbreaker': ["troops/wall.PNG", "troops/troop_wallbreaker.png"],
    'goblin':     ["troops/goblin.PNG", "troops/troop_goblin.png"],
}


def _in_no_tap_zone(x, y):
    return any(zx <= x < zx + zw and zy <= y < zy + zh for zx, zy, zw, zh in NO_TAP_ZONES)


def deploy_at(points, jitter=10, delay=0.1, count=None):
    """Tap each deploy point (with jitter), skipping any that would land on
    a battle button. `count` repeats/cycles the list to that many taps."""
    seq = points if count is None else [points[i % len(points)] for i in range(count)]
    for x, y in seq:
        x2, y2 = x + randint(-jitter, jitter), y + randint(-jitter, jitter)
        if _in_no_tap_zone(x2, y2):
            continue
        g.tap(x2, y2)
        time.sleep(delay)


# ---------------------------------------------------------------------------
#  BASIC HELPERS (names kept from the old version)
# ---------------------------------------------------------------------------
def activate_game_window():
    """Check the game is reachable (ADB device or LDPlayer window)."""
    ok = g.is_ready()
    if not ok:
        logging.error("Game not reachable (LDPlayer / ADB)")
    return ok


def locate_image(image_path, confidence=0.8, retries=CONFIG['retry_attempts'], region=None):
    """Find an image (or list of variants) on the game screen with retries.
    Returns reference (x, y) or None."""
    for attempt in range(max(1, retries)):
        pos = g.find(image_path, conf=confidence, region=region)
        if pos:
            logging.info(f"Found '{image_path}' at {pos} (attempt {attempt + 1})")
            return pos
        if attempt < retries - 1:
            time.sleep(CONFIG['retry_delay'])
    logging.debug(f"'{image_path}' not found")
    return None


_bar_cards = None   # set of CARDS names present this attack (None = not scanned)


def scan_troop_bar(confidence=0.75):
    """Note which cards this army has, looking at both ends of the troop
    bar once, so select_card() can skip missing units instantly instead of
    spending ~5 s scrolling for each one."""
    global _bar_cards
    found = set()
    img = g.screenshot()
    for name, paths in CARDS.items():
        if g.find(paths, conf=confidence, region=TROOP_BAR, img=img):
            found.add(name)
    g.swipe(1300, 815, 300, 815, 400)
    time.sleep(0.6)
    img = g.screenshot()
    for name, paths in CARDS.items():
        if name not in found and g.find(paths, conf=confidence, region=TROOP_BAR, img=img):
            found.add(name)
    g.swipe(300, 815, 1500, 815, 400)
    time.sleep(0.5)
    _bar_cards = found
    logging.info(f"Troop bar cards: {sorted(found)}")
    return found


def select_card(name_or_paths, confidence=0.75):
    """Find a unit card on the troop bar and tap it. If it isn't visible the
    bar is scrolled to the other end and searched again (long armies don't
    fit on one screen). Returns the tapped position or None."""
    if isinstance(name_or_paths, str) and _bar_cards is not None and name_or_paths not in _bar_cards:
        return None   # not in this army (or hero upgrading) - skip without scrolling
    paths = CARDS.get(name_or_paths, name_or_paths) if isinstance(name_or_paths, str) else name_or_paths
    for attempt in range(3):
        pos = g.find(paths, conf=confidence, region=TROOP_BAR)
        if pos:
            g.tap(*pos)
            return pos
        if attempt == 0:      # scroll bar to the right end
            g.swipe(1300, 815, 300, 815, 400)
        elif attempt == 1:    # and back to the left end
            g.swipe(300, 815, 1500, 815, 400)
            g.swipe(300, 815, 1500, 815, 400)
        time.sleep(0.6)
    logging.info(f"Card not on troop bar: {name_or_paths}")
    return None


def updateTimestamp(timer: str):
    if timer in timestamps:
        timestamps[timer] = datetime.now()


def recognize_numbers_from_region(region=None):
    """Opponent's available gold on the scouting screen (0 if unreadable)."""
    gold = g.ocr_number(region or g.LOOT_GOLD_REGION)
    logging.debug(f"Recognized gold amount: {gold}")
    return gold


def isGoodOpponent():
    gold = 0
    for _ in range(4):          # loot numbers appear a moment after the base loads
        gold = recognize_numbers_from_region()
        if gold:
            break
        time.sleep(0.7)
    result = gold >= CONFIG['min_gold_to_attack']
    logging.info(f"Opponent gold {gold:,} vs min {CONFIG['min_gold_to_attack']:,} -> {'ATTACK' if result else 'skip'}")
    return result


def isGoodOpponentAdvanced():
    return isGoodOpponent()


# ---------------------------------------------------------------------------
#  HOME VILLAGE: START / NEXT / END
# ---------------------------------------------------------------------------
END_BUTTON_REGION = (0, 600, 260, 130)


def _on_scouting_screen(img=None):
    return g.find("ui/end_battle.png", conf=0.8, img=img, region=END_BUTTON_REGION) is not None


def _end_button(img):
    """Position of the red bottom-left button that ends the attack: it reads
    'End Battle' while scouting and 'Surrender' once troops are down."""
    pos = g.find(["ui/end_battle.png", "ui/surrender_button.png"], conf=0.8, img=img,
                 region=END_BUTTON_REGION)
    if pos:
        return pos
    for t, c, x, y in g.ocr_words(END_BUTTON_REGION, img=img, white=True, psm=11):
        if "surrender" in t or "battle" in t:
            return x, y
    return None


def _zoom_out_battlefield():
    """The battle camera starts at whatever zoom the home village had, so a
    zoomed-in village made every deploy point land inside the base (troops
    refused, only spells went down). Zoom fully out before deploying -
    the deploy coordinates are calibrated for the fully zoomed-out view."""
    if g.zoom_out(steps=6):
        time.sleep(0.8)
        return True
    logging.warning("Could not zoom out battlefield (LDPlayer window hidden/minimized?)")
    return False


def startAttacking():
    """Battle -> Find a Match (regular or ranked) -> army review 'Attack!' ->
    wait for the opponent's base."""
    logging.debug("Starting attack process")
    img = g.screenshot()
    if g.handle_popups(img):           # rate-us / AFK / goblin popups over the village
        time.sleep(1)
        img = g.screenshot()
    if not g.find("ui/battle_button.png", conf=0.75, img=img):
        g.go_home()

    # 1. Battle button (bottom-left)
    g.tap_pos(g.find("ui/battle_button.png", conf=0.75) or g.BATTLE_BUTTON)
    if not g.wait_for("ui/multiplayer_tab.png", timeout=10, conf=0.75):
        logging.error("Battle menu did not open")
        g.save_debug("no_battle_menu")
        return False
    time.sleep(0.5)

    # 2. Find a Match - left card = regular battle, right card = ranked
    matches = g.find_all("ui/find_match_text.png", conf=0.75, region=(60, 560, 880, 200))
    want_ranked = CONFIG['ranked_mode']
    target = None
    for x, y, _ in matches:
        if (x > 490) == want_ranked:
            target = (x, y)
    if not target:
        target = (712, 650) if want_ranked else (272, 650)
        logging.warning(f"Find a Match text not matched - using fixed {target}")
    g.tap(*target)
    logging.info(f"Tapped Find a Match ({'RANKED' if want_ranked else 'NORMAL'})")

    # 3. Army review screen -> Attack!
    pos = g.wait_for("ui/army_attack.png", timeout=15, conf=0.75)
    if not pos:
        logging.error("Army review 'Attack!' button not found")
        g.save_debug("no_army_attack")
        return False
    time.sleep(0.4)
    g.tap(*pos)
    logging.info("Tapped Attack! on army review")

    # 3b. Older ranked confirmation popup (only if the game still shows one)
    if want_ranked:
        time.sleep(1.5)
        g.tap_pos(g.find(["misc/attack_confirm_ranked.png", "ui/okay_button.png"], conf=0.8))

    # 4. Wait for the opponent's base (End Battle button visible)
    logging.info("Waiting for battle screen...")
    end = time.time() + CONFIG['battle_wait_timeout']
    while time.time() < end:
        img = g.screenshot()
        if _on_scouting_screen(img):
            logging.info("Battle screen detected")
            time.sleep(0.8)
            _zoom_out_battlefield()
            return True
        g.handle_popups(img)
        time.sleep(1)
    logging.error(f"Battle screen not found after {CONFIG['battle_wait_timeout']}s")
    g.save_debug("no_battle_screen")
    return False


def nextOpponent() -> bool:
    """Skip to the next opponent (costs gold) and wait for the new base."""
    logging.debug("Entering nextOpponent")
    pos = g.find("ui/next_button.png", conf=0.75, region=(1300, 560, 300, 160))
    if not pos:
        logging.error("Next button not found")
        return False
    g.tap(*pos)
    updateTimestamp('_lastInteraction')
    time.sleep(2)
    for i in range(30):
        img = g.screenshot()
        if _on_scouting_screen(img) and g.find("ui/next_button.png", conf=0.75, img=img,
                                                region=(1300, 560, 300, 160)):
            logging.info("Next battle screen detected")
            time.sleep(1.0)
            _zoom_out_battlefield()
            return True
        time.sleep(1)
    logging.error("Next battle screen not found after 30 seconds")
    return False


def _find_return_home(img):
    pos = g.find("ui/return_home.png", conf=0.75, img=img)
    if pos:
        return pos
    # OCR fallback (first runs, before ui/return_home.png has been captured)
    words = g.ocr_words((300, 600, 1000, 300), img=img, white=True, psm=11)
    for i, (t, c, x, y) in enumerate(words):
        if "return" in t:
            nxt = words[i + 1] if i + 1 < len(words) else None
            if nxt and "home" in nxt[0]:
                return (x + nxt[2]) // 2, y
            return x + 40, y
    return None


def finishBattleAndGoHome(timeout=240):
    """End the current battle (End Battle -> Okay) if it's still running,
    then tap Return Home on the results screen and wait for the village."""
    logging.debug("Entering finishBattleAndGoHome")
    end = time.time() + timeout
    ended_tap = 0.0
    while time.time() < end:
        img = g.screenshot()
        pos = _find_return_home(img)
        if pos:
            g.tap(*pos)
            updateTimestamp('_lastInteraction')
            logging.info("Battle over - returning home")
            if g.wait_for("ui/battle_button.png", timeout=20, conf=0.75):
                time.sleep(1)
                return True
            continue
        okay = g.find(["ui/okay_button.png", "misc/end_ok.PNG"], conf=0.8, img=img)
        if okay:
            g.tap(*okay)
            time.sleep(2)
            continue
        end_btn = _end_button(img)
        if end_btn and time.time() - ended_tap > 6:
            g.tap(*end_btn)
            ended_tap = time.time()
            time.sleep(1.5)
            continue
        if g.find("ui/battle_button.png", conf=0.8, img=img):
            logging.info("Already home")
            return True
        g.handle_popups(img)
        time.sleep(1)
    logging.error("finishBattleAndGoHome timed out")
    g.save_debug("finish_battle_timeout")
    g.go_home()
    return False


# ---------------------------------------------------------------------------
#  AI DEPLOY - heat-map + lead-ahead spell targeting (rage only)
# ---------------------------------------------------------------------------
# Opt-in (CONFIG['ai_deploy']) replacement for the fixed rage spell list.
# Screenshots the battlefield, diffs two samples to find where the troop mass
# is and which way it's moving, then aims 3-7 tiles ahead of it - never within
# AI_MIN_SPELL_SEPARATION_PX of a spell already dropped this attack. Any
# failure falls back to the fixed positions. Freeze never uses this (a missed
# freeze on empty ground wastes the spell).
AI_BATTLE_REGION = (276, 50, 987, 684)   # x, y, w, h  (reference px)
AI_TILE_PX = 27                          # on-screen px per tile at battle zoom
AI_LEAD_TILES_RAGE = (3, 7)
AI_MIN_SPELL_SEPARATION_PX = 87
AI_CLICK_DELAY_ESTIMATE = 0.3


def _ai_capture_gray():
    try:
        return cv2.cvtColor(g.crop(g.screenshot(), AI_BATTLE_REGION), cv2.COLOR_BGR2GRAY)
    except Exception:
        logging.error(f"AI Deploy: capture failed: {traceback.format_exc()}")
        return None


def _ai_troop_mass_centroid(before_gray, after_gray):
    try:
        diff = cv2.absdiff(before_gray, after_gray)
        _, mask = cv2.threshold(diff, 30, 255, cv2.THRESH_BINARY)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        ys, xs = np.nonzero(mask)
        if len(xs) < 60:
            return None
        return float(np.mean(xs)), float(np.mean(ys))
    except Exception:
        logging.error(f"AI Deploy: centroid calc failed: {traceback.format_exc()}")
        return None


def ai_compute_spell_drop(prior_points, lead_tiles=AI_LEAD_TILES_RAGE):
    """Returns a reference (x, y) drop target, or None (caller falls back)."""
    t_start = time.time()
    before = _ai_capture_gray()
    if before is None:
        return None
    time.sleep(0.3)
    t1 = time.time()
    after1 = _ai_capture_gray()
    if after1 is None:
        return None
    pos1 = _ai_troop_mass_centroid(before, after1)
    if not pos1:
        logging.info("AI Deploy: no troop mass detected yet")
        return None
    time.sleep(0.3)
    after2 = _ai_capture_gray()
    t2 = time.time()
    if after2 is None:
        return None
    pos2 = _ai_troop_mass_centroid(after1, after2)

    cx1, cy1 = pos1
    if pos2:
        cx2, cy2 = pos2
        dx, dy = cx2 - cx1, cy2 - cy1
        dist = math.hypot(dx, dy)
        elapsed = max(0.1, t2 - t1)
        if dist > 1:
            dir_x, dir_y, speed = dx / dist, dy / dist, dist / elapsed
        else:
            dir_x, dir_y, speed = 0.0, 0.0, 0.0
        base_x, base_y = cx2, cy2
    else:
        dir_x, dir_y, speed = 0.0, 0.0, 0.0
        base_x, base_y = cx1, cy1

    if dir_x == 0 and dir_y == 0:
        rcx, rcy = AI_BATTLE_REGION[2] / 2, AI_BATTLE_REGION[3] / 2
        ddx, ddy = rcx - base_x, rcy - base_y
        ddist = math.hypot(ddx, ddy)
        if ddist > 1:
            dir_x, dir_y = ddx / ddist, ddy / ddist

    tiles_ahead = randint(*lead_tiles)
    lead = tiles_ahead * AI_TILE_PX + speed * (AI_CLICK_DELAY_ESTIMATE + (time.time() - t2))
    rx, ry, rw, rh = AI_BATTLE_REGION

    def _clamp(sx, sy):
        return (max(rx + 15, min(rx + rw - 15, sx)), max(ry + 15, min(ry + rh - 15, sy)))

    sx, sy = _clamp(int(rx + base_x + dir_x * lead), int(ry + base_y + dir_y * lead))
    for _ in range(4):
        if not any(math.hypot(sx - px, sy - py) < AI_MIN_SPELL_SEPARATION_PX for px, py in prior_points):
            break
        if dir_x == 0 and dir_y == 0:
            dir_x, dir_y = 1.0, 0.0
        sx, sy = _clamp(sx + int(dir_x * AI_MIN_SPELL_SEPARATION_PX), sy + int(dir_y * AI_MIN_SPELL_SEPARATION_PX))
    if _in_no_tap_zone(sx, sy):
        return None
    logging.info(f"AI Deploy: mass ~({int(base_x)},{int(base_y)}) dir=({dir_x:.2f},{dir_y:.2f}) "
                 f"speed={speed:.0f}px/s {tiles_ahead} tiles ahead -> ({sx},{sy}) [{time.time() - t_start:.1f}s]")
    return sx, sy


def _deploy_spell_batch(fixed_positions, ai_prior_points, jitter=5, delay=0.2, lead_tiles=AI_LEAD_TILES_RAGE):
    """Drop one spell per fixed position (spell card already selected).
    AI Deploy aims each drop when enabled; anything it can't place falls
    back to the fixed position."""
    for fx, fy in fixed_positions:
        pt = None
        if CONFIG['ai_deploy']:
            try:
                pt = ai_compute_spell_drop(ai_prior_points, lead_tiles=lead_tiles)
            except Exception:
                logging.error(f"AI Deploy failed, falling back: {traceback.format_exc()}")
            if not pt:
                logging.info("AI Deploy: falling back to fixed position for this spell")
        if not pt:
            pt = (fx + randint(-jitter, jitter), fy + randint(-jitter, jitter))
        g.tap(*pt)
        ai_prior_points.append(pt)
        time.sleep(delay)


# ---------------------------------------------------------------------------
#  HOME VILLAGE DEPLOY
# ---------------------------------------------------------------------------
def _deploy_hero(card, position, ability_after=None):
    """Select a hero card, drop it at `position`. Returns the card position
    (so its ability can be triggered later by tapping the card again)."""
    pos = select_card(card)
    if not pos:
        return None
    time.sleep(0.3)
    g.tap(position[0], position[1], jitter=5)
    if ability_after is not None:
        time.sleep(ability_after)
        g.tap(*pos)
    return pos


def _hero_ability(card):
    """Tap a deployed hero's card again to fire its ability."""
    pos = g.find(CARDS[card], conf=0.7, region=TROOP_BAR)
    if pos:
        g.tap(*pos)
        return True
    return False


def deployTroops():
    """Deploy troops with strategic positioning and slight randomness."""
    global _bar_cards
    logging.debug("Deploying troops")
    _bar_cards = None
    try:
        scan_troop_bar()
    except Exception:
        logging.warning(f"Troop bar scan failed - searching per card: {traceback.format_exc()}")
        _bar_cards = None
    if CONFIG['goblin_attack']:
        if select_card('wallbreaker'):
            time.sleep(0.4)
            deploy_at(wallbreaker_position, jitter=10, delay=0.1)
        time.sleep(0.5)
        _deploy_hero('queen', archer_queen_position, ability_after=0.3)
        _deploy_hero('king', king_position, ability_after=4)
        _deploy_hero('duke', duke_position, ability_after=4)
        if select_card('siege'):
            time.sleep(0.4)
            g.tap(cc_position[0], cc_position[1], jitter=5)
        if select_card('goblin'):
            time.sleep(0.4)
            deploy_at(goblins_positions, jitter=10, delay=0.15)
        time.sleep(10)
        finishBattleAndGoHome()
        logging.info("Goblin attack complete")
        return True

    _deploy_hero('queen', archer_queen_position, ability_after=0.3)
    _deploy_hero('king', king_position)
    time.sleep(2)
    _deploy_hero('duke', duke_position)
    time.sleep(2)
    if select_card('siege'):
        time.sleep(0.4)
        g.tap(cc_position[0], cc_position[1], jitter=5)

    # Event troop (at the Electro Dragon spot, before the dragons)
    if CONFIG['event_troops'] and select_card('event'):
        time.sleep(0.4)
        deploy_at(electro_dragon_positions, jitter=10, delay=0.1, count=max(1, CONFIG['event_troop_count']))

    # Electro Dragons
    if select_card('electro'):
        time.sleep(0.4)
        deploy_at(electro_dragon_positions, jitter=10, delay=0.1)
    else:
        logging.warning("Electro Dragon card not found - skipped")

    # Balloons
    if select_card('loon'):
        time.sleep(0.2)
        deploy_at(balloon_positions, jitter=10, delay=0.1)
    else:
        logging.warning("Balloon card not found - skipped")

    warden = _deploy_hero('warden', warden_position)
    prince = _deploy_hero('prince', prince_position)
    time.sleep(3)
    if warden:
        _hero_ability('warden')
    if prince:
        time.sleep(1)
        _hero_ability('prince')
    _deploy_hero('rc', rc_position, ability_after=0.2)
    if select_card('babydragon'):
        time.sleep(0.2)
        g.tap(baby_dragon_position[0], baby_dragon_position[1], jitter=5)

    # Rage: 2 now, 2 more 9 s later (AI-aimed when AI Deploy is on)
    time.sleep(3)
    ai_spell_drop_points = []
    if select_card('rage'):
        time.sleep(0.4)
        _deploy_spell_batch(rage_spell_positions[:2], ai_spell_drop_points)
        time.sleep(9)
        if select_card('rage'):
            time.sleep(0.3)
            _deploy_spell_batch(rage_spell_positions[2:], ai_spell_drop_points)
    else:
        logging.warning("Rage spell card not found - skipped")

    # Freeze: always the fixed positions (never AI Deploy)
    time.sleep(1)
    if select_card('freeze'):
        time.sleep(0.4)
        deploy_at(freeze_spell_positions, jitter=5, delay=0.2)
    else:
        logging.warning("Freeze spell card not found - skipped")

    # New troop (after everything else)
    if select_card('newtroop'):
        time.sleep(0.4)
        deploy_at(new_troop_positions, jitter=10, delay=0.1)

    logging.info("Troop and spell deployment complete")
    return True


def zoomOutAndCenter():
    """Zoom the village out (needs the LDPlayer window visible)."""
    return g.zoom_out()


# ---------------------------------------------------------------------------
#  BUILDER BASE  (ported to the reference frame; old 1280x720 templates are
#  scaled automatically - recapture into ui/ if any stop matching)
# ---------------------------------------------------------------------------
def zoomOutBuilderBase():
    """Zoom out the Builder Base battlefield so the fixed deploy positions
    land on the base. Needs the LDPlayer window visible (Ctrl+wheel)."""
    ok = g.zoom_out()
    time.sleep(0.3)
    return ok


def _locate_any_image(image_paths, confidence=0.8, retries=1):
    return locate_image(list(image_paths), confidence=confidence, retries=retries)


def _locate_builder_button(image_path, label, confidences=(0.8, 0.7, 0.6), retries=2):
    paths = [image_path] if isinstance(image_path, str) else list(image_path)
    for confidence in confidences:
        pos = locate_image(paths, confidence=confidence, retries=retries)
        if pos:
            logging.info(f"{label} found at {pos} (confidence={confidence})")
            return pos
    logging.error(f"{label} NOT found (tried {paths})")
    return None


def _locate_all_builder_buttons(image_path, confidence=0.75, max_results=3, min_distance=30):
    return [(x, y) for x, y, _ in g.find_all(image_path, conf=confidence, min_dist=min_distance,
                                              limit=max_results)]


def startAttackingBuilder():
    logging.debug("Starting builder base attack process")
    try:
        attack_btn = locate_image("misc/b_attack.PNG")
        if not attack_btn:
            logging.error("Builder attack button not found")
            g.save_debug("bb_no_attack_button")
            return False
        g.tap(*attack_btn)
        time.sleep(2)
        find_btn = locate_image("misc/b_find.PNG")
        if not find_btn:
            logging.error("Builder find opponent button not found")
            g.save_debug("bb_no_find_button")
            return False
        g.tap(*find_btn)
        time.sleep(2)
        for _ in range(CONFIG['battle_wait_timeout']):
            if _locate_any_image(["misc/b_battle.PNG", "misc/b_battle_1.PNG"]):
                zoomOutBuilderBase()
                time.sleep(0.5)
                return True
            time.sleep(1)
        logging.error("Builder battle screen not found")
        return False
    except Exception:
        logging.error(f"Unexpected error in startAttackingBuilder: {traceback.format_exc()}")
        return False


def _b_hero_heal_loop(stop_event):
    """Re-tap the Builder Base hero card every 17s (self-heal ability)."""
    while not stop_event.wait(17):
        try:
            pos = g.find(["heros/b_hero.PNG", "heros/b_hero_1.PNG"], conf=0.7)
            if pos:
                g.tap(*pos)
        except Exception:
            logging.warning(f"Hero heal tap failed: {traceback.format_exc()}")


def deployTroopsBuilder():
    """Giants -> hero -> witches, then up to 3 witch abilities. Returns the
    heal loop's stop Event (or None)."""
    hero_heal_stop = None
    try:
        giant_pos = _locate_builder_button("troops/b_giant.PNG", "Giant button")
        if giant_pos:
            g.tap(*giant_pos)
            time.sleep(0.5)
            deploy_at(balloon_positions, jitter=10, delay=0.1)
        hero_pos = _locate_builder_button(["heros/b_hero.PNG", "heros/b_hero_1.PNG"], "Hero button")
        if hero_pos:
            g.tap(*hero_pos)
            time.sleep(0.5)
            g.tap(b_hero_position[0], b_hero_position[1], jitter=5)
            hero_heal_stop = threading.Event()
            threading.Thread(target=_b_hero_heal_loop, args=(hero_heal_stop,),
                             daemon=True, name="BHeroHeal").start()
        witch_pos = _locate_builder_button("troops/b_witch.PNG", "Witch button")
        if witch_pos:
            g.tap(*witch_pos)
            time.sleep(0.5)
            deploy_at(balloon_positions, jitter=10, delay=0.1)

        time.sleep(randint(12, 16))
        clicked = 0
        for attempt in range(10):
            remaining = 3 - clicked
            if remaining <= 0:
                break
            positions = _locate_all_builder_buttons("troops/b_witch_power.PNG", max_results=remaining)
            if not positions:
                time.sleep(1)
                continue
            for cx, cy in positions:
                g.tap(cx, cy)
                clicked += 1
                time.sleep(0.4)
            time.sleep(1)
        logging.info(f"Witch abilities activated: {clicked}/3")
        return hero_heal_stop
    except Exception:
        logging.error(f"Unexpected error in deployTroopsBuilder: {traceback.format_exc()}")
        if hero_heal_stop:
            hero_heal_stop.set()
        return None


def finishBattleAndGoHomeBuilder(hero_heal_stop=None, timeout=300):
    redeployed = False
    end = time.time() + timeout
    try:
        while time.time() < end:
            pos = locate_image("misc/b_home.PNG", retries=1)
            if pos:
                g.tap(*pos)
                updateTimestamp('_lastInteraction')
                time.sleep(4)
                return True
            if not redeployed and locate_image("misc/b_secondbattle.PNG", retries=1):
                redeployed = True
                if hero_heal_stop:
                    hero_heal_stop.set()
                hero_heal_stop = deployTroopsBuilder()
            time.sleep(1)
        logging.error("Builder battle did not finish in time")
        return False
    finally:
        if hero_heal_stop:
            hero_heal_stop.set()


def attackBuilderBase():
    hero_heal_stop = None
    try:
        if not startAttackingBuilder():
            return False
        hero_heal_stop = deployTroopsBuilder()
        return finishBattleAndGoHomeBuilder(hero_heal_stop)
    except Exception:
        logging.error(f"Unexpected error in attackBuilderBase: {traceback.format_exc()}")
        if hero_heal_stop:
            hero_heal_stop.set()
        return False


def zoomOutBuilderVillageHome():
    return g.zoom_out()


def collectBuilderElixirCart():
    logging.info("Checking for Builder Base elixir cart")
    try:
        zoomOutBuilderVillageHome()
        cart_pos = _locate_builder_button(
            ["misc/elixir_cart.PNG", "misc/elixir_cart_1.PNG", "misc/elixir_cart_2.PNG"], "Elixir cart")
        if not cart_pos:
            return False
        g.tap(*cart_pos)
        time.sleep(1)
        g.tap_pos(locate_image("misc/collect.PNG"), "collect")
        time.sleep(1)
        g.tap_pos(locate_image("misc/elixir_cart_close.PNG"), "cart close")
        time.sleep(0.5)
        return True
    except Exception:
        logging.error(f"Unexpected error in collectBuilderElixirCart: {traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
#  ATTACK SEQUENCE
# ---------------------------------------------------------------------------
def _end_attack_after(seconds):
    """Let the attack run `seconds`, then end it and go home."""
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(2)
        _update_heartbeat()
        if _find_return_home(g.screenshot()):   # battle already over (3 stars / out of troops)
            break
    finishBattleAndGoHome()


def attack():
    """Handle full attack sequence."""
    logging.debug("Starting attack")
    if not activate_game_window():
        return False

    if CONFIG['builder_base']:
        return attackBuilderBase()

    if not startAttacking():
        g.go_home()
        return False

    if CONFIG['ranked_mode']:
        logging.info("Ranked mode - attacking without opponent check")
        deployTroops()
        if not CONFIG['goblin_attack']:
            _end_attack_after(CONFIG['ranked_battle_seconds'])
        logging.info("Ranked attack completed")
        return True

    for attempt in range(CONFIG['max_attack_attempts']):
        logging.debug(f"Attack attempt {attempt + 1}/{CONFIG['max_attack_attempts']}")
        _update_heartbeat()
        if isGoodOpponentAdvanced():
            deployTroops()
            if not CONFIG['goblin_attack']:
                _end_attack_after(CONFIG['battle_seconds'])
            logging.info("Attack completed successfully")
            return True
        if not nextOpponent():
            logging.error("Next opponent failed")
            finishBattleAndGoHome()
            return False
    logging.warning("No suitable opponent found - leaving")
    finishBattleAndGoHome()
    return False


# ---------------------------------------------------------------------------
#  MONITOR / SESSION
# ---------------------------------------------------------------------------
def _update_heartbeat():
    global _last_heartbeat
    _last_heartbeat = time.time()


def _bot_monitor(stop_event):
    """Background thread (every 5 s): handles the 'Anyone there?' reload
    popup, and if nothing has progressed for 4 minutes tries to get back to
    the home screen."""
    global _paused_until
    _update_heartbeat()
    while not stop_event.wait(5):
        try:
            img = g.screenshot()
            if g.connection_lost(img):
                now = time.time()
                if _paused_until == 0.0:
                    _paused_until = now + CONFIG['reconnect_wait_min'] * 60
                    logging.warning(f"[MONITOR] Village opened on another device - pausing "
                                    f"{CONFIG['reconnect_wait_min']} min before reloading")
                elif now >= _paused_until:
                    g.reload_after_connection_lost()
                    _paused_until = 0.0
                _update_heartbeat()
                continue
            if _paused_until and not g.connection_lost(img):
                _paused_until = 0.0
            if g.find("ui/anyone_there.png", conf=0.8, img=img) or g.find("ui/reload_game.png", conf=0.85, img=img):
                logging.warning("[MONITOR] 'Anyone there?' detected - reloading game")
                g.handle_popups(img)
                _update_heartbeat()
        except Exception:
            pass
        if _last_heartbeat > 0 and (time.time() - _last_heartbeat) > 240:
            logging.warning("[MONITOR] No progress for >4 min - returning to home screen")
            try:
                g.save_debug("monitor_stuck")
                g.go_home()
            except Exception:
                logging.error(f"[MONITOR] recovery failed: {traceback.format_exc()}")
            _update_heartbeat()


def cleanup_session():
    """Truncate the log file and delete debug/temp images."""
    root_logger = logging.getLogger()
    for handler in root_logger.handlers[:]:
        try:
            handler.close()
        except Exception:
            pass
        root_logger.removeHandler(handler)
    try:
        open(LOG_FILE, 'w').close()
    except Exception:
        pass
    logging.basicConfig(filename=LOG_FILE, level=logging.DEBUG,
                        format='%(asctime)s - %(levelname)s - %(funcName)s - %(message)s')
    deleted = 0
    for pattern in ['debug_*.png', 'ocr_*.png', 'gold_region_*.png', os.path.join('logs', '*.png')]:
        for f in glob.glob(os.path.join(g.BASE_DIR, pattern)):
            try:
                os.remove(f)
                deleted += 1
            except Exception:
                pass
    logging.info(f"Session cleanup: log cleared, {deleted} debug image(s) removed")


def run_wall_upgrades(max_walls=50):
    """Upgrade as many walls as resources/builders allow."""
    global walls_this_session
    if not WALL_UPGRADE_AVAILABLE:
        logging.warning("Wall upgrade skipped: wall.py not available")
        return
    if CONFIG['builder_base']:
        logging.info("Wall upgrade skipped in Builder Base mode")
        return
    logging.info("Wall upgrade check triggered")
    upgraded = 0
    try:
        for _ in range(max_walls):
            result = _wall.upgrade_wall()
            logging.info(f"Wall upgrade result: {result}")
            _update_heartbeat()
            if result not in _wall.UPGRADED:
                break
            upgraded += 1
            walls_this_session += 1
    except Exception:
        logging.error(f"Wall upgrade error: {traceback.format_exc()}")
    logging.info(f"Wall upgrade session complete - {upgraded} wall(s) upgraded")


def main_loop():
    logging.info("Starting Clash of Clans bot")
    while True:
        try:
            attack()
            time.sleep(5)
        except KeyboardInterrupt:
            break
        except Exception:
            logging.error(traceback.format_exc())
            time.sleep(5)


if __name__ == "__main__":
    import tkinter as tk
    from datetime import timedelta

    bot_running = False
    start_time = None
    MAX_RUNTIME = timedelta(hours=4)
    bot_thread = None

    def _toggle(key, btn, label, on_color):
        CONFIG[key] = not CONFIG[key]
        btn.config(text=f"{label}: {'ON' if CONFIG[key] else 'OFF'}",
                   bg=on_color if CONFIG[key] else "gray")
        logging.info(f"{label}: {CONFIG[key]}")

    def toggle_ranked_mode():
        _toggle('ranked_mode', ranked_btn, "Ranked", "orange")

    def toggle_wall_upgrade():
        _toggle('wall_upgrade', wall_btn, "Wall Upgrade", "green")

    def toggle_event_troops():
        _toggle('event_troops', event_troop_btn, "Event Troops", "purple")

    def toggle_builder_base():
        _toggle('builder_base', builder_base_btn, "Builder Base", "brown")

    def toggle_ai_deploy():
        _toggle('ai_deploy', ai_deploy_btn, "AI Deploy", "#0af")

    def open_settings_window():
        win = tk.Toplevel(root)
        win.title("Settings")
        win.attributes("-topmost", True)
        win.configure(bg="black")
        win.resizable(False, False)
        win.geometry(f"+{max(0, root.winfo_x() - 230)}+{root.winfo_y()}")
        win.transient(root)
        win.grab_set()
        tk.Label(win, text="Settings", fg="white", bg="black",
                 font=("Arial", 11, "bold")).pack(pady=(10, 6))

        def _row(label, default):
            row = tk.Frame(win, bg="black")
            row.pack(fill=tk.X, padx=10, pady=3)
            tk.Label(row, text=label, fg="white", bg="black",
                     font=("Arial", 9), width=18, anchor="w").pack(side=tk.LEFT)
            var = tk.StringVar(value=str(default))
            tk.Entry(row, textvariable=var, font=("Arial", 9), bg="#222", fg="white",
                     insertbackground="white", relief="flat", width=11).pack(side=tk.RIGHT)
            return var

        fields = {
            'wall_price':  _row("Wall Price", _wall.WALL_PRICE if WALL_UPGRADE_AVAILABLE else 4_000_000),
            'min_gold':    _row("Min Gold Atk", CONFIG['min_gold_to_attack']),
            'wall_every':  _row("Wall Check Every(N)", CONFIG['wall_check_every']),
            'event_count': _row("Event Troops#", CONFIG['event_troop_count']),
            'cart_every':  _row("Cart Check Every(N)", CONFIG['builder_cart_check_every']),
            'battle_secs': _row("Battle Seconds", CONFIG['battle_seconds']),
        }
        err_lbl = tk.Label(win, text="", fg="#f55", bg="black", font=("Arial", 8),
                           wraplength=230, justify="left")
        err_lbl.pack(padx=10, pady=(4, 0))

        def _int(var):
            return int(var.get().replace(",", "").replace("_", "").replace(" ", ""))

        def save_and_exit():
            errors, vals = [], {}
            for k, var in fields.items():
                try:
                    vals[k] = _int(var)
                except ValueError:
                    errors.append(k)
            if errors:
                err_lbl.config(text=f"Bad value: {', '.join(errors)}")
                return
            if WALL_UPGRADE_AVAILABLE:
                _wall.WALL_PRICE = vals['wall_price']
            CONFIG['min_gold_to_attack'] = vals['min_gold']
            CONFIG['wall_check_every'] = max(1, vals['wall_every'])
            CONFIG['event_troop_count'] = max(1, vals['event_count'])
            CONFIG['builder_cart_check_every'] = max(1, vals['cart_every'])
            CONFIG['battle_seconds'] = max(10, vals['battle_secs'])
            logging.info(f"Settings saved: {vals}")
            win.destroy()

        tk.Button(win, text="Save & Exit", command=save_and_exit, bg="#2a7", fg="white",
                  font=("Arial", 9, "bold")).pack(fill=tk.X, padx=10, pady=(8, 12))

    def start_bot():
        global bot_running, bot_thread, start_time, _monitor_stop_evt
        if not bot_running:
            bot_running = True
            start_time = datetime.now()
            status_label.config(text="Status: Running", fg="green")
            update_timer()
            _monitor_stop_evt = threading.Event()
            threading.Thread(target=_bot_monitor, args=(_monitor_stop_evt,),
                             daemon=True, name="BotMonitor").start()
            bot_thread = threading.Thread(target=main_loop_wrapper, daemon=True)
            bot_thread.start()
            logging.info("Bot started from GUI")
            root.iconify()

    def stop_bot():
        global bot_running, _monitor_stop_evt
        bot_running = False
        if _monitor_stop_evt:
            _monitor_stop_evt.set()
            _monitor_stop_evt = None
        status_label.config(text="Status: Stopped", fg="red")
        timer_label.config(text="Elapsed: 00:00:00")
        logging.info("Bot stop requested from GUI")

    def update_timer():
        if bot_running and start_time:
            elapsed = datetime.now() - start_time
            timer_label.config(text=f"Elapsed: {str(elapsed).split('.')[0]}")
            root.after(1000, update_timer)
        else:
            timer_label.config(text="Elapsed: 00:00:00")

    def restart_bot():
        stop_bot()
        time.sleep(1)
        start_bot()
        root.iconify()

    def main_loop_wrapper():
        global attack_count, walls_this_session
        cleanup_session()
        attack_count = 0
        walls_this_session = 0
        logging.info(f"Main loop wrapper started (backend={g.backend().name})")

        if CONFIG['wall_upgrade']:
            logging.info("Initial wall upgrade check at session start")
            run_wall_upgrades()
        if CONFIG['builder_base']:
            logging.info("Initial Builder Base elixir cart check at session start")
            collectBuilderElixirCart()

        session_start = datetime.now()
        while bot_running:
            try:
                if datetime.now() - session_start > MAX_RUNTIME:
                    logging.info("Max runtime of 4 hours reached. Stopping bot.")
                    root.after(0, stop_bot)
                    break
                if _paused_until:
                    time.sleep(10)
                    _update_heartbeat()
                    continue
                _update_heartbeat()
                success = attack()
                _update_heartbeat()
                if success:
                    attack_count += 1
                    logging.info(f"Successful attacks this session: {attack_count}")
                    n = CONFIG['wall_check_every']
                    if CONFIG['wall_upgrade'] and n > 0 and attack_count % n == 0:
                        run_wall_upgrades()
                        _update_heartbeat()
                    cn = CONFIG['builder_cart_check_every']
                    if CONFIG['builder_base'] and cn > 0 and attack_count % cn == 0:
                        collectBuilderElixirCart()
                        _update_heartbeat()
                time.sleep(5)
            except KeyboardInterrupt:
                break
            except Exception:
                logging.error(traceback.format_exc())
                time.sleep(30)

    root = tk.Tk()
    root.title("C")
    root.attributes("-topmost", True)
    root.geometry("150x355+1220+10")
    root.resizable(False, False)
    root.configure(bg="black")

    status_label = tk.Label(root, text="Status: Stopped", fg="red", bg="black", font=("Arial", 10, "bold"))
    status_label.pack(pady=2)
    timer_label = tk.Label(root, text="Elapsed: 00:00:00", fg="yellow", bg="black", font=("Arial", 10))
    timer_label.pack(pady=2)
    wall_count_label = tk.Label(root, text="Walls Upgraded: 0", fg="cyan", bg="black", font=("Arial", 9))
    wall_count_label.pack(pady=1)
    backend_label = tk.Label(root, text="Backend: ...", fg="#888", bg="black", font=("Arial", 8))
    backend_label.pack(pady=0)

    def _refresh_labels():
        wall_count_label.config(text=f"Walls Upgraded: {walls_this_session}")
        root.after(2000, _refresh_labels)

    def _detect_backend():
        try:
            name = g.backend().name if g.is_ready() else "NOT CONNECTED"
        except Exception:
            name = "NOT CONNECTED"
        root.after(0, lambda: backend_label.config(text=f"Backend: {name}",
                                                   fg="#6c6" if name != "NOT CONNECTED" else "#f55"))

    _refresh_labels()
    threading.Thread(target=_detect_backend, daemon=True).start()

    ranked_btn = tk.Button(root, text="Ranked: OFF", command=toggle_ranked_mode,
                           bg="gray", fg="white", font=("Arial", 9, "bold"))
    ranked_btn.pack(fill=tk.X, padx=4, pady=1)
    wall_btn = tk.Button(root, text="Wall Upgrade: OFF", command=toggle_wall_upgrade,
                         bg="gray", fg="white", font=("Arial", 9, "bold"))
    wall_btn.pack(fill=tk.X, padx=4, pady=1)
    event_troop_btn = tk.Button(root, text="Event Troops: OFF", command=toggle_event_troops,
                                bg="gray", fg="white", font=("Arial", 9, "bold"))
    event_troop_btn.pack(fill=tk.X, padx=4, pady=1)
    builder_base_btn = tk.Button(root, text="Builder Base: OFF", command=toggle_builder_base,
                                 bg="gray", fg="white", font=("Arial", 9, "bold"))
    builder_base_btn.pack(fill=tk.X, padx=4, pady=1)
    ai_deploy_btn = tk.Button(root, text="AI Deploy: OFF", command=toggle_ai_deploy,
                              bg="gray", fg="white", font=("Arial", 9, "bold"))
    ai_deploy_btn.pack(fill=tk.X, padx=4, pady=1)

    tk.Frame(root, height=1, bg="#444").pack(fill=tk.X, padx=4, pady=4)
    tk.Button(root, text="Settings", command=open_settings_window,
              bg="#333", fg="white", font=("Arial", 9, "bold")).pack(fill=tk.X, padx=4, pady=1)
    tk.Frame(root, height=1, bg="#444").pack(fill=tk.X, padx=4, pady=3)

    tk.Button(root, text="Start", command=start_bot, bg="green", fg="white").pack(fill=tk.X, padx=4, pady=1)
    tk.Button(root, text="Stop", command=stop_bot, bg="red", fg="white").pack(fill=tk.X, padx=4, pady=1)
    tk.Button(root, text="Restart", command=restart_bot, bg="blue", fg="white").pack(fill=tk.X, padx=4, pady=1)

    root.mainloop()

"""
wall.py - wall upgrades for the Oct-2026 Clash of Clans UI.

New flow (verified on the live game):
  1. Home HUD: read gold/elixir (top right) and free builders ("X/Y" above
     the Build button, bottom right).
  2. Tap Build -> the "Buildings & Heroes" panel opens on the right.
     Walls only appear in this list while at least one wall can still be
     upgraded (a fully maxed account has no "Wall" row at all).
  3. Scroll the list (swipe) until a "Wall x N" row is visible, tap it:
     the camera jumps to a wall and the bottom action bar shows
     Info | Select Row | Upgrade More | Upgrade(gold) | Upgrade(elixir) | Wall Ring.
  4. Tap the gold or elixir Upgrade button (NEVER the blue Wall Ring one)
     -> "Upgrade Wall to Level N?" dialog -> tap CONFIRM.
  5. If every builder is busy the game offers the Goblin Builder for gems
     ("Hey Chief!") - that popup is closed, never paid.

All coordinates are 1600x900 reference pixels (see game.py), so this works
on any monitor / DPI / window size.

Public API kept from the old version (used by Ranked_Copy.py):
  upgrade_wall() -> status string, WALL_PRICE, DEBUG, activate_game_window()
"""
import logging
import time
import traceback

import cv2
import numpy as np

import game as g

DEBUG = 1          # 1 = print progress to console; 0 = log file only
WALL_PRICE = 4_000_000   # minimum storage before trying (wall cost shown in-game)

# Build menu geometry (reference px)
BUILD_LIST_REGION = (1176, 58, 420, 744)      # scrollable "Buildings & Heroes" rows
BUILD_MENU_CLOSE = (1572, 28)
LIST_SWIPE_FROM = (1385, 740)
LIST_SWIPE_TO = (1385, 260)
MAX_SCROLLS = 25

# Action bar shown after a building is selected (bottom of the screen)
ACTION_BAR_REGION = (250, 540, 1100, 360)
# Upgrade-wall confirmation dialog
DIALOG_TITLE_REGION = (300, 35, 1000, 55)     # "Upgrade Wall to Level 19?"
CONFIRM_FALLBACK = (1120, 785)

UPGRADED = {"UPGRADED_WITH_GOLD", "UPGRADED_WITH_ELIXIR", "UPGRADED"}

log = logging.getLogger("wall")


def _say(msg):
    log.info(msg)
    if DEBUG:
        print(f"[WALL] {msg}")


def activate_game_window():
    """Kept for compatibility - checks the game is reachable."""
    return g.is_ready()


# ---------------------------------------------------------------------------
#  BUILD MENU
# ---------------------------------------------------------------------------
def build_menu_open(img=None):
    return g.find("ui/build_menu_header.png", conf=0.75, img=img) is not None


def open_build_menu():
    if build_menu_open():
        return True
    g.tap_pos(g.find("ui/build_button.png", conf=0.75) or g.BUILD_BUTTON)
    for _ in range(8):
        time.sleep(0.5)
        if build_menu_open():
            time.sleep(0.4)   # let the list finish sliding in
            return True
    return False


def close_build_menu():
    if build_menu_open():
        g.tap_pos(g.find("ui/build_menu_close.png", conf=0.7) or BUILD_MENU_CLOSE)
        time.sleep(0.8)


def _find_wall_row(img):
    """(x, y) of a 'Wall' row title in the Build list, or None."""
    words = g.ocr_words(BUILD_LIST_REGION, img=img, white=True, psm=11)
    for i, (t, conf, cx, cy) in enumerate(words):
        clean = "".join(ch for ch in t if ch.isalpha())
        # "Wall" (row title); reject other buildings that merely contain it
        if clean in ("wall", "walls", "vall", "wal") and conf > 30:
            # the title sits at the left of the row; the row text after it
            # is "x 184" - make sure this isn't e.g. "Wall Breaker" research
            nxt = words[i + 1][0] if i + 1 < len(words) else ""
            if nxt.startswith(("breaker", "wrecker")):
                continue
            return cx, cy
    return None


def find_and_tap_wall_row():
    """Scroll the open Build list until a Wall row is visible and tap it.
    Returns True if tapped."""
    prev = None
    for attempt in range(MAX_SCROLLS + 1):
        img = g.screenshot()
        pos = _find_wall_row(img)
        if pos:
            _say(f"Wall row found at {pos} (scroll {attempt})")
            g.tap(pos[0] + 60, pos[1] + 10)   # middle of the row
            return True
        listing = g.crop(img, BUILD_LIST_REGION)
        if prev is not None:
            diff = cv2.absdiff(cv2.cvtColor(listing, cv2.COLOR_BGR2GRAY),
                               cv2.cvtColor(prev, cv2.COLOR_BGR2GRAY))
            if float(diff.mean()) < 2.0:
                _say("Reached end of Build list - no Wall row (walls maxed?)")
                return False
        prev = listing
        g.swipe(*LIST_SWIPE_FROM, *LIST_SWIPE_TO, ms=500)
        time.sleep(0.9)
    return False


# ---------------------------------------------------------------------------
#  UPGRADE BUTTONS
# ---------------------------------------------------------------------------
def _currency_of_button(img, cx, cy, scale=1.0):
    """Look at the small cost label above an Upgrade button: gold coin ->
    'gold', pink elixir drop -> 'elixir', anything else -> None (e.g. the
    blue Wall Ring button, which must never be pressed)."""
    x0, y0 = int(cx + 40 * scale), int(cy - 78 * scale)
    patch = img[max(0, y0):y0 + 30, max(0, x0):x0 + 30]
    if patch.size == 0:
        return None
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    strong = (s > 120) & (v > 120)
    if strong.sum() < 15:
        return None
    hue = np.median(h[strong])
    if 15 <= hue <= 35:
        return "gold"
    if 135 <= hue <= 170:
        return "elixir"
    return None


def find_upgrade_buttons(img=None):
    """{'gold': (x, y), 'elixir': (x, y)} for the visible Upgrade buttons.
    The blue Wall Ring button never matches the hammer template."""
    if img is None:
        img = g.screenshot()
    found = {}
    # bar is drawn 10% larger when the Build panel is closed
    for scale in (1.0, 1.1):
        for x, y, score in g.find_all("ui/upgrade_hammer.png", conf=0.8, region=ACTION_BAR_REGION,
                                      img=img, scale=scale):
            cur = _currency_of_button(img, x, y, scale)
            if cur and cur not in found:
                found[cur] = (int(x), int(y))
        if found:
            break
    return found


def _dialog_title(img=None):
    return g.ocr_text(DIALOG_TITLE_REGION, img=img, white=True, psm=7)


# ---------------------------------------------------------------------------
#  FULL FLOW
# ---------------------------------------------------------------------------
def upgrade_wall(prefer=None):
    """Upgrade ONE wall. prefer = 'gold' | 'elixir' | None (whichever is
    higher). Returns one of:
      UPGRADED_WITH_GOLD / UPGRADED_WITH_ELIXIR / UPGRADED,
      NOT_ENOUGH_RESOURCES, NO_FREE_BUILDER, WALL_NOT_FOUND,
      UPGRADE_BUTTON_NOT_FOUND, WRONG_DIALOG, UPGRADE_CLICK_FAILED, ERROR."""
    try:
        return _upgrade_wall(prefer)
    except Exception:
        log.error(f"upgrade_wall crashed: {traceback.format_exc()}")
        g.save_debug("wall_error")
        return "ERROR"
    finally:
        try:
            g.go_home()
        except Exception:
            pass


def _upgrade_wall(prefer):
    g.go_home()
    time.sleep(0.5)
    img = g.screenshot()

    # -- 1. resources -------------------------------------------------------
    gold, elixir = g.read_home_resources(img)
    if gold == 0 and elixir == 0:          # one retry for a bad frame
        time.sleep(1)
        img = g.screenshot()
        gold, elixir = g.read_home_resources(img)
    _say(f"Gold={gold:,}  Elixir={elixir:,}  WallPrice={WALL_PRICE:,}")
    can_gold, can_elixir = gold >= WALL_PRICE, elixir >= WALL_PRICE
    if not (can_gold or can_elixir):
        return "NOT_ENOUGH_RESOURCES"

    # -- 2. builders --------------------------------------------------------
    free, total = g.read_free_builders(img)
    _say(f"Builders free: {free}/{total}")
    if free == 0:
        return "NO_FREE_BUILDER"
    # (None = unreadable: carry on - the Goblin-Builder popup check below
    #  still stops us safely if no builder is actually free)

    # -- 3. Build menu -> Wall row -----------------------------------------
    if not open_build_menu():
        _say("Build menu did not open")
        return "WALL_NOT_FOUND"
    if not find_and_tap_wall_row():
        return "WALL_NOT_FOUND"
    time.sleep(1.5)

    # -- 4. pick currency + tap Upgrade -----------------------------------
    img = g.screenshot()
    buttons = find_upgrade_buttons(img)
    _say(f"Upgrade buttons: {buttons}")
    order = []
    if prefer in ("gold", "elixir"):
        order.append(prefer)
    order += ["gold", "elixir"] if gold >= elixir else ["elixir", "gold"]
    choice = None
    for cur in order:
        if cur in buttons and ((cur == "gold" and can_gold) or (cur == "elixir" and can_elixir)):
            choice = cur
            break
    if not choice:
        g.save_debug("wall_no_upgrade_button", img)
        return "UPGRADE_BUTTON_NOT_FOUND"
    g.tap(*buttons[choice])
    time.sleep(1.5)

    # -- 5. confirm dialog -------------------------------------------------
    title = _dialog_title()
    _say(f"Dialog title: '{title}'")
    if "wall" not in title:
        g.save_debug("wall_wrong_dialog")
        return "WRONG_DIALOG"

    for attempt in range(1, 4):
        g.tap_pos(g.find("ui/confirm_button.png", conf=0.7, region=(950, 700, 400, 180)) or CONFIRM_FALLBACK)
        time.sleep(1.5)
        img = g.screenshot()
        if g.find("ui/hey_chief.png", conf=0.8, img=img):
            _say("All builders busy (Goblin Builder gem offer) - closing, no gems spent")
            g.handle_popups(img)
            return "NO_FREE_BUILDER"
        text_mid = g.ocr_text((280, 150, 1040, 320), img=img, white=False)
        if "need" in text_mid and ("more" in text_mid or "missing" in text_mid):
            _say("Not-enough-resources popup - backing out")
            return "NOT_ENOUGH_RESOURCES"
        if "upgrade" not in _dialog_title(img):
            break
        _say(f"Confirm didn't register (attempt {attempt}) - retrying")
    else:
        return "UPGRADE_CLICK_FAILED"

    # -- 6. verify spend ---------------------------------------------------
    g.go_home()
    time.sleep(0.8)
    gold2, elixir2 = g.read_home_resources()
    _say(f"After: Gold={gold2:,} Elixir={elixir2:,}")
    if gold2 and gold2 <= gold - WALL_PRICE // 2:
        return "UPGRADED_WITH_GOLD"
    if elixir2 and elixir2 <= elixir - WALL_PRICE // 2:
        return "UPGRADED_WITH_ELIXIR"
    return "UPGRADED"


def upgrade_walls(max_walls=50):
    """Upgrade walls until resources/builders run out. Returns count."""
    done = 0
    while done < max_walls:
        result = upgrade_wall()
        _say(f"Result: {result}")
        if result not in UPGRADED:
            break
        done += 1
        time.sleep(1)
    return done


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if not g.is_ready():
        raise SystemExit("Game not reachable (LDPlayer/ADB)")
    n = upgrade_walls()
    print(f"Walls upgraded this run: {n}")

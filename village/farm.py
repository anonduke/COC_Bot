"""Farming runs: loop the existing attack until a goal or a budget is reached.

Started from the dashboard (python -m village farm --run-id N). The attack
itself is Ranked_Copy.attack(), unchanged; this module only decides when to
attack again and when to stop.

Goals (params["mode"]):
  full     until the chosen storages are full (bar fill >= 98.5 %):
           params["full"] in {"gold", "elixir", "both", "any"}
  attacks  a fixed number of successful attacks (params["attacks"])
  target   until gold/elixir/dark elixir reach params["gold"/"elixir"/"dark_elixir"]
  walls    nonstop wall upgrading: farm until a storage used for walls is full,
           then upgrade as many walls as the gold/elixir pays for, several per
           Confirm (village.walls), and farm again; ends when no wall is left
           below params["wall_target"] (None = the Town Hall's maximum)
Which bases are attacked: params["loot"] (gold / elixir / dark_elixir /
gold_elixir) must be at least params["min_loot"] in the enemy's available loot.
Budgets: params["max_attacks"], params["max_minutes"] (0 = no limit), and 6
failed attacks in a row.

A stop request (dashboard Stop button) is honoured between attacks, never in
the middle of a battle. While a run is active it holds the capture lock, so
captures and dry runs wait instead of driving the game at the same time.

Ranked_Copy drives the real mouse on the LDPlayer window (pyautogui), so the
window must be visible and the PC not in use while farming.
"""
import json
import logging
import os
import sys
import time
import traceback

MODES = ("full", "attacks", "target", "walls")
DESKTOP_WAIT = 15 * 60
MAX_LOOT = 9_999_999        # more gold than any base can offer = a misread      # how long a run waits for the desktop to come back


class Abort(Exception):
    """Stop the whole run now (not counted as a failed attack)."""
FULL_CHOICES = ("gold", "elixir", "dark_elixir", "both", "all", "any")
FULL_GROUPS = {"gold": ("gold",), "elixir": ("elixir",), "dark_elixir": ("dark_elixir",),
               "both": ("gold", "elixir"), "all": ("gold", "elixir", "dark_elixir"),
               "any": ("gold", "elixir")}
LOOT_CHOICES = ("gold", "elixir", "dark_elixir", "gold_elixir")
# Minimum available loot when params["min_loot"] is empty (gold was the only
# check before: 600 000).
MIN_LOOT_DEFAULT = {"gold": 600_000, "elixir": 600_000, "dark_elixir": 5_000,
                    "gold_elixir": 1_200_000}
WALL_USE = {"both": ("gold", "elixir"), "gold": ("gold",), "elixir": ("elixir",)}
WALL_BUILDER_WAIT = 5 * 60      # no free builder: check again after this long
MAX_WALL_FAILS = 3              # wall batches in a row that went wrong
MAX_FAILS_IN_A_ROW = 6
MAX_EMULATOR_RESTARTS = 2       # per run; a hang that keeps coming back ends the run
PANEL_CLOSE_TAP = (1300, 450)   # adb coords: village area right of the attack panel
# Enemy "Available Loot" numbers on the scouting screen, relative to the
# LDPlayer window (Ranked_Copy's WINDOW_X/Y; 1196x673 game picture). Gold is
# Ranked_Copy's own gold_region; elixir/dark measured on server screenshots
# (545 081 / 917 143 / 7 164 and 571 029 / 1 124 182 / 13 787 read right).
LOOT_REGIONS = {"gold": (60, 116, 125, 34), "elixir": (60, 154, 125, 34),
                "dark_elixir": (60, 192, 125, 34)}
DEFAULTS = {"mode": "full", "full": "both", "attacks": 10, "gold": None, "elixir": None,
            "dark_elixir": None, "max_attacks": 60, "max_minutes": 120, "ranked": False,
            "event_troops": False, "walls": False, "wall_every": 5,
            "loot": "gold", "min_loot": None, "wall_target": None, "wall_use": "both"}


def validate(params):
    """Clean dashboard input into a params dict, or raise ValueError."""
    if not isinstance(params, dict):
        raise ValueError("send a JSON object")
    p = dict(DEFAULTS)
    unknown = set(params) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown option(s): {', '.join(sorted(unknown))}")
    p.update(params)
    if p["mode"] not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if p["full"] not in FULL_CHOICES:
        raise ValueError(f"full must be one of {', '.join(FULL_CHOICES)}")
    if p["loot"] not in LOOT_CHOICES:
        raise ValueError(f"loot must be one of {', '.join(LOOT_CHOICES)}")
    if p["wall_use"] not in WALL_USE:
        raise ValueError(f"wall_use must be one of {', '.join(WALL_USE)}")

    def num(key, lo, hi, optional=False):
        v = p[key]
        if v in (None, "") and optional:
            p[key] = None
            return
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError(f"{key} must be a number")
        try:
            v = int(v)
        except ValueError:
            raise ValueError(f"{key} must be a whole number") from None
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo:,} and {hi:,}")
        p[key] = v

    num("attacks", 1, 500)
    num("max_attacks", 0, 100_000)          # 0 = no limit
    num("max_minutes", 0, 31 * 24 * 60)     # 0 = no limit
    if p["max_minutes"] and p["max_minutes"] < 5:
        raise ValueError("max_minutes must be 0 (no limit) or at least 5")
    num("wall_every", 1, 50)
    num("min_loot", 0, 100_000_000, optional=True)
    num("wall_target", 1, 50, optional=True)
    for k in ("gold", "elixir", "dark_elixir"):
        num(k, 0, 100_000_000, optional=True)
    for k in ("ranked", "event_troops", "walls"):
        if not isinstance(p[k], bool):
            raise ValueError(f"{k} must be true or false")
    if p["mode"] == "target" and not any(p[k] for k in ("gold", "elixir", "dark_elixir")):
        raise ValueError("set at least one of gold, elixir or dark elixir to reach")
    if p["mode"] == "attacks" and p["max_attacks"]:
        p["max_attacks"] = max(p["max_attacks"], p["attacks"])
    if p["min_loot"] is None:
        p["min_loot"] = MIN_LOOT_DEFAULT[p["loot"]]
    if p["mode"] == "walls":
        p["walls"] = False          # the one-wall-at-a-time surplus option is replaced
    return p


def loot_kinds(p):
    """The enemy loot values the base check needs."""
    return ("gold", "elixir") if p["loot"] == "gold_elixir" else (p["loot"],)


def base_ok(p, loot):
    """(attack?, why) for the enemy's available loot {"gold": n, ...}.
    A value that could not be read (None or 0) never passes a non-zero minimum."""
    kinds = loot_kinds(p)
    value = sum(loot.get(k) or 0 for k in kinds)
    label = " + ".join(k.replace("_", " ") for k in kinds)
    ok = value >= p["min_loot"]
    return ok, f"{label} {value:,} {'>=' if ok else '<'} {p['min_loot']:,}"


def full_kinds(p):
    """Storages that count as "full" for the goal (full mode) or for starting
    a wall batch (walls mode: the resources walls are paid with)."""
    return WALL_USE[p["wall_use"]] if p["mode"] == "walls" else FULL_GROUPS[p["full"]]


def storages_full(p, state):
    """{kind: full?} for full_kinds(p); missing fills count as not full."""
    from .resources import FULL_AT
    fill = {"gold": "gold_fill", "elixir": "elixir_fill", "dark_elixir": "dark_fill"}
    return {k: (state.get(fill[k]) or 0) >= FULL_AT for k in full_kinds(p)}


def goal_reached(p, state, attacks):
    """(reached, why). `state` has gold/elixir/dark_elixir values and
    *_fill bar fractions; missing readings never count as reached."""
    if p["mode"] == "attacks":
        return attacks >= p["attacks"], f"{attacks} attacks done"
    if not state:
        return False, ""
    if p["mode"] == "walls":
        return False, ""            # ends from the wall batches (no wall left)
    if p["mode"] == "full":
        full = storages_full(p, state)
        ok = any(full.values()) if p["full"] == "any" else all(full.values())
        names = [k.replace("_", " ") for k, v in full.items() if v]
        return ok, f"storage full: {', '.join(names)}" if ok else ""
    wanted = {k: p[k] for k in ("gold", "elixir", "dark_elixir") if p[k]}
    if any(state.get(k) is None for k in wanted):
        return False, ""
    ok = all(state[k] >= v for k, v in wanted.items())
    return ok, "targets reached: " + ", ".join(f"{k} {state[k]:,}" for k in wanted) if ok else ""


def run_loop(p, attack, read_state, stop_requested, report, upgrade_walls=None,
             clock=time.time, batch_walls=None, sleep=time.sleep):
    """The farming loop, with the game behind callables so it can be tested.

    attack() -> bool, read_state() -> dict|None, stop_requested() -> bool,
    report(**progress), upgrade_walls() -> int (walls upgraded, surplus option),
    batch_walls() -> (walls upgraded, status, reason) for the walls mode, with
    status as village.walls.BatchResult (ok / done / poor / no_builder / failed).
    Returns (status, message) with status in done / stopped / failed."""
    start = clock()
    attacks = fails = in_a_row = walls = wall_fails = 0
    state = read_state()
    report(attacks=0, fails=0, walls=0, state=state, start_state=state)
    while True:
        reached, why = goal_reached(p, state, attacks)
        if reached:
            return "done", why
        if stop_requested():
            return "stopped", f"stopped from the dashboard after {attacks} attacks, {walls} walls"
        if p["max_attacks"] and attacks >= p["max_attacks"]:
            return "done", f"attack budget used ({attacks})"
        if p["max_minutes"] and clock() - start >= p["max_minutes"] * 60:
            return "done", f"time budget used ({p['max_minutes']} min)"
        if in_a_row >= MAX_FAILS_IN_A_ROW:
            return "failed", f"{in_a_row} attacks in a row failed"
        if (p["mode"] == "walls" and batch_walls and state
                and any(storages_full(p, state).values())):
            n, status, reason = batch_walls()
            walls += n or 0
            report(walls=walls, message=f"walls: {n} upgraded this time ({status}: {reason})")
            if status == "done":
                return "done", f"{walls} walls upgraded; {reason}"
            if status == "no_builder":
                # Storages are full: farming now would only waste loot.
                report(message=f"walls: waiting for a free builder ({reason})")
                end = clock() + WALL_BUILDER_WAIT
                while clock() < end and not stop_requested():
                    sleep(15)
                continue
            if status == "failed" and not n:
                wall_fails += 1
                if wall_fails >= MAX_WALL_FAILS:
                    return "failed", f"{wall_fails} wall batches in a row failed: {reason}"
            else:
                wall_fails = 0
            new = read_state()
            if new:
                state = new
        try:
            ok = bool(attack())
        except Abort as e:
            return "failed", str(e)
        except Exception as e:  # noqa: BLE001 - one bad attack must not end the run
            ok = False
            report(message=f"attack raised {type(e).__name__}: {e}")
        if ok:
            attacks, in_a_row = attacks + 1, 0
        else:
            fails, in_a_row = fails + 1, in_a_row + 1
        new = read_state()
        if new:
            state = new
        if ok and upgrade_walls and attacks % p["wall_every"] == 0:
            walls += upgrade_walls() or 0
        report(attacks=attacks, fails=fails, walls=walls, state=state,
               message=f"attack {'ok' if ok else 'failed'} ({attacks} done, {fails} failed)")


# --- wiring to the game and the store --------------------------------------------

def _state_from_screen():
    """Resources and bar fills read from an adb screenshot of the home screen."""
    from . import adb
    from .resources import bar_fill, read_resources
    try:
        img = adb.screencap()
    except adb.AdbError:
        return None
    r = read_resources(img)
    if r.gold is None and r.elixir is None:
        return None          # not on the home screen
    return {"gold": r.gold, "elixir": r.elixir, "dark_elixir": r.dark_elixir, "gems": r.gems,
            "gold_fill": bar_fill(img, "gold"), "elixir_fill": bar_fill(img, "elixir"),
            "dark_fill": bar_fill(img, "dark_elixir"), "at": int(time.time())}


def _game_data(store):
    """GameData of the game version in the latest snapshot, or None (the
    wall code then uses its built-in wall price table)."""
    try:
        from . import gamedata
        snap = store.latest()
        version = snap.game_version if snap else None
        return gamedata.GameData.load(gamedata.static_dir(version)) if version else None
    except Exception:  # noqa: BLE001
        return None


def emulator_hung(frozen):
    """True when the picture stopped changing or can't be captured at all
    (live 2026-11-20: LDPlayer froze mid-battle, adb screenshots timed out)."""
    from . import adb
    try:
        return bool(frozen())
    except adb.AdbError:
        return True


def ranked_closed(locate):
    """True on the attack panel when normal Find a Match is there but the
    ranked one isn't (season not open: the card shows "Sign Up!")."""
    return bool(locate("misc/find_match.png") and not locate("misc/findmatch_ranked.png"))


def run(run_id):
    """Entry point for `python -m village farm --run-id N`."""
    from .capture import CaptureError, capture_lock
    from .power import keep_display_on
    from .store import Store

    store = Store()
    row = store.farm_run(run_id)
    if row is None or row["status"] != "queued":
        print(f"farm run {run_id} is not queued")
        return 2
    p = {**DEFAULTS, **row["params"]}      # runs queued before newer options existed
    if p["min_loot"] is None:
        p["min_loot"] = MIN_LOOT_DEFAULT[p["loot"]]
    store.update_farm_run(run_id, status="running", started_at=int(time.time()),
                          heartbeat_at=int(time.time()), pid=os.getpid(),
                          message="starting")

    def report(**kw):
        kw["heartbeat_at"] = int(time.time())
        store.update_farm_run(run_id, **kw)

    def stop_requested():
        r = store.farm_run(run_id)
        return bool(r and r["stop_requested"])

    status, message = "failed", ""
    try:
        with capture_lock(wait=30), keep_display_on():
            repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            os.chdir(repo)                      # Ranked_Copy uses relative paths
            if repo not in sys.path:
                sys.path.insert(0, repo)
            import threading
            import Ranked_Copy as R
            # Ranked_Copy's own focus routine can't get past Windows' foreground
            # lock from a background process; use the ALT-key workaround.
            from . import emulator, winfocus
            R._force_foreground = lambda win, tries=3: winfocus.bring_to_front(win._hWnd, tries)
            def wait_for_desktop():
                problem = winfocus.desktop_problem()
                if not problem:
                    return
                end = time.time() + DESKTOP_WAIT
                while problem and time.time() < end:
                    report(message="waiting: " + problem)
                    if stop_requested():
                        raise Abort("stopped from the dashboard while waiting: " + problem)
                    time.sleep(15)
                    problem = winfocus.desktop_problem()
                if problem:
                    raise Abort(f"gave up after {DESKTOP_WAIT // 60} min: " + problem)
                report(message="desktop OK again: farming")

            if row.get("tag"):
                # Never farm on another account than the one the run is for
                # (the game may have been switched by hand).
                from . import accounts
                report(message="checking the game account")
                accounts.ensure_account(store, row["tag"],
                                        lambda m: logging.warning(f"[FARM] {m}"))
            wait_for_desktop()
            if not emulator.fit_window(lambda m: logging.warning(f"[FARM] {m}")):
                raise RuntimeError("the LDPlayer window could not be put back to the size "
                                   "the attack code needs (1196x673 game picture at 85,44)")
            # Loot digits are yellow during the cake event; the cream-only
            # reader then read 46-48 gold and skipped every base (2026-11-19).
            from . import loot
            R._loot_digit_mask = loot.digit_mask
            _recognize = R.recognize_numbers_from_region

            def recognize_and_keep(region, kind="gold"):
                """Keep each loot crop as evidence, named by what was read."""
                value = _recognize(region)
                if value > MAX_LOOT:
                    # Live 2026-11-19 one base read 62 074 196: a stray glyph
                    # joined the number. Treat as unreadable: skip the base.
                    logging.warning(f"[FARM] loot read {value} is impossible; treating as 0")
                    value = 0
                try:
                    import shutil
                    crops = os.path.join(run_dir, "loot")
                    os.makedirs(crops, exist_ok=True)
                    shutil.copy(R.gold_region_files[-1],
                                os.path.join(crops, f"{time.strftime('%H%M%S')}_{kind}_{value}.png"))
                except Exception:  # noqa: BLE001 - evidence only
                    pass
                return value
            R.recognize_numbers_from_region = recognize_and_keep

            def read_loot(kind):
                """One enemy loot value; re-read until two reads agree (the
                numbers settle for a moment after the base appears)."""
                x, y, w, h = LOOT_REGIONS[kind]
                region = (R.WINDOW_X + x, R.WINDOW_Y + y, w, h)
                value = recognize_and_keep(region, kind)
                for _ in range(4):
                    time.sleep(0.7)
                    again = recognize_and_keep(region, kind)
                    if again == value:
                        break
                    value = again
                return value

            def good_opponent():
                loot_now = {k: read_loot(k) for k in loot_kinds(p)}
                ok, why = base_ok(p, loot_now)
                logging.info(f"[FARM] base {'accepted' if ok else 'skipped'}: {why}")
                return ok
            R.isGoodOpponentAdvanced = good_opponent
            # Star Bonus / reward chest / Continue screens after a battle
            # (19.32+): handle them before the next attack can click into them.
            from . import rewards
            _finish = R.finishBattleAndGoHome

            def finish_and_clear(*a, **k):
                ok = _finish(*a, **k)
                if ok:
                    got = rewards.clear_rewards(appear_within=10,
                                                log=lambda m: logging.warning(f"[FARM] {m}"))
                    if got:
                        report(message=f"cleared reward screens: {', '.join(got)}")
                return ok
            R.finishBattleAndGoHome = finish_and_clear
            # After the last troop/spell is deployed: battle speed 1x -> 4x,
            # so the battle (and the bot's wait for it) ends sooner.
            from . import battle
            _deploy = R.deployTroops

            def deploy_and_speed_up(*a, **k):
                ok = _deploy(*a, **k)
                if ok:
                    battle.speed_up(log=lambda m: logging.warning(f"[FARM] {m}"))
                return ok
            R.deployTroops = deploy_and_speed_up
            R.CONFIG["ranked_mode"] = p["ranked"]
            R.CONFIG["event_troops"] = p["event_troops"]
            R.cleanup_session()
            # Keep this run's evidence: Ranked_Copy's log and, for every failed
            # attack, a screenshot plus the window that had the foreground.
            import pyautogui
            run_dir = os.path.join(repo, "data", "farm_runs", f"run_{run_id}")
            os.makedirs(run_dir, exist_ok=True)
            fh = logging.FileHandler(os.path.join(run_dir, "bot.log"), encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(funcName)s - %(message)s"))
            logging.getLogger().addHandler(fh)
            logging.getLogger().setLevel(logging.DEBUG)
            monitor_stop = threading.Event()
            threading.Thread(target=R._bot_monitor, args=(monitor_stop,), daemon=True).start()
            R.activate_game_window()
            report(message="farming")

            def evidence(tag):
                try:
                    import ctypes
                    u = ctypes.windll.user32
                    buf = ctypes.create_unicode_buffer(256)
                    u.GetWindowTextW(u.GetForegroundWindow(), buf, 256)
                    name = time.strftime("%H%M%S") + f"_{tag}.png"
                    pyautogui.screenshot(os.path.join(run_dir, name))
                    logging.warning(f"[FARM] {tag}: foreground window {buf.value!r}, saved {name}")
                    return buf.value
                except Exception as e:  # noqa: BLE001 - evidence must never break the run
                    logging.warning(f"[FARM] could not save evidence: {e}")
                    return "?"

            restarts = [0]

            def back_home(check_ranked=False):
                """A failed step can leave any screen open (attack panel,
                scouting, a dialog); without this every retry fails at once."""
                from . import adb, home
                log = lambda m: logging.warning(f"[FARM] {m}")
                if emulator_hung(lambda: emulator.picture_frozen(gap=8)):
                    restarts[0] += 1
                    if restarts[0] > MAX_EMULATOR_RESTARTS:
                        raise Abort(f"LDPlayer froze again after {MAX_EMULATOR_RESTARTS} restarts")
                    report(message="LDPlayer is frozen: restarting it")
                    try:
                        emulator.stop(log)
                        emulator.restart_adb(log)
                        emulator.start(log)
                        emulator.ensure_ready(log)
                    except (emulator.EmulatorError, adb.AdbError) as e:
                        raise Abort(f"could not restart LDPlayer: {e}") from e
                    R.activate_game_window()
                    return
                locate = lambda image: R.locate_image(image, retries=1)
                closed = check_ranked and p["ranked"] and ranked_closed(locate)
                if locate("misc/find_match.png"):
                    adb.tap(*PANEL_CLOSE_TAP)        # outside the attack panel
                    time.sleep(1.5)
                if closed:
                    raise Abort("Ranked Battle is not open right now (the game shows "
                                "Sign Up); turn Ranked off or wait for the season")
                rewards.clear_rewards(log=log)
                if not R.recover_to_home(max_rounds=4) and not home.ensure_home(log=log):
                    raise Abort("could not get the game back to the home screen")

            def attack():
                wait_for_desktop()
                rewards.clear_rewards(log=lambda m: logging.warning(f"[FARM] {m}"))
                # LDPlayer can re-dock its ad panel and move/resize the window
                # at any time (live 2026-11-19); refit before every attack.
                emulator.fit_window(lambda m: logging.warning(f"[FARM] {m}"))
                R._update_heartbeat()
                try:
                    ok = R.attack()
                except Exception:
                    logging.error(traceback.format_exc())
                    evidence("exception")
                    back_home()
                    raise
                R._update_heartbeat()
                if ok:
                    R.attack_count += 1
                else:
                    fg = evidence("failed")
                    report(message=f"attack failed (foreground window: {fg!r}); see {run_dir}")
                    back_home(check_ranked=True)
                return ok

            def walls():
                before = R.walls_this_session
                R.run_wall_upgrades()
                back_home()
                return R.walls_this_session - before

            def batch_walls():
                """Walls mode: spend the full storages on walls, many per Confirm."""
                from . import walls as W

                def log(m):
                    # Each line also refreshes the heartbeat: a batch of several
                    # rounds runs past the dashboard's 20-minute "dead run" limit.
                    logging.warning(f"[FARM] {m}")
                    report(**({"message": m} if m.startswith("walls: upgraded") else {}))

                report(message="storage full: upgrading walls")
                try:
                    r = W.upgrade_walls(log=log, use=WALL_USE[p["wall_use"]],
                                        target=p["wall_target"], gd=_game_data(store),
                                        shot_dir=os.path.join(run_dir, "walls"))
                except Exception as e:  # noqa: BLE001 - a bad batch must not end the run
                    logging.error(traceback.format_exc())
                    r = W.BatchResult(status="failed", reason=f"{type(e).__name__}: {e}")
                back_home()
                log(f"walls: {r.status}, {r.upgraded} upgraded, spent {r.spent}: {r.reason}")
                return r.upgraded, r.status, r.reason

            try:
                status, message = run_loop(p, attack, _state_from_screen, stop_requested,
                                           report, walls if p["walls"] else None,
                                           batch_walls=batch_walls if p["mode"] == "walls" else None)
                if status == "failed":
                    message += f"; screenshots and log in {run_dir}"
            finally:
                monitor_stop.set()
                logging.getLogger().removeHandler(fh)
                fh.close()
    except Abort as e:
        status, message = "failed", str(e)
    except CaptureError as e:
        status, message = "failed", f"could not start: {e}"
    except Exception as e:  # noqa: BLE001
        status, message = "failed", f"{type(e).__name__}: {e}"
        traceback.print_exc()
    store.update_farm_run(run_id, status=status, message=message, ended_at=int(time.time()),
                          heartbeat_at=int(time.time()))
    final = store.farm_run(run_id)
    severity = {"done": "info", "stopped": "info"}.get(status, "error")
    store.notify(severity, "farm", f"Farming {status}: {message}",
                 f"{final['attacks']} attacks, {final['fails']} failed, "
                 f"{final['walls']} walls upgraded\n" + json.dumps(final["state"] or {}))
    print(f"farm run {run_id}: {status}: {message}")
    return 0 if status in ("done", "stopped") else 1

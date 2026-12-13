"""
Auto-labeler for Clash of Clans village screenshots (VISIT mode).

On the machine with the emulator (the server):
  python -m autolabel probe                 # tap a few spots, save what the game shows
  python -m autolabel probe --x 870 --y 232
  python -m autolabel run --max-taps 60     # short test run
  python -m autolabel run                   # label the visited village on screen
  python -m autolabel run --villages 20     # one village, wait for Enter, next...
  python -m autolabel run --league --supervise    # nonstop: TH19 global leaderboard
  python -m autolabel run --league --villages 3   # just the next 3 leaderboard villages
  python -m autolabel stop                  # end a nonstop run after this village
  python -m autolabel status                # where the league run is
  python -m autolabel screen now.png [--tap X Y]   # screenshot (setup / navigation)

Anywhere (e.g. the PC, after copying dataset/raw over):
  python -m autolabel refine                # tighten the rough boxes (GrabCut)
  python -m autolabel review                # draw boxes on the screenshots to check
  python -m autolabel export [--scheme type_level] [--crops]
  python -m autolabel config > autolabel.json      # dump the settings to edit

Before a plain `run`: visit a player (the village opens fully zoomed out) and
make sure nothing is selected. `run --league` finds the villages itself, from
League -> Town Halls -> Town Hall 19 (global), rank 1, 2, 3, ... and goes on
from where it stopped (dataset/league_state.json). See autolabel/runner.py for
how it copes with the bot, popups, crashes and hangs.
"""
import argparse
import logging
import os
import sys
import time
from collections import Counter

import cv2

from . import core, dataset

log = logging.getLogger("autolabel")


def _setup_logging(out):
    os.makedirs(out, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(os.path.join(out, "autolabel.log"))):
        h.setFormatter(fmt)
        root.addHandler(h)


def _device(args):
    from .device import open_device
    return open_device(args.device)


def cmd_probe(args, cfg):
    from .session import Labeler
    dev = _device(args)
    d = os.path.join(args.out, "probe")
    os.makedirs(d, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    with dev.hold():
        lab = Labeler(dev, cfg, args.out)
        clean = lab.clean = dev.screenshot()
        outline = core.base_outline(clean)
        lab.spots = core.deselect_spots(outline, cfg)
        pts = core.tap_points(clean, cfg, outline) if outline is not None else []
        plan = clean.copy()
        if outline is not None:
            cv2.polylines(plan, [outline], True, (0, 0, 255), 2)
        for x, y in pts:
            cv2.circle(plan, (x, y), 3, (255, 255, 0), -1)
        for x, y in lab.spots:
            cv2.circle(plan, (x, y), 9, (0, 255, 255), 2)
        cv2.imwrite(os.path.join(d, f"{ts}_plan.png"), plan)
        cv2.imwrite(os.path.join(d, f"{ts}_before.png"), clean)
        print(f"base found: {outline is not None}   spots to tap: {len(pts)}   "
              f"deselect spots: {lab.spots}")
        if args.x is not None:
            points = [(args.x, args.y)]
        else:
            points = pts[len(pts) // (args.count + 1)::max(1, len(pts) // (args.count + 1))][:args.count]
        ok = 0
        for i, (x, y) in enumerate(points):
            t = time.time()
            lab._tap(x, y, "probe")
            time.sleep(cfg.tap_settle)
            img = dev.screenshot()
            text, parsed = core.read_label(img, cfg)
            tag = core.find_tag(img, clean, (x, y), cfg)
            vis = img.copy()
            cv2.drawMarker(vis, (x, y), (0, 0, 255), cv2.MARKER_CROSS, 20, 2)
            if tag:
                cv2.rectangle(vis, tag[:2], (tag[0] + tag[2], tag[1] + tag[3]), (0, 255, 0), 2)
            cv2.imwrite(os.path.join(d, f"{ts}_{i}.png"), vis)
            print(f"[{i}] tap ({x},{y})  {time.time() - t:.1f}s  label={parsed}  tag={tag}  "
                  f"scene_changed={core.scene_changed(clean, img, cfg)}  ocr={text!r}")
            ok += bool(parsed and tag)
        if points:
            lab.deselect()
    print(f"\n{ok}/{len(points)} taps gave a name + level + tag.  Images: {d}")


def cmd_run(args, cfg):
    from .session import Labeler, Aborted
    if args.max_taps:
        cfg.max_taps = args.max_taps
    if args.league:
        return cmd_league(args, cfg)
    dev = _device(args)
    for v in range(args.villages):
        t0 = time.time()
        with dev.hold():
            try:
                rec = Labeler(dev, cfg, args.out).label_village(note=args.note)
            except Aborted as e:
                log.error(f"village skipped: {e}")
                rec = None
        if rec:
            names = Counter(f"{o['name']} L{o['level']}" for o in rec["objects"])
            boxed = sum(1 for o in rec["objects"] if o["bbox"])
            print(f"\n== {rec['image']}: {len(rec['objects'])} objects ({boxed} boxed) from "
                  f"{len(rec['hits'])} hits, {rec['taps']} taps, {time.time() - t0:.0f}s, "
                  f"status={rec['status']}")
            for k, n in sorted(names.items()):
                print(f"   {n:3d} x {k}")
        if v < args.villages - 1:
            if input("\nVisit the next village (nothing selected), then press Enter - "
                     "q to quit: ").strip().lower() == "q":
                break


def cmd_league(args, cfg):
    from . import runner
    if args.supervise:
        child = [a for a in sys.argv[1:] if a != "--supervise"]
        log.info(f"supervising: python -m autolabel {' '.join(child)}")
        sys.exit(runner.supervise(child))
    dog = runner.Watchdog(limit=args.watchdog).start()
    try:
        with runner.instance_lock(args.out):
            dev = _device(args)
            code = runner.LeagueRunner(dev, cfg, args.out, max_villages=args.villages if
                                       args.villages_given else 0, beat=dog.beat).run()
    except runner.AlreadyRunning as e:
        log.error(str(e))
        code = runner.EXIT_FATAL
    finally:
        dog.stop()
    sys.exit(code)


def cmd_stop(args, cfg):
    from .runner import request_stop
    request_stop(args.out)
    print(f"asked the labeler to stop after the village it is on ({args.out}\\STOP)")


def cmd_status(args, cfg):
    import json
    path = os.path.join(args.out, "league_state.json")
    running = _locked(os.path.join(args.out, "autolabel.lock"))
    if not os.path.exists(path):
        print("running: first village in progress" if running else "no league run yet")
        return
    with open(path, encoding="utf-8") as f:
        st = json.load(f)
    players = st["players"]
    print(f"TH{st['th']} pass {st['pass']}, next rank {st['next_rank']}, "
          f"{len(players)} villages labeled in all")
    for p in players[-10:]:
        print(f"  {p['when']}  rank {p['rank']:4d}  {p['status']:12s}  {p['name']}")
    bad = {k: v for k, v in st.get("failures", {}).items()}
    if bad:
        print(f"  failures this pass (rank: count): {bad}")
    print("running" if running else "not running")


def _locked(path):
    from .runner import instance_lock, AlreadyRunning
    try:
        with instance_lock(os.path.dirname(path) or "."):
            return False
    except AlreadyRunning:
        return True


def cmd_screen(args, cfg):
    dev = _device(args)
    with dev.hold():
        if args.tap:
            dev.tap(*args.tap)
            time.sleep(args.wait)
        img = dev.screenshot()
    cv2.imwrite(args.path, img)
    print(f"saved {args.path} {img.shape[1]}x{img.shape[0]}")


def cmd_export(args, cfg):
    info = dataset.export_yolo(args.out, scheme=args.scheme, val=args.val,
                               include_flagged=args.include_flagged)
    print(f"YOLO dataset: {info['images']} images, {info['classes']} classes -> {info['path']}")
    for k, n in sorted(info["counts"].items(), key=lambda kv: -kv[1]):
        print(f"   {n:5d}  {k}")
    if args.crops:
        n = dataset.export_crops(args.out, include_flagged=args.include_flagged)
        print(f"{n} crops -> {os.path.join(args.out, 'crops')}")


def cmd_refine(args, cfg):
    from .refine import refine_dataset
    n_rec, n_obj = refine_dataset(args.out, force=args.force)
    print(f"refined {n_obj} boxes in {n_rec} screenshots (others keep their rough box, "
          f"flagged rough_box)")


def cmd_review(args, cfg):
    root, n, odd = dataset.render_review(args.out)
    recs = dataset.load_records(args.out)
    flagged = sum(1 for r in recs for o in r["objects"] if o["flags"])
    print(f"{n} screenshots drawn -> {root}")
    print("green = several taps hit it, yellow = one tap, red = flagged or odd size")
    print(f"{flagged} flagged objects, {odd} with an unusual box size")


def main():
    p = argparse.ArgumentParser(prog="python -m autolabel", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="dataset", help="output folder (default: dataset)")
    p.add_argument("--config", default="autolabel.json", help="settings file (optional)")
    p.add_argument("--device", default="auto", choices=["auto", "village", "game"],
                   help="village = server bot's adb layer, game = this repo's game.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("probe", help="tap a few spots and save what the game shows")
    pr.add_argument("--x", type=int)
    pr.add_argument("--y", type=int)
    pr.add_argument("--count", type=int, default=5)
    r = sub.add_parser("run", help="label the visited village(s)")
    r.add_argument("--villages", type=int, default=None,
                   help="how many villages (default: 1; with --league: no limit)")
    r.add_argument("--max-taps", type=int, default=0)
    r.add_argument("--note", default="")
    r.add_argument("--league", action="store_true",
                   help="find villages on the TH19 global leaderboard, nonstop")
    r.add_argument("--supervise", action="store_true",
                   help="with --league: restart the labeler after a crash or a hang")
    r.add_argument("--watchdog", type=int, default=900,
                   help="with --league: exit if nothing happens for this many seconds")
    sc = sub.add_parser("screen", help="save a screenshot (optionally tap first)")
    sc.add_argument("path")
    sc.add_argument("--tap", type=int, nargs=2, metavar=("X", "Y"))
    sc.add_argument("--wait", type=float, default=2.0)
    e = sub.add_parser("export", help="build a YOLO dataset from dataset/raw")
    e.add_argument("--scheme", default="type", choices=["type", "type_level"])
    e.add_argument("--val", type=float, default=0.15)
    e.add_argument("--crops", action="store_true", help="also write per-object crops (level classifier)")
    e.add_argument("--include-flagged", action="store_true")
    rf = sub.add_parser("refine", help="tighten the rough boxes (GrabCut; run on the PC)")
    rf.add_argument("--force", action="store_true", help="redo screenshots already refined")
    sub.add_parser("review", help="draw the labels on the screenshots")
    sub.add_parser("stop", help="end a running --league run after its current village")
    sub.add_parser("status", help="progress of the --league run")
    sub.add_parser("config", help="print the default settings as JSON")
    args = p.parse_args()
    if args.cmd == "run":
        args.villages_given = args.villages is not None
        if args.villages is None:
            args.villages = 1

    cfg = core.Config.load(args.config)
    if args.cmd == "config":
        print(core.Config().to_json())
        return
    if args.cmd in ("probe", "run"):
        _setup_logging(args.out)
    {"probe": cmd_probe, "run": cmd_run, "export": cmd_export, "review": cmd_review,
     "screen": cmd_screen, "refine": cmd_refine, "stop": cmd_stop,
     "status": cmd_status}[args.cmd](args, cfg)


if __name__ == "__main__":
    main()

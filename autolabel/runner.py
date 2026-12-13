"""
autolabel.runner - label Town Hall 19 villages from the global leaderboard,
one after another, for as long as it is left running.

Safety nets, from small to large:
  * every village: hold the bot's capture lock (if the bot is busy, wait and
    try again later, never fight it); stop if the bot was resumed
  * something unexpected on screen: our own way home, then the bot's
    recovery (RELOAD GAME, popups, Clash restart)
  * a rank that fails twice in a pass is skipped, so one odd village can't
    stall the run; too many failures in a row stop the run with a notice on
    the dashboard and the game left on its home screen
  * one labeler at a time (a lock file in the output folder)
  * a watchdog ends the process if nothing happens for 15 minutes (a hung
    adb); `run --supervise` restarts the process after a crash or a hang
  * `python -m autolabel stop` (or a STOP file in the output folder) ends
    the run cleanly between villages; progress lives in league_state.json,
    so a restart carries on from the same rank
"""
import contextlib
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter

from .navigate import LeagueState, Navigator, NavError

log = logging.getLogger("autolabel")

EXIT_DONE = 0          # stopped on request / limit reached: don't restart
EXIT_FATAL = 2         # needs a person (another labeler running, recovery failed...)
EXIT_HUNG = 3          # the watchdog fired: restart


class AlreadyRunning(Exception):
    pass


@contextlib.contextmanager
def instance_lock(out_dir):
    """Only one labeler per output folder. An OS lock: gone if we die."""
    os.makedirs(out_dir, exist_ok=True)
    f = open(os.path.join(out_dir, "autolabel.lock"), "a+")
    try:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AlreadyRunning(f"another labeler is already running on {out_dir}") from None
        yield
    finally:
        f.close()                     # also releases the lock


class Watchdog(logging.Handler):
    """Ends the process if nothing was logged (no progress) for `limit`
    seconds. The labeler logs every 25 taps and the navigator every step."""

    def __init__(self, limit=900, on_fire=None):
        super().__init__(logging.DEBUG)
        self.limit, self.last = limit, time.time()
        self.on_fire = on_fire or (lambda: os._exit(EXIT_HUNG))
        self._stop = threading.Event()

    def emit(self, record):
        self.last = time.time()

    def beat(self):
        self.last = time.time()

    def start(self):
        def watch():
            while not self._stop.wait(10):
                if time.time() - self.last > self.limit:
                    logging.getLogger("autolabel").critical(
                        f"no progress for {self.limit}s - assuming adb hung, exiting")
                    logging.shutdown()
                    self.on_fire()
                    return
        logging.getLogger().addHandler(self)
        threading.Thread(target=watch, daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        logging.getLogger().removeHandler(self)


def stop_file(out_dir):
    return os.path.join(out_dir, "STOP")


def request_stop(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    with open(stop_file(out_dir), "w") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S"))


class LeagueRunner:
    def __init__(self, dev, cfg, out_dir, max_villages=0, max_failures=6, skip_after=2,
                 busy_wait=600, min_free_gb=2.0, sleep=time.sleep, labeler=None,
                 beat=lambda: None, idle_after_empty_pass=3600, clock=time.time):
        self.dev, self.cfg, self.out = dev, cfg, out_dir
        self.max_villages, self.max_failures, self.skip_after = max_villages, max_failures, skip_after
        self.busy_wait, self.min_free_gb, self.sleep = busy_wait, min_free_gb, sleep
        self.clock = clock
        self.nav = Navigator(dev, out_dir, sleep=sleep, clock=clock)
        self.state = LeagueState(os.path.join(out_dir, "league_state.json"))
        if labeler is None:
            from .session import Labeler
            labeler = lambda: Labeler(dev, cfg, out_dir, sleep=sleep)    # noqa: E731
        self.new_labeler = labeler
        self.beat, self.idle_after_empty_pass = beat, idle_after_empty_pass
        self.done = 0

    # -- reasons to stop -------------------------------------------------------
    def _why_stop(self):
        if os.path.exists(stop_file(self.out)):
            return "stop requested"
        if self.max_villages and self.done >= self.max_villages:
            return f"{self.done} villages labeled (--villages limit)"
        if shutil.disk_usage(os.path.abspath(self.out)).free < self.min_free_gb * 2**30:
            return f"less than {self.min_free_gb} GB free on disk"
        if self.dev.bot_paused() is False:
            return "the village bot was resumed - leaving the game to it"
        return None

    # -- one village -------------------------------------------------------------
    def _one(self):
        """Visit and label the next rank. Returns a short result string."""
        from .device import LockBusy
        rank = self.state.next_rank
        try:
            with self.dev.hold(wait=self.busy_wait):
                v = self.nav.visit_rank(rank, self.state)
                if v.status == "end":
                    p = self.state.data["pass"]
                    new = sum(1 for x in self.state.data["players"] if x["pass"] == p)
                    log.info(f"pass {p} done: the list ends before rank {rank}; {new} labeled")
                    self.state.new_pass()
                    self.nav.go_home()
                    return "pass done" if new else "empty pass"
                if v.status in ("known", "no_visit"):
                    log.info(f"rank {rank} ({v.name!r}): {v.status} - skipped")
                    self.state.advance()
                    self.nav.go_home()
                    return v.status
                rec = self.new_labeler().label_village(
                    note=f"league TH19 global rank {rank}: {v.name}")
                self.state.labeled(rank, v.name, v.key, rec["image"], rec["status"])
                names = Counter(o["name"] for o in rec["objects"])
                log.info(f"rank {rank} ({v.name!r}): {len(rec['objects'])} objects, "
                         f"{rec['taps']} taps, {rec['seconds']:.0f}s, {rec['status']}; "
                         f"top: {dict(names.most_common(4))}")
                self.done += 1
                self.nav.go_home()
                return "labeled"
        except LockBusy:
            log.info("the bot is using the game - waiting")
            return "busy"

    def run(self):
        """Label villages until told to stop. Returns an EXIT_* code."""
        from .session import Aborted
        if os.path.exists(stop_file(self.out)):
            os.remove(stop_file(self.out))
            log.info("removed an old STOP file")
        failures = 0
        log.info(f"league run: TH19, pass {self.state.data['pass']}, from rank {self.state.next_rank}")
        try:
            while True:
                why = self._why_stop()
                if why:
                    log.info(f"stopping: {why}")
                    return EXIT_DONE
                try:
                    self.beat()
                    result = self._one()
                    if result == "busy":
                        self._idle(60)
                        continue
                    if result == "empty pass":       # nobody new on the list: don't spin
                        log.info(f"nothing new on the leaderboard - next look in "
                                 f"{self.idle_after_empty_pass // 60} min")
                        self._idle(self.idle_after_empty_pass)
                    failures = 0
                except (NavError, Aborted, Exception) as e:
                    failures += 1
                    rank = self.state.next_rank
                    n = self.state.failed(rank)
                    log.exception(f"rank {rank} failed ({n}x this pass, {failures} in a row): {e}")
                    if n >= self.skip_after:
                        log.warning(f"skipping rank {rank} after {n} failures")
                        self.state.advance()
                    if failures >= self.max_failures:
                        self.dev.notify("error", "Auto-labeling stopped",
                                        f"{failures} failures in a row, last: {e}")
                        return EXIT_FATAL
                    self._idle(min(30 * failures, 300))
                    if not self._recover():
                        self.dev.notify("error", "Auto-labeling stopped",
                                        "couldn't get the game back to its home screen")
                        return EXIT_FATAL
        finally:
            self._leave_home()

    def _idle(self, seconds):
        """Wait, but wake for a STOP file, and keep the watchdog fed."""
        end = self.clock() + seconds
        while self.clock() < end and not os.path.exists(stop_file(self.out)):
            self.beat()
            self.sleep(min(30.0, max(0.05, end - self.clock())))

    def _recover(self):
        from .device import LockBusy
        try:
            with self.dev.hold(wait=self.busy_wait):
                self.nav.recover()
            return True
        except LockBusy:
            return True                     # the bot has the game: it'll get it home
        except Exception as e:
            log.error(f"recovery failed: {e}")
            return False

    def _leave_home(self):
        """Hand the game back on its home screen, whatever happened."""
        from .device import LockBusy
        try:
            with self.dev.hold(wait=30):
                self.nav.go_home()
        except (LockBusy, NavError) as e:
            log.warning(f"couldn't leave the game at home: {e}")
        except Exception as e:
            log.warning(f"couldn't leave the game at home: {e}")


def supervise(child_args, max_restarts_per_hour=4, sleep=time.sleep, spawn=None):
    """Run `python -m autolabel <child_args>` and restart it after a crash
    or a hang. Stops when the child exits 0 (done / stop requested) or 2
    (needs a person), or when it keeps dying."""
    spawn = spawn or (lambda: subprocess.call([sys.executable, "-m", "autolabel"] + child_args))
    starts = []
    while True:
        now = time.time()
        starts = [t for t in starts if now - t < 3600] + [now]
        code = spawn()
        if code in (EXIT_DONE, EXIT_FATAL):
            log.info(f"labeler exited with {code}: not restarting")
            return code
        if len(starts) > max_restarts_per_hour:
            log.error(f"labeler died {len(starts)} times within an hour (last exit {code}) - giving up")
            return EXIT_FATAL
        log.warning(f"labeler exited with {code} - restarting in 60 s")
        sleep(60)

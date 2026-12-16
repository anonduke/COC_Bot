import unittest

from village import farm


def P(**kw):
    return farm.validate(kw)


class ValidateTest(unittest.TestCase):
    def test_defaults(self):
        p = P()
        self.assertEqual((p["mode"], p["full"], p["max_attacks"]), ("full", "both", 60))

    def test_rejects_bad_input(self):
        for bad in ({"mode": "nuke"}, {"full": "gems"}, {"attacks": 0}, {"max_minutes": 1},
                    {"ranked": "yes"}, {"gold": -5}, {"mode": "target"}, {"bogus": 1},
                    {"attacks": True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                farm.validate(bad)

    def test_attack_mode_raises_budget(self):
        self.assertEqual(P(mode="attacks", attacks=80, max_attacks=10)["max_attacks"], 80)

    def test_target_mode(self):
        p = P(mode="target", gold="15000000", elixir="")
        self.assertEqual((p["gold"], p["elixir"]), (15_000_000, None))


class GoalTest(unittest.TestCase):
    def test_full(self):
        both = P(full="both")
        self.assertFalse(farm.goal_reached(both, {"gold_fill": 1.0, "elixir_fill": 0.5}, 3)[0])
        self.assertTrue(farm.goal_reached(both, {"gold_fill": 0.99, "elixir_fill": 0.99}, 3)[0])
        self.assertTrue(farm.goal_reached(P(full="any"), {"gold_fill": 1.0, "elixir_fill": 0.1}, 3)[0])
        self.assertTrue(farm.goal_reached(P(full="gold"), {"gold_fill": 1.0, "elixir_fill": 0.1}, 3)[0])
        self.assertFalse(farm.goal_reached(P(full="elixir"), {"gold_fill": 1.0}, 3)[0])

    def test_unknown_state_never_reaches(self):
        self.assertFalse(farm.goal_reached(P(), None, 50)[0])
        self.assertFalse(farm.goal_reached(P(mode="target", gold=5), {"gold": None}, 50)[0])

    def test_target(self):
        p = P(mode="target", gold=10, elixir=20)
        self.assertFalse(farm.goal_reached(p, {"gold": 11, "elixir": 19}, 1)[0])
        self.assertTrue(farm.goal_reached(p, {"gold": 11, "elixir": 20}, 1)[0])


class LoopTest(unittest.TestCase):
    def run_loop(self, p, results, states=None, stop_after=None, walls=None, minutes_per=1):
        results = list(results)
        states = list(states) if states else None
        t = [0.0]
        calls = {"attacks": 0}
        reports = []

        def attack():
            calls["attacks"] += 1
            t[0] += minutes_per * 60
            r = results.pop(0) if results else True
            if isinstance(r, Exception):
                raise r
            return r

        def read_state():
            return states.pop(0) if states else {"gold_fill": 0.5, "elixir_fill": 0.5}

        def stop():
            return stop_after is not None and calls["attacks"] >= stop_after

        out = farm.run_loop(p, attack, read_state, stop, lambda **kw: reports.append(kw),
                            walls, clock=lambda: t[0])
        return out, calls["attacks"], reports

    def test_attack_count(self):
        (status, msg), n, _ = self.run_loop(P(mode="attacks", attacks=3), [True, False, True, True])
        self.assertEqual((status, n), ("done", 4))

    def test_until_full(self):
        states = [{"gold_fill": 0.5, "elixir_fill": 0.5}, {"gold_fill": 0.9, "elixir_fill": 0.9},
                  {"gold_fill": 1.0, "elixir_fill": 0.99}]
        (status, msg), n, _ = self.run_loop(P(full="both"), [True, True], states)
        self.assertEqual((status, n), ("done", 2))
        self.assertIn("storage full", msg)

    def test_stop_between_attacks(self):
        (status, _), n, _ = self.run_loop(P(), [True] * 10, stop_after=2)
        self.assertEqual((status, n), ("stopped", 2))

    def test_budgets(self):
        (status, msg), n, _ = self.run_loop(P(max_attacks=4), [True] * 10)
        self.assertEqual((status, n), ("done", 4))
        (status, msg), n, _ = self.run_loop(P(max_minutes=10), [True] * 50, minutes_per=3)
        self.assertEqual((status, n), ("done", 4))
        self.assertIn("time budget", msg)

    def test_failures_in_a_row_end_the_run(self):
        (status, _), n, _ = self.run_loop(P(), [False] * 10)
        self.assertEqual((status, n), ("failed", farm.MAX_FAILS_IN_A_ROW))

    def test_exceptions_count_as_failures(self):
        (status, _), n, reports = self.run_loop(P(mode="attacks", attacks=2),
                                                [RuntimeError("boom"), True, True])
        self.assertEqual((status, n), ("done", 3))
        self.assertTrue(any("boom" in r.get("message", "") for r in reports))

    def test_abort_ends_the_run_without_counting_a_failure(self):
        (status, msg), n, reports = self.run_loop(P(mode="attacks", attacks=5),
                                                  [True, farm.Abort("desktop gone")])
        self.assertEqual((status, msg, n), ("failed", "desktop gone", 2))
        self.assertEqual(reports[-1]["fails"], 0)

    def test_walls_every_n_attacks(self):
        done = []
        (status, _), n, reports = self.run_loop(P(mode="attacks", attacks=4, walls=True, wall_every=2),
                                                [True] * 4, walls=lambda: done.append(1) or 3)
        self.assertEqual(len(done), 2)
        self.assertEqual(reports[-1]["walls"], 6)


class LootChoiceTest(unittest.TestCase):
    def test_defaults_per_loot(self):
        self.assertEqual((P()["loot"], P()["min_loot"]), ("gold", 600_000))
        self.assertEqual(P(loot="dark_elixir")["min_loot"], farm.MIN_LOOT_DEFAULT["dark_elixir"])
        self.assertEqual(P(loot="dark_elixir", min_loot="8000")["min_loot"], 8000)
        for bad in ({"loot": "gems"}, {"min_loot": -1}, {"full": "gems"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                farm.validate(bad)

    def test_base_check(self):
        de = P(loot="dark_elixir", min_loot=5000)
        self.assertEqual(farm.loot_kinds(de), ("dark_elixir",))
        self.assertTrue(farm.base_ok(de, {"dark_elixir": 7164})[0])
        self.assertFalse(farm.base_ok(de, {"dark_elixir": 4999, "gold": 9_000_000})[0])
        self.assertFalse(farm.base_ok(de, {"dark_elixir": None})[0])
        both = P(loot="gold_elixir", min_loot=1_000_000)
        self.assertEqual(farm.loot_kinds(both), ("gold", "elixir"))
        self.assertTrue(farm.base_ok(both, {"gold": 545_081, "elixir": 917_143})[0])
        self.assertFalse(farm.base_ok(both, {"gold": 545_081, "elixir": None})[0])

    def test_dark_elixir_full(self):
        p = P(full="dark_elixir")
        self.assertTrue(farm.goal_reached(p, {"dark_fill": 0.99, "gold_fill": 0.1}, 1)[0])
        self.assertFalse(farm.goal_reached(p, {"dark_fill": 0.5, "gold_fill": 1.0}, 1)[0])
        p = P(full="all")
        self.assertFalse(farm.goal_reached(p, {"gold_fill": 1, "elixir_fill": 1, "dark_fill": 0.9}, 1)[0])
        self.assertTrue(farm.goal_reached(p, {"gold_fill": 1, "elixir_fill": 1, "dark_fill": 1}, 1)[0])


class EnemyLootReadTest(unittest.TestCase):
    """Scouting screens from the server (LDPlayer window crops, window origin
    at 0,0) read at farm.LOOT_REGIONS."""

    def test_all_three_values(self):
        import os
        import sys
        import cv2
        from village import loot
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sys.path.insert(0, repo)
        import Ranked_Copy as R
        for name, want in (("scout_run_130.png", (545_081, 917_143, 7_164)),
                           ("scout_run_145.png", (571_029, 1_124_182, 13_787))):
            im = cv2.imread(os.path.join(repo, "tests", "fixtures", name))
            got = []
            for kind in ("gold", "elixir", "dark_elixir"):
                x, y, w, h = farm.LOOT_REGIONS[kind]
                got.append(int(R._ocr_loot_mask(*loot.digit_mask(im[y:y + h, x:x + w]))))
            self.assertEqual(tuple(got), want, name)


class WallModeTest(unittest.TestCase):
    FULL = {"gold_fill": 0.99, "elixir_fill": 0.99}
    HALF = {"gold_fill": 0.5, "elixir_fill": 0.5}

    def run_walls(self, p, states, batches, attacks=None):
        states, batches = list(states), list(batches)
        t = [0.0]
        calls = {"attacks": 0, "batches": 0, "slept": 0}

        def attack():
            calls["attacks"] += 1
            t[0] += 60
            return True

        def batch():
            calls["batches"] += 1
            return batches.pop(0)

        def sleep(s):
            calls["slept"] += s
            t[0] += s

        out = farm.run_loop(p, attack, lambda: states.pop(0) if states else self.HALF,
                            lambda: False, lambda **kw: None, None, clock=lambda: t[0],
                            batch_walls=batch, sleep=sleep)
        return out, calls

    def test_farms_until_full_then_upgrades_then_farms_again(self):
        p = P(mode="walls", max_attacks=0, max_minutes=0)
        states = [self.HALF, self.HALF, self.FULL, self.HALF, self.FULL, self.HALF]
        (status, msg), calls = self.run_walls(
            p, states, [(7, "poor", "spent"), (3, "done", "all walls are at level 18 or higher")])
        self.assertEqual(status, "done")
        self.assertIn("10 walls upgraded", msg)
        self.assertEqual((calls["attacks"], calls["batches"]), (3, 2))

    def test_no_builder_waits_instead_of_farming(self):
        p = P(mode="walls", max_attacks=0, max_minutes=0)
        (status, _), calls = self.run_walls(
            p, [self.FULL, self.FULL], [(0, "no_builder", "0/6"), (4, "done", "maxed")])
        self.assertEqual((status, calls["attacks"], calls["slept"]), ("done", 0, farm.WALL_BUILDER_WAIT))

    def test_repeated_batch_failures_end_the_run(self):
        p = P(mode="walls", max_attacks=0, max_minutes=0)
        (status, msg), _ = self.run_walls(p, [self.FULL] * 10, [(0, "failed", "no button")] * 5)
        self.assertEqual(status, "failed")
        self.assertIn("wall batches in a row failed", msg)

    def test_only_the_resources_used_for_walls_trigger(self):
        p = P(mode="walls", wall_use="gold", max_attacks=2)
        (status, msg), calls = self.run_walls(p, [{"gold_fill": 0.2, "elixir_fill": 1.0}] * 5, [])
        self.assertEqual((status, calls["batches"]), ("done", 0))
        self.assertIn("attack budget", msg)

    def test_no_limit_budgets(self):
        p = P(max_attacks=0, max_minutes=0, mode="attacks", attacks=120)
        self.assertEqual((p["max_attacks"], p["max_minutes"]), (0, 0))
        with self.assertRaises(ValueError):
            P(max_minutes=3)


class RankedClosedTest(unittest.TestCase):
    def test_only_when_normal_match_shows_without_the_ranked_one(self):
        seen = lambda *names: (lambda image: image in names)
        self.assertTrue(farm.ranked_closed(seen("misc/find_match.png")))
        self.assertFalse(farm.ranked_closed(seen("misc/find_match.png", "misc/findmatch_ranked.png")))
        self.assertFalse(farm.ranked_closed(seen()))          # not on the attack panel


class EmulatorHungTest(unittest.TestCase):
    def test_frozen_picture_or_failed_capture_is_a_hang(self):
        from village import adb

        def fails():
            raise adb.AdbError("timed out")
        self.assertTrue(farm.emulator_hung(lambda: True))
        self.assertTrue(farm.emulator_hung(fails))
        self.assertFalse(farm.emulator_hung(lambda: False))


if __name__ == "__main__":
    unittest.main()

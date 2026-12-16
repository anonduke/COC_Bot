import os
import shutil
import unittest

import cv2

from village import walls as W
from village.walls import WallRow

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
HAS_TESSERACT = bool(shutil.which("tesseract")) or os.path.exists(
    r"C:\Program Files\Tesseract-OCR\tesseract.exe")


def img(name):
    return cv2.imread(os.path.join(FIX, name))


class ParseTest(unittest.TestCase):
    def test_wall_rows(self):
        for text, want in (("Wall x 73", 73), ("Wall x 14 a", 14), ("Wallx73 00", 73),
                           ("Wall", 1), ("Wal", 1), ("Walls x 5", 5), ("Wall x", 1),
                           ("Wall Breaker", None), ("Wizard Tower x 2", None),
                           ("Gold Mine x 7", None), ("", None)):
            with self.subTest(text=text):
                self.assertEqual(W.parse_wall_row(text), want)

    def test_dialog_text(self):
        self.assertEqual(W.parse_walls_text("Do you really want to upgrade the selected\n"
                                            "Walls For 1OOOO000 Gold?\n"), (10_000_000, "gold"))
        self.assertEqual(W.parse_walls_text("the selected Walls for 25 000 000 Elixir?"),
                         (25_000_000, "elixir"))
        self.assertIsNone(W.parse_walls_text("Upgrade Wall to Level 17?"))

    def test_cost_levels_without_game_data(self):
        m = W.cost_to_level_map(None)
        self.assertEqual((m[5_000_000], m[10_000_000]), (17, 20))


class PlanTest(unittest.TestCase):
    ROWS = [WallRow(0, 60, 146, 10_000_000, 20), WallRow(70, 130, 17, 6_000_000, 18),
            WallRow(140, 200, 8, 5_000_000, 17)]

    def test_cheapest_level_first_and_as_many_as_affordable(self):
        b = W.plan(self.ROWS, {"gold": 12_373_299, "elixir": 21_434_811})
        self.assertEqual((b.row.to_level, b.resource, b.walls), (17, "gold", 2))

    def test_capped_by_the_number_of_walls_at_that_level(self):
        b = W.plan(self.ROWS, {"gold": 0, "elixir": 90_000_000})
        self.assertEqual((b.row.to_level, b.resource, b.walls), (17, "elixir", 8))

    def test_next_level_when_cheapest_is_unaffordable_in_one_resource(self):
        rows = [WallRow(0, 60, 3, 6_000_000, 18)]
        b = W.plan(rows, {"gold": 5_000_000, "elixir": 13_000_000})
        self.assertEqual((b.resource, b.walls), ("elixir", 2))

    def test_target_level(self):
        self.assertIsNone(W.plan(self.ROWS, {"gold": 99_000_000}, target=16))
        b = W.plan(self.ROWS, {"gold": 99_000_000}, use=("gold",), target=18)
        self.assertEqual(b.row.to_level, 17)
        self.assertTrue(W.all_above_target(self.ROWS, 16))
        self.assertFalse(W.all_above_target(self.ROWS, 17))
        self.assertFalse(W.all_above_target(self.ROWS, None))

    def test_only_the_chosen_resource_and_keep(self):
        self.assertIsNone(W.plan(self.ROWS, {"gold": 99_000_000, "elixir": 0}, use=("elixir",)))
        b = W.plan(self.ROWS, {"gold": 20_000_000}, use=("gold",), keep={"gold": 9_000_000})
        self.assertEqual(b.walls, 2)

    def test_poor(self):
        self.assertIsNone(W.plan(self.ROWS, {"gold": 4_999_999, "elixir": 1}))


class ScreenTest(unittest.TestCase):
    """Screens from the live game (19.32, 2026-12-15, 1600x900 adb)."""

    def test_single_wall_bar(self):
        im = img("walls_single.png")
        self.assertEqual(W.find_more_button(im), (757, 672))
        self.assertIsNone(W.find_add_button(im))
        b = W.upgrade_buttons(im)
        self.assertEqual(set(b), {"gold", "elixir"})
        self.assertLess(b["gold"][0], b["elixir"][0])
        self.assertEqual(W.button_price(im, b["gold"]), 5_000_000)

    def test_add_wall_bar_shows_the_total(self):
        im = img("walls_multi.png")
        self.assertIsNone(W.find_more_button(im))
        self.assertEqual(W.find_add_button(im), (584, 673))
        b = W.upgrade_buttons(im)
        self.assertGreater(b["gold"][0], b["elixir"][0])      # gold moved to the top row
        self.assertEqual(W.button_price(im, b["gold"]), 5_000_000)
        self.assertEqual(W.button_price(im, b["elixir"]), 5_000_000)

    def test_dialog_only_on_its_screen(self):
        self.assertTrue(W.walls_dialog_open(img("walls_dialog.png")))
        self.assertFalse(W.walls_dialog_open(img("walls_multi.png")))

    def test_panel_row_costs(self):
        from village import upgrader as U
        im = img("panel_walls.png")
        costs = [W.read_row_cost(im, t, b) for t, b in U.detect_rows(im)]
        self.assertEqual(costs[4:8], [10_000_000, 8_000_000, 6_000_000, 5_000_000])

    def test_unaffordable_prices_in_red(self):
        # Live frame right after a batch spent the loot: every price is red.
        # These used to read as nothing, and the run ended as "walls maxed".
        from village import upgrader as U
        im = img("panel_walls_red.png")
        costs = [W.read_row_cost(im, t, b) for t, b in U.detect_rows(im)]
        self.assertEqual(costs[-3:], [10_000_000, 8_000_000, 6_000_000])

    @unittest.skipUnless(HAS_TESSERACT, "needs Tesseract")
    def test_red_wall_rows_are_kept(self):
        rows = W.wall_rows(img("panel_walls_red.png"), W.cost_to_level_map(None))
        self.assertEqual([(r.count, r.cost, r.to_level) for r in rows],
                         [(146, 10_000_000, 20), (14, 8_000_000, 19), (11, 6_000_000, 18)])
        self.assertIsNone(W.plan(rows, {"gold": 900_000, "elixir": 200_000}))

    def test_unpriced_row_never_counts_as_done_or_planned(self):
        rows = [WallRow(0, 60, 5, 0, None), WallRow(70, 130, 9, 10_000_000, 20)]
        self.assertFalse(W.all_above_target(rows, 19))
        self.assertEqual(W.plan(rows, {"gold": 30_000_000}, use=("gold",)).row.cost, 10_000_000)

    @unittest.skipUnless(HAS_TESSERACT, "needs Tesseract")
    def test_panel_wall_rows(self):
        rows = W.wall_rows(img("panel_walls.png"), W.cost_to_level_map(None))
        self.assertEqual([(r.count, r.to_level) for r in rows], [(73, 20), (14, 19), (1, 18), (4, 17)])

    @unittest.skipUnless(HAS_TESSERACT, "needs Tesseract")
    def test_confirm_checks(self):
        im = img("walls_dialog.png")
        ok = W.Batch(WallRow(0, 60, 8, 5_000_000, 17), "gold", 2)
        self.assertEqual(W.confirm_problems(im, ok), [])
        for bad in (W.Batch(ok.row, "gold", 3), W.Batch(ok.row, "elixir", 2)):
            with self.subTest(bad=bad):
                self.assertTrue(W.confirm_problems(im, bad))
        self.assertTrue(W.confirm_problems(img("walls_multi.png"), ok))

    @unittest.skipUnless(HAS_TESSERACT, "needs Tesseract")
    def test_dialog_amount_read_as_digits(self):
        # Live (run 152): the plain read gave "GO00000", so every batch was
        # cancelled and no wall got upgraded.
        im = img("walls_dialog_6m.png")
        self.assertEqual(W.read_walls_dialog(im), (6_000_000, "gold"))
        self.assertEqual(W.confirm_problems(im, W.Batch(WallRow(0, 60, 11, 6_000_000, 18), "gold", 1)), [])

    def test_row_count_eleven(self):
        # Tesseract reads this font's "Wall x 11" as "Wall x 1".
        self.assertEqual(W.read_row_count(img("panel_walls_red.png"), 729), 11)
        self.assertEqual(W.read_row_count(img("panel_walls_red.png"), 587), 146)
        self.assertEqual(W.read_row_count(img("panel_walls.png"), 627), 4)


if __name__ == "__main__":
    unittest.main()

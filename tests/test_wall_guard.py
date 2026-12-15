import unittest
from unittest import mock

import wall


class WallGuardTest(unittest.TestCase):
    def confirm_clicks(self, title):
        with mock.patch.object(wall, "_ocr_region_text", return_value=title), \
                mock.patch.object(wall, "_need_more_currency_popup_open", return_value=False), \
                mock.patch.object(wall, "_builders_busy_popup_open", return_value=False), \
                mock.patch.object(wall.time, "sleep"), \
                mock.patch.object(wall.pyautogui, "click") as click:
            result = wall.click_upgrade_button(20_000_000, 20_000_000, max_attempts=2)
        return result, click.call_count

    def test_confirm_is_never_pressed_on_another_building(self):
        self.assertEqual(self.confirm_clicks("upgrade hero hunter to level 30?"), ("WRONG_DIALOG", 0))

    def test_confirm_is_pressed_on_a_wall_dialog(self):
        result, clicks = self.confirm_clicks("upgrade wall to level 19?")
        self.assertEqual((result, clicks), ("UPGRADE_CLICK_FAILED", 2))    # title never closed


if __name__ == "__main__":
    unittest.main()

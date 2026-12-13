"""
Offline tests for the auto-labeler. A simulated village behaves like the real
game in visit mode (checked Dec 2026): a tap on a building's base selects it,
"Name (Level N)" appears above an Info button, a small tag floats above the
building, nothing is highlighted, and snow falls everywhere.

    python -m pytest tests/test_autolabel.py -q
"""
import glob
import os
import sys

import cv2
import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from autolabel import core, dataset                     # noqa: E402
from autolabel.session import Labeler                   # noqa: E402

CREAM, BLACK = (190, 245, 255), (0, 0, 0)
INFO = cv2.imread(os.path.join(ROOT, "autolabel", "assets", "info_icon.png"))   # from the live game


def _outlined(img, s, org, scale, thick, color=CREAM, center=False):
    font = cv2.FONT_HERSHEY_DUPLEX
    if center:
        (w, _), _ = cv2.getTextSize(s, font, scale, thick)
        org = (int(org[0] - w / 2), org[1])
    cv2.putText(img, s, org, font, scale, BLACK, thick + (5 if scale > 0.8 else 3), cv2.LINE_AA)
    cv2.putText(img, s, org, font, scale, color, thick, cv2.LINE_AA)


class FakeVillage:
    def __init__(self, seed=1):
        self.rnd = np.random.default_rng(seed)
        img = np.zeros((900, 1600, 3), np.uint8)
        img[:] = (25, 40, 25)                                        # dark scenery
        diamond = np.array([[800, 30], [1440, 450], [800, 880], [160, 450]], np.int32)
        cv2.fillPoly(img, [diamond], (60, 170, 70))                  # lit grass
        img = np.clip(img.astype(int) + self.rnd.integers(-6, 7, img.shape), 0, 255).astype(np.uint8)
        # (name, level, sprite box, colour) - the lower 40% of a sprite is its base
        self.objs = [
            ("Cannon", 7, (420, 330, 64, 60), (40, 40, 40)),
            ("Inferno Tower", 9, (640, 260, 50, 80), (30, 60, 200)),
            ("Town Hall", 17, (760, 380, 120, 110), (140, 90, 170)),
            ("Archer Tower", 12, (1020, 300, 64, 80), (60, 110, 170)),
            ("Gold Mine", 14, (520, 520, 64, 56), (20, 200, 230)),
            ("Air Defense", 10, (760, 700, 64, 70), (90, 90, 160)),       # under the Info button
            ("Firecracker Tower", 1, (1130, 470, 60, 70), (50, 50, 120)),
            ("Bush", None, (330, 440, 40, 30), (30, 70, 90)),
            ("Boat", None, (1000, 580, 80, 50), (120, 80, 50)),          # opens a menu
        ]
        for i in range(6):
            self.objs.append(("Wall", 13, (900 + 22 * i, 220, 22, 22), (150, 150, 150)))
        for name, lvl, (x, y, w, h), col in self.objs:
            cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), col, -1)
            cv2.rectangle(img, (x + w // 4, y + h // 5), (x + w // 2, y + h // 3), (210, 210, 210), -1)
        self.base = img
        self.selected = None
        self.menu = False
        self.violations = []

    def _base_of(self, i):
        x, y, w, h = self.objs[i][2]
        gh = h if self.objs[i][0] == "Wall" else int(h * 0.4)
        return x, y + h - gh, w, gh

    def tap(self, x, y):
        if self.menu:
            self.violations.append(("tap_while_menu", x, y))
            return
        if self.selected is not None and core.in_rect(x, y, (720, 695, 160, 160)):
            self.menu = True          # tapped Info
            self.violations.append(("tapped_info", x, y))
            return
        hit = None
        for i in range(len(self.objs)):
            if core.in_rect(x, y, self._base_of(i)):
                hit = i
        if hit is not None and self.objs[hit][0] == "Boat":
            self.menu, self.selected = True, None
            return
        self.selected = hit

    def screenshot(self):
        img = self.base.copy()
        for _ in range(120):                                       # snow
            x, y = self.rnd.integers(0, 1600), self.rnd.integers(0, 900)
            cv2.circle(img, (int(x), int(y)), 2, (250, 250, 250), -1)
        if self.menu:
            img[:] = (90, 60, 40)
            _outlined(img, "Travel?", (500, 400), 1.5, 3)
            return img
        if self.selected is not None:
            name, lvl, (x, y, w, h), _ = self.objs[self.selected]
            _outlined(img, name, (x + w // 2, y - 16), 0.42, 1, (255, 255, 255), center=True)
            if lvl:
                _outlined(img, f"Level {lvl}", (x + w // 2, y - 3), 0.38, 1, (60, 230, 200), center=True)
            # like the real game, the big label and Info button are drawn over the tag
            _outlined(img, f"{name} (Level {lvl})" if lvl else name, (800, 685), 1.1, 2, center=True)
            cv2.rectangle(img, (720, 695), (880, 855), (200, 190, 170), -1)
            img[735:735 + INFO.shape[0], 776:776 + INFO.shape[1]] = INFO
        return img

    def close_dialog(self, img):
        if self.menu:
            self.menu, self.selected = False, None
            return True
        return False


def _cfg():
    cfg = core.Config()
    cfg.tap_settle = 0
    cfg.grid_dx, cfg.grid_dy = 22, 12          # the fake buildings are small
    return cfg


# ---------------------------------------------------------------------------
def test_parse_label():
    assert core.parse_label("Inferno Tower (Level 9)") == ("Inferno Tower", 9)
    assert core.parse_label("junk\nTown Hall (Leve1 1S)\nInfo") == ("Town Hall", 15)
    assert core.parse_label("Elixir Storage (Leve!i 19)") == ("Elixir Storage", 19)
    assert core.parse_label("Wall [Level 13]") == ("Wall", 13)
    assert core.parse_label("Bush\nRemove") is None
    assert core.parse_label("") is None


def test_normalize_name():
    assert core.normalize_name("Infemo Towr") == ("inferno_tower", True)
    assert core.normalize_name("e Cannon") == ("cannon", True)
    assert core.normalize_name("Multi Gear Tower") == ("multi_gear_tower", True)
    assert core.normalize_name("Builder's Hut") == ("builders_hut", True)
    assert core.normalize_name("Shiny New Defense") == ("shiny_new_defense", False)
    assert core.normalize_name("Super Wizard Tower") == ("super_wizard_tower", True)


def test_chat_panel_close_found():
    from autolabel.device import find_chat_close
    img = np.zeros((900, 1600, 3), np.uint8)
    tpl = cv2.imread(os.path.join(ROOT, "autolabel", "assets", "chat_close.png"))
    img[355:355 + tpl.shape[0], 625:625 + tpl.shape[1]] = tpl
    assert find_chat_close(img) is not None
    assert find_chat_close(np.zeros((900, 1600, 3), np.uint8)) is None


@pytest.mark.parametrize("path", sorted(glob.glob(os.path.join(ROOT, "tests", "fixtures", "label_*.png"))))
def test_real_label_lines(path):
    """Label lines cut from the live game (Dec 2026 UI)."""
    *name, level = os.path.basename(path)[6:-4].split("_")
    img = np.zeros((900, 1600, 3), np.uint8)
    cfg = core.Config()
    crop = cv2.imread(path)                              # cut ending at y=710, x 250..1350
    img[710 - crop.shape[0]:710, 250:1350] = crop
    text, lab = core.read_label(img, cfg)
    assert lab, text
    assert core.normalize_name(lab[0])[0] == "_".join(name) and lab[1] == int(level), text


def test_full_village(tmp_path):
    v = FakeVillage()
    lab = Labeler(v, _cfg(), str(tmp_path), sleep=lambda s: None)
    rec = lab.label_village()

    assert v.violations == []
    assert rec["status"] == "complete", rec["status"]
    assert rec["blocked_taps"], "the boat's menu should have been seen and closed"
    assert any("bush" in h["text"].lower() for h in rec["other_hits"])

    objs = rec["objects"]
    truth = [o for o in v.objs if o[1] is not None]
    assert len(objs) == len(truth), sorted((o["name"], o["level"], o["tag"]) for o in objs)
    for name, lvl, box, _ in truth:
        cls = core.normalize_name(name)[0]
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        mine = [o for o in objs if o["name"] == cls and o["level"] == lvl and o["bbox"]
                and core.in_rect(cx, cy, o["bbox"])]
        assert mine, f"{name} L{lvl} not boxed: {[o for o in objs if o['name'] == cls]}"
        assert max(core.iou(o["bbox"], box) for o in mine) > 0.3
    assert all(not o["flags"] for o in objs), [o for o in objs if o["flags"]]

    info = dataset.export_yolo(str(tmp_path), scheme="type", val=0)
    assert info["counts"]["wall"] == 6 and info["classes"] == 8
    rows = [r.split() for r in (tmp_path / "yolo" / "labels" / "train" /
                                (rec["image"][:-4] + ".txt")).read_text().splitlines()]
    assert len(rows) == len(truth) and all(len(r) == 5 for r in rows)
    assert all(0 <= float(t) <= 1 for r in rows for t in r[1:])
    assert "inferno_tower_L9" in dataset.export_yolo(str(tmp_path), scheme="type_level", val=0)["counts"]
    assert dataset.export_crops(str(tmp_path)) == len(truth)
    root, n, _ = dataset.render_review(str(tmp_path))
    assert n == 1 and os.listdir(root)

"""
autolabel.session - label the village on screen (VISIT mode).

  1. clean screenshot (nothing selected) -> the training image
  2. tap a lattice of spots over the base; after each tap read
     "Name (Level N)" and find the name tag the game floats above the
     selected building
  3. taps that selected the same building (same name, level and tag spot)
     become one object; its box spans from the tag down to the lowest
     tapped spot (`refine` on the PC tightens it later)

Safety (the account is real): in visit mode the only button that appears
on selection is Info, and spots under it / under the label line are only
tapped after a verified deselect. If a tap opens anything (screen changes
a lot), its X is tapped; if that fails, the run stops.
"""
import logging
import os
import time
import uuid

import cv2

from . import core
from .dataset import save_record

log = logging.getLogger("autolabel")


class Aborted(Exception):
    pass


class Labeler:
    def __init__(self, dev, cfg, out_dir, sleep=time.sleep):
        self.dev = dev
        self.cfg = cfg
        self.out = out_dir
        self.sleep = sleep
        self.taps = []            # every tap made (for tests / audit)

    def _tap(self, x, y, why):
        if not core.tap_allowed(x, y, self.cfg):
            raise AssertionError(f"refusing tap in a HUD zone: ({x},{y}) {why}")
        self.taps.append((x, y, why))
        self.dev.tap(x, y)

    def _covered_by_ui(self, x, y):
        return core.in_rect(x, y, self.cfg.info_button) or core.in_rect(x, y, self.cfg.label_region)

    def _label(self, img):
        """read_label, skipped when nothing is selected and reused when the
        label line looks the same as last time (OCR is ~1 s on a weak PC)."""
        cfg = self.cfg
        if not core.info_visible(img, cfg):
            return "", None
        band = core._region(img, cfg.label_region)
        last = getattr(self, "_last_label", None)
        if last is not None and core.mean_change(last[0], band, (0, 0, band.shape[1], band.shape[0])) < 6:
            return last[1]
        res = core.read_label(img, cfg)
        self._last_label = (band.copy(), res)
        return res

    def deselect(self):
        for x, y in self.spots:
            self._tap(x, y, "deselect")
            self.sleep(self.cfg.tap_settle)
            img = self.dev.screenshot()
            if not core.info_visible(img, self.cfg) and not core.scene_changed(self.clean, img, self.cfg):
                return img
        raise Aborted("could not deselect (no scenery spot cleared the selection)")

    def recover(self):
        """A tap opened something (Info, a profile...): close it."""
        for _ in range(2):
            img = self.dev.screenshot()
            if not core.scene_changed(self.clean, img, self.cfg):
                return
            if not self.dev.close_dialog(img):
                break
            self.sleep(1.5)
        img = self.dev.screenshot()
        if core.scene_changed(self.clean, img, self.cfg):
            raise Aborted("screen no longer shows the village and no X button was found")

    def label_village(self, note=""):
        cfg = self.cfg
        self.clean = self.dev.screenshot()
        outline = core.base_outline(self.clean)
        if outline is None:
            os.makedirs(self.out, exist_ok=True)
            path = os.path.join(self.out, f"no_base_{time.strftime('%Y%m%d_%H%M%S')}.png")
            cv2.imwrite(path, self.clean)
            raise Aborted(f"no village base found - is a visited village on screen? ({path})")
        self.spots = core.deselect_spots(outline, cfg)
        if core.info_visible(self.clean, cfg):
            log.info("something is selected at start - deselecting")
            self.clean = self.deselect()
        clean = self.clean
        image_id = time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]

        pts = core.tap_points(clean, cfg, outline)
        pts = [p for p in pts if not self._covered_by_ui(*p)] + [p for p in pts if self._covered_by_ui(*p)]
        log.info(f"{len(pts)} spots to tap")
        hits, others, blocked = [], [], []
        selected = False
        status = "complete"
        t0 = time.time()
        try:
            for n, (x, y) in enumerate(pts):
                if n >= cfg.max_taps:
                    status = "max_taps"
                    break
                if any(abs(x - bx) <= cfg.block_radius and abs(y - by) <= cfg.block_radius
                       for bx, by in blocked):
                    continue
                if selected and self._covered_by_ui(x, y):
                    self.deselect()
                    selected = False
                self._tap(x, y, "probe")
                self.sleep(cfg.tap_settle)
                img = self.dev.screenshot()
                if core.scene_changed(clean, img, cfg):
                    log.warning(f"tap ({x},{y}) opened something - closing it")
                    blocked.append([x, y])
                    self.recover()
                    selected = False
                    continue
                text, lab = self._label(img)
                tag = core.find_tag(img, clean, (x, y), cfg)
                if not lab and tag:
                    text2, lab = core.read_tag(img, tag)
                    text = f"{text} | tag: {text2}"
                if not lab:
                    selected = core.info_visible(img, cfg)
                    if selected:          # obstacle / decoration: a name, no level
                        others.append({"tap": [x, y], "text": text[:120]})
                    continue
                selected = True
                name, known = core.normalize_name(lab[0])
                flags = [] if known else ["unknown_name"]
                hits.append({"tap": [x, y], "name": name, "level": lab[1], "raw": lab[0],
                             "tag": list(tag) if tag else None, "flags": flags})
                if n % 25 == 0:
                    log.info(f"  {n}/{len(pts)} taps, {len(hits)} hits, {time.time() - t0:.0f}s")
            if selected:
                self.deselect()
        except Aborted as e:
            log.error(f"aborted: {e}")
            status = f"aborted: {e}"

        objects = core.group_hits(hits)
        for o in objects:
            o["bbox"] = core.rough_box(o, cfg)
            if not o["tag"]:
                o["flags"].append("no_tag")
        record = {"image": f"{image_id}.png", "width": clean.shape[1], "height": clean.shape[0],
                  "mode": "visit", "note": note, "status": status, "taps": len(self.taps),
                  "seconds": round(time.time() - t0), "box": "rough",
                  "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "objects": objects, "hits": hits, "other_hits": others, "blocked_taps": blocked}
        save_record(self.out, clean, record)
        return record

"""
autolabel.core - pure image / text helpers (no device access).

Built around what the real game shows in VISIT mode (checked on the live
game, Dec 2026):
  * tapping a building's BASE selects it (selection is by ground tile, so a
    tap on a tall sprite can select whatever stands behind it)
  * the game then shows "Name (Level N)" in big cream text with a black
    outline just above an Info button, bottom centre
  * and a small name tag floats right above the selected building
  * the selected building itself is NOT visibly highlighted, and the
    village is full of animation (snow, flames, troops), so "what changed"
    can't box a building - the tag + the tapped spots do instead

All coordinates are in the bot's 1600x900 reference frame.
"""
import difflib
import json
import os
import re
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

from .names import KNOWN_NAMES, slug


@dataclass
class Config:
    # HUD of the visit screen - never tapped (x, y, w, h)
    no_tap_zones: list = field(default_factory=lambda: [
        (0, 0, 300, 190),        # player name + league badge
        (1400, 0, 200, 190),     # Copy layout
        (0, 360, 215, 180),      # clan chat (its touch area is wider than the button)
        (0, 700, 200, 200)])     # Return Home
    # Shown while something is selected: the label line and the Info button.
    # (taller than the text: supercharged buildings push the label ~20 px up)
    label_region: tuple = (250, 585, 1100, 125)
    info_button: tuple = (700, 690, 200, 175)
    # Tap lattice over the base
    grid_dx: int = 56
    grid_dy: int = 24
    skip_grass: float = 0.9           # skip a spot whose surroundings are this much plain grass
    # Timing (seconds)
    tap_settle: float = 0.3
    # A dialog / another screen opened (normal animation noise is ~8)
    scene_change_mean: float = 25.0
    block_radius: int = 50            # after a tap opened something, skip spots this close to it
    # Tag search window around a tap (dx either side, dy above)
    tag_dx: int = 220
    tag_dy: int = 260
    max_taps: int = 900

    @classmethod
    def load(cls, path=None):
        cfg = cls()
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for k, v in json.load(f).items():
                    if not hasattr(cfg, k):
                        raise ValueError(f"unknown setting '{k}' in {path}")
                    setattr(cfg, k, tuple(v) if isinstance(getattr(cfg, k), tuple) else v)
        return cfg

    def to_json(self):
        return json.dumps(asdict(self), indent=2)


# ---------------------------------------------------------------------------
#  GEOMETRY
# ---------------------------------------------------------------------------
def in_rect(x, y, r):
    return r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]


def tap_allowed(x, y, cfg):
    return 0 <= x < 1600 and 0 <= y < 900 and not any(in_rect(x, y, z) for z in cfg.no_tap_zones)


def iou(a, b):
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0, min(ax2, bx2) - max(a[0], b[0]))
    ih = max(0, min(ay2, by2) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union else 0.0


def _region(img, r):
    x, y, w, h = [int(v) for v in r]
    return img[max(0, y):y + h, max(0, x):x + w]


def mean_change(a, b, region=(0, 0, 1600, 900)):
    ga = cv2.cvtColor(_region(a, region), cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(_region(b, region), cv2.COLOR_BGR2GRAY)
    return float(cv2.absdiff(ga, gb).mean())


def scene_changed(clean, img, cfg):
    """A dialog opened, the camera moved or the game left the village."""
    return mean_change(clean, img, (200, 110, 1200, 500)) > cfg.scene_change_mean


# ---------------------------------------------------------------------------
#  WHERE TO TAP
# ---------------------------------------------------------------------------
def grass_mask(img):
    """Lit village grass (the scenery forest around the base is darker)."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    return (((h >= 30) & (h <= 90) & (s >= 60) & (v >= 90)) * 255).astype(np.uint8)


def lawn_mask(img, min_samples=2000):
    """This village's own lawn: the colour of smooth green pixels near the
    middle of the screen, then every pixel close to it. Unlike grass_mask it
    leaves out bright scenery forests (their green is darker, more saturated
    and speckled). Falls back to grass_mask if too little lawn shows."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    h, s, v = cv2.split(hsv)
    mean = cv2.blur(v, (5, 5))
    sd = np.sqrt(np.maximum(cv2.blur(v * v, (5, 5)) - mean * mean, 0))
    green = (h >= 30) & (h <= 90) & (s >= 50) & (v >= 60)
    H, W = v.shape
    sample = np.zeros_like(green)
    sample[H * 2 // 9:H * 7 // 9, W // 4:W * 3 // 4] = True
    sample &= green & (sd < 5)
    if sample.sum() < min_samples:
        return grass_mask(img)
    h0, s0, v0 = (float(np.median(c[sample])) for c in (h, s, v))
    near = green & (np.abs(h - h0) < 8) & (np.abs(s - s0) < 22) & (np.abs(v - v0) < 22)
    return (near * 255).astype(np.uint8)


def default_outline(cx=800, cy=450, half_w=720, half_h=540):
    """A generous diamond over where any village sits on a fresh visit (the
    camera always starts centred at the same zoom). Used when the base can't
    be found from its lawn: sceneries with stone, lava or sand ground."""
    return np.array([[[cx, cy - half_h]], [[cx + half_w, cy]], [[cx, cy + half_h]],
                     [[cx - half_w, cy]]], np.int32)


def base_outline(img, density=0.1, pad=25, min_area=380_000, fallback=True):
    """The village base: from its lawn (base_lawn_outline) when that finds a
    plausibly big base, else default_outline() (or None if not fallback)."""
    out = base_lawn_outline(img, density, pad)
    if out is not None and cv2.contourArea(out) >= min_area:
        return out
    return default_outline() if fallback else out


def base_lawn_outline(img, density=0.1, pad=25):
    """Convex outline (contour) of the village base, or None: lawn pixels,
    minus thin speckles (local lawn density below `density`), closed over the
    buildings, largest blob, convex hull grown by `pad` px so buildings on the
    edge stay inside."""
    g = lawn_mask(img)
    d = cv2.blur(g.astype(np.float32) / 255.0, (25, 25))
    g = ((d >= density) * 255).astype(np.uint8)
    g = cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((41, 41), np.uint8))
    g = cv2.morphologyEx(g, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(g, 8)
    if n < 2:
        return None
    i = 1 + int(np.argmax(st[1:, 4]))
    if st[i][4] < 150_000:
        return None
    cnts, _ = cv2.findContours((lab == i).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    hull = cv2.convexHull(max(cnts, key=cv2.contourArea))
    if pad:
        m = cv2.moments(hull)
        if m["m00"]:
            c = np.array([m["m10"] / m["m00"], m["m01"] / m["m00"]])
            pts = hull.reshape(-1, 2).astype(np.float64)
            r = np.linalg.norm(pts - c, axis=1, keepdims=True)
            pts = c + (pts - c) * (1 + pad / np.maximum(r, 1))
            hull = np.round(pts).astype(np.int32).reshape(-1, 1, 2)
    return hull


def tap_points(img, cfg, outline=None):
    """Staggered lattice over the base, minus HUD and plain-grass spots."""
    if outline is None:
        outline = base_outline(img)
    if outline is None:
        return []
    grass = cv2.blur(grass_mask(img), (cfg.grid_dx // 2, cfg.grid_dy)) / 255.0
    pts = []
    for row, y in enumerate(range(cfg.grid_dy // 2, 900, cfg.grid_dy)):
        xs = list(range((row % 2) * cfg.grid_dx // 2, 1600, cfg.grid_dx))
        if row % 2:
            xs.reverse()              # serpentine: short hops
        for x in xs:
            if (tap_allowed(x, y, cfg) and cv2.pointPolygonTest(outline, (x, y), False) > 0
                    and grass[y, x] < cfg.skip_grass):
                pts.append((x, y))
    return pts


def deselect_spots(outline, cfg):
    """Scenery spots well outside the base (tapping there selects nothing)."""
    cands = [(1560, 560), (1560, 800), (1320, 880), (300, 880), (240, 300), (1250, 40)]
    out = []
    for x, y in cands:
        if tap_allowed(x, y, cfg) and (outline is None or
                                       cv2.pointPolygonTest(outline, (x, y), True) < -40):
            out.append((x, y))
    return out


# ---------------------------------------------------------------------------
#  OUTLINED GAME TEXT
# ---------------------------------------------------------------------------
def outlined_text_mask(part, hmin, hmax, ring_dark=0.5, yellow=False):
    """Glyphs of CoC text: bright fill with a dark outline. Bright map pixels
    without an outline (snow, sparkles, buildings) are dropped."""
    hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    m = (v >= 170) & (s <= 140)
    if yellow:                          # the tag's "Level N" is yellow-green
        m |= (h >= 25) & (h <= 45) & (s >= 80) & (v >= 170)
    m = m.astype(np.uint8) * 255
    dark = cv2.copyMakeBorder((v <= 80).astype(np.uint8), 3, 3, 3, 3, cv2.BORDER_REPLICATE)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    keep = np.zeros_like(m)
    k = np.ones((5, 5) if hmax > 30 else (3, 3), np.uint8)
    for i in range(1, n):
        x, y, w, hh, a = st[i]
        if hh < hmin or hh > hmax or a < 6 or w > 3 * hmax:
            continue
        sub = lab[y:y + hh, x:x + w] == i
        comp = cv2.copyMakeBorder(sub.astype(np.uint8), 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=0)
        ring = cv2.dilate(comp, k) - comp
        if dark[y:y + hh + 6, x:x + w + 6][ring > 0].mean() < ring_dark:
            continue
        keep[y:y + hh, x:x + w][sub] = 255
    return keep


_TESS = os.environ.get("COC_TESSERACT", r"C:\Program Files\Tesseract-OCR\tesseract.exe")


def _tesseract():
    import pytesseract
    if os.path.exists(_TESS):
        pytesseract.pytesseract.tesseract_cmd = _TESS
    return pytesseract


_INFO_TPL = None


def info_visible(img, cfg, conf=0.8):
    """True while something is selected: the Info button's blue "i" icon is
    showing (template from the live game; ~1.0 selected vs ~0.2 not)."""
    global _INFO_TPL
    if _INFO_TPL is None:
        _INFO_TPL = cv2.imread(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "assets", "info_icon.png"), cv2.IMREAD_COLOR)
    area = _region(img, cfg.info_button)
    if area.shape[0] < _INFO_TPL.shape[0] or area.shape[1] < _INFO_TPL.shape[1]:
        return False
    return float(cv2.matchTemplate(area, _INFO_TPL, cv2.TM_CCOEFF_NORMED).max()) >= conf


def read_label(img, cfg):
    """(text, (name, level) or None) from the big label line."""
    part = _region(img, cfg.label_region)
    glyphs = outlined_text_mask(part, 14, 60)
    if glyphs.sum() == 0:
        return "", None
    pre = cv2.copyMakeBorder(255 - glyphs, 15, 15, 15, 15, cv2.BORDER_CONSTANT, value=255)
    try:
        text = _tesseract().image_to_string(pre, config="--oem 3 --psm 6").strip()
    except Exception as e:          # never let OCR kill a long run
        text = f"<ocr error: {e}>"
    return text, parse_label(text)


def read_tag(img, tag):
    """(text, (name, level) or None) from the small tag itself ("Name" over
    "Level N") - used when the big label is unreadable, e.g. because the
    tag of a building near the bottom floats over it."""
    x, y, w, h = tag
    part = img[max(0, y - 4):y + h + 4, max(0, x - 6):x + w + 6]
    glyphs = outlined_text_mask(part, 5, 22, yellow=True)
    if glyphs.sum() == 0:
        return "", None
    big = cv2.resize(255 - glyphs, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    pre = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    try:
        text = _tesseract().image_to_string(pre, config="--oem 3 --psm 6").strip()
    except Exception as e:
        text = f"<ocr error: {e}>"
    return text, parse_label(" ".join(text.split()))


def find_tag(img, clean, tap, cfg):
    """Box (x, y, w, h) of the small name tag the game floats above the
    selected building, or None. Only text that is new since `clean` counts."""
    tx, ty = tap
    x0, x1 = max(0, tx - cfg.tag_dx), min(img.shape[1], tx + cfg.tag_dx)
    y0, y1 = max(0, ty - cfg.tag_dy), min(img.shape[0], ty + 5)
    part, cpart = img[y0:y1, x0:x1], clean[y0:y1, x0:x1]
    glyphs = outlined_text_mask(part, 5, 22, yellow=True)
    changed = cv2.dilate((cv2.absdiff(part, cpart).max(axis=2) > 40).astype(np.uint8),
                         np.ones((3, 3), np.uint8))
    glyphs = glyphs * changed
    blob = cv2.dilate(glyphs, np.ones((9, 21), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(blob, 8)
    best = None
    for j in range(1, n):
        x, y, w, h, _ = st[j]
        if not (20 <= w <= 280 and 12 <= h <= 60):
            continue
        ink = int((glyphs[lab == j] > 0).sum())
        score = ink - 0.5 * abs(x0 + x + w / 2 - tx)
        if best is None or score > best[0]:
            best = (score, j, (int(x0 + x), int(y0 + y), int(w), int(h)))
    if not best or best[0] <= 25:
        return None
    _, j, (bx, by, bw, bh) = best
    # Anchor on the yellow-green "Level N" line: it is centred under the name
    # and is the tag's bottom line, so it stays put when part of the white
    # name is missed (bright background) or hidden (under the big label).
    hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
    yellow = (hsv[..., 0] >= 25) & (hsv[..., 0] <= 45) & (hsv[..., 1] >= 80) & (glyphs > 0) & (lab == j)
    ys, xs = np.nonzero(yellow)
    if len(xs) >= 15:
        cx, bottom = x0 + (xs.min() + xs.max()) / 2, y0 + ys.max() + 1
        return (int(cx - bw / 2), by, bw, int(bottom - by))
    return (bx, by, bw, bh)


_LEVEL_RE = re.compile(
    # "lev" + a few garbled letters + space + number ("Level 9", "Leve!i 19", "Leve1 1S"),
    # or "level" glued to the number ("Level19")
    r"([a-z][a-z'\u2019.\- ]{1,40}?)\s*[(\[{]?\s*(?:lev\S{0,4}\s+|level|lvl\s*)"
    r"([0-9oOlIiSs|!]{1,3})", re.IGNORECASE)
_DIGIT_FIX = str.maketrans({"o": "0", "O": "0", "l": "1", "I": "1", "i": "1", "|": "1", "!": "1",
                            "s": "5", "S": "5"})


def parse_label(text):
    """'Inferno Tower (Level 9)' -> ('Inferno Tower', 9), else None."""
    for line in text.splitlines():
        m = _LEVEL_RE.search(line)
        if not m:
            continue
        digits = m.group(2).translate(_DIGIT_FIX)
        if not digits.isdigit():
            continue
        level = int(digits)
        name = re.sub(r"\s+", " ", m.group(1)).strip(" .-'")
        if name and 0 < level < 200:
            return name, level
    return None


def has_any_words(text):
    return any(len(w) >= 3 and w.isalpha() for w in re.split(r"[^A-Za-z]+", text))


def normalize_name(raw, cutoff=0.78):
    """(class_slug, known). Also tries with leading junk words dropped.
    Supercharged variants ("Super Wizard Tower") stay their own class."""
    words = raw.lower().replace("-", " ").split()
    if len(words) > 1 and words[0] == "super":
        name, known = normalize_name(" ".join(words[1:]), cutoff)
        return "super_" + name, known
    best, best_score = None, 0.0
    for i in range(len(words)):
        cand = " ".join(words[i:])
        for n in KNOWN_NAMES:
            score = difflib.SequenceMatcher(None, cand, n.lower().replace("-", " ")).ratio()
            if score > best_score:
                best, best_score = n, score
    if best and best_score >= cutoff:
        return slug(best), True
    return slug(raw), False


# ---------------------------------------------------------------------------
#  HITS -> OBJECTS
# ---------------------------------------------------------------------------
def group_hits(hits, tol_x=20, tol_y=6):
    """Taps that selected the same building (same name + level + tag spot)
    become one object. Tolerances: neighbouring walls' tags differ by ~29 px
    across or ~10 px down; repeat taps on one building by a few px."""
    objs = []
    for h in hits:
        for o in objs:
            if o["name"] != h["name"] or o["level"] != h["level"]:
                continue
            if h["tag"] and o["tag"]:
                a, b = h["tag"], o["tag"]
                if (abs(a[0] + a[2] / 2 - b[0] - b[2] / 2) <= tol_x
                        and abs(a[1] + a[3] - b[1] - b[3]) <= tol_y):
                    o["hits"].append(h["tap"])
                    break
        else:
            objs.append({"name": h["name"], "level": h["level"], "raw": h["raw"],
                         "tag": h["tag"], "hits": [h["tap"]], "flags": list(h.get("flags", []))})
    return objs


def rough_box(obj, cfg):
    """Box from the tag (top / centre) and the tapped base spots (bottom /
    width). Good enough to find the building; `refine` tightens it."""
    if not obj["tag"]:
        return None
    tx, ty, tw, th = obj["tag"]
    cx = tx + tw / 2
    top = ty + th
    xs = [p[0] for p in obj["hits"]]
    bottom = max(p[1] for p in obj["hits"]) + cfg.grid_dy / 2
    if bottom - top < 10:
        return None
    half = max(max(abs(x - cx) for x in xs) + cfg.grid_dx / 2, 0.45 * (bottom - top))
    return [int(cx - half), int(top), int(2 * half), int(bottom - top)]

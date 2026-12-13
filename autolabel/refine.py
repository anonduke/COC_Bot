"""
autolabel.refine - tighten the rough boxes from a run (run it on the PC).

The run knows, for every building, the spots where tapping selected it (its
base) and the tag the game floated above it. GrabCut (OpenCV, no extra
downloads) separates the sprite from the ground around those seeds:
  * the tapped spots and the line from the tag down to the base: building
  * the tag itself and everything outside the rough box (+ a small margin):
    not building - so a box can only shrink, never swallow a neighbour
The rough box is kept as "bbox_rough"; "bbox" becomes the refined one.
"""
import cv2
import numpy as np

from . import dataset


def refine_object(img, obj, margin=0.12, iters=4):
    """Refined (x, y, w, h) for one object, or None to keep the rough box."""
    rough = obj.get("bbox_rough") or obj.get("bbox")
    if not rough or not obj.get("tag") or not obj.get("hits"):
        return None
    x, y, w, h = rough
    tx, ty, tw, th = obj["tag"]
    H, W = img.shape[:2]
    mx, my = int(w * margin) + 4, int(h * margin) + 4
    X0, Y0 = max(0, x - mx), max(0, ty)
    X1, Y1 = min(W, x + w + mx), min(H, y + h + my)
    if X1 - X0 < 8 or Y1 - Y0 < 8:
        return None
    roi = img[Y0:Y1, X0:X1]
    mask = np.full(roi.shape[:2], cv2.GC_BGD, np.uint8)
    ax0, ay0 = max(0, x - mx // 2 - X0), max(0, y - 2 - Y0)        # allowed area
    ax1, ay1 = min(X1 - X0, x + w + mx // 2 - X0), min(Y1 - Y0, y + h + my // 2 - Y0)
    mask[ay0:ay1, ax0:ax1] = cv2.GC_PR_BGD
    mask[max(0, y - Y0):y + h - Y0, max(0, x - X0):x + w - X0] = cv2.GC_PR_FGD
    mask[max(0, ty - Y0):ty + th - Y0, max(0, tx - X0):tx + tw - X0] = cv2.GC_BGD   # the tag
    seeds = []
    for px, py in obj["hits"]:
        if 0 <= px - X0 < roi.shape[1] and 0 <= py - Y0 < roi.shape[0]:
            cv2.circle(mask, (px - X0, py - Y0), 4, cv2.GC_FGD, -1)
            seeds.append((px - X0, py - Y0))
    if not seeds:
        return None
    cx = int(tx + tw / 2 - X0)
    base_y = max(p[1] for p in seeds)
    if ty + th + 4 - Y0 < base_y:
        cv2.line(mask, (cx, ty + th + 4 - Y0), (cx, base_y), cv2.GC_FGD, 3)
    if not ((mask == cv2.GC_BGD) | (mask == cv2.GC_PR_BGD)).any():
        return None
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(roi, mask, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return None
    fg = ((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)).astype(np.uint8)
    n, lab, _, _ = cv2.connectedComponentsWithStats(fg, 8)
    keep = {int(lab[sy, sx]) for sx, sy in seeds} - {0}
    if not keep:
        return None
    ys, xs = np.nonzero(np.isin(lab, list(keep)))
    bx, by = X0 + int(xs.min()), Y0 + int(ys.min())
    bw, bh = int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)
    if bw < 6 or bh < 6:
        return None
    return [bx, by, bw, bh]


def refine_dataset(out_dir, force=False):
    """Refine every record in out_dir/raw. Returns (records, objects refined)."""
    import json
    import os
    n_rec = n_obj = 0
    for rec in dataset.load_records(out_dir):
        if rec.get("box") == "grabcut" and not force:
            continue
        img = cv2.imread(os.path.join(out_dir, "raw", rec["image"]))
        if img is None:
            continue
        for o in rec["objects"]:
            o.setdefault("bbox_rough", o.get("bbox"))
            box = refine_object(img, o)
            o["bbox"] = box or o["bbox_rough"]
            if box:
                n_obj += 1
                o["flags"] = [f for f in o["flags"] if f != "rough_box"]
            elif o["bbox_rough"] and "rough_box" not in o["flags"]:
                o["flags"].append("rough_box")
        rec["box"] = "grabcut"
        with open(os.path.join(out_dir, "raw", rec["image"][:-4] + ".json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=1)
        n_rec += 1
    return n_rec, n_obj

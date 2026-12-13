"""
autolabel.dataset - storage and export.

Layout of the output folder (default: dataset/):
  raw/<id>.png        clean village screenshot (nothing selected)
  raw/<id>.json       everything the labeler learned about it (the master copy)
  yolo/               made by `export`: images/, labels/ (train/val), data.yaml
  crops/<name>/L<n>/  made by `export --crops`: per-object crops for a level classifier
  review/             made by `review`: screenshots with boxes drawn, to eyeball
"""
import glob
import json
import os
import random
import shutil
from collections import defaultdict

import cv2


def save_record(out_dir, img, record):
    raw = os.path.join(out_dir, "raw")
    os.makedirs(raw, exist_ok=True)
    cv2.imwrite(os.path.join(raw, record["image"]), img)
    with open(os.path.join(raw, record["image"][:-4] + ".json"), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=1)


def load_records(out_dir):
    recs = []
    for p in sorted(glob.glob(os.path.join(out_dir, "raw", "*.json"))):
        with open(p, encoding="utf-8") as f:
            recs.append(json.load(f))
    return recs


def usable(obj, include_flagged=False):
    if not obj.get("bbox") or obj.get("level") is None:
        return False
    return include_flagged or not obj.get("flags")


def class_of(obj, scheme):
    return obj["name"] if scheme == "type" else f"{obj['name']}_L{obj['level']}"


def size_outliers(records, tol=0.4):
    """Objects whose box size is far from the median for that name - usually
    a merged neighbour or a half-lit building. [(image, index, obj, why)]"""
    sizes = defaultdict(list)
    for r in records:
        for o in r["objects"]:
            if o.get("bbox"):
                sizes[o["name"]].append((o["bbox"][2], o["bbox"][3]))
    med = {}
    for k, v in sizes.items():
        if len(v) >= 3:
            ws, hs = sorted(w for w, _ in v), sorted(h for _, h in v)
            med[k] = (ws[len(ws) // 2], hs[len(hs) // 2])
    out = []
    for r in records:
        for i, o in enumerate(r["objects"]):
            if o.get("bbox") and o["name"] in med:
                mw, mh = med[o["name"]]
                w, h = o["bbox"][2], o["bbox"][3]
                if abs(w - mw) > tol * mw or abs(h - mh) > tol * mh:
                    out.append((r["image"], i, o, f"{w}x{h} vs median {mw}x{mh}"))
    return out


def export_yolo(out_dir, scheme="type", val=0.15, include_flagged=False, seed=0):
    recs = [r for r in load_records(out_dir) if r["objects"]]
    names = sorted({class_of(o, scheme) for r in recs for o in r["objects"]
                    if usable(o, include_flagged)})
    idx = {n: i for i, n in enumerate(names)}
    root = os.path.join(out_dir, "yolo")
    if os.path.isdir(root):
        shutil.rmtree(root)
    rnd = random.Random(seed)
    counts = defaultdict(int)
    for r in recs:
        split = "val" if rnd.random() < val else "train"
        for sub in ("images", "labels"):
            os.makedirs(os.path.join(root, sub, split), exist_ok=True)
        W, H = r["width"], r["height"]
        lines = []
        for o in r["objects"]:
            if not usable(o, include_flagged):
                continue
            x, y, w, h = o["bbox"]
            c = class_of(o, scheme)
            counts[c] += 1
            lines.append(f"{idx[c]} {(x + w / 2) / W:.6f} {(y + h / 2) / H:.6f} {w / W:.6f} {h / H:.6f}")
        shutil.copy(os.path.join(out_dir, "raw", r["image"]), os.path.join(root, "images", split, r["image"]))
        with open(os.path.join(root, "labels", split, r["image"][:-4] + ".txt"), "w") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
    with open(os.path.join(root, "data.yaml"), "w") as f:
        f.write(f"path: {os.path.abspath(root)}\ntrain: images/train\nval: images/val\n")
        f.write(f"nc: {len(names)}\nnames:\n" + "".join(f"  {i}: {n}\n" for i, n in enumerate(names)))
    return {"images": len(recs), "classes": len(names), "counts": dict(counts), "path": root}


def export_crops(out_dir, pad=0.1, include_flagged=False):
    root = os.path.join(out_dir, "crops")
    n = 0
    for r in load_records(out_dir):
        img = cv2.imread(os.path.join(out_dir, "raw", r["image"]))
        if img is None:
            continue
        for i, o in enumerate(r["objects"]):
            if not usable(o, include_flagged):
                continue
            x, y, w, h = o["bbox"]
            px, py = int(w * pad), int(h * pad)
            crop = img[max(0, y - py):y + h + py, max(0, x - px):x + w + px]
            d = os.path.join(root, o["name"], f"L{o['level']}")
            os.makedirs(d, exist_ok=True)
            cv2.imwrite(os.path.join(d, f"{r['image'][:-4]}_{i}.png"), crop)
            n += 1
    return n


def render_review(out_dir):
    root = os.path.join(out_dir, "review")
    os.makedirs(root, exist_ok=True)
    recs = load_records(out_dir)
    odd = {(img, i) for img, i, _, _ in size_outliers(recs)}
    for r in recs:
        img = cv2.imread(os.path.join(out_dir, "raw", r["image"]))
        if img is None:
            continue
        for i, o in enumerate(r["objects"]):
            if not o.get("bbox"):
                continue
            x, y, w, h = o["bbox"]
            bad = o.get("flags") or (r["image"], i) in odd
            color = (0, 0, 255) if bad else (0, 255, 255) if len(o.get("hits", [])) < 2 else (0, 255, 0)
            cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
            cv2.putText(img, f"{o['name']} L{o['level']}", (x, max(12, y - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(img, f"{o['name']} L{o['level']}", (x, max(12, y - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
        cv2.imwrite(os.path.join(root, r["image"][:-4] + ".jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return root, len(recs), len(odd)

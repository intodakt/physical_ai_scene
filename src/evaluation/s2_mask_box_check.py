"""S2 — do the 3D boxes match the objects S3 cut out? Before / after table and overlay images (W15).

For every object of a pipeline run, the gravity-aligned 3D box is projected back into the camera image and
compared with the S3 mask (IoU, 1 = perfect). ``before`` is the box from the depth points alone, ``after``
is the box S2 hands over (rebuilt from the mask when the depth box matched badly, see
``src/fusion_3d/mask_box.py``).

    python -m src.evaluation.s2_mask_box_check --run data/demo_store/runs/<recording>
    python -m src.evaluation.s2_mask_box_check --run <run> --frame frame_000012 --images 4

Outputs in ``eval/results/s2/mask_box_<run>/``: ``mask_box_check.csv`` (one row per object and frame) and
``overlay_<frame>.png`` (the camera image, S3 mask in blue, depth-only box in red, final box in green).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from ..fusion_3d.geometry import gravity_box_corners
from ..fusion_3d.mask_box import _hull, _project, box_mask_iou
from ..preprocessing.intrinsics import load_intrinsics
from .common import RESULTS, ROOT, write_csv

COLS = ["frame", "object", "label", "geometry_source", "iou_before", "iou_after", "refined",
        "w_before_cm", "d_before_cm", "w_after_cm", "d_after_cm"]


def _abs(p) -> Path:
    from demo.twin.engine import local_path

    return local_path(p)


def _frame_pose(frame_dir: Path, summary: dict):
    """The camera pose the run used: the one measured from the desk on import (camera_tf), else the frame's own."""
    T = (summary.get("camera_tf") or {}).get("T_map_camera")
    if T is not None:
        return T
    meta = frame_dir / "frame_meta.json"
    return json.loads(meta.read_text(encoding="utf-8")).get("T_map_camera") if meta.exists() else None


def _masks(frame_dir: Path) -> dict:
    obs = frame_dir / "observation.json"
    if not obs.exists():
        return {}
    out = {}
    for d in json.loads(obs.read_text(encoding="utf-8")).get("detections", []):
        if isinstance(d.get("mask"), str) and (frame_dir / d["mask"]).exists():
            out[str(d["detection_id"])] = np.array(Image.open(frame_dir / d["mask"]).convert("L")) > 127
    return out


def _outline(draw, box, intr, T, colour, width=3):
    u, v, z = _project(gravity_box_corners(box), intr, T)
    if (z > 0).all():
        pts = [tuple(p) for p in _hull(np.stack([u, v], 1))]
        draw.line(pts + [pts[0]], fill=colour, width=width)


def check_run(run_dir, frames: list | None = None, images: int = 3, out_dir: Path | None = None) -> list[dict]:
    run_dir = Path(run_dir)
    summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    recs = [f for f in summary.get("frames", []) if not frames or f["frame"] in frames]
    out_dir = out_dir or RESULTS / "s2" / f"mask_box_{run_dir.name}"
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, drawn = [], 0
    for f in recs:
        fd = _abs(f["frame_dir"])
        objs = run_dir / "objects" / f"{f['frame']}_objects.json"
        T = _frame_pose(fd, summary)
        if not objs.exists() or T is None or not (fd / "camera_intrinsics.yaml").exists():
            continue
        intr, masks = load_intrinsics(fd / "camera_intrinsics.yaml"), _masks(fd)
        img = Image.open(fd / "rgb.png").convert("RGB") if (fd / "rgb.png").exists() and drawn < images else None
        draw = None
        if img is not None:
            tint = np.array(img, float) * 0.55
            img = Image.fromarray(tint.astype(np.uint8))
            draw = ImageDraw.Draw(img)
        for o in json.loads(objs.read_text(encoding="utf-8")).get("objects", []):
            box, mask = o.get("box_map"), masks.get(str(o.get("source_observation_id")))
            if not box or mask is None:
                continue
            chk = box.get("mask_check") or {}
            before = chk.get("depth_box") or box
            iou_b = chk.get("iou_depth") if chk else box_mask_iou(before, mask, intr, T)
            iou_a = box_mask_iou(box, mask, intr, T)
            rows.append({"frame": f["frame"], "object": o.get("persistent_id") or o.get("object_id"),
                         "label": o.get("semantic_label"), "geometry_source": o.get("geometry_source"),
                         "iou_before": None if iou_b is None else round(iou_b, 3),
                         "iou_after": None if iou_a is None else round(iou_a, 3), "refined": bool(chk.get("refined")),
                         "w_before_cm": round(before["dimensions"][0] * 100, 1), "d_before_cm": round(before["dimensions"][2] * 100, 1),
                         "w_after_cm": round(box["dimensions"][0] * 100, 1), "d_after_cm": round(box["dimensions"][2] * 100, 1)})
            if draw is not None:
                ov = np.array(img)
                ov[mask] = (0.5 * ov[mask] + 0.5 * np.array([60, 130, 255])).astype(np.uint8)
                img = Image.fromarray(ov)
                draw = ImageDraw.Draw(img)
                if chk.get("refined"):
                    _outline(draw, before, intr, T, (235, 70, 70))
                _outline(draw, box, intr, T, (60, 220, 120))
                u, v, _ = _project(np.array([box["center"]]), intr, T)
                draw.text((float(u[0]) + 4, float(v[0]) + 4), f"{o.get('semantic_label')} {rows[-1]['iou_after']}", fill=(255, 255, 255))
        if img is not None:
            img.save(out_dir / f"overlay_{f['frame']}.png")
            drawn += 1
    write_csv(out_dir / "mask_box_check.csv", rows, COLS)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--frame", nargs="*", default=None, help="only these frames")
    ap.add_argument("--images", type=int, default=3, help="number of overlay images to write")
    a = ap.parse_args(argv)
    rows = check_run(a.run, a.frame, a.images)
    if not rows:
        print("no objects with masks and a camera pose in this run")
        return rows
    by = {}
    for r in rows:
        by.setdefault(r["label"], []).append(r)
    print(f"{'object':<16} {'IoU before':>10} {'IoU after':>10}  refined")
    for lab, rs in sorted(by.items()):
        mb = np.mean([r["iou_before"] for r in rs if r["iou_before"] is not None] or [np.nan])
        ma = np.mean([r["iou_after"] for r in rs if r["iou_after"] is not None] or [np.nan])
        print(f"{lab:<16} {mb:>10.2f} {ma:>10.2f}  {sum(r['refined'] for r in rs)}/{len(rs)}")
    print(f"-> {RESULTS / 's2' / ('mask_box_' + Path(a.run).name)}")
    return rows


if __name__ == "__main__":
    main()

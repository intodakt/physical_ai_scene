"""Does the 3D box match the object S3 cut out? (W15 feedback: "boxes should match the real objects".)

S2's box comes from the depth points. On glossy or dark surfaces only part of an object returns depth,
so the box can cover only part of the object while S3's mask still shows all of it. Two tools:

* ``box_mask_iou`` projects the 8 box corners into the image, fills their outline and compares it with
  the mask (intersection over union, 1 = the box outline covers exactly the mask);
* ``refine_box_with_mask`` keeps the depth box when it already matches (IoU >= ``min_iou``); otherwise it
  rebuilds the footprint from the mask: every mask pixel is followed along its viewing ray down to the
  plane of the object's top, pixels that can only be the object's front side are dropped (nothing on top
  can be closer to the camera than where that image column touches the desk), and the minimum-area
  rectangle of the rest is the new footprint, standing on the desk up to the measured top. The new box is
  used only if it matches the mask better than the depth box.
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw

from ..preprocessing.intrinsics import CameraIntrinsics
from ..preprocessing.mask_utils import erode
from .geometry import gravity_box_corners, min_area_rect


def _project(P: np.ndarray, intr: CameraIntrinsics, T_map_camera: np.ndarray):
    T = np.asarray(T_map_camera, float)
    c = (np.asarray(P, float) - T[:3, 3]) @ T[:3, :3]
    with np.errstate(divide="ignore", invalid="ignore"):
        return intr.fx * c[:, 0] / c[:, 2] + intr.cx, intr.fy * c[:, 1] / c[:, 2] + intr.cy, c[:, 2]


def _hull(pts: np.ndarray) -> np.ndarray:
    """Convex hull (monotone chain) of 2D points."""
    pts = sorted(map(tuple, pts))
    if len(pts) < 3:
        return np.array(pts)

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]

    return np.array(half(pts) + half(reversed(pts)))


def box_outline(box: dict, intr: CameraIntrinsics, T_map_camera, shape) -> Optional[np.ndarray]:
    """Boolean image of the projected box (filled outline of its 8 corners); None if it is behind the camera."""
    u, v, z = _project(gravity_box_corners(box), intr, T_map_camera)
    if (z <= 0).any() or not (np.isfinite(u).all() and np.isfinite(v).all()):
        return None
    img = Image.new("L", (shape[1], shape[0]), 0)
    ImageDraw.Draw(img).polygon([tuple(p) for p in _hull(np.stack([u, v], 1))], fill=255)
    return np.array(img) > 127


def box_mask_iou(box: dict, mask: np.ndarray, intr: CameraIntrinsics, T_map_camera) -> Optional[float]:
    out = box_outline(box, intr, T_map_camera, mask.shape)
    if out is None:
        return None
    m = np.asarray(mask, bool)
    union = (out | m).sum()
    return float((out & m).sum() / union) if union else None


def _rays_to_plane(u, v, z, intr: CameraIntrinsics, T: np.ndarray) -> np.ndarray:
    d = np.stack([(u - intr.cx) / intr.fx, (v - intr.cy) / intr.fy, np.ones(len(u))], -1) @ T[:3, :3].T
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (z - T[2, 3]) / d[:, 2]
    p = T[:3, 3] + d * t[:, None]
    p[~(np.isfinite(t) & (t > 0))] = np.nan
    return p[:, :2]


def mask_footprint(mask: np.ndarray, intr: CameraIntrinsics, T_map_camera, top_z: float, erode_px: int = 2):
    """Footprint (yaw, (long, short), (cx, cy)) of the object's top face from its mask, or None."""
    T = np.asarray(T_map_camera, float)
    core = erode(mask, erode_px)
    if core.sum() < 30:
        core = np.asarray(mask, bool)
    vs, us = np.nonzero(core)
    if len(us) < 30:
        return None
    step = max(1, int(math.sqrt(len(us) / 6000)))
    us, vs = us[::step], vs[::step]
    top = _rays_to_plane(us + 0.5, vs + 0.5, top_z, intr, T)
    fwd = T[:2, 2] / (np.linalg.norm(T[:2, 2]) or 1.0)            # camera viewing direction on the desk
    cols = np.unique(us)
    low = core.shape[0] - 1 - np.argmax(core[::-1, cols], axis=0)  # lowest mask pixel = desk contact
    contact = _rays_to_plane(cols + 0.5, low + 0.5, 0.0, intr, T) @ fwd
    front = dict(zip(cols.tolist(), contact.tolist()))
    proj = top @ fwd
    keep = np.isfinite(proj) & (proj >= np.array([front.get(int(u), -np.inf) for u in us]) - 1e-4)
    xy = top[keep] if keep.sum() >= 20 else top
    xy = xy[np.isfinite(xy).all(1)]
    if len(xy) < 20:
        return None
    yaw, (la, lb), (cx, cy) = min_area_rect(xy, 1.0)
    if lb > la:
        la, lb, yaw = lb, la, yaw + math.pi / 2
    if not (0.01 < la < 1.0 and 0.005 < lb < 1.0):
        return None
    return yaw, (float(la), float(lb)), (float(cx), float(cy))


def refine_box_with_mask(box: dict, mask: np.ndarray, intr: CameraIntrinsics, T_map_camera,
                         min_iou: float = 0.8, min_gain: float = 0.05) -> tuple[dict, dict]:
    """(box, report). ``report`` = {iou_depth, iou_mask, refined}; the box is a new dict when refined."""
    iou0 = box_mask_iou(box, mask, intr, T_map_camera)
    report = {"iou_depth": None if iou0 is None else round(iou0, 3), "iou_mask": None, "refined": False}
    if iou0 is None or iou0 >= min_iou:
        return box, report
    top = float(box["center"][2] + box["dimensions"][1] / 2)
    fp = mask_footprint(mask, intr, T_map_camera, max(top, 0.004))
    if fp is None:
        return box, report
    yaw, (la, lb), (cx, cy) = fp
    new = {"center": [cx, cy, top / 2], "yaw": float(yaw), "dimensions": [la, top, lb]}
    iou1 = box_mask_iou(new, mask, intr, T_map_camera)
    report["iou_mask"] = None if iou1 is None else round(iou1, 3)
    if iou1 is not None and iou1 >= iou0 + min_gain:
        report.update(refined=True, depth_box={k: box[k] for k in ("center", "yaw", "dimensions")})
        return new, report
    return box, report

"""Virtual table (digital twin) built from a real pipeline run, edited live, processed by the real pipeline.

How it works
------------
1. ``load_run`` reads what the pipeline measured on a recording: S2's 3D objects (centre, size, yaw,
   label) of the frame with the most objects plus every object S6 tracked in other frames, the
   recording's colour image and its map-frame point cloud (``points/<frame>.npz``).
2. ``Twin`` turns every object into a simple shape (box, cylinder, laptop) placed exactly where S2
   measured it. This is the virtual table.
3. Every edit (move, hide, show) is rendered back into an RGB-D frame + object masks with S2's
   ray-cast renderer (``src/preprocessing/mock_data.py``) and sent through the unchanged pipeline
   (``src/integration/pipeline.Pipeline``): S2 3D fusion -> S6 tracking -> S4 scene graph. Questions go
   through S5 (Ollama or the rule parser) and S6's ActionGoal + virtual-agent simulation.
   In twin frames S1 (camera) and S3 (YOLO-World + SAM) are replaced by the renderer.

A move is rendered as a short slide (several frames, at most ``MAX_STEP_M`` apart) so S6's tracker sees
the object travel, as it would in a video, instead of teleporting.

    python -m demo.twin                       # web UI (see demo/twin/server.py)
"""

from __future__ import annotations

import base64
import copy
import io
import json
import math
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
MAX_STEP_M = 0.08                  # largest slide per rendered frame (S6 tracking gate is 0.15 m)
DESK_X, DESK_Y = (0.05, 1.35), (-0.55, 0.55)   # renderer desk top (mock_data: 1.4 x 1.2 m at x 0..1.4)
FRAME_DT = 0.5                     # seconds between twin frames (timestamps for S6 / S4)
ROUND_LABELS = ("mug", "cup", "glass", "bottle", "can", "jar", "vase", "apple", "egg", "orange", "ball", "fruit",
                "peach", "lemon", "tomato", "onion", "potato")
TRANSPARENT = ("glass", "transparent_suspected", "no_depth")
REMOVE_LABEL = "remove"            # renaming an object to this removes a false S3 detection from the twin
PALETTE = {"laptop": (70, 70, 78), "mug": (200, 60, 50), "cup": (200, 60, 50), "book": (40, 90, 170),
           "glass": (190, 215, 225), "bottle": (60, 140, 90), "multimeter": (235, 190, 30),
           "keyboard": (40, 40, 44), "mouse": (90, 90, 96)}


def robot_visual_request(question: str) -> str:
    """Classify only the *visual* G1 gesture. S5 still resolves the object; S6 still validates its own path."""
    text = question.lower()
    if re.search(r"\b(release|drop|put\s+(?:it\s+)?down)\b", text):
        return "release"
    if re.search(r"\b(before|previously|earlier)\b", text):
        return "none"
    if re.search(r"\b(take|pick|grab|grasp|lift|hold|bring)\b", text):
        return "take"
    if re.search(r"\bmove\b", text) and not re.search(r"\bmove\s+(?:to|toward|towards)\b", text):
        return "take"
    return "point"


def _b64_jpeg(img: np.ndarray | Image.Image, size=(480, 360), quality=72) -> str:
    im = img if isinstance(img, Image.Image) else Image.fromarray(img)
    im = im.convert("RGB")
    im.thumbnail(size)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------- source run
def find_runs() -> list[Path]:
    """Pipeline runs that can seed a twin: demo store runs, then outputs/pipeline."""
    from demo import runs as store

    found = [p.parent for p in sorted(store.RUNS.glob("*/run_summary.json"))]
    found.sort(key=lambda p: (p.name == store.BUILTIN, -p.stat().st_mtime))
    default = REPO / "outputs" / "pipeline"
    if (default / "run_summary.json").exists():
        found.append(default)
    return found


def default_run() -> Path:
    runs = find_runs()
    if runs:
        return runs[0]
    from demo import runs as store

    store.ensure_builtin()
    return store.RUNS / store.BUILTIN


def local_path(p) -> Path:
    """A path stored in a run, valid on this computer. Runs keep absolute paths of the machine that made them
    (C:/Projects/.../data/demo_store/datasets/...); a recording copied to another laptop or a Mac is found again
    under this computer's data/demo_store (or the repository)."""
    p = Path(str(p).replace("\\", "/"))
    if not p.is_absolute() and not re.match(r"^[A-Za-z]:/", str(p)):
        return REPO / p
    if p.exists():
        return p
    parts = p.as_posix().split("/")
    from demo import runs as store

    for anchor, root in (("demo_store", store.STORE), ("physical_ai_scene", REPO)):
        if anchor in parts:
            return root.joinpath(*parts[len(parts) - parts[::-1].index(anchor):])
    return p


def load_run(run_dir: str | Path) -> dict:
    """What the pipeline measured on the recording: objects of the richest frame, its image and cloud."""
    run_dir = Path(run_dir)
    summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    frames = summary.get("frames") or []
    if not frames:
        raise ValueError(f"{run_dir}: the run has no processed frames")
    best = max(reversed(frames), key=lambda f: f["n_objects"])          # latest frame among the richest
    objs = json.loads((run_dir / "objects" / f"{best['frame']}_objects.json").read_text(encoding="utf-8"))
    frame_dir = local_path(best["frame_dir"])
    try:
        overrides = json.loads((run_dir / "twin_labels.json").read_text(encoding="utf-8"))
    except Exception:
        overrides = {}
    objects = collect_objects(run_dir, frames, best, objs["objects"],
                              removed={k for k, v in overrides.items() if v == REMOVE_LABEL})
    rgb = None
    if (frame_dir / "rgb.png").exists():
        rgb = np.array(Image.open(frame_dir / "rgb.png").convert("RGB"))
    cloud = None
    npz = run_dir / "points" / f"{best['frame']}.npz"
    if npz.exists():
        with np.load(npz) as z:
            if "_scene" in z:
                pts, col = z["_scene"], z["_scene_rgb"]
                keep = np.isfinite(pts).all(1) & (pts[:, 2] > -0.05) & (pts[:, 2] < 0.6)
                pts, col = pts[keep], col[keep]
                if len(pts) > 40000:
                    idx = np.random.default_rng(0).choice(len(pts), 40000, replace=False)
                    pts, col = pts[idx], col[idx]
                cloud = {"xyz": np.round(pts, 4).ravel().tolist(), "rgb": col.astype(int).ravel().tolist()}
    camera_tf = summary.get("camera_tf") or {}
    T = camera_tf.get("T_map_camera")          # measured from the desk on import
    if T is None and (frame_dir / "frame_meta.json").exists():
        T = json.loads((frame_dir / "frame_meta.json").read_text(encoding="utf-8")).get("T_map_camera")
        if T is not None:
            camera_tf = {"method": "frame_metadata", "T_map_camera": T}
    return {"run": run_dir, "name": summary.get("dataset") or run_dir.name, "frame": best["frame"],
            "objects": objects, "rgb": rgb, "cloud": cloud, "frame_dir": frame_dir, "T_map_camera": T,
            "camera_tf": camera_tf, "session_meta": summary.get("session_meta", {})}


def _abs(p) -> Path:
    return local_path(p)


def collect_objects(run_dir: Path, frames: list, best: dict, best_objects: list, same_m: float = 0.06,
                    removed: set | None = None) -> list:
    """Every object S6 tracked in the recording, not only those of the richest frame (W15, the missing egg).

    The richest frame's objects come first. An object of a kind that is missing there (S3 missed the egg in that
    frame) is added from the latest frame it was seen in. Kinds already present are not added again: in a recording
    where objects are moved, an earlier copy is the same object at its old place, not a second object. Each added object keeps its own frame (``_frame``, ``_frame_dir``) so
    the twin can read its mask and colour from the right image."""
    removed = removed or set()
    keep = lambda o: (o.get("persistent_id") or o.get("object_id")) not in removed
    # detections the team removed as false never compete with real ones (a false "mouse" box on the egg must not
    # hide the egg found in other frames)
    best_objects = [o for o in best_objects if keep(o)]
    out = [dict(o, _frame=best["frame"], _frame_dir=str(_abs(best["frame_dir"]))) for o in best_objects]
    have = {o.get("persistent_id") for o in out} | removed
    base_labels = {o.get("semantic_label") for o in best_objects}

    def xy(o):
        return ((o.get("box_map") or {}).get("center") or o.get("centroid_map") or [0.0, 0.0])[:2]

    for f in reversed(frames):
        if f is best:
            continue
        p = run_dir / "objects" / f"{f['frame']}_objects.json"
        if not p.exists():
            continue
        for o in json.loads(p.read_text(encoding="utf-8")).get("objects", []):
            pid = o.get("persistent_id")
            if pid in have or not (o.get("box_map") or o.get("centroid_map")):
                continue
            have.add(pid)
            if any(math.dist(xy(o), xy(q)) < same_m and q.get("semantic_label") == o.get("semantic_label") for q in out):
                continue
            # an object of this kind is already in the frame the twin is built from: a copy seen elsewhere is the
            # same object before it was moved (or with another ID), not a second one -> no ghost at the old place
            if o.get("semantic_label") in base_labels:
                continue
            out.append(dict(o, _frame=f["frame"], _frame_dir=str(_abs(f["frame_dir"])), _added_from_other_frame=True))
    return dedupe_objects(out)


def dedupe_objects(objs: list, min_gap_m: float = 0.04) -> list:
    """One twin object per physical object. S3 can put two boxes with different names on one object (a controller
    also boxed as 'smartphone'); their 3D centres then nearly coincide. Two centres closer than ``min_gap_m`` cannot
    be two objects on the table, so only the higher detector score is kept (its label is S3's best guess)."""
    def xy(o):
        return ((o.get("box_map") or {}).get("center") or o.get("centroid_map") or [0.0, 0.0])[:2]

    kept = []
    for o in sorted(objs, key=lambda o: -float(o.get("detector_score") or 0.0)):
        twin = next((k for k in kept if math.dist(xy(o), xy(k)) < min_gap_m), None)
        if twin is None:
            kept.append(o)
        else:
            twin.setdefault("_merged", []).append(f"{o.get('semantic_label')} {float(o.get('detector_score') or 0):.2f}")
    order = {id(o): i for i, o in enumerate(objs)}
    return sorted(kept, key=lambda o: order[id(o)])


def _colour(obj: dict, rgb: Optional[np.ndarray], frame_dir: Optional[Path] = None) -> tuple:
    """Median colour of the object's S3 mask in the recording (else the inner half of its 2D box, else a
    label colour)."""
    label = obj.get("semantic_label", "")
    if rgb is not None and frame_dir is not None and obj.get("source_observation_id"):
        m = frame_dir / "masks" / f"{obj['source_observation_id']}.png"
        if m.exists():
            mask = np.array(Image.open(m).convert("L")) > 127
            if mask.shape == rgb.shape[:2] and mask.sum() > 20:
                return tuple(int(v) for v in np.median(rgb[mask], axis=0))
    bb = obj.get("bbox_2d")
    if rgb is not None and bb:
        x1, y1, x2, y2 = (float(v) for v in bb)
        cx, cy, w, h = (x1 + x2) / 2, (y1 + y2) / 2, (x2 - x1) / 4, (y2 - y1) / 4
        patch = rgb[int(max(0, cy - h)):int(cy + h) + 1, int(max(0, cx - w)):int(cx + w) + 1]
        if patch.size:
            return tuple(int(v) for v in patch.reshape(-1, 3).mean(0))
    words = {"white": (225, 225, 220), "black": (35, 35, 40), "red": (190, 50, 45), "green": (60, 140, 70),
             "blue": (45, 90, 170), "yellow": (230, 190, 40), "silver": (180, 182, 188), "grey": (120, 120, 125),
             "gray": (120, 120, 125), "orange": (230, 130, 40), "brown": (120, 80, 45), "pink": (230, 150, 170)}
    for w in label.split():
        if w in words:
            return words[w]
    for k, c in {**PALETTE, "apple": (200, 50, 40), "egg": (240, 228, 205), "phone": (35, 35, 40),
                 "calculator": (40, 42, 48), "controller": (230, 230, 230)}.items():
        if k in label:
            return c
    return (150, 150, 155)


def spec_from_object(obj: dict, rgb: Optional[np.ndarray] = None, frame_dir: Optional[Path] = None) -> dict:
    """S2 ObjectInstance3D -> renderer spec (mock_data.OBJECTS entry) at the measured pose."""
    box = obj.get("box_map") or {}
    label = obj.get("semantic_label", "object")
    cx, cy = (box.get("center") or obj["centroid_map"])[:2]
    # S2's gravity-aligned box: dimensions = [width (along yaw), height (vertical), depth]
    if box.get("dimensions"):
        d0, dz, d1 = box["dimensions"]
    else:
        d0, d1, dz = obj["box_dimensions"]
    yaw = float(box.get("yaw", 0.0))
    d0, d1, dz = max(d0, 0.02), max(d1, 0.02), max(dz, 0.005)
    status = obj.get("depth_status") or ""
    spec = {"name": obj.get("persistent_id") or obj["object_id"], "label": label, "xy": (float(cx), float(cy)),
            "s3_label": label, "measured_height": float(dz),
            "labels": list(obj.get("label_candidates") or [label]), "score": float(obj.get("detector_score") or 0.8),
            "color": _colour(obj, rgb, frame_dir), "dropout": 0.85 if (label == "glass" or status in TRANSPARENT) else 0.0}
    if any(w in label for w in ROUND_LABELS):
        spec.update(kind="cylinder", size=(max(d0, d1) / 2, dz), yaw=0.0)
    elif "laptop" in label:
        # mock_data's laptop: base (depth x width x 2 cm) + screen hinged on the local +x edge.
        # The shorter footprint side is the depth; turn it so the screen is on the side away from the camera.
        depth, width = (d0, d1) if d0 <= d1 else (d1, d0)
        ax = yaw if d0 <= d1 else yaw + math.pi / 2
        if math.cos(ax) < 0:
            ax += math.pi
        spec.update(kind="laptop", size=(max(0.12, depth * 0.8), width, 0.02), yaw=math.degrees(ax))
    else:
        spec.update(kind="box", size=(d0, d1, dz), yaw=math.degrees(yaw))
    return spec


def footprint_radius(spec: dict) -> float:
    s = spec["size"]
    if spec["kind"] == "cylinder":
        return s[0]
    return 0.5 * math.hypot(s[0], s[1])


def virtual_camera(specs: list) -> tuple[list, list]:
    """map -> camera_link (xyz, rpy) that looks down at all objects with the renderer's 55° lens."""
    if not specs:
        return [0.0, 0.0, 0.6], [0.0, math.radians(45), 0.0]
    xy = np.array([s["xy"] for s in specs])
    lo, hi = xy.min(0) - 0.12, xy.max(0) + 0.12
    c = (lo + hi) / 2
    extent = float(max(hi[1] - lo[1], (hi[0] - lo[0]) * 1.3, 0.5))
    dist = max(0.75, extent * 1.05)
    pitch = math.radians(48)
    return ([float(c[0] - dist * math.cos(pitch)), float(c[1]), float(dist * math.sin(pitch))], [0.0, pitch, 0.0])


def _seg_dist(p, a, b) -> float:
    ax, ay, bx, by = *a, *b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / ((dx * dx + dy * dy) or 1.0)))
    return math.dist(p, (ax + t * dx, ay + t * dy))


# ---------------------------------------------------------------- twin
class Twin:
    """The editable virtual table plus the pipeline that processes it. Thread-safe (one edit at a time)."""

    def __init__(self, run_dir: str | Path | None = None, workdir: str | Path | None = None,
                 parser: str = "auto", planner: Optional[str] = None, obstacles: str = "all",
                 demo_routes: bool = False):
        from demo import runs as store

        self.lock = threading.RLock()
        self.workdir = Path(workdir) if workdir else store.STORE / "twin"
        self.parser_mode = parser
        self.demo_routes = demo_routes
        self.source = load_run(run_dir or default_run())
        self._build_base()
        self.cam_xyz, self.cam_rpy = virtual_camera(self.base)
        self.planner = planner
        if obstacles not in ("all", "config"):
            raise ValueError("obstacles must be 'all' or 'config'")
        self.obstacles = obstacles
        # the virtual robot starts on the camera side of the objects, on the desk (not inside an object)
        self.agent_start = self._pick_agent_start() if self.base else None
        self.reset()

    # ------------------------------------------------------------ the table as recorded
    def _labels_file(self) -> Path:
        return self.source["run"] / "twin_labels.json"

    def _build_base(self):
        """Specs at S2's measured poses, improved from the real image where S2's depth failed, with the
        team's label corrections applied. Photos (textures, cut-outs) are kept apart from the specs."""
        from demo.twin import photo

        src = self.source
        try:
            overrides = json.loads(self._labels_file().read_text(encoding="utf-8"))
        except Exception:
            overrides = {}
        views: dict = {}
        self.photos, self.base, counts, self.removed = {}, [], {}, []
        for o in src["objects"]:
            fd = Path(o.get("_frame_dir") or src["frame_dir"])
            if fd not in views:
                views[fd] = photo.View.try_open(fd, src.get("T_map_camera"))
            view = views[fd]
            rgb = src["rgb"] if fd == Path(src["frame_dir"]) or view is None else view.rgb
            spec = spec_from_object(o, rgb, fd)
            if o.get("_added_from_other_frame"):
                spec["from_frame"] = o.get("_frame")
            orig = spec["name"]
            new = overrides.get(orig)
            if new == REMOVE_LABEL:              # the team marked this S3 detection as false (kept in twin_labels.json)
                self.removed.append({"name": orig, "label": spec["s3_label"], "xy": spec["xy"]})
                continue
            if new:
                spec.update(label=new, labels=[new], renamed_from=spec["s3_label"])
            slug = spec["label"].strip().replace(" ", "_")
            counts[slug] = counts.get(slug, 0) + 1
            spec["name"], spec["source_name"] = f"{slug}_{counts[slug]:02d}", orig
            look = {"look": "shape"}
            mask = view.mask(o.get("source_observation_id")) if view else None
            if mask is not None:
                look.update(photo.cutout(view, mask), look="cutout")
                bad_depth = (o.get("depth_status") or "ok") != "ok"
                if photo.is_flat(spec["label"], spec["measured_height"]):
                    g = photo.flat_geometry(view, mask, spec["measured_height"])
                    if g and g["fill"] > 0.3:
                        spec.update(kind="box", size=g["size"], yaw=g["yaw_deg"], xy=g["xy"], geometry="mask_plane_flat")
                        look.update(look="top", texture=g["texture"])
                elif bad_depth:
                    g = photo.tall_geometry(view, mask)
                    if g:
                        spec.update(xy=g["xy"], geometry="mask_plane_round",
                                    **({"kind": "cylinder", "size": (g["width"] / 2, g["height"])}
                                       if spec["kind"] == "cylinder" else
                                       {"size": (g["width"], g["width"], g["height"])}))
            self.photos[spec["name"]] = look
            self.base.append(spec)

    def rename(self, name: str, label: str) -> dict:
        """Correct S3's label for an object (kept in <run>/twin_labels.json); rebuilds the twin."""
        label = " ".join(str(label).lower().split())
        if not label or len(label) > 40 or not all(ch.isalnum() or ch in " -" for ch in label):
            raise ValueError("use letters, digits, spaces or '-' (at most 40 characters)")
        with self.lock:
            spec = next((s for s in self.base if s["name"] == name), None)
            if spec is None:
                raise KeyError(f"no object {name!r}")
            try:
                overrides = json.loads(self._labels_file().read_text(encoding="utf-8"))
            except Exception:
                overrides = {}
            if label == spec["s3_label"]:
                overrides.pop(spec["source_name"], None)
            else:
                overrides[spec["source_name"]] = label
            self._labels_file().write_text(json.dumps(overrides, indent=2), encoding="utf-8")
            self._build_base()
            self.reset()
            return self.state()

    def _pick_agent_start(self) -> list:
        """Front edge of the objects; the y with clear straight lines to the most objects (S6 margin 3 cm)."""
        xs = [sp["xy"][0] - footprint_radius(sp) for sp in self.base]
        ys = [sp["xy"][1] for sp in self.base]
        x0 = max(DESK_X[0], min(xs) - 0.08)
        med = float(np.median(ys))

        def n_clear(start):
            k = 0
            for sp in self.base:
                if all(_seg_dist(o["xy"], start, sp["xy"]) > footprint_radius(o) + 0.05
                       for o in self.base if o is not sp):
                    k += 1
            return k

        cands = [(x0, y) for y in np.linspace(min(ys) - 0.1, max(ys) + 0.1, 13)]
        best = max(cands, key=lambda c: (n_clear(c), -abs(c[1] - med)))
        return [round(float(best[0]), 3), round(float(best[1]), 3)]

    def _action_cfg(self):
        """S6 settings for this twin. S6's code is unchanged; only its config differs:
        obstacles='all' makes every object except the target an exclusion zone (the team config lists only
        the laptop), and the agent starts in front of this table's objects."""
        a = self.pipe.cfg["action"]
        if not hasattr(self, "_config_exclusion"):
            self._config_exclusion = list(a.get("exclusion_labels", []))
        if self.planner:
            a["planner"] = self.planner
        if self.agent_start:
            a["agent_start"] = list(self.agent_start)
        if self.obstacles == "all":
            words = set()
            for sp in self.specs.values():
                for lab in [sp["label"], *sp["labels"]]:
                    words |= set(str(lab).replace("_", " ").split())
            a["exclusion_labels"] = sorted(words)
        else:
            a["exclusion_labels"] = list(self._config_exclusion)

    def set_obstacles(self, mode: str) -> dict:
        if mode not in ("all", "config"):
            raise ValueError("obstacles must be 'all' or 'config'")
        with self.lock:
            self.obstacles = mode
            self._action_cfg()
            return self.state()

    # ------------------------------------------------------------ state
    def reset(self):
        """Back to the table as recorded; a fresh pipeline (tracker and scene graph start empty)."""
        from src.integration.pipeline import Pipeline

        with self.lock:
            self.specs = {s["name"]: copy.deepcopy(s) for s in self.base}
            self.hidden: set[str] = set()
            shutil.rmtree(self.workdir, ignore_errors=True)
            self.pipe = Pipeline(self.workdir / "run", parser=self.parser_mode)
            self.specs = {s["name"]: copy.deepcopy(s) for s in self.base}
            self._action_cfg()
            self.k = 0
            self.t0 = 1.0e9
            self.log: list[dict] = []          # one entry per user action
            self.last_query: Optional[dict] = None
            self.last_frame: Optional[dict] = None
            self._step("Twin built from the recording", [])
            self._step("Twin built from the recording", [])   # 2 frames so S4 relations settle

    def _visible_specs(self) -> list:
        specs = [copy.deepcopy(s) for n, s in self.specs.items() if n not in self.hidden]
        for s in specs:
            if s["kind"] == "box" and s.get("geometry") == "mask_plane_flat":
                # A 5 mm source estimate falls below S2's 8 mm desk-plane margin. Give the
                # synthetic depth frame a resolvable top while keeping the visible twin unchanged.
                s["size"] = (*s["size"][:2], max(s["size"][2], 0.02))
                s["dropout"] = 0.0
        return specs

    def _render(self) -> Path:
        from src.preprocessing import mock_data

        d = self.workdir / "frames" / f"frame_{self.k:04d}"
        orig = (mock_data.OBJECTS, mock_data.CAMERA_XYZ, mock_data.CAMERA_RPY)
        try:
            mock_data.OBJECTS = self._visible_specs()
            mock_data.CAMERA_XYZ, mock_data.CAMERA_RPY = self.cam_xyz, self.cam_rpy
            mock_data.generate(d, seed=self.k, timestamp=self.t0 + self.k * FRAME_DT, profile="realsense")
        finally:
            mock_data.OBJECTS, mock_data.CAMERA_XYZ, mock_data.CAMERA_RPY = orig
        self.k += 1
        return d

    def _step(self, action: str, changes: list) -> dict:
        d = self._render()
        rec = self.pipe.process(d, use_source_ids=True)
        self.last_frame = {"dir": d, **rec}
        return rec

    def _settle(self, name: str, max_frames: int = 4) -> list:
        """Still frames after a slide; S6 reports MOVED once the object's speed has decayed (rest)."""
        recs = []
        for _ in range(max_frames):
            recs.append(self._step("settle", [name]))
            if any(e["event"] == "MOVED" and e["persistent_id"] == name for e in recs[-1]["events"]):
                break
        return recs

    def visible_fraction(self, name: str, xy: tuple) -> float:
        """Share of ``name``'s pixels the virtual camera would see at ``xy`` (1 = nothing in front of it)."""
        import tempfile

        from src.preprocessing import mock_data

        def area(specs):
            orig = (mock_data.OBJECTS, mock_data.CAMERA_XYZ, mock_data.CAMERA_RPY)
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    mock_data.OBJECTS = specs
                    mock_data.CAMERA_XYZ, mock_data.CAMERA_RPY = self.cam_xyz, self.cam_rpy
                    out = mock_data.generate(Path(tmp) / "f", seed=0, profile="realsense")
                finally:
                    mock_data.OBJECTS, mock_data.CAMERA_XYZ, mock_data.CAMERA_RPY = orig
                obs = json.loads((out / "observation.json").read_text(encoding="utf-8"))
                want = self.specs[name]["labels"]
                for det in obs["detections"]:
                    if det["labels"] == want:
                        return int((np.array(Image.open(out / det["mask"])) > 127).sum())
            return 0

        me = dict(copy.deepcopy(self.specs[name]), xy=tuple(xy))
        alone = area([me])
        if not alone:
            return 0.0
        others = [s for s in self._visible_specs() if s["name"] != name]
        return area(others + [me]) / alone

    def _record(self, action: str, recs: list, t_start: float):
        events = [f"{e['event']} {e['persistent_id']}" for r in recs for e in r["events"]]
        self.log.append({"action": action, "frames": [r["frame"] for r in recs], "events": events,
                         "seconds": round(time.perf_counter() - t_start, 2)})
        self.last_query = None

    # ------------------------------------------------------------ edits
    def _clamp(self, name: str, x: float, y: float) -> tuple[float, float]:
        r = footprint_radius(self.specs[name])
        return (min(max(x, DESK_X[0] + r), DESK_X[1] - r), min(max(y, DESK_Y[0] + r), DESK_Y[1] - r))

    def collisions(self, name: str, x: float, y: float) -> list[str]:
        """Visible objects whose footprint would overlap ``name`` placed at (x, y)."""
        r = footprint_radius(self.specs[name]) * 0.85
        hits = []
        for other, s in self.specs.items():
            if other == name or other in self.hidden:
                continue
            if math.dist((x, y), s["xy"]) < r + footprint_radius(s) * 0.85:
                hits.append(other)
        return hits

    def move(self, name: str, x: float, y: float) -> dict:
        with self.lock:
            if name not in self.specs:
                raise KeyError(f"no object {name!r}")
            if name in self.hidden:
                raise ValueError(f"{name} is hidden; show it first")
            t = time.perf_counter()
            x, y = self._clamp(name, float(x), float(y))
            hits = self.collisions(name, x, y)
            if hits:
                raise ValueError(f"{name} would overlap {', '.join(hits)}: pick a free spot on the desk")
            x0, y0 = self.specs[name]["xy"]
            n = max(1, math.ceil(math.dist((x0, y0), (x, y)) / MAX_STEP_M))
            recs = []
            for i in range(1, n + 1):
                self.specs[name]["xy"] = (x0 + (x - x0) * i / n, y0 + (y - y0) * i / n)
                recs.append(self._step("move", [name]))
            recs += self._settle(name)                      # still frames until S6 confirms the new rest pose
            self._record(f"Moved {name} {math.dist((x0, y0), (x, y)) * 100:.0f} cm", recs, t)
            return self.state()

    def rotate(self, name: str, degrees: float) -> dict:
        with self.lock:
            if name not in self.specs or name in self.hidden:
                raise ValueError(f"{name} is not on the desk")
            t = time.perf_counter()
            self.specs[name]["yaw"] = float(self.specs[name].get("yaw", 0.0)) + float(degrees)
            recs = [self._step("rotate", [name])]
            self._record(f"Turned {name} {degrees:+.0f}°", recs, t)
            return self.state()

    def hide(self, name: str) -> dict:
        with self.lock:
            if name not in self.specs:
                raise KeyError(f"no object {name!r}")
            t = time.perf_counter()
            self.hidden.add(name)
            recs = [self._step("hide", [name])]
            self._record(f"Hid {name}", recs, t)
            return self.state()

    def show(self, name: str) -> dict:
        with self.lock:
            if name not in self.specs:
                raise KeyError(f"no object {name!r}")
            hits = self.collisions(name, *self.specs[name]["xy"])
            if hits:
                raise ValueError(f"{name}'s spot is taken by {', '.join(hits)}: move that first")
            t = time.perf_counter()
            self.hidden.discard(name)
            recs = [self._step("show", [name])]
            self._record(f"Put {name} back", recs, t)
            return self.state()

    def wait(self, frames: int = 1) -> dict:
        """Let time pass (still frames): hidden objects age in S6's memory."""
        with self.lock:
            t = time.perf_counter()
            recs = [self._step("wait", []) for _ in range(max(1, int(frames)))]
            self._record(f"Waited {len(recs)} frame(s)", recs, t)
            return self.state()

    def set_planner(self, planner: str) -> dict:
        if planner not in ("straight", "detour"):
            raise ValueError("planner must be 'straight' or 'detour'")
        with self.lock:
            self.planner = planner
            self.pipe.cfg["action"]["planner"] = planner
            return self.state()

    def ask(self, question: str, viewpoint: str = None) -> dict:
        with self.lock:
            question = (question or "").strip()
            if not question:
                raise ValueError("type a question first")
            t = time.perf_counter()
            res = self.pipe.ask(question, viewpoint=viewpoint)
            res["seconds"] = round(time.perf_counter() - t, 2)
            res["parser"] = self.pipe.parser
            self.last_query = res
            return self.state()

    # ------------------------------------------------------------ presets (backup buttons)
    def _find(self, *words) -> Optional[str]:
        for n, s in self.specs.items():
            if any(w in s["label"] for w in words):
                return n
        return None

    def presets(self) -> list[dict]:
        out = []
        if self.demo_routes and any(n.get("state") == "observed" and not n.get("virtual")
                                    for n in self.pipe.graph["nodes"]):
            out.append({"id": "route", "title": "Clear robot route",
                        "question": "Go to a reachable object"})
        mug, book = self._find("mug", "cup"), self._find("book")
        laptop, glass = self._find("laptop"), self._find("glass", "bottle")
        if mug:
            out.append({"id": "slide", "title": f"Slide the {self.specs[mug]['label']}",
                        "question": f"Go to the {self.specs[mug]['label']}"})
        if book:
            out.append({"id": "hide", "title": f"Hide the {self.specs[book]['label']}",
                        "question": f"Go to the {self.specs[book]['label']}"})
        if laptop and (glass or mug):
            obj = glass or mug
            out.append({"id": "behind", "title": f"{self.specs[obj]['label'].capitalize()} past the laptop",
                        "question": f"Go to the {self.specs[obj]['label']}"})
        pick = self._block_pick()
        if pick:
            target, blocker = pick
            out.append({"id": "block", "title": f"Block the path with the {self.specs[blocker]['label']}",
                        "question": f"Go to the {self.specs[target]['label']}"})
        return out

    def _block_candidates(self) -> list:
        """(target, blocker) pairs for 'block the path', best first (target with a clear path, far away)."""
        if self.obstacles != "all":
            return []
        vis = [n for n in self.specs if n not in self.hidden]
        if len(vis) < 2:
            return []
        from src.planning.action import footprint_polygon, path_hits

        cfg = self.pipe.cfg["action"]
        agent = cfg["agent_start"]
        nodes = {n["id"]: n for n in self.pipe.graph["nodes"] if not n.get("virtual") and n.get("state") != "occluded"}

        def clear(n):       # S6's own zones and path check, as build_action_goal will do it
            if n not in nodes:
                return False
            zones = [{"object_id": o, "polygon": footprint_polygon(nd, cfg.get("exclusion_margin_m", 0.03) + 0.01)}
                     for o, nd in nodes.items() if o != n]
            return not path_hits([agent, nodes[n]["pose_map"][:2]], zones, cfg.get("step_m", 0.01))

        labels = [self.specs[n]["label"] for n in vis]
        unique = [n for n in vis if labels.count(self.specs[n]["label"]) == 1] or vis
        far = sorted(unique, key=lambda n: (not clear(n), -math.dist(agent, self.specs[n]["xy"])))
        pairs = []
        for t in far:
            for b in sorted((n for n in vis if n != t), key=lambda n: footprint_radius(self.specs[n])):
                pairs.append((t, b))
        return pairs

    def _block_pick(self):
        c = self._block_candidates()
        return c[0] if c else None

    def _demo_route_target(self) -> str:
        """Find a named, observed target whose S6 detour is collision free."""
        from src.planning.action import build_action_goal, simulate

        cfg = {**self.pipe.cfg["action"], "planner": "detour"}
        graph = self.pipe.graph
        observed = [n for n in graph["nodes"] if not n.get("virtual") and n.get("state") == "observed"
                    and n["id"] in self.specs and n["id"] not in self.hidden]
        counts = {label: sum(self.specs[n["id"]]["label"] == label for n in observed)
                  for label in {self.specs[n["id"]]["label"] for n in observed}}
        # A book makes the blocked-straight / safe-detour result easy to explain. Unique labels
        # make the spoken S5 query unambiguous; an ID is used when a class appears twice.
        observed.sort(key=lambda n: ("book" not in self.specs[n["id"]]["label"],
                                     counts[self.specs[n["id"]]["label"]] != 1, n["id"]))
        for node in observed:
            goal = build_action_goal({"target_id": node["id"], "verification_status": True}, graph, cfg)
            if goal["validated"] and simulate(goal, graph, cfg)["success"]:
                return node["id"]
        raise ValueError("No collision-free robot route is available. Move an obstacle or choose another recording.")

    def _block_spots(self, target: str, blocker: str) -> list:
        agent = self.pipe.cfg["action"]["agent_start"]
        tx, ty = self.specs[target]["xy"]
        r = footprint_radius(self.specs[blocker])
        L = math.dist(agent, (tx, ty)) or 1.0
        nx, ny = -(ty - agent[1]) / L, (tx - agent[0]) / L
        out = []
        for t in (0.5, 0.42, 0.58, 0.35, 0.65, 0.3, 0.72, 0.25, 0.8):
            for off in (0.0, 0.015, -0.015):
                x, y = agent[0] + (tx - agent[0]) * t + nx * off, agent[1] + (ty - agent[1]) * t + ny * off
                if math.dist((x, y), agent) > r + 0.06 and \
                        math.dist((x, y), (tx, ty)) > r + footprint_radius(self.specs[target]) + 0.03:
                    out.append((x, y))
        return out

    def _free_spot(self, name: str, candidates) -> tuple[float, float]:
        for x, y in candidates:
            x, y = self._clamp(name, x, y)
            if not self.collisions(name, x, y):
                return x, y
        raise ValueError(f"no free spot found for {name}")

    def _spot_past_laptop(self) -> tuple:
        """A free, visible spot for the glass (or mug) whose straight path from the agent crosses the laptop zone."""
        from src.planning.action import footprint_polygon, inside, path_hits

        name = self._find("glass", "bottle") or self._find("mug", "cup")
        lap_name = self._find("laptop")
        lap = self.specs[lap_name]
        node = next((n for n in self.pipe.graph["nodes"] if n["id"] == lap_name), None)
        if node is None:
            raise ValueError("the laptop is not in the scene graph right now")
        cfg = self.pipe.cfg["action"]
        # the same zone S6 will draw: S4's laptop node inflated by the configured margin (+2 cm so the
        # S2-measured glass position, a little off the twin position, still lands past the laptop)
        zone = [{"object_id": lap_name, "polygon": footprint_polygon(node, cfg.get("exclusion_margin_m", 0.03))}]
        wide = [{"object_id": lap_name, "polygon": footprint_polygon(node, cfg.get("exclusion_margin_m", 0.03) + 0.02)}]
        agent = cfg["agent_start"]
        lx, ly = node["pose_map"][:2]
        half = 0.5 * max(node["size"][:2])
        cands = []
        for r in (half + 0.08, half + 0.14, half + 0.2):
            for deg in range(-80, 81, 10):
                a = math.atan2(ly - agent[1], lx - agent[0]) + math.radians(deg)
                x, y = self._clamp(name, lx + r * math.cos(a), ly + r * math.sin(a))
                if inside((x, y), wide[0]["polygon"]) or self.collisions(name, x, y):
                    continue
                # robust crossing: the line must still cross the zone with the target 3 cm either side
                ends = [[x + dx, y + dy] for dx, dy in ((0, 0), (0.03, 0), (-0.03, 0), (0, 0.03), (0, -0.03))]
                if not all(path_hits([agent, e], zone, cfg.get("step_m", 0.01)) for e in ends):
                    continue
                cands.append((100 * r - abs(deg), x, y))   # prefer close to the laptop and off to its side
        if not cands:
            raise ValueError("no free spot past the laptop on this table")
        for _, x, y in sorted(cands)[:8]:
            if self.visible_fraction(name, (x, y)) >= 0.6:
                return name, x, y
        raise ValueError("every spot behind the laptop is hidden from the camera")

    def run_preset(self, pid: str) -> dict:
        with self.lock:
            p = {q["id"]: q for q in self.presets()}.get(pid)
            if not p:
                raise ValueError(f"preset {pid!r} is not available for this table")
            if pid == "route":
                target = self._demo_route_target()
                previous_planner, previous_query = self.planner, self.last_query
                self.planner = "detour"
                self._action_cfg()
                label = self.specs[target]["label"]
                unique = sum(s["label"] == label for n, s in self.specs.items() if n not in self.hidden) == 1
                p = {"question": f"Go to the {label}" if unique else f"Go to {target}"}
            elif pid == "slide":
                n = self._find("mug", "cup")
                x, y = self.specs[n]["xy"]
                spot = self._free_spot(n, [(x - 0.1, y - 0.12), (x - 0.1, y + 0.12), (x + 0.12, y - 0.1), (x - 0.15, y)])
                self.move(n, *spot)
            elif pid == "hide":
                n = self._find("book")
                if n not in self.hidden:
                    self.hide(n)
            elif pid == "behind":
                self.move(*self._spot_past_laptop())
            elif pid == "block":
                for target, blocker in self._block_candidates():
                    spots = [(x, y) for x, y in self._block_spots(target, blocker)
                             if not self.collisions(blocker, *self._clamp(blocker, x, y))]
                    if spots:
                        self.move(blocker, *spots[0])
                        p = {"question": f"Go to the {self.specs[target]['label']}"}
                        break
                else:
                    raise ValueError("no free spot on the robot's path for any object on this table")
            try:
                result = self.ask(p["question"])
            except Exception:
                if pid == "route":
                    self.planner, self.last_query = previous_planner, previous_query
                    self._action_cfg()
                raise
            if pid == "route" and (result["query"]["target"] != target or not result["query"]["validated"]
                                   or not result["query"]["simulation"]["success"]):
                self.planner, self.last_query = previous_planner, previous_query
                self._action_cfg()
                raise ValueError("S5 or S6 could not verify the demo route. Try a different target.")
            return result

    def _path_rule(self) -> dict:
        """The numbers behind S6's path choice, for the 'How S6 chose this path' panel."""
        a = self.pipe.cfg["action"]
        return {"planner": a.get("planner", "straight"), "zone_margin_m": a.get("exclusion_margin_m", 0.03),
                "clearance_m": a.get("clearance_m", 0.0), "grid_m": a.get("grid_m", 0.01),
                "workspace": a.get("workspace_bounds", [0.0, 1.4, -0.6, 0.6])}

    # ------------------------------------------------------------ view model for the web page
    def state(self) -> dict:
        with self.lock:
            graph = self.pipe.graph
            payload = {}
            if self.last_frame:
                f = self.pipe.out / "objects" / f"{self.last_frame['frame']}_objects.json"
                if f.exists():
                    payload = json.loads(f.read_text(encoding="utf-8"))
            measured = {o["persistent_id"]: o for o in payload.get("objects", [])}
            nodes = []
            for n in graph["nodes"]:
                if n.get("virtual"):
                    continue
                m = measured.get(n["id"], {})
                nodes.append({"id": n["id"], "label": n["names"][0]["text"] if n.get("names") else n["id"],
                              "pose": n["pose_map"], "size": n["size"], "yaw": n.get("yaw", 0.0),
                              "state": n.get("state"), "confidence": n.get("confidence"),
                              "depth_confidence": m.get("depth_confidence", n.get("depth_confidence")),
                              "depth_status": m.get("depth_status")})
            edges = [{"s": e["source"], "p": e["predicate"], "t": e["target"],
                      "distance_m": (e.get("evidence") or {}).get("distance_m")}
                     for e in graph["edges"] if e.get("end_time") is None]
            twin = [{"name": n, "label": s["label"], "kind": s["kind"], "xy": s["xy"], "size": s["size"],
                     "yaw": s.get("yaw", 0.0), "color": s["color"], "hidden": n in self.hidden,
                     "transparent": s["dropout"] > 0, "renamed_from": s.get("renamed_from"),
                     "geometry": s.get("geometry", "s2_box"), "from_frame": s.get("from_frame"),
                     "measured_height": s.get("measured_height"),
                     "look": self.photos.get(n, {}).get("look", "shape")} for n, s in self.specs.items()]
            frame = None
            if self.last_frame:
                d = self.last_frame["dir"]
                frame = {"name": self.last_frame["frame"], "timings_ms": self.last_frame["timings_ms"],
                         "rgb": _b64_jpeg(Image.open(d / "rgb.png")), "events": [
                             f"{e['event']} {e['persistent_id']}" for e in self.last_frame["events"]]}
            q = None
            if self.last_query:
                r, g = self.last_query["reasoning_result"], self.last_query["action_goal"]
                q = {"question": self.last_query["question"], "answer": r.get("final_answer"),
                     "robot_request": ("none" if r.get("answer_kind") == "list"
                                       else robot_visual_request(self.last_query["question"])),
                     "candidates": r.get("candidates"),
                     "verified": r.get("verification_status"), "answer_kind": r.get("answer_kind"),
                     "warnings": r.get("warnings", []),
                     "parsed": r.get("llm_parsed_query"), "parser": self.last_query.get("parser"),
                     "viewpoint": r.get("viewpoint"),
                     "target": g.get("target_object_id"), "validated": g.get("validated"),
                     "code": g.get("reason_code"), "reason": g.get("reason"), "path": g.get("path"),
                     "start": g.get("agent_start"), "goal_warnings": g.get("warnings", []),
                     "zones": [z["polygon"] for z in g.get("exclusion_zones", [])],
                     "zone_ids": [z.get("object_id") for z in g.get("exclusion_zones", [])],
                     "reachability": g.get("reachability"), "clearance_m": g.get("clearance_m"),
                     "target_pose": g.get("target_pose"), "path_rule": self._path_rule(),
                     "simulation": self.last_query.get("simulation"), "timings_ms": self.last_query.get("timings_ms"),
                     "seconds": self.last_query.get("seconds")}
            s = self.pipe.summary()
            return {"twin": twin, "nodes": nodes, "edges": edges, "frame": frame, "query": q,
                    "log": self.log[-30:], "presets": self.presets(),
                    "planner": self.pipe.cfg["action"]["planner"], "parser": self.pipe.parser,
                    "agent_start": self.pipe.cfg["action"]["agent_start"], "obstacles": self.obstacles,
                    "exclusion_labels": self.pipe.cfg["action"].get("exclusion_labels", []),
                    "n_frames": s["n_frames"], "mean_latency_ms": s["mean_latency_ms"],
                    "contract_errors": len(s["contract_errors"]),
                    "desk": {"x": DESK_X, "y": DESK_Y},
                    "camera": {"xyz": self.cam_xyz, "rpy": self.cam_rpy}}

    def source_info(self) -> dict:
        src = self.source
        camera_tf = src.get("camera_tf") or {}
        intrinsics = None
        intrinsics_file = src["frame_dir"] / "camera_intrinsics.yaml"
        if intrinsics_file.exists():
            from src.preprocessing.intrinsics import load_intrinsics

            intrinsics = load_intrinsics(intrinsics_file).to_dict()
        recorded_camera = {
            "T_map_camera": src.get("T_map_camera"), "intrinsics": intrinsics,
            "method": camera_tf.get("method"), "height_m": camera_tf.get("camera_height_m"),
            "pitch_deg": camera_tf.get("pitch_below_horizontal_deg"),
            # A desk plane gives height and pitch but cannot determine camera x/y/yaw.
            "horizontal_pose_known": bool(camera_tf.get("method") in ("bag_tf", "measured", "calibrated_tf")
                                          and src.get("T_map_camera")),
        }
        return {"name": src["name"], "frame": src["frame"], "run": src["run"].name, "photos": self.photos,
                "n_objects": len(src["objects"]), "removed": getattr(self, "removed", []),
                "rgb": _b64_jpeg(src["rgb"]) if src["rgb"] is not None else None,
                "cloud": src["cloud"], "recorded_camera": recorded_camera,
                "measured": [{"name": o.get("persistent_id") or o["object_id"], "label": o.get("semantic_label"),
                              "center": (o.get("box_map") or {}).get("center") or o.get("centroid_map")}
                             for o in src["objects"]]}

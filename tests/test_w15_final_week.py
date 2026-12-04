"""W15 final-week changes from the professor's comments on the platform demonstration.

S2  boxes follow the S3 mask; small objects with too few depth points are placed from the mask (the egg)
S3  the twin keeps every tracked object; the missing-object check says where an object was lost
S4  left / right from a person standing anywhere at the table (not the camera)
S5  "where was it before" is the last resting place, not a point the object passed through; 20-question check
"""

import json
import shutil

import numpy as np
import pytest
from PIL import Image

from src.integration.pipeline import Pipeline
from src.preprocessing import mock_data
from src.reasoning.verifier import find_side, viewer_frame, where_before


@pytest.fixture(scope="module")
def frame(tmp_path_factory):
    return mock_data.generate(tmp_path_factory.mktemp("f") / "frame_0000", seed=3, profile="zed_mini")


def _objects(pipe, rec):
    return json.loads((pipe.out / "objects" / f"{rec['frame']}_objects.json").read_text())


# ------------------------------------------------------------------ S2
def test_half_missing_depth_box_is_rebuilt_from_the_mask(frame, tmp_path):
    d = tmp_path / "frame_0001"
    shutil.copytree(frame, d)
    depth = np.load(d / "depth.npy")
    m = np.array(Image.open(d / "masks" / "det_0002.png")) > 127          # the book (0.22 x 0.15 m)
    half = m.copy()
    half[:, : int(np.median(np.nonzero(m)[1]))] = False
    depth[half] = 0.0                                                     # depth lost on half of the book
    np.save(d / "depth.npy", depth)
    pipe = Pipeline(tmp_path / "run", parser="rules")
    book = next(o for o in _objects(pipe, pipe.process(d))["objects"] if o["semantic_label"] == "book")
    chk = book["box_map"]["mask_check"]
    assert chk["refined"] and chk["iou_mask"] > chk["iou_depth"] + 0.1
    assert book["box_map"]["dimensions"][0] == pytest.approx(0.22, abs=0.02)
    assert chk["depth_box"]["dimensions"][0] < 0.18                       # what depth alone gave


def test_good_boxes_are_left_alone(frame, tmp_path):
    pipe = Pipeline(tmp_path / "run", parser="rules")
    for o in _objects(pipe, pipe.process(frame))["objects"]:
        assert not o["box_map"]["mask_check"]["refined"]


def test_sparse_object_is_placed_from_its_mask_not_dropped(frame, tmp_path):
    pipe = Pipeline(tmp_path / "run", parser="rules")
    pipe.s2_cfg["cleaning"]["min_points"] = 10 ** 9                       # every object now has "too few" points
    pay = _objects(pipe, pipe.process(frame))
    srcs = {o["semantic_label"]: o["geometry_source"] for o in pay["objects"]}
    assert "mug" in srcs and srcs["mug"].startswith("mask_plane")
    pipe2 = Pipeline(tmp_path / "run2", parser="rules")
    pipe2.s2_cfg["cleaning"]["min_points"] = 10 ** 9
    pipe2.s2_cfg["depth_reliability"]["sparse_mask_plane_fallback"] = False
    pay2 = _objects(pipe2, pipe2.process(frame))
    assert "mug" not in {o["semantic_label"] for o in pay2["objects"]}
    assert any(r.get("source_observation_id") for r in pay2["rejected"])   # rejected objects can be traced to S3


# ------------------------------------------------------------------ S3
@pytest.fixture(scope="module")
def run_two_frames(tmp_path_factory, frame):
    """A run where the book is visible only in the first frame."""
    root = tmp_path_factory.mktemp("run2f")
    f1 = root / "frames" / "frame_0001"
    shutil.copytree(frame, f1)
    obs = json.loads((f1 / "observation.json").read_text())
    obs["detections"] = [d for d in obs["detections"] if d["labels"][0] != "book"]
    (f1 / "observation.json").write_text(json.dumps(obs))
    pipe = Pipeline(root / "run", parser="rules")
    pipe.process(frame)
    pipe.process(f1)
    (pipe.out / "run_summary.json").write_text(json.dumps(pipe.summary()))
    return pipe.out


def test_twin_keeps_objects_missing_from_the_richest_frame(run_two_frames):
    from demo.twin.engine import load_run

    src = load_run(run_two_frames)
    labels = [o["semantic_label"] for o in src["objects"]]
    assert labels.count("book") == 1 and len(labels) == 5


def test_missing_object_check(run_two_frames):
    from src.evaluation.s3_missing_objects import analyse

    rows = {r["label"]: r for r in analyse(run_two_frames, expect=["egg", "mug"])}
    assert rows["book"]["s3_frames"] == 1 and rows["book"]["verdict"] == "OK"
    assert rows["egg"]["verdict"].startswith("not detected by S3")
    assert "mug" in rows and rows["mug"]["verdict"] == "OK"


# ------------------------------------------------------------------ S4
def _graph():
    node = lambda i, x, y: {"id": i, "names": [{"text": i.split("_")[0], "score": 1.0}], "pose_map": [x, y, 0.05], "size": [.05, .05, .05],
                            "state": "observed", "confidence": 0.9}
    return {"nodes": [node("laptop_01", 0.7, 0.0), node("mug_01", 0.5, 0.0), node("book_01", 0.9, 0.0)], "edges": []}


def test_left_and_right_follow_the_person_not_the_camera():
    g = _graph()
    front = find_side(g, "left_of", "laptop", "", "person:0.7,-0.9")      # looking along +y: +x is on the right
    back = find_side(g, "left_of", "laptop", "", "person:0.7,0.9")        # other side of the table: mirrored
    assert front["verification_status"] and front["target_id"] == "mug_01"
    assert back["verification_status"] and back["target_id"] == "book_01"
    assert "person at (0.70, -0.90)" in front["final_answer"]


def test_person_needs_a_position_and_lists_all_matches():
    g = _graph()
    assert not find_side(g, "left_of", "laptop", "", "person")["verification_status"]
    g["nodes"].append(dict(g["nodes"][1], id="cup_01", names=[{"text": "cup", "score": 1.0}], pose_map=[0.4, 0.1, 0.05]))
    r = find_side(g, "left_of", "laptop", "", "person:0.7,-0.9")
    assert r["answer_kind"] == "list" and set(r["candidates"]) == {"mug_01", "cup_01"}
    assert viewer_frame("person:0.7,-0.9")[2] == pytest.approx((1.0, 0.0))
    assert viewer_frame("human-right")[1] == viewer_frame("person:0.7,-1.22")[1]


# ------------------------------------------------------------------ S5
def test_where_before_skips_points_passed_while_moving():
    hist = [{"t": 0.0, "pose_map": [0.50, 0.0, 0.05]},       # rested here 5 s
            {"t": 5.0, "pose_map": [0.44, 0.0, 0.05]},       # carried (0.5 s)
            {"t": 5.5, "pose_map": [0.38, 0.0, 0.05]}]       # now
    g = {"nodes": [{"id": "mug_01", "names": [{"text": "mug", "score": 1.0}], "pose_map": [0.38, 0.0, 0.05], "pose_history": hist,
                    "state": "observed", "confidence": 0.9}], "edges": []}
    r = where_before(g, "mug")
    assert "x=0.50" in r["final_answer"]


def test_twenty_questions_rules_parser(run_two_frames, tmp_path):
    from src.evaluation.s5_model_compare import run

    rows, summary = run(run_two_frames, models=(), out=tmp_path)
    plain = next(s for s in summary if s["config"] == "rules" and s["wording"] == "plain")
    assert plain["questions"] == 20 and plain["correct"] >= 18 and plain["wrong_answers"] == 0

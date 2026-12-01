"""Unit tests for verifier.py and the parser clean-up (no running LLM needed). Run: python3 test_verifier.py"""

import copy
import json
import sys
import tempfile
import threading
from pathlib import Path

from query_parser import _fix_go_to, _normalize
from verifier import GraphError, filter_not_near, find_closest, find_nodes_by_name, has_edge, load_graph, locate

HERE = Path(__file__).parent
graph = load_graph(HERE / "sample_scene_graph.json")
s4_graph = load_graph(HERE / "s4_graph_frame_000.json")
TMP = Path(tempfile.mkdtemp())


def test_closest_free_chair():
    r = find_closest(graph, "scanner", "chair", only_free=True)
    assert r["verification_status"] and r["target_id"] == "chair_04"
    assert "0.65m" in r["computed_facts"]


def test_free_filter_skips_occupied_chair():
    assert find_closest(graph, "person", "chair")["target_id"] == "chair_02"
    assert find_closest(graph, "person", "chair", only_free=True)["target_id"] == "chair_01"


def test_wrong_llm_guess_is_corrected():
    guess = "chair_02"
    assert find_closest(graph, "scanner", "chair", only_free=True)["target_id"] != guess


def test_not_near_laptop():
    r = filter_not_near(graph, "chair", "laptop")
    assert not r["verification_status"] and "specify which" in r["final_answer"]


def test_all_candidates_blocked():
    r = filter_not_near(graph, "mug", "laptop")
    assert not r["verification_status"] and r["target_id"] is None


def test_object_is_never_compared_with_itself():
    r = filter_not_near(graph, "cup", "cup")
    assert not r["verification_status"]


def test_normalize_fixes_small_model_slips():
    slip = {"target": "cup", "reference": "laptop", "relations": [], "positive_constraints": [{"red": True}],
            "negative_constraints": [{"relation": "near", "object": "cup"}]}
    fixed = _normalize(slip)
    assert fixed["negative_constraints"][0]["object"] == "laptop" and fixed["reference"] == ""
    assert fixed["positive_constraints"] == ["red"]
    fixed = _normalize({"target": "chair", "reference": "laptop", "relations": ["not_near"]})
    assert fixed["negative_constraints"][0]["object"] == "laptop" and fixed["relations"] == []


def test_ended_edges_are_ignored():
    assert not has_edge(graph, "mug_01", "left_of", "laptop_01")
    assert has_edge(graph, "laptop_01", "left_of", "mug_01")


def test_locate_object():
    r = locate(graph, "mug")
    assert r["target_id"] == "mug_01" and "desk_01" in r["computed_facts"]


def test_unknown_object_is_not_guessed():
    assert not find_closest(graph, "banana", "chair")["verification_status"]
    assert not locate(graph, "banana")["verification_status"]


def test_occluded_object_gives_warning():
    assert locate(graph, "pen")["warnings"]


def test_name_match_uses_words_not_substrings():
    assert [n["id"] for n in find_nodes_by_name(graph, "book")] == ["book_01"]
    assert find_nodes_by_name(graph, "red mug")[0]["id"] == "mug_01"
    assert find_nodes_by_name(graph, "chairs")[0]["id"].startswith("chair")


def test_not_on_desk_checks_on_edges():
    r = filter_not_near(graph, "book", [{"relation": "on", "object": "desk"}])
    assert not r["verification_status"]


def test_closest_and_not_near_together():
    r = find_closest(graph, "scanner", "chair", only_free=True, negatives=[{"relation": "near", "object": "laptop"}])
    assert r["target_id"] == "chair_04"


def test_near_uses_distance_when_edge_is_missing():
    no_near = dict(graph, edges=[e for e in graph["edges"] if e["predicate"] != "near"])
    assert not filter_not_near(no_near, "mug", "laptop")["verification_status"]


def test_normalize_handles_strings_instead_of_lists():
    fixed = _normalize({"target": "mug", "reference": "", "relations": "closest_to",
                        "positive_constraints": "red", "negative_constraints": [{"near": "laptop"}]})
    assert fixed["relations"] == ["closest_to"] and fixed["positive_constraints"] == ["red"]
    assert fixed["negative_constraints"] == [{"relation": "near", "object": "laptop"}]
    fixed = _normalize({"target": "chair", "reference": "laptop", "relations": [],
                        "negative_constraints": [{"relation": "near", "object": "laptop"}]})
    assert fixed["reference"] == ""


def test_virtual_desk_is_not_a_closest_object():
    g = {"nodes": [
        {"id": "desk_01", "names": [{"text": "desk", "score": 1.0}], "pose_map": [0.6, 0.0, -0.02],
         "confidence": 1.0, "state": "static", "virtual": True},
        {"id": "book_01", "names": [{"text": "book", "score": 0.8}], "pose_map": [0.7, -0.26, 0.02], "confidence": 0.9},
        {"id": "mug_01", "names": [{"text": "mug", "score": 0.9}], "pose_map": [0.52, -0.02, 0.06], "confidence": 0.9},
    ], "edges": []}
    assert find_closest(g, "book")["target_id"] == "mug_01"
    assert find_closest(g, "book", "desk")["target_id"] == "desk_01"


def test_s4_graph_closest_and_locate():
    r = find_closest(s4_graph, "laptop")
    assert r["verification_status"] and r["target_id"] == "glass_0"
    r = locate(s4_graph, "multimeter")
    assert r["target_id"] == "multimeter_0" and "desk_01" in r["computed_facts"]


def test_s4_graph_ambiguous_name_requires_id():
    r = locate(s4_graph, "cup")
    assert not r["verification_status"] and "2 objects match" in r["computed_facts"]
    assert locate(s4_graph, "mug_0")["target_id"] == "mug_0"


def test_s4_graph_has_no_free_state_so_free_filter_says_cannot_determine():
    r = find_closest(s4_graph, "laptop", only_free=True)
    assert not r["verification_status"] and r["target_id"] is None


def test_missing_confidence_does_not_crash():
    broken = copy.deepcopy(s4_graph)
    for node in broken["nodes"]:
        node["confidence"] = None
    r = find_closest(broken, "laptop")
    assert r["verification_status"] and r["confidence"] == 0.0
    assert any("no confidence value" in w for w in r["warnings"])
    assert filter_not_near(broken, "book", [{"relation": "near", "object": "laptop"}])["verification_status"]


def test_missing_or_broken_graph_file_raises_graph_error():
    bad = TMP / "bad.json"
    bad.write_text("{not json")
    for path in (TMP / "missing.json", bad):
        try:
            load_graph(path)
        except GraphError:
            continue
        raise AssertionError(f"no GraphError for {path.name}")


def test_half_written_graph_file_is_retried():
    live = TMP / "live.json"
    live.write_text('{"nodes": [')
    threading.Timer(0.15, lambda: live.write_text(json.dumps(s4_graph))).start()
    assert len(load_graph(live)["nodes"]) == len(s4_graph["nodes"])


def test_go_to_command_makes_the_object_the_target():
    wrong = {"target": "", "reference": "mug", "relations": ["closest_to"], "positive_constraints": [],
             "negative_constraints": []}
    fixed = _fix_go_to("Go to the mug", dict(wrong, relations=list(wrong["relations"])))
    assert fixed["target"] == "mug" and fixed["reference"] == "" and fixed["relations"] == []
    right = {"target": "mug", "reference": "", "relations": [], "positive_constraints": [], "negative_constraints": []}
    assert _fix_go_to("Go to the mug", dict(right))["target"] == "mug"
    closest = {"target": "", "reference": "laptop", "relations": ["closest_to"], "positive_constraints": [],
               "negative_constraints": []}
    assert _fix_go_to("What is closest to the laptop?", dict(closest))["reference"] == "laptop"
    assert _fix_go_to("Go to the thing closest to the laptop", dict(closest))["reference"] == "laptop"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError:
                failed += 1
                print(f"FAIL {name}")
    sys.exit(1 if failed else 0)

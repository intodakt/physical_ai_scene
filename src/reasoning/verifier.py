"""Geometry verifier (S5): answers spatial questions from the scene graph with real 3D math.
Input: scene graph JSON from S4 (path from S5_GRAPH, default sample_scene_graph.json).
Output: dict with target_id, computed_facts, verification_status, final_answer, confidence, warnings.
"""

import json
import math
import os
import re
import time
from pathlib import Path

GRAPH_PATH = Path(os.environ.get("S5_GRAPH", Path(__file__).parent / "sample_scene_graph.json"))
LOW_CONFIDENCE = 0.6
NEAR_THRESHOLD = 0.3  # meters, same rule as S4's "near" edges
NEAR_WORDS = {"near", "next_to", "close_to", "beside", "by", "nearby"}
GRAPH_RELATIONS = {"on": "on", "on_top_of": "on", "under": "under", "below": "under", "beneath": "under",
                   "inside": "inside", "in": "inside", "within": "inside", "left_of": "left_of"}


class GraphError(Exception):
    pass


def load_graph(path=GRAPH_PATH, tries=5):
    """Reads S4's graph file. S4 rewrites it every second, so a half-written file is retried."""
    error = None
    for _ in range(tries):
        try:
            with open(path) as f:
                graph = json.load(f)
            break
        except FileNotFoundError:
            raise GraphError(f"graph file not found: {path}") from None
        except json.JSONDecodeError as e:
            error = e
            time.sleep(0.1)
    else:
        raise GraphError(f"graph file is not valid JSON: {path} ({error})")
    if not isinstance(graph, dict) or not graph.get("nodes"):
        raise GraphError(f"graph file has no nodes: {path}")
    return graph


def _words(text):
    # word match, not substring: "book" must not match "notebook computer"; "chairs" -> "chair"
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())]


def _name_score(node, query_words):
    scores = [n["score"] for n in node["names"] if set(query_words) <= set(_words(n["text"]))]
    return max(scores) if scores else 0.0


def find_nodes_by_name(graph, text):
    words = _words(text)
    if not words:
        return []
    identifier = "_".join(words)
    exact = [n for n in graph["nodes"] if identifier in
             {str(n.get("id", "")).lower(), str(n.get("persistent_object_id", "")).lower()}]
    if exact:
        return exact
    for query in (words, words[-1:]):  # "red mug" -> fall back to the last word "mug"
        matches = [n for n in graph["nodes"] if _name_score(n, query) > 0]
        if matches:
            return sorted(matches, key=lambda n: (_name_score(n, query), _conf(n) or 0), reverse=True)
    return []


def _conf(node):
    """Node confidence as a number, or None when S4 sent no value."""
    value = node.get("confidence")
    return value if isinstance(value, (int, float)) else None


def distance(a, b):
    return math.dist(a["pose_map"], b["pose_map"])


def is_active(edge):
    return edge.get("end_time") is None


def has_edge(graph, source_id, predicate, target_id):
    return any(
        is_active(e) and e["source"] == source_id and e["predicate"] == predicate and e["target"] == target_id
        for e in graph.get("edges", [])
    )


def fail(facts, reason):
    return {
        "target_id": None,
        "computed_facts": facts,
        "verification_status": False,
        "final_answer": f"Cannot determine: {reason}",
        "confidence": 0.0,
        "warnings": [],
    }


def _warnings(*nodes):
    out = []
    for n in nodes:
        if n.get("state") == "occluded":
            out.append(f"{n['id']} is occluded (last seen {n.get('last_seen')})")
        if _conf(n) is None:
            out.append(f"{n['id']} has no confidence value")
        elif _conf(n) < LOW_CONFIDENCE:
            out.append(f"{n['id']} has low confidence ({_conf(n)})")
    return out


def _ok(target, facts, answer, nodes, extra_warnings=()):
    return {
        "target_id": target["id"],
        "computed_facts": facts,
        "verification_status": True,
        "final_answer": answer,
        "confidence": round(min((_conf(n) for n in nodes if _conf(n) is not None), default=0.0), 2),
        "warnings": _warnings(*nodes) + list(extra_warnings),
    }


def locate(graph, target_text):
    matches = find_nodes_by_name(graph, target_text)
    if not matches:
        return fail(f"no node matches '{target_text}'", f"'{target_text}' is not in the scene graph.")
    if len(matches) != 1:
        return _ambiguous(target_text, matches)
    node = matches[0]
    x, y, z = node["pose_map"]
    support = next(
        (e["target"] for e in graph.get("edges", [])
         if is_active(e) and e["source"] == node["id"] and e["predicate"] == "on"),
        None,
    )
    place = f", on {support}" if support else ""
    return _ok(
        node,
        f"pose_map: [{x:.2f}, {y:.2f}, {z:.2f}]{place}",
        f"The {target_text} is {node['id']} at x={x:.2f}, y={y:.2f}, z={z:.2f} m{place}.",
        [node],
        [],
    )


def _ambiguous(text, matches):
    ids = ", ".join(n["id"] for n in matches)
    return fail(f"{len(matches)} objects match '{text}': {ids}",
                f"specify which {text} ({ids}).")


def _relation_name(relation):
    relation = str(relation or "near").lower().strip().replace(" ", "_")
    return "near" if relation in NEAR_WORDS else relation


def _breaks_rule(graph, node, relation, others):
    for o in others:
        if relation == "near":
            if (has_edge(graph, node["id"], "near", o["id"]) or has_edge(graph, o["id"], "near", node["id"])
                    or distance(node, o) < NEAR_THRESHOLD):
                return True
        elif has_edge(graph, node["id"], relation, o["id"]):
            return True
    return False


def _apply_negatives(graph, candidates, negatives):
    """Drops candidates that break a 'NOT <relation> <object>' rule. Returns (candidates, facts, warnings, error)."""
    predicates = {e["predicate"] for e in graph.get("edges", [])}
    facts, warnings = [], []
    for neg in negatives:
        relation, text = _relation_name(neg.get("relation")), str(neg.get("object", ""))
        excluded = find_nodes_by_name(graph, text)
        if not excluded:
            return [], facts, warnings, fail(f"no node matches '{text}'", f"'{text}' is not in the scene graph.")
        ids = {e["id"] for e in excluded}
        before = len(candidates)
        candidates = [c for c in candidates if c["id"] not in ids]
        if before and not candidates:
            return [], facts, warnings, fail(f"target and '{text}' match the same object",
                                             "the question compares an object with itself.")
        if relation != "near" and (relation not in GRAPH_RELATIONS.values() or relation not in predicates):
            return [], facts, warnings, fail(f"no evidence for 'not {relation} {text}'",
                                              f"the scene graph cannot verify 'not {relation} {text}'.")
        candidates = [c for c in candidates if not _breaks_rule(graph, c, relation, excluded)]
        facts.append(f"no active '{relation}' link to {', '.join(sorted(ids))}")
    return candidates, facts, warnings, None


def _as_negatives(negatives):
    return [{"relation": "near", "object": negatives}] if isinstance(negatives, str) else list(negatives)


def _rule_text(negatives):
    return " and ".join(f"NOT {_relation_name(n.get('relation')).replace('_', ' ')} the {n.get('object', '')}"
                        for n in negatives)


def find_closest(graph, reference_text, target_text="", only_free=False, negatives=()):
    refs = find_nodes_by_name(graph, reference_text)
    if not refs:
        return fail(f"no node matches reference '{reference_text}'", "the reference object is not in the scene graph.")
    if len(refs) != 1:
        return _ambiguous(reference_text, refs)
    ref = refs[0]
    # "what is closest to X?" compares real objects; virtual nodes (S4's desk plane) only when named
    pool = find_nodes_by_name(graph, target_text) if target_text else [n for n in graph["nodes"] if not n.get("virtual")]
    candidates = [c for c in pool if c["id"] != ref["id"]]
    if only_free:
        candidates = [c for c in candidates if c.get("state") == "free"]
    if not candidates:
        return fail(f"no candidates for '{target_text}'", "no matching objects in the scene graph.")

    negatives = _as_negatives(negatives)
    candidates, rule_facts, extra, error = _apply_negatives(graph, candidates, negatives)
    if error:
        return error
    if not candidates:
        return fail(f"all '{target_text}' candidates break: {_rule_text(negatives)}", "no object satisfies the constraint.")

    ranked = sorted(((c, distance(ref, c)) for c in candidates), key=lambda p: p[1])
    if len(ranked) > 1 and abs(ranked[0][1] - ranked[1][1]) < 0.01:
        return fail(f"closest objects are within 1 cm: {ranked[0][0]['id']}, {ranked[1][0]['id']}",
                    "the closest object is ambiguous at this precision.")
    best, best_dist = ranked[0]
    ranking = ", ".join(f"{c['id']} {d:.2f}m" for c, d in ranked[:3])
    rule = f" that is {_rule_text(negatives)}" if negatives else ""
    return _ok(
        best,
        "; ".join([f"distance to {ref['id']}: {ranking}"] + rule_facts),
        f"The closest {target_text or 'object'} to the {reference_text}{rule} is {best['id']}, "
        f"verified at {best_dist:.2f} meters.",
        [ref, best],
        extra,
    )


def find_near(graph, reference_text, target_text="", only_free=False, negatives=()):
    refs = find_nodes_by_name(graph, reference_text)
    if not refs:
        return fail(f"no node matches reference '{reference_text}'", "the reference object is not in the scene graph.")
    if len(refs) != 1:
        return _ambiguous(reference_text, refs)
    ref = refs[0]
    pool = find_nodes_by_name(graph, target_text) if target_text else [n for n in graph["nodes"] if not n.get("virtual")]
    candidates = [c for c in pool if c["id"] != ref["id"] and (not only_free or c.get("state") == "free")]
    candidates, facts, warnings, error = _apply_negatives(graph, candidates, _as_negatives(negatives))
    if error:
        return error
    hits = [(c, distance(c, ref)) for c in candidates if distance(c, ref) < NEAR_THRESHOLD]
    if not hits:
        ranked = sorted(((c, distance(c, ref)) for c in candidates), key=lambda item: item[1])
        nearest = f" Nearest is {ranked[0][0]['id']} at {ranked[0][1]:.2f} m." if ranked else ""
        result = fail(f"no '{target_text or 'object'}' is within {NEAR_THRESHOLD:.2f} m of {ref['id']};" + nearest,
                      f"nothing matching the question is near the {reference_text}.")
        result["final_answer"] = (f"No {target_text or 'object'} is within {NEAR_THRESHOLD:.2f} m of "
                                  f"{ref['id']}.{nearest}")
        result["answer_kind"] = "no_match"
        return result
    if len(hits) != 1:
        return _ambiguous(f"{target_text or 'object'} near {reference_text}", [c for c, _ in hits])
    node, dist = hits[0]
    return _ok(node, f"distance to {ref['id']}: {dist:.2f} m < {NEAR_THRESHOLD:.2f} m; " + "; ".join(facts),
               f"{node['id']} is near {ref['id']} ({dist:.2f} m).", [node, ref], warnings)


def filter_not_near(graph, target_text, negatives, only_free=False):
    """negatives: an object name ("laptop" = NOT near the laptop) or a list of {"relation", "object"}."""
    if not target_text:
        return fail("no target given", "the question does not say which object to find.")
    negatives = _as_negatives(negatives)
    candidates = find_nodes_by_name(graph, target_text)
    if only_free:
        candidates = [c for c in candidates if c.get("state") == "free"]
    if not candidates:
        return fail(f"no candidates for '{target_text}'", "no matching objects in the scene graph.")

    valid, rule_facts, extra, error = _apply_negatives(graph, candidates, negatives)
    if error:
        return error
    if not valid:
        return fail(f"all '{target_text}' candidates break: {_rule_text(negatives)}", "no object satisfies the constraint.")

    if len(valid) != 1:
        return _ambiguous(target_text, valid)
    chosen = valid[0]
    return _ok(
        chosen,
        f"'{chosen['id']}': " + "; ".join(rule_facts) if rule_facts else f"'{chosen['id']}' kept",
        f"{chosen['id']} is a {target_text} that is {_rule_text(negatives)}.",
        [chosen],
        extra,
    )


def graph_relation(relation):
    """'under' / 'below' -> 'under' etc.; None for distance relations (near, closest_to) and unknown words."""
    return GRAPH_RELATIONS.get(str(relation or "").lower().strip().replace(" ", "_"))


def find_related(graph, relation, reference_text, target_text=""):
    """Objects X with an active S4 edge (X, relation, reference): "What is under the mug?", "Which pen is inside the cup?"."""
    refs = find_nodes_by_name(graph, reference_text)
    if not refs:
        return fail(f"no node matches reference '{reference_text}'", "the reference object is not in the scene graph.")
    if len(refs) != 1:
        return _ambiguous(reference_text, refs)
    ref = refs[0]
    pool = find_nodes_by_name(graph, target_text) if target_text else [n for n in graph["nodes"] if n["id"] != ref["id"]]
    ids = {n["id"]: n for n in pool}
    hits = [(ids[e["source"]], e) for e in graph.get("edges", [])
            if is_active(e) and e["predicate"] == relation and e["target"] == ref["id"] and e["source"] in ids]
    if not hits:
        return fail(f"no active '{relation}' edge to {ref['id']}" + (f" from a '{target_text}'" if target_text else ""),
                    f"nothing is {relation.replace('_', ' ')} the {reference_text}.")
    if len(hits) != 1:
        return _ambiguous(f"{target_text or 'object'} {relation} {reference_text}", [n for n, _ in hits])
    best, edge = hits[0]
    evidence = ", ".join(f"{k}={v}" for k, v in (edge.get("evidence") or {}).items())
    return _ok(best, f"edge {best['id']} {relation} {ref['id']} ({evidence})",
               f"The {target_text or 'object'} {relation.replace('_', ' ')} the {reference_text} is {best['id']} ({evidence}).",
               [best, ref])


TABLE_CENTRE = (0.7, 0.0)        # map frame: middle of the desk (renderer desk 0.05..1.35 x -0.55..0.55 m)
SIDE_MARGIN_M = 0.08             # left / right only when the objects are this far apart sideways
HUMAN_SIDES = {"human-right": (0.7, -1.22), "human-left": (0.7, 1.22), "human-back": (-0.72, 0.0), "human-front": (2.02, 0.0)}


def viewer_frame(viewpoint):
    """Where a person stands and which way they look, from a viewpoint name (W15: left / right are a person's).

    ``human-right`` / ``-left`` / ``-back`` / ``-front``: a person at that side of the table, looking at its centre;
    ``person:x,y``: a person standing at map (x, y), looking at the table centre;
    ``person:x,y,yaw_deg``: the same, looking along yaw (0° = +x).
    Returns (origin, forward, right, description) or None. Right = forward turned 90° clockwise seen from above.
    """
    if not viewpoint:
        return None
    vp = str(viewpoint)
    if vp in HUMAN_SIDES:
        x, y = HUMAN_SIDES[vp]
        fx, fy = TABLE_CENTRE[0] - x, TABLE_CENTRE[1] - y
        name = vp.replace("human-", "human from ")
    elif vp.startswith("person:"):
        try:
            vals = [float(v) for v in vp[7:].split(",")]
        except ValueError:
            return None
        if len(vals) not in (2, 3) or not all(math.isfinite(v) for v in vals):
            return None
        x, y = vals[:2]
        if len(vals) == 3:
            fx, fy = math.cos(math.radians(vals[2])), math.sin(math.radians(vals[2]))
        else:
            fx, fy = TABLE_CENTRE[0] - x, TABLE_CENTRE[1] - y
        name = f"the person at ({x:.2f}, {y:.2f}) m"
    else:
        return None
    length = math.hypot(fx, fy)
    if length < 1e-6:
        return None
    forward = (fx / length, fy / length)
    return (x, y), forward, (forward[1], -forward[0]), name


def find_side(graph, side, reference_text, target_text, viewpoint):
    refs = find_nodes_by_name(graph, reference_text)
    if not refs:
        return fail(f"no node matches reference '{reference_text}'", "the reference object is not in the scene graph.")
    if len(refs) != 1:
        return _ambiguous(reference_text, refs)
    ref = refs[0]
    pool = find_nodes_by_name(graph, target_text) if target_text else [n for n in graph["nodes"] if not n.get("virtual")]
    candidates = [n for n in pool if n["id"] != ref["id"]]
    if viewpoint == "recorded-camera":
        # S4 left_of edges are camera optical-frame evidence, never map-frame evidence.
        if side == "left_of":
            hits = [(n, None) for n in candidates if has_edge(graph, n["id"], "left_of", ref["id"])]
        else:
            hits = [(n, None) for n in candidates if has_edge(graph, ref["id"], "left_of", n["id"])]
        frame = "recorded camera"
    elif viewer_frame(viewpoint) is not None:
        origin, forward, right, frame = viewer_frame(viewpoint)
        lateral = lambda n: (n["pose_map"][0] - origin[0]) * right[0] + (n["pose_map"][1] - origin[1]) * right[1]
        hits = [(n, lateral(n) - lateral(ref)) for n in candidates
                if (lateral(n) - lateral(ref) < -SIDE_MARGIN_M if side == "left_of" else lateral(n) - lateral(ref) > SIDE_MARGIN_M)]
    elif str(viewpoint).startswith("person"):
        return fail("the person's position is unknown", "place the person next to the table first.")
    else:
        return fail("left/right requires a viewpoint", "choose the recorded camera or a human approach view.")
    if not hits:
        res = fail(f"no '{target_text or 'object'}' is {side.replace('_', ' ')} {ref['id']} from {frame}",
                   f"nothing matching the question is {side.replace('_', ' ')} the {reference_text} from {frame}.")
        res["final_answer"] = f"Nothing is {side.replace('_', ' ')} the {reference_text} from {frame}."
        res["answer_kind"] = "no_match"
        return res
    if len(hits) != 1 and target_text:
        return _ambiguous(f"{target_text} {side} {reference_text} from {frame}", [n for n, _ in hits])
    if len(hits) != 1:
        # "What is left of the laptop?" names no object: every match is the answer, nearest one first
        hits.sort(key=lambda h: abs(h[1]) if h[1] is not None else 0.0)
        ids = ", ".join(n["id"] for n, _ in hits)
        res = _ok(hits[0][0], f"{len(hits)} objects {side} {ref['id']} from {frame}: {ids}",
                  f"{side.replace('_', ' ').capitalize()} the {reference_text} from {frame}: {ids}.",
                  [n for n, _ in hits] + [ref])
        res["answer_kind"] = "list"
        res["candidates"] = [n["id"] for n, _ in hits]
        return res
    node, delta = hits[0]
    evidence = f"lateral delta {delta:.2f} m" if delta is not None else "active S4 camera left_of edge"
    return _ok(node, f"{node['id']} {side} {ref['id']} from {frame}; {evidence}",
               f"{node['id']} is {side.replace('_', ' ')} {ref['id']} from {frame}.", [node, ref])


REST_S = 1.0     # a position held at least this long is a resting place (shorter: passing through)


def where_before(graph, target_text):
    """Temporal query "Where was the mug before?": previous resting place from S4's pose_history and ended edges."""
    matches = find_nodes_by_name(graph, target_text)
    if not matches:
        return fail(f"no node matches '{target_text}'", f"'{target_text}' is not in the scene graph.")
    if len(matches) != 1:
        return _ambiguous(target_text, matches)
    node = matches[0]
    hist = node.get("pose_history") or []
    ended = [e for e in graph.get("edges", []) if e.get("end_time") is not None and e["source"] == node["id"]
             and e["predicate"] in ("near", "on", "under", "inside")]
    ended_txt = "; ".join(f"was {e['predicate']} {e['target']} until t={e['end_time']}" for e in ended[-3:])
    now = node["pose_map"]
    if len(hist) >= 2:
        cur = hist[-1]
        # S4 adds an entry whenever the object moved > 2 cm, also while it is being carried. The place it was
        # "before" is the last one it stayed at for at least REST_S, not a point it passed through (W15 fix).
        prev = next((hist[i] for i in range(len(hist) - 2, -1, -1)
                     if float(hist[i + 1]["t"]) - float(hist[i]["t"]) >= REST_S), hist[0])
        moved = math.dist(prev["pose_map"], cur["pose_map"])
        px, py, pz = prev["pose_map"]
        facts = (f"pose_history: {len(hist)} positions; previous [{px:.2f}, {py:.2f}, {pz:.2f}] from t={prev['t']}, "
                 f"moved {moved:.2f} m at t={cur['t']}" + (f"; {ended_txt}" if ended_txt else ""))
        answer = (f"Before t={cur['t']}, {node['id']} was at x={px:.2f}, y={py:.2f}, z={pz:.2f} m; "
                  f"it moved {moved:.2f} m to x={now[0]:.2f}, y={now[1]:.2f}, z={now[2]:.2f} m.")
        return _ok(node, facts, answer, [node])
    if ended:
        return _ok(node, f"no move recorded; {ended_txt}",
                   f"{node['id']} has not moved, but its relations changed: {ended_txt}.", [node])
    first = hist[0]["t"] if hist else node.get("first_seen")
    return _ok(node, f"no move recorded since first seen (t={first})",
               f"{node['id']} has not moved since it was first seen (t={first}); it is at x={now[0]:.2f}, "
               f"y={now[1]:.2f}, z={now[2]:.2f} m.", [node])


if __name__ == "__main__":
    graph = load_graph()
    print(json.dumps(find_closest(graph, "scanner", "chair", only_free=True), indent=2))
    print(json.dumps(filter_not_near(graph, "chair", "laptop"), indent=2))
    print(json.dumps(locate(graph, "mug"), indent=2))

"""S5 pipeline: question -> local LLM parser -> geometry verifier -> verified answer (ReasoningResult).
Run: python3 main.py "Which free chair is closest to the lidar scanner?"   (short answer)
     python3 main.py --json "..."                                          (full ReasoningResult for S6)
"""

import json
import re
import sys

from query_parser import parse_query
from verifier import (NEAR_WORDS, GraphError, fail, filter_not_near, find_closest, find_near, find_related,
                      find_side, graph_relation, load_graph, locate, where_before)

TEMPORAL = re.compile(r"\b(before|previously|earlier|used to be|where was|where were|originally)\b", re.IGNORECASE)
MAX_ROUNDS = 2       # propose -> verify -> (correct -> verify)


def _normalise_question(question):
    """Correct a few unambiguous spatial-word typos before asking the parser."""
    question = re.sub(r"\b(?:clode|clsoe)\b", "close", question, flags=re.IGNORECASE)
    return re.sub(r"\bthats\b", "that is", question, flags=re.IGNORECASE)


def _repair_explicit_relation(question, parsed):
    """The explicit 'close to' phrase means NEAR, never a closest-object ranking."""
    parsed = dict(parsed)
    if re.search(r"\bclose\s+to\b", question, re.IGNORECASE) and parsed.get("reference"):
        relations = parsed.get("relations", [])
        parsed["relations"] = (["near"] if not relations else
                               ["near" if str(r).lower().replace(" ", "_") in
                                {"closest_to", "nearest_to", "nearest", "close_to"} else r for r in relations])
    if str(parsed.get("target", "")).lower() in {"item", "object", "thing", "something"}:
        parsed["target"] = ""
    return parsed


def _object_words(parsed):
    return [parsed.get("target", ""), parsed.get("reference", "")] + [str(n.get("object", "")) for n in parsed.get("negative_constraints", [])]


def _grounded(question, parsed):
    """A correction may only use object words that are in the question (no new objects invented)."""
    q = set(re.findall(r"[a-z0-9]+", question.lower()))
    return all(set(re.findall(r"[a-z0-9]+", w.lower())) <= q for w in _object_words(parsed) if w)


def _feedback(graph, parsed, result):
    names = sorted({n["names"][0]["text"] for n in graph["nodes"] if n.get("names")})
    return (f"Your JSON {json.dumps(parsed)} could not be verified: {result['computed_facts']}. "
            f"Objects in the scene: {', '.join(names)}. Re-read the question: put the object to find in \"target\" "
            f"and the object it is compared to in \"reference\". Use only words from the question. Reply with the JSON only.")


def _swap(parsed, question):
    if not parsed.get("target") or not parsed.get("reference"):
        return None
    q = _normalise_question(question).lower()
    if q.find(parsed["reference"].lower()) < 0 or q.find(parsed["target"].lower()) < 0:
        return None
    if q.find(parsed["reference"].lower()) > q.find(parsed["target"].lower()):
        return None
    out = dict(parsed, target=parsed["reference"], reference=parsed["target"])
    return out


def _question_viewpoint(question, viewpoint):
    if viewpoint:
        return viewpoint
    q = question.lower()
    if re.search(r"\b(?:from|in)\s+(?:the\s+)?(?:recorded\s+)?camera\s+view\b", q):
        return "recorded-camera"
    match = re.search(r"\bfrom\s+(?:the\s+)?(right|left|front|back)\s+(?:side\s+)?(?:of\s+the\s+table)?\b", q)
    if match:
        return f"human-{match.group(1)}"
    # "from the person's view" without a placed person: the verifier asks for the person's position
    if re.search(r"\b(?:from|for)\s+(?:the\s+)?person(?:'s)?\b", q):
        return "person"
    return None


def _parse_coverage(question, parsed):
    """Check explicit question words independently of the parser so omissions cannot become proofs."""
    q = _normalise_question(question).lower()
    relations = {str(r).lower().replace(" ", "_") for r in parsed.get("relations", [])}
    negatives = {str(n.get("relation", "")).lower().replace(" ", "_") for n in parsed.get("negative_constraints", [])}
    positives = {str(p).lower() for p in parsed.get("positive_constraints", [])}
    if re.search(r"\b(?:closest|nearest)\b", q) and not relations & {"closest_to", "nearest_to", "nearest"}:
        return "closest/nearest relation was omitted by the parser"
    for word, relation in (("left", "left_of"), ("right", "right_of")):
        if (re.search(rf"\b{word}\s+of\b", q) and
                not re.search(rf"\bnot\s+(?:the\s+)?{word}\s+of\b", q) and relation not in relations):
            return f"{word}-of relation was omitted by the parser"
    neg_match = re.search(r"\b(?:not|isn't|isnt)\s+(?:the\s+)?(near|next to|beside|under|on|inside|left of|right of)\b", q)
    if neg_match or re.search(r"\bfar\s+from\b", q):
        needed = {"next to": "near", "beside": "near", "left of": "left_of", "right of": "right_of"}.get(
            neg_match.group(1), neg_match.group(1)) if neg_match else "near"
        if needed not in negatives:
            return f"negative {needed} relation was omitted by the parser"
    elif re.search(r"\b(?:near|next to|beside|close to)\b", q) and not relations & NEAR_WORDS:
        return "near relation was omitted by the parser"
    for pattern, needed in ((r"\bunder\s+(?:the\s+|a\s+|an\s+)?[a-z]", "under"),
                            (r"\binside\s+(?:the\s+|a\s+|an\s+)?[a-z]", "inside"),
                            (r"\bon\s+(?:the\s+|a\s+|an\s+)?[a-z]", "on")):
        if re.search(pattern, q) and needed not in negatives and not any(graph_relation(r) == needed for r in relations):
            return f"{needed} relation was omitted by the parser"
    for word in ("free", "red", "blue", "green", "yellow", "black", "white", "orange", "purple", "brown", "pink"):
        if re.search(rf"\b{word}\b", q) and word not in positives:
            return f"{word} property was omitted by the parser"
    return None


def answer_question(question: str, viewpoint: str = None) -> dict:
    """Propose (LLM parse) -> verify (geometry on S4's graph) -> correct (re-ask with the verifier's reason, or swap
    target / reference) -> verify again. A correction is accepted only if it is verified and uses words from the
    question, so it can never invent an object; unknown objects are still refused."""
    normal_question = _normalise_question(question)
    parser_question = re.sub(r"\bfrom\s+(?:the\s+)?(?:right|left|front|back)\s+(?:side\s+)?(?:of\s+the\s+table)?\b",
                             "", normal_question, flags=re.IGNORECASE)
    parser_question = re.sub(r"\b(?:from|in)\s+(?:the\s+)?(?:recorded\s+)?camera\s+view\b",
                             "", parser_question, flags=re.IGNORECASE)
    parser_question = re.sub(r"\b(?:from|for)\s+(?:the\s+)?person(?:'s)?(?:\s+(?:point\s+of\s+)?view)?\b",
                             "", parser_question, flags=re.IGNORECASE)
    parsed = _repair_explicit_relation(normal_question, parse_query(parser_question))
    if "error" in parsed:
        result = fail(parsed["error"], "the question could not be parsed.")
        result["llm_parsed_query"] = parsed
        return result

    try:
        graph = load_graph()
    except GraphError as e:
        result = fail(str(e), "the scene graph from S4 is not available.")
        result["llm_parsed_query"] = parsed
        return result

    view = _question_viewpoint(question, viewpoint)
    initial_error = (None if _grounded(question, parsed) else
                     f"parser named an object absent from the question: {_object_words(parsed)}") or _parse_coverage(question, parsed)
    result = _verify(question, parsed, graph, view) if not initial_error else fail(
        initial_error, "the parsed query does not cover the question.")
    rounds = [{"parsed": parsed, "verified": result["verification_status"], "facts": result["computed_facts"]}]
    if not result["verification_status"] and len(rounds) < MAX_ROUNDS:
        candidates = []
        try:
            again = _repair_explicit_relation(normal_question,
                                              parse_query(parser_question, feedback=_feedback(graph, parsed, result)))
            if "error" not in again and again != parsed:
                candidates.append(("re-asked the parser with the verifier's reason", again))
        except TypeError:                     # a parser without feedback support (offline rules parser)
            pass
        swapped = _swap(parsed, parser_question)
        if swapped:
            candidates.append(("swapped target and reference", swapped))
        for how, cand in candidates:
            coverage = _parse_coverage(question, cand)
            if not _grounded(question, cand) or coverage:
                rounds.append({"parsed": cand, "verified": False,
                               "facts": f"rejected: {coverage or 'uses words not in the question'}"})
                continue
            second = _verify(question, cand, graph, view)
            rounds.append({"parsed": cand, "verified": second["verification_status"], "facts": second["computed_facts"]})
            if second["verification_status"]:
                second["warnings"].append(f"Corrected after verification ({how})")
                result, parsed = second, cand
                break
    result["llm_parsed_query"] = parsed
    result["verification_rounds"] = rounds
    result["viewpoint"] = view
    return result


def _verify(question, parsed, graph, viewpoint=None):
    target = parsed.get("target", "")
    reference = parsed.get("reference", "")
    negatives = parsed.get("negative_constraints", [])
    if any(str(n.get("relation", "")).lower().replace(" ", "_") in {"left_of", "right_of"} for n in negatives):
        return fail("negative left/right relation", "a negated side relation cannot be verified yet.")
    positives = [str(p).lower() for p in parsed.get("positive_constraints", [])]
    only_free = "free" in positives or re.search(r"\bfree\b", question.lower()) is not None

    relations = [str(r).lower().strip().replace(" ", "_") for r in parsed.get("relations", [])]
    valid_relations = {"closest_to", "nearest_to", "nearest", "left_of", "right_of", *NEAR_WORDS}
    unsupported = [r for r in relations if r not in valid_relations and not graph_relation(r)]
    if unsupported:
        return fail(f"unsupported relation: {', '.join(unsupported)}", "the stated relation cannot be verified.")
    if len(set(relations)) > 1:
        return fail(f"multiple relations: {', '.join(relations)}", "the combined relations cannot be verified yet.")
    unchecked = [p for p in positives if p != "free"]
    if unchecked:
        return fail(f"unsupported property: {', '.join(unchecked)}", "the stated property is not in the scene graph.")
    relation = relations[0] if relations else ""
    if relation and not reference:
        return fail(f"relation '{relation}' has no reference", "the relation has no reference object.")
    if TEMPORAL.search(question) and (target or reference):
        if relation or negatives or positives:
            return fail("temporal question has other conditions", "the combined time and spatial conditions cannot be verified yet.")
        result = where_before(graph, target or reference)
    elif relation in ("left_of", "right_of") and reference:
        if negatives:
            return fail("left/right with negative constraints", "the combined conditions cannot be verified yet.")
        result = find_side(graph, relation, reference, target, viewpoint)
    elif reference and relation in ("closest_to", "nearest_to", "nearest"):
        result = find_closest(graph, reference, target, only_free, negatives)
    elif reference and relation in NEAR_WORDS:
        result = find_near(graph, reference, target, only_free, negatives)
    elif reference and graph_relation(relation):
        if negatives:
            return fail("graph relation with negative constraints", "the combined conditions cannot be verified yet.")
        result = find_related(graph, graph_relation(relation), reference, target)
    elif reference:
        result = fail(f"reference '{reference}' has no supported relation", "the comparison is not clear.")
    elif negatives:
        result = filter_not_near(graph, target, negatives, only_free)
    elif target:
        result = locate(graph, target)
    else:
        result = fail("no target or reference found", "the question is not clear.")

    if result["verification_status"] and only_free:
        selected = next((n for n in graph["nodes"] if n["id"] == result["target_id"]), None)
        if selected is None or selected.get("state") != "free":
            return fail(f"{result['target_id']} has state {selected.get('state') if selected else 'unknown'}",
                        "the object is not verified as free.")
    return result


if __name__ == "__main__":
    args = sys.argv[1:]
    show_json = "--json" in args
    question = " ".join(a for a in args if a != "--json") or "Which free chair is closest to the lidar scanner?"
    result = answer_question(question)
    if show_json:
        print(f"Question: {question}\n")
        print(json.dumps(result, indent=2))
    else:
        print(result["final_answer"])
        for warning in result["warnings"]:
            print(f"  ! {warning}")

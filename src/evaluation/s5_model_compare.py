"""S5 — do bigger language models do better? 20 questions on the virtual table (W15 professor's question).

The same 20 questions are asked to every configuration on the same scene graph:

    rules          the offline rule parser + the geometry verifier (no language model)
    <model>        S5 as it runs in the demo: the model parses, the verifier checks on the S4 graph
    <model> alone  the model sees the scene graph in its prompt and answers directly, no verifier

Ground truth comes from the twin's own object positions (where the objects were placed), not from the
system's answers. Every question is asked twice: in plain template wording and in natural wording
("Which thing sits nearest to the book?"), where a parser has to understand the language. Question mix: 5 where-is, 4 closest-to, 3 unknown objects (must be refused), 4 left/right
from a person standing at the table, 2 where-was-it-before (after a move), 2 go-to.

    python -m src.evaluation.s5_model_compare                                   # rules only (no Ollama)
    python -m src.evaluation.s5_model_compare --models qwen2.5:3b qwen2.5:7b    # needs Ollama + the models
    python -m src.evaluation.s5_model_compare --run data/demo_store/runs/<recording> --models qwen2.5:3b llama3.1:8b

First download a model with ``ollama pull qwen2.5:7b``. Outputs (``eval/results/s5/model_compare/``):
``answers.csv`` (every question x configuration), ``summary.csv`` and ``summary.md``.
"""

from __future__ import annotations

import argparse
import math
import sys
import tempfile
import time
from pathlib import Path

from .common import RESULTS, write_csv

UNKNOWN = ["banana", "scissors", "stapler", "umbrella", "headphones"]
PERSON = "person:0.70,-0.95"          # a person standing at the side of the table, looking at its centre
POS_TOL_M = 0.05
OUT = RESULTS / "s5" / "model_compare"


def _lateral(xy, viewpoint):
    from ..reasoning.verifier import viewer_frame

    (ox, oy), _, right, _ = viewer_frame(viewpoint)
    return (xy[0] - ox) * right[0] + (xy[1] - oy) * right[1]


def move_two(twin) -> dict:
    """Slide two small objects 12 cm (for the where-was-it-before questions); returns {name: place before}."""
    specs = [s for n, s in twin.specs.items() if n not in twin.hidden]
    labels = [s["label"] for s in specs]
    small = [s for s in specs if labels.count(s["label"]) == 1 and "laptop" not in s["label"]]
    moved = {}
    for s in small:
        if len(moved) == 2:
            break
        before = tuple(s["xy"])
        for dx, dy in ((-0.12, 0), (0, 0.12), (0, -0.12), (0.12, 0)):
            x, y = twin._clamp(s["name"], before[0] + dx, before[1] + dy)
            if math.dist((x, y), before) > 0.08 and not twin.collisions(s["name"], x, y):
                twin.move(s["name"], x, y)
                moved[s["name"]] = before
                break
    return moved


def build_questions(twin, moved: dict | None = None) -> list[dict]:
    """20 questions with answers from the twin's placed positions (``spec['xy']``, after the moves)."""
    specs = [s for n, s in twin.specs.items() if n not in twin.hidden]
    labels = [s["label"] for s in specs]
    uniq = [s for s in specs if labels.count(s["label"]) == 1] or specs
    cyc = lambda seq, k: [seq[i % len(seq)] for i in range(k)]
    qs = []
    for s in cyc(uniq, 5):
        qs.append({"type": "where", "question": f"Where is the {s['label']}?", "expect": [s["name"]],
                   "paraphrase": f"Can you tell me where I left the {s['label']}?"})
    # closest-to: only where the nearest object is clearly nearest (>= 4 cm margin), never around a laptop,
    # whose measured centre moves with its open screen
    small = [s for s in uniq if "laptop" not in s["label"]] or uniq
    clear = []
    for s in small:
        others = sorted((o for o in specs if o is not s), key=lambda o: math.dist(o["xy"], s["xy"]))
        if len(others) == 1 or math.dist(others[1]["xy"], s["xy"]) - math.dist(others[0]["xy"], s["xy"]) >= 0.04:
            clear.append((s, others[0]))
    for s, near in cyc(clear or [(s, min((o for o in specs if o is not s), key=lambda o: math.dist(o["xy"], s["xy"])))
                                 for s in small], 4):
        qs.append({"type": "closest", "question": f"What is closest to the {s['label']}?", "expect": [near["name"]],
                   "paraphrase": f"Which thing sits nearest to the {s['label']}?"})
    for w in [u for u in UNKNOWN if u not in labels][:3]:
        qs.append({"type": "unknown", "question": f"Where is the {w}?", "expect": "REFUSE",
                   "paraphrase": f"Could you find my {w} on the table?"})
    for k, s in enumerate(cyc(uniq, 4)):
        side = "left" if k % 2 == 0 else "right"
        d0 = _lateral(s["xy"], PERSON)
        hits = [o["name"] for o in specs if o is not s and
                ((_lateral(o["xy"], PERSON) - d0 < -0.08) if side == "left" else (_lateral(o["xy"], PERSON) - d0 > 0.08))]
        qs.append({"type": "left_right", "question": f"What is {side} of the {s['label']}?", "expect": hits or "REFUSE",
                   "viewpoint": PERSON, "paraphrase": f"What do I see on the {side} side of the {s['label']}?"})
    for name, before in list((moved or {}).items())[:2]:
        lab = twin.specs[name]["label"]
        qs.append({"type": "before", "question": f"Where was the {lab} before?", "before_xy": before,
                   "paraphrase": f"Where did the {lab} sit earlier, before it was moved?"})
    for s in cyc(list(reversed(uniq)), 2):
        qs.append({"type": "go_to", "question": f"Go to the {s['label']}", "expect": [s["name"]],
                   "paraphrase": f"Please drive over to the {s['label']}."})
    return qs[:20]


def _pos(text):
    from .s5_query_eval import _pos_from_facts

    return _pos_from_facts(text)


def judge(q: dict, verified: bool, target, facts: str = "", answer: str = "", candidates=None) -> str:
    """correct | wrong | refused (refused = said it cannot answer when an answer existed)."""
    exp = q.get("expect")
    if exp == "REFUSE":
        return "correct" if not verified else "wrong"
    if not verified:
        return "refused"
    if q["type"] == "before":
        p = _pos(facts) or _pos(answer)
        return "correct" if p and math.dist(p, q["before_xy"]) <= POS_TOL_M else "wrong"
    if q["type"] == "left_right" and candidates:
        return "correct" if set(candidates) == set(exp) else "wrong"
    return "correct" if target in exp else "wrong"


def _llm_alone(question, graph, model, viewpoint=None):
    from .s5_query_eval import _llm_answer

    if viewpoint:
        question += " (left and right as seen by a person standing at x=0.70, y=-0.95 m, facing the table centre at x=0.70, y=0)"
    ans = _llm_answer(question, graph, with_graph=True, model=model)
    return ans not in ("", "NONE"), ans


def model_ready(model: str) -> str | None:
    """None if Ollama runs and has ``model``; else the reason (shown instead of misleading 'refused' rows)."""
    try:
        import ollama

        listed = ollama.list()
    except Exception:
        return "Ollama is not running (start the Ollama app, then try again)"
    items = listed.get("models", []) if isinstance(listed, dict) else getattr(listed, "models", [])
    names = {str(m.get("model") or m.get("name") if isinstance(m, dict) else getattr(m, "model", "")) for m in items}
    if model not in names and f"{model}:latest" not in names:
        return f"model {model} is not downloaded (run: ollama pull {model})"
    return None


def run(run_dir=None, models=(), out: Path = OUT) -> tuple[list, list]:
    from ..integration import s5_adapter
    from demo.twin.engine import Twin

    twin = Twin(run_dir, workdir=Path(tempfile.mkdtemp()) / "twin", parser="rules")
    qs = build_questions(twin, move_two(twin))
    graph = twin.pipe.graph
    configs = [("rules", "rules", None)] + [(m, "ollama", m) for m in models] + [(f"{m} alone", "alone", m) for m in models]
    rows = []
    qp = None
    skipped = {}
    for m in models:
        why = model_ready(m)
        if why:
            skipped[m] = why
            print(f"skipping {m}: {why}")
    configs = [c for c in configs if c[2] not in skipped]
    for name, kind, model in configs:
        if kind == "ollama":
            s5_adapter._load_s5()
            qp = sys.modules["query_parser"]
            qp.MODEL_NAME = model
        for wording, i, q in [(w, i, q) for w in ("plain", "paraphrased") for i, q in enumerate(qs, 1)]:
            text = q["question"] if wording == "plain" else q.get("paraphrase", q["question"])
            t = time.perf_counter()
            try:
                if kind == "alone":
                    verified, ans = _llm_alone(text, graph, model, q.get("viewpoint"))
                    target, facts, answer, cands = ans, "", ans, None
                    if q["type"] == "before":
                        facts = f"x={ans.split(',')[0]}, y={ans.split(',')[-1]}" if "," in ans else ""
                else:
                    r = s5_adapter.answer(text, graph, "ollama" if kind == "ollama" else "rules",
                                          viewpoint=q.get("viewpoint"))
                    verified, target, facts, answer = (bool(r.get("verification_status")), r.get("target_id"),
                                                       r.get("computed_facts", ""), r.get("final_answer", ""))
                    cands = r.get("candidates")
                verdict = judge(q, verified, target, facts, answer, cands)
            except Exception as e:                 # e.g. the model is not downloaded
                verified, target, answer, verdict = False, None, f"error: {e}", "error"
            rows.append({"config": name, "wording": wording, "n": i, "type": q["type"], "question": text,
                         "expected": "|".join(q["expect"]) if isinstance(q.get("expect"), list) else q.get("expect", "previous place"),
                         "answer": str(answer)[:160], "target": target, "verdict": verdict,
                         "seconds": round(time.perf_counter() - t, 2)})
    if qp is not None:
        qp.MODEL_NAME = "qwen2.5:3b"
    summary = []
    for name, _, _ in configs:
        for wording in ("plain", "paraphrased"):
            rs = [r for r in rows if r["config"] == name and r["wording"] == wording]
            summary.append({"config": name, "wording": wording, "questions": len(rs),
                            "correct": sum(r["verdict"] == "correct" for r in rs),
                            "wrong_answers": sum(r["verdict"] == "wrong" for r in rs),
                            "refused": sum(r["verdict"] == "refused" for r in rs),
                            "errors": sum(r["verdict"] == "error" for r in rs),
                            "mean_seconds": round(sum(r["seconds"] for r in rs) / max(1, len(rs)), 2)})
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "answers.csv", rows)
    write_csv(out / "summary.csv", summary)
    md = ["| Configuration | Wording | Correct / 20 | Wrong answers | Refused | Errors | Seconds per question |",
          "|---|---|---|---|---|---|---|"]
    md += [f"| {s['config']} | {s['wording']} | {s['correct']} | {s['wrong_answers']} | {s['refused']} | {s['errors']} | "
           f"{s['mean_seconds']} |" for s in summary]
    (out / "summary.md").write_text(f"Scene: {twin.source['name']}\n\n" + "\n".join(md) + "\n", encoding="utf-8")
    return rows, summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", default=None, help="pipeline run the twin is built from (default: newest recording)")
    ap.add_argument("--models", nargs="*", default=[], help="Ollama models, e.g. qwen2.5:3b qwen2.5:7b")
    a = ap.parse_args(argv)
    rows, summary = run(a.run, a.models)
    print(f"{'configuration':<22} {'wording':<12} correct  wrong  refused  errors  s/question")
    for s in summary:
        print(f"{s['config']:<22} {s['wording']:<12} {s['correct']:>4}/20 {s['wrong_answers']:>6} {s['refused']:>8} "
              f"{s['errors']:>7} {s['mean_seconds']:>10}")
    wrong = [r for r in rows if r["verdict"] in ("wrong", "refused", "error")]
    if wrong:
        print("\nnot correct:")
        for r in wrong[:30]:
            print(f"  [{r['config']} · {r['wording']}] {r['question']} -> {r['answer'][:90]} ({r['verdict']}; expected {r['expected']})")
    print(f"\n-> {OUT}")


if __name__ == "__main__":
    main()

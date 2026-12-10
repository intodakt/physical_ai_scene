"""S4 — five left/right questions from different sides of the table, in the digital twin (signed task, W15).

On / under come from gravity (the desk normal) and are the same for every viewer. Left / right depend on where a
person stands: the person looks at the table centre, and "right" is 90° clockwise from that direction (seen from
above). This script puts the person at five places around the table, asks one left/right question at each, and
compares S5's verified answer with the answer computed from the twin's object positions.

    python -m src.evaluation.s4_left_right_tests --run data/demo_store/runs/final_static_1

Output: ``eval/results/s4/left_right_5_tests.csv`` (side, person position, question, expected, actual, status) and
the same table on screen.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from .common import RESULTS, write_csv

SIDES = [("front edge", 0.70, -0.95), ("back edge", 0.70, 0.95), ("camera end", -0.35, 0.0),
         ("far end", 1.75, 0.0), ("front-right corner", 1.4, -0.9)]
MARGIN = 0.08
COLS = ["test", "side", "person_xy", "question", "expected", "actual", "status", "answer"]


def _expected(specs, ref, side, vp):
    from ..reasoning.verifier import viewer_frame

    (ox, oy), _, right, _ = viewer_frame(vp)
    lat = lambda s: (s["xy"][0] - ox) * right[0] + (s["xy"][1] - oy) * right[1]
    d0 = lat(ref)
    return sorted(s["name"] for s in specs if s is not ref and
                  ((lat(s) - d0 < -MARGIN) if side == "left" else (lat(s) - d0 > MARGIN)))


def run(run_dir, out: Path | None = None) -> list[dict]:
    from demo.twin.engine import Twin

    twin = Twin(run_dir, workdir=Path(tempfile.mkdtemp()) / "twin", parser="rules")
    specs = [s for n, s in twin.specs.items() if n not in twin.hidden]
    labels = [s["label"] for s in specs]
    refs = [s for s in specs if labels.count(s["label"]) == 1] or specs
    rows = []
    for k, (side_name, x, y) in enumerate(SIDES):
        vp = f"person:{x},{y}"
        ref = refs[k % len(refs)]
        side = "left" if k % 2 == 0 else "right"
        exp = _expected(specs, ref, side, vp)
        if not exp:                                   # prefer a question with a non-empty answer
            side = "right" if side == "left" else "left"
            exp = _expected(specs, ref, side, vp)
        q = f"What is {side} of the {ref['label']}?"
        r = twin.ask(q, viewpoint=vp)["query"]
        actual = sorted(r.get("candidates") or ([r["target"]] if r.get("verified") and r.get("target") else []))
        ok = actual == exp if exp else (not r.get("verified"))
        rows.append({"test": k + 1, "side": side_name, "person_xy": f"({x:.2f}, {y:.2f})", "question": q,
                     "expected": ", ".join(exp) or "nothing", "actual": ", ".join(actual) or "nothing",
                     "status": "PASS" if ok else "FAIL", "answer": r.get("answer")})
    out = out or RESULTS / "s4" / "left_right_5_tests.csv"
    write_csv(out, rows, COLS)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", default=None, help="pipeline run of the recording (default: newest)")
    a = ap.parse_args(argv)
    rows = run(a.run)
    for r in rows:
        print(f"{r['test']}  {r['side']:<19} {r['question']:<34} expected: {r['expected']:<40} {r['status']}")
    print(f"\n{sum(r['status'] == 'PASS' for r in rows)}/5 passed -> {RESULTS / 's4' / 'left_right_5_tests.csv'}")


if __name__ == "__main__":
    main()

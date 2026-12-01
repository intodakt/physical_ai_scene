"""Measure S4 position and S5 identity after controlled moves in Scene Studio.

The target coordinates are the twin's commanded positions. This is a closed-loop
synthetic test seeded by a recording, not tape-measured accuracy on a real desk.

    python -m src.evaluation.twin_move_eval --run data/demo_store/runs/my_old_recording \
        --out eval/results/s5/twin_moves_v2
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import tempfile
from pathlib import Path

import numpy as np

from demo.twin.engine import Twin, default_run

FIELDS = ("object_id", "label", "phase", "trial", "query", "commanded_x_m", "commanded_y_m",
          "measured_x_m", "measured_y_m", "xy_error_cm", "displacement_cm", "s4_observed",
          "s5_target", "s5_verified", "identity_correct", "within_5cm")


def _spot(twin: Twin, name: str, radii: tuple[float, ...], minimum: float) -> tuple[float, float]:
    x0, y0 = twin.specs[name]["xy"]
    for radius in radii:
        for degrees in range(0, 360, 15):
            a = math.radians(degrees)
            x, y = twin._clamp(name, x0 + radius * math.cos(a), y0 + radius * math.sin(a))
            if math.dist((x, y), (x0, y0)) >= minimum and not twin.collisions(name, x, y):
                return x, y
    raise ValueError(f"No free spot at least {minimum * 100:.0f} cm from {name}; rearrange this recording first")


def _measure(twin: Twin, name: str, phase: str, trial: str, displacement_cm: float) -> dict:
    state = twin.ask(f"Where is {name}?")
    spec = twin.specs[name]
    node = next((n for n in state["nodes"] if n["id"] == name and n["state"] == "observed"), None)
    truth = spec["xy"]
    measured = node["pose"][:2] if node else None
    error = math.dist(truth, measured) * 100 if measured else None
    query = state["query"]
    return {"object_id": name, "label": spec["label"], "phase": phase, "trial": trial,
            "query": f"Where is {name}?", "commanded_x_m": round(truth[0], 4),
            "commanded_y_m": round(truth[1], 4),
            "measured_x_m": round(measured[0], 4) if measured else None,
            "measured_y_m": round(measured[1], 4) if measured else None,
            "xy_error_cm": round(error, 2) if error is not None else None,
            "displacement_cm": round(displacement_cm, 1), "s4_observed": node is not None,
            "s5_target": query["target"], "s5_verified": bool(query["verified"]),
            "identity_correct": bool(query["verified"] and query["target"] == name),
            "within_5cm": error is not None and error <= 5.0}


def summarize(rows: list[dict]) -> dict:
    result = {}
    for phase in ("baseline", "moved", "near", "far"):
        group = [r for r in rows if r["phase"] == phase or
                 (phase in ("near", "far") and r["trial"] == phase)]
        errors = [r["xy_error_cm"] for r in group if r["xy_error_cm"] is not None]
        result[phase] = {"cases": len(group), "s4_observed": sum(r["s4_observed"] for r in group),
                         "s5_identity_correct": sum(r["identity_correct"] for r in group),
                         "within_5cm": sum(r["within_5cm"] for r in group),
                         "median_xy_error_cm": round(float(np.median(errors)), 2) if errors else None,
                         "p95_xy_error_cm": round(float(np.percentile(errors, 95)), 2) if errors else None,
                         "max_xy_error_cm": round(max(errors), 2) if errors else None}
    return result


def evaluate(run: str | Path, out: str | Path, names: list[str] | None = None,
             parser: str = "rules") -> dict:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="s5-twin-move-") as tmp:
        twin = Twin(run, workdir=Path(tmp) / "twin", parser=parser)
        targets = names or list(twin.specs)
        unknown = set(targets) - set(twin.specs)
        if unknown:
            raise ValueError(f"Unknown objects: {', '.join(sorted(unknown))}")
        rows = []
        for name in targets:
            twin.reset()  # each move has the same initial table and tracker history
            rows.append(_measure(twin, name, "baseline", "baseline", 0.0))
            original = twin.specs[name]["xy"]
            for trial, radii, minimum in (("near", (0.16, 0.24, 0.32, 0.42), 0.08),
                                          ("far", (0.45, 0.60, 0.75, 0.90), 0.35)):
                if trial == "far":
                    twin.reset()
                spot = _spot(twin, name, radii, minimum)
                twin.move(name, *spot)
                rows.append(_measure(twin, name, "moved", trial, math.dist(original, spot) * 100))
    with (out / "cases.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    fingerprint = hashlib.sha256((Path(run) / "run_summary.json").read_bytes()).hexdigest()
    report = {"run": str(Path(run)), "source_run_summary_sha256": fingerprint,
              "method": "recording-seeded rendered twin",
              "ground_truth": "commanded twin XY; not real-world tape measurements",
              "parser": twin.pipe.parser, "threshold_cm": 5.0, "summary": summarize(rows), "cases": rows}
    (out / "report.json").write_text(json.dumps({k: v for k, v in report.items() if k != "cases"}, indent=2) + "\n",
                                     encoding="utf-8")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path, default=default_run())
    ap.add_argument("--out", type=Path, default=Path("eval/results/s5/twin_moves_v2"))
    ap.add_argument("--objects", nargs="+", help="object IDs to measure (default: all)")
    ap.add_argument("--parser", choices=("rules", "ollama", "auto"), default="rules")
    args = ap.parse_args(argv)
    report = evaluate(args.run, args.out, args.objects, parser=args.parser)
    print(json.dumps(report["summary"], indent=2))
    print(f"Cases: {args.out / 'cases.csv'}\nReport: {args.out / 'report.json'}")


if __name__ == "__main__":
    main()

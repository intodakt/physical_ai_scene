"""S3 / S2 — where does an object get lost? (W15 feedback: the egg was visible but missing from the twin.)

For one pipeline run, every object goes through three gates:

    S3 detected   a detection with that label in observation.json (YOLO-World box + SAM mask)
    S2 placed     the detection became a 3D object (else S2's reason is listed, e.g. "only 12 valid 3D points")
    in the twin   the object is in the frame the twin starts from, or was tracked in another frame

    python -m src.evaluation.s3_missing_objects --run data/demo_store/runs/<recording>
    python -m src.evaluation.s3_missing_objects --run <run> --expect egg mug book "water bottle"

``--expect`` lists what is really on the table; an expected object S3 never detected is reported as
"not detected by S3" (try another prompt or alias, e.g. "white egg"). Output: a table on screen and
``eval/results/s3/missing_objects_<run>.csv``.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from .common import RESULTS, ROOT, write_csv

COLS = ["label", "s3_frames", "s2_frames", "frames_total", "best_score", "s2_reasons", "in_twin", "verdict"]


def _abs(p) -> Path:
    from demo.twin.engine import local_path

    return local_path(p)


def _words(label: str) -> set:
    return set(str(label).lower().replace("_", " ").split())


def analyse(run_dir: str | Path, expect: list | None = None) -> list[dict]:
    run_dir = Path(run_dir)
    summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    frames = summary.get("frames") or []
    if not frames:
        raise ValueError(f"{run_dir}: the run has no processed frames")
    s3, s2, score, reasons = Counter(), Counter(), defaultdict(float), defaultdict(Counter)
    for f in frames:
        obs_path = _abs(f.get("observation") or Path(f["frame_dir"]) / "observation.json")
        if obs_path.exists():
            dets = json.loads(obs_path.read_text(encoding="utf-8")).get("detections", [])
            for lab in {(d.get("labels") or [d.get("label", "unknown")])[0] for d in dets}:
                s3[lab] += 1
            for d in dets:
                lab = (d.get("labels") or [d.get("label", "unknown")])[0]
                score[lab] = max(score[lab], float(d.get("detector_score") or d.get("score") or 0.0))
        objs = run_dir / "objects" / f"{f['frame']}_objects.json"
        if objs.exists():
            payload = json.loads(objs.read_text(encoding="utf-8"))
            for lab in {o.get("semantic_label") for o in payload.get("objects", [])}:
                s2[lab] += 1
            for r in payload.get("rejected", []):
                reasons[r.get("semantic_label", "?")][r.get("reason", "?").split(" (")[0]] += 1
    try:
        from demo.twin.engine import load_run

        twin_labels = Counter(o.get("semantic_label") for o in load_run(run_dir)["objects"])
    except Exception:
        twin_labels = Counter()
    rows = []
    for lab in sorted(set(s3) | set(s2) | set(reasons)):
        why = "; ".join(f"{k} ×{n}" for k, n in reasons[lab].most_common(3))
        if twin_labels[lab]:
            verdict = "OK"
        elif s2[lab]:
            verdict = "placed by S2 but not in the twin"
        elif s3[lab]:
            verdict = "detected by S3, rejected by S2"
        else:
            verdict = "not detected by S3"
        rows.append({"label": lab, "s3_frames": s3[lab], "s2_frames": s2[lab], "frames_total": len(frames),
                     "best_score": round(score[lab], 3), "s2_reasons": why, "in_twin": twin_labels[lab], "verdict": verdict})
    for want in expect or []:
        if not any(_words(want) <= _words(r["label"]) or _words(r["label"]) <= _words(want) for r in rows):
            rows.append({"label": want, "s3_frames": 0, "s2_frames": 0, "frames_total": len(frames), "best_score": 0.0,
                         "s2_reasons": "", "in_twin": 0, "verdict": "not detected by S3 (check the prompt / aliases)"})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True, help="pipeline run folder (has run_summary.json)")
    ap.add_argument("--expect", nargs="*", default=[], help="objects that are really on the table")
    a = ap.parse_args(argv)
    rows = analyse(a.run, a.expect)
    out = RESULTS / "s3" / f"missing_objects_{Path(a.run).name}.csv"
    write_csv(out, rows, COLS)
    w = max([len(r["label"]) for r in rows] + [5])
    print(f"{'object':<{w}}  S3  S2  twin  verdict")
    for r in rows:
        print(f"{r['label']:<{w}}  {r['s3_frames']:>2}  {r['s2_frames']:>2}  {r['in_twin']:>4}  {r['verdict']}"
              + (f"  ({r['s2_reasons']})" if r["s2_reasons"] and r["verdict"] != "OK" else ""))
    print(f"\n{len(rows)} objects, {sum(r['verdict'] == 'OK' for r in rows)} in the twin -> {out}")
    return rows


if __name__ == "__main__":
    main()

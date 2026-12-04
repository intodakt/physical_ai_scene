# S7 bug report: bugs found while integrating the pipeline

S7's job is to keep the seven modules working together. These are the bugs found during integration,
evaluation and demo rehearsals, the cause of each, and how it was fixed. Dates and commits are from the
Git history of `intodakt/physical_ai_scene`.

| # | Date | Symptom (what we saw) | Root cause | Fix | Commit / PR | Guarded by |
|---|---|---|---|---|---|---|
| 1 | 16 Oct | S2 could not start after S3 reorganised its folder | S2 imported S3's contract and pipeline from the old paths | Paths updated; S3 got a README for its layout | `af2299d` | `tests/test_s2_s3_interface.py` |
| 2 | 16 Oct | "What is closest to the laptop?" answered **the desk** | S5 searched every graph node, including the virtual desk-plane node | Closest-object queries skip virtual nodes unless the desk is named | `af2299d` | S5 verifier tests |
| 3 | 16 Oct | Rotated objects got a square safety zone that was too big or too small | S4 did not export the box rotation (yaw), so S6 could not rotate the footprint | S4 exports yaw; S6 zones are the yaw-rotated footprint | `af2299d` | `tests/test_s6_tracking_planning.py` |
| 4 | 16 Oct | S5 crashed on some graphs | Empty `confidence` values and a broken graph file were not handled | Missing confidence handled; a clear error for an unreadable graph | `927638a` | `src/reasoning/test_verifier.py` |
| 5 | 26 Oct | Importing a real ZED bag exported **0 frames** ("no synchronized RGB/depth pair") | Real bags carry two clocks (camera stamp and recorder time); S3's stamps were compared with the wrong one | Every pair keeps both clocks; the import picks the clock that matches S3, else pairs by order with a warning | `69cf76e` | `tests/test_demo_replay.py` |
| 6 | 30 Oct | "Go to the mug" was not understood | The parser did not read "go to the X" as a target | Parser rule added | PR #6 | S5 tests |
| 7 | Nov (W9) | Every frame took about 757 ms; S2 was ~97 % of it | Slow steps in S2: NaN-median with masked arrays, spike filter computed twice, RGB quality on the whole image, rectangle search on every point | Sorting-based median, one residual pass, mask bounding box only, rectangle search on the convex hull: about 1.8× faster, same results |  PR #10, PR #13 (latency log) | latency CSV per run |
| 8 | Nov (W9) | Relations switched on and off between frames (16 flickering edges) | Without persistent IDs and without hysteresis, small noise changed the graph | S6 IDs into S4; NEAR starts < 0.30 m and ends only > 0.35 m | PR #19 | `tests/test_w12_s4.py` |
| 9 | 26 Nov | Objects in imported recordings **floated ~0.6 m above the desk** with huge tilted boxes | The bags carry no camera pose; the configured placeholder (0.80 m, 29°) was used | Camera height and tilt measured from the desk plane on import (`--camera-tf auto`) | `b443d24` (PR #24) | `tests/test_twin.py` |
| 10 | 27 Nov | Phones and books in the twin were a few cm long | On the dark glossy desk most objects return little depth, so S2's boxes were partial | Twin footprints from the real image and mask | `5edd5d9` (PR #25) | `tests/test_twin.py` |
| 11 | 1 Dec | Twin objects changed names after a move; thin objects disappeared | The twin did not keep the source identity; thin objects fell below S2's desk margin | Identity kept; thin objects given a measurable top | `4b96ce0` | `tests/test_twin.py` |
| 12 | W13 | "Find an object that is not near the laptop" was refused | No class named → no candidates | Every real object is a candidate when no class is named | PR #22 (open) | new test in PR #22 |
| 13 | W13 | "before it moved" was read as an object called `moved` | Offline parser kept time clauses | Time clauses removed before parsing | PR #22 (open) | new test in PR #22 |
| 14 | W13 | S3 silently used the editable prompt file, not the frozen one | Wrong path to `configs/frozen/` | Path corrected; test checks the frozen set is the default | PR #22 (open) | new test in PR #22 |
| 15 | 4 Dec | The egg was visible but missing from the twin | (a) the twin used only the frame with the most objects; (b) S2 dropped small objects with < 30 depth points | (a) the twin keeps every tracked object; (b) such objects are placed from the mask + desk plane | this week (`final-week-tasks`) | `tests/test_w15_final_week.py` |
| 16 | 4 Dec | 3D boxes smaller than the objects in the image | Depth covered only part of the object | The box is compared with the S3 mask and rebuilt from it when it matches badly | this week | `tests/test_w15_final_week.py` |
| 17 | 4 Dec | "Where was the mug before?" gave a point it passed while being carried | S4 records every > 2 cm change; S5 took the last one | S5 uses the last place the object stayed ≥ 1 s | this week | `tests/test_w15_final_week.py` |

## What we changed in how we work

* **Contracts at every hand-over.** Every module output is checked against its JSON contract before the next
  module reads it (`src/integration/contracts.py`); a bad output stops the run and names the module.
* **One test per bug.** Each fix above comes with a test, so the same bug cannot come back unnoticed.
* **Smoke test + CI on every push.** The whole chain runs on a mock sequence before anything is merged.
* **Latency per stage.** Bug 7 was only visible because every run logs the time of each module.

Before merging the last pull requests: merge PR #22 (fixes 12–14) and the `final-week-tasks` branch (15–17),
then run `python -m pytest -q` and `python tools/check_contracts.py`.

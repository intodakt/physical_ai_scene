# S3 — detection audit on the December bags

S3 (Li Yizhe's module: YOLO-World v2 + SAM 2) was run on both December bags on the S6 RTX 4070 PC, because S3 has
no GPU. Same code and models; only the prompt list changed. Per object: number of the 59–60 used frames in which S3
detected it, S2 placed it, and whether it is in the twin. Tool: `python -m src.evaluation.s3_missing_objects`.

## Tabletop objects (7)
game controller, transparent bottle, black bottle, white cup, black phone, egg, mouse.

## Run A — `final_demo.json` (16 prompts, many not on the table)
| Label | S3 frames | Verdict |
|---|---|---|
| game controller | 57 | OK |
| bottle | 59 | both bottles |
| cup / coffee mug | 59 / 59 | the white cup under two names |
| smartphone | 59 | phone (+ duplicate boxes) |
| egg | **6** | detected, weak |
| apple, book, remote control | 58, 37, 59 | **false: not on the table** |
| computer mouse | 0 | **missed** (labelled "remote control" / "smartphone") |

**Finding:** with prompts for objects that are not present, the open-vocabulary detector assigns those names to real
objects (prompt distractors).

## Run B — `final_table.json` (only the 6 present classes, confidence 0.20)
All six classes found; egg in **37/59** frames; mouse found. Remaining problem: one object boxed under two names
(controller + "smartphone", egg + "mouse") → 11 twin objects for 7.

## Run C — `final_table.json` + class-agnostic NMS (final)
| Label | S3 frames | S2 frames | Twin |
|---|---|---|---|
| bottle | 59 | 59 | 2 |
| cup | 59 | 59 | 2 (white cup + transparent bottle read as "cup") |
| egg | 20 | 20 | 1 |
| game controller | 59 | 59 | 1 |
| mouse | 59 | 59 | 2 |
| smartphone | 59 | 42 | 1 |

Twin clean-up: boxes whose 3D centres are < 4 cm apart are merged (best score kept); the transparent bottle (S3: "cup")
was renamed "bottle"; two false detections were removed by the operator: the **transparent bottle's cap** (boxed
separately, placed behind the bottle because depth sees through clear plastic) and a **second mouse box**.
Final twin: **7 objects = the 7 objects on the table.**

## `final_moves_1`
All six classes detected (egg 37/57 frames). While an object is held, the S3 mask includes the hand, so S2 gives an
oversized box (phone boxes larger than the table): **failure case** — objects in a hand. Demo uses `final_static_1`.

## Old recording (two weeks ago)
egg: **0** frames — "egg" was not in the prompt list used for that S3 output (`desk.json` has no "egg").

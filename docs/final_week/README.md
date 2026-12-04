# Final week (W15): the professor's comments and what was done

| Member | Comment | What changed | Where |
|---|---|---|---|
| S1 | Record a new video that suits the twin | Recording checklist below; the twin now uses every frame | this file |
| S2 | 3D boxes should match the real objects | Each box is compared with its S3 mask; when depth covered only part of the object the footprint is rebuilt from the mask. Small objects with too few depth points are placed from the mask instead of being dropped | `src/fusion_3d/mask_box.py`, `src/fusion_3d/pipeline.py`, `src/evaluation/s2_mask_box_check.py` |
| S3 | Some objects (the egg) were missing in the twin | The twin keeps every tracked object, not only the frame with the most objects; a check lists where each object got lost; a prompt list with every demo object | `demo/twin/engine.py`, `src/evaluation/s3_missing_objects.py`, `src/open_vocab/configs/final_demo.json` |
| S4 | Left / right should be from a person, not the camera | A movable person in the twin; left / right answers are from the person's side and say so | `src/reasoning/verifier.py`, `demo/twin/static/index-v2.html`, [answers](S4_S6_answers.md) |
| S5 | How do bigger models do better? | 20 questions, asked in plain and natural wording, to the rule parser and each Ollama model (with and without the verifier); "where was it before" fixed | `src/evaluation/s5_model_compare.py` |
| S6 | How is the path chosen when it is not straight? | Written answer; the twin shows *How S6 chose this path* with the numbers | [answers](S4_S6_answers.md), `demo/twin/static/index-v2.html` |
| S7 | Which bugs did you find? | Bug report with 17 bugs, causes, fixes and tests | [bug report](S7_bug_report.md) |

Tests: `tests/test_w15_final_week.py` (9 tests).

## S1: recording for the twin (before Mon 7 Dec)

* A **light, non-shiny** tablecloth or board (the dark glossy desk loses depth on most objects).
* Even light, no direct sun, no strong reflections.
* 6–8 objects, at least 10 cm apart, all named in `src/open_vocab/configs/final_demo.json`
  (e.g. laptop, coffee mug, book, bottle, egg, apple, smartphone). Add a name there if you use another object.
* Camera fixed for the whole session. Measure the height of the lens above the table and the tilt
  (tape measure + phone inclinometer) and write them down.
* Bag 1: 20–30 s, nothing moves. Bag 2: move two objects (one at a time) and cover one with a hand for 2 s.

## On the RTX PC (S3, then the twin)

Run S3 on the new bags the same way as for the earlier bags, with the new prompt list:
add `--config src/open_vocab/configs/final_demo.json` to the `python -m src.open_vocab.run ...` command.

Put the bag and S3's output folder in one folder and import it into the twin (or drag the folder onto
`G1_Twin_v2.bat`):

```bash
python -m demo.twin <recording folder> --ui v2 --port 8603
```

## Checks for the slides (any laptop, after the import)

```bash
python -m src.evaluation.s3_missing_objects --run data/demo_store/runs/<recording> --expect egg mug book bottle
python -m src.evaluation.s2_mask_box_check --run data/demo_store/runs/<recording>
python -m src.evaluation.s5_model_compare --run data/demo_store/runs/<recording> --models qwen2.5:3b qwen2.5:7b
```

* S3: if an object is "not detected by S3", check its name in the prompt list or try a second name
  (e.g. "white egg"); tune only on Bag 1, never on the bag used for final numbers.
* S2: `eval/results/s2/mask_box_<recording>/overlay_*.png` are the before / after pictures (blue = S3 mask,
  red = box from depth alone, green = final box).
* S5: first `ollama pull qwen2.5:7b` (about 4.7 GB). The table is in `eval/results/s5/model_compare/summary.md`.
  Without Ollama only the rule parser runs (on the synthetic desk: 20/20 plain wording, 10/20 natural wording,
  never a wrong answer).

## Pictures (synthetic desk)

| S2: box from depth (red) vs final box (green), S3 mask in blue | S6: blocked straight line and the shortest safe detour |
|---|---|
| ![S2](img/s2_mask_box_example.jpg) | ![S6](img/s6_detour_top.jpg) |

S4: the same question from both sides of the table (left: person at the front edge; right: at the back edge).

![S4](img/s4_person_left_right.jpg)

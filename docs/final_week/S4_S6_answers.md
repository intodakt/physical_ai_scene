# Answers to the professor's questions (S4 and S6)

## S4: what decides above / below and left / right?

There are two kinds of spatial words, and they are decided differently.

**1. Up and down — on and under — come from gravity, not from any camera.**
The desk plane is found with RANSAC, and "up" is the desk's normal. Every height is measured from the desk.
These relations are the same for everybody around the table. (S4 has no separate "above / below" edge; "on" and
"under" are its vertical relations, and every node's height above the desk is in the graph.)

| Relation | Rule (S4, `src/scene_graph/rules.py`) |
|---|---|
| A **on** B | A's bottom is at B's top (within 3 cm) and their footprints overlap |
| A **under** B | B's bottom is above A's top (gap at most 30 cm) and B covers A's footprint |

**2. Left / right (and in front / behind) only make sense for a person standing somewhere.**
The same mug is on the left for one person and on the right for a person on the other side of the table.
So every left / right answer now names the viewer:

* By default S4's `left_of` edge is from the recorded camera (stored as `camera_side` evidence), because that is
  the only viewer the recording has.
* In the twin you can put a **person** anywhere next to the table (View controls → *Person*, or Scene →
  *Person (movable)*, then drag the figure). The person looks at the table centre. Their **right** is the
  direction 90° clockwise from where they look, seen from above.
* An object is left / right of another when it is at least **8 cm** further to that side from the person's
  point of view (smaller differences are "neither").
* The answer always says whose side it is: *"Left of the laptop from the person at (0.70, −0.95) m: mug_01,
  multimeter_01."* Walk to the other side of the table and the same question gives the mirrored answer.

Code: `viewer_frame()` and `find_side()` in `src/reasoning/verifier.py`; test
`tests/test_w15_final_week.py::test_left_and_right_follow_the_person_not_the_camera`.

**Real data, later:** the same rule works for a real person if S3 detects the person (prompt "person") and S2
gives their position; this is future work and not part of the final demo.

### Five questions to try in the twin (person at the front edge, then at the back)

1. What is left of the laptop?
2. What is right of the laptop?
3. Which mug is left of the book?
4. What is right of the multimeter?
5. Move the person to the other side and ask question 1 again: the answer is mirrored.

## S6: what decides the path when it is not straight?

1. **Safety checks first.** S6 only plans when S5 verified the target, the target is in the scene graph and
   visible now, and it is not inside another object's safety zone. Otherwise it refuses with a reason code.
2. **Straight line first.** If the straight line from the robot to the target stays out of every safety zone,
   it is used (`OK`). A safety zone is the object's footprint (S4 size and rotation) plus **3 cm**.
3. **If the straight line is blocked: the shortest safe detour (A\*).**
   * The table is divided into a grid of **1 cm** cells.
   * A cell is blocked if it is inside a safety zone or within **2 cm** of one.
   * A\* searches the free cells (8 directions). The cost of a step is its length, and the estimate to the goal is
     the straight-line distance, so A\* returns the **shortest** free path.
   * The path is then simplified: a corner is kept only where the straight shortcut past it would hit a zone.
4. **Result:** with the *Detour* planner the goal is accepted as `OK_DETOUR` with the path; with the *Straight*
   planner (the team default, as the professor asked in W5) S6 refuses with `PATH_BLOCKED` and reports
   whether a detour would exist (`REACHABLE_BY_DETOUR`); if no free path exists at all, the warning is
   `UNREACHABLE`.

So the path is decided by geometry only: **the shortest route that keeps at least 5 cm (3 cm zone + 2 cm
clearance) from every object**, and for the same scene it is always the same path.

In the twin, the answer panel shows *How S6 chose this path*: the straight-line length and what blocks it, the
grid and margins used, the detour length and number of turns, and the closest approach to any zone. Example on
the synthetic desk: straight line 46 cm blocked by the glass → detour 51 cm with 3 turns, 2 cm from the nearest
zone.

Code: `build_action_goal()` and `astar()` in `src/planning/action.py`; settings in `configs/s7_integration.yaml`
(`planner`, `grid_m`, `clearance_m`, `exclusion_margin_m`, `workspace_bounds`).

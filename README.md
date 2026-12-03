# G1 Physical AI Scene

G1 turns a camera recording of a table into a 3D scene. It finds objects, tracks them, answers questions about their positions, and checks whether a robot route is safe. **G1 Twin v2** is the interactive page for showing this work.

## Start G1 Twin v2

| System | Start |
| --- | --- |
| macOS | Double-click `G1_Twin_v2.command` (first time: right-click → **Open**) |
| Windows | Double-click `G1_Twin_v2.bat` |
| Terminal | Use the commands below |

For the terminal steps, install Python 3.11 first. The one-click launchers set up Python and packages for you.

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-demo.txt
.venv/bin/python -m demo.twin --ui v2 --port 8603 --parser rules
```

Open **[http://127.0.0.1:8603](http://127.0.0.1:8603)**. The `rules` parser works without Ollama. The one-click launchers use Ollama when it is available and otherwise use the rule parser. To open a saved recording, choose it from the **Recording** menu. With no imported recording, the app uses a synthetic table.

The original twin is still available through `G1_Twin.command` or `G1_Twin.bat` on port **8600**. The separate Streamlit demo starts on port **8501**.

## What the page looks like

These screenshots use a local recording called `my_old_recording`. That recording is not stored in Git, so a new clone may show different objects.

**Table overview.** Choose an object on the left, inspect the 3D table in the middle, and ask a question on the right.

![G1 Twin v2 table overview](docs/demo/screenshots/g1-twin-v2-overview.png)

**Verified question and robot route.** The **Clear robot route** example selects a book. S5 checks the answer, S6 finds a detour, and the smart cleaner follows the route in the simulation. The selected-object panel shows the twin and S4 positions.

![G1 Twin v2 verified answer and safe route](docs/demo/screenshots/g1-twin-v2-route.png)

**Human view.** Choose **Human from right**, **left**, **back**, or **front** to describe object positions from that person's side. X and Y marks stay on the table edges.

![G1 Twin v2 human from right view](docs/demo/screenshots/g1-twin-v2-human-view.png)

## Try the main flows

1. **Find an object:** type `Where is the apple?` and press **Ask**. S5 returns the object ID and X, Y, Z position, or explains why it cannot answer. The right panel shows the verified result.
2. **Move an object:** drag it on the table. The twin makes new camera frames, then runs S2, S6 tracking, and S4 again. Select the object to compare its twin position with S4's measured position.
3. **Check a robot route:** press **Clear robot route**. S6 checks obstacles and either allows a route or gives a reason for refusal. The robot motion on screen is simulated; it does not control a physical robot.
4. **Change viewpoint:** use the **Scene** menu for the recorded camera, robot views, top view, or a human arriving from one side. Left and right are relative to the selected view.
5. **Test a hidden object:** press **Hide the book**, then ask about it. S5 can report its last-known position with an occlusion warning; S6 refuses movement to a target it cannot currently see. Press **Reset table** to restore the scene.

You can also rotate, rename, or put back an object from the left panel. **View controls** has the robot model, arm mount, planner, obstacles, and coordinate grid. **Technical details** shows the pipeline data.

## Architecture

```mermaid
flowchart LR
    S1["S1: camera RGB + depth"] --> S2["S2: 3D object positions"]
    S3["S3: labels + masks"] --> S2
    Edit["Browser: move, hide, rotate"] --> Render["Twin renderer: new RGB-D frames + masks"]
    Render --> S2
    S2 --> Track["S6: track object IDs"]
    Track --> S4["S4: scene graph + history"]
    S4 --> S5["S5: parse question + verify geometry"]
    S5 --> Action["S6: check action + route"]
    S4 --> UI["S7: Twin v2 page"]
    Action --> UI
```

For a **recorded scene**, S1 supplies RGB and depth frames, and S3 supplies object labels and masks. S2 calculates 3D positions. S6 keeps the same object ID across frames. S4 stores objects, relations, and history. S5 parses a question and checks its answer against S4. S6 checks an action and a route before the page shows robot movement.

For a **twin edit**, the renderer creates new RGB-D frames and masks. These replace S1 and S3 for that simulated step, while the same S2, S6, S4, and S5 code processes the change. The desk arm and smart cleaner are visual simulations. Results from the twin are not measurements of physical robot performance.

| Module | Main code |
| --- | --- |
| S1 sensors | `src/sensors/` |
| S2 3D fusion | `src/preprocessing/`, `src/fusion_3d/` |
| S3 object perception | `src/open_vocab/` |
| S4 scene graph | `src/scene_graph/` |
| S5 question parser and verifier | `src/reasoning/` |
| S6 tracking and safe action | `src/tracking/`, `src/planning/` |
| S7 integration and UI | `src/integration/`, `demo/twin/`, `dashboard/` |

## Use a new recording

The recording must include a ZED Mini bag (`.db3`, or a bag folder) and S3 output (`observation.json` and masks). Put them together, then run:

```bash
.venv/bin/python -m demo.twin /path/to/recording-folder --ui v2 --port 8603
```

The app imports the recording, runs the pipeline, and adds it to the **Recording** menu. See [the full twin guide](docs/demo/TWIN.md) for folder layout, camera calibration, and import options.

## Other ways to run and check the project

```bash
.venv/bin/python main_pipeline.py                 # run the sample pipeline
.venv/bin/python -m pytest -q                     # run tests
.venv/bin/python tools/check_contracts.py         # check module data contracts
.venv/bin/streamlit run demo/app.py                # S1–S7 presentation dashboard
```

More detail: [twin guide](docs/demo/TWIN.md) · [all-module demo](docs/demo/README.md) · [evaluation plan](eval/README.md) · [S5 verifier](src/reasoning/README.md).

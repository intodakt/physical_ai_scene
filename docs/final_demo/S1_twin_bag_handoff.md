# S1 — December twin bags: capture and handoff

| Bag ID | Content | Recorded | Duration (video) | Frames (RGB / depth / camera_info) | Size |
|---|---|---|---|---|---|
| `final_static_1` | static table, nothing moves | 10 Dec 2026 | ~30 s | 755 / 755 / 755 | 1.3 GB |
| `final_moves_1` | two objects moved, egg covered by a hand for ~3 s | 10 Dec 2026 | ~40 s | 968 / 968 / 968 | 1.7 GB |

**Shared with the team:** 10 Dec 2026 (zipped bag folders sent to the team; S3 run on the S6 RTX PC the same evening).
The signed checkpoint was Mon 7 Dec; the recordings were made and shared on 10 Dec.

**Table:** light grey-white matte top. **Objects (7):** game controller, transparent bottle, black bottle, white cup,
black phone, egg, mouse — spaced apart.

**Camera:** ZED Mini (S/N 19887871) on a tripod, HD720 / 30 FPS recorded as `.svo2` (ZED Explorer), converted to
rosbag2 with the ZED ROS 2 wrapper (humble-v4.1.4, SDK 4.1.4) in WSL2: depth `PERFORMANCE`, depth stabilization 0,
positional tracking off (the AI depth / GEN_2 tracking modes crash in WSL2). Published at 640×360.

**Topics:** `/zed/zed_node/rgb/image_rect_color`, `/zed/zed_node/depth/depth_registered`,
`/zed/zed_node/rgb/camera_info`, `/tf`, `/tf_static`.

**Measured pose** (tape measure + phone inclinometer): see `measured_pose.yaml` — lens 0.75 m above the table top,
tilted 45° below horizontal. Published as `static_transform_publisher 0 0 0.75 0 0.785 0 map camera_link`.
The import also measures height and tilt from the desk plane (`--camera-tf auto`) as a cross-check.

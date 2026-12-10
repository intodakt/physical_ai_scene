"""S1 backup converter: ZED .svo2 -> ROS 2 bag on Windows, without WSL2 or ROS.

The usual route is the ZED ROS 2 wrapper in WSL2 (play the .svo2, record with ``ros2 bag record``). When the
wrapper crashes in WSL2 (CUDA error / exit -11), this script does the same job natively on Windows with the
ZED SDK's Python API: it opens the .svo2, lets the SDK compute the left rectified image and the registered
depth on the Windows GPU, and writes a rosbag2 folder (``metadata.yaml`` + ``.db3``) with the same topics the
wrapper publishes, so nothing downstream changes (S3, the twin import, ``src.sensors.bag_replay``):

    /zed/zed_node/rgb/image_rect_color      sensor_msgs/Image  bgr8
    /zed/zed_node/depth/depth_registered    sensor_msgs/Image  32FC1, metres (NaN = no depth)
    /zed/zed_node/rgb/camera_info           sensor_msgs/CameraInfo (rectified: no distortion)
    /tf_static                              map -> camera_link (measured height and tilt)

Setup once (ZED SDK for Windows installed; uses the project's .venv):

    .\\.venv\\Scripts\\python.exe "C:\\Program Files (x86)\\ZED SDK\\get_python_api.py"

Convert (height in metres above the table, tilt in degrees below horizontal):

    .\\.venv\\Scripts\\python.exe tools\\svo_to_bag.py G:\\zed\\final_static_1.svo2 C:\\Projects\\Capstone\\bags\\final_static_1 --height 0.75 --tilt-deg 45

Options: ``--fps 10`` keeps every 3rd frame of a 30 FPS recording (default; S3 and the twin need far fewer
than 30 per second), ``--scale 0.5`` writes 640x360 like the wrapper's default, ``--depth-mode NEURAL`` for the
SDK's best depth (works natively on Windows; WSL2 crashed with it).
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np

TOPIC_RGB = "/zed/zed_node/rgb/image_rect_color"
TOPIC_DEPTH = "/zed/zed_node/depth/depth_registered"
TOPIC_INFO = "/zed/zed_node/rgb/camera_info"
OPTICAL = "zed_left_camera_optical_frame"


class BagOut:
    """Minimal rosbag2 writer for the four G1 topics (rosbags, no ROS needed)."""

    def __init__(self, path: Path):
        from rosbags.rosbag2 import Writer
        from rosbags.typesys import Stores, get_typestore

        self.ts = get_typestore(Stores.ROS2_HUMBLE)
        self.T = self.ts.types
        self.w = Writer(path, version=8)
        self.w.open()
        self.c = {t: self.w.add_connection(t, m, typestore=self.ts) for t, m in (
            (TOPIC_RGB, "sensor_msgs/msg/Image"), (TOPIC_DEPTH, "sensor_msgs/msg/Image"),
            (TOPIC_INFO, "sensor_msgs/msg/CameraInfo"), ("/tf_static", "tf2_msgs/msg/TFMessage"))}

    def _header(self, ns: int, frame: str):
        return self.T["std_msgs/msg/Header"](stamp=self.T["builtin_interfaces/msg/Time"](sec=ns // 10**9, nanosec=ns % 10**9),
                                             frame_id=frame)

    def _write(self, topic, msg, ns):
        self.w.write(self.c[topic], ns, self.ts.serialize_cdr(msg, self.c[topic].msgtype))

    def tf_static(self, ns: int, height: float, tilt_deg: float):
        """map -> camera_link: camera ``height`` m above the table, pitched ``tilt_deg`` down (same as
        ``static_transform_publisher 0 0 <h> 0 <pitch> 0 map camera_link``)."""
        p = math.radians(tilt_deg)
        T = self.T
        tf = T["geometry_msgs/msg/TransformStamped"](
            header=self._header(ns, "map"), child_frame_id="camera_link",
            transform=T["geometry_msgs/msg/Transform"](
                translation=T["geometry_msgs/msg/Vector3"](x=0.0, y=0.0, z=float(height)),
                rotation=T["geometry_msgs/msg/Quaternion"](x=0.0, y=math.sin(p / 2), z=0.0, w=math.cos(p / 2))))
        # camera_link (x forward, z up) -> optical frame of the images (x right, y down, z forward)
        opt = T["geometry_msgs/msg/TransformStamped"](
            header=self._header(ns, "camera_link"), child_frame_id=OPTICAL,
            transform=T["geometry_msgs/msg/Transform"](
                translation=T["geometry_msgs/msg/Vector3"](x=0.0, y=0.0, z=0.0),
                rotation=T["geometry_msgs/msg/Quaternion"](x=-0.5, y=0.5, z=-0.5, w=0.5)))
        self._write("/tf_static", T["tf2_msgs/msg/TFMessage"](transforms=[tf, opt]), ns)

    def frame(self, ns: int, bgr: np.ndarray, depth: np.ndarray, fx, fy, cx, cy):
        T = self.T
        h, w = depth.shape
        img = T["sensor_msgs/msg/Image"](header=self._header(ns, OPTICAL), height=h, width=w, encoding="bgr8",
                                         is_bigendian=0, step=w * 3, data=np.ascontiguousarray(bgr, np.uint8).reshape(-1))
        dep = T["sensor_msgs/msg/Image"](header=self._header(ns, OPTICAL), height=h, width=w, encoding="32FC1",
                                         is_bigendian=0, step=w * 4,
                                         data=np.ascontiguousarray(depth, np.float32).view(np.uint8).reshape(-1))
        info = T["sensor_msgs/msg/CameraInfo"](
            header=self._header(ns, OPTICAL), height=h, width=w, distortion_model="plumb_bob",
            d=np.zeros(5), k=np.array([fx, 0, cx, 0, fy, cy, 0, 0, 1], float), r=np.eye(3).reshape(-1),
            p=np.array([fx, 0, cx, 0, 0, fy, cy, 0, 0, 0, 1, 0], float), binning_x=0, binning_y=0,
            roi=T["sensor_msgs/msg/RegionOfInterest"](x_offset=0, y_offset=0, height=0, width=0, do_rectify=False))
        self._write(TOPIC_INFO, info, ns)            # intrinsics first, so the first frame already has them
        self._write(TOPIC_RGB, img, ns)
        self._write(TOPIC_DEPTH, dep, ns)

    def close(self):
        self.w.close()


def zed_frames(svo: Path, depth_mode: str):
    """(timestamp_ns, BGR uint8, depth float32 m, (fx, fy, cx, cy)) for every frame of the .svo2."""
    import pyzed.sl as sl

    init = sl.InitParameters()
    init.set_from_svo_file(str(svo))
    init.svo_real_time_mode = False
    init.coordinate_units = sl.UNIT.METER
    init.depth_mode = getattr(sl.DEPTH_MODE, depth_mode)
    cam = sl.Camera()
    err = cam.open(init)
    if err != sl.ERROR_CODE.SUCCESS:
        sys.exit(f"[svo_to_bag] cannot open {svo}: {err}")
    calib = cam.get_camera_information().camera_configuration.calibration_parameters.left_cam
    K = (calib.fx, calib.fy, calib.cx, calib.cy)
    image, depth, rt = sl.Mat(), sl.Mat(), sl.RuntimeParameters()
    try:
        while True:
            e = cam.grab(rt)
            if e == sl.ERROR_CODE.END_OF_SVOFILE_REACHED:
                break
            if e != sl.ERROR_CODE.SUCCESS:
                print(f"[svo_to_bag] grab: {e}, skipped", flush=True)
                continue
            cam.retrieve_image(image, sl.VIEW.LEFT)
            cam.retrieve_measure(depth, sl.MEASURE.DEPTH)
            ns = cam.get_timestamp(sl.TIME_REFERENCE.IMAGE).get_nanoseconds()
            bgr = image.get_data()[:, :, :3].copy()
            d = depth.get_data().astype(np.float32).copy()
            d[~np.isfinite(d)] = np.nan
            yield ns, bgr, d, K
    finally:
        cam.close()


def convert(frames, out: Path, height: float, tilt_deg: float, fps: float = 10.0, scale: float = 0.5) -> int:
    import cv2

    if out.exists():
        sys.exit(f"[svo_to_bag] {out} already exists: delete it or choose another name")
    bag = BagOut(out)
    n, last, first = 0, None, None
    try:
        for ns, bgr, depth, (fx, fy, cx, cy) in frames:
            if last is not None and (ns - last) < 1e9 / fps - 1e6:
                continue
            if first is None:
                first = ns
                bag.tf_static(ns, height, tilt_deg)
            last = ns
            if scale != 1.0:
                w, h = int(round(bgr.shape[1] * scale)), int(round(bgr.shape[0] * scale))
                bgr = cv2.resize(bgr, (w, h), interpolation=cv2.INTER_AREA)
                depth = cv2.resize(depth, (w, h), interpolation=cv2.INTER_NEAREST)
                fx, fy, cx, cy = fx * scale, fy * scale, cx * scale, cy * scale
            bag.frame(ns, bgr, depth, fx, fy, cx, cy)
            n += 1
            if n % 25 == 0:
                print(f"[svo_to_bag] {n} frames ({(ns - first) / 1e9:.1f} s)", flush=True)
    finally:
        bag.close()
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("svo", type=Path)
    ap.add_argument("out", type=Path, help="new bag folder, e.g. C:\\Projects\\Capstone\\bags\\final_static_1")
    ap.add_argument("--height", type=float, required=True, help="lens height above the table [m]")
    ap.add_argument("--tilt-deg", type=float, required=True, help="tilt below horizontal [deg]")
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--scale", type=float, default=0.5)
    ap.add_argument("--depth-mode", default="ULTRA", choices=["PERFORMANCE", "QUALITY", "ULTRA", "NEURAL", "NEURAL_PLUS"])
    a = ap.parse_args(argv)
    n = convert(zed_frames(a.svo, a.depth_mode), a.out, a.height, a.tilt_deg, a.fps, a.scale)
    print(f"[svo_to_bag] wrote {n} frames to {a.out}")


if __name__ == "__main__":
    main()

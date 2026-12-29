#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Record one complete data session of a Genie G2 robot.

The recording is meant to be started once before a real-robot run (all task
sections, including opening and closing the fridge) and stopped after the run.
It captures everything needed to rebuild the full-task robot trajectory for
MuJoCo and for a MaaS fixed-trajectory replay:

  * base pose / localization  /dr/odom, /slam/odom, /hd_slam/odom, /tf, /tf_static,
                              /pnc/*, /slam/*, /odom*, /map/map_state
  * whole-body joints         /hal/joint_state (arms/waist/head), /hal/arm_joint_state,
                              /hal/gripper_joint_state, /hal/chassis_joint_state
  * end effector / gripper    /hal/left_ee_data, /hal/right_ee_data, /hal/whole_body_status,
                              /wbc/motion_control_status, /wbc/* commands, /hal/joint_cmd*
  * cameras                   /camera/head_color, /camera/hand_left_color,
                              /camera/hand_right_color (plus image-transport variants),
                              CameraInfo topics, optional depth streams
  * task / QR events          /taskflow/skill_request|response|state,
                              /task_manager/feature_task_state, /skill_agent/*,
                              /launcher/scene_mode, /pnc/task_state, ... and a live
                              JSONL copy in events.jsonl so QR skill calls stay readable
                              even if a bag type has no message definition
  * navigation map            /map OccupancyGrid (written to map/ even without nav2),
                              nav2 map_saver when available, copied --map-dir
  * calibration / QR config   /data/parameters/sensor, QR scene maps/waypoints and
                              skill-agent configs copied into config/ when present

Where it runs
  On the ROBOT's onboard computer (ROS 2 + GDK installed), never on the orchestration PC.
  Source the ROS 2 and GDK environments first, then:

      python3 record_robot_data.py --discover                 # only list what the robot offers, record nothing
      python3 record_robot_data.py --out ~/recordings \\
          --map-dir /path/to/the/map/directory                # Ctrl+C to stop

  The script only subscribes, records and copies files. It never sends a command to the robot.

Output (one directory per session)
    <out>/<timestamp>_<serial>/
        raw/                 rosbag2: state, task/QR events and compressed cameras
        videos/*.mp4|*.csv   raw sensor_msgs/Image cameras encoded here, with every frame's stamps
        events.jsonl         live JSON copy of taskflow/QR skill events (when rosidl is available)
        map/                 navigation map (from /map, nav2 map_saver and --map-dir)
        config/              copied sensor calibration, QR scene maps/waypoints and skill config
        session.json         metadata: topics, types, completeness report, sizes, map/checks
"""
import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime


def _prefer_distro_numpy_for_opencv(dist="/usr/lib/python3/dist-packages"):
    """Pair Ubuntu's cv2 extension with its packaged NumPy in this process only."""
    from importlib import metadata, util
    from pathlib import Path

    if "numpy" in sys.modules or "cv2" in sys.modules:
        return
    cv = util.find_spec("cv2")
    if not cv or not cv.origin or Path(cv.origin).parent != Path(dist):
        return  # Keep pip OpenCV and its dependencies together.
    if not (Path(dist) / "numpy" / "__init__.py").is_file():
        return
    try:
        if (metadata.version("numpy") or "").split(".", 1)[0] != "2":
            return
    except metadata.PackageNotFoundError:
        return

    # The G202 image has NumPy 2 in /usr/local, but its Ubuntu OpenCV
    # extension was compiled against NumPy 1. Load the matching pair before ROS.
    sys.path.insert(0, dist)
    try:
        import numpy
        print("Recorder using distro NumPy", numpy.__version__, "for", cv.origin, flush=True)
    finally:
        sys.path.pop(0)


if __name__ == "__main__":
    _prefer_distro_numpy_for_opencv()

try:
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
except ImportError:  # not on the robot / ROS 2 not sourced
    rclpy = None
try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None

IMAGE_TYPES = ("sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage")
HEAVY_TYPES = IMAGE_TYPES + ("sensor_msgs/msg/PointCloud2", "sensor_msgs/msg/LaserScan")

# Candidate camera topics, most preferred first.  The real G2 publishes *_color
# streams (verified in the robot camera service logs); keep the older names as
# fallbacks for other GDK deployments and the simulation pipeline.
CAMERA_CANDIDATES = {
    "head": ["camera/head_color", "camera/head_stereo_left",
             "record/head_front_camera_rgb", "record/camera_rgb"],
    "left": ["camera/hand_left_color", "camera/hand_left_upper_color",
             "camera/hand_left_lower_color", "camera/hand_left",
             "record/left_camera_rgb"],
    "right": ["camera/hand_right_color", "camera/hand_right_upper_color",
              "camera/hand_right_lower_color", "camera/hand_right",
              "record/right_camera_rgb"],
}
AUTO_CAMERA_PATTERNS = {
    "head": r"^camera/head_(color|stereo_left|rgb)",
    "left": r"^camera/hand_left(_|$)",
    "right": r"^camera/hand_right(_|$)",
}
DEPTH_PATTERN = r"^camera/.*_depth$"

# (label, regex on topic name without leading slash). Heavy types are never
# picked here; lidar/point-cloud streams only with --include-lidar.
STATE_PATTERNS = [
    ("joints", r"joint_states?"),
    ("end_effector", r"(end_effector|end_state|gripper|motion_control_status|whole_body_status|"
                     r"/wbc/|/hal/(left|right)_(ee|arm)_data|/hal/(waist|neck)_state)"),
    ("base_pose", r"(amcl|pose|locali[sz]|robot_state|base_state|odometry|odom|"
                  r"slam/(state|auto_reloc|global_loc|record_spec_loc|cur_frame)|map_state)"),
    ("tf", r"^tf(_static)?$"),
    ("imu", r"^imu/"),
    ("task_events", r"(^taskflow/|^task_manager/|^task_flow/|^skill_agent/|^launcher/|"
                    r"^pnc/task_state$|^pnc/global_plan_path$|^remote/operator_event$|"
                    r"^guangtie/|^ipad_hmi/|^hmi_proxy/initial_pose)"),
    ("commands", r"(^hal/(joint_cmd|joint_command|joint_cmd_raw|joint_state_raw)|"
                 r"^wbc/(arm_command|gripper_command|left_ee_command|right_ee_command|"
                 r"waist_command|head_command|joint_control|model_predict|force_position_cmd)|"
                 r"^pnc/(cmd_vel|chassis_joint_cmd|estimated_twist|remote_command|remote_control_cmd)|"
                 r"^mbc/wheel_command)"),
    ("camera_info", r"camera_info$"),
    ("map_topics", r"^map$|^map/|^pnc/(init_static_map|layered_map|local_layered_map|"
                   r"filtered_layered_map|test_static_map)$"),
]
MAP_SEARCH_ROOTS = ["/home/agi", "/opt", "/data", "/mnt", "/var/lib", "/home"]

# Config directories that must travel with the recording for QR alignment and
# simulation replay.  Copied only if they exist; never modified.
DEFAULT_CONFIG_DIRS = [
    "/data/parameters/sensor",
    "/data/skill_agents/qr_pose_customer/scenes",
    "/data/skill_agents/qr_pose_customer/qr_pose_skill_conf",
    "/home/agi/app/conf/skill_agents",
    "/home/agi/app/conf/tag_loc1",
    "/home/agi/app/conf/tag_loc2",
    os.path.expanduser("~/app/conf/skill_agents"),
]
EVENT_LABELS = {"task_events"}


def safe_name(topic):
    return re.sub(r"[^A-Za-z0-9_.-]+", "__", topic.strip("/"))


def norm(topic):
    return topic.strip("/")


TOPIC_PREFIXES = ("lumina/", "gdk/")


def _match_forms(name):
    """Topic name variants for rule matching: actual name plus prefix-stripped."""
    name = norm(name)
    forms = [name]
    for prefix in TOPIC_PREFIXES:
        if name.startswith(prefix):
            forms.append(name[len(prefix):])
    return forms


def is_image_type(msg_type):
    return msg_type in IMAGE_TYPES


def is_heavy_type(msg_type):
    return msg_type in HEAVY_TYPES or msg_type.endswith(("PointCloud2", "LaserScan"))


def topic_variants(base):
    """All image_transport spellings of one camera topic, compressed ones first."""
    base = norm(base)
    for suffix in ("/image_raw/compressed", "/compressed", "/image_raw", ""):
        yield base + suffix


def discover(node, seconds):
    """Spin a little so the ROS graph fills up, then return {topic: type}."""
    deadline = time.time() + seconds
    topics = {}
    while time.time() < deadline:
        rclpy.spin_once(node, timeout_sec=0.2)
        for name, types in node.get_topic_names_and_types():
            if types:
                topics[norm(name)] = types[0]
    return topics


def pick_camera(topics, slot, override):
    """Pick one image topic for a slot.  Exact known names win over auto-detection."""
    candidates = [override] if override else list(CAMERA_CANDIDATES[slot])
    for cand in candidates:
        for variant in topic_variants(cand):
            for name, msg_type in topics.items():
                if variant in _match_forms(name) and (is_image_type(msg_type) or override):
                    return name, msg_type
    # Fallback: any camera topic matching the slot, preferring *_color and
    # excluding depth/upper/lower streams unless nothing else exists.
    matches = []
    for name, msg_type in topics.items():
        if not is_image_type(msg_type):
            continue
        if not any(re.search(AUTO_CAMERA_PATTERNS[slot], form) for form in _match_forms(name)):
            continue
        if "_depth" in name or "fisheye" in name:
            continue
        score = 0 if name.endswith("_color") or "_color/" in name else 1
        if "_upper_" in name or "_lower_" in name:
            score += 2
        matches.append((score, len(name), name, msg_type))
    if matches:
        _, _, name, msg_type = sorted(matches)[0]
        return name, msg_type
    return None, None


def select_state_topics(topics, exclude, include_lidar, include_depth=False):
    patterns = list(STATE_PATTERNS)
    if include_lidar:
        patterns.append(("lidar", r"(scan|livox|lidar|points?)"))
    if include_depth:
        patterns.append(("depth", DEPTH_PATTERN))
    chosen, labels = {}, {}
    for label, pattern in patterns:
        for name, msg_type in sorted(topics.items()):
            if not any(re.search(pattern, form) for form in _match_forms(name)):
                continue
            if label == "depth" and not is_image_type(msg_type):
                continue
            if name.startswith(("parameter_events", "rosout")):
                continue
            if is_heavy_type(msg_type) and not (
                    include_lidar and msg_type.endswith(("LaserScan", "PointCloud2"))):
                continue
            if any(re.search(e, name) for e in exclude):
                continue
            chosen[name] = msg_type
            labels.setdefault(name, []).append(label)
    return chosen, labels


def depth_topics(topics, exclude=()):
    return {name: msg_type for name, msg_type in topics.items()
            if is_image_type(msg_type)
            and any(re.search(DEPTH_PATTERN, form) for form in _match_forms(name))
            and not any(re.search(e, name) for e in exclude)}


class CameraWriter:
    """Encodes one raw sensor_msgs/Image topic to MP4 and logs every frame's stamps."""

    def __init__(self, node, topic, out_dir, fps):
        from sensor_msgs.msg import Image

        self.topic, self.fps, self.rows, self.frames = topic, fps, [], 0
        self.path_mp4 = os.path.join(out_dir, safe_name(topic) + ".mp4")
        self.path_csv = os.path.join(out_dir, safe_name(topic) + ".csv")
        self.writer, self.shape = None, None
        self.sub = node.create_subscription(Image, "/" + topic, self.cb, qos_profile_sensor_data)

    def to_frame(self, msg):
        enc = msg.encoding.lower()
        dtype, channels = {
            "bgr8": (np.uint8, 3), "rgb8": (np.uint8, 3), "bgra8": (np.uint8, 4), "rgba8": (np.uint8, 4),
            "mono8": (np.uint8, 1), "16uc1": (np.uint16, 1), "mono16": (np.uint16, 1),
        }.get(enc, (None, 0))
        if dtype is None:
            return None
        itemsize = np.dtype(dtype).itemsize
        if len(msg.data) < msg.height * msg.step:
            return None
        row = msg.step // (itemsize * channels) if channels else 0
        if row < msg.width:
            return None
        img = np.frombuffer(msg.data, dtype=dtype).reshape(msg.height, row * channels)[:, :msg.width * channels]
        img = img.reshape(msg.height, msg.width, channels)
        if enc == "rgb8":
            img = img[:, :, ::-1]
        elif enc == "bgra8":
            img = img[:, :, :3]
        elif enc == "rgba8":
            img = img[:, :, [2, 1, 0]]
        elif enc == "mono8":
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        elif enc in ("16uc1", "mono16"):
            img = cv2.normalize(img.astype(np.float32), None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        h, w = img.shape[:2]
        return np.ascontiguousarray(img[:h - h % 2, :w - w % 2])

    def cb(self, msg):
        frame = self.to_frame(msg)
        if frame is None:
            return
        if self.writer is None:
            self.shape = (frame.shape[1], frame.shape[0])  # (width, height)
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            self.writer = cv2.VideoWriter(self.path_mp4, fourcc, self.fps, self.shape)
            if not self.writer.isOpened():
                print("  ! cannot open %s; frames of %s are dropped" % (self.path_mp4, self.topic), flush=True)
                self.writer = False
        if self.writer is False:
            return
        self.writer.write(frame)
        self.rows.append((self.frames, msg.header.stamp.sec + 1e-9 * msg.header.stamp.nanosec, time.time()))
        self.frames += 1

    def close(self):
        if self.writer:
            self.writer.release()
        with open(self.path_csv, "w") as fh:
            fh.write("frame,ros_stamp_s,wall_time_s\n")
            for row in self.rows:
                fh.write("%d,%.9f,%.6f\n" % row)

    def describe(self):
        return {"topic": self.topic, "mp4": self.path_mp4, "csv": self.path_csv, "frames": self.frames,
                "size_wh": self.shape, "nominal_fps": self.fps}


class MapWriter:
    """Save the latest /map OccupancyGrid without depending on nav2 map_saver."""

    def __init__(self, node, out_dir):
        self.out_dir, self.count, self.info = out_dir, 0, None
        self.sub = None
        try:
            from nav_msgs.msg import OccupancyGrid
        except ImportError:
            return
        self.sub = node.create_subscription(OccupancyGrid, "/map", self.cb, 10)

    def cb(self, msg):
        self.count += 1
        self.info = {
            "width": int(msg.info.width), "height": int(msg.info.height),
            "resolution": float(msg.info.resolution),
            "origin": {"x": float(msg.info.origin.position.x), "y": float(msg.info.origin.position.y),
                       "z": float(msg.info.origin.position.z),
                       "qx": float(msg.info.origin.orientation.x), "qy": float(msg.info.origin.orientation.y),
                       "qz": float(msg.info.origin.orientation.z), "qw": float(msg.info.origin.orientation.w)},
            "frame_id": msg.header.frame_id, "stamp_s": msg.header.stamp.sec + 1e-9 * msg.header.stamp.nanosec,
            "data": list(msg.data) if np is None else np.asarray(msg.data, dtype=np.int8).tobytes(),
        }

    def close(self):
        if self.info is None:
            return None
        os.makedirs(self.out_dir, exist_ok=True)
        info = self.info
        w, h = info["width"], info["height"]
        data = np.frombuffer(info.pop("data"), dtype=np.int8) if np is not None else info.pop("data")
        # nav_msgs/OccupancyGrid is row-major from y=0; PGM/map_server is top-left.
        rows = []
        if np is not None:
            grid = np.asarray(data, dtype=np.int8).reshape((h, w))
            for row in grid[::-1]:
                rows.append(bytes(205 if int(v) < 0 else (0 if int(v) >= 50 else 254) for v in row))
        pgm = os.path.join(self.out_dir, "map_from_topic.pgm")
        with open(pgm, "wb") as fh:
            fh.write(("P5\n%d %d\n255\n" % (w, h)).encode("ascii"))
            for row in rows:
                fh.write(row)
        yaml = os.path.join(self.out_dir, "map_from_topic.yaml")
        with open(yaml, "w") as fh:
            fh.write("image: map_from_topic.pgm\nresolution: %.9f\norigin: [%.9f, %.9f, 0.0]\n"
                     "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
                     % (info["resolution"], info["origin"]["x"], info["origin"]["y"]))
        meta = os.path.join(self.out_dir, "map_from_topic.json")
        with open(meta, "w") as fh:
            json.dump({"messages": self.count, **info}, fh, indent=2)
        return {"pgm": pgm, "yaml": yaml, "json": meta, "messages": self.count, "info": info}


def _gdk_jsonable(value, depth=0, max_depth=4):
    """Convert GDK/protobuf/pybind return values into JSON-safe summaries."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        return round(value, 6)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<bytes %d>" % len(value)
    if depth >= max_depth:
        return str(value)[:200]
    if isinstance(value, dict):
        return {str(k): _gdk_jsonable(v, depth + 1, max_depth) for k, v in list(value.items())[:60]}
    if isinstance(value, (list, tuple)):
        return [_gdk_jsonable(v, depth + 1, max_depth) for v in list(value)[:60]]
    attrs = []
    for name in dir(value):
        if name.startswith("_"):
            continue
        try:
            attr = getattr(value, name)
        except Exception:  # noqa: BLE001
            continue
        if callable(attr):
            continue
        attrs.append(name)
    if attrs:
        out = {}
        for name in attrs[:60]:
            try:
                out[name] = _gdk_jsonable(getattr(value, name), depth + 1, max_depth)
            except Exception as exc:  # noqa: BLE001
                out[name] = "<error %s>" % exc
        return out
    return str(value)[:200]


def _gdk_field(obj, name, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _gdk_quat_yaw(qx, qy, qz, qw):
    return math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))


def _gdk_pose(result):
    """Normalize TF lookup / get_curr_pose_hd result to a flat pose dict."""
    if result is None:
        return None
    if isinstance(result, (list, tuple)):
        if not result:
            return None
        result = result[0]
    if result is None:
        return None
    trans = _gdk_field(result, "translation")
    if trans is None:
        trans = _gdk_field(result, "position")
    rot = _gdk_field(result, "rotation")
    if rot is None:
        rot = _gdk_field(result, "orientation")
    if trans is None:
        return None
    try:
        x = float(_gdk_field(trans, "x", 0.0))
        y = float(_gdk_field(trans, "y", 0.0))
        z = float(_gdk_field(trans, "z", 0.0))
        qx = float(_gdk_field(rot, "x", 0.0))
        qy = float(_gdk_field(rot, "y", 0.0))
        qz = float(_gdk_field(rot, "z", 0.0))
        qw = float(_gdk_field(rot, "w", 1.0))
    except (TypeError, ValueError):
        return None
    return {"x": x, "y": y, "z": z, "qx": qx, "qy": qy, "qz": qz, "qw": qw,
            "yaw": _gdk_quat_yaw(qx, qy, qz, qw)}


def _gdk_joint_payload(raw):
    if raw is None:
        return None
    timestamp = _gdk_field(raw, "timestamp", _gdk_field(raw, "timestamp_ns"))
    states = _gdk_field(raw, "states")
    names, positions, velocities, modes, error_codes = [], [], [], [], []
    if isinstance(states, (list, tuple)):
        for st in states:
            names.append(str(_gdk_field(st, "name", "")))
            pos = _gdk_field(st, "position", _gdk_field(st, "motor_position"))
            positions.append(_gdk_jsonable(pos))
            velocities.append(_gdk_jsonable(_gdk_field(st, "velocity")))
            modes.append(_gdk_jsonable(_gdk_field(st, "mode")))
            error_codes.append(_gdk_jsonable(_gdk_field(st, "error_code")))
    else:
        names = list(_gdk_field(raw, "name") or [])
        for key, dst in (("position", positions), ("motor_position", positions),
                         ("velocity", velocities), ("mode", modes), ("error_code", error_codes)):
            vals = _gdk_field(raw, key)
            if isinstance(vals, (list, tuple)) and len(vals) >= len(names) and not dst:
                dst.extend(_gdk_jsonable(v) for v in vals)
    payload = {"timestamp_ns": _gdk_jsonable(timestamp), "names": names,
               "positions": positions, "velocities": velocities,
               "modes": modes, "error_codes": error_codes}
    if not names:
        payload["raw"] = _gdk_jsonable(raw, max_depth=3)
    return payload


def _gdk_end_payload(raw):
    if raw is None:
        return None
    out = {}
    for side in ("left_end_state", "right_end_state"):
        side_state = _gdk_field(raw, side)
        if side_state is None:
            out[side] = None
            continue
        names = _gdk_field(side_state, "names")
        end_states = _gdk_field(side_state, "end_states")
        entries = []
        if isinstance(end_states, (list, tuple)):
            for idx, st in enumerate(end_states):
                entry = {"name": names[idx] if isinstance(names, (list, tuple)) and idx < len(names) else None}
                for key in ("id", "enable", "position", "velocity", "effort", "current",
                            "voltage", "temperature", "status", "err_code"):
                    entry[key] = _gdk_jsonable(_gdk_field(st, key))
                if entry.get("position") is None and not isinstance(st, dict):
                    entry["raw"] = _gdk_jsonable(st, max_depth=2)
                entries.append(entry)
        out[side] = {"controlled": _gdk_jsonable(_gdk_field(side_state, "controlled")),
                     "type": _gdk_jsonable(_gdk_field(side_state, "type")),
                     "names": _gdk_jsonable(names), "end_states": entries}
    return out


def _gdk_sequence(obj):
    if obj is None:
        return []
    if isinstance(obj, (list, tuple)):
        return list(obj)
    try:
        return list(obj)
    except Exception:  # noqa: BLE001
        pass
    try:
        return [obj[i] for i in range(int(obj.size()))]
    except Exception:  # noqa: BLE001
        return []


def _gdk_motion_payload(raw):
    if raw is None:
        return None
    payload = _gdk_jsonable(raw, max_depth=2)
    frame_names = _gdk_sequence(_gdk_field(raw, "frame_names"))
    frame_poses = _gdk_sequence(_gdk_field(raw, "frame_poses"))
    frame_twists = _gdk_sequence(_gdk_field(raw, "frame_twists"))
    frame_wrenches = _gdk_sequence(_gdk_field(raw, "frame_wrenches"))
    payload["frame_names"] = [str(n) for n in frame_names]
    payload["frame_poses"] = [_gdk_pose(p) or _gdk_jsonable(p, max_depth=2) for p in frame_poses]
    payload["frame_twists"] = [_gdk_jsonable(t, max_depth=2) for t in frame_twists]
    payload["frame_wrenches"] = [_gdk_jsonable(w, max_depth=2) for w in frame_wrenches]
    return payload


class GdkCameraWriter:
    """Encode one read-only GDK camera stream into MP4 + per-frame CSV."""

    def __init__(self, slot, camera_type_name, out_dir, fps, save_jpegs=False):
        self.slot = slot
        self.camera_type_name = camera_type_name
        self.out_dir = out_dir
        self.nominal_fps = float(fps)
        self.save_jpegs = bool(save_jpegs)
        slug = {"head": "gdk_head_color", "left": "gdk_hand_left_color",
                "right": "gdk_hand_right_color"}.get(slot, "gdk_" + safe_name(camera_type_name))
        self.path_mp4 = os.path.join(out_dir, slug + ".mp4")
        self.path_csv = os.path.join(out_dir, slug + ".csv")
        self.jpeg_dir = os.path.join(out_dir, "jpegs", slug) if self.save_jpegs else None
        self.writer, self.shape, self.frames = None, None, 0
        self.rows, self.last_ts, self.last_desc = [], None, None
        self.errors = []
        self.ffmpeg_proc = None
        self.ffmpeg_failed = False

    def _err(self, message):
        if len(self.errors) < 20 and message not in self.errors:
            self.errors.append(message)

    def _ensure_writer(self, frame):
        if self.writer is not None:
            return True
        if cv2 is None or np is None:
            self._err("cv2/numpy unavailable")
            return False
        h, w = frame.shape[:2]
        w, h = max(2, w - (w % 2)), max(2, h - (h % 2))
        if (h, w) != frame.shape[:2]:
            frame = frame[:h, :w]
        self.shape = [int(w), int(h)]
        self.writer = cv2.VideoWriter(self.path_mp4, cv2.VideoWriter_fourcc(*"mp4v"),
                                      self.nominal_fps, (w, h))
        if not self.writer.isOpened():
            self._err("cv2.VideoWriter failed to open %s" % self.path_mp4)
            self.writer = None
            return False
        return True

    def _start_ffmpeg(self, width, height):
        """Fallback when cv2 is unusable: pipe GDK JPEG frames to ffmpeg."""
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "mjpeg",
               "-framerate", "%.3f" % max(1.0, self.nominal_fps), "-i", "pipe:0",
               "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
               self.path_mp4]
        try:
            self.ffmpeg_proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:  # noqa: BLE001
            self.ffmpeg_failed = True
            self._err("ffmpeg start failed: %s" % exc)
            return False
        self.shape = [int(width), int(height)]
        return True

    def _write_ffmpeg(self, raw, width, height, wall_time, ts):
        if self.ffmpeg_proc is None and not self.ffmpeg_failed:
            if not self._start_ffmpeg(width or 640, height or 400):
                return False
        try:
            self.ffmpeg_proc.stdin.write(raw)
            self.ffmpeg_proc.stdin.flush()
            if self.save_jpegs:
                os.makedirs(self.jpeg_dir, exist_ok=True)
                with open(os.path.join(self.jpeg_dir, str(ts or self.frames) + ".jpg"), "wb") as fh:
                    fh.write(raw)
            self.rows.append((self.frames, ts / 1e9 if ts else 0.0, wall_time))
            self.frames += 1
            return True
        except Exception as exc:  # noqa: BLE001
            self.ffmpeg_failed = True
            self._err("ffmpeg write failed: %s" % exc)
            return False

    def write_image(self, image, wall_time):
        data = getattr(image, "data", None)
        if data is None:
            self._err("image has no data")
            return False
        ts = int(getattr(image, "timestamp_ns", 0) or 0)
        key = ts if ts else None
        if key is not None and key == self.last_ts:
            return False
        self.last_ts = key
        enc = str(getattr(image, "encoding", ""))
        color_format = str(getattr(image, "color_format", ""))
        raw = bytes(data) if not isinstance(data, bytes) else data
        self.last_desc = {"width": int(getattr(image, "width", 0) or 0),
                          "height": int(getattr(image, "height", 0) or 0),
                          "encoding": enc, "color_format": color_format,
                          "bit_depth": int(getattr(image, "bit_depth", 0) or 0)}
        if cv2 is None or np is None:
            if ("JPEG" in enc.upper() or raw[:2] == b"\xff\xd8") and shutil.which("ffmpeg"):
                return self._write_ffmpeg(raw, self.last_desc["width"], self.last_desc["height"],
                                          wall_time, ts)
            self._err("cv2/numpy unavailable")
            return False
        frame = None
        if "JPEG" in enc.upper() or raw[:2] == b"\xff\xd8":
            arr = np.frombuffer(raw, dtype=np.uint8)
            frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        else:
            w, h = self.last_desc["width"], self.last_desc["height"]
            bd = self.last_desc["bit_depth"] or 8
            if w > 0 and h > 0 and bd == 8:
                arr = np.frombuffer(raw, dtype=np.uint8)
                cf = color_format.upper()
                if "RGB" in cf and arr.size >= w * h * 3:
                    frame = cv2.cvtColor(arr[:w * h * 3].reshape((h, w, 3)), cv2.COLOR_RGB2BGR)
                elif "BGR" in cf and arr.size >= w * h * 3:
                    frame = arr[:w * h * 3].reshape((h, w, 3)).copy()
                elif "GRAY" in cf and arr.size >= w * h:
                    frame = cv2.cvtColor(arr[:w * h].reshape((h, w)), cv2.COLOR_GRAY2BGR)
        if frame is None:
            self._err("unsupported image encoding=%s color_format=%s" % (enc, color_format))
            return False
        if not self._ensure_writer(frame):
            return False
        h, w = self.shape[1], self.shape[0]
        if frame.shape[1] != w or frame.shape[0] != h:
            frame = frame[:h, :w]
        self.writer.write(frame)
        if self.save_jpegs:
            os.makedirs(self.jpeg_dir, exist_ok=True)
            stem = str(key or self.frames)
            path = os.path.join(self.jpeg_dir, stem + ".jpg")
            if "JPEG" in enc.upper() or raw[:2] == b"\xff\xd8":
                with open(path, "wb") as fh:
                    fh.write(raw)
            else:
                cv2.imwrite(path, frame)
        self.rows.append((self.frames, ts / 1e9 if ts else 0.0, wall_time))
        self.frames += 1
        return True

    def close(self):
        # Write the timestamp CSV first so it survives a slow or interrupted video finalization.
        with open(self.path_csv, "w") as fh:
            fh.write("frame,gdk_timestamp_s,wall_time_s\n")
            for row in self.rows:
                fh.write("%d,%.9f,%.6f\n" % row)
        if self.writer:
            self.writer.release()
            self.writer = None
        if self.ffmpeg_proc is not None:
            try:
                if self.ffmpeg_proc.stdin:
                    self.ffmpeg_proc.stdin.close()
                self.ffmpeg_proc.wait(timeout=60)
            except Exception as exc:  # noqa: BLE001
                self._err("ffmpeg close: %s" % exc)
                try:
                    self.ffmpeg_proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            self.ffmpeg_proc = None

    def describe(self):
        return {"slot": self.slot, "camera_type": self.camera_type_name,
                "mp4": self.path_mp4 if self.frames else None,
                "csv": self.path_csv if self.frames else None,
                "jpeg_dir": self.jpeg_dir if self.save_jpegs and self.frames else None,
                "frames": self.frames, "size_wh": self.shape,
                "nominal_fps": self.nominal_fps,
                "last_image": self.last_desc, "errors": self.errors}


# A warm worker owns a single ROS context and one thread-affine GDK connection.
# Recording handles and writers are always per request. No timed slicing.
_WARM = None


class GdkRecorder:
    """Read-only background recorder using the robot's GDK Python API.

    Only read/query APIs are called (get_joint_states, get_end_state,
    get_whole_body_status, get_chassis_power_state, get_chest_power_state,
    get_motion_control_status, get_joint_limits, Slam.get_slam_state,
    Slam.get_curr_pose_hd, Pnc.get_task_state, Map.get_curr_map/get_all_map,
    TF.get_all_frame_names/lookup_transform_latest, Camera.get_latest_image).
    It never calls any motion, navigation or control API.
    """

    CAMERA_TYPES = (
        ("head", ("kHeadColor", "kHeadColorRgb")),
        ("left", ("kHandLeftColor",)),
        ("right", ("kHandRightColor",)),
    )

    def __init__(self, state_dir, video_dir, fps=30.0, state_hz=50.0,
                 camera_timeout_ms=100, save_jpegs=False):
        self.state_dir, self.video_dir = state_dir, video_dir
        self.fps, self.state_hz = float(fps), float(state_hz)
        self.camera_timeout_ms, self.save_jpegs = int(camera_timeout_ms), bool(save_jpegs)
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.thread = None
        self.counts, self.errors = {}, {}
        self.tf_frames, self.tf_frames_file = [], None
        self.files = {}
        self.camera_writers = {}
        self.camera_descs = {}
        self.gdk_init_result, self.gdk_release_result = None, None
        self.started_at = self.stopped_at = None

    def _error(self, label, exc):
        self.errors.setdefault(label, {"count": 0, "last": None})
        self.errors[label]["count"] += 1
        self.errors[label]["last"] = "%s: %s" % (type(exc).__name__, exc)

    def _ok(self, label):
        self.counts[label] = self.counts.get(label, 0) + 1

    def _call(self, label, fn):
        try:
            value = fn()
            self._ok(label)
            return value
        except Exception as exc:  # noqa: BLE001 - keep recording other channels
            self._error(label, exc)
            return None

    def start(self):
        """Start the thread and wait until GDK init finished (or failed)."""
        if _WARM is not None:
            self.future = _WARM.pool.submit(self._run)
        else:
            self.thread = threading.Thread(target=self._run, name="gdk-recorder", daemon=True)
            self.thread.start()
        self.ready.wait(20.0)
        return self

    def stop(self):
        self.stop_event.set()
        if _WARM is not None:
            self.future.result(timeout=180)
        if self.thread is not None:
            self.thread.join(timeout=180.0)
            if self.thread.is_alive():
                print("  ! GDK recorder thread still closing after 180 s", flush=True)
        return self.describe()

    def _run(self):
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.video_dir, exist_ok=True)
        raw = agibot_gdk = None
        handles = {}
        state_files = {}
        camera, robot, tf, pnc, slam, gmap = None, None, None, None, None, None
        try:
            import agibot_gdk  # noqa: F401
            if _WARM is not None and _WARM.handles:
                robot, camera, tf, pnc, slam, gmap = _WARM.handles
                self.gdk_init_result = "resident"
            else:
                self.gdk_init_result = str(agibot_gdk.gdk_init())
                time.sleep(2.0)  # GDK needs a short settle time after gdk_init
                robot = agibot_gdk.Robot()
                camera = agibot_gdk.Camera()
                tf = agibot_gdk.TF()
                pnc = agibot_gdk.Pnc()
                slam = agibot_gdk.Slam()
                gmap = agibot_gdk.Map()

                if _WARM is not None:
                    _WARM.handles = (robot, camera, tf, pnc, slam, gmap)

            names = {"joints": "joints.jsonl", "end_effector": "end_effector.jsonl",
                     "base_pose": "base_pose.jsonl", "curr_pose_hd": "curr_pose_hd.jsonl",
                     "motion_control_status": "motion_control_status.jsonl",
                     "pnc_task_state": "pnc_task_state.jsonl", "status": "status.jsonl"}
            for key, fname in names.items():
                path = os.path.join(self.state_dir, fname)
                state_files[key] = open(path, "a", encoding="utf-8")
                self.files[key] = path

            limits = self._call("joint_limits", robot.get_joint_limits)
            if limits is not None:
                path = os.path.join(self.state_dir, "joint_limits.json")
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(_gdk_jsonable(limits, max_depth=5), fh, indent=2, ensure_ascii=False)
                self.files["joint_limits"] = path

            corner = (_gdk_field(agibot_gdk, "Corner") if hasattr(agibot_gdk, "Corner") else None)
            corner = corner or getattr(agibot_gdk, "CornerType", None) or getattr(agibot_gdk, "Corner", None)
            frames = self._call("tf_frames", tf.get_all_frame_names)
            if frames is not None:
                self.tf_frames = [str(f) for f in _gdk_sequence(frames)]
                self.tf_frames_file = os.path.join(self.state_dir, "tf_frames.json")
                with open(self.tf_frames_file, "w", encoding="utf-8") as fh:
                    json.dump(self.tf_frames, fh, indent=2, ensure_ascii=False)

            camera_type_cls = getattr(agibot_gdk, "CameraType", None)
            for slot, type_names in self.CAMERA_TYPES:
                chosen = None
                for type_name in type_names:
                    if camera_type_cls is not None and hasattr(camera_type_cls, type_name):
                        chosen = (type_name, getattr(camera_type_cls, type_name))
                        break
                if chosen is None:
                    self.errors["camera_" + slot] = {"count": 1,
                                                     "last": "CameraType member not found: %s" % (type_names,)}
                    continue
                writer = GdkCameraWriter(slot, chosen[0], self.video_dir, self.fps, self.save_jpegs)
                writer.camera_type = chosen[1]
                self.camera_writers[slot] = writer

            self.started_at = time.time()
            self.ready.set()
            self._loop(robot, camera, tf, pnc, slam, gmap, state_files)
        except Exception as exc:  # noqa: BLE001
            self._error("fatal", exc)
            self.ready.set()
        finally:
            if _WARM is not None:
                for fh in state_files.values():
                    fh.flush()
                    fh.close()
                if _WARM.job.joinpath("finish").exists() and "fatal" not in self.errors:
                    _WARM.job.joinpath("sealed").touch(exist_ok=False)
            for writer in self.camera_writers.values():
                try:
                    writer.close()
                except Exception as exc:  # noqa: BLE001
                    writer._err("close: %s" % exc)
                self.camera_descs[writer.slot] = writer.describe()
            for fh in state_files.values():
                try:
                    fh.close()
                except Exception:  # noqa: BLE001
                    pass
            if _WARM is None:
                if camera is not None:
                    try:
                        self._call("camera_close", camera.close_camera)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    self.gdk_release_result = str(agibot_gdk.gdk_release())
                except Exception as exc:  # noqa: BLE001
                    self._error("gdk_release", exc)
            self.stopped_at = time.time()

    def _write(self, fhs, key, payload):
        fh = fhs.get(key)
        if fh is not None:
            fh.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _loop(self, robot, camera, tf, pnc, slam, gmap, fhs):
        tick = 1.0 / max(1.0, self.state_hz)
        cam_period = 1.0 / max(0.5, self.fps)
        next_cam = 0.0
        next_flush = time.time() + 1.0
        i = 0
        while not self.stop_event.is_set():
            t0 = time.time()
            wall = t0
            if i % 1 == 0:
                joints = self._call("joints", robot.get_joint_states)
                if joints is not None:
                    self._write(fhs, "joints", {"wall_time": wall,
                                                "joints": _gdk_joint_payload(joints)})
                pose = {"wall_time": wall}
                any_tf = False
                for frame_a, frame_b, key in (("map", "base_link", "map_base_link"),
                                              ("odom", "base_link", "odom_base_link"),
                                              ("base_link", "arm_l_end_link", "left_ee"),
                                              ("base_link", "arm_r_end_link", "right_ee")):
                    res = self._call("tf", lambda a=frame_a, b=frame_b: tf.lookup_transform_latest(a, b))
                    if res is not None:
                        any_tf = True
                        pose[key] = _gdk_pose(res) or _gdk_jsonable(res, max_depth=2)
                if any_tf:
                    self._write(fhs, "base_pose", pose)
                if i % 5 == 0:
                    hd = self._call("curr_pose_hd", slam.get_curr_pose_hd)
                    if hd is not None:
                        self._write(fhs, "curr_pose_hd",
                                    {"wall_time": wall, "pose": _gdk_pose(hd) or _gdk_jsonable(hd)})
            if i % 2 == 0:
                ends = self._call("end_effector", robot.get_end_state)
                if ends is not None:
                    self._write(fhs, "end_effector", {"wall_time": wall,
                                                      "end_state": _gdk_end_payload(ends)})
            if i % 5 == 0:
                motion = self._call("motion_control_status", robot.get_motion_control_status)
                if motion is not None:
                    self._write(fhs, "motion_control_status",
                                {"wall_time": wall, "status": _gdk_motion_payload(motion)})
                task = self._call("pnc_task_state", pnc.get_task_state)
                if task is not None:
                    self._write(fhs, "pnc_task_state",
                                {"wall_time": wall, "task_state": _gdk_jsonable(task, max_depth=3)})
            if i % 25 == 0:
                status = {"wall_time": wall}
                for key, fn in (("whole_body_status", robot.get_whole_body_status),
                                ("chassis_power_state", robot.get_chassis_power_state),
                                ("chest_power_state", robot.get_chest_power_state),
                                ("slam_state", slam.get_slam_state),
                                ("map_curr", gmap.get_curr_map),
                                ("map_all", gmap.get_all_map)):
                    val = self._call(key, fn)
                    if val is not None:
                        status[key] = _gdk_jsonable(val, max_depth=3)
                if len(status) > 1:
                    self._write(fhs, "status", status)
            if wall >= next_cam:
                for slot, writer in self.camera_writers.items():
                    try:
                        image = camera.get_latest_image(writer.camera_type, self.camera_timeout_ms)
                        if image is not None and writer.write_image(image, time.time()):
                            self._ok("camera_" + slot)
                    except Exception as exc:  # noqa: BLE001
                        self._error("camera_" + slot, exc)
                next_cam = wall + cam_period
            if time.time() >= next_flush:
                for fh in fhs.values():
                    try:
                        fh.flush()
                    except Exception:  # noqa: BLE001
                        pass
                next_flush = time.time() + 1.0
            i += 1
            remaining = tick - (time.time() - t0)
            if remaining > 0:
                self.stop_event.wait(min(remaining, 1.0))

    def describe(self):
        return {
            "ok": bool(self.counts.get("joints", 0) > 0 or self.counts.get("tf", 0) > 0),
            "read_only": True,
            "gdk_init": self.gdk_init_result,
            "gdk_release": self.gdk_release_result,
            "started_at": self.started_at, "stopped_at": self.stopped_at,
            "duration_s": (self.stopped_at - self.started_at)
            if self.started_at and self.stopped_at else None,
            "requested": {"camera_fps": self.fps, "state_hz": self.state_hz,
                          "camera_timeout_ms": self.camera_timeout_ms,
                          "save_jpegs": self.save_jpegs},
            "counts": dict(self.counts), "errors": dict(self.errors),
            "tf_frames_count": len(self.tf_frames), "tf_frames_file": self.tf_frames_file,
            "files": dict(self.files),
            "cameras": {slot: (self.camera_descs.get(slot) or writer.describe())
                        for slot, writer in self.camera_writers.items()},
        }


class LuminaMapWriter:
    """Save /lumina/map/* custom map messages (HmiMapInfo / HmiMap / MapState)."""

    TOPICS = (
        ("hmi_map", "/lumina/map/get_map_rsp", "aimdk_msgs/msg/HmiMapInfo"),
        ("curr_map", "/lumina/map/get_curr_map_rsp", "aimdk_msgs/msg/HmiMap"),
        ("map_state", "/lumina/map/map_state", "aimdk_msgs/msg/MapState"),
    )

    def __init__(self, node, out_dir):
        self.out_dir = out_dir
        self.subs = []
        self.skipped = {}
        self.errors = {}
        self.handles = {}
        self.counts = {"hmi_map": 0, "curr_map": 0, "map_state": 0}
        self.empty_hmi_maps = 0
        self.non_empty_hmi_maps = 0
        self.saved = []
        self.last_curr_map = None
        self.last_map_state = None
        try:
            from rosidl_runtime_py.convert import message_to_ordereddict
            from rosidl_runtime_py.utilities import get_message
        except ImportError as exc:
            self.skipped["(rosidl_runtime_py unavailable)"] = str(exc)
            return
        os.makedirs(self.out_dir, exist_ok=True)
        for kind, topic, msg_type in self.TOPICS:
            try:
                cls = get_message(msg_type)
            except Exception as exc:  # noqa: BLE001
                self.skipped[topic] = "%s: %s" % (type(exc).__name__, exc)
                continue
            cb = { "hmi_map": self._on_hmi_map, "curr_map": self._on_curr_map,
                   "map_state": self._on_map_state }[kind]
            try:
                self.subs.append(node.create_subscription(cls, topic, cb, qos_profile_sensor_data))
            except Exception as exc:  # noqa: BLE001
                self.skipped[topic] = "%s: %s" % (type(exc).__name__, exc)

    def _fh(self, kind):
        fh = self.handles.get(kind)
        if fh is None:
            path = os.path.join(self.out_dir, {
                "hmi_map": "hmi_map_responses.jsonl",
                "curr_map": "curr_map_responses.jsonl",
                "map_state": "map_state.jsonl"}[kind])
            fh = open(path, "a", encoding="utf-8")
            self.handles[kind] = fh
        return fh

    def _write_jsonl(self, kind, record):
        try:
            fh = self._fh(kind)
            fh.write(json.dumps(record, ensure_ascii=False, default=_json_default) + "\n")
            fh.flush()
        except Exception as exc:  # noqa: BLE001
            self.errors[kind] = "%s: %s" % (type(exc).__name__, exc)

    def _on_hmi_map(self, msg):
        self.counts["hmi_map"] += 1
        record = {"wall_time": time.time(), "topic": "/lumina/map/get_map_rsp"}
        try:
            mi = getattr(msg, "map_info", None)
            grid = getattr(mi, "grid_map", None) if mi is not None else None
            info = getattr(grid, "info", None) if grid is not None else None
            w = int(getattr(info, "width", 0) or 0) if info is not None else 0
            h = int(getattr(info, "height", 0) or 0) if info is not None else 0
            data = list(grid.data) if grid is not None else []
            summary = {
                "name": str(getattr(msg, "name", "")),
                "id": int(getattr(msg, "id", 0) or 0),
                "uuid": str(getattr(msg, "uuid", "")),
                "status": _gdk_jsonable(getattr(msg, "status", None)),
                "counter": _gdk_jsonable(getattr(msg, "counter", None)),
                "width": w, "height": h,
                "resolution": _gdk_jsonable(getattr(info, "resolution", None)) if info else None,
                "data_len": len(data),
                "walls": len(getattr(msg, "walls", []) or []),
                "infeasible_areas": len(getattr(msg, "infeasible_areas", []) or []),
                "guide_pts": len(getattr(msg, "guide_pts", []) or []),
            }
            if info is not None:
                origin = getattr(info, "origin", None)
                pos = getattr(origin, "position", None) if origin is not None else None
                ori = getattr(origin, "orientation", None) if origin is not None else None
                if pos is not None:
                    summary["origin"] = {
                        "x": float(getattr(pos, "x", 0.0)), "y": float(getattr(pos, "y", 0.0)),
                        "z": float(getattr(pos, "z", 0.0))}
                if ori is not None:
                    qx, qy, qz, qw = (float(getattr(ori, a, d)) for a, d in
                                     (("x", 0.0), ("y", 0.0), ("z", 0.0), ("w", 1.0)))
                    summary["origin"]["qx"], summary["origin"]["qy"] = qx, qy
                    summary["origin"]["qz"], summary["origin"]["qw"] = qz, qw
                    summary["origin"]["yaw"] = _gdk_quat_yaw(qx, qy, qz, qw)
                summary["frame_id"] = str(getattr(getattr(grid, "header", None), "frame_id", ""))
            if w > 0 and h > 0 and len(data) >= w * h:
                self.non_empty_hmi_maps += 1
                files = self._save_grid(w, h, data, summary)
                summary["saved"] = files
                self.saved.append({"summary": summary, "files": files})
            else:
                self.empty_hmi_maps += 1
            record["summary"] = summary
        except Exception as exc:  # noqa: BLE001
            self.errors["hmi_map_parse"] = "%s: %s" % (type(exc).__name__, exc)
            record["error"] = self.errors["hmi_map_parse"]
        self._write_jsonl("hmi_map", record)

    def _save_grid(self, w, h, data, summary):
        os.makedirs(self.out_dir, exist_ok=True)
        idx = len(self.saved)
        stem = "hmi_map" if idx == 0 else "hmi_map_%d" % idx
        pgm = os.path.join(self.out_dir, stem + ".pgm")
        yaml = os.path.join(self.out_dir, stem + ".yaml")
        meta = os.path.join(self.out_dir, stem + ".json")
        if np is not None:
            arr = np.asarray(data, dtype=np.int16)[:w * h].reshape((h, w))
            occupied = int(np.count_nonzero(arr >= 50))
            unknown = int(np.count_nonzero(arr < 0))
            free = int(w * h - occupied - unknown)
            with open(pgm, "wb") as fh:
                fh.write(("P5\n%d %d\n255\n" % (w, h)).encode("ascii"))
                # OccupancyGrid is row-major from y=0; PGM is top-left.
                for row in arr[::-1]:
                    fh.write(bytes(205 if int(v) < 0 else (0 if int(v) >= 50 else 254) for v in row))
        else:
            occupied = unknown = None
            free = None
        origin = summary.get("origin", {})
        with open(yaml, "w") as fh:
            fh.write("image: %s.pgm\nresolution: %.9f\norigin: [%.9f, %.9f, %.9f]\n"
                     "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
                     % (stem, float(summary.get("resolution") or 0.05),
                        float(origin.get("x", 0.0)), float(origin.get("y", 0.0)),
                        float(origin.get("yaw", 0.0))))
        meta_payload = dict(summary)
        meta_payload.update({"occupied_cells": occupied, "free_cells": free, "unknown_cells": unknown})
        with open(meta, "w") as fh:
            json.dump(meta_payload, fh, indent=2, ensure_ascii=False, default=_json_default)
        return {"pgm": pgm, "yaml": yaml, "json": meta,
                "occupied_cells": occupied, "free_cells": free, "unknown_cells": unknown}

    def _on_curr_map(self, msg):
        self.counts["curr_map"] += 1
        summary = {
            "id": int(getattr(msg, "id", 0) or 0), "name": str(getattr(msg, "name", "")),
            "is_curr_map": bool(getattr(msg, "is_curr_map", False)),
            "uuid": str(getattr(msg, "uuid", "")),
            "counter": _gdk_jsonable(getattr(msg, "counter", None))}
        self.last_curr_map = summary
        self._write_jsonl("curr_map", {"wall_time": time.time(),
                                       "topic": "/lumina/map/get_curr_map_rsp",
                                       "message": summary})

    def _on_map_state(self, msg):
        self.counts["map_state"] += 1
        header = getattr(msg, "header", None)
        summary = {
            "id": _gdk_jsonable(getattr(msg, "id", None)),
            "version": _gdk_jsonable(getattr(msg, "version", None)),
            "detail": str(getattr(msg, "detail", "")),
            "frame_id": str(getattr(header, "frame_id", "")),
            "stamp_s": (float(getattr(getattr(header, "stamp", None), "sec", 0) or 0)
                        + 1e-9 * float(getattr(getattr(header, "stamp", None), "nanosec", 0) or 0))}
        self.last_map_state = summary
        self._write_jsonl("map_state", {"wall_time": time.time(),
                                        "topic": "/lumina/map/map_state",
                                        "message": summary})

    def close(self):
        for fh in self.handles.values():
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass

    def describe(self):
        return {
            "ok": self.counts["hmi_map"] > 0 or self.counts["curr_map"] > 0 or self.counts["map_state"] > 0,
            "subscriptions": [t for _, t, _ in self.TOPICS],
            "counts": dict(self.counts),
            "empty_hmi_maps": self.empty_hmi_maps,
            "non_empty_hmi_maps": self.non_empty_hmi_maps,
            "saved": self.saved,
            "last_curr_map": self.last_curr_map,
            "last_map_state": self.last_map_state,
            "skipped": self.skipped, "errors": self.errors,
            "files": {kind: os.path.join(self.out_dir, name) for kind, name in
                      (("hmi_map", "hmi_map_responses.jsonl"),
                       ("curr_map", "curr_map_responses.jsonl"),
                       ("map_state", "map_state.jsonl")) if kind in self.handles},
        }


class EventLog:
    """Live JSONL copy of task/QR event topics.

    rosbag2 is the authoritative raw record.  This sidecar makes QR skill
    requests/responses readable immediately and even when a custom message
    type has no rosbags definition on the export machine.
    """

    def __init__(self, node, path, topics, labels, extra_topics=()):
        self.path, self.fh, self.count, self.topics, self.skipped, self.subs = \
            path, None, 0, [], {}, []
        try:
            from rosidl_runtime_py.convert import message_to_ordereddict
            from rosidl_runtime_py.utilities import get_message
        except ImportError:
            self.skipped["(rosidl_runtime_py unavailable)"] = "events.jsonl not written"
            return
        wanted = [name for name, labs in labels.items() if EVENT_LABELS.intersection(labs)]
        wanted += [norm(n) for n in extra_topics]
        seen = set()
        for name in sorted(set(wanted)):
            if name in seen or name not in topics:
                continue
            seen.add(name)
            msg_type = topics[name]
            if is_image_type(msg_type):
                continue
            try:
                cls = get_message(msg_type)
            except Exception as exc:  # noqa: BLE001
                self.skipped["/" + name] = "%s: %s" % (type(exc).__name__, exc)
                continue

            def cb(msg, _name=name, _type=msg_type):
                try:
                    payload = json.loads(json.dumps(message_to_ordereddict(msg), default=_json_default))
                except Exception as exc:  # noqa: BLE001 - never let logging stop recording
                    payload = {"error": "%s: %s" % (type(exc).__name__, exc)}
                if self.fh is None:
                    os.makedirs(os.path.dirname(self.path), exist_ok=True)
                    self.fh = open(self.path, "a")
                self.fh.write(json.dumps({"wall_time": time.time(), "topic": "/" + _name,
                                          "type": _type, "message": payload}, ensure_ascii=False) + "\n")
                self.fh.flush()
                self.count += 1

            try:
                self.subs.append(node.create_subscription(cls, "/" + name, cb, 10))
                self.topics.append("/" + name)
            except Exception as exc:  # noqa: BLE001
                self.skipped["/" + name] = "%s: %s" % (type(exc).__name__, exc)

    def close(self):
        if self.fh:
            self.fh.close()

    def describe(self):
        return {"path": self.path if self.count else None, "messages": self.count,
                "topics": self.topics, "skipped": self.skipped}


def _json_default(obj):
    if isinstance(obj, (bytes, bytearray)):
        return {"bytes": len(obj)}
    if np is not None and isinstance(obj, np.ndarray):
        return obj.tolist()
    if hasattr(obj, "tolist"):
        return obj.tolist()
    return str(obj)


def running_forwarders():
    try:
        out = subprocess.run(["pgrep", "-af", "gdk_(camera|controller|imu|lidar)"],
                             capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001
        return []
    return [line.strip() for line in out.stdout.splitlines() if "pgrep" not in line]


def find_map_candidates(limit=200):
    """Map files that look like a navigation map, so the real map directory can be passed with --map-dir."""
    roots = [r for r in MAP_SEARCH_ROOTS if os.path.isdir(r)]
    if not roots:
        return []
    cmd = ["find", "-maxdepth", "7", *roots,
           "-type", "f", "(", "-name", "*.pgm", "-o", "-name", "*.bt", "-o", "-iname", "*map*.yaml",
           "-o", "-iname", "*map*.json", "-o", "-iname", "*.pbstream", ")",
           "-not", "-path", "*/install/*", "-not", "-path", "*/build/*", "-not", "-path", "*/.cache/*",
           "-not", "-path", "*/site-packages/*", "-not", "-path", "*/share/*"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.splitlines()
    except Exception:  # noqa: BLE001
        return []
    return out[:limit]


def dir_size(path):
    return sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(path) for f in fs)


def _copy_dir(src, dst, ignore_images=False):
    ignore = shutil.ignore_patterns("images", "*.jpg", "*.jpeg", "*.png") if ignore_images else None
    shutil.copytree(src, dst, symlinks=True, ignore=ignore)
    return sum(len(fs) for _, _, fs in os.walk(dst))


def copy_config(out, dirs, include_images=False):
    os.makedirs(out, exist_ok=True)
    copied, skipped = [], []
    for src in dirs:
        src = os.path.expanduser(src)
        if not src or not os.path.isdir(src):
            skipped.append({"from": src, "reason": "not a directory"})
            continue
        dst = os.path.join(out, safe_name(os.path.abspath(src)))
        try:
            files = _copy_dir(src, dst, ignore_images=not include_images and "/scenes" in src)
            copied.append({"from": src, "to": dst, "files": files})
        except Exception as exc:  # noqa: BLE001
            skipped.append({"from": src, "error": "%s: %s" % (type(exc).__name__, exc)})
    return {"copied": copied, "skipped": skipped}


def save_map(out, topics, map_dirs, use_map_saver, topic_map_info=None):
    os.makedirs(out, exist_ok=True)
    info = {"map_saver": None, "copied": [], "from_topic": topic_map_info,
            "candidates": find_map_candidates()}
    if use_map_saver and "map" in topics:
        target = os.path.join(out, "map")
        try:
            proc = subprocess.run(["ros2", "run", "nav2_map_server", "map_saver_cli", "-t", "/map", "-f", target],
                                  capture_output=True, text=True, timeout=60)
            info["map_saver"] = {"returncode": proc.returncode, "output": (proc.stdout + proc.stderr)[-800:]}
        except Exception as exc:  # noqa: BLE001 - a failed map save must not lose the recording
            info["map_saver"] = {"returncode": None, "output": "%s: %s" % (type(exc).__name__, exc)}
    for map_dir in map_dirs or []:
        try:
            base = os.path.basename(os.path.normpath(map_dir))
            dst = os.path.join(out, base)
            suffix = 2
            while os.path.exists(dst):
                dst = os.path.join(out, "%s_%d" % (base, suffix))
                suffix += 1
            shutil.copytree(map_dir, dst, symlinks=True)
            info["copied"].append({"from": map_dir, "to": dst})
        except Exception as exc:  # noqa: BLE001
            info["copied"].append({"from": map_dir, "error": "%s: %s" % (type(exc).__name__, exc)})
    return info


def select_storage(requested):
    """Prefer mcap because it embeds message definitions; fall back to sqlite3."""
    if requested != "auto":
        return requested
    try:
        proc = subprocess.run(["ros2", "pkg", "prefix", "rosbag2_storage_mcap"],
                              capture_output=True, text=True, timeout=5)
        if proc.returncode == 0:
            return "mcap"
    except Exception:  # noqa: BLE001
        pass
    return "sqlite3"


def bag_info(bag_dir, timeout=30):
    """Return (raw ros2 bag info text, {topic: count}); best effort."""
    try:
        proc = subprocess.run(["ros2", "bag", "info", bag_dir], capture_output=True, text=True, timeout=timeout)
        text = (proc.stdout or "") + (proc.stderr or "")
    except Exception as exc:  # noqa: BLE001
        return "%s: %s" % (type(exc).__name__, exc), {}
    counts = {}
    topic = None
    for line in text.splitlines():
        m = re.search(r"Topic:\s*(/\S+)", line)
        if m:
            topic = m.group(1)
        c = re.search(r"Count:\s*(\d+)", line)
        if c and topic:
            counts[topic] = int(c.group(1))
            topic = None
    return text, counts


def assess_completeness(cameras, state, labels, map_info, counts=None, config_info=None, gdk_info=None):
    """Check that one run contains every channel needed for full-task replay.

    Pure function (no ROS) so it can be unit-tested.  Returns a dict with
    ``ok``, ``missing`` (required channels absent), ``warnings`` and per-check
    booleans.  Channels recorded read-only through GDK (``gdk_info``) count
    the same as their ROS topic equivalents.
    """
    labels_by_topic = {name: set(labs) for name, labs in labels.items()}
    gdk_info = gdk_info or {}
    gdk_counts = gdk_info.get("counts", {}) or {}
    gdk_cameras = gdk_info.get("cameras", {}) or {}

    def selected(group):
        return sorted(name for name in state if group in labels_by_topic.get(name, set()))

    def recorded(group):
        topics = selected(group)
        if counts is None:
            return bool(topics)
        return any(counts.get("/" + name, 0) > 0 for name in topics)

    def gdk_camera_ok(slot):
        return int((gdk_cameras.get(slot) or {}).get("frames", 0)) > 0

    lumina = map_info.get("lumina", {}) or {}
    checks = {
        "cameras_three": all(slot in cameras or gdk_camera_ok(slot)
                             for slot in ("head", "left", "right")),
        "joints": recorded("joints") or gdk_counts.get("joints", 0) > 0,
        "end_effector": recorded("end_effector") or gdk_counts.get("end_effector", 0) > 0,
        "base_pose": (recorded("base_pose") or gdk_counts.get("base_pose", 0) > 0
                      or gdk_counts.get("curr_pose_hd", 0) > 0),
        "tf": recorded("tf") or gdk_counts.get("tf", 0) > 0,
        "task_events": recorded("task_events"),
        "map": bool(map_info.get("from_topic") or map_info.get("copied")
                    or (map_info.get("map_saver") or {}).get("returncode") == 0
                    or lumina.get("non_empty_hmi_maps", 0) > 0),
    }
    missing, warnings = [], []
    camera_labels = {"cameras_three": "head/left/right color cameras", "joints": "joint states (/hal/joint_state or /hal/arm_joint_state)",
                     "end_effector": "gripper / end-effector state", "base_pose": "base odom / localization",
                     "tf": "TF (/tf or /tf_static)", "task_events": "taskflow / QR skill events",
                     "map": "navigation map (/map or --map-dir)"}
    for key, ok in checks.items():
        if not ok:
            missing.append(camera_labels[key])
    for slot in ("head", "left", "right"):
        if slot in cameras:
            topic, msg_type = cameras[slot]
            if msg_type not in IMAGE_TYPES:
                warnings.append("camera %s topic /%s has non-standard type %s (recorded raw in bag)"
                                % (slot, topic, msg_type))
    if counts is not None:
        empty = sorted(t for t, n in counts.items() if n == 0)
        if empty:
            warnings.append("selected topics recorded 0 messages: " + ", ".join(empty[:12]))
    if not selected("camera_info"):
        warnings.append("no CameraInfo topic recorded; sensor calibration files are under config/ if present")
    if not selected("depth"):
        warnings.append("depth camera topics were not recorded (pass --include-depth)")
    if not config_info or not config_info.get("copied"):
        warnings.append("no calibration / QR scene config directory was copied (pass --copy-dir)")
    if "base_pose" in checks and not selected("task_events"):
        warnings.append("taskflow/QR event topics not published during the session")
    return {"ok": not missing, "checks": checks, "missing": missing, "warnings": warnings}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.expanduser("~/recordings"), help="parent directory for sessions")
    ap.add_argument("--serial", default="", help="robot serial, only used to name the session directory")
    ap.add_argument("--task-name", default="", help="label stored in session.json (e.g. full_task or fridge_open)")
    ap.add_argument("--scene-id", default="", help="QR scene id active during the run (metadata)")
    ap.add_argument("--template-id", default="", help="QR template id active during the run (metadata)")
    ap.add_argument("--discover", action="store_true", help="list topics and exit without recording")
    ap.add_argument("--duration", type=float, default=0, help="stop after this many seconds (0 = until Ctrl+C)")
    ap.add_argument("--head-topic", help="override the head camera topic")
    ap.add_argument("--left-topic", help="override the left wrist camera topic")
    ap.add_argument("--right-topic", help="override the right wrist camera topic")
    ap.add_argument("--extra-topic", action="append", default=[], help="always record this topic (repeatable)")
    ap.add_argument("--jsonl-topic", action="append", default=[], help="also write messages of this topic to events.jsonl")
    ap.add_argument("--exclude", action="append", default=[], metavar="REGEX",
                    help="skip topics whose name matches (repeatable)")
    ap.add_argument("--include-lidar", action="store_true", help="also record lidar scans / point clouds (much bigger bag)")
    ap.add_argument("--include-depth", action="store_true", help="also record depth camera streams into the bag")
    ap.add_argument("--bag-raw-cameras", action="store_true",
                    help="also record raw sensor_msgs/Image color cameras into the bag (larger, lossless)")
    ap.add_argument("--storage", default="auto", choices=["auto", "sqlite3", "mcap"],
                    help="rosbag2 storage plugin (auto prefers mcap, which embeds message definitions)")
    ap.add_argument("--fps", type=float, default=30, help="nominal fps for in-process MP4 encoding")
    ap.add_argument("--no-gdk", action="store_true",
                    help="disable the read-only GDK recorder (joints/grippers/pose/status/GDK cameras)")
    ap.add_argument("--gdk-state-hz", type=float, default=30.0,
                    help="GDK read-only state polling rate (joints/end-state/TF), default 30 Hz")
    ap.add_argument("--gdk-camera-fps", type=float, default=15.0,
                    help="nominal fps for GDK camera MP4 writers (default 15; every frame timestamp is in CSV)")
    ap.add_argument("--gdk-camera-timeout-ms", type=int, default=50,
                    help="Camera.get_latest_image timeout per camera in ms")
    ap.add_argument("--gdk-save-jpegs", action="store_true",
                    help="also save every GDK camera frame as JPEG under videos/jpegs/")
    ap.add_argument("--no-ros-cameras", action="store_true",
                    help="do not subscribe to ROS image camera topics (use GDK cameras only)")
    ap.add_argument("--map-dir", action="append", default=[], help="navigation map directory to copy (repeatable)")
    ap.add_argument("--no-map-saver", action="store_true", help="do not run nav2 map_saver on /map")
    ap.add_argument("--copy-dir", action="append", default=[],
                    help="extra config/calibration directory to copy into session config/ (repeatable)")
    ap.add_argument("--no-config-copy", action="store_true", help="do not copy default calibration/QR config dirs")
    ap.add_argument("--copy-config-images", action="store_true", help="also copy images/ inside QR scene dirs")
    ap.add_argument("--allow-missing", action="store_true",
                    help="exit 0 even if a required channel is missing (report stays in session.json)")
    ap.add_argument("--start-forwarders", action="store_true",
                    help="start the GDK ROS forwarding nodes (controller + camera) and stop them on exit")
    ap.add_argument("--gdk-env-script", default="~/app/gdk/scripts/ros_env.sh",
                    help="GDK environment script used by --start-forwarders (local deployment path)")
    args = ap.parse_args()

    if rclpy is None:
        sys.exit("rclpy is not importable. Run this on the robot after sourcing ROS 2 and the GDK environment.")
    if _WARM is None:
        rclpy.init()
    else:
        args.task_name = _WARM.request["task"]
        args.duration = _WARM.request["watchdog"]
    node = Node("genie_data_recorder")
    forwarders = []
    try:
        if args.start_forwarders:
            env_script = os.path.expanduser(args.gdk_env_script)
            if not os.path.isfile(env_script):
                print("  ! GDK env script not found: %s" % env_script)
            for pkg, launch in (("gdk_controller", "controller.launch"), ("gdk_camera", "camera.launch")):
                cmd = "source %s %s && exec ros2 launch %s %s" % (env_script, pkg, pkg, launch)
                forwarders.append(subprocess.Popen(["bash", "-c", cmd], start_new_session=True))
            time.sleep(3.0)

        topics = _WARM.topics if _WARM is not None else discover(node, 3.0)
        if not topics:
            print("No topic discovered. Is the ROS 2 environment sourced, ROS_DOMAIN_ID right, "
                  "and are the GDK forwarding nodes running? Try --start-forwarders.")

        cameras = {}
        state, labels = select_state_topics(topics, args.exclude, args.include_lidar, args.include_depth)
        if topics.get("map") == "nav_msgs/msg/OccupancyGrid":
            state["map"] = topics["map"]
            labels.setdefault("map", []).append("map_topics")
        for slot, override in (("head", args.head_topic), ("left", args.left_topic), ("right", args.right_topic)):
            if args.no_ros_cameras:
                break
            topic, msg_type = pick_camera(topics, slot, override)
            if topic:
                cameras[slot] = (topic, msg_type)
                state.pop(topic, None)
                labels.pop(topic, None)
        # Capture every other robot state/command/event topic by default, not
        # just the ones matched by the curated groups above.
        for name, msg_type in sorted(topics.items()):
            if name in state or name.startswith(("parameter_events", "rosout")):
                continue
            if is_image_type(msg_type) or is_heavy_type(msg_type):
                continue
            if any(re.search(e, name) for e in args.exclude):
                continue
            state[name] = msg_type
            labels.setdefault(name, []).append("all_robot")
        available_depth = depth_topics(topics, args.exclude)
        # Every additional colour camera is encoded to MP4 as well.
        extra_color_cameras = []
        for name, msg_type in sorted(topics.items()):
            if args.no_ros_cameras:
                break
            if name in (t for t, _ in cameras.values()) or name in state:
                continue
            if is_image_type(msg_type) and re.search(r"(_color$|rgb$|_color/|^camera/.*color)", name) \
                    and "_depth" not in name and not any(re.search(e, name) for e in args.exclude):
                extra_color_cameras.append((name, msg_type))
        print("  extra color cameras to MP4: %s" % (", ".join(t for t, _ in extra_color_cameras) or "none"))
        for extra in args.extra_topic:
            name = norm(extra)
            if name in topics:
                state[name] = topics[name]
                labels.setdefault(name, []).append("extra")
            else:
                print("  ! --extra-topic %s is not published right now" % name)

        print("\nCameras")
        for slot in ("head", "left", "right"):
            topic, msg_type = cameras.get(slot, (None, None))
            if topic:
                how = "in bag" if not msg_type.endswith("/Image") or args.bag_raw_cameras else "encoded to MP4"
            else:
                how = "NOT FOUND (use --%s-topic)" % slot
            print("  %-6s %-42s %-34s %s" % (slot, topic or "-", msg_type or "-", how))
        if available_depth:
            print("  depth topics available: %d (%s)" % (
                len(available_depth), "recorded" if args.include_depth else "skipped; pass --include-depth"))
        print("\nState / event topics -> bag")
        for name, msg_type in sorted(state.items()):
            tags = ",".join(labels.get(name, []))
            print("  %-52s %-46s %s" % ("/" + name, msg_type, tags))

        if args.discover:
            print("\nMap candidates (pass the right directory with --map-dir):")
            for path in find_map_candidates():
                print("  " + path)
            if "map" in topics:
                print("  /map topic is published: map_saver can save it")
            print("\nQR / calibration candidates:")
            for path in DEFAULT_CONFIG_DIRS:
                p = os.path.expanduser(path)
                print("  %-58s %s" % (p, "found" if os.path.isdir(p) else "-"))
            return 0

        serial = args.serial or os.environ.get("ROBOT_SERIAL") or os.uname().nodename
        session = os.path.join(args.out, "%s_%s" % (datetime.now().strftime("%Y%m%d_%H%M%S"), safe_name(serial)))
        # An existing directory must never inherit a fresh capture receipt.
        os.makedirs(session, exist_ok=False)
        os.makedirs(os.path.join(session, "videos"))
        os.makedirs(os.path.join(session, "state"))
        bag_dir = os.path.join(session, "raw")

        storage = _WARM.storage if _WARM is not None else select_storage(args.storage)
        if _WARM is not None:
            (_WARM.job / "session").write_text(os.path.basename(session))
        map_writer = MapWriter(node, os.path.join(session, "map"))
        lumina_map_writer = LuminaMapWriter(node, os.path.join(session, "map"))
        event_log = EventLog(node, os.path.join(session, "events.jsonl"), topics, labels, args.jsonl_topic)
        gdk_recorder = None
        if not args.no_gdk:
            gdk_recorder = GdkRecorder(os.path.join(session, "state"), os.path.join(session, "videos"),
                                       fps=args.gdk_camera_fps, state_hz=args.gdk_state_hz,
                                       camera_timeout_ms=args.gdk_camera_timeout_ms,
                                       save_jpegs=args.gdk_save_jpegs).start()
            print("  GDK read-only recorder: %s (state %s Hz, cameras %s fps)" % (
                "ready" if gdk_recorder.ready.is_set() else "starting",
                args.gdk_state_hz, args.gdk_camera_fps))

        bag_topics = sorted(state)
        # Non-raw image types (e.g. CompressedImage) cannot be encoded here: keep them in the bag.
        camera_bag_topics = [t for t, m in cameras.values() if m != "sensor_msgs/msg/Image"]
        camera_bag_topics += [t for t, m in extra_color_cameras if m != "sensor_msgs/msg/Image"]
        raw_cameras = [t for t, m in cameras.values() if m == "sensor_msgs/msg/Image"]
        raw_cameras += [t for t, m in extra_color_cameras if m == "sensor_msgs/msg/Image"]
        if camera_bag_topics:
            bag_topics = sorted(set(bag_topics) | set(camera_bag_topics))
        if args.bag_raw_cameras or cv2 is None:
            if args.bag_raw_cameras or (raw_cameras and cv2 is None):
                print("\n! raw color cameras are also written into the bag (lossless, larger).")
            bag_topics = sorted(set(bag_topics) | set(raw_cameras))
            if cv2 is None:
                raw_cameras = []

        writers = [CameraWriter(node, t, os.path.join(session, "videos"), args.fps) for t in raw_cameras]
        bag = subprocess.Popen(["ros2", "bag", "record", "-s", storage, "-o", bag_dir]
                               + ["/" + t for t in bag_topics], start_new_session=True)
        print("\nRecording -> %s" % session)
        print("  storage: %s | bag: %d topics | MP4: %s | Ctrl+C to stop%s" % (
            storage, len(bag_topics), ", ".join(raw_cameras) or "none",
            " after %.0f s" % args.duration if args.duration else ""))

        started, interrupted = time.time(), False

        def on_signal(signum, _frame):
            nonlocal interrupted
            interrupted = True

        if _WARM is None:
            signal.signal(signal.SIGINT, on_signal)
            signal.signal(signal.SIGTERM, on_signal)
        else:
            _WARM.bag = bag
            _WARM.gdk = gdk_recorder
        while not interrupted and (not args.duration or time.time() - started < args.duration):
            if _WARM is not None:
                if (_WARM.job / "finish").exists() or _WARM.shutdown:
                    gdk_recorder.stop_event.set()
                    break
                if "fatal" in gdk_recorder.errors:
                    break
                if (not (_WARM.job / "ready").exists() and os.path.isdir(bag_dir)
                        and len(gdk_recorder.camera_writers) == 3
                        and all(w.frames > 0 for w in gdk_recorder.camera_writers.values())
                        and bag.poll() is None and not gdk_recorder.future.done()):
                    (_WARM.job / "ready").touch()
            rclpy.spin_once(node, timeout_sec=0.02 if _WARM is not None else 0.1)
            if bag.poll() is not None:
                print("  ! ros2 bag record exited early with code %s" % bag.returncode)
                break

        if _WARM is not None:
            gdk_recorder.stop_event.set()
        if bag.poll() is None:
            os.killpg(os.getpgid(bag.pid), signal.SIGINT)
            try:
                bag.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(bag.pid), signal.SIGKILL)
        for writer in writers:
            writer.close()
        event_log.close()
        topic_map_info = map_writer.close()
        lumina_map_writer.close()
        lumina_info = lumina_map_writer.describe()

        map_info = save_map(os.path.join(session, "map"), topics, args.map_dir,
                            not args.no_map_saver, topic_map_info)
        map_info["lumina"] = lumina_info
        if lumina_info.get("saved") and not map_info.get("from_topic"):
            map_info["from_topic"] = {"source": "lumina_map",
                                      "files": [entry["files"] for entry in lumina_info["saved"]]}
        gdk_info = gdk_recorder.stop() if gdk_recorder else {"enabled": False}
        if gdk_recorder:
            gdk_info["enabled"] = True
        config_dirs = [] if args.no_config_copy else list(DEFAULT_CONFIG_DIRS)
        config_dirs += list(args.copy_dir)
        config_info = copy_config(os.path.join(session, "config"), config_dirs, args.copy_config_images) \
            if config_dirs else {"copied": [], "skipped": []}

        info_text, counts = bag_info(bag_dir)
        report = assess_completeness(cameras, state, labels, map_info, counts, config_info,
                                     gdk_info=gdk_info)
        meta = {
            "script": os.path.abspath(globals().get("__file__", "record_robot_data.py")),
            "started_at": datetime.fromtimestamp(started).astimezone().isoformat(),
            "duration_s": round(time.time() - started, 2),
            "host": os.uname().nodename, "serial": serial,
            "maas_capture_id": os.environ.get("MAAS_CAPTURE_ID"),
            "task": {"name": args.task_name, "scene_id": args.scene_id, "template_id": args.template_id},
            "ros": {"distro": os.environ.get("ROS_DISTRO"), "domain_id": os.environ.get("ROS_DOMAIN_ID"),
                    "localhost_only": os.environ.get("ROS_LOCALHOST_ONLY")},
            "gdk_forwarders": running_forwarders(),
            "gdk": gdk_info,
            "lumina_map": lumina_info,
            "bag": {"dir": "raw", "storage": storage,
                    "topics": {"/" + t: m for t, m in sorted(state.items())},
                    "topic_labels": {"/" + t: l for t, l in sorted(labels.items()) if t in state},
                    "counts": counts, "info": info_text[-4000:]},
            "cameras": [{"slot": slot, "topic": "/" + t, "type": m,
                         "saved_as": "bag" if (m != "sensor_msgs/msg/Image" or args.bag_raw_cameras)
                         else "MP4"} for slot, (t, m) in cameras.items()],
            "videos": [w.describe() for w in writers],
            "events": event_log.describe(),
            "map": map_info,
            "config": config_info,
            "completeness": report,
            "sizes_bytes": {d: dir_size(os.path.join(session, d)) for d in os.listdir(session)
                            if os.path.isdir(os.path.join(session, d))},
        }
        with open(os.path.join(session, "session.json"), "w") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2, default=_json_default)
        print("\nDone: %.1f s -> %s (%.1f MB)" % (meta["duration_s"], session, dir_size(session) / 1e6))
        for w in writers:
            print("  %s: %d frames" % (w.topic, w.frames))
        for slot, cam in (gdk_info.get("cameras") or {}).items():
            print("  GDK camera %s: %d frames %s" % (slot, cam.get("frames", 0), cam.get("errors") or ""))
        if gdk_info.get("errors"):
            print("  GDK errors: %s" % json.dumps(gdk_info["errors"], ensure_ascii=False))
        lum = map_info.get("lumina") or {}
        print("  /lumina/map: messages=%s saved_non_empty=%d empty_responses=%d skipped=%s" % (
            lum.get("counts"), lum.get("non_empty_hmi_maps", 0), lum.get("empty_hmi_maps", 0),
            lum.get("skipped") or {}))
        if report["ok"]:
            print("  completeness: OK")
        else:
            print("  completeness: MISSING -> " + "; ".join(report["missing"]))
        for warning in report["warnings"]:
            print("  warning: " + warning)
        return 0 if (report["ok"] or args.allow_missing) else 2
    finally:
        for proc in forwarders:
            if proc.poll() is None:
                proc.terminate()
        node.destroy_node()
        if _WARM is None:
            rclpy.shutdown()


def serve(directory):
    import fcntl
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from types import SimpleNamespace
    global _WARM
    root = Path(directory)
    lock = (root / "owner").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0
    rclpy.init()
    probe = Node("maas_recorder_discovery")
    pool = ThreadPoolExecutor(max_workers=1)
    _WARM = SimpleNamespace(pool=pool, handles=None, shutdown=False, topics=discover(probe,3.0),
                            storage=select_storage("auto"), bag=None, gdk=None)
    probe.destroy_node()

    def stop(*_):
        _WARM.shutdown = True

    signal.signal(signal.SIGINT,stop)
    signal.signal(signal.SIGTERM,stop)
    (root / "pid").write_text(str(os.getpid()))
    try:
        while not _WARM.shutdown:
            pending = root / "pending"
            if not pending.exists():
                time.sleep(.025)
                continue
            token = pending.read_text()
            if not re.fullmatch("[a-f0-9]{32}",token):
                raise ValueError("invalid capture ticket")
            job = root / token
            pending.rename(job / "accepted")
            _WARM.job = job
            _WARM.request = json.loads((job / "request").read_text())
            if time.monotonic() > _WARM.request["deadline"] or (job / "finish").exists():
                (job / "failed").touch()
                continue
            try:
                rc = main()
                if rc or not (job / "sealed").exists() or not (job / "ready").exists():
                    (job / "failed").touch()
                    break
                (job / "complete").touch()
            except BaseException:
                (job / "failed").touch()
                raise
    finally:
        if _WARM.bag and _WARM.bag.poll() is None:
            os.killpg(os.getpgid(_WARM.bag.pid),signal.SIGINT)
        if _WARM.gdk:
            _WARM.gdk.stop_event.set()
        def release():
            if _WARM.handles:
                import agibot_gdk
                try:
                    _WARM.handles[1].close_camera()
                finally:
                    agibot_gdk.gdk_release()
        pool.submit(release).result()
        pool.shutdown()
        rclpy.shutdown()
        lock.close()
    return 0


if __name__ == "__main__":
    if len(sys.argv)>2 and sys.argv[1]=="--maas-worker":
        directory=sys.argv[2]
        del sys.argv[1:3]
        sys.exit(serve(directory))
    sys.exit(main())

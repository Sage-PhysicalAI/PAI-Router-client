"""Shared GDK state, video and LeRobot v3 serialization helpers."""
from __future__ import annotations

import csv
import json
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

FPS = 30
POSE_KEYS = ("x", "y", "z", "qx", "qy", "qz", "qw")

STATE_FIELDS_GDK = [
    ("map_base_link", 0, 7),
    ("odom_base_link", 7, 7),
    ("curr_pose_hd", 14, 7),
    ("left_ee", 21, 7),
    ("right_ee", 28, 7),
    ("joint_position", 35, 22),
    ("joint_velocity", 57, 22),
    ("left_gripper_position", 79, 1),
    ("right_gripper_position", 80, 1),
]
GDK_STATE_DIM = 81

def pose_vec(d):
    if not isinstance(d, dict):
        return np.zeros(7, dtype=np.float32)
    out = []
    for k in POSE_KEYS:
        try:
            out.append(float(d.get(k, 0.0)))
        except (TypeError, ValueError):
            out.append(0.0)
    return np.asarray(out, dtype=np.float32)


def read_jsonl(path: Path):
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def nearest_idx(ts: np.ndarray, tsorted: np.ndarray) -> np.ndarray:
    """Nearest index in sorted tsorted for each ts."""
    if len(tsorted) == 0:
        return np.zeros(len(ts), dtype=np.int64)
    if len(tsorted) == 1:
        return np.zeros(len(ts), dtype=np.int64)
    idx = np.searchsorted(tsorted, ts)
    idx = np.clip(idx, 1, len(tsorted) - 1)
    left = tsorted[idx - 1]
    right = tsorted[idx]
    choose_left = (ts - left) <= (right - ts)
    return np.where(choose_left, idx - 1, idx).astype(np.int64)


def load_gdk_states(session_dir: Path):
    """Return dict with per-source timestamps and vectors; all values state components."""
    state_dir = session_dir / "state"
    # base_pose + ee poses
    bp = read_jsonl(state_dir / "base_pose.jsonl")
    bp_ts, bp_vals = [], []
    last = np.zeros(28, dtype=np.float32)
    for rec in bp:
        v = np.zeros(28, dtype=np.float32)
        for j, key in enumerate(("map_base_link", "odom_base_link", "left_ee", "right_ee")):
            if rec.get(key) is not None:
                p = pose_vec(rec[key])
                last[j * 7:(j + 1) * 7] = p
            v[j * 7:(j + 1) * 7] = last[j * 7:(j + 1) * 7]
        bp_ts.append(float(rec["wall_time"]))
        bp_vals.append(v)
    bp_ts = np.asarray(bp_ts, dtype=np.float64)
    bp_vals = np.asarray(bp_vals, dtype=np.float32)
    order = np.argsort(bp_ts, kind="stable")
    bp_ts, bp_vals = bp_ts[order], bp_vals[order]

    # hd pose
    hd = read_jsonl(state_dir / "curr_pose_hd.jsonl")
    hd_ts, hd_vals = [], []
    last_hd = np.zeros(7, dtype=np.float32)
    for rec in hd:
        p = rec.get("pose")
        if p is not None:
            last_hd = pose_vec(p)
        hd_ts.append(float(rec["wall_time"]))
        hd_vals.append(last_hd.copy())
    hd_ts = np.asarray(hd_ts, dtype=np.float64)
    hd_vals = np.asarray(hd_vals, dtype=np.float32)
    if len(hd_ts):
        order = np.argsort(hd_ts, kind="stable")
        hd_ts, hd_vals = hd_ts[order], hd_vals[order]

    # joints
    jt = read_jsonl(state_dir / "joints.jsonl")
    jt_ts, jt_pos, jt_vel = [], [], []
    canon_names = None
    for rec in jt:
        j = rec.get("joints", {})
        names = j.get("names") or []
        pos = j.get("positions") or []
        vel = j.get("velocities") or []
        if canon_names is None and len(names) == 22:
            canon_names = list(names)
        if canon_names is not None and len(names) == 22 and names != canon_names:
            # reorder by name
            mp = dict(zip(names, range(len(names))))
            pos = [pos[mp[n]] for n in canon_names]
            vel = [vel[mp[n]] if mp[n] < len(vel) else 0.0 for n in canon_names]
        if len(pos) < 22:
            pos = list(pos) + [0.0] * (22 - len(pos))
        if len(vel) < 22:
            vel = list(vel) + [0.0] * (22 - len(vel))
        jt_ts.append(float(rec["wall_time"]))
        jt_pos.append(pos[:22])
        jt_vel.append(vel[:22])
    jt_ts = np.asarray(jt_ts, dtype=np.float64)
    jt_pos = np.asarray(jt_pos, dtype=np.float32).reshape(-1, 22)
    jt_vel = np.asarray(jt_vel, dtype=np.float32).reshape(-1, 22)
    if len(jt_ts):
        order = np.argsort(jt_ts, kind="stable")
        jt_ts, jt_pos, jt_vel = jt_ts[order], jt_pos[order], jt_vel[order]

    # grippers
    ee = read_jsonl(state_dir / "end_effector.jsonl")
    ee_ts, ee_vals = [], []
    last_g = np.zeros(2, dtype=np.float32)
    for rec in ee:
        es = rec.get("end_state") or {}
        for k, side in enumerate(("left_end_state", "right_end_state")):
            ss = es.get(side) or {}
            states = ss.get("end_states") or []
            if states:
                try:
                    p = float(states[0].get("position", 0.0))
                    last_g[k] = p
                except (TypeError, ValueError):
                    pass
        ee_ts.append(float(rec["wall_time"]))
        ee_vals.append(last_g.copy())
    ee_ts = np.asarray(ee_ts, dtype=np.float64)
    ee_vals = np.asarray(ee_vals, dtype=np.float32).reshape(-1, 2)
    if len(ee_ts):
        order = np.argsort(ee_ts, kind="stable")
        ee_ts, ee_vals = ee_ts[order], ee_vals[order]

    # video csv timing
    video_wall = {}
    for cam in ("gdk_head_color", "gdk_hand_left_color", "gdk_hand_right_color"):
        rows = list(csv.DictReader(open(session_dir / "videos" / f"{cam}.csv", encoding="utf-8")))
        ts = np.asarray([float(r["wall_time_s"]) for r in rows], dtype=np.float64)
        video_wall[cam] = ts

    return {
        "bp_ts": bp_ts, "bp_vals": bp_vals,
        "hd_ts": hd_ts, "hd_vals": hd_vals,
        "jt_ts": jt_ts, "jt_pos": jt_pos, "jt_vel": jt_vel,
        "ee_ts": ee_ts, "ee_vals": ee_vals,
        "video_wall": video_wall,
    }


def build_gdk_state_matrix(src, t0: float, t1: float, n_frames: int):
    tgrid = t0 + np.arange(n_frames, dtype=np.float64) / FPS
    state = np.zeros((n_frames, GDK_STATE_DIM), dtype=np.float32)
    bp_i = nearest_idx(tgrid, src["bp_ts"])
    state[:, 0:28] = src["bp_vals"][bp_i] if len(src["bp_ts"]) else 0
    hd_i = nearest_idx(tgrid, src["hd_ts"])
    state[:, 14:21] = src["hd_vals"][hd_i] if len(src["hd_ts"]) else 0
    # Note above: bp_vals has 28 dims placed at 0..27 with order map,odom,left,right.
    # But state spec order is map(0:7), odom(7:14), curr_hd(14:21), left(21:28), right(28:35).
    # Re-map accordingly.
    bp = src["bp_vals"][bp_i] if len(src["bp_ts"]) else np.zeros((n_frames, 28), dtype=np.float32)
    state[:, 0:14] = bp[:, 0:14]   # map + odom
    state[:, 21:35] = bp[:, 14:28]  # left_ee + right_ee
    state[:, 14:21] = src["hd_vals"][hd_i] if len(src["hd_ts"]) else 0
    jt_i = nearest_idx(tgrid, src["jt_ts"])
    if len(src["jt_ts"]):
        state[:, 35:57] = src["jt_pos"][jt_i]
        state[:, 57:79] = src["jt_vel"][jt_i]
    ee_i = nearest_idx(tgrid, src["ee_ts"])
    if len(src["ee_ts"]):
        state[:, 79:81] = src["ee_vals"][ee_i]
    return tgrid, state


def write_video_retimed(src_mp4: Path, src_csv: Path, out_mp4: Path, t0: float, t1: float, n_frames: int, work_dir: Path):
    frames_dir = work_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(open(src_csv, encoding="utf-8")))
    ts = np.asarray([float(r["wall_time_s"]) for r in rows], dtype=np.float64)
    n_csv = len(ts)
    # Extract source frames
    pattern = str(frames_dir / "%06d.jpg")
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(src_mp4),
        "-fps_mode", "passthrough", "-q:v", "1", "-start_number", "0", pattern,
    ], check=True)
    frames = sorted(frames_dir.glob("*.jpg"))
    n = min(len(frames), n_csv)
    if n == 0:
        raise RuntimeError(f"no frames extracted from {src_mp4}")
    ts = ts[:n]
    # Force monotonic timestamps, clip to episode timeline
    ts = np.maximum.accumulate(ts)
    # Boundaries: first frame shown from t0, each frame i from ts[i] (for i>=1), last until t1.
    b = np.empty(n + 1, dtype=np.float64)
    b[0] = t0
    if n > 1:
        b[1:n] = np.clip(ts[1:n], t0, t1)
    b[n] = t1
    b = np.maximum.accumulate(b)
    dur = np.diff(b)
    dur = np.where(dur <= 0, 1e-4, dur)
    list_path = work_dir / "concat.txt"
    with open(list_path, "w", encoding="utf-8") as f:
        f.write("ffconcat version 1.0\n")
        for i in range(n):
            f.write(f"file 'frames/{i:06d}.jpg'\n")
            f.write(f"duration {dur[i]:.6f}\n")
        f.write(f"file 'frames/{n - 1:06d}.jpg'\n")
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(list_path),
        "-vf", f"fps={FPS}", "-frames:v", str(n_frames),
        "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(out_mp4),
    ], check=True)
    return n


def stats_dict(arr: np.ndarray):
    """arr: (N, D) or (N,) -> LeRobot-style stats dict of np arrays."""
    if arr.ndim == 1:
        arr = arr[:, None]
    a = arr.astype(np.float32)
    out = {
        "min": np.min(a, axis=0).astype(np.float32),
        "max": np.max(a, axis=0).astype(np.float32),
        "mean": np.mean(a, axis=0).astype(np.float32),
        "std": np.std(a, axis=0).astype(np.float32),
        "count": np.asarray([len(a)], dtype=np.float32),
    }
    for q, name in ((0.01, "q01"), (0.10, "q10"), (0.50, "q50"), (0.90, "q90"), (0.99, "q99")):
        out[name] = np.quantile(a, q, axis=0).astype(np.float32)
    return out


def aggregate_stats_list(stats_list):
    keys = stats_list[0].keys()
    out = {}
    for k in keys:
        if k == "count":
            out[k] = np.sum([s[k] for s in stats_list], axis=0).astype(np.float32)
            continue
        vals = np.stack([s[k] for s in stats_list])
        if k in ("min",):
            out[k] = np.min(vals, axis=0).astype(np.float32)
        elif k == "max":
            out[k] = np.max(vals, axis=0).astype(np.float32)
        else:
            # weighted average for mean/quantiles; std not exact but fine for metadata
            out[k] = np.mean(vals, axis=0).astype(np.float32)
    return out


def fixed_vec_array(mat: np.ndarray):
    flat = np.asarray(mat, dtype=np.float32).reshape(-1)
    return pa.FixedSizeListArray.from_arrays(pa.array(flat, type=pa.float32()), mat.shape[1])


def write_parquet_data(path: Path, episode_index: int, global_start_index: int, task_index: int,
                       state: np.ndarray, action: np.ndarray | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    n = len(state)
    arrays = {
        "observation.state": fixed_vec_array(state),
    }
    if action is not None:
        arrays["action"] = fixed_vec_array(action)
    arrays.update({
        "episode_index": pa.array(np.full(n, episode_index, dtype=np.int64)),
        "frame_index": pa.array(np.arange(n, dtype=np.int64)),
        "index": pa.array(np.arange(global_start_index, global_start_index + n, dtype=np.int64)),
        "task_index": pa.array(np.full(n, task_index, dtype=np.int64)),
        "timestamp": pa.array((np.arange(n, dtype=np.float32) / np.float32(FPS)).astype(np.float32)),
    })
    table = pa.table(arrays)
    pq.write_table(table, path, compression="snappy")


def make_feature_info(video_specs, state_dim, action_dim, field_descriptions=None):
    feats = {}
    for key, (h, w) in video_specs.items():
        feats[key] = {
            "dtype": "video",
            "shape": [h, w, 3],
            "names": ["height", "width", "channel"],
            "video_info": {
                "video.is_depth_map": False,
                "video.fps": float(FPS),
                "video.codec": "h264",
                "video.pix_fmt": "yuv420p",
                "has_audio": False,
            },
            "fps": FPS,
        }
    state_feat = {"dtype": "float32", "shape": [state_dim], "names": None, "fps": FPS}
    if field_descriptions:
        state_feat["field_descriptions"] = field_descriptions
    feats["observation.state"] = state_feat
    if action_dim is not None:
        feats["action"] = {"dtype": "float32", "shape": [action_dim], "names": None, "fps": FPS}
    for key, dtype in (("episode_index", "int64"), ("frame_index", "int64"),
                       ("index", "int64"), ("task_index", "int64"), ("timestamp", "float32")):
        feats[key] = {"dtype": dtype, "shape": [1], "names": None, "fps": FPS}
    return feats


def field_descriptions(fields):
    out = {}
    for name, start, dim in fields:
        out[name] = {"description": "", "dimensions": dim, "indices": list(range(start, start + dim))}
    return out


def write_tasks(path: Path, tasks):
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame({"task_index": list(range(len(tasks)))}, index=list(tasks))
    df.to_parquet(path)
    return df


def write_info(path: Path, info: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(info, f, indent=4, ensure_ascii=False)


def write_stats_json(path: Path, stats: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    def conv(x):
        if isinstance(x, dict):
            return {k: conv(v) for k, v in x.items()}
        if isinstance(x, np.ndarray):
            return x.tolist()
        if isinstance(x, (np.floating, np.integer)):
            return x.item()
        return x
    with open(path, "w", encoding="utf-8") as f:
        json.dump(conv(stats), f, indent=4, ensure_ascii=False)


def write_episodes_parquet(path: Path, rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Build DataFrame with list values converted to lists
    df = pd.DataFrame(rows)
    df.to_parquet(path, index=False)

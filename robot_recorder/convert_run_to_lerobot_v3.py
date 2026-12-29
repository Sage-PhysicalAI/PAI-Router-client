#!/usr/bin/env python3
"""Convert ONE record_robot_data.py session into a LeRobot v3.0 dataset for a wet-lab run.

The output matches the reference datasets under ``s3://example-bucket/maas-backflow/proteinlab/``
(``meta/info.json``, ``meta/stats.json``, ``meta/tasks.parquet``,
``meta/episodes/chunk-000/file-000.parquet``, ``data/chunk-000/file-000.parquet``,
``videos/observation.images.<camera>/chunk-000/file-000.mp4``) with one episode
per robot and the GDK read-only state layout (81-dim ``observation.state``,
three colour cameras, no ``action`` field: the GDK recorder is read-only and
does not see the control command stream).

Reuses the field definitions and helpers from
``convert_recordings_to_lerobot_v3.py``. Never deletes or overwrites source
recordings; refuses to write into an existing dataset directory.

Prints a single ``MAAS_RESULT {json}`` line with the frame count, videos and
output paths for the edge runner.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import convert_recordings_to_lerobot_v3 as base  # noqa: E402

FPS = base.FPS
STATE_FIELDS = base.STATE_FIELDS_GDK
STATE_DIM = base.GDK_STATE_DIM
SCHEMA = "maas-wetlab-recording/1"
RESULT_PREFIX = "MAAS_RESULT "
VIDEO_SPECS = {
    "observation.images.top_head": ("gdk_head_color", 400, 640),
    "observation.images.hand_left": ("gdk_hand_left_color", 1056, 1280),
    "observation.images.hand_right": ("gdk_hand_right_color", 1056, 1280),
}
REQUIRED_STATE = ("base_pose.jsonl", "curr_pose_hd.jsonl", "joints.jsonl", "end_effector.jsonl")
SKIP_MAP_FILES = {"hmi_map_responses.jsonl", "curr_map_responses.jsonl"}


def _check_session(session_dir: Path) -> dict:
    if not session_dir.is_dir():
        raise SystemExit(f"session directory not found: {session_dir}")
    state_dir = session_dir / "state"
    missing = [str(state_dir / name) for name in REQUIRED_STATE if not (state_dir / name).is_file()]
    for cam, _h, _w in VIDEO_SPECS.values():
        for suffix in (".mp4", ".csv"):
            path = session_dir / "videos" / f"{cam}{suffix}"
            if not path.is_file() or path.stat().st_size == 0:
                missing.append(str(path))
    if missing:
        raise SystemExit("incomplete recording session, missing: " + ", ".join(missing))
    session_json = session_dir / "session.json"
    if session_json.is_file():
        try:
            data = json.loads(session_json.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}
    return {}


def convert(
    session: Path,
    out: Path,
    *,
    robot: str = "",
    serial: str = "",
    run_id: str = "",
    workflow: str = "wetlab",
    task: str = "",
    instruction: str = "",
    work_dir: Path | None = None,
) -> dict:
    """Build one single-episode LeRobot v3 dataset from ``session`` into ``out``."""
    if out.exists():
        raise SystemExit(f"refusing to overwrite existing dataset: {out}")
    session = Path(session).resolve()
    out = Path(out)
    meta_in = _check_session(session)
    serial = serial or str(meta_in.get("serial") or "") or robot or "unknown"
    task_name = task or workflow or "wetlab"
    instruction_text = instruction or task_name
    t_start = time.time()

    src = base.load_gdk_states(session)
    firsts: list[float] = []
    lasts: list[float] = []
    for key in ("bp_ts", "jt_ts", "hd_ts", "ee_ts"):
        arr = src.get(key)
        if arr is not None and len(arr):
            firsts.append(float(arr[0]))
            lasts.append(float(arr[-1]))
    for cam, _h, _w in VIDEO_SPECS.values():
        ts = src["video_wall"].get(cam)
        if ts is not None and len(ts):
            firsts.append(float(ts[0]))
            lasts.append(float(ts[-1]))
    if not firsts:
        raise SystemExit("recording session has no timestamps")
    t0, t1 = min(firsts), max(lasts)
    n_frames = int(round((t1 - t0) * FPS))
    if n_frames < 1:
        raise SystemExit(f"recording session too short: {t1 - t0:.3f}s")
    _tgrid, state = base.build_gdk_state_matrix(src, t0, t1, n_frames)

    video_specs = {vkey: (h, w) for vkey, (_cam, h, w) in VIDEO_SPECS.items()}
    (out / "meta").mkdir(parents=True)  # fails if another writer created it meanwhile
    (out / "data/chunk-000").mkdir(parents=True, exist_ok=True)
    (out / "videos").mkdir(parents=True, exist_ok=True)

    data_rel = "data/chunk-000/file-000.parquet"
    base.write_parquet_data(out / data_rel, 0, 0, 0, state, action=None)
    state_stats = base.stats_dict(state)

    work_root = Path(work_dir) if work_dir else Path(tempfile.gettempdir()) / "maas_wetlab_convert"
    work_root.mkdir(parents=True, exist_ok=True)

    def render(job: tuple[str, str, int, int]) -> str:
        vkey, cam, _h, _w = job
        src_mp4 = session / "videos" / f"{cam}.mp4"
        src_csv = session / "videos" / f"{cam}.csv"
        dst = out / "videos" / vkey / "chunk-000" / "file-000.mp4"
        tmp = Path(tempfile.mkdtemp(prefix=f"{cam}_", dir=str(work_root)))
        try:
            base.write_video_retimed(src_mp4, src_csv, dst, t0, t1, n_frames, tmp)
        finally:
            # only removes the temporary JPEG frames this invocation just extracted
            shutil.rmtree(tmp, ignore_errors=True)
        return vkey

    jobs = [(vkey, cam, h, w) for vkey, (cam, h, w) in VIDEO_SPECS.items()]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(render, jobs))

    base.write_tasks(out / "meta/tasks.parquet", [task_name])
    ts_arr = np.arange(n_frames, dtype=np.float32) / np.float32(FPS)
    row = {
        "episode_index": 0,
        "tasks": [task_name],
        "length": n_frames,
        "dataset_from_index": 0,
        "dataset_to_index": n_frames,
        "data/chunk_index": 0,
        "data/file_index": 0,
        "meta/episodes/chunk_index": 0,
        "meta/episodes/file_index": 0,
        "source_session": session.name,
        "robot": robot,
        "robot_serial": serial,
        "run": run_id,
        "workflow": workflow,
        "start_wall_time": t0,
        "end_wall_time": t1,
        "n_frames": n_frames,
    }
    for vkey in video_specs:
        row[f"videos/{vkey}/chunk_index"] = 0
        row[f"videos/{vkey}/file_index"] = 0
        row[f"videos/{vkey}/from_timestamp"] = 0.0
        row[f"videos/{vkey}/to_timestamp"] = n_frames / FPS
    for key, value in state_stats.items():
        row[f"stats/observation.state/{key}"] = value.tolist()
    for key, value in base.stats_dict(ts_arr).items():
        row[f"stats/timestamp/{key}"] = value.tolist()
    base.write_episodes_parquet(out / "meta/episodes/chunk-000/file-000.parquet", [row])

    info = {
        "codebase_version": "v3.0",
        "robot_type": "g2a",
        "total_episodes": 1,
        "total_frames": n_frames,
        "total_tasks": 1,
        "chunks_size": 1000,
        "data_files_size_in_mb": 100,
        "video_files_size_in_mb": 200,
        "fps": FPS,
        "splits": {"train": "0:1"},
        "data_path": "data/chunk-{chunk_index:03d}/file-{file_index:03d}.parquet",
        "video_path": "videos/{video_key}/chunk-{chunk_index:03d}/file-{file_index:03d}.mp4",
        "features": base.make_feature_info(
            video_specs, STATE_DIM, None, base.field_descriptions(STATE_FIELDS)
        ),
    }
    base.write_info(out / "meta/info.json", info)
    base.write_stats_json(
        out / "meta/stats.json",
        {"observation.state": base.aggregate_stats_list([state_stats])},
    )
    (out / "meta/task_instruction.txt").write_text(instruction_text + "\n", encoding="utf-8")

    copied_map: list[str] = []
    src_map = session / "map"
    if src_map.is_dir():
        for path in sorted(src_map.rglob("*")):
            if not path.is_file() or path.name in SKIP_MAP_FILES:
                continue
            rel = path.relative_to(src_map)
            dst = out / "navigation_map" / serial / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dst)
            copied_map.append(rel.as_posix())

    manifest = {
        "schema": SCHEMA,
        "source": "GDK read-only recorder session (record_robot_data.py)",
        "episode_index": 0,
        "robot": robot,
        "robot_serial": serial,
        "run_id": run_id,
        "workflow": workflow,
        "task": task_name,
        "instruction": instruction_text,
        "source_session": session.name,
        "source_session_path": str(session),
        "start_wall_time": t0,
        "end_wall_time": t1,
        "n_frames": n_frames,
        "length": n_frames,
        "duration_s": n_frames / FPS,
        "fps": FPS,
        "state_dim": STATE_DIM,
        "action_dim": None,
        "videos": sorted(video_specs),
        "data_parquets": [data_rel],
        "state_fields": [{"name": name, "start": start, "dim": dim} for name, start, dim in STATE_FIELDS],
        "navigation_maps": copied_map,
        "session_meta": {key: meta_in.get(key) for key in ("started_at", "duration_s", "host", "serial", "task")},
        "completeness": meta_in.get("completeness") or {},
    }
    with open(out / "meta/recording_manifest.json", "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, ensure_ascii=False)
    with open(out / "meta/task_instruction_manifest.json", "w", encoding="utf-8") as fh:
        json.dump(
            {
                "source": "wet-lab run recording",
                "uniform": True,
                "task_instruction": instruction_text,
                "robots": {
                    robot: {
                        "robot_serial": serial,
                        "run_id": run_id,
                        "workflow": workflow,
                        "instruction": instruction_text,
                    }
                },
            },
            fh,
            indent=2,
            ensure_ascii=False,
        )

    return {
        "dataset_dir": str(out),
        "robot": robot,
        "robot_serial": serial,
        "frames": n_frames,
        "episodes": 1,
        "duration_s": n_frames / FPS,
        "start_wall_time": t0,
        "end_wall_time": t1,
        "videos": sorted(video_specs),
        "data_parquets": [data_rel],
        "navigation_maps": copied_map,
        "elapsed_s": round(time.time() - t_start, 2),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", required=True, help="record_robot_data.py session directory")
    parser.add_argument("--out", required=True, help="output LeRobot v3 dataset directory (must not exist)")
    parser.add_argument("--robot", default="", help="robot id, e.g. g202")
    parser.add_argument("--serial", default="", help="robot serial (falls back to session.json)")
    parser.add_argument("--run-id", default="", help="wet-lab run id")
    parser.add_argument("--workflow", default="wetlab", help="wet-lab workflow name")
    parser.add_argument("--task", default="", help="task string stored in tasks.parquet (default: workflow)")
    parser.add_argument("--instruction", default="", help="natural-language instruction (default: task)")
    parser.add_argument("--work-dir", default="", help="parent directory for temporary video frames")
    args = parser.parse_args(argv)
    try:
        result = convert(
            Path(args.session),
            Path(args.out),
            robot=args.robot,
            serial=args.serial,
            run_id=args.run_id,
            workflow=args.workflow,
            task=args.task,
            instruction=args.instruction,
            work_dir=Path(args.work_dir) if args.work_dir else None,
        )
    except SystemExit as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

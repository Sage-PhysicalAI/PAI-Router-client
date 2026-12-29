# SPDX-License-Identifier: MIT
"""Run the single-session LeRobot v3 converter and S3 uploader on synthetic data.

Run with the conversion virtualenv (pyarrow/numpy/pandas/boto3 + ffmpeg on PATH):
    .venv/bin/python -m pytest robot_recorder/test_run_recording_pipeline.py
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import convert_run_to_lerobot_v3 as conv  # noqa: E402
import upload_lerobot_dataset as upl  # noqa: E402

JOINT_NAMES = (
    ["idx01_body_joint1", "idx02_body_joint2", "idx03_body_joint3", "idx04_body_joint4", "idx05_body_joint5"]
    + ["idx11_head_joint1", "idx12_head_joint2", "idx13_head_joint3"]
    + [f"idx2{i}_arm_l_joint{j}" for i in range(1, 3) for j in range(1, 8)][:7]
    + [f"idx6{i}_arm_r_joint{j}" for i in range(1, 3) for j in range(1, 8)][:7]
)
POSE = {"x": 1.0, "y": 2.0, "z": 3.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "qw": 1.0}
SERIAL = "G2EXAMPLE00202"


def _write_session(root: Path) -> Path:
    session = root / f"20261222_120000_{SERIAL}"
    (session / "state").mkdir(parents=True)
    (session / "videos").mkdir(parents=True)
    t0 = 1_700_000_000.0
    with open(session / "state/joints.jsonl", "w", encoding="utf-8") as joints, \
         open(session / "state/base_pose.jsonl", "w", encoding="utf-8") as bp, \
         open(session / "state/curr_pose_hd.jsonl", "w", encoding="utf-8") as hd, \
         open(session / "state/end_effector.jsonl", "w", encoding="utf-8") as ee:
        for i in range(46):  # 1.5 s at ~30 Hz
            ts = t0 + i / 30.0
            positions = [0.01 * i + 0.1 * k for k in range(22)]
            joints.write(json.dumps({"wall_time": ts, "joints": {
                "names": list(JOINT_NAMES), "positions": positions, "velocities": [0.0] * 22}}) + "\n")
            bp.write(json.dumps({"wall_time": ts, "map_base_link": POSE, "odom_base_link": POSE,
                                 "left_ee": POSE, "right_ee": POSE}) + "\n")
            hd.write(json.dumps({"wall_time": ts, "pose": POSE}) + "\n")
            ee.write(json.dumps({"wall_time": ts, "end_state": {
                "left_end_state": {"end_states": [{"position": 0.1 * i}]},
                "right_end_state": {"end_states": [{"position": 0.2 * i}]}}}) + "\n")
    for cam in ("gdk_head_color", "gdk_hand_left_color", "gdk_hand_right_color"):
        mp4 = session / "videos" / f"{cam}.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "color=c=red:s=64x72:r=10:d=1", "-pix_fmt", "yuv420p", str(mp4)],
            check=True,
        )
        with open(session / "videos" / f"{cam}.csv", "w", encoding="utf-8") as fh:
            fh.write("frame,gdk_timestamp_s,wall_time_s\n")
            for i in range(10):
                fh.write(f"{i},{t0 + i * 0.1},{t0 + i * 0.1}\n")
    (session / "map").mkdir()
    (session / "map/hmi_map_responses.jsonl").write_text("", encoding="utf-8")
    (session / "map/curr_map_responses.jsonl").write_text("", encoding="utf-8")
    (session / "map/map_from_topic.json").write_text('{"ok": true}', encoding="utf-8")
    (session / "session.json").write_text(json.dumps({
        "serial": SERIAL, "started_at": "2026-12-22T12:00:00+08:00", "duration_s": 1.5,
        "task": {"name": "full_flow"}, "completeness": {"ok": True},
    }), encoding="utf-8")
    return session


def test_convert_synthetic_session_to_lerobot_v3(tmp_path):
    session = _write_session(tmp_path / "recordings")
    out = tmp_path / "datasets" / "g202"
    result = conv.convert(
        session, out, robot="g202", serial=SERIAL, run_id="wlr_test", workflow="full_flow",
        task="full_flow", instruction="全域流程", work_dir=tmp_path / "work",
    )
    n = result["frames"]
    assert n > 30 and result["episodes"] == 1
    assert result["videos"] == [
        "observation.images.hand_left", "observation.images.hand_right", "observation.images.top_head",
    ]
    assert result["data_parquets"] == ["data/chunk-000/file-000.parquet"]
    assert result["navigation_maps"] == ["map_from_topic.json"]

    info = json.loads((out / "meta/info.json").read_text(encoding="utf-8"))
    assert info["codebase_version"] == "v3.0" and info["robot_type"] == "g2a"
    assert info["fps"] == 30 and info["total_episodes"] == 1 and info["total_frames"] == n
    assert info["splits"] == {"train": "0:1"}
    assert info["features"]["observation.state"]["shape"] == [81]
    assert info["features"]["observation.state"]["field_descriptions"]["left_gripper_position"]["indices"] == [79]
    assert "action" not in info["features"]
    for vkey in result["videos"]:
        assert info["features"][vkey]["dtype"] == "video"
        assert info["features"][vkey]["video_info"]["video.codec"] == "h264"

    table = pq.read_table(out / "data/chunk-000/file-000.parquet")
    assert table.column_names == ["observation.state", "episode_index", "frame_index", "index", "task_index", "timestamp"]
    assert table.num_rows == n
    state_type = table.schema.field("observation.state").type
    assert pa.types.is_fixed_size_list(state_type) and state_type.list_size == 81
    assert pa.types.is_float32(state_type.value_type)
    state = table.column("observation.state").to_pylist()
    assert len(state[0]) == 81
    assert any(abs(v) > 0 for v in state[0][35:57])  # joint positions populated
    assert table.column("frame_index").to_pylist() == list(range(n))
    assert table.column("episode_index").to_pylist() == [0] * n
    assert table.column("task_index").to_pylist() == [0] * n
    ts = table.column("timestamp").to_pylist()
    assert abs(ts[-1] - (n - 1) / 30.0) < 1e-3

    episodes = pq.read_table(out / "meta/episodes/chunk-000/file-000.parquet").to_pylist()
    assert len(episodes) == 1
    ep = episodes[0]
    assert ep["episode_index"] == 0 and ep["length"] == n and ep["dataset_to_index"] == n
    assert ep["robot_serial"] == SERIAL and ep["robot"] == "g202" and ep["run"] == "wlr_test"
    assert ep["source_session"] == session.name
    assert ep["videos/observation.images.top_head/to_timestamp"] == pytest.approx(n / 30.0)
    assert "stats/observation.state/mean" in ep and len(ep["stats/observation.state/mean"]) == 81

    tasks = pq.read_table(out / "meta/tasks.parquet").to_pylist()
    assert tasks[0]["task_index"] == 0 and tasks[0]["__index_level_0__"] == "full_flow"
    stats = json.loads((out / "meta/stats.json").read_text(encoding="utf-8"))
    assert set(stats) == {"observation.state"}
    assert len(stats["observation.state"]["count"]) == 1

    manifest = json.loads((out / "meta/recording_manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == "maas-wetlab-recording/1"
    assert manifest["robot_serial"] == SERIAL and manifest["run_id"] == "wlr_test"
    assert manifest["n_frames"] == n and manifest["videos"] == result["videos"]
    assert (out / "meta/task_instruction.txt").read_text(encoding="utf-8").strip() == "全域流程"
    assert (out / "navigation_map" / SERIAL / "map_from_topic.json").is_file()
    for vkey in result["videos"]:
        video = out / "videos" / vkey / "chunk-000" / "file-000.mp4"
        assert video.is_file() and video.stat().st_size > 0
    # Temporary JPEG frames were cleaned up inside the given work dir.
    assert list((tmp_path / "work").glob("*/frames/*")) == []

    # Never overwrite an existing dataset directory.
    with pytest.raises(SystemExit):
        conv.convert(session, out, robot="g202", serial=SERIAL, run_id="wlr_test", workflow="full_flow")

    # Incomplete sessions are refused with the missing paths named.
    (session / "videos" / "gdk_hand_right_color.mp4").unlink()
    with pytest.raises(SystemExit) as excinfo:
        conv.convert(session, tmp_path / "datasets" / "broken", robot="g202", serial=SERIAL,
                     run_id="wlr_test", workflow="full_flow")
    assert "gdk_hand_right_color.mp4" in str(excinfo.value)


def test_convert_cli_prints_maas_result(tmp_path):
    session = _write_session(tmp_path / "recordings")
    out = tmp_path / "cli_out"
    proc = subprocess.run(
        [sys.executable, str(HERE / "convert_run_to_lerobot_v3.py"),
         "--session", str(session), "--out", str(out), "--robot", "g202", "--serial", SERIAL,
         "--run-id", "wlr_cli", "--workflow", "full_flow", "--instruction", "全域流程",
         "--work-dir", str(tmp_path / "work")],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.startswith(conv.RESULT_PREFIX)]
    assert len(lines) == 1
    result = json.loads(lines[0][len(conv.RESULT_PREFIX):])
    assert result["frames"] > 0 and result["episodes"] == 1 and result["data_parquets"]


class _FakePaginator:
    def __init__(self, client):
        self.client = client

    def paginate(self, Bucket, Prefix):  # noqa: N803
        assert Bucket == "example-bucket"
        contents = [{"Key": key, "Size": len(data)} for key, data in self.client.objects.items()
                    if key.startswith(Prefix)]
        yield {"Contents": contents}


class _FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.uploads: list[tuple[str, object]] = []
        self.drop_on_upload = False

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return _FakePaginator(self)

    def upload_file(self, filename, bucket, key, Config=None, ExtraArgs=None):  # noqa: N803
        self.uploads.append((key, ExtraArgs))
        if not self.drop_on_upload:
            self.objects[key] = Path(filename).read_bytes()


def test_upload_dataset_is_idempotent_and_verifies_sizes(tmp_path):
    dataset = tmp_path / "ds"
    (dataset / "meta/episodes/chunk-000").mkdir(parents=True)
    (dataset / "data/chunk-000").mkdir(parents=True)
    (dataset / "videos/observation.images.top_head/chunk-000").mkdir(parents=True)
    (dataset / "meta/info.json").write_text('{"codebase_version": "v3.0"}', encoding="utf-8")
    (dataset / "meta/episodes/chunk-000/file-000.parquet").write_bytes(b"episodes")
    (dataset / "data/chunk-000/file-000.parquet").write_bytes(b"data-parquet")
    (dataset / "videos/observation.images.top_head/chunk-000/file-000.mp4").write_bytes(b"video")
    uri = "s3://example-bucket/maas-backflow/20261222/session=wlr_t/robots/g202/"
    prefix = "maas-backflow/20261222/session=wlr_t/robots/g202"

    client = _FakeS3()
    result = upl.upload_dataset(client, dataset, uri)
    assert result["files"] == 4 and result["uploaded"] == 4 and result["skipped"] == 0
    assert result["dataset_uri"] == uri
    assert result["data_parquets"] == ["data/chunk-000/file-000.parquet"]
    assert result["videos"] == ["observation.images.top_head"]
    assert set(client.objects) == {
        f"{prefix}/meta/info.json",
        f"{prefix}/meta/episodes/chunk-000/file-000.parquet",
        f"{prefix}/data/chunk-000/file-000.parquet",
        f"{prefix}/videos/observation.images.top_head/chunk-000/file-000.mp4",
    }
    assert all(extra == {"ChecksumAlgorithm": "SHA256"} for _key, extra in client.uploads)

    # Second pass skips everything already present with the same size.
    again = upl.upload_dataset(client, dataset, uri)
    assert again["uploaded"] == 0 and again["skipped"] == 4 and len(client.uploads) == 4

    # Missing object after upload fails verification.
    client.drop_on_upload = True
    (dataset / "meta/extra.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        upl.upload_dataset(client, dataset, uri)

    # A different run prefix gets fresh keys.
    other = _FakeS3()
    upl.upload_dataset(other, dataset, "s3://example-bucket/maas-backflow/20261222/session=wlr_other/robots/g202/")
    assert all(key.startswith("maas-backflow/20261222/session=wlr_other/robots/g202/") for key in other.objects)

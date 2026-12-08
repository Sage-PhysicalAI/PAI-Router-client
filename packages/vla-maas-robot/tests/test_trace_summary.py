# SPDX-License-Identifier: MIT
"""The trace summarizer reads files only; it never opens a robot connection."""

import json
import math

import pytest

from quanta_eef_trace_summary import main, summarize_trace


def test_retimed_partial_chunk_distinguishes_model_rows_and_control_ticks(tmp_path):
    pose = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0] * 2
    events = [
        {"type": "episode_start", "control": {"retime_bimanual_eef": True}},
        {"type": "chunk", "skipped": 0, "rtt_ms": 10, "source_rows": 2, "queued_rows": 4},
        *[{"type": "tick", "queued_target": pose, "filtered_target": pose,
           "retime": {"fraction": fraction}} for fraction in (0.5, 1.0, 0.5)],
    ]
    path = tmp_path / "partial.jsonl"
    path.write_text("\n".join(json.dumps({**event, "episode_id": "e"}) for event in events))
    result = summarize_trace(path)[0]
    assert result["available_rows"] == 3
    assert result["retiming"] == {"enabled": True, "source_rows_received": 2,
                                  "queued_rows_received": 4, "source_endpoints_consumed": 1}


def test_appended_episodes_report_queue_delay_pose_error_and_no_raw_data(tmp_path, capsys):
    identity = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0] * 2
    queued = identity.copy()
    queued[0] = 0.006
    queued[7] = 0.02
    queued[5] = math.sin(0.05)
    queued[6] = math.cos(0.05)
    queued[13] = -1.0  # same right orientation as +1: quaternion double cover
    filtered = identity.copy()
    filtered[0] = 0.005
    filtered[7] = 0.02
    records = [
        {"type": "episode_start", "episode_id": "first", "t": 100.0, "mode": "dry_run",
         "instruction": "private instruction", "control": {"chunk_clock": "commands"}},
        {"type": "observation", "episode_id": "first", "t": 100.0, "seq": 7,
         "state": {"private": "private-key-value"}},
        {"type": "chunk", "episode_id": "first", "t": 100.4, "seq": 7,
         "skipped": 0, "rtt_ms": 400.0, "actions": [queued]},
        {"type": "tick", "episode_id": "first", "t": 100.5, "tick": 0, "chunk_seq": 7,
         "queued_target": queued, "filtered_target": filtered,
         "queued_gripper": [0.5, 0.8], "filtered_gripper": [0.4, 0.8],
         "clamped": ["eef_step", "eef_angle_step"]},
        {"type": "hold", "episode_id": "first", "t": 100.8, "tick": 1},
        {"type": "tick", "episode_id": "first", "t": 100.9, "tick": 1,
         "chunk_seq": 7, "queued_target": None, "filtered_target": None},
        {"type": "episode_end", "episode_id": "first", "t": 101.0,
         "summary": {"commands_sent": 0, "stopped": None}},
        {"type": "episode_start", "episode_id": "second", "t": 200.0,
         "mode": "dry_run", "control": {"chunk_clock": "commands"}},
        {"type": "tick", "episode_id": "second", "t": 200.1, "queued_target": None},
        {"type": "episode_end", "episode_id": "second", "t": 200.2,
         "summary": {"commands_sent": 0, "stopped": None}},
    ]
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in records), encoding="utf-8")

    reports = summarize_trace(path)
    assert len(reports) == 2
    first = reports[0]
    assert first["chunks"] == 1 and first["skipped_rows"]["total"] == 0
    assert first["observation_to_first_queued_target_ms"]["p50"] == pytest.approx(500)
    assert first["underruns"] == 1 and first["holds"] == 1
    assert first["available_rows"] == first["filtered_rows"] == 1
    assert first["queued_to_filtered_position_mm"]["left"]["p50"] == pytest.approx(1)
    assert first["queued_to_filtered_position_mm"]["right"]["max"] == 0
    assert first["queued_to_filtered_rotation_rad"]["left"]["max"] == pytest.approx(0.1)
    assert first["queued_to_filtered_rotation_rad"]["right"]["max"] == 0
    assert first["queued_to_filtered_gripper_raw"]["left"]["max"] == pytest.approx(0.1)
    assert first["clamped_rows"] == 1 and first["clamp_reasons"] == {
        "eef_angle_step": 1, "eef_step": 1,
    }
    assert reports[1]["underruns"] == 1 and reports[1]["filtered_rows"] == 0
    assert reports[1]["queued_to_filtered_position_mm"]["left"] is None

    assert main([str(path)]) == 0
    output = capsys.readouterr().out
    assert "private instruction" not in output and "private-key-value" not in output
    assert "queued_to_filtered_position_mm" in output


def test_unfiltered_row_is_not_counted_as_zero_error_and_bad_pose_is_rejected(tmp_path):
    path = tmp_path / "incomplete.jsonl"
    path.write_text(json.dumps({"type": "tick", "episode_id": "e", "t": 1.0,
                                "queued_target": [0.0] * 14, "filtered_target": None}) + "\n",
                    encoding="utf-8")
    report = summarize_trace(path)[0]
    assert report["available_rows"] == 1 and report["filtered_rows"] == 0
    assert report["queued_to_filtered_position_mm"]["left"] is None

    path.write_text(json.dumps({"type": "tick", "episode_id": "e", "t": 1.0,
                                "queued_target": [0.0] * 14,
                                "filtered_target": [0.0] * 14}) + "\n",
                    encoding="utf-8")
    with pytest.raises(ValueError, match="invalid trace data on line 1"):
        summarize_trace(path)

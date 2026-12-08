# SPDX-License-Identifier: MIT
from __future__ import annotations

import json

import numpy as np

from vla_maas_robot.recorder import EpisodeRecorder, NullRecorder


def test_recorder_writes_metadata_and_summarizes_frames(tmp_path):
    path = tmp_path / "episode.jsonl"
    with EpisodeRecorder(path) as recorder:
        recorder.plan(task_id="t1", instruction="pick", plan={"subtasks": []}, assignments=[])
        recorder.boundary(
            task_id="t1",
            subtask_id="s1",
            route="pi05",
            plan_revision=1,
            state={"joint_pos": np.zeros(6)},
            snapshot={"images": {"front": "abcd"}},
        )
        recorder.result(task_id="t1", subtask_id="s1", success=True, seconds=1.2, metrics={"episode_id": "e"})
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [line["kind"] for line in lines] == ["plan", "boundary", "result"]
    assert lines[1]["state"]["joint_pos"] == [0.0] * 6
    assert lines[1]["frames"] == {"front": 4}  # metadata only, not the image
    assert lines[2]["seconds"] == 1.2


def test_recorder_frames_are_opt_in(tmp_path):
    path = tmp_path / "episode.jsonl"
    recorder = EpisodeRecorder(path, include_frames=True)
    recorder.boundary(
        task_id="t1",
        subtask_id="s1",
        route="pi05",
        plan_revision=1,
        snapshot={"images": {"front": "abcd"}},
    )
    recorder.close()
    boundary = json.loads(path.read_text())
    assert boundary["frames"] == {"front": "abcd"}


def test_null_recorder_is_a_no_op():
    recorder = NullRecorder()
    assert recorder.plan(task_id="t", instruction="i", plan={}, assignments=[]) == {}
    assert recorder.boundary(task_id="t", subtask_id="s") == {}
    recorder.close()

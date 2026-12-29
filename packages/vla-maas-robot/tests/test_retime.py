# SPDX-License-Identifier: MIT
"""CPU-only trajectory retiming and strict synchronous loop regressions."""

import json
import threading
import time

import numpy as np
import pytest

from vla_maas_protocol import Provides, Requirements, ServerHello
from vla_maas_protocol import geometry as geo
from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.driver import Command, RobotDriver, RobotSpec, RobotState
from vla_maas_robot.loop import ControlLoop, LoopConfig
from vla_maas_robot.retime import retime_bimanual_chunk
from vla_maas_robot.safety import SafetyConfig, SafetyFilter


POSE = np.array([0., 0., 0., 0., 0., 0., 1.] * 2)


def test_retime_preserves_endpoints_and_uses_one_fraction_for_every_channel():
    start_grip = np.array([0.2, 0.8])
    first = POSE.copy()
    first[0], first[7] = 0.01, 0.004
    first[3:7] = geo.rpy_to_quat([0, 0, 0.04])
    second = first.copy()
    second[1], second[8] = 0.008, -0.002
    source = [Command("bimanual_eef_pose", first, np.array([0.22, 0.76])),
              Command("bimanual_eef_pose", second, np.array([0.3, 0.70]))]
    rows = retime_bimanual_chunk(source, POSE, start_grip,
                                position_step_m=.001, rotation_step_rad=.01, gripper_step=.01)
    endpoint_rows = [row for row in rows if row.meta["retime_fraction"] == 1]
    assert len(endpoint_rows) == 2
    for endpoint, original in zip(endpoint_rows, source):
        np.testing.assert_array_equal(endpoint.target, original.target)
        np.testing.assert_array_equal(endpoint.gripper, original.gripper)
    previous, previous_grip = POSE, start_grip
    for row in rows:
        for offset in (0, 7):
            assert np.linalg.norm(row.target[offset:offset + 3] - previous[offset:offset + 3]) <= .001 + 1e-12
            angle = 2 * np.arccos(np.clip(abs(np.dot(row.target[offset+3:offset+7], previous[offset+3:offset+7])), 0, 1))
            assert angle <= .01 + 1e-9
        assert np.max(np.abs(row.gripper - previous_grip)) <= .01 + 1e-12
        if row.meta["retime_source_row"] == 0:
            fraction = row.meta["retime_fraction"]
            assert row.target[0] / .01 == pytest.approx(fraction)
            assert row.target[7] / .004 == pytest.approx(fraction)
            np.testing.assert_allclose(row.gripper, start_grip + fraction * (source[0].gripper - start_grip))
        previous, previous_grip = row.target, row.gripper


def test_retime_rejects_malformed_or_unbounded_paths():
    with pytest.raises(ValueError, match="base_pose"):
        retime_bimanual_chunk([Command("bimanual_eef_pose", POSE, base_pose=np.zeros(3))], POSE, None,
                              position_step_m=.001, rotation_step_rad=.01, gripper_step=.01)
    with pytest.raises(ValueError, match="step limits"):
        retime_bimanual_chunk([], POSE, None, position_step_m=0, rotation_step_rad=.01, gripper_step=.01)
    with pytest.raises(ValueError, match="only accepts"):
        retime_bimanual_chunk([Command("joint_pos", np.zeros(12))], POSE, None,
                             position_step_m=.001, rotation_step_rad=.01, gripper_step=.01)
    far = POSE.copy()
    far[0] = 1000
    with pytest.raises(ValueError, match="exceeds"):
        retime_bimanual_chunk([Command("bimanual_eef_pose", far)], POSE, None,
                             position_step_m=.001, rotation_step_rad=.01, gripper_step=.01)


@pytest.mark.parametrize("angle", [.04, .06, .5, 3.0])
def test_rotation_dominant_retime_preserves_endpoint_through_safety(angle):
    robot = PoseRobot()
    target = POSE.copy()
    target[3:7] = geo.rpy_to_quat([0, 0, angle])
    source = Command("bimanual_eef_pose", target, robot.grip.copy())
    rows = retime_bimanual_chunk([source], POSE, robot.grip,
                                position_step_m=.001, rotation_step_rad=.01, gripper_step=.01)
    safety = SafetyFilter(robot.spec, SafetyConfig(start_mode="slow", slow_scale=.2,
                                                   max_eef_step_m=.005, max_eef_angle_rad=.05), 100)
    for row in rows:
        filtered = safety.filter(row, robot.read_state())
        assert filtered.meta["clamped"] == []
        np.testing.assert_allclose(filtered.target, row.target, atol=1e-14, rtol=0)
    np.testing.assert_allclose(filtered.target, target, atol=1e-14, rtol=0)


class PoseRobot(RobotDriver):
    def __init__(self, *, follows=True, stop=None):
        self.spec = RobotSpec("test", 12, np.array([[-3., 3.]] * 12), np.ones(12),
                              modes=("bimanual_eef_pose",), has_eef_pose=False,
                              has_bimanual_eef_pose=True, gripper_channels=2)
        self.pose, self.grip = POSE.copy(), np.array([.5, .5])
        self.follows, self.stop = follows, stop
        self.commands, self.holds = [], 0

    def read_state(self):
        return RobotState(time.monotonic(), np.zeros(12), gripper=self.grip.copy(), bimanual_eef_pose=self.pose.copy())

    def command(self, cmd):
        self.commands.append(cmd)
        if self.follows:
            self.pose = cmd.target.copy()
            self.grip = cmd.gripper.copy()
        if self.stop is not None and len(self.commands) == 2:
            self.stop.set()

    def hold(self):
        self.holds += 1


class PoseClient:
    def __init__(self, *, latency=0., robot=None, move_during_first=False):
        self.server = ServerHello(model="test", requires=Requirements(state=["bimanual_eef_pose", "gripper"]),
                                  provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"],
                                                    horizon=1, control_hz=100))
        self.latency, self.robot, self.move_during_first = latency, robot, move_during_first
        self.last_rtt_ms, self.request_timeout_s, self.requests = 0., 1., []

    def request(self, obs):
        self.requests.append(obs)
        time.sleep(self.latency)
        self.last_rtt_ms = self.latency * 1000
        if len(self.requests) > 2:
            return {"type": "stop", "reason": "test finished"}
        goal = np.asarray(obs["state"]["bimanual_eef_pose"]).copy()
        goal[0] += .004
        if self.move_during_first and len(self.requests) == 1:
            self.robot.pose[0] = .02
        return {"space": "bimanual_eef_pose", "actions": {
            "bimanual_eef_pose": goal[None, :], "gripper": np.array([[.5, .5]])}}


def make_loop(robot, client, trace, *, stale_ms=300):
    adapter = RobotAdapter(robot.spec, [])
    adapter.configure(client.server)
    cfg = LoopConfig(retime_bimanual_eef=True, chunk_clock="commands", prefetch_threshold=0,
                     trace_file=str(trace))
    safety = SafetyFilter(robot.spec, SafetyConfig(start_mode="slow", max_eef_step_m=.005,
                                                   slow_scale=.2, stop_on_rate_limit=False, stale_ms=stale_ms), 100)
    return ControlLoop(robot, {}, adapter, safety, client, cfg, log=lambda _: None)


@pytest.mark.parametrize("latency", [0., .08])
def test_sync_retime_replays_all_endpoints_after_fast_or_slow_inference(tmp_path, latency):
    robot = PoseRobot()
    client = PoseClient(latency=latency)
    trace = tmp_path / "trace.jsonl"
    stats = make_loop(robot, client, trace, stale_ms=50).run_episode("test", 100)
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    chunks = [event for event in events if event["type"] == "chunk"]
    ends = [event for event in events if event["type"] == "tick" and event["retime"].get("fraction") == 1]
    assert len(chunks) == len(ends) == 2
    assert stats.dropped_rows == 0 and all(chunk["skipped"] == 0 for chunk in chunks)
    assert all(chunk["source_rows"] == 1 and chunk["retimed_rows"] >= 4 for chunk in chunks)
    for event in ends:
        np.testing.assert_allclose(event["filtered_target"], event["retime"]["source_target"], atol=1e-10)
    if latency:
        assert stats.underruns > 0


def test_retime_starts_at_fresh_reply_feedback(tmp_path):
    robot = PoseRobot()
    client = PoseClient(latency=.08, robot=robot, move_during_first=True)
    make_loop(robot, client, tmp_path / "trace.jsonl").run_episode("test", 2)
    # The request observed x=0; at reply time x=.02. First target moves from
    # fresh feedback toward .004, never jumping back to the request's origin.
    first = robot.commands[0]
    assert .019 <= first.target[0] < .02
    assert first.target[0] == pytest.approx(
        .02 + first.meta["retime_fraction"] * (first.meta["retime_source_target"][0] - .02), abs=1e-12,
    )


def test_fast_refill_resets_old_safety_reference_to_measured_pose(tmp_path):
    robot = PoseRobot(follows=False)
    trace = tmp_path / "trace.jsonl"
    make_loop(robot, PoseClient(), trace, stale_ms=10000).run_episode("test", 100)
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    first_rows = [event for event in events if event["type"] == "tick" and event["retime"]
                  and event["retime"]["fraction"] == pytest.approx(1 / event["retime"]["steps"])]
    assert len(first_rows) == 2
    for event in first_rows:
        # float32 wire decoding can turn .004 / .001 into 4 + epsilon,
        # legitimately requiring five subdivisions instead of four.
        assert event["filtered_target"][0] == pytest.approx(
            event["retime"]["source_target"][0] / event["retime"]["steps"], abs=1e-10,
        )


def test_operator_can_cancel_inside_a_retimed_segment(tmp_path):
    stop = threading.Event()
    robot = PoseRobot(stop=stop)
    stats = make_loop(robot, PoseClient(), tmp_path / "trace.jsonl").run_episode("test", 100, stop)
    assert stats.stopped == "operator" and stats.commands_sent == 2
    assert robot.commands[-1].meta["retime_fraction"] < 1 and robot.holds >= 1


@pytest.mark.parametrize("extra", [{"prefetch_threshold": 1}, {"in_flight": 2}, {"chunk_clock": "ticks"},
                                   {"refill_policy": "adaptive"}, {"blend": "linear"}, {"smoothing": .5}])
def test_retime_requires_strict_sync(extra):
    with pytest.raises(ValueError, match="strict sync"):
        LoopConfig.from_dict({"retime_bimanual_eef": True, "prefetch_threshold": 0,
                              "chunk_clock": "commands", **extra})


def test_retime_rejects_non_pose_model_at_loop_initialization(tmp_path):
    robot, client = PoseRobot(), PoseClient()
    client.server.provides.space = "joint_pos"
    with pytest.raises(ValueError, match="driver and model"):
        make_loop(robot, client, tmp_path / "trace.jsonl")

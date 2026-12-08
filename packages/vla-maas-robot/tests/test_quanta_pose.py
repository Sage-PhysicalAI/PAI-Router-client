# SPDX-License-Identifier: MIT
"""CPU-only tests of native dual end-pose control. No robot SDK or ROS process is opened."""

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from vla_maas_protocol import Provides, Requirements, ServerHello
from vla_maas_protocol import geometry as geo
from vla_maas_robot.adapter import Calibration, RobotAdapter
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import Command, RobotState, make_driver
from vla_maas_robot.drivers.quanta import pose_driver as posemod
from vla_maas_robot.loop import _blend
from vla_maas_robot.safety import SafetyConfig, SafetyError, SafetyFilter


POSE = np.array([0.10, 0.02, 0.20, 0, 0, 0, 1,
                 0.11, -0.03, 0.21, 0, 0, 0, 1], dtype=np.float64)


class FakeFeedback:
    instances = []

    def __init__(self, *args, **kwargs):
        self.closed = False
        self.pose = POSE.copy()
        self.frames = {"left": "left_arm_neutral", "right": "right_arm_neutral"}
        self.waited_for = None
        self.instances.append(self)

    def wait_all(self, *, topics, **kwargs):
        self.waited_for = set(topics)

    def read(self, topic):
        side = "left" if topic.startswith("/left_") else "right"
        if topic.endswith("end_pose"):
            part = self.pose[:7] if side == "left" else self.pose[7:]
            return {"frame": self.frames[side], "position": list(part[:3]), "orientation": list(part[3:])}
        if topic.endswith("arm/joint_states"):
            return {"names": [f"{side}_arm_joint{i}" for i in range(1, 7)],
                    "positions": [0.0] * 6, "velocities": [0.0] * 6}
        return {"names": [f"{side}_arm_gripper"], "positions": [0.763]}

    def close(self):
        self.closed = True


class FakeSDK:
    instances = []

    def __init__(self, *args):
        self.calls = []
        self.mode = 0
        self.closed = False
        self.instances.append(self)

    def message(self, name, **fields):
        return {"type": name, **fields}

    def call(self, service, method, output, request=None, timeout=None):
        self.calls.append((service, method, output))
        assert (service, method, output) == (
            "RobotControl", "GetManipulatorControlMode", "xr.sdk.ManipulatorControlModeParam"
        )
        return SimpleNamespace(mode=self.mode)

    def execute(self, service, method, request, timeout=None):
        self.calls.append((service, method, request))

    def close(self):
        self.closed = True


class FakeSession:
    instances = []

    def __init__(self, address, descriptor, state_path, control_mode=1):
        self.client_id = "fake-pose"
        self.state_path = state_path
        self.control_mode = control_mode
        self.closed_with = None
        self.instances.append(self)

    def open(self):
        return self

    def check(self):
        pass

    def close(self, keep_enabled=False):
        self.closed_with = keep_enabled


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    FakeFeedback.instances.clear()
    FakeSDK.instances.clear()
    FakeSession.instances.clear()
    monkeypatch.setattr(posemod, "Feedback", FakeFeedback)
    monkeypatch.setattr(posemod, "SDK", FakeSDK)
    monkeypatch.setattr(posemod, "Session", FakeSession)
    return tmp_path


def _driver(tmp_path, **kw):
    kw.setdefault("home_pose_file", str(tmp_path / "home.json"))
    return posemod.QuantaX1ProPoseDriver(state_dir=str(tmp_path), **kw)


def test_read_only_connect_never_opens_sdk_even_with_motion_flag(fakes):
    drv = _driver(fakes, motion_enabled=True)
    drv.connect()
    try:
        assert drv.session is None and drv.sdk is None
        assert FakeSDK.instances == [] and FakeSession.instances == []
        assert FakeFeedback.instances[-1].waited_for == set(posemod.TOPICS + posemod.POSE_TOPICS)
        np.testing.assert_allclose(drv.read_state().bimanual_eef_pose, POSE)
        assert drv.spec.state_fields() == ["bimanual_eef_pose", "gripper"]
        drv.hold()  # unprepared driver is strictly read-only
        with pytest.raises(RuntimeError, match="not connected"):
            drv.command(Command("bimanual_eef_pose", POSE))
        with pytest.raises(RuntimeError, match="record-home"):
            drv.home()
    finally:
        drv.close()
    assert FakeSDK.instances == [] and FakeSession.instances == []


@pytest.mark.parametrize("shared", [False, True])
def test_pose_driver_uses_configured_heartbeat_path(fakes, shared):
    path = fakes / "shared" / "heartbeat.json"
    kwargs = {"heartbeat_state_file": str(path)} if shared else {}
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526], **kwargs)
    drv.connect()
    try:
        assert drv.session is None
        drv.prepare_motion()
        assert drv.session.state_path == (path if shared else fakes / "pose-exit-heartbeat.json")
        assert drv.session.control_mode == 0
    finally:
        drv.close()


def test_neutral_frame_and_quaternion_are_verified_before_handoff(fakes):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 4.5])
    drv.connect()
    try:
        drv.feedback.frames["right"] = "base_link"
        with pytest.raises(ValueError, match="right end pose frame"):
            drv.read_state()
        with pytest.raises(ValueError, match="right end pose frame"):
            drv.prepare_motion()
        assert FakeSDK.instances == [] and FakeSession.instances == []
        drv.feedback.frames["right"] = "right_arm_neutral"
        drv.feedback.pose[10:14] = 0
        with pytest.raises(ValueError, match="quaternion norm"):
            drv.read_state()
    finally:
        drv.close()


def test_explicit_handoff_requires_sdk_gripper_units(fakes):
    drv = _driver(fakes, motion_enabled=True)
    drv.connect()
    try:
        with pytest.raises(RuntimeError, match="sdk_gripper_range"):
            drv.prepare_motion()
        assert FakeSDK.instances == [] and FakeSession.instances == []
    finally:
        drv.close()
    with pytest.raises(ValueError, match="sdk_gripper_range"):
        _driver(fakes, sdk_gripper_range=[0, float("nan")])


def test_native_sdk_gets_two_independent_xyzw_poses_and_separate_gripper_units(fakes):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526],
                  command_hz=400, interp_max_s=0.02)
    drv.connect()
    try:
        drv.prepare_motion()
        assert FakeSession.instances[-1].control_mode == 0
        goal = POSE.copy()
        goal[0], goal[7] = 0.12, 0.09
        goal[3:7] = geo.rpy_to_quat(np.array([0.0, 0.0, 0.1]))
        goal[10:14] = geo.rpy_to_quat(np.array([0.0, 0.0, -0.1]))
        drv.command(Command("bimanual_eef_pose", goal, np.array([0.0, 1.526])))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and (drv._sent is None or not np.allclose(drv._sent, goal)):
            time.sleep(0.01)
        np.testing.assert_allclose(drv._sent, goal)
        calls = [c for c in drv.sdk.calls if c[1] == "SetEndPose"]
        assert {c[0] for c in calls} == {"LeftArmController", "RightArmController"}
        for side, part in (("Left", goal[:7]), ("Right", goal[7:])):
            native = [c[2] for c in calls if c[0] == f"{side}ArmController"][-1]
            assert native["type"] == "geometry_msgs.Pose"
            np.testing.assert_allclose([native["position"][k] for k in ("x", "y", "z")], part[:3])
            np.testing.assert_allclose([native["orientation"][k] for k in ("x", "y", "z", "w")], part[3:])
        grips = {c[0]: c[2]["position"] for c in drv.sdk.calls if c[1] == "SetPosition"}
        assert grips == pytest.approx({"LeftGripperController": 0.763 - 0.05 * 1.526,
                                       "RightGripperController": 0.763 + 0.05 * 1.526})
        np.testing.assert_allclose(drv._grip_commanded, [0.763 - 0.05 * 1.526, 0.763 + 0.05 * 1.526])
        assert any(c[1] == "GetManipulatorControlMode" for c in drv.sdk.calls)
        # A stop target comes from *measured* neutral poses, not the old policy target.
        drv.feedback.pose[0] = 0.105
        drv.feedback.pose[7] = 0.115
        drv.hold()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and (drv._sent is None or
                                               not np.allclose(drv._sent, drv.feedback.pose)):
            time.sleep(0.01)
        np.testing.assert_allclose(drv._sent, drv.feedback.pose)
        drv.sdk.mode = 1
        with pytest.raises(RuntimeError, match="mode was changed"):
            drv._write(goal, None)
    finally:
        drv.close()
    assert FakeSession.instances[-1].closed_with is False


def test_stale_pose_at_hold_cancels_old_arm_and_gripper_plan(fakes):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 4.5],
                  command_hz=200, interp_max_s=0.3)
    drv.connect()
    try:
        drv.prepare_motion()
        goal = POSE.copy()
        goal[0] += 0.2
        drv.command(Command("bimanual_eef_pose", goal, np.array([0.0, 1.526])))
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and drv._sent is None:
            time.sleep(0.005)
        assert drv._sent is not None and drv._sent[0] < goal[0]
        drv.feedback.frames["left"] = "wrong-frame"  # equivalent to a failed fresh pose read
        drv.hold()
        assert drv._plan is None and drv._grip_target is None
        writes = len(drv.sdk.calls)
        time.sleep(0.05)
        assert len(drv.sdk.calls) == writes  # no more writes toward the abandoned policy target
    finally:
        drv.close()


def test_hold_is_written_before_return_even_without_writer_scheduling(fakes, monkeypatch):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526])
    monkeypatch.setattr(drv, "_start_writer", lambda: None)
    drv.connect()
    try:
        drv.prepare_motion()
        goal = POSE.copy()
        goal[0] += 0.1
        drv.command(Command("bimanual_eef_pose", goal))
        assert drv._plan is not None
        drv.hold()
        # close() must not be able to discard a queued-but-unsent hold.
        assert drv._plan is None
        np.testing.assert_allclose(drv._sent, POSE)
        writes = [call for call in drv.sdk.calls if call[1] == "SetEndPose"]
        assert [call[0] for call in writes] == ["LeftArmController", "RightArmController"]
        assert not any(call[1] == "SetPosition" for call in drv.sdk.calls)
    finally:
        drv.close()


def test_pose_adapter_sends_only_pose_and_gripper_and_rejects_bad_actions(fakes):
    spec = _driver(fakes).spec
    frames = {"left": "left_arm_neutral", "right": "right_arm_neutral"}
    adapter = RobotAdapter(spec, [], Calibration(gripper_raw_range=(0, 1.526)))
    hello = adapter.hello("quanta-x1pro-01", jpeg=False)
    assert hello.state == ["bimanual_eef_pose", "gripper"] and hello.pose_frames == frames
    adapter.configure(ServerHello(
        model="wallx_quanta_x1_pro_eef",
        requires=Requirements(state=["bimanual_eef_pose", "gripper"], pose_frames=frames),
        provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"], horizon=1),
    ))
    state = RobotState(0.0, np.zeros(12), joint_vel=np.zeros(12),
                       bimanual_eef_pose=POSE, gripper=np.array([0.0, 1.526]))
    obs = adapter.build_obs(state, {}, seq=1, instruction="test", episode_id="e")
    assert set(obs["state"]) == {"bimanual_eef_pose", "gripper"}
    np.testing.assert_allclose(obs["state"]["gripper"], [0, 1])
    msg = {"space": "bimanual_eef_pose", "actions": {"bimanual_eef_pose": POSE[None, :],
                                                      "gripper": np.array([[1.0, 0.0]])}}
    cmd = adapter.to_commands(msg)[0]
    np.testing.assert_allclose(cmd.target, POSE)
    np.testing.assert_allclose(cmd.gripper, [1.526, 0.0])
    with pytest.raises(ValueError, match="expected 14"):
        adapter.to_commands({"space": msg["space"], "actions": {"bimanual_eef_pose": np.zeros((1, 13))}})
    bad = POSE.copy()
    bad[10:14] = 0
    with pytest.raises(ValueError, match="quaternion norm"):
        adapter.to_commands({"space": msg["space"], "actions": {"bimanual_eef_pose": bad[None, :]}})


def test_per_arm_workspace_and_pose_step_limits(fakes):
    spec = _driver(fakes).spec
    state = RobotState(0.0, np.zeros(12), gripper=np.array([0.763, 0.763]), bimanual_eef_pose=POSE)
    with pytest.raises(ValueError, match="workspace_by_arm"):
        SafetyFilter(spec, SafetyConfig(workspace={"x": [0, 1], "y": [-1, 1], "z": [0, 1]}), 30)
    boxes = {"left": {"x": [0.0, 0.3], "y": [-0.2, 0.2], "z": [0, 0.4]},
             "right": {"x": [0.0, 0.3], "y": [-0.2, 0.2], "z": [0, 0.4]}}
    safe = SafetyFilter(spec, SafetyConfig(max_eef_step_m=0.01, max_eef_angle_rad=0.02,
                                          workspace_by_arm=boxes, stop_on_rate_limit=False), 30)
    safe.check_state(state)
    goal = POSE.copy()
    goal[:3] += [0.03, 0.04, 0]
    goal[7:10] += [-0.03, 0, 0.04]
    goal[3:7] = geo.rpy_to_quat(np.array([0, 0, 0.2]))
    goal[10:14] = geo.rpy_to_quat(np.array([0, 0, -0.2]))
    out = safe.filter(Command("bimanual_eef_pose", goal, np.array([0.0, 1.526])), state)
    for offset in (0, 7):
        assert np.linalg.norm(out.target[offset:offset + 3] - POSE[offset:offset + 3]) <= 0.0100001
        assert abs(np.linalg.norm(out.target[offset + 3:offset + 7]) - 1) < 1e-12
        angle = 2 * np.arccos(abs(np.dot(out.target[offset + 3:offset + 7], POSE[offset + 3:offset + 7])))
        assert angle <= 0.020001
    assert safe.stats.reasons["eef_step"] == 2 and safe.stats.reasons["eef_angle_step"] == 2
    assert safe.stats.reasons["gripper_step"] == 1
    np.testing.assert_allclose(out.gripper, [0.763 - 0.05 * 1.526, 0.763 + 0.05 * 1.526])
    moved = POSE.copy()
    moved[7] = 0.4
    with pytest.raises(SafetyError, match="right end effector"):
        safe.check_state(RobotState(0.0, np.zeros(12), bimanual_eef_pose=moved))


def test_chunk_blend_interpolates_both_arm_quaternions_on_short_arc():
    goal = POSE.copy()
    goal[:3] += [0.02, 0, 0]
    goal[7:10] += [0, 0.03, 0]
    goal[3:7] = geo.rpy_to_quat(np.array([0, 0, 0.2]))
    goal[10:14] = -geo.rpy_to_quat(np.array([0, 0, -0.4]))
    mid = _blend(Command("bimanual_eef_pose", POSE), Command("bimanual_eef_pose", goal), 0.5)
    np.testing.assert_allclose(mid.target[:3], POSE[:3] + [0.01, 0, 0])
    np.testing.assert_allclose(mid.target[7:10], POSE[7:10] + [0, 0.015, 0])
    np.testing.assert_allclose(mid.target[3:7], geo.rpy_to_quat(np.array([0, 0, 0.1])))
    np.testing.assert_allclose(mid.target[10:14], geo.rpy_to_quat(np.array([0, 0, -0.2])))


def test_readonly_yaml_and_dry_run_never_prepare_motion(fakes, monkeypatch):
    from vla_maas_robot import config as robot_config, robotctl

    monkeypatch.setattr(robot_config, "resolve_key", lambda *args: "fake-test-key")
    config = load_robot_config(Path(__file__).parents[1] / "robots" / "quanta-wallx-eef-readonly.yaml")
    assert config.driver["motion_enabled"] is False and config.safety.start_mode == "dry_run"
    assert config.driver["sdk_gripper_range"] == [0.0, 1.526]  # vendor G raw target is forwarded to SDK
    assert config.control.prefetch_threshold == 0 and config.control.in_flight == 1
    assert config.control.chunk_clock == "commands"
    assert isinstance(make_driver(config.driver), posemod.QuantaX1ProPoseDriver)
    # Even if a user accidentally enables motion in YAML, explicit dry_run never takes SDK ownership.
    config.driver["motion_enabled"] = True
    config.driver["startup_lift_m"] = 0.33
    config.driver["state_dir"] = str(fakes)

    def fake_open(cfg, stack):
        drv = make_driver(cfg.driver)
        drv.connect()
        stack.callback(drv.close)
        return drv, {}, {}

    class FakeLoop:
        control_hz = 30.0

        def __init__(self, *args, **kwargs):
            pass

    fake_client = SimpleNamespace(
        server=ServerHello(model="wallx_quanta_x1_pro_eef",
                           requires=Requirements(state=["bimanual_eef_pose", "gripper"],
                                                 pose_frames={"left": "left_arm_neutral", "right": "right_arm_neutral"}),
                           provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose"], control_hz=30)),
        session_id="fake", ready={"revision": "fake"},
    )
    monkeypatch.setattr(robotctl, "_open", fake_open)
    monkeypatch.setattr(robotctl, "_connect", lambda *args: fake_client)
    monkeypatch.setattr(robotctl, "ControlLoop", FakeLoop)
    assert robotctl.run_robot(config, mode="dry_run", instruction="test", episodes=0, max_steps=0,
                              stop=threading.Event(), out=lambda msg: None) == 0
    assert FakeSDK.instances == [] and FakeSession.instances == []
    assert robotctl.run_robot(config, mode="dry_run", instruction="test", episodes=0, max_steps=0,
                              stop=threading.Event(), out=lambda msg: None, home_first=True) == 1
    assert FakeSDK.instances == [] and FakeSession.instances == []


def test_lift_preparation_is_only_called_from_explicit_run_hook(fakes, monkeypatch):
    calls = []
    monkeypatch.setattr(posemod, "move_lift", lambda sdk, session, target, stop, **kw:
                        calls.append((target, kw["speed_m_s"])) or True)
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526], startup_lift_m=0.33)
    drv.connect()
    try:
        stop = threading.Event()
        stop.set()
        assert drv.prepare_run(stop) is False
        assert calls == [] and drv.session is None
        stop.clear()
        drv.prepare_motion()
        assert calls == []
        assert drv.prepare_run(stop) is True
        assert calls == [(0.33, 0.02)]
    finally:
        drv.close()


@pytest.mark.parametrize("motion_enabled", [False, True])
def test_record_home_saves_measured_neutral_pose_without_sdk_handoff(fakes, motion_enabled):
    drv = _driver(fakes, motion_enabled=motion_enabled)
    drv.connect()
    try:
        drv.feedback.pose[2] -= 0.01
        path = drv.record_home()
        record = json.loads(path.read_text())
        assert record["version"] == 1 and record["pose_frames"] == drv.spec.pose_frames
        np.testing.assert_allclose(record["bimanual_eef_pose"], drv.feedback.pose)
        assert "recorded_at" in record and "gripper" not in record
        assert FakeSDK.instances == [] and FakeSession.instances == []
        # Explicit recording replaces the previous pose atomically.
        drv.feedback.pose[2] -= 0.01
        drv.record_home()
        np.testing.assert_allclose(json.loads(path.read_text())["bimanual_eef_pose"], drv.feedback.pose)
    finally:
        drv.close()


def test_home_record_validation_precedes_control_handoff(fakes):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526])
    drv.connect()
    try:
        with pytest.raises(RuntimeError, match="record-home"):
            drv.home()
        path = drv.record_home()
        record = json.loads(path.read_text())
        record["pose_frames"]["left"] = "base_link"
        path.write_text(json.dumps(record))
        with pytest.raises(ValueError, match="neutral"):
            drv.home()
        record["pose_frames"] = drv.spec.pose_frames
        record["bimanual_eef_pose"][3:7] = [0, 0, 0, 0]
        path.write_text(json.dumps(record))
        with pytest.raises(ValueError, match="quaternion"):
            drv.home()
        assert FakeSDK.instances == [] and FakeSession.instances == []
    finally:
        drv.close()


def test_home_streams_rate_limited_targets_and_waits_for_measured_arrival(fakes, monkeypatch):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526],
                  home_position_tolerance_m=0.0001, home_rotation_tolerance_rad=0.001)
    drv.connect()
    try:
        goal = POSE.copy()
        goal[0] += 0.004
        goal[8] -= 0.002
        goal[3:7] = geo.rpy_to_quat(np.array([0, 0, 0.02]))
        drv.feedback.pose = goal.copy()
        drv.record_home()
        drv.feedback.pose = POSE.copy()
        sent = []
        original_write = drv._write

        def track(pose, grip):
            assert grip is None  # home never opens/closes either gripper
            original_write(pose, grip)
            sent.append(pose.copy())
            drv.feedback.pose = pose.copy()  # fake the physical controller's feedback

        monkeypatch.setattr(drv, "_write", track)
        assert drv.home_with_stop(threading.Event()) is True
        np.testing.assert_allclose(drv.read_state().bimanual_eef_pose, goal, atol=1e-6)
        assert len(sent) >= 5
        previous = POSE
        for pose in sent:
            distance, angle = drv._home_error(pose, previous)
            assert distance <= drv.home_speed_m_s / 30 + 1e-9
            assert angle <= drv.home_rotation_speed_rad_s / 30 + 1e-7
            previous = pose
        assert not any(call[1] == "SetPosition" for call in drv.sdk.calls)
        assert drv._plan is None
    finally:
        drv.close()


def test_home_times_out_when_sdk_accepts_but_feedback_does_not_move(fakes):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526], home_timeout_s=0.1)
    drv.connect()
    try:
        drv.feedback.pose[0] += 0.1
        drv.record_home()
        drv.feedback.pose = POSE.copy()
        with pytest.raises(TimeoutError, match="home did not converge"):
            drv.home()
        events = [json.loads(line) for line in (fakes / "home-trace.jsonl").read_text().splitlines()]
        timed_out = next(event for event in events if event["event"] == "timeout")
        assert timed_out["errors"]["left"]["position_mm"] == pytest.approx(100)
        assert timed_out["errors"]["right"]["position_mm"] == pytest.approx(0)
        assert events[-2]["event"] == "hold_begin" and events[-1]["event"] == "hold_end"
        np.testing.assert_allclose(drv._sent, POSE)  # timeout held the actual pose
        assert drv._plan is None
    finally:
        drv.close()


def test_home_operator_stop_is_checked_before_handoff_and_between_targets(fakes, monkeypatch):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526])
    drv.connect()
    stop = threading.Event()
    try:
        stop.set()
        assert drv.home_with_stop(stop) is False
        assert FakeSDK.instances == [] and FakeSession.instances == []
        stop.clear()
        drv.feedback.pose[0] += 0.1
        drv.record_home()
        drv.feedback.pose = POSE.copy()
        original_write = drv._write
        targets = []

        def interrupt(pose, grip):
            original_write(pose, grip)
            targets.append(pose.copy())
            stop.set()

        monkeypatch.setattr(drv, "_write", interrupt)
        assert drv.home_with_stop(stop) is False
        assert len(targets) == 2  # one moving reference followed by measured hold
        events = [json.loads(line) for line in (fakes / "home-trace.jsonl").read_text().splitlines()]
        assert "cancelled" in [event["event"] for event in events]
        np.testing.assert_allclose(targets[-1], POSE)
        assert drv._plan is None
    finally:
        drv.close()


def test_home_accepts_observed_five_mm_residual_only_after_settling(fakes, monkeypatch, capsys):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526])
    monkeypatch.setattr(drv, "_start_writer", lambda: None)
    drv.connect()
    stop = threading.Event()
    clock = [0.0]
    monkeypatch.setattr(posemod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(stop, "wait", lambda seconds: clock.__setitem__(0, clock[0] + seconds) or False)
    try:
        drv.record_home()
        drv.feedback.pose[7] += 0.004807
        drv.feedback.pose[10:14] = geo.rpy_to_quat(np.array([0, 0, np.deg2rad(1.472)]))
        assert drv.home_with_stop(stop) is True
        assert clock[0] >= 0.5
        events = [json.loads(line) for line in (fakes / "home-trace.jsonl").read_text().splitlines()]
        assert events[0]["position_tolerance_mm"] == 5
        reached = next(event for event in events if event["event"] == "reached")
        assert reached["errors"]["right"]["position_mm"] == pytest.approx(4.807)
        assert reached["errors"]["right"]["rotation_deg"] == pytest.approx(1.472)
        assert reached["elapsed_s"] >= 0.5
        assert not any(event["event"] == "reference" for event in events)
        assert "home reached" in capsys.readouterr().out
    finally:
        drv.close()


def test_home_settle_resets_outside_tolerance_and_progress_is_throttled(fakes, monkeypatch):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526], home_timeout_s=4)
    monkeypatch.setattr(drv, "_start_writer", lambda: None)
    drv.connect()
    stop = threading.Event()
    clock = [0.0]
    monkeypatch.setattr(posemod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(stop, "wait", lambda seconds: clock.__setitem__(0, clock[0] + seconds) or False)
    original_read = drv.read_state
    try:
        drv.record_home()

        def noisy_feedback():
            drv.feedback.pose[7] = POSE[7] + (0.006 if 0.3 <= clock[0] < 1.3 else 0.004)
            return original_read()

        monkeypatch.setattr(drv, "read_state", noisy_feedback)
        assert drv.home_with_stop(stop) is True
        assert clock[0] >= 1.8  # initial 0.3 s within tolerance did not count after the excursion
        events = [json.loads(line) for line in (fakes / "home-trace.jsonl").read_text().splitlines()]
        progress = [event["elapsed_s"] for event in events if event["event"] == "progress"]
        assert 2 <= len(progress) <= 3
        assert all(b - a >= 1.0 for a, b in zip(progress, progress[1:]))
    finally:
        drv.close()


@pytest.mark.parametrize("settle", [-0.1, float("nan"), float("inf")])
def test_home_settle_must_be_finite_and_nonnegative(fakes, settle):
    with pytest.raises(ValueError, match="home_settle_s"):
        _driver(fakes, home_settle_s=settle)


def test_home_partial_first_sdk_write_still_holds_both_arms(fakes, monkeypatch):
    drv = _driver(fakes, motion_enabled=True, sdk_gripper_range=[0, 1.526])
    drv.connect()
    try:
        drv.feedback.pose[0] += 0.1
        drv.record_home()
        drv.feedback.pose = POSE.copy()
        drv.prepare_motion()
        original_execute = drv.sdk.execute
        failed = False

        def fail_first_right(service, method, request, timeout=None):
            nonlocal failed
            if service == "RightArmController" and method == "SetEndPose" and not failed:
                failed = True
                raise RuntimeError("right arm rejected first home row")
            original_execute(service, method, request, timeout)

        monkeypatch.setattr(drv.sdk, "execute", fail_first_right)
        with pytest.raises(RuntimeError, match="right arm rejected"):
            drv.home()
        writes = [call for call in drv.sdk.calls if call[1] == "SetEndPose"]
        assert [call[0] for call in writes] == ["LeftArmController", "LeftArmController", "RightArmController"]
        for offset, call in zip((0, 7), writes[-2:]):
            np.testing.assert_allclose([call[2]["position"][axis] for axis in ("x", "y", "z")],
                                       POSE[offset:offset + 3])
        np.testing.assert_allclose(drv._sent, POSE)
        assert drv._plan is None
    finally:
        drv.close()

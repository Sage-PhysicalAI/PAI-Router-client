# SPDX-License-Identifier: MIT
"""Quanta X1 Pro driver and camera against a fake ROS feedback worker and a fake SDK; no robot needed."""

import io
import sys
import textwrap
import time
import types
from pathlib import Path

import numpy as np
import pytest
from vla_maas_protocol import Provides, Requirements, ServerHello
from vla_maas_robot.adapter import Calibration, RobotAdapter
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import Command, make_driver
from vla_maas_robot.drivers.quanta import camera as qcam
from vla_maas_robot.drivers.quanta import driver as qdrv
from vla_maas_robot.drivers.quanta.dream_motion import tcp_position
from vla_maas_robot.drivers.quanta.driver import BinaryGripper, QuantaX1ProDriver
from vla_maas_robot.drivers.quanta.mock import DEFAULT_START, QuantaX1ProMockDriver
from vla_maas_robot.drivers.quanta.feedback import Feedback, docker_python
from vla_maas_robot.safety import SafetyConfig, SafetyFilter
from vla_maas_robot.testing import check_driver

ROBOTS = Path(__file__).parents[1] / "robots"

# Prints what ros_feedback.py prints inside the container: one JSON line per topic, fresh stamps, at 100 Hz.
FAKE_WORKER = textwrap.dedent(
    """
    import json, sys, time
    q = {"left": [0.1, 0.2, -0.3, 0.0, 0.1, 0.0], "right": [-0.1, 0.2, -0.3, 0.0, -0.1, 0.0]}
    while True:
        for side in ("left", "right"):
            names = [f"{side}_arm_joint{i}" for i in range(1, 7)]
            print(json.dumps({"topic": f"/{side}_arm/joint_states", "stamp": time.time(), "names": names[::-1],
                              "positions": q[side][::-1], "velocities": [0.0] * 6, "efforts": [0.0] * 6}))
            print(json.dumps({"topic": f"/{side}_gripper/joint_states", "stamp": time.time(),
                              "names": [f"{side}_arm_gripper"], "positions": [0.763], "velocities": [0.0],
                              "efforts": [0.0]}))
        sys.stdout.flush()
        time.sleep(0.01)
    """
)


class FakeMessage(dict):
    pass


class FakeSDK:
    def __init__(self, address="127.0.0.1:50051", descriptor=None):
        self.calls = []

    def message(self, name, **fields):
        return FakeMessage(name=name, **fields)

    def execute(self, service, method, request, timeout=0.5):
        self.calls.append((service, method, dict(request)))

    def close(self):
        pass


class FakeSession:
    instances = []

    def __init__(self, address, descriptor, state_path):
        self.client_id = "fake"
        self.state_path = state_path
        self.closed_with = None
        FakeSession.instances.append(self)

    def open(self):
        return self

    def check(self):
        pass

    def close(self, keep_enabled=False):
        self.closed_with = keep_enabled


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    def feedback(container, ros_setup, max_age_s, log_path):
        return Feedback(max_age_s=max_age_s, command=[sys.executable, "-u", "-c", FAKE_WORKER])

    monkeypatch.setattr(qdrv, "Feedback", feedback)
    monkeypatch.setattr(qdrv, "SDK", FakeSDK)
    monkeypatch.setattr(qdrv, "Session", FakeSession)
    FakeSession.instances.clear()
    return tmp_path


def _driver(tmp_path, **kw):
    return QuantaX1ProDriver(state_dir=str(tmp_path), **kw)


def test_spec_is_two_arms_with_two_gripper_channels():
    spec = QuantaX1ProDriver().spec
    assert spec.dof == 12 and spec.gripper_channels == 2 and spec.field_dims() == {"gripper": 2}
    assert spec.modes == ("joint_pos",) and not spec.has_eef_pose
    assert spec.joint_limits.shape == (12, 2) and spec.gripper_range == (0.0, 1.526)
    with pytest.raises(ValueError, match="manufacturer zero"):
        QuantaX1ProDriver(home_joints=[0.1] * 12)
    with pytest.raises(ValueError, match="twelve"):
        QuantaX1ProDriver(joint_limits=[[-1, 1]] * 6)


def test_read_only_reads_feedback_and_refuses_motion(fakes):
    drv = _driver(fakes)
    drv.connect()
    try:
        state = drv.read_state()
        np.testing.assert_allclose(state.joint_pos[:6], [0.1, 0.2, -0.3, 0.0, 0.1, 0.0])  # reordered by name
        np.testing.assert_allclose(state.joint_pos[6:], [-0.1, 0.2, -0.3, 0.0, -0.1, 0.0])
        np.testing.assert_allclose(state.gripper, [0.763, 0.763])
        assert drv.session is None  # no SDK ownership, no mode change
        with pytest.raises(RuntimeError, match="read-only"):
            drv.command(Command("joint_pos", state.joint_pos, np.array([0.0, 0.0])))
        with pytest.raises(RuntimeError, match="read-only"):
            drv.home()
        drv.hold()  # nothing commanded: no-op
    finally:
        drv.close()


def test_conformance_read_only(fakes):
    results = check_driver(_driver(fakes), reads=3)
    assert all(r.ok for r in results), [r for r in results if not r.ok]


@pytest.mark.parametrize("shared", [False, True])
def test_joint_driver_uses_configured_heartbeat_path(fakes, shared):
    path = fakes / "shared" / "heartbeat.json"
    kwargs = {"heartbeat_state_file": str(path)} if shared else {}
    drv = _driver(fakes, motion_enabled=True, **kwargs)
    drv.connect()
    try:
        assert drv.session.state_path == (path if shared else fakes / "exit-heartbeat.json")
    finally:
        drv.close()


def test_motion_interpolates_both_arms_and_binarises_the_gripper(fakes):
    drv = _driver(fakes, motion_enabled=True, gripper_binary=True, command_hz=400, interp_max_s=0.05)
    drv.connect()
    try:
        start = drv.read_state().joint_pos
        goal = start + 0.04
        drv.command(Command("joint_pos", goal, np.array([0.2, 1.5])))  # left asks closed, right asks open
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and (drv._sent is None or not np.allclose(drv._sent, goal)):
            time.sleep(0.01)
        np.testing.assert_allclose(drv._sent, goal)
        arms = [c for c in drv.sdk.calls if c[1] == "SetJointPositions"]
        services = {c[0] for c in arms}
        assert services == {"LeftArmController", "RightArmController"}
        lefts = [np.asarray(c[2]["positions"]) for c in arms if c[0] == "LeftArmController"]
        assert len(lefts) > 1 and np.all(np.diff([l[0] for l in lefts]) >= -1e-12)  # monotone ramp, not a jump
        grips = {c[0]: c[2]["position"] for c in drv.sdk.calls if c[1] == "SetPosition"}
        # measured 0.763 / 1.526 = 0.5 -> starts open; left 0.2/1.526 < 0.35 closes now, right stays open
        assert grips == {"LeftGripperController": 0.0, "RightGripperController": 1.526}
        with pytest.raises(ValueError, match="outside joint_limits"):
            drv.command(Command("joint_pos", np.full(12, 9.0)))
    finally:
        drv.close()
    assert FakeSession.instances[-1].closed_with is True  # keep_enabled_on_exit


def test_tcp_speed_cap_needs_no_dream_profile(tmp_path):
    """The TCP cap is the arm's own kinematics: it stands alone, for any model on this robot."""
    drv = _driver(tmp_path, motion_enabled=True, max_ee_speed_m_s=0.3)  # no dream_api_compat
    assert drv.joint_target_limiter is not None and drv.joint_target_limiter.max_speed == 0.3
    limit = drv.joint_target_limiter
    period = 1.0 / 200.0
    start = np.zeros(12)
    goal = start.copy()
    goal[0] = 0.8  # a far swing: ~0.6 m of TCP travel for one arm
    limited = limit(goal, start, period)
    moved = np.linalg.norm(
        tcp_position(limited[:6]) - tcp_position(start[:6])
    )
    assert moved <= 0.3 * period + 1e-12
    np.testing.assert_allclose(limit(start, start, period), start)  # still targets stand still


def test_binary_gripper_hysteresis():
    b = BinaryGripper()
    assert b.update(0.6, measured=1.0, now=0.0) == 1.0  # starts from the measured state
    assert b.update(0.3, 1.0, 0.1) == 0.0  # closes at once
    assert [b.update(0.9, 0.0, t) for t in (0.2, 0.3, 0.4, 0.5, 0.6)] == [0.0] * 5  # opening needs 0.5 s
    assert b.update(0.9, 0.0, 0.75) == 1.0
    b.update(0.2, 1.0, 0.85)
    b.update(0.9, 0.0, 0.9)
    assert b.update(0.9, 0.0, 1.5) == 0.0  # a 0.6 s gap in the stream restarts the wait
    b.reset()
    assert b.update(0.6, 0.0, 1.0) == 0.0


def test_adapter_and_safety_carry_two_gripper_channels():
    spec = QuantaX1ProDriver().spec
    adapter = RobotAdapter(spec, ["front"], Calibration(gripper_raw_range=(0.0, 1.526)))
    hello = adapter.hello("q", jpeg=False)
    assert hello.field_dims == {"gripper": 2} and hello.dim("gripper") == 2
    adapter.configure(
        ServerHello(
            model="m",
            requires=Requirements(images={}, state=["joint_pos", "gripper"]),
            provides=Provides(space="joint_pos", fields=["joint_pos", "gripper"], horizon=2, control_hz=20),
        )
    )
    from vla_maas_robot.driver import RobotState

    obs = adapter.build_obs(
        RobotState(0.0, np.zeros(12), gripper=np.array([0.0, 1.526])), {}, seq=1, instruction="", episode_id="e"
    )
    np.testing.assert_allclose(obs["state"]["gripper"], [0.0, 1.0])
    cmds = adapter.to_commands(
        {"space": "joint_pos", "actions": {"joint_pos": np.zeros((2, 12)), "gripper": np.array([[1.0, 0.5], [0.0, 2.0]])}}
    )
    np.testing.assert_allclose(cmds[0].gripper, [1.526, 0.763])
    safe = SafetyFilter(spec, SafetyConfig(), 20).filter(cmds[1], RobotState(0.0, np.zeros(12)))
    np.testing.assert_allclose(safe.gripper, [0.0, 1.526])
    with pytest.raises(ValueError, match="expected \\(2, 2\\)"):
        adapter.to_commands({"space": "joint_pos", "actions": {"joint_pos": np.zeros((2, 12)), "gripper": np.zeros((2, 1))}})


def test_profile_builds_the_driver_and_cameras():
    cfg = load_robot_config(ROBOTS / "quanta_x1_pro.yaml")
    drv = make_driver(cfg.driver)
    assert isinstance(drv, QuantaX1ProDriver) and drv.motion_enabled is False and drv.binary is not None
    assert set(cfg.cameras) == {"front", "wrist_left", "wrist_right"}
    assert {c["kind"] for c in cfg.cameras.values()} == {"quanta"}


# -- the mock kind: the same driver over a simulated robot, no fakes to install ---------


def _mock(tmp_path, **kw):
    return QuantaX1ProMockDriver(state_dir=str(tmp_path), **kw)


def test_mock_kind_is_the_real_driver_with_the_real_spec():
    drv = make_driver({"kind": "quanta_x1_pro_mock"})
    assert isinstance(drv, QuantaX1ProMockDriver) and isinstance(drv, QuantaX1ProDriver)
    real = QuantaX1ProDriver().spec
    assert drv.spec.dof == real.dof == 12 and drv.spec.embodiment == real.embodiment
    assert drv.spec.gripper_range == real.gripper_range and drv.spec.gripper_channels == 2
    np.testing.assert_allclose(drv.spec.joint_limits, real.joint_limits)
    with pytest.raises(ValueError, match="vendor container"):
        make_driver({"kind": "quanta_x1_pro_mock", "native_home": True})
    with pytest.raises(ValueError, match="start_joints"):
        QuantaX1ProMockDriver(start_joints=[0.1] * 12)  # arm joint 3 tops out at 0 rad; +0.1 is outside


def test_mock_reads_the_simulated_robot_and_stays_read_only_by_default(tmp_path):
    drv = _mock(tmp_path)
    drv.connect()
    try:
        state = drv.read_state()
        np.testing.assert_allclose(state.joint_pos[:6], [0.1, 0.2, -0.3, 0.0, 0.1, 0.0])  # names arrive reversed
        np.testing.assert_allclose(state.joint_pos[6:], [-0.1, 0.2, -0.3, 0.0, -0.1, 0.0])
        np.testing.assert_allclose(DEFAULT_START, state.joint_pos)
        np.testing.assert_allclose(state.gripper, [0.763, 0.763])  # half open
        assert drv.session is None  # no SDK ownership, like the real read-only mode
        with pytest.raises(RuntimeError, match="read-only"):
            drv.command(Command("joint_pos", state.joint_pos, np.zeros(2)))
        with pytest.raises(RuntimeError, match="read-only"):
            drv.home()
    finally:
        drv.close()


def test_conformance_mock(tmp_path):
    results = check_driver(_mock(tmp_path), reads=3)
    assert all(r.ok for r in results), [r for r in results if not r.ok]


def test_mock_commands_move_the_simulation_and_the_feedback_tracks_them(tmp_path):
    drv = _mock(tmp_path, motion_enabled=True, gripper_binary=True, command_hz=400, interp_max_s=0.05)
    drv.connect()
    try:
        start = drv.read_state().joint_pos
        goal = start + 0.04
        drv.command(Command("joint_pos", goal, np.array([0.2, 1.5])))  # left asks closed, right asks open
        grip_goal = np.array([0.0, 1.526])

        def settled() -> bool:
            state = drv.read_state()
            return np.allclose(state.joint_pos, goal, atol=1e-3) and np.allclose(state.gripper, grip_goal, atol=1e-3)

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not settled():
            time.sleep(0.01)
        state = drv.read_state()
        np.testing.assert_allclose(state.joint_pos, goal, atol=1e-3)  # the plant tracked the writes
        np.testing.assert_allclose(state.gripper, [0.0, 1.526], atol=1e-3)
        assert np.all(np.abs(state.joint_vel) <= drv.spec.max_joint_vel + 1e-9)  # bounded speed, then at rest
        calls = {(s, m) for s, m, _ in drv.sdk.calls}
        assert calls >= {("LeftArmController", "SetJointPositions"), ("RightArmController", "SetJointPositions"),
                         ("LeftGripperController", "SetPosition"), ("RightGripperController", "SetPosition")}
        assert drv.session.closed_with is None
        session = drv.session  # the parent's close() clears the attribute
    finally:
        drv.close()
    assert session.closed_with is True  # keep_enabled_on_exit, to the fake keeper


def test_mock_home_interpolates_to_home_joints(tmp_path):
    drv = _mock(tmp_path, motion_enabled=True, home_duration_s=1.0)
    drv.connect()
    try:
        assert np.abs(drv.read_state().joint_pos).max() > 0.1  # starts offset from the zero
        drv.home()
        np.testing.assert_allclose(drv.read_state().joint_pos, np.zeros(12), atol=0.02)
        np.testing.assert_allclose(drv.read_state().gripper, [1.526, 1.526], atol=1e-3)  # home opens the grippers
    finally:
        drv.close()


def test_profile_builds_the_mock_driver():
    cfg = load_robot_config(ROBOTS / "quanta_x1_pro_mock.yaml")
    drv = make_driver(cfg.driver)
    assert isinstance(drv, QuantaX1ProMockDriver) and drv.motion_enabled is True and drv.binary is not None
    assert set(cfg.cameras) == {"front", "wrist_left", "wrist_right"}


def test_docker_command_passes_arguments_after_the_script():
    cmd = docker_python("box", "/setup.bash", "print(1)", "--execute")
    assert cmd[:4] == ["docker", "exec", "-i", "box"] and cmd[-2:] == ["print(1)", "--execute"]


def test_camera_skips_stale_and_repeated_frames(monkeypatch):
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(np.full((360, 640, 3), (10, 20, 30), np.uint8)).save(buf, format="JPEG")

    def msg(stamp):
        sec = int(stamp)
        return types.SimpleNamespace(
            header=types.SimpleNamespace(stamp=types.SimpleNamespace(sec=sec, nanosec=int((stamp - sec) * 1e9))),
            data=buf.getvalue(),
        )

    now = time.time()
    frames = [msg(now - 5.0), msg(now), msg(now)]  # old, fresh, repeat

    class Call:
        def __iter__(self):
            return iter(frames)

        def cancel(self):
            pass

    class SDKStub:
        def __init__(self, *a, **k):
            pass

        def stream(self, *a):
            return Call()

        def close(self):
            pass

    monkeypatch.setattr(qcam, "SDK", SDKStub)
    cam = qcam.QuantaCamera("left_wrist")
    cam.open()
    image = cam.grab()
    assert image.shape == (360, 640, 3) and abs(int(image[0, 0, 2]) - 30) < 8  # RGB order
    assert cam._previous == pytest.approx(now, abs=1e-6)

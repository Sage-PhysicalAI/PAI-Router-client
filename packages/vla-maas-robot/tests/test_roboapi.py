# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""The roboapi driver bridge against fake adapters: no roboapi package, no hardware.

The fakes follow roboapi's adapter contract as read from its 0.4.5 source
(``roboapi/hardware/registry.py``, ``base.py``, the franka/robotiq/camera
plugins): plugins resolved by ``component_plugin(kind, name)`` with built-ins
(``franka``/``ur`` arms, ``modbus``/``urcap`` grippers, ``v4l2`` camera)
merged with entry-point packages; options carrying ``selectors`` matched
against the config's own fields; Arm with ``connect(calibration=)`` /
``get_joints`` / ``get_eef_pose`` (wxyz) / ``servo_pose``; Gripper with a
normalized ratio; Camera with ``read() -> (image, age_s)``. The driver's
plugin lookup is patched to hand back fake plugins.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass

import numpy as np
import pytest
from vla_maas_robot.driver import Command
from vla_maas_robot.drivers import roboapi as robo
from vla_maas_robot.drivers.roboapi import RoboApiCamera, RoboApiDriver
from vla_maas_robot.plugins import resolve
from vla_maas_robot.testing import assert_ok, check_camera, check_driver

DOF = 7


# -- fake adapters -----------------------------------------------------------------
@dataclass
class FakeArmConfig:
    type: str = "fakearm"
    address: str = ""

    def validate(self) -> None:
        if self.address == "bad":
            raise ValueError("the arm config is bad")


class FakeArm:
    def __init__(self, config, tool=None) -> None:
        self.config, self.tool = config, tool
        self.connected = False
        self._pose = [0.10, 0.20, 0.30, 0.0, 1.0, 0.0, 0.0]  # 180° about y, wxyz
        self._joints = np.zeros(DOF)
        self.servoed: list = []
        self.holds = 0

    live, last_error = True, None

    def connect(self, *, calibration: bool = False) -> None:
        self.calibration = calibration
        self.connected = True

    def get_joints(self):
        return self._joints

    def get_eef_pose(self):
        return self._pose

    def servo_pose(self, pose7, twist=None, *, position_only=False) -> None:
        self.servoed.append((list(pose7), None if twist is None else list(twist), position_only))
        if len(self.servoed) >= 5:  # streaming dynamics: the arm converges after a few streamed targets
            self._pose = list(pose7)

    def hold(self) -> None:
        self.holds += 1

    def disconnect(self) -> None:
        self.connected = False


class FakeGripper:
    def __init__(self, config) -> None:
        self.config = config
        self.connected = False
        self.ratio = 1.0
        self.set_points: list[float] = []

    live, last_error = True, None

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def get_ratio(self) -> float:
        return self.ratio

    def set_ratio(self, ratio: float) -> None:
        self.set_points.append(ratio)
        self.ratio = ratio


class FakeCameraDevice:
    def __init__(self, config) -> None:
        self.config = config
        self.connected = False
        self.n = 0

    live, last_error = True, None

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def read(self):
        self.n += 1
        return (np.full((4, 8, 3), min(self.n * 10, 255), dtype=np.uint8), 0.01)


@dataclass(frozen=True)
class Option:
    label: str
    config_type: type
    selectors: dict | None = None


class FakePlugin:
    def __init__(self, options, made) -> None:
        self.options = tuple(options)
        self.made = made
        self.created: list = []

    def create(self, config, tool=None):
        self.created.append((config, tool))
        return self.made(config, tool)


@pytest.fixture
def adapters(monkeypatch):
    """One fake plugin per kind, by adapter name."""
    arm = FakePlugin([Option("Fake arm", FakeArmConfig)], made=lambda config, tool: FakeArm(config, tool))
    gripper = FakePlugin([Option("Fake gripper", _grip_config())], made=lambda config, tool: FakeGripper(config))
    camera = FakePlugin([Option("Fake camera", _cam_config())], made=lambda config, tool: FakeCameraDevice(config))
    by_kind = {"arm": {"fakearm": arm}, "gripper": {"fakegrip": gripper}, "camera": {"fakecam": camera}}

    def component_plugin(kind, name):
        try:
            return by_kind[kind][name]
        except KeyError:
            raise robo.PluginError(f"Unknown {kind}.type {name!r}. Available: {', '.join(by_kind[kind])}") from None

    monkeypatch.setattr(robo, "_plugin", component_plugin)
    return {"arm": arm, "gripper": gripper, "camera": camera, "component_plugin": component_plugin}


def _grip_config():
    @dataclass
    class GripperConfig:
        type: str = "fakegrip"
        address: str = ""

    return GripperConfig


def _cam_config():
    @dataclass
    class CameraConfig:
        type: str = "fakecam"
        address: str = ""

    return CameraConfig


def _driver(**overrides) -> RoboApiDriver:
    cfg = dict(arm="fakearm", gripper="fakegrip", dof=DOF, embodiment="fr3")
    cfg.update(overrides)
    return RoboApiDriver(**cfg)


# -- conformance ---------------------------------------------------------------------
def test_driver_and_camera_pass_conformance(adapters):
    driver = _driver()
    driver.connect()
    assert_ok(check_driver(driver))
    camera = RoboApiCamera("fakecam")
    assert_ok(check_camera(camera, frames=3))


def test_the_kind_resolves_without_the_roboapi_package():
    assert resolve("drivers", "roboapi") is RoboApiDriver
    assert resolve("cameras", "roboapi") is RoboApiCamera


def test_plugins_resolve_through_roboapi_registry(monkeypatch):
    """The built-ins (franka, modbus, v4l2) live in roboapi's registry, not entry points."""
    arm = FakePlugin([Option("Fake arm", FakeArmConfig)], made=lambda config, tool: FakeArm(config, tool))

    def component_plugin(kind, name):
        assert (kind, name) == ("arm", "franka")
        return arm

    registry = types.ModuleType("roboapi.hardware.registry")
    registry.component_plugin = component_plugin
    hardware, pkg = types.ModuleType("roboapi.hardware"), types.ModuleType("roboapi")
    hardware.registry = registry
    pkg.hardware = hardware
    for name, mod in (("roboapi", pkg), ("roboapi.hardware", hardware), ("roboapi.hardware.registry", registry)):
        monkeypatch.setitem(sys.modules, name, mod)
    driver = RoboApiDriver(arm="franka", dof=DOF)  # the real _plugin imports the fake roboapi above
    driver.connect()
    assert isinstance(driver.arm, FakeArm) and driver.arm.config.type == "franka"


def test_a_missing_roboapi_package_is_a_named_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "roboapi", None)  # import roboapi -> ImportError
    with pytest.raises(robo.PluginError, match="roboapi package is not installed"):
        robo._plugin("arm", "franka")


# -- poses, commands and the gripper -------------------------------------------------
def test_poses_convert_between_wxyz_and_xyzw(adapters):
    driver = _driver()
    driver.connect()
    state = driver.read_state()
    # the arm's [x, y, z, qw=0, qx=1, qy=0, qz=0] is our [x, y, z, qx, qy, qz, qw]
    np.testing.assert_allclose(state.eef_pose, [0.10, 0.20, 0.30, 1.0, 0.0, 0.0, 0.0])
    assert state.gripper == 1.0 and state.joint_pos.shape == (DOF,)
    target = [0.11, 0.21, 0.31, 0.0, 0.0, 0.0, 1.0]  # xyzw
    driver.command(Command(mode="eef_pose", target=target, gripper=0.25))
    pose7, twist, position_only = driver.arm.servoed[-1]
    assert pose7 == [0.11, 0.21, 0.31, 1.0, 0.0, 0.0, 0.0]  # wxyz out
    assert driver.gripper.set_points == [0.25]
    with pytest.raises(ValueError, match="eef_pose"):
        driver.command(Command(mode="joint_pos", target=np.zeros(DOF)))


def test_spec_is_eef_pose_only(adapters):
    with_grip = _driver()
    assert with_grip.spec.modes == ("eef_pose",) and with_grip.spec.has_gripper
    assert with_grip.spec.gripper_range == (0.0, 1.0) and with_grip.spec.dof == DOF
    bare = RoboApiDriver(arm="fakearm", dof=6, joint_limits=[[-2.0, 2.0]] * 6)
    assert not bare.spec.has_gripper and bare.spec.embodiment == "fakearm"


def test_hold_prefers_the_adapters_own_and_home_servos_the_configured_pose(adapters):
    driver = _driver(home_pose=[0.4, 0.0, 0.35, 0.0, 0.0, 0.0, 1.0], home_gripper=1.0, home_speed_m=1.0, home_rot_speed=3.0)  # fast pace: the mechanism, not the pace, is under test
    driver.connect()
    driver.hold()
    assert driver.arm.holds == 1 and not driver.arm.servoed
    driver.home()
    # homing streams the target with an error-directed twist (a single zero-twist
    # servo_pose is a nudge in roboapi's leashed IK), converges, then holds with
    # a zero twist so the adapter's feedback settles instead of exiting mid-pull
    assert len(driver.arm.servoed) >= 5
    assert any(twist is not None and max(abs(v) for v in twist[:3]) > 0 for _, twist, _ in driver.arm.servoed)
    final_pose, final_twist, _ = driver.arm.servoed[-1]
    np.testing.assert_allclose(final_pose, [0.4, 0.0, 0.35, 1.0, 0.0, 0.0, 0.0])
    assert final_twist is not None and not any(final_twist)  # the settle hold
    np.testing.assert_allclose(driver.arm.get_eef_pose(), [0.4, 0.0, 0.35, 1.0, 0.0, 0.0, 0.0])
    assert driver.gripper.set_points == [1.0]
    with pytest.raises(NotImplementedError):
        _driver().home()
    delattr(FakeArm, "hold")  # an adapter without hold(): the measured pose is servod back
    try:
        driver.hold()
        assert driver.arm.servoed[-1][0] == driver.arm.get_eef_pose()
    finally:
        FakeArm.hold = lambda self: setattr(self, "holds", self.holds + 1)


def test_close_disconnects_gripper_first(adapters):
    driver = _driver()
    driver.connect()
    driver.close()
    assert not driver.gripper.connected and not driver.arm.connected


# -- adapter selection and config ------------------------------------------------------
def test_config_fields_select_the_option(adapters):
    @dataclass
    class SecondConfig:
        type: str = "other"
        robot_model: str = "b"
        address: str = ""

    dual = FakePlugin(
        [
            Option("Model A", FakeArmConfig, {"robot_model": "a"}),
            Option("Model B", SecondConfig, {"robot_model": "b"}),
        ],
        made=lambda config, tool: FakeArm(config, tool),
    )
    original = robo._plugin

    def component_plugin(kind, name):
        return dual if name == "dual" else original(kind, name)

    robo._plugin = component_plugin
    try:
        driver = RoboApiDriver(arm="dual", arm_config={"robot_model": "b"}, dof=DOF)
        driver.connect()
        assert isinstance(driver.arm.config, SecondConfig) and driver.arm.config.robot_model == "b"
        with pytest.raises(robo.PluginError, match="does not select one option"):
            RoboApiDriver(arm="dual", arm_config={"robot_model": "c"}, dof=DOF).connect()
        ambiguous = RoboApiDriver(arm="dual", dof=DOF)  # no robot_model: both options match
        with pytest.raises(robo.PluginError, match="robot_model must be"):
            ambiguous.connect()
    finally:
        robo._plugin = original
    driver2 = RoboApiDriver(arm="fakearm", arm_config={"address": "10.0.0.5"}, dof=DOF)
    driver2.connect()
    assert driver2.arm.config.address == "10.0.0.5" and driver2.arm.config.type == "fakearm" and driver2.arm.tool is None


def test_config_validate_runs_and_bad_fields_are_named(adapters):
    with pytest.raises(robo.PluginError, match="rejects the config"):
        RoboApiDriver(arm="fakearm", arm_config={"no_such_field": 1}, dof=DOF).connect()
    with pytest.raises(robo.PluginError, match="rejects the config: .*bad"):
        RoboApiDriver(arm="fakearm", arm_config={"address": "bad"}, dof=DOF).connect()
    with pytest.raises(robo.PluginError, match="Unknown arm.type"):
        RoboApiDriver(arm="missing", dof=DOF).connect()


def test_a_zero_quaternion_from_the_arm_is_refused(adapters):
    driver = _driver()
    driver.connect()
    driver.arm._pose = [0.1, 0.2, 0.3, 0.0, 0.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="zero quaternion"):
        driver.read_state()


def test_the_tool_load_reaches_the_arm_but_not_the_config(monkeypatch, adapters):
    """Torque-controlled arms (Franka) refuse control without the assembly load."""
    monkeypatch.setattr(robo, "_tool_load", lambda spec: ("load", spec))
    driver = RoboApiDriver(arm="fakearm", arm_config={"tool_load": {"mass_kg": 1.5}}, dof=DOF)
    driver.connect()
    config, tool = adapters["arm"].created[0]
    assert tool == ("load", {"mass_kg": 1.5}) and not hasattr(config, "tool_load")


def test_camera_wraps_the_device(adapters):
    camera = RoboApiCamera("fakecam", config={"address": "/dev/video0"})
    camera.open()
    frame = camera.grab()
    assert frame.dtype == np.uint8 and frame.shape == (4, 8, 3)
    device = camera.cam
    assert device.config.address == "/dev/video0" and device.connected
    camera.release()
    assert not device.connected

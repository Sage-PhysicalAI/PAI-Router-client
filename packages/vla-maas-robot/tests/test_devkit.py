# SPDX-License-Identifier: MIT
"""The developer interface: plugins, Function* wrappers, sensors, Robot, conformance checks, scaffold."""

import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from vla_maas_protocol import Provides, Requirements, ServerHello
from vla_maas_robot import (
    Command,
    FunctionCamera,
    FunctionDriver,
    FunctionSensor,
    Robot,
    RobotDriver,
    RobotState,
    make_spec,
    plugins,
    register_driver,
)
from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.cameras import MockCamera, make_camera
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import make_driver
from vla_maas_robot.drivers.mock import MockDriver
from vla_maas_robot.sensors import MockSensor, make_sensor
from vla_maas_robot.testing import MockGateway, assert_ok, check_camera, check_driver, check_sensor


@pytest.fixture(autouse=True)
def _clean_registry():
    saved = {g: dict(v) for g, v in plugins._REGISTERED.items()}
    yield
    plugins._REGISTERED.update(saved)
    for g in plugins.GROUPS:
        for k in set(plugins._REGISTERED[g]) - set(saved[g]):
            del plugins._REGISTERED[g][k]


class ExternalArm(MockDriver):
    """Stands in for a driver that lives in someone else's package."""


def test_kinds_resolve_from_registration_import_path_and_entry_points(monkeypatch):
    path = f"{__name__}:ExternalArm"
    assert isinstance(make_driver({"kind": path, "dof": 4}), ExternalArm)
    register_driver("external", ExternalArm)
    assert isinstance(make_driver({"kind": "external"}), ExternalArm)
    assert plugins.available("drivers")["external"] == "registered"

    class EP:
        name, value, dist = "via_ep", path, None

        def load(self):
            return ExternalArm

    monkeypatch.setattr(plugins, "_entry_points", lambda group: {"via_ep": EP()} if group == "drivers" else {})
    assert isinstance(make_driver({"kind": "via_ep"}), ExternalArm)
    assert "via_ep" in plugins.available("drivers")
    with pytest.raises(ValueError, match="unknown driver"):
        make_driver({"kind": "nope"})
    with pytest.raises(ValueError, match="cannot load"):
        make_driver({"kind": "no.such.module:Arm"})
    with pytest.raises(ValueError, match="not a RobotDriver"):
        make_driver({"kind": "builtins:dict"})
    with pytest.raises(ValueError, match="plain name"):
        register_driver("a:b", ExternalArm)


def _function_driver():
    q = {"pos": np.zeros(3), "grip": 0.5}
    spec = make_spec("fn_arm", 3, [[-1, 1]] * 3, 1.0, has_eef_pose=False, gripper_range=[0, 1])
    return FunctionDriver(
        spec,
        read_state=lambda: RobotState(t=time.monotonic(), joint_pos=q["pos"].copy(), gripper=q["grip"]),
        command=lambda cmd: q.update(pos=np.asarray(cmd.target, float)),
    ), q


def test_function_wrappers_pass_the_conformance_checks():
    driver, q = _function_driver()
    assert_ok(check_driver(driver, command=True))
    driver.command(Command(mode="joint_pos", target=np.array([0.1, 0.2, 0.3])))
    assert q["pos"].tolist() == [0.1, 0.2, 0.3]
    driver.hold()  # default hold re-commands the current pose
    assert q["pos"].tolist() == [0.1, 0.2, 0.3]

    frame = np.zeros((4, 6, 3), np.uint8)
    assert_ok(check_camera(FunctionCamera(lambda: (time.sleep(0.002), frame)[1])))
    sensor = FunctionSensor(lambda: {"force": np.ones(3)}, channels={"force": (3,)}, rate_hz=500)
    assert_ok(check_sensor(sensor))


def test_builtin_mocks_pass_and_broken_classes_are_reported():
    assert_ok(check_driver(MockDriver(), command=True))
    assert_ok(check_camera(MockCamera(fps=200)))
    assert_ok(check_sensor(MockSensor(channels={"force": [3], "torque": [3]}, rate_hz=500)))

    class Broken(MockDriver):
        def read_state(self):
            s = super().read_state()
            s.joint_pos = s.joint_pos[:2]  # wrong width
            s.eef_pose = np.zeros(7)  # zero quaternion
            return s

    failed = {r.check for r in check_driver(Broken()) if not r.ok}
    assert "state.joint_pos has shape [dof] and is finite" in failed
    assert "state.eef_pose quaternion is unit length" in failed

    bgr = FunctionCamera(lambda: (time.sleep(0.002), np.zeros((4, 4), np.float32))[1])
    failed = {r.check for r in check_camera(bgr) if not r.ok}
    assert {"frame is uint8", "frame has shape [H, W, 3] (RGB)"} <= failed

    wrong = FunctionSensor(lambda: {"force": np.ones(2), "extra": np.ones(1)}, channels={"force": (3,)}, rate_hz=500)
    failed = {r.check for r in check_sensor(wrong) if not r.ok}
    assert "channel 'force' has the declared shape" in failed
    assert "read() returns exactly the declared channels" in failed


def test_sensors_in_robot_files_and_observations(tmp_path):
    robot_file = tmp_path / "r.yaml"
    robot_file.write_text(
        "robot_id: r1\ngateway: {url: ws://x, model: m}\ndriver: {kind: mock}\n"
        "cameras: {front: {kind: mock}}\n"
        "sensors: {wrist_ft: {kind: mock, channels: {force: [3]}}, tactile_l: {kind: mock}}\n"
    )
    cfg = load_robot_config(robot_file)
    assert set(cfg.sensors) == {"wrist_ft", "tactile_l"}
    assert isinstance(make_sensor(cfg.sensors["wrist_ft"]), MockSensor)
    robot_file.write_text("robot_id: r1\ndriver: {kind: mock}\nsensors: {Bad-Name: {kind: mock}}\n")
    with pytest.raises(ValueError, match="sensor names"):
        load_robot_config(robot_file)

    driver = MockDriver()
    adapter = RobotAdapter(driver.spec, ["front"])
    frames = {"front": (0.0, np.zeros((8, 8, 3), np.uint8))}
    reading = {"wrist_ft": (0.0, {"force": np.ones(3)})}
    plain = ServerHello("m", Requirements(images={"front": [8, 8]}, state=["joint_pos"]), Provides())
    adapter.configure(plain)
    obs = adapter.build_obs(driver.read_state(), frames, seq=1, instruction="", episode_id="e", sensors=reading)
    assert "sensors" not in obs  # a model that does not ask for sensors gets none

    wants = ServerHello("m", Requirements(images={"front": [8, 8]}, state=["joint_pos"]), Provides())
    wants.requires.sensors = {"wrist_ft": ["force"]}
    adapter.configure(wants)
    obs = adapter.build_obs(driver.read_state(), frames, seq=1, instruction="", episode_id="e", sensors=reading)
    assert obs["sensors"]["wrist_ft"]["force"].tolist() == [1.0, 1.0, 1.0]
    with pytest.raises(ValueError, match="needs sensor"):
        adapter.build_obs(driver.read_state(), frames, seq=1, instruction="", episode_id="e", sensors={})


def test_robot_runs_end_to_end_against_the_mock_gateway():
    with MockGateway(images={"front": [32, 32]}, horizon=5, control_hz=100.0, api_key="k") as gw:
        robot = Robot(
            "arm-01",
            driver=MockDriver(dof=6),
            cameras={"front": {"kind": "mock", "width": 40, "height": 30, "fps": 200}, "wrist": MockCamera(fps=200)},
            sensors={"wrist_ft": {"kind": "mock", "channels": {"force": [3]}, "rate_hz": 200}},
            gateway=gw.url,
            model="mock",
            api_key="k",
        )
        with robot:
            snap = robot.snapshot()
            assert set(snap["images"]) == {"front", "wrist"} and set(snap["sensors"]) == {"wrist_ft"}
            server = robot.connect()
            assert server.requires.images == {"front": [32, 32]}
            robot.cameras["wrist"].read = lambda: pytest.fail("read an unused camera")
            summary = robot.run_episode("wave", max_steps=20)
        assert summary["mode"] == "dry_run" and summary["stopped"] is None
        assert summary["inferences"] >= 1 and summary["ticks"] == 20
        hello, obs = gw.received[0], gw.received[1]
        assert hello["type"] == "robot_hello" and hello["images"] == ["front", "wrist"]
        assert obs["images"]["front"].shape == (32, 32, 3) and "wrist" not in obs["images"]

        bad_key = Robot("arm-02", driver=MockDriver(), gateway=gw.url, model="mock", api_key="wrong")
        with bad_key, pytest.raises(Exception):
            bad_key.connect()

    with MockGateway(images={"top": [32, 32]}) as gw:
        robot = Robot("arm-03", driver=MockDriver(), cameras={"front": MockCamera(fps=200)}, gateway=gw.url, model="m")
        with robot, pytest.raises(Exception, match="model needs camera 'top'"):
            robot.connect()


def test_robot_from_config_matches_robotctl_files():
    robot = Robot.from_config(Path(__file__).parents[1] / "robots" / "mock.yaml")
    assert isinstance(robot.driver, RobotDriver) and set(robot.cameras) == {"front", "wrist"}
    assert robot.gateway.model and robot.safety_cfg.start_mode == "dry_run"


def test_robotctl_plugins_selftest_and_scaffold(tmp_path, capsys):
    from vla_maas_robot import robotctl

    assert robotctl.main(["plugins"]) == 0
    out = capsys.readouterr().out
    assert "drivers:" in out and "sensors:" in out and "realsense" in out

    robot_file = tmp_path / "r.yaml"
    robot_file.write_text(
        "robot_id: r1\ngateway: {url: ws://x, model: m}\ndriver: {kind: mock}\n"
        "cameras: {front: {kind: mock, fps: 200}}\nsensors: {ft: {kind: mock, rate_hz: 500}}\n"
    )
    assert robotctl.main(["selftest", "--robot", str(robot_file)]) == 0
    assert "all checks passed" in capsys.readouterr().out

    out_dir = tmp_path / "maas-myarm"
    assert robotctl.main(["scaffold", "--name", "myarm", "--out", str(out_dir), "--dof", "7"]) == 0
    assert (out_dir / "pyproject.toml").exists() and (out_dir / "maas_myarm" / "driver.py").exists()
    with pytest.raises(FileExistsError):
        robotctl.main(["scaffold", "--name", "myarm", "--out", str(out_dir)])

    # the generated stubs pass the generated conformance tests (entry-point test needs an install)
    env = {"PYTHONPATH": str(out_dir), "PATH": "/usr/bin:/bin"}
    # A portable Python may need this path to load its own shared library.
    if "LD_LIBRARY_PATH" in os.environ:
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests", "-k", "not entry_point"],
        cwd=out_dir, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    cfg = load_robot_config(out_dir / "robots" / "myarm.yaml")
    assert cfg.driver["kind"] == "myarm" and len(cfg.driver["home_joints"]) == 7


def test_custom_camera_roles_and_sensors_reach_a_gateway_that_asks_for_them():
    with MockGateway(images={"front": [16, 16], "belly": [24, 24]}, sensors={"wrist_ft": ["force"]}, horizon=4,
                     control_hz=100.0) as gw:
        robot = Robot(
            "arm-01",
            driver=MockDriver(),
            cameras={"front": MockCamera(fps=200), "belly": MockCamera(fps=200), "side_2": MockCamera(fps=200)},
            sensors={
                "wrist_ft": {"kind": "mock", "channels": {"force": [3], "torque": [3]}, "rate_hz": 200},
                "imu": {"kind": "mock", "channels": {"acc": [3]}, "rate_hz": 200},
            },
            gateway=gw.url,
            model="mock",
        )
        with robot:
            robot.connect()
            summary = robot.run_episode("go", max_steps=10)
        assert summary["stopped"] is None, summary
        hello, obs = gw.received[0], gw.received[1]
        # Advertise all cameras. Only requested images and channels are sent.
        assert hello["images"] == ["front", "belly", "side_2"]
        assert hello["sensors"] == {"wrist_ft": {"force": [3], "torque": [3]}}
        assert set(obs["images"]) == {"front", "belly"} and obs["images"]["belly"].shape == (24, 24, 3)
        assert set(obs["sensors"]) == {"wrist_ft"} and set(obs["sensors"]["wrist_ft"]) == {"force"}

    with MockGateway(images={"front": [16, 16]}) as gw:  # a model that reads no custom role or sensor
        robot = Robot("arm-02", driver=MockDriver(), cameras={"front": MockCamera(fps=200), "belly": MockCamera(fps=200)},
                      sensors={"imu": {"kind": "mock", "rate_hz": 200}}, gateway=gw.url, model="mock")
        with robot:
            robot.connect()
            robot.run_episode("go", max_steps=3)
        hello = gw.received[0]
        assert hello["images"] == ["front", "belly"] and "sensors" not in hello
        assert set(gw.received[1]["images"]) == {"front"}
        assert "sensors" not in gw.received[1]


def test_custom_roles_in_robot_files(tmp_path):
    f = tmp_path / "r.yaml"
    f.write_text("robot_id: r\ndriver: {kind: mock}\ncameras: {belly: {kind: mock}, front: {kind: mock}}\n")
    assert set(load_robot_config(f).cameras) == {"belly", "front"}
    f.write_text("robot_id: r\ndriver: {kind: mock}\ncameras: {Belly-Cam: {kind: mock}}\n")
    with pytest.raises(ValueError, match="custom names"):
        load_robot_config(f)

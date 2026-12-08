# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
import json
from pathlib import Path

import numpy as np
import pytest
from vla_maas_protocol import (
    Provides,
    Requirements,
    RobotHello,
    ServerHello,
    compatibility_problems,
    decode_image,
    encode_jpeg,
    obs_problems,
    packb,
    unpackb,
)
from vla_maas_protocol import geometry as geo
from vla_maas_protocol.version import server_accepts

SCHEMA = json.loads((Path(__file__).parents[1] / "spec" / "schema.json").read_text())


def _server() -> ServerHello:
    return ServerHello(
        model="m",
        requires=Requirements(images={"front": [224, 224], "wrist": [224, 224]}, state=["joint_pos", "gripper"]),
        provides=Provides(space="joint_pos", fields=["joint_pos", "gripper"], horizon=10, control_hz=30.0),
    )


def _robot(**kw) -> RobotHello:
    base = dict(
        robot_id="r1",
        embodiment="piper",
        dof=6,
        images=["front", "wrist"],
        state=["joint_pos", "eef_pose", "gripper"],
        action_spaces=["joint_pos"],
    )
    return RobotHello(**{**base, **kw})


def test_codec_round_trip_and_openpi_markers():
    msg = {"type": "obs", "state": {"joint_pos": np.arange(6, dtype=np.float32)}, "n": np.int64(3), "s": "x"}
    out = unpackb(packb(msg))
    np.testing.assert_array_equal(out["state"]["joint_pos"], msg["state"]["joint_pos"])
    assert out["state"]["joint_pos"].dtype == np.float32
    assert out["n"] == 3 and out["s"] == "x"
    # openpi-client decodes our arrays and we decode theirs.
    openpi = pytest.importorskip("openpi_client.msgpack_numpy")
    np.testing.assert_array_equal(openpi.unpackb(packb(msg))["state"]["joint_pos"], np.arange(6))
    np.testing.assert_array_equal(unpackb(openpi.packb({"a": np.ones(3)}))["a"], np.ones(3))


def test_codec_rejects_object_arrays():
    with pytest.raises(ValueError):
        packb({"a": np.array([object()])})


def test_handshake_round_trip_matches_schema():
    server, robot = _server(), _robot()
    assert ServerHello.from_wire(unpackb(packb(server.to_wire()))) == server
    assert RobotHello.from_wire(unpackb(packb(robot.to_wire()))) == robot
    for name, msg in (("server_hello", server.to_wire()), ("robot_hello", robot.to_wire())):
        assert set(SCHEMA["$defs"][name]["required"]) <= set(msg)
        assert set(msg) <= set(SCHEMA["$defs"][name]["properties"])


def test_episode_result_accepts_task_metadata():
    episode = next(
        branch for branch in SCHEMA["$defs"]["control"]["oneOf"]
        if branch["properties"]["type"]["const"] == "episode_result"
    )
    assert {"task_id", "subtask_id"} <= set(episode["properties"])


def test_compatibility_problems():
    assert compatibility_problems(_server(), _robot()) == []
    problems = compatibility_problems(_server(), _robot(images=["front"], action_spaces=["eef_pose"]))
    assert any("wrist" in p for p in problems)
    assert any("outputs 'joint_pos'" in p for p in problems)
    assert compatibility_problems(_server(), _robot(protocol="maas-robot/9"))
    assert compatibility_problems(_server(), _robot(images=["front", "wrist", "Belly-Cam"]))
    # A custom role is a valid camera; it is simply unused by a model that does not map it.
    assert compatibility_problems(_server(), _robot(images=["front", "wrist", "belly"])) == []


def test_version_window():
    assert server_accepts("maas-robot/1")
    assert server_accepts("maas-robot/1", server_major=2)
    assert not server_accepts("maas-robot/1", server_major=3)
    assert not server_accepts("openpi/1")


def test_obs_problems():
    req = _server().requires
    obs = {"images": {"front": 0, "wrist": 0}, "state": {"joint_pos": np.zeros(6), "gripper": np.zeros(1)}}
    assert obs_problems(obs, req, dof=6) == []
    obs["state"]["joint_pos"] = np.zeros(7)
    del obs["images"]["wrist"]
    assert len(obs_problems(obs, req, dof=6)) == 2


def test_jpeg_round_trip():
    pytest.importorskip("PIL")
    image = np.full((32, 48, 3), 120, dtype=np.uint8)
    decoded = decode_image(unpackb(packb({"i": encode_jpeg(image)}))["i"])
    assert decoded.shape == image.shape
    assert np.abs(decoded.astype(int) - 120).max() <= 3


@pytest.mark.parametrize("rotation", ["quat", "axis_angle", "rpy"])
def test_rotation_round_trip(rotation):
    q = geo.quat_normalize(np.array([0.1, -0.3, 0.2, 0.9]))
    back = geo.quat_from(rotation, geo.quat_to(rotation, q))
    assert min(np.abs(back - q).max(), np.abs(back + q).max()) < 1e-9


def test_quat_rotate():
    q = geo.rpy_to_quat(np.array([0.0, 0.0, np.pi / 2]))
    np.testing.assert_allclose(geo.quat_rotate(q, np.array([1.0, 0, 0])), [0, 1, 0], atol=1e-12)


def test_bimanual_mobile_robot_declares_widths_and_base():
    """A two-arm mobile robot: 4 gripper channels, a planar base it can drive."""
    robot = _robot(
        embodiment="ebench_lift2",
        dof=12,
        images=["top", "wrist_left", "wrist_right"],
        state=["joint_pos", "gripper", "base_pose"],
        field_dims={"gripper": 4},
        action_fields=["gripper", "base_pose"],
    )
    assert robot.problems() == []
    assert (robot.dim("joint_pos"), robot.dim("gripper"), robot.dim("base_pose")) == (12, 4, 3)
    assert RobotHello.from_wire(unpackb(packb(robot.to_wire()))) == robot
    server = ServerHello(
        model="pi05_ebench",
        requires=Requirements(images={"top": [224, 224]}, state=["joint_pos", "gripper", "base_pose"]),
        provides=Provides(space="joint_pos", fields=["joint_pos", "gripper", "base_pose"], horizon=50),
    )
    assert compatibility_problems(server, robot) == []
    # A robot that does not drive a base cannot take a model that outputs one.
    fixed = _robot(dof=12, images=["top"], state=["joint_pos", "gripper", "base_pose"], field_dims={"gripper": 4})
    assert any("base_pose" in p for p in compatibility_problems(server, fixed))
    obs = {"images": {"top": 0}, "state": {"joint_pos": np.zeros(12), "gripper": np.zeros(1), "base_pose": np.zeros(3)}}
    assert any("gripper" in p for p in obs_problems(obs, server.requires, 12, robot.field_dims))
    obs["state"]["gripper"] = np.zeros(4)
    assert obs_problems(obs, server.requires, 12, robot.field_dims) == []


def test_field_dims_only_for_declarable_fields():
    assert _robot(field_dims={"joint_pos": 3}).problems()
    assert _robot(field_dims={"gripper": 0}).problems()
    assert _robot(action_fields=["wheels"]).problems()
    # Older robots omit both keys: one gripper channel, gripper as the only extra action field.
    legacy = {k: v for k, v in _robot().to_wire().items() if k not in ("field_dims", "action_fields")}
    robot = RobotHello.from_wire(legacy)
    assert robot.dim("gripper") == 1 and robot.action_fields == ["gripper"]


def test_bimanual_pose_requires_matching_neutral_frames():
    frames = {"left": "left_arm_neutral", "right": "right_arm_neutral"}
    server = ServerHello(
        model="wallx_quanta_x1_pro_eef",
        requires=Requirements(state=["bimanual_eef_pose", "gripper"], pose_frames=frames),
        provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"]),
    )
    robot = _robot(dof=12, state=["bimanual_eef_pose", "gripper"],
                   action_spaces=["bimanual_eef_pose"], field_dims={"gripper": 2}, pose_frames=frames)
    assert robot.dim("bimanual_eef_pose") == 14
    assert compatibility_problems(server, robot) == []
    assert ServerHello.from_wire(server.to_wire()) == server
    assert RobotHello.from_wire(robot.to_wire()) == robot
    wrong = _robot(dof=12, state=["bimanual_eef_pose", "gripper"],
                   action_spaces=["bimanual_eef_pose"], pose_frames={"left": "base", "right": "right_arm_neutral"})
    assert any("left pose frame" in p for p in compatibility_problems(server, wrong))
    assert robot.__class__(**{**robot.__dict__, "pose_frames": {}}).problems()
    no_frames = ServerHello(model=server.model,
                            requires=Requirements(state=["bimanual_eef_pose"]), provides=server.provides)
    assert any("model must declare" in p for p in compatibility_problems(no_frames, robot))
    pose = np.r_[np.zeros(3), [0, 0, 0, 1], np.zeros(3), [0, 0, 0, 1]]
    obs = {"images": {}, "state": {"bimanual_eef_pose": pose, "gripper": np.zeros(2)}}
    assert obs_problems(obs, server.requires, 12, robot.field_dims) == []
    obs["state"]["bimanual_eef_pose"] = pose[:-1]
    assert any("shape" in p for p in obs_problems(obs, server.requires, 12, robot.field_dims))


def test_bimanual_quaternion_validation_and_short_arc():
    pose = np.r_[np.zeros(3), [0, 0, 0, 1], np.zeros(3), [0, 0, 0, -1]]
    validated = geo.validate_bimanual_pose(pose)
    np.testing.assert_allclose(validated, pose)
    assert abs(np.linalg.norm(geo.quat_slerp([0, 0, 0, 1], [0, 0, 0, -1], 0.5)) - 1) < 1e-12
    pose[10:14] = 0
    with pytest.raises(ValueError, match="quaternion norm"):
        geo.validate_bimanual_pose(pose)


def _sensor_server() -> ServerHello:
    server = _server()
    server.requires.images["side_2"] = [96, 96]
    server.requires.sensors = {"wrist_ft": ["force"]}
    return server


def test_custom_camera_roles_and_sensors_handshake():
    robot = _robot(images=["front", "wrist", "side_2"], sensors={"wrist_ft": {"force": [3], "torque": [3]}})
    server = _sensor_server()
    assert robot.problems() == [] and compatibility_problems(server, robot) == []
    assert ServerHello.from_wire(unpackb(packb(server.to_wire()))) == server
    assert RobotHello.from_wire(unpackb(packb(robot.to_wire()))) == robot
    assert robot.sensor_shape("wrist_ft", "force") == (3,) and robot.sensor_shape("wrist_ft", "x") is None
    for name, msg in (("server_hello", server.to_wire()), ("robot_hello", robot.to_wire())):
        assert set(msg) <= set(SCHEMA["$defs"][name]["properties"])
    assert set(server.to_wire()["requires"]) <= set(SCHEMA["$defs"]["server_hello"]["properties"]["requires"]["properties"])

    problems = compatibility_problems(server, _robot(images=["front", "wrist"]))
    assert "model needs camera 'side_2'" in problems and "model needs sensor 'wrist_ft'" in problems
    torque_only = _robot(images=["front", "wrist", "side_2"], sensors={"wrist_ft": {"torque": [3]}})
    assert compatibility_problems(server, torque_only) == ["model needs sensor channel wrist_ft.force"]
    bad = _robot(sensors={"Wrist": {"force": [0]}, "ok": {}})
    assert len(bad.problems()) == 3


def test_sensor_fields_stay_off_the_wire_when_unused():
    # Robots and gateways that predate sensors must keep parsing each other's handshakes.
    assert "sensors" not in _server().to_wire()["requires"]
    assert "sensors" not in _robot().to_wire()
    legacy_requires = {"images": {"front": [1, 1]}, "state": [], "future_key": 1}
    assert Requirements.from_wire(legacy_requires).images == {"front": [1, 1]}
    wire = _server().to_wire()
    wire["provides"]["future_key"] = 1
    assert ServerHello.from_wire(wire).provides.horizon == 10


def test_obs_problems_check_required_sensor_channels():
    server = _sensor_server()
    declared = {"wrist_ft": {"force": [3]}}
    obs = {
        "images": {"front": 0, "wrist": 0, "side_2": 0},
        "state": {"joint_pos": np.zeros(6), "gripper": np.zeros(1)},
        "sensors": {"wrist_ft": {"force": np.zeros(3, np.float32)}},
    }
    assert obs_problems(obs, server.requires, 6, sensors=declared) == []
    obs["sensors"]["wrist_ft"]["force"] = np.zeros(2)
    assert obs_problems(obs, server.requires, 6, sensors=declared) == ["sensor wrist_ft.force has shape (2,), declared (3,)"]
    obs["sensors"]["wrist_ft"] = {"torque": np.zeros(3)}
    assert obs_problems(obs, server.requires, 6, sensors=declared) == ["missing sensor channel wrist_ft.force"]
    del obs["sensors"]
    assert obs_problems(obs, server.requires, 6, sensors=declared) == ["missing sensor 'wrist_ft'"]


def test_action_modes_are_backward_compatible_and_libero_is_simulator_only():
    server = _server()
    old_wire = server.to_wire()
    del old_wire["provides"]["mode"]
    assert ServerHello.from_wire(old_wire).provides.mode == "absolute"
    server.provides = Provides(space="libero_osc", fields=["libero_osc"], mode="normalized_delta")
    robot = _robot(embodiment="libero_panda", action_spaces=["libero_osc"])
    assert robot.dim("libero_osc") == 7
    assert compatibility_problems(server, robot) == []
    assert ServerHello.from_wire(unpackb(packb(server.to_wire()))) == server
    assert compatibility_problems(server, _robot(action_spaces=["libero_osc"]))
    server.provides.mode = "absolute"
    assert any("requires mode" in reason for reason in compatibility_problems(server, robot))
    # A normalized control mode cannot be passed to an ordinary physical arm.
    server = _server()
    server.provides.mode = "normalized_delta"
    assert compatibility_problems(server, _robot())

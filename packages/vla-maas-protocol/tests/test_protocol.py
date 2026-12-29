# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
import json
from pathlib import Path

import numpy as np
import pytest
from vla_maas_protocol import (
    PROTOCOL,
    ProtocolError,
    Provides,
    Requirements,
    RobotHello,
    ServerHello,
    compatibility_problems,
    decode_image,
    encode_jpeg,
    error,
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


def test_ready_timeout_is_optional_and_bounded():
    ready = SCHEMA["$defs"]["ready"]
    assert "inference_timeout_s" not in ready["required"]
    timeout = ready["properties"]["inference_timeout_s"]
    assert timeout["type"] == "number"
    assert timeout["exclusiveMinimum"] == 0 and timeout["maximum"] == 300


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
    assert SCHEMA["$id"] == PROTOCOL == "maas-robot/2"
    assert server_accepts("maas-robot/2")
    assert server_accepts("maas-robot/1")
    assert not server_accepts("maas-robot/0")
    assert not server_accepts("maas-robot/3")
    assert not server_accepts("maas-robot/1", server_major=3)
    assert not server_accepts("openpi/1")


@pytest.mark.parametrize("extra", [{}, {"request_id": "a" * 32 + "\n"}, {"request_id": 42}])
def test_protocol_error_preserves_text_without_valid_request_id(extra):
    exc = ProtocolError({**error("bad_obs", "invalid input", ["no state", "no images"]), **extra})
    assert exc.request_id is None
    assert str(exc) == "bad_obs: invalid input (no state; no images)"


def test_provider_failure_message_and_schema():
    msg = error("model_error", "Provider rejected the input (DA-4000).")
    msg.update(
        request_id="b" * 32,
        provider_error={"provider": "dreamlabs", "reason": "malformed", "provider_code": "DA-4000"},
    )
    schema = SCHEMA["$defs"]["error"]
    assert set(schema["required"]) <= set(msg) <= set(schema["properties"])
    exc = ProtocolError(unpackb(packb(msg)))
    assert exc.message == msg["message"]
    assert exc.code == "model_error" and exc.problems == []
    assert exc.provider_error == msg["provider_error"]
    assert str(exc) == f"model_error: {msg['message']} [request_id={msg['request_id']}]"


def test_protocol_error_does_not_repeat_request_id():
    request_id = "0123456789abcdef" * 2
    msg = error("model_error", f"failed [request_id={request_id}]")
    exc = ProtocolError({**msg, "request_id": request_id})
    assert exc.request_id == request_id
    assert str(exc).count(request_id) == 1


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


def test_bimanual_pose_requires_matching_fields_and_dimensions():
    server = ServerHello(
        model="wallx_quanta_x1_pro_eef",
        requires=Requirements(state=["bimanual_eef_pose", "gripper"]),
        provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"]),
    )
    robot = _robot(dof=12, state=["bimanual_eef_pose", "gripper"],
                   action_spaces=["bimanual_eef_pose"], field_dims={"gripper": 2})
    assert robot.dim("bimanual_eef_pose") == 14
    assert compatibility_problems(server, robot) == []
    assert ServerHello.from_wire(server.to_wire()) == server
    assert RobotHello.from_wire(robot.to_wire()) == robot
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


def test_capabilities_match_across_robot_ids_and_enforce_declared_widths():
    requires = Requirements(dof=12, field_dims={"gripper": 2}, state=["joint_pos"], sim_only=True)
    server = ServerHello("policy", requires, Provides())
    robot = _robot(embodiment="lab_dual", dof=12, field_dims={"gripper": 2}, simulation=True)
    assert ServerHello.from_wire(unpackb(packb(server.to_wire()))) == server
    assert RobotHello.from_wire(unpackb(packb(robot.to_wire()))) == robot
    assert not compatibility_problems(server, robot)
    robot.embodiment = "another_dual"
    assert not compatibility_problems(server, robot)
    robot.action_fields = []
    assert any("gripper" in p for p in compatibility_problems(server, robot))
    errors = compatibility_problems(server, _robot())
    assert any("dof=12" in p for p in errors)
    assert any("2 gripper" in p for p in errors)
    assert any("simulation" in p for p in errors)
    # Pose control without joint input is independent of arm DOF.
    pose = ServerHello("pose", Requirements(state=["eef_pose"]), Provides("eef_pose", ["eef_pose"]))
    for dof in (6, 7):
        assert not compatibility_problems(pose, _robot(dof=dof, action_spaces=["eef_pose"]))


@pytest.mark.parametrize("kwargs", [
    {"images": {"front": "any", "wrist": [224, 224]}},
    {"images": {"front": "auto"}},
    {"images": {"front": [0, 10]}},
    {"dof": True},
    {"field_dims": {"gripper": 0}},
    {"field_dims": {"joint_pos": 7}},
])
def test_invalid_requirements(kwargs):
    with pytest.raises(ValueError):
        Requirements(**kwargs)


def test_any_images_limit_native_area_per_frame_and_check_history():
    req = Requirements(images={"front": "any", "wrist": "any"}, image_history={"front": {"frames": 2, "fps": 2}})
    assert Requirements.from_wire(unpackb(packb(req.to_wire()))) == req
    obs = {"images": {"front": np.zeros((720, 1280, 3), np.uint8),
                      "wrist": np.zeros((1080, 1080, 3), np.uint8)}}
    assert not obs_problems(obs, req, 6)
    too_big = np.zeros((1081, 1080, 3), np.uint8)
    obs["image_history"] = {"front": [{"image": too_big}]}
    assert "exceeds" in obs_problems(obs, req, 6)[0]
    del obs["image_history"]
    for invalid in (too_big, np.zeros((0, 100, 3), np.uint8), np.zeros((5, 6)), {"enc": "jpeg", "data": b"bad"}):
        obs["images"]["wrist"] = invalid
        assert "wrist" in obs_problems(obs, req, 6)[0]


def test_any_jpeg_limit_checked_from_header_before_decompression(monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    req = Requirements(images={"front": "any"})
    ok = encode_jpeg(np.zeros((720, 1280, 3), np.uint8))
    large = encode_jpeg(np.zeros((1080, 1920, 3), np.uint8))
    monkeypatch.setattr(Image.Image, "load", lambda *a, **k: pytest.fail("decoded pixels during header validation"))
    assert not obs_problems({"images": {"front": ok}}, req, 6)
    assert "exceeds" in obs_problems({"images": {"front": large}}, req, 6)[0]


@pytest.mark.parametrize("state,space", [
    ("joint_pos", "joint_pos"),
    ("eef_pose", "joint_pos"),
    ("joint_pos", "eef_pose"),
    ("eef_pose", "eef_pose"),
    ("bimanual_eef_pose", "bimanual_eef_pose"),
])
def test_hello_matches_structural_capabilities_without_pose_metadata(state, space):
    server = ServerHello("m", Requirements(state=[state]), Provides(space, [space]))
    robot = _robot(state=[state], action_spaces=[space])
    assert "pose_frame" not in server.to_wire()["requires"]
    assert "pose_frame" not in robot.to_wire()
    assert not compatibility_problems(server, robot)
    assert compatibility_problems(server, _robot(state=["gripper"], action_spaces=[space]))
    wrong_space = "eef_pose" if space == "joint_pos" else "joint_pos"
    assert compatibility_problems(server, _robot(state=[state], action_spaces=[wrong_space]))


@pytest.mark.parametrize("value", [[0., np.inf], [np.nan, 1.], [-np.inf], ["1", "2"], [[1], [2, 3]]])
def test_obs_rejects_invalid_numbers_in_state_and_sensors(value):
    requires = Requirements(state=["joint_pos"], sensors={"ft": ["force"]})
    obs = {"state": {"joint_pos": [0, 1]}, "sensors": {"ft": {"force": value}}}
    assert any("ft.force" in p for p in obs_problems(obs, requires, 2))
    obs["sensors"]["ft"]["force"] = [1, 2]
    assert not obs_problems(obs, requires, 2)
    for name in ("joint_pos", "joint_vel"):
        bad = {**obs, "state": {**obs["state"], name: value}}
        assert any(name in p for p in obs_problems(bad, requires, 2))


@pytest.mark.parametrize("field", ["state", "sensors"])
def test_obs_rejects_non_map_fields(field):
    assert obs_problems({field: np.zeros(2)}, Requirements(), 2) == [f"{field} must be a map"]

# SPDX-License-Identifier: MIT
"""CPU-only task connection reuse, with a real local WebSocket peer."""

import json
import threading
from contextlib import ExitStack
from unittest.mock import Mock

import numpy as np
import pytest
from vla_maas_protocol import Provides, ProtocolError, Requirements, RobotHello, ServerHello, error, obs_problems, packb, unpackb
from websockets.exceptions import ConnectionClosed

from vla_maas_robot import Robot, robotctl
from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.client import PolicyClient
from vla_maas_robot.config import GatewayConfig, RobotConfig, load_robot_config
from vla_maas_robot.driver import RobotSpec, RobotState
from vla_maas_robot.testing import MockGateway


class SwitchingGateway(MockGateway):
    def __init__(self, fault=None):
        super().__init__()
        self.contracts = {
            "a": ServerHello("a", Requirements(images={"front": [16, 24]}, state=["joint_pos"]),
                             Provides(horizon=4, control_hz=100)),
            "b": ServerHello("b", Requirements(images={"wrist": [8, 12]}, state=["joint_pos"], sensors={"wrist_ft": ["force"]}),
                             Provides(horizon=4, control_hz=150)),
        }
        self.fault = fault
        self.timeouts = {}
        self.revisions = {"a": "r1", "b": "r1"}
        self.connections = 0
        self.closed = threading.Event()
        self.waiting = threading.Event()
        self.resume = threading.Event()

    def _handle(self, ws):
        self.connections += 1
        active = self.contracts["a"]

        def handshake(contract):
            ws.send(packb(contract.to_wire()))
            hello = unpackb(ws.recv())
            self.received.append(hello)
            ready = {"type": "ready", "session_id": "binding-" + contract.model,
                     "revision": self.revisions[contract.model]}
            if contract.model in self.timeouts:
                ready["inference_timeout_s"] = self.timeouts[contract.model]
            ws.send(packb(ready))
            return RobotHello.from_wire(hello)

        try:
            hello = handshake(active)
            for raw in ws:
                msg = unpackb(raw)
                self.received.append(msg)
                if msg["type"] == "model_select":
                    if self.fault == "refuse":
                        ws.send(packb(error("forbidden", "model permission denied")))
                        continue
                    if self.fault == "timeout":
                        self.waiting.set()
                        self.resume.wait(1)
                        continue
                    selected = self.contracts[msg["model"]]
                    if self.fault == "wrong_model":
                        ws.send(packb(active.to_wire()))
                        continue
                    if self.fault == "bad_ready":
                        ws.send(packb(selected.to_wire()))
                        self.received.append(unpackb(ws.recv()))
                        ws.send(packb(error("incompatible", "robot handshake rejected")))
                        continue
                    hello = handshake(selected)
                    active = selected
                elif msg["type"] == "obs":
                    assert not obs_problems(msg, active.requires, hello.dof, hello.field_dims, hello.sensors)
                    space, rows = active.provides.space, active.provides.horizon
                    ws.send(packb({"type": "actions", "seq": msg["seq"], "space": space, "mode": "absolute",
                                   "actions": {space: np.tile(msg["state"][space], (rows, 1)),
                                               "gripper": np.ones((rows, hello.field_dims.get("gripper", 1)))}}))
                else:
                    if self.fault == "pending_request":
                        self.waiting.set()
                        self.resume.wait(1)
                    ws.send(packb({"type": "ok"}))
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()


def hello():
    return RobotHello("arm", "mock", 6, ["front", "wrist"], ["joint_pos", "gripper"], ["joint_pos"],
                      sensors={"wrist_ft": {"force": [3], "torque": [3]}})


def test_select_a_b_a_and_same_model_reuses_one_socket_and_real_contracts():
    with SwitchingGateway() as gateway:
        client = PolicyClient(gateway.url, "a", "arm", None)
        try:
            initial = client.connect(hello())
            socket = client._ws
            first_session = client.session_id
            assert initial.requires.images == {"front": [16, 24]}
            assert not client.hello.sensors
            assert client.select_model("b", hello()).requires.images == {"wrist": [8, 12]}
            assert client.hello.sensors == hello().sensors
            assert client.server.provides.control_hz == 150
            assert client.select_model("a", hello()).requires.images == initial.requires.images
            assert client.session_id == first_session
            client.select_model("a", hello())
            assert client._ws is socket and gateway.connections == 1
            assert [m["model"] for m in gateway.received if m["type"] == "model_select"] == ["b", "a", "a"]
            assert sum(m["type"] == "robot_hello" for m in gateway.received) == 4
        finally:
            client.close()
        assert gateway.closed.wait(1)


def test_full_camera_snapshot_filtered_after_switch_without_mutating_input():
    with SwitchingGateway() as gateway:
        client = PolicyClient(gateway.url, "a", "arm", None)
        robot = hello()
        robot.images = ["side_2", "front", "wrist"]
        frames = {"front": np.zeros((16, 24, 3), np.uint8), "wrist": np.zeros((8, 12, 3), np.uint8), "side_2": object()}
        obs = {"type": "obs", "images": frames, "state": {"joint_pos": np.zeros(6), "gripper": np.ones(1)},
               "episode_id": "e", "instruction": "go", "seq": 1, "image_history": {"side_2": [object()]}}
        try:
            client.connect(robot)
            assert client.hello.images == robot.images
            with pytest.raises(ValueError, match="missing image 'front'"):
                client.request({**obs, "images": {"wrist": frames["wrist"]}})
            client.request(obs)
            assert list(gateway.received[-1]["images"]) == ["front"]
            assert not gateway.received[-1]["image_history"]
            client.select_model("b", robot)
            client.request({**obs, "seq": 2, "sensors": {"wrist_ft": {"force": np.zeros(3)}}})
            assert list(gateway.received[-1]["images"]) == ["wrist"]
            assert set(obs["images"]) == set(robot.images) and "side_2" in obs["image_history"]
        finally:
            client.close()


def test_native_bimanual_pose_reselection_preserves_dimensions_and_revision():
    spec = RobotSpec(
        "quanta_x1_pro", 12, np.array([[-3., 3.]] * 12), np.ones(12),
        modes=("bimanual_eef_pose",), has_eef_pose=False, has_bimanual_eef_pose=True,
        gripper_channels=2, advertise_joint_state=False,
    )
    adapter = RobotAdapter(spec, [])
    robot_hello = adapter.hello("quanta-test", jpeg=False)
    pose = np.array([.1, -.2, .3, 0., 0., 0., 1.] * 2)
    state = RobotState(0., np.zeros(12), gripper=np.array([.5, 1.]), bimanual_eef_pose=pose)
    with SwitchingGateway() as gateway:
        gateway.contracts = {
            route: ServerHello(
                route, Requirements(state=["bimanual_eef_pose", "gripper"]),
                Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"],
                         horizon=rows, control_hz=hz),
            )
            for route, rows, hz in (("a", 4, 100.), ("b", 2, 30.))
        }
        client = PolicyClient(gateway.url, "a", "quanta-test", None)
        try:
            for index, route in enumerate(("a", "b", "a", "a")):
                gateway.revisions[route] = f"native-{index}"
                server = client.connect(robot_hello) if index == 0 else client.select_model(route, robot_hello)
                if index == 0:
                    socket = client._ws
                assert client._ws is socket and client.ready["revision"] == f"native-{index}"
                assert "pose_frame" not in client.hello.to_wire()
                assert client.hello.field_dims == {"gripper": 2}
                assert client.hello.action_spaces == ["bimanual_eef_pose"]
                assert "joint_pos" not in client.hello.state
                adapter.configure(server)
                reply = client.request(adapter.build_obs(state, {}, seq=index + 1, instruction="go", episode_id="e"))
                commands = adapter.to_commands(reply)
                assert len(commands) == server.provides.horizon
                assert reply["actions"]["bimanual_eef_pose"].shape == (len(commands), 14)
                assert all(command.mode == "bimanual_eef_pose" for command in commands)
                np.testing.assert_allclose(commands[0].target, pose)
                assert np.asarray(commands[0].gripper).shape == (2,)
            assert gateway.connections == 1
            hellos = [RobotHello.from_wire(msg) for msg in gateway.received if msg["type"] == "robot_hello"]
            assert len(hellos) == 4 and all(not hello.problems() for hello in hellos)
        finally:
            client.close()
        assert gateway.closed.wait(1)


@pytest.mark.parametrize("fault", ["refuse", "wrong_model", "bad_ready", "timeout"])
def test_switch_failure_preserves_old_model_only_for_explicit_refusal(fault):
    with SwitchingGateway(fault) as gateway:
        client = PolicyClient(gateway.url, "a", "arm", None, request_timeout_s=0.05)
        try:
            initial = client.connect(hello())
            with pytest.raises((ProtocolError, ValueError, TimeoutError)):
                client.select_model("b", hello())
            assert client.server is initial
            if fault == "refuse":
                assert client._ws is not None and client.request({"type": "reset"}) == {"type": "ok"}
            else:
                assert client._ws is None
        finally:
            gateway.resume.set()
            client.close()


def test_model_switch_cannot_overlap_an_in_flight_request():
    with SwitchingGateway("pending_request") as gateway:
        client = PolicyClient(gateway.url, "a", "arm", None)
        client.connect(hello())
        results = []
        worker = threading.Thread(target=lambda: results.append(client.request({"type": "reset"})))
        worker.start()
        try:
            assert gateway.waiting.wait(1)
            with pytest.raises(RuntimeError, match="in flight"):
                client.select_model("b", hello())
            assert not any(m["type"] == "model_select" for m in gateway.received)
        finally:
            gateway.resume.set()
            worker.join(1)
            client.close()
        assert results == [{"type": "ok"}]


def test_request_timeout_closes_socket_before_a_late_reply_can_be_reused():
    with SwitchingGateway("pending_request") as gateway:
        client = PolicyClient(gateway.url, "a", "arm", None, request_timeout_s=0.05)
        client.connect(hello())
        try:
            with pytest.raises(TimeoutError):
                client.request({"type": "reset"})
            assert client._ws is None
            with pytest.raises(RuntimeError, match="connect"):
                client.select_model("b", hello())
        finally:
            gateway.resume.set()
            client.close()


class TaskAPI:
    def __init__(self):
        self.results = []
        self.snapshot = None

    def task(self):
        index = len(self.results)
        subtasks = [{"id": f"s{i}", "goal": f"step {i}"} for i in range(3)]
        return {"task_id": "task-1", "state": "done" if index == 3 else "running", "plan_revision": 1,
                "current_subtask_id": f"s{index}", "subtasks": subtasks, "plan": {"subtasks": subtasks},
                "assignments": [{"subtask_id": f"s{i}", "route": route} for i, route in enumerate(("a", "b", "a"))]}

    def create_task(self, robot_id, embodiment, instruction, *, snapshot, constraints):
        self.snapshot = snapshot
        assert (robot_id, embodiment, instruction) == ("arm", "mock", "move objects")
        return self.task()

    def result(self, task_id, subtask_id, **result):
        self.results.append({"task_id": task_id, "subtask_id": subtask_id, **result})
        return self.task()


def config(gateway):
    return RobotConfig("arm", GatewayConfig(gateway.url, "a"), {"kind": "mock"},
                       {role: {"kind": "mock", "width": 40, "height": 30, "fps": 200} for role in ("front", "wrist")},
                       sensors={"wrist_ft": {"kind": "mock", "channels": {"force": [3], "torque": [3]}, "rate_hz": 200}})


@pytest.mark.parametrize("already_connected", [False, True])
def test_robot_use_model_runs_a_b_a_on_one_connection(already_connected):
    with SwitchingGateway() as gateway:
        gateway.timeouts = {"a": 7.5, "b": 30}
        cfg = config(gateway)
        if not already_connected:
            cfg.gateway.model = ""  # The explicit model needs no constructor default.
        with Robot.from_config(cfg) as robot:
            initial = robot.connect() if already_connected else robot.use_model("a")
            client, socket = robot.client, robot.client._ws
            assert "/v1/robot/a/act" in client.url
            for index, route in enumerate(("a", "b", "a", "a")):
                server = robot.use_model(route) if index else initial
                assert server is robot.adapter.server is robot.client.server
                assert server.model == route
                assert client.request_timeout_s == gateway.timeouts[route]
                assert robot.client is client and client._ws is socket
                stats = robot.run_episode(
                    f"step {index}", max_steps=2, mode="dry_run",
                    task_id="task-1", subtask_id=f"s{index}",
                )
                assert stats["stopped"] is None
            assert gateway.connections == 1
            assert [m["model"] for m in gateway.received if m["type"] == "model_select"] == ["b", "a", "a"]
        assert gateway.closed.wait(1)
        observations = [m for m in gateway.received if m["type"] == "obs"]
        assert {m["subtask_id"] for m in observations} == {"s0", "s1", "s2", "s3"}
        for obs in observations:
            role, shape = ("wrist", (8, 12, 3)) if obs["subtask_id"] == "s1" else ("front", (16, 24, 3))
            assert obs["task_id"] == "task-1" and set(obs["images"]) == {role}
            assert obs["images"][role].shape == shape
            assert bool(obs.get("sensors")) == (obs["subtask_id"] == "s1")


@pytest.mark.parametrize("fault", ["refuse", "bad_ready"])
def test_robot_use_model_failure_does_not_install_the_refused_contract(fault):
    with SwitchingGateway(fault) as gateway:
        with Robot.from_config(config(gateway)) as robot:
            initial = robot.use_model("a")
            client = robot.client
            with pytest.raises(ProtocolError):
                robot.use_model("b")
            assert robot.adapter.server is robot.client.server is initial
            assert robot.client is client and gateway.connections == 1
            if fault == "refuse":
                assert robot.run_episode("keep using a", max_steps=2, mode="dry_run")["stopped"] is None
            else:
                assert client._ws is None
        assert gateway.closed.wait(1)


@pytest.mark.parametrize("model", ["", " ", None, 123])
def test_robot_use_model_rejects_invalid_model_without_connecting(model):
    with Robot("arm", driver={"kind": "mock"}, gateway="ws://unused", model="a") as robot:
        with pytest.raises(ValueError, match="nonempty"):
            robot.use_model(model)
        assert robot.client is None


def test_robot_use_model_requires_an_open_robot():
    robot = Robot("arm", driver={"kind": "mock"}, gateway="ws://unused")
    with pytest.raises(RuntimeError, match="open"):
        robot.use_model("a")


def test_robot_fixed_model_episodes_keep_legacy_connection_and_report_execution_version():
    with SwitchingGateway() as gateway:
        with Robot.from_config(config(gateway)) as robot:
            server = robot.connect()
            client = robot.client
            for _ in range(2):
                stats = robot.run_episode("hold", max_steps=2, mode="dry_run")
                assert stats["stopped"] is None and stats["model_version"] == "r1"
                assert robot.client is client and robot.adapter.server is server
            assert gateway.connections == 1
            assert not any(m["type"] == "model_select" for m in gateway.received)
        assert gateway.closed.wait(1)


def test_episode_version_changes_only_after_the_execution_handshake():
    with SwitchingGateway() as gateway:
        with Robot.from_config(config(gateway)) as robot:
            robot.use_model("a")
            first = robot.run_episode("pick", max_steps=4)
            gateway.revisions["a"] = "r2"
            # An existing connection still runs r1 until the next selection.
            assert robot.run_episode("place", max_steps=4)["model_version"] == "r1"
            robot.use_model("a")
            assert robot.run_episode("pick again", max_steps=4)["model_version"] == "r2"
            assert first["model_version"] == "r1"
            assert gateway.connections == 1


@pytest.mark.parametrize("refuse", [False, True])
def test_cli_task_reuses_policy_and_preserves_context_recording_and_cleanup(monkeypatch, tmp_path, refuse):
    api = TaskAPI()
    monkeypatch.setattr(robotctl, "TaskClient", lambda *_: api)
    with SwitchingGateway("refuse" if refuse else None) as gateway:
        gateway.timeouts = {"a": 5, "b": 30}
        timeouts = {}
        request = PolicyClient.request

        def track_timeout(client, msg):
            if msg["type"] == "obs":
                timeouts[msg["subtask_id"]] = client.request_timeout_s
            return request(client, msg)

        monkeypatch.setattr(PolicyClient, "request", track_timeout)
        captured = []
        original_driver = robotctl.make_driver
        def make_driver(*args):
            driver = original_driver(*args)
            driver.close = Mock(wraps=driver.close)
            captured.append(driver)
            return driver
        monkeypatch.setattr(robotctl, "make_driver", make_driver)
        def run():
            return robotctl.run_task(config(gateway), orchestrator="http://unused", key=None,
                                    instruction="move objects", mode="dry_run", max_steps=2,
                                    max_seconds=60, allow_replan=True, stop=threading.Event(), out=lambda _: None,
                                    record=str(tmp_path / "episodes.jsonl"))
        if refuse:
            with pytest.raises(ProtocolError):
                run()
            assert len(api.results) == 1
        else:
            assert run() == 0
            assert [r["subtask_id"] for r in api.results] == ["s0", "s1", "s2"]
            assert timeouts == {"s0": 5, "s1": 30, "s2": 5}
            assert all(r["success"] for r in api.results)  # preserve upstream's execution-based default
            assert len({r["metrics"]["episode_id"] for r in api.results}) == 3
            assert {r["metrics"]["model_version"] for r in api.results} == {"r1"}
        capability = RobotHello.from_wire(api.snapshot["robot_hello"])
        assert capability.robot_id == "arm" and capability.embodiment == "mock"
        assert set(capability.images) == {"front", "wrist"} and capability.dof == 6
        assert "joint_pos" in capability.action_spaces and "joint_pos" in capability.state
        assert capability.sensors["wrist_ft"] == {"force": [3], "torque": [3]}
        assert set(api.snapshot["images"]) == {"front", "wrist"}
        observations = [m for m in gateway.received if m["type"] == "obs"]
        for obs in observations:
            role, shape = ("wrist", (8, 12, 3)) if obs["subtask_id"] == "s1" else ("front", (16, 24, 3))
            assert obs["task_id"] == "task-1" and obs["images"][role].shape == shape
        assert gateway.connections == 1 and gateway.closed.wait(1)
        captured[0].close.assert_called_once()
        assert not captured[0].commands
    events = [json.loads(line) for line in (tmp_path / "episodes.jsonl").read_text().splitlines()]
    assert events[0]["kind"] == "plan"
    assert sum(event["kind"] == "result" for event in events) == len(api.results)


@pytest.mark.parametrize(("route", "options", "seconds"), [
    ("gpt63_single_arm", {}, 5),  # Even a known route needs a hint from the gateway.
    ("other_model", {}, 5),
    ("other_model", {"request_timeout_s": 12.5}, 12.5),
])
def test_timeout_from_robot_file_applies_to_robot_and_cli(tmp_path, route, options, seconds):
    with MockGateway(model=route) as gateway:
        path = tmp_path / "arm.yaml"
        path.write_text(json.dumps({
            "robot_id": "arm", "driver": {"kind": "mock"},
            "gateway": {"url": gateway.url, "model": route, "api_key": "test", **options},
        }))
        cfg = load_robot_config(path)
        with Robot.from_config(cfg) as robot:
            robot.connect()
            assert robot.client.request_timeout_s == seconds
            with ExitStack() as stack:
                client = robotctl._connect(cfg, robot.adapter, stack)
                assert client.request_timeout_s == seconds


@pytest.mark.parametrize("override", [None, 5, 12.5])
def test_policy_timeout_tracks_active_route_and_preserves_explicit_override(override):
    with SwitchingGateway() as gateway:
        gateway.timeouts["b"] = 30
        client = PolicyClient(gateway.url, "a", "arm", None, request_timeout_s=override)
        try:
            client.connect(hello())
            assert client.request_timeout_s == (override or 5)
            client.select_model("b", hello())
            assert client.request_timeout_s == (override or 30)
            gateway.fault = "refuse"
            with pytest.raises(ProtocolError):
                client.select_model("a", hello())
            assert client.request_timeout_s == (override or 30)
            gateway.fault = None
            client.select_model("a", hello())
            assert client.request_timeout_s == (override or 5)
            client.select_model("b", hello())
            client.close()
            assert client.request_timeout_s == (override or 5)
            client.connect(hello())
            assert client.request_timeout_s == (override or 5)
        finally:
            client.close()


@pytest.mark.parametrize(("hint", "seconds"), [
    (0.25, 0.25), (30, 30), (300, 300),
    (0, 5), (-1, 5), (300.1, 5), (float("inf"), 5), (float("nan"), 5),
    ("30", 5), (True, 5), (None, 5),
])
def test_timeout_uses_only_valid_ready_hint_for_current_handshake(hint, seconds):
    with SwitchingGateway() as gateway:
        gateway.timeouts = {"a": 20, "b": hint}
        client = PolicyClient(gateway.url, "a", "arm", None)
        try:
            client.connect(hello())
            assert client.request_timeout_s == 20
            client.select_model("b", hello())
            assert client.request_timeout_s == seconds
        finally:
            client.close()

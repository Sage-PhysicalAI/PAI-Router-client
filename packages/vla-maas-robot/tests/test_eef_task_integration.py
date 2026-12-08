# SPDX-License-Identifier: MIT
"""CPU-only integration of native pose startup with the current task/Python APIs."""

import json
import threading
import time
from dataclasses import replace

import numpy as np
import pytest

from vla_maas_protocol import Provides, Requirements, RobotHello, ServerHello, compatibility_problems
from vla_maas_robot import Robot, robotctl
from vla_maas_robot.config import GatewayConfig, RobotConfig, load_robot_config
from vla_maas_robot.driver import RobotDriver, RobotSpec, RobotState
from vla_maas_robot.loop import LoopConfig
from vla_maas_robot.profile import make_profile, write_profile


POSE_FRAMES = {"left": "left_arm_neutral", "right": "right_arm_neutral"}


class PreparedPoseDriver(RobotDriver):
    """Opening feedback does not acquire control, just like the native pose driver."""

    def __init__(self, cancel_startup=False):
        self.spec = RobotSpec(
            "quanta_x1_pro", 12, np.array([[-3.0, 3.0]] * 12), np.ones(12),
            modes=("bimanual_eef_pose",), has_eef_pose=False,
            has_bimanual_eef_pose=True, gripper_channels=2,
            pose_frames=dict(POSE_FRAMES),
        )
        self.pose = np.array([0., 0., 0., 0., 0., 0., 1.] * 2)
        self.preparations = 0
        self.commands = []
        self.cancel_startup = cancel_startup
        self.has_control = False
        self.closed = False

    def connect(self):
        self.closed = False

    def prepare_run(self, stop):
        self.preparations += 1
        if self.cancel_startup:
            stop.set()
            return False
        self.has_control = True
        self.pose[2] = .1  # an observable startup change, before the planner/policy snapshot
        return True

    def read_state(self):
        return RobotState(time.monotonic(), np.zeros(12), gripper=np.array([.5, .5]),
                          bimanual_eef_pose=self.pose.copy())

    def command(self, command):
        assert self.has_control, "motion path failed to prepare the driver"
        self.commands.append(command)
        self.pose = command.target.copy()

    def hold(self):
        pass

    def close(self):
        self.closed = True
        self.has_control = False


class PosePolicy:
    def __init__(self, model="eef"):
        self.server = ServerHello(
            model=model, requires=Requirements(state=["bimanual_eef_pose", "gripper"],
                                               pose_frames=dict(POSE_FRAMES)),
            provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"],
                              horizon=1, control_hz=100),
        )
        self.last_rtt_ms = 0.
        self.session_id = "policy-session"
        self.ready = {"revision": "test-revision"}
        self.request_timeout_s = 1.
        self.requests = []
        self.results = []
        self.selections = []

    def select_model(self, model, hello):
        selected = replace(self.server, model=model)
        assert not compatibility_problems(selected, hello)
        self.selections.append({"model": model, "hello": hello.to_wire()})
        self.server = selected
        # Model selection may install a fresh serving revision on the same socket.
        self.ready = {"revision": f"test-revision-{len(self.selections) + 1}"}
        return selected

    def request(self, observation):
        self.requests.append(observation)
        target = np.asarray(observation["state"]["bimanual_eef_pose"]).copy()
        target[0] += .0005
        return {"space": "bimanual_eef_pose", "actions": {
            "bimanual_eef_pose": target[None, :], "gripper": np.array([[.5, .5]])}}

    def episode_result(self, success, **ids):
        self.results.append({"success": success, **ids})


class TwoStepTask:
    def __init__(self):
        self.snapshot = None
        self.results = []

    def task(self, index=0):
        subtasks = [{"id": "s1", "goal": "pick"}, {"id": "s2", "goal": "place"}]
        return {
            "task_id": "task-1", "state": "done" if index == 2 else "running",
            "plan_revision": 1, "plan": {"subtasks": subtasks}, "subtasks": subtasks,
            "current_subtask_id": None if index == 2 else subtasks[index]["id"],
            "assignments": [{"subtask_id": s["id"], "route": "eef"} for s in subtasks],
        }

    def create_task(self, robot_id, embodiment, instruction, *, snapshot, constraints):
        assert embodiment == "quanta_x1_pro"
        self.snapshot = snapshot
        return self.task()

    def result(self, task_id, subtask_id, **result):
        self.results.append(result)
        return self.task(len(self.results))


def _config(trace=None):
    return RobotConfig(
        "quanta-test", GatewayConfig("ws://unused", "eef"), {"kind": "quanta_x1_pro_eef"}, {},
        control=LoopConfig(execute_steps=None, prefetch_threshold=0, chunk_clock="commands",
                           retime_bimanual_eef=True, trace_file=str(trace) if trace else None),
    )


def _task_harness(monkeypatch, driver, task):
    policies = []

    def opened(cfg, stack):
        driver.connect()
        stack.callback(driver.close)
        return driver, {}, {}

    def connected(cfg, adapter, stack, model=None):
        policy = PosePolicy(model)
        assert not compatibility_problems(policy.server, adapter.hello(cfg.robot_id, jpeg=False))
        adapter.configure(policy.server)
        policies.append(policy)
        return policy

    monkeypatch.setattr(robotctl, "_open", opened)
    monkeypatch.setattr(robotctl, "_connect", connected)
    monkeypatch.setattr(robotctl, "TaskClient", lambda *args: task)
    return policies


def _run_task(cfg, mode, stop, **kwargs):
    return robotctl.run_task(cfg, orchestrator="http://unused", key=None, instruction="pick and place",
                             mode=mode, max_steps=1, max_seconds=0, allow_replan=False,
                             stop=stop, out=lambda _: None, **kwargs)


@pytest.mark.parametrize("mode", ["dry_run", "slow", "live"])
def test_direct_run_preserves_startup_before_observation(monkeypatch, mode):
    driver = PreparedPoseDriver()
    policies = _task_harness(monkeypatch, driver, TwoStepTask())
    assert robotctl.run_robot(_config(), instruction="move", mode=mode, episodes=2,
                              max_steps=1, stop=threading.Event(), out=lambda _: None) == 0
    assert driver.preparations == (0 if mode == "dry_run" else 1)
    assert len(driver.commands) == (0 if mode == "dry_run" else 2)
    assert driver.closed
    assert all(obs["state"]["bimanual_eef_pose"][2] == pytest.approx(0. if mode == "dry_run" else .1)
               for obs in policies[0].requests)


@pytest.mark.parametrize("mode", ["dry_run", "slow", "live"])
def test_task_prepares_once_before_snapshot_and_keeps_both_traces(monkeypatch, tmp_path, mode):
    driver, task = PreparedPoseDriver(), TwoStepTask()
    policies = _task_harness(monkeypatch, driver, task)
    trace, record = tmp_path / "trace.jsonl", tmp_path / "task.jsonl"
    assert _run_task(_config(trace), mode, threading.Event(), record=str(record)) == 0
    assert driver.preparations == (0 if mode == "dry_run" else 1)
    assert len(driver.commands) == (0 if mode == "dry_run" else 2)
    assert driver.closed
    expected_z = 0. if mode == "dry_run" else .1
    assert task.snapshot["state"]["bimanual_eef_pose"][2] == pytest.approx(expected_z)
    capability = RobotHello.from_wire(task.snapshot["robot_hello"])
    assert not capability.problems()
    assert capability.robot_id == "quanta-test" and capability.embodiment == "quanta_x1_pro"
    assert "bimanual_eef_pose" in capability.state
    assert capability.action_spaces == ["bimanual_eef_pose"]
    assert capability.pose_frames == POSE_FRAMES and capability.field_dims["gripper"] == 2
    assert len(policies) == 1
    policy = policies[0]
    assert len(policy.selections) == 1 and policy.selections[0]["model"] == "eef"
    assert policy.selections[0]["hello"] == task.snapshot["robot_hello"]
    assert len(policy.requests) == 2
    for i, obs in enumerate(policy.requests, 1):
        assert (obs["task_id"], obs["subtask_id"]) == ("task-1", f"s{i}")
        assert obs["state"]["bimanual_eef_pose"][2] == pytest.approx(expected_z)
    assert policy.results == [
        {"success": True, "task_id": "task-1", "subtask_id": "s1"},
        {"success": True, "task_id": "task-1", "subtask_id": "s2"},
    ]
    revisions = ["test-revision", "test-revision-2"]
    assert [r["metrics"]["model_version"] for r in task.results] == revisions
    assert all("bimanual_eef_pose" in r["final_snapshot"]["state"] for r in task.results)
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert events and all(e["task_id"] == "task-1" for e in events)
    assert {e["subtask_id"] for e in events} == {"s1", "s2"}
    assert {"chunk", "tick", "episode_end"} <= {e["type"] for e in events}
    assert [e["summary"]["model_version"] for e in events if e["type"] == "episode_end"] == revisions
    ticks = [e for e in events if e["type"] == "tick"]
    assert all("queued_target" in e and "filtered_target" in e and "retime" in e for e in ticks)
    recorded = [json.loads(line) for line in record.read_text().splitlines()]
    assert [e["kind"] for e in recorded] == ["plan", "boundary", "result", "boundary", "result"]
    assert all(e["state"]["bimanual_eef_pose"][2] == pytest.approx(expected_z)
               for e in recorded if e["kind"] == "boundary")


def test_direct_run_carries_parent_task_ids_into_observation_and_summary(monkeypatch):
    driver = PreparedPoseDriver()
    policies = _task_harness(monkeypatch, driver, TwoStepTask())
    lines = []
    assert robotctl.run_robot(_config(), instruction="put plate on scale", mode="dry_run",
        max_steps=1, stop=threading.Event(), task_id="task-parent", subtask_id="s1", out=lines.append) == 0
    observation = policies[0].requests[0]
    assert (observation["task_id"], observation["subtask_id"]) == ("task-parent", "s1")
    summary = json.loads(lines[-1])
    assert (summary["task_id"], summary["subtask_id"]) == ("task-parent", "s1")
    assert summary["commands_sent"] == 0


def test_default_eef_run_consumes_all_32_original_rows(monkeypatch, tmp_path):
    original_init = PosePolicy.__init__

    def init(policy, model="eef"):
        original_init(policy, model)
        policy.server = replace(policy.server, provides=replace(policy.server.provides, horizon=32))

    def request(policy, observation):
        policy.requests.append(observation)
        poses = np.tile(observation["state"]["bimanual_eef_pose"], (32, 1))
        poses[:, 0] += np.linspace(0, 0.01, 32)
        return {"space": "bimanual_eef_pose", "actions": {
            "bimanual_eef_pose": poses, "gripper": np.full((32, 2), 0.5)}}

    monkeypatch.setattr(PosePolicy, "__init__", init)
    monkeypatch.setattr(PosePolicy, "request", request)
    driver = PreparedPoseDriver()
    _task_harness(monkeypatch, driver, TwoStepTask())
    trace = tmp_path / "full-chunk.jsonl"
    assert robotctl.run_robot(_config(trace), instruction="move", mode="dry_run", max_steps=32,
                             stop=threading.Event(), out=lambda _: None) == 0
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert next(e for e in events if e["type"] == "chunk")["source_rows"] == 32
    queued = [e["queued_target"] for e in events if e["type"] == "tick" and e.get("queued_target")]
    assert len(queued) == 32
    assert queued[-1][0] == pytest.approx(0.01)


@pytest.mark.parametrize("preset", [False, True])
def test_task_startup_cancel_never_creates_task_or_policy(monkeypatch, preset):
    driver, task = PreparedPoseDriver(cancel_startup=True), TwoStepTask()
    policies = _task_harness(monkeypatch, driver, task)
    stop = threading.Event()
    if preset:
        stop.set()
    assert _run_task(_config(), "slow", stop) == 1
    assert driver.preparations == (0 if preset else 1)
    assert driver.closed and not driver.commands and task.snapshot is None and not policies


def _python_robot(driver):
    robot = Robot("quanta-test", driver, control=_config().control)
    robot.open()
    policy = PosePolicy()
    robot.client = policy
    robot.adapter.configure(policy.server)
    return robot, policy


def test_python_api_prepares_first_motion_once_and_resets_on_reopen():
    driver = PreparedPoseDriver()
    robot, policy = _python_robot(driver)
    try:
        assert robot.run_episode("observe", 1, "dry_run")["commands_sent"] == 0
        assert driver.preparations == 0
        for i, mode in enumerate(("slow", "live"), 1):
            result = robot.run_episode("move", 1, mode, task_id="task-1", subtask_id=f"s{i}")
            assert result["stopped"] is None and result["commands_sent"] == 1
        assert driver.preparations == 1
        assert policy.requests[-1]["subtask_id"] == "s2"
        assert policy.requests[1]["state"]["bimanual_eef_pose"][2] == pytest.approx(.1)
        robot.close()
        robot.open()
        robot.client = PosePolicy()
        robot.adapter.configure(robot.client.server)
        robot.run_episode("move", 1, "slow")
        assert driver.preparations == 2
    finally:
        robot.close()


@pytest.mark.parametrize("preset", [False, True])
def test_python_api_startup_cancel_does_not_request_or_command(preset):
    driver = PreparedPoseDriver(cancel_startup=True)
    robot, policy = _python_robot(driver)
    stop = threading.Event()
    if preset:
        stop.set()
    try:
        result = robot.run_episode("move", 1, "slow", stop)
        assert result["stopped"] == "operator" and result["commands_sent"] == 0
        assert driver.preparations == (0 if preset else 1)
        assert not policy.requests and not driver.commands
    finally:
        robot.close()


@pytest.mark.parametrize("driver,embodiment", [("quanta_x1_pro_eef", "quanta_x1_pro"), ("roboapi", "fr3")])
def test_init_uses_physical_embodiment(monkeypatch, tmp_path, driver, embodiment):
    calls = []

    class Catalog:
        def __init__(self, *args):
            pass

        def model(self, model, selected):
            calls.append(selected)
            return {"card": {"embodiments": {embodiment: {}}}}

    monkeypatch.setattr(robotctl, "Catalog", Catalog)
    assert robotctl.main(["init", "--root", str(tmp_path), "--driver", driver, "--gateway", "ws://unused",
                          "--model", "eef", "--check-model", "--out", str(tmp_path / "robot.yaml")]) == 0
    assert calls == [embodiment]
    assert robotctl.model_warnings("eef", {"card": {"embodiments": {embodiment: {}}}}, driver) == []


def test_generated_eef_profile_retains_verified_control_defaults(tmp_path):
    profile = make_profile(robot_id="r", driver="quanta_x1_pro_eef", gateway_url="ws://unused",
                           model="eef", cameras={})
    path = tmp_path / "robot.yaml"
    write_profile(path, profile)
    cfg = load_robot_config(path)
    assert cfg.control.execute_steps is None
    assert cfg.control.control_hz == pytest.approx(1 / (7 * 0.005))
    assert cfg.control.retime_bimanual_eef and cfg.control.chunk_clock == "commands"
    assert cfg.control.prefetch_threshold == 0 and cfg.control.in_flight == 1
    assert cfg.control.blend == "none" and cfg.control.ramp_s == 0 and cfg.control.smoothing == 1
    assert cfg.driver["motion_enabled"] is False and cfg.safety.start_mode == "dry_run"


@pytest.mark.parametrize("command,args", [("record-home", []), ("task", ["--instruction", "test"])])
def test_cli_keeps_task_and_record_home_dispatch(monkeypatch, command, args):
    monkeypatch.setattr(robotctl, "load_robot_config", lambda _: _config())
    monkeypatch.setattr(robotctl, "cmd_" + command.replace("-", "_"), lambda cfg, args: 42)
    assert robotctl.main([command, "--robot", "unused.yaml", *args]) == 42

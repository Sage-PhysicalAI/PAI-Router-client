"""CPU tests of Quanta per-subtask process execution; no vendor SDK or ROS."""
from dataclasses import replace
import io
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import numpy as np
import pytest
import yaml

from vla_maas_protocol import RobotHello
from vla_maas_robot import robotctl
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import RobotState
from vla_maas_robot import task_processes as tp


@pytest.fixture
def profiles(tmp_path):
    cfg = {"robot_id": "quanta-test", "gateway": {"url": "http://unused", "model": "xr"},
           "driver": {"kind": "quanta_x1_pro_eef", "motion_enabled": True, "native_home": False,
                      "keep_enabled_on_exit": True, "heartbeat_state_file": str(tmp_path / "heartbeat.json"),
                      "sdk_gripper_range": [0, 1.526]}, "cameras": {}}
    for route, kind in (("xr", "quanta_x1_pro_eef"), ("dream", "quanta_x1_pro")):
        data = {**cfg, "driver": {**cfg["driver"], "kind": kind}, "gateway": {**cfg["gateway"], "model": route}}
        if kind == "quanta_x1_pro":
            data["driver"].pop("sdk_gripper_range")
        (tmp_path / f"{route}.yaml").write_text(yaml.safe_dump(data))
    cfg["driver"]["startup_lift_m"] = 0.40
    startup = tmp_path / "startup.yaml"
    startup.write_text(yaml.safe_dump(cfg))
    mapping = tmp_path / "profiles.yaml"
    mapping.write_text(yaml.safe_dump({"models": {"xr": "xr.yaml", "dream": "dream.yaml"}}))
    return load_robot_config(startup), mapping


class Tasks:
    def __init__(self, closed):
        self.closed = closed
        self.results = []
        self.cancelled = []
        self.fallback = None
        self.snapshot = None

    def task(self, state="running"):
        steps = [{"id": "s1", "goal": "Put the white plate on the scale"},
                 {"id": "s2", "goal": "Put the stone in the box"}]
        return {"task_id": "t1", "state": state, "plan_revision": 1,
                "current_subtask_id": "s1" if not self.results else "s2",
                "plan": {"subtasks": steps}, "subtasks": steps,
                "assignments": [{"subtask_id": "s1", "route": "xr"}, {"subtask_id": "s2", "route": "dream"}]}

    def create_task(self, robot_id, embodiment, instruction, *, snapshot, constraints):
        assert self.closed[-1]  # startup driver relinquished control before planning
        assert set(constraints["allowed_models"]) == {"xr", "dream"}
        hello = RobotHello.from_wire(snapshot["robot_hello"])
        assert set(hello.action_spaces) == {"joint_pos", "bimanual_eef_pose"}
        assert {"joint_pos", "bimanual_eef_pose"} <= set(hello.state)
        self.snapshot = snapshot
        self.constraints = constraints
        return self.task()

    def events(self, task_id):
        return {"events": [{"kind": "task.created", "data": {"fallback": self.fallback}}]}

    def result(self, task_id, subtask_id, **result):
        assert self.closed[-1]
        self.results.append(result)
        return self.task("failed" if not result["success"] else "done" if len(self.results) == 2 else "running")

    def cancel(self, task_id, reason):
        self.cancelled.append(reason)
        return self.task("cancelled")


def harness(monkeypatch):
    opened, closed, prepared, children = [], [], [], []

    def open_driver(cfg, stack):
        opened.append(cfg)
        index = len(closed)
        closed.append(False)
        state = RobotState(0, np.zeros(12), gripper=np.zeros(2),
                           bimanual_eef_pose=np.tile([0., 0., 0., 0., 0., 0., 1.], 2))

        def prepare(stop):
            assert cfg.driver["motion_enabled"]
            prepared.append(cfg.driver["startup_lift_m"])
            state.bimanual_eef_pose[2] = 0.4
            return True

        driver = SimpleNamespace(read_state=lambda: state, prepare_run=prepare,
                                 spec=tp.make_driver(cfg.driver).spec)
        stack.callback(lambda: closed.__setitem__(index, True))
        return driver, {}, {}

    def child(profile, route, goal, **kwargs):
        assert all(closed), "another driver is still open when the next child starts"
        children.append({"route": route, **kwargs})
        return {"task_id": kwargs["task_id"], "subtask_id": kwargs["subtask_id"], "model": route,
                "commands_sent": 0 if kwargs["mode"] == "dry_run" else 1,
                "client_returncode": 0, "stopped": None, "client_pid": len(children)}

    tasks = Tasks(closed)
    monkeypatch.setattr(robotctl, "_open", open_driver)
    monkeypatch.setattr(tp, "TaskClient", lambda *args, **kw: tasks)
    monkeypatch.setattr(tp, "_run_child", child)
    return SimpleNamespace(opened=opened, closed=closed, prepared=prepared, children=children, tasks=tasks)


def run(cfg, mapping, **kwargs):
    args = dict(execution_profiles=mapping, orchestrator="http://unused", key=None,
                instruction="plate then stone", mode="slow", max_steps=1, max_seconds=0,
                allow_replan=False, stop=threading.Event(), out=lambda _: None)
    args.update(kwargs)
    return tp.run_task_processes(cfg, **args)


def test_task_startup_runs_once_then_serial_children_report_real_labels(monkeypatch, profiles, tmp_path):
    h = harness(monkeypatch)
    cfg, mapping = profiles
    assert run(cfg, mapping, ask_success=lambda: True, output=str(tmp_path / "new" / "results.jsonl")) == 0
    assert h.prepared == [0.40]
    assert h.tasks.snapshot["state"]["bimanual_eef_pose"][2] == 0.4
    assert [c["route"] for c in h.children] == ["xr", "dream"]
    assert [c["subtask_id"] for c in h.children] == ["s1", "s2"]
    assert all(not cfg.driver["motion_enabled"] for cfg in h.opened[1:])
    assert [r["success"] for r in h.tasks.results] == [True, True]
    assert h.tasks.cancelled == []


@pytest.mark.parametrize("plan_only", [False, True])
def test_dry_run_and_plan_only_never_prepare_or_report_success(monkeypatch, profiles, plan_only):
    h = harness(monkeypatch)
    assert run(*profiles, mode="slow" if plan_only else "dry_run", plan_only=plan_only) == 0
    assert h.prepared == [] and all(not cfg.driver["motion_enabled"] for cfg in h.opened)
    assert len(h.children) == (0 if plan_only else 2)
    assert h.tasks.results == [] and len(h.tasks.cancelled) == 1


def test_failed_operator_label_does_not_start_second_client(monkeypatch, profiles):
    h = harness(monkeypatch)
    assert run(*profiles, ask_success=lambda: False) == 1
    assert len(h.children) == 1 and h.tasks.results[0]["success"] is False


def test_planner_fallback_is_cancelled_without_starting_clients(monkeypatch, profiles):
    h = harness(monkeypatch)
    h.tasks.fallback = "planner timeout"
    with pytest.raises(RuntimeError, match="fallback"):
        run(*profiles, plan_only=True)
    assert not h.children and len(h.tasks.cancelled) == 1


@pytest.mark.parametrize("change", [{"startup_lift_m": 0.4}, {"heartbeat_state_file": "elsewhere"},
                                    {"keep_enabled_on_exit": False}])
def test_bad_worker_profile_is_rejected_before_snapshot(monkeypatch, profiles, change):
    cfg, mapping = profiles
    path = mapping.parent / "dream.yaml"
    data = yaml.safe_load(path.read_text())
    data["driver"].update(change)
    path.write_text(yaml.safe_dump(data))
    h = harness(monkeypatch)
    with pytest.raises(ValueError):
        run(cfg, mapping)
    assert not h.opened and not h.children


def test_pinned_models_are_sent_as_constraints_without_changing_capabilities(monkeypatch, profiles):
    h = harness(monkeypatch)
    pins = {"s1": "xr", "s2": "dream"}
    assert run(*profiles, plan_only=True, subtask_models=pins) == 0
    assert h.tasks.constraints["subtask_models"] == pins
    assert not h.prepared and not h.children


def test_unmapped_pin_is_rejected_before_any_hardware(monkeypatch, profiles):
    h = harness(monkeypatch)
    with pytest.raises(ValueError, match="execution profile"):
        run(*profiles, subtask_models={"s1": "other"})
    assert not h.opened


def test_cli_passes_explicit_subtask_models_to_process_runner(monkeypatch, profiles):
    seen = {}

    def runner(cfg, **kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(tp, "run_task_processes", runner)
    cfg, mapping = profiles
    assert robotctl.main(["task", "--robot", str(mapping.parent / "startup.yaml"),
        "--instruction", "plate then stone", "--orchestrator", "http://unused",
        "--execution-profiles", str(mapping), "--plan-only", "--subtask-model", "s1=xr",
        "--subtask-model", "s2=dream"]) == 0
    assert seen["subtask_models"] == {"s1": "xr", "s2": "dream"}
    assert seen["mode"] == "dry_run"


def test_duplicate_pin_is_rejected_before_confirmation(monkeypatch, profiles):
    monkeypatch.setattr(robotctl, "_confirm", lambda *args: pytest.fail("invalid pins must fail before motion"))
    cfg, mapping = profiles
    assert robotctl.main(["task", "--robot", str(mapping.parent / "startup.yaml"),
        "--instruction", "plate then stone", "--orchestrator", "http://unused",
        "--subtask-model", "s1=xr", "--subtask-model", "s1=dream"]) == 2


def test_child_forces_readonly_and_preserves_relative_key_and_task_ids(monkeypatch, tmp_path):
    path = tmp_path / "robot.yaml"
    path.write_text(yaml.safe_dump({"driver": {"motion_enabled": True},
                                   "gateway": {"api_key_file": "tenant.key"},
                                   "control": {"trace_file": str(tmp_path / "missing" / "trace.jsonl")}}))
    seen = []

    class Process:
        pid = 1234

        def __init__(self, command):
            data = yaml.safe_load(Path(command[command.index("--robot") + 1]).read_text())
            seen.append(data)
            assert Path(data["control"]["trace_file"]).parent.is_dir()
            assert "--home-first" not in command
            output = Path(command[command.index("--output") + 1])
            output.write_text(json.dumps({"task_id": "t1", "subtask_id": "s2"}) + "\n")

        def wait(self, timeout):
            return 0

    monkeypatch.setattr(tp.subprocess, "Popen", Process)
    result = tp._run_child(path, "dream", "put stone in box", mode="dry_run", max_steps=1,
                           task_id="t1", subtask_id="s2", stop=threading.Event())
    assert result["client_pid"] == 1234
    assert seen[0]["driver"]["motion_enabled"] is False
    assert seen[0]["gateway"]["api_key_file"] == str(tmp_path / "tenant.key")


def test_stop_signals_current_child_and_waits_for_exit(monkeypatch, tmp_path):
    path = tmp_path / "robot.yaml"
    path.write_text(yaml.safe_dump({"driver": {"motion_enabled": True}, "gateway": {}}))
    stop, signals = threading.Event(), []

    class Process:
        pid = 42

        def __init__(self, command):
            self.output = Path(command[command.index("--output") + 1])
            self.waits = 0

        def wait(self, timeout):
            self.waits += 1
            if self.waits == 1:
                stop.set()
                raise tp.subprocess.TimeoutExpired("robotctl", timeout)
            assert signals == [tp.signal.SIGINT]
            self.output.write_text(json.dumps({"task_id": "t1", "subtask_id": "s1"}) + "\n")
            return 0

        def send_signal(self, value):
            signals.append(value)

    monkeypatch.setattr(tp.subprocess, "Popen", Process)
    result = tp._run_child(path, "xr", "goal", mode="slow", max_steps=1,
                          task_id="t1", subtask_id="s1", stop=stop)
    assert result["client_pid"] == 42 and stop.is_set()


@pytest.mark.parametrize("line,finished,cancelled", [("\n", True, False), ("other\n", False, False),
                                                   ("", False, True)])
def test_enter_reader_distinguishes_completion_from_closed_stdin(monkeypatch, line, finished, cancelled):
    stream = io.StringIO(line)
    monkeypatch.setattr(tp.sys, "stdin", stream)
    monkeypatch.setattr(tp.select, "select", lambda *args: ([stream], [], []))
    stop = threading.Event()
    assert tp._enter_pressed(stop) is finished
    assert stop.is_set() is cancelled


def test_enter_reader_never_reads_an_unready_terminal(monkeypatch):
    monkeypatch.setattr(tp.select, "select", lambda *args: ([], [], []))
    stop = threading.Event()
    assert tp._enter_pressed(stop) is False and not stop.is_set()


def test_finish_on_enter_requires_operator_result_callback_before_hardware(monkeypatch, profiles):
    h = harness(monkeypatch)
    with pytest.raises(ValueError, match="ask_success"):
        run(*profiles, finish_on_enter=True)
    assert not h.opened and not h.children


@pytest.mark.parametrize("stopped,returncode,finished", [
    ("operator", 0, True), ("operator", 1, False),
    ("safety: stale feedback", 0, False), ("ProtocolError: model_error", 1, False),
])
def test_enter_signals_child_once_and_only_clean_operator_stop_counts_as_finished(
    monkeypatch, tmp_path, stopped, returncode, finished,
):
    path = tmp_path / "robot.yaml"
    path.write_text(yaml.safe_dump({"driver": {"motion_enabled": True}, "gateway": {}}))
    stop, signals, messages, polls = threading.Event(), [], [], []

    def enter(event):
        polls.append(True)
        return True

    class Process:
        pid = 81

        def __init__(self, command, **kwargs):
            assert kwargs == {"stdin": tp.subprocess.DEVNULL}
            self.output = Path(command[command.index("--output") + 1])
            self.waits = 0

        def wait(self, timeout):
            self.waits += 1
            if self.waits < 3:
                raise tp.subprocess.TimeoutExpired("robotctl", timeout)
            assert signals == [tp.signal.SIGINT]
            self.output.write_text(json.dumps({"task_id": "t1", "subtask_id": "s1", "stopped": stopped}) + "\n")
            return returncode

        def send_signal(self, value):
            signals.append(value)

    monkeypatch.setattr(tp.subprocess, "Popen", Process)
    monkeypatch.setattr(tp, "_enter_pressed", enter)
    row = tp._run_child(path, "xr", "goal", mode="live", max_steps=10,
                        task_id="t1", subtask_id="s1", stop=stop, finish_on_enter=True, out=messages.append)
    assert polls == [True] and signals == [tp.signal.SIGINT]
    assert not stop.is_set() and row["manual_finish_requested"] is True
    assert row["operator_finished_subtask"] is finished
    assert row["stopped"] == stopped
    assert sum("Finish requested" in message for message in messages) == 1


def test_manual_subtasks_exit_before_confirmation_and_result_then_advance(monkeypatch, profiles):
    real_run_child = tp._run_child
    h = harness(monkeypatch)
    monkeypatch.setattr(tp, "_run_child", real_run_child)
    processes, confirmed = [], []
    monkeypatch.setattr(tp, "_enter_pressed", lambda stop: True)

    class Process:
        def __init__(self, command, **kwargs):
            assert all(h.closed), "startup/snapshot hardware must close before a child starts"
            assert all(p.exited for p in processes), "previous child must exit before another starts"
            self.pid = 100 + len(processes)
            self.sid = command[command.index("--subtask-id") + 1]
            self.output = Path(command[command.index("--output") + 1])
            self.signals, self.waits, self.exited = [], 0, False
            processes.append(self)

        def wait(self, timeout):
            self.waits += 1
            if self.waits < 3:
                raise tp.subprocess.TimeoutExpired("robotctl", timeout)
            assert self.signals == [tp.signal.SIGINT]
            self.exited = True
            self.output.write_text(json.dumps({"task_id": "t1", "subtask_id": self.sid,
                "commands_sent": 1, "stopped": "operator"}) + "\n")
            return 0

        def send_signal(self, value):
            self.signals.append(value)

    def ask_success():
        assert all(p.exited for p in processes), "confirmation must wait for child cleanup"
        assert len(h.tasks.results) == len(confirmed), "no result before explicit confirmation"
        confirmed.append(processes[-1].sid)
        return True

    monkeypatch.setattr(tp.subprocess, "Popen", Process)
    assert run(*profiles, finish_on_enter=True, ask_success=ask_success) == 0
    assert confirmed == ["s1", "s2"]
    assert [r["success"] for r in h.tasks.results] == [True, True]
    assert all(r["metrics"]["stopped"] == "operator" for r in h.tasks.results)
    assert all(r["metrics"]["operator_finished_subtask"] for r in h.tasks.results)
    assert not h.tasks.cancelled


@pytest.mark.parametrize("stopped,returncode,requested", [
    ("operator", 0, False), ("safety: stale feedback", 0, True),
    ("ProtocolError: model_error", 1, True), ("operator", 1, True),
])
def test_finish_option_never_promotes_external_stops_or_errors(monkeypatch, profiles, stopped, returncode, requested):
    h = harness(monkeypatch)

    def child(*args, **kwargs):
        h.children.append(kwargs)
        return {"client_returncode": returncode, "stopped": stopped,
                "manual_finish_requested": requested, "operator_finished_subtask": requested}

    monkeypatch.setattr(tp, "_run_child", child)
    assert run(*profiles, finish_on_enter=True,
               ask_success=lambda: pytest.fail("failed children must not be labelled successful")) == 1
    assert len(h.children) == 1 and h.tasks.results[0]["success"] is False


def test_global_stop_overrides_enter_and_cancels_without_success_label(monkeypatch, profiles):
    h = harness(monkeypatch)

    def child(*args, **kwargs):
        h.children.append(kwargs)
        kwargs["stop"].set()
        return {"client_returncode": 0, "stopped": "operator",
                "manual_finish_requested": True, "operator_finished_subtask": True}

    monkeypatch.setattr(tp, "_run_child", child)
    assert run(*profiles, finish_on_enter=True,
               ask_success=lambda: pytest.fail("Ctrl+C must cancel the task")) == 1
    assert len(h.children) == 1 and h.tasks.results == []
    assert h.tasks.cancelled == ["client stopped"]


def test_dry_run_with_finish_option_never_confirms_or_reports_success(monkeypatch, profiles):
    h = harness(monkeypatch)
    assert run(*profiles, mode="dry_run", finish_on_enter=True,
               ask_success=lambda: pytest.fail("dry_run cannot report physical success")) == 0
    assert len(h.children) == 2 and h.tasks.results == []
    assert all(child["mode"] == "dry_run" for child in h.children)
    assert h.tasks.cancelled == ["dry-run verification; no task success reported"]


def test_dry_run_child_does_not_listen_for_enter(monkeypatch, tmp_path):
    path = tmp_path / "robot.yaml"
    path.write_text(yaml.safe_dump({"driver": {"motion_enabled": True}, "gateway": {}}))

    class Process:
        pid = 82

        def __init__(self, command):
            # No stdin override: dry_run has no live finishing keyboard interaction.
            self.output = Path(command[command.index("--output") + 1])

        def wait(self, timeout):
            self.output.write_text(json.dumps({"task_id": "t1", "subtask_id": "s1", "stopped": None,
                                              "commands_sent": 0}) + "\n")
            return 0

    monkeypatch.setattr(tp.subprocess, "Popen", Process)
    monkeypatch.setattr(tp, "_enter_pressed", lambda *_: pytest.fail("dry_run must not read the keyboard"))
    row = tp._run_child(path, "xr", "goal", mode="dry_run", max_steps=1,
                        task_id="t1", subtask_id="s1", stop=threading.Event(), finish_on_enter=True)
    assert row["commands_sent"] == 0 and row["operator_finished_subtask"] is False
    assert row["manual_finish_requested"] is False


def test_closed_stdin_stops_child_without_marking_manual_completion(monkeypatch, tmp_path):
    path = tmp_path / "robot.yaml"
    path.write_text(yaml.safe_dump({"driver": {"motion_enabled": True}, "gateway": {}}))
    stop, signals = threading.Event(), []
    stream = io.StringIO("")
    monkeypatch.setattr(tp.sys, "stdin", stream)
    monkeypatch.setattr(tp.select, "select", lambda *args: ([stream], [], []))

    class Process:
        pid = 83

        def __init__(self, command, **kwargs):
            self.output = Path(command[command.index("--output") + 1])
            self.waits = 0

        def wait(self, timeout):
            self.waits += 1
            if self.waits == 1:
                raise tp.subprocess.TimeoutExpired("robotctl", timeout)
            assert signals == [tp.signal.SIGINT] and stop.is_set()
            self.output.write_text(json.dumps({"task_id": "t1", "subtask_id": "s1", "stopped": "operator"}) + "\n")
            return 0

        def send_signal(self, value):
            signals.append(value)

    monkeypatch.setattr(tp.subprocess, "Popen", Process)
    row = tp._run_child(path, "xr", "goal", mode="live", max_steps=10,
                        task_id="t1", subtask_id="s1", stop=stop, finish_on_enter=True, out=lambda _: None)
    assert stop.is_set() and row["manual_finish_requested"] is False
    assert row["operator_finished_subtask"] is False

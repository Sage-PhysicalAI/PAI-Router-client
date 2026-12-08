# SPDX-License-Identifier: MIT
"""Optional Quanta subprocess execution for the existing ``robotctl task`` entry.

Only the task entry plans/reports results. Each subtask launches an ordinary
``robotctl run`` process with its own native driver, cameras and policy session.
The previous process must fully exit before another one starts. The normal
Quanta exit keeper, configured with one common state file, preserves the lease.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np
import yaml

from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import make_driver
from vla_maas_robot.recorder import EpisodeRecorder, NullRecorder
from vla_maas_robot.safety import SafetyFilter
from vla_maas_robot.task import TaskClient


def load_execution_profiles(path, cfg):
    """Validate the physical rig/credential/lease, then build a planning-only union spec."""
    path = Path(path).resolve()
    data = yaml.safe_load(path.read_text()) or {}
    models = data.get("models")
    if not isinstance(models, dict) or not models:
        raise ValueError("execution profiles must contain a nonempty models: {route: robot.yaml} map")
    if cfg.driver.get("kind") != "quanta_x1_pro_eef":
        raise ValueError("the startup/snapshot robot must use quanta_x1_pro_eef")
    reference = make_driver(cfg.driver).spec  # constructors do not connect to hardware
    common = cfg.driver.get("heartbeat_state_file")
    if not common or not cfg.driver.get("keep_enabled_on_exit"):
        raise ValueError("the startup profile must preserve a shared heartbeat_state_file")
    common = Path(common).expanduser().resolve()
    routes, modes = {}, set()
    for route, filename in models.items():
        if not isinstance(route, str) or not isinstance(filename, str):
            raise ValueError("model routes and profile filenames must be strings")
        profile_path = (path.parent / Path(filename).expanduser()).resolve()
        profile = load_robot_config(profile_path)
        options = profile.driver
        if options.get("kind") not in ("quanta_x1_pro", "quanta_x1_pro_eef"):
            raise ValueError(f"{route}: use a native Quanta pose or joint profile")
        if profile.robot_id != cfg.robot_id or profile.gateway.url.rstrip("/") != cfg.gateway.url.rstrip("/"):
            raise ValueError(f"{route}: profile robot_id and gateway must match the startup profile")
        if profile.gateway.api_key != cfg.gateway.api_key:
            raise ValueError(f"{route}: profile must resolve the same MaaS tenant credential")
        if not options.get("keep_enabled_on_exit") or options.get("native_home", True):
            raise ValueError(f"{route}: set keep_enabled_on_exit: true and native_home: false")
        if options.get("startup_lift_m") is not None:
            raise ValueError(f"{route}: workers must omit startup_lift_m; startup runs once in the task entry")
        if not options.get("heartbeat_state_file") or Path(options["heartbeat_state_file"]).expanduser().resolve() != common:
            raise ValueError(f"{route}: workers must share the startup heartbeat_state_file")
        spec = make_driver(options).spec
        if (spec.embodiment != reference.embodiment or spec.dof != reference.dof
                or spec.gripper_channels != reference.gripper_channels
                or spec.gripper_range != reference.gripper_range
                or not np.array_equal(spec.joint_limits, reference.joint_limits)):
            raise ValueError(f"{route}: profiles disagree about the physical robot contract")
        modes.update(spec.modes)
        routes[route] = profile_path
    # Used for planner compatibility filtering only, never for sending commands.
    union = replace(reference, modes=tuple(sorted(modes)), advertise_joint_state=True)
    return routes, union


def _enter_pressed(stop):
    """Poll a canonical terminal line; losing stdin cancels rather than completes a task."""
    try:
        if not select.select([sys.stdin], [], [], 0)[0]:
            return False
        line = sys.stdin.readline()
    except (OSError, TypeError, ValueError):
        stop.set()
        return False
    if line == "":
        stop.set()
        return False
    return not line.strip()


def _run_child(profile_path, route, goal, *, mode, max_steps, task_id, subtask_id, stop,
               finish_on_enter=False, out=print):
    """Run the existing CLI, inheriting console output and waiting for complete exit."""
    if stop.is_set():
        raise InterruptedError("task stopped before starting the next client")
    data = yaml.safe_load(profile_path.read_text())
    if mode != "dry_run" and data["driver"].get("motion_enabled") is not True:
        raise ValueError(f"{route}: the worker profile has motion_enabled: false")
    # Both drivers must be strictly read-only in dry_run, including connect().
    data["driver"]["motion_enabled"] = mode != "dry_run"
    data["gateway"]["model"] = route
    key_file = data["gateway"].get("api_key_file")
    if key_file:
        data["gateway"]["api_key_file"] = str((profile_path.parent / Path(key_file).expanduser()).resolve())
    trace_file = (data.get("control") or {}).get("trace_file")
    if trace_file:
        trace = Path(trace_file).expanduser().resolve()
        trace.parent.mkdir(parents=True, exist_ok=True)
        data["control"]["trace_file"] = str(trace)
    with tempfile.TemporaryDirectory(prefix="quanta-subtask-") as directory:
        directory = Path(directory)
        robot, output = directory / "robot.yaml", directory / "episode.jsonl"
        robot.write_text(yaml.safe_dump(data, sort_keys=False))
        robot.chmod(0o600)
        command = [sys.executable, "-m", "vla_maas_robot.robotctl", "run", "--robot", str(robot),
                   "--instruction", goal, "--mode", mode, "--episodes", "1", "--max-steps", str(max_steps),
                   "--task-id", task_id, "--subtask-id", subtask_id, "--output", str(output), "--yes"]
        manual_active = finish_on_enter and mode != "dry_run"
        process = subprocess.Popen(command, **({"stdin": subprocess.DEVNULL} if manual_active else {}))
        interrupted = False
        manual_finish_requested = False
        if manual_active:
            out(f"[{subtask_id}] Press Enter to finish this subtask, then confirm its success. "
                "Ctrl+C cancels the entire task.")
        while True:
            try:
                code = process.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if not interrupted:
                    if not stop.is_set() and manual_active and _enter_pressed(stop):
                        manual_finish_requested = not stop.is_set()
                    if not stop.is_set() and not manual_finish_requested:
                        continue
                    try:
                        process.send_signal(signal.SIGINT)
                    except ProcessLookupError:
                        pass
                    interrupted = True
                    if manual_finish_requested:
                        out(f"[{subtask_id}] Finish requested; waiting for the client to hold and exit.")
        # Never SIGKILL a Quanta child: it may be draining a vendor RPC.
        if not output.exists():
            raise RuntimeError(f"client exited {code} without an episode summary; see the preceding client output")
        rows = [json.loads(line) for line in output.read_text().splitlines() if line.strip()]
        if not rows:
            raise RuntimeError(f"client exited {code} without an episode summary; see the preceding client output")
        if len(rows) != 1 or rows[0].get("task_id") != task_id or rows[0].get("subtask_id") != subtask_id:
            raise RuntimeError("client returned an unexpected task/episode summary")
        result = {**rows[0], "client_returncode": code, "client_pid": process.pid}
        if finish_on_enter:
            result.update(manual_finish_requested=manual_finish_requested,
                          operator_finished_subtask=bool(manual_finish_requested and not stop.is_set()
                                                         and code == 0 and rows[0].get("stopped") == "operator"))
        return result


def run_task_processes(cfg, *, execution_profiles, plan_only=False, orchestrator, key, instruction,
                       mode, max_steps, max_seconds, allow_replan, stop, out=print, ask_success=None,
                       output=None, record=None, record_frames=False, model_pool="all", subtask_models=None,
                       finish_on_enter=False):
    from vla_maas_robot.robotctl import _open, _task_snapshot, _task_state

    if finish_on_enter and ask_success is None:
        raise ValueError("finish_on_enter requires an ask_success callback")
    routes, union = load_execution_profiles(execution_profiles, cfg)
    if set((subtask_models or {}).values()) - set(routes):
        raise ValueError("every pinned model must have an execution profile")
    if plan_only:
        mode = "dry_run"
    if mode != "dry_run" and cfg.driver.get("motion_enabled") is not True:
        raise ValueError("the startup profile has motion_enabled: false")
    client = TaskClient(orchestrator, key, timeout_s=120)
    task = None
    timer = None
    recorder = EpisodeRecorder(record, include_frames=record_frames) if record else NullRecorder()
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
    sink = Path(output).open("a") if output else None

    def emit(value):
        text = json.dumps(value)
        out(text)
        if sink:
            sink.write(text + "\n")
            sink.flush()

    def snapshot(initial=False):
        options = dict(cfg.driver, motion_enabled=(initial and mode != "dry_run"))
        current = replace(cfg, driver=options, cameras=cfg.cameras if initial else {},
                          sensors=cfg.sensors if initial else {})
        with ExitStack() as stack:
            driver, cameras, sensors = _open(current, stack)
            if initial and mode != "dry_run":
                SafetyFilter(driver.spec, cfg.safety, cfg.control.control_hz or 10).check_state(driver.read_state())
                if not driver.prepare_run(stop):
                    raise InterruptedError("startup stopped")
            if stop.is_set():
                raise InterruptedError("task stopped")
            result = _task_snapshot(driver, cameras, sensors, out) if initial else {"state": _task_state(driver)}
            if initial:
                result["robot_hello"] = RobotAdapter(union, list(cameras), cfg.calibration).hello(
                    cfg.robot_id, jpeg=cfg.control.jpeg_quality is not None).to_wire()
            return result
        # SDK/ROS/cameras close before planning or starting any child.

    try:
        if max_seconds > 0:
            timer = threading.Timer(max_seconds, stop.set)
            timer.daemon = True
            timer.start()
        initial = snapshot(initial=True)
        task = client.create_task(cfg.robot_id, union.embodiment, instruction, snapshot=initial,
            constraints={"max_seconds": max_seconds, "allow_replan": allow_replan,
                         "model_pool": model_pool, "allowed_models": list(routes),
                         **({"subtask_models": subtask_models} if subtask_models else {})})
        events = client.events(task["task_id"])
        created = next((event for event in events.get("events", []) if event["kind"] == "task.created"), {})
        fallback = (created.get("data") or {}).get("fallback")
        if fallback:
            raise RuntimeError("planner returned a fallback plan; inspect the task events before running the robot")
        recorder.plan(task_id=task["task_id"], instruction=instruction,
                      plan=task.get("plan") or {}, assignments=task.get("assignments") or [])
        emit({"task_id": task["task_id"], "plan": task["plan"], "assignments": task["assignments"],
              "execution": "sequential_processes", "planner_fallback": False, "mode": mode})
        if plan_only:
            return 0
        # Dry runs inspect every planned subtask without fabricating successful
        # task results or contaminating the server's model-quality memory.
        shadow = iter(task.get("subtasks") or task["plan"]["subtasks"]) if mode == "dry_run" else None
        while task["state"] not in ("done", "failed", "cancelled") and not stop.is_set():
            subtasks = task.get("subtasks") or task["plan"]["subtasks"]
            if shadow is not None:
                subtask = next(shadow, None)
                if subtask is None:
                    emit({"task_id": task["task_id"], "state": "dry_run_complete", "success_reported": False})
                    return 0
            else:
                subtask = next((s for s in subtasks if s["id"] == task.get("current_subtask_id")), None)
            if subtask is None:
                raise RuntimeError("the task has no executable current subtask")
            assignment = next(a for a in task["assignments"] if a["subtask_id"] == subtask["id"])
            route = assignment["route"]
            if route not in routes:
                raise RuntimeError(f"the planner selected an unmapped route: {route}")
            out(f"[{subtask['id']}] {subtask['goal']} route={route}; starting a separate client")
            recorder.boundary(task_id=task["task_id"], subtask_id=subtask["id"], route=route,
                              plan_revision=task["plan_revision"], state=snapshot()["state"])
            started = time.monotonic()
            row = _run_child(routes[route], route, subtask["goal"], mode=mode, max_steps=max_steps,
                             task_id=task["task_id"], subtask_id=subtask["id"], stop=stop,
                             **({"finish_on_enter": True, "out": out} if finish_on_enter else {}))
            seconds = time.monotonic() - started
            if mode == "dry_run":
                if row.get("commands_sent") != 0 or row.get("client_returncode") or row.get("stopped"):
                    raise RuntimeError("the read-only client did not complete cleanly")
                emit({**row, "success": None, "success_reported": False})
                continue
            if stop.is_set():
                break
            operator_finished = (finish_on_enter and row.get("manual_finish_requested")
                                 and row.get("operator_finished_subtask") and row.get("stopped") == "operator")
            success = not row.get("client_returncode") and (row.get("stopped") is None or operator_finished)
            if success and ask_success is not None:
                success = bool(ask_success())
            if stop.is_set():
                break
            task = client.result(task["task_id"], subtask["id"], success=success, seconds=seconds,
                metrics=row, final_snapshot=snapshot(),
                **({} if success else {"error": "client stopped or operator reported failure", "failure_kind": "incomplete"}))
            recorder.result(task_id=task["task_id"], subtask_id=subtask["id"], success=success,
                            seconds=seconds, metrics=row)
            emit({**row, "success": success, "task_state": task["state"]})
        emit({"task_id": task["task_id"], "state": task["state"], "stopped": stop.is_set()})
        return 0 if task["state"] == "done" and not stop.is_set() else 1
    finally:
        if timer:
            timer.cancel()
        if task and task.get("state") not in ("done", "failed", "cancelled"):
            reason = "plan-only inspection" if plan_only else (
                "dry-run verification; no task success reported" if mode == "dry_run" else "client stopped")
            try:
                cancelled = client.cancel(task["task_id"], reason)
                out(json.dumps({"task_id": task["task_id"], "state": cancelled["state"], "reason": reason}))
            except Exception as exc:
                out(f"could not cancel task: {exc}")
        recorder.close()
        if sink:
            sink.close()

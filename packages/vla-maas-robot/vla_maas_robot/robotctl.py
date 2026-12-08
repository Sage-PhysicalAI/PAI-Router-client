# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""``robotctl``: set up, check, run and home one robot against the VLA MaaS.

    robotctl detect                                   # arm and cameras on this PC; moves nothing
    robotctl sdk [--driver arx] [--install]           # vendor SDK status / pip install
    robotctl login  --gateway wss://gw.baigong.shlab.org.cn [--key-env VLA_MAAS_API_KEY]   # check and store this robot's key
    robotctl whoami --gateway wss://gw.baigong.shlab.org.cn  # tenant, key, robot binding and models of the key in use
    robotctl models --gateway ws://host:9000 [--embodiment arx] [--model pi05_arx]
    robotctl init --out robots/me.yaml --gateway ws://host:9000 --model pi05_arx
    robotctl ui   [--robot robots/me.yaml]            # local setup and run console in the browser
    robotctl check --robot robots/mock.yaml
    robotctl run   --robot robots/mock.yaml --instruction "pick up the red cube" --mode dry_run
    robotctl task  --robot robots/mock.yaml --instruction "pick the tube, place it on the rack" \
                   --orchestrator http://maas-host:8810
    robotctl home  --robot robots/mock.yaml --yes
    robotctl record-home --robot quanta-wallx-eef-slow.yaml
    robotctl plugins                                  # driver / camera / sensor kinds and where they come from
    robotctl selftest --robot robots/me.yaml [--command]   # conformance checks on the hardware; no gateway
    robotctl scaffold --name myarm --out ./maas-myarm # a plugin package for a new arm
    robotctl mock-gateway --image front:224x224       # an offline gateway that holds the pose

``run`` defaults to the robot file's ``safety.start_mode`` (``dry_run`` unless
set). ``slow`` and ``live`` ask for confirmation unless ``--yes`` is given.
``run --home-first`` homes the arm in the run's own process before the first
episode; use it on arms that de-energize when a command process exits (ARX X5),
where a separate ``robotctl home`` loses the pose on exit. Ctrl+C holds the arm
and ends the run.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Callable

import numpy as np
from vla_maas_protocol import ProtocolError
from websockets.exceptions import ConnectionClosed, InvalidStatus

from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.cameras import Camera, make_camera
from vla_maas_robot.catalog import Catalog, CatalogError
from vla_maas_robot.client import CLOSE_KEY_REVOKED, GatewayRefused, PolicyClient
from vla_maas_robot.config import RobotConfig, load_robot_config
from vla_maas_robot.credentials import credentials_path, forget_key, gateway_id, resolve_key, save_key
from vla_maas_robot.detect import detect, match_cameras
from vla_maas_robot.driver import RobotDriver, make_driver
from vla_maas_robot.loop import ControlLoop
from vla_maas_robot.profile import make_profile, write_profile
from vla_maas_robot.recorder import EpisodeRecorder, NullRecorder
from vla_maas_robot.safety import MODES, SafetyFilter
from vla_maas_robot.sdks import SDKS, sdk_status
from vla_maas_robot.sensors import Sensor, make_sensor
from vla_maas_robot.sensors import layout as sensor_layout
from vla_maas_robot.task import TaskClient, TaskError

Out = Callable[[str], None]

_GATEWAY_HINTS = {
    400: "robot_id is missing or invalid in the gateway URL",
    401: "key invalid, revoked or expired, or robot_id does not match the key's binding",
    403: "key not allowed for this model or robot_id, or the tenant is suspended",
    404: "unknown model route, or the route has no /act adapter (model card); run `robotctl models --gateway <url>`",
    429: "tenant concurrency or monthly request quota exhausted",
    503: "no live backend behind the route, or keys not loaded yet; retry or contact the platform operator",
}


def _gateway_rejection(exc: InvalidStatus) -> str:
    """A readable message for an HTTP rejection before the WebSocket handshake."""
    response = exc.response
    status = int(response.status_code)
    body = response.body or b""
    try:
        parsed = json.loads(body)
        detail = parsed.get("error") if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        detail = body.decode("utf-8", "replace").strip() if isinstance(body, (bytes, bytearray)) else str(body)
    message = f"gateway rejected the connection: HTTP {status}"
    if detail:
        message += f" ({detail})"
    if status in _GATEWAY_HINTS:
        message += f"\n  {_GATEWAY_HINTS[status]}"
    return message


def _open(cfg: RobotConfig, stack: ExitStack) -> tuple[RobotDriver, dict[str, Camera], dict[str, Sensor]]:
    driver = make_driver(cfg.driver)
    driver.connect()
    stack.callback(driver.close)
    cameras = {}
    for role, cam_cfg in cfg.cameras.items():
        cam = make_camera(cam_cfg)
        cam.start()
        stack.callback(cam.stop)
        cameras[role] = cam
    sensors = {}
    for name, sensor_cfg in cfg.sensors.items():
        sensor = make_sensor(sensor_cfg)
        sensor.start()
        stack.callback(sensor.stop)
        sensors[name] = sensor
    return driver, cameras, sensors


def _connect(cfg: RobotConfig, adapter: RobotAdapter, stack: ExitStack, model: str | None = None) -> PolicyClient:
    client = PolicyClient(
        cfg.gateway.url,
        model or cfg.gateway.model,
        cfg.robot_id,
        cfg.gateway.api_key,
        embodiment=adapter.spec.embodiment,
        request_timeout_s=cfg.gateway.request_timeout_s,
    )
    server = client.connect(adapter.hello(cfg.robot_id, jpeg=cfg.control.jpeg_quality is not None))
    stack.callback(client.close)
    adapter.configure(server)
    return client


def check_robot(cfg: RobotConfig, out: Out = print) -> int:
    """Driver, cameras, SDK and the gateway handshake; never moves the arm. 0 = ready."""
    kind = cfg.driver.get("kind", "")
    sdk = sdk_status(kind, cfg.driver)
    if sdk["known"] and not sdk["ready"]:
        out(f"sdk {kind}: " + "; ".join(sdk["problems"]))
        if sdk["install"]:
            out("  install: " + shlex.join(sdk["install"]))
    with ExitStack() as stack:
        driver, cameras, sensors = _open(cfg, stack)
        state = driver.read_state()
        joints = state.joint_pos.round(3).tolist()
        out(f"driver ok: {driver.spec.embodiment}, dof={driver.spec.dof}, joint_pos={joints}")
        for role, cam in cameras.items():
            _, frame = cam.read()
            out(f"camera {role}: {frame.shape[1]}x{frame.shape[0]}")
        for name, sensor in sensors.items():
            _, values = sensor.read()
            out(f"sensor {name}: " + ", ".join(f"{ch}{list(v.shape)}" for ch, v in values.items()))
        adapter = RobotAdapter(driver.spec, list(cameras), cfg.calibration, sensors=sensor_layout(sensors))
        try:
            client = _connect(cfg, adapter, stack)
        except ProtocolError as exc:
            out(f"gateway rejected this robot for {cfg.gateway.model!r}: {exc}")
            return 2
        except GatewayRefused as exc:
            out(str(exc))
            return 2
        except InvalidStatus as exc:
            out(_gateway_rejection(exc))
            return 2
        except (OSError, TimeoutError) as exc:
            out(f"cannot reach the gateway at {cfg.gateway.url}: {exc}")
            return 2
        s = client.server
        out(f"gateway ok: model={s.model} protocol={s.protocol} session={client.session_id}")
        out(f"  serving revision={client.ready.get('revision')} checkpoint={client.ready.get('checkpoint')}")
        out(f"  requires images={s.requires.images} state={s.requires.state}")
        out(f"  provides space={s.provides.space} horizon={s.provides.horizon} control_hz={s.provides.control_hz}")
        roles = match_cameras(list(s.requires.images), list(cameras))
        if roles["unused"]:
            out(f"  cameras not used by this model: {roles['unused']}")
    return 0


def cmd_check(cfg: RobotConfig, _: argparse.Namespace) -> int:
    return check_robot(cfg)


def _confirm(mode: str, assume_yes: bool) -> bool:
    if mode == "dry_run" or assume_yes:
        return True
    reply = input(f"About to move the arm in {mode!r} mode. Clear the workspace, keep the e-stop at hand. Type yes: ")
    return reply.strip().lower() == "yes"


def run_robot(
    cfg: RobotConfig,
    *,
    mode: str,
    instruction: str,
    episodes: int = 1,
    max_steps: int = 600,
    stop: threading.Event,
    out: Out = print,
    ask_success: Callable[[], bool] | None = None,
    output: str | None = None,
    home_first: bool = False,
    task_id: str | None = None,
    subtask_id: str | None = None,
) -> int:
    """Run ``episodes`` in ``mode``; confirmation is the caller's job. One JSON line per episode.

    ``home_first`` moves the arm to ``home_joints`` before the first episode, in this
    process: on arms whose motors de-energize when a command process exits (the ARX X5's
    vendor stack disables them in its destructor), a separate ``robotctl home`` loses the
    pose again on exit, so homing must share the episode's process. Homing is motion at
    the driver's homing speed and bypasses the safety step limit; it is refused in
    ``dry_run``, which never moves the arm."""
    failed = False
    if home_first and mode == "dry_run":
        out("refused: --home-first homes the arm, which is motion; dry_run never moves the arm (use --mode slow)")
        return 1
    with ExitStack() as stack:
        sink = Path(output).open("a") if output else None
        if sink:
            stack.callback(sink.close)
        driver, cameras, sensors = _open(cfg, stack)
        prepared = False
        if home_first:
            driver.validate_home()
            if not driver.prepare_run(stop):
                out("startup stopped by operator")
                return 0
            prepared = True
            out(f"homing {cfg.robot_id} to the configured home pose first (driver homing speed; bypasses the safety step limit)")
            if not driver.home_with_stop(stop):
                out("home stopped by operator")
                return 0
            out(f"home reached: joint_pos={driver.read_state().joint_pos.round(3).tolist()}")
        if stop.is_set():
            out("stopped by operator")
            return 0
        adapter = RobotAdapter(driver.spec, list(cameras), cfg.calibration, sensors=sensor_layout(sensors))
        try:
            client = _connect(cfg, adapter, stack)
        except ProtocolError as exc:
            out(f"gateway rejected this robot for {cfg.gateway.model!r}: {exc}")
            return 2
        except InvalidStatus as exc:
            out(_gateway_rejection(exc))
            return 2
        except (OSError, TimeoutError) as exc:
            out(f"cannot reach the gateway at {cfg.gateway.url}: {exc}")
            return 2
        loop_hz = cfg.control.control_hz or client.server.provides.control_hz
        safety = SafetyFilter(driver.spec, cfg.safety, loop_hz)
        safety.mode = mode
        loop = ControlLoop(driver, cameras, adapter, safety, client, cfg.control, sensors=sensors)
        if mode != "dry_run":
            safety.check_state(driver.read_state())
            if not prepared and not driver.prepare_run(stop):
                out("startup stopped by operator")
                return 0
        out(
            f"{cfg.robot_id} -> {client.server.model} at {loop.control_hz:g} Hz, mode={mode}, "
            f"session={client.session_id} revision={client.ready.get('revision')}"
        )
        for episode in range(episodes):
            if stop.is_set():
                break
            context = {"task_id": task_id, "subtask_id": subtask_id} if task_id is not None else {}
            stats = loop.run_episode(instruction, max_steps, stop, **context)
            success = None
            if ask_success is not None and not stop.is_set():
                success = ask_success()
                client.episode_result(success, **context)
            line = {
                "robot_id": cfg.robot_id,
                "model": client.server.model,
                "session_id": client.session_id,
                "revision": client.ready.get("revision"),
                "checkpoint": client.ready.get("checkpoint"),
                "mode": mode,
                "episode": episode,
                "success": success,
                **context,
                **stats.summary(),
                "safety": {
                    "clamped": safety.stats.clamped,
                    "worst_streak": safety.stats.worst_streak,
                    "reasons": safety.stats.reasons,
                },
            }
            out(json.dumps(line))
            if sink:
                sink.write(json.dumps(line) + "\n")
                sink.flush()
            failed |= bool(stats.stopped and stats.stopped != "operator")
    return 1 if failed else 0


def cmd_run(cfg: RobotConfig, args: argparse.Namespace) -> int:
    task_id, subtask_id = getattr(args, "task_id", None), getattr(args, "subtask_id", None)
    if bool(task_id) != bool(subtask_id):
        print("pass --task-id and --subtask-id together", file=sys.stderr)
        return 2
    mode = args.mode or cfg.safety.start_mode
    if mode != "dry_run" and cfg.driver.get("startup_lift_m") is not None:
        print(f"Startup will move the lift to {cfg.driver['startup_lift_m']:g} m before policy inference.")
    if not _confirm(mode, args.yes):
        print("aborted")
        return 1
    stop = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        return run_robot(
            cfg,
            mode=mode,
            instruction=args.instruction,
            episodes=args.episodes,
            max_steps=args.max_steps,
            stop=stop,
            ask_success=(lambda: input("success? [y/N] ").strip().lower() == "y") if args.ask_success else None,
            output=args.output,
            home_first=args.home_first,
            task_id=task_id,
            subtask_id=subtask_id,
        )
    finally:
        signal.signal(signal.SIGINT, previous)


def _jsonable(value):
    if isinstance(value, np.ndarray):
        return value.round(6).tolist()
    if isinstance(value, (np.floating, np.integer, np.bool_)):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _task_state(driver: RobotDriver) -> dict:
    state = driver.read_state()
    return {
        "joint_pos": _jsonable(state.joint_pos),
        **({"joint_vel": _jsonable(state.joint_vel)} if state.joint_vel is not None else {}),
        **({"eef_pose": _jsonable(state.eef_pose)} if state.eef_pose is not None else {}),
        **({"bimanual_eef_pose": _jsonable(state.bimanual_eef_pose)} if state.bimanual_eef_pose is not None else {}),
        **({"gripper": _jsonable(state.gripper)} if state.gripper is not None else {}),
    }


def _task_snapshot(
    driver: RobotDriver, cameras: dict[str, Camera], sensors: dict[str, Sensor], out: Out
) -> dict:
    """A task-boundary snapshot: protocol state, sensors and JPEG camera frames when Pillow is installed."""
    snapshot: dict = {"state": _task_state(driver), "images": {}, "sensors": {}}
    if cameras:
        try:
            from PIL import Image
        except ImportError:
            out("task snapshot: pillow is not installed; sending state only (pip install 'vla-maas-robot[jpeg]')")
            Image = None
        if Image is not None:
            for role, cam in cameras.items():
                _, frame = cam.read()
                buffer = io.BytesIO()
                Image.fromarray(frame).save(buffer, format="JPEG", quality=85)
                snapshot["images"][role] = base64.b64encode(buffer.getvalue()).decode()
    for name, sensor in sensors.items():
        _, values = sensor.read()
        snapshot["sensors"][name] = _jsonable(values)
    return snapshot


def _assignment_for(task: dict, subtask_id: str | None) -> dict | None:
    if not subtask_id:
        return None
    return next((a for a in task.get("assignments") or [] if a.get("subtask_id") == subtask_id), None)


def _subtask_for(task: dict, subtask_id: str | None) -> dict | None:
    if not subtask_id:
        return None
    return next((s for s in task.get("subtasks") or [] if s.get("id") == subtask_id), None)


def run_task(
    cfg: RobotConfig,
    *,
    orchestrator: str,
    key: str | None,
    instruction: str,
    mode: str,
    max_steps: int,
    max_seconds: float,
    allow_replan: bool,
    stop: threading.Event,
    out: Out = print,
    ask_success: Callable[[], bool] | None = None,
    output: str | None = None,
    record: str | None = None,
    record_frames: bool = False,
    model_pool: str = "all",
    subtask_models: dict[str, str] | None = None,
) -> int:
    """Plan and execute one task over several subtasks; one JSON line per subtask and a final summary.

    One gateway WebSocket lasts for the task. Every subtask selects its assigned
    route again and negotiates that model's contract, including repeated routes.
    Motion startup runs once before the initial snapshot; dry_run only reads.
    Success defaults to "the episode ran to completion"; pass ``--ask-success``
    to label physical success per subtask. The operator can stop between ticks
    with Ctrl+C, which cancels the task.
    """
    client = TaskClient(orchestrator, key)
    sink = Path(output).open("a") if output else None
    recorder = EpisodeRecorder(record, include_frames=record_frames) if record else NullRecorder()
    run: dict = {}
    deadline_timer: threading.Timer | None = None
    try:
        with ExitStack() as stack:
            driver, cameras, sensors = _open(cfg, stack)
            if stop.is_set():
                out("startup stopped by operator")
                return 1
            if mode != "dry_run":
                SafetyFilter(driver.spec, cfg.safety, cfg.control.control_hz or 10.0).check_state(driver.read_state())
                if not driver.prepare_run(stop) or stop.is_set():
                    out("startup stopped by operator")
                    return 1
            out(f"task snapshot for {cfg.robot_id} ({len(cameras)} cameras, {len(sensors)} sensors)")
            snapshot = _task_snapshot(driver, cameras, sensors, out)
            capabilities = RobotAdapter(driver.spec, list(cameras), cfg.calibration, sensors=sensor_layout(sensors))
            snapshot["robot_hello"] = capabilities.hello(
                cfg.robot_id, jpeg=cfg.control.jpeg_quality is not None
            ).to_wire()
            try:
                task = client.create_task(
                    cfg.robot_id,
                    driver.spec.embodiment,
                    instruction,
                    snapshot=snapshot,
                    constraints={"max_seconds": max_seconds, "allow_replan": allow_replan, "model_pool": model_pool,
                                 **({"subtask_models": subtask_models} if subtask_models else {})},
                )
            except TaskError as exc:
                out(str(exc))
                return 2
            recorder.plan(
                task_id=task["task_id"],
                instruction=instruction,
                plan=task.get("plan") or {},
                assignments=task.get("assignments") or [],
            )
            out(
                f"task {task['task_id']} planned: {len(task['plan']['subtasks'])} subtasks; "
                f"state={task['state']} revision={task['plan_revision']}"
            )
            out("  " + (task["plan"].get("summary") or instruction))
            first_boundary = True
            policy = None
            deadline_timer = threading.Timer(max_seconds, stop.set) if max_seconds and max_seconds > 0 else None
            if deadline_timer is not None:
                deadline_timer.daemon = True
                deadline_timer.start()

            while task["state"] not in ("done", "failed", "cancelled"):
                if stop.is_set():
                    try:
                        task = client.cancel(task["task_id"], "operator stop or max_seconds")
                    except TaskError as exc:
                        out(str(exc))
                    break
                subtask_id = task.get("current_subtask_id")
                assignment = _assignment_for(task, subtask_id)
                subtask = _subtask_for(task, subtask_id)
                if assignment is None or subtask is None:
                    task = client.get_task(task["task_id"])  # the assignment may have changed
                    assignment = _assignment_for(task, task.get("current_subtask_id"))
                    subtask = _subtask_for(task, task.get("current_subtask_id"))
                    subtask_id = task.get("current_subtask_id")
                if assignment is None or subtask is None:
                    out(f"task {task['task_id']} has no executable subtask in state {task['state']}")
                    return 1
                try:
                    boundary_state = _task_state(driver)
                except Exception:
                    boundary_state = None
                recorder.boundary(
                    task_id=task["task_id"],
                    subtask_id=subtask_id,
                    route=assignment["route"],
                    plan_revision=task["plan_revision"],
                    state=boundary_state,
                    snapshot=snapshot if first_boundary else None,
                    sensors=(snapshot.get("sensors") if first_boundary else None),
                )
                first_boundary = False
                out(
                    f"[{subtask_id}] {subtask['goal']}  "
                    f"route={assignment['route']} mode={mode} ({', '.join(assignment.get('why') or [])})"
                )
                adapter = RobotAdapter(
                    driver.spec, list(cameras), cfg.calibration, sensors=sensor_layout(sensors)
                )
                if policy is None:
                    policy = _connect(cfg, adapter, stack, model=assignment["route"])
                else:
                    server = policy.select_model(
                        assignment["route"], adapter.hello(cfg.robot_id, jpeg=cfg.control.jpeg_quality is not None)
                    )
                    adapter.configure(server)
                loop_hz = cfg.control.control_hz or policy.server.provides.control_hz
                safety = SafetyFilter(driver.spec, cfg.safety, loop_hz)
                safety.mode = mode
                loop = ControlLoop(driver, cameras, adapter, safety, policy, cfg.control, sensors=sensors)
                started = time.monotonic()
                stats = loop.run_episode(
                    subtask["goal"], max_steps, stop, task_id=task["task_id"], subtask_id=subtask_id
                )
                seconds = time.monotonic() - started
                if stop.is_set():
                    success = False
                elif ask_success is not None:
                    success = ask_success()
                else:
                    success = stats.stopped is None
                try:
                    policy.episode_result(success, task_id=task["task_id"], subtask_id=subtask_id)
                except Exception:  # the gateway may close the session first; the orchestrator is authoritative
                    pass
                result: dict = {
                    "success": success,
                    "seconds": round(seconds, 3),
                    "metrics": {
                        **stats.summary(),
                        "mode": mode,
                        "task_id": task["task_id"],
                        "subtask_id": subtask_id,
                    },
                }
                if not success:
                    result["error"] = (
                        f"episode stopped: {stats.stopped}" if stats.stopped else "episode did not complete"
                    )
                    result["failure_kind"] = stats.stopped or "incomplete"
                try:
                    result["final_snapshot"] = {"state": _task_state(driver)}
                except Exception:
                    pass
                try:
                    task = client.result(task["task_id"], subtask_id, **result)
                except TaskError as exc:
                    out(str(exc))
                    return 2
                recorder.result(
                    task_id=task["task_id"],
                    subtask_id=subtask_id,
                    success=result["success"],
                    seconds=result.get("seconds"),
                    error=result.get("error"),
                    metrics=result.get("metrics"),
                )
                line = {
                    "task_id": task["task_id"],
                    "subtask_id": subtask_id,
                    "route": assignment["route"],
                    "success": success,
                    "seconds": round(seconds, 3),
                    "task_state": task["state"],
                    "plan_revision": task["plan_revision"],
                    **stats.summary(),
                }
                out(json.dumps(line))
                if sink:
                    sink.write(json.dumps(line) + "\n")
                    sink.flush()
                run = line
    finally:
        if deadline_timer is not None:
            deadline_timer.cancel()
        recorder.close()
        if sink:
            sink.close()

    summary = {
        **run,
        "task_id": task.get("task_id") if "task" in locals() else None,
        "state": task.get("state") if "task" in locals() else "failed",
        "plan_revision": task.get("plan_revision") if "task" in locals() else None,
        "replans": task.get("replans") if "task" in locals() else None,
        "error": task.get("error") if "task" in locals() else "no task",
    }
    out(json.dumps(summary))
    return 0 if summary["state"] == "done" else 1


def cmd_task(cfg: RobotConfig, args: argparse.Namespace) -> int:
    pins = {}
    for value in getattr(args, "subtask_model", []) or []:
        sid, separator, route = value.partition("=")
        if (not separator or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", sid)
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", route) or sid in pins):
            print("--subtask-model must be unique SUBTASK_ID=MODEL_ROUTE pairs", file=sys.stderr)
            return 2
        pins[sid] = route
    orchestrator = args.orchestrator or os.environ.get("MAAS_ORCHESTRATOR_URL")
    if not orchestrator:
        print("no orchestrator: pass --orchestrator URL or set MAAS_ORCHESTRATOR_URL", file=sys.stderr)
        return 2
    if not cfg.gateway.url:
        print("the robot YAML has no gateway URL; task execution needs one", file=sys.stderr)
        return 2
    plan_only = getattr(args, "plan_only", False)
    execution_profiles = getattr(args, "execution_profiles", None)
    finish_on_enter = getattr(args, "finish_on_enter", False)
    mode = "dry_run" if plan_only else (args.mode or cfg.safety.start_mode)
    if plan_only and not execution_profiles:
        print("--plan-only requires --execution-profiles", file=sys.stderr)
        return 2
    if finish_on_enter:
        if not execution_profiles or not args.ask_success or plan_only:
            print("--finish-on-enter requires --execution-profiles and --ask-success; omit --plan-only",
                  file=sys.stderr)
            return 2
        if os.name != "posix" or not sys.stdin.isatty():
            print("--finish-on-enter requires an interactive POSIX terminal", file=sys.stderr)
            return 2
    if mode != "dry_run" and cfg.driver.get("startup_lift_m") is not None:
        print(f"Startup will move the lift to {cfg.driver['startup_lift_m']:g} m once before planning.")
    if not _confirm(mode, args.yes):
        print("aborted")
        return 1
    key = args.key or os.environ.get(args.key_env) or cfg.gateway.api_key
    stop = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        runner = run_task
        extra = {}
        if pins:
            extra["subtask_models"] = pins
        if execution_profiles:
            from vla_maas_robot.task_processes import run_task_processes

            runner = run_task_processes
            extra.update(execution_profiles=execution_profiles, plan_only=plan_only)
            if finish_on_enter:
                extra["finish_on_enter"] = True
        return runner(
            cfg,
            orchestrator=orchestrator,
            model_pool=args.model_pool,
            key=key,
            instruction=args.instruction,
            mode=mode,
            max_steps=args.max_steps,
            max_seconds=args.max_seconds,
            allow_replan=not args.no_replan,
            stop=stop,
            ask_success=(lambda: input("subtask success? [y/N] ").strip().lower() == "y")
            if args.ask_success
            else None,
            output=args.output,
            record=args.record,
            record_frames=args.record_frames,
            **extra,
        )
    finally:
        signal.signal(signal.SIGINT, previous)


def cmd_home(cfg: RobotConfig, args: argparse.Namespace) -> int:
    if not _confirm("home", args.yes):
        print("aborted")
        return 1
    with ExitStack() as stack:
        driver, _, _ = _open(RobotConfig(**{**cfg.__dict__, "cameras": {}, "sensors": {}}), stack)
        stop = threading.Event()
        previous = None
        if type(driver).home_with_stop is not RobotDriver.home_with_stop:
            previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
        try:
            if not driver.home_with_stop(stop):
                print("home stopped by operator")
                return 130
        except KeyboardInterrupt:
            print("home stopped by operator")
            return 130
        finally:
            if previous is not None:
                signal.signal(signal.SIGINT, previous)
    return 0


def cmd_record_home(cfg: RobotConfig, _: argparse.Namespace) -> int:
    with ExitStack() as stack:
        driver = make_driver(cfg.driver)
        if type(driver).record_home is RobotDriver.record_home:
            raise NotImplementedError("this driver does not support record-home")
        driver.connect()
        stack.callback(driver.close)
        path = driver.record_home()
        print(f"recorded current home pose: {path}")
    return 0


# -- setup commands: no robot file needed ----------------------------------------


def cmd_detect(args: argparse.Namespace) -> int:
    found = detect(args.root)
    if args.json:
        print(json.dumps(found, indent=2))
        return 0
    for port in found["can_ports"]:
        print(f"can {port['name']}: {'up' if port['up'] else 'down'}, {port['usb_driver'] or 'slcan/virtual'}")
    for arm in found["arms"]:
        print(f"arm {arm['driver']} ({arm['confidence']}): {'; '.join(arm['evidence'])}  settings={arm['settings']}")
    for cam in found["cameras"]:
        print(f"camera {cam['role'] or '-'}: {cam['kind']} {cam['name']}  {cam['settings']}")
    if not found["cameras"]:
        print("no cameras found")
    return 0


def cmd_sdk(args: argparse.Namespace) -> int:
    drivers = [args.driver] if args.driver else sorted(SDKS)
    worst = 0
    for kind in drivers:
        st = sdk_status(kind)
        print(f"{kind}: {'ready' if st['ready'] else '; '.join(st['problems'])}")
        for step in st.get("system", []):
            print(f"  manual: {step}")
        if st.get("install"):
            print("  install: " + shlex.join(st["install"]))
            if args.install:
                if not args.yes and input(f"Run pip for {kind}? Type yes: ").strip().lower() != "yes":
                    print("skipped")
                    continue
                worst = max(worst, subprocess.call(st["install"]))
        elif not st["ready"] and args.driver:
            worst = max(worst, 1)  # listing every driver is informational; one named driver must be ready
    return worst


def _key(args: argparse.Namespace) -> str | None:
    """--key, then --key-env, then the credentials file for this gateway (credentials.py)."""
    return resolve_key(args.gateway, args.key, args.key_env)


def _catalog(args: argparse.Namespace) -> Catalog:
    return Catalog(args.gateway, _key(args))


def _describe(me: dict) -> str:
    models = me.get("models")
    models = "all" if models is None else (", ".join(models) or "none")
    if me.get("kind") == "tenant":
        bound = me.get("robot_id") or "any robot_id"
        flags = "" if me.get("status", "active") == "active" else f"  [{me['status']}]"
        flags += "  [over monthly quota]" if me.get("over_quota") else ""
        return f"tenant {me['tenant']}, key {me['key_id']}, {bound}; models: {models}{flags}"
    if me.get("kind") == "robot":
        return f"robot key for {me.get('robot_id')}; models: {models}"
    return f"{me.get('kind')} key; models: {models}"


def cmd_whoami(args: argparse.Namespace) -> int:
    key = _key(args)
    if not key:
        print(f"no API key: pass --key, set ${args.key_env} or run robotctl login --gateway {args.gateway}")
        return 2
    try:
        me = Catalog(args.gateway, key).whoami()
    except CatalogError as exc:
        print(exc)
        return 2
    print(json.dumps(me, indent=2, ensure_ascii=False) if args.json else _describe(me))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    key = args.key or os.environ.get(args.key_env)
    if not key and sys.stdin.isatty():
        import getpass

        key = getpass.getpass("API key: ").strip()
    if not key:
        print(f"no API key: pass --key, set ${args.key_env}, or type it when asked")
        return 2
    try:
        me = Catalog(args.gateway, key).whoami()
    except CatalogError as exc:
        if exc.status == 404 and args.no_verify:
            me = {}
        else:
            print(f"key not saved: {exc}")
            return 2
    info = {k: me[k] for k in ("kind", "tenant", "key_id", "robot_id") if me.get(k) is not None}
    path = save_key(args.gateway, key, info)
    print(f"saved for {gateway_id(args.gateway)} in {path}" + (f": {_describe(me)}" if me else ""))
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    removed = forget_key(args.gateway)
    print(f"{'removed' if removed else 'no stored'} key for {gateway_id(args.gateway)} in {credentials_path()}")
    return 0


def _route_line(row: dict) -> str:
    """One line for ``robotctl models``: robot types, revision and /act support."""
    if row.get("act") is False:
        robots = "—"
        support = "no /act (OpenPI relay only)"
    else:
        robots = ", ".join(row.get("embodiments") or ["any"])
        support = "act"
    sdk = f"  sdk: {row['client_sdk']}" if row.get("client_sdk") else ""
    return f"{row['id']}: {row.get('display_name', row['id'])}  robot types: {robots}  revision={row.get('revision')}  {support}{sdk}"


def model_warnings(model: str, info: dict, driver: str) -> list[str]:
    """Reasons this route and driver will not complete a handshake, before writing a robot file."""
    warnings: list[str] = []
    if info.get("act") is False:
        warnings.append(
            f"{model} has no /act adapter (native OpenPI relay only); robotctl check/run need a route with a model card"
        )
    embodiments = (info.get("card") or {}).get("embodiments") or {}
    embodiment = SDKS[driver].embodiment if driver in SDKS else driver
    if isinstance(embodiments, dict) and embodiments and embodiment not in embodiments:
        warnings.append(
            f"{model} declares robot types {', '.join(sorted(embodiments))}, not {embodiment!r}; "
            "the gateway will refuse this robot at the handshake"
        )
    provides = info.get("provides") or {}
    space = provides.get("space")
    if driver == "mock" and space and space != "joint_pos":
        warnings.append(f"{model} provides {space!r} actions; the mock driver follows joint_pos only")
    return warnings


def cmd_models(args: argparse.Namespace) -> int:
    catalog = _catalog(args)
    try:
        if args.model:
            info = catalog.model(args.model, args.embodiment)
            print(json.dumps(info, indent=2, ensure_ascii=False))
            if info.get("act") is False:
                print(
                    f"note: {args.model} has no /act adapter (OpenPI relay only); "
                    "robotctl check/run need a route with a model card",
                    file=sys.stderr,
                )
            return 0
        rows = catalog.models(args.embodiment)
        if not args.all:
            rows = [row for row in rows if row.get("act") is not False]
        if not rows:
            scope = f" for embodiment {args.embodiment!r}" if args.embodiment else ""
            print(
                f"no /act model route this key may use{scope}; robotctl check/run need a route with a model card. "
                "Ask the platform operator, or pass --all to list native OpenPI relay routes."
            )
            return 0
        for row in rows:
            print(_route_line(row))
    except CatalogError as exc:
        print(exc)
        return 2
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    found = detect(args.root)
    driver = args.driver
    settings = {}
    if driver in (None, "auto"):
        likely = [a for a in found["arms"] if a["confidence"] == "likely"] or found["arms"]
        driver, settings = likely[0]["driver"], likely[0]["settings"]
        print(f"arm: {driver} ({'; '.join(likely[0]['evidence'])})")
    else:
        settings = next((a["settings"] for a in found["arms"] if a["driver"] == driver), {})
    cameras = {c["role"]: {"kind": c["kind"], **c["settings"]} for c in found["cameras"] if c["role"]}
    if not cameras or args.mock_cameras:
        cameras = {"front": {"kind": "mock"}, "wrist": {"kind": "mock", "seed": 1}}
        print("cameras: none found, using two mock cameras")
    if args.model and args.check_model:
        try:
            info = Catalog(args.gateway, _key(args)).model(args.model, SDKS[driver].embodiment)
            for warning in model_warnings(args.model, info, driver):
                print(f"warning: {warning}")
            roles = match_cameras(list((info.get("requires") or {}).get("images", {})), list(cameras))
            if roles["missing"]:
                print(f"warning: {args.model} needs camera roles {roles['missing']} this robot does not have")
        except CatalogError as exc:
            print(f"warning: could not read {args.model} from the gateway: {exc}")
    profile = make_profile(
        robot_id=args.robot_id or f"{driver}-01",
        driver=driver,
        gateway_url=args.gateway,
        model=args.model or "<gateway route>",
        cameras=cameras,
        driver_settings=settings,
        api_key_env=args.key_env,
    )
    write_profile(args.out, profile, overwrite=args.force)
    print(f"wrote {args.out}; next: robotctl check --robot {args.out}")
    return 0


def cmd_plugins(args: argparse.Namespace) -> int:
    from vla_maas_robot import plugins

    found = {group: plugins.available(group) for group in plugins.GROUPS}
    if args.json:
        print(json.dumps(found, indent=2))
        return 0
    for group, kinds in found.items():
        print(f"{group}:")
        for kind, source in kinds.items():
            print(f"  {kind:<16} {source}")
    print('any kind may also be written as "package.module:Class" in a robot file')
    return 0


def cmd_selftest(cfg: RobotConfig, args: argparse.Namespace) -> int:
    """Conformance checks of the driver, cameras and sensors in the robot file; no gateway."""
    from vla_maas_robot.testing import check_camera, check_driver, check_sensor

    if args.command and not _confirm("selftest --command", args.yes):
        print("aborted")
        return 1
    sections = [("driver", lambda: check_driver(make_driver(cfg.driver), command=args.command))]
    sections += [(f"camera {role}", lambda c=c: check_camera(make_camera(c))) for role, c in cfg.cameras.items()]
    sections += [(f"sensor {name}", lambda c=c: check_sensor(make_sensor(c))) for name, c in cfg.sensors.items()]
    failed = 0
    for label, run in sections:
        print(f"== {label}")
        try:
            results = run()
        except Exception as exc:  # noqa: BLE001 - a kind that cannot be built is a failed section
            print(f"FAIL  build: {type(exc).__name__}: {exc}")
            failed += 1
            continue
        for result in results:
            print(f"  {result}")
        failed += sum(not r.ok for r in results)
    print("selftest: " + ("all checks passed" if not failed else f"{failed} check(s) failed"))
    return 0 if not failed else 1


def cmd_scaffold(args: argparse.Namespace) -> int:
    from vla_maas_robot.scaffold import write

    out = args.out or f"maas-{args.name.replace('_', '-')}"
    for path in write(out, args.name, dof=args.dof, force=args.force):
        print(f"wrote {path}")
    print(f"next: pip install -e '{out}[test]' && (cd {out} && python -m pytest -q)")
    return 0


def cmd_mock_gateway(args: argparse.Namespace) -> int:
    from vla_maas_robot.testing import MockGateway

    images = {}
    for item in args.image:
        role, _, size = item.partition(":")
        h, _, w = (size or "224x224").partition("x")
        images[role] = [int(h), int(w)]
    sensors = {}
    for item in args.sensor:
        name, _, channels = item.partition(":")
        sensors[name] = [c for c in channels.split(",") if c] if channels else []
    gw = MockGateway(images=images, space=args.space, horizon=args.horizon, control_hz=args.hz,
                     host=args.host, port=args.port, model=args.model, sensors=sensors)
    try:
        gw.start()
    except OSError as exc:
        print(f"cannot start mock gateway on {args.host}:{args.port}: {exc}; choose another --port", file=sys.stderr)
        return 2
    print(f"mock gateway on {gw.url} (model {args.model!r}, any route): it holds the observed pose; Ctrl+C stops")
    stop = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        stop.wait()
    finally:
        signal.signal(signal.SIGINT, previous)
        gw.stop()
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    from vla_maas_robot.ui import serve

    return serve(args.host, args.port, robot=args.robot, root=args.root, open_browser=not args.no_browser)


def _gateway_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--gateway", required=True, help="ws://host:port or wss://host")
    p.add_argument("--key", default=None,
                   help="API key (default: $VLA_MAAS_API_KEY, then the key robotctl login stored for this gateway)")
    p.add_argument("--key-env", default="VLA_MAAS_API_KEY")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="robotctl", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("check", "run", "home"):
        p = sub.add_parser(name)
        p.add_argument("--robot", required=True, help="robot YAML")
        p.add_argument("--yes", action="store_true", help="skip the motion confirmation")
    record_home = sub.add_parser("record-home", help="save the current pose as home (Quanta EEF: feedback only)")
    record_home.add_argument("--robot", required=True, help="robot YAML")
    run = sub.choices["run"]
    run.add_argument("--instruction", required=True)
    run.add_argument("--episodes", type=int, default=1)
    run.add_argument("--max-steps", type=int, default=600)
    run.add_argument("--mode", choices=MODES, default=None)
    run.add_argument("--ask-success", action="store_true", help="ask the operator after each episode")
    run.add_argument("--home-first", action="store_true",
                     help="home the arm before the first episode, in this process (matters when the arm "
                          "de-energizes on command exit, e.g. ARX X5); homing is motion, refused in dry_run")
    run.add_argument("--output", default=None, help="append one JSON line per episode")
    run.add_argument("--task-id", default=None, help="parent task ID for observation/trace correlation")
    run.add_argument("--subtask-id", default=None, help="parent subtask ID (requires --task-id)")

    task = sub.add_parser("task", help="run one long-horizon task through the orchestrator")
    task.add_argument("--robot", required=True, help="robot YAML")
    task.add_argument("--instruction", required=True)
    task.add_argument("--orchestrator", default=None, help="task API URL (default: $MAAS_ORCHESTRATOR_URL)")
    task.add_argument("--key", default=None, help="tenant API key (default: $VLA_MAAS_API_KEY)")
    task.add_argument("--key-env", default="VLA_MAAS_API_KEY")
    task.add_argument("--mode", choices=MODES, default=None)
    task.add_argument("--max-steps", type=int, default=600, help="ticks per subtask")
    task.add_argument("--max-seconds", type=float, default=600.0, help="task budget sent to the orchestrator")
    task.add_argument("--model-pool", choices=("all", "public", "custom"), default="all",
                      help="eligible model source: all (default), public, or this organisation’s custom models")
    task.add_argument("--no-replan", action="store_true", help="do not let a failed subtask produce a new plan")
    task.add_argument("--subtask-model", action="append", default=[], metavar="SUBTASK_ID=MODEL_ROUTE",
                      help="hard-pin a subtask to an authorized compatible route (repeatable; needs server support)")
    task.add_argument("--ask-success", action="store_true", help="ask the operator after each subtask")
    task.add_argument("--finish-on-enter", action="store_true",
                      help="with --execution-profiles and --ask-success, press Enter to finish the current "
                           "subtask, wait for its client to hold/exit, then confirm success (POSIX terminal)")
    task.add_argument("--yes", action="store_true", help="skip the motion confirmation")
    task.add_argument("--output", default=None, help="append one JSON line per subtask")
    task.add_argument("--record", default=None, metavar="JSONL",
                      help="append plan/boundary/result events to this JSONL file (episode data loop)")
    task.add_argument("--record-frames", action="store_true",
                      help="with --record, store the first snapshot's camera frames too (large)")
    task.add_argument("--execution-profiles", metavar="YAML", default=None,
                      help="Quanta route-to-profile map; run each subtask in a separate process")
    task.add_argument("--plan-only", action="store_true",
                      help="with --execution-profiles, read a snapshot and inspect/cancel the plan; no control")

    p = sub.add_parser("detect", help="find the arm and cameras on this PC")
    p.add_argument("--json", action="store_true")
    p.add_argument("--root", default="/", help=argparse.SUPPRESS)
    p = sub.add_parser("sdk", help="vendor SDK status and pip install")
    p.add_argument("--driver", choices=sorted(SDKS))
    p.add_argument("--install", action="store_true", help="pip install what pip can")
    p.add_argument("--yes", action="store_true")
    p = sub.add_parser("login", help="check an API key on the gateway and store it for this gateway")
    _gateway_args(p)
    p.add_argument("--no-verify", action="store_true", help="store it even if the gateway has no /v1/whoami")
    p = sub.add_parser("logout", help="forget the stored key for this gateway")
    p.add_argument("--gateway", required=True)
    p = sub.add_parser("whoami", help="what the API key in use is: tenant, key, robot binding, models")
    _gateway_args(p)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("models", help="models this robot may use, from the gateway")
    _gateway_args(p)
    p.add_argument("--embodiment", default=None)
    p.add_argument("--model", default=None, help="show one model's card and contract")
    p.add_argument("--all", action="store_true", help="also list native OpenPI relay routes without a /act model card")
    p = sub.add_parser("init", help="write a robot YAML from detected hardware")
    _gateway_args(p)
    p.add_argument("--out", required=True)
    p.add_argument("--model", default=None, help="gateway route")
    p.add_argument("--driver", default="auto", choices=["auto", *sorted(SDKS)])
    p.add_argument("--robot-id", default=None)
    p.add_argument("--mock-cameras", action="store_true")
    p.add_argument("--check-model", action="store_true", help="compare camera roles with the model's")
    p.add_argument("--force", action="store_true", help="overwrite --out")
    p.add_argument("--root", default="/", help=argparse.SUPPRESS)
    p = sub.add_parser("plugins", help="driver, camera and sensor kinds and where they come from")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("selftest", help="conformance checks of the robot file's hardware; no gateway")
    p.add_argument("--robot", required=True, help="robot YAML")
    p.add_argument("--command", action="store_true",
                   help="also send the current joint position back and hold (the arm must be clear)")
    p.add_argument("--yes", action="store_true", help="skip the confirmation for --command")
    p = sub.add_parser("scaffold", help="write a plugin package for a new arm, camera and sensor")
    p.add_argument("--name", required=True, help="kind name, e.g. myarm")
    p.add_argument("--out", default=None, help="directory (default: maas-<name>)")
    p.add_argument("--dof", type=int, default=6)
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("mock-gateway", help="a local gateway that holds the robot's pose; for offline runs")
    p.add_argument("--image", action="append", default=[], metavar="ROLE[:HxW]", help="required camera, repeatable")
    p.add_argument("--sensor", action="append", default=[], metavar="NAME:CH1,CH2", help="required sensor channels, repeatable")
    p.add_argument("--space", default="joint_pos", choices=["joint_pos", "eef_pose", "bimanual_eef_pose"])
    p.add_argument("--horizon", type=int, default=10)
    p.add_argument("--hz", type=float, default=30.0)
    p.add_argument("--model", default="mock")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9000)
    p = sub.add_parser("ui", help="local setup and run console in the browser")
    p.add_argument("--robot", default=None, help="robot YAML to start from / save to")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--root", default="/", help=argparse.SUPPRESS)

    args = parser.parse_args(argv)
    setup = {
        "detect": cmd_detect,
        "sdk": cmd_sdk,
        "models": cmd_models,
        "login": cmd_login,
        "logout": cmd_logout,
        "whoami": cmd_whoami,
        "init": cmd_init,
        "ui": cmd_ui,
        "plugins": cmd_plugins,
        "scaffold": cmd_scaffold,
        "mock-gateway": cmd_mock_gateway,
    }
    if args.cmd in setup:
        return setup[args.cmd](args)
    cfg = load_robot_config(args.robot)
    try:
        return {
            "check": cmd_check,
            "run": cmd_run,
            "home": cmd_home,
            "record-home": cmd_record_home,
            "selftest": cmd_selftest,
            "task": cmd_task,
        }[args.cmd](cfg, args)
    except GatewayRefused as exc:
        print(exc)
        return 2
    except ConnectionClosed as exc:
        if exc.rcvd is None or exc.rcvd.code != CLOSE_KEY_REVOKED:
            raise
        print("the gateway ended the session: this API key was revoked or its tenant suspended "
              f"(robotctl whoami --gateway {cfg.gateway.url})")
        return 2


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: MIT
"""Edge runner for the MaaS wet-lab workflow service.

The MaaS service can live on a host that cannot reach the robot LAN. An edge
runner runs on a host that can (for example the proteinlab machine on the
192.0.2.0/24 robot LAN) and connects *outbound* to the service over a
WebSocket, authenticated with the same tenant API key::

    maas-edge-runner --gateway https://gw.example.com --runner-id proteinlab-1 \\
        --robots g203=192.0.2.203,g202=192.0.2.202

Commands executed locally (the robot-side taskflow/skill services are unchanged):

- ``app.run``: connect ``<robot>:1883`` MQTT, subscribe ``taskflow/#``, publish
  the taskflow YAML to ``taskflow/taskflow_yaml`` and wait for the robot's
  terminal status report;
- ``gripper.precheck``: ``GET http://<robot>:18765/api/status?sections=base,gripper``;
- ``gripper.exec``: ``POST http://<robot>:18765/api/gripper``;
- ``recorder.start`` / ``recorder.finish``: start/stop ``record_robot_data.py``
  on every robot over SSH, copy the sessions back, convert them to LeRobot v3
  and upload them to the run's backflow directory (see ``wetlab_recorder``).

The classification and validation rules mirror the GenieStudioAgent
multi-robot patches (EXTERNAL_SIGNAL_NODES_PROTOCOL.md,
GRIPPER_CONTROL_NODE_PROTOCOL.md).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .wetlab_recorder import RecorderManager

log = logging.getLogger("maas-edge-runner")

TASKFLOW_TOPIC = "taskflow/taskflow_yaml"
TASKFLOW_SUBSCRIBE = "taskflow/#"

SUCCESS_STATES = {
    "succeeded", "success", "finished", "finish", "completed", "complete", "done", "over",
    "成功", "完成", "结束",
}
FAILED_STATES = {
    "failed", "failure", "error", "exception", "aborted", "abort", "cancelled", "canceled",
    "timeout", "timed out", "失败", "异常", "错误", "超时", "取消", "中止",
}
RUNNING_STATES = {"pending", "running", "starting", "started", "executing", "in_progress", "processing"}
FAILURE_WORDS = (
    "failed", "failure", "exception", "aborted", "abort", "cancelled", "canceled", "timeout",
    "timed out", "失败", "异常", "错误", "超时", "取消", "中止",
)
SUCCESS_WORDS = ("succeeded", "success", "finished", "finish", "completed", "complete", "done", "over", "成功", "完成", "结束")


# -- pure protocol helpers (same rules as wetlab/transport.py on the server) ---


def _first_str(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def _positive_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _extract_strings(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        if value.strip():
            out.append(value.strip())
    elif isinstance(value, dict):
        for item in value.values():
            _extract_strings(item, out)
    elif isinstance(value, list):
        for item in value:
            _extract_strings(item, out)


def _status_detail(parsed: dict, body: dict) -> str:
    parts: list[str] = []
    state = _first_str(body.get("task_state"), body.get("status"), body.get("state"), body.get("result"))
    if state:
        parts.append(f"task_state={state}")
    for key in ("dds_task_state", "dds_sub_task_state", "dds_progress", "task_end_ts_ms", "task_duration"):
        if body.get(key) is not None:
            parts.append(f"{key}={body.get(key)}")
    error = _first_str(body.get("error_msg"), body.get("error"), body.get("message_error"))
    if error:
        parts.append(f"error_msg={error}")
    return " ".join(parts)


def classify_status(topic: str, payload: bytes | str) -> dict[str, Any] | None:
    """Terminal status classification for MQTT messages (port of multiRobotClassifyStatus)."""
    if topic == TASKFLOW_TOPIC:
        return None
    raw = payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    try:
        parsed = json.loads(raw.strip())
    except ValueError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    message = parsed.get("message")
    body = message if isinstance(message, dict) else parsed
    detail = _status_detail(parsed, body) or raw.strip()[:800]

    state = _first_str(
        body.get("task_state"), body.get("status"), body.get("state"), body.get("result"),
        parsed.get("status"), parsed.get("state"), parsed.get("result"),
    ).lower()
    error_msg = _first_str(
        body.get("error_msg"), body.get("error"), body.get("message_error"),
        parsed.get("error_msg"), parsed.get("error"),
    )
    if error_msg:
        return {"ok": False, "status": "failed", "detail": detail}
    if state in SUCCESS_STATES:
        return {"ok": True, "status": "succeeded", "detail": detail}
    if state in FAILED_STATES:
        return {"ok": False, "status": "failed", "detail": detail}
    if _positive_number(body.get("task_end_ts_ms")) or _positive_number(parsed.get("task_end_ts_ms")):
        return {"ok": True, "status": "succeeded", "detail": detail}
    if state in RUNNING_STATES:
        return None

    strings: list[str] = []
    if parsed:
        _extract_strings(parsed, strings)
    values_text = " ".join(strings) if strings else raw.strip()
    lower = f"{topic} {values_text}".lower()
    if not values_text and not any(word in lower for word in ("status", "state", "result", "failed", "succeeded", "finish", "done", "complete")):
        return None
    if any(word in lower for word in FAILURE_WORDS):
        return {"ok": False, "status": "failed", "detail": detail}
    if any(word in lower for word in SUCCESS_WORDS):
        return {"ok": True, "status": "succeeded", "detail": detail}
    return None


class TaskFeedback:
    """One instance per published YAML. Never infer ownership from ordering."""

    def __init__(self, execution_id: str, robot: str = "", lookup=None):
        self.execution_id = execution_id
        self.robot = robot
        self.lookup = lookup
        self.task_uuid = ""
        self.lookups_left = 3
        self.count = 0

    def receive(self, topic: str, payload: bytes) -> dict[str, Any] | None:
        self.count += 1
        summary = {}

        def report(reason, ok=None):
            # Do not persist YAML, error text, credentials or arbitrary message contents.
            if reason != "in_progress" or self.count <= 12 or self.count % 100 == 0:
                log.info("taskflow robot=%s execution=%s topic=%r decision=%s fields=%s",
                         self.robot, self.execution_id, topic[:128], reason, json.dumps(summary))
            if ok is None:
                return None
            return {
                "ok": ok, "status": "succeeded" if ok else "failed",
                "detail": f"app_execution_id={self.execution_id} task_uuid={self.task_uuid or '-'} {reason}",
            }

        if not self.execution_id or not topic.startswith("taskflow/") or not topic.endswith("/status"):
            return report("unexpected_topic")
        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate field")
            return obj

        try:
            parsed = json.loads(payload, object_pairs_hook=unique)
        except (ValueError, UnicodeError, RecursionError):
            return report("invalid_json")
        if not isinstance(parsed, dict):
            return report("invalid_object")
        message = parsed.get("message")
        parts = [parsed, message] if isinstance(message, dict) else [parsed]

        def values(key):
            return [part[key] for part in parts if key in part]

        keys = ("task_state", "status", "state", "result", "dds_task_state")
        for key in ("app_execution_id", "task_uuid", "task_id", "task_type", *keys):
            if values(key):
                summary[key] = [_first_str(v)[:64] for v in values(key)]
        if any(t not in ("task_flow", "taskflow") for t in values("task_type")):
            return report("not_task_flow")
        ids = values("app_execution_id")
        if any(v != self.execution_id for v in ids):
            return report("foreign_execution")
        # G2's MQTT envelope puts the literal "taskflow" in task_uuid.
        # The robot's registration UUID is in message.task_id.
        tasks = [v for v in values("task_uuid") if v != "taskflow"]
        if "taskflow" in values("task_uuid") and isinstance(message, dict) and "task_id" in message:
            tasks.append(message["task_id"])
        if any(not isinstance(v, str) or not v.strip() or len(v) > 128 or v != tasks[0] for v in tasks):
            return report("invalid_task_uuid")
        task = tasks[0] if tasks else ""
        if task and self.task_uuid and self.task_uuid != task:
            return report("foreign_task")
        states = [_first_str(v).lower() for k in keys[:-1] for v in values(k)]
        dds = [_first_str(v) for v in values("dds_task_state")]
        error = any(v for k in ("error_msg", "message_error", "error") for v in values(k))
        negative = any(v is False for k in ("ok", "success") for v in values(k))
        failed = error or negative or any(v in FAILED_STATES for v in states) or "5" in dds
        success_states = SUCCESS_STATES
        # G2 firmware reports "succeed" rather than "succeeded". Require
        # the terminal DDS code and end timestamp on this same task packet.
        if (isinstance(message, dict) and message.get("task_state") == "succeed"
                and message.get("dds_task_state") == 4
                and _positive_number(message.get("task_end_ts_ms"))
                and ids and task and not failed):
            success_states = SUCCESS_STATES | {"succeed"}
        success = any(v in success_states for v in states)
        running = any(v in RUNNING_STATES for v in states) or "3" in dds

        # Bind only an explicit, non-terminal task start for this dispatch.
        if ids and task and running and not failed and not success and all(v in RUNNING_STATES for v in states):
            try:
                if str(uuid.UUID(task)) == task:
                    self.task_uuid = task
            except ValueError:
                return report("invalid_uuid_binding")
        if not failed and not success:
            return report("in_progress" if running else "no_terminal_state")
        if not ids:
            if not task:
                return report("missing_identity")
            # Some bridges omit the execution ID even on the running packet.
            # Check the robot's registration for this execution. Logs alone never
            # signal success. Never send a command or retry a publication here.
            if not self.task_uuid and self.lookup and self.lookups_left > 0:
                self.lookups_left -= 1
                try:
                    bound = self.lookup(self.robot, self.execution_id)
                except Exception as exc:
                    log.warning("taskflow registration unavailable: %s", type(exc).__name__)
                else:
                    if bound:
                        self.task_uuid = bound
            if task != self.task_uuid:
                return report("unbound_task")
        if failed:
            return report("explicit_failure", False)
        if running or any(v != "4" for v in dds):
            return report("conflicting_progress")
        if any(v not in success_states | {"workflow_done", "4"} for v in states):
            return report("ambiguous_state")
        if isinstance(message, dict) and not any(
            _first_str(message.get(key)).lower() in success_states for key in keys[:-1]
        ):
            return report("no_task_terminal_in_body")
        if task:
            self.task_uuid = task
        return report("confirmed_by_execution" if ids else "confirmed_by_bound_task", True)


def confirmed_status(topic: str, payload: bytes, execution_id: str) -> dict[str, Any] | None:
    """Stateless helper for a single packet with an explicit execution ID."""
    return TaskFeedback(execution_id).receive(topic, payload)


def gripper_request_body(*, arm: str, opening: float, completion_mode: str, timeout_ms: int) -> dict[str, Any]:
    no_check = completion_mode == "none"
    completion_timeout_s = max(0.5, min(60.0, (timeout_ms - 1000) / 1000.0))
    return {
        "arm": arm,
        "opening_percent": opening * 100,
        "confirm_motion": True,
        "wait_for_completion": not no_check,
        "completion_mode": "target" if no_check else completion_mode,
        "completion_timeout_s": completion_timeout_s,
    }


def validate_gripper_status(data: Any, nodes: list[dict[str, Any]]) -> str | None:
    if not isinstance(data, dict):
        return "motion control status is not a JSON object"
    if data.get("motion_enabled") is not True:
        return "motion_enabled is not true (start g2-motion-control-ui with --enable-motion)"
    control = data.get("gripper_control")
    if not isinstance(control, dict):
        return "gripper_control is missing from /api/status"
    confirmation = control.get("completion_confirmation")
    if not isinstance(confirmation, dict) or confirmation.get("schema_version") != 1:
        return "gripper_control.completion_confirmation.schema_version must be 1"
    modes = confirmation.get("modes") or []
    for node in nodes:
        mode = str(node.get("completion_mode") or "target_or_stable")
        if mode in ("target", "target_or_stable") and mode not in modes:
            return f"gripper completion mode {mode!r} is not listed in {modes!r}"
    return None


def validate_gripper_response(response: Any, *, arm: str, opening: float, completion_mode: str) -> str | None:
    if not isinstance(response, dict):
        return "motion control response is not a JSON object"
    if response.get("executed") is not True:
        message = response.get("message")
        return f"executed is not true ({message})" if message else "executed is not true"
    if response.get("motion_enabled") is not True:
        return "motion_enabled is not true"
    if str(response.get("arm") or "").lower() != arm:
        return f"arm mismatch: request={arm}, response={response.get('arm')!r}"
    opening_percent = opening * 100
    try:
        returned = float(response.get("opening_percent"))
    except (TypeError, ValueError):
        return f"opening_percent is not numeric: {response.get('opening_percent')!r}"
    if abs(returned - opening_percent) > 1e-6:
        return f"opening_percent mismatch: request={opening_percent}, response={returned}"
    if completion_mode == "none":
        return None
    completion = response.get("completion")
    if not isinstance(completion, dict):
        return "completion confirmation is missing"
    if completion.get("confirmed") is not True or completion.get("status") != "succeeded":
        return f"completion failed: {completion.get('error') or completion.get('reason') or completion.get('status')}"
    if str(completion.get("mode") or "") != completion_mode:
        return f"completion mode mismatch: request={completion_mode}, response={completion.get('mode')!r}"
    reason = str(completion.get("reason") or "")
    if reason != "target_reached" and not (completion_mode == "target_or_stable" and reason == "stable_before_target"):
        return f"unknown completion reason: {reason!r}"
    for key in ("target_position_rad", "final_position_rad", "error_rad"):
        try:
            float(completion.get(key))
        except (TypeError, ValueError):
            return f"completion.{key} is not numeric"
    return None


# -- robot commands ------------------------------------------------------------


def normalize_endpoint(value: dict[str, Any]) -> dict[str, Any]:
    endpoint = {
        "ip": str(value.get("ip") or ""),
        "mqtt_port": int(value.get("mqtt_port") or 1883),
        "gripper_port": int(value.get("gripper_port") or 18765),
        "gripper_token": str(value.get("gripper_token") or ""),
    }
    # Optional trajectory-recorder metadata (robot serial, SSH login).
    if str(value.get("serial") or "").strip():
        endpoint["serial"] = str(value["serial"]).strip()
    for key in ("ssh_user", "ssh_password"):
        if value.get(key):
            endpoint[key] = str(value[key])
    if value.get("ssh_port"):
        endpoint["ssh_port"] = int(value["ssh_port"])
    return endpoint


def load_robots(assignments: str | None, config_path: str | None) -> dict[str, dict[str, Any]]:
    """Robot registry for this runner: ``--robots g203=192.0.2.203,g202=192.0.2.202`` or a YAML config."""
    robots: dict[str, dict[str, Any]] = {}
    if config_path:
        import yaml

        data = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
        for robot_id, endpoint in (data.get("robots") or {}).items():
            robots[str(robot_id)] = normalize_endpoint(dict(endpoint or {}))
    if assignments:
        for item in assignments.split(","):
            item = item.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError(f"--robots entries must be ROBOT_ID=IP, got {item!r}")
            robot_id, ip = item.split("=", 1)
            robots[robot_id.strip()] = normalize_endpoint({"ip": ip.strip()})
    return robots


class MotionControlClient:
    """Motion Control UI HTTP calls (g2-motion-control-ui on <robot>:18765)."""

    def __init__(self, robots: dict[str, dict[str, Any]], precheck_timeout_s: float = 5.0):
        self.robots = robots
        self.precheck_timeout_s = precheck_timeout_s

    def _endpoint(self, robot: str) -> dict[str, Any]:
        if robot not in self.robots:
            raise ValueError(f"robot {robot!r} is not configured on this runner")
        return self.robots[robot]

    def _opener(self) -> urllib.request.OpenerDirector:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _headers(self, endpoint: dict[str, Any], json_body: bool) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if json_body:
            headers["Content-Type"] = "application/json"
        token = str(endpoint.get("gripper_token") or "")
        if token:
            headers["X-Auth-Token"] = token
        return headers

    def precheck(self, params: dict[str, Any]) -> dict[str, Any]:
        robot = str(params.get("robot") or "")
        endpoint = self.robots.get(robot)
        if endpoint is None:
            return {"ok": False, "status": "failed", "error": f"robot {robot!r} is not configured on this runner"}
        url = f"http://{endpoint['ip']}:{endpoint['gripper_port']}/api/status?sections=base,gripper"
        request = urllib.request.Request(url, headers=self._headers(endpoint, False), method="GET")
        try:
            with self._opener().open(request, timeout=self.precheck_timeout_s) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return {"ok": False, "status": "failed", "error": f"motion control returned HTTP {exc.code} for {robot}"}
        except Exception as exc:  # noqa: BLE001 - unreachable robot is a node failure
            return {"ok": False, "status": "failed", "error": f"motion control unreachable for {robot}: {exc}"}
        error = validate_gripper_status(data, list(params.get("nodes") or []))
        if error:
            return {"ok": False, "status": "failed", "error": f"gripper precheck failed for {robot}: {error}"}
        return {"ok": True, "status": "succeeded", "detail": f"gripper precheck ok for {robot}"}

    def exec_gripper(self, params: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        robot = str(params.get("robot") or "")
        endpoint = self.robots.get(robot)
        if endpoint is None:
            return {"ok": False, "status": "failed", "error": f"robot {robot!r} is not configured on this runner"}
        arm = str(params.get("arm") or "").lower()
        opening = float(params["opening"])
        completion_mode = str(params.get("completion_mode") or "target_or_stable")
        timeout_ms = max(1000, int(params.get("timeout_ms") or 15000))
        no_check_delay_ms = max(0, int(params.get("no_check_delay_ms") or 500))
        if arm not in ("left", "right"):
            return {"ok": False, "status": "failed", "error": f"invalid arm {arm!r}"}
        if not 0.0 <= opening <= 1.0:
            return {"ok": False, "status": "failed", "error": f"opening out of range: {opening}"}
        body = gripper_request_body(
            arm=arm, opening=opening, completion_mode=completion_mode, timeout_ms=timeout_ms
        )
        url = f"http://{endpoint['ip']}:{endpoint['gripper_port']}/api/gripper"
        request = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), headers=self._headers(endpoint, True), method="POST"
        )
        try:
            with self._opener().open(request, timeout=max(1.0, timeout_ms / 1000.0)) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            return {"ok": False, "status": "failed", "error": f"motion control returned HTTP {exc.code} for {robot}: {detail}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "failed", "error": f"motion control gripper request failed for {robot}: {exc}"}
        error = validate_gripper_response(data, arm=arm, opening=opening, completion_mode=completion_mode)
        if error:
            return {"ok": False, "status": "failed", "error": f"gripper command failed for {robot}: {error}"}
        if completion_mode == "none":
            deadline = time.monotonic() + no_check_delay_ms / 1000.0
            while time.monotonic() < deadline:
                if cancel.is_set():
                    return {"ok": False, "status": "cancelled", "error": "cancelled"}
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            return {
                "ok": True,
                "status": "accepted_without_confirmation",
                "detail": f"gripper command accepted (completion not checked): {arm}={opening:.2f} -> {robot}",
            }
        return {
            "ok": True,
            "status": "succeeded",
            "data": {key: data[key] for key in ("arm", "opening_percent", "executed", "motion_enabled", "completion")},
            "detail": f"gripper command completed: {arm}={opening:.2f} -> {robot} ({data.get('completion', {}).get('reason', '')})",
        }


class MqttAppRunner:
    """Publish a taskflow YAML over MQTT and wait for the robot's terminal status."""

    def __init__(self, robots: dict[str, dict[str, Any]], lookup=None):
        self.lookup = lookup
        self.robots = robots

    def run(self, params: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        import paho.mqtt.client as mqtt

        robot = str(params.get("robot") or "")
        if robot not in self.robots:
            return {"ok": False, "status": "failed", "error": f"robot {robot!r} is not configured on this runner"}
        endpoint = self.robots[robot]
        host = endpoint["ip"]
        port = int(endpoint.get("mqtt_port") or 1883)
        yaml_text = str(params.get("yaml") or "")
        timeout_ms = max(1000, int(params.get("timeout_ms") or 600000))

        execution_id = params.get("app_execution_id")
        feedback = TaskFeedback(execution_id, robot, self.lookup) if execution_id else None
        publishing = threading.Event()
        outcome: dict[str, Any] = {}
        terminal = threading.Event()
        connected = threading.Event()
        subscribed = threading.Event()
        connect_error: dict[str, str] = {}

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"maas-edge-runner-{uuid.uuid4().hex[:12]}",
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )

        def on_connect(_client, _userdata, _flags, reason_code, _properties):
            if getattr(reason_code, "is_failure", False):
                connect_error["error"] = f"mqtt connect refused: {reason_code}"
                connected.set()
                return
            _client.subscribe(TASKFLOW_SUBSCRIBE, qos=0)
            connected.set()

        def on_subscribe(_client, _userdata, _mid, _reason_codes, _properties):
            if any(getattr(code, "is_failure", False) for code in _reason_codes):
                connect_error["error"] = "taskflow subscription rejected"
            subscribed.set()

        def on_message(_client, _userdata, message):
            if message.topic == TASKFLOW_TOPIC or message.retain or not publishing.is_set() or terminal.is_set():
                return
            if feedback:
                classified = feedback.receive(message.topic, message.payload)
            else:
                classified = classify_status(message.topic, message.payload)
            if classified:
                outcome.update(classified)
                terminal.set()

        client.on_connect = on_connect
        client.on_subscribe = on_subscribe
        client.on_message = on_message
        try:
            client.connect(host, port, keepalive=300)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "failed", "error": f"mqtt connect {host}:{port} failed: {exc}"}
        client.loop_start()
        try:
            deadline = time.monotonic() + 8.0
            while not connected.wait(0.1):
                if cancel.is_set():
                    return {"ok": False, "status": "cancelled", "error": "cancelled"}
                if time.monotonic() > deadline:
                    return {"ok": False, "status": "failed", "error": f"mqtt connect timeout {host}:{port}"}
            if "error" in connect_error:
                return {"ok": False, "status": "failed", "error": connect_error["error"]}
            deadline = time.monotonic() + 5.0
            while not subscribed.wait(0.1):
                if cancel.is_set():
                    return {"ok": False, "status": "cancelled", "error": "cancelled"}
                if time.monotonic() > deadline:
                    return {"ok": False, "status": "failed", "error": "mqtt subscribe taskflow/# timeout"}
            if cancel.is_set():
                return {"ok": False, "status": "cancelled", "error": "cancelled"}
            if "error" in connect_error:
                return {"ok": False, "status": "failed", "error": connect_error["error"]}
            publishing.set()
            published = client.publish(TASKFLOW_TOPIC, yaml_text, qos=0)
            if published.rc != mqtt.MQTT_ERR_SUCCESS:
                return {"ok": False, "status": "failed", "error": "taskflow publish failed"}
            deadline = time.monotonic() + timeout_ms / 1000.0
            while not terminal.wait(0.1):
                if cancel.is_set():
                    return {"ok": False, "status": "cancelled", "error": "cancelled"}
                if time.monotonic() > deadline:
                    return {
                        "ok": False,
                        "status": "failed",
                        "error": f"waiting for robot terminal status timed out after {timeout_ms} ms",
                    }
            if cancel.is_set():
                return {"ok": False, "status": "cancelled", "error": "cancelled"}
            if outcome.get("ok"):
                return {
                    "ok": True, "status": "succeeded", "detail": str(outcome.get("detail") or ""),
                    "data": {"app_execution_id": execution_id} if execution_id else {},
                }
            return {"ok": False, "status": "failed", "error": str(outcome.get("detail") or "robot task failed")}
        finally:
            try:
                client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            client.loop_stop()


def build_ws_url(gateway_url: str, runner_id: str) -> str:
    if "://" not in gateway_url:
        gateway_url = f"http://{gateway_url}"
    parts = urllib.parse.urlsplit(gateway_url)
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
    if scheme not in ("ws", "wss"):
        raise ValueError(f"gateway URL must be http(s)/ws(s), got {gateway_url!r}")
    path = parts.path.rstrip("/") + "/v1/wet-lab-workflows/runners/connect"
    query = urllib.parse.urlencode({"runner_id": runner_id})
    return urllib.parse.urlunsplit((scheme, parts.netloc, path, query, ""))


class EdgeRunner:
    """Connects outbound to the MaaS wet-lab service and executes robot commands locally."""

    def __init__(
        self,
        gateway_url: str,
        api_key: str,
        runner_id: str,
        robots: dict[str, dict[str, Any]],
        *,
        reconnect_s: float = 3.0,
        heartbeat_s: float = 10.0,
        log_fn: Any = None,
    ):
        self.ws_url = build_ws_url(gateway_url, runner_id)
        self.api_key = api_key
        self.runner_id = runner_id
        self.robots = {str(k): normalize_endpoint(v) for k, v in robots.items()}
        self.reconnect_s = reconnect_s
        self.heartbeat_s = heartbeat_s
        self.log = log_fn or log.info
        self.motion = MotionControlClient(self.robots)
        self.recorder = RecorderManager(gateway_url, api_key, self.robots, log_fn=self.log)
        self.app_runner = MqttAppRunner(self.robots, lookup=self.recorder.lookup_task_uuid)

    # -- command handling ----------------------------------------------------

    def handle_command(self, msg: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
        op = str(msg.get("op") or "")
        params = dict(msg.get("params") or {})
        try:
            if op == "app.run_confirmed":
                if not params.get("app_execution_id"):
                    return {"ok": False, "status": "failed", "error": "missing app_execution_id"}
                return self.app_runner.run(params, cancel)
            if op == "app.run":
                return self.app_runner.run(params, cancel)
            if op == "gripper.precheck":
                return self.motion.precheck(params)
            if op == "gripper.exec":
                return self.motion.exec_gripper(params, cancel)
            if op == "recorder.start":
                return self.recorder.start(params)
            if op == "recorder.finish":
                return self.recorder.finish(params)
            return {"ok": False, "status": "failed", "error": f"unknown op {op!r}"}
        except Exception as exc:  # noqa: BLE001 - always answer the server
            return {"ok": False, "status": "failed", "error": str(exc)}

    def _execute(self, ws: Any, send_lock: threading.Lock, msg: dict[str, Any], active: dict[str, threading.Event]) -> None:
        cmd_id = str(msg.get("id") or "")
        cancel = threading.Event()
        active[cmd_id] = cancel
        self.log("command %s op=%s robot=%s", cmd_id, msg.get("op"), (msg.get("params") or {}).get("robot"))
        try:
            result = self.handle_command(msg, cancel)
        finally:
            active.pop(cmd_id, None)
        payload = {"type": "result", "id": cmd_id, **result}
        try:
            with send_lock:
                ws.send(json.dumps(payload))
        except Exception:  # noqa: BLE001 - the connection is gone
            pass

    def _session(self, ws: Any) -> None:
        send_lock = threading.Lock()
        active: dict[str, threading.Event] = {}
        ws.send(
            json.dumps(
                {
                    "type": "register",
                    "runner_id": self.runner_id,
                    "robots": sorted(self.robots),
                    "version": 1,
                    "confirmed_actions": True,
                    "chunk_recording": self.recorder.enabled,
                    "telemetry": self.recorder.enabled,
                }
            )
        )
        self.log("connected to %s as runner %s (robots: %s)", self.ws_url, self.runner_id, ", ".join(sorted(self.robots)))
        last_ping = time.monotonic()
        while True:
            try:
                raw = ws.recv(timeout=1.0)
            except TimeoutError:
                raw = None
            if raw is None:
                if time.monotonic() - last_ping >= self.heartbeat_s:
                    last_ping = time.monotonic()
                    with send_lock:
                        ws.send(json.dumps({"type": "ping", "at": time.time()}))
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "command":
                threading.Thread(
                    target=self._execute, args=(ws, send_lock, msg, active), daemon=True
                ).start()
            elif kind == "cancel":
                cancel = active.get(str(msg.get("id") or ""))
                if cancel is not None:
                    cancel.set()
            elif kind == "pong":
                continue

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        from websockets.sync.client import connect

        headers = {"Authorization": f"Api-Key {self.api_key}"}
        while stop_event is None or not stop_event.is_set():
            try:
                with connect(
                    self.ws_url,
                    additional_headers=headers,
                    open_timeout=10,
                    close_timeout=5,
                    ping_interval=None,
                    max_size=16 * 1024 * 1024,
                ) as ws:
                    self._session(ws)
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on any connection error
                self.log("runner connection lost: %s; reconnecting in %.1fs", exc, self.reconnect_s)
                if stop_event is not None:
                    stop_event.wait(self.reconnect_s)
                else:
                    time.sleep(self.reconnect_s)


def main(argv: list[str] | None = None) -> int:
    from vla_maas_robot.credentials import resolve_key

    parser = argparse.ArgumentParser(
        prog="maas-edge-runner",
        description="Run this host as an edge runner for the MaaS wet-lab workflow service.",
    )
    parser.add_argument("--gateway", default=os.environ.get("MAAS_WETLAB_GATEWAY") or os.environ.get("MAAS_GATEWAY_URL"),
                        help="MaaS wet-lab service URL (default: $MAAS_WETLAB_GATEWAY)")
    parser.add_argument("--key", default=None, help="tenant API key (default: $VLA_MAAS_API_KEY, then stored key)")
    parser.add_argument("--key-env", default="VLA_MAAS_API_KEY")
    parser.add_argument("--runner-id", required=True)
    parser.add_argument("--robots", default=None, help="g203=192.0.2.203,g202=192.0.2.202")
    parser.add_argument("--config", default=None, help="YAML with robots: {id: {ip, mqtt_port, gripper_port, gripper_token}}")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    args = parser.parse_args(argv)

    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    if not args.gateway:
        print("--gateway is required (or set MAAS_WETLAB_GATEWAY)")
        return 2
    key = resolve_key(args.gateway, args.key, args.key_env)
    if not key:
        print(f"no API key: pass --key, set ${args.key_env}, or run robotctl login --gateway {args.gateway}")
        return 2
    robots = load_robots(args.robots, args.config)
    if not robots:
        print("no robots configured: pass --robots g203=192.0.2.203,... or --config FILE")
        return 2
    runner = EdgeRunner(args.gateway, key, args.runner_id, robots)
    try:
        runner.run_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

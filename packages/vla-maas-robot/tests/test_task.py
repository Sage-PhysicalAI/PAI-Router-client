# SPDX-License-Identifier: MIT
"""CPU tests of the task API client; standard library HTTP server, no gateway imports."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from vla_maas_robot.task import TaskClient, TaskError


class _Handler(BaseHTTPRequestHandler):
    calls: list[dict] = []
    fail_next = False

    def log_message(self, *args):  # keep pytest output clean
        pass

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length)) if length else {}

    def _reply(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, body) -> None:
        self.calls.append(
            {
                "method": self.command,
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": body,
            }
        )

    def do_GET(self):
        self._record({})
        if self.path == "/v1/schemas/plan":
            self._reply(200, {"title": "Plan", "properties": {"schema": {"const": "maas-plan/1"}}})
        elif self.path == "/v1/schemas/task":
            self._reply(200, {"title": "Task", "properties": {"robot_id": {"type": "string"}}})
        elif self.path == "/v1/tasks/task_1":
            self._reply(200, {"task_id": "task_1", "state": "planned"})
        else:
            self._reply(404, {"error": "not found"})

    def do_POST(self):
        body = self._body()
        self._record(body)
        if self.fail_next:
            type(self).fail_next = False
            self._reply(401, {"error": "invalid API key"})
        elif self.path == "/v1/tasks":
            self._reply(201, {"task_id": "task_1", "state": "planned"})
        elif self.path.endswith("/subtasks/s1/result"):
            self._reply(200, {"task_id": "task_1", "state": "done"})
        elif self.path.startswith("/v1/tasks/task_1/cancel"):
            self._reply(200, {"task_id": "task_1", "state": "cancelled"})
        elif self.path.endswith("/observations"):
            self._reply(200, {"task_id": "task_1", "state": "observing"})
        else:
            self._reply(404, {"error": "not found"})


@pytest.fixture()
def server():
    _Handler.calls = []
    _Handler.fail_next = False
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_create_and_result_round_trip(server):
    client = TaskClient(server, "maas_test")
    task = client.create_task(
        "piper-01", "piper", "pick the tube", snapshot={"state": {"joint_pos": [0.0]}}, constraints={"max_seconds": 60}
    )
    assert task["task_id"] == "task_1"
    assert _Handler.calls[0]["method"] == "POST"
    assert _Handler.calls[0]["path"] == "/v1/tasks"
    assert _Handler.calls[0]["auth"] == "Api-Key maas_test"
    assert _Handler.calls[0]["body"]["robot_id"] == "piper-01"
    assert _Handler.calls[0]["body"]["constraints"] == {"max_seconds": 60}

    done = client.result("task_1", "s1", True, seconds=1.5, metrics={"episode_id": "e"})
    assert done["state"] == "done"
    assert _Handler.calls[-1]["body"] == {"success": True, "seconds": 1.5, "metrics": {"episode_id": "e"}}


def test_get_observations_cancel_and_schema(server):
    client = TaskClient(server, "k")
    assert client.get_task("task_1")["state"] == "planned"
    assert client.observations("task_1", {"state": {}}, subtask_id="s1", note="n")["state"] == "observing"
    assert _Handler.calls[-1]["body"] == {"snapshot": {"state": {}}, "subtask_id": "s1", "note": "n"}
    assert client.cancel("task_1", "operator")["state"] == "cancelled"
    assert "reason=operator" in _Handler.calls[-1]["path"]
    assert client.plan_schema()["properties"]["schema"]["const"] == "maas-plan/1"
    assert client.task_schema()["properties"]["robot_id"]["type"] == "string"


def test_errors_are_typed(server):
    client = TaskClient(server, "k")
    _Handler.fail_next = True
    with pytest.raises(TaskError) as excinfo:
        client.create_task("piper-01", "piper", "pick")
    assert excinfo.value.status == 401
    assert "invalid API key" in str(excinfo.value)
    with pytest.raises(TaskError) as missing:
        client.get_task("nope")
    assert missing.value.status == 404


def test_url_accepts_ws_and_bare_host():
    assert TaskClient("ws://maas:8810").url == "http://maas:8810"
    assert TaskClient("wss://maas.example.com").url == "https://maas.example.com"
    assert TaskClient("maas:8810/").url == "http://maas:8810"
    assert TaskClient("wss://maas.example.com/team/tasks/").url == "https://maas.example.com/team/tasks"
    with pytest.raises(ValueError):
        TaskClient("ftp://maas")


def test_model_pool_constraint_reaches_orchestrator(server):
    client = TaskClient(server)
    client.create_task("piper-01", "piper", "pick", constraints={"model_pool": "custom"})
    assert _Handler.calls[0]["body"]["constraints"]["model_pool"] == "custom"

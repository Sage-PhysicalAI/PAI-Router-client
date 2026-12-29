# SPDX-License-Identifier: MIT
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from vla_maas_robot.wetlab import WetLabClient, WetLabError, WetLabTimeout
from vla_maas_robot import wetlab_runner
from vla_maas_robot.wetlab_runner import (
    EdgeRunner,
    MotionControlClient,
    build_ws_url,
    classify_status,
    gripper_request_body,
    load_robots,
    validate_gripper_response,
    validate_gripper_status,
)


class FakeWetLabServer:
    """In-process stand-in for the MaaS wet-lab workflow API."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.run_state = "running"
        self.signals_received: list[dict] = []
        self.signals_sent: list[dict] = []
        self.nodes = [
            {"id": "start", "type": "start", "title": "start", "status": "succeeded"},
            {"id": "wait_demo_start_1", "type": "wait_signal", "title": "等信号", "signal": "DemoStart", "status": "waiting"},
            {"id": "end", "type": "end", "title": "end", "status": "pending"},
        ]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A003
                return

            def _send(self, payload, status=200, content_type="application/json"):
                raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(length) or b"{}") if length else {}

            def _record(self, body=None):
                outer.requests.append(
                    {"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"), "body": body}
                )

            def _authorized(self):
                if self.headers.get("Authorization") != "Api-Key maas_test":
                    self._send({"error": "invalid API key"}, 401)
                    return False
                return True

            def do_GET(self):  # noqa: N802
                self._record()
                if not self._authorized():
                    return
                path = self.path.split("?", 1)[0]
                if path == "/v1/wet-lab-workflows":
                    self._send({"workflows": [
                        {"name": "full_flow", "title": "全域流程", "description": "", "robots": ["g203", "g202"],
                         "signals": ["DemoStart", "FeedingDone", "FeedingReady"], "node_count": 26},
                    ]})
                elif path == "/v1/wet-lab-workflows/full_flow":
                    self._send({"name": "full_flow", "robots": ["g203", "g202"], "nodes": [], "edges": []})
                elif path == "/v1/wet-lab-workflows/runners":
                    self._send({"runners": [{"runner_id": "proteinlab-1", "robots": ["g203", "g202"], "pending_commands": 0}]})
                elif path == "/v1/wet-lab-runs/wlr_test":
                    self._send({
                        "run_id": "wlr_test", "workflow": "full_flow", "status": outer.run_state,
                        "nodes": outer.nodes, "signals_received": outer.signals_received,
                        "signals_sent": outer.signals_sent, "error": None,
                    })
                elif path == "/v1/wet-lab-runs/wlr_test/logs":
                    self._send({"run_id": "wlr_test", "workflow": "full_flow", "status": outer.run_state,
                                "nodes": outer.nodes, "events": [{"id": 1, "kind": "run.started", "node_id": None,
                                                                  "at": "2026-12-21T00:00:00Z", "data": {}}]})
                elif path == "/v1/wet-lab-runs/wlr_test/events":
                    body = (
                        'id: 1\nevent: run.started\ndata: {"id": 1, "kind": "run.started"}\n\n'
                        'event: end\ndata: {}\n\n'
                    )
                    self._send(body.encode(), content_type="text/event-stream")
                else:
                    self._send({"error": f"unknown run or path {path}"}, 404)

            def do_POST(self):  # noqa: N802
                body = self._body()
                self._record(body)
                if not self._authorized():
                    return
                path = self.path.split("?", 1)[0]
                if path == "/v1/wet-lab-workflows/full_flow/runs":
                    self._send({"run_id": "wlr_test", "workflow": "full_flow", "status": "running",
                                "nodes": outer.nodes, "signals_received": [], "signals_sent": [], "error": None}, 201)
                elif path == "/v1/wet-lab-runs/wlr_test/signals":
                    outer.signals_received.append({"signal": body["signal"], "payload": body.get("payload") or {},
                                                   "source": body.get("source"), "at": "2026-12-21T00:00:01Z"})
                    outer.run_state = "finished"
                    self._send({"accepted": True, "run_id": "wlr_test", "signal": body["signal"], "delivered_to": ["g203"]}, 202)
                elif path == "/v1/wet-lab-runs/wlr_test/cancel":
                    outer.run_state = "cancelled"
                    self._send({"run_id": "wlr_test", "workflow": "full_flow", "status": "cancelled", "nodes": outer.nodes})
                else:
                    self._send({"error": "not found"}, 404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def test_sdk_lifecycle_against_fake_gateway():
    with FakeWetLabServer() as fake:
        client = WetLabClient(fake.url, api_key="maas_test")
        workflows = client.list_workflows()
        assert workflows[0]["name"] == "full_flow"
        assert client.get_workflow("full_flow")["robots"] == ["g203", "g202"]
        assert client.runners()[0]["runner_id"] == "proteinlab-1"

        run = client.create_run("full_flow", callback_url="http://labos:8000/api/v1/signals", runner="proteinlab-1")
        assert run.run_id == "wlr_test" and run.workflow == "full_flow"
        create_body = [r for r in fake.requests if r["method"] == "POST" and r["path"].endswith("/runs")][0]["body"]
        assert create_body == {"callback_url": "http://labos:8000/api/v1/signals", "runner": "proteinlab-1"}

        accepted = run.signal("DemoStart", {"roundNo": 1}, source="LabOS")
        assert accepted == {"accepted": True, "run_id": "wlr_test", "signal": "DemoStart", "delivered_to": ["g203"]}
        signal_body = [r for r in fake.requests if r["path"].endswith("/signals")][0]["body"]
        assert signal_body == {"signal": "DemoStart", "payload": {"roundNo": 1}, "source": "LabOS"}

        received = run.wait_for_signal("DemoStart", timeout=5)
        assert received["signal"] == "DemoStart" and received["payload"] == {"roundNo": 1}
        final = run.wait(timeout=5)
        assert final["status"] == "finished"

        logs = run.logs()
        assert logs["events"][0]["kind"] == "run.started"
        events = run.events()
        assert events[0]["event"] == "run.started"

        cancelled = run.cancel("operator stop")
        assert cancelled["status"] == "cancelled"


def test_sdk_errors_and_timeouts():
    with FakeWetLabServer() as fake:
        bad = WetLabClient(fake.url, api_key="wrong")
        with pytest.raises(WetLabError) as info:
            bad.list_workflows()
        assert info.value.status == 401
        assert "invalid API key" in str(info.value)

        client = WetLabClient(fake.url, api_key="maas_test")
        with pytest.raises(WetLabError) as info:
            client.get_run("missing")
        assert info.value.status == 404

        with pytest.raises(WetLabTimeout):
            client.wait_for_signal("wlr_test", "NeverArrives", timeout=0.2, poll_s=0.1)

        unreachable = WetLabClient("http://127.0.0.1:1", api_key="k", timeout_s=1)
        with pytest.raises(WetLabError) as info:
            unreachable.list_workflows()
        assert info.value.status == 0


def test_robotctl_wetlab_cli(capsys):
    from vla_maas_robot import robotctl

    with FakeWetLabServer() as fake:
        assert robotctl.main(["wetlab", "list", "--gateway", fake.url, "--key", "maas_test"]) == 0
        out = capsys.readouterr().out
        assert "full_flow" in out and "g203, g202" in out

        assert robotctl.main(["wetlab", "show", "full_flow", "--gateway", fake.url, "--key", "maas_test"]) == 0
        assert '"robots"' in capsys.readouterr().out

        assert robotctl.main([
            "wetlab", "run", "full_flow", "--gateway", fake.url, "--key", "maas_test",
            "--robot", "g203=g203", "--callback-url", "http://labos:8000/api/v1/signals",
        ]) == 0
        assert capsys.readouterr().out.strip() == "wlr_test"

        assert robotctl.main([
            "wetlab", "signal", "wlr_test", "DemoStart", "--payload", '{"roundNo": 1}',
            "--gateway", fake.url, "--key", "maas_test",
        ]) == 0
        assert "accepted DemoStart" in capsys.readouterr().out

        assert robotctl.main(["wetlab", "status", "wlr_test", "--gateway", fake.url, "--key", "maas_test"]) == 0
        out = capsys.readouterr().out
        assert "status=finished" in out and "wait_demo_start_1" in out

        assert robotctl.main(["wetlab", "logs", "wlr_test", "--gateway", fake.url, "--key", "maas_test"]) == 0
        assert "run.started" in capsys.readouterr().out

        assert robotctl.main(["wetlab", "cancel", "wlr_test", "--gateway", fake.url, "--key", "maas_test"]) == 0
        assert "status=cancelled" in capsys.readouterr().out

        assert robotctl.main(["wetlab", "runners", "--gateway", fake.url, "--key", "maas_test"]) == 0
        assert "proteinlab-1" in capsys.readouterr().out

        # A bad key surfaces as exit code 2 with the error message.
        assert robotctl.main(["wetlab", "list", "--gateway", fake.url, "--key", "wrong"]) == 2
        assert "invalid API key" in capsys.readouterr().out


# -- edge runner ---------------------------------------------------------------


def test_classify_status_and_gripper_rules():
    assert classify_status("taskflow/x/status", b'{"task_state": "succeeded"}')["ok"] is True
    assert classify_status("taskflow/x/status", b'{"task_state": "running"}') is None
    assert classify_status("taskflow/x/status", b'{"task_state": "running", "error_msg": ""}') is None
    assert classify_status("taskflow/x/status", b'{"task_state": "running", "error_msg": "lost" }')["ok"] is False
    assert classify_status("taskflow/x/status", b'{"task_end_ts_ms": 1}')["ok"] is True
    assert classify_status("taskflow/taskflow_yaml", b'{"task_state": "succeeded"}') is None
    assert classify_status("taskflow/x/status", b"navigation failed")["ok"] is False

    body = gripper_request_body(arm="left", opening=0.65, completion_mode="none", timeout_ms=15000)
    assert body["opening_percent"] == 65.0 and body["wait_for_completion"] is False and body["completion_mode"] == "target"
    assert gripper_request_body(arm="left", opening=0, completion_mode="target", timeout_ms=1000)["completion_timeout_s"] == 0.5

    status = {"motion_enabled": True, "gripper_control": {"completion_confirmation": {"schema_version": 1, "modes": ["target"]}}}
    assert validate_gripper_status(status, [{"completion_mode": "none"}]) is None
    assert "not listed" in validate_gripper_status(status, [{"completion_mode": "target_or_stable"}])
    assert "motion_enabled" in validate_gripper_status({"motion_enabled": False}, [])

    ok = {
        "arm": "left", "opening_percent": 65.0, "executed": True, "motion_enabled": True,
        "completion": {"confirmed": True, "status": "succeeded", "reason": "target_reached", "mode": "target",
                       "target_position_rad": 0.1, "final_position_rad": 0.1, "error_rad": 0.0},
    }
    assert validate_gripper_response(ok, arm="left", opening=0.65, completion_mode="target") is None
    assert validate_gripper_response(ok, arm="left", opening=0.5, completion_mode="target") is not None
    assert validate_gripper_response(dict(ok, executed=False), arm="left", opening=0.65, completion_mode="target") is not None


def test_build_ws_url_and_load_robots(tmp_path):
    assert build_ws_url("https://gw.example.com", "proteinlab-1") == \
        "wss://gw.example.com/v1/wet-lab-workflows/runners/connect?runner_id=proteinlab-1"
    assert build_ws_url("http://10.0.0.1:18850/", "r1") == \
        "ws://10.0.0.1:18850/v1/wet-lab-workflows/runners/connect?runner_id=r1"

    robots = load_robots("g203=192.0.2.203,g202=192.0.2.202", None)
    assert robots["g203"] == {"ip": "192.0.2.203", "mqtt_port": 1883, "gripper_port": 18765, "gripper_token": ""}
    assert sorted(robots) == ["g202", "g203"]

    config = tmp_path / "robots.yaml"
    config.write_text(
        "robots:\n  g203:\n    ip: 192.0.2.203\n    gripper_port: 18766\n    gripper_token: tok\n",
        encoding="utf-8",
    )
    robots = load_robots(None, str(config))
    assert robots["g203"]["gripper_port"] == 18766 and robots["g203"]["gripper_token"] == "tok"


class FakeMotionControl:
    def __init__(self):
        self.requests: list[dict] = []
        self.status = {"motion_enabled": True, "gripper_control": {"completion_confirmation": {"schema_version": 1, "modes": ["target", "target_or_stable"]}}}
        self.response = {"arm": "left", "opening_percent": 0.0, "executed": True, "motion_enabled": True, "message": "ok"}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A003
                return

            def _send(self, payload):
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                outer.requests.append({"method": "GET", "path": self.path, "token": self.headers.get("X-Auth-Token")})
                self._send(outer.status)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({"method": "POST", "path": self.path, "token": self.headers.get("X-Auth-Token"), "body": body})
                self._send(outer.response)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def test_motion_control_client_precheck_and_exec():
    with FakeMotionControl() as mc:
        robots = {"g203": {"ip": "127.0.0.1", "mqtt_port": 1883, "gripper_port": mc.port, "gripper_token": "tok"}}
        client = MotionControlClient(robots)
        assert client.precheck({"robot": "g203", "nodes": [{"completion_mode": "none"}]})["ok"] is True
        assert mc.requests[0]["token"] == "tok"

        result = client.exec_gripper(
            {"robot": "g203", "arm": "left", "opening": 0.0, "completion_mode": "none",
             "timeout_ms": 15000, "no_check_delay_ms": 0},
            threading.Event(),
        )
        assert result["ok"] is True and result["status"] == "accepted_without_confirmation"
        post = [r for r in mc.requests if r["method"] == "POST"][0]
        assert post["path"] == "/api/gripper" and post["body"]["opening_percent"] == 0.0
        assert post["body"]["confirm_motion"] is True

        mc.status = {"motion_enabled": False}
        result = client.precheck({"robot": "g203", "nodes": []})
        assert result["ok"] is False and "motion_enabled" in result["error"]

        unknown = client.precheck({"robot": "g999", "nodes": []})
        assert unknown["ok"] is False and "not configured" in unknown["error"]


def test_edge_runner_websocket_session():
    from websockets.sync.server import serve

    with FakeMotionControl() as mc:
        received: list[dict] = []
        done = threading.Event()

        def handler(ws):
            register = json.loads(ws.recv(timeout=5))
            received.append(register)
            ws.send(json.dumps({"type": "command", "id": "c1", "op": "gripper.precheck",
                                "params": {"robot": "g203", "nodes": [{"completion_mode": "none"}]}}))
            ws.send(json.dumps({"type": "command", "id": "c2", "op": "gripper.exec",
                                "params": {"robot": "g203", "arm": "left", "opening": 0.0, "completion_mode": "none",
                                           "timeout_ms": 15000, "no_check_delay_ms": 0}}))
            results = {}
            while len(results) < 2:
                msg = json.loads(ws.recv(timeout=10))
                if msg.get("type") == "result":
                    results[msg["id"]] = msg
            received.append(results)
            done.set()
            time.sleep(0.3)

        server = serve(handler, "127.0.0.1", 0)
        port = server.socket.getsockname()[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            robots = {"g203": {"ip": "127.0.0.1", "mqtt_port": 1883, "gripper_port": mc.port, "gripper_token": ""}}
            runner = EdgeRunner(f"http://127.0.0.1:{port}", "maas_test", "proteinlab-1", robots, log_fn=lambda *a: None)
            stop = threading.Event()
            runner_thread = threading.Thread(target=runner.run_forever, kwargs={"stop_event": stop}, daemon=True)
            runner_thread.start()
            assert done.wait(10), "runner did not answer commands"
            stop.set()
            server.shutdown()
        finally:
            server.shutdown()
        register = received[0]
        assert register["type"] == "register" and register["runner_id"] == "proteinlab-1" and register["robots"] == ["g203"]
        results = received[1]
        assert results["c1"]["ok"] is True and results["c1"]["status"] == "succeeded"
        assert results["c2"]["ok"] is True and results["c2"]["status"] == "accepted_without_confirmation"
        assert runner.ws_url.endswith("/v1/wet-lab-workflows/runners/connect?runner_id=proteinlab-1")

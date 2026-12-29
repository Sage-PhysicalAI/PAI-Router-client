# SPDX-License-Identifier: MIT
import json

import pytest

from vla_maas_robot.wetlab import WetLabClient
from vla_maas_robot.wetlab_runner import confirmed_status


def test_only_matching_robot_success_is_terminal():
    def classify(topic="taskflow/demo/status", **fields):
        return confirmed_status(topic, json.dumps({"message": fields}).encode(), "new")

    assert classify(task_state="succeeded") is None
    assert classify(app_execution_id="old", task_state="succeeded") is None
    assert classify(app_execution_id="new", task_state="running", task_end_ts_ms=1) is None
    assert classify(app_execution_id="new", detail="success") is None
    assert classify("taskflow/log", app_execution_id="new", task_state="succeeded") is None
    assert not classify(app_execution_id="new", task_state="failed")["ok"]
    assert not classify(app_execution_id="new", task_state="succeeded", error_msg="blocked")["ok"]
    assert classify(app_execution_id="new", task_state="succeeded")["ok"]


def test_planner_preview_never_dispatches(monkeypatch):
    client = WetLabClient("http://localhost", "dummy")
    catalog = {"instructions": {"Open the fridge door": [3, 4], "Close the fridge door": [8]}}
    monkeypatch.setattr(client, "list_actions", lambda: catalog)
    assert client.plan_action("Open the fridge door.", planner=lambda request: {"blocks": [3, 4]}) == [3, 4]
    for bad in ([8], [4, 3], [3, 4.0], [18], None):
        with pytest.raises(ValueError):
            client.plan_action("  OPEN   THE fridge Door! ", planner=lambda request: {"blocks": bad})


def test_action_cli(monkeypatch, capsys):
    from types import SimpleNamespace
    from vla_maas_robot import robotctl

    def fake(self, **kwargs):
        assert kwargs == {"runner": "edge", "blocks": [3, 4], "instruction": None}
        return SimpleNamespace(run_id="wlr_action")

    monkeypatch.setattr(WetLabClient, "run_action", fake)
    assert robotctl.main([
        "wetlab", "action", "--blocks", "3", "4", "--runner", "edge",
        "--gateway", "http://localhost", "--key", "dummy",
    ]) == 0
    assert capsys.readouterr().out.strip() == "wlr_action"


def test_action_client(monkeypatch):
    client = WetLabClient("http://localhost", "dummy")
    calls = []

    def request(method, path, body):
        calls.append((method, path, body))
        return {"run_id": "test", "workflow": "action_3_4", "status": "running"}

    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(ValueError):
        client.run_action(runner="edge", blocks=[3], instruction="开冰箱门")
    run = client.run_action(runner="edge", blocks=[3, 4])
    assert run.run_id == "test"
    assert calls == [("POST", "/v1/wet-lab-actions/runs", {"runner": "edge", "blocks": [3, 4]})]

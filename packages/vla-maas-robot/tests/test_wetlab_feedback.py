# SPDX-License-Identifier: MIT
"""Only in-process broker doubles and synthetic SSH output."""
import json
import threading
from types import SimpleNamespace

import pytest

from vla_maas_robot.wetlab_recorder import RecorderManager
from vla_maas_robot.wetlab_runner import MqttAppRunner, TaskFeedback

TOPIC = "taskflow/demo/status"
APP = "01234567-1234-4123-8123-012345678901"
TASK = "01234567-1234-4123-8123-012345678902"
REG = ("I1225 13:48:00.321837 10502 task_flow_service.cpp:542] [task_flow_service]"
       f"register running app_execution_id={APP} task_uuid={TASK}")


def packet(**data):
    return json.dumps(data).encode()


@pytest.mark.parametrize("fields", [
    {"task_state": "succeeded"}, {"status": "finished"}, {"result": "success"},
    {"status": "workflow_done", "result": "success"}, {"state": "completed"},
    {"task_state": 4, "result": "success", "dds_task_state": 4},
])
def test_matched_success(fields):
    assert TaskFeedback(APP).receive(TOPIC, packet(app_execution_id=APP, message=fields))["ok"]


@pytest.mark.parametrize("fields", [
    {"status": "running", "result": "success"}, {"task_state": 4},
    {"dds_task_state": 4}, {"task_end_ts_ms": 1}, {"detail": "success"},
    {"task_state": "succeeded", "dds_task_state": 3}, {"status": "workflow_done"},
    {"task_type": "sub_task", "status": "finished"},
    {"app_execution_id": "other", "task_state": "succeeded"},
    {"status": "finished", "result": "unknown"},
])
def test_no_advancement(fields):
    assert TaskFeedback(APP).receive(TOPIC, packet(app_execution_id=APP, message=fields)) is None


@pytest.mark.parametrize("fields", [
    {"task_state": "succeeded", "status": "failed"},
    {"status": "finished", "result": "cancelled"},
    {"state": "success", "error_msg": "blocked"},
    {"result": "success", "dds_task_state": 5},
    {"status": "finished", "ok": False},
])
def test_failure_wins(fields):
    assert not TaskFeedback(APP).receive(TOPIC, packet(app_execution_id=APP, message=fields))["ok"]


def test_binding_per_dispatch():
    session = TaskFeedback(APP)
    finish = packet(task_uuid=TASK, message={"task_state": "succeeded", "dds_task_state": 4})
    assert session.receive(TOPIC, packet(task_uuid=TASK, status="running")) is None
    assert session.receive(TOPIC, finish) is None
    assert session.receive(TOPIC, packet(app_execution_id=APP, task_uuid=TASK, status="running")) is None
    assert session.receive(TOPIC, packet(app_execution_id="other", task_uuid=TASK, result="success")) is None
    assert session.receive(TOPIC, packet(app_execution_id=APP, task_uuid="other", result="success")) is None
    assert session.receive(TOPIC, finish)["ok"]
    assert TaskFeedback("other").receive(TOPIC, finish) is None


@pytest.mark.parametrize("rc,text,expected", [
    (0, REG, TASK), (1, REG, None), (0, REG.replace("register", "unregister"), None),
    (0, REG + "\n" + REG.replace(TASK, APP), None), (0, REG.replace(APP, TASK), None),
    (0, REG + "\n" + REG.replace(APP, TASK), None),
])
def test_registration(rc, text, expected):
    def lookup(rec, script, timeout):
        assert rec.host == "127.0.0.1" and APP not in script and TASK not in script
        assert script.startswith("tail ") and "register running" in script
        return rc, text

    m = RecorderManager("", "", {"g203": {"ip": "127.0.0.1"}}, ssh_fn=lookup)
    m.config.enabled = True
    assert m.lookup_task_uuid("g203", APP) == expected


def test_no_match_on_lookup_failure():
    def unavailable(*args):
        raise TimeoutError

    f = TaskFeedback(APP, "g203", unavailable)
    assert f.receive(TOPIC, packet(task_uuid=TASK, result="success")) is None
    assert f.receive(TOPIC, packet(app_execution_id=APP, result="success"))["ok"]


@pytest.mark.parametrize("mode", ["success", "failed", "refused", "cancel", "no_confirmation"])
def test_mqtt_lifecycle(monkeypatch, mode):
    import paho.mqtt.client as mqtt

    calls = []
    cancel = threading.Event()

    class LocalClient:
        def __init__(self, *a, **kw):
            pass

        def connect(self, host, *a, **kw):
            assert host == "127.0.0.1"

        def loop_start(self):
            self.on_connect(self, None, None, 0, None)

        def subscribe(self, topic, qos):
            assert topic == "taskflow/#"
            self.on_subscribe(self, None, 1, [SimpleNamespace(is_failure=mode == "refused")], None)

        def publish(self, topic, raw, qos):
            calls.append(topic)
            assert raw == "offline-only"

            def send(data, retain=False):
                self.on_message(self, None, SimpleNamespace(topic=TOPIC, payload=data, retain=retain))

            send(packet(app_execution_id=APP, status="finished"), True)
            send(packet(app_execution_id="old", status="finished"))
            send(packet(task_uuid="old", status="finished"))
            if mode != "no_confirmation":
                send(packet(task_uuid=TASK, message={"task_state": "failed" if mode == "failed" else "succeeded"}))
            if mode == "cancel":
                cancel.set()
            return SimpleNamespace(rc=0)

        def disconnect(self):
            pass

        def loop_stop(self):
            pass

    monkeypatch.setattr(mqtt, "Client", LocalClient)
    runner = MqttAppRunner({"g203": {"ip": "127.0.0.1"}}, lambda robot, app: TASK)
    result = runner.run(dict(robot="g203", app_execution_id=APP, yaml="offline-only", timeout_ms=1000), cancel)
    assert calls == ([] if mode == "refused" else ["taskflow/taskflow_yaml"])
    assert result["ok"] == (mode == "success")
    if mode == "success":
        assert result["data"]["app_execution_id"] == APP
        assert "confirmed_by_bound_task" in result["detail"]
    if mode == "no_confirmation":
        assert "timed out" in result["error"]



def test_reject_duplicate_ids_and_partial_reports():
    f = TaskFeedback(APP)
    assert f.receive(TOPIC, b'{"app_execution_id":"old","app_execution_id":"' + APP.encode() +
                     b'","task_state":"succeeded"}') is None
    assert f.receive(TOPIC, packet(app_execution_id=APP, status="success", message={"dds_sub_task_state": 4})) is None
    assert f.receive(TOPIC, packet(app_execution_id=APP, status="running", task_uuid="placeholder")) is None
    assert f.receive(TOPIC, packet(task_uuid="placeholder", status="finished")) is None


def test_unrelated_early_packet_cannot_exhaust_one_lookup():
    attempts = iter([None, TASK])
    f = TaskFeedback(APP, "g203", lambda *args: next(attempts))
    assert f.receive(TOPIC, packet(task_uuid="old", result="success")) is None
    assert f.receive(TOPIC, packet(task_uuid=TASK, result="success"))["ok"]


def g2_wire(state, task=TASK, **overrides):
    msg = dict(app_execution_id=APP, task_id=task, task_state=state,
               dds_task_state=3 if state == "running" else 4,
               task_end_ts_ms=0 if state == "running" else 1234, error_msg="")
    msg.update(overrides)
    return packet(task_uuid="taskflow", task_type="task_flow", message=msg)


def test_g2_wire_terminal_and_registration():
    f = TaskFeedback(APP)
    assert f.receive(TOPIC, g2_wire("running")) is None
    assert f.task_uuid == TASK
    assert f.receive(TOPIC, g2_wire("succeed", task=APP)) is None
    assert f.receive(TOPIC, g2_wire("succeed", app_execution_id="old")) is None
    assert f.receive(TOPIC, g2_wire("succeed"))["ok"]


@pytest.mark.parametrize("fields", [
    {"task_end_ts_ms": 0}, {"dds_task_state": 3}, {"task": ""},
    {"app_execution_id": "old"}, {"dds_task_state": 5}, {"error_msg": "blocked"},
    {"status": "failed"}, {"task_end_ts_ms": None},
])
def test_g2_wire_reject_incomplete_or_conflicting(fields):
    result = TaskFeedback(APP).receive(TOPIC, g2_wire("succeed", **fields))
    assert not result or not result["ok"]

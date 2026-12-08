"""Manual subtask controls must be validated before any motion confirmation."""
from types import SimpleNamespace

import pytest

from vla_maas_robot import robotctl
from vla_maas_robot.config import GatewayConfig, RobotConfig


@pytest.fixture
def cli(monkeypatch):
    cfg = RobotConfig(robot_id="quanta-test", driver={"kind": "mock"}, cameras={},
                      gateway=GatewayConfig(url="ws://unused"))
    monkeypatch.setattr(robotctl, "load_robot_config", lambda _: cfg)
    monkeypatch.setattr(robotctl.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    return ["task", "--robot", "unused.yaml", "--orchestrator", "http://unused",
            "--instruction", "move the tray", "--mode", "dry_run"]


@pytest.mark.parametrize("flags", [
    ["--ask-success"],
    ["--execution-profiles", "map.yaml"],
    ["--execution-profiles", "map.yaml", "--ask-success", "--plan-only"],
])
def test_finish_key_invalid_combinations_fail_before_confirmation(monkeypatch, cli, flags):
    monkeypatch.setattr(robotctl, "_confirm", lambda *_: pytest.fail("must validate before motion confirmation"))
    assert robotctl.main(cli + flags + ["--finish-on-enter"]) == 2


def test_finish_key_requires_terminal_before_confirmation(monkeypatch, cli):
    monkeypatch.setattr(robotctl.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(robotctl, "_confirm", lambda *_: pytest.fail("must validate before motion confirmation"))
    assert robotctl.main(cli + ["--execution-profiles", "map.yaml", "--ask-success",
                                "--finish-on-enter"]) == 2


def test_finish_key_reaches_process_runner_with_success_confirmation(monkeypatch, cli):
    from vla_maas_robot import task_processes

    seen = {}
    monkeypatch.setattr(robotctl, "_confirm", lambda *_: True)
    monkeypatch.setattr(task_processes, "run_task_processes", lambda cfg, **kw: seen.update(kw) or 0)
    assert robotctl.main(cli + ["--execution-profiles", "map.yaml", "--ask-success",
                                "--finish-on-enter"]) == 0
    assert seen["finish_on_enter"] is True
    assert callable(seen["ask_success"])
    assert not seen["stop"].is_set()

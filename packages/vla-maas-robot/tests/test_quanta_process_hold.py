"""The operator probe defaults to feedback only, even with a motion-enabled YAML."""
import importlib.util
from pathlib import Path
import threading
from types import SimpleNamespace

import numpy as np
import pytest

spec = importlib.util.spec_from_file_location(
    "quanta_process_hold", Path(__file__).resolve().parents[3] / "tools/quanta_process_hold.py"
)
probe_tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe_tool)


def config(tmp_path):
    return SimpleNamespace(robot_id="quanta-test", driver={
        "kind": "quanta_x1_pro", "motion_enabled": True, "native_home": False,
        "keep_enabled_on_exit": True, "heartbeat_state_file": str(tmp_path / "lease.json"),
        "state_dir": str(tmp_path),
    })


def test_preview_never_constructs_control_driver(monkeypatch, tmp_path):
    created = []

    class Observer:
        session = sdk = None

        def connect(self):
            pass

        def read_state(self):
            return SimpleNamespace(joint_pos=np.zeros(12), bimanual_eef_pose=np.tile([0, 0, 0, 0, 0, 0, 1], 2))

        def close(self):
            pass

    def make(options):
        created.append(options)
        assert options["kind"] == "quanta_x1_pro_eef"
        assert options["motion_enabled"] is False
        return Observer()

    monkeypatch.setattr(probe_tool, "make_driver", make)
    result = probe_tool.probe(config(tmp_path), take_control=False, seconds=2, stop=threading.Event())
    assert len(created) == 1
    assert result["commands_sent"] == 0 and not result["control_session_created"]


@pytest.mark.parametrize("change", [
    {"startup_lift_m": 0.33}, {"native_home": True}, {"keep_enabled_on_exit": False},
    {"heartbeat_state_file": None},
])
def test_probe_refuses_startup_motion_or_unshared_lease_before_hardware(monkeypatch, tmp_path, change):
    cfg = config(tmp_path)
    cfg.driver.update(change)
    monkeypatch.setattr(probe_tool, "make_driver", lambda _: pytest.fail("must not open hardware"))
    with pytest.raises(ValueError):
        probe_tool.probe(cfg, take_control=True, seconds=2, stop=threading.Event())


@pytest.mark.parametrize("kind,mode", [
    ("quanta_x1_pro", "joint_pos"), ("quanta_x1_pro_eef", "bimanual_eef_pose"),
])
def test_hold_uses_pre_handoff_feedback_without_gripper_or_home(monkeypatch, tmp_path, kind, mode):
    state = SimpleNamespace(joint_pos=np.full(12, 0.15),
                            bimanual_eef_pose=np.tile([0.1, 0.2, 0.3, 0, 0, 0, 1], 2))
    commands, closed, holds = [], [], []

    class Driver:
        sdk = session = None
        spec = SimpleNamespace(joint_limits=np.tile([-2, 2], (12, 1)))

        def __init__(self, motion):
            self.motion = motion

        def connect(self):
            if self.motion:
                self.session = SimpleNamespace(client_id="shared", control_mode=1 if mode == "joint_pos" else 0)

        def read_state(self):
            return state

        def prepare_run(self, stop):
            return True

        def command(self, cmd):
            commands.append(cmd)

        def hold(self):
            holds.append(True)

        def close(self):
            closed.append(self.motion)

    class OneTickStop(threading.Event):
        def wait(self, timeout=None):
            self.set()
            return True

    monkeypatch.setattr(probe_tool, "make_driver", lambda opts: Driver(opts["motion_enabled"]))
    cfg = config(tmp_path)
    cfg.driver.update(kind=kind, motion_enabled=False)
    result = probe_tool.probe(cfg, take_control=True, seconds=2, stop=OneTickStop())
    assert len(commands) == 1 and commands[0].mode == mode
    np.testing.assert_array_equal(commands[0].target, getattr(state, mode))
    assert commands[0].gripper is None
    assert result["commands_sent"] == 1 and result["policy_inferences"] == 0
    assert closed == [True, False] and holds == [True]

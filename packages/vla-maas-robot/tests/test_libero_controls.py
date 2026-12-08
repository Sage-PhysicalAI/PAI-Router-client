# SPDX-License-Identifier: MIT
"""Simulation-only controls cannot leak into a hardware pose/joint path."""

from dataclasses import replace

import numpy as np
import pytest
from vla_maas_protocol import Provides, Requirements, ServerHello

from vla_maas_robot.adapter import Calibration, RobotAdapter
from vla_maas_robot.driver import Command, RobotSpec, RobotState
from vla_maas_robot.safety import SafetyConfig, SafetyError, SafetyFilter


def spec():
    return RobotSpec("libero_panda", 7, np.tile([-3, 3], (7, 1)), np.ones(7),
                     modes=("libero_osc",), simulation=True, has_gripper=False)


def adapter():
    value = RobotAdapter(spec(), ["front", "wrist"])
    value.configure(ServerHello("pi05_libero", Requirements(state=["eef_pose"]),
                                Provides(space="libero_osc", fields=["libero_osc"], mode="normalized_delta")))
    return value


def test_native_control_survives_adapter_and_safety_without_clipping_or_gripper_conversion():
    raw = np.array([[0.1, -0.2, 0.3, 0.4, -0.5, 0.6, -0.25],
                    [1.2, -1.1, 0.0, -0.3, 0.4, -0.5, 1.15]], dtype=np.float32)
    commands = adapter().to_commands({"space": "libero_osc", "mode": "normalized_delta",
                                      "actions": {"libero_osc": raw}})
    safety = SafetyFilter(spec(), SafetyConfig(start_mode="live"), 20)
    state = RobotState(0, np.zeros(7))
    filtered = [safety.filter(command, state) for command in commands]
    np.testing.assert_array_equal(np.stack([command.target for command in filtered]), raw)
    assert all(command.gripper is None for command in filtered)
    assert safety.stats.clamped == 0


def test_libero_controls_require_explicit_simulation_opt_in_and_mode():
    with pytest.raises(ValueError, match="reserved"):
        replace(spec(), simulation=False)
    with pytest.raises(ValueError, match="reserved"):
        replace(spec(), embodiment="panda")
    with pytest.raises(ValueError, match="normalized_delta"):
        adapter().to_commands({"space": "libero_osc", "mode": "absolute", "actions": {"libero_osc": np.zeros((1, 7))}})
    with pytest.raises(ValueError, match="gripper"):
        adapter().to_commands({"space": "libero_osc", "mode": "normalized_delta",
                               "actions": {"libero_osc": np.zeros((1, 7)), "gripper": np.ones((1, 1))}})
    with pytest.raises(SafetyError, match="live or dry_run"):
        SafetyFilter(spec(), SafetyConfig(start_mode="slow"), 20).filter(Command("libero_osc", np.zeros(7)),
                                                                        RobotState(0, np.zeros(7)))


def test_libero_state_preserves_native_quaternion_sign_and_precision():
    value = adapter()
    pose = np.array([0.1, 0.2, 0.3, 0.0, 0.0, np.sqrt(0.75), -0.5])
    obs = value.build_obs(RobotState(0, np.zeros(7), eef_pose=pose), {}, seq=1, instruction="go", episode_id="e")
    np.testing.assert_array_equal(obs["state"]["eef_pose"], pose)
    with pytest.raises(ValueError, match="native frame"):
        RobotAdapter(spec(), [], Calibration(base_xyz=(1, 0, 0)))

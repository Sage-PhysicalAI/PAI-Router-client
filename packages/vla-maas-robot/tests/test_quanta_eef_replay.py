# SPDX-License-Identifier: MIT
"""Replay a real pre-fix chunk through the loop, without SDKs or network I/O.

The historical feedback initializes an ideal target-following stub. It is not
a dynamics simulator or evidence that the new trajectory completes the task.
"""

import json
import time
from pathlib import Path

import numpy as np

from vla_maas_protocol import Provides, Requirements, ServerHello
from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.driver import FunctionDriver, RobotSpec, RobotState
from vla_maas_robot.loop import ControlLoop, LoopConfig
from vla_maas_robot.safety import SafetyConfig, SafetyFilter


FIXTURE = Path(__file__).parent / "fixtures" / "quanta_eef_pre_prefix_chunk.json"


def test_recorded_chunk_selects_twelve_source_targets_before_retiming():
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    actions = {name: np.asarray(value) for name, value in recorded["actions"].items()}
    poses, grippers = actions["bimanual_eef_pose"], actions["gripper"]
    assert poses.shape == (32, 14) and grippers.shape == (32, 2)
    # The tail in this real chunk is materially different: using all 32 rows
    # would send at least one arm over 20 cm from the selected prefix endpoint.
    assert max(np.linalg.norm(poses[31, o:o + 3] - poses[11, o:o + 3]) for o in (0, 7)) > .20

    pose = np.asarray(recorded["feedback"]["bimanual_eef_pose"])
    grip = np.asarray(recorded["feedback"]["gripper"])
    sent, holds = [], []
    spec = RobotSpec(
        "quanta_x1_pro", 12, np.array([[-3., 3.]] * 12), np.ones(12),
        modes=("bimanual_eef_pose",), has_eef_pose=False,
        has_bimanual_eef_pose=True, advertise_joint_state=False,
        gripper_channels=2, gripper_range=tuple(recorded["contract"]["gripper_raw_range"]),
        pose_frames=recorded["contract"]["pose_frames"],
    )

    def read_state():
        return RobotState(time.monotonic(), np.zeros(12), gripper=grip.copy(),
                          bimanual_eef_pose=pose.copy())

    def command(cmd):
        nonlocal pose, grip
        sent.append(cmd)
        pose, grip = cmd.target.copy(), cmd.gripper.copy()

    driver = FunctionDriver(spec, read_state, command, hold=lambda: holds.append(True))

    class RecordedClient:
        server = ServerHello(
            model="recorded_wallx_eef",
            requires=Requirements(state=["bimanual_eef_pose", "gripper"]),
            provides=Provides(space="bimanual_eef_pose", fields=["bimanual_eef_pose", "gripper"],
                              horizon=32, control_hz=recorded["contract"]["control_hz"]),
        )
        last_rtt_ms = 0.
        request_timeout_s = 1.

        def __init__(self):
            self.requests = 0

        def request(self, observation):
            self.requests += 1
            if self.requests == 1:
                return {"space": "bimanual_eef_pose", "actions": actions}
            return {"type": "stop", "reason": "recording exhausted"}

    client = RecordedClient()
    adapter = RobotAdapter(spec, [])
    adapter.configure(client.server)
    # Accelerate wall-clock scheduling only; use the real slow-mode per-row
    # limits and raw G-gripper range. Nothing connects to a physical device.
    hz = 1000
    safety = SafetyFilter(spec, SafetyConfig(
        start_mode="slow", slow_scale=.2, max_eef_step_m=.005,
        max_eef_angle_rad=.05, max_gripper_step_normalized=.05,
        stop_on_rate_limit=False,
    ), hz)
    config = LoopConfig(control_hz=hz, execute_steps=12, prefetch_threshold=0,
                        in_flight=1, chunk_clock="commands", retime_bimanual_eef=True)
    stats = ControlLoop(driver, {}, adapter, safety, client, config, log=lambda _: None).run_episode(
        "Offline replay of a recorded numeric action chunk", max_steps=3000,
    )

    assert stats.stopped == "gateway stop: recording exhausted"
    assert stats.inferences == 1 and client.requests == 2
    assert stats.dropped_rows == 0 and holds
    # Cutting after interpolation would retain only 12 inserted commands and
    # lose source endpoints. Cutting nowhere would include source rows 12..31.
    assert stats.commands_sent == len(sent) > 12
    endpoints = [cmd for cmd in sent if cmd.meta["retime_fraction"] == 1]
    assert [cmd.meta["retime_source_row"] for cmd in endpoints] == list(range(12))
    assert {cmd.meta["retime_source_row"] for cmd in sent} == set(range(12))
    np.testing.assert_allclose([cmd.target for cmd in endpoints], poses[:12], atol=1e-7, rtol=0)
    np.testing.assert_allclose([cmd.gripper for cmd in endpoints], grippers[:12] * 1.526,
                               atol=1e-10, rtol=0)
    np.testing.assert_allclose(sent[-1].target, poses[11], atol=1e-7, rtol=0)
    assert all(not cmd.meta["clamped"] for cmd in sent)

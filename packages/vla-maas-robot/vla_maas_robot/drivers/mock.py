# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""A CPU-only arm: joints track the last target at bounded speed.

Each arm uses a planar chain for pose observations during dry runs.
The mock follows joint commands only and never solves IK.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import numpy as np

from vla_maas_robot.driver import Command, RobotDriver, RobotSpec, RobotState


@dataclass
class _MockSpec(RobotSpec):
    reported_state: tuple[str, ...] | None = None

    def state_fields(self) -> list[str]:
        return super().state_fields() if self.reported_state is None else list(self.reported_state)


def _check_fields(name, fields, allowed):
    if not isinstance(fields, (tuple, list)) or not all(isinstance(f, str) for f in fields):
        raise ValueError(f"mock {name} must be a list of field names")
    if len(set(fields)) != len(fields):
        raise ValueError(f"duplicate mock {name} field")
    if unsupported := set(fields) - allowed:
        raise ValueError(f"mock {name} does not support {sorted(unsupported)}")


class MockDriver(RobotDriver):
    def __init__(
        self,
        dof: int = 6,
        embodiment: str = "mock",
        max_joint_vel: float = 2.0,
        link_m: float = 0.15,
        modes: tuple[str, ...] | list[str] = ("joint_pos",),
        gripper_channels: int = 1,
        left_dof: int | None = None,
        state: tuple[str, ...] | list[str] | None = None,
        action_fields: tuple[str, ...] | list[str] = ("gripper",),
    ) -> None:
        if type(gripper_channels) is not int or gripper_channels < 1:
            raise ValueError("gripper_channels must be a positive integer")
        _check_fields("modes", modes, {"joint_pos", "eef_pose", "bimanual_eef_pose"})
        _check_fields("action_fields", action_fields, {"gripper"})
        if state is not None:
            _check_fields("state", state, {"joint_pos", "joint_vel", "eef_pose", "bimanual_eef_pose", "gripper"})
        if not modes or (state is not None and not state):
            raise ValueError("mock modes and state cannot be empty")
        # An explicit split also enables dual pose observations for joint-only control.
        dual = left_dof is not None or "bimanual_eef_pose" in modes or "bimanual_eef_pose" in (state or ())
        self._left_dof = dof // 2 if left_dof is None else left_dof
        if dual:
            if type(self._left_dof) is not int or not 0 < self._left_dof < dof:
                raise ValueError("left_dof must leave at least one joint per arm")
        self.spec = _MockSpec(
            embodiment=embodiment,
            dof=dof,
            joint_limits=np.tile([-2.8, 2.8], (dof, 1)),
            max_joint_vel=np.full(dof, max_joint_vel),
            modes=tuple(modes),
            reported_state=tuple(state) if state is not None else None,
            # Safety filtering needs local FK even when the model receives only joint state.
            has_eef_pose="eef_pose" in modes or (not dual if state is None else "eef_pose" in state),
            has_bimanual_eef_pose="bimanual_eef_pose" in modes or (dual if state is None else "bimanual_eef_pose" in state),
            has_gripper=state is None or "gripper" in state or "gripper" in action_fields,
            gripper_writable="gripper" in action_fields,
            gripper_range=(0.0, 0.08),
            gripper_channels=gripper_channels,
            simulation=True,
        )
        self.link_m = link_m
        self._lock = threading.Lock()
        self._q = np.zeros(dof)
        self._target = np.zeros(dof)
        self._gripper = 0.08 if gripper_channels == 1 else np.full(gripper_channels, 0.08)
        self._t = time.monotonic()
        self.commands: list[Command] = []
        self.connected = False

    def connect(self) -> None:
        self.connected = True
        self._t = time.monotonic()

    def _advance(self) -> None:
        now = time.monotonic()
        step = self.spec.max_joint_vel * (now - self._t)
        self._q = self._q + np.clip(self._target - self._q, -step, step)
        self._t = now

    def _fk(self, q: np.ndarray) -> np.ndarray:
        angles = np.cumsum(q[: min(3, len(q))])
        x, y = self.link_m * np.cos(angles).sum(), self.link_m * np.sin(angles).sum()
        yaw = angles[-1]
        return np.array([x, y, 0.2, 0.0, 0.0, np.sin(yaw / 2), np.cos(yaw / 2)])

    def read_state(self) -> RobotState:
        with self._lock:
            self._advance()
            return RobotState(
                t=self._t,
                joint_pos=self._q.copy(),
                joint_vel=np.zeros_like(self._q),
                eef_pose=self._fk(self._q) if self.spec.has_eef_pose else None,
                bimanual_eef_pose=np.concatenate((
                    self._fk(self._q[:self._left_dof]), self._fk(self._q[self._left_dof:]),
                )) if self.spec.has_bimanual_eef_pose else None,
                gripper=self._gripper if self.spec.gripper_channels == 1 else self._gripper.copy(),
            )

    def command(self, cmd: Command) -> None:
        if cmd.mode != "joint_pos":
            raise ValueError(f"MockDriver supports joint_pos only, got {cmd.mode}")
        with self._lock:
            self._advance()
            self._target = np.asarray(cmd.target, dtype=np.float64).copy()
            if cmd.gripper is not None:
                channels = self.spec.gripper_channels
                raw = np.asarray(cmd.gripper, dtype=np.float64).reshape(channels)
                self._gripper = float(raw[0]) if channels == 1 else raw.copy()
            self.commands.append(cmd)

    def hold(self) -> None:
        with self._lock:
            self._advance()
            self._target = self._q.copy()

    def home(self) -> None:
        with self._lock:
            self._q = np.zeros(self.spec.dof)
            self._target = np.zeros(self.spec.dof)

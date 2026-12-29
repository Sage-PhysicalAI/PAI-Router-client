# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Every command passes here before it reaches a driver.

Modes: ``dry_run`` (filter and log, never send), ``slow`` (step limits scaled
by ``slow_scale``), ``live``. Limits are in the driver's own base frame.
A run of ``max_violations`` consecutive violations raises ``SafetyError``;
``stop_on_rate_limit: false`` counts speed clamps without stopping on them.
Hardware-limit/workspace clamps still stop. The control loop holds on a stop.
This is a software layer. It does not replace the hardware e-stop.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from vla_maas_protocol import geometry as geo
from vla_maas_robot.driver import Command, RobotSpec, RobotState, validate_base_pose

MODES = ("dry_run", "slow", "live")


class SafetyError(RuntimeError):
    pass


@dataclass
class SafetyConfig:
    start_mode: str = "dry_run"
    slow_scale: float = 0.2
    joint_margin_rad: float = 0.05  # kept clear of the driver's joint limits
    max_joint_step_rad: float | None = None  # per tick; None = max_joint_vel / control_hz
    max_eef_step_m: float = 0.02  # per tick
    workspace: dict[str, list[float]] | None = None  # {"x": [lo, hi], "y": ..., "z": ...}, metres
    max_violations: int = 5
    stop_on_rate_limit: bool = True  # False: shape speed continuously; hard-limit violations still stop
    stale_ms: float = 300.0  # no fresh action for this long -> hold
    max_eef_angle_rad: float = 0.05  # per tick, quaternion shortest arc
    max_gripper_step_normalized: float = 0.05  # per pose-policy row, each channel
    workspace_by_arm: dict[str, dict[str, list[float]]] | None = None  # left/right neutral-frame boxes

    @classmethod
    def from_dict(cls, d: dict | None) -> SafetyConfig:
        d = dict(d or {})
        unknown = set(d) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown safety keys: {sorted(unknown)}")
        cfg = cls(**d)
        if cfg.start_mode not in MODES:
            raise ValueError(f"start_mode must be one of {MODES}, got {cfg.start_mode!r}")
        return cfg


@dataclass
class SafetyStats:
    commands: int = 0
    clamped: int = 0
    worst_streak: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


class SafetyFilter:
    def __init__(self, spec: RobotSpec, cfg: SafetyConfig, control_hz: float) -> None:
        if cfg.max_eef_step_m <= 0 or cfg.max_eef_angle_rad <= 0 or cfg.max_gripper_step_normalized <= 0:
            raise ValueError("pose and gripper step limits must be positive")
        self.spec, self.cfg, self.mode = spec, cfg, cfg.start_mode
        self.control_hz = control_hz
        limits = np.asarray(spec.joint_limits, dtype=np.float64)
        self.joint_lo = limits[:, 0] + cfg.joint_margin_rad
        self.joint_hi = limits[:, 1] - cfg.joint_margin_rad
        self.stats = SafetyStats()
        self._streak = 0
        self._last: np.ndarray | None = None  # last sent target; step limits apply to it
        self._last_gripper: np.ndarray | None = None
        self.joint_target_limiter = None  # optional driver hook; all default paths stay unchanged
        if spec.has_bimanual_eef_pose and cfg.workspace:
            raise ValueError("bimanual_eef_pose needs workspace_by_arm; left/right neutral frames are distinct")
        if cfg.workspace_by_arm and not spec.has_bimanual_eef_pose:
            raise ValueError("workspace_by_arm requires a bimanual_eef_pose driver")
        self.ws_by_arm = {}
        if cfg.workspace_by_arm:
            if set(cfg.workspace_by_arm) != {"left", "right"}:
                raise ValueError("workspace_by_arm must declare left and right boxes")
            for side, box in cfg.workspace_by_arm.items():
                if set(box) != {"x", "y", "z"}:
                    raise ValueError(f"{side} workspace must declare x, y, z")
                bounds = np.asarray([box[axis] for axis in ("x", "y", "z")], dtype=np.float64)
                if bounds.shape != (3, 2) or not np.isfinite(bounds).all() or np.any(bounds[:, 0] >= bounds[:, 1]):
                    raise ValueError(f"{side} workspace needs finite increasing [lo, hi] bounds")
                self.ws_by_arm[side] = (bounds[:, 0], bounds[:, 1])
        if cfg.workspace:
            ws = cfg.workspace
            self.ws_lo = np.array([ws["x"][0], ws["y"][0], ws["z"][0]], dtype=np.float64)
            self.ws_hi = np.array([ws["x"][1], ws["y"][1], ws["z"][1]], dtype=np.float64)
        else:
            self.ws_lo = self.ws_hi = None

    @property
    def sends(self) -> bool:
        return self.mode != "dry_run"

    def _scale(self) -> float:
        return self.cfg.slow_scale if self.mode == "slow" else 1.0

    def joint_step(self) -> np.ndarray:
        if self.cfg.max_joint_step_rad is not None:
            step = np.full(self.spec.dof, self.cfg.max_joint_step_rad)
        else:
            step = np.asarray(self.spec.max_joint_vel, dtype=np.float64) / self.control_hz
        return step * self._scale()

    def _clamp(self, value: np.ndarray, lo: np.ndarray, hi: np.ndarray, reason: str, hits: list) -> np.ndarray:
        out = np.clip(value, lo, hi)
        if not np.allclose(out, value, atol=1e-9):
            hits.append(reason)
        return out

    def reset(self) -> None:
        """Forget the last target, e.g. after a hold; the next step is measured from the robot."""
        self._last = None
        self._last_gripper = None
        self._streak = 0

    def check_state(self, state: RobotState) -> None:
        """Stop outright if the measured end effector already left the workspace."""
        if self.spec.has_base_pose:
            try:
                validate_base_pose(state.base_pose)
            except ValueError as exc:
                raise SafetyError(str(exc)) from exc
        if self.ws_lo is not None and state.eef_pose is not None:
            xyz = np.asarray(state.eef_pose[:3])
            if np.any(xyz < self.ws_lo - 1e-3) or np.any(xyz > self.ws_hi + 1e-3):
                raise SafetyError(f"end effector at {np.round(xyz, 3).tolist()} is outside the workspace")
        if state.bimanual_eef_pose is not None:
            try:
                pose = geo.validate_bimanual_pose(state.bimanual_eef_pose)
            except ValueError as exc:
                raise SafetyError(str(exc)) from exc
            if self.ws_by_arm:
                for side, start in (("left", 0), ("right", 7)):
                    xyz = pose[start : start + 3]
                    ws_lo, ws_hi = self.ws_by_arm[side]
                    if np.any(xyz < ws_lo - 1e-3) or np.any(xyz > ws_hi + 1e-3):
                        raise SafetyError(f"{side} end effector at {np.round(xyz, 3).tolist()} is outside the workspace")

    def filter(self, cmd: Command, state: RobotState) -> Command:
        # Only validate the planar target here. Arm limits and slow-mode
        # scaling have no equivalent meaning for a navigation controller.
        base = None
        if cmd.base_pose is not None:
            if not self.spec.base_pose_writable or cmd.mode == "libero_osc":
                raise SafetyError("driver cannot execute base_pose actions in this mode")
            try:
                base = validate_base_pose(cmd.base_pose).copy()
            except ValueError as exc:
                raise SafetyError(str(exc)) from exc
        if cmd.mode == "libero_osc":
            if not (self.spec.simulation and self.spec.embodiment == "libero_panda" and cmd.mode in self.spec.modes):
                raise SafetyError("libero_osc is only accepted by the LIBERO simulator")
            target = np.asarray(cmd.target)
            if target.shape != (7,) or not np.isfinite(target).all() or cmd.gripper is not None:
                raise SafetyError("libero_osc requires one finite raw 7-column control")
            if self.mode == "slow":
                raise SafetyError("LIBERO normalized controls require live or dry_run; slow changes policy semantics")
            # These are the simulator controller's normalized inputs, not SI
            # pose targets. Its own controller applies the original clipping.
            self.stats.commands += 1
            return Command(cmd.mode, target.copy(), meta={**cmd.meta, "clamped": []})
        hits: list[str] = []
        target = np.asarray(cmd.target, dtype=np.float64)
        if cmd.mode == "joint_pos":
            target = self._clamp(target, self.joint_lo, self.joint_hi, "joint_limit", hits)
            q = np.asarray(state.joint_pos, dtype=np.float64) if self._last is None else self._last
            step = self.joint_step()
            target = self._clamp(target, q - step, q + step, "joint_step", hits)
            if self.joint_target_limiter is not None:
                limited = self.joint_target_limiter(target, q, self._scale() / self.control_hz)
                if not np.array_equal(limited, target):
                    hits.append("eef_step")
                target = limited
        elif cmd.mode == "eef_pose":
            xyz = target[:3]
            if self.ws_lo is not None:
                xyz = self._clamp(xyz, self.ws_lo, self.ws_hi, "workspace", hits)
            cur = None if state.eef_pose is None else np.asarray(state.eef_pose[:3], dtype=np.float64)
            cur = self._last[:3] if self._last is not None and len(self._last) == len(target) else cur
            if cur is not None:
                step = self.cfg.max_eef_step_m * self._scale()
                xyz = self._clamp(xyz, cur - step, cur + step, "eef_step", hits)
            target = np.concatenate((xyz, target[3:]))
        elif cmd.mode == "bimanual_eef_pose":
            try:
                target = geo.validate_bimanual_pose(target)
                current = geo.validate_bimanual_pose(
                    self._last if self._last is not None else state.bimanual_eef_pose
                )
            except ValueError as exc:
                raise SafetyError(str(exc)) from exc
            parts = []
            for side, start in (("left", 0), ("right", 7)):
                xyz = target[start : start + 3].copy()
                if self.ws_by_arm:
                    ws_lo, ws_hi = self.ws_by_arm[side]
                    xyz = self._clamp(xyz, ws_lo, ws_hi, "workspace", hits)
                base = current[start : start + 3]
                delta = xyz - base
                distance = float(np.linalg.norm(delta))
                step = self.cfg.max_eef_step_m * self._scale()
                if distance > step:
                    xyz = base + delta * (step / distance)
                    hits.append("eef_step")
                old_q = current[start + 3 : start + 7]
                new_q = target[start + 3 : start + 7]
                angle = 2.0 * np.arccos(np.clip(abs(float(np.dot(old_q, new_q))), 0.0, 1.0))
                angle_step = self.cfg.max_eef_angle_rad * self._scale()
                if angle > angle_step:
                    new_q = geo.quat_slerp(old_q, new_q, angle_step / angle)
                    hits.append("eef_angle_step")
                parts.extend((xyz, new_q))
            target = np.concatenate(parts)
        else:
            raise SafetyError(f"unsupported command mode {cmd.mode!r}")
        if cmd.mode not in self.spec.modes:
            raise SafetyError(f"{self.spec.embodiment} does not accept {cmd.mode} commands")
        gripper = cmd.gripper
        if gripper is not None:
            lo, hi = sorted(self.spec.gripper_range)
            gripper = np.clip(np.asarray(gripper, dtype=np.float64), lo, hi)
            if cmd.mode == "bimanual_eef_pose":
                if gripper.shape != (2,) or not np.isfinite(gripper).all():
                    raise SafetyError("bimanual gripper target must be two finite values")
                measured = np.asarray(state.gripper, dtype=np.float64)
                previous = measured if self._last_gripper is None else self._last_gripper
                if previous.shape != (2,) or not np.isfinite(previous).all():
                    raise SafetyError("bimanual gripper feedback must be two finite values")
                step = self.cfg.max_gripper_step_normalized * (hi - lo) * self._scale()
                gripper = self._clamp(gripper, previous - step, previous + step, "gripper_step", hits)
            gripper = float(gripper) if gripper.ndim == 0 else gripper
        self.stats.commands += 1
        for reason in hits:
            self.stats.reasons[reason] = self.stats.reasons.get(reason, 0) + 1
        if hits:
            self.stats.clamped += 1
        violations = (
            hits if self.cfg.stop_on_rate_limit
            else [hit for hit in hits if hit not in ("joint_step", "eef_step", "eef_angle_step", "gripper_step")]
        )
        if violations:
            self._streak += 1
            self.stats.worst_streak = max(self.stats.worst_streak, self._streak)
            if self._streak >= self.cfg.max_violations:
                raise SafetyError(f"{self._streak} consecutive clamped commands ({', '.join(sorted(set(violations)))})")
        else:
            self._streak = 0
        self._last = target
        self._last_gripper = gripper if cmd.mode == "bimanual_eef_pose" and gripper is not None else None
        return Command(mode=cmd.mode, target=target, gripper=gripper, meta={**cmd.meta, "clamped": hits},
                       base_pose=base)

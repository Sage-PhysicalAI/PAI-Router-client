# SPDX-License-Identifier: MIT
"""Time-scale a dual-arm pose chunk by inserting coordinated intermediate targets."""

from __future__ import annotations

import math

import numpy as np

from vla_maas_protocol import geometry as geo
from vla_maas_robot.driver import Command


def retime_bimanual_chunk(
    chunk: list[Command],
    start_pose: np.ndarray,
    start_gripper: np.ndarray | None,
    *,
    position_step_m: float,
    rotation_step_rad: float,
    gripper_step: float,
    max_rows: int = 100_000,
) -> list[Command]:
    """Preserve every source endpoint while respecting all per-tick increments.

    A single interpolation fraction advances both arms' translations,
    quaternion rotations and grippers, so rate limits do not change their
    relative phase. Limits are in command units, including raw gripper units.
    This retimes target references; it does not assert physical arrival.
    """
    limits = (position_step_m, rotation_step_rad, gripper_step)
    if not all(math.isfinite(value) and value > 0 for value in limits):
        raise ValueError("retime step limits must be finite and positive")
    current = geo.validate_bimanual_pose(start_pose)
    grip = None if start_gripper is None else np.asarray(start_gripper, dtype=np.float64).copy()
    if grip is not None and (grip.shape != (2,) or not np.isfinite(grip).all()):
        raise ValueError("retime needs two finite measured gripper values")
    out: list[Command] = []
    for row, cmd in enumerate(chunk):
        if cmd.base_pose is not None:
            raise ValueError("retime_bimanual_eef cannot insert rows for base_pose actions")
        if cmd.mode != "bimanual_eef_pose":
            raise ValueError("retime_bimanual_eef only accepts bimanual_eef_pose commands")
        target = geo.validate_bimanual_pose(cmd.target)
        ratios = []
        for offset in (0, 7):
            ratios.append(float(np.linalg.norm(target[offset:offset + 3] - current[offset:offset + 3]))
                          / position_step_m)
            dot = abs(float(np.dot(current[offset + 3:offset + 7], target[offset + 3:offset + 7])))
            ratios.append(2 * math.acos(float(np.clip(dot, 0.0, 1.0))) / rotation_step_rad)
        wanted_grip = None if cmd.gripper is None else np.asarray(cmd.gripper, dtype=np.float64)
        if wanted_grip is not None:
            if grip is None or wanted_grip.shape != (2,) or not np.isfinite(wanted_grip).all():
                raise ValueError("retime gripper targets need two finite values and measured feedback")
            ratios.append(float(np.max(np.abs(wanted_grip - grip))) / gripper_step)
        # Leave a tiny numerical margin under the unchanged SafetyFilter
        # limits. quat_slerp uses normalized linear interpolation below
        # ~0.063 rad, whose peak angular increment can exceed the average
        # by <0.01%; exact integer step counts also accumulate roundoff.
        steps = max(1, math.ceil(max(ratios) * 1.0001))
        if len(out) + steps > max_rows:
            raise ValueError(f"retimed chunk exceeds {max_rows} command rows")
        for step in range(1, steps + 1):
            fraction = step / steps
            if step == steps:
                pose = target.copy()
            else:
                pose = current.copy()
                for offset in (0, 7):
                    pose[offset:offset + 3] += fraction * (target[offset:offset + 3] - current[offset:offset + 3])
                    pose[offset + 3:offset + 7] = geo.quat_slerp(
                        current[offset + 3:offset + 7], target[offset + 3:offset + 7], fraction,
                    )
            value = None if wanted_grip is None else (
                wanted_grip.copy() if step == steps else grip + fraction * (wanted_grip - grip)
            )
            out.append(Command(cmd.mode, pose, value, {
                **cmd.meta,
                "retime_source_row": row,
                "retime_fraction": fraction,
                "retime_steps": steps,
                "retime_source_target": target.copy(),
                "retime_source_gripper": None if wanted_grip is None else wanted_grip.copy(),
            }))
        current = target
        if wanted_grip is not None:
            grip = wanted_grip.copy()
    return out

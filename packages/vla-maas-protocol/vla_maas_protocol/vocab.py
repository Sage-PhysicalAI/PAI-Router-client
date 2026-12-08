# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Fixed vocabulary of the standard Robot protocol.

Robots and models never exchange model-specific keys: cameras are named by
role and state/action by field. Physical-arm quantities are SI: radians, metres,
seconds. ``eef_pose`` is ``xyz (m) + quaternion (x, y, z, w)`` in the robot
base frame. ``bimanual_eef_pose`` is two such poses, left then right, each in
its arm's declared neutral frame. ``gripper`` is opening in ``[0, 1]`` (0 closed, 1 open), one
value per gripper channel. ``base_pose`` is a mobile base's planar pose
``x, y (m), yaw (rad)`` in the world (odometry) frame. The opt-in simulation-only
``libero_osc`` action field holds raw normalized controller inputs instead.
"""

from __future__ import annotations

import re

# Standard camera roles. A robot may also name a camera with any custom role
# that matches NAME (``side``, ``wrist_left_2``, ``belly``): models whose card
# maps that role use it, every other model ignores it.
IMAGE_ROLES = ("front", "top", "left", "right", "wrist", "wrist_left", "wrist_right")

# Custom camera roles, sensor names and sensor channel names.
NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def is_image_role(role: object) -> bool:
    """A standard role, or a custom one matching ``NAME``."""
    return isinstance(role, str) and (role in IMAGE_ROLES or bool(NAME.match(role)))


def is_name(name: object) -> bool:
    """A valid sensor or channel name."""
    return isinstance(name, str) and bool(NAME.match(name))

# Field -> fixed width, or None when the width is the robot's joint count.
STATE_FIELDS: dict[str, int | None] = {
    "joint_pos": None,
    "joint_vel": None,
    "eef_pose": 7,
    "bimanual_eef_pose": 14,
    "gripper": 1,
    "base_pose": 3,
}

# Fields whose width a robot may declare in ``robot_hello.field_dims``
# (a bimanual robot with two-channel grippers sends ``{"gripper": 4}``).
DECLARABLE_WIDTHS = ("gripper",)

# An action chunk carries one arm field (the space) plus optionally the
# fields below; a robot lists the extra fields it executes in
# ``robot_hello.action_fields`` (``gripper`` is assumed when it is absent).
# LIBERO is an opt-in simulator capability. Its normalized controller inputs
# are not SI targets and must never be executed by a physical-arm driver.
ACTION_SPACES = ("joint_pos", "eef_pose", "bimanual_eef_pose", "libero_osc")
ACTION_EXTRA_FIELDS = ("gripper", "base_pose")


def field_dim(field: str, dof: int, field_dims: dict[str, int] | None = None) -> int:
    if field == "libero_osc":
        return 7  # normalized OSC xyz, axis-angle, and gripper controller input
    if field not in STATE_FIELDS:
        raise ValueError(f"unknown field {field!r}; expected one of {sorted(STATE_FIELDS)}")
    if field_dims and field in field_dims and field in DECLARABLE_WIDTHS:
        return int(field_dims[field])
    width = STATE_FIELDS[field]
    return dof if width is None else width

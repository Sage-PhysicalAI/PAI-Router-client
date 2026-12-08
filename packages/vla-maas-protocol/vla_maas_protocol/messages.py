# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Message shapes of the standard Robot protocol and the checks both sides run.

Messages are plain dicts (msgpack maps) tagged by ``type``; see
``spec/robot_protocol.md`` for the full sequence. The dataclasses here build
and parse the two handshake messages; observation and action frames stay
dicts because they carry arrays.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from vla_maas_protocol import version
from vla_maas_protocol.vocab import (
    ACTION_EXTRA_FIELDS,
    ACTION_SPACES,
    DECLARABLE_WIDTHS,
    NAME,
    STATE_FIELDS,
    field_dim,
    is_image_role,
    is_name,
)

# Close codes the gateway uses on the robot websocket.
CLOSE_INCOMPATIBLE = 4400
CLOSE_DUPLICATE_ROBOT = 4409


@dataclass
class Requirements:
    """What a model needs from every observation."""

    images: dict[str, list[int]] = field(default_factory=dict)  # role -> [height, width]
    state: list[str] = field(default_factory=list)
    # Additive: sensor name -> channels the model reads (``{"wrist_ft": ["force"]}``).
    # Left out of the wire message when empty, so robots that predate sensors parse it.
    sensors: dict[str, list[str]] = field(default_factory=dict)
    # Optional camera windows, sampled on the robot independently of inference.
    image_history: dict[str, dict[str, float | int]] = field(default_factory=dict)
    # Exact frame names for bimanual_eef_pose; each arm uses its own frame.
    pose_frames: dict[str, str] = field(default_factory=dict)

    def to_wire(self) -> dict:
        out = {"images": self.images, "state": self.state}
        if self.sensors:
            out["sensors"] = self.sensors
        if self.image_history:
            out["image_history"] = self.image_history
        if self.pose_frames:
            out["pose_frames"] = self.pose_frames
        return out

    @classmethod
    def from_wire(cls, msg: dict) -> Requirements:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (msg or {}).items() if k in known})


@dataclass
class Provides:
    """Action fields at ``control_hz``; physical-arm targets are absolute."""

    space: str = "joint_pos"
    fields: list[str] = field(default_factory=lambda: ["joint_pos", "gripper"])
    horizon: int = 1
    control_hz: float = 10.0
    # Additive. Only the explicit simulation-only libero_osc space opts out
    # of the absolute SI-target contract used by every physical-arm driver.
    mode: str = "absolute"


@dataclass
class ServerHello:
    model: str
    requires: Requirements
    provides: Provides
    protocol: str = version.PROTOCOL

    def to_wire(self) -> dict:
        return {
            "type": "server_hello",
            "model": self.model,
            "requires": self.requires.to_wire(),
            "provides": asdict(self.provides),
            "protocol": self.protocol,
        }

    @classmethod
    def from_wire(cls, msg: dict) -> ServerHello:
        _expect(msg, "server_hello")
        provides = {k: v for k, v in msg["provides"].items() if k in Provides.__dataclass_fields__}
        return cls(
            model=msg["model"],
            requires=Requirements.from_wire(msg["requires"]),
            provides=Provides(**provides),
            protocol=msg["protocol"],
        )


@dataclass
class RobotHello:
    robot_id: str
    embodiment: str
    dof: int
    images: list[str]
    state: list[str]
    action_spaces: list[str]
    image_encodings: list[str] = field(default_factory=lambda: ["raw"])
    # Additive fields (older robots omit them): widths of declarable fields,
    # e.g. {"gripper": 4}, and the non-arm action fields the robot executes.
    field_dims: dict[str, int] = field(default_factory=dict)
    action_fields: list[str] = field(default_factory=lambda: ["gripper"])
    # Additive: sensor name -> channel -> shape (``{"wrist_ft": {"force": [3]}}``).
    sensors: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    protocol: str = version.PROTOCOL
    pose_frames: dict[str, str] = field(default_factory=dict)

    def to_wire(self) -> dict:
        out = {"type": "robot_hello", **asdict(self)}
        if not self.sensors:
            out.pop("sensors")
        if not self.pose_frames:
            out.pop("pose_frames")
        return out

    def sensor_shape(self, name: str, channel: str) -> tuple[int, ...] | None:
        shape = (self.sensors.get(name) or {}).get(channel)
        return None if shape is None else tuple(int(n) for n in shape)

    def dim(self, name: str) -> int:
        """Width of ``name`` on this robot."""
        return field_dim(name, self.dof, self.field_dims)

    @classmethod
    def from_wire(cls, msg: dict) -> RobotHello:
        _expect(msg, "robot_hello")
        fields = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in msg.items() if k in fields})

    def problems(self) -> list[str]:
        out = [f"camera role {r!r} is neither standard nor a name matching {NAME.pattern}" for r in self.images if not is_image_role(r)]
        out += [f"unknown state field {f!r}" for f in self.state if f not in STATE_FIELDS]
        out += [f"unknown action space {s!r}" for s in self.action_spaces if s not in ACTION_SPACES]
        if "bimanual_eef_pose" in self.state or "bimanual_eef_pose" in self.action_spaces:
            if set(self.pose_frames) != {"left", "right"} or not all(
                isinstance(frame, str) and frame for frame in self.pose_frames.values()
            ):
                out.append("bimanual_eef_pose requires nonempty pose_frames.left and pose_frames.right")
        if "libero_osc" in self.action_spaces and self.embodiment != "libero_panda":
            out.append("libero_osc is only supported by the libero_panda simulator")
        if int(self.dof) <= 0:
            out.append(f"dof must be positive, got {self.dof}")
        for name, width in (self.field_dims or {}).items():
            if name not in DECLARABLE_WIDTHS:
                out.append(f"field_dims may set {list(DECLARABLE_WIDTHS)}, not {name!r}")
            elif not isinstance(width, int) or width <= 0:
                out.append(f"field_dims[{name!r}] must be a positive integer, got {width!r}")
        out += [f"unknown action field {f!r}" for f in self.action_fields if f not in ACTION_EXTRA_FIELDS]
        if not isinstance(self.sensors, dict):
            return out + ["sensors must map sensor names to {channel: shape}"]
        for name, channels in self.sensors.items():
            if not is_name(name):
                out.append(f"sensor name {name!r} must match {NAME.pattern}")
            if not isinstance(channels, dict) or not channels:
                out.append(f"sensor {name!r} must map channel names to shapes")
                continue
            for ch, shape in channels.items():
                if not is_name(ch):
                    out.append(f"sensor {name!r}: channel name {ch!r} must match {NAME.pattern}")
                if not isinstance(shape, (list, tuple)) or not all(isinstance(n, int) and n > 0 for n in shape):
                    out.append(f"sensor {name!r}.{ch}: shape must be a list of positive integers, got {shape!r}")
        return out


def compatibility_problems(server: ServerHello, robot: RobotHello) -> list[str]:
    """Everything that stops ``robot`` from running ``server``'s model; empty when compatible."""
    problems = robot.problems()
    if not version.server_accepts(robot.protocol):
        problems.append(f"protocol {robot.protocol!r} not accepted by {server.protocol!r}")
    problems += [f"model needs camera {r!r}" for r in server.requires.images if r not in robot.images]
    problems += [f"model needs state field {f!r}" for f in server.requires.state if f not in robot.state]
    if server.provides.space not in robot.action_spaces:
        problems.append(f"model outputs {server.provides.space!r}, robot accepts {robot.action_spaces}")
    if "bimanual_eef_pose" in server.requires.state or server.provides.space == "bimanual_eef_pose":
        required_frames = server.requires.pose_frames
        if set(required_frames) != {"left", "right"} or not all(
            isinstance(frame, str) and frame for frame in required_frames.values()
        ):
            problems.append("bimanual_eef_pose model must declare left and right pose_frames")
        else:
            problems += [f"{side} pose frame {robot.pose_frames.get(side)!r} != required {frame!r}"
                         for side, frame in required_frames.items() if robot.pose_frames.get(side) != frame]
    expected_mode = "normalized_delta" if server.provides.space == "libero_osc" else "absolute"
    if server.provides.mode != expected_mode:
        problems.append(f"action space {server.provides.space!r} requires mode {expected_mode!r}")
    extra = [f for f in server.provides.fields if f != server.provides.space and f != "gripper"]
    problems += [
        f"model outputs {f!r}, robot does not list it in action_fields" for f in extra if f not in robot.action_fields
    ]
    for name, channels in (server.requires.sensors or {}).items():
        offered = robot.sensors.get(name) if isinstance(robot.sensors, dict) else None
        if offered is None:
            problems.append(f"model needs sensor {name!r}")
            continue
        problems += [f"model needs sensor channel {name}.{ch}" for ch in channels if ch not in offered]
    return problems


def obs_problems(
    obs: dict,
    requires: Requirements,
    dof: int,
    field_dims: dict[str, int] | None = None,
    sensors: dict[str, dict[str, list[int]]] | None = None,
) -> list[str]:
    """Shape checks on one observation frame against the model's requirements.

    ``sensors`` is the robot's declared sensor layout (``robot_hello.sensors``);
    required sensor channels must be present with the declared shapes.
    """
    problems = []
    images = obs.get("images") or {}
    for role in requires.images:
        if role not in images:
            problems.append(f"missing image {role!r}")
    state = obs.get("state") or {}
    for name in requires.state:
        value = state.get(name)
        if value is None:
            problems.append(f"missing state {name!r}")
            continue
        want = field_dim(name, dof, field_dims)
        if np.asarray(value).shape != (want,):
            problems.append(f"state {name!r} has shape {np.asarray(value).shape}, want ({want},)")
    readings = obs.get("sensors") or {}
    for name, channels in (requires.sensors or {}).items():
        reading = readings.get(name)
        if not isinstance(reading, dict):
            problems.append(f"missing sensor {name!r}")
            continue
        for ch in channels:
            if ch not in reading:
                problems.append(f"missing sensor channel {name}.{ch}")
                continue
            declared = ((sensors or {}).get(name) or {}).get(ch)
            shape = np.asarray(reading[ch]).shape
            if declared is not None and shape != tuple(declared):
                problems.append(f"sensor {name}.{ch} has shape {shape}, declared {tuple(declared)}")
            elif not np.isfinite(np.asarray(reading[ch], dtype=np.float64)).all():
                problems.append(f"sensor {name}.{ch} is not finite")
    return problems


def error(code: str, message: str, problems: list[str] | None = None) -> dict:
    return {"type": "error", "code": code, "message": message, "problems": problems or []}


def _expect(msg: Any, kind: str) -> None:
    if not isinstance(msg, dict) or msg.get("type") != kind:
        got = msg.get("type") if isinstance(msg, dict) else type(msg).__name__
        if isinstance(msg, dict) and got == "error":
            raise ProtocolError(msg)
        raise ValueError(f"expected {kind!r} message, got {got!r}")


class ProtocolError(RuntimeError):
    """An ``{"type": "error"}`` message from the peer."""

    def __init__(self, msg: dict) -> None:
        self.code = msg.get("code", "error")
        self.problems = list(msg.get("problems") or [])
        detail = "; ".join(self.problems)
        super().__init__(f"{self.code}: {msg.get('message', '')}" + (f" ({detail})" if detail else ""))

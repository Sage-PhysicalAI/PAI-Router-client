# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Message shapes of the standard Robot protocol and the checks both sides run.

Messages are plain dicts (msgpack maps) tagged by ``type``; see
``spec/robot_protocol.md`` for the full sequence. The dataclasses here build
and parse the two handshake messages; observation and action frames stay
dicts because they carry arrays.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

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

MAX_IMAGE_PIXELS = 1080 * 1080
ImageSize = list[int] | tuple[int, int] | Literal["any"]


def validate_image_sizes(images: dict[str, ImageSize]) -> None:
    """A model requests explicit sizes for every camera, or native sizes for all."""
    if not isinstance(images, dict):
        raise ValueError("images must map camera roles to [height, width] or 'any'")
    if "any" in images.values():
        if not all(size == "any" for size in images.values()):
            raise ValueError("all cameras must use size 'any' or all must use fixed sizes")
        return
    for role, size in images.items():
        if not (isinstance(size, (tuple, list)) and len(size) == 2 and
                all(type(n) is int and n > 0 for n in size)):
            raise ValueError(f"camera {role!r} size must be [height, width] with positive integers or 'any'")


def validate_image_size(size: ImageSize, height: int, width: int) -> None:
    """Check a prepared frame against the size from the handshake."""
    if height <= 0 or width <= 0:
        raise ValueError(f"image dimensions must be positive, got {height}x{width}")
    if size == "any":
        if height * width > MAX_IMAGE_PIXELS:
            raise ValueError(f"image {height}x{width} exceeds {MAX_IMAGE_PIXELS} pixels (1080x1080)")
    elif (height, width) != tuple(size):
        raise ValueError(f"image {height}x{width} does not match {size}")


def _validate_native_image(value: Any) -> None:
    if isinstance(value, np.ndarray):
        if value.ndim != 3 or value.shape[2] != 3 or value.dtype != np.uint8:
            raise ValueError("expected uint8[height, width, 3]")
        validate_image_size("any", *value.shape[:2])
    elif isinstance(value, dict) and value.get("enc") == "jpeg" and isinstance(value.get("data"), bytes):
        # Inspect the JPEG header before Pillow allocates the full decoded frame.
        import io

        from PIL import Image

        try:
            with Image.open(io.BytesIO(value["data"]), formats=["JPEG"]) as image:
                validate_image_size("any", image.height, image.width)
        except (OSError, Image.DecompressionBombError) as exc:
            raise ValueError("invalid or oversized JPEG") from exc
    else:
        raise ValueError("expected an RGB array or encoded JPEG")


def image_problems(obs: dict, requires: Requirements) -> list[str]:
    """Check the current and historical frames without decoding pixel data."""
    images = obs.get("images") or {}
    history = obs.get("image_history") or {}
    if not isinstance(images, dict) or not isinstance(history, dict):
        return ["images and image_history must be maps"]
    problems = []
    for role, size in requires.images.items():
        if role not in images:
            problems.append(f"missing image {role!r}")
        elif size == "any":
            try:
                _validate_native_image(images[role])
                if role in requires.image_history:
                    for entry in history.get(role, []):
                        _validate_native_image(entry["image"])
            except (ValueError, TypeError, KeyError, ImportError) as exc:
                problems.append(f"image {role!r}: {exc}")
    return problems


@dataclass
class Requirements:
    """What a model needs from every observation."""

    images: dict[str, ImageSize] = field(default_factory=dict)
    state: list[str] = field(default_factory=list)
    # Additive: sensor name -> channels the model reads (``{"wrist_ft": ["force"]}``).
    # Left out of the wire message when empty, so robots that predate sensors parse it.
    sensors: dict[str, list[str]] = field(default_factory=dict)
    # Optional camera windows, sampled on the robot independently of inference.
    image_history: dict[str, dict[str, float | int]] = field(default_factory=dict)
    # Physical field widths, independent of any model-side padding.
    dof: int | None = None
    field_dims: dict[str, int] = field(default_factory=dict)
    sim_only: bool = False
    ik_profile: str = ""

    def __post_init__(self) -> None:
        validate_image_sizes(self.images)
        if self.dof is not None and (type(self.dof) is not int or self.dof <= 0):
            raise ValueError("requires.dof must be a positive integer")
        if not isinstance(self.field_dims, dict) or any(
            name not in DECLARABLE_WIDTHS or type(width) is not int or width <= 0
            for name, width in self.field_dims.items()
        ):
            raise ValueError("requires.field_dims may specify a positive integer gripper width")
        if not isinstance(self.ik_profile, str):
            raise ValueError("requires.ik_profile must be a string")
        if type(self.sim_only) is not bool:
            raise ValueError("requires.sim_only must be a boolean")

    def to_wire(self) -> dict:
        out = {"images": self.images, "state": self.state}
        if self.dof is not None:
            out["dof"] = self.dof
        if self.field_dims:
            out["field_dims"] = self.field_dims
        if self.sim_only:
            out["sim_only"] = True
        if self.ik_profile:
            out["ik_profile"] = self.ik_profile
        if self.sensors:
            out["sensors"] = self.sensors
        if self.image_history:
            out["image_history"] = self.image_history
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
    simulation: bool = False
    ik_profile: str = ""

    def to_wire(self) -> dict:
        out = {"type": "robot_hello", **asdict(self)}
        if not self.simulation:
            out.pop("simulation")
        if not self.ik_profile:
            out.pop("ik_profile")
        if not self.sensors:
            out.pop("sensors")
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
        if "libero_osc" in self.action_spaces and self.embodiment != "libero_panda":
            out.append("libero_osc is only supported by the libero_panda simulator")
        if not isinstance(self.ik_profile, str):
            out.append("ik_profile must be a string")
        if type(self.simulation) is not bool:
            out.append("simulation must be a boolean")
        if type(self.dof) is not int or self.dof <= 0:
            out.append(f"dof must be positive, got {self.dof}")
        for name, width in (self.field_dims or {}).items():
            if name not in DECLARABLE_WIDTHS:
                out.append(f"field_dims may set {list(DECLARABLE_WIDTHS)}, not {name!r}")
            elif type(width) is not int or width <= 0:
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
    requires = server.requires
    if requires.ik_profile and requires.ik_profile != robot.ik_profile:
        problems.append(f"robot does not match the operator IK calibration {requires.ik_profile!r}")
    if requires.dof is not None and robot.dof != requires.dof:
        problems.append(f"model needs dof={requires.dof}, robot has dof={robot.dof}")
    for name, width in requires.field_dims.items():
        # Non-integer widths are already reported by RobotHello.problems.
        actual = (robot.field_dims or {}).get(name, STATE_FIELDS[name])
        if actual != width:
            problems.append(f"model needs {width} {name} channels, robot has {actual}")
    if requires.sim_only and robot.simulation is not True and robot.embodiment != "libero_panda":
        problems.append("model requires a simulator (simulation=true)")
    problems += [f"model needs camera {r!r}" for r in server.requires.images if r not in robot.images]
    problems += [f"model needs state field {f!r}" for f in server.requires.state if f not in robot.state]
    if server.provides.space not in robot.action_spaces:
        problems.append(f"model outputs {server.provides.space!r}, robot accepts {robot.action_spaces}")
    expected_mode = "normalized_delta" if server.provides.space == "libero_osc" else "absolute"
    if server.provides.mode != expected_mode:
        problems.append(f"action space {server.provides.space!r} requires mode {expected_mode!r}")
    extra = [f for f in server.provides.fields if f != server.provides.space]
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


def _value_problem(label: str, value: Any) -> str | None:
    try:
        array = np.asarray(value)
    except (ValueError, TypeError, OverflowError):
        return f"{label} must be a regular numeric array"
    if array.dtype.kind not in "biuf":
        return f"{label} must contain real numbers"
    if not np.isfinite(array).all():
        return f"{label} is not finite (NaN or Inf)"
    return None


def state_value_problems(state: Any) -> list[str]:
    """Check all supplied state fields, including optional observations."""
    if not isinstance(state, dict):
        return ["state must be a map"]
    problems = []
    for name, value in state.items():
        if problem := _value_problem(f"state {name!r}", value):
            problems.append(problem)
    return problems


def validate_action_fields(actions: dict, provides: Provides) -> None:
    """A response must contain the fields promised during the handshake."""
    if not isinstance(actions, dict):
        raise ValueError("actions must be a map")
    for name in provides.fields:
        if actions.get(name) is None:
            raise ValueError(f"actions missing {name!r} declared in the server handshake")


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
    problems = image_problems(obs, requires)
    state = obs.get("state", {})
    invalid = state_value_problems(state)
    if invalid:
        return problems + invalid
    for name in requires.state:
        value = state.get(name)
        if value is None:
            problems.append(f"missing state {name!r}")
            continue
        want = field_dim(name, dof, field_dims)
        if np.asarray(value).shape != (want,):
            problems.append(f"state {name!r} has shape {np.asarray(value).shape}, want ({want},)")
    readings = obs.get("sensors", {})
    if not isinstance(readings, dict):
        return problems + ["sensors must be a map"]
    for name, channels in (requires.sensors or {}).items():
        reading = readings.get(name)
        if not isinstance(reading, dict):
            problems.append(f"missing sensor {name!r}")
            continue
        for ch in channels:
            if ch not in reading:
                problems.append(f"missing sensor channel {name}.{ch}")
                continue
            if problem := _value_problem(f"sensor {name}.{ch}", reading[ch]):
                problems.append(problem)
                continue
            declared = ((sensors or {}).get(name) or {}).get(ch)
            shape = np.asarray(reading[ch]).shape
            if declared is not None and shape != tuple(declared):
                problems.append(f"sensor {name}.{ch} has shape {shape}, declared {tuple(declared)}")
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
        self.message: str = msg.get("message", "")
        self.provider_error: dict | None = msg.get("provider_error")
        self.problems = list(msg.get("problems") or [])
        request_id = msg.get("request_id")
        self.request_id: str | None = (
            request_id if isinstance(request_id, str) and re.fullmatch(r"[0-9a-f]{32}", request_id) else None
        )
        detail = "; ".join(self.problems)
        text = f"{self.code}: {self.message}" + (f" ({detail})" if detail else "")
        if self.request_id and self.request_id not in text:
            text += f" [request_id={self.request_id}]"
        super().__init__(text)

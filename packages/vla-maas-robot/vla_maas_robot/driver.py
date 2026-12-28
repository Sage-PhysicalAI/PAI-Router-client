# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Hardware abstraction: one ``RobotDriver`` per arm model.

A hardware driver speaks SI units and absolute targets only. Its vendor SDK (and any
high-rate interpolation, e.g. Franka's 1 kHz loop) lives behind ``command``;
the control loop above it runs at the model's ``control_hz``. Drivers are
responsible for mapping measured poses and target poses between the
hardware and the model's conventions. Vendor SDKs are
imported lazily so the package installs without them. The explicitly marked
LIBERO simulator is the sole exception: it accepts its native normalized
OSC controller inputs, which must never reach a hardware driver.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event
from typing import Any, Literal

import numpy as np

from vla_maas_robot import plugins

Mode = Literal["joint_pos", "eef_pose", "bimanual_eef_pose", "libero_osc"]


@dataclass
class RobotSpec:
    """Static facts about an arm, used by the safety filter and the handshake."""

    embodiment: str
    dof: int
    joint_limits: np.ndarray  # [dof, 2] rad
    max_joint_vel: np.ndarray  # [dof] rad/s
    modes: tuple[str, ...] = ("joint_pos",)
    has_eef_pose: bool = True
    has_gripper: bool = True
    gripper_range: tuple[float, float] = (0.0, 1.0)  # raw driver units, closed -> open
    native_hz: float = 200.0
    # Gripper channels: 1 for one gripper (a float in RobotState / Command),
    # N for N grippers, e.g. 2 on a dual arm (a [N] array, one value per
    # channel, every channel in gripper_range). Sent as field_dims in the hello.
    gripper_channels: int = 1
    has_bimanual_eef_pose: bool = False
    advertise_joint_state: bool = True
    simulation: bool = False
    gripper_writable: bool = True  # False for a gripper that only reports state
    ik_profile: str = ""  # Only when the arm and tool match a calibrated bridge.
    has_base_pose: bool = False  # Reports measured [x (m), y (m), yaw (rad)] in world/odometry.
    base_pose_writable: bool = False  # Accepts absolute base targets independently of state reporting.

    def __post_init__(self) -> None:
        if type(self.has_base_pose) is not bool or type(self.base_pose_writable) is not bool:
            raise ValueError("has_base_pose and base_pose_writable must be booleans")
        if "libero_osc" in self.modes and not (self.simulation and self.embodiment == "libero_panda" and self.dof == 7):
            raise ValueError("libero_osc is reserved for the 7-DoF LIBERO Panda simulator")

    def field_dims(self) -> dict[str, int]:
        return {"gripper": self.gripper_channels} if self.has_gripper and self.gripper_channels != 1 else {}

    def action_fields(self) -> list[str]:
        fields = ["gripper"] if self.has_gripper and self.gripper_writable else []
        if self.base_pose_writable:
            fields.append("base_pose")
        return fields

    def state_fields(self) -> list[str]:
        fields = ["joint_pos", "joint_vel"] if self.advertise_joint_state else []
        if self.has_eef_pose:
            fields.append("eef_pose")
        if self.has_bimanual_eef_pose:
            fields.append("bimanual_eef_pose")
        if self.has_gripper:
            fields.append("gripper")
        if self.has_base_pose:
            fields.append("base_pose")
        return fields


def validate_base_pose(value: Any, *, rows: int | None = None, dtype=np.float64) -> np.ndarray:
    """Validate one planar pose or a full chunk without flattening or broadcasting."""
    shape = (3,) if rows is None else (rows, 3)
    try:
        pose = np.asarray(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"base_pose must be a numeric array of shape {shape}") from exc
    if pose.shape != shape or pose.dtype.kind not in "iuf":
        raise ValueError(f"base_pose must be numeric with shape {shape}, got {pose.shape} {pose.dtype}")
    with np.errstate(over="ignore"):
        pose = pose.astype(dtype, copy=False)
    if not np.isfinite(pose).all():
        raise ValueError("base_pose must be finite")
    return pose


@dataclass
class RobotState:
    t: float  # monotonic seconds
    joint_pos: np.ndarray  # [dof] rad
    joint_vel: np.ndarray | None = None  # [dof] rad/s
    eef_pose: np.ndarray | None = None  # [7] xyz (m) + quat xyzw
    gripper: float | np.ndarray | None = None  # raw driver units; [gripper_channels] when more than one
    bimanual_eef_pose: np.ndarray | None = None  # [14] left then right xyz+xyzw
    base_pose: np.ndarray | None = None  # [3] measured world/odometry x, y (m), yaw (rad)


@dataclass
class Command:
    mode: Mode
    target: np.ndarray  # absolute [dof]/[7]/[14], or simulation-only normalized LIBERO OSC [7]
    gripper: float | np.ndarray | None = None  # raw driver units; [gripper_channels] when more than one
    meta: dict[str, Any] = field(default_factory=dict)
    base_pose: np.ndarray | None = None  # [3] absolute world/odometry x, y (m), yaw (rad)


class RobotDriver:
    """Base class; subclasses wrap one vendor SDK."""

    spec: RobotSpec

    def connect(self) -> None:
        raise NotImplementedError

    def read_state(self) -> RobotState:
        raise NotImplementedError

    def command(self, cmd: Command) -> None:
        """Set absolute targets within one control tick.

        A writable base driver must enforce its own speed, workspace and
        watchdog limits. Cancel base motion on hold() and on base_pose=None.
        """
        raise NotImplementedError

    def prepare_motion(self) -> None:
        """Optional explicit control handoff after a non-dry-run was confirmed."""

    def prepare_run(self, stop: Event) -> bool:
        """Optional startup motion before the first policy observation; False if cancelled."""
        if stop.is_set():
            return False
        self.prepare_motion()
        return not stop.is_set()

    def hold(self) -> None:
        """Stop moving and hold the current pose."""
        raise NotImplementedError

    def home(self) -> None:
        raise NotImplementedError

    def validate_home(self) -> None:
        """Validate configured home before optional startup motion, when supported."""

    def home_with_stop(self, stop: Event) -> bool:
        """Compatibility hook; drivers with long homing moves can poll stop."""
        if stop.is_set():
            return False
        self.home()
        return not stop.is_set()

    def record_home(self):
        """Read and save a home pose, without taking motion control."""
        raise NotImplementedError("this driver does not support record-home")

    def trace_state(self) -> dict:
        """Cached execution diagnostics only; never perform hardware I/O here."""
        return {}

    def close(self) -> None:
        pass


class FunctionDriver(RobotDriver):
    """A driver from plain callables, for SDKs that need no class of their own.

    ``read_state`` and ``command`` are required; ``hold`` defaults to
    commanding the current joint position, ``home``/``connect``/``close``
    to doing nothing. ``spec`` may be a :class:`RobotSpec` or a dict of its
    fields (``joint_limits`` and ``max_joint_vel`` as lists).
    """

    def __init__(
        self,
        spec: RobotSpec | dict,
        read_state: Callable[[], RobotState],
        command: Callable[[Command], None],
        hold: Callable[[], None] | None = None,
        home: Callable[[], None] | None = None,
        connect: Callable[[], None] | None = None,
        close: Callable[[], None] | None = None,
    ) -> None:
        self.spec = spec if isinstance(spec, RobotSpec) else make_spec(**spec)
        if self.spec.base_pose_writable and not callable(hold):
            raise ValueError("base_pose_writable requires an explicit hold callback to stop the base")
        self._read_state, self._command = read_state, command
        self._hold, self._home, self._connect, self._close = hold, home, connect, close

    def connect(self) -> None:
        if self._connect:
            self._connect()

    def read_state(self) -> RobotState:
        return self._read_state()

    def command(self, cmd: Command) -> None:
        self._command(cmd)

    def hold(self) -> None:
        if self._hold:
            self._hold()
        else:
            self._command(Command(mode="joint_pos", target=np.asarray(self._read_state().joint_pos)))

    def home(self) -> None:
        if self._home is None:
            raise NotImplementedError("this FunctionDriver has no home()")
        self._home()

    def close(self) -> None:
        if self._close:
            self._close()


def make_spec(
    embodiment: str,
    dof: int,
    joint_limits: Any,
    max_joint_vel: Any,
    **kw: Any,
) -> RobotSpec:
    """A :class:`RobotSpec` from plain values; ``max_joint_vel`` may be one number for all joints."""
    limits = np.asarray(joint_limits, dtype=np.float64).reshape(int(dof), 2)
    vel = np.broadcast_to(np.asarray(max_joint_vel, dtype=np.float64), (int(dof),)).copy()
    if "modes" in kw:
        kw["modes"] = tuple(kw["modes"])
    if "gripper_range" in kw:
        kw["gripper_range"] = tuple(kw["gripper_range"])
    return RobotSpec(embodiment=embodiment, dof=int(dof), joint_limits=limits, max_joint_vel=vel, **kw)


# Built-in kinds (kind -> "module:Class"). Your own arm does not go here: see
# vla_maas_robot.plugins (entry points, "module:Class" kinds, register_driver).
DRIVERS: dict[str, str] = plugins.BUILTIN["drivers"]


def make_driver(cfg: dict) -> RobotDriver:
    """Instantiate ``cfg["kind"]`` (see :mod:`vla_maas_robot.plugins`) with the other keys as arguments."""
    driver = plugins.build("drivers", cfg)
    if not isinstance(driver, RobotDriver):
        raise plugins.PluginError(f"driver {cfg.get('kind')!r} built a {type(driver).__name__}, not a RobotDriver")
    return driver

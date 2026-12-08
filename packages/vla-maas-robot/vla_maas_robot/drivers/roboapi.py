# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""RoboAPI hardware adapters (Pokebot's RoboAPI) as vla-maas-robot plugins.

RoboAPI's built-in adapters (arms ``ur`` and ``franka``, grippers ``modbus``
and ``urcap`` — Robotiq over RS-485 —, camera ``v4l2``) and any third-party
adapter package (``roboapi new-embodiment``, entry points in
``roboapi.arms`` / ``roboapi.grippers`` / ``roboapi.cameras``) provide Arm /
Gripper / Camera devices (developers.pokebot.com/docs/roboapi/latest/
hardware-adapters). Both are resolved through roboapi's own registry
(``roboapi.hardware.registry.component_plugin``), which merges the built-ins
with the entry points. :class:`RoboApiDriver` wraps one arm and optionally
one gripper; :class:`RoboApiCamera` wraps one camera.

What the wrapper does:

- poses: roboapi arms read and write the native flange centre as
  ``[x, y, z, qw, qx, qy, qz]``; ``RobotState``/``Command`` carry xyzw —
  converted both ways and otherwise passed through untouched (no calibration
  and no TCP offset here; frame mapping is the model card's business, the
  RoboAPI bridge's task-frame step for instance).
- commands: ``eef_pose`` only — roboapi arms take pose targets and have no
  joint command path (``get_joints`` is read-only).
- gripper: a roboapi Gripper's normalized opening (0 closed, 1 open) is the
  raw driver unit, so ``gripper_range`` stays (0, 1).
- the adapter owns its SDK connection, interpolation, step limits and hold
  (roboapi's contract; the Franka one clamps Cartesian speed by config), so
  ``command`` stays a non-blocking target update, as ours asks.
- ``home`` has no roboapi equivalent: configure ``home_pose`` (native frame,
  xyzw) and the driver servos it, or leave it out and ``home()`` raises like
  any driver without a home.

Adapters select their factory option by the config's own fields: a plugin's
options carry ``selectors`` (the Franka one: ``{"robot_model": "fr3"}``) that
must match fields of the same name in ``arm_config`` / ``gripper_config`` /
the camera's ``config``. The ``roboapi`` package is imported lazily, on
``connect()`` / ``open()`` — it must be installed on the robot PC (it is a
dependency of every adapter's config classes anyway), but robot files parse
without it.
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from vla_maas_robot.cameras import Camera
from vla_maas_robot.driver import Command, RobotDriver, RobotState, make_spec
from vla_maas_robot.plugins import PluginError

ARMS_KIND = "arm"
GRIPPERS_KIND = "gripper"
CAMERAS_KIND = "camera"


def _plugin(kind: str, name: str) -> Any:
    """The roboapi component plugin ``name`` (built-in or entry-point package); monkeypatch me in tests."""
    try:
        from roboapi.hardware.registry import component_plugin
    except ImportError as exc:
        raise PluginError(f"the roboapi package is not installed here (pip install roboapi[franka,gripper]): {exc}") from exc
    try:
        return component_plugin(kind, name)
    except Exception as exc:
        raise PluginError(str(exc)) from exc


def _option(plugin: Any, kind: str, values: dict) -> Any:
    """The plugin's option whose ``selectors`` all match ``values`` (the config's own fields)."""
    options = list(getattr(plugin, "options", None) or ())
    if not options:
        raise PluginError(f"the {kind} adapter declares no options")
    matches = [
        option
        for option in options
        if all(values.get(key) == value for key, value in (getattr(option, "selectors", None) or {}).items())
    ]
    if len(matches) == 1:
        return matches[0]
    keys = sorted({key for o in options for key in (getattr(o, "selectors", None) or {})})
    if keys:  # the way roboapi words it: which fields would have picked exactly one option
        expected = "; ".join(f"{kind}.{key} must be " + "|".join(sorted({o.selectors[key] for o in options if key in o.selectors})) for key in keys)
        raise PluginError(f"the {kind} config does not select one option: {expected}")
    offers = [dict(getattr(o, "selectors", None) or {}) for o in options]
    raise PluginError(f"no {kind} option matches {values}; the adapter offers {offers}")


def _config(option: Any, kind: str, values: dict) -> Any:
    try:
        config = option.config_type(**values)
    except TypeError as exc:
        raise PluginError(f"the {kind} adapter option rejects the config: {exc}") from exc
    validate = getattr(config, "validate", None)
    if callable(validate):
        try:
            validate()
        except Exception as exc:
            raise PluginError(f"the {kind} adapter rejects the config: {exc}") from exc
    return config


def _tool_load(spec: dict | None) -> Any:
    """A roboapi ``ToolLoad`` from config fields (``mass_kg``, ``com_flange_m``, ``inertia_kg_m2``).

    Arms that control through torque (Franka) refuse control without the assembly
    load; copy it from the roboapi wizard's config (its ``tool:`` section).
    """
    if not spec:
        return None
    from roboapi.tool import ToolLoad  # lazy: only the robot PC has roboapi

    return ToolLoad(
        mass_kg=float(spec["mass_kg"]),
        com_flange_m=[float(v) for v in spec["com_flange_m"]],
        inertia_kg_m2=[[float(v) for v in row] for row in spec["inertia_kg_m2"]],
    )


def _device(kind: str, name: str, cfg: dict) -> Any:
    """One roboapi device: resolve the plugin, pick the option, build and check the config."""
    values = {"type": name, **{key: value for key, value in cfg.items() if key != "tool_load"}}
    plugin = _plugin(kind, name)
    option = _option(plugin, kind, values)
    config = _config(option, kind, values)
    tool = _tool_load(cfg.get("tool_load")) if kind == ARMS_KIND else None
    return plugin.create(config, tool) if kind == ARMS_KIND else plugin.create(config)


def _wxyz_to_xyzw(pose7: Any) -> np.ndarray:
    """``[x, y, z, qw, qx, qy, qz]`` (roboapi) → normalized ``[x, y, z, qx, qy, qz, qw]``."""
    p = np.asarray(pose7, dtype=np.float64).reshape(-1)
    if p.size != 7:
        raise ValueError(f"expected a 7-value pose, got {p.size} values")
    x, y, z, qw, qx, qy, qz = p
    q = np.array([qx, qy, qz, qw])
    norm = np.linalg.norm(q)
    if norm < 1e-9:
        raise ValueError("the arm reported a zero quaternion")
    return np.r_[x, y, z, q / norm]


def _xyzw_to_wxyz(pose7: Any) -> np.ndarray:
    """``[x, y, z, qx, qy, qz, qw]`` → ``[x, y, z, qw, qx, qy, qz]``."""
    p = np.asarray(pose7, dtype=np.float64).reshape(-1)
    if p.size != 7:
        raise ValueError(f"expected a 7-value pose, got {p.size} values")
    x, y, z, qx, qy, qz, qw = p
    return np.array([x, y, z, qw, qx, qy, qz])


def _quat_mul_wxyz(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    w1, x1, y1, z1 = a
    w2, x2, y2, z2 = b
    return np.array(
        [
            w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
            w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
            w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
        ]
    )


def _rotation_between(from_quat_wxyz: np.ndarray, to_quat_wxyz: np.ndarray) -> np.ndarray:
    """Axis-angle (rad × unit axis) of the rotation taking ``from_quat`` to ``to_quat`` (wxyz)."""
    from_quat = np.asarray(from_quat_wxyz, dtype=np.float64)
    conj = np.r_[from_quat[0], -from_quat[1:]]  # conjugate, wxyz order
    q = _quat_mul_wxyz(np.asarray(to_quat_wxyz, dtype=np.float64), conj)
    if q[0] < 0:  # q and -q are the same rotation; keep the short way
        q = -q
    angle = 2.0 * np.arccos(np.clip(q[0], -1.0, 1.0))
    if angle < 1e-9:
        return np.zeros(3)
    return q[1:] / np.sin(angle / 2.0) * angle


class RoboApiDriver(RobotDriver):
    """One ``roboapi.arms`` adapter (and optionally a ``roboapi.grippers`` one) as a driver."""

    def __init__(
        self,
        arm: str,
        *,
        gripper: str | None = None,
        arm_config: dict | None = None,
        gripper_config: dict | None = None,
        embodiment: str | None = None,
        dof: int = 6,
        joint_limits: list | None = None,
        max_joint_vel: float | list = 1.5,
        native_hz: float = 100.0,
        home_pose: list | None = None,
        home_gripper: float | None = None,
        home_speed_m: float = 0.01,  # homing pace (pure pursuit); the adapter's own feedback yanks at far targets
        home_rot_speed: float = 0.15,  # rad/s; 0.05 made a 180 deg homing exceed the timeout
        tool_load: dict | None = None,
    ) -> None:
        self.spec = make_spec(
            embodiment or arm,
            dof,
            joint_limits if joint_limits is not None else [[-2.8, 2.8]] * int(dof),
            max_joint_vel,
            modes=("eef_pose",),
            has_gripper=gripper is not None,
            gripper_range=(0.0, 1.0),
            native_hz=native_hz,
        )
        self._arm_name, self._gripper_name = arm, gripper
        self._arm_cfg, self._gripper_cfg = dict(arm_config or {}), dict(gripper_config or {})
        self._home_pose = None if home_pose is None else np.asarray(home_pose, dtype=np.float64).reshape(-1)
        if self._home_pose is not None and self._home_pose.size != 7:
            raise ValueError("home_pose must be [x, y, z, qx, qy, qz, qw] (native frame)")
        self._home_gripper = home_gripper
        self._home_speed_m, self._home_rot_speed = float(home_speed_m), float(home_rot_speed)
        self._arm_cfg["tool_load"] = tool_load or self._arm_cfg.get("tool_load")
        self.arm: Any = None
        self.gripper: Any = None

    def connect(self) -> None:
        if self.arm is None:
            self.arm = _device(ARMS_KIND, self._arm_name, self._arm_cfg)
        self.arm.connect(calibration=False)  # we never enter roboapi's calibration flow
        if self._gripper_name:
            if self.gripper is None:
                self.gripper = _device(GRIPPERS_KIND, self._gripper_name, self._gripper_cfg)
            self.gripper.connect()

    def read_state(self) -> RobotState:
        if self.arm is None:
            raise RuntimeError("not connected")
        return RobotState(
            t=time.monotonic(),
            joint_pos=np.asarray(self.arm.get_joints(), dtype=np.float64).reshape(-1),
            eef_pose=_wxyz_to_xyzw(self.arm.get_eef_pose()),
            gripper=None if self.gripper is None else float(self.gripper.get_ratio()),
        )

    def command(self, cmd: Command) -> None:
        if cmd.mode != "eef_pose":
            raise ValueError(f"roboapi arms take eef_pose targets only (get_joints is read-only), got {cmd.mode!r}")
        if self.arm is None:
            raise RuntimeError("not connected")
        self.arm.servo_pose(_xyzw_to_wxyz(cmd.target))
        if self.gripper is not None and cmd.gripper is not None:
            self.gripper.set_ratio(float(np.asarray(cmd.gripper)))

    def hold(self) -> None:
        hold = getattr(self.arm, "hold", None)
        if callable(hold):  # the adapter's own stop; without one, hold the measured pose, as roboapi does
            hold()
        else:
            self.arm.servo_pose(np.asarray(self.arm.get_eef_pose(), dtype=np.float64))

    def home(self, *, timeout_s: float = 120.0, rate_hz: float = 30.0) -> None:
        """Stream home at a gentle pace: one servo_pose is a nudge, not a move.

        Two roboapi mechanics shape this: the adapter's IK has its own
        feedback pull toward the commanded pose (a far target is yanked at,
        fast, whatever the twist says) and its own reached-deadband (a target
        sub-millimetres ahead is treated as reached and held — a carrot that
        close stalls, as the first pure-pursual cut did on the rig). The
        runtime paces motion by streaming policy rows, targets that lead the
        arm by millimetres. So we home with a carrot on a stick: the commanded
        target always leads the measured pose by ``lookahead`` (1 cm, above
        the deadband, like a policy row) while the carrot itself advances
        along the line to home at exactly ``home_speed_m`` / ``home_rot_speed``
        — the lead keeps the feedback engaged, the advance sets the pace.
        Within 5 mm / 3 deg the commanded target is home itself, held with a
        zero twist for half a second.
        """
        if self._home_pose is None:
            raise NotImplementedError("no home_pose configured; roboapi arms have no built-in home")
        if self.arm is None:
            raise RuntimeError("not connected")
        target = _xyzw_to_wxyz(self._home_pose)
        dt = 1.0 / rate_hz
        lookahead_m, lookahead_rad = 0.01, 0.05
        pos_tol_m, rot_tol_rad = 0.005, np.deg2rad(3.0)

        start = np.asarray(self.arm.get_eef_pose(), dtype=np.float64)
        direction = target[:3] - start[:3]
        total = float(np.linalg.norm(direction))
        direction = direction / total if total > 0 else np.zeros(3)
        rot_error0 = _rotation_between(start[3:], target[3:])
        total_angle = float(np.linalg.norm(rot_error0))
        rot_axis = rot_error0 / total_angle if total_angle > 0 else np.zeros(3)

        def carrot_quat(lead_rad: float) -> np.ndarray:
            if total_angle <= 0:
                return target[3:]
            half = 0.5 * min(lead_rad, total_angle)
            step_q = np.r_[np.cos(half), rot_axis * np.sin(half)]
            return _quat_mul_wxyz(step_q, start[3:])

        deadline = time.monotonic() + timeout_s
        travelled = turned = 0.0
        while True:
            current = np.asarray(self.arm.get_eef_pose(), dtype=np.float64)
            distance = float(np.linalg.norm(target[:3] - current[:3]))
            angle = float(np.linalg.norm(_rotation_between(current[3:], target[3:])))
            if distance <= pos_tol_m and angle <= rot_tol_rad:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"homing did not converge: {distance * 1e3:.0f} mm, {np.rad2deg(angle):.0f} deg left")
            travelled = min(total, travelled + self._home_speed_m * dt)
            turned = min(total_angle, turned + self._home_rot_speed * dt)
            carrot = np.empty(7)
            carrot[:3] = start[:3] + direction * min(travelled + lookahead_m, total)
            carrot[3:] = carrot_quat(turned + lookahead_rad)
            velocity = np.zeros(6)
            velocity[:3] = direction * self._home_speed_m
            velocity[3:] = rot_axis * self._home_rot_speed
            self.arm.servo_pose(carrot, velocity)
            time.sleep(dt)
        for _ in range(int(0.5 * rate_hz)):  # damp: hold the reached home with a zero twist
            self.arm.servo_pose(target, np.zeros(6))
            time.sleep(dt)
        if self.gripper is not None and self._home_gripper is not None:
            self.gripper.set_ratio(self._home_gripper)

    def recover(self) -> None:
        """roboapi's device recovery after a fault (the arm holds or is homed afterwards)."""
        self.arm.recover()

    def close(self) -> None:
        for device in (self.gripper, self.arm):  # a shared CAN bus: gripper first, as an adapter package coordinates
            if device is not None:
                device.disconnect()


class RoboApiCamera(Camera):
    """One ``roboapi.cameras`` adapter as a vla-maas-robot camera (raw view, RGB)."""

    def __init__(self, camera: str, config: dict | None = None) -> None:
        super().__init__()
        self._camera_name, self._cfg = camera, dict(config or {})
        self.cam: Any = None

    def open(self) -> None:
        if self.cam is None:
            self.cam = _device(CAMERAS_KIND, self._camera_name, self._cfg)
        self.cam.connect()

    def grab(self) -> np.ndarray:
        if self.cam is None:
            raise RuntimeError("not opened")
        image, _age_s = self.cam.read()
        array = np.asarray(image)
        if array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] != 3:
            raise ValueError(f"expected a uint8 [H, W, 3] RGB frame, got {array.dtype} {array.shape}")
        return array

    def release(self) -> None:
        if self.cam is not None:
            self.cam.disconnect()

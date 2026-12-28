# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Hardware data <-> standard Robot protocol. Knows nothing about any model.

Observation side: camera frames under their protocol roles, resized to what
the server asked for; state in SI units, the gripper mapped to ``[0, 1]`` and
``eef_pose`` optionally moved into a calibrated base frame. Action side: the
inverse mapping, one ``Command`` per chunk row.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from vla_maas_protocol import RobotHello, ServerHello, encode_jpeg, resize_with_pad
from vla_maas_protocol import geometry as geo
from vla_maas_protocol.messages import state_value_problems, validate_action_fields, validate_image_size

from vla_maas_robot.driver import Command, RobotSpec, RobotState, validate_base_pose

# protocol eef_pose width: xyz (m) + quaternion xyzw
_EEF_WIDTH = 3 + geo.rotation_dim("quat")


@dataclass
class Calibration:
    gripper_raw_range: tuple[float, float] | None = None  # raw closed, raw open; None = the driver's
    gripper_invert: bool = False
    base_xyz: tuple[float, float, float] = (0.0, 0.0, 0.0)  # driver base frame in the standard base frame
    base_rpy: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @classmethod
    def from_dict(cls, d: dict | None) -> Calibration:
        d = dict(d or {})
        gripper = d.pop("gripper", {}) or {}
        base = d.pop("base_frame", {}) or {}
        if d:
            raise ValueError(f"unknown calibration keys: {sorted(d)}")
        raw = gripper.get("raw_range")
        return cls(
            gripper_raw_range=tuple(raw) if raw is not None else None,
            gripper_invert=bool(gripper.get("invert", False)),
            base_xyz=tuple(base.get("xyz", (0.0, 0.0, 0.0))),
            base_rpy=tuple(base.get("rpy", (0.0, 0.0, 0.0))),
        )


class RobotAdapter:
    def __init__(
        self,
        spec: RobotSpec,
        roles: list[str],
        calibration: Calibration | None = None,
        sensors: dict[str, dict[str, list[int]]] | None = None,
    ) -> None:
        self.spec = spec
        self.roles = list(roles)
        self.sensors = {name: {ch: list(shape) for ch, shape in chans.items()} for name, chans in (sensors or {}).items()}
        self.cal = calibration or Calibration()
        if spec.simulation and spec.embodiment == "libero_panda" and (
            any(self.cal.base_xyz) or any(self.cal.base_rpy)
        ):
            raise ValueError("LIBERO observations must retain the simulator's native frame")
        lo, hi = self.cal.gripper_raw_range or spec.gripper_range
        self._grip_lo, self._grip_hi = float(lo), float(hi)
        self._base_q = geo.rpy_to_quat(np.asarray(self.cal.base_rpy, dtype=np.float64))
        self._base_t = np.asarray(self.cal.base_xyz, dtype=np.float64)
        self.server: ServerHello | None = None

    # -- handshake ------------------------------------------------------------

    def hello(self, robot_id: str, jpeg: bool) -> RobotHello:
        return RobotHello(
            robot_id=robot_id,
            embodiment=self.spec.embodiment,
            dof=self.spec.dof,
            images=self.roles,
            state=self.spec.state_fields(),
            action_spaces=list(self.spec.modes),
            image_encodings=["raw", "jpeg"] if jpeg else ["raw"],
            sensors=dict(self.sensors),
            field_dims=self.spec.field_dims(),
            simulation=self.spec.simulation,
            ik_profile=self.spec.ik_profile,
            action_fields=self.spec.action_fields(),
        )

    def configure(self, server: ServerHello) -> None:
        self.server = server

    # -- units ----------------------------------------------------------------

    def gripper_to_std(self, raw):
        """Raw driver units to ``[0, 1]``: a float for one channel, a ``[N]`` array for N."""
        g = (np.asarray(raw, dtype=np.float64) - self._grip_lo) / (self._grip_hi - self._grip_lo)
        g = 1.0 - g if self.cal.gripper_invert else g
        g = np.clip(g, 0.0, 1.0)
        return float(g) if g.ndim == 0 else g

    def gripper_from_std(self, g):
        g = np.clip(np.asarray(g, dtype=np.float64), 0.0, 1.0)
        g = 1.0 - g if self.cal.gripper_invert else g
        raw = self._grip_lo + g * (self._grip_hi - self._grip_lo)
        return float(raw) if raw.ndim == 0 else raw

    def pose_to_std(self, pose: np.ndarray) -> np.ndarray:
        xyz = geo.quat_rotate(self._base_q, pose[:3]) + self._base_t
        return np.concatenate((xyz, geo.quat_normalize(geo.quat_mul(self._base_q, pose[3:7]))))

    def pose_from_std(self, pose: np.ndarray) -> np.ndarray:
        inv = geo.quat_conj(self._base_q)
        xyz = geo.quat_rotate(inv, np.asarray(pose[:3]) - self._base_t)
        return np.concatenate((xyz, geo.quat_normalize(geo.quat_mul(inv, pose[3:7]))))

    # -- frames ---------------------------------------------------------------

    def _prepare_image(self, role: str, frame: np.ndarray) -> np.ndarray:
        size = self.server.requires.images.get(role) if self.server is not None else None
        if size == "any":
            validate_image_size(size, *frame.shape[:2])
        elif size is not None:
            frame = resize_with_pad(frame, *size)
        return frame

    def encode_image(
        self, role: str, frame: np.ndarray, jpeg_quality: int | None = None
    ) -> dict | np.ndarray:
        frame = self._prepare_image(role, frame)
        return encode_jpeg(frame, jpeg_quality) if jpeg_quality else np.ascontiguousarray(frame).copy()

    def build_obs(
        self,
        state: RobotState,
        frames: dict[str, tuple[float, np.ndarray]],
        *,
        seq: int,
        instruction: str,
        episode_id: str,
        jpeg_quality: int | None = None,
        sensors: dict[str, tuple[float, dict[str, np.ndarray]]] | None = None,
        task_id: str | None = None,
        subtask_id: str | None = None,
    ) -> dict:
        sizes = self.server.requires.images if self.server else {}
        images = {}
        for role, (_, frame) in frames.items():
            if self.server is not None and role not in sizes:
                continue  # the model does not use this camera; do not send it
            frame = self._prepare_image(role, frame)
            images[role] = encode_jpeg(frame, jpeg_quality) if jpeg_quality else np.ascontiguousarray(frame)
        # Check raw driver values before clipping grippers or normalizing rotations.
        raw = {name: value for name in self.spec.state_fields() if (value := getattr(state, name)) is not None}
        if problems := state_value_problems(raw):
            raise ValueError("; ".join(problems))
        std_state = {}
        if "joint_pos" in raw:
            std_state["joint_pos"] = np.asarray(state.joint_pos, dtype=np.float32)
        if "joint_vel" in raw:
            std_state["joint_vel"] = np.asarray(state.joint_vel, dtype=np.float32)
        if "eef_pose" in raw:
            if self.spec.simulation and self.spec.embodiment == "libero_panda":
                # The native adapter computes OpenPI's axis-angle before the
                # final float32 state cast; keep the original quaternion here.
                std_state["eef_pose"] = np.asarray(state.eef_pose).copy()
            else:
                std_state["eef_pose"] = self.pose_to_std(np.asarray(state.eef_pose)).astype(np.float32)
        if "bimanual_eef_pose" in raw:
            std_state["bimanual_eef_pose"] = geo.validate_bimanual_pose(state.bimanual_eef_pose).astype(np.float32)
        if self.spec.has_base_pose:
            std_state["base_pose"] = validate_base_pose(state.base_pose, dtype=np.float32).copy()
        if "gripper" in raw:
            std_state["gripper"] = np.asarray(self.gripper_to_std(state.gripper), dtype=np.float32).reshape(-1)
            if std_state["gripper"].shape != (self.spec.gripper_channels,):
                raise ValueError(
                    f"driver gripper has {std_state['gripper'].size} value(s), spec has {self.spec.gripper_channels} channel(s)"
                )
        if self.server is not None:
            # Fail here, with the field names, instead of as a gateway "bad_obs"
            # after the round trip. The gateway derives these from the adapter
            # it serves the model with, so they are the real contract.
            missing_roles = [role for role in self.server.requires.images if role not in frames]
            if missing_roles:
                raise ValueError(f"model needs camera(s) {missing_roles}; robot has {sorted(frames)}")
            missing_state = [name for name in self.server.requires.state if name not in std_state]
            if missing_state:
                raise ValueError(f"model needs state {missing_state}; driver provides {sorted(std_state)}")
        obs = {
            "type": "obs",
            "seq": seq,
            "t": state.t,
            "episode_id": episode_id,
            "instruction": instruction,
            "images": images,
            "state": std_state,
        }
        # Sensors go out only for the channels the model asks for in requires.sensors;
        # a model (or a gateway predating sensors) that asks for none gets none.
        wanted = self.server.requires.sensors if self.server else {}
        if wanted:
            sensors = sensors or {}
            missing = [name for name in wanted if name not in sensors]
            if missing:
                raise ValueError(f"model needs sensor(s) {missing}; robot has {sorted(sensors)}")
            out = {}
            for name, channels in wanted.items():
                values = sensors[name][1]
                lost = [ch for ch in channels if ch not in values]
                if lost:
                    raise ValueError(f"model needs {name} channel(s) {lost}; sensor gives {sorted(values)}")
                out[name] = {ch: np.asarray(values[ch], dtype=np.float32) for ch in channels}
            obs["sensors"] = out
        # Additive task fields: gateways that predate orchestration ignore them.
        if task_id is not None:
            obs["task_id"] = task_id
        if subtask_id is not None:
            obs["subtask_id"] = subtask_id
        return obs

    def to_commands(self, msg: dict) -> list[Command]:
        """Translate a chunk into hardware targets or explicit LIBERO simulator controls.

        The server names its action space in every chunk; every valid space is
        already one the robot advertised in its hello. This validates the name
        and the layout before converting, so a model/served-adapter mismatch
        fails loudly instead of feeding pose numbers to a joint controller.
        """
        space = msg.get("space")
        provides = self.server.provides if self.server else None
        expected_mode = "normalized_delta" if space == "libero_osc" else "absolute"
        if msg.get("mode", "absolute") != expected_mode:
            raise ValueError(f"expected {expected_mode} actions, got {msg.get('mode')!r}")
        if provides is not None and getattr(provides, "mode", "absolute") != expected_mode:
            raise ValueError("action mode disagrees with the server handshake")
        if space == "libero_osc" and not (self.spec.simulation and self.spec.embodiment == "libero_panda"):
            raise ValueError("libero_osc actions require the LIBERO simulator")
        if provides is not None and space != provides.space:
            raise ValueError(f"server sent {space!r} actions but its handshake advertised {provides.space!r}")
        if space not in self.spec.modes:
            raise ValueError(f"{self.spec.embodiment} accepts {list(self.spec.modes)}, server sent {space!r}")
        actions = msg.get("actions") or {}
        if space not in actions:
            raise ValueError(f"actions message has no {space!r} column; got {sorted(actions)}")
        arm = np.asarray(actions[space], dtype=np.float64)
        width = {"eef_pose": _EEF_WIDTH, "bimanual_eef_pose": 14, "libero_osc": 7}.get(space, self.spec.dof)
        if arm.ndim != 2 or arm.shape[0] < 1:
            raise ValueError(f"{space} actions must be [rows, {width}], got {arm.shape}")
        if arm.shape[1] != width:
            raise ValueError(f"{space} actions have width {arm.shape[1]}, expected {width}")
        if not np.isfinite(arm).all():
            raise ValueError(f"{space} actions contain NaN or Inf")
        base = None
        if "base_pose" in actions:
            if space == "libero_osc" or not self.spec.base_pose_writable:
                raise ValueError("driver cannot execute base_pose actions in this mode")
            if provides is not None and "base_pose" not in provides.fields:
                raise ValueError("base_pose actions were not declared in the server handshake")
            base = validate_base_pose(actions["base_pose"], rows=len(arm))
        grip = actions.get("gripper")
        if space == "libero_osc" and grip is not None:
            raise ValueError("libero_osc embeds its gripper control in column 7")
        channels = self.spec.gripper_channels
        if grip is not None:
            grip = np.asarray(grip, dtype=np.float64)
            if "gripper" not in self.spec.action_fields():
                raise ValueError("driver cannot execute gripper actions")
            if grip.shape != (len(arm), channels):
                raise ValueError(f"gripper actions have shape {grip.shape}, expected ({len(arm)}, {channels})")
            grip = grip[:, 0] if channels == 1 else grip
            if not np.isfinite(grip).all():
                raise ValueError("gripper actions contain NaN or Inf")
        if space == "eef_pose":
            arm = np.stack([self.pose_from_std(row) for row in arm])
        elif space == "bimanual_eef_pose":
            arm = np.stack([geo.validate_bimanual_pose(row) for row in arm])
        if provides is not None:
            validate_action_fields(actions, provides)
        return [
            Command(
                mode=space,
                target=row,
                gripper=None if grip is None else self.gripper_from_std(grip[i]),
                base_pose=None if base is None else base[i].copy(),
            )
            for i, row in enumerate(arm)
        ]

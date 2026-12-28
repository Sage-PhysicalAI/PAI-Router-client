# SPDX-License-Identifier: MIT
"""Quanta X1 Pro dual-arm native end-pose driver (left/right arm-neutral frames).

``connect`` is always read-only. Only the explicit ``prepare_motion`` handoff
after a confirmed slow/live run opens SDK mode 0; dry_run and check never do.
The model's actions stay in pose space through MaaS. The vendor controller owns
its own motor/joint conversion.
"""

from __future__ import annotations

import logging
import json
import math
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from vla_maas_protocol import geometry as geo
from vla_maas_robot.driver import Command, RobotSpec, RobotState
from vla_maas_robot.drivers.quanta.driver import QuantaX1ProDriver, SIDES
from vla_maas_robot.drivers.quanta.feedback import Feedback, TOPICS, docker_python
from vla_maas_robot.drivers.quanta.lift import move_lift
from vla_maas_robot.drivers.quanta.sdk import SDK, Session

log = logging.getLogger(__name__)
POSE_WORKER = Path(__file__).with_name("ros_pose_feedback.py")
# ROS feedback and saved home files retain the exact vendor frame IDs.
VENDOR_FRAMES = {side: f"{side}_arm_neutral" for side in SIDES}
POSE_TOPICS = tuple(f"/{side}_arm/end_pose" for side in SIDES)


class QuantaX1ProPoseDriver(QuantaX1ProDriver):
    """A bimanual pose driver; SDK gripper units must be configured separately."""

    def __init__(self, *, sdk_gripper_range: tuple[float, float] | list[float] | None = None,
                 home_pose_file: str = "~/.config/maas/quanta-eef-home.json",
                 home_speed_m_s: float = 0.02, home_rotation_speed_rad_s: float = 0.10,
                 home_timeout_s: float = 60.0, home_position_tolerance_m: float = 0.005,
                 home_rotation_tolerance_rad: float = 0.03, home_settle_s: float = 0.5,
                 startup_lift_m: float | None = None, startup_lift_speed_m_s: float = 0.02,
                 state_dir: str = "~/.cache/vla-maas/quanta-eef", **kwargs) -> None:
        kwargs.setdefault("native_home", False)
        kwargs.setdefault("keep_enabled_on_exit", False)
        kwargs.setdefault("dream_api_compat", False)
        super().__init__(state_dir=state_dir, **kwargs)
        if self.native_home or self.dream_api_compat or self.joint_target_limiter is not None:
            raise ValueError("Quanta pose driver cannot use the Dream joint execution profile or TCP joint limiter")
        if not 0 < self.max_gripper_step <= 1:
            raise ValueError("max_gripper_step must be a normalized per-row fraction in (0, 1]")
        self.sdk_gripper_range = None if sdk_gripper_range is None else tuple(float(x) for x in sdk_gripper_range)
        if self.sdk_gripper_range is not None and (
            len(self.sdk_gripper_range) != 2 or not np.isfinite(self.sdk_gripper_range).all()
            or self.sdk_gripper_range[0] == self.sdk_gripper_range[1]
        ):
            raise ValueError("sdk_gripper_range must be two different command-unit endpoints")
        self.home_pose_file = Path(home_pose_file).expanduser()
        self.home_speed_m_s = float(home_speed_m_s)
        self.home_rotation_speed_rad_s = float(home_rotation_speed_rad_s)
        self.home_timeout_s = float(home_timeout_s)
        self.home_position_tolerance_m = float(home_position_tolerance_m)
        self.home_rotation_tolerance_rad = float(home_rotation_tolerance_rad)
        self.home_settle_s = float(home_settle_s)
        home_limits = [self.home_speed_m_s, self.home_rotation_speed_rad_s, self.home_timeout_s,
                       self.home_position_tolerance_m, self.home_rotation_tolerance_rad]
        if not all(math.isfinite(value) and value > 0 for value in home_limits):
            raise ValueError("Quanta home speeds, timeout and tolerances must be finite and positive")
        if not math.isfinite(self.home_settle_s) or self.home_settle_s < 0:
            raise ValueError("home_settle_s must be finite and non-negative")
        self.startup_lift_m = None if startup_lift_m is None else float(startup_lift_m)
        self.startup_lift_speed_m_s = float(startup_lift_speed_m_s)
        if self.startup_lift_m is not None and not 0 <= self.startup_lift_m <= 0.78:
            raise ValueError("startup_lift_m must be finite and between 0 and 0.78 m")
        if not 0 < self.startup_lift_speed_m_s <= 0.05:
            raise ValueError("startup_lift_speed_m_s must be finite and in (0, 0.05] m/s")
        self._write_lock = threading.Lock()  # serialize a stop with any in-flight SDK write
        self._last_pose_write_t: float | None = None
        self._last_pose_write_ms: float | None = None
        self.spec = RobotSpec(
            embodiment=self.spec.embodiment, dof=12,
            joint_limits=self.spec.joint_limits, max_joint_vel=self.spec.max_joint_vel,
            modes=("bimanual_eef_pose",), has_eef_pose=False,
            has_bimanual_eef_pose=True,
            advertise_joint_state=False,
            gripper_range=self.spec.gripper_range, native_hz=self.spec.native_hz,
            gripper_channels=2,
        )

    def connect(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.feedback = Feedback(
                self.container, self.ros_setup, self.max_feedback_age_s,
                self.state_dir / "pose-feedback.stderr.log",
                command=docker_python(self.container, self.ros_setup, POSE_WORKER.read_text(encoding="utf-8")),
            )
            self.feedback.wait_all(topics=TOPICS + POSE_TOPICS, wait=8.0,
                                   max_age=self.max_feedback_age_s)
            self.read_state()
        except BaseException:
            self.close()
            raise

    def _pose(self, side: str) -> np.ndarray:
        sample = self.feedback.read(f"/{side}_arm/end_pose")
        frame = VENDOR_FRAMES[side]
        if sample.get("frame") != frame:
            raise ValueError(f"{side} end pose frame {sample.get('frame')!r}, expected {frame!r}")
        pose = np.asarray(sample["position"] + sample["orientation"], dtype=np.float64)
        if pose.shape != (7,) or not np.isfinite(pose).all():
            raise ValueError(f"{side} end pose must be seven finite numbers")
        norm = float(np.linalg.norm(pose[3:7]))
        if abs(norm - 1.0) > 1e-3:
            raise ValueError(f"{side} end pose quaternion norm {norm:g} is not one")
        pose[3:7] /= norm
        return pose

    def read_state(self) -> RobotState:
        state = super().read_state()  # local joint-limit and gripper checks; neither goes to the pose model
        state.bimanual_eef_pose = np.concatenate([self._pose(side) for side in SIDES])
        return state

    def prepare_motion(self) -> None:
        if not self.motion_enabled:
            raise RuntimeError("Quanta pose driver is read-only (motion_enabled: false)")
        if self.sdk_gripper_range is None:
            raise RuntimeError("sdk_gripper_range must be verified and set before pose motion")
        if self.feedback is None:
            raise RuntimeError("Quanta pose feedback is not connected")
        if self.session is not None:
            return
        self.read_state()
        try:
            self.sdk = SDK(self.sdk_address, self.descriptor)
            self.session = Session(self.sdk_address, self.descriptor,
                                   self.heartbeat_state_file or self.state_dir / "pose-exit-heartbeat.json",
                                   control_mode=0).open()
            self._start_writer()
            log.info("Quanta X1 Pro: native end-pose control taken (heartbeat %s)", self.session.client_id)
        except BaseException:
            self.close()
            raise

    def prepare_run(self, stop: threading.Event) -> bool:
        if stop.is_set():
            return False
        self.prepare_motion()
        if self.startup_lift_m is not None:
            return move_lift(self.sdk, self.session, self.startup_lift_m, stop,
                             speed_m_s=self.startup_lift_speed_m_s)
        return not stop.is_set()

    def validate_home(self) -> None:
        self._home_pose()

    def command(self, cmd: Command) -> None:
        if cmd.mode != "bimanual_eef_pose":
            raise ValueError(f"Quanta pose driver requires bimanual_eef_pose, got {cmd.mode!r}")
        self._require_motion()
        pose = geo.validate_bimanual_pose(cmd.target)
        state = self.read_state()
        grip = None
        if cmd.gripper is not None:
            grip = np.asarray(cmd.gripper, dtype=np.float64)
            lo, hi = sorted(self.spec.gripper_range)
            if grip.shape != (2,) or not np.isfinite(grip).all() or np.any(grip < lo) or np.any(grip > hi):
                raise ValueError("Quanta pose gripper targets must be two finite values in gripper_range")
        with self._lock:
            now = time.monotonic()
            start = state.bimanual_eef_pose if self._sent is None else self._sent
            gap = self.interp_max_s if self._last_command_t is None else now - self._last_command_t
            self._plan = (start.copy(), pose.copy(), now,
                          float(np.clip(gap, self.command_period, self.interp_max_s)))
            if grip is not None:
                previous = (np.asarray(state.gripper, dtype=np.float64) if self._grip_commanded is None
                            else self._grip_commanded)
                step = self.max_gripper_step * abs(self.spec.gripper_range[1] - self.spec.gripper_range[0])
                limited = np.clip(grip, previous - step, previous + step)
                if not np.array_equal(limited, grip):
                    log.warning("Quanta pose gripper row limited by max_gripper_step=%s", self.max_gripper_step)
                grip = limited
                self._grip_commanded = grip.copy()
                self._grip_start = np.asarray(state.gripper).copy() if self._grip_sent is None else self._grip_sent.copy()
                self._grip_target = grip.copy()
            self._last_command_t = now
            self._lock.notify_all()

    def trace_state(self) -> dict:
        sent = self._sent
        return {"sdk_sent_bimanual_eef_pose": None if sent is None else sent.copy(),
                "last_pose_write_t": self._last_pose_write_t,
                "last_pose_write_ms": self._last_pose_write_ms}

    def hold(self) -> None:
        if not self.motion_enabled or self.session is None or (self._sent is None and self._plan is None):
            return  # read-only and dry_run cannot send a pose, even on stop
        # Cancel the previous policy target *before* reading feedback. If that
        # read fails, the writer must not keep interpolating toward an old goal.
        with self._write_lock:
            with self._lock:
                self._plan = None
                self._grip_target = None
                self._grip_commanded = None
                self._last_command_t = None
        try:
            state = self.read_state()
            pose = state.bimanual_eef_pose.copy()
        except Exception:  # noqa: BLE001 - stale feedback must never be relabelled as a safe hold target
            log.exception("cannot hold Quanta pose: no fresh neutral-frame feedback")
            return
        # Complete the hold write on the caller thread. Enqueuing it for the
        # writer races with close(), which stops that thread immediately.
        try:
            with self._write_lock:
                self._write(pose, None)  # an arm hold never opens/closes a gripper
            with self._lock:
                self._grip_commanded = np.asarray(state.gripper, dtype=np.float64).copy()
        except Exception:  # noqa: BLE001 - caller still has the hardware e-stop
            log.exception("Quanta measured-pose hold was refused by the SDK")

    def record_home(self) -> Path:
        """Save measured neutral poses without taking SDK control or moving a gripper."""
        pose = geo.validate_bimanual_pose(self.read_state().bimanual_eef_pose)
        record = {
            "version": 1,
            "pose_frames": VENDOR_FRAMES,
            "bimanual_eef_pose": pose.tolist(),
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        path = self.home_pose_file
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=2)
                handle.write("\n")
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return path

    def _home_pose(self) -> np.ndarray:
        try:
            record = json.loads(self.home_pose_file.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"No Quanta home recorded at {self.home_pose_file}; place the arms at the desired home, "
                "then run robotctl record-home --robot <robot.yaml>"
            ) from exc
        if not isinstance(record, dict) or record.get("version") != 1:
            raise ValueError("Quanta home file must have version: 1")
        if record.get("pose_frames") != VENDOR_FRAMES:
            raise ValueError("Quanta home file must use left_arm_neutral and right_arm_neutral frames")
        return geo.validate_bimanual_pose(record.get("bimanual_eef_pose"))

    @staticmethod
    def _home_errors(target: np.ndarray, current: np.ndarray) -> dict:
        errors = {}
        for side, offset in zip(SIDES, (0, 7)):
            distance = float(np.linalg.norm(target[offset:offset + 3] - current[offset:offset + 3]))
            dot = abs(float(np.dot(target[offset + 3:offset + 7], current[offset + 3:offset + 7])))
            angle = 2.0 * math.acos(float(np.clip(dot, 0, 1)))
            errors[side] = {"position_mm": distance * 1000, "rotation_deg": math.degrees(angle)}
        return errors

    @staticmethod
    def _home_error(target: np.ndarray, current: np.ndarray) -> tuple[float, float]:
        errors = QuantaX1ProPoseDriver._home_errors(target, current)
        return (max(item["position_mm"] for item in errors.values()) / 1000,
                math.radians(max(item["rotation_deg"] for item in errors.values())))

    def home(self) -> None:
        self.home_with_stop(threading.Event())

    def home_with_stop(self, stop: threading.Event) -> bool:
        """Return to a recorded pose at explicit speeds, preserving both grippers.

        Targets are paced at 30 Hz independently of the model. A successful SDK
        write is not treated as arrival: both measured poses must reach their
        tolerances. The caller may cancel without waiting for the home timeout.
        """
        if stop.is_set():
            return False
        target = self._home_pose()  # validate the record before SDK handoff
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with (self.state_dir / "home-trace.jsonl").open("a", encoding="utf-8", buffering=1) as trace:
            return self._home_to_target(target, stop, trace)

    def _home_to_target(self, target: np.ndarray, stop: threading.Event, trace) -> bool:
        period = 1.0 / 30.0
        run_id = uuid.uuid4().hex
        begun = time.monotonic()
        trace_failed = False

        def record(event: str, **values) -> None:
            nonlocal trace_failed
            if trace_failed:
                return
            try:
                trace.write(json.dumps({"event": event, "run_id": run_id,
                                        "wall_time": datetime.now(timezone.utc).isoformat(),
                                        "elapsed_s": time.monotonic() - begun, **values}) + "\n")
            except OSError:
                trace_failed = True
                log.exception("Quanta home trace write failed")

        def report(event: str, current: np.ndarray, progress: float) -> None:
            errors = self._home_errors(target, current)
            record(event, errors=errors, measured_pose=current.tolist(), reference_fraction=progress)
            detail = "; ".join(
                f"{side} {values['position_mm']:.2f} mm / {values['rotation_deg']:.2f} deg"
                for side, values in errors.items()
            )
            print(f"home {event} ({time.monotonic() - begun:.1f}s): {detail}", flush=True)

        if stop.is_set():
            return False
        record("prepare_begin", target_pose=target.tolist(), position_tolerance_mm=self.home_position_tolerance_m * 1000,
               rotation_tolerance_deg=math.degrees(self.home_rotation_tolerance_rad),
               settle_s=self.home_settle_s, timeout_s=self.home_timeout_s)
        print(f"home preparing: arrival <= {self.home_position_tolerance_m * 1000:g} mm / "
              f"{math.degrees(self.home_rotation_tolerance_rad):.2f} deg for {self.home_settle_s:g}s; "
              f"timeout {self.home_timeout_s:g}s", flush=True)
        try:
            self.prepare_motion()
        except BaseException as exc:
            record("error", phase="prepare", error=f"{type(exc).__name__}: {exc}")
            raise
        record("prepare_ready")
        deadline = time.monotonic() + self.home_timeout_s
        progress = 0.0
        settled_since = None
        last_report = float("-inf")
        current = None
        first_reference, final_reference = True, False
        try:
            # Discard any prior interpolation before streaming home references.
            self.hold()
            start = self.read_state().bimanual_eef_pose.copy()
            # A direct SDK row can partially succeed (left accepted, right
            # failed). Keep a measured baseline so finally's hold remains
            # active even before the first complete bimanual write.
            with self._lock:
                self._sent = start.copy()
            distance, angle = self._home_error(target, start)
            duration = max(distance / self.home_speed_m_s, angle / self.home_rotation_speed_rad_s, period)
            record("start", measured_pose=start.tolist(), nominal_duration_s=duration)
            while not stop.is_set():
                self._require_motion()
                current = self.read_state().bimanual_eef_pose
                distance, angle = self._home_error(target, current)
                now = time.monotonic()
                if now - last_report >= 1.0:
                    report("progress", current, progress)
                    last_report = now
                if now >= deadline:
                    report("timeout", current, progress)
                    errors = self._home_errors(target, current)
                    raise TimeoutError(f"Quanta home did not converge: {errors}")
                within = distance <= self.home_position_tolerance_m and angle <= self.home_rotation_tolerance_rad
                if within:
                    settled_since = now if settled_since is None else settled_since
                    if now - settled_since >= self.home_settle_s:
                        report("reached", current, progress)
                        return True
                else:
                    settled_since = None
                if within:
                    stop.wait(period)
                    continue
                # Advance by at most one nominal period even when SDK writes
                # are slow; never catch up by jumping over intervening targets.
                progress = min(1.0, progress + period / duration)
                reference = start.copy()
                for offset in (0, 7):
                    reference[offset:offset + 3] = (
                        start[offset:offset + 3] + progress * (target[offset:offset + 3] - start[offset:offset + 3])
                    )
                    reference[offset + 3:offset + 7] = geo.quat_slerp(
                        start[offset + 3:offset + 7], target[offset + 3:offset + 7], progress,
                    )
                if stop.is_set():
                    report("cancelled", current, progress)
                    return False
                if first_reference or (progress >= 1.0 and not final_reference):
                    record("reference", first=first_reference, final=progress >= 1.0,
                           pose=reference.tolist(), reference_fraction=progress)
                    first_reference = False
                    final_reference = progress >= 1.0
                with self._write_lock:
                    self._write(reference, None)
                stop.wait(period)
            if current is not None:
                report("cancelled", current, progress)
            else:
                record("cancelled")
            return False
        except BaseException as exc:
            record("error", phase="home", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            record("hold_begin")
            try:
                self.hold()
            finally:
                record("hold_end")

    def _write_loop(self) -> None:
        try:
            while not self._stop.is_set():
                with self._lock:
                    while self._plan is None and not self._stop.is_set():
                        self._lock.wait(0.1)
                    if self._stop.is_set():
                        return
                    start, goal, t0, duration = self._plan
                    grip_start = None if self._grip_start is None else self._grip_start.copy()
                    grip_goal = None if self._grip_target is None else self._grip_target.copy()
                alpha = min(1.0, (time.monotonic() - t0) / duration)
                parts = []
                for offset in (0, 7):
                    parts.extend((start[offset : offset + 3] + alpha *
                                  (goal[offset : offset + 3] - start[offset : offset + 3]),
                                  geo.quat_slerp(start[offset + 3 : offset + 7],
                                                 goal[offset + 3 : offset + 7], alpha)))
                target = np.concatenate(parts)
                grip = None if grip_goal is None else grip_start + alpha * (grip_goal - grip_start)
                tick = time.monotonic()
                with self._write_lock:
                    with self._lock:
                        if self._plan is None or self._plan[2] != t0:
                            continue  # hold or a newer command superseded this row
                    self._write(target, grip)
                if alpha >= 1.0:
                    with self._lock:
                        if self._plan is not None and self._plan[2] == t0:
                            self._plan = None
                self._stop.wait(max(0.0, self.command_period - (time.monotonic() - tick)))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the next command
            self._fault = exc
            log.exception("Quanta pose writer stopped; the arms keep their last native target")

    def _write(self, pose: np.ndarray, grip: np.ndarray | None) -> None:
        write_start = time.monotonic()
        self.session.check()
        # The vendor's native client verifies the controller mode before every
        # SetEndPose. The check may limit the actual writer rate; it is safer
        # than sending targets after another operator has taken control.
        mode = self.sdk.call("RobotControl", "GetManipulatorControlMode",
                             "xr.sdk.ManipulatorControlModeParam", timeout=0.25)
        if mode.mode != 0:
            raise RuntimeError("native end-pose mode was changed by another controller")
        pose = geo.validate_bimanual_pose(pose)
        for i, side in enumerate(SIDES):
            part = pose[7 * i : 7 * i + 7]
            native = self.sdk.message(
                "geometry_msgs.Pose",
                position=self.sdk.message("geometry_msgs.Point", x=float(part[0]), y=float(part[1]), z=float(part[2])),
                orientation=self.sdk.message("geometry_msgs.Quaternion", x=float(part[3]), y=float(part[4]),
                                             z=float(part[5]), w=float(part[6])),
            )
            self.sdk.execute(f"{side.capitalize()}ArmController", "SetEndPose", native)
        self._sent = pose.copy()
        self._last_pose_write_t = time.monotonic()
        self._last_pose_write_ms = (self._last_pose_write_t - write_start) * 1e3
        if grip is not None and (self._grip_sent is None or np.any(np.abs(grip - self._grip_sent) > 1e-4)):
            ros_lo, ros_hi = self.spec.gripper_range
            sdk_lo, sdk_hi = self.sdk_gripper_range
            unit = (grip - ros_lo) / (ros_hi - ros_lo)
            for i, side in enumerate(SIDES):
                raw = sdk_lo + float(unit[i]) * (sdk_hi - sdk_lo)
                self.sdk.execute(f"{side.capitalize()}GripperController", "SetPosition",
                                 self.sdk.message("xr.sdk.GripperPosition", position=raw))
            self._grip_sent = grip.copy()

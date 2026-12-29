# SPDX-License-Identifier: MIT
"""``quanta_x1_pro``: both arms of a Quanta X1 Pro as one 12-joint robot with two gripper channels.

Joint order is the left arm's ``left_arm_joint1..6`` then the right arm's
``right_arm_joint1..6`` (radians); the gripper is ``[left, right]`` in the
vendor's raw unit (``gripper_range``, 0 closed to 1.526 rad open by default).
Lift, head and the wheeled base are never commanded.

Safety model, as on the robot's Dream integration:

- ``motion_enabled: false`` (the default) is read-only: connecting reads
  feedback only, changes no SDK mode and every command or home raises. Set it
  true only after the TCP, gripper range and home pose were checked on the
  robot; the robot file's ``safety.start_mode: dry_run`` still applies on top.
- With motion, connecting takes SDK client ownership (heartbeat, work mode 3,
  joint-position control mode 1). ``command`` sets a target that a writer
  thread interpolates toward at ``command_hz`` (the control loop runs at the
  model's 20 Hz); a writer fault is raised on the next command.
- With ``dream_api_compat: true``, grippers follow Dream's binary
  hysteresis, 0.05 normalized opening per policy row, then writer
  interpolation. The first row passes through. Holds re-command the last
  written targets without reading feedback again.
- ``home`` is the manufacturer's paired-arm homing (controller mode 9: both
  arms and grippers to the factory zero, then 2 s settle and SDK joint mode
  restored), or with ``native_home: false`` a 5 s interpolated move to
  ``home_joints``.
- ``close`` with ``keep_enabled_on_exit: true`` (the default) hands the SDK
  heartbeat to a detached keeper so the arms stay enabled and hold where
  they are; there is no verified per-arm torque-off. ``robotctl`` does not
  home on exit: run ``robotctl home`` when the episode ends.
- Every read rejects names that differ from the model, non-finite values,
  joints outside ``joint_limits`` (+0.02 rad), a gripper outside its range
  and feedback older than ``max_feedback_age_s``.
"""

from __future__ import annotations

import json
import logging
import math
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from vla_maas_robot.driver import Command, RobotDriver, RobotSpec, RobotState
from vla_maas_robot.drivers.quanta.dream_motion import DreamTCPSpeedLimit
from vla_maas_robot.drivers.quanta.feedback import Feedback, docker_python
from vla_maas_robot.drivers.quanta.sdk import SDK, Session

log = logging.getLogger(__name__)

SIDES = ("left", "right")
# hardware.json of the robot's Dream integration (URDF limits of ex001_6dof_arm), per arm
ARM_LIMITS = [[-2.792, 2.792], [0.0, 3.44], [-2.7925, 0.0], [-1.57, 1.57], [-1.4, 1.4], [-1.745, 1.745]]
GRIPPER_RANGE = (0.0, 1.526)  # rad, closed -> open (URDF range, not a measured stroke)
HOME_WORKER = Path(__file__).with_name("ros_home.py")
LIMIT_MARGIN = 0.02


class BinaryGripper:
    """Policy gripper hysteresis on ``[0, 1]`` (0 closed): close at once, open only on sustained evidence."""

    def __init__(self, close_threshold=0.35, open_threshold=0.8, open_debounce_s=0.5, max_gap_s=0.2) -> None:
        values = (close_threshold, open_threshold, open_debounce_s, max_gap_s)
        if not all(math.isfinite(v) for v in values) or not 0 <= close_threshold < open_threshold <= 1:
            raise ValueError(f"gripper_binary thresholds must satisfy 0 <= close < open <= 1, got {values}")
        if open_debounce_s <= 0 or max_gap_s <= 0:
            raise ValueError("gripper_binary open_debounce_s and max_gap_s must be positive")
        self.close_at, self.open_at, self.debounce, self.max_gap = close_threshold, open_threshold, open_debounce_s, max_gap_s
        self.reset()

    def reset(self) -> None:
        self.target: float | None = None
        self.pending: float | None = None
        self.last: float | None = None

    def update(self, requested: float, measured: float, now: float) -> float:
        if self.target is None:
            self.target = 1.0 if measured >= 0.5 else 0.0
        if self.last is None or now - self.last > self.max_gap:
            self.pending = None  # a gap in the stream is no evidence to release
        self.last = now
        if requested <= self.close_at:
            self.target, self.pending = 0.0, None
        elif self.target == 0.0 and requested >= self.open_at:
            self.pending = now if self.pending is None else self.pending
            if now - self.pending >= self.debounce:
                self.target, self.pending = 1.0, None
        else:
            self.pending = None
        return self.target


class QuantaX1ProDriver(RobotDriver):
    def __init__(
        self,
        sdk_address: str = "127.0.0.1:50051",
        descriptor: str | None = None,
        container: str = "ex001-robot_client-1",
        ros_setup: str = "/opt/xr/bot/setup.bash",
        embodiment: str = "quanta_x1_pro",
        motion_enabled: bool = False,
        joint_limits: list[list[float]] | None = None,
        max_joint_vel: float = 1.0,
        gripper_range: tuple[float, float] | list[float] = GRIPPER_RANGE,
        gripper_binary: dict | bool | None = None,
        dream_api_compat: bool = False,
        max_ee_speed_m_s: float | None = None,
        dream_tcp: tuple[float, float, float] = (0.215, 0.0, -0.01),
        max_gripper_step: float = 0.05,  # normalized 0..1 per policy row, as Dream's control loop
        native_home: bool = True,
        home_joints: list[float] | None = None,
        home_duration_s: float = 5.0,
        keep_enabled_on_exit: bool = True,
        command_hz: float = 200.0,
        interp_max_s: float = 0.1,
        max_feedback_age_s: float = 0.3,
        state_dir: str = "~/.cache/vla-maas/quanta",
        heartbeat_state_file: str | None = None,
    ) -> None:
        limits = np.asarray(joint_limits if joint_limits is not None else ARM_LIMITS * 2, dtype=np.float64)
        if limits.shape != (12, 2) or np.any(limits[:, 0] >= limits[:, 1]):
            raise ValueError(f"joint_limits must be twelve [lo, hi] pairs (left 6, right 6), got {limits.tolist()}")
        lo, hi = (float(v) for v in gripper_range)
        if lo == hi:
            raise ValueError("gripper_range must be two different numbers")
        home = np.asarray(home_joints if home_joints is not None else np.zeros(12), dtype=np.float64)
        if home.shape != (12,):
            raise ValueError(f"home_joints must be 12 values (left 6, right 6), got {home.shape}")
        if native_home and np.any(home != 0):
            raise ValueError("native_home goes to the manufacturer zero; set home_joints to zeros or native_home: false")
        if command_hz <= 0 or interp_max_s <= 0:
            raise ValueError("command_hz and interp_max_s must be positive")
        self.spec = RobotSpec(
            embodiment=embodiment,
            dof=12,
            joint_limits=limits,
            max_joint_vel=np.full(12, float(max_joint_vel)),
            modes=("joint_pos",),
            has_eef_pose=False,
            gripper_range=(lo, hi),
            native_hz=float(command_hz),
            gripper_channels=2,
            ik_profile="quanta_x1_pro",
        )
        self.sdk_address, self.descriptor = sdk_address, descriptor
        self.container, self.ros_setup = container, ros_setup
        self.motion_enabled = bool(motion_enabled)
        if gripper_binary is True:
            gripper_binary = {}
        self.binary = [BinaryGripper(**gripper_binary) for _ in SIDES] if isinstance(gripper_binary, dict) else None
        self.max_gripper_step = float(max_gripper_step)
        self.dream_api_compat = bool(dream_api_compat)
        # The TCP cap is the arm's own URDF kinematics, so it fits every model on this
        # robot (Dream and Wall-x alike); dream_api_compat only gates Dream's execution profile.
        self.joint_target_limiter = DreamTCPSpeedLimit(max_ee_speed_m_s, dream_tcp) if max_ee_speed_m_s is not None else None
        self.native_home = bool(native_home)
        self.home_joints = home
        self.home_duration_s = float(home_duration_s)
        self.keep_enabled_on_exit = bool(keep_enabled_on_exit)
        self.command_period = 1.0 / float(command_hz)
        self.interp_max_s = float(interp_max_s)
        self.max_feedback_age_s = float(max_feedback_age_s)
        self.state_dir = Path(state_dir).expanduser()
        # Sequential pose/joint processes may reuse one existing SDK lease.
        # Separate feedback/log directories remain independent.
        self.heartbeat_state_file = (
            Path(heartbeat_state_file).expanduser() if heartbeat_state_file is not None else None
        )
        self.feedback: Feedback | None = None
        self.sdk: SDK | None = None
        self.session: Session | None = None
        self._names = {side: [f"{side}_arm_joint{i}" for i in range(1, 7)] for side in SIDES}
        self._lock = threading.Condition()
        self._plan: tuple[np.ndarray, np.ndarray, float, float] | None = None  # from, to, t0, duration
        self._grip_target: np.ndarray | None = None
        self._grip_start: np.ndarray | None = None
        self._grip_commanded: np.ndarray | None = None  # previous policy-row target, before writer interpolation
        self._sent: np.ndarray | None = None  # last joint target written
        self._grip_sent: np.ndarray | None = None
        self._last_command_t: float | None = None
        self._writer: threading.Thread | None = None
        self._stop = threading.Event()
        self._fault: BaseException | None = None

    # -- lifecycle ------------------------------------------------------------------

    def connect(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.feedback = Feedback(
                self.container, self.ros_setup, self.max_feedback_age_s, self.state_dir / "feedback.stderr.log"
            )
            self.feedback.wait_all(wait=8.0, max_age=self.max_feedback_age_s)
            self.read_state()
            if self.motion_enabled:
                self.sdk = SDK(self.sdk_address, self.descriptor)
                self.session = Session(
                    self.sdk_address, self.descriptor,
                    self.heartbeat_state_file or self.state_dir / "exit-heartbeat.json",
                ).open()
                self._start_writer()
                log.info("Quanta X1 Pro: SDK joint control taken (heartbeat %s)", self.session.client_id)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            self._lock.notify_all()
        if self._writer is not None:
            self._writer.join(timeout=2)
            self._writer = None
        try:
            if self.session is not None:
                self.session.close(keep_enabled=self.keep_enabled_on_exit)
                if self.keep_enabled_on_exit:
                    log.info("Quanta X1 Pro: closed; arms kept enabled by the exit heartbeat")
        finally:
            self.session = None
            if self.sdk is not None:
                self.sdk.close()
                self.sdk = None
            if self.feedback is not None:
                self.feedback.close()
                self.feedback = None

    # -- state ----------------------------------------------------------------------

    def _arm(self, side: str) -> tuple[np.ndarray, np.ndarray, float]:
        joints = self.feedback.read(f"/{side}_arm/joint_states")
        grip = self.feedback.read(f"/{side}_gripper/joint_states")
        names = list(joints["names"])
        if len(names) != 6 or set(names) != set(self._names[side]):
            raise ValueError(f"{side} arm joint names {names} do not match the robot model")
        order = [names.index(n) for n in self._names[side]]
        q = np.asarray(joints["positions"], dtype=np.float64)[order]
        dq = np.asarray(joints["velocities"], dtype=np.float64)[order]
        if not (np.isfinite(q).all() and np.isfinite(dq).all()):
            raise ValueError(f"non-finite {side} arm feedback")
        if list(grip["names"]) != [f"{side}_arm_gripper"]:
            raise ValueError(f"unexpected {side} gripper joint {grip['names']}")
        g = float(grip["positions"][0])
        lo, hi = sorted(self.spec.gripper_range)
        if not (math.isfinite(g) and lo - LIMIT_MARGIN <= g <= hi + LIMIT_MARGIN):
            raise ValueError(f"{side} gripper feedback {g} outside {self.spec.gripper_range}")
        return q, dq, g

    def read_state(self) -> RobotState:
        if self.feedback is None:
            raise RuntimeError("QuantaX1ProDriver is not connected")
        now = time.monotonic()
        parts = [self._arm(side) for side in SIDES]
        q = np.concatenate([p[0] for p in parts])
        lo, hi = self.spec.joint_limits[:, 0], self.spec.joint_limits[:, 1]
        if np.any(q < lo - LIMIT_MARGIN) or np.any(q > hi + LIMIT_MARGIN):
            raise ValueError(f"measured joints outside joint_limits: {np.round(q, 3).tolist()}")
        return RobotState(
            t=now,
            joint_pos=q,
            joint_vel=np.concatenate([p[1] for p in parts]),
            gripper=np.array([p[2] for p in parts]),
        )

    # -- commands -------------------------------------------------------------------

    def _require_motion(self) -> None:
        if not self.motion_enabled:
            raise RuntimeError(
                "Quanta X1 Pro is read-only (motion_enabled: false); enable motion only after the TCP, gripper "
                "range and home pose were checked on the robot"
            )
        if self.session is None:
            raise RuntimeError("QuantaX1ProDriver is not connected")
        self.session.check()
        if self._fault is not None:
            raise RuntimeError(f"Quanta command writer failed: {self._fault}") from self._fault

    def _gripper(self, gripper, measured: np.ndarray | None = None) -> np.ndarray:
        g = np.broadcast_to(np.asarray(gripper, dtype=np.float64), (2,)).copy()
        lo, hi = self.spec.gripper_range
        if not np.isfinite(g).all():
            raise ValueError("non-finite gripper command")
        g = np.clip(g, min(lo, hi), max(lo, hi))
        if not self.dream_api_compat:
            if self.binary is not None:
                now = time.monotonic()
                unit = (g - lo) / (hi - lo)
                seen = (measured - lo) / (hi - lo) if self._grip_sent is None else (self._grip_sent - lo) / (hi - lo)
                unit = np.array([
                    b.update(float(u), float(np.clip(s, 0, 1)), now) for b, u, s in zip(self.binary, unit, seen)
                ])
                g = lo + unit * (hi - lo)
            return g
        # Dream's first row passes through; its startup ramp handles the initial move.
        if self._grip_commanded is not None:
            unit = (g - lo) / (hi - lo)
            previous = (self._grip_commanded - lo) / (hi - lo)
            if self.binary is not None:
                now = time.monotonic()
                unit = np.array([b.update(float(u), float(p), now) for b, u, p in zip(self.binary, unit, previous)])
            unit = previous + np.clip(unit - previous, -self.max_gripper_step, self.max_gripper_step)
            g = lo + unit * (hi - lo)
        self._grip_commanded = g.copy()
        return g

    def command(self, cmd: Command) -> None:
        if cmd.mode != "joint_pos":
            raise ValueError(f"Quanta X1 Pro takes joint_pos commands, got {cmd.mode}")
        self._require_motion()
        q = np.asarray(cmd.target, dtype=np.float64)
        if q.shape != (12,) or not np.isfinite(q).all():
            raise ValueError(f"expected 12 finite joint targets, got {q.shape}")
        lo, hi = self.spec.joint_limits[:, 0], self.spec.joint_limits[:, 1]
        if np.any(q < lo) or np.any(q > hi):
            raise ValueError("joint target outside joint_limits")
        state = self.read_state()
        with self._lock:
            now = time.monotonic()
            start = state.joint_pos if self._sent is None else self._sent
            gap = self.interp_max_s if self._last_command_t is None else now - self._last_command_t
            self._plan = (start.copy(), q.copy(), now, float(np.clip(gap, self.command_period, self.interp_max_s)))
            if cmd.gripper is not None:
                self._grip_target = self._gripper(cmd.gripper, state.gripper)
            if self.dream_api_compat and self._grip_target is not None:
                self._grip_start = self._grip_target.copy() if self._grip_sent is None else self._grip_sent.copy()
            self._last_command_t = now
            self._lock.notify_all()

    def hold(self) -> None:
        if not self.motion_enabled or self.session is None or self._sent is None:
            return  # nothing commanded yet (read-only, or dry_run): the arms keep their own target
        q = self._sent.copy() if self.dream_api_compat else self.read_state().joint_pos
        with self._lock:
            # Dream's writer holds the last written targets without reading faulty feedback again.
            self._plan = (q.copy(), q.copy(), time.monotonic(), self.command_period)
            if self.dream_api_compat and self._grip_sent is not None:
                self._grip_start = self._grip_sent.copy()
                self._grip_target = self._grip_sent.copy()
                self._grip_commanded = self._grip_sent.copy()
            self._last_command_t = None
            self._lock.notify_all()

    def _start_writer(self) -> None:
        self._stop.clear()
        self._writer = threading.Thread(target=self._write_loop, name="quanta-command-writer", daemon=True)
        self._writer.start()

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
                lead = self.command_period if self.dream_api_compat else 0.0
                alpha = min(1.0, (time.monotonic() - t0 + lead) / duration)
                target = start + alpha * (goal - start)
                grip = grip_goal
                if self.dream_api_compat and grip_goal is not None:
                    grip = grip_start + alpha * (grip_goal - grip_start)
                tick = time.monotonic()
                self._write(target, grip)
                if alpha >= 1.0:
                    with self._lock:
                        if self._plan is not None and self._plan[2] == t0:
                            self._plan = None  # reached; wait for the next command
                self._stop.wait(max(0.0, self.command_period - (time.monotonic() - tick)))
        except BaseException as exc:  # noqa: BLE001 - raised by the next command()
            self._fault = exc
            log.exception("Quanta command writer stopped; the arms keep their last target")

    def _write(self, q: np.ndarray, grip: np.ndarray | None) -> None:
        self.session.check()
        for i, side in enumerate(SIDES):
            self.sdk.execute(
                f"{side.capitalize()}ArmController", "SetJointPositions",
                self.sdk.message("xr.sdk.JointPositions", positions=q[6 * i : 6 * i + 6].tolist()),
            )
        self._sent = q.copy()
        if grip is not None and (self._grip_sent is None or np.any(np.abs(grip - self._grip_sent) > 1e-4)):
            for i, side in enumerate(SIDES):
                self.sdk.execute(
                    f"{side.capitalize()}GripperController", "SetPosition",
                    self.sdk.message("xr.sdk.GripperPosition", position=float(grip[i])),
                )
            self._grip_sent = grip.copy()

    # -- home -----------------------------------------------------------------------

    def home(self) -> None:
        self._require_motion()
        if not self.native_home:
            self._interpolated_home()
            return
        log.info("home: manufacturer mode 9 (arms and grippers only), 2 s settle, SDK joint mode restored")
        with self._lock:
            self._plan = None  # the writer must not fight the vendor planner
        command = docker_python(self.container, self.ros_setup, HOME_WORKER.read_text(), "--execute")
        result = subprocess.run(command, capture_output=True, text=True, timeout=100, start_new_session=True)
        reports = [line for line in result.stdout.splitlines() if line.startswith("{")]
        report = json.loads(reports[-1]) if reports else {"error": result.stderr[-1500:] or "no home report"}
        if result.returncode or "error" in report:
            raise RuntimeError(f"Quanta mode-9 home failed (no fallback, no retry): {report.get('error')}")
        # The helper and this process are separate ROS subscribers: wait for our own post-home samples.
        self.feedback.wait_all(wait=3.0, after=time.time(), max_age=0.1)
        state = self.read_state()
        with self._lock:
            self._sent = state.joint_pos.copy()
            self._grip_sent = np.asarray(state.gripper, dtype=np.float64).copy()
            self._grip_commanded = None
            self._last_command_t = None
        for b in self.binary or []:
            b.reset()
        log.info("home: mode 9 done; SDK joint control restored, motors enabled")

    def _interpolated_home(self) -> None:
        state = self.read_state()
        start, goal = state.joint_pos, self.home_joints
        with self._lock:
            self._plan = (start.copy(), goal.copy(), time.monotonic(), self.home_duration_s)
            self._grip_target = np.full(2, max(self.spec.gripper_range))
            self._grip_start = np.asarray(state.gripper).copy() if self._grip_sent is None else self._grip_sent.copy()
            self._grip_commanded = None
            self._lock.notify_all()
        deadline = time.monotonic() + self.home_duration_s + 5.0
        while time.monotonic() < deadline:
            if self._fault is not None:
                raise RuntimeError(f"Quanta home failed: {self._fault}")
            state = self.read_state()
            if (
                np.max(np.abs(state.joint_pos - goal)) < 0.02
                and (not self.dream_api_compat or np.allclose(state.gripper, max(self.spec.gripper_range), atol=1e-3))
            ):
                return
            time.sleep(0.05)
        raise RuntimeError("Quanta X1 Pro did not reach home_joints")

# SPDX-License-Identifier: MIT
"""``quanta_x1_pro_mock``: the real Quanta X1 Pro driver against a simulated robot.

Everything but the hardware boundary is the production driver's own code: the
spec (12 joints, two gripper channels), the command interpolation writer, the
binary-gripper hysteresis, the interpolated home and every read check run
unchanged. Only the two vendor processes are replaced, in-process:

- :class:`SimulatedFeedback` publishes the four joint-state topics a 50 Hz,
  with joints and grippers that track the last SDK write at bounded speed
  (:class:`Plant`), where the real driver subscribes through its docker ROS
  worker;
- :class:`MockSDK` applies the four write RPCs to that plant, where the real
  driver talks gRPC to the vendor SDK; :class:`MockSession` holds client
  ownership forever (no heartbeat to lose, no exit keeper).

So a gateway sees simulation=true and the same observations and command flow as with the
robot, and the robot file is the ``quanta_x1_pro`` one with ``kind`` switched
(the hardware keys are accepted and ignored). No robot, no docker, no
``[quanta]`` extras; ``motion_enabled`` still gates commands and
``safety.start_mode`` still gates the episode.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

from vla_maas_robot.drivers.quanta.driver import GRIPPER_RANGE, SIDES, QuantaX1ProDriver
from vla_maas_robot.drivers.quanta.feedback import TOPICS

log = logging.getLogger(__name__)

# Where the simulated arms start: a slight, mirrored, in-limits offset from the factory zero.
DEFAULT_START = np.array([0.1, 0.2, -0.3, 0.0, 0.1, 0.0, -0.1, 0.2, -0.3, 0.0, -0.1, 0.0])


class Plant:
    """Both arms and grippers of a simulated X1 Pro, tracking the last SDK write."""

    def __init__(self, joints: np.ndarray, gripper: np.ndarray, max_joint_vel: np.ndarray, gripper_vel: float = 6.0) -> None:
        self.q = np.asarray(joints, dtype=np.float64).copy()
        self.dq = np.zeros_like(self.q)
        self.target = self.q.copy()
        self.grip = np.asarray(gripper, dtype=np.float64).copy()
        self.grip_target = self.grip.copy()
        self.max_joint_vel = np.broadcast_to(np.asarray(max_joint_vel, dtype=np.float64), self.q.shape).copy()
        self.gripper_vel = float(gripper_vel)
        self._lock = threading.Lock()

    def set_arm(self, side: str, positions) -> None:
        i = 6 * SIDES.index(side)
        with self._lock:
            self.target[i : i + 6] = np.asarray(positions, dtype=np.float64)

    def set_gripper(self, side: str, position: float) -> None:
        with self._lock:
            self.grip_target[SIDES.index(side)] = float(position)

    def advance(self, dt: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Move toward the targets for ``dt`` s; returns (joints, velocities, grippers)."""
        with self._lock:
            step = self.max_joint_vel * dt
            q = self.q + np.clip(self.target - self.q, -step, step)
            self.dq = (q - self.q) / dt if dt > 0 else np.zeros_like(q)
            self.q, self.grip = q, self.grip + np.clip(self.grip_target - self.grip, -self.gripper_vel * dt, self.gripper_vel * dt)
            return self.q.copy(), self.dq.copy(), self.grip.copy()


class SimulatedFeedback:
    """The :class:`~vla_maas_robot.drivers.quanta.feedback.Feedback` interface over a plant.

    One sample per topic per tick, stamps as fresh as the real worker's, names
    in reverse order (as the driver's reorder-by-name check expects to see).
    """

    def __init__(self, plant: Plant, max_age_s: float = 0.3, hz: float = 50.0) -> None:
        if not 0.05 <= max_age_s <= 0.3:
            raise ValueError(f"max_feedback_age_s must be within [0.05, 0.3] s, got {max_age_s}")
        self.max_age_s = max_age_s
        self.condition = threading.Condition()
        self.samples: dict[str, tuple[dict, float]] = {}
        self._plant, self._period = plant, 1.0 / float(hz)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._publish, name="quanta-mock-feedback", daemon=True)
        self._thread.start()

    def _publish(self) -> None:
        names = {side: [f"{side}_arm_joint{i}" for i in range(1, 7)][::-1] for side in SIDES}
        last = time.monotonic()
        while not self._stop.is_set():
            tick = time.monotonic()
            dt, last = tick - last, tick
            q, dq, grip = self._plant.advance(dt)
            stamp, received = time.time(), time.monotonic()
            with self.condition:
                for i, side in enumerate(SIDES):
                    self.samples[f"/{side}_arm/joint_states"] = (
                        {
                            "topic": f"/{side}_arm/joint_states", "stamp": stamp, "names": names[side],
                            "positions": q[6 * i : 6 * i + 6][::-1].tolist(),
                            "velocities": dq[6 * i : 6 * i + 6][::-1].tolist(), "efforts": [0.0] * 6,
                        },
                        received,
                    )
                    self.samples[f"/{side}_gripper/joint_states"] = (
                        {
                            "topic": f"/{side}_gripper/joint_states", "stamp": stamp,
                            "names": [f"{side}_arm_gripper"], "positions": [float(grip[i])],
                            "velocities": [0.0], "efforts": [0.0],
                        },
                        received,
                    )
                self.condition.notify_all()
            self._stop.wait(max(0.0, self._period - (time.monotonic() - tick)))

    def _fresh(self, sample: tuple[dict, float], max_age: float, after: float = 0.0) -> bool:
        state, received = sample
        source_age = time.time() - float(state["stamp"])
        return state["stamp"] >= after and -0.1 <= source_age < max_age and 0 <= time.monotonic() - received < max_age

    def read(self, topic: str, wait: float = 0.1) -> dict:
        """The newest sample of ``topic``, waiting up to ``wait`` s for a fresh one; raises when there is none."""
        deadline = time.monotonic() + max(0.0, wait)
        with self.condition:
            while True:
                sample = self.samples.get(topic)
                if sample is not None and self._fresh(sample, self.max_age_s):
                    return sample[0]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if sample is None:
                        raise RuntimeError(f"no feedback from {topic}")
                    raise RuntimeError(f"stale feedback from {topic}: {time.time() - sample[0]['stamp']:.3f} s old")
                self.condition.wait(remaining)

    def wait_all(self, topics=TOPICS, wait: float = 3.0, after: float = 0.0, max_age: float = 0.1) -> dict[str, dict]:
        """A coherent fresh snapshot of every topic, each stamped at or after ``after`` (a handoff point)."""
        deadline = time.monotonic() + wait
        with self.condition:
            while True:
                ready = {t: s[0] for t in topics if (s := self.samples.get(t)) and self._fresh(s, max_age, after)}
                if len(ready) == len(topics):
                    return ready
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(f"no fresh feedback within {wait} s from {sorted(set(topics) - set(ready))}")
                self.condition.wait(remaining)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)


class MockSDK:
    """The SDK's four write RPCs applied to the plant; every call is recorded in ``calls``."""

    ARMS = {f"{side.capitalize()}ArmController": side for side in SIDES}
    GRIPPERS = {f"{side.capitalize()}GripperController": side for side in SIDES}

    def __init__(self, plant: Plant) -> None:
        self.plant = plant
        self.calls: list[tuple[str, str, dict]] = []

    def message(self, name: str, **fields):
        return {"name": name, **fields}

    def execute(self, service: str, method: str, request, timeout: float = 0.5) -> None:
        self.calls.append((service, method, dict(request)))
        if method == "SetJointPositions" and service in self.ARMS:
            self.plant.set_arm(self.ARMS[service], request["positions"])
        elif method == "SetPosition" and service in self.GRIPPERS:
            self.plant.set_gripper(self.GRIPPERS[service], request["position"])
        else:
            raise RuntimeError(f"the mock SDK does not implement {service}.{method}")

    def close(self) -> None:
        pass


class MockSession:
    """SDK client ownership, granted forever: no heartbeat to lose, no exit keeper to hand it to."""

    def __init__(self) -> None:
        self.client_id = "quanta-x1pro-mock"
        self.closed_with: bool | None = None

    def open(self) -> MockSession:
        return self

    def check(self) -> None:
        pass

    def close(self, keep_enabled: bool = False) -> None:
        self.closed_with = keep_enabled


class QuantaX1ProMockDriver(QuantaX1ProDriver):
    """The Quanta X1 Pro driver with the robot simulated in-process; see the module docstring."""

    def __init__(
        self,
        embodiment: str = "quanta_x1_pro",
        motion_enabled: bool = False,
        joint_limits: list[list[float]] | None = None,
        max_joint_vel: float = 1.0,
        gripper_range: tuple[float, float] | list[float] = GRIPPER_RANGE,
        gripper_binary: dict | bool | None = None,
        dream_api_compat: bool = False,
        max_ee_speed_m_s: float | None = None,
        dream_tcp: tuple[float, float, float] = (0.215, 0.0, -0.01),
        max_gripper_step: float = 0.05,
        home_joints: list[float] | None = None,
        home_duration_s: float = 5.0,
        command_hz: float = 200.0,
        interp_max_s: float = 0.1,
        max_feedback_age_s: float = 0.3,
        start_joints: list[float] | None = None,
        feedback_hz: float = 50.0,
        gripper_vel: float = 6.0,
        state_dir: str = "~/.cache/vla-maas/quanta-mock",
        native_home: bool = False,
        # Accepted (and ignored) so a quanta_x1_pro file works with only kind switched:
        sdk_address: str | None = None,
        descriptor: str | None = None,
        container: str | None = None,
        ros_setup: str | None = None,
        keep_enabled_on_exit: bool = True,
    ) -> None:
        if native_home:
            raise ValueError("the mock has no vendor container for the manufacturer mode-9 home; keep native_home: false")
        super().__init__(
            embodiment=embodiment,
            motion_enabled=motion_enabled,
            joint_limits=joint_limits,
            max_joint_vel=max_joint_vel,
            gripper_range=gripper_range,
            gripper_binary=gripper_binary,
            dream_api_compat=dream_api_compat,
            max_ee_speed_m_s=max_ee_speed_m_s,
            dream_tcp=dream_tcp,
            max_gripper_step=max_gripper_step,
            native_home=False,
            home_joints=home_joints,
            home_duration_s=home_duration_s,
            command_hz=command_hz,
            interp_max_s=interp_max_s,
            max_feedback_age_s=max_feedback_age_s,
            state_dir=state_dir,
        )
        self.spec.simulation = True
        start = DEFAULT_START if start_joints is None else np.asarray(start_joints, dtype=np.float64)
        if start.shape != (12,) or not np.isfinite(start).all():
            raise ValueError(f"start_joints must be 12 finite values (left 6, right 6), got {start.tolist()}")
        lo, hi = self.spec.joint_limits[:, 0], self.spec.joint_limits[:, 1]
        if np.any(start < lo) or np.any(start > hi):
            raise ValueError(f"start_joints outside joint_limits: {start.tolist()}")
        self.start_joints = start
        self.feedback_hz, self.gripper_vel = float(feedback_hz), float(gripper_vel)
        self.plant: Plant | None = None

    def connect(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            mid = sum(sorted(self.spec.gripper_range)) / 2.0
            self.plant = Plant(self.start_joints, np.full(2, mid), self.spec.max_joint_vel, self.gripper_vel)
            self.feedback = SimulatedFeedback(self.plant, self.max_feedback_age_s, self.feedback_hz)
            self.feedback.wait_all(wait=8.0, max_age=self.max_feedback_age_s)
            self.read_state()
            if self.motion_enabled:
                self.sdk = MockSDK(self.plant)
                self.session = MockSession().open()
                self._start_writer()
                log.info("Quanta X1 Pro mock: simulated SDK joint control taken (client %s)", self.session.client_id)
        except BaseException:
            self.close()
            raise

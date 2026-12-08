# SPDX-License-Identifier: MIT
"""Joint feedback from the vendor's ROS 2 stack, through one subscriber inside its container.

SDK 1.0.2's generic ``SubscribeTopic`` crashes under continuous feedback, so
``ros_feedback.py`` runs inside the vendor container (``docker exec -i``),
subscribes to ``/<side>_arm/joint_states`` and ``/<side>_gripper/joint_states``
and prints one JSON line per sample (throttled to 50 Hz per topic). Every read
checks both the sample's ROS stamp and its local receipt time against
``max_age_s``, so a cached sample is never relabelled fresh. Closing stdin ends
the worker inside the container.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

WORKER = Path(__file__).with_name("ros_feedback.py")
TOPICS = tuple(f"/{side}_{part}/joint_states" for side in ("left", "right") for part in ("arm", "gripper"))


def docker_python(container: str, ros_setup: str, script: str, *args: str) -> list[str]:
    """``docker exec`` running ``script`` (source text) with the container's ROS environment sourced."""
    return [
        "docker", "exec", "-i", container, "bash", "-c",
        f'source {ros_setup}; exec python3 -u -c "$1" "${{@:2}}"', "bash", script, *args,
    ]


class Feedback:
    def __init__(
        self,
        container: str = "ex001-robot_client-1",
        ros_setup: str = "/opt/xr/bot/setup.bash",
        max_age_s: float = 0.3,
        log_path: Path | None = None,
        command: list[str] | None = None,
    ) -> None:
        if not 0.05 <= max_age_s <= 0.3:
            raise ValueError(f"max_feedback_age_s must be within [0.05, 0.3] s, got {max_age_s}")
        self.max_age_s = max_age_s
        self.condition = threading.Condition()
        self.samples: dict[str, tuple[dict, float]] = {}
        self.error: BaseException | None = None
        self.closed = False
        self._log = log_path.open("a") if log_path else subprocess.DEVNULL
        self.process = subprocess.Popen(
            command or docker_python(container, ros_setup, WORKER.read_text()),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log, text=True,
            # Ctrl+C stops the policy, not the feedback: homing on the way out still needs it.
            start_new_session=True,
        )
        self._thread = threading.Thread(target=self._receive, name="quanta-ros-feedback", daemon=True)
        self._thread.start()

    def _receive(self) -> None:
        try:
            for line in self.process.stdout:
                if not line.startswith("{"):
                    continue
                sample = json.loads(line)
                with self.condition:
                    self.samples[sample["topic"]] = (sample, time.monotonic())
                    self.condition.notify_all()
        except Exception as exc:  # noqa: BLE001 - surfaced by read()
            self.error = exc
        finally:
            if not self.closed and self.error is None:
                self.error = RuntimeError("the ROS feedback worker exited")
            with self.condition:
                self.condition.notify_all()

    def _fresh(self, sample: tuple[dict, float], max_age: float, after: float = 0.0) -> bool:
        state, received = sample
        source_age = time.time() - float(state["stamp"])
        return state["stamp"] >= after and -0.1 <= source_age < max_age and 0 <= time.monotonic() - received < max_age

    def read(self, topic: str, wait: float = 0.1) -> dict:
        """The newest sample of ``topic``, waiting up to ``wait`` s for a fresh one; raises when there is none."""
        deadline = time.monotonic() + max(0.0, wait)
        with self.condition:
            while True:
                if self.error is not None:
                    raise RuntimeError(f"Quanta ROS feedback failed: {self.error}")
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
                if self.error is not None:
                    raise RuntimeError(f"Quanta ROS feedback failed: {self.error}")
                ready = {t: s[0] for t in topics if (s := self.samples.get(t)) and self._fresh(s, max_age, after)}
                if len(ready) == len(topics):
                    return ready
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(f"no fresh feedback within {wait} s from {sorted(set(topics) - set(ready))}")
                self.condition.wait(remaining)

    def close(self) -> None:
        self.closed = True
        try:
            self.process.stdin.close()  # EOF ends the worker inside the container too
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=3)
        finally:
            self._thread.join(timeout=2)
            if self.process.stdout:
                self.process.stdout.close()
            if self._log is not subprocess.DEVNULL:
                self._log.close()

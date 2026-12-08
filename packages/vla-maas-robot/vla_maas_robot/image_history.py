# SPDX-License-Identifier: MIT
"""Episode-local camera windows sampled while policy requests are in flight."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

import numpy as np

from vla_maas_robot.cameras import Camera


class ImageHistory:
    def __init__(
        self,
        cameras: dict[str, Camera],
        requirements: dict[str, dict[str, float | int]],
        encode: Callable[[str, np.ndarray], dict | np.ndarray],
    ) -> None:
        self.cameras = cameras
        self.requirements = requirements
        self.encode = encode
        self._rings: dict[str, deque[dict]] = {
            role: deque(maxlen=spec["frames"]) for role, spec in requirements.items()
        }
        self._due: dict[str, float] = {role: 0.0 for role in requirements}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._error: Exception | None = None
        self._started = 0.0

    def sample(self, now: float) -> None:
        for role, spec in self.requirements.items():
            if now < self._due[role]:
                continue
            t, image = self.cameras[role].read()
            ring = self._rings[role]
            if ring and t <= ring[-1]["t"]:
                continue
            encoded = self.encode(role, image)
            with self._lock:
                ring.append({"t": t, "image": encoded})
            period = 1.0 / spec["fps"]
            self._due[role] = max(self._due[role] + period, now + period / 2)

    def start(self) -> None:
        if not self.requirements:
            return
        self._started = time.monotonic()
        self.sample(self._started)
        self._thread = threading.Thread(target=self._run, daemon=True, name="image-history")
        self._thread.start()

    def _run(self) -> None:
        period = 1.0 / max(spec["fps"] for spec in self.requirements.values())
        deadline = self._started + period
        try:
            while not self._stop.wait(max(0.0, deadline - time.monotonic())):
                self.sample(time.monotonic())
                deadline = max(deadline + period, time.monotonic() + period / 2)
        except Exception as exc:
            self._error = exc

    def snapshot(self) -> dict[str, list[dict]]:
        if self._error is not None:
            raise self._error
        with self._lock:
            return {role: list(ring) for role, ring in self._rings.items()}

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

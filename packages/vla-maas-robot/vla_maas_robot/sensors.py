# SPDX-License-Identifier: MIT
"""Sensors other than cameras: force/torque, tactile, IMU, joint torque, ...

A sensor returns named float arrays. Like a camera it is polled on its own
thread, so a read never blocks the control loop and always returns the
latest sample. A robot has any number of sensors, each under a name you pick
(``wrist_ft``, ``left_tactile``, ...), configured in the robot file::

    sensors:
      wrist_ft:
        kind: my_pkg.ft:WristFT      # or a registered / entry-point kind
        port: /dev/ttyUSB0

The control loop reads every sensor each time it builds an observation; the
adapter sends them under ``obs["sensors"][<name>][<channel>]``.
They are declared in the handshake (``robot_hello.sensors``) and sent for the
channels the model's card asks for (``requires.sensors``); see the protocol
spec.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import numpy as np

Reading = dict[str, np.ndarray]


class Sensor:
    """Subclass and implement ``sample``; optionally ``open`` / ``release``.

    ``channels`` names what ``sample`` returns, with each array's shape, e.g.
    ``{"force": (3,), "torque": (3,)}``. ``rate_hz`` is how often the thread
    polls ``sample`` when it does not block by itself (0 = as fast as it returns).
    """

    channels: dict[str, tuple[int, ...]] = {}
    rate_hz: float = 0.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sample: tuple[float, Reading] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.error: BaseException | None = None

    def open(self) -> None:
        pass

    def sample(self) -> Reading:
        raise NotImplementedError

    def release(self) -> None:
        pass

    def start(self, timeout_s: float = 5.0) -> None:
        self.open()
        self._thread = threading.Thread(target=self._run, daemon=True, name=type(self).__name__)
        self._thread.start()
        deadline = time.monotonic() + timeout_s
        while self._sample is None and time.monotonic() < deadline:
            if self.error is not None:
                raise self.error
            time.sleep(0.005)
        if self._sample is None:
            raise TimeoutError(f"{type(self).__name__}: no sample within {timeout_s}s")

    def _run(self) -> None:
        period = 1.0 / self.rate_hz if self.rate_hz > 0 else 0.0
        try:
            while not self._stop.is_set():
                start = time.monotonic()
                values = {k: np.asarray(v, dtype=np.float32) for k, v in self.sample().items()}
                with self._lock:
                    self._sample = (time.monotonic(), values)
                if period:
                    time.sleep(max(0.0, period - (time.monotonic() - start)))
        except BaseException as exc:  # surfaced on the next read
            self.error = exc

    def read(self) -> tuple[float, Reading]:
        if self.error is not None:
            raise RuntimeError(f"{type(self).__name__} failed") from self.error
        with self._lock:
            if self._sample is None:
                raise RuntimeError(f"{type(self).__name__} not started")
            return self._sample

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.release()


class MockSensor(Sensor):
    """Slowly varying synthetic channels, e.g. ``channels: {force: [3], torque: [3]}``."""

    def __init__(self, channels: dict[str, list[int]] | None = None, rate_hz: float = 100.0, seed: int = 0) -> None:
        super().__init__()
        self.channels = {k: tuple(v) for k, v in (channels or {"value": [1]}).items()}
        self.rate_hz = float(rate_hz)
        self._rng = np.random.default_rng(seed)

    def sample(self) -> Reading:
        t = time.monotonic()
        return {k: np.sin(t + self._rng.random(shape)).astype(np.float32) for k, shape in self.channels.items()}


class FunctionSensor(Sensor):
    """A sensor from one callable returning ``{channel: array}``."""

    def __init__(
        self,
        sample: Callable[[], Reading],
        channels: dict[str, tuple[int, ...]] | None = None,
        rate_hz: float = 0.0,
        open: Callable[[], None] | None = None,  # noqa: A002 - mirrors Sensor.open
        release: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._fn, self._open, self._release = sample, open, release
        self.channels = {k: tuple(v) for k, v in (channels or {}).items()}
        self.rate_hz = float(rate_hz)

    def open(self) -> None:
        if self._open:
            self._open()

    def sample(self) -> Reading:
        return self._fn()

    def release(self) -> None:
        if self._release:
            self._release()


def layout(sensors: dict[str, Sensor]) -> dict[str, dict[str, list[int]]]:
    """``name -> channel -> shape`` for ``robot_hello.sensors``, from the latest reading of each
    started sensor (which also covers sensors that leave ``channels`` undeclared)."""
    out = {}
    for name, sensor in sensors.items():
        _, values = sensor.read()
        out[name] = {ch: [int(n) for n in np.asarray(v).shape] or [1] for ch, v in values.items()}
    return out


def make_sensor(cfg: dict) -> Sensor:
    """Instantiate ``cfg["kind"]`` (see :mod:`vla_maas_robot.plugins`) with the other keys as arguments."""
    from vla_maas_robot import plugins

    sensor = plugins.build("sensors", cfg)
    if not isinstance(sensor, Sensor):
        raise plugins.PluginError(f"sensor {cfg.get('kind')!r} built a {type(sensor).__name__}, not a Sensor")
    return sensor

# SPDX-License-Identifier: MIT
"""``Robot``: one arm, its cameras and sensors, and a gateway session, from Python.

The same pieces ``robotctl`` uses, for code that embeds the client instead of
running a YAML file::

    from vla_maas_robot import Robot

    robot = Robot(
        "arm-01",
        driver=MyArmDriver(port="/dev/ttyUSB0"),        # any RobotDriver
        cameras={"front": MyCamera(), "wrist": {"kind": "uvc", "device": 0}},
        sensors={"wrist_ft": MyForceTorque()},          # any Sensor, any number
        gateway="wss://pai-router.shlab.org.cn/gateway", model="pi05_myarm", api_key=key,
    )
    with robot:                                        # connect the arm, start cameras and sensors
        print(robot.snapshot())                        # one local reading, no gateway
        print(robot.connect().requires)                # handshake: what the model needs
        print(robot.run_episode("pick up the cube", max_steps=300))   # dry_run unless told otherwise

``Robot.from_config("robots/arm-01.yaml")`` builds the same object from a robot
file. Every value object (``RobotDriver``, ``Camera``, ``Sensor``) may also be
given as a config dict with a ``kind``, resolved through
:mod:`vla_maas_robot.plugins`.
"""

from __future__ import annotations

import threading
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from vla_maas_protocol import ServerHello

from vla_maas_robot.adapter import Calibration, RobotAdapter
from vla_maas_robot.cameras import Camera, make_camera
from vla_maas_robot.client import PolicyClient
from vla_maas_robot.config import GatewayConfig, RobotConfig, load_robot_config
from vla_maas_robot.credentials import resolve_key
from vla_maas_robot.driver import RobotDriver, make_driver
from vla_maas_robot.loop import ControlLoop, EpisodeStats, LoopConfig
from vla_maas_robot.safety import MODES, SafetyConfig, SafetyFilter
from vla_maas_robot.sensors import Sensor, make_sensor
from vla_maas_robot.sensors import layout as sensor_layout


def _build(value: Any, base: type, make) -> Any:
    if isinstance(value, base):
        return value
    if isinstance(value, dict):
        return make(value)
    raise TypeError(f"expected a {base.__name__} or a config dict with 'kind', got {type(value).__name__}")


class Robot:
    def __init__(
        self,
        robot_id: str,
        driver: RobotDriver | dict,
        cameras: dict[str, Camera | dict] | None = None,
        sensors: dict[str, Sensor | dict] | None = None,
        *,
        gateway: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        request_timeout_s: float | None = None,
        calibration: Calibration | dict | None = None,
        control: LoopConfig | dict | None = None,
        safety: SafetyConfig | dict | None = None,
    ) -> None:
        self.robot_id = robot_id
        self.driver = _build(driver, RobotDriver, make_driver)
        self.cameras = {role: _build(c, Camera, make_camera) for role, c in (cameras or {}).items()}
        self.sensors = {name: _build(s, Sensor, make_sensor) for name, s in (sensors or {}).items()}
        # No key given: $VLA_MAAS_API_KEY, then the credentials file `robotctl login` writes.
        api_key = resolve_key(gateway or "", api_key)
        self.gateway = GatewayConfig(url=gateway or "", model=model or "", api_key=api_key, request_timeout_s=request_timeout_s)
        self.calibration = calibration if isinstance(calibration, Calibration) else Calibration.from_dict(calibration)
        self.control = control if isinstance(control, LoopConfig) else LoopConfig.from_dict(control)
        self.safety_cfg = safety if isinstance(safety, SafetyConfig) else SafetyConfig.from_dict(safety)
        self.adapter = RobotAdapter(self.driver.spec, list(self.cameras), self.calibration)
        self.client: PolicyClient | None = None
        self._stack: ExitStack | None = None
        self._run_prepared = False

    @classmethod
    def from_config(cls, cfg: RobotConfig | str | Path) -> Robot:
        if not isinstance(cfg, RobotConfig):
            cfg = load_robot_config(cfg)
        return cls(
            cfg.robot_id,
            cfg.driver,
            cfg.cameras,
            cfg.sensors,
            gateway=cfg.gateway.url,
            model=cfg.gateway.model,
            api_key=cfg.gateway.api_key,
            request_timeout_s=cfg.gateway.request_timeout_s,
            calibration=cfg.calibration,
            control=cfg.control,
            safety=cfg.safety,
        )

    # -- hardware -------------------------------------------------------------

    def open(self, cameras: bool = True) -> Robot:
        """Connect the driver and start cameras and sensors; ``close`` undoes it in reverse order."""
        if self._stack is not None:
            return self
        stack = ExitStack()
        try:
            self.driver.connect()
            stack.callback(self.driver.close)
            if cameras:
                for cam in self.cameras.values():
                    cam.start()
                    stack.callback(cam.stop)
                for sensor in self.sensors.values():
                    sensor.start()
                    stack.callback(sensor.stop)
        except BaseException:
            stack.close()
            raise
        self._stack = stack
        return self

    def close(self) -> None:
        if self._stack is not None:
            self._stack.close()
            self._stack = None
        self.client = None
        self._run_prepared = False

    def __enter__(self) -> Robot:
        return self.open()

    def __exit__(self, *_: object) -> None:
        self.close()

    def snapshot(self) -> dict:
        """One local reading of state, camera frames and sensors (no gateway, no motion)."""
        state = self.driver.read_state()
        return {
            "state": state,
            "images": {role: cam.read()[1] for role, cam in self.cameras.items()},
            "sensors": {name: s.read() for name, s in self.sensors.items()},
        }

    # -- gateway --------------------------------------------------------------

    def connect(self, gateway: str | None = None, model: str | None = None, api_key: str | None = None) -> ServerHello:
        """Handshake with the gateway; returns what the model requires and provides."""
        if self._stack is None:
            raise RuntimeError("open() the robot first (or use it as a context manager)")
        url, model = gateway or self.gateway.url, model or self.gateway.model
        if not url or not model:
            raise ValueError("connect needs a gateway URL and a model route")
        if api_key is None:
            api_key = self.gateway.api_key if url == self.gateway.url else resolve_key(url)
        client = PolicyClient(
            url,
            model,
            self.robot_id,
            api_key,
            embodiment=self.driver.spec.embodiment,
            request_timeout_s=self.gateway.request_timeout_s,
        )
        self.adapter.sensors = sensor_layout(self.sensors)
        server = client.connect(self.adapter.hello(self.robot_id, jpeg=self.control.jpeg_quality is not None))
        self._stack.callback(client.close)
        self.adapter.configure(server)
        self.client = client
        return server

    def use_model(self, model: str) -> ServerHello:
        """Use an already chosen route between episodes and configure its contract.

        The first call connects; later calls reuse the gateway WebSocket.
        MaaS owns the backend connection cache. This method does not plan or
        score models, and returns the selected model's ``ServerHello``.
        """
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a nonempty route name")
        if self.client is None:
            return self.connect(model=model)
        self.adapter.sensors = sensor_layout(self.sensors)
        server = self.client.select_model(
            model, self.adapter.hello(self.robot_id, jpeg=self.control.jpeg_quality is not None)
        )
        self.adapter.configure(server)
        return server

    def run_episode(
        self,
        instruction: str,
        max_steps: int = 600,
        mode: str | None = None,
        stop: threading.Event | None = None,
        task_id: str | None = None,
        subtask_id: str | None = None,
    ) -> dict:
        """Run one episode and return its summary. ``mode`` defaults to ``safety.start_mode`` (``dry_run``).

        ``slow`` and ``live`` move the arm: the caller is responsible for the
        operator's confirmation and the hardware e-stop. Startup preparation is
        performed once per open() lifecycle, before the first motion episode.
        """
        if self.client is None:
            self.connect()
        mode = mode or self.safety_cfg.start_mode
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
        loop_hz = self.control.control_hz or self.client.server.provides.control_hz
        safety = SafetyFilter(self.driver.spec, self.safety_cfg, loop_hz)
        safety.mode = mode
        loop = ControlLoop(self.driver, self.cameras, self.adapter, safety, self.client, self.control, sensors=self.sensors)
        stop = stop or threading.Event()
        ready = not stop.is_set()
        if ready and mode != "dry_run" and not self._run_prepared:
            safety.check_state(self.driver.read_state())
            ready = self.driver.prepare_run(stop) and not stop.is_set()
            self._run_prepared = ready
        stats = (
            loop.run_episode(instruction, max_steps, stop, task_id=task_id, subtask_id=subtask_id)
            if ready else EpisodeStats(episode_id=str(uuid.uuid4()), stopped="operator")
        )
        return {
            **stats.summary(),
            "mode": mode,
            "safety": {
                "clamped": safety.stats.clamped,
                "worst_streak": safety.stats.worst_streak,
                "reasons": safety.stats.reasons,
            },
        }

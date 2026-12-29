# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""One YAML file per physical robot. It names no model-specific keys."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from vla_maas_protocol import IMAGE_ROLES, NAME, is_image_role

from vla_maas_robot.adapter import Calibration
from vla_maas_robot.credentials import resolve_key
from vla_maas_robot.loop import LoopConfig
from vla_maas_robot.safety import SafetyConfig

TOP_LEVEL = {"robot_id", "gateway", "driver", "cameras", "sensors", "calibration", "control", "safety"}
SENSOR_NAME = NAME


@dataclass
class GatewayConfig:
    url: str = ""  # empty: hardware-only use (robotctl selftest); check and run need it
    model: str = ""
    api_key: str | None = None
    request_timeout_s: float | None = None


@dataclass
class RobotConfig:
    robot_id: str
    gateway: GatewayConfig
    driver: dict
    cameras: dict[str, dict]
    sensors: dict[str, dict] = field(default_factory=dict)
    calibration: Calibration = field(default_factory=Calibration)
    control: LoopConfig = field(default_factory=LoopConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)


def load_robot_config(path: str | Path) -> RobotConfig:
    data = yaml.safe_load(Path(path).read_text()) or {}
    unknown = set(data) - TOP_LEVEL
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    gw = dict(data.get("gateway") or {})
    key_env = gw.pop("api_key_env", None)
    key_file = gw.pop("api_key_file", None)
    if key_file and not Path(key_file).expanduser().is_absolute():
        key_file = Path(path).parent / Path(key_file).expanduser()
    # api_key, then api_key_env, then api_key_file, then `robotctl login`'s credentials file (credentials.py).
    gw["api_key"] = resolve_key(str(gw.get("url") or ""), gw.get("api_key"), key_env, key_file)
    cameras = data.get("cameras") or {}
    bad_roles = [r for r in cameras if not is_image_role(r)]
    if bad_roles:
        raise ValueError(
            f"{path}: camera keys must be protocol roles {IMAGE_ROLES} or custom names matching {NAME.pattern}, got {bad_roles}"
        )
    sensors = data.get("sensors") or {}
    bad_names = [n for n in sensors if not SENSOR_NAME.match(str(n))]
    if bad_names:
        raise ValueError(f"{path}: sensor names must match {SENSOR_NAME.pattern}, got {bad_names}")
    if "driver" not in data or "robot_id" not in data:
        raise ValueError(f"{path}: robot_id and driver are required")
    return RobotConfig(
        robot_id=str(data["robot_id"]),
        gateway=GatewayConfig(**gw),
        driver=dict(data["driver"]),
        cameras={role: dict(cfg) for role, cfg in cameras.items()},
        sensors={name: dict(cfg) for name, cfg in sensors.items()},
        calibration=Calibration.from_dict(data.get("calibration")),
        control=LoopConfig.from_dict(data.get("control")),
        safety=SafetyConfig.from_dict(data.get("safety")),
    )

# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Write a robot YAML (``robotctl init`` and the ``robotctl ui`` wizard) from detected hardware.

The file is the same one ``robotctl check`` / ``run`` read. It always starts in
``dry_run``; limits and workspace boxes still have to come from the real arm.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from vla_maas_robot.config import load_robot_config
from vla_maas_robot.sdks import SDKS


def make_profile(
    *,
    robot_id: str,
    driver: str,
    gateway_url: str,
    model: str,
    cameras: dict[str, dict],
    driver_settings: dict | None = None,
    api_key_env: str = "VLA_MAAS_API_KEY",
) -> dict:
    if driver not in SDKS:
        raise ValueError(f"unknown driver {driver!r}; available: {sorted(SDKS)}")
    info = SDKS[driver]
    return {
        "robot_id": robot_id,
        "gateway": {"url": gateway_url, "model": model, "api_key_env": api_key_env},
        "driver": {"kind": driver, **info.driver_defaults, **(driver_settings or {})},
        "cameras": {role: dict(cfg) for role, cfg in cameras.items()},
        "calibration": dict(info.calibration),
        "control": {"prefetch_threshold": 5, "blend": "linear", "blend_steps": 3, "jpeg_quality": 85, **info.control},
        "safety": {"start_mode": "dry_run", "max_violations": 5, "stale_ms": 300, **info.safety},
    }


HEADER = (
    "# Written by robotctl from detected hardware. Starts in dry_run: run `robotctl check`,\n"
    "# then `robotctl run` (dry_run), then --mode slow. Confirm joint limits, the gripper\n"
    "# range and a workspace box on the real arm before --mode live.\n"
)


def write_profile(path: str | Path, profile: dict, overwrite: bool = False) -> str:
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} exists; pass overwrite to replace it")
    text = HEADER + yaml.safe_dump(profile, sort_keys=False, allow_unicode=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    try:
        load_robot_config(tmp)  # refuse to write a file robotctl cannot read
    except Exception:
        tmp.unlink()
        raise
    tmp.replace(path)
    return text

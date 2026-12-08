# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Which vendor SDK each driver needs, whether it is installed, and how to install it.

The gateway's embodiment cards (``registry/embodiments/<id>.yaml``) describe the
same facts for operators; this table is the robot side's own copy, so the
robot PC needs nothing from the server to set itself up. ``install_command``
only covers what pip can install; vendor stacks such as ARX's ``bimanual`` are
listed as manual steps.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable


@dataclass(frozen=True)
class SdkInfo:
    driver: str  # driver kind in driver.DRIVERS
    embodiment: str  # robot type the driver reports (spec.embodiment)
    display_name: str
    modules: tuple[str, ...] = ()  # Python modules the driver imports
    pip: tuple[str, ...] = ()  # pip requirements that provide them
    extra: str | None = None  # this package's extra, e.g. vla-maas-robot[piper]
    python: str | None = None  # "3.11" when the vendor binding pins a version
    module_path_key: str | None = None  # driver setting that puts the modules on sys.path
    system: tuple[str, ...] = ()  # manual steps pip cannot do
    driver_defaults: dict = field(default_factory=dict)  # starting driver settings for a new profile
    calibration: dict = field(default_factory=dict)
    safety: dict = field(default_factory=dict)
    control: dict = field(default_factory=dict)  # driver-specific profile pacing defaults


SDKS: dict[str, SdkInfo] = {
    "mock": SdkInfo(
        driver="mock",
        embodiment="mock",
        display_name="Mock arm (CPU)",
        driver_defaults={"dof": 6},
        calibration={"gripper": {"raw_range": [0.0, 0.08], "invert": False}},
    ),
    "piper": SdkInfo(
        driver="piper",
        embodiment="piper",
        display_name="AgileX Piper",
        modules=("piper_sdk",),
        pip=("piper_sdk>=0.6",),
        extra="piper",
        system=("CAN up at 1 Mbps: the SDK's can_activate.sh can0 1000000",),
        driver_defaults={
            "can_name": "can0",
            "speed_pct": 30,
            "modes": ["joint_pos"],
            "home_joints": [0, 0, 0, 0, 0, 0],
            "disable_on_close": False,
        },
        calibration={"gripper": {"raw_range": [0.0, 0.07], "invert": False}},
        safety={"joint_margin_rad": 0.0, "max_joint_step_rad": 0.05},
    ),
    "arx": SdkInfo(
        driver="arx",
        embodiment="arx",
        display_name="ARX X5",
        modules=("bimanual",),
        python="3.11",
        module_path_key="bimanual_path",
        system=(
            "Python 3.11 (the arx_x5_python binding is built for 3.11 only)",
            "ROS 2 humble sourced (AMENT_PREFIX_PATH)",
            "realarm's bimanual package (set bimanual_path) and its libraries on LD_LIBRARY_PATH",
            "CAN up with slcand: realarm's start_arx_dual_can.sh",
        ),
        driver_defaults={
            "can_port": "can1",
            "bimanual_path": "/path/to/realarm/src/envs/arx_x5",
            "arm_type": 0,
            "modes": ["joint_pos"],
            "gripper_range": [0.0, 3.449],
            "home_joints": [0.0, 0.17, 0.23, -0.06, 0.0, 0.0],
        },
        calibration={"gripper": {"raw_range": [0.0, 3.449], "invert": False}},
        safety={"max_joint_step_rad": 0.05, "max_eef_step_m": 0.05},
    ),
    "quanta_x1_pro": SdkInfo(
        driver="quanta_x1_pro",
        embodiment="quanta_x1_pro",
        display_name="X Square Quanta X1 Pro (自变量 量子一号 Pro), dual arm",
        modules=("grpc", "grpc_reflection", "google.protobuf"),
        pip=("grpcio>=1.60", "grpcio-reflection>=1.60", "protobuf>=4.25", "pillow"),
        extra="quanta",
        system=(
            "Run on the robot's own host: the vendor SDK server (container ex001-sdk_server-1) on 127.0.0.1:50051",
            "The vendor ROS 2 container ex001-robot_client-1 running, and docker access for this user",
            "Lift, head and base are not driven: park the robot and keep the base still",
        ),
        driver_defaults={
            "sdk_address": "127.0.0.1:50051",
            "container": "ex001-robot_client-1",
            "motion_enabled": False,
            "native_home": True,
            "keep_enabled_on_exit": True,
            "gripper_binary": {"close_threshold": 0.35, "open_threshold": 0.8, "open_debounce_s": 0.5},
        },
        calibration={"gripper": {"raw_range": [0.0, 1.526], "invert": False}},
        safety={"max_joint_step_rad": 0.05},
    ),
    "quanta_x1_pro_eef": SdkInfo(
        driver="quanta_x1_pro_eef",
        embodiment="quanta_x1_pro",
        display_name="X Square Quanta X1 Pro, native dual end-pose control",
        modules=("grpc", "grpc_reflection", "google.protobuf"),
        pip=("grpcio>=1.60", "grpcio-reflection>=1.60", "protobuf>=4.25", "pillow"),
        extra="quanta",
        system=(
            "Run on the robot host with vendor SDK and ROS 2 container available",
            "Only PoseStamped feedback is opened by check/dry_run; motion requires a separate explicit handoff",
            "Verify sdk_gripper_range in native SetPosition units before any motion",
        ),
        driver_defaults={
            "sdk_address": "127.0.0.1:50051",
            "container": "ex001-robot_client-1",
            "motion_enabled": False,
            "native_home": False,
            "keep_enabled_on_exit": False,
            "gripper_range": [0.0, 1.526],
            "sdk_gripper_range": [0.0, 1.526],
        },
        calibration={"gripper": {"raw_range": [0.0, 1.526], "invert": False}},
        safety={"start_mode": "dry_run", "max_eef_step_m": 0.005,
                "max_eef_angle_rad": 0.05, "max_gripper_step_normalized": 0.05},
        control={
            "control_hz": 28.57142857142857,  # vendor sync: 7 * 5 ms per original row
            "execute_steps": None,  # consume every original action row
            "jpeg_quality": 95,
            "prefetch_threshold": 0,
            "in_flight": 1,
            "chunk_clock": "commands",
            "retime_bimanual_eef": True,
            "blend": "none",
            "ramp_s": 0,
            "smoothing": 1.0,
        },
    ),
    "quanta_x1_pro_mock": SdkInfo(
        driver="quanta_x1_pro_mock",
        embodiment="quanta_x1_pro",
        display_name="X Square Quanta X1 Pro, simulated in-process (gateway tests; no robot)",
        driver_defaults={
            "motion_enabled": True,
            "native_home": False,
            "gripper_binary": {"close_threshold": 0.35, "open_threshold": 0.8, "open_debounce_s": 0.5},
        },
        calibration={"gripper": {"raw_range": [0.0, 1.526], "invert": False}},
        safety={"max_joint_step_rad": 0.05},
    ),
    "roboapi": SdkInfo(
        driver="roboapi",
        embodiment="fr3",
        display_name="Any roboapi adapter arm (UR5e/UR7e/FR3/Panda or a third party's)",
        modules=("roboapi.hardware",),
        pip=("roboapi[franka,gripper]>=0.4.5",),
        system=(
            "The extras pick the vendor SDK: UR5 CB3 needs roboapi[ur-cb3,gripper] instead (RoboAPI's install table)",
            "Built-in adapter names: arm franka|ur, gripper modbus|urcap (Robotiq RS-485), camera v4l2; a",
            "config field selects between an adapter's options (franka: robot_model fr3|panda)",
            "eef_pose model cards only: roboapi arms take pose targets and have no joint command path",
            "joint_limits, max_joint_vel and home_pose are per-robot config (see robots/fr3.yaml)",
        ),
        safety={"max_eef_step_m": 0.05},
    ),
}

# camera kind -> (module, pip requirement, this package's extra)
CAMERA_SDKS = {
    "uvc": ("cv2", "opencv-python-headless", "uvc"),
    "realsense": ("pyrealsense2", "pyrealsense2", "realsense"),
    "quanta": ("grpc", "grpcio", "quanta"),
    "roboapi": ("roboapi.hardware", "roboapi[franka,gripper]>=0.4.5", None),
}


def _found(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def sdk_status(
    driver: str,
    settings: dict | None = None,
    find: Callable[[str], bool] = _found,
    python: tuple[int, int] = sys.version_info[:2],
) -> dict:
    """``ready`` is True when the driver's modules import and the Python version fits.

    A module found only under the driver's ``module_path_key`` setting (e.g. ARX's
    ``bimanual_path``) counts as present; the driver adds that path itself.
    """
    info = SDKS.get(driver)
    if info is None:
        return {"driver": driver, "known": False, "ready": False, "problems": [f"no SDK entry for driver {driver!r}"]}
    settings = settings or {}
    extra_path = settings.get(info.module_path_key) if info.module_path_key else None
    missing = []
    for module in info.modules:
        if find(module):
            continue
        if extra_path:
            root = Path(extra_path)
            if (root / module).is_dir() or (root / f"{module}.py").is_file():
                continue
        missing.append(module)
    problems = []
    if missing:
        problems.append(f"missing Python modules {missing}")
    if info.python and f"{python[0]}.{python[1]}" != info.python:
        problems.append(f"needs Python {info.python}, this is {python[0]}.{python[1]}")
    return {
        "driver": driver,
        "known": True,
        "display_name": info.display_name,
        "ready": not problems,
        "missing": missing,
        "problems": problems,
        "pip_installable": bool(info.pip) and bool(missing),
        "install": install_command(driver) if missing and info.pip else None,
        "system": list(info.system),
    }


def install_command(driver: str) -> list[str] | None:
    """The pip command that installs this driver's SDK, or None when pip cannot."""
    info = SDKS.get(driver)
    if info is None or not info.pip:
        return None
    return [sys.executable, "-m", "pip", "install", *info.pip]


def camera_status(kind: str, find: Callable[[str], bool] = _found) -> dict:
    if kind not in CAMERA_SDKS:
        return {"kind": kind, "ready": True}
    module, req, extra = CAMERA_SDKS[kind]
    ok = find(module)
    return {
        "kind": kind,
        "ready": ok,
        "install": None if ok else [sys.executable, "-m", "pip", "install", req],
        "extra": extra,
    }

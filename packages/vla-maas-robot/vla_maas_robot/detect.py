# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Find the arm and the cameras attached to this PC, without moving anything.

Detection only reads ``/sys`` and ``/dev`` (and asks pyrealsense2 for serials
when it is installed), so it is safe on a live arm. The arm guess is a
heuristic from the CAN adapter, so ``robotctl check`` must still confirm it:
the driver reports its own ``spec.embodiment`` once connected.

- ARX X5: realarm brings CAN up with ``slcand`` on ``/dev/arxcan*``; slcan
  interfaces are virtual (no USB device behind ``/sys/class/net/canN``).
- AgileX Piper: a USB-CAN adapter on the kernel's ``gs_usb`` driver.
- Cameras: V4L2 capture nodes (``index`` 0) for UVC; RealSense devices by
  serial. Preserve explicit wrist sides in device labels. Review the suggested
  roles for unnamed cameras before using a generated robot file.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

ARPHRD_CAN = "280"
ROLE_ORDER = ("front", "wrist")


@dataclass
class CanPort:
    name: str
    up: bool
    usb_driver: str | None  # e.g. gs_usb; None for slcan / virtual interfaces


@dataclass
class ArmCandidate:
    driver: str
    confidence: str  # likely | possible
    evidence: list[str]
    settings: dict = field(default_factory=dict)  # driver settings to start from


@dataclass
class CameraFound:
    kind: str  # uvc | realsense | mock
    name: str
    settings: dict  # camera config without the role
    role: str | None = None


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def can_ports(root: Path) -> list[CanPort]:
    ports = []
    net = root / "sys/class/net"
    for iface in sorted(net.glob("*")) if net.is_dir() else []:
        if _read(iface / "type") != ARPHRD_CAN:
            continue
        flags = _read(iface / "flags")
        up = bool(flags) and int(flags, 16) & 0x1 == 1
        driver_link = iface / "device" / "driver"
        usb_driver = os.path.basename(os.readlink(driver_link)) if driver_link.is_symlink() else None
        ports.append(CanPort(iface.name, up, usb_driver))
    return ports


def detect_arms(root: Path) -> list[ArmCandidate]:
    ports = can_ports(root)
    slcan = [p for p in ports if p.usb_driver is None]
    usb = [p for p in ports if p.usb_driver == "gs_usb"]
    arx_dev = (
        sorted(str(p.relative_to(root)) for p in (root / "dev").glob("arxcan*")) if (root / "dev").is_dir() else []
    )
    found = []
    if arx_dev or slcan:
        evidence = [f"/{d}" for d in arx_dev] + [f"slcan interface {p.name}{'' if p.up else ' (down)'}" for p in slcan]
        found.append(
            ArmCandidate(
                "arx",
                "likely" if arx_dev and slcan else "possible",
                evidence,
                {"can_port": (slcan[0].name if slcan else "can1")},
            )
        )
    if usb:
        found.append(
            ArmCandidate(
                "piper",
                "possible",
                [f"gs_usb CAN interface {p.name}{'' if p.up else ' (down)'}" for p in usb],
                {"can_name": usb[0].name},
            )
        )
    found.append(ArmCandidate("mock", "possible", ["always available: CPU simulation"], {"dof": 6}))
    return found


def _realsense_serials() -> list[tuple[str, str]]:
    try:
        import pyrealsense2 as rs
    except ImportError:
        return []
    out = []
    for dev in rs.context().query_devices():
        out.append((dev.get_info(rs.camera_info.serial_number), dev.get_info(rs.camera_info.name)))
    return out


def detect_cameras(root: Path, realsense: list[tuple[str, str]] | None = None) -> list[CameraFound]:
    cams: list[CameraFound] = []
    rs_list = _realsense_serials() if realsense is None else realsense
    for serial, name in rs_list:
        cams.append(CameraFound("realsense", name, {"serial": serial, "width": 640, "height": 480, "fps": 30}))
    v4l = root / "sys/class/video4linux"
    for node in sorted(v4l.glob("video*"), key=lambda p: int(p.name[5:] or 0)) if v4l.is_dir() else []:
        name = _read(node / "name") or node.name
        if (_read(node / "index") or "0") != "0":
            continue  # metadata node of a camera already listed
        if "realsense" in name.lower():
            continue  # served by the realsense entries above (or needs pyrealsense2)
        cams.append(CameraFound("uvc", name, {"device": f"/dev/{node.name}", "width": 640, "height": 480, "fps": 30}))
    return assign_roles(cams)


def assign_roles(cams: list[CameraFound]) -> list[CameraFound]:
    taken = {cam.role for cam in cams if cam.role}
    unnamed = []
    for cam in cams:
        if cam.role is not None:
            continue
        name = cam.name.lower().replace("-", "_").replace(" ", "_")
        if "left_wrist" in name or "wrist_left" in name:
            role = "wrist_left"
        elif "right_wrist" in name or "wrist_right" in name:
            role = "wrist_right"
        elif "wrist" in name:
            role = "wrist"
        elif name in {"front", "top", "left", "right"}:
            role = name
        else:
            unnamed.append(cam)
            continue
        if role not in taken:
            cam.role = role
            taken.add(role)
    free = [r for r in ROLE_ORDER if r not in taken]
    for cam, role in zip(unnamed, free):
        cam.role = role
    # Keep duplicates and additional cameras addressable without inferring a wrist side.
    extra = 1
    for cam in cams:
        if cam.role is None:
            while f"extra_{extra}" in taken:
                extra += 1
            cam.role = f"extra_{extra}"
            extra += 1
    return cams


def match_cameras(required: list[str], roles: list[str]) -> dict:
    """Compare the model's camera roles with the robot's; the robot may have more."""
    return {
        "missing": [r for r in required if r not in roles],
        "unused": [r for r in roles if r not in required],
        "ok": all(r in roles for r in required),
    }


def detect(root: str | Path = "/", realsense: list[tuple[str, str]] | None = None) -> dict:
    root = Path(root)
    return {
        "can_ports": [asdict(p) for p in can_ports(root)],
        "arms": [asdict(a) for a in detect_arms(root)],
        "cameras": [asdict(c) for c in detect_cameras(root, realsense)],
    }

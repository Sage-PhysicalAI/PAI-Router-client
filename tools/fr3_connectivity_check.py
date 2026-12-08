#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Zero-motion connectivity check for the MaaS client on the FR3 rig.

Nothing here sends a target, opens an FCI control channel or activates the
gripper. In order:

1. the roboapi adapters resolve through our driver stack (class loads only:
   registration and construction never touch devices);
2. the shipped robots/fr3.yaml parses and builds the driver and camera
   objects (still inert);
3. the wrist camera (v4l2) delivers frames;
4. the arm's read-only feedback reader (the Desk status socket, no control)
   reports the live flange pose;
5. the Robotiq RS-485 device node exists — connect() is deliberately NOT
   called, it runs an activation sweep that physically moves the gripper;
6. the client stack itself: Robot with the CPU mock driver runs an episode
   against the in-process MockGateway in dry_run (sends no commands).

Run: ~/anaconda3/envs/roboapi/bin/python tools/fr3_connectivity_check.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

YAML = Path(__file__).resolve().parents[1] / "packages/vla-maas-robot/robots/fr3.yaml"
ok, bad = [], []


def check(name: str, fn) -> None:
    try:
        detail = fn()
        ok.append(name)
        print(f"PASS  {name}" + (f": {detail}" if detail else ""))
    except Exception as exc:  # noqa: BLE001 - a failed check is a result, not a stop
        bad.append(name)
        print(f"FAIL  {name}: {exc!r}")


def main() -> int:
    from vla_maas_robot.config import load_robot_config
    from vla_maas_robot.driver import make_driver
    from vla_maas_robot.drivers.roboapi import _plugin, _wxyz_to_xyzw

    rc = load_robot_config(YAML)

    def adapters_resolve():
        arms = _plugin("arm", rc.driver["arm"])
        grips = _plugin("gripper", rc.driver["gripper"])
        cams = _plugin("camera", "v4l2")
        names = [f"{o.label} sel={o.selectors}" for o in arms.options]
        assert rc.driver["arm_config"]["robot_model"] in {v for o in arms.options for v in o.selectors.values()}
        return f"arm {rc.driver['arm']} {names}; gripper {rc.driver['gripper']}; camera v4l2 ({cams.options[0].label})"

    def yaml_builds_inert_objects():
        driver = make_driver(dict(rc.driver))
        from vla_maas_robot.cameras import make_camera

        camera = make_camera(dict(rc.cameras["wrist"]))
        return (
            f"{type(driver).__name__} spec dof={driver.spec.dof} modes={driver.spec.modes}"
            f" gripper={driver.spec.has_gripper}; camera {type(camera).__name__} (not opened)"
        )

    def camera_frames():
        from vla_maas_robot.cameras import make_camera

        camera = make_camera(dict(rc.cameras["wrist"]))
        camera.start(timeout_s=8)
        try:
            seen = []
            for _ in range(3):
                ts, frame = camera.read()
                seen.append((round(ts, 3), frame.shape, str(frame.dtype), int(frame.mean())))
                time.sleep(0.12)
            assert len({s[0] for s in seen}) == 3, "no fresh frames"
            return f"{seen[0][1]} {seen[0][2]}, mean brightness {seen[0][3]}, 3 fresh frames"
        finally:
            camera.stop()

    def arm_feedback_reader():
        plugin = _plugin("arm", rc.driver["arm"])
        option = next(
            o
            for o in plugin.options
            if all(rc.driver["arm_config"].get(k) == v for k, v in o.selectors.items())
        )
        config = option.config_type(**rc.driver["arm_config"])
        reader = plugin.create_feedback(config)
        reader.connect()
        try:
            snap = reader.snapshot()
            pose = snap.get("pose")
            xyzw = _wxyz_to_xyzw(pose).round(4).tolist() if pose is not None else None
            return f"live flange pose (xyzw) {xyzw}, keys {sorted(snap)}"
        finally:
            reader.disconnect()

    def gripper_port_exists():
        port = rc.driver["gripper_config"]["port"]
        assert Path(port).exists(), f"{port} missing (Robotiq RS-485 cable?)"
        return f"{Path(port).name} present (connect() NOT called: it physically activates the gripper)"

    def client_stack_round_trip():
        from vla_maas_robot import Robot
        from vla_maas_robot.cameras import MockCamera
        from vla_maas_robot.drivers.mock import MockDriver
        from vla_maas_robot.testing import MockGateway

        with MockGateway(images={"front": [32, 32]}, horizon=5, control_hz=100.0, api_key="k") as gw:
            robot = Robot(
                "fr3-conn-check",
                driver=MockDriver(dof=6),
                cameras={"front": MockCamera(fps=200)},
                gateway=gw.url,
                model="mock",
                api_key="k",
            )
            with robot:
                robot.connect()
                summary = robot.run_episode("connectivity check", max_steps=20)
            assert summary["inferences"] >= 1, summary
            return f"MockGateway episode: {summary['inferences']} inferences, {summary['ticks']} ticks, dry_run"

    check("1 roboapi adapters resolve (franka/modbus/v4l2)", adapters_resolve)
    check("2 robots/fr3.yaml builds driver+camera (inert)", yaml_builds_inert_objects)
    check("3 wrist camera frames (v4l2)", camera_frames)
    check("4 arm feedback reader (read-only Desk status)", arm_feedback_reader)
    check("5 Robotiq RS-485 device node", gripper_port_exists)
    check("6 client stack vs MockGateway (dry_run)", client_stack_round_trip)

    print(f"\n{len(ok)} passed, {len(bad)} failed" + (f": {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Inspect, or explicitly take control and hold, one Quanta process at a time.

Default: read-only preview. --take-control changes the vendor control mode and
sends measured arm targets; an operator must supervise it. No policy, camera,
gripper target, home, or lift command is issued. Exit keeps the existing SDK
heartbeat alive so a subsequent, separately launched process can reuse it.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import signal
import threading
import time

import numpy as np

from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import Command, make_driver


def probe(cfg, *, take_control: bool, seconds: float, stop: threading.Event) -> dict:
    options = dict(cfg.driver)
    kind = options.get("kind")
    if kind not in ("quanta_x1_pro", "quanta_x1_pro_eef"):
        raise ValueError("Use a real Quanta joint or pose profile")
    if options.get("startup_lift_m") is not None:
        raise ValueError("Remove startup_lift_m from the process-switch profile")
    if options.get("native_home", True) or not options.get("keep_enabled_on_exit"):
        raise ValueError("Set native_home: false and keep_enabled_on_exit: true")
    if not options.get("heartbeat_state_file"):
        raise ValueError("Both process profiles must specify the same heartbeat_state_file")
    if not np.isfinite(seconds) or not 0 < seconds <= 10:
        raise ValueError("seconds must be in (0, 10]")

    # The independent observer always has both pose and joint feedback, even
    # while the controlling driver uses only joints. It never opens an SDK.
    observer_options = {key: options[key] for key in (
        "sdk_address", "descriptor", "container", "ros_setup", "max_feedback_age_s",
        "gripper_range", "joint_limits", "embodiment",
    ) if key in options}
    observer_options.update(kind="quanta_x1_pro_eef", motion_enabled=False,
        native_home=False, state_dir=str(Path(options.get("state_dir", "~/.cache/vla-maas/quanta"))
                                       .expanduser() / "hold-observer"))
    report = {"robot_id": cfg.robot_id, "kind": kind, "take_control": take_control,
              "heartbeat_state_file": options["heartbeat_state_file"],
              "policy_inferences": 0, "commands_sent": 0, "gripper_commands": 0}
    with ExitStack() as stack:
        observer = make_driver(observer_options)
        stack.callback(observer.close)
        observer.connect()
        assert observer.sdk is None and observer.session is None
        before = observer.read_state()
        report["initial_joint_pos"] = before.joint_pos.tolist()
        report["initial_bimanual_eef_pose"] = before.bimanual_eef_pose.tolist()
        if not take_control or stop.is_set():
            report["control_session_created"] = False
            return report

        mode = "joint_pos" if kind == "quanta_x1_pro" else "bimanual_eef_pose"
        target = before.joint_pos.copy() if mode == "joint_pos" else before.bimanual_eef_pose.copy()
        options["motion_enabled"] = True
        driver = make_driver(options)
        if mode == "joint_pos":
            limits = driver.spec.joint_limits
            if np.any(target < limits[:, 0]) or np.any(target > limits[:, 1]):
                raise ValueError("Measured joints are outside command limits; no control was taken")
        stack.callback(driver.close)
        driver.connect()
        if not driver.prepare_run(stop):
            report["stopped"] = True
            return report
        report["control_session_created"] = True
        report["sdk_client_id"] = driver.session.client_id
        report["control_mode"] = driver.session.control_mode
        worst_joint, worst_position = 0.0, np.zeros(2)
        try:
            end = time.monotonic() + seconds
            while not stop.is_set() and time.monotonic() < end:
                # Fixed measured target. No clamp toward zero and no gripper target.
                driver.command(Command(mode, target.copy()))
                report["commands_sent"] += 1
                current = observer.read_state()
                worst_joint = max(worst_joint, float(np.max(np.abs(current.joint_pos - before.joint_pos))))
                deltas = (current.bimanual_eef_pose - before.bimanual_eef_pose).reshape(2, 7)[:, :3]
                worst_position = np.maximum(worst_position, np.linalg.norm(deltas, axis=1))
                stop.wait(0.05)
            report.update(max_joint_change_rad=worst_joint,
                          max_position_change_mm=(worst_position * 1000).tolist(), stopped=stop.is_set())
        finally:
            # Normal stop uses the driver's existing hold/close path and keeper.
            driver.hold()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot", required=True)
    parser.add_argument("--seconds", type=float, default=2)
    parser.add_argument("--take-control", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cfg = load_robot_config(args.robot)
    if args.take_control:
        print("This changes the SDK control mode and holds the measured arm position. "
              "Clear the workspace and keep the e-stop at hand.")
        if input("Take control? Type yes: ").strip().lower() != "yes":
            return 1
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    report = probe(cfg, take_control=args.take_control, seconds=args.seconds, stop=stop)
    output = args.output or Path("results/quanta-process-switch") / (
        "hold-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + ".json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    print("SUMMARY_FILE", output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

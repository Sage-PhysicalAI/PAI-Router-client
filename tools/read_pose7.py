#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Print the FR3's current flange pose, read-only (Desk status socket; no FCI control, no motion).

For capturing calibration points by hand: jog the arm (Desk / guiding buttons)
to the point, then run this and note the pose. Usage:

    ~/anaconda3/envs/roboapi/bin/python tools/read_pose7.py        # once
    ... loop with --watch to see it live while jogging
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

YAML = Path(__file__).resolve().parents[1] / "packages/vla-maas-robot/robots/fr3.yaml"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", action="store_true", help="keep printing until Ctrl+C")
    args = ap.parse_args()

    from vla_maas_robot.config import load_robot_config
    from vla_maas_robot.drivers.roboapi import _plugin, _wxyz_to_xyzw

    rc = load_robot_config(YAML)
    plugin = _plugin("arm", rc.driver["arm"])
    option = next(o for o in plugin.options if all(rc.driver["arm_config"].get(k) == v for k, v in o.selectors.items()))
    reader = plugin.create_feedback(option.config_type(**rc.driver["arm_config"]))
    reader.connect()
    try:
        while True:
            snap = reader.snapshot()
            pose = snap.get("pose")
            if pose is not None:
                print(f"native wxyz : {[round(float(v), 6) for v in pose]}")
                print(f"driver xyzw : {[round(float(v), 6) for v in _wxyz_to_xyzw(pose)]}")
                print(f"errors      : {snap.get('has_errors')}")
            if not args.watch:
                return
            time.sleep(0.5)
    finally:
        reader.disconnect()


if __name__ == "__main__":
    main()

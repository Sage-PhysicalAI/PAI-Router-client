# SPDX-License-Identifier: MIT
"""``robotctl scaffold``: a pip package for a new arm, its cameras and sensors.

The generated package registers its kinds as entry points, so after
``pip install -e <out>`` a robot file can say ``driver: {kind: <name>}``
without touching vla-maas-robot. It comes with conformance tests
(:mod:`vla_maas_robot.testing`) that pass on the stubs and keep passing once
the stubs call the real SDK.
"""

from __future__ import annotations

import re
from pathlib import Path

NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def _camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_"))


def files(name: str, dof: int = 6) -> dict[str, str]:
    """Relative path -> content for a plugin package named ``maas-<name>``."""
    if not NAME.match(name):
        raise ValueError(f"name must match {NAME.pattern}, got {name!r}")
    pkg, cls = f"maas_{name}", _camel(name)
    dist = f"maas-{name.replace('_', '-')}"
    return {
        "pyproject.toml": f'''[build-system]
requires = ["setuptools>=64"]
build-backend = "setuptools.build_meta"

[project]
name = "{dist}"
version = "0.1.0"
description = "VLA MaaS robot client plugin: {name} driver, camera and sensor"
requires-python = ">=3.10"
# Your vendor SDK goes here too. Never add vllm, torch or the gateway: this runs on the robot PC.
dependencies = ["vla-maas-robot>=0.3,<0.4", "numpy"]

[project.optional-dependencies]
test = ["pytest"]

[project.entry-points."vla_maas_robot.drivers"]
{name} = "{pkg}.driver:{cls}Driver"

[project.entry-points."vla_maas_robot.cameras"]
{name} = "{pkg}.camera:{cls}Camera"

[project.entry-points."vla_maas_robot.sensors"]
{name} = "{pkg}.sensor:{cls}Sensor"

[tool.setuptools]
packages = ["{pkg}"]

[tool.pytest.ini_options]
testpaths = ["tests"]
''',
        f"{pkg}/__init__.py": f'"""VLA MaaS plugin for {name}."""\n',
        f"{pkg}/driver.py": f'''"""{cls} arm driver.

Replace every ``# SDK:`` line with the vendor call. Rules (checked by
vla_maas_robot.testing.check_driver):

- SI units: radians, metres, seconds. ``eef_pose`` is xyz + quaternion xyzw
  in the arm's base frame; ``gripper`` is in the raw units of ``gripper_range``.
- ``command`` takes an absolute target and returns within one control tick;
  interpolation at the arm's native rate lives behind it.
- ``hold`` stops and holds with motors enabled; ``close`` never drops the arm.
"""

from __future__ import annotations

import time

import numpy as np
from vla_maas_robot import Command, RobotDriver, RobotSpec, RobotState


class {cls}Driver(RobotDriver):
    def __init__(self, port: str = "/dev/ttyUSB0", home_joints: list[float] | None = None) -> None:
        self.port = port
        self.home_joints = np.asarray(home_joints or [0.0] * {dof}, dtype=np.float64)
        self.spec = RobotSpec(
            embodiment="{name}",
            dof={dof},
            joint_limits=np.tile([-3.14, 3.14], ({dof}, 1)),  # SDK: the arm's real limits, rad
            max_joint_vel=np.full({dof}, 1.0),  # rad/s
            modes=("joint_pos",),  # add "eef_pose" if command() accepts poses
            has_eef_pose=True,
            has_gripper=True,
            gripper_range=(0.0, 0.08),  # raw units: closed, open
            native_hz=200.0,
        )
        self._q = self.home_joints.copy()  # stub state; delete once the SDK is wired
        self._gripper = 0.08

    def connect(self) -> None:
        pass  # SDK: open self.port, enable motors, do not move

    def read_state(self) -> RobotState:
        # SDK: read joints (rad), joint velocities, end pose, gripper
        return RobotState(
            t=time.monotonic(),
            joint_pos=self._q.copy(),
            joint_vel=np.zeros({dof}),
            eef_pose=np.array([0.3, 0.0, 0.2, 0.0, 0.0, 0.0, 1.0]),
            gripper=self._gripper,
        )

    def command(self, cmd: Command) -> None:
        if cmd.mode != "joint_pos":
            raise ValueError(f"{cls}Driver supports joint_pos, got {{cmd.mode}}")
        self._q = np.asarray(cmd.target, dtype=np.float64).copy()  # SDK: send the joint target
        if cmd.gripper is not None:
            self._gripper = float(cmd.gripper)  # SDK: send the gripper target

    def hold(self) -> None:
        pass  # SDK: hold the current pose, motors stay enabled

    def home(self) -> None:
        self._q = self.home_joints.copy()  # SDK: move to home_joints at a safe speed and wait

    def close(self) -> None:
        pass  # SDK: release the port; never disable motors here
''',
        f"{pkg}/camera.py": f'''"""{cls} camera: ``grab`` blocks until the next RGB uint8 [H, W, 3] frame."""

from __future__ import annotations

import time

import numpy as np
from vla_maas_robot import Camera


class {cls}Camera(Camera):
    def __init__(self, device: str = "0", width: int = 640, height: int = 480, fps: float = 30.0) -> None:
        super().__init__()
        self.device, self.size, self.period = device, (height, width), 1.0 / fps

    def open(self) -> None:
        pass  # SDK: open self.device

    def grab(self) -> np.ndarray:
        time.sleep(self.period)  # SDK: block on the next frame instead
        return np.zeros((*self.size, 3), dtype=np.uint8)  # SDK: the frame, converted to RGB

    def release(self) -> None:
        pass  # SDK: close the device
''',
        f"{pkg}/sensor.py": f'''"""{cls} sensor: named float channels, e.g. a wrist force/torque sensor."""

from __future__ import annotations

import numpy as np
from vla_maas_robot import Sensor


class {cls}Sensor(Sensor):
    channels = {{"force": (3,), "torque": (3,)}}

    def __init__(self, port: str = "/dev/ttyUSB1", rate_hz: float = 100.0) -> None:
        super().__init__()
        self.port, self.rate_hz = port, rate_hz

    def open(self) -> None:
        pass  # SDK: open self.port, tare

    def sample(self) -> dict[str, np.ndarray]:
        return {{"force": np.zeros(3), "torque": np.zeros(3)}}  # SDK: one reading, SI units (N, N*m)

    def release(self) -> None:
        pass  # SDK: close the port
''',
        "tests/test_conformance.py": f'''"""Run these against the stubs now and against the real SDK on the robot PC."""

from {pkg}.camera import {cls}Camera
from {pkg}.driver import {cls}Driver
from {pkg}.sensor import {cls}Sensor
from vla_maas_robot.driver import make_driver
from vla_maas_robot.testing import assert_ok, check_camera, check_driver, check_sensor


def test_driver():
    assert_ok(check_driver({cls}Driver(), command=True))


def test_camera():
    assert_ok(check_camera({cls}Camera(fps=200)))


def test_sensor():
    assert_ok(check_sensor({cls}Sensor(rate_hz=500)))


def test_kind_resolves_through_the_entry_point():
    assert isinstance(make_driver({{"kind": "{name}"}}), {cls}Driver)
''',
        f"robots/{name}.yaml": f'''# Robot file for a {name} arm. Start in dry_run; see the vla-maas-robot README.
robot_id: {name}-01
gateway:
  url: wss://pai-router.shlab.org.cn/gateway
  model: pi05_{name}
  api_key_env: VLA_MAAS_API_KEY
driver:
  kind: {name}
  port: /dev/ttyUSB0
  home_joints: {[0.0] * dof}
cameras:
  front: {{kind: {name}, device: "0"}}
  wrist: {{kind: {name}, device: "1"}}
sensors:
  wrist_ft: {{kind: {name}, port: /dev/ttyUSB1}}
control:
  prefetch_threshold: 20
safety:
  start_mode: dry_run
''',
        "README.md": f'''# {dist}

VLA MaaS robot client plugin for the {name} arm: a driver, a camera and a
sensor, registered as the kind `{name}`.

```bash
pip install -e ".[test]"
python -m pytest -q                       # conformance checks (vla_maas_robot.testing)
robotctl plugins                          # {name} is listed under drivers, cameras and sensors
robotctl selftest --robot robots/{name}.yaml   # same checks on the configured hardware; no gateway
robotctl check    --robot robots/{name}.yaml   # plus the gateway handshake
```

Replace each `# SDK:` line in `{pkg}/` with the vendor call, keeping the rules
in each file's docstring. Delete the camera or sensor module (and its entry
point) if the arm does not need one.
''',
    }


def write(out: str | Path, name: str, dof: int = 6, force: bool = False) -> list[Path]:
    root = Path(out)
    content = files(name, dof)
    existing = [root / rel for rel in content if (root / rel).exists()]
    if existing and not force:
        raise FileExistsError(f"{existing[0]} exists (use --force to overwrite)")
    written = []
    for rel, text in content.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        written.append(path)
    return written

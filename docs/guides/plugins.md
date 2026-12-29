---
title: "Build drivers, cameras and sensors"
description: "Connect your own component classes through Python objects, registration, or installed plugins."
---

A client integration has three component interfaces: `RobotDriver` for state and commands, `Camera` for RGB frames, and `Sensor` for other readings. They live on the robot PC and may wrap your existing vendor SDKs. You can implement them in your own package without changing MaaS-client or importing gateway or model-engine code.

## Start with an in-memory driver

Try the interface with this simulated two-joint driver before connecting a vendor SDK. The example runs without opening or controlling a device.

```python
import time
import numpy as np
from vla_maas_robot import Robot, RobotDriver, RobotState, make_spec, register_driver


class DemoDriver(RobotDriver):
    def __init__(self):
        self._q = np.zeros(2)
        self.spec = make_spec(
            "demo", 2,
            joint_limits=[[-1.0, 1.0], [-1.0, 1.0]],
            max_joint_vel=0.2,
            has_eef_pose=False,
            has_gripper=False,
        )

    def connect(self):
        pass

    def read_state(self):
        return RobotState(t=time.monotonic(), joint_pos=self._q.copy(), joint_vel=np.zeros_like(self._q))

    def command(self, cmd):
        self._q = np.asarray(cmd.target).copy()

    def hold(self):
        pass

    def home(self):
        self._q[:] = 0.0

    def close(self):
        pass


register_driver("demo", DemoDriver)
with Robot("demo-01", driver={"kind": "demo"}) as robot:
    print(robot.snapshot()["state"].joint_pos)
```

The final line prints two zero joint positions. No gateway is needed for a local snapshot. A real driver must report actual limits and supported modes. Return monotonic timestamps and use radians, metres and seconds. Accept absolute targets through `command`. End-effector poses use XYZ plus quaternion XYZW. Convert reported poses and commanded targets in your driver when the model and hardware use different frames. Gripper readings use the driver's declared raw range; the adapter performs protocol normalization.

The built-in handshake advertises `joint_pos` and `joint_vel`. If your driver cannot supply joint velocity, choose a route that does not require it or build an accurate declaration with `PolicyClient`. Do not substitute a constant velocity for a real measurement. Set `has_eef_pose` and `has_gripper` to reflect the hardware. For multiple grippers, set `gripper_channels=N` and use a length-`N` NumPy vector in `RobotState.gripper` and `Command.gripper`, in the same order for readings and targets. All channels share the driver's raw range and the configured gripper calibration.

`command` must return within one control tick. Run any faster vendor control loop behind that method. `hold`, `home`, and `close` must implement the actual hardware behavior; the simulated methods above are just stubs. For a function-based SDK, `FunctionDriver(spec, read_state, command, hold=None, home=None, connect=None, close=None)` supplies the same interface. Give it a hold implementation for your hardware. Its fallback commands the current joint positions, which can be inappropriate for some robots.

## Cameras and sensors from functions

```python
import time
import numpy as np
from vla_maas_robot import FunctionCamera, FunctionSensor, Robot


def grab():
    time.sleep(1.0 / 30.0)
    return np.zeros((224, 224, 3), dtype=np.uint8)


with Robot(
    "mock-components",
    driver={"kind": "mock"},
    cameras={"side": FunctionCamera(grab)},
    sensors={
        "wrist_ft": FunctionSensor(
            lambda: {"force": np.zeros(3, dtype=np.float32)},
            channels={"force": (3,)},
            rate_hz=100.0,
        )
    },
) as robot:
    reading = robot.snapshot()
    print(reading["images"]["side"][1].shape)
    print(reading["sensors"]["wrist_ft"][1]["force"])
```

This example also uses only synthetic data. A camera's `grab()` returns the next RGB `uint8[H,W,3]` frame; a sensor's `sample()` returns named arrays. Subclasses can implement optional `open` and `release` methods, or supply those callables to the wrappers. The base classes run each component on its own thread. Call `read()` to get its latest result with a timestamp. See [camera preparation](cameras.md) and [sensor contracts](sensors.md).

## Make a kind available in another process

Runtime registration affects only the current Python process. For `robotctl` or another application, install a package that declares entry points. If the driver above is saved as `maas_demo/driver.py`, its registration can be:

```toml
[project.entry-points."vla_maas_robot.drivers"]
demo = "maas_demo.driver:DemoDriver"
```

Camera and sensor packages use `vla_maas_robot.cameras` and `vla_maas_robot.sensors`. A robot file can alternatively name a class directly with `kind: maas_demo.driver:DemoDriver`. Other component keys become constructor keyword arguments, except for camera `crop`, which the client handles.

The client looks up components in this order: runtime registrations, built-ins, installed entry points, then direct import paths. `robotctl plugins` lists discoverable names and origins. Built-in names do not prove that their optional vendor SDK is installed.

Generate a starter package with all three component types, a robot file and conformance tests:

```bash
robotctl scaffold --name myarm --dof 6 --out maas-myarm
python -m pip install -e 'maas-myarm[test]'
cd maas-myarm
python -m pytest -q
```

The generated tests pass on simulated stubs. Replace the marked SDK calls, retain meaningful limits and units, and run [component checks](testing.md) before proceeding to [robot integration](robot-integration.md). Passing stub tests does not verify real hardware.

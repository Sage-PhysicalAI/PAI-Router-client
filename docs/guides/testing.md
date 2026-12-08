---
title: "Test an integration"
description: "Check component interfaces and rehearse the complete client path before using hardware or a hosted model."
---

Start with mock components so that mistakes cannot reach hardware. Check the component interfaces, then run a local mock session before checking a hosted contract.

## Check the component interfaces

`vla_maas_robot.testing` returns lists of `Result` objects containing `check`, `ok`, and `detail`. `assert_ok(results)` raises `ConformanceError` with failed checks. The helpers can be used in tests or a small diagnostic program:

```python
from vla_maas_robot.cameras import MockCamera
from vla_maas_robot.drivers.mock import MockDriver
from vla_maas_robot.sensors import MockSensor
from vla_maas_robot.testing import (
    assert_ok, check_camera, check_driver, check_sensor,
)

checks = {
    "driver": check_driver(MockDriver()),
    "camera": check_camera(MockCamera()),
    "sensor": check_sensor(MockSensor(channels={"force": [3]})),
}
for name, results in checks.items():
    assert_ok(results)
    print(name, "checks passed")
```

This example creates and closes simulated components. When you test your own classes, the checks open whatever devices those classes use.

| Helper | Checks and default options |
| --- | --- |
| `check_spec(spec)` | Joint/velocity dimensions, supported modes, limits, gripper range, native rate |
| `check_driver(driver, *, command=False, reads=5, control_hz=30.0)` | Connect/read/close, first-state fields and limits, increasing timestamps |
| `check_camera(camera, *, frames=5, timeout_s=5.0)` | Start/read/stop, RGB array layout, distinct frame timestamps |
| `check_sensor(sensor, *, samples=5, timeout_s=5.0)` | Start/read/stop, finite arrays, declared channel shapes, distinct timestamps |

The default driver check sends no command. `command=True` additionally sends the current joint target where supported and invokes hold, with no Python confirmation prompt. It never calls home. Treat that option as actuator access even when the target is the measured pose. Structural checks cannot prove collision safety, physical calibration, or a reliable torque-hold implementation.

## Test a complete robot file locally

Use the all-mock file from the [configuration reference](../sdk/robot-file.md):

```bash
robotctl selftest --robot mock.yaml
```

`selftest` needs no gateway. It reports each configured component and returns a nonzero exit status if a check fails. It opens the components in the file, so a file for a real arm causes it to access hardware. `--command` enables command/hold checks and asks for confirmation unless `--yes` is given. Use the default form while inspecting a new configuration.

## Rehearse the handshake and loop

The Python mock binds an available loopback port and closes when its context ends:

```python
from vla_maas_robot import Robot
from vla_maas_robot.testing import MockGateway

with MockGateway(images={"front": [224, 224]}) as gateway:
    with Robot(
        "mock-test-01",
        driver={"kind": "mock", "dof": 6},
        cameras={"front": {"kind": "mock", "width": 224, "height": 224}},
        gateway=gateway.url,
        model="mock",
    ) as robot:
        summary = robot.run_episode("hold", max_steps=30, mode="dry_run")
    assert summary["ticks"] == 30
    assert summary["commands_sent"] == 0
    assert summary["inferences"] > 0
    assert summary["stopped"] is None
    assert gateway.received[0]["type"] == "robot_hello"
print("Mock client path passed")
```

`MockGateway(images=None, state=None, space="joint_pos", horizon=10, control_hz=30.0, host="127.0.0.1", port=0, model="mock", api_key=None, sensors=None)` declares required inputs and synthetic output timing. It checks handshake compatibility, required input presence, state shapes, and required sensor shapes and finiteness. It checks image role presence without validating pixels, encoding, or dimensions. When an observation includes the required pose and gripper state, the mock repeats those values in each row of the absolute action chunk. `received` records incoming messages. Optional `api_key` checks the header; `sensors={"wrist_ft": ["force"]}` adds a required sensor channel.

The mock does not implement HTTP catalog endpoints or a trained policy. Its synthetic `server_ms` and local timings do not measure model performance. A mock that repeats the current pose does not establish that it is safe to execute those targets on unverified hardware. Conversion, calibration and driver behavior still matter.

## Progress to hosted and failure checks

Use the catalog to inspect an authorized contract, then `robotctl check` for a configured integration or the [recorded-observation quickstart](../tutorials/maas-101.md) for an inference-only path. Keep all initial episodes explicitly in `dry_run`.

Before executing on hardware, use simulated components to test timeouts, disconnections, invalid targets, service stops and local stops. To test a particular failure, use a test double that produces it; the stock `MockGateway` returns pose targets for valid observations. Confirm what the actual driver does when hold or close is called under the [real-arm procedure](real-arm.md). `dry_run` suppresses normal action commands but can still invoke hold. See [reliability](reliability.md) for recovery checks.

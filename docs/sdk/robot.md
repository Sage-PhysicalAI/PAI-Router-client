---
title: "Robot"
description: "Assemble a driver, cameras and sensors, manage their lifetime, and run policy episodes."
---

Import `Robot` from `vla_maas_robot`. Use it to have the SDK run the local control loop with your driver, cameras, sensors, protocol adapter and safety filter. If your application already builds observations and executes actions, use [`PolicyClient`](policy-client.md).

## Constructor and components

```python
from vla_maas_robot import Robot

robot = Robot(
    "mock-01",
    driver={"kind": "mock", "dof": 6},
    cameras={"front": {"kind": "mock", "width": 224, "height": 224}},
    sensors={"wrist_ft": {"kind": "mock", "channels": {"force": [3]}}},
    gateway="ws://127.0.0.1:9000",
    model="mock",
    request_timeout_s=None,
    control={"prefetch_threshold": 5},
    safety={"start_mode": "dry_run"},
)
```

The constructor creates components without opening hardware or connecting to the gateway. You must pass a `driver`. If omitted, `cameras` and `sensors` are empty maps. Pass an instance of the component's base interface or a configuration dictionary with `kind`. See [plugins](../guides/plugins.md) for how the SDK loads components and how to provide custom classes.

Keyword-only options are `gateway=None`, `model=None`, `api_key=None`, `request_timeout_s=None`, `calibration=None`, `control=None`, and `safety=None`. Calibration, control and safety accept their corresponding configuration object or the dictionaries described in the [robot-file reference](robot-file.md).

Leave `request_timeout_s=None` to use the gateway’s `ready.inference_timeout_s` after each successful `connect()` or `use_model()`. A missing or invalid value gives a 5-second timeout. Set `request_timeout_s` explicitly to use one timeout across all models and handshakes.

When you construct `Robot(...)`, it looks for a nonempty `api_key`, then `VLA_MAAS_API_KEY`, then the key saved by `robotctl login` for that gateway. `Robot.from_config` passes any key resolved from the [robot file](robot-file.md) to the constructor. Gateway and model may be omitted for local hardware inspection; `connect()` requires both. When switching gateways in `connect()`, pass the key for that gateway explicitly or check which key the environment and local store will supply.

## Lifetime and methods

| Method | Behavior |
| --- | --- |
| `Robot.from_config(cfg)` | Builds from a `RobotConfig`, string path, or `Path`; does not open components |
| `open(cameras=True)` | Connects the driver and starts cameras and sensors; returns this robot |
| `close()` | Closes registered connections and components in reverse order |
| `snapshot()` | Returns local `state`, `images`, and `sensors`; sends no inference request |
| `connect(gateway=None, model=None, api_key=None)` | Opens the gateway session and returns `ServerHello`; requires an open robot |
| `use_model(model)` | Uses an already assigned route, connects on first use and switches over the existing gateway connection thereafter; configures and returns `ServerHello` |
| `run_episode(instruction, max_steps=600, mode=None, stop=None)` | Runs one episode and returns a summary dictionary |

Use `with robot:` to close the components even if your program raises an exception. `open(cameras=False)` skips both cameras and sensors. To inspect just the driver, call `robot.driver.read_state()`. Start all configured components before calling `snapshot()`, which reads them all. A snapshot's state is a `RobotState`; its image and sensor values are `(timestamp, reading)` tuples.

Open the robot with `open()` before calling `run_episode`, which calls `connect()` if needed. There is no `Robot.run()` method. The optional `stop` is a `threading.Event`; another thread can set it to request an early stop. The loop checks it at the start of a tick, so it does not interrupt an in-progress tick or the first inference wait. See [interruption behavior](../guides/control-loop.md).

## Using assigned models between episodes

Call `use_model(model)` between episodes when Baigong has already assigned their routes. It handles the handshake and configures the requested images, sensors and action format inside the SDK; it does not run the planner or score models. The first call opens the gateway connection, so a preceding `connect()` is optional.

```python
# robot is configured; model_a and model_b are route names already assigned by Baigong.
with robot:
    robot.use_model(model_a)
    first = robot.run_episode("pick up the cube", max_steps=400, mode="dry_run")

    robot.use_model(model_b)
    second = robot.run_episode("place the cube in the tray", max_steps=400, mode="dry_run")
```

Both models use the same client-to-Baigong WebSocket. Baigong manages a backend connection cache for that client. Repeated `use_model()` calls, including the same route, negotiate the contract through this connection; they do not create another client connection. Existing `connect()` followed by `run_episode()` remains valid.

Only call `use_model()` after the previous episode finishes. A refused model selection raises an error; stop that subtask instead of executing its instruction on the previous model. A returned episode summary is execution information, not a physical success label; evaluate and report subtask outcomes through `TaskClient.result()` as usual.

Pass the episode summary as `metrics` when reporting a task result. It includes `model_version` from the actual execution handshake, so a route updated after planning is credited to the version that ran. Results without a version are stored as unknown and do not affect a specific version's routing score.

## Complete mock episode

```python
from vla_maas_robot import Robot
from vla_maas_robot.testing import MockGateway

with MockGateway(
    images={"front": [224, 224]},
    sensors={"wrist_ft": ["force"]},
) as gateway:
    with Robot(
        "mock-01",
        driver={"kind": "mock", "dof": 6},
        cameras={"front": {"kind": "mock", "width": 224, "height": 224}},
        sensors={"wrist_ft": {"kind": "mock", "channels": {"force": [3]}}},
        gateway=gateway.url,
        model="mock",
    ) as robot:
        reading = robot.snapshot()
        print("Measured joints:", reading["state"].joint_pos)
        server = robot.connect()
        print("Required sensors:", server.requires.sensors)
        summary = robot.run_episode("hold", max_steps=30, mode="dry_run")
        print("Commands sent:", summary["commands_sent"])
        print("Stopped:", summary["stopped"])
```

This example uses synthetic data, and the mock returns targets that hold the current pose. If the episode completes normally, the summary reports zero commands sent and no early stop. See the [testing guide](../guides/testing.md) for what this example verifies.

## Modes, validation and scope

`mode=None` uses `safety.start_mode`, initially `dry_run`. Always specify `mode="dry_run"` for an initial test. `slow` and `live` can move real hardware, and this Python API does not ask for operator confirmation.

The adapter converts gripper units, applies any configured single-arm pose calibration, resizes requested images, and checks action space, absolute mode, arm dimensions and finite action values before the safety filter. The filter enforces the configured limits. You still need to verify collision safety, calibration, driver behavior and suitability for the task. In `dry_run`, the loop skips normal `driver.command` calls but can still call `driver.hold` on errors, stale data or stopped episodes.

The wrapper supports one gripper as a scalar, or several as a vector when the driver sets `RobotSpec.gripper_channels`. A dual arm can use a single joint vector with two gripper channels, as in the Quanta X1 Pro driver. The wrapper handles at most one seven-element end-effector pose and has no interface for mobile-base state or commands. For those additional fields, use the [lower-level messages](messages.md) with your own controller.

The returned summary includes ticks, inferences, commands sent, underruns, holds, dropped rows, timing, frame-skew warnings, `stopped`, `mode`, and safety clamp counts. Interpret them with the [control-loop guide](../guides/control-loop.md).

---
title: "Prepare sensor readings"
description: "Declare named sensor channels, send shaped float arrays, and validate the assigned input contract."
---

Check which inputs your gateway requests before connecting sensors. Use sensor inputs for the non-camera measurements in that model contract, such as force, torque or tactile readings. Installing an SDK with sensor support does not enable sensors on an existing route. The example uses synthetic data and does not correspond to a published model that uses sensors.

## Separate capabilities from readings

`RobotHello.sensors` describes what the robot can send: sensor name → channel name → shape. For example, `{"wrist_ft": {"force": [3], "torque": [3]}}` declares two vector channels. Names match `^[a-z][a-z0-9_]{0,31}$`; use positive integer dimensions and one-element arrays for scalar channels.

`server.requires.sensors` names the channels the model reads, such as `{"wrist_ft": ["force"]}`. It does not prescribe a shape or provide a measurement. Send arrays under `obs.sensors` with the shapes the robot declared. Supply finite float32 values in the units, axis order, calibration, and timing agreed for the assigned contract. For example, force may be in newtons and torque in newton-metres; a channel name alone does not establish those conventions.

Send only the requested channels. The high-level [Robot API](../sdk/robot.md) handles that selection for configured sensors; a custom application using `PolicyClient.request()` constructs the map itself. Omit `sensors` when the model requests none. Sensor channels are model inputs; standard state fields and action spaces retain their existing meanings.

## Validate a synthetic observation locally

Run this program to check message construction without connecting or commanding hardware. Use the synthetic arrays as written unless your actual contract requests these inputs and you have validated measurements.

```python
import time

import numpy as np
from vla_maas_protocol import (
    Provides, Requirements, RobotHello, ServerHello,
    compatibility_problems, obs_problems,
)

hello = RobotHello(
    robot_id="example-robot",
    embodiment="example_arm",
    dof=6,
    images=["front", "side_2"],
    state=["joint_pos", "gripper"],
    action_spaces=["joint_pos"],
    sensors={"wrist_ft": {"force": [3], "torque": [3]}},
)
server = ServerHello(
    model="example_sensor_policy",
    requires=Requirements(
        images={"front": [224, 224], "side_2": [96, 128]},
        state=["joint_pos", "gripper"],
        sensors={"wrist_ft": ["force"]},
    ),
    provides=Provides(
        space="joint_pos", fields=["joint_pos", "gripper"],
        horizon=4, control_hz=10.0,
    ),
)
observation = {
    "type": "obs",
    "seq": 0,
    "t": time.monotonic(),
    "episode_id": "synthetic-example",
    "instruction": "inspect the scene",
    "images": {
        "front": np.zeros((224, 224, 3), dtype=np.uint8),
        "side_2": np.zeros((96, 128, 3), dtype=np.uint8),
    },
    "state": {
        "joint_pos": np.zeros(6, dtype=np.float32),
        "gripper": np.array([0.5], dtype=np.float32),
    },
    "sensors": {"wrist_ft": {"force": np.zeros(3, dtype=np.float32)}},
}
problems = compatibility_problems(server, hello)
problems += obs_problems(
    observation, server.requires, hello.dof, hello.field_dims, hello.sensors
)
if problems:
    raise ValueError("; ".join(problems))
print("Synthetic declaration and observation passed the protocol checks.")
```

The fifth `obs_problems()` argument enables comparison with declared sensor shapes. The helper also checks required sensor presence and finite values. Check sensor calibration, finite state values, valid images and capture age separately. Validate device output before sending: nonnumeric sensor values can raise conversion exceptions.

## Connect the measurement source

For the high-level client, configure sensors in a [robot file](../sdk/robot-file.md) or pass sensor objects to `Robot`. The background reader timestamps samples as it receives them. The adapter sends the readings without those per-sensor timestamps, and the control loop does not check sensor age. Check age and synchronization locally, using device capture times where available. See [plugins](plugins.md) for your own sensor implementation and [local checks](testing.md) for testing it before connecting.

Existing sensorless contracts keep working with the updated client. A sensor-requiring contract needs an SDK and gateway supporting these fields; see [session negotiation](../api/session.md).

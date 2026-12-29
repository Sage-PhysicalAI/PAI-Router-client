---
title: "Prepare robot state"
description: "Use measured state, SI units, normalized grippers, and explicit coordinate frames."
---

Build state from current measured values. Do not substitute your last commanded target for the measured pose: tracking error, a held object, or a blocked joint can make them differ. Send all fields listed by the session's `requires.state`.

The current client supports separate [sensor readings](sensors.md). Send force,
torque and custom channels under `obs.sensors`. The set of `state` fields is fixed.

| Field | Width | Convention |
| --- | --- | --- |
| `joint_pos` | `dof` | Joint positions in radians |
| `joint_vel` | `dof` | Joint velocities in radians per second |
| `eef_pose` | 7 | XYZ in metres and quaternion x, y, z, w in the [model’s coordinate frame](../models/compatibility.md) |
| `bimanual_eef_pose` | 14 | Two poses in the same format, left then right |
| `gripper` | 1 by default | Normalized opening per channel: 0 closed, 1 open |
| `base_pose` | 3 | X and Y in meters, yaw in radians; world or odometry frame |

The protocol uses a normalized gripper opening instead of a width in meters.
If you build observations for `PolicyClient`, map the physical reading to
`[0, 1]` yourself. A `RobotDriver` returns raw device values in
`RobotState.gripper`, within `RobotSpec.gripper_range`; `RobotAdapter` performs
the normalization. Do not normalize those driver readings twice. For a driver
with several gripper channels, set `RobotSpec.gripper_channels` and return a
one-dimensional array in the agreed channel order. The adapter declares the
width in `RobotHello.field_dims["gripper"]`; an application using `PolicyClient`
directly must declare it itself.

## Validate before sending

Put numeric measurements in one-dimensional arrays with the expected width and check that their values are finite. This example is for a robot with six joints and one gripper:

```python
import numpy as np

joint_pos = np.asarray(measured_joint_rad, dtype=np.float32)
gripper = np.asarray([measured_open_fraction], dtype=np.float32)
assert joint_pos.shape == (6,)
assert np.isfinite(joint_pos).all()
assert gripper.shape == (1,) and 0 <= gripper[0] <= 1
```

The measured variables come from your driver. Other robots must use their own declared `dof` and channel layout.

Check the quaternion order for `eef_pose`: the identity rotation is `[0, 0, 0, 1]`. If the driver reports Euler angles or an axis and angle, convert them before filling the protocol field. Check whether the driver reports the pose of the flange or the tool center point. The model contract and your controller must use the same reference point.

Send absolute joint positions in radians on the wire. If a device reports degrees, encoder counts or normalized values, convert those readings before building the observation. The service maps standard measurements to the model's internal representation and returns absolute action targets. Validate a recorded sample and its predicted targets before moving on to [the control loop](control-loop.md).

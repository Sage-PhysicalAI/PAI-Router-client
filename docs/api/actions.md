---
title: "Read action responses"
description: "Reference for absolute target arrays, observation correlation, timing, and stop responses."
---

The reply to an observation can be `actions`, `stop`, or `error`. Always inspect `type` before reading an `actions` field. `PolicyClient` raises an exception for `error` and returns `stop` as a dictionary.

The standard action response has this structure:

```python
{
    "type": "actions",
    "seq": 17,
    "t_obs": 1234.567,
    "space": "joint_pos",
    "mode": "absolute",
    "control_hz": 30.0,
    "server_ms": 84.2,
    "actions": {
        "joint_pos": joint_targets,
        "gripper": gripper_targets,
    },
}
```

The example shows joint targets. Check the route's `provides` contract for the fields it returns. `seq` and `t_obs` echo the observation's sequence number and monotonic timestamp, respectively. `server_ms` measures gateway translation and the wait for the backend, which includes inference. It excludes network transit time between the robot and gateway. You cannot use it to isolate model inference time.

## Target fields

| Field | Shape | Meaning |
| --- | --- | --- |
| `joint_pos` | `[H, dof]` | Absolute joint positions, radians |
| `eef_pose` | `[H, 7]` | Absolute XYZ in metres and quaternion x, y, z, w in the [model’s coordinate frame](../models/compatibility.md) |
| `bimanual_eef_pose` | `[H, 14]` | Two absolute poses per row, left then right |
| `gripper` | `[H, channels]` | Normalized opening, 0 closed to 1 open |
| `base_pose` | `[H, 3]` | Absolute world/odometry X, Y in meters and yaw in radians |

`H` is the actual number of returned rows. The wire arrays contain 32-bit floats. Use the returned arrays to determine how many rows to validate and schedule. The advertised horizon is metadata. Gripper channels default to one and can be declared with `field_dims`. `space` is the arm action space, `joint_pos`, `eef_pose` or `bimanual_eef_pose`. The contract can also include extra fields. A robot receiving mobile-base actions must advertise that capability through `action_fields`.

Rows with the same index across target fields refer to the same time. Row `i` is due `i / control_hz` seconds after `t_obs`. `mode` is always `absolute`, so do not accumulate model deltas again. Before executing the targets, check their shapes, make sure the values are finite and within local physical limits, and confirm the targets are still fresh.

## Stop handling

A stop response is:

```python
{"type": "stop", "reason": "..."}
```

The reply contains no action chunk. Clear the queued targets, apply the robot's local hold behavior through its controller, and end the episode. The service sends the stop once and leaves the session open. Another observation could return actions, so wait for a deliberate local restart before sending any more. A stop arrives only in response to an observation. It cannot serve as a separate emergency-stop channel or guarantee an immediate hardware stop. Your local emergency stop remains independent of service communication. See [the control-loop guide](../guides/control-loop.md) for scheduling and interruption decisions.

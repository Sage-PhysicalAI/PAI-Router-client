---
title: "Describe a bimanual robot"
description: "Declare joint order, gripper channel widths, and optional mobile-base actions explicitly."
---

Use the standard protocol fields for a bimanual observation. The model contract determines the width and order of each field.

The examples below show which protocol fields to send when your application runs its own controller. The high-level [Robot wrapper](../sdk/robot.md) can also handle multiple gripper channels if the driver declares `RobotSpec.gripper_channels` and reads and accepts arrays of that width. The built-in `quanta_x1_pro` driver does this. The wrapper exposes a single end-effector pose and has no interface for reading or commanding a mobile base. For a mobile-base contract, implement the full layout in your application.

This example uses two six-joint arms with one gripper channel each. In `joint_pos[12]`, the left arm comes before the right. The same order applies to `gripper[2]`. Confirm both conventions with your assigned route.

## Declare widths and capabilities

```python
from vla_maas_protocol import RobotHello

hello = RobotHello(
    robot_id="YOUR_ASSIGNED_ROBOT_ID",
    embodiment="YOUR_ASSIGNED_BIMANUAL_EMBODIMENT",
    dof=12,
    images=["front", "wrist_left", "wrist_right"],
    state=["joint_pos", "gripper"],
    action_spaces=["joint_pos"],
    field_dims={"gripper": 2},
    action_fields=["gripper"],
)
```

Use the camera roles and image sizes returned for your model and embodiment. The roles above are examples. Set `field_dims["gripper"]` to the total number of channels. For two grippers with two independent channels each, set the width to 4 instead of 2. Of these fields, only `gripper` has a configurable width. `eef_pose` always has seven values; `field_dims` cannot expand it to two poses.

Additional cameras can use [custom roles](../guides/cameras.md) when the assigned gateway contract requests them. Send other measurements as [named sensor inputs](../guides/sensors.md). These inputs do not add state or action fields.

## Build measured state

```python
import numpy as np

state = {
    "joint_pos": np.concatenate([left_joint_rad, right_joint_rad]).astype(np.float32),
    "gripper": np.asarray([left_open_fraction, right_open_fraction], dtype=np.float32),
}
```

Fill in the variables with measurements from your driver. Check joint order and signs for each arm separately before inspecting predictions for both arms together. In this example, the returned `joint_pos` has shape `[H,12]` and `gripper` has shape `[H,2]`. Use the same agreed order and control timeline to split the targets.

## Add a mobile base only when supported

`action_fields` lists extra action capabilities, separately from the arm's `action_spaces`. If the contract returns `base_pose`, include `"base_pose"` in `action_fields`. With two grippers, the list in this example becomes `["gripper", "base_pose"]`. Include measured `base_pose[3]` if required: world or odometry X and Y in metres plus yaw in radians. Returned base targets are absolute.

Declare mobile-base capability only if your controller can execute those targets. Confirm the left/right order separately from the gripper width. Inspect responses to recorded observations before executing any dual-arm or mobile-base targets and follow [the control-loop guide](../guides/control-loop.md).

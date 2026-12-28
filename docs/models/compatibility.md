---
title: "Check compatibility"
description: "Match cameras, sensor channels, state fields, action capabilities, and robot semantics before inference."
---

A successful handshake confirms that your declared capabilities match the model contract. Check separately that the dimensions you declared match the robot and that your measured values follow the model's physical conventions.

## Check the declared interface

Check each requirement for the selected model and embodiment against what your robot can provide.

| Model declares | Robot must provide |
| --- | --- |
| `requires.images` | Every listed camera role |
| `requires.dof`, `requires.field_dims.gripper` when present | Exact joint count and gripper channel count |
| `requires.state` | Every listed state field at the correct width |
| `requires.sensors`, when present | Every listed sensor and channel, with declared reading shapes |
| `provides.space` | A supported entry in `action_spaces` |
| Extra action fields | Capability to execute the advertised fields |

For fixed joint fields, the gateway derives `requires.dof` from the card's `dim`. With `dim: any`, the joint width comes from the driver declaration. A pose-only contract can also omit the joint count. Gripper channels are counted separately.

For `eef_pose` or `bimanual_eef_pose`, read the model's documentation before using pose targets. Its optional `io.pose_frame` note describes the reference frame. For example, `arm_base` uses each arm’s own base, `robot_base` uses a shared robot base, and `same_as_input` means each target uses the frame of its corresponding observation. The robot type card and handshake do not carry or compare frame names.

Drivers handle the hardware conventions. Piper converts millimetre and angle units, ARX and RoboAPI reorder quaternions, and the Quanta pose driver checks each arm's native neutral frame. In a custom driver, convert feedback into the model’s coordinates and map targets back into the device’s coordinates. Send poses and gripper channels left before right. Verify any required calibration and IK separately.

Compare the robot’s declarations with its embodiment card, if available. Configure the cameras and sensors installed on each device. For a read-only gripper set `gripper_writable=False` on the driver’s `RobotSpec`.

For example, a single arm might declare:

```python
from vla_maas_protocol import RobotHello

hello = RobotHello(
    robot_id="YOUR_ASSIGNED_ROBOT_ID",
    embodiment="piper",
    dof=6,
    images=["front", "wrist"],
    state=["joint_pos", "gripper"],
    action_spaces=["joint_pos"],
)
```

Use this declaration only if it matches your hardware and assigned contract. Declare only the cameras and action capabilities your robot has.

Custom camera roles and sensor names follow `^[a-z][a-z0-9_]{0,31}$`. Declare the shapes your sensors produce, for example `sensors={"wrist_ft": {"force": [3]}}`. The model requests channels with `requires.sensors={"wrist_ft": ["force"]}`. Check each observation against those declared shapes with [the protocol helpers](../sdk/messages.md). Sensors supply model inputs and do not introduce extra action spaces or arbitrary state fields.

Check the contract from your assigned gateway to see which inputs the route supports. Updating the SDK preserves compatibility with contracts that do not use sensors. If the route requires sensors, both the client and the gateway must support them. See [session negotiation](../api/session.md) and the [sensor guide](../guides/sensors.md).

## Check physical meaning

Verify joint ordering and sign, camera viewpoint and preprocessing, task instruction wording, gripper normalization, and any end-effector frame conventions. For sensors, check the units, axes, calibration, channel order, and sample timing against the assigned model contract. `eef_pose` uses the agreed frame and an `xyzw` quaternion. A mobile base uses world or odometry coordinates. Make sure your controller interprets absolute targets the way the service defines them.

For multiple gripper channels, explicitly set `field_dims`; for mobile-base targets, explicitly include `base_pose` in `action_fields`. See [the bimanual example](../examples/bimanual.md).

If the gateway finds a capability or identity mismatch after `server_hello`, check `ProtocolError.problems` for the details. The service closes the connection with code `4400`. Fix the declaration or select the correct route. For earlier HTTP rejections and other connection closures, see [errors and close codes](../api/errors.md). If the handshake succeeds but the targets look wrong, inspect responses to recorded observations only. Use [troubleshooting](../troubleshooting.md) to check your conventions before attempting to execute the targets.

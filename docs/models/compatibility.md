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
| `requires.state` | Every listed state field at the correct width |
| `requires.sensors`, when present | Every listed sensor and channel, with declared reading shapes |
| `provides.space` | A supported entry in `action_spaces` |
| Extra action fields | Capability to execute the advertised fields |

If an embodiment card is available, check it for `dof`, supported action spaces, state fields, `field_dims`, and `action_fields`. The card may also describe camera roles and sensor layouts. Robots of the same embodiment can have different cameras and sensors, so declare the devices on the robot you are connecting. Query model details with the intended `embodiment` so any embodiment-specific requirements are selected before connecting.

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

Verify joint ordering and sign, camera viewpoint and preprocessing, task instruction wording, gripper normalization, and any end-effector frame conventions. For sensors, check the units, axes, calibration, channel order, and sample timing against the assigned model contract. `eef_pose` uses robot-base coordinates and an `xyzw` quaternion. A mobile base uses world or odometry coordinates. Make sure your controller interprets absolute targets the way the service defines them.

For multiple gripper channels, explicitly set `field_dims`; for mobile-base targets, explicitly include `base_pose` in `action_fields`. See [the bimanual example](../examples/bimanual.md).

If the gateway finds a capability or identity mismatch after `server_hello`, check `ProtocolError.problems` for the details. The service closes the connection with code `4400`. Fix the declaration or select the correct route. For earlier HTTP rejections and other connection closures, see [errors and close codes](../api/errors.md). If the handshake succeeds but the targets look wrong, inspect responses to recorded observations only. Use [troubleshooting](../troubleshooting.md) to check your conventions before attempting to execute the targets.

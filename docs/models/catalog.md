---
title: "Choose a model"
description: "Read your authorized catalog and select the correct model and embodiment contract."
---

Choose a route whose input and output contract and intended task fit your robot application. The model family name alone does not tell you where to place cameras, how to order joints and gripper channels, or which training conditions the robot needs to match.

The catalog is specific to your API key. After [verifying service access](../access.md), list visible routes with the same saved login:

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

The CLI summary shows route IDs and names. Use the detail command below to see `act` and the input and output contract.

## Read a catalog entry

Each catalog API entry includes an `id`, a `display_name`, and an `act` flag. Pass the `id` as the `model` argument to `PolicyClient`. `act: true` identifies a route with the standard inference interface. You still need to check whether the route is available and fits your task. Skip `act: false` routes when using `PolicyClient`.

Compare `requires` and `provides` with your robot’s capabilities. `client_sdk` describes the integration.

Inspect a route’s requirements

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

The API key determines route visibility. A public model card's `support_embodieds` records previous integrations. Other robot types can use an authorized route if their capabilities match. The handshake checks this contract.

## Inspect the contract

Inspect the camera roles and sizes (`[height, width]` or `any`) in `requires.images`, the fields in `requires.state` and the action contract in `provides`.

If the contract includes `requires.sensors`, it lists the required sensors and
channels. The gateway and route must both support any custom camera roles or
sensors you use. Updating the client alone does not add those inputs to a hosted
model. See [sensor inputs](../guides/sensors.md).

The detail response may include a model card with descriptions and client hints. Save the route ID and contract revision so you can reproduce the integration. The advertised horizon is metadata and can be provisional. Read the session contract from `server_hello` and count rows in the returned arrays.

### Choosing a GPT-6.3 configuration

Both configurations use `size: any`. Views may have different resolutions up to 1,166,400 pixels per image. Both return one action step per call at a control rate of 5 Hz. Use the route ID authorized for your organization.

| Example route | Cameras | State and action |
| --- | --- | --- |
| `gpt63_single_arm` | `front`, `wrist` | 7D `eef_pose` and one gripper channel |
| `gpt63_dual_arm` | `front`, `wrist_left`, `wrist_right` | 14D `bimanual_eef_pose` and two gripper channels, left first |

Both configurations use `io.pose_frame: same_as_input`. Each target uses the same frame as the corresponding observation. The controller must execute pose targets. If the driver accepts only joint positions, implement and validate inverse kinematics on the device first. Check [compatibility](compatibility.md) before sending observations.

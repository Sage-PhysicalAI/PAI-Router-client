---
title: "Open an inference session"
description: "Authenticate the WebSocket and exchange model and robot capabilities."
---

Use this endpoint to open a standard inference session:

```text
wss://YOUR_SUPPLIED_SERVICE_HOST/v1/robot/<model>/act?robot_id=<id>&embodiment=<embodiment>
```

Fill in the placeholders with the host, model route, robot ID, and embodiment for your integration. The required `robot_id` must be 1–64 characters long and use only ASCII letters, digits, dots, underscores, or hyphens. Set `embodiment` to the robot type ID. Model route identifiers use letters, digits, dots, underscores, and hyphens.

Include `Authorization: Api-Key YOUR_API_KEY` in the WebSocket upgrade request. The gateway authenticates the connection before you send inference messages. Keep the key out of observations and the query string.

## Handshake sequence

1. The service sends `server_hello` with `protocol`, `model`, `requires`, and `provides`.
2. Send `robot_hello` with your robot's actual capabilities and `protocol: "maas-robot/2"`.
3. Wait for `ready` before sending observations.

The robot ID in `robot_hello` must equal the URL's `robot_id`. If an embodiment appears in the URL, it must match the handshake as well. If the declaration is incompatible, the gateway sends an `error` and closes with code `4400`. Send the declaration promptly after receiving the contract. A timeout or transport failure can close the connection without a binary error.

If you implement the wire protocol directly, use these message formats with the values for your route and robot.

```python
# service -> robot
{
    "type": "server_hello",
    "protocol": "maas-robot/2",
    "model": "example_route",
    "requires": {"images": {"front": [224, 224]}, "state": ["joint_pos", "gripper"]},
    "provides": {
        "space": "joint_pos", "fields": ["joint_pos", "gripper"],
        "horizon": 10, "control_hz": 30.0,
    },
}
# robot -> service
{
    "type": "robot_hello",
    "protocol": "maas-robot/2",
    "robot_id": "example_robot",
    "embodiment": "example_embodiment",
    "dof": 6,
    "images": ["front"],
    "state": ["joint_pos", "gripper"],
    "action_spaces": ["joint_pos"],
    "image_encodings": ["raw"],
    "field_dims": {"gripper": 1},
    "action_fields": ["gripper"],
}
```

If your robot reports or executes poses, verify the [coordinate conventions](../models/compatibility.md) in your driver. The handshake checks capabilities only.

A ready message has this shape:

```python
{
    "type": "ready",
    "session_id": "...",
    "inference_timeout_s": 5,
    # Optional metadata may also be present:
    "revision": "...",
    "card_rev": "...",
    "checkpoint": "...",
    "model_type": "...",
}
```

Retain known metadata for diagnostics and ignore unknown keys. Some optional values may be `null`.

The gateway sends `inference_timeout_s` in seconds for the selected model. An explicit gateway `request_timeout_s` takes precedence. Otherwise routes tagged `llm` or `cloud_api` default to 30 seconds and all others default to 5 seconds. The SDK accepts a number greater than 0 and at most 300. A missing or invalid value falls back to 5 seconds. An explicit client `request_timeout_s` overrides this value locally.

## Negotiate optional inputs

`requires.images` lists camera roles and requested sizes; `requires.state` lists standard state fields. If the contract calls for sensors, `requires.sensors` lists the requested channels for each sensor. The robot declares channel shapes in `robot_hello.sensors`. These sensor inputs do not change the available action spaces. See [message helpers](../sdk/messages.md) and [sensor readings](../guides/sensors.md).

`PolicyClient.connect()` advertises all configured camera roles, including custom ones. Your robot must provide every requested role. Extra roles and the order of cameras do not affect matching. `PolicyClient.request()` sends only the images and history requested by the active model.

The client offers only sensors named in `requires.sensors`, each with its declared channel layout. The high-level `Robot` wrapper sends only the requested channels in observations. Applications using `PolicyClient.request()` build their own observation maps.

Check the contract from your assigned gateway to see whether the hosted route accepts custom camera roles or sensors. SDK support alone does not tell you what the route accepts.

## Framing and lifetime

Each binary WebSocket frame contains one MessagePack map. Use [the array encoding](../sdk/messages.md#encode-images-and-frames) for pixel and numeric arrays when building frames outside Python. After the handshake, send one message and wait for one response. The current Python SDK handles requests one at a time. Do not pipeline observations or send a reset while waiting for a reply.

A robot ID can have one active session. For a tenant key, this limit applies within that tenant. A duplicate connection closes with `4409` if the gateway admits it past the access and quota checks. A connection failure or closure is not a hardware stop signal. The local controller is responsible for the robot's verified stop and hold behavior.

To request a policy reset, send `reset`. To record the outcome of the session's current episode, send `episode_result` with a Boolean `success`. Both requests usually get the reply shown on the last line:

```python
{"type": "reset"}
{"type": "episode_result", "success": True}
{"type": "ok"}
```

A reset acknowledgement indicates that the backend replied. Whether there is policy state to clear and whether a reset is supported depend on the route. These messages do not home a robot or move actuators. See [SDK methods](../sdk/policy-client.md) for automatic handshake handling and [errors](errors.md) for failure codes.

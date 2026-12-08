---
title: "Message types and helpers"
description: "Build handshake messages and observations with the protocol package."
---

The `vla_maas_protocol` package supplies handshake dataclasses, compatibility helpers, image utilities, and the binary codec. Observations and action responses remain dictionaries because they carry NumPy arrays.

## Declare robot capabilities

```python
from vla_maas_protocol import RobotHello

hello = RobotHello(
    robot_id="YOUR_ASSIGNED_ROBOT_ID",
    embodiment="YOUR_EMBODIMENT",
    dof=actual_dof,
    images=available_roles,
    state=available_state_fields,
    action_spaces=supported_action_spaces,
    image_encodings=["raw"],
    field_dims={},
    action_fields=["gripper"],
    sensors={},
)
```

Fill in the variables for your robot and the contract you were assigned. Required arguments are `robot_id`, `embodiment`, `dof`, `images`, `state`, and `action_spaces`. Defaults are `image_encodings=["raw"]`, `field_dims={}`, `action_fields=["gripper"]`, `sensors={}`, and `protocol="maas-robot/1"`.

`hello.to_wire()` creates the dictionary including `type: "robot_hello"` and omits `sensors` when empty. `RobotHello.from_wire(msg)` parses a handshake; `hello.problems()` checks the declaration. `hello.dim(field)` resolves a standard field's width. `hello.sensor_shape(name, channel)` returns a declared channel shape as a tuple, or `None` when absent.

Camera roles include the standard names and custom names matching `^[a-z][a-z0-9_]{0,31}$`. Sensor and channel names use that same pattern. Declare sensor layouts as `sensors={"wrist_ft": {"force": [3], "torque": [3]}}`, using positive integer dimensions. The declaration describes what the robot can send. Put the readings themselves in `obs.sensors`.

## Read the server requirements

`ServerHello` contains `model`, `requires: Requirements`, `provides: Provides`, and `protocol`. `Requirements` has `images` (role to `[height, width]`), `state` (standard field names), and optional `sensors` (sensor name to requested channel names). For example, `Requirements(sensors={"wrist_ft": ["force"]})` requests the `force` channel with the shape declared by the robot.

`Requirements.to_wire()` omits empty sensor requirements. `Requirements.from_wire(msg)` and `ServerHello.from_wire(msg)` tolerate unknown requirement and provision keys. Parsing alone cannot verify every value or tell you whether the hardware is compatible. Check your gateway's handshake to see whether the route uses custom cameras or sensors. The SDK helpers can describe these inputs even if the deployed service does not use them.

## Validate the declared contract

```python
from vla_maas_protocol import compatibility_problems, obs_problems

problems = compatibility_problems(server, hello)
problems += obs_problems(
    observation, server.requires, hello.dof, hello.field_dims, hello.sensors
)
if problems:
    raise ValueError("; ".join(problems))
```

`compatibility_problems()` checks the robot declaration, required cameras, state fields and sensor channels, supported action space, and extra action capabilities. `obs_problems()` checks that required images and sensor channels are present, that state vectors have the right width, and that sensor values are finite. Pass the declared sensor shapes as the fifth argument if you want it to compare shapes.

Your application still needs to check image format, finite state values, sensor calibration, timing, collision safety and suitability for the task. Send float32 sensor arrays with finite values and the declared shape. Nonnumeric values can raise a conversion exception. See the [complete synthetic sensor example](../guides/sensors.md) and [observation reference](../api/observations.md).

## Encode images and frames {#encode-images-and-frames}

`resize_with_pad(image, height, width)` letterboxes an image. `encode_jpeg(image, quality=90)` returns a map containing JPEG bytes. Use `decode_image(value)` to get pixels from a raw array or a JPEG map. JPEG support requires Pillow.

For a custom transport, send one MessagePack map per binary WebSocket frame. Use MessagePack **string** keys for message fields (such as `type`, `state`, and camera roles). Each NumPy-style array is a nested map whose four keys use the MessagePack **binary** type. Here is the structure in Python notation:

```python
{
    b"__ndarray__": True,
    b"data": b"\x00\x00\x80\x3f",  # one little-endian float32 value: 1.0
    b"dtype": "<f4",
    b"shape": [1],
}
```

Use contiguous row-major bytes for `data` without Base64 encoding. Set `dtype` to the matching NumPy dtype string, such as `|u1` for raw RGB bytes or `<f4` for little-endian 32-bit floats. `shape` is a list of dimensions. The JPEG map uses ordinary string keys `enc` and `data`, and a binary JPEG payload.

In Python, `packb(obj)` returns MessagePack bytes and `unpackb(data)` decodes them with NumPy support. `packb()` rejects object, complex, and structured NumPy dtypes. Decoded arrays can be read-only views of the message bytes; call `.copy()` if you need to modify one. Pass message dictionaries directly to `request()`; `PolicyClient` encodes them for you.

A service error raises `ProtocolError`. Check its `code` and `problems` for details. A `stop` arrives as a normal response, so handle it in your application. See [errors](../api/errors.md) and [observations](../api/observations.md).

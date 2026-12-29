---
title: "Send observations"
description: "Reference for image, state, sensor, instruction, identity, and timing fields in an obs frame."
---

After `ready`, send the observation as a single MessagePack map. If you use `PolicyClient`, pass the dictionary to `request()` and let the SDK encode it.

```python
observation = {
    "type": "obs",
    "seq": 17,
    "t": observation_time,
    "episode_id": episode_id,
    "instruction": "pick up the red cube",
    "images": images_by_role,
    "state": measured_state,
}
reply = client.request(observation)
```

Fill in these values from your application. Use the current session contract to determine which fields and array shapes to send.

## Fields

| Field | Meaning |
| --- | --- |
| `type` | Exactly `"obs"` |
| `seq` | Application sequence identifier, echoed by an `actions` response |
| `t` | Robot-side monotonic time in seconds, echoed as `t_obs` |
| `episode_id` | Your episode identifier for correlation |
| `instruction` | Task instruction string |
| `images` | Map from required camera roles to raw arrays or JPEG byte maps |
| `state` | Map from required protocol field names to numeric vectors |
| `sensors` | Required when the session requests sensors: sensor name → channel name → array of the declared shape |
| `extra` | Optional extension map; no general customer behavior is defined here |

We recommend using a monotonically increasing integer within an application session for `seq`. The service echoes the value but does not enforce ordering or remove duplicate observations. `seq` is not an idempotency key.

Use the same monotonic clock for `t` and for scheduling, such as `time.monotonic()`. This value is not a Unix timestamp, so do not compare it to the service's wall clock. If camera frames and robot state come from slightly different times, track their ages separately for diagnostics.

## Image and state values

A raw image is `uint8[H, W, 3]` in RGB order. A JPEG value is `{"enc": "jpeg", "data": jpeg_bytes}`. Prepare each camera at the `[H, W]` requested in `server_hello`, using the route’s agreed preprocessing. The gateway may resize an image that arrives at a different size. You still need to check that the image matches the training view. Each required state value is a one-dimensional vector, with units and widths described in [robot state](../guides/state.md). For `any` preserve native resolution up to 1,166,400 pixels per frame.

The service checks for required images and correct state widths. It can also reject an observation it fails to convert. In your application, verify that state values are finite, images use the right format, samples are synchronized, and measurements follow the agreed physical conventions. Missing required fields and wrong state widths yield `bad_obs`. Correct shapes do not prove that an observation represents the intended scene. See [camera preparation](../guides/cameras.md) and the [recorded example](../examples/recorded-observation.md).

## Sensor readings

For a session that requests sensors, add readings under `sensors`. For example, a robot declaring `RobotHello.sensors={"wrist_ft": {"force": [3], "torque": [3]}}` can satisfy `server.requires.sensors={"wrist_ft": ["force"]}` with:

```python
observation["sensors"] = {
    "wrist_ft": {"force": np.asarray(measured_force, dtype=np.float32)},
}
```

In the example, `np` is NumPy. Supply three measured values in `measured_force`, using the units and axis order agreed for your contract. In the handshake, shape lists describe the arrays. In the observation, send the numeric arrays themselves. Send the requested channels and omit `sensors` when the model requests none. Sensor inputs do not add fields to `state` or to returned actions.

Gateways that support sensors check that required channels are present, match the declared shapes, and contain finite values. A missing channel, shape mismatch, or nonfinite reading produces `bad_obs`. Malformed nonnumeric values may instead cause a conversion exception or connection failure. Validate readings locally before sending. A correctly shaped array still needs the agreed units, calibration, and capture timing.

Check the contract from your assigned gateway to see whether your route accepts sensor readings. [Prepare sensor readings](../guides/sensors.md) shows how to validate readings locally. It does not identify a live model that accepts sensors.

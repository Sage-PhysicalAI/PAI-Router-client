---
title: "Troubleshooting"
description: "Diagnose access, contract, observation, latency, and target-convention problems in order."
---

Check the connection and contract before troubleshooting physical behavior. Keep execution disabled while investigating unexpected targets.

## The SDK does not install or import

Follow the [MaaS-client installation guide](installation.md) to install both
packages from the same client download or checkout. Check that you are in the folder
containing `packages/` and that your Python environment is active.
`python -m pip show vla-maas-protocol vla-maas-robot` should identify both 0.2.0
packages. Include the Git revision when reporting a source installation.

## The catalog or session rejects access

Start with [service access](access.md): check the service origin, then use `robotctl whoami` and `robotctl models` to check the key and choose a route with `act: true`. A `404` on `whoami` can mean an older gateway or an incorrect base URL. If the CLI reports a different identity than expected, check whether `VLA_MAAS_API_KEY` is overriding the saved login.

`PolicyClient.connect()` raises `GatewayRefused` for a rejected HTTP upgrade. Inspect `.status` and `.message`: `401` can mean a missing or invalid key or a robot-key binding mismatch; `403` can mean a tenant restriction; `429` indicates quota; `503` can mean the route or gateway is not ready. For phase-specific handling, see [errors and close codes](api/errors.md).

## The connection closes with 4400, 4401 or 4409

For `4400`, inspect `ProtocolError.problems`: common causes are missing camera roles, unsupported action space, an embodiment mismatch, or inconsistent robot IDs between URL and handshake. Do not add a capability that the robot cannot provide.

If the route requires sensors, compare the required sensor and channel names
with your declaration. Use a Python client that supports the sensor fields.
Older packages may lack them even though the wire protocol is still
`maas-robot/1`.

If you see `4401`, the gateway can no longer use the tenant credential. End the episode and fix access before reconnecting. If you see `4409`, another session in the same scope already uses that robot identity. Close that session before reconnecting. Do not run two control processes for one physical robot.

## An observation gets bad_obs

Compare every required field with `server.requires`. State vectors are one-dimensional; a `[1,dof]` batch does not match `[dof]`. Check multichannel gripper declarations, image roles, raw RGB array shape and dtype, and JPEG byte encoding. Then inspect numeric values and frame conventions. See [observations](api/observations.md).

Sensor readings must contain the required channels with the declared array
shapes and finite numeric values. Use one-element arrays for scalar channels,
not scalar values. The assigned model must request the custom role, even if its name is valid. See [sensor inputs](guides/sensors.md).

## Targets have valid shapes but look wrong

Check joint order and units, RGB versus BGR, wrist camera assignment, crop versus padding, gripper normalization, quaternion `xyzw` order, and the end-effector reference point. Returned targets are absolute; applying them as deltas can create large motion. The handshake can pass even when these conventions differ.

## Calls are slow or time out

Compare `last_rtt_ms` with `last_server_ms`. Also check image size, time spent encoding JPEGs and how old the frames are when you send them. Check that blocking capture or inference work does not stall your application's controller or event loop. The client is serial and does not automatically retry. After a timeout, close the uncertain connection and recover with a fresh session and observation; see [reliability](guides/reliability.md).

When you report the issue, include the SDK release, model ID, embodiment, session ID, optional ready revision metadata, sequence, error/close code, timings, and relevant array shapes. Provide a minimal recorded sample only through your agreed support channel. Never include an API key.

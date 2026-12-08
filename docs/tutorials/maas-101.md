---
title: "Baigong 101: your first API call"
description: "Use your Baigong endpoint and API key to send one observation and read the action response."
---

Use `PolicyClient` to send one observation to Baigong: saved camera images and robot state, plus a task instruction. Then read the returned targets. You’ll need the service endpoint and API key you received, plus access to a route that accepts your observation. If inference succeeds, the service returns an action chunk: a sequence of targets a robot could follow. You can read them without a robot, GPU, or the Baigong server repository.

## 1. Install the Client

Follow the [installation guide](../installation.md) using your client download or checkout. Keep the same Python environment active throughout the tutorial.

## 2. Sign in and find your routes

Use the HTTPS or WSS base address you received, including the port if given. Leave off paths such as `/v1/models` and `/act`.

```bash
export MAAS_GATEWAY='https://YOUR_SUPPLIED_SERVICE_HOST'
robotctl login --gateway "$MAAS_GATEWAY"
robotctl whoami --gateway "$MAAS_GATEWAY" --json
robotctl models --gateway "$MAAS_GATEWAY"
```

Paste the API key at the prompt. The terminal won’t echo it. If `VLA_MAAS_API_KEY` is set, the CLI uses that instead. Read the key identity and any bound `robot_id` in the `whoami` result. The `models` command lists the routes this key can see. These commands don’t send images. If the identity check fails, see [service access](../access.md) for older gateways and key errors.

## 3. Choose a route and observation {#choose-a-route}

In the same terminal, set the exact route ID from the list and the bound `robot_id` from `whoami`. For an unbound key, use the robot ID assigned to your integration or a test ID the service allows.

```bash
export MAAS_MODEL='YOUR_MODEL_ROUTE_ID'
export MAAS_ROBOT_ID='YOUR_ROBOT_ID'
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" --embodiment piper
```

Use the sample below only with a route your service has designated for it. In the catalog details, check for `act: true` and the six-joint Piper requirements: 224×224 RGB images from `front` and `wrist`, `joint_pos` and `gripper` state, no required sensors, and `joint_pos` and `gripper` outputs. A `native.action` mode of `delta` describes the underlying policy; the standard `/act` reply gives you absolute targets.

If your key has no route designated for the sample, ask for a compatible route or [use recorded data that matches your route](../examples/recorded-observation.md). Don’t send the sample to another route. See [compatibility](../models/compatibility.md) and [`PolicyClient`](../sdk/policy-client.md) for other sets of requirements.

## 4. Send your first observation

Download [recorded_observation.py](pathname:///examples/recorded_observation.py) and [demo_observation.npz](pathname:///examples/demo_observation.npz) into one folder, then change to it in the same terminal. The NPZ file contains synthetic camera images and state for the designated demo route. The script sends the request to your service endpoint. It uses your saved login unless you’ve set a key in the environment.

```bash
python recorded_observation.py --observation demo_observation.npz --instruction 'inspect the demo observation' --send
```

With `--send`, the script opens an authenticated WebSocket session, checks the agreed requirements, and sends one observation. Leave out `--send` to check the file locally. The script closes the connection when it’s done.

## 5. Read the result

If the service replies with `actions`, the script prints the session ID, request timing, and the shape and first row of each target array. Here, `joint_pos` has shape `[H, 6]` and `gripper` has shape `[H, 1]`, where `H` is the number of targets the service returned. The script reports a `stop` reply separately. If the service rejects the connection or the requested capabilities, see [troubleshooting](../troubleshooting.md).

A successful call shows that the service accepted your observation and returned targets. The script reads those targets without loading a driver or executing them. To try your own data, see [recorded observations](../examples/recorded-observation.md). For details on the connection, see the [API session reference](../api/session.md).

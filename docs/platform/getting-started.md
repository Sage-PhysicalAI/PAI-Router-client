---
title: "Quickstart"
description: "Check the key, pick a route for your robot, and make the first dry_run request from the SDK."
---

This page starts from an existing MaaS-client checkout. You verify the key and find a route that matches your robot. If your organization has a compatible `mock` route, the simulated arm can send observations to the organization gateway and receive actions without real hardware.

## 1. Prepare the key and gateway address

Sign in to [Access setup](https://pai-router.shlab.org.cn/setup), select the current organization, and open **API settings** to get the gateway address. An existing key works as is; copy a new key when you create it. Run the next commands in the same Bash terminal and enter the organization gateway address and key when prompted.

```bash
read -r -p 'Organization gateway: ' MAAS_GATEWAY
```

```bash
read -rs -p 'Tenant API key: ' VLA_MAAS_API_KEY
```

```bash
export VLA_MAAS_API_KEY
```

## 2. Install MaaS-client

Run the following commands in the root of the client repository, where `Makefile` and `packages/` live. This install uses Make, uv and Python 3.12. MaaS-client runs on an ordinary CPU machine; `jpeg` scales and encodes images. The ARX X5 vendor driver uses Python 3.11; see [Robot setup](robot-setup.md).

```bash
make install EXTRAS=jpeg
source .venv/bin/activate
robotctl --help
```

## 3. Check identity and the model catalog

```bash
robotctl whoami --gateway "$MAAS_GATEWAY" --json
robotctl models --gateway "$MAAS_GATEWAY"
```

Check `tenant`, `status` and `robot_id`. If the key is bound to a robot, use the returned `robot_id` in the configuration. If it is not bound, pick a separate ID for the test robot. The default catalog lists the standard `/act` routes this key can use. Add `--all` to include native OpenPI routes.

## 4. Pick a route for the simulated arm

Inspect a candidate route from the previous step. This example uses `pi05_mock`. Substitute a route ID from your list.

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model pi05_mock
```

The default simulated arm provides `front` and `wrist` views, six joint positions and one gripper channel. It accepts joint position and gripper commands. Compare these capabilities with `requires` and `provides`, then verify the handshake with `robotctl check` below.

- **You found a matching route.** Enter the route ID from the start of the row and the robot ID confirmed in the previous step, then generate the configuration.
- **No matching route.** Run `make demo` in the repository root to check local send/receive as described in [Hardware-free testing](../guides/testing.md). To verify live actions, give the service operator the organization, robot type and task, and confirm the authorized route and a matching sample observation. The client repository's `docs/tutorials/maas-101.md` includes a recorded six-axis Piper observation and a single-frame script for the Piper contract it specifies.

```bash
read -r -p 'Matching mock route ID: ' MAAS_MODEL
```

```bash
read -r -p 'Robot ID: ' MAAS_ROBOT_ID
```

```bash
ROBOT_YAML="robots/$MAAS_ROBOT_ID.yaml"
robotctl init --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" \
  --robot-id "$MAAS_ROBOT_ID" --driver mock --mock-cameras \
  --out "$ROBOT_YAML" --check-model
```

To configure by hand, run `mkdir -p robots`, copy `packages/vla-maas-robot/robots/mock.yaml` to `"$ROBOT_YAML"`, and fill in the same `gateway.url`, `gateway.model` and `robot_id`.

## 5. Handshake and receive actions

Open [Live view](live-view.md) for the current organization first. Then run the following commands to check local detection, the live handshake and the action reply.

```bash
robotctl selftest --robot "$ROBOT_YAML"
robotctl check --robot "$ROBOT_YAML"
robotctl run --robot "$ROBOT_YAML" --instruction "hold current pose" \
  --mode dry_run --max-steps 60
```

## 6. Read the result

| What to confirm | Where to look |
| --- | --- |
| The gateway accepts the robot type and model route | `check` prints the handshake, including the session ID and model revision. |
| The model returns actions | `inferences` in the `run` summary is greater than 0. One run can contain several inferences. |
| Actions are sent to the driver | `commands_sent` counts regular action commands sent to the driver. `dry_run` only translates and filters, so this stays 0. |
| The episode is complete | `success` records the episode verdict. `null` means no verdict was provided. |

For example, one local SDK demo summary reported `ticks=60`, `inferences=12`, and `commands_sent=0`. For a live run, check request counts on **Usage** for the key, route and UTC date. The images in the live window come from the most recent uploaded observation. Input and action fields are in [API reference](api.md); latency and troubleshooting steps are in [Troubleshooting](troubleshooting.md).

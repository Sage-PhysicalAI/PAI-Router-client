---
title: "Troubleshooting"
description: "Diagnose connection, handshake, session, backend, and latency problems in order."
---

Note the time, time zone, robot ID, model route and the exact terminal error first. After a connection succeeds, the `session_id` in `ready` helps the platform administrator locate the session.

## Connection and authentication

Open Bash on the robot PC and use the gateway and key from [Quickstart](getting-started.md). The following commands check identity over the same gateway's HTTP(S) address.

```bash
MAAS_GATEWAY_HTTP="${MAAS_GATEWAY/#ws/http}"
curl -i -H "Authorization: Api-Key $VLA_MAAS_API_KEY" "${MAAS_GATEWAY_HTTP%/}/v1/whoami"
robotctl models --gateway "$MAAS_GATEWAY" --all
```

| Symptom | How to judge and handle it |
| --- | --- |
| TLS error or connection timeout | Check the host, port, scheme, certificate and the robot's network. A `whoami` request without a key returning HTTP 401 means the gateway replied. |
| 401 | Use the authenticated `whoami` to check the credential and organization. If `/act` is rejected, keep the error body and check the bound ID and route. |
| 403 | If the model details return `key not valid for this model`, check the key's model allow list. On connect, check the tenant state and bound `robot_id` in the body. |
| 404 | Check the route ID and the catalog's `act` field. A route that only offers the native protocol should connect to `/openpi`. |
| 429 | Check **Quotas and settings** and **Usage**. If concurrency is full, check with the owner which sessions are occupied; if the monthly quota is exhausted, contact the platform administrator. |

## Handshake failure (4400)

Filter the current key's routes by the robot type the driver declares. Enter the robot type in the same terminal, for example `mock`.

```bash
read -r -p 'Robot type ID: ' MAAS_EMBODIMENT
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --embodiment "$MAAS_EMBODIMENT"
```

`no /act model route …` means the key's filter returned nothing, even when the exit code is 0. You can run a local test as described in [Hardware-free testing](../guides/testing.md), or ask the service operator to confirm an authorized route for that robot type.

4400 appears during contract validation. Fix the configuration according to `error.problems`, then reconnect. If the terminal says `model needs camera 'wrist'`, check the wrist camera role and the actual capture device. If it says `model outputs 'eef_pose', robot accepts ['joint_pos']`, choose a route the driver supports, or a verified adapter. Also check the DOF, state width and required sensor channels.

## Duplicate session (4409)

The same `robot_id` already has an active session. Check with the owner which process is running, end the original session and reconnect. Use a separate ID for each robot.

## Backend unreachable (1011) or no capacity (1013)

1011 means the connection to the model backend failed. 1013 can come from gateway draining, insufficient backend capacity, or a session quota. Check capacity and quota, reconnect with backoff for transient failures, and if it persists, send the time and error body to the platform.

## High latency or underruns

| Terminal summary | What to look at |
| --- | --- |
| `rtt_p50_ms`, `rtt_p99_ms` | Typical and tail round-trip time for the whole client request. |
| `server_p50_ms` | Server time for gateway translation and waiting for the backend, including queueing and model processing. |
| `network_p50_ms` | Median of each round trip minus that request's server time; an estimate of network and client overhead. |
| `dropped_rows`, `underruns` | The former counts expired rows, the latter counts cycles with no target to execute. Compare with the actual row count, rate and prefetch threshold. |
| `late_tick_pct`, `frame_skew_warnings` | Share of late control cycles and image time-skew warnings. Check the local driver, capture and clocks. |

If network overhead is high, check the link, proxies and bandwidth, keep the model card's image size, roles and crop, and adjust JPEG quality for the encoding the route supports. If server time stays high, ask the platform to check queueing and the model backend.

## Wrong action direction or magnitude

At a known pose and scene, check the measured device state, each camera role's image, the first reply row's targets and units, and the local driver mapping in that order. Use `dry_run` to inspect `safety.clamped`, and check directions and gripper range against the device calibration. If the model card definition is wrong, ask the service operator to fix it. See [Action fields and timing](api.md) and [Safety and modes](../guides/safety.md).

## When to contact the platform

Contact the platform administrator who delivered the gateway and key for tenant state, authorized routes, action contracts, backend capacity or quotas. Include the organization, gateway, route, robot ID, key ID, time and time zone, command, run mode and a redacted error. Add the session ID if a session exists. Replace secrets in logs with `[redacted]` before sending.

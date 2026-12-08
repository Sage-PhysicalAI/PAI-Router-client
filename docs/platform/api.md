---
title: "API reference"
description: "Baigong data plane HTTP and WebSocket endpoints, authentication, error codes, and quotas."
---

## Addresses and authentication

Sign in to **Access setup → API settings** with your console account to get the current organization's gateway address. HTTP queries use the gateway's HTTP(S) base URL; inference sessions use the WS(S) address of the same gateway. Keep the gateway host, port and path prefix.

Run the following command in the Bash terminal from [Quickstart](getting-started.md). It converts the gateway address you entered into an HTTP(S) base for the `curl` calls on this page.

```bash
MAAS_GATEWAY_HTTP="${MAAS_GATEWAY/#ws/http}"
MAAS_GATEWAY_HTTP="${MAAS_GATEWAY_HTTP%/}"
```

Access the data plane with a tenant API key. The examples use `Authorization: Api-Key …`; the same tenant key also works as `Authorization: Bearer …`.

## HTTP endpoints

### Current identity

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/whoami"
```

Returns the key type, tenant, bound `robot_id` and available models.

### Model catalog

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/models"
```

Each model contains:

| Field | Meaning |
| --- | --- |
| `id` | Route name; use it when connecting to `/act` or `/openpi` |
| `checkpoint`, `model_type` | Labels for the current route |
| `revision` | Current model revision; changes after an online replacement |
| `card`, `card_rev` | Model card and contract revision |
| `embodiments` | Supported robot types; empty means no restriction |
| `act` | Whether the standard `/act` interface is available |
| `backends`, `backends_up` | Backend count and healthy backend count |

Take the route `id` from the list. In Bash, run `read -r -p 'Route ID: ' MAAS_MODEL` before opening the details. In the list, `card` is an identifier; in the details it is the model-card object.

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/models/$MAAS_MODEL"
```

Returns the model card, required camera roles and state fields, plus the action space, horizon and `control_hz` that `/act` provides.

Filter by robot type with `/v1/models?embodiment=piper`. HTTP 200 with an empty list means this key has no match for that filter; querying a nonexistent route ID can return 404. The CLI lists standard routes by default; `robotctl models --gateway "$MAAS_GATEWAY" --all` also lists native routes.

### Embodiment catalog

```bash
curl -H "Authorization: Api-Key $VLA_MAAS_API_KEY" \
  "$MAAS_GATEWAY_HTTP/v1/embodiments"
```

An embodiment card describes the DOF, executable action space, reportable state, camera roles and the robot-side SDK.

## Standard robot protocol (`/act`)

```text
wss://gw.baigong.shlab.org.cn/v1/robot/<model>/act?robot_id=<id>[&embodiment=<type>]
```

After connecting:

1. The gateway sends `server_hello`, describing the contract the model needs and provides.
2. The robot sends `robot_hello`, declaring DOF, cameras, state, action space and sensors.
3. If compatible, the gateway returns `ready` with `session_id`, `revision`, `checkpoint`, `model_type` and `card_rev`.
4. The client sends one `obs` frame and handles `actions`, `stop` or `error` according to the reply `type`.
5. `reset` resets a stateful model; `episode_result` reports the episode verdict.

### What goes into one frame

Read `server_hello.requires`. Put images from the same moment, by role, into **one** `obs.images` object. Each role binds to a real camera; raw RGB images use `uint8[height,width,3]` and follow the model's view, orientation, crop and size requirements. `state` only needs the measured fields the model asks for. These are two route contract examples; the handshake for the current request is authoritative.

| Route example | `requires.images` roles and size (height × width) | `requires.state` |
| --- | --- | --- |
| Dream-1 · `dream1_arx_lift2` | `front`, `wrist_left`, `wrist_right`, each 224 × 224 | `joint_pos`, `gripper` |
| FR3 · `pokeaurora_fr3` | `wrist`, 360 × 640 | `eef_pose`, `gripper` |

The Python snippet below shows the fields for an established FR3 session. The three arrays come from local devices. The SDK does MessagePack encoding. Dream-1's three images go into `images` under the roles in the table; native keys such as `video.overhead` are mapped by the gateway. If the handshake also requires sensors, fill the requested channels into `sensors`.

```python
obs = {
    "type": "obs", "seq": seq, "t": observation_time, "episode_id": episode_id,
    "instruction": instruction,
    "images": {"wrist": wrist_rgb},
    "state": {"eef_pose": measured_pose, "gripper": measured_opening},
}
reply = client.request(obs)
```

### How to read the reply

When you receive `actions`, match `seq` and `t_obs` against the observation's sequence and monotonic clock time `t`. Read `space`, `mode`, `control_hz` and the **actual row count** of each array. One row is one target for one moment. Before executing, check the row counts, valid values, device limits and age.

| Reply example | Arrays | Meaning |
| --- | --- | --- |
| Six-axis local test gateway, 30 Hz | `joint_pos (10,6)`, `gripper (10,1)` | Each row gives six absolute joint angles (rad) and one opening. Row 2 corresponds to `t_obs + 1/30 s`. |
| FR3 live single frame, 30 Hz, synthetic input | `eef_pose (40,7)`, `gripper (40,1)` | Each row is an absolute pose in the base frame (xyz meters, quaternion xyzw) and an opening (0 closed, 1 open). This run verified the action reply. |

On `stop`, clear pending targets, hold and end the episode. On `error`, record the reason; programs using `PolicyClient` handle the reply as an exception. Simulation-specific actions follow their route contract.

The in-site [protocol](../api/session.md) gives the handshake sequence and fields. The client repository's `packages/vla-maas-protocol/spec/robot_protocol.md` is the protocol specification, and `docs/sdk/policy-client.md` has a single-frame call reference. For a live run, check the latest observations in [Live view](live-view.md).

## Native OpenPI (`/openpi`)

```text
wss://gw.baigong.shlab.org.cn/v1/robot/<model>/openpi
```

Native OpenPI clients use this address. The gateway selects a backend per session and forwards frames unchanged. Exchange data according to the native client, authentication, observation keys and action columns that the route provides.

## Error codes

HTTP upgrade or regular requests:

| Status | Meaning |
| --- | --- |
| 400 | Missing or invalid `robot_id` |
| 401 | Missing key, or invalid/revoked key |
| 403 | Tenant disabled, model not in the allow list, or the key is bound to another `robot_id` |
| 404 | Model does not exist, or has no `/act` adapter |
| 429 | Concurrent session or monthly request quota exhausted |
| 503 | Gateway draining, or the route has no available backend |

WebSocket close codes:

| Close code | Meaning |
| --- | --- |
| 4400 | Robot and model card are incompatible; `error.problems` lists the reasons |
| 4401 | Key revoked or tenant disabled during the session |
| 4409 | Another session already exists for the same `robot_id` |
| 1008 | Key expired or permission withdrawn during session setup |
| 1011 | Model backend unreachable |
| 1013 | Gateway draining, no backend capacity, or the session setup hit a quota |

On 1011 or 1013, check the backend, capacity or quota first, and reconnect with backoff for transient failures. On 4400, check the robot type, DOF, cameras and action space against `error.problems`, fix the configuration and reconnect. See [Troubleshooting](troubleshooting.md).

## Quotas and concurrency

Tenants and keys can configure:

- the maximum number of concurrent sessions;
- total monthly requests;
- the number of keys;
- the model list a key may use;
- the `robot_id` bound to a key.

Quotas are enforced locally at the data plane. Exceeding one returns 429 or close code 1013. Usage is counted by key, model and UTC date.

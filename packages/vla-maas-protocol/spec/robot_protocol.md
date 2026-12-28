# Standard Robot protocol (`maas-robot/2`)

The only interface between a robot and the VLA MaaS. It is language neutral:
any client that speaks WebSocket + MessagePack can implement it. The Python
reference implementation is the `vla-maas-protocol` package; the client is
`vla-maas-robot`.

Robots never see model-specific keys, shapes or normalization. The gateway
translates every frame to and from each model's native format with a
per-model adapter.

## Transport

- `WS /v1/robot/<model>/act?robot_id=<id>` on the gateway (`wss://` on public
  networks; TLS is terminated by a reverse proxy in front of the gateway).
- `Authorization: Api-Key <key>` (or `Bearer <key>`) on the upgrade request.
- Binary frames, one MessagePack map per frame, strictly request/response after
  the handshake: the robot sends one message, the gateway answers one.
- Outer message keys are MessagePack strings. NumPy array maps instead use
  MessagePack **binary** keys, as in the Python notation
  `{b"__ndarray__": True, b"data": data, b"dtype": "<f4", b"shape": [1]}`.
  `data` is a binary value containing C-order bytes. The dtype string specifies
  element type and byte order (here, little-endian float32). The shape is a
  list of dimensions. This is the `openpi-client` convention.

## Units and vocabulary

| Kind | Values |
| --- | --- |
| Camera roles | `front` (main view), `wrist` (single arm), `wrist_left`, `wrist_right` (dual arms), or a custom name matching `^[a-z][a-z0-9_]{0,31}$` (see [Custom cameras and sensors](#custom-cameras-and-sensors)) |
| Sensors | any name matching the same pattern, each with named float channels of fixed shape, e.g. `wrist_ft: {force: [3], torque: [3]}`; SI units (N, N·m, m/s², ...) |
| State / action fields | `joint_pos` (rad, `[dof]`), `joint_vel` (rad/s, `[dof]`), `eef_pose` (`[7]`: xyz in m + quaternion x, y, z, w), `bimanual_eef_pose` (`[14]`: left xyz + xyzw, then right xyz + xyzw, metres and unit quaternions), `gripper` (`[1]` or the width in `field_dims`, 0 closed, 1 open per channel), `base_pose` (`[3]`: x, y in m + yaw in rad, mobile base in the world / odometry frame) |
| Action spaces | `joint_pos`, `eef_pose`, `bimanual_eef_pose`; simulation-only `libero_osc` (see below) |

## Sequence

```text
robot                                   gateway
  | --- WS upgrade (key, robot_id) --->  |   401 bad key, 404 unknown model
  | <-- server_hello ------------------   |
  | --- robot_hello ------------------->  |
  | <-- ready | error + close 4400 -----   |
  | --- obs --------------------------->  |
  | <-- actions | stop | error --------   |
  | --- episode_result | reset -------->  |
  | <-- ok ----------------------------   |
```

### `server_hello` (gateway to robot)

```python
{
    "type": "server_hello",
    "protocol": "maas-robot/2",
    "model": "pi05_piper",
    "requires": {
        "images": {"front": [224, 224], "wrist": [224, 224]},  # role -> [H, W]
        "dof": 6,
        "field_dims": {"gripper": 1},
        "state": ["joint_pos", "gripper"],
        "sensors": {"wrist_ft": ["force"]},                  # optional: sensor -> channels; omitted when none
    },
    "provides": {"space": "joint_pos", "fields": ["joint_pos", "gripper"], "horizon": 50, "control_hz": 30.0},
}
```

For fixed dimensions, resize each image to its requested size before sending.
If all requested roles have the value `"any"`, send the native RGB frames.
Resolutions may differ between cameras. Each raw or JPEG frame must have
positive dimensions with `height * width <= 1080 * 1080`, including frames
in `image_history`. For example, 1280 × 720 fits and 1920 × 1080 exceeds the
limit. Configure a lower capture resolution if needed. Upgrade both client
and gateway before using `"any"`. Mixing fixed sizes with `"any"` is invalid.

When specified, `requires.dof` and `requires.field_dims.gripper` must match
the robot's physical dimensions exactly. A pose-only model can omit `dof`.
Order active joints from base to flange, left arm then right from the robot’s
perspective. Use this order for joint positions, velocities and actions.
Send gripper channels separately, left then right. Drivers convert hardware
units and signs, and model adapters convert any training-specific layout.
A bridge with fixed arm geometry and tool calibration declares `requires.ik_profile`.
Only a driver matching that calibration should set the same `robot_hello.ik_profile`.
The identifier names a calibration agreed with the operator. It cannot be inferred
from the robot name or joint count. Ordinary models and drivers omit it.

A model with `requires.sim_only: true` requires a simulated robot declaring
`simulation: true`.

For `eef_pose` and `bimanual_eef_pose`, the driver handles the reference
frames of reported poses and commanded targets. A model card can describe
its convention in `io.pose_frame`. For example, `same_as_input` means
each target uses the frame of its corresponding observation. This metadata
stays on the model card. The handshake neither checks frame names nor
transforms coordinates. A mobile `base_pose` follows its world or odometry
convention.

### `robot_hello` (robot to gateway)

```python
{
    "type": "robot_hello",
    "protocol": "maas-robot/2",
    "robot_id": "piper-01",
    "embodiment": "piper",
    "dof": 6,
    "images": ["front", "wrist"],
    "state": ["joint_pos", "eef_pose", "gripper"],
    "action_spaces": ["joint_pos", "eef_pose"],
    "image_encodings": ["raw", "jpeg"],
    "field_dims": {},                  # optional: {"gripper": 4} for two two-channel grippers
    "action_fields": ["gripper"],      # optional: extra action fields executed, e.g. ["gripper", "base_pose"]
    "sensors": {"wrist_ft": {"force": [3], "torque": [3]}},   # optional: name -> channel -> shape
}
```

`field_dims` and `action_fields` are additive: a robot that omits them has a
one-channel gripper and executes `gripper` besides its arm field. Every
additional action, including `gripper` and `base_pose`, must be executable.
Declare `action_fields: []` if the robot accepts only arm actions.
The `embodiment` identifies the robot for device configuration checks.
The gateway matches the model using the declared capabilities.

The gateway answers `{"type": "ready", "session_id": ...}` (optionally with
`revision`, `checkpoint` and `model_type`: what serves this session, for the
robot's logs; robots must ignore keys they do not know) or an `error` with
`code: "incompatible"` and the list of `problems`, then closes with 4400.

Every successful handshake returns `ready.inference_timeout_s` for the selected model.
This is a numeric reply timeout in seconds, greater than 0 and at most 300.
Clients should accept older gateways that omit this field. The Python SDK waits
5 seconds per handshake reply, then uses the value from each successful `ready`
message. A missing or invalid value restores the 5-second default. A refused
selection leaves the previous timeout intact. An explicit client `request_timeout_s`
takes precedence on all handshakes and requests.

Compatible means: every required camera role, state field and sensor channel
is offered, and the model's action space is in `action_spaces`. A server accepts its own
protocol major version and the previous one.

### `obs` (robot to gateway)

```python
{
    "type": "obs",
    "seq": 17,
    "t": 1234.567,
    "episode_id": "...",
    "instruction": "pick up the red cube",
    "images": {"front": uint8[224, 224, 3], "wrist": {"enc": "jpeg", "data": b"..."}},
    "state": {"joint_pos": float32[6], "eef_pose": float32[7], "gripper": float32[1]},
    "sensors": {"wrist_ft": {"force": float32[3]}},   # only what requires.sensors asks for
    "extra": {},
}  # optional, passed to the model adapter untouched
```

`t` is the robot's monotonic clock; it is echoed back as `t_obs`.

`sensors` carries the channels named in `requires.sensors`, with the shapes
declared in `robot_hello.sensors`; it is omitted when the model reads no
sensors.

### `actions` (gateway to robot)

```python
{
    "type": "actions",
    "seq": 17,
    "t_obs": 1234.567,
    "space": "joint_pos",
    "mode": "absolute",
    "control_hz": 30.0,
    "server_ms": 84.2,
    "actions": {"joint_pos": float32[50, 6], "gripper": float32[50, 1]},
}
```

Physical-arm targets are always absolute; a model's delta outputs are converted by the
adapter against the observation's state. Row `i` is the target for
`i / control_hz` seconds after the observation. `server_ms` is time spent in the
gateway and model, so `round_trip - server_ms` is network time.

`provides.mode` is additive and defaults to `absolute` when absent. The only
exception is the explicitly opted-in **LIBERO simulator** contract:
`embodiment="libero_panda"`, `action_spaces=["libero_osc"]`, and
`provides={"space": "libero_osc", "fields": ["libero_osc"],
"mode": "normalized_delta", ...}`. Its action frames use the same mode and
carry `actions.libero_osc: float32[H, 7]`: normalized robosuite OSC translation
(3), axis-angle control (3), and gripper controller input (1). These are raw
controller inputs, **not SI poses, joint angles, or normalized gripper openings**.
Each row goes unchanged to one LIBERO `env.step`; the simulator applies it
relative to the state at that step. Neither gateway nor client may accumulate
the chunk into absolute poses, normalize the gripper, or treat it as `joint_pos`.
Physical drivers must reject this capability; an older client that does not
understand this space cannot execute it.

The official OpenPI LIBERO adapter requests `front` and `wrist` images in the
official upright (180-degree-rotated raw LIBERO) orientation, `state.eef_pose` in the `world` frame,
and `sensors.libero.gripper_qpos` with shape `[2]` (raw finger positions in
metres). The adapter forms the native 8D state from position, the official
OpenPI quaternion-to-axis-angle conversion, and both raw finger positions.

### Control messages

| Robot sends | Gateway answers |
| --- | --- |
| `{"type": "reset"}` | `{"type": "ok"}` (forwarded to stateful models) |
| `{"type": "episode_result", "success": true}` | `{"type": "ok"}` (counted in metrics) |

Instead of `actions`, the gateway may answer an `obs` with
`{"type": "stop", "reason": ...}` after an operator stop; the robot must hold
its pose and end the episode. Errors are
`{"type": "error", "code": ..., "message": ..., "problems": [...]}`.

### Task metadata (additive)

At a subtask boundary, a client may send `{"type": "model_select", "model": "route"}`
on an existing `/act` WebSocket. The gateway returns that model's `server_hello`;
the client sends a new `robot_hello` and waits for `ready` before inference.
Every selection rechecks access, health and the current contract, including
selection of the same route. An `error` before `server_hello` rejects the
selection and leaves the previous route active. Transport failures or a
failed handshake require closing the connection. No requests may overlap
this negotiation. Existing fixed-model clients keep the original handshake.

A client driving a long-horizon task through the orchestrator may add
`task_id` and `subtask_id` to any `obs` and to `episode_result`:

```python
{"type": "obs", "seq": 1, ..., "task_id": "task_...", "subtask_id": "s2"}
{"type": "episode_result", "success": true, "task_id": "task_...", "subtask_id": "s2"}
```

The gateway logs these optional fields and ignores them otherwise. The
authoritative subtask result goes to the orchestrator's `/v1/tasks/*` API, not
to this protocol.

## Errors and close codes

The gateway may refuse the upgrade with HTTP 400 (invalid or missing
`robot_id`), 401 (invalid key), 403 (access denied), 404 (unknown route
or missing adapter), 429 (quota or session limit) or 503 (unavailable).
Standard `/act` replies omit per-frame `request_id`. Identify an observation
by `session_id`, `episode_id` and `seq`. Check any error frame before
interpreting the close code.

| Code | Meaning |
| --- | --- |
| 4400 | Invalid, incompatible or timed-out robot handshake |
| 4401 | Key revoked or expired, or tenant suspended |
| 4409 | Another session with the same `robot_id` is connected |
| 1008 | Access denied on recheck after upgrade |
| 1011 | Server cannot continue, e.g. model backend unreachable |
| 1012 | Gateway restarting |
| 1013 | Temporarily unavailable due to quota, session limits, capacity or draining |

## Custom cameras and sensors

- **Custom camera roles.** A robot may name a camera with any role matching
  `^[a-z][a-z0-9_]{0,31}$` besides the standard ones (`side`, `belly`,
  `wrist_left_2`, ...), so a robot can offer as many cameras as it has. A
  model uses a custom role only when its card maps it to a native input;
  `requires.images` then lists it like any standard role. Advertise all
  available camera roles in `robot_hello.images`. Every requested role must
  be present. Order and extras do not affect matching. Send only requested
  views and history in observations. Roles are distinct, so `top` does not
  satisfy `front` and neither side-specific wrist satisfies `wrist`.
- **Sensors.** A robot declares its non-camera sensors in
  `robot_hello.sensors` as `name -> channel -> shape`. A model that reads
  sensors lists the channels it needs in `requires.sensors`; the robot then
  sends exactly those under `obs.sensors`, float32 with the declared shapes.
  `requires.sensors` is left out of `server_hello` when empty, and
  `robot_hello.sensors` when the robot has none.

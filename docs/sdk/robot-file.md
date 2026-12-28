---
title: "Robot configuration file"
description: "Configure client components, calibration, control timing and safety in YAML."
---

[`Robot.from_config(path)`](robot.md) and [`robotctl`](robotctl.md) read the same robot file. Set local components and the gateway route in this YAML file. Configure model checkpoint paths and backend deployment separately.

## A complete mock configuration

Save this as `mock.yaml`. It uses no hardware libraries and needs no API key for the local mock gateway.

```yaml
robot_id: mock-01
gateway:
  url: ws://127.0.0.1:9000
  model: mock
driver:
  kind: mock
  dof: 6
cameras:
  front:
    kind: mock
    width: 224
    height: 224
    fps: 30
sensors:
  wrist_ft:
    kind: mock
    channels: {force: [3], torque: [3]}
    rate_hz: 100
calibration:
  gripper: {raw_range: [0.0, 0.08], invert: false}
control:
  prefetch_threshold: 5
safety:
  start_mode: dry_run
```

`robot_id` and `driver` are required. Gateway, camera, sensor, calibration, control and safety settings have defaults. You can run `selftest` without a gateway. Set the gateway URL and model for `check` and `run`. The loader rejects unknown top-level keys and unknown direct keys in `control`, `safety`, and `calibration`; it does not reject extra keys inside `calibration.gripper` or `calibration.base_frame`. Check the spelling of calibration fields before testing.

## Gateway and component kinds

| Gateway key | Default | Meaning |
| --- | --- | --- |
| `url` | Empty | Service origin; normally HTTPS/WSS for hosted use |
| `model` | Empty | Assigned route ID |
| `api_key` | None | Explicit key; prefer an environment reference |
| `api_key_env` | None | Name of the environment variable containing the key |
| `api_key_file` | None | Private file containing the key; relative paths are resolved from the YAML directory |
| `request_timeout_s` | By route | Each handshake reply has a 5-second timeout. After a successful handshake, the client uses `ready.inference_timeout_s` for the selected model. Missing or invalid values fall back to 5 seconds. An explicit `request_timeout_s` takes precedence for every model and handshake. |

The YAML loader resolves a nonempty `api_key` first, then the variable named by `api_key_env`, then `api_key_file`, then the key stored for `gateway.url` by [`robotctl login`](robotctl.md). If you omit `api_key_env` or its variable is unset, the loader checks the remaining sources. The loader does not look up `VLA_MAAS_API_KEY` by default. To use that variable in commands that read a robot file, set `api_key_env: VLA_MAAS_API_KEY`. If the loader returns no key, `Robot.from_config` can still pick up `VLA_MAAS_API_KEY` through the Python constructor. If you use a key file, put the key on its first nonempty line and make sure the current user can read it. On POSIX, give no permissions to the group or other users (for example, mode `600`). The loader rejects unreadable, empty or overly permissive files. Keep issued keys out of shared YAML files.

`driver.kind`, `cameras.<role>.kind` and `sensors.<name>.kind` select built-in or installed [plugins](../guides/plugins.md). Component-specific keys go to the component's constructor; camera `crop` is handled by the SDK. Built-in drivers are `mock`, `piper`, `arx`, `quanta_x1_pro`, and `quanta_x1_pro_mock`. Built-in cameras are `mock`, `uvc`, `realsense`, and `quanta`. The built-in sensor is `mock`. Newer client revisions also provide the `roboapi` driver and camera kinds described below. See [installation](../installation.md) for optional dependencies.

Camera roles and sensor names follow the [protocol vocabulary](messages.md). Camera `crop: [height, width]` applies a center crop before resizing to the model's requested dimensions. The adapter sends only requested camera roles and sensor channels. See [cameras](../guides/cameras.md) and [sensors](../guides/sensors.md).

For the Quanta X1 Pro, the client source includes `packages/vla-maas-robot/robots/quanta_x1_pro.yaml` for vendor hardware and `quanta_x1_pro_mock.yaml` for an in-process simulation. Both use 12 joints and two gripper channels, left then right, with joint-position actions. The real driver defaults to `motion_enabled: false` and needs the vendor SDK and ROS 2 containers on the robot host; `quanta` cameras select the vendor's `head`, `left_wrist`, or `right_wrist` stream. The mock uses synthetic cameras and no vendor containers. It still needs Pillow if using the sample's JPEG setting. Check the sample route and gateway against your own access and model contract before using either file.

## Test a custom robot with the mock driver

Replace the `driver` block above with the action spaces, state and additional actions from your robot card.

```yaml
driver:
  kind: mock
  embodiment: lab_dual
  dof: 12
  modes: [bimanual_eef_pose]
  state: [bimanual_eef_pose, gripper]
  action_fields: [gripper]
  gripper_channels: 2
```

Use `joint_pos`, `joint_vel` (mock values are zero), `eef_pose`, `bimanual_eef_pose` and `gripper` in `state`. Gripper observation and control are independent. For a read-only gripper, keep `gripper` in `state` and set `action_fields: []`. The mock driver does not support a mobile base. Use pose actions only in `dry_run`.

## RoboAPI {#roboapi}

Use the [RoboAPI client revision](../installation.md#2-install-both-packages-at-the-same-revision). Set `driver.kind: roboapi` and install the RoboAPI adapters for your arm, gripper, and cameras. The FR3 template in your checkout (`packages/vla-maas-robot/robots/fr3.yaml`) includes instructions for filling in the hardware settings. Check the robot identity, route, device settings, and calibration for your own rig before using it. The driver accepts `eef_pose` actions.

| Driver field | Default | Meaning |
| --- | --- | --- |
| `home_pose` | Unset | Required for homing. Use the native flange pose in the arm base frame, as `[x, y, z, qx, qy, qz, qw]` with position in metres. |
| `home_speed_m` | `0.01` | Translation pace for homing, in metres per second. |
| `home_rot_speed` | `0.15` | Rotation pace for homing, in radians per second. |
| `home_gripper` | Unset | Optional normalized gripper opening to apply after the arm reaches home. |

The driver sends a sequence of targets to approach the configured pose. By default it waits up to 120 seconds for the measured pose to come within 5 mm and 3° of the target. If it times out, inspect the rig before retrying. Use the [real-arm guide](../guides/real-arm.md) and get operator approval before homing.

## Calibration

`calibration.gripper.raw_range` gives closed and open values in driver units, defaulting to the driver's range. `invert` defaults to false. The adapter converts between the driver's values and the normalized opening used by the protocol. For a multichannel driver, the same range and inversion apply to every channel.

`calibration.base_frame.xyz` and `.rpy` default to zero triples. They describe the arm base in the standard frame, in metres and roll/pitch/yaw radians. The adapter applies this transform to single-arm `eef_pose` observations and its inverse to targets. For `bimanual_eef_pose`, each driver handles its own per-arm transforms. Use measured calibration and the correct physical tool reference.

## Control defaults

| Key | Default | Effect |
| --- | --- | --- |
| `control_hz` | Model rate | Control ticks per second |
| `execute_steps` | All rows | Maximum rows retained from each chunk |
| `prefetch_threshold` | `10` | Request another chunk when this many rows remain |
| `in_flight` | `1` | Requested concurrency; standard client clamps it to one |
| `blend` / `blend_steps` | `none` / `5` | Optional `linear` transition blending |
| `smoothing` | `1.0` | New-target weight in `(0, 1]`; one disables smoothing |
| `jpeg_quality` | None | JPEG quality instead of raw transmission; needs Pillow |
| `max_frame_skew_ms` | `50.0` | Warn when a camera frame is older than the robot state by more than this many milliseconds |

Use the model's control rate unless you have verified a different timing convention for your integration. Prefetching and smoothing change execution behavior; see the [control loop](../guides/control-loop.md).

## Safety defaults

| Key | Default | Effect |
| --- | --- | --- |
| `start_mode` | `dry_run` | Initial mode unless explicitly overridden |
| `slow_scale` | `0.2` | Scales step limits in slow mode |
| `joint_margin_rad` | `0.05` | Margin inside joint limits |
| `max_joint_step_rad` | Velocity limit / control rate | Maximum joint step per tick |
| `max_eef_step_m` | `0.02` | Maximum Cartesian step per axis per tick |
| `workspace` | None | Optional `x`, `y`, `z` bounds in the driver's base frame |
| `max_violations` | `5` | Consecutive clamped commands that stop an episode |
| `stale_ms` | `300.0` | Missing-target interval before a hold |

`dry_run` skips normal action commands but can still call hold. A robot file can select another start mode, so pass `--mode dry_run` or `mode="dry_run"` explicitly when testing. Only an all-mock file avoids real hardware access.

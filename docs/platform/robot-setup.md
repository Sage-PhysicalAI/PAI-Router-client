---
title: "Robot setup"
description: "Configure the arm, cameras and Baigong client on the robot PC, from hardware detection to the first slow and live runs."
---

Configure the arm, cameras and Baigong client on the robot PC. Start with [Quickstart](getting-started.md), finish the install and identity check, then continue in the same Bash terminal. For a custom robot type, see [Build a driver plugin](../guides/plugins.md).

## 1. Identify the hardware

```bash
robotctl detect
robotctl sdk
```

`detect` enumerates devices from `/dev` and `/sys`. `sdk` shows the vendor SDK and dependency status. Use `selftest` to check actual readings and limits, then `check` to verify the driver connection and the gateway handshake.

## 2. Install the matching driver

These are configuration examples. First check the exact ID, the matching SDK version and the template in the [embodiment catalog](api.md). A model's `client_sdk` can point to a different client stack.

| Robot type | Install and check |
| --- | --- |
| Piper · `piper` | `make install EXTRAS=piper,realsense,uvc,jpeg`; prepare the CAN interface. |
| ARX X5 · `arx` | In a new environment, run `make install PY_VERSION=3.11 EXTRAS=realsense,jpeg`, then follow the [real-arm guide](../guides/real-arm.md) to set up `realarm`, ROS and dual CAN. The bimanual Lift-2 robot type is `arx_lift2`; follow the SDK notes for its route. |
| Simulated arm · `mock` | `make install EXTRAS=jpeg`; see [Hardware-free testing](../guides/testing.md) for a local run. |
| FR3 · `fr3` | Check the robot type card's `sdk.driver` (roboapi), minimum SDK version, system dependencies and template path. If the delivered repository is older than the robot type card requires, ask the service operator for a working version. |

When adding Python dependencies, use the interpreter that runs `robotctl`. For example, in an activated uv environment, run `uv pip install --python "$VIRTUAL_ENV/bin/python"` with the packages the robot type requires.

## 3. Select a model route

This example uses a Piper. List the routes available to your key, then check the inputs and actions of the selected route.

```bash
robotctl whoami --gateway "$MAAS_GATEWAY" --json
robotctl models --gateway "$MAAS_GATEWAY"
```

If a route matches, enter the route ID from the list and the robot ID bound to the key. If the key is not bound, choose a separate ID for the device. If several routes match, ask the service operator about the task, checkpoint and action contract.

```bash
read -r -p 'Piper route ID: ' MAAS_MODEL
```

```bash
read -r -p 'Robot ID: ' MAAS_ROBOT_ID
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

## 4. Generate the robot YAML

**For a custom robot type**, open the models with matching interfaces on its card and copy the selected configuration’s call ID. Download the device template and replace `YOUR_MODEL_ROUTE_ID` in `gateway.model` with that ID. `robotctl init --driver` offers only built-in SDKs. For a custom driver, install its plugin, set `driver.kind` in the template and complete the device settings. Confirm that `RobotSpec.embodiment` matches the robot type ID, then continue with step 5.

Use the following command for the built-in Piper driver.

```bash
ROBOT_YAML="robots/$MAAS_ROBOT_ID.yaml"
robotctl init \
  --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" \
  --robot-id "$MAAS_ROBOT_ID" --driver piper --out "$ROBOT_YAML" \
  --check-model
```

The following excerpt shows the shape of the file. Use the actual address, route, ID and device paths from your machine, and fill in the workspace and gripper ranges from your calibration.

```yaml
robot_id: piper-01

gateway:
  url: wss://pai-router.shlab.org.cn/gateway
  model: pi05_piper
  api_key_env: VLA_MAAS_API_KEY

driver:
  kind: piper

cameras:
  front: {kind: realsense, serial: "..."}
  wrist: {kind: uvc, device: /dev/video2}

safety:
  start_mode: dry_run
  workspace: {x: [0.05, 0.6], y: [-0.4, 0.4], z: [0.02, 0.5]}
```

The SDK's local example uses a six-axis simulated driver and two test cameras, with a local gateway that returns joint targets. These fields come from `packages/vla-maas-robot/robots/mock.yaml` in the client repository.

```yaml
driver: {kind: mock, dof: 6}
cameras:
  front: {kind: mock, width: 320, height: 240, fps: 30}
  wrist: {kind: mock, width: 320, height: 240, fps: 30, seed: 1}
```

For your own devices, the model details' `requires.images` gives the roles and target sizes. If the model requires `wrist`, bind it to the camera serial, device path or simulated capture interface at the wrist. If `init` detects no camera on a real arm, fill in the roles manually. Automatic mock cameras are limited to simulated drivers. Repeated device labels and additional cameras may appear as `extra_1`, `extra_2` and so on. Verify their views before assigning roles. In the local preview, cover or change each camera's view one at a time to check the source, orientation and colors. Two cameras of the same size can still pass the handshake when swapped.

## 5. Check the setup

```bash
robotctl selftest --robot "$ROBOT_YAML"
robotctl check --robot "$ROBOT_YAML"
```

`selftest` reads devices, cameras and sensors. `check` also verifies the gateway handshake and the model card. On 401, check identity first. On 403, check the tenant, bound ID and model permissions. On 4400, fix the mismatched items in the configuration. See [Troubleshooting](troubleshooting.md).

## 6. Start with dry_run

Enter an instruction that the model supports and keep the variable in the terminal for later runs.

```bash
read -r -p 'Task instruction: ' MAAS_TASK
```

```bash
robotctl run --robot "$ROBOT_YAML" --instruction "$MAAS_TASK" --mode dry_run --max-steps 60
```

`inferences` counts the action chunks received; `commands_sent` stays 0 in this mode. Check `safety.clamped` for the number of clamped actions. To verify joint directions, gripper scale and coordinate frames, compare the first action row against device readings at a known pose. See [API reference](api.md) and [Latency and starvation checks](troubleshooting.md).

## 7. Move to slow and live

Confirm that the checkpoint matches the robot type and task, clear the workspace, and keep the hardware emergency stop within reach. Homing moves the arm, so verify that robot type's home pose first. The command below homes once in the same process, then runs a bounded `slow` run. If you already homed with `robotctl home` separately as the device guide describes, omit `--home-first`; ARX X5 uses same-process homing.

```bash
robotctl run --robot "$ROBOT_YAML" --instruction "$MAAS_TASK" --mode slow --home-first --max-steps 60
```

Once the actual motion direction, gripper and timing match the task, switch to `--mode live`. The software safety layer does not replace the hardware emergency stop.

## Multiple robots

Use a separate key for each robot, bound to its own `robot_id`, so you can revoke access and count usage separately. Set `gateway.api_key_env` to the environment variable that holds the key.

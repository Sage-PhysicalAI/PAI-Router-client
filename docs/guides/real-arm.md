---
title: "Bring up a real arm"
description: "Progress from local component checks to an explicitly approved, compatible policy run."
---

Complete the [local mock and component checks](testing.md) and review the [robot integration guide](robot-integration.md) first. Any check with a real driver can access powered hardware when it connects, starts up or cleans up. Neither `dry_run` nor a pose-hold mock establishes hardware safety.

Before any motion, an operator must approve the checkpoint, task, physical conventions, starting pose and limits for this arm. Clear the workspace, verify local hold and shutdown behavior, and keep the hardware emergency stop available. Verify compatibility even if you recognize the model name or the joint count matches.

## 1. Prepare access and the robot PC

Follow [installation](../installation.md) to select the client revision for your hardware. Choose Piper/camera extras as needed; ARX X5 uses CPython 3.11 and its separately installed vendor stack. No model-engine installation is needed on the robot PC.

Use [service access](../access.md) to find the route ID and confirm the robot ID your key can use. Confirm the embodiment, exact checkpoint and approved task for the rig with your integration contact, even if the model is in the catalog or the handshake succeeds. Set the confirmed values:

```bash
export MAAS_GATEWAY='https://YOUR_SUPPLIED_SERVICE_HOST'
export MAAS_MODEL='YOUR_ASSIGNED_MODEL_ID'
export MAAS_ROBOT_ID='YOUR_ASSIGNED_ROBOT_ID'
```

Provide `VLA_MAAS_API_KEY` through your normal secret mechanism. Replace the placeholders with your assigned service details. Keep the key out of shared robot files and source control.

## 2. Inspect hardware and vendor requirements

```bash
robotctl detect
robotctl sdk --driver piper
```

For ARX, use `robotctl sdk --driver arx` instead. Use detection to find candidates, then check the actual CAN interface, camera devices and serial numbers. Piper uses the vendor SDK's `can_activate.sh` procedure for the verified CAN port, normally at 1 Mbps. ARX uses its rig's slcan setup, `bimanual_path`, sourced ROS 2 environment and vendor library paths. Keep using the operator's working launch wrapper so you have the correct paths.

## 3. Generate and review the robot file

The following selects Piper; for an ARX X5 configuration, use `--embodiment arx` and `--driver arx` in the respective commands:

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" --embodiment piper
robotctl init --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL" \
  --robot-id "$MAAS_ROBOT_ID" --driver piper --out robot.yaml --check-model
```

`init` generates a starting file. With `--check-model`, it reports missing camera roles and catalog errors as warnings. It does not apply the contract or fail on those warnings. If detection finds no cameras for a real arm, configure them in the YAML. Use `--mock-cameras` only for simulation. Verify the real devices behind every required role before running the arm. Review camera viewpoints and preprocessing, gripper range, joint order, supported modes, model rate, measured workspace and the approved home target. The Piper and ARX examples use `home_joints`. Confirm `safety.start_mode: dry_run`. For ARX, replace placeholder joint limits with confirmed values. See the [robot-file reference](../sdk/robot-file.md).

## 4. Check components and inference before motion

```bash
robotctl selftest --robot robot.yaml
robotctl check --robot robot.yaml
```

By default, selftest skips command and hold tests. Prepare separately before enabling them with `--command`. `check` opens components and performs the gateway handshake. Neither command displays the image pixels or predictions. Inspect the reported checkpoint and revision against the operator-approved contract.

Run this Python sample with Pillow installed to inspect one observation and its predicted targets from the reviewed file. Get approval to open the configured devices and send a capture to the assigned route before running it. The sample sends one observation and saves the images locally after the configured preprocessing and encoding. It does not issue policy-driven commands.

```python
from uuid import uuid4

import numpy as np
from PIL import Image
from vla_maas_protocol import decode_image
from vla_maas_robot import Robot

with Robot.from_config("robot.yaml") as robot:
    robot.connect()
    sample = robot.snapshot()
    obs = robot.adapter.build_obs(
        sample["state"], sample["images"], sensors=sample["sensors"],
        seq=1, episode_id=str(uuid4()), instruction="YOUR_OPERATOR_APPROVED_TASK",
        jpeg_quality=robot.control.jpeg_quality,
    )
    for role, image in obs["images"].items():
        Image.fromarray(decode_image(image)).save(f"review-{role}.png")
    print("Measured state:", obs["state"])
    reply = robot.client.request(obs)
    print("Session:", robot.client.session_id, "revision:", robot.client.ready.get("revision"))
    if reply.get("type") != "actions":
        raise SystemExit(f"No action chunk: {reply}")
    np.savez("review-actions.npz", **reply["actions"])
    print({field: values.shape for field, values in reply["actions"].items()})
```

Replace the task placeholder with the approved instruction in this sample and in the commands below. Review the saved images and targets alongside the measured state. Never execute targets from this sample. After reviewing the sample, run a short dry run to check timing and the SDK's filters:

```bash
robotctl run --robot robot.yaml --instruction 'YOUR_OPERATOR_APPROVED_TASK' --max-steps 100 --mode dry_run
```

The episode can still call hold. If you see any of these signals, investigate before proceeding:

| Signal | Next check |
| --- | --- |
| Authentication or permission error | Issued key, robot ID and route access |
| Unknown route or unavailable inference | Assigned route and operator configuration |
| `4400` / incompatible | Required cameras, state, sensors and action space |
| `4409` | Coordinate with the owner of the existing robot session |
| Underruns, holds or late ticks | Network timing, camera age and blocking driver calls |
| Clamp streak or safety stop | Units, limits, calibration, initial pose and policy conventions |

## 5. Perform an operator-approved execution check

Only after the previous checks and explicit operator approval, begin a short slow-mode run:

```bash
robotctl run --robot robot.yaml --instruction 'YOUR_OPERATOR_APPROVED_TASK' --max-steps 100 --mode slow
```

Keep the CLI confirmation prompt. Consider `live` only after a reviewed slow run with the same compatible contract:

```bash
robotctl run --robot robot.yaml --instruction 'YOUR_OPERATOR_APPROVED_TASK' --max-steps 100 --mode live --ask-success --output episodes.jsonl
```

Homing is a separate motion: `robotctl home --robot robot.yaml` uses the configured home target and bypasses the loop's normal step limits. Piper's parked joints may sit at limit boundaries. Have the operator choose a suitable ready pose; the sample zero pose may not be appropriate.

For RoboAPI, set an operator-approved Cartesian `home_pose` instead of `home_joints`. The driver sends successive targets and checks the measured pose before it reports success. Review the [RoboAPI homing settings](../sdk/robot-file.md#roboapi) when preparing the robot file.

If the ARX vendor stack releases torque when a command process exits, a separate home process may lose its pose. An approved `run --mode slow --home-first` keeps homing and the episode in one process. Homing uses vendor behavior and begins before the run connects to the gateway; the loop's step limit and a gateway rejection cannot prevent that motion. Verify the procedure on the actual rig.

On any unexpected movement, stop using the verified local procedure. Service stops, cleanup and driver hold calls cannot guarantee motor torque. Preserve the robot configuration, client revision, session identity and episode summary for investigation before another attempt.

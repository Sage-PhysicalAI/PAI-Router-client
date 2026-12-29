---
name: vla-maas-deploy-robot
description: Deploy the VLA MaaS robot side on an arm PC (AgileX Piper or ARX X5) that reaches a remote gateway over the internet - install the standalone robot client, detect the arm and cameras, check the vendor SDK, pick a model from the gateway, write the robot YAML (robotctl init or the robotctl ui console), bring CAN up, run robotctl check, home and a dry_run episode, and read the latency and safety summary before any motion. Use for setting up or debugging a real arm against a deployed gateway; use vla-maas-deploy-server in PJ-EAI/MaaS for the cluster side.
---

# Deploy the VLA MaaS robot side (one arm PC per robot)

## Purpose

This is the robot half of
[docs/serving/vla_maas_piper_deployment.md](https://github.com/PJ-EAI/MaaS/blob/maas/docs/serving/vla_maas_piper_deployment.md) in PJ-EAI/MaaS.
Each arm PC runs only `vla-maas-protocol` + `vla-maas-robot`: no vllm, no torch,
no gateway. It dials out to the gateway's public `https://` URL, so the arm's
network needs outbound 443 only. The server half is
[vla-maas-deploy-server](https://github.com/PJ-EAI/MaaS/blob/maas/.claude/skills/vla-maas-deploy-server/SKILL.md) in PJ-EAI/MaaS.

## Inputs from the server operator

- Public URL, e.g. `https://pai-router.shlab.org.cn/gateway`.
- Model route, `pi05_piper` by default.
- This arm's `robot_id`, and its key file `<robot_id>.env`. Keep the key file
  on this PC only.
- Whether the served checkpoint allows motion. `lerobot/pi05_base` is
  `dry_run` only, because its actions are not Piper joint angles.

## Steps

Run from the MaaS-client checkout or source archive described in [the installation guide](../../../docs/installation.md), verified at `78f9b2ed595d5e64db47bfb80d7e00b5c259beb7`.

1. **Install** the robot client into its own venv:

   ```bash
   bash .claude/skills/vla-maas-deploy-robot/scripts/install_robot.sh   # EXTRAS=jpeg for a mock rehearsal
   # ARX X5: PYTHON=python3.11 bash ... (the vendor binding is CPython-3.11 only)
   export PATH="$PWD/.venv-robot/bin:$PATH"
   ```

   The script fails if vllm or torch gets imported on the robot side.

2. **Write the robot file.** Two ways; both write the same YAML, in `dry_run`.

   **a. From detected hardware** (`robotctl`, no flags to look up):

   ```bash
   robotctl detect                     # arm guess from the CAN adapter, cameras with roles; moves nothing
   robotctl sdk --driver piper --install   # pip installs piper_sdk; ARX prints its manual steps
   robotctl models --gateway https://pai-router.shlab.org.cn/gateway --embodiment piper   # models this key may use
   robotctl init --gateway https://pai-router.shlab.org.cn/gateway --model pi05_piper --robot-id piper-01 --out piper-01.yaml \
       --check-model                   # warns when the model needs a camera role this PC lacks
   ```

   Or in the browser: `robotctl ui --robot piper-01.yaml` (prints a
   `http://127.0.0.1:8765/#token=...` URL; open it on this PC). It walks
   through gateway → arm and cameras → SDK → model contract → write the YAML →
   self-check → a `dry_run` or `slow` run. `live` is not offered there.

   - Detection is a guess: an slcan interface with `/dev/arxcan*` is ARX X5,
     a `gs_usb` CAN adapter is Piper. `robotctl check` confirms it from the
     driver. Bring CAN up first or the interface shows as down.
   - Cameras: as many as are plugged in. A camera named "wrist" gets `wrist`,
     the rest `front`, `wrist`, `top`, ... in order; fix roles in the YAML or
     the console. More roles than the model needs is fine.
   - Still set by hand afterwards: `home_joints`, the workspace box, and for
     ARX `bimanual_path` and the joint limits.

   **b. With `render_robot.py`** (all settings as flags):

   ```bash
   python3 .claude/skills/vla-maas-deploy-robot/scripts/render_robot.py --out piper-01.yaml \
       --robot-id piper-01 --gateway https://pai-router.shlab.org.cn/gateway \
       --front-serial <realsense serial> --wrist-device 0 \
       --workspace 0.05 0.6 -0.4 0.4 0.02 0.5

   # ARX X5 (bimanual rig: can1/can3, one yaml per arm)
   python3 .claude/skills/vla-maas-deploy-robot/scripts/render_robot.py --kind arx --out arx-01.yaml \
       --robot-id arx-01 --gateway ws://192.168.1.10:9000 --can can1 \
       --bimanual-path ~/realarm/src/envs/arx_x5 --front-serial <realsense serial>
   ```

   - The output starts in `dry_run`, sets `prefetch_threshold: 20` for the
     public link and uses `home_joints: [0, 1.0, -1.0, 0, 0.4, 0]` for piper
     (the ARX template's own home pose for arx). Confirm that ready pose on
     your arm.
   - ARX X5: `--bimanual-path` points at realarm's vendor stack on the arm
     PC (`src/envs/arx_x5`); the joint limits and gripper range in the
     template are placeholders — confirm them from the arm's manual before
     any motion beyond `dry_run`.
   - Measure the workspace box on your table.
   - Camera keys are protocol roles (`front`, `wrist`). The gateway adapter
     maps them to model cameras.
   - `--mock` writes a mock arm with mock cameras (embodiment of the selected
     `--kind`). Use it to rehearse against the real gateway before touching
     hardware.

3. **Bring up**:

   ```bash
   ROBOT=piper-01.yaml KEY_FILE=piper-01.env CAN_SCRIPT=<piper_sdk>/can_activate.sh \
       bash .claude/skills/vla-maas-deploy-robot/scripts/bringup.sh

   # ARX X5: CAN=can1 (or can3), CAN_SCRIPT=realarm's start_arx_dual_can.sh (no args)
   ROBOT=arx-01.yaml KEY_FILE=arx-01.env CAN=can1 \
       CAN_SCRIPT=~/realarm/scripts/start_arx_dual_can.sh \
       bash .claude/skills/vla-maas-deploy-robot/scripts/bringup.sh
   ```

   - The script runs: CAN up (per the driver kind) → `robotctl check` (driver,
     cameras, handshake; no motion) → one `dry_run` episode → a summary of
     `rtt_p50_ms`, `server_p50_ms`, `network_p50_ms`, `underruns`,
     `dropped_rows` and safety clamps.
   - `DO_HOME=1` adds `robotctl home` before the episode, which asks for
     confirmation. Home first on a Piper: it rests with joints 2 and 3 on their
     limits, and rest-pose targets get clamped.

4. **Read the summary before any motion**:

   | Signal | Meaning | Action |
   | --- | --- | --- |
   | `check` fails at handshake: 401 | wrong key, or `robot_id` not in the gateway | re-check the key file and `robot_id` |
   | 404 | model has no `adapter:` or `card:` | ask the server operator |
   | 403 on `robotctl models --model` | this robot's key is not allowed on that model | ask the server operator to add it to `robots.<id>.models` |
   | close 4400 + problems | the arm does not match the model's needs (cameras, state, dof) | compare with `robotctl models --model <m> --embodiment <e>`; fix camera roles, or ask for the card to be fixed |
   | `sdk <driver>: missing ...` in `check` | the vendor SDK does not import | `robotctl sdk --driver <driver> --install`, or its manual steps |
   | close 4409 | the same `robot_id` is already connected | stop the other session |
   | `underruns > 0` | latency is above `prefetch_threshold / control_hz` | raise `prefetch_threshold`, or ask for bf16 or fewer denoise steps |
   | high `network_p50_ms` | the public link is slow | lower `jpeg_quality`, or move the gateway closer |
   | many safety clamps | wrong units, joint signs, gripper range or adapter | fix before moving; never raise limits to hide it |
   | `stopped: safety ...` | a violation streak or a pose outside the workspace | same as above |

5. **Motion**, only with a fine-tuned checkpoint and the e-stop at hand:

   ```bash
   robotctl run --robot piper-01.yaml --instruction "..." --mode slow     # asks "yes"
   robotctl run --robot piper-01.yaml --instruction "..." --mode live --episodes 10 --ask-success --output eps.jsonl
   ```

   Or use the studio with a browser view (in a PJ-EAI/MaaS checkout):
   `apps/vla-maas-studio/studio.py --robot-config piper-01.yaml --gateway https://pai-router.shlab.org.cn/gateway --api-key $VLA_MAAS_API_KEY --hardware`.

## Without hardware

The MaaS studio (`apps/vla-maas-studio/studio.py` in PJ-EAI/MaaS),
`studio.py --robot-config piper-01.yaml --gateway <url> --api-key <key>`, runs
the same file on the MuJoCo Piper twin. It checks the route, shapes, units,
action direction and size, safety settings and latency. It does not check
grasping or policy quality on real images. See
[robots.md](https://github.com/PJ-EAI/MaaS/blob/maas/.claude/skills/vla-maas/references/robots.md) in PJ-EAI/MaaS.

## Safety notes

- On a stop, timeout or disconnect, the arm holds with motors enabled. A
  disabled Piper drops. `close` never disables unless
  `disable_on_close: true`.
- Gateway stop (`/v1/robots/<id>/stop`) is a software stop. Keep the hardware
  e-stop within reach.
- The Piper driver has not been validated on a real arm yet. On the first run,
  check joint signs, the end-pose Euler convention (assumed roll-pitch-yaw) and
  the gripper scale in `dry_run`. Open checks: [studio TODO](https://github.com/PJ-EAI/MaaS/blob/maas/apps/vla-maas-studio/TODO.md).

## Result contract

Report: commit SHA, `robot_id`, gateway URL, checkpoint (motion allowed or
`dry_run` only), the bring-up summary lines and the episode JSONL path.

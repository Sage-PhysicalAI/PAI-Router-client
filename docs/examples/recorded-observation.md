---
title: "Replay a recorded observation"
description: "Use the complete Python example to prepare a fixed contract and inspect a real inference response."
---

Use recorded data to check the API before integrating a hardware controller. The [downloadable example](pathname:///examples/recorded_observation.py) prepares one observation. If you choose to send it to an authorized route, the script prints the returned targets. It makes no actuator or driver calls.

## Example contract and data

The script uses a fixed contract: embodiment `piper`, six joint coordinates, one gripper channel, 224×224 RGB images for `front` and `wrist`, and absolute `joint_pos` and `gripper` outputs. Confirm that your assigned route matches this contract. The example does not identify a publicly available model.

Provide a recorded `.npz` file with:

| Array key | Shape and type | Meaning |
| --- | --- | --- |
| `front` | `uint8[224,224,3]` | Prepared front RGB frame |
| `wrist` | `uint8[224,224,3]` | Prepared wrist RGB frame |
| `joint_pos` | Numeric `[6]` | Measured joint angles in radians |
| `gripper` | Numeric `[1]` | Measured normalized opening in `[0,1]` |

The script loads the file with `allow_pickle=False`. It checks array shapes, verifies that state values are finite, and converts state to `float32`. It does not record data or calibrate cameras. Fill in the variables below with synchronized measurements from your capture application.

```python
import numpy as np

# Replace these variables with values from the same capture.
np.savez(
    "observation.npz",
    front=front_rgb,
    wrist=wrist_rgb,
    joint_pos=joint_rad,
    gripper=opening,
)
```

## Prepare without inference

```bash
python recorded_observation.py --observation observation.npz   --instruction 'pick up the red cube'
```

The script prints the prepared array shapes and exits. This checks the local data only; it does not contact Baigong or receive a model response.

## Send one real request

Follow [service access](../access.md) to set `MAAS_GATEWAY`, `MAAS_MODEL`, and `MAAS_ROBOT_ID` and verify the key. The script uses the saved login or an explicit `VLA_MAAS_API_KEY`. Once you have access to a matching route, add `--send` to the command. The script checks the session contract, prints target shapes and the first row, handles `stop`, and always closes the session.

If the session requires sensors, the script rejects it before sending an
incomplete observation. If you have service access but no recording,
[Baigong 101](../tutorials/maas-101.md) provides a downloadable sample for an authorized matching route.

The script uses a fresh monotonic timestamp when it sends the observation. That timestamp marks the local replay, not the original capture. Never execute the returned targets on a live robot. They reflect the scene at the time of capture, before it changed. Use them to assess conventions and response structure before proceeding to [robot integration](../guides/robot-integration.md).

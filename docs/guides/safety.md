---
title: "Safety and execution modes"
description: "Understand what the client filters, when it calls hold, and what remains a hardware responsibility."
---

`Robot` and `robotctl run` pass proposed action targets through a local `SafetyFilter` before normal driver commands. The filter limits target values using your configuration and driver feedback. A target can be wrong even if it is inside every limit. Verify units, signs, calibration, checkpoint and task, and keep the hardware emergency stop available whenever the arm is powered.

## Select the mode explicitly

| Mode | Normal action commands | Step limits |
| --- | --- | --- |
| `dry_run` | Filtered and counted, without `driver.command` | Full configured limits |
| `slow` | Sent to the configured driver | Scaled by `slow_scale`, default `0.2` |
| `live` | Sent to the configured driver | Full configured limits |

If you omit the mode, the run uses `safety.start_mode`, initially `dry_run`. A configuration can change that setting, so pass `--mode dry_run` or `mode="dry_run"` during an initial test. The CLI asks for confirmation before execution modes unless `--yes` is supplied. [`Robot.run_episode`](../sdk/robot.md) does not ask; the calling application must obtain operator approval.

With a real configuration, `dry_run` still connects to devices. The driver may enable motors, and stale data or errors can trigger `driver.hold`. Use [all-mock components](testing.md) to exercise the control loop without hardware. Move to `slow` and then `live` only under the [real-arm procedure](real-arm.md), with an explicitly compatible checkpoint and operator approval.

## What is filtered

For `joint_pos`, the filter first clips targets to `spec.joint_limits` with a margin of `joint_margin_rad` (default `0.05` radians) inside each bound. It then clips the change per tick to `max_joint_step_rad`, or `spec.max_joint_vel / control_hz` when that setting is absent. The reference is the previous filtered target; after a reset it begins from measured joint state. If the reference starts outside the inset bounds, the step clamp can leave the result outside them. Slow mode scales the step limit; it does not set the vendor controller's speed.

For `eef_pose`, a configured workspace first clips target XYZ to a box aligned with the driver's base axes. Measured XYZ more than 1 mm outside the box on any axis stops the episode. The filter then clips position change per axis using `max_eef_step_m` (default `0.02` metres per tick), scaled in slow mode. The result can still be outside the box if the step reference starts outside it. The filter cannot limit the first step if it has neither a measured pose nor a previous target. These checks do not bound orientation changes or detect collisions.

The filter also clips gripper targets to the driver's raw range and rejects command spaces the driver does not support. Before filtering, the adapter checks the arm action space, shape and whether values are finite. It rejects gripper commands with a mismatched channel count. The filter does not validate measured state for finiteness. Require fresh, finite driver feedback and verify the exact action fields and widths for your integration. [`PolicyClient`](../sdk/policy-client.md) alone does not filter targets.

## Clamp streaks and diagnostics

Five consecutive commands clamped for joint limits, joint steps, workspace or Cartesian steps trigger a safety stop by default. The summary reports `safety.clamped`, `safety.worst_streak` and `safety.reasons`. Gripper clipping is not included in these clamp reasons.

If you see a stop or repeated clamps, check units, joint order and signs, preprocessing, calibration, task suitability and timing. Even a low clamp count cannot establish correctness. Raising limits just to silence a warning can hide a mismatch in conventions.

The safety section starts with these defaults. Verify the settings for your own arm:

```yaml
safety:
  start_mode: dry_run
  slow_scale: 0.2
  joint_margin_rad: 0.05
  max_eef_step_m: 0.02
  max_violations: 5
  stale_ms: 300.0
```

Add measured workspace bounds and arm-specific limits through the [robot-file reference](../sdk/robot-file.md). Do not copy another rig's workspace as calibration.

## Hold and shutdown behavior

The loop calls hold after it handles an operator, service or safety stop, or when missing targets exceed `stale_ms`. In-flight requests can delay stop handling. On other exceptions, the loop attempts hold before raising the error. Reaching the requested tick limit alone does not ensure that the arm stops.

Verify how `driver.hold()` behaves on your rig. Calling it alone does not guarantee torque or stability. Check what happens when the connection drops or the process exits as well. Piper's driver does not explicitly disable motors on close by default; `disable_on_close` changes that. ARX behavior can depend on its vendor stack and object destruction. Closing a connection, exiting Python, or receiving a service stop cannot replace a verified local stop procedure and hardware emergency stop.

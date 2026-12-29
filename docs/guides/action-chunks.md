---
title: "Understand action chunks"
description: "Interpret absolute targets, chunk horizons, and observation-relative timing."
---

One observation can produce multiple future targets. The response groups the targets by field. Each field is a two-dimensional array with one row per control step and one column per value in that field.

For a robot with six joints and one gripper channel, a 50-row response contains `joint_pos[50, 6]` and `gripper[50, 1]`. For another robot or route, both the widths and row count can differ. Read the row count from the arrays and check them against the session contract. Do not hard-code 50.

## Read semantics before values

Before using `actions`, match `seq` and `t_obs` to your request and check the response's `type`, `space`, `mode`, and `control_hz` against the session. For your own controller, require the advertised fields, the expected width of each field, the same nonzero row count across fields, and finite values. `PolicyClient` does not do these checks for you.

The standard inference response uses `mode: "absolute"`. A joint target is a position in radians. End-effector targets are absolute XYZ in metres plus `xyzw` orientation in the model’s coordinate frame. Gripper targets are normalized openings in `[0, 1]`. When present, base targets are absolute X and Y in metres and yaw in radians in the agreed world or odometry frame.

If the policy predicts deltas internally, the service converts them to absolute targets. Treating those targets as deltas produces incorrect motion.

## Schedule against the observation

Row `i` is associated with `i / control_hz` seconds after the observation timestamp. At 30 Hz, adjacent rows are about 33.3 ms apart. The response may arrive after row 0 is already due.

For your own control loop, compare the local monotonic clock to `t_obs`. Some rows may already be stale when inference completes. Decide how to skip stale targets, limit any transition, and request fresh observations. The SDK loop waits for the first chunk and starts it at row 0. For later chunks it drops rows whose control ticks have passed. Starting every old chunk at row 0 changes the timeline and can amplify lag.

Use a limited execution window and take fresh observations as appropriate for your verified integration. You can take a new observation before executing the full chunk. See [control-loop integration](control-loop.md).

The service may reply to an observation with `stop` or an error instead of an executable chunk. On `stop`, have your local controller hold, end the episode, and discard the rest of the previous chunk.

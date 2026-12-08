---
title: "Integrate the control loop"
description: "Turn remote action chunks into one target per control tick, and read what the loop reports."
---

A model does not answer one tick at a time. It returns a whole **action chunk**: `horizon` targets, one for each control tick. The control loop owns the rhythm. It sends one target per tick and keeps the next chunk coming before the current one runs out.

[`Robot.run_episode`](../sdk/robot.md) and [`robotctl run`](../sdk/robotctl.md) use the SDK's `ControlLoop`, so you get this without writing the scheduling code. If you call [`PolicyClient`](../sdk/policy-client.md) directly, you own the rhythm.

## The rate

The loop follows the `control_hz` the model declares in the handshake. `control.control_hz` in the robot file can override it; leave it alone unless you have verified a different timing convention. A 30 Hz chunk puts 33 ms between rows, even when the vendor controller behind the driver runs faster.

## One tick

Every tick runs the same pipeline:

```text
read_state ──▶ workspace check ──▶ request a chunk? ──▶ install arrived chunks
                                     (background)              │
   sleep to the next tick ◀── command ◀── safety filter ◀── pop this tick's row
```

1. **Read the robot.** `driver.read_state()` returns joint positions, and optionally velocities, end-effector pose and gripper state, all in SI units.
2. **Check the workspace.** If `safety.workspace` is set and the measured end effector is already outside it, the episode stops before a command goes out.
3. **Ask for the next chunk when it is due.** When the queue holds no more than `prefetch_threshold` rows and no request is in flight, the loop builds an observation and hands it to a background thread. The observation carries the state it just read, the latest frame from every camera the model reads (resized to the model's sizes), the requested sensor channels, and the instruction. The tick does not wait for the reply, except for the episode's first chunk.
4. **Install what arrived.** The returned chunk becomes absolute `Command` values in the driver's units and frames. The adapter maps the protocol's 0-to-1 gripper back to the driver's raw range and the protocol's base frame back to the arm's own frame. The loop merges the rows into the queue.
5. **Pop this tick's row.** The queue yields the target for the current tick, if there is one.
6. **Filter it.** The [safety filter](safety.md) clamps it to joint limits, the per-tick step limit and the workspace.
7. **Send it.** In `slow` and `live`, the filtered target goes to `driver.command()`. In `dry_run`, it is counted and not sent; the loop can still call `driver.hold()` for staleness, errors or stops.
8. **Sleep until the next tick.** Work that runs past the tick period counts as a late tick; the next tick starts immediately.

Without hardware, run the [local integration tests](testing.md) with simulated components.

## Where a chunk lands

Row `i` of a chunk targets tick `obs_tick + i`, where `obs_tick` is the tick whose observation produced the chunk. By the time the chunk arrives, the loop has moved on; the first rows are already stale. The loop **drops** them and does not replay them:

```text
tick      10   11   12   13   14   15   16   17   18   19
obs        ●  (request sent at tick 10, answer arrives at tick 13)
chunk     r0   r1   r2   r3   r4   r5   r6   r7   r8   r9
executed                 r3   r4   r5   r6   r7   r8   r9
                ╰─ dropped_rows += 3 ─╯
```

Replaying stale rows would put the arm one round trip behind its own plan after every chunk. Dropping them keeps it where the model expects it. The `dropped_rows` field in the summary counts them; it grows with latency, and that is normal.

A new chunk only replaces the ticks it covers, starting at its `obs_tick`. Rows already queued for earlier ticks stay, so the handover has no gap.

## Prefetch

When the queue holds only `prefetch_threshold` rows, the loop asks for the next chunk. Those rows are the buffer that covers the round trip. The rule is one line:

```text
prefetch_threshold / control_hz  >  round-trip time
```

At 30 Hz, the default `prefetch_threshold: 10` covers 333 ms. A 400 ms public-network round trip needs about 15 to 20 rows. Set the threshold around the rows a chunk actually adds: `horizon` minus the round trip measured in ticks. Higher values only make the loop ask for the next chunk as soon as one arrives; lower values leave the buffer short.

If the buffer runs out before the next chunk arrives, the tick has no target. That is an **underrun**: the arm holds its last target. After `safety.stale_ms` (300 ms by default) without a new target, the loop calls `driver.hold()` and counts a **hold**. It resumes from the measured state when the next chunk lands. Whether hold maintains torque depends on the driver and hardware.

### Pipelining

`control.in_flight: 2` or more lets the loop keep several requests in flight and space their arrivals so a new chunk starts where the previous one ends. It helps when the round trip is longer than a chunk. It also requires a client that can serve concurrent requests. A standard `/act` session answers one observation at a time, so the loop clamps `in_flight` to one there and tells you.

## Seams

Two chunks come from two observations, so their rows do not necessarily meet at the boundary. Three settings smooth the seam:

| Setting | What it does |
| --- | --- |
| `blend: linear`, `blend_steps: N` | Blends the first `N` rows of the new chunk with the old rows they replace, with the weight rising from old to new. |
| `smoothing: 0.5` | Moves each command only part of the way from the last target to the new one, an exponential moving average per tick. `1.0` (the default) turns it off. |
| `execute_steps: N` | Uses at most `N` rows from each chunk. Shorter chunks mean a fresher plan and more requests. |

Smoothing puts the arm behind its own plan. Prefer blending; use smoothing only when the controller visibly jitters.

## One inference owner

`PolicyClient` is blocking and keeps one request in flight. Give one component ownership of the connection: send the next observation, reset or episode result only after the previous reply. Do not call the client concurrently.

With the standard client, the loop clamps `control.in_flight` to one. More threads do not add pipelining. If your application has an event loop, keep the blocking calls off it. There is no async `PolicyClient`, no automatic retry and no reconnection.

## Accept targets deliberately

For each response:

1. Handle `stop` and exceptions before inspecting targets.
2. Match `seq` and `t_obs` to the observation you sent.
3. Check field names, dimensions, finite values, the action space and absolute mode.
4. Compute the observation age and reject chunks beyond your locally chosen freshness limit.
5. Enforce joint, workspace, gripper and rate limits before admitting targets to execution.

The adapter and filter cover some of this. The SDK loop aligns by request tick but does not compare the echoed `seq` and `t_obs`, and it does not impose a deadline based on the observation's actual age. `PolicyClient.request()` does not validate actions. Check the measured starting pose and the driver feedback yourself.

The filter applies the joint step limit after clipping to the bounds set by the joint margin. If the measured pose is already outside those bounds, the target can end up outside them too. The first Cartesian step limit needs a measured pose. None of this proves calibration, collision safety or task suitability.

## Read the episode summary

`robotctl run` prints one JSON line per episode; `--output eps.jsonl` appends the same line to a file. `Robot.run_episode` returns the same keys as a dict.

Start with these three:

- `underruns` and `holds` above zero: the buffer is too small. Raise `prefetch_threshold` or check the network.
- `late_tick_pct` high: the local tick did not finish in time. The driver or a camera is too slow.
- `safety.clamped` above zero: targets were clamped. Check units, joint signs and the gripper range before you touch a limit.

The full set:

| Field | What to inspect | Normal |
| --- | --- | --- |
| `ticks` | Completed ticks | `max_steps` unless the episode stopped early |
| `commands_sent` | Commands that reached the driver | `ticks - underruns` in `slow` and `live`; zero in `dry_run` |
| `inferences` | Chunks received | About `ticks / (horizon - prefetch_threshold)` |
| `late_tick_pct` | Share of ticks that ran past the period | Near zero; high means the driver or a camera is slow |
| `underruns` | Ticks with no usable row | Zero; otherwise raise `prefetch_threshold` |
| `holds` | Hold calls after `stale_ms` without a target | Zero |
| `dropped_rows` | Rows that were already stale on arrival | Grows with latency; that is normal |
| `rtt_p50_ms`, `rtt_p99_ms` | Request round trip, median and p99 | Below `prefetch_threshold / control_hz` |
| `server_p50_ms` | Time inside the gateway and model | Depends on the model |
| `network_p50_ms` | Round trip minus server time | The network share |
| `frame_skew_warnings` | Observations whose camera frames were older than `max_frame_skew_ms` | Zero; otherwise a camera is slow |
| `safety.clamped`, `safety.reasons` | Commands the filter changed, and why | Zero; see [Safety and modes](safety.md) |
| `stopped` | Why the episode ended early | `null` |

## Tuning

- Underruns or holds: raise `prefetch_threshold`; on a slow link set `jpeg_quality: 90`; or ask the operator for a faster model configuration.
- High `network_p50_ms`: send JPEG (`jpeg_quality`), or use a gateway closer to the robot.
- Late ticks: `driver.command()` or `read_state()` blocks too long. Put high-rate interpolation inside `command()` and return within one tick.
- Rough seams: use `blend: linear` with `blend_steps: 3` to `5`.
- Frequent safety clamps: units, joint signs or the gripper range are wrong. Fix those settings; never raise a limit to hide the trigger.

All of these keys live under `control:` in the robot file; see the [robot-file reference](../sdk/robot-file.md).

## Interruptions

Check what happens locally when the queue runs dry, a request times out or a response is rejected. The loop reads the operator stop flag at the start of each tick. If the operator sets it while the loop is waiting for the first inference or already inside a tick, the current tick can still issue a command.

On an operator, service or safety stop, the loop waits for outstanding workers up to the receive timeout per worker before calling hold. On an unexpected exception, it tries hold before raising. Reaching the requested tick count does not call hold automatically.

Use the hardware emergency stop for an immediate stop. Closing a connection does not guarantee torque, and a policy `reset()` does not home the arm. Finish the checks in [robot integration](robot-integration.md) before you run on hardware.

# Quanta cloud task: Dream-1, then Wall-X, then Wall-X

This example runs a bottle, tray and stone task with `robotctl task`.
Each subtask uses a separate joint or pose process. See the
[sequential process guide](../../tools/quanta_process_switch.md) for checking
the handoff between the two drivers.

## Configure the example

Copy these files before editing. Replace `https://YOUR_GATEWAY` and
`quanta-example-01` consistently in `startup.yaml`, `dream.yaml`, and `xr.yaml`.
Replace `DREAM_MODEL_ROUTE` and `XR_MODEL_ROUTE` in the profiles, `models.yaml`,
and the commands below with the actual authorized routes. The Dream card must
provide joint actions and the Wall-X card native bimanual EEF actions for the
same Quanta G-gripper robot.

Set `QUANTA_TASK_API_KEY` to your MaaS tenant key through your preferred secret
loader, and `MAAS_ORCHESTRATOR_URL` to your task API URL. The vendor's XR key
belongs in the server's custom-model configuration, not these robot files.
The sample profiles contain no keys or deployment-specific endpoints.

`startup.yaml` prepares the lift at 0.40 m once before a motion task. The two
workers disable automatic home, omit lift preparation, share one heartbeat
file, and keep separate feedback directories. Every profile defaults to
`motion_enabled: false`. The shared heartbeat supports sequential clients;
it is not a lock permitting simultaneous robot control.

The Dream thresholds (close 0.35, open 0.45, open debounce 0.15 s, gap 0.20 s)
are task-specific normalized opening settings. They preserve the 0.05 per-row
limit and 200 Hz interpolation, and do not set gripping force. The Wall-X
profile consumes complete chunks at 35 ms per original row with JPEG quality
95; safety retiming may lengthen execution. The server's corresponding Wall-X
profile uses `teletwin_desktop/gripper-g` and `use_agent=false`.

## Read-only verification

From the client checkout, with its robot environment active:

```bash
robotctl task \
  --robot examples/quanta_cloud_task/startup.yaml \
  --execution-profiles examples/quanta_cloud_task/models.yaml \
  --orchestrator "$MAAS_ORCHESTRATOR_URL" \
  --key-env QUANTA_TASK_API_KEY \
  --instruction "$(cat examples/quanta_cloud_task/prompt.txt)" \
  --subtask-model s1=DREAM_MODEL_ROUTE \
  --subtask-model s2=XR_MODEL_ROUTE \
  --subtask-model s3=XR_MODEL_ROUTE \
  --mode dry_run --max-steps 1 --no-replan \
  --output results/quanta-cloud-task/readonly.jsonl
```

Use `--plan-only` instead of `--mode dry_run --max-steps 1` to inspect just the
plan. Both paths force feedback-only drivers and cancel the inspection task
without reporting physical success. Review the emitted `s1` goal: its
destination must be the tabletop left of the tray, with later scale goals
kept in `s2` and `s3`. The route pins fail rather than silently choosing an
unavailable model.

## Operator-supervised execution

After read-only checks, enable motion explicitly in all three copied profiles
for the supervised test. Run the same command with
`--mode live --max-steps 1800 --ask-success --finish-on-enter` instead of
`--mode dry_run --max-steps 1`, and choose a new output file. The normal task
motion confirmation still applies, including the one-time lift move.

Press Enter when the current subtask is physically complete. The parent waits
for that child to hold, clean up, and exit, then asks `subtask success? [y/N]`.
Only `y` reports success and advances; Enter alone does not. Ctrl+C cancels the
whole task. `--finish-on-enter` requires an interactive POSIX terminal. There
is no automatic visual completion detector; the tick budget is an upper bound.

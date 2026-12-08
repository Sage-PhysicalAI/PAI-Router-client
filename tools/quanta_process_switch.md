# Quanta sequential process checks

Use one Quanta control process at a time. `robotctl task --execution-profiles`
starts the worker selected for each model route and waits for that worker to
exit before starting the next. The [cloud task example](../examples/quanta_cloud_task/README.md)
provides the startup profile, joint and pose worker profiles, route map and task commands.

## Prepare the worker profiles

Configure copies of `xr.yaml` (pose) and `dream.yaml` (joints) as described
in the example. Give both workers the same robot ID, gateway credential and
`heartbeat_state_file`. Each uses its own feedback directory and control mode.
Keep `native_home: false` and `keep_enabled_on_exit: true` and omit
`startup_lift_m` in the workers. Lift preparation belongs in the startup profile.

The shared heartbeat file lets sequential workers reuse the vendor SDK
identity. The keeper leaves the arms enabled after the controlling process exits.
Stop any other controller before the checks.

## Check feedback and inference

From the repository root, activate the client environment and enter the paths to
your configured copies. Create the trace directory used by the two example profiles:

```bash
XR_PROFILE=/path/to/your/xr.yaml
DREAM_PROFILE=/path/to/your/dream.yaml
mkdir -p results/quanta-cloud-task
```

Set `motion_enabled: false` in both profiles. The joint driver's SDK
initialization also depends on this setting. Run each command and wait for it
to exit before running the next:

```bash
robotctl run --robot "$XR_PROFILE" --instruction "Hold current pose" --episodes 1 --max-steps 1 --mode dry_run
robotctl run --robot "$DREAM_PROFILE" --instruction "Hold current pose" --episodes 1 --max-steps 1 --mode dry_run
robotctl run --robot "$XR_PROFILE" --instruction "Hold current pose" --episodes 1 --max-steps 1 --mode dry_run
```

In each terminal summary, `inferences > 0` confirms a model reply and
`commands_sent: 0` confirms the control loop sent no motion commands. Each
invocation establishes its own session.

## Check a stationary handoff

From the repository root, preview the measured feedback with the hold probe:

```bash
python tools/quanta_process_hold.py --robot "$XR_PROFILE"
python tools/quanta_process_hold.py --robot "$DREAM_PROFILE"
```

The preview reports `control_session_created: false`. For a supervised
stationary handoff, clear the workspace, remove held objects and keep the
hardware e-stop available. Run each command separately, inspect the arm between
stages and confirm each prompt with `yes` when ready:

```bash
python tools/quanta_process_hold.py --robot "$XR_PROFILE" --take-control --seconds 2
python tools/quanta_process_hold.py --robot "$DREAM_PROFILE" --take-control --seconds 2
python tools/quanta_process_hold.py --robot "$XR_PROFILE" --take-control --seconds 2
```

Each probe captures a measured arm target, switches the vendor control mode
and holds that target. Changing modes may move the arm. Ctrl+C requests a
stop and cleanup; a stalled vendor call can delay the software stop.

The probe prints the report path as `SUMMARY_FILE`. Across the three reports,
check that `sdk_client_id` stays the same and `control_mode` reads 0, 1, 0.
Compare `max_joint_change_rad` and `max_position_change_mm` with what you
observed. These values describe motion sampled during each hold. For the
subsequent policy task, the [cloud task example](../examples/quanta_cloud_task/README.md)
explains how the operator confirms physical completion of each subtask.

## CPU regression commands

Requires only the installed client/protocol test extras, without a GPU or vendor
SDK. From the checkout:

```bash
python -m pytest -q packages/vla-maas-robot/tests/test_quanta_session.py packages/vla-maas-robot/tests/test_quanta_process_hold.py
python -m pytest -q packages/vla-maas-robot/tests/test_task_processes.py packages/vla-maas-robot/tests/test_eef_task_integration.py
python -m pytest -q packages/vla-maas-protocol/tests packages/vla-maas-robot/tests
```

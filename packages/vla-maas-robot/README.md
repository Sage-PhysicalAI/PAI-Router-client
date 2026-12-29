# vla-maas-robot

The robot-side client of the VLA MaaS. Install it on the PC that drives the
arm; it depends only on `vla-maas-protocol`, never on vllm, torch or the
gateway, and talks to the cloud only through the
[standard Robot protocol](../vla-maas-protocol/spec/robot_protocol.md).

```bash
pip install ./packages/vla-maas-protocol ./packages/vla-maas-robot
pip install "./packages/vla-maas-robot[jpeg,realsense]"   # optional extras per site
```

The same lines work with [uv](https://docs.astral.sh/uv/) (`uv venv` for the
venv, then `uv pip install ...`).

| Extra | Adds |
| --- | --- |
| `jpeg` | Pillow: JPEG images on slow links, better resizing |
| `uvc` | OpenCV: USB cameras |
| `realsense` | pyrealsense2: Intel RealSense cameras |
| `piper` | piper_sdk: AgileX Piper over CAN |

## Parts

| Module | Role |
| --- | --- |
| `driver.py`, `drivers/` | `RobotDriver` per arm: SI units, absolute targets, vendor SDK behind it |
| `cameras.py` | Threaded cameras keyed by protocol role (`front`, `wrist`, ...) |
| `adapter.py` | Hardware data to and from the protocol: resizing, gripper 0-1, base-frame calibration |
| `safety.py` | Joint limits, per-tick step limits, workspace box, `dry_run` / `slow` / `live` |
| `loop.py` | Fixed-rate loop; chunks aligned to ticks so rows that elapsed during inference are dropped |
| `client.py` | Blocking protocol client (`wss://` supported) |
| `task.py` | `TaskClient`: the orchestrator's `/v1/tasks*` HTTP API (standard library only) |
| `recorder.py` | `EpisodeRecorder`: local JSONL plan/boundary/result events for the data loop |
| `robotctl.py` | `detect`, `sdk`, `models`, `init`, `ui`, `check`, `run`, `task`, `home`, `plugins`, `selftest`, `scaffold`, `mock-gateway` |
| `sdks.py` | Vendor SDK per driver: status, pip install, manual steps |
| `detect.py` | Arm and camera detection from `/sys` and `/dev`; never moves the arm |
| `catalog.py` | The gateway's model list, model cards and embodiment cards (HTTP GET) |
| `profile.py` | Writes a robot YAML from detected hardware |
| `ui.py`, `ui.html` | `robotctl ui`, the local setup and run console |
| `sensors.py` | `Sensor`: any number of non-camera sensors (force/torque, tactile, ...) as named float channels |
| `plugins.py` | Where `kind`s come from: registered, built in, entry points `vla_maas_robot.{drivers,cameras,sensors}`, or `module:Class` |
| `robot.py` | `Robot`: an arm, cameras, sensors and a gateway session from Python |
| `testing.py` | Conformance checks (`check_driver`, `check_camera`, `check_sensor`) and `MockGateway` |
| `scaffold.py` | `robotctl scaffold`: a plugin package for a new arm |
| `wetlab_runner.py` | `maas-edge-runner`: outbound WebSocket to the wet-lab service, runs MQTT/HTTP robot commands on the robot LAN |
| `wetlab_recorder.py` | Edge-runner trajectory recorder: starts/stops the robot recording script over SSH, converts to LeRobot v3, uploads to S3, reports datasets |

| Driver | Arm | Extra | Example |
| --- | --- | --- | --- |
| `mock` | CPU-only simulated arm | none | [robots/mock.yaml](robots/mock.yaml) |
| `piper` | AgileX Piper over CAN (`piper_sdk`) | `piper` | [robots/piper.yaml](robots/piper.yaml) |
| `arx` | ARX X5 over slcan (realarm's `bimanual` stack, Python 3.11 venv) | none | [robots/arx.yaml](robots/arx.yaml) |
| `quanta_x1_pro` | X Square (自变量) Quanta X1 Pro dual arm over the vendor gRPC SDK + ROS 2; cameras kind `quanta` | `quanta` | [robots/quanta_x1_pro.yaml](robots/quanta_x1_pro.yaml) |
| `quanta_x1_pro_eef` | Quanta X1 Pro native dual end poses, each in its arm’s neutral frame | `quanta` | [robots/quanta-wallx-eef-readonly.yaml](robots/quanta-wallx-eef-readonly.yaml) |

Your own arm, camera or sensor needs no change here: see the
[developer guide](../../docs/guides/plugins.md). Franka (via `franky`) and
single-arm ARX5 can also be integrated through that interface. Built-in drivers are one file each under
`drivers/`, listed in `plugins.BUILTIN`.

### AgileX Piper

1. Bring the CAN port up with the SDK's `can_activate.sh can0 1000000`.
2. Install `pip install "./packages/vla-maas-robot[piper,realsense]"`.
3. Copy [robots/piper.yaml](robots/piper.yaml) and set the gateway URL, cameras
   and workspace box.
4. Run `robotctl check`, then `run` in `dry_run`, then `--mode slow`, then `live`.

Notes:

- `connect` enables motors and configures MOVE J. Verify the lifecycle behavior
  of your SDK and hardware before starting an integration.
- `close` does not explicitly disable motors by default; `disable_on_close`
  changes that behavior. Verify your local hold and shutdown procedure.
- If CAN feedback stops for `feedback_timeout_s`, `read_state` raises and the
  episode stops.
- Piper rests at its joint-2 and joint-3 limits (0 rad), so the example sets
  `joint_margin_rad: 0`.
- Check joint ordering, end-effector conventions, gripper scale, camera roles
  and failure handling for every new rig. Follow [hardware bring-up](../../docs/guides/real-arm.md)
  and [safety and modes](../../docs/guides/safety.md).

### X Square Quanta X1 Pro (量子一号 Pro)

Both arms as one robot: 12 joints (left 6, right 6) and two gripper channels
(`field_dims: {gripper: 2}`); lift, head and base are never commanded. Ported
from the robot's Dream Labs integration (`dream-quanta-x1-pro`).

1. On the robot's own host, with the vendor containers `ex001-sdk_server-1`
   (SDK on `127.0.0.1:50051`) and `ex001-robot_client-1` (ROS 2) running and
   `docker` usable by this user: `pip install "./packages/vla-maas-robot[quanta]"`.
2. Copy [robots/quanta_x1_pro.yaml](robots/quanta_x1_pro.yaml); the gateway
   route is `dream1_quanta_x1_pro` (Dream-1 through the gateway's DreamLabs
   bridge, which solves Dream's hand poses to joints).
3. `robotctl check` and `run` in `dry_run` with `motion_enabled: false`.
4. After checking the TCP, gripper range and home on the robot, set
   `motion_enabled: true`, `robotctl home`, then `run --mode slow`.

Notes:

- Feedback comes from a ROS subscriber inside `ex001-robot_client-1`
  (the SDK's topic subscription crashes under continuous feedback); reads
  fail closed on stale (> `max_feedback_age_s`), non-finite or out-of-range
  values.
- Message types come from the SDK's gRPC reflection; set `descriptor:` to an
  exported `FileDescriptorSet` if reflection is off. SDK calls are never
  cancelled (SDK 1.0.2 can crash on a cancelled call).
- `command` sets a target that a writer thread interpolates toward at
  `command_hz` (200 by default) between the model's 20 Hz rows.
- `home` is the manufacturer's paired-arm homing (mode 9) to the factory
  zero. `close` keeps the arms enabled through a detached heartbeat keeper
  (`keep_enabled_on_exit`); there is no verified per-arm torque-off.
- `gripper_binary` applies the integration's hysteresis (close at <= 0.35,
  open at >= 0.8 held for 0.5 s) before the gripper write.
- Not run on the robot through MaaS yet; the driver is tested against a fake
  SDK and feedback worker.

### Quanta native pose route for Wall-X

The separate `quanta_x1_pro_eef` driver sends `bimanual_eef_pose` to
`wallx_quanta_x1_pro_eef`: left `[x,y,z,qx,qy,qz,qw]`, then right, in metres
and xyzw quaternions. The driver checks each arm's native neutral frame
on feedback and uses it for targets. Two
normalized gripper values travel in a separate field. No joints or IK pass
through the MaaS pose route. Local joint feedback is still checked by the
driver for limits and freshness.

Copy [robots/quanta-wallx-eef-readonly.yaml](robots/quanta-wallx-eef-readonly.yaml)
to the robot host. Set `gateway.url` to the full gateway address supplied for
your deployment, set `gateway.api_key_file` to your local key file, and run `robotctl check` and
`robotctl run --mode dry_run`. The sample has `motion_enabled: false`.
`connect` remains feedback-only even if the motion flag is accidentally set;
`check` and `dry_run` never open an SDK control
session or call `SetEndPose`.

Use a dedicated virtual environment with editable installs of both packages
to avoid a `PYTHONPATH` prefix on every command. Once installed, activate it
with `source .venv-robot/bin/activate`; `robotctl` then imports this worktree.
Do not repoint another robot worktree's shared environment while it is in use.

The pose driver supports an operator-defined home. Place the arms at the
desired pose using the existing controls, then record it without SDK handoff:

```bash
robotctl record-home --robot quanta-wallx-eef-slow.yaml
robotctl home --robot quanta-wallx-eef-slow.yaml
```

`record-home` saves (or replaces) `driver.home_pose_file`, default
`~/.config/maas/quanta-eef-home.json`. It stores the two neutral-frame poses;
it does not move the robot. `home` asks for confirmation, returns to the saved
poses using native `SetEndPose`, and leaves grippers and lift unchanged. There
is no default zero pose and no automatic home on exit. Home defaults to
20 mm/s translation and 0.1 rad/s rotation, with measured arrival within
5 mm / 0.03 rad continuously for 0.5 s and a 60 s timeout. `home_speed_m_s`,
`home_rotation_speed_rad_s`, `home_position_tolerance_m`,
`home_rotation_tolerance_rad`, `home_settle_s`, and `home_timeout_s` configure those values.
The terminal reports per-arm residuals once per second and explicitly reports
arrival, cancellation, or timeout. `state_dir/home-trace.jsonl` records those
stages and the measured/target poses, including the final hold.
The motion follows interpolated end poses; it is not an obstacle-avoiding path.
Ctrl+C interrupts the home and requests a measured-pose hold. `run --home-first`
returns home in the same process before the first policy observation; it is
refused in `dry_run`.

Set `driver.startup_lift_m` in a copy of the template to prepare the lift
at a height you have verified for your robot and workspace. The value is
the lift actuator's position in metres. A confirmed `slow` or `live` run
prepares the lift once before policy inference. The
default `startup_lift_speed_m_s: 0.02` is independent of policy `slow_scale`.
The driver requires measured height within 5 mm for 0.5 s, stops on more than
40 mm of following error, and attempts a measured-height hold on cancellation
or failure. `check`, `record-home`, `dry_run`, and standalone `home` never run
startup lift motion. With `--home-first`, the sequence is lift preparation,
recorded arm home, then a new observation and inference. Head and base stay
unchanged. The sample leaves startup lift disabled (`null`); opt in on a copy.

The template uses `control.execute_steps: null`, `prefetch_threshold: 0`,
`in_flight: 1` and `chunk_clock: commands`. The loop selects the entire
returned chunk, retimes its targets and consumes the resulting rows before
taking the next observation. To replan sooner, set `control.execute_steps` to
a positive row count in your copy. For example, a value of 12 selects the
first 12 original targets from a 32-row response, before retiming.
An inference pause still produces empty action ticks (`underruns`); the
`stale_ms` timeout can call `hold`, which is a no-op without a motion session
in `dry_run`. With this clock, elapsed wall time during the pause should not
increase `dropped_rows`. To inspect a read-only run, copy the YAML and set
`control.trace_file: results/quanta-eef-readonly/trace.jsonl` on the copy.
The JSONL records instruction, joint/pose state and action targets but no
camera images; inspect `chunk.skipped`, `tick.queued_target`, and `hold`
events locally, and review its contents before sharing it.

The EEF sample enables `control.retime_bimanual_eef: true`. In strict sync mode
it inserts intermediate targets with a shared fraction for both arms' position,
orientation, and grippers, preserving each selected model endpoint while
respecting the current safety mode's per-tick limits. `slow` therefore takes
more ticks to traverse the selected targets. `max-steps` still counts control ticks, including inserted
rows and inference waits, so it may stop partway through an original chunk.
This option requires threshold refill, no prefetch/pipelining/blending, and
the bimanual pose contract. It does not prove physical tracking or task success.
The trace stores original and expanded row counts, original row indices and
interpolation fractions, per-tick measured poses, and cached SDK sent targets
and write timing. Compare all three levels (model, filtered, SDK/feedback)
when diagnosing an execution mismatch.

For an aggregate report without raw poses or images, run from the repository
root:

```bash
python3 packages/vla-maas-robot/quanta_eef_trace_summary.py \
  results/quanta-eef-readonly/trace.jsonl
```

It groups appended episodes and reports chunk skips, queue waits, observation
to first queued target delay, and per-arm position/rotation/gripper deviation
between the model row and safety-filtered row (p50/p95/max). These are software
queue measurements, not actual end-effector tracking error.

The Wall-X template is configured for G grippers. The
[X1 Pro SDK control reference](https://x2robot.com/en/docs/quantax1pro/v1/sdk/api-overview/control-module)
lists `SetPosition` motor rotation limits of `[0, 1.89]` radians for G and
`[0, 4.5]` for H. Wall-X's G action and the URDF ROS gripper joint range are
`[0, 1.526]`. The older vendor Wall-X client reads that ROS joint directly
and forwards the G action directly to SDK `SetPosition`, without scaling to
the SDK's full `1.89` limit. To preserve that software convention, this
sample uses `driver.sdk_gripper_range: [0, 1.526]`; the SDK hardware limit is
not the model's output span. The older project's generic X1 `[0, 4.5]` setting
does not identify the G model's limit. This source evidence does not establish
the actual physical stroke or polarity on the rig; verify those with the
operator before real gripper movement.

A confirmed `slow` or `live` run calls `prepare_motion()` to
open native SDK end-pose mode 0. The driver checks that mode before each pose
write, interpolates each arm's quaternion independently, and refuses stale or
wrong-frame feedback. `hold` first cancels the old trajectory and then uses
fresh measured poses; with stale feedback, it stops writing and requires the
operator to use the hardware stop if needed. The pose driver's default
`keep_enabled_on_exit: false` does not leave a heartbeat keeper behind.

For an operator-supervised short trial, copy the read-only YAML, enable
`driver.motion_enabled` in the copy, and keep the existing slow limits.
Start with `run --mode slow --episodes 1 --max-steps 16`; the CLI asks for
`yes`. At the template rate of 28.57 Hz, 16 control ticks take about 0.56 s
at the nominal cadence. Time spent waiting for inference can extend the run.
The template limits commanded translations in slow mode to 1 mm per arm per tick.
Both arms and grippers may receive model targets. Ctrl+C requests a software
stop: the loop holds before waiting for pending inference cleanup, and a
normal step limit also holds. The Quanta arm hold writes fresh measured poses
before returning, so process cleanup cannot discard a queued hold. It cancels
further gripper writes but does not send a gripper brake command. Blocking SDK
calls and hardware faults can delay/prevent a software stop; use the hardware
e-stop if the robot does not stop. Do not use `kill -9` as a normal stop, since
it bypasses cleanup.

Safety limits apply separately to each arm: `max_eef_step_m` is a 3D norm per
policy row and `max_eef_angle_rad` is a shortest-arc angle in radians. The
gripper is capped by `max_gripper_step_normalized` in the safety layer and
`max_gripper_step` in the driver, both per policy row. If a workspace is used,
configure `workspace_by_arm.left` and `.right` as separate `x/y/z` boxes in
their respective neutral frames. A shared `workspace` box is rejected for
this driver. The example intentionally has no workspace box until both
neutral-frame bounds are measured on the rig.

## Set up a new robot PC

```bash
robotctl detect                        # arm guess (from the CAN adapter) and cameras, with roles
robotctl sdk --driver piper --install  # pip installs what it can, prints the manual steps
robotctl models --gateway wss://pai-router.shlab.org.cn/gateway --embodiment piper   # models this robot key may use
robotctl init --gateway wss://pai-router.shlab.org.cn/gateway --model pi05_piper --out robots/piper-01.yaml
robotctl check --robot robots/piper-01.yaml
```

Or do the same in the browser: `robotctl ui [--robot robots/piper-01.yaml]`
opens a local console (127.0.0.1, with a start-up token) that walks through
connect to the gateway, identify the arm and cameras, SDK status, pick a model
(showing what the robot sends, what the gateway converts and what the robot
receives), write the YAML, self-check, and run. The console runs `dry_run` and
`slow` only; `live` stays `robotctl run --mode live` at the terminal.

Detection is a heuristic: ARX X5 is an slcan interface plus `/dev/arxcan*`,
Piper a `gs_usb` CAN adapter. `check` confirms it, since the driver reports
its own embodiment. Review detected camera roles against the actual views.
Use `front` for the scene, `wrist` for a single wrist and `wrist_left` and
`wrist_right` for dual wrists. Keep SDK stream names in the camera settings.
The robot offers every configured role in the handshake. Inference uses only
the requested views. `check` lists unused roles and flags missing ones.

## Use

One YAML per robot; see [robots/mock.yaml](robots/mock.yaml). It names the
gateway route (`gateway.model`) and nothing else about the model.

```bash
export VLA_MAAS_API_KEY=<this robot's key>
robotctl check --robot robots/mock.yaml        # hardware, cameras, handshake; never moves
robotctl run --robot robots/mock.yaml --instruction "pick up the red cube"            # dry_run
robotctl run --robot robots/mock.yaml --instruction "pick up the red cube" --mode slow
```

`run` starts in the file's `safety.start_mode` (`dry_run` unless set): commands
are filtered and counted but not sent. `slow` and `live` ask for confirmation.
Ctrl+C holds the arm. Each episode prints one JSON line with ticks, commands,
underruns, dropped rows, round trip, server and network time, and safety
counters (`--output` appends them to a file).

The software safety layer does not replace the hardware e-stop.

## Long-horizon tasks

`robotctl task` sends an instruction to the MaaS task orchestrator. See the
[cloud task example](../../examples/quanta_cloud_task/README.md) for a complete invocation.
The initial snapshot includes the actual `robot_hello` capabilities alongside
images and state, so routing can check this robot's cameras, sensors and action
spaces. The orchestrator assigns a route to each subtask. The client keeps one
`/act` WebSocket for the task and renegotiates the selected model's contract at
every subtask boundary; the gateway owns reusable model connections.

```bash
export VLA_MAAS_API_KEY=<tenant key>
robotctl task --robot robots/piper-01.yaml \
    --orchestrator http://maas-host:8810 \
    --instruction "pick the red tube, place it on the rack" \
    --mode dry_run
```

- `--orchestrator` defaults to `$MAAS_ORCHESTRATOR_URL`.
- `--ask-success` asks the operator after each subtask; without it, success
  means "the episode ran to completion", not a physical task verdict.
- `--no-replan` stops after a failed subtask instead of accepting a new plan.
- `--record episode.jsonl` writes plan/boundary/result events locally;
  `--record-frames` includes the first snapshot's camera frames (large).
- Ctrl+C cancels the task at its next subtask boundary and holds the arm.

The same loop is available from Python with `TaskClient` and one `PolicyClient`,
using `select_model(route, robot_hello)` between assignments. Include the real
capability declaration in `snapshot.robot_hello` when calling `create_task`.
For the Python `Robot` API, use `robot.use_model(route)` before each
`robot.run_episode(...)`: the SDK connects on first use and handles subsequent
model handshakes and adapter configuration over the same gateway connection.
It uses the already assigned route; it does not plan or score models.
The existing fixed-model `connect()` / `run_episode()` API is unchanged.

## Tests

```bash
pip install "./packages/vla-maas-protocol" "./packages/vla-maas-robot[test]"
cd packages/vla-maas-robot && python -m pytest -q
```

### Public and organisation-private models

A private model's `custom_...` ID works with the existing `Robot(model=...)`,
`connect()`, `use_model()` and `run_episode()` methods. Keep using the MaaS API
key; the provider credential stays on the server.

Task planning accepts `constraints={"model_pool": "all"}` (default), `"public"`,
or `"custom"`. The custom pool contains only the calling organisation's models;
`allowed_models` further narrows it. An empty eligible pool fails rather than
falling back to another pool. All subtask assignments are prepared before
execution, and successful result reports do not reroute the remaining plan.

```python
task = tasks.create_task(
    robot.robot_id, robot.driver.spec.embodiment, instruction,
    snapshot=snapshot,
    constraints={"model_pool": "custom", "allow_replan": False},
)
assignments = {a["subtask_id"]: a["route"] for a in task["assignments"]}
with robot:
    for subtask in task["plan"]["subtasks"]:
        robot.use_model(assignments[subtask["id"]])
        result = robot.run_episode(subtask["goal"], max_steps=600)
        # Report the measured outcome using tasks.result(...).
```

The CLI exposes the same choice with `robotctl task --model-pool custom ...`.

## Confirmed wet-lab actions

`robotctl wetlab actions` or `client.list_actions()` lists diagram numbers and approved plans.
With an operator present and a compatible runner, `robotctl wetlab action --runner proteinlab-1 --blocks 3 4 --watch`
executes the two steps of opening the fridge. The SDK equivalent is
`client.run_action(runner="proteinlab-1", instruction="Open the fridge door").wait()`.
Check for `finished` before continuing. A 409 response does not queue an action.
`client.plan_action(instruction, planner=adapter)` validates a model proposal without dispatching it.
The adapter takes a dict with instruction and actions and returns a dict with blocks.
The optional `model="sagevla-a2-g2"` selects a catalog route with no neural inference.
When recording and backflow are configured, each confirmed action triggers a separate capture
finalization and background upload. Check `recording.finished` for each node in the run logs.

## Wet-lab edge runner recording

`maas-edge-runner` (entry point `vla_maas_robot.wetlab_runner`) also serves
`recorder.start` / `recorder.finish` from the wet-lab workflow service. When
`MAAS_WETLAB_RECORDER_ENABLED=1` it starts the robot recording script over SSH
(`MAAS_WETLAB_RECORDER_SSH_USER` / `_SSH_PASSWORD`, serials from
`MAAS_WETLAB_ROBOT_SERIALS`), copies the session to
`MAAS_WETLAB_RECORDER_LOCAL_ROOT`, converts it with
`MAAS_WETLAB_RECORDER_CONVERTER` (`convert_run_to_lerobot_v3.py`), uploads it
to S3 with `MAAS_WETLAB_RECORDER_UPLOADER` (`upload_lerobot_dataset.py`,
credentials from `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` and
`MAAS_BACKFLOW_S3_ENDPOINT`), and reports the dataset to
`POST /v1/wet-lab-runs/{run_id}/recordings`. Requires the `pexpect`
dependency. See `tests/test_wetlab_recorder.py`.


## G2 recording and completion

When backflow is enabled, read `session_id`, `s3_path` and `manifest_uri` from the G2 result. Upload continues asynchronously. Wait for the parent index at `manifest_uri` to list all expected datasets before consuming the whole run. If the service reports Execution error. Do not send any further commands. stop submitting commands for the affected robot until an operator verifies recovery. The recorder logs script verification and capture startup separately as `verify_s` and `capture_ready_s`.

### WetLab calls

Use a new UUID as `idempotency_key` for each logical operation on act, g2_execute, run_action or create_run. Keep the original UUID and body on retries. A replay starts the trajectory at the beginning. If the run ID is known, use act_result. The G2 runner can keep ROS and GDK warm with MAAS_WETLAB_RECORDER_RESIDENT=1 and close each capture on confirmed feedback. The deployed retention policy keeps both new and existing recordings.

### Optional cleanup (disabled)

The dedicated G2 runner supports a single gzip tar stream over SSH with `MAAS_WETLAB_RECORDER_ARCHIVE=1`. A separate opt-in flag, `MAAS_WETLAB_RECORDER_CLEANUP_VERIFIED=1`, enables SHA-256 readback and cleanup of newly captured G202/G203 sessions. The recorder and uploader scripts must be upgraded together. Only a cleanly stopped capture with a matching receipt, matching local raw copy, verified dataset and positive service acknowledgement qualifies. The runner retains its raw copy. Check `robot_cleanup` in the local result and investigate any unconfirmed cleanup before taking manual action.

### G2 workflow sessions

See the [11-request guide](../../examples/wetlab/G2-Guide.md) for the two parallel branches.
Start with `Open the fridge door` and use the same API key for automatic grouping.
Alternatively, pass one lowercase UUIDv4 as `workflow_session_id` for all eleven `WetLabClient.act` or
`g2_execute` calls and a separate `idempotency_key` for each operation. Check
`client.g2_workflow(workflow_session_id)["workflow_status"]` before downloading.
Only `ready` confirms that `workflow_manifest_uri` indexes all 21 datasets.

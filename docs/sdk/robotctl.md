---
title: "robotctl"
description: "Inspect components, test robot configurations, and run client episodes from the command line."
---

The `vla-maas-robot` package installs `robotctl` into your Python environment. Activate that environment before running commands. Use `robotctl --help` or `robotctl <command> --help` to inspect options. The CLI uses the same components and loop as [`Robot`](robot.md).

## Begin with a mock file

Save the complete `mock.yaml` from the [robot-file reference](robot-file.md). List the installed component kinds, then check the file locally:

```bash
robotctl plugins
robotctl plugins --json
robotctl selftest --robot mock.yaml
```

`plugins` reports kind names and their source, without opening devices. `selftest` opens the configured driver, cameras and sensors and checks their interfaces without a gateway. The example uses only simulated components. If you use a configuration for a real robot, the check opens the devices listed in that file.

Start a local mock gateway in the first terminal:

```bash
robotctl mock-gateway --image front:224x224 --sensor wrist_ft:force --port 9000
```

Activate the same Python environment in a second terminal, then run:

```bash
robotctl check --robot mock.yaml
robotctl run --robot mock.yaml --instruction 'hold the current pose' --max-steps 30 --mode dry_run
```

Stop the mock gateway with Ctrl+C afterward. `check` opens the local components and completes a gateway handshake without sending observations. `run` prints one JSON summary per episode. A normal mock run reports `commands_sent: 0`, at least one inference, and `stopped: null`. Synthetic pose-hold outputs do not measure model quality. For a single script that starts and stops the mock gateway itself, see [integration testing](../guides/testing.md).

On a sensor-enabled route, `check` prints the sensor channels configured on the robot. To see what the model requests, inspect `requires.sensors` in the [model details](../api/catalog.md) or the `ServerHello` returned by `Robot.connect()`.

## Commands and useful options

| Command | Purpose and options |
| --- | --- |
| `plugins` | List driver, camera and sensor kinds; `--json` for structured output |
| `selftest --robot FILE` | Local component checks; `--command` invokes hold and also sends current joints where supported |
| `mock-gateway` | Pose-hold WebSocket stand-in; repeat `--image ROLE[:HxW]` and `--sensor NAME:CH1,CH2` |
| `check --robot FILE` | Local components plus gateway handshake |
| `run --robot FILE --instruction TEXT` | Episode loop; `--mode`, `--max-steps`, `--episodes`, `--output` |
| `home --robot FILE` | Driver-specific homing; requests motion confirmation |
| `detect` | Inspect attached arm/camera candidates; optional `--json` |
| `sdk` | Vendor SDK status; optional `--driver` and `--install` |
| `login --gateway URL` | Check an issued key and save it locally for this gateway |
| `whoami --gateway URL` | Inspect the key in use, including its robot binding and route access when reported; optional `--json` |
| `logout --gateway URL` | Remove the locally saved key for this gateway |
| `models --gateway URL` | Authorized catalog; optional `--model`, `--embodiment` and `--all` |
| `init --gateway URL --out FILE` | Generate YAML from detected hardware; inspect it before use |
| `scaffold --name NAME` | Generate a plugin package; optional `--out`, `--dof`, `--force` |
| `ui` | Local browser setup console; optional `--robot`, `--host`, `--port`, `--no-browser` |

`models` lists authorized `/act` routes by default. Add `--all` to include native OpenPI relays. Use `--model ID` to inspect the contract.

`init --check-model` warns if the route lacks `/act`, a required camera role is missing or the mock driver cannot execute the selected action space. After generating the file, use `robotctl check` to verify the full handshake.

`mock-gateway` defaults to `127.0.0.1:9000`, model label `mock`, joint-position space, horizon 10 and 30 Hz. Use `--space eef_pose` or `--space bimanual_eef_pose` for poses. Use `--horizon` and `--hz` to set the chunk length and control rate. A size such as `front:240x320` means height 240, width 320. The mock provides the WebSocket exchange, not HTTP catalog endpoints.

## Modes and summaries

`run` defaults to one episode of 600 ticks and uses `safety.start_mode` when `--mode` is omitted. `slow` and `live` can move hardware. If the CLI asks you to confirm motion, type the full `yes`; `y` is not accepted. `--yes` skips the prompt. Python's `Robot.run_episode` runs without that prompt. Use explicit `--mode dry_run` in initial checks.

In `dry_run`, the loop skips normal `driver.command` calls. Components can still connect and the loop can call `driver.hold` on failure or stale data. `selftest --command` can access actuators and asks for confirmation; the default selftest does not send a command. `home` and `run --home-first` use the driver's homing routine to move the arm, bypassing the normal safety step limit. The CLI rejects `--home-first` in `dry_run`.

`--output episodes.jsonl` appends a summary per episode. `--ask-success` asks for the outcome (`y` for success) and reports it to the gateway. Pressing Ctrl+C during `run` sets a local stop flag. The loop checks it at the start of the next tick. It still waits for the first inference and may not hold immediately. Use one episode at a time for hardware: with `--episodes` greater than one, a gateway or safety stop marks the run as failed but does not prevent the next episode on that connection. Inspect underruns, holds, safety clamp reasons and `stopped` using the [control-loop guide](../guides/control-loop.md).

## Gateway credentials

In a terminal, `robotctl login --gateway URL` prompts without echoing the key if neither `--key` nor the environment supplies one. Login verifies with `/v1/whoami` before storing the key. `--no-verify` allows storing it only when that endpoint returns HTTP 404, for an older gateway; it does not override an authorization failure. `logout` removes the saved key from this machine; it does not revoke the issued key or clear environment variables.

`whoami`, `models`, and the model check in `init` look for `--key`, then `--key-env` (default `VLA_MAAS_API_KEY`), then a saved login for that gateway. Robot-file commands follow the [YAML key order](robot-file.md). Prefer the prompt or your secret mechanism over typing a key into command history. See [access](../access.md) for hosted setup.

## Open the local browser console

```bash
robotctl ui --robot mock.yaml --host 127.0.0.1 --port 8765 --no-browser
```

Open the full URL printed by `robotctl`, including its `#token=...` suffix. Without the token the console still loads, but it rejects actions. This token authorizes access to the local console and is separate from the Baigong API key. Press Ctrl+C in the terminal to close the console.

The console shows which source supplied the gateway key. A key entered on the page takes precedence, then the YAML literal key, its named environment variable (or `VLA_MAAS_API_KEY` by default), its key file, and the gateway's saved login. The typed key stays in memory unless you choose to remember it; remembering it uses the same local store as `robotctl login`.

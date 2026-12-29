# MaaS-client

The user-side half of Baigong, the embodied
Model-as-a-Service: everything you install on the PC that drives your robot to
get action chunks from models served in the cloud. A robot connects to a Baigong
gateway with one API key, speaks one model-agnostic protocol (`maas-robot/2`)
and runs whichever model the operator routes it to.

```
 your robot PC (this repo)              Baigong cloud
┌───────────────────────┐ maas-robot/2 ┌──────────────────────┐
│ vla-maas-robot        │ ───────────▶ │ gateway: auth,       │──▶ model backends
│ driver, cameras,      │  wss + key   │ routing, adapters,   │   (π0.5, π0, ...)
│ safety, control loop  │ ◀─────────── │ dashboard            │
└───────────────────────┘ action chunks└──────────────────────┘
```

The client never depends on vllm, torch or the gateway; CI checks this.

## What is here

| Path | What it is |
| --- | --- |
| [`packages/vla-maas-protocol`](packages/vla-maas-protocol) | The standard Robot protocol `maas-robot/2`: [spec](packages/vla-maas-protocol/spec/robot_protocol.md), JSON schema, Python codec (numpy + msgpack only) |
| [`packages/vla-maas-robot`](packages/vla-maas-robot) | Generic robot client: driver / camera / sensor interfaces, safety filter, control loop, `Robot` Python API, conformance checks and `robotctl`. Built-in drivers include `mock`, `piper`, `arx`, `quanta_x1_pro`, `quanta_x1_pro_mock`, and `roboapi`. The `roboapi` driver accepts end-effector pose targets for [RoboAPI adapter arms](https://developers.pokebot.com/docs/roboapi/latest/hardware-adapters) such as UR5e, UR7e, FR3, and Panda. |
| [`docs/`](docs/introduction.md) | The documentation (Markdown, built into a [Docusaurus](https://docusaurus.io/) site from `website/`): getting started, the control loop, building your own robot, references. `make docs-serve` |
| [`Makefile`](Makefile) | Common commands: install, test, demo, robot checks and runs, docs. `make help` |
| [`.claude/skills/vla-maas-deploy-robot`](.claude/skills/vla-maas-deploy-robot/SKILL.md) | Step-by-step bring-up of a real arm (also usable by a coding agent): install, detect, robot YAML, CAN, check, `dry_run` |

## Install

The client and protocol are distributed from this repository. Both are version
0.3.0, MIT licensed, and require Python 3.10 or newer. The ARX X5 vendor binding
requires Python 3.11. Follow the [installation guide](docs/installation.md)
to install both packages from the same archive or checkout. For end-effector
state or actions, check the [model's pose conventions](docs/models/compatibility.md)
and handle any conversions on the device. Both packages use `maas-robot/2`.

No torch, vllm or gateway installation is needed. Choose hardware extras only
for the devices you use. The [Baigong 101 tutorial](docs/tutorials/maas-101.md)
uses your endpoint and API key to make one request without a physical robot.

From an implementation checkout, install the protocol and robot packages into
an active Python environment:

```bash
python -m pip install ./packages/vla-maas-protocol "./packages/vla-maas-robot[jpeg]"
```

The `jpeg` extra adds Pillow; `uvc`, `realsense`, and `piper` add the corresponding
camera or vendor SDK. See the installation guide for pinned Git URLs and the
full extra list.

## Quick start

Start with the endpoint and API key. [Service access](docs/access.md) explains
how to verify the key, find its assigned robot ID and discover the routes it
can use. [Baigong 101](docs/tutorials/maas-101.md) uses a downloadable
observation on an authorized demo route and does not load a robot driver.

```bash
# Use your assigned gateway URL, then use a route and robot ID from its responses.
robotctl login --gateway https://pai-router.shlab.org.cn/gateway
robotctl whoami --gateway https://pai-router.shlab.org.cn/gateway

robotctl detect                                    # arm and cameras; never moves the arm
robotctl sdk --driver piper --install              # vendor SDK status and install
robotctl models --gateway https://pai-router.shlab.org.cn/gateway    # models this key may use
robotctl init --gateway https://pai-router.shlab.org.cn/gateway --model pi05_piper \
    --robot-id piper-01 --out piper-01.yaml --check-model
robotctl check --robot piper-01.yaml               # hardware, cameras, handshake; no motion
robotctl run   --robot piper-01.yaml --instruction "pick up the red cube" --mode dry_run
```

Or do the same in a browser: `robotctl ui --robot piper-01.yaml` opens a
local console on 127.0.0.1 that walks through gateway, arm and cameras, SDK,
model contract, YAML, self-check and a `dry_run` or `slow` run.

Try it without hardware: [`packages/vla-maas-robot/robots/mock.yaml`](packages/vla-maas-robot/robots/mock.yaml) is a CPU-only simulated arm with
mock cameras. Choose a route with compatible cameras, dimensions, state and
actions. For a simulated dual arm use `kind: mock`, `embodiment: lab_dual`,
`dof: 12` and `gripper_channels: 2` in the driver settings. See
[compatibility checks](docs/models/compatibility.md) and
[camera resolution](docs/guides/cameras.md).

Select `--mode dry_run` explicitly for initial checks. Without that override,
a run uses the robot file's configured start mode. This suppresses normal
action commands; hardware initialization and hold behavior still depend on
the driver. Enable `slow` or `live` only through a validated, supervised robot
integration. See [safety and modes](docs/guides/safety.md).

More:

- [Robot client reference](packages/vla-maas-robot/README.md): modules, drivers,
  the robot YAML, Piper notes.
- [Real-arm bring-up](.claude/skills/vla-maas-deploy-robot/SKILL.md): CAN,
  `bringup.sh`, and how to read the latency and safety summary.
- [Protocol spec](packages/vla-maas-protocol/spec/robot_protocol.md), to write
  a client in another language.

## Supported arms

| Driver | Arm | Status |
| --- | --- | --- |
| `mock` | CPU-only simulated arm | CPU tests |
| `piper` | AgileX Piper over CAN (`piper_sdk`) | End-to-end run with π0.5 passed on a real arm |
| `arx` | ARX X5 over slcan (realarm's `bimanual` stack, Python 3.11) | Delta-pose path runs on the real arm in `slow`; open issues in the Baigong status |
| `quanta_x1_pro` | Quanta X1 Pro dual arm, vendor gRPC SDK and ROS 2 (`[quanta]`) | CPU tests with a fake vendor SDK; verify access and hardware compatibility before running |
| `quanta_x1_pro_mock` | Simulated Quanta X1 Pro with mock cameras | CPU tests, no vendor runtime |

Any other arm: the client is not tied to these. Implement `RobotDriver`,
`Camera` and `Sensor` for your SDKs in your own package, register them as
entry points, and use them from a robot file or from Python; see the
[developer guide](docs/guides/plugins.md).

```bash
robotctl scaffold --name myarm --out maas-myarm      # a plugin package with stubs and conformance tests
robotctl plugins                                     # every driver / camera / sensor kind installed
robotctl selftest --robot robots/myarm-01.yaml       # check the configured hardware; no gateway
robotctl mock-gateway --image front:224x224          # separate terminal; Ctrl+C stops
```

## Documentation

The unified English and Simplified Chinese documentation is maintained here:
English Markdown in [`docs/`](docs/introduction.md), translations and the
Docusaurus application in [`website/`](website).

Start with [Baigong 101](docs/tutorials/maas-101.md), then the [Robot API](docs/sdk/robot.md),
[custom components](docs/guides/plugins.md), and
[hardware bring-up](docs/guides/real-arm.md). The lower-level
[PolicyClient](docs/sdk/policy-client.md) and [wire messages](docs/sdk/messages.md)
remain available for applications with their own controller.

Node 22 is recommended (minimum 20); website setup does not require installing
any Python packages:

```bash
cd website
npm ci
npm run build
npm run serve -- --host 0.0.0.0 --port 14022
```

Open `/` for English and `/zh-CN/` for Chinese. Development preview uses
`npm start` or `npm run start:zh`. From the repository root, the Makefile also
supports `make install-docs docs-build` and
`make docs-preview DOCS_PORT=14022`. See the [website README](website/README.md)
for static hosting, subpaths, editing, and verification.

## Development

For Quanta tasks that switch between pose and joint control, follow the
[sequential process guide](tools/quanta_process_switch.md). The
[three-subtask cloud example](examples/quanta_cloud_task/README.md) includes
read-only worker profiles, route selection and a supervised run in which the
operator confirms each subtask's result.

The [Makefile](Makefile) holds the common commands; `make help` lists them all.
It manages a uv venv in `.venv`, so nothing needs to be activated.

```bash
make install-dev      # both packages, editable, with test dependencies (EXTRAS=piper,realsense,...)
make test             # protocol and robot pytest suites
make demo             # mock gateway + mock robot: check and one dry_run episode, offline
make check            # tests, no server packages, docs build: what CI checks
```

Without make:

```bash
pip install "./packages/vla-maas-protocol[test]" "./packages/vla-maas-robot[test]"
(cd packages/vla-maas-protocol && python -m pytest -q)
(cd packages/vla-maas-robot && python -m pytest -q)
```

(`uv pip install` with the same first line works too.)

The protocol package is shared with the Baigong gateway, which consumes this
repository as a git submodule. A protocol change must stay compatible with
the gateway: bump `vla_maas_protocol/version.py` as described there, then
update the submodule pointer in the gateway repository and run its gateway tests.

History: these packages moved here from the gateway repository with their git history
(`git log -- packages/vla-maas-robot`).

## License

[MIT](LICENSE), for the repository and both Python packages.

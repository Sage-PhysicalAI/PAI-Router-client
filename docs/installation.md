---
title: "Install the Python SDK"
description: "Install the pinned MaaS-client packages and verify the Python environment."
---

Use the MaaS-client archive or checkout you received. [Baigong 101](tutorials/maas-101.md) was tested with the SDK from commit `78f9b2ed595d5e64db47bfb80d7e00b5c259beb7`, with both packages at version `0.2.0`. An archive with newer docs may come from a later commit and still contain the same SDK. If you don’t have a copy yet, use your repository access to get it from [PJ-EAI/MaaS-client](https://github.com/PJ-EAI/MaaS-client).

If you have a source archive, extract it and open a terminal in the directory that contains `packages/`. You can install from there without accessing GitHub. You need Git only for a checkout or Git install.

## 1. Create a Python environment

Create a separate environment for your robot application with Python 3.10 or newer. The ARX X5 vendor binding needs CPython 3.11. You can run the mock examples without vendor software.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip --version
```

## 2. Install both packages at the same revision

With the environment active, run this from the client directory:

```bash
python -m pip install ./packages/vla-maas-protocol "./packages/vla-maas-robot[jpeg]"
```

The `[jpeg]` extra adds Pillow for JPEG encoding and image resizing. Pip may need network access to fetch dependencies.

To reproduce Baigong 101 from Git, clone the repository with your GitHub account, check out the tested revision, and then run the install command above:

```bash
git clone https://github.com/PJ-EAI/MaaS-client.git
cd MaaS-client
git checkout --detach 78f9b2ed595d5e64db47bfb80d7e00b5c259beb7
```

For RoboAPI, install from `6ec365f44c93684ffedace1fe316e42be1bdfcea` or a later revision that contains the [RoboAPI homing fix](https://github.com/PJ-EAI/MaaS-client/pull/8). Use that revision for both packages in the install command. The Baigong 101 revision predates the driver, even though both revisions report version `0.2.0`. Install the [RoboAPI adapters for your hardware](sdk/robot-file.md#roboapi) separately.

If you made the virtual environment before changing directories, keep that environment active. You only need the client repository.

## Verify the environment

```bash
python -c 'from vla_maas_robot import Robot; from vla_maas_robot.client import PolicyClient; from vla_maas_protocol import RobotHello; print("SDK imports OK")'
python -m pip show vla-maas-protocol vla-maas-robot
robotctl plugins
```

The commands check your imports and list the local component types without connecting to a robot or signing in to Baigong. Both packages should report `0.2.0`. If you report a problem, include the commit you installed, since the package version doesn’t identify the source checkout.

## Hardware dependencies are optional

The core client uses NumPy, MessagePack, PyYAML and synchronous WebSockets. It has no torch, vllm, gateway or GPU dependency. Both Python packages use the MIT license.

| Robot extra | Adds | Needed for |
| --- | --- | --- |
| `jpeg` | Pillow | JPEG transmission and image resizing |
| `uvc` | OpenCV, headless package | USB camera capture |
| `realsense` | `pyrealsense2` | Intel RealSense cameras |
| `piper` | `piper_sdk>=0.6` | AgileX Piper driver |
| `quanta` | gRPC, protobuf and Pillow | Quanta X1 Pro vendor SDK and cameras |

For hardware that needs more extras, replace `[jpeg]` with a list such as `[piper,realsense,uvc,jpeg]`. ARX uses its own vendor software; there is no `arx` extra. The mock components and recorded-observation example don’t need camera or arm SDKs.

If an import fails, run `python -m pip --version` and check that pip and the Python interpreter belong to the same environment. Once the imports work, follow [Baigong 101](tutorials/maas-101.md) to make a request with your endpoint and key.

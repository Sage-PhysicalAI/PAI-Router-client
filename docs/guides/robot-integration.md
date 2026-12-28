---
title: "Connect a robot application"
description: "Bring a local robot driver and controller from recorded-data validation to controlled execution."
---

Use [`Robot`](../sdk/robot.md) to run drivers, cameras and sensors with the SDK control loop. If your application already has a controller, use [`PolicyClient`](../sdk/policy-client.md) to exchange messages with the service. Verify the physical contract in either case. `PolicyClient` alone never commands an actuator; `Robot` can command its configured driver in execution modes.

Use [Baigong 101](../tutorials/maas-101.md) to check service access without hardware, and [component testing](testing.md) to check your local components. Once you replace a mock with a real driver, the application can access hardware before the first inference request.

## Establish the physical contract

Record the embodiment ID, joint order and signs, gripper channel order, camera roles and viewpoint, preprocessing, supported action space, and controller frame conventions. Compare them with the assigned model contract. For end-effector control, identify the tool reference point and robot base frame precisely. Match the observation crop, orientation representation and control rate to the training convention; image dimensions or joint count alone are insufficient.

Use [the compatibility checklist](../models/compatibility.md) to declare the robot's actual capabilities in `RobotHello`. Adding fields the robot cannot support can cause a dangerous mismatch later.

## Implement and check local components

Built-in drivers cover mock, Piper, ARX and Quanta X1 Pro integrations, including a simulated Quanta driver. Custom arms use the [`RobotDriver`, `Camera` and `Sensor` interfaces](plugins.md). Keep vendor libraries behind those components. The driver reports physical units and absolute target support, while the adapter handles protocol gripper normalization, image resizing and configured base transforms.

Use a [robot YAML file](../sdk/robot-file.md) for a reproducible configuration, or pass component objects directly to Python. In the file, specify the intended route and actual device IDs. Use measured calibration values and verified local limits. Review the file from `robotctl init` before opening hardware. Only simulated drivers get mock cameras automatically when detection finds none. `Robot` supports a combined joint vector and multiple gripper channels when the driver declares them. Contracts with multiple end-effector poses or mobile-base fields need a [lower-level controller](../examples/bimanual.md).

Run conformance checks first. `robotctl selftest --robot FILE` needs no gateway and sends no normal command by default, but it opens the configured hardware. Its `--command` option sends the current joint target where supported and invokes hold. Neither passing conformance nor receiving compatible metadata proves safe physical operation.

## Validate inference in stages

1. Capture an observation without enabling policy-driven motion. Preview every image and inspect state values and units.
2. Replay recorded data through inference. Inspect target shapes, absolute positions, opening fractions, and jumps from the measured pose.
3. Run your local controller with prediction logging enabled and actuator execution disabled. Verify scheduling, stale-row decisions, limits, and interruption handling.
4. Conduct a supervised hardware check under the speed and workspace constraints approved for your robot setup.

The [hosted quickstart](../tutorials/maas-101.md) stops at stage 2 and contains no driver calls. For an assembled integration, `robotctl check --robot FILE` verifies components and the gateway handshake; then an explicit `robotctl run ... --mode dry_run` checks the loop. This still accesses the configured devices, and the loop may call hold on a stop or stale data.

`Robot.run_episode(..., mode="dry_run")` suppresses normal action commands. If you omit the mode, the run uses the file's `safety.start_mode`. Check that setting before running. `slow` and `live` enable commands; the Python API does not ask for confirmation. The CLI prompts unless `--yes` is supplied. For real hardware, get operator approval, clear the workspace, verify that hold works and keep the hardware emergency stop available.

## Verify the failure path

First simulate a network disconnection, a request timeout, an invalid observation, a service `stop`, and a stop by the local operator. Confirm what the driver actually does during hold, process exit and connection cleanup. Some vendor stacks can release torque on close; the motion-enabled Quanta driver can leave the arms enabled via its exit heartbeat when `keep_enabled_on_exit` is set. On hardware, inspect the outcome of each episode before starting another. Network stop notifications are delivered in response to observations and cannot replace a local emergency stop.

If targets are well formed but physically wrong, review conventions before adjusting smoothing or speed. Camera crops, joint ordering, gripper normalization, or base-versus-tool frames can each explain a large error. Record the session ID and contract revision alongside the observation so the issue can be reproduced. See [reliability](reliability.md) for request recovery and useful diagnostics.

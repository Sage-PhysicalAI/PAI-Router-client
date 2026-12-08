---
title: "Introduction"
description: "Connect your robot application to the hosted Baigong policy API."
---

Baigong runs inference for robot policies. Send camera images, measured robot state, and a task instruction. Baigong returns a sequence of action targets. Your local controller decides how to check and execute them.

The Python SDK is available from [PJ-EAI/MaaS-client](https://github.com/PJ-EAI/MaaS-client). It includes the protocol, drivers, cameras, sensors, a control loop, and test tools. The gateway and models run separately in the Baigong service. Installing the SDK gives you neither a local model nor access to a hosted route.

The examples use the SDK from commit `78f9b2ed595d5e64db47bfb80d7e00b5c259beb7`. Both `vla-maas-robot` and `vla-maas-protocol` are at version `0.2.0` and use the MIT license. Use the client download you were given and follow the [installation guide](installation.md).

## The request path

1. Query the HTTP catalog to find a model route your API key can access.
2. Check the route's requirements for your robot: cameras, state fields, action space, and timing.
3. Open an authenticated WebSocket session and agree on capabilities during the handshake.
4. Send one observation and wait for the reply.
5. Inspect the returned targets. If you pass them to your control loop, validate them first.

Inference runs over an open WebSocket connection. Requests and replies use binary MessagePack with NumPy-compatible arrays. The HTTP endpoints list models and robot types (called embodiments); they don’t run inference.

Use [`Robot`](sdk/robot.md) to assemble a driver, cameras, and sensors, manage the connection, and run the local control loop. With [`PolicyClient`](sdk/policy-client.md), the SDK handles the network exchange and your application builds observations and executes the targets. Both use `maas-robot/1`.

## Choose a starting point

Once you have an endpoint and API key, [Baigong 101](tutorials/maas-101.md) takes you through [installation](installation.md), [sign-in](access.md), and one authenticated request. The example prints the targets without loading a robot driver.

If you’re choosing a model for a robot, start with [model compatibility](models/compatibility.md). Then check the [camera requirements](guides/cameras.md), [state conventions](guides/state.md), and [control loop](guides/control-loop.md). Matching tensor shapes alone can’t tell you whether a policy suits your hardware or task.

To integrate new hardware, implement the [driver, camera, and sensor interfaces](guides/plugins.md), then [test the components](guides/testing.md). The SDK checks limits and offers a `dry_run` mode. You still need to implement safe hold behavior and emergency stop, calibrate the hardware, and get operator approval. A valid response shows that the exchange met the software requirements. You still need to verify that the robot can perform the task safely.

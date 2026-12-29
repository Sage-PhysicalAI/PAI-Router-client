---
title: "Frequently asked questions"
description: "Clarify the hosted service boundary, SDK availability, robot compatibility, and inference behavior."
---

## What does Baigong return?

A policy response contains a chunk of absolute action targets for future control steps. Your application validates the targets and schedules them on its local controller. The service can also reply to an observation with `stop` or an error. Baigong does not directly command hardware through `PolicyClient`.

## Where do I get the SDK?

Use the MaaS-client download you were given. If you have access, you can also install from [the MaaS-client repository](https://github.com/Sage-PhysicalAI/PAI-Router-client). [Installation](installation.md) covers both paths and identifies the SDK revision used to verify the examples. You do not need the service repository.

## Do I need a robot or API key for the first call?

[Baigong 101](tutorials/maas-101.md) sends a request to your Baigong endpoint, so it needs an API key and a compatible authorized route. The example only inspects action targets, so no physical robot or GPU is needed. You can [verify the SDK installation](installation.md) before you receive service credentials.

## Should I use Robot or PolicyClient?

Use [`Robot`](sdk/robot.md) if you want the SDK to run the control loop with your driver, cameras, sensors and adapter. If your application already builds observations and executes actions, use [`PolicyClient`](sdk/policy-client.md) for the blocking network calls. `Robot` supports multichannel grippers, including the two channels on Quanta X1 Pro. Its adapter still uses one end-effector pose and does not drive a mobile base. See [plugins](guides/plugins.md) for other hardware.

## Can I use a familiar model name or any robot?

Use a route ID from your authorized catalog. For that route and embodiment, check the camera requirements, state order, gripper conventions, action space and supported tasks. A model-family name alone cannot tell you any of those. Then validate the recorded data. See [compatibility](models/compatibility.md).

## Is there HTTP inference or an async SDK?

Use HTTP for identity and the model catalog. Inference uses the WebSocket `/act` endpoint. The Python `PolicyClient` is blocking, permits one request in flight, and has no async interface or automatic retry/reconnect loop.

## Does the gripper field contain meters?

No. It contains normalized opening per channel: 0 closed and 1 open. Joint angles use radians. End-effector XYZ and mobile-base XY use meters; orientations use the conventions in [state preparation](guides/state.md).

## Does the SDK automatically read my API key?

`Robot` can read the default environment variable or a login saved for the gateway. A robot YAML file can specify other key sources. `PolicyClient` and `Catalog` require the application to pass `api_key` explicitly. See [access](access.md) and the [robot-file reference](sdk/robot-file.md).

## Does dry_run guarantee that no hardware code runs?

`dry_run` suppresses the loop's normal `driver.command` calls. Opening a real configuration still connects its driver, cameras and sensors; stale data, errors and stopped episodes can call `driver.hold`. Only the all-mock examples guarantee that no real hardware is involved. `Robot.run_episode` defaults to the configured `safety.start_mode`, initially `dry_run`, so use an explicit mode during testing. Python does not prompt before `slow` or `live`; those modes can move a real arm.

## Must I execute the entire chunk?

Use your verified control policy to decide how many targets to execute before taking another observation. Schedule targets relative to the observation time and reject stale or invalid rows. Keep local checks active during execution, even if the model predicts more steps.

## Can I add cameras or other sensors?

Yes. The client accepts standard and custom camera roles, camera plugins, and named sensor channels such as force, torque or tactile readings. The model contract must request those inputs; adding them locally does not make a model use them. See [cameras](guides/cameras.md), [sensors](guides/sensors.md), and [plugins](guides/plugins.md).

## Does reset move the robot home?

No. `reset()` requests a policy-side reset; its effect depends on the backend. Physical homing, scene reset, controller hold, and emergency stop are local integration tasks. `episode_result(success)` reports the observed outcome; it does not validate success for you.

## Where are pricing, signup, training, or service guarantees?

Ask your Baigong contact about access and commercial requirements. This manual covers hosted inference and client integration; it does not confirm pricing, signup, training availability or service guarantees.

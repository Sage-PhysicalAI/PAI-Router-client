---
title: "Models and quotas"
description: "How model routes, model cards, action chunks and quotas work, and what the Models page in the user console shows."
---

## Model routes

Connect using a model route ID. The route selects the checkpoint, model type, `/act` contract, backend replicas and revision.

Use the gateway and tenant key from [Quickstart](getting-started.md). The catalog lists standard `/act` routes available to this key by default. Add `--all` for all authorized routes. Open a candidate route to compare the contract with your device.

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

```bash
read -r -p 'Route ID to inspect: ' MAAS_MODEL
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

A checkpoint can have several configurations. Multiple robot types can also use the same route.

## Model cards

The `card` in the route details describes the model interface. Use the [model-card examples](custom-models.md#model-card) to check the following.

- `io.images` lists required camera roles. Fixed sizes give height then width. `size: any` preserves each view's input resolution up to 1,166,400 pixels per image.
- `io.state` and `io.action.layout` list fields and dimensions in order. Check the action space, frames, control rate and chunk length.
- `adapter` describes conversions between the gateway and the upstream service, such as camera keys, pose format and gripper range.
- A public card's `support_embodieds` records previous integrations. Other devices meeting the contract can also use an authorized route. Verify performance separately on your hardware.

For an FR3 route, `requires.images.wrist` gives the target height and width of the wrist image, and `requires.state` asks for the end-effector pose and gripper. A six-axis mock, an FR3 and a simulated Panda use different action contracts. A `libero_panda` route marked **simulation only** may declare `libero_osc`; ask the service operator about the task, normalization range, axis order, gripper direction and step rate.

Use `robotctl check` to compare your configuration with the model requirements. A camera role, DOF or action space mismatch returns 4400 during the handshake. For image and action examples, see [API reference](api.md).

## The Models page in the console

The user console's **Models** page has two sections, both scoped to the current organization.

**Planner model API** splits long tasks. Calling a model directly with `robotctl run` needs only the organization gateway and tenant key. The planner defaults to the Booksage-Duanyan (书生·端砚) OpenAI-compatible endpoint. The address is prefilled with `https://discovery-api.intern-ai.org.cn/v1`, and the default model is `intern-s2`. Create an API key in the [Duanyan console](https://discovery.intern-ai.org.cn/docs/userCenter/api-key), paste it and enable the planner. Until you enable it, the orchestrator uses the platform's default planner. You can also replace the address and model with another OpenAI-compatible service. Text-only models such as `Atria-Dawn` and `glm-5.3` automatically turn off scene graphs. Organization owners, organization admins and platform admins can change these settings. A saved API key can be replaced or cleared; its value stays hidden.

**Available sub-models** lists public and custom models for your organization. Public models are read-only. Dream-1 and Wall-X each have a single entry. Switch configurations to see each route and its model-card YAML. The two SageVLA-A2 fine-tunes have separate entries. Users with management permission can edit custom models.

The card ID can differ from the route ID. Copy the selected route ID into `gateway.model`. Check the route's contract and `backends_up` count, then verify inference with a handshake and an action reply.

## `/act` and `/openpi`

| Endpoint | Best for | Behavior |
| --- | --- | --- |
| `/v1/robot/<model>/act` | The standard robot client | The gateway translates observations and actions; the robot uses a model-independent protocol |
| `/v1/robot/<model>/openpi` | Native OpenPI clients | The gateway only routes and forwards; the client and model agree on the frame format |

`robotctl check/run` use `/act`. A route that only offers the native OpenPI interface is used through the `/openpi` contract.

## Action chunks and latency

The model returns an action chunk covering a period of time. The robot control loop executes it at `control_hz` and requests the next chunk when the remaining row count drops below `prefetch_threshold`.

Supply is sufficient when:

```text
round-trip latency < prefetch_threshold / control_hz
```

At 30 Hz, 20 executable targets cover about 667 ms. The real budget depends on the number of rows in each chunk, their arrival time and the remaining targets. Use `rtt_p99_ms` to see slower round trips, `dropped_rows` to count expired rows, and `underruns` to count cycles with nothing executable queued. For reading server and network time, see [Troubleshooting](troubleshooting.md).

The platform can batch requests from several robots; clients keep sending over the same protocol.

## Quotas

The platform can limit:

- concurrent sessions per tenant;
- monthly requests;
- the model scope of each key;
- the `robot_id` bound to each key.

Check concurrency and monthly limits under **Quotas and settings**, and usage by key, route and UTC date under **Usage**. Contact the platform administrator to raise a quota.

## Custom model access

You can also connect your organization's own OpenAI / Anthropic model APIs, configure the robot and the model-card YAML, then call it by ID from MaaS-client or add it to the automatic model pool. Public and custom models are marked on their cards; custom configuration is visible only to the current organization.

For the full steps, copyable YAML examples, field reference, HTTP payloads and client calls, see [Custom models](custom-models.md). The same page is available from the documentation sidebar.

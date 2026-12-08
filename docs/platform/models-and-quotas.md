---
title: "Models and quotas"
description: "How model routes, model cards, action chunks and quotas work, and what the Models page in the user console shows."
---

## Model routes

Enter a model route ID when you connect. A platform administrator configures the route, which sets:

- the checkpoint and model type;
- which robot types may connect;
- which `/act` action contract is used;
- the backend replicas and the current revision.

Query with the gateway and tenant key from [Quickstart](getting-started.md). The default catalog lists the standard `/act` routes this key can use. Add `--all` to see every authorized route. Pick the ID that matches your robot type, then open its details.

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

```bash
read -r -p 'Route ID to inspect: ' MAAS_MODEL
```

```bash
robotctl models --gateway "$MAAS_GATEWAY" --model "$MAAS_MODEL"
```

One checkpoint can have several routes, each serving a different robot type, client or action contract.

## Model cards

A standard robot route's model card gives the contract. In the list, `card` is an identifier; in the details you can read the card itself.

- the required camera roles and image sizes;
- state fields and sensor channels;
- the action space (`joint_pos`, `eef_pose`, and so on) and action segments;
- absolute or delta actions;
- `control_hz` and horizon;
- the supported robot types.

For an FR3 route, `requires.images.wrist` gives the target height and width of the wrist image, and `requires.state` asks for the end-effector pose and gripper. A six-axis mock, an FR3 and a simulated Panda use different action contracts. A `libero_panda` route marked **simulation only** may declare `libero_osc`; ask the service operator about the task, normalization range, axis order, gripper direction and step rate.

Use `robotctl check` to compare your configuration with the model requirements. A camera role, DOF or action space mismatch returns 4400 during the handshake. For image and action examples, see [API reference](api.md).

## The Models page in the console

The user console's **Models** page has two sections, both scoped to the current organization.

**Planner model API** splits long tasks. Calling a model directly with `robotctl run` needs only the organization gateway and tenant key. The planner defaults to the Booksage-Duanyan (书生·端砚) OpenAI-compatible endpoint. The address is prefilled with `https://discovery-api.intern-ai.org.cn/v1`, and the default model is `intern-s2`. Create an API key in the [Duanyan console](https://discovery.intern-ai.org.cn/docs/userCenter/api-key), paste it and enable the planner. Until you enable it, the orchestrator uses the platform's default planner. You can also replace the address and model with another OpenAI-compatible service. Text-only models such as `Atria-Dawn` and `glm-5.3` automatically turn off scene graphs. Organization owners, organization admins and platform admins can change these settings. A saved API key can be replaced or cleared; its value stays hidden.

**Available sub-models** lists the public and custom models available to the organization. Click a public model to see its name, description, model type, supported robot types, route and model-card YAML; public models are read-only. Click a custom model to see its configuration; users with management permission can edit it.

A model-card ID is not necessarily the route name used for calls. Query the gateway catalog with the current key, filter by robot type, and check the contract and `backends_up` in the details. Historical usage and ended sessions in the live view reflect calls at that time; verifying that inference works now needs this handshake and action reply.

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

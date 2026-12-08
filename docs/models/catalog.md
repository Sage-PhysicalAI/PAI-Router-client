---
title: "Choose a model"
description: "Read your authorized catalog and select the correct model and embodiment contract."
---

Choose a route whose input and output contract and intended task fit your robot application. The model family name alone does not tell you where to place cameras, how to order joints and gripper channels, or which training conditions the robot needs to match.

The catalog is specific to your API key. After [verifying service access](../access.md), list visible routes with the same saved login:

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

The CLI summary shows route IDs and names. Use the detail command below to see `act` and the input and output contract.

## Read a catalog entry

Each catalog API entry includes an `id`, a `display_name`, and an `act` flag. Pass the `id` as the `model` argument to `PolicyClient`. `act: true` identifies a route with the standard inference interface. You still need to check whether the route is available and fits your task. Skip `act: false` routes when using `PolicyClient`.

When a route restricts embodiments, `embodiments` lists the allowed IDs. A `null` value means the route advertises no explicit allow-list. You still need the handshake to confirm compatibility. `client_sdk` tells you what the route expects from a client. It is neither a download URL nor proof that a particular client is compatible.

To narrow the list and inspect a route:

```bash
robotctl models --gateway "$MAAS_GATEWAY" --embodiment YOUR_EMBODIMENT
robotctl models --gateway "$MAAS_GATEWAY" --embodiment YOUR_EMBODIMENT --model "$MAAS_MODEL"
```

Specify the same embodiment in the catalog detail request and the inference URL. The list filter checks declared allow-lists. A successful detail request alone does not confirm that the route accepts your embodiment. See [catalog behavior](../api/catalog.md).

## Inspect the contract

Read `requires.images` for camera roles and `[height, width]`, and `requires.state` for required measured fields. Read `provides.space`, `provides.fields`, `provides.horizon`, and `provides.control_hz` for the returned targets.

If the contract includes `requires.sensors`, it lists the required sensors and
channels. The gateway and route must both support any custom camera roles or
sensors you use. Updating the client alone does not add those inputs to a hosted
model. See [sensor inputs](../guides/sensors.md).

The detail response may include a model card with descriptions and client hints. Save the route ID and contract revision so you can reproduce the integration. The advertised horizon is metadata and can be provisional. Read the session contract from `server_hello` and count rows in the returned arrays.

This guide gives no fixed public list or guarantee of availability. If a route you expect is missing, confirm the exact route ID and your key's permissions with your Baigong contact. Check [compatibility](compatibility.md) before sending observations.

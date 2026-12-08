---
title: "Service access"
description: "Verify your API key and discover model routes from the supplied endpoint."
---

After [installing the Python SDK](installation.md), use the Baigong service endpoint and API key you received to check your credentials and list available model routes. These checks don’t send images or run inference, and you don’t need a robot or the server repository.

## 1. Set the service base URL

Set the service origin: the scheme, host, and port if you were given one. Replace `https://YOUR_SUPPLIED_SERVICE_HOST` with that address. Leave out paths such as `/v1/robot/.../act` and `/v1/models`; the SDK adds them. The Python catalog drops path prefixes, so if your URL requires one, ask your contact for the supported origin. Use HTTPS or WSS for a remote service. A local mock can use `http://127.0.0.1:PORT`.

```bash
export MAAS_GATEWAY='https://YOUR_SUPPLIED_SERVICE_HOST'
```

## 2. Verify the key

```bash
robotctl login --gateway "$MAAS_GATEWAY"
robotctl whoami --gateway "$MAAS_GATEWAY" --json
```

Paste the API key at the login prompt. The terminal won’t show what you paste. If `VLA_MAAS_API_KEY` is set, the CLI reads it and skips the prompt. Login checks the key with `GET /v1/whoami` and saves it locally for that gateway. See [robotctl](sdk/robotctl.md) for where it’s saved and how to use `logout`. To avoid saving the key, supply it through the environment without running login.

If the response includes a `robot_id`, use it as returned. An unbound key doesn’t identify a physical robot. Use the ID assigned to your integration, or a unique test ID if the service accepts test identities. A successful identity check only tells you who signed in. To check whether you can start inference, look at the allowed models and, for tenant keys, the status and quota flags.

An older gateway may return 404 for `whoami`. It may also return 401 for a robot key that can still list models. Check the service origin, then set `VLA_MAAS_API_KEY` and try the catalog. If listing models works but identity lookup doesn’t, ask your contact for the robot ID. If neither works, see [troubleshooting](troubleshooting.md).

## 3. Discover a route

```bash
robotctl models --gateway "$MAAS_GATEWAY"
```

Copy a route ID from the list. Display names and model family names won’t work. Follow [Choose a model](models/catalog.md) to see the details for your robot type. The downloadable sample needs an authorized [matching demo route](tutorials/maas-101.md#choose-a-route). The list may be empty, and some routes it shows may not offer `/act`.

In the same terminal, set the route ID and the robot ID separately:

```bash
export MAAS_MODEL='YOUR_MODEL_ROUTE_ID'
export MAAS_ROBOT_ID='YOUR_ROBOT_ID'
```

The examples define three `MAAS_*` variables. The SDK doesn’t read them by default. The replay script accepts a saved login or `VLA_MAAS_API_KEY`. Pass the key explicitly when constructing `Catalog` or `PolicyClient`. `Robot` and [robot files](sdk/robot-file.md) can read the key from their configured sources.

When making HTTP calls or a WebSocket upgrade directly, send this header:

```http
Authorization: Api-Key YOUR_API_KEY
```

The service also accepts `Bearer`. Keep the key out of shared files, examples, screenshots, and support logs. Once you have the route and robot ID, try your [first inference request](tutorials/maas-101.md#choose-a-route).

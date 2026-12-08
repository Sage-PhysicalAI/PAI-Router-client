---
title: "HTTP catalog"
description: "List authorized models, inspect contracts, and retrieve embodiment capabilities."
---

Send authenticated HTTPS GET requests to the catalog to choose a model and prepare the robot's capability declaration. Catalog responses are JSON. For inference, open a [WebSocket session](session.md).

For Python discovery and a complete contract-checking walkthrough, see [the Catalog helper](../sdk/catalog.md).

```http
Authorization: Api-Key YOUR_API_KEY
```

## Endpoints

| Method and path | Response |
| --- | --- |
| `GET /v1/whoami` | The supplied key’s identity, binding, and visible routes |
| `GET /v1/models` | `{"models": [...]}` containing routes visible to your key |
| `GET /v1/models?embodiment=ID` | The visible list filtered by an advertised embodiment allow-list |
| `GET /v1/models/MODEL_ID?embodiment=ID` | Model details and, for a standard inference route, its advertised contract |
| `GET /v1/embodiments` | `{"embodiments": [...]}` containing embodiment cards |
| `GET /v1/embodiments/ID` | One embodiment card |

Use your integration's embodiment ID in both the detail request and the WebSocket URL. The list endpoint filters by the advertised allow-list. The detail endpoint can still return `200` with the default contract for an unrecognized embodiment. If you omit the embodiment, the detail response may use the first embodiment on the model card, while the session uses the base contract.

Embodiment cards describe robot types. A card can exist without a compatible route visible to your key, and a compatible route can work without an embodiment card.

## Check your key {#check-your-key}

```bash
curl --fail-with-body -H "Authorization: Api-Key ${VLA_MAAS_API_KEY}" "${MAAS_GATEWAY%/}/v1/whoami"
```

Set `MAAS_GATEWAY` to the HTTPS base URL you were given. The response contains the key's `kind` (`robot`, `tenant`, or `operator`) and `models`, the route IDs currently visible to that key. For a robot key, the response includes the bound `robot_id`. For a tenant key, it also includes `tenant`, `key_id`, `status`, `max_sessions`, and `over_quota`. A value of `robot_id: null` means the key has no fixed binding. The gateway can recognize a tenant key and still report a suspended status and an empty model list. This lookup sends no observations and does not check live session capacity.

If `whoami` returns `404`, or returns `401` while `GET /v1/models` accepts the same key, the gateway may predate the endpoint. Use `GET /v1/models` to check model access and confirm the robot ID with your Baigong contact.

## Model fields

A model list entry includes `id`, `display_name`, `act`, `embodiments`, `client_sdk`, `revision`, and `card_rev`. `live_robots`, when present, counts active standard robot sessions on the route. It does not report available capacity or acknowledge closure of a specific session. Some metadata may be `null`. Clients should accept responses that contain additional fields.

`act: true` identifies a route with the standard inference interface. The list can also include routes with `act: false`. Their details may omit `requires` and `provides`. Choose an `act: true` route for this API. `embodiments: null` means no explicit allow-list. Check compatibility before sending observations. In a standard route’s detail response, inspect:

```json
{
  "requires": {
    "images": {"front": [224, 224], "wrist": [224, 224]},
    "state": ["joint_pos", "gripper"],
    "sensors": {}
  },
  "provides": {
    "space": "joint_pos",
    "fields": ["joint_pos", "gripper"],
    "horizon": 50,
    "control_hz": 30.0
  }
}
```

The fields above illustrate a contract. They do not identify a published model or apply to every route. If the gateway returns a model card, look under `card`. Use the contract from your session's handshake. The horizon in the catalog can be provisional until the session establishes the model metadata.

`requires.images` may include custom camera roles on gateways supporting them. A sensor-enabled contract uses `requires.sensors` such as `{"wrist_ft": ["force"]}` to name input channels. The robot separately declares their shapes, such as `{"wrist_ft": {"force": [3]}}`, in its handshake. HTTP details may include an empty `sensors` map even though an unused sensor field is omitted from `server_hello`.

Catalog entries are metadata, not camera frames or sensor readings. Even if your SDK can read sensor fields, check the contract from your assigned gateway to see whether the hosted route supports them. See [compatibility](../models/compatibility.md) and [sensor preparation](../guides/sensors.md).

## Embodiment fields and failures

An embodiment card includes `id`, `dof`, `images`, `state`, `action_spaces`, `field_dims`, and `action_fields`, with optional descriptive metadata. Gateways supporting sensors also return `sensors`, mapping sensor names to channel shapes. If the layout is empty, you still need to declare the sensors on your robot and check them against the model's requirements. See [compatibility](../models/compatibility.md) to interpret these fields.

Typical failures are `401` for a missing or unusable key, `403` for model details outside the key’s access, `404` for an unknown model or a missing embodiment card, and `400` if the gateway cannot construct the requested contract. See [errors and close codes](errors.md) for status details. Gateway HTTP errors use a JSON `error` field; binary inference errors use a different format.

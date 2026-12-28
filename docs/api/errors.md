---
title: "Errors and close codes"
description: "Distinguish HTTP access failures, protocol errors, and WebSocket connection closures."
---

Check when the failure occurred: before the WebSocket opened, during the handshake, or after you sent a message. A malformed observation calls for a different fix from an authentication or network failure.

## HTTP failures

| Status | Common cause |
| --- | --- |
| `400` | Missing or invalid `robot_id`; the gateway could not construct a requested catalog contract |
| `401` | Missing, invalid, or expired key. A robot key can also get this response if the `robot_id` or route does not match its permissions. The catalog can return it for a suspended tenant. |
| `403` | A recognized key cannot access the requested model or robot; a suspended tenant cannot open inference sessions |
| `404` | Unknown model, missing embodiment card, missing endpoint on an older gateway, or a model without `/act` |
| `429` | Tenant concurrent-session limit or monthly quota reached |
| `503` | The route is temporarily unavailable, or the gateway has not loaded tenant keys yet |

Gateway HTTP error bodies contain an `error` string. The Python SDK raises `GatewayRefused` for a refused WebSocket upgrade and `CatalogError` for a failed catalog request. Check `exc.status` and `exc.message`. The SDK also preserves `exc.code` and `exc.request_id` when supplied. Use [the key identity check](catalog.md#check-your-key) to distinguish a binding or access issue from a mistyped key.

The WebSocket upgrade checks access before reporting whether a model route exists. A typo in the route ID can therefore return `401` or `403` instead of `404`. Check the exact route with the authorized HTTP catalog before connecting.

## Binary protocol errors

```python
{
    "type": "error",
    "code": "bad_obs",
    "message": "observation does not match the handshake",
    "problems": ["missing image 'front'"],
}
```

| Code | Meaning and next step |
| --- | --- |
| `bad_hello` | Invalid handshake structure; correct the declaration and open a new session |
| `incompatible` | Capabilities or identity do not match; inspect `problems` before opening a new session |
| `unknown_model` | Route not found. Check the ID in the model catalog. |
| `unavailable_model` | No available backend or no `/act` adapter for this route. |
| `selection_stale` | The route changed during selection. Refresh the catalog and select again. |
| `forbidden` | Check the key, tenant status and model access. If a switch hits the session limit, release idle sessions. |
| `quota` | Monthly request quota exhausted. Check with the tenant administrator. |
| `tenant_sessions` | Tenant session limit reached. Release idle sessions. |
| `backend_saturated` | Backend at capacity. Reduce concurrency and retry later. |
| `draining` | The gateway has stopped accepting new sessions. Reconnect later. |
| `backend_unavailable` | The gateway could not connect to the backend. Report the route and time if this persists. |
| `backend_handshake` | Backend handshake failed. Ask the operator to check the model protocol and configuration. |
| `bad_frame` | Check MessagePack encoding and message `type`. |
| `bad_obs` | Observation validation or conversion failed. Compare inputs with `server_hello.requires`. |
| `model_error` | The model reported an error or the gateway could not convert its output to actions. |
| `backend_failed` | The backend disconnected, timed out or failed during inference or reset. |

`PolicyClient` raises `ProtocolError` for an `error` reply. Check `exc.code`, `exc.message` and `exc.problems`. The SDK preserves `exc.provider_error` only when the reply includes provider diagnostics. The session normally stays open after `bad_frame`, `bad_obs` or `model_error`. After `backend_failed`, close the client and start a new session with a fresh observation when ready.

Use `exc.request_id` on failure or `reply.get("request_id")` on success when available. Current standard `/act` replies omit per-frame request IDs. Record `session_id`, `episode_id` and `seq` together to identify an observation.

## Connection close codes

| Code | Meaning |
| --- | --- |
| `4400` | Invalid or incompatible robot handshake |
| `4401` | A tenant key was revoked or expired, or its tenant was suspended |
| `4409` | Another session already owns the robot ID (within the tenant for tenant keys) |
| `1008` | Access no longer allowed when the gateway rechecked it after the upgrade |
| `1011` | The server could not continue. Check the preceding error frame, if any. |
| `1012` | The gateway is restarting. Reconnect when ready. |
| `1013` | Temporarily unavailable. Check the close reason for quota, concurrency, backend capacity or gateway draining. |

An existing session can receive a reply between key revocation and the gateway's next credential refresh. When you receive `4401`, the session has ended. Check your access before connecting again.

The SDK passes timeouts and transport exceptions to your application without reconnecting or retrying. If you cannot tell what happened to a request, close the connection. When you are ready to resume, open a new session and send a fresh observation. The SDK returns `stop` without raising `ProtocolError`. Handle the reply and end the episode. See [reliability](../guides/reliability.md).

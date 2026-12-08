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

Gateway HTTP error bodies contain an `error` string. If the gateway rejects the HTTP upgrade, the current Python `PolicyClient` raises `GatewayRefused`. Check `exc.status` and `exc.message`. Other WebSocket clients may expose their own handshake exception. Use [the key identity check](catalog.md#check-your-key) to distinguish a binding or access issue from a mistyped key.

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
| `bad_frame` | Frame cannot be decoded or message type is unknown |
| `bad_obs` | Required fields, widths, or observation conversion failed |
| `model_error` | The service could not produce a valid policy response |
| `backend_failed` | The service’s inference connection timed out or closed; this reply ends the session |

`PolicyClient` raises `ProtocolError` for an `error` reply. Inspect `exc.code`, `exc.problems`, and `str(exc)`. The gateway normally keeps the session open after `bad_frame`, `bad_obs`, or `model_error`. Correct invalid input before trying again. After `backend_failed`, close the client even if the WebSocket appears to have closed normally. Open a new session if it is appropriate to resume. Keep the session ID and sequence number when reporting a service failure.

## Connection close codes

| Code | Meaning |
| --- | --- |
| `4400` | Invalid or incompatible robot handshake |
| `4401` | A tenant key was revoked or expired, or its tenant was suspended |
| `4409` | Another session already owns the robot ID (within the tenant for tenant keys) |
| `1008` | Access no longer allowed when the gateway rechecked it after the upgrade |
| `1011` | Inference service unavailable, for example the selected backend could not connect |
| `1013` | Session establishment hit a temporary route change or a quota limit on recheck |

An existing session can receive a reply between key revocation and the gateway's next credential refresh. When you receive `4401`, the session has ended. Check your access before connecting again.

The SDK passes timeouts and transport exceptions to your application without reconnecting or retrying. If you cannot tell what happened to a request, close the connection. When you are ready to resume, open a new session and send a fresh observation. The SDK returns `stop` without raising `ProtocolError`. Handle the reply and end the episode. See [reliability](../guides/reliability.md).

---
title: "Handle latency and interruptions"
description: "Measure requests, bound waiting, and recover deliberately from connection failures."
---

Before running a robot with policy targets, set timeouts, measure observation age, and decide how the local controller will hold if inference is slow or unavailable.

## Measure the right intervals

`PolicyClient.last_rtt_ms` measures the request's send-to-reply interval, including local message handling. `last_server_ms` is read from the response and covers service-side observation processing and inference. Subtract the server time from the round-trip time to estimate transport and client overhead. The difference does not measure one-way network latency. Neither metric covers the full interval from camera capture to actuator execution.

Log when you capture data and when the targets enter the controller. Report the distribution across requests so an unusually fast or slow call does not dominate the result.

## Bound each wait

The current defaults are `open_timeout_s=10.0` for opening the WebSocket and `request_timeout_s=5.0` for receiving each message, including each handshake reply. They are separate from camera capture, message sends, and local driver work; neither is a deadline for the entire operation. You can override them:

```python
from vla_maas_robot.client import PolicyClient

client = PolicyClient(
    gateway=gateway, model=model, robot_id=robot_id, api_key=api_key,
    embodiment=embodiment, open_timeout_s=10.0, request_timeout_s=5.0,
)
```

Choose values for your application and verified service behavior. A longer timeout lets you wait longer. You still need to reject stale observations before executing their targets.

The high-level [`Robot`](../sdk/robot.md) waits for the first chunk before advancing its local loop. Later inference normally overlaps local ticks. Inspect `stopped` in a returned summary; transport, timeout and other unexpected errors can raise instead. See [how the loop handles interruption](control-loop.md).

## Recover with a fresh observation

The client has no automatic retries or reconnect loop. After a timeout, the service may already have processed the observation. Close the old client to avoid confusing a late reply with a subsequent request. If you use `Robot`, exit its context or call `close()`. Create a new instance before resuming, since the old instance retains its client between episodes. When you can safely resume, establish a new session, check its contract again, and capture fresh data.

Use sequence values to match requests and replies. They do not make requests idempotent or prevent duplicate processing. Do not automatically resend an old chunk request into an active motion sequence. Also avoid reconnecting while another process still owns the same robot ID, which yields close code `4409`. For an HTTP refusal before the session opens, inspect `GatewayRefused.status` and correct access or route errors before retrying. If a hosted session closes with code `4401`, verify the key and tenant status with `robotctl whoami` or your operator before attempting a new session.

Log these details for diagnosis: route ID, embodiment, session ID, `ready` revision metadata when present, sequence, timing, array shapes, and error code. Share recorded data only under your integration's agreed handling practices, and omit API keys. See [errors](../api/errors.md) for response categories and [troubleshooting](../troubleshooting.md) for a diagnostic order.

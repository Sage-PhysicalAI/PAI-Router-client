---
title: "PolicyClient"
description: "Reference for the blocking Python connection, request, lifecycle, and timing interface."
---

`PolicyClient` is the current blocking Python client for `maas-robot/2`. It handles the WebSocket URL, authentication header, MessagePack encoding, and handshake. Your application builds observations and interprets responses.

Use this interface from the standalone [MaaS-client installation](../installation.md)
if your application runs its own controller or needs a custom protocol integration.
[`Robot`](robot.md) manages drivers, cameras, sensors and the control loop for you.
It has its own lifecycle, and its hardware adapter covers fewer use cases than
the full wire protocol.

```python
class PolicyClient:
    def __init__(
        self,
        gateway: str,
        model: str,
        robot_id: str,
        api_key: str | None,
        embodiment: str | None = None,
        open_timeout_s: float = 10.0,
        request_timeout_s: float | None = None,
    ) -> None: ...
```

Import the client with `from vla_maas_robot.client import PolicyClient`. `gateway` accepts HTTPS, HTTP, WSS, or WS and converts HTTP schemes to their WebSocket equivalents. Use the secure service origin you were given. The client appends the inference path and uses `embodiment` to request a contract before the handshake. Pass your issued key directly. `Robot` and `robotctl` can look up a key in the environment or local login store; `PolicyClient` does neither. Use `None` only for a gateway that does not require authentication, such as the local mock.

Each handshake reply has a 5-second timeout. After a successful handshake, the client uses `ready.inference_timeout_s` for the selected model. Missing or invalid values fall back to 5 seconds. An explicit `request_timeout_s` takes precedence for every model and handshake. The gateway sends a number of seconds greater than 0 and at most 300. A refused model selection leaves the previous timeout in effect.

## Methods

| Method | Result and behavior |
| --- | --- |
| `connect(hello: RobotHello) -> ServerHello` | Opens the connection, receives the contract, sends capabilities, and waits for `ready` |
| `request(msg: dict) -> dict` | Sends one message, waits for one reply, raises on an `error` reply |
| `select_model(model, hello) -> ServerHello` | Between episodes, selects a route on the same WebSocket and negotiates its actual contract |
| `reset() -> None` | Sends a policy-state reset and waits for its response; does not home the robot |
| `episode_result(success: bool) -> None` | Reports an episode outcome and waits for its response |
| `close() -> None` | Releases the connection |

Close the connection even if a request fails:

```python
try:
    server = client.connect(hello)
    reply = client.request(observation)
    # Check reply['type']; a stop is returned as a normal dict.
finally:
    client.close()
```

Make sure `hello` and `observation` match the contract for your assigned robot. See [the complete example](../examples/recorded-observation.md).

## Advertise capabilities for this session

`connect()` and `select_model()` advertise all declared camera roles. `request()` filters observations to the images and frame history the active model requests. It reports any missing required image before sending. Sensors are offered only when their names occur in `requires.sensors`, with the declared channels and shapes. Read `client.hello` to see the offer.

Check the session contract and send the required readings. The negotiation does not add missing cameras or sensors. It does not check the observation values you send. Existing contracts without sensors still work with older gateways. If the contract requires sensors, both the client and gateway must support the new fields. See [sensor inputs](../guides/sensors.md).

## Inspection attributes

After connecting, read `server` for the parsed handshake, `session_id` for the session ID and `ready` for the ready message, including any revision metadata. After a request completes, `last_rtt_ms` records the elapsed time. If the response includes a `server_ms` value, you can read it from `last_server_ms`.

`GatewayRefused` (import from `vla_maas_robot.client`) is a `ConnectionError` with `status` and `message` when the HTTP server rejects the WebSocket upgrade. Use `exc.code` and `exc.request_id` when provided. `ProtocolError` represents a service `error` frame after the connection opens. Transport and timeout exceptions also propagate. `reset()` and `episode_result()` raise on an `error` reply and discard other replies; use `request()` if you need to check for `ok` yourself.

The client does not validate returned action arrays, implement automatic retries, reconnect, expose an async interface, or provide a context-manager API. Keep one request in flight and close a failed connection before trying to recover. See [reliability](../guides/reliability.md).

`select_model` receives the robot's full capability declaration, then applies
the new model's requirements just as `connect` does. Reconfigure your adapter
from the returned contract. Selection is serialized with inference; a timeout
closes the socket so a late reply cannot be mistaken for the next handshake.
An explicit selection refusal before the new handshake preserves the previous
contract. `robotctl task` closes the task's connection if switching fails.

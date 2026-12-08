---
title: "Catalog"
description: "Discover authorized routes with Python, inspect their contracts, and check a connection without sending observations."
---

Before creating a [PolicyClient](policy-client.md), use `Catalog` to find an authorized route and check what it expects from your robot and what it returns. Each method makes one blocking, authenticated HTTP request and decodes the response into a dictionary or a list of dictionaries.

This page describes `vla_maas_robot.catalog` in the standalone 0.2 client.
Use the version in the [installation instructions](../installation.md). You can
use the helper from a checkout or an installed SDK. Hosted access still requires
an account, an API key and a model route. The client's `MockGateway` only handles
inference messages and has no HTTP catalog endpoints.

## Connection options and methods

Import `Catalog` and `CatalogError` from `vla_maas_robot.catalog`. The interface is:

```python
class Catalog:
    def __init__(
        self, gateway_url: str, api_key: str | None,
        timeout_s: float = 10.0,
    ) -> None: ...

    def whoami(self) -> dict: ...
    def models(self, embodiment: str | None = None) -> list[dict]: ...
    def model(self, model: str, embodiment: str | None = None) -> dict: ...
    def embodiments(self) -> list[dict]: ...
    def embodiment(self, embodiment: str) -> dict: ...
```

`gateway_url` requires an explicit `https://`, `http://`, `wss://`, or `ws://` scheme. WebSocket schemes become the corresponding HTTP schemes for catalog requests. Use the service origin you were given. The helper uses the host and port and drops any path, query or fragment, including a custom path prefix.

Pass your issued API key so the helper can send `Authorization: Api-Key ...`. The Python signature accepts `None`, but the hosted service requires authentication. The helper passes `timeout_s` to the HTTP request.

`whoami()` returns the [identity and access details](../api/catalog.md#check-your-key) for the supplied key. If it raises `CatalogError` with status `404` or `401`, try `models()` with the same key. If that works, confirm the robot ID with your Baigong contact.

`models()` returns the list under `models` in the response. Pass an embodiment to narrow the list of advertised routes. `model()` returns a dictionary with the route details, including requirements for the specified embodiment when you pass one. `embodiments()` returns the embodiment list, and `embodiment()` returns one card. These methods return metadata, not typed model objects or cached results. For fields and HTTP statuses, see [the catalog API reference](../api/catalog.md).

A route without an explicit embodiment allow-list can appear in the filtered results even if your robot cannot meet its requirements. Use your assigned route and check its details before connecting; the first entry may be a different route. Use the same explicit embodiment ID in `model()` and the subsequent connection. Some routes have no embodiment card, and detail requests can return a base contract for unrecognized embodiments; see the [catalog API](../api/catalog.md). If a route disappears between discovery and connection, refresh the catalog and confirm access before proceeding.

## Inspect a route, then verify its handshake

Write a capability file for the robot you are connecting. Here is a `capabilities.json` example for a six-joint Piper:

```json
{
  "embodiment": "piper",
  "dof": 6,
  "images": ["front", "wrist"],
  "state": ["joint_pos", "gripper"],
  "action_spaces": ["joint_pos"],
  "image_encodings": ["raw"],
  "field_dims": {"gripper": 1},
  "action_fields": ["gripper"]
}
```

If you use another robot, fill in its own capabilities. The program takes the declaration from your file and does not infer it from the model requirements. Follow [service access](../access.md) to set the three `MAAS_*` variables and log in (or set `VLA_MAAS_API_KEY`). Save the program as `inspect_catalog.py`, then run `python inspect_catalog.py capabilities.json`.

```python
import argparse
import json
import os
from pathlib import Path

from vla_maas_protocol import (
    PROTOCOL, ProtocolError, RobotHello, ServerHello, compatibility_problems,
)
from vla_maas_robot.catalog import Catalog, CatalogError
from vla_maas_robot.client import GatewayRefused, PolicyClient
from vla_maas_robot.credentials import resolve_key


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("capabilities", type=Path)
    args = parser.parse_args()
    gateway = os.environ["MAAS_GATEWAY"]
    api_key = resolve_key(gateway)
    if not api_key:
        raise ValueError('Run robotctl login --gateway "$MAAS_GATEWAY" or set VLA_MAAS_API_KEY')
    model = os.environ["MAAS_MODEL"]
    robot_id = os.environ["MAAS_ROBOT_ID"]
    capabilities = json.loads(args.capabilities.read_text())
    hello = RobotHello(robot_id=robot_id, **capabilities)
    problems = hello.problems()
    if problems:
        raise ValueError("; ".join(problems))

    catalog = Catalog(gateway, api_key, timeout_s=10.0)
    routes = catalog.models(embodiment=hello.embodiment)
    print("Visible route IDs:", [row["id"] for row in routes])
    if model not in {row["id"] for row in routes}:
        raise ValueError("Assigned route is not visible for this embodiment")
    detail = catalog.model(model, embodiment=hello.embodiment)
    if not detail.get("act"):
        raise ValueError("This route does not expose standard inference")

    try:
        card = catalog.embodiment(hello.embodiment)
    except CatalogError as exc:
        if exc.status != 404:
            raise
        print("No embodiment card; using the supplied capabilities.")
    else:
        if card["dof"] != hello.dof:
            raise ValueError("Declared joint count differs from the embodiment card")

    advertised = ServerHello.from_wire({
        "type": "server_hello",
        "model": model,
        "protocol": PROTOCOL,
        "requires": detail["requires"],
        "provides": detail["provides"],
    })
    problems = compatibility_problems(advertised, hello)
    if problems:
        raise ValueError("Catalog mismatch: " + "; ".join(problems))

    client = PolicyClient(
        gateway=gateway, model=model, robot_id=robot_id,
        api_key=api_key, embodiment=hello.embodiment,
    )
    try:
        server = client.connect(hello)
        problems = compatibility_problems(server, client.hello)
        if problems:
            raise ValueError("Session mismatch: " + "; ".join(problems))
        print("Session:", client.session_id)
        print("Requires:", server.requires)
        print("Provides:", server.provides)
        print("Handshake complete; no observations or motor commands sent.")
    finally:
        client.close()


if __name__ == "__main__":
    try:
        main()
    except CatalogError as exc:
        category = f"HTTP {exc.status}" if exc.status is not None else "network"
        raise SystemExit(f"Catalog {category} failure: {exc}") from exc
    except GatewayRefused as exc:
        raise SystemExit(str(exc)) from exc
    except ProtocolError as exc:
        raise SystemExit(f"Handshake rejected: {exc}") from exc
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
```

Use the contract from the session handshake; the catalog reflects what was advertised when you queried it. The script checks the embodiment card if one is registered and can connect to a standard route without one. Passing these checks means the declarations are compatible. You still need to check camera calibration, observation validity and suitability for the task. The program opens a real session and immediately closes it without inference. Use an assigned robot ID that is not already connected.

## Interpret failures

`CatalogError` extends `RuntimeError`. Check `status` for the HTTP status of a rejected request or `None` if the connection failed. `str(exc)` provides more detail. For `403`, check your access; for `404`, check the requested ID. Invalid URL schemes raise `ValueError`. Unexpected response JSON or structure can raise decoding or lookup exceptions rather than `CatalogError`.

The connection stage can separately raise `GatewayRefused` (an HTTP upgrade rejection), `ProtocolError` (a binary error reply), or a WebSocket or timeout exception. Neither client automatically retries or reconnects. Correct input and access errors before trying again; use [the recovery guide](../guides/reliability.md) for uncertain session outcomes. Continue to [first inference](../tutorials/maas-101.md) only after inspecting the selected contract.

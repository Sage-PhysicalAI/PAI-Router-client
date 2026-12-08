# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Blocking client for the standard Robot protocol (one request in flight)."""

from __future__ import annotations

import time
import threading
from contextlib import ExitStack
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from dataclasses import replace

import json

from vla_maas_protocol import IMAGE_ROLES, ProtocolError, RobotHello, ServerHello, packb, unpackb
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

# The gateway closes a session with this code when its key is revoked or its tenant suspended.
CLOSE_KEY_REVOKED = 4401


class GatewayRefused(ConnectionError):
    """The gateway refused the connection before the handshake: wrong key (401), a key that may not
    use this model or robot_id or a suspended tenant (403), unknown model (404), or a quota (429)."""

    HINTS = {
        401: "check the API key (robotctl whoami --gateway ...)",
        403: "this key may not use this model or robot_id, or its tenant is suspended",
        404: "no such model route on this gateway (robotctl models --gateway ...)",
        429: "the tenant is at its concurrent-session or monthly quota",
        503: "the gateway is not ready (model swapping or tenant keys loading); retry",
    }

    def __init__(self, status: int, message: str) -> None:
        hint = self.HINTS.get(status)
        super().__init__(f"gateway refused ({status}): {message}" + (f"; {hint}" if hint else ""))
        self.status, self.message = status, message


def _refusal(exc: InvalidStatus) -> GatewayRefused:
    response = exc.response
    try:
        message = json.loads(response.body or b"{}").get("error") or response.reason_phrase
    except ValueError:
        message = response.reason_phrase
    return GatewayRefused(response.status_code, str(message))


def act_url(gateway: str, model: str, robot_id: str, embodiment: str | None = None) -> str:
    """``https://gw`` / ``wss://gw`` / ``gw:9000`` -> ``wss://gw/v1/robot/<model>/act?robot_id=..``.

    ``embodiment`` lets the gateway pick per-embodiment model settings before
    it sends its handshake.
    """
    if "://" not in gateway:
        gateway = f"ws://{gateway}"
    parts = urlsplit(gateway)
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
    if scheme not in ("ws", "wss"):
        raise ValueError(f"gateway URL must be ws://, wss://, http:// or https://, got {gateway!r}")
    path = f"{parts.path.rstrip('/')}/v1/robot/{quote(model, safe='')}/act"
    query = urlencode({"robot_id": robot_id, **({"embodiment": embodiment} if embodiment else {})})
    return urlunsplit((scheme, parts.netloc, path, query, ""))


def offer(hello: RobotHello, server: ServerHello) -> RobotHello:
    """What to advertise to this server: standard camera roles plus the custom roles and
    the sensors it asks for. A gateway that predates custom roles and sensors never asks
    for them, so it sees the same hello as before."""
    images = [r for r in hello.images if r in IMAGE_ROLES or r in server.requires.images]
    sensors = {name: chans for name, chans in hello.sensors.items() if name in (server.requires.sensors or {})}
    return replace(hello, images=images, sensors=sensors)


class PolicyClient:
    def __init__(
        self,
        gateway: str,
        model: str,
        robot_id: str,
        api_key: str | None,
        embodiment: str | None = None,
        open_timeout_s: float = 10.0,
        request_timeout_s: float = 5.0,
    ) -> None:
        self.url = act_url(gateway, model, robot_id, embodiment)
        self.api_key = api_key
        self.open_timeout_s = open_timeout_s
        self.request_timeout_s = request_timeout_s
        self._ws = None
        self._stack = ExitStack()
        self.server: ServerHello | None = None
        self.session_id: str | None = None
        self.ready: dict = {}  # the gateway's ready reply: session_id, and revision / checkpoint / model_type if sent
        self.last_rtt_ms: float | None = None
        self.last_server_ms: float | None = None
        self._request_lock = threading.Lock()

    def connect(self, hello: RobotHello) -> ServerHello:
        headers = {"Authorization": f"Api-Key {self.api_key}"} if self.api_key else {}
        try:
            ws = connect(
                self.url,
                additional_headers=headers,
                open_timeout=self.open_timeout_s,
                max_size=None,
                compression=None,
            )
        except InvalidStatus as exc:
            raise _refusal(exc) from exc
        self._ws = self._stack.enter_context(ws)
        try:
            return self._handshake(hello, self._recv())
        except BaseException:
            self.close()
            raise

    def _handshake(self, hello: RobotHello, greeting: dict) -> ServerHello:
        if greeting.get("type") == "error":
            raise ProtocolError(greeting)
        server = ServerHello.from_wire(greeting)
        offered = offer(hello, server)
        self._ws.send(packb(offered.to_wire()))
        reply = self._recv()
        if reply.get("type") == "error":
            raise ProtocolError(reply)
        if reply.get("type") != "ready":
            raise ValueError(f"expected 'ready', got {reply.get('type')!r}")
        self.server, self.hello = server, offered
        self.session_id = reply.get("session_id")
        self.ready = reply
        return self.server

    def select_model(self, model: str, hello: RobotHello) -> ServerHello:
        """Select a route between episodes on this WebSocket and negotiate its contract."""
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a nonempty route name")
        if self._ws is None:
            raise RuntimeError("connect before selecting a model")
        if not self._request_lock.acquire(blocking=False):
            raise RuntimeError("another policy request is in flight")
        try:
            try:
                self._ws.send(packb({"type": "model_select", "model": model}))
                greeting = self._recv()
            except BaseException:
                self.close()
                raise
            if greeting.get("type") == "error":
                # A refused selection leaves the previous model active.
                raise ProtocolError(greeting)
            try:
                if greeting.get("model") != model:
                    raise ValueError("selected model and returned contract disagree")
                return self._handshake(hello, greeting)
            except BaseException:
                self.close()
                raise
        finally:
            self._request_lock.release()

    def _recv(self) -> dict:
        msg = unpackb(self._ws.recv(timeout=self.request_timeout_s))
        if not isinstance(msg, dict):
            raise ValueError(f"expected a map, got {type(msg).__name__}")
        return msg

    def request(self, msg: dict) -> dict:
        """Send one message and return the reply; ``error`` replies raise."""
        if self._ws is None:
            raise RuntimeError("connect before sending a policy request")
        if not self._request_lock.acquire(blocking=False):
            raise RuntimeError("another policy request is in flight")
        try:
            start = time.perf_counter()
            try:
                self._ws.send(packb(msg))
                reply = self._recv()
            except BaseException:
                # A late reply cannot safely be reused as the next model's handshake.
                self.close()
                raise
            self.last_rtt_ms = (time.perf_counter() - start) * 1e3
            self.last_server_ms = reply.get("server_ms")
            if reply.get("type") == "error":
                raise ProtocolError(reply)
            return reply
        finally:
            self._request_lock.release()

    def episode_result(
        self, success: bool, task_id: str | None = None, subtask_id: str | None = None
    ) -> None:
        """Report the episode label; ``task_id``/``subtask_id`` are additive fields the gateway logs."""
        message = {"type": "episode_result", "success": bool(success)}
        if task_id is not None:
            message["task_id"] = task_id
        if subtask_id is not None:
            message["subtask_id"] = subtask_id
        self.request(message)

    def reset(self) -> None:
        self.request({"type": "reset"})

    def close(self) -> None:
        self._stack.close()
        self._ws = None

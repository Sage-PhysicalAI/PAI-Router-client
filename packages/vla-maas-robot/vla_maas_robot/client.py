# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Blocking client for the standard Robot protocol (one request in flight)."""

from __future__ import annotations

import time
import threading
from contextlib import ExitStack
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from dataclasses import replace

from vla_maas_protocol import ProtocolError, RobotHello, ServerHello, packb, unpackb
from vla_maas_protocol.messages import (
    compatibility_problems,
    image_problems,
    state_value_problems,
    validate_action_fields,
)
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from vla_maas_robot._http import HTTPErrorMixin, request_id_header

# The gateway closes a session with this code when its key is revoked or its tenant suspended.
CLOSE_KEY_REVOKED = 4401


class GatewayRefused(HTTPErrorMixin, ConnectionError):
    """The gateway refused the connection before the handshake: wrong key (401), a key that may not
    use this model or robot_id or a suspended tenant (403), unknown model (404), or a quota (429)."""

    HINTS = {
        400: "check the robot_id in the gateway URL",
        401: "check the API key (robotctl whoami --gateway ...)",
        403: "this key may not use this model or robot_id, or its tenant is suspended",
        404: "no such model route on this gateway (robotctl models --gateway ...)",
        429: "the tenant is at its concurrent-session or monthly quota",
        503: "the gateway is not ready (model swapping or tenant keys loading); retry",
    }


def act_url(gateway: str, model: str, robot_id: str, embodiment: str | None = None) -> str:
    """``https://gw`` / ``wss://gw`` / ``gw:9000`` -> ``wss://gw/v1/robot/<model>/act?robot_id=..``.

    ``embodiment`` identifies the robot. The handshake negotiates capabilities.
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
    """Advertise all available camera roles, and only the requested sensors."""
    sensors = {name: chans for name, chans in hello.sensors.items() if name in (server.requires.sensors or {})}
    return replace(hello, sensors=sensors)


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
    ) -> None:
        self.url = act_url(gateway, model, robot_id, embodiment)
        self.api_key = api_key
        self.open_timeout_s = open_timeout_s
        self._use_gateway_timeout = request_timeout_s is None
        self._handshake_timeout_s = 5.0 if request_timeout_s is None else request_timeout_s
        self.request_timeout_s = self._handshake_timeout_s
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
            response = exc.response
            raise GatewayRefused(
                response.status_code, response.reason_phrase, response.body, request_id_header(response.headers)
            ) from exc
        self._ws = self._stack.enter_context(ws)
        try:
            return self._handshake(hello, self._recv(self._handshake_timeout_s))
        except BaseException:
            self.close()
            raise

    def _handshake(self, hello: RobotHello, greeting: dict) -> ServerHello:
        if greeting.get("type") == "error":
            raise ProtocolError(greeting)
        server = ServerHello.from_wire(greeting)
        offered = offer(hello, server)
        self._ws.send(packb(offered.to_wire()))
        reply = self._recv(self._handshake_timeout_s)
        if reply.get("type") == "error":
            raise ProtocolError(reply)
        if reply.get("type") != "ready":
            raise ValueError(f"expected 'ready', got {reply.get('type')!r}")
        problems = compatibility_problems(server, offered)
        if problems:
            raise ProtocolError({"code": "incompatible", "message": "incompatible robot", "problems": problems})
        self.server, self.hello = server, offered
        self.session_id = reply.get("session_id")
        self.ready = reply
        # Only a successful selection replaces the previous route's timeout.
        hint = reply.get("inference_timeout_s")
        if self._use_gateway_timeout and type(hint) in (int, float) and 0 < hint <= 300:
            self.request_timeout_s = float(hint)
        else:
            self.request_timeout_s = self._handshake_timeout_s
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
                greeting = self._recv(self._handshake_timeout_s)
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

    def _recv(self, timeout_s: float) -> dict:
        msg = unpackb(self._ws.recv(timeout=timeout_s))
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
            if msg.get("type") == "obs":
                # PolicyClient can also be used directly, without RobotAdapter.
                problems = state_value_problems(msg.get("state", {}))
                if self.server:
                    req = self.server.requires
                    problems.extend(image_problems(msg, req))
                    # A direct caller can reuse a full snapshot across routes.
                    for key, roles in (("images", req.images), ("image_history", req.image_history)):
                        frames = msg.get(key)
                        if isinstance(frames, dict) and not frames.keys() <= roles.keys():
                            msg = {**msg, key: {r: frame for r, frame in frames.items() if r in roles}}
                if problems:
                    raise ValueError("; ".join(problems))
            start = time.perf_counter()
            try:
                self._ws.send(packb(msg))
                reply = self._recv(self.request_timeout_s)
            except BaseException:
                # A late reply cannot safely be reused as the next model's handshake.
                self.close()
                raise
            self.last_rtt_ms = (time.perf_counter() - start) * 1e3
            self.last_server_ms = reply.get("server_ms")
            if reply.get("type") == "error":
                raise ProtocolError(reply)
            if self.server and reply.get("type") == "actions":
                validate_action_fields(reply.get("actions", {}), self.server.provides)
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
        self.request_timeout_s = self._handshake_timeout_s

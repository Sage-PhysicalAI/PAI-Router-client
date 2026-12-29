# SPDX-License-Identifier: MIT
"""HTTP client for the MaaS wet-lab workflow API (``maas-wet-lab-workflow/1``).

Standard library only, like :mod:`vla_maas_robot.task`: the client runs on
robot PCs and operator laptops. The gateway key is reused as the wet-lab
service key; the service validates it against the shared control database::

    from vla_maas_robot import WetLabClient

    client = WetLabClient("https://gw.example.com", api_key=key)
    run = client.create_run("full_flow", callback_url="http://labos:8000/api/v1/signals")
    run.signal("DemoStart", {"roundNo": 1})
    run.wait_for_signal("FeedingDone", timeout=600)
    snapshot = run.wait()
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

TERMINAL_STATUSES = ("finished", "failed", "cancelled")


class WetLabError(RuntimeError):
    """The wet-lab service answered with an error; ``status`` is 0 for a transport failure."""

    def __init__(self, status: int, message: str, body: Any = None) -> None:
        self.status = status
        self.body = body
        super().__init__(f"wet-lab API {status}: {message}" if status else f"wet-lab API: {message}")


class WetLabTimeout(WetLabError):
    """The client-side wait exceeded its timeout."""


def _base(url: str) -> str:
    if "://" not in url:
        url = f"http://{url}"
    parts = urllib.parse.urlsplit(url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    if scheme not in ("http", "https"):
        raise ValueError(f"wet-lab service URL must be http(s)/ws(s), got {url!r}")
    return urllib.parse.urlunsplit((scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def _parse_sse(lines) -> Iterator[dict[str, Any]]:
    event: dict[str, str] = {}
    data_lines: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n") if isinstance(raw, (bytes, bytearray)) else str(raw).rstrip("\r\n")
        if line == "":
            if data_lines:
                text = "\n".join(data_lines)
                try:
                    payload: Any = json.loads(text)
                except ValueError:
                    payload = {"raw": text}
                yield {"event": event.get("event"), "id": event.get("id"), "data": payload}
            event = {}
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event["event"] = line[len("event:") :].strip()
        elif line.startswith("id:"):
            event["id"] = line[len("id:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())


class WetLabClient:
    """Blocking client for ``/v1/wet-lab-workflows`` and ``/v1/wet-lab-runs``."""

    def __init__(self, url: str, api_key: str | None = None, timeout_s: float = 30.0) -> None:
        self.url = _base(url)
        self.api_key = api_key
        self.timeout_s = timeout_s

    # -- transport -----------------------------------------------------------

    def _headers(self, json_body: bool) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if json_body:
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Api-Key {self.api_key}"
        return headers

    def _opener(self) -> urllib.request.OpenerDirector:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(
        self, method: str, path: str, payload: dict | None = None, query: dict | None = None, timeout: float | None = None,
        *, idempotency_key: str | None = None,
    ) -> Any:
        url = self.url + path
        if query:
            filtered = {k: v for k, v in query.items() if v is not None}
            if filtered:
                url += "?" + urllib.parse.urlencode(filtered)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers=self._headers(data is not None))
        self._submission_headers(request, idempotency_key)
        try:
            with self._opener().open(request, timeout=timeout or self.timeout_s) as response:
                raw = response.read()
                if not raw:
                    return {}
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    return {"raw": raw.decode("utf-8", "replace")}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            body: Any
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                body = raw.decode("utf-8", "replace")
            message = body.get("error") or body.get("detail") if isinstance(body, dict) else str(body)
            raise WetLabError(exc.code, str(message or exc.reason), body) from None
        except urllib.error.URLError as exc:
            raise WetLabError(0, str(getattr(exc, "reason", exc))) from None

    # -- workflows -----------------------------------------------------------

    def list_workflows(self) -> list[dict[str, Any]]:
        return self._request("GET", "/v1/wet-lab-workflows").get("workflows", [])

    def get_workflow(self, name: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/wet-lab-workflows/{urllib.parse.quote(name, safe='')}")

    def runners(self) -> list[dict[str, Any]]:
        return self._request("GET", "/v1/wet-lab-workflows/runners").get("runners", [])

    def list_actions(self) -> dict[str, Any]:
        return self._request("GET", "/v1/wet-lab-actions")

    def plan_action(
        self, instruction: str, *, planner: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> list[int]:
        """Preview an external planner's proposal without starting a robot run."""
        catalog = self.list_actions()
        allowed = list(catalog["instructions"].values())
        # Same whole-phrase matching as wetlab.actions.instruction_key on the server.
        def key(text: str) -> str:
            return " ".join(text.casefold().split()).rstrip(".!").strip()

        expected = {key(text): plan for text, plan in catalog["instructions"].items()}.get(key(instruction))
        proposal = planner({"instruction": instruction, "actions": catalog})
        blocks = proposal.get("blocks") if isinstance(proposal, dict) else None
        if not isinstance(blocks, list) or any(type(n) is not int for n in blocks) or blocks not in allowed:
            raise ValueError("planner must return an approved instruction sequence")
        if expected is not None and blocks != expected:
            raise ValueError("planner disagrees with the registered instruction")
        return list(blocks)

    def g2_card(self) -> dict[str, Any]:
        return self._request("GET", "/v1/wet-lab-actions/models/sagevla-a2-g2")

    def g2_plan(self, instruction: str) -> list[int] | dict:
        """Preview without motion. Send one instruction per robot."""
        row = self._request("POST", "/v1/wet-lab-actions/models/sagevla-a2-g2/plan",
                            {"instruction": instruction})
        return row.get("action_chunk_indices", row)

    @staticmethod
    def _submission_headers(req, key):
        if key is not None:
            req.add_header("Idempotency-Key", key)

    def act(self, *, instruction: str, embodiment: str, model: str = "sagevla-a2-g2",
            idempotency_key: str | None = None, workflow_session_id: str | None = None,
            on_event: Callable[[dict], None] | None = None):
        """Submit once. Wait for all motion confirmations and five raw streams per block."""
        from .g2_result import collect
        if model != "sagevla-a2-g2":
            raise ValueError("unsupported G2 model")
        options = {"idempotency_key": idempotency_key} if idempotency_key is not None else {}
        if workflow_session_id is not None:
            options["workflow_session_id"] = workflow_session_id
        return collect(self.g2_execute(instruction, embodiment, **options), on_event)

    def act_result(self, run_id: str, *, on_event: Callable[[dict], None] | None = None):
        """Reassemble a previous result without issuing any motion."""
        from .g2_result import collect
        return collect(self.g2_replay(run_id), on_event)

    def g2_execute(self, instruction: str, embodiment: str, *, idempotency_key=None,
                   workflow_session_id: str | None = None) -> Iterator[dict[str, Any]]:
        """Submit once on iteration. Save run.started.run_id for g2_replay after disconnect."""
        body = {"instruction": instruction, "embodiment": embodiment}
        if workflow_session_id is not None:
            body["workflow_session_id"] = workflow_session_id
        options = {"idempotency_key": idempotency_key} if idempotency_key is not None else {}
        return self._g2_stream("/v1/wet-lab-actions/models/sagevla-a2-g2/runs", body, **options)

    def g2_workflow(self, workflow_session_id: str) -> dict[str, Any]:
        """Read the 11-instruction session. Only ready means the S3 index is verified."""
        from uuid import UUID

        sid = UUID(workflow_session_id)
        if sid.version != 4 or str(sid) != workflow_session_id:
            raise ValueError("Expected a lowercase UUIDv4")
        return self._request("GET", f"/v1/wet-lab-actions/models/sagevla-a2-g2/workflow-sessions/{sid}")

    def g2_replay(self, run_id: str) -> Iterator[dict[str, Any]]:
        """Read from the beginning without submitting motion again."""
        return self._g2_stream(f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}/trajectory")

    def _g2_stream(self, path: str, payload: dict | None = None, idempotency_key=None) -> Iterator[dict[str, Any]]:
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {**self._headers(data is not None), "Accept": "application/x-ndjson"}
        req = urllib.request.Request(self.url + path, data=data, headers=headers)
        self._submission_headers(req, idempotency_key)
        try:
            with self._opener().open(req, timeout=max(45, self.timeout_s)) as response:
                for line in response:
                    if line.strip():
                        item = json.loads(line)
                        yield item
                        if item.get("type") == "stream.end":
                            return
                raise WetLabError(0, "G2 stream interrupted. Replay by run_id, do not resubmit")
        except urllib.error.HTTPError as exc:
            raise WetLabError(exc.code, exc.read().decode("utf-8", "replace")) from exc

    def run_action(
        self, *, runner: str, instruction: str | None = None, blocks: list[int] | None = None,
        model: str | None = None, idempotency_key: str | None = None,
    ) -> "WetLabRun":
        """Submit one instruction or approved block sequence. A busy robot returns 409."""
        if (instruction is None) == (blocks is None):
            raise ValueError("supply exactly one of instruction or blocks")
        body = {"instruction": instruction} if instruction is not None else {"blocks": blocks}
        if model is not None:
            body["model"] = model
        snapshot = self._request("POST", "/v1/wet-lab-actions/runs", {"runner": runner, **body}, **({"idempotency_key": idempotency_key} if idempotency_key is not None else {}))
        return WetLabRun(self, snapshot["run_id"], snapshot["workflow"], snapshot)

    def create_run(
        self,
        name: str,
        *,
        robots: dict[str, str] | None = None,
        runner: str | None = None,
        callback_url: str | None = None,
        transport: str | None = None, idempotency_key: str | None = None,
    ) -> "WetLabRun":
        body: dict[str, Any] = {}
        if robots:
            body["robots"] = dict(robots)
        if runner:
            body["runner"] = runner
        if callback_url:
            body["callback_url"] = callback_url
        if transport:
            body["transport"] = transport
        snapshot = self._request("POST", f"/v1/wet-lab-workflows/{urllib.parse.quote(name, safe='')}/runs", body, idempotency_key=idempotency_key)
        return WetLabRun(self, snapshot["run_id"], snapshot.get("workflow", name), snapshot)

    # -- runs (alias routes, run ids are globally unique) ---------------------

    def get_run(self, run_id: str, wait: int = 0) -> dict[str, Any]:
        timeout = self.timeout_s + max(0, wait)
        return self._request("GET", f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}", query={"wait": wait or None}, timeout=timeout)

    def signal(
        self,
        run_id: str,
        signal: str,
        payload: dict[str, Any] | None = None,
        source: str = "maas-client",
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"signal": signal, "payload": payload or {}, "source": source}
        if correlation_id:
            body["correlationId"] = correlation_id
        return self._request("POST", f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}/signals", body)

    def wait_for_signal(
        self, run_id: str, signal: str, timeout: float = 600.0, poll_s: float = 1.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            wait = int(max(1, min(poll_s, remaining))) if remaining > 0 else 0
            snapshot = self.get_run(run_id, wait=wait)
            for entry in snapshot.get("signals_received", []):
                if entry.get("signal") == signal:
                    return entry
            if snapshot.get("status") != "running":
                raise WetLabError(
                    409, f"run {run_id} ended as {snapshot.get('status')} before signal {signal} was received"
                )
            if time.monotonic() >= deadline:
                raise WetLabTimeout(0, f"timed out after {timeout}s waiting for signal {signal} on run {run_id}")

    def wait(self, run_id: str, timeout: float | None = None, poll_s: float = 1.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            remaining = (deadline - time.monotonic()) if deadline is not None else poll_s
            wait = int(max(1, min(poll_s, remaining))) if remaining > 0 else 0
            snapshot = self.get_run(run_id, wait=wait)
            if snapshot.get("status") in TERMINAL_STATUSES:
                return snapshot
            if deadline is not None and time.monotonic() >= deadline:
                raise WetLabTimeout(0, f"timed out after {timeout}s waiting for run {run_id}")

    def events(self, run_id: str, after: int | None = None) -> list[dict[str, Any]]:
        """All events so far (SSE stream with ``follow=false``)."""
        url = self.url + f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}/events"
        query = {"follow": "false"}
        if after is not None:
            query["after"] = str(after)
        request = urllib.request.Request(url + "?" + urllib.parse.urlencode(query), headers=self._headers(False))
        try:
            with self._opener().open(request, timeout=self.timeout_s) as response:
                return [item for item in _parse_sse(response) if item.get("event") != "end"]
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                body = raw.decode("utf-8", "replace")
            message = body.get("error") if isinstance(body, dict) else str(body)
            raise WetLabError(exc.code, str(message or exc.reason), body) from None
        except urllib.error.URLError as exc:
            raise WetLabError(0, str(getattr(exc, "reason", exc))) from None

    def iter_events(self, run_id: str, after: int | None = None) -> Iterator[dict[str, Any]]:
        """Follow the SSE event stream until the run ends."""
        url = self.url + f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}/events"
        query = {"follow": "true"}
        if after is not None:
            query["after"] = str(after)
        request = urllib.request.Request(url + "?" + urllib.parse.urlencode(query), headers=self._headers(False))
        try:
            with self._opener().open(request, timeout=self.timeout_s + 60) as response:
                for item in _parse_sse(response):
                    if item.get("event") == "end":
                        return
                    yield item
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                body = raw.decode("utf-8", "replace")
            message = body.get("error") if isinstance(body, dict) else str(body)
            raise WetLabError(exc.code, str(message or exc.reason), body) from None
        except urllib.error.URLError as exc:
            raise WetLabError(0, str(getattr(exc, "reason", exc))) from None

    def logs(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}/logs")

    def cancel(self, run_id: str, reason: str | None = None) -> dict[str, Any]:
        return self._request(
            "POST", f"/v1/wet-lab-runs/{urllib.parse.quote(run_id, safe='')}/cancel", query={"reason": reason}
        )


class WetLabRun:
    """Convenience handle for one run: ``run.signal(...)``, ``run.wait_for_signal(...)``, ``run.wait()``."""

    def __init__(self, client: WetLabClient, run_id: str, workflow: str, snapshot: dict[str, Any] | None = None):
        self.client = client
        self.run_id = run_id
        self.workflow = workflow
        self.snapshot = snapshot or {}

    def status(self, wait: int = 0) -> dict[str, Any]:
        self.snapshot = self.client.get_run(self.run_id, wait=wait)
        return self.snapshot

    def signal(
        self,
        signal: str,
        payload: dict[str, Any] | None = None,
        source: str = "maas-client",
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.client.signal(self.run_id, signal, payload, source=source, correlation_id=correlation_id)

    def wait_for_signal(self, signal: str, timeout: float = 600.0, poll_s: float = 1.0) -> dict[str, Any]:
        return self.client.wait_for_signal(self.run_id, signal, timeout=timeout, poll_s=poll_s)

    def wait(self, timeout: float | None = None, poll_s: float = 1.0) -> dict[str, Any]:
        self.snapshot = self.client.wait(self.run_id, timeout=timeout, poll_s=poll_s)
        return self.snapshot

    def events(self, after: int | None = None) -> list[dict[str, Any]]:
        return self.client.events(self.run_id, after=after)

    def iter_events(self, after: int | None = None) -> Iterator[dict[str, Any]]:
        return self.client.iter_events(self.run_id, after=after)

    def logs(self) -> dict[str, Any]:
        return self.client.logs(self.run_id)

    def cancel(self, reason: str | None = None) -> dict[str, Any]:
        self.snapshot = self.client.cancel(self.run_id, reason=reason)
        return self.snapshot

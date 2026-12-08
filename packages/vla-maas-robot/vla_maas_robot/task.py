# SPDX-License-Identifier: MIT
"""HTTP client for the MaaS task orchestrator (``maas-task/1``).

Runs on a robot PC with the same dependencies as the rest of this package:
standard library only (no requests, no httpx). The gateway key is reused as
the orchestrator key; the orchestrator validates it against the shared control
database::

    from vla_maas_robot import TaskClient

    tasks = TaskClient("http://maas-host:8810", api_key=key)
    task = tasks.create_task("piper-01", "piper", "pick the red tube",
                             snapshot={"robot_hello": robot_hello.to_wire(), "state": {...}, "images": {...}})
    while task["state"] not in ("done", "failed", "cancelled"):
        assignment = next(a for a in task["assignments"] if a["subtask_id"] == task["current_subtask_id"])
        ... execute with a PolicyClient on assignment["route"] ...
        task = tasks.result(task["task_id"], assignment["subtask_id"], success=True, seconds=1.2)

``robotctl task`` is the same loop with a real arm.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit


class TaskError(RuntimeError):
    """The orchestrator answered with an error; ``status`` is 0 for a transport failure."""

    def __init__(self, status: int, message: str, body: Any = None) -> None:
        self.status = status
        self.body = body
        super().__init__(f"task API {status}: {message}" if status else f"task API: {message}")


def _base(url: str) -> str:
    if "://" not in url:
        url = f"http://{url}"
    parts = urlsplit(url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    if scheme not in ("http", "https"):
        raise ValueError(f"orchestrator URL must be http(s)/ws(s), got {url!r}")
    return urlunsplit((scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


class TaskClient:
    def __init__(self, url: str, api_key: str | None = None, timeout_s: float = 60.0) -> None:
        self.url = _base(url)
        self.api_key = api_key
        self.timeout_s = timeout_s

    # -- transport -----------------------------------------------------------

    def _request(
        self, method: str, path: str, payload: dict | None = None, query: dict | None = None
    ) -> dict:
        url = f"{self.url}{path}"
        if query:
            url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Api-Key {self.api_key}"
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
                message = body.get("error") or body.get("detail") or raw
            except json.JSONDecodeError:
                body, message = raw, raw
            raise TaskError(exc.code, str(message), body) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TaskError(0, f"cannot reach {self.url}: {exc}") from exc
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            raise TaskError(0, f"orchestrator returned non-JSON: {raw[:300]}") from exc
        if not isinstance(body, dict):
            raise TaskError(0, f"orchestrator returned {type(body).__name__}, not an object")
        return body

    # -- API -----------------------------------------------------------------

    def create_task(
        self,
        robot_id: str,
        embodiment: str,
        instruction: str,
        snapshot: dict | None = None,
        constraints: dict | None = None,
    ) -> dict:
        """Create a task with the real RobotHello in ``snapshot.robot_hello`` for capability checks."""
        body: dict[str, Any] = {
            "robot_id": robot_id,
            "embodiment": embodiment,
            "instruction": instruction,
        }
        if snapshot is not None:
            body["snapshot"] = snapshot
        if constraints is not None:
            body["constraints"] = constraints
        return self._request("POST", "/v1/tasks", body)

    def get_task(self, task_id: str) -> dict:
        return self._request("GET", f"/v1/tasks/{task_id}")

    def list_tasks(self, state: str | None = None, limit: int = 100) -> dict:
        return self._request("GET", "/v1/tasks", query={"state": state, "limit": limit})

    def result(
        self,
        task_id: str,
        subtask_id: str,
        success: bool,
        *,
        seconds: float | None = None,
        error: str | None = None,
        failure_kind: str | None = None,
        message: str | None = None,
        final_snapshot: dict | None = None,
        metrics: dict | None = None,
    ) -> dict:
        body: dict[str, Any] = {"success": bool(success)}
        for key, value in (
            ("seconds", seconds),
            ("error", error),
            ("failure_kind", failure_kind),
            ("message", message),
            ("final_snapshot", final_snapshot),
            ("metrics", metrics),
        ):
            if value is not None:
                body[key] = value
        return self._request("POST", f"/v1/tasks/{task_id}/subtasks/{subtask_id}/result", body)

    def observations(
        self, task_id: str, snapshot: dict, subtask_id: str | None = None, note: str | None = None
    ) -> dict:
        body: dict[str, Any] = {"snapshot": snapshot}
        if subtask_id is not None:
            body["subtask_id"] = subtask_id
        if note is not None:
            body["note"] = note
        return self._request("POST", f"/v1/tasks/{task_id}/observations", body)

    def cancel(self, task_id: str, reason: str | None = None) -> dict:
        return self._request("POST", f"/v1/tasks/{task_id}/cancel", query={"reason": reason})

    def events(self, task_id: str, after: int | None = None, limit: int = 500) -> dict:
        return self._request("GET", f"/v1/tasks/{task_id}/events", query={"after": after, "limit": limit})

    def plan_schema(self) -> dict:
        return self._request("GET", "/v1/schemas/plan")

    def task_schema(self) -> dict:
        return self._request("GET", "/v1/schemas/task")

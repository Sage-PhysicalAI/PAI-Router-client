# SPDX-License-Identifier: MIT
"""HTTP failures shared by the catalog and WebSocket upgrade."""

from __future__ import annotations

import json
import re


def request_id_header(headers) -> str | None:
    """Ignore ambiguous IDs when both gateway and proxy add a header."""
    values = headers.get_all("X-Request-ID") or []
    return values[0] if len(values) == 1 else None


class HTTPErrorMixin:
    """Decode a gateway rejection. A proxy may respond without a JSON body."""

    HINTS: dict[int, str] = {}

    def __init__(
        self, status: int | None, message: str, body: bytes = b"", request_id: str | None = None, *, path: str = ""
    ) -> None:
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        self.status = status
        self.code: str | None = data.get("code")
        self.message: str = data.get("error") or data.get("message") or message
        self.provider_error: dict | None = data.get("provider_error")
        self.problems: list = data.get("problems", [])
        rid = data.get("request_id") or request_id
        self.request_id = rid if isinstance(rid, str) and re.fullmatch(r"[0-9a-f]{32}", rid) else None

        label = f"HTTP {status}" if status is not None else ""
        if self.code is not None:
            label += f" [{self.code}]"
        text = f"{label}: {self.message}" if label else self.message
        if path:
            text = f"{path}: {text}"
        if status in self.HINTS:
            text += f"; {self.HINTS[status]}"
        if self.request_id and self.request_id not in text:
            text += f" [request_id={self.request_id}]"
        super().__init__(text)

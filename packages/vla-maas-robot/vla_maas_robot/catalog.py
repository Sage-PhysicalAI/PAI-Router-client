# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Read the gateway's model list, model cards and embodiment cards over HTTP GET.

The robot key sees only the models it may use. ``ws://`` / ``wss://`` gateway
URLs map to ``http://`` / ``https://`` on the same host.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from vla_maas_robot._http import HTTPErrorMixin, request_id_header


class CatalogError(HTTPErrorMixin, RuntimeError):
    """A catalog request failed or could not reach the gateway."""


def http_base(gateway_url: str) -> str:
    """Keep the gateway's reverse-proxy prefix when switching from WebSocket to HTTP."""
    parts = urllib.parse.urlsplit(gateway_url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    if scheme not in ("http", "https"):
        raise ValueError(f"gateway url must be ws://, wss://, http:// or https://, got {gateway_url!r}")
    return urllib.parse.urlunsplit((scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


class Catalog:
    def __init__(self, gateway_url: str, api_key: str | None, timeout_s: float = 10.0) -> None:
        self.base, self.api_key, self.timeout_s = http_base(gateway_url), api_key, timeout_s

    def _get(self, path: str, **query: str | None) -> dict:
        q = urllib.parse.urlencode({k: v for k, v in query.items() if v})
        req = urllib.request.Request(f"{self.base}{path}{'?' + q if q else ''}")
        if self.api_key:
            req.add_header("Authorization", f"Api-Key {self.api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise CatalogError(
                exc.code, exc.reason, exc.read(), request_id_header(exc.headers), path=path
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise CatalogError(None, f"cannot reach the gateway at {self.base}: {exc}") from exc

    def models(self, embodiment: str | None = None) -> list[dict]:
        return self._get("/v1/models", embodiment=embodiment)["models"]

    def model(self, model: str, embodiment: str | None = None) -> dict:
        return self._get(f"/v1/models/{urllib.parse.quote(model)}", embodiment=embodiment)

    def whoami(self) -> dict:
        """What this key is on the gateway: ``kind`` operator / robot / tenant, ``tenant``, ``key_id``,
        ``robot_id`` binding and the ``models`` it may use. Older gateways answer 404."""
        return self._get("/v1/whoami")

    def embodiments(self) -> list[dict]:
        return self._get("/v1/embodiments")["embodiments"]

    def embodiment(self, embodiment: str) -> dict:
        return self._get(f"/v1/embodiments/{urllib.parse.quote(embodiment)}")

# SPDX-License-Identifier: MIT
"""Where the robot's API key comes from, and the local credentials file.

Keys are issued per tenant on the MaaS dashboard (``maas_<id>_<secret>``) or
by the gateway operator. The client looks for one in this order and uses the
first it finds:

1. an explicit key (``Robot(api_key=...)``, ``robotctl --key``, ``gateway.api_key``);
2. the variable named by ``gateway.api_key_env`` / ``--key-env`` (default ``VLA_MAAS_API_KEY``);
3. the file named by ``gateway.api_key_file`` (the key on its first line);
4. the credentials file, for this gateway (``robotctl login`` writes it).

The credentials file is ``$VLA_MAAS_CREDENTIALS`` or
``$XDG_CONFIG_HOME/vla-maas/credentials.json`` (``~/.config/...``), mode 600,
one entry per gateway host::

    {"gateways": {"https://pai-router.shlab.org.cn/gateway": {"api_key": "maas_...", "tenant": "acme", "key_id": "..."}}}
"""

from __future__ import annotations

import json
import os
import stat
import urllib.parse
from pathlib import Path

DEFAULT_KEY_ENV = "VLA_MAAS_API_KEY"


class CredentialsError(RuntimeError):
    pass


def credentials_path() -> Path:
    explicit = os.environ.get("VLA_MAAS_CREDENTIALS")
    if explicit:
        return Path(explicit).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "vla-maas" / "credentials.json"


def gateway_id(gateway_url: str) -> str:
    """``wss://h:9000/x`` and ``https://h:9000`` name the same gateway: ``https://h:9000``."""
    if "://" not in gateway_url:
        gateway_url = f"ws://{gateway_url}"
    parts = urllib.parse.urlsplit(gateway_url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    return f"{scheme}://{parts.netloc.lower()}"


def _load(path: Path) -> dict:
    if not path.exists():
        return {"gateways": {}}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise CredentialsError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("gateways"), dict):
        raise CredentialsError(f"{path}: expected {{'gateways': {{...}}}}")
    return data


def stored_key(gateway_url: str, path: Path | None = None) -> str | None:
    path = path or credentials_path()
    if not gateway_url:
        return None
    entry = _load(path)["gateways"].get(gateway_id(gateway_url))
    return entry.get("api_key") if isinstance(entry, dict) else None


def save_key(gateway_url: str, api_key: str, info: dict | None = None, path: Path | None = None) -> Path:
    """Store the key for this gateway, readable by this user only."""
    path = path or credentials_path()
    data = _load(path)
    data["gateways"][gateway_id(gateway_url)] = {"api_key": api_key, **(info or {})}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return path


def forget_key(gateway_url: str, path: Path | None = None) -> bool:
    path = path or credentials_path()
    data = _load(path)
    if data["gateways"].pop(gateway_id(gateway_url), None) is None:
        return False
    save_path = path.with_suffix(".tmp")
    fd = os.open(save_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    save_path.replace(path)
    return True


def read_key_file(path: str | Path) -> str:
    p = Path(path).expanduser()
    try:
        mode = p.stat().st_mode
        text = p.read_text()
    except OSError as exc:
        raise CredentialsError(f"cannot read api_key_file {p}: {exc}") from exc
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise CredentialsError(f"api_key_file {p} is readable by others; chmod 600 it")
    key = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not key:
        raise CredentialsError(f"api_key_file {p} is empty")
    return key


def resolve_key(
    gateway_url: str = "",
    api_key: str | None = None,
    key_env: str | None = DEFAULT_KEY_ENV,
    key_file: str | Path | None = None,
) -> str | None:
    """The first key found in the order in the module docstring, or None."""
    if api_key:
        return api_key
    if key_env and os.environ.get(key_env):
        return os.environ[key_env]
    if key_file:
        return read_key_file(key_file)
    try:
        return stored_key(gateway_url)
    except CredentialsError:
        return None

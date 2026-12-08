# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""``robotctl ui``: a local browser console for one robot PC.

Steps: connect to the gateway, identify the arm and cameras, check the
vendor SDK, pick a model this robot type may use (with its contract), write
the robot YAML, self-check, run. It is a thin layer over the same functions as
the CLI (``detect``, ``sdk_status``, ``Catalog``, ``write_profile``,
``check_robot``, ``run_robot``).

Safety: the server binds to 127.0.0.1 by default and every API call needs the
token printed at start-up. Runs from the console are ``dry_run`` or ``slow``
only; ``live`` stays a deliberate ``robotctl run --mode live`` at the
terminal. Stop holds the arm; it is not an e-stop.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import subprocess
import threading
import time
import webbrowser
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from vla_maas_robot.catalog import Catalog, CatalogError
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.credentials import (
    DEFAULT_KEY_ENV,
    CredentialsError,
    gateway_id,
    read_key_file,
    save_key,
    stored_key,
)
from vla_maas_robot.detect import detect, match_cameras
from vla_maas_robot.profile import make_profile, write_profile
from vla_maas_robot.sdks import SDKS, camera_status, install_command, sdk_status

PAGE = Path(__file__).with_name("ui.html")
UI_MODES = ("dry_run", "slow")


class Console:
    """State shared by the request threads: the gateway login, the robot file, the run."""

    def __init__(self, robot: str | None = None, root: str = "/") -> None:
        self.root = root
        self.robot_path = robot
        self.gateway_url: str | None = None
        self.api_key: str | None = None  # a key typed on the page; held in memory only
        self.identity: dict | None = None  # the gateway's /v1/whoami for the key in use
        self.lock = threading.Lock()
        self.log: deque[dict] = deque(maxlen=500)
        self.seq = 0
        self.run_thread: threading.Thread | None = None
        self.stop = threading.Event()
        self.run_state = "idle"
        self.run_mode: str | None = None
        if robot and Path(robot).exists():
            self.gateway_url = (yaml.safe_load(Path(robot).read_text()) or {}).get("gateway", {}).get("url")

    def key(self) -> tuple[str | None, str | None]:
        """The key for the gateway now set, and where it came from.

        A key typed on the page wins; otherwise the robot client's own order
        (credentials.py): the robot YAML's ``api_key``, its ``api_key_env``
        (default ``VLA_MAAS_API_KEY``), its ``api_key_file``, then the key
        ``robotctl login`` stored for this gateway. Looked up again on every
        call, so a gateway changed on the page gets its own stored key.
        """
        if self.api_key:
            return self.api_key, "typed"
        gw: dict = {}
        if self.robot_path and Path(self.robot_path).exists():
            gw = dict((yaml.safe_load(Path(self.robot_path).read_text()) or {}).get("gateway") or {})
        if gw.get("api_key"):
            return str(gw["api_key"]), "robot_file"
        env = gw.get("api_key_env") or DEFAULT_KEY_ENV
        if os.environ.get(env):
            return os.environ[env], f"env:{env}"
        if gw.get("api_key_file"):
            path = Path(gw["api_key_file"]).expanduser()
            if not path.is_absolute():
                path = Path(self.robot_path).parent / path
            return read_key_file(path), "key_file"
        try:
            stored = stored_key(self.gateway_url or "")
        except CredentialsError:
            stored = None
        return (stored, "login") if stored else (None, None)

    def say(self, line: str) -> None:
        with self.lock:
            self.seq += 1
            self.log.append({"n": self.seq, "t": time.time(), "line": line})

    # -- API ----------------------------------------------------------------

    def state(self, since: int = 0) -> dict:
        profile = None
        if self.robot_path and Path(self.robot_path).exists():
            profile = yaml.safe_load(Path(self.robot_path).read_text())
        with self.lock:
            log = [e for e in self.log if e["n"] > since]
        return {
            "robot_path": self.robot_path,
            "profile": profile,
            "gateway": self.gateway_url,
            "key_set": bool(self._key_quiet()[0]),
            "key_source": self._key_quiet()[1],
            "identity": self.identity,
            "run": {"state": self.run_state, "mode": self.run_mode},
            "modes": list(UI_MODES),
            "drivers": {k: {"display_name": v.display_name, "embodiment": v.embodiment} for k, v in SDKS.items()},
            "log": log,
        }

    def _key_quiet(self) -> tuple[str | None, str | None]:
        try:
            return self.key()
        except CredentialsError:
            return None, None

    def detect(self, _: dict) -> dict:
        found = detect(self.root)
        settings = {a["driver"]: a["settings"] for a in found["arms"]}
        found["sdks"] = {k: sdk_status(k, settings.get(k)) for k in SDKS}
        found["camera_sdks"] = {k: camera_status(k) for k in {c["kind"] for c in found["cameras"]}}
        return found

    def _catalog(self) -> Catalog:
        if not self.gateway_url:
            raise CatalogError(None, "connect to a gateway first")
        return Catalog(self.gateway_url, self.key()[0])

    def gateway(self, body: dict) -> dict:
        url = str(body.get("url") or "").strip()
        if not url:
            raise CatalogError(None, "gateway url is required")
        typed = str(body.get("key") or "").strip()  # a pasted key often carries a newline
        before = (self.gateway_url, self.api_key)
        if url != self.gateway_url and not typed:
            self.api_key = None  # a key typed for another gateway is not this one's
        self.gateway_url = url
        if typed:
            self.api_key = typed
        try:
            key, source = self.key()
            if not key:
                raise CatalogError(
                    None,
                    f"no API key: enter the key issued for this robot, set ${DEFAULT_KEY_ENV} or run robotctl login --gateway {url}",
                )
            catalog = self._catalog()
            try:
                identity = catalog.whoami()
            except CatalogError as exc:
                if exc.status != 404:  # 404: a gateway without /v1/whoami; the models call below still checks the key
                    raise
                identity = None
            models = [m for m in catalog.models(body.get("embodiment") or None) if m.get("act") is not False]
        except Exception:
            if typed:  # a rejected key does not replace the one that worked
                self.gateway_url, self.api_key = before
            raise
        self.identity = identity
        saved = None
        if typed and body.get("remember"):
            info = {k: identity[k] for k in ("kind", "tenant", "key_id", "robot_id") if (identity or {}).get(k) is not None}
            saved = str(save_key(url, typed, info))
            self.say(f"key saved for {gateway_id(url)} in {saved}")
        self.say(f"gateway {url}: {len(models)} model(s), key from {source}" + (f", {_who(identity)}" if identity else ""))
        return {"models": models, "key_source": source, "identity": identity, "saved": saved}

    def model(self, body: dict) -> dict:
        catalog = self._catalog()
        model = str(body["model"])
        info = catalog.model(model, body.get("embodiment") or None)
        if info.get("act") is False:
            raise CatalogError(None, f"{model} has no /act adapter (OpenPI relay only)")
        roles = list(body.get("camera_roles") or [])
        info["cameras"] = match_cameras(list((info.get("requires") or {}).get("images", {})), roles)
        if body.get("embodiment"):
            try:
                info["embodiment_card"] = catalog.embodiment(str(body["embodiment"]))
            except CatalogError:
                info["embodiment_card"] = None
        return info

    def profile(self, body: dict) -> dict:
        path = str(body.get("path") or self.robot_path or "robots/robot.yaml")
        profile = make_profile(
            robot_id=str(body.get("robot_id") or f"{body['driver']}-01"),
            driver=str(body["driver"]),
            gateway_url=str(body.get("gateway") or self.gateway_url or ""),
            model=str(body.get("model") or "<gateway route>"),
            cameras={str(k): dict(v) for k, v in (body.get("cameras") or {}).items()},
            driver_settings=dict(body.get("driver_settings") or {}),
        )
        text = write_profile(path, profile, overwrite=bool(body.get("overwrite")))
        self.robot_path = path
        self.say(f"wrote {path}")
        return {"path": path, "text": text}

    def _config(self):
        if not self.robot_path:
            raise ValueError("write or open a robot YAML first")
        cfg = load_robot_config(self.robot_path)
        key = self.key()[0]
        if key:
            cfg.gateway.api_key = key
        return cfg

    def check(self, _: dict) -> dict:
        from vla_maas_robot.robotctl import check_robot

        if self.run_state == "running":
            raise ValueError("a run is in progress")
        lines: list[str] = []

        def out(line: str) -> None:
            lines.append(line)
            self.say(line)

        try:
            code = check_robot(self._config(), out)
        except Exception as exc:  # hardware and network errors go to the page, not a stack trace
            out(f"check failed: {type(exc).__name__}: {exc}")
            code = 1
        return {"ok": code == 0, "lines": lines}

    def run(self, body: dict) -> dict:
        from vla_maas_robot.robotctl import run_robot

        mode = body.get("mode") or "dry_run"
        if mode not in UI_MODES:
            raise ValueError(f"the console runs {list(UI_MODES)} only; use robotctl run --mode live at the terminal")
        if mode != "dry_run" and body.get("confirm") != "yes":
            raise ValueError("slow moves the arm: confirm with 'yes'")
        instruction = str(body.get("instruction") or "").strip()
        if not instruction:
            raise ValueError("instruction is required")
        cfg = self._config()
        if self.run_thread and self.run_thread.is_alive():
            raise ValueError("a run is in progress")
        self.stop.clear()
        self.run_state, self.run_mode = "running", mode

        def work() -> None:
            try:
                code = run_robot(
                    cfg,
                    mode=mode,
                    instruction=instruction,
                    episodes=int(body.get("episodes") or 1),
                    max_steps=int(body.get("max_steps") or 600),
                    stop=self.stop,
                    out=self.say,
                )
                self.say(f"run finished (exit {code})")
            except Exception as exc:
                self.say(f"run failed: {type(exc).__name__}: {exc}")
            finally:
                self.run_state = "idle"

        self.run_thread = threading.Thread(target=work, daemon=True, name="robotctl-run")
        self.run_thread.start()
        self.say(f"run started: mode={mode}, instruction={instruction!r}")
        return {"ok": True}

    def halt(self, _: dict) -> dict:
        self.stop.set()
        self.say("stop requested: the arm holds at the end of this tick")
        return {"ok": True}

    def install(self, body: dict) -> dict:
        driver = str(body.get("driver"))
        cmd = install_command(driver)
        if cmd is None:
            raise ValueError(f"{driver}: nothing pip can install; follow the manual steps")
        self.say("$ " + shlex.join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        for line in (proc.stdout + proc.stderr).splitlines()[-20:]:
            self.say(line)
        return {"ok": proc.returncode == 0, "status": sdk_status(driver)}


def _who(me: dict) -> str:
    parts = [me.get("kind") or "key"]
    for k in ("tenant", "key_id", "robot_id"):
        if me.get(k):
            parts.append(f"{k}={me[k]}")
    return " ".join(parts)


def make_handler(console: Console, token: str) -> type[BaseHTTPRequestHandler]:
    posts = {
        "/api/detect": console.detect,
        "/api/gateway": console.gateway,
        "/api/model": console.model,
        "/api/profile": console.profile,
        "/api/check": console.check,
        "/api/run": console.run,
        "/api/stop": console.halt,
        "/api/sdk/install": console.install,
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "robotctl-ui"

        def log_message(self, *_: object) -> None:  # keep the terminal for the start-up line
            pass

        def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode())

        def _authorized(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Token", ""), token)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path == "/":
                self._send(HTTPStatus.OK, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                if not self._authorized():
                    return self._json(HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong token"})
                since = int((dict(p.split("=", 1) for p in url.query.split("&") if "=" in p)).get("since", 0))
                self._json(HTTPStatus.OK, console.state(since))
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:
            handler = posts.get(urlsplit(self.path).path)
            if handler is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            if not self._authorized():
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "missing or wrong token"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                self._json(HTTPStatus.OK, handler(body))
            except CatalogError as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            except (ValueError, KeyError, FileExistsError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return Handler


def start(host: str, port: int, console: Console, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    token = token or secrets.token_urlsafe(16)
    server = ThreadingHTTPServer((host, port), make_handler(console, token))
    threading.Thread(target=server.serve_forever, daemon=True, name="robotctl-ui").start()
    return server, token


def serve(host: str, port: int, robot: str | None = None, root: str = "/", open_browser: bool = True) -> int:
    console = Console(robot, root)
    server, token = start(host, port, console)
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{server.server_address[1]}/#token={token}"
    print(f"robotctl ui on {url}  (Ctrl+C to quit)")
    if host not in ("127.0.0.1", "localhost"):
        print("warning: reachable from other machines; anyone with the token can drive this arm in slow mode")
    if open_browser:
        webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        console.stop.set()
        if console.run_thread:
            console.run_thread.join(timeout=5)
    finally:
        server.shutdown()
    return 0

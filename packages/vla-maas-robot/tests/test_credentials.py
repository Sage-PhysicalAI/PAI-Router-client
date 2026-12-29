# SPDX-License-Identifier: MIT
"""API key resolution, the credentials file, robotctl login / whoami / logout, and gateway refusals."""

import json
import os
import stat
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from vla_maas_robot import robotctl
from vla_maas_robot.catalog import Catalog, CatalogError
from vla_maas_robot.client import GatewayRefused, PolicyClient
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.ui import Console
from vla_maas_robot.credentials import (
    CredentialsError,
    credentials_path,
    gateway_id,
    read_key_file,
    resolve_key,
    save_key,
    stored_key,
)
from websockets.datastructures import Headers
from websockets.http11 import Response
from websockets.sync.server import serve

KEY = "maas_abcdefghijkl_" + "x" * 43


@pytest.fixture(autouse=True)
def creds(tmp_path, monkeypatch):
    path = tmp_path / "creds" / "credentials.json"
    monkeypatch.setenv("VLA_MAAS_CREDENTIALS", str(path))
    monkeypatch.delenv("VLA_MAAS_API_KEY", raising=False)
    return path


def test_gateway_id_normalizes():
    assert gateway_id("wss://GW.example.com/v1") == gateway_id("https://gw.example.com") == "https://gw.example.com"
    assert gateway_id("gw:9000") == "http://gw:9000"


def test_resolution_order(tmp_path, creds, monkeypatch):
    assert resolve_key("wss://gw") is None
    save_key("wss://gw", "stored")
    assert credentials_path() == creds and stat.S_IMODE(os.stat(creds).st_mode) == 0o600
    assert resolve_key("https://gw") == "stored"
    key_file = tmp_path / "key"
    key_file.write_text("from-file\n")
    os.chmod(key_file, 0o600)
    assert resolve_key("wss://gw", key_file=key_file) == "from-file"
    monkeypatch.setenv("VLA_MAAS_API_KEY", "from-env")
    assert resolve_key("wss://gw", key_file=key_file) == "from-env"
    assert resolve_key("wss://gw", "explicit") == "explicit"
    os.chmod(key_file, 0o644)
    with pytest.raises(CredentialsError, match="chmod 600"):
        read_key_file(key_file)


def test_robot_file_falls_back_to_stored_key(tmp_path):
    save_key("wss://maas.example.com", KEY)
    robot = {"robot_id": "arm-01", "gateway": {"url": "wss://maas.example.com", "model": "m", "api_key_env": "UNSET_X"},
             "driver": {"kind": "mock"}}  # fmt: skip
    path = tmp_path / "r.yaml"
    path.write_text(yaml.safe_dump(robot))
    assert load_robot_config(path).gateway.api_key == KEY
    (tmp_path / "k").write_text("file-key")
    os.chmod(tmp_path / "k", 0o600)
    robot["gateway"]["api_key_file"] = "k"  # relative to the robot file
    path.write_text(yaml.safe_dump(robot))
    assert load_robot_config(path).gateway.api_key == "file-key"


class Whoami:
    def __init__(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                ok = self.headers.get("Authorization") == f"Api-Key {KEY}"
                if not ok:
                    body = {"error": "invalid or missing API key"}
                elif self.path.startswith("/v1/models"):
                    body = {"models": [{"id": "pi05"}]}
                else:
                    body = {"kind": "tenant", "tenant": "acme", "key_id": "abcdefghijkl", "robot_id": "arm-01",
                            "models": ["pi05"], "status": "active", "over_quota": False}  # fmt: skip
                data = json.dumps(body).encode()
                self.send_response(200 if ok else 401)
                self.send_header("Content-Length", str(len(data)))
                if not ok:
                    self.send_header("X-Request-ID", "a" * 32)
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"ws://127.0.0.1:{self.server.server_address[1]}"


def test_login_whoami_logout(capsys):
    gw = Whoami()
    try:
        assert robotctl.main(["login", "--gateway", gw.url, "--key", "wrong"]) == 2
        output = capsys.readouterr().out
        assert "key not saved" in output and stored_key(gw.url) is None
        assert "invalid or missing API key" in output and output.count("a" * 32) == 1
        with pytest.raises(CatalogError) as caught:
            Catalog(gw.url, "wrong").whoami()
        assert caught.value.status == 401 and caught.value.message == "invalid or missing API key"
        assert caught.value.request_id == "a" * 32 and caught.value.code is None
        assert "/v1/whoami" in str(caught.value)
        assert robotctl.main(["login", "--gateway", gw.url, "--key", KEY]) == 0
        assert "tenant acme" in capsys.readouterr().out and stored_key(gw.url) == KEY
        assert robotctl.main(["whoami", "--gateway", gw.url]) == 0  # uses the stored key
        assert "arm-01; models: pi05" in capsys.readouterr().out
        assert robotctl.main(["logout", "--gateway", gw.url]) == 0
        assert stored_key(gw.url) is None
        assert robotctl.main(["whoami", "--gateway", gw.url]) == 2
    finally:
        gw.server.shutdown()


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusal_is_explained(status):
    def refuse(_conn, _request):
        detail = {"error": f"nope {status}"}
        if status == 403:
            detail.update(code="forbidden", request_id="b" * 32)
        body = json.dumps(detail).encode()
        headers = Headers([("Content-Type", "application/json"), ("Content-Length", str(len(body)))])
        if status == 401:
            headers["X-Request-ID"] = "a" * 32
            headers["X-Request-ID"] = "b" * 32
        elif status == 429:
            headers["X-Request-ID"] = "c" * 32
        return Response(status, HTTPStatus(status).phrase, headers, body)

    with serve(lambda ws: None, "127.0.0.1", 0, process_request=refuse) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        client = PolicyClient(url, "m", "arm-01", KEY)
        with pytest.raises(GatewayRefused) as exc:
            client.connect(None)
        server.shutdown()
    assert exc.value.status == status and f"nope {status}" in str(exc.value)
    assert GatewayRefused.HINTS[status] in str(exc.value)
    assert exc.value.message == f"nope {status}"
    assert exc.value.code == ("forbidden" if status == 403 else None)
    assert exc.value.request_id == {401: None, 403: "b" * 32, 429: "c" * 32}[status]


def test_console_uses_the_login_key_and_shows_whose_it_is(tmp_path, monkeypatch):
    gw = Whoami()
    try:
        # No robot file, nothing typed: the key robotctl login stored for this gateway.
        save_key(gw.url, KEY)
        console = Console(root=str(tmp_path))
        r = console.gateway({"url": gw.url})
        assert r["key_source"] == "login" and r["identity"]["tenant"] == "acme" and r["models"] == [{"id": "pi05"}]
        assert console.state()["key_source"] == "login"
        # $VLA_MAAS_API_KEY comes before the stored key, as on the CLI, and the page says so.
        monkeypatch.setenv("VLA_MAAS_API_KEY", "old-robot-key")
        with pytest.raises(Exception, match="401"):
            Console(root=str(tmp_path)).gateway({"url": gw.url})
        # A key typed on the page wins, pasted newline and all, and can be remembered like robotctl login.
        stored_key_path = credentials_path()
        stored_key_path.unlink()
        console = Console(root=str(tmp_path))
        r = console.gateway({"url": gw.url, "key": KEY + "\n", "remember": True})
        assert r["key_source"] == "typed" and r["saved"] and stored_key(gw.url) == KEY
        # A rejected key does not replace the one that worked.
        with pytest.raises(Exception, match="401"):
            console.gateway({"url": gw.url, "key": "wrong"})
        assert console.key() == (KEY, "typed")
        # The robot file's own key setting is used for check / run as well.
        robot = tmp_path / "r.yaml"
        robot.write_text(yaml.safe_dump({"robot_id": "arm-01", "gateway": {"url": gw.url, "model": "pi05", "api_key_env": "UNSET_Y"},
                                         "driver": {"kind": "mock"}}))  # fmt: skip
        console = Console(str(robot), root=str(tmp_path))
        assert console.key() == (KEY, "login") and console._config().gateway.api_key == KEY
    finally:
        gw.server.shutdown()

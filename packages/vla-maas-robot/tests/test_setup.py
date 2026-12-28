# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Setup helpers: SDK table, hardware detection, robot YAML writing and the local console's auth."""

import io
import json
import os
import urllib.error
import urllib.request

import pytest
from vla_maas_robot import sdks
from vla_maas_robot.catalog import Catalog, CatalogError, http_base
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.detect import CameraFound, assign_roles, detect, match_cameras
from vla_maas_robot.driver import DRIVERS
from vla_maas_robot.profile import make_profile, write_profile
from vla_maas_robot import robotctl
from vla_maas_robot.robotctl import main
from vla_maas_robot.ui import Console, start


def test_every_driver_has_an_sdk_entry():
    assert set(sdks.SDKS) == set(DRIVERS)


def test_sdk_status():
    assert sdks.sdk_status("mock")["ready"]
    st = sdks.sdk_status("piper", find=lambda m: False)
    assert not st["ready"] and st["missing"] == ["piper_sdk"] and st["install"][-1] == "piper_sdk>=0.6"
    assert sdks.sdk_status("piper", find=lambda m: True)["ready"]
    st = sdks.sdk_status("arx", find=lambda m: True, python=(3, 12))
    assert not st["ready"] and "needs Python 3.11" in st["problems"][0] and st["install"] is None
    assert sdks.install_command("arx") is None


def test_sdk_found_under_the_driver_path(tmp_path):
    (tmp_path / "bimanual").mkdir()
    st = sdks.sdk_status("arx", {"bimanual_path": str(tmp_path)}, find=lambda m: False, python=(3, 11))
    assert st["ready"], st


def _fake_host(root):
    net = root / "sys/class/net"
    for name, device_driver in (("can0", "gs_usb"), ("can1", None), ("eth0", "e1000")):
        iface = net / name
        iface.mkdir(parents=True)
        (iface / "type").write_text("1\n" if name == "eth0" else "280\n")
        (iface / "flags").write_text("0x1043\n" if name != "can1" else "0x40\n")
        if device_driver:
            drv = root / "sys/bus/usb/drivers" / device_driver
            drv.mkdir(parents=True)
            (iface / "device").mkdir()
            os.symlink(drv, iface / "device" / "driver")
    (root / "dev").mkdir()
    (root / "dev/arxcan0").write_text("")
    v4l = root / "sys/class/video4linux"
    for node, name, index in (
        ("video0", "Intel(R) RealSense(TM) Depth Ca", "0"),
        ("video2", "USB Wrist Camera", "0"),
        ("video3", "USB Wrist Camera", "1"),
        ("video10", "HD Webcam", "0"),
    ):
        (v4l / node).mkdir(parents=True)
        (v4l / node / "name").write_text(name + "\n")
        (v4l / node / "index").write_text(index + "\n")


def test_detect(tmp_path):
    _fake_host(tmp_path)
    found = detect(tmp_path, realsense=[("123456", "Intel RealSense D435")])
    ports = {p["name"]: p for p in found["can_ports"]}
    assert set(ports) == {"can0", "can1"} and ports["can0"]["usb_driver"] == "gs_usb" and not ports["can1"]["up"]
    arms = {a["driver"]: a for a in found["arms"]}
    assert arms["arx"]["confidence"] == "likely" and arms["arx"]["settings"] == {"can_port": "can1"}
    assert arms["piper"]["settings"] == {"can_name": "can0"} and "mock" in arms
    cams = [
        (c["kind"], c["role"], c["settings"].get("device") or c["settings"].get("serial")) for c in found["cameras"]
    ]
    # the realsense video node and the camera's metadata node are not separate cameras
    assert cams == [("realsense", "front", "123456"), ("uvc", "wrist", "/dev/video2"), ("uvc", "extra_1", "/dev/video10")]
    assert match_cameras(["front", "wrist"], ["front", "wrist", "top"]) == {
        "missing": [],
        "unused": ["top"],
        "ok": True,
    }
    assert not match_cameras(["front", "left"], ["front"])["ok"]


def test_detect_respects_wrist_sides_and_matching_does_not_infer_aliases():
    cams = assign_roles([CameraFound("uvc", name, {}) for name in ["Right wrist", "Main", "wrist_left"]])
    assert [c.role for c in cams] == ["wrist_right", "front", "wrist_left"]
    duplicates = [CameraFound("uvc", "Left Wrist", {}) for _ in range(3)]
    assert [c.role for c in assign_roles(duplicates)] == ["wrist_left", "extra_1", "extra_2"]
    unnamed = [CameraFound("uvc", "HD Webcam", {}) for _ in range(8)]
    roles = [c.role for c in assign_roles(unnamed)]
    assert len(set(roles)) == 8 and {"wrist_left", "wrist_right"}.isdisjoint(roles)
    assert match_cameras(["wrist_left", "front"], ["front", "top", "wrist_left"]) == {
        "ok": True, "missing": [], "unused": ["top"]
    }
    assert match_cameras(["wrist", "front"], ["wrist_left", "top", "right"])["missing"] == ["wrist", "front"]


def test_detect_on_an_empty_host(tmp_path):
    found = detect(tmp_path, realsense=[])
    assert found["cameras"] == [] and [a["driver"] for a in found["arms"]] == ["mock"]


def test_profile_round_trip(tmp_path):
    profile = make_profile(
        robot_id="arx-01",
        driver="arx",
        gateway_url="ws://gw:9000",
        model="pi05_arx",
        cameras={"front": {"kind": "mock"}},
        driver_settings={"can_port": "can3"},
    )
    path = tmp_path / "arx.yaml"
    write_profile(path, profile)
    cfg = load_robot_config(path)
    assert cfg.driver["kind"] == "arx" and cfg.driver["can_port"] == "can3" and cfg.safety.start_mode == "dry_run"
    assert tuple(cfg.calibration.gripper_raw_range) == (0.0, 3.449)
    with pytest.raises(FileExistsError):
        write_profile(path, profile)
    with pytest.raises(ValueError, match="camera keys"):
        write_profile(tmp_path / "bad.yaml", {**profile, "cameras": {"Rear Cam": {"kind": "mock"}}})
    assert not (tmp_path / "bad.yaml").exists() and not (tmp_path / "bad.yaml.tmp").exists()


@pytest.mark.parametrize("driver, roles", [("piper", []), ("quanta_x1_pro_mock", ["front", "wrist_left", "wrist_right"])])
def test_init_only_supplies_automatic_mock_views_for_simulated_arms(tmp_path, driver, roles):
    out = tmp_path / "arm.yaml"
    assert main(["init", "--root", str(tmp_path), "--gateway", "ws://127.0.0.1:1",
                 "--driver", driver, "--out", str(out)]) == 0
    assert list(load_robot_config(out).cameras) == roles


def test_init_and_detect_without_a_gateway(tmp_path, capsys):
    out = tmp_path / "me.yaml"
    assert main(["init", "--root", str(tmp_path), "--gateway", "ws://127.0.0.1:1", "--out", str(out)]) == 0
    cfg = load_robot_config(out)
    assert cfg.driver["kind"] == "mock" and set(cfg.cameras) == {"front", "wrist"}
    capsys.readouterr()
    assert main(["detect", "--root", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["arms"][0]["driver"] == "mock"


def test_http_base():
    assert http_base("ws://h:9000/") == "http://h:9000" and http_base("wss://h") == "https://h"
    assert http_base("wss://h/team/gateway/?unused=1#ignored") == "https://h/team/gateway"
    assert http_base("http://h:9000/gateway") == "http://h:9000/gateway"
    with pytest.raises(ValueError):
        http_base("ftp://h")


def test_catalog_and_cli_preserve_gateway_prefix(monkeypatch):
    urls = []

    def capture(request, timeout):
        urls.append(request.full_url)
        return io.BytesIO(b'{"models": [], "embodiments": []}')

    monkeypatch.setattr(urllib.request, "urlopen", capture)
    monkeypatch.setattr(robotctl, "_key", lambda args: None)
    gateway = "wss://example.test/team/gateway/"
    catalog = Catalog(gateway, None)
    catalog.whoami()
    catalog.models()
    catalog.embodiments()
    catalog.embodiment("mock")
    assert main(["models", "--gateway", gateway, "--model", "p1", "--embodiment", "mock"]) == 0
    assert urls == [
        "https://example.test/team/gateway/v1/whoami",
        "https://example.test/team/gateway/v1/models",
        "https://example.test/team/gateway/v1/embodiments",
        "https://example.test/team/gateway/v1/embodiments/mock",
        "https://example.test/team/gateway/v1/models/p1?embodiment=mock",
    ]


def test_console_needs_the_token(tmp_path):
    server, token = start("127.0.0.1", 0, Console(root=str(tmp_path)))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as resp:
            assert b"robotctl ui" in resp.read()
        for path, data in (("/api/state", None), ("/api/detect", b"{}")):
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(urllib.request.Request(base + path, data=data))
            assert err.value.code == 401
        req = urllib.request.Request(
            base + "/api/run", data=b'{"mode": "live", "instruction": "x"}', headers={"X-Token": token}
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        assert err.value.code == 400 and b"live" in err.value.read()
        req = urllib.request.Request(base + "/api/detect", data=b"{}", headers={"X-Token": token})
        with urllib.request.urlopen(req) as resp:
            body = json.loads(resp.read())
        assert body["arms"][-1]["driver"] == "mock" and body["sdks"]["mock"]["ready"]
    finally:
        server.shutdown()


class _FakeCatalog:
    def __init__(self, rows):
        self.rows = rows

    def models(self, embodiment=None):
        return self.rows

    def model(self, name, embodiment=None):
        return next(row for row in self.rows if row["id"] == name)


def test_models_hides_native_relay_routes(monkeypatch, capsys):
    rows = [
        {"id": "pi05", "display_name": "π0.5 relay", "revision": "r1", "act": False, "embodiments": None},
        {"id": "legacy", "display_name": "Legacy catalog", "revision": "r0", "embodiments": None},
        {"id": "pi05_mock", "display_name": "Mock", "revision": "r2", "act": True,
         "embodiments": ["mock"], "client_sdk": "vla-maas-robot"},
    ]
    monkeypatch.setattr(robotctl, "_catalog", lambda args: _FakeCatalog(rows))
    assert robotctl.main(["models", "--gateway", "ws://gw"]) == 0
    out = capsys.readouterr().out
    assert "pi05_mock" in out and "legacy" in out and "pi05:" not in out
    assert "no /act" not in out

    assert robotctl.main(["models", "--gateway", "ws://gw", "--all"]) == 0
    out = capsys.readouterr().out
    assert "pi05:" in out and "no /act" in out

    monkeypatch.setattr(robotctl, "_catalog", lambda args: _FakeCatalog([rows[0]]))
    assert robotctl.main(["models", "--gateway", "ws://gw"]) == 0
    assert "no /act model route" in capsys.readouterr().out


def test_model_warnings_for_production_routes():
    # An old catalog's list of robot types does not describe I/O compatibility.
    assert robotctl.model_warnings("policy", {"act": True, "card": {"embodiments": {"piper": {}}}}, "mock") == []
    assert "joint_pos" in " ".join(
        robotctl.model_warnings(
            "pi05_arx", {"act": True, "card": {"embodiments": {"mock": {}}}, "provides": {"space": "eef_pose"}}, "mock"
        )
    )
    assert "/act" in " ".join(robotctl.model_warnings("pi05_relay", {"act": False}, "piper"))


def test_proxy_rejection_uses_status_and_header_only():
    exc = CatalogError(502, "Bad Gateway", b"<html>Private proxy details</html>", "a" * 32)
    assert exc.code is None and exc.provider_error is None
    assert str(exc) == f"HTTP 502: Bad Gateway [request_id={'a' * 32}]"
    failure = CatalogError(None, "Could not connect")
    assert failure.request_id is None and failure.code is None
    assert str(failure) == "Could not connect"

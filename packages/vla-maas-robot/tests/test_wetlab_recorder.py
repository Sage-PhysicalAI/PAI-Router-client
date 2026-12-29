# SPDX-License-Identifier: MIT
"""Edge-runner trajectory recording: start/stop over SSH, copy, convert, upload, report."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from vla_maas_robot.wetlab_recorder import (
    RecorderConfig,
    RecorderManager,
    parse_result,
)
from vla_maas_robot.wetlab_runner import EdgeRunner, normalize_endpoint

SERIALS = {"g202": "G2EXAMPLE00202", "g203": "G2EXAMPLE00203"}
ROBOTS = {
    "g202": {"ip": "192.0.2.202", "mqtt_port": 1883, "gripper_port": 18765, "gripper_token": ""},
    "g203": {"ip": "192.0.2.203", "mqtt_port": 1883, "gripper_port": 18765, "gripper_token": ""},
}
VIDEOS = ["observation.images.top_head", "observation.images.hand_left", "observation.images.hand_right"]
RUN_ROOT = "s3://example-bucket/maas-backflow/20261222/session=wlr_test/"
PARAMS = {
    "run_id": "wlr_test",
    "workflow": "full_flow",
    "title": "全域流程",
    "robots": ["g202", "g203"],
    "upload_root": RUN_ROOT,
    "max_duration_s": 600,
}


def wait_until(fn, timeout: float = 5.0, interval: float = 0.01):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s; last={last!r}")


class FakeSsh:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_hosts: set[str] = set()
        self.session_by_host: dict[str, str] = {}
        self.md5: str | None = None
        self.newest: dict[str, str] = {}

    def __call__(self, rec, script: str, timeout_s: float):
        self.calls.append((rec.host, script))
        if rec.host in self.fail_hosts:
            return 255, "ssh connect timed out"
        if "nohup python3" in script:
            serial = rec.serial
            session = f"20261222_120000_{serial}"
            self.session_by_host[rec.host] = session
            before = f"20261221_235959_{serial}"
            return 0, f"MAAS_BEFORE={before}\nMAAS_PID=4321\nMAAS_SESSION={session}\n"
        if "kill -INT" in script:
            session = self.session_by_host.get(rec.host, "")
            return 0, f"MAAS_STOPPED=1\nMAAS_SESSION={session}\n"
        if "MAAS_NEWEST=" in script:
            return 0, f"MAAS_NEWEST={self.newest.get(rec.host, '')}\n"
        if "mv -f" in script:
            self.md5 = "fresh"
            return 0, "MAAS_MD5=fresh\n"
        if "md5sum" in script:
            return 0, f"MAAS_MD5={self.md5 or 'remote'}\n"
        if "test -f" in script:
            return 0, "MAAS_MD5=ok\n"
        return 0, ""


class FakeScp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail_robot: str | None = None

    def __call__(self, rec, remote_path: str, local_dir: str, timeout_s: float):
        self.calls.append((rec.robot, remote_path, local_dir))
        if rec.robot == self.fail_robot:
            return 1, "scp: connection lost"
        session = remote_path.rstrip("/").rsplit("/", 1)[-1]
        target = Path(local_dir) / session
        (target / "state").mkdir(parents=True, exist_ok=True)
        (target / "session.json").write_text(json.dumps({"serial": rec.serial, "duration_s": 30.0}), encoding="utf-8")
        return 0, ""


class FakeScpTo:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, rec, local_path: str, remote_path: str, timeout_s: float):
        self.calls.append((rec.robot, local_path, remote_path))
        return 0, ""


class FakeProcess:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.fail_convert_robot: str | None = None
        self.fail_upload_robot: str | None = None

    def __call__(self, cmd: list[str], timeout_s: float):
        self.commands.append(list(cmd))
        if "--out" in cmd:
            out = Path(cmd[cmd.index("--out") + 1])
            robot = cmd[cmd.index("--robot") + 1]
            if robot == self.fail_convert_robot:
                return 1, "", "ffmpeg failed: no frames"
            (out / "meta").mkdir(parents=True, exist_ok=True)
            manifest = {
                "n_frames": 90, "duration_s": 3.0, "videos": list(VIDEOS),
                "data_parquets": ["data/chunk-000/file-000.parquet"],
            }
            (out / "meta" / "recording_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            result = {"frames": 90, "episodes": 1, "duration_s": 3.0, "videos": list(VIDEOS),
                      "data_parquets": ["data/chunk-000/file-000.parquet"]}
            return 0, "convert log\nMAAS_RESULT " + json.dumps(result) + "\n", ""
        if "--uri" in cmd:
            uri = cmd[cmd.index("--uri") + 1]
            local_dir = Path(cmd[cmd.index("--local-dir") + 1])
            robot = local_dir.name
            if robot == self.fail_upload_robot:
                return 1, "", "S3 AccessDenied"
            result = {"files": 12, "bytes": 3456, "dataset_uri": uri,
                      "data_parquets": ["data/chunk-000/file-000.parquet"]}
            return 0, "upload log\nMAAS_RESULT " + json.dumps(result) + "\n", ""
        return 1, "", f"unexpected command {cmd}"


class FakeReporter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.statuses: list[int] = []
        self.lock = threading.Lock()

    def __call__(self, url: str, api_key: str, body: dict, timeout_s: float):
        with self.lock:
            self.calls.append((url, api_key, dict(body)))
            status = self.statuses.pop(0) if self.statuses else 202
        return status, '{"accepted": true}'


def make_manager(tmp_path: Path, *, enabled: bool = True, ssh: FakeSsh | None = None,
                 scp: FakeScp | None = None, scp_to: FakeScpTo | None = None,
                 process: FakeProcess | None = None, reporter: FakeReporter | None = None,
                 **cfg_kwargs):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "convert.py").write_text("# stub\n", encoding="utf-8")
    (tmp_path / "upload.py").write_text("# stub\n", encoding="utf-8")
    ssh = ssh or FakeSsh()
    scp = scp or FakeScp()
    scp_to = scp_to or FakeScpTo()
    process = process or FakeProcess()
    reporter = reporter or FakeReporter()
    cfg = RecorderConfig(
        enabled=enabled,
        local_root=str(tmp_path / "local"),
        python=sys.executable,
        converter=str(tmp_path / "convert.py"),
        uploader=str(tmp_path / "upload.py"),
        serials=dict(SERIALS),
        start_wait_s=0.5,
        stop_wait_s=0.5,
        report_retry_s=0.01,
        **cfg_kwargs,
    )
    mgr = RecorderManager(
        "https://gw.example.com", "maas_key_123", ROBOTS, cfg,
        log_fn=lambda *a: None, ssh_fn=ssh, scp_fn=scp, scp_to_fn=scp_to, process_fn=process, report_fn=reporter,
    )
    return mgr, ssh, scp, scp_to, process, reporter


def test_chunk_recordings_upload_separately_and_report_to_parent(tmp_path):
    class ReadySsh(FakeSsh):
        def __call__(self, rec, script, timeout_s):
            rc, output = super().__call__(rec, script, timeout_s)
            if "nohup python3" in script:
                assert "MAAS_READY" in script and "Ctrl+C to stop" in script
                output += "MAAS_READY=1\n"
            return rc, output

    mgr, ssh, scp, _, process, reporter = make_manager(tmp_path, ssh=ReadySsh())
    for idx, node in enumerate(("g203_gripper_4", "g203_open_fridge"), 1):
        chunk = "wlr_test_" + node
        root = RUN_ROOT.replace("wlr_test", chunk)
        params = dict(PARAMS, run_id=chunk, robots=["g203"], upload_root=root,
                      node_id=node, parent_run_id="wlr_test", title="Open the fridge door.")
        assert mgr.start(params)["ok"]
        assert mgr.finish({"run_id": chunk})["ok"]
        wait_until(lambda: len(reporter.calls) == idx)
        url, _, body = reporter.calls[-1]
        assert url.endswith("/wlr_test/recordings") and body["node_id"] == node
        assert body["dataset_uri"] == root + "robots/g203/"
        assert body["status"] == "succeeded"
        assert (Path(mgr.config.local_root) / chunk / "result_g203.json").is_file()
    assert len(scp.calls) == 2 and len(process.commands) == 4
    assert scp.calls[0][2] != scp.calls[1][2]


def test_chunk_upload_retry_does_not_reconvert_or_move(tmp_path):
    class RetryProcess(FakeProcess):
        def __call__(self, cmd, timeout_s):
            if "--uri" in cmd and len(self.commands) == 1:
                self.commands.append(cmd)
                return 1, "", "temporary upload error"
            return super().__call__(cmd, timeout_s)

    class ReadySsh(FakeSsh):
        def __call__(self, rec, script, timeout_s):
            rc, text = super().__call__(rec, script, timeout_s)
            return rc, text + "MAAS_READY=1\n"

    mgr, ssh, scp, _, process, reporter = make_manager(tmp_path, process=RetryProcess(), ssh=ReadySsh())
    params = dict(PARAMS, run_id="wlr_test_g203_open_fridge", parent_run_id="wlr_test",
                  node_id="g203_open_fridge", robots=["g203"],
                  upload_root=RUN_ROOT.replace("wlr_test", "wlr_test_g203_open_fridge"))
    assert mgr.start(params)["ok"]
    assert mgr.finish(params)["ok"]
    wait_until(lambda: reporter.calls)
    assert reporter.calls[0][-1]["status"] == "succeeded"
    assert len(scp.calls) == 1
    assert sum("--uri" in cmd for cmd in process.commands) == 2
    assert sum("--out" in cmd for cmd in process.commands) == 1


def test_start_and_finish_pipeline(tmp_path):
    mgr, ssh, scp, _scp_to, process, reporter = make_manager(tmp_path)

    started = mgr.start(dict(PARAMS))
    assert started["ok"] is True and started["status"] == "succeeded"
    assert started["data"]["results"]["g202"] == {
        "ok": True, "detail": "started", "session": "20261222_120000_G2EXAMPLE00202",
    }
    assert started["data"]["results"]["g203"]["session"] == "20261222_120000_G2EXAMPLE00203"
    start_calls = [(host, s) for host, s in ssh.calls if "nohup python3" in s]
    assert len(start_calls) == 2
    script = next(s for host, s in start_calls if host == "192.0.2.202")
    assert "nohup python3 /home/agi/record_robot_data_20261218_v2.py" in script
    assert "--out \"$OUT\"" in script and "--task-name full_flow" in script
    assert "SERIAL=G2EXAMPLE00202" in script and '--serial "$SERIAL"' in script and "--duration 600" in script
    assert "--allow-missing" in script and "--exclude" in script and "audio|camera/head_stereo_left" in script
    assert "source /home/agi/app/env.sh" in script
    assert "source /home/agi/app/gdk/scripts/ros_env.sh" in script
    assert "source /home/agi/app/share/aimdk_msgs/setup.bash" in script
    assert "maas_recorder_${SERIAL}.pid" in script

    finished = mgr.finish({"run_id": "wlr_test", "reason": "finished"})
    assert finished["ok"] is True and finished["status"] == "succeeded"
    per_robot = finished["data"]["robots"]
    assert per_robot["g202"]["ok"] is True and per_robot["g203"]["ok"] is True
    local = Path(per_robot["g202"]["local_session"])
    assert local.is_dir() and (local / "session.json").is_file()
    assert sorted(c[0] for c in scp.calls) == ["g202", "g203"] and len(scp.calls) == 2
    stop_scripts = [s for _host, s in ssh.calls if "kill -INT" in s]
    assert len(stop_scripts) == 2 and all("sleep 0.5" in s for s in stop_scripts)

    wait_until(lambda: len(reporter.calls) == 2)
    by_robot = {body["robot"]: (url, key, body) for url, key, body in reporter.calls}
    assert set(by_robot) == {"g202", "g203"}
    url, key, body = by_robot["g202"]
    assert url == "https://gw.example.com/v1/wet-lab-runs/wlr_test/recordings" and key == "maas_key_123"
    assert body["status"] == "succeeded"
    assert body["dataset_uri"] == f"{RUN_ROOT}robots/g202/"
    assert body["parquets"] == ["robots/g202/data/chunk-000/file-000.parquet"]
    assert body["frames"] == 90 and body["episodes"] == 1 and body["duration_s"] == 3.0
    assert body["files"] == 12 and body["bytes"] == 3456
    assert body["videos"] == VIDEOS
    assert body["session"] == "20261222_120000_G2EXAMPLE00202"
    assert body["error"] is None

    convert_cmds = [c for c in process.commands if "--out" in c]
    assert len(convert_cmds) == 2
    cmd = next(c for c in convert_cmds if c[c.index("--robot") + 1] == "g202")
    assert cmd[0] == sys.executable and cmd[1].endswith("convert.py")
    assert cmd[cmd.index("--session") + 1] == str(local)
    assert cmd[cmd.index("--serial") + 1] == "G2EXAMPLE00202"
    assert cmd[cmd.index("--run-id") + 1] == "wlr_test"
    assert cmd[cmd.index("--workflow") + 1] == "full_flow"
    assert cmd[cmd.index("--instruction") + 1] == "全域流程"
    upload_cmds = [c for c in process.commands if "--uri" in c]
    assert len(upload_cmds) == 2
    assert f"{RUN_ROOT}robots/g202/" in upload_cmds[0] + upload_cmds[1]

    result = json.loads((tmp_path / "local" / "wlr_test" / "result_g202.json").read_text(encoding="utf-8"))
    assert result["status"] == "succeeded" and result["dataset_uri"] == f"{RUN_ROOT}robots/g202/"


def test_partial_start_and_failed_copy_are_reported(tmp_path):
    ssh = FakeSsh()
    ssh.fail_hosts = {"192.0.2.203"}
    mgr, ssh, scp, _scp_to, _process, reporter = make_manager(tmp_path, ssh=ssh)
    started = mgr.start(dict(PARAMS))
    assert started["ok"] is True and started["status"] == "partial"
    assert started["data"]["results"]["g202"]["ok"] is True
    assert started["data"]["results"]["g203"]["ok"] is False
    assert "timed out" in started["data"]["results"]["g203"]["detail"]

    finished = mgr.finish({"run_id": "wlr_test", "reason": "finished"})
    assert finished["data"]["robots"]["g202"]["ok"] is True
    assert finished["data"]["robots"]["g203"]["ok"] is False
    wait_until(lambda: len(reporter.calls) == 1)
    time.sleep(0.15)
    # The robot whose recorder never started is not reported again; the backflow
    # exporter already knows it from the start result.
    assert [b["robot"] for _u, _k, b in reporter.calls] == ["g202"]


def test_copy_failure_reports_failed_recording(tmp_path):
    scp = FakeScp()
    scp.fail_robot = "g203"
    mgr, _ssh, scp, _scp_to, _process, reporter = make_manager(tmp_path, scp=scp)
    assert mgr.start(dict(PARAMS))["status"] == "succeeded"
    finished = mgr.finish({"run_id": "wlr_test", "reason": "finished"})
    assert finished["data"]["robots"]["g202"]["ok"] is True
    assert finished["data"]["robots"]["g203"]["ok"] is False
    wait_until(lambda: len(reporter.calls) == 2)
    by_robot = {body["robot"]: body for _u, _k, body in reporter.calls}
    assert by_robot["g202"]["status"] == "succeeded"
    assert by_robot["g203"]["status"] == "failed" and "scp of session failed" in by_robot["g203"]["error"]
    assert by_robot["g203"]["session"] == "20261222_120000_G2EXAMPLE00203"
    assert by_robot["g203"]["dataset_uri"] is None


def test_conversion_and_upload_failures_are_reported(tmp_path):
    process = FakeProcess()
    process.fail_convert_robot = "g202"
    process.fail_upload_robot = "g203"
    mgr, _ssh, _scp, _scp_to, process, reporter = make_manager(tmp_path, process=process)
    assert mgr.start(dict(PARAMS))["status"] == "succeeded"
    mgr.finish({"run_id": "wlr_test", "reason": "failed"})
    wait_until(lambda: len(reporter.calls) == 2)
    by_robot = {body["robot"]: body for _u, _k, body in reporter.calls}
    assert by_robot["g202"]["status"] == "failed" and "LeRobot conversion failed" in by_robot["g202"]["error"]
    assert by_robot["g203"]["status"] == "failed" and "S3 upload failed" in by_robot["g203"]["error"]


def test_all_robots_failing_to_start(tmp_path):
    ssh = FakeSsh()
    ssh.fail_hosts = {"192.0.2.202", "192.0.2.203"}
    mgr, _ssh, _scp, _scp_to, _process, reporter = make_manager(tmp_path, ssh=ssh)
    started = mgr.start(dict(PARAMS))
    assert started["ok"] is False and started["status"] == "failed"
    assert all(not r["ok"] for r in started["data"]["results"].values())
    finished = mgr.finish({"run_id": "wlr_test", "reason": "failed"})
    assert finished["ok"] is False and finished["status"] == "failed"
    time.sleep(0.15)
    assert reporter.calls == []


def test_disabled_recorder_does_nothing(tmp_path):
    mgr, ssh, scp, _scp_to, process, reporter = make_manager(tmp_path, enabled=False)
    started = mgr.start(dict(PARAMS))
    assert started["ok"] is False and started["status"] == "disabled"
    assert all("disabled" in r["detail"] for r in started["data"]["results"].values())
    finished = mgr.finish({"run_id": "wlr_test", "reason": "finished"})
    assert finished["ok"] is True
    assert ssh.calls == [] and scp.calls == [] and process.commands == [] and reporter.calls == []


def test_finish_without_active_recording(tmp_path):
    mgr, _ssh, _scp, _scp_to, _process, reporter = make_manager(tmp_path)
    finished = mgr.finish({"run_id": "wlr_unknown", "reason": "finished"})
    assert finished["ok"] is True and "no active recording" in finished["detail"]
    assert reporter.calls == []


def test_local_script_is_pushed_when_remote_differs(tmp_path):
    script = tmp_path / "record_robot_data.py"
    script.write_text("print('recorder')\n", encoding="utf-8")
    ssh = FakeSsh()
    scp_to = FakeScpTo()
    mgr, ssh, _scp, scp_to, _process, _reporter = make_manager(
        tmp_path, ssh=ssh, scp_to=scp_to, local_script=str(script),
    )
    mgr.config.serials = {"g202": "G2EXAMPLE00202"}
    started = mgr.start({**PARAMS, "robots": ["g202"]})
    assert started["status"] == "succeeded"
    assert len(scp_to.calls) == 1
    _robot, local_path, remote_tmp = scp_to.calls[0]
    assert local_path == str(script) and remote_tmp.endswith(".maas_tmp")
    assert any("mv -f" in s for _h, s in ssh.calls)


def test_recorder_retries_report_and_tolerates_rejections(tmp_path):
    reporter = FakeReporter()
    reporter.statuses = [500, 202]
    mgr, _ssh, _scp, _scp_to, _process, reporter = make_manager(tmp_path / "a", reporter=reporter)
    mgr.start(dict(PARAMS))
    mgr.finish({"run_id": "wlr_test", "reason": "finished"})
    wait_until(lambda: len(reporter.calls) == 2)
    urls = [u for u, _k, _b in reporter.calls]
    assert len(set(urls)) == 1

    reporter2 = FakeReporter()
    reporter2.statuses = [404]
    mgr2, _ssh, _scp, _scp_to, _process, reporter2 = make_manager(tmp_path / "b", reporter=reporter2)
    mgr2.start(dict(PARAMS))
    mgr2.finish({"run_id": "wlr_test", "reason": "finished"})
    wait_until(lambda: len(reporter2.calls) == 2)
    time.sleep(0.1)
    assert len(reporter2.calls) == 2  # 404 is not retried


def test_parse_result_and_config_from_env(monkeypatch):
    assert parse_result("a\nMAAS_RESULT {\"frames\": 3}\nb\n") == {"frames": 3}
    assert parse_result("MAAS_RESULT not-json\n") == {}
    assert parse_result("") == {}

    monkeypatch.setenv("MAAS_WETLAB_RECORDER_ENABLED", "1")
    monkeypatch.setenv("MAAS_WETLAB_ROBOT_SERIALS", "g202=G2EXAMPLE00202, g203=G2EXAMPLE00203")
    monkeypatch.setenv("MAAS_WETLAB_RECORDER_SSH_PASSWORD", "pw")
    monkeypatch.setenv("MAAS_WETLAB_RECORDER_MAX_DURATION_S", "900")
    monkeypatch.setenv("MAAS_WETLAB_RECORDER_CONVERTER", "/opt/convert.py")
    monkeypatch.setenv("MAAS_WETLAB_RECORDER_UPLOADER", "/opt/upload.py")
    monkeypatch.setenv("MAAS_WETLAB_RECORDER_LOCAL_ROOT", "/var/tmp/runs")
    cfg = RecorderConfig.from_env({"g202": {"serial": "IGNORED"}})
    assert cfg.enabled is True
    assert cfg.serials == {"g202": "G2EXAMPLE00202", "g203": "G2EXAMPLE00203"}
    assert cfg.ssh_password == "pw" and cfg.max_duration_s == 900
    assert cfg.converter == "/opt/convert.py" and cfg.uploader == "/opt/upload.py"
    assert cfg.local_root == "/var/tmp/runs"
    for name in ("MAAS_WETLAB_RECORDER_ENABLED", "MAAS_WETLAB_ROBOT_SERIALS", "MAAS_WETLAB_RECORDER_SSH_PASSWORD",
                 "MAAS_WETLAB_RECORDER_MAX_DURATION_S", "MAAS_WETLAB_RECORDER_CONVERTER",
                 "MAAS_WETLAB_RECORDER_UPLOADER", "MAAS_WETLAB_RECORDER_LOCAL_ROOT"):
        monkeypatch.delenv(name)
    monkeypatch.delenv("MAAS_WETLAB_RECORDER_ENABLED", raising=False)
    cfg = RecorderConfig.from_env({"g202": {"serial": "G2EXAMPLE00202"}})
    assert cfg.enabled is False and cfg.serials == {"g202": "G2EXAMPLE00202"}
    assert cfg.max_duration_s == 3600 and cfg.ssh_user == "agi"


def test_edge_runner_routes_recorder_ops(monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith("MAAS_WETLAB_RECORDER_"):
            monkeypatch.delenv(name, raising=False)
    endpoint = normalize_endpoint({"ip": "192.0.2.202", "serial": "G2EXAMPLE00202"})
    assert endpoint["serial"] == "G2EXAMPLE00202"
    runner = EdgeRunner("http://127.0.0.1:9", "maas_test", "proteinlab-1",
                        {"g202": {"ip": "127.0.0.1", "serial": "G2EXAMPLE00202"}}, log_fn=lambda *a: None)
    assert runner.robots["g202"]["serial"] == "G2EXAMPLE00202"
    start = runner.handle_command({"op": "recorder.start", "params": dict(PARAMS)}, threading.Event())
    assert start["ok"] is False and start["status"] == "disabled"
    finish = runner.handle_command({"op": "recorder.finish", "params": {"run_id": "wlr_test"}}, threading.Event())
    assert finish["ok"] is True

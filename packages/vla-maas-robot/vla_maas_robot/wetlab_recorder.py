# SPDX-License-Identifier: MIT
"""Full robot trajectory recording for wet-lab runs, driven from the edge runner.

The edge runner runs on a host inside the robot LAN (for example proteinlab at
192.0.2.205). When the wet-lab service starts a run on an edge runner that
supports recording, it sends ``recorder.start`` before the first robot command:
this module logs into every robot over SSH and launches the existing read-only
``record_robot_data.py`` recorder in the background (GDK state + three colour
cameras + ROS bag). When the run reaches a terminal state the service sends
``recorder.finish``: the recorders get SIGINT, their session directories are
copied to the edge host with ``scp``, and a background thread converts each
session into a LeRobot v3 dataset, uploads it under the run's backflow session
directory on S3, and reports the result to
``POST /v1/wet-lab-runs/{run_id}/recordings``.

With chunk recording each command uses a separate recording ID and includes
a parent run and node ID. Once capture stops, copy, conversion and upload run
in background workers. Reports target the parent with the node ID attached.

Everything is configured through ``MAAS_WETLAB_RECORDER_*`` environment
variables (see ``RecorderConfig.from_env``); the module is disabled unless
``MAAS_WETLAB_RECORDER_ENABLED=1``. Recording failures are reported as failed
results and never raise into the workflow itself.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("maas-edge-runner.recorder")

RESULT_PREFIX = "MAAS_RESULT "
DEFAULT_REMOTE_SCRIPT = "/home/agi/record_robot_data_20261218_v2.py"
ROBOT_ENV_LINES = (
    "[ -f /home/agi/app/env.sh ] && source /home/agi/app/env.sh >/dev/null 2>&1",
    "[ -f /home/agi/app/gdk/scripts/ros_env.sh ] && source /home/agi/app/gdk/scripts/ros_env.sh >/dev/null 2>&1",
    "[ -f /home/agi/app/share/aimdk_msgs/setup.bash ] && source /home/agi/app/share/aimdk_msgs/setup.bash >/dev/null 2>&1",
)


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "off", "no", "")


def _env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    try:
        return float(value) if value is not None and value.strip() else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    try:
        return int(value) if value is not None and value.strip() else default
    except ValueError:
        return default


def _parse_assignments(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" in item:
            key, value = item.split("=", 1)
            if key.strip() and value.strip():
                out[key.strip()] = value.strip()
        elif ":" in item:
            key, value = item.split(":", 1)
            if key.strip() and value.strip():
                out[key.strip()] = value.strip()
    return out


@dataclass
class RecorderConfig:
    enabled: bool = False
    ssh_user: str = "agi"
    ssh_password: str = ""
    ssh_port: int = 22
    ssh_connect_timeout_s: float = 8.0
    remote_script: str = "/home/agi/record_robot_data_20261218_v2.py"
    # When set, the local recorder script is compared with the robot copy and
    # pushed atomically if missing or different.
    local_script: str = ""
    remote_out: str = "/data/recordings"
    local_root: str = ""
    # Interpreter used for the LeRobot v3 conversion and S3 upload scripts
    # (needs pyarrow/numpy/boto3; ffmpeg is also required on PATH).
    python: str = sys.executable
    converter: str = ""
    uploader: str = ""
    max_duration_s: int = 3600
    excludes: str = "audio|camera/head_stereo_left"
    serials: dict[str, str] = field(default_factory=dict)
    start_wait_s: float = 30.0
    stop_wait_s: float = 45.0
    copy_timeout_s: float = 900.0
    convert_timeout_s: float = 900.0
    upload_timeout_s: float = 1800.0
    report_retries: int = 3
    report_retry_s: float = 2.0
    resident: bool = False
    archive_transfer: bool = False
    cleanup_verified: bool = False

    def __post_init__(self) -> None:
        if not self.local_root:
            self.local_root = str(Path.home() / "recordings" / "wetlab_runs")
        if self.local_script and not self.remote_script:
            self.remote_script = "/home/agi/maas_record_robot_data.py"

    @classmethod
    def from_env(cls, robots: dict[str, dict[str, Any]] | None = None) -> "RecorderConfig":
        serials = _parse_assignments(os.environ.get("MAAS_WETLAB_ROBOT_SERIALS", ""))
        for robot_id, endpoint in (robots or {}).items():
            serial = str((endpoint or {}).get("serial") or "").strip()
            if serial and robot_id not in serials:
                serials[robot_id] = serial
        return cls(
            resident=_env_bool("MAAS_WETLAB_RECORDER_RESIDENT", False),
            archive_transfer=_env_bool("MAAS_WETLAB_RECORDER_ARCHIVE", False),
            cleanup_verified=_env_bool("MAAS_WETLAB_RECORDER_CLEANUP_VERIFIED", False),
            enabled=_env_bool("MAAS_WETLAB_RECORDER_ENABLED", False),
            ssh_user=os.environ.get("MAAS_WETLAB_RECORDER_SSH_USER") or "agi",
            ssh_password=os.environ.get("MAAS_WETLAB_RECORDER_SSH_PASSWORD") or "",
            ssh_port=_env_int("MAAS_WETLAB_RECORDER_SSH_PORT", 22),
            ssh_connect_timeout_s=_env_float("MAAS_WETLAB_RECORDER_CONNECT_TIMEOUT_S", 8.0),
            remote_script=os.environ.get("MAAS_WETLAB_RECORDER_REMOTE_SCRIPT") or DEFAULT_REMOTE_SCRIPT,
            local_script=os.environ.get("MAAS_WETLAB_RECORDER_LOCAL_SCRIPT") or "",
            remote_out=os.environ.get("MAAS_WETLAB_RECORDER_REMOTE_OUT") or "/data/recordings",
            local_root=os.environ.get("MAAS_WETLAB_RECORDER_LOCAL_ROOT") or "",
            python=os.environ.get("MAAS_WETLAB_RECORDER_PYTHON") or sys.executable,
            converter=os.environ.get("MAAS_WETLAB_RECORDER_CONVERTER") or "",
            uploader=os.environ.get("MAAS_WETLAB_RECORDER_UPLOADER") or "",
            max_duration_s=_env_int("MAAS_WETLAB_RECORDER_MAX_DURATION_S", 3600),
            excludes=os.environ.get("MAAS_WETLAB_RECORDER_EXCLUDE", "audio|camera/head_stereo_left"),
            serials=serials,
            start_wait_s=_env_float("MAAS_WETLAB_RECORDER_START_WAIT_S", 30.0),
            stop_wait_s=_env_float("MAAS_WETLAB_RECORDER_STOP_WAIT_S", 45.0),
            copy_timeout_s=_env_float("MAAS_WETLAB_RECORDER_COPY_TIMEOUT_S", 900.0),
            convert_timeout_s=_env_float("MAAS_WETLAB_RECORDER_CONVERT_TIMEOUT_S", 900.0),
            upload_timeout_s=_env_float("MAAS_WETLAB_RECORDER_UPLOAD_TIMEOUT_S", 1800.0),
            report_retries=_env_int("MAAS_WETLAB_RECORDER_REPORT_RETRIES", 3),
            report_retry_s=_env_float("MAAS_WETLAB_RECORDER_REPORT_RETRY_S", 2.0),
        )


# -- SSH / SCP helpers (password or key auth through pexpect) -------------------


def _ssh_base_args(user: str, host: str, port: int, connect_timeout_s: float) -> list[str]:
    return [
        "-T",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", f"ConnectTimeout={int(max(1, connect_timeout_s))}",
        "-o", "LogLevel=ERROR",
        "-p", str(port),
        f"{user}@{host}",
    ]


def _finish_expect(child: Any, timeout_s: float) -> tuple[int, str]:
    """Read remaining output until EOF/timeout and close the child."""
    import pexpect

    try:
        child.expect([pexpect.EOF, pexpect.TIMEOUT], timeout=timeout_s)
        out = child.before or ""
        child.close()
        if child.exitstatus is not None:
            return child.exitstatus, out
        if child.signalstatus is not None:
            return 128 + child.signalstatus, out
        return 255, out
    except Exception as exc:  # noqa: BLE001
        try:
            child.close(force=True)
        except Exception:  # noqa: BLE001
            pass
        return 255, f"ssh/ scp failed: {exc}"


def ssh_run(
    host: str, user: str, password: str, port: int, script: str, timeout_s: float,
    connect_timeout_s: float = 8.0, log_fn: Any = None,
) -> tuple[int, str]:
    """Run a bash script on ``host`` via ``ssh host bash -s``; return (exit code, output)."""
    import pexpect

    # The shell signals readiness after authentication, for keys and passwords.
    # Do not write a command into an interactive password prompt.
    ready = f"__MAAS_READY_{uuid.uuid4().hex}__"
    cmd = ["ssh", *_ssh_base_args(user, host, port, connect_timeout_s),
           f"echo {ready}; exec bash -s"]
    child = pexpect.spawn(cmd[0], cmd[1:], encoding="utf-8", codec_errors="replace", timeout=timeout_s, dimensions=(40, 200))
    out_parts: list[str] = []
    try:
        try:
            child.setecho(False)
        except Exception:  # noqa: BLE001
            pass
        auth = [ready, r"(?i)password:", r"(?i)permission denied",
                r"(?i)host key verification failed", pexpect.TIMEOUT, pexpect.EOF]
        auth_timeout = min(connect_timeout_s + 2.0, timeout_s)
        index = child.expect(auth, timeout=auth_timeout)
        if index == 1:
            if not password:
                return 255, "ssh asked for a password but MAAS_WETLAB_RECORDER_SSH_PASSWORD is empty"
            child.sendline(password)
            index = child.expect(auth, timeout=auth_timeout)
        if index != 0:
            return 255, {3: "ssh host key verification failed", 4: "ssh connect timed out",
                         5: "ssh disconnected before ready"}.get(index, "ssh authentication failed")
        marker = f"__MAAS_DONE_{uuid.uuid4().hex[:10]}__"
        payload = script.rstrip("\n") + f"\n__maas_rc=$?; echo \"{marker}=${{__maas_rc}}\"\n"
        child.send(payload)
        pattern = rf"{re.escape(marker)}=(-?\d+)"
        deadline = time.monotonic() + timeout_s
        buffer = ""
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                idx = child.expect([pattern, pexpect.EOF, pexpect.TIMEOUT], timeout=remaining)
            except Exception as exc:  # noqa: BLE001
                buffer += f"\n[ssh error: {exc}]"
                break
            buffer += child.before or ""
            if idx == 0:
                return int(child.match.group(1)), buffer
            if idx == 2:
                buffer += "\n[ssh timed out]"
                break
            # EOF before marker (e.g. remote shell died)
            break
        try:
            child.close()
        except Exception:  # noqa: BLE001
            pass
        if child.exitstatus is not None and child.exitstatus != 0:
            return child.exitstatus, buffer
        # No marker seen: report the last line's exit status when the shell exited normally.
        tail = (buffer.strip().splitlines() or ["ssh script ended without a result marker"])[-1]
        return 1, buffer + "\n" + tail
    finally:
        try:
            if child.isalive():
                child.close(force=True)
        except Exception:  # noqa: BLE001
            pass


def _scp_with_password(cmd: list[str], password: str, timeout_s: float) -> tuple[int, str]:
    import pexpect

    child = pexpect.spawn(cmd[0], cmd[1:], encoding="utf-8", codec_errors="replace", timeout=timeout_s, dimensions=(40, 200))
    out = ""
    try:
        try:
            child.setecho(False)
        except Exception:  # noqa: BLE001
            pass
        index = child.expect(
            [r"(?i)password:", r"(?i)permission denied", r"(?i)host key verification failed", pexpect.EOF, pexpect.TIMEOUT],
            timeout=min(timeout_s, 15.0),
        )
        if index == 0:
            if not password:
                return 255, "scp asked for a password but MAAS_WETLAB_RECORDER_SSH_PASSWORD is empty"
            child.sendline(password)
            child.expect([pexpect.EOF, pexpect.TIMEOUT], timeout=min(timeout_s, 15.0))
            out = child.before or ""
        elif index == 1:
            return 255, "scp authentication failed"
        elif index == 2:
            return 255, "scp host key verification failed"
        elif index == 3:
            out = child.before or ""
            child.close()
            return child.exitstatus or 0, out
        else:
            return 255, "scp connect timed out: " + (child.before or "")[-300:]
        if child.isalive():
            return _finish_expect(child, timeout_s)
        child.close()
        return child.exitstatus or 0, out
    finally:
        try:
            if child.isalive():
                child.close(force=True)
        except Exception:  # noqa: BLE001
            pass


def ssh_scp_to_local(
    host: str, user: str, password: str, port: int, remote_path: str, local_dir: str,
    timeout_s: float, connect_timeout_s: float = 8.0,
) -> tuple[int, str]:
    cmd = [
        "scp", "-q", "-r",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", f"ConnectTimeout={int(max(1, connect_timeout_s))}",
        "-o", "LogLevel=ERROR",
        "-P", str(port),
        f"{user}@{host}:{remote_path}", str(local_dir),
    ]
    return _scp_with_password(cmd, password, timeout_s)


def ssh_scp_to_remote(
    host: str, user: str, password: str, port: int, local_path: str, remote_path: str,
    timeout_s: float, connect_timeout_s: float = 8.0,
) -> tuple[int, str]:
    cmd = [
        "scp", "-q",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", f"ConnectTimeout={int(max(1, connect_timeout_s))}",
        "-o", "LogLevel=ERROR",
        "-P", str(port),
        str(local_path), f"{user}@{host}:{remote_path}",
    ]
    return _scp_with_password(cmd, password, timeout_s)


# -- default subprocess / HTTP helpers ------------------------------------------


def default_process(cmd: list[str], timeout_s: float) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)

    return proc.returncode, proc.stdout or "", proc.stderr or ""


def parse_result(output: str) -> dict[str, Any]:
    """Return the JSON payload of the last ``MAAS_RESULT {...}`` line, or an empty dict."""
    for line in reversed((output or "").splitlines()):
        line = line.strip()
        if line.startswith(RESULT_PREFIX):
            try:
                data = json.loads(line[len(RESULT_PREFIX):])
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}
    return {}


def http_post_json(url: str, api_key: str, body: dict[str, Any], timeout_s: float = 15.0) -> tuple[int, str]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Api-Key {api_key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace") if exc.fp else ""


# -- recording state ------------------------------------------------------------


@dataclass
class RobotRecording:
    robot: str
    host: str
    user: str
    password: str
    port: int
    serial: str
    session: str | None = None
    before_session: str | None = None
    ticket: str = ""
    early_rows: dict[str,str] | None = None
    early_done: bool = False
    early_worker: Any = None
    capture_id: str = ""
    stopped_cleanly: bool = False
    pid: str | None = None
    status: str = "pending"  # pending | running | failed | copied
    error: str | None = None
    local_session: str | None = None


@dataclass
class RunRecording:
    run_id: str
    workflow: str
    title: str
    upload_root: str | None
    max_duration_s: int
    robots: dict[str, RobotRecording]
    parent_run_id: str | None = None
    node_id: str | None = None
    telemetry: bool = False
    started_at: float = field(default_factory=time.time)
    lock: threading.RLock = field(default_factory=threading.RLock)
    start_done: threading.Event = field(default_factory=threading.Event)
    finish_requested: bool = False
    finish_reason: str | None = None
    stop_started: bool = False
    finalize_started: bool = False


class RecorderManager:
    """Starts/stops robot-side recorders for wet-lab runs and publishes their datasets."""

    def __init__(
        self,
        gateway_url: str,
        api_key: str,
        robots: dict[str, dict[str, Any]],
        config: RecorderConfig | None = None,
        *,
        log_fn: Any = None,
        ssh_fn: Any = None,
        scp_fn: Any = None,
        scp_to_fn: Any = None,
        process_fn: Any = None,
        report_fn: Any = None,
    ):
        self.gateway_url = gateway_url.rstrip("/")
        self.api_key = api_key
        self.robots = {str(k): dict(v) for k, v in robots.items()}
        self.config = config or RecorderConfig.from_env(self.robots)
        self.log = log_fn or log.info
        self._ssh = ssh_fn or self._default_ssh
        self._scp = scp_fn or self._default_scp
        self._scp_to = scp_to_fn or self._default_scp_to
        self._process = process_fn or default_process
        self._report = report_fn or http_post_json
        self._lock = threading.Lock()
        self._runs: dict[str, RunRecording] = {}
        self._finalize_slots = threading.BoundedSemaphore(2)

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    # -- injected helpers -----------------------------------------------------

    def lookup_task_uuid(self, robot: str, execution_id: str) -> str | None:
        """Resolve a UUID-only MQTT terminal packet against the G2 registration.

        No message or request fields enter the remote command. The service
        creates a fresh execution UUID per dispatch. Never use the newest
        registration as a substitute for an exact match.
        """
        if not self.enabled or not re.fullmatch(r"[0-9a-f-]{36}", execution_id):
            return None
        rec = self._robot_recording(robot)
        script = (
            "tail -c 4194304 /data/logs/latest/task_flow_service_main.INFO "
            "| grep -aF '[task_flow_service]register running app_execution_id=' | tail -n 64\n"
        )
        rc, text = self._ssh(rec, script, 5.0)
        if rc:
            return None
        registrations = re.findall(
            r"(?m)^I\d{4} [0-9:.]+\s+\d+ task_flow_service\.cpp:\d+\] "
            r"\[task_flow_service\]register running app_execution_id=([0-9a-f-]{36}) "
            r"task_uuid=([0-9a-f-]{36})[ \t]*\r?$", text,
        )
        matches = {task for app, task in registrations if app == execution_id}
        if len(matches) != 1:
            return None
        task = matches.pop()
        if any(t == task and app != execution_id for app, t in registrations):
            return None
        return task

    def _default_ssh(self, rec: RobotRecording, script: str, timeout_s: float) -> tuple[int, str]:
        return ssh_run(rec.host, rec.user, rec.password, rec.port, script, timeout_s,
                       self.config.ssh_connect_timeout_s, self.log)

    def _default_scp(self, rec: RobotRecording, remote_path: str, local_dir: str, timeout_s: float) -> tuple[int, str]:
        if self.config.archive_transfer:
            from .wetlab_archive import copy_archive
            ssh = ["ssh", *_ssh_base_args(rec.user, rec.host, rec.port, self.config.ssh_connect_timeout_s)]
            started = time.monotonic()
            rc, output = copy_archive(ssh, rec.password, remote_path, local_dir, timeout_s, _scp_with_password)
            if rc == 0:
                self.log("archive %s/%s transfer_s=%.3f compressed_bytes=%s", rec.robot, rec.session,
                         time.monotonic() - started, output)
            return rc, output
        return ssh_scp_to_local(rec.host, rec.user, rec.password, rec.port, remote_path, local_dir,
                                timeout_s, self.config.ssh_connect_timeout_s)

    def _default_scp_to(self, rec: RobotRecording, local_path: str, remote_path: str, timeout_s: float) -> tuple[int, str]:
        return ssh_scp_to_remote(rec.host, rec.user, rec.password, rec.port, local_path, remote_path,
                                 timeout_s, self.config.ssh_connect_timeout_s)

    # -- robot helpers --------------------------------------------------------

    def _robot_recording(self, robot: str, serial_override: str | None = None) -> RobotRecording:
        endpoint = self.robots.get(robot) or {}
        host = str(endpoint.get("ip") or "").strip()
        if not host:
            raise ValueError(f"robot {robot!r} has no ip configured on this runner")
        serial = (
            str(endpoint.get("serial") or "").strip()
            or self.config.serials.get(robot, "")
            or serial_override
            or robot
        )
        return RobotRecording(
            robot=robot,
            host=host,
            user=str(endpoint.get("ssh_user") or self.config.ssh_user),
            password=str(endpoint.get("ssh_password") or self.config.ssh_password),
            port=int(endpoint.get("ssh_port") or self.config.ssh_port),
            serial=serial,
        )

    def _remote_paths(self, rec: RobotRecording) -> tuple[str, str]:
        out = self.config.remote_out.rstrip("/")
        log_name = f"{out}/maas_recorder_{rec.serial}.log"
        return out, log_name

    def _ensure_remote_script(self, rec: RobotRecording) -> None:
        """Push the local recorder script to the robot if it differs from the remote copy."""
        local = self.config.local_script
        if not local:
            return
        local_path = Path(local)
        if not local_path.is_file():
            raise RuntimeError(f"local recorder script not found: {local_path}")
        import hashlib

        local_md5 = hashlib.md5(local_path.read_bytes()).hexdigest()
        remote = self.config.remote_script
        script = (
            f'src={shlex.quote(remote)}\n'
            'if [ -f "$src" ]; then md5sum "$src" | awk \'{print "MAAS_MD5="$1}\'; '
            'else echo "MAAS_MD5="; fi\n'
        )
        rc, out = self._ssh(rec, script, 20.0)
        if rc != 0:
            raise RuntimeError(f"ssh md5 check failed: {out.strip()[-300:]}")
        remote_md5 = ""
        for line in out.splitlines():
            if line.strip().startswith("MAAS_MD5="):
                remote_md5 = line.strip().split("=", 1)[1].strip()
        if remote_md5 == local_md5:
            return
        tmp = f"{remote}.maas_tmp"
        rc, out = self._scp_to(rec, str(local_path), tmp, 60.0)
        if rc != 0:
            raise RuntimeError(f"scp of recorder script failed: {out.strip()[-300:]}")
        script = (
            f'src={shlex.quote(remote)}\n'
            f'mv -f {shlex.quote(tmp)} "$src" || echo "MAAS_MOVE_FAILED=1"\n'
            'chmod 755 "$src" 2>/dev/null || true\n'
            'md5sum "$src" | awk \'{print "MAAS_MD5="$1}\'\n'
        )
        rc, out = self._ssh(rec, script, 20.0)
        if rc != 0:
            raise RuntimeError(f"installing recorder script failed: {out.strip()[-300:]}")

    def _start_script(self, rec: RobotRecording, run: RunRecording) -> str:
        out, log_name = self._remote_paths(rec)
        task = shlex.quote(run.workflow or "wetlab")
        serial = shlex.quote(rec.serial)
        script_path = shlex.quote(self.config.remote_script)
        excludes = shlex.quote(self.config.excludes) if self.config.excludes else ""
        duration = int(run.max_duration_s or self.config.max_duration_s)
        lines = [
            f"OUT={shlex.quote(out)}",
            f"SERIAL={serial}",
            f'LOG={shlex.quote(log_name)}',
            'mkdir -p "$OUT"',
            'cd /home/agi 2>/dev/null || true',
            'BEFORE=$(ls -1 "$OUT" 2>/dev/null | grep "_${SERIAL}$" | sort | tail -n 1)',
            'echo "MAAS_BEFORE=$BEFORE"',
            *ROBOT_ENV_LINES,
            'export PYTHONUNBUFFERED=1',
            f'export MAAS_CAPTURE_ID={shlex.quote(rec.capture_id)}',
            f'nohup python3 {script_path} --out "$OUT" --task-name {task} --serial "$SERIAL" '
            f'--duration {duration} --allow-missing'
            + (f" --exclude {excludes}" if excludes else "")
            + ' > "$LOG" 2>&1 < /dev/null &',
            "PID=$!",
            'echo "MAAS_PID=$PID"',
            'echo "$PID" > "$OUT/maas_recorder_${SERIAL}.pid"',
            'SESSION=""',
            'i=0',
            f'while [ $i -lt {max(1, int(self.config.start_wait_s * 2))} ]; do',
            '  NEWEST=$(ls -1 "$OUT" 2>/dev/null | grep "_${SERIAL}$" | sort | tail -n 1)',
            '  if [ -n "$NEWEST" ] && [ "$NEWEST" != "$BEFORE" ]; then SESSION="$NEWEST"; break; fi',
            '  if ! kill -0 "$PID" 2>/dev/null; then break; fi',
            '  sleep 0.5; i=$((i+1))',
            'done',
            'echo "MAAS_SESSION=$SESSION"',
            # The directory appears before GDK and the bag start. A short jaw
            # action can finish during setup, so wait for the recorder's live log.
            *([
                'while [ -n "$SESSION" ] && kill -0 "$PID" 2>/dev/null; do',
                '  V="$OUT/$SESSION/videos"',
                '  if grep -q "Ctrl+C to stop" "$LOG" && [ -d "$OUT/$SESSION/raw" ] &&',
                '     [ -f "$V/gdk_head_color.mp4" ] && [ -f "$V/gdk_hand_left_color.mp4" ] &&',
                '     [ -f "$V/gdk_hand_right_color.mp4" ]; then echo MAAS_READY=1; break; fi',
                f'  if [ $i -ge {max(1, int(self.config.start_wait_s * 2))} ]; then break; fi',
                '  sleep 0.5; i=$((i+1))',
                'done',
            ] if run.node_id else []),
            'if [ -z "$SESSION" ]; then echo "--- recorder log tail ---"; tail -n 20 "$LOG" 2>/dev/null; fi',
            "true",
        ]
        return "\n".join(lines) + "\n"

    def _stop_script(self, rec: RobotRecording, session: str | None) -> str:
        out, _log_name = self._remote_paths(rec)
        serial = shlex.quote(rec.serial)
        pid = shlex.quote(rec.pid or "")
        session_q = shlex.quote(session or "")
        lines = [
            f"OUT={shlex.quote(out)}",
            f"SERIAL={serial}",
            f"PID={pid}",
            f'SESSION={session_q}',
            'if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then',
            '  kill -INT "$PID" 2>/dev/null || true',
            '  i=0',
            f'  while kill -0 "$PID" 2>/dev/null && [ $i -lt {max(1, int(self.config.stop_wait_s * 2))} ]; do sleep 0.5; i=$((i+1)); done',
            '  if ! kill -0 "$PID" 2>/dev/null; then echo MAAS_CLOSED=1; fi',
            '  if kill -0 "$PID" 2>/dev/null; then kill -TERM "$PID" 2>/dev/null || true; sleep 2; fi',
            '  if kill -0 "$PID" 2>/dev/null; then kill -KILL "$PID" 2>/dev/null || true; fi',
            '  echo "MAAS_STOPPED=1"',
            'else',
            '  echo "MAAS_STOPPED=0"',
            'fi',
            'if [ -n "$SESSION" ] && [ -d "$OUT/$SESSION" ]; then echo "MAAS_SESSION=$SESSION"; else echo "MAAS_SESSION="; fi',
            "true",
        ]
        return "\n".join(lines) + "\n"

    def _newest_session_script(self, rec: RobotRecording) -> str:
        out, _ = self._remote_paths(rec)
        serial = shlex.quote(rec.serial)
        return (
            f'OUT={shlex.quote(out)}\nSERIAL={serial}\n'
            'ls -1 "$OUT" 2>/dev/null | grep "_${SERIAL}$" | sort | tail -n 1 | sed "s/^/MAAS_NEWEST=/"\n'
        )

    @staticmethod
    def _markers(output: str) -> dict[str, str]:
        values: dict[str, str] = {}
        for line in (output or "").splitlines():
            line = line.strip()
            for key in ("MAAS_CLOSED", "MAAS_BEFORE", "MAAS_PID", "MAAS_SESSION", "MAAS_STOPPED", "MAAS_NEWEST", "MAAS_MD5", "MAAS_READY"):
                prefix = f"{key}="
                if line.startswith(prefix):
                    values[key] = line[len(prefix):].strip()
        return values

    # -- recorder.start -------------------------------------------------------

    def start(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = str(params.get("run_id") or "").strip()
        robots = [str(r) for r in params.get("robots") or []]
        if not run_id or not robots:
            return {"ok": False, "status": "failed", "error": "run_id and robots are required"}
        upload_root = params.get("upload_root")
        parent = params.get("parent_run_id")
        node_id = params.get("node_id")
        if parent is not None or node_id is not None:
            if (not isinstance(parent, str) or not isinstance(node_id, str)
                    or not re.fullmatch(r"wlr_[a-zA-Z0-9_]+", parent)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]+", node_id)
                    or run_id != f"{parent}_{node_id}" or len(robots) != 1):
                return {"ok": False, "status": "failed", "error": "invalid action recording identity"}
        run = RunRecording(
            run_id=run_id,
            parent_run_id=parent,
            node_id=node_id,
            telemetry=params.get("telemetry") is True and bool(parent),
            workflow=str(params.get("workflow") or ""),
            title=str(params.get("title") or params.get("workflow") or ""),
            upload_root=str(upload_root) if upload_root else None,
            max_duration_s=int(params.get("max_duration_s") or self.config.max_duration_s),
            robots={},
        )
        for robot in robots:
            try:
                run.robots[robot] = self._robot_recording(robot)
            except Exception as exc:  # noqa: BLE001
                bad = RobotRecording(robot=robot, host="", user="", password="", port=0, serial=robot,
                                     status="failed", error=str(exc))
                run.robots[robot] = bad
        if not self.enabled:
            results = {robot: {"ok": False, "detail": "recording is disabled on this runner", "session": None}
                       for robot in run.robots}
            return {"ok": False, "status": "disabled", "detail": "trajectory recording is disabled on this runner",
                    "data": {"results": results}}
        with self._lock:
            existing = self._runs.get(run_id)
            if existing is not None:
                run = existing
            else:
                self._runs[run_id] = run
        if run.start_done.is_set():
            results = {}
            started_any = False
            for rec in run.robots.values():
                ok = rec.status in ("running", "copied")
                results[rec.robot] = {"ok": ok, "detail": rec.error or "already started", "session": rec.session}
                started_any = started_any or ok
        else:
            started_any = False
            with ThreadPoolExecutor(max_workers=max(1, len(run.robots))) as pool:
                outcomes = list(pool.map(lambda robot: self._start_robot(run, run.robots[robot]), list(run.robots)))
            results = {}
            for rec, outcome in zip(run.robots.values(), outcomes):
                results[rec.robot] = outcome
                started_any = started_any or bool(outcome.get("ok"))
            run.start_done.set()
        ok_all = bool(results) and all(r.get("ok") for r in results.values())
        detail = "recording started" if ok_all else ("recording partially started" if started_any else "recording could not start")
        return {
            "ok": bool(started_any),
            "status": "succeeded" if ok_all else ("partial" if started_any else "failed"),
            "detail": detail,
            "data": {"results": results},
        }

    def _start_robot(self, run: RunRecording, rec: RobotRecording) -> dict[str, Any]:
        try:
            if rec.status == "failed" and rec.error:
                return {"ok": False, "detail": rec.error, "session": None}
            started = time.monotonic()
            if not self.config.local_script:
                rc, out = self._ssh(rec, f'test -f {shlex.quote(self.config.remote_script)} && echo "MAAS_MD5=ok"\n', 15.0)
                if rc != 0:
                    raise RuntimeError(f"ssh check failed (rc={rc}): {out.strip()[-300:]}")
                if "MAAS_MD5=ok" not in out:
                    raise RuntimeError(f"recorder script not found on robot: {self.config.remote_script}")
            else:
                self._ensure_remote_script(rec)
            checked = time.monotonic()
            if self.config.resident and run.node_id:
                from .wetlab_resident import request
                name = request(self, run, rec, "start")
                self.log("recorder %s/%s resident verify_s=%.3f ready_s=%.3f session=%s",
                         run.run_id, rec.robot, checked-started, time.monotonic()-checked, name)
                return {"ok": True, "session": name, "detail": "resident capture ready"}
            if self.config.cleanup_verified and rec.robot in ("g202", "g203"):
                rec.capture_id = uuid.uuid4().hex
            script = self._start_script(rec, run)
            rc, out = self._ssh(rec, script, self.config.start_wait_s + 20.0)
            self.log("recorder %s/%s startup verify_s=%.3f capture_ready_s=%.3f",
                     run.run_id, rec.robot, checked - started, time.monotonic() - checked)
            marks = self._markers(out)
            rec.pid = marks.get("MAAS_PID") or None
            rec.session = marks.get("MAAS_SESSION") or None
            rec.before_session = marks.get("MAAS_BEFORE") or None
            if rc != 0:
                raise RuntimeError(f"ssh start failed (rc={rc}): {out.strip()[-300:]}")
            if not rec.pid:
                raise RuntimeError(f"recorder did not report a pid: {out.strip()[-300:]}")
            if run.node_id and (not rec.session or marks.get("MAAS_READY") != "1"):
                raise RuntimeError("chunk recorder did not confirm readiness")
            if not rec.session:
                # The process may still be initialising; keep recording, resolve at stop time.
                rec.status = "running"
                rec.error = "session directory not observed yet"
                self.log("recorder %s/%s started pid=%s (session pending)", run.run_id, rec.robot, rec.pid)
                return {"ok": True, "detail": "started (session pending)", "session": None}
            rec.status = "running"
            self.log("recorder %s/%s started pid=%s session=%s", run.run_id, rec.robot, rec.pid, rec.session)
            return {"ok": True, "detail": "started", "session": rec.session}
        except Exception as exc:  # noqa: BLE001 - one robot failing must not break the others
            rec.status = "failed"
            rec.error = str(exc)[:500]
            self.log("recorder %s/%s start failed: %s", run.run_id, rec.robot, rec.error)
            return {"ok": False, "detail": rec.error, "session": None}

    # -- recorder.finish ------------------------------------------------------

    def finish(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = str(params.get("run_id") or "").strip()
        reason = str(params.get("reason") or "finished")
        if not run_id:
            return {"ok": False, "status": "failed", "error": "run_id is required"}
        if not self.enabled:
            return {"ok": True, "status": "succeeded", "detail": "trajectory recording is disabled on this runner",
                    "data": {"run_id": run_id, "robots": {}}}
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            return {"ok": True, "status": "succeeded", "detail": "no active recording for this run",
                    "data": {"run_id": run_id, "robots": {}}}
        with run.lock:
            run.finish_requested = True
            run.finish_reason = reason
            if run.stop_started:
                return {"ok": True, "status": "succeeded", "detail": "already stopping",
                        "data": {"run_id": run_id, "robots": {}}}
            run.stop_started = True
        if not run.start_done.wait(timeout=self.config.start_wait_s + 20.0):
            self.log("recorder %s finish: start still running; stopping what we have", run_id)
        results: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(run.robots))) as pool:
            outcomes = list(pool.map(lambda rec: self._stop_and_copy(run, rec), list(run.robots.values())))
        any_ok = False
        for rec, outcome in zip(run.robots.values(), outcomes):
            results[rec.robot] = outcome
            any_ok = any_ok or bool(outcome.get("ok"))
        for rec in run.robots.values():
            if rec.early_rows is not None and rec.status == "stopped":
                def send_early(r=rec):
                    r.early_done = self._send_trajectory(run, r)
                rec.early_worker = threading.Thread(target=send_early, daemon=True, name="raw-"+run.run_id)
                rec.early_worker.start()
        self._start_finalize(run)
        return {
            "ok": any_ok,
            "status": "succeeded" if any_ok else "failed",
            "detail": f"recording stopped ({reason})",
            "data": {"run_id": run_id, "reason": reason, "robots": results},
        }

    def _stop_and_copy(self, run: RunRecording, rec: RobotRecording) -> dict[str, Any]:
        info: dict[str, Any] = {"ok": False, "session": rec.session, "local_session": None, "detail": ""}
        try:
            if rec.ticket:
                from .wetlab_resident import request
                request(self, run, rec, "finish")
                if rec.status != "running":
                    raise RuntimeError("capture not ready")
                rec.status = "stopped"
                info.update(ok=True, detail="state sealed, media finalizing")
                return info
            if rec.status == "failed" and not rec.pid:
                raise RuntimeError(rec.error or "recording did not start")
            session = rec.session
            script = self._stop_script(rec, session)
            rc, out = self._ssh(rec, script, self.config.stop_wait_s + 25.0)
            marks = self._markers(out)
            if not session:
                session = marks.get("MAAS_SESSION") or None
            if not session:
                rc2, out2 = self._ssh(rec, self._newest_session_script(rec), 15.0)
                newest = self._markers(out2).get("MAAS_NEWEST") or ""
                if newest and newest != rec.before_session:
                    session = newest
            rec.session = session
            if rc != 0:
                raise RuntimeError(f"ssh stop failed (rc={rc}): {out.strip()[-300:]}")
            if not session:
                raise RuntimeError("no recording session directory found on the robot")
            rec.stopped_cleanly = (marks.get("MAAS_CLOSED") == "1" and marks.get("MAAS_SESSION") == session
                                   and rec.status == "running" and session != rec.before_session)
            info["session"] = session
            if run.node_id:
                if rec.status == "failed":
                    raise RuntimeError(rec.error or "chunk capture never became ready")
                # Only recorder shutdown is on the motion path. SCP, conversion
                # and upload can overlap the next independent capture.
                rec.status = "stopped"
                info.update(ok=True, detail="stopped; copy scheduled")
                return info
            return self._copy_session(run, rec, session, info)
        except Exception as exc:  # noqa: BLE001
            rec.status = "failed"
            rec.error = str(exc)[:500]
            info["detail"] = rec.error
            self.log("recorder %s/%s stop/copy failed: %s", run.run_id, rec.robot, rec.error)
            return info

    def _copy_session(self, run: RunRecording, rec: RobotRecording, session: str, info: dict) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", session):
            raise ValueError("invalid session name")
        robot_dir = Path(self.config.local_root) / run.run_id / rec.robot
        robot_dir.mkdir(parents=True, exist_ok=True)
        final_dir = robot_dir / session
        if (final_dir / "session.json").is_file():
            rec.local_session = str(final_dir)
            info["local_session"] = rec.local_session
            rec.status = "copied"
            info["ok"] = True
            info["detail"] = "already copied"
            return info
        target_dir = robot_dir
        if final_dir.exists():
            # Partial earlier copy: keep it and copy into a fresh sibling.
            target_dir = robot_dir / f"{session}__copy_{int(time.time())}"
            target_dir.mkdir(parents=True, exist_ok=True)
        remote_path = f"{self.config.remote_out.rstrip('/')}/{session}"
        rc, out = self._scp(rec, remote_path, str(target_dir), self.config.copy_timeout_s)
        if rc != 0:
            raise RuntimeError(f"scp of session failed (rc={rc}): {out.strip()[-300:]}")
        copied = target_dir / session
        if not (copied / "session.json").is_file():
            raise RuntimeError("copied session has no session.json")
        rec.local_session = str(copied)
        rec.status = "copied"
        info["local_session"] = rec.local_session
        info["ok"] = True
        info["detail"] = "copied"
        self.log("recorder %s/%s copied %s -> %s", run.run_id, rec.robot, session, copied)
        return info

    # -- conversion, upload and report ---------------------------------------

    def _start_finalize(self, run: RunRecording) -> None:
        with run.lock:
            if run.finalize_started:
                return
            run.finalize_started = True
        thread = threading.Thread(target=self._finalize_run, args=(run,), daemon=True, name=f"rec-finalize-{run.run_id}")
        thread.start()

    def _finalize_run(self, run: RunRecording) -> None:
        recs = list(run.robots.values())
        with self._finalize_slots, ThreadPoolExecutor(max_workers=max(1, min(2, len(recs)))) as pool:
            list(pool.map(lambda rec: self._finalize_robot(run, rec), recs))
        if run.node_id:
            with self._lock:
                self._runs.pop(run.run_id, None)


    def _send_trajectory(self, run: RunRecording, rec: RobotRecording) -> bool:
        """Stream raw recorder lines in bounded pages independently of OSS."""
        import heapq
        from contextlib import ExitStack

        url = f"{self.gateway_url}/v1/wet-lab-runs/{run.parent_run_id}/trajectory"
        page = {"node_id": run.node_id, "robot": rec.robot, "index": 0, "rows": [], "final": False}

        def send():
            for attempt in range(3):
                try:
                    status, _ = self._report(url, self.api_key, page, 20.0)
                except Exception:
                    status = 0
                if 200 <= status < 300:
                    page["rows"] = []
                    page["index"] += 1
                    return
                if status in (400, 401, 403, 404, 409, 413, 422):
                    break
                time.sleep(1 + attempt)
            raise RuntimeError(f"trajectory page {page['index']} HTTP {status}")

        def rows(src, fh):
            for line in fh:
                raw = line.rstrip("\r\n")
                if raw:
                    yield json.loads(raw)["wall_time"], src, raw

        try:
            with ExitStack() as files:
                series = []
                for src in ("joints", "base_pose", "curr_pose_hd", "end_effector", "motion_control_status"):
                    if rec.early_rows is not None:
                        series.append(rows(src, rec.early_rows[src].splitlines()))
                        continue
                    path = Path(rec.local_session) / "state" / (src + ".jsonl")
                    if path.is_file():
                        series.append(rows(src, files.enter_context(path.open(encoding="utf-8"))))
                size = 0
                for _, src, raw in heapq.merge(*series):
                    size_hint = len(json.dumps([src, raw])) + 4
                    if size + size_hint > 380000 or len(page["rows"]) >= 500:
                        send()
                        size = 0
                    page["rows"].append([src, raw])
                    size += size_hint
                page["final"] = True
                send()
                return True
        except Exception as exc:
            self.log("trajectory transfer failed %s/%s: %s", run.run_id, rec.robot, exc)
            return False

    def _finalize_robot(self, run: RunRecording, rec: RobotRecording) -> None:
        if rec.status == "failed" and not rec.pid and not rec.session:
            return  # recorder never started; the start result already reported this robot
        body: dict[str, Any] = {
            "robot": rec.robot,
            "status": "failed",
            "dataset_uri": None,
            "parquets": [],
            "frames": None,
            "episodes": None,
            "bytes": None,
            "files": None,
            "videos": [],
            "session": rec.session,
            "duration_s": None,
            "error": None,
        }
        telemetry = []
        worker = None
        try:
            if rec.status == "stopped" and rec.session:
                if rec.ticket:
                    from .wetlab_resident import request
                    request(self, run, rec, "wait")
                self._copy_session(run, rec, rec.session, {})
            if rec.status != "copied" or not rec.local_session:
                raise RuntimeError(rec.error or "recording session was not copied to the edge host")
            if rec.early_rows is not None:
                rec.early_worker.join()
                rec.early_rows = None
            if run.telemetry and not rec.early_done:
                worker = threading.Thread(target=lambda: telemetry.append(self._send_trajectory(run, rec)),
                                          daemon=True, name=f"raw-{run.run_id}")
                worker.start()
            if not self.config.converter or not Path(self.config.converter).is_file():
                raise RuntimeError("LeRobot v3 converter is not configured (MAAS_WETLAB_RECORDER_CONVERTER)")
            if not self.config.uploader or not Path(self.config.uploader).is_file():
                raise RuntimeError("S3 uploader is not configured (MAAS_WETLAB_RECORDER_UPLOADER)")
            if not run.upload_root:
                raise RuntimeError("backflow upload_root is not configured for this run")
            dataset_dir, created = self._dataset_dir(run, rec)
            if created:
                convert_info = self._convert(run, rec, dataset_dir)
            else:
                convert_info = self._manifest_info(dataset_dir)
            dataset_uri = f"{run.upload_root.rstrip('/')}/robots/{rec.robot}/"
            for attempt in range(3 if run.node_id else 1):
                try:
                    upload_info = self._upload(dataset_dir, dataset_uri)
                    break
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    if not run.node_id or attempt == 2:
                        raise
                    time.sleep(2 ** attempt)
            relative_parquets = list(
                upload_info.get("data_parquets")
                or upload_info.get("parquets")
                or convert_info.get("data_parquets")
                or ["data/chunk-000/file-000.parquet"]
            )
            parquets = []
            for rel in relative_parquets:
                if not isinstance(rel, str) or not rel:
                    continue
                # The backflow row lists dataset parquets relative to the run session root.
                parquets.append(rel if rel.startswith("robots/") else f"robots/{rec.robot}/{rel}")
            body.update(
                status="succeeded",
                dataset_uri=dataset_uri,
                parquets=parquets,
                frames=convert_info.get("frames"),
                episodes=convert_info.get("episodes", 1),
                bytes=upload_info.get("bytes"),
                files=upload_info.get("files"),
                videos=list(convert_info.get("videos") or []),
                duration_s=convert_info.get("duration_s"),
            )
            self.log("recorder %s/%s uploaded %s files=%s frames=%s", run.run_id, rec.robot, dataset_uri,
                     body["files"], body["frames"])
        except Exception as exc:  # noqa: BLE001 - recorded as a failed recording report
            body["status"] = "failed"
            body["error"] = str(exc)[:500]
            body["session"] = rec.session
            self.log("recorder %s/%s finalize failed: %s", run.run_id, rec.robot, body["error"])
        if run.node_id:
            body["node_id"] = run.node_id
        self._write_result(run, rec, body)
        accepted = self._post_report(run.parent_run_id or run.run_id, body)
        if not self.config.cleanup_verified or not rec.capture_id:
            return
        try:
            if not accepted or body["status"] != "succeeded":
                raise ValueError("upload or report not acknowledged")
            if worker:
                worker.join()
                if telemetry != [True]:
                    raise ValueError("raw trajectory transfer not acknowledged")
            self._remove_verified(run, rec, dataset_dir, upload_info, body)
            outcome = "removed"
        except Exception as exc:
            outcome = "retained or unconfirmed: " + str(exc)[:180]
        self.log("recorder %s/%s cleanup %s %s", run.run_id, rec.robot, rec.session, outcome)
        self._write_result(run, rec, dict(body, robot_cleanup=outcome))

    def _remove_verified(self, run, rec, dataset, upload, body):
        from . import wetlab_receipt as receipt

        if (self.config.remote_out != "/data/recordings" or not rec.stopped_cleanly
                or not rec.session or not rec.local_session or not rec.capture_id
                or not body.get("frames") or body["frames"] <= 0 or not upload.get("data_parquets")
                or not upload.get("files") or upload.get("sha256_verified") != upload["files"]
                or upload.get("dataset_uri") != body["dataset_uri"]):
            raise ValueError("missing clean stop or verified dataset receipt")
        local = Path(rec.local_session)
        receipt.check_capture(local, rec.serial, rec.capture_id)
        manifest = json.loads((dataset / "meta/recording_manifest.json").read_text())
        if (manifest.get("run_id"), manifest.get("robot"), manifest.get("robot_serial"),
                manifest.get("source_session")) != (run.run_id, rec.robot, rec.serial, rec.session):
            raise ValueError("conversion does not match this recording")
        args = rec.robot, rec.serial, rec.session, rec.capture_id, receipt.tree_digest(local)
        source = Path(receipt.__file__).read_text()
        script = "python3 - <<'MAAS_RECEIPT'\n" + source + f"\nremove_verified{args!r}\nMAAS_RECEIPT\n"
        rc, out = self._ssh(rec, script, self.config.copy_timeout_s)
        if rc or "MAAS_CLEANED=" + rec.session not in out.splitlines():
            raise ValueError("robot did not confirm removal")

    def _dataset_dir(self, run: RunRecording, rec: RobotRecording) -> tuple[Path, bool]:
        """Return (dataset_dir, needs_conversion); reuse a completed earlier conversion."""
        run_dir = Path(self.config.local_root) / run.run_id
        base = run_dir / "lerobot_v3"
        marker_name = "recording_manifest.json"
        candidate = base / rec.robot
        if (candidate / "meta" / marker_name).is_file():
            return candidate, False
        if candidate.exists():
            n = 1
            while (base / f"retry{n}" / rec.robot).exists():
                n += 1
            candidate = base / f"retry{n}" / rec.robot
        return candidate, True

    def _convert(self, run: RunRecording, rec: RobotRecording, dataset_dir: Path) -> dict[str, Any]:
        work_dir = Path(self.config.local_root) / run.run_id / ".convert_work"
        work_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(self.config.python), str(self.config.converter),
            "--session", str(rec.local_session),
            "--out", str(dataset_dir),
            "--robot", rec.robot,
            "--serial", rec.serial,
            "--run-id", run.run_id,
            "--workflow", run.workflow,
            "--task", run.workflow or "wetlab",
            "--instruction", run.title or run.workflow,
            "--work-dir", str(work_dir),
        ]
        rc, out, err = self._process(cmd, self.config.convert_timeout_s)
        if rc != 0:
            raise RuntimeError(f"LeRobot conversion failed (rc={rc}): {(err or out).strip()[-400:]}")
        info = parse_result(out)
        if not info:
            raise RuntimeError("LeRobot conversion produced no result summary")
        if not (dataset_dir / "meta" / "recording_manifest.json").is_file():
            raise RuntimeError("LeRobot conversion did not write its manifest")
        return info

    @staticmethod
    def _manifest_info(dataset_dir: Path) -> dict[str, Any]:
        manifest = json.loads((dataset_dir / "meta" / "recording_manifest.json").read_text(encoding="utf-8"))
        return {
            "frames": manifest.get("n_frames"),
            "episodes": 1,
            "duration_s": manifest.get("duration_s"),
            "videos": list(manifest.get("videos") or []),
            "data_parquets": list(manifest.get("data_parquets") or ["data/chunk-000/file-000.parquet"]),
        }

    def _upload(self, dataset_dir: Path, dataset_uri: str) -> dict[str, Any]:
        cmd = [
            str(self.config.python), str(self.config.uploader),
            "--local-dir", str(dataset_dir),
            "--uri", dataset_uri,
        ]
        if self.config.cleanup_verified:
            cmd.append("--verify-sha256")
        endpoint = os.environ.get("MAAS_BACKFLOW_S3_ENDPOINT")
        if endpoint:
            cmd += ["--endpoint", endpoint]
        rc, out, err = self._process(cmd, self.config.upload_timeout_s)
        if rc != 0:
            raise RuntimeError(f"S3 upload failed (rc={rc}): {(err or out).strip()[-400:]}")
        info = parse_result(out)
        if not info:
            raise RuntimeError("S3 upload produced no result summary")
        return info

    def _write_result(self, run: RunRecording, rec: RobotRecording, body: dict[str, Any]) -> None:
        try:
            run_dir = Path(self.config.local_root) / run.run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            path = run_dir / f"result_{rec.robot}.json"
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            self.log("recorder %s/%s could not write local result: %s", run.run_id, rec.robot, exc)

    def _post_report(self, run_id: str, body: dict[str, Any]) -> bool:
        url = f"{self.gateway_url}/v1/wet-lab-runs/{run_id}/recordings"
        attempts = max(1, int(self.config.report_retries))
        for attempt in range(attempts):
            try:
                status, text = self._report(url, self.api_key, body, 15.0)
            except Exception as exc:  # noqa: BLE001
                status, text = 0, str(exc)
            if 200 <= status < 300:
                if self.config.cleanup_verified and body["status"] == "succeeded":
                    try:
                        ack = json.loads(text)
                    except (ValueError, TypeError):
                        return False
                    return (isinstance(ack, dict) and ack.get("accepted") is True
                            and ack.get("duplicate") is False and ack.get("run_id") == run_id
                            and ack.get("robot") == body["robot"] and ack.get("kind") == "recording.finished")
                return True
            if status in (400, 404, 422):
                self.log("recorder %s/%s report rejected HTTP %s: %s", run_id, body.get("robot"), status,
                         (text or "")[:200])
                return False
            if attempt + 1 < attempts:
                time.sleep(max(0.0, self.config.report_retry_s) * (attempt + 1))
        self.log("recorder %s/%s report failed after %d attempts (last HTTP %s)", run_id, body.get("robot"),
                 attempts, status)
        return False

    def active_runs(self) -> list[str]:
        with self._lock:
            return sorted(self._runs)

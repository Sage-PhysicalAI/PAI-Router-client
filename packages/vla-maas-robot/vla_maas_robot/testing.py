# SPDX-License-Identifier: MIT
"""Conformance checks for your own drivers, cameras and sensors.

Run them on new hardware code before it meets a gateway. They need no
gateway and, unless you pass ``command=True``, never send a command::

    from vla_maas_robot.testing import check_driver, check_camera, check_sensor, assert_ok

    assert_ok(check_driver(MyArmDriver(...)))          # in a pytest test
    for result in check_camera(MyCamera()):            # or read the results
        print(result)

``robotctl selftest --robot <yaml>`` runs all three on everything a robot
file configures. Each check returns a list of :class:`Result`; a result with
``ok=False`` names the rule it broke.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from vla_maas_protocol import ACTION_SPACES

from vla_maas_robot.cameras import Camera
from vla_maas_robot.driver import Command, RobotDriver, RobotSpec, RobotState, validate_base_pose
from vla_maas_robot.sensors import Sensor


@dataclass
class Result:
    check: str
    ok: bool
    detail: str = ""

    def __str__(self) -> str:
        return f"{'PASS' if self.ok else 'FAIL'}  {self.check}" + (f": {self.detail}" if self.detail else "")


class ConformanceError(AssertionError):
    pass


def assert_ok(results: list[Result]) -> None:
    """Raise with every failed check listed; for use in tests."""
    failed = [r for r in results if not r.ok]
    if failed:
        raise ConformanceError("\n".join(str(r) for r in failed))


class _Checks:
    def __init__(self) -> None:
        self.results: list[Result] = []

    def add(self, check: str, ok: bool, detail: str = "") -> bool:
        self.results.append(Result(check, bool(ok), detail))
        return bool(ok)

    def run(self, check: str, fn):
        """Run ``fn``; a raised exception is a failed check. Returns ``fn``'s value or None."""
        try:
            value = fn()
        except Exception as exc:  # noqa: BLE001 - every failure is reported, not raised
            self.add(check, False, f"{type(exc).__name__}: {exc}")
            return None
        self.add(check, True)
        return value


def check_spec(spec: RobotSpec) -> list[Result]:
    c = _Checks()
    c.add("spec.embodiment is a non-empty string", isinstance(spec.embodiment, str) and bool(spec.embodiment))
    dof_ok = c.add("spec.dof is a positive int", isinstance(spec.dof, (int, np.integer)) and spec.dof > 0, f"dof={spec.dof!r}")
    if not dof_ok:
        return c.results
    limits = np.asarray(spec.joint_limits)
    if c.add("spec.joint_limits has shape [dof, 2]", limits.shape == (spec.dof, 2), f"shape={limits.shape}"):
        c.add("spec.joint_limits low < high for every joint", bool(np.all(limits[:, 0] < limits[:, 1])))
    vel = np.asarray(spec.max_joint_vel)
    if c.add("spec.max_joint_vel has shape [dof]", vel.shape == (spec.dof,), f"shape={vel.shape}"):
        c.add("spec.max_joint_vel is positive", bool(np.all(vel > 0)))
    bad = [m for m in spec.modes if m not in ACTION_SPACES]
    c.add("spec.modes are protocol action spaces", bool(spec.modes) and not bad, f"modes={list(spec.modes)}, valid={list(ACTION_SPACES)}")
    if spec.has_gripper:
        lo, hi = spec.gripper_range
        c.add("spec.gripper_range is two different numbers", lo != hi, f"gripper_range={spec.gripper_range}")
    c.add("spec.native_hz is positive", spec.native_hz > 0)
    return c.results


def _check_state(c: _Checks, spec: RobotSpec, state: RobotState, label: str) -> None:
    if not c.add(f"{label} is a RobotState", isinstance(state, RobotState), type(state).__name__):
        return
    q = np.asarray(state.joint_pos)
    c.add(f"{label}.joint_pos has shape [dof] and is finite", q.shape == (spec.dof,) and bool(np.isfinite(q).all()), f"shape={q.shape}")
    if state.joint_vel is not None:
        v = np.asarray(state.joint_vel)
        c.add(f"{label}.joint_vel has shape [dof]", v.shape == (spec.dof,), f"shape={v.shape}")
    if spec.has_base_pose:
        c.run(f"{label}.base_pose has three finite values", lambda: validate_base_pose(state.base_pose, dtype=np.float32))
    if spec.has_eef_pose:
        if c.add(f"{label}.eef_pose is set (spec.has_eef_pose)", state.eef_pose is not None):
            pose = np.asarray(state.eef_pose)
            if c.add(f"{label}.eef_pose has shape [7] (xyz + quat xyzw)", pose.shape == (7,), f"shape={pose.shape}"):
                norm = float(np.linalg.norm(pose[3:7]))
                c.add(f"{label}.eef_pose quaternion is unit length", abs(norm - 1.0) < 1e-3, f"|q|={norm:.4f}")
    if spec.has_gripper:
        if c.add(f"{label}.gripper is set (spec.has_gripper)", state.gripper is not None):
            lo, hi = sorted(spec.gripper_range)
            margin = 0.05 * (hi - lo)
            g = np.asarray(state.gripper, dtype=np.float64).reshape(-1)
            c.add(
                f"{label}.gripper has gripper_channels values",
                g.size == spec.gripper_channels,
                f"{g.size} value(s), gripper_channels={spec.gripper_channels}",
            )
            inside = bool(np.all((lo - margin <= g) & (g <= hi + margin)))
            c.add(f"{label}.gripper is inside spec.gripper_range", inside, f"gripper={g.tolist()}, range={spec.gripper_range}")
    lo, hi = np.asarray(spec.joint_limits)[:, 0], np.asarray(spec.joint_limits)[:, 1]
    if q.shape == (spec.dof,):
        outside = [i for i in range(spec.dof) if not lo[i] - 1e-3 <= q[i] <= hi[i] + 1e-3]
        c.add(f"{label}.joint_pos is inside spec.joint_limits", not outside, f"joints outside: {outside}" if outside else "")


def check_driver(driver: RobotDriver, *, command: bool = False, reads: int = 5, control_hz: float = 30.0) -> list[Result]:
    """Spec, connect, state readings and close; with ``command=True`` also ``command`` and ``hold``.

    ``command=True`` sends the arm's current joint position back as the target
    (no intended motion) and then ``hold()``; run it only with the arm
    powered, clear and the e-stop at hand. ``home()`` is never called.
    """
    c = _Checks()
    if not c.add("driver is a RobotDriver", isinstance(driver, RobotDriver), type(driver).__name__):
        return c.results
    spec = getattr(driver, "spec", None)
    if not c.add("driver.spec is a RobotSpec", isinstance(spec, RobotSpec), type(spec).__name__):
        return c.results
    c.results += check_spec(spec)
    if c.run("connect()", driver.connect) is None and not c.results[-1].ok:
        return c.results
    try:
        times = []
        for i in range(max(1, reads)):
            state = c.run(f"read_state() #{i + 1}", driver.read_state)
            if state is None:
                break
            if i == 0:
                _check_state(c, spec, state, "state")
            times.append(float(state.t))
            time.sleep(1.0 / control_hz)
        if len(times) > 1:
            c.add("state.t increases between reads (monotonic seconds)", all(b > a for a, b in zip(times, times[1:])), f"t={times}")
        if command:
            state = driver.read_state()
            cmd = Command(mode="joint_pos", target=np.asarray(state.joint_pos, dtype=np.float64).copy())
            if "joint_pos" in spec.modes:
                start = time.monotonic()
                if c.run("command(current joint_pos)", lambda: driver.command(cmd)) is None and c.results[-1].ok:
                    took = time.monotonic() - start
                    c.add("command() returns within one control tick", took < 1.0 / control_hz, f"{took * 1e3:.1f} ms at {control_hz:g} Hz")
            c.run("hold()", driver.hold)
    finally:
        c.run("close()", driver.close)
    return c.results


def check_camera(camera: Camera, *, frames: int = 5, timeout_s: float = 5.0) -> list[Result]:
    """Start, read ``frames`` frames (RGB ``uint8 [H, W, 3]``, fresh timestamps), stop."""
    c = _Checks()
    if not c.add("camera is a Camera", isinstance(camera, Camera), type(camera).__name__):
        return c.results
    if c.run("start()", lambda: camera.start(timeout_s=timeout_s)) is None and not c.results[-1].ok:
        return c.results
    try:
        stamps = []
        first = None
        deadline = time.monotonic() + timeout_s
        while len(stamps) < frames and time.monotonic() < deadline:
            read = c.run("read()", camera.read) if not stamps else camera.read()
            if read is None:
                break
            ts, frame = read
            if first is None:
                first = frame
            if not stamps or ts != stamps[-1]:
                stamps.append(ts)
            time.sleep(0.005)
        if first is not None:
            arr = np.asarray(first)
            c.add("frame is uint8", arr.dtype == np.uint8, f"dtype={arr.dtype}")
            c.add("frame has shape [H, W, 3] (RGB)", arr.ndim == 3 and arr.shape[2] == 3, f"shape={arr.shape}")
            c.add(f"{frames} distinct frames within {timeout_s:g}s", len(stamps) >= frames, f"got {len(stamps)}")
            if len(stamps) > 1:
                fps = (len(stamps) - 1) / max(stamps[-1] - stamps[0], 1e-9)
                c.add("frame rate", True, f"~{fps:.1f} fps")
    finally:
        c.run("stop()", camera.stop)
    return c.results


def check_sensor(sensor: Sensor, *, samples: int = 5, timeout_s: float = 5.0) -> list[Result]:
    """Start, read ``samples`` readings (named finite float arrays matching ``channels``), stop."""
    c = _Checks()
    if not c.add("sensor is a Sensor", isinstance(sensor, Sensor), type(sensor).__name__):
        return c.results
    if c.run("start()", lambda: sensor.start(timeout_s=timeout_s)) is None and not c.results[-1].ok:
        return c.results
    try:
        stamps = []
        reading = None
        deadline = time.monotonic() + timeout_s
        while len(stamps) < samples and time.monotonic() < deadline:
            got = c.run("read()", sensor.read) if not stamps else sensor.read()
            if got is None:
                break
            ts, values = got
            reading = reading or values
            if not stamps or ts != stamps[-1]:
                stamps.append(ts)
            time.sleep(0.002)
        if reading is not None:
            c.add("read() returns {channel: array}", isinstance(reading, dict) and bool(reading), f"channels={sorted(reading) if isinstance(reading, dict) else reading!r}")
            if isinstance(reading, dict):
                for ch, value in reading.items():
                    arr = np.asarray(value)
                    c.add(f"channel {ch!r} is finite", bool(np.isfinite(arr).all()))
                    want = sensor.channels.get(ch)
                    if want is not None:
                        c.add(f"channel {ch!r} has the declared shape", arr.shape == tuple(want), f"shape={arr.shape}, declared={tuple(want)}")
                undeclared = sorted(set(reading) - set(sensor.channels)) if sensor.channels else []
                missing = sorted(set(sensor.channels) - set(reading))
                if sensor.channels:
                    c.add("read() returns exactly the declared channels", not undeclared and not missing, f"undeclared={undeclared}, missing={missing}")
            c.add(f"{samples} distinct samples within {timeout_s:g}s", len(stamps) >= samples, f"got {len(stamps)}")
    finally:
        c.run("stop()", sensor.stop)
    return c.results


# -- an offline gateway --------------------------------------------------------


class MockGateway:
    """A local stand-in for the gateway's ``/act`` route, for end-to-end runs without one.

    It sends ``server`` as its handshake, checks the robot's hello with the
    protocol's own compatibility rules, and answers every observation with a
    chunk that holds the observed pose (``joint_pos``, or ``eef_pose`` when the
    model's space is ``eef_pose``). Received messages are kept in ``received``::

        with MockGateway(images={"front": [224, 224]}) as gw:
            robot = Robot("arm-01", driver=..., cameras=..., gateway=gw.url, model="mock")
            with robot:
                robot.run_episode("wave", max_steps=50)
        assert gw.received[0]["type"] == "robot_hello"

    ``robotctl mock-gateway`` runs one from the command line.
    """

    def __init__(
        self,
        images: dict[str, list[int] | str] | None = None,
        state: list[str] | None = None,
        space: str = "joint_pos",
        horizon: int = 10,
        control_hz: float = 30.0,
        host: str = "127.0.0.1",
        port: int = 0,
        model: str = "mock",
        api_key: str | None = None,
        sensors: dict[str, list[str]] | None = None,
    ) -> None:
        from vla_maas_protocol import Provides, Requirements, ServerHello

        fields = [space, "gripper"]
        state = list(state or fields)
        self.server = ServerHello(
            model=model,
            requires=Requirements(
                images=dict(images or {}), state=state, sensors=dict(sensors or {}),
            ),
            provides=Provides(space=space, fields=fields, horizon=horizon, control_hz=control_hz),
        )
        self.host, self.port, self.api_key = host, port, api_key
        self.received: list[dict] = []
        self._server = None
        self._thread = None

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}"

    def _handle(self, ws) -> None:
        from vla_maas_protocol import compatibility_problems, error, packb, unpackb
        from vla_maas_protocol import RobotHello

        if self.api_key is not None:
            auth = ws.request.headers.get("Authorization", "")
            if auth not in (f"Api-Key {self.api_key}", f"Bearer {self.api_key}"):
                ws.close(4401, "bad key")
                return
        ws.send(packb(self.server.to_wire()))
        hello_msg = unpackb(ws.recv())
        self.received.append(hello_msg)
        hello = RobotHello.from_wire(hello_msg)
        problems = compatibility_problems(self.server, hello)
        if problems:
            ws.send(packb(error("incompatible", "robot cannot run this model", problems)))
            ws.close(4400, "incompatible")
            return
        ws.send(packb({"type": "ready", "session_id": "mock-session", "revision": "mock"}))
        space, h = self.server.provides.space, self.server.provides.horizon
        for raw in ws:
            msg = unpackb(raw)
            self.received.append(msg)
            if msg.get("type") != "obs":
                ws.send(packb({"type": "ok"}))
                continue
            from vla_maas_protocol import obs_problems

            problems = obs_problems(msg, self.server.requires, hello.dof, hello.field_dims, hello.sensors)
            if problems:
                ws.send(packb(error("bad_obs", "observation does not match the contract", problems)))
                continue
            state = msg.get("state") or {}
            hold = np.asarray(state.get(space, np.zeros(hello.dim(space) if space != "eef_pose" else 7)), np.float32)
            grip = np.asarray(state.get("gripper", [1.0] * hello.dim("gripper")), np.float32)
            ws.send(packb({
                "type": "actions",
                "seq": msg.get("seq"),
                "t_obs": msg.get("t"),
                "space": space,
                "mode": "absolute",
                "control_hz": self.server.provides.control_hz,
                "server_ms": 0.1,
                "actions": {space: np.tile(hold, (h, 1)), "gripper": np.tile(grip, (h, 1))},
            }))

    def start(self) -> MockGateway:
        import threading

        from websockets.sync.server import serve

        self._server = serve(self._handle, self.host, self.port, max_size=None, compression=None)
        self.port = self._server.socket.getsockname()[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="MockGateway")
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._thread.join(timeout=2.0)
            self._server = None

    def __enter__(self) -> MockGateway:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()

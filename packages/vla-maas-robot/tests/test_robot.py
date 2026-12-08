# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""CPU tests of the robot client. They need only this package and vla-maas-protocol."""

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from vla_maas_protocol import Provides, Requirements, ServerHello
from vla_maas_robot.adapter import Calibration, RobotAdapter
from vla_maas_robot.cameras import MockCamera, make_camera
from vla_maas_robot.client import act_url
from vla_maas_robot.config import load_robot_config
from vla_maas_robot.driver import Command, RobotState, make_driver
from vla_maas_robot.drivers.mock import MockDriver
from vla_maas_robot.loop import ChunkQueue, ControlLoop, LoopConfig
from vla_maas_robot.safety import SafetyConfig, SafetyError, SafetyFilter

ROBOTS = Path(__file__).parents[1] / "robots"


def _server(horizon=10, hz=50.0) -> ServerHello:
    return ServerHello(
        model="m",
        requires=Requirements(images={"front": [64, 64]}, state=["joint_pos", "gripper"]),
        provides=Provides(space="joint_pos", fields=["joint_pos", "gripper"], horizon=horizon, control_hz=hz),
    )


def _cmd(values, gripper=None) -> Command:
    return Command(mode="joint_pos", target=np.asarray(values, dtype=float), gripper=gripper)


def test_no_server_side_imports():
    import sys

    import vla_maas_robot.robotctl  # noqa: F401

    assert not {"vllm", "vllm_omni", "torch", "gateway", "model_adapters"} & set(sys.modules)


def test_act_url():
    assert act_url("https://gw.example.com", "pi05", "piper-01", "piper") == (
        "wss://gw.example.com/v1/robot/pi05/act?robot_id=piper-01&embodiment=piper"
    )
    assert act_url("127.0.0.1:9000", "m", "r") == "ws://127.0.0.1:9000/v1/robot/m/act?robot_id=r"
    with pytest.raises(ValueError):
        act_url("ftp://x", "m", "r")


def test_adapter_obs_and_commands():
    driver = MockDriver(dof=6)
    adapter = RobotAdapter(driver.spec, ["front", "wrist"], Calibration(gripper_raw_range=(0.0, 0.08)))
    adapter.configure(_server())
    state = driver.read_state()
    frames = {"front": (0.0, np.zeros((48, 96, 3), np.uint8)), "wrist": (0.0, np.zeros((48, 48, 3), np.uint8))}
    obs = adapter.build_obs(
        state, frames, seq=1, instruction="go", episode_id="e", task_id="task_1", subtask_id="s2"
    )
    assert set(obs["images"]) == {"front"}  # the model does not use the wrist camera
    assert (obs["task_id"], obs["subtask_id"]) == ("task_1", "s2")  # additive orchestration fields
    assert obs["images"]["front"].shape == (64, 64, 3)
    assert obs["state"]["gripper"].tolist() == [1.0]  # 0.08 m is fully open
    assert obs["state"]["eef_pose"].shape == (7,)
    msg = {
        "space": "joint_pos",
        "mode": "absolute",
        "actions": {"joint_pos": np.ones((3, 6), np.float32), "gripper": np.array([[0.0], [0.5], [1.0]])},
    }
    cmds = adapter.to_commands(msg)
    assert [c.gripper for c in cmds] == pytest.approx([0.0, 0.04, 0.08])
    with pytest.raises(ValueError):
        adapter.to_commands({**msg, "actions": {"joint_pos": np.ones((3, 7))}})


def _server_eef(horizon=10, hz=30.0) -> ServerHello:
    return ServerHello(
        model="m",
        requires=Requirements(images={"front": [64, 64]}, state=["eef_pose", "gripper"]),
        provides=Provides(
            space="eef_pose",
            fields=["eef_pose", "gripper"],
            horizon=horizon,
            control_hz=hz,
        ),
    )


def test_adapter_eef_delta_actions():
    """A pose-space model's chunk arrives as absolute targets after the gateway
    composes the deltas; the client only has to forward them to the driver."""
    driver = MockDriver(dof=6, modes=("joint_pos", "eef_pose"))
    adapter = RobotAdapter(driver.spec, ["front"], Calibration(gripper_raw_range=(0.0, 0.08)))
    adapter.configure(_server_eef())
    pose = np.array([0.4, 0.0, 0.2, 0.0, 0.0, 0.0, 1.0])
    msg = {
        "space": "eef_pose",
        "mode": "absolute",
        "actions": {"eef_pose": np.stack([pose, pose]), "gripper": np.array([[0.0], [1.0]])},
    }
    cmds = adapter.to_commands(msg)
    assert [c.mode for c in cmds] == ["eef_pose", "eef_pose"]
    np.testing.assert_allclose(cmds[0].target, pose)
    assert [c.gripper for c in cmds] == pytest.approx([0.0, 0.08])


def test_adapter_rejects_action_contract_mismatch():
    driver = MockDriver(dof=6, modes=("joint_pos", "eef_pose"))
    adapter = RobotAdapter(driver.spec, ["front"], Calibration())
    adapter.configure(_server_eef())
    with pytest.raises(ValueError, match="advertised"):
        adapter.to_commands({"space": "joint_pos", "mode": "absolute", "actions": {"joint_pos": np.ones((2, 6))}})
    with pytest.raises(ValueError, match="width 6"):
        adapter.to_commands({"space": "eef_pose", "mode": "absolute", "actions": {"eef_pose": np.ones((2, 6))}})
    with pytest.raises(ValueError, match="NaN or Inf"):
        bad = np.full((2, 7), np.nan)
        adapter.to_commands({"space": "eef_pose", "mode": "absolute", "actions": {"eef_pose": bad}})
    with pytest.raises(ValueError, match=r"expected \(2, 1\)"):
        adapter.to_commands(
            {
                "space": "eef_pose",
                "mode": "absolute",
                "actions": {"eef_pose": np.zeros((2, 7)), "gripper": np.zeros((3, 1))},
            }
        )
    with pytest.raises(ValueError, match="accepts"):
        # no handshake: the driver's own mode list must still gate the space
        RobotAdapter(MockDriver(dof=6).spec, [], Calibration()).to_commands(
            {"space": "eef_pose", "mode": "absolute", "actions": {"eef_pose": np.zeros((1, 7))}}
        )


def test_adapter_obs_reports_missing_server_inputs():
    driver = MockDriver(dof=6)
    adapter = RobotAdapter(driver.spec, ["front"], Calibration())
    adapter.configure(_server_eef())
    state = driver.read_state()
    with pytest.raises(ValueError, match="camera"):
        adapter.build_obs(state, {}, seq=1, instruction="", episode_id="e")
    frames = {"front": (0.0, np.zeros((32, 32, 3), np.uint8))}
    no_pose = RobotState(t=state.t, joint_pos=state.joint_pos, eef_pose=None, gripper=state.gripper)
    with pytest.raises(ValueError, match="state"):
        adapter.build_obs(no_pose, frames, seq=1, instruction="", episode_id="e")


def test_adapter_base_frame_round_trip():
    driver = MockDriver(dof=6)
    cal = Calibration(base_xyz=(0.1, -0.2, 0.3), base_rpy=(0.0, 0.0, np.pi / 2))
    adapter = RobotAdapter(driver.spec, [], cal)
    pose = np.array([0.4, 0.1, 0.2, 0.0, 0.0, 0.0, 1.0])
    std = adapter.pose_to_std(pose)
    np.testing.assert_allclose(std[:3], [0.1 - 0.1, -0.2 + 0.4, 0.5], atol=1e-9)
    np.testing.assert_allclose(adapter.pose_from_std(std), pose, atol=1e-9)


def test_safety_limits_and_streak():
    spec = MockDriver(dof=2).spec
    f = SafetyFilter(spec, SafetyConfig(start_mode="live", max_joint_step_rad=0.1, max_violations=3), 50.0)
    state = MockDriver(dof=2).read_state()
    out = f.filter(_cmd([0.05, -0.05], gripper=1.0), state)
    assert out.target.tolist() == [0.05, -0.05] and out.gripper == 0.08
    out = f.filter(_cmd([1.0, 0.0]), state)  # step limit from the last target
    assert out.target[0] == pytest.approx(0.15)
    f.filter(_cmd([1.0, 0.0]), state)
    with pytest.raises(SafetyError):
        f.filter(_cmd([1.0, 0.0]), state)
    slow = SafetyFilter(spec, SafetyConfig(start_mode="slow", max_joint_step_rad=0.1, slow_scale=0.5), 50.0)
    assert slow.filter(_cmd([1.0, 0.0]), state).target[0] == pytest.approx(0.05)
    limit = SafetyFilter(spec, SafetyConfig(start_mode="live", max_joint_step_rad=10), 50.0)
    assert limit.filter(_cmd([9.0, 0.0]), state).target[0] == pytest.approx(2.75)
    assert not SafetyFilter(spec, SafetyConfig(), 50.0).sends  # dry_run by default


def test_safety_workspace():
    driver = MockDriver(dof=6)
    state = driver.read_state()  # eef at x = 0.45
    cfg = SafetyConfig(start_mode="live", workspace={"x": [0.0, 0.3], "y": [-1, 1], "z": [0, 1]})
    with pytest.raises(SafetyError):
        SafetyFilter(driver.spec, cfg, 50.0).check_state(state)


def test_chunk_queue_alignment_and_blend():
    q = ChunkQueue()
    chunk = [_cmd([i]) for i in range(10)]
    assert q.install(chunk, obs_tick=3, now_tick=7) == 4  # 4 rows elapsed in flight
    assert q.pop(7).target[0] == 4  # first future row lands on the current tick
    assert q.pop(7) is None  # the next row is not due yet
    blended = ChunkQueue(blend_steps=1)
    blended.install([_cmd([0.0])] * 5, 0, 0)
    blended.install([_cmd([1.0])] * 5, 2, 2)  # supersedes ticks >= 2; seam blends with tick 1
    assert blended.pop(0).target[0] == 0.0
    assert blended.pop(1).target[0] == 0.0
    assert blended.pop(2).target[0] == pytest.approx(0.5)  # half old plan, half new
    assert blended.pop(3).target[0] == 1.0


def test_chunk_queue_merges_pipelined_chunks_instead_of_replacing():
    q = ChunkQueue()
    q.install([_cmd([1.0])] * 10, 0, 0)  # covers ticks 0..9
    q.install([_cmd([2.0])] * 10, 4, 4)  # newer plan covers ticks 4..13; ticks 0..3 must survive
    assert len(q) == 14
    assert [q.pop(t).target[0] for t in range(6)] == [1.0, 1.0, 1.0, 1.0, 2.0, 2.0]


def test_config_and_factories(tmp_path):
    cfg = load_robot_config(ROBOTS / "mock.yaml")
    assert cfg.robot_id == "mock-01" and set(cfg.cameras) == {"front", "wrist"}
    assert cfg.safety.start_mode == "dry_run"
    assert isinstance(make_driver(cfg.driver), MockDriver)
    assert isinstance(make_camera(cfg.cameras["front"]), MockCamera)
    bad = tmp_path / "bad.yaml"
    bad.write_text("robot_id: x\ndriver: {kind: mock}\ncameras: {Base-0-RGB: {kind: mock}}\n")
    with pytest.raises(ValueError, match="protocol roles"):
        load_robot_config(bad)
    with pytest.raises(ValueError, match="unknown driver"):
        make_driver({"kind": "nope"})


def test_camera_center_crop_matches_the_recording_convention():
    # realarm's recorder center-crops 640x480 to 480x480: start = (full - crop) // 2
    cam = make_camera({"kind": "mock", "width": 8, "height": 6, "fps": 500, "crop": [4, 6]})
    cam.start()
    _, frame = cam.read()
    assert frame.shape == (4, 6, 3)
    assert np.array_equal(frame, cam._frame[1][1:5, 1:7])  # rows 1..5, cols 1..7
    cam.stop()

    same = make_camera({"kind": "mock", "width": 8, "height": 6, "fps": 500, "crop": [6, 8]})
    same.start()
    assert same.read()[1].shape == (6, 8, 3)  # crop == frame size: unchanged, no error
    same.stop()


def test_camera_crop_rejects_bad_config():
    with pytest.raises(ValueError, match="crop"):
        make_camera({"kind": "mock", "crop": [4]})
    with pytest.raises(ValueError, match="crop"):
        make_camera({"kind": "mock", "crop": [0, 4]})
    cam = make_camera({"kind": "mock", "width": 4, "height": 4, "fps": 500, "crop": [6, 4]})
    cam.start()
    with pytest.raises(ValueError, match="larger than"):
        cam.read()
    cam.stop()


class FakeClient:
    """Replies with absolute joint chunks after ``latency_s``; ``stop_after`` replies stop."""

    supports_pipelining = True  # serves concurrent request() calls, unlike the real PolicyClient

    def __init__(self, server: ServerHello, latency_s: float = 0.0, stop_after: int | None = None) -> None:
        self.server, self.latency_s, self.stop_after = server, latency_s, stop_after
        self.request_timeout_s, self.last_rtt_ms, self.requests = 5.0, None, []

    def request(self, obs):
        self.requests.append(obs)
        time.sleep(self.latency_s)
        self.last_rtt_ms = self.latency_s * 1e3
        if self.stop_after is not None and len(self.requests) > self.stop_after:
            return {"type": "stop", "reason": "test"}
        h = self.server.provides.horizon
        target = obs["state"]["joint_pos"] + 0.01 * np.arange(1, h + 1)[:, None]
        return {
            "type": "actions",
            "space": "joint_pos",
            "mode": "absolute",
            "server_ms": 1.0,
            "actions": {"joint_pos": target.astype(np.float32), "gripper": np.ones((h, 1))},
        }


def _loop(client, mode="live", **control):
    driver = MockDriver(dof=6)
    driver.connect()
    cam = MockCamera(width=64, height=64, fps=200)
    cam.start()
    adapter = RobotAdapter(driver.spec, ["front"])
    adapter.configure(client.server)
    safety = SafetyFilter(driver.spec, SafetyConfig(start_mode=mode), client.server.provides.control_hz)
    loop = ControlLoop(driver, {"front": cam}, adapter, safety, client, LoopConfig(**control), log=lambda _: None)
    return loop, driver, cam


def test_loop_runs_aligns_and_counts():
    client = FakeClient(_server(horizon=10, hz=50.0), latency_s=0.05)
    loop, driver, cam = _loop(client, prefetch_threshold=4)
    try:
        stats = loop.run_episode("go", max_steps=40)
    finally:
        cam.stop()
    assert stats.stopped is None
    assert stats.commands_sent == len(driver.commands) > 20
    assert stats.inferences >= 3
    assert stats.dropped_rows > 0  # ~2-3 ticks elapse during each 50 ms request at 50 Hz
    assert stats.summary()["network_p50_ms"] == pytest.approx(49.0)


def test_sync_command_clock_waits_then_plays_every_row_in_dry_run(tmp_path):
    """A serial policy slower than its chunk leaves a pause, but no chunk row
    ages away while the robot is waiting for that policy reply."""
    trace_file = tmp_path / "sync.jsonl"
    client = FakeClient(_server(horizon=5, hz=20.0), latency_s=0.35)
    loop, driver, cam = _loop(
        client, mode="dry_run", prefetch_threshold=0, in_flight=1,
        chunk_clock="commands", trace_file=str(trace_file),
    )
    try:
        stats = loop.run_episode("go", max_steps=40)
    finally:
        cam.stop()
    events = [json.loads(line) for line in trace_file.read_text().splitlines()]
    chunks = [event for event in events if event["type"] == "chunk"]
    played = [event["queued_target"][0] for event in events
              if event["type"] == "tick" and event["queued_target"] is not None]
    assert len(chunks) >= 2 and all(event["skipped"] == 0 for event in chunks)
    assert played[:10] == pytest.approx([0.01, 0.02, 0.03, 0.04, 0.05] * 2)
    assert stats.dropped_rows == 0 and stats.underruns > 0
    assert stats.stopped is None
    assert stats.commands_sent == 0 and driver.commands == []


def test_late_refill_failure_prevents_reusing_connection_for_next_episode(tmp_path):
    class LateFailure(FakeClient):
        closed = False

        def request(self, obs):
            if self.requests:
                time.sleep(0.03)
                raise TimeoutError("late refill failed")
            return super().request(obs)

        def close(self):
            self.closed = True

    client = LateFailure(_server(horizon=4, hz=200))
    client.ready = {"revision": "late-failure-revision"}
    trace = tmp_path / "trace.jsonl"
    loop, driver, cam = _loop(client, prefetch_threshold=4, trace_file=str(trace))
    try:
        with pytest.raises(TimeoutError, match="late refill"):
            loop.run_episode("one tick", 1)
        assert client.closed
    finally:
        cam.stop()
        driver.close()
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert events[-1]["type"] == "episode_end"
    assert events[-1]["summary"]["stopped"] == "TimeoutError: late refill failed"
    assert events[-1]["summary"]["model_version"] == "late-failure-revision"


def test_loop_dry_run_and_stop():
    client = FakeClient(_server(), stop_after=1)
    loop, driver, cam = _loop(client, mode="dry_run", prefetch_threshold=8)
    try:
        stats = loop.run_episode("go", max_steps=100)
    finally:
        cam.stop()
    assert driver.commands == [] and stats.commands_sent == 0
    assert stats.stopped.startswith("gateway stop")


def test_loop_operator_stop():
    client = FakeClient(_server())
    loop, _, cam = _loop(client)
    stop = threading.Event()
    stop.set()
    try:
        assert loop.run_episode("go", max_steps=100, stop=stop).stopped == "operator"
    finally:
        cam.stop()


def test_stop_during_first_inference_holds_before_reply_and_sends_nothing(monkeypatch):
    entered, release, held, stop = (threading.Event() for _ in range(4))

    class WaitingClient(FakeClient):
        def request(self, obs):
            entered.set()
            assert release.wait(5), "test did not release inference"
            return super().request(obs)

    loop, driver, cam = _loop(WaitingClient(_server()), prefetch_threshold=0)
    monkeypatch.setattr(driver, "hold", held.set)
    result = {}
    worker = threading.Thread(target=lambda: result.update(stats=loop.run_episode("go", 100, stop)))
    worker.start()
    try:
        assert entered.wait(2)
        stop.set()
        assert held.wait(1), "hold must not wait for the inference reply"
        assert driver.commands == []
    finally:
        release.set()
        worker.join(3)
        cam.stop()
    assert not worker.is_alive()
    assert result["stats"].stopped == "operator"
    assert result["stats"].commands_sent == 0 and driver.commands == []


@pytest.mark.parametrize("termination", ["operator", "step_limit"])
def test_episode_end_holds_before_pending_refill_cleanup(monkeypatch, termination):
    entered, release, held, stop = (threading.Event() for _ in range(4))

    class WaitingRefill(FakeClient):
        def request(self, obs):
            if obs["seq"] > 1:
                entered.set()
                assert release.wait(5), "test did not release refill"
            return super().request(obs)

    loop, driver, cam = _loop(WaitingRefill(_server(horizon=2)), prefetch_threshold=1)
    monkeypatch.setattr(driver, "hold", held.set)
    result = {}
    steps = 2 if termination == "step_limit" else 100
    worker = threading.Thread(target=lambda: result.update(stats=loop.run_episode("go", steps, stop)))
    worker.start()
    try:
        assert entered.wait(2)
        if termination == "operator":
            stop.set()
        assert held.wait(1), "hold must precede network cleanup on every motion exit"
        count = len(driver.commands)
        assert count > 0
    finally:
        release.set()
        worker.join(3)
        cam.stop()
    assert not worker.is_alive()
    assert len(driver.commands) == count
    assert result["stats"].stopped == ("operator" if termination == "operator" else None)


def test_loop_config_validates_in_flight():
    with pytest.raises(ValueError, match="in_flight"):
        LoopConfig.from_dict({"in_flight": 0})


def test_loop_pipelines_in_flight_requests_to_outpace_latency():
    """100 Hz loop, horizon 10, 60 ms RTT = 6 ticks: one request in flight starves; three do not."""
    server = _server(horizon=10, hz=100.0)
    serial = _loop(FakeClient(server, latency_s=0.06), prefetch_threshold=8)
    piped = _loop(FakeClient(server, latency_s=0.06), prefetch_threshold=8, in_flight=3)
    try:
        serial_stats = serial[0].run_episode("go", 60)
        assert serial_stats.underruns > 5  # single-flight supply ~4 rows per ~6 ticks < 1 row/tick
        piped_stats = piped[0].run_episode("go", 60)
        assert piped_stats.underruns == 0
        assert piped_stats.commands_sent == 60
    finally:
        serial[2].stop()
        piped[2].stop()


def test_loop_serial_prefetch_is_not_held_back_by_fire_spacing():
    """Fire spacing staggers pipelined requests. With nothing in flight the prefetch
    threshold alone decides, so a reply that jitters past one tick still lands
    inside the buffer instead of leaving a gap."""

    class Jittery(FakeClient):
        def request(self, obs):
            self.latency_s = 0.005 if not self.requests else 0.03  # fast first reply, then ~1.5 ticks
            return super().request(obs)

    client = Jittery(_server(horizon=20, hz=50.0))
    loop, driver, cam = _loop(client, prefetch_threshold=5)
    try:
        stats = loop.run_episode("go", max_steps=40)
    finally:
        cam.stop()
    assert stats.underruns == 0
    assert stats.commands_sent == len(driver.commands) == 40


def test_loop_clamps_in_flight_for_serial_clients():
    class Serial(FakeClient):
        supports_pipelining = False

    loop, _, cam = _loop(Serial(_server()), in_flight=3)
    try:
        assert loop.in_flight == 1
    finally:
        cam.stop()


def test_loop_smoothing_eases_toward_the_target():
    client = FakeClient(_server(horizon=10, hz=50.0))
    loop, driver, cam = _loop(client, smoothing=0.5, prefetch_threshold=8)
    try:
        loop.run_episode("go", 8)
        steps = [c.target[0] for c in driver.commands]
        raw = [0.01 * (i + 1) for i in range(len(steps))]  # FakeClient rows start from a zero state
        assert steps[0] == pytest.approx(raw[0])  # the first command passes through
        assert steps[1] == pytest.approx((steps[0] + raw[1]) / 2)  # half-step toward row 2
        assert steps[-1] < raw[-1]  # smoothing lags the raw plan
    finally:
        cam.stop()


class _RunClient:
    """Just enough of PolicyClient for run_robot: one canned joint_pos chunk per request."""

    def __init__(self, server):
        self.server = server
        self.session_id = "s1"
        self.ready = {"revision": "r1"}
        self.last_rtt_ms = 5.0
        self.request_timeout_s = 5.0
        self.results: list[bool | None] = []

    def request(self, obs):
        return {
            "space": "joint_pos",
            "mode": "absolute",
            "actions": {"joint_pos": np.zeros((3, 6), np.float32), "gripper": np.zeros((3, 1), np.float32)},
        }

    def episode_result(self, success):
        self.results.append(success)

    def close(self):
        pass


class _HomeRecorder(MockDriver):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.events: list[str] = []

    def home(self):
        self.events.append("home")

    def command(self, cmd):
        self.events.append("command")
        super().command(cmd)


def _run(monkeypatch, *, home_first: bool, mode: str, max_steps: int = 3):
    from vla_maas_robot import robotctl

    cfg = load_robot_config(ROBOTS / "mock.yaml")
    driver = _HomeRecorder(dof=6)
    client = _RunClient(_server(horizon=3, hz=50.0))
    camera = make_camera({"kind": "mock", "width": 64, "height": 48})
    camera.start()
    monkeypatch.setattr(robotctl, "_open", lambda cfg, stack: (driver, {"front": camera}, {}))
    monkeypatch.setattr(robotctl, "_connect", lambda cfg, adapter, stack: client)
    lines: list[str] = []
    try:
        rc = robotctl.run_robot(
            cfg, mode=mode, instruction="go", max_steps=max_steps,
            stop=threading.Event(), out=lines.append, home_first=home_first,
        )
    finally:
        camera.stop()
    return rc, driver, lines


def test_run_robot_home_first_homes_before_every_command(monkeypatch):
    rc, driver, lines = _run(monkeypatch, home_first=True, mode="live")
    assert rc == 0, lines
    assert driver.events[0] == "home"  # the arm reaches home before the first command
    assert driver.events[1:] and all(e == "command" for e in driver.events[1:])


def test_run_robot_refuses_home_first_in_dry_run(monkeypatch):
    rc, driver, lines = _run(monkeypatch, home_first=True, mode="dry_run")
    assert rc == 1 and driver.events == []  # dry_run never moves the arm, not even homing
    assert "refused" in lines[0]


@pytest.mark.parametrize("mode,home_first", [("slow", False), ("slow", True), ("dry_run", False)])
def test_startup_runs_once_before_inference_and_never_in_dry_run(monkeypatch, mode, home_first):
    events = []
    original_request = _RunClient.request

    def startup(self, stop):
        events.append("startup")
        return True

    def request(self, obs):
        events.append("request")
        return original_request(self, obs)

    monkeypatch.setattr(_HomeRecorder, "prepare_run", startup)
    monkeypatch.setattr(_RunClient, "request", request)
    rc, _, _ = _run(monkeypatch, home_first=home_first, mode=mode, max_steps=1)
    assert rc == 0 and "request" in events
    if mode == "dry_run":
        assert "startup" not in events
    else:
        assert events[0] == "startup" and events.count("startup") == 1


def test_cancelled_startup_does_not_request_model(monkeypatch):
    monkeypatch.setattr(_HomeRecorder, "prepare_run", lambda self, stop: False)
    monkeypatch.setattr(_RunClient, "request", lambda *args: pytest.fail("inference after cancelled startup"))
    rc, driver, lines = _run(monkeypatch, home_first=False, mode="slow")
    assert rc == 0 and driver.commands == [] and "startup stopped" in lines[-1]


def test_home_preflight_precedes_startup(monkeypatch):
    def invalid(self):
        raise ValueError("home missing")

    monkeypatch.setattr(_HomeRecorder, "validate_home", invalid)
    monkeypatch.setattr(_HomeRecorder, "prepare_run", lambda *args: pytest.fail("startup before home validation"))
    with pytest.raises(ValueError, match="home missing"):
        _run(monkeypatch, home_first=True, mode="slow")

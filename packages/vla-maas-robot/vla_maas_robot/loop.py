# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright contributors to the vLLM-Omni project
"""Fixed-rate control loop over remote action chunks.

Each tick reads the robot, sends one command and, when few actions remain,
asks the gateway for the next chunk on a background thread. Chunks are
aligned to ticks: row ``i`` of a chunk is the target for ``obs_tick + i``, so
the rows that elapsed while the request was in flight are dropped instead of
replayed. ``chunk_clock: commands`` limits the dropped rows to those actually
executed, so waiting for a refill does not advance the trajectory. Optional
chunk blending carries the old motion into the new plan; an episode-start
ramp blends from the measured pose before safety filtering.
"""

from __future__ import annotations

import collections
import json
import math
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import numpy as np
from vla_maas_protocol import geometry as geo

from vla_maas_robot.adapter import RobotAdapter
from vla_maas_robot.cameras import Camera
from vla_maas_robot.client import PolicyClient
from vla_maas_robot.driver import Command, RobotDriver
from vla_maas_robot.image_history import ImageHistory
from vla_maas_robot.pacing import RefillPacer
from vla_maas_robot.retime import retime_bimanual_chunk
from vla_maas_robot.safety import SafetyError, SafetyFilter
from vla_maas_robot.sensors import Sensor


@dataclass
class LoopConfig:
    control_hz: float | None = None  # None = the model's control_hz from the handshake
    execute_steps: int | None = None  # use at most this many rows of each chunk
    prefetch_threshold: int = 10  # request the next chunk when this many rows remain
    in_flight: int = 1  # concurrent policy requests; >1 pipelines chunks to outpace a long RTT
    blend: str = "none"  # none | linear
    blend_steps: int = 5
    chunk_clock: str = "ticks"  # commands: don't skip rows while the arm waits for a refill
    retime_bimanual_eef: bool = False  # strict sync: insert rows instead of clipping away pose endpoints
    ramp_s: float = 0.0  # episode-start blend from the measured pose; 0 disables it
    ramp_max_rad_s: float = 0.5
    smoothing: float = 1.0  # per-tick EMA weight of the new target (1 = off, 0.5 = half-step)
    jpeg_quality: int | None = None  # set (e.g. 90) to send JPEG over slow links
    max_frame_skew_ms: float = 50.0  # warn when a camera frame is older than the state by this much
    trace_file: str | None = None  # JSONL observations, returned chunks and per-tick commands; no images
    send_execution: bool = False  # include the last sent joint target in obs.extra.execution
    refill_policy: str = "threshold"  # threshold | adaptive (native Dream scheduling)
    execution_horizon: int = 30
    sync_above_ms: float = 900.0

    @classmethod
    def from_dict(cls, d: dict | None) -> LoopConfig:
        d = dict(d or {})
        unknown = set(d) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown control keys: {sorted(unknown)}")
        cfg = cls(**d)
        if cfg.refill_policy not in ("threshold", "adaptive"):
            raise ValueError("refill_policy must be threshold or adaptive")
        if cfg.execution_horizon < 1 or cfg.sync_above_ms <= 0:
            raise ValueError("execution_horizon and sync_above_ms must be positive")
        if cfg.refill_policy == "adaptive" and cfg.in_flight != 1:
            raise ValueError("adaptive refill requires in_flight: 1")
        if cfg.blend not in ("none", "linear"):
            raise ValueError(f"blend must be none or linear, got {cfg.blend!r}")
        if cfg.chunk_clock not in ("ticks", "commands"):
            raise ValueError(f"chunk_clock must be ticks or commands, got {cfg.chunk_clock!r}")
        if cfg.ramp_s < 0 or cfg.ramp_max_rad_s <= 0:
            raise ValueError("ramp_s must be nonnegative and ramp_max_rad_s positive")
        if not 0.0 < cfg.smoothing <= 1.0:
            raise ValueError(f"smoothing must be in (0, 1], got {cfg.smoothing!r}")
        if cfg.in_flight < 1:
            raise ValueError(f"in_flight must be at least 1, got {cfg.in_flight}")
        cfg.validate_retime()
        return cfg

    def validate_retime(self) -> None:
        if not isinstance(self.retime_bimanual_eef, bool):
            raise ValueError("retime_bimanual_eef must be a boolean")
        if self.retime_bimanual_eef and (
            self.refill_policy != "threshold" or self.prefetch_threshold != 0 or self.in_flight != 1
            or self.chunk_clock != "commands" or self.blend != "none" or self.ramp_s != 0 or self.smoothing != 1
        ):
            raise ValueError("retime_bimanual_eef requires strict sync: threshold refill, prefetch_threshold=0, "
                             "in_flight=1, chunk_clock=commands, blend=none, ramp_s=0, smoothing=1")


def _blend(old: Command, new: Command, w: float) -> Command:
    a, b = np.asarray(old.target), np.asarray(new.target)
    if new.mode == "bimanual_eef_pose":
        parts = []
        for start in (0, 7):
            parts.extend(((1 - w) * a[start : start + 3] + w * b[start : start + 3],
                          geo.quat_slerp(a[start + 3 : start + 7], b[start + 3 : start + 7], w)))
        target = np.concatenate(parts)
    elif new.mode == "eef_pose":
        q = geo.quat_normalize((1 - w) * a[3:7] + w * (b[3:7] if np.dot(a[3:7], b[3:7]) >= 0 else -b[3:7]))
        target = np.concatenate(((1 - w) * a[:3] + w * b[:3], q))
    else:
        target = (1 - w) * a + w * b
    gripper = new.gripper if old.gripper is None or new.gripper is None else (1 - w) * old.gripper + w * new.gripper
    # Blend the arms only. The new row owns its absolute navigation target.
    return replace(new, target=target, gripper=gripper)


class ChunkQueue:
    """Rows stamped with absolute ticks. A new chunk supersedes only the future it
    covers (``tick >= obs_tick``); rows before that stay queued, so pipelined chunks
    merge instead of cannibalizing each other's unexecuted rows."""

    def __init__(self, blend_steps: int = 0) -> None:
        self.blend_steps = blend_steps
        self._rows: collections.deque[tuple[int, Command]] = collections.deque()

    def __len__(self) -> int:
        return len(self._rows)

    def clear(self) -> None:
        self._rows.clear()

    def install(self, chunk: list[Command], obs_tick: int, now_tick: int) -> int:
        """Merge ``chunk`` (row ``i`` is the target for ``obs_tick + i``); returns rows dropped as elapsed."""
        elapsed = max(0, min(now_tick - obs_tick, len(chunk)))
        fresh = [(obs_tick + i, cmd) for i, cmd in enumerate(chunk)][elapsed:]
        kept = [row for row in self._rows if row[0] < obs_tick]  # earlier future this chunk does not cover
        for i in range(min(self.blend_steps, len(kept), len(fresh))):
            k, old = kept[-self.blend_steps + i]
            tick, new = fresh[i]
            if old.mode == new.mode:
                fresh[i] = (tick, _blend(old, new, (i + 1) / (self.blend_steps + 1)))
        self._rows = collections.deque(kept + fresh)
        return elapsed

    def pop(self, at_tick: int) -> Command | None:
        if self._rows and self._rows[0][0] <= at_tick:
            return self._rows.popleft()[1]
        return None


@dataclass
class EpisodeStats:
    episode_id: str
    ticks: int = 0
    commands_sent: int = 0
    late_ticks: int = 0
    underruns: int = 0
    holds: int = 0
    inferences: int = 0
    dropped_rows: int = 0
    rtt_ms: list[float] = field(default_factory=list)
    server_ms: list[float] = field(default_factory=list)
    frame_skew_warnings: int = 0
    stopped: str | None = None  # why the episode ended early
    model_version: str | None = None  # revision from this episode's actual handshake

    def summary(self) -> dict:
        def pct(xs: list[float], q: float) -> float | None:
            return round(float(np.percentile(xs, q)), 1) if xs else None

        net = [r - s for r, s in zip(self.rtt_ms, self.server_ms)]
        return {
            "episode_id": self.episode_id,
            "model_version": self.model_version,
            "ticks": self.ticks,
            "commands_sent": self.commands_sent,
            "inferences": self.inferences,
            "late_tick_pct": round(100 * self.late_ticks / max(self.ticks, 1), 2),
            "underruns": self.underruns,
            "holds": self.holds,
            "dropped_rows": self.dropped_rows,
            "rtt_p50_ms": pct(self.rtt_ms, 50),
            "rtt_p99_ms": pct(self.rtt_ms, 99),
            "server_p50_ms": pct(self.server_ms, 50),
            "network_p50_ms": pct(net, 50),
            "frame_skew_warnings": self.frame_skew_warnings,
            "stopped": self.stopped,
        }


class ControlLoop:
    def __init__(
        self,
        driver: RobotDriver,
        cameras: dict[str, Camera],
        adapter: RobotAdapter,
        safety: SafetyFilter,
        client: PolicyClient,
        cfg: LoopConfig,
        log: Callable[[str], None] = print,
        sensors: dict[str, Sensor] | None = None,
    ) -> None:
        self.driver, self.cameras, self.adapter = driver, cameras, adapter
        self.sensors = dict(sensors or {})
        self.safety, self.client, self.cfg, self.log = safety, client, cfg, log
        self.safety.joint_target_limiter = getattr(driver, "joint_target_limiter", None)
        provides = client.server.provides if client.server else None
        cfg.validate_retime()
        if cfg.retime_bimanual_eef and provides is not None and "base_pose" in provides.fields:
            raise ValueError("retime_bimanual_eef cannot insert rows for base_pose actions")
        if cfg.retime_bimanual_eef and (
            not driver.spec.has_bimanual_eef_pose or provides is None or provides.space != "bimanual_eef_pose"
        ):
            raise ValueError("retime_bimanual_eef requires a bimanual_eef_pose driver and model")
        self.control_hz = cfg.control_hz or (provides.control_hz if provides else 10.0)
        self.queue = ChunkQueue(cfg.blend_steps if cfg.blend == "linear" else 0)
        self.pacer = (
            RefillPacer(self.control_hz, cfg.execution_horizon, cfg.sync_above_ms)
            if cfg.refill_policy == "adaptive" else None
        )
        self._seq = 0
        # The standard /act session is one websocket in strict request/response: the
        # gateway answers one observation at a time, so concurrent requests only race
        # on the socket. Pipelining needs a client that says it can serve them.
        self.in_flight = cfg.in_flight
        if self.in_flight > 1 and not getattr(client, "supports_pipelining", False):
            self.log("in_flight > 1 needs a pipelining client; clamping to 1")
            self.in_flight = 1

    def _frames(self, stats: EpisodeStats, state_t: float) -> dict:
        roles = self.adapter.server.requires.images if self.adapter.server else self.cameras
        frames = {role: cam.read() for role, cam in self.cameras.items() if role in roles}
        if any((state_t - t) * 1e3 > self.cfg.max_frame_skew_ms for t, _ in frames.values()):
            stats.frame_skew_warnings += 1
        return frames

    def run_episode(
        self,
        instruction: str,
        max_steps: int,
        stop: threading.Event | None = None,
        task_id: str | None = None,
        subtask_id: str | None = None,
    ) -> EpisodeStats:
        stats = EpisodeStats(episode_id=str(uuid.uuid4()),
                             model_version=(getattr(self.client, "ready", None) or {}).get("revision"))
        stop = stop or threading.Event()
        period = 1.0 / self.control_hz
        self.queue.clear()
        self.safety.reset()
        inflight: list[dict] = []  # {"tick", "thread", "out"} in fire order
        done: list[dict] = []
        last_command_at = time.monotonic()
        last_sent: Command | None = None  # the last command actually sent, for EMA smoothing
        last_commanded: Command | None = None  # persists through holds, for backend chunk takeover
        primed = False
        last_fire = -(1 << 30)
        fire_spacing = 1  # ticks between fires; learned from RTT so chunk coverage stays contiguous
        commanded_rows = 0
        installed_rows = 0
        pacer = self.pacer
        ramp_origin: Command | None = None
        ramp_tick = 0
        ramp_ticks = 0
        active_chunk = None
        trace = None
        pending_error = None
        history = ImageHistory(
            self.cameras,
            self.adapter.server.requires.image_history if self.adapter.server else {},
            lambda role, image: self.adapter.encode_image(role, image, self.cfg.jpeg_quality),
        )

        def record(kind: str, **values) -> None:
            if trace is not None:
                row = {"type": kind, "episode_id": stats.episode_id, "t": time.monotonic(), **values}
                if task_id is not None:
                    row["task_id"] = task_id
                if subtask_id is not None:
                    row["subtask_id"] = subtask_id
                trace.write(json.dumps(row, default=lambda value: value.tolist()) + "\n")

        def fetch(obs: dict, obs_tick: int, out: dict) -> None:
            try:
                reply = self.client.request(obs)
                out.update(reply=reply, rtt=self.client.last_rtt_ms)
            except BaseException as exc:  # handled on the control thread
                out.update(error=exc)

        def maybe_fire(tick: int, state) -> None:
            """One new request per call, spacing- and queue-gated (see the loop body)."""
            nonlocal last_fire
            # Spacing only staggers a pipelined fire behind one already in flight; with
            # nothing in flight the prefetch threshold alone decides, so its rows of
            # buffer absorb RTT jitter instead of the fire waiting for the last row.
            if (
                not stop.is_set()
                and (not inflight or tick - last_fire >= fire_spacing)
                and len(inflight) < self.in_flight
                and (pacer.due(installed_rows - len(self.queue), len(self.queue))
                     if self.cfg.refill_policy == "adaptive" else len(self.queue) <= self.cfg.prefetch_threshold)
            ):
                self._seq += 1
                obs = self.adapter.build_obs(
                    state,
                    self._frames(stats, state.t),
                    seq=self._seq,
                    instruction=instruction,
                    episode_id=stats.episode_id,
                    jpeg_quality=self.cfg.jpeg_quality,
                    sensors={name: sensor.read() for name, sensor in self.sensors.items()},
                    task_id=task_id,
                    subtask_id=subtask_id,
                )
                if history.requirements:
                    obs["image_history"] = history.snapshot()
                if self.cfg.send_execution:
                    obs["extra"] = {"execution": {
                        "joint_pos": None if last_commanded is None else last_commanded.target.copy(),
                        "remaining": len(self.queue),
                    }}
                record("observation", tick=tick, seq=obs["seq"], observation_t=obs["t"], state=obs["state"],
                       pacing_mode=pacer.mode if self.cfg.refill_policy == "adaptive" else "threshold",
                       executed=installed_rows - len(self.queue), remaining=len(self.queue), history_timestamps={
                    role: [entry["t"] for entry in window] for role, window in obs.get("image_history", {}).items()
                })
                out: dict = {}
                thread = threading.Thread(target=fetch, args=(obs, tick, out), daemon=True)
                inflight.append({"tick": tick, "seq": obs["seq"], "observation_t": obs["t"],
                                 "commanded_rows": commanded_rows, "thread": thread, "out": out})
                thread.start()
                last_fire = tick

        try:
            if self.cfg.trace_file:
                trace = open(self.cfg.trace_file, "a", buffering=1)
                record(
                    "episode_start", wall_time=time.time(), instruction=instruction,
                    mode=self.safety.mode, control=self.cfg.__dict__,
                )
            history.start()
            for tick in range(max_steps):
                if stop.is_set():
                    stats.stopped = "operator"
                    break
                tick_start = time.monotonic()
                state = self.driver.read_state()
                self.safety.check_state(state)
                # At most one new request per call keeps observations distinct; with
                # in_flight > 1 several are pipelined and installed in observation
                # order below, so the queue never rewinds to an older plan. The
                # spacing staggers fires so each chunk's surviving coverage
                # (horizon - RTT rows) abuts the previous instead of clumping.
                maybe_fire(tick, state)
                if not primed and not len(self.queue) and inflight:
                    # Wait for the first chunk without hiding an operator stop
                    # behind a slow network request.
                    first = inflight[0]["thread"]
                    while first.is_alive() and not stop.is_set():
                        first.join(timeout=0.05)
                if stop.is_set():
                    stats.stopped = "operator"
                    break
                still: list[dict] = []
                for entry in inflight:
                    if entry["thread"].is_alive():
                        still.append(entry)
                    else:
                        entry["thread"].join()
                        done.append(entry)
                inflight = still
                gateway_stop = False
                for entry in sorted(done, key=lambda e: e["tick"]):
                    out = entry["out"]
                    if "error" in out:
                        raise out["error"]
                    reply = out["reply"]
                    if reply.get("type") == "stop":
                        stats.stopped = f"gateway stop: {reply.get('reason', '')}"
                        gateway_stop = True
                        break
                    stats.inferences += 1
                    stats.rtt_ms.append(out["rtt"])
                    policy_extra = reply.get("extra", {}) if self.cfg.send_execution or pacer is not None else {}
                    policy_rtt_ms = policy_extra.get("policy_rtt_ms", out["rtt"])
                    if pacer is not None:
                        previous_mode = pacer.mode
                        pacer.record(policy_rtt_ms / 1000)
                        if pacer.mode != previous_mode:
                            self.log(
                                f"refill -> {pacer.mode} "
                                f"(median policy RTT {np.median(pacer.recent) * 1000:.0f} ms)"
                            )
                    if reply.get("server_ms") is not None:
                        stats.server_ms.append(float(reply["server_ms"]))
                    chunk = self.adapter.to_commands(reply)
                    if self.cfg.execute_steps:
                        chunk = chunk[: self.cfg.execute_steps]
                    source_rows = len(chunk)
                    if self.cfg.retime_bimanual_eef:
                        # The observation used for inference may be old. Start
                        # the new reference path from feedback at reply receipt.
                        state = self.driver.read_state()
                        self.safety.check_state(state)
                        scale = self.safety.cfg.slow_scale if self.safety.mode == "slow" else 1.0
                        chunk = retime_bimanual_chunk(
                            chunk, state.bimanual_eef_pose, state.gripper,
                            position_step_m=self.safety.cfg.max_eef_step_m * scale,
                            rotation_step_rad=self.safety.cfg.max_eef_angle_rad * scale,
                            gripper_step=self.safety.cfg.max_gripper_step_normalized
                            * abs(self.driver.spec.gripper_range[1] - self.driver.spec.gripper_range[0]) * scale,
                        )
                        self.safety.reset()
                        last_sent = None
                    # A chunk spends rtt ticks in flight and its elapsed rows are dropped,
                    # so spacing fires one tick tighter than the surviving span keeps
                    # coverage contiguous with a small buffer for RTT jitter.
                    fresh_span = len(chunk) - int(out["rtt"] * self.control_hz / 1e3)
                    fire_spacing = max(1, fresh_span - 1)
                    now_tick = tick if primed else entry["tick"]
                    obs_tick = entry["tick"]
                    executed = commanded_rows - entry["commanded_rows"]
                    due = round((time.monotonic() - entry["observation_t"]) * self.control_hz)
                    if self.cfg.refill_policy == "adaptive":
                        skipped = min(executed, due)
                        if skipped >= len(chunk):
                            record("chunk_discarded", tick=tick, seq=entry["seq"], reason="horizon_past",
                                   executed_since_obs=executed, due_rows=due)
                            continue
                        now_tick, obs_tick = tick, tick - skipped
                    elif self.cfg.chunk_clock == "commands":
                        now_tick = tick
                        skipped = min(tick - obs_tick, commanded_rows - entry["commanded_rows"])
                        obs_tick = tick - skipped
                    dropped = self.queue.install(chunk, obs_tick, now_tick)
                    installed_rows = len(self.queue)
                    stats.dropped_rows += dropped
                    record("chunk", tick=tick, seq=entry["seq"], observation_tick=entry["tick"], skipped=dropped,
                           rtt_ms=out["rtt"], policy_rtt_ms=policy_rtt_ms,
                           pacing_mode=pacer.mode if self.cfg.refill_policy == "adaptive" else "threshold",
                           executed_since_obs=executed, due_rows=due,
                           source_rows=source_rows, queued_rows=len(chunk),
                           retimed_rows=len(chunk) if self.cfg.retime_bimanual_eef else None,
                           backend_takeover_rows=policy_extra.get("takeover_rows"), actions=reply["actions"])
                    if dropped < len(chunk):
                        active_chunk = entry["seq"]
                    primed = True
                done = []
                if gateway_stop:
                    break
                maybe_fire(tick, state)  # refire on the install tick itself, not the next one
                cmd = self.queue.pop(tick)
                queued, safe = cmd, None
                if cmd is None:
                    stats.underruns += 1
                    if (time.monotonic() - last_command_at) * 1e3 > self.safety.cfg.stale_ms:
                        self.driver.hold()
                        self.safety.reset()
                        last_sent = None  # resume from the arm's actual state after a hold
                        stats.holds += 1
                        record("hold", tick=tick)
                        last_command_at = time.monotonic()
                else:
                    if self.cfg.ramp_s and cmd.mode == "joint_pos":
                        if ramp_origin is None:
                            ramp_origin = Command(cmd.mode, state.joint_pos.copy(), state.gripper)
                            duration = max(
                                self.cfg.ramp_s,
                                float(np.max(np.abs(cmd.target - state.joint_pos))) / self.cfg.ramp_max_rad_s,
                            )
                            ramp_ticks = math.ceil(duration * self.control_hz)
                            ramp_tick = 0
                        ramp_tick += 1
                        if ramp_tick < ramp_ticks:
                            cmd = _blend(ramp_origin, cmd, ramp_tick / ramp_ticks)
                    safe = self.safety.filter(cmd, state)
                    if self.safety.sends:
                        # EMA smoothing: step only part of the way to each new target, the
                        # realarm equivalent of interpolating toward it inside the tick.
                        if last_sent is not None and last_sent.mode == safe.mode and self.cfg.smoothing < 1.0:
                            safe = _blend(last_sent, safe, self.cfg.smoothing)
                        if stop.is_set():
                            stats.stopped = "operator"
                            break
                        self.driver.command(safe)
                        last_sent = safe
                        last_commanded = safe
                        stats.commands_sent += 1
                    commanded_rows += 1
                    last_command_at = time.monotonic()
                record(
                    "tick", tick=tick, state_t=state.t, chunk_seq=active_chunk,
                    joint_pos=state.joint_pos, measured_gripper=state.gripper,
                    measured_bimanual_eef_pose=state.bimanual_eef_pose,
                    measured_base_pose=state.base_pose,
                    driver=self.driver.trace_state() if trace is not None else {},
                    queued_target=None if queued is None else queued.target,
                    queued_gripper=None if queued is None else queued.gripper,
                    ramped_target=None if cmd is None else cmd.target,
                    ramped_gripper=None if cmd is None else cmd.gripper,
                    filtered_target=None if safe is None else safe.target,
                    filtered_gripper=None if safe is None else safe.gripper,
                    filtered_base_pose=None if safe is None else safe.base_pose,
                    retime={} if queued is None else {
                        key.removeprefix("retime_"): value for key, value in queued.meta.items()
                        if key.startswith("retime_")
                    },
                    clamped=[] if safe is None else safe.meta.get("clamped", []),
                )
                stats.ticks += 1
                elapsed = time.monotonic() - tick_start
                if elapsed > period:
                    stats.late_ticks += 1
                else:
                    time.sleep(period - elapsed)
        except SafetyError as exc:
            stats.stopped = f"safety: {exc}"
        except BaseException as exc:
            stats.stopped = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            # Stop target execution before waiting for camera/network cleanup.
            # Also hold on a normal step limit: the driver may still be
            # interpolating the last submitted row.
            try:
                if self.safety.sends or stats.stopped:
                    self.driver.hold()
            finally:
                history.close()
                for entry in inflight:
                    entry["thread"].join(timeout=self.client.request_timeout_s)
                    if entry["thread"].is_alive():
                        pending_error = TimeoutError("policy request did not finish before the episode boundary")
                    elif entry["out"].get("error") is not None:
                        pending_error = entry["out"]["error"]
                if pending_error is not None:
                    stats.stopped = f"{type(pending_error).__name__}: {pending_error}"
                    self.client.close()
                if trace is not None:
                    record("episode_end", summary=stats.summary())
                    trace.close()
        if pending_error is not None:
            raise pending_error
        if stats.stopped:
            self.log(f"episode stopped: {stats.stopped}")
        return stats

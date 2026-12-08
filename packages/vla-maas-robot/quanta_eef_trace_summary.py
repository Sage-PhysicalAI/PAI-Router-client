# SPDX-License-Identifier: MIT
"""Aggregate a Quanta EEF control trace without opening a robot connection.

Usage: python3 packages/vla-maas-robot/quanta_eef_trace_summary.py TRACE.jsonl

Only counts, timing, and queued-target-to-filtered-target differences are
printed. This is a software queue audit, not a measurement of robot tracking.
The input trace itself contains poses, joints, and the instruction: keep it
local unless its contents have been reviewed.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any


def _number(value: Any, label: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{label} must be a finite number")
    return result


def _vector(value: Any, width: int, label: str) -> list[float]:
    if not isinstance(value, list) or len(value) != width:
        raise ValueError(f"{label} must contain {width} numbers")
    return [_number(item, label) for item in value]


def _percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100
    low = math.floor(position)
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[min(low + 1, len(ordered) - 1)] * fraction


def _distribution(values: list[float]) -> dict[str, float | int] | None:
    if not values:
        return None
    return {
        "count": len(values),
        "p50": round(_percentile(values, 50), 6),
        "p95": round(_percentile(values, 95), 6),
        "max": round(max(values), 6),
    }


def _quaternion_angle(a: list[float], b: list[float]) -> float:
    a_norm = math.sqrt(sum(item * item for item in a))
    b_norm = math.sqrt(sum(item * item for item in b))
    if a_norm < 1e-12 or b_norm < 1e-12:
        raise ValueError("trace has a zero-norm pose quaternion")
    dot = abs(sum(x * y for x, y in zip(a, b)) / (a_norm * b_norm))
    return 2 * math.acos(min(1.0, max(0.0, dot)))


class _Episode:
    def __init__(self, index: int) -> None:
        self.index = index
        self.mode: str | None = None
        self.chunk_clock: str | None = None
        self.observations: dict[int, float] = {}
        self.first_action_for: set[int] = set()
        self.first_action_delay_ms: list[float] = []
        self.chunk_rtt_ms: list[float] = []
        self.skipped: list[int] = []
        self.discarded_chunks = 0
        self.ticks = 0
        self.available_rows = 0
        self.filtered_rows = 0
        self.retime_enabled = False
        self.source_rows = 0
        self.queued_rows = 0
        self.source_endpoints_consumed = 0
        self.underruns = 0
        self.holds = 0
        self.clamped_rows = 0
        self.clamp_reasons: Counter[str] = Counter()
        self.position_mm: dict[str, list[float]] = {side: [] for side in ("left", "right")}
        self.rotation_rad: dict[str, list[float]] = {side: [] for side in ("left", "right")}
        self.gripper_raw: dict[str, list[float]] = {side: [] for side in ("left", "right")}
        self.complete = False
        self.commands_sent: int | None = None
        self.stopped: bool | None = None

    def accept(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "episode_start":
            self.mode = event.get("mode")
            control = event.get("control") or {}
            self.chunk_clock = control.get("chunk_clock")
            self.retime_enabled = bool(control.get("retime_bimanual_eef", False))
        elif kind == "observation":
            self.observations[int(event["seq"])] = _number(event["t"], "observation timestamp")
        elif kind == "chunk":
            skipped = int(event["skipped"])
            if skipped < 0:
                raise ValueError("chunk skipped count must be nonnegative")
            self.skipped.append(skipped)
            self.chunk_rtt_ms.append(_number(event["rtt_ms"], "chunk RTT"))
            self.source_rows += int(event.get("source_rows", 0))
            self.queued_rows += int(event.get("queued_rows", 0))
        elif kind == "chunk_discarded":
            self.discarded_chunks += 1
        elif kind == "hold":
            self.holds += 1
        elif kind == "tick":
            self._tick(event)
        elif kind == "episode_end":
            self.complete = True
            summary = event.get("summary") or {}
            if "commands_sent" in summary:
                self.commands_sent = int(summary["commands_sent"])
            self.stopped = summary.get("stopped") is not None

    def _tick(self, event: dict) -> None:
        self.ticks += 1
        queued = event.get("queued_target")
        if queued is None:
            self.underruns += 1
            return
        self.available_rows += 1
        if (event.get("retime") or {}).get("fraction") == 1.0:
            self.source_endpoints_consumed += 1
        seq = event.get("chunk_seq")
        if seq is not None:
            seq = int(seq)
            if seq in self.observations and seq not in self.first_action_for:
                delay = 1000 * (_number(event["t"], "tick timestamp") - self.observations[seq])
                if delay < 0:
                    raise ValueError("first queued target precedes its observation")
                self.first_action_delay_ms.append(delay)
                self.first_action_for.add(seq)
        filtered = event.get("filtered_target")
        if filtered is None:
            return  # never treat an unfiltered row as a zero-error row
        queued = _vector(queued, 14, "queued bimanual pose")
        filtered = _vector(filtered, 14, "filtered bimanual pose")
        self.filtered_rows += 1
        for side, offset in (("left", 0), ("right", 7)):
            self.position_mm[side].append(
                1000 * math.dist(queued[offset : offset + 3], filtered[offset : offset + 3])
            )
            self.rotation_rad[side].append(_quaternion_angle(
                queued[offset + 3 : offset + 7], filtered[offset + 3 : offset + 7]
            ))
        before_grip, after_grip = event.get("queued_gripper"), event.get("filtered_gripper")
        if before_grip is not None and after_grip is not None:
            before_grip = _vector(before_grip, 2, "queued gripper")
            after_grip = _vector(after_grip, 2, "filtered gripper")
            for i, side in enumerate(("left", "right")):
                self.gripper_raw[side].append(abs(before_grip[i] - after_grip[i]))
        reasons = event.get("clamped") or []
        if not isinstance(reasons, list):
            raise ValueError("clamped reasons must be a list")
        if reasons:
            self.clamped_rows += 1
            for reason in reasons:
                if not isinstance(reason, str):
                    raise ValueError("clamped reason must be a string")
                self.clamp_reasons[reason] += 1

    def report(self) -> dict:
        return {
            "episode": self.index,
            "complete": self.complete,
            "mode": self.mode,
            "chunk_clock": self.chunk_clock,
            "ticks": self.ticks,
            "available_rows": self.available_rows,
            "filtered_rows": self.filtered_rows,
            "retiming": {"enabled": self.retime_enabled,
                         "source_rows_received": self.source_rows if self.retime_enabled else None,
                         "queued_rows_received": self.queued_rows if self.retime_enabled else None,
                         "source_endpoints_consumed": self.source_endpoints_consumed if self.retime_enabled else None},
            "underruns": self.underruns,
            "holds": self.holds,
            "chunks": len(self.skipped),
            "discarded_chunks": self.discarded_chunks,
            "skipped_rows": {"total": sum(self.skipped), "per_chunk": _distribution(self.skipped)},
            "chunk_rtt_ms": _distribution(self.chunk_rtt_ms),
            "observation_to_first_queued_target_ms": _distribution(self.first_action_delay_ms),
            "clamped_rows": self.clamped_rows,
            "clamp_reasons": dict(sorted(self.clamp_reasons.items())),
            "queued_to_filtered_position_mm": {
                side: _distribution(self.position_mm[side]) for side in ("left", "right")
            },
            "queued_to_filtered_rotation_rad": {
                side: _distribution(self.rotation_rad[side]) for side in ("left", "right")
            },
            "queued_to_filtered_gripper_raw": {
                side: _distribution(self.gripper_raw[side]) for side in ("left", "right")
            },
            "commands_sent": self.commands_sent,
            "stopped": self.stopped,
        }


def summarize_trace(path: str | Path) -> list[dict]:
    """Return aggregate metrics for every episode appended to a JSONL trace."""
    episodes: dict[str, _Episode] = {}
    with Path(path).open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"trace line {line_number} is not valid JSON") from exc
            if not isinstance(event, dict) or not isinstance(event.get("episode_id"), str):
                raise ValueError(f"trace line {line_number} lacks an episode id")
            episode_id = event["episode_id"]
            if episode_id not in episodes:
                episodes[episode_id] = _Episode(len(episodes) + 1)
            try:
                episodes[episode_id].accept(event)
            except (KeyError, TypeError, ValueError) as exc:
                # Never echo a malformed field: the trace can contain an
                # instruction, poses, and other private observation data.
                raise ValueError(f"invalid trace data on line {line_number}") from exc
    if not episodes:
        raise ValueError("trace has no episodes")
    return [episode.report() for episode in episodes.values()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="ControlLoop JSONL trace (contains raw poses; keep the file local)")
    args = parser.parse_args(argv)
    try:
        report = summarize_trace(args.trace)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"trace summary failed: {exc}\n")
    print(json.dumps({"episodes": report}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

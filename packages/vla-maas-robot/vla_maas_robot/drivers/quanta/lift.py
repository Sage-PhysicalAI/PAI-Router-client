# SPDX-License-Identifier: MIT
"""A bounded, cancellable lift move using an already-owned Quanta SDK session.

This module never connects to the robot or changes its controller mode. Its
caller must opt into motion and supply the SDK/session used for that motion.
Positions are the lift actuator's metres, not an end-effector frame's z value.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)
LIFT_RANGE_M = (0.0, 0.78)
MAX_SPEED_M_S = 0.05
TRACKING_TOLERANCE_M = 0.04
POSITION_TOLERANCE_M = 0.005
SETTLE_S = 0.5
SETTLE_TIMEOUT_S = 15.0


def read_lift_position(sdk) -> float:
    """Read and validate the native lift position without issuing a target."""
    reply = sdk.call("LiftController", "GetLiftPosition", "xr.sdk.LiftPosition", timeout=0.5)
    height = float(reply.position)
    if not math.isfinite(height) or not LIFT_RANGE_M[0] <= height <= LIFT_RANGE_M[1]:
        raise RuntimeError(f"Quanta lift feedback outside {LIFT_RANGE_M} metres: {height}")
    return height


def _set_lift_position(sdk, height: float) -> None:
    sdk.execute("LiftController", "SetLiftPosition", sdk.message("xr.sdk.LiftPosition", position=height))


def move_lift(
    sdk,
    session,
    target_m: float,
    stop: threading.Event,
    *,
    speed_m_s: float = 0.02,
    step_s: float = 0.05,
    timeout_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    wait: Callable[[float], bool] | None = None,
) -> bool:
    """Move at bounded target increments, then require 0.5 s within 5 mm.

    Return True on measured arrival, False on cancellation, and raise on
    feedback/SDK errors or timeout. ``wait`` defaults to ``stop.wait``; the
    injected clock/wait pair permits CPU-only deterministic tests.

    Each write is followed by a full ``step_s`` wait. Slow SDK calls never
    cause catch-up jumps. Following a cancelled or failed attempted move,
    make one best-effort hold at a freshly measured lift position. A failed
    hold is logged and does not hide the original error/cancellation.
    """
    if not math.isfinite(target_m) or not LIFT_RANGE_M[0] <= target_m <= LIFT_RANGE_M[1]:
        raise ValueError(f"target_m must be within {LIFT_RANGE_M} metres")
    if not math.isfinite(speed_m_s) or not 0 < speed_m_s <= MAX_SPEED_M_S:
        raise ValueError(f"speed_m_s must be positive and at most {MAX_SPEED_M_S}")
    if not math.isfinite(step_s) or step_s <= 0 or speed_m_s * step_s > TRACKING_TOLERANCE_M:
        raise ValueError("step_s must be positive and its target increment must not exceed 0.04 m")
    if timeout_s is not None and (not math.isfinite(timeout_s) or timeout_s <= 0):
        raise ValueError("timeout_s must be positive")
    if stop.is_set():
        return False
    wait = stop.wait if wait is None else wait
    completed = attempted = False
    try:
        session.check()
        start = read_lift_position(sdk)
        last_target = start
        duration = abs(target_m - start) / speed_m_s
        deadline = clock() + (max(60.0, duration + SETTLE_TIMEOUT_S) if timeout_s is None else timeout_s)
        direction = 1.0 if target_m >= start else -1.0
        step_m = speed_m_s * step_s

        # Stream all the way to the exact endpoint. Even a move starting
        # within the arrival tolerance advances only by bounded increments.
        while abs(last_target - target_m) > 1e-12:
            if stop.is_set():
                return False
            if clock() >= deadline:
                raise TimeoutError("Quanta lift move timed out")
            session.check()
            measured = read_lift_position(sdk)
            if abs(measured - last_target) > TRACKING_TOLERANCE_M:
                raise RuntimeError("Quanta lift tracking error exceeds 0.04 m")
            if stop.is_set():
                return False
            next_target = last_target + direction * min(step_m, abs(target_m - last_target))
            # A failed RPC may still have published the target on the robot.
            attempted = True
            _set_lift_position(sdk, next_target)
            last_target = next_target
            if wait(step_s) or stop.is_set():
                return False

        settled_since = None
        settle_deadline = min(deadline, clock() + SETTLE_TIMEOUT_S)
        while True:
            if stop.is_set():
                return False
            session.check()
            measured = read_lift_position(sdk)
            if stop.is_set():
                return False
            now = clock()
            if abs(measured - target_m) > TRACKING_TOLERANCE_M:
                raise RuntimeError("Quanta lift tracking error exceeds 0.04 m")
            if abs(measured - target_m) <= POSITION_TOLERANCE_M:
                settled_since = now if settled_since is None else settled_since
                if now - settled_since >= SETTLE_S:
                    completed = True
                    return True
            else:
                settled_since = None
            if now >= settle_deadline:
                raise TimeoutError("Quanta lift did not settle within 0.005 m for 0.5 s")
            if wait(step_s) or stop.is_set():
                return False
    finally:
        if attempted and not completed:
            try:
                _set_lift_position(sdk, read_lift_position(sdk))
            except Exception:
                log.exception("Quanta lift measured-position hold failed")

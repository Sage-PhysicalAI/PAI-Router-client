# SPDX-License-Identifier: MIT
"""Latency-driven refill decisions, matching Dream's native Pacer rules."""

from __future__ import annotations

import math
import statistics
from collections import deque


class RefillPacer:
    def __init__(self, hz: float, execution_horizon: int = 30, sync_above_ms: float = 900) -> None:
        self.hz = hz
        self.execution_horizon = execution_horizon
        self.sync_above_ms = sync_above_ms
        self.recent: deque[float] = deque(maxlen=5)

    @property
    def mode(self) -> str:
        return "sync" if self.recent and statistics.median(self.recent) * 1000 > self.sync_above_ms else "async"

    def record(self, rtt_s: float) -> None:
        self.recent.append(rtt_s)

    def due(self, executed: int, remaining: int) -> bool:
        if remaining <= 0:
            return True
        if self.mode == "sync":
            return False
        lead_s = min(self.recent, default=0.0)
        return (executed + math.ceil(lead_s * self.hz) >= self.execution_horizon
                or remaining / self.hz <= lead_s + 0.25)

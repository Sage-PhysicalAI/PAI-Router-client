# SPDX-License-Identifier: MIT
"""TCP translation limit for the Quanta arms (the vendor URDF's own kinematics; any model)."""

from __future__ import annotations

import numpy as np


# arm_base_link -> arm_link6, from the Quanta arm URDF used by the Dream bridge.
# Every joint origin has zero RPY; axes are z, y, y, y, z, x.
_ORIGINS = np.array([
    [0, 0, 0.0613], [0.025, 0, 0.0542], [-0.26, 0, 0],
    [0.2315, 0, 0.075], [0.0825, 0, 0.085], [0.0395, 0, -0.0945],
])
_AXES = (2, 1, 1, 1, 2, 0)
DEFAULT_TCP = (0.215, 0.0, -0.01)


def tcp_position(joints: np.ndarray, tcp: tuple[float, float, float] = DEFAULT_TCP) -> np.ndarray:
    position, rotation = np.zeros(3), np.eye(3)
    for origin, axis, angle in zip(_ORIGINS, _AXES, joints):
        position += rotation @ origin
        c, s = np.cos(angle), np.sin(angle)
        if axis == 0:
            turn = np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
        elif axis == 1:
            turn = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        else:
            turn = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
        rotation = rotation @ turn
    return position + rotation @ np.asarray(tcp)


class DreamTCPSpeedLimit:
    def __init__(self, max_speed_m_s: float, tcp: tuple[float, float, float] = DEFAULT_TCP) -> None:
        if not np.isfinite(max_speed_m_s) or max_speed_m_s <= 0:
            raise ValueError("max_ee_speed_m_s must be positive")
        self.max_speed = float(max_speed_m_s)
        self.tcp = np.asarray(tcp, dtype=float)
        if self.tcp.shape != (3,) or not np.isfinite(self.tcp).all():
            raise ValueError("dream_tcp must contain three finite metres")

    def __call__(self, target: np.ndarray, previous: np.ndarray, period_s: float) -> np.ndarray:
        limited = target.copy()
        distance = self.max_speed * period_s
        for offset in (0, 6):
            start = previous[offset:offset + 6]
            delta = target[offset:offset + 6] - start
            origin = tcp_position(start, self.tcp)
            if np.linalg.norm(tcp_position(start + delta, self.tcp) - origin) <= distance:
                continue
            # FK is nonlinear in joint space. Find a point on the same joint
            # segment within the TCP displacement budget; joint bounds also hold.
            lo, hi = 0.0, 1.0
            for _ in range(20):
                mid = (lo + hi) / 2
                if np.linalg.norm(tcp_position(start + mid * delta, self.tcp) - origin) <= distance:
                    lo = mid
                else:
                    hi = mid
            limited[offset:offset + 6] = start + lo * delta
        return limited

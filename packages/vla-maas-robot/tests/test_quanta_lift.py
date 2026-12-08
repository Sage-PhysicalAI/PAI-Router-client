# SPDX-License-Identifier: MIT
"""Deterministic CPU tests of lift preparation; no SDK or robot is opened."""

import threading
from types import SimpleNamespace

import pytest

from vla_maas_robot.drivers.quanta.lift import move_lift, read_lift_position


class Clock:
    def __init__(self):
        self.t = 0.0
        self.waits = []

    def __call__(self):
        return self.t

    def wait(self, seconds):
        self.waits.append(seconds)
        self.t += seconds
        return False


class FakeSDK:
    def __init__(self, clock, position=0.35, *, follow=True, offset=0.0, latency=0.0):
        self.clock, self.position = clock, position
        self.follow, self.offset, self.latency = follow, offset, latency
        self.targets = []
        self.reads = 0

    def message(self, name, **fields):
        assert name == "xr.sdk.LiftPosition"
        return SimpleNamespace(**fields)

    def call(self, service, method, output, timeout=None):
        assert (service, method, output) == ("LiftController", "GetLiftPosition", "xr.sdk.LiftPosition")
        self.reads += 1
        return SimpleNamespace(position=self.position)

    def execute(self, service, method, request):
        assert (service, method) == ("LiftController", "SetLiftPosition")
        self.targets.append((self.clock(), request.position))
        self.clock.t += self.latency
        if self.follow:
            self.position = request.position + self.offset


class FakeSession:
    def check(self):
        pass


def test_lift_reaches_exact_target_in_bounded_steps_then_settles():
    clock, stop = Clock(), threading.Event()
    sdk = FakeSDK(clock)
    assert move_lift(sdk, FakeSession(), 0.33, stop, clock=clock, wait=clock.wait)
    positions = [0.35] + [position for _, position in sdk.targets]
    assert positions[-1] == pytest.approx(0.33)
    assert all(0 < previous - current <= 0.001 + 1e-12 for previous, current in zip(positions, positions[1:]))
    assert clock() - sdk.targets[-1][0] >= 0.5


def test_slow_sdk_calls_never_increase_step_or_catch_up_cadence():
    clock = Clock()
    sdk = FakeSDK(clock, latency=0.2)
    assert move_lift(sdk, FakeSession(), 0.34, threading.Event(), clock=clock, wait=clock.wait)
    positions = [0.35] + [position for _, position in sdk.targets]
    assert max(abs(a - b) for a, b in zip(positions, positions[1:])) <= 0.001 + 1e-12
    assert all(b[0] - a[0] >= 0.25 - 1e-12 for a, b in zip(sdk.targets, sdk.targets[1:]))


def test_cancel_holds_fresh_measurement_and_returns_false():
    clock, stop = Clock(), threading.Event()
    sdk = FakeSDK(clock, offset=0.002)

    def wait(seconds):
        clock.wait(seconds)
        if len(sdk.targets) == 3:
            stop.set()
        return stop.is_set()

    assert not move_lift(sdk, FakeSession(), 0.33, stop, clock=clock, wait=wait)
    assert len(sdk.targets) == 4
    assert sdk.targets[-1][1] == pytest.approx(sdk.targets[-2][1] + 0.002)


def test_tracking_error_rejects_further_targets_and_holds_measured_height():
    clock = Clock()
    sdk = FakeSDK(clock, position=0.5, follow=False)
    with pytest.raises(RuntimeError, match="tracking error"):
        move_lift(sdk, FakeSession(), 0.33, threading.Event(), clock=clock, wait=clock.wait)
    assert sdk.targets[-1][1] == 0.5
    assert min(value for _, value in sdk.targets) >= 0.459 - 1e-12


def test_settle_requires_continuous_measurement_within_tolerance():
    clock = Clock()
    sdk = FakeSDK(clock, offset=0.006)
    with pytest.raises(TimeoutError, match="did not settle"):
        move_lift(sdk, FakeSession(), 0.33, threading.Event(), clock=clock, wait=clock.wait)
    assert clock() >= 16.0  # 1 s commanded move, then 15 s settle deadline
    assert sdk.targets[-1][1] == pytest.approx(0.336)


def test_settle_timer_restarts_after_feedback_leaves_arrival_tolerance():
    clock = Clock()
    sdk = FakeSDK(clock, position=0.33)

    def wait(seconds):
        clock.wait(seconds)
        sdk.position = 0.336 if 0.2 <= clock() <= 0.3 else 0.33
        return False

    assert move_lift(sdk, FakeSession(), 0.33, threading.Event(), clock=clock, wait=wait)
    assert clock() >= 0.8
    assert sdk.targets == []


def test_cancellation_during_final_feedback_cannot_report_success():
    clock, stop = Clock(), threading.Event()

    class CancelOnRead(FakeSDK):
        def call(self, *args, **kwargs):
            reply = super().call(*args, **kwargs)
            if clock() >= 0.5:
                stop.set()
            return reply

    sdk = CancelOnRead(clock, position=0.33)
    assert not move_lift(sdk, FakeSession(), 0.33, stop, clock=clock, wait=clock.wait)
    assert sdk.targets == []


def test_move_deadline_holds_instead_of_finishing_the_remaining_path():
    clock = Clock()
    sdk = FakeSDK(clock)
    with pytest.raises(TimeoutError, match="move timed out"):
        move_lift(sdk, FakeSession(), 0.0, threading.Event(), timeout_s=0.1, clock=clock, wait=clock.wait)
    assert len(sdk.targets) == 3
    assert sdk.targets[-1][1] == sdk.targets[-2][1]


def test_failed_write_still_attempts_measured_hold_and_preserves_error():
    clock = Clock()

    class FailsOnce(FakeSDK):
        def execute(self, service, method, request):
            super().execute(service, method, request)
            if len(self.targets) == 1:
                raise RuntimeError("simulated write failure")

    sdk = FailsOnce(clock)
    with pytest.raises(RuntimeError, match="simulated write failure"):
        move_lift(sdk, FakeSession(), 0.33, threading.Event(), clock=clock, wait=clock.wait)
    assert len(sdk.targets) == 2
    assert sdk.targets[-1][1] == sdk.targets[0][1]


def test_preset_stop_opens_no_read_or_write_and_already_home_only_reads():
    clock, stop = Clock(), threading.Event()
    sdk = FakeSDK(clock, position=0.33)
    stop.set()
    assert not move_lift(sdk, FakeSession(), 0.33, stop, clock=clock, wait=clock.wait)
    assert sdk.reads == 0 and sdk.targets == []
    stop.clear()
    assert move_lift(sdk, FakeSession(), 0.33, stop, clock=clock, wait=clock.wait)
    assert sdk.reads > 1 and sdk.targets == [] and clock() >= 0.5


@pytest.mark.parametrize("kwargs", [
    {"target_m": float("nan")}, {"target_m": -0.01}, {"target_m": 0.79},
    {"speed_m_s": 0.051}, {"speed_m_s": 0}, {"step_s": 0},
    {"timeout_s": -1},
])
def test_invalid_configuration_never_accesses_robot(kwargs):
    clock = Clock()
    sdk = FakeSDK(clock)
    values = {"target_m": 0.33, **kwargs}
    with pytest.raises(ValueError):
        move_lift(sdk, FakeSession(), stop=threading.Event(), clock=clock, wait=clock.wait, **values)
    assert sdk.reads == 0 and sdk.targets == []


@pytest.mark.parametrize("position", [float("nan"), float("inf"), -0.01, 0.8])
def test_invalid_feedback_is_not_used_as_a_command(position):
    sdk = FakeSDK(Clock(), position=position)
    with pytest.raises(RuntimeError, match="feedback outside"):
        read_lift_position(sdk)
    assert sdk.targets == []

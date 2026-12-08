"""Unit tests of the ACC logic without CAN or real time (fast, deterministic).

The integration tests in tests/specs check the same behaviour through the bus;
these tests pin down the exact numbers and edge cases of the control law.
"""

import pytest

from acc_ecu.logic import ACCEL_MAX, ACCEL_MIN, AccController, Fault, Inputs, State


def make_inputs(now: float, **overrides) -> Inputs:
    values = dict(vehicle_speed_kph=80.0, main_switch=True, set_speed_kph=100,
                  t_vehicle=now, t_driver=now, t_radar=now)
    values.update(overrides)
    return Inputs(**values)


def engage(ctrl: AccController, now: float = 0.0, **overrides) -> float:
    ctrl.step(make_inputs(now, **overrides), now)
    now += 0.02
    ctrl.step(make_inputs(now, set_request=True, **overrides), now)
    assert ctrl.state == State.ACTIVE
    return now


def test_off_without_main_switch():
    out = AccController().step(make_inputs(0.0, main_switch=False), 0.0)
    assert out.state == State.OFF and out.target_accel == 0


def test_main_switch_gives_standby():
    assert AccController().step(make_inputs(0.0), 0.0).state == State.STANDBY


def test_no_standby_before_inputs_received():
    out = AccController().step(make_inputs(0.0, t_vehicle=None, t_radar=None), 0.0)
    assert out.state == State.OFF


@pytest.mark.parametrize("speed, engages", [(29.99, False), (30.0, True), (130.0, True)])
def test_engage_speed_boundary(speed, engages):
    ctrl = AccController()
    ctrl.step(make_inputs(0.0, vehicle_speed_kph=speed), 0.0)
    ctrl.step(make_inputs(0.02, vehicle_speed_kph=speed, set_request=True), 0.02)
    assert (ctrl.state == State.ACTIVE) is engages


def test_engage_needs_rising_edge():
    ctrl = AccController()
    ctrl.step(make_inputs(0.0, set_request=True), 0.0)  # OFF -> STANDBY while button already held
    ctrl.step(make_inputs(0.02, set_request=True), 0.02)
    assert ctrl.state == State.STANDBY


@pytest.mark.parametrize("requested, shown", [(20, 30), (100, 100), (250, 180)])
def test_set_speed_limits(requested, shown):
    ctrl = AccController()
    now = engage(ctrl, set_speed_kph=requested)
    assert ctrl.step(make_inputs(now, set_request=True, set_speed_kph=requested), now).set_speed_display_kph == shown


def test_set_speed_zero_uses_current_speed():
    ctrl = AccController()
    now = engage(ctrl, set_speed_kph=0, vehicle_speed_kph=87.4)
    assert ctrl.step(make_inputs(now, set_speed_kph=0, vehicle_speed_kph=87.4), now).set_speed_display_kph == 87


@pytest.mark.parametrize("field", ["brake", "cancel"])
def test_brake_and_cancel_disengage(field):
    ctrl = AccController()
    now = engage(ctrl)
    out = ctrl.step(make_inputs(now + 0.02, set_request=True, **{field: True}), now + 0.02)
    assert out.state == State.STANDBY and out.target_accel == 0


def test_speed_control_value():
    ctrl = AccController()
    now = engage(ctrl, vehicle_speed_kph=90.0)
    out = ctrl.step(make_inputs(now, vehicle_speed_kph=90.0, set_request=True), now)
    assert out.target_accel == pytest.approx(0.4 * (100 - 90) / 3.6, abs=0.01)


@pytest.mark.parametrize("speed, set_speed, expected", [(40, 180, ACCEL_MAX), (180, 30, ACCEL_MIN)])
def test_accel_saturation(speed, set_speed, expected):
    ctrl = AccController()
    now = engage(ctrl, vehicle_speed_kph=speed, set_speed_kph=set_speed)
    out = ctrl.step(make_inputs(now, vehicle_speed_kph=speed, set_speed_kph=set_speed, set_request=True), now)
    assert out.target_accel == expected


def test_distance_control_takes_minimum():
    ctrl = AccController()
    now = engage(ctrl, vehicle_speed_kph=90.0)
    out = ctrl.step(make_inputs(now, vehicle_speed_kph=90.0, set_request=True, object_valid=True,
                                object_distance_m=30.0, object_rel_speed_mps=0.0, time_gap_level=1), now)
    desired_gap = 25.0 * 1.5
    assert out.target_accel == pytest.approx(0.25 * (30.0 - desired_gap), abs=0.01)


def test_speed_timeout_fault_and_recovery():
    ctrl = AccController()
    now = engage(ctrl)
    # vehicle speed last received at `now`, nothing afterwards
    out = ctrl.step(make_inputs(now + 0.12, t_vehicle=now, set_request=True), now + 0.12)
    assert (out.state, out.fault) == (State.FAULT, Fault.SPEED_TIMEOUT)
    t = now + 0.14
    out = ctrl.step(make_inputs(t, set_request=True), t)  # inputs valid again
    assert out.state == State.FAULT
    out = ctrl.step(make_inputs(t + 0.2, set_request=True), t + 0.2)
    assert (out.state, out.fault) == (State.STANDBY, Fault.NONE)  # not ACTIVE: no new edge


def test_radar_timeout_limit():
    ctrl = AccController()
    now = engage(ctrl)
    assert ctrl.step(make_inputs(now + 0.25, t_radar=now, set_request=True), now + 0.25).state == State.ACTIVE
    assert ctrl.step(make_inputs(now + 0.26, t_radar=now, set_request=True), now + 0.26).fault == Fault.RADAR_TIMEOUT

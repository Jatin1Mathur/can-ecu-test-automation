"""ACC control logic - pure Python, no CAN, no threads, no clock.

Keeping the logic free of I/O means it can be unit-tested directly (tests/unit)
and the CAN node in ecu.py is only a thin wrapper around it. The ESP32 firmware
in firmware/ implements the same logic in C++.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum


class State(IntEnum):
    OFF = 0
    STANDBY = 1
    ACTIVE = 2
    FAULT = 4


class Fault(IntEnum):
    NONE = 0
    SPEED_TIMEOUT = 1
    RADAR_TIMEOUT = 2


# Calibration values (in a real ECU these would come from a calibration file, e.g. via CANape/XCP)
MIN_ENGAGE_SPEED_KPH = 30.0
SET_SPEED_MIN_KPH = 30
SET_SPEED_MAX_KPH = 180
ACCEL_MIN = -3.5  # m/s^2
ACCEL_MAX = 2.0  # m/s^2
SPEED_TIMEOUT_S = 0.100
RADAR_TIMEOUT_S = 0.250
RECOVERY_TIME_S = 0.200
TIME_GAPS_S = {0: 1.0, 1: 1.5, 2: 2.0, 3: 2.5}
MIN_GAP_M = 5.0
K_SPEED = 0.4  # (m/s^2) per (m/s) speed error
K_GAP = 0.25  # (m/s^2) per m gap error
K_REL_SPEED = 0.6  # (m/s^2) per (m/s) relative speed


@dataclass
class Inputs:
    """Latest received input signals and the time each message was last received."""

    vehicle_speed_kph: float = 0.0
    main_switch: bool = False
    set_request: bool = False
    cancel: bool = False
    brake: bool = False
    time_gap_level: int = 1
    set_speed_kph: int = 0
    object_valid: bool = False
    object_distance_m: float = 0.0
    object_rel_speed_mps: float = 0.0
    t_vehicle: float | None = None
    t_driver: float | None = None
    t_radar: float | None = None


@dataclass
class Outputs:
    state: State = State.OFF
    fault: Fault = Fault.NONE
    set_speed_display_kph: int = 0
    target_accel: float = 0.0


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class AccController:
    state: State = State.OFF
    fault: Fault = Fault.NONE
    set_speed_kph: int = 0
    _prev_set_request: bool = False
    _inputs_ok_since: float | None = None
    _t_start: float | None = None  # first step() call; inputs never received count from here
    _last: Outputs = field(default_factory=Outputs)

    # ------------------------------------------------------------------ helpers
    def _timeout(self, now: float, t_last: float | None, limit: float) -> bool:
        reference = t_last if t_last is not None else self._t_start
        return (now - reference) > limit

    def _check_inputs(self, inp: Inputs, now: float) -> Fault:
        if self._timeout(now, inp.t_vehicle, SPEED_TIMEOUT_S):
            return Fault.SPEED_TIMEOUT
        if self._timeout(now, inp.t_radar, RADAR_TIMEOUT_S):
            return Fault.RADAR_TIMEOUT
        return Fault.NONE

    @staticmethod
    def _limit_set_speed(kph: int) -> int:
        return int(clamp(kph, SET_SPEED_MIN_KPH, SET_SPEED_MAX_KPH))

    def _control(self, inp: Inputs) -> float:
        v = inp.vehicle_speed_kph / 3.6
        v_set = self.set_speed_kph / 3.6
        accel = K_SPEED * (v_set - v)
        if inp.object_valid:
            desired_gap = max(MIN_GAP_M, v * TIME_GAPS_S.get(inp.time_gap_level, 1.5))
            accel_gap = K_GAP * (inp.object_distance_m - desired_gap) + K_REL_SPEED * inp.object_rel_speed_mps
            accel = min(accel, accel_gap)
        return clamp(accel, ACCEL_MIN, ACCEL_MAX)

    # --------------------------------------------------------------------- step
    def step(self, inp: Inputs, now: float) -> Outputs:
        """Run one 20 ms task cycle and return the output signals."""
        if self._t_start is None:
            self._t_start = now
        rising_edge = inp.set_request and not self._prev_set_request
        self._prev_set_request = inp.set_request

        if not inp.main_switch:
            self.state, self.fault = State.OFF, Fault.NONE
            self._inputs_ok_since = None
        else:
            fault = self._check_inputs(inp, now)
            if fault is not Fault.NONE:
                self.state, self.fault = State.FAULT, fault
                self._inputs_ok_since = None
            elif self.state == State.FAULT:
                # Inputs are back; wait until they have been valid long enough.
                if self._inputs_ok_since is None:
                    self._inputs_ok_since = now
                if now - self._inputs_ok_since >= RECOVERY_TIME_S - 1e-9:  # tolerance for float time stamps
                    self.state, self.fault = State.STANDBY, Fault.NONE
            elif self.state == State.OFF:
                if inp.t_vehicle is not None and inp.t_radar is not None:
                    self.state = State.STANDBY
            elif self.state == State.STANDBY:
                if rising_edge and not inp.brake and inp.vehicle_speed_kph >= MIN_ENGAGE_SPEED_KPH:
                    requested = inp.set_speed_kph or round(inp.vehicle_speed_kph)
                    self.set_speed_kph = self._limit_set_speed(requested)
                    self.state = State.ACTIVE
            elif self.state == State.ACTIVE:
                if inp.brake or inp.cancel:
                    self.state = State.STANDBY
                elif inp.set_speed_kph:
                    self.set_speed_kph = self._limit_set_speed(inp.set_speed_kph)

        accel = self._control(inp) if self.state == State.ACTIVE else 0.0
        display = self.set_speed_kph if self.state == State.ACTIVE else 0
        self._last = Outputs(self.state, self.fault, display, round(accel, 2))
        return self._last

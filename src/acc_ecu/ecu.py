"""ACC ECU as a CAN node.

Receives VehicleData / DriverInput / RadarObject, runs AccController every 20 ms
and transmits ACC_Status. Works on any python-can interface:
  * "virtual"   - in-process bus, used for SiL tests in CI (no hardware)
  * "socketcan" - Linux, e.g. vcan0 (virtual kernel bus) or can0 (real adapter)
  * "slcan", "pcan", "vector", ... - USB-CAN adapters
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import can
import cantools

from .logic import AccController, Inputs, Outputs

log = logging.getLogger(__name__)

DEFAULT_DBC = Path(__file__).resolve().parents[2] / "dbc" / "acc.dbc"
CYCLE_S = 0.020


class AccEcu:
    def __init__(self, bus: can.BusABC, dbc_path: Path | str = DEFAULT_DBC, cycle_s: float = CYCLE_S):
        self.bus = bus
        self.db = cantools.database.load_file(str(dbc_path))
        self.cycle_s = cycle_s
        self.controller = AccController()
        self.inputs = Inputs()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._counter = 0
        self._status_msg = self.db.get_message_by_name("ACC_Status")
        self._rx_ids = {
            self.db.get_message_by_name(name).frame_id: name
            for name in ("VehicleData", "DriverInput", "RadarObject")
        }

    # ------------------------------------------------------------------ receive
    def _handle(self, msg: can.Message, now: float) -> None:
        name = self._rx_ids.get(msg.arbitration_id)
        if name is None or msg.is_error_frame:
            return
        try:
            sig = self.db.decode_message(msg.arbitration_id, msg.data, decode_choices=False)
        except Exception:  # malformed frame: ignore it, timeout monitoring will catch missing data
            log.warning("could not decode frame 0x%X", msg.arbitration_id)
            return
        with self._lock:
            i = self.inputs
            if name == "VehicleData":
                i.vehicle_speed_kph = float(sig["VehicleSpeed"])
                i.t_vehicle = now
            elif name == "DriverInput":
                i.main_switch = bool(sig["ACC_MainSwitch"])
                i.set_request = bool(sig["ACC_SetRequest"])
                i.cancel = bool(sig["ACC_Cancel"])
                i.brake = bool(sig["BrakePedal"])
                i.time_gap_level = int(sig["TimeGapLevel"])
                i.set_speed_kph = int(sig["SetSpeed"])
                i.t_driver = now
            else:
                i.object_valid = bool(sig["ObjectValid"])
                i.object_distance_m = float(sig["ObjectDistance"])
                i.object_rel_speed_mps = float(sig["ObjectRelSpeed"])
                i.t_radar = now

    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            msg = self.bus.recv(timeout=0.01)
            if msg is not None:
                self._handle(msg, time.perf_counter())

    # ----------------------------------------------------------------- transmit
    def _encode_status(self, out: Outputs) -> can.Message:
        data = self._status_msg.encode(
            {
                "ACC_State": int(out.state),
                "ACC_FaultCode": int(out.fault),
                "ACC_SetSpeedDisplay": out.set_speed_display_kph,
                "ACC_TargetAccel": out.target_accel,
                "ACC_Status_Counter": self._counter,
            }
        )
        self._counter = (self._counter + 1) % 16
        return can.Message(arbitration_id=self._status_msg.frame_id, data=data, is_extended_id=False)

    def _task_loop(self) -> None:
        # Deadline-based scheduling: the next cycle is computed from the previous
        # deadline, not from "now", so the period does not drift.
        # perf_counter, not monotonic: on Windows time.monotonic() only ticks every ~15.6 ms.
        next_deadline = time.perf_counter()
        while not self._stop.is_set():
            now = time.perf_counter()
            with self._lock:
                out = self.controller.step(self.inputs, now)
            try:
                self.bus.send(self._encode_status(out))
            except can.CanError as exc:
                log.warning("send failed: %s", exc)
            next_deadline += self.cycle_s
            delay = next_deadline - time.perf_counter()
            if delay > 0:
                # time.sleep is high-resolution on all platforms since Python 3.11;
                # Event.wait is not on Windows (~15.6 ms granularity), so it is not used here.
                time.sleep(delay)
            else:
                next_deadline = time.perf_counter()  # overrun: resynchronise

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> AccEcu:
        self._stop.clear()
        self._threads = [
            threading.Thread(target=self._rx_loop, name="ecu-rx", daemon=True),
            threading.Thread(target=self._task_loop, name="ecu-task", daemon=True),
        ]
        for t in self._threads:
            t.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.0)

    def __enter__(self) -> AccEcu:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

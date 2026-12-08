"""Test bench: plays the rest of the vehicle around the ECU and observes its outputs.

* Sends the ECU's input messages cyclically (with the DBC cycle times).
* Decodes every frame the ECU sends and keeps a time-stamped history.
* Writes the complete bus traffic into a Vector ASC trace file.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import can
import cantools


@dataclass
class Sample:
    t: float  # time.perf_counter() when the bench received the frame
    signals: dict[str, Any]


class SignalMonitor(can.Listener):
    """Keeps decoded frames for the observed messages, oldest first."""

    def __init__(self, db: cantools.database.Database, observed: list[str]):
        self.db = db
        self._ids = {db.get_message_by_name(n).frame_id: n for n in observed}
        self._history: dict[str, list[Sample]] = {n: [] for n in observed}
        self._cond = threading.Condition()

    def on_message_received(self, msg: can.Message) -> None:
        name = self._ids.get(msg.arbitration_id)
        if name is None:
            return
        decoded = self.db.decode_message(msg.arbitration_id, msg.data, decode_choices=True)
        # NamedSignalValue -> plain string, so YAML specs can compare against "ACTIVE"
        signals = {k: (str(v) if not isinstance(v, (int, float)) else v) for k, v in decoded.items()}
        with self._cond:
            self._history[name].append(Sample(time.perf_counter(), signals))
            self._cond.notify_all()

    def samples(self, message: str, since: float = 0.0) -> list[Sample]:
        with self._cond:
            return [s for s in self._history[message] if s.t >= since]

    def latest(self, message: str) -> Sample | None:
        with self._cond:
            h = self._history[message]
            return h[-1] if h else None

    def wait_for(self, message: str, predicate: Callable[[dict], bool], timeout: float, since: float) -> Sample | None:
        """Return the first sample at/after `since` that satisfies `predicate`, or None after `timeout`."""
        deadline = time.perf_counter() + timeout
        checked = 0
        with self._cond:
            while True:
                fresh = [s for s in self._history[message] if s.t >= since]
                for s in fresh[checked:]:
                    if predicate(s.signals):
                        return s
                checked = len(fresh)
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)


class TestBench:
    """Owns the bench side of the bus: cyclic stimuli, monitoring and tracing."""

    __test__ = False  # not a pytest test class

    STIMULI = ("VehicleData", "DriverInput", "RadarObject")
    OBSERVED = ("ACC_Status",)

    def __init__(self, bus: can.BusABC, dbc_path: Path | str, trace_path: Path | str | None = None):
        self.bus = bus
        self.db = cantools.database.load_file(str(dbc_path))
        self.monitor = SignalMonitor(self.db, list(self.OBSERVED))
        listeners: list[can.Listener] = [self.monitor]
        self._trace = None
        if trace_path is not None:
            Path(trace_path).parent.mkdir(parents=True, exist_ok=True)
            self._trace = can.ASCWriter(str(trace_path))
            listeners.append(self._trace)
        self._listeners = listeners
        self._notifier: can.Notifier | None = None
        self._values: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, can.broadcastmanager.CyclicSendTaskABC] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> TestBench:
        self._notifier = can.Notifier(self.bus, self._listeners, timeout=0.01)
        return self

    def stop(self) -> None:
        for name in list(self._tasks):
            self.stop_message(name)
        if self._notifier is not None:
            self._notifier.stop()
        if self._trace is not None:
            self._trace.stop()

    # ------------------------------------------------------------------ stimuli
    def _defaults(self, message: str) -> dict[str, Any]:
        msg = self.db.get_message_by_name(message)
        return {s.name: 0 for s in msg.signals}

    def _build(self, message: str) -> can.Message:
        msg = self.db.get_message_by_name(message)
        data = msg.encode(self._values[message])
        return can.Message(arbitration_id=msg.frame_id, data=data, is_extended_id=False)

    def set_signals(self, message: str, **signals: Any) -> None:
        """Update signal values of a cyclic stimulus (starts it if not running)."""
        with self._lock:
            values = self._values.setdefault(message, self._defaults(message))
            for key, value in signals.items():
                if key not in values:
                    raise KeyError(f"{message} has no signal {key!r}")
                values[key] = value
            frame = self._build(message)
            task = self._tasks.get(message)
            if task is None:
                period = self.db.get_message_by_name(message).cycle_time / 1000.0
                self._tasks[message] = self.bus.send_periodic(frame, period)
            else:
                task.modify_data(frame)
                # "cyclic + on change" send type: a changed value goes out immediately,
                # as real ECUs do for driver inputs, instead of waiting a full cycle.
                self.bus.send(frame)

    def stop_message(self, message: str) -> None:
        """Stop sending a message - used to provoke timeout faults."""
        with self._lock:
            task = self._tasks.pop(message, None)
        if task is not None:
            task.stop()

    def start_message(self, message: str) -> None:
        self.set_signals(message)

    # --------------------------------------------------------------- utilities
    def __enter__(self) -> TestBench:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

"""The ESP32 firmware logic (C++) must behave exactly like the Python ECU model.

Compiles firmware/host_check/scenario_runner.cpp with the same acc_core.hpp the
ESP32 uses, feeds both implementations the same randomised CAN scenario
(engagement, brake, cancel, objects, message drop-outs) and compares every
ACC_Status frame. This way the SiL results also say something about the HiL target.
"""

from __future__ import annotations

import random
import shutil
import subprocess
from pathlib import Path

import cantools
import pytest

from acc_ecu.logic import AccController, Inputs

ROOT = Path(__file__).resolve().parents[2]
DB = cantools.database.load_file(str(ROOT / "dbc" / "acc.dbc"))
CORE = ROOT / "firmware" / "esp32_acc_ecu" / "lib" / "acc_core"
RUNNER_SRC = ROOT / "firmware" / "host_check" / "scenario_runner.cpp"

pytestmark = pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")


@pytest.fixture(scope="module")
def runner(tmp_path_factory) -> Path:
    exe = tmp_path_factory.mktemp("fw") / "scenario_runner"
    subprocess.run(
        ["g++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{CORE}", str(RUNNER_SRC), "-o", str(exe)],
        check=True,
    )
    return exe


def build_scenario(seed: int) -> list[tuple[int, str, dict | None]]:
    """Return (time_ms, message_name, signals) events; message '-' means 'run one control step'."""
    rng = random.Random(seed)
    events: list[tuple[int, str, dict | None]] = []
    speed = rng.uniform(20, 60)
    set_speed = rng.choice([0, 50, 90, 120, 200])
    drop_vehicle = range(rng.randrange(4000, 4400), rng.randrange(4500, 4900))
    drop_radar = range(rng.randrange(5200, 5400), rng.randrange(5700, 6000))
    for t in range(0, 7000):
        # vehicle speed every 20 ms (+3 ms offset), slowly changing
        if t % 20 == 3 and t not in drop_vehicle:
            speed = min(160.0, max(0.0, speed + rng.uniform(-0.5, 0.9)))
            events.append((t, "VehicleData", {"VehicleSpeed": round(speed, 2), "VehicleData_Counter": 0}))
        # driver input every 100 ms (+11 ms)
        if t % 100 == 11:
            phase = t // 500
            events.append((t, "DriverInput", {
                "ACC_MainSwitch": int(1 <= phase < 13),
                "ACC_SetRequest": int(phase in (2, 3, 7, 10) and (t // 100) % 5 != 4),
                "ACC_Cancel": int(phase == 6 and rng.random() < 0.5),
                "BrakePedal": int(phase == 5 and rng.random() < 0.7),
                "TimeGapLevel": rng.randrange(4) if phase >= 8 else 1,
                "SetSpeed": set_speed if phase < 9 else rng.choice([40, 100, 150]),
            }))
        # radar every 50 ms (+7 ms)
        if t % 50 == 7 and t not in drop_radar:
            valid = 3000 <= t < 5200
            events.append((t, "RadarObject", {
                "ObjectValid": int(valid),
                "ObjectDistance": round(rng.uniform(8, 120), 1) if valid else 0,
                "ObjectRelSpeed": round(rng.uniform(-8, 3), 1) if valid else 0,
            }))
        if t % 20 == 0:
            events.append((t, "-", None))
    return events


def run_python(events) -> list[dict]:
    ctrl, inp, out = AccController(), Inputs(), []
    for t, name, sig in events:
        now = t / 1000.0
        if name == "-":
            o = ctrl.step(inp, now)
            out.append({"ACC_State": int(o.state), "ACC_FaultCode": int(o.fault),
                        "ACC_SetSpeedDisplay": o.set_speed_display_kph, "ACC_TargetAccel": o.target_accel})
            continue
        msg = DB.get_message_by_name(name)
        d = DB.decode_message(msg.frame_id, msg.encode(sig), decode_choices=False)  # through the DBC, like the ECU
        if name == "VehicleData":
            inp.vehicle_speed_kph, inp.t_vehicle = float(d["VehicleSpeed"]), now
        elif name == "DriverInput":
            inp.main_switch, inp.set_request = bool(d["ACC_MainSwitch"]), bool(d["ACC_SetRequest"])
            inp.cancel, inp.brake = bool(d["ACC_Cancel"]), bool(d["BrakePedal"])
            inp.time_gap_level, inp.set_speed_kph = int(d["TimeGapLevel"]), int(d["SetSpeed"])
            inp.t_driver = now
        else:
            inp.object_valid = bool(d["ObjectValid"])
            inp.object_distance_m, inp.object_rel_speed_mps = float(d["ObjectDistance"]), float(d["ObjectRelSpeed"])
            inp.t_radar = now
    return out


def run_cpp(exe: Path, events) -> list[dict]:
    lines = []
    for t, name, sig in events:
        if name == "-":
            lines.append(f"{t} - -")
        else:
            msg = DB.get_message_by_name(name)
            lines.append(f"{t} {msg.frame_id:x} {msg.encode(sig).hex()}")
    res = subprocess.run([str(exe)], input="\n".join(lines), capture_output=True, text=True, check=True)
    status = DB.get_message_by_name("ACC_Status")
    return [status.decode(bytes.fromhex(h), decode_choices=False) for h in res.stdout.split()]


@pytest.mark.parametrize("seed", range(1, 9))
def test_cpp_firmware_matches_python_model(runner, seed):
    events = build_scenario(seed)
    py, cpp = run_python(events), run_cpp(runner, events)
    assert len(py) == len(cpp) == 350
    states_seen = {p["ACC_State"] for p in py}
    assert {0, 1, 2, 4} <= states_seen, f"scenario too weak, only states {states_seen}"
    for step, (p, c) in enumerate(zip(py, cpp, strict=True)):
        where = f"seed {seed}, step {step} (t={step * 20} ms)"
        for key in ("ACC_State", "ACC_FaultCode", "ACC_SetSpeedDisplay"):
            assert p[key] == c[key], f"{where}: {key} python={p[key]} c++={c[key]}"
        # float32 (ESP32) vs float64 (Python) may differ by one LSB of 0.01 m/s^2
        assert abs(p["ACC_TargetAccel"] - c["ACC_TargetAccel"]) <= 0.0100001, f"{where}: accel {p} vs {c}"
        assert c["ACC_Status_Counter"] == step % 16

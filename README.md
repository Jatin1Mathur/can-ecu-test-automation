# CAN ECU Test Automation Pipeline (SiL → HiL)

[![CI](https://github.com/Jatin1Mathur/can-ecu-test-automation/actions/workflows/ci.yml/badge.svg)](https://github.com/Jatin1Mathur/can-ecu-test-automation/actions/workflows/ci.yml)

End-to-end test automation for an automotive ECU on CAN, covering the whole workflow a
test team runs every day:

**test specification → automated test execution → result storage → reporting**

The device under test is an **Adaptive Cruise Control (ACC) ECU**. It runs either as a
Python model on a virtual CAN bus (**SiL**, in CI, no hardware) or as **ESP32 firmware on a
real CAN bus** through a USB-CAN adapter (**HiL**). The same YAML test cases run against both.

```mermaid
flowchart LR
    R["requirements/<br/>acc_requirements.yaml<br/>18 requirements"] --> S
    S["tests/specs/*.yaml<br/>25 test cases<br/>(stimuli + expected signals)"] --> P["pytest<br/>parametrised from YAML"]
    P --> B["TestBench<br/>cyclic stimuli, monitor,<br/>.asc trace"]
    B <-- "CAN (DBC: dbc/acc.dbc)" --> D{"Device under test"}
    D -->|SiL| M["Python ACC model<br/>python-can virtual / vcan0"]
    D -->|HiL| E["ESP32 TWAI ECU<br/>via USB-CAN adapter"]
    P --> J["JUnit XML"] & A["Allure results"] & Q[("SQLite<br/>results.db<br/>+ Git SHA")]
    Q --> T["traceability.html<br/>requirement → test → verdict"]
    J & A & T --> CI["Jenkins / GitHub Actions<br/>Windows + Linux, push + nightly"]
```

## What is in the repo

| Part | Where | What it shows |
|---|---|---|
| CAN database | `dbc/acc.dbc` | 4 messages, signal scaling, signed values, value tables, cycle times |
| Requirements | `requirements/acc_requirements.yaml` | 18 testable requirements (timing, states, control, faults) |
| Test specification | `tests/specs/*.yaml` | 25 requirement-based test cases: positive, negative, boundary, fault injection |
| Spec engine | `src/testbench/spec.py` | YAML → steps (`set`, `stop`, `expect`, `hold`, `expect_cycle`, `expect_counter`), validation |
| Test bench | `src/testbench/bench.py` | cyclic + on-change stimuli, signal monitor, Vector ASC trace logging |
| Result storage | `src/testbench/results.py` | every run and verdict in SQLite with Git commit, branch, host, bench |
| Reporting | `src/testbench/report.py` | requirement traceability HTML + CI gate (fails if a requirement fails or is uncovered) |
| ECU model (SiL) | `src/acc_ecu/` | state machine, speed + distance control, timeout monitoring, 20 ms deadline scheduler |
| ECU firmware (HiL) | `firmware/esp32_acc_ecu/` | ESP32 TWAI (CAN) driver, FreeRTOS rx + 20 ms control task, bus-off recovery |
| Firmware parity | `tests/unit/test_firmware_parity.py` | C++ core compiled on the PC, compared frame-by-frame with the Python model |
| CI/CD | `Jenkinsfile`, `.github/workflows/ci.yml` | lint → unit → SiL → (HiL) → reports; Windows + Linux matrix; nightly |
| Scripts | `scripts/run_tests.bat`, `scripts/run_tests.sh` | one-command runs on a Windows bench PC or Linux |

**Test count:** 25 YAML system tests + 43 unit/framework tests (incl. 8 C++/Python parity scenarios).

## Quick start (no hardware)

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   |   source .venv/bin/activate   (Linux)
pip install -e ".[dev]"

pytest                            # 68 tests, about 10 s
pytest -m smoke                   # only smoke tests
python -m testbench.report        # -> reports/traceability.html
```

Or on Windows in one command: `scripts\run_tests.bat`

### Run modes

| Mode | Command |
|---|---|
| SiL, in-process virtual bus (default, CI) | `pytest` |
| SiL over Linux kernel virtual CAN | `scripts/run_tests.sh vcan` |
| HiL on Windows (slcan adapter, e.g. CANable on COM5) | `scripts\run_tests.bat hil COM5` |
| HiL on Linux (SocketCAN adapter) | `scripts/run_tests.sh hil can0` |
| Any python-can interface (PCAN, Vector, Kvaser, ...) | `pytest --dut external --can-interface pcan --can-channel PCAN_USBBUS1` |
| Slower machine / HiL latency | add `--timing-scale 1.5` |

## Writing a test

```yaml
- id: TC-SM-007
  title: Brake pedal disengages within 60 ms and zeroes acceleration
  requirements: [REQ-ACC-007, REQ-ACC-015]
  tags: [smoke, safety]
  setup:                                   # cyclic stimuli started before step 1
    VehicleData: {VehicleSpeed: 80}
    DriverInput: {ACC_MainSwitch: 1, SetSpeed: 100}
    RadarObject: {ObjectValid: 0}
  steps:
    - expect: {ACC_Status.ACC_State: STANDBY}
      within_ms: 300
    - set: {DriverInput: {ACC_SetRequest: 1}}
    - expect: {ACC_Status.ACC_State: ACTIVE}
    - set: {DriverInput: {BrakePedal: 1}}
    - expect: {ACC_Status.ACC_State: STANDBY, ACC_Status.ACC_TargetAccel: 0}
      within_ms: 60
```

The loader rejects tests without a requirement, unknown requirement IDs, duplicate IDs
and malformed steps, and a framework test fails if any requirement has no test.

## When a test fails

* the step log says what was expected and what was last seen:
  `ACC_Status: expected {'ACC_State': 'STANDBY'} within 60 ms, last seen {'ACC_State': 'ACTIVE'}`
* `reports/traces/<test-id>.asc` holds the complete bus traffic (Tx stimuli and Rx responses);
  it opens in Vector CANoe/CANalyzer, BusMaster or `python-can`'s viewer
* the result is stored in `reports/results.db` with the commit SHA, so a regression can be
  traced to the change that caused it

## HiL setup

| Item | Example | Approx. cost |
|---|---|---|
| ESP32 board | M5Stack Core (or any ESP32 DevKit) | - |
| 3.3 V CAN transceiver | SN65HVD230 breakout | ~3 € |
| USB-CAN adapter | CANable 2.0 (slcan / candleLight) | ~15-25 € |
| 2 × 120 Ω termination | often on the boards already | - |

Wiring (M5Stack Port B): GPIO26 → transceiver TXD, GPIO36 ← RXD, 3V3, GND;
CANH/CANL to the adapter. Flash with `pio run -d firmware/esp32_acc_ecu -t upload`.

## Design decisions

* **Logic without I/O.** `logic.py` / `acc_core.hpp` have no CAN, threads or clocks, so they
  are unit-tested deterministically; the CAN node is a thin wrapper.
* **Deadline scheduling.** The 20 ms task computes the next deadline from the previous one
  (`vTaskDelayUntil` on the ESP32), so the period does not drift.
* **Cyclic + on-change stimuli.** Changed driver inputs are sent immediately and then cyclically,
  like real ECUs; without this, reaction-time tests would include up to 100 ms of bench latency.
* **No fixed sleeps for checks.** `expect` waits for the first matching frame and reports the
  measured latency; `hold` checks every frame in a window (used for negative tests).
* **Timing scale.** Limits can be stretched with `--timing-scale` for slow CI runners or HiL
  latency, without editing the specs.
* **Isolated tests.** Each SiL test gets its own virtual bus and a fresh ECU; in HiL the ECU is
  brought to a defined state (main switch off) before every test.

See **[LEARNING.md](LEARNING.md)** for the concepts behind each part and interview questions.

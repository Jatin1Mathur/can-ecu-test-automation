# Learning guide – how this project works and how it maps to CARIAD's tools

Work through the sections in order. Each one explains a concept, points to the file
where it lives, and ends with an exercise. By the end you should be able to explain
every line of the project in an interview.

---

## 1. CAN in 10 minutes

**CAN (Controller Area Network)** is the bus most ECUs in a car talk over. Key facts:

* **Broadcast.** Every node sees every frame. There are no addresses; a frame has an
  **identifier (ID)** that says *what* the data is (e.g. `0x100` = vehicle speed), not who gets it.
* **Priority by ID.** Lower ID wins arbitration when two nodes send at once.
* **Classic CAN frame:** 11-bit ID (standard) or 29-bit (extended), up to **8 data bytes**,
  CRC, ACK. CAN FD allows 64 bytes and a faster data phase.
* **Bitrate:** typically 500 kbit/s in powertrain/chassis buses.
* **Two wires (CAN-H, CAN-L)**, differential, **120 Ω termination at both ends**.
* **Error handling:** every node counts errors; a node with too many goes **bus-off** and
  must recover (see `recover_bus_if_needed()` in `firmware/esp32_acc_ecu/src/main.cpp`).
* **Cyclic messages:** most signals are sent periodically (10/20/100 ms). A missing frame
  is how a receiver detects a dead sender → **timeout monitoring** (REQ-ACC-016/017).

**Exercise:** run `pytest -k TC-SM-007 --keep-traces` and open
`reports/traces/TC-SM-007.asc`. Find the `0x110` frame where byte 0 changes to `0B` and
the first `0x200` frame afterwards. How many ms did the ECU need?

## 2. DBC files – turning bytes into signals

`dbc/acc.dbc` is the **communication matrix**: which messages exist, who sends them, and
how each signal is packed. Read one line:

```
SG_ ACC_TargetAccel : 16|12@1- (0.01,0) [-20.48|20.47] "m/s2" TestBench
```

| Part | Meaning |
|---|---|
| `16\|12` | starts at bit 16, 12 bits long |
| `@1` | Intel byte order (little endian). `@0` would be Motorola (big endian) |
| `-` | signed (two's complement). `+` = unsigned |
| `(0.01,0)` | physical = raw × 0.01 + 0 |
| `[-20.48\|20.47]` | physical range |
| `TestBench` | receiving node |

Worked example: target acceleration −1.23 m/s² → raw = −123 → 12-bit two's complement
= `0xF85` → bits 16..27 of the frame. `cantools` does this for Python;
`get_bits/set_bits/sign_extend` in `acc_core.hpp` do it by hand for the ESP32.

`VAL_` lines give names to values (`2 "ACTIVE"`), `BA_ "GenMsgCycleTime"` stores the cycle time
the bench uses for its stimuli.

**Exercise:** add a signal `ACC_ObjectDetected` (1 bit, start bit 32) to `ACC_Status`,
set it in `logic.py`, and write a test that checks it. Then make the parity test pass by
updating `acc_core.hpp`.

## 3. MiL, SiL, HiL – where this project sits

| Level | What runs | Here |
|---|---|---|
| **MiL** (model-in-the-loop) | Simulink/TPT model of the function | — |
| **SiL** (software-in-the-loop) | the real code, compiled for the PC, against simulated inputs | `src/acc_ecu` on a virtual bus; `acc_core.hpp` in the parity test |
| **HiL** (hardware-in-the-loop) | the real ECU hardware, real bus, simulated environment | ESP32 + USB-CAN adapter, `--dut external` |
| Vehicle | everything real | — |

The **same test specs** run at SiL and HiL. That is the main idea of a good test
infrastructure: write the test once, move it along the levels. CARIAD's HiL systems do this
at scale with dSPACE/Vector hardware, real sensors replaced by simulation.

**Why SiL first?** Fast (seconds), runs in CI on every push, no hardware queue. HiL finds
what SiL cannot: real timing, real CAN controller behaviour, bus load, bus-off, flash/boot issues.

## 4. Structured testing (the "V-model" part of the job description)

```
Requirements ─────────────────────────── System tests (tests/specs)
   Architecture ──────────────── Integration tests (bench + ECU over CAN)
       Unit design ───── Unit tests (tests/unit/test_logic.py)
                Code (logic.py / acc_core.hpp)
```

Techniques used in the specs, each one you should be able to name and point to:

| Technique | Example |
|---|---|
| **Requirements-based testing** | every test has `requirements: [...]`; the loader refuses tests without one |
| **Traceability** | `reports/traceability.html`; framework test fails if a requirement has no test |
| **Equivalence classes** | speed < 30 km/h (refuse) vs ≥ 30 km/h (engage) |
| **Boundary values** | TC-SM-004 (30.00 km/h) and TC-SM-005 (29.99 km/h); set speed limits 30/180 |
| **Negative tests** | TC-SM-003/006/008: something must *not* happen → `hold` step over a time window |
| **State-transition testing** | 02_state_machine.yaml covers every transition of OFF/STANDBY/ACTIVE/FAULT |
| **Fault injection** | `stop: VehicleData` provokes the timeout; recovery tested in TC-FLT-003 |
| **Timing tests** | `expect ... within_ms`, `expect_cycle` measures mean period and jitter |
| **Regression** | full suite on every push and nightly; history in `results.db` |

**Exercise:** REQ-ACC-007 says "within 60 ms". Why is TC-SM-007's limit not 20 ms, even
though the ECU runs every 20 ms? (Hint: when exactly in the ECU cycle does the brake frame arrive?)

## 5. The test framework, file by file

1. **`tests/test_specs.py`** loads all YAML cases and turns each into a pytest test with
   `@pytest.mark.parametrize`. The test ID is the spec ID (`test_spec[TC-SM-007]`); YAML
   tags become pytest markers (`pytest -m safety`).
2. **`tests/conftest.py`** – the glue:
   * `pytest_addoption` adds `--dut`, `--can-interface`, `--timing-scale`, ...
   * fixture `bench` creates the bus(es), starts the ECU (SiL) and the `TestBench`, and
     deletes the trace afterwards unless the test failed
   * hook `pytest_runtest_makereport` writes every verdict into SQLite
3. **`src/testbench/bench.py`** – `send_periodic` for cyclic stimuli, an immediate send on
   change, a `can.Notifier` that feeds the `SignalMonitor` and the `ASCWriter`.
4. **`src/testbench/spec.py`** – validation + `SpecRunner`, one method per step type.
5. **`src/testbench/results.py` + `report.py`** – storage and the traceability report.

**Exercise:** add a step type `expect_never` (a condition must never be true for N ms) as
an alternative to `hold`. You need one method in `SpecRunner` and one entry in `STEP_KEYS`.

## 6. Timing on a PC – why the ECU loop looks the way it does

* `time.sleep(0.02)` in a loop drifts: each cycle is 20 ms **plus** the work. The ECU instead
  computes `next_deadline += 0.02` (same idea as FreeRTOS `vTaskDelayUntil`).
* On Windows, `threading.Event.wait()` has ~15.6 ms resolution; `time.sleep()` is high-resolution
  since Python 3.11. That is why the ECU uses `time.sleep`.
* `time.monotonic()` is used everywhere instead of `time.time()`: it never jumps when the
  system clock is corrected.
* The suite passed 5/5 runs and also with all CPU cores fully loaded; `--timing-scale`
  stretches limits for slower machines.

## 7. CI/CD

* **GitHub Actions** (`.github/workflows/ci.yml`): Windows + Linux matrix, lint, tests,
  traceability gate, artifacts; a job that runs the Batch script; a vcan job; firmware build.
* **Jenkins** (`Jenkinsfile`): the same stages as a declarative pipeline, `isUnix()` to switch
  between `sh` and `bat`, nightly `cron`, optional HiL stage on an agent labelled `hil-bench`,
  JUnit + Allure + HTML publishing.
* **Batch** (`scripts/run_tests.bat`): what a Jenkins Windows agent or a bench PC calls.
  Note `setlocal EnableDelayedExpansion` and `!EXTRA!` – variables inside a loop/block in
  Batch are expanded when the block is *parsed*, not when it runs, unless you use `!var!`.

**Exercise:** install Jenkins locally (Docker: `jenkins/jenkins:lts`), create a pipeline job
pointing at your GitHub repo and get a green build with the JUnit trend graph.

## 8. How this maps to the tools in the job description

| Job description | This project | What to say in the interview |
|---|---|---|
| **Vector CANoe** | `TestBench` + YAML specs | CANoe simulates the rest-bus and runs test modules (CAPL or .NET) or test units (vTESTstudio). I built the same pieces in Python: rest-bus simulation from the DBC, stimuli, checks with timing, trace logging in Vector's ASC format. |
| **CAPL** | `SpecRunner` steps | `on message 0x200 {...}` ≈ the `SignalMonitor` callback; `testWaitForSignalMatch` ≈ `expect ... within_ms`; `setTimer` ≈ cyclic tasks. |
| **Vector CANape** | `logic.py` calibration constants | CANape measures and calibrates ECU variables over XCP. In a real ECU, `K_SPEED` or the timeouts would be calibration parameters changed in CANape without reflashing. |
| **TPT** | YAML test cases | TPT describes tests as signal-based steps and assesses results against requirements – the same idea as these specs, with a graphical editor and model-based test generation. |
| **HiL systems** | ESP32 + USB-CAN, `--dut external` | Same tests, real hardware; reset to a defined state before every test. |
| **Automated result storage & reporting** | SQLite + JUnit + Allure + traceability | Every verdict with commit SHA, requirement coverage, failure traces attached. |
| **Python / Windows / Batch** | everything / `run_tests.bat` | |
| **Git, CI/CD** | GitHub Actions + Jenkinsfile | |

**Free practice with Vector tools:** Vector offers a free **CANoe/CANalyzer demo** version
(limited, no hardware needed) – open the `.asc` traces from this project in it, load
`acc.dbc`, and write a small CAPL test that checks the brake reaction. TPT (PikeTec, now part
of Synopsys) has a trial/academic licence on request.

## 9. Learning plan (about 2 weeks part-time)

| Day | Goal | Done when you can… |
|---|---|---|
| 1 | Run it | run `pytest`, open the traceability report and an `.asc` trace |
| 2 | CAN + DBC | decode one `0x200` frame from a trace **by hand** |
| 3 | ECU logic | draw the state machine from `logic.py` on paper |
| 4 | Spec engine | explain `expect` vs `hold`; do the `expect_never` exercise |
| 5 | pytest internals | explain parametrize, fixtures, the makereport hook |
| 6 | New feature | do the DBC exercise end to end (DBC → logic → C++ → test) |
| 7 | CI | push to GitHub, green badge; read every job log once |
| 8 | Jenkins | local Jenkins, green pipeline |
| 9–10 | HiL | wire ESP32 + transceiver + CANable, `run_tests.bat hil COMx` passes |
| 11 | Vector | CANoe demo: load the DBC, replay a trace, one CAPL test |
| 12 | Interview prep | answer section 10 out loud without notes |

## 10. Interview questions you should be able to answer

1. What happens on the bus when two ECUs send at the same time?
2. Intel vs Motorola byte order – how would `ACC_TargetAccel` look in Motorola?
3. Why does an ECU need timeout monitoring and an alive counter? What does each detect?
4. Your test checks "STANDBY within 60 ms". What contributes to the measured latency?
5. A test passes locally and fails on the Windows CI runner. How do you investigate?
   (trace, step log with measured latencies, `results.db` history, timing scale, jitter)
6. Difference between SiL and HiL – what can only HiL find?
7. How do you make sure every requirement is tested? (traceability report + gate)
8. What is a negative test? Give one from this project.
9. Why boundary values 29.99 and 30.00 and not 25 and 35?
10. How do you keep two implementations (Python model, C++ firmware) consistent? (parity test)
11. What does your Jenkins pipeline do, stage by stage? What runs nightly vs on push?
12. How would you add a new ECU signal end to end?
13. What does CANape do that CANoe does not?
14. How would this scale to 1,000 tests and 5 HiL benches? (parallel agents with labels,
    test selection by markers, shared result database/server instead of SQLite, flaky-test
    detection from history)

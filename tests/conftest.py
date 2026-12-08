"""pytest wiring: bench configuration, fixtures, CAN traces and result storage.

Run modes
  SiL (default)   ECU model runs in-process on a python-can virtual bus.
  SiL on vcan     --can-interface socketcan --can-channel vcan0          (Linux)
  HiL             --dut external --can-interface slcan --can-channel COM5
                  (ESP32 ECU on a real CAN bus through a USB-CAN adapter)
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import can
import pytest

from acc_ecu import AccEcu
from testbench import TestBench
from testbench.results import ResultStore

ROOT = Path(__file__).resolve().parents[1]
DBC = ROOT / "dbc" / "acc.dbc"
REPORTS = ROOT / "reports"

try:  # Allure is optional: tests run without it, reports are richer with it
    import allure
except ImportError:  # pragma: no cover
    allure = None


def pytest_addoption(parser: pytest.Parser) -> None:
    g = parser.getgroup("can bench")
    g.addoption("--dut", choices=["sil", "external"], default="sil",
                help="sil: run the ECU model in-process; external: a real ECU is on the bus (HiL)")
    g.addoption("--can-interface", default="virtual",
                help="python-can interface (virtual, socketcan, slcan, pcan, vector, ...)")
    g.addoption("--can-channel", default=None, help="channel, e.g. vcan0, can0, COM5, PCAN_USBBUS1, 0")
    g.addoption("--can-bitrate", type=int, default=500_000)
    g.addoption("--timing-scale", type=float, default=1.0,
                help="multiply all timing limits, e.g. 1.5 on slow CI runners")
    g.addoption("--keep-traces", action="store_true", help="keep .asc traces of passed tests too")
    g.addoption("--results-db", default=str(REPORTS / "results.db"))


# ------------------------------------------------------------------ session
def _bench_name(config: pytest.Config) -> str:
    iface = config.getoption("--can-interface")
    channel = config.getoption("--can-channel") or ""
    return f"{config.getoption('--dut')}:{iface}{'/' + channel if channel else ''}"


def pytest_configure(config: pytest.Config) -> None:
    if config.option.collectonly or getattr(config, "workerinput", None):
        return
    store = ResultStore(config.getoption("--results-db"))
    store.start_run(_bench_name(config))
    config._result_store = store


def pytest_unconfigure(config: pytest.Config) -> None:
    store = getattr(config, "_result_store", None)
    if store is not None:
        store.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)  # lets fixtures see the verdict in teardown
    spec = getattr(item, "callspec", None) and item.callspec.params.get("spec")
    store = getattr(item.config, "_result_store", None)
    if spec is None or store is None:
        return
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        message = None
        if report.failed:
            crash = getattr(report.longrepr, "reprcrash", None)
            message = str(crash.message) if crash else str(report.longrepr)
        trace = getattr(item, "trace_file", None)
        store.add(spec.id, spec.title, spec.requirements, report.outcome, report.duration, message,
                  str(trace) if trace and report.failed else None)


# ------------------------------------------------------------------ fixtures
def _open_bus(config: pytest.Config, channel: str | None, own_messages: bool = False) -> can.BusABC:
    iface = config.getoption("--can-interface")
    kwargs = {"interface": iface, "channel": channel}
    if iface not in ("virtual", "socketcan"):
        kwargs["bitrate"] = config.getoption("--can-bitrate")
    if own_messages:
        # The bench also receives what it sends, so the .asc trace contains Tx stimuli and Rx responses.
        kwargs["receive_own_messages"] = True
    return can.Bus(**kwargs)


@pytest.fixture
def timing_scale(request) -> float:
    return request.config.getoption("--timing-scale")


@pytest.fixture
def bench(request):
    """A started TestBench with a fresh DUT, tracing to reports/traces/<test>.asc."""
    config = request.config
    iface = config.getoption("--can-interface")
    channel = config.getoption("--can-channel")
    if iface == "virtual" and channel is None:
        channel = f"acc-{uuid.uuid4().hex[:8]}"  # isolated bus per test

    spec = request.node.callspec.params.get("spec") if hasattr(request.node, "callspec") else None
    name = spec.id if spec else request.node.name
    trace_file = REPORTS / "traces" / f"{name}.asc"
    request.node.trace_file = trace_file

    ecu = None
    if config.getoption("--dut") == "sil":
        ecu = AccEcu(_open_bus(config, channel)).start()
    bench_bus = _open_bus(config, channel, own_messages=True)
    tb = TestBench(bench_bus, DBC, trace_file).start()

    if ecu is None:
        # External ECU (HiL): bring it to a defined state - main switch off, all inputs valid.
        tb.set_signals("VehicleData", VehicleSpeed=0)
        tb.set_signals("RadarObject", ObjectValid=0)
        tb.set_signals("DriverInput", ACC_MainSwitch=0)
        time.sleep(0.3)

    yield tb

    tb.stop()
    bench_bus.shutdown()
    if ecu is not None:
        ecu.stop()
        ecu.bus.shutdown()

    failed = getattr(request.node, "rep_call", None) is not None and request.node.rep_call.failed
    if failed and allure is not None and trace_file.exists():
        allure.attach.file(str(trace_file), name=f"{name}.asc", attachment_type=allure.attachment_type.TEXT)
    if not failed and not config.getoption("--keep-traces"):
        trace_file.unlink(missing_ok=True)

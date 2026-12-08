#!/usr/bin/env bash
# One-command test run on Linux.
#
#   scripts/run_tests.sh                    SiL, python-can virtual bus
#   scripts/run_tests.sh vcan               SiL over the Linux kernel virtual CAN (vcan0)
#   scripts/run_tests.sh hil can0           HiL, ESP32 ECU via a SocketCAN adapter (e.g. CANable/candleLight)
#   scripts/run_tests.sh sil -m smoke       extra arguments go to pytest
set -euo pipefail
cd "$(dirname "$0")/.."

mode="${1:-sil}"; shift || true
case "$mode" in
  sil)  bench_args=() ;;
  vcan) bench_args=(--can-interface socketcan --can-channel vcan0)
        if ! ip link show vcan0 >/dev/null 2>&1; then
          echo "[INFO] creating vcan0 (needs sudo)"
          sudo modprobe vcan && sudo ip link add dev vcan0 type vcan && sudo ip link set up vcan0
        fi ;;
  hil)  channel="${1:?usage: run_tests.sh hil <can0>}"; shift
        bench_args=(--dut external --can-interface socketcan --can-channel "$channel" --timing-scale 1.5) ;;
  *)    echo "unknown mode $mode (sil | vcan | hil)"; exit 2 ;;
esac

if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -e ".[dev,hil]"
mkdir -p reports

set +e
python -m pytest "${bench_args[@]}" "$@" --junitxml=reports/junit.xml --alluredir=reports/allure-results
test_rc=$?
python -m testbench.report --db reports/results.db --out reports/traceability.html
gate_rc=$?
set -e

echo "[INFO] reports: reports/junit.xml, reports/traceability.html, reports/traces/"
[ $test_rc -eq 0 ] && [ $gate_rc -eq 0 ]

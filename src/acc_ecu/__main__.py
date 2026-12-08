"""Run the ACC ECU as a standalone CAN node.

Examples
  python -m acc_ecu --interface socketcan --channel vcan0
  python -m acc_ecu --interface slcan --channel COM5 --bitrate 500000
"""

import argparse
import logging
import time

import can

from .ecu import AccEcu


def main() -> None:
    p = argparse.ArgumentParser(description="ACC ECU simulation on a CAN bus")
    p.add_argument("--interface", default="socketcan")
    p.add_argument("--channel", default="vcan0")
    p.add_argument("--bitrate", type=int, default=500_000)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    kwargs = {"interface": args.interface, "channel": args.channel}
    if args.interface not in ("virtual", "socketcan"):
        kwargs["bitrate"] = args.bitrate
    with can.Bus(**kwargs) as bus, AccEcu(bus):
        logging.info("ACC ECU running on %s/%s - Ctrl+C to stop", args.interface, args.channel)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

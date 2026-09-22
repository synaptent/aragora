"""Naturally terminating SYNTHETIC child for Factory execution transport tests.

Emits declared raw bytes on stdout/stderr, optionally sleeps, optionally writes
a marker file proving it was started and a self-reported route observation at
the path the wrapper passes in ``ARAGORA_FACTORY_EXECUTION_ROUTE_OBSERVATION``,
then exits with the requested code. It never blocks on input, never spawns
anything and never contacts a provider. Its output is NON-EVIDENCE.

Usage::

    python tests/scripts/factory_execution_synthetic_child.py \
        --stdout-hex 7061727469616cf09f --stderr-hex 6572720a \
        --sleep 0.3 --exit 0 --route synthetic-route --marker started.txt
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROUTE_OBSERVATION_ENV = "ARAGORA_FACTORY_EXECUTION_ROUTE_OBSERVATION"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stdout-hex", default="", help="raw stdout bytes as hex")
    parser.add_argument("--stderr-hex", default="", help="raw stderr bytes as hex")
    parser.add_argument("--sleep", type=float, default=0.0, help="seconds to sleep after output")
    parser.add_argument("--exit", dest="exit_code", type=int, default=0)
    parser.add_argument("--route", default=None, help="self-reported route to write, if any")
    parser.add_argument("--marker", default=None, help="file to create as proof of start")
    args = parser.parse_args(argv)

    if args.marker:
        with open(args.marker, "x", encoding="utf-8") as handle:
            handle.write(f"started pid={os.getpid()}\n")
    sys.stdout.buffer.write(bytes.fromhex(args.stdout_hex))
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(bytes.fromhex(args.stderr_hex))
    sys.stderr.buffer.flush()
    observation_path = os.environ.get(ROUTE_OBSERVATION_ENV)
    if args.route is not None and observation_path:
        with open(observation_path, "x", encoding="utf-8") as handle:
            json.dump(
                {
                    "observed_route": args.route,
                    "observed_by": "synthetic child self-report (NON-EVIDENCE)",
                    "pid": os.getpid(),
                },
                handle,
            )
    if args.sleep > 0:
        time.sleep(args.sleep)
    return args.exit_code


if __name__ == "__main__":
    raise SystemExit(main())

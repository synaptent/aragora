"""Test-only wrapper-clock boundary for the real Factory execution preflight.

Imports the actual ``scripts/factory_execution_preflight.py`` module, replaces
ONLY the ``datetime`` name in its namespace so that ``datetime.now()`` returns
the injected instant, and then runs the real ``main`` with the real argv. The
preflight's parsing, gates, child launch and receipt writing are unchanged and
still run in this process; nothing under ``scripts/`` is edited or patched on
disk. The injected instant is SYNTHETIC: a receipt produced under it is
NON-EVIDENCE and only characterizes how the wrapper clock gate behaves at a
chosen boundary (for example, the exact instant a fixture deadline expires).

Usage::

    python tests/scripts/factory_execution_clock_boundary.py \\
        --now 2026-09-22T18:00:00+00:00 -- <preflight argv...>
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from datetime import datetime, tzinfo

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def frozen_datetime(instant: datetime) -> type[datetime]:
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return instant if tz is None else instant.astimezone(tz)

    return FrozenDatetime


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--now", required=True, help="ISO-8601 instant with timezone")
    parser.add_argument("preflight_argv", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    instant = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        print("error: --now must carry a timezone", file=sys.stderr)
        return 2
    preflight_argv = list(args.preflight_argv)
    if preflight_argv and preflight_argv[0] == "--":
        preflight_argv = preflight_argv[1:]
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import factory_execution_preflight as preflight

    preflight.datetime = frozen_datetime(instant)  # type: ignore[attr-defined,misc]
    print(f"synthetic wrapper clock injected: {instant.isoformat()}", file=sys.stderr)
    return preflight.main(preflight_argv)


if __name__ == "__main__":
    raise SystemExit(main())

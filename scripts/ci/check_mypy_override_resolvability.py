#!/usr/bin/env python3
"""Fail when a relaxed mypy override names a module that does not exist on disk.

An entry in the ``disallow_untyped_defs = false`` override block that matches
no module is silently inert: mypy never warns, the exemption evaporates, and
the global rule applies wherever the module actually lives. Every concrete
dotted name is therefore mapped to ``a/b/c.py`` or ``a/b/c/__init__.py`` under
the source root and checked for existence. Nothing is imported or executed.

Only the literal names in GRANDFATHERED_UNRESOLVED are tolerated: they were
already dead when the block was adopted and are documented as such. There is
no update, adopt or discovery mode; the set is edited by hand, and only ever
shrinks. Exit codes: 0 every other name resolves; 1 at least one unresolved
name outside the set (printed); 2 pyproject shape, I/O, or usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_mypy_overrides import REPO_ROOT, RULE, overridden_modules  # noqa: E402
from check_tool_baseline import BaselineError  # noqa: E402

TOOL = "mypy-override-resolvability"
EXIT_OK = 0
EXIT_UNRESOLVED = 1
EXIT_ERROR = 2
OVERRIDES_BASELINE = "scripts/baselines/root-mypy-overrides.json"
ORDERING_TEST = (
    "tests/ci/test_check_mypy_overrides.py::test_repository_has_one_sorted_relaxation_block"
)

# Names that were dead before the override block was adopted and are kept in
# the block on purpose. Never add to this set to make the gate pass: a newly
# unresolved name means an exemption silently stopped applying.
GRANDFATHERED_UNRESOLVED: frozenset[str] = frozenset(
    {
        "aragora.server.handlers._oauth_impl",
        "aragora.server.handlers.backup_handler",
        "aragora.server.handlers.backup_offsite_handler",
        "aragora.server.handlers.decision_analytics",
        "aragora.server.handlers.differentiation",
        "aragora.server.handlers.gdpr_deletion",
        "aragora.server.handlers.moderation_analytics",
        "aragora.server.handlers.outcome_dashboard",
        "aragora.server.handlers.privacy",
        "aragora.server.handlers.scim_handler",
        "aragora.server.handlers.security_debate",
        "aragora.server.handlers.system_health",
        "aragora.server.handlers.threat_intel",
    }
)


def candidate_paths(module: str) -> tuple[Path, Path]:
    """Relative paths at which ``module`` may live: a module file or a package."""
    base = Path(*module.split("."))
    return base.with_suffix(".py"), base / "__init__.py"


def resolves(module: str, source_root: Path) -> bool:
    return any((source_root / candidate).is_file() for candidate in candidate_paths(module))


def unresolved_modules(modules: Iterable[str], source_root: Path) -> list[str]:
    return sorted(module for module in modules if not resolves(module, source_root))


def ratchet_key(module: str) -> str:
    return f"pyproject.toml::{module}::{RULE}"


def _write_report(path: Path | None, report: dict[str, object]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _print_failure(new_unresolved: Sequence[str], source_root: Path) -> None:
    for module in new_unresolved:
        module_file, package_init = candidate_paths(module)
        print(
            f"UNRESOLVED {ratchet_key(module)}: property violated: resolvability "
            f"(no {module_file.as_posix()} or {package_init.as_posix()} under {source_root})"
        )
    print(
        "Every module name in the disallow_untyped_defs = false block must satisfy three "
        "independent properties:\n"
        f"  (1) membership: shrink-only ratchet {OVERRIDES_BASELINE} "
        "(scripts/ci/check_mypy_overrides.py)\n"
        f"  (2) ordering: one sorted, duplicate-free block ({ORDERING_TEST})\n"
        "  (3) resolvability: the name maps to <pkg>/<mod>.py or <pkg>/<mod>/__init__.py "
        "(this check)\n"
        "The names above violate (3): correct the dotted name or delete the entry, then "
        "shrink the ratchet. A rename must satisfy all three. Do not add names to "
        f"GRANDFATHERED_UNRESOLVED in {Path(__file__).name}."
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Static resolvability check of the modules exempted from disallow_untyped_defs: "
            "each name must exist as <pkg>/<mod>.py or <pkg>/<mod>/__init__.py."
        ),
        epilog=(
            "Exit codes: 0 every name resolves or is one of the documented dead names; "
            "1 at least one other name is unresolved (printed with the property it "
            "violates); 2 pyproject shape, I/O, or usage error. Nothing is imported. "
            "Relative paths resolve from the repository root, not cwd."
        ),
    )
    parser.add_argument("--pyproject", type=Path, default=Path("pyproject.toml"))
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path("."),
        help="Directory against which dotted names are mapped (default: repository root).",
    )
    parser.add_argument("--report-json", type=Path, help="Write a JSON report of the check.")
    args = parser.parse_args(argv)
    project = REPO_ROOT / args.pyproject
    source_root = REPO_ROOT / args.source_root
    report_path = REPO_ROOT / args.report_json if args.report_json is not None else None
    report: dict[str, object] = {
        "tool": TOOL,
        "pyproject": str(project),
        "source_root": str(source_root),
        "exit_code": EXIT_ERROR,
    }
    try:
        if not source_root.is_dir():
            raise BaselineError(f"{source_root}: source root is not a directory")
        modules = overridden_modules(project)
        unresolved = unresolved_modules(modules, source_root)
        grandfathered_unresolved = [m for m in unresolved if m in GRANDFATHERED_UNRESOLVED]
        new_unresolved = [m for m in unresolved if m not in GRANDFATHERED_UNRESOLVED]
        grandfathered_unused = sorted(GRANDFATHERED_UNRESOLVED - set(unresolved))
        exit_code = EXIT_UNRESOLVED if new_unresolved else EXIT_OK
        report.update(
            {
                "exit_code": exit_code,
                "checked_count": len(modules),
                "unresolved": unresolved,
                "unresolved_count": len(unresolved),
                "grandfathered": sorted(GRANDFATHERED_UNRESOLVED),
                "grandfathered_unresolved": grandfathered_unresolved,
                "grandfathered_unused": grandfathered_unused,
                "new_findings": [ratchet_key(m) for m in new_unresolved],
                "new_count": len(new_unresolved),
            }
        )
        _write_report(report_path, report)
    except (BaselineError, OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        report["error"] = str(exc)
        try:
            _write_report(report_path, report)
        except OSError as report_exc:
            print(f"ERROR: {report_exc}", file=sys.stderr)
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if new_unresolved:
        _print_failure(new_unresolved, source_root)
    print(
        f"{TOOL}: {len(new_unresolved)} new unresolved module(s); {len(modules)} checked, "
        f"{len(grandfathered_unresolved)} grandfathered still unresolved, "
        f"{len(grandfathered_unused)} grandfathered tolerances unused"
    )
    if grandfathered_unused:
        print(
            "note: these grandfathered names now resolve or are no longer in the block; "
            f"remove them from GRANDFATHERED_UNRESOLVED in {Path(__file__).name}: "
            + ", ".join(grandfathered_unused)
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

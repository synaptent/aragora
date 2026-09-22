"""Every relaxed mypy override name must resolve to a module on disk, statically.

An override whose module name matches nothing is silently inert: mypy does not
warn, the exemption evaporates and the global ``disallow_untyped_defs`` bites
wherever the module actually lives. The check maps ``a.b.c`` to ``a/b/c.py``
or ``a/b/c/__init__.py`` without importing anything, tolerates only the
literal set of names that were already dead when the override block was
adopted, and fails on any other unresolved name.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/check_mypy_override_resolvability.py"
OVERRIDES_BASELINE = ROOT / "scripts/baselines/root-mypy-overrides.json"

# The documented dead names (Amendment 49 Sec.3 / Amendment 50 Sec.3 and Sec.6),
# spelled out here so the checked-in set is pinned by a second literal copy.
DOCUMENTED_DEAD_NAMES = (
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
)
FOURTEENTH = "aragora.server.handlers.fourteenth_dead_name"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_mypy_override_resolvability", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_project(path: Path, modules: list[str]) -> Path:
    path.write_text(
        "[tool.mypy]\ndisallow_untyped_defs = true\n"
        "[[tool.mypy.overrides]]\n"
        f"module = {json.dumps(modules)}\ndisallow_untyped_defs = false\n"
    )
    return path


def touch(root: Path, relative: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("")


def run_check(*args: str | Path, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        cwd=cwd or ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )


def unresolved_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("UNRESOLVED ")]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A source root where pkg, pkg.a, pkg.sub and pkg.sub.b resolve."""
    for relative in ("pkg/__init__.py", "pkg/a.py", "pkg/sub/__init__.py", "pkg/sub/b.py"):
        touch(tmp_path / "src", relative)
    return tmp_path / "src"


def test_help_names_exit_codes_and_has_no_learning_flags() -> None:
    result = run_check("--help")
    assert result.returncode == 0
    help_text = " ".join(result.stdout.split())
    for phrase in (
        "Exit codes: 0 ",
        "; 1 ",
        "; 2 ",
        "--pyproject",
        "--source-root",
        "--report-json",
    ):
        assert phrase in help_text
    for absent in ("--update", "--adopt", "--allow-grow", "--reason", "--grandfather"):
        assert absent not in help_text
    for flag in ("--update", "--adopt", "--allow-grow"):
        assert run_check(flag).returncode == 2


def test_fully_resolving_list_passes(tree: Path, tmp_path: Path) -> None:
    project = write_project(tmp_path / "pyproject.toml", ["pkg", "pkg.a", "pkg.sub", "pkg.sub.b"])
    result = run_check("--pyproject", project, "--source-root", tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "mypy-override-resolvability: 0 new unresolved module(s)" in result.stdout
    assert "4 checked" in result.stdout
    assert unresolved_lines(result.stdout) == []


def test_unresolved_name_outside_grandfather_set_fails(tree: Path, tmp_path: Path) -> None:
    project = write_project(tmp_path / "pyproject.toml", ["pkg.a", "pkg.missing"])
    result = run_check("--pyproject", project, "--source-root", tree)
    assert result.returncode == 1
    (line,) = unresolved_lines(result.stdout)
    assert "pyproject.toml::pkg.missing::disallow_untyped_defs" in line
    assert "resolvability" in line
    assert "pkg/missing.py" in line and "pkg/missing/__init__.py" in line
    assert "pkg.a" not in line
    # The failure explains all three properties every relaxed name must satisfy.
    assert "scripts/baselines/root-mypy-overrides.json" in result.stdout
    assert "test_repository_has_one_sorted_relaxation_block" in result.stdout
    assert "GRANDFATHERED_UNRESOLVED" in result.stdout
    assert "1 new unresolved module(s)" in result.stdout


@pytest.mark.parametrize(
    ("modules", "relative_files"),
    [
        (["pkg.ns"], ["pkg/__init__.py", "pkg/ns/keep.py"]),
        (["pkg.a.deeper"], ["pkg/__init__.py", "pkg/a.py"]),
        (["pkg.stub_only"], ["pkg/__init__.py", "pkg/stub_only.pyi"]),
        (["pkg.a_py"], ["pkg/__init__.py", "pkg/a_py"]),
    ],
)
def test_only_a_module_file_or_package_init_resolves(
    tmp_path: Path, modules: list[str], relative_files: list[str]
) -> None:
    root = tmp_path / "src"
    for relative in relative_files:
        touch(root, relative)
    project = write_project(tmp_path / "pyproject.toml", modules)
    result = run_check("--pyproject", project, "--source-root", root)
    assert result.returncode == 1, result.stdout
    assert all(module in result.stdout for module in modules)


def test_hyphenated_script_names_map_literally(tmp_path: Path) -> None:
    root = tmp_path / "src"
    touch(root, "scripts/run-thing.py")
    project = write_project(tmp_path / "pyproject.toml", ["scripts.run-thing"])
    assert run_check("--pyproject", project, "--source-root", root).returncode == 0


@pytest.mark.parametrize("name", DOCUMENTED_DEAD_NAMES)
def test_each_grandfathered_name_is_tolerated(tree: Path, tmp_path: Path, name: str) -> None:
    project = write_project(tmp_path / "pyproject.toml", ["pkg.a", name])
    result = run_check("--pyproject", project, "--source-root", tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 new unresolved module(s)" in result.stdout
    assert "1 grandfathered still unresolved" in result.stdout
    assert unresolved_lines(result.stdout) == []


def test_all_grandfathered_names_together_pass_and_are_reported(tree: Path, tmp_path: Path) -> None:
    project = write_project(tmp_path / "pyproject.toml", ["pkg.a", *DOCUMENTED_DEAD_NAMES])
    report = tmp_path / "reports/resolvability.json"
    result = run_check("--pyproject", project, "--source-root", tree, "--report-json", report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "13 grandfathered still unresolved" in result.stdout
    data = json.loads(report.read_text())
    assert data["exit_code"] == data["new_count"] == 0
    assert data["new_findings"] == []
    assert data["grandfathered_unresolved"] == sorted(DOCUMENTED_DEAD_NAMES)
    assert data["grandfathered_unused"] == []
    assert data["unresolved"] == sorted(DOCUMENTED_DEAD_NAMES)


def test_fourteenth_unresolved_name_fails(tree: Path, tmp_path: Path) -> None:
    project = write_project(
        tmp_path / "pyproject.toml", ["pkg.a", *DOCUMENTED_DEAD_NAMES, FOURTEENTH]
    )
    report = tmp_path / "resolvability.json"
    result = run_check("--pyproject", project, "--source-root", tree, "--report-json", report)
    assert result.returncode == 1
    (line,) = unresolved_lines(result.stdout)
    assert FOURTEENTH in line
    assert not any(name in line for name in DOCUMENTED_DEAD_NAMES)
    data = json.loads(report.read_text())
    assert data["exit_code"] == data["new_count"] == 1
    assert data["new_findings"] == [f"pyproject.toml::{FOURTEENTH}::disallow_untyped_defs"]
    assert data["grandfathered_unresolved"] == sorted(DOCUMENTED_DEAD_NAMES)
    assert data["unresolved_count"] == 14


@pytest.mark.parametrize("name", DOCUMENTED_DEAD_NAMES)
def test_removing_a_name_from_the_grandfather_set_makes_it_fail(
    tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    script = load_script()
    project = write_project(tmp_path / "pyproject.toml", ["pkg.a", *DOCUMENTED_DEAD_NAMES])
    argv = ["--pyproject", str(project), "--source-root", str(tree)]
    assert script.main(argv) == 0
    capsys.readouterr()
    monkeypatch.setattr(
        script, "GRANDFATHERED_UNRESOLVED", frozenset(script.GRANDFATHERED_UNRESOLVED - {name})
    )
    assert script.main(argv) == 1
    out = capsys.readouterr().out
    (line,) = unresolved_lines(out)
    assert name in line
    assert "12 grandfathered still unresolved" in out


def test_grandfather_set_is_the_literal_documented_thirteen() -> None:
    script = load_script()
    assert isinstance(script.GRANDFATHERED_UNRESOLVED, frozenset)
    assert script.GRANDFATHERED_UNRESOLVED == frozenset(DOCUMENTED_DEAD_NAMES)
    assert len(script.GRANDFATHERED_UNRESOLVED) == 13
    source = SCRIPT.read_text()
    for name in DOCUMENTED_DEAD_NAMES:
        assert f'"{name}"' in source
    assert "*" not in json.dumps(sorted(script.GRANDFATHERED_UNRESOLVED))


def test_script_is_static_and_never_imports_application_code() -> None:
    source = SCRIPT.read_text()
    for forbidden in ("importlib", "__import__", "import aragora", "subprocess", "runpy", "exec("):
        assert forbidden not in source
    allowed = {
        "__future__",
        "argparse",
        "collections.abc",
        "json",
        "pathlib",
        "sys",
        "tomllib",
        "check_mypy_overrides",
        "check_tool_baseline",
    }
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            assert {alias.name for alias in node.names} <= allowed
        elif isinstance(node, ast.ImportFrom):
            assert node.module in allowed, node.module


def test_grandfathered_name_that_resolves_or_is_absent_is_noted_not_failed(
    tree: Path, tmp_path: Path
) -> None:
    touch(tree, "aragora/__init__.py")
    touch(tree, "aragora/server/__init__.py")
    touch(tree, "aragora/server/handlers/__init__.py")
    touch(tree, "aragora/server/handlers/privacy.py")
    project = write_project(
        tmp_path / "pyproject.toml", ["aragora.server.handlers.privacy", "pkg.a"]
    )
    report = tmp_path / "resolvability.json"
    result = run_check("--pyproject", project, "--source-root", tree, "--report-json", report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "13 grandfathered tolerances unused" in result.stdout
    assert "GRANDFATHERED_UNRESOLVED" in result.stdout
    data = json.loads(report.read_text())
    assert data["grandfathered_unused"] == sorted(DOCUMENTED_DEAD_NAMES)
    assert data["grandfathered_unresolved"] == []
    assert data["unresolved"] == []


def test_report_json_schema_and_repo_relative_paths(tree: Path, tmp_path: Path) -> None:
    project = write_project(tmp_path / "pyproject.toml", ["pkg.a", "pkg.gone"])
    report = tmp_path / "nested/dir/resolvability.report.json"
    result = run_check(
        "--pyproject", project, "--source-root", tree, "--report-json", report, cwd=tmp_path
    )
    assert result.returncode == 1
    data = json.loads(report.read_text())
    assert data["tool"] == "mypy-override-resolvability"
    assert data["pyproject"] == str(project)
    assert data["source_root"] == str(tree)
    assert data["checked_count"] == 2
    assert data["unresolved"] == ["pkg.gone"]
    assert data["unresolved_count"] == 1
    assert data["new_findings"] == ["pyproject.toml::pkg.gone::disallow_untyped_defs"]
    assert data["grandfathered"] == sorted(DOCUMENTED_DEAD_NAMES)
    assert set(data) == {
        "tool",
        "pyproject",
        "source_root",
        "exit_code",
        "checked_count",
        "unresolved",
        "unresolved_count",
        "grandfathered",
        "grandfathered_unresolved",
        "grandfathered_unused",
        "new_findings",
        "new_count",
    }


@pytest.mark.parametrize(
    "text",
    [
        "invalid = [",
        "",
        "[tool.mypy]\ndisallow_untyped_defs = false",
        "[tool.mypy]\ndisallow_untyped_defs = true\n[[tool.mypy.overrides]]\n"
        'module = ["pkg.*"]\ndisallow_untyped_defs = false',
        "[tool.mypy]\ndisallow_untyped_defs = true\n[[tool.mypy.overrides]]\n"
        'module = ["pkg.a"]\nallow_untyped_defs = true',
    ],
)
def test_bad_project_is_a_config_error(tree: Path, tmp_path: Path, text: str) -> None:
    project = tmp_path / "pyproject.toml"
    project.write_text(text)
    report = tmp_path / "resolvability.json"
    result = run_check("--pyproject", project, "--source-root", tree, "--report-json", report)
    assert result.returncode == 2
    assert "ERROR" in result.stderr and "Traceback" not in result.stderr
    data = json.loads(report.read_text())
    assert data["exit_code"] == 2 and data["error"]


def test_missing_paths_are_config_errors(tree: Path, tmp_path: Path) -> None:
    project = write_project(tmp_path / "pyproject.toml", ["pkg.a"])
    cases: list[list[str | Path]] = [
        ["--pyproject", tmp_path / "missing.toml", "--source-root", tree],
        ["--pyproject", project, "--source-root", tmp_path / "missing-root"],
        ["--pyproject", project, "--source-root", project],
    ]
    for args in cases:
        result = run_check(*args)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "ERROR" in result.stderr and "Traceback" not in result.stderr


def test_repository_head_has_no_unresolved_name_outside_the_grandfather_set(
    tmp_path: Path,
) -> None:
    report = tmp_path / "resolvability.json"
    result = run_check("--report-json", report)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(report.read_text())
    assert data["new_findings"] == []
    assert set(data["unresolved"]) <= set(DOCUMENTED_DEAD_NAMES)
    assert data["checked_count"] == len(json.loads(OVERRIDES_BASELINE.read_text())["findings"])
    assert data["pyproject"] == str(ROOT / "pyproject.toml")
    assert data["source_root"] == str(ROOT)
    # Defaults resolve from the repository root, not cwd.
    write_project(tmp_path / "pyproject.toml", ["aragora._val_fake_module"])
    assert run_check(cwd=tmp_path).returncode == 0
    assert run_check("--pyproject", tmp_path / "pyproject.toml", cwd=tmp_path).returncode == 1

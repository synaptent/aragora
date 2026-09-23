"""Characterization contracts for the spend analytics handler (VAL-TYPEADMIN-008).

Every case runs the real ``SpendAnalyticsHandler`` against a real
``SpendAnalytics`` over an empty local ``CostTracker`` under the typing harness
network guard. Only pass-through observers are injected: a loop observer that
wraps ``asyncio.new_event_loop`` for the handler module, a counting wrapper
around the module's ``_get_analytics`` seam, and spies on the analytics
instance methods that record forwarded arguments.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import itertools
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import aragora
from aragora.billing import spend_analytics as spend_service
from aragora.billing.cost_tracker import CostTracker
from aragora.server.handlers import spend_analytics as spend_module
from aragora.server.handlers.utils import decorators as handler_decorators

_ip_counter = itertools.count(1)


class Request:
    """Request shim: the handler reads ``command``, ``query``, ``headers``, ``client_address``."""

    def __init__(
        self,
        *,
        method: str | None = "GET",
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        # The module-level limiter is keyed by client IP; each request gets its own.
        index = next(_ip_counter)
        self.client_address = (f"10.{(index >> 8) & 255}.{index & 255}.7", 41000)
        self.headers = dict(headers or {})
        self.query = dict(query or {})
        if method is not None:
            self.command = method


class Spy:
    def __init__(self, target: Any) -> None:
        self.target = target
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        return self.target(*args, **kwargs)

    @property
    def count(self) -> int:
        return len(self.calls)


class LoopObserver:
    """Pass-through ``asyncio`` namespace recording loops created by the handler module."""

    def __init__(self) -> None:
        self.loops: list[asyncio.AbstractEventLoop] = []

    def new_event_loop(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.new_event_loop()
        self.loops.append(loop)
        return loop

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    @property
    def closed(self) -> list[bool]:
        return [loop.is_closed() for loop in self.loops]


def payload(result: Any) -> Any:
    body = getattr(result, "body", b"")
    return json.loads(body) if body else None


def summarize(result: Any) -> Any:
    if result is None:
        return None
    headers = dict(getattr(result, "headers", {}) or {})
    if "X-Trace-Id" in headers:
        headers["X-Trace-Id"] = "<trace>"
    return {"status": result.status_code, "body": payload(result), "headers": headers}


def observe(record_property: Any, observation: Any) -> None:
    record_property("observation", json.dumps(observation, sort_keys=True, default=str))


@pytest.fixture
def spend(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    tracker = CostTracker()
    analytics = spend_service.SpendAnalytics(cost_tracker=tracker)
    monkeypatch.setattr(spend_service, "_spend_analytics", analytics)
    seam = Spy(spend_module._get_analytics)
    monkeypatch.setattr(spend_module, "_get_analytics", seam)
    loops = LoopObserver()
    monkeypatch.setattr(spend_module, "asyncio", loops)
    return {"tracker": tracker, "analytics": analytics, "seam": seam, "loops": loops}


@pytest.fixture
def handler() -> Any:
    return spend_module.SpendAnalyticsHandler({})


def _tracker_state(tracker: CostTracker) -> dict[str, Any]:
    return {"buffered_usage": len(tracker._usage_buffer)}


WORKSPACE_CASES: dict[str, tuple[dict[str, Any], Any]] = {
    "absent": ({}, "default"),
    "none": ({"workspace_id": None}, "default"),
    "empty_list": ({"workspace_id": []}, "default"),
    "empty_string": ({"workspace_id": ""}, ""),
    "scalar": ({"workspace_id": "ws-scalar"}, "ws-scalar"),
    "list": ({"workspace_id": ["ws-first", "ws-second"]}, "ws-first"),
    "list_none": ({"workspace_id": [None]}, None),
}


@pytest.mark.parametrize("case", sorted(WORKSPACE_CASES))
def test_TYPEADMIN_008_workspace_resolution(case: str, spend, handler, record_property) -> None:
    query, expected = WORKSPACE_CASES[case]
    analytics = spend["analytics"]
    provider_spy = Spy(analytics.get_spend_by_provider)
    analytics.get_spend_by_provider = provider_spy
    before = _tracker_state(spend["tracker"])

    request = Request(query=query)
    result = handler.handle("/api/v1/spend/analytics/provider", {}, request)

    assert result.status_code == 200, payload(result)
    assert payload(result) == {"data": {"by_provider": {}}}
    assert provider_spy.count == 1
    forwarded = provider_spy.calls[0][0][0]
    assert forwarded == expected
    assert type(forwarded) is type(expected)
    assert handler._resolve_workspace_id(request) == expected
    assert spend["loops"].closed == [True]
    assert _tracker_state(spend["tracker"]) == before == {"buffered_usage": 0}
    observe(
        record_property,
        {
            "case": case,
            "query": query,
            "forwarded_workspace_id": forwarded,
            "forwarded_type": type(forwarded).__name__,
            "result": summarize(result),
            "loops_closed": spend["loops"].closed,
            "tracker": _tracker_state(spend["tracker"]),
        },
    )


DAYS_CASES: dict[str, tuple[dict[str, Any], int | None]] = {
    "absent": ({}, 30),
    "none": ({"days": None}, 30),
    "empty_list": ({"days": []}, 30),
    "empty_string": ({"days": ""}, 30),
    "invalid": ({"days": "abc"}, 30),
    "zero": ({"days": "0"}, 0),
    "negative": ({"days": "-2"}, -2),
    "list": ({"days": ["7", "9"]}, 7),
    "list_none": ({"days": [None]}, None),
}


@pytest.mark.parametrize("case", sorted(DAYS_CASES))
def test_TYPEADMIN_008_forecast_days(
    case: str, spend, handler, caplog: pytest.LogCaptureFixture, record_property
) -> None:
    query, expected_days = DAYS_CASES[case]
    analytics = spend["analytics"]
    forecast_spy = Spy(analytics.get_cost_forecast)
    analytics.get_cost_forecast = forecast_spy
    before = _tracker_state(spend["tracker"])
    observation: dict[str, Any] = {"case": case, "query": query}

    with caplog.at_level(logging.ERROR, logger="aragora.server.handlers.utils.decorators"):
        result = handler.handle("/api/v1/spend/analytics/forecast", {}, Request(query=query))

    if expected_days is None:
        assert result.status_code == 400
        body = payload(result)
        assert body["error"] == "An error occurred"
        assert body["error_code"] == "INVALID_REQUEST"
        assert "X-Trace-Id" in result.headers
        assert forecast_spy.count == 0
        assert spend["seam"].count == 0
        assert spend["loops"].loops == []
        records = [
            r
            for r in caplog.records
            if r.name == "aragora.server.handlers.utils.decorators"
            and r.exc_info
            and r.exc_info[1] is not None
        ]
        assert len(records) == 1
        exc = records[0].exc_info[1]
        assert type(exc) is TypeError
        assert str(exc) == (
            "int() argument must be a string, a bytes-like object or a real number, not 'NoneType'"
        )
        observation["exception"] = {"type": type(exc).__name__, "message": str(exc)}
        observation["decorator_operation"] = (
            records[0].getMessage().split("] Error in ", 1)[1].split(":", 1)[0]
        )
    else:
        assert result.status_code == 200, payload(result)
        assert forecast_spy.count == 1
        args, kwargs = forecast_spy.calls[0]
        assert args == ("default",)
        assert kwargs == {"days": expected_days}
        assert type(kwargs["days"]) is int
        assert payload(result)["data"]["forecast_days"] == expected_days
        assert payload(result)["data"]["workspace_id"] == "default"
        assert spend["seam"].count == 1
        assert spend["loops"].closed == [True]
        observation["forwarded_days"] = expected_days

    assert _tracker_state(spend["tracker"]) == before == {"buffered_usage": 0}
    observation["result"] = summarize(result)
    observation["forecast_calls"] = forecast_spy.count
    observation["analytics_seam_calls"] = spend["seam"].count
    observation["loops_created"] = len(spend["loops"].loops)
    observation["loops_closed"] = spend["loops"].closed
    observe(record_property, observation)


ROUTES = {
    "full": "/api/v1/spend/analytics",
    "trend": "/api/v1/spend/analytics/trend",
    "provider": "/api/v1/spend/analytics/provider",
    "agent": "/api/v1/spend/analytics/agent",
    "forecast": "/api/v1/spend/analytics/forecast",
    "anomalies": "/api/v1/spend/analytics/anomalies",
}


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_TYPEADMIN_008_routes_close_loops(route: str, spend, handler, record_property) -> None:
    before = _tracker_state(spend["tracker"])
    result = handler.handle(ROUTES[route], {}, Request(query={"workspace_id": "ws-route"}))
    body = payload(result)
    assert result.status_code == 200, body
    assert set(body) == {"data"}
    assert spend["seam"].count == 1
    assert spend["loops"].closed == [True]
    if route in {"full", "forecast"}:
        forecast = body["data"]["forecast"] if route == "full" else body["data"]
        assert forecast["workspace_id"] == "ws-route"
        assert forecast["forecast_days"] == 30
    if route in {"full", "trend"}:
        trend = body["data"]["trend"] if route == "full" else body["data"]
        assert trend["workspace_id"] == "ws-route"
    assert _tracker_state(spend["tracker"]) == before == {"buffered_usage": 0}
    observe(
        record_property,
        {
            "route": ROUTES[route],
            "result": summarize(result),
            "loops_closed": spend["loops"].closed,
            "analytics_seam_calls": spend["seam"].count,
            "tracker": _tracker_state(spend["tracker"]),
        },
    )


@pytest.mark.parametrize(
    "case", ["command_over_method", "query_over_route_params", "unknown_route", "post_method"]
)
def test_TYPEADMIN_008_precedence_and_dispatch(case: str, spend, handler, record_property) -> None:
    analytics = spend["analytics"]
    provider_spy = Spy(analytics.get_spend_by_provider)
    analytics.get_spend_by_provider = provider_spy
    observation: dict[str, Any] = {"case": case}

    if case == "command_over_method":
        result = handler.handle(
            ROUTES["provider"], {}, Request(method="POST", query={}), method="GET"
        )
        assert result.status_code == 405
        assert payload(result)["error"] == "Method not allowed"
        assert provider_spy.count == 0
    elif case == "query_over_route_params":
        result = handler.handle(
            ROUTES["provider"],
            {"workspace_id": "from-route"},
            Request(query={"workspace_id": "from-request"}),
        )
        assert result.status_code == 200
        assert provider_spy.calls == [(("from-request",), {})]
        observation["forwarded_workspace_id"] = "from-request"
    elif case == "unknown_route":
        result = handler.handle("/api/v1/spend/analytics/nope", {}, Request())
        assert result.status_code == 405
        assert payload(result)["error"] == "Method not allowed"
        assert provider_spy.count == 0
    else:
        result = handler.handle(ROUTES["provider"], {}, Request(method="POST"))
        assert result.status_code == 405
        assert provider_spy.count == 0

    observation["result"] = summarize(result)
    observation["provider_calls"] = provider_spy.count
    observation["loops_created"] = len(spend["loops"].loops)
    observe(record_property, observation)


def test_TYPEADMIN_008_service_error_closes_loop(spend, handler, record_property) -> None:
    analytics = spend["analytics"]

    async def failing_trend(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("readiness-injected service failure")

    analytics.get_spend_trend = failing_trend
    result = handler.handle(ROUTES["trend"], {}, Request())
    body = payload(result)
    assert result.status_code == 500
    assert body["error"] == "An error occurred"
    assert "X-Trace-Id" in result.headers
    assert spend["loops"].closed == [True]
    observe(
        record_property,
        {
            "result": summarize(result),
            "loops_closed": spend["loops"].closed,
            "tracker": _tracker_state(spend["tracker"]),
        },
    )


@pytest.mark.no_auto_auth
@pytest.mark.parametrize("case", ["admin_jwt_denied", "owner_jwt_denied", "anonymous"])
def test_TYPEADMIN_008_real_credentials(
    case: str, spend, handler, monkeypatch: pytest.MonkeyPatch, record_property
) -> None:
    from aragora.billing.jwt_auth import create_access_token

    assert handler_decorators._test_user_context_override is None
    analytics = spend["analytics"]
    provider_spy = Spy(analytics.get_spend_by_provider)
    analytics.get_spend_by_provider = provider_spy

    if case == "anonymous":
        request = Request()
    else:
        role = "admin" if case == "admin_jwt_denied" else "owner"
        token = create_access_token("readiness-fixture", "fixture@example.invalid", role=role)
        request = Request(headers={"Authorization": f"Bearer {token}"})

    result = handler.handle(ROUTES["provider"], {}, request)
    body = payload(result)
    if case == "anonymous":
        assert result.status_code == 401
        assert body["error"] == "Authentication required"
    else:
        assert result.status_code == 403
        assert body["error"] == "Permission denied"
    assert provider_spy.count == 0
    assert spend["seam"].count == 0
    assert spend["loops"].loops == []
    observe(
        record_property,
        {
            "case": case,
            "result": summarize(result),
            "provider_calls": provider_spy.count,
            "analytics_seam_calls": spend["seam"].count,
            "loops_created": len(spend["loops"].loops),
            "tracker": _tracker_state(spend["tracker"]),
        },
    )


# ---------------------------------------------------------------------------
# VAL-TYPEALIAS-001: primary cases replayed through the legacy and relocated names
# ---------------------------------------------------------------------------

HANDLERS_PKG = "aragora.server.handlers"
MODULE_NAME = "spend_analytics"
RELOCATED_AREA = "analytics"
REPLAY_LEGS = ("legacy", "relocated")
NOT_APPLICABLE = "not applicable: flat tree, relocated destination absent"
_PARAMETER_SET = type(pytest.param(None))
_LABEL_RE = re.compile(r"[A-Za-z0-9_.]+")

# Every parametrized case of these tests is replayed unless ``REPLAY_EXCLUSIONS`` names it.
REPLAY_SOURCES: list[Any] = [
    test_TYPEADMIN_008_workspace_resolution,
    test_TYPEADMIN_008_forecast_days,
    test_TYPEADMIN_008_routes_close_loops,
    test_TYPEADMIN_008_precedence_and_dispatch,
    test_TYPEADMIN_008_service_error_closes_loop,
    test_TYPEADMIN_008_real_credentials,
]

REPLAY_EXCLUSIONS: dict[str, str] = {
    "TYPEADMIN_008_service_error_closes_loop": (
        "targeted operation fault: analytics.get_spend_trend raises"
    ),
}


@dataclass(frozen=True)
class ReplayCase:
    module: str
    label: str
    function: Any
    arguments: dict[str, Any]
    marks: tuple[Any, ...]
    excluded: str | None


def _param_sets(function: Any) -> list[tuple[str, dict[str, Any], list[Any]]]:
    """``(label, arguments, marks)`` for every parametrized call of ``function``."""
    combos: list[tuple[list[str], dict[str, Any], list[Any]]] = [([], {}, [])]
    for mark in getattr(function, "pytestmark", []):
        if mark.name != "parametrize":
            continue
        names = mark.args[0]
        names = [n.strip() for n in names.split(",")] if isinstance(names, str) else list(names)
        ids = mark.kwargs.get("ids")
        expanded = []
        for index, value in enumerate(mark.args[1]):
            param_id, param_marks = None, []
            if isinstance(value, _PARAMETER_SET):
                param_id, param_marks, value = value.id, list(value.marks), value.values
            elif len(names) == 1:
                value = (value,)
            if param_id is None and ids is not None:
                param_id = ids[index]
            if param_id is None:
                param_id = "-".join(
                    item for item in value if isinstance(item, str) and _LABEL_RE.fullmatch(item)
                )
            expanded.append((param_id, dict(zip(names, value, strict=True)), param_marks))
        combos = [
            (labels + [param_id], {**arguments, **extra}, marks + extra_marks)
            for labels, arguments, marks in combos
            for param_id, extra, extra_marks in expanded
        ]
    return [("-".join(labels), arguments, marks) for labels, arguments, marks in combos]


def replay_cases() -> list[ReplayCase]:
    """The derived replay list: every source case, with its exclusion reason if excluded."""
    cases = []
    for function in REPLAY_SOURCES:
        short = function.__name__.removeprefix("test_")
        inherited = [m for m in getattr(function, "pytestmark", []) if m.name != "parametrize"]
        for param_label, arguments, marks in _param_sets(function):
            label = f"{short}.{param_label}" if param_label else short
            cases.append(
                ReplayCase(
                    module=MODULE_NAME,
                    label=label,
                    function=function,
                    arguments=arguments,
                    marks=tuple(inherited + marks),
                    excluded=REPLAY_EXCLUSIONS.get(label, REPLAY_EXCLUSIONS.get(short)),
                )
            )
    ids = [f"{case.module}:{case.label}" for case in cases]
    assert len(ids) == len(set(ids)), "replay case ids must be unique"
    return cases


def tree_root() -> Path:
    env_root = os.environ.get("TYPING_SNAPSHOT_ROOT")
    if env_root:
        return Path(env_root).resolve()
    return Path(aragora.__file__).resolve().parents[1]


_FIXTURE_TYPE = type(spend)


class _LegFixtures:
    """Builds one leg's fixtures from this module's own fixture functions."""

    def __init__(self, builtins: dict[str, Any]) -> None:
        self.values = dict(builtins)
        self.teardown: list[Any] = []

    def resolve(self, name: str) -> Any:
        if name not in self.values:
            if not isinstance(globals().get(name), _FIXTURE_TYPE):
                raise AssertionError(f"replay leg cannot build fixture {name!r}")
            function = globals()[name].__wrapped__
            kwargs = {arg: self.resolve(arg) for arg in inspect.signature(function).parameters}
            value = function(**kwargs)
            if inspect.isgenerator(value):
                self.teardown.append(value)
                value = next(value)
            self.values[name] = value
        return self.values[name]

    def close(self) -> None:
        while self.teardown:
            next(self.teardown.pop(), None)


def _run_leg(replay: ReplayCase, leg: str, caplog: Any) -> dict[str, Any]:
    """Run one source case with fresh fixtures, importing through the leg's module name."""
    from aragora.rbac.checker import get_permission_checker

    root = tree_root()
    leg_id = f"{replay.module}:{replay.label}:{leg}"
    relocated_path = root / "aragora" / "server" / "handlers" / RELOCATED_AREA / f"{MODULE_NAME}.py"
    if leg == "relocated" and not relocated_path.exists():
        return {"id": leg_id, "applicable": False, "status": NOT_APPLICABLE, "error_object": None}

    prefix = f"{HANDLERS_PKG}.{RELOCATED_AREA}" if leg == "relocated" else HANDLERS_PKG
    import_name = f"{prefix}.{MODULE_NAME}"
    target = importlib.import_module(import_name)
    if leg == "relocated":
        assert Path(target.__file__ or "").resolve() == relocated_path.resolve()
    records: list[tuple[str, str]] = []
    error: BaseException | None = None
    # Both legs replay the same client-IP sequence, so the module limiter keyed by
    # client IP and the process-wide permission cache start empty for each leg.
    target._spend_limiter.clear()
    get_permission_checker().clear_cache()
    caplog.clear()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setitem(globals(), "spend_module", target)
        monkeypatch.setitem(globals(), "_ip_counter", itertools.count(1))
        fixtures = _LegFixtures(
            {
                "monkeypatch": monkeypatch,
                "caplog": caplog,
                "record_property": lambda key, value: records.append((key, value)),
            }
        )
        try:
            kwargs = {
                name: fixtures.resolve(name)
                for name in inspect.signature(replay.function).parameters
                if name not in replay.arguments
            }
            try:
                replay.function(**kwargs, **replay.arguments)
            except (Exception, pytest.fail.Exception) as exc:
                error = exc
        finally:
            fixtures.close()
    return {
        "id": leg_id,
        "applicable": True,
        "import_name": import_name,
        "module": target.__name__,
        "module_file": str(Path(target.__file__ or "").resolve().relative_to(root)),
        "outcome": "passed" if error is None else "failed",
        "error": None
        if error is None
        else {"type": type(error).__name__, "message": (str(error).splitlines() or [""])[0]},
        "observations": [json.loads(value) for key, value in records if key == "observation"],
        "error_object": error,
    }


def _paired_result(leg: dict[str, Any]) -> dict[str, Any]:
    keys = ("module", "module_file", "outcome", "error", "observations")
    return {key: leg[key] for key in keys}


@pytest.mark.parametrize(
    "replay",
    [
        pytest.param(case, id=f"{case.module}:{case.label}", marks=case.marks)
        for case in replay_cases()
        if case.excluded is None
    ],
)
def test_TYPEALIAS_001_replay(
    replay: ReplayCase, caplog: pytest.LogCaptureFixture, record_property: Any
) -> None:
    legacy, relocated = (_run_leg(replay, leg, caplog) for leg in REPLAY_LEGS)
    observation: dict[str, Any] = {
        "module": replay.module,
        "case": replay.label,
        "source": replay.function.__name__,
        "legs": [
            {key: value for key, value in leg.items() if key != "error_object"}
            for leg in (legacy, relocated)
        ],
    }
    paired_equal = not relocated["applicable"] or _paired_result(relocated) == _paired_result(
        legacy
    )
    observation["paired_equal"] = paired_equal if relocated["applicable"] else NOT_APPLICABLE
    observe(record_property, observation)
    assert paired_equal, observation
    if legacy["error_object"] is not None:
        raise legacy["error_object"]

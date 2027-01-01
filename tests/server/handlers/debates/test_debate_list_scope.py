"""Debate lists, search, running debates and debate history stay inside the caller's org.

Uses a real ``DebateStorage``, real access tokens and the real permission
checks, with the static API token both unset and set.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from aragora.billing.jwt_auth import create_access_token, extract_user_from_request
from aragora.rbac.decorators import PermissionDeniedError
from aragora.rbac.models import AuthorizationContext
from aragora.server.handlers.admin.cache import clear_cache
from aragora.server.handlers.admin.system import SystemHandler
from aragora.server.handlers.debates import DebatesHandler
from aragora.storage.debate_storage import DebateStorage

pytestmark = pytest.mark.no_auto_auth

ORG_A, ORG_B = "org-a", "org-b"
STATIC_TOKEN = "static-token-for-tests"  # noqa: S105 - not a credential

LIST_PATHS = ("/api/debates", "/api/v1/debates")
SEARCH_PATHS = ("/api/search", "/api/v1/search", "/api/debates/search")
ACTIVE_PATH = "/api/v1/debates/active"
HISTORY_PATH = "/api/v1/history/debates"
SUMMARY_PATH = "/api/v1/history/summary"


@pytest.fixture(autouse=True)
def _fresh_cache_and_limits(monkeypatch):
    from aragora.server.middleware.rate_limit import decorators as rate_limit_decorators
    from aragora.server.middleware.rate_limit.limiter import RateLimitResult
    from aragora.server.middleware.rate_limit.registry import reset_rate_limiters

    monkeypatch.setattr(
        rate_limit_decorators,
        "check_user_rate_limit",
        lambda *a, **k: RateLimitResult(allowed=True, remaining=99, limit=100, key="test"),
    )
    reset_rate_limiters()
    clear_cache()
    yield
    clear_cache()
    reset_rate_limiters()


@pytest.fixture(params=[None, STATIC_TOKEN], ids=["no-api-token", "api-token-set"])
def api_token(request, monkeypatch) -> str | None:
    from aragora.server.auth import auth_config

    monkeypatch.setattr(auth_config, "api_token", request.param)
    monkeypatch.setattr(auth_config, "enabled", request.param is not None)
    return request.param


@pytest.fixture
def running_debates():
    from aragora.server.state import StateManager, get_state_manager
    from aragora.services import ServiceRegistry

    registry, inherited, owned = ServiceRegistry.get(), get_state_manager(), StateManager()
    registry.unregister(StateManager)
    registry.register(StateManager, owned)
    owned.register_debate("run-a", "Topic run-a", ["x"], metadata={"org_id": ORG_A})
    owned.register_debate("run-b", "Topic run-b", ["x"], metadata={"org_id": ORG_B})
    owned.register_debate("run-none", "Topic run-none", ["x"])
    try:
        yield owned
    finally:
        registry.unregister(StateManager)
        registry.register(StateManager, inherited)
        owned.shutdown()


@pytest.fixture
def storage(tmp_path) -> DebateStorage:
    store = DebateStorage(str(tmp_path / "debates.db"))
    for debate_id, org_id in (
        ("deb-a", ORG_A),
        ("deb-public-a", ORG_A),
        ("deb-b", ORG_B),
        ("deb-none", None),
    ):
        store.save_dict(
            {
                "id": debate_id,
                "task": f"Topic {debate_id}",
                "agents": ["x"],
                "messages": [],
                "consensus_reached": True,
                "confidence": 0.9,
            },
            org_id=org_id,
        )
    assert store.set_public("deb-public-a", True)
    return store


@pytest.fixture
def get(storage, tmp_path, api_token, running_debates):
    """``get(path, org=..., role=...)`` sends one GET; ``signed_in=False`` sends no token."""
    ctx = {"storage": storage, "nomic_dir": tmp_path, "user_store": None}
    debates, system = DebatesHandler(ctx), SystemHandler(ctx)

    def _get(
        path: str,
        query: dict[str, Any] | None = None,
        *,
        org: str | None = None,
        role: str = "owner",
        signed_in: bool = True,
        bearer: str | None = None,
    ):
        headers = {"Host": "localhost"}
        if signed_in and bearer is None:
            bearer = create_access_token(f"user-{org}-{role}", "user@example.test", org, role)
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        request = SimpleNamespace(
            command="GET", headers=headers, client_address=("127.0.0.1", 4000), path=path
        )
        # The handler registry attaches this before it dispatches a request.
        user = extract_user_from_request(request)
        request._auth_context = (
            AuthorizationContext(
                user_id=user.user_id, org_id=user.org_id, roles={user.role}, permissions=set()
            )
            if user.is_authenticated
            else None
        )
        handler = system if "/history/" in path else debates
        return handler.handle(path, dict(query or {}), request)

    return _get


def _body(result) -> dict[str, Any]:
    return json.loads(result.body)


def _topics(result) -> set[str]:
    body = _body(result)
    rows = body.get("debates", body.get("results"))
    return {row.get("task") or row["topic"] for row in rows}


OWN = {ORG_A: {"Topic deb-a", "Topic deb-public-a"}, ORG_B: {"Topic deb-b"}}
OPEN = {"Topic deb-public-a", "Topic deb-none"}


# Search refuses everyone once the static API token is configured.
without_api_token = pytest.mark.parametrize(
    "api_token", [None], indirect=True, ids=["no-api-token"]
)
with_api_token = pytest.mark.parametrize(
    "api_token", [STATIC_TOKEN], indirect=True, ids=["api-token-set"]
)


@pytest.mark.parametrize("org", [ORG_A, ORG_B])
class TestMembersSeeOnlyTheirOrg:
    @pytest.mark.parametrize("role", ["owner", "member"])
    @pytest.mark.parametrize("path", LIST_PATHS)
    def test_list(self, get, org, role, path):
        result = get(path, org=org, role=role)

        assert result.status_code == 200
        assert _topics(result) == OWN[org]
        assert _body(result)["total"] == len(OWN[org])

    @without_api_token
    @pytest.mark.parametrize("path", SEARCH_PATHS)
    @pytest.mark.parametrize("query", [{"q": "Topic"}, {"query": "Topic"}, {}])
    def test_search(self, get, org, path, query):
        result = get(path, query, org=org)

        assert result.status_code == 200
        assert _topics(result) == OWN[org]
        assert _body(result)["total"] == len(OWN[org])

    def test_running_debates(self, get, org):
        assert _topics(get(ACTIVE_PATH, org=org)) == {f"Topic run-{org[-1]}"}

    def test_history(self, get, org):
        assert _topics(get(HISTORY_PATH, org=org)) == OWN[org]
        assert _body(get(SUMMARY_PATH, org=org))["total_debates"] == len(OWN[org])


@pytest.fixture(params=["signed-out", "no-org"])
def outsider(request) -> dict[str, Any]:
    return {"signed_in": False} if request.param == "signed-out" else {"org": None}


class TestCallersWithoutAnOrgSeeOnlyOpenDebates:
    """Open means shared publicly or saved without an org, as on a server without accounts."""

    @pytest.mark.parametrize("path", LIST_PATHS)
    def test_list(self, get, outsider, path):
        result = get(path, **outsider)

        assert _topics(result) == OPEN
        assert (_body(result)["total"], _body(result)["has_more"]) == (len(OPEN), False)

    def test_list_pages_over_open_debates_only(self, get, outsider):
        pages = [
            get("/api/v1/debates", {"limit": "1", "offset": str(n)}, **outsider) for n in range(3)
        ]

        assert [len(_topics(page)) for page in pages] == [1, 1, 0]
        assert set().union(*map(_topics, pages)) == OPEN
        assert [_body(page)["has_more"] for page in pages] == [True, False, False]

    @without_api_token
    @pytest.mark.parametrize("path", SEARCH_PATHS)
    @pytest.mark.parametrize("query", [{"q": "Topic"}, {"query": "deb-"}, {}])
    def test_search(self, get, outsider, path, query):
        result = get(path, query, **outsider)

        assert _topics(result) == OPEN
        assert _body(result)["total"] == len(OPEN)

    def test_running_debates(self, get, outsider):
        assert _topics(get(ACTIVE_PATH, **outsider)) == {"Topic run-none"}

    def test_history(self, get, outsider, api_token):
        if api_token is not None and not outsider.get("signed_in", True):
            for path in (HISTORY_PATH, SUMMARY_PATH):
                with pytest.raises(PermissionDeniedError):
                    get(path, **outsider)
            return
        assert _topics(get(HISTORY_PATH, **outsider)) == OPEN
        assert _body(get(SUMMARY_PATH, **outsider))["total_debates"] == len(OPEN)


@with_api_token
def test_static_api_token_names_no_org(get, api_token):
    assert _topics(get("/api/v1/debates", bearer=api_token)) == OPEN
    assert _topics(get(ACTIVE_PATH, bearer=api_token)) == {"Topic run-none"}


@with_api_token
@pytest.mark.parametrize("path", SEARCH_PATHS)
def test_search_stays_refused_with_an_api_token(get, api_token, path):
    for caller in ({"org": ORG_A}, {"org": ORG_B}, {"org": None}, {"signed_in": False}):
        with pytest.raises(PermissionDeniedError):
            get(path, {"q": "Topic"}, **caller)


@pytest.mark.parametrize("path", ["/api/v1/debates", HISTORY_PATH, SUMMARY_PATH])
def test_cached_answers_never_cross_orgs(get, path):
    first = get(path, org=ORG_A)
    other = get(path, org=ORG_B)
    no_org = get(path, org=None)

    assert get(path, org=ORG_A).body == first.body
    assert first.body != other.body
    assert b"Topic deb-a" not in other.body
    assert b"Topic deb-a" not in no_org.body


@without_api_token
def test_cached_searches_never_cross_orgs(get):
    first = get("/api/v1/search", {"q": "Topic"}, org=ORG_A)

    assert b"Topic deb-a" not in get("/api/v1/search", {"q": "Topic"}, org=ORG_B).body
    assert b"Topic deb-a" not in get("/api/v1/search", {"q": "Topic"}, signed_in=False).body
    assert get("/api/v1/search", {"q": "Topic"}, org=ORG_A).body == first.body


def test_history_loop_filter_stays_inside_the_org(get, storage, monkeypatch):
    rows = {
        ORG_A: [SimpleNamespace(task="Topic deb-a", loop_id="loop-1")],
        None: [SimpleNamespace(task="Topic deb-b", loop_id="loop-1")],
    }
    monkeypatch.setattr(
        storage, "list_recent", lambda limit=20, org_id=None, offset=0: rows[org_id]
    )

    assert _topics(get(HISTORY_PATH, {"loop_id": "loop-1"}, org=ORG_A)) == {"Topic deb-a"}


@pytest.mark.parametrize("path", ["/api/v1/debates", HISTORY_PATH, SUMMARY_PATH])
def test_store_that_cannot_filter_lists_nothing(get, storage, monkeypatch, path):
    monkeypatch.delattr(type(storage), "list_readable")

    result = get(path, org=None)

    assert result.status_code == 500
    assert b"Topic" not in result.body

"""Knowledge fact HTTP routes bind the authenticated organization or fail closed (v2 and v1)."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from aragora.billing.jwt_auth import create_access_token
from aragora.knowledge import FactFilters, FactStore, ScopedFactStore
from aragora.knowledge.fact_store import OrgScopeRequiredError

V2 = "/api/v2/knowledge-base"


@pytest.fixture(params=["api-token-unset", "api-token-set"])
def world(request, tmp_path, monkeypatch):
    if request.param == "api-token-set":
        monkeypatch.setenv("ARAGORA_API_TOKEN", "static-token-" + "x" * 32)
    else:
        monkeypatch.delenv("ARAGORA_API_TOKEN", raising=False)
    from aragora.storage.user_store import UserStore

    users = UserStore(tmp_path / "users.db")
    callers = {}
    for name in ("acme", "beta"):
        owner = users.create_user(f"owner@{name}.example", "x" * 64, "s" * 32, role="owner")
        org = users.create_organization(name.title(), owner.id, slug=name)
        users.update_user(owner.id, org_id=org.id, role="owner")
        callers[name] = SimpleNamespace(user_id=owner.id, email=owner.email, org_id=org.id)
    loner = users.create_user("loner@example.com", "x" * 64, "s" * 32, role="owner")
    callers["no-org"] = SimpleNamespace(user_id=loner.id, email=loner.email, org_id=None)
    fresh = users.get_user_by_id(callers["beta"].user_id)
    api_key = fresh.generate_api_key(expires_days=30)
    users.update_user(
        fresh.id,
        api_key_hash=fresh.api_key_hash,
        api_key_prefix=fresh.api_key_prefix,
        api_key_created_at=fresh.api_key_created_at,
        api_key_expires_at=fresh.api_key_expires_at,
    )
    store = FactStore(db_path=tmp_path / "knowledge.db")
    acme_fact = ScopedFactStore(store, callers["acme"].org_id).add_fact(
        "Acme acquires Northwind", "acme-research"
    )
    return SimpleNamespace(
        users=users, store=store, callers=callers, acme_fact=acme_fact, key=api_key
    )


def _token(world, who: str) -> str:
    c = world.callers[who]
    return create_access_token(c.user_id, c.email, c.org_id, "owner")


def _rows(store: FactStore) -> tuple[int, int]:
    with sqlite3.connect(store.db_path) as conn:
        return (
            conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM facts_fts").fetchone()[0],
        )


def _acme_view(world) -> list[tuple[str, str, str]]:
    acme = ScopedFactStore(world.store, world.callers["acme"].org_id)
    facts = acme.list_facts(FactFilters(include_superseded=True, limit=1000))
    return sorted((f.id, f.statement, f.workspace_id) for f in facts)


def _v2(world) -> TestClient:
    from aragora.knowledge import InMemoryEmbeddingService, SimpleQueryEngine
    from aragora.server.fastapi import create_app

    app = create_app()
    engine = SimpleQueryEngine(fact_store=world.store, embedding_service=InMemoryEmbeddingService())
    app.state.context = {
        "fact_store": world.store,
        "query_engine": engine,
        "user_store": world.users,
    }
    app.state.user_store = world.users
    return TestClient(app, raise_server_exceptions=False)


class _Request:
    def __init__(self, world, bearer: str, body: dict | None = None) -> None:
        self.user_store = world.users
        raw = json.dumps(body or {}).encode()
        self.headers = {
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
            "Content-Length": str(len(raw) if body is not None else 0),
        }
        self.rfile = io.BytesIO(raw)
        self.client_address = ("127.0.0.1", 50000)
        self.command, self.path = "POST", "/api/v1/knowledge/facts"


def _v1(world, org_id: str | None = None):
    from aragora.rbac.models import AuthorizationContext
    from aragora.server.handlers.knowledge_base.handler import KnowledgeHandler

    handler = KnowledgeHandler({"user_store": world.users, "fact_store": world.store})
    handler._fact_store = world.store
    handler._auth_context = AuthorizationContext(  # type: ignore[attr-defined]
        user_id="u", org_id=org_id, roles={"owner"}, permissions={"*"}
    )
    return handler


def _body(result) -> dict:
    return json.loads(result.body)


def _v1_code(payload: dict) -> str | None:
    error = payload.get("error")
    return (
        payload.get("error_code")
        or payload.get("code")
        or (error.get("code") if isinstance(error, dict) else None)
    )


def test_v2_cross_org_name_creates_into_the_callers_own_org(world) -> None:
    before = _acme_view(world)
    body = {"statement": "Acme acquires Northwind", "workspace_id": "acme-research"}
    r = _v2(world).post(
        V2 + "/facts", json=body, headers={"Authorization": f"Bearer {_token(world, 'beta')}"}
    )
    assert r.status_code == 201, r.text
    assert r.json()["id"] != world.acme_fact.id
    stored = ScopedFactStore(world.store, world.callers["beta"].org_id).get_fact(r.json()["id"])
    assert stored is not None and stored.workspace_id == "acme-research"
    assert _acme_view(world) == before


def test_v1_cross_org_name_creates_into_the_callers_own_org(world) -> None:
    before = _acme_view(world)
    body = {"statement": "Acme acquires Northwind", "workspace_id": "acme-research"}
    result = _v1(world)._handle_create_fact(_Request(world, _token(world, "beta"), body))
    assert result.status_code == 201, result.body
    created = _body(result)
    created = created.get("data", created)
    assert created["id"] != world.acme_fact.id
    stored = ScopedFactStore(world.store, world.callers["beta"].org_id).get_fact(created["id"])
    assert stored is not None and stored.workspace_id == "acme-research"
    assert _acme_view(world) == before


def test_callers_without_an_org_get_403_and_no_row(world) -> None:
    before = _rows(world.store)
    client, bearer = _v2(world), _token(world, "no-org")
    hdr = {"Authorization": f"Bearer {bearer}"}
    # The stored owner role gives nothing beyond a member's without an organization
    denied = (403, {"detail": "Permission denied: knowledge:write"})
    r = client.post(
        V2 + "/facts", json={"statement": "Orphan", "workspace_id": "default"}, headers=hdr
    )
    assert (r.status_code, r.json()) == denied
    items = [{"statement": "Orphan import", "workspace_id": "default"}]
    r = client.post(V2 + "/import", json={"facts": items}, headers=hdr)
    assert (r.status_code, r.json()) == denied
    result = _v1(world)._handle_create_fact(_Request(world, bearer, {"statement": "Orphan v1"}))
    assert result.status_code == 403 and _v1_code(_body(result)) == "knowledge_org_required"
    assert _rows(world.store) == before


def test_v2_import_binds_the_org_and_scopes_skip_existing(world) -> None:
    beta = world.callers["beta"].org_id
    items = [
        {
            "id": world.acme_fact.id,
            "statement": "Acme acquires Northwind",
            "workspace_id": "acme-research",
        },
        {"statement": "Beta pilot starts in December", "workspace_id": "acme-research"},
    ]
    hdr = {"Authorization": f"Bearer {_token(world, 'beta')}"}
    before = _acme_view(world)
    r = _v2(world).post(
        V2 + "/import", json={"facts": items, "merge_strategy": "skip_existing"}, headers=hdr
    )
    assert r.status_code == 201, r.text
    assert (r.json()["imported"], r.json()["skipped"], r.json()["errors"]) == (2, 0, 0)
    beta_facts = ScopedFactStore(world.store, beta).list_facts(
        FactFilters(workspace_id="acme-research")
    )
    assert len(beta_facts) == 2 and all(f.org_id == beta for f in beta_facts)
    assert _acme_view(world) == before


def test_v2_retries_reuse_the_callers_fact_and_never_another_orgs(world) -> None:
    beta = world.callers["beta"].org_id
    before = _acme_view(world)
    body = {"statement": "Acme acquires Northwind", "workspace_id": "acme-research"}
    client, hdr = _v2(world), {"Authorization": f"Bearer {_token(world, 'beta')}"}
    created = [client.post(V2 + "/facts", json=body, headers=hdr) for _ in range(2)]
    assert [r.status_code for r in created] == [201, 201], created[-1].text
    fact_id = created[0].json()["id"]
    assert created[1].json()["id"] == fact_id != world.acme_fact.id

    request = {"facts": [body], "merge_strategy": "skip_existing"}
    imported = [client.post(V2 + "/import", json=request, headers=hdr) for _ in range(2)]
    counts = [(r.status_code, r.json()["imported"], r.json()["skipped"]) for r in imported]
    assert counts == [(201, 0, 1), (201, 0, 1)], imported[-1].text
    beta_facts = ScopedFactStore(world.store, beta).list_facts(
        FactFilters(include_superseded=True, limit=1000)
    )
    assert [f.id for f in beta_facts] == [fact_id]
    assert _acme_view(world) == before


def test_v2_import_body_requires_an_org(world) -> None:
    from aragora.rbac.models import AuthorizationContext
    from aragora.server.fastapi.middleware.error_handling import APIError
    from aragora.server.fastapi.routes import knowledge_base as routes

    before = _rows(world.store)
    request = routes.ImportRequest(
        facts=[{"statement": "Orphan import"}],
        workspace_id="default",
        merge_strategy="skip_existing",
    )
    with pytest.raises(APIError) as raised:
        asyncio.run(
            routes.import_knowledge_base(
                body=request,
                auth=AuthorizationContext(user_id=world.callers["no-org"].user_id, org_id=None),
                store=world.store,
            )
        )
    assert (raised.value.status_code, raised.value.code) == (403, "knowledge_org_required")
    assert _rows(world.store) == before


# Routes naming a fact answer 404 to another org; the others answer 200 without its facts.
V2_FACT_ROUTES = [
    ("GET", "/facts", None),
    ("GET", "/facts?workspace_id=acme-research", None),
    ("GET", "/facts/{fid}", None),
    ("PUT", "/facts/{fid}", {"confidence": 0.9}),
    ("DELETE", "/facts/{fid}", None),
    ("POST", "/facts/{fid}/verify", None),
    ("GET", "/facts/{fid}/contradictions", None),
    ("GET", "/facts/{fid}/relations", None),
    ("POST", "/facts/{fid}/relations", {"target_fact_id": "{fid}", "relation_type": "supports"}),
    (
        "POST",
        "/facts/relations",
        {"source_fact_id": "{fid}", "target_fact_id": "{fid}", "relation_type": "supports"},
    ),
    ("POST", "/query", {"question": "Who buys Northwind?", "workspace_id": "acme-research"}),
    ("GET", "/stats", None),
    ("GET", "/export", None),
]


@pytest.mark.parametrize(("method", "path", "body"), V2_FACT_ROUTES)
def test_v2_fact_routes_never_reach_another_orgs_fact(world, method, path, body) -> None:
    fid = world.acme_fact.id
    payload = json.loads(json.dumps(body).replace("{fid}", fid)) if body else None
    before = _acme_view(world)
    for bearer in (_token(world, "beta"), world.key):
        hdr = {"Authorization": f"Bearer {bearer}"}
        r = _v2(world).request(method, V2 + path.replace("{fid}", fid), json=payload, headers=hdr)
        assert r.status_code == (404 if path.startswith("/facts/") else 200), r.text
        assert world.acme_fact.statement not in r.text
        if not path.startswith("/facts/"):
            assert fid not in r.text
        assert _acme_view(world) == before


@pytest.mark.parametrize(("method", "path", "body"), V2_FACT_ROUTES)
def test_v2_fact_routes_never_reach_an_unassigned_legacy_fact(world, method, path, body) -> None:
    fid = world.acme_fact.id
    with sqlite3.connect(world.store.db_path) as conn:
        conn.execute("UPDATE facts SET org_id = NULL WHERE id = ?", (fid,))
    payload = json.loads(json.dumps(body).replace("{fid}", fid)) if body else None
    hdr = {"Authorization": f"Bearer {_token(world, 'acme')}"}
    r = _v2(world).request(method, V2 + path.replace("{fid}", fid), json=payload, headers=hdr)
    assert r.status_code == (404 if path.startswith("/facts/") else 200), r.text
    assert world.acme_fact.statement not in r.text
    with sqlite3.connect(world.store.db_path) as conn:
        row = conn.execute("SELECT org_id, confidence FROM facts WHERE id = ?", (fid,)).fetchone()
    assert row == (None, world.acme_fact.confidence)


@pytest.mark.parametrize(("method", "path", "body"), V2_FACT_ROUTES)
def test_v2_fact_routes_serve_the_callers_own_org(world, method, path, body) -> None:
    fid = world.acme_fact.id
    payload = json.loads(json.dumps(body).replace("{fid}", fid)) if body else None
    hdr = {"Authorization": f"Bearer {_token(world, 'acme')}"}
    r = _v2(world).request(method, V2 + path.replace("{fid}", fid), json=payload, headers=hdr)
    assert 200 <= r.status_code < 300, r.text


def _v1_scoped_calls(handler, fid: str, req):
    rel = {"source_fact_id": fid, "target_fact_id": fid, "relation_type": "supports"}
    return {
        "list": (lambda: handler._handle_list_facts({}, req(None)), 200),
        "get": (lambda: handler._handle_get_fact(fid, req(None)), 404),
        "update": (lambda: handler._handle_update_fact(fid, req({"confidence": 0.9})), 404),
        "delete": (lambda: handler._handle_delete_fact(fid, req(None)), 404),
        "contradictions": (lambda: handler._handle_get_contradictions(fid, req(None)), 404),
        "relations": (lambda: handler._handle_get_relations(fid, {}, req(None)), 404),
        "add_relation": (lambda: handler._handle_add_relation(fid, req(rel)), 404),
        "add_relation_bulk": (lambda: handler._handle_add_relation_bulk(req(rel)), 404),
        "stats": (lambda: handler._handle_stats(None, req(None)), 200),
    }


@pytest.mark.parametrize(
    "route",
    [
        "list",
        "get",
        "update",
        "delete",
        "contradictions",
        "relations",
        "add_relation",
        "add_relation_bulk",
        "stats",
    ],
)
def test_v1_fact_routes_never_reach_another_orgs_fact(world, route) -> None:
    before = _acme_view(world)
    for bearer in (_token(world, "beta"), world.key):
        handler = _v1(world)
        call, status = _v1_scoped_calls(
            handler, world.acme_fact.id, lambda b, bearer=bearer: _Request(world, bearer, b)
        )[route]
        result = call()
        assert result.status_code == status, result.body
        assert b"Northwind" not in result.body
        assert _acme_view(world) == before


def test_mound_fact_sync_route_is_closed_and_writes_no_node(world) -> None:
    from aragora.server.handlers.knowledge_base.mound.sync import SyncOperationsMixin

    mound = MagicMock()
    host = SimpleNamespace(_get_mound=lambda: mound, _auth_context=_v1(world)._auth_context)
    result = SyncOperationsMixin._handle_sync_facts(
        host, _Request(world, _token(world, "acme"), {})
    )
    assert result.status_code == 403
    assert _v1_code(_body(result)) == "knowledge_fact_access_closed"
    assert mound.mock_calls == []


def test_ara_api_keys_create_facts_in_the_key_owners_org(world) -> None:
    body = {"statement": "Key-authenticated create", "workspace_id": "default"}
    r = _v2(world).post(V2 + "/facts", json=body, headers={"Authorization": f"Bearer {world.key}"})
    assert r.status_code == 201, r.text
    fact_id = r.json()["id"]
    assert ScopedFactStore(world.store, world.callers["beta"].org_id).get_fact(fact_id) is not None
    assert ScopedFactStore(world.store, world.callers["acme"].org_id).get_fact(fact_id) is None
    result = _v1(world)._handle_create_fact(_Request(world, world.key, body))
    assert result.status_code == 201, result.body


def _world_store(world) -> FactStore:
    return FactStore(db_path=world.store.db_path)


def _assert_unscoped_world_store(store, world) -> None:
    assert isinstance(store, FactStore) and not isinstance(store, ScopedFactStore)
    assert store.db_path == world.store.db_path


def _assert_only_operator_sees(world, fid: str, rows: tuple[int, int]) -> None:
    acme = world.callers["acme"].org_id
    stored = ScopedFactStore(world.store, acme).get_fact(fid)
    assert stored is not None and stored.org_id == acme
    assert ScopedFactStore(world.store, world.callers["beta"].org_id).get_fact(fid) is None
    with pytest.raises(OrgScopeRequiredError):
        world.store.get_fact(fid)
    assert _rows(world.store) == rows


def test_v2_default_provider_scopes_reads_to_the_creators_org(world, monkeypatch) -> None:
    from aragora.server.fastapi.routes import knowledge_base as routes

    monkeypatch.setattr(routes, "_fact_store_instance", None)
    monkeypatch.setattr(routes, "FactStore", lambda: _world_store(world))
    client = _v2(world)
    client.app.state.context.pop("fact_store")  # type: ignore[attr-defined]
    acme = {"Authorization": f"Bearer {_token(world, 'acme')}"}
    beta = {"Authorization": f"Bearer {_token(world, 'beta')}"}
    before = _rows(world.store)
    body = {"statement": "Acme renews Contoso", "workspace_id": "acme-research"}
    r = client.post(V2 + "/facts", json=body, headers=acme)
    assert r.status_code == 201, r.text
    _assert_unscoped_world_store(routes._fact_store_instance, world)
    fid, after = r.json()["id"], _rows(world.store)
    assert after[0] == before[0] + 1
    assert client.get(f"{V2}/facts/{fid}", headers=acme).status_code == 200
    for method in ("GET", "DELETE"):
        r = client.request(method, f"{V2}/facts/{fid}", headers=beta)
        assert r.status_code == 404 and "Contoso" not in r.text
    _assert_only_operator_sees(world, fid, after)


def test_v1_default_provider_scopes_reads_to_the_creators_org(world, monkeypatch) -> None:
    from aragora.server.handlers.knowledge_base import handler as handler_module

    monkeypatch.setattr(handler_module, "FactStore", lambda: _world_store(world))
    handler = _v1(world)
    handler._fact_store = None
    acme, beta = _token(world, "acme"), _token(world, "beta")
    before = _rows(world.store)
    body = {"statement": "Acme renews Contoso", "workspace_id": "acme-research"}
    result = handler._handle_create_fact(_Request(world, acme, body))
    assert result.status_code == 201, result.body
    _assert_unscoped_world_store(handler._fact_store, world)
    created = _body(result)
    fid, after = created.get("data", created)["id"], _rows(world.store)
    assert after[0] == before[0] + 1
    assert handler._handle_get_fact(fid, _Request(world, acme, None)).status_code == 200
    for result in (
        handler._handle_get_fact(fid, _Request(world, beta, None)),
        handler._handle_delete_fact(fid, _Request(world, beta, None)),
    ):
        assert result.status_code == 404 and b"Contoso" not in result.body
    _assert_only_operator_sees(world, fid, after)


def test_search_reads_only_the_callers_org_chunks_once_reopened(world) -> None:
    """GET /search stays closed here; once org scoping reopens it, it is scoped by verified auth."""
    from aragora.knowledge.embeddings import chunk_namespace
    from aragora.server.fastapi.routes.knowledge_base import _fact_access_closed

    client = _v2(world)
    app: Any = client.app
    service = app.state.context["query_engine"]._embedding_service
    for who in ("acme", "beta"):
        chunk = {"chunk_id": f"{who}-chunk", "document_id": who, "content": f"{who} invoices"}
        asyncio.run(service.embed_chunks([chunk], chunk_namespace("ws", world.callers[who].org_id)))

    def search(who: str, workspace_id: str = "ws") -> tuple[int, Any]:
        params = {"q": "invoices", "workspace_id": workspace_id}
        hdr = {"Authorization": f"Bearer {_token(world, who)}"}
        r = client.get(V2 + "/search", params=params, headers=hdr)
        if r.status_code != 200:
            return r.status_code, r.json().get("code")
        return 200, [(m["chunk_id"], m["workspace_id"]) for m in r.json()["results"]]

    assert search("acme") == (403, "knowledge_fact_access_closed")
    app.dependency_overrides[_fact_access_closed] = lambda: None
    assert search("acme") == (200, [("acme-chunk", "ws")])
    assert search("beta") == (200, [("beta-chunk", "ws")])
    assert search("beta", chunk_namespace("ws", world.callers["acme"].org_id)) == (200, [])
    assert search("no-org") == (403, "knowledge_org_required")

"""Debate explanations stay inside the org that owns the debate.

Uses a real ``DebateStorage``, real access tokens and the real permission
checks, with the static API token both unset and set.
"""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from typing import Any

import pytest

from aragora.billing.jwt_auth import create_access_token, extract_user_from_request
from aragora.rbac.decorators import PermissionDeniedError
from aragora.rbac.models import AuthorizationContext
from aragora.server.handlers.base import error_response
from aragora.server.handlers.decisions import explainability as explain_mod
from aragora.server.handlers.decisions import explainability_store as store_mod
from aragora.server.handlers.decisions.explainability import ExplainabilityHandler
from aragora.storage.debate_storage import DebateStorage

pytestmark = pytest.mark.no_auto_auth

ORG_A, ORG_B = "org-a", "org-b"
STATIC_TOKEN = "static-token-for-tests"  # noqa: S105 - not a credential
PRIVATE, PUBLIC, OTHER, UNOWNED, MISSING = "deb-a", "deb-public-a", "deb-b", "deb-none", "deb-x"
MARK = "private-text"

ENDPOINTS = ("explanation", "evidence", "votes/pivots", "counterfactuals", "explainability/export")
BATCH, COMPARE = "/api/v1/explainability/batch", "/api/v1/explainability/compare"
NOT_FOUND = {"error": "Debate not found", "code": "not_found"}

OUTSIDERS = {
    "other-org": {"org": ORG_B},
    "no-org": {"org": None},
    "signed-out": {"signed_in": False},
    "static-token": {"bearer": STATIC_TOKEN},
}


def _paths(debate_id: str) -> list[str]:
    return [
        *(f"/api/v1/debates/{debate_id}/{endpoint}" for endpoint in ENDPOINTS),
        f"/api/v1/explain/{debate_id}",
    ]


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    from aragora.server.handlers.utils.rate_limit import clear_all_limiters

    clear_all_limiters()
    explain_mod._decision_cache.clear()
    monkeypatch.setattr(store_mod, "_batch_store", store_mod.MemoryBatchJobStore())
    yield
    explain_mod._decision_cache.clear()
    clear_all_limiters()


@pytest.fixture(params=[None, STATIC_TOKEN], ids=["no-api-token", "api-token-set"], autouse=True)
def api_token(request, monkeypatch) -> str | None:
    from aragora.server.auth import auth_config

    monkeypatch.setattr(auth_config, "api_token", request.param)
    monkeypatch.setattr(auth_config, "enabled", request.param is not None)
    return request.param


@pytest.fixture
def storage(tmp_path, monkeypatch) -> DebateStorage:
    store = DebateStorage(str(tmp_path / "aragora_debates.db"))
    for debate_id, org_id in (
        (PRIVATE, ORG_A),
        (PUBLIC, ORG_A),
        (OTHER, ORG_B),
        (UNOWNED, None),
    ):
        text = f"{MARK} {debate_id}"
        store.save_dict(
            {
                "id": debate_id,
                "task": text,
                "agents": ["x", "y"],
                "messages": [],
                "proposals": {"x": f"{text} proposal"},
                "critiques": [],
                "votes": [],
                "final_answer": f"{text} answer",
                "consensus_reached": True,
                "confidence": 0.9,
            },
            org_id=org_id,
        )
    assert store.set_public(PUBLIC, True)
    monkeypatch.setattr("aragora.server.storage.get_debates_db", lambda: store)
    return store


@pytest.fixture
def call(storage, monkeypatch):
    """``call(path, body=None, org=...)`` sends one request as an owner of ``org``."""
    handler = ExplainabilityHandler({"storage": storage, "user_store": None})

    def _run_to_completion(job):
        import threading

        worker = threading.Thread(target=asyncio.run, args=(handler._process_batch(job),))
        worker.start()
        worker.join(timeout=30)

    monkeypatch.setattr(handler, "_start_batch_processing", _run_to_completion)

    def _call(
        path: str,
        body: dict[str, Any] | None = None,
        *,
        org: str | None = None,
        signed_in: bool = True,
        bearer: str | None = None,
    ):
        raw = json.dumps(body).encode() if body is not None else b""
        headers = {"Host": "localhost", "Content-Length": str(len(raw))}
        if signed_in and bearer is None:
            bearer = create_access_token(f"user-{org}", "user@example.test", org, "owner")
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        request = SimpleNamespace(
            command="POST" if body is not None else "GET",
            headers=headers,
            client_address=("127.0.0.1", 4000),
            path=path,
            rfile=io.BytesIO(raw),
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
        try:
            return asyncio.run(handler.handle(path, {}, request))
        except PermissionDeniedError:
            # The handler registry answers a denied permission with a 403.
            return error_response("Permission denied", 403)

    return _call


def _text(result) -> str:
    return result.body.decode() if isinstance(result.body, bytes) else str(result.body)


def _body(result) -> dict[str, Any]:
    return json.loads(result.body)


class TestOneDebate:
    @pytest.mark.parametrize("path", _paths(PRIVATE))
    def test_owner_reads_their_private_debate(self, call, path):
        assert call(path, org=ORG_A).status_code == 200

    def test_evidence_still_carries_the_debate_text_for_its_owner(self, call):
        assert MARK in _text(call(f"/api/v1/debates/{PRIVATE}/evidence", org=ORG_A))

    @pytest.mark.parametrize("caller", OUTSIDERS.values(), ids=OUTSIDERS)
    @pytest.mark.parametrize("path", _paths(PRIVATE))
    def test_outsiders_are_refused_even_when_the_answer_is_cached(self, call, path, caller):
        assert call(path, org=ORG_A).status_code == 200
        assert explain_mod._get_cached_decision(PRIVATE) is not None

        result = call(path, **caller)

        assert result.status_code in (401, 403, 404)
        assert MARK not in _text(result)

    def test_another_orgs_debate_looks_like_a_missing_one(self, call):
        for hidden, missing in zip(_paths(PRIVATE), _paths(MISSING), strict=True):
            for path in (hidden, missing):
                result = call(path, org=ORG_B)
                assert (result.status_code, _body(result)) == (404, NOT_FOUND), path

    @pytest.mark.parametrize("debate_id", [PUBLIC, UNOWNED])
    def test_public_and_unowned_debates_stay_open(self, call, debate_id, api_token):
        callers = [{"org": ORG_A}, {"org": ORG_B}]
        if api_token is None:
            callers += [{"org": None}, {"signed_in": False}]
        for caller in callers:
            for path in _paths(debate_id):
                assert call(path, **caller).status_code == 200, (path, caller)

    def test_unreadable_owner_and_deleted_debate_are_refused(self, call, storage, monkeypatch):
        path = f"/api/v1/debates/{PRIVATE}/explanation"
        assert call(path, org=ORG_A).status_code == 200

        def _broken(debate_id):
            raise OSError("disk unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(storage, "get_read_access", _broken)
            assert call(path, org=ORG_A).status_code == 404

        assert storage.delete_debate(PRIVATE)
        for caller in ({"org": ORG_A}, {"org": ORG_B}):
            assert call(path, **caller).status_code == 404


class TestBatch:
    def test_batch_reports_another_orgs_debate_like_a_missing_one(self, call):
        created = call(BATCH, {"debate_ids": [PRIVATE, OTHER, PUBLIC, UNOWNED, MISSING]}, org=ORG_B)
        assert created.status_code == 202

        results = call(_body(created)["results_url"], org=ORG_B)

        by_id = {r["debate_id"]: r for r in _body(results)["results"]}
        assert {d for d, r in by_id.items() if r["status"] == "success"} == {OTHER, PUBLIC, UNOWNED}
        assert by_id[PRIVATE]["status"] == by_id[MISSING]["status"] == "not_found"
        assert by_id[PRIVATE]["error"].replace(PRIVATE, MISSING) == by_id[MISSING]["error"]
        assert f"{MARK} {PRIVATE}" not in _text(results)

    @pytest.mark.parametrize("url", ["status_url", "results_url"])
    def test_only_the_creating_org_reads_a_batch(self, call, url):
        created = call(
            BATCH, {"debate_ids": [PRIVATE], "options": {"_owner_org_id": ORG_B}}, org=ORG_A
        )
        path = _body(created)[url]

        assert call(path, org=ORG_A).status_code == 200
        other, missing = call(path, org=ORG_B), call(f"{BATCH}/batch-x/status", org=ORG_B)
        assert (other.status_code, _body(other)) == (missing.status_code, _body(missing))
        assert other.status_code == 404
        for caller in OUTSIDERS.values():
            result = call(path, **caller)
            assert result.status_code in (401, 403, 404)
            assert MARK not in _text(result)

    def test_caller_without_an_org_gets_only_open_debates(self, call, api_token):
        if api_token is not None:
            pytest.skip("signed-out callers have no explainability permission once a token is set")
        created = call(BATCH, {"debate_ids": [PRIVATE, UNOWNED]}, signed_in=False)

        results = _body(call(_body(created)["results_url"], signed_in=False))["results"]

        assert {r["debate_id"]: r["status"] for r in results} == {
            PRIVATE: "not_found",
            UNOWNED: "success",
        }

    def test_batch_without_a_recorded_creator_is_hidden(self, call):
        explain_mod._save_batch_job(explain_mod.BatchJob(batch_id="batch-old", debate_ids=["d"]))

        for caller in ({"org": ORG_A}, {"org": ORG_B}):
            assert call(f"{BATCH}/batch-old/results", **caller).status_code == 404


class TestCompare:
    def test_compare_counts_another_orgs_debate_as_missing(self, call):
        mixed = call(COMPARE, {"debate_ids": [PRIVATE, OTHER, PUBLIC]}, org=ORG_B)
        alone = call(COMPARE, {"debate_ids": [PRIVATE, OTHER]}, org=ORG_B)
        owner = call(COMPARE, {"debate_ids": [PRIVATE, PUBLIC]}, org=ORG_A)

        assert _body(mixed)["debates_compared"] == [OTHER, PUBLIC]
        assert PRIVATE not in _text(mixed)
        assert alone.status_code == 404
        assert _body(owner)["debates_compared"] == [PRIVATE, PUBLIC]

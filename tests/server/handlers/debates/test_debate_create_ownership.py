"""Debate create paths persist the creator's org and default to private.

Covers inventory D0: ``POST /api/v1/debates``, ``/api/v1/debate``,
``/api/v1/debate-this`` and ``/api/v1/debates/batch`` stamp the authenticated
caller's org on the debate, ``DebateStorage`` writes ``org_id`` and
``is_public = 0`` for new rows, and only the share flow makes a debate public.
The FastAPI ``POST /api/v2/debates`` path is covered in
``tests/server/fastapi/test_debate_routes.py``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest

from aragora.resilience import CircuitOpenError
from aragora.server.debate_controller import DebateController, DebateRequest
from aragora.server.debate_factory import DebateConfig
from aragora.server.debate_queue import BatchItem
from aragora.storage.debate_storage import DebateStorage
from aragora.storage.postgres_store import PoolExhaustedError

ORG_A = "org-a"
ORG_B = "org-b"


@pytest.fixture(autouse=True)
def _reset_limits_and_share_state(monkeypatch):
    from aragora.server.handlers.debates.public_viewer import _reset_public_viewer_rate_limits
    from aragora.server.handlers.debates.share import _reset_share_state
    from aragora.server.middleware.rate_limit import decorators as rl_decorators
    from aragora.server.middleware.rate_limit.limiter import RateLimitResult
    from aragora.server.middleware.rate_limit.registry import reset_rate_limiters

    def _always_allowed(*args, **kwargs):
        return RateLimitResult(allowed=True, remaining=99, limit=100, key="test")

    monkeypatch.setattr(rl_decorators, "check_user_rate_limit", _always_allowed)
    reset_rate_limiters()
    _reset_public_viewer_rate_limits()
    _reset_share_state()
    yield
    reset_rate_limiters()
    _reset_public_viewer_rate_limits()
    _reset_share_state()


@pytest.fixture(autouse=True)
def _clear_active_debates():
    yield
    from aragora.server.debate_utils import _active_debates, _active_debates_lock

    with _active_debates_lock:
        _active_debates.clear()


@pytest.fixture
def storage(tmp_path) -> DebateStorage:
    return DebateStorage(str(tmp_path / "debates.db"))


def _row(storage: DebateStorage, debate_id: str) -> tuple[Any, Any] | None:
    with storage.connection() as conn:
        row = conn.execute(
            "SELECT org_id, is_public FROM debates WHERE id = ?", (debate_id,)
        ).fetchone()
    return tuple(row) if row is not None else None


def _body(result) -> dict[str, Any]:
    raw = result.body
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw) if isinstance(raw, str) else raw


def _user(org_id: str | None = ORG_A, user_id: str = "user-a") -> SimpleNamespace:
    return SimpleNamespace(
        user_id=user_id,
        org_id=org_id,
        role="member",
        is_authenticated=True,
        authenticated=True,
    )


def _http_handler() -> MagicMock:
    handler = MagicMock()
    handler.command = "POST"
    handler.headers = {"Content-Length": "2", "Host": "localhost"}
    handler.client_address = ("10.0.0.9", 4321)
    handler.stream_emitter = MagicMock()
    del handler.user_store
    return handler


def _debate_result() -> Mock:
    result = Mock()
    result.final_answer = "Ship it behind a flag"
    result.consensus_reached = True
    result.confidence = 0.8
    result.grounded_verdict = None
    result.status = "consensus_reached"
    result.agent_failures = {}
    result.participants = ["agent1", "agent2"]
    result.messages = []
    result.explanation = None
    result.total_cost_usd = 0.0
    result.per_agent_cost = {}
    result.plan = None
    return result


def _make_factory() -> Mock:
    factory = Mock()
    arena = MagicMock()
    result = _debate_result()

    async def _run():
        return result

    arena.run = _run
    factory.create_arena.return_value = arena
    factory.reset_circuit_breakers = Mock()
    return factory


class _InlineExecutor:
    """Runs submitted work immediately so persistence is observable in the test."""

    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)
        return Mock()


def _real_controller(storage: DebateStorage) -> DebateController:
    controller = DebateController(
        factory=_make_factory(),
        emitter=Mock(),
        storage=storage,
    )
    controller._preflight_agents = Mock(return_value=None)  # type: ignore[method-assign]
    controller._get_executor = Mock(return_value=_InlineExecutor())  # type: ignore[method-assign]
    controller._emit_leaderboard_update = Mock()  # type: ignore[method-assign]
    controller._generate_debate_receipt = Mock()  # type: ignore[method-assign]
    controller._quick_classify = Mock()  # type: ignore[method-assign]
    return controller


def _make_create_handler(body: dict[str, Any] | None, user: Any):
    from aragora.server.handlers.base import BaseHandler
    from aragora.server.handlers.debates.create import CreateOperationsMixin

    class _Handler(CreateOperationsMixin, BaseHandler):
        def __init__(self):
            self.ctx = {}

        def read_json_body(self, handler, max_size=None):
            return body

        def get_current_user(self, handler):
            return user

        def _check_spam_content(self, body):
            return None

    return _Handler()


def _make_batch_handler(body: dict[str, Any] | None, ctx: dict[str, Any] | None = None):
    from aragora.server.handlers.base import BaseHandler
    from aragora.server.handlers.debates.batch import BatchOperationsMixin

    class _Handler(BatchOperationsMixin, BaseHandler):
        def __init__(self):
            self.ctx = dict(ctx or {})

        def read_json_body(self, handler, max_size=None):
            return body

    return _Handler()


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class TestDebateStorageOwnership:
    def test_save_dict_stores_org_and_private_flag(self, storage):
        storage.save_dict({"id": "d-1", "task": "Pick a queue", "agents": ["a"]}, org_id=ORG_A)

        assert _row(storage, "d-1") == (ORG_A, 0)
        assert storage.is_public("d-1") is False

    def test_save_dict_without_org_leaves_org_null_and_private(self, storage):
        storage.save_dict({"id": "d-2", "task": "Pick a cache", "agents": ["a"]})

        assert _row(storage, "d-2") == (None, 0)

    def test_save_artifact_is_private(self, storage):
        artifact = SimpleNamespace(
            artifact_id="d-3",
            task="Pick a database",
            agents=["a", "b"],
            consensus_proof=None,
            to_json=lambda: json.dumps({"id": "d-3"}),
        )

        storage.save(artifact)

        assert _row(storage, "d-3") == (None, 0)

    def test_set_public_still_marks_debate_public(self, storage):
        storage.save_dict({"id": "d-4", "task": "Pick a CDN", "agents": ["a"]}, org_id=ORG_A)

        assert storage.set_public("d-4", True) is True
        assert _row(storage, "d-4") == (ORG_A, 1)
        assert storage.is_public("d-4") is True

    def test_existing_null_org_rows_are_not_rewritten(self, storage):
        with storage.connection() as conn:
            conn.execute(
                "INSERT INTO debates (id, slug, task, agents, artifact_json) "
                "VALUES ('legacy-1', 'legacy-1', 'Old debate', '[]', '{}')"
            )
            conn.commit()

        storage.save_dict({"id": "d-5", "task": "New debate", "agents": ["a"]}, org_id=ORG_A)

        assert _row(storage, "legacy-1") == (None, None)


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------


class TestControllerOwnership:
    def test_from_dict_never_reads_owner_from_client_payload(self):
        request = DebateRequest.from_dict(
            {
                "question": "Should we migrate?",
                "org_id": "org-evil",
                "metadata": {"organization_id": "org-evil", "org_id": "org-evil"},
            }
        )

        assert request.org_id is None

    def test_start_debate_carries_org_to_debate_config(self, storage):
        controller = DebateController(factory=Mock(), emitter=Mock(), storage=storage)
        controller._preflight_agents = Mock(return_value=None)  # type: ignore[method-assign]
        controller._quick_classify = Mock()  # type: ignore[method-assign]
        executor = Mock()
        controller._get_executor = Mock(return_value=executor)  # type: ignore[method-assign]

        response = controller.start_debate(DebateRequest(question="Q?", org_id=ORG_A))

        assert response.success is True
        config = executor.submit.call_args.args[1]
        assert isinstance(config, DebateConfig)
        assert config.org_id == ORG_A

    @patch("aragora.server.debate_controller.update_debate_status")
    def test_run_debate_persists_org_and_private_flag(self, _mock_status, storage):
        controller = _real_controller(storage)
        config = DebateConfig(
            question="Which queue?",
            agents_str="agent1,agent2",
            rounds=1,
            debate_id="adhoc_owned",
            org_id=ORG_A,
        )

        controller._run_debate(config, "adhoc_owned")

        assert _row(storage, "adhoc_owned") == (ORG_A, 0)

    @patch("aragora.server.debate_controller.update_debate_status")
    def test_run_debate_without_org_stays_unowned(self, _mock_status, storage):
        controller = _real_controller(storage)
        config = DebateConfig(question="Which cache?", agents_str="agent1", debate_id="adhoc_anon")

        controller._run_debate(config, "adhoc_anon")

        assert _row(storage, "adhoc_anon") == (None, 0)


# ---------------------------------------------------------------------------
# Legacy create handlers: /api/v1/debates, /api/v1/debate, /api/v1/debate-this
# ---------------------------------------------------------------------------


class TestCreateHandlersOwnership:
    def _capture_controller(self, handler: MagicMock) -> MagicMock:
        controller = MagicMock()
        controller.start_debate.return_value = SimpleNamespace(
            success=True,
            debate_id="adhoc_x",
            status_code=200,
            to_dict=lambda: {"success": True, "debate_id": "adhoc_x", "status": "starting"},
        )
        handler._get_debate_controller = MagicMock(return_value=controller)
        return controller

    def test_create_direct_uses_authenticated_org_not_client_metadata(self):
        body = {
            "question": "Should we adopt event sourcing?",
            "org_id": "org-evil",
            "metadata": {"organization_id": "org-evil"},
        }
        h = _make_create_handler(body, _user(ORG_A))
        handler = _http_handler()
        controller = self._capture_controller(handler)

        result = h._create_debate_direct(handler, body)

        assert result.status_code == 200
        request = controller.start_debate.call_args.args[0]
        assert request.org_id == ORG_A

    def test_create_direct_anonymous_caller_has_no_org(self):
        body = {"question": "Should we adopt CQRS?", "metadata": {"organization_id": ORG_B}}
        h = _make_create_handler(body, None)
        handler = _http_handler()
        controller = self._capture_controller(handler)

        h._create_debate_direct(handler, body)

        assert controller.start_debate.call_args.args[0].org_id is None

    def test_create_direct_user_without_org_has_no_org(self):
        body = {"question": "Should we adopt gRPC?"}
        h = _make_create_handler(body, _user(None))
        handler = _http_handler()
        controller = self._capture_controller(handler)

        h._create_debate_direct(handler, body)

        assert controller.start_debate.call_args.args[0].org_id is None

    @patch("aragora.server.handlers.debates.create.importlib.import_module")
    def test_create_debate_route_persists_caller_org(self, _mock_import, storage):
        body = {"question": "Should we split the monolith?", "agents": ["agent1", "agent2"]}
        h = _make_create_handler(body, _user(ORG_A))
        handler = _http_handler()
        handler._get_debate_controller = MagicMock(return_value=_real_controller(storage))

        with patch("aragora.server.debate_controller.update_debate_status"):
            result = h._create_debate(handler)

        assert result.status_code == 200, _body(result)
        debate_id = _body(result)["debate_id"]
        assert _row(storage, debate_id) == (ORG_A, 0)

    def test_debate_this_persists_caller_org(self, storage):
        body = {"question": "Should we rewrite the billing service?"}
        h = _make_create_handler(body, _user(ORG_A))
        handler = _http_handler()
        handler._get_debate_controller = MagicMock(return_value=_real_controller(storage))

        with patch("aragora.server.debate_controller.update_debate_status"):
            result = h._debate_this(handler)

        assert result.status_code == 200, _body(result)
        debate_id = _body(result)["debate_id"]
        assert _row(storage, debate_id) == (ORG_A, 0)


# ---------------------------------------------------------------------------
# Batch: /api/v1/debates/batch
# ---------------------------------------------------------------------------


class TestBatchOwnership:
    def test_batch_item_from_dict_never_reads_owner(self):
        item = BatchItem.from_dict(
            {"question": "Q?", "org_id": "org-evil", "metadata": {"organization_id": "org-evil"}}
        )

        assert item.org_id is None

    def test_submit_batch_stamps_every_item_with_caller_org(self):
        body = {
            "items": [
                {"question": "First?", "org_id": "org-evil"},
                {"question": "Second?", "metadata": {"organization_id": "org-evil"}},
            ]
        }
        h = _make_batch_handler(body)
        captured: dict[str, Any] = {}
        queue = MagicMock()
        queue.debate_executor = MagicMock()

        async def _submit_batch(batch):
            captured["batch"] = batch
            return "batch_owned"

        queue.submit_batch = _submit_batch

        async def _get_queue():
            return queue

        spam = MagicMock(enabled=False, _initialized=True)
        with (
            patch("aragora.server.debate_queue.get_debate_queue", _get_queue),
            patch("aragora.moderation.get_spam_moderation", return_value=spam),
            patch(
                "aragora.billing.jwt_auth.extract_user_from_request",
                return_value=_user(ORG_A),
            ),
        ):
            result = h._submit_batch(_http_handler())

        assert result.status_code == 200, _body(result)
        assert [item.org_id for item in captured["batch"].items] == [ORG_A, ORG_A]

    def test_executor_uses_server_storage_and_item_org(self):
        storage = MagicMock()
        h = _make_batch_handler(None, ctx={"storage": storage})
        executor = h._create_debate_executor()
        item = BatchItem(question="Batch Q?", agents="agent1,agent2", rounds=1)
        item.org_id = ORG_A

        with patch("aragora.server.debate_controller.DebateController") as controller_cls:
            controller_cls.return_value.start_debate.return_value = SimpleNamespace(
                success=True, debate_id="adhoc_batch"
            )
            result = asyncio.run(executor(item))

        assert result == {"success": True, "debate_id": "adhoc_batch"}
        assert controller_cls.call_args.kwargs["storage"] is storage
        request = controller_cls.return_value.start_debate.call_args.args[0]
        assert request.org_id == ORG_A
        assert request.question == "Batch Q?"

    @patch("aragora.server.debate_controller.update_debate_status")
    def test_executor_persists_batch_debate_with_org(self, _mock_status, storage):
        h = _make_batch_handler(None, ctx={"storage": storage})
        executor = h._create_debate_executor()
        item = BatchItem(question="Batch persisted?", agents="agent1,agent2", rounds=1)
        item.org_id = ORG_A
        real_init = DebateController.__init__

        def _init(self, *args, **kwargs):
            real_init(self, *args, **kwargs)
            self.factory = _make_factory()
            self._preflight_agents = Mock(return_value=None)
            self._get_executor = Mock(return_value=_InlineExecutor())
            self._emit_leaderboard_update = Mock()
            self._generate_debate_receipt = Mock()
            self._quick_classify = Mock()

        with patch.object(DebateController, "__init__", _init):
            result = asyncio.run(executor(item))

        assert _row(storage, result["debate_id"]) == (ORG_A, 0)


# ---------------------------------------------------------------------------
# Visibility after creation: lists and the anonymous public viewer
# ---------------------------------------------------------------------------


class TestVisibilityAfterCreate:
    def _create(self, storage: DebateStorage, org_id: str | None) -> str:
        body = {"question": f"Visibility check for {org_id}?", "agents": "agent1,agent2"}
        h = _make_create_handler(body, _user(org_id) if org_id else None)
        handler = _http_handler()
        handler._get_debate_controller = MagicMock(return_value=_real_controller(storage))
        with patch("aragora.server.debate_controller.update_debate_status"):
            result = h._create_debate_direct(handler, body)
        return _body(result)["debate_id"]

    def _public_get(self, storage: DebateStorage, debate_id: str):
        from aragora.server.handlers.debates.public_viewer import PublicDebateViewerHandler

        playground_store = MagicMock()
        playground_store.get.return_value = None
        viewer_handler = MagicMock()
        viewer_handler.client_address = ("10.0.0.10", 5555)
        with (
            patch("aragora.storage.debate_store.get_debate_store", return_value=playground_store),
            patch("aragora.server.storage.get_debates_db", return_value=storage),
        ):
            return PublicDebateViewerHandler().handle(
                f"/api/v1/debates/public/{debate_id}", {}, viewer_handler
            )

    def test_creator_org_lists_new_debate_and_other_org_does_not(self, storage):
        debate_id = self._create(storage, ORG_A)

        org_a_ids = [d.debate_id for d in storage.list_recent(limit=50, org_id=ORG_A)]
        org_b_ids = [d.debate_id for d in storage.list_recent(limit=50, org_id=ORG_B)]

        assert debate_id in org_a_ids
        assert debate_id not in org_b_ids
        assert storage.count_debates(org_id=ORG_B) == 0

    def test_new_debate_is_not_served_by_public_viewer(self, storage):
        debate_id = self._create(storage, ORG_A)

        result = self._public_get(storage, debate_id)

        assert result is not None
        assert result.status_code == 404

    def test_share_flow_makes_debate_public_in_storage(self, storage):
        from aragora.server.handlers.debates.share import DebateShareHandler, _reset_share_state

        debate_id = self._create(storage, ORG_A)
        share_result = DebateShareHandler(ctx={"storage": storage}).handle_post(
            f"/api/v1/debates/{debate_id}/share", {}, _http_handler()
        )
        assert share_result.status_code == 200, _body(share_result)
        # Drop the in-memory share flag so only the persisted storage flag counts.
        _reset_share_state()

        assert _row(storage, debate_id) == (ORG_A, 1)
        result = self._public_get(storage, debate_id)
        assert result is not None
        assert result.status_code == 200

    def test_public_viewer_reads_server_storage_from_context(self, storage, tmp_path):
        """The server writes debates to ctx["storage"]; get_debates_db() opens another file."""
        from aragora.server.handlers.debates.public_viewer import PublicDebateViewerHandler

        private_id = self._create(storage, ORG_A)
        public_id = self._create(storage, ORG_A)
        assert storage.set_public(public_id, True)
        other_db = DebateStorage(str(tmp_path / "aragora_debates.db"))
        playground_store = MagicMock()
        playground_store.get.return_value = None
        viewer = PublicDebateViewerHandler({"storage": storage})
        request = MagicMock()
        request.client_address = ("10.0.0.11", 5555)

        with (
            patch("aragora.storage.debate_store.get_debate_store", return_value=playground_store),
            patch("aragora.server.storage.get_debates_db", return_value=other_db),
        ):
            public = viewer.handle(f"/api/v1/debates/public/{public_id}", {}, request)
            public_og = viewer.handle(f"/api/v1/debates/public/{public_id}/og", {}, request)
            private = viewer.handle(f"/api/v1/debates/public/{private_id}", {}, request)

        assert public.status_code == 200
        assert _body(public)["id"] == public_id
        assert public_og.status_code == 200
        assert private.status_code == 404


# ---------------------------------------------------------------------------
# Route dispatch: /api/v1/debates/public/* must reach the public viewer
# ---------------------------------------------------------------------------


def _public_route_index():
    from aragora.server.handler_registry import RouteIndex
    from aragora.server.handlers.debates import DebatesHandler
    from aragora.server.handlers.debates.interventions import DebateInterventionsHandler
    from aragora.server.handlers.debates.public_viewer import PublicDebateViewerHandler
    from aragora.server.handlers.explainability import ExplainabilityHandler

    # Real registry attr names in real registry order, so RouteIndex.build()
    # applies the production PREFIX_PATTERNS wiring.
    subset = [
        ("_debates_handler", DebatesHandler),
        ("_explainability_handler", ExplainabilityHandler),
        ("_public_debate_viewer_handler", PublicDebateViewerHandler),
        ("_debate_interventions_handler", DebateInterventionsHandler),
    ]
    registry = SimpleNamespace(**{name: cls({}) for name, cls in subset})
    index = RouteIndex()
    index.build(registry, subset)
    return index, [name for name, _ in subset]


class TestPublicViewerRouteDispatch:
    def test_subset_preserves_real_registry_order(self):
        from aragora.server.handler_registry import HANDLER_REGISTRY

        _, names = _public_route_index()
        registry_names = [name for name, _ in HANDLER_REGISTRY]
        positions = [registry_names.index(name) for name in names]
        assert positions == sorted(positions)

    @pytest.mark.parametrize(
        "path",
        ["/api/v1/debates/public/adhoc_1234abcd", "/api/v1/debates/public/adhoc_1234abcd/og"],
    )
    def test_public_paths_resolve_to_public_viewer(self, path):
        index, _ = _public_route_index()

        match = index.get_handler(path)

        assert match is not None
        assert match[0] == "_public_debate_viewer_handler"

    def test_plain_debate_path_still_resolves_to_debates_handler(self):
        index, _ = _public_route_index()

        match = index.get_handler("/api/v1/debates/adhoc_1234abcd")

        assert match is not None
        assert match[0] == "_debates_handler"


NOT_FOUND = {"error": "Debate not found", "code": "not_found"}
ANON = SimpleNamespace(user_id=None, org_id=None, role=None, is_authenticated=False)
USER_B = _user(ORG_B, "user-b")
STATIC_TOKEN = "static-token-for-tests"  # noqa: S105 - not a credential


def _bearer(user: Any) -> dict[str, str]:
    """The header a signed-in caller sends: a real access token for ``user``."""
    from aragora.billing.jwt_auth import create_access_token

    if not user.is_authenticated:
        return {}
    token = create_access_token(user.user_id, "user@example.test", user.org_id, user.role)
    return {"Authorization": f"Bearer {token}"}


def _lookup_errors() -> list[Exception]:
    """Errors the SQLite and Postgres stores can raise while reading the owner row."""
    errors: list[Exception] = [
        sqlite3.OperationalError("database is locked"),
        PoolExhaustedError(5.0, 1.0),
        CircuitOpenError("postgres_pool", 30.0),
    ]
    try:
        from asyncpg import exceptions as pg
    except ImportError:
        return errors
    return [*errors, pg.ConnectionDoesNotExistError("closed"), pg.InterfaceError("pool closed")]


class TestReadUsesStoredOrg:
    """Create paths record the org only in the ``org_id`` column, so reads must use it.

    Callers send real access tokens, and every test runs with the server's
    static API token unset and set.
    """

    @pytest.fixture(autouse=True, params=[None, STATIC_TOKEN], ids=["no-api-token", "api-token"])
    def api_token(self, request, monkeypatch) -> str | None:
        from aragora.billing.auth.context import extract_user_from_request
        from aragora.server.auth import auth_config

        monkeypatch.setattr(auth_config, "api_token", request.param)
        monkeypatch.setattr(auth_config, "enabled", request.param is not None)
        monkeypatch.setattr(
            "aragora.billing.jwt_auth.extract_user_from_request", extract_user_from_request
        )
        return request.param

    @pytest.fixture(autouse=True)
    def _forget_started_debates(self):
        """_clear_active_debates empties only the proxy dict, not the state manager."""
        from aragora.server.debate_utils import _active_debates

        before = set(_active_debates)
        yield
        for debate_id in set(_active_debates) - before:
            _active_debates.pop(debate_id, None)

    @pytest.fixture
    def read(self, storage, tmp_path):
        from aragora.server.handlers.debates import DebatesHandler

        debates = DebatesHandler(ctx={"storage": storage, "nomic_dir": tmp_path})

        def _read(user: Any, path: str):
            headers = {"Host": "x", **_bearer(user)}
            request = MagicMock(command="GET", headers=headers, client_address=("10.0.0.12", 1))
            return debates.handle(path, {}, request)

        return _read

    @staticmethod
    def _save(storage: DebateStorage, debate_id: str, org_id: str | None, **extra: Any) -> str:
        data = {"id": debate_id, "task": f"Read check {debate_id}", "agents": ["a"], **extra}
        storage.save_dict(data, org_id=org_id)
        return debate_id

    def test_created_debate_is_hidden_from_other_orgs(self, read, storage):
        debate_id = TestVisibilityAfterCreate()._create(storage, ORG_A)

        for path in (f"/api/v1/debates/{debate_id}", f"/api/v1/debates/slug/{debate_id}"):
            other = read(USER_B, path)
            assert (other.status_code, _body(other)) == (404, NOT_FOUND), path
            assert read(_user(ORG_A), path).status_code == 200, path

    def test_only_the_public_flag_opens_a_debate_to_other_callers(self, read, storage):
        self._save(storage, "deb-claim", ORG_A, visibility="public", source="landing")
        assert storage.set_public(self._save(storage, "deb-public", ORG_A), True)
        path = "/api/v1/debates/deb-claim"

        anon, no_org = read(ANON, path), read(_user(None, "user-x"), path)

        assert (anon.status_code, _body(anon)["code"]) == (401, "auth_required")
        assert (no_org.status_code, _body(no_org)["code"]) == (403, "org_required")
        assert read(USER_B, path).status_code == 404
        for user in (ANON, USER_B):
            assert read(user, "/api/v1/debates/deb-public").status_code == 200

    def test_debates_without_a_recorded_org_keep_the_earlier_checks(self, storage):
        from aragora.server.debate_utils import _active_debates
        from aragora.server.handlers.debates import crud

        self._save(storage, "deb-legacy", None)
        _active_debates["deb-running-x"] = {"id": "deb-running-x", "task": "No org", "agents": "a"}

        assert crud._stored_debate_access(storage, "deb-legacy") == (None, False)
        assert crud._debate_read_denial(MagicMock(), storage, "deb-legacy") is None
        assert crud._running_debate_org("deb-running-x") is None
        assert crud._org_read_denial(MagicMock(), None) is None

    def test_running_debate_is_read_only_by_its_creator_org(self, read, storage):
        controller = _real_controller(storage)
        controller._get_executor = Mock(return_value=Mock())  # type: ignore[method-assign]
        debate_id = controller.start_debate(DebateRequest(question="Q?", org_id=ORG_A)).debate_id
        path = f"/api/v1/debates/{debate_id}"

        owner, other = read(_user(ORG_A), path), read(USER_B, path)

        assert (owner.status_code, _body(owner)["in_progress"]) == (200, True)
        assert (other.status_code, _body(other)) == (404, NOT_FOUND)
        assert read(ANON, path).status_code == 401

    SUFFIXES = ("/messages", "/convergence", "/summary", "/meta-critique", "/graph/stats")

    @pytest.fixture
    def call(self, storage, tmp_path):
        """Send GET, PATCH or DELETE to the legacy handler as ``user``."""
        from aragora.server.handlers.debates import DebatesHandler

        debates = DebatesHandler(ctx={"storage": storage, "nomic_dir": tmp_path})
        send = {"GET": debates.handle, "PATCH": debates.handle_patch}
        send["DELETE"] = debates.handle_delete

        def _call(user: Any, path: str, method: str = "GET", body: Any = None):
            raw = json.dumps(body).encode() if body is not None else b""
            request = MagicMock(
                command=method,
                headers={"Host": "x", "Content-Length": str(len(raw)), **_bearer(user)},
                client_address=("10.0.0.12", 1),
                body=raw,
            )
            return send[method](path, {}, request)

        return _call

    def test_suffix_routes_hide_a_private_org_debate(self, call, storage, api_token):
        self._save(storage, "deb-a", ORG_A)

        for suffix in self.SUFFIXES:
            path = f"/api/v1/debates/deb-a{suffix}"
            anon, no_org = call(ANON, path), call(_user(None, "user-x"), path)
            other, missing = call(USER_B, path), call(USER_B, f"/api/v1/debates/deb-gone{suffix}")

            assert anon.status_code == 401, suffix
            if not (api_token and suffix == "/messages"):  # refused before the ownership check
                assert _body(anon)["code"] == "auth_required", suffix
            assert (no_org.status_code, _body(no_org)["code"]) == (403, "org_required"), suffix
            assert (other.status_code, _body(other)) == (404, NOT_FOUND), suffix
            assert (missing.status_code, _body(missing)) == (404, NOT_FOUND), suffix
            assert _body(call(_user(ORG_A), path)) != NOT_FOUND, suffix
        for suffix in ("/messages", "/convergence"):
            assert call(_user(ORG_A), f"/api/v1/debates/deb-a{suffix}").status_code == 200

    def test_suffix_routes_keep_public_and_org_less_debates_open(self, call, storage, api_token):
        assert storage.set_public(self._save(storage, "deb-public", ORG_A), True)
        self._save(storage, "deb-legacy", None)

        for debate_id in ("deb-public", "deb-legacy"):
            for user in (ANON, USER_B):
                # With the static token set, only a public debate's messages need no sign-in.
                sign_in = api_token and user is ANON and debate_id == "deb-legacy"
                result = call(user, f"/api/v1/debates/{debate_id}/messages")
                assert result.status_code == (401 if sign_in else 200), (debate_id, user)

    def test_export_needs_the_stored_owner_unless_public(self, call, storage):
        self._save(storage, "deb-a", ORG_A)
        assert storage.set_public(self._save(storage, "deb-public", ORG_A), True)
        self._save(storage, "deb-legacy", None)

        for user, debate_id in ((USER_B, "deb-a"), (_user(ORG_A), "deb-legacy")):
            result = call(user, f"/api/v1/debates/{debate_id}/export/json")
            assert (result.status_code, _body(result)) == (404, NOT_FOUND), debate_id
        assert call(_user(ORG_A), "/api/v1/debates/deb-a/export/json").status_code == 200
        assert call(USER_B, "/api/v1/debates/deb-public/export/json").status_code == 200

    def test_running_debate_suffix_route_checks_the_recorded_org(self, call, storage):
        controller = _real_controller(storage)
        controller._get_executor = Mock(return_value=Mock())  # type: ignore[method-assign]
        debate_id = controller.start_debate(DebateRequest(question="Q?", org_id=ORG_A)).debate_id
        path = f"/api/v1/debates/{debate_id}/events"

        assert call(_user(ORG_A), path).status_code == 200
        assert (call(USER_B, path).status_code, _body(call(USER_B, path))) == (404, NOT_FOUND)
        assert call(ANON, path).status_code == 401

    @pytest.mark.parametrize(
        "failure",
        ["no_row", "no_method", *_lookup_errors()],
        ids=lambda f: str(f) if isinstance(f, str) else type(f).__name__,
    )
    def test_unreadable_owner_answers_like_a_missing_debate(
        self, call, storage, monkeypatch, failure, api_token
    ):
        self._save(storage, "deb-a", ORG_A)
        if failure == "no_method":
            monkeypatch.setattr(DebateStorage, "get_read_access", None)
        else:

            def _lookup(debate_id: str) -> Any:
                if isinstance(failure, Exception):
                    raise failure
                return None

            monkeypatch.setattr(storage, "get_read_access", _lookup)

        for path in ("/api/v1/debates/deb-a", "/api/v1/debates/deb-a/messages"):
            for user in (ANON, _user(ORG_A)):
                result = call(user, path)
                if api_token and user is ANON and path.endswith("/messages"):
                    assert result.status_code == 401, path
                    continue
                assert (result.status_code, _body(result)) == (404, NOT_FOUND), (path, user)
        export = call(_user(ORG_A), "/api/v1/debates/deb-a/export/json")
        assert (export.status_code, _body(export)) == (404, NOT_FOUND)
        delete = call(_user(ORG_A), "/api/v1/debates/deb-a", "DELETE")
        assert (delete.status_code, _body(delete)) == (404, NOT_FOUND)
        assert storage.get_by_id("deb-a") is not None

    def test_writes_need_the_stored_owner_org(self, call, storage):
        self._save(storage, "deb-a", ORG_A)
        assert storage.set_public(self._save(storage, "deb-public", ORG_A), True)
        self._save(storage, "deb-legacy", None)
        before = {d: storage.get_by_id(d) for d in ("deb-a", "deb-public", "deb-legacy")}

        for debate_id, users in (
            ("deb-a", (USER_B,)),
            ("deb-public", (USER_B,)),
            ("deb-legacy", (_user(ORG_A), USER_B)),
            ("deb-gone", (_user(ORG_A),)),
        ):
            path = f"/api/v1/debates/{debate_id}"
            for user in users:
                patch_result = call(user, path, "PATCH", {"title": "taken"})
                delete_result = call(user, path, "DELETE")
                assert (patch_result.status_code, _body(patch_result)) == (404, NOT_FOUND), path
                assert (delete_result.status_code, _body(delete_result)) == (404, NOT_FOUND), path
        assert call(ANON, "/api/v1/debates/deb-a", "DELETE").status_code == 401
        no_org = call(_user(None, "user-x"), "/api/v1/debates/deb-a", "PATCH", {"title": "x"})
        assert (no_org.status_code, _body(no_org)["code"]) == (403, "org_required")
        assert {d: storage.get_by_id(d) for d in before} == before

    def test_owner_org_patches_and_deletes_its_debate(self, call, storage):
        self._save(storage, "deb-a", ORG_A, user_id="user-a")  # ABAC lets only the creator delete

        patched = call(_user(ORG_A), "/api/v1/debates/deb-a", "PATCH", {"title": "renamed"})
        assert (patched.status_code, _body(patched)["updated_fields"]) == (200, ["title"])

        deleted = call(_user(ORG_A), "/api/v1/debates/deb-a", "DELETE")
        assert (deleted.status_code, _body(deleted)) == (200, {"deleted": True, "id": "deb-a"})
        assert storage.get_by_id("deb-a") is None

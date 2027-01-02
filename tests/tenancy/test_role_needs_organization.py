"""An organization role applies only while the account has an organization.

The older server's page goes through its own checks and dispatcher, the FastAPI one
through the real app, with ARAGORA_API_TOKEN unset and set.
"""

from __future__ import annotations

import io
import sqlite3
import sys
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from aragora.billing.jwt_auth import create_access_token, extract_user_from_request
from aragora.rbac.defaults import SYSTEM_ROLES, get_role_permissions
from aragora.server import auth as server_auth
from aragora.server.auth_checks import AuthChecksMixin
from aragora.server.handler_registry import HandlerRegistryMixin
from aragora.server.handlers.utils.decorators import PERMISSION_MATRIX, has_permission
from aragora.storage.user_store.sqlite_store import UserStore
from aragora.tenancy.membership import current_account, register_user_store

# Account -> role while the page is asked for, and the status each page answers.
ACCOUNTS = {
    "owner": ("owner", 200),
    "admin": ("admin", 200),
    "admin_without_org": ("member", 403),
    "owner_of_missing_org": ("member", 403),
    "viewer_without_org": ("viewer", 403),
    "superadmin_without_org": ("none", 403),
}


@pytest.fixture
def store(tmp_path):
    store = UserStore(tmp_path / "users.db")
    register_user_store(store)
    yield store
    register_user_store(None)


@pytest.fixture
def accounts(store) -> dict[str, SimpleNamespace]:
    """Each account in ``ACCOUNTS`` with a sign-in and an API key."""
    ids = {name: store.create_user(f"{name}@example.test", "hash", "salt").id for name in ACCOUNTS}
    org = store.create_organization("Org A", owner_id=ids["owner"])
    assert store.add_user_to_org(ids["admin"], org.id, "admin")
    gone = store.create_organization("Org gone", owner_id=ids["owner_of_missing_org"])
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("DELETE FROM organizations WHERE id = ?", (gone.id,))
    assert store.update_user(ids["admin_without_org"], role="admin")
    assert store.update_user(ids["viewer_without_org"], role="viewer")
    assert store.update_user(ids["superadmin_without_org"], role="superadmin")

    made = {}
    for name, user_id in ids.items():
        user = store.get_user_by_id(user_id)
        key = user.generate_api_key()
        store.update_user(
            user_id,
            api_key_hash=user.api_key_hash,
            api_key_prefix=user.api_key_prefix,
            api_key_expires_at=user.api_key_expires_at,
        )
        jwt = create_access_token(user_id, user.email, user.org_id, user.role)
        made[name] = SimpleNamespace(id=user_id, sign_in=jwt, api_key=key)
    return made


@pytest.fixture(params=[None, "role-rule-static-token"], ids=["unset", "set"])
def api_token(request, monkeypatch) -> None:
    if request.param is None:
        monkeypatch.delenv("ARAGORA_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ARAGORA_API_TOKEN", request.param)
    config = server_auth.AuthConfig()
    config.configure_from_env()
    monkeypatch.setattr(server_auth, "auth_config", config)


def _request(credential: str) -> Any:
    return SimpleNamespace(
        headers={"Authorization": f"Bearer {credential}"}, client_address=("127.0.0.1", 50000)
    )


class _OlderServer(AuthChecksMixin, HandlerRegistryMixin):
    """The older server's permission check and dispatcher, without a socket."""

    _handlers_initialized = False
    _init_lock = threading.Lock()
    document_store = SimpleNamespace(list_all=lambda: [])

    @property
    def rbac(self) -> Any:
        from aragora.server.unified_server import UnifiedHandler

        return UnifiedHandler._get_rbac()


for _name in (
    "storage stream_emitter control_plane_stream nomic_loop_stream elo_system nomic_state_file "
    "debate_embeddings critique_store persona_manager position_ledger user_store "
    "continuum_memory cross_debate_memory knowledge_mound"
).split():
    setattr(_OlderServer, _name, None)


def _older_server(store: UserStore, credential: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(_OlderServer, "user_store", store)
    server = _OlderServer()
    server.command, server.path = "GET", "/api/documents"
    server.headers = _request(credential).headers
    server.client_address = ("127.0.0.1", 50000)
    server.rfile, server.wfile = io.BytesIO(), io.BytesIO()
    for name in (
        "send_response send_header end_headers _add_cors_headers _add_security_headers "
        "_add_trace_headers _send_json"
    ).split():
        setattr(server, name, MagicMock())
    return server


@pytest.fixture(scope="module")
def fastapi_client():
    from fastapi.testclient import TestClient

    from aragora.server.fastapi import create_app

    with_client = TestClient(create_app(), raise_server_exceptions=False)
    yield with_client
    with_client.close()


@pytest.mark.parametrize("name", ACCOUNTS)
def test_older_server_documents(store, accounts, name, api_token, monkeypatch):
    server = _older_server(store, accounts[name].sign_in, monkeypatch)
    if server._check_rbac(server.path, "GET"):
        assert server._try_modular_handler(server.path, {}) is True
        status = server.send_response.call_args[0][0]
    else:
        status = server._send_json.call_args.kwargs["status"]
    assert status == ACCOUNTS[name][1]


@pytest.mark.parametrize("credential", ["sign_in", "api_key"])
@pytest.mark.parametrize("name", ACCOUNTS)
class TestSignInAndApiKey:
    def test_role_of_the_caller(self, store, accounts, name, credential):
        user = extract_user_from_request(_request(getattr(accounts[name], credential)), store)
        assert user.is_authenticated
        assert user.role == ACCOUNTS[name][0]
        assert bool(user.org_id) is (name in ("owner", "admin"))

    @pytest.mark.parametrize("api_token", ["role-rule-static-token"], indirect=True)
    def test_older_server_permission_check(
        self, store, accounts, name, credential, api_token, monkeypatch
    ):
        server = _older_server(store, getattr(accounts[name], credential), monkeypatch)
        assert server._check_rbac(server.path, "GET") is (ACCOUNTS[name][1] == 200)

    def test_fastapi_orchestration_templates(
        self, store, accounts, name, credential, api_token, fastapi_client, monkeypatch
    ):
        monkeypatch.setattr(
            fastapi_client.app.state, "context", {"user_store": store}, raising=False
        )
        response = fastapi_client.get(
            "/api/v2/orchestration/templates",
            headers={"Authorization": f"Bearer {getattr(accounts[name], credential)}"},
        )
        assert response.status_code == ACCOUNTS[name][1], response.text


@pytest.mark.parametrize("name", ACCOUNTS)
@pytest.mark.parametrize("handler_name", ["gateway", "computer_use", "workspace"])
def test_handlers_with_their_own_permission_check_follow_the_rule(
    store, accounts, handler_name, name, monkeypatch
):
    from aragora.server.handlers.gateway.gateway_handler import GatewayHandler
    from aragora.server.handlers.integrations.computer_use_handler import ComputerUseHandler
    from aragora.server.handlers.workspace.workspace_module import WorkspaceHandler

    handler_cls = {
        "gateway": GatewayHandler,
        "computer_use": ComputerUseHandler,
        "workspace": WorkspaceHandler,
    }[handler_name]
    # A handler module first imported under another test's fake sign-in keeps that fake.
    monkeypatch.setattr(
        sys.modules[handler_cls.__module__], "extract_user_from_request", extract_user_from_request
    )
    context = handler_cls({"user_store": store})._get_auth_context(_request(accounts[name].sign_in))
    assert context.roles == {ACCOUNTS[name][0]}


@pytest.mark.parametrize("name", ACCOUNTS)
def test_older_admin_pages_follow_the_rule(store, accounts, name, monkeypatch):
    from aragora.server.handlers.admin import handler as admin_module

    monkeypatch.setattr(admin_module, "enforce_admin_mfa_policy", lambda *args, **kwargs: None)
    admin = admin_module.AdminHandler({"user_store": store})
    _, err = admin._require_admin(_request(accounts[name].sign_in))
    assert (err.status_code if err else 200) == ACCOUNTS[name][1]


@pytest.mark.parametrize("role", [*SYSTEM_ROLES, "superadmin", "made_up", "", None])
def test_role_without_organization_never_gives_more(role):
    """At most what ``member`` gives, and never more than the stored role itself."""
    user = SimpleNamespace(org_id=None, role=role, is_active=True)
    result = current_account("user-1", SimpleNamespace(get_user_by_id=lambda _: user)).role
    # Both user stores read an empty role as "member".
    stored, result = role or "member", result or "member"

    granted = get_role_permissions(result)
    assert granted <= get_role_permissions("member")
    assert granted <= get_role_permissions(stored) or "*" in get_role_permissions(stored)
    for permission in PERMISSION_MATRIX:
        if has_permission(result, permission):
            assert has_permission(stored, permission)
            assert has_permission("member", permission)


@pytest.mark.parametrize("lookup", ["get_user_by_api_key", "get_organization_by_id"])
def test_api_key_is_refused_while_accounts_cannot_be_read(store, accounts, lookup, monkeypatch):
    def fail(*args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, lookup, fail)
    user = extract_user_from_request(_request(accounts["owner"].api_key), store)
    assert (user.is_authenticated, user.user_id, user.org_id) == (False, None, None)

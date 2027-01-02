"""Only an account named on the server itself may use the server-wide pages.

Real accounts, organizations and sign-in tokens go through the older server's
pre-dispatch check and through the FastAPI application.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from asyncpg.exceptions import InterfaceError
from fastapi.testclient import TestClient

from aragora.billing.jwt_auth import create_access_token, extract_user_from_request
from aragora.server import unified_server
from aragora.server.auth import auth_config
from aragora.server.auth_checks import AuthChecksMixin
from aragora.server.fastapi import create_app
from aragora.server.server_admins import (
    SERVER_ADMIN_SETTING,
    is_server_wide_path,
    log_server_admins,
)
from aragora.storage.user_store.sqlite_store import UserStore

pytestmark = pytest.mark.no_auto_auth

STATIC_TOKEN = "made-up-static-token"
OUTSIDERS = ("signed_out", "static_token", "no_org", "member", "admin", "owner")
OLDER_PAGES = [
    ("GET", "/api/v1/admin/users"),
    ("GET", "/api/admin/feature-flags"),
    ("PUT", "/api/v1/v1/admin/feature-flags/x"),
    ("POST", "/api/v1/system/maintenance"),
    ("GET", "/api/v1/backups"),
    ("GET", "/api/v1/nomic/state"),
    ("GET", "/api/v1/auth/stats"),
]
NEW_PAGES = [
    ("GET", "/api/v2/admin/users"),
    ("GET", "/api/v2/admin/organizations"),
    ("GET", "/api/v2/backups"),
    ("GET", "/api/v2/dr/status"),
    ("GET", "/api/v2/security/rbac-coverage"),
    ("GET", "/api/v2/compliance/audit-log"),
    ("GET", "/api/v2/compliance/audit-events"),
    ("GET", "/api/v2/metrics/summary"),
]


class _OlderServer(AuthChecksMixin):
    pass


class _World:
    def __init__(self, store: UserStore) -> None:
        self.store = store
        self.ids = {
            name: store.create_user(f"{name}@example.test", "x", "x", name).id
            for name in ("no_org", "member", "admin", "owner", "named")
        }
        org = store.create_organization("Made-up", self.ids["owner"])
        for name, role in (("member", "member"), ("admin", "admin"), ("named", "member")):
            store.add_user_to_org(self.ids[name], org.id, role)
        for user_id in self.ids.values():
            store.update_user(user_id, mfa_enabled=True)
        self.app = create_app()
        self.app.state.context = {"user_store": store, "storage": None, "rbac_checker": None}
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def headers(self, caller: str) -> dict[str, str]:
        if caller == "signed_out":
            return {}
        if caller == "static_token":
            return {"Authorization": f"Bearer {STATIC_TOKEN}"}
        user = self.store.get_user_by_id(self.ids[caller])
        assert user is not None
        token = create_access_token(
            user.id, user.email, user.org_id, user.role, token_version=user.token_version
        )
        return {"Authorization": f"Bearer {token}"}

    def older(self, method: str, path: str, headers: dict[str, str]) -> tuple[int, Any]:
        """The older server's answer before any handler runs; 200 means it let the request in."""
        request: Any = _OlderServer()
        request.path, request.command, request.headers = path, method, headers
        request.client_address = ("127.0.0.1", 1)
        request.user_store = self.store
        request.rbac = unified_server.UnifiedHandler._get_rbac()
        request._send_json = MagicMock()
        if request._check_rbac(path, method) and request._check_admin_mfa(path):
            return 200, request
        sent = request._send_json.call_args
        return sent.kwargs["status"], sent.args[0]


@pytest.fixture(params=["token_unset", "token_set"])
def world(request, tmp_path, monkeypatch):
    enabled = request.param == "token_set"
    monkeypatch.setattr(auth_config, "enabled", enabled)
    monkeypatch.setattr(auth_config, "api_token", STATIC_TOKEN if enabled else None)
    made = _World(UserStore(tmp_path / "users.db"))
    monkeypatch.setenv(SERVER_ADMIN_SETTING, made.ids["named"])
    yield made
    made.client.close()


@pytest.mark.parametrize("caller", OUTSIDERS)
def test_organization_roles_do_not_open_server_wide_pages(world, caller):
    expected = 401 if caller in ("signed_out", "static_token") else 403
    headers = world.headers(caller)
    for method, path in OLDER_PAGES:
        status, body = world.older(method, path, headers)
        assert status == expected, (path, body)
    for method, path in NEW_PAGES:
        response = world.client.request(method, path, headers=headers)
        assert response.status_code == expected, (path, response.text)


def test_the_named_account_gets_in_whatever_its_organization_role(world):
    headers = world.headers("named")
    for method, path in OLDER_PAGES:
        assert world.older(method, path, headers)[0] == 200, path
    for path in ("/api/v2/admin/users", "/api/v2/metrics/summary"):
        assert world.client.get(path, headers=headers).status_code == 200, path


def test_an_empty_setting_refuses_everyone_and_says_how_to_add_one(world, monkeypatch, caplog):
    monkeypatch.setenv(SERVER_ADMIN_SETTING, " , ")
    headers = world.headers("named")
    status, body = world.older("GET", "/api/v1/admin/users", headers)
    assert (status, body["code"]) == (403, "server_admin_required")
    assert "python -m aragora.cli.server_admin" in body["error"]
    response = world.client.get("/api/v2/admin/users", headers=headers)
    assert response.status_code == 403
    assert "python -m aragora.cli.server_admin" in response.text
    log_server_admins()
    assert "python -m aragora.cli.server_admin" in caplog.text


def test_an_email_address_in_the_setting_names_nobody(world, monkeypatch, caplog):
    """Anyone can register an address, so an address is not proof of who someone is."""
    monkeypatch.setenv(SERVER_ADMIN_SETTING, "owner@example.test")
    headers = world.headers("owner")
    assert world.older("GET", "/api/v1/admin/users", headers)[0] == 403
    assert world.client.get("/api/v2/admin/users", headers=headers).status_code == 403
    log_server_admins()
    assert "email addresses in it are ignored" in caplog.text


def _old_account_without_two_step_sign_in(store: UserStore, user_id: str) -> None:
    store.update_user(user_id, mfa_enabled=False)
    with store._transaction() as cursor:
        cursor.execute("UPDATE users SET created_at = '2020-01-01T00:00:00+00:00'")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda store, user_id: store.update_user(user_id, is_active=False), 401),
        (lambda store, user_id: store.increment_token_version(user_id), 401),
        (_old_account_without_two_step_sign_in, 403),
    ],
    ids=["deactivated", "signed_out_everywhere", "no_two_step_sign_in"],
)
def test_the_named_account_must_be_current(world, change, expected):
    headers = world.headers("named")
    change(world.store, world.ids["named"])
    assert world.older("GET", "/api/v1/admin/users", headers)[0] == expected
    assert world.client.get("/api/v2/admin/users", headers=headers).status_code == expected


@pytest.mark.parametrize("error", [OSError, sqlite3.OperationalError, InterfaceError])
def test_accounts_that_cannot_be_read_mean_refused(world, monkeypatch, error):
    headers = world.headers("named")
    monkeypatch.setattr(world.store, "get_user_by_id", MagicMock(side_effect=error("down")))
    assert world.older("GET", "/api/v1/admin/users", headers)[0] in (401, 503)
    assert world.client.get("/api/v2/admin/users", headers=headers).status_code in (401, 503)


def test_approval_ends_with_the_server_wide_request(world):
    """The same connection's next request sees the account's ordinary role again."""
    _, request = world.older("GET", "/api/v1/admin/users", world.headers("named"))
    approved = extract_user_from_request(request, world.store)
    assert (approved.role, approved.is_server_admin) == ("owner", True)

    request._check_rbac("/api/v1/debates", "GET")
    ordinary = extract_user_from_request(request, world.store)
    assert (ordinary.role, ordinary.is_server_admin) == ("member", False)


def test_signing_in_as_someone_is_recorded_first_and_never_as_an_administrator(world, monkeypatch):
    headers = world.headers("named")
    url = "/api/v2/admin/impersonate/"
    assert world.client.post(url + world.ids["owner"], headers=headers).status_code == 200
    (saved,) = world.store.get_audit_log(action="admin.impersonate_user")
    assert (saved["user_id"], saved["resource_id"]) == (world.ids["named"], world.ids["owner"])

    monkeypatch.setenv(SERVER_ADMIN_SETTING, f"{world.ids['named']},{world.ids['admin']}")
    assert world.client.post(url + world.ids["admin"], headers=headers).status_code == 403

    for error, status in ((sqlite3.OperationalError, 503), (InterfaceError, 503), (Exception, 500)):
        monkeypatch.setattr(world.store, "log_audit_event", MagicMock(side_effect=error("full")))
        refused = world.client.post(url + world.ids["owner"], headers=headers)
        assert refused.status_code == status
        assert "token" not in refused.json()


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/api/admin", True),
        ("GET", "/api//v1/v1/admin/users?x=1", True),
        ("GET", "/api/v2/rbac/assignments", True),
        ("POST", "/api/v1/rbac/roles", True),
        ("GET", "/api/v1/rbac/roles", False),
        ("POST", "/api/v1/observability/crashes", False),
        ("GET", "/api/v1/observability/crashes", True),
        ("GET", "/api/v1/debates", False),
        ("GET", "/api/v1/administrators", False),
        ("GET", "/api/v1/health", False),
        ("GET", "/api/v1/health/stores", False),
        ("GET", "/api/v1/health/workers", True),
        ("GET", "/api/health/job-queue", True),
        ("GET", "/api/v1/health/platform", True),
        ("GET", "/admin", False),
    ],
)
def test_which_pages_cover_the_whole_server(method, path, expected):
    assert is_server_wide_path(path, method) is expected


def test_the_lookup_command_prints_the_setting(world, monkeypatch, capsys):
    from aragora.cli import server_admin

    monkeypatch.setattr("aragora.storage.user_store.get_user_store", lambda: world.store)
    assert server_admin.main(["owner@example.test"]) == 0
    both = ",".join(sorted([world.ids["named"], world.ids["owner"]]))
    assert f"{SERVER_ADMIN_SETTING}={both}" in capsys.readouterr().out
    assert server_admin.main(["nobody@example.test"]) == 1

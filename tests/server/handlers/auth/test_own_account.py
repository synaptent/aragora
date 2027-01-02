"""A person's own account needs only their own sign-in, whatever their role.

The tests use a real account store, real tokens and the real role tables. They call the
addresses through ``AuthHandler.handle``, as the server does.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from aragora.billing.auth import tokens
from aragora.billing.auth.blacklist import get_token_blacklist
from aragora.billing.auth.tokens import (
    create_access_token,
    create_mfa_pending_token,
    create_refresh_token,
    validate_access_token,
)
from aragora.billing.models import hash_password
from aragora.rbac.defaults import SYSTEM_ROLES, get_role_permissions
from aragora.rbac.middleware import RBACMiddleware
from aragora.rbac.models import AuthorizationContext
from aragora.server.handlers.auth.handler import AuthHandler
from aragora.storage import token_blacklist_store
from aragora.storage.user_store.sqlite_store import UserStore

pytestmark = pytest.mark.no_auto_auth

ROLES = sorted(SYSTEM_ROLES)
PASSWORD = "Current-Passw0rd!"
NEW_PASSWORD = "Another-Passw0rd!"
PASSWORD_BODY = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}

OWN_ACCOUNT = [
    ("GET", "/api/auth/me", {}),
    ("PUT", "/api/auth/me", {"name": "New Name"}),
    ("POST", "/api/auth/me", {"name": "New Name"}),
    ("POST", "/api/auth/profile", {"name": "New Name"}),
    ("POST", "/api/auth/password", PASSWORD_BODY),
    ("POST", "/api/auth/password/change", PASSWORD_BODY),
    ("POST", "/api/auth/logout", {}),
    ("POST", "/api/auth/logout-all", {}),
    ("POST", "/api/auth/revoke", {}),
]
ADDRESS_IDS = [f"{method} {path}" for method, path, _ in OWN_ACCOUNT]


@pytest.fixture(scope="module")
def password_hash():
    return hash_password(PASSWORD)


@pytest.fixture(autouse=True)
def empty_blacklist(monkeypatch):
    monkeypatch.setattr(
        token_blacklist_store, "_blacklist_backend", token_blacklist_store.InMemoryBlacklist()
    )
    get_token_blacklist().clear()
    yield
    get_token_blacklist().clear()


@pytest.fixture
def server(tmp_path, password_hash):
    """An AuthHandler with one organization, and a way to add people and send requests."""
    store = UserStore(tmp_path / "users.db")
    founder = store.create_user("founder@example.com", *password_hash, name="Founder", role="owner")
    org = store.create_organization("Example", founder.id)
    handler = AuthHandler({"user_store": store})

    def add(role, email="person@example.com"):
        return store.create_user(email, *password_hash, name="Person", org_id=org.id, role=role)

    async def send(method, path, token=None, body=None, headers=None):
        raw = json.dumps(body or {}).encode()
        sent = {"Content-Length": str(len(raw)), **(headers or {})}
        if token:
            sent["Authorization"] = f"Bearer {token}"
        request = SimpleNamespace(
            command=method,
            headers=sent,
            client_address=("127.0.0.1", 50000),
            rfile=SimpleNamespace(read=lambda size=-1: raw),
        )
        result = await handler.handle(path, {}, request, method)
        return result.status_code, json.loads(result.body)

    yield SimpleNamespace(store=store, org=org, add=add, send=send)
    store.close()


def access_token(user, **options):
    return create_access_token(user.id, user.email, user.org_id, user.role, **options)


def test_the_built_in_roles_are_covered():
    assert {
        "viewer",
        "analyst",
        "compliance_officer",
        "debate_creator",
        "team_lead",
        "developer",
        "ops_reviewer",
    } <= set(ROLES)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(("method", "path", "body"), OWN_ACCOUNT, ids=ADDRESS_IDS)
async def test_every_role_can_use_their_own_account(server, role, method, path, body):
    person = server.add(role)

    status, answer = await server.send(method, path, access_token(person), body)

    assert status == 200, answer


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/api/v1/auth", "/api/v2/auth"])
async def test_the_versioned_addresses_work_the_same(server, prefix):
    person = server.add("viewer")

    status, answer = await server.send("GET", f"{prefix}/me", access_token(person))
    assert (status, answer["user"]["id"]) == (200, person.id)

    status, _ = await server.send("GET", f"{prefix}/me")
    assert status == 401


def _no_sign_in(person):
    return {}


def _only_user_headers(person):
    return {"headers": {"X-User-ID": person.id, "X-User-Roles": "owner"}}


def _made_up_token(person):
    return {"token": "not.a.token"}


def _expired_token(person):
    with patch.object(tokens, "time", SimpleNamespace(time=lambda: 1_000_000_000)):
        return {"token": access_token(person)}


def _refresh_token(person):
    return {"token": create_refresh_token(person.id)}


def _unfinished_two_factor(person):
    return {"token": create_mfa_pending_token(person.id, person.email)}


def _signed_out_token(person):
    token = access_token(person)
    get_token_blacklist().revoke_token(token)
    return {"token": token}


def _unknown_api_key(person):
    return {"token": "ara_this-key-does-not-exist"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sign_in",
    [
        _no_sign_in,
        _only_user_headers,
        _made_up_token,
        _expired_token,
        _refresh_token,
        _unfinished_two_factor,
        _signed_out_token,
        _unknown_api_key,
    ],
)
@pytest.mark.parametrize(("method", "path", "body"), OWN_ACCOUNT, ids=ADDRESS_IDS)
async def test_each_address_refuses_a_caller_without_a_valid_sign_in(
    server, sign_in, method, path, body
):
    person = server.add("owner")
    before = server.store.get_user_by_id(person.id)

    status, answer = await server.send(method, path, body=body, **sign_in(person))

    assert status == 401
    assert set(answer) <= {"error", "code"}
    assert server.store.get_user_by_id(person.id) == before


@pytest.mark.asyncio
async def test_details_are_the_callers_own(server):
    person = server.add("viewer")
    server.add("admin", "other@example.com")

    _, answer = await server.send("GET", "/api/auth/me", access_token(person))

    assert answer["user"]["id"] == person.id
    assert answer["organizations"][0]["role"] == "viewer"


@pytest.mark.asyncio
async def test_a_name_change_reaches_only_the_caller(server):
    person = server.add("viewer")
    other = server.add("viewer", "other@example.com")
    body = {"name": "New Name", "id": other.id, "user_id": other.id, "role": "owner"}

    await server.send("PUT", "/api/auth/me", access_token(person), body)

    changed = server.store.get_user_by_id(person.id)
    assert (changed.name, changed.role) == ("New Name", "viewer")
    assert server.store.get_user_by_id(other.id).name == "Person"


@pytest.mark.asyncio
async def test_a_password_change_still_needs_the_current_password(server):
    person = server.add("viewer")
    body = {"current_password": "Wrong-Passw0rd!", "new_password": NEW_PASSWORD}

    status, _ = await server.send("POST", "/api/auth/password", access_token(person), body)

    assert status == 401
    assert server.store.get_user_by_id(person.id).verify_password(PASSWORD)


@pytest.mark.asyncio
async def test_a_password_change_reaches_only_the_caller(server):
    person = server.add("analyst")
    other = server.add("analyst", "other@example.com")

    await server.send("POST", "/api/auth/password", access_token(person), PASSWORD_BODY)

    assert server.store.get_user_by_id(person.id).verify_password(NEW_PASSWORD)
    assert server.store.get_user_by_id(other.id).verify_password(PASSWORD)


@pytest.mark.asyncio
async def test_signing_out_ends_the_token(server):
    person = server.add("compliance_officer")
    token, other_device = access_token(person), access_token(person, expiry_hours=2)

    await server.send("POST", "/api/auth/logout", token)

    assert (await server.send("GET", "/api/auth/me", token))[0] == 401
    assert (await server.send("GET", "/api/auth/me", other_device))[0] == 200


@pytest.mark.asyncio
async def test_signing_out_everywhere_changes_only_the_callers_account(server):
    person = server.add("viewer")
    other = server.add("viewer", "other@example.com")
    token = access_token(person)

    await server.send("POST", "/api/auth/logout-all", token)

    assert server.store.get_user_by_id(person.id).token_version == person.token_version + 1
    assert server.store.get_user_by_id(other.id).token_version == other.token_version
    assert (await server.send("GET", "/api/auth/me", token))[0] == 401


@pytest.mark.asyncio
async def test_every_role_can_end_another_token_of_their_own(server):
    person = server.add("viewer")
    other_device = access_token(person, expiry_hours=2)

    status, _ = await server.send(
        "POST", "/api/auth/revoke", access_token(person), {"token": other_device}
    )

    assert status == 200
    assert validate_access_token(other_device) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ROLES)
async def test_ending_someone_elses_token_needs_the_permission(server, role):
    person = server.add(role)
    token_of_other = access_token(server.add("viewer", "other@example.com"))
    allowed = "session.revoke" in get_role_permissions(role, include_inherited=True)

    status, _ = await server.send(
        "POST", "/api/auth/revoke", access_token(person), {"token": token_of_other}
    )

    assert status == (200 if allowed else 403)
    assert (validate_access_token(token_of_other) is None) is allowed


@pytest.mark.asyncio
async def test_an_api_key_counts_as_a_sign_in(server):
    person = server.add("viewer")
    key = person.generate_api_key()
    server.store.update_user(
        person.id,
        api_key_hash=person.api_key_hash,
        api_key_prefix=person.api_key_prefix,
        api_key_created_at=person.api_key_created_at,
        api_key_expires_at=person.api_key_expires_at,
    )

    status, answer = await server.send("GET", "/api/auth/me", key)

    assert (status, answer["user"]["id"]) == (200, person.id)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/auth/me"),
        ("PUT", "/api/auth/me"),
        ("POST", "/api/auth/password"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/auth/logout-all"),
        ("POST", "/api/auth/revoke"),
    ],
)
def test_the_route_rules_ask_for_the_same(method, path):
    rules = RBACMiddleware()

    assert rules.check_request(path, method, None)[0] is False
    for role in ROLES:
        caller = AuthorizationContext(
            user_id="person",
            roles={role},
            permissions=get_role_permissions(role, include_inherited=True),
        )
        assert rules.check_request(path, method, caller)[0] is True, role

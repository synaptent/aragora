"""Whose debate it is when one is started on the combined HTTP and WebSocket server."""

import asyncio
import contextlib
import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

import aragora.billing.auth.config as jwt_config
from aragora.billing.auth.tokens import create_access_token
from aragora.server.startup import accounts as startup
from aragora.server.stream.servers import AiohttpUnifiedServer
from aragora.server.stream.sign_in import (
    register_local_accounts,
    unreadable_accounts_answer_503,
)
from aragora.storage import UserStore
from aragora.storage.user_store.singleton import reset_user_store, set_user_store
from aragora.tenancy.membership import (
    MembershipLookupError,
    register_user_store,
    registered_user_store,
)

API_KEY = "ara_made_up_key_for_tests"
EVERY_REFUSAL = [
    web.HTTPOk,
    web.HTTPNotFound,
    web.HTTPUnauthorized,
    web.HTTPForbidden,
    web.HTTPInternalServerError,
]
DATA_FOLDERS = ("ARAGORA_DATA_DIR", "ARAGORA_NOMIC_DIR")


@pytest.fixture(autouse=True)
def _no_leftover_stores(monkeypatch):
    monkeypatch.setenv("ARAGORA_JWT_SECRET", "stream-server-test-secret-" + "s" * 32)
    monkeypatch.setattr(jwt_config, "_jwt_secret_cache", None)
    for name in ("DATABASE_URL", "ARAGORA_POSTGRES_DSN", "ARAGORA_DB_BACKEND", *DATA_FOLDERS):
        monkeypatch.delenv(name, raising=False)
    register_user_store(None)
    reset_user_store()
    yield
    register_user_store(None)
    reset_user_store()


class Accounts:
    """One member of one organization, and the two ways they can sign in."""

    def __init__(self, folder):
        folder.mkdir(exist_ok=True)
        self.store = UserStore(folder / "users.db")
        boss = self.store.create_user("boss@example.test", "hash", "salt")
        self.org_id = self.store.create_organization("Org A", owner_id=boss.id).id
        self.user_id = self.store.create_user("member@example.test", "hash", "salt").id
        self.store.add_user_to_org(self.user_id, self.org_id, "member")
        key_hash = hashlib.sha256(API_KEY.encode()).hexdigest()
        self.store.update_user(self.user_id, api_key_hash=key_hash)
        token = create_access_token(self.user_id, "member@example.test", self.org_id, "member")
        self.sign_ins = {"jwt": token, "key": API_KEY}

    def sql(self, statement, *values):
        with sqlite3.connect(self.store.db_path) as conn:
            conn.execute(statement, values)


@pytest.fixture
def accounts(tmp_path):
    accounts = Accounts(tmp_path / "accounts")
    set_user_store(accounts.store)
    return accounts


@pytest.fixture(params=["jwt", "key"])
def bearer(request, accounts):
    return accounts.sign_ins[request.param]


async def start_debate(tmp_path, bearer=None, *, token_required=False, gate=(True, 10)):
    """Return the response and, if a debate started, the user and organization it is for."""
    server = AiohttpUnifiedServer(port=8080, nomic_dir=tmp_path)
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    request = MagicMock(headers=headers, remote="127.0.0.1")
    request.json = AsyncMock(return_value={"question": "Made-up question?"})
    executor = MagicMock()
    module = "aragora.server.stream.servers"
    with (
        patch(f"{module}.auth_config", MagicMock(enabled=token_required)),
        patch("aragora.server.auth.check_auth", return_value=gate),
        patch(f"{module}.DEBATE_AVAILABLE", True),
        patch(f"{module}.get_debate_executor", return_value=executor),
    ):
        response = await server._handle_start_debate(request)
    started = executor.submit.call_args
    return response.status, started.args[-2:] if started else None


async def test_debate_belongs_to_the_account(tmp_path, accounts, bearer):
    assert await start_debate(tmp_path, bearer) == (200, (accounts.user_id, accounts.org_id))


async def test_moved_to_another_organization(tmp_path, accounts, bearer):
    boss = accounts.store.create_user("other@example.test", "hash", "salt")
    other = accounts.store.create_organization("Org B", owner_id=boss.id)
    accounts.store.add_user_to_org(accounts.user_id, other.id, "member")
    assert await start_debate(tmp_path, bearer) == (200, (accounts.user_id, other.id))


async def test_removed_from_the_organization(tmp_path, accounts, bearer):
    accounts.store.remove_user_from_org(accounts.user_id)
    assert await start_debate(tmp_path, bearer) == (200, (accounts.user_id, ""))


async def test_deactivated_account_is_refused(tmp_path, accounts, bearer):
    accounts.store.update_user(accounts.user_id, is_active=False)
    assert await start_debate(tmp_path, bearer) == (401, None)


async def test_deleted_account_is_refused(tmp_path, accounts, bearer):
    accounts.sql("DELETE FROM users WHERE id = ?", accounts.user_id)
    assert await start_debate(tmp_path, bearer) == (401, None)


async def test_expired_key_is_refused(tmp_path, accounts):
    expired = datetime.now(timezone.utc) - timedelta(days=1)
    accounts.store.update_user(accounts.user_id, api_key_expires_at=expired)
    assert await start_debate(tmp_path, API_KEY) == (401, None)


@pytest.mark.parametrize("bearer", ["ara_nobody_has_this_key", "not.a.jwt"])
async def test_sign_in_that_is_not_valid_is_refused(tmp_path, accounts, bearer):
    assert await start_debate(tmp_path, bearer) == (401, None)


async def test_accounts_that_cannot_be_read(tmp_path, accounts, bearer):
    accounts.sql("ALTER TABLE users RENAME TO users_gone")
    assert await start_debate(tmp_path, bearer) == (503, None)


async def test_organization_that_cannot_be_read(tmp_path, accounts, bearer):
    accounts.sql("ALTER TABLE organizations RENAME TO organizations_gone")
    assert await start_debate(tmp_path, bearer) == (503, None)


@pytest.mark.parametrize("gate", [None, (False, -1)])
async def test_signed_out_tokens_that_cannot_be_read(tmp_path, accounts, gate):
    setup = {"token_required": True, "gate": gate} if gate else {}
    with patch(
        "aragora.billing.auth.blacklist.is_token_revoked_persistent",
        side_effect=ConnectionRefusedError,
    ):
        assert await start_debate(tmp_path, accounts.sign_ins["jwt"], **setup) == (503, None)


@pytest.mark.parametrize("remaining, status", [(0, 429), (-1, 401)])
async def test_server_token_gate_still_refuses(tmp_path, accounts, remaining, status):
    gate = (False, remaining)
    for bearer in (None, *accounts.sign_ins.values()):
        assert await start_debate(tmp_path, bearer, token_required=True, gate=gate) == (
            status,
            None,
        )


async def test_local_file_does_not_stand_in_for_postgresql(tmp_path, accounts, bearer, monkeypatch):
    monkeypatch.setenv("ARAGORA_DB_BACKEND", "postgres")
    monkeypatch.setenv("ARAGORA_POSTGRES_DSN", "postgresql://nobody@127.0.0.1:1/none")
    assert await start_debate(tmp_path, bearer) == (503, None)


@pytest.mark.parametrize("bearer", [None, "made-up-static-token", "debate-1:1893456000:signature"])
async def test_no_personal_sign_in_starts_a_debate_without_an_owner(tmp_path, accounts, bearer):
    accounts.sql("ALTER TABLE users RENAME TO users_gone")
    assert await start_debate(tmp_path, bearer) == (200, ("", ""))


async def test_registered_store_is_used_before_the_global_one(tmp_path, accounts):
    registered = Accounts(tmp_path / "registered")
    register_user_store(registered.store)
    assert await start_debate(tmp_path, registered.sign_ins["jwt"]) == (
        200,
        (registered.user_id, registered.org_id),
    )
    assert await start_debate(tmp_path, accounts.sign_ins["jwt"]) == (401, None)


async def test_server_reads_the_accounts_in_its_own_folder(tmp_path, accounts):
    own = Accounts(tmp_path / "own")
    register_local_accounts(tmp_path / "own")
    assert await start_debate(tmp_path, own.sign_ins["jwt"]) == (200, (own.user_id, own.org_id))
    register_local_accounts(tmp_path / "accounts")
    assert await start_debate(tmp_path, accounts.sign_ins["jwt"]) == (401, None)


@pytest.mark.parametrize("setting", DATA_FOLDERS)
async def test_accounts_in_the_folder_the_settings_name(tmp_path, monkeypatch, setting, caplog):
    own, named = Accounts(tmp_path / "own"), Accounts(tmp_path / "named")
    monkeypatch.setenv(setting, str(tmp_path / "named"))
    register_local_accounts(tmp_path / "own")
    assert await start_debate(tmp_path, named.sign_ins["jwt"]) == (
        200,
        (named.user_id, named.org_id),
    )
    assert await start_debate(tmp_path, own.sign_ins["jwt"]) == (401, None)
    assert f"Those in {own.store.db_path} are not used" in caplog.text


async def test_no_warning_when_the_settings_name_the_servers_folder(tmp_path, monkeypatch, caplog):
    own = Accounts(tmp_path / "own")
    monkeypatch.setenv("ARAGORA_DATA_DIR", str(tmp_path / "own"))
    assert register_local_accounts(tmp_path / "own").db_path == own.store.db_path
    assert "not used" not in caplog.text


async def test_accounts_in_the_servers_folder_when_the_named_one_has_none(tmp_path, monkeypatch):
    own = Accounts(tmp_path / "own")
    monkeypatch.setenv("ARAGORA_DATA_DIR", str(tmp_path / "named"))
    assert register_local_accounts(tmp_path / "own").db_path == own.store.db_path


async def test_named_folder_is_used_before_anyone_has_signed_up(tmp_path, monkeypatch):
    monkeypatch.setenv("ARAGORA_DATA_DIR", str(tmp_path / "named"))
    store = register_local_accounts(tmp_path / "own")
    assert store.db_path == tmp_path / "named" / "users.db"


async def test_accounts_are_let_go_when_the_server_cannot_start(tmp_path):
    database = MagicMock()
    server = AiohttpUnifiedServer(host="127.0.0.1", port=0, nomic_dir=tmp_path)
    with (
        patch("aragora.server.startup.accounts.open_accounts", AsyncMock(return_value=database)),
        patch("aiohttp.web.TCPSite.start", AsyncMock(side_effect=OSError("port in use"))),
        pytest.raises(OSError, match="port in use"),
    ):
        await server.start()
    database.stop.assert_called_once_with()
    assert registered_user_store() is None


async def test_running_server_has_the_accounts_ready(tmp_path):
    database = MagicMock()
    with patch("aragora.server.startup.accounts.open_accounts", AsyncMock(return_value=database)):
        server = AiohttpUnifiedServer(host="127.0.0.1", port=0, nomic_dir=tmp_path)
        running = asyncio.create_task(server.start())
        while server._stop_event is None and not running.done():
            await asyncio.sleep(0.01)
        database.stop.assert_not_called()
        assert registered_user_store().db_path == tmp_path / "users.db"
        server.stop()
        await running
        database.stop.assert_called_once_with()
        assert registered_user_store() is None


@pytest.mark.parametrize("raised", [False, True])
@pytest.mark.parametrize(
    "outcome, status",
    [(200, 200), (404, 404), (401, 503), (403, 503), (500, 503), (MembershipLookupError, 503)],
)
async def test_signed_in_callers_get_503_when_accounts_cannot_be_read(
    tmp_path, accounts, outcome, status, raised, monkeypatch
):
    site = "http://localhost:3000"
    monkeypatch.setattr(startup, "_last_failure", float("-inf"))

    def postgresql_does_not_answer():
        with contextlib.suppress(MembershipLookupError):
            startup._unreadable()

    async def page(request):
        if request.fails:
            postgresql_does_not_answer()
        if outcome is MembershipLookupError:
            raise outcome
        if raised:
            raise next(c for c in EVERY_REFUSAL if c.status_code == outcome)
        return web.Response(status=outcome)

    async def ask(bearer, fails):
        sent = {"Authorization": f"Bearer {bearer}"} if bearer else {}
        request = MagicMock(headers={**sent, "Origin": site}, fails=fails)
        with patch("aragora.server.stream.servers.WS_ALLOWED_ORIGINS", [site]):
            try:
                return await middleware(request, page)
            except web.HTTPException as answer:
                return answer

    middleware = unreadable_accounts_answer_503(
        AiohttpUnifiedServer(nomic_dir=tmp_path)._cors_headers
    )
    for bearer in accounts.sign_ins.values():
        answer = await ask(bearer, fails=True)
        assert answer.status == status
        if status == 503:
            assert answer.headers["Access-Control-Allow-Origin"] == site
    if outcome is not MembershipLookupError:
        assert (await ask(None, fails=True)).status == outcome
        assert (await ask(accounts.sign_ins["jwt"], fails=False)).status == outcome


async def test_usage_limit_is_the_current_organizations(tmp_path, accounts, bearer):
    with patch("aragora.billing.usage.UsageTracker") as tracker:
        tracker.return_value.get_summary.return_value.total_debates = 10
        assert await start_debate(tmp_path, bearer, token_required=True) == (402, None)
        tracker.return_value.get_summary.assert_called_once_with(accounts.org_id)
        tracker.return_value.get_summary.return_value.total_debates = 9
        status, _ = await start_debate(tmp_path, bearer, token_required=True)
        assert status == 200

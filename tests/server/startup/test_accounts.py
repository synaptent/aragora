"""A server whose accounts are in PostgreSQL, started while PostgreSQL can't be reached."""

import asyncio
import logging
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from asyncpg.exceptions import (
    AdminShutdownError,
    CannotConnectNowError,
    ConnectionDoesNotExistError,
    DataError,
    InterfaceError,
    ReadOnlySQLTransactionError,
    TooManyConnectionsError,
    UniqueViolationError,
)

from aragora.server.startup import accounts as startup
from aragora.storage import token_blacklist_store as signed_out
from aragora.storage.pool_manager import is_pool_initialized
from aragora.storage.user_store import PostgresUserStore, UserStore, get_user_store
from aragora.storage.user_store.singleton import reset_user_store, set_user_store
from aragora.tenancy.membership import (
    MembershipLookupError,
    current_account,
    register_user_store,
    registered_user_store,
)

ADDRESS = "postgresql://nobody@127.0.0.1:1/none"
SUPABASE = "postgresql://nobody@127.0.0.1:1/supabase"


@pytest.fixture(autouse=True)
def _postgresql_configured(monkeypatch, tmp_path):
    for name in (
        "DATABASE_URL",
        "SUPABASE_POSTGRES_DSN",
        "ARAGORA_BLACKLIST_BACKEND",
        "ARAGORA_USER_STORE_BACKEND",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ARAGORA_DB_BACKEND", "postgres")
    monkeypatch.setenv("ARAGORA_POSTGRES_DSN", ADDRESS)
    monkeypatch.setenv("ARAGORA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(signed_out, "_blacklist_backend", None)
    monkeypatch.setattr(startup, "_waiting", False)
    monkeypatch.setattr(startup, "_last_failure", float("-inf"))
    monkeypatch.setattr(startup, "FIRST_WAIT", 0.01)
    monkeypatch.setattr(startup, "LONGEST_WAIT", 0.01)
    register_user_store(None)
    reset_user_store()
    yield
    register_user_store(None)
    reset_user_store()


class Database:
    """Stands in for PostgreSQL: whether it answers, and which of the two tables can be read."""

    def __init__(self):
        self.up = False
        self.unreadable = set()
        self.opened = None
        self.pools = []
        self.loops = set()
        self.addresses = []

    async def create_pool(self, address, **_settings):
        if not self.up:
            raise ConnectionRefusedError
        self.addresses.append(address)
        self.loops.add(asyncio.get_running_loop())
        self.pools.append(MagicMock(close=AsyncMock()))
        return self.pools[-1]

    def read(self, table):
        async def run(*args):
            assert self.loops == {asyncio.get_running_loop()}
            if table in self.unreadable:
                raise ConnectionResetError
            return args[-1] == "someone"

        return run

    def start_server(self):
        self.opened = asyncio.run(startup.open_accounts())

    def wait_until_used(self):
        deadline = time.monotonic() + 5
        while startup._waiting and time.monotonic() < deadline:
            time.sleep(0.01)
        assert_postgresql_is_used()


@pytest.fixture
def database():
    db = Database()
    blacklist = signed_out.PostgresBlacklist
    with (
        patch("asyncpg.create_pool", db.create_pool),
        patch.object(PostgresUserStore, "initialize", AsyncMock()),
        patch.object(blacklist, "initialize", AsyncMock()),
        patch.object(PostgresUserStore, "get_user_by_id_async", db.read("accounts")),
        patch.object(blacklist, "contains_async", db.read("signed out")),
    ):
        yield db
        if db.opened:
            db.opened.stop()
            assert not db.opened._thread.is_alive()


def assert_nothing_can_be_used():
    assert startup._waiting
    sign_outs = signed_out.get_blacklist_backend()
    uses = [lambda: sign_outs.contains("x"), lambda: sign_outs.add("x", 1.0)]
    for store in (registered_user_store(), get_user_store()):
        uses += [
            lambda store=store: store.get_user_by_id("someone"),
            lambda store=store: store.create_user("new@example.test", "hash", "salt"),
            lambda store=store: store.update_user("someone", role="owner"),
        ]
    for use in uses:
        with pytest.raises(MembershipLookupError):
            use()


def assert_postgresql_is_used():
    assert not startup._waiting
    assert get_user_store() is registered_user_store()
    assert registered_user_store().get_user_by_id("someone") is True
    assert signed_out.get_blacklist_backend().contains("someone") is True


def test_postgresql_is_used_from_the_start(database):
    database.up = True
    database.start_server()
    assert_postgresql_is_used()


async def test_accounts_can_be_read_from_code_that_blocks_an_event_loop(database):
    database.up = True
    database.opened = await startup.open_accounts()
    assert_postgresql_is_used()


def test_other_stores_stay_where_they_are(database):
    database.up = True
    database.start_server()
    assert not is_pool_initialized()


@pytest.mark.parametrize("kind", ["local file", "PostgreSQL"])
def test_store_opened_before_the_server_started_is_replaced(database, tmp_path, kind):
    local = kind == "local file"
    set_user_store(UserStore(tmp_path / "users.db") if local else PostgresUserStore(MagicMock()))
    signed_out.set_blacklist_backend(signed_out.InMemoryBlacklist())
    database.start_server()
    assert_nothing_can_be_used()
    database.up = True
    database.wait_until_used()


def test_other_servers_keep_accounts_in_the_shared_database(database, monkeypatch):
    monkeypatch.delenv("ARAGORA_DB_BACKEND")
    monkeypatch.setenv("SUPABASE_POSTGRES_DSN", SUPABASE)
    monkeypatch.setenv("ARAGORA_USER_STORE_BACKEND", "postgres")
    database.up = True
    database.start_server()
    assert database.addresses == [SUPABASE]


def test_with_the_shared_pool_off_a_stores_own_setting_counts(database, monkeypatch):
    monkeypatch.setenv("ARAGORA_USE_SHARED_POOL", "false")
    monkeypatch.setenv("SUPABASE_POSTGRES_DSN", SUPABASE)
    monkeypatch.setenv("ARAGORA_USER_STORE_BACKEND", "supabase")
    database.up = True
    database.start_server()
    assert database.addresses == [SUPABASE, ADDRESS]


def test_without_a_shared_database_each_store_has_its_own(database, monkeypatch):
    monkeypatch.setenv("ARAGORA_DB_BACKEND", "sqlite")
    monkeypatch.setenv("SUPABASE_POSTGRES_DSN", SUPABASE)
    monkeypatch.setenv("ARAGORA_USER_STORE_BACKEND", "supabase")
    monkeypatch.setenv("ARAGORA_BLACKLIST_BACKEND", "postgres")
    database.up = True
    database.start_server()
    assert database.addresses == [SUPABASE, ADDRESS]
    assert_postgresql_is_used()


def test_recovers_when_postgresql_comes_back(database, caplog):
    caplog.set_level(logging.WARNING, startup.__name__)
    database.start_server()
    time.sleep(0.1)
    assert_nothing_can_be_used()
    database.up = True
    database.wait_until_used()
    warnings = [r.getMessage() for r in caplog.records if r.name == startup.__name__]
    assert len(warnings) == 2
    assert "ConnectionRefusedError" in warnings[0]


@pytest.mark.parametrize("table", ["accounts", "signed out"])
def test_both_are_used_or_neither(database, table):
    database.up = True
    database.unreadable = {table}
    database.start_server()
    time.sleep(0.1)
    assert_nothing_can_be_used()
    database.unreadable = set()
    database.wait_until_used()


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionRefusedError,
        asyncio.TimeoutError,
        InterfaceError("pool is closed"),
        ConnectionDoesNotExistError,
        AdminShutdownError,
        TooManyConnectionsError,
    ],
)
def test_postgresql_stopping_later_is_told_apart_and_recovers(
    database, failure, monkeypatch, caplog
):
    monkeypatch.setattr(startup, "LONGEST_WAIT", 60.0)
    caplog.set_level(logging.WARNING, startup.__name__)
    database.up = True
    database.start_server()
    before = time.monotonic()
    assert not startup.accounts_unreadable_since(before)
    with patch.object(PostgresUserStore, "update_user_async", AsyncMock(side_effect=failure)):
        for _ in range(3):
            with pytest.raises(MembershipLookupError):
                registered_user_store().update_user("someone", role="owner")
    assert startup.accounts_unreadable_since(before)
    assert len([r for r in caplog.records if r.name == startup.__name__]) == 1
    assert_postgresql_is_used()
    assert not startup.accounts_unreadable_since(time.monotonic())


@pytest.mark.parametrize("refusal", [UniqueViolationError, DataError, ValueError])
def test_refused_change_is_not_an_outage(database, refusal):
    database.up = True
    with patch.object(PostgresUserStore, "create_user_async", AsyncMock(side_effect=refusal)):
        database.start_server()
        before = time.monotonic()
        with pytest.raises(refusal):
            registered_user_store().create_user("new@example.test", "hash", "salt")
    assert not startup.accounts_unreadable_since(before)


def test_nothing_can_be_used_after_the_server_stopped(database):
    database.up = True
    database.start_server()
    still_held = registered_user_store()
    database.opened.stop()
    database.opened.stop()
    assert_nothing_can_be_used()
    with pytest.raises(MembershipLookupError):
        still_held.get_user_by_id("someone")
    database.pools[0].close.assert_awaited_once()


@pytest.mark.parametrize("answer", ["none", "in time", "refused"])
def test_connections_opened_while_the_server_stops_are_closed(database, answer):
    database.start_server()
    reached = threading.Event()

    async def initialize(_store):
        reached.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if answer == "none":
                raise
            if answer == "refused":
                raise ConnectionResetError from None

    with patch.object(PostgresUserStore, "initialize", initialize):
        database.up = True
        assert reached.wait(5)
        database.opened.stop()
    assert not database.opened._thread.is_alive()
    assert_nothing_can_be_used()
    closed = database.pools[0]
    assert closed.terminate.called if answer == "refused" else closed.close.await_count == 1


def test_old_role_in_the_local_file_is_not_used(database, tmp_path):
    local = UserStore(tmp_path / "users.db")
    removed = local.create_user("removed@example.test", "hash", "salt")
    local.create_organization("Org A", owner_id=removed.id)
    database.start_server()
    with pytest.raises(MembershipLookupError):
        current_account(removed.id)


def test_database_that_is_still_starting_is_tried_again(database):
    database.up = True
    with patch("asyncpg.create_pool", AsyncMock(side_effect=CannotConnectNowError)):
        database.start_server()
        assert_nothing_can_be_used()
    database.wait_until_used()


def test_read_only_database_is_used(database):
    database.up = True
    refused = AsyncMock(side_effect=ReadOnlySQLTransactionError)
    with patch.object(signed_out.PostgresBlacklist, "initialize", refused):
        database.start_server()
    assert_postgresql_is_used()


def test_waits_get_longer_up_to_a_limit(database, monkeypatch):
    monkeypatch.setattr(startup, "FIRST_WAIT", 5.0)
    monkeypatch.setattr(startup, "LONGEST_WAIT", 60.0)
    waits = []

    async def note(seconds):
        waits.append(seconds)
        database.up = len(waits) == 6

    with patch.object(startup.asyncio, "sleep", note):
        database.start_server()
        database.wait_until_used()
    assert waits == [5, 10, 20, 40, 60, 60]


@pytest.mark.parametrize("setting", ["ARAGORA_DB_BACKEND", "ARAGORA_POSTGRES_DSN", "no driver"])
def test_sqlite_on_purpose_or_no_driver_is_left_alone(database, monkeypatch, setting):
    if setting == "no driver":
        monkeypatch.setattr("aragora.storage.postgres_store.ASYNCPG_AVAILABLE", False)
    else:
        monkeypatch.setenv(setting, "sqlite" if setting == "ARAGORA_DB_BACKEND" else "")
    database.start_server()
    assert database.opened is None
    assert registered_user_store() is None
    assert signed_out._blacklist_backend is None
    assert not startup._waiting


def test_accounts_kept_in_sqlite_wait_for_a_list_in_postgresql(database, monkeypatch):
    monkeypatch.setenv("ARAGORA_USER_STORE_BACKEND", "sqlite")
    database.up = True
    database.unreadable = {"signed out"}
    database.start_server()
    assert startup._waiting
    with pytest.raises(MembershipLookupError):
        signed_out.get_blacklist_backend().contains("x")
    assert registered_user_store() is None
    PostgresUserStore.initialize.assert_not_awaited()


@pytest.mark.parametrize(
    "name, value, in_postgresql",
    [
        ("ARAGORA_BLACKLIST_BACKEND", "redis", False),
        ("ARAGORA_BLACKLIST_BACKEND", "memory", False),
        ("ARAGORA_BLACKLIST_BACKEND", "sqlite", False),
        ("ARAGORA_BLACKLIST_BACKEND", "postgres", True),
        ("ARAGORA_DB_BACKEND", "redis", False),
    ],
)
def test_signed_out_list_kept_elsewhere_stays_there(
    database, monkeypatch, name, value, in_postgresql
):
    monkeypatch.setenv(name, value)
    database.start_server()
    assert (signed_out._blacklist_backend is not None) is in_postgresql
    with pytest.raises(MembershipLookupError):
        registered_user_store().get_user_by_id("someone")

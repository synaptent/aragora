"""Accounts and signed-out sign-ins of a server that keeps them in PostgreSQL.

Stores fall back to a local SQLite file when PostgreSQL can't be reached as the server
starts. For these two that is not safe: the file can still hold the old role of someone who
was demoted or removed, and whatever is saved in it is lost once PostgreSQL is used again.
So until both can be read from PostgreSQL, using either raises
:class:`MembershipLookupError`, which a request answers with 503.

A server calls :func:`open_accounts` when it starts, before it takes requests, and stops what
it returns when it stops.

They have their own connections, because opening the shared pool would also move every other
store that is now in a local file to PostgreSQL, without the records saved in that file.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from typing import Any, NoReturn

from aragora.storage.connection_factory import resolve_database_config
from aragora.storage.token_blacklist_store import (
    BlacklistBackend,
    PostgresBlacklist,
    blacklist_in_postgresql,
    set_blacklist_backend,
)
from aragora.storage.user_store import PostgresUserStore, set_user_store
from aragora.tenancy.membership import (
    MembershipLookupError,
    accounts_in_postgresql,
    register_user_store,
)

logger = logging.getLogger(__name__)

FIRST_WAIT = 5.0
LONGEST_WAIT = 60.0
CALL_TIMEOUT = 30.0

_waiting = False


def waiting_for_accounts() -> bool:
    """True while accounts or signed-out sign-ins are in PostgreSQL but can't be read yet."""
    return _waiting


async def open_accounts() -> AccountsDatabase | None:
    """Use the accounts and signed-out sign-ins in PostgreSQL, if that is where they belong.

    Returns after the first attempt. If it failed, more follow in the background until the
    caller stops the returned database, which it does when the server stops.
    """
    belongs_there = {"user": accounts_in_postgresql(), "blacklist": blacklist_in_postgresql()}
    # People sign up on the other servers, which keep both stores in the shared pool's database
    # even if a store's own setting names another one
    shared = resolve_database_config("shared").dsn
    addresses = {
        name: shared or resolve_database_config(name).dsn
        for name, belongs in belongs_there.items()
        if belongs
    }
    if not addresses:
        return None
    database = AccountsDatabase(addresses)
    await asyncio.to_thread(database.start)
    return database


class AccountsDatabase:
    """Connections to PostgreSQL on an event loop in a thread of their own.

    Connections work only on the loop that opened them, and the stores are also called from
    code that blocks the server's loop, which could then never answer.
    """

    def __init__(self, addresses: dict[str, str | None]) -> None:
        self._addresses = addresses
        self._pools: list[Any] = []
        self._tried = threading.Event()
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._run()), name="accounts-database", daemon=True
        )

    def start(self) -> None:
        self._thread.start()
        self._tried.wait()

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._stopping.set)
        self._thread.join(CALL_TIMEOUT)

    async def _run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = asyncio.Event()
        opening = asyncio.create_task(self._open())
        await self._stopping.wait()
        opening.cancel()
        for pool in self._pools:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(pool.close(), 5)

    async def _open(self) -> None:
        try:
            self._refuse_local_files()
            if await self._use_postgresql():
                return
            logger.warning(
                "PostgreSQL can't be used yet. Signed-in callers get 503 until it can; "
                "trying again in the background"
            )
        finally:
            self._tried.set()
        wait = FIRST_WAIT
        while True:
            await asyncio.sleep(wait)
            if await self._use_postgresql():
                logger.warning("PostgreSQL answers. Signed-in callers are accepted again")
                return
            wait = min(wait * 2, LONGEST_WAIT)

    async def _use_postgresql(self) -> bool:
        """Switch to PostgreSQL if all that belongs there can be read, else change nothing."""
        global _waiting
        import asyncpg

        pools: dict[str | None, Any] = {}
        stores: dict[str, Any] = {}
        try:
            for name, address in self._addresses.items():
                if address not in pools:
                    pools[address] = await asyncpg.create_pool(
                        address, min_size=1, max_size=5, timeout=10, command_timeout=CALL_TIMEOUT
                    )
                open_store = _open_accounts_table if name == "user" else _open_signed_out_list
                stores[name] = _OnItsOwnLoop(await open_store(pools[address]), self._loop)
        except Exception as exc:  # noqa: BLE001 - a wrong password or a starting database isn't an OSError
            logger.debug("PostgreSQL can't be used yet: %s", type(exc).__name__)
            for pool in pools.values():
                pool.terminate()
            return False
        self._pools = list(pools.values())
        self._use(stores.get("user"), stores.get("blacklist"))
        _waiting = False
        return True

    def _refuse_local_files(self) -> None:
        global _waiting
        _waiting = True
        self._use(_UnreadableAccounts(), _UnreadableList())

    def _use(self, accounts: Any, signed_out: Any) -> None:
        # The list first, so that no account is found before its sign-in can be checked against it
        if "blacklist" in self._addresses:
            set_blacklist_backend(signed_out)
        if "user" in self._addresses:
            set_user_store(accounts)
            register_user_store(accounts)


async def _open_accounts_table(pool: Any) -> PostgresUserStore:
    store = PostgresUserStore(pool)
    await store.initialize()
    await store.get_user_by_id_async("")
    return store


async def _open_signed_out_list(pool: Any) -> PostgresBlacklist:
    from asyncpg.exceptions import ReadOnlySQLTransactionError

    store = PostgresBlacklist(pool)
    with contextlib.suppress(ReadOnlySQLTransactionError):
        await store.initialize()
    await store.contains_async("")
    return store


class _OnItsOwnLoop:
    """The blocking methods of a PostgreSQL store, run on the loop that owns its connections."""

    def __init__(self, store: Any, loop: asyncio.AbstractEventLoop) -> None:
        self._store = store
        self._loop = loop

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._store, f"{name}_async")

        def call(*args: Any, **kwargs: Any) -> Any:
            answer = asyncio.wait_for(method(*args, **kwargs), CALL_TIMEOUT)
            # The second limit is for a loop that stopped before it could start the call
            return asyncio.run_coroutine_threadsafe(answer, self._loop).result(CALL_TIMEOUT + 5)

        return call


def _unreadable() -> NoReturn:
    raise MembershipLookupError("accounts are in PostgreSQL, which can't be used yet")


class _UnreadableAccounts:
    def __getattr__(self, name: str) -> NoReturn:
        _unreadable()


class _UnreadableList(BlacklistBackend):
    def add(self, token_jti: str, expires_at: float) -> None:
        _unreadable()

    def contains(self, token_jti: str) -> bool:
        _unreadable()

    def cleanup_expired(self) -> int:
        _unreadable()


__all__ = ["AccountsDatabase", "open_accounts", "waiting_for_accounts"]

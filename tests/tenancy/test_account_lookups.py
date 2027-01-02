"""Tests for running account lookups on their own threads."""

from __future__ import annotations

import asyncio
import contextvars
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from aragora.storage import pool_manager
from aragora.storage.token_blacklist_store import PostgresBlacklist, SQLiteBlacklist
from aragora.storage.user_store import UserStore
from aragora.storage.user_store.postgres_store import PostgresUserStore
from aragora.tenancy import account_lookups
from aragora.tenancy.account_lookups import MAX_ACCOUNT_LOOKUPS, run_account_lookup

WAIT = 20


@pytest.fixture(autouse=True)
def own_threads(monkeypatch):
    """New threads for each test, and none left behind."""
    threads = account_lookups._LookupThreads(MAX_ACCOUNT_LOOKUPS)
    monkeypatch.setattr(account_lookups, "_threads", threads)
    yield
    threads.stop(WAIT)
    assert not any(thread.is_alive() for thread in threads._threads)


async def _on_every_thread(lookup):
    """Run ``lookup`` once on each thread: none starts before all have arrived."""
    everyone = threading.Barrier(MAX_ACCOUNT_LOOKUPS)

    def together():
        everyone.wait(WAIT)
        return threading.get_ident(), lookup()

    answers = await asyncio.gather(
        *(run_account_lookup(together) for _ in range(MAX_ACCOUNT_LOOKUPS))
    )
    assert len({thread for thread, _ in answers}) == MAX_ACCOUNT_LOOKUPS
    return dict(answers)


async def _until(condition):
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)


@pytest.fixture
def accounts(tmp_path):
    store = UserStore(tmp_path / "users.db")
    yield store
    store.close()


@pytest.fixture
def revoked(tmp_path):
    store = SQLiteBlacklist(tmp_path / "revoked.db")
    yield store
    store.close()


async def test_returns_the_answer_and_passes_arguments():
    def lookup(user_id, *, active):
        return user_id, active, threading.current_thread() is threading.main_thread()

    assert await run_account_lookup(lookup, "user-1", active=True) == ("user-1", True, False)


async def test_raises_the_error_of_the_lookup():
    def lookup():
        raise LookupError("no such account")

    with pytest.raises(LookupError, match="no such account"):
        await run_account_lookup(lookup)


async def test_each_thread_has_its_own_account_connection(accounts):
    callers_own = accounts._get_connection()

    first = await _on_every_thread(accounts._get_connection)
    second = await _on_every_thread(accounts._get_connection)

    assert len({id(connection) for connection in first.values()}) == MAX_ACCOUNT_LOOKUPS
    assert all(connection is not callers_own for connection in first.values())
    assert second == first


async def test_each_thread_has_its_own_revocation_connection(revoked):
    callers_own = revoked._get_conn()

    connections = await _on_every_thread(revoked._get_conn)

    assert len({id(connection) for connection in connections.values()}) == MAX_ACCOUNT_LOOKUPS
    assert all(connection is not callers_own for connection in connections.values())


async def test_every_thread_sees_a_change_at_once(accounts, revoked):
    user = accounts.create_user("member@example.com", "hash", "salt", name="Member")
    org = accounts.create_organization("Org", user.id)

    def read():
        return accounts.get_user_by_id(user.id).org_id, revoked.contains("sign-in-1")

    assert set((await _on_every_thread(read)).values()) == {(org.id, False)}

    accounts.update_user(user.id, org_id=None)
    revoked.add("sign-in-1", time.time() + 600)

    assert set((await _on_every_thread(read)).values()) == {(None, True)}


async def test_a_lookup_does_not_see_the_callers_context():
    request_id = contextvars.ContextVar("request_id", default=None)
    request_id.set("caller")

    assert await run_account_lookup(request_id.get) is None


async def test_normal_lookups_go_on_beside_slow_ones():
    release = threading.Event()
    slow = [
        asyncio.create_task(run_account_lookup(release.wait, WAIT))
        for _ in range(MAX_ACCOUNT_LOOKUPS - 1)
    ]
    try:
        normal = asyncio.gather(*(run_account_lookup(str, number) for number in range(50)))
        assert await asyncio.wait_for(normal, WAIT / 2) == [str(number) for number in range(50)]
        assert not any(task.done() for task in slow)
    finally:
        release.set()
    assert await asyncio.gather(*slow) == [True] * len(slow)


async def test_only_a_limited_number_runs_at_once():
    release = threading.Event()
    lock = threading.Lock()
    started = []

    def lookup(number):
        with lock:
            started.append(number)
        release.wait(WAIT)
        return number

    wanted = MAX_ACCOUNT_LOOKUPS + 3
    tasks = [asyncio.create_task(run_account_lookup(lookup, number)) for number in range(wanted)]
    try:
        await _until(lambda: len(started) == MAX_ACCOUNT_LOOKUPS)
        await asyncio.sleep(0.1)
        assert len(started) == MAX_ACCOUNT_LOOKUPS
    finally:
        release.set()
    assert await asyncio.gather(*tasks) == list(range(wanted))


async def test_a_cancelled_caller_leaves_no_waiting_lookup():
    release = threading.Event()
    ran = []
    blocking = [
        asyncio.create_task(run_account_lookup(release.wait, WAIT))
        for _ in range(MAX_ACCOUNT_LOOKUPS)
    ]
    try:
        waiting = asyncio.create_task(run_account_lookup(ran.append, "ran"))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    finally:
        release.set()
    await asyncio.gather(*blocking)
    await _on_every_thread(lambda: None)
    assert ran == []


class _Pool:
    """Stands in for an asyncpg pool, which only works on the loop that opened it."""

    def __init__(self, row):
        self.row = row
        self.loops = []

    def acquire(self):
        return self

    async def __aenter__(self):
        self.loops.append(asyncio.get_running_loop())
        return SimpleNamespace(fetchrow=self._fetchrow)

    async def __aexit__(self, *exc):
        return None

    async def _fetchrow(self, *_query):
        await asyncio.sleep(0)
        return self.row


async def test_postgres_lookups_run_on_the_loop_of_the_pool(monkeypatch):
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(pool_manager, "_pool_event_loop", loop)
    accounts_pool, revoked_pool = _Pool(None), _Pool({"found": 1})
    accounts = PostgresUserStore(accounts_pool)
    revoked = PostgresBlacklist(revoked_pool)

    answers = await _on_every_thread(
        lambda: (accounts.get_user_by_id("nobody"), revoked.contains("sign-in-1"))
    )

    assert set(answers.values()) == {(None, True)}
    assert accounts_pool.loops == revoked_pool.loops == [loop] * MAX_ACCOUNT_LOOKUPS


def _run_process(lookup):
    code = f"""
        import asyncio, threading, time
        from aragora.tenancy.account_lookups import run_account_lookup

        started = threading.Event()

        def lookup():
            started.set()
            {lookup}

        async def serve():
            task = asyncio.create_task(run_account_lookup(lookup))
            while not started.is_set():
                await asyncio.sleep(0.01)
            task.cancel()
            print("stopping", time.time(), flush=True)

        asyncio.run(serve())
    """
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, timeout=120
    )
    ended = time.time()
    assert done.returncode == 0, done.stderr
    stopping, *rest = done.stdout.splitlines()
    return ended - float(stopping.split()[1]), rest


def test_a_stuck_lookup_does_not_keep_the_process_from_stopping():
    seconds, _ = _run_process("threading.Event().wait()")

    assert seconds < WAIT


def test_a_running_lookup_may_finish_while_the_process_stops():
    _, printed = _run_process("time.sleep(0.3); print('finished', flush=True)")

    assert printed == ["finished"]

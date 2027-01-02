"""Account lookups from async code, on their own threads with their own connections.

Lookups of accounts, memberships and revoked tokens are synchronous on every
storage backend, so async code has to run them off the event loop. The SQLite
stores keep their connection in a context variable, and ``asyncio.to_thread``
copies the caller's context, so a lookup started that way uses the caller's
connection. The threads here never take over a caller's context: each opens
its own connection on first use and keeps it.

A lookup therefore can't read the caller's context variables. Pass it what it
needs as arguments. A context variable it sets stays set for later lookups on
the same thread, so only connections belong there.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

# Enough that a few slow lookups don't hold up the others, and well below the 20
# connections of the shared PostgreSQL pool, which everything else uses too.
MAX_ACCOUNT_LOOKUPS = 8

# A lookup takes milliseconds, but one that waits for a database can take 30 seconds.
_STOP_WAIT_SECONDS = 2.0


class _LookupThreads:
    """A fixed number of threads that can't keep the process from stopping.

    ``ThreadPoolExecutor`` is no substitute: when the process exits, it waits
    for its running calls without a limit.
    """

    def __init__(self, count: int) -> None:
        self._waiting: queue.SimpleQueue[tuple[Future[Any], Callable[[], Any]] | None] = (
            queue.SimpleQueue()
        )
        self._lock = threading.Lock()
        self._stopped = False
        self._threads = [
            # Python 3.14 can start threads with the context of whoever starts them
            threading.Thread(
                target=contextvars.Context().run,
                args=(self._work,),
                name=f"account-lookup-{number}",
                daemon=True,
            )
            for number in range(count)
        ]
        for thread in self._threads:
            thread.start()

    def submit(self, lookup: Callable[[], Any]) -> Future[Any]:
        future: Future[Any] = Future()
        with self._lock:
            if self._stopped:
                raise RuntimeError("Account lookups have stopped with the process")
            self._waiting.put((future, lookup))
        return future

    def stop(self, wait_seconds: float) -> None:
        """Drop the waiting lookups and give the running ones a moment to finish."""
        with self._lock:
            self._stopped = True
        while True:
            try:
                item = self._waiting.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                item[0].cancel()
        for _ in self._threads:
            self._waiting.put(None)
        deadline = time.monotonic() + wait_seconds
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    def _work(self) -> None:
        while (item := self._waiting.get()) is not None:
            self._answer(*item)
            del item  # an idle thread must not keep the last caller's data

    @staticmethod
    def _answer(future: Future[Any], lookup: Callable[[], Any]) -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = lookup()
        except BaseException as exc:  # noqa: BLE001 - the caller gets it, as from a direct call
            future.set_exception(exc)
        else:
            future.set_result(result)


_threads: _LookupThreads | None = None
_threads_lock = threading.Lock()


def _lookup_threads() -> _LookupThreads:
    global _threads
    with _threads_lock:
        if _threads is None:
            _threads = _LookupThreads(MAX_ACCOUNT_LOOKUPS)
            atexit.register(_threads.stop, _STOP_WAIT_SECONDS)
        return _threads


async def run_account_lookup(lookup: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run a synchronous account lookup off the event loop and return its answer.

    At most :data:`MAX_ACCOUNT_LOOKUPS` run at once and the others wait their
    turn. If the caller is cancelled, a lookup that is still waiting never runs.
    """
    return await asyncio.wrap_future(_lookup_threads().submit(partial(lookup, *args, **kwargs)))


__all__ = ["MAX_ACCOUNT_LOOKUPS", "run_account_lookup"]

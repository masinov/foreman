"""A store on a thread of its own, for code that runs on an event loop.

The dashboard answers every request on one event loop, so nothing there may
touch the database itself: a slow statement, or a pool with no connection free,
would stop them all. A live-update stream (``api/streaming.py``) and a turn of
the manager chat (``manager/agent.py``) keep a store for longer than one call,
and use it through a ``StoreThread``. (One read before an answer needs none of
this: a route that is a plain ``def`` runs on a worker thread as it is.)
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Concatenate, ParamSpec, TypeVar

from . import ForemanStore

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: The thread of every ``StoreThread`` that is not closed yet. An executor that
#: nothing refers to lets its thread end, and the garbage collector can find an
#: abandoned generator and its executor together, before the generator's
#: ``finally`` asks for the closing: held here, the thread is there to do it.
_OPEN_THREADS: set[ThreadPoolExecutor] = set()


class StoreThread:
    """One store, opened by its first call, used and closed on one thread of its own.

    The thread belongs to its owner alone: a call never queues behind the waits
    of others, and calls run one after another in the order they were made. So
    ``close`` can be called at any moment, also when the owner's task was
    cancelled while a call runs: it returns at once, and the thread finishes
    that call, does what it was given to do last, closes the store and ends.
    That holds for an owner that is garbage-collected too (``_OPEN_THREADS``).
    """

    def __init__(self, open_store: Callable[[], ForemanStore], *, name: str) -> None:
        self._open_store = open_store
        self._store: ForemanStore | None = None
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        _OPEN_THREADS.add(self._thread)

    async def call(
        self, function: Callable[Concatenate[ForemanStore, _P], _T], *args: _P.args, **kwargs: _P.kwargs
    ) -> _T:
        """``function(store, ...)``, run on the thread."""

        def run() -> _T:
            if self._store is None:
                self._store = self._open_store()
            return function(self._store, *args, **kwargs)

        return await asyncio.get_running_loop().run_in_executor(self._thread, run)

    def close(self, last: Callable[[ForemanStore], Any] | None = None) -> Future[None]:
        """End the thread, after ``last(store)`` when a store was opened; never waits.

        Called once. Nobody has to wait for the future it returns; it holds the
        error of ``last``. Who does wait shields it (``asyncio.shield``): a
        future that is cancelled before it began would not run.
        """

        def run() -> None:
            if self._store is None:
                return
            try:
                if last is not None:
                    last(self._store)
            finally:
                self._store.close()

        thread = self._thread
        closing = thread.submit(run)
        thread.shutdown(wait=False)
        closing.add_done_callback(lambda _: _OPEN_THREADS.discard(thread))
        return closing

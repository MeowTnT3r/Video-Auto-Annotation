"""Process-local cancellation signals for active conversation runs."""

import atexit
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread, current_thread
from typing import TypeVar, cast


class AgentGenerationCancelled(RuntimeError):
    """The user stopped the active conversation graph run."""


_active_cancellation: ContextVar[Event | None] = ContextVar(
    "active_agent_cancellation", default=None
)
_CANCELLATION_POLL_SECONDS = 0.02
OperationResult = TypeVar("OperationResult")
StreamItem = TypeVar("StreamItem")
MAX_PROVIDER_WORKERS = 4


class _ProviderWorkerPool:
    """Fixed-capacity owner for blocking Provider calls abandoned by cancellation."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=MAX_PROVIDER_WORKERS,
            thread_name_prefix="agent-provider",
        )

    def submit(self, operation: Callable[[], object]) -> Future[object]:
        return self._executor.submit(operation)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


class _ManagedCancellation(Event):
    def __init__(self, pool: _ProviderWorkerPool) -> None:
        super().__init__()
        self.pool = pool


_fallback_pool = _ProviderWorkerPool()
atexit.register(_fallback_pool.close)


@contextmanager
def cancellation_scope(cancellation: Event | None) -> Iterator[None]:
    """Expose one run's cancellation signal to its graph-node boundaries."""
    token = _active_cancellation.set(cancellation)
    try:
        yield
    finally:
        _active_cancellation.reset(token)


def cancellation_requested() -> bool:
    cancellation = _active_cancellation.get()
    return cancellation is not None and cancellation.is_set()


def raise_if_cancelled() -> None:
    if cancellation_requested():
        raise AgentGenerationCancelled()


def _submit_provider_work(
    cancellation: Event,
    operation: Callable[[], object],
) -> Future[object]:
    pool = cancellation.pool if isinstance(cancellation, _ManagedCancellation) else _fallback_pool
    return pool.submit(operation)


def run_cancellable(operation: Callable[[], OperationResult]) -> OperationResult:
    """Run a blocking operation while allowing its graph node to stop promptly.

    Cancellation abandons the operation's outcome and exits the graph node; an
    already-dispatched atomic Provider or business call is not rolled back.
    """
    cancellation = _active_cancellation.get()
    if cancellation is None:
        return operation()
    if cancellation.is_set():
        raise AgentGenerationCancelled()

    outcomes: Queue[tuple[str, object]] = Queue()

    def run() -> None:
        try:
            outcomes.put(("result", operation()))
        except Exception as error:
            outcomes.put(("error", error))

    future = _submit_provider_work(cancellation, run)
    while True:
        if cancellation.is_set():
            future.cancel()
            raise AgentGenerationCancelled()
        try:
            kind, value = outcomes.get(timeout=_CANCELLATION_POLL_SECONDS)
        except Empty:
            continue
        if kind == "error":
            raise cast(Exception, value)
        return cast(OperationResult, value)


def iterate_cancellable(
    operation: Callable[[], Iterable[StreamItem]],
) -> Iterator[StreamItem]:
    """Proxy a blocking stream so cancellation does not wait for its next item."""
    cancellation = _active_cancellation.get()
    if cancellation is None:
        yield from operation()
        return
    if cancellation.is_set():
        raise AgentGenerationCancelled()

    outcomes: Queue[tuple[str, object]] = Queue(maxsize=1)

    def emit(kind: str, value: object) -> bool:
        while not cancellation.is_set():
            try:
                outcomes.put((kind, value), timeout=_CANCELLATION_POLL_SECONDS)
                return True
            except Full:
                continue
        return False

    def run() -> None:
        try:
            for item in operation():
                if not emit("item", item):
                    return
        except Exception as error:
            emit("error", error)
        finally:
            emit("done", None)

    future = _submit_provider_work(cancellation, run)
    while True:
        if cancellation.is_set():
            future.cancel()
            raise AgentGenerationCancelled()
        try:
            kind, value = outcomes.get(timeout=_CANCELLATION_POLL_SECONDS)
        except Empty:
            continue
        if kind == "item":
            yield cast(StreamItem, value)
        elif kind == "error":
            raise cast(Exception, value)
        else:
            return


class AgentRunRegistry:
    """Track active runs by thread id and signal cooperative cancellation."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._runs: dict[str, set[Event]] = {}
        self._workers: set[Thread] = set()
        self._closing = False
        self._pool = _ProviderWorkerPool()

    @contextmanager
    def track(self, thread_id: str) -> Iterator[Event]:
        cancellation = _ManagedCancellation(self._pool)
        with self._lock:
            if self._closing:
                cancellation.set()
            else:
                self._runs.setdefault(thread_id, set()).add(cancellation)
        try:
            yield cancellation
        finally:
            with self._lock:
                runs = self._runs.get(thread_id)
                if runs is not None:
                    runs.discard(cancellation)
                    if not runs:
                        self._runs.pop(thread_id, None)

    def cancel(self, thread_id: str) -> bool:
        """Signal every active run for ``thread_id`` and report whether one existed."""
        with self._lock:
            runs = tuple(self._runs.get(thread_id, ()))
        for cancellation in runs:
            cancellation.set()
        return bool(runs)

    def start_worker(self, operation: Callable[[], None], name: str) -> Thread:
        """Start a run producer owned and joined by this registry."""
        worker: Thread

        def run() -> None:
            try:
                operation()
            finally:
                with self._lock:
                    self._workers.discard(worker)

        worker = Thread(target=run, name=name, daemon=True)
        with self._lock:
            if self._closing:
                raise RuntimeError("Agent run registry is closing")
            self._workers.add(worker)
            worker.start()
        return worker

    def close(self) -> None:
        """Cancel active runs and release queued Provider work during app shutdown."""
        with self._lock:
            self._closing = True
            runs = tuple(
                cancellation for thread_runs in self._runs.values() for cancellation in thread_runs
            )
            workers = tuple(self._workers)
        for cancellation in runs:
            cancellation.set()
        for worker in workers:
            if worker is not current_thread():
                worker.join()
        self._pool.close()

"""One small in-process cache for the hub's memoised lookups.

Replaces the ad-hoc module-level dicts that used to sit next to each slow
lookup. Those shared three bugs: no bound (or a crude one), no expiry, and —
worst — they stored whatever came back, including the empty answer a store
outage produces, so a 6-second timeout became "0" until the next restart.

:class:`TTLCache` gives every site the same guarantees:

* **thread-safe** — the hub runs sync handlers in a threadpool;
* **bounded** — ``maxsize`` entries, least-recently-used evicted first;
* **expiring** — per-cache ``ttl``, overridable per entry;
* **single-flight** — concurrent misses on one key run the computation once
  and all get that result;
* **conditional** — ``cache_if`` decides whether a computed value may be
  stored, so a failed/unavailable result is returned to its callers but never
  remembered.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import Any

_MISSING: Any = object()


class _Flight:
    """An in-progress computation other callers of the same key wait on."""

    __slots__ = ("done", "value", "error")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class TTLCache:
    """Thread-safe LRU cache with per-entry expiry and per-key single-flight.

    ``clock`` defaults to :func:`time.monotonic`; pass :func:`time.time` when
    entries are persisted and must survive a restart.
    """

    def __init__(
        self,
        *,
        ttl: float,
        maxsize: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self.ttl = float(ttl)
        self.maxsize = int(maxsize)
        self._clock = clock
        self._lock = threading.Lock()
        # key -> (expires_at, value); most recently used last.
        self._data: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._flights: dict[Hashable, _Flight] = {}

    # ── plain mapping operations ─────────────────────────────────────────

    def get(self, key: Hashable, default: Any = None) -> Any:
        """The live value for ``key``, else ``default``. An expired entry is
        dropped on the way out."""
        with self._lock:
            value = self._get_locked(key)
        return default if value is _MISSING else value

    def set(self, key: Hashable, value: Any, *, ttl: float | None = None) -> None:
        """Store ``value`` for ``ttl`` seconds (default: the cache's). A
        non-positive ttl stores nothing."""
        ttl = self.ttl if ttl is None else float(ttl)
        if ttl <= 0:
            return
        with self._lock:
            self._data[key] = (self._clock() + ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def pop(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            hit = self._data.pop(key, None)
        return default if hit is None else hit[1]

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __contains__(self, key: Hashable) -> bool:
        return self.get(key, _MISSING) is not _MISSING

    def _get_locked(self, key: Hashable) -> Any:
        hit = self._data.get(key)
        if hit is None:
            return _MISSING
        if hit[0] <= self._clock():
            del self._data[key]
            return _MISSING
        self._data.move_to_end(key)
        return hit[1]

    # ── compute-through ──────────────────────────────────────────────────

    def get_or_compute(
        self,
        key: Hashable,
        fn: Callable[[], Any],
        *,
        cache_if: Callable[[Any], bool] | None = None,
        ttl: float | Callable[[Any], float] | None = None,
        force: bool = False,
    ) -> Any:
        """Return the cached value for ``key``, computing it with ``fn`` on a
        miss.

        * ``cache_if(value)`` — store the value only when this returns true
          (default: always). A rejected value is still returned, to this
          caller and to everyone who was waiting on it; whatever was cached
          before stays.
        * ``ttl`` — seconds for this entry, or a callable deriving it from the
          value (e.g. a short ttl for a degraded result).
        * ``force`` — skip the cache read and recompute.

        Single-flight: while one thread computes a key, other callers for it
        block and receive that same result (or exception) instead of starting
        their own — even with ``force``, since the in-flight result is as
        fresh as theirs would be. Exceptions are never cached.
        """
        with self._lock:
            if not force:
                value = self._get_locked(key)
                if value is not _MISSING:
                    return value
            flight = self._flights.get(key)
            leader = flight is None
            if leader:
                flight = self._flights[key] = _Flight()
        assert flight is not None

        if not leader:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.value

        try:
            value = fn()
            if cache_if is None or cache_if(value):
                self.set(key, value, ttl=ttl(value) if callable(ttl) else ttl)
            flight.value = value
            return value
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                self._flights.pop(key, None)
            flight.done.set()

"""Thread-safe single-flight LRU cache with optional byte budgets, negative TTL,
and bounded concurrent loads."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Generic, Optional, Tuple, Type, TypeVar

K = TypeVar("K")
V = TypeVar("V")
E = TypeVar("E", bound=Exception)

DEFAULT_MAX_FAILED_ENTRIES = 256
_UNSET = object()


@dataclass
class _InFlightSlot(Generic[V]):
    event: threading.Event = field(default_factory=threading.Event)
    value: object = _UNSET
    error: Optional[Exception] = None
    unexpected: Optional[BaseException] = None


class SingleFlightLruCache(Generic[K, V, E]):
    """Bounded LRU cache deduplicating concurrent loads per key.

    Tracks positive entries, bounded negative failure entries, and active
    in-flight slots under one cache lock so coordination metadata never grows
    past the active working set.
    """

    def __init__(
        self,
        *,
        max_entries: int,
        error_cls: Type[E],
        max_bytes: Optional[int] = None,
        max_entry_bytes: Optional[int] = None,
        max_concurrent_loads: Optional[int] = None,
        failure_ttl: float = 0.0,
        max_failed: int = DEFAULT_MAX_FAILED_ENTRIES,
        weigh: Optional[Callable[[V], int]] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._max_entries = max(1, max_entries)
        self._error_cls = error_cls
        self._max_bytes = max(1, max_bytes) if max_bytes is not None else None
        self._max_entry_bytes = (
            max(1, max_entry_bytes) if max_entry_bytes is not None else None
        )
        self._load_slots = (
            threading.Semaphore(max(1, max_concurrent_loads))
            if max_concurrent_loads is not None
            else None
        )
        self._failure_ttl = max(0.0, failure_ttl)
        self._max_failed = max(1, max_failed)
        self._weigh = weigh or (lambda _value: 0)
        self._clock = clock

        self._lock = threading.Lock()
        self._entries: "OrderedDict[K, Tuple[V, int]]" = OrderedDict()
        self._total_bytes = 0
        self._failed: "OrderedDict[K, Tuple[float, str]]" = OrderedDict()
        self._inflight: dict[K, _InFlightSlot[V]] = {}

    @property
    def cached_count(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def cached_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    @property
    def inflight_count(self) -> int:
        with self._lock:
            return len(self._inflight)

    @property
    def failed_count(self) -> int:
        with self._lock:
            return len(self._failed)

    def _prune_expired_failures_locked(self, now: float) -> None:
        if self._failure_ttl <= 0.0:
            self._failed.clear()
            return
        expired = [
            key
            for key, (ts, _msg) in self._failed.items()
            if now - ts >= self._failure_ttl
        ]
        for key in expired:
            self._failed.pop(key, None)

    def _store_locked(self, key: K, value: V, weight: int) -> None:
        if self._max_bytes is not None and weight > self._max_bytes:
            return
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._total_bytes -= previous[1]
        self._entries[key] = (value, weight)
        self._entries.move_to_end(key)
        self._total_bytes += weight
        while len(self._entries) > self._max_entries or (
            self._max_bytes is not None and self._total_bytes > self._max_bytes
        ):
            _, (_, evicted_weight) = self._entries.popitem(last=False)
            self._total_bytes -= evicted_weight

    def _record_failure_locked(self, key: K, reason: str) -> None:
        if self._failure_ttl <= 0.0:
            return
        now = self._clock()
        self._prune_expired_failures_locked(now)
        self._failed[key] = (now, reason)
        self._failed.move_to_end(key)
        while len(self._failed) > self._max_failed:
            self._failed.popitem(last=False)

    def get_or_load(
        self,
        key: K,
        loader: Callable[[], V],
        *,
        format_error: Optional[Callable[[K, E], str]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> V:
        """Return a cached value for `key` or invoke `loader()` once across
        concurrent callers."""
        is_owner = False
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
                return hit[0]
            now = self._clock()
            self._prune_expired_failures_locked(now)
            failed = self._failed.get(key)
            if failed is not None:
                self._failed.move_to_end(key)
                raise self._error_cls(failed[1])
            slot = self._inflight.get(key)
            if slot is None:
                slot = _InFlightSlot()
                self._inflight[key] = slot
                is_owner = True

        if not is_owner:
            slot.event.wait()
            if slot.unexpected is not None:
                raise slot.unexpected
            if slot.error is not None:
                raise slot.error
            return slot.value  # type: ignore[return-value]

        return self._execute_load(
            key, slot, loader, format_error=format_error, on_error=on_error
        )

    def _execute_load(
        self,
        key: K,
        slot: _InFlightSlot[V],
        loader: Callable[[], V],
        *,
        format_error: Optional[Callable[[K, E], str]],
        on_error: Optional[Callable[[str], None]],
    ) -> V:
        settled = False
        try:
            if self._load_slots is not None:
                with self._load_slots:
                    value, weight = self._load_and_check(loader)
            else:
                value, weight = self._load_and_check(loader)
        except self._error_cls as exc:
            reason = format_error(key, exc) if format_error is not None else str(exc)
            wrapped = self._error_cls(reason)
            if on_error is not None:
                on_error(reason)
            with self._lock:
                self._record_failure_locked(key, reason)
                slot.error = wrapped
                self._inflight.pop(key, None)
                settled = True
                slot.event.set()
            raise wrapped from exc
        except BaseException as exc:
            with self._lock:
                slot.unexpected = exc
                self._inflight.pop(key, None)
                settled = True
                slot.event.set()
            raise
        else:
            with self._lock:
                self._failed.pop(key, None)
                self._store_locked(key, value, weight)
                slot.value = value
                self._inflight.pop(key, None)
                settled = True
                slot.event.set()
            return value
        finally:
            if not settled:
                with self._lock:
                    if self._inflight.get(key) is slot:
                        self._inflight.pop(key, None)
                    slot.event.set()

    def _load_and_check(self, loader: Callable[[], V]) -> Tuple[V, int]:
        value = loader()
        weight = max(0, self._weigh(value))
        if self._max_entry_bytes is not None and weight > self._max_entry_bytes:
            raise self._error_cls(
                f"cached object size {weight} exceeds admission limit "
                f"{self._max_entry_bytes}"
            )
        return value, weight

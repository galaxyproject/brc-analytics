"""Unit tests for SingleFlightLruCache."""

from __future__ import annotations

import threading
import time
from typing import List

import pytest

from app.services.single_flight_cache import SingleFlightLruCache


class _CacheError(RuntimeError):
    pass


def test_single_flight_deduplication_and_no_leaked_inflight_slots() -> None:
    cache: SingleFlightLruCache[str, str, _CacheError] = SingleFlightLruCache(
        max_entries=8, error_cls=_CacheError
    )
    gate = threading.Barrier(4)
    started = threading.Event()
    release = threading.Event()
    loads = 0
    results: List[str] = []

    def loader() -> str:
        nonlocal loads
        loads += 1
        started.set()
        assert release.wait(timeout=5)
        return "value-1"

    def worker() -> None:
        gate.wait()
        results.append(cache.get_or_load("k1", loader))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    assert started.wait(timeout=5)
    assert cache.inflight_count == 1
    release.set()
    for t in threads:
        t.join(timeout=5)

    assert results == ["value-1"] * 4
    assert loads == 1
    assert cache.inflight_count == 0
    assert cache.cached_count == 1


def test_evicts_by_byte_budget_and_enforces_admission_limit() -> None:
    cache: SingleFlightLruCache[str, bytes, _CacheError] = SingleFlightLruCache(
        max_entries=100,
        max_bytes=100,
        max_entry_bytes=60,
        error_cls=_CacheError,
        weigh=len,
    )
    loads: List[str] = []

    def make_loader(name: str, size: int):
        def load() -> bytes:
            loads.append(name)
            return b"x" * size

        return load

    cache.get_or_load("a", make_loader("a", 45))
    cache.get_or_load("b", make_loader("b", 45))
    assert cache.cached_count == 2
    assert cache.cached_bytes == 90

    # Adding 45 more bytes exceeds max_bytes=100, evicting "a".
    cache.get_or_load("c", make_loader("c", 45))
    assert cache.cached_count == 2
    assert cache.cached_bytes == 90
    assert loads == ["a", "b", "c"]

    # Touching "b" hits cache; "a" was evicted and reloads.
    cache.get_or_load("b", make_loader("b", 45))
    assert loads == ["a", "b", "c"]
    cache.get_or_load("a", make_loader("a", 45))
    assert loads == ["a", "b", "c", "a"]

    # Entry exceeding max_entry_bytes is rejected and never retained.
    with pytest.raises(_CacheError, match="admission limit"):
        cache.get_or_load("huge", make_loader("huge", 61))
    assert cache.inflight_count == 0


def test_failure_ttl_bounded_and_pruned_and_unexpected_errors_unblock_waiters() -> None:
    now = [10.0]
    cache: SingleFlightLruCache[str, str, _CacheError] = SingleFlightLruCache(
        max_entries=8,
        error_cls=_CacheError,
        failure_ttl=30.0,
        max_failed=2,
        clock=lambda: now[0],
    )

    for key in ("f1", "f2", "f3"):
        with pytest.raises(_CacheError, match=f"bad {key}"):
            cache.get_or_load(
                key,
                lambda k=key: (_ for _ in ()).throw(_CacheError(f"bad {k}")),
                format_error=lambda _k, exc: str(exc),
            )
    assert cache.failed_count == 2
    assert cache.inflight_count == 0

    # Advance past TTL: failure records prune on next access.
    now[0] += 31.0
    assert cache.get_or_load("f1", lambda: "ok") == "ok"
    assert cache.failed_count == 0

    # Unexpected non-error_cls exception must propagate and clear inflight slot.
    with pytest.raises(ValueError, match="boom"):
        cache.get_or_load("u1", lambda: (_ for _ in ()).throw(ValueError("boom")))
    assert cache.inflight_count == 0


def test_limits_concurrent_loads() -> None:
    cache: SingleFlightLruCache[str, str, _CacheError] = SingleFlightLruCache(
        max_entries=10,
        max_concurrent_loads=2,
        error_cls=_CacheError,
    )
    active = 0
    peak = 0
    lock = threading.Lock()

    def loader(key: str) -> str:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return key

    threads = [
        threading.Thread(
            target=lambda k=f"k{i}": cache.get_or_load(k, lambda key=k: loader(key))
        )
        for i in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert peak <= 2
    assert cache.inflight_count == 0

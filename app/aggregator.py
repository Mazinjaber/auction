"""Search every provider in parallel. One failing source never breaks the others."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from app.models import Lot, SearchResult, SourceStatus
from app.normalize import to_datetime
from app.providers.base import Provider, ProviderError
from app.vin import is_masked, vin_matches

log = logging.getLogger(__name__)


async def _run_one(
    provider: Provider,
    call: Callable[[Provider], Awaitable[list[Lot]]],
    keep: Callable[[Lot], bool],
    timeout_s: float,
) -> tuple[list[Lot], SourceStatus]:
    started = time.perf_counter()
    try:
        lots = await asyncio.wait_for(call(provider), timeout=timeout_s)
    except TimeoutError:
        error = f"timed out after {timeout_s:g}s"
    except ProviderError as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - a broken source must not break the search
        log.exception("provider %s crashed", provider.name)
        error = f"{type(exc).__name__}: {exc}"[:300]
    else:
        matched = [lot for lot in lots if keep(lot)]
        elapsed = round(time.perf_counter() - started, 3)
        return matched, SourceStatus(provider.name, True, len(matched), elapsed)
    elapsed = round(time.perf_counter() - started, 3)
    log.warning("provider %s failed: %s", provider.name, error)
    return [], SourceStatus(provider.name, False, 0, elapsed, error)


def _sort_key(lot: Lot) -> tuple[int, datetime | None]:
    """Soonest sale first; lots with no or unparseable date go last."""
    dt = to_datetime(lot.sale_date)
    return (0, dt) if dt else (1, None)


async def _gather(
    providers: list[Provider],
    call: Callable[[Provider], Awaitable[list[Lot]]],
    keep: Callable[[Lot], bool],
    timeout_s: float,
    label: str,
) -> SearchResult:
    results = await asyncio.gather(*(_run_one(p, call, keep, timeout_s) for p in providers))
    seen: set[str] = set()
    lots: list[Lot] = []
    statuses: list[SourceStatus] = []
    for provider_lots, status in results:
        statuses.append(status)
        for lot in provider_lots:
            if lot.key not in seen:
                seen.add(lot.key)
                lots.append(lot)
    lots.sort(key=_sort_key)
    return SearchResult(vin=label, lots=lots, sources=statuses)


async def search_all(providers: list[Provider], vin: str, timeout_s: float) -> SearchResult:
    """Search every provider for one VIN; keep exact or masked matches only."""

    def keep(lot: Lot) -> bool:
        if not vin_matches(vin, lot.vin):
            return False
        lot.vin_match = "partial" if is_masked(lot.vin or "") else "exact"
        return True

    return await _gather(providers, lambda p: p.search(vin), keep, timeout_s, vin)


async def search_keywords_all(
    providers: list[Provider], query: str, timeout_s: float
) -> SearchResult:
    """Free-text search on every provider (used by saved searches); caller filters."""
    return await _gather(providers, lambda p: p.search_keywords(query), bool, timeout_s, query)

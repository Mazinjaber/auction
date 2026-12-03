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
        limit = min(timeout_s, provider.max_seconds) if provider.max_seconds else timeout_s
        lots = await asyncio.wait_for(call(provider), timeout=limit)
    except TimeoutError:
        error = f"timed out after {limit:g}s"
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
    seen: dict[str, Lot] = {}
    lots: list[Lot] = []
    statuses: list[SourceStatus] = []
    for provider_lots, status in results:
        statuses.append(status)
        for lot in provider_lots:
            if lot.key in seen:  # same lot from two sources (Copart + bid.cars): fill the gaps
                seen[lot.key].fill_missing(lot)
            else:
                seen[lot.key] = lot
                lots.append(lot)
    lots.sort(key=_sort_key)
    return SearchResult(vin=label, lots=lots, sources=statuses)


VerifyFn = Callable[[Lot], Awaitable[str | None]]


async def verify_partials(
    lots: list[Lot], vin: str, verify: VerifyFn, max_checks: int = 12, concurrency: int = 4
) -> list[Lot]:
    """Resolve masked ("partial") matches to full VINs.

    A masked VIN only proves the first 11 characters (model/year/plant), so most partial
    matches are other cars. For each one we look up the full VIN: same VIN -> exact match;
    different VIN -> dropped; unknown -> kept as a clearly labeled possible match.
    """
    sem = asyncio.Semaphore(concurrency)
    partial = [lot for lot in lots if lot.vin_match == "partial"][:max_checks]

    async def check(lot: Lot) -> tuple[Lot, str | None]:
        async with sem:
            try:
                return lot, await asyncio.wait_for(verify(lot), timeout=40)
            except Exception as exc:  # noqa: BLE001 - verification is best effort
                log.info("could not verify %s: %s", lot.key, type(exc).__name__)
                return lot, None

    drop: set[str] = set()
    for lot, full in await asyncio.gather(*(check(lot) for lot in partial)):
        if full is None:
            continue
        if full == vin:
            lot.vin, lot.vin_match = full, "exact"
        else:
            drop.add(lot.key)
    if drop:
        log.info("dropped %d partial matches that are different cars", len(drop))
    return [lot for lot in lots if lot.key not in drop]


def filter_region(result: SearchResult, states: frozenset[str]) -> SearchResult:
    """Keep only results in `states`. Auction lots with a known state elsewhere are removed;
    lots whose location can't be read are kept (we can't prove they're outside). Web mentions
    are kept only when their page mentions one of the states."""
    from app.costs import mentions_state, state_from_location

    if not states:
        return result
    kept, dropped = [], {}
    for lot in result.lots:
        if lot.vin_match == "web":
            text = " ".join(str(x) for x in (lot.model, lot.location, (lot.raw or {}).get(
                "page_title"), (lot.raw or {}).get("snippet")) if x)  # fmt: skip
            ok = mentions_state(text, states)
        else:
            state = state_from_location(lot.location)
            ok = state is None or state in states
        if ok:
            kept.append(lot)
        else:  # bid.cars lots are labeled copart/iaai but were counted under "bidcars"
            raw = lot.raw or {}
            src = ("bidcars" if raw.get("via") == "bid.cars"
                   else "web" if lot.vin_match == "web" else lot.source)  # fmt: skip
            dropped[src] = dropped.get(src, 0) + 1
    for status in result.sources:
        status.count = max(0, status.count - dropped.get(status.source, 0))
    result.lots = kept
    return result


async def search_all(
    providers: list[Provider],
    vin: str,
    timeout_s: float,
    verify: VerifyFn | None = None,
    states: frozenset[str] = frozenset(),
) -> SearchResult:
    """Search every provider for one VIN; keep exact or masked matches only.

    Partial (masked) matches are verified with `verify`, or with the first provider that
    offers `full_vin_for` (bid.cars) when no function is given.
    """

    def keep(lot: Lot) -> bool:
        if not vin_matches(vin, lot.vin):
            return False
        if lot.vin_match is None:  # sources may pre-label (e.g. "web" mentions)
            lot.vin_match = "partial" if is_masked(lot.vin or "") else "exact"
        return True

    result = await _gather(providers, lambda p: p.search(vin), keep, timeout_s, vin)
    if verify is None:
        verify = next((p.full_vin_for for p in providers if hasattr(p, "full_vin_for")), None)
    if verify is not None and any(lot.vin_match == "partial" for lot in result.lots):
        kept = await verify_partials(result.lots, vin, verify)
        kept_keys = {lot.key for lot in kept}
        dropped: dict[str, int] = {}
        for lot in result.lots:
            if lot.key not in kept_keys:
                dropped[lot.source] = dropped.get(lot.source, 0) + 1
        for status in result.sources:  # keep per-source counts honest after drops
            status.count = max(0, status.count - dropped.get(status.source, 0))
        result.lots = kept
        result.lots.sort(key=lambda lot: (lot.vin_match != "exact", _sort_key(lot)))
    return filter_region(result, states)


async def search_keywords_all(
    providers: list[Provider], query: str, timeout_s: float, states: frozenset[str] = frozenset()
) -> SearchResult:
    """Free-text search on every provider that supports it (saved searches); caller filters."""
    able = [p for p in providers if p.supports_keywords]
    result = await _gather(able, lambda p: p.search_keywords(query), bool, timeout_s, query)
    return filter_region(result, states)

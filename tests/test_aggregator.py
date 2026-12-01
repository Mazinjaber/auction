import asyncio

from app.aggregator import search_all
from app.models import Lot
from app.providers.base import Provider, ProviderError

VIN = "1HGCM82633A004352"


class FakeProvider(Provider):
    def __init__(self, name, lots=None, exc=None, delay=0.0):
        self.name, self._lots, self._exc, self._delay = name, lots or [], exc, delay

    async def search(self, vin):
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._exc:
            raise self._exc
        return self._lots


def lot(source, lot_id, vin=VIN, sale_date=None):
    return Lot(source=source, lot_id=lot_id, vin=vin, sale_date=sale_date)


async def test_merges_sorts_and_dedupes():
    a = FakeProvider(
        "copart",
        [
            lot("copart", "1", sale_date="2026-12-20T10:00:00+00:00"),
            lot("copart", "1", sale_date="2026-12-20T10:00:00+00:00"),  # duplicate key
            lot("copart", "2"),  # no date -> last
        ],
    )
    b = FakeProvider("iaai", [lot("iaai", "9", vin="1HGCM82633A******", sale_date="2026-12-05")])
    res = await search_all([a, b], VIN, timeout_s=5)
    assert [x.key for x in res.lots] == ["iaai:9", "copart:1", "copart:2"]
    assert [x.vin_match for x in res.lots] == ["partial", "exact", "exact"]
    assert {s.source: (s.ok, s.count) for s in res.sources} == {
        "copart": (True, 3),
        "iaai": (True, 1),
    }


async def test_filters_wrong_vins():
    p = FakeProvider(
        "copart",
        [
            lot("copart", "1"),
            lot("copart", "2", vin="2T1BURHE0JC000000"),
            lot("copart", "3", vin=None),
            lot("copart", "4", vin="1HGCM8263*A******"),
        ],
    )
    res = await search_all([p], VIN, timeout_s=5)
    assert [x.lot_id for x in res.lots] == ["1"]
    assert res.sources[0].count == 1


async def test_one_source_raising_does_not_break_others():
    good = FakeProvider("copart", [lot("copart", "1")])
    bad = FakeProvider("iaai", exc=ProviderError("iaai: Apify HTTP 500"))
    crash = FakeProvider("other", exc=RuntimeError("kaboom"))
    res = await search_all([good, bad, crash], VIN, timeout_s=5)
    assert [x.key for x in res.lots] == ["copart:1"]
    st = {s.source: s for s in res.sources}
    assert st["copart"].ok
    assert not st["iaai"].ok and "500" in st["iaai"].error
    assert not st["other"].ok and "kaboom" in st["other"].error


async def test_one_source_timing_out():
    fast = FakeProvider("copart", [lot("copart", "1")])
    slow = FakeProvider("iaai", [lot("iaai", "2")], delay=1.0)
    res = await search_all([fast, slow], VIN, timeout_s=0.1)
    assert [x.key for x in res.lots] == ["copart:1"]
    st = {s.source: s for s in res.sources}
    assert not st["iaai"].ok and "timed out" in st["iaai"].error


async def test_no_providers():
    res = await search_all([], VIN, timeout_s=1)
    assert res.lots == [] and res.sources == []

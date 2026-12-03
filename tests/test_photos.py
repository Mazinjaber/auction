"""Photos: pick the real ones, fix broken links, merge duplicates, remember old ones."""

import json
from pathlib import Path

from app.aggregator import search_all
from app.history import record_history
from app.indexer import parse_publicsurplus, publicsurplus_photos
from app.models import Lot
from app.normalize import clean_image_url, normalize_record
from app.providers.base import Provider

FIX = Path(__file__).parent / "fixtures"
VIN = "1HGCM82633A004352"


def test_clean_image_url():
    assert clean_image_url("//cs.copart.com/a.jpg") == "https://cs.copart.com/a.jpg"
    assert clean_image_url("cs.copart.com/v1/a.JPG") == "https://cs.copart.com/v1/a.JPG"
    assert clean_image_url("http://x.com/a.jpg") == "https://x.com/a.jpg"
    assert clean_image_url(" https://x.com/a.jpg ") == "https://x.com/a.jpg"
    for bad in ("javascript:alert(1)", "/relative.jpg", "data:image/png;base64,xx", "", None, 5):
        assert clean_image_url(bad) is None


def test_copart_uses_gallery_not_tiny_thumbnail():
    raw = json.loads((FIX / "copart_item.json").read_text())
    lot = normalize_record("copart", raw[0] if isinstance(raw, list) else raw)
    assert len(lot.photos) == 10 and lot.image_url == lot.photos[0]
    assert "/PIX241/ed3cb545" in lot.image_url  # lotImages[0], not the 2.5 KB thumbnail_image
    assert not any("/HPX45/" in p for p in lot.photos)  # HD (~650 KB) is too heavy


def test_iaai_photo_is_bigger_and_all_numbers_listed():
    raw = json.loads((FIX / "iaai_item.json").read_text())
    lot = normalize_record("iaai", raw[0] if isinstance(raw, list) else raw)
    assert "width=640" in lot.image_url and "height=480" in lot.image_url
    assert len(lot.photos) == 11 and "~I1~" in lot.photos[0] and "~I11~" in lot.photos[-1]


def test_single_photo_fields_and_dict_photos():
    lot = normalize_record("x", {"id": "1", "thumbnailUrl": "//img.example.com/t.jpg"})
    assert lot.photos == ["https://img.example.com/t.jpg"]
    lot = normalize_record(
        "x", {"id": "1", "photos": [{"src": "https://a/1.jpg"}, "https://a/2.jpg"]}
    )
    assert lot.photos == ["https://a/1.jpg", "https://a/2.jpg"]


def test_old_saved_lots_still_have_a_photo_list():
    lot = Lot.from_dict({"source": "copart", "lot_id": "1", "image_url": "https://a/1.jpg"})
    assert lot.photos == ["https://a/1.jpg"]
    assert Lot(source="s", lot_id="1", photos=["https://a/2.jpg"]).image_url == "https://a/2.jpg"


def test_publicsurplus_photos():
    html = (
        '<img src="https://d37qv0n5b4mbzm.cloudfront.net/sms/docviewer/cdnaucdoc/thumb-b/55/101">'
        '<img src="/sms/docviewer/cdnaucdoc/thumb-b/55/102">'
        '<img src="/sms/docviewer/cdnaucdoc/thumb-b/55/101">'  # repeated: listed once
        '<img src="/sms/docviewer/cdnaucdoc/thumb-b/99/7">'  # another auction: ignored
    )
    assert publicsurplus_photos(html, "55") == [
        "https://d37qv0n5b4mbzm.cloudfront.net/sms/docviewer/cdnaucdoc/thumb/55/101",
        "https://d37qv0n5b4mbzm.cloudfront.net/sms/docviewer/cdnaucdoc/thumb/55/102",
    ]
    lot = parse_publicsurplus(f"<p>Auction #55 - 2006 Ford Time Left 1h VIN: {VIN}</p>{html}", "55")
    assert lot.image_url.endswith("/thumb/55/101") and len(lot.photos) == 2


class Fake(Provider):
    def __init__(self, name, lots):
        self.name, self._lots = name, lots

    async def search(self, vin):
        return self._lots


async def test_same_lot_from_two_sources_keeps_the_photo():
    plain = Lot(source="copart", lot_id="7", vin=VIN, current_bid=500)
    with_photo = Lot(source="copart", lot_id="7", vin=VIN, location="TX - DALLAS",
                     photos=["https://images.bid.cars/7-1.jpg"])  # fmt: skip
    res = await search_all([Fake("copart", [plain]), Fake("bidcars", [with_photo])], VIN, 5)
    assert len(res.lots) == 1
    merged = res.lots[0]
    assert merged.image_url == "https://images.bid.cars/7-1.jpg"
    assert merged.current_bid == 500 and merged.location == "TX - DALLAS"


def test_history_remembers_photos(client):
    with client.app.state.session_factory() as s:
        record_history(
            s, VIN, [Lot(source="copart", lot_id="R1", vin=VIN, photos=["https://a/1.jpg"])]
        )
        again = Lot(source="copart", lot_id="R1", vin=VIN)  # the auction dropped the photo
        record_history(s, VIN, [again])
        s.commit()
    assert again.photos == ["https://a/1.jpg"] and again.image_url == "https://a/1.jpg"

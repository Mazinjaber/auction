from app.normalize import normalize_record, parse_number, parse_sale_date


def test_parse_number():
    assert parse_number("184,500 mi") == 184500
    assert parse_number("$1,250.00") == 1250.0
    assert parse_number(42) == 42.0
    assert parse_number("n/a") is None
    assert parse_number(None) is None
    assert parse_number(True) is None


def test_normalize_basic_keys():
    lot = normalize_record(
        "copart",
        {
            "lotNumber": 12345678,
            "vin": "1hgcm82633a004352",
            "year": "2003",
            "make": "HONDA",
            "modelGroup": "ACCORD",
            "primaryDamage": "FRONT END",
            "titleType": "SALVAGE",
            "odometer": "184,500 mi",
            "currentBid": "$1,250.00",
            "buyNowPrice": "$3,000",
            "saleDate": "2026-12-10T15:00:00Z",
            "yardName": "TX - HOUSTON",
            "url": "https://example.com/lot/12345678",
            "images": ["https://img/1.jpg", "https://img/2.jpg"],
        },
    )
    assert lot is not None
    assert lot.key == "copart:12345678"
    assert lot.vin == "1HGCM82633A004352"
    assert lot.year == 2003
    assert lot.model == "ACCORD"
    assert lot.odometer == 184500
    assert lot.current_bid == 1250.0
    assert lot.buy_now == 3000.0
    assert lot.sale_date.startswith("2026-12-10T15:00:00")
    assert lot.location == "TX - HOUSTON"
    assert lot.image_url == "https://img/1.jpg"
    assert lot.raw["make"] == "HONDA"


def test_alternative_keys_and_nested():
    lot = normalize_record(
        "iaai",
        {
            "stockNumber": "A-1",
            "vehicle": {"vin": "1HGCM82633A004352", "year": 2003},
            "Make": "honda",
            "photos": [{"url": "https://img/a.jpg"}],
            "mileage": 1000,
        },
    )
    assert lot.lot_id == "A-1"
    assert lot.vin == "1HGCM82633A004352"
    assert lot.year == 2003
    assert lot.make == "honda"
    assert lot.image_url == "https://img/a.jpg"
    assert lot.odometer == 1000


def test_missing_id_returns_none():
    assert normalize_record("copart", {"vin": "1HGCM82633A004352"}) is None
    assert normalize_record("copart", "not a dict") is None


def test_sale_date_epoch_ms():
    assert parse_sale_date(1765378800000).startswith("2025-12-10")
    assert parse_sale_date("garbage date") == "garbage date"
    assert parse_sale_date("12/10/2026").startswith("2026-12-10")
    assert parse_sale_date("") is None

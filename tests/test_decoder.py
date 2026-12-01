import httpx
import respx

from app.decoder import NHTSA_URL, decode_vin

VIN = "1HGCM82633A004352"
SAMPLE = {
    "Results": [
        {
            "ModelYear": "2003",
            "Make": "HONDA",
            "Model": "Accord",
            "Trim": "EX",
            "BodyClass": "Coupe",
            "DriveType": "",
            "FuelTypePrimary": "Gasoline",
            "EngineCylinders": "6",
            "DisplacementL": "2.998832712",
            "PlantCountry": "UNITED STATES (USA)",
            "ErrorCode": "0",
            "ErrorText": "0 - VIN decoded clean.",
        }
    ]
}


@respx.mock
async def test_decode_success():
    respx.get(NHTSA_URL.format(vin=VIN)).mock(return_value=httpx.Response(200, json=SAMPLE))
    out = await decode_vin(VIN)
    assert out == {
        "year": 2003,
        "make": "HONDA",
        "model": "Accord",
        "trim": "EX",
        "body": "Coupe",
        "fuel": "Gasoline",
        "cylinders": 6,
        "engine_liters": 3.0,
        "plant_country": "UNITED STATES (USA)",
    }


@respx.mock
async def test_decode_note_on_error_code():
    body = {
        "Results": [{"Make": "HONDA", "ErrorCode": "1", "ErrorText": "1 - Check Digit incorrect"}]
    }
    respx.get(NHTSA_URL.format(vin=VIN)).mock(return_value=httpx.Response(200, json=body))
    out = await decode_vin(VIN)
    assert out["nhtsa_note"].startswith("1 - Check Digit")


@respx.mock
async def test_decode_failure_returns_empty():
    respx.get(NHTSA_URL.format(vin=VIN)).mock(return_value=httpx.Response(503))
    assert await decode_vin(VIN) == {}
    respx.get(NHTSA_URL.format(vin=VIN)).mock(side_effect=httpx.ConnectTimeout("t"))
    assert await decode_vin(VIN) == {}

"""Demo provider. Works without any API keys (ENABLE_MOCK_PROVIDER=true)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models import Lot
from app.providers.base import Provider

DEMO_VIN = "1HGCM82633A004352"


class MockProvider(Provider):
    name = "mock"

    async def search_keywords(self, query: str) -> list[Lot]:
        words = set(query.lower().split())
        return await self.search(DEMO_VIN) if words & {"honda", "accord"} else []

    async def search(self, vin: str) -> list[Lot]:
        if vin != DEMO_VIN:
            return []
        sale = (datetime.now(UTC) + timedelta(days=7)).replace(
            hour=15, minute=0, second=0, microsecond=0
        )
        raw = {"lotNumber": "DEMO-12345678", "vin": DEMO_VIN, "demo": True}
        return [
            Lot(
                source="mock",
                lot_id="DEMO-12345678",
                vin=DEMO_VIN,
                year=2003,
                make="HONDA",
                model="ACCORD EX",
                damage="FRONT END",
                title_type="SALVAGE CERTIFICATE (TX)",
                odometer=184500,
                current_bid=1250.0,
                buy_now=None,
                sale_date=sale.isoformat(),
                location="TX - HOUSTON",
                url="https://example.com/lot/DEMO-12345678",
                image_url=None,
                raw=raw,
            )
        ]

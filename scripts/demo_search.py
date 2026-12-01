"""Phase 1 smoke test: run search_all with the mock provider and print the demo lot.

Usage:  python -m scripts.demo_search [VIN]
"""

from __future__ import annotations

import asyncio
import json
import sys

from app.aggregator import search_all
from app.providers.mock import DEMO_VIN, MockProvider


async def main(vin: str) -> None:
    providers = [MockProvider()]
    result = await search_all(providers, vin, timeout_s=10)
    print(f"VIN {result.vin}: {len(result.lots)} lot(s)")
    for status in result.sources:
        print(" source:", status.to_dict())
    for lot in result.lots:
        print(json.dumps(lot.to_dict(), indent=2))
    for p in providers:
        await p.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else DEMO_VIN))

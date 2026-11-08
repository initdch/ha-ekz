"""Run the integration's EkzClient + parsing against the real myEKZ.

Credentials from env (EKZ_USERNAME, EKZ_PASSWORD, optional EKZ_TOTP); run via `op run`.
Prints only aggregated, non-secret output.
"""

import asyncio
from datetime import timedelta
import os
import sys

import aiohttp

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from custom_components.ekz.api import EkzClient  # noqa: E402
from custom_components.ekz.const import EKZ_TZ  # noqa: E402
from custom_components.ekz.parse import (  # noqa: E402
    aggregate_hourly,
    last_complete_day,
    parse_quarter_hours,
)


async def main() -> None:
    from datetime import datetime

    ua = os.environ.get("EKZ_UA")
    async with aiohttp.ClientSession(headers={"User-Agent": ua} if ua else None) as session:
        client = EkzClient(
            session, os.environ["EKZ_USERNAME"], os.environ["EKZ_PASSWORD"], os.environ.get("EKZ_TOTP")
        )
        installs = await client.get_installations()
        print("installations:", [(i.id, i.move_in, i.move_out) for i in installs])
        iid = installs[0].id
        props = [p for p in await client.get_properties(iid) if p["property"] == "VERB_15MIN"]
        print("15min ranges:", [(p["ab"], p["bis"]) for p in props])
        today = datetime.now(EKZ_TZ).date()
        data = await client.get_consumption(iid, today - timedelta(days=3), today)
        q = parse_quarter_hours(data)
        h = aggregate_hourly(q)
        print(f"{len(q)} quarter values, {len(h)} hours, total {sum(q.values()):.3f} kWh")
        print("data until (local):", (max(q) + timedelta(minutes=15)).astimezone(EKZ_TZ))
        print("last full day:", last_complete_day(q, EKZ_TZ))
        for ts, v in list(h.items())[-3:]:
            print("  hour", ts.astimezone(EKZ_TZ).strftime("%Y-%m-%d %H:%M"), v)


asyncio.run(main())

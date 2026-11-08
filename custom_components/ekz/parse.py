"""Pure helpers for turning myEKZ API payloads into energy values.

Kept free of Home Assistant imports so they are easy to unit test.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

QUARTER = timedelta(minutes=15)
# Slots carrying no real measurement.
_SKIP_STATUSES = frozenset({"MISSING", "NOT_AVAILABLE"})


def parse_timestamp(value: int | str) -> datetime:
    """Parse an EKZ timestamp (UTC, YYYYMMDDHHMMSS) into an aware datetime."""
    return datetime.strptime(str(value), "%Y%m%d%H%M%S").replace(tzinfo=UTC)


def _valid_values(series: Mapping[str, Any] | None) -> dict[datetime, float]:
    if not series:
        return {}
    out: dict[datetime, float] = {}
    for item in series.get("values") or []:
        if item.get("status") in _SKIP_STATUSES or item.get("value") is None:
            continue
        out[parse_timestamp(item["timestamp"])] = float(item["value"])
    return out


def parse_quarter_hours(data: Mapping[str, Any]) -> dict[datetime, float]:
    """Return kWh per 15-minute slot, keyed by the slot start (UTC).

    Installations with a single tariff deliver ``series``; others split each
    slot across ``seriesHt``/``seriesNt`` where only one of the two carries a
    value. Missing and not-available slots are left out entirely.
    """
    if single := _valid_values(data.get("series")):
        return single
    result: dict[datetime, float] = {}
    for key in ("seriesHt", "seriesNt"):
        for ts, value in _valid_values(data.get(key)).items():
            result[ts] = result.get(ts, 0.0) + value
    return result


def aggregate_hourly(quarters: Mapping[datetime, float]) -> dict[datetime, float]:
    """Sum 15-minute values into hourly buckets keyed by the UTC hour start."""
    hours: dict[datetime, float] = defaultdict(float)
    for ts, value in quarters.items():
        hours[ts.replace(minute=0, second=0, microsecond=0)] += value
    return {ts: round(v, 6) for ts, v in sorted(hours.items())}


def expected_slots(day: date, tz: tzinfo) -> int:
    """Number of 15-minute slots in a local day (92/96/100 around DST)."""
    start = datetime.combine(day, time(), tz).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(), tz).astimezone(UTC)
    return int((end - start) / QUARTER)


def last_complete_day(quarters: Mapping[datetime, float], tz: tzinfo) -> tuple[date, float] | None:
    """Return (local date, kWh) of the newest day with every slot present."""
    counts: dict[date, int] = defaultdict(int)
    sums: dict[date, float] = defaultdict(float)
    for ts, value in quarters.items():
        day = ts.astimezone(tz).date()
        counts[day] += 1
        sums[day] += value
    for day in sorted(counts, reverse=True):
        if counts[day] == expected_slots(day, tz):
            return day, round(sums[day], 3)
    return None


def totp(secret: str, now: datetime | None = None, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 TOTP code for a base32 secret (as shown by authenticator setup)."""
    key = secret.strip().replace(" ", "").upper()
    key += "=" * (-len(key) % 8)
    counter = int((now or datetime.now(UTC)).timestamp()) // step
    digest = hmac.new(base64.b32decode(key), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % 10**digits).zfill(digits)

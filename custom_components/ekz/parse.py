"""Pure helpers for turning myEKZ API payloads into energy values.

Kept free of Home Assistant imports so they are easy to unit test.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import struct
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any
from urllib.parse import parse_qs, urlsplit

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


_TOTP_ALGORITHMS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}


@dataclass(frozen=True, repr=False)
class TotpConfig:
    """A parsed authenticator secret. repr is hidden so the key never ends up in logs."""

    key: bytes
    digits: int = 6
    period: int = 30
    algorithm: str = "SHA1"

    def counter(self, now: float) -> int:
        """Time step (RFC 6238 T) for a Unix timestamp."""
        return int(now) // self.period

    def code(self, counter: int) -> str:
        """Code for a time step."""
        digest = hmac.new(
            self.key, struct.pack(">Q", counter), _TOTP_ALGORITHMS[self.algorithm]
        ).digest()
        offset = digest[-1] & 0x0F
        value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
        return str(value % 10**self.digits).zfill(self.digits)


def parse_totp(value: str) -> TotpConfig:
    """Parse a base32 setup key or an ``otpauth://totp/...`` link. Raises ValueError.

    Error messages never contain the secret.
    """
    value = value.strip()
    digits, period, algorithm = 6, 30, "SHA1"
    if value.lower().startswith("otpauth://"):
        url = urlsplit(value)
        if url.netloc.lower() != "totp":
            raise ValueError("only time-based (totp) links are supported")
        query = {k.lower(): v[-1] for k, v in parse_qs(url.query).items()}
        value = query.get("secret", "")
        algorithm = query.get("algorithm", algorithm).upper()
        try:
            digits = int(query.get("digits", digits))
            period = int(query.get("period", period))
        except ValueError:
            raise ValueError("digits and period must be numbers") from None
    if algorithm not in _TOTP_ALGORITHMS:
        raise ValueError("unsupported algorithm")
    if not 6 <= digits <= 8 or not 15 <= period <= 120:
        raise ValueError("unsupported digits or period")
    key = re.sub(r"[\s-]", "", value).upper().rstrip("=")
    try:
        raw = base64.b32decode(key + "=" * (-len(key) % 8))
    except (binascii.Error, ValueError):
        raise ValueError("secret is not valid base32") from None
    if len(raw) < 10:  # < 80 bits: almost certainly a truncated copy
        raise ValueError("secret is too short")
    return TotpConfig(raw, digits, period, algorithm)


def totp(
    secret: str | TotpConfig,
    now: datetime | None = None,
    digits: int | None = None,
    step: int | None = None,
) -> str:
    """RFC 6238 TOTP code for a setup key, otpauth link or parsed config."""
    cfg = secret if isinstance(secret, TotpConfig) else parse_totp(secret)
    if digits is not None or step is not None:
        cfg = replace(cfg, digits=digits or cfg.digits, period=step or cfg.period)
    return cfg.code(cfg.counter((now or datetime.now(UTC)).timestamp()))

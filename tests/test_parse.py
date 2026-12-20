"""Tests for payload parsing."""

import base64
from datetime import UTC, date, datetime

import pytest

from custom_components.ekz.const import EKZ_TZ
from custom_components.ekz.parse import (
    aggregate_hourly,
    expected_slots,
    last_complete_day,
    parse_quarter_hours,
    parse_timestamp,
    parse_totp,
    totp,
)

from .conftest import make_consumption


def test_parse_timestamp_is_utc():
    assert parse_timestamp(20261104230000) == datetime(2026, 11, 4, 23, 0, tzinfo=UTC)


def test_ht_nt_merged_and_missing_skipped():
    start = datetime(2026, 11, 4, 23, 0, tzinfo=UTC)  # local midnight (CET)
    data = make_consumption(start, 8, value=0.25, missing_from=6)
    q = parse_quarter_hours(data)
    assert len(q) == 6
    assert all(v == 0.25 for v in q.values())
    assert aggregate_hourly(q) == {
        datetime(2026, 11, 4, 23, tzinfo=UTC): 1.0,
        datetime(2026, 11, 5, 0, tzinfo=UTC): 0.5,
    }


def test_single_series_preferred():
    data = {
        "series": {"values": [{"timestamp": 20260101000000, "value": 1.5, "status": "VALID"}]},
        "seriesHt": {"values": [{"timestamp": 20260101000000, "value": 9.0, "status": "VALID"}]},
    }
    assert parse_quarter_hours(data) == {datetime(2026, 1, 1, tzinfo=UTC): 1.5}


def test_expected_slots_dst():
    assert expected_slots(date(2026, 10, 25), EKZ_TZ) == 100
    assert expected_slots(date(2026, 3, 29), EKZ_TZ) == 92
    assert expected_slots(date(2026, 11, 5), EKZ_TZ) == 96


def test_dst_fallback_day_is_complete_and_hourly_unique():
    # 2026-10-25 local midnight = 2026-10-24 22:00 UTC (CEST), 100 slots.
    start = datetime(2026, 10, 24, 22, 0, tzinfo=UTC)
    q = parse_quarter_hours(make_consumption(start, 100, value=0.1))
    assert last_complete_day(q, EKZ_TZ) == (date(2026, 10, 25), 10.0)
    assert len(aggregate_hourly(q)) == 25


def test_last_complete_day_skips_partial():
    start = datetime(2026, 11, 4, 23, 0, tzinfo=UTC)
    # Day 1 complete (96 slots), day 2 only 30 slots.
    q = parse_quarter_hours(make_consumption(start, 96 + 30, value=0.1))
    assert last_complete_day(q, EKZ_TZ) == (date(2026, 11, 5), 9.6)


def test_totp_rfc6238_vector():
    # RFC 6238 SHA1 test secret "12345678901234567890", T=59 -> 94287082 (8 digits)
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp(secret, datetime.fromtimestamp(59, UTC), digits=8) == "94287082"
    assert totp(secret.lower(), datetime.fromtimestamp(1111111109, UTC), digits=8) == "07081804"


def test_totp_rfc6238_sha256_via_otpauth_link():
    # RFC 6238 SHA256 seed (32 ASCII bytes), T=59 -> 46119246
    secret = base64.b32encode(b"12345678901234567890123456789012").decode().rstrip("=")
    link = f"otpauth://totp/EKZ:me?secret={secret}&algorithm=SHA256&digits=8&period=30"
    cfg = parse_totp(link)
    assert (cfg.algorithm, cfg.digits, cfg.period) == ("SHA256", 8, 30)
    assert totp(cfg, datetime.fromtimestamp(59, UTC)) == "46119246"


def test_parse_totp_accepts_formatted_key():
    plain = parse_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")
    assert parse_totp("  gezd gnbv-gy3t qojq gezd gnbv gy3t qojq== ") == plain
    assert (plain.digits, plain.period, plain.algorithm) == (6, 30, "SHA1")


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not base32!",
        "ABC",  # impossible base32 length
        "JBSWY3DP",  # 5 bytes: truncated copy
        "otpauth://hotp/EKZ?secret=JBSWY3DPEHPK3PXP&counter=1",
        "otpauth://totp/EKZ?secret=JBSWY3DPEHPK3PXP&algorithm=MD5",
        "otpauth://totp/EKZ?secret=JBSWY3DPEHPK3PXP&digits=4",
        "otpauth://totp/EKZ?secret=JBSWY3DPEHPK3PXP&period=x",
        "otpauth://totp/EKZ?issuer=EKZ",
    ],
)
def test_parse_totp_rejects(value):
    with pytest.raises(ValueError) as err:
        parse_totp(value)
    assert "JBSWY3DP" not in str(err.value)


def test_totp_config_repr_hides_key():
    assert "key" not in repr(parse_totp("JBSWY3DPEHPK3PXP"))

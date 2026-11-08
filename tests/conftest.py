"""Shared fixtures."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """Allow loading custom_components/ekz; the recorder must start before hass."""
    return


def make_consumption(
    start_utc: datetime,
    slots: int,
    value: float = 0.1,
    missing_from: int | None = None,
    overrides: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Build a PK_VERB_15MIN payload shaped like the real API (HT/NT split).

    Even slots are carried by NT, odd slots by HT; the other series marks the
    slot NOT_AVAILABLE. From ``missing_from`` on, slots are MISSING.
    """
    ht, nt = [], []
    for i in range(slots):
        ts = start_utc + timedelta(minutes=15 * i)
        stamp = int(ts.strftime("%Y%m%d%H%M%S"))
        val = (overrides or {}).get(i, value)
        base = {"timestamp": stamp, "date": "", "time": ""}
        if missing_from is not None and i >= missing_from:
            carrier = {**base, "value": 0.0, "status": "MISSING"}
        else:
            carrier = {**base, "value": val, "status": "VALID"}
        other = {**base, "value": 0.0, "status": "NOT_AVAILABLE"}
        (nt if i % 2 == 0 else ht).append(carrier)
        (ht if i % 2 == 0 else nt).append(other)
    meta = {"level": "QUARTER_HOUR", "energyType": None, "sourceType": None}
    return {
        "series": None,
        "seriesHt": {**meta, "tariffType": "HT", "values": ht},
        "seriesNt": {**meta, "tariffType": "NT", "values": nt},
        "seriesNetz": None,
        "seriesNetzHt": None,
        "seriesNetzNt": None,
    }

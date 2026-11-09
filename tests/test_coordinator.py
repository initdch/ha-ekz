"""End-to-end import into a real recorder with a fake myEKZ client."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.ekz.api import EkzAuthError
from custom_components.ekz.const import CONF_INSTALLATION_ID, DOMAIN, EKZ_TZ
from custom_components.ekz.tariffs import PricePlan

STAT_ID = "ekz:consumption_100001"
COST_ID = "ekz:cost_100001"


def local(y, m, d, hh=0, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=EKZ_TZ).astimezone(UTC)


class FakeClient:
    """Serves 15-min data from a dict; slots beyond ``data_until`` are MISSING."""

    def __init__(self, first_day: date, data_until: datetime, value: float = 0.1):
        self.first_day = first_day
        self.data_until = data_until
        self.value = value
        self.overrides: dict[datetime, float] = {}
        self.requests: list[tuple[date, date]] = []
        self.fail_auth = False

    def slot_value(self, ts: datetime) -> float:
        return self.overrides.get(ts, self.value)

    async def get_properties(self, installation_id: str) -> list[dict[str, Any]]:
        return [{"property": "VERB_15MIN", "ab": self.first_day.isoformat(), "bis": None}]

    async def get_consumption(self, installation_id: str, date_from: date, date_to: date):
        if self.fail_auth:
            raise EkzAuthError("nope")
        self.requests.append((date_from, date_to))
        start = datetime.combine(date_from, time(), EKZ_TZ).astimezone(UTC)
        end = datetime.combine(date_to + timedelta(days=1), time(), EKZ_TZ).astimezone(UTC)
        ht, nt = [], []
        ts, i = start, 0
        while ts < end:
            base = {"timestamp": int(ts.strftime("%Y%m%d%H%M%S")), "date": "", "time": ""}
            if ts >= self.data_until or ts.date() < self.first_day - timedelta(days=1):
                carrier = {**base, "value": 0.0, "status": "MISSING"}
            else:
                carrier = {**base, "value": self.slot_value(ts), "status": "VALID"}
            other = {**base, "value": 0.0, "status": "NOT_AVAILABLE"}
            (nt if i % 2 == 0 else ht).append(carrier)
            (ht if i % 2 == 0 else nt).append(other)
            ts += timedelta(minutes=15)
            i += 1
        return {"series": None, "seriesHt": {"values": ht}, "seriesNt": {"values": nt}}


async def _stats(hass: HomeAssistant, stat_id: str = STAT_ID) -> list[dict[str, Any]]:
    from homeassistant.components.recorder import get_instance

    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2020, 1, 1, tzinfo=UTC),
        None,
        {stat_id},
        "hour",
        None,
        {"state", "sum"},
    )
    return rows.get(stat_id, [])


async def _assert_costs(hass: HomeAssistant, plan: PricePlan) -> list[dict[str, Any]]:
    """Cost rows mirror consumption rows: same hours, kWh x price, consistent sums."""
    kwh = await _stats(hass)
    cost = await _stats(hass, COST_ID)
    assert [r["start"] for r in cost] == [r["start"] for r in kwh]
    for k, c in zip(kwh, cost, strict=True):
        price = plan.price(datetime.fromtimestamp(k["start"], UTC))
        assert c["state"] == pytest.approx(k["state"] * price, abs=1e-6)
    _assert_consistent(cost)
    return cost


def _assert_consistent(rows: list[dict[str, Any]]) -> None:
    prev = 0.0
    for row in rows:
        assert row["sum"] == pytest.approx(prev + row["state"]), row
        prev = row["sum"]


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="100001",
        data={CONF_USERNAME: "u", CONF_PASSWORD: "p", CONF_INSTALLATION_ID: "100001"},
    )
    entry.add_to_hass(hass)
    return entry


async def test_initial_import_and_refetch(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
):
    freezer.move_to(local(2026, 11, 8, 14))
    fake = FakeClient(first_day=date(2026, 9, 20), data_until=local(2026, 11, 7, 7, 15))

    with patch("custom_components.ekz.EkzClient", return_value=fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)
    assert entry.state is ConfigEntryState.LOADED

    # History fetched in 31-day chunks starting at the first available day.
    assert fake.requests[0] == (date(2026, 9, 20), date(2026, 10, 20))
    assert fake.requests[-1][1] == date(2026, 11, 8)

    rows = await _stats(hass)
    first_hour = local(2026, 9, 20)
    last_hour = local(2026, 11, 7, 7)  # 07:00 slot is the last VALID one -> partial hour
    assert rows[0]["start"] == first_hour.timestamp()
    assert rows[-1]["start"] == last_hour.timestamp()
    hours = int((last_hour - first_hour) / timedelta(hours=1)) + 1  # includes DST extra hour
    assert len(rows) == hours
    assert rows[-1]["state"] == pytest.approx(0.1)  # only one slot so far
    _assert_consistent(rows)
    slots = int((fake.data_until - first_hour) / timedelta(minutes=15))
    assert rows[-1]["sum"] == pytest.approx(slots * 0.1)

    assert hass.states.get("sensor.ekz_100001_data_available_until").state == (
        local(2026, 11, 7, 7, 15).isoformat()
    )
    day = hass.states.get("sensor.ekz_100001_last_full_day_consumption")
    assert float(day.state) == pytest.approx(9.6)
    assert day.attributes["date"] == "2026-11-06"

    # Costs: default plan 400ST -> Sep (summer) 21.77 Rp, Oct/Nov (winter) 26.42 Rp.
    cost = await _assert_costs(hass, PricePlan())
    first_cost = cost[0]
    assert first_cost["state"] == pytest.approx(0.4 * 0.2177)
    oct_hour = next(r for r in cost if r["start"] == local(2026, 10, 1).timestamp())
    assert oct_hour["state"] == pytest.approx(0.4 * 0.2642)
    assert float(hass.states.get("sensor.ekz_100001_last_full_day_cost").state) == pytest.approx(
        9.6 * 0.2642, abs=0.01
    )
    price = hass.states.get("sensor.ekz_100001_current_price")
    assert float(price.state) == pytest.approx(0.2642)
    assert price.attributes["tariff"] == "400st"

    # Next poll: EKZ corrected an older value and delivered more data.
    fake.overrides[local(2026, 11, 6, 10)] = 1.1
    fake.data_until = local(2026, 11, 8, 7, 15)
    fake.requests.clear()
    freezer.tick(timedelta(hours=3, minutes=1))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    # Only the refetch window was requested (3 days before newest stored hour).
    assert fake.requests == [(date(2026, 11, 4), date(2026, 11, 8))]
    rows = await _stats(hass)
    _assert_consistent(rows)
    assert rows[-1]["start"] == local(2026, 11, 8, 7).timestamp()
    corrected = next(r for r in rows if r["start"] == local(2026, 11, 6, 10).timestamp())
    assert corrected["state"] == pytest.approx(1.4)
    slots = int((fake.data_until - first_hour) / timedelta(minutes=15))
    assert rows[-1]["sum"] == pytest.approx(slots * 0.1 + 1.0)
    # The previously partial hour is now complete.
    old_last = next(r for r in rows if r["start"] == local(2026, 11, 7, 7).timestamp())
    assert old_last["state"] == pytest.approx(0.4)
    day = hass.states.get("sensor.ekz_100001_last_full_day_consumption")
    assert day.attributes["date"] == "2026-11-07"
    cost = await _assert_costs(hass, PricePlan())
    assert cost[-1]["sum"] == pytest.approx(
        sum(r["state"] * PricePlan().price(datetime.fromtimestamp(r["start"], UTC)) for r in rows)
    )


async def test_price_options_recompute_history(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
):
    freezer.move_to(local(2026, 11, 8, 14))
    fake = FakeClient(first_day=date(2026, 9, 25), data_until=local(2026, 11, 7, 7, 15))
    with patch("custom_components.ekz.EkzClient", return_value=fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)
        await _assert_costs(hass, PricePlan())

        options = {"tariff": "custom", "winter_price": 30.0, "summer_price": 20.0}
        hass.config_entries.async_update_entry(entry, options=options)
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

    # Whole history re-priced, not just the refetch window.
    cost = await _assert_costs(hass, PricePlan.from_options(options))
    assert cost[0]["state"] == pytest.approx(0.4 * 0.20)
    assert float(hass.states.get("sensor.ekz_100001_current_price").state) == pytest.approx(0.30)


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
):
    freezer.move_to(local(2026, 11, 8, 14))
    fake = FakeClient(first_day=date(2026, 11, 1), data_until=local(2026, 11, 7, 7, 15))
    fake.fail_auth = True
    with patch("custom_components.ekz.EkzClient", return_value=fake):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_poll_interval_adapts_to_daily_delivery(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
):
    freezer.move_to(local(2026, 11, 8, 14))
    fake = FakeClient(first_day=date(2026, 11, 1), data_until=local(2026, 11, 7, 7, 15))
    with patch("custom_components.ekz.EkzClient", return_value=fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data
    # Right after startup we can't tell whether this is the newest delivery.
    assert coordinator.update_interval == timedelta(hours=3)

    async def poll() -> None:
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    await poll()  # nothing new
    assert coordinator.update_interval == timedelta(hours=3)

    fake.data_until = local(2026, 11, 8, 7, 15)  # daily delivery arrived
    await poll()
    assert coordinator.update_interval == timedelta(hours=18)

    await poll()  # next check finds nothing new -> back to frequent polling
    assert coordinator.update_interval == timedelta(hours=3)

    fake.data_until = local(2026, 11, 9, 7, 15)
    await poll()
    assert coordinator.update_interval == timedelta(hours=18)
    fake.fail_auth = True  # errors always fall back to the short interval
    await poll()
    assert coordinator.update_interval == timedelta(hours=3)

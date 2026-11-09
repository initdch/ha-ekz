"""Coordinator that imports EKZ 15-minute data as hourly long-term statistics."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import EkzAuthError, EkzClient, EkzError
from .const import (
    CHUNK_DAYS,
    CONF_INSTALLATION_ID,
    CURRENCY,
    DOMAIN,
    EKZ_TZ,
    PROPERTY_15MIN,
    QUIET_INTERVAL,
    REFETCH_DAYS,
    UPDATE_INTERVAL,
    cost_statistic_id,
    statistic_id,
)
from .parse import QUARTER, aggregate_hourly, last_complete_day, parse_quarter_hours
from .tariffs import PricePlan

_LOGGER = logging.getLogger(__name__)

type EkzConfigEntry = ConfigEntry[EkzCoordinator]

_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


@dataclass
class EkzData:
    """Values exposed to sensors."""

    data_until: datetime | None = None
    last_full_day: date | None = None
    last_full_day_kwh: float | None = None
    last_full_day_cost: float | None = None


class EkzCoordinator(DataUpdateCoordinator[EkzData]):
    """Fetch new data from myEKZ and push it into the recorder."""

    config_entry: EkzConfigEntry

    def __init__(self, hass: HomeAssistant, entry: EkzConfigEntry, client: EkzClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.installation_id: str = entry.data[CONF_INSTALLATION_ID]
        self.statistic_id = statistic_id(self.installation_id)
        self.cost_statistic_id = cost_statistic_id(self.installation_id)
        self.price_plan = PricePlan.from_options(dict(entry.options))
        # Costs are recomputed from the full consumption history once per setup,
        # which is also how changed price options take effect (options reload the entry).
        self._costs_synced = False

    async def _async_update_data(self) -> EkzData:
        previous = self.data.data_until if self.data else None
        self.update_interval = UPDATE_INTERVAL
        try:
            result = await self._import()
        except EkzAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EkzError as err:
            raise UpdateFailed(str(err)) from err
        if previous and result.data_until and result.data_until > previous:
            # Today's delivery is in; the next one is about a day away.
            self.update_interval = QUIET_INTERVAL
            _LOGGER.debug("New data until %s, next poll in %s", result.data_until, QUIET_INTERVAL)
        return result

    async def _first_available_date(self) -> date | None:
        props = await self.client.get_properties(self.installation_id)
        starts = [p["ab"] for p in props if p.get("property") == PROPERTY_15MIN and p.get("ab")]
        return date.fromisoformat(min(starts)) if starts else None

    async def _rows(self, stat_id: str, start: datetime) -> list[dict]:
        rows = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start,
            None,
            {stat_id},
            "hour",
            None,
            {"state", "sum"},
        )
        return rows.get(stat_id, [])

    async def _resume_point(self) -> tuple[datetime | None, float]:
        """Return (first hour to (re)import, cumulative sum before it).

        We go back REFETCH_DAYS before the newest stored hour and restart from
        the first stored row in that window, so corrections EKZ publishes later
        overwrite earlier values and all following sums are recomputed.
        """
        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, self.statistic_id, True, {"sum"}
        )
        if not last.get(self.statistic_id):
            return None, 0.0
        newest = dt_util.utc_from_timestamp(last[self.statistic_id][0]["start"])
        first = (await self._rows(self.statistic_id, newest - timedelta(days=REFETCH_DAYS)))[0]
        return (
            dt_util.utc_from_timestamp(first["start"]),
            (first["sum"] or 0.0) - (first["state"] or 0.0),
        )

    async def _import(self) -> EkzData:
        resume_from, base_sum = await self._resume_point()
        if resume_from is None:
            start_day = await self._first_available_date()
            if start_day is None:
                _LOGGER.warning(
                    "Installation %s has no 15-minute data in myEKZ; enable it in the portal",
                    self.installation_id,
                )
                return EkzData()
        else:
            start_day = resume_from.astimezone(EKZ_TZ).date()

        today = dt_util.now(EKZ_TZ).date()
        quarters: dict[datetime, float] = {}
        day = start_day
        while day <= today:
            chunk_end = min(day + timedelta(days=CHUNK_DAYS - 1), today)
            data = await self.client.get_consumption(self.installation_id, day, chunk_end)
            quarters.update(parse_quarter_hours(data))
            day = chunk_end + timedelta(days=1)

        hours = aggregate_hourly(quarters)
        if resume_from is not None:
            hours = {ts: v for ts, v in hours.items() if ts >= resume_from}

        # Costs first: a full recompute reads the consumption already in the recorder.
        await self._import_costs(hours)
        if hours:
            self._add_statistics(self._metadata(), hours, base_sum)

        result = EkzData()
        if quarters:
            result.data_until = max(quarters) + QUARTER
        elif self.data:
            result.data_until = self.data.data_until
        if full := last_complete_day(quarters, EKZ_TZ):
            result.last_full_day, result.last_full_day_kwh = full
            result.last_full_day_cost = round(
                sum(
                    kwh * self.price_plan.price(ts)
                    for ts, kwh in quarters.items()
                    if ts.astimezone(EKZ_TZ).date() == result.last_full_day
                ),
                2,
            )
        elif self.data:
            result.last_full_day = self.data.last_full_day
            result.last_full_day_kwh = self.data.last_full_day_kwh
            result.last_full_day_cost = self.data.last_full_day_cost
        return result

    async def _import_costs(self, new_hours: dict[datetime, float]) -> None:
        """Import hourly cost (kWh × price) with the same resume logic as consumption."""
        if self._costs_synced:
            if not new_hours:
                return
            start = min(new_hours)
            rows = await self._rows(self.cost_statistic_id, start)
            if rows and dt_util.utc_from_timestamp(rows[0]["start"]) == start:
                base = (rows[0]["sum"] or 0.0) - (rows[0]["state"] or 0.0)
                self._add_statistics(self._cost_metadata(), self._costs(new_hours), base)
                return
            # Cost history doesn't line up (e.g. a gap); rebuild it completely.

        stored = {
            dt_util.utc_from_timestamp(r["start"]): r["state"] or 0.0
            for r in await self._rows(self.statistic_id, _EPOCH)
        }
        stored.update(new_hours)
        if stored:
            self._add_statistics(
                self._cost_metadata(), self._costs(dict(sorted(stored.items()))), 0.0
            )
            _LOGGER.debug("Recomputed %d cost hours with %s", len(stored), self.price_plan)
        self._costs_synced = True

    def _costs(self, hours: dict[datetime, float]) -> dict[datetime, float]:
        return {ts: round(kwh * self.price_plan.price(ts), 6) for ts, kwh in hours.items()}

    def _add_statistics(
        self, metadata: StatisticMetaData, hours: dict[datetime, float], base_sum: float
    ) -> None:
        running = base_sum
        stats: list[StatisticData] = []
        for start, value in hours.items():
            running = round(running + value, 6)
            stats.append(StatisticData(start=start, state=value, sum=running))
        async_add_external_statistics(self.hass, metadata, stats)
        _LOGGER.debug(
            "Imported %d hours for %s (%s .. %s)",
            len(stats),
            metadata["statistic_id"],
            stats[0]["start"],
            stats[-1]["start"],
        )

    def _metadata(self) -> StatisticMetaData:
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"EKZ consumption {self.installation_id}",
            source=DOMAIN,
            statistic_id=self.statistic_id,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        )

    def _cost_metadata(self) -> StatisticMetaData:
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"EKZ cost {self.installation_id}",
            source=DOMAIN,
            statistic_id=self.cost_statistic_id,
            unit_class=None,
            unit_of_measurement=CURRENCY,
        )

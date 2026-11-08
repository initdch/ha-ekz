"""Coordinator that imports EKZ 15-minute data as hourly long-term statistics."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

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
    DOMAIN,
    EKZ_TZ,
    PROPERTY_15MIN,
    REFETCH_DAYS,
    UPDATE_INTERVAL,
    statistic_id,
)
from .parse import QUARTER, aggregate_hourly, last_complete_day, parse_quarter_hours

_LOGGER = logging.getLogger(__name__)

type EkzConfigEntry = ConfigEntry[EkzCoordinator]


@dataclass
class EkzData:
    """Values exposed to sensors."""

    data_until: datetime | None = None
    last_full_day: date | None = None
    last_full_day_kwh: float | None = None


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

    async def _async_update_data(self) -> EkzData:
        try:
            return await self._import()
        except EkzAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EkzError as err:
            raise UpdateFailed(str(err)) from err

    async def _first_available_date(self) -> date | None:
        props = await self.client.get_properties(self.installation_id)
        starts = [p["ab"] for p in props if p.get("property") == PROPERTY_15MIN and p.get("ab")]
        return date.fromisoformat(min(starts)) if starts else None

    async def _resume_point(self) -> tuple[datetime | None, float]:
        """Return (first hour to (re)import, cumulative sum before it).

        We go back REFETCH_DAYS before the newest stored hour and restart from
        the first stored row in that window, so corrections EKZ publishes later
        overwrite earlier values and all following sums are recomputed.
        """
        recorder = get_instance(self.hass)
        last = await recorder.async_add_executor_job(
            get_last_statistics, self.hass, 1, self.statistic_id, True, {"sum"}
        )
        if not last.get(self.statistic_id):
            return None, 0.0
        newest = dt_util.utc_from_timestamp(last[self.statistic_id][0]["start"])
        rows = await recorder.async_add_executor_job(
            statistics_during_period,
            self.hass,
            newest - timedelta(days=REFETCH_DAYS),
            None,
            {self.statistic_id},
            "hour",
            None,
            {"state", "sum"},
        )
        first = rows[self.statistic_id][0]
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

        if hours:
            running = base_sum
            stats: list[StatisticData] = []
            for start, kwh in hours.items():
                running = round(running + kwh, 6)
                stats.append(StatisticData(start=start, state=kwh, sum=running))
            async_add_external_statistics(self.hass, self._metadata(), stats)
            _LOGGER.debug(
                "Imported %d hours for %s (%s .. %s)",
                len(stats),
                self.statistic_id,
                stats[0]["start"],
                stats[-1]["start"],
            )

        result = EkzData()
        if quarters:
            result.data_until = max(quarters) + QUARTER
        elif self.data:
            result.data_until = self.data.data_until
        if full := last_complete_day(quarters, EKZ_TZ):
            result.last_full_day, result.last_full_day_kwh = full
        elif self.data:
            result.last_full_day = self.data.last_full_day
            result.last_full_day_kwh = self.data.last_full_day_kwh
        return result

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

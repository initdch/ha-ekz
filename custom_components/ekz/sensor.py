"""Sensors for EKZ.

Consumption and cost themselves are not sensors: they are imported as the
external statistics ``ekz:consumption_<installation>`` and ``ekz:cost_<installation>``
for the Energy dashboard, because the data arrives with a delay of about a day.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import CURRENCY, DOMAIN
from .coordinator import EkzConfigEntry, EkzCoordinator


@dataclass(frozen=True, kw_only=True)
class EkzSensorDescription(SensorEntityDescription):
    """Describes an EKZ sensor."""

    value_fn: Callable[[EkzCoordinator], Any]
    attrs_fn: Callable[[EkzCoordinator], dict[str, Any]] | None = None
    hourly: bool = False


def _day_attrs(c: EkzCoordinator) -> dict[str, Any]:
    day = c.data.last_full_day
    return {"date": day.isoformat() if day else None}


def _price_attrs(c: EkzCoordinator) -> dict[str, Any]:
    plan = c.price_plan
    now = dt_util.utcnow()
    return {"tariff": plan.product, "from_price_table": plan.known(now)}


SENSORS = (
    EkzSensorDescription(
        key="data_until",
        translation_key="data_until",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: c.data.data_until,
    ),
    EkzSensorDescription(
        key="last_full_day",
        translation_key="last_full_day",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda c: c.data.last_full_day_kwh,
        attrs_fn=_day_attrs,
    ),
    EkzSensorDescription(
        key="last_full_day_cost",
        translation_key="last_full_day_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda c: c.data.last_full_day_cost,
        attrs_fn=_day_attrs,
    ),
    EkzSensorDescription(
        key="current_price",
        translation_key="current_price",
        native_unit_of_measurement=f"{CURRENCY}/{UnitOfEnergy.KILO_WATT_HOUR}",
        suggested_display_precision=4,
        value_fn=lambda c: c.price_plan.price(dt_util.utcnow()),
        attrs_fn=_price_attrs,
        hourly=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EkzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data
    async_add_entities(EkzSensor(coordinator, desc) for desc in SENSORS)


class EkzSensor(CoordinatorEntity[EkzCoordinator], SensorEntity):
    """EKZ sensor."""

    _attr_has_entity_name = True
    entity_description: EkzSensorDescription

    def __init__(self, coordinator: EkzCoordinator, description: EkzSensorDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        iid = coordinator.installation_id
        self._attr_unique_id = f"{iid}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, iid)},
            name=f"EKZ {iid}",
            manufacturer="EKZ",
            model="Smart meter (myEKZ)",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.entity_description.hourly:
            # Tariff boundaries (HT/NT, seasons) are all on full hours.
            self.async_on_remove(
                async_track_time_change(self.hass, self._on_hour, minute=0, second=0)
            )

    @callback
    def _on_hour(self, _now: datetime) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)

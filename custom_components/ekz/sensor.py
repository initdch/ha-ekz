"""Status sensors for EKZ.

Consumption itself is not a sensor: it is imported as the external statistic
``ekz:consumption_<installation>`` for the Energy dashboard, because the data
arrives with a delay of about a day.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EkzConfigEntry, EkzCoordinator, EkzData


@dataclass(frozen=True, kw_only=True)
class EkzSensorDescription(SensorEntityDescription):
    """Describes an EKZ sensor."""

    value_fn: Callable[[EkzData], Any]
    attrs_fn: Callable[[EkzData], dict[str, Any]] | None = None


SENSORS = (
    EkzSensorDescription(
        key="data_until",
        translation_key="data_until",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.data_until,
    ),
    EkzSensorDescription(
        key="last_full_day",
        translation_key="last_full_day",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda d: d.last_full_day_kwh,
        attrs_fn=lambda d: {"date": d.last_full_day.isoformat() if d.last_full_day else None},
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
    """EKZ status sensor."""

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

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)

"""EKZ (Elektrizitätswerke des Kantons Zürich) smart meter integration."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import EkzClient
from .const import CONF_TOTP_SECRET
from .coordinator import EkzConfigEntry, EkzCoordinator

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: EkzConfigEntry) -> bool:
    """Set up EKZ from a config entry."""
    # Own session: the login lives in cookies that must not leak into the shared one.
    client = EkzClient(
        async_create_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data.get(CONF_TOTP_SECRET),
    )
    coordinator = EkzCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EkzConfigEntry) -> bool:
    """Unload a config entry. Imported statistics stay in the recorder."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

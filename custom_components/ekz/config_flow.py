"""Config flow for EKZ."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    EkzAuthError,
    EkzClient,
    EkzConnectionError,
    EkzInvalidTotpError,
    EkzTwoFactorError,
    Installation,
)
from .const import (
    CONF_EXTRA_RP,
    CONF_INSTALLATION_ID,
    CONF_SUMMER_PRICE,
    CONF_TARIFF,
    CONF_TOTP_SECRET,
    CONF_WINTER_PRICE,
    DOMAIN,
)
from .parse import parse_totp
from .tariffs import DEFAULT_PRODUCT, PRODUCT_CUSTOM, PRODUCTS

_LOGGER = logging.getLogger(__name__)

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class EkzConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for EKZ."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EkzOptionsFlow:
        """Price options."""
        return EkzOptionsFlow()

    def __init__(self) -> None:
        self._credentials: dict[str, Any] = {}
        self._installations: list[Installation] = []

    async def _validate(self, data: Mapping[str, Any]) -> tuple[list[Installation], dict[str, str]]:
        if secret := data.get(CONF_TOTP_SECRET):
            try:
                parse_totp(secret)
            except ValueError:
                return [], {CONF_TOTP_SECRET: "invalid_totp"}
        client = EkzClient(
            async_create_clientsession(self.hass),
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            data.get(CONF_TOTP_SECRET),
        )
        try:
            await client.login()
            return await client.get_installations(), {}
        except EkzInvalidTotpError:
            return [], {"base": "totp_rejected"}
        except EkzTwoFactorError:
            return [], {"base": "two_factor"}
        except EkzAuthError:
            return [], {"base": "invalid_auth"}
        except EkzConnectionError:
            return [], {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error during EKZ login")
            return [], {"base": "unknown"}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for myEKZ credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            installations, errors = await self._validate(user_input)
            if not errors and not installations:
                errors["base"] = "no_installations"
            if not errors:
                self._credentials = user_input
                self._installations = installations
                return await self.async_step_installation()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_USERNAME): str,
                        vol.Required(CONF_PASSWORD): _PASSWORD,
                        vol.Optional(CONF_TOTP_SECRET): _PASSWORD,
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_installation(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the installation (Anlage) to import."""
        if user_input is not None:
            iid = user_input[CONF_INSTALLATION_ID]
            await self.async_set_unique_id(iid)
            self._abort_if_unique_id_configured()
            inst = next(i for i in self._installations if i.id == iid)
            return self.async_create_entry(
                title=f"EKZ {inst.address or iid}",
                data={**self._credentials, CONF_INSTALLATION_ID: iid},
            )
        options = [SelectOptionDict(value=i.id, label=i.label) for i in self._installations]
        return self.async_show_form(
            step_id="installation",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_INSTALLATION_ID, default=self._installations[0].id
                    ): SelectSelector(SelectSelectorConfig(options=options)),
                }
            ),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Credentials stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new password / TOTP secret."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, **user_input}
            _, errors = await self._validate(data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): _PASSWORD,
                    vol.Optional(CONF_TOTP_SECRET): _PASSWORD,
                }
            ),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )


_RP = NumberSelector(
    NumberSelectorConfig(
        min=0, max=200, step=0.01, mode=NumberSelectorMode.BOX, unit_of_measurement="Rp./kWh"
    )
)


class EkzOptionsFlow(OptionsFlowWithReload):
    """Choose the tariff used for the cost statistic. Saving recomputes all costs."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_TARIFF] == PRODUCT_CUSTOM and not (
                user_input.get(CONF_WINTER_PRICE) and user_input.get(CONF_SUMMER_PRICE)
            ):
                errors["base"] = "custom_prices_required"
            else:
                return self.async_create_entry(data=user_input)
        schema = vol.Schema(
            {
                vol.Required(CONF_TARIFF, default=DEFAULT_PRODUCT): SelectSelector(
                    SelectSelectorConfig(
                        options=[*PRODUCTS, PRODUCT_CUSTOM],
                        translation_key="tariff",
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(CONF_EXTRA_RP, default=0.0): _RP,
                vol.Optional(CONF_WINTER_PRICE): _RP,
                vol.Optional(CONF_SUMMER_PRICE): _RP,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self.config_entry.options
            ),
            errors=errors,
        )

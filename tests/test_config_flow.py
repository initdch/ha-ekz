"""Config flow tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ekz.api import (
    EkzAuthError,
    EkzConnectionError,
    EkzInvalidTotpError,
    EkzTwoFactorError,
    Installation,
)
from custom_components.ekz.const import CONF_INSTALLATION_ID, CONF_TOTP_SECRET, DOMAIN

INSTALLS = [
    Installation("100001", "Weg 5, 8000 Zürich", "2024-04-01", None),
    Installation("100002", None, "2019-05-01", "2024-03-31"),
]


@pytest.fixture
def client():
    with patch("custom_components.ekz.config_flow.EkzClient", autospec=True) as cls:
        inst = cls.return_value
        inst.login = AsyncMock()
        inst.get_installations = AsyncMock(return_value=INSTALLS)
        yield inst


@pytest.fixture(autouse=True)
def no_setup():
    with patch("custom_components.ekz.async_setup_entry", return_value=True):
        yield


async def test_full_flow(hass: HomeAssistant, client):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "u", CONF_PASSWORD: "p"}
    )
    assert result["step_id"] == "installation"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_INSTALLATION_ID: "100001"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "EKZ Weg 5, 8000 Zürich"
    assert result["data"] == {
        CONF_USERNAME: "u",
        CONF_PASSWORD: "p",
        CONF_INSTALLATION_ID: "100001",
    }
    assert result["result"].unique_id == "100001"


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (EkzAuthError, "invalid_auth"),
        (EkzTwoFactorError, "two_factor"),
        (EkzInvalidTotpError, "totp_rejected"),
        (EkzConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
async def test_errors_then_recover(hass: HomeAssistant, client, exc, error):
    client.login.side_effect = exc("x")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "u", CONF_PASSWORD: "p"}
    )
    assert result["errors"] == {"base": error}

    client.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "u", CONF_PASSWORD: "p", CONF_TOTP_SECRET: "JBSWY3DPEHPK3PXP"},
    )
    assert result["step_id"] == "installation"


async def test_malformed_totp_secret(hass: HomeAssistant, client):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "u", CONF_PASSWORD: "p", CONF_TOTP_SECRET: "ABC"}
    )
    assert result["errors"] == {CONF_TOTP_SECRET: "invalid_totp"}
    client.login.assert_not_called()


async def test_already_configured(hass: HomeAssistant, client):
    MockConfigEntry(domain=DOMAIN, unique_id="100001").add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "u", CONF_PASSWORD: "p"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_INSTALLATION_ID: "100001"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, client):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="100001",
        data={CONF_USERNAME: "u", CONF_PASSWORD: "old", CONF_INSTALLATION_ID: "100001"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    client.login.side_effect = EkzAuthError("x")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "still-wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    client.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new", CONF_TOTP_SECRET: "JBSWY3DPEHPK3PXP"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"
    assert entry.data[CONF_TOTP_SECRET] == "JBSWY3DPEHPK3PXP"


async def test_options_flow(hass: HomeAssistant):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="100001", data={})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tariff": "custom", "winter_price": 30.0}
    )
    assert result["errors"] == {"base": "custom_prices_required"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tariff": "400f", "extra_rp_per_kwh": 1.2}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"tariff": "400f", "extra_rp_per_kwh": 1.2}

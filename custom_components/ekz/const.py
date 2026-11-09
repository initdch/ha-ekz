"""Constants for the EKZ integration."""

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "ekz"

CONF_INSTALLATION_ID = "installation_id"
CONF_TOTP_SECRET = "totp_secret"
CONF_TARIFF = "tariff"
CONF_EXTRA_RP = "extra_rp_per_kwh"
CONF_WINTER_PRICE = "winter_price"
CONF_SUMMER_PRICE = "summer_price"

CURRENCY = "CHF"

BASE_URL = "https://my.ekz.ch"
EKZ_TZ = ZoneInfo("Europe/Zurich")

DATA_TYPE_15MIN = "PK_VERB_15MIN"
PROPERTY_15MIN = "VERB_15MIN"

# Poll interval while waiting for EKZ's next daily delivery.
UPDATE_INTERVAL = timedelta(hours=3)
# EKZ delivers new data about once a day. After a poll that brought new data,
# wait this long before checking again (then fall back to UPDATE_INTERVAL).
QUIET_INTERVAL = timedelta(hours=18)
# Days re-fetched before the newest imported hour, so late corrections are picked up.
REFETCH_DAYS = 3
# Days per consumption-data request when back-filling history.
CHUNK_DAYS = 31


def statistic_id(installation_id: str) -> str:
    """Return the external statistic id for an installation's consumption."""
    return f"{DOMAIN}:consumption_{installation_id}"


def cost_statistic_id(installation_id: str) -> str:
    """Return the external statistic id for an installation's energy cost."""
    return f"{DOMAIN}:cost_{installation_id}"

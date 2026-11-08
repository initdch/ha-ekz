"""EKZ electricity prices for private customers (< 100 MWh/a, low voltage).

Totals in Rp./kWh including energy, grid usage, SDL, federal levies, power
reserve, solidarised costs, efficiency fund and 8.1 % VAT, taken from the EKZ
"Tarifsammlung" of each year. Not included: monthly base/metering fees and
municipality-specific fees ("Abgaben und Leistungen an Gemeinwesen") — the
latter can be added per kWh via the options.

- 2025: high/low tariff (HT Mon–Fri 07:00–20:00, NT otherwise).
- 2026+: seasonal, winter = Q1 + Q4 (Jan–Mar, Oct–Dec), summer = Q2 + Q3.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .const import CONF_EXTRA_RP, CONF_SUMMER_PRICE, CONF_TARIFF, CONF_WINTER_PRICE, EKZ_TZ

PRODUCT_CUSTOM = "custom"
PRODUCTS = ("400ST", "400F", "400WP")
DEFAULT_PRODUCT = "400ST"


@dataclass(frozen=True)
class HighLow:
    """HT/NT prices in Rp./kWh."""

    high: float
    low: float


@dataclass(frozen=True)
class Seasonal:
    """Winter/summer prices in Rp./kWh."""

    winter: float
    summer: float


TARIFFS: dict[int, dict[str, HighLow | Seasonal]] = {
    2025: {
        "400ST": HighLow(28.64, 27.34),
        "400F": HighLow(28.15, 26.85),
        "400WP": HighLow(27.01, 25.72),
    },
    2026: {
        "400ST": Seasonal(26.42, 21.77),
        "400F": Seasonal(25.93, 21.28),
        "400WP": Seasonal(24.80, 20.15),
    },
    2027: {
        "400ST": Seasonal(25.74, 21.20),
        "400F": Seasonal(25.26, 20.72),
        "400WP": Seasonal(24.28, 19.74),
    },
}
FIRST_YEAR = min(TARIFFS)
LAST_YEAR = max(TARIFFS)

WINTER_MONTHS = frozenset({1, 2, 3, 10, 11, 12})


def is_high_tariff(local: datetime) -> bool:
    """EKZ HT window: Monday–Friday 07:00–20:00 (holidays not excluded)."""
    return local.weekday() < 5 and 7 <= local.hour < 20


@dataclass(frozen=True)
class PricePlan:
    """Price configuration chosen by the user."""

    product: str = DEFAULT_PRODUCT
    extra_rp: float = 0.0
    custom: Seasonal | None = None

    @classmethod
    def from_options(cls, options: dict[str, Any]) -> PricePlan:
        product = options.get(CONF_TARIFF, DEFAULT_PRODUCT)
        custom = None
        if product == PRODUCT_CUSTOM:
            custom = Seasonal(
                float(options.get(CONF_WINTER_PRICE) or 0.0),
                float(options.get(CONF_SUMMER_PRICE) or 0.0),
            )
        return cls(product, float(options.get(CONF_EXTRA_RP) or 0.0), custom)

    def rate(self, when: datetime) -> HighLow | Seasonal:
        """Tariff applicable at ``when``; outside the table the nearest year is used."""
        if self.custom is not None:
            return self.custom
        year = min(max(when.astimezone(EKZ_TZ).year, FIRST_YEAR), LAST_YEAR)
        return TARIFFS[year][self.product]

    def known(self, when: datetime) -> bool:
        """Whether ``when`` is covered by the built-in table (or custom prices)."""
        return self.custom is not None or when.astimezone(EKZ_TZ).year in TARIFFS

    def price(self, when: datetime) -> float:
        """Price in CHF/kWh for consumption at ``when`` (aware datetime)."""
        local = when.astimezone(EKZ_TZ)
        rate = self.rate(when)
        if isinstance(rate, HighLow):
            rp = rate.high if is_high_tariff(local) else rate.low
        else:
            rp = rate.winter if local.month in WINTER_MONTHS else rate.summer
        return round((rp + self.extra_rp) / 100, 6)

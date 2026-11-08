"""Tests for the EKZ price table."""

from datetime import datetime

import pytest

from custom_components.ekz.const import EKZ_TZ
from custom_components.ekz.tariffs import PricePlan


def at(*args) -> datetime:
    return datetime(*args, tzinfo=EKZ_TZ)


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (at(2025, 9, 1, 7, 0), 0.2864),  # Monday 07:00 -> HT
        (at(2025, 9, 1, 6, 59), 0.2734),  # Monday before 07:00 -> NT
        (at(2025, 9, 1, 20, 0), 0.2734),  # 20:00 -> NT
        (at(2025, 9, 6, 12, 0), 0.2734),  # Saturday -> NT
        (at(2026, 3, 31, 23, 0), 0.2642),  # Q1 winter
        (at(2026, 4, 1, 0, 0), 0.2177),  # Q2 summer
        (at(2026, 9, 30, 23, 0), 0.2177),  # Q3 summer
        (at(2026, 10, 1, 0, 0), 0.2642),  # Q4 winter
        (at(2027, 7, 1, 12, 0), 0.2120),
        (at(2029, 1, 1, 12, 0), 0.2574),  # beyond table -> newest year (2027)
        (at(2024, 1, 1, 12, 0), 0.2864),  # before table -> 2025 (Monday 12:00 HT)
    ],
)
def test_standard_prices(when, expected):
    assert PricePlan().price(when) == pytest.approx(expected)


def test_products_and_extra():
    assert PricePlan("400F").price(at(2026, 1, 15)) == pytest.approx(0.2593)
    assert PricePlan("400WP").price(at(2026, 7, 15)) == pytest.approx(0.2015)
    plan = PricePlan.from_options({"tariff": "400ST", "extra_rp_per_kwh": 1.5})
    assert plan.price(at(2026, 7, 15)) == pytest.approx(0.2327)


def test_custom_prices_ignore_year():
    plan = PricePlan.from_options(
        {"tariff": "custom", "winter_price": 30, "summer_price": 20, "extra_rp_per_kwh": 1}
    )
    assert plan.price(at(2025, 9, 1, 12)) == pytest.approx(0.21)
    assert plan.price(at(2028, 12, 1, 12)) == pytest.approx(0.31)
    assert plan.known(at(2030, 1, 1))


def test_known_years():
    assert PricePlan().known(at(2026, 5, 1))
    assert not PricePlan().known(at(2028, 5, 1))

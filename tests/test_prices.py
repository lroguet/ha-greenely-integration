"""Tests for GreenelyPricesCoordinator and spot-price parsing helpers."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
import importlib
import unittest
from unittest.mock import MagicMock, patch

try:
    from tests.common import STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import STOCKHOLM, install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

api_mod = importlib.import_module("custom_components.greenely_energy.api")
prices_mod = importlib.import_module("custom_components.greenely_energy.prices")


class TestPricesCoordinator(unittest.TestCase):
    """Tests for GreenelyPricesCoordinator and spot-price parsing helpers."""

    def test_parse_spot_prices_partitions_sorts_and_picks_current_hour(self) -> None:
        payload = {
            "data": {
                "0": {"localtime": "2026-11-28 23:00", "price": 90000},
                "1": {"localtime": "2026-11-29 11:00", "price": 150000},
                "2": {"localtime": "2026-11-29 10:00", "price": 125000},
                "3": {"localtime": "2026-11-30 00:00", "price": 80000},
                "4": {"localtime": "2026-11-30 01:00", "price": None},
            }
        }
        now_local = datetime(2026, 11, 29, 10, 45, tzinfo=STOCKHOLM)
        current, today, tomorrow, yesterday = prices_mod.parse_spot_prices(
            payload, now_local
        )
        self.assertEqual(current, 1.25)
        self.assertEqual(
            today,
            [
                {"date": "2026-11-29", "time": "10:00", "price": 1.25, "level": "normal"},
                {"date": "2026-11-29", "time": "11:00", "price": 1.5, "level": "normal"},
            ],
        )
        self.assertEqual(
            tomorrow,
            [{"date": "2026-11-30", "time": "00:00", "price": 0.8, "level": "normal"}],
        )
        self.assertEqual(
            yesterday,
            [{"date": "2026-11-28", "time": "23:00", "price": 0.9, "level": "normal"}],
        )

    def test_prices_coordinator_updates_and_retains_month_on_partial_failure(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.get_spot_price.return_value = {
            "data": {
                "0": {"localtime": "2026-11-29 10:00", "price": 125000},
                "1": {"localtime": "2026-11-29 11:00", "price": 150000},
            }
        }
        api.get_monthly_cost.return_value = {
            "0": {"cost": 12000000},
            "1": {"cost": 5500000},
            "2": {"cost": None},
        }
        coord = prices_mod.GreenelyPricesCoordinator(hass, api, "123")
        fixed_now = datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM)

        with patch.object(prices_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord.async_refresh())

        api.get_spot_price.assert_called_once_with(date(2026, 11, 29))
        api.get_monthly_cost.assert_called_once_with(date(2026, 11, 29))
        self.assertEqual(data.current_price, 1.25)
        self.assertEqual(data.current_month, 175)
        self.assertEqual(len(data.current_day), 2)
        self.assertEqual(data.reference_average, 1.375)
        self.assertEqual(data.price_ratio, 0.9091)
        self.assertEqual(data.price_level, "normal")

        # Monthly cost endpoint fails on next poll: spot prices still update, month retained
        api.get_monthly_cost.return_value = None
        with patch.object(prices_mod.dt_util, "now", return_value=fixed_now):
            data2 = asyncio.run(coord.async_refresh())
        self.assertEqual(data2.current_month, 175)

        # Spot price endpoint fails: raises UpdateFailed so entity becomes unavailable
        api.get_spot_price.return_value = None
        with (
            patch.object(prices_mod.dt_util, "now", return_value=fixed_now),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(coord._async_update_data())

        # Auth error raises ConfigEntryAuthFailed
        api.ensure_auth.side_effect = api_mod.GreenelyAuthError("expired")
        with self.assertRaises(ConfigEntryAuthFailed):
            asyncio.run(coord._async_update_data())

    def test_calculate_average_price(self) -> None:
        self.assertIsNone(prices_mod.calculate_average_price([]))
        self.assertEqual(
            prices_mod.calculate_average_price(
                [{"price": 1.0}, {"price": 1.25}, {"price": 1.5}]
            ),
            1.25,
        )
        self.assertEqual(
            prices_mod.calculate_average_price([{"price": 1.0}, {"price": 2.0}, {"price": 2.0}]),
            1.6667,
        )

    def test_classify_price_level_boundaries_and_edge_cases(self) -> None:
        self.assertIsNone(prices_mod.classify_price_level(None, 1.0))
        self.assertIsNone(prices_mod.classify_price_level(1.0, None))
        self.assertIsNone(prices_mod.classify_price_level(None, None))

        # Exact Tibber-aligned ratio boundaries against avg = 1.0
        self.assertEqual(prices_mod.classify_price_level(0.60, 1.0), "very_cheap")
        self.assertEqual(prices_mod.classify_price_level(0.6001, 1.0), "cheap")
        self.assertEqual(prices_mod.classify_price_level(0.90, 1.0), "cheap")
        self.assertEqual(prices_mod.classify_price_level(0.9001, 1.0), "normal")
        self.assertEqual(prices_mod.classify_price_level(1.1499, 1.0), "normal")
        self.assertEqual(prices_mod.classify_price_level(1.15, 1.0), "expensive")
        self.assertEqual(prices_mod.classify_price_level(1.3999, 1.0), "expensive")
        self.assertEqual(prices_mod.classify_price_level(1.40, 1.0), "very_expensive")

        # Zero / negative prices and non-positive reference averages
        for avg in (1.0, 0.0, -0.5):
            self.assertEqual(prices_mod.classify_price_level(0.0, avg), "very_cheap")
            self.assertEqual(prices_mod.classify_price_level(-0.25, avg), "very_cheap")
        self.assertEqual(prices_mod.classify_price_level(0.10, 0.0), "very_expensive")
        self.assertEqual(prices_mod.classify_price_level(0.10, -0.5), "very_expensive")

    def test_parse_spot_prices_annotates_distinct_day_levels(self) -> None:
        payload = {
            "data": {
                "0": {"localtime": "2026-11-29 00:00", "price": 50000},   # 0.50 -> very_cheap
                "1": {"localtime": "2026-11-29 01:00", "price": 80000},   # 0.80 -> cheap
                "2": {"localtime": "2026-11-29 02:00", "price": 100000},  # 1.00 -> normal
                "3": {"localtime": "2026-11-29 03:00", "price": 120000},  # 1.20 -> expensive
                "4": {"localtime": "2026-11-29 04:00", "price": 150000},  # 1.50 -> very_expensive
            }
        }
        # Avg = (0.5 + 0.8 + 1.0 + 1.2 + 1.5) / 5 = 1.0
        now_local = datetime(2026, 11, 29, 2, 10, tzinfo=STOCKHOLM)
        current, today, _, _ = prices_mod.parse_spot_prices(payload, now_local)
        self.assertEqual(current, 1.0)
        self.assertEqual(
            [entry["level"] for entry in today],
            ["very_cheap", "cheap", "normal", "expensive", "very_expensive"],
        )

    def test_prices_coordinator_handles_missing_current_hour_and_non_positive_avg(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.get_monthly_cost.return_value = {}
        coord = prices_mod.GreenelyPricesCoordinator(hass, api, "123")
        fixed_now = datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM)

        # Missing current hour -> current_price is None, reference_average populated, price_level & ratio None
        api.get_spot_price.return_value = {
            "data": {"0": {"localtime": "2026-11-29 09:00", "price": 100000}}
        }
        with patch.object(prices_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord.async_refresh())
        self.assertIsNone(data.current_price)
        self.assertEqual(data.reference_average, 1.0)
        self.assertIsNone(data.price_level)
        self.assertIsNone(data.price_ratio)

        # Non-positive reference average with positive current hour -> very_expensive, price_ratio None
        api.get_spot_price.return_value = {
            "data": {
                "0": {"localtime": "2026-11-29 09:00", "price": -50000},  # -0.5
                "1": {"localtime": "2026-11-29 10:00", "price": 10000},   # 0.1
            }
        }
        with patch.object(prices_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord.async_refresh())
        self.assertEqual(data.current_price, 0.1)
        self.assertEqual(data.reference_average, -0.2)
        self.assertEqual(data.price_level, "very_expensive")
        self.assertIsNone(data.price_ratio)


if __name__ == "__main__":
    unittest.main()

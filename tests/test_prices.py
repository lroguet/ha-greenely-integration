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
                {"date": "2026-11-29", "time": "10:00", "price": 1.25},
                {"date": "2026-11-29", "time": "11:00", "price": 1.5},
            ],
        )
        self.assertEqual(
            tomorrow, [{"date": "2026-11-30", "time": "00:00", "price": 0.8}]
        )
        self.assertEqual(
            yesterday, [{"date": "2026-11-28", "time": "23:00", "price": 0.9}]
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


if __name__ == "__main__":
    unittest.main()

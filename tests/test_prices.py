"""Tests for GreenelyPricesCoordinator and spot-price parsing helpers."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import importlib
from typing import Any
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
coord_mod = importlib.import_module("custom_components.greenely_energy.coordinator")
prices_mod = importlib.import_module("custom_components.greenely_energy.prices")


def _make_day_spot_payload(
    day: date,
    *,
    hours: int = 24,
    base_price: int = 100000,
    step: int = 0,
    key_offset: int = 0,
    overrides: dict[int, int] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build hourly Greenely spot-price items for tests."""
    items: dict[str, dict[str, Any]] = {}
    day_str = day.strftime("%Y-%m-%d")
    for hour in range(hours):
        price = (
            overrides[hour]
            if overrides and hour in overrides
            else base_price + hour * step
        )
        items[str(key_offset + hour)] = {
            "localtime": f"{day_str} {hour:02d}:00",
            "price": price,
        }
    return items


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
            "data": _make_day_spot_payload(
                date(2026, 11, 29),
                base_price=100000,
                overrides={10: 125000, 11: 150000},
            )
        }
        api.get_monthly_cost.return_value = {
            "0": {"cost": 12000000},
            "1": {"cost": 5500000},
            "2": {"cost": None},
        }
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        fixed_now = datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM)

        with patch.object(coord_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord.async_refresh())

        api.get_spot_price.assert_called_once_with(date(2026, 11, 29))
        api.get_monthly_cost.assert_called_once_with(date(2026, 11, 29))
        self.assertEqual(data.current_price, 1.25)
        self.assertEqual(data.current_month, 175)
        self.assertEqual(len(data.current_day), 24)
        self.assertEqual(data.reference_average, 1.0312)
        self.assertEqual(data.price_ratio, 1.2122)
        self.assertEqual(data.price_level, "expensive")

        # 1 hour later (< 13:00): spot prices skipped (0 calls), monthly cost fetched;
        # if monthly cost endpoint fails, previous value is retained
        api.get_spot_price.reset_mock()
        api.get_monthly_cost.reset_mock()
        api.get_monthly_cost.return_value = None
        later_morning = fixed_now + timedelta(hours=1)
        with patch.object(coord_mod.dt_util, "now", return_value=later_morning):
            data2 = asyncio.run(coord.async_refresh())
        api.get_spot_price.assert_not_called()
        api.get_monthly_cost.assert_called_once_with(date(2026, 11, 29))
        self.assertEqual(data2.current_month, 175)
        self.assertEqual(data2.current_price, 1.5)

        # Spot price endpoint fails on a fresh coordinator with no cache -> UpdateFailed
        fresh_coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        api.get_spot_price.return_value = None
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(fresh_coord._async_update_data())

        # Auth error raises ConfigEntryAuthFailed
        api.ensure_auth.side_effect = api_mod.GreenelyAuthError("expired")
        with self.assertRaises(ConfigEntryAuthFailed):
            asyncio.run(coord._async_update_data())

    def test_compute_next_prices_update_interval(self) -> None:
        # Missing current_day -> 15m retry regardless of time
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 9, 0, tzinfo=STOCKHOLM),
                has_current_day=False,
                has_next_day=False,
            ),
            timedelta(minutes=15),
        )
        # Morning >1h before 13:00 -> 1h
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM),
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(hours=1),
        )
        # Morning within 1h of 13:00 -> wakes shortly after 13:00:05
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 12, 20, tzinfo=STOCKHOLM),
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(minutes=40, seconds=5),
        )
        # Afternoon >= 13:00 without next_day -> 15m retries
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 13, 15, tzinfo=STOCKHOLM),
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(minutes=15),
        )
        # Afternoon >= 13:00 once next_day is published -> 1h
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 13, 30, tzinfo=STOCKHOLM),
                has_current_day=True,
                has_next_day=True,
            ),
            timedelta(hours=1),
        )

    def test_rollover_prices_data_and_hour_boundary_listener(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.get_spot_price.return_value = {
            "data": {
                "0": {"localtime": "2026-11-29 10:00", "price": 100000},
                "1": {"localtime": "2026-11-29 11:00", "price": 140000},
                "2": {"localtime": "2026-11-30 00:00", "price": 60000},
            }
        }
        api.get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        listener_calls: list[int] = []
        coord.async_add_listener(lambda: listener_calls.append(1))
        unsub = coord.async_register_hour_boundary_listener()
        self.assertEqual(len(hass._time_change_listeners), 1)
        self.assertEqual(
            hass._time_change_listeners[0][1],
            {"hour": None, "minute": 0, "second": 1},
        )

        # Initial fetch at 10:15
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.data.current_price, 1.0)
        api.get_spot_price.reset_mock()
        api.get_monthly_cost.reset_mock()

        # At 11:00:01 -> local rollover updates price/level with 0 API calls
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 11, 0, 1, tzinfo=STOCKHOLM),
        ):
            coord._handle_hour_boundary(datetime(2026, 11, 29, 11, 0, 1, tzinfo=STOCKHOLM))
        api.get_spot_price.assert_not_called()
        api.get_monthly_cost.assert_not_called()
        self.assertEqual(coord.data.current_price, 1.4)
        # Avg of [1.0, 1.4] is 1.2 -> 1.4 / 1.2 = 1.1667 (>= 1.15 -> expensive)
        self.assertEqual(coord.data.price_level, "expensive")
        self.assertEqual(len(listener_calls), 1)

        # At midnight 00:00:01 -> rotates next_day -> current_day -> previous_day
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 30, 0, 0, 1, tzinfo=STOCKHOLM),
        ):
            coord._handle_hour_boundary(datetime(2026, 11, 30, 0, 0, 1, tzinfo=STOCKHOLM))
        self.assertEqual(coord.data.current_price, 0.6)
        self.assertEqual(coord.data.current_day[0]["date"], "2026-11-30")
        self.assertEqual(coord.data.previous_day[0]["date"], "2026-11-29")
        self.assertEqual(coord.data.next_day, [])

        # Missing next day after midnight sets needs_refresh=True
        rolled_stale, needs_refresh = prices_mod.rollover_prices_data(
            coord.data,
            datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM),
        )
        self.assertTrue(needs_refresh)
        self.assertEqual(rolled_stale.current_day, [])
        self.assertEqual(rolled_stale.previous_day[0]["date"], "2026-11-30")

        unsub()
        self.assertEqual(len(hass._time_change_listeners), 0)

    def test_prices_coordinator_day_ahead_retries_skip_monthly_cost_until_hourly(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        today_payload = _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        tomorrow_payload = _make_day_spot_payload(
            date(2026, 11, 30), base_price=80000, key_offset=100
        )
        api.get_spot_price.return_value = {"data": today_payload}
        api.get_monthly_cost.return_value = {"0": {"cost": 10000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        # 13:05 initial fetch: calls both spot_price and monthly_cost; next_day missing -> 15m
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 5, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=15))
        self.assertEqual(api.get_spot_price.call_count, 1)
        self.assertEqual(api.get_monthly_cost.call_count, 1)

        # 13:20 retry (15m later): polls spot_price (now returns full next_day), SKIPS monthly_cost!
        api.get_spot_price.return_value = {"data": {**today_payload, **tomorrow_payload}}
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
        ):
            data2 = asyncio.run(coord.async_refresh())
        self.assertEqual(api.get_spot_price.call_count, 2)
        self.assertEqual(api.get_monthly_cost.call_count, 1)
        self.assertEqual(data2.current_month, 100)
        self.assertEqual(coord.update_interval, timedelta(hours=1))

        # 14:20 (1h later, full next_day already cached): SKIPS spot_price, refreshes monthly_cost!
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 14, 20, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(api.get_spot_price.call_count, 2)
        self.assertEqual(api.get_monthly_cost.call_count, 2)

        # Auth failure raised from get_spot_price raises ConfigEntryAuthFailed
        api.get_spot_price.side_effect = api_mod.GreenelyAuthError("invalid creds")
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 30, 0, 5, tzinfo=STOCKHOLM),
            ),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            asyncio.run(coord._async_update_data())

    def test_prices_coordinator_retains_cached_today_on_day_ahead_failure(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.get_spot_price.return_value = {
            "data": _make_day_spot_payload(
                date(2026, 11, 29),
                base_price=100000,
                overrides={13: 160000},
            )
        }
        api.get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())

        # Day-ahead check at 13:05 returns None -> keeps cached today and retries in 15m
        api.get_spot_price.return_value = None
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 5, tzinfo=STOCKHOLM),
        ):
            data_none = asyncio.run(coord.async_refresh())
        self.assertEqual(data_none.current_price, 1.6)
        self.assertEqual(len(data_none.current_day), 24)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

        # ConnectionError on 13:20 retry -> also keeps cached today and keeps 15m interval
        api.get_spot_price.side_effect = api_mod.GreenelyConnectionError("503")
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
        ):
            data_err = asyncio.run(coord.async_refresh())
        self.assertEqual(data_err.current_price, 1.6)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

    def test_prices_coordinator_retries_on_partial_day_ahead_schedule(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        today_payload = _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        partial_tomorrow = _make_day_spot_payload(
            date(2026, 11, 30), hours=6, base_price=80000, key_offset=100
        )
        full_tomorrow_dst = _make_day_spot_payload(
            date(2026, 11, 30), hours=23, base_price=80000, key_offset=200
        )
        api.get_spot_price.return_value = {"data": {**today_payload, **partial_tomorrow}}
        api.get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        # 13:05 gets partial (6h) tomorrow -> keeps 15m retry interval!
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 5, tzinfo=STOCKHOLM),
        ):
            data1 = asyncio.run(coord.async_refresh())
        self.assertEqual(len(data1.next_day), 6)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

        # 13:20 gets full (>= 23h) tomorrow -> switches back to 1h and skips later fetches
        api.get_spot_price.return_value = {
            "data": {**today_payload, **full_tomorrow_dst}
        }
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
        ):
            data2 = asyncio.run(coord.async_refresh())
        self.assertEqual(len(data2.next_day), 23)
        self.assertEqual(coord.update_interval, timedelta(hours=1))
        self.assertEqual(api.get_spot_price.call_count, 2)

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 14, 20, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(api.get_spot_price.call_count, 2)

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
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        fixed_now = datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM)

        # Missing current hour -> current_price is None, reference_average populated, price_level & ratio None
        api.get_spot_price.return_value = {
            "data": {"0": {"localtime": "2026-11-29 09:00", "price": 100000}}
        }
        with patch.object(coord_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord.async_refresh())
        self.assertIsNone(data.current_price)
        self.assertEqual(data.reference_average, 1.0)
        self.assertIsNone(data.price_level)
        self.assertIsNone(data.price_ratio)

        # Non-positive reference average with positive current hour -> very_expensive, price_ratio None
        coord2 = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        api.get_spot_price.return_value = {
            "data": {
                "0": {"localtime": "2026-11-29 09:00", "price": -50000},  # -0.5
                "1": {"localtime": "2026-11-29 10:00", "price": 10000},   # 0.1
            }
        }
        with patch.object(coord_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord2.async_refresh())
        self.assertEqual(data.current_price, 0.1)
        self.assertEqual(data.reference_average, -0.2)
        self.assertEqual(data.price_level, "very_expensive")
        self.assertIsNone(data.price_ratio)


if __name__ == "__main__":
    unittest.main()

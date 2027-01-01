"""Tests for GreenelyPricesCoordinator and spot-price parsing helpers."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
import importlib
from typing import Any
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from tests.common import HELSINKI, STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import HELSINKI, STOCKHOLM, install_ha_stubs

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
    include_quarters: bool = False,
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
        item: dict[str, Any] = {
            "localtime": f"{day_str} {hour:02d}:00",
            "price": price,
        }
        if include_quarters:
            item["quarters_prices"] = {
                "quarter1": price - 2000,
                "quarter2": price - 1000,
                "quarter3": price + 1000,
                "quarter4": price + 2000,
            }
        items[str(key_offset + hour)] = item
    return items


def _make_epoch_day_spot_payload(
    day: date,
    *,
    tz: Any = STOCKHOLM,
    base_price: int = 100000,
    step: int = 1000,
    include_quarters: bool = True,
) -> dict[str, dict[str, Any]]:
    """Build Greenely spot-price items keyed by UTC Unix epoch across a local day (DST-aware)."""
    start_local = datetime(day.year, day.month, day.day, 0, 0, tzinfo=tz)
    next_local = datetime(
        (day + timedelta(days=1)).year,
        (day + timedelta(days=1)).month,
        (day + timedelta(days=1)).day,
        0,
        0,
        tzinfo=tz,
    )
    start_utc = start_local.astimezone(UTC)
    end_utc = next_local.astimezone(UTC)
    items: dict[str, dict[str, Any]] = {}
    cur_utc = start_utc
    idx = 0
    while cur_utc < end_utc:
        local_dt = cur_utc.astimezone(tz)
        price = base_price + idx * step
        item: dict[str, Any] = {
            "localtime": local_dt.strftime("%Y-%m-%d %H:%M"),
            "price": price,
        }
        if include_quarters:
            item["quarters_prices"] = {
                "quarter1": price + 100,
                "quarter2": price + 200,
                "quarter3": price + 300,
                "quarter4": price + 400,
            }
        items[str(int(cur_utc.timestamp()))] = item
        cur_utc += timedelta(hours=1)
        idx += 1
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
        parsed = prices_mod.parse_spot_prices_data(payload, now_local)
        self.assertEqual(parsed.current_price, 1.25)
        self.assertEqual(
            parsed.current_day,
            [
                {"date": "2026-11-29", "time": "10:00", "price": 1.25, "level": "normal"},
                {"date": "2026-11-29", "time": "11:00", "price": 1.5, "level": "normal"},
            ],
        )
        self.assertEqual(
            parsed.next_day,
            [{"date": "2026-11-30", "time": "00:00", "price": 0.8, "level": "normal"}],
        )
        self.assertEqual(
            parsed.previous_day,
            [{"date": "2026-11-28", "time": "23:00", "price": 0.9, "level": "normal"}],
        )

    def test_prices_coordinator_updates_and_retains_month_on_partial_failure(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        api.async_get_spot_price.return_value = {
            "data": _make_day_spot_payload(
                date(2026, 11, 29),
                base_price=100000,
                overrides={10: 125000, 11: 150000},
            )
        }
        api.async_get_monthly_cost.return_value = {
            "0": {"cost": 12000000},
            "1": {"cost": 5500000},
            "2": {"cost": None},
        }
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        fixed_now = datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM)

        with patch.object(coord_mod.dt_util, "now", return_value=fixed_now):
            data = asyncio.run(coord.async_refresh())

        api.async_get_spot_price.assert_called_once_with(date(2026, 11, 29))
        api.async_get_monthly_cost.assert_called_once_with(date(2026, 11, 29))
        self.assertEqual(data.current_price, 1.25)
        self.assertEqual(data.current_month, 175)
        self.assertEqual(len(data.current_day), 24)
        self.assertEqual(data.reference_average, 1.0312)
        self.assertEqual(data.price_ratio, 1.2122)
        self.assertEqual(data.price_level, "expensive")

        # 1 hour later (< 13:00): spot prices skipped (0 calls), monthly cost fetched;
        # if monthly cost endpoint fails, previous value is retained
        api.async_get_spot_price.reset_mock()
        api.async_get_monthly_cost.reset_mock()
        api.async_get_monthly_cost.return_value = None
        later_morning = fixed_now + timedelta(hours=1)
        with patch.object(coord_mod.dt_util, "now", return_value=later_morning):
            data2 = asyncio.run(coord.async_refresh())
        api.async_get_spot_price.assert_not_called()
        api.async_get_monthly_cost.assert_called_once_with(date(2026, 11, 29))
        self.assertEqual(data2.current_month, 175)
        self.assertEqual(data2.current_price, 1.5)

        # Spot price endpoint fails on a fresh coordinator with no cache -> UpdateFailed
        fresh_coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        api.async_get_spot_price.return_value = None
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(fresh_coord._async_update_data())

        # Auth error raises ConfigEntryAuthFailed (via API call, not eager ensure_auth)
        api.async_get_spot_price.side_effect = api_mod.GreenelyAuthError("expired")
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 30, 0, 5, tzinfo=STOCKHOLM),
            ),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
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

    def test_rollover_prices_data_and_price_boundary_listener(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        api.async_get_spot_price.return_value = {
            "data": {
                "0": {
                    "localtime": "2026-11-29 10:00",
                    "price": 100000,
                    "quarters_prices": {
                        "quarter1": 90000,
                        "quarter2": 100000,
                        "quarter3": 110000,
                        "quarter4": 120000,
                    },
                },
                "1": {
                    "localtime": "2026-11-29 11:00",
                    "price": 140000,
                    "quarters_prices": {
                        "quarter1": 130000,
                        "quarter2": 140000,
                        "quarter3": 150000,
                        "quarter4": 160000,
                    },
                },
                "2": {
                    "localtime": "2026-11-30 00:00",
                    "price": 60000,
                    "quarters_prices": {
                        "quarter1": 55000,
                        "quarter2": 60000,
                        "quarter3": 65000,
                        "quarter4": 70000,
                    },
                },
            }
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        # Safe no-op when data is None
        coord._handle_price_boundary(datetime(2026, 11, 29, 10, 0, 1, tzinfo=STOCKHOLM))

        listener_calls: list[int] = []
        coord.async_add_listener(lambda: listener_calls.append(1))
        unsub = coord.async_register_price_boundary_listener()
        self.assertEqual(len(hass._time_change_listeners), 1)
        self.assertEqual(
            hass._time_change_listeners[0][1],
            {"hour": None, "minute": (0, 15, 30, 45), "second": 1},
        )

        # Initial fetch at 10:05
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 10, 5, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.data.current_price, 1.0)
        self.assertEqual(coord.data.quarter_hourly_current_price, 0.9)
        api.async_get_spot_price.reset_mock()
        api.async_get_monthly_cost.reset_mock()

        # At 10:15:01, 10:30:01, 10:45:01 -> quarter-hourly advances with 0 API calls; hourly stays 1.0
        for minute, expected_q in ((15, 1.0), (30, 1.1), (45, 1.2)):
            boundary_dt = datetime(2026, 11, 29, 10, minute, 1, tzinfo=STOCKHOLM)
            with patch.object(coord_mod.dt_util, "now", return_value=boundary_dt):
                coord._handle_price_boundary(boundary_dt)
            api.async_get_spot_price.assert_not_called()
            api.async_get_monthly_cost.assert_not_called()
            self.assertEqual(coord.data.current_price, 1.0)
            self.assertEqual(coord.data.quarter_hourly_current_price, expected_q)
        self.assertEqual(len(listener_calls), 3)

        # At 11:00:01 -> local rollover updates both hourly & quarter-hourly with 0 API calls
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 11, 0, 1, tzinfo=STOCKHOLM),
        ):
            coord._handle_price_boundary(datetime(2026, 11, 29, 11, 0, 1, tzinfo=STOCKHOLM))
        api.async_get_spot_price.assert_not_called()
        api.async_get_monthly_cost.assert_not_called()
        self.assertEqual(coord.data.current_price, 1.4)
        self.assertEqual(coord.data.quarter_hourly_current_price, 1.3)
        # Avg of [1.0, 1.4] is 1.2 -> 1.4 / 1.2 = 1.1667 (>= 1.15 -> expensive)
        self.assertEqual(coord.data.price_level, "expensive")
        self.assertEqual(len(listener_calls), 4)

        # At midnight 00:00:01 -> rotates next_day -> current_day -> previous_day for both
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 30, 0, 0, 1, tzinfo=STOCKHOLM),
        ):
            coord._handle_price_boundary(datetime(2026, 11, 30, 0, 0, 1, tzinfo=STOCKHOLM))
        self.assertEqual(coord.data.current_price, 0.6)
        self.assertEqual(coord.data.quarter_hourly_current_price, 0.55)
        self.assertEqual(coord.data.current_day[0]["date"], "2026-11-30")
        self.assertEqual(coord.data.previous_day[0]["date"], "2026-11-29")
        self.assertEqual(coord.data.next_day, [])
        self.assertEqual(coord.data.quarter_hourly_current_day[0]["date"], "2026-11-30")
        self.assertEqual(coord.data.quarter_hourly_previous_day[0]["date"], "2026-11-29")
        self.assertEqual(coord.data.quarter_hourly_next_day, [])

        # Missing next day after midnight sets needs_refresh=True, schedules refresh once,
        # and does NOT emit a transient unknown state via async_update_listeners()
        calls_before_midnight = len(listener_calls)
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM),
            ),
            patch.object(hass, "async_create_task") as create_task_mock,
            patch.object(
                coord, "async_request_refresh", new=MagicMock(return_value="coro")
            ),
        ):
            coord._handle_price_boundary(datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM))
        create_task_mock.assert_called_once_with("coro")
        self.assertEqual(len(listener_calls), calls_before_midnight)
        self.assertEqual(coord.data.current_day, [])
        self.assertEqual(coord.data.quarter_hourly_current_day, [])
        self.assertEqual(coord.data.previous_day[0]["date"], "2026-11-30")
        self.assertEqual(coord.data.quarter_hourly_previous_day[0]["date"], "2026-11-30")

        # When config_entry provides async_create_background_task, boundary refresh uses it
        bg_entry = MagicMock()
        bg_entry.async_create_background_task = MagicMock()
        bg_coord = coord_mod.GreenelyPricesCoordinator(
            hass, api, "123", config_entry=bg_entry
        )
        bg_coord.data = prices_mod.GreenelyPricesData(
            current_price=0.6,
            current_day=[{"date": "2026-11-30", "time": "23:00", "price": 0.6}],
        )
        bg_listeners: list[int] = []
        bg_coord.async_add_listener(lambda: bg_listeners.append(1))
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM),
            ),
            patch.object(
                bg_coord,
                "async_request_refresh",
                new=MagicMock(return_value="bg_coro"),
            ),
        ):
            bg_coord._handle_price_boundary(
                datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM)
            )
        bg_entry.async_create_background_task.assert_called_once_with(
            hass, "bg_coro", f"{bg_coord.name}_boundary_refresh"
        )
        self.assertEqual(bg_listeners, [])

        # Subsequent boundaries while current_day is already empty or during an outage
        # must NOT schedule duplicate refreshes (coordinator's own 15m timer handles retries)
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 12, 1, 0, 15, 1, tzinfo=STOCKHOLM),
            ),
            patch.object(hass, "async_create_task") as create_task_mock_2,
        ):
            coord._handle_price_boundary(
                datetime(2026, 12, 1, 0, 15, 1, tzinfo=STOCKHOLM)
            )
        create_task_mock_2.assert_not_called()

        # When last_update_success is False (outage retry timer active), _handle_price_boundary
        # returns immediately without mutating data, notifying listeners, or scheduling refresh
        outage_data = prices_mod.GreenelyPricesData(
            current_price=0.6,
            current_day=[{"date": "2026-11-30", "time": "23:00", "price": 0.6}],
        )
        coord.data = outage_data
        coord.last_update_success = False
        calls_before_outage = len(listener_calls)
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM),
            ),
            patch.object(hass, "async_create_task") as create_task_mock_3,
        ):
            coord._handle_price_boundary(datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM))
        create_task_mock_3.assert_not_called()
        self.assertIs(coord.data, outage_data)
        self.assertEqual(len(listener_calls), calls_before_outage)

        unsub()
        self.assertEqual(len(hass._time_change_listeners), 0)

    def test_prices_coordinator_day_ahead_retries_skip_monthly_cost_until_hourly(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        today_payload = _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        tomorrow_payload = _make_day_spot_payload(
            date(2026, 11, 30), base_price=80000, key_offset=100
        )
        api.async_get_spot_price.return_value = {"data": today_payload}
        api.async_get_monthly_cost.return_value = {"0": {"cost": 10000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        # 13:05 initial fetch: calls both spot_price and monthly_cost; next_day missing -> 15m
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 5, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=15))
        self.assertEqual(api.async_get_spot_price.call_count, 1)
        self.assertEqual(api.async_get_monthly_cost.call_count, 1)

        # 13:20 retry (15m later): polls spot_price (now returns full next_day), SKIPS monthly_cost!
        api.async_get_spot_price.return_value = {"data": {**today_payload, **tomorrow_payload}}
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
        ):
            data2 = asyncio.run(coord.async_refresh())
        self.assertEqual(api.async_get_spot_price.call_count, 2)
        self.assertEqual(api.async_get_monthly_cost.call_count, 1)
        self.assertEqual(data2.current_month, 100)
        self.assertEqual(coord.update_interval, timedelta(hours=1))

        # 14:20 (1h later, full next_day already cached): SKIPS spot_price, refreshes monthly_cost!
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 14, 20, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(api.async_get_spot_price.call_count, 2)
        self.assertEqual(api.async_get_monthly_cost.call_count, 2)

        # Auth failure raised from get_spot_price raises ConfigEntryAuthFailed
        api.async_get_spot_price.side_effect = api_mod.GreenelyAuthError("invalid creds")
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
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        api.async_get_spot_price.return_value = {
            "data": _make_day_spot_payload(
                date(2026, 11, 29),
                base_price=100000,
                overrides={13: 160000},
                include_quarters=True,
            )
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())

        # Day-ahead check at 13:05 returns None -> keeps cached today (hourly & quarter-hourly) and retries in 15m
        api.async_get_spot_price.return_value = None
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
        ):
            data_none = asyncio.run(coord.async_refresh())
        self.assertEqual(data_none.current_price, 1.6)
        self.assertEqual(data_none.quarter_hourly_current_price, 1.59)
        self.assertEqual(len(data_none.current_day), 24)
        self.assertEqual(len(data_none.quarter_hourly_current_day), 96)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

        # ConnectionError on 13:35 retry -> also keeps cached today and keeps 15m interval
        api.async_get_spot_price.side_effect = api_mod.GreenelyConnectionError("503")
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 35, tzinfo=STOCKHOLM),
        ):
            data_err = asyncio.run(coord.async_refresh())
        self.assertEqual(data_err.current_price, 1.6)
        self.assertEqual(data_err.quarter_hourly_current_price, 1.61)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

    def test_prices_coordinator_retries_on_partial_day_ahead_schedule(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        today_payload = _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        partial_tomorrow = _make_day_spot_payload(
            date(2026, 11, 30), hours=6, base_price=80000, key_offset=100
        )
        full_tomorrow_dst = _make_day_spot_payload(
            date(2026, 11, 30), hours=23, base_price=80000, key_offset=200
        )
        api.async_get_spot_price.return_value = {"data": {**today_payload, **partial_tomorrow}}
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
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

        # 13:20 gets 23h for a normal 24h day (Nov 30) -> still partial, keeps 15m retry!
        api.async_get_spot_price.return_value = {
            "data": {**today_payload, **full_tomorrow_dst}
        }
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
        ):
            data_23h = asyncio.run(coord.async_refresh())
        self.assertEqual(len(data_23h.next_day), 23)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

        # 13:35 gets full 24h tomorrow -> switches back to 1h and skips later fetches
        full_tomorrow_24h = _make_day_spot_payload(
            date(2026, 11, 30), hours=24, base_price=80000, key_offset=300
        )
        api.async_get_spot_price.return_value = {
            "data": {**today_payload, **full_tomorrow_24h}
        }
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 35, tzinfo=STOCKHOLM),
        ):
            data2 = asyncio.run(coord.async_refresh())
        self.assertEqual(len(data2.next_day), 24)
        self.assertEqual(coord.update_interval, timedelta(hours=1))
        self.assertEqual(api.async_get_spot_price.call_count, 3)

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 14, 35, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(api.async_get_spot_price.call_count, 3)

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
        parsed = prices_mod.parse_spot_prices_data(payload, now_local)
        self.assertEqual(parsed.current_price, 1.0)
        self.assertEqual(
            [entry["level"] for entry in parsed.current_day],
            ["very_cheap", "cheap", "normal", "expensive", "very_expensive"],
        )

    def test_prices_coordinator_handles_missing_current_hour_and_non_positive_avg(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        api.async_get_monthly_cost.return_value = {}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        fixed_now = datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM)

        # Missing current hour -> current_price is None, reference_average populated, price_level & ratio None
        api.async_get_spot_price.return_value = {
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
        api.async_get_spot_price.return_value = {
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

    def test_parse_spot_prices_data_quarter_hourly_and_missing_quarters(self) -> None:
        # Payload with exact Greenely-like values where hourly price != exact mean(q1..q4)
        payload = {
            "data": {
                "1796338800": {
                    "quarters_prices": {
                        "quarter1": 301521,
                        "quarter2": 304483,
                        "quarter3": 266873,
                        "quarter4": 253480,
                    },
                    "localtime": "2026-12-04 00:00",
                    "price": 281590,
                },
                "1796342400": {
                    "quarters_prices": None,
                    "localtime": "2026-12-04 01:00",
                    "price": 200000,
                },
                "1796346000": {
                    "quarters_prices": {
                        "quarter1": 100000,
                        "quarter2": None,
                        "quarter3": "bad",
                        # quarter4 omitted
                    },
                    "localtime": "2026-12-04 02:00",
                    "price": 150000,
                },
            }
        }
        now_local = datetime(2026, 12, 4, 0, 35, tzinfo=STOCKHOLM)
        data = prices_mod.parse_spot_prices_data(payload, now_local, current_month=42)
        self.assertEqual(data.current_month, 42)
        # Hourly uses server price directly (2.8159), not re-averaged quarters
        self.assertEqual(data.current_price, 2.8159)
        self.assertEqual(len(data.current_day), 3)
        # Quarter-hourly emits 4 + 0 + 1 = 5 valid quarters; active is 00:30 (quarter3)
        self.assertEqual(data.quarter_hourly_current_price, 2.6687)
        self.assertEqual(
            [(p["time"], p["price"]) for p in data.quarter_hourly_current_day],
            [
                ("00:00", 3.0152),
                ("00:15", 3.0448),
                ("00:30", 2.6687),
                ("00:45", 2.5348),
                ("02:00", 1.0),
            ],
        )
        self.assertEqual(len(data.quarter_hourly_slots_current_day), 5)
        self.assertEqual(
            data.quarter_hourly_slots_current_day[2].start,
            datetime(2026, 12, 4, 0, 30, tzinfo=STOCKHOLM),
        )
        self.assertEqual(
            data.quarter_hourly_slots_current_day[2].end,
            datetime(2026, 12, 4, 0, 45, tzinfo=STOCKHOLM),
        )

        # When no quarters_prices exist at all, quarter-hourly fields stay empty/None
        no_quarters = prices_mod.parse_spot_prices_data(
            {"data": {"0": {"localtime": "2026-12-04 00:00", "price": 100000}}},
            now_local,
        )
        self.assertEqual(no_quarters.current_price, 1.0)
        self.assertIsNone(no_quarters.quarter_hourly_current_price)
        self.assertEqual(no_quarters.quarter_hourly_current_day, [])
        self.assertIsNone(no_quarters.quarter_hourly_price_level)
        self.assertIsNone(no_quarters.quarter_hourly_reference_average)
        self.assertIsNone(no_quarters.quarter_hourly_price_ratio)

    def test_parse_spot_prices_data_dst_spring_and_fall(self) -> None:
        # Spring forward: 2026-03-29 (23h / 92 quarters, skips 02:00)
        spring_day = date(2026, 3, 29)
        spring_payload = {"data": _make_epoch_day_spot_payload(spring_day)}
        spring_now = datetime(2026, 3, 29, 3, 20, tzinfo=STOCKHOLM)
        spring_data = prices_mod.parse_spot_prices_data(spring_payload, spring_now)
        self.assertEqual(len(spring_data.current_day), 23)
        self.assertEqual(len(spring_data.quarter_hourly_current_day), 92)
        self.assertEqual(len(spring_data.hourly_slots_current_day), 23)
        self.assertEqual(len(spring_data.quarter_hourly_slots_current_day), 92)
        # Slot at index 1 is 01:00 (+01:00 -> +01:00? ends at 03:00+02:00)
        self.assertEqual(
            spring_data.hourly_slots_current_day[1].start.isoformat(),
            "2026-03-29T01:00:00+01:00",
        )
        self.assertEqual(
            spring_data.hourly_slots_current_day[2].start.isoformat(),
            "2026-03-29T03:00:00+02:00",
        )

        # Fall back: 2026-10-25 (25h / 100 quarters, two 02:00 hours with distinct prices)
        fall_day = date(2026, 10, 25)
        fall_payload = {"data": _make_epoch_day_spot_payload(fall_day, step=10000)}
        # First 02:xx hour (fold=0, CEST +02:00) is idx=2 -> price 120000, q2=120200
        now_fold0 = datetime(2026, 10, 25, 2, 20, fold=0, tzinfo=STOCKHOLM)
        data_fold0 = prices_mod.parse_spot_prices_data(fall_payload, now_fold0)
        self.assertEqual(len(data_fold0.current_day), 25)
        self.assertEqual(len(data_fold0.quarter_hourly_current_day), 100)
        self.assertEqual(data_fold0.current_price, 1.2)
        self.assertEqual(data_fold0.quarter_hourly_current_price, 1.202)
        self.assertEqual(
            data_fold0.hourly_slots_current_day[2].start.isoformat(),
            "2026-10-25T02:00:00+02:00",
        )
        self.assertEqual(
            data_fold0.hourly_slots_current_day[3].start.isoformat(),
            "2026-10-25T02:00:00+01:00",
        )

        # Second 02:xx hour (fold=1, CET +01:00) is idx=3 -> price 130000, q2=130200
        now_fold1 = datetime(2026, 10, 25, 2, 20, fold=1, tzinfo=STOCKHOLM)
        data_fold1 = prices_mod.parse_spot_prices_data(fall_payload, now_fold1)
        self.assertEqual(data_fold1.current_price, 1.3)
        self.assertEqual(data_fold1.quarter_hourly_current_price, 1.302)

        # Rollover from fold=0 to fold=1 selects the second 02:00 slot unambiguously
        rolled_fold1, needs_refresh = prices_mod.rollover_prices_data(
            data_fold0, datetime(2026, 10, 25, 2, 15, 1, fold=1, tzinfo=STOCKHOLM)
        )
        self.assertFalse(needs_refresh)
        self.assertEqual(rolled_fold1.current_price, 1.3)
        self.assertEqual(rolled_fold1.quarter_hourly_current_price, 1.302)

    def test_rollover_prices_data_quarter_hours_and_fallback_without_slots(self) -> None:
        today = date(2026, 12, 4)
        tomorrow = date(2026, 12, 5)
        payload = {
            "data": {
                **_make_epoch_day_spot_payload(today, base_price=100000, step=10000),
                **_make_epoch_day_spot_payload(tomorrow, base_price=200000, step=10000),
            }
        }
        data = prices_mod.parse_spot_prices_data(
            payload, datetime(2026, 12, 4, 10, 0, 1, tzinfo=STOCKHOLM)
        )
        # At 10:00 -> idx 10: price=2.0, q1=2.001
        self.assertEqual(data.current_price, 2.0)
        self.assertEqual(data.quarter_hourly_current_price, 2.001)

        # Advance through :15, :30, :45 -> hourly stays 2.0, quarter-hourly advances
        for minute, expected_q in ((15, 2.002), (30, 2.003), (45, 2.004)):
            data, needs_refresh = prices_mod.rollover_prices_data(
                data, datetime(2026, 12, 4, 10, minute, 1, tzinfo=STOCKHOLM)
            )
            self.assertFalse(needs_refresh)
            self.assertEqual(data.current_price, 2.0)
            self.assertEqual(data.quarter_hourly_current_price, expected_q)

        # Advance across midnight -> rotates both hourly & quarter-hourly schedules + slots
        midnight_data, needs_refresh = prices_mod.rollover_prices_data(
            data, datetime(2026, 12, 5, 0, 0, 1, tzinfo=STOCKHOLM)
        )
        self.assertFalse(needs_refresh)
        self.assertEqual(midnight_data.current_price, 2.0)
        self.assertEqual(midnight_data.quarter_hourly_current_price, 2.001)
        self.assertEqual(midnight_data.current_day[0]["date"], "2026-12-05")
        self.assertEqual(midnight_data.previous_day[0]["date"], "2026-12-04")
        self.assertEqual(midnight_data.next_day, [])
        self.assertEqual(midnight_data.quarter_hourly_current_day[0]["date"], "2026-12-05")
        self.assertEqual(midnight_data.quarter_hourly_previous_day[0]["date"], "2026-12-04")
        self.assertEqual(midnight_data.quarter_hourly_next_day, [])
        self.assertEqual(len(midnight_data.hourly_slots_current_day), 24)
        self.assertEqual(len(midnight_data.quarter_hourly_slots_current_day), 96)
        self.assertEqual(midnight_data.hourly_slots_next_day, [])
        self.assertEqual(midnight_data.quarter_hourly_slots_next_day, [])

        # Fallback rollover when GreenelyPricesData was constructed manually without *_slots_*
        manual = prices_mod.GreenelyPricesData(
            current_day=[{"date": "2026-12-04", "time": "10:00", "price": 1.0}],
            quarter_hourly_current_day=[
                {"date": "2026-12-04", "time": "10:00", "price": 0.9},
                {"date": "2026-12-04", "time": "10:15", "price": 1.1},
            ],
        )
        rolled_manual, needs_refresh = prices_mod.rollover_prices_data(
            manual, datetime(2026, 12, 4, 10, 29, 0, tzinfo=STOCKHOLM)
        )
        self.assertFalse(needs_refresh)
        self.assertEqual(rolled_manual.current_price, 1.0)
        self.assertEqual(rolled_manual.quarter_hourly_current_price, 1.1)

    def test_parse_spot_prices_defensive_inputs_and_monthly_cost_none(self) -> None:
        self.assertIsNone(prices_mod.calculate_monthly_cost(None))
        self.assertEqual(
            prices_mod.calculate_monthly_cost(
                {
                    "0": {"cost": 15000000},
                    "1": {"cost": "N/A"},
                    "2": {"cost": True},
                    "3": {"cost": None},
                    "4": "not-a-dict",
                }
            ),
            150,
        )
        now_local = datetime(2026, 12, 4, 10, 0, tzinfo=STOCKHOLM)

        # Non-dict data returns empty schedule
        empty_data = prices_mod.parse_spot_prices_data({"data": None}, now_local)
        self.assertIsNone(empty_data.current_price)
        self.assertEqual(empty_data.current_day, [])

        # Skips non-dict items, bad timestamps, and out-of-range dates (including quarters)
        malformed = {
            "data": {
                "bad_item": "not_a_dict",
                "bad_price_bool": {"localtime": "2026-12-04 08:00", "price": True},
                "bad_price_str": {"localtime": "2026-12-04 09:00", "price": "bad"},
                "bad_ts": {"localtime": "not-a-timestamp", "price": 100000},
                "too_old": {
                    "localtime": "2026-12-01 10:00",
                    "price": 100000,
                    "quarters_prices": {"quarter1": 100000},
                },
                "valid": {
                    "localtime": "2026-12-04 10:00",
                    "price": 120000,
                    "quarters_prices": {"quarter1": 110000},
                },
            }
        }
        parsed = prices_mod.parse_spot_prices_data(malformed, now_local)
        self.assertEqual(parsed.current_price, 1.2)
        self.assertEqual(len(parsed.current_day), 1)
        self.assertEqual(parsed.quarter_hourly_current_price, 1.1)

        # Naive now_local fallback also works cleanly
        naive_now = datetime(2026, 12, 4, 10, 0)  # noqa: DTZ001
        parsed_naive = prices_mod.parse_spot_prices_data(malformed, naive_now)
        self.assertEqual(parsed_naive.current_price, 1.2)
        self.assertEqual(parsed_naive.quarter_hourly_current_price, 1.1)

    def test_prices_coordinator_without_quarters_marks_day_complete(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        today_payload = _make_day_spot_payload(
            date(2026, 11, 29), base_price=100000, include_quarters=False
        )
        tomorrow_payload = _make_day_spot_payload(
            date(2026, 11, 30), base_price=90000, key_offset=100, include_quarters=False
        )
        api.async_get_spot_price.return_value = {"data": {**today_payload, **tomorrow_payload}}
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 14, 0, tzinfo=STOCKHOLM),
        ):
            data = asyncio.run(coord.async_refresh())
        self.assertEqual(len(data.current_day), 24)
        self.assertEqual(data.quarter_hourly_current_day, [])
        self.assertIsNone(data.quarter_hourly_current_price)
        self.assertEqual(coord.update_interval, timedelta(hours=1))

    def test_rollover_prices_data_multi_day_gap_avoids_stale_previous_day(self) -> None:
        payload = {
            "data": {
                **_make_epoch_day_spot_payload(date(2026, 12, 2), base_price=80000),
                **_make_epoch_day_spot_payload(date(2026, 12, 3), base_price=100000),
                **_make_epoch_day_spot_payload(date(2026, 12, 4), base_price=120000),
            }
        }
        cached = prices_mod.parse_spot_prices_data(
            payload, datetime(2026, 12, 3, 10, 0, tzinfo=STOCKHOLM)
        )

        # Rollover to Dec 5 (1-day gap past Dec 4): next_day (Dec 4) becomes previous_day
        rolled_dec5, needs_refresh = prices_mod.rollover_prices_data(
            cached, datetime(2026, 12, 5, 0, 5, tzinfo=STOCKHOLM)
        )
        self.assertTrue(needs_refresh)
        self.assertEqual(rolled_dec5.current_day, [])
        self.assertEqual(rolled_dec5.next_day, [])
        self.assertEqual(rolled_dec5.previous_day[0]["date"], "2026-12-04")
        self.assertEqual(rolled_dec5.quarter_hourly_previous_day[0]["date"], "2026-12-04")
        self.assertEqual(
            rolled_dec5.hourly_slots_previous_day[0].start.date(), date(2026, 12, 4)
        )
        self.assertEqual(
            rolled_dec5.quarter_hourly_slots_previous_day[0].start.date(),
            date(2026, 12, 4),
        )

        # Rollover from Dec 5 (previous_day=Dec 4, current_day=[], next_day=[]) still on Dec 5
        # keeps Dec 4 in previous_day
        rolled_same_prev, needs_refresh = prices_mod.rollover_prices_data(
            rolled_dec5, datetime(2026, 12, 5, 1, 5, tzinfo=STOCKHOLM)
        )
        self.assertTrue(needs_refresh)
        self.assertEqual(rolled_same_prev.previous_day[0]["date"], "2026-12-04")

        # Rollover to Dec 7 (multi-day gap): stale Dec 2 is cleared from previous_day
        rolled_dec7, needs_refresh = prices_mod.rollover_prices_data(
            cached, datetime(2026, 12, 7, 0, 5, tzinfo=STOCKHOLM)
        )
        self.assertTrue(needs_refresh)
        self.assertEqual(rolled_dec7.previous_day, [])
        self.assertEqual(rolled_dec7.current_day, [])
        self.assertEqual(rolled_dec7.next_day, [])
        self.assertEqual(rolled_dec7.quarter_hourly_previous_day, [])
        self.assertEqual(rolled_dec7.hourly_slots_previous_day, [])
        self.assertEqual(rolled_dec7.quarter_hourly_slots_previous_day, [])

    def test_prices_coordinator_logs_once_on_degraded_outage_and_recovery(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        today_payload = _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        tomorrow_payload = _make_day_spot_payload(
            date(2026, 11, 30), base_price=90000, key_offset=100
        )
        api.async_get_spot_price.return_value = {"data": today_payload}
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())

        # First degraded poll at 13:20 -> logs 1 warning for spot, 1 for monthly cost
        api.async_get_spot_price.return_value = None
        api.async_get_monthly_cost.return_value = None
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 13, 20, tzinfo=STOCKHOLM),
            ),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="WARNING"
            ) as cm_warn,
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(len(cm_warn.output), 2)
        self.assertTrue(coord._spot_outage.is_unavailable)
        self.assertTrue(coord._monthly_cost_outage.is_unavailable)

        # Subsequent failed polls while still unavailable -> no repeated warnings
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 14, 25, tzinfo=STOCKHOLM),
            ),
            self.assertNoLogs(
                "custom_components.greenely_energy.coordinator", level="WARNING"
            ),
        ):
            asyncio.run(coord.async_refresh())

        # Recovery poll at 15:30 -> logs 2 INFO recovery messages (spot + monthly cost)
        api.async_get_spot_price.return_value = {
            "data": {**today_payload, **tomorrow_payload}
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 6000000}}
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 15, 30, tzinfo=STOCKHOLM),
            ),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="INFO"
            ) as cm_info,
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(len(cm_info.output), 2)

        # Healthy poll after recovery -> no INFO/WARNING logs
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 16, 35, tzinfo=STOCKHOLM),
            ),
            self.assertNoLogs(
                "custom_components.greenely_energy.coordinator", level="INFO"
            ),
        ):
            asyncio.run(coord.async_refresh())

    def test_prices_coordinator_midnight_refresh_and_connection_error_without_fallback(
        self,
    ) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        today_payload = _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        tomorrow_payload = _make_day_spot_payload(
            date(2026, 11, 30), base_price=90000, key_offset=100
        )
        api.async_get_spot_price.return_value = {
            "data": {**today_payload, **tomorrow_payload}
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 15, 0, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())

        # Local midnight boundary rolls next_day (Nov 30) into current_day,
        # while _last_spot_price_date is still Nov 29 -> _should_fetch_spot_prices returns True
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 30, 0, 0, 1, tzinfo=STOCKHOLM),
        ):
            coord._handle_price_boundary(datetime(2026, 11, 30, 0, 0, 1, tzinfo=STOCKHOLM))
        self.assertTrue(
            coord._should_fetch_spot_prices(
                datetime(2026, 11, 30, 0, 15, tzinfo=STOCKHOLM)
            )
        )

        # Two days later (Dec 1) cached data has no schedule for Dec 1 -> ConnectionError raises UpdateFailed
        api.async_get_spot_price.side_effect = api_mod.GreenelyConnectionError("offline")
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 12, 1, 0, 15, tzinfo=STOCKHOLM),
            ),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(coord.async_refresh())
        self.assertFalse(coord.last_update_success)

    def test_prices_coordinator_resets_short_update_interval_on_outage(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        api.async_get_spot_price.return_value = {
            "data": _make_day_spot_payload(date(2026, 11, 29), base_price=100000)
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 5000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        # Poll at 12:59:30 sets a short dynamic interval (35s) to wake at 13:00:05
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 12, 59, 30, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(seconds=35))

        # Outage during get_spot_price at 13:00:05 when cached today exists retains cache
        # and resets interval to 15m; when no cache exists, raises UpdateFailed and resets to 15m
        api.async_get_spot_price.side_effect = api_mod.GreenelyConnectionError("503")
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 13, 0, 5, tzinfo=STOCKHOLM),
        ):
            retained = asyncio.run(coord.async_refresh())
        self.assertEqual(len(retained.current_day), 24)
        self.assertEqual(coord.update_interval, timedelta(minutes=15))

        # Uncached spot-price ConnectionError with short interval raises UpdateFailed and resets to 15m
        conn_api = MagicMock()
        conn_api.async_get_spot_price = AsyncMock()
        conn_api.async_get_monthly_cost = AsyncMock()
        conn_api.async_get_spot_price.side_effect = api_mod.GreenelyConnectionError("503")
        conn_coord = coord_mod.GreenelyPricesCoordinator(hass, conn_api, "123")
        conn_coord.update_interval = timedelta(seconds=35)
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 13, 0, 5, tzinfo=STOCKHOLM),
            ),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(conn_coord.async_refresh())
        self.assertEqual(conn_coord.update_interval, timedelta(minutes=15))

        # Uncached spot-price None failure with short interval also resets to 15m
        fresh_api = MagicMock()
        fresh_api.async_get_spot_price = AsyncMock()
        fresh_api.async_get_monthly_cost = AsyncMock()
        fresh_api.async_get_spot_price.return_value = None
        fresh_coord = coord_mod.GreenelyPricesCoordinator(hass, fresh_api, "123")
        fresh_coord.update_interval = timedelta(seconds=30)
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 13, 0, 5, tzinfo=STOCKHOLM),
            ),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(fresh_coord.async_refresh())
        self.assertEqual(fresh_coord.update_interval, timedelta(minutes=15))

    def test_prices_coordinator_retains_month_on_monthly_cost_connection_error(
        self,
    ) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        api.async_get_spot_price.return_value = {
            "data": _make_day_spot_payload(
                date(2026, 11, 29), base_price=100000, overrides={10: 125000, 11: 150000}
            )
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 17500000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 29, 10, 15, tzinfo=STOCKHOLM),
        ):
            data1 = asyncio.run(coord.async_refresh())
        self.assertEqual(data1.current_price, 1.25)
        self.assertEqual(data1.current_month, 175)

        # Next hour: get_monthly_cost raises GreenelyConnectionError -> keeps previous month
        # and still updates spot price without failing the whole coordinator
        api.async_get_monthly_cost.side_effect = api_mod.GreenelyConnectionError("503")
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 11, 20, tzinfo=STOCKHOLM),
            ),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="WARNING"
            ) as cm_warn,
        ):
            data2 = asyncio.run(coord.async_refresh())
        self.assertTrue(coord.last_update_success)
        self.assertEqual(data2.current_price, 1.5)
        self.assertEqual(data2.current_month, 175)
        self.assertEqual(len(cm_warn.output), 1)

        # Auth error from get_monthly_cost still surfaces ConfigEntryAuthFailed
        api.async_get_monthly_cost.side_effect = api_mod.GreenelyAuthError("invalid creds")
        with (
            patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 29, 12, 25, tzinfo=STOCKHOLM),
            ),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            asyncio.run(coord._async_update_data())

    def test_prices_stability_dst_non_epoch_ieee754_dedup_overflow_and_nordpool_tz(
        self,
    ) -> None:
        from zoneinfo import ZoneInfo

        # 1. DST fall-back with sequential (non-epoch) keys disambiguates fold=0 vs fold=1
        fall_items = {}
        for idx, (hour_str, price) in enumerate(
            [
                ("01:00", 110000),
                ("02:00", 120000),  # CEST (+02:00)
                ("02:00", 130000),  # CET (+01:00)
                ("03:00", 140000),
            ]
        ):
            fall_items[str(idx)] = {
                "localtime": f"2026-10-25 {hour_str}",
                "price": price,
                "quarters_prices": {"quarter1": price + 100},
            }
        now_fold1 = datetime(2026, 10, 25, 2, 10, fold=1, tzinfo=STOCKHOLM)
        parsed_fall = prices_mod.parse_spot_prices_data({"data": fall_items}, now_fold1)
        self.assertEqual(len(parsed_fall.current_day), 4)
        self.assertEqual(parsed_fall.current_price, 1.3)
        self.assertEqual(parsed_fall.quarter_hourly_current_price, 1.301)
        self.assertEqual(
            parsed_fall.hourly_slots_current_day[1].start.isoformat(),
            "2026-10-25T02:00:00+02:00",
        )
        self.assertEqual(
            parsed_fall.hourly_slots_current_day[2].start.isoformat(),
            "2026-10-25T02:00:00+01:00",
        )

        # 2. Millisecond epoch, overflow epoch, Unicode digit key, NaN/Inf, duplicate slots, -0.0
        self.assertEqual(prices_mod.format_price(-0.1), 0.0)
        self.assertEqual(str(prices_mod.format_price(-0.1)), "0.0")
        self.assertIsNone(prices_mod.calculate_monthly_cost("not-a-dict"))  # type: ignore[arg-type]
        self.assertIsNone(prices_mod._resolve_hour_start("bad", None, STOCKHOLM))
        self.assertIsNone(
            prices_mod._resolve_hour_start("0", "2026-03-29 02:00", STOCKHOLM)
        )
        self.assertIsNotNone(
            prices_mod._resolve_hour_start("0", "2026-12-04 10:00", STOCKHOLM)
        )

        epoch_10 = int(datetime(2026, 12, 4, 9, 0, tzinfo=UTC).timestamp())
        tricky_payload = {
            "data": {
                str(epoch_10 * 1000): {"price": 120000},  # ms epoch without localtime
                str(epoch_10): {"localtime": "2026-12-04 10:00", "price": 125000},  # duplicate overrides
                "99999999999999999999": {"localtime": "2026-12-04 11:00", "price": 100000},  # overflow epoch -> falls back to localtime
                "²": {"localtime": "2026-12-04 12:00", "price": 110000},  # Unicode superscript digit
                "nan_price": {"localtime": "2026-12-04 13:00", "price": float("nan")},
                "inf_price": {"localtime": "2026-12-04 14:00", "price": float("inf")},
                "quarters_only": {
                    "localtime": "2026-12-04 15:00",
                    "price": None,
                    "quarters_prices": {"quarter1": 95000, "quarter2": float("nan")},
                },
            }
        }
        parsed_tricky = prices_mod.parse_spot_prices_data(
            tricky_payload, datetime(2026, 12, 4, 10, 5, tzinfo=STOCKHOLM)
        )
        # 10:00 (deduped), 11:00, 12:00 -> 3 hourly slots; 15:00 has 1 valid quarter
        self.assertEqual(len(parsed_tricky.current_day), 3)
        self.assertEqual(parsed_tricky.current_price, 1.25)
        self.assertEqual(len(parsed_tricky.quarter_hourly_current_day), 1)
        self.assertEqual(parsed_tricky.quarter_hourly_current_day[0]["price"], 0.95)

        # 3. IEEE 754 ratio consistency between classify_price_level and price_ratio
        self.assertEqual(prices_mod.classify_price_level(0.27, 0.3), "cheap")
        self.assertEqual(prices_mod.classify_price_level(1.134, 0.81), "very_expensive")

        # 4. Exact DST day-length completeness in is_complete_day
        spring_day = date(2026, 3, 29)
        fall_day = date(2026, 10, 25)
        normal_day = date(2026, 11, 30)
        self.assertTrue(
            prices_mod.is_complete_day(
                [{"date": spring_day.isoformat()}] * 23, spring_day, STOCKHOLM
            )
        )
        self.assertFalse(
            prices_mod.is_complete_day(
                [{"date": normal_day.isoformat()}] * 23, normal_day, STOCKHOLM
            )
        )
        self.assertTrue(
            prices_mod.is_complete_day(
                [{"date": normal_day.isoformat()}] * 24, normal_day, STOCKHOLM
            )
        )
        self.assertFalse(
            prices_mod.is_complete_day(
                [{"date": fall_day.isoformat()}] * 24, fall_day, STOCKHOLM
            )
        )
        self.assertTrue(
            prices_mod.is_complete_day(
                [{"date": fall_day.isoformat()}] * 25, fall_day, STOCKHOLM
            )
        )

        # 5. Nord Pool 13:00 CET/CEST timezone check (Helsinki EET +02:00 is +1h ahead of CET)
        helsinki = ZoneInfo("Europe/Helsinki")
        # 13:20 Helsinki == 12:20 Stockholm (40m05s before 13:00:05 CET -> NOT yet day-ahead!)
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 13, 20, tzinfo=helsinki),
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(minutes=40, seconds=5),
        )
        # 14:05 Helsinki == 13:05 Stockholm (past 13:00 CET -> 15m retries)
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 11, 29, 14, 5, tzinfo=helsinki),
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(minutes=15),
        )

    def test_prices_coordinator_empty_data_fallback_month_rollover_boundary_and_overnight(
        self,
    ) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_spot_price = AsyncMock()
        api.async_get_monthly_cost = AsyncMock()
        today = date(2026, 11, 30)
        tomorrow = date(2026, 12, 1)
        today_payload = _make_day_spot_payload(
            today, base_price=100000, overrides={13: 140000, 14: 180000}
        )
        tomorrow_payload = _make_day_spot_payload(
            tomorrow, base_price=90000, key_offset=100
        )
        api.async_get_spot_price.return_value = {"data": today_payload}
        api.async_get_monthly_cost.return_value = {"0": {"cost": 25000000}}
        coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")

        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 11, 30, 10, 15, tzinfo=STOCKHOLM),
        ):
            asyncio.run(coord.async_refresh())
        # Eager ensure_auth should NOT be called by coordinator
        api.async_ensure_auth.assert_not_called()

        # Empty {"data": {}} or {"data": None} at 13:20 must NOT wipe cached today's 24h schedule!
        for bad_payload in ({"data": {}}, {"data": None}):
            api.async_get_spot_price.return_value = bad_payload
            with patch.object(
                coord_mod.dt_util,
                "now",
                return_value=datetime(2026, 11, 30, 13, 20, tzinfo=STOCKHOLM),
            ):
                kept = asyncio.run(coord.async_refresh())
            self.assertEqual(len(kept.current_day), 24)
            self.assertEqual(kept.current_price, 1.4)
            self.assertEqual(coord.update_interval, timedelta(minutes=15))

        # Boundary-crossing race: poll starts at 13:59:59, finishes at 14:00:02 -> returns 14:00 price!
        api.async_get_spot_price.return_value = {
            "data": {**today_payload, **tomorrow_payload}
        }
        now_calls = iter(
            [
                datetime(2026, 11, 30, 13, 59, 59, tzinfo=STOCKHOLM),
                datetime(2026, 11, 30, 14, 0, 2, tzinfo=STOCKHOLM),
            ]
        )
        with patch.object(coord_mod.dt_util, "now", side_effect=lambda _tz=None: next(now_calls)):
            boundary_data = asyncio.run(coord.async_refresh())
        self.assertEqual(boundary_data.current_price, 1.8)

        # Month rollover (Nov 30 -> Dec 1 00:05): rollover clears stale Nov current_month,
        # and post-midnight spot outage with complete cached Dec 1 does NOT spin at 15m overnight!
        rolled_dec1, _ = prices_mod.rollover_prices_data(
            boundary_data, datetime(2026, 12, 1, 0, 0, 1, tzinfo=STOCKHOLM)
        )
        self.assertIsNone(rolled_dec1.current_month)

        api.async_get_spot_price.return_value = None
        api.async_get_monthly_cost.return_value = None
        with patch.object(
            coord_mod.dt_util,
            "now",
            return_value=datetime(2026, 12, 1, 0, 5, tzinfo=STOCKHOLM),
        ):
            dec1_data = asyncio.run(coord.async_refresh())
        # Complete Dec 1 schedule retained, stale Nov monthly cost cleared, 1h interval (no 15m storm)
        self.assertEqual(len(dec1_data.current_day), 24)
        self.assertIsNone(dec1_data.current_month)
        self.assertEqual(coord.update_interval, timedelta(hours=1))

        # Month-boundary crossing during HTTP I/O (Nov 30 23:59:59 -> Dec 1 00:00:02) clears Nov current_month
        cross_coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        api.async_get_spot_price.return_value = {
            "data": {**today_payload, **tomorrow_payload}
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 30000000}}
        cross_now = iter(
            [
                datetime(2026, 11, 30, 23, 59, 59, tzinfo=STOCKHOLM),
                datetime(2026, 12, 1, 0, 0, 2, tzinfo=STOCKHOLM),
            ]
        )
        with patch.object(
            coord_mod.dt_util, "now", side_effect=lambda _tz=None: next(cross_now)
        ):
            crossed = asyncio.run(cross_coord.async_refresh())
        self.assertIsNone(crossed.current_month)
        self.assertEqual(crossed.current_day[0]["date"], "2026-12-01")

        # DST fall-back quarter-boundary crossing where local wall-clock date/hour/minute
        # are identical (02:00+02:00 -> 02:00+01:00) still detects UTC 15m boundary change
        dst_coord = coord_mod.GreenelyPricesCoordinator(hass, api, "123")
        api.async_get_spot_price.return_value = {
            "data": _make_epoch_day_spot_payload(date(2026, 10, 25), step=10000)
        }
        api.async_get_monthly_cost.return_value = {"0": {"cost": 1000000}}
        dst_now = iter(
            [
                datetime(2026, 10, 25, 2, 0, 0, fold=0, tzinfo=STOCKHOLM),
                datetime(2026, 10, 25, 2, 0, 0, fold=1, tzinfo=STOCKHOLM),
            ]
        )
        with patch.object(
            coord_mod.dt_util, "now", side_effect=lambda _tz=None: next(dst_now)
        ):
            dst_data = asyncio.run(dst_coord.async_refresh())
        # Fold=1 is idx=3 -> 1.30 (fold=0 was idx=2 -> 1.20)
        self.assertEqual(dst_data.current_price, 1.3)

    def test_cross_border_facility_timezone_and_helsinki_midnight_day_ahead_window(
        self,
    ) -> None:
        # 1. Helsinki 00:05 EET == previous day 23:05 CET: must NOT trigger day-ahead retries
        now_fi_midnight = datetime(2026, 12, 6, 0, 5, tzinfo=HELSINKI)
        self.assertFalse(prices_mod.is_day_ahead_window(now_fi_midnight))
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                now_fi_midnight,
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(hours=1),
        )
        # 13:59:59 EET (12:59:59 CET) -> still before 13:00 CET, clamps to MIN_DYNAMIC_UPDATE_INTERVAL (30s)
        self.assertEqual(
            prices_mod.compute_next_prices_update_interval(
                datetime(2026, 12, 6, 13, 59, 59, tzinfo=HELSINKI),
                has_current_day=True,
                has_next_day=False,
            ),
            timedelta(seconds=30),
        )

        # 2. Cross-border setup: HA runs in Europe/Stockholm (or UTC), facility is Europe/Helsinki.
        # At 2026-12-05 14:15 EET (13:15 CET / 12:15 UTC), Greenely returns full EET days for Dec 4..6.
        hass = HomeAssistant()
        api = MagicMock()
        api.async_get_spot_price = AsyncMock(
            return_value={
                "data": {
                    **_make_epoch_day_spot_payload(
                        date(2026, 12, 4), tz=HELSINKI, base_price=80000
                    ),
                    **_make_epoch_day_spot_payload(
                        date(2026, 12, 5), tz=HELSINKI, base_price=100000
                    ),
                    **_make_epoch_day_spot_payload(
                        date(2026, 12, 6), tz=HELSINKI, base_price=120000
                    ),
                }
            }
        )
        api.async_get_monthly_cost = AsyncMock(return_value={"0": {"cost": 10000000}})
        coord = coord_mod.GreenelyPricesCoordinator(
            hass, api, "701", facility_tz=HELSINKI
        )

        fixed_utc = datetime(2026, 12, 5, 12, 15, tzinfo=UTC)  # 13:15 CET, 14:15 EET
        with (
            patch.object(coord_mod.dt_util, "get_default_time_zone", return_value=UTC),
            patch.object(
                coord_mod.dt_util,
                "now",
                side_effect=lambda tz=None: fixed_utc.astimezone(tz or UTC),
            ),
        ):
            data = asyncio.run(coord.async_refresh())

        # API queried using Helsinki date; next_day has all 24 EET hours -> 1h interval (no 15m storm)
        api.async_get_spot_price.assert_awaited_once_with(date(2026, 12, 5))
        self.assertEqual(len(data.current_day), 24)
        self.assertEqual(len(data.next_day), 24)
        self.assertEqual(
            data.hourly_slots_next_day[0].start.isoformat(),
            "2026-12-06T00:00:00+02:00",
        )
        self.assertEqual(coord.update_interval, timedelta(hours=1))

        # 3. At 2026-12-05 22:00:01 UTC (23:00:01 CET / 2026-12-06 00:00:01 EET):
        # _handle_price_boundary rolls over at Helsinki midnight even though HA is still Dec 5!
        midnight_fi_utc = datetime(2026, 12, 5, 22, 0, 1, tzinfo=UTC)
        with (
            patch.object(
                coord_mod.dt_util, "get_default_time_zone", return_value=STOCKHOLM
            ),
            patch.object(
                coord_mod.dt_util,
                "now",
                side_effect=lambda tz=None: midnight_fi_utc.astimezone(tz or STOCKHOLM),
            ),
        ):
            coord._handle_price_boundary(midnight_fi_utc)

        self.assertEqual(coord.data.current_day[0]["date"], "2026-12-06")
        self.assertEqual(coord.data.current_price, 1.2)
        self.assertEqual(coord.data.previous_day[0]["date"], "2026-12-05")
        self.assertEqual(coord.data.next_day, [])

    def test_collect_price_slots_direct_and_synthesized_dst(self) -> None:
        # Populated slots path (hourly & quarter-hourly, single day & all)
        payload = {
            "data": {
                **_make_epoch_day_spot_payload(date(2026, 12, 4), base_price=100000),
                **_make_epoch_day_spot_payload(date(2026, 12, 5), base_price=120000),
            }
        }
        parsed = prices_mod.parse_spot_prices_data(
            payload, datetime(2026, 12, 4, 10, 0, tzinfo=STOCKHOLM)
        )
        hourly_today = prices_mod.collect_price_slots(
            parsed, "hourly", "current_day", STOCKHOLM
        )
        self.assertEqual(len(hourly_today), 24)
        quarter_all = prices_mod.collect_price_slots(
            parsed, "quarter_hourly", "all", STOCKHOLM
        )
        self.assertEqual(len(quarter_all), 192)

        # Synthesized slots fallback (including DST fall-back repeated 02:00 hour)
        manual = prices_mod.GreenelyPricesData(
            current_day=[
                {"date": "2026-10-25", "time": "02:00", "price": 1.2, "level": "normal"},
                {"date": "2026-10-25", "time": "02:00", "price": 1.3, "level": "normal"},
            ],
            quarter_hourly_current_day=[
                {"date": "2026-10-25", "time": "02:00", "price": 1.25, "level": "normal"},
            ],
        )
        synth_hourly = prices_mod.collect_price_slots(
            manual, "hourly", "current_day", STOCKHOLM
        )
        self.assertEqual(len(synth_hourly), 2)
        self.assertEqual(synth_hourly[0].start.isoformat(), "2026-10-25T02:00:00+02:00")
        self.assertEqual(synth_hourly[1].start.isoformat(), "2026-10-25T02:00:00+01:00")
        synth_quarter = prices_mod.collect_price_slots(
            manual, "quarter_hourly", "current_day", STOCKHOLM
        )
        self.assertEqual(len(synth_quarter), 1)
        self.assertEqual(synth_quarter[0].end - synth_quarter[0].start, timedelta(minutes=15))


if __name__ == "__main__":
    unittest.main()

"""Tests for Greenely Energy diagnostics."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import importlib
import json
import types
import unittest

try:
    from tests.common import install_ha_stubs
except ModuleNotFoundError:
    from common import install_ha_stubs

install_ha_stubs()

from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant

coord_mod = importlib.import_module("custom_components.greenely_energy.coordinator")
diag_mod = importlib.import_module("custom_components.greenely_energy.diagnostics")
prices_mod = importlib.import_module("custom_components.greenely_energy.prices")
stats_mod = importlib.import_module("custom_components.greenely_energy.statistics")


class TestDiagnostics(unittest.TestCase):
    """Tests for async_get_config_entry_diagnostics."""

    def test_diagnostics_redacts_secrets_and_reports_coordinator_state(self) -> None:
        hass = HomeAssistant()

        stats_coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=types.SimpleNamespace(),
            facility_id="12345",
            backfill_days=365,
        )
        stats_coord.last_update_success = True
        stats_coord.update_interval = timedelta(hours=1)
        stats_coord._poll_jitter_seconds = 42
        stats_coord.data = stats_mod.GreenelyStatisticsData(
            yesterday_usage_kwh=18.5,
            yesterday_date=date(2026, 12, 14),
        )

        prices_coord = coord_mod.GreenelyPricesCoordinator(
            hass=hass,
            api=types.SimpleNamespace(),
            facility_id="12345",
        )
        prices_coord.last_update_success = True
        prices_coord.update_interval = timedelta(minutes=15)
        prices_coord._spot_outage.mark_unavailable("transient outage")
        prices_coord._last_spot_price_date = date(2026, 12, 15)
        prices_coord.data = prices_mod.GreenelyPricesData(
            current_price=1.25,
            price_level="normal",
            current_month=240,
            current_day=[{"date": "2026-12-15", "time": "00:00", "price": 1.25}],
            next_day=[],
            previous_day=[{"date": "2026-12-14", "time": "23:00", "price": 0.9}],
            quarter_hourly_current_day=[
                {"date": "2026-12-15", "time": "00:00", "price": 1.25}
            ],
            quarter_hourly_next_day=[],
            quarter_hourly_previous_day=[
                {"date": "2026-12-14", "time": "23:45", "price": 0.9}
            ],
        )

        entry = types.SimpleNamespace(
            title="Greenely Energy (Storgatan 1)",
            unique_id="12345",
            data={
                "email": "secret@example.com",
                "password": "super-secret-password",
                "facility_id": 12345,
                "facility_timezone": "Europe/Helsinki",
            },
            options={
                "energy_statistics": True,
                "statistics_backfill_days": 365,
                "prices": True,
            },
            runtime_data=types.SimpleNamespace(
                facility_id="12345",
                facility_timezone="Europe/Helsinki",
                statistics_coordinator=stats_coord,
                prices_coordinator=prices_coord,
            ),
        )

        result = asyncio.run(diag_mod.async_get_config_entry_diagnostics(hass, entry))

        # Credentials, entry title (may contain street address), unique_id, and facility_id are redacted
        self.assertEqual(result["entry"]["title"], REDACTED)
        self.assertEqual(result["entry"]["unique_id"], REDACTED)
        self.assertEqual(result["entry"]["data"]["email"], REDACTED)
        self.assertEqual(result["entry"]["data"]["password"], REDACTED)
        self.assertEqual(result["entry"]["data"]["facility_id"], REDACTED)
        self.assertEqual(result["entry"]["data"]["facility_timezone"], "Europe/Helsinki")
        self.assertEqual(result["facility_id"], REDACTED)
        self.assertEqual(result["facility_timezone"], "Europe/Helsinki")

        serialized = json.dumps(result)
        for sensitive in ("secret@example.com", "super-secret-password", "Storgatan", "12345"):
            self.assertNotIn(sensitive, serialized)

        self.assertEqual(
            result["statistics_coordinator"],
            {
                "enabled": True,
                "last_update_success": True,
                "update_interval_seconds": 3600.0,
                "backfill_days": 365,
                "poll_jitter_seconds": 42,
                "cost_sync_unavailable": False,
                "yesterday_date": "2026-12-14",
                "yesterday_usage_kwh": 18.5,
            },
        )
        self.assertEqual(
            result["prices_coordinator"],
            {
                "enabled": True,
                "last_update_success": True,
                "update_interval_seconds": 900.0,
                "spot_fetch_unavailable": True,
                "monthly_cost_unavailable": False,
                "last_spot_price_date": "2026-12-15",
                "current_price": 1.25,
                "price_level": "normal",
                "current_month": 240,
                "current_day_count": 1,
                "next_day_count": 0,
                "previous_day_count": 1,
                "quarter_hourly_current_day_count": 1,
                "quarter_hourly_next_day_count": 0,
                "quarter_hourly_previous_day_count": 1,
            },
        )

    def test_diagnostics_handles_disabled_coordinators_and_none_data(self) -> None:
        hass = HomeAssistant()
        entry = types.SimpleNamespace(
            title="Greenely Energy Facility 99",
            unique_id="99",
            data={"email": "a@b.se", "password": "pw", "facility_id": 99},
            options={"energy_statistics": False, "prices": False},
            runtime_data=types.SimpleNamespace(
                facility_id="99",
                statistics_coordinator=None,
                prices_coordinator=None,
            ),
        )
        result = asyncio.run(diag_mod.async_get_config_entry_diagnostics(hass, entry))
        self.assertIsNone(result["facility_timezone"])
        self.assertEqual(result["statistics_coordinator"], {"enabled": False})
        self.assertEqual(result["prices_coordinator"], {"enabled": False})

        # Enabled coordinators with data=None and update_interval=None
        empty_stats = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=types.SimpleNamespace(),
            facility_id="99",
            backfill_days=30,
        )
        empty_stats.last_update_success = False
        empty_stats.update_interval = None
        empty_stats.data = None

        empty_prices = coord_mod.GreenelyPricesCoordinator(
            hass=hass,
            api=types.SimpleNamespace(),
            facility_id="99",
        )
        empty_prices.last_update_success = False
        empty_prices.update_interval = None
        empty_prices.data = None

        entry_empty = types.SimpleNamespace(
            title="Greenely Energy Facility 99",
            unique_id="99",
            data={"email": "a@b.se", "password": "pw", "facility_id": 99},
            options={"energy_statistics": True, "prices": True},
            runtime_data=types.SimpleNamespace(
                facility_id="99",
                statistics_coordinator=empty_stats,
                prices_coordinator=empty_prices,
            ),
        )
        empty_res = asyncio.run(
            diag_mod.async_get_config_entry_diagnostics(hass, entry_empty)
        )
        self.assertIsNone(empty_res["statistics_coordinator"]["update_interval_seconds"])
        self.assertIsNone(empty_res["statistics_coordinator"]["yesterday_date"])
        self.assertIsNone(empty_res["prices_coordinator"]["last_spot_price_date"])
        self.assertIsNone(empty_res["prices_coordinator"]["current_month"])
        self.assertEqual(empty_res["prices_coordinator"]["current_day_count"], 0)
        self.assertEqual(
            empty_res["prices_coordinator"]["quarter_hourly_previous_day_count"], 0
        )


if __name__ == "__main__":
    unittest.main()

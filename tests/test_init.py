"""Tests for Greenely Energy integration setup and unloading."""

from __future__ import annotations

import asyncio
import importlib
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from tests.common import install_ha_stubs
except ModuleNotFoundError:
    from common import install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

api_mod = importlib.import_module("custom_components.greenely_energy.api")
coord_mod = importlib.import_module("custom_components.greenely_energy.coordinator")
init_mod = importlib.import_module("custom_components.greenely_energy")
sensor_mod = importlib.import_module("custom_components.greenely_energy.sensor")


class TestInit(unittest.TestCase):
    """Tests for async_setup, async_setup_entry, and async_unload_entry."""

    def test_async_setup_registers_services(self) -> None:
        hass = HomeAssistant()
        self.assertEqual(init_mod.CONFIG_SCHEMA, {"config_entry_only": "greenely_energy"})
        ok = asyncio.run(init_mod.async_setup(hass, {}))
        self.assertTrue(ok)
        self.assertTrue(hass.services.has_service("greenely_energy", "get_prices"))

    def test_setup_entry_creates_expected_sensors(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()

        added_entities: list = []

        async def _forward(entry, _platforms):
            await sensor_mod.async_setup_entry(
                hass, entry, lambda ents, _upd=False: added_entities.extend(ents)
            )

        async def _unload(_entry, _platforms):
            return True

        hass.config_entries.async_forward_entry_setups = _forward
        hass.config_entries.async_unload_platforms = _unload

        unload_callbacks: list = []

        class FakeEntry:
            entry_id = "entry_1"
            data = {"email": "a@b.se", "password": "pw", "facility_id": 1234}
            options = {
                "energy_statistics": True,
                "statistics_backfill_days": 30,
                "prices": True,
            }
            runtime_data = None

            def async_on_unload(self, cb):
                unload_callbacks.append(cb)

            def add_update_listener(self, cb):
                return lambda: None

        entry = FakeEntry()
        fake_api = MagicMock()
        fake_api.get_hourly_usage.return_value = {}
        fake_api.get_hourly_cost.return_value = {}
        fake_api.get_spot_price.return_value = {"data": {}}
        fake_api.get_monthly_cost.return_value = {}

        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "statistics_during_period", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            ok = asyncio.run(init_mod.async_setup_entry(hass, entry))
            self.assertTrue(ok)
            coord = entry.runtime_data.statistics_coordinator
            prices_coord = entry.runtime_data.prices_coordinator
            self.assertIsInstance(coord, coord_mod.GreenelyStatisticsCoordinator)
            self.assertIsInstance(prices_coord, coord_mod.GreenelyPricesCoordinator)
            self.assertEqual(len(coord._listeners), 1)
            self.assertEqual(len(prices_coord._listeners), 1)
            self.assertEqual(len(hass._time_change_listeners), 1)
            self.assertEqual(
                hass._time_change_listeners[0][1],
                {"hour": None, "minute": (0, 15, 30, 45), "second": 1},
            )
            self.assertIs(coord.config_entry, entry)
            self.assertIs(prices_coord.config_entry, entry)
            self.assertEqual(
                [type(e).__name__ for e in added_entities],
                [
                    "GreenelyYesterdayUsageSensor",
                    "GreenelyPricesSensor",
                    "GreenelyPriceLevelSensor",
                    "GreenelyQuarterHourlyPricesSensor",
                    "GreenelyQuarterHourlyPriceLevelSensor",
                ],
            )
            self.assertEqual(
                [e.entity_registry_enabled_default for e in added_entities],
                [True, True, True, False, False],
            )

            unloaded = asyncio.run(init_mod.async_unload_entry(hass, entry))
            self.assertTrue(unloaded)
            for cb in unload_callbacks:
                cb()
            self.assertEqual(len(coord._listeners), 0)
            self.assertEqual(len(prices_coord._listeners), 0)
            self.assertEqual(len(hass._time_change_listeners), 0)

    def test_setup_entry_raises_auth_failed_or_not_ready(self) -> None:
        hass = HomeAssistant()
        entry = types.SimpleNamespace(
            entry_id="entry_auth",
            data={"email": "a@b.se", "password": "bad", "facility_id": 1234},
            options={},
        )

        fake_api = MagicMock()
        fake_api.ensure_auth.side_effect = api_mod.GreenelyAuthError("bad password")
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, entry))

        fake_api.ensure_auth.side_effect = api_mod.GreenelyConnectionError("offline")
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(ConfigEntryNotReady),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, entry))

    def test_setup_entry_fetches_facility_id_and_handles_errors(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()

        async def _forward(_entry, _platforms):
            return None

        hass.config_entries.async_forward_entry_setups = _forward

        class FakeEntry:
            entry_id = "entry_lookup"
            data = {"email": "a@b.se", "password": "pw"}
            options = {"energy_statistics": False, "prices": False}
            runtime_data = None
            unload_callbacks: list = []

            def async_on_unload(self, cb):
                self.unload_callbacks.append(cb)

            def add_update_listener(self, cb):
                return lambda: None

        # Error paths when facility_id lookup fails or returns None
        for effect, return_val, expected_exc in (
            (api_mod.GreenelyAuthError("expired"), None, ConfigEntryAuthFailed),
            (api_mod.GreenelyConnectionError("timeout"), None, ConfigEntryNotReady),
            (None, None, ConfigEntryNotReady),
        ):
            fake_api = MagicMock()
            fake_api.get_facility_id.side_effect = effect
            fake_api.get_facility_id.return_value = return_val
            entry = FakeEntry()
            with (
                patch.object(init_mod, "GreenelyApi", return_value=fake_api),
                self.assertRaises(expected_exc),
            ):
                asyncio.run(init_mod.async_setup_entry(hass, entry))

        # Success path when facility_id is fetched from API and coordinators disabled
        ok_api = MagicMock()
        ok_api.get_facility_id.return_value = "4321"
        ok_entry = FakeEntry()
        with patch.object(init_mod, "GreenelyApi", return_value=ok_api):
            ok = asyncio.run(init_mod.async_setup_entry(hass, ok_entry))
        self.assertTrue(ok)
        self.assertEqual(ok_entry.runtime_data.facility_id, "4321")
        self.assertIsNone(ok_entry.runtime_data.statistics_coordinator)
        self.assertIsNone(ok_entry.runtime_data.prices_coordinator)
        ok_api.set_facility_id.assert_called_once_with("4321")

    def test_setup_entry_cleans_up_statistics_coordinator_if_prices_first_refresh_fails(
        self,
    ) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()

        class FakeEntry:
            entry_id = "entry_partial_fail"
            data = {"email": "a@b.se", "password": "pw", "facility_id": 1234}
            options = {"energy_statistics": True, "prices": True}
            runtime_data = None
            unload_callbacks: list = []

            def async_on_unload(self, cb):
                self.unload_callbacks.append(cb)

            def add_update_listener(self, cb):
                return lambda: None

        entry = FakeEntry()
        fake_api = MagicMock()
        fake_api.get_hourly_usage.return_value = {}
        fake_api.get_hourly_cost.return_value = {}
        fake_api.get_spot_price.return_value = None

        shutdown_mock = AsyncMock()
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "statistics_during_period", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            patch.object(
                coord_mod.GreenelyStatisticsCoordinator,
                "async_shutdown",
                shutdown_mock,
            ),
            self.assertRaises(ConfigEntryNotReady),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, entry))

        shutdown_mock.assert_awaited_once()
        self.assertEqual(entry.unload_callbacks, [])
        self.assertEqual(hass._time_change_listeners, [])

        # Also verify prices first-refresh failure when statistics is disabled
        no_stats_entry = FakeEntry()
        no_stats_entry.options = {"energy_statistics": False, "prices": True}
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(ConfigEntryNotReady),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, no_stats_entry))

        # And statistics first-refresh failure raises ConfigEntryNotReady cleanly
        stats_fail_api = MagicMock()
        stats_fail_api.get_hourly_usage.return_value = None
        stats_fail_entry = FakeEntry()
        with (
            patch.object(init_mod, "GreenelyApi", return_value=stats_fail_api),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(ConfigEntryNotReady),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, stats_fail_entry))

    def test_update_options_and_unload_edge_cases(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()
        hass.config_entries.async_reload = AsyncMock()

        entry = types.SimpleNamespace(entry_id="entry_reload", runtime_data=None)
        asyncio.run(init_mod.async_update_options(hass, entry))
        hass.config_entries.async_reload.assert_awaited_once_with("entry_reload")

        # Unload returns False -> skips coordinator shutdown
        stats_coord = MagicMock(async_shutdown=AsyncMock())
        prices_coord = MagicMock(async_shutdown=AsyncMock())
        entry.runtime_data = init_mod.GreenelyData(
            api=MagicMock(),
            facility_id="123",
            statistics_coordinator=stats_coord,
            prices_coordinator=prices_coord,
        )
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)
        self.assertFalse(asyncio.run(init_mod.async_unload_entry(hass, entry)))
        stats_coord.async_shutdown.assert_not_awaited()
        prices_coord.async_shutdown.assert_not_awaited()

        # Unload with only prices coordinator enabled (statistics_coordinator is None)
        entry.runtime_data = init_mod.GreenelyData(
            api=MagicMock(),
            facility_id="123",
            statistics_coordinator=None,
            prices_coordinator=prices_coord,
        )
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.assertTrue(asyncio.run(init_mod.async_unload_entry(hass, entry)))
        prices_coord.async_shutdown.assert_awaited_once()

        # Unload with neither coordinator enabled
        entry.runtime_data = init_mod.GreenelyData(
            api=MagicMock(),
            facility_id="123",
            statistics_coordinator=None,
            prices_coordinator=None,
        )
        self.assertTrue(asyncio.run(init_mod.async_unload_entry(hass, entry)))

    def test_setup_entry_shuts_down_coordinators_on_platform_setup_failure_and_supports_zero_id(
        self,
    ) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock(
            side_effect=RuntimeError("platform error")
        )

        class FakeEntry:
            entry_id = "entry_platform_fail"
            data = {"email": "a@b.se", "password": "pw", "facility_id": 0}
            options = {"energy_statistics": True, "prices": True}
            runtime_data = None

            def __init__(self) -> None:
                self.unload_callbacks: list = []

            def async_on_unload(self, cb):
                self.unload_callbacks.append(cb)

            def add_update_listener(self, cb):
                return lambda: None

        entry = FakeEntry()
        fake_api = MagicMock()
        fake_api.get_hourly_usage.return_value = {}
        fake_api.get_hourly_cost.return_value = {}
        fake_api.get_spot_price.return_value = {"data": {}}
        fake_api.get_monthly_cost.return_value = {}

        stats_shutdown = AsyncMock()
        prices_shutdown = AsyncMock()
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "statistics_during_period", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            patch.object(
                coord_mod.GreenelyStatisticsCoordinator,
                "async_shutdown",
                stats_shutdown,
            ),
            patch.object(
                coord_mod.GreenelyPricesCoordinator,
                "async_shutdown",
                prices_shutdown,
            ),
            self.assertRaises(RuntimeError),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, entry))

        # Facility ID 0 was honored (no get_facility_id fallback) and both coordinators shut down
        fake_api.get_facility_id.assert_not_called()
        fake_api.set_facility_id.assert_called_with("0")
        stats_shutdown.assert_awaited_once()
        prices_shutdown.assert_awaited_once()

        # Platform setup failure with neither coordinator enabled re-raises cleanly
        disabled_entry = FakeEntry()
        disabled_entry.options = {"energy_statistics": False, "prices": False}
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(RuntimeError),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, disabled_entry))


if __name__ == "__main__":
    unittest.main()

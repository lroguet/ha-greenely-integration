"""Tests for Greenely Energy integration setup and unloading."""

from __future__ import annotations

import asyncio
import importlib
import types
import unittest
from unittest.mock import MagicMock, patch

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
    """Tests for async_setup_entry and async_unload_entry."""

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
            self.assertEqual(len(hass._time_change_listeners), 1)
            self.assertIs(coord.config_entry, entry)
            self.assertIs(prices_coord.config_entry, entry)
            self.assertEqual(
                [type(e).__name__ for e in added_entities],
                [
                    "GreenelyYesterdayUsageSensor",
                    "GreenelyPricesSensor",
                    "GreenelyPriceLevelSensor",
                ],
            )

            unloaded = asyncio.run(init_mod.async_unload_entry(hass, entry))
            self.assertTrue(unloaded)
            for cb in unload_callbacks:
                cb()
            self.assertEqual(len(coord._listeners), 0)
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


if __name__ == "__main__":
    unittest.main()

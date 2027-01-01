"""Tests for the Greenely Energy sensor platform."""

from __future__ import annotations

import asyncio
from datetime import date
import importlib
import types
import unittest
from unittest.mock import MagicMock

try:
    from tests.common import install_ha_stubs
except ModuleNotFoundError:
    from common import install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant

entity_mod = importlib.import_module("custom_components.greenely_energy.entity")
prices_mod = importlib.import_module("custom_components.greenely_energy.prices")
sensor_mod = importlib.import_module("custom_components.greenely_energy.sensor")
stats_mod = importlib.import_module("custom_components.greenely_energy.statistics")


def _desc_by_key(key: str):
    return next(d for d in sensor_mod.PRICES_SENSOR_DESCRIPTIONS if d.key == key)


class TestSensors(unittest.TestCase):
    """Tests for SensorEntity classes and EntityDescription wiring."""

    def test_yesterday_usage_sensor_reads_coordinator_data(self) -> None:
        coord = MagicMock()
        coord.data = None
        sensor = sensor_mod.GreenelyYesterdayUsageSensor(coord, "123")
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})
        self.assertIsNone(sensor._attr_icon)

        coord.data = stats_mod.GreenelyStatisticsData(
            yesterday_usage_kwh=33.094,
            yesterday_date=date(2026, 11, 27),
        )
        self.assertIsInstance(sensor, entity_mod.GreenelyEntity)
        self.assertEqual(
            sensor._attr_device_info,
            {
                "name": "Greenely Energy",
                "identifiers": {("greenely_energy", "123")},
                "manufacturer": "Greenely",
                "model": "Electricity Facility",
                "configuration_url": "https://www.greenely.com",
                "entry_type": "service",
            },
        )
        self.assertTrue(sensor.has_entity_name)
        self.assertEqual(sensor.translation_key, "yesterday_usage")
        self.assertEqual(sensor.unique_id, "123_yesterday_usage")
        self.assertEqual(sensor.device_class, "energy")
        self.assertEqual(sensor.native_unit_of_measurement, "kWh")
        self.assertEqual(sensor.suggested_display_precision, 3)
        self.assertIsNone(sensor.state_class)
        self.assertEqual(sensor.native_value, 33.094)
        self.assertEqual(sensor.extra_state_attributes, {"date": "2026-11-27"})

    def test_prices_sensor_attributes_and_none_when_missing(self) -> None:
        coord = MagicMock()
        coord.data = None
        sensor = sensor_mod.GreenelyPricesSensor(
            coord, "123", _desc_by_key("prices"), currency="SEK"
        )
        self.assertIsInstance(sensor, entity_mod.GreenelyEntity)
        self.assertEqual(
            sensor._attr_device_info,
            {
                "name": "Greenely Energy",
                "identifiers": {("greenely_energy", "123")},
                "manufacturer": "Greenely",
                "model": "Electricity Facility",
                "configuration_url": "https://www.greenely.com",
                "entry_type": "service",
            },
        )
        self.assertTrue(sensor.has_entity_name)
        self.assertEqual(sensor.translation_key, "prices")
        self.assertEqual(sensor.unique_id, "123_prices")
        self.assertIsNone(sensor.device_class)
        self.assertTrue(sensor.entity_registry_enabled_default)
        self.assertIsNone(sensor._attr_icon)
        self.assertEqual(sensor.suggested_display_precision, 2)
        expected_unrecorded = frozenset(
            {
                "current_day",
                "next_day",
                "previous_day",
                "price_ratio",
                "reference_average",
            }
        )
        self.assertEqual(sensor_mod.PRICE_UNRECORDED_ATTRIBUTES, expected_unrecorded)
        self.assertEqual(
            sensor_mod.PRICE_SCHEDULE_UNRECORDED_ATTRIBUTES, expected_unrecorded
        )
        self.assertEqual(
            sensor_mod.GreenelyPricesSensor._unrecorded_attributes,
            expected_unrecorded,
        )
        self.assertEqual(
            sensor_mod.GreenelyPricesSensor._combined_unrecorded_attributes,
            expected_unrecorded,
        )
        self.assertNotIn("_unrecorded_attributes", sensor.__dict__)
        self.assertEqual(sensor.state_class, "measurement")
        self.assertEqual(sensor.native_unit_of_measurement, "SEK/kWh")
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})

        coord.data = prices_mod.GreenelyPricesData(
            current_price=1.25,
            current_day=[{"date": "2026-11-29", "time": "10:00", "price": 1.25}],
            next_day=[],
            previous_day=[{"date": "2026-11-28", "time": "23:00", "price": 0.9}],
            current_month=240,
        )
        self.assertEqual(sensor.native_value, 1.25)
        self.assertEqual(
            sensor.extra_state_attributes,
            {
                "current_day": [{"date": "2026-11-29", "time": "10:00", "price": 1.25}],
                "next_day": [],
                "previous_day": [{"date": "2026-11-28", "time": "23:00", "price": 0.9}],
                "current_month": 240,
            },
        )

    def test_price_level_sensor_enum_and_attributes(self) -> None:
        coord = MagicMock()
        coord.data = None
        sensor = sensor_mod.GreenelyPricesSensor(
            coord, "123", _desc_by_key("price_level")
        )
        self.assertIsInstance(sensor, entity_mod.GreenelyEntity)
        self.assertTrue(sensor.has_entity_name)
        self.assertEqual(sensor.translation_key, "price_level")
        self.assertEqual(sensor.unique_id, "123_price_level")
        self.assertEqual(sensor.device_class, "enum")
        self.assertEqual(
            sensor.options,
            ["very_cheap", "cheap", "normal", "expensive", "very_expensive"],
        )
        self.assertIsNone(sensor.state_class)
        self.assertIsNone(sensor.native_unit_of_measurement)
        self.assertIsNone(sensor._attr_icon)
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})

        coord.data = prices_mod.GreenelyPricesData(
            current_price=0.9,
            price_level="cheap",
            reference_average=1.2,
            price_ratio=0.75,
        )
        self.assertEqual(sensor.native_value, "cheap")
        self.assertEqual(
            sensor.extra_state_attributes,
            {"reference_average": 1.2, "price_ratio": 0.75},
        )

        coord.data = prices_mod.GreenelyPricesData(
            current_price=0.1,
            price_level="very_expensive",
            reference_average=-0.2,
            price_ratio=None,
        )
        self.assertEqual(sensor.native_value, "very_expensive")
        self.assertEqual(sensor.extra_state_attributes, {"reference_average": -0.2})

    def test_quarter_hourly_prices_sensor_attributes_and_defaults(self) -> None:
        coord = MagicMock()
        coord.data = None
        sensor = sensor_mod.GreenelyPricesSensor(
            coord, "123", _desc_by_key("quarter_hourly_prices"), currency="EUR"
        )
        self.assertIsInstance(sensor, entity_mod.GreenelyEntity)
        self.assertTrue(sensor.has_entity_name)
        self.assertFalse(sensor.entity_registry_enabled_default)
        self.assertEqual(sensor.translation_key, "quarter_hourly_prices")
        self.assertEqual(sensor.unique_id, "123_quarter_hourly_prices")
        self.assertIsNone(sensor.device_class)
        self.assertIsNone(sensor._attr_icon)
        self.assertEqual(sensor.state_class, "measurement")
        self.assertEqual(sensor.native_unit_of_measurement, "EUR/kWh")
        self.assertEqual(sensor.suggested_display_precision, 2)
        self.assertEqual(
            sensor._combined_unrecorded_attributes,
            frozenset(
                {
                    "current_day",
                    "next_day",
                    "previous_day",
                    "price_ratio",
                    "reference_average",
                }
            ),
        )
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})

        coord.data = prices_mod.GreenelyPricesData(
            quarter_hourly_current_price=1.15,
            quarter_hourly_current_day=[
                {"date": "2026-11-29", "time": "10:15", "price": 1.15, "level": "normal"}
            ],
            quarter_hourly_next_day=[],
            quarter_hourly_previous_day=[
                {"date": "2026-11-28", "time": "23:45", "price": 0.85, "level": "cheap"}
            ],
            current_month=240,
        )
        self.assertEqual(sensor.native_value, 1.15)
        self.assertEqual(
            sensor.extra_state_attributes,
            {
                "current_day": [
                    {
                        "date": "2026-11-29",
                        "time": "10:15",
                        "price": 1.15,
                        "level": "normal",
                    }
                ],
                "next_day": [],
                "previous_day": [
                    {
                        "date": "2026-11-28",
                        "time": "23:45",
                        "price": 0.85,
                        "level": "cheap",
                    }
                ],
                "current_month": 240,
            },
        )

        coord.data = prices_mod.GreenelyPricesData(current_price=1.25)
        self.assertIsNone(sensor.native_value)
        self.assertEqual(
            sensor.extra_state_attributes,
            {"current_day": [], "next_day": [], "previous_day": []},
        )

    def test_quarter_hourly_price_level_sensor_enum_and_defaults(self) -> None:
        coord = MagicMock()
        coord.data = None
        sensor = sensor_mod.GreenelyPricesSensor(
            coord, "123", _desc_by_key("quarter_hourly_price_level")
        )
        self.assertIsInstance(sensor, entity_mod.GreenelyEntity)
        self.assertTrue(sensor.has_entity_name)
        self.assertFalse(sensor.entity_registry_enabled_default)
        self.assertEqual(sensor.translation_key, "quarter_hourly_price_level")
        self.assertEqual(sensor.unique_id, "123_quarter_hourly_price_level")
        self.assertEqual(sensor.device_class, "enum")
        self.assertEqual(
            sensor.options,
            ["very_cheap", "cheap", "normal", "expensive", "very_expensive"],
        )
        self.assertIsNone(sensor.state_class)
        self.assertIsNone(sensor.native_unit_of_measurement)
        self.assertIsNone(sensor._attr_icon)
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})

        coord.data = prices_mod.GreenelyPricesData(
            quarter_hourly_current_price=0.9,
            quarter_hourly_price_level="cheap",
            quarter_hourly_reference_average=1.2,
            quarter_hourly_price_ratio=0.75,
        )
        self.assertEqual(sensor.native_value, "cheap")
        self.assertEqual(
            sensor.extra_state_attributes,
            {"reference_average": 1.2, "price_ratio": 0.75},
        )

        coord.data = prices_mod.GreenelyPricesData(
            quarter_hourly_current_price=0.1,
            quarter_hourly_price_level="very_expensive",
            quarter_hourly_reference_average=-0.2,
            quarter_hourly_price_ratio=None,
        )
        self.assertEqual(sensor.native_value, "very_expensive")
        self.assertEqual(sensor.extra_state_attributes, {"reference_average": -0.2})

        coord.data = prices_mod.GreenelyPricesData()
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {})

    def test_parallel_updates_and_entity_availability(self) -> None:
        self.assertEqual(sensor_mod.PARALLEL_UPDATES, 0)

        stats_coord = MagicMock(last_update_success=True, data=None)
        prices_coord = MagicMock(last_update_success=True, data=None)
        sensors = [
            sensor_mod.GreenelyYesterdayUsageSensor(stats_coord, "123"),
            *(
                sensor_mod.GreenelyPricesSensor(prices_coord, "123", desc)
                for desc in sensor_mod.PRICES_SENSOR_DESCRIPTIONS
            ),
        ]
        for sensor in sensors:
            self.assertTrue(sensor.available)

        stats_coord.last_update_success = False
        prices_coord.last_update_success = False
        for sensor in sensors:
            self.assertFalse(sensor.available)

        stats_coord.last_update_success = True
        prices_coord.last_update_success = True
        for sensor in sensors:
            self.assertTrue(sensor.available)

    def test_async_setup_entry_respects_disabled_coordinators(self) -> None:
        hass = HomeAssistant()

        for stats_coord, prices_coord, expected_count in (
            (MagicMock(), None, 1),
            (None, MagicMock(), 4),
            (None, None, 0),
        ):
            entry = types.SimpleNamespace(
                title="Greenely Energy (Storgatan 1)",
                runtime_data=types.SimpleNamespace(
                    facility_id="123",
                    statistics_coordinator=stats_coord,
                    prices_coordinator=prices_coord,
                ),
            )
            added: list = []
            asyncio.run(
                sensor_mod.async_setup_entry(hass, entry, lambda ents: added.extend(ents))
            )
            self.assertEqual(len(added), expected_count)
            for entity in added:
                self.assertEqual(
                    entity._attr_device_info["name"],
                    "Greenely Energy (Storgatan 1)",
                )

        # Multi-facility setups produce distinct device names and identifiers
        entry_cabin = types.SimpleNamespace(
            title="Greenely Energy (Sommarstugan 4)",
            runtime_data=types.SimpleNamespace(
                facility_id="456",
                statistics_coordinator=MagicMock(),
                prices_coordinator=MagicMock(),
            ),
        )
        added_cabin: list = []
        asyncio.run(
            sensor_mod.async_setup_entry(
                hass, entry_cabin, lambda ents: added_cabin.extend(ents)
            )
        )
        self.assertEqual(len(added_cabin), 5)
        for entity in added_cabin:
            self.assertEqual(
                entity._attr_device_info["name"],
                "Greenely Energy (Sommarstugan 4)",
            )
            self.assertEqual(
                entity._attr_device_info["identifiers"],
                {("greenely_energy", "456")},
            )

        # Fallback to DEFAULT_CURRENCY and default device name when unset/blank
        hass_no_currency = HomeAssistant()
        hass_no_currency.config = types.SimpleNamespace(currency=None)
        entry_no_currency = types.SimpleNamespace(
            title="   ",
            runtime_data=types.SimpleNamespace(
                facility_id="123",
                statistics_coordinator=None,
                prices_coordinator=MagicMock(),
            ),
        )
        added_fallback: list = []
        asyncio.run(
            sensor_mod.async_setup_entry(
                hass_no_currency,
                entry_no_currency,
                lambda ents: added_fallback.extend(ents),
            )
        )
        self.assertEqual(added_fallback[0].native_unit_of_measurement, "SEK/kWh")
        self.assertEqual(
            added_fallback[0]._attr_device_info["name"], "Greenely Energy"
        )


if __name__ == "__main__":
    unittest.main()

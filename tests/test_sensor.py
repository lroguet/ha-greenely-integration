"""Tests for the Greenely Energy sensor platform."""

from __future__ import annotations

from datetime import date
import importlib
import unittest
from unittest.mock import MagicMock

try:
    from tests.common import install_ha_stubs
except ModuleNotFoundError:
    from common import install_ha_stubs

install_ha_stubs()

prices_mod = importlib.import_module("custom_components.greenely_energy.prices")
sensor_mod = importlib.import_module("custom_components.greenely_energy.sensor")
stats_mod = importlib.import_module("custom_components.greenely_energy.statistics")


class TestSensors(unittest.TestCase):
    """Tests for SensorEntity classes."""

    def test_yesterday_usage_sensor_reads_coordinator_data(self) -> None:
        coord = MagicMock()
        coord.data = stats_mod.GreenelyStatisticsData(
            yesterday_usage_kwh=33.094,
            yesterday_date=date(2026, 11, 27),
        )
        sensor = sensor_mod.GreenelyYesterdayUsageSensor(coord, "123")
        self.assertTrue(sensor.has_entity_name)
        self.assertEqual(sensor.translation_key, "yesterday_usage")
        self.assertEqual(sensor.unique_id, "123_yesterday_usage")
        self.assertEqual(sensor.device_class, "energy")
        self.assertEqual(sensor.native_unit_of_measurement, "kWh")
        self.assertIsNone(sensor.state_class)
        self.assertEqual(sensor.native_value, 33.094)
        self.assertEqual(sensor.extra_state_attributes, {"date": "2026-11-27"})

    def test_prices_sensor_attributes_and_none_when_missing(self) -> None:
        coord = MagicMock()
        coord.data = None
        sensor = sensor_mod.GreenelyPricesSensor(coord, "123", currency="SEK")
        self.assertTrue(sensor.has_entity_name)
        self.assertEqual(sensor.translation_key, "prices")
        self.assertEqual(sensor.unique_id, "123_prices")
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


if __name__ == "__main__":
    unittest.main()

"""Unit tests for Greenely native Long-Term Statistics and refactored sensors."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from enum import IntEnum
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

STOCKHOLM = ZoneInfo("Europe/Stockholm")


def _install_ha_stubs() -> None:
    """Install minimal Home Assistant stubs when running outside an HA venv."""
    if "httpx" not in sys.modules:
        httpx_mod = types.ModuleType("httpx")

        class HTTPError(Exception):
            pass

        class Codes:
            ok = 200

        httpx_mod.HTTPError = HTTPError  # type: ignore[attr-defined]
        httpx_mod.codes = Codes  # type: ignore[attr-defined]
        httpx_mod.Response = object  # type: ignore[attr-defined]
        httpx_mod.get = MagicMock()  # type: ignore[attr-defined]
        httpx_mod.post = MagicMock()  # type: ignore[attr-defined]
        sys.modules["httpx"] = httpx_mod

    if "homeassistant" in sys.modules:
        return

    def _pkg(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        return mod

    _pkg("homeassistant")
    _pkg("homeassistant.components")
    _pkg("homeassistant.components.recorder")
    _pkg("homeassistant.components.sensor")
    _pkg("homeassistant.helpers")
    _pkg("homeassistant.util")

    # homeassistant.const
    const_mod = types.ModuleType("homeassistant.const")

    class UnitOfEnergy:
        KILO_WATT_HOUR = "kWh"

    class Platform:
        SENSOR = "sensor"

    const_mod.UnitOfEnergy = UnitOfEnergy  # type: ignore[attr-defined]
    const_mod.Platform = Platform  # type: ignore[attr-defined]
    const_mod.CONF_EMAIL = "email"  # type: ignore[attr-defined]
    const_mod.CONF_PASSWORD = "password"  # type: ignore[attr-defined]
    sys.modules["homeassistant.const"] = const_mod

    # homeassistant.core
    core_mod = types.ModuleType("homeassistant.core")

    class HomeAssistant:
        config = types.SimpleNamespace(currency="SEK")

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    core_mod.HomeAssistant = HomeAssistant  # type: ignore[attr-defined]
    core_mod.ServiceCall = object  # type: ignore[attr-defined]
    core_mod.callback = lambda fn: fn  # type: ignore[attr-defined]
    sys.modules["homeassistant.core"] = core_mod

    # homeassistant.config_entries
    ce_mod = types.ModuleType("homeassistant.config_entries")

    class ConfigEntry:
        def __class_getitem__(cls, _item):
            return cls

    ce_mod.ConfigEntry = ConfigEntry  # type: ignore[attr-defined]
    sys.modules["homeassistant.config_entries"] = ce_mod

    # homeassistant.exceptions
    exc_mod = types.ModuleType("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    exc_mod.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]
    exc_mod.ConfigEntryNotReady = ConfigEntryNotReady  # type: ignore[attr-defined]
    sys.modules["homeassistant.exceptions"] = exc_mod

    # homeassistant.util.dt
    dt_mod = types.ModuleType("homeassistant.util.dt")
    dt_mod.get_default_time_zone = lambda: STOCKHOLM  # type: ignore[attr-defined]
    dt_mod.now = lambda tz=None: datetime.now(tz or STOCKHOLM)  # type: ignore[attr-defined]
    sys.modules["homeassistant.util.dt"] = dt_mod
    sys.modules["homeassistant.util"].dt = dt_mod  # type: ignore[attr-defined]

    # homeassistant.util.unit_conversion
    uc_mod = types.ModuleType("homeassistant.util.unit_conversion")

    class EnergyConverter:
        UNIT_CLASS = "energy"

    uc_mod.EnergyConverter = EnergyConverter  # type: ignore[attr-defined]
    sys.modules["homeassistant.util.unit_conversion"] = uc_mod

    # homeassistant.components.recorder
    rec_mod = sys.modules["homeassistant.components.recorder"]

    class _FakeRecorder:
        async def async_add_executor_job(self, func, *args):
            return func(*args)

    rec_mod.get_instance = lambda hass: _FakeRecorder()  # type: ignore[attr-defined]

    # homeassistant.components.recorder.models
    rec_models = types.ModuleType("homeassistant.components.recorder.models")

    class StatisticMeanType(IntEnum):
        NONE = 0
        ARITHMETIC = 1
        CIRCULAR = 2

    def StatisticData(**kwargs):
        return dict(kwargs)

    def StatisticMetaData(**kwargs):
        return dict(kwargs)

    rec_models.StatisticMeanType = StatisticMeanType  # type: ignore[attr-defined]
    rec_models.StatisticData = StatisticData  # type: ignore[attr-defined]
    rec_models.StatisticMetaData = StatisticMetaData  # type: ignore[attr-defined]
    sys.modules["homeassistant.components.recorder.models"] = rec_models

    # homeassistant.components.recorder.statistics
    rec_stats = types.ModuleType("homeassistant.components.recorder.statistics")
    rec_stats.async_add_external_statistics = MagicMock()  # type: ignore[attr-defined]
    rec_stats.get_last_statistics = MagicMock(return_value={})  # type: ignore[attr-defined]
    sys.modules["homeassistant.components.recorder.statistics"] = rec_stats

    # homeassistant.helpers.update_coordinator
    uc_coord = types.ModuleType("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(
            self, hass, logger, *, name, update_interval=None, config_entry=None
        ):
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.config_entry = config_entry
            self._listeners = []

        def async_add_listener(self, update_callback):
            self._listeners.append(update_callback)

            def _remove():
                if update_callback in self._listeners:
                    self._listeners.remove(update_callback)

            return _remove

        async def async_refresh(self):
            return await self._async_update_data()

        async def async_shutdown(self):
            return None

    uc_coord.UpdateFailed = UpdateFailed  # type: ignore[attr-defined]
    uc_coord.DataUpdateCoordinator = DataUpdateCoordinator  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.update_coordinator"] = uc_coord

    # homeassistant.components.sensor
    sensor_mod = sys.modules["homeassistant.components.sensor"]

    class SensorDeviceClass:
        ENERGY = "energy"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL = "total"
        TOTAL_INCREASING = "total_increasing"

    class SensorEntity:
        _attr_name = None
        _attr_icon = None
        _attr_unique_id = None
        _attr_device_class = None
        _attr_native_unit_of_measurement = None
        _attr_state_class = None
        _attr_native_value = None

        @property
        def name(self):
            return self._attr_name

        @property
        def native_value(self):
            return self._attr_native_value

        @property
        def state_class(self):
            return self._attr_state_class

        @property
        def device_class(self):
            return self._attr_device_class

        @property
        def native_unit_of_measurement(self):
            return self._attr_native_unit_of_measurement

        @property
        def unique_id(self):
            return self._attr_unique_id

    sensor_mod.SensorDeviceClass = SensorDeviceClass  # type: ignore[attr-defined]
    sensor_mod.SensorStateClass = SensorStateClass  # type: ignore[attr-defined]
    sensor_mod.SensorEntity = SensorEntity  # type: ignore[attr-defined]

    # homeassistant.helpers.device_registry & entity_platform & config_validation
    dr_mod = types.ModuleType("homeassistant.helpers.device_registry")

    class DeviceEntryType:
        SERVICE = "service"

    class DeviceInfo(dict):
        pass

    dr_mod.DeviceEntryType = DeviceEntryType  # type: ignore[attr-defined]
    dr_mod.DeviceInfo = DeviceInfo  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.device_registry"] = dr_mod

    ep_mod = types.ModuleType("homeassistant.helpers.entity_platform")
    ep_mod.AddEntitiesCallback = object  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.entity_platform"] = ep_mod

    cv_mod = types.ModuleType("homeassistant.helpers.config_validation")
    cv_mod.string = str  # type: ignore[attr-defined]
    cv_mod.boolean = bool  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.config_validation"] = cv_mod

    notify_mod = types.ModuleType("homeassistant.components.notify")
    notify_mod.DOMAIN = "notify"  # type: ignore[attr-defined]
    sys.modules["homeassistant.components.notify"] = notify_mod

    if "voluptuous" not in sys.modules:
        vol_mod = types.ModuleType("voluptuous")
        vol_mod.Schema = lambda x: x  # type: ignore[attr-defined]
        vol_mod.Required = lambda x, **kw: x  # type: ignore[attr-defined]
        vol_mod.Optional = lambda x, **kw: x  # type: ignore[attr-defined]
        vol_mod.All = lambda *x: x  # type: ignore[attr-defined]
        vol_mod.Coerce = lambda x: x  # type: ignore[attr-defined]
        vol_mod.Range = lambda **kw: kw  # type: ignore[attr-defined]
        sys.modules["voluptuous"] = vol_mod


_install_ha_stubs()

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

api_mod = importlib.import_module("custom_components.greenely.api")
init_mod = importlib.import_module("custom_components.greenely")
sensor_mod = importlib.import_module("custom_components.greenely.sensor")
stats_mod = importlib.import_module("custom_components.greenely.statistics")


class TestStatisticsHelpers(unittest.TestCase):
    """Tests for timestamp parsing, DST handling, and StatisticData construction."""

    def test_sanitize_and_make_statistic_id(self) -> None:
        self.assertEqual(
            stats_mod.make_statistic_id("12345", "electricity_consumption"),
            "greenely:12345_electricity_consumption",
        )
        self.assertEqual(
            stats_mod.make_statistic_id("My-Facility #1", "electricity_consumption"),
            "greenely:my_facility_1_electricity_consumption",
        )

    def test_build_energy_metadata_modern(self) -> None:
        meta = stats_mod.build_energy_metadata(
            "greenely:123_electricity_consumption",
            "Greenely 123 Electricity Consumption",
        )
        self.assertEqual(meta["source"], "greenely")
        self.assertEqual(meta["statistic_id"], "greenely:123_electricity_consumption")
        self.assertEqual(meta["unit_of_measurement"], "kWh")
        self.assertEqual(meta["unit_class"], "energy")
        self.assertTrue(meta["has_sum"])
        self.assertEqual(meta["mean_type"], 0)
        self.assertNotIn("has_mean", meta)

    def test_build_cost_metadata_modern(self) -> None:
        meta = stats_mod.build_cost_metadata(
            "greenely:123_electricity_cost",
            "Greenely 123 Electricity Cost",
            currency="SEK",
        )
        self.assertEqual(meta["source"], "greenely")
        self.assertEqual(meta["statistic_id"], "greenely:123_electricity_cost")
        self.assertEqual(meta["unit_of_measurement"], "SEK")
        self.assertIsNone(meta["unit_class"])
        self.assertTrue(meta["has_sum"])
        self.assertEqual(meta["mean_type"], 0)
        self.assertNotIn("has_mean", meta)

    def test_parse_hourly_cost_entries_allows_negative_spot_prices(self) -> None:
        response = {
            "0": {"localtime": "2026-11-27 00:00", "cost": 150000},  # 1.50 SEK
            "1": {"localtime": "2026-11-27 01:00", "cost": -25000},  # -0.25 SEK
            "2": {"localtime": "2026-11-27 02:00", "cost": None},
        }
        entries = stats_mod.parse_hourly_entries(
            response,
            "cost",
            STOCKHOLM,
            scale_divisor=stats_mod.COST_SCALE_DIVISOR,
            allow_negative=True,
        )
        self.assertEqual(
            entries,
            [
                (datetime(2026, 11, 26, 23, 0, tzinfo=UTC), 1.5),
                (datetime(2026, 11, 27, 0, 0, tzinfo=UTC), -0.25),
            ],
        )
        rows = stats_mod.build_statistic_data(entries, None, 0.0)
        self.assertEqual(rows[-1]["sum"], 1.25)

    def test_parse_hourly_entries_dst_spring_and_fall(self) -> None:
        response = {
            "0": {"localtime": "2026-03-29 01:00", "usage": 817},
            "1": {"localtime": "2026-03-29 03:00", "usage": 823},
            "2": {"localtime": "2026-10-25 01:00", "usage": 1000},
            "3": {"localtime": "2026-10-25 02:00", "usage": 1200},  # CEST (+02:00)
            "4": {"localtime": "2026-10-25 02:00", "usage": 1300},  # CET (+01:00)
            "5": {"localtime": "2026-10-25 03:00", "usage": 1400},
            "6": {"localtime": "2026-10-25 04:00", "usage": None},
            "7": {"localtime": "2026-10-25 05:00", "usage": 500, "is_complete": False},
        }
        entries = stats_mod.parse_hourly_entries(response, "usage", STOCKHOLM)
        self.assertEqual(
            entries,
            [
                (datetime(2026, 3, 29, 0, 0, tzinfo=UTC), 0.817),
                (datetime(2026, 3, 29, 1, 0, tzinfo=UTC), 0.823),
                (datetime(2026, 10, 24, 23, 0, tzinfo=UTC), 1.0),
                (datetime(2026, 10, 25, 0, 0, tzinfo=UTC), 1.2),
                (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), 1.3),
                (datetime(2026, 10, 25, 2, 0, tzinfo=UTC), 1.4),
            ],
        )

    def test_parse_hourly_entries_epoch_and_iso_utc_keys(self) -> None:
        ts1 = int(datetime(2026, 10, 25, 0, 0, tzinfo=UTC).timestamp())
        ts2 = int(datetime(2026, 10, 25, 1, 0, tzinfo=UTC).timestamp())
        response = {
            str(ts1): {"localtime": "2026-10-25 02:00", "usage": 1200},
            str(ts2): {"localtime": "2026-10-25 02:00", "usage": 1300},
            "2026-10-25T02:00:00Z": {"localtime": "2026-10-25 03:00", "usage": 1400},
        }
        entries = stats_mod.parse_hourly_entries(response, "usage", STOCKHOLM)
        self.assertEqual(
            entries,
            [
                (datetime(2026, 10, 25, 0, 0, tzinfo=UTC), 1.2),
                (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), 1.3),
                (datetime(2026, 10, 25, 2, 0, tzinfo=UTC), 1.4),
            ],
        )

    def test_build_statistic_data_initial_and_incremental(self) -> None:
        entries = [
            (datetime(2025, 11, 27, 23, 0, tzinfo=UTC), 0.866),
            (datetime(2025, 11, 28, 0, 0, tzinfo=UTC), 0.91),
            (datetime(2025, 11, 28, 1, 0, tzinfo=UTC), 0.889),
        ]

        initial = stats_mod.build_statistic_data(entries[:2], None, 0.0)
        self.assertEqual(len(initial), 3)  # anchor + 2 hours
        self.assertEqual(initial[0]["start"], datetime(2025, 11, 27, 22, 0, tzinfo=UTC))
        self.assertEqual(initial[0]["sum"], 0.0)
        self.assertEqual(initial[1]["sum"], 0.866)
        self.assertEqual(initial[2]["sum"], 1.776)

        last_ts = int(initial[-1]["start"].timestamp())
        incremental = stats_mod.build_statistic_data(entries, last_ts, initial[-1]["sum"])
        self.assertEqual(len(incremental), 1)
        self.assertEqual(incremental[0]["start"], datetime(2025, 11, 28, 1, 0, tzinfo=UTC))
        self.assertEqual(incremental[0]["sum"], 2.665)

        # Idempotent re-run returns empty list
        again = stats_mod.build_statistic_data(
            entries,
            int(incremental[-1]["start"].timestamp()),
            incremental[-1]["sum"],
        )
        self.assertEqual(again, [])


class TestStatisticsCoordinator(unittest.TestCase):
    """Tests for chunked backfill, up-to-date skip, incremental sync, and error safety."""

    def test_initial_chunked_backfill_and_up_to_date_skip(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True

        requested_chunks: list[tuple[date, date]] = []

        def fake_get_usage(start: date, end: date, hourly: bool):
            self.assertTrue(hourly)
            requested_chunks.append((start, end))
            if end == date(2026, 11, 29):
                return {
                    "0": {"localtime": "2026-11-28 12:00", "usage": 1000},
                    "1": {"localtime": "2026-11-28 13:00", "usage": 2500},
                    # In-progress current hour (14:00 CET at 14:51) must be excluded:
                    "2": {"localtime": "2026-11-28 14:00", "usage": 400},
                    # Future hour must be excluded:
                    "3": {"localtime": "2026-11-28 15:00", "usage": None},
                }
            return {}

        api.get_usage.side_effect = fake_get_usage
        api.get_cost.return_value = {}

        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
            include_production=False,
        )

        fixed_now = datetime(2026, 11, 28, 14, 51, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord._async_update_data())

        # 366-day range (Nov 28 2025 -> Nov 29 2026) split into 5 chunks of <= 90 days
        self.assertEqual(len(requested_chunks), 5)
        self.assertEqual(requested_chunks[0][0], date(2025, 11, 28))
        self.assertEqual(requested_chunks[-1][1], date(2026, 11, 29))

        add_mock.assert_called_once()
        _, metadata, rows = add_mock.call_args.args
        self.assertEqual(metadata["statistic_id"], "greenely:999_electricity_consumption")
        # Anchor + 12:00 + 13:00 (14:00 in-progress excluded!)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[-1]["start"], datetime(2026, 11, 28, 12, 0, tzinfo=UTC))
        self.assertEqual(rows[-1]["sum"], 3.5)

        # Second refresh in the same hour: last_stats already reaches 13:00 CET
        # (current completed hour before 14:51 CET) -> skips calling Greenely API!
        api.get_usage.reset_mock()
        add_mock.reset_mock()
        last_ts = rows[-1]["start"].timestamp()

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                stats_mod,
                "get_last_statistics",
                return_value={
                    "greenely:999_electricity_consumption": [
                        {"start": last_ts, "sum": 3.5}
                    ]
                },
            ),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord._async_update_data())

        api.get_usage.assert_not_called()
        add_mock.assert_not_called()

    def test_failed_chunk_raises_update_failed_without_partial_write(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_usage.side_effect = [{"0": {"localtime": "2026-01-01 00:00", "usage": 500}}, None]

        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=180,
        )

        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            with self.assertRaises(UpdateFailed):
                asyncio.run(coord._async_update_data())

        add_mock.assert_not_called()

    def test_solar_production_series_synced_when_enabled(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.get_cost.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "cost": 225000}
        }
        api.get_produced_electricity.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "value": 3200}
        }

        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
            include_production=True,
        )

        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord._async_update_data())

        self.assertEqual(add_mock.call_count, 3)
        stat_ids = [call.args[1]["statistic_id"] for call in add_mock.call_args_list]
        self.assertEqual(
            stat_ids,
            [
                "greenely:42_electricity_consumption",
                "greenely:42_electricity_cost",
                "greenely:42_electricity_production",
            ],
        )
        self.assertEqual(add_mock.call_args_list[1].args[2][-1]["sum"], 2.25)
        self.assertEqual(add_mock.call_args_list[2].args[2][-1]["sum"], 3.2)

    def test_cost_fetch_failure_does_not_break_consumption_sync(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.get_cost.return_value = None

        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )

        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord._async_update_data())

        add_mock.assert_called_once()
        self.assertEqual(
            add_mock.call_args.args[1]["statistic_id"],
            "greenely:42_electricity_consumption",
        )


class TestSensorsAndApi(unittest.TestCase):
    """Tests for refactored SensorEntity classes and API fixes."""

    def test_usage_sensors_drop_invalid_legacy_attributes(self) -> None:
        api = MagicMock()
        daily = sensor_mod.GreenelyDailyUsageSensor(
            "Greenely Daily Usage", api, "123", 10, "%b %d %Y", "%H:%M"
        )
        hourly = sensor_mod.GreenelyHourlyUsageSensor(
            "Greenely Hourly Usage", api, "123", 1, "%b %d %Y", "%H:%M"
        )
        produced = sensor_mod.GreenelyDailyProducedElecticitySensor(
            "Greenely Daily Produced Electricity", api, "123", 10, "%b %d %Y", "%H:%M"
        )

        for entity in (daily, hourly, produced):
            self.assertIsNone(entity.state_class)
            self.assertEqual(entity.device_class, "energy")
            self.assertEqual(entity.native_unit_of_measurement, "kWh")
            self.assertNotIn("state_class", entity.extra_state_attributes)
            self.assertNotIn("last_reset", entity.extra_state_attributes)

    def test_api_get_facility_id_picks_primary(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "data": [
                {"id": 111, "is_primary": False},
                {"id": 222, "is_primary": True},
            ]
        }
        with patch.object(client, "_get", return_value=fake_response):
            self.assertEqual(client.get_facility_id(), "222")

    def test_api_get_usage_zero_pads_dates(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {"data": {}}
        with patch.object(client, "_get", return_value=fake_response) as mock_get:
            client.get_usage(date(2026, 3, 5), date(2026, 3, 9), True)
        called_url = mock_get.call_args.args[0]
        self.assertIn("?from=2026-03-05&to=2026-03-09&resolution=hourly", called_url)

    def test_api_get_cost_falls_back_without_operation_sum(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        bad = MagicMock(status_code=400, text="bad request")
        ok = MagicMock(status_code=200)
        ok.json.return_value = {"data": {"0": {"localtime": "2026-03-05 00:00", "cost": 100000}}}
        with patch.object(client, "_get", side_effect=[bad, ok]) as mock_get:
            res = client.get_cost(date(2026, 3, 5), date(2026, 3, 6), True)
        self.assertIn("0", res)
        self.assertEqual(mock_get.call_count, 2)
        self.assertIn("unit=currency&operation=sum", mock_get.call_args_list[0].args[0])
        self.assertTrue(
            mock_get.call_args_list[1].args[0].endswith("resolution=hourly&unit=currency")
        )

    def test_setup_entry_registers_coordinator_listener_and_cleans_up(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()
        hass.services = MagicMock()
        hass.services.has_service.return_value = True

        async def _forward(_entry, _platforms):
            return None

        async def _unload(_entry, _platforms):
            return True

        hass.config_entries.async_forward_entry_setups = _forward
        hass.config_entries.async_unload_platforms = _unload

        unload_callbacks: list = []

        class FakeEntry:
            entry_id = "entry_1"
            data = {"email": "a@b.se", "password": "pw", "facility_id": 1234}
            options = {"energy_statistics": True, "statistics_backfill_days": 30}
            runtime_data = None

            def async_on_unload(self, cb):
                unload_callbacks.append(cb)

            def add_update_listener(self, cb):
                return lambda: None

        entry = FakeEntry()
        fake_api = MagicMock()
        fake_api.check_auth.return_value = True
        fake_api.get_usage.return_value = {}
        fake_api.get_cost.return_value = {}

        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics"),
        ):
            ok = asyncio.run(init_mod.async_setup_entry(hass, entry))
            self.assertTrue(ok)
            coord = entry.runtime_data.statistics_coordinator
            self.assertIsNotNone(coord)
            self.assertEqual(len(coord._listeners), 1)
            self.assertIs(coord.config_entry, entry)

            unloaded = asyncio.run(init_mod.async_unload_entry(hass, entry))
            self.assertTrue(unloaded)
            for cb in unload_callbacks:
                cb()
            self.assertEqual(len(coord._listeners), 0)


if __name__ == "__main__":
    unittest.main()

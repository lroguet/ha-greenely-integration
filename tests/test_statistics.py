"""Unit tests for Greenely hourly Long-Term Statistics, sensors, and API client."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from enum import IntEnum
import importlib
import json
from pathlib import Path
import struct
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

    class ConfigFlow:
        def __init_subclass__(cls, *, domain=None, **kwargs):
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def __init__(self):
            self.hass = None
            self.unique_id = None
            self._reauth_entry = None

        async def async_set_unique_id(self, unique_id):
            self.unique_id = unique_id

        def _abort_if_unique_id_configured(self):
            return None

        def _get_reauth_entry(self):
            return self._reauth_entry

        def async_abort(self, *, reason):
            return {"type": "abort", "reason": reason}

        def async_update_reload_and_abort(
            self, entry, *, data_updates=None, reason="reauth_successful"
        ):
            if data_updates:
                entry.data = {**entry.data, **data_updates}
            return {
                "type": "abort",
                "reason": reason,
                "entry": entry,
                "data_updates": data_updates,
            }

        def async_show_form(self, *, step_id, data_schema, errors=None):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(self, *, title, data, options=None):
            return {
                "type": "create_entry",
                "title": title,
                "data": data,
                "options": options,
            }

    class OptionsFlow:
        config_entry = None

        def async_show_form(self, *, step_id, data_schema, errors=None):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(self, *, title, data):
            return {"type": "create_entry", "title": title, "data": data}

    ce_mod.ConfigEntry = ConfigEntry  # type: ignore[attr-defined]
    ce_mod.ConfigFlow = ConfigFlow  # type: ignore[attr-defined]
    ce_mod.ConfigFlowResult = dict  # type: ignore[attr-defined]
    ce_mod.OptionsFlow = OptionsFlow  # type: ignore[attr-defined]
    sys.modules["homeassistant.config_entries"] = ce_mod

    # homeassistant.exceptions
    exc_mod = types.ModuleType("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    exc_mod.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]
    exc_mod.ConfigEntryNotReady = ConfigEntryNotReady  # type: ignore[attr-defined]
    exc_mod.ConfigEntryAuthFailed = ConfigEntryAuthFailed  # type: ignore[attr-defined]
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
    rec_stats.statistics_during_period = MagicMock(return_value={})  # type: ignore[attr-defined]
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
            self.data = None
            self._listeners = []

        def async_add_listener(self, update_callback):
            self._listeners.append(update_callback)

            def _remove():
                if update_callback in self._listeners:
                    self._listeners.remove(update_callback)

            return _remove

        async def async_refresh(self):
            self.data = await self._async_update_data()
            return self.data

        async def async_config_entry_first_refresh(self):
            try:
                self.data = await self._async_update_data()
            except UpdateFailed as err:
                raise ConfigEntryNotReady(str(err)) from err
            return self.data

        async def async_shutdown(self):
            return None

    class CoordinatorEntity:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

    uc_coord.UpdateFailed = UpdateFailed  # type: ignore[attr-defined]
    uc_coord.DataUpdateCoordinator = DataUpdateCoordinator  # type: ignore[attr-defined]
    uc_coord.CoordinatorEntity = CoordinatorEntity  # type: ignore[attr-defined]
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
        _attr_has_entity_name = False
        _attr_translation_key = None
        _attr_icon = None
        _attr_unique_id = None
        _attr_device_class = None
        _attr_native_unit_of_measurement = None
        _attr_state_class = None
        _attr_native_value = None
        _attr_device_info = None

        @property
        def name(self):
            return self._attr_name

        @property
        def has_entity_name(self):
            return self._attr_has_entity_name

        @property
        def translation_key(self):
            return self._attr_translation_key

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

    if "voluptuous" not in sys.modules:
        vol_mod = types.ModuleType("voluptuous")

        class _Marker:
            def __init__(self, schema, default=None):
                self.schema = schema
                self.default = default

            def __hash__(self):
                return hash((self.schema, self.default))

            def __eq__(self, other):
                return isinstance(other, _Marker) and (self.schema, self.default) == (
                    other.schema,
                    other.default,
                )

        vol_mod.Schema = lambda x: x  # type: ignore[attr-defined]
        vol_mod.Required = lambda x, **kw: _Marker(x, kw.get("default"))  # type: ignore[attr-defined]
        vol_mod.Optional = lambda x, **kw: _Marker(x, kw.get("default"))  # type: ignore[attr-defined]
        vol_mod.In = lambda container: ("in", container)  # type: ignore[attr-defined]
        vol_mod.All = lambda *x: x  # type: ignore[attr-defined]
        vol_mod.Coerce = lambda x: x  # type: ignore[attr-defined]
        vol_mod.Range = lambda **kw: kw  # type: ignore[attr-defined]
        sys.modules["voluptuous"] = vol_mod


_install_ha_stubs()

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

api_mod = importlib.import_module("custom_components.greenely_energy.api")
cf_mod = importlib.import_module("custom_components.greenely_energy.config_flow")
init_mod = importlib.import_module("custom_components.greenely_energy")
prices_mod = importlib.import_module("custom_components.greenely_energy.prices")
sensor_mod = importlib.import_module("custom_components.greenely_energy.sensor")
stats_mod = importlib.import_module("custom_components.greenely_energy.statistics")


class TestStatisticsHelpers(unittest.TestCase):
    """Tests for timestamp parsing, DST handling, and StatisticData construction."""

    def test_sanitize_and_make_statistic_id(self) -> None:
        self.assertEqual(
            stats_mod.make_statistic_id("12345", "electricity_consumption"),
            "greenely_energy:12345_electricity_consumption",
        )
        self.assertEqual(
            stats_mod.make_statistic_id("My-Facility #1", "electricity_consumption"),
            "greenely_energy:my_facility_1_electricity_consumption",
        )

    def test_build_energy_metadata_modern(self) -> None:
        meta = stats_mod.build_energy_metadata(
            "greenely_energy:123_electricity_consumption",
            "Greenely Energy 123 Electricity Consumption",
        )
        self.assertEqual(meta["source"], "greenely_energy")
        self.assertEqual(
            meta["statistic_id"], "greenely_energy:123_electricity_consumption"
        )
        self.assertEqual(meta["unit_of_measurement"], "kWh")
        self.assertEqual(meta["unit_class"], "energy")
        self.assertTrue(meta["has_sum"])
        self.assertEqual(meta["mean_type"], 0)
        self.assertNotIn("has_mean", meta)

    def test_build_cost_metadata_modern(self) -> None:
        meta = stats_mod.build_cost_metadata(
            "greenely_energy:123_electricity_cost",
            "Greenely Energy 123 Electricity Cost",
            currency="SEK",
        )
        self.assertEqual(meta["source"], "greenely_energy")
        self.assertEqual(meta["statistic_id"], "greenely_energy:123_electricity_cost")
        self.assertEqual(meta["unit_of_measurement"], "SEK")
        self.assertIsNone(meta["unit_class"])
        self.assertTrue(meta["has_sum"])
        self.assertEqual(meta["mean_type"], 0)
        self.assertNotIn("has_mean", meta)

    def test_parse_hourly_cost_entries_allows_negative_spot_prices(self) -> None:
        response = {
            "0": {"localtime": "2026-11-27 00:00", "cost": 150000},
            "1": {"localtime": "2026-11-27 01:00", "cost": -25000},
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
        # Verify summing all local hours on DST fall-back day (25h day)
        self.assertEqual(
            stats_mod.sum_entries_for_local_date(entries, date(2026, 10, 25), STOCKHOLM),
            4.9,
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

        again = stats_mod.build_statistic_data(
            entries,
            int(incremental[-1]["start"].timestamp()),
            incremental[-1]["sum"],
        )
        self.assertEqual(again, [])


class TestStatisticsCoordinator(unittest.TestCase):
    """Tests for chunked backfill, yesterday total, up-to-date skip, and errors."""

    def test_initial_chunked_backfill_yesterday_total_and_up_to_date_skip(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True

        requested_chunks: list[tuple[date, date]] = []

        def fake_get_hourly_usage(start: date, end: date):
            requested_chunks.append((start, end))
            if end == date(2026, 11, 29):
                return {
                    "0": {"localtime": "2026-11-27 22:00", "usage": 1100},
                    "1": {"localtime": "2026-11-27 23:00", "usage": 1400},
                    "2": {"localtime": "2026-11-28 12:00", "usage": 1000},
                    "3": {"localtime": "2026-11-28 13:00", "usage": 2500},
                    # In-progress current hour (14:00 CET at 14:51) must be excluded:
                    "4": {"localtime": "2026-11-28 14:00", "usage": 400},
                    # Future hour must be excluded:
                    "5": {"localtime": "2026-11-28 15:00", "usage": None},
                }
            return {}

        api.get_hourly_usage.side_effect = fake_get_hourly_usage
        api.get_hourly_cost.return_value = {}

        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
        )

        fixed_now = datetime(2026, 11, 28, 14, 51, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            data = asyncio.run(coord.async_refresh())

        # 366-day range (Nov 28 2025 -> Nov 29 2026) split into 5 chunks of <= 90 days
        self.assertEqual(len(requested_chunks), 5)
        self.assertEqual(requested_chunks[0][0], date(2025, 11, 28))
        self.assertEqual(requested_chunks[-1][1], date(2026, 11, 29))

        # Yesterday (Nov 27) total derived from hourly entries without extra API calls!
        self.assertEqual(data.yesterday_date, date(2026, 11, 27))
        self.assertEqual(data.yesterday_usage_kwh, 2.5)

        add_mock.assert_called_once()
        _, metadata, rows = add_mock.call_args.args
        self.assertEqual(
            metadata["statistic_id"], "greenely_energy:999_electricity_consumption"
        )
        # Anchor + Nov 27 (22:00, 23:00) + Nov 28 (12:00, 13:00); 14:00 excluded!
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[-1]["start"], datetime(2026, 11, 28, 12, 0, tzinfo=UTC))
        self.assertEqual(rows[-1]["sum"], 6.0)

        # Fresh coordinator (simulating HA restart) when already caught up:
        # skips API call AND falls back to recorder statistics_during_period for yesterday!
        api.get_hourly_usage.reset_mock()
        add_mock.reset_mock()
        last_ts = rows[-1]["start"].timestamp()

        fresh_coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
        )
        period_mock = MagicMock(
            return_value={
                "greenely_energy:999_electricity_consumption": [{"change": 33.094}]
            }
        )

        with (
            patch.object(stats_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                stats_mod,
                "get_last_statistics",
                return_value={
                    "greenely_energy:999_electricity_consumption": [
                        {"start": last_ts, "sum": 6.0}
                    ]
                },
            ),
            patch.object(stats_mod, "statistics_during_period", period_mock),
            patch.object(stats_mod, "async_add_external_statistics", add_mock),
        ):
            restarted_data = asyncio.run(fresh_coord.async_refresh())

        api.get_hourly_usage.assert_not_called()
        add_mock.assert_not_called()
        period_mock.assert_called_once()
        self.assertEqual(restarted_data.yesterday_usage_kwh, 33.094)
        self.assertEqual(restarted_data.yesterday_date, date(2026, 11, 27))

    def test_failed_chunk_raises_update_failed_without_partial_write(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_hourly_usage.side_effect = [
            {"0": {"localtime": "2026-01-01 00:00", "usage": 500}},
            None,
        ]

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

    def test_consumption_and_cost_synced_together(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.get_hourly_cost.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "cost": 225000}
        }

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

        self.assertEqual(add_mock.call_count, 2)
        stat_ids = [call.args[1]["statistic_id"] for call in add_mock.call_args_list]
        self.assertEqual(
            stat_ids,
            [
                "greenely_energy:42_electricity_consumption",
                "greenely_energy:42_electricity_cost",
            ],
        )
        self.assertEqual(add_mock.call_args_list[0].args[2][-1]["sum"], 1.5)
        self.assertEqual(add_mock.call_args_list[1].args[2][-1]["sum"], 2.25)

    def test_cost_fetch_failure_does_not_break_consumption_sync(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.get_hourly_cost.return_value = None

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
            "greenely_energy:42_electricity_consumption",
        )

    def test_auth_error_raises_config_entry_auth_failed(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.ensure_auth.side_effect = api_mod.GreenelyAuthError("rejected")
        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        with self.assertRaises(ConfigEntryAuthFailed):
            asyncio.run(coord._async_update_data())

    def test_connection_error_raises_update_failed(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.ensure_auth.side_effect = api_mod.GreenelyConnectionError("timeout")
        coord = stats_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        with self.assertRaises(UpdateFailed):
            asyncio.run(coord._async_update_data())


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


class TestSensorsAndApi(unittest.TestCase):
    """Tests for refactored SensorEntity classes, setup, and API methods."""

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

    def test_api_ensure_auth_distinguishes_auth_and_connection_errors(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")

        # 401 on login -> GreenelyAuthError (and check_auth returns False)
        unauth = MagicMock(status_code=401, text="Unauthorized")
        with patch.object(api_mod.httpx, "post", return_value=unauth):
            with self.assertRaises(api_mod.GreenelyAuthError):
                client.ensure_auth()
            self.assertFalse(client.check_auth())

        # 503 on login -> GreenelyConnectionError (not auth error)
        unavailable = MagicMock(status_code=503, text="Service Unavailable")
        with (
            patch.object(api_mod.httpx, "post", return_value=unavailable),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            client.ensure_auth()

        # Network error -> GreenelyConnectionError
        with (
            patch.object(
                api_mod.httpx, "post", side_effect=api_mod.httpx.HTTPError("timeout")
            ),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            client.ensure_auth()

        # 200 on login sets JWT; subsequent 503 on checkauth raises ConnectionError
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": "tok123"}
        with patch.object(api_mod.httpx, "post", return_value=ok_login):
            client.ensure_auth()
        self.assertEqual(client._jwt, "JWT tok123")

        with (
            patch.object(client, "_get", return_value=unavailable),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            client.ensure_auth()

        # Expired JWT (401 on checkauth) triggers re-login
        expired = MagicMock(status_code=401, text="expired")
        with (
            patch.object(client, "_get", return_value=expired),
            patch.object(api_mod.httpx, "post", return_value=ok_login) as mock_post,
        ):
            client.ensure_auth()
        mock_post.assert_called_once()

    def test_api_spot_price_and_monthly_cost_use_reference_date(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        ok = MagicMock(status_code=200)
        ok.json.return_value = {"data": {}}

        with patch.object(client, "_get", return_value=ok) as mock_get:
            client.get_spot_price(date(2026, 11, 29))
            client.get_monthly_cost(date(2026, 11, 29))

        self.assertIn(
            "/555/spot-price?from=2026-11-28&to=2026-12-01&resolution=hourly",
            mock_get.call_args_list[0].args[0],
        )
        self.assertIn(
            "/555/consumption?from=2026-11-01&to=2026-12-01&resolution=daily&unit=currency&operation=sum",
            mock_get.call_args_list[1].args[0],
        )

        # Returns None on error so coordinators mark entities unavailable
        with patch.object(client, "_get", return_value=None):
            self.assertIsNone(client.get_spot_price(date(2026, 11, 29)))
            self.assertIsNone(client.get_monthly_cost(date(2026, 11, 29)))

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

    def test_api_get_hourly_usage_zero_pads_dates(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {"data": {}}
        with patch.object(client, "_get", return_value=fake_response) as mock_get:
            client.get_hourly_usage(date(2026, 3, 5), date(2026, 3, 9))
        called_url = mock_get.call_args.args[0]
        self.assertIn("?from=2026-03-05&to=2026-03-09&resolution=hourly", called_url)

    def test_api_get_hourly_cost_falls_back_without_operation_sum(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        bad = MagicMock(status_code=400, text="bad request")
        ok = MagicMock(status_code=200)
        ok.json.return_value = {
            "data": {"0": {"localtime": "2026-03-05 00:00", "cost": 100000}}
        }
        with patch.object(client, "_get", side_effect=[bad, ok]) as mock_get:
            res = client.get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6))
        self.assertIn("0", res)
        self.assertEqual(mock_get.call_count, 2)
        self.assertIn("unit=currency&operation=sum", mock_get.call_args_list[0].args[0])
        self.assertTrue(
            mock_get.call_args_list[1].args[0].endswith("resolution=hourly&unit=currency")
        )

    def test_setup_entry_creates_only_yesterday_usage_and_prices_sensors(self) -> None:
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
            patch.object(stats_mod, "get_last_statistics", return_value={}),
            patch.object(stats_mod, "statistics_during_period", return_value={}),
            patch.object(stats_mod, "async_add_external_statistics"),
        ):
            ok = asyncio.run(init_mod.async_setup_entry(hass, entry))
            self.assertTrue(ok)
            coord = entry.runtime_data.statistics_coordinator
            prices_coord = entry.runtime_data.prices_coordinator
            self.assertIsNotNone(coord)
            self.assertIsNotNone(prices_coord)
            self.assertEqual(len(coord._listeners), 1)
            self.assertIs(coord.config_entry, entry)
            self.assertIs(prices_coord.config_entry, entry)
            self.assertEqual(
                [type(e).__name__ for e in added_entities],
                ["GreenelyYesterdayUsageSensor", "GreenelyPricesSensor"],
            )

            unloaded = asyncio.run(init_mod.async_unload_entry(hass, entry))
            self.assertTrue(unloaded)
            for cb in unload_callbacks:
                cb()
            self.assertEqual(len(coord._listeners), 0)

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


class TestConfigFlow(unittest.TestCase):
    """Tests for the two-step email/password -> facility selection config flow."""

    def test_two_step_flow_fetches_facilities_and_creates_entry(self) -> None:
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()

        fake_api = MagicMock()
        fake_api.check_auth.return_value = True
        fake_api.get_facility_ids.return_value = [
            {
                "id": 100,
                "street": "Sommarstugan 4",
                "zip_code": "123 45",
                "city": "Gotland",
                "is_primary": False,
            },
            {
                "id": 200,
                "street": "Storgatan 1",
                "zip_code": "111 22",
                "city": "Stockholm",
                "is_primary": True,
            },
        ]

        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api):
            step2 = asyncio.run(
                flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )

        self.assertEqual(step2["type"], "form")
        self.assertEqual(step2["step_id"], "facility")
        # Verify primary facility is pre-selected and options include readable labels
        (marker, validator), = step2["data_schema"].items()
        self.assertEqual(marker.schema, "facility_id")
        self.assertEqual(marker.default, "200")
        self.assertEqual(
            validator[1]["200"], "Storgatan 1, 111 22, Stockholm (200) (Primary)"
        )
        self.assertEqual(
            validator[1]["100"], "Sommarstugan 4, 123 45, Gotland (100)"
        )

        # User selects facility 100
        result = asyncio.run(flow.async_step_facility({"facility_id": "100"}))
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(flow.unique_id, "100")
        self.assertEqual(result["title"], "Greenely Energy (Sommarstugan 4)")
        self.assertEqual(
            result["data"],
            {
                "email": "user@example.com",
                "password": "secret",
                "facility_id": 100,
            },
        )
        self.assertEqual(result["options"]["facility_id"], 100)
        self.assertTrue(result["options"]["energy_statistics"])

    def test_step_user_errors(self) -> None:
        for auth_effect, facilities, expected_error in (
            (api_mod.GreenelyAuthError("bad creds"), [], "invalid_auth"),
            (api_mod.GreenelyConnectionError("offline"), [], "cannot_connect"),
            (None, None, "cannot_connect"),
            (None, [], "no_facilities"),
        ):
            flow = cf_mod.GreenelyConfigFlow()
            flow.hass = HomeAssistant()
            fake_api = MagicMock()
            fake_api.ensure_auth.side_effect = auth_effect
            fake_api.get_facility_ids.return_value = facilities
            with patch.object(cf_mod, "GreenelyApi", return_value=fake_api):
                res = asyncio.run(
                    flow.async_step_user({"email": "a@b.se", "password": "pw"})
                )
            self.assertEqual(res["type"], "form")
            self.assertEqual(res["step_id"], "user")
            self.assertEqual(res["errors"], {"base": expected_error})

    def test_reauth_flow_updates_credentials_and_guards_facility(self) -> None:
        entry = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old", "facility_id": 200},
            options={"facility_id": 200},
        )
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow._reauth_entry = entry

        # Initial step shows reauth_confirm with existing email pre-filled
        form = asyncio.run(flow.async_step_reauth(entry.data))
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "reauth_confirm")
        defaults = {m.schema: m.default for m in form["data_schema"]}
        self.assertEqual(defaults["email"], "old@b.se")

        # Invalid password re-renders form with invalid_auth error
        bad_api = MagicMock()
        bad_api.ensure_auth.side_effect = api_mod.GreenelyAuthError("invalid")
        with patch.object(cf_mod, "GreenelyApi", return_value=bad_api):
            err_res = asyncio.run(
                flow.async_step_reauth_confirm(
                    {"email": "old@b.se", "password": "wrong"}
                )
            )
        self.assertEqual(err_res["type"], "form")
        self.assertEqual(err_res["errors"], {"base": "invalid_auth"})

        # Account that does not own facility 200 aborts with wrong_account
        wrong_api = MagicMock()
        wrong_api.get_facility_ids.return_value = [{"id": 999, "is_primary": True}]
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api):
            wrong_res = asyncio.run(
                flow.async_step_reauth_confirm(
                    {"email": "other@b.se", "password": "pw"}
                )
            )
        self.assertEqual(wrong_res["type"], "abort")
        self.assertEqual(wrong_res["reason"], "wrong_account")

        # Valid account owning facility 200 updates credentials and reloads
        good_api = MagicMock()
        good_api.get_facility_ids.return_value = [{"id": 200, "is_primary": True}]
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api):
            ok_res = asyncio.run(
                flow.async_step_reauth_confirm(
                    {"email": "new@b.se", "password": "newpw"}
                )
            )
        self.assertEqual(ok_res["type"], "abort")
        self.assertEqual(ok_res["reason"], "reauth_successful")
        self.assertEqual(entry.data["email"], "new@b.se")
        self.assertEqual(entry.data["password"], "newpw")
        self.assertEqual(entry.data["facility_id"], 200)

    def test_options_flow_preserves_facility_id(self) -> None:
        entry = types.SimpleNamespace(
            data={"email": "a@b.se", "password": "pw"},
            options={"facility_id": 777, "prices": True},
        )
        opt_flow = cf_mod.GreenelyConfigFlow.async_get_options_flow(entry)
        opt_flow.config_entry = entry

        form = asyncio.run(opt_flow.async_step_init())
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "init")

        res = asyncio.run(
            opt_flow.async_step_init(
                {"energy_statistics": True, "statistics_backfill_days": 180, "prices": False}
            )
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["data"]["facility_id"], 777)
        self.assertFalse(res["data"]["prices"])


class TestIntegrationMetadata(unittest.TestCase):
    """Tests for manifest.json, hacs.json, and translation consistency."""

    def test_manifest_and_hacs_metadata(self) -> None:
        comp_dir = REPO_ROOT / "custom_components" / "greenely_energy"
        manifest = json.loads((comp_dir / "manifest.json").read_text(encoding="utf-8"))
        keys = list(manifest.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))
        self.assertEqual(manifest["domain"], "greenely_energy")
        self.assertEqual(manifest["name"], "Greenely Energy")
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        self.assertNotIn("translations", manifest)
        self.assertFalse((comp_dir / "strings.json").exists())

        hacs = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs["name"], "Greenely Energy")
        self.assertNotIn("render_readme", hacs)
        self.assertIn("homeassistant", hacs)

    def test_translations_parity_and_entity_keys(self) -> None:
        trans_dir = REPO_ROOT / "custom_components" / "greenely_energy" / "translations"
        en = json.loads((trans_dir / "en.json").read_text(encoding="utf-8"))
        sv = json.loads((trans_dir / "sv.json").read_text(encoding="utf-8"))

        def key_tree(obj: object) -> object:
            if isinstance(obj, dict):
                return {k: key_tree(v) for k, v in sorted(obj.items())}
            return None

        self.assertEqual(key_tree(en), key_tree(sv))
        self.assertIn("prices", en["entity"]["sensor"])
        self.assertIn("yesterday_usage", en["entity"]["sensor"])

    def test_brand_assets_exist_with_expected_dimensions(self) -> None:
        brand_dir = REPO_ROOT / "custom_components" / "greenely_energy" / "brand"

        def read_png_size(filename: str) -> tuple[int, int]:
            raw = (brand_dir / filename).read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            return struct.unpack(">II", raw[16:24])

        for filename, expected_size in (
            ("icon.png", 256),
            ("icon@2x.png", 512),
            ("dark_icon.png", 256),
            ("dark_icon@2x.png", 512),
        ):
            self.assertEqual(read_png_size(filename), (expected_size, expected_size))

        for base_name, hidpi_name in (
            ("logo.png", "logo@2x.png"),
            ("dark_logo.png", "dark_logo@2x.png"),
        ):
            w1, h1 = read_png_size(base_name)
            w2, h2 = read_png_size(hidpi_name)
            self.assertGreater(w1, h1)
            self.assertGreaterEqual(h1, 128)
            self.assertLessEqual(h1, 256)
            self.assertEqual((w2, h2), (w1 * 2, h1 * 2))


if __name__ == "__main__":
    unittest.main()

"""Tests for Greenely Energy integration setup and unloading."""

from __future__ import annotations

import asyncio
import importlib
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from tests.common import HELSINKI, STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import HELSINKI, STOCKHOLM, install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

api_mod = importlib.import_module("custom_components.greenely_energy.api")
coord_mod = importlib.import_module("custom_components.greenely_energy.coordinator")
init_mod = importlib.import_module("custom_components.greenely_energy")
sensor_mod = importlib.import_module("custom_components.greenely_energy.sensor")


def _make_fake_api() -> MagicMock:
    fake_api = MagicMock()
    fake_api.async_ensure_auth = AsyncMock()
    fake_api.async_get_facility_id = AsyncMock(return_value="1234")
    fake_api.async_get_facility_ids = AsyncMock(return_value=[])
    fake_api.async_get_hourly_usage = AsyncMock(return_value={})
    fake_api.async_get_hourly_cost = AsyncMock(return_value={})
    fake_api.async_get_spot_price = AsyncMock(return_value={"data": {}})
    fake_api.async_get_monthly_cost = AsyncMock(return_value={})
    return fake_api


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
            runtime_data = None

            def __init__(self) -> None:
                self.data = {"email": "a@b.se", "password": "pw", "facility_id": 1234}
                self.options = {
                    "energy_statistics": True,
                    "statistics_backfill_days": 30,
                    "prices": True,
                }

            def async_on_unload(self, cb):
                unload_callbacks.append(cb)

        entry = FakeEntry()
        fake_api = _make_fake_api()

        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api) as api_cls,
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "statistics_during_period", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            ok = asyncio.run(init_mod.async_setup_entry(hass, entry))
            self.assertTrue(ok)
            self.assertIs(api_cls.call_args.args[2], hass._httpx_client)
            self.assertEqual(api_cls.call_args.kwargs["language"], "en")
            self.assertEqual(api_cls.call_args.kwargs["version"], "1.3.5")
            self.assertFalse(hasattr(init_mod, "async_update_options"))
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
                [e.translation_key for e in added_entities],
                [
                    "yesterday_usage",
                    "prices",
                    "price_level",
                    "quarter_hourly_prices",
                    "quarter_hourly_price_level",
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

    def test_setup_entry_raises_translated_auth_failed_or_not_ready(self) -> None:
        hass = HomeAssistant()
        entry = types.SimpleNamespace(
            entry_id="entry_auth",
            data={"email": "a@b.se", "password": "bad", "facility_id": 1234},
            options={},
        )

        fake_api = _make_fake_api()
        fake_api.async_ensure_auth.side_effect = api_mod.GreenelyAuthError("bad password")
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(ConfigEntryAuthFailed) as auth_ctx,
        ):
            asyncio.run(init_mod.async_setup_entry(hass, entry))
        self.assertEqual(auth_ctx.exception.translation_key, "auth_failed")

        fake_api.async_ensure_auth.side_effect = api_mod.GreenelyConnectionError("offline")
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(ConfigEntryNotReady) as conn_ctx,
        ):
            asyncio.run(init_mod.async_setup_entry(hass, entry))
        self.assertEqual(conn_ctx.exception.translation_key, "cannot_connect")
        self.assertEqual(
            conn_ctx.exception.translation_placeholders, {"error": "offline"}
        )

    def test_setup_entry_fetches_persists_facility_id_and_deduplicates_lookup(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()

        async def _forward(_entry, _platforms):
            return None

        hass.config_entries.async_forward_entry_setups = _forward

        def _make_legacy_entry(unique_id=None):
            entry = types.SimpleNamespace(
                entry_id="entry_lookup",
                unique_id=unique_id,
                data={"email": "a@b.se", "password": "pw"},
                options={"energy_statistics": False, "prices": False},
                runtime_data=None,
                unload_callbacks=[],
            )
            entry.async_on_unload = entry.unload_callbacks.append
            return entry

        for effect, return_val, expected_exc, expected_key in (
            (
                api_mod.GreenelyAuthError("expired"),
                None,
                ConfigEntryAuthFailed,
                "auth_failed",
            ),
            (
                api_mod.GreenelyConnectionError("timeout"),
                None,
                ConfigEntryNotReady,
                "cannot_connect",
            ),
            (None, None, ConfigEntryNotReady, "facility_lookup_failed"),
            (None, [], ConfigEntryNotReady, "facility_lookup_failed"),
            (
                None,
                ["bad", {"id": None}, {"id": True}, {"id": "   "}],
                ConfigEntryNotReady,
                "facility_lookup_failed",
            ),
        ):
            fake_api = _make_fake_api()
            fake_api.async_get_facility_ids.side_effect = effect
            fake_api.async_get_facility_ids.return_value = return_val
            entry = _make_legacy_entry()
            with (
                patch.object(init_mod, "GreenelyApi", return_value=fake_api),
                self.assertRaises(expected_exc) as ctx,
            ):
                asyncio.run(init_mod.async_setup_entry(hass, entry))
            self.assertEqual(ctx.exception.translation_key, expected_key)

        # Numeric primary facility: persists int facility_id & unique_id AND resolves timezone
        # with ONLY ONE call to async_get_facility_ids()!
        hass_ok = HomeAssistant()
        hass_ok._integration_version = None
        hass_ok.config_entries = MagicMock()
        hass_ok.config_entries.async_forward_entry_setups = _forward

        def _apply_update(target_entry, *, data=None, unique_id=None):
            if data is not None:
                target_entry.data = dict(data)
            if unique_id is not None:
                target_entry.unique_id = unique_id

        hass_ok.config_entries.async_update_entry.side_effect = _apply_update

        ok_api = _make_fake_api()
        ok_api.async_get_facility_ids.return_value = [
            {"id": "9999", "is_primary": False, "timezone": "Europe/Stockholm"},
            {"id": "4321", "is_primary": True, "timezone": "Europe/Helsinki"},
        ]
        ok_entry = _make_legacy_entry(unique_id=None)
        with patch.object(init_mod, "GreenelyApi", return_value=ok_api) as api_cls:
            ok = asyncio.run(init_mod.async_setup_entry(hass_ok, ok_entry))
        self.assertTrue(ok)
        self.assertIsNone(api_cls.call_args.kwargs["version"])
        self.assertEqual(ok_entry.runtime_data.facility_id, "4321")
        self.assertEqual(ok_entry.runtime_data.facility_timezone, "Europe/Helsinki")
        self.assertEqual(ok_entry.data["facility_id"], 4321)
        self.assertEqual(ok_entry.data["facility_timezone"], "Europe/Helsinki")
        self.assertEqual(ok_entry.unique_id, "4321")
        ok_api.async_get_facility_ids.assert_awaited_once_with()
        ok_api.set_facility_id.assert_called_once_with("4321")

        # Non-numeric fallback (no is_primary) with existing unique_id preserves unique_id and stores str
        hass_str = HomeAssistant()
        hass_str.config_entries = MagicMock()
        hass_str.config_entries.async_forward_entry_setups = _forward
        hass_str.config_entries.async_update_entry.side_effect = _apply_update

        str_api = _make_fake_api()
        str_api.async_get_facility_ids.return_value = [
            {"id": "fac-abc", "is_primary": False}
        ]
        str_entry = _make_legacy_entry(unique_id="existing-uid")
        with patch.object(init_mod, "GreenelyApi", return_value=str_api):
            ok = asyncio.run(init_mod.async_setup_entry(hass_str, str_entry))
        self.assertTrue(ok)
        self.assertEqual(str_entry.runtime_data.facility_id, "fac-abc")
        self.assertEqual(str_entry.data["facility_id"], "fac-abc")
        self.assertEqual(str_entry.unique_id, "existing-uid")
        str_api.async_get_facility_ids.assert_awaited_once_with()

        # Legacy entry.options["facility_id"] is resolved without calling async_get_facility_ids for lookup
        hass_opt = HomeAssistant()
        hass_opt.config_entries = MagicMock()
        hass_opt.config_entries.async_forward_entry_setups = _forward
        opt_entry = types.SimpleNamespace(
            entry_id="entry_opt_fac",
            unique_id="888",
            data={
                "email": "a@b.se",
                "password": "pw",
                "facility_timezone": "Europe/Stockholm",
            },
            options={
                "facility_id": "888",
                "energy_statistics": False,
                "prices": False,
            },
            runtime_data=None,
            async_on_unload=lambda cb: None,
        )
        opt_api = _make_fake_api()
        with patch.object(init_mod, "GreenelyApi", return_value=opt_api):
            ok = asyncio.run(init_mod.async_setup_entry(hass_opt, opt_entry))
        self.assertTrue(ok)
        self.assertEqual(opt_entry.runtime_data.facility_id, "888")
        opt_api.async_get_facility_ids.assert_not_awaited()
        opt_api.set_facility_id.assert_called_with("888")

    def test_setup_entry_cleans_up_disabled_entities_from_registry(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()

        registry = er.async_get(hass)
        registry.entities = {
            "sensor.greenely_yesterday": types.SimpleNamespace(
                entity_id="sensor.greenely_yesterday",
                config_entry_id="entry_clean",
                unique_id="123_yesterday_usage",
            ),
            "sensor.greenely_prices": types.SimpleNamespace(
                entity_id="sensor.greenely_prices",
                config_entry_id="entry_clean",
                unique_id="123_prices",
            ),
            "sensor.greenely_price_level": types.SimpleNamespace(
                entity_id="sensor.greenely_price_level",
                config_entry_id="entry_clean",
                unique_id="123_price_level",
            ),
            "sensor.greenely_qh_prices": types.SimpleNamespace(
                entity_id="sensor.greenely_qh_prices",
                config_entry_id="entry_clean",
                unique_id="123_quarter_hourly_prices",
            ),
            "sensor.greenely_qh_price_level": types.SimpleNamespace(
                entity_id="sensor.greenely_qh_price_level",
                config_entry_id="entry_clean",
                unique_id="123_quarter_hourly_price_level",
            ),
            "sensor.greenely_unrelated": types.SimpleNamespace(
                entity_id="sensor.greenely_unrelated",
                config_entry_id="entry_clean",
                unique_id="123_custom_other",
            ),
            "sensor.other_entry_prices": types.SimpleNamespace(
                entity_id="sensor.other_entry_prices",
                config_entry_id="other_entry",
                unique_id="999_prices",
            ),
        }

        class FakeEntry:
            entry_id = "entry_clean"
            runtime_data = None

            def __init__(self) -> None:
                self.data = {"email": "a@b.se", "password": "pw", "facility_id": 123}
                self.options = {"energy_statistics": False, "prices": False}

            def async_on_unload(self, cb):
                return None

        with patch.object(init_mod, "GreenelyApi", return_value=_make_fake_api()):
            ok = asyncio.run(init_mod.async_setup_entry(hass, FakeEntry()))
        self.assertTrue(ok)
        self.assertEqual(
            set(registry.removed),
            {
                "sensor.greenely_yesterday",
                "sensor.greenely_prices",
                "sensor.greenely_price_level",
                "sensor.greenely_qh_prices",
                "sensor.greenely_qh_price_level",
            },
        )
        self.assertIn("sensor.other_entry_prices", registry.entities)

    def test_setup_entry_cleans_up_statistics_coordinator_if_prices_first_refresh_fails(
        self,
    ) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()

        class FakeEntry:
            entry_id = "entry_partial_fail"
            runtime_data = None

            def __init__(self) -> None:
                self.data = {"email": "a@b.se", "password": "pw", "facility_id": 1234}
                self.options = {"energy_statistics": True, "prices": True}
                self.unload_callbacks: list = []

            def async_on_unload(self, cb):
                self.unload_callbacks.append(cb)

        entry = FakeEntry()
        fake_api = _make_fake_api()
        fake_api.async_get_spot_price.return_value = None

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

        no_stats_entry = FakeEntry()
        no_stats_entry.options = {"energy_statistics": False, "prices": True}
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(ConfigEntryNotReady),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, no_stats_entry))

        stats_fail_api = _make_fake_api()
        stats_fail_api.async_get_hourly_usage.return_value = None
        stats_fail_entry = FakeEntry()
        with (
            patch.object(init_mod, "GreenelyApi", return_value=stats_fail_api),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(ConfigEntryNotReady),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, stats_fail_entry))

    def test_unload_edge_cases_and_multi_entry_lifecycle(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = MagicMock()

        # Unload when runtime_data is None succeeds cleanly
        entry = types.SimpleNamespace(entry_id="entry_reload", runtime_data=None)
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.assertTrue(asyncio.run(init_mod.async_unload_entry(hass, entry)))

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

        entry.runtime_data = init_mod.GreenelyData(
            api=MagicMock(),
            facility_id="123",
            statistics_coordinator=None,
            prices_coordinator=prices_coord,
        )
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.assertTrue(asyncio.run(init_mod.async_unload_entry(hass, entry)))
        prices_coord.async_shutdown.assert_awaited_once()

        entry.runtime_data = init_mod.GreenelyData(
            api=MagicMock(),
            facility_id="123",
            statistics_coordinator=None,
            prices_coordinator=None,
        )
        self.assertTrue(asyncio.run(init_mod.async_unload_entry(hass, entry)))

        # Multi-entry concurrent setup, isolated unload of entry A, and reload of entry B
        async def _run_multi_entry() -> None:
            multi_hass = HomeAssistant()
            multi_hass.config_entries = MagicMock()
            multi_hass.config_entries.async_forward_entry_setups = AsyncMock()
            multi_hass.config_entries.async_unload_platforms = AsyncMock(
                return_value=True
            )

            def _make_entry(entry_id: str, facility_id: int):
                unloads: list = []
                return types.SimpleNamespace(
                    entry_id=entry_id,
                    unique_id=str(facility_id),
                    data={
                        "email": "a@b.se",
                        "password": "pw",
                        "facility_id": facility_id,
                        "facility_timezone": "Europe/Stockholm",
                    },
                    options={
                        "energy_statistics": True,
                        "statistics_backfill_days": 7,
                        "prices": True,
                    },
                    runtime_data=None,
                    unload_callbacks=unloads,
                    async_on_unload=unloads.append,
                )

            entry_a = _make_entry("entry_a", 101)
            entry_b = _make_entry("entry_b", 202)

            with (
                patch.object(
                    init_mod, "GreenelyApi", side_effect=lambda *a, **k: _make_fake_api()
                ),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "statistics_during_period", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
            ):
                ok_a, ok_b = await asyncio.gather(
                    init_mod.async_setup_entry(multi_hass, entry_a),
                    init_mod.async_setup_entry(multi_hass, entry_b),
                )
                self.assertTrue(ok_a)
                self.assertTrue(ok_b)
                self.assertEqual(entry_a.runtime_data.facility_id, "101")
                self.assertEqual(entry_b.runtime_data.facility_id, "202")
                self.assertEqual(len(multi_hass._time_change_listeners), 2)

                # Unload A: B's listeners and coordinators remain active
                self.assertTrue(await init_mod.async_unload_entry(multi_hass, entry_a))
                for cb in entry_a.unload_callbacks:
                    cb()
                self.assertEqual(len(multi_hass._time_change_listeners), 1)
                self.assertEqual(len(entry_b.runtime_data.prices_coordinator._listeners), 1)
                self.assertEqual(
                    len(entry_b.runtime_data.statistics_coordinator._listeners), 1
                )

                # Reload B: unload then setup again cleanly
                self.assertTrue(await init_mod.async_unload_entry(multi_hass, entry_b))
                for cb in entry_b.unload_callbacks:
                    cb()
                entry_b.unload_callbacks.clear()
                self.assertEqual(len(multi_hass._time_change_listeners), 0)

                self.assertTrue(await init_mod.async_setup_entry(multi_hass, entry_b))
                self.assertEqual(len(multi_hass._time_change_listeners), 1)
                self.assertTrue(await init_mod.async_unload_entry(multi_hass, entry_b))
                for cb in entry_b.unload_callbacks:
                    cb()
                self.assertEqual(len(multi_hass._time_change_listeners), 0)

        asyncio.run(_run_multi_entry())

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
            runtime_data = None

            def __init__(self) -> None:
                self.data = {"email": "a@b.se", "password": "pw", "facility_id": 0}
                self.options = {"energy_statistics": True, "prices": True}
                self.unload_callbacks: list = []

            def async_on_unload(self, cb):
                self.unload_callbacks.append(cb)

        entry = FakeEntry()
        fake_api = _make_fake_api()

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

        fake_api.async_get_facility_id.assert_not_awaited()
        fake_api.set_facility_id.assert_called_with("0")
        stats_shutdown.assert_awaited_once()
        prices_shutdown.assert_awaited_once()

        disabled_entry = FakeEntry()
        disabled_entry.options = {"energy_statistics": False, "prices": False}
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            self.assertRaises(RuntimeError),
        ):
            asyncio.run(init_mod.async_setup_entry(hass, disabled_entry))

    def test_setup_entry_resolves_backfills_and_falls_back_facility_timezone(
        self,
    ) -> None:
        def _make_entry(data: dict, options: dict | None = None):
            return types.SimpleNamespace(
                entry_id="entry_tz",
                data=dict(data),
                options=dict(
                    options
                    if options is not None
                    else {"energy_statistics": True, "prices": True}
                ),
                runtime_data=None,
                async_on_unload=lambda cb: None,
                add_update_listener=lambda cb: (lambda: None),
            )

        # 1. Configured facility_timezone is used directly without calling async_get_facility_ids
        hass = HomeAssistant()
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry_stored = _make_entry(
            {
                "email": "a@b.fi",
                "password": "pw",
                "facility_id": 701,
                "facility_timezone": "Europe/Helsinki",
            }
        )
        fake_api = _make_fake_api()
        with (
            patch.object(init_mod, "GreenelyApi", return_value=fake_api),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "statistics_during_period", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            ok = asyncio.run(init_mod.async_setup_entry(hass, entry_stored))
        self.assertTrue(ok)
        fake_api.async_get_facility_ids.assert_not_awaited()
        hass.config_entries.async_update_entry.assert_not_called()
        self.assertEqual(entry_stored.runtime_data.facility_timezone, "Europe/Helsinki")
        self.assertEqual(
            entry_stored.runtime_data.prices_coordinator.facility_tz, HELSINKI
        )
        self.assertEqual(
            entry_stored.runtime_data.statistics_coordinator.facility_tz, HELSINKI
        )

        # 2. Legacy entry without facility_timezone backfills from API and persists to entry.data
        hass_legacy = HomeAssistant()
        hass_legacy.config_entries = MagicMock()
        hass_legacy.config_entries.async_forward_entry_setups = AsyncMock()
        entry_legacy = _make_entry(
            {"email": "a@b.fi", "password": "pw", "facility_id": 701},
            options={"energy_statistics": False, "prices": False},
        )
        legacy_api = _make_fake_api()
        legacy_api.async_get_facility_ids.return_value = [
            "ignored_non_dict",
            {"id": 999, "timezone": "Europe/Stockholm"},
            {"id": 701, "timezone": "Europe/Helsinki"},
        ]
        with patch.object(init_mod, "GreenelyApi", return_value=legacy_api):
            ok = asyncio.run(init_mod.async_setup_entry(hass_legacy, entry_legacy))
        self.assertTrue(ok)
        legacy_api.async_get_facility_ids.assert_awaited_once_with()
        hass_legacy.config_entries.async_update_entry.assert_called_once_with(
            entry_legacy,
            data={
                "email": "a@b.fi",
                "password": "pw",
                "facility_id": 701,
                "facility_timezone": "Europe/Helsinki",
            },
        )
        self.assertEqual(entry_legacy.runtime_data.facility_timezone, "Europe/Helsinki")

        # 3. Invalid stored timezone falls back to HA default timezone and logs warning
        hass_bad_stored = HomeAssistant()
        hass_bad_stored.config_entries = MagicMock()
        hass_bad_stored.config_entries.async_forward_entry_setups = AsyncMock()
        entry_bad_stored = _make_entry(
            {
                "email": "a@b.se",
                "password": "pw",
                "facility_id": 701,
                "facility_timezone": "Invalid/Zone",
            },
            options={"energy_statistics": False, "prices": True},
        )
        bad_stored_api = _make_fake_api()
        with (
            patch.object(init_mod, "GreenelyApi", return_value=bad_stored_api),
            self.assertLogs(
                "custom_components.greenely_energy", level="WARNING"
            ) as cm_warn,
        ):
            ok = asyncio.run(
                init_mod.async_setup_entry(hass_bad_stored, entry_bad_stored)
            )
        self.assertTrue(ok)
        self.assertIsNone(entry_bad_stored.runtime_data.facility_timezone)
        self.assertEqual(
            entry_bad_stored.runtime_data.prices_coordinator.facility_tz, STOCKHOLM
        )
        self.assertTrue(any("Invalid/Zone" in m for m in cm_warn.output))

        # 4. Connection error, unmatched facility, or invalid API timezone during optional backfill falls back cleanly
        for side_effect, api_facilities in (
            (api_mod.GreenelyConnectionError("temporary"), None),
            (None, None),
            (None, [{"id": 999, "timezone": "Europe/Stockholm"}]),
            (None, [{"id": 701, "timezone": "Not/A_Real_Zone"}]),
            (None, [{"id": 701, "timezone": None}]),
        ):
            hass_fb = HomeAssistant()
            hass_fb.config_entries = MagicMock()
            hass_fb.config_entries.async_forward_entry_setups = AsyncMock()
            entry_fb = _make_entry(
                {"email": "a@b.se", "password": "pw", "facility_id": 701},
                options={"energy_statistics": False, "prices": False},
            )
            fb_api = _make_fake_api()
            fb_api.async_get_facility_ids.side_effect = side_effect
            fb_api.async_get_facility_ids.return_value = api_facilities
            with patch.object(init_mod, "GreenelyApi", return_value=fb_api):
                ok = asyncio.run(init_mod.async_setup_entry(hass_fb, entry_fb))
            self.assertTrue(ok)
            self.assertIsNone(entry_fb.runtime_data.facility_timezone)
            hass_fb.config_entries.async_update_entry.assert_not_called()

        # 5. Auth error during timezone backfill triggers ConfigEntryAuthFailed
        hass_auth_tz = HomeAssistant()
        entry_auth_tz = _make_entry(
            {"email": "a@b.se", "password": "pw", "facility_id": 701},
            options={"energy_statistics": False, "prices": False},
        )
        auth_tz_api = _make_fake_api()
        auth_tz_api.async_get_facility_ids.side_effect = api_mod.GreenelyAuthError(
            "expired"
        )
        with (
            patch.object(init_mod, "GreenelyApi", return_value=auth_tz_api),
            self.assertRaises(ConfigEntryAuthFailed) as auth_tz_ctx,
        ):
            asyncio.run(init_mod.async_setup_entry(hass_auth_tz, entry_auth_tz))
        self.assertEqual(auth_tz_ctx.exception.translation_key, "auth_failed")


if __name__ == "__main__":
    unittest.main()

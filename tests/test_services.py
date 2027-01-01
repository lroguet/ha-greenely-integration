"""Tests for Greenely Energy service actions."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import importlib
import types
import unittest
from zoneinfo import ZoneInfo

try:
    from tests.common import HELSINKI, STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import HELSINKI, STOCKHOLM, install_ha_stubs

install_ha_stubs()

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

const_mod = importlib.import_module("custom_components.greenely_energy.const")
prices_mod = importlib.import_module("custom_components.greenely_energy.prices")
services_mod = importlib.import_module("custom_components.greenely_energy.services")


def _make_loaded_entry(
    entry_id: str,
    *,
    domain: str = const_mod.DOMAIN,
    state: ConfigEntryState = ConfigEntryState.LOADED,
    prices_data: object = "UNSET",
    with_coordinator: bool = True,
) -> types.SimpleNamespace:
    if with_coordinator:
        coord = types.SimpleNamespace(
            data=None if prices_data == "UNSET" else prices_data
        )
    else:
        coord = None
    runtime_data = types.SimpleNamespace(
        facility_id="123",
        prices_coordinator=coord,
    )
    return types.SimpleNamespace(
        entry_id=entry_id,
        domain=domain,
        state=state,
        runtime_data=runtime_data,
    )


def _make_sample_prices_data() -> prices_mod.GreenelyPricesData:
    payload = {
        "data": {
            "1796252400": {
                "localtime": "2026-12-03 00:00",
                "price": 90000,
                "quarters_prices": {
                    "quarter1": 80000,
                    "quarter2": 85000,
                    "quarter3": 95000,
                    "quarter4": 100000,
                },
            },
            "1796338800": {
                "localtime": "2026-12-04 00:00",
                "price": 120000,
                "quarters_prices": {
                    "quarter1": 110000,
                    "quarter2": 115000,
                    "quarter3": 125000,
                    "quarter4": 130000,
                },
            },
            "1796425200": {
                "localtime": "2026-12-05 00:00",
                "price": 150000,
                "quarters_prices": {
                    "quarter1": 140000,
                    "quarter2": 145000,
                    "quarter3": 155000,
                    "quarter4": 160000,
                },
            },
        }
    }
    return prices_mod.parse_spot_prices_data(
        payload, datetime(2026, 12, 4, 0, 10, tzinfo=STOCKHOLM)
    )


class TestServices(unittest.TestCase):
    """Tests for greenely_energy.get_prices service action."""

    def test_async_setup_services_registers_once_with_only_response(self) -> None:
        hass = HomeAssistant()
        services_mod.async_setup_services(hass)
        self.assertTrue(
            hass.services.has_service(const_mod.DOMAIN, services_mod.SERVICE_GET_PRICES)
        )
        registered = hass.services._services[
            (const_mod.DOMAIN, services_mod.SERVICE_GET_PRICES)
        ]
        self.assertEqual(registered[2], SupportsResponse.ONLY)

        # Second call is idempotent
        services_mod.async_setup_services(hass)
        self.assertIs(
            hass.services._services[
                (const_mod.DOMAIN, services_mod.SERVICE_GET_PRICES)
            ][0],
            registered[0],
        )

    def test_get_prices_default_and_filtered_resolutions_and_days(self) -> None:
        hass = HomeAssistant()
        hass.config = types.SimpleNamespace(currency="EUR")
        entry = _make_loaded_entry("entry_1", prices_data=_make_sample_prices_data())
        hass.config_entries._entries["entry_1"] = entry
        services_mod.async_setup_services(hass)

        # Default call -> hourly, all (previous + current + next)
        res_default = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(res_default["currency"], "EUR")
        self.assertEqual(res_default["unit"], "EUR/kWh")
        self.assertEqual(res_default["resolution"], "hourly")
        self.assertEqual(
            res_default["prices"],
            [
                {
                    "start": "2026-12-03T00:00:00+01:00",
                    "end": "2026-12-03T01:00:00+01:00",
                    "price": 0.9,
                    "level": "normal",
                },
                {
                    "start": "2026-12-04T00:00:00+01:00",
                    "end": "2026-12-04T01:00:00+01:00",
                    "price": 1.2,
                    "level": "normal",
                },
                {
                    "start": "2026-12-05T00:00:00+01:00",
                    "end": "2026-12-05T01:00:00+01:00",
                    "price": 1.5,
                    "level": "normal",
                },
            ],
        )

        # Quarter-hourly per-day filtering
        for day_key, expected_date, expected_prices in (
            ("previous_day", "2026-12-03", [0.8, 0.85, 0.95, 1.0]),
            ("current_day", "2026-12-04", [1.1, 1.15, 1.25, 1.3]),
            ("next_day", "2026-12-05", [1.4, 1.45, 1.55, 1.6]),
        ):
            res = asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {"resolution": "quarter_hourly", "day": day_key},
                    blocking=True,
                    return_response=True,
                )
            )
            self.assertEqual(res["resolution"], "quarter_hourly")
            self.assertEqual([p["price"] for p in res["prices"]], expected_prices)
            self.assertTrue(
                all(p["start"].startswith(expected_date) for p in res["prices"])
            )

        res_q_all = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": "quarter_hourly", "day": "all"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(len(res_q_all["prices"]), 12)
        self.assertEqual(
            res_q_all["prices"][4]["start"], "2026-12-04T00:00:00+01:00"
        )
        self.assertEqual(
            res_q_all["prices"][4]["end"], "2026-12-04T00:15:00+01:00"
        )

    def test_get_prices_dst_fallback_offsets_and_dict_synthesis_fallback(self) -> None:
        hass = HomeAssistant()
        # Build DST fall-back day (2026-10-25, Europe/Stockholm)
        start_utc = datetime(2026, 10, 24, 22, 0, tzinfo=ZoneInfo("UTC"))
        raw_items = {}
        for idx in range(25):
            cur_utc = start_utc + timedelta(hours=idx)
            local_dt = cur_utc.astimezone(STOCKHOLM)
            raw_items[str(int(cur_utc.timestamp()))] = {
                "localtime": local_dt.strftime("%Y-%m-%d %H:%M"),
                "price": 100000 + idx * 10000,
                "quarters_prices": {
                    "quarter1": 100000 + idx * 10000 + 100,
                    "quarter2": 100000 + idx * 10000 + 200,
                    "quarter3": 100000 + idx * 10000 + 300,
                    "quarter4": 100000 + idx * 10000 + 400,
                },
            }
        dst_data = prices_mod.parse_spot_prices_data(
            {"data": raw_items}, datetime(2026, 10, 25, 1, 0, tzinfo=STOCKHOLM)
        )
        hass.config_entries._entries["entry_dst"] = _make_loaded_entry(
            "entry_dst", prices_data=dst_data
        )
        services_mod.async_setup_services(hass)

        res_dst = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": "quarter_hourly", "day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(len(res_dst["prices"]), 100)
        # 02:00 CEST (+02:00) vs 02:00 CET (+01:00)
        self.assertEqual(
            res_dst["prices"][8]["start"], "2026-10-25T02:00:00+02:00"
        )
        self.assertEqual(
            res_dst["prices"][12]["start"], "2026-10-25T02:00:00+01:00"
        )

        # Synthesis fallback when *_slots_* lists are empty on GreenelyPricesData
        manual_data = prices_mod.GreenelyPricesData(
            current_day=[
                {"date": "2026-12-04", "time": "10:00", "price": 1.0, "level": "normal"}
            ],
            quarter_hourly_current_day=[
                {
                    "date": "2026-12-04",
                    "time": "10:15",
                    "price": 1.1,
                    "level": "expensive",
                }
            ],
        )
        hass.config_entries._entries["entry_dst"] = _make_loaded_entry(
            "entry_dst", prices_data=manual_data
        )
        res_synth_h = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": "hourly", "day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(
            res_synth_h["prices"],
            [
                {
                    "start": "2026-12-04T10:00:00+01:00",
                    "end": "2026-12-04T11:00:00+01:00",
                    "price": 1.0,
                    "level": "normal",
                }
            ],
        )
        res_synth_q = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": "quarter_hourly", "day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(
            res_synth_q["prices"],
            [
                {
                    "start": "2026-12-04T10:15:00+01:00",
                    "end": "2026-12-04T10:30:00+01:00",
                    "price": 1.1,
                    "level": "expensive",
                }
            ],
        )

    def test_get_prices_entry_selection_and_error_cases(self) -> None:
        hass = HomeAssistant()
        services_mod.async_setup_services(hass)
        sample = _make_sample_prices_data()

        # Invalid resolution (string and non-string)
        for bad_res in ("daily", 123):
            with self.assertRaises(ServiceValidationError) as ctx:
                asyncio.run(
                    hass.services.async_call(
                        const_mod.DOMAIN,
                        services_mod.SERVICE_GET_PRICES,
                        {"resolution": bad_res},
                        blocking=True,
                        return_response=True,
                    )
                )
            self.assertEqual(ctx.exception.translation_key, "invalid_resolution")

        # Invalid day
        with self.assertRaises(ServiceValidationError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {"day": "last_week"},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "invalid_day")

        # No loaded entries at all -> HomeAssistantError (no_loaded_entries)
        with self.assertRaises(HomeAssistantError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertNotIsInstance(ctx.exception, ServiceValidationError)
        self.assertEqual(ctx.exception.translation_key, "no_loaded_entries")

        # Loaded entry with runtime_data=None is treated as not loaded
        hass.config_entries._entries["no_runtime"] = types.SimpleNamespace(
            entry_id="no_runtime",
            domain=const_mod.DOMAIN,
            state=ConfigEntryState.LOADED,
            runtime_data=None,
        )
        with self.assertRaises(HomeAssistantError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "no_loaded_entries")
        with self.assertRaises(ServiceValidationError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {"config_entry": "no_runtime"},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "config_entry_not_found")
        hass.config_entries._entries.clear()

        # Empty string config_entry is treated as omitted when a single loaded entry exists
        hass.config_entries._entries["single_ok"] = _make_loaded_entry(
            "single_ok", prices_data=sample
        )
        res_blank = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"config_entry": "   ", "day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(res_blank["prices"][0]["price"], 1.2)
        hass.config_entries._entries.clear()

        # No entries with prices enabled -> ServiceValidationError (prices_disabled)
        hass.config_entries._entries["e_disabled"] = _make_loaded_entry(
            "e_disabled", with_coordinator=False
        )
        with self.assertRaises(ServiceValidationError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "prices_disabled")

        # Explicit config_entry with prices disabled -> ServiceValidationError (prices_disabled)
        with self.assertRaises(ServiceValidationError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {"config_entry": "e_disabled"},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "prices_disabled")

        # Multi-entry where entry A has prices enabled and entry B has prices disabled
        # selects entry A cleanly when config_entry is omitted
        hass.config_entries._entries["e_enabled"] = _make_loaded_entry(
            "e_enabled", prices_data=sample
        )
        res_single_priced = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(len(res_single_priced["prices"]), 1)
        self.assertEqual(res_single_priced["prices"][0]["price"], 1.2)
        del hass.config_entries._entries["e_enabled"]

        # Explicit config_entry not found / wrong domain / not loaded -> ServiceValidationError
        hass.config_entries._entries["other"] = _make_loaded_entry(
            "other", domain="other_domain", prices_data=sample
        )
        hass.config_entries._entries["unloaded"] = _make_loaded_entry(
            "unloaded", state=ConfigEntryState.NOT_LOADED, prices_data=sample
        )
        for bad_id in ("missing_id", "other", "unloaded"):
            with self.assertRaises(ServiceValidationError) as ctx:
                asyncio.run(
                    hass.services.async_call(
                        const_mod.DOMAIN,
                        services_mod.SERVICE_GET_PRICES,
                        {"config_entry": bad_id},
                        blocking=True,
                        return_response=True,
                    )
                )
            self.assertEqual(ctx.exception.translation_key, "config_entry_not_found")

        # Coordinator data None -> prices_unavailable
        hass.config_entries._entries["e_none"] = _make_loaded_entry(
            "e_none", prices_data=None
        )
        with self.assertRaises(HomeAssistantError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {"config_entry": "e_none"},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "prices_unavailable")

        # Multiple loaded entries with prices enabled -> ambiguous if config_entry omitted,
        # succeeds when config_entry is explicitly provided
        hass.config_entries._entries.clear()
        hass.config_entries._entries["entry_a"] = _make_loaded_entry(
            "entry_a", prices_data=sample
        )
        hass.config_entries._entries["entry_b"] = _make_loaded_entry(
            "entry_b", prices_data=sample
        )
        with self.assertRaises(ServiceValidationError) as ctx:
            asyncio.run(
                hass.services.async_call(
                    const_mod.DOMAIN,
                    services_mod.SERVICE_GET_PRICES,
                    {},
                    blocking=True,
                    return_response=True,
                )
            )
        self.assertEqual(ctx.exception.translation_key, "config_entry_ambiguous")

        res_explicit = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"config_entry": "entry_b", "day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(len(res_explicit["prices"]), 1)
        self.assertEqual(res_explicit["prices"][0]["price"], 1.2)

    def test_get_prices_schema_and_dst_synthesis_fold_handling(self) -> None:
        # Schema accepts None/str for config_entry, resolution, and day so handler
        # raises translated ServiceValidationError instead of raw vol.Invalid
        schema_fields = {
            marker.schema: (marker.default, validator)
            for marker, validator in services_mod.GET_PRICES_SCHEMA.items()
        }
        self.assertEqual(schema_fields["config_entry"], (None, ("any", (None, str))))
        self.assertEqual(schema_fields["resolution"], ("hourly", ("any", (None, str))))
        self.assertEqual(schema_fields["day"], ("all", ("any", (None, str))))

        # _synthesize_slots disambiguates repeated 02:00 on autumn DST fall-back
        dst_entries = [
            {"date": "2026-10-25", "time": "01:00", "price": 1.1, "level": "normal"},
            {"date": "2026-10-25", "time": "02:00", "price": 1.2, "level": "normal"},
            {"date": "2026-10-25", "time": "02:00", "price": 1.3, "level": "expensive"},
            {"date": "2026-10-25", "time": "03:00", "price": 1.4, "level": "expensive"},
        ]
        slots = prices_mod._synthesize_slots(dst_entries, timedelta(hours=1), STOCKHOLM)
        self.assertEqual(
            [s.start.isoformat() for s in slots],
            [
                "2026-10-25T01:00:00+02:00",
                "2026-10-25T02:00:00+02:00",
                "2026-10-25T02:00:00+01:00",
                "2026-10-25T03:00:00+01:00",
            ],
        )
        self.assertEqual(slots[1].end.isoformat(), "2026-10-25T02:00:00+01:00")
        self.assertEqual(slots[2].end.isoformat(), "2026-10-25T03:00:00+01:00")

    def test_get_prices_uses_coordinator_facility_timezone_on_synthesis(self) -> None:
        hass = HomeAssistant()
        manual_data = prices_mod.GreenelyPricesData(
            current_day=[
                {"date": "2026-12-04", "time": "10:00", "price": 1.0, "level": "normal"}
            ]
        )
        entry = _make_loaded_entry("entry_fi", prices_data=manual_data)
        entry.runtime_data.prices_coordinator.facility_tz = HELSINKI
        hass.config_entries._entries["entry_fi"] = entry
        services_mod.async_setup_services(hass)

        res = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": "hourly", "day": "current_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(
            res["prices"],
            [
                {
                    "start": "2026-12-04T10:00:00+02:00",
                    "end": "2026-12-04T11:00:00+02:00",
                    "price": 1.0,
                    "level": "normal",
                }
            ],
        )

    def test_get_prices_normalization_currency_fallback_and_empty_schedule(
        self,
    ) -> None:
        hass = HomeAssistant()
        hass.config = types.SimpleNamespace(currency=None)
        sample = _make_sample_prices_data()
        hass.config_entries._entries["entry_1"] = _make_loaded_entry(
            "entry_1", prices_data=sample
        )
        services_mod.async_setup_services(hass)

        # None resolution/day default to hourly/all, currency falls back to DEFAULT_CURRENCY
        res_none = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": None, "day": None},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(res_none["currency"], const_mod.DEFAULT_CURRENCY)
        self.assertEqual(res_none["unit"], f"{const_mod.DEFAULT_CURRENCY}/kWh")
        self.assertEqual(res_none["resolution"], "hourly")
        self.assertEqual(len(res_none["prices"]), 3)

        # Whitespace-padded resolution and day are stripped cleanly
        res_padded = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": " hourly ", "day": " current_day "},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(res_padded["resolution"], "hourly")
        self.assertEqual(len(res_padded["prices"]), 1)
        self.assertEqual(res_padded["prices"][0]["price"], 1.2)

        # Empty schedule (e.g. next_day before tomorrow's prices are published) returns []
        no_next_data = prices_mod.GreenelyPricesData(
            current_day=[
                {"date": "2026-12-04", "time": "10:00", "price": 1.0, "level": "normal"}
            ],
            next_day=[],
        )
        hass.config_entries._entries["entry_1"] = _make_loaded_entry(
            "entry_1", prices_data=no_next_data
        )
        res_empty = asyncio.run(
            hass.services.async_call(
                const_mod.DOMAIN,
                services_mod.SERVICE_GET_PRICES,
                {"resolution": "hourly", "day": "next_day"},
                blocking=True,
                return_response=True,
            )
        )
        self.assertEqual(res_empty["prices"], [])


if __name__ == "__main__":
    unittest.main()

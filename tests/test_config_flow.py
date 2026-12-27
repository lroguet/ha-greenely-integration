"""Tests for the Greenely Energy config, reauth, reconfigure, and options flows."""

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
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import selector

api_mod = importlib.import_module("custom_components.greenely_energy.api")
cf_mod = importlib.import_module("custom_components.greenely_energy.config_flow")


def _make_fake_api(*, auth_effect=None, facilities=None) -> MagicMock:
    fake_api = MagicMock()
    fake_api.async_ensure_auth = AsyncMock(side_effect=auth_effect)
    fake_api.async_get_facility_ids = AsyncMock(return_value=facilities)
    return fake_api


def _suggested_values(schema: dict) -> dict[str, object]:
    return {
        marker.schema: marker.description.get("suggested_value")
        for marker in schema
        if getattr(marker, "description", None)
    }


class TestConfigFlow(unittest.TestCase):
    """Tests for user, facility, reauth, reconfigure, and options flows."""

    def test_step_user_initial_form_uses_selectors(self) -> None:
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()

        form = asyncio.run(flow.async_step_user())
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "user")
        self.assertEqual(form["errors"], {})

        fields = {m.schema: val for m, val in form["data_schema"].items()}
        self.assertIsInstance(fields["email"], selector.TextSelector)
        self.assertEqual(fields["email"].config.type, "email")
        self.assertIsInstance(fields["password"], selector.TextSelector)
        self.assertEqual(fields["password"].config.type, "password")

    def test_two_step_flow_fetches_facilities_and_creates_entry(self) -> None:
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow.hass.config.language = "sv-SE"

        fake_api = _make_fake_api(
            facilities=[
                "malformed_string",
                {"street": "Missing ID"},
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
        )

        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api) as api_cls:
            step2 = asyncio.run(
                flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )

        self.assertEqual(api_cls.call_args.args[:2], ("user@example.com", "secret"))
        self.assertIs(api_cls.call_args.args[2], flow.hass._httpx_client)
        self.assertEqual(api_cls.call_args.kwargs["language"], "sv-SE")
        fake_api.async_ensure_auth.assert_awaited_once_with()
        fake_api.async_get_facility_ids.assert_awaited_once_with()

        self.assertEqual(step2["type"], "form")
        self.assertEqual(step2["step_id"], "facility")
        (marker, sel), = step2["data_schema"].items()
        self.assertEqual(marker.schema, "facility_id")
        self.assertEqual(marker.default, "200")
        self.assertIsInstance(sel, selector.SelectSelector)
        self.assertEqual(sel.config.mode, "dropdown")
        self.assertEqual(
            sel.config.options,
            [
                {
                    "value": "100",
                    "label": "Sommarstugan 4, 123 45, Gotland (100)",
                },
                {
                    "value": "200",
                    "label": "Storgatan 1, 111 22, Stockholm (200) ★",
                },
            ],
        )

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
        self.assertNotIn("facility_id", result["options"])
        self.assertEqual(
            result["options"],
            {
                "energy_statistics": True,
                "statistics_backfill_days": 365,
                "prices": True,
            },
        )

        # When no facility is marked primary, the first valid facility is pre-selected
        non_primary_flow = cf_mod.GreenelyConfigFlow()
        non_primary_flow.hass = HomeAssistant()
        non_primary_api = _make_fake_api(
            facilities=[{"id": 300, "is_primary": False}, {"id": 400}]
        )
        with patch.object(cf_mod, "GreenelyApi", return_value=non_primary_api):
            non_primary_step2 = asyncio.run(
                non_primary_flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )
        (np_marker, _), = non_primary_step2["data_schema"].items()
        self.assertEqual(np_marker.default, "300")

    def test_step_facility_aborts_when_already_configured(self) -> None:
        # 1. All facilities already configured -> aborts immediately
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow._configured_unique_ids = {"100"}
        fake_api = _make_fake_api(
            facilities=[{"id": 100, "street": "Sommarstugan 4", "is_primary": True}]
        )
        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api):
            res = asyncio.run(
                flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )
        self.assertEqual(res["type"], "abort")
        self.assertEqual(res["reason"], "already_configured")

        # 2. Multi-facility account with primary already configured -> excludes primary
        multi_flow = cf_mod.GreenelyConfigFlow()
        multi_flow.hass = HomeAssistant()
        multi_flow._configured_unique_ids = {"100"}
        multi_api = _make_fake_api(
            facilities=[
                {"id": 100, "street": "Home", "is_primary": True},
                {"id": 200, "street": "Cabin", "is_primary": False},
            ]
        )
        with patch.object(cf_mod, "GreenelyApi", return_value=multi_api):
            step2 = asyncio.run(
                multi_flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )
        self.assertEqual(step2["step_id"], "facility")
        (marker, sel), = step2["data_schema"].items()
        self.assertEqual(marker.default, "200")
        self.assertEqual([opt["value"] for opt in sel.config.options], ["200"])

        # 3. Race condition before submission still aborts
        multi_flow._configured_unique_ids.add("200")
        with self.assertRaises(AbortFlow) as exc_info:
            asyncio.run(multi_flow.async_step_facility({"facility_id": "200"}))
        self.assertEqual(exc_info.exception.reason, "already_configured")

    def test_step_user_errors_and_recovery(self) -> None:
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()

        for auth_effect, facilities, expected_error in (
            (api_mod.GreenelyAuthError("bad creds"), [], "invalid_auth"),
            (api_mod.GreenelyConnectionError("offline"), [], "cannot_connect"),
            (None, None, "cannot_connect"),
            (None, [], "no_facilities"),
            (RuntimeError("boom"), [], "unknown"),
        ):
            fake_api = _make_fake_api(auth_effect=auth_effect, facilities=facilities)
            with patch.object(cf_mod, "GreenelyApi", return_value=fake_api):
                res = asyncio.run(
                    flow.async_step_user({"email": "a@b.se", "password": "pw"})
                )
            self.assertEqual(res["type"], "form")
            self.assertEqual(res["step_id"], "user")
            self.assertEqual(res["errors"], {"base": expected_error})
            self.assertEqual(_suggested_values(res["data_schema"])["email"], "a@b.se")

        good_api = _make_fake_api(facilities=[{"id": "ext-1", "is_primary": True}])
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api):
            step2 = asyncio.run(
                flow.async_step_user({"email": "a@b.se", "password": "good"})
            )
        self.assertEqual(step2["step_id"], "facility")
        created = asyncio.run(flow.async_step_facility({"facility_id": "ext-1"}))
        self.assertEqual(created["type"], "create_entry")
        self.assertEqual(flow.unique_id, "ext-1")
        self.assertEqual(created["title"], "Greenely Energy Facility ext-1")
        self.assertEqual(created["data"]["facility_id"], "ext-1")

    def test_format_facility_label_and_entry_title_fallbacks(self) -> None:
        self.assertEqual(cf_mod.format_facility_label({"id": 42}), "42")
        self.assertEqual(
            cf_mod.format_facility_label({"id": 42, "is_primary": True}),
            "42 ★",
        )
        self.assertEqual(
            cf_mod.format_entry_title({"id": 42}),
            "Greenely Energy Facility 42",
        )

    def test_reauth_flow_errors_and_recovery(self) -> None:
        entry = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old", "facility_id": 200},
            options={},
            unique_id="200",
        )
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow._reauth_entry = entry

        form = asyncio.run(flow.async_step_reauth(entry.data))
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "reauth_confirm")
        self.assertEqual(_suggested_values(form["data_schema"])["email"], "old@b.se")
        self.assertEqual(
            form["description_placeholders"],
            {"email": "old@b.se", "facility_id": "200"},
        )

        for auth_effect, facilities, expected_error in (
            (api_mod.GreenelyAuthError("invalid"), [], "invalid_auth"),
            (api_mod.GreenelyConnectionError("offline"), [], "cannot_connect"),
            (None, [], "no_facilities"),
            (RuntimeError("unexpected"), [], "unknown"),
        ):
            err_api = _make_fake_api(auth_effect=auth_effect, facilities=facilities)
            with patch.object(cf_mod, "GreenelyApi", return_value=err_api):
                err_res = asyncio.run(
                    flow.async_step_reauth_confirm(
                        {"email": "changed@b.se", "password": "wrong"}
                    )
                )
            self.assertEqual(err_res["type"], "form")
            self.assertEqual(err_res["step_id"], "reauth_confirm")
            self.assertEqual(err_res["errors"], {"base": expected_error})
            self.assertEqual(
                _suggested_values(err_res["data_schema"])["email"], "changed@b.se"
            )

        good_api = _make_fake_api(facilities=[{"id": 200, "is_primary": True}])
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api) as api_cls:
            ok_res = asyncio.run(
                flow.async_step_reauth_confirm(
                    {"email": "new@b.se", "password": "newpw"}
                )
            )
        self.assertEqual(api_cls.call_args.args[:2], ("new@b.se", "newpw"))
        self.assertEqual(ok_res["type"], "abort")
        self.assertEqual(ok_res["reason"], "reauth_successful")
        self.assertEqual(entry.data["email"], "new@b.se")
        self.assertEqual(entry.data["password"], "newpw")
        self.assertEqual(entry.data["facility_id"], 200)

        # Wrong account aborts with wrong_account
        wrong_flow = cf_mod.GreenelyConfigFlow()
        wrong_flow.hass = HomeAssistant()
        wrong_flow._reauth_entry = entry
        wrong_api = _make_fake_api(facilities=[{"id": 999, "is_primary": True}])
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api):
            wrong_res = asyncio.run(
                wrong_flow.async_step_reauth_confirm(
                    {"email": "other@b.se", "password": "pw"}
                )
            )
        self.assertEqual(wrong_res["type"], "abort")
        self.assertEqual(wrong_res["reason"], "wrong_account")

        # Entry without configured facility_id uses clean fallback placeholder and succeeds
        no_fac_entry = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old"},
            options={},
        )
        no_fac_flow = cf_mod.GreenelyConfigFlow()
        no_fac_flow.hass = HomeAssistant()
        no_fac_flow._reauth_entry = no_fac_entry
        no_fac_form = asyncio.run(no_fac_flow.async_step_reauth_confirm())
        self.assertEqual(
            no_fac_form["description_placeholders"],
            {"email": "old@b.se", "facility_id": "—"},
        )
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api):
            no_fac_res = asyncio.run(
                no_fac_flow.async_step_reauth_confirm(
                    {"email": "new2@b.se", "password": "pw2"}
                )
            )
        self.assertEqual(no_fac_res["reason"], "reauth_successful")

    def test_reconfigure_flow_errors_wrong_account_and_success(self) -> None:
        entry = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old", "facility_id": 200},
            options={},
            unique_id="200",
        )
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow._reconfigure_entry = entry

        # Initial form pre-fills email via suggested values and includes placeholders
        form = asyncio.run(flow.async_step_reconfigure())
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "reconfigure")
        self.assertEqual(_suggested_values(form["data_schema"])["email"], "old@b.se")
        self.assertEqual(
            form["description_placeholders"],
            {"email": "old@b.se", "facility_id": "200"},
        )

        # Auth error re-renders reconfigure form
        err_api = _make_fake_api(auth_effect=api_mod.GreenelyAuthError("bad"))
        with patch.object(cf_mod, "GreenelyApi", return_value=err_api):
            err_res = asyncio.run(
                flow.async_step_reconfigure(
                    {"email": "  updated@b.se ", "password": "bad"}
                )
            )
        self.assertEqual(err_res["type"], "form")
        self.assertEqual(err_res["step_id"], "reconfigure")
        self.assertEqual(err_res["errors"], {"base": "invalid_auth"})
        self.assertEqual(
            _suggested_values(err_res["data_schema"])["email"], "updated@b.se"
        )

        # Wrong account aborts with wrong_account
        wrong_api = _make_fake_api(facilities=[{"id": 999}])
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api):
            wrong_res = asyncio.run(
                flow.async_step_reconfigure(
                    {"email": "other@b.se", "password": "pw"}
                )
            )
        self.assertEqual(wrong_res["type"], "abort")
        self.assertEqual(wrong_res["reason"], "wrong_account")

        # Matching account updates credentials and aborts with reconfigure_successful
        good_api = _make_fake_api(facilities=[{"id": 200}])
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api):
            ok_res = asyncio.run(
                flow.async_step_reconfigure(
                    {"email": "  updated@b.se ", "password": "newpw"}
                )
            )
        self.assertEqual(ok_res["type"], "abort")
        self.assertEqual(ok_res["reason"], "reconfigure_successful")
        self.assertEqual(entry.data["email"], "updated@b.se")
        self.assertEqual(entry.data["password"], "newpw")
        self.assertEqual(entry.data["facility_id"], 200)

    def test_options_flow_selectors_and_clean_options(self) -> None:
        modern_entry = types.SimpleNamespace(
            data={"email": "a@b.se", "password": "pw", "facility_id": 777},
            options={"prices": True},
        )
        opt_flow = cf_mod.GreenelyConfigFlow.async_get_options_flow(modern_entry)
        opt_flow.config_entry = modern_entry

        form = asyncio.run(opt_flow.async_step_init())
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "init")
        fields = {m.schema: val for m, val in form["data_schema"].items()}
        defaults = {m.schema: m.default for m in form["data_schema"]}
        self.assertEqual(
            defaults,
            {
                "energy_statistics": True,
                "statistics_backfill_days": 365,
                "prices": True,
            },
        )
        self.assertIsInstance(fields["energy_statistics"], selector.BooleanSelector)
        self.assertIsInstance(fields["prices"], selector.BooleanSelector)
        self.assertIsInstance(
            fields["statistics_backfill_days"], selector.NumberSelector
        )
        self.assertEqual(fields["statistics_backfill_days"].config.min, 1)
        self.assertEqual(fields["statistics_backfill_days"].config.max, 3650)
        self.assertEqual(fields["statistics_backfill_days"].config.step, 1)
        self.assertEqual(fields["statistics_backfill_days"].config.mode, "box")

        res = asyncio.run(
            opt_flow.async_step_init(
                {
                    "energy_statistics": True,
                    "statistics_backfill_days": 180.0,
                    "prices": False,
                }
            )
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["title"], "")
        self.assertNotIn("facility_id", res["data"])
        self.assertEqual(res["data"]["statistics_backfill_days"], 180)
        self.assertIsInstance(res["data"]["statistics_backfill_days"], int)
        self.assertFalse(res["data"]["prices"])

        minimal_res = asyncio.run(
            opt_flow.async_step_init(
                {"energy_statistics": False, "prices": False}
            )
        )
        self.assertNotIn("statistics_backfill_days", minimal_res["data"])
        self.assertFalse(minimal_res["data"]["energy_statistics"])

        legacy_entry = types.SimpleNamespace(
            data={"email": "a@b.se", "password": "pw"},
            options={"facility_id": 777, "prices": True},
        )
        legacy_flow = cf_mod.GreenelyConfigFlow.async_get_options_flow(legacy_entry)
        legacy_flow.config_entry = legacy_entry
        legacy_res = asyncio.run(
            legacy_flow.async_step_init(
                {
                    "energy_statistics": True,
                    "statistics_backfill_days": 90,
                    "prices": True,
                }
            )
        )
        self.assertEqual(legacy_res["data"]["facility_id"], 777)

    def test_config_flow_stability_edge_cases(self) -> None:
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        fake_api = _make_fake_api(
            facilities=[
                {"id": "", "is_primary": True},
                {"id": "   "},
                {"id": True},
                {"id": "²", "street": "Unicode St"},
            ]
        )
        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api) as api_cls:
            step2 = asyncio.run(
                flow.async_step_user(
                    {"email": "  user@example.com  ", "password": " pw "}
                )
            )
        self.assertEqual(api_cls.call_args.args[:2], ("user@example.com", " pw "))
        self.assertEqual(step2["step_id"], "facility")

        bad_sel = asyncio.run(flow.async_step_facility({"facility_id": "nonexistent"}))
        self.assertEqual(bad_sel["type"], "form")
        self.assertEqual(bad_sel["step_id"], "facility")
        self.assertEqual(bad_sel["errors"], {"base": "unknown"})

        created = asyncio.run(flow.async_step_facility({"facility_id": "²"}))
        self.assertEqual(created["type"], "create_entry")
        self.assertEqual(created["data"]["email"], "user@example.com")
        self.assertEqual(created["data"]["facility_id"], "²")

        entry_zero = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old", "facility_id": 0},
            options={},
            unique_id="0",
        )
        reauth_flow = cf_mod.GreenelyConfigFlow()
        reauth_flow.hass = HomeAssistant()
        reauth_flow._reauth_entry = entry_zero
        wrong_api = _make_fake_api(facilities=[{"id": 999}])
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api) as api_cls:
            res = asyncio.run(
                reauth_flow.async_step_reauth_confirm(
                    {"email": "  new@b.se ", "password": "pw"}
                )
            )
        self.assertEqual(api_cls.call_args.args[:2], ("new@b.se", "pw"))
        self.assertEqual(res["reason"], "wrong_account")

        entry_uid = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old"},
            options={},
            unique_id="555",
        )
        uid_flow = cf_mod.GreenelyConfigFlow()
        uid_flow.hass = HomeAssistant()
        uid_flow._reauth_entry = entry_uid
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api):
            uid_res = asyncio.run(
                uid_flow.async_step_reauth_confirm(
                    {"email": "other@b.se", "password": "pw"}
                )
            )
        self.assertEqual(uid_res["reason"], "wrong_account")

        legacy_prices_entry = types.SimpleNamespace(
            data={"email": "a@b.se", "password": "pw", "facility_id": 1, "prices": False},
            options={},
        )
        opt_flow = cf_mod.GreenelyConfigFlow.async_get_options_flow(legacy_prices_entry)
        opt_flow.config_entry = legacy_prices_entry
        form = asyncio.run(opt_flow.async_step_init())
        defaults = {m.schema: m.default for m in form["data_schema"]}
        self.assertFalse(defaults["prices"])

    def test_step_facility_persists_valid_facility_timezone(self) -> None:
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        fake_api = _make_fake_api(
            facilities=[
                {
                    "id": 701,
                    "street": "Mannerheimintie 1",
                    "city": "Helsinki",
                    "timezone": "  Europe/Helsinki  ",
                    "is_primary": True,
                },
                {
                    "id": 702,
                    "street": "Blank TZ",
                    "timezone": "   ",
                    "is_primary": False,
                },
                {
                    "id": 703,
                    "street": "Non-String TZ",
                    "timezone": 123,
                    "is_primary": False,
                },
            ]
        )
        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api):
            asyncio.run(
                flow.async_step_user(
                    {"email": "user@example.fi", "password": "secret"}
                )
            )
        res_fi = asyncio.run(flow.async_step_facility({"facility_id": "701"}))
        self.assertEqual(res_fi["type"], "create_entry")
        self.assertEqual(res_fi["data"]["facility_timezone"], "Europe/Helsinki")

        res_blank = asyncio.run(flow.async_step_facility({"facility_id": "702"}))
        self.assertNotIn("facility_timezone", res_blank["data"])

        res_non_str = asyncio.run(flow.async_step_facility({"facility_id": "703"}))
        self.assertNotIn("facility_timezone", res_non_str["data"])


if __name__ == "__main__":
    unittest.main()

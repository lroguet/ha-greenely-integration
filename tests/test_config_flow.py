"""Tests for the Greenely Energy config, reauth, and options flows."""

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
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import selector

api_mod = importlib.import_module("custom_components.greenely_energy.api")
cf_mod = importlib.import_module("custom_components.greenely_energy.config_flow")


class TestConfigFlow(unittest.TestCase):
    """Tests for the two-step email/password -> facility selection config flow."""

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

        fake_api = MagicMock()
        fake_api.get_facility_ids.return_value = [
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

        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api) as api_cls:
            step2 = asyncio.run(
                flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )

        api_cls.assert_called_once_with("user@example.com", "secret")
        fake_api.ensure_auth.assert_called_once_with()
        fake_api.get_facility_ids.assert_called_once_with()

        self.assertEqual(step2["type"], "form")
        self.assertEqual(step2["step_id"], "facility")
        # Verify primary facility is pre-selected and uses SelectSelector with readable labels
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
                    "label": "Storgatan 1, 111 22, Stockholm (200) (Primary)",
                },
            ],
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
        non_primary_api = MagicMock()
        non_primary_api.get_facility_ids.return_value = [
            {"id": 300, "is_primary": False},
            {"id": 400},
        ]
        with patch.object(cf_mod, "GreenelyApi", return_value=non_primary_api):
            non_primary_step2 = asyncio.run(
                non_primary_flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )
        (np_marker, _), = non_primary_step2["data_schema"].items()
        self.assertEqual(np_marker.default, "300")

    def test_step_facility_aborts_when_already_configured(self) -> None:
        # 1. All facilities already configured -> aborts immediately without showing dropdown
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow._configured_unique_ids = {"100"}

        fake_api = MagicMock()
        fake_api.get_facility_ids.return_value = [
            {"id": 100, "street": "Sommarstugan 4", "is_primary": True}
        ]

        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api):
            res = asyncio.run(
                flow.async_step_user(
                    {"email": "user@example.com", "password": "secret"}
                )
            )
        self.assertEqual(res["type"], "abort")
        self.assertEqual(res["reason"], "already_configured")

        # 2. Multi-facility account with primary already configured -> excludes primary & pre-selects unconfigured
        multi_flow = cf_mod.GreenelyConfigFlow()
        multi_flow.hass = HomeAssistant()
        multi_flow._configured_unique_ids = {"100"}
        multi_api = MagicMock()
        multi_api.get_facility_ids.return_value = [
            {"id": 100, "street": "Home", "is_primary": True},
            {"id": 200, "street": "Cabin", "is_primary": False},
        ]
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

        # 3. Race condition: facility becomes configured before submission -> still aborts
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
            defaults = {m.schema: m.default for m in res["data_schema"]}
            self.assertEqual(defaults["email"], "a@b.se")

        # Recover on the same flow after errors and finish creating the entry
        good_api = MagicMock()
        good_api.get_facility_ids.return_value = [
            {"id": "ext-1", "is_primary": True}
        ]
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
        self.assertEqual(cf_mod.format_facility_label({"id": 42}), "Facility 42")
        self.assertEqual(
            cf_mod.format_facility_label({"id": 42, "is_primary": True}),
            "Facility 42 (Primary)",
        )
        self.assertEqual(
            cf_mod.format_entry_title({"id": 42}),
            "Greenely Energy Facility 42",
        )

    def test_reauth_flow_errors_and_recovery(self) -> None:
        entry = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old", "facility_id": 200},
            options={},
        )
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        flow._reauth_entry = entry

        # Initial step shows reauth_confirm with existing email pre-filled & selectors
        form = asyncio.run(flow.async_step_reauth(entry.data))
        self.assertEqual(form["type"], "form")
        self.assertEqual(form["step_id"], "reauth_confirm")
        defaults = {m.schema: m.default for m in form["data_schema"]}
        self.assertEqual(defaults["email"], "old@b.se")
        fields = {m.schema: val for m, val in form["data_schema"].items()}
        self.assertIsInstance(fields["email"], selector.TextSelector)
        self.assertEqual(fields["email"].config.type, "email")
        self.assertIsInstance(fields["password"], selector.TextSelector)
        self.assertEqual(fields["password"].config.type, "password")

        # All reauth error branches re-render the form and preserve changed email
        for auth_effect, facilities, expected_error in (
            (api_mod.GreenelyAuthError("invalid"), [], "invalid_auth"),
            (api_mod.GreenelyConnectionError("offline"), [], "cannot_connect"),
            (None, [], "no_facilities"),
            (RuntimeError("unexpected"), [], "unknown"),
        ):
            err_api = MagicMock()
            err_api.ensure_auth.side_effect = auth_effect
            err_api.get_facility_ids.return_value = facilities
            with patch.object(cf_mod, "GreenelyApi", return_value=err_api):
                err_res = asyncio.run(
                    flow.async_step_reauth_confirm(
                        {"email": "changed@b.se", "password": "wrong"}
                    )
                )
            self.assertEqual(err_res["type"], "form")
            self.assertEqual(err_res["step_id"], "reauth_confirm")
            self.assertEqual(err_res["errors"], {"base": expected_error})
            err_defaults = {m.schema: m.default for m in err_res["data_schema"]}
            self.assertEqual(err_defaults["email"], "changed@b.se")

        # Valid account owning facility 200 recovers on the same flow and updates credentials
        good_api = MagicMock()
        good_api.get_facility_ids.return_value = [{"id": 200, "is_primary": True}]
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api) as api_cls:
            ok_res = asyncio.run(
                flow.async_step_reauth_confirm(
                    {"email": "new@b.se", "password": "newpw"}
                )
            )
        api_cls.assert_called_once_with("new@b.se", "newpw")
        good_api.ensure_auth.assert_called_once_with()
        good_api.get_facility_ids.assert_called_once_with()
        self.assertEqual(ok_res["type"], "abort")
        self.assertEqual(ok_res["reason"], "reauth_successful")
        self.assertEqual(entry.data["email"], "new@b.se")
        self.assertEqual(entry.data["password"], "newpw")
        self.assertEqual(entry.data["facility_id"], 200)

        # Separate reauth flow: account that does not own facility 200 aborts with wrong_account
        wrong_flow = cf_mod.GreenelyConfigFlow()
        wrong_flow.hass = HomeAssistant()
        wrong_flow._reauth_entry = entry
        wrong_api = MagicMock()
        wrong_api.get_facility_ids.return_value = [{"id": 999, "is_primary": True}]
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api):
            wrong_res = asyncio.run(
                wrong_flow.async_step_reauth_confirm(
                    {"email": "other@b.se", "password": "pw"}
                )
            )
        self.assertEqual(wrong_res["type"], "abort")
        self.assertEqual(wrong_res["reason"], "wrong_account")

        # Separate reauth flow: entry without configured facility_id also succeeds cleanly
        no_fac_entry = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old"},
            options={},
        )
        no_fac_flow = cf_mod.GreenelyConfigFlow()
        no_fac_flow.hass = HomeAssistant()
        no_fac_flow._reauth_entry = no_fac_entry
        with patch.object(cf_mod, "GreenelyApi", return_value=good_api):
            no_fac_res = asyncio.run(
                no_fac_flow.async_step_reauth_confirm(
                    {"email": "new2@b.se", "password": "pw2"}
                )
            )
        self.assertEqual(no_fac_res["reason"], "reauth_successful")

    def test_options_flow_selectors_and_clean_options(self) -> None:
        # Modern entry: facility_id lives in data, not duplicated in options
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

        # Submitting options without statistics_backfill_days skips int coercion
        minimal_res = asyncio.run(
            opt_flow.async_step_init(
                {
                    "energy_statistics": False,
                    "prices": False,
                }
            )
        )
        self.assertNotIn("statistics_backfill_days", minimal_res["data"])
        self.assertFalse(minimal_res["data"]["energy_statistics"])

        # Legacy entry: facility_id only in options is preserved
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
        # 1. Strips whitespace around email (leaves password untouched), ignores empty/bool facility IDs,
        # handles Unicode digits safely, and handles unknown selected facility without KeyError
        flow = cf_mod.GreenelyConfigFlow()
        flow.hass = HomeAssistant()
        fake_api = MagicMock()
        fake_api.get_facility_ids.return_value = [
            {"id": "", "is_primary": True},
            {"id": "   "},
            {"id": True},
            {"id": "²", "street": "Unicode St"},
        ]
        with patch.object(cf_mod, "GreenelyApi", return_value=fake_api) as api_cls:
            step2 = asyncio.run(
                flow.async_step_user(
                    {"email": "  user@example.com  ", "password": " pw "}
                )
            )
        api_cls.assert_called_once_with("user@example.com", " pw ")
        self.assertEqual(step2["step_id"], "facility")

        # Unknown facility_id submission re-renders form with error instead of KeyError
        bad_sel = asyncio.run(flow.async_step_facility({"facility_id": "nonexistent"}))
        self.assertEqual(bad_sel["type"], "form")
        self.assertEqual(bad_sel["step_id"], "facility")
        self.assertEqual(bad_sel["errors"], {"base": "unknown"})

        # Unicode digit facility ID "²" does not crash int("²")
        created = asyncio.run(flow.async_step_facility({"facility_id": "²"}))
        self.assertEqual(created["type"], "create_entry")
        self.assertEqual(created["data"]["email"], "user@example.com")
        self.assertEqual(created["data"]["facility_id"], "²")

        # 2. Reauth strips email and respects facility_id=0 and unique_id fallback
        entry_zero = types.SimpleNamespace(
            data={"email": "old@b.se", "password": "old", "facility_id": 0},
            options={},
            unique_id="0",
        )
        reauth_flow = cf_mod.GreenelyConfigFlow()
        reauth_flow.hass = HomeAssistant()
        reauth_flow._reauth_entry = entry_zero
        wrong_api = MagicMock()
        wrong_api.get_facility_ids.return_value = [{"id": 999}]
        with patch.object(cf_mod, "GreenelyApi", return_value=wrong_api) as api_cls:
            res = asyncio.run(
                reauth_flow.async_step_reauth_confirm(
                    {"email": "  new@b.se ", "password": "pw"}
                )
            )
        api_cls.assert_called_once_with("new@b.se", "pw")
        self.assertEqual(res["reason"], "wrong_account")

        # Legacy entry with facility_id only in unique_id still verifies ownership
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

        # 3. OptionsFlow honors legacy entry.data["prices"] when not yet in entry.options
        legacy_prices_entry = types.SimpleNamespace(
            data={"email": "a@b.se", "password": "pw", "facility_id": 1, "prices": False},
            options={},
        )
        opt_flow = cf_mod.GreenelyConfigFlow.async_get_options_flow(legacy_prices_entry)
        opt_flow.config_entry = legacy_prices_entry
        form = asyncio.run(opt_flow.async_step_init())
        defaults = {m.schema: m.default for m in form["data_schema"]}
        self.assertFalse(defaults["prices"])


if __name__ == "__main__":
    unittest.main()

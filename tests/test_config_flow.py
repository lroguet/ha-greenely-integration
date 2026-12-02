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

api_mod = importlib.import_module("custom_components.greenely_energy.api")
cf_mod = importlib.import_module("custom_components.greenely_energy.config_flow")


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
                {
                    "energy_statistics": True,
                    "statistics_backfill_days": 180,
                    "prices": False,
                }
            )
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["data"]["facility_id"], 777)
        self.assertFalse(res["data"]["prices"])


if __name__ == "__main__":
    unittest.main()

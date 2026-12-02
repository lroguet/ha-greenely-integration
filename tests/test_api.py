"""Tests for the Greenely API client."""

from __future__ import annotations

from datetime import date
import importlib
import unittest
from unittest.mock import MagicMock, patch

try:
    from tests.common import install_ha_stubs
except ModuleNotFoundError:
    from common import install_ha_stubs

install_ha_stubs()

api_mod = importlib.import_module("custom_components.greenely_energy.api")


class TestGreenelyApi(unittest.TestCase):
    """Tests for GreenelyApi authentication and endpoint methods."""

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


if __name__ == "__main__":
    unittest.main()

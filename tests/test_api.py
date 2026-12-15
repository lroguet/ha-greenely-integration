"""Tests for the Greenely API client."""

from __future__ import annotations

import base64
from datetime import date
import importlib
import json
import time
import unittest
from unittest.mock import MagicMock, patch

try:
    from tests.common import install_ha_stubs
except ModuleNotFoundError:
    from common import install_ha_stubs

install_ha_stubs()

api_mod = importlib.import_module("custom_components.greenely_energy.api")


def _make_jwt(exp: int) -> str:
    """Build an unsigned test JWT with the given numeric exp claim."""
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload = (
        base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode("utf-8"))
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.sig"


class TestGreenelyApi(unittest.TestCase):
    """Tests for GreenelyApi authentication and endpoint methods."""

    def test_api_ensure_auth_caches_jwt_and_checks_when_forced(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")

        # 401 on login -> GreenelyAuthError
        unauth = MagicMock(status_code=401, text="Unauthorized")
        with (
            patch.object(api_mod.httpx, "post", return_value=unauth),
            self.assertRaises(api_mod.GreenelyAuthError),
        ):
            client.ensure_auth()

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

        # 200 on login sets JWT; subsequent ensure_auth() skips /v1/checkauth (0 HTTP calls)
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        with patch.object(api_mod.httpx, "post", return_value=ok_login):
            client.ensure_auth()
        self.assertTrue(client._jwt.startswith("JWT "))

        with (
            patch.object(client, "_raw_get") as mock_raw_get,
            patch.object(api_mod.httpx, "post") as mock_post,
        ):
            client.ensure_auth()
        mock_raw_get.assert_not_called()
        mock_post.assert_not_called()

        # Expiring JWT triggers proactive re-login without calling /v1/checkauth
        client._jwt = f"JWT {_make_jwt(int(time.time()) + 10)}"
        with (
            patch.object(client, "_raw_get") as mock_raw_get,
            patch.object(api_mod.httpx, "post", return_value=ok_login) as mock_post,
        ):
            client.ensure_auth()
        mock_raw_get.assert_not_called()
        mock_post.assert_called_once()

        # Explicit force_check=True hits /v1/checkauth and handles 503 vs 401
        with (
            patch.object(client, "_raw_get", return_value=unavailable),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            client.ensure_auth(force_check=True)

        expired = MagicMock(status_code=401, text="expired")
        with (
            patch.object(client, "_raw_get", return_value=expired),
            patch.object(api_mod.httpx, "post", return_value=ok_login) as mock_post,
        ):
            client.ensure_auth(force_check=True)
        mock_post.assert_called_once()

    def test_api_get_retries_once_on_401_and_skips_retry_on_400(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        client._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        client._headers["Authorization"] = client._jwt

        fresh_jwt = _make_jwt(int(time.time()) + 7200)
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": fresh_jwt}
        unauth = MagicMock(status_code=401, text="Unauthorized")
        ok_data = MagicMock(status_code=200)
        ok_data.json.return_value = {"data": {"ok": True}}

        # 401 triggers single re-login and retries the GET once
        with (
            patch.object(api_mod.httpx, "get", side_effect=[unauth, ok_data]) as mock_get,
            patch.object(api_mod.httpx, "post", return_value=ok_login) as mock_post,
        ):
            resp = client._get("https://api2.greenely.com/v1/facilities/555/spot-price")
        self.assertIs(resp, ok_data)
        self.assertEqual(mock_get.call_count, 2)
        mock_post.assert_called_once()
        self.assertEqual(client._jwt, f"JWT {fresh_jwt}")

        # 400 does NOT trigger auth retry (e.g. get_hourly_cost parameter fallback)
        bad_req = MagicMock(status_code=400, text="bad request")
        with (
            patch.object(api_mod.httpx, "get", return_value=bad_req) as mock_get,
            patch.object(api_mod.httpx, "post") as mock_post,
        ):
            resp_400 = client._get("https://api2.greenely.com/v1/facilities/555/consumption")
        self.assertIs(resp_400, bad_req)
        mock_get.assert_called_once()
        mock_post.assert_not_called()

        # Re-login auth rejection during 401 retry raises GreenelyAuthError
        bad_login = MagicMock(status_code=401, text="bad credentials")
        with (
            patch.object(api_mod.httpx, "get", return_value=unauth),
            patch.object(api_mod.httpx, "post", return_value=bad_login),
            self.assertRaises(api_mod.GreenelyAuthError),
        ):
            client._get("https://api2.greenely.com/v1/facilities/555/spot-price")

        # Re-login 503 during 401 retry raises GreenelyConnectionError
        client._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        unavailable = MagicMock(status_code=503, text="unavailable")
        with (
            patch.object(api_mod.httpx, "get", return_value=unauth),
            patch.object(api_mod.httpx, "post", return_value=unavailable),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            client._get("https://api2.greenely.com/v1/facilities/555/spot-price")

        # Double-checked lock: if another thread already rotated _jwt, skip redundant login
        rotated_jwt = f"JWT {_make_jwt(int(time.time()) + 9000)}"

        def fake_get_with_concurrent_rotation(*_args, **_kwargs):
            if client._jwt != rotated_jwt:
                client._jwt = rotated_jwt
                client._headers["Authorization"] = rotated_jwt
                return unauth
            return ok_data

        client._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        client._headers["Authorization"] = client._jwt
        with (
            patch.object(
                api_mod.httpx, "get", side_effect=fake_get_with_concurrent_rotation
            ) as mock_get,
            patch.object(client, "_login_unlocked") as mock_login,
        ):
            resp_rotated = client._get(
                "https://api2.greenely.com/v1/facilities/555/spot-price"
            )
        self.assertIs(resp_rotated, ok_data)
        self.assertEqual(mock_get.call_count, 2)
        mock_login.assert_not_called()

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

    def test_api_errors_log_at_debug_not_warning_or_error(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        client._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        client._headers["Authorization"] = client._jwt

        server_err = MagicMock(
            status_code=503, text="Service Unavailable", reason_phrase="Service Unavailable"
        )
        with self.assertNoLogs("custom_components.greenely_energy.api", level="WARNING"):
            with patch.object(
                api_mod.httpx, "get", side_effect=api_mod.httpx.HTTPError("timeout")
            ):
                self.assertIsNone(client._raw_get("https://api2.greenely.com/v1/test"))

            with patch.object(client, "_get", return_value=server_err):
                self.assertIsNone(client.get_monthly_cost(date(2026, 11, 29)))
                self.assertIsNone(client.get_spot_price(date(2026, 11, 29)))
                self.assertIsNone(
                    client.get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))
                )
                self.assertIsNone(
                    client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))
                )
                self.assertIsNone(client.get_facility_id())
                self.assertIsNone(client.get_facility_ids())

            with (
                patch.object(
                    api_mod.httpx, "post", side_effect=api_mod.httpx.HTTPError("down")
                ),
                self.assertRaises(api_mod.GreenelyConnectionError),
            ):
                client._login_unlocked()

            with (
                patch.object(api_mod.httpx, "post", return_value=server_err),
                self.assertRaises(api_mod.GreenelyConnectionError),
            ):
                client._login_unlocked()

    def test_jwt_is_expiring_edge_cases(self) -> None:
        self.assertFalse(api_mod._jwt_is_expiring(""))
        self.assertFalse(api_mod._jwt_is_expiring("   "))
        self.assertFalse(api_mod._jwt_is_expiring("not-three-segments"))
        self.assertFalse(api_mod._jwt_is_expiring("a.!!!.c"))

        list_payload = base64.urlsafe_b64encode(b'["not-a-dict"]').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{list_payload}.c"))

        bool_exp = base64.urlsafe_b64encode(b'{"exp": true}').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{bool_exp}.c"))

        str_exp = base64.urlsafe_b64encode(b'{"exp": "soon"}').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{str_exp}.c"))

    def test_api_facilities_and_auth_additional_paths(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")

        # Login with default facility_id="primary" must NOT implicitly fetch /v1/facilities/
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        with (
            patch.object(api_mod.httpx, "post", return_value=ok_login),
            patch.object(client, "get_facility_id") as mock_fid,
        ):
            client.ensure_auth()
        mock_fid.assert_not_called()

        # 403 on /v1/facilities/ with default facility_id="primary" retries login once
        # and returns None without recursing infinitely
        unauth_client = api_mod.GreenelyApi("user@example.com", "secret")
        forbidden = MagicMock(status_code=403, text="Forbidden", reason_phrase="Forbidden")
        with (
            patch.object(api_mod.httpx, "post", return_value=ok_login) as mock_post,
            patch.object(api_mod.httpx, "get", return_value=forbidden) as mock_get,
        ):
            self.assertIsNone(unauth_client.get_facility_id())
        self.assertEqual(mock_post.call_count, 2)  # initial login + single 403 retry
        self.assertEqual(mock_get.call_count, 2)  # initial GET + single retry GET

        # _get proactively calls ensure_auth when JWT is missing
        fresh_client = api_mod.GreenelyApi("user@example.com", "secret")
        ok_resp = MagicMock(status_code=200)
        with (
            patch.object(fresh_client, "ensure_auth") as mock_ensure,
            patch.object(fresh_client, "_raw_get", return_value=ok_resp),
        ):
            self.assertIs(fresh_client._get("https://api2.greenely.com/v1/test"), ok_resp)
        mock_ensure.assert_called_once()

        # force_check=True handles both HTTP 200 and network failure (None)
        ok_check = MagicMock(status_code=200)
        with (
            patch.object(client, "_raw_get", return_value=ok_check),
            patch.object(api_mod.httpx, "post") as mock_post,
        ):
            client.ensure_auth(force_check=True)
        mock_post.assert_not_called()

        with (
            patch.object(client, "_raw_get", return_value=None),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            client.ensure_auth(force_check=True)

        # get_facility_id: empty list -> None, non-primary fallback -> first facility, None response -> None
        empty_resp = MagicMock(status_code=200)
        empty_resp.json.return_value = {"data": []}
        with patch.object(client, "_get", return_value=empty_resp):
            self.assertIsNone(client.get_facility_id())

        non_primary_resp = MagicMock(status_code=200)
        non_primary_resp.json.return_value = {
            "data": [{"id": 333, "is_primary": False}, {"id": 444}]
        }
        with patch.object(client, "_get", return_value=non_primary_resp):
            self.assertEqual(client.get_facility_id(), "333")
            self.assertEqual(
                client.get_facility_ids(),
                [{"id": 333, "is_primary": False}, {"id": 444}],
            )

        with patch.object(client, "_get", return_value=None):
            self.assertIsNone(client.get_facility_id())
            self.assertIsNone(client.get_facility_ids())
            self.assertIsNone(
                client.get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))
            )
            self.assertIsNone(
                client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))
            )

    def test_api_handles_malformed_json_and_unexpected_payload_shapes(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        client._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        client._headers["Authorization"] = client._jwt

        bad_json = MagicMock(status_code=200, text="<html>502</html>")
        bad_json.json.side_effect = json.JSONDecodeError("Expecting value", "", 0)

        non_dict_json = MagicMock(status_code=200)
        non_dict_json.json.return_value = ["unexpected-list"]

        wrong_data_type = MagicMock(status_code=200)
        wrong_data_type.json.return_value = {"data": "not-a-dict-or-list"}

        # Login with invalid JSON, non-dict JSON, missing/empty/non-str jwt -> GreenelyConnectionError
        for bad_login_payload in (
            bad_json,
            non_dict_json,
            MagicMock(status_code=200, **{"json.return_value": {}}),
            MagicMock(status_code=200, **{"json.return_value": {"jwt": None}}),
            MagicMock(status_code=200, **{"json.return_value": {"jwt": "   "}}),
        ):
            with (
                patch.object(api_mod.httpx, "post", return_value=bad_login_payload),
                self.assertNoLogs(
                    "custom_components.greenely_energy.api", level="WARNING"
                ),
                self.assertRaises(api_mod.GreenelyConnectionError),
            ):
                client._login_unlocked()

        # Data endpoints return None gracefully (and log at DEBUG only) on malformed payloads
        for bad_resp in (bad_json, non_dict_json, wrong_data_type):
            with (
                patch.object(client, "_get", return_value=bad_resp),
                self.assertNoLogs(
                    "custom_components.greenely_energy.api", level="WARNING"
                ),
            ):
                self.assertIsNone(client.get_monthly_cost(date(2026, 11, 29)))
                self.assertIsNone(
                    client.get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))
                )
                self.assertIsNone(
                    client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))
                )
                self.assertIsNone(client.get_facility_id())
                self.assertIsNone(client.get_facility_ids())

        for bad_spot_resp in (bad_json, non_dict_json):
            with patch.object(client, "_get", return_value=bad_spot_resp):
                self.assertIsNone(client.get_spot_price(date(2026, 11, 29)))

        # get_facility_id filters non-dict items and items missing "id"
        malformed_facilities = MagicMock(status_code=200)
        malformed_facilities.json.return_value = {
            "data": ["bad", {"is_primary": True}, {"id": 888, "is_primary": False}]
        }
        with patch.object(client, "_get", return_value=malformed_facilities):
            self.assertEqual(client.get_facility_id(), "888")

        no_valid_facilities = MagicMock(status_code=200)
        no_valid_facilities.json.return_value = {"data": ["bad", {"street": "No ID"}]}
        with patch.object(client, "_get", return_value=no_valid_facilities):
            self.assertIsNone(client.get_facility_id())

    def test_api_accepts_list_data_for_empty_ranges_and_strips_auth_on_login(
        self,
    ) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id("555")
        client._jwt = f"JWT {_make_jwt(int(time.time()) + 10)}"
        client._headers["Authorization"] = client._jwt

        # Login must not send stale Authorization header
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        with patch.object(api_mod.httpx, "post", return_value=ok_login) as mock_post:
            client.ensure_auth()
        self.assertNotIn("Authorization", mock_post.call_args.kwargs["headers"])

        # Empty list {"data": []} is treated as empty data (not None failure)
        empty_list = MagicMock(status_code=200)
        empty_list.json.return_value = {"data": []}
        with patch.object(client, "_get", return_value=empty_list):
            self.assertEqual(client.get_monthly_cost(date(2026, 11, 29)), {})
            self.assertEqual(
                client.get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29)), []
            )
            self.assertEqual(
                client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29)), []
            )

        # Non-empty list works for hourly usage/cost, while unexpected for monthly cost
        hourly_list = MagicMock(status_code=200)
        hourly_list.json.return_value = {
            "data": [{"localtime": "2026-11-28 00:00", "usage": 1000, "cost": 50000}]
        }
        with patch.object(client, "_get", return_value=hourly_list):
            self.assertIsNone(client.get_monthly_cost(date(2026, 11, 29)))
            self.assertEqual(
                len(client.get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))), 1
            )
            self.assertEqual(
                len(client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))), 1
            )

    def test_api_stability_missing_data_key_token_strip_cost_fallback_and_encoding(
        self,
    ) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        client.set_facility_id(" fac/1 ")

        # Login strips whitespace from JWT and avoids double-prefixing
        padded_jwt = _make_jwt(int(time.time()) + 3600)
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": f"  {padded_jwt}\n"}
        with patch.object(api_mod.httpx, "post", return_value=ok_login):
            client.ensure_auth()
        self.assertEqual(client._jwt, f"JWT {padded_jwt}")
        self.assertNotIn("Authorization", client._headers)

        prefixed_login = MagicMock(status_code=200)
        prefixed_login.json.return_value = {"jwt": f"JWT {padded_jwt}"}
        with patch.object(api_mod.httpx, "post", return_value=prefixed_login):
            client._login_unlocked()
        self.assertEqual(client._jwt, f"JWT {padded_jwt}")

        # _jwt_is_expiring handles NaN/Inf exp claims safely
        nan_exp = base64.urlsafe_b64encode(b'{"exp": NaN}').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{nan_exp}.c"))
        inf_exp = base64.urlsafe_b64encode(b'{"exp": Infinity}').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{inf_exp}.c"))

        # URL-encodes facility_id in request paths
        ok_empty = MagicMock(status_code=200)
        ok_empty.json.return_value = {"data": {}}
        with patch.object(client, "_get", return_value=ok_empty) as mock_get:
            client.get_spot_price(date(2026, 11, 29))
        self.assertIn("/facilities/fac%2F1/spot-price", mock_get.call_args.args[0])

        # HTTP 200 JSON missing "data" key must return None (not silent empty dict/list)
        missing_data = MagicMock(status_code=200)
        missing_data.json.return_value = {"error": "maintenance"}
        with patch.object(client, "_get", return_value=missing_data):
            self.assertIsNone(client.get_monthly_cost(date(2026, 11, 29)))
            self.assertIsNone(
                client.get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))
            )
            self.assertIsNone(
                client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))
            )
            self.assertIsNone(client.get_facility_id())
            self.assertIsNone(client.get_facility_ids())

        # get_hourly_cost only tries fallback URL on HTTP 400/422, not on None/503/429/403
        for fail_resp in (
            None,
            MagicMock(status_code=503, text="unavailable"),
            MagicMock(status_code=429, text="rate limited"),
            MagicMock(status_code=403, text="forbidden"),
        ):
            with patch.object(client, "_get", return_value=fail_resp) as mock_get:
                self.assertIsNone(
                    client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))
                )
            self.assertEqual(mock_get.call_count, 1)

        # HTTP 422 still triggers fallback URL without operation=sum
        unprocessable = MagicMock(status_code=422, text="unprocessable")
        ok_cost = MagicMock(status_code=200)
        ok_cost.json.return_value = {"data": []}
        with patch.object(
            client, "_get", side_effect=[unprocessable, ok_cost]
        ) as mock_get:
            self.assertEqual(
                client.get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29)), []
            )
        self.assertEqual(mock_get.call_count, 2)

        # ensure_auth(force_check=True) only re-logs in on 401/403; 404/302 raises ConnectionError
        for unexpected_status in (302, 404, 429, 500):
            resp = MagicMock(status_code=unexpected_status, text="err")
            with (
                patch.object(client, "_raw_get", return_value=resp),
                patch.object(api_mod.httpx, "post") as mock_post,
                self.assertRaises(api_mod.GreenelyConnectionError),
            ):
                client.ensure_auth(force_check=True)
            mock_post.assert_not_called()

        # get_facility_id ignores empty string / whitespace / bool facility IDs
        weird_facs = MagicMock(status_code=200)
        weird_facs.json.return_value = {
            "data": [
                {"id": "", "is_primary": True},
                {"id": "   ", "is_primary": True},
                {"id": True, "is_primary": True},
                {"id": 777, "is_primary": False},
            ]
        }
        with patch.object(client, "_get", return_value=weird_facs):
            self.assertEqual(client.get_facility_id(), "777")

    def test_api_get_passes_snapshot_auth_header_without_header_race(self) -> None:
        client = api_mod.GreenelyApi("user@example.com", "secret")
        old_jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        fresh_jwt = _make_jwt(int(time.time()) + 7200)
        client._jwt = old_jwt

        sent_auth_headers: list[str] = []
        unauth = MagicMock(status_code=401, text="Unauthorized")
        ok_data = MagicMock(status_code=200)
        ok_data.json.return_value = {"data": {}}
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": fresh_jwt}

        def fake_httpx_get(_url, *, headers, timeout):
            sent_auth_headers.append(headers["Authorization"])
            return unauth if len(sent_auth_headers) == 1 else ok_data

        with (
            patch.object(api_mod.httpx, "get", side_effect=fake_httpx_get),
            patch.object(api_mod.httpx, "post", return_value=ok_login),
        ):
            resp = client._get("https://api2.greenely.com/v1/facilities/555/spot-price")

        self.assertIs(resp, ok_data)
        self.assertEqual(sent_auth_headers, [old_jwt, f"JWT {fresh_jwt}"])
        self.assertNotIn("Authorization", client._headers)


if __name__ == "__main__":
    unittest.main()

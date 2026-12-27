"""Tests for the async Greenely API client."""

from __future__ import annotations

import asyncio
import base64
from datetime import date
import importlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock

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


def _make_http_client() -> MagicMock:
    """Create a mock httpx.AsyncClient with AsyncMock get/post methods."""
    client = MagicMock()
    client.get = AsyncMock()
    client.post = AsyncMock()
    return client


class TestGreenelyApi(unittest.TestCase):
    """Tests for async GreenelyApi authentication and endpoint methods."""

    def test_ensure_auth_caches_jwt_and_handles_errors(self) -> None:
        http = _make_http_client()
        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api.set_facility_id("555")

        # 401 (wrong credentials) and 422 (FastAPI email/payload validation) -> GreenelyAuthError
        http.post.return_value = MagicMock(
            status_code=401,
            text='{"title":"Wrong username or password","description":"..."}',
        )
        with self.assertRaises(api_mod.GreenelyAuthError):
            asyncio.run(api.async_ensure_auth())

        http.post.return_value = MagicMock(
            status_code=422,
            text='{"detail":[{"type":"value_error","loc":["body","email"]}]}',
        )
        with self.assertRaises(api_mod.GreenelyAuthError):
            asyncio.run(api.async_ensure_auth())

        # 400, 403 (e.g. WAF/proxy block), and 503 on login -> GreenelyConnectionError
        for conn_status, body in (
            (400, "Bad Request"),
            (403, "<html>403 Forbidden</html>"),
            (503, "Service Unavailable"),
        ):
            http.post.return_value = MagicMock(status_code=conn_status, text=body)
            with self.assertRaises(api_mod.GreenelyConnectionError):
                asyncio.run(api.async_ensure_auth())

        # Network error -> GreenelyConnectionError
        http.post.side_effect = api_mod.httpx.HTTPError("timeout")
        with self.assertRaises(api_mod.GreenelyConnectionError):
            asyncio.run(api.async_ensure_auth())

        # 200 on login caches JWT (uses json= payload, no Authorization header)
        http.post.side_effect = None
        fresh_jwt = _make_jwt(int(time.time()) + 3600)
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": f"  {fresh_jwt}\n"}
        http.post.return_value = ok_login
        asyncio.run(api.async_ensure_auth())
        self.assertEqual(api._jwt, f"JWT {fresh_jwt}")
        self.assertEqual(
            http.post.call_args.kwargs["json"],
            {"email": "user@example.com", "password": "secret"},
        )
        self.assertNotIn("Authorization", http.post.call_args.kwargs["headers"])

        # Subsequent async_ensure_auth() with valid JWT makes 0 HTTP calls
        http.post.reset_mock()
        http.get.reset_mock()
        asyncio.run(api.async_ensure_auth())
        http.post.assert_not_called()
        http.get.assert_not_called()

        # Expiring JWT triggers proactive re-login and avoids double-prefixing
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 10)}"
        prefixed_login = MagicMock(status_code=200)
        prefixed_login.json.return_value = {"jwt": f"JWT {fresh_jwt}"}
        http.post.return_value = prefixed_login
        asyncio.run(api.async_ensure_auth())
        http.post.assert_awaited_once()
        self.assertEqual(api._jwt, f"JWT {fresh_jwt}")

    def test_get_retries_once_on_401_and_snapshots_auth_header(self) -> None:
        http = _make_http_client()
        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api.set_facility_id("555")
        old_jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        fresh_jwt = _make_jwt(int(time.time()) + 7200)
        api._jwt = old_jwt

        unauth = MagicMock(status_code=401, text="Unauthorized")
        ok_data = MagicMock(status_code=200)
        ok_data.json.return_value = {"data": {"ok": True}}
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": fresh_jwt}
        http.post.return_value = ok_login

        sent_auth_headers: list[str] = []

        async def fake_get(_url, *, params=None, headers, timeout):
            sent_auth_headers.append(headers["Authorization"])
            return unauth if len(sent_auth_headers) == 1 else ok_data

        http.get.side_effect = fake_get
        resp = asyncio.run(
            api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
        )
        self.assertIs(resp, ok_data)
        self.assertEqual(sent_auth_headers, [old_jwt, f"JWT {fresh_jwt}"])
        http.post.assert_awaited_once()
        self.assertEqual(api._jwt, f"JWT {fresh_jwt}")
        self.assertNotIn("Authorization", api._headers)

        # 400 and 403 do NOT trigger auth retry
        http.get.side_effect = None
        for no_retry_status, body in ((400, "bad request"), (403, "Forbidden")):
            http.get.reset_mock()
            http.post.reset_mock()
            err_resp = MagicMock(status_code=no_retry_status, text=body)
            http.get.return_value = err_resp
            resp = asyncio.run(
                api._async_get("https://api2.greenely.com/v1/facilities/555/consumption")
            )
            self.assertIs(resp, err_resp)
            http.get.assert_awaited_once()
            http.post.assert_not_awaited()

        # Re-login 401 during retry raises GreenelyAuthError and clears JWT
        http.get.return_value = unauth
        http.post.return_value = MagicMock(status_code=401, text="bad creds")
        with self.assertRaises(api_mod.GreenelyAuthError):
            asyncio.run(
                api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
            )
        self.assertEqual(api._jwt, "")

        # Re-login 503 during retry raises GreenelyConnectionError
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        http.post.return_value = MagicMock(status_code=503, text="unavailable")
        with self.assertRaises(api_mod.GreenelyConnectionError):
            asyncio.run(
                api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
            )

        # Double-checked lock: concurrent token rotation skips redundant login
        rotated_jwt = f"JWT {_make_jwt(int(time.time()) + 9000)}"
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        http.post.reset_mock()

        async def fake_rotated_get(_url, *, params=None, headers, timeout):
            if api._jwt != rotated_jwt:
                api._jwt = rotated_jwt
                return unauth
            return ok_data

        http.get.side_effect = fake_rotated_get
        resp_rotated = asyncio.run(
            api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
        )
        self.assertIs(resp_rotated, ok_data)
        http.post.assert_not_awaited()

        # Missing JWT triggers proactive async_ensure_auth before GET
        api._jwt = ""
        http.get.side_effect = None
        http.get.return_value = ok_data
        http.post.return_value = ok_login
        resp_fresh = asyncio.run(
            api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
        )
        self.assertIs(resp_fresh, ok_data)
        http.post.assert_awaited_once()

    def test_endpoints_params_encoding_fallbacks_and_facilities(self) -> None:
        http = _make_http_client()
        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        api.set_facility_id(" fac/1 ")

        ok_dict = MagicMock(status_code=200)
        ok_dict.json.return_value = {"data": {}}
        http.get.return_value = ok_dict

        # Spot price & monthly cost URLs and query params
        asyncio.run(api.async_get_spot_price(date(2026, 11, 29)))
        spot_call = http.get.call_args_list[0]
        self.assertTrue(spot_call.args[0].endswith("/facilities/fac%2F1/spot-price"))
        self.assertEqual(
            spot_call.kwargs["params"],
            {"from": "2026-11-28", "to": "2026-12-01", "resolution": "hourly"},
        )

        asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29)))
        month_call = http.get.call_args_list[1]
        self.assertTrue(month_call.args[0].endswith("/facilities/fac%2F1/consumption"))
        self.assertEqual(
            month_call.kwargs["params"],
            {
                "from": "2026-11-01",
                "to": "2026-12-01",
                "resolution": "daily",
                "unit": "currency",
                "operation": "sum",
            },
        )

        # Hourly usage zero-padded dates
        asyncio.run(api.async_get_hourly_usage(date(2026, 3, 5), date(2026, 3, 9)))
        usage_call = http.get.call_args_list[2]
        self.assertEqual(
            usage_call.kwargs["params"],
            {"from": "2026-03-05", "to": "2026-03-09", "resolution": "hourly"},
        )

        # Hourly cost falls back without operation=sum on 400 and 422
        for fallback_status in (400, 422):
            http.get.reset_mock()
            bad = MagicMock(status_code=fallback_status, text="bad")
            ok_cost = MagicMock(status_code=200)
            ok_cost.json.return_value = {
                "data": {"0": {"localtime": "2026-03-05 00:00", "cost": 100000}}
            }
            http.get.side_effect = [bad, ok_cost]
            res = asyncio.run(
                api.async_get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6))
            )
            self.assertIn("0", res)
            self.assertEqual(http.get.await_count, 2)
            self.assertEqual(
                http.get.call_args_list[0].kwargs["params"]["operation"], "sum"
            )
            self.assertNotIn("operation", http.get.call_args_list[1].kwargs["params"])

        # Hourly cost does NOT retry fallback URL on network error, 503, 429, or 403
        http.get.side_effect = api_mod.httpx.HTTPError("timeout")
        http.get.reset_mock()
        self.assertIsNone(
            asyncio.run(api.async_get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6)))
        )
        self.assertEqual(http.get.await_count, 1)

        http.get.side_effect = None
        for fail_status in (503, 429):
            http.get.reset_mock()
            http.get.return_value = MagicMock(status_code=fail_status, text="err")
            self.assertIsNone(
                asyncio.run(
                    api.async_get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6))
                )
            )
            self.assertEqual(http.get.await_count, 1)

        # Facilities: primary selection, non-primary fallback, invalid ID filtering, empty list
        primary_resp = MagicMock(status_code=200)
        primary_resp.json.return_value = {
            "data": [
                "bad",
                {"id": "", "is_primary": True},
                {"id": "   ", "is_primary": True},
                {"id": True, "is_primary": True},
                {"id": 111, "is_primary": False},
                {"id": 222, "is_primary": True},
            ]
        }
        http.get.return_value = primary_resp
        self.assertEqual(asyncio.run(api.async_get_facility_id()), "222")

        non_primary_resp = MagicMock(status_code=200)
        non_primary_resp.json.return_value = {
            "data": [{"id": 333, "is_primary": False}, {"id": 444}]
        }
        http.get.return_value = non_primary_resp
        self.assertEqual(asyncio.run(api.async_get_facility_id()), "333")
        self.assertEqual(
            asyncio.run(api.async_get_facility_ids()),
            [{"id": 333, "is_primary": False}, {"id": 444}],
        )

        empty_facs = MagicMock(status_code=200)
        empty_facs.json.return_value = {"data": []}
        http.get.return_value = empty_facs
        self.assertIsNone(asyncio.run(api.async_get_facility_id()))

        # 401 on /v1/facilities/ retries login once and returns None without recursing
        unauth_http = _make_http_client()
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        unauth_http.post.return_value = ok_login
        unauth_http.get.return_value = MagicMock(status_code=401, text="Unauthorized")
        unauth_api = api_mod.GreenelyApi("user@example.com", "secret", unauth_http)
        self.assertIsNone(asyncio.run(unauth_api.async_get_facility_id()))
        self.assertEqual(unauth_http.post.await_count, 2)
        self.assertEqual(unauth_http.get.await_count, 2)

        # 403 on /v1/facilities/ does NOT retry login (returns None after single GET)
        forbidden_http = _make_http_client()
        forbidden_http.post.return_value = ok_login
        forbidden_http.get.return_value = MagicMock(status_code=403, text="Forbidden")
        forbidden_api = api_mod.GreenelyApi("user@example.com", "secret", forbidden_http)
        self.assertIsNone(asyncio.run(forbidden_api.async_get_facility_id()))
        self.assertEqual(forbidden_http.post.await_count, 1)
        self.assertEqual(forbidden_http.get.await_count, 1)

    def test_malformed_json_list_data_and_debug_only_logging(self) -> None:
        http = _make_http_client()
        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api.set_facility_id("555")
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"

        bad_json = MagicMock(status_code=200, text="<html>502</html>")
        bad_json.json.side_effect = json.JSONDecodeError("Expecting value", "", 0)
        non_dict_json = MagicMock(status_code=200)
        non_dict_json.json.return_value = ["unexpected-list"]
        missing_data = MagicMock(status_code=200)
        missing_data.json.return_value = {"error": "maintenance"}
        wrong_data_type = MagicMock(status_code=200)
        wrong_data_type.json.return_value = {"data": "not-a-dict-or-list"}
        server_err = MagicMock(status_code=503, text="Service Unavailable")

        # Malformed login payloads raise GreenelyConnectionError without WARNING logs
        for bad_login in (
            bad_json,
            non_dict_json,
            MagicMock(status_code=200, **{"json.return_value": {}}),
            MagicMock(status_code=200, **{"json.return_value": {"jwt": None}}),
            MagicMock(status_code=200, **{"json.return_value": {"jwt": "   "}}),
        ):
            http.post.return_value = bad_login
            with (
                self.assertNoLogs("custom_components.greenely_energy.api", level="WARNING"),
                self.assertRaises(api_mod.GreenelyConnectionError),
            ):
                asyncio.run(api._async_login_unlocked())

        # Data endpoints return None gracefully and log at DEBUG only
        for bad_resp in (bad_json, non_dict_json, missing_data, wrong_data_type, server_err):
            http.get.return_value = bad_resp
            with self.assertNoLogs("custom_components.greenely_energy.api", level="WARNING"):
                self.assertIsNone(asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29))))
                self.assertIsNone(
                    asyncio.run(api.async_get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29)))
                )
                self.assertIsNone(
                    asyncio.run(api.async_get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29)))
                )
                self.assertIsNone(asyncio.run(api.async_get_facility_id()))
                self.assertIsNone(asyncio.run(api.async_get_facility_ids()))

        for bad_spot in (bad_json, non_dict_json, server_err):
            http.get.return_value = bad_spot
            self.assertIsNone(asyncio.run(api.async_get_spot_price(date(2026, 11, 29))))

        # Network errors return None on all endpoints
        http.get.side_effect = api_mod.httpx.HTTPError("down")
        self.assertIsNone(asyncio.run(api.async_get_spot_price(date(2026, 11, 29))))
        self.assertIsNone(asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29))))
        self.assertIsNone(
            asyncio.run(api.async_get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29)))
        )
        self.assertIsNone(asyncio.run(api.async_get_facility_ids()))
        http.get.side_effect = None

        # Empty list {"data": []} vs non-empty list
        empty_list = MagicMock(status_code=200)
        empty_list.json.return_value = {"data": []}
        http.get.return_value = empty_list
        self.assertEqual(asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29))), {})
        self.assertEqual(
            asyncio.run(api.async_get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))),
            [],
        )
        self.assertEqual(
            asyncio.run(api.async_get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))),
            [],
        )

        hourly_list = MagicMock(status_code=200)
        hourly_list.json.return_value = {
            "data": [{"localtime": "2026-11-28 00:00", "usage": 1000, "cost": 50000}]
        }
        http.get.return_value = hourly_list
        self.assertIsNone(asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29))))
        self.assertEqual(
            len(
                asyncio.run(
                    api.async_get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29))
                )
            ),
            1,
        )
        self.assertEqual(
            len(
                asyncio.run(
                    api.async_get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29))
                )
            ),
            1,
        )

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

        nan_exp = base64.urlsafe_b64encode(b'{"exp": NaN}').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{nan_exp}.c"))

        inf_exp = base64.urlsafe_b64encode(b'{"exp": Infinity}').decode().rstrip("=")
        self.assertFalse(api_mod._jwt_is_expiring(f"JWT a.{inf_exp}.c"))

    def test_user_agent_header_and_manifest_version_fallback(self) -> None:
        manifest_path = Path(api_mod.__file__).with_name("manifest.json")
        manifest_version = json.loads(manifest_path.read_text(encoding="utf-8"))["version"]
        expected_ua = f"HomeAssistant-GreenelyEnergy/{manifest_version}"

        self.assertEqual(api_mod._load_manifest_version(), manifest_version)
        self.assertEqual(api_mod.BASE_HEADERS["User-Agent"], expected_ua)

        # Both login POST and authenticated GET requests send the custom User-Agent
        http = _make_http_client()
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        http.post.return_value = ok_login
        ok_spot = MagicMock(status_code=200)
        ok_spot.json.return_value = {"data": {}}
        http.get.return_value = ok_spot

        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api.set_facility_id("555")
        asyncio.run(api.async_get_spot_price(date(2026, 12, 27)))

        self.assertEqual(http.post.call_args.kwargs["headers"]["User-Agent"], expected_ua)
        self.assertEqual(http.get.call_args.kwargs["headers"]["User-Agent"], expected_ua)

        # Manifest loading edge cases and fallbacks
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self.assertIsNone(api_mod._load_manifest_version(tmp / "missing.json"))

            bad_json = tmp / "bad.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            self.assertIsNone(api_mod._load_manifest_version(bad_json))

            list_json = tmp / "list.json"
            list_json.write_text('["not-a-dict"]', encoding="utf-8")
            self.assertIsNone(api_mod._load_manifest_version(list_json))

            for raw_content in ('{}', '{"version": 123}', '{"version": "   "}'):
                invalid_ver = tmp / "invalid_ver.json"
                invalid_ver.write_text(raw_content, encoding="utf-8")
                self.assertIsNone(api_mod._load_manifest_version(invalid_ver))

            valid_ver = tmp / "valid_ver.json"
            valid_ver.write_text('{"version": " 2.0.0 "}', encoding="utf-8")
            self.assertEqual(api_mod._load_manifest_version(valid_ver), "2.0.0")

        # User-Agent builder formatting and fallback
        self.assertEqual(
            api_mod._build_user_agent(" 1.2.3 "),
            "HomeAssistant-GreenelyEnergy/1.2.3",
        )
        self.assertEqual(api_mod._build_user_agent(None), "HomeAssistant-GreenelyEnergy")
        self.assertEqual(api_mod._build_user_agent("   "), "HomeAssistant-GreenelyEnergy")

    def test_accept_language_mapping_and_request_headers(self) -> None:
        self.assertEqual(api_mod.BASE_HEADERS["Accept-Language"], "en")

        for raw_lang, expected in (
            (None, "en"),
            ("", "en"),
            ("   ", "en"),
            ("en", "en"),
            ("en-GB", "en"),
            ("en_US", "en"),
            ("sv", "sv"),
            ("sv-SE", "sv"),
            ("SV_se", "sv"),
            ("fi", "fi"),
            ("fi-FI", "fi"),
            ("nb", "en"),
            ("fr", "en"),
            ("de-DE", "en"),
        ):
            self.assertEqual(
                api_mod._resolve_accept_language(raw_lang),
                expected,
                msg=f"Unexpected mapping for {raw_lang!r}",
            )

        # Non-string defensive fallback
        self.assertEqual(api_mod._resolve_accept_language(123), "en")  # type: ignore[arg-type]

        # Login POST and authenticated GET send the mapped Accept-Language
        http = _make_http_client()
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        http.post.return_value = ok_login
        ok_spot = MagicMock(status_code=200)
        ok_spot.json.return_value = {"data": {}}
        http.get.return_value = ok_spot

        api_fi = api_mod.GreenelyApi(
            "user@example.com", "secret", http, language="fi-FI"
        )
        api_fi.set_facility_id("555")
        asyncio.run(api_fi.async_get_spot_price(date(2026, 12, 27)))
        self.assertEqual(http.post.call_args.kwargs["headers"]["Accept-Language"], "fi")
        self.assertEqual(http.get.call_args.kwargs["headers"]["Accept-Language"], "fi")

        # Default (no language passed) sends "en"
        http.post.reset_mock()
        http.get.reset_mock()
        api_default = api_mod.GreenelyApi("user@example.com", "secret", http)
        api_default.set_facility_id("555")
        asyncio.run(api_default.async_get_spot_price(date(2026, 12, 27)))
        self.assertEqual(http.post.call_args.kwargs["headers"]["Accept-Language"], "en")
        self.assertEqual(http.get.call_args.kwargs["headers"]["Accept-Language"], "en")


if __name__ == "__main__":
    unittest.main()

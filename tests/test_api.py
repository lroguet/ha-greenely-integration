"""Tests for the async Greenely API client."""

from __future__ import annotations

import asyncio
import base64
from datetime import date, datetime
import importlib
import json
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from tests.common import STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import STOCKHOLM, install_ha_stubs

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

        async def fake_get(_url, *, params=None, headers, **_kwargs):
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

        # Persistent 401 after successful refresh raises GreenelyAuthError
        http.get.side_effect = None
        http.get.reset_mock()
        http.post.reset_mock()
        http.get.return_value = unauth
        http.post.return_value = ok_login
        with self.assertRaises(api_mod.GreenelyAuthError):
            asyncio.run(
                api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
            )
        http.post.assert_awaited_once()
        self.assertEqual(http.get.await_count, 2)

        # 400 and 403 do NOT trigger auth retry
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

        # Missing JWT triggers proactive async_ensure_auth before GET
        api._jwt = ""
        http.get.side_effect = None
        http.get.return_value = ok_data
        http.post.reset_mock()
        http.post.return_value = ok_login
        resp_fresh = asyncio.run(
            api._async_get("https://api2.greenely.com/v1/facilities/555/spot-price")
        )
        self.assertIs(resp_fresh, ok_data)
        http.post.assert_awaited_once()

    def test_concurrent_401_refresh_race_success_and_failure(self) -> None:
        async def run_success_case() -> None:
            http = _make_http_client()
            api = api_mod.GreenelyApi("user@example.com", "secret", http)
            old_jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
            fresh_jwt = _make_jwt(int(time.time()) + 7200)
            api._jwt = old_jwt

            unauth = MagicMock(status_code=401, text="Unauthorized")
            ok_data = MagicMock(status_code=200)
            ok_login = MagicMock(status_code=200)
            ok_login.json.return_value = {"jwt": fresh_jwt}

            both_got_401 = asyncio.Event()
            initial_401_count = 0
            sent_headers: list[str] = []

            async def fake_get(_url, *, params=None, headers, **_kwargs):
                nonlocal initial_401_count
                auth = headers["Authorization"]
                sent_headers.append(auth)
                if auth == old_jwt:
                    initial_401_count += 1
                    if initial_401_count == 2:
                        both_got_401.set()
                    await both_got_401.wait()
                    return unauth
                return ok_data

            async def fake_post(_url, *, headers, json, **_kwargs):
                await asyncio.sleep(0)
                return ok_login

            http.get.side_effect = fake_get
            http.post.side_effect = fake_post

            res1, res2 = await asyncio.gather(
                api._async_get("https://api2.greenely.com/v1/facilities/1/spot-price"),
                api._async_get("https://api2.greenely.com/v1/facilities/1/consumption"),
            )
            self.assertIs(res1, ok_data)
            self.assertIs(res2, ok_data)
            self.assertEqual(http.post.await_count, 1)
            self.assertEqual(sent_headers.count(old_jwt), 2)
            self.assertEqual(sent_headers.count(f"JWT {fresh_jwt}"), 2)

        async def run_failure_then_recovery_case() -> None:
            http = _make_http_client()
            api = api_mod.GreenelyApi("user@example.com", "secret", http)
            old_jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
            recovered_jwt = _make_jwt(int(time.time()) + 7200)
            api._jwt = old_jwt

            unauth = MagicMock(status_code=401, text="Unauthorized")
            ok_data = MagicMock(status_code=200)
            login_fail = MagicMock(status_code=401, text="rejected")
            login_ok = MagicMock(status_code=200)
            login_ok.json.return_value = {"jwt": recovered_jwt}

            both_got_401 = asyncio.Event()
            initial_401_count = 0
            sent_headers: list[str] = []
            login_attempt = 0

            async def fake_get(_url, *, params=None, headers, **_kwargs):
                nonlocal initial_401_count
                auth = headers["Authorization"]
                sent_headers.append(auth)
                if auth == old_jwt:
                    initial_401_count += 1
                    if initial_401_count == 2:
                        both_got_401.set()
                    await both_got_401.wait()
                    return unauth
                return ok_data

            async def fake_post(_url, *, headers, json, **_kwargs):
                nonlocal login_attempt
                login_attempt += 1
                await asyncio.sleep(0)
                return login_fail if login_attempt == 1 else login_ok

            http.get.side_effect = fake_get
            http.post.side_effect = fake_post

            results = await asyncio.gather(
                api._async_get("https://api2.greenely.com/v1/facilities/1/spot-price"),
                api._async_get("https://api2.greenely.com/v1/facilities/1/consumption"),
                return_exceptions=True,
            )
            self.assertEqual(http.post.await_count, 2)
            self.assertNotIn("", sent_headers)
            self.assertEqual(sent_headers.count(old_jwt), 2)
            self.assertEqual(sent_headers.count(f"JWT {recovered_jwt}"), 1)
            self.assertTrue(
                any(isinstance(r, api_mod.GreenelyAuthError) for r in results)
            )
            self.assertTrue(any(r is ok_data for r in results))

        asyncio.run(run_success_case())
        asyncio.run(run_failure_then_recovery_case())

    def test_get_retries_transient_errors_and_respects_retry_after(self) -> None:
        # _parse_retry_after edge cases
        self.assertIsNone(api_mod._parse_retry_after(None))
        self.assertIsNone(api_mod._parse_retry_after(""))
        self.assertIsNone(api_mod._parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT"))
        self.assertIsNone(api_mod._parse_retry_after("-1"))
        self.assertIsNone(api_mod._parse_retry_after("nan"))
        self.assertIsNone(api_mod._parse_retry_after("inf"))
        self.assertEqual(api_mod._parse_retry_after("0"), 0.0)
        self.assertEqual(api_mod._parse_retry_after(" 1.5 "), 1.5)
        self.assertEqual(
            api_mod._parse_retry_after("60"), api_mod.RETRY_MAX_DELAY_SECONDS
        )

        http = _make_http_client()
        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        ok_resp = MagicMock(status_code=200)
        url = "https://api2.greenely.com/v1/facilities/555/spot-price"

        # Transport error retries twice then succeeds with exponential backoff
        with patch.object(api_mod.asyncio, "sleep", new_callable=AsyncMock) as mock_sleep:
            http.get.side_effect = [
                api_mod.httpx.HTTPError("reset"),
                api_mod.httpx.HTTPError("timeout"),
                ok_resp,
            ]
            resp = asyncio.run(api._async_get(url))
            self.assertIs(resp, ok_resp)
            self.assertEqual(http.get.await_count, 3)
            self.assertEqual(
                [call.args[0] for call in mock_sleep.await_args_list],
                [0.5, 1.0],
            )

        # Transport error exhaustion raises GreenelyConnectionError (DEBUG logs only)
        with (
            patch.object(api_mod.asyncio, "sleep", new_callable=AsyncMock) as mock_sleep,
            self.assertNoLogs("custom_components.greenely_energy.api", level="WARNING"),
            self.assertRaises(api_mod.GreenelyConnectionError),
        ):
            http.get.reset_mock()
            http.get.side_effect = api_mod.httpx.HTTPError("down")
            asyncio.run(api._async_get(url))
        self.assertEqual(http.get.await_count, api_mod.MAX_GET_RETRIES + 1)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.await_args_list],
            [0.5, 1.0],
        )

        # 429 with numeric Retry-After honors header and clamps to RETRY_MAX_DELAY_SECONDS
        with patch.object(api_mod.asyncio, "sleep", new_callable=AsyncMock) as mock_sleep:
            http.get.reset_mock()
            http.get.side_effect = [
                MagicMock(status_code=429, headers={"Retry-After": "1.25"}, text="slow"),
                MagicMock(status_code=429, headers={"Retry-After": "999"}, text="slow"),
                ok_resp,
            ]
            resp = asyncio.run(api._async_get(url))
            self.assertIs(resp, ok_resp)
            self.assertEqual(
                [call.args[0] for call in mock_sleep.await_args_list],
                [1.25, api_mod.RETRY_MAX_DELAY_SECONDS],
            )

        # Retryable 5xx / 429 with invalid/missing Retry-After falls back to exponential backoff
        with patch.object(api_mod.asyncio, "sleep", new_callable=AsyncMock) as mock_sleep:
            http.get.reset_mock()
            http.get.side_effect = [
                MagicMock(
                    status_code=429,
                    headers={"Retry-After": "not-numeric"},
                    text="slow",
                ),
                MagicMock(status_code=503, headers={}, text="unavailable"),
                ok_resp,
            ]
            resp = asyncio.run(api._async_get(url))
            self.assertIs(resp, ok_resp)
            self.assertEqual(
                [call.args[0] for call in mock_sleep.await_args_list],
                [0.5, 1.0],
            )

        # Retryable status exhaustion raises GreenelyConnectionError (all 429/5xx)
        for status_code in (429, 500, 502, 503, 504):
            with (
                patch.object(
                    api_mod.asyncio, "sleep", new_callable=AsyncMock
                ) as mock_sleep,
                self.assertNoLogs(
                    "custom_components.greenely_energy.api", level="WARNING"
                ),
                self.assertRaises(api_mod.GreenelyConnectionError),
            ):
                http.get.reset_mock()
                http.get.side_effect = None
                http.get.return_value = MagicMock(
                    status_code=status_code, headers={}, text="server error"
                )
                asyncio.run(api._async_get(url))
            self.assertEqual(http.get.await_count, api_mod.MAX_GET_RETRIES + 1)
            self.assertEqual(
                [call.args[0] for call in mock_sleep.await_args_list],
                [0.5, 1.0],
            )

    def test_endpoints_params_encoding_fallbacks_and_facilities(self) -> None:
        http = _make_http_client()
        api = api_mod.GreenelyApi("user@example.com", "secret", http)
        api._jwt = f"JWT {_make_jwt(int(time.time()) + 3600)}"
        api.set_facility_id(" fac/1 ")

        ok_dict = MagicMock(status_code=200)
        ok_dict.json.return_value = {"data": {}}
        http.get.return_value = ok_dict

        # Default reference_date uses dt_util.now().date() (HA timezone, not host date.today())
        fixed_now = datetime(2026, 11, 29, 23, 30, tzinfo=STOCKHOLM)
        with patch.object(api_mod.dt_util, "now", return_value=fixed_now):
            asyncio.run(api.async_get_spot_price())
            asyncio.run(api.async_get_monthly_cost())
        self.assertEqual(
            http.get.call_args_list[0].kwargs["params"],
            {"from": "2026-11-28", "to": "2026-12-01", "resolution": "hourly"},
        )
        self.assertEqual(
            http.get.call_args_list[1].kwargs["params"],
            {
                "from": "2026-11-01",
                "to": "2026-12-01",
                "resolution": "daily",
                "unit": "currency",
                "operation": "sum",
            },
        )
        http.get.reset_mock()

        # Explicit reference_date for spot price & monthly cost URLs and query params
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

        # Monthly cost falls back without operation=sum on 400 and 422
        for fallback_status in (400, 422):
            http.get.reset_mock()
            bad = MagicMock(status_code=fallback_status, text="bad")
            ok_month = MagicMock(status_code=200)
            ok_month.json.return_value = {"data": {"0": {"cost": 500000}}}
            http.get.side_effect = [bad, ok_month]
            res = asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29)))
            self.assertEqual(res, {"0": {"cost": 500000}})
            self.assertEqual(http.get.await_count, 2)
            self.assertEqual(
                http.get.call_args_list[0].kwargs["params"]["operation"], "sum"
            )
            self.assertNotIn("operation", http.get.call_args_list[1].kwargs["params"])

        # Monthly cost does NOT retry fallback on 403 (single GET, returns None)
        http.get.side_effect = None
        http.get.reset_mock()
        http.get.return_value = MagicMock(status_code=403, text="Forbidden")
        self.assertIsNone(asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29))))
        self.assertEqual(http.get.await_count, 1)

        # Hourly usage zero-padded dates
        http.get.reset_mock()
        http.get.return_value = ok_dict
        asyncio.run(api.async_get_hourly_usage(date(2026, 3, 5), date(2026, 3, 9)))
        usage_call = http.get.call_args_list[0]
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

        # Hourly cost does NOT retry fallback URL on 403 (single GET, returns None)
        http.get.side_effect = None
        http.get.reset_mock()
        http.get.return_value = MagicMock(status_code=403, text="Forbidden")
        self.assertIsNone(
            asyncio.run(api.async_get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6)))
        )
        self.assertEqual(http.get.await_count, 1)

        # Hourly & monthly cost raise GreenelyConnectionError on network error, 503, 429
        # without attempting the fallback request without operation=sum
        with patch.object(api_mod.asyncio, "sleep", new_callable=AsyncMock):
            http.get.side_effect = api_mod.httpx.HTTPError("timeout")
            http.get.reset_mock()
            with self.assertRaises(api_mod.GreenelyConnectionError):
                asyncio.run(
                    api.async_get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6))
                )
            self.assertEqual(http.get.await_count, api_mod.MAX_GET_RETRIES + 1)
            self.assertTrue(
                all(
                    call.kwargs["params"].get("operation") == "sum"
                    for call in http.get.call_args_list
                )
            )

            http.get.side_effect = None
            for fail_status in (503, 429):
                http.get.reset_mock()
                http.get.return_value = MagicMock(
                    status_code=fail_status, headers={}, text="err"
                )
                with self.assertRaises(api_mod.GreenelyConnectionError):
                    asyncio.run(
                        api.async_get_hourly_cost(date(2026, 3, 5), date(2026, 3, 6))
                    )
                self.assertEqual(http.get.await_count, api_mod.MAX_GET_RETRIES + 1)

                http.get.reset_mock()
                with self.assertRaises(api_mod.GreenelyConnectionError):
                    asyncio.run(api.async_get_monthly_cost(date(2026, 11, 29)))
                self.assertEqual(http.get.await_count, api_mod.MAX_GET_RETRIES + 1)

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

        # Persistent 401 on /v1/facilities/ retries login once then raises GreenelyAuthError
        unauth_http = _make_http_client()
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        unauth_http.post.return_value = ok_login
        unauth_http.get.return_value = MagicMock(status_code=401, text="Unauthorized")
        unauth_api = api_mod.GreenelyApi("user@example.com", "secret", unauth_http)
        with self.assertRaises(api_mod.GreenelyAuthError):
            asyncio.run(unauth_api.async_get_facility_id())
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
        not_found = MagicMock(status_code=404, text="Not Found")
        server_err = MagicMock(status_code=503, headers={}, text="Service Unavailable")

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

        # Malformed payloads and non-retryable 4xx return None gracefully and log at DEBUG only
        for bad_resp in (bad_json, non_dict_json, missing_data, wrong_data_type, not_found):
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

        for bad_spot in (bad_json, non_dict_json, not_found):
            http.get.return_value = bad_spot
            self.assertIsNone(asyncio.run(api.async_get_spot_price(date(2026, 11, 29))))

        # Transient 503 and network errors raise GreenelyConnectionError on all endpoints
        with patch.object(api_mod.asyncio, "sleep", new_callable=AsyncMock):
            http.get.return_value = server_err
            with self.assertNoLogs("custom_components.greenely_energy.api", level="WARNING"):
                for call in (
                    lambda: api.async_get_spot_price(date(2026, 11, 29)),
                    lambda: api.async_get_monthly_cost(date(2026, 11, 29)),
                    lambda: api.async_get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29)),
                    lambda: api.async_get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29)),
                    lambda: api.async_get_facility_id(),
                    lambda: api.async_get_facility_ids(),
                ):
                    with self.assertRaises(api_mod.GreenelyConnectionError):
                        asyncio.run(call())

            http.get.side_effect = api_mod.httpx.HTTPError("down")
            for call in (
                lambda: api.async_get_spot_price(date(2026, 11, 29)),
                lambda: api.async_get_monthly_cost(date(2026, 11, 29)),
                lambda: api.async_get_hourly_usage(date(2026, 11, 28), date(2026, 11, 29)),
                lambda: api.async_get_hourly_cost(date(2026, 11, 28), date(2026, 11, 29)),
                lambda: api.async_get_facility_ids(),
            ):
                with self.assertRaises(api_mod.GreenelyConnectionError):
                    asyncio.run(call())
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

    def test_user_agent_header_and_version_injection(self) -> None:
        self.assertFalse(hasattr(api_mod, "_load_manifest_version"))
        self.assertEqual(
            api_mod.BASE_HEADERS["User-Agent"], "HomeAssistant-GreenelyEnergy"
        )

        # User-Agent builder formatting and fallback
        self.assertEqual(
            api_mod._build_user_agent(" 1.2.3 "),
            "HomeAssistant-GreenelyEnergy/1.2.3",
        )
        self.assertEqual(api_mod._build_user_agent(None), "HomeAssistant-GreenelyEnergy")
        self.assertEqual(api_mod._build_user_agent("   "), "HomeAssistant-GreenelyEnergy")

        # Version passed to GreenelyApi is sent on both login POST and authenticated GET
        http = _make_http_client()
        ok_login = MagicMock(status_code=200)
        ok_login.json.return_value = {"jwt": _make_jwt(int(time.time()) + 3600)}
        http.post.return_value = ok_login
        ok_spot = MagicMock(status_code=200)
        ok_spot.json.return_value = {"data": {}}
        http.get.return_value = ok_spot

        api_versioned = api_mod.GreenelyApi(
            "user@example.com", "secret", http, version="1.3.5"
        )
        api_versioned.set_facility_id("555")
        asyncio.run(api_versioned.async_get_spot_price(date(2026, 12, 27)))
        self.assertEqual(
            http.post.call_args.kwargs["headers"]["User-Agent"],
            "HomeAssistant-GreenelyEnergy/1.3.5",
        )
        self.assertEqual(
            http.get.call_args.kwargs["headers"]["User-Agent"],
            "HomeAssistant-GreenelyEnergy/1.3.5",
        )

        # version=None and blank version omit the /version suffix
        for raw_version in (None, "", "   "):
            http.post.reset_mock()
            http.get.reset_mock()
            api_plain = api_mod.GreenelyApi(
                "user@example.com", "secret", http, version=raw_version
            )
            api_plain.set_facility_id("555")
            asyncio.run(api_plain.async_get_spot_price(date(2026, 12, 27)))
            self.assertEqual(
                http.post.call_args.kwargs["headers"]["User-Agent"],
                "HomeAssistant-GreenelyEnergy",
            )
            self.assertEqual(
                http.get.call_args.kwargs["headers"]["User-Agent"],
                "HomeAssistant-GreenelyEnergy",
            )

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

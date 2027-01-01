"""Async Greenely cloud API client."""

from __future__ import annotations

import asyncio
import base64
from datetime import date, datetime, timedelta
import json
import logging
import math
import time
from typing import Any
from urllib.parse import quote

from homeassistant.util import dt as dt_util
import httpx

_LOGGER = logging.getLogger(__name__)

URL_LOGIN = "https://api2.greenely.com/v1/login"
URL_FACILITIES_BASE = "https://api2.greenely.com/v1/facilities/"
USER_AGENT_PREFIX = "HomeAssistant-GreenelyEnergy"
DEFAULT_ACCEPT_LANGUAGE = "en"
SUPPORTED_ACCEPT_LANGUAGES: dict[str, str] = {
    "en": "en",
    "fi": "fi",
    "sv": "sv",
}


def _resolve_accept_language(language: str | None) -> str:
    """Map a Home Assistant language code to a Greenely-supported Accept-Language."""
    if not isinstance(language, str):
        return DEFAULT_ACCEPT_LANGUAGE
    cleaned = language.strip().lower().replace("_", "-")
    if not cleaned:
        return DEFAULT_ACCEPT_LANGUAGE
    primary = cleaned.split("-", 1)[0]
    return SUPPORTED_ACCEPT_LANGUAGES.get(primary, DEFAULT_ACCEPT_LANGUAGE)


def _build_user_agent(version: str | None = None) -> str:
    """Build the Greenely API User-Agent string."""
    cleaned = version.strip() if isinstance(version, str) else ""
    if cleaned:
        return f"{USER_AGENT_PREFIX}/{cleaned}"
    return USER_AGENT_PREFIX


BASE_HEADERS: dict[str, str] = {
    "Accept-Language": DEFAULT_ACCEPT_LANGUAGE,
    "User-Agent": _build_user_agent(),
}

DEFAULT_TIMEOUT = 30.0
# Verified against POST /v1/login (FastAPI): 401 for wrong credentials, 422 for
# invalid/missing email or password fields. 400/403 stay retryable connection errors.
AUTH_ERROR_STATUS_CODES = frozenset({401, 422})
# Verified against GET /v1/checkauth, /v1/facilities/, /consumption, and the Android app:
# missing, invalid, or expired JWTs return 401 (not 403).
RETRY_AUTH_STATUS_CODES = frozenset({401})
COST_FALLBACK_STATUS_CODES = frozenset({400, 422})
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_GET_RETRIES = 2
RETRY_BASE_DELAY_SECONDS = 0.5
RETRY_MAX_DELAY_SECONDS = 5.0
JWT_EXPIRY_MARGIN_SECONDS = 60.0


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse a numeric Retry-After header clamped to [0.0, RETRY_MAX_DELAY_SECONDS]."""
    if not isinstance(header_value, str):
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, RETRY_MAX_DELAY_SECONDS)


def _is_valid_facility_id(value: Any) -> bool:
    """Return True if value is a non-empty string or non-bool int facility ID."""
    return (
        isinstance(value, (int, str))
        and not isinstance(value, bool)
        and bool(str(value).strip())
    )


def _jwt_is_expiring(
    jwt_header: str,
    margin_seconds: float = JWT_EXPIRY_MARGIN_SECONDS,
    now_ts: float | None = None,
) -> bool:
    """Return True if jwt_header has an exp claim within margin_seconds of now."""
    stripped = jwt_header.strip() if isinstance(jwt_header, str) else ""
    if not stripped:
        return False
    token = stripped.split()[-1]
    parts = token.split(".")
    if len(parts) != 3:
        return False
    payload_segment = parts[1]
    padded = payload_segment + "=" * (-len(payload_segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, TypeError):
        return False
    if not isinstance(payload, dict):
        return False
    exp = payload.get("exp")
    if (
        isinstance(exp, bool)
        or not isinstance(exp, (int, float))
        or not math.isfinite(exp)
    ):
        return False
    current_ts = time.time() if now_ts is None else now_ts
    return current_ts >= float(exp) - margin_seconds


def _parse_json_object(
    response: httpx.Response, context: str
) -> dict[str, Any] | None:
    """Decode a JSON object from an HTTP response, returning None if malformed."""
    try:
        payload = response.json()
    except ValueError as err:
        _LOGGER.debug("Invalid JSON in Greenely %s response: %s", context, err)
        return None
    if not isinstance(payload, dict):
        _LOGGER.debug(
            "Unexpected non-object JSON in Greenely %s response: %s",
            context,
            type(payload).__name__,
        )
        return None
    return payload


class GreenelyApiError(Exception):
    """Base exception for Greenely API errors."""


class GreenelyAuthError(GreenelyApiError):
    """Raised when Greenely rejects authentication credentials."""


class GreenelyConnectionError(GreenelyApiError):
    """Raised on network errors or unexpected server responses."""


class GreenelyApi:
    """Async client for the Greenely cloud API using an injected httpx.AsyncClient."""

    def __init__(
        self,
        email: str,
        password: str,
        client: httpx.AsyncClient,
        *,
        language: str | None = None,
        version: str | None = None,
    ) -> None:
        self._client = client
        self._jwt = ""
        self._headers = {
            "Accept-Language": _resolve_accept_language(language),
            "User-Agent": _build_user_agent(version),
        }
        self._email = email
        self._password = password
        self._facility_id = "primary"
        self._auth_lock = asyncio.Lock()

    def set_facility_id(self, facility_id: str | int) -> None:
        """Set the target Greenely facility ID."""
        cleaned = str(facility_id).strip()
        self._facility_id = cleaned or "primary"
        _LOGGER.debug("Setting facility id to %s", self._facility_id)

    def _facility_url(self, suffix: str) -> str:
        """Build an encoded facility endpoint URL."""
        encoded_id = quote(self._facility_id, safe="")
        return f"{URL_FACILITIES_BASE}{encoded_id}/{suffix}"

    async def _async_raw_get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        auth_header: str,
    ) -> httpx.Response:
        """Perform an async HTTP GET request with bounded retries on transient errors."""
        headers = {**self._headers, "Authorization": auth_header}
        attempt = 0
        while True:
            backoff = min(
                RETRY_BASE_DELAY_SECONDS * (2**attempt),
                RETRY_MAX_DELAY_SECONDS,
            )
            try:
                response = await self._client.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=DEFAULT_TIMEOUT,
                )
            except httpx.HTTPError as err:
                if attempt < MAX_GET_RETRIES:
                    _LOGGER.debug(
                        "HTTP error fetching %s (attempt %s/%s); retrying in %.2fs: %s",
                        url,
                        attempt + 1,
                        MAX_GET_RETRIES + 1,
                        backoff,
                        err,
                    )
                    await asyncio.sleep(backoff)
                    attempt += 1
                    continue
                _LOGGER.debug("HTTP error fetching %s: %s", url, err)
                raise GreenelyConnectionError(
                    f"HTTP error fetching {url}: {err}"
                ) from err

            if response.status_code in RETRYABLE_STATUS_CODES:
                if attempt < MAX_GET_RETRIES:
                    retry_after = _parse_retry_after(
                        getattr(response, "headers", {}).get("Retry-After")
                    )
                    delay = backoff if retry_after is None else retry_after
                    _LOGGER.debug(
                        "Greenely API returned HTTP %s for %s (attempt %s/%s); retrying in %.2fs",
                        response.status_code,
                        url,
                        attempt + 1,
                        MAX_GET_RETRIES + 1,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    attempt += 1
                    continue
                _LOGGER.debug(
                    "Greenely API returned HTTP %s for %s: %.300s",
                    response.status_code,
                    url,
                    response.text,
                )
                raise GreenelyConnectionError(
                    f"Greenely API returned HTTP {response.status_code} for {url}"
                )

            return response

    async def _async_get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Perform an authenticated GET request, retrying once on 401."""
        async with self._auth_lock:
            current_jwt = self._jwt
        if not current_jwt or _jwt_is_expiring(current_jwt):
            await self.async_ensure_auth()
            async with self._auth_lock:
                current_jwt = self._jwt

        used_jwt = current_jwt
        response = await self._async_raw_get(url, params=params, auth_header=used_jwt)
        if response.status_code in RETRY_AUTH_STATUS_CODES:
            _LOGGER.debug(
                "Greenely API returned HTTP %s for %s; refreshing JWT and retrying",
                response.status_code,
                url,
            )
            async with self._auth_lock:
                if not self._jwt or self._jwt == used_jwt:
                    await self._async_login_unlocked()
                refreshed_jwt = self._jwt
            response = await self._async_raw_get(
                url, params=params, auth_header=refreshed_jwt
            )
            if response.status_code in RETRY_AUTH_STATUS_CODES:
                raise GreenelyAuthError(
                    f"Greenely rejected refreshed JWT for {url} (HTTP {response.status_code})"
                )
        return response

    async def _async_get_json_object(
        self,
        url: str,
        *,
        context: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """GET a URL and decode its top-level JSON object, or return None on failure."""
        response = await self._async_get(url, params=params)
        if response.status_code == httpx.codes.ok:
            return _parse_json_object(response, context)
        _LOGGER.debug(
            "Failed to fetch Greenely %s (HTTP %s): %.300s",
            context,
            response.status_code,
            response.text,
        )
        return None

    async def _async_get_cost_payload(
        self,
        url: str,
        *,
        base_params: dict[str, str],
        context: str,
    ) -> dict[str, Any] | None:
        """Fetch a consumption cost payload, retrying without operation=sum on 400/422."""
        response = await self._async_get(
            url, params={**base_params, "operation": "sum"}
        )
        if response.status_code in COST_FALLBACK_STATUS_CODES:
            response = await self._async_get(url, params=base_params)

        if response.status_code == httpx.codes.ok:
            return _parse_json_object(response, context)

        _LOGGER.debug(
            "Failed to fetch Greenely %s (HTTP %s): %.300s",
            context,
            response.status_code,
            response.text,
        )
        return None

    async def async_get_monthly_cost(
        self, reference_date: date | None = None
    ) -> dict[str, Any] | None:
        """Fetch current month's daily cost summary for the price sensor."""
        today = reference_date or dt_util.now().date()
        next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        payload = await self._async_get_cost_payload(
            self._facility_url("consumption"),
            base_params={
                "from": f"{today.strftime('%Y-%m')}-01",
                "to": f"{next_month.strftime('%Y-%m')}-01",
                "resolution": "daily",
                "unit": "currency",
            },
            context="monthly cost",
        )
        if payload is None or "data" not in payload:
            return None
        data = payload["data"]
        if isinstance(data, dict):
            return data
        if isinstance(data, list) and not data:
            return {}
        return None

    async def async_get_spot_price(
        self, reference_date: date | None = None
    ) -> dict[str, Any] | None:
        """Fetch hourly electricity spot prices for yesterday, today, and tomorrow."""
        today = reference_date or dt_util.now().date()
        yesterday = today - timedelta(days=1)
        end_date = today + timedelta(days=2)
        return await self._async_get_json_object(
            self._facility_url("spot-price"),
            context="spot price",
            params={
                "from": yesterday.strftime("%Y-%m-%d"),
                "to": end_date.strftime("%Y-%m-%d"),
                "resolution": "hourly",
            },
        )

    async def async_get_hourly_usage(
        self, start_date: date | datetime, end_date: date | datetime
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Fetch hourly electricity consumption in Wh."""
        payload = await self._async_get_json_object(
            self._facility_url("consumption"),
            context="hourly usage",
            params={
                "from": start_date.strftime("%Y-%m-%d"),
                "to": end_date.strftime("%Y-%m-%d"),
                "resolution": "hourly",
            },
        )
        if payload is None or "data" not in payload:
            return None
        data = payload["data"]
        return data if isinstance(data, (dict, list)) else None

    async def async_get_hourly_cost(
        self, start_date: date | datetime, end_date: date | datetime
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Fetch hourly electricity consumption cost (in 1/100,000 of local currency)."""
        payload = await self._async_get_cost_payload(
            self._facility_url("consumption"),
            base_params={
                "from": start_date.strftime("%Y-%m-%d"),
                "to": end_date.strftime("%Y-%m-%d"),
                "resolution": "hourly",
                "unit": "currency",
            },
            context="hourly cost",
        )
        if payload is None or "data" not in payload:
            return None
        data = payload["data"]
        return data if isinstance(data, (dict, list)) else None

    async def async_get_facility_ids(self) -> list[dict[str, Any]] | None:
        """Fetch all facilities linked to this account, or None on HTTP failure."""
        payload = await self._async_get_json_object(
            URL_FACILITIES_BASE, context="facility ids"
        )
        if payload is None or "data" not in payload:
            return None
        data = payload["data"]
        return data if isinstance(data, list) else None

    async def async_get_facility_id(self) -> str | None:
        """Fetch the primary (or first) facility ID for this account."""
        facilities = await self.async_get_facility_ids()
        if facilities is None:
            return None
        valid_facilities = [
            f
            for f in facilities
            if isinstance(f, dict) and _is_valid_facility_id(f.get("id"))
        ]
        if not valid_facilities:
            _LOGGER.debug("No facilities returned by Greenely API")
            return None
        facility = next(
            (f for f in valid_facilities if f.get("is_primary") is True), None
        )
        if facility is None:
            _LOGGER.debug(
                "Found no primary facility, using the first one in the list!"
            )
            facility = valid_facilities[0]
        self._facility_id = str(facility["id"]).strip()
        _LOGGER.debug("Fetched facility id %s", self._facility_id)
        return self._facility_id

    async def async_ensure_auth(self) -> None:
        """Ensure a valid JWT is cached, refreshing proactively if missing or expiring."""
        async with self._auth_lock:
            if not self._jwt:
                await self._async_login_unlocked()
                return
            if _jwt_is_expiring(self._jwt):
                _LOGGER.debug("Cached JWT is expiring or expired; logging in again")
                await self._async_login_unlocked()

    async def _async_login_unlocked(self) -> None:
        """Login to the Greenely API (caller must hold self._auth_lock)."""
        login_info = {"email": self._email, "password": self._password}
        try:
            login_result = await self._client.post(
                URL_LOGIN,
                headers=dict(self._headers),
                json=login_info,
                timeout=DEFAULT_TIMEOUT,
            )
        except httpx.HTTPError as err:
            _LOGGER.debug("HTTP error during Greenely login: %s", err)
            raise GreenelyConnectionError(
                f"HTTP error during Greenely login: {err}"
            ) from err

        if login_result.status_code == httpx.codes.ok:
            json_result = _parse_json_object(login_result, "login")
            token = json_result.get("jwt") if json_result is not None else None
            if not isinstance(token, str) or not token.strip():
                raise GreenelyConnectionError(
                    "Greenely login response did not include a valid JWT"
                )
            cleaned_token = token.strip()
            self._jwt = (
                cleaned_token
                if cleaned_token.startswith("JWT ")
                else f"JWT {cleaned_token}"
            )
            _LOGGER.debug("Successfully logged in and updated jwt")
            return

        _LOGGER.debug(
            "Greenely login failed (%s): %.300s",
            login_result.status_code,
            login_result.text,
        )
        if login_result.status_code in AUTH_ERROR_STATUS_CODES:
            self._jwt = ""
            raise GreenelyAuthError(
                f"Greenely rejected credentials (HTTP {login_result.status_code})"
            )
        raise GreenelyConnectionError(
            f"Greenely login failed with HTTP {login_result.status_code}"
        )

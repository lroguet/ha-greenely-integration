"""Greenely API client."""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
import json
import logging
import math
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0
AUTH_ERROR_STATUS_CODES = frozenset({400, 401, 403})
RETRY_AUTH_STATUS_CODES = frozenset({401, 403})
COST_FALLBACK_STATUS_CODES = frozenset({400, 422})
JWT_EXPIRY_MARGIN_SECONDS = 60.0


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
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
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
    """Client for the Greenely cloud API."""

    def __init__(self, email: str, password: str) -> None:
        self._jwt = ""
        self._url_check_auth = "https://api2.greenely.com/v1/checkauth"
        self._url_login = "https://api2.greenely.com/v1/login"
        self._url_facilities_base = "https://api2.greenely.com/v1/facilities/"
        self._headers = {
            "Accept-Language": "sv-SE",
            "User-Agent": "Android 2 111",
            "Content-Type": "application/json; charset=utf-8",
        }
        self._email = email
        self._password = password
        self._facility_id = "primary"
        self._auth_lock = threading.Lock()

    def set_facility_id(self, facility_id: str | int) -> None:
        cleaned = str(facility_id).strip()
        _LOGGER.debug("Setting facility id to %s", cleaned or "primary")
        self._facility_id = cleaned or "primary"

    def _encoded_facility_id(self) -> str:
        """Return URL-path-safe encoded facility ID."""
        return quote(self._facility_id, safe="")

    def _raw_get(
        self, url: str, auth_header: str | None = None
    ) -> httpx.Response | None:
        """Perform a single HTTP GET request with error handling."""
        token = self._jwt if auth_header is None else auth_header
        headers = {**self._headers, "Authorization": token}
        try:
            return httpx.get(url, headers=headers, timeout=DEFAULT_TIMEOUT)
        except httpx.HTTPError as err:
            _LOGGER.debug("HTTP error fetching %s: %s", url, err)
            return None

    def _get(self, url: str) -> httpx.Response | None:
        """Perform an authenticated GET request, retrying once on 401/403."""
        with self._auth_lock:
            current_jwt = self._jwt
        if not current_jwt or _jwt_is_expiring(current_jwt):
            self.ensure_auth()
            with self._auth_lock:
                current_jwt = self._jwt

        used_jwt = current_jwt
        response = self._raw_get(url, auth_header=used_jwt)
        if response is not None and response.status_code in RETRY_AUTH_STATUS_CODES:
            _LOGGER.debug(
                "Greenely API returned HTTP %s for %s; refreshing JWT and retrying",
                response.status_code,
                url,
            )
            with self._auth_lock:
                if self._jwt == used_jwt:
                    self._login_unlocked()
                refreshed_jwt = self._jwt
            response = self._raw_get(url, auth_header=refreshed_jwt)
        return response

    def get_monthly_cost(
        self, reference_date: date | None = None
    ) -> dict[str, Any] | None:
        """Fetch current month's daily cost summary for the price sensor."""
        today = reference_date or date.today()
        next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        url = (
            f"{self._url_facilities_base}{self._encoded_facility_id()}/consumption"
            f"?from={today.strftime('%Y-%m')}-01"
            f"&to={next_month.strftime('%Y-%m')}-01"
            "&resolution=daily&unit=currency&operation=sum"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            payload = _parse_json_object(response, "monthly cost")
            if payload is None or "data" not in payload:
                return None
            data = payload["data"]
            if isinstance(data, dict):
                return data
            if isinstance(data, list) and not data:
                return {}
            return None
        if response is not None:
            _LOGGER.debug("Failed to get monthly cost data, %s", response.text)
        return None

    def get_spot_price(
        self, reference_date: date | None = None
    ) -> dict[str, Any] | None:
        """Fetch hourly electricity spot prices for yesterday, today, and tomorrow."""
        today = reference_date or date.today()
        yesterday = today - timedelta(days=1)
        end_date = today + timedelta(days=2)
        url = (
            f"{self._url_facilities_base}{self._encoded_facility_id()}/spot-price"
            f"?from={yesterday.strftime('%Y-%m-%d')}"
            f"&to={end_date.strftime('%Y-%m-%d')}"
            "&resolution=hourly"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return _parse_json_object(response, "spot price")
        if response is not None:
            _LOGGER.debug("Failed to get spot price data, %s", response.text)
        return None

    def get_hourly_usage(
        self, start_date: date | datetime, end_date: date | datetime
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Fetch hourly electricity consumption in Wh."""
        url = (
            f"{self._url_facilities_base}{self._encoded_facility_id()}/consumption"
            f"?from={start_date.strftime('%Y-%m-%d')}"
            f"&to={end_date.strftime('%Y-%m-%d')}"
            "&resolution=hourly"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            payload = _parse_json_object(response, "hourly usage")
            if payload is None or "data" not in payload:
                return None
            data = payload["data"]
            return data if isinstance(data, (dict, list)) else None
        if response is not None:
            _LOGGER.debug("Failed to fetch hourly usage data, %s", response.text)
        return None

    def get_hourly_cost(
        self, start_date: date | datetime, end_date: date | datetime
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Fetch hourly electricity consumption cost (in 1/100,000 of local currency)."""
        base_url = (
            f"{self._url_facilities_base}{self._encoded_facility_id()}/consumption"
            f"?from={start_date.strftime('%Y-%m-%d')}"
            f"&to={end_date.strftime('%Y-%m-%d')}"
            "&resolution=hourly&unit=currency"
        )
        response = self._get(f"{base_url}&operation=sum")
        if response is not None and response.status_code in COST_FALLBACK_STATUS_CODES:
            response = self._get(base_url)

        if response is not None and response.status_code == httpx.codes.ok:
            payload = _parse_json_object(response, "hourly cost")
            if payload is not None and "data" in payload:
                data = payload["data"]
                if isinstance(data, (dict, list)):
                    return data
            return None

        if response is not None:
            _LOGGER.debug("Failed to fetch hourly cost data, %s", response.text)
        return None

    def get_facility_id(self) -> str | None:
        """Fetch the primary (or first) facility ID for this account."""
        result = self._get(self._url_facilities_base)
        if result is not None and result.status_code == httpx.codes.ok:
            payload = _parse_json_object(result, "facility id")
            if payload is None or "data" not in payload:
                return None
            data = payload["data"]
            if not isinstance(data, list):
                _LOGGER.debug("Unexpected facilities payload in Greenely response")
                return None
            valid_facilities = [
                f
                for f in data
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
        if result is not None:
            _LOGGER.debug("Failed to fetch facility id %s", result.reason_phrase)
        return None

    def get_facility_ids(self) -> list[dict[str, Any]] | None:
        """Fetch all facilities linked to this account, or None on HTTP failure."""
        result = self._get(self._url_facilities_base)
        if result is not None and result.status_code == httpx.codes.ok:
            payload = _parse_json_object(result, "facility ids")
            if payload is None or "data" not in payload:
                return None
            data = payload["data"]
            return data if isinstance(data, list) else None
        if result is not None:
            _LOGGER.debug("Failed to fetch facility ids %s", result)
        return None

    def ensure_auth(self, force_check: bool = False) -> None:
        """Ensure a valid JWT is cached, refreshing proactively if missing or expiring."""
        with self._auth_lock:
            if not self._jwt:
                self._login_unlocked()
                return
            if _jwt_is_expiring(self._jwt):
                _LOGGER.debug("Cached JWT is expiring or expired; logging in again")
                self._login_unlocked()
                return
            if not force_check:
                return

            result = self._raw_get(self._url_check_auth, auth_header=self._jwt)
            if result is None:
                raise GreenelyConnectionError(
                    "Failed to reach Greenely auth endpoint"
                )
            if result.status_code == httpx.codes.ok:
                _LOGGER.debug("jwt is valid!")
                return
            if result.status_code in RETRY_AUTH_STATUS_CODES:
                _LOGGER.debug(
                    "jwt expired or invalid (%s), logging in again", result.status_code
                )
                self._login_unlocked()
                return
            raise GreenelyConnectionError(
                f"Greenely auth check failed with HTTP {result.status_code}"
            )

    def _login_unlocked(self) -> None:
        """Login to the Greenely API (caller must hold self._auth_lock)."""
        login_info = {"email": self._email, "password": self._password}
        login_headers = {
            key: value
            for key, value in self._headers.items()
            if key != "Authorization"
        }
        try:
            login_result = httpx.post(
                self._url_login,
                headers=login_headers,
                content=json.dumps(login_info),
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
            "Greenely login failed (%s): %s", login_result.status_code, login_result.text
        )
        if login_result.status_code in AUTH_ERROR_STATUS_CODES:
            self._jwt = ""
            raise GreenelyAuthError(
                f"Greenely rejected credentials (HTTP {login_result.status_code})"
            )
        raise GreenelyConnectionError(
            f"Greenely login failed with HTTP {login_result.status_code}"
        )

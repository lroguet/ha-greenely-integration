"""Greenely API client."""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
import json
import logging
import threading
import time
from typing import Any

import httpx

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0
AUTH_ERROR_STATUS_CODES = frozenset({400, 401, 403})
RETRY_AUTH_STATUS_CODES = frozenset({401, 403})
JWT_EXPIRY_MARGIN_SECONDS = 60.0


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
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return False
    current_ts = time.time() if now_ts is None else now_ts
    return current_ts >= float(exp) - margin_seconds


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
            "Authorization": self._jwt,
        }
        self._email = email
        self._password = password
        self._facility_id = "primary"
        self._auth_lock = threading.RLock()

    def set_facility_id(self, facility_id: str | int) -> None:
        _LOGGER.debug("Setting facility id to %s", facility_id)
        self._facility_id = str(facility_id)

    def _raw_get(self, url: str) -> httpx.Response | None:
        """Perform a single HTTP GET request with error handling."""
        try:
            return httpx.get(
                url, headers=dict(self._headers), timeout=DEFAULT_TIMEOUT
            )
        except httpx.HTTPError as err:
            _LOGGER.error("HTTP error fetching %s: %s", url, err)
            return None

    def _get(self, url: str) -> httpx.Response | None:
        """Perform an authenticated GET request, retrying once on 401/403."""
        if not self._jwt or _jwt_is_expiring(self._jwt):
            self.ensure_auth()

        used_jwt = self._jwt
        response = self._raw_get(url)
        if response is not None and response.status_code in RETRY_AUTH_STATUS_CODES:
            _LOGGER.debug(
                "Greenely API returned HTTP %s for %s; refreshing JWT and retrying",
                response.status_code,
                url,
            )
            with self._auth_lock:
                if self._jwt == used_jwt:
                    self._login_unlocked()
            response = self._raw_get(url)
        return response

    def get_monthly_cost(
        self, reference_date: date | None = None
    ) -> dict[str, Any] | None:
        """Fetch current month's daily cost summary for the price sensor."""
        today = reference_date or date.today()
        next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        url = (
            f"{self._url_facilities_base}{self._facility_id}/consumption"
            f"?from={today.strftime('%Y-%m')}-01"
            f"&to={next_month.strftime('%Y-%m')}-01"
            "&resolution=daily&unit=currency&operation=sum"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return response.json().get("data", {})
        if response is not None:
            _LOGGER.error("Failed to get monthly cost data, %s", response.text)
        return None

    def get_spot_price(
        self, reference_date: date | None = None
    ) -> dict[str, Any] | None:
        """Fetch hourly electricity spot prices for yesterday, today, and tomorrow."""
        today = reference_date or date.today()
        yesterday = today - timedelta(days=1)
        end_date = today + timedelta(days=2)
        url = (
            f"{self._url_facilities_base}{self._facility_id}/spot-price"
            f"?from={yesterday.strftime('%Y-%m-%d')}"
            f"&to={end_date.strftime('%Y-%m-%d')}"
            "&resolution=hourly"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return response.json()
        if response is not None:
            _LOGGER.error("Failed to get spot price data, %s", response.text)
        return None

    def get_hourly_usage(
        self, start_date: date | datetime, end_date: date | datetime
    ) -> dict[str, Any] | None:
        """Fetch hourly electricity consumption in Wh."""
        url = (
            f"{self._url_facilities_base}{self._facility_id}/consumption"
            f"?from={start_date.strftime('%Y-%m-%d')}"
            f"&to={end_date.strftime('%Y-%m-%d')}"
            "&resolution=hourly"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return response.json().get("data", {})
        if response is not None:
            _LOGGER.error("Failed to fetch hourly usage data, %s", response.text)
        return None

    def get_hourly_cost(
        self, start_date: date | datetime, end_date: date | datetime
    ) -> dict[str, Any] | None:
        """Fetch hourly electricity consumption cost (in 1/100,000 of local currency)."""
        base_url = (
            f"{self._url_facilities_base}{self._facility_id}/consumption"
            f"?from={start_date.strftime('%Y-%m-%d')}"
            f"&to={end_date.strftime('%Y-%m-%d')}"
            "&resolution=hourly&unit=currency"
        )
        last_response = None
        for url in (f"{base_url}&operation=sum", base_url):
            response = self._get(url)
            if response is not None and response.status_code == httpx.codes.ok:
                return response.json().get("data", {})
            last_response = response

        if last_response is not None:
            _LOGGER.error("Failed to fetch hourly cost data, %s", last_response.text)
        return None

    def get_facility_id(self) -> str | None:
        """Fetch the primary (or first) facility ID for this account."""
        result = self._get(self._url_facilities_base)
        if result is not None and result.status_code == httpx.codes.ok:
            data = result.json().get("data", [])
            if not data:
                _LOGGER.error("No facilities returned by Greenely API")
                return None
            facility = next((f for f in data if f.get("is_primary") is True), None)
            if facility is None:
                _LOGGER.debug(
                    "Found no primary facility, using the first one in the list!"
                )
                facility = data[0]
            self._facility_id = str(facility["id"])
            _LOGGER.debug("Fetched facility id %s", self._facility_id)
            return self._facility_id
        if result is not None:
            _LOGGER.error("Failed to fetch facility id %s", result.reason_phrase)
        return None

    def get_facility_ids(self) -> list[dict[str, Any]] | None:
        """Fetch all facilities linked to this account, or None on HTTP failure."""
        result = self._get(self._url_facilities_base)
        if result is not None and result.status_code == httpx.codes.ok:
            return result.json().get("data", [])
        if result is not None:
            _LOGGER.error("Failed to fetch facility ids %s", result)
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

            result = self._raw_get(self._url_check_auth)
            if result is None:
                raise GreenelyConnectionError(
                    "Failed to reach Greenely auth endpoint"
                )
            if result.status_code == httpx.codes.ok:
                _LOGGER.debug("jwt is valid!")
                return
            if result.status_code >= 500 or result.status_code == 429:
                raise GreenelyConnectionError(
                    f"Greenely auth check failed with HTTP {result.status_code}"
                )
            _LOGGER.debug(
                "jwt expired or invalid (%s), logging in again", result.status_code
            )
            self._login_unlocked()

    def check_auth(self) -> bool:
        """Check whether the JWT is valid, logging in if needed."""
        try:
            self.ensure_auth()
        except GreenelyApiError:
            return False
        return True

    def login(self) -> bool:
        """Login to the Greenely API."""
        with self._auth_lock:
            try:
                self._login_unlocked()
            except GreenelyApiError:
                return False
            return True

    def _login_unlocked(self) -> None:
        """Login to the Greenely API (caller must hold self._auth_lock)."""
        login_info = {"email": self._email, "password": self._password}
        try:
            login_result = httpx.post(
                self._url_login,
                headers=dict(self._headers),
                content=json.dumps(login_info),
                timeout=DEFAULT_TIMEOUT,
            )
        except httpx.HTTPError as err:
            _LOGGER.error("HTTP error during Greenely login: %s", err)
            raise GreenelyConnectionError(
                f"HTTP error during Greenely login: {err}"
            ) from err

        if login_result.status_code == httpx.codes.ok:
            json_result = login_result.json()
            self._jwt = "JWT " + json_result["jwt"]
            self._headers["Authorization"] = self._jwt
            _LOGGER.debug("Successfully logged in and updated jwt")
            if self._facility_id == "primary":
                self.get_facility_id()
            else:
                _LOGGER.debug("Facility id is %s", self._facility_id)
            return

        _LOGGER.error("Greenely login failed (%s): %s", login_result.status_code, login_result.text)
        if login_result.status_code in AUTH_ERROR_STATUS_CODES:
            self._jwt = ""
            self._headers["Authorization"] = ""
            raise GreenelyAuthError(
                f"Greenely rejected credentials (HTTP {login_result.status_code})"
            )
        raise GreenelyConnectionError(
            f"Greenely login failed with HTTP {login_result.status_code}"
        )

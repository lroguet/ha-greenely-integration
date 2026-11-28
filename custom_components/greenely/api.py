"""Greenely API"""

from datetime import date, datetime, timedelta
import json
import logging
import threading

import httpx

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0


class GreenelyApi:
    def __init__(self, email, password):
        self._jwt = ""
        self._url_check_auth = "https://api2.greenely.com/v1/checkauth"
        self._url_login = "https://api2.greenely.com/v1/login"
        self._url_data = "https://api2.greenely.com/v3/data/"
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
        self._auth_lock = threading.Lock()

    def set_facility_id(self, facility_id) -> None:
        _LOGGER.debug("Setting facility id to %s", facility_id)
        self._facility_id = str(facility_id)

    def _get(self, url: str) -> httpx.Response | None:
        """Perform an authenticated GET request with error handling."""
        try:
            return httpx.get(
                url, headers=dict(self._headers), timeout=DEFAULT_TIMEOUT
            )
        except httpx.HTTPError as err:
            _LOGGER.error("HTTP error fetching %s: %s", url, err)
            return None

    def get_price_data(self):
        today = datetime.today()
        next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        start = f"?from={today.strftime('%Y-%m')}-01"
        end = f"&to={next_month.strftime('%Y-%m')}-01"
        url = (
            self._url_facilities_base
            + self._facility_id
            + "/consumption"
            + start
            + end
            + "&resolution=daily&unit=currency&operation=sum"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return response.json().get("data", {})
        if response is not None:
            _LOGGER.error("Failed to get price data, %s", response.text)
        return {}

    def get_spot_price(self):
        today = datetime.today()
        yesterday = today - timedelta(days=1)
        tomorrow = today + timedelta(days=2)
        start = f"?from={yesterday.strftime('%Y-%m-%d')}"
        end = f"&to={tomorrow.strftime('%Y-%m-%d')}"
        url = (
            self._url_facilities_base
            + self._facility_id
            + "/spot-price"
            + start
            + end
            + "&resolution=hourly"
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return response.json()
        if response is not None:
            _LOGGER.error("Failed to get spot price data, %s", response.text)
        return {}

    def get_usage(
        self, startDate: date | datetime, endDate: date | datetime, showHourly: bool
    ):
        start = f"?from={startDate.strftime('%Y-%m-%d')}"
        end = f"&to={endDate.strftime('%Y-%m-%d')}"
        resolution = "hourly" if showHourly else "daily"
        url = (
            self._url_facilities_base
            + self._facility_id
            + "/consumption"
            + start
            + end
            + "&resolution="
            + resolution
        )
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            return response.json().get("data", {})
        if response is not None:
            _LOGGER.error("Failed to fetch usage data, %s", response.text)
        return None

    def get_cost(
        self, startDate: date | datetime, endDate: date | datetime, showHourly: bool
    ):
        """Fetch consumption cost data (in 1/100,000 of local currency)."""
        start = f"?from={startDate.strftime('%Y-%m-%d')}"
        end = f"&to={endDate.strftime('%Y-%m-%d')}"
        resolution = "hourly" if showHourly else "daily"
        base_url = (
            self._url_facilities_base
            + self._facility_id
            + "/consumption"
            + start
            + end
            + "&resolution="
            + resolution
            + "&unit=currency"
        )
        urls = [base_url + "&operation=sum"]
        if showHourly:
            urls.append(base_url)

        last_response = None
        for url in urls:
            response = self._get(url)
            if response is not None and response.status_code == httpx.codes.ok:
                return response.json().get("data", {})
            last_response = response

        if last_response is not None:
            _LOGGER.error("Failed to fetch cost data, %s", last_response.text)
        return None

    def get_facility_id(self):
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

    def get_facility_ids(self):
        result = self._get(self._url_facilities_base)
        if result is not None and result.status_code == httpx.codes.ok:
            return result.json().get("data", [])
        if result is not None:
            _LOGGER.error("Failed to fetch facility ids %s", result)
        return []

    def get_produced_electricity(
        self, startDate: date | datetime, endDate: date | datetime, showHourly: bool
    ):
        start = f"?from={startDate.strftime('%Y-%m-%d')}"
        end = f"&to={endDate.strftime('%Y-%m-%d')}"
        resolution = "hourly" if showHourly else "daily"
        url = (
            self._url_facilities_base
            + self._facility_id
            + "/produced-electricity"
            + start
            + end
            + "&resolution="
            + resolution
        )
        _LOGGER.debug("Fetching produced electricity from url, %s", url)
        response = self._get(url)
        if response is not None and response.status_code == httpx.codes.ok:
            data = response.json().get("data", {})
            _LOGGER.debug("Fetched data for produced electricity endpoint, %s", data)
            return data
        if response is not None:
            _LOGGER.error(
                "Failed to fetch produced electricity data, %s", response.text
            )
        return None

    def check_auth(self) -> bool:
        """Check to see if our jwt is valid."""
        with self._auth_lock:
            result = self._get(self._url_check_auth)
            if result is not None and result.status_code == httpx.codes.ok:
                _LOGGER.debug("jwt is valid!")
                return True
            if not self._login_unlocked():
                if result is not None:
                    _LOGGER.debug(result.text)
                return False
            return True

    def login(self) -> bool:
        """Login to the Greenely API."""
        with self._auth_lock:
            return self._login_unlocked()

    def _login_unlocked(self) -> bool:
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
            return False

        if login_result.status_code == httpx.codes.ok:
            json_result = login_result.json()
            self._jwt = "JWT " + json_result["jwt"]
            self._headers["Authorization"] = self._jwt
            _LOGGER.debug("Successfully logged in and updated jwt")
            if self._facility_id == "primary":
                self.get_facility_id()
            else:
                _LOGGER.debug("Facility id is %s", self._facility_id)
            return True

        _LOGGER.error(login_result.text)
        return False

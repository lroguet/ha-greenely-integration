"""Coordinator and parsing helpers for Greenely spot prices and monthly cost."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import GreenelyApi, GreenelyAuthError, GreenelyConnectionError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PRICES_UPDATE_INTERVAL = timedelta(hours=1)
DAY_AHEAD_START_HOUR = 13
DAY_AHEAD_RETRY_INTERVAL = timedelta(minutes=15)
MONTHLY_COST_REFRESH_INTERVAL = timedelta(hours=1)
MONTHLY_COST_REFRESH_TOLERANCE = timedelta(seconds=30)
MIN_DYNAMIC_UPDATE_INTERVAL = timedelta(seconds=30)
MIN_COMPLETE_DAY_HOURS = 23

PRICE_LEVEL_VERY_CHEAP = "very_cheap"
PRICE_LEVEL_CHEAP = "cheap"
PRICE_LEVEL_NORMAL = "normal"
PRICE_LEVEL_EXPENSIVE = "expensive"
PRICE_LEVEL_VERY_EXPENSIVE = "very_expensive"

PRICE_LEVEL_OPTIONS: tuple[str, ...] = (
    PRICE_LEVEL_VERY_CHEAP,
    PRICE_LEVEL_CHEAP,
    PRICE_LEVEL_NORMAL,
    PRICE_LEVEL_EXPENSIVE,
    PRICE_LEVEL_VERY_EXPENSIVE,
)

PRICE_LEVEL_VERY_CHEAP_MAX_RATIO = 0.60
PRICE_LEVEL_CHEAP_MAX_RATIO = 0.90
PRICE_LEVEL_EXPENSIVE_MIN_RATIO = 1.15
PRICE_LEVEL_VERY_EXPENSIVE_MIN_RATIO = 1.40


@dataclass
class GreenelyPricesData:
    """Current spot price, daily price schedules, and monthly cost."""

    current_price: float | None = None
    current_day: list[dict[str, Any]] = field(default_factory=list)
    next_day: list[dict[str, Any]] = field(default_factory=list)
    previous_day: list[dict[str, Any]] = field(default_factory=list)
    current_month: int | None = None
    price_level: str | None = None
    reference_average: float | None = None
    price_ratio: float | None = None


def format_price(price: float) -> float:
    """Convert Greenely's spot price unit to currency/kWh rounded to 4 decimals."""
    return round(((price / 1000) / 100), 4)


def calculate_average_price(entries: list[dict[str, Any]]) -> float | None:
    """Return the rounded 4-decimal arithmetic mean price for a list of hourly points."""
    if not entries:
        return None
    return round(sum(entry["price"] for entry in entries) / len(entries), 4)


def classify_price_level(
    price: float | None,
    reference_average: float | None,
) -> str | None:
    """Classify a spot price relative to a reference daily average."""
    if price is None or reference_average is None:
        return None
    if price <= 0:
        return PRICE_LEVEL_VERY_CHEAP
    if reference_average <= 0:
        return PRICE_LEVEL_VERY_EXPENSIVE

    ratio = price / reference_average
    if ratio <= PRICE_LEVEL_VERY_CHEAP_MAX_RATIO:
        return PRICE_LEVEL_VERY_CHEAP
    if ratio <= PRICE_LEVEL_CHEAP_MAX_RATIO:
        return PRICE_LEVEL_CHEAP
    if ratio < PRICE_LEVEL_EXPENSIVE_MIN_RATIO:
        return PRICE_LEVEL_NORMAL
    if ratio < PRICE_LEVEL_VERY_EXPENSIVE_MIN_RATIO:
        return PRICE_LEVEL_EXPENSIVE
    return PRICE_LEVEL_VERY_EXPENSIVE


def _annotate_day_levels(entries: list[dict[str, Any]]) -> float | None:
    """Attach relative price level labels to each hourly entry in a day schedule."""
    day_avg = calculate_average_price(entries)
    for entry in entries:
        entry["level"] = classify_price_level(entry["price"], day_avg)
    return day_avg


def calculate_monthly_cost(monthly_data: dict[str, Any] | None) -> int | None:
    """Sum Greenely's current-month daily cost entries in whole currency units."""
    if monthly_data is None:
        return None
    total_cost = sum(
        value["cost"]
        for value in monthly_data.values()
        if isinstance(value, dict) and value.get("cost") is not None
    )
    return round(total_cost / 100000)


def parse_spot_prices(
    spot_price_data: dict[str, Any],
    now_local: datetime,
) -> tuple[
    float | None,
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Parse Greenely spot-price payload into current price and daily schedules."""
    today_date = now_local.date()
    tomorrow_date = today_date + timedelta(days=1)
    yesterday_date = today_date - timedelta(days=1)

    current_price: float | None = None
    todays_data: list[dict[str, Any]] = []
    tomorrows_data: list[dict[str, Any]] = []
    yesterdays_data: list[dict[str, Any]] = []

    raw_items = spot_price_data.get("data")
    if not isinstance(raw_items, dict):
        return current_price, todays_data, tomorrows_data, yesterdays_data

    for item in raw_items.values():
        if not isinstance(item, dict):
            continue
        price = item.get("price")
        localtime = item.get("localtime")
        if price is None or not isinstance(localtime, str):
            continue
        try:
            timestamp = datetime.strptime(localtime, "%Y-%m-%d %H:%M")
        except ValueError:
            _LOGGER.debug("Skipping unparseable spot price timestamp: %s", localtime)
            continue

        rounded = format_price(price)
        point: dict[str, Any] = {
            "date": timestamp.strftime("%Y-%m-%d"),
            "time": timestamp.strftime("%H:%M"),
            "price": rounded,
        }

        item_date = timestamp.date()
        if item_date == today_date:
            todays_data.append(point)
            if timestamp.hour == now_local.hour:
                current_price = rounded
        elif item_date == tomorrow_date:
            tomorrows_data.append(point)
        elif item_date == yesterday_date:
            yesterdays_data.append(point)

    todays_data.sort(key=lambda entry: entry["time"])
    tomorrows_data.sort(key=lambda entry: entry["time"])
    yesterdays_data.sort(key=lambda entry: entry["time"])

    _annotate_day_levels(todays_data)
    _annotate_day_levels(tomorrows_data)
    _annotate_day_levels(yesterdays_data)

    return current_price, todays_data, tomorrows_data, yesterdays_data


def _is_complete_day(
    entries: list[dict[str, Any]],
    expected_date: date | None = None,
) -> bool:
    """Return True if a day schedule holds a full day of hourly entries (>= 23h)."""
    if len(entries) < MIN_COMPLETE_DAY_HOURS:
        return False
    if expected_date is not None and entries[0].get("date") != expected_date.isoformat():
        return False
    return True


def _compute_price_metrics(
    current_price: float | None,
    current_day: list[dict[str, Any]],
) -> tuple[float | None, str | None, float | None]:
    """Compute reference daily average, enum level, and price ratio."""
    reference_average = calculate_average_price(current_day)
    price_level = classify_price_level(current_price, reference_average)
    price_ratio = (
        round(current_price / reference_average, 4)
        if (
            current_price is not None
            and reference_average is not None
            and reference_average > 0
        )
        else None
    )
    return reference_average, price_level, price_ratio


def rollover_prices_data(
    data: GreenelyPricesData,
    now_local: datetime,
) -> tuple[GreenelyPricesData, bool]:
    """Advance cached spot price state to now_local without calling the API.

    Returns the updated GreenelyPricesData and a boolean indicating whether a
    background refresh is needed because no cached schedule matches today.
    """
    today_str = now_local.date().isoformat()
    yesterday_str = (now_local.date() - timedelta(days=1)).isoformat()

    curr_date = data.current_day[0].get("date") if data.current_day else None
    next_date = data.next_day[0].get("date") if data.next_day else None
    needs_refresh = False

    if curr_date == today_str:
        current_day = data.current_day
        next_day = data.next_day
        previous_day = data.previous_day
    elif next_date == today_str:
        previous_day = (
            data.current_day if curr_date == yesterday_str else data.previous_day
        )
        current_day = data.next_day
        next_day = []
    else:
        previous_day = (
            data.current_day if curr_date == yesterday_str else data.previous_day
        )
        current_day = []
        next_day = []
        needs_refresh = True

    target_time = now_local.strftime("%H:00")
    current_price = next(
        (entry["price"] for entry in current_day if entry.get("time") == target_time),
        None,
    )
    reference_average, price_level, price_ratio = _compute_price_metrics(
        current_price, current_day
    )

    return (
        GreenelyPricesData(
            current_price=current_price,
            current_day=current_day,
            next_day=next_day,
            previous_day=previous_day,
            current_month=data.current_month,
            price_level=price_level,
            reference_average=reference_average,
            price_ratio=price_ratio,
        ),
        needs_refresh,
    )


def compute_next_prices_update_interval(
    now_local: datetime,
    *,
    has_current_day: bool,
    has_next_day: bool,
) -> timedelta:
    """Compute the next cloud poll interval based on day-ahead publication status."""
    if not has_current_day:
        return DAY_AHEAD_RETRY_INTERVAL
    if now_local.hour >= DAY_AHEAD_START_HOUR and not has_next_day:
        return DAY_AHEAD_RETRY_INTERVAL
    if now_local.hour < DAY_AHEAD_START_HOUR and not has_next_day:
        day_ahead_start = now_local.replace(
            hour=DAY_AHEAD_START_HOUR, minute=0, second=5, microsecond=0
        )
        until_day_ahead = day_ahead_start - now_local
        if until_day_ahead < PRICES_UPDATE_INTERVAL:
            return max(until_day_ahead, MIN_DYNAMIC_UPDATE_INTERVAL)
    return PRICES_UPDATE_INTERVAL


class GreenelyPricesCoordinator(DataUpdateCoordinator[GreenelyPricesData]):
    """Coordinator that polls Greenely hourly spot prices and current month cost."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: GreenelyApi,
        facility_id: str,
        config_entry: Any = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{facility_id}_prices",
            update_interval=PRICES_UPDATE_INTERVAL,
        )
        self._api = api
        self._facility_id = str(facility_id)
        self._last_spot_price_date: date | None = None
        self._last_monthly_cost_fetch: datetime | None = None

    def _should_fetch_spot_prices(self, now_local: datetime) -> bool:
        """Return True if we should fetch fresh spot prices from the Greenely API."""
        today_local = now_local.date()
        tomorrow_local = today_local + timedelta(days=1)
        if self.data is None or not _is_complete_day(self.data.current_day, today_local):
            return True
        if self._last_spot_price_date != today_local:
            return True
        if now_local.hour >= DAY_AHEAD_START_HOUR and not _is_complete_day(
            self.data.next_day, tomorrow_local
        ):
            return True
        return False

    def _should_fetch_monthly_cost(self, now_utc: datetime) -> bool:
        """Return True if at least one hour has elapsed since the last monthly cost poll."""
        if self._last_monthly_cost_fetch is None:
            return True
        elapsed = now_utc - self._last_monthly_cost_fetch
        return elapsed >= (MONTHLY_COST_REFRESH_INTERVAL - MONTHLY_COST_REFRESH_TOLERANCE)

    @callback
    def async_register_hour_boundary_listener(self) -> Callable[[], None]:
        """Register a local :00:01 clock listener to advance cached prices each hour."""
        return async_track_time_change(
            self.hass,
            self._handle_hour_boundary,
            minute=0,
            second=1,
        )

    @callback
    def _handle_hour_boundary(self, _now: datetime) -> None:
        """Update entities at the top of each hour from cached daily schedules."""
        if self.data is None:
            return
        now_local = dt_util.now(dt_util.get_default_time_zone())
        updated_data, needs_refresh = rollover_prices_data(self.data, now_local)
        self.data = updated_data
        self.async_update_listeners()
        if needs_refresh and hasattr(self.hass, "async_create_task"):
            self.hass.async_create_task(self.async_request_refresh())

    async def _async_update_data(self) -> GreenelyPricesData:
        """Fetch latest spot price schedules and monthly cost from Greenely."""
        local_tz = dt_util.get_default_time_zone()
        now_local = dt_util.now(local_tz)
        today_local = now_local.date()
        now_utc = now_local.astimezone(UTC)
        spot_fetch_failed = False

        try:
            await self.hass.async_add_executor_job(self._api.ensure_auth)

            if self._should_fetch_spot_prices(now_local):
                spot_err: GreenelyConnectionError | None = None
                try:
                    spot_price_data = await self.hass.async_add_executor_job(
                        self._api.get_spot_price, today_local
                    )
                except GreenelyConnectionError as err:
                    spot_price_data = None
                    spot_err = err

                if spot_price_data is None or "data" not in spot_price_data:
                    rolled_fallback: GreenelyPricesData | None = None
                    if self.data is not None:
                        candidate, needs_refresh = rollover_prices_data(
                            self.data, now_local
                        )
                        if not needs_refresh and candidate.current_day:
                            rolled_fallback = candidate

                    if rolled_fallback is not None:
                        _LOGGER.warning(
                            "Failed to fetch Greenely spot price data; retaining cached schedule for today"
                        )
                        current_price = rolled_fallback.current_price
                        todays_data = rolled_fallback.current_day
                        tomorrows_data = rolled_fallback.next_day
                        yesterdays_data = rolled_fallback.previous_day
                        reference_average = rolled_fallback.reference_average
                        price_level = rolled_fallback.price_level
                        price_ratio = rolled_fallback.price_ratio
                        spot_fetch_failed = True
                    elif spot_err is not None:
                        raise spot_err
                    else:
                        raise UpdateFailed("Failed to fetch Greenely spot price data")
                else:
                    current_price, todays_data, tomorrows_data, yesterdays_data = (
                        parse_spot_prices(spot_price_data, now_local)
                    )
                    reference_average, price_level, price_ratio = _compute_price_metrics(
                        current_price, todays_data
                    )
                    if _is_complete_day(todays_data, today_local):
                        self._last_spot_price_date = today_local
            else:
                assert self.data is not None
                rolled, _ = rollover_prices_data(self.data, now_local)
                current_price = rolled.current_price
                todays_data = rolled.current_day
                tomorrows_data = rolled.next_day
                yesterdays_data = rolled.previous_day
                reference_average = rolled.reference_average
                price_level = rolled.price_level
                price_ratio = rolled.price_ratio

            if self._should_fetch_monthly_cost(now_utc):
                monthly_data = await self.hass.async_add_executor_job(
                    self._api.get_monthly_cost, today_local
                )
                if monthly_data is not None:
                    current_month = calculate_monthly_cost(monthly_data)
                    self._last_monthly_cost_fetch = now_utc
                else:
                    _LOGGER.warning(
                        "Failed to fetch Greenely monthly cost; retaining previous value"
                    )
                    current_month = (
                        self.data.current_month if self.data is not None else None
                    )
            else:
                current_month = (
                    self.data.current_month if self.data is not None else None
                )
        except GreenelyAuthError as err:
            raise ConfigEntryAuthFailed(
                "Invalid Greenely credentials; please reauthenticate"
            ) from err
        except GreenelyConnectionError as err:
            raise UpdateFailed(f"Unable to connect to Greenely API: {err}") from err

        if spot_fetch_failed:
            self.update_interval = DAY_AHEAD_RETRY_INTERVAL
        else:
            self.update_interval = compute_next_prices_update_interval(
                now_local,
                has_current_day=_is_complete_day(todays_data, today_local),
                has_next_day=_is_complete_day(
                    tomorrows_data, today_local + timedelta(days=1)
                ),
            )

        return GreenelyPricesData(
            current_price=current_price,
            current_day=todays_data,
            next_day=tomorrows_data,
            previous_day=yesterdays_data,
            current_month=current_month,
            price_level=price_level,
            reference_average=reference_average,
            price_ratio=price_ratio,
        )

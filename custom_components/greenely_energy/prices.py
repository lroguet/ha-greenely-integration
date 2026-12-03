"""Coordinator and parsing helpers for Greenely spot prices and monthly cost."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import GreenelyApi, GreenelyAuthError, GreenelyConnectionError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PRICES_UPDATE_INTERVAL = timedelta(minutes=10)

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

    async def _async_update_data(self) -> GreenelyPricesData:
        """Fetch latest spot price schedules and monthly cost from Greenely."""
        try:
            await self.hass.async_add_executor_job(self._api.ensure_auth)
        except GreenelyAuthError as err:
            raise ConfigEntryAuthFailed(
                "Invalid Greenely credentials; please reauthenticate"
            ) from err
        except GreenelyConnectionError as err:
            raise UpdateFailed(f"Unable to connect to Greenely API: {err}") from err

        local_tz = dt_util.get_default_time_zone()
        now_local = dt_util.now(local_tz)
        today_local = now_local.date()

        spot_price_data = await self.hass.async_add_executor_job(
            self._api.get_spot_price, today_local
        )
        if spot_price_data is None or "data" not in spot_price_data:
            raise UpdateFailed("Failed to fetch Greenely spot price data")

        current_price, todays_data, tomorrows_data, yesterdays_data = parse_spot_prices(
            spot_price_data, now_local
        )
        reference_average = calculate_average_price(todays_data)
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

        monthly_data = await self.hass.async_add_executor_job(
            self._api.get_monthly_cost, today_local
        )
        if monthly_data is not None:
            current_month = calculate_monthly_cost(monthly_data)
        else:
            _LOGGER.warning(
                "Failed to fetch Greenely monthly cost; retaining previous value"
            )
            current_month = self.data.current_month if self.data is not None else None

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

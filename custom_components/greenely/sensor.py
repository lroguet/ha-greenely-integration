"""Sensor platform for the Greenely integration."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import GreenelyConfigEntry
from .api import GreenelyApi
from .const import (
    DOMAIN,
    GREENELY_DAILY_PRODUCED_ELECTRICITY,
    GREENELY_DAILY_USAGE,
    GREENELY_DATE_FORMAT,
    GREENELY_HOMEKIT_COMPATIBLE,
    GREENELY_HOURLY_OFFSET_DAYS,
    GREENELY_HOURLY_USAGE,
    GREENELY_PRICES,
    GREENELY_PRODUCED_ELECTRICITY_DAYS,
    GREENELY_TIME_FORMAT,
    GREENELY_USAGE_DAYS,
    SENSOR_DAILY_PRODUCED_ELECTRICITY_NAME,
    SENSOR_DAILY_USAGE_NAME,
    SENSOR_HOURLY_USAGE_NAME,
    SENSOR_PRICES_NAME,
)

SCAN_INTERVAL = timedelta(minutes=10)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GreenelyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry created in the integrations UI."""
    api = config_entry.runtime_data.api
    facility_id = config_entry.runtime_data.facility_id
    usage_days = config_entry.options.get(GREENELY_USAGE_DAYS, 10)
    production_days = config_entry.options.get(GREENELY_PRODUCED_ELECTRICITY_DAYS, 10)
    hourly_offset_days = config_entry.options.get(GREENELY_HOURLY_OFFSET_DAYS, 1)
    date_format = config_entry.options.get(GREENELY_DATE_FORMAT, "%b %d %Y")
    time_format = config_entry.options.get(GREENELY_TIME_FORMAT, "%H:%M")
    homekit_compatible = config_entry.options.get(GREENELY_HOMEKIT_COMPATIBLE, False)

    sensors: list[SensorEntity] = []

    api.set_facility_id(facility_id)

    daily_usage_enabled = config_entry.options.get(
        GREENELY_DAILY_USAGE,
        config_entry.data.get(GREENELY_DAILY_USAGE, True),
    )
    prices_enabled = config_entry.options.get(
        GREENELY_PRICES,
        config_entry.data.get(GREENELY_PRICES, True),
    )

    if daily_usage_enabled:
        sensors.append(
            GreenelyDailyUsageSensor(
                SENSOR_DAILY_USAGE_NAME,
                api,
                facility_id,
                usage_days,
                date_format,
                time_format,
            )
        )
    if prices_enabled:
        sensors.append(
            GreenelyPricesSensor(
                SENSOR_PRICES_NAME,
                api,
                facility_id,
                date_format,
                time_format,
                homekit_compatible,
            )
        )

    if config_entry.options.get(GREENELY_HOURLY_USAGE, False):
        sensors.append(
            GreenelyHourlyUsageSensor(
                SENSOR_HOURLY_USAGE_NAME,
                api,
                facility_id,
                hourly_offset_days,
                date_format,
                time_format,
            )
        )

    if config_entry.options.get(GREENELY_DAILY_PRODUCED_ELECTRICITY, False):
        sensors.append(
            GreenelyDailyProducedElecticitySensor(
                SENSOR_DAILY_PRODUCED_ELECTRICITY_NAME,
                api,
                facility_id,
                production_days,
                date_format,
                time_format,
            )
        )

    async_add_entities(sensors, True)


class _GreenelyBaseSensor(SensorEntity):
    """Shared base sensor for Greenely entities."""

    def __init__(self, name: str, api: GreenelyApi, facility_id: str) -> None:
        self._api = api
        self._facility_id = str(facility_id)
        self._attr_name = name
        self._attr_native_value: float | int | None = 0
        self._state_attributes: dict[str, Any] = {}

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the sensor."""
        return self._state_attributes

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return DeviceInfo(
            name="Greenely",
            identifiers={(DOMAIN, self._facility_id)},
            manufacturer="Greenely",
            entry_type=DeviceEntryType.SERVICE,
        )


class GreenelyDailyUsageSensor(_GreenelyBaseSensor):
    """Sensor exposing historical daily electricity usage (yesterday's total as state)."""

    _attr_icon = "mdi:lightning-bolt"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = None

    def __init__(
        self,
        name: str,
        api: GreenelyApi,
        facility_id: str,
        usage_days: int,
        date_format: str,
        time_format: str,
    ) -> None:
        super().__init__(name, api, facility_id)
        self._usage_days = usage_days
        self._date_format = date_format
        self._time_format = time_format
        self._attr_unique_id = f"{self._facility_id}_daily_usage"

    def update(self) -> None:
        _LOGGER.debug("Checking jwt validity...")
        if self._api.check_auth():
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            _LOGGER.debug("Fetching daily usage data...")
            data: list[dict[str, Any]] = []
            start_date = today - timedelta(days=self._usage_days)
            response = self._api.get_usage(start_date, today, False)
            if response:
                data = self.make_attributes(today, response)
            self._state_attributes["data"] = data
        else:
            _LOGGER.error("Unable to log in!")

    def make_attributes(
        self, today: datetime, response: dict[str, Any]
    ) -> list[dict[str, Any]]:
        yesterday = today - timedelta(days=1)
        data: list[dict[str, Any]] = []
        for entry in response.values():
            date_time = datetime.strptime(entry["localtime"], "%Y-%m-%d %H:%M")
            usage = entry["usage"]
            kwh = (usage / 1000) if usage is not None else 0
            if date_time == yesterday:
                self._attr_native_value = kwh
            data.append(
                {
                    "localtime": date_time.strftime(self._date_format),
                    "usage": kwh,
                }
            )
        return data


class GreenelyHourlyUsageSensor(_GreenelyBaseSensor):
    """Sensor exposing historical hourly electricity usage in attributes."""

    _attr_icon = "mdi:lightning-bolt"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = None

    def __init__(
        self,
        name: str,
        api: GreenelyApi,
        facility_id: str,
        hourly_offset_days: int,
        date_format: str,
        time_format: str,
    ) -> None:
        super().__init__(name, api, facility_id)
        self._date_format = date_format
        self._time_format = time_format
        self._hourly_offset_days = hourly_offset_days
        self._attr_unique_id = f"{self._facility_id}_hourly_usage"

    def update(self) -> None:
        _LOGGER.debug("Checking jwt validity...")
        if self._api.check_auth():
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            _LOGGER.debug("Fetching hourly usage data...")
            data: list[dict[str, Any]] = []
            start_date = today - timedelta(days=self._hourly_offset_days)
            response = self._api.get_usage(start_date, today, True)
            if response:
                data = self.make_attributes(datetime.now(), response)
            self._state_attributes["data"] = data
        else:
            _LOGGER.error("Unable to log in!")

    def make_attributes(
        self, today: datetime, response: dict[str, Any]
    ) -> list[dict[str, Any]]:
        yesterday = today - timedelta(days=1)
        data: list[dict[str, Any]] = []
        for entry in response.values():
            date_time = datetime.strptime(entry["localtime"], "%Y-%m-%d %H:%M")
            usage = entry["usage"]
            kwh = (usage / 1000) if usage is not None else 0
            if (
                date_time.hour == yesterday.hour
                and date_time.day == yesterday.day
                and date_time.month == yesterday.month
                and date_time.year == yesterday.year
            ):
                self._attr_native_value = kwh
            data.append(
                {
                    "localtime": (
                        f"{date_time.strftime(self._date_format)} "
                        f"{date_time.strftime(self._time_format)}"
                    ),
                    "usage": kwh,
                }
            )
        return data


class GreenelyPricesSensor(_GreenelyBaseSensor):
    """Sensor exposing current and upcoming hourly spot prices."""

    _attr_icon = "mdi:account-cash"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        name: str,
        api: GreenelyApi,
        facility_id: str,
        date_format: str,
        time_format: str,
        homekit_compatible: bool,
    ) -> None:
        super().__init__(name, api, facility_id)
        self._attr_native_unit_of_measurement = (
            "SEK/kWh" if not homekit_compatible else "°C"
        )
        self._date_format = date_format
        self._time_format = time_format
        self._homekit_compatible = homekit_compatible
        self._attr_unique_id = f"{self._facility_id}_prices"

    def update(self) -> None:
        """Update state and attributes."""
        _LOGGER.debug("Checking jwt validity...")
        if self._api.check_auth():
            data = self._api.get_price_data()
            total_cost = 0
            if data:
                for value in data.values():
                    cost = value["cost"]
                    if cost is not None:
                        total_cost += cost
                self._state_attributes["current_month"] = round(total_cost / 100000)
            spot_price_data = self._api.get_spot_price()
            if spot_price_data and "data" in spot_price_data:
                _LOGGER.debug("Fetching daily prices...")
                today = datetime.now().replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                todays_data: list[dict[str, Any]] = []
                tomorrows_data: list[dict[str, Any]] = []
                yesterdays_data: list[dict[str, Any]] = []
                for key, item in spot_price_data["data"].items():
                    timestamp = datetime.strptime(item["localtime"], "%Y-%m-%d %H:%M")
                    if item["price"] is None:
                        continue
                    if timestamp.date() == today.date():
                        todays_data.append(self.make_attribute(spot_price_data, key))
                    elif timestamp.date() == (today.date() + timedelta(days=1)):
                        tomorrows_data.append(self.make_attribute(spot_price_data, key))
                    elif timestamp.date() == (today.date() - timedelta(days=1)):
                        yesterdays_data.append(
                            self.make_attribute(spot_price_data, key)
                        )
                self._state_attributes["current_day"] = todays_data
                self._state_attributes["next_day"] = tomorrows_data
                self._state_attributes["previous_day"] = yesterdays_data
        else:
            _LOGGER.error("Unable to log in!")

    def make_attribute(
        self, response: dict[str, Any], value: str
    ) -> dict[str, Any]:
        new_point: dict[str, Any] = {}
        today = datetime.now()
        price = response["data"][value]["price"]
        dt_object = datetime.strptime(
            response["data"][value]["localtime"], "%Y-%m-%d %H:%M"
        )
        new_point["date"] = dt_object.strftime(self._date_format)
        new_point["time"] = dt_object.strftime(self._time_format)
        if price is not None:
            rounded = self.format_price(price)
            new_point["price"] = rounded
            if dt_object.hour == today.hour and dt_object.day == today.day:
                self._attr_native_value = rounded
        else:
            new_point["price"] = 0
        return new_point

    def format_price(self, price: float) -> float | int:
        if self._homekit_compatible:
            return round(price / 1000)
        return round(((price / 1000) / 100), 4)


class GreenelyDailyProducedElecticitySensor(_GreenelyBaseSensor):
    """Sensor exposing historical daily produced electricity."""

    _attr_icon = "mdi:lightning-bolt"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = None

    def __init__(
        self,
        name: str,
        api: GreenelyApi,
        facility_id: str,
        produced_electricity_days: int,
        date_format: str,
        time_format: str,
    ) -> None:
        super().__init__(name, api, facility_id)
        self._produced_electricity_days = produced_electricity_days
        self._date_format = date_format
        self._time_format = time_format
        self._attr_unique_id = f"{self._facility_id}_daily_produced_electricity"

    def update(self) -> None:
        _LOGGER.debug("Checking jwt validity...")
        if self._api.check_auth():
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            _LOGGER.debug("Fetching daily produced electricity data...")
            data: list[dict[str, Any]] = []
            start_date = today - timedelta(days=(self._produced_electricity_days - 1))
            end_date = today + timedelta(days=1)
            response = self._api.get_produced_electricity(start_date, end_date, False)
            if response:
                data = self.make_attributes(today, response)
            self._state_attributes["data"] = data
        else:
            _LOGGER.error("Unable to log in!")

    def make_attributes(
        self, today: datetime, response: dict[str, Any]
    ) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = []
        for entry in response.values():
            date_time = datetime.strptime(entry["localtime"], "%Y-%m-%d %H:%M")
            produced = entry["value"]
            kwh = (produced / 1000) if produced is not None else 0
            if date_time == today:
                self._attr_native_value = kwh
            data.append(
                {
                    "localtime": date_time.strftime(self._date_format),
                    "produced_electricity": kwh,
                }
            )
        return data

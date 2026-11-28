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
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import GreenelyConfigEntry
from .api import GreenelyApi
from .const import (
    DOMAIN,
    GREENELY_HOMEKIT_COMPATIBLE,
    GREENELY_PRICES,
    SENSOR_PRICES_NAME,
    SENSOR_YESTERDAY_USAGE_NAME,
)
from .statistics import GreenelyStatisticsCoordinator

SCAN_INTERVAL = timedelta(minutes=10)

_LOGGER = logging.getLogger(__name__)


def _greenely_device_info(facility_id: str) -> DeviceInfo:
    """Return shared DeviceInfo for Greenely entities."""
    return DeviceInfo(
        name="Greenely",
        identifiers={(DOMAIN, str(facility_id))},
        manufacturer="Greenely",
        entry_type=DeviceEntryType.SERVICE,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GreenelyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry."""
    runtime = config_entry.runtime_data
    facility_id = runtime.facility_id
    homekit_compatible = config_entry.options.get(GREENELY_HOMEKIT_COMPATIBLE, False)
    prices_enabled = config_entry.options.get(
        GREENELY_PRICES,
        config_entry.data.get(GREENELY_PRICES, True),
    )

    sensors: list[SensorEntity] = []

    if runtime.statistics_coordinator is not None:
        sensors.append(
            GreenelyYesterdayUsageSensor(
                runtime.statistics_coordinator,
                facility_id,
            )
        )

    if prices_enabled:
        sensors.append(
            GreenelyPricesSensor(
                SENSOR_PRICES_NAME,
                runtime.api,
                facility_id,
                homekit_compatible,
            )
        )

    async_add_entities(sensors, True)


class GreenelyYesterdayUsageSensor(
    CoordinatorEntity[GreenelyStatisticsCoordinator], SensorEntity
):
    """Lightweight sensor reporting yesterday's total electricity usage in kWh.

    Computed from the coordinator's hourly consumption data (or recorder LTS)
    with zero extra API requests.
    """

    _attr_name = SENSOR_YESTERDAY_USAGE_NAME
    _attr_icon = "mdi:lightning-bolt"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = None

    def __init__(
        self,
        coordinator: GreenelyStatisticsCoordinator,
        facility_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._facility_id = str(facility_id)
        self._attr_unique_id = f"{self._facility_id}_yesterday_usage"
        self._attr_device_info = _greenely_device_info(self._facility_id)

    @property
    def native_value(self) -> float | None:
        """Return yesterday's total electricity usage in kWh."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.yesterday_usage_kwh

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the date that the yesterday total represents."""
        if self.coordinator.data is None or self.coordinator.data.yesterday_date is None:
            return {}
        return {"date": self.coordinator.data.yesterday_date.isoformat()}


class GreenelyPricesSensor(SensorEntity):
    """Sensor exposing current and upcoming hourly spot prices."""

    _attr_icon = "mdi:account-cash"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        name: str,
        api: GreenelyApi,
        facility_id: str,
        homekit_compatible: bool,
    ) -> None:
        self._api = api
        self._facility_id = str(facility_id)
        self._homekit_compatible = homekit_compatible
        self._attr_name = name
        self._attr_unique_id = f"{self._facility_id}_prices"
        self._attr_device_info = _greenely_device_info(self._facility_id)
        self._attr_native_unit_of_measurement = (
            "SEK/kWh" if not homekit_compatible else "°C"
        )
        self._attr_native_value: float | int | None = 0
        self._state_attributes: dict[str, Any] = {}

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return price schedule attributes."""
        return self._state_attributes

    def update(self) -> None:
        """Update state and attributes."""
        _LOGGER.debug("Checking jwt validity...")
        if not self._api.check_auth():
            _LOGGER.error("Unable to log in!")
            return

        data = self._api.get_monthly_cost()
        if data:
            total_cost = sum(
                value["cost"]
                for value in data.values()
                if value.get("cost") is not None
            )
            self._state_attributes["current_month"] = round(total_cost / 100000)

        spot_price_data = self._api.get_spot_price()
        if spot_price_data and "data" in spot_price_data:
            _LOGGER.debug("Fetching daily prices...")
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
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
                    yesterdays_data.append(self.make_attribute(spot_price_data, key))
            self._state_attributes["current_day"] = todays_data
            self._state_attributes["next_day"] = tomorrows_data
            self._state_attributes["previous_day"] = yesterdays_data

    def make_attribute(
        self, response: dict[str, Any], value: str
    ) -> dict[str, Any]:
        today = datetime.now()
        price = response["data"][value]["price"]
        dt_object = datetime.strptime(
            response["data"][value]["localtime"], "%Y-%m-%d %H:%M"
        )
        new_point: dict[str, Any] = {
            "date": dt_object.strftime("%Y-%m-%d"),
            "time": dt_object.strftime("%H:%M"),
        }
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

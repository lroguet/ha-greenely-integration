"""Sensor platform for the Greenely integration."""

from __future__ import annotations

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
from .const import DOMAIN
from .prices import PRICE_LEVEL_OPTIONS, GreenelyPricesCoordinator
from .statistics import DEFAULT_CURRENCY, GreenelyStatisticsCoordinator


def _greenely_device_info(facility_id: str) -> DeviceInfo:
    """Return shared DeviceInfo for Greenely Energy entities."""
    return DeviceInfo(
        name="Greenely Energy",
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
    currency = getattr(getattr(hass, "config", None), "currency", None) or DEFAULT_CURRENCY

    sensors: list[SensorEntity] = []

    if runtime.statistics_coordinator is not None:
        sensors.append(
            GreenelyYesterdayUsageSensor(
                runtime.statistics_coordinator,
                facility_id,
            )
        )

    if runtime.prices_coordinator is not None:
        sensors.append(
            GreenelyPricesSensor(
                runtime.prices_coordinator,
                facility_id,
                currency=currency,
            )
        )
        sensors.append(
            GreenelyPriceLevelSensor(
                runtime.prices_coordinator,
                facility_id,
            )
        )

    async_add_entities(sensors)


class GreenelyYesterdayUsageSensor(
    CoordinatorEntity[GreenelyStatisticsCoordinator], SensorEntity
):
    """Lightweight sensor reporting yesterday's total electricity usage in kWh.

    Computed from the coordinator's hourly consumption data (or recorder LTS)
    with zero extra API requests.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "yesterday_usage"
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


class GreenelyPricesSensor(
    CoordinatorEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Sensor exposing current and upcoming hourly spot prices."""

    _attr_has_entity_name = True
    _attr_translation_key = "prices"
    _attr_icon = "mdi:account-cash"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: GreenelyPricesCoordinator,
        facility_id: str,
        currency: str = DEFAULT_CURRENCY,
    ) -> None:
        super().__init__(coordinator)
        self._facility_id = str(facility_id)
        self._attr_unique_id = f"{self._facility_id}_prices"
        self._attr_device_info = _greenely_device_info(self._facility_id)
        self._attr_native_unit_of_measurement = f"{currency}/kWh"

    @property
    def native_value(self) -> float | None:
        """Return the current hour's spot price."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.current_price

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return price schedule and monthly cost attributes."""
        if self.coordinator.data is None:
            return {}
        attrs: dict[str, Any] = {
            "current_day": self.coordinator.data.current_day,
            "next_day": self.coordinator.data.next_day,
            "previous_day": self.coordinator.data.previous_day,
        }
        if self.coordinator.data.current_month is not None:
            attrs["current_month"] = self.coordinator.data.current_month
        return attrs


class GreenelyPriceLevelSensor(
    CoordinatorEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Enum sensor classifying the current spot price relative to today's average."""

    _attr_has_entity_name = True
    _attr_translation_key = "price_level"
    _attr_icon = "mdi:gauge"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(PRICE_LEVEL_OPTIONS)
    _attr_state_class = None
    _attr_native_unit_of_measurement = None

    def __init__(
        self,
        coordinator: GreenelyPricesCoordinator,
        facility_id: str,
    ) -> None:
        super().__init__(coordinator)
        self._facility_id = str(facility_id)
        self._attr_unique_id = f"{self._facility_id}_price_level"
        self._attr_device_info = _greenely_device_info(self._facility_id)

    @property
    def native_value(self) -> str | None:
        """Return the current relative price level enum state."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.price_level

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return reference baseline average and ratio used for classification."""
        if self.coordinator.data is None:
            return {}
        attrs: dict[str, Any] = {}
        if self.coordinator.data.reference_average is not None:
            attrs["reference_average"] = self.coordinator.data.reference_average
        if self.coordinator.data.price_ratio is not None:
            attrs["price_ratio"] = self.coordinator.data.price_ratio
        return attrs

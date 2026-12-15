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
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import GreenelyConfigEntry
from .coordinator import GreenelyPricesCoordinator, GreenelyStatisticsCoordinator
from .entity import GreenelyEntity
from .prices import PRICE_LEVEL_OPTIONS, GreenelyPricesData
from .statistics import DEFAULT_CURRENCY

PARALLEL_UPDATES = 0

PRICE_SCHEDULE_UNRECORDED_ATTRIBUTES = frozenset(
    {"current_day", "next_day", "previous_day"}
)


def _build_price_schedule_attributes(
    current_day: list[dict[str, Any]],
    next_day: list[dict[str, Any]],
    previous_day: list[dict[str, Any]],
    current_month: int | None,
) -> dict[str, Any]:
    """Build price schedule attributes dict with optional monthly cost."""
    attrs: dict[str, Any] = {
        "current_day": current_day,
        "next_day": next_day,
        "previous_day": previous_day,
    }
    if current_month is not None:
        attrs["current_month"] = current_month
    return attrs


def _build_price_level_attributes(
    reference_average: float | None,
    price_ratio: float | None,
) -> dict[str, Any]:
    """Build price level attributes dict omitting None metrics."""
    attrs: dict[str, Any] = {}
    if reference_average is not None:
        attrs["reference_average"] = reference_average
    if price_ratio is not None:
        attrs["price_ratio"] = price_ratio
    return attrs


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
        sensors.extend(
            [
                GreenelyPricesSensor(
                    runtime.prices_coordinator,
                    facility_id,
                    currency=currency,
                ),
                GreenelyPriceLevelSensor(
                    runtime.prices_coordinator,
                    facility_id,
                ),
                GreenelyQuarterHourlyPricesSensor(
                    runtime.prices_coordinator,
                    facility_id,
                    currency=currency,
                ),
                GreenelyQuarterHourlyPriceLevelSensor(
                    runtime.prices_coordinator,
                    facility_id,
                ),
            ]
        )

    async_add_entities(sensors)


class GreenelyYesterdayUsageSensor(
    GreenelyEntity[GreenelyStatisticsCoordinator], SensorEntity
):
    """Lightweight sensor reporting yesterday's total electricity usage in kWh.

    Computed from the coordinator's hourly consumption data (or recorder LTS)
    with zero extra API requests.
    """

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
        super().__init__(coordinator, facility_id, "yesterday_usage")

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
    GreenelyEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Sensor exposing current and upcoming hourly spot prices."""

    _attr_translation_key = "prices"
    _attr_icon = "mdi:account-cash"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = PRICE_SCHEDULE_UNRECORDED_ATTRIBUTES

    def __init__(
        self,
        coordinator: GreenelyPricesCoordinator,
        facility_id: str,
        currency: str = DEFAULT_CURRENCY,
    ) -> None:
        super().__init__(coordinator, facility_id, "prices")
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
        data: GreenelyPricesData | None = self.coordinator.data
        if data is None:
            return {}
        return _build_price_schedule_attributes(
            data.current_day,
            data.next_day,
            data.previous_day,
            data.current_month,
        )


class GreenelyPriceLevelSensor(
    GreenelyEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Enum sensor classifying the current spot price relative to today's average."""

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
        super().__init__(coordinator, facility_id, "price_level")

    @property
    def native_value(self) -> str | None:
        """Return the current relative price level enum state."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.price_level

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return reference baseline average and ratio used for classification."""
        data: GreenelyPricesData | None = self.coordinator.data
        if data is None:
            return {}
        return _build_price_level_attributes(
            data.reference_average, data.price_ratio
        )


class GreenelyQuarterHourlyPricesSensor(
    GreenelyEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Opt-in sensor exposing current and upcoming 15-minute spot prices."""

    _attr_translation_key = "quarter_hourly_prices"
    _attr_icon = "mdi:account-cash"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_registry_enabled_default = False
    _unrecorded_attributes = PRICE_SCHEDULE_UNRECORDED_ATTRIBUTES

    def __init__(
        self,
        coordinator: GreenelyPricesCoordinator,
        facility_id: str,
        currency: str = DEFAULT_CURRENCY,
    ) -> None:
        super().__init__(coordinator, facility_id, "quarter_hourly_prices")
        self._attr_native_unit_of_measurement = f"{currency}/kWh"

    @property
    def native_value(self) -> float | None:
        """Return the current quarter-hour's spot price."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.quarter_hourly_current_price

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return quarter-hourly price schedule and monthly cost attributes."""
        data: GreenelyPricesData | None = self.coordinator.data
        if data is None:
            return {}
        return _build_price_schedule_attributes(
            data.quarter_hourly_current_day,
            data.quarter_hourly_next_day,
            data.quarter_hourly_previous_day,
            data.current_month,
        )


class GreenelyQuarterHourlyPriceLevelSensor(
    GreenelyEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Opt-in enum sensor classifying the current quarter-hour spot price."""

    _attr_translation_key = "quarter_hourly_price_level"
    _attr_icon = "mdi:gauge"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(PRICE_LEVEL_OPTIONS)
    _attr_state_class = None
    _attr_native_unit_of_measurement = None
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: GreenelyPricesCoordinator,
        facility_id: str,
    ) -> None:
        super().__init__(coordinator, facility_id, "quarter_hourly_price_level")

    @property
    def native_value(self) -> str | None:
        """Return the current quarter-hour relative price level enum state."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.quarter_hourly_price_level

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return quarter-hourly reference baseline average and price ratio."""
        data: GreenelyPricesData | None = self.coordinator.data
        if data is None:
            return {}
        return _build_price_level_attributes(
            data.quarter_hourly_reference_average,
            data.quarter_hourly_price_ratio,
        )

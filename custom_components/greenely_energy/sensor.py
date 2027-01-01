"""Sensor platform for the Greenely Energy integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import GreenelyConfigEntry
from .const import DEFAULT_CURRENCY
from .coordinator import GreenelyPricesCoordinator, GreenelyStatisticsCoordinator
from .entity import GreenelyEntity
from .prices import PRICE_LEVEL_OPTIONS, GreenelyPricesData, PriceEntry
from .statistics import GreenelyStatisticsData

PARALLEL_UPDATES = 0

PRICE_UNRECORDED_ATTRIBUTES = frozenset(
    {
        "current_day",
        "next_day",
        "previous_day",
        "price_ratio",
        "reference_average",
    }
)
PRICE_SCHEDULE_UNRECORDED_ATTRIBUTES = PRICE_UNRECORDED_ATTRIBUTES


def _build_price_schedule_attributes(
    current_day: list[PriceEntry],
    next_day: list[PriceEntry],
    previous_day: list[PriceEntry],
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


@dataclass(frozen=True, kw_only=True)
class GreenelyPricesSensorEntityDescription(SensorEntityDescription):
    """Describe a Greenely spot-price or price-level sensor."""

    value_fn: Callable[[GreenelyPricesData], float | str | None]
    attrs_fn: Callable[[GreenelyPricesData], dict[str, Any]]
    uses_currency_unit: bool = False


PRICES_SENSOR_DESCRIPTIONS: tuple[GreenelyPricesSensorEntityDescription, ...] = (
    GreenelyPricesSensorEntityDescription(
        key="prices",
        translation_key="prices",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        uses_currency_unit=True,
        value_fn=lambda data: data.current_price,
        attrs_fn=lambda data: _build_price_schedule_attributes(
            data.current_day,
            data.next_day,
            data.previous_day,
            data.current_month,
        ),
    ),
    GreenelyPricesSensorEntityDescription(
        key="price_level",
        translation_key="price_level",
        device_class=SensorDeviceClass.ENUM,
        options=list(PRICE_LEVEL_OPTIONS),
        value_fn=lambda data: data.price_level,
        attrs_fn=lambda data: _build_price_level_attributes(
            data.reference_average,
            data.price_ratio,
        ),
    ),
    GreenelyPricesSensorEntityDescription(
        key="quarter_hourly_prices",
        translation_key="quarter_hourly_prices",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        uses_currency_unit=True,
        value_fn=lambda data: data.quarter_hourly_current_price,
        attrs_fn=lambda data: _build_price_schedule_attributes(
            data.quarter_hourly_current_day,
            data.quarter_hourly_next_day,
            data.quarter_hourly_previous_day,
            data.current_month,
        ),
    ),
    GreenelyPricesSensorEntityDescription(
        key="quarter_hourly_price_level",
        translation_key="quarter_hourly_price_level",
        device_class=SensorDeviceClass.ENUM,
        options=list(PRICE_LEVEL_OPTIONS),
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.quarter_hourly_price_level,
        attrs_fn=lambda data: _build_price_level_attributes(
            data.quarter_hourly_reference_average,
            data.quarter_hourly_price_ratio,
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GreenelyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry."""
    runtime = config_entry.runtime_data
    facility_id = runtime.facility_id
    device_name = getattr(config_entry, "title", None)
    currency = (
        getattr(getattr(hass, "config", None), "currency", None) or DEFAULT_CURRENCY
    )

    sensors: list[SensorEntity] = []

    if runtime.statistics_coordinator is not None:
        sensors.append(
            GreenelyYesterdayUsageSensor(
                runtime.statistics_coordinator,
                facility_id,
                device_name=device_name,
            )
        )

    if runtime.prices_coordinator is not None:
        sensors.extend(
            GreenelyPricesSensor(
                runtime.prices_coordinator,
                facility_id,
                description,
                currency=currency,
                device_name=device_name,
            )
            for description in PRICES_SENSOR_DESCRIPTIONS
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
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3
    _attr_state_class = None

    def __init__(
        self,
        coordinator: GreenelyStatisticsCoordinator,
        facility_id: str,
        *,
        device_name: str | None = None,
    ) -> None:
        super().__init__(
            coordinator, facility_id, "yesterday_usage", device_name=device_name
        )

    @property
    def native_value(self) -> float | None:
        """Return yesterday's total electricity usage in kWh."""
        data: GreenelyStatisticsData | None = self.coordinator.data
        if data is None:
            return None
        return data.yesterday_usage_kwh

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the date that the yesterday total represents."""
        data: GreenelyStatisticsData | None = self.coordinator.data
        if data is None or data.yesterday_date is None:
            return {}
        return {"date": data.yesterday_date.isoformat()}


class GreenelyPricesSensor(
    GreenelyEntity[GreenelyPricesCoordinator], SensorEntity
):
    """Sensor exposing Greenely hourly or quarter-hourly spot prices or price levels."""

    entity_description: GreenelyPricesSensorEntityDescription
    _unrecorded_attributes = PRICE_UNRECORDED_ATTRIBUTES

    def __init__(
        self,
        coordinator: GreenelyPricesCoordinator,
        facility_id: str,
        description: GreenelyPricesSensorEntityDescription,
        *,
        currency: str = DEFAULT_CURRENCY,
        device_name: str | None = None,
    ) -> None:
        super().__init__(
            coordinator, facility_id, description.key, device_name=device_name
        )
        self.entity_description = description
        if description.uses_currency_unit:
            self._attr_native_unit_of_measurement = f"{currency}/kWh"

    @property
    def native_value(self) -> float | str | None:
        """Return the sensor value from coordinator data."""
        data: GreenelyPricesData | None = self.coordinator.data
        if data is None:
            return None
        return self.entity_description.value_fn(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return structured attributes for this price or price-level sensor."""
        data: GreenelyPricesData | None = self.coordinator.data
        if data is None:
            return {}
        return self.entity_description.attrs_fn(data)

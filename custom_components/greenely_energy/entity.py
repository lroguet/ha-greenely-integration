"""Base entity definitions for the Greenely Energy integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .const import DOMAIN


class GreenelyEntity[CoordinatorT: DataUpdateCoordinator[Any]](
    CoordinatorEntity[CoordinatorT]
):
    """Base entity for Greenely Energy sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CoordinatorT,
        facility_id: str,
        key: str,
        *,
        device_name: str | None = None,
    ) -> None:
        """Initialize shared Greenely device metadata and entity identifiers."""
        super().__init__(coordinator)
        self._facility_id = str(facility_id)
        self._attr_unique_id = f"{self._facility_id}_{key}"
        cleaned_name = device_name.strip() if isinstance(device_name, str) else ""
        self._attr_device_info = DeviceInfo(
            name=cleaned_name or "Greenely Energy",
            identifiers={(DOMAIN, self._facility_id)},
            manufacturer="Greenely",
            model="Electricity Facility",
            configuration_url="https://www.greenely.com",
            entry_type=DeviceEntryType.SERVICE,
        )

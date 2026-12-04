"""Base entity definitions for the Greenely Energy integration."""

from __future__ import annotations

from typing import Any, TypeVar

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .const import DOMAIN

_CoordinatorT = TypeVar("_CoordinatorT", bound=DataUpdateCoordinator[Any])


class GreenelyEntity(CoordinatorEntity[_CoordinatorT]):
    """Base entity for Greenely Energy sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: _CoordinatorT,
        facility_id: str,
        key: str,
    ) -> None:
        """Initialize shared Greenely device metadata and entity identifiers."""
        super().__init__(coordinator)
        self._facility_id = str(facility_id)
        self._attr_unique_id = f"{self._facility_id}_{key}"
        self._attr_device_info = DeviceInfo(
            name="Greenely Energy",
            identifiers={(DOMAIN, self._facility_id)},
            manufacturer="Greenely",
            entry_type=DeviceEntryType.SERVICE,
        )

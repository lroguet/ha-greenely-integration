"""The Greenely integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .api import GreenelyApi
from .const import (
    DEFAULT_STATISTICS_BACKFILL_DAYS,
    GREENELY_DAILY_PRODUCED_ELECTRICITY,
    GREENELY_ELECTRICITY_PRODUCTION,
    GREENELY_ENERGY_STATISTICS,
    GREENELY_FACILITY_ID,
    GREENELY_STATISTICS_BACKFILL_DAYS,
)
from .services import async_setup_services
from .statistics import GreenelyStatisticsCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]


type GreenelyConfigEntry = ConfigEntry[GreenelyData]


@dataclass
class GreenelyData:
    """Runtime data definition."""

    api: GreenelyApi
    facility_id: str
    statistics_coordinator: GreenelyStatisticsCoordinator | None = None


async def async_setup_entry(hass: HomeAssistant, entry: GreenelyConfigEntry) -> bool:
    """Set up Greenely from a config entry."""
    email = entry.data[CONF_EMAIL]
    password = entry.data[CONF_PASSWORD]

    api = GreenelyApi(email, password)

    configured_facility_id = (
        entry.options.get(GREENELY_FACILITY_ID)
        or entry.data.get(GREENELY_FACILITY_ID)
    )
    if configured_facility_id:
        api.set_facility_id(configured_facility_id)

    if not await hass.async_add_executor_job(api.check_auth):
        raise ConfigEntryNotReady("Unable to authenticate with Greenely API")

    if configured_facility_id:
        facility_id = str(configured_facility_id)
    else:
        fetched_facility_id = await hass.async_add_executor_job(api.get_facility_id)
        if not fetched_facility_id:
            raise ConfigEntryNotReady("Unable to fetch Greenely facility ID")
        facility_id = str(fetched_facility_id)

    api.set_facility_id(facility_id)

    include_production = entry.options.get(
        GREENELY_ELECTRICITY_PRODUCTION,
        entry.options.get(GREENELY_DAILY_PRODUCED_ELECTRICITY, False),
    )

    statistics_coordinator: GreenelyStatisticsCoordinator | None = None
    if entry.options.get(GREENELY_ENERGY_STATISTICS, True):
        statistics_coordinator = GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id=facility_id,
            backfill_days=entry.options.get(
                GREENELY_STATISTICS_BACKFILL_DAYS,
                DEFAULT_STATISTICS_BACKFILL_DAYS,
            ),
            include_production=include_production,
            config_entry=entry,
        )
        # Keep a lightweight listener registered so DataUpdateCoordinator keeps
        # its periodic hourly refresh timer active even if sensors are disabled.
        entry.async_on_unload(statistics_coordinator.async_add_listener(lambda: None))
        await statistics_coordinator.async_refresh()

    entry.runtime_data = GreenelyData(
        api=api,
        facility_id=facility_id,
        statistics_coordinator=statistics_coordinator,
    )
    entry.async_on_unload(entry.add_update_listener(async_update_options))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_setup_services(hass)
    return True


async def async_update_options(
    hass: HomeAssistant, entry: GreenelyConfigEntry
) -> None:
    """Reload entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: GreenelyConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if (
        unload_ok
        and getattr(entry, "runtime_data", None) is not None
        and entry.runtime_data.statistics_coordinator is not None
    ):
        await entry.runtime_data.statistics_coordinator.async_shutdown()
    return unload_ok

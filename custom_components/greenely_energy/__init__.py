"""The Greenely Energy integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import GreenelyApi, GreenelyAuthError, GreenelyConnectionError
from .const import (
    DEFAULT_STATISTICS_BACKFILL_DAYS,
    DOMAIN,
    GREENELY_ENERGY_STATISTICS,
    GREENELY_FACILITY_ID,
    GREENELY_PRICES,
    GREENELY_STATISTICS_BACKFILL_DAYS,
)
from .coordinator import GreenelyPricesCoordinator, GreenelyStatisticsCoordinator
from .services import async_setup_services

PLATFORMS: list[Platform] = [Platform.SENSOR]


type GreenelyConfigEntry = ConfigEntry[GreenelyData]


@dataclass
class GreenelyData:
    """Runtime data definition."""

    api: GreenelyApi
    facility_id: str
    statistics_coordinator: GreenelyStatisticsCoordinator | None = None
    prices_coordinator: GreenelyPricesCoordinator | None = None


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Greenely Energy integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GreenelyConfigEntry) -> bool:
    """Set up Greenely from a config entry."""
    email = entry.data[CONF_EMAIL]
    password = entry.data[CONF_PASSWORD]

    api = GreenelyApi(email, password)

    configured_facility_id = entry.data.get(GREENELY_FACILITY_ID)
    if configured_facility_id is None:
        configured_facility_id = entry.options.get(GREENELY_FACILITY_ID)
    has_configured_facility = (
        configured_facility_id is not None and bool(str(configured_facility_id).strip())
    )
    if has_configured_facility:
        api.set_facility_id(configured_facility_id)

    try:
        await hass.async_add_executor_job(api.ensure_auth)
        if has_configured_facility:
            facility_id = str(configured_facility_id).strip()
        else:
            fetched_facility_id = await hass.async_add_executor_job(
                api.get_facility_id
            )
            if not fetched_facility_id:
                raise ConfigEntryNotReady("Unable to fetch Greenely facility ID")
            facility_id = str(fetched_facility_id)
    except GreenelyAuthError as err:
        raise ConfigEntryAuthFailed(
            "Invalid Greenely credentials; please reauthenticate"
        ) from err
    except GreenelyConnectionError as err:
        raise ConfigEntryNotReady(
            f"Unable to connect to Greenely API: {err}"
        ) from err

    api.set_facility_id(facility_id)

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
            config_entry=entry,
        )
        await statistics_coordinator.async_config_entry_first_refresh()

    prices_coordinator: GreenelyPricesCoordinator | None = None
    if entry.options.get(GREENELY_PRICES, entry.data.get(GREENELY_PRICES, True)):
        prices_coordinator = GreenelyPricesCoordinator(
            hass=hass,
            api=api,
            facility_id=facility_id,
            config_entry=entry,
        )
        try:
            await prices_coordinator.async_config_entry_first_refresh()
        except Exception:
            if statistics_coordinator is not None:
                await statistics_coordinator.async_shutdown()
            raise

    if statistics_coordinator is not None:
        # Keep a lightweight listener registered so DataUpdateCoordinator keeps
        # its periodic hourly refresh timer active even if sensors are disabled.
        entry.async_on_unload(statistics_coordinator.async_add_listener(lambda: None))
    if prices_coordinator is not None:
        # Keep prices polling active for greenely_energy.get_prices even when
        # all price sensors are disabled in the entity registry.
        entry.async_on_unload(prices_coordinator.async_add_listener(lambda: None))
        entry.async_on_unload(
            prices_coordinator.async_register_price_boundary_listener()
        )

    entry.runtime_data = GreenelyData(
        api=api,
        facility_id=facility_id,
        statistics_coordinator=statistics_coordinator,
        prices_coordinator=prices_coordinator,
    )
    entry.async_on_unload(entry.add_update_listener(async_update_options))

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        if statistics_coordinator is not None:
            await statistics_coordinator.async_shutdown()
        if prices_coordinator is not None:
            await prices_coordinator.async_shutdown()
        raise
    return True


async def async_update_options(
    hass: HomeAssistant, entry: GreenelyConfigEntry
) -> None:
    """Reload entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: GreenelyConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and getattr(entry, "runtime_data", None) is not None:
        if entry.runtime_data.statistics_coordinator is not None:
            await entry.runtime_data.statistics_coordinator.async_shutdown()
        if entry.runtime_data.prices_coordinator is not None:
            await entry.runtime_data.prices_coordinator.async_shutdown()
    return unload_ok

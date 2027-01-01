"""The Greenely Energy integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import tzinfo
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .api import (
    GreenelyApi,
    GreenelyAuthError,
    GreenelyConnectionError,
    _is_valid_facility_id,
)
from .const import (
    DEFAULT_STATISTICS_BACKFILL_DAYS,
    DOMAIN,
    GREENELY_ENERGY_STATISTICS,
    GREENELY_FACILITY_ID,
    GREENELY_FACILITY_TIMEZONE,
    GREENELY_PRICES,
    GREENELY_STATISTICS_BACKFILL_DAYS,
    PRICES_SENSOR_KEYS,
    STATISTICS_SENSOR_KEYS,
)
from .coordinator import GreenelyPricesCoordinator, GreenelyStatisticsCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


type GreenelyConfigEntry = ConfigEntry[GreenelyData]


@dataclass
class GreenelyData:
    """Runtime data definition."""

    api: GreenelyApi
    facility_id: str
    facility_timezone: str | None = None
    statistics_coordinator: GreenelyStatisticsCoordinator | None = None
    prices_coordinator: GreenelyPricesCoordinator | None = None


def _select_facility_id(facilities: list[dict[str, Any]] | None) -> str | None:
    """Select the primary (or first valid) facility ID from a Greenely facilities list."""
    if not facilities:
        return None
    valid_facilities = [
        facility
        for facility in facilities
        if isinstance(facility, dict) and _is_valid_facility_id(facility.get("id"))
    ]
    if not valid_facilities:
        return None
    primary = next(
        (f for f in valid_facilities if f.get("is_primary") is True),
        valid_facilities[0],
    )
    return str(primary["id"]).strip()


async def _async_resolve_facility_timezone(
    hass: HomeAssistant,
    entry: GreenelyConfigEntry,
    api: GreenelyApi,
    facility_id: str,
    *,
    facilities: list[dict[str, Any]] | None = None,
) -> tuple[tzinfo, str | None]:
    """Resolve the facility timezone from entry data or Greenely API, with HA fallback."""
    configured_tz = entry.data.get(GREENELY_FACILITY_TIMEZONE)
    if isinstance(configured_tz, str) and configured_tz.strip():
        tz_name = configured_tz.strip()
        resolved_tz = await dt_util.async_get_time_zone(tz_name)
        if resolved_tz is not None:
            return resolved_tz, tz_name
        _LOGGER.warning(
            "Invalid Greenely facility timezone %r for facility %s; falling back to Home Assistant timezone",
            tz_name,
            facility_id,
        )
        return dt_util.get_default_time_zone(), None

    if facilities is None:
        try:
            facilities = await api.async_get_facility_ids()
        except GreenelyConnectionError as err:
            _LOGGER.debug(
                "Unable to look up timezone for Greenely facility %s (%s); using Home Assistant timezone",
                facility_id,
                err,
            )
            return dt_util.get_default_time_zone(), None

    if facilities:
        for facility in facilities:
            if (
                isinstance(facility, dict)
                and str(facility.get("id", "")).strip() == facility_id
            ):
                raw_tz = facility.get("timezone")
                if isinstance(raw_tz, str) and raw_tz.strip():
                    tz_name = raw_tz.strip()
                    resolved_tz = await dt_util.async_get_time_zone(tz_name)
                    if resolved_tz is not None:
                        hass.config_entries.async_update_entry(
                            entry,
                            data={**entry.data, GREENELY_FACILITY_TIMEZONE: tz_name},
                        )
                        return resolved_tz, tz_name
                    _LOGGER.warning(
                        "Invalid Greenely API timezone %r for facility %s; falling back to Home Assistant timezone",
                        tz_name,
                        facility_id,
                    )
                break

    return dt_util.get_default_time_zone(), None


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _async_cleanup_disabled_entities(
    hass: HomeAssistant,
    entry: GreenelyConfigEntry,
    facility_id: str,
    *,
    statistics_enabled: bool,
    prices_enabled: bool,
) -> None:
    """Remove orphaned entity registry entries for disabled feature groups."""
    disabled_unique_ids: set[str] = set()
    if not statistics_enabled:
        disabled_unique_ids.update(
            f"{facility_id}_{key}" for key in STATISTICS_SENSOR_KEYS
        )
    if not prices_enabled:
        disabled_unique_ids.update(
            f"{facility_id}_{key}" for key in PRICES_SENSOR_KEYS
        )
    if not disabled_unique_ids:
        return

    entity_registry = er.async_get(hass)
    for entity_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if entity_entry.unique_id in disabled_unique_ids:
            entity_registry.async_remove(entity_entry.entity_id)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Greenely Energy integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GreenelyConfigEntry) -> bool:
    """Set up Greenely from a config entry."""
    email = entry.data[CONF_EMAIL]
    password = entry.data[CONF_PASSWORD]
    integration = await async_get_integration(hass, DOMAIN)

    api = GreenelyApi(
        email,
        password,
        get_async_client(hass),
        language=getattr(hass.config, "language", None),
        version=(
            str(integration.version) if integration.version is not None else None
        ),
    )

    configured_facility_id = entry.data.get(GREENELY_FACILITY_ID)
    if configured_facility_id is None:
        configured_facility_id = entry.options.get(GREENELY_FACILITY_ID)
    has_configured_facility = (
        configured_facility_id is not None and bool(str(configured_facility_id).strip())
    )
    if has_configured_facility:
        api.set_facility_id(configured_facility_id)

    prefetched_facilities: list[dict[str, Any]] | None = None
    try:
        await api.async_ensure_auth()
        if has_configured_facility:
            facility_id = str(configured_facility_id).strip()
        else:
            prefetched_facilities = await api.async_get_facility_ids()
            fetched_facility_id = _select_facility_id(prefetched_facilities)
            if not fetched_facility_id:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="facility_lookup_failed",
                )
            facility_id = fetched_facility_id
            persisted_facility_id: int | str = (
                int(facility_id)
                if facility_id.isascii() and facility_id.isdigit()
                else facility_id
            )
            update_kwargs: dict[str, Any] = {
                "data": {**entry.data, GREENELY_FACILITY_ID: persisted_facility_id}
            }
            if getattr(entry, "unique_id", None) is None:
                update_kwargs["unique_id"] = facility_id
            hass.config_entries.async_update_entry(entry, **update_kwargs)
    except GreenelyAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed",
        ) from err
    except GreenelyConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    api.set_facility_id(facility_id)

    try:
        facility_tz, facility_timezone = await _async_resolve_facility_timezone(
            hass, entry, api, facility_id, facilities=prefetched_facilities
        )
    except GreenelyAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed",
        ) from err

    statistics_enabled = bool(entry.options.get(GREENELY_ENERGY_STATISTICS, True))
    prices_enabled = bool(
        entry.options.get(GREENELY_PRICES, entry.data.get(GREENELY_PRICES, True))
    )

    statistics_coordinator: GreenelyStatisticsCoordinator | None = None
    if statistics_enabled:
        statistics_coordinator = GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id=facility_id,
            backfill_days=entry.options.get(
                GREENELY_STATISTICS_BACKFILL_DAYS,
                DEFAULT_STATISTICS_BACKFILL_DAYS,
            ),
            config_entry=entry,
            facility_tz=facility_tz,
        )
        await statistics_coordinator.async_config_entry_first_refresh()

    prices_coordinator: GreenelyPricesCoordinator | None = None
    if prices_enabled:
        prices_coordinator = GreenelyPricesCoordinator(
            hass=hass,
            api=api,
            facility_id=facility_id,
            config_entry=entry,
            facility_tz=facility_tz,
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

    _async_cleanup_disabled_entities(
        hass,
        entry,
        facility_id,
        statistics_enabled=statistics_enabled,
        prices_enabled=prices_enabled,
    )

    entry.runtime_data = GreenelyData(
        api=api,
        facility_id=facility_id,
        facility_timezone=facility_timezone,
        statistics_coordinator=statistics_coordinator,
        prices_coordinator=prices_coordinator,
    )

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        if statistics_coordinator is not None:
            await statistics_coordinator.async_shutdown()
        if prices_coordinator is not None:
            await prices_coordinator.async_shutdown()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GreenelyConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = bool(
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    )
    if unload_ok and getattr(entry, "runtime_data", None) is not None:
        if entry.runtime_data.statistics_coordinator is not None:
            await entry.runtime_data.statistics_coordinator.async_shutdown()
        if entry.runtime_data.prices_coordinator is not None:
            await entry.runtime_data.prices_coordinator.async_shutdown()
    return unload_ok

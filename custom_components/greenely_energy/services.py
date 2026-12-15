"""Service actions for the Greenely Energy integration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .prices import GreenelyPricesData, PriceSlot
from .statistics import DEFAULT_CURRENCY

SERVICE_GET_PRICES = "get_prices"

ATTR_CONFIG_ENTRY = "config_entry"
ATTR_RESOLUTION = "resolution"
ATTR_DAY = "day"

RESOLUTION_HOURLY = "hourly"
RESOLUTION_QUARTER_HOURLY = "quarter_hourly"
VALID_RESOLUTIONS: tuple[str, ...] = (
    RESOLUTION_HOURLY,
    RESOLUTION_QUARTER_HOURLY,
)

DAY_PREVIOUS = "previous_day"
DAY_CURRENT = "current_day"
DAY_NEXT = "next_day"
DAY_ALL = "all"
DAY_SEQUENCE: tuple[str, ...] = (DAY_PREVIOUS, DAY_CURRENT, DAY_NEXT)
VALID_DAYS: tuple[str, ...] = (*DAY_SEQUENCE, DAY_ALL)

GET_PRICES_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY): vol.Any(None, str),
        vol.Optional(ATTR_RESOLUTION, default=RESOLUTION_HOURLY): str,
        vol.Optional(ATTR_DAY, default=DAY_ALL): str,
    }
)


def _is_loaded_greenely_entry(entry: Any) -> bool:
    """Return True if entry belongs to Greenely, is loaded, and has runtime data."""
    return (
        entry is not None
        and getattr(entry, "domain", None) == DOMAIN
        and getattr(entry, "state", None) == ConfigEntryState.LOADED
        and getattr(entry, "runtime_data", None) is not None
    )


def _resolve_entry(hass: HomeAssistant, entry_id: str | None) -> Any:
    """Resolve the target loaded Greenely config entry for a service call."""
    normalized_entry_id = entry_id.strip() if isinstance(entry_id, str) else None
    if normalized_entry_id:
        entry = hass.config_entries.async_get_entry(normalized_entry_id)
        if not _is_loaded_greenely_entry(entry):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"entry_id": normalized_entry_id},
            )
        return entry

    loaded_entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if _is_loaded_greenely_entry(entry)
    ]
    if not loaded_entries:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="prices_unavailable",
        )
    price_entries = [
        entry
        for entry in loaded_entries
        if entry.runtime_data.prices_coordinator is not None
    ]
    if not price_entries:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="prices_disabled",
        )
    if len(price_entries) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_ambiguous",
        )
    return price_entries[0]


def _synthesize_slots(
    entries: list[dict[str, Any]],
    duration: timedelta,
    local_tz: tzinfo,
) -> list[PriceSlot]:
    """Build PriceSlot objects from dict schedule entries when slots are absent."""
    slots: list[PriceSlot] = []
    seen_utc: set[int] = set()
    for entry in entries:
        naive = datetime.strptime(
            f"{entry['date']} {entry['time']}", "%Y-%m-%d %H:%M"
        )
        t0 = naive.replace(tzinfo=local_tz, fold=0)
        t1 = naive.replace(tzinfo=local_tz, fold=1)
        t0_utc = t0.astimezone(UTC)
        if t0.utcoffset() != t1.utcoffset() and int(t0_utc.timestamp()) in seen_utc:
            start_local = t1
            start_utc = t1.astimezone(UTC)
        else:
            start_local = t0
            start_utc = t0_utc
        seen_utc.add(int(start_utc.timestamp()))
        end_local = (start_utc + duration).astimezone(local_tz)
        slots.append(
            PriceSlot(
                start=start_local,
                end=end_local,
                price=entry["price"],
                level=entry.get("level"),
            )
        )
    return slots


def _collect_slots(
    data: GreenelyPricesData,
    resolution: str,
    day: str,
    local_tz: tzinfo,
) -> list[PriceSlot]:
    """Return ordered PriceSlots for the requested resolution and day filter."""
    if resolution == RESOLUTION_HOURLY:
        slots_by_day = {
            DAY_PREVIOUS: data.hourly_slots_previous_day,
            DAY_CURRENT: data.hourly_slots_current_day,
            DAY_NEXT: data.hourly_slots_next_day,
        }
        dicts_by_day = {
            DAY_PREVIOUS: data.previous_day,
            DAY_CURRENT: data.current_day,
            DAY_NEXT: data.next_day,
        }
        duration = timedelta(hours=1)
    else:
        slots_by_day = {
            DAY_PREVIOUS: data.quarter_hourly_slots_previous_day,
            DAY_CURRENT: data.quarter_hourly_slots_current_day,
            DAY_NEXT: data.quarter_hourly_slots_next_day,
        }
        dicts_by_day = {
            DAY_PREVIOUS: data.quarter_hourly_previous_day,
            DAY_CURRENT: data.quarter_hourly_current_day,
            DAY_NEXT: data.quarter_hourly_next_day,
        }
        duration = timedelta(minutes=15)

    day_keys = DAY_SEQUENCE if day == DAY_ALL else (day,)
    collected: list[PriceSlot] = []
    for day_key in day_keys:
        day_slots = slots_by_day[day_key]
        if day_slots:
            collected.extend(day_slots)
        else:
            collected.extend(
                _synthesize_slots(dicts_by_day[day_key], duration, local_tz)
            )
    return collected


def async_setup_services(hass: HomeAssistant) -> None:
    """Register Greenely Energy service actions."""
    if hass.services.has_service(DOMAIN, SERVICE_GET_PRICES):
        return

    async def _async_handle_get_prices(call: ServiceCall) -> ServiceResponse:
        resolution = call.data.get(ATTR_RESOLUTION, RESOLUTION_HOURLY)
        if resolution not in VALID_RESOLUTIONS:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_resolution",
                translation_placeholders={"resolution": str(resolution)},
            )

        day = call.data.get(ATTR_DAY, DAY_ALL)
        if day not in VALID_DAYS:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_day",
                translation_placeholders={"day": str(day)},
            )

        entry = _resolve_entry(hass, call.data.get(ATTR_CONFIG_ENTRY))
        coordinator = entry.runtime_data.prices_coordinator
        if coordinator is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="prices_disabled",
            )
        if coordinator.data is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="prices_unavailable",
            )

        local_tz = dt_util.get_default_time_zone()
        currency = getattr(getattr(hass, "config", None), "currency", None) or DEFAULT_CURRENCY
        slots = _collect_slots(coordinator.data, resolution, day, local_tz)

        return {
            "currency": currency,
            "unit": f"{currency}/kWh",
            "resolution": resolution,
            "prices": [
                {
                    "start": slot.start.isoformat(),
                    "end": slot.end.isoformat(),
                    "price": slot.price,
                    "level": slot.level,
                }
                for slot in slots
            ],
        }

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_PRICES,
        _async_handle_get_prices,
        schema=GET_PRICES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

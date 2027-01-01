"""Diagnostics support for the Greenely Energy integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from . import GreenelyConfigEntry
from .const import GREENELY_FACILITY_ID

TO_REDACT = {
    CONF_EMAIL,
    CONF_PASSWORD,
    GREENELY_FACILITY_ID,
    "title",
    "unique_id",
    "jwt",
    "Authorization",
    "authorization",
    "street",
    "zip_code",
    "city",
    "address",
    "latitude",
    "longitude",
    "user_id",
    "account_id",
    "metering_id",
    "metering_point_id",
    "ean",
    "token",
    "access_token",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: GreenelyConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a Greenely Energy config entry."""
    runtime = entry.runtime_data

    statistics_summary = (
        runtime.statistics_coordinator.diagnostics_summary()
        if runtime.statistics_coordinator is not None
        else {"enabled": False}
    )
    prices_summary = (
        runtime.prices_coordinator.diagnostics_summary()
        if runtime.prices_coordinator is not None
        else {"enabled": False}
    )

    result: dict[str, Any] = async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "facility_id": runtime.facility_id,
            "facility_timezone": getattr(runtime, "facility_timezone", None),
            "statistics_coordinator": statistics_summary,
            "prices_coordinator": prices_summary,
        },
        TO_REDACT,
    )
    return result

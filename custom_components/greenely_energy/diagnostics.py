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
    "jwt",
    "Authorization",
    "street",
    "zip_code",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: GreenelyConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a Greenely Energy config entry."""
    runtime = entry.runtime_data

    stats_coord = runtime.statistics_coordinator
    if stats_coord is None:
        statistics_summary: dict[str, Any] = {"enabled": False}
    else:
        stats_data = stats_coord.data
        statistics_summary = {
            "enabled": True,
            "last_update_success": stats_coord.last_update_success,
            "update_interval_seconds": (
                stats_coord.update_interval.total_seconds()
                if stats_coord.update_interval is not None
                else None
            ),
            "backfill_days": stats_coord._backfill_days,
            "poll_jitter_seconds": stats_coord._poll_jitter_seconds,
            "cost_sync_unavailable": stats_coord._cost_outage.is_unavailable,
            "yesterday_date": (
                stats_data.yesterday_date.isoformat()
                if stats_data is not None and stats_data.yesterday_date is not None
                else None
            ),
            "yesterday_usage_kwh": (
                stats_data.yesterday_usage_kwh if stats_data is not None else None
            ),
        }

    prices_coord = runtime.prices_coordinator
    if prices_coord is None:
        prices_summary: dict[str, Any] = {"enabled": False}
    else:
        prices_data = prices_coord.data
        prices_summary = {
            "enabled": True,
            "last_update_success": prices_coord.last_update_success,
            "update_interval_seconds": (
                prices_coord.update_interval.total_seconds()
                if prices_coord.update_interval is not None
                else None
            ),
            "spot_fetch_unavailable": prices_coord._spot_outage.is_unavailable,
            "monthly_cost_unavailable": prices_coord._monthly_cost_outage.is_unavailable,
            "last_spot_price_date": (
                prices_coord._last_spot_price_date.isoformat()
                if prices_coord._last_spot_price_date is not None
                else None
            ),
            "current_price": (
                prices_data.current_price if prices_data is not None else None
            ),
            "price_level": (
                prices_data.price_level if prices_data is not None else None
            ),
            "current_day_count": (
                len(prices_data.current_day) if prices_data is not None else 0
            ),
            "next_day_count": (
                len(prices_data.next_day) if prices_data is not None else 0
            ),
            "previous_day_count": (
                len(prices_data.previous_day) if prices_data is not None else 0
            ),
            "quarter_hourly_current_day_count": (
                len(prices_data.quarter_hourly_current_day)
                if prices_data is not None
                else 0
            ),
            "quarter_hourly_next_day_count": (
                len(prices_data.quarter_hourly_next_day)
                if prices_data is not None
                else 0
            ),
        }

    return async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "facility_id": runtime.facility_id,
            "statistics_coordinator": statistics_summary,
            "prices_coordinator": prices_summary,
        },
        TO_REDACT,
    )

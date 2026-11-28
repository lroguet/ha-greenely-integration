"""Long-Term Statistics support for the Greenely integration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, tzinfo
import logging
import re
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

try:
    from homeassistant.components.recorder.models import StatisticMeanType
except ImportError:  # pragma: no cover - Home Assistant < 2025.6
    StatisticMeanType = None  # type: ignore[assignment,misc]

try:
    from homeassistant.util.unit_conversion import EnergyConverter

    ENERGY_UNIT_CLASS: str = EnergyConverter.UNIT_CLASS
except ImportError:  # pragma: no cover - fallback for older Home Assistant
    ENERGY_UNIT_CLASS = "energy"

from .api import GreenelyApi
from .const import DEFAULT_STATISTICS_BACKFILL_DAYS, DOMAIN

_LOGGER = logging.getLogger(__name__)

STATISTICS_UPDATE_INTERVAL = timedelta(hours=1)
MAX_FETCH_CHUNK_DAYS = 90
CONSUMPTION_STATISTIC_SUFFIX = "electricity_consumption"
PRODUCTION_STATISTIC_SUFFIX = "electricity_production"


def sanitize_facility_id(facility_id: str | int) -> str:
    """Convert a facility ID into a valid Home Assistant statistic object ID prefix."""
    cleaned = re.sub(r"[^a-z0-9_]+", "_", str(facility_id).strip().lower()).strip("_")
    return cleaned or "primary"


def make_statistic_id(facility_id: str | int, suffix: str) -> str:
    """Build an external statistic ID in '<domain>:<object_id>' format."""
    return f"{DOMAIN}:{sanitize_facility_id(facility_id)}_{suffix}"


def build_energy_metadata(statistic_id: str, name: str) -> StatisticMetaData:
    """Build modern (and backward-compatible) StatisticMetaData for kWh sums."""
    if StatisticMeanType is not None:
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=name,
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_class=ENERGY_UNIT_CLASS,
            unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        )
    return StatisticMetaData(  # type: ignore[typeddict-unknown-key,typeddict-item]
        has_mean=False,
        has_sum=True,
        name=name,
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )


def _parse_epoch_value(raw: Any) -> datetime | None:
    """Parse a Unix epoch timestamp (seconds or milliseconds) into a UTC datetime."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
    elif isinstance(raw, str) and raw.isdigit():
        ts = float(int(raw))
    else:
        return None

    if ts >= 1_000_000_000_000:
        ts /= 1000.0
    if ts < 1_000_000_000:
        return None
    return datetime.fromtimestamp(ts, tz=UTC)


def _parse_aware_iso(raw: Any) -> datetime | None:
    """Parse an ISO-8601 datetime string that explicitly carries a timezone offset."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_naive_localtime(raw: Any) -> datetime | None:
    """Parse Greenely's naive localtime string into a naive datetime."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_hourly_entries(
    response: dict[str, Any] | list[dict[str, Any]] | None,
    value_key: str,
    local_tz: tzinfo,
) -> list[tuple[datetime, float]]:
    """Parse Greenely hourly API data into sorted, deduplicated (utc_start, kwh) pairs.

    Handles both unambiguous UTC keys/fields and naive localtime strings (including
    European DST spring-forward gaps and fall-back repeated hours). Skips incomplete
    or null hours so unfinalized intervals are picked up on a later poll.
    """
    if not response:
        return []

    if isinstance(response, dict):
        items: list[tuple[Any, Any]] = list(response.items())
    elif isinstance(response, list):
        items = [(None, entry) for entry in response]
    else:
        return []

    by_utc: dict[datetime, float] = {}
    prev_ts: int | None = None

    for key, item in items:
        if not isinstance(item, dict):
            continue

        # Resolve timestamp first (even for null/incomplete rows) so DST fall-back
        # duplicate detection tracks consecutive local hours accurately.
        dt_utc = (
            _parse_epoch_value(key)
            or _parse_epoch_value(item.get("timestamp"))
            or _parse_aware_iso(item.get("utc"))
            or _parse_aware_iso(key)
        )

        if dt_utc is None:
            naive_local = _parse_naive_localtime(item.get("localtime"))
            if naive_local is None:
                continue
            aware_local = naive_local.replace(tzinfo=local_tz)
            ts = int(aware_local.timestamp())
            if prev_ts is not None and ts <= prev_ts:
                ts = prev_ts + 3600
            dt_utc = datetime.fromtimestamp(ts, tz=UTC)

        ts = int(dt_utc.timestamp())
        prev_ts = ts

        if dt_utc.minute != 0 or dt_utc.second != 0 or dt_utc.microsecond != 0:
            _LOGGER.debug("Skipping non-hourly timestamp from Greenely: %s", dt_utc)
            continue

        if item.get("is_complete") is False:
            continue

        raw_value = item.get(value_key)
        if raw_value is None or isinstance(raw_value, bool):
            continue

        try:
            kwh = float(raw_value) / 1000.0
        except (TypeError, ValueError):
            continue

        if kwh < 0:
            _LOGGER.debug("Skipping negative Greenely %s value: %s", value_key, kwh)
            continue

        by_utc[dt_utc] = kwh

    return sorted(by_utc.items(), key=lambda pair: pair[0])


def build_statistic_data(
    entries: list[tuple[datetime, float]],
    last_start_ts: int | None,
    last_sum: float,
) -> list[StatisticData]:
    """Convert hourly (utc_start, kwh) entries into monotonic StatisticData rows."""
    if last_start_ts is not None:
        new_entries = [
            (dt_utc, kwh)
            for dt_utc, kwh in entries
            if int(dt_utc.timestamp()) > last_start_ts
        ]
    else:
        new_entries = list(entries)

    if not new_entries:
        return []

    stats: list[StatisticData] = []
    if last_start_ts is None:
        running_sum = 0.0
        first_dt = new_entries[0][0]
        stats.append(
            StatisticData(
                start=first_dt - timedelta(hours=1),
                state=0.0,
                sum=0.0,
            )
        )
    else:
        running_sum = float(last_sum)

    for dt_utc, kwh in new_entries:
        running_sum = round(running_sum + kwh, 6)
        stats.append(
            StatisticData(
                start=dt_utc,
                state=running_sum,
                sum=running_sum,
            )
        )

    return stats


def _extract_last_stat(
    last_stats: dict[str, list[dict[str, Any]]],
    statistic_id: str,
) -> tuple[int | None, float]:
    """Extract (last_start_ts, last_sum) from get_last_statistics output."""
    rows = last_stats.get(statistic_id)
    if not rows:
        return None, 0.0

    row = rows[0]
    raw_start = row.get("start")
    if isinstance(raw_start, datetime):
        last_start_ts: int | None = int(raw_start.timestamp())
    elif isinstance(raw_start, (int, float)):
        last_start_ts = int(raw_start)
    else:
        last_start_ts = None

    raw_sum = row.get("sum")
    last_sum = float(raw_sum) if isinstance(raw_sum, (int, float)) else 0.0
    return last_start_ts, last_sum


class GreenelyStatisticsCoordinator(DataUpdateCoordinator[None]):
    """Coordinator that imports Greenely hourly energy data into HA Long-Term Statistics."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: GreenelyApi,
        facility_id: str,
        backfill_days: int = DEFAULT_STATISTICS_BACKFILL_DAYS,
        include_production: bool = False,
        config_entry: Any = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{facility_id}_statistics",
            update_interval=STATISTICS_UPDATE_INTERVAL,
        )
        self._api = api
        self._facility_id = str(facility_id)
        self._backfill_days = max(1, int(backfill_days))
        self._include_production = include_production

    async def _async_update_data(self) -> None:
        """Fetch new hourly usage (and optional solar production) and push external stats."""
        if not await self.hass.async_add_executor_job(self._api.check_auth):
            raise UpdateFailed("Unable to authenticate with Greenely API")

        await self._async_sync_series(
            statistic_id=make_statistic_id(
                self._facility_id, CONSUMPTION_STATISTIC_SUFFIX
            ),
            name=f"Greenely {self._facility_id} Electricity Consumption",
            fetch_fn=self._api.get_usage,
            value_key="usage",
        )

        if self._include_production:
            await self._async_sync_series(
                statistic_id=make_statistic_id(
                    self._facility_id, PRODUCTION_STATISTIC_SUFFIX
                ),
                name=f"Greenely {self._facility_id} Electricity Production",
                fetch_fn=self._api.get_produced_electricity,
                value_key="value",
            )

    async def _async_sync_series(
        self,
        statistic_id: str,
        name: str,
        fetch_fn: Callable[[date, date, bool], dict[str, Any] | None],
        value_key: str,
    ) -> None:
        """Synchronize a single hourly kWh series into HA external Long-Term Statistics."""
        last_stats = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics,
            self.hass,
            1,
            statistic_id,
            True,
            {"sum"},
        )
        last_start_ts, last_sum = _extract_last_stat(last_stats, statistic_id)

        local_tz = dt_util.get_default_time_zone()
        local_today_midnight = dt_util.now(local_tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end_date = local_today_midnight.date()

        if last_start_ts is None:
            start_date = end_date - timedelta(days=self._backfill_days)
            _LOGGER.info(
                "Backfilling %s days of Greenely statistics for %s (%s -> %s)",
                self._backfill_days,
                statistic_id,
                start_date,
                end_date,
            )
        else:
            next_expected_utc = datetime.fromtimestamp(
                last_start_ts, tz=UTC
            ) + timedelta(hours=1)
            if next_expected_utc >= local_today_midnight.astimezone(UTC):
                _LOGGER.debug(
                    "Greenely statistics for %s are already up to date through yesterday",
                    statistic_id,
                )
                return
            last_local_date = datetime.fromtimestamp(last_start_ts, tz=local_tz).date()
            start_date = last_local_date - timedelta(days=1)

        entries = await self._async_fetch_chunked_hourly(
            fetch_fn=fetch_fn,
            start_date=start_date,
            end_date=end_date,
            value_key=value_key,
            local_tz=local_tz,
        )

        stats = build_statistic_data(entries, last_start_ts, last_sum)
        if not stats:
            _LOGGER.debug("No new finalized hourly entries found for %s", statistic_id)
            return

        metadata = build_energy_metadata(statistic_id, name)
        async_add_external_statistics(self.hass, metadata, stats)
        _LOGGER.debug(
            "Imported %s hourly statistics entries for %s (latest sum: %.3f kWh)",
            len(stats),
            statistic_id,
            stats[-1]["sum"],
        )

    async def _async_fetch_chunked_hourly(
        self,
        fetch_fn: Callable[[date, date, bool], dict[str, Any] | None],
        start_date: date,
        end_date: date,
        value_key: str,
        local_tz: tzinfo,
    ) -> list[tuple[datetime, float]]:
        """Fetch hourly data in bounded date chunks and merge chronologically."""
        merged: dict[datetime, float] = {}
        chunk_start = start_date

        while chunk_start < end_date:
            chunk_end = min(chunk_start + timedelta(days=MAX_FETCH_CHUNK_DAYS), end_date)
            response = await self.hass.async_add_executor_job(
                fetch_fn, chunk_start, chunk_end, True
            )
            if response is None:
                raise UpdateFailed(
                    f"Failed to fetch Greenely hourly data for {chunk_start} -> {chunk_end}"
                )
            for dt_utc, kwh in parse_hourly_entries(response, value_key, local_tz):
                merged[dt_utc] = kwh
            chunk_start = chunk_end

        return sorted(merged.items(), key=lambda pair: pair[0])

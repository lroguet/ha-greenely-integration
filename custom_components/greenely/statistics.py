"""Long-Term Statistics support for the Greenely integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
import logging
import re
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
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
COST_STATISTIC_SUFFIX = "electricity_cost"
PRODUCTION_STATISTIC_SUFFIX = "electricity_production"
ENERGY_SCALE_DIVISOR = 1000.0
COST_SCALE_DIVISOR = 100000.0
DEFAULT_CURRENCY = "SEK"


@dataclass
class GreenelyStatisticsData:
    """Summary metrics derived from Greenely hourly statistics."""

    yesterday_usage_kwh: float | None = None
    yesterday_date: date | None = None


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


def build_cost_metadata(
    statistic_id: str, name: str, currency: str = DEFAULT_CURRENCY
) -> StatisticMetaData:
    """Build modern (and backward-compatible) StatisticMetaData for currency cost sums."""
    if StatisticMeanType is not None:
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=name,
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_class=None,
            unit_of_measurement=currency,
        )
    return StatisticMetaData(  # type: ignore[typeddict-unknown-key,typeddict-item]
        has_mean=False,
        has_sum=True,
        name=name,
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_of_measurement=currency,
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
    scale_divisor: float = ENERGY_SCALE_DIVISOR,
    allow_negative: bool = False,
) -> list[tuple[datetime, float]]:
    """Parse Greenely hourly API data into sorted, deduplicated (utc_start, value) pairs.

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
            scaled_value = float(raw_value) / scale_divisor
        except (TypeError, ValueError):
            continue

        if not allow_negative and scaled_value < 0:
            _LOGGER.debug(
                "Skipping negative Greenely %s value: %s", value_key, scaled_value
            )
            continue

        by_utc[dt_utc] = scaled_value

    return sorted(by_utc.items(), key=lambda pair: pair[0])


def build_statistic_data(
    entries: list[tuple[datetime, float]],
    last_start_ts: int | None,
    last_sum: float,
    max_start_utc: datetime | None = None,
) -> list[StatisticData]:
    """Convert hourly (utc_start, delta) entries into cumulative StatisticData rows."""
    new_entries = [
        (dt_utc, delta)
        for dt_utc, delta in entries
        if (last_start_ts is None or int(dt_utc.timestamp()) > last_start_ts)
        and (max_start_utc is None or dt_utc < max_start_utc)
    ]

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

    for dt_utc, delta in new_entries:
        running_sum = round(running_sum + delta, 6)
        stats.append(
            StatisticData(
                start=dt_utc,
                state=running_sum,
                sum=running_sum,
            )
        )

    return stats


def sum_entries_for_local_date(
    entries: list[tuple[datetime, float]],
    target_date: date,
    local_tz: tzinfo,
) -> float | None:
    """Sum hourly kWh entries that fall on target_date in local_tz."""
    matching = [
        val
        for dt_utc, val in entries
        if dt_utc.astimezone(local_tz).date() == target_date
    ]
    if not matching:
        return None
    return round(sum(matching), 3)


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


class GreenelyStatisticsCoordinator(DataUpdateCoordinator[GreenelyStatisticsData]):
    """Coordinator that imports Greenely hourly energy and cost data into HA LTS."""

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

    async def _async_update_data(self) -> GreenelyStatisticsData:
        """Fetch new hourly usage, cost, and optional solar production into HA LTS."""
        if not await self.hass.async_add_executor_job(self._api.check_auth):
            raise UpdateFailed("Unable to authenticate with Greenely API")

        local_tz = dt_util.get_default_time_zone()
        now_local = dt_util.now(local_tz)
        yesterday_local = now_local.date() - timedelta(days=1)

        consumption_id = make_statistic_id(
            self._facility_id, CONSUMPTION_STATISTIC_SUFFIX
        )
        consumption_entries = await self._async_sync_series(
            metadata=build_energy_metadata(
                consumption_id,
                f"Greenely {self._facility_id} Electricity Consumption",
            ),
            fetch_fn=self._api.get_hourly_usage,
            value_key="usage",
            scale_divisor=ENERGY_SCALE_DIVISOR,
            allow_negative=False,
        )

        yesterday_kwh = await self._async_resolve_yesterday_usage(
            consumption_id=consumption_id,
            fetched_entries=consumption_entries,
            yesterday_local=yesterday_local,
            local_tz=local_tz,
        )

        currency = getattr(getattr(self.hass, "config", None), "currency", None)
        cost_id = make_statistic_id(self._facility_id, COST_STATISTIC_SUFFIX)
        try:
            await self._async_sync_series(
                metadata=build_cost_metadata(
                    cost_id,
                    f"Greenely {self._facility_id} Electricity Cost",
                    currency=currency or DEFAULT_CURRENCY,
                ),
                fetch_fn=self._api.get_hourly_cost,
                value_key="cost",
                scale_divisor=COST_SCALE_DIVISOR,
                allow_negative=True,
            )
        except UpdateFailed as err:
            _LOGGER.warning("Skipping Greenely electricity cost statistics: %s", err)

        if self._include_production:
            production_id = make_statistic_id(
                self._facility_id, PRODUCTION_STATISTIC_SUFFIX
            )
            await self._async_sync_series(
                metadata=build_energy_metadata(
                    production_id,
                    f"Greenely {self._facility_id} Electricity Production",
                ),
                fetch_fn=self._api.get_hourly_production,
                value_key="value",
                scale_divisor=ENERGY_SCALE_DIVISOR,
                allow_negative=False,
            )

        return GreenelyStatisticsData(
            yesterday_usage_kwh=yesterday_kwh,
            yesterday_date=yesterday_local,
        )

    async def _async_resolve_yesterday_usage(
        self,
        consumption_id: str,
        fetched_entries: list[tuple[datetime, float]] | None,
        yesterday_local: date,
        local_tz: tzinfo,
    ) -> float | None:
        """Compute yesterday's total kWh from fetched hourly data or recorder LTS."""
        if fetched_entries is not None:
            from_entries = sum_entries_for_local_date(
                fetched_entries, yesterday_local, local_tz
            )
            if from_entries is not None:
                return from_entries

        if (
            self.data is not None
            and self.data.yesterday_date == yesterday_local
            and self.data.yesterday_usage_kwh is not None
        ):
            return self.data.yesterday_usage_kwh

        # Fallback to Home Assistant's recorder DB when API polling was skipped
        # (e.g. right after a restart when today's completed hours are already stored).
        start_local = datetime(
            yesterday_local.year,
            yesterday_local.month,
            yesterday_local.day,
            tzinfo=local_tz,
        )
        end_local = start_local + timedelta(days=1)
        try:
            period_stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                start_local.astimezone(UTC),
                end_local.astimezone(UTC),
                {consumption_id},
                "day",
                None,
                {"change"},
            )
        except Exception as err:  # pragma: no cover - defensive recorder guard
            _LOGGER.debug(
                "Unable to read yesterday usage from recorder for %s: %s",
                consumption_id,
                err,
            )
            return None

        rows = period_stats.get(consumption_id) if period_stats else None
        if not rows:
            return None
        changes = [
            float(row["change"])
            for row in rows
            if isinstance(row.get("change"), (int, float))
        ]
        return round(sum(changes), 3) if changes else None

    async def _async_sync_series(
        self,
        metadata: StatisticMetaData,
        fetch_fn: Callable[[date, date], dict[str, Any] | None],
        value_key: str,
        scale_divisor: float = ENERGY_SCALE_DIVISOR,
        allow_negative: bool = False,
    ) -> list[tuple[datetime, float]] | None:
        """Synchronize a single hourly series into HA external Long-Term Statistics.

        Returns the fetched (utc_start, value) entries, or None if already up to date.
        """
        statistic_id = metadata["statistic_id"]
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
        now_local = dt_util.now(local_tz)
        current_hour_utc = now_local.astimezone(UTC).replace(
            minute=0, second=0, microsecond=0
        )
        local_today = now_local.date()
        # Request through tomorrow (exclusive) so any completed hours Greenely
        # already has for today are included; build_statistic_data enforces
        # dt_utc < current_hour_utc so in-progress/future hours are never written.
        end_date = local_today + timedelta(days=1)

        if last_start_ts is None:
            start_date = local_today - timedelta(days=self._backfill_days)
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
            if next_expected_utc >= current_hour_utc:
                _LOGGER.debug(
                    "Greenely statistics for %s are already up to date through %s",
                    statistic_id,
                    current_hour_utc - timedelta(hours=1),
                )
                return None
            last_local_date = datetime.fromtimestamp(last_start_ts, tz=local_tz).date()
            start_date = last_local_date - timedelta(days=1)

        entries = await self._async_fetch_chunked_hourly(
            fetch_fn=fetch_fn,
            start_date=start_date,
            end_date=end_date,
            value_key=value_key,
            local_tz=local_tz,
            scale_divisor=scale_divisor,
            allow_negative=allow_negative,
        )

        stats = build_statistic_data(
            entries, last_start_ts, last_sum, max_start_utc=current_hour_utc
        )
        if not stats:
            _LOGGER.debug("No new finalized hourly entries found for %s", statistic_id)
            return entries

        async_add_external_statistics(self.hass, metadata, stats)
        _LOGGER.debug(
            "Imported %s hourly statistics entries for %s (latest sum: %.3f %s)",
            len(stats),
            statistic_id,
            stats[-1]["sum"],
            metadata.get("unit_of_measurement", ""),
        )
        return entries

    async def _async_fetch_chunked_hourly(
        self,
        fetch_fn: Callable[[date, date], dict[str, Any] | None],
        start_date: date,
        end_date: date,
        value_key: str,
        local_tz: tzinfo,
        scale_divisor: float = ENERGY_SCALE_DIVISOR,
        allow_negative: bool = False,
    ) -> list[tuple[datetime, float]]:
        """Fetch hourly data in bounded date chunks and merge chronologically."""
        merged: dict[datetime, float] = {}
        chunk_start = start_date

        while chunk_start < end_date:
            chunk_end = min(chunk_start + timedelta(days=MAX_FETCH_CHUNK_DAYS), end_date)
            response = await self.hass.async_add_executor_job(
                fetch_fn, chunk_start, chunk_end
            )
            if response is None:
                raise UpdateFailed(
                    f"Failed to fetch Greenely hourly data for {chunk_start} -> {chunk_end}"
                )
            for dt_utc, val in parse_hourly_entries(
                response,
                value_key,
                local_tz,
                scale_divisor=scale_divisor,
                allow_negative=allow_negative,
            ):
                merged[dt_utc] = val
            chunk_start = chunk_end

        return sorted(merged.items(), key=lambda pair: pair[0])

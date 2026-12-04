"""Long-Term Statistics parsing and metadata helpers for the Greenely integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
import logging
import re
from typing import Any

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STATISTICS_UPDATE_INTERVAL = timedelta(hours=1)
MAX_FETCH_CHUNK_DAYS = 90
CONSUMPTION_STATISTIC_SUFFIX = "electricity_consumption"
COST_STATISTIC_SUFFIX = "electricity_cost"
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
    """Build StatisticMetaData for cumulative kWh energy statistics."""
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=name,
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_class=EnergyConverter.UNIT_CLASS,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )


def build_cost_metadata(
    statistic_id: str, name: str, currency: str = DEFAULT_CURRENCY
) -> StatisticMetaData:
    """Build StatisticMetaData for cumulative currency cost statistics."""
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=name,
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_class=None,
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

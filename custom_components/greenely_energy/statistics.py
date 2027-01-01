"""Long-Term Statistics parsing and metadata helpers for the Greenely integration."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
import hashlib
import itertools
import logging
import math
import re
from typing import Any

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    COST_SCALE_DIVISOR as COST_SCALE_DIVISOR,
    DEFAULT_CURRENCY as DEFAULT_CURRENCY,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STATISTICS_UPDATE_INTERVAL = timedelta(hours=1)
STATISTICS_POLL_MINUTE = 15
STATISTICS_RETRY_MINUTE = 35
STATISTICS_JITTER_MAX_SECONDS = 120
MIN_STATISTICS_POLL_GAP = timedelta(minutes=5)
MAX_FETCH_CHUNK_DAYS = 90
RECONCILE_LOOKBACK_DAYS = 7
STATISTIC_VALUE_TOLERANCE = 5e-6
CONSUMPTION_STATISTIC_SUFFIX = "electricity_consumption"
COST_STATISTIC_SUFFIX = "electricity_cost"
ENERGY_SCALE_DIVISOR = 1000.0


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
    elif isinstance(raw, str) and raw.isascii() and raw.isdigit():
        ts = float(int(raw))
    else:
        return None

    if not math.isfinite(ts):
        return None
    if ts >= 1_000_000_000_000:
        ts /= 1000.0
    if ts < 1_000_000_000:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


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


def _parse_naive_localtime(
    raw: Any, local_tz: tzinfo | None = None
) -> datetime | None:
    """Parse Greenely's naive localtime string, attaching local_tz when provided."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=local_tz, fold=0)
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
    seen_naive_utc: set[int] = set()

    for key, item in items:
        if not isinstance(item, dict):
            continue

        # Resolve timestamp first (even for null/incomplete rows) so DST fall-back
        # duplicate detection tracks consecutive ambiguous local hours accurately.
        dt_utc = (
            _parse_epoch_value(key)
            or _parse_epoch_value(item.get("timestamp"))
            or _parse_aware_iso(item.get("utc"))
            or _parse_aware_iso(key)
        )

        if dt_utc is None:
            t0 = _parse_naive_localtime(item.get("localtime"), local_tz)
            if t0 is None:
                continue
            t0_utc = t0.astimezone(UTC)
            if t0_utc.astimezone(local_tz).replace(tzinfo=None) != t0.replace(
                tzinfo=None
            ):
                _LOGGER.debug(
                    "Skipping non-existent DST localtime from Greenely: %s",
                    t0,
                )
                continue
            t1 = t0.replace(fold=1)
            t0_ts = int(t0_utc.timestamp())
            if t0.utcoffset() != t1.utcoffset() and t0_ts in seen_naive_utc:
                dt_utc = t1.astimezone(UTC)
            else:
                dt_utc = t0_utc
            seen_naive_utc.add(int(dt_utc.timestamp()))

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

        if not math.isfinite(scaled_value):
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
    filtered: dict[datetime, float] = {}
    for dt_utc, delta in entries:
        if (last_start_ts is None or int(dt_utc.timestamp()) > last_start_ts) and (
            max_start_utc is None or dt_utc < max_start_utc
        ):
            filtered[dt_utc] = delta
    new_entries = sorted(filtered.items(), key=lambda pair: pair[0])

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


def _parse_stat_start_ts(raw_start: Any) -> int | None:
    """Parse a recorder statistic start value into a Unix timestamp in seconds."""
    if isinstance(raw_start, datetime):
        return int(raw_start.timestamp())
    if isinstance(raw_start, (int, float)) and not isinstance(raw_start, bool):
        return int(raw_start)
    return None


def extract_hourly_sums(
    period_stats: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    statistic_id: str,
) -> list[tuple[int, float]]:
    """Extract sorted, deduplicated (start_ts, sum) pairs from statistics_during_period."""
    rows = period_stats.get(statistic_id) if period_stats else None
    if not rows:
        return []

    by_ts: dict[int, float] = {}
    for row in rows:
        start_ts = _parse_stat_start_ts(row.get("start"))
        raw_sum = row.get("sum")
        if (
            start_ts is None
            or isinstance(raw_sum, bool)
            or not isinstance(raw_sum, (int, float))
            or not math.isfinite(raw_sum)
        ):
            continue
        by_ts[start_ts] = float(raw_sum)

    return sorted(by_ts.items(), key=lambda pair: pair[0])


def select_reconcile_window(
    stored_sums: list[tuple[int, float]],
    reconcile_start_ts: int,
) -> list[tuple[int, float]]:
    """Trim stored_sums to start at the latest anchor row strictly before reconcile_start_ts."""
    if not stored_sums:
        return []

    anchor_idx = 0
    for idx, (ts, _) in enumerate(stored_sums):
        if ts < reconcile_start_ts:
            anchor_idx = idx
        else:
            break
    return stored_sums[anchor_idx:]


def has_hourly_gap(stored_sums: list[tuple[int, float]]) -> bool:
    """Return True if any consecutive stored rows are more than one hour apart."""
    return any(
        curr_ts - prev_ts > 3600
        for (prev_ts, _), (curr_ts, _) in itertools.pairwise(stored_sums)
    )


def build_reconciled_statistic_data(
    entries: list[tuple[datetime, float]],
    stored_sums: list[tuple[int, float]],
    max_start_utc: datetime | None = None,
    tolerance: float = STATISTIC_VALUE_TOLERANCE,
) -> list[StatisticData]:
    """Diff API hourly entries against stored cumulative sums and rebuild from first change."""
    if not stored_sums:
        return []

    anchor_ts, anchor_sum = stored_sums[0]
    stored_sum_by_ts: dict[int, float] = {}
    stored_deltas: dict[int, float] = {}
    prev_sum = float(anchor_sum)
    for ts, cum_sum in stored_sums[1:]:
        stored_sum_by_ts[ts] = float(cum_sum)
        stored_deltas[ts] = round(float(cum_sum) - prev_sum, 6)
        prev_sum = float(cum_sum)

    max_ts = int(max_start_utc.timestamp()) if max_start_utc is not None else None
    api_deltas: dict[int, float] = {}
    for dt_utc, delta in entries:
        ts = int(dt_utc.timestamp())
        if ts > anchor_ts and (max_ts is None or ts < max_ts):
            api_deltas[ts] = delta

    all_ts = sorted(set(stored_deltas) | set(api_deltas))
    if not all_ts:
        return []

    running_sum = float(anchor_sum)
    first_diff_idx: int | None = None
    target_rows: list[tuple[int, float]] = []

    for idx, ts in enumerate(all_ts):
        delta = api_deltas[ts] if ts in api_deltas else stored_deltas[ts]
        if first_diff_idx is None:
            if ts not in stored_deltas or abs(delta - stored_deltas[ts]) > tolerance:
                first_diff_idx = idx
                running_sum = round(running_sum + delta, 6)
            else:
                running_sum = stored_sum_by_ts[ts]
        else:
            running_sum = round(running_sum + delta, 6)
        target_rows.append((ts, running_sum))

    if first_diff_idx is None:
        return []

    return [
        StatisticData(
            start=datetime.fromtimestamp(ts, tz=UTC),
            state=cum_sum,
            sum=cum_sum,
        )
        for ts, cum_sum in target_rows[first_diff_idx:]
    ]


def build_backfill_shifted_statistic_data(
    historical_entries: list[tuple[datetime, float]],
    existing_rows: list[tuple[int, float]],
    *,
    max_start_utc: datetime | None = None,
) -> list[StatisticData]:
    """Merge older historical entries before existing LTS rows without sum discontinuity."""
    if not existing_rows:
        return build_statistic_data(
            historical_entries,
            None,
            0.0,
            max_start_utc=max_start_utc,
        )

    sorted_existing = sorted(existing_rows, key=lambda pair: pair[0])
    first_existing_ts = sorted_existing[0][0]
    earlier_entries = [
        (dt_utc, value)
        for dt_utc, value in historical_entries
        if int(dt_utc.timestamp()) < first_existing_ts
    ]
    historical_stats = build_statistic_data(
        earlier_entries,
        None,
        0.0,
        max_start_utc=max_start_utc,
    )
    if not historical_stats:
        return []

    offset = float(historical_stats[-1].get("sum") or 0.0)
    shifted_existing_stats: list[StatisticData] = []
    prev_old_sum = 0.0
    for ts_int, old_sum in sorted_existing:
        hour_delta = round(old_sum - prev_old_sum, 6)
        prev_old_sum = old_sum
        shifted_sum = round(offset + old_sum, 6)
        shifted_existing_stats.append(
            StatisticData(
                start=datetime.fromtimestamp(ts_int, tz=UTC),
                state=hour_delta,
                sum=shifted_sum,
            )
        )

    return [*historical_stats, *shifted_existing_stats]


def extract_last_stat(
    last_stats: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    statistic_id: str,
) -> tuple[int | None, float]:
    """Extract (last_start_ts, last_sum) from get_last_statistics output."""
    if not last_stats:
        return None, 0.0
    rows = last_stats.get(statistic_id)
    if not rows:
        return None, 0.0

    row = rows[0]
    last_start_ts = _parse_stat_start_ts(row.get("start"))
    if last_start_ts is None:
        return None, 0.0
    raw_sum = row.get("sum")
    if (
        isinstance(raw_sum, bool)
        or not isinstance(raw_sum, (int, float))
        or not math.isfinite(raw_sum)
    ):
        _LOGGER.debug(
            "Ignoring last statistic for %s with invalid sum: %r",
            statistic_id,
            raw_sum,
        )
        return None, 0.0
    return last_start_ts, float(raw_sum)


def compute_poll_jitter_seconds(facility_id: str | int) -> int:
    """Compute deterministic per-facility jitter in [0, STATISTICS_JITTER_MAX_SECONDS)."""
    digest = hashlib.sha256(str(facility_id).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % STATISTICS_JITTER_MAX_SECONDS


def compute_next_statistics_update_interval(
    now: datetime,
    *,
    is_single_hour_behind: bool,
    jitter_seconds: int = 0,
) -> timedelta:
    """Compute the next clock-aligned UTC poll interval for statistics sync."""
    now_utc = now.astimezone(UTC)
    current_hour_utc = now_utc.replace(minute=0, second=0, microsecond=0)
    jitter = timedelta(seconds=jitter_seconds)

    primary_this_hour = (
        current_hour_utc + timedelta(minutes=STATISTICS_POLL_MINUTE) + jitter
    )
    retry_this_hour = (
        current_hour_utc + timedelta(minutes=STATISTICS_RETRY_MINUTE) + jitter
    )
    primary_next_hour = (
        current_hour_utc
        + timedelta(hours=1, minutes=STATISTICS_POLL_MINUTE)
        + jitter
    )

    if is_single_hour_behind:
        for candidate in (primary_this_hour, retry_this_hour):
            delta = candidate - now_utc
            if delta >= MIN_STATISTICS_POLL_GAP:
                return delta
    return primary_next_hour - now_utc

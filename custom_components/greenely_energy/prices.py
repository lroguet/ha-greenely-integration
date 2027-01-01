"""Spot-price parsing and scheduling helpers for the Greenely integration."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
import logging
import math
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from .const import COST_SCALE_DIVISOR

_LOGGER = logging.getLogger(__name__)

NORD_POOL_TZ = ZoneInfo("Europe/Stockholm")
PRICES_UPDATE_INTERVAL = timedelta(hours=1)
DAY_AHEAD_START_HOUR = 13
DAY_AHEAD_RETRY_INTERVAL = timedelta(minutes=15)
MONTHLY_COST_REFRESH_INTERVAL = timedelta(hours=1)
MONTHLY_COST_REFRESH_TOLERANCE = timedelta(seconds=30)
MIN_DYNAMIC_UPDATE_INTERVAL = timedelta(seconds=30)
MIN_COMPLETE_DAY_HOURS = 23

QUARTER_BOUNDARY_MINUTES: tuple[int, ...] = (0, 15, 30, 45)
QUARTER_KEYS: tuple[tuple[str, int], ...] = (
    ("quarter1", 0),
    ("quarter2", 15),
    ("quarter3", 30),
    ("quarter4", 45),
)
MIN_UNIX_EPOCH_TIMESTAMP = 946684800  # 2000-01-01T00:00:00Z

PRICE_LEVEL_VERY_CHEAP = "very_cheap"
PRICE_LEVEL_CHEAP = "cheap"
PRICE_LEVEL_NORMAL = "normal"
PRICE_LEVEL_EXPENSIVE = "expensive"
PRICE_LEVEL_VERY_EXPENSIVE = "very_expensive"

PRICE_LEVEL_OPTIONS: tuple[str, ...] = (
    PRICE_LEVEL_VERY_CHEAP,
    PRICE_LEVEL_CHEAP,
    PRICE_LEVEL_NORMAL,
    PRICE_LEVEL_EXPENSIVE,
    PRICE_LEVEL_VERY_EXPENSIVE,
)

PRICE_LEVEL_VERY_CHEAP_MAX_RATIO = 0.60
PRICE_LEVEL_CHEAP_MAX_RATIO = 0.90
PRICE_LEVEL_EXPENSIVE_MIN_RATIO = 1.15
PRICE_LEVEL_VERY_EXPENSIVE_MIN_RATIO = 1.40


class PriceEntry(TypedDict):
    """Serialized price schedule item exposed on sensor attributes."""

    date: str
    time: str
    price: float
    level: str | None


@dataclass(frozen=True)
class PriceSlot:
    """Timezone-aware spot price interval for DST-exact lookup and actions."""

    start: datetime
    end: datetime
    price: float
    level: str | None = None


@dataclass
class GreenelyPricesData:
    """Current spot price, daily price schedules, and monthly cost."""

    current_price: float | None = None
    current_day: list[PriceEntry] = field(default_factory=list)
    next_day: list[PriceEntry] = field(default_factory=list)
    previous_day: list[PriceEntry] = field(default_factory=list)
    current_month: int | None = None
    price_level: str | None = None
    reference_average: float | None = None
    price_ratio: float | None = None
    quarter_hourly_current_price: float | None = None
    quarter_hourly_current_day: list[PriceEntry] = field(default_factory=list)
    quarter_hourly_next_day: list[PriceEntry] = field(default_factory=list)
    quarter_hourly_previous_day: list[PriceEntry] = field(default_factory=list)
    quarter_hourly_price_level: str | None = None
    quarter_hourly_reference_average: float | None = None
    quarter_hourly_price_ratio: float | None = None
    hourly_slots_previous_day: list[PriceSlot] = field(default_factory=list)
    hourly_slots_current_day: list[PriceSlot] = field(default_factory=list)
    hourly_slots_next_day: list[PriceSlot] = field(default_factory=list)
    quarter_hourly_slots_previous_day: list[PriceSlot] = field(default_factory=list)
    quarter_hourly_slots_current_day: list[PriceSlot] = field(default_factory=list)
    quarter_hourly_slots_next_day: list[PriceSlot] = field(default_factory=list)


def format_price(price: float) -> float:
    """Convert Greenely's spot price unit to currency/kWh rounded to 4 decimals."""
    value = round(price / COST_SCALE_DIVISOR, 4)
    return 0.0 if value == 0 else value


def calculate_average_price(entries: Sequence[PriceEntry]) -> float | None:
    """Return the rounded 4-decimal arithmetic mean price for a list of price points."""
    if not entries:
        return None
    return round(sum(entry["price"] for entry in entries) / len(entries), 4)


def classify_price_level(
    price: float | None,
    reference_average: float | None,
) -> str | None:
    """Classify a spot price relative to a reference daily average."""
    if price is None or reference_average is None:
        return None
    if price <= 0:
        return PRICE_LEVEL_VERY_CHEAP
    if reference_average <= 0:
        return PRICE_LEVEL_VERY_EXPENSIVE

    ratio = round(price / reference_average, 4)
    if ratio <= PRICE_LEVEL_VERY_CHEAP_MAX_RATIO:
        return PRICE_LEVEL_VERY_CHEAP
    if ratio <= PRICE_LEVEL_CHEAP_MAX_RATIO:
        return PRICE_LEVEL_CHEAP
    if ratio < PRICE_LEVEL_EXPENSIVE_MIN_RATIO:
        return PRICE_LEVEL_NORMAL
    if ratio < PRICE_LEVEL_VERY_EXPENSIVE_MIN_RATIO:
        return PRICE_LEVEL_EXPENSIVE
    return PRICE_LEVEL_VERY_EXPENSIVE


def calculate_monthly_cost(monthly_data: dict[str, Any] | None) -> int | None:
    """Sum Greenely's current-month daily cost entries in whole currency units."""
    if not isinstance(monthly_data, dict):
        return None
    total_cost = sum(
        value["cost"]
        for value in monthly_data.values()
        if isinstance(value, dict)
        and isinstance(value.get("cost"), (int, float))
        and not isinstance(value.get("cost"), bool)
        and math.isfinite(value["cost"])
    )
    return round(total_cost / COST_SCALE_DIVISOR)


def _to_utc_cmp(dt: datetime) -> datetime:
    """Normalize datetime to UTC for DST-safe chronological comparisons."""
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt


def _resolve_hour_start(
    raw_key: Any,
    localtime: Any,
    local_tz: tzinfo | None,
    seen_naive_utc: set[int] | None = None,
) -> tuple[datetime, datetime] | None:
    """Resolve an hourly entry's UTC start and local start timestamps."""
    if (
        isinstance(raw_key, str)
        and raw_key.isascii()
        and raw_key.isdigit()
        and local_tz is not None
    ):
        ts = float(int(raw_key))
        if ts >= 1_000_000_000_000:
            ts /= 1000.0
        if ts >= MIN_UNIX_EPOCH_TIMESTAMP:
            try:
                start_utc = datetime.fromtimestamp(ts, tz=UTC)
            except (OverflowError, OSError, ValueError):
                start_utc = None
            if start_utc is not None:
                return start_utc, start_utc.astimezone(local_tz)
    if not isinstance(localtime, str):
        return None
    try:
        t0 = datetime.strptime(localtime, "%Y-%m-%d %H:%M").replace(
            tzinfo=local_tz, fold=0
        )
    except ValueError:
        _LOGGER.debug("Skipping unparseable spot price timestamp: %s", localtime)
        return None
    if local_tz is None:
        return t0, t0

    t0_utc = t0.astimezone(UTC)
    if t0_utc.astimezone(local_tz).replace(tzinfo=None) != t0.replace(tzinfo=None):
        _LOGGER.debug("Skipping non-existent DST spot price timestamp: %s", localtime)
        return None
    t1 = t0.replace(fold=1)
    t0_ts = int(t0_utc.timestamp())
    if (
        seen_naive_utc is not None
        and t0.utcoffset() != t1.utcoffset()
        and t0_ts in seen_naive_utc
    ):
        start_local = t1
        start_utc = t1.astimezone(UTC)
    else:
        start_local = t0
        start_utc = t0_utc
    if seen_naive_utc is not None:
        seen_naive_utc.add(int(start_utc.timestamp()))
    return start_utc, start_local


def _build_slot(
    start_utc: datetime,
    duration: timedelta,
    local_tz: tzinfo | None,
    price: float,
) -> PriceSlot:
    """Build a timezone-aware PriceSlot from a UTC start and duration."""
    end_utc = start_utc + duration
    if local_tz is not None:
        return PriceSlot(
            start=start_utc.astimezone(local_tz),
            end=end_utc.astimezone(local_tz),
            price=price,
        )
    return PriceSlot(start=start_utc, end=end_utc, price=price)


def _finalize_day_schedule(
    slots: list[PriceSlot],
) -> tuple[list[PriceSlot], list[PriceEntry]]:
    """Sort day slots chronologically and attach per-day relative price levels."""
    if not slots:
        return [], []
    ordered = sorted(slots, key=lambda slot: _to_utc_cmp(slot.start))
    day_avg = round(sum(slot.price for slot in ordered) / len(ordered), 4)
    annotated: list[PriceSlot] = []
    entries: list[PriceEntry] = []
    for slot in ordered:
        level = classify_price_level(slot.price, day_avg)
        annotated.append(
            PriceSlot(start=slot.start, end=slot.end, price=slot.price, level=level)
        )
        entries.append(
            PriceEntry(
                date=slot.start.strftime("%Y-%m-%d"),
                time=slot.start.strftime("%H:%M"),
                price=slot.price,
                level=level,
            )
        )
    return annotated, entries


def _find_active_price(
    slots: list[PriceSlot],
    entries: Sequence[PriceEntry],
    now_local: datetime,
    fallback_time: str,
) -> float | None:
    """Return the active price at now_local using slots (DST-exact) or HH:MM fallback."""
    if slots:
        now_cmp = _to_utc_cmp(now_local)
        return next(
            (
                slot.price
                for slot in slots
                if _to_utc_cmp(slot.start) <= now_cmp < _to_utc_cmp(slot.end)
            ),
            None,
        )
    return next(
        (entry["price"] for entry in entries if entry.get("time") == fallback_time),
        None,
    )


def _schedule_date(entries: Sequence[PriceEntry]) -> str | None:
    """Return the ISO date string of the first entry in a day schedule."""
    return entries[0].get("date") if entries else None


def parse_spot_prices_data(
    spot_price_data: dict[str, Any],
    now_local: datetime,
    *,
    current_month: int | None = None,
) -> GreenelyPricesData:
    """Parse Greenely spot-price payload into hourly and quarter-hourly schedules."""
    local_tz = now_local.tzinfo
    today_date = now_local.date()
    tomorrow_date = today_date + timedelta(days=1)
    yesterday_date = today_date - timedelta(days=1)

    hourly_buckets: dict[date, dict[datetime, PriceSlot]] = {
        yesterday_date: {},
        today_date: {},
        tomorrow_date: {},
    }
    quarter_buckets: dict[date, dict[datetime, PriceSlot]] = {
        yesterday_date: {},
        today_date: {},
        tomorrow_date: {},
    }
    seen_naive_utc: set[int] = set()

    raw_items = spot_price_data.get("data")
    if isinstance(raw_items, dict):
        for raw_key, item in raw_items.items():
            if not isinstance(item, dict):
                continue
            resolved = _resolve_hour_start(
                raw_key, item.get("localtime"), local_tz, seen_naive_utc
            )
            if resolved is None:
                continue
            start_utc, start_local = resolved

            price = item.get("price")
            if (
                not isinstance(price, bool)
                and isinstance(price, (int, float))
                and math.isfinite(price)
            ):
                hourly_slot = _build_slot(
                    start_utc, timedelta(hours=1), local_tz, format_price(price)
                )
                hourly_bucket = hourly_buckets.get(start_local.date())
                if hourly_bucket is not None:
                    hourly_bucket[start_utc] = hourly_slot

            quarters = item.get("quarters_prices")
            if isinstance(quarters, dict):
                for quarter_key, offset_minutes in QUARTER_KEYS:
                    quarter_price = quarters.get(quarter_key)
                    if (
                        isinstance(quarter_price, bool)
                        or not isinstance(quarter_price, (int, float))
                        or not math.isfinite(quarter_price)
                    ):
                        continue
                    q_start_utc = start_utc + timedelta(minutes=offset_minutes)
                    q_slot = _build_slot(
                        q_start_utc,
                        timedelta(minutes=15),
                        local_tz,
                        format_price(quarter_price),
                    )
                    q_bucket = quarter_buckets.get(q_slot.start.date())
                    if q_bucket is not None:
                        q_bucket[q_start_utc] = q_slot

    h_prev_slots, h_prev_entries = _finalize_day_schedule(
        list(hourly_buckets[yesterday_date].values())
    )
    h_curr_slots, h_curr_entries = _finalize_day_schedule(
        list(hourly_buckets[today_date].values())
    )
    h_next_slots, h_next_entries = _finalize_day_schedule(
        list(hourly_buckets[tomorrow_date].values())
    )

    q_prev_slots, q_prev_entries = _finalize_day_schedule(
        list(quarter_buckets[yesterday_date].values())
    )
    q_curr_slots, q_curr_entries = _finalize_day_schedule(
        list(quarter_buckets[today_date].values())
    )
    q_next_slots, q_next_entries = _finalize_day_schedule(
        list(quarter_buckets[tomorrow_date].values())
    )

    h_current_price = _find_active_price(
        h_curr_slots, h_curr_entries, now_local, now_local.strftime("%H:00")
    )
    h_ref_avg, h_level, h_ratio = compute_price_metrics(h_current_price, h_curr_entries)

    q_fallback_time = f"{now_local.hour:02d}:{(now_local.minute // 15) * 15:02d}"
    q_current_price = _find_active_price(
        q_curr_slots, q_curr_entries, now_local, q_fallback_time
    )
    q_ref_avg, q_level, q_ratio = compute_price_metrics(q_current_price, q_curr_entries)

    return GreenelyPricesData(
        current_price=h_current_price,
        current_day=h_curr_entries,
        next_day=h_next_entries,
        previous_day=h_prev_entries,
        current_month=current_month,
        price_level=h_level,
        reference_average=h_ref_avg,
        price_ratio=h_ratio,
        quarter_hourly_current_price=q_current_price,
        quarter_hourly_current_day=q_curr_entries,
        quarter_hourly_next_day=q_next_entries,
        quarter_hourly_previous_day=q_prev_entries,
        quarter_hourly_price_level=q_level,
        quarter_hourly_reference_average=q_ref_avg,
        quarter_hourly_price_ratio=q_ratio,
        hourly_slots_previous_day=h_prev_slots,
        hourly_slots_current_day=h_curr_slots,
        hourly_slots_next_day=h_next_slots,
        quarter_hourly_slots_previous_day=q_prev_slots,
        quarter_hourly_slots_current_day=q_curr_slots,
        quarter_hourly_slots_next_day=q_next_slots,
    )


def _expected_day_hours(target_date: date, local_tz: tzinfo) -> int:
    """Return the exact number of local hours (23, 24, or 25) in target_date."""
    start_local = datetime(
        target_date.year, target_date.month, target_date.day, tzinfo=local_tz
    )
    next_date = target_date + timedelta(days=1)
    end_local = datetime(
        next_date.year, next_date.month, next_date.day, tzinfo=local_tz
    )
    return int((end_local.astimezone(UTC) - start_local.astimezone(UTC)).total_seconds() // 3600)


def is_complete_day(
    entries: Sequence[PriceEntry],
    expected_date: date | None = None,
    local_tz: tzinfo | None = None,
) -> bool:
    """Return True if a day schedule holds all hourly entries for expected_date."""
    min_hours = (
        _expected_day_hours(expected_date, local_tz)
        if expected_date is not None and local_tz is not None
        else MIN_COMPLETE_DAY_HOURS
    )
    if len(entries) < min_hours:
        return False
    return expected_date is None or entries[0].get("date") == expected_date.isoformat()


def _day_ahead_start_for(now_local: datetime, *, second: int = 0) -> datetime:
    """Return Nord Pool's 13:00 CET/CEST publication instant for now_local's date."""
    tz = NORD_POOL_TZ if now_local.tzinfo is not None else None
    return datetime(
        now_local.year,
        now_local.month,
        now_local.day,
        DAY_AHEAD_START_HOUR,
        0,
        second,
        tzinfo=tz,
    )


def is_day_ahead_window(now_local: datetime) -> bool:
    """Return True if Nord Pool day-ahead publication time (13:00 CET/CEST) has passed."""
    return _to_utc_cmp(now_local) >= _to_utc_cmp(_day_ahead_start_for(now_local))


def compute_price_metrics(
    current_price: float | None,
    current_day: Sequence[PriceEntry],
) -> tuple[float | None, str | None, float | None]:
    """Compute reference daily average, enum level, and price ratio."""
    reference_average = calculate_average_price(current_day)
    price_level = classify_price_level(current_price, reference_average)
    price_ratio = (
        round(current_price / reference_average, 4)
        if (
            current_price is not None
            and reference_average is not None
            and reference_average > 0
        )
        else None
    )
    return reference_average, price_level, price_ratio


def _select_yesterday_series[T](
    prev_val: list[T],
    curr_val: list[T],
    next_val: list[T],
    prev_date: str | None,
    curr_date: str | None,
    next_date: str | None,
    yesterday_str: str,
) -> list[T]:
    """Return whichever cached schedule matches yesterday_str, or an empty list."""
    for candidate_date, candidate_val in (
        (curr_date, curr_val),
        (next_date, next_val),
        (prev_date, prev_val),
    ):
        if candidate_date == yesterday_str:
            return candidate_val
    return []


def _rollover_series[T](
    prev_val: list[T],
    curr_val: list[T],
    next_val: list[T],
    *,
    prev_date: str | None,
    curr_date: str | None,
    next_date: str | None,
    today_str: str,
    yesterday_str: str,
) -> tuple[list[T], list[T], list[T]]:
    """Rotate a (previous, current, next) series to match today_str / yesterday_str."""
    if curr_date == today_str:
        return prev_val, curr_val, next_val
    new_prev = _select_yesterday_series(
        prev_val,
        curr_val,
        next_val,
        prev_date,
        curr_date,
        next_date,
        yesterday_str,
    )
    if next_date == today_str:
        return new_prev, next_val, []
    return new_prev, [], []


def rollover_prices_data(
    data: GreenelyPricesData,
    now_local: datetime,
) -> tuple[GreenelyPricesData, bool]:
    """Advance cached spot price state to now_local without calling the API.

    Returns the updated GreenelyPricesData and a boolean indicating whether a
    background refresh is needed because no cached schedule matches today.
    """
    today_str = now_local.date().isoformat()
    yesterday_str = (now_local.date() - timedelta(days=1)).isoformat()

    prev_date = _schedule_date(data.previous_day) or _schedule_date(
        data.quarter_hourly_previous_day
    )
    curr_date = _schedule_date(data.current_day) or _schedule_date(
        data.quarter_hourly_current_day
    )
    next_date = _schedule_date(data.next_day) or _schedule_date(
        data.quarter_hourly_next_day
    )
    needs_refresh = curr_date != today_str and next_date != today_str

    h_prev, h_curr, h_next = _rollover_series(
        data.previous_day,
        data.current_day,
        data.next_day,
        prev_date=prev_date,
        curr_date=curr_date,
        next_date=next_date,
        today_str=today_str,
        yesterday_str=yesterday_str,
    )
    h_slots_prev, h_slots_curr, h_slots_next = _rollover_series(
        data.hourly_slots_previous_day,
        data.hourly_slots_current_day,
        data.hourly_slots_next_day,
        prev_date=prev_date,
        curr_date=curr_date,
        next_date=next_date,
        today_str=today_str,
        yesterday_str=yesterday_str,
    )
    q_prev, q_curr, q_next = _rollover_series(
        data.quarter_hourly_previous_day,
        data.quarter_hourly_current_day,
        data.quarter_hourly_next_day,
        prev_date=prev_date,
        curr_date=curr_date,
        next_date=next_date,
        today_str=today_str,
        yesterday_str=yesterday_str,
    )
    q_slots_prev, q_slots_curr, q_slots_next = _rollover_series(
        data.quarter_hourly_slots_previous_day,
        data.quarter_hourly_slots_current_day,
        data.quarter_hourly_slots_next_day,
        prev_date=prev_date,
        curr_date=curr_date,
        next_date=next_date,
        today_str=today_str,
        yesterday_str=yesterday_str,
    )

    h_current_price = _find_active_price(
        h_slots_curr, h_curr, now_local, now_local.strftime("%H:00")
    )
    h_ref_avg, h_level, h_ratio = compute_price_metrics(h_current_price, h_curr)

    q_fallback_time = f"{now_local.hour:02d}:{(now_local.minute // 15) * 15:02d}"
    q_current_price = _find_active_price(
        q_slots_curr, q_curr, now_local, q_fallback_time
    )
    q_ref_avg, q_level, q_ratio = compute_price_metrics(q_current_price, q_curr)

    current_month = data.current_month
    ref_date = curr_date or prev_date
    if ref_date is not None and ref_date[:7] != today_str[:7]:
        current_month = None

    return (
        GreenelyPricesData(
            current_price=h_current_price,
            current_day=h_curr,
            next_day=h_next,
            previous_day=h_prev,
            current_month=current_month,
            price_level=h_level,
            reference_average=h_ref_avg,
            price_ratio=h_ratio,
            quarter_hourly_current_price=q_current_price,
            quarter_hourly_current_day=q_curr,
            quarter_hourly_next_day=q_next,
            quarter_hourly_previous_day=q_prev,
            quarter_hourly_price_level=q_level,
            quarter_hourly_reference_average=q_ref_avg,
            quarter_hourly_price_ratio=q_ratio,
            hourly_slots_previous_day=h_slots_prev,
            hourly_slots_current_day=h_slots_curr,
            hourly_slots_next_day=h_slots_next,
            quarter_hourly_slots_previous_day=q_slots_prev,
            quarter_hourly_slots_current_day=q_slots_curr,
            quarter_hourly_slots_next_day=q_slots_next,
        ),
        needs_refresh,
    )


def compute_next_prices_update_interval(
    now_local: datetime,
    *,
    has_current_day: bool,
    has_next_day: bool,
) -> timedelta:
    """Compute the next cloud poll interval based on Nord Pool day-ahead publication."""
    if not has_current_day:
        return DAY_AHEAD_RETRY_INTERVAL
    if not has_next_day:
        if is_day_ahead_window(now_local):
            return DAY_AHEAD_RETRY_INTERVAL
        day_ahead_start = _day_ahead_start_for(now_local, second=5)
        until_day_ahead = _to_utc_cmp(day_ahead_start) - _to_utc_cmp(now_local)
        if until_day_ahead < PRICES_UPDATE_INTERVAL:
            return max(until_day_ahead, MIN_DYNAMIC_UPDATE_INTERVAL)
    return PRICES_UPDATE_INTERVAL


def _synthesize_slots(
    entries: list[PriceEntry],
    duration: timedelta,
    local_tz: tzinfo,
) -> list[PriceSlot]:
    """Build PriceSlot objects from dict schedule entries when slots are absent."""
    slots: list[PriceSlot] = []
    seen_utc: set[int] = set()
    for entry in entries:
        t0 = datetime.strptime(
            f"{entry['date']} {entry['time']}", "%Y-%m-%d %H:%M"
        ).replace(tzinfo=local_tz, fold=0)
        t1 = t0.replace(fold=1)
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


def collect_price_slots(
    data: GreenelyPricesData,
    resolution: str,
    day: str,
    local_tz: tzinfo,
) -> list[PriceSlot]:
    """Return ordered PriceSlots for the requested resolution and day filter."""
    if resolution == "hourly":
        slots_by_day = {
            "previous_day": data.hourly_slots_previous_day,
            "current_day": data.hourly_slots_current_day,
            "next_day": data.hourly_slots_next_day,
        }
        dicts_by_day = {
            "previous_day": data.previous_day,
            "current_day": data.current_day,
            "next_day": data.next_day,
        }
        duration = timedelta(hours=1)
    else:
        slots_by_day = {
            "previous_day": data.quarter_hourly_slots_previous_day,
            "current_day": data.quarter_hourly_slots_current_day,
            "next_day": data.quarter_hourly_slots_next_day,
        }
        dicts_by_day = {
            "previous_day": data.quarter_hourly_previous_day,
            "current_day": data.quarter_hourly_current_day,
            "next_day": data.quarter_hourly_next_day,
        }
        duration = timedelta(minutes=15)

    day_keys = (
        ("previous_day", "current_day", "next_day") if day == "all" else (day,)
    )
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

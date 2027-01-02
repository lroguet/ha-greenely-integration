"""DataUpdateCoordinators for the Greenely Energy integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, tzinfo
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import GreenelyApi, GreenelyAuthError, GreenelyConnectionError
from .const import (
    DEFAULT_CURRENCY,
    DEFAULT_STATISTICS_BACKFILL_DAYS,
    DOMAIN,
    GREENELY_STATISTICS_BACKFILL_STATE,
    INITIAL_SYNC_DAYS,
)
from .prices import (
    DAY_AHEAD_RETRY_INTERVAL,
    MONTHLY_COST_REFRESH_INTERVAL,
    MONTHLY_COST_REFRESH_TOLERANCE,
    PRICES_UPDATE_INTERVAL,
    QUARTER_BOUNDARY_MINUTES,
    GreenelyPricesData,
    calculate_monthly_cost,
    compute_next_prices_update_interval,
    is_complete_day,
    is_day_ahead_window,
    parse_spot_prices_data,
    rollover_prices_data,
)
from .statistics import (
    CONSUMPTION_STATISTIC_SUFFIX,
    COST_SCALE_DIVISOR,
    COST_STATISTIC_SUFFIX,
    ENERGY_SCALE_DIVISOR,
    MAX_FETCH_CHUNK_DAYS,
    RECONCILE_LOOKBACK_DAYS,
    STATISTICS_UPDATE_INTERVAL,
    GreenelyStatisticsData,
    build_backfill_shifted_statistic_data,
    build_cost_metadata,
    build_energy_metadata,
    build_reconciled_statistic_data,
    build_statistic_data,
    compute_next_statistics_update_interval,
    compute_poll_jitter_seconds,
    extract_hourly_sums,
    extract_last_stat,
    has_hourly_gap,
    make_statistic_id,
    parse_hourly_entries,
    select_reconcile_window,
    sum_entries_for_local_date,
)

if TYPE_CHECKING:
    from . import GreenelyConfigEntry

_LOGGER = logging.getLogger(__name__)

PENDING_INITIAL_IMPORT_TIMEOUT_SECONDS = 600.0


class _OutageState:
    """Log-once outage / recovery state tracker for degraded partial fetches."""

    def __init__(self) -> None:
        self._unavailable = False

    @property
    def is_unavailable(self) -> bool:
        """Return True if the tracked endpoint is currently degraded."""
        return self._unavailable

    def mark_unavailable(self, message: str, *args: Any) -> None:
        """Log a warning once when transitioning into an unavailable state."""
        if not self._unavailable:
            _LOGGER.warning(message, *args)
            self._unavailable = True

    def mark_recovered(self, message: str, *args: Any) -> None:
        """Log info once when transitioning back from unavailable to healthy."""
        if self._unavailable:
            _LOGGER.info(message, *args)
            self._unavailable = False

    def reset(self) -> None:
        """Clear outage state without logging."""
        self._unavailable = False


class GreenelyPricesCoordinator(DataUpdateCoordinator[GreenelyPricesData]):
    """Coordinator that polls Greenely hourly spot prices and current month cost."""

    data: GreenelyPricesData | None

    def __init__(
        self,
        hass: HomeAssistant,
        api: GreenelyApi,
        facility_id: str,
        config_entry: GreenelyConfigEntry | None = None,
        facility_tz: tzinfo | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{facility_id}_prices",
            update_interval=PRICES_UPDATE_INTERVAL,
        )
        self._api = api
        self._facility_id = str(facility_id)
        self._facility_tz = facility_tz
        self._last_spot_price_date: date | None = None
        self._last_monthly_cost_fetch: datetime | None = None
        self._last_monthly_cost_month: tuple[int, int] | None = None
        self._spot_outage = _OutageState()
        self._monthly_cost_outage = _OutageState()

    @property
    def facility_tz(self) -> tzinfo:
        """Return the facility timezone, falling back to Home Assistant's default."""
        return self._facility_tz or dt_util.get_default_time_zone()

    def diagnostics_summary(self) -> dict[str, Any]:
        """Return a redacted-safe diagnostics snapshot of prices coordinator state."""
        data: GreenelyPricesData | None = self.data
        return {
            "enabled": True,
            "last_update_success": self.last_update_success,
            "update_interval_seconds": (
                self.update_interval.total_seconds()
                if self.update_interval is not None
                else None
            ),
            "spot_fetch_unavailable": self._spot_outage.is_unavailable,
            "monthly_cost_unavailable": self._monthly_cost_outage.is_unavailable,
            "last_spot_price_date": (
                self._last_spot_price_date.isoformat()
                if self._last_spot_price_date is not None
                else None
            ),
            "current_price": data.current_price if data is not None else None,
            "price_level": data.price_level if data is not None else None,
            "quarter_hourly_current_price": (
                data.quarter_hourly_current_price if data is not None else None
            ),
            "quarter_hourly_price_level": (
                data.quarter_hourly_price_level if data is not None else None
            ),
            "current_month": data.current_month if data is not None else None,
            "current_day_count": len(data.current_day) if data is not None else 0,
            "next_day_count": len(data.next_day) if data is not None else 0,
            "previous_day_count": len(data.previous_day) if data is not None else 0,
            "quarter_hourly_current_day_count": (
                len(data.quarter_hourly_current_day) if data is not None else 0
            ),
            "quarter_hourly_next_day_count": (
                len(data.quarter_hourly_next_day) if data is not None else 0
            ),
            "quarter_hourly_previous_day_count": (
                len(data.quarter_hourly_previous_day) if data is not None else 0
            ),
        }

    def _should_fetch_spot_prices(self, now_local: datetime) -> bool:
        """Return True if we should fetch fresh spot prices from the Greenely API."""
        data: GreenelyPricesData | None = self.data
        today_local = now_local.date()
        tomorrow_local = today_local + timedelta(days=1)
        local_tz = now_local.tzinfo
        if data is None or not is_complete_day(data.current_day, today_local, local_tz):
            return True
        if self._last_spot_price_date != today_local:
            return True
        return is_day_ahead_window(now_local) and not is_complete_day(
            data.next_day, tomorrow_local, local_tz
        )

    def _should_fetch_monthly_cost(
        self, now_local: datetime, now_utc: datetime
    ) -> bool:
        """Return True if a new month started or at least one hour has elapsed."""
        if self._last_monthly_cost_fetch is None:
            return True
        if self._last_monthly_cost_month != (now_local.year, now_local.month):
            return True
        elapsed = now_utc - self._last_monthly_cost_fetch
        return elapsed >= (MONTHLY_COST_REFRESH_INTERVAL - MONTHLY_COST_REFRESH_TOLERANCE)

    @callback
    def async_register_price_boundary_listener(self) -> Callable[[], None]:
        """Register a local :00/:15/:30/:45 clock listener to advance cached prices."""
        unsub: Callable[[], None] = async_track_time_change(
            self.hass,
            self._handle_price_boundary,
            minute=QUARTER_BOUNDARY_MINUTES,
            second=1,
        )
        return unsub

    @callback
    def _handle_price_boundary(self, _now: datetime) -> None:
        """Update entities at each quarter-hour boundary from cached daily schedules."""
        data: GreenelyPricesData | None = self.data
        if data is None or not self.last_update_success:
            return
        had_schedule = bool(data.current_day or data.quarter_hourly_current_day)
        now_local = dt_util.now(self.facility_tz)
        updated_data, needs_refresh = rollover_prices_data(data, now_local)
        self.data = updated_data
        if needs_refresh and had_schedule:
            if self.config_entry is not None and hasattr(
                self.config_entry, "async_create_background_task"
            ):
                self.config_entry.async_create_background_task(
                    self.hass,
                    self.async_request_refresh(),
                    f"{self.name}_boundary_refresh",
                )
            else:
                self.hass.async_create_task(self.async_request_refresh())
            return
        self.async_update_listeners()

    async def _async_fetch_spot_prices(
        self, now_local: datetime, today_local: date, local_tz: tzinfo
    ) -> tuple[GreenelyPricesData, bool]:
        """Fetch spot prices or roll over cached data on transient failures."""
        data: GreenelyPricesData | None = self.data
        if not self._should_fetch_spot_prices(now_local):
            assert data is not None
            prices_data, _ = rollover_prices_data(data, now_local)
            return prices_data, False

        rolled_fallback: GreenelyPricesData | None = None
        if data is not None:
            candidate, needs_refresh = rollover_prices_data(data, now_local)
            if not needs_refresh and candidate.current_day:
                rolled_fallback = candidate

        spot_err: GreenelyConnectionError | None = None
        try:
            spot_price_data = await self._api.async_get_spot_price(today_local)
        except GreenelyConnectionError as err:
            spot_price_data = None
            spot_err = err

        parsed_spot: GreenelyPricesData | None = None
        if spot_price_data is not None and isinstance(
            spot_price_data.get("data"), dict
        ):
            candidate_parsed = parse_spot_prices_data(spot_price_data, now_local)
            if candidate_parsed.current_day or rolled_fallback is None:
                parsed_spot = candidate_parsed

        if parsed_spot is None:
            if rolled_fallback is not None:
                self._spot_outage.mark_unavailable(
                    "Failed to fetch Greenely spot price data; retaining cached schedule for today"
                )
                return rolled_fallback, True
            self._spot_outage.reset()
            if spot_err is not None:
                raise spot_err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="spot_prices_fetch_failed",
            )

        self._spot_outage.mark_recovered("Fetching Greenely spot price data recovered")
        if is_complete_day(parsed_spot.current_day, today_local, local_tz):
            self._last_spot_price_date = today_local
        return parsed_spot, False

    async def _async_fetch_monthly_cost(
        self, now_local: datetime, today_local: date, now_utc: datetime
    ) -> int | None:
        """Fetch current month's running cost or retain the previous month value."""
        data: GreenelyPricesData | None = self.data
        current_year_month = (now_local.year, now_local.month)
        if not self._should_fetch_monthly_cost(now_local, now_utc):
            return data.current_month if data is not None else None

        try:
            monthly_data = await self._api.async_get_monthly_cost(today_local)
        except GreenelyConnectionError:
            monthly_data = None

        if monthly_data is not None:
            self._monthly_cost_outage.mark_recovered(
                "Fetching Greenely monthly cost data recovered"
            )
            self._last_monthly_cost_fetch = now_utc
            self._last_monthly_cost_month = current_year_month
            return calculate_monthly_cost(monthly_data)

        self._monthly_cost_outage.mark_unavailable(
            "Failed to fetch Greenely monthly cost; retaining previous value"
        )
        if data is not None and self._last_monthly_cost_month == current_year_month:
            return data.current_month
        return None

    async def _async_update_data(self) -> GreenelyPricesData:
        """Fetch latest spot price schedules and monthly cost from Greenely."""
        local_tz = self.facility_tz
        now_local = dt_util.now(local_tz)
        today_local = now_local.date()
        now_utc = now_local.astimezone(UTC)
        current_year_month = (now_local.year, now_local.month)

        try:
            prices_data, spot_fetch_failed = await self._async_fetch_spot_prices(
                now_local, today_local, local_tz
            )
            current_month = await self._async_fetch_monthly_cost(
                now_local, today_local, now_utc
            )
        except GreenelyAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from err
        except GreenelyConnectionError as err:
            self.update_interval = DAY_AHEAD_RETRY_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        except UpdateFailed:
            self.update_interval = DAY_AHEAD_RETRY_INTERVAL
            raise

        finish_local = dt_util.now(local_tz)
        if int(finish_local.timestamp()) // 900 != int(now_local.timestamp()) // 900:
            prices_data, _ = rollover_prices_data(prices_data, finish_local)
            if (finish_local.year, finish_local.month) != current_year_month:
                current_month = None
            now_local = finish_local
            today_local = finish_local.date()

        has_current_day = is_complete_day(
            prices_data.current_day, today_local, local_tz
        )
        has_next_day = is_complete_day(
            prices_data.next_day, today_local + timedelta(days=1), local_tz
        )
        if spot_fetch_failed and (
            not has_current_day or is_day_ahead_window(now_local)
        ):
            self.update_interval = DAY_AHEAD_RETRY_INTERVAL
        else:
            self.update_interval = compute_next_prices_update_interval(
                now_local,
                has_current_day=has_current_day,
                has_next_day=has_next_day,
            )

        return replace(prices_data, current_month=current_month)


class GreenelyStatisticsCoordinator(DataUpdateCoordinator[GreenelyStatisticsData]):
    """Coordinator that imports Greenely hourly energy and cost data into HA LTS."""

    data: GreenelyStatisticsData | None

    def __init__(
        self,
        hass: HomeAssistant,
        api: GreenelyApi,
        facility_id: str,
        backfill_days: int = DEFAULT_STATISTICS_BACKFILL_DAYS,
        config_entry: GreenelyConfigEntry | None = None,
        facility_tz: tzinfo | None = None,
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
        self._facility_tz = facility_tz
        self._backfill_days = max(1, int(backfill_days))
        self._poll_jitter_seconds = compute_poll_jitter_seconds(self._facility_id)
        self._cost_outage = _OutageState()
        self._backfill_completed: set[str] = set()
        self._backfill_logged: set[str] = set()
        self._pending_initial_import: dict[str, tuple[int, float]] = {}
        self._stats_lock = asyncio.Lock()
        self._backfill_tasks: set[asyncio.Task[None]] = set()
        self._backfill_scheduled: set[str] = set()
        self._initial_written_rows: dict[str, list[tuple[int, float]]] = {}

    @property
    def facility_tz(self) -> tzinfo:
        """Return the facility timezone, falling back to Home Assistant's default."""
        return self._facility_tz or dt_util.get_default_time_zone()

    async def async_shutdown(self) -> None:
        """Cancel any active background backfill tasks and shut down coordinator."""
        tasks = list(self._backfill_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._backfill_tasks.clear()
        await super().async_shutdown()

    def _entry_data(self) -> Mapping[str, Any] | None:
        """Return config_entry.data when it is a valid mapping."""
        if self.config_entry is None:
            return None
        raw_data = getattr(self.config_entry, "data", None)
        return raw_data if isinstance(raw_data, Mapping) else None

    def _get_backfill_watermark(self, value_key: str) -> date | None:
        """Return the earliest date already backfilled for value_key, if persisted."""
        raw_data = self._entry_data()
        if raw_data is None:
            return None
        state = raw_data.get(GREENELY_STATISTICS_BACKFILL_STATE)
        if not isinstance(state, Mapping):
            return None
        raw_date = state.get(value_key)
        if not isinstance(raw_date, str):
            return None
        try:
            return date.fromisoformat(raw_date)
        except ValueError:
            return None

    def _record_backfill_watermark(
        self, value_key: str, start_date: date, *, reset: bool = False
    ) -> None:
        """Persist the earliest date covered by backfill for value_key on entry.data."""
        raw_data = self._entry_data()
        if raw_data is None:
            return
        assert self.config_entry is not None

        existing_state = raw_data.get(GREENELY_STATISTICS_BACKFILL_STATE)
        new_state: dict[str, str] = (
            {
                k: v
                for k, v in existing_state.items()
                if isinstance(k, str) and isinstance(v, str)
            }
            if isinstance(existing_state, Mapping)
            else {}
        )
        previous = self._get_backfill_watermark(value_key)
        effective = (
            start_date
            if reset or previous is None
            else min(previous, start_date)
        )
        if previous == effective:
            return
        new_state[value_key] = effective.isoformat()
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**raw_data, GREENELY_STATISTICS_BACKFILL_STATE: new_state},
        )

    def diagnostics_summary(self) -> dict[str, Any]:
        """Return a redacted-safe diagnostics snapshot of statistics coordinator state."""
        data: GreenelyStatisticsData | None = self.data
        return {
            "enabled": True,
            "last_update_success": self.last_update_success,
            "update_interval_seconds": (
                self.update_interval.total_seconds()
                if self.update_interval is not None
                else None
            ),
            "backfill_days": self._backfill_days,
            "poll_jitter_seconds": self._poll_jitter_seconds,
            "cost_sync_unavailable": self._cost_outage.is_unavailable,
            "background_backfill_active": bool(self._backfill_tasks),
            "yesterday_date": (
                data.yesterday_date.isoformat()
                if data is not None and data.yesterday_date is not None
                else None
            ),
            "yesterday_usage_kwh": (
                data.yesterday_usage_kwh if data is not None else None
            ),
        }

    async def _async_update_data(self) -> GreenelyStatisticsData:
        """Fetch new hourly usage and cost into Home Assistant LTS."""
        local_tz = self.facility_tz
        now_local = dt_util.now(local_tz)
        try:
            yesterday_local = now_local.date() - timedelta(days=1)
            current_hour_utc = now_local.astimezone(UTC).replace(
                minute=0, second=0, microsecond=0
            )
            two_hours_ago_ts = int((current_hour_utc - timedelta(hours=2)).timestamp())

            consumption_id = make_statistic_id(
                self._facility_id, CONSUMPTION_STATISTIC_SUFFIX
            )
            consumption_entries, consumption_latest_ts = await self._async_sync_series(
                metadata=build_energy_metadata(
                    consumption_id,
                    f"Greenely Energy {self._facility_id} Electricity Consumption",
                ),
                fetch_fn=self._api.async_get_hourly_usage,
                value_key="usage",
                now_local=now_local,
                local_tz=local_tz,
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
            cost_latest_ts: int | None = None
            try:
                _, cost_latest_ts = await self._async_sync_series(
                    metadata=build_cost_metadata(
                        cost_id,
                        f"Greenely Energy {self._facility_id} Electricity Cost",
                        currency=currency or DEFAULT_CURRENCY,
                    ),
                    fetch_fn=self._api.async_get_hourly_cost,
                    value_key="cost",
                    now_local=now_local,
                    local_tz=local_tz,
                    scale_divisor=COST_SCALE_DIVISOR,
                    allow_negative=True,
                )
            except (UpdateFailed, GreenelyConnectionError) as err:
                self._cost_outage.mark_unavailable(
                    "Skipping Greenely electricity cost statistics: %s", err
                )
            else:
                self._cost_outage.mark_recovered(
                    "Greenely electricity cost statistics sync recovered"
                )
        except GreenelyAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from err
        except GreenelyConnectionError as err:
            self.update_interval = compute_next_statistics_update_interval(
                now_local,
                is_single_hour_behind=False,
                jitter_seconds=self._poll_jitter_seconds,
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        except UpdateFailed:
            self.update_interval = compute_next_statistics_update_interval(
                now_local,
                is_single_hour_behind=False,
                jitter_seconds=self._poll_jitter_seconds,
            )
            raise

        is_single_hour_behind = (
            consumption_latest_ts == two_hours_ago_ts
            or cost_latest_ts == two_hours_ago_ts
        )
        self.update_interval = compute_next_statistics_update_interval(
            now_local,
            is_single_hour_behind=is_single_hour_behind,
            jitter_seconds=self._poll_jitter_seconds,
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

        data: GreenelyStatisticsData | None = self.data
        if (
            data is not None
            and data.yesterday_date == yesterday_local
            and data.yesterday_usage_kwh is not None
        ):
            return data.yesterday_usage_kwh

        # Fallback to Home Assistant's recorder DB when API polling was skipped
        # (e.g. right after a restart when today's completed hours are already stored).
        # Query hourly buckets so cross-timezone facilities are summed over the
        # facility's exact midnight-to-midnight UTC window rather than HA's "day" TZ.
        next_day = yesterday_local + timedelta(days=1)
        start_local = datetime(
            yesterday_local.year,
            yesterday_local.month,
            yesterday_local.day,
            tzinfo=local_tz,
        )
        end_local = datetime(
            next_day.year,
            next_day.month,
            next_day.day,
            tzinfo=local_tz,
        )
        try:
            period_stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                start_local.astimezone(UTC),
                end_local.astimezone(UTC),
                {consumption_id},
                "hour",
                None,
                {"change"},
            )
        except Exception as err:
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
            and not isinstance(row.get("change"), bool)
        ]
        return round(sum(changes), 3) if changes else None

    async def _async_sync_series(
        self,
        metadata: StatisticMetaData,
        fetch_fn: Callable[
            [date, date], Awaitable[dict[str, Any] | list[dict[str, Any]] | None]
        ],
        value_key: str,
        now_local: datetime,
        local_tz: tzinfo,
        scale_divisor: float = ENERGY_SCALE_DIVISOR,
        allow_negative: bool = False,
    ) -> tuple[list[tuple[datetime, float]] | None, int | None]:
        """Synchronize a single hourly series into HA external Long-Term Statistics.

        Returns (fetched_entries, latest_stored_ts), where fetched_entries is None
        if already up to date.
        """
        statistic_id = metadata["statistic_id"]
        async with self._stats_lock:
            last_stats = await get_instance(self.hass).async_add_executor_job(
                get_last_statistics,
                self.hass,
                1,
                statistic_id,
                True,
                {"sum"},
            )
            last_start_ts, last_sum = extract_last_stat(last_stats, statistic_id)
            if last_start_ts is not None:
                self._pending_initial_import.pop(statistic_id, None)
            elif statistic_id in self._pending_initial_import:
                pending_ts, recorded_at = self._pending_initial_import[statistic_id]
                if (
                    time.monotonic() - recorded_at
                    < PENDING_INITIAL_IMPORT_TIMEOUT_SECONDS
                ):
                    _LOGGER.debug(
                        "Skipping statistics sync for %s while initial backfill awaits recorder commit",
                        statistic_id,
                    )
                    return None, pending_ts
                self._pending_initial_import.pop(statistic_id, None)
                _LOGGER.warning(
                    "Initial statistics import for %s did not appear in recorder within %.0fs; retrying sync",
                    statistic_id,
                    PENDING_INITIAL_IMPORT_TIMEOUT_SECONDS,
                )

            current_hour_utc = now_local.astimezone(UTC).replace(
                minute=0, second=0, microsecond=0
            )
            local_today = now_local.date()
            # Request through tomorrow (exclusive) so any completed hours Greenely
            # already has for today are included; build_statistic_data enforces
            # dt_utc < current_hour_utc so in-progress/future hours are never written.
            end_date = local_today + timedelta(days=1)

            window_sums: list[tuple[int, float]] = []
            can_reconcile = False

            if last_start_ts is None:
                initial_days = min(self._backfill_days, INITIAL_SYNC_DAYS)
                start_date = local_today - timedelta(days=initial_days)
                if (
                    self._backfill_days <= INITIAL_SYNC_DAYS
                    and statistic_id not in self._backfill_completed
                    and statistic_id not in self._backfill_logged
                ):
                    _LOGGER.info(
                        "Backfilling %s days of Greenely statistics for %s (%s -> %s)",
                        initial_days,
                        statistic_id,
                        start_date,
                        end_date,
                    )
                    self._backfill_logged.add(statistic_id)
            else:
                last_local_date = datetime.fromtimestamp(
                    last_start_ts, tz=local_tz
                ).date()
                reconcile_local_date = min(last_local_date, local_today) - timedelta(
                    days=RECONCILE_LOOKBACK_DAYS
                )
                reconcile_start_utc = datetime(
                    reconcile_local_date.year,
                    reconcile_local_date.month,
                    reconcile_local_date.day,
                    tzinfo=local_tz,
                ).astimezone(UTC)
                existing_period = await get_instance(self.hass).async_add_executor_job(
                    statistics_during_period,
                    self.hass,
                    reconcile_start_utc - timedelta(days=1),
                    None,
                    {statistic_id},
                    "hour",
                    None,
                    {"sum"},
                )
                window_sums = select_reconcile_window(
                    extract_hourly_sums(existing_period, statistic_id),
                    int(reconcile_start_utc.timestamp()),
                )
                can_reconcile = bool(window_sums) and window_sums[-1][0] >= last_start_ts
                has_gap = can_reconcile and has_hourly_gap(window_sums)

                next_expected_utc = datetime.fromtimestamp(
                    last_start_ts, tz=UTC
                ) + timedelta(hours=1)
                if next_expected_utc >= current_hour_utc and not has_gap:
                    _LOGGER.debug(
                        "Greenely statistics for %s are already up to date through %s",
                        statistic_id,
                        current_hour_utc - timedelta(hours=1),
                    )
                    await self._async_maybe_schedule_extended_backfill(
                        metadata=metadata,
                        fetch_fn=fetch_fn,
                        value_key=value_key,
                        local_today=local_today,
                        local_tz=local_tz,
                        scale_divisor=scale_divisor,
                        allow_negative=allow_negative,
                        window_sums=window_sums,
                    )
                    return None, last_start_ts

                if can_reconcile:
                    start_date = datetime.fromtimestamp(
                        window_sums[0][0], tz=local_tz
                    ).date()
                else:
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

            if can_reconcile:
                stats = build_reconciled_statistic_data(
                    entries, window_sums, max_start_utc=current_hour_utc
                )
            else:
                stats = build_statistic_data(
                    entries, last_start_ts, last_sum, max_start_utc=current_hour_utc
                )

            latest_stored_ts = last_start_ts
            if stats:
                async_add_external_statistics(self.hass, metadata, stats)
                latest_sum = float(stats[-1].get("sum") or 0.0)
                _LOGGER.debug(
                    "Imported %s hourly statistics entries for %s (latest sum: %.3f %s)",
                    len(stats),
                    statistic_id,
                    latest_sum,
                    metadata.get("unit_of_measurement", ""),
                )
                written_latest_ts = int(stats[-1]["start"].timestamp())
                if last_start_ts is None:
                    self._pending_initial_import[statistic_id] = (
                        written_latest_ts,
                        time.monotonic(),
                    )
                    self._initial_written_rows[statistic_id] = [
                        (int(row["start"].timestamp()), float(row.get("sum") or 0.0))
                        for row in stats
                    ]
                latest_stored_ts = (
                    max(last_start_ts, written_latest_ts)
                    if last_start_ts is not None
                    else written_latest_ts
                )
            else:
                _LOGGER.debug(
                    "No new finalized hourly entries found for %s", statistic_id
                )

            if last_start_ts is None:
                if self._backfill_days > INITIAL_SYNC_DAYS:
                    if (
                        statistic_id not in self._backfill_completed
                        and statistic_id not in self._backfill_scheduled
                    ):
                        self._schedule_background_backfill(
                            metadata=metadata,
                            fetch_fn=fetch_fn,
                            value_key=value_key,
                            historical_start=local_today
                            - timedelta(days=self._backfill_days),
                            recent_start=start_date,
                            local_tz=local_tz,
                            scale_divisor=scale_divisor,
                            allow_negative=allow_negative,
                            reset_watermark=True,
                        )
                else:
                    self._record_backfill_watermark(
                        value_key, start_date, reset=True
                    )
                    if not stats:
                        self._backfill_completed.add(statistic_id)
            else:
                await self._async_maybe_schedule_extended_backfill(
                    metadata=metadata,
                    fetch_fn=fetch_fn,
                    value_key=value_key,
                    local_today=local_today,
                    local_tz=local_tz,
                    scale_divisor=scale_divisor,
                    allow_negative=allow_negative,
                    window_sums=window_sums,
                )

            return entries, latest_stored_ts

    async def _async_maybe_schedule_extended_backfill(
        self,
        *,
        metadata: StatisticMetaData,
        fetch_fn: Callable[
            [date, date], Awaitable[dict[str, Any] | list[dict[str, Any]] | None]
        ],
        value_key: str,
        local_today: date,
        local_tz: tzinfo,
        scale_divisor: float,
        allow_negative: bool,
        window_sums: list[tuple[int, float]],
    ) -> None:
        """Schedule background backfill when backfill_days extends before stored LTS."""
        statistic_id = metadata["statistic_id"]
        if (
            statistic_id in self._backfill_completed
            or statistic_id in self._backfill_scheduled
        ):
            return

        target_start = local_today - timedelta(days=self._backfill_days)
        watermark = self._get_backfill_watermark(value_key)
        if watermark is not None and watermark <= target_start:
            self._backfill_completed.add(statistic_id)
            return

        target_start_utc = datetime(
            target_start.year,
            target_start.month,
            target_start.day,
            tzinfo=local_tz,
        ).astimezone(UTC)
        if window_sums and window_sums[0][0] <= int(target_start_utc.timestamp()):
            self._backfill_completed.add(statistic_id)
            self._record_backfill_watermark(value_key, target_start)
            return

        try:
            earliest_period = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                datetime(1970, 1, 1, tzinfo=UTC),
                None,
                {statistic_id},
                "day",
                None,
                {"sum"},
            )
        except Exception as err:
            _LOGGER.debug(
                "Unable to inspect earliest Greenely statistic for %s: %s",
                statistic_id,
                err,
            )
            return

        earliest_rows = extract_hourly_sums(earliest_period, statistic_id)
        if not earliest_rows:
            return

        earliest_ts = earliest_rows[0][0]
        earliest_local_date = datetime.fromtimestamp(earliest_ts, tz=local_tz).date()
        if earliest_local_date <= target_start:
            self._backfill_completed.add(statistic_id)
            self._record_backfill_watermark(value_key, target_start)
            return

        fetch_end = min(
            earliest_local_date + timedelta(days=2),
            local_today + timedelta(days=1),
        )
        if watermark is not None and watermark <= earliest_local_date:
            fetch_end = min(fetch_end, watermark + timedelta(days=1))

        existing_start_utc = datetime.fromtimestamp(earliest_ts, tz=UTC) - timedelta(
            days=2
        )
        self._schedule_background_backfill(
            metadata=metadata,
            fetch_fn=fetch_fn,
            value_key=value_key,
            historical_start=target_start,
            recent_start=fetch_end,
            local_tz=local_tz,
            scale_divisor=scale_divisor,
            allow_negative=allow_negative,
            existing_start_utc=existing_start_utc,
            require_existing_rows=True,
            reset_watermark=False,
        )

    def _schedule_background_backfill(
        self,
        *,
        metadata: StatisticMetaData,
        fetch_fn: Callable[
            [date, date], Awaitable[dict[str, Any] | list[dict[str, Any]] | None]
        ],
        value_key: str,
        historical_start: date,
        recent_start: date,
        local_tz: tzinfo,
        scale_divisor: float,
        allow_negative: bool,
        existing_start_utc: datetime | None = None,
        require_existing_rows: bool = False,
        reset_watermark: bool = False,
    ) -> None:
        """Schedule a background task to import older historical statistics."""
        statistic_id = metadata["statistic_id"]
        self._backfill_scheduled.add(statistic_id)
        coro = self._async_run_background_backfill(
            metadata=metadata,
            fetch_fn=fetch_fn,
            value_key=value_key,
            historical_start=historical_start,
            recent_start=recent_start,
            local_tz=local_tz,
            scale_divisor=scale_divisor,
            allow_negative=allow_negative,
            existing_start_utc=existing_start_utc,
            require_existing_rows=require_existing_rows,
            reset_watermark=reset_watermark,
        )
        if self.config_entry is not None and hasattr(
            self.config_entry, "async_create_background_task"
        ):
            task: asyncio.Task[None] = self.config_entry.async_create_background_task(
                self.hass,
                coro,
                f"{self.name}_backfill_{value_key}",
            )
        else:
            task = self.hass.async_create_task(coro)
        self._backfill_tasks.add(task)
        task.add_done_callback(self._backfill_tasks.discard)

    async def _async_run_background_backfill(
        self,
        *,
        metadata: StatisticMetaData,
        fetch_fn: Callable[
            [date, date], Awaitable[dict[str, Any] | list[dict[str, Any]] | None]
        ],
        value_key: str,
        historical_start: date,
        recent_start: date,
        local_tz: tzinfo,
        scale_divisor: float,
        allow_negative: bool,
        existing_start_utc: datetime | None = None,
        require_existing_rows: bool = False,
        reset_watermark: bool = False,
    ) -> None:
        """Fetch and import older historical statistics without blocking startup."""
        statistic_id = metadata["statistic_id"]
        _LOGGER.info(
            "Backfilling %s days of historical Greenely statistics for %s (%s -> %s) in background",
            self._backfill_days,
            statistic_id,
            historical_start,
            recent_start,
        )
        try:
            historical_entries = await self._async_fetch_chunked_hourly(
                fetch_fn=fetch_fn,
                start_date=historical_start,
                end_date=recent_start,
                value_key=value_key,
                local_tz=local_tz,
                scale_divisor=scale_divisor,
                allow_negative=allow_negative,
                yield_between_chunks=True,
            )
        except GreenelyAuthError as err:
            _LOGGER.warning(
                "Stopping background Greenely statistics backfill for %s due to authentication error: %s",
                statistic_id,
                err,
            )
            return
        except (GreenelyConnectionError, UpdateFailed) as err:
            _LOGGER.warning(
                "Background Greenely statistics backfill for %s failed: %s",
                statistic_id,
                err,
            )
            self._backfill_scheduled.discard(statistic_id)
            return

        if existing_start_utc is None:
            existing_start_utc = (
                datetime(
                    recent_start.year,
                    recent_start.month,
                    recent_start.day,
                    tzinfo=local_tz,
                ).astimezone(UTC)
                - timedelta(days=1)
            )

        async with self._stats_lock:
            current_hour_utc = dt_util.now(local_tz).astimezone(UTC).replace(
                minute=0, second=0, microsecond=0
            )
            existing_period = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                existing_start_utc,
                None,
                {statistic_id},
                "hour",
                None,
                {"sum"},
            )
            existing_rows = extract_hourly_sums(existing_period, statistic_id)
            if not existing_rows:
                if require_existing_rows:
                    _LOGGER.warning(
                        "Skipping extended Greenely statistics backfill for %s: unable to load existing statistics",
                        statistic_id,
                    )
                    self._backfill_scheduled.discard(statistic_id)
                    return
                existing_rows = self._initial_written_rows.get(statistic_id, [])

            shifted_stats = build_backfill_shifted_statistic_data(
                historical_entries,
                existing_rows,
                max_start_utc=current_hour_utc,
            )
            if shifted_stats:
                async_add_external_statistics(self.hass, metadata, shifted_stats)
                if not existing_rows:
                    written_latest_ts = int(shifted_stats[-1]["start"].timestamp())
                    self._pending_initial_import[statistic_id] = (
                        written_latest_ts,
                        time.monotonic(),
                    )
                _LOGGER.info(
                    "Completed background backfill of %s historical statistics entries for %s",
                    len(shifted_stats),
                    statistic_id,
                )
            self._backfill_completed.add(statistic_id)
            self._record_backfill_watermark(
                value_key, historical_start, reset=reset_watermark
            )
            self._initial_written_rows.pop(statistic_id, None)

    async def _async_fetch_chunked_hourly(
        self,
        fetch_fn: Callable[
            [date, date], Awaitable[dict[str, Any] | list[dict[str, Any]] | None]
        ],
        start_date: date,
        end_date: date,
        value_key: str,
        local_tz: tzinfo,
        scale_divisor: float = ENERGY_SCALE_DIVISOR,
        allow_negative: bool = False,
        *,
        yield_between_chunks: bool = False,
    ) -> list[tuple[datetime, float]]:
        """Fetch hourly data in bounded date chunks and merge chronologically."""
        merged: dict[datetime, float] = {}
        chunk_start = start_date

        while chunk_start < end_date:
            chunk_end = min(chunk_start + timedelta(days=MAX_FETCH_CHUNK_DAYS), end_date)
            response = await fetch_fn(chunk_start, chunk_end)
            if response is None:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="hourly_data_fetch_failed",
                    translation_placeholders={
                        "start_date": chunk_start.isoformat(),
                        "end_date": chunk_end.isoformat(),
                    },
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
            if yield_between_chunks and chunk_start < end_date:
                await asyncio.sleep(0)

        return sorted(merged.items(), key=lambda pair: pair[0])

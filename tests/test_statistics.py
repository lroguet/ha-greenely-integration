"""Unit tests for Greenely Energy hourly Long-Term Statistics."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
import importlib
import itertools
from types import MappingProxyType
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from tests.common import HELSINKI, STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import HELSINKI, STOCKHOLM, install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

api_mod = importlib.import_module("custom_components.greenely_energy.api")
coord_mod = importlib.import_module("custom_components.greenely_energy.coordinator")
stats_mod = importlib.import_module("custom_components.greenely_energy.statistics")


class TestStatisticsHelpers(unittest.TestCase):
    """Tests for timestamp parsing, DST handling, and StatisticData construction."""

    def test_sanitize_and_make_statistic_id(self) -> None:
        self.assertEqual(
            stats_mod.make_statistic_id("12345", "electricity_consumption"),
            "greenely_energy:12345_electricity_consumption",
        )
        self.assertEqual(
            stats_mod.make_statistic_id("My-Facility #1", "electricity_consumption"),
            "greenely_energy:my_facility_1_electricity_consumption",
        )

    def test_build_energy_metadata_modern(self) -> None:
        meta = stats_mod.build_energy_metadata(
            "greenely_energy:123_electricity_consumption",
            "Greenely Energy 123 Electricity Consumption",
        )
        self.assertEqual(meta["source"], "greenely_energy")
        self.assertEqual(
            meta["statistic_id"], "greenely_energy:123_electricity_consumption"
        )
        self.assertEqual(meta["unit_of_measurement"], "kWh")
        self.assertEqual(meta["unit_class"], "energy")
        self.assertTrue(meta["has_sum"])
        self.assertEqual(meta["mean_type"], 0)
        self.assertNotIn("has_mean", meta)

    def test_build_cost_metadata_modern(self) -> None:
        meta = stats_mod.build_cost_metadata(
            "greenely_energy:123_electricity_cost",
            "Greenely Energy 123 Electricity Cost",
            currency="SEK",
        )
        self.assertEqual(meta["source"], "greenely_energy")
        self.assertEqual(meta["statistic_id"], "greenely_energy:123_electricity_cost")
        self.assertEqual(meta["unit_of_measurement"], "SEK")
        self.assertIsNone(meta["unit_class"])
        self.assertTrue(meta["has_sum"])
        self.assertEqual(meta["mean_type"], 0)
        self.assertNotIn("has_mean", meta)

    def test_parse_hourly_cost_entries_allows_negative_spot_prices(self) -> None:
        response = {
            "0": {"localtime": "2026-11-27 00:00", "cost": 150000},
            "1": {"localtime": "2026-11-27 01:00", "cost": -25000},
            "2": {"localtime": "2026-11-27 02:00", "cost": None},
        }
        entries = stats_mod.parse_hourly_entries(
            response,
            "cost",
            STOCKHOLM,
            scale_divisor=stats_mod.COST_SCALE_DIVISOR,
            allow_negative=True,
        )
        self.assertEqual(
            entries,
            [
                (datetime(2026, 11, 26, 23, 0, tzinfo=UTC), 1.5),
                (datetime(2026, 11, 27, 0, 0, tzinfo=UTC), -0.25),
            ],
        )
        rows = stats_mod.build_statistic_data(entries, None, 0.0)
        self.assertEqual(rows[-1]["sum"], 1.25)

    def test_parse_hourly_entries_dst_spring_and_fall(self) -> None:
        response = {
            "0": {"localtime": "2026-03-29 01:00", "usage": 817},
            "1": {"localtime": "2026-03-29 03:00", "usage": 823},
            "2": {"localtime": "2026-10-25 01:00", "usage": 1000},
            "3": {"localtime": "2026-10-25 02:00", "usage": 1200},  # CEST (+02:00)
            "4": {"localtime": "2026-10-25 02:00", "usage": 1300},  # CET (+01:00)
            "5": {"localtime": "2026-10-25 03:00", "usage": 1400},
            "6": {"localtime": "2026-10-25 04:00", "usage": None},
            "7": {"localtime": "2026-10-25 05:00", "usage": 500, "is_complete": False},
        }
        entries = stats_mod.parse_hourly_entries(response, "usage", STOCKHOLM)
        self.assertEqual(
            entries,
            [
                (datetime(2026, 3, 29, 0, 0, tzinfo=UTC), 0.817),
                (datetime(2026, 3, 29, 1, 0, tzinfo=UTC), 0.823),
                (datetime(2026, 10, 24, 23, 0, tzinfo=UTC), 1.0),
                (datetime(2026, 10, 25, 0, 0, tzinfo=UTC), 1.2),
                (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), 1.3),
                (datetime(2026, 10, 25, 2, 0, tzinfo=UTC), 1.4),
            ],
        )
        # Verify summing all local hours on DST fall-back day (25h day)
        self.assertEqual(
            stats_mod.sum_entries_for_local_date(entries, date(2026, 10, 25), STOCKHOLM),
            4.9,
        )

    def test_timestamp_helpers_and_parse_hourly_entries_defensive_cases(self) -> None:
        self.assertIsNone(stats_mod._parse_epoch_value(True))
        self.assertEqual(
            stats_mod._parse_epoch_value(1700000000),
            datetime.fromtimestamp(1700000000, tz=UTC),
        )
        self.assertEqual(
            stats_mod._parse_epoch_value(1700000000000),
            datetime.fromtimestamp(1700000000, tz=UTC),
        )
        self.assertIsNone(stats_mod._parse_epoch_value(12345))

        self.assertIsNone(stats_mod._parse_aware_iso("   "))
        self.assertIsNone(stats_mod._parse_aware_iso("2026-11-27T12:00:00"))

        self.assertIsNone(stats_mod._parse_naive_localtime(123))
        self.assertIsNone(stats_mod._parse_naive_localtime("not-a-date"))

        # Invalid top-level response type -> empty list
        self.assertEqual(
            stats_mod.parse_hourly_entries("unexpected", "usage", STOCKHOLM),  # type: ignore[arg-type]
            [],
        )

        # List payload with defensive edge cases
        list_payload = [
            "not-a-dict",
            {"localtime": "bad-date", "usage": 1000},
            {"localtime": "2026-11-27 12:30", "usage": 1000},  # non-hourly
            {"localtime": "2026-11-27 13:00", "usage": "bad-number"},
            {"localtime": "2026-11-27 14:00", "usage": -500},  # negative skipped
            {"localtime": "2026-11-27 15:00", "usage": 1200},
        ]
        self.assertEqual(
            stats_mod.parse_hourly_entries(list_payload, "usage", STOCKHOLM),
            [(datetime(2026, 11, 27, 14, 0, tzinfo=UTC), 1.2)],
        )

    def test_parse_hourly_entries_epoch_and_iso_utc_keys(self) -> None:
        ts1 = int(datetime(2026, 10, 25, 0, 0, tzinfo=UTC).timestamp())
        ts2 = int(datetime(2026, 10, 25, 1, 0, tzinfo=UTC).timestamp())
        response = {
            str(ts1): {"localtime": "2026-10-25 02:00", "usage": 1200},
            str(ts2): {"localtime": "2026-10-25 02:00", "usage": 1300},
            "2026-10-25T02:00:00Z": {"localtime": "2026-10-25 03:00", "usage": 1400},
        }
        entries = stats_mod.parse_hourly_entries(response, "usage", STOCKHOLM)
        self.assertEqual(
            entries,
            [
                (datetime(2026, 10, 25, 0, 0, tzinfo=UTC), 1.2),
                (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), 1.3),
                (datetime(2026, 10, 25, 2, 0, tzinfo=UTC), 1.4),
            ],
        )

    def test_build_statistic_data_initial_and_incremental(self) -> None:
        entries = [
            (datetime(2025, 11, 27, 23, 0, tzinfo=UTC), 0.866),
            (datetime(2025, 11, 28, 0, 0, tzinfo=UTC), 0.91),
            (datetime(2025, 11, 28, 1, 0, tzinfo=UTC), 0.889),
        ]

        initial = stats_mod.build_statistic_data(entries[:2], None, 0.0)
        self.assertEqual(len(initial), 3)  # anchor + 2 hours
        self.assertEqual(initial[0]["start"], datetime(2025, 11, 27, 22, 0, tzinfo=UTC))
        self.assertEqual(initial[0]["sum"], 0.0)
        self.assertEqual(initial[1]["sum"], 0.866)
        self.assertEqual(initial[2]["sum"], 1.776)

        last_ts = int(initial[-1]["start"].timestamp())
        incremental = stats_mod.build_statistic_data(entries, last_ts, initial[-1]["sum"])
        self.assertEqual(len(incremental), 1)
        self.assertEqual(incremental[0]["start"], datetime(2025, 11, 28, 1, 0, tzinfo=UTC))
        self.assertEqual(incremental[0]["sum"], 2.665)

        self.assertEqual(
            stats_mod.build_statistic_data(
                entries,
                int(incremental[-1]["start"].timestamp()),
                incremental[-1]["sum"],
            ),
            [],
        )

    def test_compute_poll_jitter_seconds(self) -> None:
        j_int = stats_mod.compute_poll_jitter_seconds(196202)
        j_str = stats_mod.compute_poll_jitter_seconds("196202")
        self.assertEqual(j_int, j_str)
        self.assertGreaterEqual(j_int, 0)
        self.assertLess(j_int, stats_mod.STATISTICS_JITTER_MAX_SECONDS)

        distinct = {
            stats_mod.compute_poll_jitter_seconds(fid)
            for fid in ("42", "999", "196202", "facility-a", "facility-b")
        }
        self.assertGreater(len(distinct), 1)

    def test_compute_next_statistics_update_interval(self) -> None:
        # Caught up / >1h behind -> always next hour's :15 + jitter
        for minute in (3, 15, 59):
            now = datetime(2026, 12, 9, 16, minute, 0, tzinfo=STOCKHOLM)
            expected = timedelta(hours=1, minutes=15 - minute)
            self.assertEqual(
                stats_mod.compute_next_statistics_update_interval(
                    now, is_single_hour_behind=False, jitter_seconds=0
                ),
                expected,
            )

        # Single hour behind early in hour (>= 5 min before :15) -> :15 + jitter
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 3, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=0,
            ),
            timedelta(minutes=12),
        )

        # Single hour behind within < 5 min of :15 or right after :15 -> :35 + jitter
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 14, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=0,
            ),
            timedelta(minutes=21),
        )
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 15, 2, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=0,
            ),
            timedelta(minutes=19, seconds=58),
        )

        # Single hour behind within < 5 min of :35 or after :35 -> next hour :15 + jitter
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 33, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=0,
            ),
            timedelta(minutes=42),
        )
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 35, 2, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=0,
            ),
            timedelta(minutes=39, seconds=58),
        )

        # Non-zero jitter shifts primary, retry, and next-hour targets identically
        jitter = 73
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 3, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=jitter,
            ),
            timedelta(minutes=12, seconds=jitter),
        )
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 15, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=True,
                jitter_seconds=jitter,
            ),
            timedelta(minutes=20, seconds=jitter),
        )
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 12, 9, 16, 15, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=False,
                jitter_seconds=jitter,
            ),
            timedelta(hours=1, seconds=jitter),
        )

        # DST spring-forward (2026-03-29 01:15+01:00 -> 03:15+02:00 is 1h in UTC)
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 3, 29, 1, 15, 0, tzinfo=STOCKHOLM),
                is_single_hour_behind=False,
                jitter_seconds=0,
            ),
            timedelta(hours=1),
        )
        # DST fall-back (2026-10-25 02:15+02:00 -> 02:15+01:00 -> 03:15+01:00)
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 10, 25, 2, 15, 0, fold=0, tzinfo=STOCKHOLM),
                is_single_hour_behind=False,
                jitter_seconds=0,
            ),
            timedelta(hours=1),
        )
        self.assertEqual(
            stats_mod.compute_next_statistics_update_interval(
                datetime(2026, 10, 25, 2, 15, 0, fold=1, tzinfo=STOCKHOLM),
                is_single_hour_behind=False,
                jitter_seconds=0,
            ),
            timedelta(hours=1),
        )

    def test_extract_hourly_sums_window_selection_and_gap_detection(self) -> None:
        self.assertEqual(stats_mod.RECONCILE_LOOKBACK_DAYS, 7)

        self.assertEqual(stats_mod.extract_hourly_sums(None, "s1"), [])
        self.assertEqual(stats_mod.extract_hourly_sums({}, "s1"), [])
        self.assertEqual(stats_mod.extract_hourly_sums({"s1": []}, "s1"), [])

        dt_0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
        dt_1 = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
        dt_2 = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
        period_stats = {
            "s1": [
                {"start": dt_2, "sum": 3.5},
                {"start": int(dt_0.timestamp()), "sum": 1},
                {"start": float(dt_1.timestamp()), "sum": 2.25},
                {"start": int(dt_1.timestamp()), "sum": 2.5},  # duplicate overrides
                {"start": True, "sum": 9.9},
                {"start": "bad", "sum": 9.9},
                {"start": int(dt_2.timestamp()) + 3600, "sum": None},
                {"start": int(dt_2.timestamp()) + 7200, "sum": True},
                {"start": int(dt_2.timestamp()) + 10800, "sum": "nan"},
                {"start": int(dt_2.timestamp()) + 14400, "sum": float("nan")},
                {"start": int(dt_2.timestamp()) + 18000, "sum": float("inf")},
                {"start": int(dt_2.timestamp()) + 21600, "sum": float("-inf")},
            ]
        }
        extracted = stats_mod.extract_hourly_sums(period_stats, "s1")
        self.assertEqual(
            extracted,
            [
                (int(dt_0.timestamp()), 1.0),
                (int(dt_1.timestamp()), 2.5),
                (int(dt_2.timestamp()), 3.5),
            ],
        )

        # Accepts read-only Mapping / Sequence inputs (e.g. HA Recorder StatisticsRow)
        readonly_stats = MappingProxyType(
            {
                "s1": (
                    MappingProxyType({"start": int(dt_0.timestamp()), "sum": 1.25}),
                )
            }
        )
        self.assertEqual(
            stats_mod.extract_hourly_sums(readonly_stats, "s1"),
            [(int(dt_0.timestamp()), 1.25)],
        )
        self.assertEqual(
            stats_mod.extract_last_stat(readonly_stats, "s1"),
            (int(dt_0.timestamp()), 1.25),
        )

        self.assertEqual(
            stats_mod.select_reconcile_window([], int(dt_1.timestamp())), []
        )
        # Anchors on the latest row strictly before reconcile_start_ts
        self.assertEqual(
            stats_mod.select_reconcile_window(extracted, int(dt_2.timestamp())),
            extracted[1:],
        )
        # Young installation: all rows >= reconcile_start_ts -> keep index 0 as anchor
        self.assertEqual(
            stats_mod.select_reconcile_window(extracted, int(dt_0.timestamp())),
            extracted,
        )
        # Stale history: all rows < reconcile_start_ts -> keep last row as anchor
        self.assertEqual(
            stats_mod.select_reconcile_window(extracted, int(dt_2.timestamp()) + 3600),
            extracted[-1:],
        )

        # Gap detection on empty, single-row, contiguous (including DST), and gapped
        self.assertFalse(stats_mod.has_hourly_gap([]))
        self.assertFalse(stats_mod.has_hourly_gap([(int(dt_0.timestamp()), 1.0)]))

        spring_0 = int(datetime(2026, 3, 29, 0, 0, tzinfo=UTC).timestamp())
        spring_1 = int(datetime(2026, 3, 29, 1, 0, tzinfo=UTC).timestamp())
        self.assertFalse(
            stats_mod.has_hourly_gap([(spring_0, 1.0), (spring_1, 2.0)])
        )

        fall_0 = int(datetime(2026, 10, 25, 0, 0, tzinfo=UTC).timestamp())
        fall_1 = int(datetime(2026, 10, 25, 1, 0, tzinfo=UTC).timestamp())
        fall_2 = int(datetime(2026, 10, 25, 2, 0, tzinfo=UTC).timestamp())
        self.assertFalse(
            stats_mod.has_hourly_gap(
                [(fall_0, 1.0), (fall_1, 2.0), (fall_2, 3.0)]
            )
        )
        self.assertTrue(
            stats_mod.has_hourly_gap([(fall_0, 1.0), (fall_2, 3.0)])
        )

    def test_build_reconciled_statistic_data(self) -> None:
        h0 = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)
        h1 = datetime(2026, 12, 6, 6, 0, tzinfo=UTC)
        h2 = datetime(2026, 12, 6, 7, 0, tzinfo=UTC)
        h3 = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
        h4 = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)

        # Empty stored_sums returns []
        self.assertEqual(
            stats_mod.build_reconciled_statistic_data([(h1, 1.0)], []), []
        )

        # Stored sums with only anchor and no valid api entries returns []
        self.assertEqual(
            stats_mod.build_reconciled_statistic_data(
                [(h0, 1.0), (h2, 1.0)],
                [(int(h0.timestamp()), 5.0)],
                max_start_utc=h2,
            ),
            [],
        )

        stored_contiguous = [
            (int(h0.timestamp()), 10.0),
            (int(h1.timestamp()), 11.5),
            (int(h2.timestamp()), 12.0),
        ]

        # No changes (including float noise within STATISTIC_VALUE_TOLERANCE) -> []
        entries_unchanged = [
            (h0, 99.0),  # <= anchor_ts, ignored
            (h1, 1.5 + 1e-7),
            (h2, 0.5 - 1e-7),
            (h3, 2.0),  # >= max_start_utc, ignored
        ]
        self.assertEqual(
            stats_mod.build_reconciled_statistic_data(
                entries_unchanged, stored_contiguous, max_start_utc=h3
            ),
            [],
        )

        # Normal append of 1 new hour emits only that 1 row
        appended = stats_mod.build_reconciled_statistic_data(
            [(h1, 1.5), (h2, 0.5), (h3, 2.25)],
            stored_contiguous,
            max_start_utc=h4,
        )
        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0]["start"], h3)
        self.assertEqual(appended[0]["sum"], 14.25)
        self.assertEqual(appended[0]["state"], 14.25)

        # Filling a missing middle hour (including 0.0 usage) shifts downstream sums
        stored_with_gap = [
            (int(h0.timestamp()), 10.0),
            (int(h1.timestamp()), 11.5),
            # h2 missing
            (int(h3.timestamp()), 13.0),  # delta = 1.5
        ]
        filled_zero = stats_mod.build_reconciled_statistic_data(
            [(h1, 1.5), (h2, 0.0), (h3, 1.5)],
            stored_with_gap,
            max_start_utc=h4,
        )
        self.assertEqual(
            [(row["start"], row["sum"]) for row in filled_zero],
            [(h2, 11.5), (h3, 13.0)],
        )

        filled_nonzero = stats_mod.build_reconciled_statistic_data(
            [(h1, 1.5), (h2, 1.2), (h3, 1.5)],
            stored_with_gap,
            max_start_utc=h4,
        )
        self.assertEqual(
            [(row["start"], row["sum"]) for row in filled_nonzero],
            [(h2, 12.7), (h3, 14.2)],
        )

        # Revising a past hour (including negative cost) shifts from revised hour onward
        revised = stats_mod.build_reconciled_statistic_data(
            [(h1, 1.5), (h2, -0.25)],
            stored_contiguous,
            max_start_utc=h3,
        )
        self.assertEqual(
            [(row["start"], row["sum"]) for row in revised],
            [(h2, 11.25)],
        )

        # Transient API omission of already-stored hour preserves stored delta
        self.assertEqual(
            stats_mod.build_reconciled_statistic_data(
                [(h2, 0.5)],  # h1 omitted by API
                stored_contiguous,
                max_start_utc=h3,
            ),
            [],
        )
        omitted_then_append = stats_mod.build_reconciled_statistic_data(
            [(h2, 0.5), (h3, 1.0)],
            stored_contiguous,
            max_start_utc=h4,
        )
        self.assertEqual(
            [(row["start"], row["sum"]) for row in omitted_then_append],
            [(h3, 13.0)],
        )

    def test_build_backfill_shifted_statistic_data(self) -> None:
        h0 = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)
        h1 = datetime(2026, 11, 20, 1, 0, tzinfo=UTC)
        h2 = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
        h3 = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
        h4 = datetime(2026, 11, 20, 4, 0, tzinfo=UTC)
        h5 = datetime(2026, 11, 20, 5, 0, tzinfo=UTC)

        # 1. Empty existing_rows delegates to build_statistic_data (including max_start_utc)
        delegated = stats_mod.build_backfill_shifted_statistic_data(
            [(h1, 2.0), (h0, 1.0), (h2, 3.0)],
            [],
            max_start_utc=h2,
        )
        self.assertEqual(
            [(row["start"], row["state"], row["sum"]) for row in delegated],
            [
                (h0 - timedelta(hours=1), 0.0, 0.0),
                (h0, 1.0, 1.0),
                (h1, 3.0, 3.0),
            ],
        )

        # 2. Non-empty existing_rows (with anchor 0.0) + earlier historical entries + overlap excluded
        existing_with_anchor = [
            (int(h2.timestamp()), 0.0),
            (int(h3.timestamp()), 1.5),
            (int(h4.timestamp()), 3.25),
            (int(h5.timestamp()), 4.0),
        ]
        historical_with_overlap = [
            (h1, 2.5),
            (h0, 1.25),
            (h2, 9.99),  # == first_existing_ts, must be excluded
            (h3, 8.88),  # > first_existing_ts, must be excluded
        ]
        merged = stats_mod.build_backfill_shifted_statistic_data(
            historical_with_overlap,
            existing_with_anchor,
        )
        # Anchor(h0-1h) + h0 + h1 (3 historical rows) + 4 shifted existing rows = 7 rows
        self.assertEqual(len(merged), 7)
        historical_part = merged[:3]
        shifted_part = merged[3:]
        self.assertEqual(
            [(row["start"], row["sum"]) for row in historical_part],
            [
                (h0 - timedelta(hours=1), 0.0),
                (h0, 1.25),
                (h1, 3.75),
            ],
        )
        self.assertEqual(
            [(row["start"], row["state"], row["sum"]) for row in shifted_part],
            [
                (h2, 0.0, 3.75),
                (h3, 1.5, 5.25),
                (h4, 1.75, 7.0),
                (h5, 0.75, 7.75),
            ],
        )
        # Zero discontinuity across boundary and every shifted step matches its delta
        self.assertEqual(
            round(shifted_part[0]["sum"] - historical_part[-1]["sum"], 6),
            shifted_part[0]["state"],
        )
        for prev_row, curr_row in itertools.pairwise(shifted_part):
            self.assertEqual(
                round(curr_row["sum"] - prev_row["sum"], 6),
                curr_row["state"],
            )

        # 3. Non-empty existing_rows starting directly at non-zero cumulative sum
        existing_no_anchor = [
            (int(h3.timestamp()), 1.5),
            (int(h4.timestamp()), 3.5),
        ]
        merged_no_anchor = stats_mod.build_backfill_shifted_statistic_data(
            [(h0, 2.0), (h1, 1.0)],
            existing_no_anchor,
        )
        hist_no_anchor = merged_no_anchor[:3]
        shift_no_anchor = merged_no_anchor[3:]
        self.assertEqual(hist_no_anchor[-1]["sum"], 3.0)
        self.assertEqual(
            [(row["start"], row["state"], row["sum"]) for row in shift_no_anchor],
            [
                (h3, 1.5, 4.5),
                (h4, 2.0, 6.5),
            ],
        )
        self.assertEqual(
            round(shift_no_anchor[0]["sum"] - hist_no_anchor[-1]["sum"], 6),
            shift_no_anchor[0]["state"],
        )

        # 4. No earlier historical entries -> []
        self.assertEqual(
            stats_mod.build_backfill_shifted_statistic_data([], existing_with_anchor),
            [],
        )
        self.assertEqual(
            stats_mod.build_backfill_shifted_statistic_data(
                [(h2, 1.0), (h3, 2.0)],
                existing_with_anchor,
            ),
            [],
        )

        # 5. max_start_utc filtering on historical entries
        filtered_by_max = stats_mod.build_backfill_shifted_statistic_data(
            [(h0, 1.0), (h1, 2.0)],
            existing_with_anchor,
            max_start_utc=h1,
        )
        self.assertEqual(
            [(row["start"], row["state"], row["sum"]) for row in filtered_by_max],
            [
                (h0 - timedelta(hours=1), 0.0, 0.0),
                (h0, 1.0, 1.0),
                (h2, 0.0, 1.0),
                (h3, 1.5, 2.5),
                (h4, 1.75, 4.25),
                (h5, 0.75, 5.0),
            ],
        )
        # All earlier historical entries excluded by max_start_utc -> []
        self.assertEqual(
            stats_mod.build_backfill_shifted_statistic_data(
                [(h0, 1.0), (h1, 2.0)],
                existing_with_anchor,
                max_start_utc=h0,
            ),
            [],
        )

        # 6. Negative cost values (spot price credits) preserved accurately across shift
        negative_historical = [(h0, 0.5), (h1, -1.75)]  # offset = -1.25
        negative_existing = [
            (int(h2.timestamp()), 0.0),
            (int(h3.timestamp()), -0.4),
            (int(h4.timestamp()), 0.85),
        ]
        merged_negative = stats_mod.build_backfill_shifted_statistic_data(
            negative_historical,
            negative_existing,
        )
        self.assertEqual(
            [(row["start"], row["state"], row["sum"]) for row in merged_negative],
            [
                (h0 - timedelta(hours=1), 0.0, 0.0),
                (h0, 0.5, 0.5),
                (h1, -1.25, -1.25),
                (h2, 0.0, -1.25),
                (h3, -0.4, -1.65),
                (h4, 1.25, -0.4),
            ],
        )
        neg_hist = merged_negative[:3]
        neg_shifted = merged_negative[3:]
        self.assertEqual(
            round(neg_shifted[0]["sum"] - neg_hist[-1]["sum"], 6),
            neg_shifted[0]["state"],
        )
        for prev_row, curr_row in itertools.pairwise(neg_shifted):
            self.assertEqual(
                round(curr_row["sum"] - prev_row["sum"], 6),
                curr_row["state"],
            )


class TestStatisticsCoordinator(unittest.TestCase):
    """Tests for chunked backfill, yesterday total, up-to-date skip, and errors."""

    def test_initial_chunked_backfill_yesterday_total_and_up_to_date_skip(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()

        requested_chunks: list[tuple[date, date]] = []

        def fake_get_hourly_usage(start: date, end: date):
            requested_chunks.append((start, end))
            if end == date(2026, 11, 29):
                return {
                    "0": {"localtime": "2026-11-27 22:00", "usage": 1100},
                    "1": {"localtime": "2026-11-27 23:00", "usage": 1400},
                    "2": {"localtime": "2026-11-28 12:00", "usage": 1000},
                    "3": {"localtime": "2026-11-28 13:00", "usage": 2500},
                    # In-progress current hour (14:00 CET at 14:51) must be excluded:
                    "4": {"localtime": "2026-11-28 14:00", "usage": 400},
                    # Future hour must be excluded:
                    "5": {"localtime": "2026-11-28 15:00", "usage": None},
                }
            if end == date(2026, 11, 21):
                return {
                    "0": {"localtime": "2026-11-19 22:00", "usage": 2000},
                    "1": {"localtime": "2026-11-19 23:00", "usage": 3000},
                }
            return {}

        api.async_get_hourly_usage.side_effect = fake_get_hourly_usage
        api.async_get_hourly_cost.return_value = {}

        from homeassistant.config_entries import ConfigEntry

        entry = ConfigEntry()
        entry.data = {"email": "a@b.se", "password": "pw", "facility_id": 999}
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
            config_entry=entry,
        )

        fixed_now = datetime(2026, 11, 28, 14, 51, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        async def _run_initial_and_background():
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "statistics_during_period", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
            ):
                data = await coord.async_refresh()
                # Synchronous initial sync only fetched the recent 7-day window (1 chunk!)
                self.assertEqual(
                    requested_chunks, [(date(2026, 11, 21), date(2026, 11, 29))]
                )
                self.assertTrue(coord._backfill_tasks)
                # Await background historical backfill tasks
                await asyncio.gather(*coord._backfill_tasks)
                return data

        data = asyncio.run(_run_initial_and_background())

        # Initial 7-day chunk + 4 historical chunks covering 358 days (Nov 28 2025 -> Nov 21 2026)
        self.assertEqual(len(requested_chunks), 5)
        self.assertEqual(requested_chunks[0], (date(2026, 11, 21), date(2026, 11, 29)))
        self.assertEqual(requested_chunks[1][0], date(2025, 11, 28))
        self.assertEqual(requested_chunks[-1][1], date(2026, 11, 21))

        # Yesterday (Nov 27) total derived from hourly entries without extra API calls!
        self.assertEqual(data.yesterday_date, date(2026, 11, 27))
        self.assertEqual(data.yesterday_usage_kwh, 2.5)

        # Two writes: initial 7-day sync + shifted historical backfill (continuous cumulative sums!)
        self.assertEqual(add_mock.call_count, 2)
        _, metadata, rows = add_mock.call_args_list[0].args
        self.assertEqual(
            metadata["statistic_id"], "greenely_energy:999_electricity_consumption"
        )
        # Anchor + Nov 27 (22:00, 23:00) + Nov 28 (12:00, 13:00); 14:00 excluded!
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[-1]["start"], datetime(2026, 11, 28, 12, 0, tzinfo=UTC))
        self.assertEqual(rows[-1]["sum"], 6.0)

        # Second write merged historical (2.0 + 3.0 = 5.0 kWh) before initial rows (+6.0 -> 11.0 kWh)
        _, _, shifted_rows = add_mock.call_args_list[1].args
        self.assertEqual(shifted_rows[-1]["start"], datetime(2026, 11, 28, 12, 0, tzinfo=UTC))
        self.assertEqual(shifted_rows[-1]["sum"], 11.0)
        self.assertFalse(coord._backfill_tasks)

        # Fresh coordinator (simulating HA restart) when already caught up:
        # skips API call AND falls back to recorder statistics_during_period for yesterday!
        api.async_get_hourly_usage.reset_mock()
        add_mock.reset_mock()
        last_ts = rows[-1]["start"].timestamp()

        fresh_coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
            config_entry=entry,
        )
        def fake_period_stats(
            _hass, _start, _end, _stat_ids, period, _units, types_arg
        ):
            if period == "hour" and "sum" in types_arg:
                hourly_rows = []
                running = 0.0
                start_dt = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)
                while start_dt <= rows[-1]["start"]:
                    running += 0.5
                    hourly_rows.append({"start": start_dt, "sum": running})
                    start_dt += timedelta(hours=1)
                return {"greenely_energy:999_electricity_consumption": hourly_rows}
            return {
                "greenely_energy:999_electricity_consumption": [{"change": 33.094}]
            }

        period_mock = MagicMock(side_effect=fake_period_stats)

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                return_value={
                    "greenely_energy:999_electricity_consumption": [
                        {"start": last_ts, "sum": 6.0}
                    ]
                },
            ),
            patch.object(coord_mod, "statistics_during_period", period_mock),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            restarted_data = asyncio.run(fresh_coord.async_refresh())

        api.async_get_hourly_usage.assert_not_called()
        add_mock.assert_not_called()
        self.assertEqual(period_mock.call_count, 2)  # hour(usage), hour(yesterday)
        self.assertEqual(restarted_data.yesterday_usage_kwh, 33.094)
        self.assertEqual(restarted_data.yesterday_date, date(2026, 11, 27))

    def test_reconciles_delayed_missing_hour_when_latest_hour_is_caught_up(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()

        # Scenario: 2026-12-07 14:30 CET. Yesterday 07:00-08:00 CET was missing until now,
        # while 08:00 CET onward and today's completed hours (up to 13:00 CET) are already in LTS.
        fixed_now = datetime(2026, 12, 7, 14, 30, tzinfo=STOCKHOLM)
        anchor_local = datetime(2026, 12, 6, 5, 0, tzinfo=STOCKHOLM)
        missing_local = datetime(2026, 12, 6, 7, 0, tzinfo=STOCKHOLM)
        last_completed_local = datetime(2026, 12, 7, 13, 0, tzinfo=STOCKHOLM)

        stored_usage_rows: list[dict] = []
        stored_cost_rows: list[dict] = []
        api_usage_data: dict[str, dict] = {}
        api_cost_data: dict[str, dict] = {}

        usage_sum = 9.0
        cost_sum = 18.0
        cur_local = anchor_local
        idx = 0
        while cur_local <= last_completed_local:
            localtime_str = cur_local.strftime("%Y-%m-%d %H:%M")
            cur_utc = cur_local.astimezone(UTC)
            if cur_local == missing_local:
                api_usage_data[str(idx)] = {"localtime": localtime_str, "usage": 1200}
                api_cost_data[str(idx)] = {"localtime": localtime_str, "cost": 180000}
            else:
                usage_wh = 1000 if cur_local != datetime(2026, 12, 6, 8, 0, tzinfo=STOCKHOLM) else 2500
                cost_raw = 200000
                usage_sum = round(usage_sum + usage_wh / 1000.0, 6)
                cost_sum = round(cost_sum + cost_raw / 100000.0, 6)
                stored_usage_rows.append({"start": cur_utc, "sum": usage_sum})
                stored_cost_rows.append({"start": cur_utc, "sum": cost_sum})
                api_usage_data[str(idx)] = {"localtime": localtime_str, "usage": usage_wh}
                api_cost_data[str(idx)] = {"localtime": localtime_str, "cost": cost_raw}
            idx += 1
            cur_local = (cur_utc + timedelta(hours=1)).astimezone(STOCKHOLM)

        api.async_get_hourly_usage.return_value = api_usage_data
        api.async_get_hourly_cost.return_value = api_cost_data

        consumption_id = "greenely_energy:196202_electricity_consumption"
        cost_id = "greenely_energy:196202_electricity_cost"

        def fake_period_stats(
            _hass, _start, _end, stat_ids, period, _units, _types
        ):
            stat_id = next(iter(stat_ids))
            if period == "day":
                return {
                    stat_id: [
                        {"start": datetime(2025, 12, 1, 0, 0, tzinfo=UTC), "sum": 0.0}
                    ]
                }
            if stat_id == consumption_id:
                return {consumption_id: stored_usage_rows}
            return {cost_id: stored_cost_rows}

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="196202",
            backfill_days=365,
        )
        add_mock = MagicMock()

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_usage_rows[-1]]},
                    {cost_id: [stored_cost_rows[-1]]},
                ],
            ),
            patch.object(
                coord_mod, "statistics_during_period", side_effect=fake_period_stats
            ),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            data = asyncio.run(coord.async_refresh())

        # Gap detected -> did NOT skip despite last_start_ts already being 13:00 CET
        api.async_get_hourly_usage.assert_called_once()
        api.async_get_hourly_cost.assert_called_once()
        self.assertEqual(add_mock.call_count, 2)

        usage_written = add_mock.call_args_list[0].args[2]
        cost_written = add_mock.call_args_list[1].args[2]

        # Only rows from missing 07:00 CET (06:00 UTC) through 13:00 CET (12:00 UTC) rewritten
        self.assertEqual(usage_written[0]["start"], missing_local.astimezone(UTC))
        self.assertEqual(
            usage_written[-1]["start"], last_completed_local.astimezone(UTC)
        )
        # 06:00 CET was sum=11.0; +1.2 kWh at 07:00 CET -> 12.2, +2.5 at 08:00 CET -> 14.7
        self.assertEqual(usage_written[0]["sum"], 12.2)
        self.assertEqual(usage_written[1]["sum"], 14.7)
        self.assertEqual(usage_written[-1]["sum"], round(usage_sum + 1.2, 6))

        self.assertEqual(cost_written[0]["start"], missing_local.astimezone(UTC))
        self.assertEqual(cost_written[-1]["start"], last_completed_local.astimezone(UTC))
        self.assertEqual(cost_written[-1]["sum"], round(cost_sum + 1.8, 6))

        # Yesterday (2026-12-06, 05:00-23:00 in window): 17 * 1.0 + 08:00 (2.5) + 07:00 (1.2) = 20.7 kWh
        self.assertEqual(data.yesterday_date, date(2026, 12, 6))
        self.assertEqual(data.yesterday_usage_kwh, 20.7)

    def test_reconciles_revised_hour_and_appends_new_hour_in_7_day_window(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()

        # 2026-12-07 14:30 CET; LTS stored continuously up to 12:00 CET (13:00 CET is new)
        fixed_now = datetime(2026, 12, 7, 14, 30, tzinfo=STOCKHOLM)
        start_local = datetime(2026, 11, 29, 23, 0, tzinfo=STOCKHOLM)
        revised_local = datetime(2026, 12, 4, 10, 0, tzinfo=STOCKHOLM)
        last_stored_local = datetime(2026, 12, 7, 12, 0, tzinfo=STOCKHOLM)
        new_completed_local = datetime(2026, 12, 7, 13, 0, tzinfo=STOCKHOLM)

        stored_rows: list[dict] = []
        api_usage_data: dict[str, dict] = {}
        running_sum = 100.0
        cur_local = start_local
        idx = 0
        while cur_local <= new_completed_local:
            cur_utc = cur_local.astimezone(UTC)
            localtime_str = cur_local.strftime("%Y-%m-%d %H:%M")
            if cur_local <= last_stored_local:
                running_sum = round(running_sum + 1.0, 6)
                stored_rows.append({"start": cur_utc, "sum": running_sum})
            usage_wh = 1750 if cur_local == revised_local else 1000
            api_usage_data[str(idx)] = {"localtime": localtime_str, "usage": usage_wh}
            idx += 1
            cur_local = (cur_utc + timedelta(hours=1)).astimezone(STOCKHOLM)

        requested_ranges: list[tuple[date, date]] = []

        def fake_get_usage(start: date, end: date):
            requested_ranges.append((start, end))
            return api_usage_data

        api.async_get_hourly_usage.side_effect = fake_get_usage
        api.async_get_hourly_cost.return_value = {}

        consumption_id = "greenely_energy:42_electricity_consumption"
        cost_id = "greenely_energy:42_electricity_cost"

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=365,
        )
        add_mock = MagicMock()

        def fake_period_revised(_h, _s, _e, stat_ids, period, _u, _t):
            sid = next(iter(stat_ids))
            if period == "day":
                return {
                    sid: [
                        {"start": datetime(2025, 12, 1, 0, 0, tzinfo=UTC), "sum": 0.0}
                    ]
                }
            return {consumption_id: stored_rows}

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_rows[-1]]},
                    {cost_id: []},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=fake_period_revised,
            ),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord.async_refresh())

        # Lookback window anchors strictly before 2026-11-30 00:00 CET -> 2026-11-29
        self.assertEqual(requested_ranges, [(date(2026, 11, 29), date(2026, 12, 8))])

        add_mock.assert_called_once()
        written = add_mock.call_args.args[2]
        self.assertEqual(written[0]["start"], revised_local.astimezone(UTC))
        self.assertEqual(written[-1]["start"], new_completed_local.astimezone(UTC))
        # Stored running_sum at last_stored_local got +0.75 from revision plus +1.0 for 13:00
        self.assertEqual(written[-1]["sum"], round(running_sum + 1.75, 6))

    def test_reconcile_falls_back_to_append_only_when_period_stats_unavailable(
        self,
    ) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()

        fixed_now = datetime(2026, 12, 7, 14, 30, tzinfo=STOCKHOLM)
        last_stored_utc = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
        new_utc = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

        requested_ranges: list[tuple[date, date]] = []

        def fake_get_usage(start: date, end: date):
            requested_ranges.append((start, end))
            return {
                "0": {"localtime": "2026-12-07 12:00", "usage": 1000},
                "1": {"localtime": "2026-12-07 13:00", "usage": 1500},
            }

        api.async_get_hourly_usage.side_effect = fake_get_usage
        api.async_get_hourly_cost.return_value = {}

        consumption_id = "greenely_energy:42_electricity_consumption"
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=365,
        )
        add_mock = MagicMock()

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [{"start": last_stored_utc, "sum": 50.0}]},
                    {},
                ],
            ),
            patch.object(coord_mod, "statistics_during_period", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord.async_refresh())

        # Falls back to last_local_date - 1 day
        self.assertEqual(requested_ranges, [(date(2026, 12, 6), date(2026, 12, 8))])
        add_mock.assert_called_once()
        written = add_mock.call_args.args[2]
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0]["start"], new_utc)
        self.assertEqual(written[0]["sum"], 51.5)

    def test_failed_chunk_raises_update_failed_without_partial_write(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.return_value = None

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=180,
        )

        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(coord._async_update_data())

        add_mock.assert_not_called()
        self.assertFalse(coord._backfill_tasks)

        # Multi-chunk fetch failing on chunk 2 raises UpdateFailed without partial write
        api.async_get_hourly_usage.side_effect = [
            {"0": {"localtime": "2026-06-01 00:00", "usage": 500}},
            None,
        ]
        with self.assertRaises(UpdateFailed):
            asyncio.run(
                coord._async_fetch_chunked_hourly(
                    fetch_fn=api.async_get_hourly_usage,
                    start_date=date(2026, 6, 1),
                    end_date=date(2026, 11, 20),
                    value_key="usage",
                    local_tz=STOCKHOLM,
                )
            )
        add_mock.assert_not_called()

    def test_consumption_and_cost_synced_together(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.async_get_hourly_cost.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "cost": 225000}
        }

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )

        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord._async_update_data())

        self.assertEqual(add_mock.call_count, 2)
        stat_ids = [call.args[1]["statistic_id"] for call in add_mock.call_args_list]
        self.assertEqual(
            stat_ids,
            [
                "greenely_energy:42_electricity_consumption",
                "greenely_energy:42_electricity_cost",
            ],
        )
        self.assertEqual(add_mock.call_args_list[0].args[2][-1]["sum"], 1.5)
        self.assertEqual(add_mock.call_args_list[1].args[2][-1]["sum"], 2.25)

    def test_cost_fetch_failure_does_not_break_consumption_sync(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.async_get_hourly_cost.return_value = None

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )

        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord._async_update_data())

        add_mock.assert_called_once()
        self.assertEqual(
            add_mock.call_args.args[1]["statistic_id"],
            "greenely_energy:42_electricity_consumption",
        )

    def test_cost_fetch_failure_logs_once_until_recovery(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.async_get_hourly_cost.return_value = None

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        fixed_now = datetime(2026, 11, 28, 14, 0, tzinfo=STOCKHOLM)

        # First failure logs once at WARNING
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="WARNING"
            ) as cm_warn,
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(len(cm_warn.output), 1)

        # Second consecutive failure does not spam WARNING logs
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            self.assertNoLogs(
                "custom_components.greenely_energy.coordinator", level="WARNING"
            ),
        ):
            asyncio.run(coord.async_refresh())

        # Recovery logs once at INFO
        api.async_get_hourly_cost.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "cost": 225000}
        }
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="INFO"
            ) as cm_info,
        ):
            asyncio.run(coord.async_refresh())
        self.assertTrue(
            any("cost statistics" in msg and "recovered" in msg for msg in cm_info.output)
        )

    def test_auth_error_raises_config_entry_auth_failed(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.side_effect = api_mod.GreenelyAuthError("rejected")
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        with (
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            asyncio.run(coord._async_update_data())

        # Auth error surfaced during get_hourly_cost must also trigger ConfigEntryAuthFailed
        api.async_get_hourly_usage.side_effect = None
        api.async_get_hourly_usage.return_value = {}
        api.async_get_hourly_cost.side_effect = api_mod.GreenelyAuthError("rejected")
        with (
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            asyncio.run(coord._async_update_data())

    def test_connection_error_raises_update_failed(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.side_effect = api_mod.GreenelyConnectionError("timeout")
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        with (
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(coord._async_update_data())

    def test_clock_aligned_polling_and_single_hour_behind_retry(self) -> None:
        hass = HomeAssistant()
        facility_id = "42"
        jitter = stats_mod.compute_poll_jitter_seconds(facility_id)
        consumption_id = "greenely_energy:42_electricity_consumption"
        cost_id = "greenely_energy:42_electricity_cost"

        def make_hourly_rows(start_local: datetime, end_local: datetime) -> list[dict]:
            rows = []
            running = 10.0
            cur_utc = start_local.astimezone(UTC)
            end_utc = end_local.astimezone(UTC)
            while cur_utc <= end_utc:
                running = round(running + 1.0, 6)
                rows.append({"start": cur_utc, "sum": running})
                cur_utc += timedelta(hours=1)
            return rows

        # 1. Caught-up poll at 16:15 -> targets 17:15 + jitter
        now_1615 = datetime(2026, 12, 9, 16, 15, 0, tzinfo=STOCKHOLM)
        stored_1500 = make_hourly_rows(
            datetime(2026, 12, 8, 0, 0, tzinfo=STOCKHOLM),
            datetime(2026, 12, 9, 15, 0, tzinfo=STOCKHOLM),
        )
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=api, facility_id=facility_id, backfill_days=1
        )
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1500[-1]]},
                    {cost_id: [stored_1500[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1500},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1500},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(hours=1, seconds=jitter))

        # 2. At 16:15, 14:00 is stored and 15:00 is missing (null/incomplete) -> 16:35 + jitter
        stored_1400 = make_hourly_rows(
            datetime(2026, 12, 8, 0, 0, tzinfo=STOCKHOLM),
            datetime(2026, 12, 9, 14, 0, tzinfo=STOCKHOLM),
        )
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "usage": 1000},
            "1": {"localtime": "2026-12-09 15:00", "usage": None},
        }
        api.async_get_hourly_cost.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "cost": 100000},
            "1": {"localtime": "2026-12-09 15:00", "cost": 100000, "is_complete": False},
        }
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1400[-1]]},
                    {cost_id: [stored_1400[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1400},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1400},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=20, seconds=jitter))

        # 3a. Follow-up poll at 16:35 when 15:00 arrives -> 17:15 + jitter
        now_1635 = datetime(2026, 12, 9, 16, 35, 0, tzinfo=STOCKHOLM)
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "usage": 1000},
            "1": {"localtime": "2026-12-09 15:00", "usage": 1200},
        }
        api.async_get_hourly_cost.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "cost": 100000},
            "1": {"localtime": "2026-12-09 15:00", "cost": 120000},
        }
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1635),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1400[-1]]},
                    {cost_id: [stored_1400[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1400},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1400},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=40, seconds=jitter))

        # 3b. Follow-up poll at 16:35 when 15:00 is STILL missing -> 17:15 + jitter (no second retry)
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "usage": 1000},
        }
        api.async_get_hourly_cost.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "cost": 100000},
        }
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1635),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1400[-1]]},
                    {cost_id: [stored_1400[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1400},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1400},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=40, seconds=jitter))

        # 4. Early boot/reload at 16:03 when 14:00 is stored and 15:00 is missing -> 16:15 + jitter
        now_1603 = datetime(2026, 12, 9, 16, 3, 0, tzinfo=STOCKHOLM)
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1603),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1400[-1]]},
                    {cost_id: [stored_1400[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1400},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1400},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=12, seconds=jitter))

        # 5. DSO-delayed account (latest stored hour > 2h old, e.g. yesterday) -> 17:15 + jitter
        stored_yesterday = make_hourly_rows(
            datetime(2026, 12, 8, 0, 0, tzinfo=STOCKHOLM),
            datetime(2026, 12, 8, 23, 0, tzinfo=STOCKHOLM),
        )
        api.async_get_hourly_usage.return_value = {}
        api.async_get_hourly_cost.return_value = {}
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_yesterday[-1]]},
                    {cost_id: [stored_yesterday[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_yesterday},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_yesterday},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(hours=1, seconds=jitter))

        # 6a. Consumption caught up (15:00) while cost is 1h behind (14:00) -> 16:35 + jitter
        api.async_get_hourly_usage.reset_mock()
        api.async_get_hourly_cost.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "cost": 100000},
        }
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1500[-1]]},
                    {cost_id: [stored_1400[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1500},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1400},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        api.async_get_hourly_usage.assert_not_called()
        self.assertEqual(coord.update_interval, timedelta(minutes=20, seconds=jitter))

        # 6b. Consumption caught up while cost fetch fails -> 17:15 + jitter (no retry)
        api.async_get_hourly_cost.return_value = None
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [stored_1500[-1]]},
                    {cost_id: [stored_1400[-1]]},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: stored_1500},
                    {consumption_id: [{"change": 24.0}]},
                    {cost_id: stored_1400},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(hours=1, seconds=jitter))

        # 7a. Initial backfill ending at 14:00 (two_hours_ago_utc) -> 16:35 + jitter
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-12-09 14:00", "usage": 1000},
        }
        api.async_get_hourly_cost.return_value = {}
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(minutes=20, seconds=jitter))

        # 7b. Empty initial backfill (no finalized entries) -> 17:15 + jitter
        empty_coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=api, facility_id=facility_id, backfill_days=7
        )
        api.async_get_hourly_usage.return_value = {}
        api.async_get_hourly_cost.return_value = {}
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(empty_coord.async_refresh())
        self.assertEqual(empty_coord.update_interval, timedelta(hours=1, seconds=jitter))

    def test_statistics_coordinator_resets_short_update_interval_on_outage(
        self,
    ) -> None:
        hass = HomeAssistant()
        facility_id = "42"
        jitter = stats_mod.compute_poll_jitter_seconds(facility_id)
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=api, facility_id=facility_id, backfill_days=1
        )

        # Simulate a shortened interval (e.g. 5m gap before :15) followed by an outage at 16:15
        coord.update_interval = timedelta(minutes=5)
        now_1615 = datetime(2026, 12, 9, 16, 15, 0, tzinfo=STOCKHOLM)
        api.async_get_hourly_usage.side_effect = api_mod.GreenelyConnectionError("503")
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(hours=1, seconds=jitter))

        # Consumption fetch returning None (UpdateFailed) also resets to next-hour :15 + jitter
        coord.update_interval = timedelta(minutes=5)
        api.async_get_hourly_usage.side_effect = None
        api.async_get_hourly_usage.return_value = None
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1615),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(UpdateFailed),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(coord.update_interval, timedelta(hours=1, seconds=jitter))

    def test_empty_backfill_falls_back_to_recent_window_and_avoids_log_spam(
        self,
    ) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        cost_ranges: list[tuple[date, date]] = []

        def fake_get_cost(start: date, end: date):
            cost_ranges.append((start, end))
            return {}

        api.async_get_hourly_usage.return_value = {}
        api.async_get_hourly_cost.side_effect = fake_get_cost

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=api, facility_id="42", backfill_days=365
        )
        now_1 = datetime(2026, 12, 9, 16, 15, 0, tzinfo=STOCKHOLM)

        # Poll 1: empty cost history runs 7-day sync + background historical backfill once and logs INFO
        async def _run_empty_poll1():
            with (
                patch.object(coord_mod.dt_util, "now", return_value=now_1),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "statistics_during_period", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
                self.assertLogs(
                    "custom_components.greenely_energy.coordinator", level="INFO"
                ) as cm_info,
            ):
                await coord.async_refresh()
                await asyncio.gather(*coord._backfill_tasks)
            return cm_info

        cm_info = asyncio.run(_run_empty_poll1())
        self.assertEqual(len(cost_ranges), 5)
        self.assertEqual(cost_ranges[0], (date(2026, 12, 2), date(2026, 12, 10)))
        self.assertEqual(cost_ranges[1][0], date(2025, 12, 9))
        self.assertTrue(
            any("Backfilling 365 days of historical" in msg for msg in cm_info.output)
        )

        # Poll 2 (still no LTS rows): only fetches recent 7-day lookback (1 request) with no INFO log
        cost_ranges.clear()
        now_2 = datetime(2026, 12, 9, 17, 15, 0, tzinfo=STOCKHOLM)
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_2),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            self.assertNoLogs(
                "custom_components.greenely_energy.coordinator", level="INFO"
            ),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(cost_ranges, [(date(2026, 12, 2), date(2026, 12, 10))])
        self.assertFalse(coord._backfill_tasks)

        # Short backfill (<= 7 days): completes synchronously with NO background task and logs INFO once
        short_api = MagicMock()
        short_api.async_get_hourly_usage = AsyncMock(return_value={})
        short_api.async_get_hourly_cost = AsyncMock(return_value={})
        short_coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=short_api, facility_id="44", backfill_days=7
        )
        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_1),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="INFO"
            ) as cm_short,
        ):
            asyncio.run(short_coord.async_refresh())
        self.assertFalse(short_coord._backfill_tasks)
        self.assertTrue(any("Backfilling 7 days" in msg for msg in cm_short.output))

        with (
            patch.object(coord_mod.dt_util, "now", return_value=now_2),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
            self.assertNoLogs(
                "custom_components.greenely_energy.coordinator", level="INFO"
            ),
        ):
            asyncio.run(short_coord.async_refresh())

        # Transient failure on first cost sync does NOT skip full backfill on recovery
        retry_api = MagicMock()
        retry_api.async_ensure_auth = AsyncMock()
        retry_api.async_get_hourly_usage = AsyncMock()
        retry_api.async_get_hourly_cost = AsyncMock()
        retry_api.async_get_hourly_usage.return_value = {}
        retry_cost_ranges: list[tuple[date, date]] = []
        fail_first_cost_call = True

        def failing_then_ok_cost(start: date, end: date):
            nonlocal fail_first_cost_call
            retry_cost_ranges.append((start, end))
            if fail_first_cost_call:
                fail_first_cost_call = False
                return None
            return {}

        retry_api.async_get_hourly_cost.side_effect = failing_then_ok_cost
        retry_coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=retry_api, facility_id="43", backfill_days=365
        )

        async def _run_retry_flow():
            with (
                patch.object(coord_mod.dt_util, "now", return_value=now_1),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "statistics_during_period", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
            ):
                await retry_coord.async_refresh()
                await asyncio.gather(*retry_coord._backfill_tasks)
            self.assertEqual(len(retry_cost_ranges), 1)

            retry_cost_ranges.clear()
            with (
                patch.object(coord_mod.dt_util, "now", return_value=now_2),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "statistics_during_period", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
                self.assertLogs(
                    "custom_components.greenely_energy.coordinator", level="INFO"
                ) as cm_recover,
            ):
                await retry_coord.async_refresh()
                await asyncio.gather(*retry_coord._backfill_tasks)
            return cm_recover

        cm_recover = asyncio.run(_run_retry_flow())
        # Full 5-chunk backfill (1 sync + 4 historical) ran upon recovery
        self.assertEqual(len(retry_cost_ranges), 5)
        self.assertTrue(any("recovered" in msg for msg in cm_recover.output))

    def test_parse_hourly_entries_dst_spring_placeholder_and_out_of_order_safety(
        self,
    ) -> None:
        # Spring-forward placeholder row for non-existent 02:00 must NOT shift 03:00 -> 04:00
        spring_with_placeholder = {
            "0": {"localtime": "2026-03-29 01:00", "usage": 1000},
            "1": {"localtime": "2026-03-29 02:00", "usage": None},
            "2": {"localtime": "2026-03-29 03:00", "usage": 1500},
            "3": {"localtime": "2026-03-29 04:00", "usage": 2000},
        }
        self.assertEqual(
            stats_mod.parse_hourly_entries(spring_with_placeholder, "usage", STOCKHOLM),
            [
                (datetime(2026, 3, 29, 0, 0, tzinfo=UTC), 1.0),
                (datetime(2026, 3, 29, 1, 0, tzinfo=UTC), 1.5),
                (datetime(2026, 3, 29, 2, 0, tzinfo=UTC), 2.0),
            ],
        )

        # Out-of-order and duplicate naive rows on a normal day must NOT shift timestamps +1h
        out_of_order = [
            {"localtime": "2026-11-27 12:00", "usage": 1200},
            {"localtime": "2026-11-27 11:00", "usage": 1100},
            {"localtime": "2026-11-27 12:00", "usage": 1250},
        ]
        self.assertEqual(
            stats_mod.parse_hourly_entries(out_of_order, "usage", STOCKHOLM),
            [
                (datetime(2026, 11, 27, 10, 0, tzinfo=UTC), 1.1),
                (datetime(2026, 11, 27, 11, 0, tzinfo=UTC), 1.25),
            ],
        )

        # Overflow/NaN/Inf/Unicode epoch keys and NaN/Inf values are safely ignored
        self.assertIsNone(stats_mod._parse_epoch_value(float("nan")))
        self.assertIsNone(stats_mod._parse_epoch_value(float("inf")))
        self.assertIsNone(stats_mod._parse_epoch_value("99999999999999999999"))
        self.assertIsNone(stats_mod._parse_epoch_value("²"))
        bad_vals = [
            {"localtime": "2026-11-27 10:00", "usage": float("nan")},
            {"localtime": "2026-11-27 11:00", "usage": float("inf")},
            {"localtime": "2026-11-27 12:00", "usage": 1000},
        ]
        self.assertEqual(
            stats_mod.parse_hourly_entries(bad_vals, "usage", STOCKHOLM),
            [(datetime(2026, 11, 27, 11, 0, tzinfo=UTC), 1.0)],
        )

    def test_extract_last_stat_and_build_statistic_data_defensive_cases(self) -> None:
        self.assertEqual(stats_mod.extract_last_stat(None, "s1"), (None, 0.0))  # type: ignore[arg-type]
        self.assertEqual(stats_mod.extract_last_stat({}, "s1"), (None, 0.0))
        self.assertEqual(
            stats_mod.extract_last_stat({"s1": [{"start": None, "sum": 10.0}]}, "s1"),
            (None, 0.0),
        )
        # Null or bool or NaN sum with valid start must NOT return (start_ts, 0.0)
        for bad_sum in (None, True, float("nan"), "bad"):
            self.assertEqual(
                stats_mod.extract_last_stat(
                    {"s1": [{"start": 1700000000, "sum": bad_sum}]}, "s1"
                ),
                (None, 0.0),
            )
        self.assertEqual(
            stats_mod.extract_last_stat(
                {"s1": [{"start": 1700000000, "sum": 42.5}]}, "s1"
            ),
            (1700000000, 42.5),
        )

        # Unsorted entries passed directly to build_statistic_data are sorted chronologically
        h1 = datetime(2025, 11, 28, 0, 0, tzinfo=UTC)
        h2 = datetime(2025, 11, 28, 1, 0, tzinfo=UTC)
        built = stats_mod.build_statistic_data([(h2, 2.0), (h1, 1.0)], None, 0.0)
        self.assertEqual([r["start"] for r in built], [h1 - timedelta(hours=1), h1, h2])
        self.assertEqual([r["sum"] for r in built], [0.0, 1.0, 3.0])

    def test_pending_initial_backfill_prevents_sum_reset_before_recorder_commit(
        self,
    ) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_ensure_auth = AsyncMock()
        api.async_get_hourly_usage = AsyncMock()
        api.async_get_hourly_cost = AsyncMock()
        api.async_get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 22:00", "usage": 1000},
            "1": {"localtime": "2026-11-27 23:00", "usage": 2000},
        }
        api.async_get_hourly_cost.return_value = {}
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=api, facility_id="99", backfill_days=365
        )
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        # Poll 1: queues initial 365-day backfill
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(add_mock.call_count, 1)

        # Poll 2 runs before recorder has committed Poll 1 (get_last_statistics still {}):
        # MUST NOT queue a second 7-day backfill resetting sums to 0.0!
        api.async_get_hourly_usage.reset_mock()
        add_mock.reset_mock()
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord.async_refresh())
        api.async_get_hourly_usage.assert_not_called()
        add_mock.assert_not_called()

        # Once recorder commits (get_last_statistics returns last row), pending state clears
        consumption_id = "greenely_energy:99_electricity_consumption"
        last_dt = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [{"start": last_dt, "sum": 3.0}]},
                    {},
                ],
            ),
            patch.object(
                coord_mod,
                "statistics_during_period",
                side_effect=[
                    {consumption_id: [{"start": last_dt, "sum": 3.0}]},
                    {consumption_id: [{"change": True}, {"change": 3.0}]},
                ],
            ),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            data = asyncio.run(coord.async_refresh())
        self.assertEqual(data.yesterday_usage_kwh, 3.0)
        # Up-to-date refresh must not call ensure_auth eagerly
        api.async_ensure_auth.assert_not_called()

    def test_cross_border_facility_timezone_statistics_and_recorder_hourly_fallback(
        self,
    ) -> None:
        # HA default TZ is Europe/Stockholm, facility TZ is Europe/Helsinki (+02:00).
        # At 2026-12-05 22:15 UTC == 2026-12-05 23:15 CET == 2026-12-06 00:15 EET:
        # In Helsinki, today is Dec 6 and yesterday is Dec 5!
        hass = HomeAssistant()
        fixed_utc = datetime(2026, 12, 5, 22, 15, tzinfo=UTC)
        api = MagicMock()
        # Return naive localtime-only entries (fallback path) in Helsinki time
        api.async_get_hourly_usage = AsyncMock(
            return_value={
                "0": {"localtime": "2026-12-05 00:00", "usage": 1000},
                "1": {"localtime": "2026-12-05 23:00", "usage": 2500},
            }
        )
        api.async_get_hourly_cost = AsyncMock(return_value={})
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="701",
            backfill_days=7,
            facility_tz=HELSINKI,
        )
        add_mock = MagicMock()
        with (
            patch.object(
                coord_mod.dt_util, "get_default_time_zone", return_value=STOCKHOLM
            ),
            patch.object(
                coord_mod.dt_util,
                "now",
                side_effect=lambda tz=None: fixed_utc.astimezone(tz or STOCKHOLM),
            ),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            data = asyncio.run(coord.async_refresh())

        # Query dates use Helsinki local_today (2026-12-06) -> end_date 2026-12-07
        api.async_get_hourly_usage.assert_awaited_once_with(
            date(2026, 11, 29), date(2026, 12, 7)
        )
        # Naive localtime "2026-12-05 00:00" in EET (+02:00) == 2026-12-04 22:00 UTC
        written = add_mock.call_args.args[2]
        self.assertEqual(written[1]["start"], datetime(2026, 12, 4, 22, 0, tzinfo=UTC))
        self.assertEqual(written[2]["start"], datetime(2026, 12, 5, 21, 0, tzinfo=UTC))
        self.assertEqual(data.yesterday_date, date(2026, 12, 5))
        self.assertEqual(data.yesterday_usage_kwh, 3.5)

        # Recorder fallback for yesterday_usage uses period="hour" with exact Helsinki UTC bounds
        # so HA's default-TZ "day" bucketing cannot skew cross-border totals.
        period_mock = MagicMock(
            return_value={
                "greenely_energy:701_electricity_consumption": [
                    {"change": 1.2},
                    {"change": 2.35},
                ]
            }
        )
        with patch.object(coord_mod, "statistics_during_period", period_mock):
            resolved = asyncio.run(
                coord._async_resolve_yesterday_usage(
                    consumption_id="greenely_energy:701_electricity_consumption",
                    fetched_entries=None,
                    yesterday_local=date(2026, 12, 4),
                    local_tz=HELSINKI,
                )
            )
        self.assertEqual(resolved, 3.55)
        args = period_mock.call_args.args
        self.assertEqual(args[1], datetime(2026, 12, 3, 22, 0, tzinfo=UTC))
        self.assertEqual(args[2], datetime(2026, 12, 4, 22, 0, tzinfo=UTC))
        self.assertEqual(args[4], "hour")

        # Recorder failure while resolving yesterday usage returns None cleanly
        with patch.object(
            coord_mod,
            "statistics_during_period",
            side_effect=RuntimeError("recorder unavailable"),
        ):
            failed_resolved = asyncio.run(
                coord._async_resolve_yesterday_usage(
                    consumption_id="greenely_energy:701_electricity_consumption",
                    fetched_entries=None,
                    yesterday_local=date(2026, 12, 4),
                    local_tz=HELSINKI,
                )
            )
        self.assertIsNone(failed_resolved)

    def test_pending_initial_import_expires_after_timeout(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.async_get_hourly_usage = AsyncMock(
            return_value={
                "0": {"localtime": "2026-11-27 22:00", "usage": 1000},
            }
        )
        api.async_get_hourly_cost = AsyncMock(return_value={})
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass, api=api, facility_id="101", backfill_days=7
        )
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        # Poll 1 at t=1000 writes initial rows and records pending timestamp
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod.time, "monotonic", return_value=1000.0),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord.async_refresh())
        self.assertEqual(add_mock.call_count, 1)

        # Poll 2 at t=1200 (within 600s timeout) skips sync
        api.async_get_hourly_usage.reset_mock()
        add_mock.reset_mock()
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod.time, "monotonic", return_value=1200.0),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            asyncio.run(coord.async_refresh())
        api.async_get_hourly_usage.assert_not_called()
        add_mock.assert_not_called()

        # Poll 3 at t=1700 (>600s timeout) expires pending guard, logs WARNING, and re-syncs
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod.time, "monotonic", return_value=1700.0),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
            self.assertLogs(
                "custom_components.greenely_energy.coordinator", level="WARNING"
            ) as cm_warn,
        ):
            asyncio.run(coord.async_refresh())
        api.async_get_hourly_usage.assert_called_once()
        add_mock.assert_called_once()
        self.assertTrue(
            any("did not appear in recorder" in msg for msg in cm_warn.output)
        )

    def test_background_backfill_config_entry_errors_empty_recent_and_shutdown(
        self,
    ) -> None:
        from homeassistant.config_entries import ConfigEntry

        hass = HomeAssistant()
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)

        # 1. Uses config_entry.async_create_background_task, reads recorder rows when available,
        # and handles empty initial 7d sync where historical data IS present (sets _pending_initial_import)
        async def _run_with_config_entry() -> None:
            entry = ConfigEntry()
            api = MagicMock()

            def fake_usage(start: date, end: date):
                if end == date(2026, 11, 29):
                    return {"0": {"localtime": "2026-11-27 22:00", "usage": 1000}}
                if end == date(2026, 11, 21):
                    return {"0": {"localtime": "2026-11-19 22:00", "usage": 2000}}
                return {}

            def fake_cost(start: date, end: date):
                # Recent 7d empty, historical has 1 entry
                if end == date(2026, 11, 21):
                    return {"0": {"localtime": "2026-11-19 22:00", "cost": 150000}}
                return {}

            api.async_get_hourly_usage = AsyncMock(side_effect=fake_usage)
            api.async_get_hourly_cost = AsyncMock(side_effect=fake_cost)

            coord = coord_mod.GreenelyStatisticsCoordinator(
                hass=hass,
                api=api,
                facility_id="501",
                backfill_days=30,
                config_entry=entry,
            )
            add_mock = MagicMock()
            consumption_id = "greenely_energy:501_electricity_consumption"
            cost_id = "greenely_energy:501_electricity_cost"

            # Recorder already flushed consumption rows, but has no cost rows
            def fake_period(_h, _s, _e, stat_ids, _p, _u, _t):
                sid = next(iter(stat_ids))
                if sid == consumption_id:
                    return {
                        consumption_id: [
                            {
                                "start": datetime(2026, 11, 27, 20, 0, tzinfo=UTC),
                                "sum": 0.0,
                            },
                            {
                                "start": datetime(2026, 11, 27, 21, 0, tzinfo=UTC),
                                "sum": 1.0,
                            },
                        ]
                    }
                return {}

            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=fake_period
                ),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
            ):
                await coord.async_refresh()
                self.assertEqual(len(coord._backfill_tasks), 2)
                # Poll again while background tasks are already scheduled -> no duplicate tasks!
                await coord._async_sync_series(
                    metadata=stats_mod.build_cost_metadata(cost_id, "Cost"),
                    fetch_fn=api.async_get_hourly_cost,
                    value_key="cost",
                    now_local=fixed_now,
                    local_tz=STOCKHOLM,
                    scale_divisor=stats_mod.COST_SCALE_DIVISOR,
                    allow_negative=True,
                )
                self.assertEqual(len(coord._backfill_tasks), 2)
                await asyncio.gather(*coord._backfill_tasks)

            self.assertIn(consumption_id, coord._backfill_completed)
            self.assertIn(cost_id, coord._backfill_completed)
            self.assertIn(cost_id, coord._pending_initial_import)
            # Calling async_shutdown with no active tasks succeeds cleanly
            await coord.async_shutdown()

        asyncio.run(_run_with_config_entry())

        # 2. Background backfill handles GreenelyAuthError and GreenelyConnectionError cleanly
        async def _run_error_cases() -> None:
            api_err = MagicMock()
            api_err.async_get_hourly_usage = AsyncMock(
                side_effect=[{}, api_mod.GreenelyAuthError("expired")]
            )
            api_err.async_get_hourly_cost = AsyncMock(
                side_effect=[{}, api_mod.GreenelyConnectionError("offline")]
            )
            coord_err = coord_mod.GreenelyStatisticsCoordinator(
                hass=hass, api=api_err, facility_id="502", backfill_days=30
            )
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
                self.assertLogs(
                    "custom_components.greenely_energy.coordinator", level="WARNING"
                ) as cm_warn,
            ):
                await coord_err.async_refresh()
                await asyncio.gather(*coord_err._backfill_tasks)

            self.assertTrue(any("authentication error" in m for m in cm_warn.output))
            self.assertTrue(any("backfill" in m and "failed" in m for m in cm_warn.output))
            # Auth error stays in _backfill_scheduled; connection error is discarded for retry
            self.assertIn(
                "greenely_energy:502_electricity_consumption",
                coord_err._backfill_scheduled,
            )
            self.assertNotIn(
                "greenely_energy:502_electricity_cost",
                coord_err._backfill_scheduled,
            )

        asyncio.run(_run_error_cases())

        # 3. async_shutdown() cancels active background backfill tasks cleanly
        async def _run_shutdown_cancel() -> None:
            started = asyncio.Event()
            never_finishes = asyncio.Event()

            async def slow_fetch(start: date, end: date):
                if end == date(2026, 11, 29):
                    return {}
                started.set()
                await never_finishes.wait()
                return {}

            api_slow = MagicMock()
            api_slow.async_get_hourly_usage = AsyncMock(side_effect=slow_fetch)
            api_slow.async_get_hourly_cost = AsyncMock(return_value={})
            coord_slow = coord_mod.GreenelyStatisticsCoordinator(
                hass=hass, api=api_slow, facility_id="503", backfill_days=30
            )
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
            ):
                await coord_slow.async_refresh()
                await started.wait()
                self.assertTrue(coord_slow._backfill_tasks)
                await coord_slow.async_shutdown()
                self.assertFalse(coord_slow._backfill_tasks)

        asyncio.run(_run_shutdown_cancel())

    def test_extended_backfill_when_backfill_days_increased_after_setup(self) -> None:
        from homeassistant.config_entries import ConfigEntry

        hass = HomeAssistant()
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)
        consumption_id = "greenely_energy:777_electricity_consumption"
        cost_id = "greenely_energy:777_electricity_cost"

        entry = ConfigEntry()
        entry.data = {
            "email": "a@b.se",
            "password": "pw",
            "facility_id": 777,
            "statistics_backfill_start": {
                "usage": "2025-11-28",
                "cost": "2025-11-28",
            },
        }
        entry.options = {"statistics_backfill_days": 730}

        # Existing recorder rows start at 2025-11-28 and are caught up through 13:00 CET (12:00 UTC)
        existing_first_utc = datetime(2025, 11, 27, 23, 0, tzinfo=UTC)
        existing_second_utc = datetime(2025, 11, 28, 0, 0, tzinfo=UTC)
        existing_last_utc = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        existing_hourly_rows = [
            {"start": existing_first_utc, "sum": 0.0},
            {"start": existing_second_utc, "sum": 1.5},
            {"start": existing_last_utc, "sum": 100.0},
        ]
        # Recent 7-day reconcile rows (continuous, no gap, caught up)
        reconcile_rows = [
            {"start": datetime(2026, 11, 28, 11, 0, tzinfo=UTC), "sum": 99.0},
            {"start": existing_last_utc, "sum": 100.0},
        ]

        usage_chunks: list[tuple[date, date]] = []
        cost_chunks: list[tuple[date, date]] = []

        def fake_usage(start: date, end: date):
            usage_chunks.append((start, end))
            if start == date(2024, 11, 28):
                return {
                    "0": {"localtime": "2024-11-28 00:00", "usage": 2000},
                    "1": {"localtime": "2024-11-28 01:00", "usage": 3000},
                }
            return {}

        def fake_cost(start: date, end: date):
            cost_chunks.append((start, end))
            if start == date(2024, 11, 28):
                return {
                    "0": {"localtime": "2024-11-28 00:00", "cost": 400000},
                }
            return {}

        api = MagicMock()
        api.async_get_hourly_usage = AsyncMock(side_effect=fake_usage)
        api.async_get_hourly_cost = AsyncMock(side_effect=fake_cost)

        def fake_period(_h, start_dt, _end_dt, stat_ids, period, _units, types_arg):
            sid = next(iter(stat_ids))
            if period == "day":
                return {
                    sid: [
                        {"start": existing_first_utc, "sum": 0.0},
                        {"start": existing_last_utc, "sum": 100.0},
                    ]
                }
            if "change" in types_arg:
                return {sid: [{"change": 12.5}]}
            # Full existing hourly rows for backfill shifting (start_dt <= 2025-11-27)
            if start_dt <= existing_first_utc:
                return {sid: existing_hourly_rows}
            return {sid: reconcile_rows}

        add_mock = MagicMock()
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="777",
            backfill_days=730,
            config_entry=entry,
        )

        async def _run_extended() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(
                    coord_mod,
                    "get_last_statistics",
                    side_effect=[
                        {consumption_id: [{"start": existing_last_utc, "sum": 100.0}]},
                        {cost_id: [{"start": existing_last_utc, "sum": 100.0}]},
                    ],
                ),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=fake_period
                ),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
            ):
                data = await coord.async_refresh()
                self.assertEqual(data.yesterday_usage_kwh, 12.5)
                # Even though incremental sync was caught up, extended backfill was scheduled!
                self.assertEqual(len(coord._backfill_tasks), 2)
                await asyncio.gather(*coord._backfill_tasks)

        asyncio.run(_run_extended())

        # Historical chunks fetched from 2024-11-28 up to existing boundary (2025-11-29)
        self.assertTrue(usage_chunks)
        self.assertEqual(usage_chunks[0][0], date(2024, 11, 28))
        self.assertEqual(usage_chunks[-1][1], date(2025, 11, 29))
        self.assertEqual(cost_chunks[0][0], date(2024, 11, 28))
        self.assertEqual(cost_chunks[-1][1], date(2025, 11, 29))

        # Both consumption and cost were shifted cleanly (+5.0 kWh and +4.0 SEK)
        self.assertEqual(add_mock.call_count, 2)
        usage_written = add_mock.call_args_list[0].args[2]
        self.assertEqual(usage_written[0]["sum"], 0.0)
        self.assertEqual(usage_written[-1]["start"], existing_last_utc)
        self.assertEqual(usage_written[-1]["sum"], 105.0)
        cost_written = add_mock.call_args_list[1].args[2]
        self.assertEqual(cost_written[-1]["sum"], 104.0)

        # Persisted watermarks updated to 2024-11-28
        self.assertEqual(
            entry.data["statistics_backfill_start"],
            {"usage": "2024-11-28", "cost": "2024-11-28"},
        )

        # Fresh coordinator on next day restart (2026-11-29) with backfill_days=730:
        # watermark 2024-11-28 <= target 2024-11-29 -> NO day query and NO backfill!
        api.async_get_hourly_usage.reset_mock()
        api.async_get_hourly_cost.reset_mock()
        add_mock.reset_mock()
        period_spy = MagicMock(side_effect=fake_period)
        next_day_now = datetime(2026, 11, 29, 14, 15, tzinfo=STOCKHOLM)
        next_last_utc = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
        restarted = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="777",
            backfill_days=730,
            config_entry=entry,
        )

        def fake_period_next(_h, _s, _e, stat_ids, period, _u, types_arg):
            sid = next(iter(stat_ids))
            if "change" in types_arg:
                return {sid: [{"change": 15.0}]}
            return {
                sid: [
                    {"start": datetime(2026, 11, 29, 11, 0, tzinfo=UTC), "sum": 104.0},
                    {"start": next_last_utc, "sum": 105.0},
                ]
            }

        period_spy.side_effect = fake_period_next

        async def _run_restarted() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=next_day_now),
                patch.object(
                    coord_mod,
                    "get_last_statistics",
                    side_effect=[
                        {consumption_id: [{"start": next_last_utc, "sum": 105.0}]},
                        {cost_id: [{"start": next_last_utc, "sum": 104.0}]},
                    ],
                ),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=period_spy
                ),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
            ):
                await restarted.async_refresh()
                self.assertFalse(restarted._backfill_tasks)

        asyncio.run(_run_restarted())
        api.async_get_hourly_usage.assert_not_called()
        api.async_get_hourly_cost.assert_not_called()
        add_mock.assert_not_called()
        # No period="day" recorder scan needed thanks to watermark!
        self.assertTrue(
            all(call.args[4] == "hour" for call in period_spy.call_args_list)
        )

    def test_interrupted_initial_backfill_resumes_on_reload_with_updated_days(
        self,
    ) -> None:
        from homeassistant.config_entries import ConfigEntry

        hass = HomeAssistant()
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)
        consumption_id = "greenely_energy:778_electricity_consumption"

        # Entry has NO watermark yet (initial 365-day backfill was interrupted by options reload)
        entry = ConfigEntry()
        entry.data = {"email": "a@b.se", "password": "pw", "facility_id": 778}
        entry.options = {"statistics_backfill_days": 730}

        # Only the initial 7-day rows (2026-11-21 -> 2026-11-28) exist in recorder
        earliest_7d_utc = datetime(2026, 11, 21, 0, 0, tzinfo=UTC)
        latest_7d_utc = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        seven_day_rows = [
            {"start": earliest_7d_utc, "sum": 0.0},
            {"start": datetime(2026, 11, 21, 1, 0, tzinfo=UTC), "sum": 2.0},
            {"start": latest_7d_utc, "sum": 20.0},
        ]
        reconcile_7d_rows = [
            {"start": datetime(2026, 11, 28, 11, 0, tzinfo=UTC), "sum": 19.0},
            {"start": latest_7d_utc, "sum": 20.0},
        ]

        usage_chunks: list[tuple[date, date]] = []

        def fake_usage(start: date, end: date):
            usage_chunks.append((start, end))
            if start == date(2024, 11, 28):
                return {"0": {"localtime": "2024-11-28 00:00", "usage": 1500}}
            return {}

        api = MagicMock()
        api.async_get_hourly_usage = AsyncMock(side_effect=fake_usage)
        api.async_get_hourly_cost = AsyncMock(return_value={})

        def fake_period(_h, start_dt, _end_dt, stat_ids, period, _u, types_arg):
            sid = next(iter(stat_ids))
            if sid != consumption_id:
                return {}
            if period == "day":
                return {sid: [{"start": earliest_7d_utc, "sum": 0.0}]}
            if "change" in types_arg:
                return {sid: [{"change": 5.0}]}
            if start_dt <= earliest_7d_utc - timedelta(days=2):
                return {sid: seven_day_rows}
            return {sid: reconcile_7d_rows}

        add_mock = MagicMock()
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="778",
            backfill_days=730,
            config_entry=entry,
        )

        async def _run_resume() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(
                    coord_mod,
                    "get_last_statistics",
                    side_effect=[
                        {consumption_id: [{"start": latest_7d_utc, "sum": 20.0}]},
                        {},
                    ],
                ),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=fake_period
                ),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
            ):
                await coord.async_refresh()
                self.assertEqual(len(coord._backfill_tasks), 2)
                await asyncio.gather(*coord._backfill_tasks)

        asyncio.run(_run_resume())

        # Consumption resumed full 730-day backfill (2024-11-28 -> 2026-11-23) and shifted +1.5 kWh
        self.assertEqual(usage_chunks[0][0], date(2024, 11, 28))
        self.assertEqual(usage_chunks[-1][1], date(2026, 11, 23))
        add_mock.assert_called_once()
        written = add_mock.call_args.args[2]
        self.assertEqual(written[-1]["start"], latest_7d_utc)
        self.assertEqual(written[-1]["sum"], 21.5)
        self.assertEqual(
            entry.data["statistics_backfill_start"],
            {"usage": "2024-11-28", "cost": "2024-11-28"},
        )

    def test_extended_backfill_skips_covered_lowered_and_short_tenure_correctly(
        self,
    ) -> None:
        from homeassistant.config_entries import ConfigEntry

        hass = HomeAssistant()
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)
        consumption_id = "greenely_energy:779_electricity_consumption"
        cost_id = "greenely_energy:779_electricity_cost"
        latest_utc = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        reconcile_rows = [
            {"start": datetime(2026, 11, 28, 11, 0, tzinfo=UTC), "sum": 9.0},
            {"start": latest_utc, "sum": 10.0},
        ]

        # 1. Upgraded user (no watermark yet) who ALREADY has 365 days in recorder:
        # skips backfill and persists watermark so future restarts skip day-period query.
        entry_upgraded = ConfigEntry()
        entry_upgraded.data = {"email": "a@b.se", "password": "pw", "facility_id": 779}
        api = MagicMock()
        api.async_get_hourly_usage = AsyncMock(return_value={})
        api.async_get_hourly_cost = AsyncMock(return_value={})
        coord_up = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="779",
            backfill_days=365,
            config_entry=entry_upgraded,
        )

        def period_already_full(_h, _s, _e, stat_ids, period, _u, types_arg):
            sid = next(iter(stat_ids))
            if period == "day":
                return {
                    sid: [
                        {"start": datetime(2025, 11, 27, 23, 0, tzinfo=UTC), "sum": 0.0}
                    ]
                }
            if "change" in types_arg:
                return {sid: [{"change": 2.0}]}
            return {sid: reconcile_rows}

        async def _run_upgraded() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(
                    coord_mod,
                    "get_last_statistics",
                    side_effect=[
                        {consumption_id: [{"start": latest_utc, "sum": 10.0}]},
                        {cost_id: [{"start": latest_utc, "sum": 10.0}]},
                    ],
                ),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=period_already_full
                ),
                patch.object(coord_mod, "async_add_external_statistics"),
            ):
                await coord_up.async_refresh()
                self.assertFalse(coord_up._backfill_tasks)

        asyncio.run(_run_upgraded())
        api.async_get_hourly_usage.assert_not_called()
        api.async_get_hourly_cost.assert_not_called()
        self.assertEqual(
            entry_upgraded.data["statistics_backfill_start"],
            {"usage": "2025-11-28", "cost": "2025-11-28"},
        )

        # 2. Lowering backfill_days (730 -> 90) preserves existing watermark and does not backfill
        entry_lowered = ConfigEntry()
        entry_lowered.data = {
            "email": "a@b.se",
            "password": "pw",
            "facility_id": 779,
            "statistics_backfill_start": {"usage": "2024-11-28", "cost": "2024-11-28"},
        }
        coord_low = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="779",
            backfill_days=90,
            config_entry=entry_lowered,
        )
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [{"start": latest_utc, "sum": 10.0}]},
                    {cost_id: [{"start": latest_utc, "sum": 10.0}]},
                ],
            ),
            patch.object(
                coord_mod, "statistics_during_period", side_effect=period_already_full
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord_low.async_refresh())
        self.assertFalse(coord_low._backfill_tasks)
        self.assertEqual(
            entry_lowered.data["statistics_backfill_start"],
            {"usage": "2024-11-28", "cost": "2024-11-28"},
        )

        # 3. Short customer tenure: joined 2026-03-01, watermark is 2025-11-28, bumps to 730d:
        # only fetches 2024-11-28 -> 2025-11-29 (not empty 2025-11-28..2026-03-01), gets {},
        # writes nothing, and advances watermark to 2024-11-28.
        entry_short = ConfigEntry()
        entry_short.data = {
            "email": "a@b.se",
            "password": "pw",
            "facility_id": 779,
            "statistics_backfill_start": {"usage": "2025-11-28", "cost": "2025-11-28"},
        }
        short_chunks: list[tuple[date, date]] = []

        def fake_empty_usage(start: date, end: date):
            short_chunks.append((start, end))
            return {}

        api_short = MagicMock()
        api_short.async_get_hourly_usage = AsyncMock(side_effect=fake_empty_usage)
        api_short.async_get_hourly_cost = AsyncMock(return_value={})
        joined_utc = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)

        def period_short_tenure(_h, _s, _e, stat_ids, period, _u, types_arg):
            sid = next(iter(stat_ids))
            if period == "day":
                return {sid: [{"start": joined_utc, "sum": 0.0}]}
            if "change" in types_arg:
                return {sid: [{"change": 2.0}]}
            return {sid: reconcile_rows}

        add_mock = MagicMock()
        coord_short = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api_short,
            facility_id="779",
            backfill_days=730,
            config_entry=entry_short,
        )

        async def _run_short_tenure() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(
                    coord_mod,
                    "get_last_statistics",
                    side_effect=[
                        {consumption_id: [{"start": latest_utc, "sum": 10.0}]},
                        {cost_id: [{"start": latest_utc, "sum": 10.0}]},
                    ],
                ),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=period_short_tenure
                ),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
            ):
                await coord_short.async_refresh()
                self.assertEqual(len(coord_short._backfill_tasks), 2)
                await asyncio.gather(*coord_short._backfill_tasks)

        asyncio.run(_run_short_tenure())
        self.assertEqual(short_chunks[0][0], date(2024, 11, 28))
        self.assertEqual(short_chunks[-1][1], date(2025, 11, 29))
        add_mock.assert_not_called()
        self.assertEqual(
            entry_short.data["statistics_backfill_start"],
            {"usage": "2024-11-28", "cost": "2024-11-28"},
        )

    def test_extended_backfill_safety_guards_and_manual_reset(self) -> None:
        from homeassistant.config_entries import ConfigEntry

        hass = HomeAssistant()
        fixed_now = datetime(2026, 11, 28, 14, 15, tzinfo=STOCKHOLM)
        consumption_id = "greenely_energy:780_electricity_consumption"
        cost_id = "greenely_energy:780_electricity_cost"
        latest_utc = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        earliest_utc = datetime(2025, 11, 28, 0, 0, tzinfo=UTC)
        reconcile_rows = [
            {"start": datetime(2026, 11, 28, 11, 0, tzinfo=UTC), "sum": 9.0},
            {"start": latest_utc, "sum": 10.0},
        ]

        # 1. If existing hourly rows vanish during extended backfill commit, refuse to write
        # unshifted stats (protects cumulative sum continuity) and allow retry later.
        entry_guard = ConfigEntry()
        entry_guard.data = {
            "email": "a@b.se",
            "password": "pw",
            "facility_id": 780,
            "statistics_backfill_start": {"usage": "2025-11-28"},
        }
        api_guard = MagicMock()
        api_guard.async_get_hourly_usage = AsyncMock(
            return_value={"0": {"localtime": "2024-11-28 00:00", "usage": 1000}}
        )
        api_guard.async_get_hourly_cost = AsyncMock(return_value={})

        def period_missing_hourly(_h, start_dt, _e, stat_ids, period, _u, types_arg):
            sid = next(iter(stat_ids))
            if period == "day":
                return {sid: [{"start": earliest_utc, "sum": 0.0}]}
            if "change" in types_arg:
                return {sid: [{"change": 1.0}]}
            if start_dt <= earliest_utc:
                return {}  # Unexpectedly empty when loading existing rows to shift!
            return {sid: reconcile_rows}

        add_mock = MagicMock()
        coord_guard = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api_guard,
            facility_id="780",
            backfill_days=730,
            config_entry=entry_guard,
        )

        async def _run_guard() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(
                    coord_mod,
                    "get_last_statistics",
                    side_effect=[
                        {consumption_id: [{"start": latest_utc, "sum": 10.0}]},
                        {cost_id: [{"start": latest_utc, "sum": 10.0}]},
                    ],
                ),
                patch.object(
                    coord_mod, "statistics_during_period", side_effect=period_missing_hourly
                ),
                patch.object(coord_mod, "async_add_external_statistics", add_mock),
                self.assertLogs(
                    "custom_components.greenely_energy.coordinator", level="WARNING"
                ) as cm_warn,
            ):
                await coord_guard.async_refresh()
                await asyncio.gather(*coord_guard._backfill_tasks)
            self.assertTrue(
                any("existing statistics" in msg for msg in cm_warn.output)
            )

        asyncio.run(_run_guard())
        add_mock.assert_not_called()
        self.assertNotIn(consumption_id, coord_guard._backfill_completed)
        self.assertNotIn(consumption_id, coord_guard._backfill_scheduled)
        self.assertEqual(
            entry_guard.data["statistics_backfill_start"], {"usage": "2025-11-28"}
        )

        # 2. Recorder failure or empty day-period query during earliest check is handled gracefully,
        # and malformed persisted watermark values are safely ignored.
        entry_bad = ConfigEntry()
        entry_bad.data = {
            "email": "a@b.se",
            "password": "pw",
            "facility_id": 780,
            "statistics_backfill_start": {"usage": "not-a-date", "cost": 123},
        }
        coord_err = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api_guard,
            facility_id="780",
            backfill_days=730,
            config_entry=entry_bad,
        )

        def period_day_fails(_h, _s, _e, stat_ids, period, _u, types_arg):
            sid = next(iter(stat_ids))
            if period == "day":
                if sid == consumption_id:
                    raise RuntimeError("recorder busy")
                return {}
            if "change" in types_arg:
                return {sid: [{"change": 1.0}]}
            return {sid: reconcile_rows}

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(
                coord_mod,
                "get_last_statistics",
                side_effect=[
                    {consumption_id: [{"start": latest_utc, "sum": 10.0}]},
                    {cost_id: [{"start": latest_utc, "sum": 10.0}]},
                ],
            ),
            patch.object(
                coord_mod, "statistics_during_period", side_effect=period_day_fails
            ),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord_err.async_refresh())
        self.assertFalse(coord_err._backfill_tasks)

        # Non-mapping statistics_backfill_start and non-mapping entry.data are handled safely,
        # and recording an unchanged watermark is a no-op.
        entry_non_map = ConfigEntry()
        entry_non_map.data = {"statistics_backfill_start": "corrupt"}
        coord_non_map = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api_guard,
            facility_id="780",
            backfill_days=7,
            config_entry=entry_non_map,
        )
        self.assertIsNone(coord_non_map._get_backfill_watermark("usage"))
        coord_non_map._record_backfill_watermark("usage", date(2025, 11, 28))
        self.assertEqual(
            entry_non_map.data["statistics_backfill_start"], {"usage": "2025-11-28"}
        )
        with patch.object(hass.config_entries, "async_update_entry") as update_spy:
            coord_non_map._record_backfill_watermark("usage", date(2025, 11, 28))
            update_spy.assert_not_called()

        # 3. Manual reset (user deletes statistics in Developer Tools -> Statistics):
        # last_start_ts is None -> runs fresh backfill and resets watermark even if old watermark was earlier!
        entry_reset = ConfigEntry()
        entry_reset.data = {
            "email": "a@b.se",
            "password": "pw",
            "facility_id": 780,
            "statistics_backfill_start": {
                "usage": "2024-11-28",
                "cost": "2024-11-28",
            },
        }
        api_reset = MagicMock()
        api_reset.async_get_hourly_usage = AsyncMock(
            return_value={"0": {"localtime": "2026-11-27 12:00", "usage": 1000}}
        )
        api_reset.async_get_hourly_cost = AsyncMock(return_value={})

        # Short backfill (7 days) resets watermark synchronously
        coord_reset_short = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api_reset,
            facility_id="780",
            backfill_days=7,
            config_entry=entry_reset,
        )
        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics"),
        ):
            asyncio.run(coord_reset_short.async_refresh())
        self.assertEqual(
            entry_reset.data["statistics_backfill_start"],
            {"usage": "2026-11-21", "cost": "2026-11-21"},
        )

        # Longer backfill (30 days) resets watermark when background task completes
        entry_reset.data["statistics_backfill_start"] = {
            "usage": "2024-11-28",
            "cost": "2024-11-28",
        }
        coord_reset_long = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api_reset,
            facility_id="780",
            backfill_days=30,
            config_entry=entry_reset,
        )

        async def _run_reset_long() -> None:
            with (
                patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
                patch.object(coord_mod, "get_last_statistics", return_value={}),
                patch.object(coord_mod, "statistics_during_period", return_value={}),
                patch.object(coord_mod, "async_add_external_statistics"),
            ):
                await coord_reset_long.async_refresh()
                await asyncio.gather(*coord_reset_long._backfill_tasks)

        asyncio.run(_run_reset_long())
        self.assertEqual(
            entry_reset.data["statistics_backfill_start"],
            {"usage": "2026-10-29", "cost": "2026-10-29"},
        )


if __name__ == "__main__":
    unittest.main()

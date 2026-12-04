"""Unit tests for Greenely Energy hourly Long-Term Statistics."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
import importlib
import unittest
from unittest.mock import MagicMock, patch

try:
    from tests.common import STOCKHOLM, install_ha_stubs
except ModuleNotFoundError:
    from common import STOCKHOLM, install_ha_stubs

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

        again = stats_mod.build_statistic_data(
            entries,
            int(incremental[-1]["start"].timestamp()),
            incremental[-1]["sum"],
        )
        self.assertEqual(again, [])


class TestStatisticsCoordinator(unittest.TestCase):
    """Tests for chunked backfill, yesterday total, up-to-date skip, and errors."""

    def test_initial_chunked_backfill_yesterday_total_and_up_to_date_skip(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True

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
            return {}

        api.get_hourly_usage.side_effect = fake_get_hourly_usage
        api.get_hourly_cost.return_value = {}

        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
        )

        fixed_now = datetime(2026, 11, 28, 14, 51, tzinfo=STOCKHOLM)
        add_mock = MagicMock()

        with (
            patch.object(coord_mod.dt_util, "now", return_value=fixed_now),
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            patch.object(coord_mod, "async_add_external_statistics", add_mock),
        ):
            data = asyncio.run(coord.async_refresh())

        # 366-day range (Nov 28 2025 -> Nov 29 2026) split into 5 chunks of <= 90 days
        self.assertEqual(len(requested_chunks), 5)
        self.assertEqual(requested_chunks[0][0], date(2025, 11, 28))
        self.assertEqual(requested_chunks[-1][1], date(2026, 11, 29))

        # Yesterday (Nov 27) total derived from hourly entries without extra API calls!
        self.assertEqual(data.yesterday_date, date(2026, 11, 27))
        self.assertEqual(data.yesterday_usage_kwh, 2.5)

        add_mock.assert_called_once()
        _, metadata, rows = add_mock.call_args.args
        self.assertEqual(
            metadata["statistic_id"], "greenely_energy:999_electricity_consumption"
        )
        # Anchor + Nov 27 (22:00, 23:00) + Nov 28 (12:00, 13:00); 14:00 excluded!
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[-1]["start"], datetime(2026, 11, 28, 12, 0, tzinfo=UTC))
        self.assertEqual(rows[-1]["sum"], 6.0)

        # Fresh coordinator (simulating HA restart) when already caught up:
        # skips API call AND falls back to recorder statistics_during_period for yesterday!
        api.get_hourly_usage.reset_mock()
        add_mock.reset_mock()
        last_ts = rows[-1]["start"].timestamp()

        fresh_coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="999",
            backfill_days=365,
        )
        period_mock = MagicMock(
            return_value={
                "greenely_energy:999_electricity_consumption": [{"change": 33.094}]
            }
        )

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

        api.get_hourly_usage.assert_not_called()
        add_mock.assert_not_called()
        period_mock.assert_called_once()
        self.assertEqual(restarted_data.yesterday_usage_kwh, 33.094)
        self.assertEqual(restarted_data.yesterday_date, date(2026, 11, 27))

    def test_failed_chunk_raises_update_failed_without_partial_write(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_hourly_usage.side_effect = [
            {"0": {"localtime": "2026-01-01 00:00", "usage": 500}},
            None,
        ]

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
        ):
            with self.assertRaises(UpdateFailed):
                asyncio.run(coord._async_update_data())

        add_mock.assert_not_called()

    def test_consumption_and_cost_synced_together(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.check_auth.return_value = True
        api.get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.get_hourly_cost.return_value = {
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
        api.check_auth.return_value = True
        api.get_hourly_usage.return_value = {
            "0": {"localtime": "2026-11-27 12:00", "usage": 1500}
        }
        api.get_hourly_cost.return_value = None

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

    def test_auth_error_raises_config_entry_auth_failed(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.ensure_auth.side_effect = api_mod.GreenelyAuthError("rejected")
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        with self.assertRaises(ConfigEntryAuthFailed):
            asyncio.run(coord._async_update_data())

        # Auth error surfaced during get_hourly_cost must also trigger ConfigEntryAuthFailed
        api.ensure_auth.side_effect = None
        api.get_hourly_usage.return_value = {}
        api.get_hourly_cost.side_effect = api_mod.GreenelyAuthError("rejected")
        with (
            patch.object(coord_mod, "get_last_statistics", return_value={}),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            asyncio.run(coord._async_update_data())

    def test_connection_error_raises_update_failed(self) -> None:
        hass = HomeAssistant()
        api = MagicMock()
        api.ensure_auth.side_effect = api_mod.GreenelyConnectionError("timeout")
        coord = coord_mod.GreenelyStatisticsCoordinator(
            hass=hass,
            api=api,
            facility_id="42",
            backfill_days=7,
        )
        with self.assertRaises(UpdateFailed):
            asyncio.run(coord._async_update_data())


if __name__ == "__main__":
    unittest.main()

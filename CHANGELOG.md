# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-11-29

### Added
- Native Home Assistant Energy Dashboard integration using external Long-Term Statistics (`greenely_energy:<facility_id>_electricity_consumption` and `greenely_energy:<facility_id>_electricity_cost`) with configurable historical backfill (default 365 days) and DST-safe hourly parsing.
- `sensor.greenely_energy_yesterday_usage` coordinator-backed energy sensor derived from hourly consumption data with zero extra API requests.
- `sensor.greenely_energy_prices` coordinator-backed spot price sensor (polled every 10 minutes) exposing live hourly price, `current_day`, `next_day`, and `previous_day` schedules, and `current_month` cost.
- Two-step UI configuration flow (Greenely credentials followed by facility selection with primary facility pre-selected) and simplified options flow (`energy_statistics`, `statistics_backfill_days`, `prices`).
- Automatic Home Assistant reauthentication flow (`async_step_reauth`) when Greenely credentials become invalid, separating authentication errors from transient network outages.
- English (`en`) and Swedish (`sv`) UI and entity translations.
- Home Assistant Marketplace metadata (`hacs.json`, `manifest.json`) and GitHub Actions CI workflows for `hassfest`, `hacs/action`, and unit tests.

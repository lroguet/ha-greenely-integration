# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.4-beta.4] - 2026-12-16

### Changed
- Named each facility's service device after its config entry title (for example, `Greenely Energy (Storgatan 1)`) and added `model` and `configuration_url` to `DeviceInfo` so multi-facility setups have distinct devices out of the box.
- Exposed public `diagnostics_summary()` methods on both coordinators, included `current_month` and `quarter_hourly_previous_day_count`, and redacted `title`, `unique_id`, and `facility_id` across the entire diagnostics payload.
- Made facility selection dropdown labels language-neutral (`★` for the primary facility) and used a clean `—` fallback placeholder when reauthenticating/reconfiguring legacy entries without a stored facility ID.
- Expanded `README.md` with dedicated Home Assistant Quality Scale Gold documentation sections (Use cases, Supported regions & scope, Supported entities/statistics/actions, Examples with inline YAML, Data updates, Known limitations, Troubleshooting, Diagnostics, and Reconfiguration).

### Fixed
- Defined `_unrecorded_attributes` as a class attribute on `GreenelyPricesSensor` instead of an instance attribute in `__init__` so Home Assistant Core's `Entity.__init_subclass__` properly excludes `current_day`, `next_day`, and `previous_day` from recorder history.

## [1.3.4-beta.3] - 2026-12-15

### Added
- Diagnostics download (`diagnostics.py`) with automatic redaction of credentials and PII.
- Icon translations (`icons.json`) with per-state icons for relative price level sensors and a service icon for `greenely_energy.get_prices`.
- Reconfiguration flow (`async_step_reconfigure`) to update Greenely credentials from the UI without waiting for authentication failure, with email/facility placeholders in reauth and reconfigure prompts.
- Translations for all setup/coordinator exceptions and custom sensor attributes (`en`, `fi`, `sv`), plus `"connectivity": ["cloud"]` in `manifest.json`.
- Project tooling config (`pyproject.toml`) and Ruff linting / coverage gate in GitHub Actions workflows.

### Changed
- Migrated `GreenelyApi` to native `async` using Home Assistant's injected `httpx.AsyncClient` and `asyncio.Lock`.
- Refactored price and price-level sensors onto `SensorEntityDescription` with `suggested_display_precision`, extracted coordinator outage/fetch helpers, and consolidated shared constants in `const.py`.
- Automatically remove orphaned entity registry entries when `prices` or `energy_statistics` options are disabled on reload.
- Relaxed minimum Home Assistant version in `hacs.json` to `2026.11.0`.

### Fixed
- Prevented pending initial Long-Term Statistics backfills from triggering a shorter 7-day backfill that resets cumulative sums before recorder commits, and guarded `extract_last_stat()` against null/invalid `sum` values.
- Replaced naive timestamp shifting with PEP 495 DST disambiguation across statistics, spot prices, and service slot synthesis, fixing spring-forward +1h cascades and non-epoch fall-back lookups.
- Removed eager top-level `ensure_auth()` calls from coordinators so cached spot prices and up-to-date statistics survive JWT expiry during outages, and protected cached schedules from empty `{"data": {}}` responses, boundary-crossing races, and stale `current_month` values across month rollovers.
- Evaluated Nord Pool `13:00` day-ahead publication in `Europe/Stockholm` (CET/CEST) and checked exact DST day lengths (`23`/`24`/`25` hours) in `is_complete_day()`.
- Kept `GreenelyPricesCoordinator` polling active for `greenely_energy.get_prices` even when all price sensors are disabled, shut down coordinators if platform setup fails, and allowed translated `ServiceValidationError` checks to execute for `get_prices`.
- Hardened API token/header concurrency, JWT whitespace stripping, `"data"` key validation, HTTP `400`/`422`-only hourly cost fallback, URL encoding for facility IDs, IEEE 754 price-level ratio consistency, and config/reauth/options edge cases.

## [1.3.4-beta.2] - 2026-12-15

### Changed
- Satisfied Home Assistant Integration Quality Scale **Silver** tier requirements: defined `PARALLEL_UPDATES = 0` on the sensor platform, downgraded per-request API error logs to `DEBUG` with single-shot outage warning and recovery `INFO` logging in both coordinators, removed unused `GreenelyApi.check_auth()` and `GreenelyApi.login()` wrappers, documented setup parameters in `README.md`, and reached 100% statement and branch test coverage (85 unit tests).

### Fixed
- Reset dynamically shortened coordinator `update_interval` values on outage `UpdateFailed` errors (15 minutes for spot prices; clock-aligned next-hour `:15 + jitter` for statistics) to prevent tight retry loops during Greenely API outages.
- Removed the implicit `/v1/facilities/` fetch from `GreenelyApi._login_unlocked()`, preventing a potential `RecursionError` on `401`/`403` facility responses and eliminating duplicate facility requests during setup and config flow.
- Hardened Greenely API JSON parsing against non-JSON HTTP 200 responses, unexpected payload shapes, and missing/empty JWT tokens; accepted empty/list `"data"` payloads on hourly and monthly endpoints; stripped stale `Authorization` headers from `/v1/login` requests; and guarded non-numeric `"cost"` values in `calculate_monthly_cost()`.
- Preserved cached spot-price sensors when `get_monthly_cost()` raises `GreenelyConnectionError`, and prevented duplicate outage refreshes from `_handle_price_boundary()` while the coordinator's retry timer is already active.
- Avoided repeating full 365-day chunked backfills and `INFO` log spam on every hourly poll when a statistics series (such as cost on unsupported plans) returns empty history, falling back to a bounded recent lookback window once an initial backfill completes.

## [1.3.4-beta.1] - 2026-12-15

### Changed
- Aligned `GreenelyStatisticsCoordinator` hourly electricity consumption and cost Long-Term Statistics polling to `:15` past each UTC hour with deterministic per-facility jitter (`0–119 s`, DST-safe) instead of drifting relative to Home Assistant startup time.
- Added a single fallback retry at `:35` past the hour (+ same jitter) when a synced series is exactly one completed hour behind (`current_hour - 2h`), catching delayed Greenely hourly finalizations promptly without adding extra API calls for DSO-delayed accounts.

## [1.3.3] - 2026-12-08

### Fixed
- Updated `.github/workflows/release.yaml` to trigger on `v*` tag pushes and attach `greenely_energy.zip` to a draft GitHub Release before publishing, ensuring compatibility with GitHub Immutable Releases so `greenely_energy.zip` is included in the published release.

## [1.3.2] - 2026-12-08

### Added
- Dedicated automation and helper guide in `documentation/automations.md`, including an optimal appliance start template helper (dishwasher cycle finishing before 06:00 using quarter-hourly prices), threshold-free `price_level` automations, and `greenely_energy.get_prices` examples.
- GitHub Actions release workflow (`.github/workflows/release.yaml`) that automatically builds and attaches `greenely_energy.zip` to published GitHub Releases (with `workflow_dispatch` support for backfilling existing tags).

### Changed
- Enabled `zip_release` (`greenely_energy.zip`) and `hide_default_branch` in `hacs.json` so Home Assistant Marketplace installs from the release ZIP asset and tracks release download counts.
- Moved automation examples out of `documentation/dashboards.md` into `documentation/automations.md` and updated links in `README.md`.

## [1.3.1] - 2026-12-07

### Fixed
- Added a 7-day rolling lookback reconciliation for hourly electricity consumption and cost Long-Term Statistics (`greenely_energy:<facility_id>_electricity_consumption` and `greenely_energy:<facility_id>_electricity_cost`), automatically backfilling delayed or missing hours and updating revised values while recalculating downstream cumulative sums.
- Prevented caught-up statistics refreshes from skipping API syncs when an hourly gap exists within the 7-day lookback window, while preserving append-only fallback if recorder period statistics are unavailable.
- Expanded unit test suite to 66 tests covering reconciliation helpers, gap healing, value revisions, and fallback behavior.

## [1.3.0] - 2026-12-06

### Added
- Finnish translations (`fi.json`) and Finland (`FI`) market support in `hacs.json`.
- Opt-in quarter-hourly (15-minute) spot price and relative price level sensors (`sensor.greenely_energy_quarter_hourly_prices` and `sensor.greenely_energy_quarter_hourly_price_level`), disabled by default, parsed from Greenely's embedded `quarters_prices` payload with zero extra API requests ([#4](https://github.com/lroguet/ha-greenely-integration/issues/4)).
- `greenely_energy.get_prices` response action (`SupportsResponse.ONLY`, with `CONFIG_SCHEMA` in `__init__.py`) returning DST-safe ISO-8601 `hourly` or `quarter_hourly` price schedules (`previous_day`, `current_day`, `next_day`, or `all`) from the coordinator cache, with translated validation/error messages in English, Swedish, and Finnish.
- Expanded unit test suite to 61 tests with 100% statement and branch coverage on `prices.py` and `services.py`.

### Changed
- Replaced the hourly `:00:01` rollover listener with local `:00`, `:15`, `:30`, and `:45` boundary updates to advance cached hourly and quarter-hourly prices without extra cloud polling.
- Upgraded spot-price parsing and rollover (`prices.py`) to resolve UTC Unix epoch keys into DST-exact `PriceSlot` intervals and prevent stale `previous_day` schedules after multi-day gaps.
- Added `_unrecorded_attributes` for `current_day`, `next_day`, and `previous_day` on both price sensors to keep daily schedule attributes out of Home Assistant's recorder history.
- Simplified `README.md` into a concise overview and cleaned up `documentation/dashboards.md` (removed archived `apexcharts-card` examples and documented `greenely_energy.get_prices`).

## [1.2.0] - 2026-12-04

### Added
- Field descriptions (`data_description`) for all config, reauthentication, and options flow steps in English (`en.json`) and Swedish (`sv.json`).
- Shared `GreenelyEntity` base class in `entity.py` and dedicated `coordinator.py` module for `GreenelyPricesCoordinator` and `GreenelyStatisticsCoordinator`.
- Documentation in `README.md` covering prerequisites, reauthentication, dynamic currency support, and integration removal steps.

### Changed
- Cached JWT authentication with proactive `exp` refresh and thread-safe retry-on-`401`/`403`, eliminating per-poll `GET /v1/checkauth` requests while preserving automatic reauthentication on invalid credentials.
- Replaced 10-minute spot-price polling with local `:00:01` hour-boundary state rollover (zero API calls, including automatic midnight schedule rotation), 15-minute day-ahead checks starting at 13:00 until a full day-ahead schedule (`>= 23` hours, DST-safe) is published, and hourly `current_month` cost refreshes (~85% fewer daily API requests). Transient spot-price fetch failures preserve valid cached today schedules instead of marking price sensors unavailable.
- Upgraded config, reauthentication, and options flows to use Home Assistant UI selectors, preserve the submitted email on authentication/connection errors, and stop duplicating `facility_id` in entry options.
- Expanded unit test suite to 47 tests with 100% statement and branch coverage on `config_flow.py` and `entity.py`.

### Fixed
- Hardened `async_setup_entry` so facility lookup failures raise `ConfigEntryAuthFailed` or `ConfigEntryNotReady` and `statistics_coordinator` is shut down cleanly if `prices_coordinator` fails its initial refresh.

## [1.1.0] - 2026-12-03

### Added
- Relative price level enum sensor (`sensor.greenely_energy_price_level`) classifying the current hour's spot price as `very_cheap`, `cheap`, `normal`, `expensive`, or `very_expensive` relative to today's 24-hour average, with `reference_average` and `price_ratio` attributes and English/Swedish state translations ([#1](https://github.com/lroguet/ha-greenely-integration/issues/1)).
- Per-hour `level` classification added to every entry in `current_day`, `next_day`, and `previous_day` attributes on `sensor.greenely_energy_prices` (computed against each day's own 24-hour average).

### Changed
- Refined Home Assistant Marketplace integration categories in `manifest.json` to `energy.meters_monitoring` and `energy.energy_prices`.
- Restricted GitHub Actions workflows (`hacs.yaml`, `hassfest.yaml`, `tests.yaml`) to `contents: read` permissions.
- Restructured `tests/` into Home Assistant's 1-file-per-module layout (`test_init.py`, `test_api.py`, `test_config_flow.py`, `test_prices.py`, `test_sensor.py`, `test_statistics.py`, `test_metadata.py`) with shared stubs in `tests/common.py`.
- Switched the unit test workflow (`tests.yaml`) to run via `pytest` with `pytest-cov` and generate a Cobertura `coverage.xml` report.
- Added Codecov coverage badge and refined the Energy Dashboard introduction and Credits section in `README.md`.

## [1.0.2] - 2026-11-30

### Added
- Spot price dashboard and template sensor examples in `documentation/dashboards.md` (`apexcharts-card`, built-in Markdown card, and `configuration.yaml` template sensors).

### Changed
- Updated screenshots under `documentation/screenshots/` to match the `Greenely Energy` integration name and domain.
- Updated `README.md` with GitHub release badges, fork attribution/coexistence note, and a link to `documentation/dashboards.md`.

## [1.0.1] - 2026-11-29

### Changed
- Redesigned Greenely Energy local brand icons (`icon.png`, `icon@2x.png`) with an original obsidian meter-gauge tile inspired by Greenely's color palette.

### Added
- Dark-mode icon variants (`dark_icon.png`, `dark_icon@2x.png`) and light/dark landscape logos (`logo.png`, `logo@2x.png`, `dark_logo.png`, `dark_logo@2x.png`) under `custom_components/greenely_energy/brand/`.

## [1.0.0] - 2026-11-29

### Added
- Native Home Assistant Energy Dashboard integration using external Long-Term Statistics (`greenely_energy:<facility_id>_electricity_consumption` and `greenely_energy:<facility_id>_electricity_cost`) with configurable historical backfill (default 365 days) and DST-safe hourly parsing.
- `sensor.greenely_energy_yesterday_usage` coordinator-backed energy sensor derived from hourly consumption data with zero extra API requests.
- `sensor.greenely_energy_prices` coordinator-backed spot price sensor (polled every 10 minutes) exposing live hourly price, `current_day`, `next_day`, and `previous_day` schedules, and `current_month` cost.
- Two-step UI configuration flow (Greenely credentials followed by facility selection with primary facility pre-selected) and simplified options flow (`energy_statistics`, `statistics_backfill_days`, `prices`).
- Automatic Home Assistant reauthentication flow (`async_step_reauth`) when Greenely credentials become invalid, separating authentication errors from transient network outages.
- English (`en`) and Swedish (`sv`) UI and entity translations.
- Home Assistant Marketplace metadata (`hacs.json`, `manifest.json`) and GitHub Actions CI workflows for `hassfest`, `hacs/action`, and unit tests.

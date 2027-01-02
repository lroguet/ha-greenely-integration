# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.6-beta.2] - 2027-01-02

### Added
- **Dynamic historical backfill**: Increasing **Statistics backfill days** in Options after setup (for example, `365 → 730`) now automatically detects the extended window and backfills earlier available hourly consumption and cost history in the background while shifting existing cumulative Long-Term Statistics sums seamlessly with zero Energy Dashboard discontinuities.
- Persisted per-series backfill start watermarks (`statistics_backfill_start`) in config entry data so normal hourly polls and Home Assistant restarts skip redundant recorder scans and never re-fetch empty older history when customer tenure is shorter than `statistics_backfill_days`, while lowering `statistics_backfill_days` preserves existing data and manually deleting statistics in Home Assistant resets the watermark for a clean re-import.

### Changed
- Updated Options descriptions across English (`en`), Swedish (`sv`), and Finnish (`fi`) to reflect dynamic background backfill when increasing **Statistics backfill days**.
- Updated `README.md` (moved **Prerequisites** outside the Marketplace-excluded section, documented dynamic backfill, noted the primary `★` facility dropdown and solar/grid-export limitation) and refreshed the sign-in, facility selection, and options dialog screenshots under `documentation/screenshots/`.

### Fixed
- Automatically resumes interrupted initial historical backfills (for example, if Home Assistant restarts or Options are saved before the first background backfill finishes) instead of leaving only the initial 7-day window imported.

## [1.3.6-beta.1] - 2027-01-01

### Added
- **Fast 7-day initial sync + background historical backfill**: First setup now imports the most recent 7 days synchronously so setup finishes quickly and `Yesterday usage` is immediately available, then automatically backfills older hourly history (`>7` days, up to 3,650 days) in a cancellable background task while shifting cumulative Long-Term Statistics sums seamlessly with zero Energy Dashboard spikes.
- **Platinum-grade typing & CI enforcement**: Added `py.typed`, fixed all `mypy --strict` issues across the integration, expanded Ruff linting (`I`, `ASYNC`, `DTZ`, `SIM`, `C4`, `RUF`), and added `mypy`, `ruff`, and `pyyaml` checks to both `tests.yaml` and `release.yaml` workflows.
- Added `no_features_enabled` validation in Options Flow (requiring at least one of **Energy Dashboard statistics** or **Spot prices** to stay enabled), `no_loaded_entries` error handling for `greenely_energy.get_prices`, and an options dialog description across English (`en`), Swedish (`sv`), and Finnish (`fi`).

### Changed
- **Eliminated blocking import-time I/O (`async-dependency`)**: Removed import-time `manifest.json` file reading from `api.py` and injected the integration version asynchronously via `async_get_integration(hass, DOMAIN)`.
- Migrated `GreenelyOptionsFlow` to `OptionsFlowWithReload` with `add_suggested_values_to_schema` and removed `entry.add_update_listener`, eliminating redundant double reloads during reauthentication and reconfiguration.
- Added `"price_ratio"` and `"reference_average"` to `_unrecorded_attributes` on price-level sensors to eliminate unnecessary Recorder database churn.
- Expanded `diagnostics.py` redaction (`TO_REDACT`) for defense-in-depth and included `quarter_hourly_current_price`, `quarter_hourly_price_level`, and `background_backfill_active` in coordinator diagnostics summaries.
- Decorated `async_setup_services` with `@callback`, raised `ServiceValidationError` for `prices_disabled`, normalized `None`/whitespace inputs in `greenely_energy.get_prices`, and removed the redundant default `yesterday_usage` icon override from `icons.json`.
- Persisted resolved `facility_id` (and `unique_id`) on legacy config entries while deduplicating `/v1/facilities/` lookups on setup, backfilled missing `facility_timezone` during reauth/reconfigure, and deduplicated legacy entries in facility selection.
- Added a callout in `README.md` inviting solar panel / grid export users to share redacted diagnostics via [#5](https://github.com/lroguet/ha-greenely-integration/issues/5), wrapped GitHub-only `README.md` sections with `ha-marketplace:exclude` markers, documented the `get_prices` response schema inline, fixed the v1.3.5 `HTTP 401` retry doc regression, updated sensor/data-update/troubleshooting docs, and added Keep a Changelog comparison links.

### Fixed
- Fixed a concurrent HTTP `401` JWT refresh race that could send an empty `Authorization` header after a failed refresh, and propagated persistent post-refresh `401` responses as `GreenelyAuthError`.
- Stopped swallowing `GET` transport, HTTP `429`, and `5xx` errors to `None`; added bounded retries honoring `Retry-After` headers and raised `GreenelyConnectionError` on exhaustion.
- Added HTTP `400`/`422` fallback without `operation=sum` to `async_get_monthly_cost` (matching `async_get_hourly_cost`) and replaced host-local `date.today()` fallbacks with `dt_util.now().date()`.
- Fixed midnight schedule rollover emitting a transient `unknown` → `unavailable` state flicker, guarded `_handle_price_boundary` while unavailable, switched quarter-boundary detection to DST-exact epoch buckets, added a 10-minute expiry guard to `_pending_initial_import`, and added `math.isfinite` validation to `extract_hourly_sums`.

## [1.3.5] - 2026-12-31

### Changed
- Replaced the legacy `User-Agent: Android 2 111` header with `HomeAssistant-GreenelyEnergy/<version>` loaded dynamically from `manifest.json`.
- Replaced the hardcoded `Accept-Language: sv-SE` header with a language derived from Home Assistant's configured language (`hass.config.language`), mapped to Greenely-supported locales (`en`, `fi`, `sv`, defaulting to `en`).
- Updated the Energy Dashboard screenshot and documentation in `README.md` to showcase multi-facility setups.

### Fixed
- Persisted and resolved each facility's IANA timezone reported by Greenely's `/v1/facilities/` API (backfilling existing config entries on setup via non-blocking `dt_util.async_get_time_zone()` with fallback to Home Assistant's default timezone) and used it across both coordinators, midnight schedule rollovers, `greenely_energy.get_prices`, and diagnostics—preventing incomplete `next_day` schedules and 15-minute polling loops in cross-border SE/FI or UTC setups.
- Switched `yesterday_usage`'s recorder fallback query from `"day"` to `"hour"` buckets so cross-timezone facilities sum over their exact UTC midnight-to-midnight window rather than Home Assistant's default timezone.
- Fixed `is_day_ahead_window()` and `compute_next_prices_update_interval()` so `00:00–00:59` EET (`23:00–23:59` CET of the previous day) no longer triggers unnecessary 15-minute day-ahead retries.
- Aligned `POST /v1/login` authentication errors to HTTP `401` and `422` (matching Greenely's FastAPI wrong-credentials and validation responses) instead of `400`/`403`, preventing proxy or WAF `403` responses from falsely triggering Home Assistant reauthentication flows.
- Narrowed authenticated `GET` JWT refresh retries to HTTP `401` (matching Greenely's endpoints and Android app), avoiding redundant re-login attempts on genuine `403` responses.

## [1.3.4] - 2026-12-20

### Added
- **Home Assistant Quality Scale Silver & Gold tier compliance**:
  - Diagnostics download (`diagnostics.py`) with automatic redaction of credentials, street/zip code, entry title, unique ID, and facility ID, backed by public `diagnostics_summary()` methods on both coordinators.
  - Icon translations (`icons.json`) with per-state icons for relative price level sensors and a service icon for `greenely_energy.get_prices`.
  - Reconfiguration flow (`async_step_reconfigure`) to update Greenely credentials proactively from the UI, with email/facility placeholders in both reauthentication and reconfiguration dialogs.
  - Full translations across English (`en`), Swedish (`sv`), and Finnish (`fi`) for all setup/coordinator/service exceptions and custom sensor attributes, plus `"connectivity": ["cloud"]` in `manifest.json`.
  - Comprehensive Gold-tier documentation in `README.md` (Use cases, Supported regions & scope, Supported entities/statistics/actions, Examples with inline YAML, Data updates, Known limitations, Troubleshooting, Diagnostics, and Reconfiguration).
- Project tooling config (`pyproject.toml`) and Ruff linting + 95% branch coverage gate in GitHub Actions workflows (92 unit tests with 100% statement and branch coverage).

### Changed
- Migrated `GreenelyApi` to native `async` using Home Assistant's injected `httpx.AsyncClient` and `asyncio.Lock`.
- Aligned `GreenelyStatisticsCoordinator` hourly Long-Term Statistics polling to `:15` past each UTC hour with deterministic per-facility jitter (`0–119 s`), plus a single `:35` (+ jitter) fallback retry when a series is exactly one completed hour behind.
- Named each facility's service device after its config entry title (for example, `Greenely Energy (Storgatan 1)`) and added `model` and `configuration_url` to `DeviceInfo` so multi-facility setups have distinct devices out of the box.
- Refactored price and price-level sensors onto `SensorEntityDescription` with `suggested_display_precision`, defined `PARALLEL_UPDATES = 0`, downgraded per-request API error logs to `DEBUG` with single-shot outage warning and recovery `INFO` logging, and automatically removed orphaned entity registry entries when `prices` or `energy_statistics` options are disabled.
- Made facility selection dropdown labels language-neutral (`★` for the primary facility) and used a clean `—` fallback placeholder when reauthenticating/reconfiguring legacy entries without a stored facility ID.
- Relaxed minimum Home Assistant version in `hacs.json` to `2026.11.0`.

### Fixed
- Defined `_unrecorded_attributes` as a class attribute on `GreenelyPricesSensor` instead of an instance attribute in `__init__` so Home Assistant Core's `Entity.__init_subclass__` properly excludes `current_day`, `next_day`, and `previous_day` from recorder history.
- Prevented pending initial Long-Term Statistics backfills from triggering a shorter 7-day backfill that resets cumulative sums before recorder commits, guarded `extract_last_stat()` against invalid `sum` values, and avoided repeating full 365-day backfills / `INFO` log spam when a statistics series returns empty history.
- Replaced naive timestamp shifting with PEP 495 DST disambiguation across statistics, spot prices, and service slot synthesis, evaluated Nord Pool `13:00` day-ahead publication in `Europe/Stockholm` (CET/CEST), and checked exact DST day lengths (`23`/`24`/`25` hours) in `is_complete_day()`.
- Removed eager top-level `ensure_auth()` calls and implicit `/v1/facilities/` login fetches (preventing potential `RecursionError` and duplicate requests), reset shortened coordinator `update_interval` values on outage failures, and preserved cached spot prices across transient spot/monthly-cost outages, empty `{"data": {}}` responses, boundary races, and month rollovers.
- Kept `GreenelyPricesCoordinator` polling active for `greenely_energy.get_prices` even when all price sensors are disabled, shut down coordinators cleanly if platform setup fails, and allowed translated `ServiceValidationError` checks to execute for `get_prices`.
- Hardened API JSON parsing, token/header concurrency, JWT whitespace stripping, `"data"` key and list/dict payload validation, HTTP `400`/`422`-only hourly cost fallback, URL encoding for facility IDs, IEEE 754 price-level ratio consistency, and config/reauth/options edge cases.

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

[1.3.6-beta.2]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.6-beta.1...v1.3.6-beta.2
[1.3.6-beta.1]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.5...v1.3.6-beta.1
[1.3.5]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.4...v1.3.5
[1.3.4]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.3...v1.3.4
[1.3.3]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/lroguet/ha-greenely-integration/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/lroguet/ha-greenely-integration/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/lroguet/ha-greenely-integration/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/lroguet/ha-greenely-integration/compare/v1.0.2...v1.1.0
[1.0.2]: https://github.com/lroguet/ha-greenely-integration/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/lroguet/ha-greenely-integration/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/lroguet/ha-greenely-integration/releases/tag/v1.0.0

"""Constants for the Greenely integration."""

DOMAIN = "greenely"

SENSOR_YESTERDAY_USAGE_NAME = "Greenely Yesterday Usage"
SENSOR_PRICES_NAME = "Greenely Prices"

GREENELY_PRICES = "prices"
GREENELY_ELECTRICITY_PRODUCTION = "electricity_production"
# Legacy option key retained for backward-compatible reading of existing config entries
GREENELY_DAILY_PRODUCED_ELECTRICITY = "daily_produced_electricity"
GREENELY_FACILITY_ID = "facility_id"
GREENELY_HOMEKIT_COMPATIBLE = "homekit_compatible"
GREENELY_ENERGY_STATISTICS = "energy_statistics"
GREENELY_STATISTICS_BACKFILL_DAYS = "statistics_backfill_days"

DEFAULT_STATISTICS_BACKFILL_DAYS = 365

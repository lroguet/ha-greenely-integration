"""Constants for the Greenely Energy integration."""

DOMAIN = "greenely_energy"

GREENELY_PRICES = "prices"
GREENELY_FACILITY_ID = "facility_id"
GREENELY_FACILITY_TIMEZONE = "facility_timezone"
GREENELY_ENERGY_STATISTICS = "energy_statistics"
GREENELY_STATISTICS_BACKFILL_DAYS = "statistics_backfill_days"
GREENELY_STATISTICS_BACKFILL_STATE = "statistics_backfill_start"

DEFAULT_STATISTICS_BACKFILL_DAYS = 365
INITIAL_SYNC_DAYS = 7
MIN_STATISTICS_BACKFILL_DAYS = 1
MAX_STATISTICS_BACKFILL_DAYS = 3650

STATISTICS_SENSOR_KEYS: tuple[str, ...] = ("yesterday_usage",)
PRICES_SENSOR_KEYS: tuple[str, ...] = (
    "prices",
    "price_level",
    "quarter_hourly_prices",
    "quarter_hourly_price_level",
)

DEFAULT_CURRENCY = "SEK"
COST_SCALE_DIVISOR = 100000.0

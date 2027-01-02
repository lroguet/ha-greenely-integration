<!-- ha-marketplace:exclude-start -->
![GitHub Release](https://img.shields.io/github/v/release/lroguet/ha-greenely-integration)
![GitHub Release Date](https://img.shields.io/github/release-date/lroguet/ha-greenely-integration)
![Codecov](https://img.shields.io/codecov/c/github/lroguet/ha-greenely-integration)
<!-- ha-marketplace:exclude-end -->

# Greenely Energy

Custom integration to import hourly electricity usage, cost, and spot prices from the Nordic electricity provider [Greenely](https://www.greenely.com/) (Sweden and Finland) into [Home Assistant](https://www.home-assistant.io/). Hourly kWh consumption and electricity cost work out of the box with Home Assistant's native [Energy Dashboard](https://www.home-assistant.io/docs/energy/)—no templates, helpers, or extra add-ons required.   

<!-- ha-marketplace:exclude-start -->
> [!NOTE]
> **Have solar panels with Greenely?** We'd love to add support for **solar production** and **electricity sold back to the grid** (including Energy Dashboard *Return to grid* & compensation tracking), but we don't have access to a solar facility to inspect real API responses. If you're willing to share anonymized API samples or test a beta build, please comment on [issue #5](https://github.com/lroguet/ha-greenely-integration/issues/5).
<!-- ha-marketplace:exclude-end -->

## Use cases

- **Native Energy Dashboard tracking**: Populate Home Assistant's Energy Dashboard with hourly electricity consumption and total cost, including historical backfill up to 10 years.
- **Load shifting & smart automations**: Run EV chargers, dishwashers, washing machines, water heaters, or heat pumps during the cheapest hours or 15-minute windows using relative price level sensors, quarter-hourly prices, or `greenely_energy.get_prices`.
- **Price visibility & alerts**: Display today's and tomorrow's electricity spot price curves and running monthly cost on dashboards, or send notifications for upcoming cheap/expensive periods.
- **Multi-facility monitoring**: Monitor multiple Greenely electricity facilities (for example, a primary home and a summer cabin) under one Home Assistant instance.

## Supported regions & scope

**Greenely Energy** is a cloud service integration (`integration_type: service`) with no local hardware requirements:

- **Supported markets**: **Sweden (`SE`)** and **Finland (`FI`)**.
- **Supported accounts**: Any active Greenely account with one or more registered electricity facilities (each facility is added as its own config entry).
- **Supported UI languages**: English (`en`), Swedish (`sv`), and Finnish (`fi`).
- **Not supported**: Greenely live P1/HAN hardware meter dongles and in-app smart device controls (such as EV smart charging, batteries, solar inverters, or heat pump controls managed inside the Greenely mobile app).

## Prerequisites

- An active **Greenely** account (the email and password used to sign in to the Greenely mobile app) with at least one registered electricity facility.
- Home Assistant **2026.11.0+** with the `recorder` integration enabled (enabled by default).

<!-- ha-marketplace:exclude-start -->
## Installation

Requires **Home Assistant 2026.11.0+**.

### Home Assistant Marketplace (recommended)

1. Open **Settings → Marketplace** in Home Assistant.
2. In the top-right corner, select **Add from link**.
3. Under **GitHub link**, enter `https://github.com/lroguet/ha-greenely-integration` (or `lroguet/ha-greenely-integration`) and click **Add**. *(If you haven't linked a GitHub account to Marketplace yet, Home Assistant will prompt you to sign in via GitHub.)*
4. Select **Greenely Energy** from your Marketplace list and click **Install**.
5. Restart Home Assistant if prompted.

### Manual

1. Copy `custom_components/greenely_energy` into your `<config dir>/custom_components/` directory.
2. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

Go to **Settings → Devices & Services → Add Integration** and search for **Greenely Energy**:

1. Enter your Greenely **Email** and **Password**.

   <p>
   <img src="./documentation/screenshots/greenely-sign-in.png" alt="Greenely sign-in dialog" width="480" /><br />
   <em>Sign in with your Greenely account credentials.</em>
   </p>

2. Select the **Facility** you want to configure from the dropdown fetched from your Greenely account (the primary facility is marked with `★` and pre-selected; repeat setup if you want to add additional facilities).

   <p>
   <img src="./documentation/screenshots/greenely-choose-facility.png" alt="Greenely facility selection dialog" width="480" /><br />
   <em>Choose the facility to configure (your primary facility is marked with ★ and pre-selected).</em>
   </p>

### Setup parameters

| Parameter | Required | Description |
| :--- | :---: | :--- |
| **Email** | Yes | The email address registered to your Greenely account (the same email used to sign in to the Greenely mobile app). |
| **Password** | Yes | The password for your Greenely account. |
| **Facility** | Yes | The electricity facility fetched from your Greenely account to import data for (your primary facility is pre-selected; repeat setup to add additional facilities). |

### Options

Open **Settings → Devices & Services → Greenely Energy → Configure**:

| Option | Type | Default | Description |
| :--- | :--- | :---: | :--- |
| **Energy Dashboard statistics** | boolean | `true` | Imports hourly kWh consumption and cost into Home Assistant Long-Term Statistics and creates `sensor.greenely_energy_yesterday_usage`. |
| **Statistics backfill days** | number (`1–3650`) | `365` | Days of hourly history to import (the most recent 7 days import immediately; older history backfills in the background). Increasing this value later automatically backfills older available history in the background; decreasing it preserves already-imported data. |
| **Spot prices** | boolean | `true` | Creates hourly price and price level sensors (enabled) plus opt-in quarter-hourly sensors (disabled by default) and enables the `greenely_energy.get_prices` action. |

At least one feature (**Energy Dashboard statistics** or **Spot prices**) must remain enabled when saving options—unchecking both displays a validation error. Disabling either feature automatically removes its corresponding unused sensor entities from the entity registry when the entry reloads.

<p>
<img src="./documentation/screenshots/greenely-options.png" alt="Greenely options dialog" width="480" /><br />
<em>Integration options for Energy Dashboard statistics, backfill window, and spot prices.</em>
</p>

### Reconfiguration & reauthentication

- **Reconfigure proactively**: To update your Greenely email or password before credentials expire, open **Settings → Devices & Services → Greenely Energy**, click the three-dot menu (`⋮`) next to the facility entry, and choose **Reconfigure**.
- **Automatic reauthentication**: If your credentials expire or your password changes, Home Assistant displays an automatic **Reauthenticate** prompt on the **Greenely Energy** card.

In both flows, sign in with the Greenely account that owns the configured facility—your existing entities, entity IDs, and imported Energy Dashboard statistics are preserved.

## Supported entities, statistics & actions

### Sensors

Each configured facility creates a distinct service device named after that facility (for example, **Greenely Energy (Storgatan 1)**) with up to 5 sensors depending on your enabled options:

| Entity *(example ID)* | Default | Unit | Device class | State class | Option | Attributes |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| `sensor.greenely_energy_yesterday_usage` | Enabled | `kWh` | `energy` | — | Energy Dashboard statistics | `date` (ISO date of yesterday's total) |
| `sensor.greenely_energy_prices` | Enabled | `<currency>/kWh` | — | `measurement` | Spot prices | `current_day`*, `next_day`*, `previous_day`*, `current_month` |
| `sensor.greenely_energy_price_level` | Enabled | — | `enum` (`very_cheap` … `very_expensive`) | — | Spot prices | `reference_average`*, `price_ratio`* |
| `sensor.greenely_energy_quarter_hourly_prices` | Disabled | `<currency>/kWh` | — | `measurement` | Spot prices | `current_day`*, `next_day`*, `previous_day`*, `current_month` |
| `sensor.greenely_energy_quarter_hourly_price_level` | Disabled | — | `enum` (`very_cheap` … `very_expensive`) | — | Spot prices | `reference_average`*, `price_ratio`* |

\* Excluded from Home Assistant's Recorder DB (`_unrecorded_attributes`) to avoid unnecessary database bloat and churn: `current_day`, `next_day`, and `previous_day` contain daily schedule lists (`date`, `time`, `price`, `level`), while `reference_average` and `price_ratio` are derived metrics on the price level sensors.

> [!NOTE]
> New installations derive entity IDs from the facility device name (for example, `sensor.greenely_energy_storgatan_1_prices`). Check your exact entity IDs under **Settings → Devices & Services → Greenely Energy**.

To enable the 15-minute quarter-hourly sensors, open your facility's device page under **Settings → Devices & Services → Greenely Energy** and enable the quarter-hourly prices and/or quarter-hourly price level sensors.

#### Relative price levels

`sensor.greenely_energy_price_level` and `sensor.greenely_energy_quarter_hourly_price_level` classify the active slot against today's daily average (`reference_average`), exposing `price_ratio` (`current_price / reference_average`) for threshold-free automations:

| State | Rule |
| :--- | :--- |
| `very_cheap` | `price <= 0` or `price_ratio <= 0.60` |
| `cheap` | `0.60 < price_ratio <= 0.90` |
| `normal` | `0.90 < price_ratio < 1.15` |
| `expensive` | `1.15 <= price_ratio < 1.40` |
| `very_expensive` | `price_ratio >= 1.40` (or `price > 0` when `reference_average <= 0`) |

Each day's per-slot `level` in `current_day`, `next_day`, and `previous_day` is computed against that day's own average.

### External Long-Term Statistics & Energy Dashboard

When **Energy Dashboard statistics** is enabled, finalized hourly data is imported directly into Home Assistant's recorder as external Long-Term Statistics:

- `greenely_energy:<facility_id>_electricity_consumption` — cumulative hourly consumption (`kWh`)
- `greenely_energy:<facility_id>_electricity_cost` — cumulative hourly electricity cost (in your Home Assistant currency, defaulting to `SEK`; supports negative spot-price hours)

To connect them to Home Assistant's Energy Dashboard:

1. Open **Settings → Dashboards → Energy**.
2. Under **Electricity grid → Grid consumption**, click **Add consumption**.
3. Select **Greenely Energy `<facility_id>` Electricity Consumption** (`greenely_energy:<facility_id>_electricity_consumption`).
4. Under **Track total costs**, choose **Use an entity tracking the total costs** and select **Greenely Energy `<facility_id>` Electricity Cost** (`greenely_energy:<facility_id>_electricity_cost`). *(Do not select `sensor.greenely_energy_prices` here—that entity reports the live hourly rate, not cumulative total cost.)*
5. Repeat steps 2–4 for each additional configured facility if you monitor multiple Greenely facilities.

<p>
<img src="./documentation/screenshots/greenely-energy-dashboard.png" alt="Home Assistant Energy Dashboard populated by Greenely Energy with multi-facility electricity consumption and cost" width="760" /><br />
<em>Home Assistant Energy Dashboard showing hourly electricity consumption, grid distribution, and total cost in SEK across two Greenely facilities.</em>
</p>

You can also visualize daily, weekly, or monthly bars on any regular dashboard using Home Assistant's built-in **Statistics Graph Card** with `greenely_energy:<facility_id>_electricity_consumption` and `stat_types: [change]`.

### Action: `greenely_energy.get_prices`

`greenely_energy.get_prices` is a response-only action (`SupportsResponse.ONLY`) that returns cached ISO-8601 hourly or 15-minute price slots from the coordinator without making extra cloud API requests. It works even if all price sensors are disabled in the entity registry, as long as the **Spot prices** option is enabled.

| Field | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `config_entry` | No* | Auto | Greenely Energy config entry ID to query (*required when multiple facilities have **Spot prices** enabled*). |
| `resolution` | No | `hourly` | `hourly` (60 min) or `quarter_hourly` (15 min). |
| `day` | No | `all` | `previous_day`, `current_day`, `next_day`, or `all`. |

Example call:

```yaml
action: greenely_energy.get_prices
data:
  resolution: quarter_hourly
  day: current_day
response_variable: price_schedule
```

Response payload structure:

```json
{
  "currency": "SEK",
  "unit": "SEK/kWh",
  "resolution": "quarter_hourly",
  "prices": [
    {
      "start": "2026-12-06T00:00:00+01:00",
      "end": "2026-12-06T00:15:00+01:00",
      "price": 3.0152,
      "level": "normal"
    }
  ]
}
```

See [documentation/automations.md](documentation/automations.md) for a full automation example using `greenely_energy.get_prices`.

## Examples

Trigger an automation during cheap hours without hardcoded price thresholds (replace the entity ID with your facility's price level sensor if it includes your street/facility name):

```yaml
alias: "Run EV charger during cheap electricity hours"
mode: single
triggers:
  - trigger: state
    entity_id: sensor.greenely_energy_price_level
    to:
      - very_cheap
      - cheap
actions:
  - action: switch.turn_on
    target:
      entity_id: switch.ev_charger
```

More ready-to-use examples:

- **[documentation/automations.md](documentation/automations.md)** — optimal appliance start template helper (15-minute dishwasher scheduling before 06:00), threshold-free `price_level` EV charging automation, and `greenely_energy.get_prices` examples.
- **[documentation/dashboards.md](documentation/dashboards.md)** — built-in Markdown price overview card and optional template sensors.

## Data updates

This integration uses **cloud polling** (`iot_class: cloud_polling`) against Greenely's API while minimizing unnecessary requests:

- **Hourly statistics & yesterday's usage**:
  - Polls clock-aligned at **`:15` past each UTC hour** plus a deterministic per-facility jitter (`0–119 s`) to avoid thundering-herd spikes.
  - If consumption or cost is exactly one completed hour behind (the most recently ended hour is still finalizing), schedules a single fallback retry at **`:35` past the hour** (+ jitter).
  - On first setup, imports the **most recent 7 days** synchronously so setup finishes quickly and `Yesterday usage` is immediately available, then automatically backfills any older history (`>7` days, up to `statistics_backfill_days`) in the background in 90-day chunks while keeping cumulative sums continuous. If you later increase **Statistics backfill days** (or if an initial backfill was interrupted by a restart/reload), the coordinator detects the extended window and backfills the earlier history in the background while shifting existing cumulative sums seamlessly. Subsequent syncs reconcile a **7-day rolling lookback** to backfill delayed grid-operator readings and update revised hours, skipping API calls entirely when already caught up with no gaps.
- **Spot prices & price levels**:
  - Advances sensor states **locally** (zero API calls) at **`:00:01`, `:15:01`, `:30:01`, and `:45:01`**, including automatic midnight schedule rotation in the **facility's timezone** (falling back to Home Assistant's timezone if unavailable).
  - Fetches today's schedule once per day, then checks every **15 minutes** starting at **13:00 `Europe/Stockholm` (CET/CEST)** (Nord Pool's day-ahead publication window) until tomorrow's complete schedule (`23`/`24`/`25` DST-exact hours) is published.
  - Refreshes **`current_month` cost hourly** and resets cleanly across month rollovers.
  - If Greenely's API is temporarily unreachable while today's schedule is already cached, price sensors stay available using cached data (logging a single warning on outage and a single info message on recovery). Retries run every **15 minutes** when today's schedule is incomplete or during the `13:00 CET/CEST` day-ahead window, and **hourly** otherwise when today's complete schedule is already cached.
- **Authentication & retries**: Caches the Greenely JWT, proactively refreshes 60 seconds before expiry, retries once automatically on HTTP `401`, and applies bounded retries with backoff on transient HTTP `429`/`5xx` or network errors.

## Known limitations

- **Unofficial mobile app API**: Greenely does not offer a public API; this integration uses Greenely's mobile app endpoints, which may change without notice.
- **No real-time power readings**: Only finalized hourly consumption/cost statistics and day-ahead spot prices are available. The in-progress current hour is intentionally excluded until finalized.
- **Grid operator (DSO) reporting delay**: Energy consumption and cost only appear once your local grid operator reports meter data to Greenely (often the next day, or up to several days later). The 7-day rolling lookback reconciles late and revised hours automatically.
- **Spot prices vs total electricity bill**: Spot price sensors expose Greenely's spot price payload and may not include grid transfer fees, fixed monthly charges, energy tax, or VAT depending on your tariff and market. Hourly cost statistics and `current_month` reflect what Greenely's cost endpoints return; some contracts may not include hourly cost history.
- **Quarter-hourly availability**: 15-minute price sensors require Greenely to include `quarters_prices` for your bidding zone/market.
- **Currency follows Home Assistant settings**: Price units (`<currency>/kWh`) and cost statistics use Home Assistant's configured currency (defaulting to `SEK` if unset) rather than a currency field from the Greenely API.
- **Cross-timezone price schedule attributes**: Each facility uses the timezone reported by Greenely (for example, `Europe/Stockholm` or `Europe/Helsinki`) for API queries, midnight rollovers, `yesterday_usage`, and schedule attributes (`current_day`, `next_day`, `previous_day`). For cross-timezone automations (such as monitoring a Finnish facility from a Swedish Home Assistant instance), use the `greenely_energy.get_prices` action, which returns offset-aware ISO-8601 timestamps (for example, `+02:00`).
- **No solar production / grid export yet**: Electricity produced by solar panels and sold back to the grid (*Return to grid* and feed-in compensation) is not currently imported.
- **Cloud-only & read-only**: Requires an internet connection and does not control devices linked inside the Greenely app.

## Troubleshooting

- **Invalid credentials or `wrong_account` during reauth/reconfigure**: Use **Reauthenticate** (or **⋮ → Reconfigure**) and sign in with the Greenely account that owns the configured facility ID.
- **"Today" is blank in the Energy Dashboard**: Your local grid operator likely reports meter readings to Greenely the following day, and the current in-progress hour is always skipped. **Yesterday**, **Week**, **Month**, and **Year** views populate automatically as readings arrive.
- **`next_day` prices are empty**: Nord Pool typically publishes tomorrow's spot prices around **13:00–14:00 CET/CEST** (14:00–15:00 EET/EEST in Finland). The integration checks every 15 minutes starting at `13:00 Europe/Stockholm` until complete.
- **Quarter-hourly sensors are missing or `Unknown`**: Enable them manually on the **Greenely Energy** device page (they are disabled by default). If they remain `Unknown`, Greenely did not return 15-minute `quarters_prices` for your facility.
- **`greenely_energy.get_prices` raises an error**:
  - `config_entry_not_found`: The specified `config_entry` ID does not match a loaded Greenely Energy config entry—verify the entry ID or reload the integration.
  - `no_loaded_entries`: No Greenely Energy config entry is currently loaded—ensure the integration is configured and loaded without setup errors.
  - `prices_disabled`: Enable **Spot prices** under **Configure**.
  - `config_entry_ambiguous`: Pass `config_entry` explicitly when multiple configured facilities have **Spot prices** enabled.
  - `prices_unavailable`: Wait for the initial prices refresh to complete (or check connectivity logs).
- **Wrong currency displayed**: Check **Settings → System → General → Currency** in Home Assistant and reload the integration.
- **Want to import more historical data**: Increase **Statistics backfill days** under **Configure** and save — the integration automatically backfills earlier available history in the background while keeping existing cumulative sums continuous. If you ever want a completely clean re-import from scratch, delete `greenely_energy:<facility_id>_electricity_consumption` and `greenely_energy:<facility_id>_electricity_cost` under **Developer Tools → Statistics** and reload the integration.
- **Electricity cost statistics missing while consumption works**: Some Greenely plans do not return hourly cost data; consumption sync continues normally and cost failures log a single warning until recovery.

### Diagnostics

To share state details when opening a GitHub issue, open **Settings → Devices & Services → Greenely Energy**, click the three-dot menu (`⋮`) next to your facility entry, and select **Download diagnostics**. Sensitive information (email, password, JWT/Authorization tokens, street/zip code, config entry title, unique ID, and facility ID) is automatically redacted.

### Debug logging

You can enable debug logging directly from **Settings → Devices & Services → Greenely Energy → Enable debug logging**, or add this to `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.greenely_energy: debug
```

## Removal

To remove **Greenely Energy** from Home Assistant:

1. Open **Settings → Devices & Services**, select **Greenely Energy**, click the three-dot menu (`⋮`) next to the configured facility entry, and choose **Delete** (repeat if you added multiple facilities).
2. To uninstall the custom component files:
   - **Home Assistant Marketplace**: open **Settings → Marketplace**, select **Greenely Energy**, and click **Uninstall**, then restart Home Assistant if prompted.
   - **Manual**: delete `<config dir>/custom_components/greenely_energy` and restart Home Assistant.

No account-side cleanup or token revocation is required in Greenely. Imported Long-Term Statistics (`greenely_energy:<facility_id>_electricity_consumption` and `greenely_energy:<facility_id>_electricity_cost`) remain in Home Assistant's recorder so your Energy Dashboard history is preserved; if you also want to erase them, remove them under **Developer Tools → Statistics**.

## Credits

**Greenely Energy** started as a fork of [sensor.greenely](https://github.com/linsvensson/sensor.greenely) by [linsvensson](https://github.com/linsvensson), and stores data in its own domain (`greenely_energy`) so you can run both integrations side by side if needed.

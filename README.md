# Greenely
![GitHub release (latest by date)](https://img.shields.io/github/v/release/lroguet/ha-greenely-integration?color=pink&style=for-the-badge)
![GitHub last commit](https://img.shields.io/github/last-commit/lroguet/ha-greenely-integration?color=pink&style=for-the-badge)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?color=pink&style=for-the-badge)](https://github.com/hacs/integration)

_Custom component to import hourly electricity usage, cost, optional solar production, and spot prices from [Greenely](https://www.greenely.se/) into [Home Assistant](https://www.home-assistant.io/)._

Because Greenely doesn't provide an open public API yet, this integration accesses your account using the mobile app API and polls hourly.

## Features
- **Native Energy Dashboard support (Long-Term Statistics):** Imports finalized hourly kWh consumption, hourly electricity cost, and optional hourly solar production directly into Home Assistant's recorder as external statistics—no helpers or Spook required.
- **Yesterday's Usage sensor (`sensor.greenely_yesterday_usage`):** Lightweight `kWh` sensor computed from the hourly data (zero extra API calls).
- **Spot Price sensor (`sensor.greenely_prices`):** Live hourly electricity price (`SEK/kWh`) with today, tomorrow, and yesterday hourly schedules in attributes plus current month cost.

## Installation
### HACS (recommended)
1. Open **HACS** → **Integrations** → menu (`⋮`) → **Custom repositories**.
2. Add `https://github.com/lroguet/ha-greenely-integration` as an **Integration**.
3. Search for **Greenely** and click **Install**.
4. Restart Home Assistant.

### Manual
1. Copy `custom_components/greenely` into your `<config dir>/custom_components/` directory.
2. Restart Home Assistant.

## Configuration
Go to **Settings → Devices & Services → Add Integration** and search for **Greenely**.

### Initial setup
| Key | Type | Description |
| :--- | :--- | :--- |
| **Email (Required)** | string | Your Greenely account email. |
| **Password (Required)** | string | Your Greenely account password. |
| **Facility ID (Optional)** | number | Optional facility ID if you have multiple properties. Use the `greenely.fetch_facilities` action to list your facility IDs. |

### Options
Open **Settings → Devices & Services → Greenely → Configure**:

| Key | Type | Default | Description |
| :--- | :--- | :---: | :--- |
| **Energy Dashboard statistics** | boolean | `true` | Imports hourly kWh consumption and cost into Home Assistant Long-Term Statistics and creates `sensor.greenely_yesterday_usage`. |
| **Statistics backfill days** | number | `365` | Days of hourly history to backfill on first setup (subsequent refreshes only fetch new hours). |
| **Electricity production statistics (solar)** | boolean | `false` | Also imports hourly produced electricity (`greenely:<facility_id>_electricity_production`). |
| **Price sensor** | boolean | `true` | Creates `sensor.greenely_prices` with live hourly spot price and daily schedules. |
| **HomeKit compatible** | boolean | `false` | Formats the price sensor in `°C` (`öre/kWh`) for HomeKit compatibility. |
| **Facility ID** | number | *(auto)* | Facility ID to monitor. |

## Energy Dashboard
When **Energy Dashboard statistics** is enabled (default), hourly consumption and cost are automatically imported as external statistics:

1. Open **Settings → Dashboards → Energy**.
2. Under **Electricity grid → Grid consumption**, click **Add consumption**.
3. Select **Greenely `<facility_id>` Electricity Consumption** (`greenely:<facility_id>_electricity_consumption`).
4. Under **Track total costs**, choose **Use an entity tracking the total costs** and select **Greenely `<facility_id>` Electricity Cost** (`greenely:<facility_id>_electricity_cost`). *(Do not select `sensor.greenely_prices` here—that entity reports the live rate in `SEK/kWh`, not cumulative total cost.)*
5. *(Optional)* If you enabled **Electricity production statistics (solar)**, add **Greenely `<facility_id>` Electricity Production** (`greenely:<facility_id>_electricity_production`) under **Return to grid**.

The integration fetches completed hours through today whenever Greenely publishes them (skipping the in-progress current hour and any unreported/null hours). If your grid operator only delivers meter readings to Greenely the following day, **Today** will stay blank until tomorrow's readings arrive, while **Yesterday**, **Week**, **Month**, and **Year** views populate automatically with hourly bars.

You can also visualize daily, weekly, or monthly bars on any regular dashboard using Home Assistant's built-in **Statistics Graph Card** with `greenely:<facility_id>_electricity_consumption` and `stat_types: [change]`.

## Actions / Services
### `greenely.fetch_facilities`
Fetches all facilities linked to your Greenely account and displays their IDs and addresses in a persistent notification.

```yaml
action: greenely.fetch_facilities
data:
  email: user@example.com
  password: password
  output_json: false
```

## Debug logging
Add this to `configuration.yaml` to enable debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.greenely: debug
```

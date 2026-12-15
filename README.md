![GitHub Release](https://img.shields.io/github/v/release/lroguet/ha-greenely-integration)
![GitHub Release Date](https://img.shields.io/github/release-date/lroguet/ha-greenely-integration)
![Codecov](https://img.shields.io/codecov/c/github/lroguet/ha-greenely-integration)


# Greenely Energy

Custom component to import hourly electricity usage, cost, and spot prices from the Nordic electricity provider [Greenely](https://www.greenely.com/) (available in Sweden and Finland) into [Home Assistant](https://www.home-assistant.io/). Hourly kWh consumption and electricity cost work out of the box with Home Assistant's native [Energy Dashboard](https://www.home-assistant.io/docs/energy/)—no templates, helpers, or extra add-ons required.

## Features
- **Native Energy Dashboard support (Long-Term Statistics)**  
Imports finalized hourly kWh consumption and hourly electricity cost directly into Home Assistant's recorder as external statistics—no helpers or Spook required.


- **Yesterday's Usage sensor (`sensor.greenely_energy_yesterday_usage`)**  
Lightweight `kWh` sensor computed from the hourly data (zero extra API calls).  

- **Spot Price sensors (`sensor.greenely_energy_prices` & opt-in `sensor.greenely_energy_quarter_hourly_prices`)**  
Live hourly electricity price (in your Home Assistant currency, defaulting to `SEK/kWh`) with today, tomorrow, and yesterday schedules in attributes plus current month cost, alongside opt-in 15-minute quarter-hourly sensors.  

- **Relative Price Level sensors (`sensor.greenely_energy_price_level` & opt-in `sensor.greenely_energy_quarter_hourly_price_level`)**  
Enum sensors classifying the current hour or quarter-hour (`very_cheap`, `cheap`, `normal`, `expensive`, `very_expensive`) relative to today's average so automations don't rely on hardcoded price thresholds.  

- **`greenely_energy.get_prices` action**  
Query cached hourly or 15-minute ISO-8601 spot prices on demand in automations, scripts, and templates.  

- **UI setup & reauthentication**  
Two-step credential and facility selection flow with automatic Home Assistant reauthentication prompts if your credentials expire.

## Installation

Tested on **Home Assistant 2026.11.3+**.

### Prerequisites
- An active **Greenely** account (the email and password used to sign in to the Greenely mobile app) with at least one registered electricity facility.
- Home Assistant **2026.11.3+** with the `recorder` integration enabled (enabled by default).

### Home Assistant Marketplace (recommended)
1. Open **Settings → Marketplace** in Home Assistant.
2. In the top-right corner, select **Add from link**.
3. Under **GitHub link**, enter `https://github.com/lroguet/ha-greenely-integration` (or `lroguet/ha-greenely-integration`) and click **Add**. *(If you haven't linked a GitHub account to Marketplace yet, Home Assistant will prompt you to sign in via GitHub.)*
4. Select **Greenely Energy** from your Marketplace list and click **Install**.
5. Restart Home Assistant if prompted.

### Manual
1. Copy `custom_components/greenely_energy` into your `<config dir>/custom_components/` directory.
2. Restart Home Assistant.

## Configuration
Go to **Settings → Devices & Services → Add Integration** and search for **Greenely Energy**:

1. Enter your Greenely **Email** and **Password**.

   <p>
   <img src="documentation/screenshots/greenely-sign-in.png" alt="Greenely sign-in dialog" width="480" /><br />
   <em>Sign in with your Greenely account credentials.</em>
   </p>

2. Select the **Facility** you want to configure from the list fetched from your Greenely account (the primary facility is pre-selected; repeat setup if you want to add additional facilities).

   <p>
   <img src="documentation/screenshots/greenely-choose-facility.png" alt="Greenely facility selection dialog" width="480" /><br />
   <em>Choose the facility to configure (your primary facility is pre-selected).</em>
   </p>

### Setup parameters

| Parameter | Required | Description |
| :--- | :---: | :--- |
| **Email** | Yes | The email address registered to your Greenely account (the same email used to sign in to the Greenely mobile app). |
| **Password** | Yes | The password for your Greenely account. |
| **Facility** | Yes | The electricity facility fetched from your Greenely account to import data for (your primary facility is pre-selected; repeat setup to add additional facilities). |

### Options
Open **Settings → Devices & Services → Greenely Energy → Configure**:

| Key | Type | Default | Description |
| :--- | :--- | :---: | :--- |
| **Energy Dashboard statistics** | boolean | `true` | Imports hourly kWh consumption and cost into Home Assistant Long-Term Statistics and creates `sensor.greenely_energy_yesterday_usage`. |
| **Statistics backfill days** | number (`1–3650`) | `365` | Days of hourly history to backfill on first setup (subsequent refreshes import new hours and reconcile the past 7 days). |
| **Price sensor** | boolean | `true` | Creates hourly price and price level sensors (enabled) plus opt-in quarter-hourly sensors (disabled by default) and enables the `greenely_energy.get_prices` action. |

<p>
<img src="documentation/screenshots/greenely-options.png" alt="Greenely options dialog" width="480" /><br />
<em>Integration options for Energy Dashboard statistics, backfill window, and the price sensor.</em>
</p>

### Reauthentication
If your Greenely credentials expire or your password changes, Home Assistant displays an automatic **Reauthenticate** prompt on the **Greenely Energy** card under **Settings → Devices & Services**. Sign in again with the Greenely account that owns the configured facility—your existing entities, entity IDs, and imported Energy Dashboard statistics are preserved.

## Energy Dashboard
When **Energy Dashboard statistics** is enabled (default), hourly consumption and cost are automatically imported as external statistics:

1. Open **Settings → Dashboards → Energy**.
2. Under **Electricity grid → Grid consumption**, click **Add consumption**.
3. Select **Greenely Energy `<facility_id>` Electricity Consumption** (`greenely_energy:<facility_id>_electricity_consumption`).
4. Under **Track total costs**, choose **Use an entity tracking the total costs** and select **Greenely Energy `<facility_id>` Electricity Cost** (`greenely_energy:<facility_id>_electricity_cost`). *(Do not select `sensor.greenely_energy_prices` here—that entity reports the live hourly rate, not cumulative total cost.)*

The integration fetches completed hours through today whenever Greenely publishes them (skipping the in-progress current hour and any unreported/null hours) and automatically reconciles the past 7 days to backfill delayed readings or revised values. If your grid operator only delivers meter readings to Greenely the following day, **Today** will stay blank until tomorrow's readings arrive, while **Yesterday**, **Week**, **Month**, and **Year** views populate automatically with hourly bars.

<p>
<img src="documentation/screenshots/greenely-energy-dashboard.png" alt="Home Assistant Energy Dashboard populated by Greenely Energy" width="420" /><br />
<em>Home Assistant Energy Dashboard showing hourly electricity consumption, grid distribution, and total cost in SEK.</em>
</p>

You can also visualize daily, weekly, or monthly bars on any regular dashboard using Home Assistant's built-in **Statistics Graph Card** with `greenely_energy:<facility_id>_electricity_consumption` and `stat_types: [change]`.

## Spot prices
`sensor.greenely_energy_prices` reports the **current hour's** electricity spot price as its state (so Home Assistant's default history graph only displays prices up to the current hour). The full hourly schedules are exposed in its attributes:

- `current_day`: all hourly prices for today (`date`, `time`, `price`, `level`)
- `next_day`: tomorrow's hourly prices once published by Greenely (typically after ~13:00–14:00), including per-hour `level`
- `previous_day`: yesterday's hourly prices, including per-hour `level`
- `current_month`: accumulated cost so far this month

Alongside it, `sensor.greenely_energy_price_level` classifies the current hour into `very_cheap`, `cheap`, `normal`, `expensive`, or `very_expensive` against today's 24-hour average, exposing `reference_average` and `price_ratio` as attributes for threshold-free automations. Each day's hourly `level` in `current_day`, `next_day`, and `previous_day` is computed against that day's own 24-hour average.

If your tariff or automations need 15-minute resolution, enable `sensor.greenely_energy_quarter_hourly_prices` and `sensor.greenely_energy_quarter_hourly_price_level` (disabled by default) on the device page under **Settings → Devices & Services → Greenely Energy**. Both hourly and 15-minute schedules can also be queried directly in automations and scripts with `greenely_energy.get_prices`.

See [documentation/dashboards.md](documentation/dashboards.md) for built-in dashboard cards and template sensors, and [documentation/automations.md](documentation/automations.md) for appliance-scheduling helpers, automation examples, and `greenely_energy.get_prices` parameters.

## Removal
To remove **Greenely Energy** from Home Assistant:

1. Open **Settings → Devices & Services**, select **Greenely Energy**, click the three-dot menu (`⋮`) next to the configured facility entry, and choose **Delete** (repeat if you added multiple facilities).
2. To uninstall the custom component files:
   - **Home Assistant Marketplace**: open **Settings → Marketplace**, select **Greenely Energy**, and click **Uninstall**, then restart Home Assistant if prompted.
   - **Manual**: delete `<config dir>/custom_components/greenely_energy` and restart Home Assistant.

No account-side cleanup or token revocation is required in Greenely. Imported Long-Term Statistics (`greenely_energy:<facility_id>_electricity_consumption` and `greenely_energy:<facility_id>_electricity_cost`) remain in Home Assistant's recorder so your Energy Dashboard history is preserved; if you also want to erase them, remove them under **Developer Tools → Statistics**.

## Debug logging
Add this to `configuration.yaml` to enable debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.greenely_energy: debug
```

## Credits

**Greenely Energy** (this integration) started as a fork of [sensor.greenely](https://github.com/linsvensson/sensor.greenely) by [linsvensson](https://github.com/linsvensson).

**Greenely Energy** stores data in its own domain within Home Assistant so you can install and run _both_ integrations at the same time if you want to. Because Greenely doesn't provide an open public API, this integration accesses your account data using the mobile app API (clock-aligned hourly polling for electricity usage/cost statistics with a single fallback retry when the latest completed hour is still finalizing, hourly polling for monthly cost, advancing hourly and quarter-hourly spot-price sensors locally at `:00`, `:15`, `:30`, and `:45` with 15-minute day-ahead checks after 13:00 until tomorrow's prices publish, and caching authentication tokens with automatic retry on expiry).

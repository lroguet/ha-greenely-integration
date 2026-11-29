# Greenely

_Custom component to import hourly electricity usage, cost, and spot prices from [Greenely](https://www.greenely.se/) into [Home Assistant](https://www.home-assistant.io/)._

Because Greenely doesn't provide an open public API yet, this integration accesses your account using the mobile app API and polls hourly.

## Features
- **Native Energy Dashboard support (Long-Term Statistics):** Imports finalized hourly kWh consumption and hourly electricity cost directly into Home Assistant's recorder as external statistics—no helpers or Spook required.
- **Yesterday's Usage sensor (`sensor.greenely_yesterday_usage`):** Lightweight `kWh` sensor computed from the hourly data (zero extra API calls).
- **Spot Price sensor (`sensor.greenely_prices`):** Live hourly electricity price (`SEK/kWh`) with today, tomorrow, and yesterday hourly schedules in attributes plus current month cost.

## Installation
### Home Assistant Marketplace (recommended)
1. Open **Settings → Marketplace** in Home Assistant.
2. In the top-right corner, select **Add from link**.
3. Under **GitHub link**, enter `https://github.com/lroguet/ha-greenely-integration` (or `lroguet/ha-greenely-integration`) and click **Add**. *(If you haven't linked a GitHub account to Marketplace yet, Home Assistant will prompt you to sign in via GitHub.)*
4. Select **Greenely** from your Marketplace list and click **Install**.
5. Restart Home Assistant if prompted.

### Manual
1. Copy `custom_components/greenely` into your `<config dir>/custom_components/` directory.
2. Restart Home Assistant.

## Configuration
Go to **Settings → Devices & Services → Add Integration** and search for **Greenely**:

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

### Options
Open **Settings → Devices & Services → Greenely → Configure**:

| Key | Type | Default | Description |
| :--- | :--- | :---: | :--- |
| **Energy Dashboard statistics** | boolean | `true` | Imports hourly kWh consumption and cost into Home Assistant Long-Term Statistics and creates `sensor.greenely_yesterday_usage`. |
| **Statistics backfill days** | number | `365` | Days of hourly history to backfill on first setup (subsequent refreshes only fetch new hours). |
| **Price sensor** | boolean | `true` | Creates `sensor.greenely_prices` with live hourly spot price and daily schedules. |

<p>
<img src="documentation/screenshots/greenely-options.png" alt="Greenely options dialog" width="480" /><br />
<em>Integration options for Energy Dashboard statistics, backfill window, and the price sensor.</em>
</p>

## Energy Dashboard
When **Energy Dashboard statistics** is enabled (default), hourly consumption and cost are automatically imported as external statistics:

1. Open **Settings → Dashboards → Energy**.
2. Under **Electricity grid → Grid consumption**, click **Add consumption**.
3. Select **Greenely `<facility_id>` Electricity Consumption** (`greenely:<facility_id>_electricity_consumption`).
4. Under **Track total costs**, choose **Use an entity tracking the total costs** and select **Greenely `<facility_id>` Electricity Cost** (`greenely:<facility_id>_electricity_cost`). *(Do not select `sensor.greenely_prices` here—that entity reports the live rate in `SEK/kWh`, not cumulative total cost.)*

The integration fetches completed hours through today whenever Greenely publishes them (skipping the in-progress current hour and any unreported/null hours). If your grid operator only delivers meter readings to Greenely the following day, **Today** will stay blank until tomorrow's readings arrive, while **Yesterday**, **Week**, **Month**, and **Year** views populate automatically with hourly bars.

<p>
<img src="documentation/screenshots/greenely-energy-dashboard.png" alt="Home Assistant Energy Dashboard populated by Greenely" width="420" /><br />
<em>Home Assistant Energy Dashboard showing hourly electricity consumption, grid distribution, and total cost in SEK.</em>
</p>

You can also visualize daily, weekly, or monthly bars on any regular dashboard using Home Assistant's built-in **Statistics Graph Card** with `greenely:<facility_id>_electricity_consumption` and `stat_types: [change]`.

## Debug logging
Add this to `configuration.yaml` to enable debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.greenely: debug
```

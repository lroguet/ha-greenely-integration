# Dashboard & Automation Examples

This guide provides ready-to-use Home Assistant dashboard cards, template sensors, and automation examples built on `sensor.greenely_energy_prices`, `sensor.greenely_energy_price_level`, and the `greenely_energy.get_prices` action (automatically populated once Greenely publishes day-ahead prices, typically around 13:00–14:00).

> [!TIP]
> To paste a full YAML card snippet in Home Assistant, add the card to your dashboard, click **Show code editor** at the bottom-left of the card dialog, and replace the contents. If your price entity has a different entity ID (check **Settings → Devices & Services → Greenely Energy**), replace `sensor.greenely_energy_prices` in the snippets below.

---

## 1. Built-in Markdown Card *(No Custom Cards Required)*

Works out of the box with Home Assistant's native **Markdown** card. Displays:
1. Current spot price and current month cost (`current_month`).
2. A **Daily Summary** table (Min, Avg, Max, and cheapest hour) for Yesterday, Today, and Tomorrow.
3. A compact **24-row side-by-side hourly table** (`00:00`–`23:00`) comparing Yesterday, Today (with the current hour highlighted in **bold**), and Tomorrow (`—` until published).

```yaml
type: markdown
title: Electricity Spot Prices
content: |
  {%- set entity = 'sensor.greenely_energy_prices' -%}
  {%- set unit = state_attr(entity, 'unit_of_measurement') or 'SEK/kWh' -%}
  {%- set currency = unit.split('/')[0] -%}
  {%- set prev = state_attr(entity, 'previous_day') or [] -%}
  {%- set curr = state_attr(entity, 'current_day') or [] -%}
  {%- set nxt = state_attr(entity, 'next_day') or [] -%}
  {%- set month_cost = state_attr(entity, 'current_month') -%}
  {%- set now_price = states(entity) -%}
  {%- set current_hour = now().strftime('%H:00') -%}
  **Now ({{ current_hour }}):** {{ ('%.2f' | format(now_price | float)) ~ ' ' ~ unit if now_price | is_number else 'Unavailable' }}{% if month_cost is not none %} · **This month:** {{ month_cost }} {{ currency }}{% endif %}

  ### Daily Summary ({{ unit }})
  | Day | Min | Avg | Max | Cheapest |
  | :--- | ---: | ---: | ---: | :---: |
  {%- for label, items in [('Yesterday', prev), ('Today', curr), ('Tomorrow', nxt)] %}
  {%- if items | length > 0 %}
  {%- set prices = items | map(attribute='price') | list %}
  {%- set low = prices | min %}
  {%- set high = prices | max %}
  {%- set avg = (prices | sum) / (prices | length) %}
  {%- set cheapest = (items | selectattr('price', 'equalto', low) | first).time %}
  | {{ label }} | {{ '%.2f' | format(low) }} | {{ '%.2f' | format(avg) }} | {{ '%.2f' | format(high) }} | {{ cheapest }} |
  {%- else %}
  | {{ label }} | — | — | — | *Not published* |
  {%- endif %}
  {%- endfor %}

  ### Hourly Prices ({{ unit }})
  | Hour | Yesterday | Today | Tomorrow |
  | :---: | ---: | ---: | ---: |
  {%- for h in range(24) %}
  {%- set hh = '%02d:00' | format(h) %}
  {%- set y = prev | selectattr('time', 'equalto', hh) | map(attribute='price') | list %}
  {%- set t = curr | selectattr('time', 'equalto', hh) | map(attribute='price') | list %}
  {%- set n = nxt | selectattr('time', 'equalto', hh) | map(attribute='price') | list %}
  {%- set y_str = ('%.2f' | format(y[0])) if y else '—' %}
  {%- set t_str = ('%.2f' | format(t[0])) if t else '—' %}
  {%- set n_str = ('%.2f' | format(n[0])) if n else '—' %}
  {%- if hh == current_hour %}
  | **{{ hh }}** | {{ y_str }} | **{{ t_str }}** | {{ n_str }} |
  {%- else %}
  | {{ hh }} | {{ y_str }} | {{ t_str }} | {{ n_str }} |
  {%- endif %}
  {%- endfor %}
```

---

## 2. Template Sensors for Automations & Gauges *(Optional)*

Add this snippet to `configuration.yaml` if you want native entities for **Today's Average Price**, **Tomorrow's Average Price**, and a **Cheap Electricity Hour** binary sensor (useful for EV charging, water heaters, dishwashers, or native Home Assistant Tile/Gauge cards):

```yaml
template:
  - sensor:
      - name: "Greenely Energy Today Average Price"
        unique_id: greenely_energy_today_average_price
        unit_of_measurement: "SEK/kWh" # or EUR/kWh
        state_class: measurement
        availability: >
          {{ (state_attr('sensor.greenely_energy_prices', 'current_day') or []) | length > 0 }}
        state: >
          {% set prices = state_attr('sensor.greenely_energy_prices', 'current_day') %}
          {{ ((prices | map(attribute='price') | sum) / (prices | length)) | round(4) }}

      - name: "Greenely Energy Tomorrow Average Price"
        unique_id: greenely_energy_tomorrow_average_price
        unit_of_measurement: "SEK/kWh" # or EUR/kWh
        state_class: measurement
        availability: >
          {{ (state_attr('sensor.greenely_energy_prices', 'next_day') or []) | length > 0 }}
        state: >
          {% set prices = state_attr('sensor.greenely_energy_prices', 'next_day') %}
          {{ ((prices | map(attribute='price') | sum) / (prices | length)) | round(4) }}

  - binary_sensor:
      - name: "Greenely Energy Cheap Hour"
        unique_id: greenely_energy_cheap_hour
        availability: >
          {{ states('sensor.greenely_energy_prices') | is_number
             and (state_attr('sensor.greenely_energy_prices', 'current_day') or []) | length > 0 }}
        state: >
          {% set current = states('sensor.greenely_energy_prices') | float %}
          {% set prices = state_attr('sensor.greenely_energy_prices', 'current_day') %}
          {% set avg = (prices | map(attribute='price') | sum) / (prices | length) %}
          {{ current < avg }}
```

---

## 3. Automation Example (`sensor.greenely_energy_price_level`)

Use `sensor.greenely_energy_price_level` to trigger automations during relatively cheap hours (`very_cheap` or `cheap`) without hardcoded price thresholds that go stale across seasons. If you enable `sensor.greenely_energy_quarter_hourly_price_level` under **Settings → Devices & Services → Greenely Energy**, you can swap it in below for 15-minute triggers:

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

---

## 4. Querying Spot Prices via Action (`greenely_energy.get_prices`)

Use the `greenely_energy.get_prices` response action in automations, scripts, or trigger-based template sensors to fetch DST-safe ISO-8601 hourly (`hourly`) or 15-minute (`quarter_hourly`) prices from the local cache. The returned `prices` list (`start`, `end`, `price`, `level`) works directly with tools such as `cheapest_energy_hours` and `plotly-graph-card`.

| Parameter | Required | Default | Options / Description |
| :--- | :---: | :---: | :--- |
| `config_entry` | No | Auto | Target Greenely Energy config entry (optional when only one entry has prices enabled). |
| `resolution` | No | `hourly` | `hourly` (60 min) or `quarter_hourly` (15 min). |
| `day` | No | `all` | `previous_day`, `current_day`, `next_day`, or `all`. |

Example response payload (`resolution: quarter_hourly`):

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

```yaml
alias: "Notify cheapest 15-minute slot today"
mode: single
triggers:
  - trigger: time
    at: "06:00:00"
actions:
  - action: greenely_energy.get_prices
    data:
      resolution: quarter_hourly
      day: current_day
    response_variable: price_schedule
  - action: notify.persistent_notification
    data:
      title: "Cheapest quarter-hour today ({{ price_schedule.unit }})"
      message: >
        {% if price_schedule.prices %}
          {% set cheapest = price_schedule.prices | sort(attribute='price') | first %}
          {{ as_datetime(cheapest.start).strftime('%H:%M') }}–{{ as_datetime(cheapest.end).strftime('%H:%M') }}:
          {{ '%.2f' | format(cheapest.price) }} {{ price_schedule.unit }}
        {% else %}
          No prices available yet.
        {% endif %}
```

# Dashboard Examples

This guide provides ready-to-use Home Assistant dashboard cards and summary template sensors built on `sensor.greenely_energy_prices` (automatically populated once Greenely publishes day-ahead prices, typically around 13:00–14:00 CET/CEST, or 14:00–15:00 EET/EEST in Finland).

For appliance-scheduling helpers, automation examples, and the `greenely_energy.get_prices` response action, see [automations.md](automations.md).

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

> [!NOTE]
> **Cross-timezone setups:** Attribute-based Jinja templates (`previous_day`, `current_day`, `next_day`) use wall-clock dates and times in the facility's timezone without UTC offsets. If your Home Assistant instance runs in a different timezone than your Greenely facility, use the `greenely_energy.get_prices` action in [automations.md](automations.md), which returns explicit ISO 8601 timestamps with offsets.

---

## 2. Template Sensors for Gauges & Cards *(Optional)*

Add this snippet to `configuration.yaml` if you want native entities for **Today's Average Price**, **Tomorrow's Average Price**, and a **Cheap Electricity Hour** binary sensor for native Home Assistant Tile/Gauge cards:

> [!TIP]
> If you only need a relative cheap/expensive indicator, the built-in `sensor.greenely_energy_price_level` entity (and optional `sensor.greenely_energy_quarter_hourly_price_level`) already provides `very_cheap`, `cheap`, `normal`, `expensive`, and `very_expensive` states out of the box without any manual template sensor.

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

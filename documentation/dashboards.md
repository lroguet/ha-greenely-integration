# Dashboard & Automation Examples

This guide provides ready-to-use Home Assistant dashboard cards and template sensors built on `sensor.greenely_energy_prices`, showing electricity spot prices for **yesterday**, **today**, and **tomorrow** (automatically populated once Greenely publishes day-ahead prices, typically around 13:00–14:00).

> [!TIP]
> To paste a full YAML card snippet in Home Assistant, add the card to your dashboard, click **Show code editor** at the bottom-left of the card dialog, and replace the contents. If your price entity has a different entity ID (check **Settings → Devices & Services → Greenely Energy**), replace `sensor.greenely_energy_prices` in the snippets below.

---

## 1. 72-Hour Spot Price Chart (`apexcharts-card`)

Displays **Yesterday**, **Today**, and **Tomorrow** as color-coded hourly bars on a single 72-hour timeline with a **`Now`** marker and min/max indicators. Tomorrow's section stays blank until Greenely publishes tomorrow's prices and fills in automatically on the next 10-minute poll.

**Prerequisite:** Install [`apexcharts-card`](https://github.com/RomRider/apexcharts-card) via **Settings → Marketplace** (or HACS).

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Electricity Spot Prices
  show_states: true
  colorize_states: true
graph_span: 72h
span:
  start: day
  offset: -1d
now:
  show: true
  label: Now
yaxis:
  - decimals: 2
    apex_config:
      title:
        text: SEK/kWh
apex_config:
  chart:
    height: 300
  tooltip:
    x:
      format: ddd HH:mm
  plotOptions:
    bar:
      borderRadius: 2
      columnWidth: "82%"
series:
  - entity: sensor.greenely_energy_prices
    name: Yesterday
    type: column
    color: "#94A3B8"
    show:
      in_header: false
      legend_value: false
    data_generator: |
      return (entity.attributes.previous_day || []).map((p) => [
        new Date(`${p.date}T${p.time}:00`).getTime(),
        p.price,
      ]);
  - entity: sensor.greenely_energy_prices
    name: Today
    type: column
    color: "#009A33"
    show:
      in_header: true
      extremas: true
      legend_value: false
    data_generator: |
      return (entity.attributes.current_day || []).map((p) => [
        new Date(`${p.date}T${p.time}:00`).getTime(),
        p.price,
      ]);
  - entity: sensor.greenely_energy_prices
    name: Tomorrow
    type: column
    color: "#34D399"
    show:
      in_header: false
      extremas: true
      legend_value: false
    data_generator: |
      return (entity.attributes.next_day || []).map((p) => [
        new Date(`${p.date}T${p.time}:00`).getTime(),
        p.price,
      ]);
```

*Tip: Click **Yesterday** in the chart legend to toggle it off on the fly, or switch to a 48-hour Today + Tomorrow view by setting `graph_span: 48h`, removing `offset: -1d`, and removing the `Yesterday` series.*

---

## 2. Built-in Markdown Card *(No Custom Cards Required)*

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

## 3. Template Sensors for Automations & Gauges *(Optional)*

Add this snippet to `configuration.yaml` if you want native entities for **Today's Average Price**, **Tomorrow's Average Price**, and a **Cheap Electricity Hour** binary sensor (useful for EV charging, water heaters, dishwashers, or native Home Assistant Tile/Gauge cards):

```yaml
template:
  - sensor:
      - name: "Greenely Energy Today Average Price"
        unique_id: greenely_energy_today_average_price
        unit_of_measurement: "SEK/kWh"
        state_class: measurement
        availability: >
          {{ (state_attr('sensor.greenely_energy_prices', 'current_day') or []) | length > 0 }}
        state: >
          {% set prices = state_attr('sensor.greenely_energy_prices', 'current_day') %}
          {{ ((prices | map(attribute='price') | sum) / (prices | length)) | round(4) }}

      - name: "Greenely Energy Tomorrow Average Price"
        unique_id: greenely_energy_tomorrow_average_price
        unit_of_measurement: "SEK/kWh"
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

## 4. Automation Example (`sensor.greenely_energy_price_level`)

Use `sensor.greenely_energy_price_level` to trigger automations during relatively cheap hours (`very_cheap` or `cheap`) without hardcoded SEK thresholds that go stale across seasons:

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

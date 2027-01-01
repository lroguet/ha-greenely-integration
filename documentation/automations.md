# Automation & Helper Examples

This guide provides ready-to-use Home Assistant template helpers, threshold-free automations using `sensor.greenely_energy_price_level`, and examples for querying spot prices with the `greenely_energy.get_prices` response action (automatically populated once Greenely publishes day-ahead prices, typically around 13:00–14:00 CET/CEST, or 14:00–15:00 EET/EEST in Finland).

For dashboard cards and daily summary template sensors, see [dashboards.md](dashboards.md).

> [!TIP]
> If your facility's sensor entity IDs include your street or facility name (check **Settings → Devices & Services → Greenely Energy**), replace `sensor.greenely_energy_*` in the snippets below with your exact entity IDs.

---

## 1. Optimal Appliance Start Helper *(Dishwasher Done by 06:00)*

Surface the cheapest upcoming start time for a **1h 15m** (`5 × 15-minute` slots) dishwasher cycle so it finishes before `06:00`. Because it creates a standard sensor entity, you can pin it directly to **Favorites** on Home Assistant's built-in **Overview** dashboard.

> [!NOTE]
> **Prerequisite:** Enable the opt-in `sensor.greenely_energy_quarter_hourly_prices` entity (disabled by default) under **Settings → Devices & Services → Greenely Energy**.

1. Go to **Settings → Devices & services → Helpers**.
2. Click **+ Create helper → Template → Template a sensor**.
3. Set **Name** to `Dishwasher Best Start`, leave **Unit of measurement**, **Device class**, and **State class** blank (optionally set the icon to `mdi:dishwasher` in the helper's settings afterward), and paste the following into **State template**:

```jinja2
{% set entity = 'sensor.greenely_energy_quarter_hourly_prices' %}
{% set unit = (state_attr(entity, 'unit_of_measurement') or 'SEK/kWh').split('/')[0] %}
{% set slots_needed = 5 %}
{% set now_dt = now() %}
{% set six_am = today_at('06:00') %}
{% set deadline = six_am if now_dt + timedelta(minutes=75) <= six_am else six_am + timedelta(days=1) %}
{% set curr_day = state_attr(entity, 'current_day') or [] %}
{% set next_day = state_attr(entity, 'next_day') or [] %}
{% if deadline.date() > now_dt.date() and next_day | length == 0 %}
  Waiting for prices
{% else %}
  {% set ns = namespace(upcoming=[], best=none) %}
  {% for s in curr_day + next_day %}
    {% set start = as_datetime(s.date ~ ' ' ~ s.time) | as_local %}
    {% set end = start + timedelta(minutes=15) %}
    {% if end > now_dt and end <= deadline %}
      {% set ns.upcoming = ns.upcoming + [{'start': start, 'price': s.price | float}] %}
    {% endif %}
  {% endfor %}
  {% if ns.upcoming | length >= slots_needed %}
    {% for i in range(0, (ns.upcoming | length) - slots_needed + 1) %}
      {% set w = ns.upcoming[i : i + slots_needed] %}
      {% set avg = (w | map(attribute='price') | sum) / slots_needed %}
      {% if ns.best is none or avg < ns.best.avg %}
        {% set ns.best = {'start': w[0].start, 'avg': avg} %}
      {% endif %}
    {% endfor %}
    {% set start_label = 'Now' if ns.best.start <= now_dt else ns.best.start.strftime('%H:%M') %}
    {{ start_label }} ({{ '%.2f' | format(ns.best.avg) }} {{ unit }})
  {% else %}
    Unavailable
  {% endif %}
{% endif %}
```

4. Click **Submit**, then open your **Overview** dashboard, click the **Edit** (pencil) icon, and add `sensor.dishwasher_best_start` to **Favorites**.

**How it behaves & how to customize:**
- Once tomorrow's prices publish (~13:00–14:00 CET/CEST, or 14:00–15:00 EET/EEST in Finland) through `04:45`, it displays the cheapest start time and window average (e.g., `02:15 (0.42 SEK)` or `Now (0.55 SEK)`). Between `04:46` and when tomorrow's prices arrive, it displays `Waiting for prices`.
- To match a different cycle length or deadline, adjust `slots_needed` / `timedelta(minutes=75)` (15 minutes per slot) and `today_at('06:00')`.
- To show only the start time without the average price, replace `{{ start_label }} ({{ '%.2f' | format(ns.best.avg) }} {{ unit }})` with `{{ start_label }}`.
- **Cross-timezone setups:** Attribute-based Jinja templates (`current_day`, `next_day`) contain local facility dates and times without UTC offsets. If your Home Assistant instance runs in a different timezone than your Greenely facility, use the `greenely_energy.get_prices` action (Section 3 below) instead, which returns explicit ISO 8601 timestamps with offsets.

---

## 2. Automation Example (`sensor.greenely_energy_price_level`)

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

## 3. Querying Spot Prices via Action (`greenely_energy.get_prices`)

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

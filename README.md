# PV Forecast Correction

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![CI](https://github.com/cykedev/ha-pv-forecast-correction/actions/workflows/ci.yml/badge.svg)](https://github.com/cykedev/ha-pv-forecast-correction/actions/workflows/ci.yml)
[![Validate](https://github.com/cykedev/ha-pv-forecast-correction/actions/workflows/validate.yml/badge.svg)](https://github.com/cykedev/ha-pv-forecast-correction/actions/workflows/validate.yml)
[![License](https://img.shields.io/github/license/cykedev/ha-pv-forecast-correction)](LICENSE)

A Home Assistant integration that **corrects an existing PV forecast with what your panels
actually produce** and publishes the result in the same attribute format as the
[Solcast PV Forecast](https://github.com/BJReplay/ha-solcast-solar) integration. Battery and
EV optimisers, dashboards and your own automations can use it as a drop-in source.

It is not a forecast model. The base forecast supplies the weather, the shape of the day and
the uncertainty; this integration adjusts the **level** from measured facts and, during the
day, follows what is being measured for the hours ahead. Every
published number is *base forecast × factors*, and the factors are shown next to it. The
base forecast keeps being scored next to the corrected one, so you can always see whether the
correction helps. An optional weather layer uses the German weather service's station
forecast as a second opinion on dull and bright days.

## Contents

- [How it works](#how-it-works)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Using the corrected forecast](#using-the-corrected-forecast)
- [Archive and replay](#archive-and-replay)
- [Services](#services)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## How it works

### Level factor (on by default)

Many sites see a forecast that is consistently too high or too low, for reasons the forecast
provider cannot know: shading, soiling, inverter limits, panel ageing, a site parameter that
is slightly off. The level factor removes that bias:

```
f = (Σ w·measured + K · F̄) / (Σ w·forecast + K · F̄)   over the last N complete days
w = 1, or 0.5 ^ (age / H) with a half-life H          age 0 for yesterday
corrected = f × base                                  for today and tomorrow
```

- **Forecast of record.** "Forecast" is the value the base forecast held for an interval when
  that interval began, i.e. exactly what was published at the time — not a later revision.
- **Complete days only.** A day counts when at most 10 % of its daylight intervals lack
  measurements. Curtailed intervals (export limit, derating) are left out of both sums.
- **Days with almost no production are left out.** A day that produced less than 20 % of its
  forecast — snow on the panels, an outage, a meter that stopped — says nothing about the
  forecast's bias; learned as usual, a few snow days would pull the factor down for two weeks
  and the forecast would run far too low once the snow is gone. Such a day is skipped and the
  next older day takes its place (listed with its share in `left_out_days`). A day is only
  skipped when it is also below half the share the better days reach (upper quartile of the
  last 60 days), so a base that runs far too high every day keeps all its days and the
  factor still shows that. In the evaluation of this rule the darkest fog days produced
  36–45 % of a Solcast forecast and snow days 0.5–15 %, but a very dark day can fall below
  the limit too. Over two years of a weather-model base the rule made no difference on
  ordinary days (0.0–0.1 %) and lowered the error in the ten days after a near-zero day by
  about 1 %. Its main use is a long snow spell. It does not help while the snow is still
  lying: the forecast for the next day is higher than without the rule (too high either
  way); only the intraday layer, once the first hours produce nothing, pulls the coming
  hours down (the rest of the day too, when the nightly choice allows the fog layer).
  The window reaches back at most 2 × N days, not counting skipped ones, so with 60 days of
  history the level from before the snow is kept for about 45 snow days; once such days make
  up more than three quarters of the last 60, they are learned again. **The price:** the
  share alone cannot tell snow from any other lasting drop below the limit — a base that
  suddenly runs several times too high, a site in terrain shade all winter — so the factor
  also takes about 45 days to follow those. In that case set the limit to 0: the rule is off
  and the recent days count at once.
- **Recent days can weigh more** (off by default). With a half-life H, a day H days older
  counts half as much, so after a change of weather regime — a foggy spell that ends, or
  begins — the factor follows within days instead of carrying the old regime for two weeks.
  The price: it moves more from day to day, and a few days with snow on the panels pull it
  down harder. On two years of reference data (a weather-model base, 721 days) H = 7 was
  0–1 % worse than equal weights in every season, and the largest day-to-day change of the
  factor grew from 0.10 to 0.18. Over an autumn change from fog to normal weather (real
  Solcast forecasts, eight days replayed with the integration) it was about as good:
  day-ahead error −1 %, 07:00 day total +2 %. Consider it where the bias changes with the
  weather regime; equal weights (H = 0) stay the default.
- **Start-up weight.** K days at ratio 1.0 (F̄ is the weighted mean daily forecast,
  Σ w·forecast divided by the number of days used) are added, so a fresh install starts
  neutral and gets close to the full factor within the first week. Defaults: N = 14, K = 1,
  limits 0.3–1.5. On the reference data K = 1 lowered the error by 6–7 % against K = 2 (with
  equal weights); it still keeps a single odd first day from taking over.
- **Once per night.** The factor is computed after midnight and stays constant during the
  day, so consumers see a stable number.
- **Works with the base's own corrections.** The factor learns from the forecast as it was
  published, including any dampening the base integration applies. If the base already
  removes the bias, the factor settles near 1.0 and does nothing — that is the expected
  outcome, not a failure.
- **By time of day** (on by default). The same sums per clock hour give a factor for every
  hour of the day, drawn toward the day factor by two days' worth of an average daylight
  hour, over the same days with equal weights. Hours that regularly run below or above the
  rest of the day — fog that lingers in the morning in winter, shade at low sun that the
  base does not model — get their own value; hours with little energy stay close to the day factor. The curve only shapes the
  day: it is scaled so that its mean, weighted with each hour's forecast energy, is the
  published factor f. On the reference data it lowered the rest-of-day error by 5 % over a
  summer (107 days) and made no measurable difference over nine autumn days.

### Intraday layer (shadow by default)

Two parts follow what is measured during the day.

**Short-term part.** The ratio of measured to expected energy over the last hour of final
measurements (expected: the level-corrected forecast of record) is carried into the coming
intervals and fades with the lead time τ, from the end of the measurements to the middle of
an interval:

```
k_hour = Σ measured / Σ (f × forecast)     over the last hour
m(τ)   = exp(e^(−τ/1 h) · ln k_hour + (1 − e^(−τ/1 h)) · ln k_fog)
```

Without fog (k_fog = 1) the next half hour gets most of the last hour's deviation and three
hours ahead almost none. The ratio needs at least 3 % of the day's expected energy in the
last hour, so the weak hour after sunrise does not count; it is limited to 0.2–2. When
nothing at all was measured although production was expected (snow on the panels, an
outage, a stuck meter) the fog factor alone applies. P10, P50 and P90 are scaled alike.

**Fog layer.** On days when a whole morning runs far below the forecast — typically fog or
low stratus that the weather models miss — the rest of the day is scaled down by what was
measured:

```
k_morning = Σ measured / Σ (f × forecast)    since the first daylight interval
k_recent  = the same over the last hours
k_fog     = clamp(k_morning, k_min, 1.0)     once the gate has opened
```

The gate opens when both ratios are below a threshold and, optionally, the base forecast was
confident for the day (P10 ÷ P50 at least a minimum). It only lowers the forecast, and once
open it holds for the rest of the day; the short-term part fades into it.

**Nightly choice.** A dull morning followed by a sunny afternoon is the classic failure of
carrying a morning forward: in fog season the morning tells the afternoon, in summer it
rarely does. Each night both variants — the short-term part alone and with the fog layer —
are scored on the last 14 days (the rest of the day and the next three hours at every full
hour, with the forecast as it stood then), and the fog layer is used the next day only when
it did at least 5 % better. It needs 7 such days; days imported from the history count with
their forecast of record, scaled with today's level factor. The option *Use the fog layer* can force *always* or *never*.

On the reference data — two years of measurements with a weather model's day-ahead forecast
standing in for the base, a summer and ten autumn days of real Solcast forecasts — the
short-term part lowered the error of the next hour by 11–40 % in every season and never
raised the rest-of-day error. The fog layer alone lowered the rest-of-day error by up to
43 % in autumn fog but raised it by 11–23 % in summer; the nightly choice kept that out.

The layer runs in **shadow mode** by default: it is computed and shown (sensor *Fog factor*
and its attributes, and as the *shadow* columns of the error sensor) but not applied. Switch
it on in the options once that shows it helps at your site.

### Weather layer (off by default)

The intraday layer can only react to what has been measured. The weather layer looks ahead
instead: it takes the [DWD MOSMIX](https://www.dwd.de/EN/ourservices/met_application_mosmix/met_application_mosmix.html)
station forecast of the Deutscher Wetterdienst — a statistically corrected point forecast
for about 5,400 stations worldwide (densest in Germany), issued every six hours — as a second
opinion, hour by hour:

```
q = (MOSMIX irradiance ÷ base forecast) ÷ their usual ratio for that hour
w = clamp(q ^ trust, 0.3, 1.5)
```

When both see an hour as usual, w is 1. When MOSMIX expects fog or low cloud where the base
expects sun, w drops for exactly those hours — the evening before for tomorrow and in the
early morning for today, when battery and EV planners decide. Hours MOSMIX sees brighter than
usual are raised: the level factor learns the average over dull and bright days, so both
directions belong together. The usual ratio is learned from the forecasts of record of the
last 14 days, from the hours that get a factor (not the weak hours around sunrise and
sunset). For hours none of those days covers — before the first full day, for instance
after an install in the afternoon — today's and tomorrow's forecasts stand in, so the layer
works from the first day but says little until it has seen different kinds of days.

In **shadow** mode the layer is fetched, computed and shown (sensor *Weather factor*: factor
per hour, today's rest and tomorrow with the weather factor, sunshine and fog probability)
and scored every night as the `weather_*` columns of the error sensor, without changing the
forecast. Every run is archived — with further MOSMIX elements such as the fog probability
over 6 and 12 hours, visibility and cloud layers — so `tools/replay.py` can evaluate it and
other rules later. Switch it on once that shows it helps. While the intraday layer is on, the
weather variant is scored with an intraday layer of its own that compares against the forecast
with the weather factor, as it would run if the weather layer were on.

The data is DWD open data (free, no account). The integration downloads the station's latest
run once an hour (about 40 kB, only when it changed) and the station catalogue once per
start; it sends nothing but the station ID. The nearest station is chosen from Home
Assistant's home location, or set one in the options.

### What is published

- **Today:** intervals that have passed carry the measured production (P10 = P50 = P90),
  the current interval blends what was measured with the corrected forecast, and future
  intervals carry the corrected forecast (with the intraday layer, when it is on). An energy counter that steps every few minutes has
  not yet reported the minutes since its last step; until it does, they use the forecast.
  The state is therefore the best estimate of the day total: measured so far plus corrected
  rest.
- **Remaining today:** the corrected rest of the day, with P10/P90.
- **Tomorrow:** the base forecast × level factor (× weather factor, when that layer is on).
- Wherever P50 is 0, P10 and P90 are 0 too (some consumers fall back to P90).

### Built-in comparison

At fixed times the forecasts are frozen: the day total at 07:00, the rest of the day at
09:00–14:00 and tomorrow's total at 21:00. After the day they are compared with what was
measured. The two error sensors publish the result for the base and the corrected forecast
every night — the running answer to "is it better than what I had?".

## Installation

### HACS (custom repository)

1. In HACS, open the menu (⋮) → **Custom repositories**.
2. Add `https://github.com/cykedev/ha-pv-forecast-correction` with type **Integration**.
3. Install **PV Forecast Correction** and restart Home Assistant.
4. **Settings → Devices & services → Add integration → PV Forecast Correction.**

### Manual

Copy `custom_components/pv_forecast_correction` into the `custom_components` folder of your
Home Assistant configuration and restart.

Requires Home Assistant 2025.6 or newer.

## Configuration

Setup asks for the inputs; everything else is in the options (**Configure** on the
integration). Several entries are possible, e.g. one per base forecast.

### Inputs

| Input | Required | Description |
|---|---|---|
| Forecast today | yes | Sensor with a forecast list in the Solcast format: attribute `detailedForecast` (30 min) or `detailedHourly` (60 min), entries with `period_start` and `pv_estimate` (kW), optionally `pv_estimate10` / `pv_estimate90`. With Solcast: *Forecast today*. |
| Forecast tomorrow | recommended | The same for tomorrow (Solcast: *Forecast tomorrow*). |
| Production (energy) | one of the two | Energy meter of the PV production in kWh, Wh or MWh; may reset daily. Preferred. |
| Production (power) | one of the two | One or more power sensors (W, kW); they are added up and integrated. |
| Curtailment | no | `binary_sensor` that is on while the output is limited. |

### Options

| Section | Option | Default | Meaning |
|---|---|---|---|
| Level factor | Apply | on | Off: computed and shown, not applied. |
| | Factor by time of day | on | One factor per clock hour instead of one per day. |
| | Days learned from | 14 | Complete past days in the ratio. |
| | Half-life of a day | 0 (off) | A day this many days older counts half as much; 0: all days the same. |
| | Leave out days below | 0.2 | Days below this share of their forecast (snow, outage) do not count; 0: all count. |
| | Start-up weight | 1 day | Days at ratio 1.0 added to the ratio. |
| | Lowest / highest factor | 0.3 / 1.5 | Limits of the factor. |
| Intraday layer | Mode | shadow | `off`, `shadow` (compute, show and score) or `on` (apply). |
| | Short-term part | on | Carry the last hour's ratio into the next hours. |
| | Use the fog layer | automatic | `automatic` (decided each night from the last 14 days), `always` or `never`. |
| | Threshold | 0.7 | The fog layer opens when the morning and the recent window produced less than this share of the forecast. |
| | Minimum forecast confidence | 0.5 | Base P10 ÷ P50 for the day must be at least this; 0 drops the condition. |
| | Recent window | 2 h | Length of the recent window. |
| | Lowest factor | 0.2 | Limit of the fog factor. |
| Weather layer | Mode | off | `off`, `shadow` (fetch, compute, show and score) or `on` (apply). |
| | MOSMIX station | nearest | DWD station ID; empty: the station nearest to the home location. |
| | Trust | 0.5 | Exponent on the disagreement: 1 believes MOSMIX fully, 0.5 halfway. |
| Archive | Keep an archive | on | See [Archive and replay](#archive-and-replay). |
| | Keep for | 400 days | Older data is deleted every night. |

## Entities

Entity IDs below are for an entry named *PV Forecast Correction* in an English Home
Assistant whose device has no area. Home Assistant derives the IDs from the translated names
and the device's area, so in another language or with an area they differ (for example
`sensor.kitchen_pv_forecast_correction_heute`); rename them in the entity settings if you
like — the integration does not depend on them. Renaming one of its *input* entities is fine
too: the integration follows the new ID.

| Entity | State | Main attributes |
|---|---|---|
| `sensor.pv_forecast_correction_today` | corrected day total (kWh) | `estimate`, `estimate10`, `estimate90`, `detailedForecast`, `detailedHourly`, `actual_so_far`, `base_estimate*`, `level_factor`, `fog_factor`, `intraday_factor` (intraday layer on the rest of today, when on) |
| `sensor.pv_forecast_correction_remaining_today` | corrected rest of today (kWh) | `estimate`, `estimate10`, `estimate90`, `detailedForecast` (rest only), `base_estimate*` |
| `sensor.pv_forecast_correction_tomorrow` | corrected total tomorrow (kWh) | as *today*, without `actual_so_far`, `fog_factor` and `intraday_factor` |
| `sensor.pv_forecast_correction_level_factor` | f (day factor) | `status`, `days_used`, `half_life_days`, `left_out_days`, `curve` (factor per hour), `sum_actual`, `sum_forecast` (both weighted by age), `raw_ratio`, `shrink_weight`, `daily_ratios`, `imported_days`, `computed_at` |
| `sensor.pv_forecast_correction_fog_factor` | fog factor applied (1 when inactive or not used) | `mode`, `reason`, `gate`, `k_shadow`, `k_morning`, `k_recent`, `base_confidence`, `active_since`, `fog_used` (fog layer allowed today: nightly choice or setting), `short_term`, `k_hour`, `next_hour_factor`, `rest_factor` (intraday layer on the next hour and the rest of today, applied or in shadow), `tuning_days`, `tuning_error_short_term`, `tuning_error_with_fog` |
| `sensor.pv_forecast_correction_weather_factor` | weather factor for the coming hours of sun (rest of today; after sunset, tomorrow) | `mode`, `status`, `station`, `station_distance_km`, `issued_at`, `tomorrow_factor`, `rest_today_kwh`, `tomorrow_kwh`, `factors_today`, `factors_tomorrow`, `sunshine_*`, `fog_probability_*`, `days_learned`, `forecast_hours` (per hour of today and tomorrow: `period_start`, `pv_corrected` and `pv_estimate` in kW without and with the weather factor, `factor`, `sunshine_min`, `fog`, `low_cloud`; not recorded) |
| `sensor.pv_forecast_correction_error_base` | yesterday's rest-of-day MAE of the base (kWh) | `rest_of_day` per time, `day_error`, `day_ahead_error`, `day_p10_held`, `day_p90_held`, `day_ahead_p10_held`, `status` |
| `sensor.pv_forecast_correction_error_corrected` | the same for the corrected forecast | as above, plus `shadow_*` / `weather_*` while the intraday / weather layer is in shadow mode |
| `sensor.pv_forecast_correction_error_with_weather` | the same for the corrected forecast with the weather factor | as *error base*; long-term statistics make the three comparable over weeks |
| `sensor.pv_forecast_correction_base_age` | last refresh of the base forecast | `status`, `failures_today` |

Errors are signed *forecast − actual*: positive means the forecast was too high. `status` and
`reason` are explained in the attribute panel in your language.

The forecast lists are excluded from the recorder; states and factors have long-term
statistics, so base and corrected forecast can be compared with a statistics graph card.

## Using the corrected forecast

Any consumer that reads the Solcast attribute format can read these sensors instead: point
its *forecast today*, *forecast tomorrow* and *remaining today* inputs to the matching
sensors. `period_start` is a timezone-aware datetime in the state machine and an ISO string
over the API, exactly as with Solcast.

In templates:

```yaml
template:
  - sensor:
      - name: "PV next 3 hours"
        unit_of_measurement: kWh
        state: >
          {% set until = now() + timedelta(hours=3) %}
          {% set periods = state_attr('sensor.pv_forecast_correction_remaining_today',
                                      'detailedForecast') or [] %}
          {{ (periods | selectattr('period_start', '<', until)
                      | sum(attribute='pv_estimate') * 0.5) | round(2) }}
```

If a consumer applies its own fixed safety factor to the PV forecast, consider whether that
still makes sense: a level-corrected forecast already contains the site's bias.

## Archive and replay

With the archive on, the integration keeps every snapshot of the base forecast (including
P10/P90), the measured energy per 5 minutes, curtailment, and the applied factors every 15
minutes in `<config>/pv_forecast_correction/<entry_id>.db` (SQLite, about 10–20 MB per year,
plus about 20 MB with the weather layer).
The file is part of Home Assistant backups and stays when the entry is deleted; remove the
folder by hand if you no longer need it.
Base forecast lists are not kept by Home Assistant's recorder and forecast providers do not
keep old runs, so without this archive no variant could be evaluated later against what was
known at the time.

A consistent copy of the file can be downloaded without file access to the host, with a
long-lived access token of an administrator:

```bash
curl --fail --compressed -H "Authorization: Bearer <token>" -o archive.db \
  "https://<home-assistant>/api/pv_forecast_correction/<entry_id>/archive"
```

`<entry_id>` is the id of the config entry: pick the entry for one of the services below in
*Developer tools → Actions* and switch to YAML mode to see it as `config_entry_id`. The copy
is written to temporary storage and held in memory while it is sent, which takes about
twice its size for a moment. An archive above 150 MB is therefore refused; take that one
from a Home Assistant backup. The file contains your production in 5-minute steps, the
settings, the time zone and, with the weather layer, the weather station: look at it before
you pass it on.

`tools/replay.py` runs the same correction code over an archive and prints, per variant
(base, level factor, level factor + fog layer alone with several gates, level factor +
intraday layer: short-term part alone, with the fog layer by nightly choice, and always),
the error at every
checkpoint, by day class, for the day total and for the day ahead, plus a pass/fail table
for each layer:

```bash
python3 tools/replay.py /path/to/<entry_id>.db --days
```

It uses the time zone and settings stored in the archive (options such as `--level-days`
override them) and needs only the Python standard library — no Home Assistant
installation.

## Services

| Service | Description |
|---|---|
| `pv_forecast_correction.export` | Writes the archive of an entry as CSV files into `<config>/pv_forecast_correction/export/` and returns their paths. |
| `pv_forecast_correction.learn_from_history` | Learns the level factor from the recorder's history of the last days (see below) and returns what it used per day. |
| `pv_forecast_correction.reset` | Forgets the learned days (the level factor starts neutral again); optionally clears the archive. |

### Starting with history

A fresh install starts with a neutral level factor. To start with what Home Assistant has
already recorded, call `pv_forecast_correction.learn_from_history` (default: the last 14
days). Per day it takes the measured energy from the long-term statistics of the production
inputs and, as the forecast:

- with `forecast_power`: the hourly statistics of a sensor that shows the base forecast's
  power for the current moment (Solcast: *Power Now*, Forecast.Solar: *Estimated power
  production - now*). That sensor always shows the value the base holds for the running
  interval, so its hourly mean is the forecast of record per hour. This is exact and also
  teaches the time-of-day curve. Recommended.
- without it: the base forecast's day total as it stood before production began. It
  overstates the forecast of record on days whose later hours were revised down before
  they began (fog days), so the factor comes out somewhat low, and the curve is not
  learned.

Days with gaps are skipped; complete days the integration measured itself are kept, days
imported earlier are replaced. Without `forecast_power`, the day total comes from the
forecast sensor's long-term statistics if it has them, else from its state history, which the
recorder keeps for 10 days by default — older days then show `no_forecast`. Imported days are listed in the `imported_days` attribute of the level
factor and age out like any other day.

```yaml
action: pv_forecast_correction.learn_from_history
data:
  config_entry_id: <your entry>
  days: 14
  forecast_power: sensor.solcast_pv_forecast_power_now
```

## Troubleshooting

- **The level factor stays at 1.0.** It needs complete days: see the `status` and
  `days_used` attributes. Days with gaps in the production data (restarts, an unavailable
  sensor) are not used.
- **A repair issue says the forecast or the production cannot be read.** It appears after an
  hour without readable input (for the production: an hour in which production was
  expected) and disappears once the input works again. The correction keeps the last base
  forecast it had, including tomorrow's, and does not learn from intervals without readings.
- **Diagnostics.** *Download diagnostics* on the integration shows the configuration, the
  learned days, the intraday layer state, the last day's errors and the archive status.

## Development

```
custom_components/pv_forecast_correction/
  core/          plain Python, no Home Assistant import: format, time grid, measurement,
                 level factor, intraday layer (fog layer, short-term part), scoring,
                 archive, replay, engine
  *.py           Home Assistant glue: config flow, coordinator, sensors, diagnostics,
                 archive download
tools/replay.py  replay over an archive file
tests/           core and tool tests (no Home Assistant), integration tests
```

```bash
python -m venv .venv && .venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest
```

The integration and the replay tool use the same `core/` package, so what is replayed and
tested is what runs.

## License

[Apache License 2.0](LICENSE)

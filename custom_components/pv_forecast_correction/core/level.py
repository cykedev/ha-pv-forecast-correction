"""Layer A: level factor.

    f = (sum w * actual + K * mean) / (sum w * forecast + K * mean)

over the daylight intervals of the last N complete days. "forecast" is the forecast of
record: the value the base forecast held for an interval when the interval began.
Curtailed intervals and intervals without measurements are left out of both sums. A day
that produced less than a set share of its forecast (snow on the panels, an outage, a
meter that stopped) says nothing about the forecast's bias and is left out as a whole;
the next older day takes its place in the window. It must also lie below half the share
that the better days reach (upper quartile of the last 60 days), so a base that runs far
too high every day (a share below the limit on ordinary days) keeps all its days and the
factor still shows the bias. The upper quartile rather than the median, because snow can
lie for more than half of the days; it holds until snow covers three quarters of them.

Each day is weighted by its age, w = 0.5 ** (age / H) with age 0 for yesterday, so a day
H days older counts half as much and the factor follows a change of weather regime (a
foggy spell ending) sooner than with equal weights, at the price of moving more from day
to day. H = 0 (the default) gives every day the same weight. "mean" is the weighted
forecast sum divided by the number of days used, so the K pseudo-days at ratio 1 keep the
same share of the sums as with equal weights; they shrink the factor toward 1.0, so a
fresh install starts neutral.

The factor can also vary over the day (time-of-day curve): the same sums per local clock
hour give a factor per hour, shrunk toward the day factor with W pseudo-days of an
average daylight hour,

    g_h = (actual_h + W * mean_hour * f) / (forecast_h + W * mean_hour)

so hours with little energy (dawn, dusk) stay close to the day factor, while hours that
run systematically below or above the rest of the day (morning fog in winter, shade at
low sun that the base does not know) get their own value. The curve only shapes the day:
it is scaled so that its mean, weighted with the forecast energy of each hour, is f
again (f_h = g_h * f / mean). Without that, the hourly ratios would pull the level toward
the unshrunk ratio and the factor applied would no longer be the one published.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import quantiles
from typing import Any

from .actuals import IntervalActual
from .timeline import INTERVAL_HOURS

MAX_MISSING_SHARE = 0.1
"""A day is complete when at most this share of its daylight intervals lacks data."""

RELATIVE_LIMIT = 0.5
"""A day is only left out for producing too little when its share is also below this part
of the share the better days reach (upper quartile of the reference days)."""

REFERENCE_DAYS = 60
"""Complete days up to this age show what share the better days reach."""


@dataclass(frozen=True, slots=True)
class LevelSettings:
    """Parameters of layer A."""

    days: int = 14
    shrink_days: float = 1.0
    half_life_days: float = 0.0
    """A day this many days older weighs half as much; 0 weighs every day the same."""
    min_day_share: float = 0.2
    """Days below this share of their forecast are left out (snow, outage); 0 keeps all."""
    min_factor: float = 0.3
    max_factor: float = 1.5
    by_time: bool = True
    """Learn a factor per local clock hour (time-of-day curve)."""
    time_shrink_days: float = 2.0

    @property
    def max_age_days(self) -> int:
        """Days older than this are not used, even if fewer than ``days`` remain. Days left
        out for producing too little do not count toward the age."""
        return 2 * self.days


@dataclass(frozen=True, slots=True)
class DayStats:
    """Forecast of record and measured energy of one local day."""

    day: date
    actual_kwh: float
    forecast_kwh: float
    intervals: int
    curtailed: int
    missing: int
    imported: bool = False
    """Day sums imported from elsewhere (e.g. a replay of older data), not measured here."""
    hours: tuple[tuple[int, float, float], ...] = ()
    """``(local hour, actual kWh, forecast kWh)`` of the used intervals, per clock hour."""
    weather: tuple[tuple[int, float, float], ...] = ()
    """``(local hour, weather irradiance, base kWh)`` of record, for the weather layer."""

    @property
    def daylight(self) -> int:
        """Number of intervals with forecast or production."""
        return self.intervals + self.curtailed + self.missing

    @property
    def complete(self) -> bool:
        """Usable for the level factor."""
        if self.imported:
            return self.forecast_kwh > 0 and self.actual_kwh >= 0
        return (
            self.intervals > 0
            and self.forecast_kwh > 0
            and self.missing <= MAX_MISSING_SHARE * self.daylight
        )

    @property
    def ratio(self) -> float | None:
        """Measured over forecast energy of this day."""
        return self.actual_kwh / self.forecast_kwh if self.forecast_kwh > 0 else None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "day": self.day.isoformat(),
            "actual_kwh": round(self.actual_kwh, 4),
            "forecast_kwh": round(self.forecast_kwh, 4),
            "intervals": self.intervals,
            "curtailed": self.curtailed,
            "missing": self.missing,
        }
        if self.imported:
            data["imported"] = True
        if self.hours:
            data["hours"] = [[h, round(a, 4), round(f, 4)] for h, a, f in self.hours]
        if self.weather:
            data["weather"] = [[h, round(g, 5), round(b, 4)] for h, g, b in self.weather]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DayStats:
        return cls(
            day=date.fromisoformat(data["day"]),
            actual_kwh=float(data["actual_kwh"]),
            forecast_kwh=float(data["forecast_kwh"]),
            intervals=int(data["intervals"]),
            curtailed=int(data["curtailed"]),
            missing=int(data["missing"]),
            imported=bool(data.get("imported", False)),
            hours=tuple((int(h), float(a), float(f)) for h, a, f in data.get("hours", [])),
            weather=tuple((int(h), float(g), float(b)) for h, g, b in data.get("weather", [])),
        )

    @classmethod
    def imported_sums(cls, day: date, actual_kwh: float, forecast_kwh: float) -> DayStats:
        """A day known only by its sums: measured and forecast-of-record energy."""
        return cls(day, actual_kwh, forecast_kwh, 0, 0, 0, imported=True)


def day_stats(
    day: date,
    intervals: Iterable[
        tuple[float | None, IntervalActual] | tuple[float | None, IntervalActual, int]
    ],
) -> DayStats:
    """Summarise a day from ``(forecast of record in kW, measured[, local hour])`` per
    interval.

    Intervals without a forecast are ignored unless production was measured in them
    (night, or a sensor that is silent at night). A missing forecast of record next to
    measured production, or a forecast interval without enough readings, counts as
    missing data. With the local hour, the used sums are also kept per clock hour.
    """
    actual = forecast = 0.0
    used = curtailed = missing = 0
    per_hour: dict[int, list[float]] = {}
    for record_kw, measured, *rest in intervals:
        has_forecast = record_kw is not None and record_kw > 0
        if not has_forecast and (measured.energy_kwh <= 0 or not measured.measured):
            continue
        if record_kw is None or not measured.measured:
            missing += 1
        elif measured.curtailed:
            curtailed += 1
        else:
            used += 1
            actual += measured.energy_kwh
            forecast += record_kw * INTERVAL_HOURS
            if rest:
                sums = per_hour.setdefault(int(rest[0]), [0.0, 0.0])
                sums[0] += measured.energy_kwh
                sums[1] += record_kw * INTERVAL_HOURS
    hours = tuple((h, a, f) for h, (a, f) in sorted(per_hour.items()))
    return DayStats(day, actual, forecast, used, curtailed, missing, hours=hours)


@dataclass(frozen=True, slots=True)
class LevelFactor:
    """Result of layer A, with everything needed to explain it."""

    factor: float = 1.0
    days_used: int = 0
    sum_actual: float = 0.0
    """Measured energy of the used days, weighted by age."""
    sum_forecast: float = 0.0
    """Forecast energy of record of the used days, weighted by age."""
    shrink_weight: float = 0.0
    computed_at: datetime | None = None
    clamped: bool = False
    days: tuple[date, ...] = field(default=())
    curve: tuple[tuple[int, float], ...] = field(default=())
    """Factor per local clock hour, when learned; other hours use ``factor``."""
    left_out: tuple[date, ...] = field(default=())
    """Days left out for producing too little, newer than the oldest day used (the days
    whose place an older day took)."""

    def at(self, hour: int | None) -> float:
        """Factor for an interval in the given local clock hour."""
        if hour is None or not self.curve:
            return self.factor
        return dict(self.curve).get(hour, self.factor)

    @property
    def raw_ratio(self) -> float | None:
        """Unshrunk (weighted) ratio of the used days."""
        return self.sum_actual / self.sum_forecast if self.sum_forecast > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor": self.factor,
            "days_used": self.days_used,
            "sum_actual": self.sum_actual,
            "sum_forecast": self.sum_forecast,
            "shrink_weight": self.shrink_weight,
            "computed_at": None if self.computed_at is None else self.computed_at.isoformat(),
            "clamped": self.clamped,
            "days": [d.isoformat() for d in self.days],
            "curve": [[h, f] for h, f in self.curve],
            "left_out": [d.isoformat() for d in self.left_out],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LevelFactor:
        computed = data.get("computed_at")
        return cls(
            factor=float(data["factor"]),
            days_used=int(data["days_used"]),
            sum_actual=float(data["sum_actual"]),
            sum_forecast=float(data["sum_forecast"]),
            shrink_weight=float(data["shrink_weight"]),
            computed_at=None if computed is None else datetime.fromisoformat(computed),
            clamped=bool(data.get("clamped", False)),
            days=tuple(date.fromisoformat(d) for d in data.get("days", [])),
            curve=tuple((int(h), float(f)) for h, f in data.get("curve", [])),
            left_out=tuple(date.fromisoformat(d) for d in data.get("left_out", [])),
        )


def compute_level_factor(
    history: Iterable[DayStats],
    today: date,
    settings: LevelSettings,
    computed_at: datetime | None = None,
) -> LevelFactor:
    """Level factor for ``today`` from the complete days before it."""
    complete = sorted(
        (stats for stats in history if stats.day < today and stats.complete),
        key=lambda stats: stats.day,
        reverse=True,
    )
    limit = _share_limit(
        [s for s in complete if (today - s.day).days <= REFERENCE_DAYS], settings.min_day_share
    )
    used, left_out = _window(complete, today, settings, limit)
    if left_out and not used:
        # Every day in reach is low and the better ones are too old (a long gap in the
        # data): no earlier level is left to keep, so learn from the low days.
        used, left_out = _window(complete, today, settings, 0.0)
    if not used:
        return LevelFactor(computed_at=computed_at, left_out=left_out)
    weights = [_age_weight(today, stats.day, settings.half_life_days) for stats in used]
    sum_actual = sum(w * s.actual_kwh for w, s in zip(weights, used, strict=True))
    sum_forecast = sum(w * s.forecast_kwh for w, s in zip(weights, used, strict=True))
    weight = settings.shrink_days * sum_forecast / len(used)
    raw = (sum_actual + weight) / (sum_forecast + weight)
    factor = min(max(raw, settings.min_factor), settings.max_factor)
    curve = _time_curve(used, factor, settings) if settings.by_time else ()
    return LevelFactor(
        factor=factor,
        days_used=len(used),
        sum_actual=sum_actual,
        sum_forecast=sum_forecast,
        shrink_weight=weight,
        computed_at=computed_at,
        clamped=factor != raw,
        days=tuple(s.day for s in used),
        curve=curve,
        left_out=left_out,
    )


def _window(
    complete: list[DayStats], today: date, settings: LevelSettings, limit: float
) -> tuple[list[DayStats], tuple[date, ...]]:
    """The days to learn from and the newer days left out (share below ``limit``), both
    oldest first, from the complete days, newest first."""
    used: list[DayStats] = []
    low: list[date] = []
    for stats in complete:
        age = (today - stats.day).days - len(low)
        if len(used) >= settings.days or age > settings.max_age_days:
            break
        if _below(stats, limit):
            low.append(stats.day)
        else:
            used.append(stats)
    used.reverse()
    return used, tuple(day for day in reversed(low) if not used or day > used[0].day)


def _share_limit(reference: list[DayStats], min_share: float) -> float:
    """Share of the forecast below which a day is left out: ``min_share``, but never more
    than half the upper quartile of the reference days (0 when the rule is off)."""
    ratios = [s.ratio for s in reference if s.ratio is not None]
    if min_share <= 0 or not ratios:
        return 0.0
    better = quantiles(ratios, n=4, method="inclusive")[2] if len(ratios) > 1 else ratios[0]
    return min(min_share, RELATIVE_LIMIT * better)


def _below(stats: DayStats, limit: float) -> bool:
    ratio = stats.ratio
    return ratio is not None and ratio < limit


def _age_weight(today: date, day: date, half_life_days: float) -> float:
    """Weight of a day by its age: 1 for yesterday, halved every ``half_life_days``."""
    if half_life_days <= 0:
        return 1.0
    return 0.5 ** (max((today - day).days - 1, 0) / half_life_days)


def _time_curve(
    used: list[DayStats], factor: float, settings: LevelSettings
) -> tuple[tuple[int, float], ...]:
    """Factor per local clock hour: shrunk toward the day factor, then scaled so that its
    forecast-weighted mean is the day factor. The curve only shapes the day, so its days
    keep equal weights; the age weights act on the level through the day factor."""
    sums: dict[int, list[float]] = {}
    for stats in used:
        for hour, actual, forecast in stats.hours:
            if forecast <= 0:
                continue
            entry = sums.setdefault(hour, [0.0, 0.0, 0.0])
            entry[0] += actual
            entry[1] += forecast
            entry[2] += 1
    if not sums:
        return ()
    mean_hour = sum(forecast / days for _, forecast, days in sums.values()) / len(sums)
    weight = settings.time_shrink_days * mean_hour
    shaped = {
        hour: (actual + weight * factor) / (forecast + weight)
        for hour, (actual, forecast, _) in sums.items()
    }
    total = sum(forecast for _, forecast, _ in sums.values())
    mean = sum(shaped[hour] * sums[hour][1] for hour in shaped) / total
    scale = factor / mean if mean > 0 else 1.0
    return tuple(
        (hour, min(max(shaped[hour] * scale, settings.min_factor), settings.max_factor))
        for hour in sorted(shaped)
    )

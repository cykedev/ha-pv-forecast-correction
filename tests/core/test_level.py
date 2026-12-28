"""Layer A: day statistics and the shrunk level factor."""

from datetime import date, timedelta

import pytest

from pvfc_core.actuals import IntervalActual
from pvfc_core.level import DayStats, LevelSettings, compute_level_factor, day_stats

TODAY = date(2026, 11, 20)


def stats(day: date, actual: float, forecast: float, *, missing: int = 0) -> DayStats:
    return DayStats(day, actual, forecast, intervals=20, curtailed=0, missing=missing)


def test_day_stats_skips_night_and_excludes_curtailed_and_missing():
    measured = IntervalActual(1.0, 1.0, False)
    pairs = [
        (0.0, IntervalActual(0.0, 1.0, False)),  # night
        (2.0, measured),
        (2.0, IntervalActual(1.0, 1.0, True)),  # curtailed
        (2.0, IntervalActual(0.2, 0.5, False)),  # not enough readings
        (None, measured),  # no forecast of record
        (0.0, IntervalActual(0.1, 1.0, False)),  # production without forecast
        (0.0, IntervalActual(0.01, 0.0, False, 1.0)),  # night energy from a silent meter
        (None, IntervalActual(0.0, 0.0, False, 0.0)),  # nothing known at all
    ]
    result = day_stats(TODAY, pairs)
    assert result.intervals == 2
    assert result.curtailed == 1
    assert result.missing == 2
    assert result.actual_kwh == pytest.approx(1.1)
    assert result.forecast_kwh == pytest.approx(1.0)


def test_completeness_allows_ten_percent_missing():
    assert DayStats(TODAY, 1, 1, intervals=18, curtailed=0, missing=2).complete
    assert not DayStats(TODAY, 1, 1, intervals=17, curtailed=0, missing=3).complete
    assert not DayStats(TODAY, 0, 0, intervals=0, curtailed=0, missing=0).complete


def test_neutral_without_history():
    level = compute_level_factor([], TODAY, LevelSettings())
    assert level.factor == 1.0
    assert level.days_used == 0


def test_shrinkage_formula():
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(1, 5)]
    level = compute_level_factor(history, TODAY, LevelSettings())
    # (28 + 1 * 10) / (40 + 1 * 10)
    assert level.factor == pytest.approx(38 / 50)
    assert level.shrink_weight == pytest.approx(10.0)
    assert level.raw_ratio == pytest.approx(0.7)


def test_recent_days_weigh_more():
    # Yesterday weight 1, two days ago 0.5, three days ago 0.25 (half-life 1 day).
    history = [
        stats(TODAY - timedelta(days=1), 9.0, 10.0),
        stats(TODAY - timedelta(days=2), 5.0, 10.0),
        stats(TODAY - timedelta(days=3), 5.0, 10.0),
    ]
    level = compute_level_factor(history, TODAY, LevelSettings(half_life_days=1, shrink_days=0))
    assert level.sum_actual == pytest.approx(9.0 + 2.5 + 1.25)
    assert level.sum_forecast == pytest.approx(17.5)
    assert level.factor == pytest.approx(12.75 / 17.5)
    equal = compute_level_factor(history, TODAY, LevelSettings(half_life_days=0, shrink_days=0))
    assert equal.factor == pytest.approx(19 / 30)


def test_weights_follow_the_calendar_and_keep_the_start_up_share():
    # A gap does not make an older day count as recent.
    history = [
        stats(TODAY - timedelta(days=1), 8.0, 10.0),
        stats(TODAY - timedelta(days=6), 4.0, 10.0),
    ]
    level = compute_level_factor(history, TODAY, LevelSettings(half_life_days=5, shrink_days=1))
    w = 0.5 ** (5 / 5)
    weighted_forecast = 10.0 + w * 10.0
    # The K pseudo-days keep their share of the sums: K * weighted forecast / days used.
    assert level.shrink_weight == pytest.approx(weighted_forecast / 2)
    expected = (8.0 + w * 4.0 + weighted_forecast / 2) / (weighted_forecast * 1.5)
    assert level.factor == pytest.approx(expected)


def test_constant_ratio_is_kept_by_any_half_life():
    history = [stats(TODAY - timedelta(days=d), 6.0, 10.0) for d in range(1, 15)]
    for half_life in (0, 2, 5, 30):
        level = compute_level_factor(
            history, TODAY, LevelSettings(half_life_days=half_life, shrink_days=0)
        )
        assert level.factor == pytest.approx(0.6)


def test_days_with_almost_no_production_are_left_out():
    # Three snow days between ordinary ones; the next older day fills the window.
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(4, 20)]
    history += [stats(TODAY - timedelta(days=d), 0.1, 10.0) for d in range(1, 4)]
    level = compute_level_factor(history, TODAY, LevelSettings(days=14, shrink_days=0))
    assert level.factor == pytest.approx(0.7)
    assert level.days_used == 14
    assert min(level.days) == TODAY - timedelta(days=17)
    assert level.left_out == tuple(TODAY - timedelta(days=d) for d in (3, 2, 1))
    kept = compute_level_factor(
        history, TODAY, LevelSettings(days=14, shrink_days=0, min_day_share=0)
    )
    assert kept.factor < 0.6
    assert kept.left_out == ()


def test_share_limit_is_strict_and_applies_to_imported_days():
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(4, 8)]
    history += [
        DayStats.imported_sums(TODAY - timedelta(days=1), 0.5, 10.0),  # 5 %: left out
        stats(TODAY - timedelta(days=2), 2.0, 10.0),  # exactly 20 %: kept
        stats(TODAY - timedelta(days=3), 0.0, 0.0),  # no forecast: not complete anyway
    ]
    level = compute_level_factor(history, TODAY, LevelSettings(shrink_days=0))
    assert TODAY - timedelta(days=2) in level.days
    assert level.left_out == (TODAY - timedelta(days=1),)


def test_left_out_lists_only_days_whose_place_an_older_day_took():
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(1, 15)]
    history.append(stats(TODAY - timedelta(days=16), 0.1, 10.0))  # older than all used days
    level = compute_level_factor(history, TODAY, LevelSettings(days=14))
    assert level.days_used == 14
    assert level.left_out == ()


def test_a_base_far_too_high_every_day_keeps_its_days():
    """Every day at 10 % of a forecast that is ten times too high: nothing is left out, the
    factor shows the bias (clamped at its limit) instead of falling back to neutral."""
    history = [stats(TODAY - timedelta(days=d), 1.0, 10.0) for d in range(1, 15)]
    history.append(stats(TODAY - timedelta(days=15), 0.01, 10.0))  # far below the others
    level = compute_level_factor(history, TODAY, LevelSettings(shrink_days=0))
    assert level.days_used == 14
    assert level.left_out == ()
    assert level.factor == 0.3
    assert level.clamped
    # A day far below even these (snow) is still left out.
    history.append(stats(TODAY - timedelta(days=1), 0.01, 10.0))
    snowed = compute_level_factor(
        [h for h in history if h.day != TODAY - timedelta(days=1) or h.actual_kwh < 0.5],
        TODAY,
        LevelSettings(shrink_days=0),
    )
    assert snowed.left_out == (TODAY - timedelta(days=1),)


@pytest.mark.parametrize("snow", [3, 14, 15, 27, 35, 45])
def test_a_long_snow_spell_keeps_the_level_from_before_it(snow):
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(snow + 1, 61)]
    history += [stats(TODAY - timedelta(days=d), 0.1, 10.0) for d in range(1, snow + 1)]
    level = compute_level_factor(history, TODAY, LevelSettings(days=14, shrink_days=0))
    assert level.factor == pytest.approx(0.7)
    assert level.days_used == 14
    assert len(level.left_out) == snow


def test_snow_on_more_than_three_quarters_of_the_days_is_learned():
    """From here on a snow spell cannot be told from a base that runs far too high."""
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(47, 80)]
    history += [stats(TODAY - timedelta(days=d), 0.1, 10.0) for d in range(1, 47)]
    # Days older than 60 days (61 to 79) do not raise the reference.
    level = compute_level_factor(history, TODAY, LevelSettings(days=14, shrink_days=0))
    assert level.left_out == ()
    assert level.factor == 0.3


def test_low_days_are_learned_when_the_better_ones_are_out_of_reach():
    """Good days, weeks without data, then only low days: not neutral, but the low level."""
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(48, 60)]
    history += [stats(TODAY - timedelta(days=d), 4.0, 32.0) for d in range(1, 15)]
    settings = LevelSettings(days=14, shrink_days=0, min_factor=0.1)
    level = compute_level_factor(history, TODAY, settings)
    assert level.factor == pytest.approx(0.125)
    assert level.days_used == 14
    assert level.left_out == ()


def test_a_single_low_day_is_learned():
    level = compute_level_factor(
        [stats(TODAY - timedelta(days=1), 1.0, 10.0)], TODAY, LevelSettings()
    )
    assert level.days_used == 1
    assert level.left_out == ()


def test_a_base_that_suddenly_runs_too_high_is_learned_after_about_45_days():
    def level(days_since):
        history = [stats(TODAY - timedelta(days=d), 7.0, 50.0) for d in range(1, days_since + 1)]
        history += [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(days_since + 1, 61)]
        return compute_level_factor(history, TODAY, LevelSettings(shrink_days=0)).factor

    assert level(44) == pytest.approx(0.7)
    assert level(46) == 0.3


def test_left_out_days_do_not_count_toward_the_age_limit():
    history = [stats(TODAY - timedelta(days=d), 0.1, 10.0) for d in range(1, 13)]
    history += [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(13, 26)]
    history += [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in (52, 53)]
    level = compute_level_factor(history, TODAY, LevelSettings(days=20))
    # 12 days left out: 52 days ago counts as 40 (= 2 x 20), 53 days ago is too old.
    assert level.days_used == 14
    assert min(level.days) == TODAY - timedelta(days=52)
    assert len(level.left_out) == 12


def test_missing_days_still_count_toward_the_age_limit():
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(20, 40)]
    level = compute_level_factor(history, TODAY, LevelSettings(days=14))
    assert min(level.days) == TODAY - timedelta(days=28)


def test_curve_ignores_the_hours_of_left_out_days():
    history = [hourly(TODAY - timedelta(days=d), 0.4, 0.8) for d in range(2, 16)]
    history.append(hourly(TODAY - timedelta(days=1), 0.01, 0.01, dawn=0.01))
    with_snow = compute_level_factor(history, TODAY, LevelSettings(by_time=True))
    without = compute_level_factor(history[:-1], TODAY, LevelSettings(by_time=True))
    assert with_snow.left_out == (TODAY - timedelta(days=1),)
    assert with_snow.curve == without.curve


def test_uses_last_n_complete_days_only():
    history = [stats(TODAY - timedelta(days=d), 5.0, 10.0) for d in range(1, 20)]
    history.append(stats(TODAY - timedelta(days=1), 0.0, 10.0, missing=10))  # incomplete
    history.append(stats(TODAY, 0.0, 10.0))  # today is never used
    level = compute_level_factor(history, TODAY, LevelSettings(days=14))
    assert level.days_used == 14
    assert min(level.days) == TODAY - timedelta(days=14)


def test_ignores_days_older_than_twice_the_window():
    history = [stats(TODAY - timedelta(days=40), 5.0, 10.0)]
    assert compute_level_factor(history, TODAY, LevelSettings()).days_used == 0


def test_factor_is_clamped():
    history = [stats(TODAY - timedelta(days=d), 2.5, 10.0) for d in range(1, 15)]
    level = compute_level_factor(history, TODAY, LevelSettings(shrink_days=0, min_factor=0.3))
    assert level.factor == 0.3
    assert level.clamped


def test_round_trip():
    history = [stats(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(1, 3)]
    history.append(stats(TODAY - timedelta(days=3), 0.1, 10.0))
    level = compute_level_factor(history, TODAY, LevelSettings())
    assert type(level).from_dict(level.to_dict()) == level
    assert DayStats.from_dict(history[0].to_dict()) == history[0]


def hourly(day: date, morning: float, midday: float, *, dawn: float = 0.3) -> DayStats:
    """A day whose morning hours (8-10) run at ``morning`` and midday (11-15) at ``midday``
    of the forecast; one weak hour at dawn (7) runs at ``dawn``."""
    hours = [(7, 0.1 * dawn, 0.1)]
    hours += [(h, 2.0 * morning, 2.0) for h in (8, 9, 10)]
    hours += [(h, 3.0 * midday, 3.0) for h in (11, 12, 13, 14, 15)]
    actual = sum(a for _, a, _ in hours)
    forecast = sum(f for _, _, f in hours)
    return DayStats(day, actual, forecast, 18, 0, 0, hours=tuple(hours))


def test_time_curve_follows_the_hours_and_shrinks_weak_ones():
    history = [hourly(TODAY - timedelta(days=d), 0.4, 0.8) for d in range(1, 15)]
    level = compute_level_factor(history, TODAY, LevelSettings(by_time=True))
    curve = dict(level.curve)
    assert curve[9] < level.factor < curve[12]
    # Two pseudo-days pull each hour a little toward the day factor.
    assert curve[12] / curve[9] == pytest.approx(0.8 / 0.4, rel=0.15)
    # The curve only shapes the day: weighted with each hour's forecast it is the factor.
    weights = {h: sum(f for d in history for hh, _, f in d.hours if hh == h) for h in curve}
    mean = sum(curve[h] * w for h, w in weights.items()) / sum(weights.values())
    assert mean == pytest.approx(level.factor, rel=1e-6)
    # The dawn hour carries almost no energy: it stays near the day factor, not at 0.3.
    assert abs(curve[7] - level.factor) < abs(0.3 - level.factor) / 2
    assert level.at(9) == curve[9]
    assert level.at(3) == level.factor  # hours without data use the day factor


@pytest.mark.parametrize("half_life", [0.0, 5.0])
def test_days_without_hours_do_not_take_over_the_level(half_life):
    """Imported days known only by their sums set the level with the rest; the one day
    with hours only shapes it. With age weights, yesterday counts more, but the curve
    still averages to the published factor."""
    history = [DayStats.imported_sums(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(2, 15)]
    history.append(hourly(TODAY - timedelta(days=1), 0.3, 0.3, dawn=0.3))
    settings = LevelSettings(by_time=True, half_life_days=half_life)
    level = compute_level_factor(history, TODAY, settings)
    weights = {h: f for h, _, f in history[-1].hours}
    curve = dict(level.curve)
    mean = sum(curve[h] * w for h, w in weights.items()) / sum(weights.values())
    assert mean == pytest.approx(level.factor, rel=1e-6)
    equal = compute_level_factor(history, TODAY, LevelSettings(by_time=True))
    assert equal.factor > 0.65
    if half_life:
        assert level.factor < equal.factor


def test_time_curve_off_or_without_hourly_data():
    history = [hourly(TODAY - timedelta(days=d), 0.4, 0.8) for d in range(1, 5)]
    assert compute_level_factor(history, TODAY, LevelSettings(by_time=False)).curve == ()
    imported = [DayStats.imported_sums(TODAY - timedelta(days=d), 7.0, 10.0) for d in range(1, 5)]
    level = compute_level_factor(imported, TODAY, LevelSettings(by_time=True))
    assert level.curve == ()
    assert level.at(9) == level.factor


def test_day_stats_keep_hourly_sums_and_round_trip():
    measured = IntervalActual(1.0, 1.0, False)
    result = day_stats(TODAY, [(2.0, measured, 9), (2.0, measured, 9), (4.0, measured, 12)])
    assert result.hours == ((9, 2.0, 2.0), (12, 1.0, 2.0))
    assert DayStats.from_dict(result.to_dict()) == result
    history = [hourly(TODAY - timedelta(days=d), 0.4, 0.8) for d in range(1, 4)]
    level = compute_level_factor(history, TODAY, LevelSettings(by_time=True))
    assert type(level).from_dict(level.to_dict()) == level

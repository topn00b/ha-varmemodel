"""Time-for-time opsummering af tilstande."""

from __future__ import annotations

from custom_components.varmemodel.aggregate import heat_by_hour, on_minutes, step_mean

T0 = 1_700_002_800  # hel time


def test_on_minutes_across_hours_and_starts() -> None:
    ch = [(T0 + 1800, True), (T0 + 3600 + 900, False), (T0 + 3600 + 1800, True)]
    res = on_minutes(ch, T0, T0 + 3 * 3600)
    assert res[T0] == (30.0, 1)
    assert res[T0 + 3600] == (45.0, 1)  # 15 min før slukket + 30 min efter ny start
    assert res[T0 + 7200] == (60.0, 0)


def test_on_minutes_state_before_start() -> None:
    res = on_minutes([(T0 - 100, True)], T0, T0 + 3600)
    assert res[T0] == (60.0, 0)


def test_step_mean_time_weighted() -> None:
    res = step_mean([(T0 - 10, 30.0), (T0 + 1800, 40.0)], T0, T0 + 3600)
    assert res[T0] == 35.0


def test_step_mean_ignores_none_and_short_coverage() -> None:
    res = step_mean([(T0, None), (T0 + 3000, 30.0)], T0, T0 + 3600)
    assert T0 not in res  # under en halv time med værdi


def test_heat_by_hour_counts_only_producing_minutes_without_hot_water() -> None:
    """0.62.0: rørfølernes varme minut for minut – 15 L/min × 5 K = 5,23 kW, kun mens kompressoren kører, ikke under varmt
    vand, 0 under 5 L/min (pumpen står) og minutter uden data tælles ikke (dækningen vises)."""
    h = 3600
    flow = [(0, 15.0), (h + 1800, 4.0)]  # pumpen står fra 1:30
    hot, cold = [(0, 35.0)], [(0, 30.0)]
    r = heat_by_hour(flow, hot, cold, [(0, 2 * h)], [(600, 1200)], 0, 3 * h)
    assert r[0]["prod"] == 50 and r[0]["min"] == 50 and abs(r[0]["q"] - 15 / 60 * 4.186 * 5 * 50 / 60) < 1e-3  # 10 min varmt vand
    assert r[h]["prod"] == 60 and abs(r[h]["q"] - 15 / 60 * 4.186 * 5 * 30 / 60) < 1e-3  # 30 min med flow, 30 uden
    assert r[2 * h] == {"q": 0.0, "min": 0, "prod": 0}  # kompressoren står
    gap = heat_by_hour(flow, [(1800, 35.0)], cold, [(0, h)], [], 0, h)  # rør ud mangler den første halve time
    assert gap[0]["prod"] == 60 and gap[0]["min"] == 30

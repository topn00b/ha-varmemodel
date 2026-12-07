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


def test_heat_by_slot_counts_the_after_run_too() -> None:
    """Varmen pr. 5 minutter af flow og to rørfølere (0.75.0) – uden at se på kompressoren, så efterløbet efter et stop står
    der også. Flow under grænsen tæller 0; mangler en måling i et minut, er portionen ukendt."""
    from custom_components.varmemodel.aggregate import heat_by_slot

    t0 = 1_700_000_100 // 300 * 300
    flow = [(t0 - 60, 12.0), (t0 + 900, 3.0), (t0 + 1200, 12.0)]
    hot = [(t0 - 60, 30.0), (t0 + 300, 32.0), (t0 + 1200, None), (t0 + 1260, 32.0)]
    cold = [(t0 - 60, 25.0)]
    out = heat_by_slot(flow, hot, cold, t0, t0 + 1800)
    assert sorted(out) == [t0 + i * 300 for i in range(6)]
    assert out[t0] == round(12 / 60 * 4.186 * 5 * 300 / 3600, 5)  # 12 L/min og 5 °C i 5 minutter
    assert out[t0 + 300] == round(12 / 60 * 4.186 * 7 * 300 / 3600, 5)
    assert out[t0 + 900] == 0.0  # pumpen står (3 L/min)
    assert out[t0 + 1200] is None and out[t0 + 1500] is not None  # et minut uden måling: portionen er ukendt
    assert heat_by_slot(flow, hot, [], t0, t0 + 600) == {t0: None, t0 + 300: None}


def test_meter_heat_by_slot_counts_the_litres_between_telegrams() -> None:
    """En energimålers varme pr. portion af dens egne tællere (0.76.0): litrene mellem to telegrammer × ΔT × 4,186, fordelt
    over tiden imellem. En portion er kun kendt, når hele den er dækket; et langt ophold mellem telegrammer er ukendt tid."""
    from custom_components.varmemodel.aggregate import meter_heat_by_slot

    t0 = 1_700_000_100 // 300 * 300
    vol = [(t0 + 60 * i, 1000.0 + 16.0 * i) for i in range(11)]  # 16 L i minuttet i 10 minutter
    dt = [(t0 + 60 * i, 4.0) for i in range(11)]
    out = meter_heat_by_slot(vol, dt, t0, t0 + 900)
    per5 = round(80 * 4.186 * 4.0 / 3600, 5)
    assert out == {t0: per5, t0 + 300: per5, t0 + 600: None}
    # ΔT stiger undervejs: hvert interval regnes med snittet af de to telegrammer
    up = meter_heat_by_slot(vol, [(t0 + 60 * i, 4.0 + 0.1 * i) for i in range(11)], t0, t0 + 600)
    assert abs(up[t0] - 80 * 4.186 * 4.25 / 3600) < 1e-4 and up[t0 + 300] > up[t0]
    # et ophold på over 15 minutter mellem to telegrammer er ukendt – portionerne i det står uden tal
    gap = [(t, v) for t, v in vol if t <= t0 + 120] + [(t0 + 1500, 1400.0)]
    assert meter_heat_by_slot(gap, dt, t0, t0 + 600) == {t0: None, t0 + 300: None}
    # uden ΔT eller med en tæller, der går baglæns: intet tal
    assert meter_heat_by_slot(vol, [], t0, t0 + 300) == {t0: None}
    assert meter_heat_by_slot([(t0, 1000.0), (t0 + 300, 900.0)], dt, t0, t0 + 300) == {t0: None}


def test_bridge_holds_the_last_value_through_short_dropouts() -> None:
    """Korte udfald broes (0.75.0): en føler, der melder sig ud i sekunder, koster ikke målingen – den seneste værdi gælder,
    til den næste kommer. Et langt udfald, eller et udfald uden en måling før, står som ukendt."""
    from custom_components.varmemodel.aggregate import bridge, heat_by_slot

    pts = [(0.0, None), (10.0, 30.0), (100.0, None), (105.0, None), (110.0, 31.0), (500.0, None), (1200.0, 32.0), (1300.0, None)]
    assert bridge(pts) == [(0.0, None), (10.0, 30.0), (110.0, 31.0), (500.0, None), (1200.0, 32.0), (1300.0, None)]
    assert bridge(pts, max_gap=900) == [(0.0, None), (10.0, 30.0), (110.0, 31.0), (1200.0, 32.0), (1300.0, None)]
    assert bridge([]) == [] and bridge([(5.0, 1.0), (1.0, 2.0)]) == [(1.0, 2.0), (5.0, 1.0)]
    # med broen tæller portionen, selv om føleren var væk i 5 sekunder
    t0 = 1_700_000_100 // 300 * 300
    hot = [(t0 - 60, 30.0), (t0 + 60, None), (t0 + 65, 30.0)]
    flow, cold = [(t0 - 60, 12.0)], [(t0 - 60, 25.0)]
    assert heat_by_slot(flow, hot, cold, t0, t0 + 300)[t0] is None
    assert heat_by_slot(flow, bridge(hot), cold, t0, t0 + 300)[t0] == round(12 / 60 * 4.186 * 5 * 300 / 3600, 5)


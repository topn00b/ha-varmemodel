"""Følernes puls (0.97.0): en føler, der er holdt op med at melde, men stadig viser sit sidste tal."""

from __future__ import annotations

from datetime import datetime, timezone

from custom_components.varmemodel import pulse

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
HOLD = 1800.0
H = 3600.0


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def _live(p: dict, days: int, step: float, start: float = T0, longest: float | None = None) -> float:
    """Føleren melder hver ``step``; én pause i døgnet er ``longest``. Runden ser den hvert kvarter."""
    now, rep, v = start, start, 20.0
    end = start + days * 86400
    while now < end:
        gap = longest if longest and int((rep - start) // 86400) != int((rep + step - start) // 86400) else step
        while rep + gap <= now:
            rep, v = rep + gap, v + 0.1
            gap = step
        pulse.see(p, v, rep, now, _day(now), HOLD)
        now += 900
    return rep


def test_a_sensor_is_silent_when_it_has_been_quiet_longer_than_it_usually_is():
    p: dict = {}
    rep = _live(p, 10, 600)
    assert not p["silent"] and pulse.limit(p, HOLD) < 1.5 * H  # melder hvert 10. minut: kort tålmodighed
    for h in (1, 2, 3):
        pulse.see(p, 25.0, rep, rep + h * H, _day(rep + h * H), HOLD)
    assert p["silent"] and p["r"] == rep


def test_a_sensor_that_only_sends_on_change_is_given_its_own_time():
    p: dict = {}
    rep = _live(p, 10, 1200, longest=4.5 * H)
    lim = pulse.limit(p, HOLD)
    assert 9 * H < lim < 14 * H
    pulse.see(p, 25.0, rep, rep + 5 * H, _day(rep), HOLD)
    assert not p["silent"]  # en halv nat uden ændring er normalt for den
    pulse.see(p, 25.0, rep, rep + lim + 60, _day(rep), HOLD)
    assert p["silent"]


def test_nothing_is_judged_before_some_days_are_seen():
    p: dict = {}
    rep = _live(p, 3, 600)
    pulse.see(p, 25.0, rep, rep + 40 * H, _day(rep), HOLD)
    assert pulse.limit(p, HOLD) is None and not p["silent"]


def test_silence_stands_until_a_real_report_and_is_remembered_as_a_period():
    p: dict = {}
    rep = _live(p, 10, 600)
    quiet = rep + 200 * H  # otte døgn med et fladt batteri: også længere, end pauserne huskes
    for h in range(1, 201):
        pulse.see(p, 25.0, rep, rep + h * H, _day(rep + h * H), HOLD)
    assert p["silent"]
    # Home Assistant genstarter: den gemte værdi skrives igen – det er ikke en melding
    pulse.see(p, p["v"], quiet + 60, quiet + 90, _day(quiet), HOLD, started=quiet)
    assert p["silent"] and p["r"] == rep
    # … men en ny værdi er
    pulse.see(p, 19.0, quiet + 3600, quiet + 3700, _day(quiet), HOLD, started=quiet)
    assert not p["silent"] and p["s"] == [[rep, quiet + 3600]]
    assert pulse.quiet_at(p, rep + 60) and pulse.quiet_at(p, rep + 100 * H) and not pulse.quiet_at(p, quiet + 7200)
    # én lang tavshed gør ikke føleren til en, der plejer at tie
    assert pulse.limit(p, HOLD) < 1.5 * H


def test_an_open_silence_counts_as_quiet_now():
    p: dict = {}
    rep = _live(p, 10, 600)
    pulse.see(p, 25.0, rep, rep + 5 * H, _day(rep), HOLD)
    assert pulse.quiet_at(p, rep + 4 * H) and not pulse.quiet_at(p, rep - H)


def test_a_restart_does_not_hide_a_sensor_that_keeps_reporting_the_same_value():
    """En føler, der gentager sin værdi, melder også efter en genstart – kun den første skrivning lige efter tæller ikke."""
    p: dict = {}
    rep = _live(p, 10, 600)
    start = rep + 300
    pulse.see(p, p["v"], start + 30, start + 60, _day(start), HOLD, started=start)
    assert p["r"] == rep
    pulse.see(p, p["v"], start + 900, start + 910, _day(start), HOLD, started=start)
    assert p["r"] == start + 900 and not p["silent"]


def test_seed_from_history_finds_the_pauses_and_the_long_silence():
    rows, t, v = [], T0, 20.0
    for i in range(12 * 24 * 3):  # 12 døgn, en ny værdi hvert 20. minut
        t, v = t + 1200, v + (0.1 if i % 2 else -0.1)
        rows.append((t, v))
    dead = t
    rows.append((dead + 3 * 86400, v))  # efter en genstart: samme værdi igen er ikke en ny måling
    rows.append((dead + 8 * 86400, 18.0))
    rows.append((dead + 8 * 86400 + 1200, 18.1))
    p = pulse.seed(rows, dead + 8 * 86400 + 1500, _day, HOLD)
    assert p["s"] == [[dead, dead + 8 * 86400]] and not p["silent"] and p["v"] == 18.1
    assert pulse.limit(p, HOLD) < 1.5 * H
    # tavs lige nu: perioden er åben
    p = pulse.seed(rows[:-2], dead + 5 * 86400, _day, HOLD)
    assert p["silent"] and p["r"] == dead and p["s"] == []
    assert pulse.seed([], T0, _day, HOLD) == {}

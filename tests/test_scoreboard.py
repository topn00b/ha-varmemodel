"""Måletavlen og dens lager (0.90.0): rene regnestykker på bestilt, leveret, målt og forudsagt time for time."""

from __future__ import annotations

from datetime import datetime, timezone

from custom_components.varmemodel import ledger, scoreboard

DAY0 = int(datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp())
SRC = {"a": {"name": "Gulvvarme", "heat": True}, "b": {"name": "Loft", "heat": False}}


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def _fill(led, day0=DAY0, cheap=range(0, 6)):
    """Et døgn: kilden »a« kører i de seks billigste timer (1 kr), resten koster 3 kr."""
    for i in range(24):
        ts = day0 + i * 3600
        on = i in cheap
        ledger.note_order(led, ts, "a", 4.0 if on else 0.0, 1.0 if on else 0.0, 1.0 if i < 6 else 3.0, False)
        ledger.note_delivered(led, ts, "a", 3.0 if on else 0.0, 1.0 if on else 0.0)


def test_order_keeps_the_first_plan_of_the_hour_and_delivered_needs_an_order():
    led = ledger.new()
    ledger.note_order(led, DAY0, "a", 4.0, 1.0, 2.0, False)
    ledger.note_order(led, DAY0, "a", 9.0, 9.0, 9.0, True)
    ledger.note_delivered(led, DAY0, "a", 3.5, 1.1)
    ledger.note_delivered(led, DAY0 + 3600, "a", 3.5, 1.1)
    assert led["h"][str(DAY0)]["s"]["a"] == {"p": 4.0, "pe": 1.0, "pr": 2.0, "b": False, "q": 3.5, "m": 1.1}
    assert str(DAY0 + 3600) not in led["h"]


def test_room_samples_are_weighted_by_time_and_extra_rounds_do_not_count_twice():
    led = ledger.new()
    for m in (2, 3, 17, 32, 47):  # runden kl. :03 kommer for tæt på og tæller ikke
        ledger.note_room(led, DAY0 + m * 60, "Stue", 19.5 if m < 30 else 20.5, 20.0, False)
    r = led["h"][str(DAY0)]["r"]["Stue"]
    assert r["n"] == 1.0 and r["ut"] == 0.5 and r["u"] == 0.25 and r["lo"] == -0.5 and r["f"] == 20.0
    ledger.note_room(led, DAY0 + 120, "Skuret", 12.0, None, False)  # et rum uden gulv måles, men kan ikke være under
    assert led["h"][str(DAY0)]["r"]["Skuret"] == {"n": 0.25, "u": 0.0, "ut": 0.0, "ts": DAY0 + 120, "b": False}


def test_starts_are_counted_from_off_to_on_and_counters_keep_the_highest():
    led = ledger.new()
    for on in (True, False, False, True, True, False, True):
        ledger.note_on(led, "2026-01-05", "b", on)
    assert led["d"]["2026-01-05"]["s"]["b"]["st"] == 2  # den første »on« er ikke en start – tilstanden før kendes ikke
    for n in (3, 7, 5):
        ledger.note_day(led, "2026-01-05", "a", starts=n, writes=n * 2)
    assert led["d"]["2026-01-05"]["s"]["a"] == {"st": 7, "w": 14}


def test_capture_is_100_pct_in_the_cheapest_hours_and_half_when_half_are_cheap():
    led = ledger.new()
    _fill(led)
    s = scoreboard.show(scoreboard.day_raw(led, "2026-01-05", _day, SRC))["kilder"]["Gulvvarme"]
    assert (s["el_kwh"], s["kr"], s["betalt"], s["snit"], s["billigst"], s["fanget_pct"]) == (6.0, 6.0, 1.0, 2.5, 1.0, 100)
    assert (s["bestilt"], s["leveret"], s["leveret_pct"], s["enhed"]) == (24.0, 18.0, 75, "kWh varme")
    even = ledger.new()
    _fill(even, cheap=range(0, 24))
    # kører kilden i alle døgnets timer, er der ingen billigere timer at fange – tallet er tomt, ikke 0
    assert scoreboard.show(scoreboard.day_raw(even, "2026-01-05", _day, SRC))["kilder"]["Gulvvarme"]["fanget_pct"] is None
    # de største timer i de billigste timer kan ikke slås: aldrig over 100 %
    big = ledger.new()
    for i in range(24):
        ledger.note_order(big, DAY0 + i * 3600, "a", 1.0, 1.0, 1.0 + i, False)
        ledger.note_delivered(big, DAY0 + i * 3600, "a", 1.0, 3.0 if i == 0 else (1.0 if i < 4 else 0.0))
    assert scoreboard.show(scoreboard.day_raw(big, "2026-01-05", _day, SRC))["kilder"]["Gulvvarme"]["fanget_pct"] == 100
    half = ledger.new()
    _fill(half, cheap=range(3, 9))  # tre billige og tre dyre timer: betalt 2,0 mod snit 2,5 og billigst 1,0 – en tredjedel hentet
    assert scoreboard.show(scoreboard.day_raw(half, "2026-01-05", _day, SRC))["kilder"]["Gulvvarme"]["fanget_pct"] == 33


def test_a_day_without_enough_hours_gives_no_price_numbers():
    led = ledger.new()
    for i in range(10):
        ledger.note_order(led, DAY0 + i * 3600, "b", 0.4, 0.4, 2.0, False)
        ledger.note_delivered(led, DAY0 + i * 3600, "b", None, 0.3)
    s = scoreboard.show(scoreboard.day_raw(led, "2026-01-05", _day, SRC))["kilder"]["Loft"]
    assert "kr" not in s and (s["bestilt"], s["leveret"], s["leveret_pct"], s["enhed"]) == (4.0, 3.0, 75, "kWh el")


def test_rooms_split_free_and_blocked_hours_and_average_the_forecast_error():
    led = ledger.new()
    for i in range(4):
        ts = DAY0 + i * 3600
        for m in (2, 17, 32, 47):
            ledger.note_room(led, ts + m * 60, "Kvist", 19.0 if i >= 2 else 21.0, 20.0, i == 3)
        ledger.note_check(led, ts, "Kvist", 0.2 if i % 2 else -0.4, None)
        ledger.note_check(led, ts, "Kvist", 9.0, None)  # kun timens første tjek gælder
    r = scoreboard.show(scoreboard.day_raw(led, "2026-01-05", _day, SRC))["rum"]["Kvist"]
    assert r == {"gulv": 20.0, "timer": 4, "under_fri_gt": 1.0, "under_rød_gt": 1.0, "under_fri_t": 1.0, "under_rød_t": 1.0,
                 "laveste": -1.0, "fejl_6t": 0.3, "n_6t": 4}


def test_board_sums_the_days_and_keeps_scores_after_the_hours_are_pruned():
    led = ledger.new()
    _fill(led)
    _fill(led, DAY0 + 86400, cheap=range(0, 24))
    ledger.note_day(led, "2026-01-05", "a", starts=2, writes=10)
    ledger.note_day(led, "2026-01-06", "a", starts=3, writes=20)
    week = ["2026-01-04", "2026-01-05", "2026-01-06"]
    v = scoreboard.board(led, "2026-01-07", "2026-01-06", week, _day, SRC)
    assert v["i_går"]["dato"] == "2026-01-06" and v["i_går"]["kilder"]["Gulvvarme"]["kr"] == 60.0
    u = v["uge"]
    assert (u["døgn"], u["fra"], u["til"]) == (2, "2026-01-05", "2026-01-06")
    k = u["kilder"]["Gulvvarme"]
    # 6 kWh el for 6 kr + 24 kWh el for 60 kr; jævnt havde kostet 30 × 2,5, de billigste timer 6 × 1 + 24 × 2,5
    assert (k["el_kwh"], k["kr"], k["starter"], k["skrivninger"], k["fanget_pct"]) == (30.0, 66.0, 5, 30, 100)
    assert [d["dato"] for d in v["døgn"]] == ["2026-01-05", "2026-01-06"]
    ledger.prune(led, DAY0 + 40 * 86400)
    assert not led["h"]
    again = scoreboard.board(led, "2026-01-07", "2026-01-06", week, _day, SRC)
    assert again["uge"]["kilder"]["Gulvvarme"]["kr"] == 66.0
    # I dag er ikke et afsluttet døgn
    assert scoreboard.board(led, "2026-01-06", "2026-01-05", week, _day, SRC)["i_går"]["dato"] == "2026-01-05"


def test_tidy_repairs_a_missing_or_broken_store():
    assert ledger.tidy(None) == {"h": {}, "d": {}, "on": {}}
    assert ledger.tidy({"h": {"1": {}}, "d": 3}) == {"h": {"1": {}}, "d": {}, "on": {}}


def test_before_after_on_scoreboard_numbers() -> None:
    """0.92.0: et tiltag måles på måletavlens tal – el og kroner pr. graddag og timer under gulvet pr. døgn."""
    from custom_components.varmemodel import beforeafter

    def raw(el: float, under: float, gd: float = 10.0, priced: bool = True) -> dict:
        c = {"el": el, "kr": el * 2.0, "el_snit": el * 2.5, "el_billigst": el * 1.5, **({} if priced else {"priced": False})}
        return {"kilder": {"Gulvvarme": {"c": c, "bestilt": 40.0, "leveret": 36.0, "timer": 24}},
                "rum": {"Bad": {"timer": 24, "t_fri": under, "t_rød": 0.0, "lo": 19.0}}, "gd": gd, "gd_n": 24}

    days = {f"2026-01-{d:02d}": raw(12.0, 6.0) for d in range(1, 11)}
    days.update({f"2026-01-{d:02d}": raw(9.0, 1.5) for d in range(12, 20)})
    r = beforeafter.compare(days, "2026-01-11", "Gulvvarme", ["Bad", "Stue"])
    assert r["status"] == "ok" and r["døgn_før"] == 10 and r["døgn_efter"] == 8
    assert r["el_gd"] == {"før": 1.2, "efter": 0.9, "pct": -25} and r["kr_gd"]["pct"] == -25
    assert r["rum"]["Bad"]["under_t"] == {"før": 6.0, "efter": 1.5, "pct": -75} and "Stue" not in r["rum"]
    assert r["leveret"]["før"] == 90 and r["fanget"]["efter"] == 50
    # for få døgn på den ene side: ingen tal; døgn uden pris tæller kun i el pr. graddag
    assert beforeafter.compare(days, "2026-01-18", "Gulvvarme", ["Bad"]) == {"døgn_før": 13, "døgn_efter": 1, "status": "for få døgn"}
    old = {**days, **{f"2026-01-{d:02d}": raw(12.0, 6.0, priced=False) for d in range(1, 11)}}
    r = beforeafter.compare(old, "2026-01-11", "Gulvvarme", ["Bad"])
    assert r["el_gd"]["pct"] == -25 and r["kr_gd"] is None
    short = {k: v for k, v in days.items() if k >= "2026-01-06"}
    assert beforeafter.compare(short, "2026-01-11", "Gulvvarme", ["Bad"])["status"] == "foreløbig"


def test_day_raw_has_degree_days() -> None:
    led = ledger.new()
    for i in range(24):
        ledger.note_order(led, DAY0 + i * 3600, "a", 1.0, 1.0, 2.0, False)
        ledger.note_out(led, DAY0 + i * 3600, 5.0)
    ledger.note_out(led, DAY0 + 99 * 3600, 5.0)  # en time, lageret ikke har: lægges ikke til
    raw = scoreboard.day_raw(led, "2026-01-05", _day, SRC)
    assert raw["gd"] == 12.0 and raw["gd_n"] == 24 and len(led["h"]) == 24

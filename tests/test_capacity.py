"""Kildens evne (0.100.0): planen bestiller det, varmepumpen har vist, den kan bruge på en time – og stopper ikke for en kort pause."""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.varmemodel.capacity import band, bands, full_hours, merge
from custom_components.varmemodel.planner import PlanHour, PlanRoom, air_plan_from_dump, air_plan_input_dump, make_air_plan

H = 3600


def test_only_whole_hours_of_running_count() -> None:
    on = {0: 60, H: 60, 2 * H: 60, 3 * H: 20, 4 * H: 60, 5 * H: 60}
    el = {k: 0.3 for k in on}
    rows = full_hours(on, el, {k: 5.0 for k in on})
    # timen lige efter en start tæller ikke (0, og 4 t: timen før kørte kun 20 min.), og en delvis time heller ikke
    assert [r[0] for r in rows] == [H, 2 * H, 5 * H]


def test_a_missing_measurement_is_not_a_zero() -> None:
    on = {0: 60, H: 60, 2 * H: 60}
    assert [r[0] for r in full_hours(on, {0: 0.3, 2 * H: 0.4}, {0: 5.0, H: 5.0, 2 * H: 5.0})] == [2 * H]


def _rows(n: int = 30, asked: float | None = 0.36, asked_frost: float | None = 0.6) -> list[list[float | None]]:
    # milde timer: ca. 0,35 kWh el; frost: ca. 0,6 – og det, planen bad om i timen
    return ([[i * H, 6.0 + i % 3, 0.33 + 0.01 * (i % 5), asked] for i in range(n)]
            + [[(100 + i) * H, -4.0 + i % 3, 0.55 + 0.025 * (i % 5), asked_frost] for i in range(n)])


def test_band_follows_the_outdoor_temperature() -> None:
    mild, frost = band(_rows(), 7.0), band(_rows(), -3.0)
    assert mild is not None and frost is not None
    assert mild[0] == pytest.approx(0.35, abs=0.01) and frost[0] == pytest.approx(0.6, abs=0.01)


def test_asking_for_more_without_getting_it_means_on_or_off() -> None:
    """Som natten til 24/12: bestilt 1,5, brugt 0,35. Enheden er en termostat – planen skal ikke bede om mere næste gang."""
    rows = _rows() + [[(200 + i) * H, 7.0, 0.35, 1.5] for i in range(4)]
    got = band(rows, 7.0)
    assert got is not None and got[1] == pytest.approx(got[0])


def test_asking_for_more_and_getting_it_opens_the_band() -> None:
    rows = _rows() + [[(200 + i) * H, 7.0, 0.9, 1.0] for i in range(4)]
    got = band(rows, 7.0)
    assert got is not None and got[0] == pytest.approx(0.35, abs=0.02) and got[1] == pytest.approx(0.9)


def test_never_asked_is_not_known() -> None:
    got = band(_rows(), 7.0)
    assert got is not None and got[1] is None  # så gælder stigens tal, til det er prøvet
    assert bands(_rows(), [7.0], (0.3, 1.2)) == [(got[0], 1.2)]


def test_band_needs_enough_hours_and_prefers_the_latest() -> None:
    assert band(_rows()[:7], 7.0) is None
    old = [[i * H, 6.0, 0.8, None] for i in range(40)]
    new = [[(200 + i) * H, 6.0, 0.35, None] for i in range(30)]
    got = band(old + new, 6.0)
    assert got is not None and got[0] == pytest.approx(0.35)  # en ændret indstilling slår igennem: de seneste timer gælder


def test_bands_fall_back_where_nothing_is_known() -> None:
    got = bands(_rows(), [7.0, -20.0], (0.3, 1.2))
    assert got is not None and got[1] == (0.3, 1.2)
    assert bands([], [7.0], (0.3, 1.2)) is None


def test_rows_keep_what_was_asked_for() -> None:
    on = {0: 60, H: 60, 2 * H: 60}
    new = full_hours(on, {k: 0.35 for k in on}, {k: 7.0 for k in on}, {2 * H: 1.5})
    assert [r[3] for r in new] == [None, 1.5]
    # lageret holder bestillingerne i 14 døgn, rækkerne længere: et kendt »bestilt« forsvinder ikke igen
    assert merge(new, full_hours(on, {k: 0.35 for k in on}, {k: 7.0 for k in on}, {}))[1][3] == 1.5


def _plan_input(t_out: float = 7.0, n: int = 24, t_now: float = 19.0) -> tuple[list[PlanHour], list[PlanRoom]]:
    hours = [PlanHour(ts=i * H, price=0.5 if i < 5 else 2.0, t_out=t_out) for i in range(n)]
    return hours, [PlanRoom(name="stue", t_now=t_now, t_min=20.0, heat_now=0.9, heat_delayed=0.0, cool_per_hk=0.01, margin=0.2)]


def test_plan_never_orders_more_than_the_unit_can_use() -> None:
    hours, rooms = _plan_input()
    free = make_air_plan(hours, rooms, 0.3, 1.5)
    assert max(h["heat_kw"] for h in free.hours) > 1.0  # uden viden lægger planen det hele i de billigste timer
    known = make_air_plan(hours, rooms, 0.3, 1.5, e_band=[(0.35, 0.38)] * len(hours))
    used = [h["heat_kw"] for h in known.hours if h["heat_kw"] > 0]
    assert used and max(used) <= 0.38 + 1e-9 and min(used) >= 0.35 - 1e-9
    assert len(used) > sum(1 for h in free.hours if h["heat_kw"] > 0)  # samme varme kræver flere timer


def test_a_cold_hour_may_carry_more() -> None:
    hours, rooms = _plan_input(t_now=18.0)
    e_band = [(0.35, 0.38)] * 12 + [(0.55, 0.7)] * 12
    p = make_air_plan(hours, rooms, 0.35, 0.7, e_band=e_band)
    assert all(h["heat_kw"] <= e_band[i][1] + 1e-9 for i, h in enumerate(p.hours))
    assert any(h["heat_kw"] >= 0.55 - 1e-9 for h in p.hours[12:])


def test_dump_carries_the_band() -> None:
    hours, rooms = _plan_input()
    kw = {"e_band": [(0.35, 0.38)] * len(hours), "running": True}
    d = air_plan_input_dump(hours, rooms, 0.35, 0.38, **kw)
    assert [h["heat_kw"] for h in air_plan_from_dump(d).hours] == [h["heat_kw"] for h in make_air_plan(hours, rooms, 0.35, 0.38, **kw).hours]


def _pause_input() -> tuple[list[PlanHour], list[PlanRoom]]:
    """Timen nu er dyr, den næste er den billigste før behovet: planen ville slukke nu og tænde igen om under en time."""
    hours = [PlanHour(ts=i * H, price={0: 3.0, 1: 0.8}.get(i, 2.0), t_out=5.0) for i in range(20)]
    return hours, [PlanRoom(name="stue", t_now=20.45, t_min=20.0, heat_now=0.9, heat_delayed=0.0, cool_per_hk=0.01, margin=0.2)]


def test_running_unit_is_not_stopped_when_the_next_hour_heats() -> None:
    hours, rooms = _pause_input()
    assert make_air_plan(hours, rooms, 0.35, 0.38).hours[0]["heat_kw"] == 0  # står den stille, venter planen på den billige time
    on = make_air_plan(hours, rooms, 0.35, 0.38, running=True)
    assert on.hours[0]["heat_kw"] == pytest.approx(0.35) and on.hours[1]["heat_kw"] > 0
    assert (on.method or {}).get("bro") is not None


def test_a_stopped_unit_is_not_started_early() -> None:
    hours, rooms = _pause_input()
    assert make_air_plan(hours, rooms, 0.35, 0.38, running=False).hours[0]["heat_kw"] == 0


def test_no_bridge_when_the_room_at_the_unit_is_at_its_ceiling() -> None:
    hours, rooms = _pause_input()
    rooms.append(PlanRoom(name="gang", t_now=23.0, t_min=-99.0, heat_now=1.2, heat_delayed=0.0, cool_per_hk=0.02, t_max=23.0))
    p = make_air_plan(hours, rooms, 0.35, 0.38, running=True)
    assert p.hours[1]["heat_kw"] > 0 and p.hours[0]["heat_kw"] == 0  # nu er der ikke plads til varmen: en rigtig pause


def test_no_bridge_into_a_block() -> None:
    hours, rooms = _pause_input()
    hours[1].blocked = True
    assert make_air_plan(hours, rooms, 0.35, 0.38, running=True).hours[0]["heat_kw"] == make_air_plan(hours, rooms, 0.35, 0.38).hours[0]["heat_kw"]


# 0.100.4: et rum, varmepumpen selv når, er under sit gulv – så står den ikke stille uden for en blokering


def _cold_input(t_now: float = 19.0) -> tuple[list[PlanHour], list[PlanRoom]]:
    """Et koldt rum, og rummet ved enheden 0,1 °C under sit loft: hver time med varme sender det over i regnestykket."""
    hours = [PlanHour(ts=i * H, price=2.0, t_out=5.0, blocked=i >= 9) for i in range(12)]
    return hours, [PlanRoom(name="stue", t_now=t_now, t_min=20.0, heat_now=0.6, heat_delayed=0.0, cool_per_hk=0.01, margin=0.2),
                   PlanRoom(name="gang", t_now=23.2, t_min=-99.0, heat_now=1.2, heat_delayed=0.0, cool_per_hk=0.01, t_max=23.3)]


def test_a_cold_room_keeps_the_unit_running_at_its_own_ceiling() -> None:
    hours, rooms = _cold_input()
    band = [(0.35, 0.38)] * len(hours)
    on = lambda p: [h["heat_kw"] > 0 for h in p.hours[:9]]  # noqa: E731
    hard = make_air_plan(hours, rooms, 0.35, 0.38, e_band=band, running=True)
    assert not all(on(hard))  # et loft, planen selv skal holde: pauser midt i den frie periode
    own = [rooms[0], replace(rooms[1], cap_own=True)]
    p = make_air_plan(hours, own, 0.35, 0.38, e_band=band, running=True)
    assert all(on(p)) and not any(h["heat_kw"] for h in p.hours[9:])  # termostaten holder loftet; aldrig i en blokering
    assert p.rooms["stue"][8] > hard.rooms["stue"][8] + 0.1


def test_a_warm_room_still_leaves_room_for_a_pause() -> None:
    hours, rooms = _cold_input(t_now=20.4)
    band = [(0.35, 0.38)] * len(hours)
    own = [rooms[0], replace(rooms[1], cap_own=True)]
    a, b = (make_air_plan(hours, r, 0.35, 0.38, e_band=band, running=True) for r in (rooms, own))
    warm = [i for i in range(9) if a.rooms["stue"][i] >= 20.0]
    assert warm and [a.hours[i]["heat_kw"] for i in warm] == [b.hours[i]["heat_kw"] for i in warm]  # over gulvet: loftet gælder som før


def test_yellow_hours_hold_the_floor_when_the_house_says_so() -> None:
    hours = [PlanHour(ts=i * H, price=2.5 if i < 4 else 1.0, t_out=3.0, zone="y" if i < 4 else "g") for i in range(12)]
    room = [PlanRoom(name="stue", t_now=19.8, t_min=20.0, heat_now=0.9, heat_delayed=0.0, cool_per_hk=0.004, margin=0.2)]
    kw = {"economy": 2.5, "red_allowance": 1.0}
    first = lambda p: sum(h["heat_kw"] for h in p.hours[:3])  # noqa: E731
    assert first(make_air_plan(hours, room, 0.3, 0.8, **kw)) == 0  # uden eget tal: tallet for de røde timer
    assert first(make_air_plan(hours, room, 0.3, 0.8, **kw, dear=0.0)) > 0  # 0: gulvet holdes, også mens strømmen er gul
    assert first(make_air_plan(hours, room, 0.3, 0.8, **kw, dear=1.0)) == 0


def test_dump_carries_the_ceiling_the_unit_holds_itself() -> None:
    hours, rooms = _cold_input()
    kw = {"e_band": [(0.35, 0.38)] * len(hours), "running": True, "dear": 0.0}
    own = [rooms[0], replace(rooms[1], cap_own=True)]
    d = air_plan_input_dump(hours, own, 0.35, 0.38, **kw)
    assert [h["heat_kw"] for h in air_plan_from_dump(d).hours] == [h["heat_kw"] for h in make_air_plan(hours, own, 0.35, 0.38, **kw).hours]
    for r in d["rooms"]:
        r.pop("cap_own")  # en diagnostik fra før 0.100.4 kan stadig genkøres
    assert air_plan_from_dump(d).hours

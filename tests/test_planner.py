"""Planlæggeren: blokerede timer, billige timer, rummene over min., pauser."""

from __future__ import annotations

from dataclasses import replace

from custom_components.varmemodel.planner import (
    FULL_KEEP,
    NB_MAX_PULL,
    Loops,
    allowance,
    PlanHour,
    PlanRoom,
    SourceModel,
    bias_step,
    compare_even,
    floor_state,
    make_air_plan,
    make_plan,
    merge_choices,
    replay_el,
    simulate_rooms,
)

M = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, cop=(3.0, 0.15, -0.04, 0.0), emission_kw_k=0.25,
                flow_c0=34.5, flow_slope=-0.6)


def hours(n=24, price=lambda i: 2.0, t_out=lambda i: 3.0, blocked=lambda i: False):
    return [PlanHour(ts=i * 3600, price=price(i), t_out=t_out(i), blocked=blocked(i)) for i in range(n)]


def test_never_heats_blocked_hours() -> None:
    hs = hours(blocked=lambda i: 8 <= i < 16)
    p = make_plan(hs, M, [], 20.5)
    assert all(h["heat_kw"] == 0 for h in p.hours if h["blocked"])
    assert abs(p.heat_kwh - p.demand_kwh) < 2.5


def test_prefers_cheap_hours() -> None:
    hs = hours(price=lambda i: 1.0 if i < 8 else 4.0)
    p = make_plan(hs, M, [], 20.5)
    cheap = sum(h["heat_kw"] for h in p.hours[:8])
    assert cheap >= 0.8 * p.heat_kwh


def test_spreads_when_prices_flat() -> None:
    """Lige priser: lav og lang drift (COP-gevinst ved lavt fremløb) frem for få hårde timer."""
    p = make_plan(hours(), M, [], 20.5)
    on = [h for h in p.hours if h["heat_kw"] > 0]
    assert len(on) >= 8 and max(h["heat_kw"] for h in on) <= M.p_max


def test_min_power_respected() -> None:
    p = make_plan(hours(price=lambda i: 1.0 + (i % 5) * 0.1), M, [], 20.5)
    assert all(h["heat_kw"] == 0 or h["heat_kw"] >= M.p_min - 1e-9 for h in p.hours)


def test_room_kept_above_min_before_long_block() -> None:
    """Et koldt rum før en lang blokering: planen lægger varme før, så rummet holder."""
    room = PlanRoom("Kontor", t_now=19.6, t_min=19.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.005, margin=0.3)
    hs = hours(n=24, price=lambda i: 1.0 if i >= 16 else 3.0, t_out=lambda i: -5.0, blocked=lambda i: 4 <= i < 16)
    p = make_plan(hs, M, [room], 20.5)
    assert min(p.rooms["Kontor"]) >= room.t_min + room.margin - 0.05 or p.warnings
    assert sum(h["heat_kw"] for h in p.hours[:4]) > 0


def test_max_pause_breaks_long_gap() -> None:
    hs = hours(price=lambda i: 1.0 if i < 4 else 5.0, t_out=lambda i: 10.0)
    p = make_plan(hs, M, [], 20.5, max_pause=6)
    run = best = 0
    for h in p.hours:
        run = 0 if (h["heat_kw"] > 0 or h["blocked"]) else run + 1
        best = max(best, run)
    assert best <= 6


def test_flow() -> None:
    p = make_plan(hours(), M, [], 20.5)
    h = next(x for x in p.hours if x["heat_kw"] > 0)
    assert h["flow"] == round(20.5 + h["heat_kw"] / M.emission_kw_k, 1)
    assert "shift" not in h


def test_deterministic() -> None:
    hs = hours(price=lambda i: 1.0 + (i % 7) * 0.13)
    assert make_plan(hs, M, [], 20.5).hours == make_plan(hs, M, [], 20.5).hours


def test_unfixable_room_does_not_stop_other_rooms() -> None:
    """Et rum der allerede er for koldt i en blokeret time må ikke forhindre, at de andre rum tjekkes."""
    cold = PlanRoom("Stue", t_now=19.0, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.005, margin=0.3)
    other = PlanRoom("Gang", t_now=20.4, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.01, margin=0.3)
    hs = hours(n=24, t_out=lambda i: -2.0, blocked=lambda i: i < 3)
    both = make_plan(hs, M, [cold, other], 20.5)
    only_cold = make_plan(hs, M, [cold], 20.5)
    assert any("Stue" in w for w in both.warnings)
    assert both.heat_kwh > only_cold.heat_kwh


def test_room_checked_again_after_blocked_start() -> None:
    """Under grænsen i en rød start: tjekket fortsætter, så der varmes før næste røde blok."""
    room = PlanRoom("Stue", t_now=20.2, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.005, margin=0.3)
    hs = hours(n=24, price=lambda i: 1.0 if i >= 21 else 3.0, t_out=lambda i: -2.0, blocked=lambda i: i < 3 or 12 <= i < 21)
    with_room = make_plan(hs, M, [room], 20.5)
    without = make_plan(hs, M, [], 20.5)
    assert sum(h["heat_kw"] for h in with_room.hours[3:12]) > sum(h["heat_kw"] for h in without.hours[3:12])
    assert all(h["heat_kw"] == 0 for h in with_room.hours if h["blocked"])


def test_no_warning_when_only_margin_is_touched() -> None:
    room = PlanRoom("Stue", t_now=20.25, t_min=20.0, heat_now=0.0, heat_delayed=0.0, cool_per_hk=0.0, margin=0.4)
    p = make_plan(hours(n=6, blocked=lambda i: True), M, [room], 20.5)
    assert p.warnings == [] or all("Stue" not in w for w in p.warnings)


def test_red_allowance_needs_less_preheat() -> None:
    room = PlanRoom("Stue", t_now=21.0, t_min=20.0, heat_now=0.01, heat_delayed=0.01, cool_per_hk=0.006, margin=0.0)
    hs = hours(n=18, t_out=lambda i: 0.0, blocked=lambda i: i >= 6)
    strict = make_plan(hs, M, [room], 20.5)
    loose = make_plan(hs, M, [room], 20.5, red_allowance=1.0)
    assert strict.heat_kwh > loose.heat_kwh


def test_boost_only_for_given_hours() -> None:
    a = make_plan(hours(n=24), M, [], 20.5, boost=1.0, boost_hours=5)
    b = make_plan(hours(n=24), M, [], 20.5)
    assert abs((a.demand_kwh - b.demand_kwh) - 5 * M.heat_loss_w_k / 1000) < 0.02


def test_build_hours_fills_one_missing_hour_and_safety_plan() -> None:
    from custom_components.varmemodel.inputs import build_hours

    prices = {0: 1.0, 3600: 2.0, 3 * 3600: 4.0, 4 * 3600: 5.0}  # time 2 mangler (fx når uret stilles tilbage)
    hs, safety = build_hours(0, prices, {}, {}, 3.0, 48)
    assert not safety and [h.price for h in hs] == [1.0, 2.0, 3.0, 4.0, 5.0]
    hs, safety = build_hours(0, {}, {}, {7200: True}, 3.0, 48)
    assert safety and len(hs) == 24 and hs[2].blocked and all(h.price == 1.0 for h in hs)


def test_new_prices_extend_the_plan() -> None:
    """Når morgendagens priser kommer (typisk kl. 13), bliver planen længere."""
    from custom_components.varmemodel.inputs import build_hours

    today = {k * 3600: 2.0 for k in range(11)}
    both = {k * 3600: 2.0 for k in range(35)}
    assert len(build_hours(0, today, {}, {}, 3.0, 48)[0]) == 11
    assert len(build_hours(0, both, {}, {}, 3.0, 48)[0]) == 35


def test_dst_prices_are_keyed_in_utc() -> None:
    """Sommertid: lokale tider med og uden forskydning giver sammenhængende UTC-timer."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from custom_components.varmemodel.inputs import build_hours, hourly_prices

    tz = ZoneInfo("Europe/Copenhagen")

    def parse_local(s: str):
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=tz)

    # 25. oktober 2026: kl. 02-03 findes to gange; med forskydning skelnes de
    items = [{"start": f"2026-10-25T0{h}:00:00{o}", "value": 1.0 + i} for i, (h, o) in enumerate([(0, "+02:00"), (1, "+02:00"), (2, "+02:00"), (2, "+01:00"), (3, "+01:00")])]
    p = hourly_prices({"prices": items}, None, parse_local)
    ks = sorted(p)
    assert len(ks) == 5 and all(b - a == 3600 for a, b in zip(ks, ks[1:]))
    # uden forskydning ('YYYY-MM-DDTHH') falder de to kl. 02 sammen – planen udfylder hullet
    items = [{"t": f"2026-10-25T{h:02d}", "el": 1.0} for h in (0, 1, 2, 2, 3, 4)]
    p = hourly_prices({"timer": items}, None, parse_local)
    hs, _ = build_hours(min(p), p, {}, {}, 3.0, 48)
    assert len(hs) == 6 and all(b.ts - a.ts == 3600 for a, b in zip(hs, hs[1:]))
    # 28. marts 2027: kl. 02 findes ikke; ingen huller i UTC
    items = [{"t": f"2027-03-28T{h:02d}", "el": 1.0} for h in (0, 1, 3, 4)]
    p = hourly_prices({"timer": items}, None, parse_local)
    hs, _ = build_hours(min(p), p, {}, {}, 3.0, 48)
    assert all(b.ts - a.ts == 3600 for a, b in zip(hs, hs[1:])) and len(hs) == 4


def test_estimate_room_matches_hourly_model() -> None:
    """Rummet regnet frem i 5-minutters trin giver det samme som planens timetrin (føleren væk)."""
    from custom_components.varmemodel.planner import estimate_room, simulate_rooms

    r = PlanRoom(name="Stue", t_now=20.0, t_min=19.0, heat_now=0.04, heat_delayed=0.03, cool_per_hk=0.006, free_per_h=0.01,
                 neighbours=[(0.02, 22.0)])
    t0 = 1_700_000_400  # på en timegrænse
    q5 = {t0 + k * 300: 0.4 for k in range(-72, 36)}  # 4,8 kWh i timen, også 6 timer før (gulvets forsinkede varme)
    out5 = {t0 + k * 300: 2.0 for k in range(-72, 36)}
    hourly = simulate_rooms([r], [PlanHour(ts=t0 + i * 3600, price=1.0, t_out=2.0) for i in range(3)], [4.8] * 3, [4.8] * 6)["Stue"]
    est = estimate_room(r, 20.0, t0, t0 + 3 * 3600, q5, out5, 5.0)
    assert abs(est - hourly[2]) < 0.01
    # Et delvist trin og trin uden måling: halvanden time, de sidste 30 min. uden tal = ingen tilførsel
    q5b = {k: v for k, v in q5.items() if k < t0 + 3600}
    est2 = estimate_room(r, 20.0, t0, t0 + 5400, q5b, out5, 5.0)
    assert hourly[0] - 0.05 < est2 < hourly[1]


def test_preload_charges_floors_before_long_block() -> None:
    """Bevidst forvarmning: før en lang blokering lades gulvene op, så rummet står højere sidst i blokeringen."""
    hs = hours(24, price=lambda i: 1.0 if i >= 18 else 2.0, t_out=lambda i: 3.0, blocked=lambda i: 9 <= i <= 16)  # 8 timers blokering

    def room():
        return PlanRoom(name="Stue", t_now=20.4, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)

    from custom_components.varmemodel.planner import simulate_rooms

    p0 = make_plan(hs, M, [room()], 20.0)
    p3 = make_plan(hs, M, [room()], 20.0, preload=0.3, label=lambda ts: f"kl. {ts // 3600:02d}")
    end0 = simulate_rooms([room()], hs, [x["heat_kw"] for x in p0.hours])["Stue"][16]
    end3 = simulate_rooms([room()], hs, [x["heat_kw"] for x in p3.hours])["Stue"][16]
    # Uden forvarmning holdes gulvet (20,0); med 0,3 °C pr. 6 t skal rummet stå 0,4 °C højere sidst i de 8 timer. Timerne
    # før blokeringen er de dyre: på økonomi købes usikkerheden (0,2) ikke dér (0.79.0) – på komfort gør den
    assert end0 >= 20.0 - 0.05 and end3 >= 20.0 + 0.4 - 0.05 and end3 > end0 + 0.15
    c3 = make_plan(hs, M, [room()], 20.0, preload=0.3, priority="comfort")
    assert simulate_rooms([room()], hs, [x["heat_kw"] for x in c3.hours])["Stue"][16] >= 20.2 + 0.4 - 0.05
    assert sum(x["heat_kw"] for x in p3.hours[:9]) > sum(x["heat_kw"] for x in p0.hours[:9])
    # Forvarmningen er markeret time for time og samlet i et vindue, der slutter når blokeringen begynder
    w = p3.preload
    assert w and w["block_from"] == 9 * 3600 and w["block_to"] == 17 * 3600 and w["to"] == 9 * 3600 and w["kwh"] > 0
    assert all(x["preload"] in (0, x["heat_kw"]) for x in p3.hours) and all(x["preload"] == 0 for x in p3.hours[9:])
    assert f"opvarmer kl. {w['from'] // 3600:02d}–09 før blokeringen 09–17" in p3.reason


def _air_room(name="Rum A", t_now=19.6, t_min=19.5, t_max=None, now=0.7, delayed=-0.2, cool=0.02, free=0.15):
    return PlanRoom(name=name, t_now=t_now, t_min=t_min, heat_now=now, heat_delayed=delayed, cool_per_hk=cool, free_per_h=free,
                    margin=0.4, t_max=t_max)


def test_air_plan_keeps_floor_in_cheap_hours_never_in_red() -> None:
    """Luft-luft: rummet holdes over gulv + usikkerhed, i de billigste timer og aldrig i blokerede timer."""
    from custom_components.varmemodel.planner import make_air_plan, simulate_rooms

    hs = hours(24, price=lambda i: 1.0 if i in (2, 3, 4) else 3.0, t_out=lambda i: 2.0, blocked=lambda i: 14 <= i <= 20)
    p = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0)
    q = [x["heat_kw"] for x in p.hours]
    sim = simulate_rooms([_air_room()], hs, q)["Rum A"]
    assert all(q[i] == 0 for i in range(14, 21))
    # Usikkerheden vokser fra 0 nu til fuld efter 6 timer
    assert all(t >= 19.5 + 0.4 * min(1.0, (i + 1) / 6) - 0.05 for i, t in enumerate(sim)) and not p.warnings
    assert sum(q[2:5]) > 0 and "kWh el" in p.reason
    assert all(x["setpoint"] is not None for x in p.hours if x["heat_kw"] > 0)
    # Varme lagt før den røde blok for at holde rummet gennem den er forvarmning – med tidspunkt
    assert p.preload and p.preload["block_from"] == 14 * 3600 and p.preload["to"] == 14 * 3600
    assert sum(x["preload"] for x in p.hours) > 0 and "før blokeringen om 14 t–om 21 t" in p.reason


def test_air_plan_respects_cap_of_warm_room() -> None:
    """Loftet: planen varmer ikke så meget, at et rum kommer over (eller længere over) sit loft."""
    from custom_components.varmemodel.planner import make_air_plan, simulate_rooms

    hs = hours(12, price=lambda i: 2.0, t_out=lambda i: 2.0)
    cold = _air_room("Rum A", t_now=19.4)
    warm = _air_room("Rum B", t_now=22.4, t_min=-99.0, t_max=22.5, now=0.9, cool=0.01, free=0.2)
    p = make_air_plan(hs, [cold, warm], e_min=0.3, e_max=1.0)
    q = [x["heat_kw"] for x in p.hours]
    base = simulate_rooms([cold, warm], hs, [0.0] * 12)["Rum B"]
    sim = simulate_rooms([cold, warm], hs, q)["Rum B"]
    assert all(t <= 22.5 + 1e-6 or t <= b + 1e-6 for t, b in zip(sim, base))
    # Over loftet allerede nu: ingen varme, og begrundelsen siger det
    hot = _air_room("Rum B", t_now=23.8, t_min=-99.0, t_max=22.5, now=0.9, cool=0.01, free=0.0)
    p2 = make_air_plan(hs, [_air_room("Rum A", t_now=19.4), hot], e_min=0.3, e_max=1.0)
    assert "over loftet (23.8 mod 22.5 °C)" in p2.reason
    assert sum(x["heat_kw"] for x in p2.hours[:3]) == 0


def test_flow_target_is_direct_and_bounded() -> None:
    """Fremløbsmålet regnes direkte (rummål + effekt ÷ gulvets afgivelse) og holdes inden for 25–45 °C."""
    from custom_components.varmemodel.planner import flow_for

    m = SourceModel(heat_loss_w_k=90, emission_kw_k=0.283)
    assert flow_for(m, 5.2, 19.9) == 38.5  # 19,9 + 5,2 ÷ 0,283 = 38,3 → nærmeste 0,5
    assert flow_for(m, 0.5, 19.9) == 25.0 and flow_for(m, 9.0, 21.0) == 45.0
    p = make_plan(hours(12, t_out=lambda i: 2.0), m, [], 20.0)
    assert all(x["flow"] is None or 25.0 <= x["flow"] <= 45.0 for x in p.hours)


def test_low_and_even_caps_flow_at_learned_flow() -> None:
    """Lavt og jævnt: fremløbet holdes på det lærte fremløb, så varmen spredes over flere timer."""
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=34.5, flow_slope=-0.6)
    hs = hours(24, price=lambda i: 1.0 if i < 6 else 3.0, t_out=lambda i: 1.0)
    free = make_plan(hs, m, [], 20.0)
    even = make_plan(hs, m, [], 20.0, flow_margin=0.0)
    on = lambda p: sum(1 for x in p.hours if x["heat_kw"] > 0)
    assert max(x["flow"] or 0 for x in even.hours) <= 34.5 - 0.6 + 0.25
    assert on(even) > on(free) and abs(even.heat_kwh - free.heat_kwh) < 2.0


def test_flow_boost_steps_up_and_down() -> None:
    """Reserve: +1 °C, derefter højst ét trin pr. 6 timer (gulvet er langsomt), højst 5; ned igen 1 °C pr. 6 timer."""
    from custom_components.varmemodel.planner import FLOW_BOOST_MAX, FLOW_BOOST_STEP_S, flow_boost_step

    b = flow_boost_step(None, 0, ["Rum A"])
    assert b["k"] == 1 and b["rooms"] == ["Rum A"]
    b = flow_boost_step(b, 5 * 3600, ["Rum A"])
    assert b["k"] == 1  # ikke før der er gået 6 timer
    for i in range(1, 10):
        b = flow_boost_step(b, i * FLOW_BOOST_STEP_S, ["Rum A"])
    assert b["k"] == FLOW_BOOST_MAX
    t = 10 * FLOW_BOOST_STEP_S
    b = flow_boost_step(b, t, [])
    assert b["k"] == FLOW_BOOST_MAX - 1 and not b["rooms"]
    b = flow_boost_step(b, t + 3 * 3600, [])
    assert b["k"] == FLOW_BOOST_MAX - 1


def test_plan_raises_flow_limit_when_forecast_says_rooms_drop() -> None:
    """Forudsigende: kommer et rum under grænsen, fordi fremløbsgrænsen holder varmen nede, hæves grænsen i planen."""
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=26.0, flow_slope=-0.6)
    # 10 timers blokering ved −3 °C: med fremløbet på den lærte linje forudsiges rummet under grænsen sidst i blokeringen
    hs = hours(20, t_out=lambda i: -3.0, blocked=lambda i: 6 <= i <= 15)
    room = PlanRoom(name="Rum A", t_now=20.3, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)
    p = make_plan(hs, m, [room], 20.0, flow_margin=0.0)
    assert p.flow_raise == 2 and p.deficit <= 0.05 and "fremløbsgrænsen hævet 2 °C" in p.reason
    assert max(x["flow"] or 0 for x in p.hours) > 26.0 + 0.6 * 3 + 0.25
    # Kan en hævning ikke rette det (rummet er allerede under gulvet nu), hæves der ikke forgæves
    now_cold = PlanRoom(name="Rum A", t_now=19.0, t_min=20.0, heat_now=0.03, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)
    assert make_plan(hours(12, t_out=lambda i: 1.0), m, [now_cold], 20.0, flow_margin=0.0).flow_raise == 0
    # Holder rummene uden: ingen hævning
    ok = make_plan(hours(12, t_out=lambda i: 1.0), m, [], 20.0, flow_margin=0.0)
    assert ok.flow_raise == 0


def test_plan_raises_flow_when_one_room_gains_although_weakest_does_not() -> None:
    """Et rum med en svag kreds (allerede under gulvet, hævningen når det knap) må ikke spærre for de andre rum."""
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=26.0, flow_slope=-0.6)
    hs = hours(20, t_out=lambda i: -3.0, blocked=lambda i: 6 <= i <= 15)
    good = PlanRoom(name="Rum A", t_now=20.3, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)
    weak = PlanRoom(name="Rum B", t_now=19.0, t_min=20.0, heat_now=0.002, heat_delayed=0.002, cool_per_hk=0.006, margin=0.2)
    alone = make_plan(hs, m, [weak], 20.0, flow_margin=0.0)
    assert alone.flow_raise == 0  # alene: hævningen hjælper ikke mærkbart
    p = make_plan(hs, m, [good, weak], 20.0, flow_margin=0.0)
    # +2 °C får Rum A til at holde; flere grader giver kun Rum B ca. 0,01 °C pr. grad – dem betaler planen ikke for
    assert p.flow_raise == 2 and "rummene holder ikke helt, men det hjælper (Rum A" in p.reason
    u = {x["rum"]: x["under"] for x in p.problems}
    assert "Rum A" not in u and u["Rum B"] > 0.5


def test_trims_heat_when_rooms_are_warm() -> None:
    """Husets behov er kun udgangspunktet: er rummene varme nok, skæres varmen ned (lavere effekt og fremløb)."""
    hs = hours(12, t_out=lambda i: 2.0)
    warm = PlanRoom(name="Rum A", t_now=21.5, t_min=19.5, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.3)
    cold = PlanRoom(name="Rum A", t_now=19.8, t_min=19.5, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.3)
    pw = make_plan(hs, M, [warm], 20.0)
    pc = make_plan(hs, M, [cold], 20.0)
    assert pw.trimmed_kwh > 0 and pw.heat_kwh < pc.heat_kwh and "skåret fra" in pw.reason
    from custom_components.varmemodel.planner import simulate_rooms
    sim = simulate_rooms([warm], hs, [x["heat_kw"] for x in pw.hours])["Rum A"]
    assert min(sim) >= 19.5 + 0.3 - 0.01
    assert make_plan(hs, M, [], 20.0).trimmed_kwh == 0  # uden rummodeller skæres intet


def test_air_plan_red_allowance_saves_heat_before_block() -> None:
    """Brugerens økonomi-valg: må rummet gå 1 °C under gulvet i røde timer, købes der mindre varme før blokeringen."""
    from custom_components.varmemodel.planner import make_air_plan

    hs = hours(24, price=lambda i: 2.0, t_out=lambda i: 2.0, blocked=lambda i: 14 <= i <= 20)
    strict = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0)
    loose = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0, red_allowance=1.0)
    assert loose.el_kwh < strict.el_kwh
    assert all(x["heat_kw"] == 0 for x in loose.hours if x["blocked"])



def test_comfort_is_a_band_not_a_target() -> None:
    """Komfort er et bånd: kravet er gulv + usikkerhed (voksende til 6 t) – komfort får ikke planen til at købe mere varme."""
    from custom_components.varmemodel.planner import make_air_plan

    hs = hours(24, price=lambda i: 2.0, t_out=lambda i: 2.0)
    a = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0, comfort=0.0)
    b = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0, comfort=1.0)
    assert a.el_kwh == b.el_kwh
    room = PlanRoom(name="Stue", t_now=20.3, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.3)
    p0 = make_plan(hours(), M, [room], 20.5, comfort=0.0)
    p1 = make_plan(hours(), M, [room], 20.5, comfort=1.0)
    assert p0.heat_kwh == p1.heat_kwh


def test_margin_grows_with_lead_time() -> None:
    """Usikkerheden er 0 i timen nu og fuld efter 6 timer (den horisont præcisionen er målt over)."""
    from custom_components.varmemodel.planner import _mg

    r = PlanRoom(name="x", t_now=20, t_min=20, heat_now=0, heat_delayed=0, cool_per_hk=0, margin=0.6)
    assert abs(_mg(r, 0) - 0.1) < 1e-9 and abs(_mg(r, 2) - 0.3) < 1e-9 and _mg(r, 5) == 0.6 and _mg(r, 20) == 0.6


def test_closed_valves_send_heat_to_open_rooms() -> None:
    """Termostater: et rum over sin lukketemperatur får ingen varme; de åbne rum får dets andel (målt andel)."""
    from custom_components.varmemodel.planner import simulate_rooms

    hs = hours(6, t_out=lambda i: 2.0)
    warm = PlanRoom(name="Varm", t_now=21.0, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.0, share=0.5, t_close=20.5)
    cold = PlanRoom(name="Kold", t_now=19.8, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.0, share=0.5, t_close=20.5)
    q = [2.0] * 6
    sim = simulate_rooms([warm, cold], hs, q)
    assert sim["Varm"][0] == 21.0  # lukket: ingen varme
    assert abs(sim["Kold"][0] - (19.8 + 0.05 * 2.0 * 2)) < 1e-6  # fik også den lukkede kreds' andel
    fixed = simulate_rooms([PlanRoom(name="Kold", t_now=19.8, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.0)], hs, q)
    assert sim["Kold"][0] > fixed["Kold"][0]


def test_valves_let_plan_reach_weak_room_without_overheating() -> None:
    """Et rum med lille andel løftes ved, at de varme rum lukker deres kredse: kravet nås med næsten samme varme,
    hvor faste andele ikke kan nå det (de varmer bare de andre rum op). (0.68.0: det svage rums kreds skal kunne tage
    varmepumpens laveste effekt alene – 40 % af gulvet kan ved 40 °C, 25 % kunne ikke under 45 °C.)"""
    hs = hours(24, t_out=lambda i: 8.0)

    def rooms(valves: bool):
        mk = lambda n, t, hn, sh: PlanRoom(name=n, t_now=t, t_min=20.0, heat_now=hn, heat_delayed=0.0, cool_per_hk=0.003, margin=0.2,
                                           share=sh if valves else None, t_close=20.5 if valves else None)
        return [mk("Svag", 19.9, 0.02, 0.4), mk("Stærk", 20.8, 0.04, 0.6)]
    with_valves = make_plan(hs, M, rooms(True), 20.0)
    without = make_plan(hs, M, rooms(False), 20.0)
    assert with_valves.deficit < 0.05 < without.deficit
    assert with_valves.heat_kwh <= without.heat_kwh * 1.15


def test_economy_knob_only_lowers_the_limit_in_red_hours() -> None:
    """Økonomi-knappen (0.49.2 – brugeren 30/11-2026: »Imens der må varmes skal gulvet rammes i alle rum«): rummene må kun gå
    under gulvet i røde timer. Uden blokering køber planen det samme med og uden; før en blokering højst det samme."""
    room = PlanRoom(name="Stue", t_now=20.2, t_min=20.0, heat_now=0.06, heat_delayed=0.02, cool_per_hk=0.004, margin=0.2)
    hs = hours(24, t_out=lambda i: 2.0)
    assert make_plan(hs, M, [room], 20.0, economy=0.5).heat_kwh == make_plan(hs, M, [room], 20.0).heat_kwh
    hb = hours(24, t_out=lambda i: 2.0, blocked=lambda i: 6 <= i < 18)
    assert make_plan(hb, M, [room], 20.0, economy=0.5).heat_kwh <= make_plan(hb, M, [room], 20.0).heat_kwh


def test_allowances_below_the_floor_do_not_add_up() -> None:
    """»Økonomi: må gå under gulvet« og »må gå under gulvet i røde timer«: det største af de to gælder, ikke summen
    (0.45.0 – før gav 1,5 + 1,0 en grænse 2,5 °C under gulvet i røde timer) – og begge kun i røde timer (0.49.2)."""
    assert allowance(1.5, 1.0, True) == 1.5 and allowance(1.5, 1.0, False) == 0.0
    assert allowance(0.0, 1.0, True) == 1.0 and allowance(0.0, 1.0, False) == 0.0 and allowance(0.5, 1.0, True) == 1.0
    # I planen: et rum, der når 1,3 °C under gulvet i en blokering, er et problem med tallene 1,0 og 1,0 (før: 2,0 tilladt)
    hs = hours(12, t_out=lambda i: -5.0, blocked=lambda i: i >= 1)
    room = PlanRoom(name="Værelse", t_now=20.0, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.005, margin=0.1)
    p = make_plan(hs, M, [room], 20.0, economy=1.0, red_allowance=1.0)
    low = min(p.rooms["Værelse"])
    assert 20.0 - 2.0 < low < 20.0 - 1.0 and any(x["rum"] == "Værelse" for x in p.problems)
    # … og med økonomi 2,0 er det samme forløb inden for grænsen
    assert not make_plan(hs, M, [room], 20.0, economy=2.0, red_allowance=1.0).problems


def test_air_plan_holds_the_floor_while_heating_is_allowed_on_economy() -> None:
    """0.49.2: økonomiens tal gælder kun i røde timer. Uden blokering er luft-luft-planen den samme med og uden økonomi 2,0 –
    rummet holdes på gulvet (+ usikkerhed), ikke 2 °C under (30/11-2026: 1. sals rum planlagt til 18,4–18,9 mod gulvet 19,5)."""
    hs = hours(24, price=lambda i: 2.0, t_out=lambda i: 2.0)
    a = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0)
    b = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0, economy=2.0)
    assert a.el_kwh == b.el_kwh > 0
    assert min(b.rooms["Rum A"][6:]) >= 19.5 + 0.4 - 0.05


def test_air_plan_preheats_up_to_comfort_before_red_and_recovers_after() -> None:
    """0.49.2 (brugeren 30/11-2026: »inden rød forvarmes til +1 (der er en variabel til det)«): før blokeringen forvarmes
    rummet med det, det falder i den – højst »rum må svinge over gulvet med«. Falder det mere, tager økonomiens tal resten,
    og efter blokeringen varmes det op igen fra blokeringens slut: de timer er ikke et problem, og de hentes ikke ind med mere
    forvarmning før blokeringen (det var netop det, økonomiens tal skulle spare)."""
    hs = hours(24, price=lambda i: 2.0, t_out=lambda i: 2.0, blocked=lambda i: 8 <= i <= 14)
    p0 = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0, economy=2.0)
    p1 = make_air_plan(hs, [_air_room()], e_min=0.3, e_max=1.0, economy=2.0, comfort=1.0)
    s0, s1 = p0.rooms["Rum A"], p1.rooms["Rum A"]
    # Rummet falder mere end 1 °C i de 7 timer: forvarmet til gulv + 1,0 – ikke mere
    assert s1[7] - min(s1[8:15]) > 1.0
    assert 19.5 + 1.0 - 0.05 <= s1[7] <= 19.5 + 1.0 + 0.3 and s1[7] > s0[7] + 0.4
    assert s0[7] <= 19.5 + 0.4 + 0.3  # uden komfort: kun gulv + usikkerhed
    # I blokeringen aldrig under gulvet minus 2,0; ingen varme dér
    assert min(s1[8:15]) >= 19.5 - 2.0 - 0.05 and all(x["heat_kw"] == 0 for x in p1.hours if x["blocked"])
    # Efter blokeringen: op igen fra kl. 15 – ikke et problem, og planen siger, hvornår rummet er på gulvet igen
    assert s1[14] < 19.5 and p1.hours[15]["heat_kw"] > 0
    assert not p1.problems and not p0.problems and "på gulvet igen" in p1.reason
    back = next(i for i in range(15, 24) if s1[i] >= 19.5 - 0.05)
    assert back <= 17 and min(s1[back:]) >= 19.5 - 0.05


def test_air_plan_spreads_when_high_steps_are_less_efficient() -> None:
    """Med lært virkning pr. trin (høje trin giver mindre varme pr. kWh el) spreder planen varmen over flere timer på
    lave trin i stedet for at køre de højeste trin i de billigste timer – og bruger mindre el."""
    from custom_components.varmemodel.planner import make_air_plan

    hs = hours(n=12, price=lambda i: 1.0 + 0.02 * i, t_out=lambda i: 5.0)
    base = make_air_plan(hs, [_air_room(t_now=19.5, t_min=19.5, cool=0.02)], e_min=0.3, e_max=1.5)
    spread = make_air_plan(hs, [_air_room(t_now=19.5, t_min=19.5, cool=0.02)], e_min=0.3, e_max=1.5,
                           eff_curve=[(0.3, 2.0), (0.8, 1.6), (1.5, 0.7)])
    assert max(x["el_kw"] for x in spread.hours) < max(x["el_kw"] for x in base.hours)
    assert sum(1 for x in spread.hours if x["el_kw"] > 0) > sum(1 for x in base.hours if x["el_kw"] > 0)
    assert spread.el_kwh < base.el_kwh


def test_air_plan_only_uses_what_the_learned_step_effect_can_bear() -> None:
    """0.68.0 (6/12-2026): stigens lærte virkning pr. trin er få målinger, og de støjer – et trin kom ud negativt, et andet
    med en tyvendedel af nabotrinnets. Planen regnede 0,7 kW el for næsten ingen varme, fyldte alle frie timer og forudsagde
    alligevel 17 °C. Nu bruges kun det, målingerne kan bære: trin, der siger mere pr. kWh el end et lavere, puljes; virkningen
    er mindst halvdelen af virkningen midt i området; mere el giver aldrig mindre varme."""
    from custom_components.varmemodel.planner import eff_heat, make_air_plan

    noisy = [(0.272, -0.16), (0.305, 0.055), (0.333, -0.16), (0.371, 0.3), (0.448, 1.07), (0.454, 0.055)]
    h = eff_heat(noisy, 0.19, 0.7)
    ys = [h(0.05 * k) for k in range(1, 21)]
    assert all(b - a >= 0.5 * 0.05 - 1e-9 for a, b in zip(ys, ys[1:]))  # hver ekstra kWh el giver mindst det halve
    assert round(h(0.4), 3) == 0.4 and 0.5 * 0.7 <= h(0.7) < 0.7  # de lave trin puljet til ét niveau, toppen højst halveret
    # målinger, der ikke viser, at de høje trin giver mindre, bruges ikke – og under tre trin er intet lært
    assert eff_heat([(0.3, 0.2), (0.5, 0.4), (0.8, 0.9)], 0.3, 0.8) is None
    assert eff_heat([(0.3, 1.0), (0.5, 0.8)], 0.3, 0.8) is None and eff_heat(None, 0.3, 0.8) is None
    # en ren kurve bruges som før: lave trin giver mere, høje mindre (dog aldrig under det halve)
    clean = eff_heat([(0.3, 2.0), (0.8, 1.6), (1.5, 0.7)], 0.3, 1.5)
    assert clean(0.3) > 0.3 and clean(1.5) < 1.5 and clean(1.5) > clean(0.8)
    # planen med støjen: rummet holder gulvet som uden kurve, for nogenlunde samme el – ikke alle timer på fuld effekt
    hs = hours(n=24, price=lambda i: 1.0 + 0.02 * i, t_out=lambda i: 4.0, blocked=lambda i: 8 <= i < 12)
    base = make_air_plan(hs, [_air_room(t_now=20.5, t_min=19.5, cool=0.02)], e_min=0.19, e_max=0.7)
    p = make_air_plan(hs, [_air_room(t_now=20.5, t_min=19.5, cool=0.02)], e_min=0.19, e_max=0.7, eff_curve=noisy)
    assert not base.problems and not p.problems and min(p.rooms["Rum A"]) >= 19.5
    assert p.el_kwh <= base.el_kwh * 1.25 and sum(1 for x in p.hours if x["el_kw"] >= 0.69) < sum(1 for x in p.hours if not x["blocked"])


def test_air_plan_measures_ventilation_rooms_at_the_unit() -> None:
    """0.69.0 (brugeren 6/12-2026): et rum bag en lukket dør får varmen gennem ventilationen fra rummet ved enheden – det »bør
    ikke i sig selv kunne få varmepumpen til at skrue op«, når der er varmt, hvor den selv når hen. Sådan et rum (``via``) måles
    ved enheden: set fra varmepumpen er det aldrig koldere end luften dér minus VENT_LIFT. Planen varmer for det, til luften
    ved enheden kan forsyne det – ikke mere. Rummets egen forudsigelse står, som den er, og planen siger, hvis opgave det er."""
    from custom_components.varmemodel.planner import VENT_LIFT, make_air_plan, seen_now

    hs = hours(n=12, price=lambda i: 1.0 + 0.01 * i, t_out=lambda i: 4.0)
    unit = PlanRoom(name="Gangen", t_now=20.6, t_min=-99.0, heat_now=1.0, heat_delayed=0.0, cool_per_hk=0.01, margin=0.3)
    # værelset bag døren: næsten ingen varme fra varmepumpen, lidt fra gangen – og 1,5 °C under sit gulv
    room = PlanRoom(name="Værelse", t_now=18.0, t_min=19.5, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.01, margin=0.3, t_max=22.5,
                    neighbours=[(0.05, 20.6, "Gangen", None)])
    old = make_air_plan(hs, [unit, room], e_min=0.2, e_max=0.8)
    new = make_air_plan(hs, [unit, replace(room, via="Gangen")], e_min=0.2, e_max=0.8)
    # som før: planen jager en temperatur, der ikke kan hæves – fuld effekt i næsten alle timer og 27 °C på gangen
    assert old.el_kwh > 8 and max(old.rooms["Gangen"]) > 25 and old.problems and old.problems[0]["rum"] == "Værelse"
    # nu: der varmes, til gangen er 1 °C over det, værelset skal holde – ikke mere
    assert 0 < new.el_kwh < 0.4 * old.el_kwh and not new.problems and not new.warnings
    need = 19.5 + 0.3 + VENT_LIFT  # gulv + rummodellens usikkerhed + det, ventilationen skal have at flytte med
    assert max(new.rooms["Gangen"]) < 23 and all(t >= need - 0.05 for t in new.rooms["Gangen"][5:])
    # rummets egen forudsigelse vises, som den er – og planen siger, hvem der har opgaven
    assert min(new.rooms["Værelse"]) < 19.5 and "Værelse forudsiges under gulvet" in new.reason and "ventilationens opgave" in new.reason
    assert "på gulvet igen" not in new.reason
    # er der varmt nok ved enheden fra start, varmes der slet ikke for værelset
    warm = make_air_plan(hs[:3], [replace(unit, t_now=22.5), replace(room, via="Gangen")], e_min=0.2, e_max=0.8)
    assert warm.el_kwh == 0 and not warm.problems
    # et rum, varmepumpen selv når, bestemmer som altid – også ved siden af et ventilationsrum
    direct = PlanRoom(name="Stue", t_now=19.0, t_min=19.5, heat_now=1.0, heat_delayed=0.0, cool_per_hk=0.01, margin=0.3, t_max=22.5)
    both = make_air_plan(hs[:3], [replace(unit, t_now=22.5), replace(room, via="Gangen"), direct], e_min=0.2, e_max=0.8)
    assert both.el_kwh > 0 and both.rooms["Stue"][-1] >= 19.5
    # et rum ved enheden, der ikke er med i planen (eller rummet selv), giver ingen regel: rummet måles som før
    lone = make_air_plan(hs, [replace(room, via="Gangen")], e_min=0.2, e_max=0.8)
    assert lone.problems and lone.problems[0]["rum"] == "Værelse"
    # temperaturen nu, set fra varmepumpen (stigen og »hold i rød« bruger den)
    assert round(seen_now(replace(room, via="Gangen"), [unit, room]), 2) == 19.6 and seen_now(room, [unit, room]) == 18.0
    assert seen_now(replace(room, via="Gangen", t_now=19.8), [unit, room]) == 19.8  # rummet selv er varmere end luften − 1
    assert seen_now(replace(room, via="Gangen"), [room]) == 18.0  # rummet ved enheden er ikke med


def test_air_plan_uses_the_learned_need_at_the_unit() -> None:
    """0.78.0: et ventilationsrum, kilden skal varme for, kræver den luft ved enheden, der målt holder det på gulvet – time
    for time (``via_lift``: om natten må ventilationen kun køre langsomt, så luften skal være varmere). Luften ved enheden
    regnes, som føleren viser den: med kildens egen luft i de timer, den kører (``via_jet``). Og kan den ikke blive varmere
    (``via_cap``), lægger planen ikke varme, der ikke kan afleveres – den siger det."""
    from custom_components.varmemodel.planner import VIA_MET, make_air_plan, seen_now, via_lift_at, via_seen

    hs = hours(n=12, price=lambda i: 1.0 + 0.01 * i, t_out=lambda i: 4.0)
    unit = PlanRoom(name="Gangen", t_now=21.9, t_min=-99.0, heat_now=1.0, heat_delayed=0.0, cool_per_hk=0.01, margin=0.3)
    room = PlanRoom(name="Værelse", t_now=18.0, t_min=19.5, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.01, margin=0.3, t_max=22.5,
                    neighbours=[(0.05, 20.6, "Gangen", None)], via="Gangen")
    fixed = make_air_plan(hs, [unit, room], e_min=0.2, e_max=0.8)  # det faste tal: gulv + 1 °C
    # lært: 2,5 °C over gulvet de første 6 timer (dag), 4 °C derefter (nat, lav hastighed)
    lifts = [2.5] * 6 + [4.0] * 6
    learned = make_air_plan(hs, [unit, replace(room, via_lift=lifts)], e_min=0.2, e_max=0.8)
    assert learned.el_kwh > fixed.el_kwh and not learned.problems
    assert all(t >= 19.8 + 2.5 - 0.05 for t in learned.rooms["Gangen"][:6]) and all(t >= 19.8 + 4.0 - 0.05 for t in learned.rooms["Gangen"][6:])
    assert via_lift_at(replace(room, via_lift=lifts), 0) == 2.5 and via_lift_at(replace(room, via_lift=lifts), 30) == 4.0 and via_lift_at(room, 3) == 1.0
    # kildens egen luft løfter føleren ved enheden 1,5 °C, mens den kører: kravet er nået ved en lavere rumtemperatur
    jet = make_air_plan(hs, [unit, replace(room, via_lift=lifts, via_jet=1.5)], e_min=0.2, e_max=0.8)
    assert 0 < jet.el_kwh < learned.el_kwh and not jet.problems
    assert all(x["el_kw"] > 0 for x in jet.hours)  # kravet er kun nået, mens den kører – så den kører roligt videre
    assert max(jet.rooms["Gangen"]) < 22.6  # … og rummet ved enheden skal ikke være så varmt, som føleren skal vise
    # luften ved enheden kan højst blive 22,0 °C: planen holder den dér – varmer ikke forgæves videre – og siger det
    capd = make_air_plan(hs, [unit, replace(room, via_lift=lifts, via_cap=22.0)], e_min=0.2, e_max=0.8)
    assert 0 < capd.el_kwh < 0.6 * learned.el_kwh and max(capd.rooms["Gangen"]) < 22.4 and min(capd.rooms["Gangen"]) >= 21.95 and not capd.problems
    assert "Værelse forudsiges under gulvet: kræver op til 23,5 °C ved enheden, men luften dér kan højst blive 22,0 °C" in capd.reason.replace(".", ",")
    assert "ventilationens opgave" not in capd.reason
    # er der i forvejen varmere ved enheden end loftet, tæller varmen, som den er: der varmes ikke for værelset
    warm = make_air_plan(hs[:2], [replace(unit, t_now=22.6), replace(room, via_lift=lifts, via_cap=22.0)], e_min=0.2, e_max=0.8)
    assert warm.el_kwh == 0 and not warm.problems
    # loftet gælder føleren med kildens egen luft (22,4 °C, hvoraf 1,6 °C er dens egen luft): rummet ved enheden holdes på
    # ca. 20,8 °C med rolig drift – varmen lægges ikke tidligt for at blive »gemt« over loftet
    sat = make_air_plan(hs, [replace(unit, t_now=20.6), replace(room, via_lift=lifts, via_jet=1.6, via_cap=22.4)], e_min=0.2, e_max=0.8)
    assert 0 < sat.el_kwh < 0.75 * learned.el_kwh and max(sat.rooms["Gangen"]) < 21.3 and min(sat.rooms["Gangen"][2:]) >= 20.65 and not sat.problems
    assert "luften dér kan højst blive 22,4 °C (højeste setpunkt)" in sat.reason.replace(".", ",")
    # set fra varmepumpen nu: under kravet tæller luften minus kravet; på loftet mangler rummet intet
    assert via_seen(18.0, 21.0, 2.5, None) == 18.5 and via_seen(19.9, 21.0, 2.5, None) == 19.9 and via_seen(18.0, 22.0, 2.5, 22.0) == VIA_MET
    assert round(seen_now(replace(room, via_lift=lifts), [unit, room]), 2) == 19.4
    assert seen_now(replace(room, via_lift=lifts, via_cap=20.5), [unit, room]) == VIA_MET


def test_neighbour_coupling_can_vary_by_hour() -> None:
    """0.78.1: koblingen til en nabo kan gives time for time (femte led) – fx ventilationen, der kører hurtigt om dagen og
    langsomt om natten. Forudsigelsen bruger timens tal; uden femte led gælder det faste tal, som før."""
    from custom_components.varmemodel.planner import nb_k, simulate_rooms

    hs = hours(n=6, price=lambda i: 1.0, t_out=lambda i: 4.0)
    unit = PlanRoom(name="Gangen", t_now=22.0, t_min=-99.0, heat_now=0.0, heat_delayed=0.0, cool_per_hk=0.0, margin=0.3)
    base = dict(name="Værelse", t_now=18.0, t_min=19.5, heat_now=0.0, heat_delayed=0.0, cool_per_hk=0.0, margin=0.3)
    fixed = PlanRoom(**base, neighbours=[(0.10, 22.0, "Gangen", None)])
    vary = PlanRoom(**base, neighbours=[(0.10, 22.0, "Gangen", None, [0.10, 0.10, 0.10, 0.02, 0.02, 0.02])])
    q = [0.0] * 6
    a, b = simulate_rooms([unit, fixed], hs, q)["Værelse"], simulate_rooms([unit, vary], hs, q)["Værelse"]
    assert a[:3] == b[:3] and b[5] < a[5] - 0.2 and b[3] - b[2] < 0.3 * (a[3] - a[2])  # de sidste tre timer trækker en femtedel
    assert nb_k(vary.neighbours[0], 0) == 0.10 and nb_k(vary.neighbours[0], 4) == 0.02 and nb_k(vary.neighbours[0], 40) == 0.02
    assert nb_k(fixed.neighbours[0], 4) == 0.10 and nb_k((0.05, 20.0), 3) == 0.05


def test_preload_window_shows_red_with_quarters() -> None:
    """Rød med kvarterer: planen regner i hele timer (blokeret 9–17), men vinduet viser den røde periodes præcise start
    og slut (08:30–17:15), når de røde perioder kendes."""
    hs = hours(24, price=lambda i: 1.0 if i >= 18 else 2.0, t_out=lambda i: 3.0, blocked=lambda i: 9 <= i <= 16)
    room = PlanRoom(name="Stue", t_now=20.4, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)

    def lab(ts):
        return f"kl. {ts // 3600:02d}" + (f":{ts // 60 % 60:02d}" if ts % 3600 else "")

    p = make_plan(hs, M, [room], 20.0, preload=0.3, label=lab, red_spans=[(8 * 3600 + 1800, 17 * 3600 + 900), (20 * 3600, 21 * 3600)])
    w = p.preload
    # opvarmningen slutter, når det røde begynder (08:30) – ikke ved timens slut
    assert w and w["to"] == 8 * 3600 + 1800 and w["block_from"] == 8 * 3600 + 1800 and w["block_to"] == 17 * 3600 + 900
    assert "før blokeringen 08:30–17:15" in p.reason


def test_plan_problems_structured() -> None:
    """Rum under grænsen står også i en struktureret liste (til besked forud): laveste temperatur og tid, grænse, hvor meget
    under og første time under – samme rum som advarslerne."""
    hs = hours(24, t_out=lambda i: 8.0)
    mk = lambda n, t, hn, sh: PlanRoom(name=n, t_now=t, t_min=20.0, heat_now=hn, heat_delayed=0.0, cool_per_hk=0.003, margin=0.2,  # noqa: E731
                                       share=sh, t_close=None)
    p = make_plan(hs, M, [mk("Svag", 19.9, 0.015, None), mk("Stærk", 20.8, 0.04, None)], 20.0)
    assert p.problems and {x["rum"] for x in p.problems} == {w.split(":")[0] for w in p.warnings if "under planens grænse" in w}
    x = p.problems[0]
    assert x["under"] > 0 and x["temp"] < x["grænse"] and x["fra_ts"] <= x["ts"] and isinstance(x["blokeret"], bool)


def test_plan_input_dump_roundtrip_is_anonymous_and_replayable() -> None:
    """Planens input kan gemmes uden navne og tider og genkøres til samme plan – også med et ændret argument."""
    import json

    from custom_components.varmemodel.planner import plan_from_dump, plan_input_dump

    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=26.0, flow_slope=-0.6)
    hs = hours(20, t_out=lambda i: -3.0, blocked=lambda i: 6 <= i <= 15)
    for h in hs:
        h.ts += 1_795_000_000  # rigtige tidsstempler
    room = PlanRoom(name="Stuen hos familien", t_now=20.3, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2,
                    neighbours=[(0.01, 19.0)])
    kw = {"past_q": [0.0] * 6, "flow_margin": 0.0, "red_spans": [(hs[6].ts, hs[16].ts)], "comfort": 1.0}
    p = make_plan(hs, m, [room], 20.0, 0, **kw)
    d = json.loads(json.dumps(plan_input_dump(hs, m, [room], 20.0, max_pause=0, **kw)))
    txt = json.dumps(d)
    assert "familien" not in txt and "1795" not in txt and d["rooms"][0]["name"] == "rum_1" and d["hours"][6]["blocked"]
    q = plan_from_dump(d)
    assert (q.heat_kwh, q.deficit, q.flow_raise) == (p.heat_kwh, p.deficit, p.flow_raise)
    assert [x["heat_kw"] for x in q.hours] == [x["heat_kw"] for x in p.hours]
    assert q.rooms["rum_1"] == p.rooms["Stuen hos familien"]
    assert plan_from_dump(d, flow_raise_max=0).flow_raise == 0


def test_plan_raises_from_a_low_start_through_the_dead_zone() -> None:
    """Ligger grænsen langt under det fremløb, varmepumpens laveste ydelse alligevel giver (søgningen er lige startet lavt),
    ændrer de første grader intet i planen. De tæller ikke med i kravet – planen forvarmer stadig, når den må hæve nok."""
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=26.0, flow_slope=-0.6)
    hs = hours(20, t_out=lambda i: -3.0, blocked=lambda i: 6 <= i <= 15)
    room = PlanRoom(name="Rum A", t_now=20.3, t_min=20.0, heat_now=0.08, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)
    ref = make_plan(hs, m, [room], 20.0, flow_margin=0.0)  # hæver 2 °C fra den lærte linje
    low = make_plan(hs, m, [room], 20.0, flow_margin=-10.0, flow_raise_max=12)  # samme sted, startet 10 °C lavere
    assert ref.flow_raise == 2 and low.flow_raise == 12 and low.deficit <= 0.05
    assert [x["heat_kw"] for x in low.hours] == [x["heat_kw"] for x in ref.hours]
    # Må den ikke hæve nok til at komme ud af den døde zone, ændrer den intet
    assert make_plan(hs, m, [room], 20.0, flow_margin=-10.0, flow_raise_max=5).flow_raise == 0


def _lab(ts: int) -> str:
    return f"kl. {ts // 3600:02d}" + (f":{ts // 60 % 60:02d}" if ts % 3600 else "")


def _before_block(partial: bool, t_out: float = -8.0, price=lambda i: 2.0) -> list[PlanHour]:
    """Blokeret kl. 6–20; med ``partial`` er time 6 delvist fri (rødt først fra 06:30)."""
    out = hours(24, t_out=lambda i: t_out, blocked=lambda i: 6 <= i <= 20, price=price)
    if partial:
        out[6] = PlanHour(ts=6 * 3600, price=price(6), t_out=t_out, blocked=False, free=0.5)
    return out


def test_partial_hour_continues_the_run_up_to_the_block() -> None:
    """Blokeringen begynder midt i en time (de frie kvarterer først): planen bruger den frie halvdel som fortsættelse af
    timen før – halv mængde ved samme effekt og fremløb – i stedet for at stoppe en halv time for tidligt. Vinduet viser,
    at opvarmningen slutter, når det røde begynder."""
    room = PlanRoom(name="Stue", t_now=19.6, t_min=20.0, heat_now=0.02, heat_delayed=0.03, cool_per_hk=0.004, margin=0.2)
    spans = [(6 * 3600 + 1800, 21 * 3600)]
    old = make_plan(_before_block(False), M, [room], 20.0, past_q=[4.0] * 6, red_spans=spans, label=_lab)
    new = make_plan(_before_block(True), M, [room], 20.0, past_q=[4.0] * 6, red_spans=spans, label=_lab)
    assert old.hours[6]["heat_kw"] == 0 and old.hours[6]["blocked"]
    h5, h6 = new.hours[5], new.hours[6]
    assert h5["heat_kw"] == M.p_max and h6["heat_kw"] == M.p_max / 2 and not h6["blocked"] and h6["free"] == 0.5
    assert h6["flow"] == h5["flow"] and h6["cop"] == h5["cop"]  # samme effekt, mens der varmes
    assert abs(h6["cost"] - h5["cost"] / 2) < 0.02
    assert "free" not in h5
    assert [x["heat_kw"] for x in new.hours[:6]] == [x["heat_kw"] for x in old.hours[:6]] and new.heat_kwh >= old.heat_kwh + 2.9
    assert new.preload["to"] == 6 * 3600 + 1800 and "opvarmer kl. 00–06:30 før blokeringen 06:30–21" in new.reason
    # også uden de røde perioder kendes blokeringens start fra timens frie del
    bare = make_plan(_before_block(True), M, [room], 20.0, past_q=[4.0] * 6, label=_lab)
    assert bare.preload["to"] == bare.preload["block_from"] == 6 * 3600 + 1800
    assert new.rooms["Stue"][20] > old.rooms["Stue"][20] + 0.1  # varmere sidst i blokeringen


def test_partial_hour_is_never_used_alone() -> None:
    """Den frie del af en delvist fri time bruges kun sammen med nabotimen på den frie side – ellers ville varmepumpen
    starte for at blive stoppet af blokeringen kort efter. Gælder begge ender af en blokering og planens første time."""
    cheap = lambda *on: (lambda i: 0.5 if i in on else 2.0)  # noqa: E731
    # før blokeringen: time 6 er billigst, men time 5 er dyr og varmer ikke
    p = make_plan(_before_block(True, 8.0, lambda i: 0.5 if i == 6 else (5.0 if i == 5 else 2.0)), M, [], 20.5)
    assert p.hours[5]["heat_kw"] == 0 and p.hours[6]["heat_kw"] == 0 and abs(p.heat_kwh - p.demand_kwh) < 2.5
    # en ubrugt delvist fri time hører til blokeringen: opvarmningen før vises stadig (til timens start)
    p = make_plan(_before_block(True, 8.0, lambda i: 5.0 if i == 6 else (0.5 if i == 5 else 2.0)), M, [], 20.5,
                  red_spans=[(6 * 3600 + 1800, 21 * 3600)], label=_lab)
    assert p.hours[5]["heat_kw"] > 0 and p.hours[6]["heat_kw"] == 0
    assert p.preload["to"] == 6 * 3600 and p.preload["block_from"] == 6 * 3600 + 1800 and "–06 før blokeringen 06:30–21" in p.reason
    p = make_plan(_before_block(True, 8.0, cheap(5, 6)), M, [], 20.5)
    assert p.hours[5]["heat_kw"] > 0 and 0 < p.hours[6]["heat_kw"] <= M.p_max / 2

    # efter blokeringen: de frie kvarterer ligger sidst i time 21 og fortsætter ind i time 22
    def after(price) -> list[PlanHour]:
        out = hours(30, blocked=lambda i: 9 <= i <= 21, price=price)
        out[21] = PlanHour(ts=21 * 3600, price=price(21), t_out=3.0, blocked=False, free=0.5, free_end=True)
        return out

    p = make_plan(after(cheap(21, 22)), M, [], 20.5)
    assert p.hours[22]["heat_kw"] > 0 and 0 < p.hours[21]["heat_kw"] <= M.p_max / 2
    p = make_plan(after(lambda i: 0.5 if i == 21 else (6.0 if i == 22 else 2.0)), M, [], 20.5)
    assert p.hours[22]["heat_kw"] == 0 and p.hours[21]["heat_kw"] == 0

    # planens første time: kun når varmen kørte i timen før (målt varme)
    def first() -> list[PlanHour]:
        out = hours(24, blocked=lambda i: 1 <= i <= 8, price=cheap(0))
        out[0] = PlanHour(ts=0, price=0.5, t_out=3.0, blocked=False, free=0.5)
        return out

    assert make_plan(first(), M, [], 20.5, past_q=[0, 0, 0, 0, 3.0, 3.0]).hours[0]["heat_kw"] > 0
    assert make_plan(first(), M, [], 20.5, past_q=[3.0, 3.0, 0, 0, 0, 0]).hours[0]["heat_kw"] == 0
    assert make_plan(first(), M, [], 20.5).hours[0]["heat_kw"] == 0
    # … eller når styringen ved, om kilden kører lige nu (går forud for den målte varme)
    assert make_plan(first(), M, [], 20.5, running=True).hours[0]["heat_kw"] > 0
    assert make_plan(first(), M, [], 20.5, past_q=[0, 0, 0, 0, 3.0, 3.0], running=False).hours[0]["heat_kw"] == 0


def test_partial_hour_rules_hold_when_heat_is_trimmed() -> None:
    """Også når overskud skæres væk (varme rum) og pauser brydes: en delvist fri time har aldrig varme uden nabotimen, højst
    sin del af effekten og mindst sin del af den laveste ydelse."""
    for t_now in (19.8, 20.3, 20.8, 21.5):
        for k, price in enumerate((lambda i: 2.0, lambda i: 1.0 + (i % 7) * 0.3, lambda i: 3.0 - (i % 5) * 0.4, lambda i: 0.5 if i == 6 else 2.0)):
            for t_out in (-6.0, 2.0, 9.0):
                room = PlanRoom(name="Stue", t_now=t_now, t_min=20.0, heat_now=0.05, heat_delayed=0.05, cool_per_hk=0.006, margin=0.2)
                p = make_plan(_before_block(True, t_out, price), M, [room], 20.5, max_pause=3 if k % 2 else 0)
                h5, h6 = p.hours[5]["heat_kw"], p.hours[6]["heat_kw"]
                assert h6 == 0 or (h5 > 0 and M.p_min / 2 - 1e-9 <= h6 <= M.p_max / 2 + 1e-9), (t_now, k, t_out, h5, h6)
                assert all(x["heat_kw"] == 0 for x in p.hours if x["blocked"])


def test_plan_input_dump_keeps_partial_hours() -> None:
    """Diagnostikkens plan-input har de delvist frie timer med, så genkørslen giver samme plan."""
    from custom_components.varmemodel.planner import plan_from_dump, plan_input_dump

    hs = _before_block(True)
    room = PlanRoom(name="Stue", t_now=19.6, t_min=20.0, heat_now=0.02, heat_delayed=0.03, cool_per_hk=0.004, margin=0.2)
    d = plan_input_dump(hs, M, [room], 20.0, past_q=[4.0] * 6, max_pause=0)
    assert d["hours"][6]["free"] == 0.5 and d["hours"][6]["free_end"] is False and "free" not in d["hours"][5]
    a, b = make_plan(hs, M, [room], 20.0, past_q=[4.0] * 6), plan_from_dump(d)
    assert [x["heat_kw"] for x in a.hours] == [x["heat_kw"] for x in b.hours] and b.hours[6]["heat_kw"] == 3.0


def _fake_plans(rows: list[dict[str, tuple[float, float, int]]], costs: list[float] | None = None):
    """Planer med kendte mankoer: pr. plan {rum: (største manko, gradtimer, timer under)} – til at afprøve valget alene."""
    from custom_components.varmemodel.planner import Plan

    out = []
    for i, x in enumerate(rows):
        p = Plan(cost_kr=(costs[i] if costs else 40.0 + 4 * i), heat_kwh=30.0 + 2 * i, el_kwh=10.0 + i)
        p.problems = [{"rum": r, "ts": 21 * 3600, "temp": round(20.0 - u, 1), "grænse": 20.0, "under": u, "fra_ts": 0, "blokeret": False,
                       "gh": gh, "timer": n} for r, (u, gh, n) in x.items() if u > 0]
        p.deficit = max((u for u, _gh, _n in x.values()), default=0.0)
        out.append(p)
    return out


def test_priority_buys_a_share_of_what_can_be_gained() -> None:
    """Prioritet uden prisgrænser: for et rum, der ikke kan holde sin grænse gennem en blokering, køber økonomi intet,
    balance halvdelen og komfort det hele af det, et højere fremløb kan hente – målt som gennemsnitlig manko i de timer,
    rummet er under (dybde og varighed), og kun når det er mere end følernes 0,1 °C."""
    from custom_components.varmemodel.planner import raise_choices

    # Stue: 9 timer under; gennemsnitlig manko 0,28 → 0,18 → 0,11 → 0,09 → 0,07 → 0,06 (tal fra et rigtigt hus 25/11-2026)
    stue = [(0.38, 2.48, 9), (0.34, 1.65, 9), (0.33, 1.00, 9), (0.32, 0.83, 9), (0.31, 0.64, 9), (0.28, 0.51, 9)]
    # Gang: svag kreds – hævningerne flytter den næsten ikke (0,37 → 0,30 i snit over 7 timer er under 0,1 °C)
    gang = [(0.54, 2.58, 7), (0.54, 2.51, 7), (0.53, 2.40, 7), (0.53, 2.32, 7), (0.53, 2.15, 7), (0.52, 2.07, 7)]
    plans = _fake_plans([{"Stue": s, "Gang": g} for s, g in zip(stue, gang)])
    assert raise_choices(plans) == {"economy": 0, "balance": 1, "comfort": 3}
    # Gang alene: intet, følerne kan måle – ingen hævning på noget trin
    assert raise_choices(_fake_plans([{"Gang": g} for g in gang])) == {"economy": 0, "balance": 0, "comfort": 0}
    # Kun én hævning at vælge: komfort tager den, når den flytter rummet mere end opløsningen
    assert raise_choices(plans[:2])["comfort"] == 0 and raise_choices(plans[:3]) == {"economy": 0, "balance": 1, "comfort": 2}


def test_priority_always_saves_a_room_that_can_hold_its_limit() -> None:
    """Et rum, en hævning kan bringe helt op til grænsen, bringes derop på alle trin – også økonomi (grænsen er brugerens
    krav). Et andet rum, der ikke kan reddes, får derudover sin andel efter trinnet."""
    from custom_components.varmemodel.planner import raise_choices

    a = [(0.30, 0.9, 4), (0.12, 0.3, 4), (0.0, 0.0, 0), (0.0, 0.0, 0), (0.0, 0.0, 0)]  # holder fra +2 °C
    b = [(0.80, 6.4, 8), (0.75, 5.6, 8), (0.70, 4.8, 8), (0.60, 3.2, 8), (0.50, 1.6, 8)]  # kan ikke holde: 0,8 → 0,2 i snit
    assert raise_choices(_fake_plans([{"A": x} for x in a])) == {"economy": 2, "balance": 2, "comfort": 2}
    assert raise_choices(_fake_plans([{"A": x, "B": y} for x, y in zip(a, b)])) == {"economy": 2, "balance": 3, "comfort": 4}


def test_priority_never_picks_a_raise_that_makes_the_house_colder() -> None:
    """En hævning, der gør det værste rum koldere end uden hævning (planlæggerens støj), vælges aldrig – heller ikke når et
    andet rum vinder på den. De første ``free`` grader er almindelig drift op til loftet: dem bruger alle trin."""
    from custom_components.varmemodel.planner import raise_choices

    stue = [(0.50, 4.0, 8), (0.45, 3.2, 8), (0.40, 2.4, 8), (0.20, 0.8, 8)]
    kold = [(0.60, 1.2, 2), (0.60, 1.2, 2), (0.60, 1.2, 2), (0.75, 1.5, 2)]  # +3 °C gør det værste rum 0,15 °C koldere
    plans = _fake_plans([{"Stue": s, "Kold": k} for s, k in zip(stue, kold)])
    assert raise_choices(plans) == {"economy": 0, "balance": 1, "comfort": 2}
    # Loftet ligger 2 °C over planens udgangspunkt (søgningen står lavt): også økonomi går derop, når det hjælper
    assert raise_choices(plans, free=2) == {"economy": 2, "balance": 2, "comfort": 2}
    assert raise_choices(plans, free=1) == {"economy": 1, "balance": 1, "comfort": 2}


def test_priority_in_the_plan() -> None:
    """Hele planen: rummet kan ikke holde sin grænse gennem 14 timers blokering uanset fremløb. Økonomi lader fremløbet stå,
    balance og komfort hæver – komfort mindst lige så meget som balance – og de tre valg står i planen med pris og virkning."""
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=30.0, flow_slope=-0.3)
    hs = hours(26, price=lambda i: 2.0, t_out=lambda i: 0.0, blocked=lambda i: 9 <= i <= 22)
    room = PlanRoom(name="Rum A", t_now=19.6, t_min=20.0, heat_now=0.04, heat_delayed=0.04, cool_per_hk=0.0067, margin=0.2)
    kw = {"flow_margin": 0.0, "red_allowance": 1.0, "flow_raise_max": 10}
    eco, bal, com = (make_plan(hs, m, [room], 20.5, priority=x, **kw) for x in ("economy", "balance", "comfort"))
    assert eco.flow_raise == 0 and 0 < bal.flow_raise <= com.flow_raise
    assert eco.cost_kr < bal.cost_kr <= com.cost_kr and eco.heat_kwh < com.heat_kwh
    assert [c["trin"] for c in com.choices] == ["economy", "balance", "comfort"]
    assert [c["hævet"] for c in com.choices] == [0, int(bal.flow_raise), int(com.flow_raise)] and com.choices == eco.choices
    assert com.choices[0]["kr"] == eco.cost_kr and com.choices[2]["kr"] == com.cost_kr and com.choices[0]["rum"] == "Rum A"
    assert com.choices[2]["timer"] <= com.choices[0]["timer"] and com.choices[2]["snit"] < com.choices[1]["snit"] <= com.choices[0]["snit"]
    assert "det hjælper (Rum A i snit 0." in com.reason
    assert f"fremløbsgrænsen hævet {com.flow_raise:.0f} °C (komfort, +" in com.reason and "fremløbsgrænsen hævet" not in eco.reason
    # Uden trin (ældre kald) vælges som økonomi; holder rummene, er der intet at vælge imellem
    assert make_plan(hs, m, [room], 20.5, **kw).flow_raise == 0
    warm = PlanRoom(name="Rum A", t_now=21.5, t_min=19.0, heat_now=0.04, heat_delayed=0.04, cool_per_hk=0.0067, margin=0.2)
    assert make_plan(hs, m, [warm], 20.5, priority="comfort", **kw).choices == []


def test_hot_water_takes_its_share_of_the_hour() -> None:
    """Varmt vand i en time (``busy``): timen rummer tilsvarende mindre rumvarme – ved samme effekt, i kortere tid – og
    varmen, der mangler, lægges i andre timer. Uden ``busy`` er planen uændret."""
    hs = hours(n=12, price=lambda i: 1.0 if i == 2 else 3.0, t_out=lambda i: -6.0, blocked=lambda i: i >= 6)
    base = make_plan(hs, M, [], 20.5)
    assert base.hours[2]["heat_kw"] > 0.7 * M.p_max  # den billige time bruges fuldt
    half = make_plan(hs, M, [], 20.5, busy=[0.5 if i == 2 else 0.0 for i in range(12)])
    h2 = half.hours[2]
    assert h2["heat_kw"] <= 0.5 * M.p_max + 1e-6 and h2["dhw"] == 0.5
    # effekten, mens der varmes, er den samme som før – det er tiden, der er kortere
    assert h2["heat_kw"] > 0 and abs(half.heat_kwh - base.heat_kwh) < 1.0
    assert sum(x["heat_kw"] for i, x in enumerate(half.hours) if i != 2) > sum(x["heat_kw"] for i, x in enumerate(base.hours) if i != 2)
    assert "dhw" not in base.hours[2] and all("dhw" not in x for i, x in enumerate(half.hours) if i != 2)
    same = make_plan(hs, M, [], 20.5, busy=[0.0] * 12)
    assert [x["heat_kw"] for x in same.hours] == [x["heat_kw"] for x in base.hours]


def test_frost_price_makes_cold_hours_hold_less_and_cost_more() -> None:
    """Rimens pris: i rimvejr får huset mindre af den målte varme (afrimningerne tager varme fra gulvvandet). Timen rummer
    tilsvarende mindre og koster mere pr. kWh, huset får; i mildt vejr omvendt. Uden lærte tal er planen uændret."""
    from dataclasses import replace

    from custom_components.varmemodel.planner import frost_factor

    m = replace(M, frost=((-1.0, 0.94), (1.5, 1.0), (8.0, 1.04)))
    assert frost_factor(M, -5.0) == 1.0 and frost_factor(m, -5.0) == 0.94 and frost_factor(m, 20.0) == 1.04
    assert abs(frost_factor(m, 0.25) - 0.97) < 1e-9 and frost_factor(m, 1.5) == 1.0
    hs = hours(n=12, t_out=lambda i: -1.0, blocked=lambda i: i >= 4)  # få frie timer i frost: der køres fuldt
    base, frost = make_plan(hs, M, [], 20.5), make_plan(hs, m, [], 20.5)
    full = [i for i, x in enumerate(base.hours) if x["heat_kw"] >= M.p_max - 1e-6]
    assert full and all(abs(frost.hours[i]["heat_kw"] - M.p_max * 0.94) < 0.06 for i in full)  # timen rummer 6 % mindre
    assert all(x["frost"] == 0.94 for x in frost.hours if x["heat_kw"]) and all("frost" not in x for x in base.hours)
    # samme varme til huset koster mere el
    i = full[0]
    assert frost.hours[i]["cop"] < base.hours[i]["cop"] * 0.95 and frost.hours[i]["cost"] / frost.hours[i]["heat_kw"] > base.hours[i]["cost"] / base.hours[i]["heat_kw"] * 1.05
    # mildt vejr: timen giver mere end gennemsnittet
    mild = make_plan(hours(n=12, t_out=lambda i: 8.0), m, [], 20.5)
    ref = make_plan(hours(n=12, t_out=lambda i: 8.0), M, [], 20.5)
    on = next(i for i, x in enumerate(ref.hours) if x["heat_kw"])
    assert mild.hours[on]["cop"] > ref.hours[on]["cop"] * 1.03 and mild.el_kwh <= ref.el_kwh and mild.hours[on]["frost"] == 1.04


def test_economy_with_its_own_calm_power_shows_next_to_the_others() -> None:
    """Økonomi regnes med varmepumpens rolige effekt som loft, balance og komfort med den fulde: de tre rækker hentes fra hver
    sin plan. Økonomi giver mindre varme pr. time, så rummet er længere under grænsen – for færre penge."""
    from dataclasses import replace

    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, emission_kw_k=0.283, flow_c0=30.0, flow_slope=-0.3)
    hs = hours(26, price=lambda i: 2.0, t_out=lambda i: 0.0, blocked=lambda i: 9 <= i <= 22)
    room = PlanRoom(name="Rum A", t_now=19.6, t_min=20.0, heat_now=0.04, heat_delayed=0.04, cool_per_hk=0.0067, margin=0.2)
    kw = {"flow_margin": 0.0, "red_allowance": 1.0, "flow_raise_max": 10}
    full = make_plan(hs, m, [room], 20.5, priority="balance", **kw)
    eco = make_plan(hs, replace(m, p_max=2.5), [room], 20.5, priority="economy", **kw)
    rows = merge_choices(eco, full)
    assert [r["trin"] for r in rows] == ["economy", "balance", "comfort"] and all(r["rum"] == "Rum A" for r in rows)
    assert rows[1] == full.choices[1] and rows[2] == full.choices[2]
    assert rows[0]["kr"] == eco.cost_kr and rows[0]["kwh"] == eco.heat_kwh <= full.choices[0]["kwh"]
    assert rows[0]["snit"] >= rows[1]["snit"]  # økonomi er mindst lige så langt under grænsen som balance
    # Holder rummene i begge planer, og koster de det samme: intet at vælge imellem
    warm = PlanRoom(name="Rum A", t_now=22.5, t_min=19.0, heat_now=0.04, heat_delayed=0.04, cool_per_hk=0.0067, margin=0.2)
    free = hours(6, price=lambda i: 2.0, t_out=lambda i: 12.0)
    a, b = make_plan(free, replace(m, p_max=2.5), [warm], 20.5, priority="economy", **kw), make_plan(free, m, [warm], 20.5, priority="balance", **kw)
    if abs(a.cost_kr - b.cost_kr) < 0.05:
        assert merge_choices(a, b) == []
    # Kun loftet på effekten giver en forskel (ingen hævning hjælper): rækkerne laves af planerne selv
    cold = PlanRoom(name="Rum B", t_now=19.0, t_min=20.0, heat_now=0.04, heat_delayed=0.04, cool_per_hk=0.0067, margin=0.2)
    hs2 = hours(8, price=lambda i: 2.0, t_out=lambda i: 0.0)
    e2 = make_plan(hs2, replace(m, p_max=2.2), [cold], 20.5, priority="economy", flow_margin=20.0, flow_raise_max=0)
    f2 = make_plan(hs2, m, [cold], 20.5, priority="balance", flow_margin=20.0, flow_raise_max=0)
    rows = merge_choices(e2, f2)
    assert rows and rows[0]["kwh"] == e2.heat_kwh and rows[1]["kwh"] == f2.heat_kwh == rows[2]["kwh"] and rows[0]["rum"] == "Rum B"
    assert rows[0]["hævet"] == 0 and rows[0]["timer"] >= rows[1]["timer"]


def test_compare_even_prices_the_same_heat_three_ways() -> None:
    """Oversigten: samme varme som Varmemodel leverede, lagt jævnt over døgnet og jævnt uden for kl. 17–21. Varme i de billige
    nattetimer er billigere end jævnt, pausen sparer de dyre aftentimer, og under varmepumpens laveste effekt regnes der med den
    effekts COP (den kører i ryk)."""
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=3, cop=(4.5, 0.17, -0.07, 0.0), emission_kw_k=0.29)
    price = lambda h: 4.0 if 17 <= h < 21 else 3.0 if 6 <= h < 17 or h >= 21 else 1.5  # noqa: E731
    night = [(h, 5.0 if h < 6 else 0.0, 0.0, price(h)) for h in range(24)]  # 30 kWh varme lagt i de seks billige timer
    c = compare_even(night, m, 20.5)
    assert c["timer"] == 24 and c["varme_kwh"] == 30.0 and c["pause"] == [17, 21]
    cop_min = 4.5 - 0.07 * 31.0  # fremløbet for 3 kW: 20,5 + 3 ÷ 0,29 = 30,8 → 31,0 °C
    assert abs(c["jævn_el_kwh"] - 30.0 / cop_min) < 0.02 and abs(c["pause_el_kwh"] - c["jævn_el_kwh"]) < 0.02
    assert c["model_el_kwh"] > c["jævn_el_kwh"]  # 5 kW kræver højere fremløb end 1,25 kW (regnet som 3 kW)
    assert c["model_kr"] < c["pause_kr"] < c["jævn_kr"]  # nattetimerne er billigst, pausen sparer aftenens tarif
    assert abs(c["jævn_kr"] - sum(1.25 / cop_min * price(h) for h in range(24))) < 0.05
    assert abs(c["pause_kr"] - sum(1.5 / cop_min * price(h) for h in range(24) if not 17 <= h < 21)) < 0.05
    # rimvejr: timen giver mindre, end der måles – jævn drift bliver tilsvarende dyrere
    from dataclasses import replace
    f = compare_even(night, replace(m, frost=((0.0, 0.9), (6.0, 1.0))), 20.5)
    assert abs(f["jævn_el_kwh"] - c["jævn_el_kwh"] / 0.9) < 0.02
    assert compare_even([], m, 20.5) is None and compare_even([(18, 3.0, 0.0, 2.0)], m, 20.5) is None  # kun timer i pausen
    assert compare_even([(3, 0.0, 0.0, 2.0)], m, 20.5) is None  # ingen varme


def test_wind_loss_raises_demand_and_cooling() -> None:
    """Vind (0.40.0): timens varmetabsfaktor ganges på husets behov og rummenes afkøling mod ude; planens timer viser vind
    og faktor, og en dump/genkørsel bevarer dem."""
    from custom_components.varmemodel.planner import plan_from_dump, plan_input_dump, simulate_rooms

    p0 = make_plan(hours(), M, [], 20.5)
    hw = hours()
    for h in hw[:12]:
        h.loss, h.wind = 1.2, 11.0
    p1 = make_plan(hw, M, [], 20.5)
    assert abs((p1.demand_kwh - p0.demand_kwh) - 12 * 0.2 * 90 * (20.5 - 3.0) / 1000) < 0.02
    assert p1.hours[0]["loss"] == 1.2 and p1.hours[0]["wind"] == 11.0 and "loss" not in p1.hours[12]
    assert "loss" not in p0.hours[0] and "wind" not in p0.hours[0]
    r = PlanRoom(name="a", t_now=20.0, t_min=18.0, heat_now=0.1, heat_delayed=0.1, cool_per_hk=0.01)
    calm = simulate_rooms([r], hours(6), [0.0] * 6)["a"][-1]
    hw6 = hours(6)
    for h in hw6:
        h.loss = 1.5
    windy = simulate_rooms([r], hw6, [0.0] * 6)["a"][-1]
    assert windy < calm
    d = plan_input_dump(hw, M, [], 20.5)
    assert d["hours"][0]["loss"] == 1.2 and "loss" not in d["hours"][12]
    assert plan_from_dump(d).demand_kwh == p1.demand_kwh


def test_sun_in_rooms_and_house_demand() -> None:
    """Sol (0.41.0): rummets sol-led giver varme i solrige timer (gennemsnittet, når timen ikke har sol i udsigten), og husets
    gratis varme fra solen i forhold til normalen trækkes fra behovet – overskyet (under 0) lægger til."""
    from custom_components.varmemodel.planner import plan_from_dump, plan_input_dump, simulate_rooms

    r = PlanRoom(name="a", t_now=20.0, t_min=18.0, heat_now=0.1, heat_delayed=0.1, cool_per_hk=0.01, sun_per_h=0.2, sun_mean=0.1)
    hs = hours(6)
    base = simulate_rooms([r], hs, [0.0] * 6)["a"][-1]  # ingen sol i udsigten: gennemsnittet
    for h in hs:
        h.sun = 1.0
    sunny = simulate_rooms([r], hs, [0.0] * 6)["a"][-1]
    for h in hs:
        h.sun = 0.0
    dull = simulate_rooms([r], hs, [0.0] * 6)["a"][-1]
    assert dull < base < sunny and abs((sunny - dull) - 6 * 0.2) < 0.05
    p0 = make_plan(hours(), M, [], 20.5)
    hw = hours()
    for h in hw[:6]:
        h.sun, h.sun_kw = 1.0, 0.5
    for h in hw[6:12]:
        h.sun, h.sun_kw = 0.0, -0.2
    p1 = make_plan(hw, M, [], 20.5)
    assert abs((p0.demand_kwh - p1.demand_kwh) - (6 * 0.5 - 6 * 0.2)) < 0.02
    assert p1.hours[0]["sun"] == 1.0 and p1.hours[0]["sun_kw"] == 0.5 and p1.hours[6]["sun_kw"] == -0.2 and "sun" not in p0.hours[0]
    d = plan_input_dump(hw, M, [], 20.5)
    assert d["hours"][0]["sun_kw"] == 0.5 and plan_from_dump(d).demand_kwh == p1.demand_kwh


def test_air_unit_running_term_in_rooms() -> None:
    """Kører-leddet (0.43.0): et rum med run_per_h får den varme i de timer, kilden kører (ud over pr. kWh), ikke i pauser."""
    from custom_components.varmemodel.planner import simulate_rooms

    r = PlanRoom(name="a", t_now=20.0, t_min=18.0, heat_now=0.2, heat_delayed=0.0, cool_per_hk=0.0, run_per_h=0.15)
    hs = hours(4)
    on = simulate_rooms([r], hs, [0.4, 0.4, 0.0, 0.0])["a"]
    assert abs(on[1] - (20.0 + 2 * (0.2 * 0.4 + 0.15))) < 1e-9 and on[3] == on[1]
    half = simulate_rooms([r], hs[:1], [0.075])["a"][0]  # halvdelen af AIR_RUN_KWH: halvt kører-led
    assert abs(half - (20.0 + 0.2 * 0.075 + 0.075)) < 1e-9


def test_room_wind_in_simulation() -> None:
    """Rummets egen vind (0.43.0): blæsende timer køler mere end snitvinden, stille timer mindre; husets fælles vindfaktor
    (loss) bruges ikke for et rum med sit eget vindled – kun for de andre."""
    from custom_components.varmemodel.planner import simulate_rooms

    base = dict(name="a", t_now=20.0, t_min=18.0, heat_now=0.0, heat_delayed=0.0, cool_per_hk=0.02)
    r = PlanRoom(**base, wind_k=0.002, wind_mean=4.0)
    plain = PlanRoom(**{**base, "name": "b"})
    hs = hours(3)
    for h in hs:
        h.wind, h.loss = 9.0, 1.2
    out = simulate_rooms([r, plain], hs, [0.0] * 3)
    t_mean = simulate_rooms([PlanRoom(**base, wind_k=0.002, wind_mean=4.0)], hours(3), [0.0] * 3)["a"][-1]  # ingen vind: snittet
    assert out["a"][-1] < t_mean  # 9 m/s køler mere end snitvinden
    x = 20.0
    for _ in range(3):
        x = x + (0.02 + 0.002 * 5) * (3.0 - x)
    assert abs(out["a"][-1] - round(x, 2)) < 0.011  # loss 1,2 er ikke brugt for rummet med eget vindled
    y = 20.0
    for _ in range(3):
        y = y + 0.02 * 1.2 * (3.0 - y)
    assert abs(out["b"][-1] - round(y, 2)) < 0.011  # rummet uden: husets faktor


def test_neighbour_room_follows_its_own_forecast() -> None:
    """Et rum ved siden af en luft-luft-pumpe: når pumpen står (blokering), falder gangen – og rummet ved siden af følger
    med. Før stod naboen stille på temperaturen nu i hele perioden, så rummet blev regnet alt for varmt (0.45.0)."""
    hs = hours(8, t_out=lambda i: 0.0)
    gang = PlanRoom(name="Gang", t_now=23.0, t_min=-99.0, heat_now=0.8, heat_delayed=0.0, cool_per_hk=0.03)
    q = [0.0] * 8  # pumpen står i alle otte timer

    def room(nb):
        return PlanRoom(name="Værelse", t_now=20.5, t_min=19.5, heat_now=0.2, heat_delayed=0.0, cool_per_hk=0.02, neighbours=[nb])

    frozen = simulate_rooms([gang, room((0.15, 23.0))], hs, q)["Værelse"]
    coupled = simulate_rooms([gang, room((0.15, 23.0, "Gang"))], hs, q)
    # gangen falder ca. 0,6 °C i timen; det koblede værelse ender mere end 1 °C under det med den frosne nabo
    assert coupled["Gang"][-1] < 19.5 and frozen[-1] - coupled["Værelse"][-1] > 1.0
    # rækkefølgen af rummene er ligegyldig: naboen læses fra timens begyndelse
    swapped = simulate_rooms([room((0.15, 23.0, "Gang")), gang], hs, q)
    assert swapped["Værelse"] == coupled["Værelse"] and swapped["Gang"] == coupled["Gang"]
    # en nabo uden for simuleringen: dens egen forudsigelse bruges (slutningen af timen før), ellers temperaturen nu
    series = coupled["Gang"]
    alone = simulate_rooms([room((0.15, 23.0, "Gang", series))], hs, q)["Værelse"]
    assert alone == coupled["Værelse"]
    assert simulate_rooms([room((0.15, 23.0, "Gang"))], hs, q)["Værelse"] == frozen  # navn uden rum og uden forudsigelse: fast
    short = simulate_rooms([room((0.15, 23.0, None, series[:3]))], hs, q)["Værelse"]
    assert short[:4] == coupled["Værelse"][:4] and short[-1] > coupled["Værelse"][-1]  # efter forudsigelsens slutning: dens sidste værdi


def test_neighbour_pull_is_bounded() -> None:
    """Meget store naboled skaleres, så ét timeskridt ikke svinger over (Σk højst NB_MAX_PULL)."""
    hs = hours(6, t_out=lambda i: 10.0)
    a = PlanRoom(name="A", t_now=10.0, t_min=-99.0, heat_now=0.0, heat_delayed=0.0, cool_per_hk=0.0, neighbours=[(0.9, 30.0, "B")])
    b = PlanRoom(name="B", t_now=30.0, t_min=-99.0, heat_now=0.0, heat_delayed=0.0, cool_per_hk=0.0, neighbours=[(0.9, 10.0, "A")])
    out = simulate_rooms([a, b], hs, [0.0] * 6)
    assert NB_MAX_PULL == 0.5
    # første time: præcis halvvejs hver (0,5 × 20), derefter står de stille ved 20 – ingen pendling
    assert out["A"][0] == 20.0 and out["B"][0] == 20.0 and out["A"][-1] == 20.0 and out["B"][-1] == 20.0


def test_air_plan_holds_rooms_in_blocked_hours_on_balance() -> None:
    """Balance og komfort må varme i blokerede timer, når et rum ellers kom mere end »røde timer«-tallet under gulvet
    (0.46.0). På økonomi (ingen ``hold_hours``) varmes der aldrig i blokerede timer – rummet falder, og planen melder det."""
    hs = hours(9, t_out=lambda i: -5.0, blocked=lambda i: i >= 1)  # blokeret fra næste time og perioden ud
    room = PlanRoom(name="Værelse", t_now=19.6, t_min=19.5, heat_now=1.0, heat_delayed=0.0, cool_per_hk=0.02, margin=0.1)
    eco = make_air_plan(hs, [room], e_min=0.3, e_max=1.0, red_allowance=1.0)
    assert all(h["heat_kw"] == 0 for h in eco.hours if h["blocked"]) and min(eco.rooms["Værelse"]) < 18.5 - 0.05 and eco.problems
    hold = {h.ts for h in hs if h.blocked}
    bal = make_air_plan(hs, [room], e_min=0.3, e_max=1.0, red_allowance=1.0, hold_hours=hold)
    held = [h for h in bal.hours if h["hold"]]
    # kun det nødvendige i blokeringen: rummet holdes ved grænsen (gulv − 1,0), ikke ved gulvet
    assert held and all(h["blocked"] and h["heat_kw"] > 0 for h in held) and not bal.problems
    assert min(bal.rooms["Værelse"]) >= 18.5 - 0.05 and min(bal.rooms["Værelse"]) < 19.0
    assert "blokerede timer" in bal.reason and bal.el_kwh > eco.el_kwh
    # en time over prisloftet er ikke med i ``hold_hours``: dér varmes der ikke, heller ikke på balance
    part = make_air_plan(hs, [room], e_min=0.3, e_max=1.0, red_allowance=1.0, hold_hours=hold - {hs[5].ts})
    assert next(h for h in part.hours if h["ts"] == hs[5].ts)["heat_kw"] == 0


def test_build_hours_estimates_missing_prices_from_the_day_before() -> None:
    """Horisonten om formiddagen (0.47.0): når priserne slutter ved midnat, anslås de næste timer op til et døgn frem med
    samme time dagen før – og blokeringen med den – så planen ser hen over midnat. Timerne er mærket ``est``."""
    from custom_components.varmemodel.inputs import build_hours

    day0 = 1_800_000_000 // 86400 * 86400
    prices = {day0 + k * 3600: 1.0 + k / 10 for k in range(24)}
    blocks = {day0 + 18 * 3600: True}
    h0 = day0 + 8 * 3600
    hours, safety = build_hours(h0, prices, {}, blocks, 5.0, 48)
    assert not safety and len(hours) == 24 and hours[-1].ts == h0 + 23 * 3600
    known = [h for h in hours if not h.est]
    est = [h for h in hours if h.est]
    assert len(known) == 16 and len(est) == 8 and est[0].ts == day0 + 24 * 3600 and est[0].price == 1.0
    # i morgen kl. 18 er uden for de 24 timer; i dag kl. 18 er blokeret og kendt
    assert hours[10].blocked and not hours[10].est
    # sent på dagen rækker de anslåede timer til næste formiddag, og blokeringen følger med
    hours, _ = build_hours(day0 + 20 * 3600, {**prices}, {}, {day0 + 7 * 3600: True}, 5.0, 48)
    assert len(hours) == 24 and any(h.est and h.blocked and h.ts == day0 + 31 * 3600 for h in hours)
    # uden anslag (est_hours=0) slutter planen ved midnat som før
    hours, _ = build_hours(h0, prices, {}, blocks, 5.0, 48, est_hours=0)
    assert len(hours) == 16


def test_floor_plan_holds_rooms_in_blocked_hours_on_balance() -> None:
    """0.48.0: luft-vands plan har samme hold-timer som luft-luft-planen: på balance og komfort lægges varme i blokerede
    timer, når et rum ellers kom mere end »røde timer«-tallet under gulvet – kun det nødvendige. På økonomi aldrig, og
    timer uden for ``hold_hours`` (fx over prisloftet) aldrig."""
    import time as _t

    hs = hours(12, t_out=lambda i: -8.0, blocked=lambda i: i >= 1)
    room = PlanRoom("Stue", t_now=20.1, t_min=20.0, heat_now=0.05, heat_delayed=0.05, cool_per_hk=0.01, margin=0.1)
    hold = [h.ts for h in hs if h.blocked]
    eco = make_plan(hs, M, [room], 20.5, red_allowance=1.0, hold_hours=hold)  # økonomi (standard)
    assert all(h["heat_kw"] == 0 for h in eco.hours if h["blocked"]) and min(eco.rooms["Stue"]) < 19.0 - 0.05
    t0 = _t.perf_counter()
    bal = make_plan(hs, M, [room], 20.5, red_allowance=1.0, hold_hours=hold, priority="balance")
    assert _t.perf_counter() - t0 < 2.0
    held = [h for h in bal.hours if h.get("hold")]
    assert held and all(h["blocked"] and h["heat_kw"] >= M.p_min - 1e-9 for h in held)
    assert min(bal.rooms["Stue"]) >= 19.0 - 0.05 - 1e-6 and min(bal.rooms["Stue"]) < 19.6  # ved grænsen, ikke ved gulvet
    assert "blokerede timer" in bal.reason and bal.cost_kr > eco.cost_kr and not bal.problems
    none = make_plan(hs, M, [room], 20.5, red_allowance=1.0, hold_hours=[], priority="balance")
    assert all(h["heat_kw"] == 0 for h in none.hours if h["blocked"])


def _closed_floor_case(bad_now: float, shares: bool = True, **kw):
    """2/12-2026 kl. 14: rummene med telestat står over lukketemperaturen (gulv + bånd), kun badet (altid åbent, lille andel)
    kan tage varme – og en lang blokering venter. Varmepumpens laveste effekt 2,65 kW."""
    m = SourceModel(heat_loss_w_k=76, gains_w=0, p_max=3.2, p_min=2.65, emission_kw_k=0.3, flow_c0=35.3, flow_slope=-0.12)
    hs = hours(14, t_out=lambda i: 5.0, blocked=lambda i: 1 <= i <= 9)
    mk = lambda n, t, sh, tc: PlanRoom(name=n, t_now=t, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.006,  # noqa: E731
                                       margin=0.2, share=sh if shares else None, t_close=tc if shares else None)
    rooms = [mk("Stue", 21.3, 0.45, 21.0), mk("Gang", 21.4, 0.40, 21.0), mk("Bad", bad_now, 0.15, None)]
    return make_plan(hs, m, rooms, 20.0, flow_margin=0.0, **kw)


def test_no_heat_when_only_a_small_open_loop_could_take_it() -> None:
    """0.60.0 (brugeren 2/12-2026: »at køre varmepumpen for et rum som allerede er over måltemp virker som fråds«): kan de åbne
    kredse ikke tage varmepumpens laveste effekt, og er intet rum under sit krav, varmes der ikke i timen – heller ikke som
    forvarmning. Uden målte andele (ingen viden om kredsene) varmes der som før."""
    p = _closed_floor_case(20.4)
    assert p.hours[0]["heat_kw"] == 0 and p.hours[0].get("lukket")
    assert "venter" in p.reason and "lukketemperatur" in p.reason
    assert _closed_floor_case(20.4, shares=False).hours[0]["heat_kw"] > 0  # samme situation uden kredsviden: varmer som før


def test_single_room_under_does_not_start_the_heat_pump() -> None:
    """0.61.0 (brugeren 2/12-2026: »bedre at acceptere, hvis et enkelt rum er under, og af økonomihensyn lukke for
    varmeproduktion«): badet under gulvet starter ikke varmepumpen, når kun dets kreds er åben – planen siger, at det
    accepteres. Åbner en stor kreds (stuen under lukketemperaturen), varmes der igen."""
    p = _closed_floor_case(19.8)
    assert p.hours[0]["heat_kw"] == 0 and p.hours[0].get("lukket")
    assert "Bad går under gulvet imens" in p.reason
    m = SourceModel(heat_loss_w_k=76, gains_w=0, p_max=3.2, p_min=2.65, emission_kw_k=0.3, flow_c0=35.3, flow_slope=-0.12)
    hs = hours(14, t_out=lambda i: 5.0, blocked=lambda i: 1 <= i <= 9)
    mk = lambda n, t, sh, tc: PlanRoom(name=n, t_now=t, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.006,  # noqa: E731
                                       margin=0.2, share=sh, t_close=tc)
    p = make_plan(hs, m, [mk("Stue", 20.3, 0.45, 21.0), mk("Gang", 21.4, 0.40, 21.0), mk("Bad", 19.8, 0.15, None)], 20.0, flow_margin=0.0)
    assert p.hours[0]["heat_kw"] > 0 and not p.hours[0].get("lukket")


def test_im_cold_overrides_the_closed_floor_rule() -> None:
    """0.67.0 (brugeren 6/12-2026: »jeg fryser« startede ikke varmepumpen): »jeg fryser« er en manuel tilsidesættelse – i dens
    timer flytter lukketemperaturen med målet, og reglen om for få åbne kredse gælder ikke. Efter timerne gælder den igen."""
    p = _closed_floor_case(20.4, boost=1.0, boost_hours=3)
    assert p.hours[0]["heat_kw"] > 0 and not p.hours[0].get("lukket")
    assert _closed_floor_case(20.4).hours[0]["heat_kw"] == 0  # uden »jeg fryser« som før


def _open_house_case(stue: float = 20.4, gang: float = 20.5, bad: float = 20.3, **kw):
    """6/12-2026: telestaterne er taget af de store kredse – Stue, Gang og Bad er altid åbne (56 % af gulvet efter
    kredsstørrelse, 68 % af varmen i gennemsnit). De tre små rum med telestat står over det, termostaten står på
    (gulv + bånd + 0,5), så deres kredse er lukket. Seks billige timer, en blokering og derefter dyre timer."""
    m = SourceModel(heat_loss_w_k=100, gains_w=100, p_max=3.7, p_min=3.15, cop=(5.2, 0.175, -0.09, 0.0), emission_kw_k=0.33,
                    flow_c0=35.3, flow_slope=-0.12)
    hs = hours(20, price=lambda i: 2.5 if i < 6 else 4.0, t_out=lambda i: 4.0, blocked=lambda i: 6 <= i < 12)
    mk = lambda n, t, fl, sh, w, tele: PlanRoom(name=n, t_now=t, t_min=fl, heat_now=0.02, heat_delayed=0.03,  # noqa: E731
                                                 cool_per_hk=0.006, margin=0.2, share=sh, weight=w,
                                                 t_close=fl + 1.5 if tele else None, t_full=fl + 1.0)
    rooms = [mk("Stue", stue, 20.0, 0.44, 2.5, False), mk("Gang", gang, 20.0, 0.13, 0.75, False), mk("Bad", bad, 20.0, 0.11, 0.65, False),
             mk("Køkken", 22.2, 20.0, 0.14, 1.1, True), mk("Kontor", 21.0, 19.0, 0.13, 1.0, True), mk("Sov", 21.2, 19.0, 0.05, 1.0, True)]
    return make_plan(hs, m, rooms, 20.7, **{"flow_margin": -1.0, "flow_top": 40.0, **kw})


def test_open_part_of_the_floor_heats_in_the_cheap_hours() -> None:
    """0.68.0 (brugeren 6/12-2026: planen ventede til næste dag kl. 12 og lod stuen gå under gulvet, fordi tre små, varme rum
    stod lukket): den åbne del af gulvet kan godt tage varmepumpens laveste effekt – med varmere vand. Planen varmer i de
    billige timer, regner det højere fremløb og den lavere COP med i prisen, og rummene uden telestat holder gulvet."""
    p = _open_house_case()
    cheap, late = p.hours[:6], [x for x in p.hours[12:] if x["heat_kw"] > 0]
    assert all(x["heat_kw"] > 0 and not x.get("lukket") for x in cheap) and p.deficit == 0
    assert all(x["åben"] == 0.56 for x in cheap) and not any(x.get("åben") for x in late)  # efter blokeringen er hele gulvet åbent
    # samme effekt gennem 56 % af gulvet: varmere vand og lavere COP end gennem hele gulvet
    assert cheap[0]["heat_kw"] == late[0]["heat_kw"] and cheap[0]["flow"] > late[0]["flow"] + 3 and cheap[0]["cop"] < late[0]["cop"]
    assert "56 % af gulvet åbent" in p.reason and "regnet med i prisen" in p.reason
    assert min(p.rooms["Stue"]) >= 20.0 and min(p.rooms["Bad"]) >= 20.0


def test_open_part_waits_when_even_the_top_flow_cannot_carry_the_lowest_power() -> None:
    """Fysikken er grænsen: kan den åbne del ikke tage varmepumpens laveste effekt ved det højeste fremløb, den kan sættes
    til, får timen ingen varme (ellers kører den i korte ture) – og planen siger hvorfor."""
    p = _open_house_case(flow_top=34.0, flow_raise_max=0)
    assert all(x["heat_kw"] == 0 and x.get("lukket") for x in p.hours[:3])
    assert "kan ikke tage varmepumpens laveste effekt" in p.reason and "højeste fremløb" in p.reason


def test_all_priorities_heat_while_it_is_cheap() -> None:
    """0.80.0 (brugeren 7/12-2026: »Hvis ikke vi varmer huset imens det er billigt, så er det jo en absolut selvmodsigelse –
    den regel må ud«): kravet om, at en vis del af varmen skal gå til rum, der mangler den, er væk. Her er kun badet under
    gulvet, mens stue og gang er varme nok: alle tre trin varmer i de billige timer – ingen venter."""
    for x in ("economy", "balance", "comfort"):
        p = _open_house_case(stue=21.3, gang=21.4, bad=19.8, priority=x)
        assert p.hours[0]["heat_kw"] > 0 and not p.hours[0].get("lukket")
        assert "varme nok" not in p.reason and "accepteres" not in p.reason


def test_economy_is_never_dearer_than_comfort_for_warm_rooms() -> None:
    """Varme rum: der varmes, mens strømmen er billig, og økonomi ender ikke dyrere end komfort for de samme rum (0.79.0:
    økonomi køber ikke usikkerheden i de dyre timer)."""
    eco, bal, com = (_open_house_case(stue=21.3, gang=21.4, bad=21.2, priority=x) for x in ("economy", "balance", "comfort"))
    for p in (eco, bal):
        assert sum(1 for x in p.hours[:6] if x["heat_kw"] > 0) >= 5 and p.deficit == 0
        assert p.cost_kr <= com.cost_kr


def test_loops_share_the_heat_between_the_open_circuits() -> None:
    """Kredsene (0.68.0): varmen deles mellem de åbne kredse efter størrelse – samme regnskab som målingen af rummenes
    andele. Lukker nogle, får de åbne tilsvarende mere, og ingen varme forsvinder. Rummet, der altid er åbent, viser, hvor
    meget af gulvet der typisk er åbent (det gulv, den lærte afgivelse gælder for)."""
    mk = lambda n, sh, w, tc: PlanRoom(name=n, t_now=20.0, t_min=20.0, heat_now=0.1, heat_delayed=0.0, cool_per_hk=0.0,  # noqa: E731
                                       share=sh, weight=w, t_close=tc)
    rooms = [mk("A", 0.6, 2.0, None), mk("B", 0.25, 1.0, 21.0), mk("C", 0.15, 1.0, 21.0)]  # A altid åben: 0,6 ÷ 0,5 → typisk 5/6 åbent
    lp = Loops(rooms)
    assert round(lp.ref, 3) == 0.833
    part, rel, gain = lp.state({"A": 20.0, "B": 20.0, "C": 20.0})
    assert (part, rel) == (1.0, 1.0) and round(sum(lp.avg[k] * g for k, g in gain.items()), 9) == 1.0
    assert round(gain["A"], 3) == 0.833 and round(gain["C"], 3) == 1.667  # C er sjældent åben: får mere end sit snit, når den er
    part, rel, gain = lp.state({"A": 20.0, "B": 21.0, "C": 21.2})
    assert (part, round(rel, 2)) == (0.5, 0.6) and list(gain) == ["A"] and round(lp.avg["A"] * gain["A"], 9) == 1.0
    # uden vægte regnes kredsene lige så store som deres andele – og uden andele får alle deres faste del
    bare = Loops([replace(r, weight=None) for r in rooms])
    assert bare.ref == 1.0 and bare.state({"A": 20.0, "B": 21.0, "C": 21.2})[:2] == (0.6, 0.6)
    assert Loops([replace(r, share=None) for r in rooms]).state({}) == (1.0, 1.0, {})
    # i forudsigelsen: det altid åbne rum får hele varmen, når de andre står lukket
    hs = hours(1)
    both = simulate_rooms([mk("A", 0.5, None, None), mk("B", 0.5, None, 21.0)], hs, [3.0])
    shut = simulate_rooms([mk("A", 0.5, None, None), replace(mk("B", 0.5, None, 21.0), t_now=21.5)], hs, [3.0])
    assert (both["A"][0], both["B"][0]) == (20.3, 20.3) and (shut["A"][0], shut["B"][0]) == (20.6, 21.5)


def test_choices_come_from_each_priority_s_own_plan() -> None:
    """0.68.0: de tre trins rækker kommer fra planer regnet med hvert sit trin – komforten har sin egen (den varmer også for
    et enkelt rum, som de andre accepterer under gulvet)."""
    eco, bal, com = (_open_house_case(stue=21.3, gang=21.4, bad=19.8, priority=x) for x in ("economy", "balance", "comfort"))
    rows = merge_choices(eco, bal, com)
    assert [r["trin"] for r in rows] == ["economy", "balance", "comfort"] and {r["rum"] for r in rows} == {"Bad"}
    assert rows[2]["kr"] == com.cost_kr and rows[1]["kr"] == bal.cost_kr
    assert merge_choices(eco, bal)[2]["kr"] == bal.cost_kr  # uden egen plan: som før, fra den fulde plan


def test_room_bias_is_a_capped_moving_average() -> None:
    """0.61.0: rummets skævhed (målt − ventet over 6 timer) som glidende snit, én time ad gangen; én stor afvigelse (fx en
    udluftning) trækker højst 0,6 K."""
    b = 0.0
    for _ in range(40):
        b = bias_step(b, 0.27)
    assert 0.25 <= b <= 0.27
    assert bias_step(0.0, 3.0) == 0.06 and bias_step(0.0, -3.0) == -0.06


def test_room_bias_warms_the_forecast_and_fades_out() -> None:
    """Skævheden lægges til forudsigelsen og aftager over 24 timer: rummet bliver 0,27 K varmere over de første 6 timer
    (næsten hele rettelsen), og efter 24 timer lægges der intet mere til."""
    hs = hours(30, t_out=lambda i: 5.0)
    base = PlanRoom(name="Køkken", t_now=21.0, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.0)
    biased = PlanRoom(name="Køkken", t_now=21.0, t_min=20.0, heat_now=0.03, heat_delayed=0.02, cool_per_hk=0.0, bias_per_h=0.27 / 6)
    a, b = simulate_rooms([base], hs, [0.0] * 30)["Køkken"], simulate_rooms([biased], hs, [0.0] * 30)["Køkken"]
    assert 0.24 <= round(b[5] - a[5], 2) <= 0.27
    assert b[23] - a[23] == b[29] - a[29]  # aftaget til 0 efter 24 timer
    assert 0.5 <= round(b[29] - a[29], 2) <= 0.6  # i alt ca. halvdelen af 24 timers fuld rettelse


# ---------------------------------------------------------------- gulvet som lager, økonomi og effekt (0.70.0)
SLAB = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=2, cop=(4.6, 0.15, -0.07, 0.0), emission_kw_k=0.3,
                   flow_c0=31.0, flow_slope=-0.4, floor=(2.5, 0.4, 1.5))
SLAB_ROOM = PlanRoom("Stue", t_now=20.2, t_min=20.0, heat_now=0.03, heat_delayed=0.03, cool_per_hk=0.006, margin=0.2)
SLAB_KW = {"priority": "economy", "flow_margin": 3.0, "flow_raise_max": 8, "floor_x": 2.0}


def test_floor_state_follows_the_heat_put_into_the_floor() -> None:
    """Gulvets temperatur over rummet: jævn varme giver varme ÷ afgivelse, uden varme falder den med gulvets tidskonstant,
    og de seneste timer vejer mest."""
    fl = (2.5, 0.4, 1.5)
    assert abs(floor_state([2.0] * 48, fl) - 2.0 / 0.4) < 1e-6  # ligevægt: 5 °C over rummet
    assert floor_state([], fl) == 0.0 and floor_state([0.0] * 48, fl) == 0.0
    cold = floor_state([2.0] * 60 + [0.0] * 6, fl)  # seks timer uden varme: e^(−6 · 0,4 ÷ 2,5) af de 5 °C
    assert abs(cold - 5.0 * 2.718281828 ** (-6 * 0.4 / 2.5)) < 1e-3
    assert floor_state([0.0] * 24 + [4.0] * 3, fl) > floor_state([4.0] * 3 + [0.0] * 24, fl) + 2
    assert floor_state([3.0] * 5, (0.0, 0.4, 1.5)) == 0.0  # uden lager: intet at regne


def test_floor_storage_prices_a_run_by_the_floor_not_the_power_alone() -> None:
    """Med gulvet som lager følger timens fremløb den varme, der er lagt i gulvet: det stiger gennem en kørsel ved samme
    effekt, og en kraftig time mod et koldt gulv er billigere end ligevægtsformlen siger. Uden gulvets temperatur (eller
    uden lærte tal) regnes der som før."""
    hs = hours(8, price=lambda i: 1.0 if i < 4 else 9.0, t_out=lambda i: -2.0)
    room = replace(SLAB_ROOM, t_now=19.7)
    cold = make_plan(hs, SLAB, [room], 20.5, priority="balance", flow_margin=20.0, floor_x=0.0)
    run = [x for x in cold.hours if x["heat_kw"] > 0]
    assert len(run) >= 3 and run[0]["heat_kw"] == run[1]["heat_kw"] == run[2]["heat_kw"]
    assert run[0]["flow"] < run[1]["flow"] < run[2]["flow"] and run[0]["cop"] > run[1]["cop"] > run[2]["cop"]
    # et varmt gulv fra start: samme varme, højere fremløb og højere pris
    warm = make_plan(hs, SLAB, [room], 20.5, priority="balance", flow_margin=20.0, floor_x=8.0)
    w0 = next(x for x in warm.hours if x["heat_kw"] > 0)
    assert w0["heat_kw"] == run[0]["heat_kw"] and w0["flow"] >= run[0]["flow"] + 5 and w0["cop"] < run[0]["cop"]
    # ligevægtsformlen (ingen lager-tal, eller gulvets temperatur ukendt): første time står straks ved det høje fremløb
    for old in (make_plan(hs, replace(SLAB, floor=None), [room], 20.5, priority="balance", flow_margin=20.0, floor_x=0.0),
                make_plan(hs, SLAB, [room], 20.5, priority="balance", flow_margin=20.0)):
        o = [x for x in old.hours if x["heat_kw"] > 0]
        assert o[0]["flow"] == o[1]["flow"] > run[0]["flow"] + 5 and o[0]["cop"] < run[0]["cop"] and old.power is None


def test_economy_takes_full_power_only_when_it_is_cheaper() -> None:
    """Økonomi og effekt: planen lægges med den rolige effekt som loft og prøver så selv, om mere effekt i billigere timer er
    billigere. Fire billige timer før dyre: fuld effekt i dem sparer penge, timerne mærkes »fuld«, og rummene holder mindst
    lige så godt. Flad pris: rolig drift. En lille prisforskel: besparelsen er under grænsen – rolig drift, med mindre fuld
    effekt blev valgt sidst (så planen ikke skifter frem og tilbage om småpenge)."""
    kw = {**SLAB_KW, "calm_kw": 2.6}
    hs = hours(18, price=lambda i: 1.0 if i < 4 else 4.5, t_out=lambda i: -2.0)
    p = make_plan(hs, SLAB, [SLAB_ROOM], 20.5, **kw)
    pw = p.power
    assert pw["valg"] == "fuld" and pw["kw"] == 2.6 and pw["fuld"]["timer_fuld"] >= 4 and pw["fuld"]["kw"] == 6.0
    assert abs(pw["spar"] - (pw["rolig"]["kr"] - pw["fuld"]["kr"])) < 0.11 and pw["spar"] > 10 and p.cost_kr == pw["fuld"]["kr"]
    # de fire billige timer køres for fuld kraft; de dyre timer bagefter holdes nær den rolige effekt
    assert [x.get("fuld") for x in p.hours[:5]] == [6.0, 6.0, 6.0, 6.0, None] and all(x["heat_kw"] <= 3.5 for x in p.hours[4:])
    assert f"økonomi: mere effekt i {pw['fuld']['timer_fuld']} timer (op til 6.0 kW) er" in p.reason
    assert "billigere end rolig drift (højst 2.6 kW i 18 timer" in p.reason
    calm = make_plan(hs, replace(SLAB, p_max=2.6), [SLAB_ROOM], 20.5, **SLAB_KW)  # den rolige plan alene (samme prisning)
    assert calm.power is None and max(x["heat_kw"] for x in calm.hours) <= 2.6 and calm.cost_kr > p.cost_kr + 10
    assert min(p.rooms["Stue"]) >= min(calm.rooms["Stue"]) - 1e-6
    # flad pris: intet at hente ved mere effekt
    flat = make_plan(hours(18, t_out=lambda i: -2.0), SLAB, [SLAB_ROOM], 20.5, **kw)
    assert flat.power["valg"] == "rolig" and flat.power["fuld"]["timer_fuld"] == 0 and not any(x.get("fuld") for x in flat.hours)
    assert max(x["heat_kw"] for x in flat.hours) <= 2.6 and "økonomi: rolig drift (højst 2.6 kW) er billigst" in flat.reason
    assert "gør ikke planen billigere" in flat.power["grund"]
    # en prisforskel, der sparer lidt under grænsen (1 kr og 5 %): rolig drift – med mindre fuld effekt blev valgt sidst
    # (så planen ikke skifter frem og tilbage om småpenge)
    hs2 = hours(18, price=lambda i: 2.0 if i < 4 else 3.6, t_out=lambda i: -2.0)
    small = make_plan(hs2, SLAB, [SLAB_ROOM], 20.5, **kw)
    need = 0.05 * small.power["rolig"]["kr"]
    assert small.power["valg"] == "rolig" and FULL_KEEP * need < small.power["spar"] < need
    assert "ville kun spare" in small.power["grund"] and max(x["heat_kw"] for x in small.hours) <= 2.6
    assert small.cost_kr == small.power["rolig"]["kr"]
    kept = make_plan(hs2, SLAB, [SLAB_ROOM], 20.5, full_prev=True, **kw)
    assert kept.power["valg"] == "fuld" and any(x.get("fuld") for x in kept.hours) and kept.cost_kr == kept.power["fuld"]["kr"]
    # … men sparer mere effekt næsten ingenting, holdes den ikke (0.73.0 – før blev en nat kørt hårdere for 0,2 kr)
    hs3 = hours(18, price=lambda i: 2.0 if i < 4 else 2.6, t_out=lambda i: -2.0)
    tiny = make_plan(hs3, SLAB, [SLAB_ROOM], 20.5, full_prev=True, **kw)
    assert tiny.power["valg"] == "rolig" and tiny.power["spar"] < FULL_KEEP * 0.05 * tiny.power["rolig"]["kr"]
    assert max(x["heat_kw"] for x in tiny.hours) <= 2.6 and tiny.cost_kr == tiny.power["rolig"]["kr"]


def test_the_search_for_more_power_has_a_budget(monkeypatch) -> None:
    """Forsøget med mere effekt må kun bruge et begrænset antal gennemregninger: løber det tør, gælder den rolige plan, som
    den står – planen er stadig hel, og intet er flyttet."""
    import custom_components.varmemodel.planner as planner

    hs = hours(18, price=lambda i: 1.0 if i < 4 else 4.5, t_out=lambda i: -2.0)
    kw = {**SLAB_KW, "calm_kw": 2.6}
    monkeypatch.setattr(planner, "FULL_SIM_BUDGET", 0)
    p = make_plan(hs, SLAB, [SLAB_ROOM], 20.5, **kw)
    calm = make_plan(hs, replace(SLAB, p_max=2.6), [SLAB_ROOM], 20.5, **SLAB_KW)
    assert p.power["valg"] == "rolig" and p.power["spar"] == 0.0 and not any(x.get("fuld") for x in p.hours)
    assert [x["heat_kw"] for x in p.hours] == [x["heat_kw"] for x in calm.hours] and p.cost_kr == calm.cost_kr
    monkeypatch.setattr(planner, "FULL_SIM_BUDGET", 1500)
    assert make_plan(hs, SLAB, [SLAB_ROOM], 20.5, **kw).power["valg"] == "fuld"


BATH = PlanRoom("Bad", t_now=20.5, t_min=20.0, heat_now=0.003, heat_delayed=0.04, cool_per_hk=0.004, margin=0.2)


def test_heat_is_placed_where_it_lifts_the_room_cheapest() -> None:
    """Mangler et rum varme, lægges den i den time, hvor den hæver rummet billigst – kr pr. °C, ikke kr pr. kWh (0.73.0).
    Et gulv, der giver næsten al sin varme seks timer senere: de billigste timer ligger lige før, rummet mangler varmen,
    men varme i dem når først frem bagefter. Før blev de fyldt alligevel (billigst pr. kWh), og planen brugte 11 % mere
    varme end nødvendigt. Rummet holder sit krav, og der bliver ikke varmet mere end nødvendigt."""
    hs = hours(18, price=lambda i: 1.5 if 8 <= i <= 10 else 2.0, t_out=lambda i: 2.0)
    p = make_plan(hs, SLAB, [BATH], 20.5, **{**SLAB_KW, "calm_kw": 3.5})
    assert p.deficit == 0 and min(p.rooms["Bad"][11:]) >= 20.2 - 0.005  # kravet (gulv + usikkerhed) holder, når varmen er nået frem
    assert p.rooms["Bad"][-1] <= 20.25  # … uden overskud ved planens slutning
    assert p.heat_kwh <= 24.5 and p.cost_kr <= 15.5  # (0.72.0: 26,5 kWh varme og 16,6 kr)
    # de billige timer lige før fyldes ikke op: varmen ligger i de første timer, hvor den når frem i tide
    q = [x["heat_kw"] for x in p.hours]
    assert sum(q[:6]) >= 15.0 and max(q[8:11]) <= 3.0


def test_a_short_pause_is_closed_when_it_costs_less_than_a_start(monkeypatch) -> None:
    """En start koster (0.73.0): slid på kompressoren og en dårlig virkningsgrad de første minutter. Søgningen efter en
    billigere fordeling tæller ``START_KR`` pr. start og lukker en pause på højst ``GAP_MAX_H`` timer mellem to kørsler med
    varmepumpens laveste effekt, når det koster mindre end starten. Rummene holder lige så godt."""
    from custom_components.varmemodel import planner

    room = replace(BATH, t_now=20.6, heat_delayed=0.05, cool_per_hk=0.005)
    hs = hours(18, price=lambda i: 1.5 if 8 <= i <= 10 else 2.0, t_out=lambda i: 2.0)
    kw = {**SLAB_KW, "calm_kw": 3.5}
    starts = lambda p: sum(1 for i, x in enumerate(p.hours) if x["heat_kw"] > 0 and (i == 0 or p.hours[i - 1]["heat_kw"] == 0))  # noqa: E731
    one = make_plan(hs, SLAB, [room], 20.5, **kw)
    assert starts(one) == 1 and one.hours[6]["heat_kw"] == one.hours[7]["heat_kw"] == SLAB.p_min and one.deficit == 0
    # uden pris på en start: to kørsler med en pause imellem – lidt billigere i el, men under en starts pris
    monkeypatch.setattr(planner, "START_KR", 0.0)
    two = make_plan(hs, SLAB, [room], 20.5, **kw)
    assert starts(two) == 2 and two.hours[6]["heat_kw"] == two.hours[7]["heat_kw"] == 0
    assert 0 < one.cost_kr - two.cost_kr < 1.0 and abs(one.heat_kwh - two.heat_kwh) < 0.5
    assert min(one.rooms["Bad"][6:]) >= min(two.rooms["Bad"][6:]) - 0.01
    # en pause, der er længere end grænsen, lukkes ikke
    monkeypatch.setattr(planner, "START_KR", 1.0)
    monkeypatch.setattr(planner, "GAP_MAX_H", 1)
    assert starts(make_plan(hs, SLAB, [room], 20.5, **kw)) == 2


def test_a_start_costs_what_the_house_has_measured() -> None:
    """Startens pris er husets egen måling (0.75.0): ``SourceModel.start_kwh`` kWh el til prisen i den time, kørslen
    begynder. Koster en start mindre end det, pausen sparer, lægges to kørsler; koster den mere, én lang – og uden en
    måling gælder den faste pris, til huset har lært sit eget tal."""
    room = replace(BATH, t_now=20.6, heat_delayed=0.05, cool_per_hk=0.005)
    hs = hours(18, price=lambda i: 1.5 if 8 <= i <= 10 else 2.0, t_out=lambda i: 2.0)
    kw = {**SLAB_KW, "calm_kw": 3.5}
    starts = lambda p: sum(1 for i, x in enumerate(p.hours) if x["heat_kw"] > 0 and (i == 0 or p.hours[i - 1]["heat_kw"] == 0))  # noqa: E731
    cheap = make_plan(hs, replace(SLAB, start_kwh=0.1), [room], 20.5, **kw)  # 0,1 kWh el × 1,5 kr = 0,15 kr pr. start
    dear = make_plan(hs, replace(SLAB, start_kwh=0.4), [room], 20.5, **kw)  # 0,4 kWh el × 1,5 kr = 0,60 kr pr. start
    assert starts(cheap) == 2 and starts(dear) == 1
    assert 0.15 < dear.cost_kr - cheap.cost_kr < 0.6  # pausen sparer mere end den billige start og mindre end den dyre
    assert starts(make_plan(hs, replace(SLAB, start_kwh=0.0), [room], 20.5, **kw)) == 2  # målt til ingenting: ingen pris
    assert starts(make_plan(hs, SLAB, [room], 20.5, **kw)) == 1 and SLAB.start_kwh is None  # ikke lært: den faste pris
    assert min(dear.rooms["Bad"][6:]) >= min(cheap.rooms["Bad"][6:]) - 0.01


def test_plan_hours_carry_the_power_while_heating() -> None:
    """Planens timer har effekten, mens der varmes (0.73.0) – den, styringen holder varmepumpen på: timens varme delt med
    den del af timen, der må varmes i, og aldrig under varmepumpens laveste effekt. Timer uden varme har den ikke."""
    hs = hours(18, price=lambda i: 1.5 if 8 <= i <= 10 else 2.0, t_out=lambda i: 2.0)
    hs[1] = replace(hs[1], free=0.5)
    p = make_plan(hs, SLAB, [replace(BATH, t_now=20.6, heat_delayed=0.05, cool_per_hk=0.005)], 20.5, **{**SLAB_KW, "calm_kw": 3.5})
    on = [x for x in p.hours if x["heat_kw"] > 0]
    assert on and all(x["effekt"] == round(max(x["heat_kw"] / x.get("free", 1.0), SLAB.p_min), 2) for x in on)
    assert p.hours[1]["heat_kw"] == 1.75 and p.hours[1]["effekt"] == 3.5
    assert all("effekt" not in x for x in p.hours if x["heat_kw"] == 0)
    # »mere effekt« står stadig for sig: timer over den rolige effekt
    hot = make_plan(hours(18, price=lambda i: 1.0 if i < 4 else 4.5, t_out=lambda i: -2.0), SLAB, [SLAB_ROOM], 20.5, **{**SLAB_KW, "calm_kw": 2.6})
    assert all(x["effekt"] == x["fuld"] for x in hot.hours if x.get("fuld")) and any(x.get("fuld") for x in hot.hours)


def test_calm_power_without_floor_numbers_and_on_other_priorities() -> None:
    """Uden gulvets lager-tal kan høj effekt ikke prissættes ærligt: økonomi holder den rolige effekt, præcis som planen med
    den som største effekt. Balance og komfort regner altid med det, varmepumpen kan yde, og »jeg fryser« ligeså."""
    hs = hours(18, price=lambda i: 1.0 if i < 4 else 4.5, t_out=lambda i: -2.0)
    base = {k: v for k, v in SLAB_KW.items() if k != "floor_x"}
    m = replace(SLAB, floor=None)
    eco = make_plan(hs, m, [SLAB_ROOM], 20.5, calm_kw=2.6, **base)
    same = make_plan(hs, replace(m, p_max=2.6), [SLAB_ROOM], 20.5, **base)
    assert eco.power is None and [x["heat_kw"] for x in eco.hours] == [x["heat_kw"] for x in same.hours]
    assert max(x["heat_kw"] for x in eco.hours) <= 2.6 and eco.cost_kr == same.cost_kr
    # lager-tallene findes, men gulvets temperatur kendes ikke: også som før
    eco2 = make_plan(hs, SLAB, [SLAB_ROOM], 20.5, calm_kw=2.6, **base)
    assert eco2.power is None and [x["heat_kw"] for x in eco2.hours] == [x["heat_kw"] for x in same.hours]
    for pr in ("balance", "comfort"):
        p = make_plan(hs, SLAB, [SLAB_ROOM], 20.5, calm_kw=2.6, **{**SLAB_KW, "priority": pr})
        assert p.power is None and max(x["heat_kw"] for x in p.hours) > 2.6 and not any(x.get("fuld") for x in p.hours)
    cold = make_plan(hs, SLAB, [SLAB_ROOM], 20.5, calm_kw=2.6, boost=1.0, boost_hours=3, **SLAB_KW)
    assert cold.power is None and max(x["heat_kw"] for x in cold.hours) > 2.6



def test_air_heat_per_kwh_follows_the_outdoor_temperature_in_the_rooms() -> None:
    """Luft-luft (0.71.0): et rum med ``out_gain`` får kildens el ganget med 1 + tal·(ude − reference) i hver time;
    »kører«-leddet regnes af el, som den er. Uden tallet er alt som før – også for den forudsagte temperatur uden føler."""
    from custom_components.varmemodel.planner import estimate_room, simulate_rooms

    base = dict(name="a", t_now=20.0, t_min=18.0, heat_now=0.5, heat_delayed=0.0, cool_per_hk=0.0, run_per_h=0.1)
    r = PlanRoom(**base, out_gain=0.03, out_ref=5.0)
    hs = hours(2, t_out=lambda i: -5.0 if i == 0 else 10.0)
    out = simulate_rooms([r], hs, [0.4, 0.4])["a"]
    assert abs(out[0] - (20.0 + 0.5 * 0.4 * 0.7 + 0.1)) < 0.006  # −5 °C: 0,7 × varmen
    assert abs(out[1] - out[0] - (0.5 * 0.4 * 1.15 + 0.1)) < 0.011  # +10 °C: 1,15 ×
    plain = simulate_rooms([PlanRoom(**base)], hs, [0.4, 0.4])["a"]
    assert abs(plain[1] - (20.0 + 2 * (0.5 * 0.4 + 0.1))) < 0.006
    # Forudsigelsen uden føler bruger samme faktor (5-minutters trin, 1 time med 0,4 kWh el ved −5 °C)
    q5 = {k * 300: 0.4 / 12 for k in range(12)}
    est = estimate_room(r, 20.0, 0.0, 3600.0, q5, {k * 300: -5.0 for k in range(12)}, 5.0)
    assert abs(est - (20.0 + 0.5 * 0.4 * 0.7 + 0.1)) < 0.01


def test_air_plan_heats_in_the_mild_hours_when_the_price_is_the_same() -> None:
    """Luft-luft (0.71.0): alle timer koster det samme, men én er mild og resten frost. Med kildens tal lægger planen varmen
    i den milde time (mere varme pr. kWh el), og timerne viser faktoren; uden tallet lægges den først, når rummet mangler den."""
    from custom_components.varmemodel.planner import make_air_plan

    hs = hours(n=6, price=lambda i: 2.0, t_out=lambda i: 8.0 if i == 2 else -4.0)
    room = _air_room(t_now=20.5, t_min=19.5, now=0.7, delayed=0.0, cool=0.01, free=0.0)  # mangler varme fra time 3
    plain = make_air_plan(hs, [room], e_min=0.3, e_max=1.0)
    mild = make_air_plan(hs, [replace(room, out_gain=0.03, out_ref=2.0)], e_min=0.3, e_max=1.0)
    assert plain.hours[2]["el_kw"] == 0 and plain.el_kwh > 0 and all("ude_faktor" not in x for x in plain.hours)
    assert mild.hours[2]["ude_faktor"] == 1.18 and mild.hours[0]["ude_faktor"] == 0.82
    assert mild.hours[2]["el_kw"] >= 0.8 and sum(x["el_kw"] for x in mild.hours[3:]) < sum(x["el_kw"] for x in plain.hours[3:])
    assert not mild.problems and not plain.problems


def test_air_plan_weighs_cheapest_hours_against_heat_near_the_need() -> None:
    """Luft-luft (0.71.0): planen regnes på to måder, og den billigste, der holder rummene, bruges. Et rum, der taber varmen
    hurtigt, og en lille prisforskel: varme lagt i de billigste timer er delvist væk, når den skal bruges – lav effekt tæt
    på behovet er billigere. Valget står i ``Plan.method`` med begge planers tal og i begrundelsen."""
    from custom_components.varmemodel.planner import AIR_NEAR_GAIN_KR, _air_plan_once, make_air_plan, simulate_rooms

    room = _air_room(t_now=20.0, t_min=19.5, now=0.7, delayed=0.0, cool=0.1, free=0.0)
    hs = hours(n=24, price=lambda i: 2.0 if i < 6 else 2.2, t_out=lambda i: 15.0)
    p = make_air_plan(hs, [room], e_min=0.2, e_max=2.0)
    m = p.method
    assert m["valg"] == "behov" and m["spar"] >= max(AIR_NEAR_GAIN_KR, 0.03 * m["billigst"]["kr"]) and m["spar"] > 3.0
    assert m["behov"]["kr"] == p.cost_kr and m["behov"]["timer"] > m["billigst"]["timer"] and "tæt på behovet" in p.reason
    cheap = _air_plan_once(hs, [room], 0.2, 2.0)
    assert cheap.cost_kr == m["billigst"]["kr"] and p.el_kwh < cheap.el_kwh and cheap.method is None
    # Lavere effekt i flere timer – og rummet holdes over gulv + usikkerhed i alle timer
    assert max(x["el_kw"] for x in p.hours) < max(x["el_kw"] for x in cheap.hours)
    sim = simulate_rooms([room], hs, [x["heat_kw"] for x in p.hours])["Rum A"]
    assert all(t >= 19.5 + 0.4 * min(1.0, (i + 1) / 6) - 0.05 for i, t in enumerate(sim)) and not p.problems
    # Med en blokering og en lille forskel bliver planen ved de billigste timer – medmindre »tæt på behovet« blev valgt sidst
    blk = hours(n=24, price=lambda i: 2.0 if i < 6 else 2.5, t_out=lambda i: 5.0, blocked=lambda i: 6 <= i < 12)
    slow = replace(room, cool_per_hk=0.04)
    kw = dict(e_min=0.2, e_max=1.5, economy=2.0, comfort=1.0)
    a, b = make_air_plan(blk, [slow], **kw), make_air_plan(blk, [slow], near_prev=True, **kw)
    assert 0 < a.method["spar"] < 0.03 * a.method["billigst"]["kr"]
    assert a.method["valg"] == "billigst" and "ville kun spare" in a.method["grund"] and "tæt på behovet" not in a.reason
    assert b.method["valg"] == "behov" and b.cost_kr < a.cost_kr
    # Ingen varme i planen: intet at veje
    warm = make_air_plan(hs, [replace(room, t_now=40.0, cool_per_hk=0.001)], e_min=0.2, e_max=2.0)
    assert warm.el_kwh == 0 and warm.method is None


def test_air_plan_choice_holds_the_rooms_first_and_does_not_flip(monkeypatch) -> None:
    """Valget mellem de to måder (0.71.0): den, der holder rummene bedst, går forud for prisen; ellers bruges »tæt på
    behovet« kun, når den sparer nok (0,5 kr og 3 %) – var den valgt sidst, er enhver besparelse nok."""
    from custom_components.varmemodel import planner
    from custom_components.varmemodel.planner import Plan, make_air_plan

    def setup(cost_a, cost_b, prob_a=(), prob_b=()):
        def once(_hours, _rooms, _e_min, _e_max, near=False, **_kw):
            return Plan(hours=[{"heat_kw": 1.0}], el_kwh=1.0, cost_kr=cost_b if near else cost_a,
                        problems=list(prob_b if near else prob_a), reason="1 timer, 1.0 kWh el for ca. x kr – note")
        monkeypatch.setattr(planner, "_air_plan_once", once)

    hs = hours(n=2)
    setup(20.0, 21.0)
    p = make_air_plan(hs, [])
    assert p.method["valg"] == "billigst" and p.method["spar"] == -1.0 and p.method["grund"] == "billigste timer først er billigst"
    setup(20.0, 19.6)  # 0,4 kr er under 0,6 kr (3 %)
    assert make_air_plan(hs, []).method["valg"] == "billigst" and make_air_plan(hs, [], near_prev=True).method["valg"] == "behov"
    setup(20.0, 19.0)
    p = make_air_plan(hs, [])
    assert p.method["valg"] == "behov" and p.cost_kr == 19.0
    assert p.reason == "1 timer, 1.0 kWh el for ca. x kr – varmen tæt på behovet er 1.0 kr billigere end billigste timer først – note"
    setup(20.0, 25.0, prob_a=[{"under": 0.5}])  # dyrere, men holder rummene: den bruges
    assert make_air_plan(hs, []).method["valg"] == "behov"
    setup(20.0, 15.0, prob_b=[{"under": 0.5}])  # billigere, men holder ikke rummene: den bruges ikke
    p = make_air_plan(hs, [], near_prev=True)
    assert p.method["valg"] == "billigst" and p.method["grund"] == "billigste timer først holder rummene bedre"


def test_air_plan_dump_is_anonymous_and_replayable() -> None:
    """Luft-luft-planens input kan gemmes uden navne og genkøres (0.71.0): rummene hedder rum_1 …, naboer i samme plan peger
    på dem, andre naboer hedder nabo_1 … – og planen bliver den samme."""
    import json

    from custom_components.varmemodel.planner import air_plan_from_dump, air_plan_input_dump, make_air_plan

    hs = hours(n=12, price=lambda i: 1.0 + 0.1 * (i % 5), t_out=lambda i: 3.0 - 0.3 * i, blocked=lambda i: 5 <= i < 8)
    unit = replace(_air_room("Gangen", t_now=20.2, t_min=-99.0), neighbours=[(0.05, 21.0, "Trappen", [21.0] * 12)])
    room = replace(_air_room("Værelse", t_now=19.6), neighbours=[(0.08, 20.2, "Gangen", None)], via="Gangen", out_gain=0.025, out_ref=4.0)
    kw = dict(past_q=[0.1] * 6, comfort=1.0, red_allowance=1.0, economy=2.0, red_spans=[(5 * 3600, 8 * 3600)], hold_hours={6 * 3600})
    d = json.loads(json.dumps(air_plan_input_dump(hs, [unit, room], 0.2, 0.8, **kw)))
    txt = json.dumps(d)
    assert "Gangen" not in txt and "Værelse" not in txt and "Trappen" not in txt
    assert d["rooms"][1]["via"] == "rum_1" and d["rooms"][1]["neighbours"][0][2] == "rum_1" and d["rooms"][0]["neighbours"][0][2] == "nabo_1"
    a, b = make_air_plan(hs, [unit, room], 0.2, 0.8, **kw), air_plan_from_dump(d)
    assert [x["el_kw"] for x in a.hours] == [x["el_kw"] for x in b.hours] and a.cost_kr == b.cost_kr
    assert air_plan_from_dump(d, economy=0.0).cost_kr >= a.cost_kr - 0.3  # (0.81.0: inden for planens egen støj)


# ---------------------------------------------------------------- planens pris for varme, brugt ens overalt (0.71.0)
def test_replay_el_prices_heat_like_the_plan() -> None:
    """Oversigten mod jævn drift og planen regner varmens pris ens: planens egen varme time for time, lagt i ``replay_el``
    med samme gulv fra start, giver planens egen el og COP – med gulvet som lager, uden lærte lager-tal og i rimvejr."""
    hs = hours(8, price=lambda i: 1.0 if i < 4 else 9.0, t_out=lambda i: -2.0 + i)
    room = replace(SLAB_ROOM, t_now=19.7)
    for m, x0 in ((SLAB, 1.0), (replace(SLAB, floor=None), None), (replace(SLAB, frost=((-2.0, 0.92), (6.0, 1.0))), 1.0)):
        p = make_plan(hs, m, [room], 20.5, priority="balance", flow_margin=20.0, floor_x=x0)
        el = replay_el(m, 20.5, [(x["heat_kw"], x["t_out"]) for x in p.hours], x0=x0)
        assert p.heat_kwh > 5 and abs(sum(el) - p.el_kwh) < 0.06  # planens el står med én decimal
        for x, e in zip(p.hours, el):
            assert (e == 0.0) == (x["heat_kw"] == 0)
            if x["heat_kw"] > 0:
                assert abs(x["heat_kw"] / e - x["cop"]) < 0.011, (x, e)
    assert replay_el(SLAB, 20.5, []) == [] and replay_el(SLAB, 20.5, [(0.0, 3.0), (-1.0, 3.0)]) == [0.0, 0.0]
    # under varmepumpens laveste effekt kører den i ryk ved den effekt: fremløbet følger den, ikke timens snit
    low, at_min = replay_el(replace(SLAB, floor=None), 20.5, [(1.0, 0.0)])[0], replay_el(replace(SLAB, floor=None), 20.5, [(2.0, 0.0)])[0]
    assert abs(low - at_min / 2) < 1e-9


def test_compare_even_follows_the_floor_storage() -> None:
    """Med gulvet som lager regner oversigten som planen: fem kWh varme i hver af nattens seks timer mod et gulv, der varmes
    op undervejs, koster mindre el, end ligevægtsformlen siger (den stiller første time ved det høje fremløb). Jævn drift
    står i sin egen ligevægt, hvor de to måder er enige – så forskellen mellem Varmemodels drift og jævn drift bliver
    mindre skæv."""
    price = lambda h: 4.0 if 17 <= h < 21 else 3.0 if 6 <= h < 17 or h >= 21 else 1.5  # noqa: E731
    night = [(h, 5.0 if h < 6 else 0.0, 0.0, price(h)) for h in range(24)]
    eq, slab = compare_even(night, replace(SLAB, floor=None), 20.5), compare_even(night, SLAB, 20.5)
    assert slab["model_el_kwh"] < eq["model_el_kwh"] * 0.97 and slab["model_kr"] < eq["model_kr"]
    assert abs(slab["jævn_el_kwh"] / eq["jævn_el_kwh"] - 1) < 0.05
    assert slab["model_kr"] < slab["pause_kr"] < slab["jævn_kr"]
    # samme tal som planens egen regning lagt på døgnets timer
    assert abs(slab["model_el_kwh"] - sum(replay_el(SLAB, 20.5, [(r[1], r[2]) for r in night]))) < 0.01


def test_long_pause_is_broken_in_the_hour_the_plan_prices_cheapest() -> None:
    """En for lang pause brydes i den time, hvor varmen er billigst, som planen selv regner den: to næsten lige dyre timer,
    hvor den billigste elpris ligger i rimvejr – dér koster varmen mere, end elprisen ÷ COP i ligevægt siger."""
    m = replace(M, frost=((18.0, 0.8), (19.0, 1.0)))
    hs = hours(7, price=lambda i: 1.0 if i == 2 else 1.15 if i == 3 else 5.0, t_out=lambda i: 18.0 if i == 2 else 19.0)
    p = make_plan(hs, m, [], 20.5, max_pause=4)
    assert p.hours[3]["heat_kw"] > 0 and p.hours[2]["heat_kw"] == 0
    # uden rim er timen med den laveste elpris billigst
    q = make_plan(hs, M, [], 20.5, max_pause=4)
    assert q.hours[2]["heat_kw"] > 0 and q.hours[3]["heat_kw"] == 0


def test_air_plan_joins_runs_when_a_gap_is_cheaper_than_a_restart() -> None:
    """Sammenhængende drift (0.72.0): kører varmepumpen nu, og vil planen stoppe den og starte den igen før næste blokering,
    kører den videre på laveste effekt, når det højst koster AIR_START_KR mere pr. sparet start. Et dyrt hul er en rigtig
    pause, og en varmepumpe, der står, startes ikke tidligere for det."""
    from custom_components.varmemodel.planner import AIR_START_KR, air_starts, make_air_plan

    blocked = lambda i: 6 <= i <= 9  # noqa: E731
    flat = hours(12, price=lambda i: 2.5, t_out=lambda i: 2.0, blocked=blocked)
    room = _air_room(t_now=20.3)
    off = make_air_plan(flat, [room], e_min=0.3, e_max=1.0)
    q_off = [x["heat_kw"] for x in off.hours]
    assert q_off[0] == 0 and q_off[1] == 0 and q_off[2] > 0 and "fortsat" not in off.method  # står: ingen grund til at starte før
    on = make_air_plan(flat, [room], e_min=0.3, e_max=1.0, running=True)
    q_on = [x["heat_kw"] for x in on.hours]
    assert all(x >= 0.3 - 1e-9 for x in q_on[:6]) and all(x == 0 for x in q_on[6:10])  # i gang hele vejen til blokeringen
    f = on.method["fortsat"]
    assert f["sparede_starter"] == 1 and f["fra_ts"] == 0 and 0 <= f["ekstra_kr"] <= AIR_START_KR
    assert on.cost_kr - off.cost_kr <= AIR_START_KR + 1e-9 and "kører uden stop" in on.reason
    assert air_starts(q_off, flat, True) == 2 and air_starts(q_on, flat, True) == 1 and air_starts(q_on, flat) == 2
    assert len(on.problems) <= len(off.problems)
    # dyre timer nu: hullet er en rigtig pause – planen er den samme, som når varmepumpen står
    dear = hours(12, price=lambda i: 9.0 if i < 2 else 2.5, t_out=lambda i: 2.0, blocked=blocked)
    a, b = make_air_plan(dear, [room], e_min=0.3, e_max=1.0), make_air_plan(dear, [room], e_min=0.3, e_max=1.0, running=True)
    assert [x["heat_kw"] for x in a.hours] == [x["heat_kw"] for x in b.hours] and "fortsat" not in b.method
    # et rum med loft: der fyldes ikke, når rummet så kommer over loftet
    capped = _air_room(t_now=20.3, t_max=20.4)
    c = make_air_plan(flat, [capped], e_min=0.3, e_max=1.0, running=True)
    assert "fortsat" not in (c.method or {})


def test_plan_runs_where_the_houses_cop_curve_is_best() -> None:
    """0.76.0: COP efter effekt er husets egen kurve over el-effekten (``SourceModel.cop_curve``). Er varmepumpen bedst midt
    i sit område – ringere på laveste effekt (det faste elforbrug fylder) og i toppen – lægger planen varmen dér: færre
    timer omkring det bedste trin frem for laveste effekt i mange. Og det er billigere, når kurven er sandheden."""
    curve = ((0.9, -0.4), (1.5, 0.2), (2.4, -0.3))  # kW el → tillæg til COP: bedst ved 1,5 kW el (ca. 3,5 kW varme)
    m = replace(M, cop_curve=curve)
    p0, p1 = make_plan(hours(), M, [], 20.5), make_plan(hours(), m, [], 20.5)
    on0 = [h["heat_kw"] for h in p0.hours if h["heat_kw"] > 0]
    on1 = [h["heat_kw"] for h in p1.hours if h["heat_kw"] > 0]
    assert max(on0) <= M.p_min + 1e-9 and len(on1) <= len(on0) - 4
    assert sum(1 for v in on1 if 3.0 <= v <= 4.0) >= len(on1) - 2
    rows = lambda p: [(h["heat_kw"], 3.0) for h in p.hours]  # noqa: E731
    assert abs(sum(replay_el(m, 20.5, rows(p1))) - p1.el_kwh) < 0.2  # planens el er kurvens
    assert sum(replay_el(m, 20.5, rows(p0))) > 1.05 * p1.el_kwh  # den gamle plans timer koster mere el
    # timens COP i planen følger kurven: det bedste trin ligger over laveste effekt, selv om fremløbet er højere
    best = max(h["cop"] for h in p1.hours if h["heat_kw"] > 3.0)
    low = max((h["cop"] for h in p1.hours if 0 < h["heat_kw"] <= M.p_min + 1e-9), default=None)
    assert low is None or best > low
    # uden kurve er modellen den samme som før (det rette effektled bruges stadig, når det er givet)
    assert make_plan(hours(), replace(M, cop_curve=()), [], 20.5).hours == p0.hours


def test_cheap_hours_take_more_power_before_a_room_enters_the_dear_hours_cold() -> None:
    """0.86.0 (brugeren 9/12-2026): et rum må gå under gulvet i de dyre timer – men først når de billige timer er brugt
    helt. Er de fyldt til den rolige effekt, og rummet alligevel kommer under gulvet, får de billige timer mere effekt.
    Uden lov til at gå under gulvet ændres intet (så købes varmen som før)."""
    room = PlanRoom("Stue", t_now=20.0, t_min=20.0, heat_now=0.05, heat_delayed=0.05, cool_per_hk=0.08, margin=0.2)
    hs = hours(9, price=lambda i: 2.0 if i < 3 else 2.6 + 0.01 * i, t_out=lambda i: 18.5)
    p = make_plan(hs, SLAB, [room], 20.5, **{**SLAB_KW, "calm_kw": 2.6, "red_allowance": 1.0})
    pw = p.power
    assert pw["valg"] == "fuld" and pw["holder"] and pw["under_gulv"]["fuld"] < pw["under_gulv"]["rolig"] - 0.5
    assert sum(x["heat_kw"] for x in p.hours[3:]) == 0 and max(x["heat_kw"] for x in p.hours[:3]) > 2.6
    assert sum(x["heat_kw"] for x in p.hours) > pw["rolig"]["kwh"] and "før de dyre timer kommer" in p.reason
    calm = make_plan(hs, replace(SLAB, p_max=2.6), [room], 20.5, **{**SLAB_KW, "red_allowance": 1.0})
    assert min(p.rooms["Stue"]) > min(calm.rooms["Stue"]) + 0.1
    same = make_plan(hs, SLAB, [room], 20.5, **{**SLAB_KW, "calm_kw": 2.6})
    assert not same.power.get("holder") and "under_gulv" not in same.power


def test_the_margin_is_only_bought_in_the_cheap_hours() -> None:
    """0.79.0 (brugeren 7/12-2026: »ja, byg det«): rummodellens usikkerhed er en forsikring. På økonomi købes den kun i
    periodens billigste tredjedel af de frie timer – selve gulvet holdes i enhver time. Balance og komfort er uændrede."""
    # Rummet står 0,05 °C over gulvet, taber intet og får ingen varme af sig selv: det holder gulvet, men ikke gulv + margen.
    # De første seks timer er dyre, resten billige.
    room = PlanRoom("Bad", t_now=20.05, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.0, margin=0.3)
    hs = hours(n=18, price=lambda i: 4.0 if i < 6 else 1.0, t_out=lambda i: 19.5)
    eco = make_plan(hs, M, [room], 20.0, priority="economy")
    com = make_plan(hs, M, [room], 20.0, priority="comfort")
    assert sum(h["heat_kw"] for h in eco.hours[:6]) == 0 and sum(h["heat_kw"] for h in eco.hours[6:]) > 0
    assert sum(h["heat_kw"] for h in com.hours[:6]) > 0  # komfort køber margenen, også i de dyre timer
    assert eco.cost_kr < com.cost_kr and eco.deficit == 0 and min(eco.rooms["Bad"]) >= 20.0
    assert "uden sikkerhedsmargen" in eco.reason and "uden sikkerhedsmargen" not in com.reason
    assert eco.rooms["Bad"][-1] >= 20.0 + 0.3 - 0.05  # i de billige timer er margenen købt
    # Under selve gulvet varmes der straks – også i en dyr time
    cold = PlanRoom("Bad", t_now=19.9, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.0, margin=0.3)
    assert sum(h["heat_kw"] for h in make_plan(hs, M, [cold], 20.0, priority="economy").hours[:6]) > 0
    # … medmindre brugeren lader rummene gå under gulvet i røde timer (her 1,0 °C): så venter økonomi også i de dyre timer
    # på de billige (0.80.0) – og siger det. Er rummet længere nede end det, varmes der straks.
    wait = make_plan(hs, M, [cold], 20.0, priority="economy", red_allowance=1.0)
    assert sum(h["heat_kw"] for h in wait.hours[:6]) == 0 and sum(h["heat_kw"] for h in wait.hours[6:]) > 0
    assert "må gå op til 1.0 °C under gulvet, til de billige timer kommer" in wait.reason and wait.deficit == 0
    # De dyre timer har deres eget tal (0.87.0): med 0 holdes gulvet i de dyre timer, uanset tallet for de røde
    own = make_plan(hs, M, [cold], 20.0, priority="economy", red_allowance=1.0, dear=0.0)
    assert sum(h["heat_kw"] for h in own.hours[:6]) > 0 and "til de billige timer kommer" not in own.reason
    some = make_plan(hs, M, [cold], 20.0, priority="economy", red_allowance=0.0, dear=0.5)
    assert sum(h["heat_kw"] for h in some.hours[:6]) == 0 and "må gå op til 0.5 °C under gulvet" in some.reason
    deep = PlanRoom("Bad", t_now=18.8, t_min=20.0, heat_now=0.05, heat_delayed=0.0, cool_per_hk=0.0, margin=0.3)
    assert sum(h["heat_kw"] for h in make_plan(hs, M, [deep], 20.0, priority="economy", red_allowance=1.0).hours[:6]) > 0


def test_economy_buys_the_heat_in_the_green_hours() -> None:
    """0.81.0 (brugeren 7/12-2026: »i økonomi er de gule timer de dyre – rød er no-go« og »det giver da ikke så meget mening
    at køre fuld varme på imens at det stadig er relativt dyrt«): kendes timernes farve, er de grønne de billige. En
    luft-luft-plan på økonomi varmer ikke i de gule timer for et rum lige under gulvet – den venter på de grønne; uden
    økonomi (eller længere nede end det tilladte) varmes der straks."""
    from custom_components.varmemodel.planner import cheap_hours, make_air_plan

    hs = hours(n=12, price=lambda i: 2.5 if i < 4 else 1.0, t_out=lambda i: 3.0)
    for i, h in enumerate(hs):
        h.zone = "y" if i < 4 else "g"
    assert cheap_hours(hs, list(range(12))) == set(range(4, 12))
    room = _air_room("Værelse", t_now=19.8)
    eco = make_air_plan(hs, [room], 0.2, 0.8, economy=2.5, red_allowance=1.0)
    # (højst laveste effekt i timen lige før de grønne: kørslen starter roligt)
    assert sum(x["el_kw"] for x in eco.hours[:3]) == 0 and eco.hours[3]["el_kw"] <= 0.2 and sum(x["el_kw"] for x in eco.hours[4:]) > 0
    assert all(x.get("dyr") for x in eco.hours[:4]) and not any(x.get("dyr") for x in eco.hours[4:]) and not eco.problems
    assert sum(x["el_kw"] for x in make_air_plan(hs, [room], 0.2, 0.8).hours[:4]) > 0
    deep = make_air_plan(hs, [_air_room("Værelse", t_now=18.5)], 0.2, 0.8, economy=2.5, red_allowance=1.0)
    assert sum(x["el_kw"] for x in deep.hours[:4]) > 0
    # uden farver: periodens billigste tredjedel af de frie timer
    for h in hs:
        h.zone = ""
    assert cheap_hours(hs, list(range(12))) == set(range(4, 12)) and cheap_hours(hs, []) == set()
    # 0.81.1: en grøn time, der er dyr i forhold til resten af perioden (aftenen før en billig nat), er ikke billig
    late = hours(n=9, price=lambda i: 2.3 if i < 2 else (1.0 if i < 5 else 3.0), t_out=lambda i: 3.0)
    for i, h in enumerate(late):
        h.zone = "g" if i < 5 else "y"
    assert cheap_hours(late, list(range(9))) == {2, 3, 4}


def test_emergency_hours_come_after_the_longest_time_without_heat() -> None:
    """0.91.0: de første timer af en blokering fravælger huset varmen; resten er nødtimer. Talt hen over forløbne timer."""
    from custom_components.varmemodel.common import emergency_hours

    t0 = 1_800_000_000 // 3600 * 3600
    run = {t0 + k * 3600 for k in range(16)} | {t0 + 20 * 3600, t0 + 21 * 3600}
    em = emergency_hours(run, 12)
    assert em == {t0 + k * 3600 for k in range(12, 16)}  # time 13–16; den korte blokering bagefter er ikke med
    assert emergency_hours(run, 0) == set() and emergency_hours(run, 16) == set()


def test_floor_plan_emergency_heat_only_to_the_emergency_floor_in_the_cheapest_hours() -> None:
    """0.91.0 (brugeren 10/12-2026): på økonomi varmes der ikke i blokerede timer – heller ikke i en lang blokering. Efter
    den længste tid uden varme må der varmes i nødtimerne: kun nok til nødgulvet (gulv − »røde timer«), billigste først."""
    price = lambda i: 9.0 if i < 13 else (6.0 if i == 13 else 8.0)  # noqa: E731 – den første nødtime er den billigste
    hs = hours(18, t_out=lambda i: -8.0, blocked=lambda i: 1 <= i <= 16, price=price)
    room = PlanRoom("Stue", t_now=20.1, t_min=20.0, heat_now=0.05, heat_delayed=0.05, cool_per_hk=0.004, margin=0.1)
    eco = make_plan(hs, M, [room], 20.5, red_allowance=1.0)
    assert all(h["heat_kw"] == 0 for h in eco.hours if h["blocked"]) and min(eco.rooms["Stue"]) < 19.0 - 0.05
    em = [replace(h, emergency=h.blocked and i >= 13) for i, h in enumerate(hs)]
    nod = make_plan(em, M, [room], 20.5, red_allowance=1.0)
    held = [h for h in nod.hours if h.get("nød")]
    assert held and all(h["blocked"] and h["heat_kw"] > 0 for h in held)
    assert all(h["heat_kw"] == 0 for i, h in enumerate(nod.hours) if h["blocked"] and i < 13)  # de første 12 timer: ingen varme
    assert held[0]["ts"] == hs[13].ts  # den billigste nødtime bruges først
    tail = nod.rooms["Stue"][13:17]
    assert min(tail) >= 19.0 - 0.05 - 1e-6 and min(tail) < 19.6  # ved nødgulvet, ikke ved gulvet
    assert "nødvarme" in nod.reason
    # økonomiens større tal flytter ikke nødgulvet: det er gulvet minus »røde timer«
    deep = make_plan(em, M, [room], 20.5, red_allowance=1.0, economy=2.0)
    assert min(deep.rooms["Stue"][14:17]) >= 19.0 - 0.05 - 1e-6  # den første nødtime nås ikke (gulvet er langsomt)


def test_air_plan_emergency_heat_on_economy() -> None:
    """0.91.0: luft-luft-planen har samme nødtimer – uden ``hold_hours`` (økonomi) og kun til nødgulvet."""
    hs = hours(16, t_out=lambda i: -5.0, blocked=lambda i: i >= 1)
    room = PlanRoom(name="Værelse", t_now=19.6, t_min=19.5, heat_now=1.0, heat_delayed=0.0, cool_per_hk=0.008, margin=0.1)
    em = [replace(h, emergency=h.blocked and i >= 13) for i, h in enumerate(hs)]
    nod = make_air_plan(em, [room], e_min=0.3, e_max=1.0, red_allowance=1.0)
    held = [h for h in nod.hours if h.get("nød")]
    assert held and all(i >= 13 for i, h in enumerate(nod.hours) if h["heat_kw"] > 0 and h["blocked"])
    assert min(nod.rooms["Værelse"][14:]) >= 18.5 - 0.05 - 1e-6 and min(nod.rooms["Værelse"][14:]) < 19.0
    assert "nødvarme" in nod.reason


def test_the_replay_tool_runs_both_kinds_of_sources(tmp_path, capsys, monkeypatch) -> None:
    """0.97.0: ``tools/replay_plan.py`` kunne kun den vandbårne kilde – luft-luft-planen fejlede med »KeyError: 'model'«."""
    import importlib.util
    import json
    import pathlib

    from custom_components.varmemodel.planner import air_plan_input_dump, make_air_plan

    path = pathlib.Path(__file__).resolve().parents[1] / "tools" / "replay_plan.py"
    spec = importlib.util.spec_from_file_location("replay_plan", path)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    hours = [PlanHour(ts=k * 3600, price=1.0 + (k % 3), t_out=2.0, blocked=False) for k in range(12)]
    rooms = [PlanRoom("rum_1", t_now=20.0, t_min=20.0, heat_now=0.6, heat_delayed=0.0, cool_per_hk=0.02, margin=0.1)]
    p = make_air_plan(hours, rooms, 0.3, 0.8)
    f = tmp_path / "diagnostik.json"
    f.write_text(json.dumps({"data": {"sources": {"kilde_2": {"plan_input": air_plan_input_dump(hours, rooms, 0.3, 0.8)}}}}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["replay_plan.py", str(f), "--kilde", "2"])
    tool.main()
    out = capsys.readouterr().out
    assert f"{p.el_kwh:.1f} kWh el" in out and f"{p.cost_kr:.1f} kr" in out and "rum_1: nu 20.0" in out and "varme ·" not in out
    monkeypatch.setattr("sys.argv", ["replay_plan.py", str(f), "--kilde", "2", "--sæt", "e_max=0.4", "e_min=0.2"])
    tool.main()
    assert "kWh el" in capsys.readouterr().out


def test_the_hour_that_has_begun_only_holds_what_is_left_of_it() -> None:
    """0.98.0: planen lagde varme i den igangværende time, som om den var hel. 17/12 og 20/12-2026 startede varmepumpen kl. 13:48
    og blev slukket af de røde timer kl. 14 – tolv minutters kørsel. En start midt i timen skal fortsætte ind i den næste."""
    from custom_components.varmemodel.planner import hour_left

    model = SourceModel(heat_loss_w_k=100, gains_w=0, p_max=5.0, p_min=2.0, cop=(3.5, 0.05, -0.02, 0.0), emission_kw_k=0.5, flow_c0=34, flow_slope=-0.5)
    room = PlanRoom("Kontor", t_now=20.0, t_min=20.0, heat_now=0.05, heat_delayed=0.02, cool_per_hk=0.01, margin=0.3)

    def plan(left: float, running: bool, blocked: set[int]) -> list[float]:
        hours = [PlanHour(ts=k * 3600, price=1.0 if k < 2 else 3.0, t_out=0.0, blocked=k in blocked, left=left if k == 0 else 1.0) for k in range(12)]
        return [x["heat_kw"] for x in make_plan(hours, model, [room], 20.5, 0, running=running).hours]

    red = {1, 2, 3, 4}
    assert plan(1.0, False, red)[0] >= 2.0  # timens start: hele timen kan bruges, før de røde timer
    assert plan(0.25, False, red)[0] == 0.0  # tolv minutter før rød: ingen start
    assert 0.0 < plan(0.25, True, red)[0] <= 0.25 * 5.0  # kører den allerede, varmer den resten af timen
    q = plan(0.5, False, set())
    assert q[1] > 0 and 0.5 * 2.0 - 0.01 <= q[0] <= 0.5 * 5.0  # fortsætter den ind i næste time, må den starte nu – med det, der er tilbage

    # Timens første runde (kl. :02) regner med hele timen; derefter i hele kvarterer
    assert [hour_left(m * 60, 0, None) for m in (0, 2, 14, 17, 32, 47, 59)] == [1.0, 1.0, 1.0, 0.75, 0.5, 0.25, 0.25]
    assert hour_left(50 * 60, 0, -7200) == 1.0 and hour_left(50 * 60, 0, 17 * 60) == 0.75  # har den kørt siden, er den tid ikke tabt


def test_the_hour_that_has_begun_is_kept_in_the_replay_dump() -> None:
    from custom_components.varmemodel.planner import plan_from_dump, plan_input_dump

    model = SourceModel(heat_loss_w_k=100, gains_w=0, p_max=5.0, p_min=2.0, cop=(3.5, 0.05, -0.02, 0.0), emission_kw_k=0.5, flow_c0=34, flow_slope=-0.5)
    room = PlanRoom("Kontor", t_now=20.0, t_min=20.0, heat_now=0.05, heat_delayed=0.02, cool_per_hk=0.01, margin=0.3)
    hours = [PlanHour(ts=k * 3600, price=1.0, t_out=0.0, blocked=0 < k < 4, left=0.25 if k == 0 else 1.0) for k in range(10)]
    d = plan_input_dump(hours, model, [room], 20.5, running=False)
    assert d["hours"][0]["left"] == 0.25 and "left" not in d["hours"][1]
    assert [x["heat_kw"] for x in plan_from_dump(d).hours] == [x["heat_kw"] for x in make_plan(hours, model, [room], 20.5, 0, running=False).hours]



def test_filled_gaps_in_two_periods_are_told_apart() -> None:
    """0.100.6: to fyldte huller, ét før og ét efter en blokering, stod som »kører uden stop kl. 12–07« – hen over de timer,
    hvor varmepumpen er slukket."""
    from custom_components.varmemodel.planner import gap_text

    lab = lambda ts: f"{'i morgen ' if ts >= 24 * 3600 else ''}kl. {ts // 3600 % 24:02d}"  # noqa: E731
    hs = hours(32)
    assert gap_text({12}, hs, lab) == "kl. 12–13" and gap_text({12, 13, 14}, hs, lab) == "kl. 12–15"
    assert gap_text({12, 30}, hs, lab) == "kl. 12–13 og i morgen kl. 06–07"
    assert gap_text({3, 4, 9, 12}, hs, lab) == "kl. 03–05, kl. 09–10 og kl. 12–13"

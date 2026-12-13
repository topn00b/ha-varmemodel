"""Kalibreringen skal finde de tal, de kunstige data er lavet med."""

from __future__ import annotations

import math
import random

from custom_components.varmemodel.calibration import (
    heat_days,
    Hour,
    Slot,
    calibrate,
    fit_cooling,
    fit_floor,
    fit_flow,
    fit_heat_loss,
    floor_mid,
    floor_series,
    fit_lift,
    fit_power,
    frost_cycles,
    frost_fade,
    guard,
    ice_watch,
    kw_at,
    lift_for,
    lift_levels,
    plan_cop,
    quantile,
    theil_sen,
)

H_TRUE = 90.0  # W/K
G_TRUE = 300.0  # W
A, B, C = 6.0, 0.09, -0.10  # COP = A + B·ude + C·fremløb
K_TRUE = 0.25
C0, C1 = 34.5, -0.58


def synth(days: int = 50, seed: int = 1) -> list[Hour]:
    rnd = random.Random(seed)
    hours = []
    for i in range(days * 24):
        day = i // 24
        t_out = 6 + 5 * math.sin(day / 6) + 2 * math.sin(i / 24 * 2 * math.pi) + rnd.gauss(0, 0.3)
        t_in = 20.5 + rnd.gauss(0, 0.1)
        q = max(0.0, (H_TRUE * (t_in - t_out) - G_TRUE) / 1000 + rnd.gauss(0, 0.05))
        offset = rnd.choice([-1, 0, 2, 5])
        t_flow = C0 + C1 * t_out + offset
        cop = A + B * t_out + C * t_flow + rnd.gauss(0, 0.05)
        hours.append(Hour(ts=1_700_000_000 + i * 3600, q=q, e=q / cop, t_out=t_out, t_in=t_in, t_flow=t_flow,
                          comp=60, dhw=0, defrost=0))
    return hours


def test_theil_sen_and_quantile() -> None:
    a, b = theil_sen([0, 1, 2, 3, 100], [1, 3, 5, 7, -50])  # én vild måling påvirker ikke
    assert abs(b - 2) < 1e-9 and abs(a - 1) < 1e-9
    assert quantile([1, 2, 3, 4, 5], 0.5) == 3


def test_heat_loss_recovers_h_and_gains() -> None:
    f = fit_heat_loss(synth())
    assert f.source == "fit"
    assert abs(f.value - H_TRUE) < 5
    assert abs(f.extra["gains_w"] - G_TRUE) < 80


def test_heat_loss_needs_spread() -> None:
    flat = [Hour(ts=i * 3600, q=1.5, t_out=5.0, t_in=20.5) for i in range(24 * 40)]
    f = fit_heat_loss(flat)
    assert f.value is None and f.source == "fallback"


def test_heat_loss_assumes_typical_indoor_when_missing() -> None:
    hours = synth()
    for h in hours[: len(hours) // 2]:
        h.t_in = None
    f = fit_heat_loss(hours)
    assert f.source == "fit" and f.extra["hours_with_assumed_indoor"] > 0


def test_flow_learned_from_measured_flow() -> None:
    """Det lærte fremløb: målt fremløb ved ren rumvarme mod udetemperatur (medianen af de tilfældige tillæg er 1)."""
    hs = synth()
    for h in hs:
        h.t_flow = C0 + C1 * h.t_out + (1.0 if h.ts % 7200 else 0.0)
    f = fit_flow(hs)
    assert abs(f.value - (C0 + 1.0)) < 0.2 and abs(f.extra["slope"] - C1) < 0.05
    # Varmt vand og korte kørsler tæller ikke med
    for h in hs:
        h.dhw = 10
    assert fit_flow(hs).value is None


def test_flow_learned_is_not_an_echo_of_the_control() -> None:
    """Timer, hvor styringen selv satte fremløbet, tæller ikke med i husets eget fremløb: ellers lærer loftet af det fremløb,
    det selv har holdt nede, og falder for hver kalibrering (koldt vejr kom samtidig med styringen, så de timer vejer tungt)."""
    t0 = 1_700_000_000
    # Huset selv: 35 °C ved 0 °C ude, −0,5 °C pr. grad – mildt vejr (2 … 14 °C)
    hs = [Hour(ts=t0 + i * 3600, q=4.0, t_out=2 + i % 13, t_flow=35 - 0.5 * (2 + i % 13), comp=60, dhw=0) for i in range(78)]
    cut = t0 + 78 * 3600
    # Styringen: 30 °C uanset vejret – og det er blevet koldt (−2 … 2 °C)
    hs += [Hour(ts=cut + i * 3600, q=4.0, t_out=-2 + i % 5, t_flow=30.0, comp=60, dhw=0) for i in range(60)]
    echo = fit_flow(hs)
    own = fit_flow(hs, skip=[(cut + 1200, None)])  # styringen begyndte 20 min. inde i timen: hele timen tæller som styret
    assert abs(own.value - 35.0) < 0.05 and abs(own.extra["slope"] + 0.5) < 0.01
    assert own.n == 78 and own.extra["own_control_hours_left_out"] == 60
    assert echo.value < own.value - 1 and "own_control_hours_left_out" not in echo.extra
    # En afsluttet periode: kun de timer, den rører, udelades
    part = fit_flow(hs, skip=[(cut, cut + 10 * 3600)])
    assert part.n == 78 + 50 and part.extra["own_control_hours_left_out"] == 10
    # For få timer uden egen styring: ingen ny værdi (den seneste beholdes af kalibreringens vagt), og noten siger hvorfor
    few = fit_flow(hs, skip=[(t0 + 10 * 3600, None)])
    assert few.value is None and few.n == 10 and "egen styring" in few.note
    assert "egen styring" not in fit_flow(hs[:10]).note


def test_cooling_time_constant() -> None:
    tau = 400.0
    hours, t_in = [], 21.0
    for i in range(24 * 10):
        heating = (i % 24) < 10
        t_out = 3.0
        t_in = t_in + (0.06 if heating else -(t_in - t_out) / tau)
        hours.append(Hour(ts=i * 3600, q=3.0 if heating else 0.0, t_out=t_out, t_in=t_in))
    f = fit_cooling(hours)
    assert f.source == "fit" and abs(f.value - tau) < 40


def test_calibrate_returns_all_keys() -> None:
    res = calibrate(synth())
    assert set(res) == {"heat_loss", "emission", "max_power", "min_power", "flow_learned", "floor", "defrost", "cooling",
                        "wind_effect"}
    assert res["emission"].value is not None


def test_guard_limits_and_cold_weather() -> None:
    v, note = guard(120.0, 100.0, (0.0, 10.0), (0.0, 10.0))
    assert v == 110.0 and "10" in note
    v, note = guard(105.0, 100.0, (0.0, 10.0), (0.0, 10.0))
    assert v == 105.0 and note == "ok"
    # Koldere vejr end før: må flytte sig 30 %
    v, note = guard(125.0, 100.0, (-6.0, 10.0), (0.0, 10.0))
    assert v == 125.0 and note == "koldere vejr"
    v, _ = guard(None, 100.0, (None, None), (0.0, 10.0))
    assert v == 100.0
    v, note = guard(50.0, None, (0.0, 1.0), (None, None))
    assert v == 50.0 and note == "ny"


def test_steady_slots_skip_start_and_stop_at_defrost() -> None:
    from custom_components.varmemodel.calibration import steady_slots

    t0 = 1_700_000_100  # ikke på en 5-minutters grænse
    five = {t: {"q": 0.3, "e": 0.1, "t_out": 5.0, "t_flow": 33.0} for t in range(1_699_999_800, t0 + 7200, 300)}
    comp = [(t0, t0 + 3600)]
    defrost = [(t0 + 2400, t0 + 2700)]
    sl = steady_slots(five, comp, defrost, [])
    # Første portion starter tidligst 10 min efter start, og ingen portion overlapper afrimningen
    assert sl[0].ts >= t0 + 600
    assert all(not (s.ts < t0 + 2700 and s.ts + 300 > t0 + 2400) for s in sl)
    # Efter afrimningen ventes igen 10 minutter
    after = [s for s in sl if s.ts >= t0 + 2700]
    assert after and after[0].ts >= t0 + 2700 + 600


def test_cop_steady_recovers_coefficients() -> None:
    from custom_components.varmemodel.calibration import Slot, fit_cop_steady

    rnd = random.Random(3)
    slots = []
    for i in range(600):
        u = rnd.uniform(-3, 10)
        f = 30 + rnd.uniform(-3, 6) - 0.5 * u
        cop = 4.0 + 0.15 * u - 0.04 * f + rnd.gauss(0, 0.05)
        q = rnd.uniform(0.25, 0.45)  # effekt uafhængig af COP
        slots.append(Slot(i * 300, q, q / cop, u, f, 20.0 + (i % 6) * 5))
    fit = fit_cop_steady(slots)
    assert fit.extra["c_source"] == "fit"
    assert abs(fit.extra["c"] + 0.04) < 0.01
    # ingen effektafhængighed i dataene: kurven er flad (0.76.0: effekten står i kurven, det rette led er altid 0)
    assert fit.extra["d"] == 0.0 and all(abs(k["d"]) < 0.03 for k in fit.extra["knots"])
    assert abs(fit.value - (4.0 - 0.04 * 35)) < 0.08
    assert fit.extra["c_ci95"][0] < -0.04 < fit.extra["c_ci95"][1]


def _hump(el_kw: float) -> float:
    """Kunstig varmepumpe: bedst ved 1,0 kW el, ringere i begge ender (fast elforbrug i bunden, kompressoren i toppen)."""
    return -0.6 * (1.0 - el_kw) / 0.5 if el_kw < 1.0 else -0.35 * (el_kw - 1.0)


def _hump_slots(noise: float, seed: int = 5, n_runs: int = 80, ref: float | None = None) -> list:
    from custom_components.varmemodel.calibration import Slot

    rnd = random.Random(seed)
    slots = []
    for r in range(n_runs):
        el = rnd.choice([0.5, 0.7, 1.0, 1.3, 1.7, 2.2]) * rnd.uniform(0.93, 1.07)  # kørslens el-effekt (kW)
        u = rnd.uniform(-3, 9)
        for j in range(12):
            f = 27 + 2.5 * el + rnd.uniform(-1.5, 1.5)  # højere effekt = varmere fremløb
            cop = 5.6 + 0.15 * u - 0.09 * f + _hump(el)
            e = el / 12
            q = e * cop * (1 + rnd.gauss(0, noise))  # varmemålingen støjer – el gør ikke
            slots.append(Slot(r * 86400 // 4 + j * 300, q, e, u, f, 15.0 + 5 * j, None, None if ref is None else e * cop * ref))
    return slots


def test_cop_curve_follows_the_electric_power_not_the_noise_in_the_heat() -> None:
    """0.76.0: effektens virkning læres som en kurve over EL-effekten. Støj i varmemålingen står på begge sider af COP =
    varme ÷ el; lagt på den målte varme giver den et falsk »høj effekt = høj COP«. Kurven finder den rigtige form – bedst
    midt i området, ringere i begge ender – også med 15 % støj i varmen."""
    from custom_components.varmemodel.calibration import curve_at, curve_of, fit_cop_steady, wls_cluster

    slots = _hump_slots(0.15)
    fit = fit_cop_steady(slots)
    kn = fit.extra["knots"]
    assert len(kn) == 5 and fit.extra["c_source"] == "fit" and abs(fit.extra["c"] + 0.09) < 0.03
    curve = curve_of(fit.extra)
    best = curve_at(curve, 1.0)
    # formen: laveste og højeste effekt ligger under midten – som den kunstige varmepumpe er lavet
    assert abs((curve_at(curve, 0.5) - best) + 0.6) < 0.2 and abs((curve_at(curve, 2.2) - best) + 0.42) < 0.2
    assert max(kn, key=lambda k: k["cop"])["el"] in (kn[1]["el"], kn[2]["el"])
    # hvert trin viser, hvad det hviler på: kørsler, varme, fremløb og COP med usikkerhed
    assert all(k["kørsler"] >= 5 and k["se"] > 0 and k["kw"] > 0 and 27 < k["fremløb"] < 34 for k in kn)
    # det gamle effektled (pr. kW målt varme, vægtet efter varme) bliver positivt af støjen alene – det, kurven afløser
    y = [x.q / x.e for x in slots]
    res = wls_cluster([[1.0, x.t_out, x.t_flow, x.q * 12] for x in slots], y, [x.q for x in slots], [x.ts // 3600 for x in slots])
    assert res and res[0][3] > 0.1
    # med få kørsler pr. trin bruges færre knæk – og med for få slet ingen kurve (ét knæk = intet effektled)
    assert len(fit_cop_steady(_hump_slots(0.05, n_runs=24)).extra["knots"]) < 5


def test_cop_curve_gives_the_cop_for_a_heat_output() -> None:
    """Kurven står i el-effekt, planen regner i varme: ``curve_cop`` finder den COP, hvor el-effekten netop er varme ÷ COP –
    nøjagtigt på hvert stykke, og fladt uden for de yderste knæk."""
    from custom_components.varmemodel.calibration import curve_at, curve_cop, model_cop

    knots = ((0.5, -0.4), (1.0, 0.2), (1.3, 0.0), (2.2, -0.2))
    for base in (2.6, 3.2, 4.1):
        for p in (0.8, 1.4, 1.7, 2.9, 3.4, 3.9, 4.6, 6.5, 9.0):
            cop = curve_cop(base, p, knots)
            assert abs(cop - (base + curve_at(knots, p / cop))) < 1e-9
    assert curve_cop(3.0, 0.5, knots) == 2.6 and curve_cop(3.0, 20.0, knots) == 2.8 and curve_cop(0.5, 1.0, knots) == 1.2
    assert curve_cop(3.0, 2.0, ()) == 3.0 and curve_at((), 1.0) == 0.0
    # modellens COP for en målt portion: el-effekten kendes og bruges direkte; ellers findes den af varmen
    ex = {"a": 3.0, "b": 0.1, "c": -0.05, "d": 0.0, "knots": [{"el": x, "d": v} for x, v in knots]}
    assert abs(model_cop(ex, 2.0, 30.0, 3.5, 1.0) - (3.0 + 0.2 - 1.5 + 0.2)) < 1e-9
    assert abs(model_cop(ex, 2.0, 30.0, 3.5) - curve_cop(3.0 + 0.2 - 1.5, 3.5, knots)) < 1e-9
    # en ældre model uden kurve regnes, som den blev lært
    assert model_cop({"a": 3.0, "b": 0.1, "c": -0.05, "d": 0.1}, 2.0, 30.0, 4.0) == 3.0 + 0.2 - 1.5 + 0.4


def test_cop_curve_shows_the_control_meter_where_it_has_measured() -> None:
    """Har portionerne en kontrolmåling (en energimåler i gulvkredsen), står dens forhold til portionernes varme ved hvert
    trin – i forhold til forholdet i alt, og kun hvor den har målt ved den effekt. Et døgn, hvor måleren ikke målte det samme
    vand, tælles ikke."""
    from custom_components.varmemodel.calibration import fit_cop_steady

    slots = _hump_slots(0.03, ref=1.04)
    fit = fit_cop_steady(slots)
    assert fit.extra["kontrol"] == {"forhold": 1.04, "døgn": 20, "døgn_udeladt": 0}
    assert all(abs(k["kontrol"] - 1.0) < 0.01 and k["kontrol_kørsler"] >= 1 for k in fit.extra["knots"])
    # kontrolmåleren har kun målt fra 0,9 kW el og op: det laveste trin står uden kontrol
    lo = fit.extra["knots"][0]["el"]
    part = [x if x.e * 12 > 0.9 else type(x)(x.ts, x.q, x.e, x.t_out, x.t_flow, x.run_min, None, None) for x in slots]
    kn = fit_cop_steady(part).extra["knots"]
    assert kn[0]["el"] == lo and "kontrol" not in kn[0] and "kontrol" in kn[-1]
    # … og et døgn med en måler, der viste 60 % for meget, udelades
    day0 = min(x.ts for x in slots) // 86400
    bad = [type(x)(x.ts, x.q, x.e, x.t_out, x.t_flow, x.run_min, None, x.qr * 1.6) if x.ts // 86400 == day0 else x for x in slots]
    ex = fit_cop_steady(bad).extra
    assert ex["kontrol"]["døgn_udeladt"] == 1 and abs(ex["kontrol"]["forhold"] - 1.04) < 0.005
    # uden kontrolmåling: intet om den
    assert fit_cop_steady(_hump_slots(0.03)).extra["kontrol"] is None


def test_daily_cop_and_expected_steady() -> None:
    from custom_components.varmemodel.calibration import Fit, daily_cop

    hours = [Hour(ts=i * 3600, q=3.0, e=1.0, t_out=5.0, t_flow=33.0, dhw=0) for i in range(48)]
    hours[5].dhw, hours[5].e = 30, 2.0  # én time varmt vand med dårlig COP
    day_of = lambda ts: "d1" if ts < 24 * 3600 else "d2"  # noqa: E731
    steady = Fit(3.0, 100, extra={"a": 3.0, "b": 0.0, "c": 0.0})
    d = daily_cop(hours, day_of, steady, ["d1"])
    assert d["heat_kwh"] == 72.0 and d["el_kwh"] == 25.0
    assert d["cop"] == round(72 / 25, 2) and d["cop_without_dhw"] == 3.0
    assert d["expected_steady"] == 3.0 and d["vs_steady_pct"] == 0.0
    assert daily_cop(hours, day_of, steady, ["d3"]) is None
    # 0.71.0: timernes varme i en anden enhed end modellens (rørfølere mod varmemåler) – modellen omregnes med forholdet
    u = daily_cop(hours, day_of, steady, ["d1"], 1.1)
    assert u["cop"] == d["cop"] and abs(u["expected_steady"] / d["expected_steady"] - 1.1) < 0.01
    assert abs((1 + u["vs_steady_pct"] / 100) * 1.1 - (1 + d["vs_steady_pct"] / 100)) < 0.01


def test_weather_recovers_wind_and_sun() -> None:
    from custom_components.varmemodel.calibration import fit_weather

    rnd = random.Random(7)
    hours = []
    w_true, s_true = 0.03, 0.8  # 3 % pr. m/s, 0,8 kW sol ved klar himmel
    for i in range(24 * 90):
        day = i // 24
        t_out = 5 + 4 * math.sin(day / 5) + rnd.gauss(0, 0.3)
        wind = max(0.0, 4 + 3 * math.sin(day / 3.3) + rnd.gauss(0, 0.5))
        cloud = rnd.choice([10, 50, 95])
        uv = 1.0 if 8 <= i % 24 < 16 else 0.0
        sun = (1 - cloud / 100) if uv else 0.0
        q = max(0.0, H_TRUE / 1000 * (20.5 - t_out) * (1 + w_true * wind) - 0.2 - s_true * sun + rnd.gauss(0, 0.03))
        hours.append(Hour(ts=i * 3600, q=q, t_out=t_out, t_in=20.5, wind=wind, cloud=cloud, uv=uv, wind_u=0.0, wind_v=wind))
    f = fit_weather(hours)
    assert f.source == "fit"
    assert abs(f.value - w_true * 100) < 0.6
    assert abs(f.extra["sun_kw_clear"] - s_true) < 0.15


def test_weather_waits_for_data() -> None:
    from custom_components.varmemodel.calibration import fit_weather

    f = fit_weather([Hour(ts=i * 3600, q=1.0, t_out=5.0, t_in=20.0) for i in range(24 * 60)])
    assert f.value is None and "vejrdata" in f.note


def test_wind_sector_from_vector() -> None:
    from custom_components.varmemodel.calibration import wind_sector

    assert wind_sector(0.0, 5.0) == "N"  # vind fra nord
    assert wind_sector(5.0, 0.0) == "Ø"
    assert wind_sector(-3.5, -3.5) == "SV"
    assert wind_sector(0.1, 0.1) is None


def test_room_model_recovers_cooling_and_skips_airing() -> None:
    from custom_components.varmemodel.calibration import RoomHour, fit_room

    rnd = random.Random(11)
    b_true, a_true = 0.005, 0.03  # 1/time og °C pr. kWh
    t = 20.5
    hours = []
    for i in range(24 * 40):
        t_out = 4 + 4 * math.sin(i / 70)
        q = 4.0 if (i % 24) < 8 else 0.0
        aired = (i % 97) == 0
        t = t + a_true * q + b_true * (t_out - t) + rnd.gauss(0, 0.01) - (0.8 if aired else 0.0)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, q=q, aired=aired))
    f = fit_room(hours)
    assert f.source == "fit"
    assert abs(f.value - b_true * 20) < 0.02
    assert f.extra["aired_blocks_skipped"] > 0


def test_detect_airing() -> None:
    from custom_components.varmemodel.calibration import detect_airing

    pts = [(i * 300, 21.0) for i in range(12)] + [(12 * 300, 20.6), (13 * 300, 20.5)]
    hours = detect_airing(pts)
    assert {0, 3600, 7200, 10800} <= hours and 14400 not in hours
    assert not detect_airing([(i * 300, 21.0 - i * 0.01) for i in range(24)])


def test_room_model_adds_recent_source_when_it_matters() -> None:
    """En ny varmekilde med kun få dages data tages med for det rum, den tydeligt varmer."""
    from custom_components.varmemodel.calibration import RoomHour, fit_room

    rnd = random.Random(5)
    t = 20.0
    hours = []
    n = 24 * 50
    for i in range(n):
        t_out = 4 + 3 * math.sin(i / 60)
        floor = 4.0 if (i % 24) < 8 else 0.0
        new = 1.0 if (i % 17) < 5 else 0.0  # ny kilde (uregelmæssig), kun data de sidste 8 døgn
        known = i >= n - 24 * 8
        t = t + 0.01 * floor + 0.08 * new + 0.005 * (t_out - t) + rnd.gauss(0, 0.01)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, inputs={"Gulv": floor, "Ny": new if known else None}))
    f = fit_room(hours)
    assert f.source == "fit"
    assert "Ny" in f.extra["sources"] and f.extra["sources_added_recent"] == ["Ny"]
    assert abs(f.extra["sources"]["Ny"]["total"] - 0.08) < 0.03


def test_room_model_adds_recent_neighbour() -> None:
    """En nabozone med kort historik tages med, når den tydeligt påvirker rummet."""
    from custom_components.varmemodel.calibration import RoomHour, fit_room

    rnd = random.Random(9)
    t, hours, n = 20.0, [], 24 * 50
    for i in range(n):
        t_out = 4 + 3 * math.sin(i / 60)
        nb = 23 + 3 * math.sin(i / 7)
        q = 4.0 if (i % 24) < 8 else 0.0
        t = t + 0.01 * q + 0.004 * (t_out - t) + 0.05 * (nb - t) + rnd.gauss(0, 0.01)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, q=q, neighbours={"Trappe": nb if i >= n - 24 * 8 else None}))
    f = fit_room(hours)
    assert f.source == "fit" and "Trappe" in (f.extra["neighbours"] or {})


def test_validate_room_gives_honest_precision() -> None:
    """Afprøvningen kører modellen 6 timer frem med målt tilførsel: lille fejl for en god model, skævhed for en forkert."""
    from dataclasses import replace

    from custom_components.varmemodel.calibration import RoomHour, fit_room, validate_room

    rnd = random.Random(5)
    b_true, a_true = 0.005, 0.03
    t = 20.5
    hours = []
    for i in range(24 * 40):
        t_out = 4 + 4 * math.sin(i / 70)
        q = 4.0 if (i % 24) < 8 else 0.0
        t = t + a_true * q + b_true * (t_out - t) + rnd.gauss(0, 0.01)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, q=q))
    f = fit_room(hours)
    v = validate_room(hours, f)
    assert v is not None and v["n"] > 100
    assert v["rmse"] < 0.1 and abs(v["bias"]) < 0.05
    # En model med for lidt varme pr. kWh ventes for kold: rummet bliver »over«, og fejlen vokser
    weak = replace(f, extra={**f.extra, "sources": {k: {**s, "now": s["now"] / 2, "delayed": s["delayed"] / 2} for k, s in f.extra["sources"].items()}})
    w = validate_room(hours, weak)
    assert w["bias"] > 0.05 and w["rmse"] > v["rmse"]


def test_plant_room_loss_is_subtracted_before_house_fit() -> None:
    """Varmecentralens faste tab trækkes fra varmen, så husets eget varmetab bliver mindre."""
    hs = []
    for i in range(48 * 12):
        t_out = 2 + (i // 48) % 6 * 1.5
        t_plant = 22.0 + ((i // 48) % 3) * 0.5
        q = (70 * (21 - t_out) + 30 * (t_plant - 9) - 200) / 1000
        hs.append(Hour(ts=i * 3600, q=q, t_out=t_out, t_in=21.0, t_plant=t_plant))
    plain = fit_heat_loss(hs)
    split = fit_heat_loss(hs, plant_w_k=30, ground=9)
    assert abs(split.value - 70) < 1.5
    assert plain.extra["gains_w"] < split.extra["gains_w"]  # uden leddet ender tabet i den gratis varme
    ex = split.extra
    assert ex["plant_room_w_k"] == 30 and ex["plant_room_loss_kwh_day"] > 9
    assert ex["plant_room_free_fit"]["usable"] is False


def test_cop_today_breakdown():
    """Dagens COP: samlet, uden varmt vand, stabil drift og tab ved opstart (ekspertmetoden)."""
    from custom_components.varmemodel.calibration import cop_today

    t0 = 1_700_000_100 // 300 * 300
    five = {}
    # 2 timers drift: første 10 min opstart (COP 2), derefter stabilt COP 3; sidste 30 min varmt vand (COP 2)
    for i in range(24):
        t = t0 + i * 300
        if i < 2:
            q, e = 0.2, 0.1
        elif i >= 18:
            q, e = 0.2, 0.1
        else:
            q, e = 0.3, 0.1
        five[t] = {"q": q, "e": e, "t_out": 2.0, "t_flow": 33.0}
    comp = [(t0, t0 + 24 * 300)]
    dhw = [(t0 + 18 * 300, t0 + 24 * 300)]
    d = cop_today(five, comp, [], dhw, None)
    assert d is not None
    assert d["cop_steady"] == 3.0
    assert d["dhw_el_kwh"] == 0.6
    # uden varmt vand: (2·0,2 + 16·0,3) / 1,8 = 2,89 → tab mod stabil ≈ 3,7 %
    assert abs(d["cop_without_dhw"] - 2.89) < 0.01
    assert 3 < d["loss_start_defrost_pct"] < 4.5
    assert d["dhw_effect_pct"] > 0
    assert cop_today({}, [], [], [], None) is None


def test_cop_loss_same_method_as_today():
    """14-dages-tallet og COP i dag regnes ens: rumvarme mod målt stabil drift."""
    from custom_components.varmemodel.calibration import Fit, cop_today, fit_cop_loss

    t0 = 1_700_000_100 // 300 * 300
    five = {t0 + i * 300: {"q": 0.2 if i < 2 else 0.3, "e": 0.1, "t_out": 2.0, "t_flow": 33.0} for i in range(24)}
    comp = [(t0, t0 + 24 * 300)]
    f = fit_cop_loss(Fit(None), five, comp, [], [])
    assert f.value == cop_today(five, comp, [], [], None)["loss_start_defrost_pct"]
    assert f.value > 0


def test_room_fit_recovers_true_coefficients() -> None:
    """Rummodellen: ændringen og tilførslen dækker de samme 6 timer – ingen systematisk underskydning (før 0.10.0: ca. 17 %)."""
    import random as _r

    from custom_components.varmemodel.calibration import RoomHour, fit_room

    rnd = _r.Random(3)
    cool, heat = 0.010, 0.050
    t, hs = 20.0, []
    for i in range(24 * 40):
        q = 3.0 if (i % 24) in range(2, 8) or rnd.random() < 0.15 else 0.0
        t_out = 3.0 + 4 * __import__("math").sin(i / 30)
        hs.append(RoomHour(ts=1_700_000_000 + i * 3600, t_room=round(t, 3), t_out=t_out, inputs={"A": q}))
        t = t + heat * q + cool * (t_out - t)
    f = fit_room(hs)
    src = f.extra["sources"]["A"]
    assert abs(f.value / 20 - cool) / cool < 0.08
    assert abs(src["now"] - heat) / heat < 0.08 and abs(src["delayed"]) < 0.25 * heat


def test_room_fit_skips_block_when_hour_before_lacks_temperature() -> None:
    """Mangler timen før blokken en rumtemperatur, springes blokken over (0.10.0 fejlede på None)."""
    from custom_components.varmemodel.calibration import RoomHour, fit_room

    hs = [RoomHour(ts=1_700_000_000 + i * 3600, t_room=None if i % 7 == 0 else 20.0 + 0.1 * (i % 5), t_out=3.0, inputs={"A": 1.0})
          for i in range(24 * 20)]
    fit_room(hs)  # må ikke fejle


ICE_COP = {"a": 4.0, "b": 0.1, "c": -0.04, "d": 0.0}  # modellen ved 0,5 °C ude og 33 °C fremløb: COP 2,73


def _cycle(t0: int, ratios: list[float]) -> list[Slot]:
    """Portionerne i én driftscyklus: afrimningen slutter ved ``t0``, første portion 10 min. efter, én pr. 5 min. med den
    givne ydelse i forhold til modellen."""
    return [Slot(ts=t0 + 600 + 300 * i, q=0.4, e=0.4 / (2.73 * r), t_out=0.5, t_flow=33.0, run_min=10 + 5 * i) for i, r in enumerate(ratios)]


def _cycles(start: int, levels: list[float], minutes: int = 50) -> list[Slot]:
    """En række cyklusser efter hinanden med hver sit niveau (ydelse i forhold til modellen) – med rim, der sætter sig."""
    out: list[Slot] = []
    for i, lv in enumerate(levels):
        out += _cycle(start + i * minutes * 60, [lv, lv, lv, lv * 0.95, lv * 0.9, lv * 0.85])
    return out


def test_frost_cycles_from_steady_slots() -> None:
    """Driftscyklusser ud fra portionerne: start ved afrimningens slut, længde, og ydelsen i forhold til husets egen
    COP-model – den rene flade (første 15 min.), slutningen (sidste 10 min.) og hele cyklussen."""
    t0 = 1_795_000_200
    slots = _cycle(t0, [1.10, 1.05, 1.00, 0.95, 0.80, 0.70]) + _cycle(t0 + 3600, [0.90, 0.88, 0.86]) + _cycle(t0 + 7200, [1.0, 1.0])
    cy = frost_cycles(slots, ICE_COP)
    assert len(cy) == 2  # to portioner (10 min.) er for lidt til en cyklus
    assert cy[0]["t"] == t0 and cy[0]["min"] == 40 and cy[0]["til"] == t0 + 600 + 6 * 300 and cy[0]["n"] == 6
    assert abs(cy[0]["ren"] - 1.05) < 0.005 and abs(cy[0]["slut"] - 0.75) < 0.005 and abs(cy[0]["snit"] - 0.975) < 0.005
    assert cy[0]["ude"] == 0.5 and cy[0]["kw"] == 4.8
    assert abs(cy[1]["ren"] - 0.88) < 0.005 and cy[1]["t"] == t0 + 3600
    assert frost_cycles(slots, None) == [] and frost_cycles(slots, {}) == []  # uden husets COP-model kan intet vurderes


def test_ice_watch_compares_with_the_house_itself() -> None:
    """Isvagten: lav er en cyklus, der er ringere end ni ud af ti af husets egne tidligere. Enkelte lave cyklusser er
    almindelige; tre i træk vises som »følg«, og først når det har varet seks timer uafbrudt, er det »is«."""
    now = 1_795_600_000
    day = 86400
    # 40 tidligere cyklusser over ti døgn: fire lidt lave (0,90) og resten 0,96–1,08 – husets normale spredning
    ref = _cycles(now - 11 * day, [0.90] * 4 + [0.96 + 0.01 * (i % 13) for i in range(36)], minutes=6 * 60)
    few = frost_cycles(_cycles(now - 2 * day, [1.0] * 5), ICE_COP)
    assert ice_watch(few, now)["status"] == "learning" and ice_watch(few, now)["bounds"] is None
    ok = frost_cycles(ref + _cycles(now - 4 * 3600, [1.02, 0.80, 1.01]), ICE_COP)
    w = ice_watch(ok, now)
    assert w["status"] == "ok" and w["low_run"] == 0 and w["ref_n"] == 40 and 0.89 < w["bounds"]["ren_low"] < 0.97
    assert abs(w["bounds"]["ren_normal"] - 1.01) < 0.03 and len(w["cycles"]) == 8 and abs(w["ren"] - 1.01) < 0.005
    # tre lave i træk (to driftstimer): følg – en enkelt normal cyklus bryder løbet
    watch = ice_watch(frost_cycles(ref + _cycles(now - 3 * 3600, [0.80, 0.78, 0.76]), ICE_COP), now)
    assert watch["status"] == "watch" and watch["low_run"] == 3 and watch["low_hours"] == 2.0 and watch["since"] == now - 3 * 3600
    broken = ice_watch(frost_cycles(ref + _cycles(now - 4 * 3600, [0.80, 0.78, 1.00, 0.76]), ICE_COP), now)
    assert broken["status"] == "ok" and broken["low_run"] == 1
    # lave cyklusser i træk i seks driftstimer: is – også hen over en pause (rød periode), for isen forsvinder ikke af den
    low9 = [0.85, 0.82, 0.80, 0.78, 0.76, 0.75, 0.74, 0.72, 0.72]
    ice = ice_watch(frost_cycles(ref + _cycles(now - 8 * 3600, low9), ICE_COP), now)
    assert ice["status"] == "ice" and ice["low_run"] == 9 and ice["low_hours"] == 6.0
    before = ice_watch(frost_cycles(ref + _cycles(now - 26 * 3600, low9[:5]), ICE_COP), now - 22 * 3600)  # før pausen: følg
    assert before["status"] == "watch" and before["low_run"] == 5
    split = frost_cycles(ref + _cycles(now - 26 * 3600, low9[:5]) + _cycles(now - 4 * 3600, low9[5:]), ICE_COP)
    assert ice_watch(split, now, before["bounds"])["status"] == "ice"
    assert ice_watch(split[:-1], now, before["bounds"])["status"] == "watch"


def test_ice_watch_holds_its_bounds_through_a_long_episode() -> None:
    """En lang tilisning må ikke selv flytte grænsen for, hvad der er lavt: grænserne fra løbets start holdes fast."""
    now = 1_795_600_000
    day = 86400
    ref = _cycles(now - 12 * day, [0.96 + 0.01 * ((i + 5) % 13) for i in range(40)], minutes=6 * 60)
    start = ice_watch(frost_cycles(ref + _cycles(now - 3 * 3600, [0.84, 0.83, 0.82]), ICE_COP), now)
    assert start["status"] == "watch"
    # to døgn senere: 55 lave cyklusser ligger nu blandt de »tidligere« – uden hukommelse ville mange af dem ikke være lave
    later = now + 2 * day
    long_ = frost_cycles(ref + _cycles(now - 3 * 3600, [0.84 - 0.001 * i for i in range(58)]), ICE_COP)
    free = ice_watch(long_, later)
    held = ice_watch(long_, later, start["bounds"])
    assert held["status"] == "ice" and held["low_run"] == 58 and held["bounds"] == start["bounds"]
    assert free["bounds"]["ren_low"] < start["bounds"]["ren_low"]  # grænsen ville være gledet ned


def test_what_a_defrost_takes_from_the_floor_water() -> None:
    """Under en afrimning er fremløbet koldere end returen: varmen til at smelte rimen tages fra gulvvandet, og
    varmemåleren tæller ikke baglæns. Den regnes af vandets flow × (frem − retur) – flowet skønnet af varmeeffekten ÷
    (frem − retur) lige før afrimningen. 15 l/min og 5 K = 5,23 kW før; under afrimningen −8 K i 3 min. = −0,42 kWh."""
    from custom_components.varmemodel.calibration import defrost_cost

    t0 = 1_000_000 * 300  # en afrimning på en 5-min.-grænse
    flow = [(t0 - 3600.0, 35.0), (t0 + 0.0, 22.0), (t0 + 180.0, 31.0), (t0 + 240.0, 35.0)]
    ret = [(t0 - 3600.0, 30.0), (t0 + 200.0, 30.0), (t0 + 400.0, 30.0)]
    lpm, c = 15.0, 4.186 / 60
    five = {t0 - 300: {"q": lpm * c * 5.0 / 12}, t0 - 600: {"q": lpm * c * 5.0 / 12}}
    res = defrost_cost([(t0, t0 + 180.0)], flow, ret, five)
    assert len(res) == 1 and res[0]["min"] == 3.0 and abs(res[0]["flow"] - 15.0) < 0.1
    assert abs(res[0]["q"] - lpm * c * 8.0 * 180 / 3600) < 0.01 and res[0]["til"] == t0 + 180  # fremløbet er varmest igen ved afrimningens slut
    # fremløbet er stadig koldere end returen et minut efter: halen tælles med, til det vender
    slow = [(t0 - 3600.0, 35.0), (t0 + 0.0, 22.0), (t0 + 180.0, 28.0), (t0 + 240.0, 35.0)]
    r2 = defrost_cost([(t0, t0 + 180.0)], slow, ret, five)
    assert abs(r2[0]["q"] - lpm * c * (8.0 * 180 + 2.0 * 60) / 3600) < 0.01 and r2[0]["til"] == t0 + 240
    # uden drift lige før (fx efter varmt vand) kan flowet ikke skønnes: afrimningen springes over
    assert defrost_cost([(t0, t0 + 180.0)], flow, ret, {}) == []
    assert defrost_cost([(t0, t0 + 180.0)], flow, ret, {t0 - 300: {"q": 0.01}}) == []
    # for få målinger under afrimningen: springes over
    assert defrost_cost([(t0, t0 + 180.0)], [(t0 - 3600.0, 35.0)], [(t0 - 3600.0, 30.0)], five) == []


def test_frost_price_per_outdoor_band() -> None:
    """Rimens pris til planen: afrimninger pr. kWh varme for hvert udebånd × det, en afrimning tager fra vandet – som
    forskel til gennemsnittet, husets modeller allerede har i sig. Under 1 i rimvejr, over 1 i mildt vejr."""
    from custom_components.varmemodel.calibration import fit_defrost, frost_points

    hours = []
    for i in range(60):  # 20 timer ved −1 °C (hver time en afrimning), 20 ved 1,5 °C (hver anden), 20 ved 8 °C (ingen)
        t_out, df = ((-1.0, 1), (1.5, i % 2), (8.0, 0))[i // 20]
        hours.append(Hour(ts=i * 3600, q=4.0, e=1.5, t_out=t_out, t_in=21.0, t_flow=34.0, comp=60, dhw=0, defrost=df))
    f = fit_defrost(hours)
    pk = f.extra["per_kwh"]
    assert [(b["t_out"], b["per_kwh"], b["kwh"]) for b in pk] == [(-1.0, 0.25, 80.0), (1.5, 0.125, 80.0), (8.0, 0.0, 80.0)]
    assert f.extra["per_kwh_all"] == 0.125
    pts = frost_points(pk, f.extra["per_kwh_all"], 0.3)
    base = 1 - 0.125 * 0.3
    assert [a for a, _ in pts] == [-1.0, 1.5, 8.0]
    assert abs(pts[0][1] - (1 - 0.25 * 0.3) / base) < 1e-3 and abs(pts[1][1] - 1.0) < 1e-3 and abs(pts[2][1] - 1 / base) < 1e-3
    assert pts[0][1] < 1 < pts[2][1]
    # før tallene er lært: ingen faktor
    assert frost_points(None, 0.1, 0.3) == [] and frost_points(pk, f.extra["per_kwh_all"], None) == [] and frost_points(pk, None, 0.3) == []
    # et bånd med for lidt varme tæller ikke med
    few = fit_defrost(hours + [Hour(ts=99 * 3600, q=4.0, e=1.5, t_out=4.0, t_in=21.0, t_flow=34.0, comp=60, dhw=0, defrost=1)])
    assert [b["t_out"] for b in few.extra["per_kwh"]] == [-1.0, 1.5, 8.0]


def _lift_slots(pairs: list[tuple[float, float]], n: int = 10, t0: int = 1_800_000_000) -> tuple[list[Slot], dict[int, float], list[tuple[float, float]]]:
    """Portioner til løft-tabellen: for hvert (løft, kW) ``n`` portioner med retur 25 °C og målet 25 + løft."""
    slots, ret, target, t = [], {}, [], t0
    for lift, kw in pairs:
        target.append((t, 25.0 + lift))
        for _ in range(n):
            slots.append(Slot(t, kw / 12, kw / 36, 1.0, 25.0 + lift, 30.0))
            ret[t] = 25.0
            t += 300
    return slots, ret, target


def test_lift_table_is_learned_from_the_house() -> None:
    """Løftet (fremløbsmål − retur) → effekt: median pr. hel grad, voksende, og først når nok grader er målt. En portion, hvor
    målet blev ændret undervejs, tæller ikke, og en portion uden retur heller ikke."""
    slots, ret, target = _lift_slots([(3, 3.2), (4, 3.6), (5, 3.5), (6, 4.3), (7, 5.2), (9, 7.0)])
    tab = fit_lift(slots, ret, target)
    assert [r[0] for r in tab] == [3.0, 4.0, 5.0, 6.0, 7.0, 9.0] and all(r[2] == 10 for r in tab)
    kws = [r[1] for r in tab]
    assert kws == sorted(kws) and kws[1] == kws[2] == 3.55  # 4 og 5 °C brød rækkefølgen: de får deres fælles effekt
    assert kws[0] == 3.2 and kws[-1] == 7.0
    # for få grader målt: ingen tabel (så kører alle trin som før)
    assert fit_lift(*_lift_slots([(3, 3.2), (4, 3.6), (5, 3.9)])) == []
    # en grad med for få portioner tæller ikke med
    few = _lift_slots([(3, 3.2), (4, 3.6), (5, 3.9), (6, 4.3)], n=10)
    extra = _lift_slots([(8, 6.5)], n=3, t0=1_800_100_000)
    assert [r[0] for r in fit_lift(few[0] + extra[0], {**few[1], **extra[1]}, few[2] + extra[2])] == [3.0, 4.0, 5.0, 6.0]
    # målet ændret midt i en portion: den portion tæller ikke
    slots, ret, target = _lift_slots([(3, 3.2), (4, 3.6), (5, 3.9), (6, 4.3)], n=9)
    target.insert(1, (slots[0].ts + 100, 31.0))
    target.insert(2, (slots[1].ts, 28.0))
    assert fit_lift(slots, ret, sorted(target))[0][2] == 8
    # uden retur i en portion: den tæller ikke
    del ret[slots[-1].ts]
    assert fit_lift(slots, ret, sorted(target))[-1][2] == 8


def test_lowest_stable_power_is_what_the_heat_pump_has_held() -> None:
    """Laveste stabile effekt (0.73.0) er den laveste effekt, kompressoren har holdt i hele timer med ren rumvarme – den
    tredjelaveste time, så en enkelt eller to ikke bestemmer. Ikke den lave ende af, hvordan varmepumpen plejer at køre
    (10 %-fraktilen): kører styringen den altid omkring 3,5 kW, ville den laveste effekt ellers stige til det, selv om
    varmepumpen kan gå meget længere ned. Timer med afrimning, varmt vand, en umulig COP eller kun en del af timen i
    drift tæller ikke."""
    rnd = random.Random(3)
    hs = [Hour(ts=i * 3600, q=round(3.3 + rnd.random() * 0.8, 2), e=1.0, t_out=4.0, comp=60, dhw=0, defrost=0) for i in range(200)]
    low = [Hour(ts=(200 + i) * 3600, q=q, e=0.45, t_out=4.0, comp=60, dhw=0, defrost=0) for i, q in enumerate((1.55, 1.56, 1.69, 1.70, 1.75))]
    odd = [Hour(ts=300 * 3600, q=1.2, e=0.5, t_out=4.0, comp=60, dhw=0, defrost=1),  # afrimning: en del af timen uden varme
           Hour(ts=301 * 3600, q=1.0, e=0.5, t_out=4.0, comp=30, dhw=0, defrost=0),  # kun en halv time i drift
           Hour(ts=302 * 3600, q=0.9, e=0.5, t_out=4.0, comp=60, dhw=20, defrost=0),  # varmt vand
           Hour(ts=303 * 3600, q=0.8, e=1.2, t_out=4.0, comp=60, dhw=0, defrost=0)]  # COP 0,67: en målefejl
    pmax, pmin = fit_power(hs + low + odd)
    assert pmin.value == 1.69 and pmin.extra["el_kw"] == 0.45 and pmin.n == 205
    assert 3.3 < pmin.extra["typisk_lav_kw"] < 3.5 and "3 hele timer" in pmin.extra["value_is"]
    assert 3.9 < pmax.value <= 4.1
    # kun den almindelige drift: den laveste, den har holdt – stadig en måling, ikke en fraktil
    assert 3.3 <= fit_power(hs)[1].value < 3.35
    # for få hele timer uden afrimning: intet tal (det godkendte står)
    few = [Hour(ts=i * 3600, q=3.5, e=1.0, t_out=4.0, comp=60, dhw=0, defrost=0 if i < 10 else 1) for i in range(40)]
    assert fit_power(few)[1].value is None and fit_power(few)[0].value == 3.5


def test_plan_cop_takes_the_power_from_the_curve() -> None:
    """Planens COP-model af den lærte (0.76.0): effektens virkning står i kurven over el-effekten – det rette led er altid 0.
    En ældre model uden kurve havde et effektled pr. kW målt varme; det var skævt af støjen i varmen og holdes fast ved 4 kW,
    så niveauet passer. Fremløbsleddet må aldrig være positivt; tabet ved opstart og afrimning og varmens enhed ganges på."""
    from custom_components.varmemodel.calibration import curve_cop, plan_curve

    old = {"a": 4.8, "b": 0.18, "c": -0.09, "d": 0.16, "d_se_per_run": 0.016}
    assert plan_cop(old) == (4.8 + 0.16 * 4.0, 0.18, -0.09, 0.0) and plan_curve(old) == ()
    assert plan_cop({**old, "d": -0.05}) == (4.8 - 0.05 * 4.0, 0.18, -0.09, 0.0) and plan_cop({"a": 3.0})[3] == 0.0
    assert plan_cop({**old, "c": 0.02})[2] == 0.0
    ex = {"a": 6.0, "b": 0.15, "c": -0.1, "d": 0.0, "knots": [{"el": 0.5, "d": -0.4}, {"el": 1.0, "d": 0.2}, {"el": 2.0, "d": -0.2}]}
    assert plan_cop(ex) == (6.0, 0.15, -0.1, 0.0) and plan_curve(ex) == ((0.5, -0.4), (1.0, 0.2), (2.0, -0.2))
    a, b, c, d = plan_cop(ex, 0.95, 1.1)
    assert [round(x, 4) for x in (a, b, c, d)] == [round(0.95 * 1.1 * 6.0, 4), round(0.95 * 1.1 * 0.15, 4), round(0.95 * 1.1 * -0.1, 4), 0.0]
    # Kurven i planen: planens el er den stabile drifts ÷ tabsfaktoren, så knækkene flytter med; tillægget i planens enhed
    cv = plan_curve(ex, 0.95, 1.1)
    assert [(round(x, 4), round(v, 4)) for x, v in cv] == [(round(0.5 / 0.95, 4), round(0.95 * 1.1 * -0.4, 4)),
                                                           (round(1.0 / 0.95, 4), round(0.95 * 1.1 * 0.2, 4)),
                                                           (round(2.0 / 0.95, 4), round(0.95 * 1.1 * -0.2, 4))]
    # … og planens COP for en varme er den stabile drifts COP for samme varme (i modellens enhed) × enhed × tabsfaktor
    base = 6.0 + 0.15 * 3.0 - 0.1 * 30.0
    steady = curve_cop(base, 3.3 / 1.1, plan_curve(ex))
    assert abs(curve_cop(a + b * 3.0 + c * 30.0, 3.3, cv) - 0.95 * 1.1 * steady) < 1e-9
    # ét knæk er ingen kurve
    assert plan_curve({**ex, "knots": ex["knots"][:1]}) == ()


def test_lift_levels_follow_the_heat_pumps_calm_range() -> None:
    """Prioritetens løft: økonomi = løftet, der giver effekten midt i varmepumpens område (mellem den laveste, den holder
    stabilt, og den største – det rolige område), balance = midt imellem det og den største effekt, komfort intet loft.
    Hele grader; uden tabel eller uden forskel: intet."""
    tab = [[2.0, 3.18, 10], [3.0, 3.18, 55], [4.0, 3.59, 69], [5.0, 3.74, 138], [6.0, 4.25, 112], [7.0, 5.21, 92], [8.0, 6.52, 33],
           [9.0, 7.1, 23], [10.0, 7.6, 13], [11.0, 7.6, 10]]  # husets tabel 25/11-2026
    assert lift_for(tab, 3.63) is not None and 4.0 < lift_for(tab, 3.63) < 4.5 and lift_for(tab, 1.0) == 2.0 and lift_for(tab, 9.0) is None
    assert kw_at(tab, 4.0) == 3.59 and kw_at(tab, 1.0) == 3.18 and kw_at(tab, 20.0) == 7.6 and abs(kw_at(tab, 6.5) - 4.73) < 0.01
    lv = lift_levels(tab, 1.5, 5.7)  # midten af 1,5…5,7 kW = 3,6 kW
    assert lv["economy"] == {"løft": 4.0, "kw": 3.59} and lv["balance"] == {"løft": 6.0, "kw": 4.25}
    assert lv["fuld"] == {"løft": 10.0, "kw": 7.6} and "comfort" not in lv
    assert lift_levels([], 1.5, 5.7) is None and lift_levels(tab, None, 5.7) is None and lift_levels(tab, 1.5, None) is None
    # en tabel, der begynder ved 1 °C (0.73.0): varmepumpens laveste effekt er dens egen (1,69 kW), ikke den lave ende af,
    # hvordan den plejer at køre – det rolige område følger ikke med ned til det laveste løft
    tab2 = [[1.0, 2.13, 45], [2.0, 3.04, 73], [3.0, 3.72, 227], [4.0, 4.05, 444], [5.0, 4.49, 133], [6.0, 4.49, 41],
            [7.0, 5.19, 15], [8.0, 5.48, 12]]
    lv = lift_levels(tab2, 1.69, 5.73)
    assert lv["economy"] == {"løft": 3.0, "kw": 3.72} and lv["balance"] == {"løft": 6.0, "kw": 4.49}
    assert lv["fuld"] == {"løft": 8.0, "kw": 5.48}
    assert lift_for(tab2, 1.69) == 1.0 and abs(lift_for(tab2, 2.6) - 1.52) < 0.01
    # varmepumpens laveste stabile effekt ligger over tabellens top: intet roligt område at holde den i
    assert lift_levels(tab, 7.5, 8.0) is None
    # en flad tabel (løftet ændrer ikke effekten): intet at styre efter
    assert lift_levels([[3.0, 4.0, 20], [4.0, 4.0, 20], [5.0, 4.0, 20], [6.0, 4.0, 20]], 3.5, 6.0) is None
    # balance, der falder sammen med »alt, hvad den kan«, udgår (balance kører så som komfort)
    steep = [[3.0, 3.0, 20], [4.0, 3.7, 20], [5.0, 6.9, 20], [6.0, 7.0, 20]]
    lv = lift_levels(steep, 3.2, 7.0)
    assert lv["economy"]["løft"] == 4.0 and "balance" not in lv


def test_frost_fade_shows_the_drop_towards_a_defrost() -> None:
    """Faldet frem mod afrimningen: rå COP de første 15 min. mod de sidste 10 min., delt i husets rolige og hårde cyklusser –
    kun i rimvejr og kun cyklusser på mindst 30 min.; først når hver gruppe har nok."""
    def cyc(kw: float, start: float, end: float, ude: float = 1.0, minutes: int = 60) -> dict:
        return {"t": 0, "til": minutes * 60, "min": minutes, "ude": ude, "kw": kw, "ren": 1.0, "slut": 0.9, "snit": 0.95, "n": minutes // 5,
                "cop_ren": start, "cop_slut": end}
    calm = [cyc(3.5, 2.9, 2.6, minutes=100) for _ in range(6)]
    hard = [cyc(6.5, 2.6, 2.0, minutes=40) for _ in range(6)]
    f = frost_fade(calm + hard)
    assert f["rolig"] == {"n": 6, "kw": 3.5, "min": 100, "cop_ren": 2.9, "cop_slut": 2.6, "fald_pct": 10.3}
    assert f["hård"]["fald_pct"] == 23.1 and f["hård"]["min"] == 40 and f["grænse_kw"] == 5.0
    assert frost_fade(calm + hard[:5]) is None  # for få hårde
    assert frost_fade(calm + [cyc(6.5, 2.6, 2.0, ude=5.0) for _ in range(6)]) is None  # mildt vejr tæller ikke
    assert frost_fade(calm + [cyc(6.5, 2.6, 2.0, minutes=20) for _ in range(6)]) is None  # korte cyklusser tæller ikke
    # frost_cycles giver de rå tal, faldet regnes af
    slots = [Slot(1_800_000_000 + 300 * i, 0.5, 0.5 / (3.0 - 0.1 * i), 1.0, 33.0, 10.0 + 5 * i) for i in range(8)]
    c = frost_cycles(slots, {"a": 4.0, "b": 0.1, "c": -0.03, "d": 0.0})[0]
    assert c["cop_ren"] == 2.9 and c["cop_slut"] == 2.35


def test_room_model_learns_sun_only_from_hours_with_weather() -> None:
    """Sol i rummodellen (0.41.0): rummet varmes 0,15 °C pr. time med klar sol. Med vejrdata i over halvdelen af timerne lærer
    modellen sol-leddet af de blokke, der har vejrdata (timer uden data er ikke »ingen sol«), og gemmer usikkerhed og
    gennemsnitlig sol. Afprøvningen regner solen med; ``sun_terms`` bruger et sikkert led time for time og lægger et
    usikkert som gennemsnit i den gratis varme."""
    from dataclasses import replace

    from custom_components.varmemodel.calibration import RoomHour, fit_room, sun_terms, validate_room

    rnd = random.Random(21)
    s_true, b_true, a_true = 0.15, 0.005, 0.03
    t, hours, n = 20.5, [], 24 * 50
    for i in range(n):
        t_out = 4 + 4 * math.sin(i / 70)
        q = 4.0 if (i % 24) < 8 else 0.0
        hod = i % 24
        clear = 1.0 if (i // 24) % 3 == 0 else (0.4 if (i // 24) % 3 == 1 else 0.0)  # klart, let skyet, overskyet
        sun = clear if 9 <= hod < 15 else 0.0
        t = t + a_true * q + b_true * (t_out - t) + s_true * sun + rnd.gauss(0, 0.01)
        known = i >= n * 0.4  # vejrdata i de sidste 60 % af timerne
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, q=q, sun=sun if known else None))
    f = fit_room(hours)
    ex = f.extra
    assert f.source == "fit" and abs(ex["sun_k_per_clear_hour"] - s_true) < 0.03 and ex["sun_se"] < 0.02
    assert 0.05 < ex["sun_mean_per_hour"] < 0.15
    sk, mean, add = sun_terms(ex)
    assert sk == ex["sun_k_per_clear_hour"] and mean == ex["sun_mean_per_hour"] and add == 0.0
    known_h = [h for h in hours if h.sun is not None]
    v = validate_room(known_h, f)
    assert v is not None and v["rmse"] < 0.1 and abs(v["bias"]) < 0.05
    assert validate_room(hours, f)["rmse"] < 0.2  # timer uden vejrdata regnes med den gennemsnitlige sol
    # Uden sol i afprøvningen ville rummene ventes for kolde på klare dage og for varme på overskyede
    nosun = replace(f, extra={**ex, "sun_k_per_clear_hour": None})
    assert validate_room(known_h, nosun)["rmse"] > v["rmse"] + 0.05
    # Usikkert sol-led: gennemsnittet i den gratis varme; urimeligt (negativt): også kun gennemsnittet
    assert sun_terms({**ex, "sun_se": 0.2}) == (0.0, 0.0, ex["sun_k_per_clear_hour"] * ex["sun_mean_per_hour"])
    assert sun_terms({**ex, "sun_k_per_clear_hour": -0.1})[0] == 0.0
    assert sun_terms({"sun_k_per_clear_hour": None}) == (0.0, 0.0, 0.0)
    # Under halvdelen af timerne med vejrdata: intet sol-led endnu (solen ligger i den gratis varme)
    few = [replace(h, sun=None) if h.ts < n * 0.6 * 3600 else h for h in hours]
    assert fit_room(few).extra["sun_k_per_clear_hour"] is None


def test_room_model_keeps_the_sun_with_long_history() -> None:
    """0.87.1: lang historik rækker længere tilbage end vejrdata. Har mindst 720 timer vejrdata (men under halvdelen), læres
    solen af dem, og timerne uden vejrdata bliver i modellen med deres eget led – solen forsvinder ikke, fordi historikken
    blev længere."""
    from custom_components.varmemodel.calibration import RoomHour, fit_room

    rnd = random.Random(5)
    s_true, t, hours, n = 0.15, 20.5, [], 24 * 150
    for i in range(n):
        t_out = 4 + 4 * math.sin(i / 70)
        q = 4.0 if (i % 24) < 8 else 0.0
        clear = (1.0, 0.4, 0.0)[(i // 24) % 3]
        sun = clear if 9 <= i % 24 < 15 else 0.0
        t = t + 0.03 * q + 0.005 * (t_out - t) + s_true * sun + rnd.gauss(0, 0.01)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, q=q, sun=sun if i >= n * 0.7 else None))
    f = fit_room(hours)
    ex = f.extra
    assert ex["sun_hours"] == 1080 and ex["room_hours"] == n and ex["sun_gap"]
    assert f.source == "fit" and abs(ex["sun_k_per_clear_hour"] - s_true) < 0.03 and 0.05 < ex["sun_mean_per_hour"] < 0.15
    assert f.n > 400  # de gamle timer er med


def test_room_model_separates_air_unit_running_from_free_heat() -> None:
    """Luft-luft (0.43.0): et rum får +0,15 °C pr. time, bare enheden kører (blæseren), plus 0,2 °C pr. kWh el, og har ingen
    gratis varme. Uden kører-leddet ender blæserens varme i den gratis varme, og rummene forudsiges for varme i de lange
    pauser (røde perioder) – afprøvningen uden varme viser det. Med leddet er den gratis varme ca. 0, og pauserne rammer."""
    from custom_components.varmemodel.calibration import RoomHour, fit_room, validate_room

    rnd = random.Random(31)
    t, hours = 20.5, []
    for i in range(24 * 40):
        t_out = 3 + 3 * math.sin(i / 60)
        hod = i % 24
        off = 16 <= hod < 21 or (8 <= hod < 11 and (i // 24) % 2 == 0)  # røde perioder: enheden står
        el = 0.0 if off else (1.3 if hod in (21, 22, 23) else 0.35 + 0.15 * math.sin(i / 5))
        t = t + 0.2 * el + (0.15 if el > 0 else 0.0) + 0.01 * (t_out - t) + rnd.gauss(0, 0.01)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, inputs={"Enhed": el}))
    old = fit_room(hours)
    new = fit_room(hours, run_keys={"Enhed"})
    s_new = new.extra["sources"]["Enhed"]
    assert "run" not in old.extra["sources"]["Enhed"] and abs(s_new["run"] - 0.15) < 0.04 and s_new["se_run"] < 0.03
    assert old.extra["free_heat_k_per_day"] > 0.5 and abs(new.extra["free_heat_k_per_day"]) < 0.3
    vo, vn = validate_room(hours, old), validate_room(hours, new)
    assert vo["off"]["n"] >= 8 and vn["off"]["n"] == vo["off"]["n"]
    assert vo["off"]["bias"] < -0.2 and abs(vn["off"]["bias"]) < 0.1  # uden leddet: rummet falder mere end ventet i pauserne


def test_room_model_learns_its_own_wind() -> None:
    """Rummets vind (0.43.0): rummet køler 8 % mere pr. m/s over snittet. Med vind i mindst halvdelen af de brugbare blokke
    lærer modellen den ekstra afkøling pr. m/s; værdien er afkølingen ved snitvinden; afprøvningen bliver bedre; uden vinddata
    er der intet vindled. ``wind_terms`` bruger kun et sikkert led."""
    from dataclasses import replace

    from custom_components.varmemodel.calibration import RoomHour, fit_room, validate_room, wind_terms

    rnd = random.Random(41)
    t, hours = 20.5, []
    for i in range(24 * 40):
        t_out = 3 + 3 * math.sin(i / 60)
        wind = 4 + 3.5 * math.sin(i / 17) + 1.5 * math.sin(i / 5)
        q = 4.0 if (i % 24) < 8 else 0.0
        t = t + 0.03 * q + 0.01 * (1 + 0.08 * (wind - 4)) * (t_out - t) + rnd.gauss(0, 0.005)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, q=q, wind=wind))
    f = fit_room(hours)
    ex = f.extra
    assert abs(ex["wind_k_per_ms"] - 0.01 * 0.08 * 20) < 0.004 and abs(ex["wind_mean_ms"] - 4.0) < 0.3
    assert abs(f.value - 0.2) < 0.02  # afkølingen ved snitvinden (0,01 × 20)
    wk, wm = wind_terms(ex)
    assert abs(wk - 0.01 * 0.08) < 0.0002 and wm == ex["wind_mean_ms"]
    v_with = validate_room(hours, f)
    v_without = validate_room(hours, replace(f, extra={**ex, "wind_k_per_ms": None}))
    assert v_with["rmse"] < v_without["rmse"]
    nowind = fit_room([replace(h, wind=None) for h in hours])
    assert nowind.extra["wind_k_per_ms"] is None and nowind.extra["wind_mean_ms"] is None
    # Vind i kun den sidste fjerdedel af timerne (under 30 % af blokkene): intet vindled; i den sidste halvdel: vindled
    quarter = fit_room([replace(h, wind=None) if h.ts < len(hours) * 0.75 * 3600 else h for h in hours])
    half = fit_room([replace(h, wind=None) if h.ts < len(hours) * 0.5 * 3600 else h for h in hours])
    assert quarter.extra["wind_k_per_ms"] is None and half.extra["wind_k_per_ms"] is not None
    assert wind_terms({**ex, "wind_se": 0.05}) == (0.0, 0.0) and wind_terms({**ex, "wind_k_per_ms": -0.01}) == (0.0, 0.0)
    # Loft over vindens andel (0.44.0): højst halvdelen af afkølingen ved snitvinden
    big = {"wind_k_per_ms": 0.04, "wind_se": 0.005, "wind_mean_ms": 4.0}
    assert wind_terms(big)[0] == 0.04 / 20 and abs(wind_terms(big, 0.2)[0] - 0.5 * 0.2 / 4.0 / 20) < 1e-12
    assert wind_terms(ex, f.value)[0] == wk  # et normalt led røres ikke



def test_blocks_ready_at_counts_fixed_48_hour_blocks() -> None:
    """0.48.0: hvornår de manglende 48-timers blokke er samlet – den igangværende blok tæller med, medmindre den allerede
    mangler mere end ca. 10 % af sine timer."""
    from custom_components.varmemodel.calibration import blocks_ready_at

    b = 48 * 3600
    now = 10393 * b + 33.5 * 3600  # 33,5 timer inde i en blok
    assert blocks_ready_at(10, 15, 48, [10393 * b, 33], now) == (10393 + 5) * b
    assert blocks_ready_at(10, 15, 48, [10393 * b, 20], now) == (10393 + 6) * b  # blokken når det ikke
    assert blocks_ready_at(10, 15, 48, None, 10393 * b + 1800) == (10393 + 5) * b  # lige begyndt: tæller med
    assert blocks_ready_at(15, 15, 48, None, now) == now


def test_share_ready_at_for_sun_in_the_rooms() -> None:
    """0.48.0: solen kommer med i rummodellen, når over halvdelen af rummets timer har vejrdata."""
    from custom_components.varmemodel.calibration import share_ready_at

    now = 1_000_000.0
    assert share_ready_at(545, 1440, 1440, now) == now + 176 * 3600  # fuldt vindue: 721 − 545 timer
    assert share_ready_at(100, 300, 1440, now) == now + 101 * 3600  # voksende vindue: (100 + x) / (300 + x) > 0,5
    assert share_ready_at(800, 1440, 1440, now) == now
    assert share_ready_at(0, 0, 1440, now) is None


def test_a_drop_right_after_the_air_unit_stops_is_not_airing() -> None:
    """Punkt (f), 0.51.0: rummet ved luft-luft-enheden falder hurtigt, når enheden stopper. Det er enheden, ikke en
    udluftning – ellers udelades netop afkølingen efter et stop af rummets model."""
    from custom_components.varmemodel.calibration import detect_airing, unit_stops
    pw = [(i * 300, 800.0 if i * 300 < 3600 else 20.0) for i in range(24)]  # kører 800 W til t = 3600, så 20 W
    st = unit_stops(pw)
    assert st == [3600]
    pts = [(i * 300, 21.0 if i * 300 < 3900 else 20.6) for i in range(24)]  # falder 0,4 °C lige efter stoppet
    assert detect_airing(pts) and not detect_airing(pts, excuse=st)
    pts2 = [(i * 300, 21.0 if i * 300 < 3600 + 7200 else 20.6) for i in range(48)]  # to timer efter: stadig udluftning
    assert detect_airing(pts2, excuse=st)
    assert unit_stops([(0, 900.0), (300, 300.0)]) == [300]  # kraftig nedskruning tæller
    assert unit_stops([(0, 900.0), (300, 500.0)]) == []  # en mindre gør ikke
    assert unit_stops([(0, 120.0), (300, 10.0)]) == []  # under 150 W kørte den ikke rigtigt


def test_heat_days_break_and_new_level() -> None:
    """0.62.0: forholdet LG ÷ rør dag for dag (husets egne tal 26/11–2/12-2026: 0,92–1,01, så 2,60, da rørfølerne var flyttet,
    og 0,60 bagefter). Et spring er et brud – dagen bruges ikke. To dage i træk på samme nye niveau: det nye niveau gælder."""
    rows = [("2026-11-26", 9.7, 10.0), ("2026-11-27", 10.1, 10.0), ("2026-11-28", 9.2, 10.0), ("2026-11-29", 9.9, 10.0),
            ("2026-11-30", 9.5, 10.0), ("2026-12-01", 26.0, 10.0), ("2026-12-02", 24.0, 40.0), ("2026-12-03", 24.4, 40.0),
            ("2026-12-04", 24.0, 40.0), ("2026-12-05", 1.0, 2.0)]
    d = heat_days(rows)
    assert all(d[x]["ok"] for x in ("2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30"))
    assert not d["2026-12-01"]["ok"] and d["2026-12-01"]["vp_rør"] == 2.6
    assert not d["2026-12-02"]["ok"]  # 0,60 – endnu ikke et stabilt niveau
    assert d["2026-12-03"]["ok"] and d["2026-12-03"]["niveau"] == 0.61 and d["2026-12-04"]["ok"]
    assert "2026-12-05" not in d  # for lidt varme til at vurdere


# ---------------------------------------------------------------- gulvet som lager (0.70.0)
def slab_hours(days: int = 40, c: float = 3.0, h: float = 0.4, kp: float = 1.5, seed: int = 3, noise: float = 0.3,
               dhw_every: int = 0) -> list[Hour]:
    """Kørsler på 3–9 timer med 3–5,5 kW og pauser imellem; fremløbet følger et gulv med de givne tal."""
    rnd = random.Random(seed)
    qs: list[float] = []
    while len(qs) < days * 24:
        qs += [rnd.choice([3.0, 3.6, 4.2, 5.0, 5.5])] * rnd.randint(3, 9) + [0.0] * rnd.randint(2, 10)
    qs = qs[:days * 24]
    x = floor_mid(qs, c, h)
    out = []
    for i, q in enumerate(qs):
        t_in = 20.5 + rnd.gauss(0, 0.05)
        dhw = 15.0 if dhw_every and q and i % dhw_every == 0 else 0.0
        # varmemåleren tæller varmt vand med: timens måling er rumvarmen ÷ den del af timen, der gik til den
        out.append(Hour(ts=1_700_000_000 + i * 3600, q=q / (1 - dhw / 60) if q else 0.0, e=q / 3.0 if q else 0.02, t_out=2.0, t_in=t_in,
                        t_flow=(t_in + x[i] + kp * q + rnd.gauss(0, noise)) if q else 24.0, comp=60.0 if q else 0.0, dhw=dhw, defrost=0))
    return out


def test_fit_floor_recovers_the_slab() -> None:
    """Gulvets lager læres af de fulde driftstimer: kapacitet, afgivelse og °C pr. kW findes igen, og tilpasningen er
    tydeligt bedre end ligevægtsformlen (fremløb = rum + effekt ÷ afgivelse)."""
    f = fit_floor(slab_hours())
    e = f.extra
    assert f.source == "fit" and f.value == round(e["c"], 2) and f.n == 150  # de seneste 150 fulde timer
    assert abs(e["c"] - 3.0) < 0.6 and abs(e["h"] - 0.4) < 0.06 and abs(e["kp"] - 1.5) < 0.25 and abs(e["tau_h"] - 7.5) < 2
    assert f.rmse < 0.5 and e["rmse_steady"] > 2 * f.rmse
    # et andet gulv giver andre tal
    g = fit_floor(slab_hours(c=1.2, h=0.6, kp=2.2, seed=5)).extra
    assert abs(g["c"] - 1.2) < 0.3 and abs(g["h"] - 0.6) < 0.1 and abs(g["kp"] - 2.2) < 0.3


def test_fit_floor_says_so_when_there_is_no_storage_to_see() -> None:
    """Følger fremløbet effekten lige så godt (fx radiatorer), er svaret 0: planen regner som i ligevægt. Med for få fulde
    timer er der intet svar – de lærte tal beholdes."""
    hrs = slab_hours()
    flat = [Hour(ts=x.ts, q=x.q, e=x.e, t_out=x.t_out, t_in=x.t_in, t_flow=x.t_in + 3.0 * x.q if x.q else 24.0, comp=x.comp, dhw=0, defrost=0)
            for x in hrs]
    f = fit_floor(flat)
    assert f.value == 0.0 and f.source == "fit" and "c" not in f.extra and "kan ikke ses" in f.note
    assert abs(f.extra["steady_k_per_kw"] - 3.0) < 0.01
    few = fit_floor(hrs[:24 * 4])
    assert few.value is None and few.source == "fallback" and "for få" in few.note
    assert fit_floor([]).value is None


def test_fit_floor_counts_only_space_heat_and_full_hours() -> None:
    """Varmt vand går ikke i gulvet: timens varme regnes uden den del (rørfølernes varme er allerede uden). Timer lige efter
    et hul i målingerne og timer, hvor kompressoren ikke kørte hele timen, tæller ikke som punkter."""
    hrs = slab_hours(dhw_every=7)
    q, known, rows = floor_series(hrs)
    i = next(k for k, x in enumerate(hrs) if x.dhw)
    assert abs(q[i] - hrs[i].q * 0.75) < 1e-9 and all(known) and rows[i] is hrs[i]
    pipe = Hour(ts=hrs[i].ts, q=hrs[i].q, t_out=2.0, t_in=20.5, dhw=15.0, q_src="rør")
    assert floor_series([pipe])[0] == [hrs[i].q]
    e = fit_floor(hrs).extra
    assert abs(e["c"] - 3.0) < 0.6 and abs(e["h"] - 0.4) < 0.06
    # et hul: de næste 48 timer bygger gulvets tilstand op og tæller ikke
    cut = hrs[:300] + hrs[320:]
    q2, known2, _rows = floor_series(cut)
    assert len(q2) == len(hrs) and not any(known2[300:320]) and q2[300:320] == [0.0] * 20
    n_all, n_cut = fit_floor(hrs[:240], min_n=10).n, fit_floor(hrs[:100] + hrs[110:240], min_n=10).n
    assert 10 < n_cut < n_all < 150
    # kompressoren kørte kun en del af timen: ikke et punkt
    part = [Hour(ts=x.ts, q=x.q, e=x.e, t_out=x.t_out, t_in=x.t_in, t_flow=x.t_flow, comp=50.0 if x.q else 0.0, dhw=0, defrost=0)
            for x in slab_hours()]
    assert fit_floor(part).value is None and fit_floor(part).n == 0



def test_out_factor_and_pooling_follow_the_standard_number_until_the_rooms_agree() -> None:
    """Luft-luft (0.71.0): varmen pr. kWh el følger udetemperaturen. Faktoren er 1 uden tal eller udetemperatur og holdes
    inden for sine grænser. Kildens tal er standardtallet, til rummene er enige: ét rum eller uenige rum flytter det næsten
    ikke, enige og sikre rum gør – men aldrig ud over grænserne."""
    from custom_components.varmemodel.calibration import out_factor, pool_out_gain
    from custom_components.varmemodel.const import OUT_FACTOR_RANGE, OUT_GAIN_PRIOR, OUT_GAIN_RANGE

    assert out_factor(None, 5.0, 0.0) == 1.0 and out_factor(0.03, 5.0, None) == 1.0 and out_factor(0.03, None, 0.0) == 1.0
    assert abs(out_factor(0.03, 5.0, 0.0) - 0.85) < 1e-9 and abs(out_factor(0.03, 5.0, 10.0) - 1.15) < 1e-9
    assert out_factor(0.03, 5.0, -30.0) == OUT_FACTOR_RANGE[0] and out_factor(0.03, 5.0, 40.0) == OUT_FACTOR_RANGE[1]
    none = pool_out_gain([])
    assert none["gain"] == OUT_GAIN_PRIOR and none["data_share"] == 0.0 and none["rooms"] == 0
    # Uenige rum (+5, +9, +5 og −9 % pr. °C): målingerne tæller lidt, og tallet bliver ved standardtallet
    split = pool_out_gain([(0.051, 0.019), (0.087, 0.046), (0.048, 0.022), (-0.093, 0.037)])
    assert split["data_share"] < 0.2 and abs(split["gain"] - OUT_GAIN_PRIOR) < 0.003 and split["rooms"] == 4
    # Enige og sikre rum: tallet følger dem
    agree = pool_out_gain([(0.040, 0.004), (0.042, 0.005), (0.038, 0.004)])
    assert agree["data_share"] > 0.7 and 0.035 < agree["gain"] < 0.041
    # … men aldrig ud over grænserne, heller ikke når målingerne siger noget helt andet
    # Ét rum tæller højst det halve, uanset hvor sikkert dets tal ser ud
    one = pool_out_gain([(0.045, 0.001)])
    assert one["data_share"] == 0.5 and abs(one["gain"] - 0.035) < 1e-4
    wild = pool_out_gain([(0.20, 0.002), (0.21, 0.002)])
    assert wild["gain"] == OUT_GAIN_RANGE[1] and pool_out_gain([(-0.2, 0.002), (-0.21, 0.002)])["gain"] == OUT_GAIN_RANGE[0]


def test_room_model_with_heat_per_kwh_following_the_outdoor_temperature() -> None:
    """Luft-luft (0.71.0): rummet får 0,5 °C pr. kWh el ved 4 °C ude og 3 % mere for hver grad varmere. Rummets eget skøn
    (``probe``) finder tallet; med kildens tal i modellen står det i kildens koefficienter, virkningen pr. kWh el er den ved
    referencen, og afprøvningen rammer bedre end uden. En vandbåren kilde (ikke nævnt) får ingen faktor."""
    from custom_components.varmemodel.calibration import RoomHour, fit_room, out_factor, validate_room

    rnd = random.Random(71)
    t, hours = 20.5, []
    for i in range(24 * 45):
        t_out = 4 + 7 * math.sin(i / 55) + 2 * math.sin(i / 7)
        hod = i % 24
        el = 0.0 if 16 <= hod < 20 else 0.35 + 0.25 * math.sin(i / 9) + (0.5 if hod in (2, 3, 13) else 0.0)
        t = t + 0.5 * el * out_factor(0.03, 4.0, t_out) + 0.03 * (t_out - t) + 0.25 + rnd.gauss(0, 0.02)
        hours.append(RoomHour(ts=i * 3600, t_room=t, t_out=t_out, inputs={"Enhed": el}))
    plain = fit_room(hours, run_keys={"Enhed"})
    assert "out_gain" not in plain.extra["sources"]["Enhed"] and "out_probe" not in plain.extra
    probe = fit_room(hours, run_keys={"Enhed"}, probe={"Enhed": 4.0}).extra["out_probe"]["Enhed"]
    assert abs(probe["gain"] - 0.03) < 3 * probe["se"] + 0.005 and probe["se"] < 0.02
    new = fit_room(hours, run_keys={"Enhed"}, out_gain={"Enhed": (0.03, 4.0)})
    s = new.extra["sources"]["Enhed"]
    assert s["out_gain"] == 0.03 and s["out_ref"] == 4.0 and abs(s["now"] + s["delayed"] - 0.5) < 0.08
    vp, vn = validate_room(hours, plain), validate_room(hours, new)
    assert vn["rmse"] < vp["rmse"] and vn["rmse"] < 0.15
    # Kun den nævnte kilde får faktoren
    two = [RoomHour(ts=h.ts, t_room=h.t_room, t_out=h.t_out, inputs={"Enhed": h.inputs["Enhed"], "Gulv": 1.0 + 0.5 * math.sin(h.ts / 40000)})
           for h in hours]
    both = fit_room(two, run_keys={"Enhed"}, out_gain={"Enhed": (0.03, 4.0)}).extra["sources"]
    assert "out_gain" in both["Enhed"] and "out_gain" not in both["Gulv"]


def test_start_runs_measure_what_a_start_costs() -> None:
    """Hvad en start koster (0.75.0): opstarten (2 minutter før til 10 minutter efter start) og efterløbet (15 minutter efter
    stop) sættes mod kørslens egen COP i stabil drift – ekstra el = el − varme ÷ COP. En genstart efter en kort pause er
    samme kørsel; kørsler, der begynder eller slutter med varmt vand, uden målt stilstand før eller uden efterløb i
    målingerne, tæller ikke."""
    from custom_components.varmemodel.calibration import fit_start_loss, start_runs

    t0 = 1_700_000_100 // 300 * 300
    slot = lambda i: t0 + i * 300  # noqa: E731
    e5 = {slot(i): 0.001 for i in range(96)}  # standby
    q5 = {slot(i): 0.0 for i in range(96)}
    for i in range(12, 36):  # en kørsel på to timer, COP 3,5 i stabil drift
        e5[slot(i)], q5[slot(i)] = 0.1, 0.35
    q5[slot(12)], q5[slot(13)] = 0.15, 0.25  # opstarten giver 0,30 kWh varme for lidt
    q5[slot(36)] = 0.07  # efterløbet: rørenes varme kommer ind uden kompressor
    comp = [(slot(12), slot(36))]
    rows = start_runs(q5, e5, comp, [], [], slot(96))
    x0 = 0.201 - 0.40 / 3.5  # portionerne 11–13: 0,201 kWh el og 0,40 kWh varme
    x1 = 0.003 - 0.07 / 3.5  # portionerne 36–38
    assert list(rows) == [slot(12)]
    assert rows[slot(12)] == [round(x0 + x1, 4), round(x0, 4), round(x1, 4), 3.5]
    # en genstart efter 10 minutter (fx efter en afrimning) er samme kørsel – afrimningen tæller ikke som stabil drift
    again = [(slot(12), slot(24)), (slot(26), slot(36))]
    e5b, q5b = dict(e5), dict(q5)
    e5b[slot(24)] = e5b[slot(25)] = 0.05
    q5b[slot(24)] = q5b[slot(25)] = -0.2
    r2 = start_runs(q5b, e5b, again, [(slot(24), slot(26))], [], slot(96))
    assert list(r2) == [slot(12)] and r2[slot(12)] == rows[slot(12)]
    # varmt vand midt i kørslen: de portioner (og de 10 minutter efter) er bare ikke med i den stabile drift
    e5c, q5c = dict(e5), dict(q5)
    for i in (20, 21, 22, 23):
        e5c[slot(i)], q5c[slot(i)] = 0.3, 0.6
    assert start_runs(q5c, e5c, comp, [], [(slot(20), slot(22))], slot(96)) == rows
    # varmt vand i opstarten eller op til stoppet, ingen målt stilstand før, eller efterløbet uden for målingerne: ingen måling
    assert start_runs(q5, e5, comp, [], [(slot(12), slot(13))], slot(96)) == {}
    assert start_runs(q5, e5, comp, [], [(slot(31), slot(33))], slot(96)) == {}
    assert start_runs({k: v for k, v in q5.items() if k >= slot(10)}, {k: v for k, v in e5.items() if k >= slot(10)}, comp, [], [], slot(96)) == {}
    assert start_runs(q5, e5, comp, [], [], slot(37)) == {}
    assert start_runs(q5, e5, [(slot(12), slot(15))], [], [], slot(96)) == {}  # for kort til at måle sin egen stabile drift
    # tallet: medianen over starterne, først efter fem, og aldrig under 0
    few = fit_start_loss([[0.08, 0.1, -0.02, 3.5]] * 4)
    assert few.value is None and few.n == 4 and "4 af 5" in few.note
    f = fit_start_loss([[x, x + 0.02, -0.02, 3.5] for x in (0.05, 0.07, 0.08, 0.11, 0.30)])
    assert f.value == 0.08 and f.n == 5 and f.source == "fit"
    assert f.extra["starter"] == 5 and f.extra["opstart"] == 0.1 and f.extra["efterløb"] == -0.02 and f.extra["nedre"] == 0.07
    assert fit_start_loss([[-0.03, 0.0, -0.03, 3.5]] * 6).value == 0.0



def test_room_history_is_chosen_by_what_predicts_the_latest_days(monkeypatch):
    """Rummets historik (0.83.0): en længere historik end vinduet bruges kun, når den forudsiger de seneste døgn sikkert
    bedre – afgjort af en afprøvning på de døgn, der er holdt ude, ikke af en dato."""
    from custom_components.varmemodel import calibration as cal
    from custom_components.varmemodel.calibration import Fit, RoomHour, pick_history

    def hours(days: int) -> list[RoomHour]:
        return [RoomHour(ts=i * 3600, t_room=20.0, t_out=5.0, sun=None, aired=False, inputs={}, neighbours=None, wind=None)
                for i in range(days * 24)]

    def with_errors(err_of):
        # modellen kender sin egen længde i døgn (antal timer, den er lært på) – afprøvningen giver den fejl, prøven vil
        monkeypatch.setattr(cal, "validate_room", lambda test, f: {"rmse": err_of(f.n / 24), "bias": 0.0, "n": 100})
        return lambda rows: Fit(1.0, n=len(rows), source="fit", extra={"sources": {"x": {}}})

    hs = hours(400)
    # ikke mere historik end vinduet: som før, og intet valg at vise
    use, info = pick_history(hours(60), with_errors(lambda d: 0.5), 60 * 24, 14 * 24)
    assert len(use) == 60 * 24 and info is None
    # ældre data rammer dårligere (huset er ændret): vinduet gælder
    use, info = pick_history(hs, with_errors(lambda d: 0.4 if d < 50 else 0.6), 60 * 24, 14 * 24)
    assert len(use) == 60 * 24 and info["dage"] == 60 and info["prøvet"]["60"] == 0.4 and info["prøvet"]["400"] == 0.6
    # lidt bedre er ikke nok (inden for usikkerheden på 100 afprøvninger: 2 × 0,40 ÷ √200 ≈ 0,06)
    use, info = pick_history(hs, with_errors(lambda d: 0.4 if d < 50 else 0.37), 60 * 24, 14 * 24)
    assert info["dage"] == 60
    # sikkert bedre med mere data: den længste, der stadig forbedrer, vælges – og de seneste døgn læres med
    use, info = pick_history(hs, with_errors(lambda d: 0.6 if d < 50 else 0.45 if d < 200 else 0.30), 60 * 24, 14 * 24)
    assert info["dage"] == 240 and len(use) == 240 * 24 and use[-1].ts == hs[-1].ts and info["afprøvet_på_døgn"] == 14
    # kan vinduet ikke afprøves, gælder det
    monkeypatch.setattr(cal, "validate_room", lambda test, f: None)
    use, info = pick_history(hs, lambda rows: Fit(1.0, n=len(rows), source="fit"), 60 * 24, 14 * 24)
    assert len(use) == 60 * 24 and info is None


def test_negative_neighbour_coupling_is_dropped() -> None:
    """0.96.0: en nabozone, der efter regnestykket køler rummet, når den er varmere (fx en ventilation, der varmer naboen og
    køler rummet på samme tid), er ikke fysik – den tages ud og der regnes igen."""
    import inspect

    from custom_components.varmemodel import calibration

    src = inspect.getsource(calibration)
    assert "neighbours_negative_dropped" in src and "best[\"beta\"][j0 + worst] >= 0" in src

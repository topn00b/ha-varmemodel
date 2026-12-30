"""Luft-luft-stigen: trinene, nat/dag, forvarmning før blokering, op/ned-regler og lært forbrug."""

from __future__ import annotations

from custom_components.varmemodel.air_control import (
    DOWN_GAP,
    DOWN_HOLD,
    UP_EVERY,
    band,
    build_ladder,
    choose_step,
    fan_options,
    is_night,
    learn_w,
    eff_per_kwh,
    eff_update,
    efficient_step,
    preload_per_room,
    room_gain,
    target_step,
)

FANS = fan_options(["Auto", "Low", "LowMid", "Mid", "HighMid", "High"])


def test_ladder_has_every_fan_on_every_temperature() -> None:
    """Stigen: for hver temperatur alle blæsere fra laveste til højeste – først den laveste temperatur."""
    lad = build_ladder(FANS, "High", 20.0, 23.0, 0.5, quiet=True)
    assert lad[0].preset == "quiet" and [x.fan for x in lad[1:6]] == FANS
    assert all(x.setpoint == 20.0 for x in lad[:6]) and lad[6].preset == "quiet" and lad[6].setpoint == 20.5
    assert lad[-1].fan == "High" and lad[-1].setpoint == 23.0 and len(lad) == 6 * 7
    night = build_ladder(FANS, "HighMid", 20.0, 23.0, 0.5, quiet=True)
    assert max(x.fan or "" for x in night if x.fan) != "High" and night[-1].fan == "HighMid" and len(night) == 5 * 7
    # ned ad stigen: alle blæsere på en temperatur, før temperaturen falder en halv grad
    day = build_ladder(FANS, "High", 20.0, 20.5, 0.5, floor="Mid")
    assert [(x.fan, x.setpoint) for x in reversed(day)] == [("High", 20.5), ("HighMid", 20.5), ("Mid", 20.5),
                                                            ("High", 20.0), ("HighMid", 20.0), ("Mid", 20.0)]


def test_up_takes_the_fan_first_and_then_the_next_temperature_on_the_top_fan() -> None:
    """Op, når et rum mangler varme: blæseren et trin op; fra højeste blæser den næste temperatur – stadig på højeste
    blæser. Ned går ét trin ad gangen (alle blæsere), så den nye temperaturs lavere blæsere prøves på vej ned."""
    from custom_components.varmemodel.air_control import top_of, up_from

    lad = build_ladder(FANS, "High", 20.0, 21.0, 0.5, floor="Mid")  # Mid, HighMid, High × 20,0 / 20,5 / 21,0
    seq, i = [], 0
    for _ in range(5):
        seq.append((lad[i].fan, lad[i].setpoint))
        i = up_from(lad, i)
    assert seq == [("Mid", 20.0), ("HighMid", 20.0), ("High", 20.0), ("High", 20.5), ("High", 21.0)]
    assert up_from(lad, len(lad) - 1) == len(lad) - 1 and top_of(lad, 3) == 5 and top_of(lad, 5) == 5
    # i stigen: et rum under gulvet tager springet; planens mål følges uden at gå forbi det
    i, ch, _ds, why = choose_step(2, len(lad), {"A": -0.3}, False, UP_EVERY, 0, None, up_to=up_from(lad, 2))
    assert i == 5 and "højeste blæser" in why
    i, _c, _d, why = choose_step(1, len(lad), {"A": -0.3}, False, UP_EVERY, 0, None, up_to=up_from(lad, 1))
    assert i == 2 and "et trin op" in why and "højeste blæser" not in why
    assert choose_step(2, len(lad), {"A": 0.2}, False, UP_EVERY, 0, None, target=3, up_to=up_from(lad, 2))[0] == 3
    assert choose_step(2, len(lad), {"A": 0.2}, False, UP_EVERY, 0, None, target=8, up_to=up_from(lad, 2))[0] == 5
    # uden op-trin (ældre kald): som før, ét trin
    assert choose_step(2, len(lad), {"A": -0.3}, False, UP_EVERY, 0, None)[0] == 3


def test_a_step_that_was_not_enough_is_not_tried_again_at_once() -> None:
    """Var trinnet under ikke nok for lidt siden, går stigen først ned til det, når overskuddet har holdt dobbelt så længe."""
    ok = {"A": 0.6}
    t = DOWN_GAP + DOWN_HOLD
    assert choose_step(5, 9, ok, True, t, 0, 0)[0] == 4  # uden bund: ned efter 45 min.
    i, _c, _d, why = choose_step(5, 9, ok, True, t, 0, 0, floor=5)
    assert i == 5 and "ikke nok" in why
    assert choose_step(5, 9, ok, True, 2 * DOWN_GAP, 0, 0, floor=5)[0] == 4  # overskuddet bliver ved: prøv igen
    assert choose_step(6, 9, ok, True, t, 0, 0, floor=5)[0] == 5  # ned til bunden er altid tilladt


def test_a_step_is_found_again_when_the_ladder_is_rebuilt() -> None:
    """Trinnet huskes som (blæser, niveau): bygges stigen om (nat/dag, min. blæser, toppen), findes det nærmeste igen."""
    from custom_components.varmemodel.air_control import locate

    order = ["quiet", "Low", "LowMid", "Mid", "HighMid", "High"]
    day = [(f, lv) for lv in (-1.5, -1.0, -0.5) for f in ("Mid", "HighMid", "High")]
    night = [(f, lv) for lv in (-1.5, -1.0, -0.5) for f in ("Mid", "HighMid")]
    assert locate(day, "HighMid", -1.0, order) == 4 and locate(night, "HighMid", -1.0, order) == 3
    assert locate(night, "High", -1.0, order) == 3  # natten har ikke High: højeste, der ikke er højere
    assert locate(day, "Low", -0.5, order) == 6  # under stigens laveste blæser: den laveste
    assert locate(day, "High", 2.0, order) == 8 and locate(day, "Mid", -3.0, order) == 0  # uden for stigen: nærmeste niveau
    assert locate([], "High", 0.0, order) is None


def test_night_window_over_midnight() -> None:
    assert is_night(23 * 60, "22:00", "07:00") and is_night(6 * 60 + 59, "22:00", "07:00")
    assert not is_night(7 * 60, "22:00", "07:00") and not is_night(12 * 60, "22:00", "07:00")
    assert is_night(13 * 60, "12:00", "14:00") and not is_night(15 * 60, "12:00", "14:00")


def test_up_one_per_quarter_down_after_hold() -> None:
    i, ch, ds, why = choose_step(None, 12, {"A": -0.2}, False, 0, 0, None, start=4)
    assert i == 4 and "starter" in why
    i, ch, ds, why = choose_step(4, 12, {"A": -0.2}, False, 600, ch, ds)
    assert i == 4 and "venter" in why
    i, ch, ds, _ = choose_step(4, 12, {"A": -0.2}, False, UP_EVERY, ch, ds)
    assert i == 5
    # alle rum over gulv + usikkerhed: først efter 30 min. og 45 min. på trinnet
    t = UP_EVERY + 60
    i, ch2, ds, _ = choose_step(5, 12, {"A": 0.6}, True, t, ch, ds)
    assert i == 5 and ds == t
    i, ch2, ds, _ = choose_step(5, 12, {"A": 0.6}, True, t + DOWN_HOLD, ch, ds)
    assert i == 5  # trinnet har ikke holdt 45 min.
    i, ch2, ds, why = choose_step(5, 12, {"A": 0.6}, True, ch + DOWN_GAP + DOWN_HOLD, ch, t)
    assert i == 4 and "ned" in why
    # over gulvet, men ikke over usikkerheden: holdes
    assert choose_step(4, 12, {"A": 0.3}, False, 10**6, 0, None)[0] == 4


def test_plan_target_drives_step() -> None:
    """Planens el-mål: laveste trin, hvis lærte forbrug dækker målet – op pr. kvarter, ned først når rummene har overskud."""
    w = [180, None, 300, None, 450, 600]
    assert target_step(w, 400) == 4 and target_step(w, 100) == 0 and target_step(w, 900) == 5
    assert target_step([None, 300, None], 200) is None and target_step(w, None) is None
    i, ch, _, why = choose_step(2, 6, {"A": 0.4}, False, UP_EVERY, 0, None, target=4)
    assert i == 3 and "el-mål" in why
    # målet er lavere, men rummene har ikke overskud: holdes
    assert choose_step(4, 6, {"A": 0.1}, False, 10**6, 0, None, target=1)[0] == 4
    # rum under gulvet går forud for målet
    assert choose_step(2, 6, {"A": -0.1}, False, UP_EVERY, 0, None, target=0)[0] == 3


def test_preload_is_planned_drop_during_block() -> None:
    plan = [{"blocked": False}, {"blocked": False}, {"blocked": True}, {"blocked": True}, {"blocked": True}, {"blocked": False}]
    fc = {"A": [21.0, 21.4, 21.0, 20.6, 20.2, 20.5], "B": [20.0, 20.1, 20.1, 20.1, 20.1, 20.2]}
    pre, blk = preload_per_room(plan, fc, 1.5)
    assert blk == "2–5" and pre["A"] == 1.2 and pre["B"] == 0.0
    assert preload_per_room(plan, fc, 0.5)[0]["A"] == 0.5
    # blokering kun 1 time eller for langt fremme: ingen
    assert preload_per_room([{"blocked": False}, {"blocked": True}, {"blocked": False}], {"A": [1, 2, 3]}, 1.5)[0] == {}
    assert preload_per_room([{"blocked": False}] * 6 + [{"blocked": True}] * 3, {"A": [20.0] * 9}, 1.5)[0] == {}


def test_learned_watt_is_moving_average() -> None:
    w = learn_w({}, "High 23", 440)
    assert w == {"High 23": 440}
    assert learn_w(w, "High 23", 540)["High 23"] == 450


def test_band() -> None:
    assert band(2.3) == "0" and band(-0.1) == "-5" and band(7.0) == "5" and band(None) is None


def test_room_gain_removes_cooling_and_free_heat() -> None:
    """Varmepumpens andel: målt ændring minus afkøling mod ude og opdrift (gratis varme) i perioden."""
    g = room_gain(20.0, 20.1, 0.25, 0.0, 0.02, 0.1, [])
    # uden varme: 0,25 t × (0,1 − 0,02·20) = −0,075 °C → varmepumpen stod for 0,175 °C
    assert abs(g - 0.175) < 1e-9


def test_efficient_step_prefers_more_heat_per_kwh() -> None:
    """Lavt trin med bedre virkning vælges, når det dækker planens varme – ellers et højere."""
    eff: dict = {}
    for _ in range(10):
        eff = eff_update(eff, "Low 20", 0.06, 0.08)   # 0,75 °C/kWh el
        eff = eff_update(eff, "High 23", 0.10, 0.20)  # 0,50 °C/kWh el
    e_low, e_high = eff_per_kwh(eff, "Low 20"), eff_per_kwh(eff, "High 23")
    assert abs(e_low - 0.75) < 0.01 and abs(e_high - 0.5) < 0.01
    w, e = [320.0, 800.0], [e_low, e_high]
    # plan 300 W ved gennemsnitlig virkning (0,625) = 187 varme-enheder: Low giver 240 → Low
    assert efficient_step(w, e, 300) == 0
    # plan 600 W = 375: kun High (400) dækker
    assert efficient_step(w, e, 600) == 1
    assert eff_per_kwh(eff_update({}, "x", 0.1, 0.1), "x") is None  # for få målinger


def test_ventilation_effect_compares_same_steps() -> None:
    """Ventilationens effekt: virkning med og uden på de samme trin."""
    from custom_components.varmemodel.coordinator import VarmemodelCoordinator

    eff: dict = {}
    for _ in range(10):
        eff = eff_update(eff, "Low 20|vent til", 0.12, 0.1)
        eff = eff_update(eff, "Low 20|vent fra", 0.10, 0.1)
    assert VarmemodelCoordinator._vent_effect(eff) == 20
    assert VarmemodelCoordinator._vent_effect({}) is None


def test_choose_step_calm_up_every() -> None:
    """Rolig opstart: højst ét trin op pr. halve time."""
    from custom_components.varmemodel.air_control import choose_step

    i, ch, _ds, why = choose_step(3, 8, {"A": -0.2}, False, 10_000.0, 10_000.0 - 1000, None, up_every=1800)
    assert i == 3 and "halve time" in why
    i, ch, _ds, why = choose_step(3, 8, {"A": -0.2}, False, 10_000.0, 10_000.0 - 1900, None, up_every=1800)
    assert i == 4


def test_choose_step_calm_holds_when_room_rises() -> None:
    """Rolig opstart: et rum under gulvet, der stiger nok på trinnet, får ikke et trin mere; ellers ét op pr. halve time."""
    from custom_components.varmemodel.air_control import choose_step

    i, _c, _d, why = choose_step(6, 12, {"A": -1.0}, False, 10_000.0, 10_000.0 - 1900, None, up_every=1800, rising={"A": 0.3}, min_rise=0.2)
    assert i == 6 and "stiger" in why and "holder" in why
    i, _c, _d, why = choose_step(6, 12, {"A": -1.0}, False, 10_000.0, 10_000.0 - 1900, None, up_every=1800, rising={"A": 0.05}, min_rise=0.2)
    assert i == 7 and "stiger kun" in why


def test_defrosts_are_read_from_the_power_curve() -> None:
    """Luft-luft uden afrimningsføler: en afrimning er et kort dyk midt i driften – effekten falder til under halvdelen i
    nogle minutter, og varmepumpen kører videre. En kort slukning (helt ned på slukket-effekten), et langt stop og et dyk
    uden drift bagefter tæller ikke; to dyk lige efter hinanden er én hændelse."""
    from custom_components.varmemodel.air_control import power_defrosts

    def run(minutes: list[tuple[int, float]]) -> list[tuple[float, float]]:
        """(antal minutter, W) i forlængelse af hinanden → et punkt hvert 10. sekund."""
        out, t = [], 0.0
        for n, w in minutes:
            for _ in range(n * 6):
                out.append((t, w))
                t += 10
        return out

    # 20 min. drift ved 700 W, dyk til 105 W i 3 min., videre ved 600 W og et løft til 1800 W: én afrimning
    pts = run([(20, 700.0), (3, 105.0), (8, 600.0), (6, 1800.0), (20, 700.0)])
    assert power_defrosts(pts, 150.0, 5.0) == [(20 * 60.0, 23 * 60.0, 105.0)]
    assert power_defrosts(pts, 150.0) == [(20 * 60.0, 23 * 60.0, 105.0)]  # slukket-effekten er ikke kendt endnu
    # helt ned på slukket-effekten: en kort slukning, ingen afrimning
    assert power_defrosts(run([(20, 700.0), (4, 6.0), (20, 700.0)]), 150.0, 5.0) == []
    # for langt (15 min.) eller ingen drift bagefter: et stop
    assert power_defrosts(run([(20, 700.0), (15, 105.0), (20, 700.0)]), 150.0, 5.0) == []
    assert power_defrosts(run([(20, 700.0), (3, 105.0), (30, 8.0)]), 150.0, 5.0) == []
    # varmepumpen kørte ikke før (under »kører«): intet dyk at tale om
    assert power_defrosts(run([(20, 100.0), (3, 20.0), (20, 100.0)]), 150.0, 5.0) == []
    # to dyk med to minutter imellem er samme hændelse (det laveste gælder) – her ender det på slukket: ingen afrimning
    two = run([(20, 700.0), (1, 200.0), (2, 500.0), (4, 6.0), (20, 700.0)])
    assert power_defrosts(two, 150.0, 5.0) == [] and len(power_defrosts(two, 150.0)) == 1
    # et enkelt udfald på 10 sekunder er ikke et dyk (der regnes på minutgennemsnit) – heller ikke uden kendt slukket-effekt
    assert power_defrosts(run([(30, 700.0)])[:100] + [(1000.0, 0.0)] + run([(30, 700.0)])[101:], 150.0) == []


def test_min_fan_shapes_the_ladder() -> None:
    """Min. blæser: blæserne under den – og »quiet« – udgår (et fjernt rum får ikke del i varmen ved lav blæser). Ligger
    den over maks. blæser (fx om natten), vinder maks.: stigen er så kun temperaturer."""
    fans = ["Low", "LowMid", "Mid", "HighMid", "High"]
    full = build_ladder(fans, "High", 19.5, 22.5, 0.5, quiet=True)
    assert [(x.preset or x.fan) for x in full[:6]] == ["quiet", "Low", "LowMid", "Mid", "HighMid", "High"] and len(full) == 6 * 7
    mid = build_ladder(fans, "High", 19.5, 22.5, 0.5, quiet=True, floor="Mid")
    assert [(x.preset or x.fan, x.setpoint) for x in mid[:4]] == [("Mid", 19.5), ("HighMid", 19.5), ("High", 19.5), ("Mid", 20.0)] and len(mid) == 3 * 7
    assert all(x.fan in ("Mid", "HighMid", "High") and x.preset is None for x in mid)
    # min. = maks.: kun temperaturer
    top = build_ladder(fans, "High", 19.5, 22.5, 0.5, quiet=True, floor="High")
    assert {x.fan for x in top} == {"High"} and [x.setpoint for x in top] == [19.5, 20.0, 20.5, 21.0, 21.5, 22.0, 22.5]
    # natten har lavere maks. end min.: støjgrænsen vinder
    night = build_ladder(fans, "LowMid", 19.5, 22.5, 0.5, quiet=True, floor="High")
    assert {x.fan for x in night} == {"LowMid"} and len(night) == 7
    # »quiet« som min. (eller ingen): som før
    assert build_ladder(fans, "High", 19.5, 22.5, 0.5, quiet=True, floor="quiet") == full
    assert build_ladder(fans, "High", 19.5, 22.5, 0.5, quiet=True, floor=None) == full
    # en varmepumpe uden blæservalg: ét trin pr. temperatur
    assert [(x.fan, x.preset, x.setpoint) for x in build_ladder([], None, 20.0, 20.5, 0.5)] == [(None, None, 20.0), (None, None, 20.5)]


def test_what_one_step_learns_is_shared_with_the_others() -> None:
    """Virkningen deles: nat og dag har hver sin maks. blæser og dermed hver sine trin, men samme setpunkt over gulvet – et
    trin uden egne målinger bruger de andre blæseres tal for samme setpunkt (»delt«) og ellers et skøn mellem de nærmeste
    lærte setpunkter (»skøn«). Forbruget deles ikke (0.52.0): det er trinnets egne målinger pr. blæser og setpunkt, i
    udebåndet, ellers ved alle udetemperaturer – og først med mindst W_MIN_N målinger."""
    from custom_components.varmemodel.air_control import W_MIN_N, eff_lookup, split_label, w_count, w_key, w_own

    assert split_label("HighMid +0.5|vent til@0") == ("HighMid", 0.5, "|vent til", "0")
    assert split_label("quiet +0.0") == ("quiet", 0.0, "", None) and split_label("High +3.0@-5") == ("High", 3.0, "", "-5")
    assert split_label("noget andet") is None
    fans = {"quiet", "Low", "Mid", "HighMid", "High"}
    assert w_key("powerful", 20) == "powerful|20.0" and w_key("High", 21.0, "0") == "High|21.0@0"
    w = {"HighMid|20.0": 312, "HighMid|20.0@0": 313, "HighMid|21.0": 625, "High|21.0": 438, "High|21.0@0": 470}
    n = {"HighMid|20.0": 20, "HighMid|20.0@0": W_MIN_N, "HighMid|21.0": 9, "High|21.0": W_MIN_N, "High|21.0@0": W_MIN_N - 1}
    assert w_own(w, n, "HighMid", 20.0, "0") == (313, "trin", W_MIN_N)  # egne målinger i udebåndet
    assert w_own(w, n, "HighMid", 20.0, "-10") == (312, "trin", 20)  # uden for båndet: alle udetemperaturer
    assert w_own(w, n, "High", 21.0, "0") == (438, "trin", W_MIN_N)  # for få målinger i båndet: alle udetemperaturer
    # intet lånes: hverken fra en anden blæser på samme temperatur eller fra samme blæser på en anden temperatur
    assert w_own(w, n, "High", 20.0, "0") == (None, None, 0) and w_own(w, n, "Mid", 21.0) == (None, None, 0)
    assert w_own({"High|20.0": 400}, {"High|20.0": W_MIN_N - 1}, "High", 20.0) == (None, None, W_MIN_N - 1)  # for få målinger
    assert w_count(w_count({}, "High|20.0"), "High|20.0") == {"High|20.0": 2}

    eff = {"HighMid +0.5|vent til": [0.254, 0.52, 7], "High +0.5|vent til": [0.197, 0.24, 3],
           "HighMid +3.0|vent fra": [0.414, 0.74, 5], "HighMid +3.0|vent til": [0.580, 0.87, 6], "HighMid +2.0|vent til": [0.9, 1.0, 9]}
    assert eff_lookup(eff, "HighMid", 2.0, "|vent til", None, fans)[:2] == (0.9, "trin")
    v, src, n = eff_lookup(eff, "High", 0.5, "|vent til", "0", fans)  # hverken nat eller dag har nok alene – sammen har de
    assert src == "delt" and n == 10 and abs(v - (0.254 + 0.197) / (0.52 + 0.24)) < 1e-9
    v, src, n = eff_lookup(eff, "High", 3.0, "|vent til", None, fans)  # samme ventilation har ikke nok: uanset ventilation
    assert src == "delt" and n == 11 and abs(v - (0.414 + 0.580) / (0.74 + 0.87)) < 1e-9
    v, src, n = eff_lookup(eff, "High", 1.0, "|vent fra", None, fans)  # intet på +1,0: mellem +0,5 og +2,0
    lo, hi = (0.254 + 0.197) / 0.76, 0.9
    assert src == "skøn" and n == 0 and abs(v - (lo + (hi - lo) * 0.5 / 1.5)) < 1e-9
    assert eff_lookup({"HighMid +0.5": [0.2, 0.5, 3]}, "High", 0.5) == (None, None, 0)  # for få kvarterer: ikke lært


def test_powerful_is_the_top_fan_on_the_way_up_only() -> None:
    """»powerful« som maks. blæser: øverst på hver temperatur; op går stigen på powerful, ned springer den over den
    (den larmer)."""
    from custom_components.varmemodel.air_control import POWERFUL, build_ladder, down_from, up_from

    lad = build_ladder(["Low", "Mid", "High"], POWERFUL, 20.0, 21.0, 0.5, floor="Mid")
    names = [(x.preset or x.fan, x.setpoint) for x in lad]
    assert names == [("Mid", 20.0), ("High", 20.0), (POWERFUL, 20.0), ("Mid", 20.5), ("High", 20.5), (POWERFUL, 20.5),
                     ("Mid", 21.0), ("High", 21.0), (POWERFUL, 21.0)]
    assert lad[2].fan == "High"
    # op: High 20,0 → powerful 20,0 → powerful 20,5
    assert up_from(lad, 1) == 2 and up_from(lad, 2) == 5
    # ned: powerful 21,0 → High 21,0 → … Mid 21,0 → High 20,5 (powerful 20,5 springes over)
    assert down_from(lad, 8) == 7 and down_from(lad, 6) == 4 and down_from(lad, 3) == 1
    # uden powerful som maks.: som før
    assert all(x.preset is None for x in build_ladder(["Low", "Mid", "High"], "High", 20.0, 21.0, 0.5))


def test_build_ladder_with_few_levels() -> None:
    """0.48.0: stigen med få niveauer – laveste og højeste blæser (+ powerful) på hver temperatur, temperaturerne i hele
    grader, og toppen er altid med, også når spændet ikke går op i trinnet."""
    from custom_components.varmemodel.air_control import POWERFUL

    lad = build_ladder(["Low", "Mid", "HighMid", "High"], POWERFUL, 20.0, 22.0, 1.0, floor="HighMid", few=True)
    assert [(x.fan, x.preset, x.setpoint) for x in lad] == [
        (f, p, sp) for sp in (20.0, 21.0, 22.0) for f, p in (("HighMid", None), ("High", None), ("High", POWERFUL))]
    lad = build_ladder(["Low", "Mid", "HighMid", "High"], "High", 20.5, 22.0, 1.0, few=True)
    assert [(x.fan, x.setpoint) for x in lad] == [("Low", 20.5), ("High", 20.5), ("Low", 21.5), ("High", 21.5), ("Low", 22.0), ("High", 22.0)]
    # uden få niveauer er alt som før
    assert len(build_ladder(["Low", "Mid", "HighMid", "High"], "High", 20.0, 22.0, 0.5)) == 4 * 5



def _stats(per_fan: dict[str, list[float]], room: str, days: int = 4, kwh: float = 0.15):
    """Statistik som stigen lærer den: hvert tal er ét kvarters °C pr. kWh el, fordelt over ``days`` døgn."""
    from custom_components.varmemodel.air_control import stat_update

    st: dict = {}
    for fan, xs in per_fan.items():
        for k, x in enumerate(xs):
            st[fan] = stat_update(st.get(fan, {}), room, x * kwh, kwh, 1000 + (k * days) // len(xs))  # i tidsorden
    return st


def test_ladder_by_data_prefers_the_fan_that_reaches_the_cold_room() -> None:
    """0.50.0/0.50.1 (brugeren 30/11-2026: »modellen må gennemskue om powerful og lavere setpunkt er bedre end højere setpunkt
    og high« – »et større datagrundlag er nødt til at beslutte, baseret på fakta«): trinene sorteres efter den varme, de giver
    de rum, der mangler den – men kun det, data viser sikkert, tæller. Når powerful tydeligt når det fjerne rum og High ikke
    (målt over flere døgn), går stigen fra High på 21 °C direkte til powerful – og forbruget på samme blæser regnes stigende
    med temperaturen, så den laveste temperatur vinder ved samme varme."""
    from custom_components.varmemodel.air_control import (
        best_ratio,
        fan_facts,
        monotone,
        need_weights,
        stat_mean_se,
        steepest_up,
        useful_heat,
        useful_ladder,
        useful_target,
    )

    # Vægte: rum under målet efter hvor meget de mangler; ellers det koldeste (inden for 0,1 °C)
    nw = need_weights({"A": -0.3, "B": -0.1, "C": 0.4})
    assert set(nw) == {"A", "B"} and abs(nw["A"] - 0.75) < 1e-9 and abs(nw["B"] - 0.25) < 1e-9
    assert need_weights({"A": 0.05, "B": 0.1, "C": 0.4}) == {"A": 0.5, "B": 0.5} and need_weights({}) == {}
    # Statistikken: middel, usikkerhed, kvarterer og døgn
    st = _stats({"High": [0.05, 0.06, 0.04, 0.05] * 8, "powerful": [0.70, 0.78, 0.72, 0.74] * 6}, "Fjern")
    m, se, n, d = stat_mean_se(st["powerful"]["Fjern"])
    assert abs(m - 0.735) < 0.01 and 0 < se < 0.02 and n == 24 and d == 4
    f = fan_facts(st, ["HighMid", "High", "powerful"], "Fjern")
    # tydelig forskel: powerful højt, High lavt (begge trukket mod det fælles middel med usikkerheden); HighMid uden målinger
    # er ikke bevist bedre end den dårligste målte
    # (pr. driftstime ved 0,6 kWh el i timen: 0,44 og 0,03)
    assert f["powerful"] > 0.4 and f["High"] < 0.1 and f["HighMid"] == f["High"]
    # for få døgn (alt målt på ét døgn) eller kun én blæser: ingen fakta
    assert fan_facts(_stats({"High": [0.05] * 20, "powerful": [0.7] * 20}, "Fjern", days=1), ["High", "powerful"], "Fjern") is None
    assert fan_facts(_stats({"powerful": [0.7] * 20}, "Fjern"), ["High", "powerful"], "Fjern") is None
    # forskel inden for usikkerheden (støjende målinger): ingen blæser foretrækkes
    noisy = _stats({"High": [0.1, 1.3, 0.2, 1.2] * 3, "powerful": [0.3, 1.1, 0.0, 1.4] * 3}, "Naer")
    fn = fan_facts(noisy, ["High", "powerful"], "Naer")
    assert fn is not None and abs(fn["High"] - fn["powerful"]) < 1e-9
    # Forbruget på samme blæser stiger med temperaturen: 810/643/493 W (målt ved forskellige forhold) puljes
    assert monotone([810, 643, 493]) == [648.6666666666666] * 3 and monotone([300, 350, 340, 500]) == [300, 345, 345, 500]
    facts = {"Fjern": f}
    w = {"Fjern": 1.0}
    rungs = [("HighMid", 20.0, 324), ("High", 20.0, 340), ("High", 21.0, 430), ("High", 22.0, 441),
             ("powerful", 20.0, 649), ("powerful", 21.0, 649), ("powerful", 22.0, 649)]
    ws = [float(x[2]) for x in rungs]
    heat = [useful_heat(x[2], 0.4, x[0], facts, w) or 0.0 for x in rungs]
    assert useful_heat(None, 0.4, "High", facts, w) is None and useful_heat(500, 0.4, "Mid", {}, w) == 0.2
    keep = useful_ladder(ws, heat)
    lad = [rungs[k] for k in keep]
    kw, kh = [ws[k] for k in keep], [heat[k] for k in keep]
    assert all(b >= a for a, b in zip(kh, kh[1:])) and all(b >= a for a, b in zip(kw, kw[1:]))
    # (0.89.0) slukket er også et trin: de lave blæsere giver det fjerne rum langt mindre varme pr. kWh el end powerful, så
    # de er ikke et trin »ned« – samme varme fås billigere med powerful i kortere tid. Stigen begynder på powerful
    assert {x[0] for x in lad} == {"powerful"} and lad[0] == ("powerful", 20.0, 649)
    assert lad[useful_target(kw, kh, 470)][0] == "powerful" and lad[best_ratio(kw, kh)] == ("powerful", 20.0, 649)
    # … men et lavere trin med mindst lige så meget varme pr. kWh el bliver (inden for 5 %): det holder rummene for mindre
    assert useful_ladder([300.0, 400.0, 600.0], [0.24, 0.33, 0.40]) == [0, 1, 2]
    assert useful_ladder([401.0, 424.0], [0.251, 0.337]) == [1]  # 0,63 mod 0,79 °C pr. kWh el: det lave trin udgår
    # op fra det laveste trin: det trin, der giver mest ekstra varme pr. ekstra watt
    assert steepest_up([300.0, 400.0, 600.0], [0.24, 0.33, 0.40], 0) == 1
    assert useful_target(kw, kh, 0) == 0 and useful_target(kw, kh, None) is None


def test_self_stops_are_the_units_own_stops_not_the_controls() -> None:
    """Jævn drift (0.72.0): varmepumpens egne stop læses af el-effekten – et fald til slukket midt i driften, som
    styringen ikke har bedt om. Et dyk, der ikke når ned, et stop fra styringen og et stop lige efter et skift tæller ikke."""
    from custom_components.varmemodel.air_control import self_stops

    def series(vals: list[float], t0: float = 0.0) -> list[tuple[float, float]]:
        return [(t0 + 60 * i + 30, float(v)) for i, v in enumerate(vals)]  # én måling pr. minut

    pts = series([330] * 10 + [8, 7, 8] + [330] * 12 + [300, 258, 216, 192, 191, 305] + [330] * 6 + [9, 7, 7] + [330] * 5)
    on = [(0.0, 10_000.0)]
    assert self_stops(pts, 150, 30, on, []) == [(600.0, 780.0), (2220.0, 2400.0)]  # i gang igen efter tre minutter
    assert self_stops(pts, 150, 30, [(0.0, 650.0)], []) == []  # klimaentiteten gik fra varme ved stoppet: styringens stop
    assert self_stops(pts, 150, 30, on, [590.0]) == [(2220.0, 2400.0)]  # lige efter et skift af setpunkt/blæser
    # et stop sidst i målingerne, som ikke er kommet i gang igen – og minutter uden målinger holder den sidste værdi
    tail = series([330] * 10) + [(630.0, 6.0), (1230.0, 6.0)]
    assert self_stops(tail, 150, 30, on, []) == [(600.0, None)]
    assert self_stops([], 150, 30, on, []) == [] and self_stops(series([6] * 30), 150, 30, on, []) == []


def test_depth_lift_and_lowest_step_are_learned_from_the_house() -> None:
    """Dybden (så langt under føleren stopper varmepumpen selv), stigens laveste trin ud fra den, og løftet (varmepumpens
    egen luft på en føler) – robuste over for én skæv måling og hurtige til at følge en flyttet føler."""
    from custom_components.varmemodel.air_control import jet_lift, jet_share, ladder_below, stop_depth

    assert stop_depth([1.6, 1.5]) is None and stop_depth([]) is None  # for få stop: ikke lært
    assert stop_depth([1.6, 1.5, 1.7]) == 1.6 and stop_depth([1.6, 0.6, 1.5, 1.7, 1.6]) == 1.5  # det næstlaveste
    assert stop_depth([0.6] * 12 + [1.8] * 12) == 1.8  # kun de seneste 12 tæller
    # laveste trin: en margen fra dybden, i halve grader, og aldrig længere nede end det aftalte tal
    assert [ladder_below(d, 1.5) for d in (None, 2.4, 1.9, 1.6, 1.5, 1.4, 0.9, 0.3)] == [1.5, 1.5, 1.5, 1.0, 1.0, 1.0, 0.5, 0.0]
    # løftet: medianen af de seneste tre stop – en flyttet føler slår igennem efter to stop; små fald er afkøling
    assert jet_lift([0.2, 0.3, 0.4, 0.2]) == 0.3 and jet_lift([0.2, 0.3, 0.4, 0.2, 1.0, 0.8]) == 0.8
    assert jet_lift([0.1, 0.2, 0.1]) == 0.0 and jet_lift([]) == 0.0 and jet_lift([3.0, 2.5, 2.8]) == 2.0
    # … og føleren har det hele et kvarter efter en start, intet et kvarter efter et stop
    assert jet_share(True, 0, 450, 900) == 0.5 and jet_share(True, 0, 5000, 900) == 1.0
    assert jet_share(False, 0, 450, 900) == 0.5 and jet_share(False, 0, 5000, 900) == 0.0 and jet_share(False, -1e12, 0, 900) == 0.0


def test_rest_at_top_replaces_the_units_own_stops() -> None:
    """Pause på stigens højeste setpunkt: er føleren ved enheden nået dybden over toppen, ville varmepumpen stoppe selv –
    så slukker styringen lige før og starter først, når der er plads til en lang kørsel (løftet + AIR_RUN_ROOM)."""
    from custom_components.varmemodel.air_control import rest_at_top
    from custom_components.varmemodel.const import AIR_RUN_ROOM, AIR_STOP_NEAR

    top, depth, lift = 21.0, 1.5, 0.8
    limit, start = top + depth - AIR_STOP_NEAR, round(top + depth - AIR_STOP_NEAR - lift - AIR_RUN_ROOM, 2)
    assert rest_at_top(True, 22.3, top, depth, lift, False) == (False, limit, start)  # kører, under grænsen
    assert rest_at_top(True, 22.4, top, depth, lift, False)[0]  # ved grænsen: pause
    assert rest_at_top(False, 21.6, top, depth, lift, False)[0]  # slukket, men ikke plads til en lang kørsel endnu
    assert not rest_at_top(False, start, top, depth, lift, False)[0]  # faldet nok: må starte
    assert not rest_at_top(True, 23.0, top, depth, lift, True)[0]  # et rum mangler varme: ingen pause, stigen går op
    assert rest_at_top(True, 23.0, top, None, lift, False) == (False, None, None)  # dybden er ikke lært: som før
    assert rest_at_top(True, None, top, depth, lift, False) == (False, None, None)  # ingen føler ved enheden
    # en højere top giver plads: samme temperatur, ingen pause
    assert not rest_at_top(True, 22.6, 22.5, depth, lift, False)[0] and not rest_at_top(False, 22.0, 22.5, depth, lift, False)[0]


def test_a_rest_at_top_holds_when_a_room_tips_over_its_limit() -> None:
    """0.78.0: en pause, der er i gang, holder mindst AIR_REST_MIN_OFF, også når et rum begynder at mangle varme imens – et
    rum, der vipper om sin grænse, gav ellers pauser på en halv time og korte kørsler (målt: 4 starter på 5 timer). Er føleren
    faldet til startgrænsen, må den starte før; og uden en pause i gang gælder behovet straks, som før."""
    from custom_components.varmemodel.air_control import rest_at_top
    from custom_components.varmemodel.const import AIR_REST_MIN_OFF

    top, depth, lift = 21.0, 1.5, 1.6
    _r, _limit, start = rest_at_top(False, 21.5, top, depth, lift, False)
    assert rest_at_top(False, 21.5, top, depth, lift, True, 900)[0]  # pausen har varet et kvarter: holder, selv om et rum mangler varme
    assert rest_at_top(False, 21.5, top, depth, lift, True, AIR_REST_MIN_OFF - 60)[0]
    assert not rest_at_top(False, 21.5, top, depth, lift, True, AIR_REST_MIN_OFF)[0]  # en time: nu må den starte
    assert not rest_at_top(False, start, top, depth, lift, True, 900)[0]  # føleren er faldet til startgrænsen: start før
    assert not rest_at_top(False, 21.5, top, depth, lift, True)[0]  # slukket af andre grunde (ingen pause i gang): behovet gælder straks
    assert rest_at_top(False, 21.5, top, depth, lift, False, 2 * AIR_REST_MIN_OFF)[0]  # intet rum mangler varme: til startgrænsen
    assert not rest_at_top(True, 23.0, top, depth, lift, True, 900)[0]  # kører den, begynder ingen pause, mens et rum mangler varme


def test_the_sensor_jump_is_learned_in_two_parts() -> None:
    """0.78.0: springet i rummets føler læres i to dele – det, selve starten flytter den, og det, hvert hastighedstrin flytter
    den. Målt i drift flytter et skift mellem høj og lav hastighed næsten ikke føleren, mens et start/stop flytter den omkring
    en grad: talt ens ville nattens og dagens skift trække springet mod nul. ``spring_at`` lægger de to dele sammen for den
    hastighed, der spørges om; kan delene ikke skilles ad, gælder medianen af start/stop, som før."""
    from custom_components.varmemodel.air_control import spring_at, vent_spring, vent_spring_parts

    rnd = _noise(11)
    # omrøringen: −1,0 °C ved start, næsten intet pr. trin (−0,01). Start på 7, nat 7 → 1, dag 1 → 7, stop fra 1, start på 7 …
    ev = [(1.0, 7.0), (0.0, -6.0), (0.0, 6.0), (-1.0, -7.0), (1.0, 1.0), (0.0, 6.0), (0.0, -6.0), (-1.0, -1.0)]
    events = [(o, v, -1.0 * o - 0.01 * v + 0.05 * rnd()) for o, v in ev]
    p = vent_spring_parts(events)
    assert p is not None and abs(p["spring_a"] + 1.0) < 0.1 and abs(p["spring_b"] + 0.01) < 0.02 and p["spring_n"] == 8
    j7, sure7 = spring_at(p, 7.0, 3)
    j1, sure1 = spring_at(p, 1.0, 3)
    assert abs(j7 + 1.07) < 0.12 and sure7 and abs(j1 + 1.01) < 0.12 and sure1
    # talt ens (alle hændelser som start/stop) ville hastighedsskiftene trække springet mod nul
    naive = vent_spring([(1.0 if v > 0 else -1.0) * j for _o, v, j in events], 3)
    assert abs(naive["spring"]) < 0.8 * abs(j7)
    # en enkelt hændelse med udluftning (−3 °C) tages ud
    q = vent_spring_parts([*events, (0.0, 6.0, -3.0)])
    assert q["spring_n"] == 8 and abs(q["spring_a"] - p["spring_a"]) < 0.05
    # kun start/stop på samme hastighed, kun hastighedsskift, eller for få hændelser: delene kan ikke skilles ad
    assert vent_spring_parts([(1.0, 7.0, -1.0), (-1.0, -7.0, 1.0), (1.0, 7.0, -1.1)]) is None
    assert vent_spring_parts([(0.0, 6.0, 0.1), (0.0, -6.0, 0.0), (0.0, 6.0, -0.1)]) is None
    assert vent_spring_parts([(1.0, 7.0, -1.0), (0.0, -6.0, 0.0)]) is None and vent_spring_parts([]) is None
    # … så gælder det, der er målt ved start/stop
    old = {"spring": -1.05, "spring_n": 3, "spring_sikker": True}
    assert spring_at(old, 7.0, 3) == (-1.05, True) and spring_at({"k": 0.01}, 7.0, 3) == (None, False) and spring_at(None, 7.0, 3) == (None, False)
    # for få hændelser: tallet vises, men er ikke sikkert
    few = vent_spring_parts(events[:3])
    assert few is not None and not spring_at(few, 7.0, 4)[1]


def test_no_start_right_before_a_block() -> None:
    """0.78.0: en start under en halv time før en blokering springes over (målt: en start 13 min. før blokeringen kl. 17) –
    varmepumpen når ikke en rigtig kørsel, før den skal slukkes igen. Blokeringer, der er begyndt, tæller ikke."""
    from custom_components.varmemodel.air_control import block_too_close
    from custom_components.varmemodel.const import AIR_PRE_BLOCK_MIN

    now = 1_000_000.0
    assert block_too_close(now, [now + 13 * 60, now + 5 * 3600]) == now + 13 * 60
    assert block_too_close(now, [now + AIR_PRE_BLOCK_MIN - 1]) == now + AIR_PRE_BLOCK_MIN - 1
    assert block_too_close(now, [now + AIR_PRE_BLOCK_MIN]) is None and block_too_close(now, [now + 3600]) is None
    assert block_too_close(now, [now - 600, now + 3 * 3600]) is None and block_too_close(now, []) is None


def _noise(seed: int = 7):
    """Jævnt fordelt støj i [−1, 1] – samme tal hver gang."""
    x = seed

    def nxt() -> float:
        nonlocal x
        x = (1103515245 * x + 12345) % 2 ** 31
        return x / 2 ** 30 - 1.0

    return nxt


def test_ventilation_effect_is_learned_per_speed_step() -> None:
    """0.74.0 (brugeren 7/12-2026: »varmemodellen er nødt til at gøre det, baseret på data«): det, et rum får fra luften ved
    enheden, følger forskellen – rest = (l + k · hastighed) · forskel. ``vent_fit`` finder l (rummodellens nabo-led rettet,
    fx for en lukket dør) og k (pr. hastighedstrin) af kvartererne, også med følernes støj (0,1 °C pr. kvarter = 0,4 °C/t)."""
    from custom_components.varmemodel.air_control import vent_fit, vent_fit_ok

    rnd = _noise()
    rows = []
    for speed, n in ((0, 40), (1, 40), (7, 40), (10, 12)):
        for i in range(n):
            diff = 1.5 + 2.5 * (i % 8) / 7
            rows.append((speed, diff, (-0.057 + 0.0141 * speed) * diff + 0.2 * rnd()))
    f = vent_fit(rows)
    assert f is not None and abs(f["k"] - 0.0141) < 0.003 and abs(f["l"] + 0.057) < 0.02
    assert f["n"] == len(rows) and f["n_til"] == 92 and f["k"] > 5 * f["se_k"] and vent_fit_ok(f, 16, 2.0)
    # en dør på klem eller udluftning i et par kvarterer flytter ikke tallet: de stikker ud og kasseres
    wild = vent_fit([*rows, (7, 3.0, 4.0), (0, 3.0, -4.0)])
    assert wild["udskud"] >= 2 and abs(wild["k"] - f["k"]) < 0.002
    # har hastigheden ikke varieret, kan dørens og ventilationens del ikke skilles ad
    assert vent_fit([(7, 1.0 + 0.1 * i, 0.3) for i in range(40)]) is None
    assert vent_fit(rows[:3]) is None
    # for få kvarterer med ventilationen kørende, eller en virkning, der ikke er sikkert over nul: tallet bruges ikke
    few = vent_fit([*rows[:40], *rows[80:90]])
    assert few is not None and few["n_til"] == 10 and not vent_fit_ok(few, 16, 2.0)
    rnd = _noise(3)
    flat = vent_fit([(v, 2.0 + (i % 5) / 4, 0.2 * rnd()) for v in (0, 1, 7) for i in range(30)])
    assert flat is not None and not vent_fit_ok(flat, 16, 2.0) and not vent_fit_ok(None, 16, 2.0)


def test_ventilation_speed_follows_the_need() -> None:
    """Hastigheden efter behov: rummets tab plus det, det skal stige, delt med forskellen til luften ved enheden er den
    kobling, der skal til; koblingen uden ventilation trækkes fra, og resten deles med det, et hastighedstrin giver.
    Tallene er et værelse bag en lukket dør: taber 0,27 °C/t, 0,024 pr. time pr. °C uden ventilation, 0,0141 pr. trin."""
    from custom_components.varmemodel.air_control import vent_speed_need, vent_speed_pick

    hold = vent_speed_need(0.27, 0.0, 3.0, 0.024, 0.0141)
    assert hold is not None and 4.6 < hold < 4.8  # 3 °C varmere luft: hastighed 5 holder rummet
    assert vent_speed_need(0.27, 0.0, 1.5, 0.024, 0.0141) > 10  # 1,5 °C varmere: ikke engang 10 er nok
    assert vent_speed_need(0.27, 0.0, 7.0, 0.024, 0.0141) < 1.1  # hastighed 1 holder først ved 7 °C varmere luft
    # 0,1 °C under gulvet, oppe igen på en time: godt to trin mere
    assert 2.2 < vent_speed_need(0.27, 0.1, 3.0, 0.024, 0.0141) - hold < 2.5
    # luften ved enheden er ikke varmere, eller virkningen pr. trin er ikke over nul: ventilationen kan ikke hjælpe
    assert vent_speed_need(0.27, 0.0, 0.0, 0.024, 0.0141) is None and vent_speed_need(0.27, 0.0, 3.0, 0.024, 0.0) is None
    # trinnet: op med det samme, ned først når behovet er et halvt trin under det næste trin ned; altid 1–højeste
    assert vent_speed_pick(4.7, None, 7, 0.5) == 5 and vent_speed_pick(4.7, 3, 7, 0.5) == 5
    assert vent_speed_pick(3.6, 5, 7, 0.5) == 5 and vent_speed_pick(3.4, 5, 7, 0.5) == 4
    assert vent_speed_pick(12.3, 5, 7, 0.5) == 7 and vent_speed_pick(-2.0, 5, 7, 0.5) == 1 and vent_speed_pick(0.2, None, 1, 0.5) == 1
    assert vent_speed_pick(6.2, 9, 4, 0.5) == 4 and vent_speed_pick(2.0, 9, 4, 0.5) == 3  # natten begynder: aldrig over den højeste tilladte


def test_ventilation_learning_state_door_and_jump() -> None:
    """0.77.0 (brugeren 7/12-2026: »modellen må kunne gennemskue om rummene er med åben eller lukket dør … den pustes trods alt
    ind nede ved gulvet, så det kan jo nemt cirkulere kold luft«). Tre ting læses af målingerne:

    - Tilstanden: »ingen virkning« er et måleresultat (nok målinger, ventilationen varmer ikke rummet) – ikke det samme som,
      at virkningen endnu læres.
    - Døren nu: koblingen uden ventilation for de seneste målinger alene, med virkningen pr. hastighedstrin holdt fast.
    - Springet: det, føleren flytter sig i den første time efter et start (og det modsatte efter et stop) – brugt, når det
      er målt nok gange; og ventilationen gavner kun rummet, når den giver mere på en time, end føleren springer ned."""
    from custom_components.varmemodel.air_control import vent_helps, vent_now, vent_spring, vent_state

    ok = {"k": 0.014, "se_k": 0.003, "n_til": 40}
    assert vent_state(ok, 16, 2.0) == "sikker" and vent_state({**ok, "n_til": 10}, 16, 2.0) == "læres" and vent_state(None, 16, 2.0) == "læres"
    assert vent_state({**ok, "k": 0.004}, 16, 2.0) == "usikker"  # over nul, men ikke sikkert: tallet bruges, som det er
    assert vent_state({**ok, "k": -0.002}, 16, 2.0) == "ingen" and vent_state({**ok, "k": 0.0}, 16, 2.0) == "ingen"

    # døren: rummet får 0,20 pr. time pr. °C fra gangen (åben dør), rummodellen regner med 0,08, ventilationen lægger 0,014 pr. trin
    rows = [(v, d, (0.20 - 0.08 + 0.014 * v) * d) for v in (0, 5) for d in (0.6, 0.9, 1.2, 1.5)]
    lam, se, n = vent_now(rows, 0.014, 5, 0.5)
    assert abs(lam - 0.12) < 1e-9 and se < 1e-9 and n == 8
    assert vent_now(rows[:3], 0.014, 5, 0.5) is None  # for få målinger
    # døren blev åbnet for to timer siden efter en nat med lukket dør: det korteste vindue med målinger nok afgør det –
    # seks timer under ét ville blande de lukkede timer ind
    from custom_components.varmemodel.air_control import vent_now_recent
    shut = [(1, 1.0, (0.02 - 0.08 + 0.014) * 1.0, 3600.0 * h) for h in (0.5, 1, 1.5, 2, 2.5, 3, 3.5)]
    opened = [(7, 0.8, (0.20 - 0.08 + 0.014 * 7) * 0.8, 3600.0 * h) for h in (4.2, 4.5, 4.8, 5.1, 5.4, 5.7)]
    wins = (2 * 3600, 3 * 3600, 4 * 3600, 6 * 3600)
    lam2, _se2, n2 = vent_now_recent(shut + opened, 6 * 3600.0, wins, 0.014, 5, 0.5)
    assert abs(lam2 - 0.12) < 1e-9 and n2 == 6
    lam6, _se6, n6 = vent_now(([(v, d, y) for v, d, y, _t in shut + opened]), 0.014, 5, 0.5)
    assert n6 == 13 and lam6 < 0.06
    assert vent_now_recent(shut[:3], 6 * 3600.0, wins, 0.014, 5, 0.5) is None
    assert vent_now([(0, 0.05, 0.01)] * 8, 0.014, 5, 0.5) is None  # ingen forskel til luften ved enheden: koblingen kan ikke ses

    # springet: føleren falder ca. 1 °C ved hvert start (og kommer tilbage ved hvert stop – regnet med modsat fortegn)
    sp = vent_spring([-1.0, -0.9, -1.1, -1.2], 3)
    assert sp == {"spring": -1.05, "spring_n": 4, "spring_sikker": True}
    assert vent_spring([-1.0, -0.9], 3)["spring_sikker"] is False  # målt for få gange
    assert vent_spring([0.1, -0.1, 0.0, 0.05], 3)["spring_sikker"] is False  # intet spring
    assert vent_spring([], 3) is None
    # gavner den? 0,014 pr. trin × hastighed 7 × 3 °C varmere luft = 0,29 °C på en time: mere end et spring på 0,2, mindre end et på 1,0
    assert vent_helps(0.014, 7, 3.0, -0.2, 1.0) and not vent_helps(0.014, 7, 3.0, -1.0, 1.0)
    assert not vent_helps(0.0, 7, 3.0, -0.2, 1.0) and not vent_helps(0.014, 7, -1.0, -0.2, 1.0)


def test_fact_weights_uses_rooms_where_the_fans_differ():
    from custom_components.varmemodel.air_control import fact_weights, stat_update
    def st(vals):
        d = {}
        for day in range(4):
            for _ in range(4):
                for room, g in vals.items():
                    d = stat_update(d, room, g * 0.1, 0.1, day)
        return d
    # Reposen (ved enheden): kun målt ét døgn på hver blæser → ingen fakta. Kvisten: powerful giver klart mest
    stats = {"High": st({"Kvist": 0.5}), "powerful": st({"Kvist": 0.9})}
    for f in stats:
        stats[f] = stat_update(stats[f], "Reposen", 0.06, 0.1, 0)
    w, facts = fact_weights({"Reposen": 0.6, "Kvist": 1.4}, stats, ["High", "powerful"])
    assert w == {"Kvist": 1.0} and facts["Kvist"]["powerful"] > facts["Kvist"]["High"]
    # mangler Kvisten selv varme, er det som før
    w, _ = fact_weights({"Reposen": 0.6, "Kvist": -0.2}, stats, ["High", "powerful"])
    assert w == {"Kvist": 1.0}
    # ingen forskel målt nogen steder: rummet tættest på målet, uden fakta (den faste stige)
    w, facts = fact_weights({"Reposen": 0.6, "Kvist": 1.4}, {"High": st({"Kvist": 0.5})}, ["High", "powerful"])
    assert w == {"Reposen": 1.0} and not facts["Reposen"]


def test_fans_are_compared_per_running_hour_not_per_kwh() -> None:
    """0.100.5: et fjernt rum fik 0,30 °C i timen på powerful og 0,21 på High (målt i et hus over tre uger), men pr. kWh el
    druknede forskellen i, at forbruget svinger fra kvarter til kvarter – så stod der »ingen forskel«. Det, der når rummet i
    timen, er luftstrømmen, og den måles pr. driftstime."""
    from custom_components.varmemodel.air_control import fan_facts, stat_mean_se, stat_per_hour, stat_update

    st: dict = {}
    for fan, gain, kwh in (("High", 0.0525, 0.085), ("powerful", 0.075, 0.095)):
        for k in range(80):
            wig = (1, -1, -1, 1)[k % 4]
            st[fan] = stat_update(st.get(fan, {}), "Fjern", gain + 0.012 * (1, -1)[k % 2], kwh + 0.055 * wig, 1000 + k // 16)
    (mh, sh, kh), (mp, sp, kp) = (stat_per_hour(st[f]["Fjern"]) for f in ("High", "powerful"))
    assert abs(mh - 0.21) < 0.01 and abs(mp - 0.30) < 0.01 and abs(kh - 0.34) < 0.02 and abs(kp - 0.38) < 0.02
    assert mp - mh > 4 * (sh + sp)  # pr. time er forskellen sikker …
    (a, sa, *_), (b, sb, *_) = (stat_mean_se(st[f]["Fjern"]) for f in ("High", "powerful"))
    assert b - a < 2 * (sa + sb)  # … pr. kWh el er den ikke
    f = fan_facts(st, ["High", "powerful"], "Fjern")
    assert abs(f["powerful"] - mp) < 1e-9 and abs(f["High"] - mh) < 1e-9  # en sikker forskel tæller helt
    # tal lært før 0.100.5 (seks felter): kvartererne tælles som de er
    old = {fan: {"Fjern": v["Fjern"][:6]} for fan, v in st.items()}
    assert all(abs(stat_per_hour(old[f]["Fjern"])[0] - stat_per_hour(st[f]["Fjern"])[0]) < 1e-6 for f in st)
    g = fan_facts(old, ["High", "powerful"], "Fjern")
    assert g["powerful"] > g["High"] + 0.02  # (usikkerheden er et skøn for de gamle tal – og lidt for stor)
    assert len(stat_update(old["High"], "Fjern", 0.05, 0.08, 1006)["Fjern"]) == 8


def test_the_room_at_the_unit_does_not_choose_the_fan_for_the_far_room() -> None:
    """0.100.5 (brugeren 29/12-2026: »det er et spørgsmål om airflow«): på lav blæser bliver varmen ved enheden, så rummet dér
    får mest på High og det fjerne mest på powerful. Målingen dér var den eneste sikre, og så blev powerful valgt fra, mens det
    fjerne rum manglede varme. Nu tæller rummet ved enheden kun, når det er det eneste, der mangler."""
    from custom_components.varmemodel.air_control import fact_weights

    stats = _stats({"High": [1.3, 1.4] * 8, "powerful": [0.5, 0.45] * 8}, "Reposen")
    for fan, row in _stats({"High": [0.1, 1.3, 0.2, 1.2] * 4, "powerful": [0.3, 1.1, 0.0, 1.4] * 4}, "Kvist").items():
        stats[fan].update(row)
    fans = ["High", "powerful"]
    w, _ = fact_weights({"Reposen": -0.4, "Kvist": -1.0}, stats, fans)
    assert w == {"Reposen": 0.4 / 1.4, "Kvist": 1.0 / 1.4}  # før: begge
    for m in ({"Reposen": -0.4, "Kvist": -1.0}, {"Reposen": 0.3, "Kvist": -1.0}, {"Reposen": 0.1, "Kvist": 0.8}):
        w, facts = fact_weights(m, stats, fans, {"Reposen"})
        assert w == {"Kvist": 1.0} and facts["Kvist"]["High"] == facts["Kvist"]["powerful"]  # intet sikkert: den faste stige
    w, facts = fact_weights({"Reposen": -0.4, "Kvist": 0.2}, stats, fans, {"Reposen"})
    assert w == {"Reposen": 1.0} and facts["Reposen"]["High"] > facts["Reposen"]["powerful"]
    assert fact_weights({"Reposen": 0.5}, stats, fans, {"Reposen"})[0] == {"Reposen": 1.0}  # det eneste rum


def test_ten_watts_do_not_decide_which_fan_reaches_the_far_room() -> None:
    """0.100.6: et hus kørte tre en halv time på HighMid med et koldt rum, for på det ene trin, der var tilbage på stigen, var
    HighMid målt til 346 W og powerful til 356. Varmen blev regnet af trinnets el, så powerful »gav mindre for mere« og
    udgik. Blæserne holdes op mod hinanden på det, der når rummet i timen; el afgør kun mellem trin på samme blæser."""
    from custom_components.varmemodel.air_control import fan_facts, stat_update, useful_heat, useful_ladder

    st: dict = {}
    for fan, gain, kwh in (("HighMid", 0.0622, 0.075), ("High", 0.052, 0.085), ("powerful", 0.0755, 0.095)):
        for k in range(100):
            st[fan] = stat_update(st.get(fan, {}), "Fjern", gain + 0.02 * (1, -1)[k % 2], kwh, 1000 + k // 20)
    facts, w = {"Fjern": fan_facts(st, ["HighMid", "High", "powerful"], "Fjern")}, {"Fjern": 1.0}
    for steps in ([("HighMid", 346), ("High", 360), ("powerful", 356)],
                  [("HighMid", 294), ("HighMid", 346), ("High", 364), ("High", 380), ("powerful", 356), ("powerful", 390)]):
        mean = {f: sum(x for g, x in steps if g == f) / sum(1 for g, _ in steps if g == f) for f, _ in steps}
        ws = [float(x) for _, x in steps]
        heat = [useful_heat(x, 0.8, f, facts, w, mean[f]) or 0.0 for f, x in steps]
        lad = [steps[k] for k in useful_ladder(ws, heat)]
        assert lad[-1] == max((x for x in steps if x[0] == "powerful"), key=lambda x: x[1])
        assert not any(f == "High" for f, _ in lad)
    # et rum uden fakta: trinnets virkning × dets el, som før
    assert useful_heat(500, 0.4, "Mid", {}, w, 400.0) == 0.2


def test_air_reach_names_the_fan_that_reaches_a_room() -> None:
    from custom_components.varmemodel.air_control import air_reach

    st = _stats({"High": [0.60, 0.64] * 12, "powerful": [0.78, 0.82] * 12, "Mid": [0.9] * 3}, "Fjern")
    r = air_reach(st, "Fjern")
    assert (r["bedst"], r["mindst"], r["sikker"]) == ("powerful", "High", True)  # Mid er målt i for få kvarterer
    assert abs(r["bedst_c_t"] - 0.48) < 0.01 and abs(r["mindst_c_t"] - 0.372) < 0.01
    assert not air_reach(_stats({"High": [0.1, 1.3] * 6, "powerful": [0.3, 1.2] * 6}, "Fjern"), "Fjern")["sikker"]
    assert air_reach(_stats({"High": [0.6] * 12}, "Fjern"), "Fjern") is None and air_reach({}, "Fjern") is None

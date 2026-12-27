"""Huset omkring varmekilderne (0.47.0): fyringssæson, cirkulation efter stop og termostaternes mål."""

from __future__ import annotations

from custom_components.varmemodel.house_control import circulation_step, season_step, thermostat_target

H = 3600


def test_season_hysteresis_and_a_day_to_switch() -> None:
    st = season_step({}, 10.0, 16.0, 18.0, 0)
    assert st["state"] == "heating" and st["raw"] == "heating"
    st = season_step(st, 17.0, 16.0, 18.0, H)  # imellem: uændret
    assert st["raw"] == "heating"
    st = season_step(st, 18.5, 16.0, 18.0, 2 * H)  # over: rå skifter, tilstanden venter et døgn
    assert st["raw"] == "neutral" and st["state"] == "heating"
    st = season_step(st, 19.0, 16.0, 18.0, 2 * H + 23 * H)
    assert st["state"] == "heating"
    st = season_step(st, 19.0, 16.0, 18.0, 2 * H + 24 * H)
    assert st["state"] == "neutral" and st["since"] == 26 * H
    # et kort vip tilbage nulstiller ventetiden
    st = season_step(st, 15.0, 16.0, 18.0, 30 * H)
    st = season_step(st, 19.0, 16.0, 18.0, 31 * H)
    assert st["state"] == "neutral" and st["raw"] == "neutral"
    # uden vejrudsigt: uændret
    assert season_step(st, None, 16.0, 18.0, 40 * H)["state"] == "neutral"


def test_circulation_ends_when_the_floor_gives_no_more() -> None:
    st = circulation_step({}, True, 2.0, 0.3, 1200, 4 * H, 0)
    assert st == {}
    st = circulation_step(st, False, 1.0, 0.3, 1200, 4 * H, 0)  # slukket: cirkulerer
    assert st["off_since"] == 0 and not st.get("stopped")
    st = circulation_step(st, False, 0.2, 0.3, 1200, 4 * H, 600)  # lav ΔT fra 10 min.
    st = circulation_step(st, False, None, 0.3, 1200, 4 * H, 1500)  # føleren væk: sidst kendte ΔT gælder
    assert st["low_since"] == 600 and not st.get("stopped")  # 15 min. lav, men kun 25 min. slukket
    st = circulation_step(st, False, 0.2, 0.3, 1200, 4 * H, 1800)
    assert st["stopped"] and st["why"] == "dt"
    assert circulation_step(st, None, 0.2, 0.3, 1200, 4 * H, 1900)["stopped"]  # ukendt tænd/sluk: uændret
    assert circulation_step(st, True, 0.2, 0.3, 1200, 4 * H, 2000) == {}  # tændt igen: forfra
    # længste tid
    st = circulation_step({}, False, 1.5, 0.3, 1200, 4 * H, 0)
    st = circulation_step(st, False, 1.5, 0.3, 1200, 4 * H, 4 * H)
    assert st["stopped"] and st["why"] == "max"
    st = circulation_step({}, False, 1.5, 0.3, 1200, 0, 0)
    assert not circulation_step(st, False, 1.5, 0.3, 1200, 0, 10 * H).get("stopped")  # 0 = ingen grænse


def test_thermostat_targets() -> None:
    """0.61.0: mens varmepumpen varmer, står termostaten 0,5 °C over gulv + bånd (planens loft), så kredsene er åbne; slukket
    åbnes den; den står aldrig under gulvet – heller ikke, når cirkulationen er slut (før: termostatens laveste)."""
    args = dict(band=1.0, boost=0.0, open_k=5.0, t_min=15.0, t_max=30.0, step=0.5)
    assert thermostat_target(20.0, True, True, **args) == 21.5
    assert thermostat_target(20.0, True, True, **{**args, "boost": 1.0}) == 22.5
    assert thermostat_target(20.0, False, True, **args) == 25.0
    assert thermostat_target(20.0, True, False, **args) == 20.0  # uden for fyringssæsonen: gulvet
    assert thermostat_target(27.0, False, True, **args) == 30.0
    assert thermostat_target(19.3, True, True, **args) == 21.0  # 20,8 rundes op til termostatens trin – aldrig ned
    assert thermostat_target(19.3, False, True, **{**args, "open_k": 0.0}) == 19.5  # aldrig under gulvet
    assert thermostat_target(20.0, True, True, **{**args, "margin": 0.0}) == 21.0
    # 0.71.2 – kredsen står altid åben (ingen telestat): termostaten viser kun behovet og står på gulvet, uanset om
    # varmepumpen varmer eller er slukket; »jeg fryser« hæver målet som for de andre rum
    assert thermostat_target(20.0, True, True, **args, shuts=False) == 20.0
    assert thermostat_target(20.0, False, True, **args, shuts=False) == 20.0
    assert thermostat_target(20.0, True, True, **{**args, "boost": 1.0}, shuts=False) == 21.0
    assert thermostat_target(20.0, True, False, **{**args, "boost": 1.0}, shuts=False) == 20.0  # uden for fyringssæsonen
    assert thermostat_target(19.3, True, True, **args, shuts=False) == 19.5  # rundet op – aldrig under gulvet


def test_pump_wanted_follows_compressor_runon_and_circulation():
    from custom_components.varmemodel.house_control import pump_wanted

    now = 100_000.0
    assert pump_wanted("on", now - 5, True, {}, True, now) == (True, "kompressoren kører")
    assert pump_wanted("off", now - 300, True, {}, True, now)[0] is True  # efterløb
    assert pump_wanted("off", now - 900, True, {}, True, now) == (False, "ingen varme at fordele")
    # varmepumpen slukket af planen: cirkulation efter stop, til den er slut
    assert pump_wanted("off", now - 900, False, {"off_since": now - 900}, True, now) == (True, "cirkulation efter stop")
    assert pump_wanted("off", now - 900, False, {"stopped": True}, True, now)[0] is False
    assert pump_wanted("off", now - 900, False, {}, False, now)[0] is False  # cirkulation slået fra
    # ukendt kompressor: den sikre side
    assert pump_wanted("unavailable", None, None, None, True, now) == (True, "kompressor ukendt")
    assert pump_wanted(None, None, None, None, True, now)[0] is True
    # 0.59.3: bypassen åben – gulvkredsens pumpe trækker selv 6,5 L/min gennem varmepumpen; det holder den ikke tændt
    assert pump_wanted("off", now - 900, True, {}, True, now, hp_pump="off", hp_flow=6.6, loop_on=True)[0] is False
    assert pump_wanted("off", now - 900, True, {}, True, now, hp_pump="off", hp_flow=6.6, loop_on=False) == (True, "flow i varmepumpen")


def test_pump_wanted_runs_with_heat_pump_circulation_pump():
    from custom_components.varmemodel.house_control import pump_wanted

    now = 100_000.0
    # kompressoren står længe, men varmepumpens egen pumpe kører: gulvkredsens pumpe skal også køre (pumper i serie)
    assert pump_wanted("off", now - 3600, True, {}, True, now, hp_pump="on") == (True, "varmepumpens pumpe kører")
    assert pump_wanted("off", now - 3600, True, {}, True, now, hp_pump="off")[0] is False


def test_pump_wanted_runs_while_heat_pump_has_flow():
    from custom_components.varmemodel.house_control import pump_wanted

    now = 100_000.0
    # status siger slukket, men flowet viser, at varmepumpens pumpe kører videre (LG melder 5,0 uden flow)
    assert pump_wanted("off", now - 3600, True, {}, True, now, hp_pump="off", hp_flow=15.4) == (True, "flow i varmepumpen")
    assert pump_wanted("off", now - 3600, True, {}, True, now, hp_pump="off", hp_flow=5.0)[0] is False


def test_own_flow_is_the_water_the_loop_pump_left_running():
    from custom_components.varmemodel.house_control import own_flow

    off = 100_000.0
    assert own_flow(off, off + 3, off + 3)  # målt 3 s efter stoppet: vandet, pumpen selv satte i gang
    assert own_flow(off, off - 8, off + 2)  # målt, før den stoppede
    assert not own_flow(off, off + 12, off + 12)  # målt bagefter: det er varmepumpens egen pumpe
    assert not own_flow(off, off + 3, off + 90)  # en måler, der kun melder ændringer: det, der står efter et minut, gælder
    assert not own_flow(None, off, off) and not own_flow(off, None, off)

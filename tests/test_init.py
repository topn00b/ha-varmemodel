"""Opsætning, flytning fra version 1, entiteter og opsamling."""

from __future__ import annotations

from datetime import timedelta
import math
import time

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.varmemodel.calibration import Fit, Hour
from custom_components.varmemodel.const import DOMAIN

HOUSE = {"name": "Hus", "outdoor_temp": "sensor.ude", "indoor_temps": ["sensor.rum_1", "sensor.rum_2"]}
HYD = {"name": "Luft-vand", "source_type": "hydronic", "electricity_energy": "sensor.vp_el", "heat_energy": "sensor.vp_varme",
       "compressor": "binary_sensor.kompressor"}
AIR = {"name": "Luft-luft", "source_type": "air_air", "electricity_energy": "sensor.ll_el"}


def _sub(data: dict, kind: str) -> ConfigSubentryData:
    return ConfigSubentryData(data=data, subentry_type=kind, title=data["name"], unique_id=None)


@pytest.fixture
async def entry(ha: HomeAssistant) -> MockConfigEntry:
    e = MockConfigEntry(domain=DOMAIN, data=HOUSE, title="Hus", version=2, subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    return e


async def test_setup_creates_entities(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    assert entry.state is ConfigEntryState.LOADED
    ents = er.async_entries_for_config_entry(er.async_get(ha), entry.entry_id)
    uids = {e.unique_id.removeprefix(entry.entry_id + "_") for e in ents}
    hyd = next(s for s, x in entry.subentries.items() if x.data["source_type"] == "hydronic")
    air = next(s for s, x in entry.subentries.items() if x.data["source_type"] == "air_air")
    assert {"status", "recalibrate", "mode"} <= uids
    assert {f"{hyd}_heat_loss", f"{hyd}_cop_steady", f"{hyd}_cop_yesterday", f"{air}_el_yesterday"} <= uids
    assert {"room_sensor.rum_1", "room_sensor.rum_2"} <= uids
    # varmekildens sensorer hører til dens underpunkt
    assert all(e.config_subentry_id == hyd for e in ents if e.unique_id.startswith(f"{entry.entry_id}_{hyd}_"))


async def test_calibrate_without_data(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    c = entry.runtime_data
    await c.async_calibrate()
    await ha.async_block_till_done()
    assert c.status in ("insufficient", "partial")


async def test_frozen_mode_keeps_values(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    c = entry.runtime_data
    s = c.hydronic
    c._accept(s, "cop", Fit(3.0, 50, 0.5, 0.1, 0.0, 5.0, "fit"), 1.0)
    await c.async_set_mode("frozen")
    c._accept(s, "cop", Fit(2.0, 50, 0.5, 0.1, 0.0, 5.0, "fit"), 2.0)
    assert s.accepted["cop"]["value"] == 3.0


async def test_unload(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await ha.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_migrate_from_version_1(ha: HomeAssistant) -> None:
    """Version 1 (én varmepumpe) flyttes til huset med varmepumpen som varmekilde. Entitets-id'er og data bevares."""
    v1 = {"name": "Luft-vand", "electricity_energy": "sensor.vp_el", "heat_energy": "sensor.vp_varme", "outdoor_temp": "sensor.ude",
          "indoor_temps": ["sensor.rum_1"], "compressor": "binary_sensor.kompressor", "defrost": "binary_sensor.afrim"}
    e = MockConfigEntry(domain=DOMAIN, data=v1, title="Luft-vand", version=1,
                        subentries_data=[_sub({"name": "Stue", "temperature": "sensor.rum_1"}, "room")])
    e.add_to_hass(ha)
    reg = er.async_get(ha)
    old = reg.async_get_or_create("sensor", DOMAIN, f"{e.entry_id}_heat_loss", config_entry=e, suggested_object_id="luft_vand_heat_loss")
    h = str(int(time.time()) // 3600 * 3600 - 7200)
    store_v1 = {"collected": {h: {"comp": 60.0, "ws": 3.0, "air": ["sensor.rum_1"]}}, "accepted": {"heat_loss": {"value": 2.5}},
                "fits": {}, "runs": [{"at": time.time()}], "slots": {"1": [0.3, 0.1, 5.0, 33.0, 20.0]}, "daily": {}, "calib_version": 5}
    from homeassistant.helpers.storage import Store

    await Store(ha, 1, f"{DOMAIN}.{e.entry_id}").async_save(store_v1)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert e.version == 2 and e.title == "Hus"
    src = [s for s in e.subentries.values() if s.subentry_type == "source"]
    assert len(src) == 1 and src[0].data["source_type"] == "hydronic" and src[0].data["legacy_ids"] is True
    assert src[0].data["defrost"] == "binary_sensor.afrim" and "electricity_energy" not in e.data
    assert e.data["outdoor_temp"] == "sensor.ude"
    # Samme entitet (samme entitets-id), nu på varmekildens underpunkt
    new = reg.async_get(old.entity_id)
    assert new is not None and new.config_subentry_id == src[0].subentry_id
    c = e.runtime_data
    s = c.sources[src[0].subentry_id]
    assert s.collected[h] == {"comp": 60.0}
    assert c.collected[h] == {"ws": 3.0, "air": ["sensor.rum_1"]}
    assert s.accepted["heat_loss"]["value"] == 2.5 and "1" in s.slots


async def test_collect_with_weather_and_setpoint(ha: HomeAssistant) -> None:
    """Vejr og setpunkt hentes fra historikken i samme opsamling (regression: variabel blev overskrevet)."""
    ha.states.async_set("weather.hjem", "sunny", {"wind_speed": 18.0, "wind_speed_unit": "km/h", "wind_bearing": 270, "cloud_coverage": 20, "uv_index": 1, "humidity": 80})
    ha.states.async_set("climate.vand", "heat", {"temperature": 35})
    ha.states.async_set("climate.vp", "auto", {"temperature": 19})
    await async_wait_recording_done(ha)
    hyd = dict(HYD)
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "weather": "weather.hjem"}, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    h0 = time.time() // 3600 * 3600
    house, per = c._collect_sync(h0 - 3600, h0 + 3 * 3600)  # timen efter "nu" er helt dækket
    nxt = int(h0 + 3600)
    assert house[nxt]["ws"] == 5.0
    sid = next(iter(per))
    assert "sp" not in per[sid].get(nxt, {}) and "off" not in per[sid].get(nxt, {})
    await c.async_calibrate()
    assert c.status != "error", c.status_note


async def test_collect_valve_minutes_from_history(ha: HomeAssistant) -> None:
    """Telestaternes minutter hentes fra historikken (regression: LazyState har ingen .domain)."""
    ha.states.async_set("binary_sensor.kompressor", "on")
    ha.states.async_set("binary_sensor.stue_ventil", "on")
    ha.states.async_set("climate.kontor", "heat", {"hvac_action": "heating"})
    await async_wait_recording_done(ha)
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[
        _sub(HYD, "source"),
        _sub({"name": "Stue", "temperature": "sensor.rum_1", "valve": "binary_sensor.stue_ventil"}, "room"),
        _sub({"name": "Kontor", "temperature": "sensor.rum_2", "valve": "climate.kontor"}, "room"),
    ])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    h0 = time.time() // 3600 * 3600
    house, _ = c._collect_sync(h0 - 3600, h0 + 3 * 3600)
    nxt = house[int(h0 + 3600)]
    assert nxt["vchk"] == 1 and nxt["v"]["sensor.rum_1"] == 60.0 and nxt["v"]["sensor.rum_2"] == 60.0


async def test_room_heat_split(ha: HomeAssistant) -> None:
    """Varmen fordeles efter telestat og altid åben kreds; rummene har egne enheder."""
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[
        _sub(HYD, "source"),
        _sub({"name": "Stue", "temperature": "sensor.rum_1", "valve": "binary_sensor.stue_ventil", "loop_weight": 1.0}, "room"),
        _sub({"name": "Bad", "temperature": "sensor.rum_2", "always_open": True, "loop_weight": 1.0}, "room"),
    ])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    c = e.runtime_data
    ents = er.async_entries_for_config_entry(er.async_get(ha), e.entry_id)
    assert any(x.unique_id.endswith("room_heat_sensor.rum_1") and x.config_subentry_id for x in ents)
    y = dt_util.start_of_local_day() - timedelta(hours=12)
    ts = int(y.timestamp()) // 3600 * 3600
    c.collected[str(ts)] = {"vchk": 1, "v": {"sensor.rum_1": 30.0}}
    c.hydronic.collected[str(ts)] = {"comp": 60.0}
    res = c._room_heat({c.hydronic.sid: [Hour(ts=ts, q=3.0, dhw=0)]})
    assert res["sensor.rum_1"]["yesterday_kwh"] == 1.0
    assert res["sensor.rum_2"]["yesterday_kwh"] == 2.0


async def test_room_source_selection(ha: HomeAssistant) -> None:
    """Rummets varmekilde kan vælges; varmen fordeles kun på rum, der hører til den vandbårne kilde."""
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    air_id = next(s for s, x in e.subentries.items() if x.data["source_type"] == "air_air")
    hyd_id = next(s for s, x in e.subentries.items() if x.data["source_type"] == "hydronic")
    # vælg varmekilde i formularen
    r = await ha.config_entries.subentries.async_init((e.entry_id, "room"), context={"source": "user"})
    r = await ha.config_entries.subentries.async_configure(r["flow_id"], {"name": "Gang 1", "temperature": "sensor.rum_1", "heat_source": air_id})
    assert r["type"].value == "create_entry"
    r = await ha.config_entries.subentries.async_init((e.entry_id, "room"), context={"source": "user"})
    r = await ha.config_entries.subentries.async_configure(r["flow_id"], {"name": "Stue", "temperature": "sensor.rum_2", "valve": "binary_sensor.v", "heat_source": hyd_id})
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    c = e.runtime_data
    rooms = {r["name"]: r for r in c.rooms_cfg}
    assert c.room_source(rooms["Gang 1"]).kind == "air_air"
    assert c.room_source(rooms["Stue"]).kind == "hydronic"
    ents = er.async_entries_for_config_entry(er.async_get(ha), e.entry_id)
    assert any(x.unique_id.endswith("room_heat_sensor.rum_2") for x in ents)
    assert not any(x.unique_id.endswith("room_heat_sensor.rum_1") for x in ents)


async def test_room_new_shape_skips_guard(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    """Når et rums model får en ny varmekilde, tages den nye model i brug uden ±10 %-grænsen."""
    c = entry.runtime_data
    old = Fit(0.10, 50, 0.5, 0.2, 0.0, 5.0, "fit", {"sources": {"A": {"total": 0.05}}})
    c.rooms["sensor.rum_1"] = {"value": 0.10, "extra": old.extra, "t_out_min": 0.0, "t_out_max": 5.0}
    new = Fit(0.30, 50, 0.7, 0.2, 0.0, 5.0, "fit", {"sources": {"A": {"total": 0.05}, "B": {"total": 0.4}}})
    # samme logik som i kalibreringen
    from custom_components.varmemodel import coordinator as co

    async def fake_hours():
        return {}
    room_fits = {"sensor.rum_1": new}
    prev = c.rooms["sensor.rum_1"]
    pe = prev["extra"]
    assert set(pe["sources"]) != set(new.extra["sources"])
    # kør acceptlogikken via en kalibrering med de falske tal
    orig = c._rooms_fit
    c._rooms_fit = lambda _h, _k=None, _g=None, _s=None: room_fits
    try:
        await c.async_calibrate()
    finally:
        c._rooms_fit = orig
    assert c.rooms["sensor.rum_1"]["value"] == 0.30
    assert "ny model" in c.rooms["sensor.rum_1"]["guard"]
    assert set(c.rooms["sensor.rum_1"]["extra"]["sources"]) == {"A", "B"}
    del co


async def test_the_room_guard_judges_the_forecast_not_one_number(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    """0.97.0: rummet bruger nattens model, også når afkølingen har flyttet sig meget – kun en model, der forudsiger de seneste
    14 døgn sikkert dårligere end den forrige, holdes tilbage. Før holdt ±10 % på afkølingen fem rum fast i uger, og på døgn, ingen
    af modellerne havde set (3.–25/12-2026, 4.216 forudsigelser), ramte nattens model bedre i alle rum."""
    from custom_components.varmemodel.calibration import RoomHour
    from custom_components.varmemodel.const import CALIB_VERSION

    c = entry.runtime_data
    # Rummet: 0,03 °C pr. kWh, afkøling 0,10, 2 °C ude – og målestøj som i et rigtigt rum
    t, rh = 20.0, []
    for i in range(24 * 30):
        q = 3.0 if i % 12 < 6 else 0.0
        t = t + 0.03 * q + 0.10 / 20 * (2.0 - t)
        rh.append(RoomHour(ts=1_700_000_000 + i * 3600, t_room=round(t + 0.2 * math.sin(i * 1.3), 4), t_out=2.0, inputs={"A": q}))
    model = lambda now, free=0.0: {"sources": {"A": {"now": now, "delayed": 0.0}}, "free_heat_k_per_day": free}  # noqa: E731

    async def run(prev: tuple, new: tuple) -> dict:
        c.rooms["sensor.rum_1"] = {"v": CALIB_VERSION, "value": prev[0], "extra": {**model(*prev[1:]), "validated_6h_k": 9.9},
                                   "t_out_min": 0.0, "t_out_max": 5.0, "fitted_at": 1_699_000_000}
        fit = Fit(new[0], 50, 0.7, 0.2, 0.0, 5.0, "fit", {**model(*new[1:]), "validated_6h_k": 0.1})

        def fake(_h, keep=None, _gains=None, _since=None):
            if keep is not None:
                keep["sensor.rum_1"] = rh
            return {"sensor.rum_1": fit}

        orig = c._rooms_fit  # noqa: SLF001
        c._rooms_fit = fake  # noqa: SLF001
        try:
            await c.async_calibrate()
        finally:
            c._rooms_fit = orig  # noqa: SLF001
        return c.rooms["sensor.rum_1"]

    # Afkølingen er tre gange så stor, og resten af modellen passer til: den nye gælder fra i nat
    mid = sum(h.t_room for h in rh[-336:]) / 336 - 2.0
    r = await run((0.10, 0.03), (0.30, 0.03, round(0.20 / 20 * mid * 24, 2)))
    assert r["value"] == 0.30 and r["guard"] == "ok" and r["fitted_at"] > 1_699_000_000 and "afvist" not in r["extra"]
    # Den nye rammer ved siden af (halv varme pr. kWh): den forrige bliver, og det kan ses – med dato og nattens tal
    r = await run((0.10, 0.03), (0.30, 0.015))
    assert r["value"] == 0.10 and r["guard"].startswith("holdt: nattens model forudsiger de seneste 14 døgn dårligere")
    ex = r["extra"]
    assert ex["sources"]["A"]["now"] == 0.03 and r["fitted_at"] == 1_699_000_000  # modellen er stadig fra dengang
    assert ex["afvist"]["value"] == 0.30 and ex["afvist"]["rmse"] > ex["afvist"]["holdt_rmse"] and ex["afvist"]["holdt_rmse"] < 0.35
    assert ex["validated_windows"] >= 20 and 0.05 < ex["validated_6h_k"] < 0.35  # afprøvet på den model, der bruges
    assert any(x.startswith("rum") or "holdt" in x for x in c.runs[-1]["limited"]) and "holdt" in c.status_note
    # En nat uden ny model: den forrige bliver, men uden mærket fra en tidligere nat
    c.rooms["sensor.rum_1"]["extra"]["afvist"] = {"value": 0.3}
    keep, orig = c.rooms["sensor.rum_1"], c._rooms_fit  # noqa: SLF001
    c._rooms_fit = lambda _h, k=None, _g=None, _s=None: {"sensor.rum_1": Fit(None, 0, extra={}, note="for få timer")}  # noqa: SLF001
    await c.async_calibrate()
    c._rooms_fit = orig  # noqa: SLF001
    r = c.rooms["sensor.rum_1"]
    assert r["value"] == keep["value"] and r["guard"].startswith("beholdt") and "afvist" not in r["extra"] and "holdt" not in c.status_note
    # Næste nat rammer den nye igen: den gælder, og mærket er væk
    r = await run((0.10, 0.03), (0.11, 0.03))
    assert r["value"] == 0.11 and "afvist" not in r["extra"] and "holdt" not in c.status_note


async def test_device_tree(ha: HomeAssistant) -> None:
    """Rummets enhed er forbundet via sin varmekildes enhed, som er forbundet via huset."""
    from homeassistant.helpers import device_registry as dr

    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    hyd_id = next(iter(e.subentries))
    ha.config_entries.async_add_subentry(e, __import__("homeassistant.config_entries", fromlist=["ConfigSubentry"]).ConfigSubentry(
        data={"name": "Stue", "temperature": "sensor.rum_1", "heat_source": hyd_id}, subentry_type="room", title="Stue", unique_id=None))
    from unittest.mock import patch

    with patch("homeassistant.helpers.device_registry.report_usage") as ru:
        assert await ha.config_entries.async_setup(e.entry_id)
        await ha.async_block_till_done(wait_background_tasks=True)
    # Træet bygges med enheds-id'er: ingen advarsel om det udfasede via_device
    assert not [c for c in ru.call_args_list if "via_device" in str(c)]
    reg = dr.async_get(ha)
    devs = {next(iter(d.identifiers))[1]: d for d in dr.async_entries_for_config_entry(reg, e.entry_id)}
    room_sid = next(s for s, x in e.subentries.items() if x.subentry_type == "room")
    house, src, room = devs[e.entry_id], devs[f"{e.entry_id}_{hyd_id}"], devs[f"{e.entry_id}_{room_sid}"]
    assert house.name == "Hus" and src.via_device_id == house.id and room.via_device_id == src.id


async def test_replan_with_prices_blocks_and_rooms(ha: HomeAssistant) -> None:
    """Planen bygges af prisliste, rød-tidsplan og rummene; blokerede timer varmes aldrig."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + (k % 6) * 0.3} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.5", {"timer": items})
    ha.states.async_set("sensor.zoner", f"{h0 // 3600}|" + "gggg" + "rrrrrr" + "g" * 20)
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_1", "20.5", {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "20")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2,
                        data={**HOUSE, "price_entity": "sensor.pris", "block_entity": "sensor.zoner", "block_codes": "r"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    hyd = next(iter(e.subentries))
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1", "minimum_entity": "input_number.min_1",
                                                                 "heat_source": hyd}, subentry_type="room", title="Stue", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.02}}, "accuracy_6h_k": 0.2}}
    await c.async_replan()
    p = c.plans[hyd]
    assert c.plan_meta["inputs_ok"] is True or c.plan_meta["missing"] == ["vejrudsigt"]
    assert len(p["hours"]) == 24
    assert all(h["heat_kw"] == 0 for h in p["hours"][4:10])
    assert p["heat_kwh"] > 0 and "Stue" in p["rooms"]
    await ha.async_block_till_done()
    st = next(s for s in ha.states.async_all("sensor") if s.entity_id.endswith("plan_now"))
    assert st.state in ("heat", "off")
    assert str(int(time.time() // 3600 * 3600)) in c.plan_log[hyd]
    num = next(s for s in ha.states.async_all("number") if "longest_without_heating" in s.entity_id)
    await ha.services.async_call("number", "set_value", {"entity_id": num.entity_id, "value": 4}, blocking=True)
    assert c.setting("max_pause") == 4
    assert c.commands[hyd]["day"] and c.plan_meta["fresh_pct_today"] > 0
    cmd = next(s for s in ha.states.async_all("sensor") if "recommended_control" in s.entity_id)
    assert cmd.state in ("heat", "off") and cmd.attributes["within_limits"] is True


async def test_plan_now_says_why_the_heat_is_off(ha: HomeAssistant) -> None:
    """0.100.3: off i en time, der ikke er rød. Grunden og rummenes gulv står på »Plan nu«, så kortet kan sige det – og den
    følger timen, planen er i, og det gulv, rummet har lige nu."""
    from datetime import datetime as _dt

    from homeassistant.config_entries import ConfigSubentry

    h0, loc = int(time.time() // 3600 * 3600), dt_util.get_default_time_zone()
    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 0.3 if 6 <= k < 16 else 2.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "2.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_1", "22.5", {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "20")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    hyd = next(iter(e.subentries))
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1", "minimum_entity": "input_number.min_1",
                                                                 "heat_source": hyd}, subentry_type="room", title="Stue", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.02}}, "accuracy_6h_k": 0.2}}
    await c.async_replan()
    await ha.async_block_till_done()
    now_ = lambda: next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))  # noqa: E731
    assert now_().state == "off" and now_().attributes["next_on"]
    assert now_().attributes["pause"] == {"pris": 0.3, "holder": True}
    # brugeren hæver gulvet over det, rummet holder: så siges det, hvilket rum der ikke holder
    ha.states.async_set("input_number.min_1", "23")
    c._notify()  # noqa: SLF001
    await ha.async_block_till_done()
    p = now_().attributes["pause"]
    assert p["holder"] is False and p["rum"] == "Stue" and p["temp"] < 23
    # varmer planen, er der ikke noget at forklare
    next(h for h in c.plans[hyd]["hours"] if h["ts"] == h0)["heat_kw"] = 2.0
    c._notify()  # noqa: SLF001
    await ha.async_block_till_done()
    assert now_().state == "heat" and now_().attributes["pause"] is None


async def test_replan_holds_last_known_room_temperature(ha: HomeAssistant) -> None:
    """Falder en rumføler ud, bruges den sidst kendte værdi i op til 30 min., derefter forudsigelsen – og »Mangler data«
    slår til med en reparation. Imens logges og tjekkes rummet ikke. Måler føleren igen, forsvinder alarmen."""
    from homeassistant.helpers import issue_registry as ir

    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + (k % 6) * 0.3} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.5", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_1", "20.5", {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "20")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    hyd = next(iter(e.subentries))
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1", "minimum_entity": "input_number.min_1",
                                                                 "heat_source": hyd}, subentry_type="room", title="Stue", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.02}}, "accuracy_6h_k": 0.2}}
    await c.async_replan()
    assert c.plans[hyd]["rooms_planned"] == ["Stue"] and not c.plans[hyd]["rooms_held"]
    assert "Stue" in c.fc_log[str(h0)]
    # Føleren falder ud: rummet planlægges stadig med 20,5 °C, men logges ikke som ny forudsigelse
    ha.states.async_set("sensor.rum_1", "unavailable")
    c.fc_log.clear()
    await c.async_replan()
    p = c.plans[hyd]
    assert p["rooms_planned"] == ["Stue"] and p["rooms_held"] == ["Stue"] and not p["rooms_skipped"]
    assert "Stue" not in (c.fc_log.get(str(h0)) or {})
    await ha.async_block_till_done()
    st = next(s for s in ha.states.async_all("sensor") if s.entity_id.endswith("plan_now"))
    assert st.attributes["rooms_held"] == ["Stue"]
    flag = lambda: next(s for s in ha.states.async_all("binary_sensor") if s.entity_id.endswith("missing_data"))  # noqa: E731
    issues = lambda: [i for d, i in ir.async_get(ha).issues if d == DOMAIN]  # noqa: E731
    assert flag().state == "off" and not issues()  # kortvarigt væk: ingen alarm
    # Væk i 45 min.: rummet regnes frem fra sidste måling med den målte varme (6 kWh i timen), og planen kører videre på det
    c._started -= 3600  # ude af de første 10 min. efter start
    c.last_known["sensor.rum_1"][1] -= 45 * 60
    b0 = int(now // 300 * 300)
    q5 = {b0 - k * 300: 0.5 for k in range(0, 100)}
    c._recent5_sync = lambda s, a, b: (q5, {k: 2.0 for k in q5})
    await c.async_replan()
    await ha.async_block_till_done()
    p = c.plans[hyd]
    assert p["rooms_planned"] == ["Stue"] and not p["rooms_skipped"] and not p["rooms_held"]
    est = p["rooms_estimated"]["Stue"]
    # 45 min.: 4,5 kWh × 0,03 + forsinket 4,5 kWh × 0,02 − afkøling 0,005 × 18,5 × 0,75 ≈ +0,16 °C
    assert 20.6 < est["forudsagt"] < 20.75 and est["minutter"] >= 45
    assert "Stue" not in (c.fc_log.get(str(h0)) or {})
    assert c.missing_data["rum"]["Stue"]["bruger"] == "forudsigelsen"
    assert flag().state == "on" and flag().attributes["rum"]["Stue"]["føler"] == "sensor.rum_1"
    assert issues() == [f"missing_{e.entry_id}_sensor.rum_1"]
    assert ir.async_get(ha).async_get_issue(DOMAIN, issues()[0]).translation_key == "missing_room"
    # Føleren måler igen: forudsigelsen og alarmen forsvinder
    ha.states.async_set("sensor.rum_1", "20.7")
    await c.async_replan()
    await ha.async_block_till_done()
    assert not c.plans[hyd]["rooms_estimated"] and flag().state == "off" and not issues()


async def _one_room(ha: HomeAssistant, more: dict | None = None, room: dict | None = None) -> tuple:
    """Et hus med én vandbåren kilde og rummet »Stue« (gulv 20 °C) med en model – klar til en plan."""
    from datetime import datetime as _dt

    from homeassistant.config_entries import ConfigSubentry

    h0 = int(time.time() // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + (k % 6) * 0.3} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.5", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_1", "20.5", {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "20")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris", **(more or {})},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    hyd = next(iter(e.subentries))
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1", "minimum_entity": "input_number.min_1",
                                                                 "heat_source": hyd, **(room or {})}, subentry_type="room", title="Stue", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.02}}, "accuracy_6h_k": 0.2}}
    c._started -= 3600  # noqa: SLF001 – ude af de første minutter efter start
    return c, hyd


async def test_a_silent_sensor_is_missing_even_though_it_shows_a_number(ha: HomeAssistant) -> None:
    """0.97.0: en føler med fladt batteri beholder sit sidste tal i Home Assistant. Når den har tiet længere, end den plejer,
    regnes den som væk: forudsigelsen tager over, »Mangler data« går on, og rummet tælles ikke på måletavlen."""
    c, hyd = await _one_room(ha)
    now = time.time()
    await c.async_replan()
    assert c.plans[hyd]["rooms_planned"] == ["Stue"] and not c.missing_data.get("rum")
    # Føleren plejer at melde mindst hver halve time – og har nu tiet i seks timer på det samme tal
    old = now - 6 * 3600
    c.pulse["sensor.rum_1"] = {"v": 20.5, "r": old, "d": {f"2026-01-{d:02d}": 1800 for d in range(1, 9)}, "s": [], "silent": False}
    ha.states.async_remove("sensor.rum_1")
    ha.states.async_set("sensor.rum_1", "20.5", {"state_class": "measurement"}, timestamp=old)
    c.ledger["h"].clear()
    c._recent5_sync = lambda s, a, b: ({}, {})  # noqa: SLF001
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.pulse["sensor.rum_1"]["silent"] and c._state_num("sensor.rum_1") is None  # noqa: SLF001
    est = c.plans[hyd]["rooms_estimated"]["Stue"]
    assert est["forudsagt"] < 20.0 and 355 <= est["minutter"] <= 365  # seks timer uden varme, regnet fra den sidste rigtige måling
    x = c.missing_data["rum"]["Stue"]
    assert x["bruger"] == "forudsigelsen" and 355 <= x["minutter"] <= 365
    assert next(s for s in ha.states.async_all("binary_sensor") if s.entity_id.endswith("missing_data")).state == "on"
    assert not any("Stue" in h["r"] for h in c.ledger["h"].values())  # intet »under gulvet« af et gammelt tal
    assert c._data()["pulse"]["sensor.rum_1"]["silent"]  # noqa: SLF001 – huskes over en genstart
    # Batteriet er skiftet: den nye værdi gælder med det samme, og tavsheden huskes som en periode til læringen
    ha.states.async_set("sensor.rum_1", "19.2", {"state_class": "measurement"})
    assert c._state_num("sensor.rum_1") == 19.2  # noqa: SLF001
    await c.async_replan()
    await ha.async_block_till_done()
    assert not c.missing_data.get("rum") and not c.plans[hyd]["rooms_estimated"]
    a, b = c.pulse["sensor.rum_1"]["s"][0]
    assert abs(a - old) < 2 and abs(b - time.time()) < 60


async def test_the_pulse_is_seeded_from_history_and_silent_hours_are_not_learned(ha: HomeAssistant) -> None:
    """Første gang regnes pulsen af historikken, så en føler, der allerede er – eller har været – tavs, findes med det samme.
    De tavse timer (og »ignorer« i kalenderen) er ikke målinger: rummene lærer ikke af dem."""
    from unittest.mock import patch

    from homeassistant.components.recorder import get_instance

    c, _hyd = await _one_room(ha)
    now = time.time()
    h0 = int(now // 3600 * 3600)
    rows, t, v = [], now - 13 * 86400, 20.0
    while t < now - 4 * 86400:
        t, v = t + 1800, 20.2 if v == 20.0 else 20.0
        rows.append((t, v))
    back = now - 86400
    dead = rows[-1][0]
    rows += [(back + k * 1800, 19.0 + 0.1 * (k % 2)) for k in range(47)]
    c._pulse_rows_sync = lambda ids: {"sensor.rum_1": rows}  # noqa: SLF001
    c.pulse.clear()
    await c.async_calibrate()  # kalibreringen efter en opdatering venter ikke på den første plan
    assert c.pulse["sensor.rum_1"]["s"] == [[dead, back]]
    c.pulse.clear()
    ha.states.async_set("sensor.rum_1", "19.4", {"state_class": "measurement"})
    await c.async_replan()
    assert c.pulse["sensor.rum_1"]["s"] == [[dead, back]] and not c.pulse["sensor.rum_1"]["silent"]
    await c.async_replan()
    stats = {"sensor.rum_1": [{"start": h0 - k * 3600, "mean": 20.0} for k in range(1, 100)],
             "sensor.ude": [{"start": h0 - k * 3600, "mean": 3.0} for k in range(1, 100)]}
    c._skip_spans = [(h0 - 6 * 3600, h0 - 4 * 3600)]  # noqa: SLF001 – »ignorer« i kalenderen
    with patch("custom_components.varmemodel.learning.statistics_during_period", return_value=stats):
        await get_instance(ha).async_add_executor_job(c._hours_sync)  # noqa: SLF001
    got = {int((h0 - ts) / 3600): x["sensor.rum_1"] for ts, x in c._room_t.items()}  # noqa: SLF001
    assert got[2] == 20.0 and got[10] == 20.0  # efter batteriskiftet
    assert got[5] is None and got[6] is None and got[7] == 20.0 and got[3] == 20.0  # ignoreret
    assert all(got[k] is None for k in range(26, 95))  # tavs


async def test_outdoor_missing_uses_forecast_and_flags(ha: HomeAssistant) -> None:
    """Udeføleren væk i over 30 min.: planen bruger vejrudsigten (her ingen: 5 °C), og »Mangler data« slår til."""
    from homeassistant.helpers import issue_registry as ir

    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "unavailable")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.last_known["sensor.ude"] = [3.0, now - 40 * 60]
    await c.async_replan()
    assert not c.missing_data  # de første 10 min. efter start: ingen alarm
    c._started -= 3600
    await c.async_replan()
    await ha.async_block_till_done()
    out = c.missing_data["udeføler"]
    assert out["føler"] == "sensor.ude" and out["bruger"] == "5 °C (ingen vejrudsigt)" and out["minutter"] >= 40
    iid = f"missing_{e.entry_id}_sensor.ude"
    assert ir.async_get(ha).async_get_issue(DOMAIN, iid).translation_key == "missing_outdoor"
    ha.states.async_set("sensor.ude", "2.5")
    await c.async_replan()
    assert "udeføler" not in c.missing_data and ir.async_get(ha).async_get_issue(DOMAIN, iid) is None


async def test_replan_uses_measured_heat(ha: HomeAssistant) -> None:
    """De seneste 6 timers målte varme går med i forudsigelsen (gulvets forsinkelse), og tjekket regnes med den målte varme."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + (k % 6) * 0.3} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.5", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_1", "20.5", {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "20")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    hyd = next(iter(e.subentries))
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1", "minimum_entity": "input_number.min_1",
                                                                 "heat_source": hyd}, subentry_type="room", title="Stue", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.02}}, "accuracy_6h_k": 0.2}}
    c._recent_sync = lambda s, a, b: ({}, {})
    await c.async_replan()
    without = c.plans[hyd]["rooms"]["Stue"][0]
    q = {h0 - k * 3600: 3.0 for k in range(1, 13)}
    c._recent_sync = lambda s, a, b: (q, {h: 2.0 for h in q})
    c.fc_log.clear()
    await c.async_replan()
    # 3 kWh for 6 timer siden × 0,02 °C/kWh forsinket: rummet ventes varmere (planen kan så give lidt mindre varme nu)
    assert c.plans[hyd]["rooms"]["Stue"][0] > without
    assert c.fc_log[str(h0)]["_t0"] == {"Stue": 20.5}
    # Forudsigelsen fra for 6 timer siden tjekkes med den varme, der faktisk kom (ikke planens)
    c.fc_log = {str(h0 - 6 * 3600): {"Stue": [20.0] * 8, "_t0": {"Stue": 20.0}}}
    await c.async_replan()
    k = c.rooms_check["Stue"]
    assert k["grundlag"] == "målt varme" and k["ventet_med_plan"] == 20.0 and k["ventet"] > 20.2
    assert k["status"] in ("ramt", "over", "under") and k["målt"] == 20.5
    # Skævheden (0.61.0): målt − ventet går med 10 % ind i rummets glidende snit, én gang i timen – og bruges i næste plan
    b = c.air["bias"]["Stue"]
    assert b["n"] == 1 and b["h"] == h0 and b["b"] == round(0.1 * (20.5 - k["ventet"]), 3)
    await c.async_replan()
    assert c.air["bias"]["Stue"]["n"] == 1  # samme time: ingen ny opdatering
    assert c.rooms_check["Stue"].get("skævhed") == round(b["b"], 2) or abs(b["b"]) < 0.005


async def test_check_air_room_with_measured_electricity(ha: HomeAssistant) -> None:
    """Rum på en luft-luft-kilde tjekkes med den målte el (ikke døgnets gennemsnit)."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "21.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air},
                                                           subentry_type="room", title="Loft", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_2"] = {"value": 0.4, "extra": {"sources": {"Luft-luft": {"now": 0.5, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    el = {h0 - k * 3600: 0.8 for k in range(1, 13)}
    c._recent_sync = lambda s, a, b: (el, {h: 2.0 for h in el}) if s.sid == air else ({}, {})
    c.fc_log = {str(h0 - 6 * 3600): {"Loft": [17.0] * 8, "_t0": {"Loft": 21.0}}}
    await c.async_replan()
    k = c.rooms_check["Loft"]
    assert k["grundlag"] == "målt el" and k["ventet_med_plan"] == 17.0
    # 0,8 kWh el i timen × 0,5 °C/kWh holder rummet varmt: ventet langt over planens 17 °C
    assert k["ventet"] > 19.5


async def test_check_limit_follows_honest_precision(ha: HomeAssistant) -> None:
    """Et svagt rum (afprøvet ±1,2 °C) får grænse 2 × 1,2 – margenens loft på 0,6 gælder kun planen."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "21.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air},
                                                           subentry_type="room", title="Loft", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.5, "extra": {"sources": {"Luft-luft": {"now": 0.5, "delayed": 0.0}},
                                                                   "accuracy_6h_k": 0.7, "validated_6h_k": 1.2}}
    c._recent_sync = lambda s, a, b: ({}, {})
    c.fc_log = {str(h0 - 6 * 3600): {"Loft": [19.5] * 8, "_t0": {"Loft": 19.5}}}
    await c.async_replan()
    k = c.rooms_check["Loft"]
    assert k["grundlag"] == "planens varme" and k["afvigelse"] == 1.5
    assert k["grænse"] == 2.4 and k["status"] == "over" and k["flag"] is False


async def test_cold_caution_setting(ha: HomeAssistant) -> None:
    """Forsigtighed ved kulde: standard +10 % varmetab, når det er koldere end målt; 0 slår den fra."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    hyd = next(iter(e.subentries))
    # Varmetabet er målt ned til 5 °C; i dag er det 2 °C (mere end 1 °C koldere)
    c.sources[hyd].accepted["heat_loss"] = {"value": 100.0, "t_out_min": 5.0, "extra": {"gains_w": 0.0}}
    await c.async_replan()
    p = c.plans[hyd]
    assert p["cautious"] is True and "+10 % varmetab" in p["reason"]
    d10 = p["demand_kwh"]
    await c.async_set_setting("cold_caution", 0)
    await c.async_replan()
    p = c.plans[hyd]
    assert p["cautious"] is False and abs(d10 / p["demand_kwh"] - 1.1) < 0.01


async def test_air_source_gets_plan_and_command(ha: HomeAssistant) -> None:
    """En luft-luft-kilde får sin egen plan (el pr. time) og anbefalet styring; loftet fra rummets opsætning bruges."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "19.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 22.5}, subentry_type="room", title="Loft", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c._recent_sync = lambda s, a, b: ({}, {})
    await c.async_replan()
    await ha.async_block_till_done()
    p = c.plans[air]
    assert p["kind"] == "air_air" and p["rooms_planned"] == ["Loft"] and p["caps"] == {"Loft": 22.5}
    assert p["el_kwh"] > 0 and p["hours"][0]["heat_kw"] > 0  # 19,0 °C mod gulv 19,5 + komfort + usikkerhed: der varmes straks
    ents = {s.entity_id: s for s in ha.states.async_all("sensor")}
    cmd = next(s for k, s in ents.items() if k.endswith("recommended_control") and "luft_luft" in k)
    assert cmd.state == "heat" and cmd.attributes["setpoint"] == 22.0
    plan_now = next(s for k, s in ents.items() if k.endswith("plan_now") and "luft_luft" in k)
    assert plan_now.state == "heat" and plan_now.attributes["kind"] == "air_air"


async def _air_house(ha: HomeAssistant, prices: list[float], room: float = 19.0, climate: str = "off"):  # noqa: ANN202
    """Et hus med en luft-luft-kilde og ét rum, klar til planrunder. Giver (koordinatoren, kildens id, timens start)."""
    from datetime import datetime as _dt

    from homeassistant.config_entries import ConfigSubentry

    h0, loc = int(time.time() // 3600 * 3600), dt_util.get_default_time_zone()
    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": x} for k, x in enumerate(prices)]
    ha.states.async_set("sensor.pris", str(prices[0]), {"timer": items})
    ha.states.async_set("sensor.ude", "7.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", str(room), {"state_class": "measurement"})
    ha.states.async_set("climate.ll", climate, {"fan_modes": ["Auto", "Low", "Mid", "High"], "preset_modes": ["none", "quiet"],
                                                "swing_modes": ["Auto", "Up"], "temperature": 20, "fan_mode": "Low", "current_temperature": 20.0})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub({**AIR, "climate": "climate.ll"}, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 23.5}, subentry_type="room", title="Loft", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c._recent_sync = lambda s, a, b: ({}, {})
    return c, air, h0


async def test_air_plan_orders_what_the_unit_has_shown_it_can_use(ha: HomeAssistant, monkeypatch) -> None:
    """0.100.0: planen bad om 1,5 kWh el i timen, og enheden brugte 0,35 – næste gang bestiller den det, der kommer."""
    c, air, h0 = await _air_house(ha, [0.5] * 5 + [2.0] * 19)
    s, a = c.sources[air], c.air.setdefault(air, {})
    a["low_w"], a["top_w"] = 300, 1500  # stigens tal pr. trin: målt på få, kolde timer
    monkeypatch.setattr(c, "_capacity_sync", lambda s_, x, y: ({}, {}))
    await c.async_replan()
    assert max(h["heat_kw"] for h in c.plans[air]["hours"]) > 0.6 and c.plans[air]["evne"] is None  # intet lært: stigens tal
    past = [h0 - k * 3600 for k in range(30, 0, -1)]
    s.collected = {t: {"c": {"on": 60.0}} for t in past}
    c.ledger["h"].update({str(t): {"s": {air: {"p": 1.5}}, "r": {}} for t in past[-6:]})
    monkeypatch.setattr(c, "_capacity_sync", lambda s_, x, y: ({t: 0.35 for t in past}, {t: 7.0 for t in past}))
    a.pop("evne")
    await c.async_replan()
    p = c.plans[air]
    assert p["evne"] == {"nu": [0.35, 0.35], "ude": 7.0, "timer": 29} and p["e_max"] == 0.35
    await ha.async_block_till_done()
    now_ = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now") and x.attributes.get("kind") == "air_air")
    assert now_.attributes["evne"] == p["evne"]  # og det kan ses, hvad planen bygger på
    used = [h["heat_kw"] for h in p["hours"] if h["heat_kw"] > 0]
    assert used and max(used) <= 0.35 + 1e-9
    # læst for nylig: statistikken læses ikke igen ved hver planrunde
    monkeypatch.setattr(c, "_capacity_sync", lambda s_, x, y: pytest.fail("læst igen"))
    await c.async_replan()
    assert c.plans[air]["evne"]["timer"] == 29


async def test_air_plans_own_stop_lasts_an_hour(ha: HomeAssistant, monkeypatch) -> None:
    """0.100.0: planen stopper selv, og et kvarter efter vil den varme igen. Pausen holder en time – en blokerings gør ikke."""
    c, air, _h0 = await _air_house(ha, [1.0] * 24, room=24.0, climate="heat")
    monkeypatch.setattr(c, "_capacity_sync", lambda s_, x, y: ({}, {}))
    await c.async_replan()
    at = lambda s_: c.commands[air].update(since_onoff=time.time() - s_, last_change=time.time() - s_)  # noqa: E731

    async def round_(room: float) -> dict:
        ha.states.async_set("sensor.rum_2", str(room), {"state_class": "measurement"})
        await c.async_replan()
        await ha.async_block_till_done()
        return c.commands[air]

    c.commands[air]["on"] = True
    at(7200)
    assert not (await round_(24.0))["on"] and c.air[air]["plan_off"]  # varmt nok: planen stopper selv
    at(2400)
    d = await round_(19.0)
    assert c.plans[air]["hours"][0]["heat_kw"] > 0 and not d["on"] and "60 min" in d["reason"]
    at(3700)
    assert (await round_(19.0))["on"] and "plan_off" not in c.air[air]
    # et stop, planen ikke selv har valgt, holder 30 min. som før
    c.commands[air]["on"] = False
    at(2400)
    assert (await round_(19.0))["on"]


async def test_air_rests_at_the_top_instead_of_the_units_own_stops(ha: HomeAssistant) -> None:
    """Jævn drift (0.72.0): er der så varmt ved enheden, at varmepumpen selv ville stoppe på stigens højeste setpunkt (lært
    af dens egne stop), holder styringen pause og starter først, når der er plads til en lang kørsel. Mangler et rum varme,
    holdes ingen pause. Og en start og et stop varer nu mindst 60 og 30 min."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "19.5", {"state_class": "measurement"})  # på gulvet: planen varmer, men rummet mangler ikke varme
    clim = {"fan_modes": ["Auto", "Low", "Mid", "High"], "preset_modes": ["none", "quiet"], "swing_modes": ["Auto", "Up"],
            "temperature": 20, "fan_mode": "Low"}
    ha.states.async_set("climate.ll", "off", {**clim, "current_temperature": 23.0})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub({**AIR, "climate": "climate.ll"}, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 22.5}, subentry_type="room", title="Loft", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c._recent_sync = lambda s, a, b: ({}, {})
    c.settings[f"{air}.air_sp_top"] = "21.0"
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "High"
    step = lambda: next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("ladder_step") or x.entity_id.endswith("air_step"))  # noqa: E731

    async def replan(ref: float, room: float = 19.5) -> dict:
        ha.states.async_set("climate.ll", ha.states.get("climate.ll").state, {**clim, "current_temperature": ref})
        ha.states.async_set("sensor.rum_2", str(room), {"state_class": "measurement"})
        await c.async_replan()
        await ha.async_block_till_done()
        return c.commands[air]

    # dybden er ikke lært: der styres som før – planen varmer, og styringen står på tændt
    d = await replan(23.0)
    assert c.plans[air]["hours"][0]["heat_kw"] > 0 and d["on"] and d["rest"] is None
    assert step().attributes["laveste_under_føleren"] == 1.5 and step().attributes["stopper_selv_under_føleren"] is None
    # tre af varmepumpens egne stop med setpunktet ca. 1,5 °C under føleren: dybden er lært, laveste trin flytter op
    c.air[air]["cyc"] = {"v": 1, "ref": None, "t": now, "stop": {"Mid": [[1, 1.6], [2, 1.5]], "High": [[3, 1.7]]}, "fald": {}}
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = now - 7200  # har kørt længe: må stoppe
    d = await replan(23.0)
    assert not d["on"] and d["rest"] == {"aktiv": True, "grænse": 22.5, "start_ved": 22.0, "rum_mangler_varme": False, "holdes_til": None}
    assert d["reason"].startswith("pause: varmt nok ved enheden (23,0 °C) til højeste setpunkt (21,0 °C) – kan starte igen ved 22,0")
    v = step().attributes
    assert v["grund"].startswith("pause: varmt nok ved enheden") and v["pause"]["aktiv"]
    assert v["laveste_under_føleren"] == 1.0 and v["stopper_selv_under_føleren"] == 1.6 and v["stop_målt"] == 3
    # stadig for varmt til en lang kørsel (over 22,0): pausen fortsætter, også når de 30 min. er gået
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = now - 7200
    assert not (await replan(22.3))["on"]
    # faldet til 22,0: der er plads – varmepumpen starter igen
    d = await replan(22.0)
    assert d["on"] and not d["rest"]["aktiv"]
    # lige startet, og der bliver for varmt igen: en start kører mindst en halv time, før pausen må komme
    d = await replan(22.6)
    assert d["on"] and d["rest"]["aktiv"] and "30 min" in d["reason"]
    # et rum under gulvet: ingen pause – stigen går op i stedet
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = now - 7200
    d = await replan(23.0, room=19.0)
    assert d["on"] and not d["rest"]["aktiv"] and d["rest"]["rum_mangler_varme"]
    # planen stopper selv: en start holdes nu mindst 60 min. (før 30)
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = now - 2400  # 40 min. siden starten
    d = await replan(21.0, room=24.0)
    assert c.plans[air]["hours"][0]["heat_kw"] == 0 and d["on"] and "60 min" in d["reason"]
    # 0.78.0: en pause, der er i gang, holder mindst en time – også når rummet begynder at mangle varme imens (et rum, der
    # vipper om sin grænse, gav pauser på en halv time og korte kørsler)
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = now - 7200
    d = await replan(23.0)
    assert not d["on"] and d["rest"]["aktiv"] and c.air[air]["rest_on"]
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = time.time() - 2000  # pausen har varet godt en halv time
    d = await replan(22.6, room=19.0)
    assert not d["on"] and d["rest"]["aktiv"] and d["rest"]["rum_mangler_varme"] and d["rest"]["holdes_til"]
    assert d["reason"].startswith("pause: holdes til kl. ") and "mindst 60 min." in d["reason"]
    assert step().attributes["grund"].startswith("pause: holdes til kl. ")
    # … men er føleren faldet til startgrænsen, må den starte før
    assert (await replan(22.0, room=19.0))["on"] and "rest_on" not in c.air[air]
    # og efter en time starter den, selv om der stadig er varmt ved enheden
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = time.time() - 7200
    assert not (await replan(23.0))["on"]
    c.commands[air]["since_onoff"] = c.commands[air]["last_change"] = time.time() - 3700
    d = await replan(22.6, room=19.0)
    assert d["on"] and not d["rest"]["aktiv"] and "rest_on" not in c.air[air]


async def test_air_learns_own_stops_and_lift_from_history(ha: HomeAssistant, monkeypatch) -> None:
    """Jævn drift (0.72.0): varmepumpens egne stop (dybden) og følernes fald efter et stop (løftet) læses af historikken.
    Styringens egne stop tæller ikke som varmepumpens. Planen regner fra temperaturen uden løftet, mens varmepumpen kører,
    og dens mindste el pr. time er det, stigens laveste trin er målt til."""
    from homeassistant.core import State

    from custom_components.varmemodel import air_runtime

    c, s, air = await _air_ref_entry(ha)
    c.sources[air].conf = {**c.sources[air].conf, "el_power": "sensor.ll_effekt"}
    c.settings[f"{air}.air_ref"] = "Loft"  # føleren ved enheden er rummets egen
    now = float(int(time.time() // 60) * 60)
    t0 = now - 6 * 3600
    utc = dt_util.utc_from_timestamp
    heat = {**LL_ATTRS, "temperature": 20.0, "fan_mode": "Mid", "current_temperature": 23.0}
    # tændt i 3 timer, slukket af styringen i 1 time, tændt igen
    rows = {"climate.ll": [State("climate.ll", "heat", heat, last_updated=utc(t0)),
                           State("climate.ll", "off", heat, last_updated=utc(t0 + 3 * 3600)),
                           State("climate.ll", "heat", heat, last_updated=utc(t0 + 4 * 3600))]}
    own = (60, 90, 300)  # minutter efter t0, hvor varmepumpen selv stopper i tre minutter

    def watts(k: int) -> float:
        return 7.0 if any(m <= k < m + 3 for m in own) else 6.0 if 180 <= k < 240 else 330.0

    def temp(k: int) -> float:  # føleren ved enheden: 21,6 mens den kører; falder 0,8 det første kvarter efter stoppet
        return 21.6 if not 180 <= k < 250 else max(20.8, 21.6 - 0.8 * (k - 180) / 12)

    rows["sensor.ll_effekt"] = [State("sensor.ll_effekt", str(watts(k)), last_updated=utc(t0 + 60 * k + 30)) for k in range(360)]
    rows["sensor.rum_2"] = [State("sensor.rum_2", f"{temp(k):.2f}", last_updated=utc(t0 + 60 * k)) for k in range(360)]
    rows["sensor.rum_3"] = [State("sensor.rum_3", "21.2", last_updated=utc(t0))]
    asked: list[tuple[float, float]] = []

    def fake(_hass, start, end, entity_ids, **_kw):
        asked.append((start.timestamp(), end.timestamp()))
        out = {}
        for e in entity_ids:
            before = [z for z in rows.get(e, []) if z.last_updated < start]
            out[e] = before[-1:] + [z for z in rows.get(e, []) if start <= z.last_updated <= end]
        return out

    monkeypatch.setattr(air_runtime.history, "get_significant_states", fake)
    await c._air_cycle_learn(s, "climate.ll", now)  # noqa: SLF001
    cyc = c.air[air]["cyc"]
    # første gang: de seneste døgn. Tre egne stop med setpunktet 1,6 °C under føleren – styringens stop kl. +3 t er ikke med
    assert asked[0][1] - asked[0][0] > 4 * 86400
    assert cyc["stop"] == {"Mid": [[t0 + 60 * m, 1.6] for m in own]} and cyc["ref"] == "sensor.rum_2"
    # faldet efter styringens stop: 0,8 °C ved føleren ved enheden, intet i det andet rum
    assert cyc["fald"] == {"sensor.rum_2": [[t0 + 3 * 3600, 0.8]], "sensor.rum_3": [[t0 + 3 * 3600, 0.0]]}
    assert c._air_depth(c.air[air]) == (1.6, 3) and c._air_lift(c.air[air], "sensor.rum_2") == 0.8  # noqa: SLF001
    # samme historik igen: inden for 10 min. læses der ikke, og senere lægges de samme hændelser ikke til én gang til
    n = len(asked)
    await c._air_cycle_learn(s, "climate.ll", now + 60)  # noqa: SLF001
    assert len(asked) == n
    await c._air_cycle_learn(s, "climate.ll", now + 900)  # noqa: SLF001
    assert len(asked) > n and asked[-1][1] - asked[-1][0] < 86400 and c.air[air]["cyc"]["stop"] == cyc["stop"]
    assert c.air[air]["cyc"]["fald"] == cyc["fald"]
    # en ny føler ved enheden: det lærte hører til den gamle – der læres forfra
    c.settings[f"{air}.air_ref"] = "Reposen"
    await c._air_cycle_learn(s, "climate.ll", now + 1000)  # noqa: SLF001
    assert c.air[air]["cyc"]["ref"] == "sensor.rum_3"
    assert c.air[air]["cyc"]["stop"] == {"Mid": [[t0 + 60 * m, 1.2] for m in own]}  # målt fra den nye føler: 21,2 − 20,0
    c.settings[f"{air}.air_ref"] = "Loft"
    await c._air_cycle_learn(s, "climate.ll", now + 2000)  # noqa: SLF001
    assert c.air[air]["cyc"]["stop"] == cyc["stop"]
    # (0.97.0) Måletavlen tæller alle varmepumpens egne stop – også dem, hvor setpunktet stod over føleren ved enheden (dens
    # egen føler kan være meget varmere), som ikke siger noget om dybden
    n_day = lambda: sum(x["s"][air].get("eg") or 0 for x in c.ledger["d"].values() if air in (x.get("s") or {}))  # noqa: E731
    assert n_day() == 3
    rows["climate.ll"] = [State("climate.ll", z.state, {**heat, "temperature": 21.5}, last_updated=z.last_updated) for z in rows["climate.ll"]]
    c.air[air].pop("cyc")
    c.ledger["d"].clear()
    await c._air_cycle_learn(s, "climate.ll", now + 3000)  # noqa: SLF001
    assert n_day() == 3 and c.air[air]["cyc"]["stop"].get("Mid", []) == []
    # … og stop, mens føleren ved enheden var tavs, siger heller ikke noget om dybden: heller ikke dem, der er gemt
    c.air[air]["cyc"]["stop"] = {"Mid": [[t0 - 86400, 1.5], [t0 + 3600, 0.5], [t0 + 5400, 0.5]]}
    c.pulse["sensor.rum_2"] = {"v": 21.6, "r": now, "d": {}, "s": [[t0 - 3600, now - 60]], "silent": False}
    await c._air_cycle_learn(s, "climate.ll", now + 4000)  # noqa: SLF001
    assert c.air[air]["cyc"]["stop"] == {"Mid": [[t0 - 86400, 1.5]]} and n_day() == 3
    c.pulse.pop("sensor.rum_2")
    c.air[air]["cyc"] = {**cyc, "t": now + 4000}
    # Planen: mens varmepumpen kører, regnes rummet fra målingen uden løftet – og ikke, når den har stået længe
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    ha.states.async_set("sensor.rum_2", "21.6", {"state_class": "measurement"})
    ha.states.async_set("climate.ll", "heat", heat)
    c.commands[air] = {"on": True, "since_onoff": now - 7200, "last_change": now - 7200}
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.plans[air]["løft"] == {"Loft": 0.8} and c.air_plan_inputs[air][1][0].t_now == 20.8
    assert c.air_plan_inputs[air][4]["running"] is True
    ha.states.async_set("climate.ll", "off", heat)
    c.commands[air] = {"on": False, "since_onoff": now - 7200, "last_change": now - 7200}
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.plans[air]["løft"] is None and c.air_plan_inputs[air][1][0].t_now == 21.6 and not c.air_plan_inputs[air][4]["running"]
    # Planens mindste el pr. time: det, stigens laveste trin er målt til (før: kvartilen af de seneste timers forbrug,
    # som også tæller timer, hvor varmepumpen kun kørte en del af tiden)
    assert c.air[air]["low_w"] is None and c.plans[air]["e_min"] == 0.3  # intet målt endnu: standarden
    tl = c.air[air]["view"]["trin_liste"]
    c.air[air]["wsp"] = _w_by_level(tl, {"Mid|20.5": 410, "High|20.5": 450, "Mid|21.5": 520})
    c.air[air]["wsp_n"] = {k: 5 for k in c.air[air]["wsp"]}
    await c.async_replan()  # stigen regner sit laveste trin …
    await c.async_replan()  # … og næste plan bruger det
    await ha.async_block_till_done()
    # (0.89.2) … og det højeste er stigens øverste lærte trin: planen lover ikke mere, end stigen kan køre
    assert c.air[air]["low_w"] == 410 and c.plans[air]["e_min"] == 0.41 and c.plans[air]["e_max"] == 0.52
    # »Varmest ved enheden« er også planens loft for rummet ved enheden (0.89.2) – uden valget har rummet intet loft
    from custom_components.varmemodel.const import AIR_REF_MAX

    assert c.air_plan_inputs[air][1][0].t_max == 22.5  # rummets eget loft
    c.settings[f"{air}.{AIR_REF_MAX}"] = "22.0"
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.air_plan_inputs[air][1][0].t_max <= 22.0 and c.plans[air]["caps"]


def _w_by_level(steps: list, d: dict) -> dict:
    """Forbrug pr. trin skrevet som »blæser|setpunkt« lagt om til stigens nøgler (0.89.1): blæser og niveau – setpunktets
    afstand til føleren ved enheden, som det står i stigens trin (``trin_liste``)."""
    lv = {float(x["setpunkt"]): float(x["niveau"]) for x in steps}
    return {f"{k.split('|')[0]}|{lv[float(k.split('|')[1])]:.1f}": v for k, v in d.items()}


async def test_air_ladder_shadow_and_control(ha: HomeAssistant) -> None:
    """Luft-luft med klimaentitet: stigen regnes i skygge (ingen skrivning); med »Varmemodel styrer« skrives trinnet."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "19.0", {"state_class": "measurement"})
    ha.states.async_set("climate.ll", "off", {"fan_modes": ["Auto", "Low", "Mid", "High"], "preset_modes": ["none", "quiet"],
                                               "swing_modes": ["Auto", "Up"], "temperature": 20, "fan_mode": "Low"})
    air_cfg = {**AIR, "climate": "climate.ll"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub(air_cfg, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 22.5}, subentry_type="room", title="Loft", unique_id=None))
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append(("hvac", call.data["hvac_mode"])))
    ha.services.async_register("climate", "set_fan_mode", lambda call: calls.append(("fan", call.data["fan_mode"])))
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(("sp", call.data["temperature"])))
    ha.services.async_register("climate", "set_preset_mode", lambda call: calls.append(("preset", call.data["preset_mode"])))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c._recent_sync = lambda s, a, b: ({}, {})
    for sid in c.sources:
        c.settings[f"{sid}.air_start"] = "hurtig"  # testen gælder stigens mekanik; rolig opstart testes for sig
        # Samme maks. blæser dag og nat, så stigen ikke afhænger af, hvornår testen køres
        c.settings[f"{sid}.air_fan_day"] = c.settings[f"{sid}.air_fan_night"] = "High"
    await c.async_replan()
    await ha.async_block_till_done()
    step = next(s for s in ha.states.async_all("sensor") if s.entity_id.endswith("ladder_step") or s.entity_id.endswith("air_step"))
    # en start begynder på højeste blæser (trin 1 = High på den laveste temperatur); få niveauer (0.48.0): quiet og højeste
    # blæser på hver af 4 temperaturer i hele grader
    assert step.state == "1" and len(step.attributes["trin_liste"]) == 2 * 4
    assert not calls  # kun anbefaling, så længe kontakten er slået fra
    # Afrimninger uden afrimningsføler læses af el-effekten hvert kvarter og står på trin-føleren
    assert "afrimninger_24t" not in step.attributes
    c.sources[air].conf = {**c.sources[air].conf, "el_power": "sensor.ll_effekt"}
    c._air_defrost_sync = lambda _s: {"p_off": 5.0, "defrost": {"n": 2, "last": h0 - 600, "t": h0,  # noqa: SLF001
                                                                 "list": [[h0 - 3000, h0 - 2880, 130], [h0 - 780, h0 - 600, 104]]}}
    await c._on_today(None)  # noqa: SLF001
    await c.async_replan()
    await ha.async_block_till_done()
    step = ha.states.get(step.entity_id)
    assert step.attributes["afrimninger_24t"] == 2 and step.attributes["seneste_afrimning"].startswith("20")
    assert step.attributes["afrimninger"][1]["min"] == 3 and step.attributes["afrimninger"][1]["laveste_w"] == 104 and c.air[air]["p_off"] == 5.0
    assert not calls
    sel = {s.entity_id: s for s in ha.states.async_all("select")}
    day = next(s for k, s in sel.items() if k.endswith("max_fan_day"))
    assert day.state == "High" and day.attributes["options"] == ["Low", "Mid", "High"]
    sw = next(s for s in ha.states.async_all("switch") if s.entity_id.endswith("controls"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw.entity_id}, blocking=True)
    await ha.async_block_till_done()
    assert ("hvac", "heat") in calls and ("fan", "High") in calls
    # »Jeg fryser«: øverste trin med powerful – også selvom planen ikke varmer
    ha.states.async_set("climate.ll", "heat", {"fan_modes": ["Auto", "Low", "Mid", "High"], "preset_modes": ["none", "quiet", "powerful"],
                                                "swing_modes": ["Auto", "Up"], "temperature": 20, "fan_mode": "Low", "preset_mode": "quiet"})
    calls.clear()
    boost = next(s for s in ha.states.async_all("switch") if "cold" in s.entity_id and not s.entity_id.startswith("switch.hus_"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": boost.entity_id}, blocking=True)
    await ha.async_block_till_done()
    assert ("preset", "powerful") in calls and any(k == "sp" for k, _ in calls)


async def test_plant_week_survives_restart(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    """Varmecentralens 7-døgns snit gemmes, så planen har tabet straks efter en genstart (før 0.10.2: først efter natkalibreringen)."""
    c = entry.runtime_data
    c.plant_week = 14.5
    await c._save()
    data = await c.store.async_load()
    assert data["plant_week"] == 14.5



async def test_room_model_from_older_method_is_replaced(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    """En rummodel regnet med en ældre metode (uden versionsmærke) erstattes af den nye uden ±10 %-grænsen."""
    c = entry.runtime_data
    c.rooms["sensor.rum_1"] = {"value": 0.10, "extra": {"sources": {"A": {"now": 0.03, "delayed": 0.0}}}, "t_out_min": 0.0, "t_out_max": 5.0}
    new = Fit(0.30, 50, 0.7, 0.2, 0.0, 5.0, "fit", {"sources": {"A": {"now": 0.05, "delayed": 0.0}}})
    orig = c._rooms_fit
    c._rooms_fit = lambda _h, keep=None, _g=None, _s=None: {"sensor.rum_1": new}
    try:
        await c.async_calibrate()
    finally:
        c._rooms_fit = orig
    r = c.rooms["sensor.rum_1"]
    assert r["value"] == 0.30 and r["guard"].startswith("ny model") and r["extra"]["sources"]["A"]["now"] == 0.05


async def test_measure_is_tied_to_floor(ha: HomeAssistant) -> None:
    """Et energitiltag måles på den etage, det gælder: kildens navn eller »1. sal« i teksten, ellers den vandbårne."""
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    assert c.measure_source("Ny tætningsliste – 1. sal").kind == "air_air"
    assert c.measure_source("Justering af luft-luft lameller").kind == "air_air"
    assert c.measure_source("Isolering af rør ved varmepumpen").kind == "hydronic"
    assert c.measure_source("Flyttet termostat i stue").kind == "hydronic"  # rummets egen kilde (ingen rum i testen → vandbåren)


async def test_flow_control_writes_plan_flow_only_in_heat_mode(ha: HomeAssistant) -> None:
    """P1: med »Varmemodel styrer fremløb« skrives planens fremløb til varmepumpen – kun i varme-tilstand og kun ved ændring."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_flow", "auto", {"temperature": 17, "min_temp": 20, "max_temp": 50})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "flow_target": "climate.vp_flow"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c._recent_sync = lambda s, a, b: ({}, {})
    sw = next(s for s in ha.states.async_all("switch") if s.entity_id.endswith("flow"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw.entity_id}, blocking=True)
    await ha.async_block_till_done()
    assert not calls  # auto-tilstand: varmepumpen følger sin egen kurve – ingen skrivning
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 17, "min_temp": 20, "max_temp": 50})
    await c.async_replan()
    await ha.async_block_till_done()
    assert len(calls) == 1 and 20 <= calls[0] <= 50
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": calls[0], "min_temp": 20, "max_temp": 50})
    await c.async_replan()
    await ha.async_block_till_done()
    assert len(calls) == 1  # uændret mål: ingen ny skrivning


async def test_hydro_control_switches_heat_pump(ha: HomeAssistant) -> None:
    """P2: »Varmemodel styrer varmepumpen« tænder varmepumpen (varme), når den anbefalede styring siger varme."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_onoff", "off", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp_onoff"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append(call.data["hvac_mode"]))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c._recent_sync = lambda s, a, b: ({}, {})
    sw = next(s for s in ha.states.async_all("switch") if s.entity_id.endswith("heat_pump"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw.entity_id}, blocking=True)
    await ha.async_block_till_done()
    sid = next(iter(c.sources))
    if c.commands[sid].get("on"):
        assert calls == ["heat"]
    else:
        assert calls == []


async def test_flow_mode_follows_priority(ha: HomeAssistant) -> None:
    """Fremløbet efter start følger husets prioritet: økonomi og balance søger det laveste fremløb (når kilden har rum med
    en grænse), komfort skriver planens fremløb direkte – og lægger søgningens tilstand væk."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.retur", "22.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_1", "21.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 33, "min_temp": 20, "max_temp": 45})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "flow_target": "climate.vp_flow", "return_temp": "sensor.retur"}, "source"),
                                         _sub({"name": "Stue", "temperature": "sensor.rum_1", "always_open": True, "minimum": 20.0}, "room")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    assert not any(x.entity_id.endswith("start") for x in ha.states.async_all("select"))  # valget »Fremløb efter start« er væk
    for prio, mode in (("economy", "lavest"), ("balance", "lavest"), ("comfort", "plan")):
        c.settings["priority"] = prio
        assert c.flow_mode(s) == mode
    # uden et rum med en grænse er der intet at søge efter
    real = c.room_source
    c.room_source = lambda _r: None  # ingen rum hører til kilden
    c.settings["priority"] = "economy"
    assert c.flow_mode(s) == "plan"
    c.room_source = real
    assert c.flow_mode(s) == "lavest"
    # komfort: planens fremløb skrives direkte, og søgningens tilstand lægges væk
    c.settings["priority"] = "comfort"
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    hs.update(low=26.0, guard={"mål": 28.0, "grund": "opstart"}, appr={"v": 27.0}, start_t=time.time())
    hours = [{"flow": 34.0, "blocked": False}]
    c.commands[s.sid] = {"flow": 34}
    calls.clear()
    await c._flow_apply(s, hours, False)
    assert calls == [34.0]
    assert hs["low"] is None and hs["low_last"] == 26.0 and hs["guard"] is None and "appr" not in hs
    assert c.flow_search(s) is None
    cmd = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("recommended_control"))
    assert cmd.attributes["flow_mode"] == "plan" and "soft_start_flow" not in cmd.attributes


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_search_writes_low_flow_before_switching_on(ha: HomeAssistant) -> None:
    """Under »fremløb efter erfaring« skrives erfaringens mål FØR varmepumpen tændes (ellers kører den minutter mod et gammelt
    mål). Uden erfaring for udetemperaturen er det loftet (0.49.0)."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.retur", "21.5", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_flow", "off", {"temperature": 33, "min_temp": 20, "max_temp": 45})
    ha.states.async_set("climate.vp", "off", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "flow_target": "climate.vp_flow", "onoff_target": "climate.vp",
                                               "return_temp": "sensor.retur"}, "source")])
    e.add_to_hass(ha)
    order: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: order.append(("flow", call.data["temperature"])))
    ha.services.async_register("climate", "set_hvac_mode", lambda call: order.append(("mode", call.data["hvac_mode"])))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    c.commands[s.sid] = {"flow": 35}
    order.clear()
    await c._hydro_apply(s, True, False, [{"flow": 35.0, "blocked": False}])
    assert order[:2] == [("flow", 35.0), ("mode", "heat")]  # intet lært endnu: loftet, før tænding
    # komfort: intet lavt mål før tænding – planens fremløb skrives, når varmepumpen står i varme
    ha.states.async_set("climate.vp", "off", {})
    c.flow_mode = lambda _s: "plan"
    order.clear()
    c.air[f"hydro:{s.sid}"]["flips"] = 0
    await c._hydro_apply(s, True, False, [{"flow": 35.0, "blocked": False}])
    assert order[0] == ("mode", "heat")


def _exp(hs: dict, v: float, bk: str = "-5", held_s: float = 0.0) -> None:
    """Lært erfaring for fremløbet i et udebånd (0.49.0) – så en test kan starte, hvor den gamle søgning startede."""
    hs.setdefault("exp", {})[bk] = {"v": v, "since": round(time.time()) - 86400, "held_s": held_s, "src": "lært"}


async def _lv_entry(ha: HomeAssistant, extra_house: dict | None = None, extra_source: dict | None = None):
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.retur", "21.5", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 33, "min_temp": 20, "max_temp": 45})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris", **(extra_house or {})},
                        subentries_data=[_sub({**HYD, "flow_target": "climate.vp_flow", "return_temp": "sensor.retur", **(extra_source or {})}, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    return c, next(iter(c.sources.values()))


async def test_im_cold_heats_through_blocked_hours(ha: HomeAssistant) -> None:
    """»Jeg fryser« er en manuel tilsidesættelse (0.45.0): den gælder i sine timer, også hen over en blokeret periode, og i
    de timer er intet blokeret for den vandbårne kilde – heller ikke når »blokering lige nu« siger rød."""
    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.zoner", f"{h0 // 3600}|" + "g" + "rrrrrr" + "g" * 20)  # blokeret fra næste time og 6 timer frem
    ha.states.async_set("sensor.prisstatus", "gul")
    ha.states.async_set("input_boolean.fryser", "off")
    c, s = await _lv_entry(ha, {"block_entity": "sensor.zoner", "block_codes": "r", "block_now_entity": "sensor.prisstatus",
                                "block_now_states": "rød", "boost_entity": "input_boolean.fryser"})
    await c.async_replan()
    await ha.async_block_till_done()
    hrs = c.plans[s.sid]["hours"]
    assert [x["blocked"] for x in hrs[:8]] == [False, True, True, True, True, True, True, False] and not c.plans[s.sid]["boost"]
    cur = hrs[1]
    assert c._hydro_blocked(s, cur) is True  # noqa: SLF001 – uden »jeg fryser« er en blokeret time blokeret
    ha.states.async_set("input_boolean.fryser", "on")
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    pl = c.plans[s.sid]
    n = int(c.setting("boost_hours"))
    # »jeg fryser« gælder alle sine timer (før: kun til blokeringen begyndte), og i dem er intet blokeret: 5 timer fra nu
    # rækker ind i den sjette klokketime – timen efter (stadig i blokeringen) er blokeret som før
    assert n == 5 and pl["boost"] and all(not x["blocked"] for x in pl["hours"][:6]) and pl["hours"][6]["blocked"]
    ha.states.async_set("sensor.prisstatus", "rød")
    assert c.live_blocked() is True and c._hydro_blocked(s, pl["hours"][1]) is False  # noqa: SLF001
    ha.states.async_set("input_boolean.fryser", "off")
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    assert not c.plans[s.sid]["boost"] and c._hydro_blocked(s, c.plans[s.sid]["hours"][0]) is True  # noqa: SLF001


async def test_calibration_guard_is_per_day(ha: HomeAssistant) -> None:
    """Værnet på ±10 % gælder pr. døgn, ikke pr. kalibrering (0.45.0): flere kalibreringer samme døgn – fx én efter hver
    opdatering – måles mod tallet ved døgnets første, så et tal højst flytter sig 10 % på et døgn."""
    from custom_components.varmemodel.calibration import Fit

    c, s = await _lv_entry(ha)
    now = time.time()
    s.accepted.pop("heat_loss", None)
    c._accept(s, "heat_loss", Fit(100.0, n=50, source="fit"), now)  # noqa: SLF001
    assert s.accepted["heat_loss"]["value"] == 100.0 and s.accepted["heat_loss"]["guard"] == "ny"
    c._accept(s, "heat_loss", Fit(125.0, n=50, source="fit"), now + 3600)  # noqa: SLF001
    assert s.accepted["heat_loss"]["value"] == 110.0 and s.accepted["heat_loss"]["guard"].startswith("begrænset")
    c._accept(s, "heat_loss", Fit(125.0, n=50, source="fit"), now + 7200)  # noqa: SLF001
    assert s.accepted["heat_loss"]["value"] == 110.0  # stadig mod døgnets udgangspunkt 100 (før: 121)
    c._accept(s, "heat_loss", Fit(104.0, n=50, source="fit"), now + 9000)  # noqa: SLF001
    assert s.accepted["heat_loss"]["value"] == 104.0  # inden for ±10 % af udgangspunktet: taget, som det er
    c._accept(s, "heat_loss", Fit(125.0, n=50, source="fit"), now + 21 * 3600)  # noqa: SLF001
    assert s.accepted["heat_loss"]["value"] == 114.4  # næste døgn: udgangspunktet er flyttet med (104 + 10 %)


async def test_balance_may_heat_in_red_when_a_room_is_too_cold(ha: HomeAssistant) -> None:
    """Balance og komfort må varme i en blokeret periode, når et rum er mere end »røde timer«-tallet under gulvet – til
    rummet er 0,3 °C over den grænse igen. Aldrig på økonomi og aldrig i et kvarter over prisloftet (0.46.0)."""
    from custom_components.varmemodel.planner import PlanHour

    c, s = await _lv_entry(ha)
    now = time.time()
    c.settings["red_allowance"] = 1.0
    c.settings["priority"] = "economy"
    assert c._red_hold(s, [(18.0, 20.0)], True, now) is False  # noqa: SLF001 – økonomi lever med det
    c.settings["priority"] = "balance"
    assert c._red_hold(s, [(19.2, 20.0)], True, now) is False  # noqa: SLF001 – 0,8 under: inden for tallet
    assert c._red_hold(s, [(18.9, 20.0), (20.5, 20.0)], True, now) is True  # noqa: SLF001 – 1,1 under: varm
    assert c.red_hold_on(s) and c._hydro_blocked(s, {"blocked": True}) is False  # noqa: SLF001
    assert c._red_hold(s, [(19.2, 20.0)], True, now) is True  # noqa: SLF001 – holder, til rummet er ved 19,3
    assert c._red_hold(s, [(19.3, 20.0)], True, now) is False and not c.red_hold_on(s)  # noqa: SLF001
    assert c._hydro_blocked(s, {"blocked": True}) is True  # noqa: SLF001
    assert c._red_hold(s, [(18.0, 20.0)], False, now) is False  # noqa: SLF001 – ikke blokeret: intet at holde
    c.over_cap_q = {int(now // 900 * 900)}
    assert c._red_hold(s, [(18.0, 20.0)], True, now) is False  # noqa: SLF001 – over prisloftet varmes der aldrig
    c.over_cap_q = set()
    assert c._hold_hours(s, [PlanHour(ts=0, price=1.0, t_out=0.0, blocked=True), PlanHour(ts=3600, price=1.0, t_out=0.0)]) == {0}  # noqa: SLF001
    c.settings["priority"] = "economy"
    assert c._hold_hours(s, [PlanHour(ts=0, price=1.0, t_out=0.0, blocked=True)]) is None  # noqa: SLF001


async def test_live_block_entity(ha: HomeAssistant) -> None:
    """»Blokering lige nu«: fx prisstatus rød, når kvarterets pris er over loftet."""
    ha.states.async_set("sensor.prisstatus", "gul")
    c, _s = await _lv_entry(ha, {"block_now_entity": "sensor.prisstatus", "block_now_states": "rød, on"})
    assert c.live_blocked() is False
    ha.states.async_set("sensor.prisstatus", "rød")
    assert c.live_blocked() is True


async def test_flow_follows_experience(ha: HomeAssistant) -> None:
    """Fremløbet efter erfaring (0.49.0): starten er erfaringen for udebåndet (uden erfaring loftet), og målet holdes. Et rum
    under grænsen i en time hæver målet og erfaringen 1 °C – et bad eller en udluftning gør ikke. Har erfaringen holdt rummene
    i 6 timers drift (efter 3 timers ventetid), prøves 1 °C mindre; holder prøven i 3 timer, er den den nye erfaring, ellers
    tilbage, og værdien prøves ikke igen i 3 døgn. Aldrig over loftet."""
    from custom_components.varmemodel.const import EXP_EVAL_S, EXP_SETTLE_S, EXP_TRY_AFTER_S, EXP_UP_AFTER_S

    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    rooms = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    c._low_rooms_sync = lambda _s: [dict(x) for x in rooms]  # noqa: SLF001
    shows = lambda v: ha.states.async_set("climate.vp_flow", "heat", {"temperature": v, "min_temp": 20, "max_temp": 45})  # noqa: E731
    shows(35)  # varmepumpen står på målet (opvarmningens rolige trin har nået det)
    # uden erfaring: loftet
    assert await c._low_flow(s, hs, 35.0) == 35.0 and hs["low_status"] == "start" and "loftet" in hs["low_why"]  # noqa: SLF001
    e = hs["exp"]["-5"]
    assert e["v"] == 35.0 and e["src"] == "loft"
    # målet holdes, og erfaringen samles først, når gulvet har haft tid til at vise den
    hs["low_tick"] = time.time() - 600
    assert await c._low_flow(s, hs, 35.0) == 35.0 and e["held_s"] == 0  # noqa: SLF001
    e["since"] -= EXP_SETTLE_S + 5  # tiderne gemmes i hele sekunder
    hs["low_tick"] = time.time() - 600
    assert await c._low_flow(s, hs, 35.0) == 35.0 and 590 <= e["held_s"] <= 610 and hs["low_status"] == "holder"  # noqa: SLF001
    # et bad eller en udluftning (under grænsen, men under en time) hæver ikke – og flytter ikke målet
    rooms[:] = [{"navn": "Bad", "margen": -0.4, "tendens": -0.9, "om_3t": -3.1}]
    hs["low_t"] -= 4 * 3600
    assert await c._low_flow(s, hs, 35.0) == 35.0 and hs["low_status"] == "holder"  # noqa: SLF001
    assert "Bad" in c.flow_search(s)["tekst"] and "60 min." in c.flow_search(s)["tekst"]
    # et rum, der ligger under gulvet, men ikke falder, stopper ikke optællingen (0.49.1)
    rooms[:] = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}, {"navn": "Bad", "margen": -0.3, "tendens": 0.05, "om_3t": -0.15}]
    before = e["held_s"]
    hs["low_tick"] = time.time() - 600
    await c._low_flow(s, hs, 35.0)  # noqa: SLF001
    assert e["held_s"] >= before + 590
    # mens løftet følger planens lave effekt (0.73.0), er det planen, der holder fremløbet nede: timerne tæller ikke
    hs["appr"] = {"plan": True}
    before = e["held_s"]
    hs["low_tick"] = time.time() - 600
    await c._low_flow(s, hs, 35.0)  # noqa: SLF001
    assert e["held_s"] == before
    hs.pop("appr")
    # 6 timers drift uden rum under grænsen og faldende: 1 °C mindre prøves
    rooms[:] = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    e["held_s"] = EXP_TRY_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 34.0 and hs["low_status"] == "prøver" and e["trial"]["v"] == 34.0  # noqa: SLF001
    assert c.flow_search(s)["status"] == "prøver"
    shows(34)
    # prøven holder rummene i 3 timers drift (efter ventetiden): den nye erfaring
    e["trial"]["since"] -= EXP_SETTLE_S + 5
    e["trial"]["held_s"] = EXP_EVAL_S - 100
    hs["low_tick"] = time.time() - 600
    assert await c._low_flow(s, hs, 35.0) == 34.0 and hs["low_status"] == "lært" and e["v"] == 34.0 and "trial" not in e  # noqa: SLF001
    # næste prøve (33) holder ikke: et rum under grænsen i en time → tilbage til 34, og 33 prøves ikke igen foreløbig
    e["held_s"] = EXP_TRY_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 33.0 and e["trial"]["v"] == 33.0  # noqa: SLF001
    rooms[:] = [{"navn": "Stue", "margen": -0.3, "tendens": -0.05, "om_3t": -0.45}]
    # står opvarmningens rolige trin under prøven, er det ikke prøven, der holder rummet nede: den dømmes ikke
    shows(30)
    await c._low_flow(s, hs, 35.0)  # noqa: SLF001 – under grænsen: tiden begynder
    hs["under_since"]["Stue"] -= EXP_UP_AFTER_S + 5
    hs["low_t"] -= EXP_UP_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 33.0 and e["trial"]["v"] == 33.0  # noqa: SLF001
    assert "opvarmningen er endnu ikke nået op på prøven" in c.flow_search(s)["tekst"]
    shows(33)  # nu står fremløbet ved prøven
    hs.pop("under_since", None)
    await c._low_flow(s, hs, 35.0)  # noqa: SLF001 – under grænsen: tiden begynder
    hs["under_since"]["Stue"] -= EXP_UP_AFTER_S + 5
    hs["low_t"] -= EXP_UP_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 34.0 and "33 °C holdt ikke" in hs["low_why"] and e["v"] == 34.0  # noqa: SLF001
    assert "33" in e["fail"] and "trial" not in e
    rooms[:] = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    shows(34)
    e["held_s"] = EXP_TRY_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 34.0 and "trial" not in e  # noqa: SLF001 – 33 prøves ikke igen i 3 døgn
    # et rum under grænsen i en time uden prøve: målet og erfaringen 1 °C op – aldrig over loftet
    rooms[:] = [{"navn": "Stue", "margen": -0.3, "tendens": 0.0, "om_3t": -0.3}]
    await c._low_flow(s, hs, 35.0)  # noqa: SLF001
    hs["under_since"]["Stue"] -= EXP_UP_AFTER_S + 5
    hs["low_t"] -= EXP_UP_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 35.0 and e["v"] == 35.0  # noqa: SLF001
    shows(35)
    hs["under_since"]["Stue"] -= EXP_UP_AFTER_S + 5
    hs["low_t"] -= EXP_UP_AFTER_S
    assert await c._low_flow(s, hs, 35.0) == 35.0 and e["v"] == 35.0  # noqa: SLF001 – loftet
    v = c.flow_search(s)
    assert v["erfaring"]["-5"]["v"] == 35.0 and v["erfaring"]["-5"]["holdt_ikke"] == ["33"] and v["log"]
    # næste start begynder på erfaringen
    assert await c._low_flow(s, hs, 35.0, pre_start=True) == 35.0 and hs["low_status"] == "start"  # noqa: SLF001


async def test_neutral_return_sets_the_floor_of_the_search(ha: HomeAssistant) -> None:
    """Gulvenes neutrale retur: fordelerens retur efter 10 min. cirkulation uden varme (ind ≈ retur). Søgningen starter fra
    den – ikke fra varmepumpens kolde føler efter stilstand – og går aldrig under den + 3 °C."""
    ha.states.async_set("binary_sensor.komp", "off")
    ha.states.async_set("binary_sensor.vv", "off")
    ha.states.async_set("binary_sensor.p2", "on")
    ha.states.async_set("sensor.fordeler_ind", "22.9")
    ha.states.async_set("sensor.fordeler_retur", "22.8")
    c, s = await _lv_entry(ha, extra_source={"compressor": "binary_sensor.komp", "dhw": "binary_sensor.vv",
                                             "loop_supply_temp": "sensor.fordeler_ind", "loop_return_temp": "sensor.fordeler_retur",
                                             "loop_pump": "binary_sensor.p2"})
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    now = time.time()
    c._neutral_sample(s, hs, now)  # noqa: SLF001
    assert hs.get("neutral") is None  # pumpe og stilstand er lige begyndt: ikke 10 min. endnu
    c._neutral_sample(s, hs, now + 700)  # noqa: SLF001
    assert hs["neutral"]["v"] == 22.8 and hs["neutral"]["via"] == "off"
    assert c._neutral_floor(hs) == 26.0  # noqa: SLF001 – 22,8 + 3 → 26
    # Varmepumpens egen retur er kold efter stilstand (stillestående vand i udedelen): starten regnes fra gulvene
    ha.states.async_set("sensor.retur", "17.1")
    assert c._ret_start(s, hs) == 22.8  # noqa: SLF001
    rooms: list = []
    c._low_rooms_sync = lambda _s: [dict(x) for x in rooms]  # noqa: SLF001
    _exp(hs, 24.0)
    assert await c._low_flow(s, hs, 35.0) == 26.0  # erfaringen 24 °C ligger under bunden (22,8 + 3): starter ved bunden
    # Alle rum har god margen: målet holdes – og går aldrig under bunden
    rooms[:] = [{"navn": "Gang", "margen": 0.9, "tendens": 0.0, "om_3t": 0.9}]
    hs["low_t"] -= 7200
    assert await c._low_flow(s, hs, 35.0) == 26.0
    # Et gammelt mål under bunden løftes straks
    hs["low"], hs["low_t"] = 21.0, time.time()
    assert await c._low_flow(s, hs, 35.0) == 26.0 and "bunden" in hs["low_why"]
    # Ind og retur langt fra hinanden (bufferen varmer gulvene): ingen ny måling
    ha.states.async_set("sensor.fordeler_ind", "33.5")
    c._neutral_sample(s, hs, now + 2000)  # noqa: SLF001
    assert hs["neutral"]["t"] == round(now + 700)
    v = c.flow_search(s)
    assert v["bund"] == 26.0 and v["neutral_retur"]["v"] == 22.8 and v["fordeler"]["forskel"] == 10.7


async def test_floor_follows_live_return_while_heating(ha: HomeAssistant) -> None:
    """Under stabil drift følger bunden fordelerens retur lige nu (+1 °C) op, når den er over neutral retur + 3."""
    ha.states.async_set("binary_sensor.komp", "on")
    ha.states.async_set("sensor.fordeler_ind", "29.5")
    ha.states.async_set("sensor.fordeler_retur", "27.2")
    c, s = await _lv_entry(ha, extra_source={"compressor": "binary_sensor.komp", "loop_supply_temp": "sensor.fordeler_ind",
                                             "loop_return_temp": "sensor.fordeler_retur"})
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    hs["neutral"] = {"v": 22.8, "t": round(time.time()), "via": "slukket"}
    assert c._neutral_floor(hs) == 26.0  # noqa: SLF001 – kun den målte neutrale retur + 3
    c._neutral_sample(s, hs, time.time() + 1300)  # noqa: SLF001 – kompressoren har kørt længe nok
    assert c._neutral_floor(hs) == 28.0  # noqa: SLF001 – fordelerens retur 27,2 + 1 → 28
    assert c._floor_source(hs) == "fordelerens retur nu + 1 °C"  # noqa: SLF001
    ha.states.async_set("binary_sensor.komp", "off")
    c._neutral_sample(s, hs, time.time() + 1400)  # noqa: SLF001 – ikke længere drift: kun den målte
    assert c._neutral_floor(hs) == 26.0  # noqa: SLF001


async def test_heating_cap_starts_from_neutral_return(ha: HomeAssistant) -> None:
    """Opvarmningens loft før starten regnes fra gulvenes neutrale retur, ikke fra varmepumpens kolde føler."""
    ha.states.async_set("binary_sensor.komp", "off")
    c, s = await _lv_entry(ha, extra_source={"compressor": "binary_sensor.komp"})
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    ha.states.async_set("sensor.retur", "17.1")
    c._lift_levels = lambda _s: {"economy": {"løft": 3.0, "kw": 3.1}, "balance": {"løft": 6.0, "kw": 4.4}}  # noqa: SLF001
    c.priority = lambda: "economy"
    assert c._lift_cap(s, hs, 30.0) == 20.1  # noqa: SLF001 – uden neutral retur: 17,1 + 3
    hs.pop("appr", None)
    hs["neutral"] = {"v": 22.8, "t": round(time.time()), "via": "slukket"}
    assert c._lift_cap(s, hs, 30.0) == 25.8  # noqa: SLF001 – 22,8 + 3


async def test_no_heat_to_floor_loop_raises_the_target(ha: HomeAssistant) -> None:
    """Under drift: fordelerens ind − retur under 0,3 °C i 20 min. = gulvkredsen får næsten ingen varme → målet +1 °C."""
    ha.states.async_set("binary_sensor.komp", "on")
    ha.states.async_set("sensor.fordeler_ind", "24.4")
    ha.states.async_set("sensor.fordeler_retur", "24.3")
    c, s = await _lv_entry(ha, extra_source={"compressor": "binary_sensor.komp", "loop_supply_temp": "sensor.fordeler_ind",
                                             "loop_return_temp": "sensor.fordeler_retur"})
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    c._low_rooms_sync = lambda _s: [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]  # noqa: SLF001
    _exp(hs, 24.0)
    assert await c._low_flow(s, hs, 35.0) == 24.0
    t0 = time.time() + 1300  # kompressoren har kørt længe nok (opstarten er forbi)
    c._neutral_sample(s, hs, t0)  # noqa: SLF001
    assert hs["nodelta_since"] == t0
    hs["nodelta_since"] = time.time() - 1300
    c._neutral_sample = lambda *_a: None  # noqa: SLF001 – testens kompressor har ikke kørt i virkeligheden
    hs["low_t"] -= 1800
    assert await c._low_flow(s, hs, 35.0) == 25.0 and "næsten ingen varme" in hs["low_why"]
    assert hs["nodelta_raised"] == 1.0
    # Højst 3 °C i alt: hjælper et højere fremløb ikke, er det ikke fremløbet, der mangler
    hs["nodelta_raised"] = 3.0
    hs["low_t"] -= 1800
    assert await c._low_flow(s, hs, 35.0) == 25.0
    # … og efter en time kommer der én besked (ikke én pr. kvarter)
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda ev: events.append(dict(ev.data)))
    c._loop_watch(s, hs, time.time())  # noqa: SLF001 – 20 min.: ingen besked endnu
    await ha.async_block_till_done()
    assert not events
    hs["nodelta_since"] = time.time() - 3700
    c._loop_watch(s, hs, time.time())  # noqa: SLF001
    c._loop_watch(s, hs, time.time())  # noqa: SLF001
    await ha.async_block_till_done()
    assert len(events) == 1 and events[0]["type"] == "drift" and "gulvkredsen" in events[0]["titel"] and "3" in events[0]["tekst"]
    # Varmen når frem igen: hændelsen er slut, og en ny får sin egen besked
    hs.pop("nodelta_since")
    c._loop_watch(s, hs, time.time())  # noqa: SLF001
    hs["pumpoff_since"] = time.time() - 3700
    c._loop_watch(s, hs, time.time())  # noqa: SLF001
    await ha.async_block_till_done()
    assert len(events) == 2 and "pumpe står" in events[1]["kort"]


async def test_loop_pump_off_while_compressor_runs_is_noticed(ha: HomeAssistant) -> None:
    """Gulvkredsens pumpe står, mens kompressoren kører stabilt: det noteres (og giver besked efter en time)."""
    ha.states.async_set("binary_sensor.komp", "on")
    ha.states.async_set("binary_sensor.p2", "off")
    ha.states.async_set("sensor.fordeler_ind", "24.4")
    ha.states.async_set("sensor.fordeler_retur", "24.3")
    c, s = await _lv_entry(ha, extra_source={"compressor": "binary_sensor.komp", "loop_supply_temp": "sensor.fordeler_ind",
                                             "loop_return_temp": "sensor.fordeler_retur", "loop_pump": "binary_sensor.p2"})
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    c._neutral_sample(s, hs, time.time())  # noqa: SLF001 – kompressoren er lige startet: opstarten tæller ikke
    assert "pumpoff_since" not in hs
    t0 = time.time() + 1300
    c._neutral_sample(s, hs, t0)  # noqa: SLF001
    assert hs["pumpoff_since"] == t0 and "nodelta_since" not in hs
    ha.states.async_set("binary_sensor.p2", "on")
    c._neutral_sample(s, hs, t0 + 60)  # noqa: SLF001
    assert "pumpoff_since" not in hs


async def test_source_sensors_gone_gives_one_message(ha: HomeAssistant) -> None:
    """Varmekildens følere svarer ikke (fx forbindelsen til varmepumpen): én besked efter 10 min. – og først en ny, når
    alle har svaret igen."""
    ha.states.async_set("binary_sensor.komp", "on")
    c, s = await _lv_entry(ha, extra_source={"compressor": "binary_sensor.komp"})
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda ev: events.append(dict(ev.data)))
    c._started = time.time() - 3600  # noqa: SLF001 – ikke lige startet
    now = time.time()
    c._source_watch(s, now)  # noqa: SLF001 – alt svarer
    ha.states.async_set("binary_sensor.komp", "unavailable")
    ha.states.async_set("sensor.retur", "unavailable")
    c._source_watch(s, now + 300)  # noqa: SLF001 – 5 min.: for tidligt
    await ha.async_block_till_done()
    assert not events
    c._source_watch(s, now + 700)  # noqa: SLF001
    c._source_watch(s, now + 1600)  # noqa: SLF001
    await ha.async_block_till_done()
    assert len(events) == 1 and events[0]["type"] == "drift" and "følere svarer ikke" in events[0]["titel"]
    assert "2 følere" in events[0]["kort"]
    # én af dem svarer igen: stadig samme hændelse
    ha.states.async_set("sensor.retur", "24.0", {"state_class": "measurement"})
    c._source_watch(s, now + 2500)  # noqa: SLF001
    # alle svarer: hændelsen er slut – et nyt udfald giver en ny besked
    ha.states.async_set("binary_sensor.komp", "off")
    c._source_watch(s, now + 2600)  # noqa: SLF001
    ha.states.async_set("binary_sensor.komp", "unavailable")
    c._source_watch(s, time.time() + 4000)  # noqa: SLF001
    await ha.async_block_till_done()
    assert len(events) == 2


def test_calm_ladder_drops_untested_high_step() -> None:
    """Rolig opstart: et trin over det afprøvede (fx 11 fra før) sættes ned til midten og prøves 30 min."""
    import inspect

    from custom_components.varmemodel import coordinator as co

    src = inspect.getsource(co.VarmemodelCoordinator._air_step)
    assert "prøver trin" in src and "soft_tested" in src


async def test_low_cap_order(ha: HomeAssistant) -> None:
    """Planens fremløb under »fremløb efter erfaring« (0.49.0): målet nu → erfaringen (eller prøven) for udetemperaturen →
    loftet → sidste mål → retur + 3."""
    c, s = await _lv_entry(ha)
    hs: dict = {}
    assert c._low_cap(s, hs, 1.0) == 24.0  # retur 21,5 + 3 → 24 (afrundet)
    hs["low_last"] = 27.0
    assert c._low_cap(s, hs, 1.0) == 27.0
    hs["low_loft"] = 34.0
    assert c._low_cap(s, hs, 1.0) == 34.0  # intet lært: næste start begynder på loftet
    _exp(hs, 31.0, "0")
    assert c._low_cap(s, hs, 1.0) == 31.0
    hs["exp"]["0"]["trial"] = {"v": 30.0, "since": round(time.time()), "held_s": 0.0}
    assert c._low_cap(s, hs, 1.0) == 30.0
    hs["low"] = 29.0
    assert c._low_cap(s, hs, 1.0) == 29.0
    from custom_components.varmemodel.coordinator import _dk_txt

    assert _dk_txt("Gang +0.2 °C, -0.08 °C/t, om 3 t -0.0") == "Gang +0,2 °C, −0,08 °C/t, om 3 t ±0,0"


async def test_low_flow_preheat_shown(ha: HomeAssistant) -> None:
    """Søg laveste: når planen hæver for at forvarme før en blokering, vises det (mål nu = søgning + hævning, højst loftet)."""
    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    ha.states.async_set("climate.vp", "heat", {})
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    hs.update(low=28.0, start_t=time.time(), low_t=time.time(), low_status="holder", low_loft=35.0, low_raise=3.0)
    v = c.flow_search(s)
    assert v["forvarmer"] == 3.0 and v["mål_nu"] == 31.0 and v["tekst"].startswith("Forvarmer: 31 °C")
    # søgningen har selv hævet sit mål, siden planen regnede: forvarmningen vises, som den står – klippet af loftet
    hs.update(low=29.0, low_loft=34.8, low_raise=8.0)
    v = c.flow_search(s)
    assert v["forvarmer"] == 6.0 and v["mål_nu"] == 34.8 and v["tekst"].startswith("Forvarmer: 35 °C (søgningens 29 °C + 6 °C)")
    hs.update(low=35.0, low_loft=35.0, low_raise=4.0)  # søgningen står på loftet: ingen forvarmning at vise
    v = c.flow_search(s)
    assert v["forvarmer"] is None and v["mål_nu"] is None and not v["tekst"].startswith("Forvarmer")


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_flip_cap_still_switches_on(ha: HomeAssistant) -> None:
    """Efter loftet på tænd/sluk slukker Varmemodel kun ved blokering – men tænder stadig (huset står aldrig uden varme)."""
    c, s = await _lv_entry(ha)
    s.conf["onoff_target"] = "climate.vp"
    ha.states.async_set("climate.vp", "off", {})
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append(call.data["hvac_mode"]))
    h = c.air.setdefault(f"hydro:{s.sid}", {})
    h.update(day=dt_util.now().date().isoformat(), flips=10)
    await c._hydro_apply(s, True, False, [{"flow": 30.0, "blocked": False}])
    assert calls == ["heat"]
    ha.states.async_set("climate.vp", "heat", {})
    calls.clear()
    await c._hydro_apply(s, False, False, [])
    assert calls == []  # frivillig sluk afvises efter loftet
    await c._hydro_apply(s, False, True, [])
    assert calls == ["off"]  # blokering slukker altid


def test_comp_stops_start_row_is_no_defrost_end() -> None:
    """Historikkens første række (tilstanden ved forespørgslens start) er intet skift: en »slukket« afrimning dér skjuler
    ikke et stop (før 0.17.3 blev stoppet 10:21 overset, fordi vinduet startede 10:20). Kørslens længde og returen ved
    kompressorstart følger med."""
    from custom_components.varmemodel.coordinator import comp_stops

    rows = {"c": [(0, "off"), (1780, "on"), (2060, "off")], "d": [(0, "off")], "w": [(0, "off")],
            "r": [(0, "23.5"), (1700, "23.5"), (1900, "24.2")]}
    assert comp_stops(rows, "c", "w", "d", 1800, "r") == [{"t": 2060, "run": 280, "ret0": 23.5, "df": None}]
    assert comp_stops(rows, "c", "w", "d", 2100, "r") == []  # før vinduet


def test_comp_stops_defrost_dhw_and_dropouts() -> None:
    """Ventilskiftet ved en afrimning og stop lige efter varmt vand tæller ikke; et stop efter afrimningens genstart er en
    kort kørsel (opstarten regnes fra afrimningens slut); et Modbus-udfald er hverken stop eller start."""
    from custom_components.varmemodel.coordinator import comp_stops

    # Afrimning slutter 1740: ventilskiftet (1745) tæller ikke; stoppet 4 min. efter genstarten (1980) er en kort kørsel
    rows = {"c": [(0, "on"), (1745, "off"), (1755, "on"), (1980, "off")], "d": [(0, "off"), (1500, "on"), (1740, "off")]}
    assert comp_stops(rows, "c", None, "d", 1800) == [{"t": 1980, "run": 225, "ret0": None, "df": "efter"}]
    # 24/11 01:54: kompressoren kørte videre gennem afrimningen (intet ventilstop), men opstarten efter afrimningen stoppede
    rows = {"c": [(0, "on"), (2300, "off")], "d": [(0, "off"), (1500, "on"), (1740, "off")], "r": [(0, "27.8")]}
    assert comp_stops(rows, "c", None, "d", 1800, "r") == [{"t": 2300, "run": 560, "ret0": 27.8, "df": "efter"}]
    # Varmt vand slutter 2000: stop 100 s efter tæller ikke, stop 300 s efter tæller (lang kørsel)
    rows = {"c": [(0, "off"), (900, "on"), (2100, "off")], "w": [(0, "off"), (1000, "on"), (2000, "off")]}
    assert comp_stops(rows, "c", "w", None, 1800) == []
    rows["c"][2] = (2300, "off")
    assert comp_stops(rows, "c", "w", None, 1800) == [{"t": 2300, "run": 1400, "ret0": None, "df": None}]
    # Udfald: »utilgængelig« → »tændt« er ingen ny start; længden er ukendt (tændt før data)
    rows = {"c": [(0, "on"), (1900, "unavailable"), (1920, "on"), (2500, "off")], "d": [(0, "off"), (1900, "unavailable"), (1930, "off")]}
    assert comp_stops(rows, "c", None, "d", 1800) == [{"t": 2500, "run": None, "ret0": None, "df": None}]


def test_start_lift_learning() -> None:
    """Startløftet læres af korte kørsler (målet dengang − returen ved start + 1 K) og rundes op; standarden rundes som før."""
    from custom_components.varmemodel.coordinator import learn_start_k, start_flow

    k = learn_start_k(3.0, [{"ret0": 24.2, "mål": 27.0}], 3.0)  # 24/11 12:22: mål 27, retur 24,2 → stop efter 6 min.
    assert k == 3.8
    k = learn_start_k(k, [{"ret0": 24.2, "mål": 28.0}], 3.0)  # 12:33: mål 28 → stop igen
    assert k == 4.8
    assert learn_start_k(k, [{"ret0": None, "mål": 28.0}], 3.0) == 4.8 and learn_start_k(2.0, [], 3.0) == 3.0
    assert learn_start_k(3.0, [{"ret0": 20.0, "mål": 40.0}], 3.0) == 10.0  # loft
    assert start_flow(24.2, 4.8, 3.0, 20.0) == 29.0  # lært løft: 29,0 → 29 (rundes op)
    assert start_flow(21.5, 3.0, 3.0, 20.0) == 24.0 and start_flow(23.5, 4.0, 3.0, 20.0) == 28.0  # standard: 24,5 → 24; lært: 27,5 → 28
    assert start_flow(None, 4.8, 3.0, 20.0) is None and start_flow(10.0, 3.0, 3.0, 20.0) == 20.0


async def test_low_flow_short_run_learns_lift_not_search(ha: HomeAssistant) -> None:
    """Kort kørsel: startløftet læres af målet, der stod i varmepumpen ved stoppet (Varmemodels egne skrivninger) − returen
    + 1 K – én gang pr. stop. Søgningens mål hæves ikke (det er opstarten, ikke rummene, der kræver mere). Stop efter længere
    drift hæver som før efter en halv time; en start, der kommer igennem opstarten, sænker løftet 0,25."""
    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    c._low_rooms_sync = lambda _s: [{"navn": "Gang", "margen": 0.2, "tendens": 0.0, "om_3t": 0.2}]  # noqa: SLF001
    stops: list = []
    c._comp_stops_sync = lambda _s, _since: [dict(x) for x in stops]  # noqa: SLF001
    _exp(hs, 24.0)
    assert await c._low_flow(s, hs, 35.0) == 24.0  # erfaringen
    now = time.time()
    c.air[f"flow:{s.sid}"] = {"hist": [[now - 600, 26.0], [now - 30, 29.0]]}  # 26 ved stoppet, 29 skrevet bagefter
    stops[:] = [{"t": now - 60, "run": 280.0, "ret0": 21.5, "df": None}]
    assert await c._low_flow(s, hs, 35.0) == 24.0  # søgningens mål uændret
    assert hs["start_k"] == 5.5 and hs["start_short"] == 1 and hs["low_stops"] == 0  # 26 − 21,5 + 1
    assert await c._low_flow(s, hs, 35.0) == 24.0 and hs["start_k"] == 5.5 and hs["start_short"] == 1  # samme stop én gang
    v = c.flow_search(s)
    assert v["startløft"] == 5.5 and v["korte_kørsler"] == 1 and v["sidste_korte"]["mål"] == 26.0
    # Stop efter længere drift (efter sidste ændring af målet): et helt nyt stop dømmes ikke endnu (varmt vand kan nå at
    # melde tændt – så var det skiftet til varmt vand); derefter venter søgningen en halv time, så +1
    short_stop = dict(stops[0])
    stops[:] = [short_stop, {"t": time.time() - 5, "run": 3600.0, "ret0": 22.0, "df": None}]
    hs["low_t"] = time.time() - 10
    assert await c._low_flow(s, hs, 35.0) == 24.0 and hs["low_status"] == "holder" and hs["low_stops"] == 0
    stops[1]["t"] = time.time() - 130
    hs["low_t"] = time.time() - 140
    assert await c._low_flow(s, hs, 35.0) == 24.0 and hs["low_status"] == "hæver" and hs["low_stops"] == 1
    hs["low_t"] -= 1800
    assert await c._low_flow(s, hs, 35.0) == 25.0 and "længere drift" in hs["low_why"]
    # Ny start: på erfaringen, som stoppet efter længere drift har hævet til 25 °C (0.49.0); løftet nævnes
    stops[:] = []
    hs.update(start_t=time.time() - 1500, start_short=0, start_ok=False, short_seen=hs["short_seen"] - 3600)  # den korte kørsel lå før denne start
    assert await c._low_flow(s, hs, 35.0, pre_start=True) == 25.0 and "opstartsløft retur + 5.5 °C" in hs["low_why"]
    hs["comp_since"] = time.time() - 1300  # kørt 21 min. siden starten uden kort kørsel
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 5.25 and hs["start_ok"] is True
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 5.25  # kun én gang pr. start


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_partial_floor_hour_runs_the_plans_flow(ha: HomeAssistant) -> None:
    """0.68.0: er kun en del af gulvet åbent i timen, står planens fremløb i varmepumpen – den del tager først varmepumpens
    laveste effekt ved et højere fremløb end søgningens mål, som er lært med hele gulvet. Stopværnet må følge lidt over
    planens fremløb, og søgningen lærer intet imens: hverken op (et koldt rum) eller ned (timerne tæller ikke som holdt)."""
    from custom_components.varmemodel.const import EXP_SETTLE_S, EXP_UP_AFTER_S, PART_GUARD_K

    c, s = await _lv_entry(ha)
    s.conf.update(compressor="binary_sensor.komp", defrost="binary_sensor.afrim", dhw="binary_sensor.vv", flow_temp="sensor.frem")
    for eid, v in (("binary_sensor.afrim", "off"), ("binary_sensor.vv", "off"), ("sensor.frem", "33.0"), ("binary_sensor.komp", "on")):
        ha.states.async_set(eid, v)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    hs.update(low_loft=34.0, comp_on_t=time.time() - 3600)
    _exp(hs, 32.0)  # erfaringen for hele gulvet ved udetemperaturen
    rooms = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    c._low_rooms_sync = lambda _s: [dict(x) for x in rooms]  # noqa: SLF001
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    c.commands[s.sid] = {}
    part = [{"flow": 36.0, "blocked": False, "heat_kw": 3.2, "åben": 0.56}]
    await c._flow_apply(s, part, False)  # noqa: SLF001
    assert calls == [36.0] and hs["low"] == 32.0 and hs["low_part"] == {"åben": 0.56, "flow": 36.0}
    txt = c.flow_search(s)["tekst"]
    assert "Kun 56 % af gulvet er åbent: 36 °C" in txt and c.flow_search(s)["mål_nu"] == 36.0
    # stopværnet: fremløbet løber fra målet – værnet følger op til planens fremløb + PART_GUARD_K, ikke længere
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 36, "min_temp": 20, "max_temp": 45})
    ha.states.async_set("sensor.frem", "42.5")
    await c._flow_apply(s, part, False)  # noqa: SLF001
    assert calls[-1] == 36.0 + PART_GUARD_K and hs["guard"]["grund"] == "stopværn"
    ha.states.async_set("sensor.frem", "36.5")
    # ingen læring imens: timerne tæller ikke som holdt, og et koldt rum hæver ikke erfaringen for hele gulvet
    e = hs["exp"]["-5"]
    e["since"] -= EXP_SETTLE_S + 5
    hs["low_tick"] = time.time() - 600
    assert await c._low_flow(s, hs, 34.0) == 32.0 and e["held_s"] == 0  # noqa: SLF001
    rooms[:] = [{"navn": "Stue", "margen": -0.3, "tendens": -0.05, "om_3t": -0.45}]
    await c._low_flow(s, hs, 34.0)  # noqa: SLF001 – under grænsen: tiden begynder
    hs["under_since"]["Stue"] -= EXP_UP_AFTER_S + 5
    hs["low_t"] -= EXP_UP_AFTER_S
    assert await c._low_flow(s, hs, 34.0) == 32.0 and e["v"] == 32.0 and hs["low_status"] == "holder"  # noqa: SLF001
    # hele gulvet åbent igen: søgningens mål gælder, og nu tæller det kolde rum
    await c._flow_apply(s, [{"flow": 32.0, "blocked": False, "heat_kw": 3.2}], False)  # noqa: SLF001
    assert "low_part" not in hs and e["v"] == 33.0 and "Kun" not in c.flow_search(s)["tekst"]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_guard_start_lift_and_anti_stop(ha: HomeAssistant) -> None:
    """Varmemodel bestemmer start og stop: opstartsløft (kompressoren står, lige startet, under/efter afrimning), stopværn
    under drift (målet højst 2 °C under fremløbet), intet ved varmt vand; skrives straks efter et skift, aldrig over loftet."""
    from homeassistant.core import State

    c, s = await _lv_entry(ha)
    s.conf.update(compressor="binary_sensor.komp", defrost="binary_sensor.afrim", dhw="binary_sensor.vv", flow_temp="sensor.frem")
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    hs["start_k"] = 5.1
    for e, v in (("binary_sensor.afrim", "off"), ("binary_sensor.vv", "off"), ("sensor.frem", "30.0"), ("binary_sensor.komp", "off")):
        ha.states.async_set(e, v)
    assert c._guard_value(s, hs) == (27.0, "opstart")  # retur 21,5 + 5,1 = 26,6 → 27
    ha.states.async_set("binary_sensor.komp", "on")
    hs["comp_on_t"] = time.time() - 300
    assert c._guard_value(s, hs) == (28.0, "stopværn")  # opstart 27, men fremløbet 30 − 2 = 28 er højere
    hs["comp_on_t"] = time.time() - 1500
    ha.states.async_set("sensor.frem", "27.0")
    assert c._guard_value(s, hs) == (25.0, "stopværn")  # drift: kun stopværn
    hs["df_off_t"] = time.time() - 120
    assert c._guard_value(s, hs) == (27.0, "opstart")  # lige efter afrimning: opstart igen, intet stopværn endnu
    hs["df_off_t"] = 0
    ha.states.async_set("binary_sensor.vv", "on")
    assert c._guard_value(s, hs) == (None, None)
    ha.states.async_set("binary_sensor.vv", "off")
    hs["dhw_off_t"] = time.time() - 100
    assert c._guard_value(s, hs) == (None, None)  # lige efter varmt vand
    hs["dhw_off_t"] = 0
    # _flow_apply skriver værnet oven på søgningens mål – aldrig over loftet
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    c._low_rooms_sync = lambda _s: []  # noqa: SLF001
    c._comp_stops_sync = lambda _s, _since: []  # noqa: SLF001
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 24, "min_temp": 20, "max_temp": 45})
    hs.update(low=24.0, low_t=time.time(), start_t=time.time() - 3000, low_loft=34.0)
    ha.states.async_set("binary_sensor.komp", "off")
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert calls[-1] == 27.0 and hs["guard"] == {"mål": 27.0, "grund": "opstart"}
    v = c.flow_search(s)
    assert v["mål_nu"] == 27.0 and v["mål"] == 24.0 and v["tekst"].startswith("Opstartsløft: 27 °C (søgningens 24 °C)")
    assert v["mål_vp"] == 24.0 and v["mål_kl"] is not None  # varmepumpen står endnu på 24 (testens service ændrer ikke tilstanden)
    hs["low_loft"] = 26.0
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 27, "min_temp": 20, "max_temp": 45})
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert calls[-1] == 26.0  # loftet
    # Et rigtigt skift på kompressoren noteres og skriver straks; et Modbus-udfald er intet skift
    hs["low_loft"] = 34.0
    ev = lambda o, n: type("E", (), {"data": {"entity_id": "binary_sensor.komp", "old_state": State("binary_sensor.komp", o),  # noqa: E731
                                                "new_state": State("binary_sensor.komp", n)}})()
    c._on_hydro_state(ev("unavailable", "on"))
    assert "comp_on_t" not in hs or hs["comp_on_t"] < time.time() - 1000
    c._on_hydro_state(ev("on", "off"))
    assert time.time() - hs["comp_off_t"] < 5 and s.sid in c._refresh_pending  # noqa: SLF001
    c.settings[f"{s.sid}.flow_control"] = True
    h0 = int(time.time() // 3600 * 3600)
    c.plans[s.sid] = {"hours": [{"ts": h0, "heat_kw": 3.0, "flow": 30.0, "blocked": False}]}
    c._notify()  # noqa: SLF001 – en baggrundsopgave kan ramme netop her, så planen skal være hel
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 24, "min_temp": 20, "max_temp": 45})
    await c._flow_refresh(s.sid)
    assert calls[-1] == 27.0 and s.sid not in c._refresh_pending  # noqa: SLF001
    # Startvagt (0.89.3): varme bestilt, men kompressoren er ikke startet efter 10 min. (vandet er for tæt på målet) – målet
    # hæves 1 °C ad gangen, også over søgningens loft, til den starter. Inden for de 10 min. sker intet
    hs.update(low_loft=27.0, comp_off_t=time.time() - 7200)
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 27, "min_temp": 20, "max_temp": 45})
    c._heat_since = lambda _st: time.time() - 300  # noqa: SLF001
    n0 = len(calls)
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert len(calls) == n0 and "start_wait" not in hs
    c._heat_since = lambda _st: time.time() - 1300  # noqa: SLF001
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert calls[-1] == 28.0 and hs["guard"] == {"mål": 28.0, "grund": "kompressoren er ikke startet"}
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 28, "min_temp": 20, "max_temp": 45})
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert calls[-1] == 28.0  # højst 1 °C pr. 5 min.
    hs["start_wait"]["t"] -= 400
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert calls[-1] == 29.0
    # kompressoren starter: vagten slipper, og de almindelige værn gælder igen
    ha.states.async_set("binary_sensor.komp", "on")
    hs["comp_on_t"] = time.time()
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False}], False)
    assert "start_wait" not in hs


def test_next_replan() -> None:
    """Næste planlægning (minut 2, 17, 32, 47) på eller efter et tidspunkt – til »→ 35 °C kl. 13:47«."""
    from datetime import datetime

    from custom_components.varmemodel.coordinator import _next_replan

    loc = dt_util.get_default_time_zone()
    t = lambda h, m, sec=0: datetime(2026, 11, 24, h, m, sec, tzinfo=loc).timestamp()  # noqa: E731
    assert _next_replan(t(13, 33, 10)) == t(13, 47) and _next_replan(t(13, 47)) == t(13, 47)
    assert _next_replan(t(13, 50)) == t(14, 2) and _next_replan(t(23, 48)) == datetime(2026, 11, 25, 0, 2, tzinfo=loc).timestamp()


def test_quarter_block_counts() -> None:
    """Blokerede kvarterer tælles pr. time; mindst 2 i en time = blokeret i planen."""
    from datetime import datetime, timezone

    from custom_components.varmemodel.coordinator import quarter_block_counts

    items = ["2026-11-24T06:30:00+01:00", "2026-11-24T06:45:00+01:00", "2026-11-24T10:00:00+01:00"]
    c = quarter_block_counts(items, lambda s: datetime.fromisoformat(s))
    h6 = int(datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc).timestamp())
    h10 = int(datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc).timestamp())
    assert c[h6] == 2 and c[h10] == 1


def test_over_cap_quarters_and_eds_prices() -> None:
    """Kvarterer over prisloftet (strengt over) og antal pr. time; Energi Data Services prisliste (»hour« som datetime,
    »price«) læses som kvarterspriser, mens lister med rene tal og tarif-ordbogen springes over."""
    from datetime import datetime, timezone

    from custom_components.varmemodel.coordinator import over_cap_quarters, quarter_counts
    from custom_components.varmemodel.inputs import hourly_prices, quarter_prices

    h = int(datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc).timestamp())
    q = {h: 3.9, h + 900: 4.0, h + 1800: 4.01, h + 2700: 4.2, h + 3600: 5.0}
    assert over_cap_quarters(q, 4.0) == {h + 1800, h + 2700, h + 3600}
    assert quarter_counts({h + 1800, h + 2700, h + 3600}) == {h: 2, h + 3600: 1}
    eds = {"raw_today": [{"hour": datetime.fromtimestamp(h + j * 900, timezone.utc), "price": 1.5 + j / 100} for j in range(8)],
           "raw_tomorrow": None, "today": [1.5, 1.51], "tariffs": {"additional_tariffs": {"elafgift": 0.01}, "tariffs": {"0": 0.14}}}
    qp = quarter_prices(eds, None, lambda s: None)
    assert len(qp) == 8 and qp[h] == 1.5 and abs(qp[h + 7 * 900] - 1.57) < 1e-9
    hp = hourly_prices(eds, None, lambda s: None)
    assert abs(hp[h] - 1.515) < 1e-9 and abs(hp[h + 3600] - 1.555) < 1e-9


def test_wind_forecast_and_loss_factor() -> None:
    """Vejrudsigtens vind i m/s fra vejr-entitetens enhed, og varmetabets faktor: 1 ved kalibreringens middelvind,
    over 1 i blæst, under 1 i stille vejr, begrænset til 0,85–1,25; uden vind 1."""
    from datetime import datetime, timezone

    from custom_components.varmemodel.inputs import hourly_wind, to_ms, wind_loss_factor

    assert to_ms(36.0, "km/h") == 10.0 and to_ms(10.0, "m/s") == 10.0 and abs(to_ms(10.0, "mph") - 4.4704) < 1e-9
    assert abs(to_ms(19.44, "kn") - 10.0) < 1e-9 and abs(to_ms(4.0, "Beaufort") - 6.688) < 1e-3
    assert to_ms(10.0, "furlongs") is None and to_ms(None, "km/h") is None
    h = int(datetime(2026, 12, 9, 12, tzinfo=timezone.utc).timestamp())
    items = [{"datetime": datetime.fromtimestamp(h + k * 3600, timezone.utc).isoformat(), "temperature": 1.0, "wind_speed": 18.0 * k}
             for k in range(3)] + [{"datetime": "x", "wind_speed": 5.0}, {"datetime": datetime.fromtimestamp(h, timezone.utc).isoformat()}]
    fw = hourly_wind(items, lambda s: datetime.fromisoformat(s) if s[0] == "2" else None, "km/h")
    assert fw == {h: 0.0, h + 3600: 5.0, h + 7200: 10.0}
    assert wind_loss_factor(4.0, 3.0, 4.0) == 1.0 and wind_loss_factor(None, 3.0, 4.0) == 1.0
    assert abs(wind_loss_factor(10.0, 3.0, 4.0) - 1.3 / 1.12) < 1e-9 and abs(wind_loss_factor(0.0, 3.0, 4.0) - 1 / 1.12) < 1e-9
    assert wind_loss_factor(30.0, 3.0, 4.0) == 1.25 and wind_loss_factor(0.0, 8.0, 10.0) == 0.85


def test_red_spans_with_quarters() -> None:
    """Røde perioder samles fra kvarterer, og en start i et rødt kvarter flyttes til periodens slut (rød 10:00–10:15 → 10:15)."""
    from datetime import datetime

    from custom_components.varmemodel.coordinator import after_red, quarter_starts, spans_from_quarters

    items = ["2026-11-24T06:30:00+01:00", "2026-11-24T06:45:00+01:00", "2026-11-24T10:00:00+01:00", "x"]
    qs = quarter_starts(items, lambda s: datetime.fromisoformat(s) if s[0] == "2" else None)
    t = lambda h, m: int(datetime.fromisoformat(f"2026-11-24T{h:02d}:{m:02d}:00+01:00").timestamp())  # noqa: E731
    hours = {t(7, 0) + j * 900 for j in range(12)}  # timeplanens røde timer 07–10
    spans = spans_from_quarters(qs | hours)
    assert spans == [(t(6, 30), t(10, 15))]
    assert after_red(t(10, 0), spans) == t(10, 15) and after_red(t(10, 15), spans) == t(10, 15) and after_red(t(6, 0), spans) == t(6, 0)
    assert spans_from_quarters(set()) == []


async def test_varsel_urgent_only(ha: HomeAssistant) -> None:
    """Rum-beskeden er en nødbesked: kun et nyt, usædvanligt problem, der begynder inden for 3 timer – højst én pr. 6 timer,
    ingen gentagelser. Problemer længere ude dækkes af døgnets besked om lange røde dage."""
    c, s = await _lv_entry(ha)
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda e: events.append(e.data))
    now = time.time()
    h = int(now // 3600 * 3600)
    prob = {"rum": "Gang", "ts": h + 9 * 3600, "temp": 19.7, "grænse": 20.0, "under": 0.3, "fra_ts": h + 5 * 3600, "blokeret": True}
    plan = {"problems": [dict(prob)], "warnings": ["behovet kan ikke dækkes i de frie timer"], "flow_raise": 5.0}
    c.red_spans = [(h + 3600, h + 10 * 3600)]

    async def run() -> None:
        c._varsel_all({s.sid: plan}, now)  # noqa: SLF001
        await ha.async_block_till_done()
    await run()
    assert events == []  # begynder om 4–5 timer: ingen nødbesked
    # et problem, der allerede er begyndt (fx midt i en blokering), giver heller ingen besked – intet kan gøres (0.45.0)
    plan["problems"] = [dict(prob, fra_ts=h - 1800)]
    await run()
    assert events == [] and not c.air.get(f"varsel:{s.sid}", {}).get("rum")
    plan["problems"] = [dict(prob, fra_ts=h + 2 * 3600)]
    await run()
    assert len(events) == 1 and events[0]["nye"] == ["Gang"] and events[0]["titel"] == "Varme: problem inden for 3 timer"
    t = events[0]["tekst"]
    assert t.startswith("Luft-vand:\n- Gang 19,7 °C") and "Blokeret" in t and "kan ikke dække behovet" in t and "hæver allerede fremløbet 5 °C" in t
    assert events[0]["kort"].startswith("Gang under grænsen fra")
    await run()
    assert len(events) == 1  # samme problem: ingen ny besked
    plan["problems"].append(dict(prob, rum="Stue", fra_ts=h + 2 * 3600))
    await run()
    assert len(events) == 1  # nyt rum, men under 6 timer siden sidste besked
    c.air["varsel"]["t"] = now - 7 * 3600
    await run()
    assert len(events) == 2 and events[1]["nye"] == ["Stue"]


async def test_varsel_only_unusual(ha: HomeAssistant) -> None:
    """Kun det usædvanlige: et rum, der plejer at dykke (fx 1,2 °C under på en almindelig dårlig dag), giver ingen besked for
    et sædvanligt dyk – kun når planen forudser mindst 0,3 °C koldere end det. Et rum, der plejer at holde sig over, varsles."""
    c, s = await _lv_entry(ha)
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda e: events.append(e.data))
    now = time.time()
    h = int(now // 3600 * 3600)
    c.air[f"varsel:{s.sid}"] = {"base": {"Værelse": -1.2, "Gang": 0.4}}

    def p(rum: str, temp: float) -> dict:
        g = 19.5 if rum == "Værelse" else 20.0
        return {"rum": rum, "ts": h + 7200, "temp": temp, "grænse": g, "under": round(g - temp, 2), "fra_ts": h + 3600, "blokeret": True}
    c._varsel_all({s.sid: {"problems": [p("Værelse", 18.5)]}}, now)  # noqa: SLF001 – 1,0 under: sædvanligt
    await ha.async_block_till_done()
    assert events == []
    c._varsel_all({s.sid: {"problems": [p("Værelse", 17.9)]}}, now)  # noqa: SLF001 – 1,6 under: usædvanligt
    await ha.async_block_till_done()
    assert len(events) == 1 and "normalt ned til 18,3" in events[0]["tekst"]
    c.air["varsel"]["t"] = now - 7 * 3600
    c._varsel_all({s.sid: {"problems": [p("Værelse", 17.9), p("Gang", 19.7)]}}, now)  # noqa: SLF001 – Gang plejer at holde sig over
    await ha.async_block_till_done()
    assert len(events) == 2 and events[1]["nye"] == ["Gang"]


async def test_varsel_one_message_for_the_house(ha: HomeAssistant, entry: MockConfigEntry) -> None:
    """Én samlet besked for alle varmekilder (ikke én pr. kilde)."""
    c = entry.runtime_data
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda e: events.append(e.data))
    now = time.time()
    h = int(now // 3600 * 3600)
    srcs = list(c.sources.values())
    assert len(srcs) == 2
    plans = {x.sid: {"problems": [{"rum": f"Rum {i}", "ts": h + 7200, "temp": 19.0, "grænse": 20.0, "under": 1.0, "fra_ts": h + 3600,
                                   "blokeret": True}]} for i, x in enumerate(srcs)}
    c._varsel_all(plans, now)  # noqa: SLF001
    await ha.async_block_till_done()
    assert len(events) == 1 and all(f"{x.name}:" in events[0]["tekst"] for x in srcs) and len(events[0]["problemer"]) == 2


async def test_red_day_message(ha: HomeAssistant) -> None:
    """Lang rød dag (brugerens regel): over 8 røde timer i et døgn (talt pr. kvarter) → én besked for døgnet med de røde perioder
    og planens laveste temperaturer; ikke ved første kørsel (kendte dage), ikke to gange, ikke under 8 timer; døgnets rum får
    ikke en nødbesked bagefter."""
    from datetime import datetime, timedelta

    from custom_components.varmemodel.coordinator import spans_from_quarters

    c, s = await _lv_entry(ha)
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda e: events.append(e.data))
    loc = dt_util.get_default_time_zone()
    d1 = (dt_util.now() + timedelta(days=1)).date()
    q = lambda hh, mm: int(datetime(d1.year, d1.month, d1.day, hh, mm, tzinfo=loc).timestamp())  # noqa: E731
    c._red_q = set(range(q(6, 30), q(10, 15), 900)) | set(range(q(14, 0), q(21, 15), 900))  # noqa: SLF001 – 11 røde timer
    c.red_spans = spans_from_quarters(c._red_q)  # noqa: SLF001
    plan = {"problems": [{"rum": "Gang", "ts": q(21, 0), "temp": 18.9, "grænse": 20.0, "under": 1.1, "fra_ts": q(17, 0), "blokeret": True}]}
    now = time.time()

    async def run() -> None:
        c._red_day_msg({s.sid: plan}, now)  # noqa: SLF001
        c._varsel_all({s.sid: plan}, now)  # noqa: SLF001
        await ha.async_block_till_done()
    red = c._red_q  # noqa: SLF001
    c._red_q = set()  # noqa: SLF001 – lige efter en genstart: ingen røde data endnu → første kørsel venter
    await run()
    assert events == [] and "dage" not in c.air.get("varsel", {})
    c._red_q = red  # noqa: SLF001
    await run()
    assert events == [] and d1.isoformat() in c.air["varsel"]["dage"]  # første kørsel: kendt dag, ingen besked
    c.air["varsel"] = {"dage": []}
    await run()
    assert len(events) == 1 and events[0]["titel"] == "Varme: lang rød dag i morgen" and events[0]["røde_timer"] == 11
    assert events[0]["tekst"].startswith("I morgen: 11 røde timer (06:30–10:15, 14:00–21:15).\n\nPlanen forventer:\n- Gang 18,9 °C")
    assert events[0]["kort"] == "11 røde timer (06:30–10:15, 14:00–21:15). 1 rum under grænsen – værst Gang 18,9 °C."
    await run()
    assert len(events) == 1  # én gang pr. døgn
    c.air["varsel"] = {"dage": []}
    c.air[f"varsel:{s.sid}"] = {}
    c._red_q = set(range(q(14, 0), q(21, 45), 900))  # noqa: SLF001 – 7,75 timer
    await run()
    assert len(events) == 1  # under 8 timer: ingen dagsbesked (og Gang begynder ikke inden for 3 timer)


async def test_the_scoreboard_reads_the_heater_and_mends_days_that_were_cut(ha: HomeAssistant) -> None:
    """0.97.0: elpatronens tæller lægges i lageret time for time og tæller med i gårsdagens kroner. Et døgn, der blev skåret over
    af beskæringen, regnes igen af timestatistikken – med sine tællere (starter), som lageret stadig har."""
    from datetime import datetime as _dt
    from unittest.mock import patch

    from custom_components.varmemodel.const import DOMAIN as D
    from custom_components.varmemodel.sensor import ScoreboardSensor

    c, sid = await _one_room(ha)
    s = c.sources[sid]
    heater = er.async_get(ha).async_get_or_create("sensor", D, c._own_uid(s, "dhw_heater_energy")).entity_id  # noqa: SLF001
    el = s.eid("electricity_energy")
    mid = int(dt_util.start_of_local_day().timestamp())
    led = c.ledger
    led["h"].clear()
    led["d"].clear()
    for k in range(-24 * 3, 0):  # lagerets timer: tre døgn
        led["h"][str(mid + k * 3600)] = {"s": {sid: {"p": 1.0, "pe": 0.3, "pr": 2.0, "b": False}}, "r": {}}
    cut = _dt.fromtimestamp(mid - 86400 * 5 + 7200, dt_util.get_default_time_zone()).date().isoformat()
    led["d"][cut] = {"s": {sid: {"st": 4, "w": 9}}, "sc": {"dato": cut, "kilder": {s.name: {"c": None, "bestilt": 0.4, "leveret": 0.4, "heat": True,
                     "timer": 1, "starter": 4, "skrivninger": 9, "døgn": 1}}, "rum": {}, "gd": 0.6, "gd_n": 1}}

    def stats(_h, start, end, ids, _p, _u, types):
        ts = range(int(start.timestamp() // 3600 * 3600), int(end.timestamp()), 3600)
        val = {el: 0.5, heater: 0.25, "sensor.pris": 2.0, "sensor.ude": 5.0, "sensor.rum_1": 20.4}
        return {e: [{"start": t, "change": val.get(e), "mean": val.get(e), "state": val.get(e)} for t in ts] for e in ids}

    with patch("custom_components.varmemodel.board.statistics_during_period", side_effect=stats):
        await c.async_ledger_hours()
    y = c.board_view["i_går"]["kilder"][s.name]
    assert y["el_kwh"] == 12.0 and y["kr"] == 24.0 and y["elpatron"] == {"el_kwh": 6.0, "kr": 12.0, "døgn": 1}
    assert ScoreboardSensor(c).native_value == 36.0
    mended = led["d"][cut]["sc"]
    assert mended["bf"] == 2 and mended["kilder"][s.name]["c"]["el"] == 12.0 and mended["kilder"][s.name]["starter"] == 4
    assert mended["kilder"][s.name]["elpatron"]["el"] == 6.0 and mended["rum"]["Stue"]["lo"] == 0.4


async def test_the_plan_knows_how_much_of_the_hour_is_left(ha: HomeAssistant, monkeypatch) -> None:
    """0.98.0: står varmepumpen stille midt i timen, kan planen kun lægge resten af timen – kører den, er intet tabt."""
    from custom_components.varmemodel import coordinator as co

    c, sid = await _one_room(ha)
    asked = []
    monkeypatch.setattr(co, "hour_left", lambda now, h0, on: asked.append((round(now - h0), on)) or (0.25 if on is None else 1.0))
    c.commands[sid] = {"on": False, "since_onoff": time.time() - 7200, "last_change": time.time() - 7200}
    await c.async_replan()
    assert c.plan_inputs[sid][0][0].left == 0.25 and all(h.left == 1.0 for h in c.plan_inputs[sid][0][1:])
    assert asked[-1][1] is None and 0 <= asked[-1][0] < 3600
    since = time.time() - 5400
    c.commands[sid] = {"on": True, "since_onoff": since, "last_change": since}
    await c.async_replan()
    assert asked[-1][1] == since and c.plan_inputs[sid][0][0].left == 1.0


async def test_changed_settings_and_new_versions_are_logged_with_their_effect(ha: HomeAssistant) -> None:
    """0.99.0 (brugeren 20/12-2026: »så det er modellen og ikke dig«): en ændret indstilling og en ny udgave står i loggen med
    fra og til, på dansk, og måles før/efter på måletavlens døgn – samlet pr. dato og varmekilde med kalenderens tiltag."""
    from custom_components.varmemodel.sensor import MeasuresSensor

    c, sid = await _one_room(ha)
    s = c.sources[sid]
    assert not c.changes
    await c.async_set_setting("comfort_offset", 0.5)
    await c.async_set_priority("comfort")
    await c.async_set_flag("im_cold", True)  # en handling med udløb er ikke en indstilling
    assert [(x["hvad"], x["fra"], x["til"], x["kilde"]) for x in c.changes] == [
        ("Rum må svinge over gulvet med", c.changes[0]["fra"], 0.5, None), ("Prioritet", c.changes[1]["fra"], "comfort", None)]
    r = c.rooms_cfg[0]
    c.settings[f"{r['subentry_id']}.room_floor"] = 21.0
    c.settings[f"{sid}.circulation_stop"] = True
    await c._save()  # noqa: SLF001
    assert [(x["hvad"], x["kilde"]) for x in c.changes[2:]] == [("Stue: gulv", s.name), (c.changes[3]["hvad"], s.name)] and c.changes[3]["hvad"][0].isupper()
    data = await c.store.async_load()
    assert len(data["changes"]) == 4 and data["sw_seen"] == c._sw  # noqa: SLF001
    # en ny udgave ved næste start
    c.changes.clear()
    c._note_version("0.1.0")  # noqa: SLF001
    assert [(x["art"], x["fra"], x["til"]) for x in c.changes] == [("udgave", "0.1.0", c._sw)]  # noqa: SLF001
    # virkningen: loggen flyttes ti døgn tilbage, og måletavlen får døgn på begge sider
    day = lambda i: (dt_util.now().date() - timedelta(days=i)).isoformat()  # noqa: E731
    c.changes[0]["t"] = time.time() - 10 * 86400
    raw = {"kilder": {s.name: {"c": {"el": 10.0, "kr": 20.0, "el_snit": 24.0, "el_billigst": 16.0}, "bestilt": 40.0, "leveret": 38.0, "timer": 24}},
           "rum": {}, "gd": 10.0, "gd_n": 24}
    c.ledger["d"] = {day(i): {"sc": {**raw, "gd": 10.0 + i % 3}} for i in range(1, 40)}
    c.measures = [{"navn": "Ny dør", "dato": day(10), "kilde": s.name}]
    c._change_rows()  # noqa: SLF001
    row = MeasuresSensor(c).extra_state_attributes["ændringer"][0]
    assert (row["dato"], row["kilde"], row["tiltag"], row["ændret"]) == (day(10), s.name, ["Ny dør"], [f"Varmemodel 0.1.0 → {c._sw}"])  # noqa: SLF001
    assert row["tavle"]["døgn_efter"] == 9 and row["tavle"]["dom"] in ("kan ses", "kan ikke ses endnu")
    assert MeasuresSensor(c).extra_state_attributes["log"][-1]["hvad"] == "Varmemodel" and "ændringer" in MeasuresSensor._unrecorded_attributes  # noqa: SLF001


async def test_the_log_begins_with_what_the_history_remembers(ha: HomeAssistant, monkeypatch) -> None:
    """Første gang er loggen ikke tom: Home Assistants historik for Varmemodels egne indstillinger lægges ind, og de ændringer,
    der allerede er noteret, står efter dem. En handling (»jeg fryser«) og et udfald er ikke ændringer."""
    from homeassistant.core import State

    from custom_components.varmemodel import changelog

    c, sid = await _one_room(ha)
    now = time.time()
    reg = er.async_get(ha)
    eid = lambda dom, key: next(e.entity_id for e in er.async_entries_for_config_entry(reg, c.entry.entry_id)  # noqa: E731
                                if e.domain == dom and e.unique_id.endswith(key))
    prio, floor = eid("select", "_priority"), eid("number", "room_floor_sensor.rum_1")
    at = lambda e, s, h: State(e, s, last_updated=dt_util.utc_from_timestamp(now - h * 3600))  # noqa: E731
    asked: list[str] = []

    def fake(_h, _a, _b, ids, **_k):  # noqa: ANN001, ANN003, ANN202
        asked.extend(ids)
        return {prio: [at(prio, "economy", 90), at(prio, "unavailable", 60), at(prio, "economy", 59), at(prio, "balance", 50), at(prio, "comfort", 1)],
                floor: [at(floor, "20.0", 90), at(floor, "20.5", 30)]}

    monkeypatch.setattr(changelog.history, "get_significant_states", fake)
    c.changes = [{"t": round(now - 7200), "art": "indstilling", "hvad": "Prioritet", "fra": "balance", "til": "comfort", "kilde": None}]
    await c.seed_changes()
    assert prio in asked and eid("switch", "_im_cold") not in asked
    assert [(x["hvad"], x["fra"], x["til"], x["kilde"]) for x in c.changes] == [
        ("Prioritet", "economy", "balance", None), ("Stue: gulv", "20.0", "20.5", c.sources[sid].name), ("Prioritet", "balance", "comfort", None)]


async def test_the_usual_level_covers_every_room_the_plan_can_report(ha: HomeAssistant) -> None:
    """0.97.0: et rum, der ikke er »med i planen«, men som kilden varmer for, fik ingen sædvanlig dårlig dag – så beskeden »kun det
    usædvanlige« kom om et rum, der altid ligger under sit gulv. Timer, hvor føleren var tavs, tæller ikke med."""
    from unittest.mock import patch

    from homeassistant.components.recorder import get_instance

    c, sid = await _one_room(ha, room={"in_plan": False})
    now = int(time.time() // 3600 * 3600)
    rows = {"sensor.rum_1": [{"start": now - k * 3600, "min": 19.2} for k in range(24, 24 * 9)] + [{"start": now - k * 3600, "min": 12.0} for k in range(24 * 9, 24 * 11)]}
    c.pulse["sensor.rum_1"] = {"v": 1, "r": now, "d": {}, "s": [[now - 24 * 12 * 3600, now - 24 * 9 * 3600 + 3600]], "silent": False}
    with patch("custom_components.varmemodel.coordinator.statistics_during_period", return_value=rows):
        base = await get_instance(ha).async_add_executor_job(c._room_base_sync, c.sources[sid])  # noqa: SLF001
    assert base == {"Stue": -0.8}


async def test_large_attributes_are_kept_out_of_the_history(ha: HomeAssistant) -> None:
    """Attributter over 16 KB gemmer Home Assistant ikke – og skriver en advarsel hver gang. De store lister holdes ude."""
    from custom_components.varmemodel.sensor import MeasuresSensor, ScoreboardSensor

    c, _sid = await _one_room(ha)
    assert "tiltag" in MeasuresSensor._unrecorded_attributes and {"døgn", "uge"} <= ScoreboardSensor._unrecorded_attributes  # noqa: SLF001
    c.runs = [{"at": 1_700_000_000}]
    assert MeasuresSensor(c).extra_state_attributes["beregnet"].startswith("2023-11-14")  # kortets »(sidst …)«


def test_usual_margin() -> None:
    """Det sædvanlige: 20 %-fraktilen af døgnenes laveste margen over gulvet; for få døgn eller intet gulv: ukendt."""
    from custom_components.varmemodel.coordinator import usual_margin

    assert usual_margin([19.0, 18.8, 19.2, 19.4, 18.5, 19.1], 19.5) == -0.7
    assert usual_margin([19.0, 18.8, 19.2, 19.4], 19.5) is None and usual_margin([19.0] * 6, None) is None


def _price_items(h0: int, n: int = 24) -> list[dict]:
    from datetime import datetime as _dt

    loc = dt_util.get_default_time_zone()
    return [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(n)]


async def test_replan_waits_for_inputs_after_start(ha: HomeAssistant) -> None:
    """Lige efter en genstart er pris- og blokeringsentiteterne måske ikke gendannet: ingen nødplan, før de er der."""
    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_onoff", "heat", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2,
                        data={**HOUSE, "price_entity": "sensor.pris", "block_now_entity": "sensor.zone_nu", "block_now_states": "rød"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp_onoff"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append(call.data["hvac_mode"]))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c._recent_sync = lambda s, a, b: ({}, {})
    sid = next(iter(c.sources))
    c.settings[f"{sid}.hydro_control"] = True
    await c.async_replan()
    assert not c.plans and calls == []
    assert c.plan_meta["inputs_ok"] is False and c.plan_meta["missing"][0].startswith("venter efter start på sensor.pris")
    assert c._input_wait is not None  # prøver igen om lidt
    # Blokeringen dukker op først (som ved en genstart): stadig ingen plan uden priser
    ha.states.async_set("sensor.zone_nu", "rød", {})
    await ha.async_block_till_done()
    assert not c.plans and calls == []
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    await c.async_replan()
    assert c.plans and c.plan_meta["inputs_ok"] and not c.plan_meta["safety"]
    assert calls == ["off"]  # blokeret nu: varmepumpen slukkes af den rigtige plan
    # Efter ventetiden planlægges der som før uden priser (nødplan)
    ha.states.async_remove("sensor.pris")
    c._started = time.time() - 300
    await c.async_replan()
    assert c.plan_meta["safety"] and c.plan_meta["missing"] == ["priser"]
    c._input_wait and c._input_wait()


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_replan_failure_follows_last_plan(ha: HomeAssistant) -> None:
    """Fejler planlægningen, styres der videre efter den seneste plan: en blokering slukker stadig, og der kommer én besked."""
    from pytest_homeassistant_custom_component.common import async_capture_events

    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.zone_nu", "grøn", {})
    ha.states.async_set("climate.vp_onoff", "heat", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2,
                        data={**HOUSE, "price_entity": "sensor.pris", "block_now_entity": "sensor.zone_nu", "block_now_states": "rød"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp_onoff"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append(call.data["hvac_mode"]))
    events = async_capture_events(ha, "varmemodel_varsel")
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c._recent_sync = lambda s, a, b: ({}, {})
    sid = next(iter(c.sources))
    c.settings[f"{sid}.hydro_control"] = True
    await c._on_replan(dt_util.now())
    assert c.plans[sid]["hours"] and c.plan_meta["inputs_ok"]
    updated = c.plan_meta["updated"]
    calls.clear()

    async def boom() -> None:
        raise RuntimeError("regnefejl")

    c.async_replan = boom
    ha.states.async_set("sensor.zone_nu", "rød", {})  # blokeringen udløser en planlægning, som fejler
    await ha.async_block_till_done()
    assert calls == ["off"]
    assert c.plan_meta["updated"] == updated and c.plan_meta["missing"] == ["fejl: regnefejl"] and not c.plan_meta["inputs_ok"]
    assert not events  # en enkelt fejl giver ingen besked
    c._plan_fail_since = time.time() - 1000
    await c._on_replan(dt_util.now())
    await c._on_replan(dt_util.now())
    await ha.async_block_till_done()
    assert len(events) == 1 and events[0].data["type"] == "drift" and "seneste" in events[0].data["kort"]
    # Planen virker igen: hændelsen er slut, og en ny fejl kan give en ny besked
    del c.async_replan
    await c._on_replan(dt_util.now())
    assert c._plan_fail_since is None and not c.air["varsel"]["drift"]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_onoff_fallback_and_recheck(ha: HomeAssistant) -> None:
    """To tænd/sluk-entiteter: der skrives til den første, der svarer, og en entitet, der stadig viser det modsatte ved
    tjekket, får kommandoen direkte. Svarer ingen under en blokering, prøves der igen."""
    from pytest_homeassistant_custom_component.common import async_capture_events

    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_sky", "heat", {})
    ha.states.async_set("climate.vp_lokal", "heat", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp_sky", "onoff_fallback": "climate.vp_lokal"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append((call.data["entity_id"], call.data["hvac_mode"])))
    events = async_capture_events(ha, "varmemodel_varsel")
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    sid = next(iter(c.sources))
    s = c.sources[sid]
    c.settings[f"{sid}.hydro_control"] = True
    # 1) Blokeret: sluk ad alle veje med det samme (den primære først) – ét skift – og et tjek er sat op
    await c._hydro_apply(s, True, True, [])
    assert calls == [("climate.vp_sky", "off"), ("climate.vp_lokal", "off")] and sid in c._hydro_pending
    flips = c.air[f"hydro:{sid}"]["flips"]
    assert flips == 1
    # 2) Skyen viser slukket, men varmepumpen kører stadig (lokalt): tjekket skriver direkte til den lokale – intet nyt skift
    ha.states.async_set("climate.vp_sky", "off", {})
    calls.clear()
    c._hydro_pending.pop(sid)()
    await c._hydro_apply(s, False, True, [], recheck=True)
    assert calls == [("climate.vp_lokal", "off")] and c.air[f"hydro:{sid}"]["flips"] == flips
    assert c.air[f"hydro:{sid}"]["fallback"]["entiteter"] == ["climate.vp_lokal"]
    # 3) Tredje forgæves tjek giver én besked
    await c._hydro_apply(s, False, True, [], recheck=True)
    assert not events
    await c._hydro_apply(s, False, True, [], recheck=True)
    await c._hydro_apply(s, False, True, [], recheck=True)
    await ha.async_block_till_done()
    assert len(events) == 1 and events[0].data["type"] == "drift" and "tænd/sluk" in events[0].data["titel"]
    # 4) Nu står begge som ønsket: hændelsen er slut
    ha.states.async_set("climate.vp_lokal", "off", {})
    await c._hydro_apply(s, False, True, [], recheck=True)
    assert c.air[f"hydro:{sid}"]["recheck_n"] == 0 and not c.air["varsel"]["drift"]
    # 5) Den primære svarer ikke: tænd via reserven
    ha.states.async_set("climate.vp_sky", "unavailable", {})
    calls.clear()
    await c._hydro_apply(s, True, False, [])
    assert calls == [("climate.vp_lokal", "heat")]
    # 6) Ingen svarer under en blokering: prøv igen om lidt
    ha.states.async_set("climate.vp_lokal", "unknown", {})
    c._hydro_pending.pop(sid, lambda: None)()
    calls.clear()
    await c._hydro_apply(s, True, True, [])
    assert calls == [] and sid in c._hydro_pending
    c._hydro_pending.pop(sid)()


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_hydro_returns_to_heat_mode(ha: HomeAssistant) -> None:
    """Står varmepumpen tændt i en anden tilstand end varme (fx »auto« efter en reserve-styring), sættes den tilbage til
    varme – fremløbsmålet gælder kun dér. Det tæller ikke som et skift."""
    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp", "auto", {"hvac_modes": ["off", "auto", "heat", "cool"]})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append(call.data["hvac_mode"]))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    sid = next(iter(c.sources))
    s = c.sources[sid]
    await c._hydro_apply(s, True, False, [])
    assert calls == ["heat"] and not c.air[f"hydro:{sid}"].get("flips")
    c._hydro_pending.pop(sid)()
    # En entitet uden »heat« blandt sine tilstande røres ikke
    ha.states.async_set("climate.vp", "auto", {"hvac_modes": ["off", "auto"]})
    calls.clear()
    await c._hydro_apply(s, True, False, [])
    assert calls == []


def test_source_state_restores_todays_figures() -> None:
    """Dagens COP-tal gemmes med kilden og vises straks efter en genstart – men kun samme dag."""
    from custom_components.varmemodel.coordinator import SourceState

    s = SourceState(sid="a", name="Kilde", kind="hydronic", conf={})
    s.today = {"cop": 2.5, "kwh_varme": 30.1, "kwh_el": 12.2}
    d = s.as_store()
    s2 = SourceState(sid="a", name="Kilde", kind="hydronic", conf={})
    s2.load(d)
    assert s2.today == s.today
    d["today"]["t"] -= 2 * 86400  # gemt i forgårs: bruges ikke
    s3 = SourceState(sid="a", name="Kilde", kind="hydronic", conf={})
    s3.load(d)
    assert s3.today == {}


async def test_diagnostics_has_replayable_plan_input(ha: HomeAssistant) -> None:
    """Diagnostikken har den seneste plans input uden entitets-id'er, og den kan genkøres til samme plan."""
    import json

    from custom_components.varmemodel.diagnostics import async_get_config_entry_diagnostics
    from custom_components.varmemodel.planner import plan_from_dump

    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c._recent_sync = lambda s, a, b: ({}, {})
    await c.async_replan()
    sid = next(iter(c.sources))
    d = json.loads(json.dumps(await async_get_config_entry_diagnostics(ha, e)))
    pi = d["sources"]["kilde_1"]["plan_input"]
    assert "sensor." not in json.dumps(pi) and pi["hours"][0]["h"] == 0 and len(pi["hours"]) == 24
    p = plan_from_dump(pi)
    assert [x["heat_kw"] for x in p.hours] == [x["heat_kw"] for x in c.plans[sid]["hours"]]


async def test_diagnostics_has_no_names_from_the_setup(ha: HomeAssistant) -> None:
    """0.97.0: filen er lavet til at blive delt – ingen rum-, kilde- eller følernavne, heller ikke som nøgler eller inde i tekster."""
    import json

    from custom_components.varmemodel.diagnostics import async_get_config_entry_diagnostics

    ha.states.async_set("sensor.skur", "9", {"friendly_name": "Skuret bag huset"})
    c, sid = await _one_room(ha, room={"neighbours": ["sensor.skur"]})
    s = c.sources[sid]
    c.rooms["sensor.rum_1"]["extra"].update(neighbours={"Skuret bag huset": {"per_h_k": 0.1}}, neighbours_negative_dropped=["Stue"])
    c.runs = [{"at": 1, "limited": ["Stue: afkøling", "Luft-vand: heat_loss"], "note": "Stuen er ikke et navn"}]
    s.accepted["out_gain"] = {"value": 1, "extra": {"rum": {"Stue": {"pct_pr_grad": 1.0}}}}
    d = await async_get_config_entry_diagnostics(ha, c.entry)
    txt = json.dumps(d, ensure_ascii=False, default=lambda o: getattr(o, "__dict__", str(o)))
    assert "Skuret" not in txt and '"Stue"' not in txt and "Stue:" not in txt and "Luft-vand" not in txt
    assert d["runs"][0]["limited"] == ["rum_1: afkøling", "kilde_1: heat_loss"] and d["runs"][0]["note"] == "Stuen er ikke et navn"
    assert d["rooms_fit"]["rum_1"]["extra"]["sources"] == {"kilde_1": {"now": 0.03, "delayed": 0.02}}
    assert d["rooms_fit"]["rum_1"]["extra"]["neighbours"] == {"nabo_1": {"per_h_k": 0.1}}
    assert d["sources"]["kilde_1"]["accepted"]["out_gain"]["extra"]["rum"] == {"rum_1": {"pct_pr_grad": 1.0}}
    assert c.rooms["sensor.rum_1"]["extra"]["sources"].keys() == {"Luft-vand"}  # huset selv er urørt


def test_day_health_counts_starts_short_runs_and_defrosts() -> None:
    """Dagens driftstal: starter, korte kørsler (stop inden for 20 min. efter start), afrimninger og driftstid."""
    from custom_components.varmemodel.coordinator import day_health

    t0 = 1_000_000.0  # midnat
    rows = {
        "c": [(t0 - 1800, "on"),            # kørte allerede ved midnat (ingen start i dag)
              (t0 + 3600, "off"),            # stop efter lang drift (starten ligger før data: længden er ukendt)
              (t0 + 7200, "on"), (t0 + 7200 + 300, "off"),   # start + kort kørsel (5 min.)
              (t0 + 9000, "unavailable"), (t0 + 9060, "off"),  # Modbus-udfald: intet skift
              (t0 + 10800, "on")],           # start, kører stadig
        "d": [(t0 - 1800, "off"), (t0 + 12000, "on"), (t0 + 12300, "off")],
        "v": [(t0 - 1800, "off")],
    }
    h = day_health(rows, "c", "v", "d", t0, t0 + 14400)
    assert h["starter"] == 2 and h["stop"] == 2 and h["korte_kørsler"] == 1 and h["afrimninger"] == 1 and h["varmt_vand"] == 0
    assert h["drift_min"] == round((3600 + 300 + 3600) / 60)
    assert day_health(rows, "c", None, None, t0, t0 + 14400)["afrimninger"] is None


async def test_low_flow_learns_only_when_its_own_target_is_written(ha: HomeAssistant) -> None:
    """Erfaringen samles kun, når erfaringens eget mål er det, der står i varmepumpen – ikke mens planens forvarmning eller
    et værn (opstart/stopværn) holder det skrevne mål højere (0.49.0)."""
    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    rooms = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    c._low_rooms_sync = lambda _s: [dict(x) for x in rooms]  # noqa: SLF001
    _exp(hs, 24.0)
    assert await c._low_flow(s, hs, 35.0) == 24.0
    e = hs["exp"]["-5"]
    shows = lambda v: ha.states.async_set("climate.vp_flow", "heat", {"temperature": v, "min_temp": 20, "max_temp": 45})  # noqa: E731
    shows(35)
    hs["low_tick"] = time.time() - 600
    hs["low_raise"] = 11.0  # planen forvarmer: det skrevne mål er 35, ikke 24
    await c._low_flow(s, hs, 35.0)
    assert e["held_s"] == 0
    hs["low_raise"] = 0.0
    shows(27)
    hs["guard"] = {"mål": 27.0, "grund": "stopværn"}  # værnet står over erfaringen
    hs["low_tick"] = time.time() - 600
    await c._low_flow(s, hs, 35.0)
    assert e["held_s"] == 0
    hs["guard"] = None
    shows(24)
    hs["low_tick"] = time.time() - 600
    await c._low_flow(s, hs, 35.0)
    assert 590 <= e["held_s"] <= 610
    # opvarmningens rolige trin under erfaringen tæller også (0.49.1): erfaringen er stadig det øverste
    shows(22)
    hs["low_tick"] = time.time() - 600
    await c._low_flow(s, hs, 35.0)
    assert 1190 <= e["held_s"] <= 1210


def test_partial_hour_patterns() -> None:
    """Delvist fri time: de blokerede kvarterer ligger samlet i den ene ende, og mindst to kvarterer er frie."""
    from custom_components.varmemodel.coordinator import partial_hour

    k = 7200
    q = lambda *js: {k + j * 900 for j in js}  # noqa: E731
    assert partial_hour(k, q(2, 3)) == (0.5, False)      # rødt fra xx:30: varme til xx:30
    assert partial_hour(k, q(0, 1)) == (0.5, True)       # rødt til xx:30: varme fra xx:30
    assert partial_hour(k, q(1, 2)) is None and partial_hour(k, q(0, 3)) is None and partial_hour(k, q(0, 2)) is None  # delt
    assert partial_hour(k, q(1, 2, 3)) is None and partial_hour(k, q(0, 1, 2)) is None  # kun ét frit kvarter
    assert partial_hour(k, q(0, 1, 2, 3)) is None and partial_hour(k, set()) is None


def test_quarter_prices_only_from_quarter_lists() -> None:
    """Priser pr. kvarter findes kun, når prislisten har flere rækker i samme time."""
    from datetime import datetime

    from custom_components.varmemodel.inputs import hourly_prices, quarter_prices

    parse = lambda s: datetime.fromisoformat(s)  # noqa: E731
    t = lambda h, m: int(datetime.fromisoformat(f"2026-11-25T{h:02d}:{m:02d}:00+01:00").timestamp())  # noqa: E731
    quarters = {"raw_today": [{"start": f"2026-11-25T06:{m:02d}:00+01:00", "value": v} for m, v in ((0, 2.0), (15, 2.2), (30, 3.4), (45, 3.6))]}
    assert quarter_prices(quarters, None, parse) == {t(6, 0): 2.0, t(6, 15): 2.2, t(6, 30): 3.4, t(6, 45): 3.6}
    assert hourly_prices(quarters, None, parse) == {t(6, 0): 2.8}
    hourly = {"raw_today": [{"start": f"2026-11-25T{h:02d}:00:00+01:00", "value": 2.0} for h in range(4)]}
    assert quarter_prices(hourly, None, parse) == {} and len(hourly_prices(hourly, None, parse)) == 4


def test_day_health_restart_after_defrost_is_not_a_start() -> None:
    """Dagens starter: genstarten lige efter et stop, der ikke tæller (4-vejsventilens skift ved en afrimning, skiftet efter
    varmt vand), er samme kørsel. En start længe efter et sådant stop er en rigtig start."""
    from custom_components.varmemodel.coordinator import day_health

    t0 = 1_000_000.0
    rows = {
        "c": [(t0 - 1800, "off"),
              (t0 + 600, "on"),                               # 1. start
              (t0 + 4000, "off"), (t0 + 4060, "on"),          # ventilskift ved afrimningens slut: samme kørsel
              (t0 + 9000, "off"),                             # stop, mens der laves varmt vand (tæller ikke som stop)
              (t0 + 9000 + 3600, "on"),                       # 2. start – en time senere
              (t0 + 15000, "off"), (t0 + 15900, "on")],       # rigtigt stop og 3. start
        "d": [(t0 - 1800, "off"), (t0 + 3800, "on"), (t0 + 3990, "off")],
        "v": [(t0 - 1800, "off"), (t0 + 8000, "on"), (t0 + 9100, "off")],
    }
    h = day_health(rows, "c", "v", "d", t0, t0 + 20000)
    assert h["starter"] == 3 and h["stop"] == 1 and h["afrimninger"] == 1 and h["varmt_vand"] == 1
    assert h["drift_min"] == round((3400 + 4940 + 2400 + 4100) / 60)


def test_comp_stops_shift_to_dhw_is_no_stop() -> None:
    """Skiftet til varmt vand: kompressoren stopper, varmt vand melder tændt nogle sekunder efter, og kompressoren starter
    igen efter 3–4 min. Det er hverken et stop, en kort kørsel (25/11 02:02: otte minutter efter en afrimning) eller en ny
    start. Et stop længe før varmt vand er et rigtigt stop."""
    from custom_components.varmemodel.coordinator import comp_stops, day_health

    t0 = 1_000_000.0
    rows = {
        "c": [(t0 - 1800, "on"), (t0 + 7324, "off"), (t0 + 7557, "on")],   # 02:02:04 → 02:05:57
        "d": [(t0 - 1800, "off"), (t0 + 6703, "on"), (t0 + 6860, "off")],   # afrimning 01:51:43–01:54:20
        "v": [(t0 - 1800, "off"), (t0 + 7328, "on")],                       # varmt vand melder tændt 02:02:08
    }
    starts: list[float] = []
    assert comp_stops(rows, "c", "v", "d", t0, starts=starts) == [] and starts == []
    h = day_health(rows, "c", "v", "d", t0, t0 + 9000)
    assert h["stop"] == 0 and h["korte_kørsler"] == 0 and h["starter"] == 0 and h["varmt_vand"] == 1
    # Samme stop, men varmt vand først fem minutter efter: et rigtigt stop (kort kørsel efter afrimningen)
    rows["v"][1] = (t0 + 7324 + 300, "on")
    assert [(x["t"], round(x["run"]), x["df"]) for x in comp_stops(rows, "c", "v", "d", t0)] == [(t0 + 7324, 464, "efter")]
    # Stop og varmt vand i samme sekund (rækkefølgen i historikken er tilfældig): intet stop
    rows["v"][1] = (t0 + 7324, "on")
    assert comp_stops(rows, "c", "v", "d", t0) == []


def test_start_k_from_log() -> None:
    """Startløftet før en kort kørsel læst af søgningens log (versioner før 0.25.1 gemte det ikke): løftet på den seneste
    startlinje før stoppet – sænket én gang, når starten siden kom igennem opstarten."""
    from custom_components.varmemodel.coordinator import start_k_from_log

    log = [[100, 26.0, 35.0, "start: retur + 3 °C"],
           [200, 30.0, 34.8, "kort kørsel (6 min.) – varmepumpens opstart skød fremløbet over målet; startløft nu retur + 5.1 °C"],
           [300, 23.0, 34.7, "start: retur + 3 °C (opstartsløft retur + 5.1 °C, lært af varmepumpens opstart)"],
           [400, 25.0, 34.8, "Gang er 0.6 °C under gulvet og ikke på vej op"]]
    assert start_k_from_log(log, 500, True, 3.0) == 4.85 and start_k_from_log(log, 500, False, 3.0) == 5.1
    assert start_k_from_log(log, 250, True, 3.0) == 3.0  # starten før havde intet lært løft
    assert start_k_from_log(log, 50, True, 3.0) is None and start_k_from_log([], 500, True, 3.0) is None
    assert start_k_from_log([[300, 23.0, 34.7, "start: retur + 3 °C (opstartsløft retur + 4,2 °C, lært …)"]], 500, False, 3.0) == 4.2
    assert start_k_from_log([[300, 23.0, 34.7, "start: retur + 3 °C (opstartsløft retur + 6 °C, lært …)"]], 500, True, 3.0) == 5.75


async def test_false_short_run_is_undone(ha: HomeAssistant) -> None:
    """En kort kørsel, der viser sig ikke at være en (varmt vand meldte tændt lige efter stoppet – stoppet er væk fra de
    rigtige stop ved næste gennemgang): startløftet går tilbage til det, der gjaldt før, og kørslen tælles ikke."""
    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    c._low_rooms_sync = lambda _s: [{"navn": "Gang", "margen": 0.2, "tendens": 0.0, "om_3t": 0.2}]  # noqa: SLF001
    stops: list = []
    c._comp_stops_sync = lambda _s, _since: [dict(x) for x in stops]  # noqa: SLF001
    _exp(hs, 24.0)
    assert await c._low_flow(s, hs, 35.0) == 24.0
    now = time.time()
    hs.update(start_t=now - 7200, start_k=4.85, start_ok=True)
    c.air[f"flow:{s.sid}"] = {"hist": [[now - 3600, 35.0]]}
    stops[:] = [{"t": now - 60, "run": 464.0, "ret0": 29.3, "df": "efter"}]
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 6.7 and hs["start_short"] == 1 and hs["short_last"]["løft_før"] == 4.85  # 35 − 29,3 + 1
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 6.7  # stadig en kort kørsel: intet ændret
    stops[:] = []  # varmt vand meldte tændt: stoppet er ikke længere et rigtigt stop
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 4.85 and hs["start_short"] == 0 and hs["short_last"] is None
    assert c.flow_search(s)["startløft"] == 4.8 or c.flow_search(s)["startløft"] == 4.9
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 4.85  # og den læres ikke igen
    # Kunne stoppene ikke læses, røres løftet ikke
    stops[:] = [{"t": time.time() - 30, "run": 300.0, "ret0": 30.0, "df": None}]
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 6.0 and hs["short_last"]["løft_før"] == 4.85

    def boom(_s, _since):
        raise RuntimeError("ingen historik")

    c._comp_stops_sync = boom  # noqa: SLF001
    await c._low_flow(s, hs, 35.0)
    assert hs["start_k"] == 6.0 and hs["start_short"] == 1


async def test_last_short_run_is_rechecked_after_start(ha: HomeAssistant) -> None:
    """Efter opstart tjekkes den senest lærte korte kørsel én gang mod den gældende klassifikation: var den skiftet til
    varmt vand (lært af en ældre version, der ikke gemte løftet før), går startløftet tilbage til løftet ved den seneste
    start ifølge søgningens log. En rigtig kort kørsel røres ikke."""
    c, s = await _lv_entry(ha)
    sid = s.sid
    hs = c.air.setdefault(f"hydro:{sid}", {})
    t = time.time() - 4 * 3600
    legacy = {"start_k": 8.2, "start_short": 2, "start_ok": True, "start_t": t - 5 * 3600, "short_seen": t,  # to falske i samme kørsel
              "short_last": {"t": round(t), "min": 7.7, "mål": 35.0, "retur": 29.3, "efter_afrimning": True},
              "low_log": [[t - 5 * 3600, 23.0, 34.7, "start: retur + 3 °C (opstartsløft retur + 5.1 °C, lært af varmepumpens opstart)"],
                          [t - 3600, 34.8, 34.8, "Stue er 0.4 °C under gulvet og ikke på vej op"]]}
    asked: list = []

    def valid(_s, seen):
        asked.append(seen)
        return True

    hs.update({k: (dict(v) if isinstance(v, dict) else v) for k, v in legacy.items()})
    c._short_checked.clear()  # noqa: SLF001
    c._short_valid_sync = valid  # noqa: SLF001
    await c.async_replan()
    assert asked == [t] and hs["start_k"] == 8.2 and hs["short_last"]["min"] == 7.7 and sid in c._short_checked  # noqa: SLF001
    await c.async_replan()
    assert asked == [t]  # kun én gang efter opstart
    c._short_checked.clear()  # noqa: SLF001
    c._short_valid_sync = lambda _s, _seen: False  # noqa: SLF001
    await c.async_replan()
    assert hs["start_k"] == 4.85 and hs["start_short"] == 0 and hs["short_last"] is None
    # Uden startlinje i loggen beholdes løftet (det falder af sig selv), men den falske korte kørsel vises ikke længere
    hs.update({k: (dict(v) if isinstance(v, dict) else v) for k, v in legacy.items()})
    hs["low_log"] = []
    c._short_checked.clear()  # noqa: SLF001
    await c.async_replan()
    assert hs["start_k"] == 8.2 and hs["short_last"] is None and hs["start_short"] == 0
    # Kunne historikken ikke læses, prøves der igen ved næste planlægning
    hs.update({k: (dict(v) if isinstance(v, dict) else v) for k, v in legacy.items()})
    c._short_checked.clear()  # noqa: SLF001

    def boom(_s, _seen):
        raise RuntimeError("optageren er ikke klar")

    c._short_valid_sync = boom  # noqa: SLF001
    await c.async_replan()
    assert hs["start_k"] == 8.2 and hs["short_last"] is not None and hs["start_short"] == 2 and sid not in c._short_checked  # noqa: SLF001


async def test_planned_stop_writes_only_the_primary(ha: HomeAssistant) -> None:
    """Et planlagt stop (ingen blokering) skrives kun til den primære tænd/sluk-entitet – reserven får det først, hvis den
    stadig viser det modsatte ved tjekket. Ved en blokering slukkes der ad alle veje med det samme."""
    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_lokal", "heat", {})
    ha.states.async_set("climate.vp_sky", "heat", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp_lokal", "onoff_fallback": "climate.vp_sky"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append((call.data["entity_id"], call.data["hvac_mode"])))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    sid = next(iter(c.sources))
    s = c.sources[sid]
    c.settings[f"{sid}.hydro_control"] = True
    await c._hydro_apply(s, False, False, [])  # noqa: SLF001
    assert calls == [("climate.vp_lokal", "off")]
    c._hydro_pending.pop(sid)()  # noqa: SLF001
    # Blokering, og reserven viser slukket i forvejen: kun den, der viser tændt, får kommandoen
    calls.clear()
    ha.states.async_set("climate.vp_sky", "off", {})
    await c._hydro_apply(s, True, True, [])  # noqa: SLF001
    assert calls == [("climate.vp_lokal", "off")]
    c._hydro_pending.pop(sid)()  # noqa: SLF001


async def test_partial_hour_before_block_is_planned_and_stopped_at_red(ha: HomeAssistant) -> None:
    """Prisloftets kvarterer begynder midt i en time: for den vandbårne kilde er timens første halvdel fri (som fortsættelse
    af timen før) med prisen for de frie kvarterer; styringen er blokeret, når klokken når de røde kvarterer – også uden en
    »Blokering lige nu«-entitet – og »Plan nu« viser næste stop ved det røde kvarter."""
    from datetime import datetime as _dt

    loc = dt_util.get_default_time_zone()
    h0 = int(time.time() // 3600 * 3600)
    iso = lambda ts: _dt.fromtimestamp(ts, loc).isoformat()  # noqa: E731
    red0 = h0 + 2 * 3600 + 1800  # rødt fra xx:30 i planens tredje time, 10 timer frem
    ha.states.async_set("sensor.kvart", "40", {"kvarterer": [iso(red0 + j * 900) for j in range(38)]})
    c, s = await _lv_entry(ha, {"block_quarters_entity": "sensor.kvart"})
    # priser pr. kvarter: de røde kvarterer er dyre, de frie i samme time billigere
    ha.states.async_set("sensor.pris", "1.0", {"raw_today": [
        {"start": iso(h0 + j * 900), "value": 3.5 if red0 <= h0 + j * 900 < red0 + 38 * 900 else (2.1 if h0 + j * 900 >= h0 + 7200 else 1.0)}
        for j in range(96)]})
    await c.async_replan()
    hrs = c.plans[s.sid]["hours"]
    h2 = next(x for x in hrs if x["ts"] == h0 + 7200)
    assert [x["blocked"] for x in hrs[:5]] == [False, False, False, True, True]
    assert h2["free"] == 0.5 and h2["price"] == 2.1 and "free" not in hrs[1]
    assert hrs[1]["heat_kw"] > 0 and 0 < h2["heat_kw"] <= hrs[1]["heat_kw"] / 2 + 0.13
    assert c.red_spans == [(red0, red0 + 38 * 900)]
    # styringen: fri i timens første halvdel, blokeret i de røde kvarterer – uden »Blokering lige nu«
    assert c.live_blocked() is False
    assert c._blocked_now(h2, h0 + 7200 + 600) is False and c._blocked_now(h2, red0 + 60) is True  # noqa: SLF001
    assert c._blocked_now(hrs[1], red0 + 60) is False  # noqa: SLF001 – en hel time afgøres ikke af de røde perioder her
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))
    assert st.state == "heat" and st.attributes["next_off"] == iso(red0)
    assert st.attributes["plan"][2]["free"] == 0.5 and st.attributes["preload_window"]["til"] == iso(red0)
    # luft-luft og resten af huset regner stadig timen som blokeret (fælles timer)
    d = c.plan_inputs[s.sid][0]
    assert d[2].free == 0.5 and d[2].blocked is False and d[3].blocked is True


async def test_over_cap_quarters_from_the_price_itself(ha: HomeAssistant) -> None:
    """Uden en entitet med blokerede kvarterer regner Varmemodel dem selv ud fra prisentitetens kvarterspriser og prisloftet:
    samme plan som med entiteten (delvist fri time før de dyre kvarterer); status viser antal og kilde til fanen.
    Med kun timepriser blokerer en time over loftet alle sine fire kvarterer; uden loft blokeres intet."""
    from datetime import datetime as _dt

    loc = dt_util.get_default_time_zone()
    h0 = int(time.time() // 3600 * 3600)
    iso = lambda ts: _dt.fromtimestamp(ts, loc).isoformat()  # noqa: E731
    red0 = h0 + 2 * 3600 + 1800
    ha.states.async_set("input_number.loft", "3.0", {"min": 0, "max": 10, "step": 0.01})
    c, s = await _lv_entry(ha, {"price_cap_entity": "input_number.loft"})
    ha.states.async_set("sensor.pris", "1.0", {"raw_today": [
        {"start": iso(h0 + j * 900), "value": 3.5 if red0 <= h0 + j * 900 < red0 + 38 * 900 else (2.1 if h0 + j * 900 >= h0 + 7200 else 1.0)}
        for j in range(96)]})
    await c.async_replan()
    hrs = c.plans[s.sid]["hours"]
    h2 = next(x for x in hrs if x["ts"] == h0 + 7200)
    assert [x["blocked"] for x in hrs[:5]] == [False, False, False, True, True]
    assert h2["free"] == 0.5 and h2["price"] == 2.1
    assert c.red_spans == [(red0, red0 + 38 * 900)]
    assert c.over_cap_from == "elprisen" and c.over_cap_count() == 38
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_status"))
    assert st.attributes["prisloft"] == {"kvarterer": 38, "regnet_af": "elprisen"}
    assert st.attributes["følere"]["kvarterer_over_loft"] is None
    # Kun timepriser: timen over loftet blokerer sine fire kvarterer
    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 3.2 if k == 4 else 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    c.air.pop("price_ref", None)  # en helt anden prisliste i samme test: de kendte priser fra før skal ikke holdes (0.45.0)
    await c.async_replan()
    assert c.over_cap_q == {h0 + 4 * 3600 + j * 900 for j in range(4)}
    assert [x["blocked"] for x in c.plans[s.sid]["hours"][:6]] == [False, False, False, False, True, False]
    # Uden et tal i loftet: intet blokeret, og fanen viser ingen kvarterer
    ha.states.async_set("input_number.loft", "unknown")
    await c.async_replan()
    assert c.over_cap_from is None and c.over_cap_q == set() and not any(x["blocked"] for x in c.plans[s.sid]["hours"])
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_status"))
    assert st.attributes["prisloft"] is None


async def test_own_price_zones_and_price_cap(ha: HomeAssistant) -> None:
    """Rød, gul og grøn i Varmemodel (0.47.0): føleren »Priszone« viser zonen efter reglen (døgnets tredjedele, over loftet
    rød) med zonerne og kvartererne over loftet som attributter. Planen blokerer kun efter dem, når »Rød: ingen varme« er
    slået til og ingen tidsplan-entitet er valgt. Prisloftet er Varmemodels eget tal (0 = intet loft)."""
    from datetime import datetime as _dt

    loc = dt_util.get_default_time_zone()
    c, s = await _lv_entry(ha)
    day0 = int(_dt.now(loc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    items = [{"t": _dt.fromtimestamp(day0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + k / 10} for k in range(48)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    c.air.pop("price_ref", None)
    await c.async_replan()
    await ha.async_block_till_done()
    zone = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_price_zone"))
    a = zone.attributes
    hour = _dt.now(loc).hour
    exp = "green" if hour < 8 else ("yellow" if hour < 16 else "red")
    assert zone.state == exp and a["today"] == "g" * 8 + "y" * 8 + "r" * 8 and a["tomorrow"] == "g" * 8 + "y" * 8 + "r" * 8
    assert a["schedule"].startswith(f"{day0 // 3600}|") and a["price_cap"] is None and a["used_by_plan"] is False
    # zonerne vises, men planen blokerer ikke efter dem, før »Rød: ingen varme« er slået til
    assert not any(x["blocked"] for x in c.plans[s.sid]["hours"])
    sw = er.async_get(ha).async_get_entity_id("switch", DOMAIN, f"{c.entry.entry_id}_red_blocks")
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    await ha.async_block_till_done()
    blocked = {x["ts"] for x in c.plans[s.sid]["hours"] if x["blocked"]}
    assert blocked and all(c.zone_codes[t] == "r" for t in blocked) and c.zones_used
    # eget prisloft: timerne over loftet bliver røde, og et kvarter over loftet er rødt lige nu
    cap = er.async_get(ha).async_get_entity_id("number", DOMAIN, f"{c.entry.entry_id}_price_cap")
    await ha.services.async_call("number", "set_value", {"entity_id": cap, "value": 1.05}, blocking=True)
    await ha.async_block_till_done()
    assert c.price_cap() == 1.05 and all(c.zone_codes[day0 + k * 3600] == "r" for k in range(1, 24))
    zone = ha.states.get(zone.entity_id)
    assert zone.attributes["price_cap"] == 1.05 and zone.attributes["quarters_over_cap"]
    if hour >= 1:
        assert zone.state == "red" and c.live_blocked()
    # zonerne huskes hen over en genstart, til priserne er der igen
    assert c.air["zones"] == zone.attributes["schedule"]
    # kvarterets egen opdatering af føleren kører i hændelsesløkken (0.47.1: før en fejl i loggen hvert kvarter)
    from datetime import timedelta as _td

    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    nxt = dt_util.utcnow().replace(second=1, microsecond=0)
    nxt = nxt + _td(minutes=15 - nxt.minute % 15)
    async_fire_time_changed(ha, nxt)
    await ha.async_block_till_done()
    assert ha.states.get(zone.entity_id).state in ("green", "yellow", "red")


async def test_take_over_helpers_thermostats_and_circulation(ha: HomeAssistant, monkeypatch) -> None:
    """Huset i Varmemodel (0.47.0): »Overtag hjælperne« gør rummenes gulve, prisloftet, »jeg fryser«, »bad nu« og zonerne til
    Varmemodels egne med værdierne fra hjælperne – i én genindlæsning. Termostaterne følger: gulv + bånd (+ jeg fryser),
    mens varmepumpen varmer; gulv + »åbnes med«, når den er slukket; termostatens laveste, når cirkulationen er slut; og
    ferien sænker gulvene."""
    from custom_components.varmemodel import house_control

    async def _nosleep(_s):  # noqa: ANN001
        return None

    monkeypatch.setattr(house_control.asyncio, "sleep", _nosleep)
    h0 = int(time.time() // 3600 * 3600)
    for eid, v in (("input_number.gulv_a", "20.0"), ("input_number.gulv_b", "19.0"), ("input_number.loft", "3.0")):
        ha.states.async_set(eid, v, {"min": 5, "max": 30, "step": 0.5})
    ha.states.async_set("input_boolean.fryser", "on")
    ha.states.async_set("input_boolean.bad", "off")
    ha.states.async_set("sensor.zoner", f"{h0 // 3600}|" + "g" * 30)
    ha.states.async_set("sensor.prisstatus", "grøn")
    for eid in ("sensor.rum_a", "sensor.rum_b"):
        ha.states.async_set(eid, "20.5", {"state_class": "measurement", "unit_of_measurement": "°C"})
    for eid in ("climate.a", "climate.b"):
        ha.states.async_set(eid, "heat", {"temperature": 21.0, "min_temp": 15.0, "max_temp": 30.0, "target_temp_step": 0.5})
    ha.states.async_set("climate.vp", "heat", {"temperature": 30})
    ha.states.async_set("sensor.ind", "30.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.ud", "27.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.tank", "45.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("switch.vv", "off")
    rooms = [_sub({"name": n, "temperature": t, "minimum_entity": m, "thermostat": c_, "valve": v, "in_plan": True}, "room")
             for n, t, m, c_, v in (("A", "sensor.rum_a", "input_number.gulv_a", "climate.a", "binary_sensor.va"),
                                    ("B", "sensor.rum_b", "input_number.gulv_b", "climate.b", "binary_sensor.vb"))]
    hyd = {**HYD, "onoff_target": "climate.vp", "loop_supply_temp": "sensor.ind", "loop_return_temp": "sensor.ud",
           "dhw_temp": "sensor.tank", "dhw_switch": "switch.vv", "dhw_boost": "input_boolean.bad"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2,
                        data={**HOUSE, "price_entity": "sensor.pris", "price_cap_entity": "input_number.loft", "boost_entity": "input_boolean.fryser",
                              "block_entity": "sensor.zoner", "block_codes": "r", "block_now_entity": "sensor.prisstatus", "block_now_states": "rød"},
                        subentries_data=[_sub(hyd, "source"), *rooms])
    from datetime import datetime as _dt

    loc = dt_util.get_default_time_zone()
    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    assert set(c.helpers_to_take_over()) == {"input_number.gulv_a", "input_number.gulv_b", "input_number.loft", "input_boolean.fryser",
                                             "sensor.zoner", "sensor.prisstatus", "input_boolean.bad"}
    reg = er.async_get(ha)
    btn = reg.async_get_entity_id("button", DOMAIN, f"{e.entry_id}_take_over_helpers")
    assert btn and not any(x.entity_id.endswith("i_m_cold") for x in ha.states.async_all("switch"))
    await ha.services.async_call("button", "press", {"entity_id": btn}, blocking=True)
    await ha.async_block_till_done()
    c = e.runtime_data
    conf = {**e.data, **e.options}
    assert not any(conf.get(k) for k in ("price_cap_entity", "boost_entity", "block_entity", "block_now_entity"))
    assert all("minimum_entity" not in sub.data for sub in e.subentries.values()) and all("dhw_boost" not in sub.data for sub in e.subentries.values())
    ra, rb = (next(r for r in c.rooms_cfg if r["name"] == n) for n in ("A", "B"))
    assert c.room_floor(ra) == 20.0 and c.room_floor(rb) == 19.0 and c.price_cap() == 3.0 and c.flag("red_blocks") and c.flag("im_cold")
    assert not c.helpers_to_take_over()
    names = {x.entity_id for x in ha.states.async_all()}
    assert any(n.endswith("i_m_cold") for n in names) and any(n.endswith("_bath_now") for n in names)
    floors = [n for n in names if n.startswith("number.") and n.endswith("_floor")]
    assert len(floors) == 2
    # gulvet ændres i Varmemodels eget tal
    fa = next(n for n in floors if ha.states.get(n).state == "20.0")
    await ha.services.async_call("number", "set_value", {"entity_id": fa, "value": 20.5}, blocking=True)
    assert c.room_floor(ra) == 20.5
    # termostaterne: Varmemodel styrer dem – varmepumpen varmer: gulv + bånd 1 + 0,5 (0.61.0) + jeg fryser 1
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append((call.data["entity_id"], call.data["temperature"])))
    sw = next(n for n in names if n.endswith("_controls_the_thermostats"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    await ha.async_block_till_done(wait_background_tasks=True)
    # (som mængde: et tik, der er sat i gang af en tilstandsændring, kan nå at skrive det samme en gang til, fordi prøvens
    # termostater ikke selv flytter sig, når de får et nyt mål – sådan fejlede prøven af og til i CI)
    assert sorted(set(calls)) == [("climate.a", 23.0), ("climate.b", 21.5)]  # B stod på 19 + 1 + 1 = 21 (før 0.61.0)
    # ferie: gulvene 5 °C lavere
    calls.clear()
    vac = next(n for n in names if n.endswith("_vacation"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": vac}, blocking=True)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert sorted(set(calls)) == [("climate.a", 18.0), ("climate.b", 16.5)] and c.room_floor(rb) == 14.0
    await ha.services.async_call("switch", "turn_off", {"entity_id": vac}, blocking=True)
    await ha.async_block_till_done(wait_background_tasks=True)
    # varmepumpen slukker: termostaterne åbnes (gulv + 5), så gulvkredsen kan cirkulere
    for eid, v in (("climate.a", 22.5), ("climate.b", 21.0)):
        ha.states.async_set(eid, "heat", {"temperature": v, "min_temp": 15.0, "max_temp": 30.0, "target_temp_step": 0.5})
    calls.clear()
    ha.states.async_set("climate.vp", "off", {"temperature": 30})
    await ha.async_block_till_done()
    await c._house_tick()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert sorted(set(calls)) == [("climate.a", 25.5), ("climate.b", 24.0)]
    # gulvet giver ikke mere (ind − retur under 0,3 i 20 min., slukket i over 30 min.): cirkulationen er slut – pumpen stopper,
    # men termostaterne bliver stående (0.61.0: aldrig under gulvet; før gik de til termostatens laveste)
    for eid, v in (("climate.a", 25.5), ("climate.b", 24.0)):
        ha.states.async_set(eid, "heat", {"temperature": v, "min_temp": 15.0, "max_temp": 30.0, "target_temp_step": 0.5})
    ha.states.async_set("sensor.ind", "25.1", {"state_class": "measurement"})
    ha.states.async_set("sensor.ud", "25.0", {"state_class": "measurement"})
    await c._house_tick()
    st = c.air[next(k for k in c.air if k.startswith("circ:"))]
    st["off_since"] -= 3600
    st["low_since"] -= 1500
    calls.clear()
    await c._house_tick()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert c.circulation(next(iter(c.sources.values())))["stopped"]
    assert calls == []
    stopped = next(x for x in ha.states.async_all("binary_sensor") if x.entity_id.endswith("circulation_stopped"))
    c._notify()
    await ha.async_block_till_done()
    assert ha.states.get(stopped.entity_id).state == "on"


async def test_wind_in_the_plan(ha: HomeAssistant) -> None:
    """Vinden i planen (0.40.0): uden lært vindtal er alt som før. Med et sikkert vindtal får de blæsende timer et større
    varmetab (1 ved kalibreringens middelvind), behovet stiger, og begrundelsen og »Plan nu« viser det. Et usikkert eller
    urimeligt tal bruges ikke."""
    from datetime import datetime as _dt

    from homeassistant.core import SupportsResponse

    loc = dt_util.get_default_time_zone()
    h0 = int(time.time() // 3600 * 3600)
    fc = [{"datetime": _dt.fromtimestamp(h0 + k * 3600, loc).isoformat(), "temperature": 0.0, "wind_speed": 36.0 if k < 6 else 14.4}
          for k in range(30)]  # 10 m/s de første 6 timer, ellers 4 m/s (= middelvinden)
    ha.services.async_register("weather", "get_forecasts", lambda call: {"weather.hjem": {"forecast": fc}},
                               supports_response=SupportsResponse.ONLY)
    ha.states.async_set("weather.hjem", "cloudy", {"temperature": 0.0, "wind_speed": 14.4, "wind_speed_unit": "km/h"})
    c, s = await _lv_entry(ha, {"weather": "weather.hjem"})
    await c.async_replan()
    d0 = c.plans[s.sid]["demand_kwh"]
    assert c.wind_info["brugt"] is False and all("loss" not in x for x in c.plans[s.sid]["hours"])
    s.accepted["wind_effect"] = {"value": 3.0, "source": "fit", "extra": {"wind_pct_se": 0.5, "wind_mean_ms": 4.0}}
    await c.async_replan()
    p = c.plans[s.sid]
    n = len(p["hours"])
    assert c.wind_info == {"brugt": True, "pct_pr_ms": 3.0, "usikkerhed": 0.5, "middel_ms": 4.0, "timer": n}
    assert p["hours"][0]["wind"] == 10.0 and p["hours"][0]["loss"] == round(1.3 / 1.12, 3)
    assert "loss" not in p["hours"][6] and p["hours"][6]["wind"] == 4.0
    assert p["demand_kwh"] > d0 + 0.5
    assert "vind: op til +16 % varmetab" in p["reason"] and "(10 m/s, planen regner med det)" in p["reason"]
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))
    assert st.attributes["vind"]["brugt"] is True and st.attributes["plan"][0]["loss"] == p["hours"][0]["loss"]
    assert st.attributes["plan"][0]["wind"] == 10.0
    # Usikkert: under 2 × usikkerheden – bruges ikke
    s.accepted["wind_effect"]["extra"]["wind_pct_se"] = 2.0
    await c.async_replan()
    assert c.wind_info["brugt"] is False and c.wind_info["grund"] == "for usikkert endnu"
    assert all("loss" not in x for x in c.plans[s.sid]["hours"]) and c.plans[s.sid]["demand_kwh"] == d0
    # Urimeligt (negativt) – bruges ikke
    s.accepted["wind_effect"] = {"value": -2.0, "source": "fit", "extra": {"wind_pct_se": 0.1, "wind_mean_ms": 4.0}}
    await c.async_replan()
    assert c.wind_info == {"brugt": False, "pct_pr_ms": -2.0, "grund": "uden for det rimelige område"}


async def test_sun_in_the_plan(ha: HomeAssistant) -> None:
    """Sol i planen (0.41.0): vejrudsigtens skydække og UV giver sol pr. time. Et rum med et sikkert sol-led varmes i de solrige
    timer i forudsigelsen, og husets gratis varme fra solen i forhold til normalen trækkes fra behovet (overskyet lægger til).
    Uden lærte tal er planen uændret."""
    from datetime import datetime as _dt

    from homeassistant.config_entries import ConfigSubentry
    from homeassistant.core import SupportsResponse

    loc = dt_util.get_default_time_zone()
    h0 = int(time.time() // 3600 * 3600)
    # De første 6 timer klart i dagslys, derefter overskyet i dagslys
    fc = [{"datetime": _dt.fromtimestamp(h0 + k * 3600, loc).isoformat(), "temperature": 0.0, "cloud_coverage": 0.0 if k < 6 else 100.0,
           "uv_index": 1.0} for k in range(30)]
    ha.services.async_register("weather", "get_forecasts", lambda call: {"weather.hjem": {"forecast": fc}},
                               supports_response=SupportsResponse.ONLY)
    ha.states.async_set("weather.hjem", "sunny", {"temperature": 0.0, "wind_speed": 10.0, "wind_speed_unit": "km/h"})
    ha.states.async_set("sensor.rum_1", "20.5", {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "19")
    c, s = await _lv_entry(ha, {"weather": "weather.hjem"})
    ha.config_entries.async_add_subentry(c.entry, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1",
                                                                       "minimum_entity": "input_number.min_1", "heat_source": s.sid},
                                                                 subentry_type="room", title="Stue", unique_id=None))
    await ha.async_block_till_done()
    c = c.entry.runtime_data
    s = next(iter(c.sources.values()))
    room = {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.02}}, "accuracy_6h_k": 0.2, "free_heat_k_per_day": 0.0}
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": dict(room)}
    await c.async_replan()
    p0 = c.plans[s.sid]
    assert c.sun_info["hus"] is False and c.sun_info["rum"] == [] and all("sun" not in x for x in p0["hours"])
    # Sikkert sol-led i rummet: 0,2 °C pr. klar time, gennemsnit 0,1
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {**room, "sun_k_per_clear_hour": 0.2, "sun_se": 0.02, "sun_mean_per_hour": 0.1}}
    # Huset: 1 kW ved klar himmel, gennemsnitlig sol 0,1
    s.accepted["wind_effect"] = {"value": 1.0, "source": "fit", "extra": {"wind_pct_se": 5.0, "wind_mean_ms": 4.0,
                                                                          "sun_kw_clear": 1.0, "sun_kw_se": 0.2, "sun_mean": 0.1}}
    await c.async_replan()
    p1 = c.plans[s.sid]
    assert c.sun_info["hus"] is True and c.sun_info["rum"] == ["Stue"] and c.sun_info["kw_klar"] == 1.0
    assert p1["hours"][0]["sun"] == 1.0 and p1["hours"][0]["sun_kw"] == 0.9 and p1["hours"][6]["sun_kw"] == -0.1
    n = len(p1["hours"])
    assert abs((p0["demand_kwh"] - p1["demand_kwh"]) - (6 * 0.9 - (n - 6) * 0.1)) < 0.05
    assert c.wind_info["brugt"] is False  # vindtallet er for usikkert (1 % mod 5 % usikkerhed)
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))
    assert st.attributes["sol"]["hus"] is True and st.attributes["plan"][0]["sun_kw"] == 0.9
    assert ("sol: ca." in p1["reason"]) or ("overskyet: ca." in p1["reason"])
    # Rummets forudsigelse: varmere i de klare timer end uden sol-led (samme plan-input)
    from custom_components.varmemodel.planner import simulate_rooms

    hh, _m, rooms, _t, kw = c.plan_inputs[s.sid]
    r = next(x for x in rooms if x.name == "Stue")
    assert r.sun_per_h == 0.2 and r.sun_mean == 0.1
    from dataclasses import replace as _rp

    a = simulate_rooms([r], hh[:6], [0.0] * 6)["Stue"][-1]
    b = simulate_rooms([_rp(r, sun_per_h=0.0)], hh[:6], [0.0] * 6)["Stue"][-1]
    assert abs((a - b) - 6 * 0.2) < 0.02
    # Usikkert sol-led: gennemsnittet lægges i den gratis varme, ingen sol time for time
    c.rooms["sensor.rum_1"]["extra"]["sun_se"] = 0.5
    await c.async_replan()
    r2 = next(x for x in c.plan_inputs[s.sid][2] if x.name == "Stue")
    assert r2.sun_per_h == 0.0 and abs(r2.free_per_h - 0.2 * 0.1) < 1e-9 and c.sun_info["rum"] == []


async def test_floor_loop_history_sensor(ha: HomeAssistant, monkeypatch) -> None:
    """Historik (0.42.0): gulvkredsens flow regnes af timestatistikken (varme og fordelerens ΔT) i timer med rolig drift;
    sensoren viser den seneste times flow, flowet pr. mønster, nætterne og før/efter for en ændring i kalenderen."""
    from datetime import datetime as _dt

    from homeassistant.config_entries import ConfigSubentry
    from homeassistant.core import SupportsResponse

    import custom_components.varmemodel.coordinator as co

    c, s = await _lv_entry(ha, {"measures_calendar": "calendar.tiltag"},
                           {"loop_supply_temp": "sensor.ford_ind", "loop_return_temp": "sensor.ford_retur"})
    for name, eid, valve in (("Gang", "sensor.rum_1", "binary_sensor.v1"), ("Kontor", "sensor.rum_2", "binary_sensor.v2")):
        ha.config_entries.async_add_subentry(c.entry, ConfigSubentry(data={"name": name, "temperature": eid, "heat_source": s.sid,
                                                                           "valve": valve}, subentry_type="room", title=name, unique_id=None))
    await ha.async_block_till_done()
    c = c.entry.runtime_data
    s = next(iter(c.sources.values()))
    end = int(time.time() // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    change = end - 2 * 86400 - 3 * 3600  # ændringen for to døgn og 3 timer siden
    stats: dict[str, list] = {k: [] for k in ("sensor.vp_varme", "sensor.ford_ind", "sensor.ford_retur", "sensor.rum_1", "sensor.rum_2", "sensor.ude")}
    for ts in range(end - 21 * 86400, end, 3600):
        after = ts >= change
        stats["sensor.vp_varme"].append({"start": ts, "change": 3.6})
        stats["sensor.ford_ind"].append({"start": ts, "mean": 30.0})
        stats["sensor.ford_retur"].append({"start": ts, "mean": 26.8 if after else 27.0})
        stats["sensor.ude"].append({"start": ts, "mean": 2.0})
        hour = _dt.fromtimestamp(ts, loc).hour
        night_pos = (hour - 21) % 24  # 0 kl. 21 … 8 kl. 05
        g = 20.0 + (0.7 if after else 0.3) * min(max(night_pos, 0), 9) / 9 if night_pos < 9 else 20.0
        stats["sensor.rum_1"].append({"start": ts, "mean": g})
        stats["sensor.rum_2"].append({"start": ts, "mean": 20.0})
        s.collected[str(ts)] = {"comp": 60.0, "dhw": 0.0, "df": 0.0}
        c.collected[str(ts)] = {"v": {"sensor.rum_1": 60.0, "sensor.rum_2": 0.0 if after else 60.0}}
    from custom_components.varmemodel import air_runtime, dhw_control, hydro_control, learning, stats as stats_mod

    def _fake(hass, a, b, ids, period, units, types):
        return {k: v for k, v in stats.items() if k in ids}

    for mod in (co, stats_mod, learning, hydro_control, dhw_control, air_runtime):  # hver del af koordinatoren har sin egen
        monkeypatch.setattr(mod, "statistics_during_period", _fake)
    ev = {"summary": "Kontor et hak ned", "start": _dt.fromtimestamp(change, loc).isoformat(), "end": _dt.fromtimestamp(change + 900, loc).isoformat()}
    ha.services.async_register("calendar", "get_events", lambda call: {"calendar.tiltag": {"events": [ev]}}, supports_response=SupportsResponse.ONLY)
    await c.async_history()
    await ha.async_block_till_done()
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("floor_loop_flow"))
    assert float(st.state) == round(3.6 / (4.18 * 3.2) * 60, 1) and st.attributes["unit_of_measurement"] == "L/min"
    a = st.attributes
    assert a["mønster"] == "Kontor lukket" and a["typisk"]["Kontor lukket"]["flow"] == 16.1
    assert a["nætter"] and a["nætter"][-1]["rel"]["Gang"] > a["nætter"][0]["rel"]["Gang"]
    ch = a["ændringer"][0]
    assert ch["navn"] == "Kontor et hak ned" and ch["nætter_før"] == 4 and ch["nætter_efter"] >= 1
    assert ch["flow"]["alle åbne"]["før"] == 17.2 and ch["flow"]["Kontor lukket"]["efter"] == 16.1
    assert ch["rum"]["Kontor"]["åben_før"] == 9.0 and ch["rum"]["Kontor"]["åben_efter"] == 0.0


async def test_own_flow_periods_are_tracked(ha: HomeAssistant) -> None:
    """Perioderne med Varmemodels eget fremløb gemmes med varmekilden: ved en opdatering midt i en periode regnes den fra
    søgningens første logpunkt; kontakten lukker og åbner perioder; gamle perioder ryddes."""
    c, s = await _lv_entry(ha)
    f = c.air.setdefault(f"flow:{s.sid}", {})
    now = time.time()
    assert c._flow_own(s, now) == []  # noqa: SLF001 – Varmemodel styrer ikke fremløbet
    # Opdatering fra en ældre version, mens styringen er i gang: fra søgningens første logpunkt
    f.pop("own")
    c.settings[f"{s.sid}.flow_control"] = True
    c.air.setdefault(f"hydro:{s.sid}", {})["low_log"] = [[now - 30 * 3600, 28.0, 35.0, "start"], [now - 3600, 30.0, 35.0, "hævet"]]
    f["hist"] = [[now - 7200, 29.0]]
    assert c._flow_own(s, now) == [(now - 30 * 3600, None)]  # noqa: SLF001
    assert c._flow_own(s, now + 60) == [(now - 30 * 3600, None)]  # noqa: SLF001 – stadig samme periode
    c.settings[f"{s.sid}.flow_control"] = False
    assert c._flow_own(s, now + 900) == [(now - 30 * 3600, now + 900)]  # noqa: SLF001
    c.settings[f"{s.sid}.flow_control"] = True
    assert c._flow_own(s, now + 1800) == [(now - 30 * 3600, now + 900), (now + 1800, None)]  # noqa: SLF001
    # Perioder, der sluttede, før de gemte timer begynder, ryddes
    f["own"] = [[now - 200 * 86400, now - 150 * 86400], [now - 86400, None]]
    assert c._flow_own(s, now) == [(now - 86400, None)]  # noqa: SLF001
    # Fuld styring (tænd/sluk) sætter også fremløbet – uden et fremløbsmål styres der intet
    assert c._steers_flow(s) is True  # noqa: SLF001
    c.settings[f"{s.sid}.flow_control"] = False
    assert c._steers_flow(s) is False  # noqa: SLF001


async def test_learned_flow_ignores_hours_steered_by_varmemodel(ha: HomeAssistant) -> None:
    """Kalibreringen: husets eget fremløb (planens loft) læres kun af timer, hvor Varmemodel ikke selv satte fremløbet –
    25/11-2026 faldt loftet 1 °C på to døgn, fordi det lærte af søgningens egne lave fremløb, mens et rum lå under gulvet."""
    c, s = await _lv_entry(ha)
    h0 = int(time.time() // 3600 * 3600)
    cut = h0 - 60 * 3600
    hours = [Hour(ts=cut - (78 - i) * 3600, q=4.0, e=1.2, t_out=2 + i % 13, t_in=20.5, t_flow=35 - 0.5 * (2 + i % 13), comp=60, dhw=0)
             for i in range(78)]
    hours += [Hour(ts=cut + i * 3600, q=4.0, e=1.2, t_out=-2 + i % 5, t_in=20.5, t_flow=30.0, comp=60, dhw=0) for i in range(60)]
    real = c._hours_sync  # noqa: SLF001

    def fake() -> dict:
        out = real()
        out[s.sid] = hours
        return out

    c._hours_sync = fake  # noqa: SLF001
    await c.async_calibrate()
    echo = s.accepted["flow_learned"]["value"]
    assert echo < 34.0  # uden styring tæller alle timer med (som før)
    c.settings[f"{s.sid}.flow_control"] = True
    c.air.setdefault(f"flow:{s.sid}", {})["own"] = [[cut + 600, None]]
    s.accepted.pop("flow_learned")
    await c.async_calibrate()
    fl = s.accepted["flow_learned"]
    assert abs(fl["value"] - 35.0) < 0.05 and abs(fl["extra"]["slope"] + 0.5) < 0.01 and fl["extra"]["own_control_hours_left_out"] == 60
    # Når timerne uden egen styring er gledet ud af vinduet, beholdes den seneste værdi og hældning
    hours[:] = hours[78:]
    await c.async_calibrate()
    fl = s.accepted["flow_learned"]
    assert abs(fl["value"] - 35.0) < 0.05 and abs(fl["extra"]["slope"] + 0.5) < 0.01 and "egen styring" in fl["note"]


async def test_start_loss_is_learned_stored_and_used_by_the_plan(ha: HomeAssistant) -> None:
    """Hvad en start koster (0.75.0): nattens målte starter lægges til de gemte, tallet (medianen) bliver en føler og går
    med i planens model – starter på en dag med brud i varmemålingen tæller ikke, og gamle starter ryddes."""
    c, s = await _lv_entry(ha)
    now = int(time.time())
    real = c._steady_sync  # noqa: SLF001
    day = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
    night = {str(now - (i + 1) * 86400): [round(0.08 + 0.01 * i, 4), 0.1, -0.02, 3.5] for i in range(6)}

    def fake(src):
        steady, loss, lift, _, plan_fit = real(src)
        return steady, loss, lift, dict(night), plan_fit

    c._steady_sync = fake  # noqa: SLF001
    s.starts = {str(now - 200 * 86400): [9.9, 9.9, 0.0, 3.0]}  # for gammel: ryddes
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.plan_inputs[s.sid][1].start_kwh is None  # ikke lært endnu: planens faste startpris gælder
    await c.async_calibrate()
    await ha.async_block_till_done()
    assert s.starts == night and s.as_store()["starts"] == night
    a = s.accepted["start_loss"]
    assert a["value"] == 0.105 and a["n"] == 6 and a["source"] == "fit" and a["extra"]["starter"] == 6
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("extra_electricity_per_start"))
    assert float(st.state) == 0.105 and st.attributes["unit_of_measurement"] == "kWh" and st.attributes["opstart"] == 0.1
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.plan_inputs[s.sid][1].start_kwh == 0.105
    # et døgn med brud i varmemålingen: dets start tæller ikke
    s.heat_days = {day(now - 86400): {"ok": False}}
    assert len(c._good_starts(s)) == 5 and night[str(now - 86400)] not in c._good_starts(s)  # noqa: SLF001
    # og de målte starter følger med ved en genindlæsning
    t = type(s)(s.sid, s.name, s.kind, s.conf)
    t.load(s.as_store())
    assert t.starts == night


async def test_low_flow_at_the_ceiling_says_so(ha: HomeAssistant) -> None:
    """Søg laveste: beder et rum om mere, mens målet står ved loftet, loves ingen hævning (»Hæver til 36 °C kl. 04:15« stod
    der natten 25/11-2026, mens loftet var 34 °C) – status »loft« og teksten siger, at loftet holder; og når loftet er
    kommet under målet, skriver loggen, at målet følger loftet ned, ikke at det blev hævet."""
    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    rooms = [{"navn": "Stue", "t": 19.8, "gulv": 20.0, "margen": -0.2, "tendens": 0.0, "om_3t": -0.2}]
    c._low_rooms_sync = lambda _s: [dict(x) for x in rooms]  # noqa: SLF001
    await c._low_flow(s, hs, 35.0)  # noqa: SLF001 – start
    # Under loftet: hævningen loves, når rummet har været under grænsen i en time (0.49.0: +1 °C ad gangen)
    hs.update(low=30.0, low_loft=34.4, low_t=time.time() - 60, under_since={"Stue": round(time.time()) - 3700})
    assert await c._low_flow(s, hs, 34.4) == 30.0  # noqa: SLF001
    v = c.flow_search(s)
    assert v["status"] == "hæver" and v["tekst"].startswith("Hæver til 31 °C") and v["næste_ændring"]
    # Loftet er kommet under målet (ny kalibrering): målet følger med ned, og loggen siger det
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 34.8, "min_temp": 20, "max_temp": 45})
    hs.update(low=34.8, low_t=time.time() - 3600)
    assert await c._low_flow(s, hs, 34.4) == 34.4  # noqa: SLF001
    assert hs["low"] == 34.4 and hs["low_why"].startswith("loftet er sænket til 34.4 °C – målet følger med (Stue har været under grænsen")
    assert hs["low_log"][-1][1:3] == [34.4, 34.4]
    v = c.flow_search(s)
    assert v["status"] == "loft" and v["næste_ændring"] is None
    assert v["tekst"].startswith("Holder loftet 34 °C – Stue er 0,2 °C under gulvet og ikke på vej op") and "Hæver" not in v["tekst"]
    # På vej under gulvet (ikke under endnu): målet holdes – fremløbet styres af timer, ikke af en tendens (0.49.0)
    rooms[:] = [{"navn": "Stue", "t": 20.05, "gulv": 20.0, "margen": 0.05, "tendens": -0.03, "om_3t": -0.04}]
    assert await c._low_flow(s, hs, 34.4) == 34.4  # noqa: SLF001
    v = c.flow_search(s)
    assert v["status"] == "holder" and "Stue er tættest på gulvet" in v["tekst"]
    # Rummene er tilfredse: almindelig »holder«
    rooms[:] = [{"navn": "Stue", "t": 20.3, "gulv": 20.0, "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    await c._low_flow(s, hs, 34.4)  # noqa: SLF001
    assert c.flow_search(s)["status"] == "holder"


def test_flow_cap_note() -> None:
    """Planens begrundelse siger, når det er fremløbet – ikke varmepumpen – der gør, at behovet ikke kan dækkes."""
    from custom_components.varmemodel.coordinator import flow_cap_note

    w = ["behovet kan ikke dækkes i de frie timer"]
    hrs = [{"heat_kw": 3.91, "flow": 34.0}, {"heat_kw": 1.95, "flow": 34.0, "free": 0.5}, {"heat_kw": 0.0, "flow": None}]
    assert flow_cap_note(hrs, w, 5.71) == " – ved 34 °C fremløb tager gulvet højst 3.9 kW pr. time (varmepumpen kan 5.7 kW)"
    assert flow_cap_note(hrs, [], 5.71) == ""  # behovet dækkes: intet at forklare
    assert flow_cap_note(hrs, w, 4.0) == ""  # varmepumpen selv er grænsen
    assert flow_cap_note([{"heat_kw": 0.0, "flow": None}], w, 5.71) == ""  # ingen frie timer
    assert flow_cap_note([{"heat_kw": 3.0, "flow": None}], w, 5.71) == " – med planens fremløb tager gulvet højst 3.0 kW pr. time (varmepumpen kan 5.7 kW)"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_priority_reaches_the_plan_and_preheats_above_the_ceiling(ha: HomeAssistant) -> None:
    """Prioritet (økonomi – balance – komfort) er husets valg i en dropdown: den følger med til planen sammen med, hvor
    højt fremløbet kan hæves (det fremløb, varmepumpens største effekt giver – højst varmepumpens eget maksimum), og hvor
    mange af graderne der er almindelig drift op til loftet. Vælger planen en hævning over loftet, skrives den til
    varmepumpen, søgningens visning følger med, og »Plan nu« viser de tre trins valg."""
    import json
    import math
    from pathlib import Path
    from unittest.mock import patch

    from custom_components.varmemodel import coordinator as cm

    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    _exp(c.air.setdefault(f"hydro:{s.sid}", {}), 24.0)  # lært erfaring ved −5…0 °C ude (0.49.0)
    c.settings[f"{s.sid}.flow_control"] = True
    writes: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: writes.append(call.data["temperature"]))
    sel = next(x for x in ha.states.async_all("select") if x.attributes.get("options") == ["economy", "balance", "comfort"])
    assert sel.state == "balance" and c.priority() == "balance"
    calls: list = []
    real = cm.make_plan

    def rec(*a, **k):
        calls.append(k)
        p = real(*a, **k)
        if k.get("priority") == "comfort":  # komfort: 2 °C over loftet
            p.flow_raise = float(k["flow_raise_free"] + 2)
            p.choices = [{"trin": x, "hævet": k["flow_raise_free"] + n, "kr": 40.0 + 5 * n, "kwh": 30.0, "el_kwh": 10.0, "rum": "Rum A",
                          "under": 0.4 - 0.1 * n, "temp": 19.6 + 0.1 * n, "ts": 1_795_000_000, "timer": 9 - n}
                         for n, x in enumerate(("economy", "balance", "comfort"))]
        return p

    with patch.object(cm, "make_plan", rec):
        await c.async_replan()
        hs = c.air[f"hydro:{s.sid}"]
        k = calls[-1]
        # uden kalibrering: lært fremløb 34 − 0,6·ude (−2 °C) = 35,2 = loftet; erfaringen ved −5…0 °C ude er 24 °C
        assert hs["low_loft"] == 35.2 and k["priority"] == "balance" and k["flow_raise_free"] == math.ceil(35.2 - 24)
        # højst det fremløb, varmepumpens største effekt giver gennem gulvet: 20,5 + 6 kW ÷ 0,25 kW/K = 44,5 °C
        assert hs["low_top"] == 44.5 and k["flow_raise_max"] == math.ceil(44.5 - 24)
        for key in ("since_flow", "last_change"):  # kommandoens fremløb ændres højst hvert kvarter: lad kvarteret være gået
            if c.commands[s.sid].get(key):
                c.commands[s.sid][key] -= 3600
        await ha.services.async_call("select", "select_option", {"entity_id": sel.entity_id, "option": "comfort"}, blocking=True)
        await ha.async_block_till_done()
    assert c.priority() == "comfort" and calls[-1]["priority"] == "comfort" and c.settings["priority"] == "comfort"
    assert ha.states.get(sel.entity_id).state == "comfort"
    # forvarmningen over loftet står i planens timer og skrives til varmepumpen (24 + 14 = 38 °C; loftet er 35,2)
    assert {x["flow"] for x in c.plans[s.sid]["hours"] if x["heat_kw"]} == {38.0} and writes[-1] == 38.0
    v = c.flow_search(s)
    assert v["forvarmer"] == 14.0 and v["mål_nu"] == 38.0 and v["loft"] == 35.2
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))
    pr = st.attributes["prioritet"]
    assert pr["valgt"] == "comfort" and [x["trin"] for x in pr["trin"]] == ["economy", "balance", "comfort"]
    assert pr["trin"][2]["hævet"] == 14 and pr["trin"][0]["kl"].startswith("20") and "ts" not in pr["trin"][0]
    # varmepumpens eget maksimum for fremløbsmålet er grænsen, når det ligger lavere
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 33, "min_temp": 20, "max_temp": 40})
    model = c.plan_inputs[s.sid][1]
    assert c._flow_top(s, model, 20.5) == 40.0  # noqa: SLF001
    # udgaven gemmes med tallene, så en opdatering kalibrerer ved opstart (en rettelse i kalibreringen virker straks)
    ver = json.loads((Path(cm.__file__).parent / "manifest.json").read_text(encoding="utf-8"))["version"]
    assert c._data()["sw"] == ver  # noqa: SLF001


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_ice_watch_sensor_reports_once(ha: HomeAssistant) -> None:
    """Isvagten: status og tal står i en føler på varmekilden. Bliver ydelsen ved med at være usædvanligt lav, kommer der
    én besked; grænserne for »lavt« holdes fast, mens det varer; og efter en normal periode kan en ny tilisning meldes."""
    ha.states.async_set("binary_sensor.afrimning", "off", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE,
                        subentries_data=[_sub({**HYD, "defrost": "binary_sensor.afrimning", "flow_temp": "sensor.frem"}, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda ev: events.append(ev.data))
    now = int(time.time())
    bounds = {"ren_low": 0.88, "snit_low": 0.86, "ren_normal": 1.01, "snit_normal": 0.98}
    cyc = [{"t": now - 3000 * (9 - i), "til": now - 3000 * (9 - i) + 2400, "min": 40, "ude": 0.5, "kw": 4.8, "ren": 0.8, "slut": 0.7,
            "snit": 0.78, "n": 6} for i in range(9)]
    w = {"status": "ice", "ref_n": 60, "low_run": 9, "low_hours": 6.0, "since": cyc[0]["t"], "bounds": bounds, "ren": 0.8, "snit": 0.78,
         "slut": 0.7, "latest": cyc[-1]["til"], "cycles": cyc[-8:], "defrost": {"n": 20, "gap_min": 48, "dur_min": 3.5, "last": now - 600},
         "updated": now}
    c._ice_sync = lambda _s: ({"123": [0.4, 0.15, 0.5, 33.0, 10]}, dict(w))  # noqa: SLF001
    await c._on_today(None)  # noqa: SLF001
    await ha.async_block_till_done()
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("ice_watch"))
    a = st.attributes
    assert st.state == "ice" and a["lave_i_træk"] == 9 and a["lav_i_timer"] == 6.0 and a["ren_pct"] == 80 and a["ren_lav_pct"] == 88
    assert a["ren_normal_pct"] == 101 and len(a["cyklusser"]) == 8 and all(x["lav"] for x in a["cyklusser"]) and a["cyklusser"][0]["ren_pct"] == 80
    assert a["afrimninger_24t"] == 20 and a["afrimning_hver_min"] == 48 and a["afrimning_varer_min"] == 3.5 and a["siden"].startswith("20")
    assert len(events) == 1 and events[0]["type"] == "drift" and "ise til" in events[0]["titel"] and "6 timer" in events[0]["kort"]
    assert "80 %" in events[0]["tekst"] and "ca. hver 48. minut" in events[0]["tekst"] and "3,5 min. ad gangen" in events[0]["tekst"]
    assert c.air[f"ice:{s.sid}"]["hold"] == bounds and s.slots["123"] == [0.4, 0.15, 0.5, 33.0, 10]
    await c._on_today(None)  # noqa: SLF001 – samme tilisning: ingen ny besked
    await ha.async_block_till_done()
    assert len(events) == 1
    # normal igen: grænserne slippes, og en ny tilisning meldes igen
    c._ice_sync = lambda _s: ({}, {**w, "status": "ok", "low_run": 0, "low_hours": 0.0, "since": None})  # noqa: SLF001
    await c._on_today(None)  # noqa: SLF001
    await ha.async_block_till_done()
    assert "hold" not in c.air[f"ice:{s.sid}"] and ha.states.get(st.entity_id).state == "ok" and len(events) == 1
    c._ice_sync = lambda _s: ({}, {**w, "status": "watch", "low_run": 3, "low_hours": 2.0})  # noqa: SLF001 – følg: vises, men ingen besked
    await c._on_today(None)  # noqa: SLF001
    await ha.async_block_till_done()
    assert ha.states.get(st.entity_id).state == "watch" and c.air[f"ice:{s.sid}"]["hold"] == bounds and len(events) == 1
    c._ice_sync = lambda _s: ({}, dict(w))  # noqa: SLF001
    await c._on_today(None)  # noqa: SLF001
    await ha.async_block_till_done()
    assert len(events) == 2
    # uden afrimningsføler er der ingen isvagt
    assert not [x for x in ha.states.async_all("sensor") if x.entity_id.endswith("ice_watch") and x.entity_id != st.entity_id]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_hot_water_plan_is_a_recommendation(ha: HomeAssistant) -> None:
    """Varmt vand: med en tankføler på den vandbårne kilde lægger Varmemodel en plan for varmt vand og viser den som en
    anbefaling (fra / normalt / højt) ved siden af det, varmepumpen faktisk står på. Brugerens tre temperaturer er
    indstillinger; »bad nu« giver »højt« med det samme. Varmemodel skriver intet til varmepumpen."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + 0.1 * (k % 5)} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.tank", "43.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("switch.vv", "off", {})
    ha.states.async_set("sensor.vv_maal", "45.0", {})
    ha.states.async_set("input_boolean.bad", "off", {})
    hyd = {**HYD, "dhw_temp": "sensor.tank", "dhw": "binary_sensor.vv", "dhw_switch": "switch.vv", "dhw_target": "sensor.vv_maal",
           "dhw_boost": "input_boolean.bad"}
    calls: list = []
    for dom, srv in (("switch", "turn_on"), ("switch", "turn_off"), ("climate", "set_temperature"), ("water_heater", "set_temperature")):
        ha.services.async_register(dom, srv, lambda call: calls.append(call))
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"}, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    await c.async_replan()
    await ha.async_block_till_done()
    get = lambda: next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("hot_water"))  # noqa: E731
    st = get()
    a = st.attributes
    # varm tank: ingen opvarmning nu; varmepumpen står også på fra – enige
    assert st.state == "off" and a["tank"] == 43.0 and a["varmepumpen_nu"] == "off" and a["enig"] is True
    assert (a["mindst"], a["normalt"], a["højt"]) == (40.0, 45.0, 50.0) and a["prioritet"] == "balance" and len(a["plan"]) >= 20
    assert a["tank_model"]["opvarmning_grader_pr_min"] == 0.3 and a["tank_model"]["lært_af_timer"] == 0  # endnu intet lært: standardmodellen
    assert a["næste_opvarmning"] and a["næste_opvarmning"]["mål"] in (45.0, 50.0) and a["timer_under_mindst"] == 0
    nums = {x.entity_id.split(".")[1].split("_", 1)[1]: x.state for x in ha.states.async_all("number") if "hot_water" in x.entity_id}
    assert len(nums) == 3
    # Tanken krydser »mindst« nedad (flere bade i træk): en ny plan bestilles med det samme – ikke ved et fald over grænsen
    ha.states.async_set("sensor.tank", "41.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    assert not c._dhw_pending.get(f"r:{s.sid}")  # noqa: SLF001
    ha.states.async_set("sensor.tank", "38.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    assert c._dhw_pending.get(f"r:{s.sid}")  # noqa: SLF001
    c._dhw_pending.pop(f"r:{s.sid}")()  # noqa: SLF001
    # kold tank: varm nu – varmepumpen står stadig på fra, så de er uenige
    ha.states.async_set("sensor.tank", "36.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await c.async_replan()
    await ha.async_block_till_done()
    a = get().attributes
    assert get().state == "normal" and a["mål"] == 45.0 and a["plan"][0]["varmer"] and a["enig"] is False
    # varmepumpen står på til med mål 45: enige igen
    ha.states.async_set("switch.vv", "on", {})
    await c.async_replan()
    await ha.async_block_till_done()
    assert get().attributes["varmepumpen_nu"] == "normal" and get().attributes["enig"] is True
    # »mindst« sat langt ned: tanken holder hele perioden, ingen opvarmning
    c.settings["dhw_min"] = 25.0
    await c.async_replan()
    await ha.async_block_till_done()
    assert get().state == "off" and get().attributes["mindst"] == 25.0 and get().attributes["opvarmninger"] == 0
    # »bad nu«: højt med det samme
    ha.states.async_set("input_boolean.bad", "on", {})
    await c.async_replan()
    await ha.async_block_till_done()
    assert get().state == "high" and get().attributes["mål"] == 50.0 and get().attributes["bad_nu"] is True
    assert not calls and c.dhw[s.sid]["plan"]["state"] == "high"  # kun anbefaling: intet er skrevet til varmepumpen


async def test_known_prices_are_held_when_the_source_deviates(ha: HomeAssistant) -> None:
    """Prisen skal være på plads, før planen bygger på den (0.45.0): giver priskilden – fx lige efter en genstart – en
    liste, der afviger fra de kendte timers pris (uden tariffer), holder planen de kendte priser i op til 30 min."""
    from custom_components.varmemodel.inputs import price_deviation
    from custom_components.varmemodel.zones import schedule_string

    ref = {k * 3600: 2.0 + 0.1 * (k % 5) for k in range(12)}
    assert price_deviation(dict(ref), ref) is None and price_deviation({k: v + 0.01 for k, v in ref.items()}, ref) is None
    assert abs(price_deviation({k: v - 0.6 for k, v in ref.items()}, ref) - 0.6 / 2.2) < 0.02
    assert price_deviation({0: 1.0, 3600: 1.0}, ref) is None  # for få fælles timer til at dømme
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    def items(shift: float, n: int = 24) -> list:
        return [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": round(2.0 + 0.1 * (k % 5) + shift, 3)} for k in range(n)]
    ha.states.async_set("sensor.pris", "2.0", {"timer": items(0.0)})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"}, subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    await c.async_replan()
    await ha.async_block_till_done()
    assert "price_ref" not in c.air  # lige efter start gemmes den første liste ikke som »kendt« – kilden kan selv være ufuldstændig
    c._started -= 1300  # noqa: SLF001
    await c.async_replan()
    await ha.async_block_till_done()
    plan = lambda: next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))  # noqa: E731
    price0 = [x["price"] for x in c.plans[s.sid]["hours"][:6]]
    assert c.air["price_ref"]["e"] == "sensor.pris" and len(c.air["price_ref"]["h"]) >= 24 and plan().attributes["pris_holdt"] is None
    # priskilden mister tarifferne (alle timer 0,6 kr lavere) og får samtidig flere timer: de kendte priser holdes,
    # og de nye timer bruges ikke endnu
    ha.states.async_set("sensor.pris", "1.4", {"timer": items(-0.6, 30)})
    await c.async_replan()
    await ha.async_block_till_done()
    assert [x["price"] for x in c.plans[s.sid]["hours"][:6]] == price0 and len(c.plans[s.sid]["hours"]) <= 24
    held = plan().attributes["pris_holdt"]
    assert held and 20 <= held["afvigelse_pct"] <= 35 and plan().attributes["inputs_ok"] is True
    # … og zonerne er dem, hele døgnet gav: de kendte priser begynder ved nu, og resten af døgnet må ikke deles i tredjedele
    # for sig (0.100.2 – en gul time blev rød efter en genstart)
    today = c._local_day(h0)  # noqa: SLF001
    whole = {h0 + k * 3600: "y" for k in range(-23, 24) if c._local_day(h0 + k * 3600) == today}  # noqa: SLF001
    if min(whole) < h0:  # (kører prøven i døgnets første time, er resten af døgnet det hele)
        c.air["zones"], c.zone_codes = schedule_string(whole), {}
        for _round in range(2):  # også et kvarter efter
            await c.async_replan()
            assert plan().attributes["pris_holdt"] and {t_: z for t_, z in c.zone_codes.items() if c._local_day(t_) == today} == whole  # noqa: SLF001
    # kilden er på plads igen: holdet slipper, og de nye timer kommer med
    ha.states.async_set("sensor.pris", "2.0", {"timer": items(0.0, 30)})
    await c.async_replan()
    await ha.async_block_till_done()
    assert plan().attributes["pris_holdt"] is None and len(c.plans[s.sid]["hours"]) == 30 and c._price_hold_since is None  # noqa: SLF001
    # en varig ændring (fx nye tariffer): efter 30 min. er den nye liste den rigtige
    ha.states.async_set("sensor.pris", "2.5", {"timer": items(0.5, 30)})
    await c.async_replan()
    await ha.async_block_till_done()
    assert plan().attributes["pris_holdt"] and [x["price"] for x in c.plans[s.sid]["hours"][:6]] == price0
    c._price_hold_since -= 1900  # noqa: SLF001
    await c.async_replan()
    await ha.async_block_till_done()
    assert plan().attributes["pris_holdt"] is None and c.plans[s.sid]["hours"][0]["price"] == round(price0[0] + 0.5, 3)


async def test_hot_water_watchdog_reports_when_nothing_heats(ha: HomeAssistant) -> None:
    """Vagt på virkningen (0.45.0): varmt vand er slået til med målet over tanken, men varmepumpen varmer ikke, og tanken
    stiger ikke – efter 20 min. kommer én driftsbesked, føleren viser det, og når varmepumpen så går i gang, rettes
    tankens startgrænse til det, der blev set."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.tank", "36.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("switch.vv", "on", {})
    ha.states.async_set("binary_sensor.vv", "off", {})
    ha.states.async_set("climate.vv", "auto", {"temperature": 45.0, "min_temp": 40, "max_temp": 55})
    hyd = {**HYD, "dhw_temp": "sensor.tank", "dhw": "binary_sensor.vv", "dhw_switch": "switch.vv", "dhw_target": "climate.vv"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"}, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    for dom, srv in (("switch", "turn_on"), ("switch", "turn_off"), ("climate", "set_temperature")):
        ha.services.async_register(dom, srv, lambda call: None)
    events: list = []
    ha.bus.async_listen("varmemodel_varsel", lambda ev: events.append(ev.data))
    await c.async_set_dhw_control(s, True)
    await ha.async_block_till_done()
    st = c.air[f"dhw:{s.sid}"]
    hw = lambda: next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("hot_water"))  # noqa: E731
    # til og mål over tanken, men ingen opvarmning: vagten begynder at vente – endnu ingen besked
    assert c.dhw[s.sid]["plan"]["state"] == "normal" and st["wait"]["tank"] == 36.0 and not events and hw().attributes["varmer_ikke"] is None
    # tanken stiger: noget varmer – ventetiden begynder forfra
    st["wait"]["t"] -= 1500
    ha.states.async_set("sensor.tank", "36.5", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await c.async_replan()
    await ha.async_block_till_done()
    assert st["wait"]["tank"] == 36.5 and not events
    # 20 min. uden stigning: én besked, og føleren viser det
    st["wait"]["t"] -= 1500
    await c.async_replan()
    await ha.async_block_till_done()
    assert len(events) == 1 and events[0]["type"] == "drift" and "varmer ikke" in events[0]["titel"] and "36,5" in events[0]["kort"]
    assert hw().attributes["varmer_ikke"]["tank"] == 36.5 and hw().attributes["varmer_ikke"]["mål"] == 45.0
    await c.async_replan()
    await ha.async_block_till_done()
    assert len(events) == 1  # kun én besked pr. hændelse
    # varmepumpen går i gang ved 35 °C: startgrænsen rettes til det sete (45 − 35 + 0,2), og vagten er rolig igen
    ha.states.async_set("sensor.tank", "35.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("binary_sensor.vv", "on", {})
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    assert st["model"]["gap"] == 10.2 and st["model"]["gap_t"] > now - 700 and "stalled" not in st and "wait" not in st
    assert hw().attributes["varmer_ikke"] is None and len(events) == 1
    # en pause lige efter en opvarmning (varmepumpens egen ventetid) er ikke en fejl
    ha.states.async_set("binary_sensor.vv", "off", {})
    ha.states.async_set("sensor.tank", "38.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    assert "wait" not in st and len(events) == 1


async def test_hot_water_heater_alone_runs_to_the_target(ha: HomeAssistant) -> None:
    """Elpatronen alene er en opvarmning (0.47.0): 30/11-2026 startede varmepumpen ikke (tanken lå over dens egen
    startgrænse), elpatronen tog over – og Varmemodel slukkede ved planens slut midt i opvarmningen ved 42,4 °C. Nu kører
    den færdig til målet, og elpatronens el i dag lægges sammen."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.tank", "41.5", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("switch.vv", "on", {})
    ha.states.async_set("binary_sensor.vv", "off", {})
    ha.states.async_set("binary_sensor.elpatron", "on", {})
    ha.states.async_set("climate.vv", "auto", {"temperature": 45.0, "min_temp": 40, "max_temp": 55})
    hyd = {**HYD, "dhw_temp": "sensor.tank", "dhw": "binary_sensor.vv", "dhw_switch": "switch.vv", "dhw_target": "climate.vv",
           "dhw_heater": "binary_sensor.elpatron"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"}, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    calls: list = []
    for dom, srv in (("switch", "turn_on"), ("switch", "turn_off"), ("climate", "set_temperature")):
        ha.services.async_register(dom, srv, lambda call: calls.append((call.domain, call.service, dict(call.data))))
    assert any(x.entity_id.endswith("booster_heater_power") for x in ha.states.async_all("number"))
    await c.async_set_dhw_control(s, True)
    await ha.async_block_till_done()
    d = c.dhw[s.sid]
    # varmepumpen varmer ikke, men elpatronen gør: opvarmningen er i gang og kører mod målet – der slukkes ikke
    assert d["running"] and d["plan"]["state"] == "normal" and ("switch", "turn_off", {"entity_id": "switch.vv"}) not in calls
    assert d["heater"]["on"] and d["heater"]["kw"] == 3.0 and d["heater"]["runs_today"] == 1
    # 20 minutter senere: 1 kWh el med 3 kW
    c.air[f"heater:{s.sid}"]["t"] -= 1200
    ha.states.async_set("sensor.tank", "43.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await c.async_replan()
    await ha.async_block_till_done()
    d = c.dhw[s.sid]
    assert abs(d["heater"]["kwh_today"] - 1.0) < 0.02 and d["running"] and ("switch", "turn_off", {"entity_id": "switch.vv"}) not in calls
    hw = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("hot_water"))
    assert hw.attributes["elpatron"]["kwh_el_i_dag"] == d["heater"]["kwh_today"]
    # elpatronen slukker ved målet: så er opvarmningen færdig, og varmt vand slås fra
    ha.states.async_set("binary_sensor.elpatron", "off", {})
    ha.states.async_set("sensor.tank", "45.2", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    assert ("switch", "turn_off", {"entity_id": "switch.vv"}) in calls and not c.dhw[s.sid]["heater"]["on"]


async def test_hot_water_control_writes_the_plan(ha: HomeAssistant) -> None:
    """»Varmemodel styrer varmt vand«: planens fra / normalt / højt skrives til varmepumpen – målet først, så til; kun ved
    en forskel. En opvarmning i gang kører færdig; i en blokering er det fra (undtagen »bad nu«); målet holdes inden for
    det, entiteten tager imod; og følger varmepumpen ikke med, skrives der til reserven. Varmeplanen får at vide, hvor
    meget af timen varmt vand tager."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + 0.1 * (k % 5)} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.tank", "36.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("switch.vv", "off", {})
    ha.states.async_set("binary_sensor.vv", "off", {})
    ha.states.async_set("sensor.prisstatus", "grøn")
    ha.states.async_set("climate.vv", "auto", {"temperature": 40.0, "min_temp": 40, "max_temp": 55})
    ha.states.async_set("water_heater.sky", "off", {"temperature": 40.0, "min_temp": 40, "max_temp": 54, "operation_list": ["off", "heat_pump"]})
    ha.states.async_set("input_boolean.bad", "off", {})
    hyd = {**HYD, "dhw_temp": "sensor.tank", "dhw": "binary_sensor.vv", "dhw_switch": "switch.vv", "dhw_target": "climate.vv",
           "dhw_boost": "input_boolean.bad", "dhw_fallback": "water_heater.sky"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2,
                        data={**HOUSE, "price_entity": "sensor.pris", "block_now_entity": "sensor.prisstatus", "block_now_states": "rød"},
                        subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    calls: list = []
    for dom, srv in (("switch", "turn_on"), ("switch", "turn_off"), ("climate", "set_temperature"), ("water_heater", "set_temperature"),
                     ("water_heater", "set_operation_mode")):
        ha.services.async_register(dom, srv, lambda call: calls.append((call.domain, call.service, dict(call.data))))
    # hele døgnet er brugstid (fra = til og intet lært): kold tank → varm nu. Styringen er fra: intet skrives
    await c.async_replan()
    await ha.async_block_till_done()
    assert c.dhw[s.sid]["plan"]["state"] == "normal" and not calls and not c.dhw[s.sid]["busy"]
    names = {x.entity_id for x in ha.states.async_all("switch")} | {x.entity_id for x in ha.states.async_all("select")} | {x.entity_id for x in ha.states.async_all("time")}
    assert any(x.endswith("controls_hot_water") for x in names) and any(x.endswith("hot_water_priority") for x in names)
    assert sum(1 for x in names if "hot_water_is_used" in x) == 2
    # styringen til: først målet, så til
    await c.async_set_dhw_control(s, True)
    await ha.async_block_till_done()
    assert calls == [("climate", "set_temperature", {"entity_id": "climate.vv", "temperature": 45.0}), ("switch", "turn_on", {"entity_id": "switch.vv"})]
    d = c.dhw[s.sid]
    assert d["control"] and d["writes"] == 2 and d["last"]["wrote"] == ["mål 45 °C", "on"] and d["last"]["via"] == "primary"
    # varmeplanen får timens andel: opvarmningens minutter plus pausen omkring den
    assert d["busy"] and abs(d["busy"][d["plan"]["hours"][0]["ts"]] - min(0.9, (d["plan"]["hours"][0]["min"] + 10.0) / 60)) < 0.02
    # varmepumpen følger med: intet nyt at skrive
    calls.clear()
    ha.states.async_set("switch.vv", "on", {})
    ha.states.async_set("climate.vv", "auto", {"temperature": 45.0, "min_temp": 40, "max_temp": 55})
    ha.states.async_set("binary_sensor.vv", "on", {})
    await c.async_replan()
    await ha.async_block_till_done()
    assert not calls
    # midt i opvarmningen (tanken tættere på målet end startgrænsen): planen regner den færdig – der slukkes ikke
    ha.states.async_set("sensor.tank", "43.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await c.async_replan()
    await ha.async_block_till_done()
    assert not calls and c.dhw[s.sid]["plan"]["state"] == "normal" and c.dhw[s.sid]["running"] and c.dhw[s.sid]["agree"]
    # Varmepumpen stopper ved sin egen grænse under målet, men tanken stiger stadig (en elpatron tager toppen):
    # opvarmningen kører færdig – der slukkes ikke (0.44.3)
    ha.states.async_set("binary_sensor.vv", "off", {})
    ha.states.async_set("sensor.tank", "43.5", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    d = c.dhw[s.sid]
    assert not calls and d["plan"]["state"] == "normal" and d["running"] and d["tail"] and c.air[f"dhw:{s.sid}"]["fin"]["tank"] == 43.5
    hw = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("hot_water"))
    assert hw.attributes["kører_færdig"] is True and hw.attributes["opvarmning_i_gang"] is True
    # tanken står stille, men kun kort: der ventes stadig
    await c.async_replan()
    await ha.async_block_till_done()
    assert not calls and c.dhw[s.sid]["tail"]
    # opvarmningen er færdig: fra
    ha.states.async_set("binary_sensor.vv", "off", {})
    ha.states.async_set("sensor.tank", "45.5", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await c.async_replan()
    await ha.async_block_till_done()
    assert calls == [("switch", "turn_off", {"entity_id": "switch.vv"})] and c.dhw[s.sid]["plan"]["state"] == "off"
    assert not c.dhw[s.sid]["tail"] and "fin" not in c.air[f"dhw:{s.sid}"]
    calls.clear()
    ha.states.async_set("switch.vv", "off", {})
    # blokeret lige nu og kold tank: der tændes ikke
    ha.states.async_set("sensor.prisstatus", "rød")
    ha.states.async_set("sensor.tank", "35.0", {"state_class": "measurement", "unit_of_measurement": "°C"})
    await c.async_replan()
    await ha.async_block_till_done()
    assert not calls
    # »bad nu« gælder også i en blokering: højt – men kun så højt, som varmepumpen tager imod (55), og kun én gang
    c.settings["dhw_high"] = 60.0
    ha.states.async_set("input_boolean.bad", "on", {})
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    assert ("climate", "set_temperature", {"entity_id": "climate.vv", "temperature": 55.0}) in calls and calls[-1] == ("switch", "turn_on", {"entity_id": "switch.vv"})
    n = len(calls)
    ha.states.async_set("switch.vv", "on", {})
    ha.states.async_set("climate.vv", "auto", {"temperature": 55.0, "min_temp": 40, "max_temp": 55})
    await c.async_replan()
    await ha.async_block_till_done()
    assert len(calls) == n
    # »bad nu« fra, stadig blokeret: fra med det samme – også midt i en opvarmning
    ha.states.async_set("binary_sensor.vv", "on", {})
    ha.states.async_set("input_boolean.bad", "off", {})
    await ha.async_block_till_done()
    await c.async_replan()
    await ha.async_block_till_done()
    assert calls[-1] == ("switch", "turn_off", {"entity_id": "switch.vv"})
    # varmepumpen følger ikke med (kontakten står stadig på til ved tjekket): reserven får besked – og kun, hvis den
    # heller ikke viser det ønskede
    calls.clear()
    await c._dhw_apply(s, time.time(), recheck=True)
    assert calls == []  # reserven står allerede på fra
    ha.states.async_set("water_heater.sky", "heat_pump", {"temperature": 45.0, "min_temp": 40, "max_temp": 54, "operation_list": ["off", "heat_pump"]})
    await c._dhw_apply(s, time.time(), recheck=True)
    assert calls == [("water_heater", "set_operation_mode", {"entity_id": "water_heater.sky", "operation_mode": "off"})]
    assert c.dhw[s.sid]["last"]["via"] == "fallback" and c.dhw[s.sid]["fallback"]
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("hot_water"))
    assert st.attributes["styrer"] is True and st.attributes["seneste_skrivning"]["via"] == "fallback" and st.attributes["reserve_brugt"]
    # styringen fra igen: intet skrives, uanset planen
    calls.clear()
    await c.async_set_dhw_control(s, False)
    ha.states.async_set("sensor.prisstatus", "grøn")
    await c.async_replan()
    await ha.async_block_till_done()
    assert not calls and c.dhw[s.sid]["plan"]["state"] == "normal" and not c.dhw[s.sid]["busy"]


async def test_air_priority_min_fan_and_shared_steps(ha: HomeAssistant) -> None:
    """Luft-luft: kilden har sin egen prioritet (økonomi – balance – komfort; den gamle »Opstart« oversættes og dens
    entitet fjernes), en min. blæser, der former stigen, og trin uden egne målinger låner de andre blæseres tal –
    også starttrinnet lært med en anden maks. blæser."""
    from homeassistant.helpers import entity_registry as er

    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "19.0", {"state_class": "measurement"})
    ha.states.async_set("climate.ll", "off", {"fan_modes": ["Auto", "Low", "Mid", "High"], "preset_modes": ["none", "quiet"],
                                               "swing_modes": ["Auto", "Up"], "temperature": 20, "fan_mode": "Low"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub({**AIR, "climate": "climate.ll"}, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 22.5}, subentry_type="room", title="Loft", unique_id=None))
    # den gamle »Opstart«-entitet fra før 0.29 ligger i registret
    old = er.async_get(ha).async_get_or_create("select", DOMAIN, f"{e.entry_id}_{air}_air_start", config_entry=e, suggested_object_id="ll_start_up")
    # … og tallet »Maks. fremløb over det lærte«, som også er fjernet i 0.29 (planen hæver selv efter prioriteten)
    old_fm = er.async_get(ha).async_get_or_create("number", DOMAIN, f"{e.entry_id}_flow_margin", config_entry=e, suggested_object_id="hus_flow_margin")
    # … og 0.36.0's eget »bad nu«-tal (0.36.1: »bad nu« og »før lange blokeringer« deler igen »højt«)
    old_bath = er.async_get(ha).async_get_or_create("number", DOMAIN, f"{e.entry_id}_dhw_bath", config_entry=e, suggested_object_id="hus_hot_water_bath_now")
    for svc in ("set_hvac_mode", "set_fan_mode", "set_temperature", "set_preset_mode"):
        ha.services.async_register("climate", svc, lambda call: None)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    assert er.async_get(ha).async_get(old.entity_id) is None and er.async_get(ha).async_get(old_fm.entity_id) is None
    assert er.async_get(ha).async_get(old_bath.entity_id) is None
    assert not any("flow_margin" in x.unique_id or "above_the_learned" in x.entity_id for x in er.async_entries_for_config_entry(er.async_get(ha), e.entry_id))
    c = e.runtime_data
    s = c.sources[air]
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c._recent_sync = lambda s, a, b: ({}, {})
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "High"
    sel = lambda end: next(x for x in ha.states.async_all("select") if x.entity_id.endswith(end) and "luft_luft" in x.entity_id)  # noqa: E731
    pr = sel("priority")
    assert pr.state == "balance" and pr.attributes["options"] == ["economy", "balance", "comfort"]
    # den gamle »Opstart« oversættes: hurtig = komfort, rolig = balance – til brugeren vælger selv
    c.settings[f"{air}.air_start"] = "hurtig"
    assert c.air_setting(s, "air_priority") == "comfort"
    c.settings[f"{air}.air_start"] = "rolig"
    assert c.air_setting(s, "air_priority") == "balance"
    await ha.services.async_call("select", "select_option", {"entity_id": pr.entity_id, "option": "economy"}, blocking=True)
    await ha.async_block_till_done()
    assert c.air_setting(s, "air_priority") == "economy" and sel("priority").state == "economy"
    # »Økonomi: må gå under gulvet med«: husets tal gælder kun på økonomi, og luft-luft-kilden kan have sit eget (0.45.0)
    assert c.economy_for(s) == 0.0 and c.air_setting(s, "air_economy") == "house"
    c.settings["economy"] = 1.5
    assert c.economy_for(s) == 1.5 and c.economy_for(None) == 0.0  # huset står på balance: dér gælder tallet ikke
    eco = sel("in_red_hours_by")
    assert eco.state == "house" and eco.attributes["options"][:3] == ["house", "0.0", "0.5"]
    await ha.services.async_call("select", "select_option", {"entity_id": eco.entity_id, "option": "2.0"}, blocking=True)
    await ha.async_block_till_done()
    assert c.economy_for(s) == 2.0 and sel("in_red_hours_by").state == "2.0"
    c.settings[f"{air}.air_priority"] = "balance"
    assert c.economy_for(s) == 0.0
    c.settings[f"{air}.air_priority"] = "economy"
    c.settings.pop("economy")
    c.settings.pop(f"{air}.air_economy")
    step = lambda: next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("ladder_step") or x.entity_id.endswith("air_step"))  # noqa: E731
    assert step().attributes["prioritet"] == "economy" and step().attributes["min_blæser"] is None
    assert len(step().attributes["trin_liste"]) == 2 * 4  # få niveauer (0.48.0): quiet + højeste blæser på 4 temperaturer
    # min. blæser: »quiet« og de lave blæsere udgår
    mf = sel("min_fan")
    assert mf.state == "quiet" and mf.attributes["options"] == ["quiet", "Low", "Mid", "High"]
    await ha.services.async_call("select", "select_option", {"entity_id": mf.entity_id, "option": "Mid"}, blocking=True)
    await ha.async_block_till_done()
    lst = step().attributes["trin_liste"]
    assert [(x["blæser"], x["setpunkt"]) for x in lst[:3]] == [("Mid", 19.5), ("High", 19.5), ("Mid", 20.5)]
    assert len(lst) == 2 * 4 and step().attributes["min_blæser"] == "Mid"
    # det, der er lært med en anden blæser, deles: virkningen på samme setpunkt over gulvet – og starttrinnet. Forbruget
    # deles ikke (0.52.0): det er trinnets egne målinger pr. blæser og setpunkt
    c.air[air]["wsp"] = _w_by_level(lst, {"Mid|20.5": 300, "Mid|22.5": 600})
    c.air[air]["wsp_n"] = {k: 5 for k in c.air[air]["wsp"]}
    c.air[air]["eff"] = {"Mid +1.0": [5.0, 10.0, 12], "Mid +3.0": [3.0, 10.0, 12]}
    c.air[air]["start"] = {"0": "Mid +1.0"}
    c.air[air]["on"], c.air[air]["step"] = False, None
    c.settings[f"{air}.air_priority"] = "comfort"
    await c.async_replan()
    await ha.async_block_till_done()
    a = step().attributes
    by = {(x["blæser"], x["setpunkt"]): x for x in a["trin_liste"]}
    assert (by[("High", 20.5)]["w"], by[("High", 20.5)]["w_kilde"]) == (None, None) and by[("High", 20.5)]["virkning_kilde"] == "delt"
    assert (by[("Mid", 20.5)]["w"], by[("Mid", 20.5)]["w_kilde"], by[("Mid", 20.5)]["w_målinger"]) == (300, "trin", 5)
    assert by[("High", 20.5)]["grader_pr_kwh_el"] == 0.5 and by[("High", 20.5)]["målinger"] == 12
    assert by[("High", 21.5)]["w"] is None and by[("High", 21.5)]["virkning_kilde"] == "skøn"
    assert a["starttrin"] == {"0": "Mid +1.0"}
    if c.commands[air].get("on"):  # planen varmer (rummet er under gulvet): starter på den lærte temperatur, højeste blæser
        assert a["trin"] == next(k for k, x in enumerate(a["trin_liste"]) if (x["blæser"], x["setpunkt"]) == ("High", 20.5))


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_frost_price_and_ice_watch_reach_the_plan(ha: HomeAssistant) -> None:
    """Rimens pris: isvagten lærer, hvad en afrimning tager fra gulvvandet; sammen med afrimninger pr. kWh varme for hvert
    udebånd (kalibreringen) bliver det planens faktor – i rimvejr får huset mindre af den målte varme. Og bliver
    lamelfladen ikke ren (isvagten »følg« eller »is«), hæver planen ikke fremløbet over loftet, uanset prioriteten."""
    import math
    from unittest.mock import patch

    from custom_components.varmemodel import coordinator as cm

    ha.states.async_set("binary_sensor.afrimning", "off", {})
    c, s = await _lv_entry(ha, extra_source={"defrost": "binary_sensor.afrimning", "flow_temp": "sensor.frem"})
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    now = int(time.time())
    w = {"status": "ok", "ref_n": 60, "low_run": 0, "low_hours": 0.0, "since": None, "bounds": None, "ren": 1.0, "snit": 1.0, "slut": 0.9,
         "latest": now - 600, "cycles": [], "defrost": {"n": 4, "gap_min": 50, "dur_min": 3.5, "last": now - 600}, "updated": now,
         "defrost_new": [{"t": now - 3000, "min": 3.5, "q": 0.31, "flow": 15.0}, {"t": now - 6000, "min": 3.4, "q": 0.29, "flow": 15.0},
                         {"t": now - 2 * 86400, "min": 3.6, "q": 0.30, "flow": 15.0}, {"t": now - 400, "q": None}]}
    c.air.setdefault(f"ice:{s.sid}", {})["defq"] = {str(now - 40 * 86400): [0.9, 3.0]}  # ældre end 30 døgn: glemmes
    c._ice_sync = lambda _s: ({}, {**w, "defrost": dict(w["defrost"]), "defrost_new": list(w["defrost_new"])})  # noqa: SLF001
    for f in ("_cop_today_sync", "_health_sync"):
        if hasattr(c, f):
            setattr(c, f, lambda _s: None)
    await c._on_today(None)  # noqa: SLF001
    await ha.async_block_till_done()
    dq = c.air[f"ice:{s.sid}"]["defq"]
    assert len(dq) == 4 and dq[str(now - 400)] == [None, None] and str(now - 40 * 86400) not in dq
    assert s.ice["defrost"]["q"] == 0.30 and s.ice["defrost"]["q_n"] == 3 and s.ice["defrost"]["q_day"] == 0.6 and s.ice["defrost"]["q_day_n"] == 2
    assert c._frost_points(s) == []  # noqa: SLF001 – afrimninger pr. kWh varme er ikke lært endnu
    s.accepted["defrost"] = {"value": 0.5, "extra": {"per_kwh": [{"t_out": -1.0, "per_kwh": 0.25, "kwh": 80.0}, {"t_out": 8.0, "per_kwh": 0.0, "kwh": 80.0}],
                                                     "per_kwh_all": 0.125}}
    pts = c._frost_points(s)  # noqa: SLF001
    assert [a for a, _ in pts] == [-1.0, 8.0] and abs(pts[0][1] - (1 - 0.075) / (1 - 0.0375)) < 1e-3 and pts[1][1] > 1.03
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("ice_watch"))
    await c.async_replan()
    await ha.async_block_till_done()
    a = ha.states.get(st.entity_id).attributes
    assert a["afrimning_tager_kwh_varme"] == 0.30 and a["afrimning_tager_lært_af"] == 3 and a["rim_24t_kwh_varme"] == 0.6
    assert [x["ude"] for x in a["rim_faktor"]] == [-1.0, 8.0] and a["rim_faktor"][0]["pct"] < 100 < a["rim_faktor"][1]["pct"] and a["fremløb_holdes"] is False
    # planen: ude er −2 °C i testen – varmetimerne har rimens faktor, og begrundelsen siger det
    hrs = [x for x in c.plans[s.sid]["hours"] if x["heat_kw"]]
    assert hrs and all(x["frost"] == round(pts[0][1], 3) for x in hrs) and c.plan_inputs[s.sid][1].frost == tuple(pts)
    assert "rim: i de koldeste varmetimer får huset 4 % mindre" in c.plans[s.sid]["reason"]
    # isvagten melder »følg«: planen må ikke hæve fremløbet over loftet (kun op til det)
    calls: list = []
    real = cm.make_plan

    def rec(*a_, **k):
        calls.append(k)
        return real(*a_, **k)

    with patch.object(cm, "make_plan", rec):
        await c.async_replan()
        free = calls[-1]["flow_raise_free"]
        assert calls[-1]["flow_raise_max"] > free and not c.air[f"hydro:{s.sid}"].get("ice_hold")
        s.ice = {**s.ice, "status": "watch"}
        await c.async_replan()
        hs = c.air[f"hydro:{s.sid}"]
        assert calls[-1]["flow_raise_max"] == calls[-1]["flow_raise_free"] == free and hs["ice_hold"] and hs["low_top"] == hs["low_loft"]
        assert "isvagt: lamelfladen bliver ikke ren" in c.plans[s.sid]["reason"]
        assert ha.states.get(st.entity_id).attributes["fremløb_holdes"] is True
        s.ice = {**s.ice, "status": "ok"}
        await c.async_replan()
        assert calls[-1]["flow_raise_max"] > free and "ice_hold" not in c.air[f"hydro:{s.sid}"] and math.isclose(c.air[f"hydro:{s.sid}"]["low_top"], 44.5)


LIFT_TABLE = [[2.0, 3.18, 10], [3.0, 3.18, 55], [4.0, 3.59, 69], [5.0, 3.74, 138], [6.0, 4.25, 112], [7.0, 5.21, 92], [8.0, 6.52, 33],
              [9.0, 7.1, 23], [10.0, 7.6, 13], [11.0, 7.6, 10]]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_heat_up_follows_the_return_by_priority(ha: HomeAssistant) -> None:
    """Opvarmningen: på vej mod planens fremløb står målet prioritetens løft over returen og følger den op (økonomi: varmepumpens
    rolige område, balance: midt imellem), komfort går direkte. Loftet falder ikke af et kort dyk i returen (det følger først
    med ned over kvarterer – se prøven nedenfor); varmt vand flytter det ikke; en målt effekt under den laveste stabile løfter
    1 °C; dækker trinnets effekt ikke husets behov, bestemmer rummene; og uden lært tabel er alt som før."""
    c, s = await _lv_entry(ha, {"boost_entity": "input_boolean.fryser"})
    s.conf.update(compressor="binary_sensor.komp", defrost="binary_sensor.afrim", dhw="binary_sensor.vv", flow_temp="sensor.frem")
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    for e, v in (("binary_sensor.afrim", "off"), ("binary_sensor.vv", "off"), ("sensor.frem", "26.0"), ("binary_sensor.komp", "on"),
                 ("input_boolean.fryser", "off")):
        ha.states.async_set(e, v)
    ha.states.async_set("sensor.vp_varme", "100.0", {"unit_of_measurement": "kWh"})
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    c._low_rooms_sync = lambda _s: []  # noqa: SLF001
    c._comp_stops_sync = lambda _s, _since: []  # noqa: SLF001
    now = time.time()
    hs.update(low=24.0, low_t=now, start_t=now - 3000, comp_on_t=now - 3000, low_loft=35.0, low_top=40.0, low_raise=11.0)
    plan = [{"flow": 35.0, "blocked": False}]
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 24, "min_temp": 20, "max_temp": 45})
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 35.0 and "appr" not in hs and c.flow_search(s)["opvarmning"] is None  # intet lært: direkte som før
    hs["lift"] = {"t": now, "tabel": LIFT_TABLE}
    s.accepted["min_power"], s.accepted["max_power"] = {"value": 1.5}, {"value": 5.7}
    c.settings["priority"] = "economy"
    ha.states.async_set("sensor.retur", "22.0")
    await c._flow_apply(s, plan, False)
    a = hs["appr"]
    assert calls[-1] == 26.0 and a["aktiv"] and a["løft"] == 4.0 and a["kw"] == 3.59 and a["v"] == 26.0 and a["dækker"]
    v = c.flow_search(s)
    assert v["mål_nu"] == 26.0 and v["tekst"].startswith("Opvarmning (økonomi): retur + 4 °C ≈ 3,6 kW, op mod 35 °C. Nu 26 °C.")
    assert "Forvarmer: 35 °C (søgningens 24 °C + 11 °C)" in v["tekst"]
    o = v["opvarmning"]
    assert o["aktiv"] and o["trin"] == "economy" and o["valg"]["economy"] == {"løft": 4.0, "kw": 3.59} and o["valg"]["balance"] == {"løft": 6.0, "kw": 4.25}
    assert o["fuld"] == {"løft": 10.0, "kw": 7.6} and o["tabel"] == LIFT_TABLE and o["loft_nu"] == 26.0 and o["mål"] == 35.0
    assert f"appr:{s.sid}" in c._hydro_pending  # noqa: SLF001 – returen følges igen om lidt
    # gulvet bliver varmere: loftet følger returen op – og falder ikke af et kort dyk i returen
    ha.states.async_set("sensor.retur", "24.0")
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 28.0
    ha.states.async_set("sensor.retur", "22.5")
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 28.0 and hs["appr"]["v"] == 28.0
    # varmt vand: returen siger intet om gulvet – loftet flyttes ikke (heller ikke lige efter)
    ha.states.async_set("binary_sensor.vv", "on")
    ha.states.async_set("sensor.retur", "45.0")
    await c._flow_apply(s, plan, False)
    assert hs["appr"]["v"] == 28.0
    ha.states.async_set("binary_sensor.vv", "off")
    hs["dhw_off_t"] = time.time() - 100
    await c._flow_apply(s, plan, False)
    assert hs["appr"]["v"] == 28.0
    hs["dhw_off_t"] = 0
    ha.states.async_set("sensor.retur", "24.0")
    # den målte effekt ligger under varmepumpens laveste stabile (pumpen kører langsomt): løftet hæves 1 °C – højst 2
    hs["appr"]["q"] = [[time.time() - 900, 99.7]]  # 0,3 kWh varme på et kvarter = 1,2 kW
    await c._flow_apply(s, plan, False)
    assert hs["appr"]["trim"] == 1 and hs["appr"]["kw_målt"] == 1.2 and calls[-1] == 29.0
    assert "retur + 5 °C (heraf +1 °C: effekten lå under den laveste stabile)" in c.flow_search(s)["tekst"]
    hs["appr"]["q"] = [[time.time() - 900, 99.7]]
    await c._flow_apply(s, plan, False)
    assert hs["appr"]["trim"] == 1  # først igen efter et nyt kvarter
    # balance: 6 °C over returen (+ den ene grad); komfort: målet direkte, uden loft
    c.settings["priority"] = "balance"
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 31.0 and hs["appr"]["løft"] == 6.0
    c.settings["priority"] = "comfort"
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 35.0 and "appr" not in hs and c.flow_search(s)["opvarmning"]["aktiv"] is False
    # søgningens eget mål over loftet (rummene beder om mere): loftet gælder også det – når trinnets effekt dækker husets behov
    c.settings["priority"] = "economy"
    hs.update(low=31.0, low_raise=4.0, start_t=time.time() - 2000, comp_on_t=time.time() - 2000, need_kw=1.9)
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 28.0 and hs["appr"]["dækker"] and hs["appr"]["aktiv"]
    # … men dækker den ikke behovet med en fjerdedel i margen, bestemmer rummene selv (kun planens hævning holdes nede)
    hs["need_kw"] = 3.2
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 31.0 and hs["appr"]["dækker"] is False and c.flow_search(s)["opvarmning"]["rummene_bestemmer"] is True
    # »jeg fryser«: intet loft
    hs["need_kw"] = 1.9
    ha.states.async_set("input_boolean.fryser", "on")
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 35.0 and "appr" not in hs
    ha.states.async_set("input_boolean.fryser", "off")
    # opstartens løft tæller med i loftet, så målet ikke falder, når opstarten er slut; et stop rydder det hele
    hs.update(low=24.0, low_raise=11.0, start_t=time.time(), comp_on_t=time.time(), start_k=5.1)
    ha.states.async_set("sensor.retur", "21.5")
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 27.0 and hs["guard"] == {"mål": 27.0, "grund": "opstart"} and hs["appr"]["v"] == 27.0
    hs["comp_on_t"] = time.time() - 1500
    ha.states.async_set("sensor.frem", "27.0")
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 27.0 and hs["guard"] is None  # 21,5 + 4 = 25,5 ville være et fald: loftet står på opstartens 27
    # løftet efter en afrimning (længe efter starten) hæver målet, mens det står på – men flytter ikke loftet
    hs.update(start_t=time.time() - 7200, df_off_t=time.time() - 700)
    hs["appr"]["start_t"] = hs["start_t"]
    await c._flow_apply(s, plan, False)
    assert hs["appr"]["v"] == 27.0
    ha.states.async_set("sensor.retur", "23.5")
    await c._flow_apply(s, plan, False)
    assert calls[-1] == 29.0 and hs["guard"] == {"mål": 29.0, "grund": "opstart"} and hs["appr"]["v"] == 27.5


async def test_heat_up_follows_the_plans_power_below_the_priority(ha: HomeAssistant) -> None:
    """Planens effekt i timen (0.73.0): har planen lagt mindre end prioritetens effekt – fx varmepumpens laveste i en time
    mellem to kørsler – følger løftet planen ned (ikke under tabellens laveste grad). Loftet gælder da også rummenes egne
    hævninger (planen regner om på rummenes målte temperaturer), og løftet rettes ikke efter den målte effekt. Lægger planen
    igen prioritetens effekt, følger løftet op – højst 1 °C pr. kvarter (0.78.0) – og ned igen med det samme, når planen
    går ned."""
    c, s = await _lv_entry(ha, {"boost_entity": "input_boolean.fryser"})
    s.conf.update(compressor="binary_sensor.komp", defrost="binary_sensor.afrim", dhw="binary_sensor.vv", flow_temp="sensor.frem")
    c.flow_mode = lambda _s: "lavest"
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    for e, v in (("binary_sensor.afrim", "off"), ("binary_sensor.vv", "off"), ("sensor.frem", "25.0"), ("binary_sensor.komp", "on"),
                 ("input_boolean.fryser", "off")):
        ha.states.async_set(e, v)
    ha.states.async_set("sensor.vp_varme", "100.0", {"unit_of_measurement": "kWh"})
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    c._low_rooms_sync = lambda _s: []  # noqa: SLF001
    c._comp_stops_sync = lambda _s, _since: []  # noqa: SLF001
    now = time.time()
    hs.update(low=24.0, low_t=now, start_t=now - 3000, comp_on_t=now - 3000, low_loft=35.0, low_top=40.0, low_raise=11.0,
              lift={"t": now, "tabel": LIFT_TABLE}, need_kw=3.2)
    s.accepted["min_power"], s.accepted["max_power"] = {"value": 1.5}, {"value": 5.7}
    c.settings["priority"] = "economy"
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 20, "min_temp": 20, "max_temp": 45})
    ha.states.async_set("sensor.retur", "23.0")
    low = [{"flow": 35.0, "blocked": False, "heat_kw": 1.5, "effekt": 1.5}]
    await c._flow_apply(s, low, False)
    a = hs["appr"]
    # tabellens laveste grad er 2 °C (≈ 3,2 kW): lavere kan styringen ikke holde den – men lavere end økonomiens 4 °C
    assert calls[-1] == 25.0 and a["plan"] and a["løft"] == 2.0 and a["kw"] == 3.18 and a["v"] == 25.0 and a["aktiv"]
    assert a["dækker"]  # husets behov (3,2 kW) er større end trinnets effekt med margen – planen bestemmer alligevel
    v = c.flow_search(s)
    assert v["tekst"].startswith("Opvarmning (planens effekt i timen): retur + 2 °C ≈ 3,2 kW, op mod 35 °C. Nu 25 °C.")
    assert v["opvarmning"]["plan_nu"] is True and v["opvarmning"]["rummene_bestemmer"] is False
    # en målt effekt under den laveste stabile retter ikke løftet, mens det følger planen
    hs["appr"]["q"] = [[time.time() - 900, 99.7]]
    await c._flow_apply(s, low, False)
    assert hs["appr"]["trim"] == 0 and hs["appr"]["kw_målt"] == 1.2 and calls[-1] == 25.0
    # planen lægger en effekt mellem tabellens grader: løftet ligger imellem (3,4 kW ≈ 3,5 °C over returen) – men går
    # højst 1 °C op pr. kvarter: straks efter er intet flyttet, et kvarter senere står det 1 °C højere
    await c._flow_apply(s, [{"flow": 35.0, "blocked": False, "heat_kw": 3.3, "effekt": 3.3}], False)
    assert hs["appr"]["plan"] and 3.0 < hs["appr"]["løft"] < 4.0 and hs["appr"]["løft_nu"] == 2.0 and calls[-1] == 25.0
    hs["appr"]["løft_t"] = time.time() - 900
    await c._flow_apply(s, [{"flow": 35.0, "blocked": False, "heat_kw": 3.3, "effekt": 3.3}], False)
    assert hs["appr"]["løft_nu"] == 3.0 and calls[-1] == 26.0
    v = c.flow_search(s)
    assert v["opvarmning"]["løft_nu"] == 3.0 and "retur + 3 °C (på vej mod + 3,3 °C, højst 1 °C pr. kvarter)" in v["tekst"]
    # planen lægger prioritetens effekt (inden for en portion): økonomiens løft – og behovet tæller igen
    hs["appr"]["løft_t"] = time.time() - 900
    await c._flow_apply(s, [{"flow": 35.0, "blocked": False, "heat_kw": 3.5, "effekt": 3.5}], False)
    a = hs["appr"]
    # (den lave måling fra før hører til det gamle trin og retter ikke det nye)
    assert calls[-1] == 27.0 and not a["plan"] and a["løft"] == 4.0 and a["dækker"] is False and a["trim"] == 0
    hs["need_kw"] = 1.9
    await c._flow_apply(s, [{"flow": 35.0, "blocked": False, "heat_kw": 3.5, "effekt": 3.5}], False)
    assert calls[-1] == 27.0 and hs["appr"]["v"] == 27.0 and hs["appr"]["dækker"] and c.flow_search(s)["opvarmning"]["plan_nu"] is False
    # … og går planen ned igen, følger loftet med ned (det gør det ellers aldrig, mens returen dykker)
    await c._flow_apply(s, low, False)
    assert calls[-1] == 25.0 and hs["appr"]["v"] == 25.0 and hs["appr"]["plan"] and "ned" not in hs["appr"]
    # under en afrimning kan returen ikke læses: loftet står, til den kan – og går så ned
    for _ in range(2):  # op igen: 1 °C pr. kvarter
        hs["appr"]["løft_t"] = time.time() - 900
        await c._flow_apply(s, [{"flow": 35.0, "blocked": False, "heat_kw": 3.5, "effekt": 3.5}], False)
    assert hs["appr"]["v"] == 27.0
    ha.states.async_set("binary_sensor.afrim", "on")
    await c._flow_apply(s, low, False)
    assert hs["appr"]["v"] == 27.0 and hs["appr"]["ned"] is True
    ha.states.async_set("binary_sensor.afrim", "off")
    hs["df_off_t"] = 0
    await c._flow_apply(s, low, False)
    assert hs["appr"]["v"] == 25.0 and "ned" not in hs["appr"]
    # kun en del af gulvet åbent: tabellen gælder hele gulvet – prioritetens løft som før
    await c._flow_apply(s, [{"flow": 30.0, "blocked": False, "heat_kw": 1.5, "effekt": 1.5, "åben": 0.5}], False)
    assert not hs["appr"]["plan"] and hs["appr"]["løft"] == 4.0 and "plan_kw" not in hs
    # komfort: intet loft, heller ikke planens
    c.settings["priority"] = "comfort"
    await c._flow_apply(s, low, False)
    assert calls[-1] == 35.0 and "appr" not in hs


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_heat_up_ceiling_follows_the_return_down(ha: HomeAssistant) -> None:
    """0.78.0: et udsving, der selv varmer returen, må ikke efterlade loftet deroppe (set i drift: loftet blev stående 4,7 °C
    over returen, og varmepumpen gik op i effekt igen). Falder returen, følger loftet med ned – højst 1 °C pr. kvarter, så et
    kort dyk ikke flytter målet – og ender på returen + prioritetens løft, aldrig under. Op følger det returen med det samme."""
    c, s = await _lv_entry(ha)
    s.conf.update(compressor="binary_sensor.komp", defrost="binary_sensor.afrim", dhw="binary_sensor.vv", flow_temp="sensor.frem")
    c.flow_mode = lambda _s: "lavest"
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    for e, v in (("binary_sensor.afrim", "off"), ("binary_sensor.vv", "off"), ("sensor.frem", "30.0"), ("binary_sensor.komp", "on")):
        ha.states.async_set(e, v)
    ha.states.async_set("sensor.vp_varme", "100.0", {"unit_of_measurement": "kWh"})
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    c._low_rooms_sync = lambda _s: []  # noqa: SLF001
    c._comp_stops_sync = lambda _s, _since: []  # noqa: SLF001
    now = time.time()
    hs.update(low=35.0, low_t=now, start_t=now - 6000, comp_on_t=now - 6000, low_loft=35.0, lift={"t": now, "tabel": LIFT_TABLE})
    s.accepted["min_power"], s.accepted["max_power"] = {"value": 1.5}, {"value": 5.7}
    c.settings["priority"] = "economy"
    plan = [{"flow": 35.0, "blocked": False}]
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 30, "min_temp": 20, "max_temp": 45})
    ha.states.async_set("sensor.retur", "27.0")
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 31.0 and calls[-1] == 31.0  # retur + økonomiens 4 °C
    # et udsving varmer returen: loftet følger med op med det samme
    ha.states.async_set("sensor.retur", "30.5")
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 34.5
    # returen falder igen. Straks efter står loftet (et kort dyk flytter det ikke) …
    ha.states.async_set("sensor.retur", "29.3")
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 34.5
    # … et halvt kvarter senere er det fulgt 0,5 °C med ned, og efter et kvarter mere står det på returen + løftet
    hs["appr"]["v_t"] = time.time() - 450
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 34.0
    hs["appr"]["v_t"] = time.time() - 900
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 33.3 and calls[-1] == 33.0
    # … og aldrig under: løftet over returen er stadig prioritetens
    hs["appr"]["v_t"] = time.time() - 3600
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 33.3 and hs["appr"]["løft_nu"] == 4.0
    # under varmt vand siger returen intet om gulvet: loftet står (heller ikke ned)
    ha.states.async_set("binary_sensor.vv", "on")
    ha.states.async_set("sensor.retur", "25.0")
    hs["appr"]["v_t"] = time.time() - 900
    await c._flow_apply(s, plan, False)  # noqa: SLF001
    assert hs["appr"]["v"] == 33.3


async def test_economy_plans_with_the_heat_pumps_calm_power(ha: HomeAssistant) -> None:
    """Økonomi holder varmepumpen i sit rolige område – så regner planen også kun med den effekt. Balance og komfort regner med
    det, varmepumpen kan yde; uden lært løft er alt som før. Prisloftets hjælper står på status-føleren til fanen."""
    c, s = await _lv_entry(ha, {"price_cap_entity": "input_number.loft", "block_quarters_entity": "sensor.kvarterer"})
    ha.states.async_set("sensor.kvarterer", "0", {"kvarterer": []})
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    s.accepted["min_power"], s.accepted["max_power"] = {"value": 1.5}, {"value": 5.7}
    c.settings["priority"] = "economy"
    await c.async_replan()
    assert c.plan_inputs[s.sid][1].p_max == 5.7 and "rolige område" not in c.plans[s.sid]["reason"]
    c.air.setdefault(f"hydro:{s.sid}", {})["lift"] = {"t": time.time(), "tabel": LIFT_TABLE}
    await c.async_replan()
    # planen får den fulde model og den rolige effekt ved siden af (0.70.0): uden gulvets lager-tal gælder den rolige effekt
    assert c.plan_inputs[s.sid][1].p_max == 5.7 and c.plan_inputs[s.sid][4]["calm_kw"] == 3.59
    assert "økonomi: varmepumpen holdes i sit rolige område (ca. 3.6 kW)" in c.plans[s.sid]["reason"]
    assert all(x["heat_kw"] <= 3.59 + 1e-6 for x in c.plans[s.sid]["hours"]) and c.plans[s.sid]["power"] is None
    assert c.air[f"hydro:{s.sid}"]["need_kw"] > 0 and "eco_full" not in c.air[f"hydro:{s.sid}"]
    # isvagten holder varmepumpen i det rolige område: planen får den rolige effekt som sin største
    s.ice = {"status": "watch"}
    await c.async_replan()
    assert c.plan_inputs[s.sid][1].p_max == 3.59 and "calm_kw" not in c.plan_inputs[s.sid][4]
    assert "rolige område" in c.plans[s.sid]["reason"] and c.air[f"hydro:{s.sid}"]["ice_hold"]
    s.ice = {}
    c.settings["priority"] = "comfort"
    await c.async_replan()
    assert c.plan_inputs[s.sid][1].p_max == 5.7 and "rolige område" not in c.plans[s.sid]["reason"]
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_status"))
    assert st.attributes["følere"]["prisloft"] == "input_number.loft" and st.attributes["følere"]["kvarterer_over_loft"] == "sensor.kvarterer"
    assert st.attributes["prisloft"] == {"kvarterer": 0, "regnet_af": "entitet"}


async def _slab_entry(ha: HomeAssistant, price) -> tuple:
    """Et hus med gulvvarme, ét rum med rummodel, lært løft og lært gulvlager – priserne time for time af ``price(k)``."""
    from datetime import datetime as _dt

    from homeassistant.config_entries import ConfigSubentry

    h0 = int(time.time() // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": price(k)} for k in range(24)]
    ha.states.async_set("sensor.pris", str(price(0)), {"timer": items})
    for eid, v in (("sensor.ude", "-2.0"), ("sensor.retur", "21.5"), ("sensor.rum_1", "20.2")):
        ha.states.async_set(eid, v, {"state_class": "measurement"})
    ha.states.async_set("input_number.min_1", "20")
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 33, "min_temp": 20, "max_temp": 45})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "flow_target": "climate.vp_flow", "return_temp": "sensor.retur"}, "source")])
    e.add_to_hass(ha)
    hyd = next(iter(e.subentries))
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Stue", "temperature": "sensor.rum_1", "minimum_entity": "input_number.min_1",
                                                                 "heat_source": hyd}, subentry_type="room", title="Stue", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    c.rooms["sensor.rum_1"] = {"value": 0.1, "extra": {"sources": {"Luft-vand": {"now": 0.03, "delayed": 0.03}}, "accuracy_6h_k": 0.2}}
    c.flow_mode = lambda _s: "lavest"  # økonomi/balance med rum at søge efter
    s.accepted["min_power"], s.accepted["max_power"] = {"value": 1.5}, {"value": 5.7}
    s.accepted["cop_steady"] = {"value": 3.0, "extra": {"a": 4.6, "b": 0.15, "c": -0.07, "d": 0.0}}
    s.accepted["floor"] = {"value": 2.5, "extra": {"c": 2.5, "h": 0.4, "kp": 1.5, "tau_h": 6.2}}
    c.air.setdefault(f"hydro:{s.sid}", {})["lift"] = {"t": time.time(), "tabel": LIFT_TABLE}
    # de seneste to døgn: 1 kWh varme i timen – gulvet står 1 ÷ 0,4 = 2,5 °C over rummet
    c._recent_sync = lambda _s, a, b: ({h: 1.0 for h in range(int(a), int(b), 3600)}, {})  # noqa: SLF001
    c.settings["priority"] = "economy"
    return c, s


async def test_economy_weighs_calm_against_full_power_with_the_floor_as_storage(ha: HomeAssistant) -> None:
    """Økonomi og effekt (0.70.0): planen får gulvets lager-tal og gulvets temperatur nu (af de seneste to døgns varme), lægger
    planen med den rolige effekt og prøver selv fuld effekt i de billige timer. Tre billige timer før dyre: fuld effekt er
    billigere – timerne mærkes, fremløbet følger effekten (planens fremløb + 1 °C), og valget huskes til næste plan. Valget og
    gulvets tal står på planen og dens føler; balance regner som altid med det, varmepumpen kan yde."""
    c, s = await _slab_entry(ha, lambda k: 1.0 if k < 3 else 5.0)
    hs = c.air[f"hydro:{s.sid}"]
    await c.async_replan()
    await ha.async_block_till_done()
    hh, model, _rooms, _target, kw = c.plan_inputs[s.sid]
    assert model.p_max == 5.7 and model.floor == (2.5, 0.4, 1.5) and kw["calm_kw"] == 3.59 and kw["floor_x"] == 2.5
    assert kw["full_prev"] is False and len(hh) >= 20
    pl = c.plans[s.sid]
    pw = pl["power"]
    assert pl["floor"] == {"x": 2.5, "c": 2.5, "h": 0.4, "kp": 1.5} and pl["rooms_planned"] == ["Stue"]
    assert pw["valg"] == "fuld" and pw["kw"] == 3.59 and pw["spar"] >= 1.0 and hs["eco_full"] is True
    full = [x for x in pl["hours"] if x.get("fuld")]
    assert full and all(x["fuld"] > 3.59 and x["price"] == 1.0 for x in full)
    assert all(x["heat_kw"] <= 3.59 + 1e-6 for x in pl["hours"] if not x.get("fuld"))
    # fremløbet i de timer følger effekten: over søgningens mål, og aldrig over det, varmepumpen kan sættes til
    calm_flow = [x["flow"] for x in pl["hours"] if x["heat_kw"] and not x.get("fuld") and not x.get("åben")]
    assert calm_flow and all(max(calm_flow) <= x["flow"] <= 45 for x in full) and max(x["flow"] for x in full) > max(calm_flow)
    assert "økonomi: mere effekt i" in pl["reason"] and "rolige område" not in pl["reason"]
    st = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now"))
    assert st.attributes["effekt"]["valg"] == "fuld" and st.attributes["gulv"]["x"] == 2.5
    # næste plan ved, at fuld effekt blev valgt (ingen skift frem og tilbage om småpenge)
    await c.async_replan()
    assert c.plan_inputs[s.sid][4]["full_prev"] is True and c.plans[s.sid]["power"]["valg"] == "fuld"
    # planen kan genkøres uden for huset med samme valg
    import json

    from custom_components.varmemodel.planner import plan_from_dump, plan_input_dump
    hh, model, rooms, target, kw = c.plan_inputs[s.sid]
    again = plan_from_dump(json.loads(json.dumps(plan_input_dump(hh, model, rooms, target, **kw))))
    assert again.power["valg"] == "fuld" and again.cost_kr == c.plans[s.sid]["cost_kr"]
    # balance: ingen rolig effekt at veje imod, og valget glemmes
    c.settings["priority"] = "balance"
    await c.async_replan()
    assert c.plans[s.sid]["power"] is None and "eco_full" not in hs and c.plan_inputs[s.sid][4]["full_prev"] is False
    # flad pris på økonomi: rolig drift, og det står i begrundelsen
    c2 = c
    items = ha.states.get("sensor.pris").attributes["timer"]
    ha.states.async_set("sensor.pris", "2.0", {"timer": [{**x, "el": 2.0} for x in items]})
    c2.settings["priority"] = "economy"
    await c2.async_replan()
    pl = c2.plans[s.sid]
    assert pl["power"]["valg"] == "rolig" and hs["eco_full"] is False and not any(x.get("fuld") for x in pl["hours"])
    assert all(x["heat_kw"] <= 3.59 + 1e-6 for x in pl["hours"]) and "økonomi: rolig drift (højst 3.6 kW) er billigst" in pl["reason"]
    # uden målt varme de seneste døgn kendes gulvets temperatur ikke: som før, uden valg
    c._recent_sync = lambda _s, a, b: ({}, {})  # noqa: SLF001
    await c.async_replan()
    assert "floor_x" not in c.plan_inputs[s.sid][4] and c.plans[s.sid]["power"] is None and c.plans[s.sid]["floor"] is None
    assert "rolige område" in c.plans[s.sid]["reason"]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_control_follows_the_plan_in_hours_with_full_power(ha: HomeAssistant) -> None:
    """I en time, hvor planen på økonomi har valgt mere end den rolige effekt, gælder planens fremløb frem for søgningens mål,
    løftet over returen følger planens effekt (lært tabel) – op højst 1 °C pr. kvarter (0.78.0) – og søgningen lærer ikke
    imens. Når tabellen ikke så højt, er der intet loft. Timen efter gælder søgningens mål og økonomiens løft igen."""
    from custom_components.varmemodel.const import EXP_SETTLE_S

    c, s = await _lv_entry(ha)
    s.conf.update(compressor="binary_sensor.komp", flow_temp="sensor.frem")
    for eid, v in (("sensor.frem", "31.0"), ("binary_sensor.komp", "on"), ("sensor.retur", "28.0")):
        ha.states.async_set(eid, v)
    c.flow_mode = lambda _s: "lavest"
    c.settings["priority"] = "economy"
    s.accepted["min_power"], s.accepted["max_power"] = {"value": 1.5}, {"value": 5.7}
    hs = c.air.setdefault(f"hydro:{s.sid}", {})
    hs.update(low_loft=35.0, comp_on_t=time.time() - 3600, start_t=time.time() - 3600, lift={"t": time.time(), "tabel": LIFT_TABLE})
    _exp(hs, 32.0)
    rooms = [{"navn": "Gang", "margen": 0.3, "tendens": 0.0, "om_3t": 0.3}]
    c._low_rooms_sync = lambda _s: [dict(x) for x in rooms]  # noqa: SLF001
    c._comp_stops_sync = lambda _s, _since: []  # noqa: SLF001
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))
    c.commands[s.sid] = {}
    # rolig time: søgningens mål, økonomiens løft (retur + 4 °C = 32 → målet 32 nås)
    await c._flow_apply(s, [{"flow": 32.0, "blocked": False, "heat_kw": 3.5}], False)  # noqa: SLF001
    assert calls[-1] == 32.0 and "low_part" not in hs and hs["appr"]["løft"] == 4.0 and not hs["appr"]["fuld"]
    # fuld time: planen har valgt 5,2 kW – planens fremløb (38) gælder, og løftet er tabellens for 5,2 kW (retur + 7 °C)
    full = [{"flow": 38.0, "blocked": False, "heat_kw": 5.2, "fuld": 5.2}]
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 32, "min_temp": 20, "max_temp": 45})
    await c._flow_apply(s, full, False)  # noqa: SLF001
    a = hs["appr"]
    # … men ikke på én gang: løftet går 1 °C op pr. kvarter (et spring fra 32 til 35 °C får varmepumpen til selv at gå op)
    assert hs["low_part"] == {"flow": 38.0, "fuld": 5.2} and a["løft"] == 7.0 and a["løft_nu"] == 4.0 and a["v"] == 32.0 and calls[-1] == 32.0
    a["løft_t"] = time.time() - 900
    await c._flow_apply(s, full, False)  # noqa: SLF001
    assert hs["appr"]["løft_nu"] == 5.0 and hs["appr"]["v"] == 33.0 and calls[-1] == 33.0
    assert c.flow_search(s)["tekst"].startswith("Opvarmning (økonomi): retur + 5 °C (på vej mod + 7 °C, højst 1 °C pr. kvarter) ≈ 3,7 kW, op mod 38 °C.")
    for _ in range(2):
        hs["appr"]["løft_t"] = time.time() - 900
        ha.states.async_set("climate.vp_flow", "heat", {"temperature": calls[-1], "min_temp": 20, "max_temp": 45})
        await c._flow_apply(s, full, False)  # noqa: SLF001
    a = hs["appr"]
    assert a["løft"] == 7.0 and a["løft_nu"] == 7.0 and a["kw"] == 5.2 and a["fuld"] and a["v"] == 35.0
    assert calls[-1] == 35.0 and a["aktiv"] and hs["low"] == 32.0
    v = c.flow_search(s)
    assert "Økonomi: planen har valgt 5,2 kW i timen (mere effekt i de billige timer): højst 38 °C" in v["tekst"]
    assert v["tekst"].startswith("Opvarmning (økonomi): retur + 7 °C ≈ 5,2 kW, op mod 38 °C.") and v["opvarmning"]["fuld_nu"]
    # returen følger med op: målet når planens fremløb og går ikke over
    ha.states.async_set("sensor.retur", "32.0")
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 35, "min_temp": 20, "max_temp": 45})
    await c._flow_apply(s, full, False)  # noqa: SLF001
    assert calls[-1] == 38.0 and not hs["appr"]["aktiv"]
    # ingen læring imens: timerne tæller ikke som holdt
    e = hs["exp"]["-5"]
    e["since"] -= EXP_SETTLE_S + 5
    hs["low_tick"] = time.time() - 600
    assert await c._low_flow(s, hs, 35.0) == 32.0 and e["held_s"] == 0  # noqa: SLF001
    # planen vil have mere, end tabellen har set (7,6 kW): intet loft – planens fremløb direkte
    ha.states.async_set("sensor.retur", "26.0")
    hs.pop("appr", None)
    await c._flow_apply(s, [{"flow": 40.0, "blocked": False, "heat_kw": 8.0, "fuld": 8.0}], False)  # noqa: SLF001
    assert calls[-1] == 40.0 and "appr" not in hs
    # timen efter: søgningens mål igen (returen er fulgt med op: retur + 4 °C rækker til målet)
    ha.states.async_set("sensor.retur", "29.0")
    ha.states.async_set("climate.vp_flow", "heat", {"temperature": 40, "min_temp": 20, "max_temp": 45})
    await c._flow_apply(s, [{"flow": 32.0, "blocked": False, "heat_kw": 3.5}], False)  # noqa: SLF001
    assert calls[-1] == 32.0 and "low_part" not in hs and "Økonomi: planen har valgt" not in c.flow_search(s)["tekst"]


async def test_floor_storage_is_accepted_as_it_is_fitted(ha: HomeAssistant) -> None:
    """Gulvets lager er tre tal, der hører sammen: de følger tilpasningen uden ±10 %-grænsen. Uden svar (for få fulde timer)
    beholdes de lærte tal; svaret 0 (intet lager at se) fjerner dem, så planen regner som i ligevægt."""
    c, s = await _lv_entry(ha)
    now = time.time()
    c._accept(s, "floor", Fit(2.5, 150, None, 1.7, -2.0, 9.0, "fit", {"c": 2.5, "h": 0.4, "kp": 1.6}), now)  # noqa: SLF001
    assert s.accepted["floor"]["value"] == 2.5 and s.accepted["floor"]["extra"]["h"] == 0.4 and s.accepted["floor"]["guard"] == "ny"
    c._accept(s, "floor", Fit(3.4, 150, None, 0.9, -2.0, 9.0, "fit", {"c": 3.4, "h": 0.35, "kp": 1.3}), now + 86400)  # noqa: SLF001
    a = s.accepted["floor"]
    assert a["value"] == 3.4 and a["extra"] == {"c": 3.4, "h": 0.35, "kp": 1.3} and a["guard"] == "ny"  # +36 %: ingen grænse
    c._accept(s, "floor", Fit(None, 20, note="for få fulde driftstimer med fremløb og rumtemperatur"), now + 2 * 86400)  # noqa: SLF001
    a = s.accepted["floor"]
    assert a["value"] == 3.4 and a["extra"]["c"] == 3.4 and a["source"] == "beholdt"
    c._accept(s, "floor", Fit(0.0, 150, None, 2.7, -2.0, 9.0, "fit", {"rmse_steady": 2.7}, "gulvets lager kan ikke ses"), now + 3 * 86400)  # noqa: SLF001
    a = s.accepted["floor"]
    assert a["value"] == 0.0 and "c" not in a["extra"]
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_{s.sid}_floor"))
    assert st is not None and st.attributes["unit_of_measurement"] == "kWh/K"


async def test_compare_with_even_operation_is_kept_per_day(ha: HomeAssistant) -> None:
    """Oversigten »Varmemodel mod jævn drift«: for hvert afsluttet døgn med priser i planloggen gemmes én række – målt el og kr
    mod samme varme leveret jævnt og jævnt med pause kl. 17–21; timer med varmt vand er ude for alle tre; et døgn, hvis sidste
    time mangler i målingerne, venter; og rækken regnes kun én gang."""
    from custom_components.varmemodel.planner import SourceModel

    c, s = await _lv_entry(ha)
    m = SourceModel(heat_loss_w_k=90, gains_w=200, p_max=6, p_min=3, cop=(4.5, 0.17, -0.07, 0.0), emission_kw_k=0.29)
    day0 = dt_util.start_of_local_day(dt_util.now() - timedelta(days=1))
    ts0 = int(day0.timestamp())
    log = c.plan_log.setdefault(s.sid, {})
    hours = []
    for i in range(24):
        ts = ts0 + i * 3600
        log[str(ts)] = {"p": 0.0, "e": 0.0, "pr": 4.0 if 17 <= i < 21 else 2.0, "b": False}
        hours.append(Hour(ts=ts, q=5.0 if i < 6 else 0.0, e=2.0 if i < 6 else 0.05, t_out=0.0, t_in=20.0, dhw=30.0 if i == 2 else 0.0))
    s.last_hours = hours[:20]
    c._compare_update(s, m, 20.5)  # noqa: SLF001 – døgnets sidste time er ikke målt endnu
    assert c.compare_view(s) is None
    s.last_hours = hours
    c._compare_update(s, m, 20.5)  # noqa: SLF001
    v = c.compare_view(s)
    y = v["i_går"]
    assert y["dato"] == day0.date().isoformat() and y["timer"] == 23 and y["varme_kwh"] == 25.0  # timen med varmt vand er ude
    assert y["el_kwh"] == round(5 * 2.0 + 18 * 0.05, 2) and y["kr"] == round(5 * 2.0 * 2.0 + 14 * 0.05 * 2.0 + 4 * 0.05 * 4.0, 2)
    assert y["jævn_kr"] > y["pause_kr"] > 0 and y["model_kr"] > 0 and y["ude"] == 0.0
    assert v["uge"]["dage"] == 1 and v["uge"]["kr"] == round(y["kr"], 1) and len(v["døgn"]) == 1
    # 0.71.0: de to jævne er modelregnede – de justeres med døgnets målte el ÷ modellens el på Varmemodels egne timer
    raw = c.air[f"cmp:{s.sid}"][y["dato"]]
    fak = y["el_kwh"] / raw["model_el_kwh"]
    assert y["faktor"] == round(fak, 3) == v["uge"]["faktor"] == v["døgn"][0]["faktor"] and y["faktor"] != 1.0
    assert y["jævn_kr"] == round(raw["jævn_kr"] * fak, 2) and y["pause_el_kwh"] == round(raw["pause_el_kwh"] * fak, 2)
    assert y["model_kr"] == raw["model_kr"]  # modellen uden justering står for sig
    # en vild faktor (en måling, der er helt ude) holdes inden for grænserne
    c.air[f"cmp:{s.sid}"][y["dato"]] = {**raw, "model_el_kwh": raw["el_kwh"] / 5}
    assert c.compare_view(s)["i_går"]["faktor"] == 1.6
    c.air[f"cmp:{s.sid}"][y["dato"]] = raw
    before = dict(c.air[f"cmp:{s.sid}"])
    log[str(ts0)]["pr"] = 9.0
    c._compare_update(s, m, 20.5)  # noqa: SLF001 – regnet én gang: døgnet røres ikke igen
    assert c.air[f"cmp:{s.sid}"] == before
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_{s.sid}_plan_cost"))
    assert st is not None


async def _air_ref_entry(ha: HomeAssistant, unit: dict | None = None, more: tuple = ()) -> tuple:
    """Et hus med en luft-luft-kilde, hvis klimaentitet melder sin egen temperatur, et rum med gulv og et rum ved enheden.
    ``unit``: ændringer til rummet ved enheden (fx med i planen); ``more``: flere rum (navn, føler) med gulv 20,0."""
    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "19.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_3", "21.2", {"state_class": "measurement"})
    ha.states.async_set("climate.ll", "off", {**LL_ATTRS, "current_temperature": 21.0, "temperature": 20, "fan_mode": "Mid"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub({**AIR, "climate": "climate.ll"}, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    from homeassistant.config_entries import ConfigSubentry
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 22.5}, subentry_type="room", title="Loft", unique_id=None))
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Reposen", "temperature": "sensor.rum_3", "heat_source": air,
                                                                 "in_plan": False, **(unit or {})}, subentry_type="room", title="Reposen", unique_id=None))
    for nm, eid in more:
        ha.states.async_set(eid, "20.5", {"state_class": "measurement"})
        ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": nm, "temperature": eid, "heat_source": air, "minimum": 20.0,
                                                                     "maximum": 22.5}, subentry_type="room", title=nm, unique_id=None))
    for svc in ("set_hvac_mode", "set_fan_mode", "set_temperature", "set_preset_mode"):
        ha.services.async_register("climate", svc, lambda call: None)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    c._recent_sync = lambda s, a, b: ({}, {})
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "High"
    c.settings[f"{air}.air_priority"] = "comfort"
    return c, c.sources[air], air


LL_ATTRS = {"fan_modes": ["Auto", "Mid", "HighMid", "High"], "preset_modes": ["none"], "swing_modes": ["Auto", "Up"],
            "min_temp": 16, "max_temp": 30, "target_temp_step": 0.5}


async def test_air_ladder_is_measured_from_the_sensor_at_the_unit(ha: HomeAssistant) -> None:
    """Luft-luft-stigen måles fra føleren ved enheden: laveste trin ligger 1,5 °C under den, setpunkterne følger føleren, og
    trinnets navn (blæser + niveau) følger trinnet. Op: blæseren først, så næste temperatur på højeste blæser. Ned: alle
    blæsere på temperaturen, før temperaturen falder – og et trin, der lige var for lidt, prøves ikke igen med det samme."""
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import DOWN_GAP, UP_EVERY
    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [19.0] * 6})
    cold = [PlanRoom("Loft", 19.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    warm = [PlanRoom("Loft", 20.2, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    t = time.time()
    d = c._air_step(s, "climate.ll", p, cold, True, False, t)  # noqa: SLF001
    v = c.air[air]["view"]
    # føleren 21,0 °C → laveste trin 19,5 °C; toppen er rummets gulv + 3 °C; få niveauer (0.48.0): 4 temperaturer i hele
    # grader × laveste og højeste blæser
    assert v["føler"] == "enheden" and v["føler_temp"] == 21.0 and v["laveste_under_føleren"] == 1.5 and v["top"] == 22.5
    assert [(x["blæser"], x["setpunkt"], x["niveau"]) for x in v["trin_liste"][:4]] == [("Mid", 19.5, -1.5), ("High", 19.5, -1.5),
                                                                                       ("Mid", 20.5, -0.5), ("High", 20.5, -0.5)]
    assert len(v["trin_liste"]) == 8 and v["trin_liste"][-1]["setpunkt"] == 22.5 and v["trin_liste"][-1]["niveau"] == 1.5
    # en start begynder på højeste blæser
    assert d["step"] == 1 and (d["fan_mode"], d["setpoint"]) == ("High", 19.5) and c.air[air]["rung"] == "High +-1.5"
    # op fra en lav blæser: blæseren først …
    c.air[air].update(rung="Mid +-1.5", changed=t)
    seq = []
    for k in range(1, 3):
        d = c._air_step(s, "climate.ll", p, cold, True, False, t + k * UP_EVERY)  # noqa: SLF001
        seq.append((d["fan_mode"], d["setpoint"]))
    # … og fra højeste blæser den næste temperatur – stadig på højeste blæser
    assert seq == [("High", 19.5), ("High", 20.5)]
    assert "højeste blæser" in c.air[air]["view"]["grund"] and c.air[air]["not_enough"] == "High +-1.5" and c.air[air]["view"]["ikke_nok"] == 1
    # varmepumpen står nu, som stigen satte den, og føleren stiger: trinnet er det samme, setpunktet følger føleren
    t += 2 * UP_EVERY
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.3, "temperature": 20.5, "fan_mode": "High"})
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 60)  # noqa: SLF001
    assert d["setpoint"] == 20.5 and c.air[air]["view"]["kører_nu"] == "High +-0.5"  # 0,3 °C: inden for afrundingen
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.6, "temperature": 20.5, "fan_mode": "High"})
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 120)  # noqa: SLF001
    v = c.air[air]["view"]
    assert (d["fan_mode"], d["setpoint"]) == ("High", 21.0) and c.air[air]["rung"] == "High +-0.5" and v["kører_nu"] == "High +-0.5"
    assert v["trin_liste"][0]["setpunkt"] == 20.0 and len(v["trin_liste"]) == 8  # stigen er flyttet en halv grad op; toppen står fast
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.6, "temperature": 21.0, "fan_mode": "High"})
    # ned, når rummet har overskud: først blæseren på samme temperatur …
    c._air_step(s, "climate.ll", p, warm, True, False, t + 180)  # noqa: SLF001 – overskuddet begynder
    d = c._air_step(s, "climate.ll", p, warm, True, False, t + DOWN_GAP + 60)  # noqa: SLF001
    assert (d["fan_mode"], d["setpoint"]) == ("Mid", 21.0)
    # … og trinnet under (højeste blæser på temperaturen under) var ikke nok for lidt siden: det prøves ikke med det samme
    t2 = t + DOWN_GAP + 60
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.6, "temperature": 21.0, "fan_mode": "Mid"})
    c._air_step(s, "climate.ll", p, warm, True, False, t2 + 60)  # noqa: SLF001
    d = c._air_step(s, "climate.ll", p, warm, True, False, t2 + DOWN_GAP)  # noqa: SLF001
    assert (d["fan_mode"], d["setpoint"]) == ("Mid", 21.0) and "ikke nok" in c.air[air]["view"]["grund"]
    d = c._air_step(s, "climate.ll", p, warm, True, False, t2 + 2 * DOWN_GAP)  # noqa: SLF001 – overskuddet blev ved
    assert (d["fan_mode"], d["setpoint"]) == ("High", 20.0) and c.air[air]["not_enough"] is None
    # slukket: hukommelsen nulstilles, og næste start begynder forfra
    c._air_step(s, "climate.ll", p, warm, False, False, t2 + 2 * DOWN_GAP + 60)  # noqa: SLF001
    assert c.air[air]["on"] is False and c.air[air]["not_enough"] is None


async def test_air_ladder_sensor_and_top_are_choices(ha: HomeAssistant) -> None:
    """Føleren ved enheden og stigens højeste setpunkt er valg på kilden. Vælges et rums føler, måles trinene fra den – og
    det lærte samles forfra, for trinenes niveauer betyder nu noget andet."""
    from types import SimpleNamespace

    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    ref = next(x for x in ha.states.async_all("select") if "luft_luft" in x.entity_id and x.attributes.get("options", [None])[0] == "enheden")
    assert ref.state == "enheden" and ref.attributes["options"] == ["enheden", "Loft", "Reposen"]
    top = next(x for x in ha.states.async_all("select") if "luft_luft" in x.entity_id and x.entity_id.endswith("highest_setpoint"))
    assert top.state == "22.5" and top.attributes["options"][0] == "16.0" and top.attributes["options"][-1] == "30.0"
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [19.0] * 6})
    cold = [PlanRoom("Loft", 19.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    c._air_step(s, "climate.ll", p, cold, True, False, time.time())  # noqa: SLF001
    c.air[air]["w"] = {"Mid +-1.5": 320}
    await ha.services.async_call("select", "select_option", {"entity_id": ref.entity_id, "option": "Reposen"}, blocking=True)
    await ha.async_block_till_done()
    assert c._air_ref(s) == (21.2, "Reposen", "sensor.rum_3")  # noqa: SLF001
    c._air_step(s, "climate.ll", p, cold, True, False, time.time())  # noqa: SLF001
    v = c.air[air]["view"]
    # 21,2 °C − 1,5 = 19,7 → 19,5 °C; det lærte er væk
    assert v["føler"] == "Reposen" and v["føler_temp"] == 21.2 and v["trin_liste"][0]["setpunkt"] == 19.5 and "Mid +-1.5" not in (c.air[air].get("w") or {})
    # er rummets føler væk i længere tid, bruges enhedens egen
    c.last_known.pop("sensor.rum_3", None)
    ha.states.async_set("sensor.rum_3", "unavailable")
    assert c._air_ref(s)[:2] == (21.0, "enheden")  # noqa: SLF001
    ha.states.async_set("sensor.rum_3", "21.2", {"state_class": "measurement"})
    # toppen: et højere setpunkt giver flere temperaturer (aldrig mere end 3 °C over laveste trin)
    await ha.services.async_call("select", "select_option", {"entity_id": top.entity_id, "option": "21.0"}, blocking=True)
    await ha.async_block_till_done()
    c._air_step(s, "climate.ll", p, cold, True, False, time.time())  # noqa: SLF001
    v = c.air[air]["view"]
    assert v["top"] == 21.0 and v["trin_liste"][-1]["setpunkt"] == 21.0 and len(v["trin_liste"]) == 3 * 2  # 19,5 / 20,5 / toppen
    # uden nogen føler ved enheden: fra rummenes gulv
    ha.states.async_set("climate.ll", "off", {**LL_ATTRS, "temperature": 20, "fan_mode": "Mid"})
    c.settings[f"{air}.air_ref"] = "enheden"
    c._air_step(s, "climate.ll", p, cold, False, False, time.time())  # noqa: SLF001
    v = c.air[air]["view"]
    assert v["føler"] is None and v["trin_liste"][0]["setpunkt"] == 19.5 and v["trin_liste"][0]["niveau"] == 0.0


async def test_air_history_names_steps_by_distance_to_the_sensor(ha: HomeAssistant) -> None:
    """Forbrug og virkning pr. trin læres også af historikken – med samme navne som stigen: blæser + setpunktets afstand
    til føleren ved enheden (et rums føler, ellers klimaentitetens egen temperatur)."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from custom_components.varmemodel import air_runtime as co  # luft-luft-delen af koordinatoren (0.48.0)

    c, s, _air = await _air_ref_entry(ha)
    t0 = float(int(time.time() // 900 * 900) - 6 * 3600)
    utc = dt_util.utc_from_timestamp

    def row(ts: float, state: str, **attrs) -> SimpleNamespace:  # noqa: ANN003
        return SimpleNamespace(last_updated=utc(ts), state=state, attributes=attrs)

    clim = [row(t0, "heat", fan_mode="High", temperature=21.0, preset_mode="none", current_temperature=21.0),
            # kun enhedens temperatur opdateres: indstillingen er den samme
            row(t0 + 1800, "heat", fan_mode="High", temperature=21.0, preset_mode="none", current_temperature=21.0),
            row(t0 + 7200, "heat", fan_mode="HighMid", temperature=20.0, preset_mode="none", current_temperature=22.0),
            row(t0 + 14400, "off", fan_mode="HighMid", temperature=20.0, preset_mode="none", current_temperature=21.0)]
    room = [row(t0 - 60, "22.0"), row(t0 + 7200, "21.6")]
    stats = {"sensor.ll_w": [{"start": t0 + k * 300, "mean": 430.0 if k < 24 else 320.0} for k in range(48)]}
    with patch.object(co.history, "get_significant_states", return_value={"climate.ll": clim, "sensor.rum_3": room}), \
            patch.object(co, "statistics_during_period", return_value=stats):
        own = c._air_backfill_sync("climate.ll", "sensor.ll_w", t0, t0 + 14400)  # noqa: SLF001
    # forbruget pr. blæser og setpunkt (0.52.0); de første 15 min. efter et skift af indstillingen tæller ikke – men den
    # første time efter starten gør (som i driften)
    # (0.89.1: pr. blæser og niveau – her uden føler ved enheden, så afstanden til klimaentitetens egen temperatur)
    assert sorted(own) == ["HighMid|-2.0", "High|0.0"] and len(own["High|0.0"]) == 21 and set(own["HighMid|-2.0"]) == {320.0}
    # virkningen: samme navne (her uden rum med model – så ingen målinger, men trinene findes)
    with patch.object(co.history, "get_significant_states", return_value={"climate.ll": clim, "sensor.rum_3": room}), \
            patch.object(co, "statistics_during_period", return_value=stats):
        eff, stat, rstats = c._air_eff_backfill_sync("climate.ll", "sensor.ll_w", [], "sensor.rum_3", 0.5, "sensor.ude", None, None,  # noqa: SLF001
                                                     None, t0, t0 + 14400, [], None, ["Mid", "HighMid", "High"])
    assert eff == {} and rstats == {} and stat["kvarterer"] > 0 and stat["for_kort"] > 0


async def test_air_history_counts_powerful_by_itself_and_skips_the_warm_up(ha: HomeAssistant) -> None:
    """0.50.1: historikken tæller powerful som sit eget trin (før som blæseren under), springer den første time efter en
    start over (opvarmningen efter et stop er ikke sammenlignelig) og samler rummenes varme pr. blæser med usikkerhed og døgn
    – det større datagrundlag, stigen efter data bygger på."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from custom_components.varmemodel import air_runtime as co
    from custom_components.varmemodel.air_control import stat_mean_se

    c, _s, _air = await _air_ref_entry(ha)
    t0 = float(int(time.time() // 900 * 900) - 5 * 3600)
    utc = dt_util.utc_from_timestamp

    def row(ts: float, state: str, **attrs) -> SimpleNamespace:  # noqa: ANN003
        return SimpleNamespace(last_updated=utc(ts), state=state, attributes=attrs)

    clim = [row(t0 - 3600, "off", fan_mode="High", temperature=21.0, preset_mode="none", current_temperature=21.0),
            row(t0, "heat", fan_mode="High", temperature=21.0, preset_mode="powerful", current_temperature=21.0),
            row(t0 + 4 * 3600, "off", fan_mode="High", temperature=21.0, preset_mode="none", current_temperature=21.0)]
    room = [row(t0 - 3600 + k * 900, f"{19.0 + 0.1 * k:.1f}") for k in range(24)]
    out = [row(t0 - 7200, "2.0")]
    stats = {"sensor.ll_w": [{"start": t0 - 3600 + k * 300, "mean": 600.0} for k in range(70)]}
    rooms = [{"e": "sensor.rum_3", "navn": "Rum", "cool": 0.0, "free": 0.0, "nb": []}]
    with patch.object(co.history, "get_significant_states", return_value={"climate.ll": clim, "sensor.rum_3": room, "sensor.ude": out}), \
            patch.object(co, "statistics_during_period", return_value=stats):
        eff, stat, rstats = c._air_eff_backfill_sync("climate.ll", "sensor.ll_w", rooms, None, 0.5, "sensor.ude", None, None,  # noqa: SLF001
                                                     None, t0 - 3600, t0 + 4 * 3600, [], None, ["Mid", "HighMid", "High"])
    assert "powerful +0.0" in eff and not any(k.startswith("High ") for k in eff)
    # 45 min. på trinnet og 60 min. efter starten: kvarteret kl. t0 + 45 min. er opvarmning, de næste 12 bruges
    assert stat["opvarmning"] == 1 and stat["brugt"] == 12
    m, _se, n, d = stat_mean_se(rstats["powerful"]["Rum"])
    assert n == 12 and d >= 1 and abs(m - 0.1 / 0.15) < 1e-6


async def test_calibration_after_an_update_survives_a_reload(ha: HomeAssistant) -> None:
    """Efter en opdatering kalibreres der ved opstart. Genindlæses indgangen, før det er sket (fx en ændret indstilling),
    skal kalibreringen stadig køre: den gemte udgave er den, tallene sidst blev regnet med – ikke den, der sidst startede."""
    c, _s = await _lv_entry(ha)
    assert c._sw_cal == c._sw  # noqa: SLF001 – ny installation: intet at indhente
    c._sw_cal = "0.0.1"  # noqa: SLF001 – tallene er regnet med en ældre udgave
    assert c._data()["sw"] == "0.0.1"  # noqa: SLF001 – og det bliver stående, selv om der gemmes inden kalibreringen
    await c.async_calibrate()
    assert c._sw_cal == c._sw and c._data()["sw"] == c._sw  # noqa: SLF001


async def test_air_ladder_has_a_lowest_setpoint(ha: HomeAssistant) -> None:
    """Stigen har et laveste setpunkt – modstykket til det højeste: brugerens valg, men aldrig under det højeste gulv blandt
    de rum, kilden betjener (der skal mindst være så varmt ved enheden, som rummene skal holde). Ligger trinnets eget
    setpunkt under det (føleren ved enheden er kold, fx efter en lang blokering), holdes setpunktet på det laveste. Trinnet
    er det samme, og når føleren er nået op, tager trinnets eget setpunkt over. Det gælder altid og for alle prioriteter."""
    from types import SimpleNamespace

    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [18.0] * 6})
    cold = [PlanRoom("Loft", 18.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    ok = [PlanRoom("Loft", 19.6, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    low = next(x for x in ha.states.async_all("select") if "luft_luft" in x.entity_id and x.entity_id.endswith("lowest_setpoint"))
    # uden et valg: rummets gulv. Valget er frit (0.79.0, brugeren 7/12-2026: »frit valg på setpunkterne«)
    assert low.state == "19.5" and low.attributes["options"][0] == "16.0" and low.attributes["options"][-1] == "30.0"
    ha.states.async_set("climate.ll", "off", {**LL_ATTRS, "current_temperature": 18.0, "temperature": 20, "fan_mode": "Mid"})
    t = time.time()
    d = c._air_step(s, "climate.ll", p, cold, True, False, t)  # noqa: SLF001
    v = c.air[air]["view"]
    # føleren 18,0 °C → trinnets eget setpunkt ville være 16,5 °C; men rummet skal holde 19,5 °C: stigen starter ved det
    # laveste setpunkt, og spændet regnes derfra (19,5–22,5) – ingen kopier af samme setpunkt og blæser
    tl = v["trin_liste"]
    assert tl[0]["setpunkt"] == 19.5 and tl[-1]["setpunkt"] == 22.5 and v["laveste"] == 19.5
    pairs = [(x["blæser"], x["setpunkt"]) for x in tl]
    assert len(pairs) == len(set(pairs))
    assert d["setpoint"] >= 19.5 and v["løftet_til_laveste"] is None
    # varmepumpen står sådan nu: forbruget læres på det niveau, der køres
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 18.0, "temperature": 19.5, "fan_mode": "High"})
    c._air_step(s, "climate.ll", p, cold, True, False, t + 60)  # noqa: SLF001
    assert c.air[air]["view"]["kører_nu"] == "High +1.5"
    # det gælder også, når rummet er over sit gulv – det laveste setpunkt er en grænse, ikke en nødregel
    d = c._air_step(s, "climate.ll", p, ok, True, False, t + 120)  # noqa: SLF001
    assert d["setpoint"] >= 19.5 and c.air[air]["view"]["trin_liste"][0]["setpunkt"] == 19.5
    # føleren er nået op over det laveste setpunkt + 1,5 °C: trinnets eget setpunkt
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.6, "temperature": 19.5, "fan_mode": "High"})
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 180)  # noqa: SLF001
    assert c.air[air]["view"]["trin_liste"][0]["setpunkt"] == 20.0 and c.air[air]["view"]["løftet_til_laveste"] is None
    # brugeren kan sætte det højere (fx når et fjernt rum kræver varmere luft ved enheden) …
    await ha.services.async_call("select", "select_option", {"entity_id": low.entity_id, "option": "20.5"}, blocking=True)
    await ha.async_block_till_done()
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 240)  # noqa: SLF001
    assert d["setpoint"] == 20.5 and c.air[air]["view"]["laveste"] == 20.5
    # … og lavere end rummenes gulv (0.79.0: frit valg) – men aldrig over stigens højeste setpunkt
    c.settings[f"{air}.air_sp_low"] = "17.0"
    assert c.air_setting(s, "air_sp_low") == "17.0"
    c._air_step(s, "climate.ll", p, cold, True, False, t + 270)  # noqa: SLF001
    assert c.air[air]["view"]["laveste"] == 17.0
    c.settings[f"{air}.air_sp_low"], c.settings[f"{air}.air_sp_top"] = "23.0", "21.0"
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 300)  # noqa: SLF001
    assert d["setpoint"] == 21.0
    # økonomi: samme grænse (prioriteten bestemmer tempoet, ikke hvad der er fysisk muligt)
    c.settings.pop(f"{air}.air_sp_low"); c.settings.pop(f"{air}.air_sp_top")
    c.settings[f"{air}.air_priority"] = "economy"
    ha.states.async_set("climate.ll", "off", {**LL_ATTRS, "current_temperature": 18.0, "temperature": 20, "fan_mode": "Mid"})
    c.air[air].update(on=False, rung=None)
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 360)  # noqa: SLF001
    assert d["setpoint"] == 19.5 and c.air[air]["view"]["trin_liste"][0]["setpunkt"] == 19.5


async def test_ventilation_follows_night_and_day_and_room_need(ha: HomeAssistant) -> None:
    """Ventilationen, der fordeler varmen: kører, når et af dens rum er under gulvet og føleren ved enheden er varmere end
    det koldeste rum (1 °C for at starte); højeste hastighed efter kildens nat/dag (»Ventilation maks. dag/nat«);
    slukket i blokerede timer; skifter højst hvert 5. minut. Varmemodel skriver kun, når kontakten er slået til."""
    from types import SimpleNamespace

    c, s, air = await _air_ref_entry(ha)
    ha.states.async_set("select.vent_mode", "Off", {"options": ["Auto", "Off", "On"]})
    ha.states.async_set("number.vent_speed", "1", {"min": 0, "max": 10})
    s.conf["assist_fan"], s.conf["assist_fan_speed"] = "select.vent_mode", "number.vent_speed"
    calls: list = []
    ha.services.async_register("select", "select_option", lambda call: calls.append(("mode", call.data["option"])))
    ha.services.async_register("number", "set_value", lambda call: calls.append(("speed", call.data["value"])))
    assert c.air_options(s, "air_vent_rooms") == ["Loft + Reposen", "Loft", "Reposen"]
    assert c.air_options(s, "air_vent_day") == [str(k) for k in range(1, 11)]
    assert c.air_setting(s, "air_vent_day") == "10" and c.air_setting(s, "air_vent_night") == "1"
    c.settings[f"{air}.air_vent_rooms"], c.settings[f"{air}.air_vent_day"] = "Loft", "4"
    room = lambda t: [SimpleNamespace(name="Loft", t_now=t, t_min=19.5)]  # noqa: E731
    a: dict = {}
    now = time.time()
    # under gulvet, gangen 1,5 °C varmere: til – dagens maks.
    v = c._vent_decide(s, a, room(19.0), {}, False, False, False, 20.5, now)  # noqa: SLF001
    assert v["til"] and v["maks"] == "4" and not v["styrer"]
    # nat: nattens maks.
    assert c._vent_decide(s, a, room(19.0), {}, False, False, True, 20.5, now)["maks"] == "1"  # noqa: SLF001
    # gangen ikke varm nok, rummet over gulvet, blokeret: fra
    assert not c._vent_decide(s, a, room(19.0), {}, False, False, False, 19.5, now)["til"]  # noqa: SLF001
    assert not c._vent_decide(s, a, room(19.9), {}, False, False, False, 21.0, now)["til"]  # noqa: SLF001
    # blokeret (0.74.0): ventilationen flytter den varme, der er ved enheden – kan slås fra, så er den slukket (undtagen »jeg fryser«)
    v = c._vent_decide(s, a, room(19.0), {}, True, False, False, 21.0, now)  # noqa: SLF001
    assert v["til"] and v["rød"] and "mens varmepumpen er blokeret" in v["grund"]
    assert not c._vent_decide(s, a, room(19.0), {}, True, False, False, 19.5, now)["til"]  # noqa: SLF001 – luften dér er ikke varmere
    c.settings[f"{air}.air_vent_red"] = False
    v = c._vent_decide(s, a, room(19.0), {}, True, False, False, 21.0, now)  # noqa: SLF001
    assert not v["til"] and not v["rød"] and v["grund"] == "blokeret – slukket"
    assert c._vent_decide(s, a, room(19.0), {}, True, True, False, 21.0, now)["til"]  # noqa: SLF001 – jeg fryser
    c.settings.pop(f"{air}.air_vent_red")
    # forvarmning før en blokering: rummet skal også op over gulvet + forvarmningen
    assert c._vent_decide(s, a, room(19.9), {"Loft": 0.6}, False, False, False, 21.0, now)["til"]  # noqa: SLF001
    # skrives: til og hastighed
    await c._vent_apply(s, {"til": True, "maks": "4"})  # noqa: SLF001
    await ha.async_block_till_done()
    assert ("speed", 4.0) in calls and ("mode", "On") in calls
    # lige skiftet: et nyt skift venter
    ha.states.async_set("select.vent_mode", "On", {"options": ["Auto", "Off", "On"]})
    ha.states.async_set("number.vent_speed", "4", {"min": 0, "max": 10})
    v = c._vent_decide(s, c.air[air], room(19.9), {}, False, False, False, 21.0, time.time())  # noqa: SLF001
    assert v["til"] and "venter" in v["grund"]


async def test_ventilation_speed_follows_the_learned_effect(ha: HomeAssistant) -> None:
    """0.74.0 (brugeren 7/12-2026: »en nødvendighed at ventilationen kører mere … baseret på data«): ventilationens virkning
    læres af historikken – hvor meget mere rummet følger luften ved enheden for hvert hastighedstrin – og hastigheden vælges
    efter den: det laveste trin, der holder rummet (og får det op til gulvet på en time), aldrig over brugerens højeste. Er
    virkningen ikke lært, køres den højeste som før. Kun historik efter den seneste ændring af ventilationen i
    tiltags-kalenderen tæller. Målingerne lægges fra hvert skift af hastigheden, så styringens egne skift – et par minutter
    inde i hvert kvarter – ikke koster målinger."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from custom_components.varmemodel import air_runtime as co

    c, s, air = await _air_ref_entry(ha)
    ha.states.async_set("select.vent_mode", "Off", {"options": ["Auto", "Off", "On"]})
    ha.states.async_set("number.vent_speed", "1", {"min": 0, "max": 10})
    s.conf["assist_fan"], s.conf["assist_fan_speed"] = "select.vent_mode", "number.vent_speed"
    c.settings.update({f"{air}.air_ref": "Reposen", f"{air}.air_vent_rooms": "Loft", f"{air}.air_vent_day": "10"})
    assert c.air_options(s, "air_vent_speed") == ["need", "max"] and c.air_setting(s, "air_vent_speed") == "need"
    assert c.air_setting(s, "air_vent_red") is True
    # rummets model: afkøling 0,02 pr. time pr. °C mod ude, og 0,08 pr. time pr. °C mod rummet ved enheden (lært med åben dør)
    c._air_rooms_meta = lambda src: [{"navn": "Loft", "e": "sensor.rum_2", "gulv": 19.5, "cool": 0.02, "free": 0.0,  # noqa: SLF001
                                      "nb": [(0.08, "sensor.rum_3")]}]
    room = lambda t: [SimpleNamespace(name="Loft", t_now=t, t_min=19.5)]  # noqa: E731
    a = c.air.setdefault(air, {})
    now = time.time()
    # ikke lært endnu: den højeste tilladte, som før
    v = c._vent_decide(s, a, room(19.45), {}, False, False, False, 22.5, now, 4.0)  # noqa: SLF001
    assert v["til"] and v["hastighed"] == 10 and "ikke lært" in v["hastighed_efter"] and v["holder_ved"] is None

    # Historikken: døren er lukket (den rigtige kobling uden ventilation er 0,024, ikke rummodellens 0,08), og hvert
    # hastighedstrin lægger 0,014 til. Luften ved enheden 22 °C, ude 4 °C. Slukket i 6 timer, så hastighed 1 i 6 timer – og
    # derefter skifter styringen i hvert eneste kvarter (2 min. inde i det) mellem 7 og 10: hvert kvarter giver stadig en måling.
    t0 = float(int(now // 900 * 900) - 30 * 3600)
    utc = dt_util.utc_from_timestamp
    row = lambda ts, state: SimpleNamespace(last_updated=utc(ts), state=str(state), attributes={})  # noqa: E731
    plan = [(0, "Off", 1), (6 * 3600 + 120, "On", 1)] + [(12 * 3600 + 120 + q * 900, "On", 7 if q % 2 == 0 else 10) for q in range(48)]
    mode = [row(t0 + sec, m) for sec, m, _ in plan[:2]]
    spd = [row(t0 + sec, v_) for sec, _, v_ in plan]
    temp, temps = 19.0, []
    for i in range(24 * 60 + 1):  # føleren melder hvert minut
        temps.append(row(t0 + i * 60, round(temp, 4)))
        speed = next(v_ if m == "On" else 0 for sec, m, v_ in reversed(plan) if i * 60 >= sec)
        temp += (-0.02 * (temp - 4.0) + (0.024 + 0.014 * speed) * (22.0 - temp)) / 60
    for i in range(600, 615):  # et kvarters udluftning kl. 10
        temps[i] = row(t0 + i * 60, round(float(temps[i].state) - 0.6, 4))
    hist = {"sensor.rum_2": temps, "sensor.rum_3": [row(t0 - 60, 22.0)], "sensor.ude": [row(t0 - 60, 4.0)],
            "select.vent_mode": mode, "number.vent_speed": spd}
    meta = c._air_rooms_meta(s)  # noqa: SLF001
    with patch.object(co.history, "get_significant_states", return_value=hist):
        fit = c._vent_fit_sync(meta, "sensor.rum_3", "sensor.ude", "select.vent_mode", "number.vent_speed", t0, t0 + 24 * 3600,  # noqa: SLF001
                               [(t0 + 2 * 3600, t0 + 3 * 3600)])
    f = fit["rum"]["Loft"]
    assert abs(f["k"] - 0.014) < 0.001 and abs(f["l"] - (0.024 - 0.08)) < 0.004
    # 6 timer på hastighed 1 = 12 målinger på en halv time, og de 12 timer med et skift i hvert kvarter giver en måling pr. kvarter
    # (47 – det sidste kvarter når ikke at blive færdigt). De to målinger i den første time efter starten hører til springet
    # (0.77.0) og tæller ikke i den jævne virkning – heller ikke den første time efter det store skift fra hastighed 1 til 7
    # (0.78.0); skiftene mellem 7 og 10 er små og måles som før
    assert fit["målinger"] == 13 + 12 + 47 and f["n_til"] >= 10 + 47 - 7 and fit["skift"] == 49 and fit["fra"] == round(t0)
    assert fit["start_stop"] == 1 and fit["hastighedsskift"] == 1 and abs(f.get("spring", 0.0)) < 0.1 and not f.get("spring_sikker")
    assert fit["udluftning"] == 1 and 2 <= fit["ignoreret"] <= 3 and f["udskud"] <= 2

    # … og læringen selv: kun efter den seneste ændring af ventilationen i kalenderen, og gemt til næste kvarter
    spans = [(t0 - 7200, t0 - 3600, "ventilatoren vendt til indblæsning"), (t0 + 3600, t0 + 5400, "dørtest – ignorer ventilation")]
    seen: list = []

    def fake(rooms, ref, out, vent, vsp, start, end, skip):  # noqa: ANN001, ANN202
        seen.append((start, skip))
        return fit

    with patch.object(type(c), "_calendar_spans", return_value=spans), patch.object(c, "_vent_fit_sync", fake):
        await c._vent_learn(s, now)  # noqa: SLF001
    assert seen[0][0] == t0 - 3600 and seen[0][1] == [(t0 + 3600, t0 + 5400)]
    assert a["vent_fit"]["rum"]["Loft"]["k"] == f["k"] and a["vent_fit"]["ændret"] == round(t0 - 3600)

    # Hastigheden efter behov. 0,05 °C under gulvet, 3 °C varmere luft: holder ved ca. 5,5 – op til gulvet på en time: 7
    v = c._vent_decide(s, a, room(19.45), {}, False, False, False, 22.5, now, 4.0)  # noqa: SLF001
    assert v["til"] and v["hastighed"] == 7 and v["hastighed_efter"] == "behov" and 5.2 < v["holder_ved"]["Loft"] < 5.9
    # … og kortets tal: den hastighed, der holder rummet på dets gulv (19,5 °C) med luften ved enheden, som den er nu
    assert 5.2 < v["holder_gulvet_ved"]["Loft"] < 5.9
    cold = c._vent_decide(s, a, room(18.0), {}, False, False, False, 21.0, now, 4.0)  # noqa: SLF001
    assert 4.5 < cold["holder_ved"]["Loft"] < 5.5 and cold["holder_gulvet_ved"]["Loft"] > 10  # gulvet kræver varmere luft, end der er
    # kører på 7, rummet er lige over gulvet, og luften er 3,9 °C varmere: 5 holder det – ned med det samme, når der er plads
    ha.states.async_set("select.vent_mode", "On", {"options": ["Auto", "Off", "On"]})
    ha.states.async_set("number.vent_speed", "7", {"min": 0, "max": 10})
    v = c._vent_decide(s, a, room(19.6), {}, False, False, False, 23.5, now, 4.0)  # noqa: SLF001
    assert v["til"] and v["hastighed"] == 5 and 3.8 < v["holder_ved"]["Loft"] < 4.3
    # langt under gulvet: alt, hvad der må køres – og aldrig over nattens højeste
    assert c._vent_decide(s, a, room(18.0), {}, False, False, False, 21.0, now, 4.0)["hastighed"] == 10  # noqa: SLF001
    assert c._vent_decide(s, a, room(18.0), {}, False, False, True, 21.0, now, 4.0)["hastighed"] == 1  # noqa: SLF001
    # brugerens valg »altid højeste« og »jeg fryser«: den højeste tilladte
    c.settings[f"{air}.air_vent_speed"] = "max"
    v = c._vent_decide(s, a, room(19.6), {}, False, False, False, 23.5, now, 4.0)  # noqa: SLF001
    assert v["hastighed"] == 10 and v["hastighed_efter"] == "altid højeste" and v["valg"] == "max"
    c.settings[f"{air}.air_vent_speed"] = "need"
    assert c._vent_decide(s, a, room(19.6), {}, True, True, False, 23.5, now, 4.0)["hastighed_efter"] == "jeg fryser"  # noqa: SLF001
    # uden udetemperatur kan tabet ikke regnes: den højeste
    assert c._vent_decide(s, a, room(19.45), {}, False, False, False, 22.5, now)["hastighed"] == 10  # noqa: SLF001
    # det skrives: hastigheden efter behov, ikke den højeste
    calls: list = []
    ha.services.async_register("number", "set_value", lambda call: calls.append(call.data["value"]))
    await c._vent_apply(s, {"til": True, "maks": "10", "hastighed": 5})  # noqa: SLF001
    await ha.async_block_till_done()
    assert calls == [5.0]
    # kortets tal: koblingen uden ventilation og pr. trin, og at tallet er sikkert nok
    view = c._vent_fit_view(s, a["vent_fit"])  # noqa: SLF001
    assert view["rum"]["Loft"]["sikker"] and abs(view["rum"]["Loft"]["uden_ventilation"] - 0.024) < 0.004
    assert view["rum"]["Loft"]["pr_trin"] == f["k"] and view["ændret_i_kalenderen"]


async def test_ventilation_sees_the_door_and_the_jump_at_start(ha: HomeAssistant) -> None:
    """0.77.0 (brugeren 7/12-2026: »modellen må kunne gennemskue om rummene er med åben eller lukket dør … den pustes trods alt
    ind nede ved gulvet, så det kan jo nemt cirkulere kold luft imens den varme luft pustes ind«).

    To rum bag ventilationen. I det ene åbnes døren de sidste timer: koblingen til luften ved enheden »nu« læses af de
    seneste målinger, bruges i hastigheden og i rummets forudsigelse, og kortet får »åben«. I det andet varmer ventilationen
    ikke, men føleren falder 1 °C, hver gang den starter (og kommer tilbage, når den stopper): det måles som et spring – ikke
    som udluftning – og rummet kalder ikke på ventilationen, for den hjælper det ikke."""
    import math
    from types import SimpleNamespace
    from unittest.mock import patch

    from custom_components.varmemodel import air_runtime as co

    c, s, air = await _air_ref_entry(ha)
    ha.states.async_set("select.vent_mode", "Off", {"options": ["Auto", "Off", "On"]})
    ha.states.async_set("number.vent_speed", "5", {"min": 0, "max": 10})
    s.conf["assist_fan"], s.conf["assist_fan_speed"] = "select.vent_mode", "number.vent_speed"
    c.settings.update({f"{air}.air_ref": "Reposen", f"{air}.air_vent_rooms": "Loft + Kvist", f"{air}.air_vent_day": "10"})
    meta = [{"navn": "Loft", "e": "sensor.rum_2", "gulv": 19.5, "cool": 0.02, "free": 0.0, "nb": [(0.08, "sensor.rum_3")]},
            {"navn": "Kvist", "e": "sensor.rum_9", "gulv": 19.5, "cool": 0.02, "free": 0.0, "nb": [(0.08, "sensor.rum_3")]}]
    c._air_rooms_meta = lambda src: meta  # noqa: SLF001
    now = time.time()
    t0 = float(int(now // 900 * 900) - 49 * 3600)
    utc = dt_util.utc_from_timestamp
    row = lambda ts, state: SimpleNamespace(last_updated=utc(ts), state=str(state), attributes={})  # noqa: E731
    # 48 timer i runder på 8: slukket 3 t, hastighed 5 i 3 t, hastighed 9 i 2 t → 6 starter og 5 stop
    plan = []
    for k in range(6):
        plan += [(k * 8 * 3600, "Off", 5), (k * 8 * 3600 + 3 * 3600, "On", 5), (k * 8 * 3600 + 6 * 3600, "On", 9)]
    mode = [row(t0 + sec, m) for sec, m, _ in plan if _ == 5]
    spd = [row(t0 + sec, v_) for sec, _, v_ in plan]
    loft, kvist, mix, loft_rows, kvist_rows = 19.0, 19.0, 0.0, [], []
    for i in range(48 * 60 + 1):  # følerne melder hvert minut
        speed = next(v_ if m == "On" else 0 for sec, m, v_ in reversed(plan) if i * 60 >= sec)
        loft_rows.append(row(t0 + i * 60, round(loft, 4)))
        kvist_rows.append(row(t0 + i * 60, round(kvist - 1.0 * mix, 4)))  # føleren ser 1 °C koldere luft, mens der røres rundt
        door = 0.20 if i >= 40 * 60 else 0.024  # Loft: døren åbnes efter 40 timer
        loft += (-0.02 * (loft - 4.0) + (door + 0.014 * speed) * (22.0 - loft)) / 60
        kvist += (-0.02 * (kvist - 4.0) + 0.024 * (22.0 - kvist)) / 60  # Kvist: ventilationen varmer ikke rummet
        mix += ((1.0 if speed else 0.0) - mix) * (1 - math.exp(-1 / 10))  # luften er rørt rundt på ca. 10 min.
    hist = {"sensor.rum_2": loft_rows, "sensor.rum_9": kvist_rows, "sensor.rum_3": [row(t0 - 60, 22.0)], "sensor.ude": [row(t0 - 60, 4.0)],
            "select.vent_mode": mode, "number.vent_speed": spd}
    with patch.object(co.history, "get_significant_states", return_value=hist):
        fit = c._vent_fit_sync(meta, "sensor.rum_3", "sensor.ude", "select.vent_mode", "number.vent_speed", t0, t0 + 48 * 3600, [])  # noqa: SLF001
    assert fit["start_stop"] == 11 and fit["udluftning"] == 0  # faldet ved start er ikke udluftning
    lo, kv = fit["rum"]["Loft"], fit["rum"]["Kvist"]
    # Loft: de seneste 6 timer (døren åben: 0,20 mod rummodellens 0,08) afviger sikkert fra hele perioden – og bruges
    assert abs(lo["l_nu"] - 0.12) < 0.03 and lo["l_brug"] == lo["l_nu"] and lo["l"] < lo["l_nu"] - 0.05
    assert not lo.get("spring_sikker") or abs(lo["spring"]) < 0.2
    # Kvist: ingen virkning pr. trin, døren uændret (ingen l_brug), og et sikkert spring på ca. −1 °C målt ved start og stop
    assert abs(kv["k"]) < 0.002 and "l_brug" not in kv and abs(kv["l"] - (0.024 - 0.08)) < 0.01
    assert -1.05 < kv["spring"] < -0.8 and kv["spring_n"] >= 9 and kv["spring_sikker"]

    a = c.air.setdefault(air, {})
    a["vent_fit"] = fit
    rooms = lambda tl, tk: [SimpleNamespace(name="Loft", t_now=tl, t_min=19.5), SimpleNamespace(name="Kvist", t_now=tk, t_min=19.5)]  # noqa: E731
    # kun Kvist mangler varme: ventilationen hjælper den ikke – den starter ikke, og grunden står der
    v = c._vent_decide(s, a, rooms(20.5, 18.5), {}, False, False, False, 22.5, now, 4.0)  # noqa: SLF001
    assert not v["til"] and "Kvist" in v["hjælper_ikke"] and "Loft" not in v["hjælper_ikke"] and "rummene har varme nok" in v["grund"]
    # begge mangler: den kører for Loft – og med døren åben skal der kun lidt til (koblingen uden ventilation er 0,20, ikke 0,024)
    v = c._vent_decide(s, a, rooms(19.45, 18.5), {}, False, False, False, 22.5, now, 4.0)  # noqa: SLF001
    assert v["til"] and v["hastighed_efter"] == "behov" and v["hastighed"] <= 2 and v["holder_ved"] == {"Loft": 0.0}
    # 0.77.1: den luft ved enheden, der holder rummet på dets gulv ved den højeste tilladte hastighed om dagen (10) og om
    # natten (den laveste): rummets tab ved gulvet (0,02 × (19,5 − 4) = 0,31 °C/t) delt med koblingen – døren nu + trinene
    door_k = 0.08 + lo["l_brug"]
    night = float(c.air_setting(s, "air_vent_night"))
    assert v["luft_nu"] == 22.5 and set(v["kræver_luft"]) == {"Loft"}  # Kvist kan ventilationen ikke hjælpe
    assert abs(v["kræver_luft"]["Loft"]["dag"] - (19.5 + 0.31 / (door_k + 10 * lo["k"]))) < 0.06
    assert abs(v["kræver_luft"]["Loft"]["nat"] - (19.5 + 0.31 / (door_k + night * lo["k"]))) < 0.06
    assert v["kræver_luft"]["Loft"]["nat"] > v["kræver_luft"]["Loft"]["dag"]
    closed = {**fit, "rum": {**fit["rum"], "Loft": {k: x for k, x in lo.items() if k != "l_brug"}}}
    v2 = c._vent_decide(s, {**a, "vent_fit": closed}, rooms(19.45, 18.5), {}, False, False, False, 22.5, now, 4.0)  # noqa: SLF001
    assert v2["hastighed"] > v["hastighed"]
    # er Loft det eneste rum, og hjælper ventilationen heller ikke det, står den stille
    none = {**fit, "rum": {"Loft": {**lo, "k": -0.001}, "Kvist": kv}}
    v3 = c._vent_decide(s, {**a, "vent_fit": none}, rooms(19.0, 18.5), {}, False, False, False, 22.5, now, 4.0)  # noqa: SLF001
    assert not v3["til"] and "hjælper ikke" in v3["grund"] and set(v3["hjælper_ikke"]) == {"Loft", "Kvist"}

    # kortets tal: tilstanden, døren og springet
    view = c._vent_fit_view(s, fit)["rum"]  # noqa: SLF001
    assert view["Loft"]["dør"] == "åben" and view["Loft"]["dør_ændret"] and view["Loft"]["tilstand"] == "sikker"
    assert view["Kvist"]["dør"] == "lukket" and view["Kvist"]["tilstand"] == "ingen" and view["Kvist"]["spring_sikker"]
    # rummets forudsigelse: koblingen til luften ved enheden er døren nu plus det, ventilationen lægger til, mens den kører
    ref, door, fan, fan_h = c.vent_coupling(s, "Loft")
    assert ref == "sensor.rum_3" and door == lo["l_nu"] and fan == 0.0 and set(fan_h) == {0.0} and len(fan_h) == 48  # slukket
    ha.states.async_set("select.vent_mode", "On", {"options": ["Auto", "Off", "On"]})
    assert abs(c.vent_coupling(s, "Loft")[2] - 5 * lo["k"]) < 1e-9 and c.vent_coupling(s, "Kvist")[2] == 0.0
    assert c.vent_coupling(s, "Reposen") is None
    # … og den når frem til planens rum: rummodellens nabo-led (0,08, lært over uger) er rettet til døren nu og ventilationen
    r = next(x for x in c.rooms_cfg if x["key"] == "sensor.rum_2")
    r["neighbours"] = ["sensor.rum_3"]
    c.rooms["sensor.rum_2"] = {"value": 0.4, "extra": {"sources": {s.name: {"now": 0.5, "delayed": 0.0}},
                                                       "neighbours": {c._label("sensor.rum_3"): {"per_h_k": 0.08}}}}  # noqa: SLF001
    pr = c._plan_room(r, s, 19.5)  # noqa: SLF001
    assert abs(pr.neighbours[0][0] - (0.08 + lo["l_nu"] + 5 * lo["k"])) < 1e-9
    # 0.78.1: nattens og dagens højeste hastighed er ikke den samme – forudsigelsen regner ventilationen time for time. Den
    # kører på 5 = dagens grænse nu, så den regnes på grænsen i hver time: 5 om dagen, 1 om natten (22–06)
    ha.states.async_set("number.vent_speed", "5", {"min": 1, "max": 10})
    c.settings.update({f"{air}.air_vent_day": "5", f"{air}.air_vent_night": "1", f"{air}.air_night_start": "22:00:00", f"{air}.air_night_end": "06:00:00"})
    h0 = int(time.time() // 3600 * 3600)
    night = [(x := dt_util.as_local(dt_util.utc_from_timestamp(h0 + j * 3600)).hour) >= 22 or x < 6 for j in range(48)]
    if not night[0]:
        fan_h = c.vent_coupling(s, "Loft")[3]
        assert all(abs(x - (1 if n_ else 5) * lo["k"]) < 1e-4 for x, n_ in zip(fan_h, night))
        pr = c._plan_room(r, s, 19.5)  # noqa: SLF001
        assert len(pr.neighbours[0]) == 5 and abs(pr.neighbours[0][4][night.index(True)] - (0.08 + lo["l_nu"] + lo["k"])) < 1e-4
        # efter behov under grænsen (hastighed 3 af højst 5): hastigheden nu, dog aldrig over timens grænse
        ha.states.async_set("number.vent_speed", "3", {"min": 1, "max": 10})
        assert all(abs(x - (1 if n_ else 3) * lo["k"]) < 1e-4 for x, n_ in zip(c.vent_coupling(s, "Loft")[3], night))
        ha.states.async_set("number.vent_speed", "5", {"min": 1, "max": 10})
    a["vent_fit"] = {**fit, "rum": {}}
    assert c._plan_room(r, s, 19.5).neighbours[0][0] == 0.08  # noqa: SLF001 – intet lært: rummodellens tal, som før


async def test_ventilation_rooms_are_measured_at_the_unit(ha: HomeAssistant) -> None:
    """0.69.0 (brugeren 6/12-2026): de rum, ventilationen henter varmen til, får den fra rummet ved enheden – et rum bag en
    lukket dør »bør ikke i sig selv kunne få varmepumpen til at skrue op«, når der er varmt, hvor den selv når hen. Styrer
    Varmemodel ventilationen, og er føleren ved enheden et af kildens rum, måles de rum ved enheden: set fra varmepumpen er de
    aldrig koldere end luften dér minus 1 °C. Stigen skruer ikke op for dem, planen varmer ikke for dem, og begge siger hvorfor.
    Er luften ved enheden for kold til at forsyne dem, tæller de som før."""
    from dataclasses import replace
    from types import SimpleNamespace

    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    names = ["Loft", "Reposen"]
    # uden ventilation – eller uden at Varmemodel styrer den – står varmepumpen selv for rummene
    assert c._vent_via(s, names) is None  # noqa: SLF001
    ha.states.async_set("select.vent_mode", "Off", {"options": ["Auto", "Off", "On"]})
    s.conf["assist_fan"] = "select.vent_mode"
    c.settings[f"{air}.air_vent_rooms"] = "Loft"
    assert c._vent_via(s, names) is None  # noqa: SLF001
    c.settings[f"{air}.air_vent_control"] = True
    assert c._vent_via(s, names) is None  # noqa: SLF001 – føleren ved enheden er enhedens egen: luften dér kendes ikke i planen
    c.settings[f"{air}.air_ref"] = "Reposen"
    assert c._vent_via(s, names) == ("Reposen", {"Loft"})  # noqa: SLF001
    assert c._vent_via(s, ["Loft"]) is None  # noqa: SLF001 – rummet ved enheden er ikke med (ingen måling eller model)
    ha.states.async_set("select.vent_mode", "unavailable")
    assert c._vent_via(s, names) is None  # noqa: SLF001 – ventilationen svarer ikke
    ha.states.async_set("select.vent_mode", "Off", {"options": ["Auto", "Off", "On"]})

    # Stigen: værelset er 0,5 °C under gulvet, men der er 21,2 °C ved enheden (1,7 °C over gulvet) – der skrues ikke op
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)],
                        rooms={"Loft": [19.0] * 6, "Reposen": [21.2] * 6})
    unit = PlanRoom("Reposen", 21.2, -99.0, 1.0, 0.0, 0.02, margin=0.3)
    cold = PlanRoom("Loft", 19.0, 19.5, 0.1, 0.0, 0.02, margin=0.3, t_max=22.5)
    ha.states.async_set("climate.ll", "off", {**LL_ATTRS, "current_temperature": 21.0, "temperature": 20, "fan_mode": "Mid"})
    t = time.time()
    c._air_step(s, "climate.ll", p, [cold, unit], True, False, t)  # noqa: SLF001 – som før: rummet selv bestemmer
    v = c.air[air]["view"]
    assert v["margen"] == {"Loft": -0.5} and v["ved_enheden"] is None and "højeste blæser" in v["grund"]
    c.air[air].update(on=False, rung=None)
    c._air_step(s, "climate.ll", p, [replace(cold, via="Reposen"), unit], True, False, t)  # noqa: SLF001
    v = c.air[air]["view"]
    assert v["margen"] == {"Loft": -0.5} and v["ved_enheden"] == {"Loft": {"rum": "Reposen", "margen": 0.7, "kræver": 20.5}}
    assert "højeste blæser" not in v["grund"] and "under gulvet" not in v["grund"]
    assert "Loft mangler varme, men der er varmt nok ved enheden (21,2 °C): ventilationens opgave" in v["grund"]
    # … men er luften ved enheden for kold til at forsyne det (under gulvet + 1 °C), er rummets behov et krav til luften dér:
    # stigen går efter rummet ved enheden (dets temperatur og tendens) og siger det, som det er
    c.air[air].update(on=False, rung=None)
    low = [replace(cold, via="Reposen"), replace(unit, t_now=20.2)]
    c._air_step(s, "climate.ll", p, low, True, False, t)  # noqa: SLF001
    v = c.air[air]["view"]
    assert v["ved_enheden"] == {"Loft": {"rum": "Reposen", "margen": -0.3, "kræver": 20.5}} and "ventilationens opgave" not in v["grund"]
    assert "højeste blæser" in v["grund"]  # starten: alt, varmepumpen skal varme, mangler varme
    c._air_rise[air] = {"Loft": 0.5, "Reposen": -0.1}  # noqa: SLF001 – værelset stiger, men luften ved enheden gør ikke
    c._air_step(s, "climate.ll", p, low, True, False, t + 1900)  # noqa: SLF001
    g = c.air[air]["view"]["grund"]
    assert "Reposen er 0,3 °C for kold til at forsyne Loft (gulv + 1 °C)" in g and "stiger kun −0,10 °C/t" in g and "et trin op" in g
    c._air_rise[air] = {"Loft": -0.5, "Reposen": 0.4}  # noqa: SLF001 – luften ved enheden stiger: trinnet virker og holdes
    c._air_step(s, "climate.ll", p, low, True, False, t + 3800)  # noqa: SLF001
    g = c.air[air]["view"]["grund"]
    assert "Reposen er 0,3 °C for kold til at forsyne Loft (gulv + 1 °C), men stiger 0,40 °C/t" in g and "holder" in g
    c._air_rise[air] = {}  # noqa: SLF001

    # Planen: rummene får »via«, når reglen gælder – og planen varmer ikke for værelset, når der er varmt nok ved enheden
    c.rooms["sensor.rum_2"] = {"value": 0.2, "extra": {"sources": {"Luft-luft": {"now": 0.05, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c.rooms["sensor.rum_3"] = {"value": 0.2, "extra": {"sources": {"Luft-luft": {"now": 1.0, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    ha.states.async_set("sensor.rum_3", "23.5", {"state_class": "measurement"})
    await c.async_replan()
    pl = c.plans[air]
    assert pl["rooms_planned"] == ["Loft"] and "ventilationens opgave" in pl["reason"] and not pl["problems"]
    with_rule = pl["el_kwh"]
    c.settings[f"{air}.air_vent_control"] = False
    await c.async_replan()
    assert c.plans[air]["el_kwh"] > with_rule + 1.0 and "ventilationens opgave" not in c.plans[air]["reason"]


async def test_a_room_outside_the_plan_can_be_chosen_to_heat_for(ha: HomeAssistant) -> None:
    """0.78.2 (brugeren 7/12-2026: rummet ved enheden manglede i listen – det »skal jo stadig kunne have en høj nok temperatur
    til at kunne varme« de andre): et rum med gulv, der ikke tæller med i planen, kan vælges til – men er ikke med som standard."""
    from custom_components.varmemodel.const import AIR_ROOMS

    c, s, air = await _air_ref_entry(ha, unit={"in_plan": False, "minimum": 20.0, "maximum": 23.0}, more=(("Kvist", "sensor.rum_4"),))
    for eid, now_ in (("sensor.rum_2", 0.05), ("sensor.rum_3", 1.0), ("sensor.rum_4", 0.6)):
        c.rooms[eid] = {"value": 0.2, "extra": {"sources": {"Luft-luft": {"now": now_, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    assert "Loft + Reposen + Kvist" in c.air_options(s, AIR_ROOMS) and c.air_setting(s, AIR_ROOMS) == "Loft + Kvist"
    assert not c.air_heats(s, "Reposen")
    await c.async_replan()
    assert c.plans[air]["rooms_planned"] == ["Loft", "Kvist"]
    c.settings[f"{air}.{AIR_ROOMS}"] = "Reposen + Kvist"
    await c.async_replan()
    assert c.air_heats(s, "Reposen") and c.plans[air]["rooms_planned"] == ["Reposen", "Kvist"]
    assert c.air[air]["view"]["varmer_for"] == ["Kvist", "Reposen"]


async def test_air_heats_for_the_chosen_rooms(ha: HomeAssistant) -> None:
    """0.78.0 (brugeren 7/12-2026: »en multiple choice dropdown hvor jeg vælger de rum [varmepumpen] skal varme nødvendigt op
    med de tilgængelige midler … jeg vil gerne kunne vælge til og fra«): »Varmer for« er alle kombinationer af kildens rum –
    alle som standard. Et rum, der er valgt fra, vises og læres som før, og ventilationen betjener det stadig efter sit eget
    valg, men det kalder ikke på varmepumpen – hverken i planen eller på stigen. Et valgt ventilationsrum kræver den luft ved
    enheden, der målt holder det på gulvet (time for time), højst det, luften dér kan blive."""
    from custom_components.varmemodel.const import AIR_ROOMS, AIR_ROOMS_NONE

    c, s, air = await _air_ref_entry(ha, unit={"in_plan": True, "minimum": 20.0, "maximum": 23.0}, more=(("Kvist", "sensor.rum_4"),))
    for eid, now_ in (("sensor.rum_2", 0.05), ("sensor.rum_3", 1.0), ("sensor.rum_4", 0.6)):
        c.rooms[eid] = {"value": 0.2, "extra": {"sources": {"Luft-luft": {"now": now_, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    opts = c.air_options(s, AIR_ROOMS)
    assert opts[0] == "Loft + Reposen + Kvist" and opts[-1] == AIR_ROOMS_NONE and len(opts) == 8 and {"Kvist", "Loft + Kvist"} <= set(opts)
    assert c.air_setting(s, AIR_ROOMS) == opts[0] and all(c.air_heats(s, n) for n in ("Loft", "Reposen", "Kvist"))
    sel = next(x for x in ha.states.async_all("select") if x.entity_id.endswith("heats_rooms"))
    assert sel.state == opts[0] and sel.attributes["options"] == opts
    await c.async_replan()
    assert c.plans[air]["rooms_planned"] == ["Loft", "Reposen", "Kvist"] and c.air[air]["view"]["varmer_for"] == ["Kvist", "Loft", "Reposen"]
    all_kwh = c.plans[air]["el_kwh"]
    # kun Kvist: de to andre vises stadig i planen, men har intet gulv dér – og stigen går kun efter Kvist
    await ha.services.async_call("select", "select_option", {"entity_id": sel.entity_id, "option": "Kvist"}, blocking=True)
    await ha.async_block_till_done()
    assert c.air_setting(s, AIR_ROOMS) == "Kvist" and c.air_heats(s, "Kvist") and not c.air_heats(s, "Loft")
    assert next(x for x in ha.states.async_all("select") if x.entity_id.endswith("heats_rooms")).state == "Kvist"
    pl, view = c.plans[air], c.air[air]["view"]
    assert pl["rooms_planned"] == ["Kvist"] and set(pl["rooms"]) == {"Loft", "Reposen", "Kvist"} and pl["el_kwh"] < all_kwh
    assert view["varmer_for"] == ["Kvist"] and set(view["margen"]) == {"Kvist"} and not pl["problems"]
    # ventilationen betjener stadig sit rum efter dets rigtige gulv, selv om varmepumpen ikke varmer for det
    ha.states.async_set("select.vent_mode", "Off", {"options": ["Auto", "Off", "On"]})
    s.conf["assist_fan"] = "select.vent_mode"
    c.settings.update({f"{air}.air_vent_rooms": "Loft", f"{air}.air_vent_control": True, f"{air}.air_ref": "Reposen"})
    await c.async_replan()
    vs = c.air[air]["view"]["ventilation_styring"]
    assert vs["til"] and vs["rum"] == ["Loft"] and vs["under"] == -0.5 and c.air[air]["view"]["ved_enheden"] is None
    assert c.plans[air]["rooms_planned"] == ["Kvist"]
    # et gemt valg med et rum, der ikke findes længere: de rum, der findes – findes ingen af dem, er det alle, som før
    c.settings[f"{air}.{AIR_ROOMS}"] = "Kvist + Skuret"
    assert c.air_setting(s, AIR_ROOMS) == "Kvist"
    c.settings[f"{air}.{AIR_ROOMS}"] = "Skuret"
    assert c.air_setting(s, AIR_ROOMS) == opts[0]
    # ingen rum: planen varmer ikke
    c.settings[f"{air}.{AIR_ROOMS}"] = AIR_ROOMS_NONE
    await c.async_replan()
    assert c.plans[air]["rooms_planned"] == [] and c.plans[air]["el_kwh"] == 0 and not any(c.air_heats(s, n) for n in ("Loft", "Reposen", "Kvist"))

    # Et valgt ventilationsrum: det lærte krav til luften ved enheden i stedet for »gulv + 1 °C«. Loft taber 0,02 pr. time pr.
    # °C mod ude (2 °C) og får 0,03 gennem døren + 0,01 pr. hastighedstrin fra luften ved enheden: ved hastighed 4 om dagen
    # skal luften være 19,5 + 0,35 ÷ 0,07 = 24,5 °C, ved hastighed 1 om natten 19,5 + 0,35 ÷ 0,04 = 28,3 °C
    c.settings[f"{air}.{AIR_ROOMS}"] = "Loft + Kvist"
    ha.states.async_set("number.vent_speed", "4", {"min": 1, "max": 4})
    s.conf["assist_fan_speed"] = "number.vent_speed"
    c._air_rooms_meta = lambda src: [{"navn": "Loft", "e": "sensor.rum_2", "gulv": 19.5, "cool": 0.02, "free": 0.0, "nb": [(0.08, "sensor.rum_3")]}]  # noqa: SLF001
    c.air[air]["vent_fit"] = {"t": time.time(), "rum": {"Loft": {"k": 0.01, "l": -0.05, "se_k": 0.002, "n_til": 40, "n": 80}}}
    c.settings.update({f"{air}.air_night_start": "22:00:00", f"{air}.air_night_end": "06:00:00", f"{air}.air_vent_day": "4", f"{air}.air_vent_night": "1"})
    unit = next(r for r in c.rooms_cfg if r["name"] == "Reposen")
    show = [c._plan_room(r, s, 19.5 if r["name"] == "Loft" else -99.0) for r in c.rooms_cfg if c.room_source(r) is s]  # noqa: SLF001
    hours = c.air_plan_inputs[air][0]
    need = c._via_need(s, c.air[air], show, ("Reposen", {"Loft"}), hours)["Loft"]  # noqa: SLF001
    local_h = [dt_util.as_local(dt_util.utc_from_timestamp(h.ts)).hour for h in hours]
    want = [8.75 if (x >= 22 or x < 6) else 5.0 for x in local_h]  # natten kræver varmere luft: ventilationen må kun køre på 1
    assert need["via_cap"] == 23.0 and need["via_jet"] == 0.0 and need["via_lift"] == want and set(want) == {5.0, 8.75}  # stop ikke lært: stigens top
    # … og det, luften ved enheden højst kan blive: stigens højeste setpunkt (her 21,0 – dybden er ikke lært)
    c.settings[f"{air}.air_sp_top"] = "21.0"
    need = c._via_need(s, c.air[air], show, ("Reposen", {"Loft"}), hours)["Loft"]  # noqa: SLF001
    assert need["via_cap"] == 21.0 and need["via_lift"] == want
    # er virkningen ikke lært, gælder det faste tal (ingen liste)
    c.air[air]["vent_fit"] = {"t": time.time(), "rum": {"Loft": {"k": 0.01, "l": -0.05, "se_k": 0.002, "n_til": 3, "n": 9}}}
    assert "via_lift" not in c._via_need(s, c.air[air], show, ("Reposen", {"Loft"}), hours)["Loft"]  # noqa: SLF001
    # planen og stigen bruger kravet: rummet ved enheden (21,2 °C) er på sit loft (21,0) – varmepumpen kan ikke gøre mere for
    # Loft, så det kalder ikke på den, og planen siger hvorfor
    c.air[air]["vent_fit"] = {"t": time.time(), "rum": {"Loft": {"k": 0.01, "l": -0.05, "se_k": 0.002, "n_til": 40, "n": 80}}}
    ha.states.async_set("sensor.rum_2", "18.0", {"state_class": "measurement"})
    await c.async_replan()
    pl, view = c.plans[air], c.air[air]["view"]
    assert pl["rooms_planned"] == ["Loft", "Kvist"] and "luften dér kan højst blive 21,0 °C (højeste setpunkt)" in pl["reason"].replace(".", ",")
    assert view["ved_enheden"] == {"Loft": {"rum": "Reposen", "margen": 0.2, "kræver": 21.0}}
    # køligere ved enheden (20,4 °C): nu mangler luften dér 0,6 °C til det, Loft kræver – stigen går efter rummet ved enheden
    ha.states.async_set("sensor.rum_3", "20.4", {"state_class": "measurement"})
    await c.async_replan()
    view = c.air[air]["view"]
    assert view["ved_enheden"] == {"Loft": {"rum": "Reposen", "margen": -0.6, "kræver": 21.0}} and c.plans[air]["el_kwh"] > 0
    assert unit["in_plan"]


async def test_air_start_with_all_rooms_below_the_floor_goes_straight_to_the_top_fan(ha: HomeAssistant) -> None:
    """Efter en lang blokering, når alle rum er under gulvet: starten går direkte på højeste blæser (powerful, når den er
    tilladt) på stigens laveste temperatur – også i økonomi."""
    from types import SimpleNamespace

    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "powerful"
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [18.0] * 6})
    cold = [PlanRoom("Loft", 18.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    pw = {**LL_ATTRS, "preset_modes": ["none", "powerful"]}
    ha.states.async_set("climate.ll", "off", {**pw, "current_temperature": 18.0, "temperature": 20, "fan_mode": "Mid"})
    d = c._air_step(s, "climate.ll", p, cold, True, False, time.time())  # noqa: SLF001
    tl = c.air[air]["view"]["trin_liste"]
    assert d["step"] == next(k for k, x in enumerate(tl) if x["blæser"] == "powerful")
    assert d["preset"] == "powerful" and d["setpoint"] == tl[0]["setpunkt"]
    assert "starter på højeste blæser" in c.air[air]["view"]["grund"]
    # uden powerful på varmepumpen: højeste blæser
    c.air[air].update(on=False, rung=None)
    ha.states.async_set("climate.ll", "off", {**LL_ATTRS, "current_temperature": 18.0, "temperature": 20, "fan_mode": "Mid"})
    d = c._air_step(s, "climate.ll", p, cold, True, False, time.time())  # noqa: SLF001
    assert d["fan_mode"] == "High" and not d.get("preset") and all(x["blæser"] != "powerful" for x in c.air[air]["view"]["trin_liste"])


async def test_powerful_only_while_a_room_is_below_the_floor(ha: HomeAssistant) -> None:
    """Står stigen på powerful, og er intet rum under gulvet, går den straks til højeste blæser på samme temperatur."""
    from types import SimpleNamespace

    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "powerful"
    pw = {**LL_ATTRS, "preset_modes": ["none", "powerful"]}
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [18.0] * 6})
    cold = [PlanRoom("Loft", 18.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    warm = [PlanRoom("Loft", 20.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    ha.states.async_set("climate.ll", "off", {**pw, "current_temperature": 18.0, "temperature": 20, "fan_mode": "Mid"})
    t = time.time()
    d = c._air_step(s, "climate.ll", p, cold, True, False, t)  # noqa: SLF001
    assert d["preset"] == "powerful"
    d = c._air_step(s, "climate.ll", p, warm, True, False, t + 60)  # noqa: SLF001
    assert d.get("preset") != "powerful" and d["fan_mode"] == "High" and "powerful slås fra" in c.air[air]["view"]["grund"]


async def test_economy_keeps_trying_a_lower_step(ha: HomeAssistant) -> None:
    """Økonomi går et trin ned, når alle rum er over målet og bliver ved med at være det (målt tendens) – også selv om
    overskuddet er mindre end rummodellens usikkerhed. Balance venter på usikkerheden."""
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import DOWN_GAP, DOWN_HOLD
    from custom_components.varmemodel.planner import PlanRoom

    for prio, goes_down in (("economy", True), ("balance", False)):
        c, s, air = await _air_ref_entry(ha)
        c.settings[f"{air}.air_priority"] = prio
        p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [20.0] * 6})
        ok = [PlanRoom("Loft", 20.0, 19.5, 0.7, 0.0, 0.02, margin=0.7, t_max=22.5)]  # 0,5 over gulvet, usikkerhed 0,7
        ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.0, "temperature": 20, "fan_mode": "High"})
        c._air_rise[air] = {"Loft": 0.0}  # noqa: SLF001
        p.hours[0]["el_kw"] = 5.0  # planens el-mål: stigens top – i økonomi ingen bund, når rummene er over målet
        t = time.time()
        first = c._air_step(s, "climate.ll", p, ok, True, False, t)["step"]  # noqa: SLF001
        if prio == "economy":
            # (0.72.0) en start, mens rummene har overskud, begynder på laveste trin: der skal holdes, ikke hentes ind
            assert first == 0 and "laveste trin" in c.air[air]["view"]["grund"]
            # … og står varmepumpen på et højere trin (fx efter »jeg fryser«), går økonomi ned derfra
            rows = c.air[air]["view"]["trin_liste"]
            first = len(rows) - 1
            c.air[air]["rung"] = f"{rows[first]['blæser']} +{rows[first]['niveau']:.1f}"
        c.air[air]["changed"] = t - DOWN_GAP - 10
        c._air_step(s, "climate.ll", p, ok, True, False, t + 1)  # noqa: SLF001
        d = c._air_step(s, "climate.ll", p, ok, True, False, t + DOWN_HOLD + 5)  # noqa: SLF001
        assert (d["step"] < first) is goes_down, prio
        await ha.config_entries.async_unload(c.entry.entry_id)


async def test_minimal_installation_without_local_things(ha: HomeAssistant) -> None:
    """Prøveinstallation (0.47.0): kun en udeføler og en varmepumpe med en elmåler – ingen priser, rum, hjælpere eller
    tidsplaner. Alt sættes op, planen regnes, og intet fejler. Husets egne valg (drift, sæson, ferie, rød, prisloft) findes."""
    import logging

    records: list[logging.LogRecord] = []

    class _H(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    h = _H(level=logging.ERROR)
    logging.getLogger("custom_components.varmemodel").addHandler(h)
    ha.states.async_set("sensor.ude", "3.0", {"state_class": "measurement", "device_class": "temperature"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={"name": "Hus", "outdoor_temp": "sensor.ude"},
                        subentries_data=[_sub({"name": "VP", "source_type": "hydronic", "electricity_energy": "sensor.vp_el"}, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    await c.async_replan()
    await c._house_tick()
    await ha.async_block_till_done()
    names = {x.entity_id for x in ha.states.async_all() if x.entity_id.split(".")[1].startswith("hus_")}
    for suffix in ("operation", "heating_season", "vacation", "red_hours_no_heating", "price_cap", "vacation_lowers_the_floors_by",
                   "outdoor_mean_next_24_h"):
        assert any(n.endswith(suffix) for n in names), suffix
    # Ude, snit næste 24 t (0.50.2): uden vejrudsigt er det udeføleren nu – samme tal som fyringssæsonens døgnets middel
    out = next(x for x in ha.states.async_all() if x.entity_id.endswith("outdoor_mean_next_24_h"))
    assert float(out.state) == 3.0 and out.attributes.get("vejrudsigtens_timer") == 0
    assert out.attributes.get("unit_of_measurement") == "°C" and out.attributes.get("state_class") == "measurement"
    logging.getLogger("custom_components.varmemodel").removeHandler(h)
    assert not records, [r.getMessage() for r in records]
    assert c.heating_season() and c.zone_now() is None and not c.helpers_to_take_over()


async def test_thermostat_found_from_the_valve_device(ha: HomeAssistant) -> None:
    """Rummets termostat findes af sig selv (0.47.0): telestaten sidder på en enhed med præcis én klimaentitet."""
    from homeassistant.helpers import device_registry as dr

    other = MockConfigEntry(domain="termo")
    other.add_to_hass(ha)
    dev = dr.async_get(ha).async_get_or_create(config_entry_id=other.entry_id, identifiers={("termo", "1")})
    reg = er.async_get(ha)
    reg.async_get_or_create("binary_sensor", "termo", "akt", device_id=dev.id, suggested_object_id="stue_aktuator")
    reg.async_get_or_create("climate", "termo", "kl", device_id=dev.id, suggested_object_id="stue")
    ha.states.async_set("sensor.ude", "3.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_s", "20.0", {"state_class": "measurement"})
    room = _sub({"name": "Stue", "temperature": "sensor.rum_s", "valve": "binary_sensor.stue_aktuator", "minimum": 20.0}, "room")
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={"name": "Hus", "outdoor_temp": "sensor.ude"},
                        subentries_data=[_sub({"name": "VP", "source_type": "hydronic", "electricity_energy": "sensor.vp_el"}, "source"), room])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    r = next(x for x in c.rooms_cfg if x["name"] == "Stue")
    assert r["thermostat"] == "climate.stue"
    s = next(iter(c.sources.values()))
    assert c.thermostat_rooms(s) == [r]
    assert any(x.entity_id.endswith("controls_the_thermostats") for x in ha.states.async_all("switch"))


async def test_thermostat_found_from_the_room_sensors_when_the_valve_is_gone(ha: HomeAssistant, monkeypatch) -> None:
    """0.71.1 – et rum, hvor telestaten er taget af (kredsen står altid åben), har stadig sin termostat: den findes via
    rummets temperaturføler – eller fugtføler – på samme enhed og får sit mål skrevet, så den viser, om rummet kalder på
    varme (0.71.2: rummets gulv – den har ingen ventil at holde åben). En varmekildes egen klimaentitet er aldrig et rums termostat, en enhed med flere klimaentiteter giver
    ingen, rum ved en luft-luft-kilde findes ikke via følerne, og en valgt termostat går forud."""
    from homeassistant.helpers import device_registry as dr

    from custom_components.varmemodel import house_control

    async def _nosleep(_s):  # noqa: ANN001
        return None

    monkeypatch.setattr(house_control.asyncio, "sleep", _nosleep)
    other = MockConfigEntry(domain="termo")
    other.add_to_hass(ha)
    reg, devs = er.async_get(ha), dr.async_get(ha)

    def device(key: str, *ents: tuple[str, str]) -> None:
        dev = devs.async_get_or_create(config_entry_id=other.entry_id, identifiers={("termo", key)})
        for domain, oid in ents:
            reg.async_get_or_create(domain, "termo", f"{key}_{domain}_{oid}", device_id=dev.id, suggested_object_id=oid)

    device("stue", ("sensor", "stue_temp"), ("climate", "stue"))  # termostaten melder selv rummets temperatur
    device("entre", ("sensor", "entre_fugt"), ("climate", "entre"))  # … eller kun dets fugt (temperaturen måles et andet sted)
    device("to", ("sensor", "rum_c_temp"), ("climate", "c1"), ("climate", "c2"))  # to klimaentiteter: ikke entydig
    device("vp", ("sensor", "rum_d_temp"), ("climate", "vp"))  # varmepumpens egen enhed: dens climate er ikke en rumtermostat
    device("ll", ("sensor", "loft_temp"), ("climate", "ll"))  # luft-luft-enheden måler selv sit rum
    device("valgt", ("sensor", "rum_e_temp"), ("climate", "e_auto"))
    for eid in ("sensor.stue_temp", "sensor.entre_temp", "sensor.rum_c_temp", "sensor.rum_d_temp", "sensor.loft_temp", "sensor.rum_e_temp"):
        ha.states.async_set(eid, "20.4", {"state_class": "measurement", "unit_of_measurement": "°C"})
    ha.states.async_set("sensor.ude", "3.0", {"state_class": "measurement"})
    for eid in ("climate.stue", "climate.entre", "climate.e_valgt"):
        ha.states.async_set(eid, "heat", {"temperature": 18.0, "min_temp": 5.0, "max_temp": 30.0, "target_temp_step": 0.5})
    ha.states.async_set("climate.vp", "heat", {"temperature": 30})
    ha.states.async_set("climate.ll", "heat", {"temperature": 21})
    ha.states.async_set("binary_sensor.e_ventil", "on", {})
    hyd = {"name": "VP", "source_type": "hydronic", "electricity_energy": "sensor.vp_el", "onoff_target": "climate.vp"}
    air = {"name": "LL", "source_type": "air_air", "electricity_energy": "sensor.ll_el"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={"name": "Hus", "outdoor_temp": "sensor.ude"},
                        subentries_data=[_sub(hyd, "source"), _sub(air, "source")])
    e.add_to_hass(ha)
    from homeassistant.config_entries import ConfigSubentry

    sid_h, sid_a = (next(k for k, x in e.subentries.items() if x.data["source_type"] == kind) for kind in ("hydronic", "air_air"))
    rooms = [{"name": "Stue", "temperature": "sensor.stue_temp", "always_open": True, "minimum": 20.0},
             {"name": "Entre", "temperature": "sensor.entre_temp", "humidity": "sensor.entre_fugt", "always_open": True, "minimum": 19.0},
             {"name": "Rum C", "temperature": "sensor.rum_c_temp", "always_open": True, "minimum": 20.0},
             {"name": "Rum D", "temperature": "sensor.rum_d_temp", "always_open": True, "minimum": 20.0},
             {"name": "Loft", "temperature": "sensor.loft_temp", "heat_source": sid_a, "minimum": 20.0},
             {"name": "Rum E", "temperature": "sensor.rum_e_temp", "valve": "binary_sensor.e_ventil", "thermostat": "climate.e_valgt", "minimum": 20.0},
             {"name": "Uden", "temperature": "sensor.ude", "minimum": 20.0}]  # hverken telestat, altid åben eller kilde: ikke et rum ved gulvvarmen
    for r in rooms:
        ha.config_entries.async_add_subentry(e, ConfigSubentry(data=r, subentry_type="room", title=r["name"], unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    got = {r["name"]: r["thermostat"] for r in c.rooms_cfg}
    assert got == {"Stue": "climate.stue", "Entre": "climate.entre", "Rum C": None, "Rum D": None, "Loft": None,
                   "Rum E": "climate.e_valgt", "Uden": None}
    s = c.sources[sid_h]
    assert [r["name"] for r in c.thermostat_rooms(s)] == ["Stue", "Entre", "Rum E"] and not c.thermostat_rooms(c.sources[sid_a])
    # målet skrives: et rum med telestat holdes åbent (varmepumpen varmer → gulv + bånd + 0,5); et rum uden (»altid åben«)
    # står på sit gulv, så termostaten kun kalder på varme, når rummet reelt er under sit mål (0.71.2)
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append((call.data["entity_id"], call.data["temperature"])))
    sw = next(x.entity_id for x in ha.states.async_all("switch") if x.entity_id.endswith("_controls_the_thermostats"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    await ha.async_block_till_done(wait_background_tasks=True)
    band = c.setting("comfort_offset")
    assert sorted(calls) == [("climate.e_valgt", 20.0 + band + 0.5), ("climate.entre", 19.0), ("climate.stue", 20.0)]
    assert [(x["rum"], x.get("åben")) for x in c.thermostat_plan(s)] == [("Stue", True), ("Entre", True), ("Rum E", None)]
    # varmepumpen slukker: kun rummet med telestat åbnes for cirkulationen (gulv + »åbnes med«) – de altid åbne står stille
    for eid, v in (("climate.stue", 20.0), ("climate.entre", 19.0), ("climate.e_valgt", 20.0 + band + 0.5)):
        ha.states.async_set(eid, "heat", {"temperature": v, "min_temp": 5.0, "max_temp": 30.0, "target_temp_step": 0.5})
    calls.clear()
    ha.states.async_set("climate.vp", "off", {"temperature": 30})
    await ha.async_block_till_done()
    await c._house_tick()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert calls == [("climate.e_valgt", 20.0 + c.setting("thermostat_open"))]


async def test_reserve_lag_gets_no_extra_command(ha: HomeAssistant) -> None:
    """0.48.0: efter Varmemodels eget skift står den primære som ønsket, mens reserven (producentens sky) først viser det
    nogle minutter senere – den får ingen ekstra kommando i den tid (30/11-2026: et unødigt »tænd« til skyen ca. 2 min. efter
    hver start). Viser reserven stadig det modsatte efter RESERVE_LAG_S, får den kommandoen."""
    from custom_components.varmemodel.const import RESERVE_LAG_S

    h0 = int(time.time() // 3600 * 3600)
    ha.states.async_set("sensor.pris", "1.0", {"timer": _price_items(h0)})
    ha.states.async_set("sensor.ude", "-2.0", {"state_class": "measurement"})
    ha.states.async_set("climate.vp_lokal", "off", {})
    ha.states.async_set("climate.vp_sky", "off", {})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub({**HYD, "onoff_target": "climate.vp_lokal", "onoff_fallback": "climate.vp_sky"}, "source")])
    e.add_to_hass(ha)
    calls: list = []
    ha.services.async_register("climate", "set_hvac_mode", lambda call: calls.append((call.data["entity_id"], call.data["hvac_mode"])))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    sid = next(iter(c.sources))
    s = c.sources[sid]
    c.settings[f"{sid}.hydro_control"] = True
    await c._hydro_apply(s, True, False, [])  # noqa: SLF001
    assert calls == [("climate.vp_lokal", "heat")]
    c._hydro_pending.pop(sid)()  # noqa: SLF001
    ha.states.async_set("climate.vp_lokal", "heat", {})  # Modbus viser tændt med det samme – skyen halter
    calls.clear()
    await c._hydro_apply(s, True, False, [])  # noqa: SLF001 – næste gennemregning
    await c._hydro_apply(s, True, False, [], recheck=True)  # noqa: SLF001 – tjekket efter 3 min.
    assert calls == [] and c.air[f"hydro:{sid}"]["recheck_n"] == 0
    c.air[f"hydro:{sid}"]["last"]["t"] -= RESERVE_LAG_S + 1  # skyen viser stadig slukket efter 10 min.
    await c._hydro_apply(s, True, False, [])  # noqa: SLF001
    assert calls == [("climate.vp_sky", "heat")] and c.air[f"hydro:{sid}"]["flips"] == 1
    c._hydro_pending.pop(sid)()  # noqa: SLF001


async def test_flow_goes_down_no_sooner_than_the_hold_after_a_raise(ha: HomeAssistant) -> None:
    """0.48.0: efter et løft går fremløbsmålet tidligst FLOW_DOWN_HOLD_S efter ned igen (værn og søgning vippede ±1 °C inden
    for få minutter); op går med det samme, og et ned efter et ned venter ikke."""
    from custom_components.varmemodel.const import FLOW_DOWN_HOLD_S

    c, s = await _lv_entry(ha)
    c.flow_mode = lambda _s: "plan"
    calls: list = []
    ha.services.async_register("climate", "set_temperature", lambda call: calls.append(call.data["temperature"]))

    async def apply(flow: float, shows: float) -> None:
        ha.states.async_set("climate.vp_flow", "heat", {"temperature": shows, "min_temp": 20, "max_temp": 45})
        c.commands[s.sid] = {}
        await c._flow_apply(s, [{"flow": flow, "blocked": False}], False)  # noqa: SLF001

    await apply(30.0, 28)
    assert calls == [30.0]
    await apply(28.0, 30)
    assert calls == [30.0]  # lige efter løftet: venter
    await apply(32.0, 30)
    assert calls == [30.0, 32.0]  # op: med det samme
    c.air[f"flow:{s.sid}"]["last"]["t"] -= FLOW_DOWN_HOLD_S + 1
    await apply(30.0, 32)
    assert calls[-1] == 30.0
    await apply(29.0, 30)
    assert calls[-1] == 29.0  # ned efter ned: med det samme


async def test_floor_control_follows_the_plans_hold_hours(ha: HomeAssistant) -> None:
    """0.48.0: på balance og komfort varmer den vandbårne kilde i planens hold-timer, selvom timen er blokeret (gulvet er
    langsomt, så planen begynder, før et rum når grænsen) – og »red_hold« fortæller Rød vagt, at det er tilladt. Aldrig på
    økonomi og aldrig i et kvarter over prisloftet."""
    c, s = await _lv_entry(ha)
    now = time.time()
    cur = {"ts": int(now // 3600 * 3600), "heat_kw": 2.0, "flow": 30.0, "blocked": True, "hold": True}
    await c.async_set_priority("economy")
    assert not c._plan_hold(cur, now) and c._hydro_blocked(s, cur, now)  # noqa: SLF001 – økonomi
    await c.async_set_priority("balance")
    assert c._plan_hold(cur, now) and not c._hydro_blocked(s, cur, now)  # noqa: SLF001
    c.over_cap_q = {int(now // 900 * 900)}
    assert not c._plan_hold(cur, now) and c._hydro_blocked(s, cur, now)  # noqa: SLF001 – kvarteret er over prisloftet
    c.over_cap_q = set()
    await c._control_hydro(s, [cur], now, cur["ts"])  # noqa: SLF001
    assert c.commands[s.sid]["red_hold"] is True and c.commands[s.sid]["on"] is True


async def test_waiting_tells_what_is_missing_and_when(ha: HomeAssistant) -> None:
    """0.48.0 (brugeren 30/11-2026: »hvor længe der forventes at gå, inden alt er i synk«): de tal, der ikke kunne regnes ud
    endnu, og rummenes sol – med det, de mangler, og den natlige kalibrering, hvor de ventes."""
    from custom_components.varmemodel.calibration import Fit

    c, s = await _lv_entry(ha)
    b = 48 * 3600
    now = time.time()
    cur = int(now // b)
    fits = {"wind_effect": Fit(None, 10, note="samler vejrdata – kræver 15 blokke à 48 t",
                               extra={"wait": {"have": 10, "need": 15, "block_hours": 48, "last": [cur * b, int((now - cur * b) // 3600)]}}),
            "heat_loss": Fit(70.0, 21, source="fit")}
    room = Fit(0.5, 120, source="fit", extra={"sun_hours": 545, "room_hours": 1440, "sun_k_per_clear_hour": None})
    w = c._waiting({s.sid: fits}, {"sensor.rum_1": room}, now)  # noqa: SLF001
    wind = next(x for x in w if x["tal"] == "wind_effect")
    end = (cur + 5) * b
    assert wind["har"] == 10 and wind["af"] == 15 and end <= wind["ventes_ts"] < end + 86400
    t = dt_util.as_local(dt_util.utc_from_timestamp(wind["ventes_ts"]))
    assert (t.hour, t.minute) == (3, 17) and wind["ventes"].startswith(t.date().isoformat())
    sun = next(x for x in w if x["tal"] == "sun")
    assert sun["har"] == 38 and sun["rum"] == 1 and now + 176 * 3600 <= sun["ventes_ts"] < now + 176 * 3600 + 86400
    assert all(x["tal"] != "heat_loss" for x in w)


async def test_emergency_heat_is_announced_to_a_guard_outside(ha: HomeAssistant) -> None:
    """0.98.0: efter den længste tid uden varme giver planen nødvarme, også på økonomi. ``red_hold`` på den anbefalede styring
    siger det til en vagt udefra – for begge slags kilder. Luft-luft-kilden sagde det ikke, så vagten slukkede den."""
    h0 = int(time.time() // 3600 * 3600)
    c, s = await _lv_entry(ha)
    await c.async_set_priority("economy")
    cur = {"ts": h0, "heat_kw": 2.0, "flow": 30.0, "blocked": True, "hold": True, "nød": True}
    await c._control_hydro(s, [cur], time.time(), h0)  # noqa: SLF001
    assert not c.commands[s.sid]["on"] and not c.commands[s.sid]["red_hold"]  # ikke en nødtime: økonomi varmer ikke i rød
    c.commands.pop(s.sid)
    c.emergency_h = {h0}
    await c._control_hydro(s, [cur], time.time(), h0)  # noqa: SLF001
    assert c.commands[s.sid]["on"] and c.commands[s.sid]["red_hold"]


async def test_emergency_heat_on_the_air_source_is_announced_too(ha: HomeAssistant, monkeypatch) -> None:
    from custom_components.varmemodel import air_runtime
    from custom_components.varmemodel.planner import Plan, PlanHour

    h0 = int(time.time() // 3600 * 3600)
    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    # rummet er endnu over sit gulv (19,5): det er planens nødvarme på forkant, ikke den målte regel for et koldt rum
    ha.states.async_set("sensor.rum_2", "19.8", {"state_class": "measurement"})
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    hours = [PlanHour(ts=h0 + k * 3600, price=9.0, t_out=0.0, blocked=True) for k in range(6)]

    def plan(hs, rooms, *_a, **_k):  # noqa: ANN001, ANN002, ANN003, ANN202
        p = Plan(hours=[{"ts": h.ts, "heat_kw": 0.5 if h.ts == h0 else 0.0, "el_kw": 0.5, "price": 9.0, "t_out": 0.0, "blocked": True,
                         **({"nød": True} if h.ts == h0 else {})} for h in hs])
        p.rooms = {r.name: [17.0] * len(hs) for r in rooms}
        return p

    monkeypatch.setattr(air_runtime, "make_air_plan", plan)
    await c._air_plan(s, hours, time.time(), h0)  # noqa: SLF001
    assert not c.commands[air]["on"] and not c.commands[air]["red_hold"]
    c.emergency_h = {h0}
    for minute in (2, 40):  # også sidst i timen: reglen om ingen start lige før en blokering gælder ikke midt i en (0.100.0)
        c.commands.pop(air)
        await c._air_plan(s, hours, h0 + 60 * minute, h0)  # noqa: SLF001
        assert c.commands[air]["on"] and c.commands[air]["red_hold"], minute


async def test_yellow_hours_and_the_units_own_ceiling_reach_the_air_plan(ha: HomeAssistant, monkeypatch) -> None:
    """0.100.4: et rum lå 1,0 °C under gulvet i de gule timer, og varmepumpen holdt pause, fordi planen for luft-luft brugte
    tallet for de røde timer. Nu gælder husets eget tal for de dyre timer (0,0) i planen, stigen og pausen – og er evnen
    lært, er loftet ved enheden termostatens."""
    from custom_components.varmemodel import air_runtime
    from custom_components.varmemodel.planner import Plan, PlanHour

    h0 = int(time.time() // 3600 * 3600)
    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    c.settings[f"{air}.air_economy"] = "2.5"
    c.settings[f"{air}.air_ref"] = "Reposen"
    c.settings[f"{air}.air_ref_max"] = "24.0"
    c.rooms["sensor.rum_2"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    c.rooms["sensor.rum_3"] = {"value": 0.4, "r2": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.7, "delayed": 0.0}}, "accuracy_6h_k": 0.3}}
    hours = [PlanHour(ts=h0 + k * 3600, price=2.0, t_out=5.0, zone="y") for k in range(6)]
    seen: dict = {}

    def plan(hs, rooms, *_a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        seen.update(k, rooms={r.name: r for r in rooms})
        p = Plan(hours=[{"ts": h.ts, "heat_kw": 0.4, "el_kw": 0.4, "price": 2.0, "t_out": 5.0, "blocked": False, "dyr": True} for h in hs])
        p.rooms = {r.name: [19.0] * len(hs) for r in rooms}
        return p

    monkeypatch.setattr(air_runtime, "make_air_plan", plan)
    out = await c._air_plan(s, hours, time.time(), h0)  # noqa: SLF001
    assert seen["dear"] == 0.0 and c.air[air]["dyr_dip"] == 0.0
    assert not seen["rooms"]["Reposen"].cap_own  # evnen er ikke lært endnu: planen holder selv loftet
    assert "i gule holdes gulvet" in out["plan"]["reason"]
    c.settings["dear_allowance"] = 0.5
    c.air[air]["evne"] = {"rows": [[h0 - k * 3600, 5.0, 0.36, None] for k in range(1, 60)]}

    async def known(*_a) -> None:  # noqa: ANN002 – historikken er tom i prøven
        return None

    monkeypatch.setattr(c, "_capacity_learn", known)
    out = await c._air_plan(s, hours, time.time(), h0)  # noqa: SLF001
    assert seen["dear"] == 0.5 and c.air[air]["dyr_dip"] == 0.5 and seen["rooms"]["Reposen"].cap_own
    assert "i gule 0.5 °C" in out["plan"]["reason"]


async def test_air_ladder_holds_the_floor_on_economy(ha: HomeAssistant) -> None:
    """0.49.2 (brugeren 30/11-2026: »Imens der må varmes skal gulvet rammes i alle rum«): på økonomi måler stigen rummene mod
    gulvet, mens der må varmes – også når kilden må gå 2,0 °C under gulvet i røde timer. 0.49.0 målte mod gulvet minus 2,0 og
    lod et rum ligge 0,4 °C under gulvet; nu går stigen op."""
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import UP_EVERY
    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    c.settings[f"{air}.air_economy"] = "2.0"
    assert c.economy_for(s) == 2.0
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [19.0] * 6})
    cold = [PlanRoom("Loft", 19.1, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    t = time.time()
    c._air_step(s, "climate.ll", p, cold, True, False, t)  # noqa: SLF001 – start
    c.air[air].update(rung="Mid +-1.5", changed=t)
    c._air_step(s, "climate.ll", p, cold, True, False, t + UP_EVERY)  # noqa: SLF001
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + 2 * UP_EVERY)  # noqa: SLF001
    assert (d["fan_mode"], d["setpoint"]) == ("High", 19.5)  # 0,4 °C under gulvet, mens der må varmes: op (0.49.1: blev på Mid)


async def test_air_rooms_heat_calls_and_normal_use(ha: HomeAssistant) -> None:
    """0.49.0: rummenes varmekald på luft-luft-kilden – så stor en del af kildens driftstid var hvert rum under gulvet +
    båndet – med rummodellens afkøling og vind ved siden af; og gårsdagens el mod planen og det normale for udetemperaturen."""
    from datetime import timedelta as _td
    from unittest.mock import patch

    from homeassistant.core import State

    from custom_components.varmemodel import air_runtime
    from custom_components.varmemodel.calibration import Hour

    c, s, air = await _air_ref_entry(ha)
    end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    t0 = end - _td(hours=4)

    def st(eid: str, v: str, t: Any) -> State:
        x = State(eid, v)
        x.last_changed = x.last_updated = t
        return x

    states = {"climate.ll": [st("climate.ll", "off", t0), st("climate.ll", "heat", t0 + _td(hours=1)), st("climate.ll", "off", t0 + _td(hours=3))],
              # gulvet 19,5 + båndet: under det i den første af de to timers drift
              "sensor.rum_2": [st("sensor.rum_2", "19.2", t0), st("sensor.rum_2", "21.0", t0 + _td(hours=2))]}
    c.rooms["sensor.rum_2"] = {"value": 0.6, "extra": {"wind_k_per_ms": 0.03, "time_constant_h": 33}}
    with patch.object(air_runtime.history, "get_significant_states", lambda *a, **k: states):
        v = c._air_calls_sync(s)  # noqa: SLF001
    assert v["uge"]["rum"] == {"Loft": 50} and v["uge"]["timer"] == 2.0 and "Reposen" not in v["rum_tal"]
    assert v["rum_tal"]["Loft"] == {"afkøling_20k": 0.6, "tidskonstant_timer": 33.0, "vind_pct_pr_ms": 5.0}
    # i går mod planen og det normale: 14 døgn med 0,3 kWh el pr. graddøgn; i går 9 kWh el ved 2 °C (normalt 5,4)
    today = dt_util.now().date()
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    hours = []
    for i in range(1, 16):
        d0 = _dt.combine(today - _td(days=i), _dt.min.time(), loc)
        for hh_ in range(24):
            ts = int((d0 + _td(hours=hh_)).timestamp())
            hours.append(Hour(ts=ts, e=(9.0 if i == 1 else 0.3 * 18) / 24, t_out=2.0))
    yday0 = int(_dt.combine(today - _td(days=1), _dt.min.time(), loc).timestamp())
    c.plan_log[s.sid] = {str(yday0 + k * 3600): {"p": 0.25} for k in range(24)}
    day_of = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
    n = c._el_normal(s, hours, day_of, today)  # noqa: SLF001
    assert n["planlagt"] == 6.0 and n["normalt"] == 5.4 and n["afvigelse_pct"] == 67 and n["normalt_af_døgn"] == 14


async def test_air_ladder_by_data_chooses_powerful_on_a_lower_setpoint(ha: HomeAssistant) -> None:
    """0.50.0 (brugeren 30/11-2026: »modellen må gennemskue om powerful og lavere setpunkt er bedre end højere setpunkt og
    high«): med lært forbrug og virkning på alle trin og blæsernes målte varme i rummet sorteres stigen efter data. High når
    næsten ikke rummet (0,06 °C pr. kWh el), powerful gør (0,7): fra High på 20,5 °C går stigen til powerful på 19,5 °C –
    ikke til High på en højere temperatur – og planens trin er powerful. Mid på de højere temperaturer er fravalgt."""
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import UP_EVERY
    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    attrs = {**LL_ATTRS, "preset_modes": ["none", "powerful"]}
    ha.states.async_set("climate.ll", "off", {**attrs, "current_temperature": 21.0, "temperature": 20, "fan_mode": "Mid"})
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "powerful"
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [19.0] * 6})
    cold = [PlanRoom("Loft", 19.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    t = time.time()
    from custom_components.varmemodel.air_control import stat_update

    c._air_step(s, "climate.ll", p, cold, True, False, t)  # noqa: SLF001
    a = c.air[air]
    # uden målinger: den faste stige – og kortet siger, hvad der mangles
    assert a["view"]["efter_data"] is None and len(a["view"]["trin_liste"]) == 12 and "venter på data" in a["view"]["venter_på_data"]
    ws = {"Mid": (300, 350, 400, 450), "High": (320, 380, 430, 480), "powerful": (600, 620, 650, 700)}
    a["wsp"] = _w_by_level(a["view"]["trin_liste"], {f"{f}|{sp:.1f}": w for f, row in ws.items() for sp, w in zip((19.5, 20.5, 21.5, 22.5), row)})
    a["wsp_n"] = {k: 10 for k in a["wsp"]}
    a["eff"] = {f"{f} +{lv:.1f}": [3.0, 10.0, 10] for f in ws for lv in (-1.5, -0.5, 0.5, 1.5)}

    def stats(days: int) -> dict:
        st: dict = {}
        for fan, x in (("Mid", 0.05), ("High", 0.06), ("powerful", 0.7)):
            for k in range(12):
                st[fan] = stat_update(st.get(fan, {}), "Loft", x * 0.15, 0.15, 1000 + k * days // 12)
        return st

    # målt på ét døgn: ikke et større datagrundlag – den faste stige
    a["room_stats"] = stats(1)
    a.update(rung="High +-0.5", changed=t, on=True)
    c._air_step(s, "climate.ll", p, cold, True, False, t + 1)  # noqa: SLF001
    assert a["view"]["efter_data"] is None and len(a["view"]["trin_liste"]) == 12
    # målt på fire døgn: stigen efter data
    a["room_stats"] = stats(4)
    a.update(rung="High +-0.5", changed=t, on=True)
    d = c._air_step(s, "climate.ll", p, cold, True, False, t + UP_EVERY)  # noqa: SLF001
    v = a["view"]
    # (0.89.0) slukket er også et trin: Mid og High giver rummet under en tiendedel af powerfuls varme pr. kWh el, så de er
    # ikke trin »ned« – de udgår, og det trin, der kørte (High), findes igen som powerful på samme niveau; derfra et trin op
    assert (d["preset"], d["setpoint"]) == ("powerful", 21.5) and a["rung"] == "powerful +0.5"
    assert v["efter_data"]["rum"] == {"Loft": 1.0} and v["efter_data"]["fravalgt"] == 8 and v["efter_data"]["forskel"]["Loft"] > 0.3
    assert v["venter_på_data"] is None and v["rum_pr_blæser"]["powerful"]["Loft"]["døgn"] == 4
    assert [(x["blæser"], x["setpunkt"]) for x in v["trin_liste"]] == [("powerful", 19.5), ("powerful", 20.5), ("powerful", 21.5),
                                                                       ("powerful", 22.5)]
    assert "powerful på 21,5 °C" in v["grund"] and all("varme_c_t" in x for x in v["trin_liste"])
    # Planens el (450 W) svarer til varme, kun powerful giver rummet: planens trin er powerful på laveste temperatur
    p2 = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": 0.45} for _ in range(6)], rooms={"Loft": [19.8] * 6})
    ok = [PlanRoom("Loft", 19.8, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    c._air_step(s, "climate.ll", p2, ok, True, False, t + 2 * UP_EVERY)  # noqa: SLF001
    v = a["view"]
    assert v["trin_liste"][v["mål_trin"]]["blæser"] == "powerful" and v["trin_liste"][v["mål_trin"]]["setpunkt"] == 19.5


async def test_far_room_keeps_powerful_when_the_heat_stays_at_the_unit(ha: HomeAssistant) -> None:
    """0.100.5: rummet ved enheden får mest på High, det fjerne på powerful. Mangler det fjerne rum varme, er powerful på
    stigen, og en start begynder dér – uanset hvad der er lært som starttrin, mens rummet ved enheden bestemte."""
    from dataclasses import replace
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import stat_update
    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    c.settings[f"{air}.air_ref"] = "Reposen"
    attrs = {**LL_ATTRS, "preset_modes": ["none", "powerful"]}
    ha.states.async_set("climate.ll", "off", {**attrs, "current_temperature": 21.0, "temperature": 20, "fan_mode": "High"})
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "powerful"
    c.settings[f"{air}.air_fan_min"] = "Mid"
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 6.0, "el_kw": None} for _ in range(6)],
                        rooms={"Loft": [19.0] * 6, "Reposen": [21.2] * 6})
    unit = PlanRoom("Reposen", 21.2, 20.5, 1.0, 0.0, 0.02, margin=0.3)
    far = PlanRoom("Loft", 19.0, 20.0, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)
    t = time.time()
    c._air_step(s, "climate.ll", p, [unit, far], True, False, t)  # noqa: SLF001
    a = c.air[air]
    lv = [x["niveau"] for x in a["view"]["trin_liste"]]
    watt = {"Mid": 294, "High": 340, "powerful": 380}
    a["wsp"] = _w_by_level(a["view"]["trin_liste"], {f"{x['blæser']}|{x['setpunkt']:.1f}": watt[x["blæser"]] for x in a["view"]["trin_liste"]})
    a["wsp_n"] = {k: 10 for k in a["wsp"]}
    a["eff"] = {f"{f} +{x:.1f}": [3.0, 10.0, 10] for f in watt for x in lv}
    st: dict = {}
    for fan, at_unit, away, kwh in (("Mid", 0.05, 0.0625, 0.075), ("High", 0.112, 0.0525, 0.085), ("powerful", 0.048, 0.075, 0.095)):
        for k in range(48):
            st[fan] = stat_update(st.get(fan, {}), "Reposen", at_unit, kwh, 1000 + k // 12)
            st[fan] = stat_update(st[fan], "Loft", away + 0.01 * (1, -1)[k % 2], kwh + 0.05 * (1, -1, -1, 1)[k % 4], 1000 + k // 12)
    a["room_stats"] = st
    a["start"] = {"5": "Mid +0.0"}  # det, der kørte sidst ved den udetemperatur – ikke det, der når rummet
    a.update(on=False)
    a.pop("rung", None)
    d = c._air_step(s, "climate.ll", p, [unit, far], True, False, t + 7200)  # noqa: SLF001 – en start
    v = a["view"]
    # Mid giver rummet mest pr. kWh el og bliver på stigen; High giver mindst for mere el og udgår – starten er powerful
    assert v["efter_data"]["rum"] == {"Loft": 1.0} and {x["blæser"] for x in v["trin_liste"]} == {"Mid", "powerful"}
    assert d["preset"] == "powerful" and "den når bedst ud til Loft" in v["grund"]
    f = v["rum_pr_blæser"]
    assert f["powerful"]["Loft"]["grader_pr_time"] == pytest.approx(0.30, abs=0.01)
    assert f["High"]["Loft"]["grader_pr_time"] == pytest.approx(0.21, abs=0.01)
    assert f["High"]["Reposen"]["grader_pr_time"] > 2 * f["powerful"]["Reposen"]["grader_pr_time"]
    assert v["luftstrøm"]["Loft"]["bedst"] == "powerful" and v["luftstrøm"]["Loft"]["sikker"] and "Reposen" not in v["luftstrøm"]
    # trinnenes el er næsten ens (målt i et hus: 346, 360 og 356 W): powerful bliver øverst, for den når rummet bedst (0.100.6)
    w0 = dict(a["wsp"])
    near = {"Mid": 346, "High": 360, "powerful": 356}
    a["wsp"] = {k: near[k.split("|")[0]] for k in w0}
    a.update(rung="powerful +0.0", changed=t + 7200, on=True)
    d = c._air_step(s, "climate.ll", p, [unit, far], True, False, t + 9000)  # noqa: SLF001
    assert d["preset"] == "powerful" and a["view"]["trin_liste"][-1]["blæser"] == "powerful"
    a["wsp"] = w0
    # kun rummet ved enheden mangler varme: dér er High bedst, og stigen må gerne vælge den
    warm = [replace(unit, t_now=20.2), replace(far, t_now=20.6)]
    a.update(rung="powerful +0.0", changed=t + 7200, on=True)
    c._air_step(s, "climate.ll", p, warm, True, False, t + 14400)  # noqa: SLF001
    assert a["view"]["efter_data"]["rum"] == {"Reposen": 1.0}


async def test_air_ladder_by_data_with_ventilation_rooms(ha: HomeAssistant) -> None:
    """0.69.0: stigen efter data sammen med ventilationens rum. Mangler luften ved enheden varme for at kunne forsyne et
    ventilationsrum, vejer rummet ved enheden med i valget af trin – med trinnets egen virkning, for blæsernes varme læres kun i
    rum med gulv. Står rummet ved enheden alene for behovet, er der ingen fakta at vælge på: den faste stige, uden at kortet
    venter på data, der aldrig kommer."""
    from dataclasses import replace
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import stat_update
    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    c.settings[f"{air}.air_priority"] = "economy"
    attrs = {**LL_ATTRS, "preset_modes": ["none", "powerful"]}
    ha.states.async_set("climate.ll", "off", {**attrs, "current_temperature": 21.0, "temperature": 20, "fan_mode": "Mid"})
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "powerful"
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)],
                        rooms={"Loft": [19.0] * 6, "Reposen": [20.2] * 6, "Stue": [19.0] * 6})
    unit = PlanRoom("Reposen", 20.2, -99.0, 1.0, 0.0, 0.02, margin=0.3)
    vent = PlanRoom("Loft", 19.0, 19.5, 0.1, 0.0, 0.02, margin=0.3, t_max=22.5, via="Reposen")
    direct = PlanRoom("Stue", 19.3, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)
    t = time.time()
    c._air_step(s, "climate.ll", p, [vent, unit], True, False, t)  # noqa: SLF001
    a = c.air[air]
    ws = {"Mid": (300, 350, 400, 450), "High": (320, 380, 430, 480), "powerful": (600, 620, 650, 700)}
    a["wsp"] = _w_by_level(a["view"]["trin_liste"], {f"{f}|{sp:.1f}": w for f, row in ws.items() for sp, w in zip((19.5, 20.5, 21.5, 22.5), row)})
    a["wsp_n"] = {k: 10 for k in a["wsp"]}
    a["eff"] = {f"{f} +{lv:.1f}": [3.0, 10.0, 10] for f in ws for lv in (-1.5, -0.5, 0.5, 1.5)}
    st: dict = {}
    for fan, x in (("Mid", 0.05), ("High", 0.06), ("powerful", 0.7)):
        for k in range(12):
            for room in ("Loft", "Stue"):
                st[fan] = stat_update(st.get(fan, {}), room, x * 0.15, 0.15, 1000 + k * 4 // 12)
    a["room_stats"] = st
    # kun rummet ved enheden mangler varme (0,3 °C for at kunne forsyne værelset): ingen fakta dér → den faste stige
    a.update(rung="High +-0.5", changed=t, on=True)
    c._air_step(s, "climate.ll", p, [vent, unit], True, False, t + 1900)  # noqa: SLF001
    v = a["view"]
    assert v["efter_data"] is None and v["venter_på_data"] is None and len(v["trin_liste"]) == 12
    assert "Reposen er 0,3 °C for kold til at forsyne Loft (gulv + 1 °C)" in v["grund"] and "et trin op" in v["grund"]
    assert v["margen"] == {"Loft": -0.5} and v["ved_enheden"] == {"Loft": {"rum": "Reposen", "margen": -0.3, "kræver": 20.5}}
    # et rum, varmepumpen selv når, mangler også varme: stigen efter data – og det vælger blæseren (0.100.5: rummet ved enheden
    # får sin varme alligevel, og på lav blæser bliver den dér)
    a.update(rung="High +-0.5", changed=t + 1900, on=True)
    d = c._air_step(s, "climate.ll", p, [vent, unit, direct], True, False, t + 3800)  # noqa: SLF001
    v = a["view"]
    assert v["efter_data"]["rum"] == {"Stue": 1.0}
    assert d["preset"] == "powerful" and "for kold til at forsyne Loft" in v["grund"] and "til Stue" in v["grund"]
    assert set(v["luftstrøm"]) == {"Stue"}  # værelset bag ventilationen vælger ikke blæseren
    # er der varmt nok ved enheden, vejer kun det rum, varmepumpen selv når – og værelset er ventilationens opgave
    a.update(rung="High +-0.5", changed=t + 3800, on=True)
    c._air_step(s, "climate.ll", p, [vent, replace(unit, t_now=21.2), direct], True, False, t + 5700)  # noqa: SLF001
    v = a["view"]
    assert v["efter_data"]["rum"] == {"Stue": 1.0} and "Stue er 0,2 °C under gulvet" in v["grund"]
    assert "Loft mangler varme, men der er varmt nok ved enheden (21,2 °C): ventilationens opgave" in v["grund"]


async def test_air_ladder_learns_power_per_fan_and_setpoint_also_right_after_a_start(ha: HomeAssistant) -> None:
    """0.52.0 (brugeren 30/11-2026: »Ret fejl og find en løsning der er datadrevet«): forbruget læres pr. blæser og setpunkt
    – det, varmepumpen faktisk står på – når indstillingen har holdt et kvarter, også den første time efter en start (før
    blev de trin, stigen bruger lige efter rød, aldrig lært). Først med W_MIN_N målinger bruges tallet; indtil da siger
    stigen, hvilke trin der mangler."""
    from types import SimpleNamespace

    from custom_components.varmemodel.air_control import W_MIN_N
    from custom_components.varmemodel.planner import PlanRoom

    c, s, air = await _air_ref_entry(ha)
    attrs = {**LL_ATTRS, "preset_modes": ["none", "powerful"]}
    c.settings[f"{air}.air_fan_day"] = c.settings[f"{air}.air_fan_night"] = "powerful"
    p = SimpleNamespace(hours=[{"blocked": False, "t_out": 2.0, "el_kw": None} for _ in range(6)], rooms={"Loft": [19.0] * 6})
    cold = [PlanRoom("Loft", 19.0, 19.5, 0.7, 0.0, 0.02, margin=0.3, t_max=22.5)]
    t = time.time()
    # varmepumpen er lige startet på powerful 20,5 °C (stigens næstlaveste) – den første time efter starten
    ha.states.async_set("climate.ll", "heat", {**attrs, "current_temperature": 21.0, "temperature": 20.5, "fan_mode": "High",
                                               "preset_mode": "powerful"})
    a = c.air.setdefault(air, {})
    for k in range(6):
        c._air_step(s, "climate.ll", p, cold, True, False, t + k * 900, 650.0 + 10 * k)  # noqa: SLF001
        # stigen skifter ikke selv indstilling i testen: den, varmepumpen står på, er den, der måles
        ha.states.async_set("climate.ll", "heat", {**attrs, "current_temperature": 21.0, "temperature": 20.5, "fan_mode": "High",
                                                   "preset_mode": "powerful"})
    # første måling: efter 15 min. på indstillingen + et kvarters måling; så hvert kvarter – også i den første time
    wk = next(iter(_w_by_level(a["view"]["trin_liste"], {"powerful|20.5": 0})))  # (0.89.1) nøglen: blæser og niveau
    assert a["wsp_n"][wk] == 4 and a["wsp_n"][f"{wk}@0"] == 4
    assert 660 <= a["wsp"][wk] <= 700 and a["run_since"] == t
    lst = {(x["blæser"], x["setpunkt"]): x for x in a["view"]["trin_liste"]}
    assert lst[("powerful", 20.5)]["w_kilde"] == "trin" and lst[("powerful", 20.5)]["w_målinger"] >= W_MIN_N
    # de andre trin er ikke målt: intet lånes, og stigen siger, hvad der mangler
    assert lst[("High", 20.5)]["w"] is None and lst[("High", 20.5)]["w_kilde"] is None
    wait = a["view"]["venter_på_data"] or ""
    assert "venter på data" in wait or ("forbruget er ikke målt på" in wait and "powerful 20,5" not in wait)


async def test_varmemodel_stands_alone_heat_from_flow_hot_water_flow_and_heat_price(ha: HomeAssistant) -> None:
    """0.53.0 (brugeren 30/11-2026: »selve varmemodellen skal kunne stå af sig selv, kun tilføjet data og entities«): varmen af
    flow × ΔT, fremløbet ved varmt vand og over tanken og varmeprisen regner Varmemodel selv – uden husets skabeloner."""
    for e, v in (("sensor.flow", "15.6"), ("sensor.frem", "33.0"), ("sensor.tank", "38.0")):
        ha.states.async_set(e, v, {"unit_of_measurement": "L/min" if e == "sensor.flow" else "°C"})
    ha.states.async_set("binary_sensor.pumpe", "on")
    ha.states.async_set("binary_sensor.vv", "off")
    c, s = await _lv_entry(ha, extra_source={"flow_rate": "sensor.flow", "pump_running": "binary_sensor.pumpe", "flow_temp": "sensor.frem",
                                             "dhw": "binary_sensor.vv", "dhw_temp": "sensor.tank"})

    def val(suffix: str):
        return next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith(suffix))

    # 15,6 L/min × (33,0 − 21,5) K × 4,186 / 60 = 12,52 kW varme
    assert float(val("heat_output").state) == round(15.6 / 60 * 4.186 * 11.5, 2)
    ha.states.async_set("binary_sensor.pumpe", "off")
    await ha.async_block_till_done()
    assert float(val("heat_output").state) == 0.0  # pumpen står: ingen varme
    # tælleren: venstre sum, højst 5 min. pr. skridt (et hul tæller ikke som drift)
    st = c.air[f"heatflow:{s.sid}"]
    st.update(t=1000.0, kw=6.0, total=10.0)
    c.heat_tick(s, now=1000.0 + 600)
    assert abs(c.heat_flow_state(s)["total"] - (10.0 + 6.0 * 300 / 3600)) < 1e-6
    # varmt vand: fremløbet og fremløbet over tanken under kørslen – og de sidste tal bagefter
    ha.states.async_set("binary_sensor.vv", "on")
    await ha.async_block_till_done()
    ha.states.async_set("sensor.frem", "47.5", {"unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    assert float(val("flow_at_hot_water").state) == 47.5 and float(val("flow_above_tank").state) == 9.5
    ha.states.async_set("binary_sensor.vv", "off")
    await ha.async_block_till_done()
    ha.states.async_set("sensor.frem", "30.0", {"unit_of_measurement": "°C"})
    await ha.async_block_till_done()
    a = val("flow_at_hot_water").attributes
    assert float(val("flow_at_hot_water").state) == 47.5 and a["højeste"] == 47.5 and a["slut"] and not a["i_gang"]
    assert val("flow_above_tank").attributes["unit_of_measurement"] == "K"
    # varmeprisen: timens elpris ÷ planens COP for timen (også timer uden varme – ved den laveste effekt)
    await c.async_replan()
    await ha.async_block_till_done()
    hp = val("heat_price")
    rows = hp.attributes["timer"]
    assert rows and all(abs(r["varme"] - r["el"] / r["cop"]) < 0.002 for r in rows) and float(hp.state) == rows[0]["varme"]
    assert all(h.get("cop_ref") for h in c.plans[s.sid]["hours"])


async def test_history_view_survives_a_restart_and_the_last_hot_water_run_is_read_from_history(ha: HomeAssistant) -> None:
    """0.53.1 (brugeren 30/11-2026: »Nu mangler telestater oversigten« – lige efter en genstart): de sidst regnede historiktal
    gemmes og vises straks ved næste start, og »Fremløb ved varmt vand« får den seneste kørsel fra historikken."""
    from unittest.mock import patch

    ha.states.async_set("sensor.frem", "30.0")
    ha.states.async_set("binary_sensor.vv", "off")
    c, s = await _lv_entry(ha, extra_source={"flow_temp": "sensor.frem", "dhw": "binary_sensor.vv"})
    c.history_view = {s.sid: {"åben": {"døgn": [{"dag": "2026-11-30", "rum": {"Stue": 98}}]}}}
    c.air["history_view"] = c.history_view
    data = c._data()  # noqa: SLF001
    assert data["air"]["history_view"][s.sid]["åben"]["døgn"][0]["rum"]["Stue"] == 98
    run = {"start": "2026-11-30T06:00:00+01:00", "slut": "2026-11-30T06:40:00+01:00", "højeste": 47.5, "flow": 46.0, "tank": 38.0,
           "over": 8.0, "fremløb_ved_slut": 46.0, "tank_ved_slut": 38.0, "on": False, "fra_historik": True}
    with patch.object(type(c), "_dhw_flow_backfill_sync", return_value=run):
        await c.async_dhw_flow_backfill()
    st = c.dhw_flow_state(s)
    assert st["flow"] == 46.0 and st["over"] == 8.0 and st["slut"].startswith("2026-11-30T06:40")
    # en kørsel, Varmemodel selv har set, overskrives ikke af historikken
    c.air[f"dhwflow:{s.sid}"]["slut"] = "2026-11-30T21:00:00+01:00"
    with patch.object(type(c), "_dhw_flow_backfill_sync", return_value={**run, "flow": 1.0}):
        await c.async_dhw_flow_backfill()
    assert c.dhw_flow_state(s)["flow"] == 46.0


def test_airing_advice_and_humidity() -> None:
    """Udluftningsrådet (0.53.0) – samme regler som husets skabelon: fugtigt inde og tørrere ude → luft ud; i rød vent, når et
    rum er tæt på gulvet; lige luftet → luftet; fugtigt ude → hjælper ikke; ellers ok."""
    from custom_components.varmemodel.derived import abs_humidity, airing_advice, flow_lpm

    assert abs(abs_humidity(20.0, 50.0) - 8.63) < 0.05 and abs(abs_humidity(0.0, 100.0) - 4.85) < 0.05
    assert flow_lpm(60.0, "L/h") == 1.0 and flow_lpm(0.9, "m³/h") == 15.0 and flow_lpm(15.6, None) == 15.6
    assert airing_advice(None, 3.0, 999, False, 1.0) == "ukendt"
    assert airing_advice(72, 2.5, 999, False, 1.0) == "luft_ud"
    assert airing_advice(72, 2.5, 30, False, 1.0) == "luftet"
    assert airing_advice(68, 3.5, 999, True, 0.3) == "vent" and airing_advice(68, 3.5, 999, True, 1.0) == "luft_ud"
    assert airing_advice(68, 1.0, 999, False, 1.0) == "fugtig_ude" and airing_advice(55, 4.0, 999, False, 1.0) == "ok"


async def test_air_defrosts_today_and_airing_sensor(ha: HomeAssistant) -> None:
    """Luft-luft-enhedens afrimninger i dag af effekten, og udluftningsrådet som sensor, når rummene har fugtfølere (0.53.0)."""
    from homeassistant.config_entries import ConfigSubentry

    c, s, air = await _air_ref_entry(ha)
    now = time.time()
    midnight = dt_util.start_of_local_day().timestamp()
    noon = midnight + 12 * 3600  # midt på dagen: lige efter midnat ville »for to timer siden« være i går
    c.air.setdefault(air, {})["defrost"] = {"n": 3, "list": [[midnight - 3600, midnight - 3500, 110], [noon - 7200, noon - 7080, 105],
                                                            [noon - 600, noon - 480, 104]]}
    src = c.sources[air]
    d = c.air_defrosts_today(src, noon)
    assert d["n"] == 2 and len(d["tider"]) == 2  # kun dem siden midnat
    # udluftningsrådet: rum med fugtføler, udeluften fra vejrudsigten
    ha.states.async_set("weather.hjem", "cloudy", {"temperature": 2.0, "humidity": 80})
    ha.config_entries.async_update_entry(c.entry, data={**c.entry.data, "weather": "weather.hjem"})
    for i, (t, h) in enumerate(((21.0, 72.0), (20.5, 60.0), (21.5, 58.0))):
        ha.states.async_set(f"sensor.rum_f{i}", str(t), {"state_class": "measurement"})
        ha.states.async_set(f"sensor.fugt_{i}", str(h), {"device_class": "humidity"})
        ha.config_entries.async_add_subentry(c.entry, ConfigSubentry(data={"name": f"Rum {i}", "temperature": f"sensor.rum_f{i}",
                                                                           "humidity": f"sensor.fugt_{i}", "in_plan": False},
                                                                     subentry_type="room", title=f"Rum {i}", unique_id=None))
    await ha.async_block_till_done()
    c = next(iter(ha.config_entries.async_entries("varmemodel"))).runtime_data
    c.airing_tick(now)
    st = c.air["airing"]
    assert st["rum"] == "Rum 0" and st["rh"] == 72 and st["raad"] == "luft_ud" and "Luft ud" in st["tekst"] and st["rum_med_fugt"] == 3


async def test_pipe_sensors_hold_dropouts_and_give_the_differences(ha: HomeAssistant) -> None:
    """Rørfølerne, som Varmemodel læser dem (0.51.0): et kort udfald og en urimelig værdi (85 °C) holdes med den sidst
    gyldige, og ΔT og blandingerne regnes af de holdte værdier – så kort og grafer ikke behøver egne skabeloner."""
    for e, v in (("sensor.a", "34.0"), ("sensor.fordeler_ind", "30.0"), ("sensor.fordeler_retur", "26.5"), ("sensor.d", "27.0")):
        ha.states.async_set(e, v)
    await _lv_entry(ha, extra_source={"loop_supply_temp": "sensor.fordeler_ind", "loop_return_temp": "sensor.fordeler_retur",
                                      "pipe_hp_out": "sensor.a", "pipe_hp_in": "sensor.d"})

    def val(suffix: str):
        return next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith(suffix))

    assert float(val("pipe_heat_pump_out").state) == 34.0 and float(val("pipe_heat_pump_in").state) == 27.0
    assert float(val("manifold_delta_t").state) == 3.5 and float(val("heat_pump_delta_t").state) == 7.0
    assert float(val("supply_mixing").state) == 4.0 and float(val("return_mixing").state) == 0.5
    assert val("manifold_delta_t").attributes["unit_of_measurement"] == "K"
    ha.states.async_set("sensor.fordeler_ind", "unavailable")
    await ha.async_block_till_done()
    x = val("pipe_manifold_in")
    assert float(x.state) == 30.0 and x.attributes["holdt"] is True
    ha.states.async_set("sensor.fordeler_ind", "85.0")  # en DS18B20, der fejler
    await ha.async_block_till_done()
    assert float(val("pipe_manifold_in").state) == 30.0
    ha.states.async_set("sensor.fordeler_ind", "31.0")
    await ha.async_block_till_done()
    assert float(val("pipe_manifold_in").state) == 31.0 and float(val("manifold_delta_t").state) == 4.5
    assert val("pipe_manifold_in").attributes["holdt"] is False


async def test_hot_water_electricity_counts_the_heat_pump_during_hot_water_and_the_heater(ha: HomeAssistant) -> None:
    """Varmt vands el som tællere (0.51.0): elmålerens stigning tæller kun, mens varmt vand er on (fra det skift, hvor den
    gik on), og elpatronens el lægges til – »Elpatron el« er elpatronen alene og nulstilles ikke ved midnat."""
    ha.states.async_set("sensor.vp_el", "100.0", {"unit_of_measurement": "kWh"})
    ha.states.async_set("binary_sensor.vv", "off")
    ha.states.async_set("binary_sensor.elp", "off")
    c, s = await _lv_entry(ha, extra_source={"dhw": "binary_sensor.vv", "dhw_heater": "binary_sensor.elp"})

    async def put(e: str, v: str) -> None:
        ha.states.async_set(e, v, {"unit_of_measurement": "kWh"} if e == "sensor.vp_el" else None)
        await ha.async_block_till_done()

    def val(suffix: str) -> float:
        return float(next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith(suffix)).state)

    await put("sensor.vp_el", "100.5")  # rumvarme: tæller ikke
    await put("binary_sensor.vv", "on")
    await put("sensor.vp_el", "101.2")  # varmt vand: +0,7
    await put("binary_sensor.vv", "off")
    await put("sensor.vp_el", "101.5")  # rumvarme igen: tæller ikke
    assert abs(val("hot_water_electricity") - 0.7) < 1e-6
    # Elpatronen en time på »Elpatronens effekt«
    t0 = time.time()
    c._dhw_heater_tick(s, t0, True)  # noqa: SLF001
    c._dhw_heater_tick(s, t0 + 3600, False)  # noqa: SLF001
    kw = c.setting("dhw_heater_kw")
    assert abs(c.dhw_energy(s)["heater"] - kw) < 1e-3
    await put("sensor.vp_el", "101.6")  # skriver tilstanden igen (rumvarme: tæller ikke)
    assert abs(val("hot_water_electricity") - (0.7 + kw)) < 1e-3


async def test_three_cops_side_by_side_heat_pump_central_and_meter(ha: HomeAssistant) -> None:
    """0.59.0 (brugeren 2/12-2026: »en cop målt fra lg, fra varmecentralen og fra energimåleren, så kan de stå side om side«):
    samme elmåler, tre slags varme – hver over de minutter, den var kendt."""
    for e, v in (("sensor.flow", "17.0"), ("sensor.frem", "24.0"), ("sensor.roer_ud", "36.0"), ("sensor.roer_ind", "33.0")):
        ha.states.async_set(e, v, {"unit_of_measurement": "L/min" if e == "sensor.flow" else "°C"})
    ha.states.async_set("binary_sensor.pumpe", "on")
    ha.states.async_set("binary_sensor.vv", "off")
    ha.states.async_set("sensor.el_tal", "100.0", {"unit_of_measurement": "kWh"})
    c, s = await _lv_entry(ha, extra_source={"flow_rate": "sensor.flow", "pump_running": "binary_sensor.pumpe", "flow_temp": "sensor.frem",
                                             "dhw": "binary_sensor.vv", "electricity_energy": "sensor.el_tal",
                                             "pipe_hp_out": "sensor.roer_ud", "pipe_hp_in": "sensor.roer_ind",
                                             "loop_meter_flow": "sensor.m_flow", "loop_meter_power": "sensor.m_kw"})
    ha.states.async_set("sensor.m_flow", "unavailable")  # måleren tavs
    # midt på dagen: døgnet nulstilles ved midnat, så en prøve, der begynder kl. 23:40–24:00, ville miste sine første minutter
    t = dt_util.start_of_local_day().timestamp() + 12 * 3600
    c.air.pop(f"copcmp4:{s.sid}", None)
    c.cop_compare_tick(s, now=t)
    ha.states.async_set("sensor.el_tal", "100.3", {"unit_of_measurement": "kWh"})
    c.cop_compare_tick(s, now=t + 600)
    d = c.cop_compare(s)["i_dag"]
    lg, ce = 17 / 60 * 4.186 * 2.5 * 300 / 3600, 17 / 60 * 4.186 * 3.0 * 300 / 3600  # højst 5 min pr. skridt
    assert abs(d["lg"]["kwh_varme"] - round(lg, 2)) < 0.011 and abs(d["central"]["kwh_varme"] - round(ce, 2)) < 0.011
    assert d["lg"]["kwh_el"] == d["central"]["kwh_el"] == 0.3 and d["måler"]["minutter"] == 0 and d["måler"]["cop"] is None
    # varmt vand: de minutter tæller ikke
    ha.states.async_set("binary_sensor.vv", "on")
    c.cop_compare_tick(s, now=t + 900)
    ha.states.async_set("sensor.el_tal", "101.3", {"unit_of_measurement": "kWh"})
    c.cop_compare_tick(s, now=t + 1200)
    assert c.cop_compare(s)["i_dag"]["lg"]["kwh_el"] == 0.3
    # energimåleren sender: dens effekt tæller i dens egne minutter
    ha.states.async_set("binary_sensor.vv", "off")
    ha.states.async_set("sensor.m_flow", "1.02", {"unit_of_measurement": "m³/h"})
    ha.states.async_set("sensor.m_kw", "6.0", {"unit_of_measurement": "kW"})
    c._started = time.time() - 600  # noqa: SLF001 – telegrammet kom efter starten
    assert c.meter_kw_now(s) == 6.0
    # 0.58.1: et tal, der blot er sat igen ved en genstart, er ikke en ny måling
    c._started = time.time()  # noqa: SLF001
    assert c.meter_kw_now(s) is None
    # 0.59.1: tiden for det sidste rigtige telegram huskes – efter en genstart står den, ikke genstartens tid
    c._started = time.time() - 600  # noqa: SLF001
    m = c.loop_meter(s)
    assert not m["gammel"] and c.air[f"meter_t:{s.sid}"] == m["t"]
    c.air[f"meter_t:{s.sid}"] = m["t"] - 7 * 3600
    c._started = time.time()  # noqa: SLF001
    m2 = c.loop_meter(s)
    assert m2["gammel"] and m2["t"] == m["t"] - 7 * 3600
    assert c.cop_compare(s)["måler_gammel"] is True and c.cop_compare(s)["måler_sidst"]


async def test_cop_compare_counts_no_heat_while_compressor_stands(ha: HomeAssistant) -> None:
    """0.59.2 (2/12-2026): i en rød pause stod rørfølerne ved stillestående vand (ud 24,5 / ind 31) og flowet viste 5,0 –
    det blev talt som −2 kW varme i timevis. Står kompressoren (og ingen afrimning), laves der ingen varme."""
    for e, v in (("sensor.flow", "5.0"), ("sensor.frem", "24.0"), ("sensor.roer_ud", "24.5"), ("sensor.roer_ind", "31.0")):
        ha.states.async_set(e, v, {"unit_of_measurement": "L/min" if e == "sensor.flow" else "°C"})
    ha.states.async_set("binary_sensor.komp", "off")
    ha.states.async_set("binary_sensor.afrim", "off")
    ha.states.async_set("sensor.el_tal", "100.0", {"unit_of_measurement": "kWh"})
    c, s = await _lv_entry(ha, extra_source={"flow_rate": "sensor.flow", "flow_temp": "sensor.frem", "electricity_energy": "sensor.el_tal",
                                             "pipe_hp_out": "sensor.roer_ud", "pipe_hp_in": "sensor.roer_ind",
                                             "compressor": "binary_sensor.komp", "defrost": "binary_sensor.afrim"})
    t = dt_util.start_of_local_day().timestamp() + 12 * 3600  # midt på dagen: døgnet nulstilles ved midnat
    c.air.pop(f"copcmp4:{s.sid}", None)
    c.cop_compare_tick(s, now=t)
    ha.states.async_set("sensor.el_tal", "100.01", {"unit_of_measurement": "kWh"})
    c.cop_compare_tick(s, now=t + 300)
    d = c.cop_compare(s)
    assert d["nu_kw"]["central"] == 0.0 and d["nu_kw"]["lg"] == 0.0
    # afrimning: varmen tages fra vandet – den tæller (negativ)
    ha.states.async_set("binary_sensor.afrim", "on")
    c.cop_compare_tick(s, now=t + 330)
    assert c.cop_compare(s)["nu_kw"]["central"] < 0


async def test_pipe_heat_is_collected_used_for_learning_and_breaks_are_flagged(ha: HomeAssistant) -> None:
    """0.62.0: varmen time for time regnes af rørfølerne (flow × rør ud − rør ind, mens kompressoren kører) og af LG's egne
    følere for de samme minutter. Læringen bruger rørenes varme; en dag, hvor forholdet LG ÷ rør springer, bruges ikke, og der
    kommer én besked. LG's egen varmemåler (heat_energy) røres ikke."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics

    ha.states.async_set("binary_sensor.kompressor", "on")
    ha.states.async_set("sensor.flow", "15.0", {"unit_of_measurement": "L/min", "state_class": "measurement"})
    ha.states.async_set("sensor.ror_ud", "35.0", {"unit_of_measurement": "°C", "state_class": "measurement"})
    ha.states.async_set("sensor.ror_ind", "30.0", {"unit_of_measurement": "°C", "state_class": "measurement"})
    ha.states.async_set("sensor.vp_ud", "33.0", {"unit_of_measurement": "°C", "state_class": "measurement"})
    ha.states.async_set("sensor.vp_ind", "30.0", {"unit_of_measurement": "°C", "state_class": "measurement"})
    await async_wait_recording_done(ha)
    hyd = {**HYD, "flow_rate": "sensor.flow", "pipe_hp_out": "sensor.ror_ud", "pipe_hp_in": "sensor.ror_ind",
           "flow_temp": "sensor.vp_ud", "return_temp": "sensor.vp_ind"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    h0 = int(time.time() // 3600 * 3600)
    _, per = c._collect_sync(h0 - 3600, h0 + 3 * 3600)
    nxt = per[s.sid][h0 + 3600]
    assert abs(nxt["qp"] - 15 / 60 * 4.186 * 5) < 0.01 and abs(nxt["ql"] - 15 / 60 * 4.186 * 3) < 0.01
    # Læringen: timen med rørenes varme bruger den (og varmt vand trækkes ikke fra igen)
    end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    t1 = end - timedelta(hours=30)
    meta = {"source": "recorder", "statistic_id": "sensor.ude", "unit_of_measurement": "°C", "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC, "name": None, "unit_class": "temperature"}
    async_import_statistics(ha, meta, [{"start": t1 + timedelta(hours=i), "mean": 4.0, "min": 4.0, "max": 4.0} for i in range(3)])
    await async_wait_recording_done(ha)
    k1 = str(int(t1.timestamp()))
    s.collected[k1] = {"comp": 60.0, "dhw": 30.0, "qp": 4.0, "ql": 2.4}
    hs = {h.ts: h for h in (await ha.async_add_executor_job(c._hours_sync))[s.sid]}
    h1 = hs[int(t1.timestamp())]
    assert h1.q == 4.0 and h1.q_src == "rør" and c._source_input(s, h1) == 4.0
    # Tjekket dag for dag: fem rolige dage, så et spring (LG viser 60 % af rørene) → brud og én besked
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt
    base = (dt_util.now() - timedelta(days=7)).replace(hour=12, minute=0, second=0, microsecond=0)
    for i, ratio in enumerate([1.0, 0.98, 1.02, 0.99, 1.0, 0.6]):
        ts = int(_dt.combine((base + timedelta(days=i)).date(), _dt.min.time(), loc).timestamp()) + 12 * 3600
        s.collected[str(ts)] = {"qp": 10.0, "ql": 10.0 * ratio}
    c._heat_check()
    bad = [d for d, v in s.heat_days.items() if not v["ok"]]
    assert len(bad) == 1 and s.heat_days[bad[0]]["vp_rør"] == 0.6
    assert (c.air.get("varsel") or {}).get("drift", {}).get(f"varmemaaling:{s.sid}")
    # en brud-dag bruges ikke til læring
    bad_ts = next(int(k) for k, v in s.collected.items() if v.get("ql") == 6.0)
    async_import_statistics(ha, meta, [{"start": dt_util.utc_from_timestamp(bad_ts), "mean": 4.0, "min": 4.0, "max": 4.0}])
    await async_wait_recording_done(ha)
    hs = {h.ts: h for h in (await ha.async_add_executor_job(c._hours_sync))[s.sid]}
    assert hs[bad_ts].q is None


async def test_heat_unit_puts_the_cop_model_in_the_unit_of_the_hours(ha: HomeAssistant) -> None:
    """0.71.0 – én varmeenhed: timernes varme er rørfølernes, COP-modellen er lært af varmemåleren. Forholdet mellem de to
    læres af de fælles timer uden varmt vand; planens COP-model ganges med det (effektleddet står pr. kW i planens enhed),
    timer med kun varmemålerens varme omregnes, rimens faktor bruges ikke (rørfølerne måler også under afrimningen), og tallet
    har sin egen føler. For få fælles timer eller to målinger, der er for uenige, giver intet tal – det godkendte beholdes."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics

    c, s = await _lv_entry(ha, extra_source={"flow_rate": "sensor.flow", "pipe_hp_out": "sensor.ror_ud", "pipe_hp_in": "sensor.ror_ind",
                                             "flow_temp": "sensor.frem"})
    assert c._pipes(s) and c.heat_factor(s) == 1.0  # noqa: SLF001 – intet lært endnu
    end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    t0 = end - timedelta(hours=40)
    ts = lambda i: int((t0 + timedelta(hours=i)).timestamp())  # noqa: E731
    heat = {"source": "recorder", "statistic_id": "sensor.vp_varme", "unit_of_measurement": "kWh", "has_sum": True,
            "mean_type": StatisticMeanType.NONE, "name": None, "unit_class": "energy"}
    async_import_statistics(ha, heat, [{"start": t0 + timedelta(hours=i), "sum": 0.9 * (i + 1), "state": 0.9 * (i + 1)} for i in range(40)])
    ude = {"source": "recorder", "statistic_id": "sensor.ude", "unit_of_measurement": "°C", "has_sum": False,
           "mean_type": StatisticMeanType.ARITHMETIC, "name": None, "unit_class": "temperature"}
    async_import_statistics(ha, ude, [{"start": t0 + timedelta(hours=i), "mean": 4.0, "min": 4.0, "max": 4.0} for i in range(40)])
    await async_wait_recording_done(ha)
    # rørfølerne: 1,0 kWh varme i timen mod varmemålerens 0,9 – de to første timer kender kun måleren, og én har varmt vand
    for i in range(2, 40):
        s.collected[str(ts(i))] = {"comp": 60.0, "dhw": 30.0 if i == 5 else 0.0, "qp": 1.0, "ql": 0.93}
    hs = {h.ts: h for h in (await ha.async_add_executor_job(c._hours_sync))[s.sid]}  # noqa: SLF001
    f = s.heat_unit
    assert f.value == round(1.0 / 0.9, 4) and f.n == 37 and f.extra["kwh_rør"] == 37.0 and f.source == "fit"
    assert hs[ts(10)].q == 1.0 and hs[ts(10)].q_src == "rør"
    assert hs[ts(1)].q_src is None and abs(hs[ts(1)].q - 0.9 * f.value) < 1e-6  # kun måleren: i rørfølernes enhed
    now = time.time()
    c._accept(s, "heat_unit", f, now)  # noqa: SLF001
    assert abs(c.heat_factor(s) - 1.1111) < 1e-4 and s.accepted["heat_unit"]["guard"] == "ny"
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_{s.sid}_heat_unit"))
    assert st is not None
    # planens COP-model: a, b og fremløbsleddet ganges med forholdet. En ældre model uden kurve: effektleddet holdes ved 4 kW
    s.accepted["cop_steady"] = {"value": 3.0, "extra": {"a": 4.5, "b": 0.15, "c": -0.07, "d": -0.05, "d_se_per_run": 0.01}}
    await c.async_replan()
    await ha.async_block_till_done()
    m1 = c.plan_inputs[s.sid][1]
    assert [round(x, 4) for x in m1.cop] == [round((4.5 - 0.05 * 4.0) * 1.1111, 4), round(0.15 * 1.1111, 4), round(-0.07 * 1.1111, 4), 0.0]
    assert m1.cop_curve == ()
    # med kurve (0.76.0): knækkenes tillæg ganges også med forholdet
    kn = [{"el": 0.5, "d": -0.4}, {"el": 1.0, "d": 0.2}, {"el": 2.0, "d": -0.2}]
    s.accepted["cop_steady"] = {"value": 3.0, "extra": {"a": 4.5, "b": 0.15, "c": -0.07, "d": 0.0, "knots": kn}}
    await c.async_replan()
    await ha.async_block_till_done()
    m2 = c.plan_inputs[s.sid][1]
    assert [round(x, 4) for x in m2.cop] == [round(4.5 * 1.1111, 4), round(0.15 * 1.1111, 4), round(-0.07 * 1.1111, 4), 0.0]
    assert [(x, round(v, 4)) for x, v in m2.cop_curve] == [(0.5, round(-0.4 * 1.1111, 4)), (1.0, round(0.2 * 1.1111, 4)), (2.0, round(-0.2 * 1.1111, 4))]
    # … og er modellen lært i planens egen enhed (rørfølernes varme portion for portion), bruges den, som den er
    s.accepted["cop_plan"] = {"value": 3.3, "n": 900, "extra": {"a": 6.1, "b": 0.15, "c": -0.1, "d": 0.0, "knots": kn, "ude_ref": 2.4}}
    await c.async_replan()
    await ha.async_block_till_done()
    m3 = c.plan_inputs[s.sid][1]
    assert m3.cop == (6.1, 0.15, -0.1, 0.0) and m3.cop_curve == ((0.5, -0.4), (1.0, 0.2), (2.0, -0.2))
    att = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_{s.sid}_cop_steady")).attributes
    assert att["planens_model"]["value"] == 3.3 and len(att["planens_model"]["knots"]) == 3 and len(att["knots"]) == 3
    del s.accepted["cop_plan"]
    # Modellen skifter form: den nye gælder straks – den gamles tal kan ikke blandes med den (ingen ±10 %-grænse)
    s.accepted["cop_steady"] = {"value": 2.1, "extra": {"a": 4.5, "b": 0.15, "c": -0.07, "d": 0.15}, "fitted_at": now - 86400}
    c._accept(s, "cop_steady", Fit(2.6, 800, source="fit", extra={"a": 5.2, "b": 0.14, "c": -0.07, "d": 0.0, "knots": kn}), now)  # noqa: SLF001
    assert s.accepted["cop_steady"]["value"] == 2.6 and s.accepted["cop_steady"]["guard"] == "ny" and s.accepted["cop_steady"]["extra"]["knots"] == kn
    # … derefter gælder grænsen igen (kurve mod kurve)
    c._accept(s, "cop_steady", Fit(3.3, 800, source="fit", extra={"a": 6.0, "b": 0.14, "c": -0.07, "d": 0.0, "knots": kn[:2]}), now + 86400)  # noqa: SLF001
    assert s.accepted["cop_steady"]["value"] < 3.0 and s.accepted["cop_steady"]["guard"].startswith("begrænset") and s.accepted["cop_steady"]["extra"]["a"] == 5.2
    s.accepted["cop_steady"] = {"value": 3.0, "extra": {"a": 4.5, "b": 0.15, "c": -0.07, "d": 0.0}}
    # rimens faktor: rørfølerne måler også under afrimningen – planen lægger ikke rimens pris oven i
    s.accepted["defrost"] = {"value": 0.5, "extra": {"per_kwh": [{"t_out": -1.0, "per_kwh": 0.25, "kwh": 80.0}, {"t_out": 8.0, "per_kwh": 0.0, "kwh": 80.0}],
                                                     "per_kwh_all": 0.125}}
    s.ice = {"defrost": {"q": 0.3}}
    assert c._frost_points(s) == []  # noqa: SLF001
    # for få fælles timer: intet nyt tal, det godkendte står
    keep = dict(s.collected)
    s.collected = {k: v for k, v in keep.items() if int(k) >= ts(37)}
    await ha.async_add_executor_job(c._hours_sync)  # noqa: SLF001
    assert s.heat_unit.value is None and "for få timer" in s.heat_unit.note
    c._accept(s, "heat_unit", s.heat_unit, now + 86400)  # noqa: SLF001
    assert abs(c.heat_factor(s) - 1.1111) < 1e-4
    # de to målinger er for uenige: en af målekæderne er forkert – tallet bruges ikke
    s.collected = {k: {**v, "qp": 2.0} for k, v in keep.items()}
    hs = {h.ts: h for h in (await ha.async_add_executor_job(c._hours_sync))[s.sid]}  # noqa: SLF001
    assert s.heat_unit.value is None and "uenige" in s.heat_unit.note and s.heat_unit.extra["forhold"] == round(2.0 / 0.9, 3)
    assert abs(hs[ts(1)].q - 0.9 * 1.1111) < 1e-3  # timen med kun måleren bruger det godkendte tal
    # en dag med brud i varmemålingen: dagens portioner tæller ikke i COP-modellen
    loc_day = lambda t: dt_util.as_local(dt_util.utc_from_timestamp(t)).date().isoformat()  # noqa: E731
    s.slots = {str(ts(3)): [0.3, 0.1, 4.0, 30.0, 20.0], str(ts(3) - 3 * 86400): [0.3, 0.2, 4.0, 30.0, 20.0]}
    assert len(c._good_slots(s)) == 2  # noqa: SLF001
    s.heat_days = {loc_day(ts(3) - 3 * 86400): {"ok": False}, loc_day(ts(3)): {"ok": True}}
    assert [x.ts for x in c._good_slots(s)] == [ts(3)]  # noqa: SLF001


async def test_heat_unit_is_only_for_sources_with_pipe_sensors(ha: HomeAssistant) -> None:
    """Uden rørfølere er timernes varme varmemålerens, som COP-modellen: intet forhold, ingen føler, og rimens faktor som før."""
    c, s = await _lv_entry(ha)
    assert not c._pipes(s) and c.heat_factor(s) == 1.0  # noqa: SLF001
    s.accepted["heat_unit"] = {"value": 1.2}  # et gammelt tal fra en tid med rørfølere gælder ikke uden dem
    assert c.heat_factor(s) == 1.0
    assert er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_{s.sid}_heat_unit") is None
    await ha.async_add_executor_job(c._hours_sync)  # noqa: SLF001
    assert s.heat_unit is None


async def test_pump_test_switch_runs_the_loop_pump_for_an_hour(ha: HomeAssistant) -> None:
    """0.62.1: »Test gulvkredsens pumpe« tænder pumpen nu, uanset planen (varmepumpen slukket, ingen cirkulation), og slår
    sig selv fra efter en time – så slukkes pumpen igen, også når Varmemodel ikke styrer varmepumpen."""
    calls: list = []
    ha.services.async_register("input_boolean", "turn_on", lambda call: calls.append(("on", call.data["entity_id"])))
    ha.services.async_register("input_boolean", "turn_off", lambda call: calls.append(("off", call.data["entity_id"])))
    ha.states.async_set("binary_sensor.kompressor", "off")
    ha.states.async_set("input_boolean.pumpe", "off")
    hyd = {**HYD, "loop_pump_switch": "input_boolean.pumpe"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    ha.states.async_set("binary_sensor.kompressor", "off")  # stoppet for længe siden: ingen efterløb
    await c._pump_apply(s, time.time() + 3600)
    assert calls == []  # intet at fordele, og Varmemodel styrer ikke: pumpen røres ikke
    sw = next(x.entity_id for x in er.async_entries_for_config_entry(er.async_get(ha), e.entry_id)
              if x.domain == "switch" and x.unique_id.endswith("loop_pump_test"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    await ha.async_block_till_done()
    assert ("on", "input_boolean.pumpe") in calls and c.pump_state(s)["hvorfor"] == "test (knap)"
    assert ha.states.get(sw).state == "on" and ha.states.get(sw).attributes.get("until")
    # en time senere: testen er slut, og pumpen slukkes (selv om Varmemodel ikke styrer varmepumpen)
    ha.states.async_set("input_boolean.pumpe", "on")
    calls.clear()
    c.settings[f"{s.sid}.loop_pump_test_since"] -= 3601
    await c._pump_apply(s, time.time() + 3600)  # (kompressoren stoppede for længe siden: intet efterløb)
    assert calls == [("off", "input_boolean.pumpe")] and not c.flag("loop_pump_test", s)


async def test_meter_heat_counted_from_volume_between_telegrams(ha: HomeAssistant) -> None:
    """0.64.0: med varmemålerens volumentæller tælles varmen af litrene mellem to telegrammer × ΔT (snit) – ikke af
    øjebliksbilledet – og el for samme tidsrum. Energitælleren vises som døgnets kontrol. Intervaller med varmt vand tæller
    ikke i COP'en, men i kontrollen."""
    for e, v, u in (("sensor.m_vol", "1.000", "m³"), ("sensor.m_dt", "4.0", "K"), ("sensor.m_kwh", "500", "kWh"),
                    ("sensor.m_flow", "1.0", "m³/h"), ("sensor.el_tal", "100.0", "kWh")):
        ha.states.async_set(e, v, {"unit_of_measurement": u})
    ha.states.async_set("binary_sensor.vv", "off")
    c, s = await _lv_entry(ha, extra_source={"electricity_energy": "sensor.el_tal", "loop_meter_flow": "sensor.m_flow",
                                             "loop_meter_volume": "sensor.m_vol", "loop_meter_energy": "sensor.m_kwh",
                                             "loop_meter_dt": "sensor.m_dt", "dhw": "binary_sensor.vv"})
    c._started = time.time() - 600
    c.air.pop(f"copcmp4:{s.sid}", None)
    t = dt_util.start_of_local_day().timestamp() + 12 * 3600  # midt på dagen: døgnet nulstilles ved midnat
    c.cop_compare_tick(s, now=t)
    ha.states.async_set("sensor.m_vol", "1.060", {"unit_of_measurement": "m³"})
    ha.states.async_set("sensor.el_tal", "100.3", {"unit_of_measurement": "kWh"})
    c.cop_compare_tick(s, now=t + 60)
    st = c.air[f"copcmp4:{s.sid}"]
    assert abs(st["måler"]["q"] - 60 * 4.186 * 4.0 / 3600) < 1e-3 and abs(st["måler"]["e"] - 0.3) < 1e-6
    # varmt vand i intervallet: ikke i COP'en, men i kontrollen
    ha.states.async_set("binary_sensor.vv", "on")
    c.cop_compare_tick(s, now=t + 90)
    ha.states.async_set("binary_sensor.vv", "off")
    ha.states.async_set("sensor.m_vol", "1.120", {"unit_of_measurement": "m³"})
    ha.states.async_set("sensor.m_kwh", "501", {"unit_of_measurement": "kWh"})
    c.cop_compare_tick(s, now=t + 120)
    assert abs(st["måler"]["q"] - 60 * 4.186 * 4.0 / 3600) < 1e-3
    assert abs(st["q_alle"] - 2 * 60 * 4.186 * 4.0 / 3600) < 1e-3
    d = c.cop_compare(s)
    assert d["i_dag"]["tæller"] == {"kwh_varme": 1.0, "talt": round(st["q_alle"], 2)}


async def test_pump_off_test_stops_the_loop_pump_while_the_heat_pump_runs(ha: HomeAssistant) -> None:
    """0.65.0: »Sluk gulvkredsens pumpe (test)« slukker pumpen, også mens kompressoren kører og varmepumpen har flow;
    »Test« og »Sluk« udelukker hinanden; efter en time tænder flow-reglen pumpen igen."""
    calls: list = []
    ha.services.async_register("input_boolean", "turn_on", lambda call: calls.append(("on", call.data["entity_id"])))
    ha.services.async_register("input_boolean", "turn_off", lambda call: calls.append(("off", call.data["entity_id"])))
    ha.states.async_set("binary_sensor.kompressor", "on")
    ha.states.async_set("input_boolean.pumpe", "on")
    hyd = {**HYD, "loop_pump_switch": "input_boolean.pumpe"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    sw_off = next(x.entity_id for x in er.async_entries_for_config_entry(er.async_get(ha), e.entry_id)
                  if x.domain == "switch" and x.unique_id.endswith("loop_pump_off_test"))
    sw_on = next(x.entity_id for x in er.async_entries_for_config_entry(er.async_get(ha), e.entry_id)
                 if x.domain == "switch" and x.unique_id.endswith("loop_pump_test"))
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw_on}, blocking=True)
    await ha.services.async_call("switch", "turn_on", {"entity_id": sw_off}, blocking=True)
    await ha.async_block_till_done()
    assert not c.flag("loop_pump_test", s) and c.flag("loop_pump_off_test", s)
    assert ("off", "input_boolean.pumpe") in calls and c.pump_state(s)["hvorfor"] == "slukket (test)"
    # en time senere: testen er slut, kompressoren kører → pumpen tændes igen
    ha.states.async_set("input_boolean.pumpe", "off")
    calls.clear()
    c.settings[f"{s.sid}.loop_pump_off_test_since"] -= 3601
    await c._pump_apply(s, time.time())
    assert calls == [("on", "input_boolean.pumpe")] and not c.flag("loop_pump_off_test", s)


async def test_loop_pump_is_not_restarted_by_its_own_flow(ha: HomeAssistant) -> None:
    """0.100.4: vandet løber videre i nogle sekunder, efter gulvkredsens pumpe slukkes, og varmepumpens flowmåler viser det.
    Det flow er pumpens eget og må ikke tænde den igen. Er der stadig flow bagefter, kører varmepumpens egen pumpe, og så
    tændes gulvkredsens straks."""
    lmin = {"unit_of_measurement": "L/min"}
    calls: list = []
    ha.services.async_register("input_boolean", "turn_on", lambda call: calls.append("on"))
    ha.services.async_register("input_boolean", "turn_off", lambda call: calls.append("off"))
    t = time.time()
    ha.states.async_set("binary_sensor.kompressor", "off", timestamp=t - 7200)
    ha.states.async_set("input_boolean.pumpe", "on", timestamp=t - 1800)
    ha.states.async_set("sensor.vp_flow", "9.8", lmin, timestamp=t - 8)
    hyd = {**HYD, "loop_pump_switch": "input_boolean.pumpe", "flow_rate": "sensor.vp_flow"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(hyd, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    c.settings[f"{s.sid}.hydro_control"] = True
    await c._pump_apply(s)
    assert calls == ["off"]  # intet at fordele: Varmemodel slukker den
    calls.clear()
    t = time.time()
    ha.states.async_set("input_boolean.pumpe", "off", timestamp=t)
    ha.states.async_set("sensor.vp_flow", "7.6", lmin, timestamp=t + 3)  # vandet løber endnu
    await ha.async_block_till_done()
    assert calls == []
    ha.states.async_set("sensor.vp_flow", "9.9", lmin, timestamp=t + 13)  # stadig flow: varmepumpens egen pumpe kører
    await ha.async_block_till_done()
    assert calls == ["on"] and c.pump_state(s)["hvorfor"] == "flow i varmepumpen"
    # en måler, der kun melder ændringer: tallet fra lige efter stoppet står stadig et minut senere og gælder så
    calls.clear()
    ha.states.async_set("input_boolean.pumpe", "on", timestamp=t + 14)
    ha.states.async_set("input_boolean.pumpe", "off", timestamp=t + 100)
    ha.states.async_set("sensor.vp_flow", "15.4", lmin, timestamp=t + 103)
    await ha.async_block_till_done()
    assert calls == []
    await c._pump_apply(s, t + 170)
    assert calls == ["on"]


async def test_air_heat_per_kwh_by_outdoor_temperature_from_calibration_to_plan(ha: HomeAssistant) -> None:
    """Luft-luft (0.71.0): kalibreringen giver kilden sit tal for varme pr. kWh el efter udetemperaturen (ét rum kan ikke flytte
    standardtallet ret meget), rummets model regnes med det og gemmes som en ny model, planen bruger det time for time og
    siger, hvilken af sine to måder den valgte, tallet står som kildens sensor – og planens input kan genkøres uden navne."""
    import json
    import math
    import random

    from homeassistant.config_entries import ConfigSubentry

    from custom_components.varmemodel.calibration import Hour, out_factor
    from custom_components.varmemodel.const import OUT_GAIN_PRIOR, OUT_GAIN_RANGE
    from custom_components.varmemodel.diagnostics import async_get_config_entry_diagnostics
    from custom_components.varmemodel.planner import air_plan_from_dump

    now = time.time()
    h0 = int(now // 3600 * 3600)
    loc = dt_util.get_default_time_zone()
    from datetime import datetime as _dt

    items = [{"t": _dt.fromtimestamp(h0 + k * 3600, loc).strftime("%Y-%m-%dT%H"), "el": 1.0 + 0.1 * (k % 4)} for k in range(24)]
    ha.states.async_set("sensor.pris", "1.0", {"timer": items})
    ha.states.async_set("sensor.ude", "2.0", {"state_class": "measurement"})
    ha.states.async_set("sensor.rum_2", "19.0", {"state_class": "measurement"})
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data={**HOUSE, "price_entity": "sensor.pris"},
                        subentries_data=[_sub(HYD, "source"), _sub(AIR, "source")])
    e.add_to_hass(ha)
    air = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "air_air")
    hyd = next(sid for sid, x in e.subentries.items() if x.data.get("source_type") == "hydronic")
    ha.config_entries.async_add_subentry(e, ConfigSubentry(data={"name": "Loft", "temperature": "sensor.rum_2", "heat_source": air,
                                                                 "minimum": 19.5, "maximum": 22.5}, subentry_type="room", title="Loft", unique_id=None))
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = c.sources[air]
    # 45 døgns timer: rummet får 0,5 °C pr. kWh el ved 4 °C ude og 3 % mere pr. grad varmere
    rnd = random.Random(7)
    t, hrs_air, hrs_hyd, room_t = 20.5, [], [], {}
    for i in range(24 * 45):
        ts = h0 - (24 * 45 - i) * 3600
        t_out = 4 + 7 * math.sin(i / 55) + 2 * math.sin(i / 7)
        el = 0.0 if 16 <= i % 24 < 20 else 0.35 + 0.25 * math.sin(i / 9) + (0.5 if i % 24 in (2, 3, 13) else 0.0)
        t = t + 0.5 * el * out_factor(0.03, 4.0, t_out) + 0.03 * (t_out - t) + 0.25 + rnd.gauss(0, 0.02)
        hrs_air.append(Hour(ts=ts, e=el, t_out=t_out))
        hrs_hyd.append(Hour(ts=ts, t_out=t_out))
        room_t[ts] = {"sensor.rum_2": t}
    by_source = {hyd: hrs_hyd, air: hrs_air}

    def fake_hours():
        c._room_t = room_t  # noqa: SLF001
        return by_source

    c._hours_sync = fake_hours  # noqa: SLF001
    c._recent_sync = lambda _s, _a, _b: ({}, {})  # noqa: SLF001
    c.rooms["sensor.rum_2"] = {"v": 5, "value": 0.6, "extra": {"sources": {"Luft-luft": {"now": 0.5, "delayed": 0.0, "run": 0.0}}}}
    await c.async_calibrate()
    await ha.async_block_till_done()
    a = s.accepted["out_gain"]
    ref = a["extra"]["reference_ude"]
    el_ref = sum(h.e * h.t_out for h in hrs_air) / sum(h.e for h in hrs_air)
    assert abs(ref - el_ref) < 0.01
    assert OUT_GAIN_RANGE[0] < a["value"] / 100 <= OUT_GAIN_RANGE[1] and a["guard"] == "ny" and a["source"] == "fit"
    assert a["extra"]["rum"]["Loft"]["usikkerhed"] > 0 and 0 < a["extra"]["målingernes_vægt_pct"] < 60
    # ét rum trækker tallet fra standardtallet mod sit eget skøn – men ikke forbi det
    own = a["extra"]["rum"]["Loft"]["pct_pr_grad"]
    assert min(100 * OUT_GAIN_PRIOR, own) - 0.05 <= a["value"] <= max(100 * OUT_GAIN_PRIOR, own) + 0.05
    # Rummets model er regnet med tallet – og taget i brug som en ny model (ingen ±10 %-grænse mod den gamle uden faktor)
    rm = c.rooms["sensor.rum_2"]
    src = rm["extra"]["sources"]["Luft-luft"]
    assert src["out_gain"] == round(a["value"] / 100, 4) and src["out_ref"] == ref and "ny model" in rm["guard"]
    # … og næste nat er den en almindelig model igen (samme opbygning)
    await c.async_calibrate()
    assert "ny model" not in c.rooms["sensor.rum_2"]["guard"] and c.rooms["sensor.rum_2"]["extra"]["sources"]["Luft-luft"]["out_gain"] == src["out_gain"]
    # Sensoren
    st = ha.states.get(er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{c.entry.entry_id}_{air}_out_gain"))
    assert st is not None and float(st.state) == a["value"] and st.attributes["unit_of_measurement"] == "%"
    assert st.attributes["reference_ude"] == ref and st.attributes["standardtal_pct_pr_grad"] == 2.5
    # Planen: faktoren time for time (2 °C ude i alle timer her) og valget af måde
    await c.async_replan()
    await ha.async_block_till_done()
    p = c.plans[air]
    f = round(out_factor(src["out_gain"], ref, 2.0), 2)
    assert p["el_kwh"] > 0 and all(x["ude_faktor"] == f for x in p["hours"]) and f < 1.0
    assert p["metode"]["valg"] in ("billigst", "behov") and {"billigst", "behov", "spar", "grund"} <= set(p["metode"])
    plan_now = next(x for x in ha.states.async_all("sensor") if x.entity_id.endswith("plan_now") and "luft_luft" in x.entity_id)
    assert plan_now.attributes["metode"]["valg"] == p["metode"]["valg"] and plan_now.attributes["plan"][0]["ude_faktor"] == f
    # Diagnostikken: luft-luft-planens input uden navne – og den kan genkøres
    d = json.loads(json.dumps(await async_get_config_entry_diagnostics(ha, e)))
    pi = next(v["plan_input"] for v in d["sources"].values() if v["type"] == "air_air")
    assert "Loft" not in json.dumps(pi) and pi["rooms"][0]["name"] == "rum_1" and pi["rooms"][0]["out_gain"] == src["out_gain"]
    again = air_plan_from_dump(pi)
    assert [x["el_kw"] for x in again.hours] == [x["el_kw"] for x in p["hours"]]


async def test_warmest_at_the_unit_sets_the_highest_setpoint(ha: HomeAssistant) -> None:
    """0.82.0 (brugeren 8/12-2026: en valgliste for, hvor varmt der må blive ved enheden, så varmen kan nå de andre rum):
    valget står i rummets egne grader, og stigens højeste setpunkt regnes ud af det – valget minus den lærte dybde, rundet
    ned til hele trin. Uden valg, eller uden lært dybde, gælder »Højeste setpunkt«."""
    c, s, air = await _air_ref_entry(ha)
    sel = next(x for x in ha.states.async_all("select") if "luft_luft" in x.entity_id and x.entity_id.endswith("warmest_at_the_unit"))
    assert sel.state == "setpoint" and sel.attributes["options"][:2] == ["setpoint", "16.0"]
    attrs = ha.states.get("climate.ll").attributes
    c.settings[f"{air}.air_sp_top"] = "21.0"
    assert c._air_top(s, attrs) == 21.0  # noqa: SLF001
    c.settings[f"{air}.air_ref_max"] = "24.0"
    assert c._air_top(s, attrs, run=True) == 21.0  # dybden er ikke lært endnu  # noqa: SLF001
    c.air.setdefault(air, {})["cyc"] = {"v": 1, "ref": None, "t": time.time(), "stop": {"Mid": [[1, 1.6], [2, 1.5]], "High": [[3, 1.7]]}, "fald": {}}
    depth = c._air_depth(c.air[air])[0]  # noqa: SLF001
    # 0.82.1: stigen klatrer stadig højst til »Højeste setpunkt«; kun det, varmepumpen holdes i gang med, følger valget
    assert c._air_top(s, attrs) == 21.0  # noqa: SLF001
    top = c._air_top(s, attrs, run=True)  # noqa: SLF001
    assert depth is not None and top == math.floor((24.0 - depth + 0.1) * 2 + 1e-9) / 2 and top + depth - 0.1 <= 24.0 + 1e-9 and top > 21.0
    c.settings[f"{air}.air_ref_max"] = "setpoint"
    assert c._air_top(s, attrs, run=True) == 21.0  # noqa: SLF001


async def test_control_values_are_collected_per_hour(ha: HomeAssistant) -> None:
    """Styringens tal time for time (0.84.0): luft-luft-enhedens minutter tændt, setpunkt og blæser, ventilationens minutter
    og hastighed, og den vandbårne varmepumpes fremløbsmål – Home Assistant gemmer selv kun tilstandene i 10–14 døgn."""
    ha.states.async_set("climate.loft", "heat", {"temperature": 21.5, "fan_mode": "High"})
    ha.states.async_set("switch.kanal", "on")
    ha.states.async_set("number.kanal_fart", "7")
    ha.states.async_set("number.maal", "33")
    await async_wait_recording_done(ha)
    air = {**AIR, "climate": "climate.loft", "assist_fan": "switch.kanal", "assist_fan_speed": "number.kanal_fart"}
    hyd = {**HYD, "flow_target": "number.maal"}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(hyd, "source"), _sub(air, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    h0 = time.time() // 3600 * 3600
    _, per = c._collect_sync(h0 - 3600, h0 + 3 * 3600)  # timen efter "nu" er helt dækket
    nxt = int(h0 + 3600)
    by = {c.sources[sid].name: rows[nxt]["c"] for sid, rows in per.items()}
    assert by["Luft-luft"] == {"on": 60.0, "sp": 21.5, "fan": {"High": 60.0}, "von": 60.0, "vsp": 7.0, "v": 2}
    assert by["Luft-vand"] == {"tg": 33.0, "v": 2}


async def test_old_hours_move_to_the_archive_and_come_back(ha: HomeAssistant, hass_storage) -> None:
    """Arkivet (0.84.0): opsamlede timer og portioner slettes aldrig. De ældre end det daglige lagers døgn skrives i en fil
    for sig ved kalibreringen og læses ind igen ved start; det daglige lager holder kun de nyere (plus et overlap)."""
    from custom_components.varmemodel.const import ARCHIVE_OVERLAP_DAYS, COLLECT_KEEP_DAYS

    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=HOUSE, subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    now = int(time.time() // 3600 * 3600)
    old, mid, new = (str(now - d * 86400) for d in (COLLECT_KEEP_DAYS + ARCHIVE_OVERLAP_DAYS + 30, COLLECT_KEEP_DAYS + 1, 5))
    for k in (old, mid, new):
        c.collected[k] = {"ws": 3.0}
        s.collected[k] = {"comp": 60.0}
        s.slots[k] = [1.0, 0.3, 4.0, 32.0, 5, None, None]
    await c.async_save_archive()
    await c._save()
    await ha.async_block_till_done()
    arch = hass_storage[f"{DOMAIN}.{e.entry_id}.arkiv"]["data"]
    main = hass_storage[f"{DOMAIN}.{e.entry_id}"]["data"]
    # arkivet: alt ældre end lagerets døgn; lageret: alt nyere – og overlappet ligger begge steder
    assert set(arch["collected"]) >= {old, mid} and new not in arch["collected"]
    assert old not in main["collected"] and {mid, new} <= set(main["collected"])
    assert old in arch["sources"][s.sid]["collected"] and old in arch["sources"][s.sid]["slots"]
    assert old not in main["sources"][s.sid]["collected"] and old not in main["sources"][s.sid]["slots"]
    assert old in c.collected and old in s.slots  # i hukommelsen er alt med
    # efter en genstart er de gamle timer tilbage
    assert await ha.config_entries.async_reload(e.entry_id)
    await ha.async_block_till_done()
    c2 = e.runtime_data
    s2 = next(iter(c2.sources.values()))
    assert c2.collected[old] == {"ws": 3.0} and s2.collected[old] == {"comp": 60.0} and s2.slots[old][0] == 1.0


async def test_supplementary_outdoor_sensors_fill_older_hours(ha: HomeAssistant) -> None:
    """Supplerende udefølere (0.85.0): timer fra før husets udeføler får en ældre følers temperatur plus middelforskellen i
    de fælles timer – og den føler, der følger udeføleren bedst, bruges først."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics

    end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)

    def meta(eid: str) -> dict:
        return {"source": "recorder", "statistic_id": eid, "unit_of_measurement": "°C", "has_sum": False,
                "mean_type": StatisticMeanType.ARITHMETIC, "name": None, "unit_class": "temperature"}

    def rows(first: int, last: int, f) -> list[dict]:
        return [{"start": end - timedelta(hours=i), "mean": f(i), "min": f(i), "max": f(i)} for i in range(first, last, -1)]

    true = lambda i: 5.0 + (i % 24) / 6  # noqa: E731
    async_import_statistics(ha, meta("sensor.ude"), rows(200, 0, true))  # husets udeføler: de seneste 200 timer
    async_import_statistics(ha, meta("sensor.ude_a"), rows(400, 0, lambda i: true(i) - 0.5))  # følger den præcist, 0,5 under
    async_import_statistics(ha, meta("sensor.ude_b"), rows(400, 0, lambda i: true(i) - 1.0 + (0.8 if i % 2 else -0.8)))  # støjer
    async_import_statistics(ha, meta("sensor.ude_c"), rows(400, 250, lambda i: 9.0))  # ingen fælles timer: bruges ikke
    await async_wait_recording_done(ha)
    house = {**HOUSE, "outdoor_temp_backup": ["sensor.ude_b", "sensor.ude_a", "sensor.ude_c"]}
    e = MockConfigEntry(domain=DOMAIN, title="Hus", version=2, data=house, subentries_data=[_sub(HYD, "source")])
    e.add_to_hass(ha)
    assert await ha.config_entries.async_setup(e.entry_id)
    await ha.async_block_till_done()
    c = e.runtime_data
    s = next(iter(c.sources.values()))
    hs = {h.ts: h for h in (await ha.async_add_executor_job(c._hours_sync))[s.sid]}  # noqa: SLF001
    new, old = int((end - timedelta(hours=100)).timestamp()), int((end - timedelta(hours=300)).timestamp())
    assert hs[new].t_out == true(100)  # udeføleren selv, når den har timen
    assert abs(hs[old].t_out - true(300)) < 1e-6  # ældre: føler A + 0,5
    b = c.outdoor_backup
    assert b["sensor.ude_a"]["forskel"] == 0.5 and b["sensor.ude_a"]["spredning"] == 0.0 and b["sensor.ude_a"]["timer_brugt"] == 200
    assert b["sensor.ude_b"]["forskel"] == 1.0 and b["sensor.ude_b"]["spredning"] == 0.8 and b["sensor.ude_b"]["timer_brugt"] == 0
    assert "note" in b["sensor.ude_c"] and b["sensor.ude_c"]["fælles_timer"] == 0


async def test_ventilation_only_moves_heat_the_unit_room_can_spare(ha: HomeAssistant) -> None:
    """0.95.0 (brugeren 13/12-2026: »kun køre, hvis den gør en forskel, og i princippet så lidt som muligt«): uden varme til
    enheden (blokeret) flytter ventilationen ikke varme fra et rum ved enheden, der selv er under sit gulv – og på højeste
    hastighed kører den kun, når den målt giver det kolde rum mindst AIR_VENT_MIN_GAIN °C/t."""
    from types import SimpleNamespace

    c, s, air = await _air_ref_entry(ha, unit={"minimum": 21.5})
    c.settings[f"{air}.air_ref"] = "Reposen"
    assert c._air_ref(s)[1] == "Reposen"  # noqa: SLF001
    c.settings[f"{air}.air_vent_rooms"], c.settings[f"{air}.air_vent_day"] = "Loft", "4"
    room = [SimpleNamespace(name="Loft", t_now=19.0, t_min=19.5)]
    now = time.time()
    # blokeret, rummet ved enheden (21,0) under sit gulv (21,5): intet at flytte
    v = c._vent_decide(s, {}, room, {}, True, False, False, 21.0, now)  # noqa: SLF001
    assert not v["til"] and "under sit gulv" in v["grund"]
    # ikke blokeret og varmepumpen på: varmen kommer – den kører
    ha.states.async_set("climate.ll", "heat", {**LL_ATTRS, "current_temperature": 21.0, "temperature": 21})
    assert c._vent_decide(s, {}, room, {}, False, False, False, 21.0, now)["til"]  # noqa: SLF001
    # jeg fryser: altid
    assert c._vent_decide(s, {}, room, {}, True, True, False, 21.0, now)["til"]  # noqa: SLF001
    # over sit gulv: den må flytte det, der er til overs
    assert c._vent_decide(s, {}, room, {}, True, False, False, 22.0, now)["til"]  # noqa: SLF001
    # målt næsten uden virkning på højeste hastighed: gør ingen forskel – fra
    fit = {"rum": {"Loft": {"k": 0.002, "se_k": 0.0005, "l": 0.0, "n": 400, "n_til": 200}}}
    v = c._vent_decide(s, {"vent_fit": fit}, room, {}, False, False, False, 22.0, now, 2.0)  # noqa: SLF001
    assert not v["til"] and "gør ingen forskel" in v["grund"], v

"""Sensorer: huset (status), hver varmekilde (kalibrerede tal) og hvert rum (afkøling, varme, varmekilder)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import VarmemodelConfigEntry
from .changes import text as change_text
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change

from .const import (
    CONF_DHW,
    CONF_DHW_HEATER,
    CONF_ELECTRICITY,
    CONF_PIPE_HP_IN,
    CONF_PIPE_HP_OUT,
    CONF_BLOCK_ENTITY,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW_TEMP,
    CONF_HEAT,
    CONF_LOOP_RETURN,
    CONF_LOOP_SUPPLY,
    CONF_PRICE_ENTITY,
    CONF_EL_POWER,
    CONF_FLOW,
    CONF_FLOW_RATE,
    CONF_PUMP_RUNNING,
    CONF_RETURN,
    AIR_FIT_KEYS,
    FIT_KEYS,
    PIPE_FIT_KEYS,
    SOURCE_HYDRONIC,
)
from .zones import next_change, schedule_string
from .coordinator import SourceState, VarmemodelCoordinator, after_red
from .entity import VarmemodelEntity
from .pause import why_off

PRECISION = {"heat_loss": 0, "cop_steady": 2, "cop_loss": 1, "start_loss": 3, "emission": 3, "max_power": 2, "min_power": 2,
             "flow_learned": 1, "floor": 1, "defrost": 2, "cooling": 0, "wind_effect": 1, "out_gain": 1, "heat_unit": 3}


def _ts_local(ts: float | None) -> str | None:
    return dt_util.as_local(dt_util.utc_from_timestamp(ts)).isoformat() if ts else None


async def async_setup_entry(hass: HomeAssistant, entry: VarmemodelConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    async_add_entities([StatusSensor(c), MeasuresSensor(c), ScoreboardSensor(c)])
    if c.conf.get(CONF_PRICE_ENTITY):
        async_add_entities([PriceZoneSensor(c)])
    async_add_entities([SeasonSensor(c), OutdoorMeanSensor(c)])
    if any(r.get("humidity") for r in c.rooms_cfg):
        async_add_entities([AiringSensor(c)])  # udluftningsrådet (0.53.0), når mindst ét rum har en fugtføler
    for sid, s in c.sources.items():
        ents: list[SensorEntity] = []
        if s.kind == SOURCE_HYDRONIC:
            ents += [FitSensor(c, s, k) for k in FIT_KEYS]
            if c._pipes(s) and s.eid(CONF_HEAT):  # noqa: SLF001 – rørfølernes varme ÷ varmemålerens (0.71.0)
                ents += [FitSensor(c, s, k) for k in PIPE_FIT_KEYS]
            ents += [DailyCopSensor(c, s, "yesterday"), DailyCopSensor(c, s, "week"), CopTodaySensor(c, s)]
            if s.eid(CONF_DEFROST) and s.eid(CONF_COMPRESSOR):
                ents.append(IceWatchSensor(c, s))
            if s.eid(CONF_DHW_TEMP):
                ents.append(HotWaterSensor(c, s))
            # Rørfølerne, som Varmemodel læser dem (holdt over korte udfald), og forskellene mellem dem (0.51.0)
            ents += [PipeSensor(c, s, key, conf) for key, conf in PIPES if s.eid(conf)]
            ents += [PipeSensor(c, s, key, a, b) for key, a, b in PIPE_DIFFS if s.eid(a) and s.eid(b)]
            if s.eid(CONF_DHW) and s.eid(CONF_ELECTRICITY):
                ents.append(DhwEnergySensor(c, s, "dhw_energy"))
            if s.eid(CONF_DHW_HEATER):
                ents.append(DhwEnergySensor(c, s, "dhw_heater_energy"))
            # Varmemodels egne målinger (0.53.0): varmen af flow × ΔT, varmt vands fremløb og varmeprisen
            if s.eid(CONF_FLOW_RATE) and s.eid(CONF_FLOW) and s.eid(CONF_RETURN):
                ents += [HeatFlowPowerSensor(c, s), HeatFlowEnergySensor(c, s)]
            if s.eid(CONF_DHW) and s.eid(CONF_FLOW):
                ents.append(DhwFlowSensor(c, s, "dhw_flow"))
                if s.eid(CONF_DHW_TEMP):
                    ents.append(DhwFlowSensor(c, s, "dhw_flow_over_tank"))
            ents.append(HeatPriceSensor(c, s))
            if s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN):
                ents.append(NeutralReturnSensor(c, s))
                if s.eid(CONF_HEAT):
                    ents.append(FloorLoopSensor(c, s))
            ents += [PlanNowSensor(c, s), CommandSensor(c, s), PlanValueSensor(c, s, "plan_flow", "flow", "°C", 1),
                     PlanCostSensor(c, s)]
        else:
            # Luft-luft: el pr. døgn og en plan med anbefalet styring (el pr. time, gulv og loft pr. rum)
            ents += [DailyElSensor(c, s, "yesterday"), DailyElSensor(c, s, "week"),
                     PlanNowSensor(c, s), CommandSensor(c, s), PlanCostSensor(c, s)]
            if not s.eid(CONF_HEAT):
                ents += [FitSensor(c, s, k) for k in AIR_FIT_KEYS]  # varme pr. kWh el efter udetemperaturen (0.71.0)
            if c.air_climate(s):
                ents.append(AirStepSensor(c, s))
            if s.eid(CONF_EL_POWER) and not s.eid(CONF_DEFROST):
                ents.append(AirDefrostsTodaySensor(c, s))  # afrimningerne i dag, læst af effekten (0.53.0)
        async_add_entities(ents, config_subentry_id=sid)
    for r in c.rooms_cfg:
        rents: list[SensorEntity] = [RoomSensor(c, r), RoomForecastSensor(c, r)]
        src = c.room_source(r)
        if (r["valve"] or r["always_open"]) and src is not None and src.kind == SOURCE_HYDRONIC:
            rents.append(RoomHeatSensor(c, r))
        if r["subentry_id"]:
            async_add_entities(rents, config_subentry_id=r["subentry_id"])
        else:
            async_add_entities(rents)


class SourceEntity(VarmemodelEntity):
    """En entitet på en varmekildes enhed. Varmekilden fra version 1 beholder sine entitets-id'er."""

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, key: str) -> None:
        super().__init__(coordinator, key, sub_id=s.sid, sub_name=s.name,
                         model="Luft-vand" if s.kind == SOURCE_HYDRONIC else "Luft-luft", unique_id=coordinator._own_uid(s, key))  # noqa: SLF001
        self.src = s


class FitSensor(SourceEntity, SensorEntity):
    """Et kalibreret tal. Attributterne viser hvor det kommer fra."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, key: str) -> None:
        super().__init__(coordinator, s, key)
        self.key = key
        self._attr_native_unit_of_measurement = {**FIT_KEYS, **AIR_FIT_KEYS, **PIPE_FIT_KEYS}[key]
        self._attr_suggested_display_precision = PRECISION.get(key)

    @property
    def native_value(self) -> float | None:
        a = self.src.accepted.get(self.key)
        return a.get("value") if a else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        a = self.src.accepted.get(self.key) or {}
        f = self.src.fits.get(self.key) or {}
        more: dict[str, Any] = {}
        if self.key == "cop_steady" and (p := self.src.accepted.get("cop_plan")) and p.get("value") is not None:
            # COP-modellen i planens egen varmeenhed (0.76.0, lært af rørfølernes varme) – den, planen regner med
            more["planens_model"] = {"value": p.get("value"), "målinger": p.get("n"), "begrænsning": p.get("guard"),
                                     "beregnet": _ts_local(p.get("fitted_at")), **(p.get("extra") or {})}
        return {
            **more,
            "kilde": a.get("source", "ingen data"),
            "typisk_fejl": a.get("rmse"),
            "begrænsning": a.get("guard"),
            "beregnet_værdi": f.get("value"),
            "målinger": f.get("n"),
            "forklaringsgrad": None if f.get("r2") is None else round(f["r2"], 3),
            "ude_fra": a.get("t_out_min"),
            "ude_til": a.get("t_out_max"),
            "beregnet": _ts_local(a.get("fitted_at")),
            "note": f.get("note") or None,
            **(a.get("extra") or {}),
        }


class DailyCopSensor(SourceEntity, SensorEntity):
    """Varme ÷ el for i går eller de seneste 7 døgn – det rå regnestykke."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, period: str) -> None:
        super().__init__(coordinator, s, f"cop_{period}")
        self.period = period

    @property
    def _d(self) -> dict[str, Any]:
        return (self.src.daily or {}).get(self.period) or {}

    @property
    def native_value(self) -> float | None:
        return self._d.get("cop")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._d
        attrs = {
            "varme_kwh": d.get("heat_kwh"), "el_kwh": d.get("el_kwh"), "cop_uden_varmt_vand": d.get("cop_without_dhw"),
            "timer_med_varmt_vand": d.get("dhw_hours"), "forventet_stabil_cop": d.get("expected_steady"),
            "forskel_fra_stabil_pct": d.get("vs_steady_pct"), "ude_snit": d.get("t_out_mean"), "døgn": d.get("days"),
        }
        if self.period == "yesterday":
            attrs["seneste_14_døgn"] = [
                {"dato": x["days"][0], "varme": x["heat_kwh"], "el": x["el_kwh"], "cop": x["cop"],
                 "uden_vv": x["cop_without_dhw"], "stabil": x["expected_steady"], "ude": x["t_out_mean"]}
                for x in (self.src.daily or {}).get("days") or [] if x
            ]
        return attrs


class CopTodaySensor(SourceEntity, SensorEntity):
    """Dagens COP (kWh varme ÷ kWh el siden midnat) med opdeling: varmt vand, stabil drift og tab ved opstart/afrimning."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "cop_today")

    @property
    def _d(self) -> dict[str, Any]:
        d = self.src.today or {}
        return d if d.get("date") == dt_util.now().date().isoformat() else {}

    @property
    def native_value(self) -> float | None:
        return self._d.get("cop")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._d
        return {
            "kwh_varme": d.get("heat_kwh"), "kwh_el": d.get("el_kwh"),
            "varmt_vand_kwh_varme": d.get("dhw_heat_kwh"), "varmt_vand_kwh_el": d.get("dhw_el_kwh"),
            "cop_uden_varmt_vand": d.get("cop_without_dhw"),
            "cop_stabil_drift": d.get("cop_steady"), "minutter_stabil_drift": d.get("steady_minutes"),
            "ekstra_el_opstart_afrimning_standby_pct": d.get("loss_start_defrost_pct"),
            "varmt_vand_traek_pct": d.get("dhw_effect_pct"),
            # Dagens driftstal: starter, korte kørsler, afrimninger, driftstid og Varmemodels egne skrivninger
            "drift": ({k: v for k, v in h.items() if k != "date"} if (h := self.src.health or {}).get("date") == dt_util.now().date().isoformat() else None),
            "stabil_cop_ifølge_model": d.get("expected_steady"), "stabil_mod_model_pct": d.get("steady_vs_model_pct"),
            "metode": "5-minutters portioner siden midnat; stabil drift = fra 10 min efter start/afrimning til afrimning, varmt vand eller stop",
            "opdateret": d.get("updated"),
            # 0.58.0: samme el og samme minutter (uden varmt vand), to slags varme – varmepumpens egne følere og fordeleren
            "cop_sammenligning": self.coordinator.cop_compare(self.src),
        }


class IceWatchSensor(SourceEntity, SensorEntity):
    """Isvagten: er varmepumpens seneste driftscyklusser usædvanligt svage i forhold til husets egne tidligere?

    ok – watch (mindst tre lave cyklusser i træk) – ice (lave cyklusser uafbrudt i mange timer: fladen bliver ikke ren) –
    learning (for få tidligere cyklusser at sammenligne med). Tallene er ydelsen i procent af husets egen COP-model."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "watch", "ice", "learning"]

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "ice_watch")

    @property
    def native_value(self) -> str | None:
        v = (self.src.ice or {}).get("status")
        return v if v in self._attr_options else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        w = self.src.ice or {}
        b, df = w.get("bounds") or {}, w.get("defrost") or {}
        pct = lambda v: None if v is None else round(v * 100)  # noqa: E731
        low = lambda c: bool(b) and (c["ren"] < b["ren_low"] or c["snit"] < b["snit_low"])  # noqa: E731
        return {
            "lave_i_træk": w.get("low_run"), "lav_i_timer": w.get("low_hours"), "siden": _ts_local(w.get("since")),
            "ren_pct": pct(w.get("ren")), "snit_pct": pct(w.get("snit")), "slut_pct": pct(w.get("slut")),
            "ren_normal_pct": pct(b.get("ren_normal")), "ren_lav_pct": pct(b.get("ren_low")),
            "snit_normal_pct": pct(b.get("snit_normal")), "snit_lav_pct": pct(b.get("snit_low")),
            "sammenlignet_med_cyklusser": w.get("ref_n"), "seneste_cyklus": _ts_local(w.get("latest")),
            "cyklusser": [{"start": _ts_local(c["t"]), "min": c["min"], "ude": c["ude"], "kw": c["kw"], "ren_pct": pct(c["ren"]),
                           "slut_pct": pct(c["slut"]), "snit_pct": pct(c["snit"]), "lav": low(c)} for c in w.get("cycles") or []],
            "afrimninger_24t": df.get("n"), "afrimning_hver_min": df.get("gap_min"), "afrimning_varer_min": df.get("dur_min"),
            "seneste_afrimning": _ts_local(df.get("last")),
            # Rimens pris: hvad en afrimning tager fra gulvvandet (varmemåleren tæller ikke baglæns), det seneste døgn i alt,
            # og hvor meget af den målte varme huset får ved hver udetemperatur i forhold til gennemsnittet (planens faktor)
            "afrimning_tager_kwh_varme": df.get("q"), "afrimning_tager_lært_af": df.get("q_n"),
            "rim_24t_kwh_varme": df.get("q_day"), "rim_24t_afrimninger_målt": df.get("q_day_n"),
            "rim_faktor": [{"ude": a, "pct": round(g * 100, 1)} for a, g in self.coordinator._frost_points(self.src)] or None,  # noqa: SLF001
            # 0.71.0: rørfølerne måler også, mens varmepumpen afrimer – så rimens pris står allerede i den varme, planen regner med
            "rim_i_målt_varme": self.coordinator._pipes(self.src),  # noqa: SLF001
            "fremløb_holdes": bool((self.coordinator.air.get(f"hydro:{self.src.sid}") or {}).get("ice_hold")),
            # Faldet i ydelse frem mod afrimningen (rå COP de første 15 min. → de sidste 10 min.) i husets rolige og hårde cyklusser
            "ydelse_mod_afrimning": w.get("fade"),
            "metode": "ydelse i stabil drift (5-minutters portioner) i procent af husets egen COP-model; ren = de første 15 min. "
                      "efter en afrimning eller start, slut = de sidste 10 min., snit = hele cyklussen; lav = ringere end ni ud af ti "
                      "tidligere cyklusser",
            "opdateret": _ts_local(w.get("updated")),
        }


PIPES = (("pipe_hp_out", CONF_PIPE_HP_OUT), ("pipe_loop_supply", CONF_LOOP_SUPPLY), ("pipe_loop_return", CONF_LOOP_RETURN),
         ("pipe_hp_in", CONF_PIPE_HP_IN))
PIPE_DIFFS = (("dt_loop", CONF_LOOP_SUPPLY, CONF_LOOP_RETURN), ("dt_hp_pipes", CONF_PIPE_HP_OUT, CONF_PIPE_HP_IN),
              ("mix_supply", CONF_PIPE_HP_OUT, CONF_LOOP_SUPPLY), ("mix_return", CONF_PIPE_HP_IN, CONF_LOOP_RETURN))


class PipeSensor(SourceEntity, SensorEntity):
    """En rørføler, som Varmemodel læser den (0.51.0): den rå føler, hvor et kort udfald og urimelige værdier (under 1 °C,
    fra 85 °C) holdes med den sidst gyldige værdi i højst 30 min. – eller forskellen mellem to af dem (ΔT og blandinger, i K).
    Kort og grafer kan bruge dem i stedet for egne skabeloner."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, key: str, plus: str, minus: str | None = None) -> None:
        super().__init__(coordinator, s, key)
        self._plus, self._minus = plus, minus
        if minus is None:
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = "°C"
            self._attr_suggested_display_precision = 1
        else:
            self._attr_native_unit_of_measurement = "K"  # en forskel – ikke en temperatur, der må regnes om
            self._attr_suggested_display_precision = 1

    def _eids(self) -> list[str]:
        return [e for e in (self.src.eid(self._plus), self.src.eid(self._minus) if self._minus else None) if e]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _changed(_ev: Any) -> None:
            self.async_write_ha_state()

        self.async_on_remove(async_track_state_change_event(self.hass, self._eids(), _changed))

    @property
    def native_value(self) -> float | None:
        c = self.coordinator
        a = c._loop_num(self.src.eid(self._plus))  # noqa: SLF001
        if self._minus is None:
            return None if a is None else round(a, 2)
        b = c._loop_num(self.src.eid(self._minus))  # noqa: SLF001
        return None if a is None or b is None else round(a - b, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        held = [e for e in self._eids() if not (1.0 < (c._state_num(e) or 0.0) < 85.0)]  # noqa: SLF001
        return {"holdt": bool(held), "kilde": self._eids()}


class DhwEnergySensor(SourceEntity, SensorEntity):
    """Varmt vands el som tæller (0.51.0): »Varmt vand el« er varmepumpens el, mens den laver varmt vand, plus elpatronen;
    »Elpatron el« er elpatronen alene. Til statistik pr. døgn, uden egne skabeloner."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = "kWh"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, key: str) -> None:
        super().__init__(coordinator, s, key)
        self._heater_only = key == "dhw_heater_energy"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        keys = (CONF_DHW_HEATER,) if self._heater_only else (CONF_ELECTRICITY, CONF_DHW, CONF_DHW_HEATER)

        @callback
        def _changed(_ev: Any) -> None:
            self.coordinator.dhw_energy_tick(self.src)
            self.async_write_ha_state()

        self.async_on_remove(async_track_state_change_event(self.hass, [e for k in keys if (e := self.src.eid(k))], _changed))
        self.coordinator.dhw_energy_tick(self.src)

    @property
    def native_value(self) -> float:
        e = self.coordinator.dhw_energy(self.src)
        return round(e["heater"] if self._heater_only else e["vp"] + e["heater"], 3)


class HeatFlowPowerSensor(SourceEntity, SensorEntity):
    """Varmeeffekten af flow × ΔT (0.53.0): flow (L/min) ÷ 60 × 4,186 × (fremløb − retur) – 0, når pumpen står. Uden egen
    skabelon; regnes ved hvert skift af flowet, temperaturerne og pumpen."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "kW"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "heat_flow_power")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _changed(_ev: Any) -> None:
            self.coordinator.heat_tick(self.src)
            self.async_write_ha_state()

        eids = [e for k in (CONF_FLOW_RATE, CONF_FLOW, CONF_RETURN, CONF_PUMP_RUNNING) if (e := self.src.eid(k))]
        self.async_on_remove(async_track_state_change_event(self.hass, eids, _changed))
        self.coordinator.heat_tick(self.src)

    @property
    def native_value(self) -> float | None:
        v = self.coordinator.heat_kw_now(self.src)
        return None if v is None else round(v, 2)


class HeatFlowEnergySensor(SourceEntity, SensorEntity):
    """Varmen af flow × ΔT som tæller (kWh varme, 0.53.0) – lagt sammen som Home Assistants integrationshjælper (venstre
    sum, mindst hvert 5. min.). Kan falde lidt under en afrimning (varmen tages fra vandet), derfor »total«."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "kWh"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "heat_flow_energy")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _changed(_ev: Any) -> None:
            self.async_write_ha_state()

        eids = [e for k in (CONF_FLOW_RATE, CONF_FLOW, CONF_RETURN) if (e := self.src.eid(k))]
        self.async_on_remove(async_track_state_change_event(self.hass, eids, _changed))

    @property
    def native_value(self) -> float:
        return round(self.coordinator.heat_flow_state(self.src)["total"], 3)


class DhwFlowSensor(SourceEntity, SensorEntity):
    """Den seneste varmtvandskørsel (0.53.0): »Fremløb ved varmt vand« (°C) og »Fremløb over tank« (K) – mens varmepumpen
    laver varmt vand, og bagefter de sidste tal. Med start, slut, højeste fremløb, tallene ved slut og varmt vands mål."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, key: str) -> None:
        super().__init__(coordinator, s, key)
        self._over = key == "dhw_flow_over_tank"
        if self._over:
            self._attr_native_unit_of_measurement = "K"
        else:
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = "°C"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _changed(_ev: Any) -> None:
            self.coordinator.dhw_flow_tick(self.src)
            self.async_write_ha_state()

        eids = [e for k in (CONF_DHW, CONF_FLOW, CONF_DHW_TEMP) if (e := self.src.eid(k))]
        self.async_on_remove(async_track_state_change_event(self.hass, eids, _changed))
        self.coordinator.dhw_flow_tick(self.src)

    @property
    def native_value(self) -> float | None:
        return self.coordinator.dhw_flow_state(self.src).get("over" if self._over else "flow")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.dhw_flow_state(self.src)
        return {k: st.get(k) for k in ("tank", "højeste", "start", "slut", "fremløb_ved_slut", "tank_ved_slut", "mål")} | {"i_gang": bool(st.get("on"))}


class HeatPriceSensor(SourceEntity, SensorEntity):
    """Varmeprisen (0.53.0): kr pr. kWh varme = timens elpris ÷ Varmemodels lærte COP for timen. Timerne frem står i
    ``timer`` (el, ude, cop, varme) – uden egen COP-model eller skabelon."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:cash-clock"

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "heat_price")
        pe = coordinator.conf.get(CONF_PRICE_ENTITY)
        st = coordinator.hass.states.get(pe) if pe else None
        unit = str((st.attributes.get("unit_of_measurement") if st else None) or "DKK/kWh")
        self._attr_native_unit_of_measurement = unit if unit.endswith("/kWh") else "DKK/kWh"

    @property
    def native_value(self) -> float | None:
        return self.coordinator.heat_price(self.src)["now"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"timer": self.coordinator.heat_price(self.src)["timer"],
                "model": "Varmemodels lærte COP (udetemperatur, fremløb og effekt, med rimens faktor) – planens egen",
                "enhed": "kr pr. kWh varme = elpris (kr pr. kWh el) ÷ COP. Felterne: el = kr/kWh el, varme = kr/kWh varme"}


class AirDefrostsTodaySensor(SourceEntity, SensorEntity):
    """Luft-luft-enhedens afrimninger i dag (0.53.0), læst af effekten – et kort dyk midt i driften (``power_defrosts``)."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:snowflake-melt"

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "defrosts_today")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.air_defrosts_today(self.src)["n"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.coordinator.air_defrosts_today(self.src)
        return {"tider": d["tider"], "seneste": d["seneste"], "kilde": "effekten (et kort dyk midt i driften)"}


class AiringSensor(VarmemodelEntity, SensorEntity):
    """Udluftningsrådet (0.53.0): luft ud, vent (rød pris og et rum tæt på gulvet), luftet, fugtig ude, ok eller ukendt – af
    rummenes fugt, udeluftens fugt, gulvene, rød pris og varmeprisen. ``tekst`` er rådet til kortet."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ukendt", "luftet", "luft_ud", "vent", "fugtig_ude", "ok"]
    _attr_icon = "mdi:window-open-variant"

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "airing")

    @property
    def native_value(self) -> str | None:
        return (self.coordinator.air.get("airing") or {}).get("raad")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.air.get("airing") or {}
        return {k: st.get(k) for k in ("tekst", "sidst", "rh", "rum", "inde_g", "ude_g", "gevinst", "kwh", "kr", "laveste_rum",
                                        "laveste_margen", "rum_med_fugt", "hist")}


class NeutralReturnSensor(SourceEntity, SensorEntity):
    """Gulvenes neutrale retur: fordelerens retur, når gulvkredsen cirkulerer uden at få varme (ind ≈ retur). Søgningen efter
    laveste fremløb går aldrig under den + løftet – under den køler vandet gulvene i stedet for at varme dem."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "neutral_return")

    def _hs(self) -> dict[str, Any]:
        return self.coordinator.air.get(f"hydro:{self.src.sid}") or {}

    @property
    def native_value(self) -> float | None:
        n = self._hs().get("neutral") or {}
        return n.get("v")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        hs = self._hs()
        n, loop = hs.get("neutral") or {}, hs.get("loop") or {}
        c = self.coordinator
        return {
            "målt": _ts_local(n.get("t")), "via": n.get("via"), "fordeler_ind_ved_måling": n.get("ind"),
            "gyldig": c._neutral(hs) is not None,  # noqa: SLF001
            "bund_for_fremløb": c._neutral_floor(hs),  # noqa: SLF001
            "fordeler_ind": loop.get("ind"), "fordeler_retur": loop.get("retur"),
            "metode": "fordelerens retur, når gulvkredsen har cirkuleret mindst 10 min. uden varme (kompressoren står eller laver "
                      "varmt vand) og ind og retur ligger inden for 0,3 °C; bunden for fremløbet er den + 3 °C",
        }


class FloorLoopSensor(SourceEntity, SensorEntity):
    """Gulvkredsens flow (0.42.0), regnet af varmebalancen i den seneste time med rolig drift: varmen ÷ (4,18 × fordelerens ΔT).
    Ukendt, når der ikke har været rolig drift de seneste to timer. Attributterne har flowet pr. mønster af åbne kredse
    (7 døgn), nat for nat (rummenes stigning, i forhold til snittet, telestaternes timer og flowet) og før/efter for hver
    ændring i kalenderen."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "L/min"
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:pipe"
    _unrecorded_attributes = frozenset({"typisk", "nætter", "ændringer", "åben", "bestemmer"})

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "floor_loop")

    def _v(self) -> dict[str, Any]:
        return self.coordinator.history_view.get(self.src.sid) or {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if ids := self.coordinator.loop_meter_ids(self.src):
            # Varmemålerens telegrammer opdaterer sensoren med det samme – ikke først ved næste runde (0.57.1)
            from homeassistant.helpers.event import async_track_state_change_event  # noqa: PLC0415

            @callback
            def _meter_changed(_event: Any) -> None:
                self.async_write_ha_state()

            self.async_on_remove(async_track_state_change_event(self.hass, ids, _meter_changed))

    def _meter(self) -> dict[str, Any] | None:
        m = self.coordinator.loop_meter(self.src)
        return m if m and not m.get("gammel") and m.get("flow") is not None else None

    @property
    def native_value(self) -> float | None:
        if m := self._meter():
            return m["flow"]  # varmemåleren (0.57.0) går forud for det regnede
        return (self._v().get("nu") or {}).get("flow")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._v()
        m, raw = self._meter(), self.coordinator.loop_meter(self.src)
        pump = self.coordinator.pump_state(self.src)
        return {
            "kilde": "varmemåler" if m else "varmebalance",
            "målt": {"flow": raw.get("flow"), "kw": raw.get("kw"), "dt": raw.get("dt"), "ind": raw.get("ind"), "retur": raw.get("retur"),
                     "kl": _ts_local(raw.get("t")),
                     "gammel": raw.get("gammel")} if raw else None,
            "pumpe": pump or None,
            "mønster": (v.get("nu") or {}).get("mønster"), "tid": (v.get("nu") or {}).get("tid"), "seneste": v.get("seneste"),
            "typisk": v.get("typisk"), "nætter": v.get("nætter"), "ændringer": v.get("ændringer"), "timer_med_rolig_drift": v.get("timer"),
            "åben": v.get("åben"),
            # hvem bestemmer fremløbet, og hvilken regel er i brug – pr. døgn og 7 døgn (0.47.0)
            "bestemmer": self.coordinator.who_decides(self.src),
            "metode": "med varmemåler: målerens flow, når målingen er højst 15 min. gammel – ellers flow = varmen i timen ÷ (4,18 × "
                      "fordelerens fremløb − retur) i timer med rolig drift: kompressoren kørte hele timen, ingen varmt vand, gulvkredsens "
                      "pumpe kørte, hver telestat helt åben eller lukket, ΔT mindst 1,5 °C",
        }


class HotWaterSensor(SourceEntity, SensorEntity):
    """Varmt vand: planen nu – fra, normalt eller højt – ud fra tankens lærte model, brugstiden, priserne og
    blokeringerne. Med »Varmemodel styrer varmt vand« slået til skrives den til varmepumpen; ellers er den en anbefaling.
    Attributterne har planen time for time, tankens forudsigelse, den lærte model og hvad varmepumpen faktisk står på."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["off", "normal", "high"]
    _attr_icon = "mdi:water-boiler"

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "hot_water")

    @property
    def _d(self) -> dict[str, Any]:
        return self.coordinator.dhw.get(self.src.sid) or {}

    @property
    def native_value(self) -> str | None:
        v = (self._d.get("plan") or {}).get("state")
        return v if v in self._attr_options else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._d
        p, m, lim, act = d.get("plan") or {}, d.get("model") or {}, d.get("limits") or {}, d.get("actual") or {}
        nr, low = p.get("next_run"), p.get("lowest")
        return {
            "tank": d.get("tank"), "mål": p.get("target"),
            "næste_opvarmning": {"kl": _ts_local(nr["ts"]), "mål": nr["target"], "min": nr["min"], "kwh_el": nr["el"], "kr": nr["kr"]} if nr else None,
            "laveste": {"kl": _ts_local(low["ts"]), "tank": low["tank"]} if low else None,
            "timer_under_mindst": p.get("under_hours"), "under_fra": _ts_local(p.get("under_from")),
            "opvarmninger": p.get("runs"), "kwh_el": p.get("el"), "kr": p.get("kr"),
            "plan": [{"t": _ts_local(x["ts"]), "mål": x["target"], "varmer": x["run"], "min": x["min"], "kwh_el": x["el"], "kr": x["kr"],
                      "start": x["start"], "slut": x["tank"], "blokeret": x["blocked"], "brugstid": x.get("use")} for x in p.get("hours") or []],
            "brugstid": d.get("use"), "brugstid_sat": d.get("use_set"), "opvarmning_i_gang": d.get("running"), "kører_færdig": d.get("tail"),
            "varmer_ikke": ({"siden": _ts_local(st_["t"]), "tank": st_["tank"], "mål": st_["target"]} if (st_ := d.get("stalled")) else None),
            "mindst": lim.get("min"), "normalt": lim.get("normal"), "højt": lim.get("high"),
            "prioritet": d.get("priority"), "bad_nu": d.get("boost"),
            "varmepumpen_nu": act.get("state"), "varmepumpens_mål": act.get("target"), "enig": d.get("agree"),
            "tank_model": ({"tab_pct_pr_time": round(100 * float(m.get("loss") or 0), 2), "tab_uden_vandforbrug": m.get("dry") or 0, "omgivelser": m.get("amb"), "forbrug_pr_time": m.get("draw"),
                            "opvarmning_grader_pr_min": m.get("heat"), "kwh_el_pr_grad": m.get("el"), "startgrænse": m.get("gap"),
                            "el_pct_pr_grad_ude": round(100 * float(m.get("el_out") or 0), 1) or None, "el_ude_ref": m.get("el_ref") if m.get("el_out") else None,
                            "el_ude_opvarmninger": len(m.get("obs") or []),
                            "pause_min": m.get("pause"),
                            "lært_af_timer": m.get("hours"), "lært_af_opvarmninger": m.get("runs"), "lært": _ts_local(m.get("t"))} if m else None),
            "styring": "Varmemodel styrer varmt vand" if d.get("control") else "kun anbefaling – Varmemodel styrer ikke varmt vand",
            "styrer": bool(d.get("control")), "skrivninger_i_dag": d.get("writes"),
            "seneste_skrivning": ({"kl": _ts_local(last["t"]), "tilstand": last.get("state"), "mål": last.get("target"), "skrev": last.get("wrote"),
                                   "via": last.get("via")} if (last := d.get("last")) else None),
            "reserve_brugt": _ts_local((d.get("fallback") or {}).get("t")),
            # elpatronen (0.47.0): tilstand, effekt og el i dag – kun når en elpatron er valgt
            "elpatron": ({"tilstand": "on" if hz["on"] else "off", "kw": hz["kw"], "kwh_el_i_dag": hz["kwh_today"], "kørsler_i_dag": hz["runs_today"],
                          "siden": _ts_local(hz.get("since")), "målt": hz["measured"]} if (hz := d.get("heater")) else None),
            "opdateret": _ts_local(d.get("updated")),
        }


class DailyElSensor(SourceEntity, SensorEntity):
    """Luft-luft: el pr. døgn (i går eller snit af de seneste 7 døgn). I går har planens el og det normale for udetemperaturen
    ved siden af (0.49.0); 7 døgn har rummenes varmekald – den del af driftstiden, hvert rum var under gulvet + båndet."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"kald"})
    _attr_native_unit_of_measurement = "kWh"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, period: str) -> None:
        super().__init__(coordinator, s, f"el_{period}")
        self.period = period

    @property
    def native_value(self) -> float | None:
        d = (self.src.daily or {}).get(self.period) or {}
        if d.get("el_kwh") is None:
            return None
        return round(d["el_kwh"] / (1 if self.period == "yesterday" else max(1, len(d.get("days") or []))), 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = (self.src.daily or {}).get(self.period) or {}
        b = self.src.el_backup or {}
        out = {"ude_snit": d.get("t_out_mean"), "døgn": d.get("days"), "følere": _sensors(self.src),
               "supplerende_måler_faktor": b.get("factor"), "supplerende_måler_timer_brugt": b.get("used_hours"),
               "supplerende_måler_timer_overlap": b.get("overlap_hours")}
        if self.period == "yesterday":
            out.update({k: d.get(k) for k in ("planlagt", "normalt", "afvigelse_pct", "normalt_af_døgn")})
        else:
            out["kald"] = (self.coordinator.history_view.get(self.src.sid) or {}).get("kald")
        return out


class StatusSensor(VarmemodelEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["waiting", "ok", "partial", "insufficient", "frozen", "error"]

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "status")

    @property
    def native_value(self) -> str:
        return self.coordinator.status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        last = c.runs[-1] if c.runs else {}
        hrs = sorted(int(k) for k in c.collected)
        return {
            "note": c.status_note or None,
            # Hvad mangler, og hvornår ventes det (0.48.0): tal, der ikke kunne regnes ud endnu, og rummenes sol
            "venter": [{k: v for k, v in x.items() if k != "ventes_ts"} for x in c.waiting] or None,
            "tilstand": c.mode,
            "varmekilder": [s.name for s in c.sources.values()],
            "rum": [r["name"] or r["key"] for r in c.rooms_cfg],
            "seneste_kalibrering": _ts_local(last.get("at")),
            "timer_brugt": last.get("hours"),
            "begrænsede_tal": last.get("limited") or [],
            "opsamlet_fra": _ts_local(hrs[0]) if hrs else None,
            "opsamlede_timer": len(hrs),
            "følere": {"ude": c.conf.get("outdoor_temp"), "ude_supplerende": c.outdoor_backup or None, "vejr": c.conf.get("weather"),
                       # prisloftet (brugerens egen tal-hjælper) og føleren med de kvarterer, der ligger over det – til fanen
                       "prisloft": c.conf.get("price_cap_entity"), "kvarterer_over_loft": c.conf.get("block_quarters_entity")},
            # Kvarterer over prisloftet fra nu og frem, og om de kom fra en entitet eller er regnet af Varmemodel ud fra elprisen
            "prisloft": {"kvarterer": c.over_cap_count(), "regnet_af": c.over_cap_from} if c.over_cap_from else None,
        }


def _bound_until(c: dict[str, Any], since: float | None, hydronic: bool) -> str | None:
    """Hvornår styringens mindstetid slutter, når den holder on/off ud over planens ønske (fx »on til kl. 12:48«)."""
    from .command import MIN_OFF, MIN_ON  # noqa: PLC0415

    r = str(c.get("reason") or "")
    if not since or since <= 0 or not r.startswith("holder mindst"):
        return None
    on = "tændt" in r
    hold = (MIN_ON if on else MIN_OFF) if hydronic else (MIN_ON / 2 if on else MIN_OFF / 2)
    return _ts_local(since + hold)


def _room_name(coordinator: VarmemodelCoordinator, source: str) -> str:
    st = coordinator.hass.states.get(source)
    return (st.name if st else source.split(".")[-1]).removesuffix(" Temperature").removesuffix(" temperatur")


class RoomEntity(VarmemodelEntity):
    def __init__(self, coordinator: VarmemodelCoordinator, room: dict[str, Any], key: str) -> None:
        sub = room.get("subentry_id")
        src = coordinator.room_source(room)
        super().__init__(coordinator, key, sub_id=sub, sub_name=room.get("name"), model="Rum",
                         unique_id=f"{coordinator.entry.entry_id}_{key}_{room['key']}",
                         parent_sub_id=src.sid if src is not None else None)
        self.source = room["key"]
        if sub:
            self._attr_translation_key = f"{key}_device"
        else:
            self._attr_translation_placeholders = {"room": room.get("name") or _room_name(coordinator, room["key"])}


class RoomSensor(RoomEntity, SensorEntity):
    """Et rums afkøling (°C pr. time ved 20 graders forskel) – falder når rummet isoleres bedre."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C/h"
    _attr_suggested_display_precision = 3

    def __init__(self, coordinator: VarmemodelCoordinator, room: dict[str, Any]) -> None:
        super().__init__(coordinator, room, "room")

    @property
    def native_value(self) -> float | None:
        r = self.coordinator.rooms.get(self.source)
        return r.get("value") if r else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        r = self.coordinator.rooms.get(self.source) or {}
        e = r.get("extra") or {}
        return {
            "temperaturføler": self.source,
            # rummets valgte fugtføler (0.100.7) – uden et valg finder kortet den, der sidder i samme enhed som temperaturen
            "fugtføler": next((x.get("humidity") for x in self.coordinator.rooms_cfg if x["key"] == self.source), None),
            # gulvets entitet: hjælperen – eller Varmemodels eget tal for rummet (0.47.0), som kortet ændrer gulvet i
            "min_entitet": ((cfg := next((x for x in self.coordinator.rooms_cfg if x["key"] == self.source), {})).get("min_entity")
                            or self.coordinator._floor_eids.get(self.source)),
            "telestat": cfg.get("valve") or ("altid åben" if cfg.get("always_open") else None),
            "termostat": cfg.get("thermostat"),
            "i_plan": cfg.get("in_plan"),
            # Rummets gulv (min.) og loft (maks.) lige nu – til kortenes farver og planens grænser (under ferie det sænkede)
            "gulv": self.coordinator.room_floor(cfg) if cfg else None,
            "loft": float(cfg["max"]) if cfg.get("max") is not None else None,
            "varmekilde": (lambda s: s.name if s else None)(self.coordinator.room_source(next((x for x in self.coordinator.rooms_cfg if x["key"] == self.source), {}))),
            "tidskonstant_timer": e.get("time_constant_h"),
            "varmekilder_grader_pr_kwh": {k: v.get("total") for k, v in (e.get("sources") or {}).items()} or None,
            "varmekilder_detaljer": e.get("sources"),
            "nabozoner": e.get("neighbours"),
            "varmekilder_for_lidt_data": e.get("sources_too_little_data") or None,
            "gratis_varme_grader_pr_døgn": e.get("free_heat_k_per_day"),
            "sol_grader_pr_klar_time": e.get("sun_k_per_clear_hour"),
            "præcision_6_timer": e.get("accuracy_6h_k"),
            "præcision_6_timer_afprøvet": e.get("validated_6h_k"),
            "skævhed_6_timer_afprøvet": e.get("validated_bias_6h_k"),
            "afprøvede_vinduer": e.get("validated_windows"),
            # Afprøvet i 4 timer uden varme (fx røde perioder, 0.43.0): negativ skævhed = rummet falder hurtigere, end modellen tror
            "uden_varme_præcision_4_timer": e.get("validated_off_6h_k"),
            "uden_varme_skævhed_4_timer": e.get("validated_off_bias_6h_k"),
            "uden_varme_vinduer": e.get("validated_off_windows"),
            # Rummets egen vind (0.43.0): ekstra afkøling (°C/t ved 20 K) pr. m/s vind over/under snitvinden
            "vind_afkøling_pr_ms": e.get("wind_k_per_ms"), "vind_usikkerhed": e.get("wind_se"), "vind_snit_ms": e.get("wind_mean_ms"),
            "forklaringsgrad": r.get("r2"),
            "blokke": r.get("n"),
            "udeladt_udluftning": e.get("aired_blocks_skipped"),
            "udeladt_afvigere": e.get("outliers_skipped"),
            "begrænsning": r.get("guard"),
            "beregnet": _ts_local(r.get("fitted_at")),  # hvornår den model, der bruges, er lært
            "nattens_afviste_model": e.get("afvist"),  # (0.97.0) holdt vagten den tilbage: dens tal og begge modellers fejl
            "note": r.get("note") or None,
        }


class RoomHeatSensor(RoomEntity, SensorEntity):
    """Varme til rummet pr. døgn (snit af de seneste 7 døgn), fordelt efter telestatens åbningstid."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "kWh/d"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator, room: dict[str, Any]) -> None:
        super().__init__(coordinator, room, "room_heat")

    @property
    def native_value(self) -> float | None:
        r = self.coordinator.room_heat.get(self.source)
        return r.get("kwh_per_day") if r and r.get("valve_data") else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        r = self.coordinator.room_heat.get(self.source) or {}
        return {
            "i_går_kwh": r.get("yesterday_kwh"),
            "andel_af_gulvvarmen_pct": r.get("share_pct"),
            "åben_med_varme_timer_pr_døgn": r.get("open_hours_per_day"),
            "brat_afkøling_pr_døgn": r.get("sudden_drops_per_day"),
            "døgn": r.get("days"),
            "varmekilde": r.get("source"),
            "metode": "den vandbårne varme fordelt efter kredsstørrelse × minutter åben mens kompressoren kørte",
        }


def _sensors(src: SourceState) -> dict[str, Any]:
    """Varmekildens målinger fra opsætningen (entiteter og deres attribut-/nulpunkt-felter)."""
    return {k: v for k, v in src.conf.items() if k not in ("name", "source_type", "legacy_ids") and v not in (None, "", [])}


def _now_hour(plan: dict[str, Any]) -> dict[str, Any] | None:
    import time as _t

    h0 = int(_t.time() // 3600 * 3600)
    return next((h for h in plan.get("hours") or [] if h["ts"] == h0), None)


class PlanNowSensor(SourceEntity, SensorEntity):
    """Hvad planen siger lige nu: varme, slukket eller blokeret. Hele planen ligger i attributterne."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["heat", "off", "blocked", "unknown"]
    _unrecorded_attributes = frozenset({"plan", "rooms_forecast", "history", "rooms_check", "rooms_band", "røde_perioder", "problemer", "pause"})

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "plan_now")

    @property
    def _plan(self) -> dict[str, Any]:
        return self.coordinator.plans.get(self.src.sid) or {}

    @property
    def native_value(self) -> str:
        h = _now_hour(self._plan)
        if h is None:
            return "unknown"
        # En delvist fri time er blokeret, mens klokken ligger i dens røde kvarterer
        return "blocked" if h["blocked"] or self.coordinator.in_red_part(h) else ("heat" if h["heat_kw"] > 0 else "off")

    def _pause(self, p: dict[str, Any], h: dict[str, Any]) -> dict[str, Any] | None:
        """Hvorfor planen er off lige nu (0.100.3) – med det gulv, planens rum har lige nu."""
        if self.native_value != "off":
            return None
        c, names = self.coordinator, set(p.get("rooms_planned") or [])
        floors = {n: f for r in c.rooms_cfg if (n := r["name"] or r["key"]) in names and (f := c.room_floor(r)) is not None}
        return why_off(p.get("hours") or [], h.get("ts") or 0, p.get("rooms") or {}, floors)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p, m = self._plan, self.coordinator.plan_meta
        h = _now_hour(p) or {}
        hrs = p.get("hours") or []
        nxt_on = next((x["ts"] for x in hrs if x["heat_kw"] > 0 and x["ts"] > (h.get("ts") or 0)), None)
        nxt_off = next((x["ts"] for x in hrs if x["heat_kw"] == 0 and x["ts"] > (h.get("ts") or 0)), None)
        spans = self.coordinator.red_spans
        if nxt_on is not None:
            nxt_on = after_red(nxt_on, spans)  # rød med kvarterer: fx 10:00–10:15 rødt → start 10:15
        if nxt_off is not None:
            # En delvist fri time før en blokering varmer kun, til dens røde kvarterer begynder (fx 06:30)
            last = next((x for x in hrs if x["ts"] == nxt_off - 3600), None)
            if last and last.get("free") is not None and last["heat_kw"] > 0:
                red = min((a for a, _b in spans if last["ts"] < a < nxt_off and a > time.time()), default=None)
                nxt_off = red if red is not None else nxt_off
        upd = m.get("updated")
        return {
            "heat_kw": h.get("heat_kw"), "flow": h.get("flow"), "price": h.get("price"),
            "t_out": h.get("t_out"), "cop": h.get("cop"),
            "reason": p.get("reason"), "warnings": p.get("warnings") or None, "target": p.get("target"),
            # Rum, der forudsiges under grænsen (besked forud): laveste temperatur og tid, og hvornår det kommer under
            "problemer": [{"rum": x["rum"], "kl": _ts_local(x["ts"]), "fra": _ts_local(x["fra_ts"]), "temp": x["temp"],
                           "grænse": x["grænse"], "under": x["under"], "blokeret": x["blokeret"]} for x in p.get("problems") or []] or None,
            "boost": p.get("boost"), "rooms_skipped": p.get("rooms_skipped") or None, "rooms_held": p.get("rooms_held") or None,
            "rooms_estimated": p.get("rooms_estimated") or None,
            "demand_kwh": p.get("demand_kwh"), "heat_kwh": p.get("heat_kwh"), "el_kwh": p.get("el_kwh"), "cost_kr": p.get("cost_kr"),
            "next_on": _ts_local(nxt_on), "next_off": _ts_local(nxt_off), "pause": self._pause(p, h),
            "updated": _ts_local(upd), "valid_until": _ts_local(upd + 2700) if upd else None,
            "inputs_ok": m.get("inputs_ok"), "missing": m.get("missing") or None, "horizon_h": m.get("horizon_h"),
            "pris_holdt": m.get("price_hold"),
            "plan": [{"t": _ts_local(x["ts"]), **{k: x.get(k) for k in ("heat_kw", "flow", "price", "t_out", "blocked", "cost")},
                      **({"free": x["free"]} if x.get("free") is not None else {}),
                      **({"setpoint": x["setpoint"]} if x.get("setpoint") is not None else {}),
                      **({"preload": x["preload"]} if x.get("preload") else {}),
                      **({"est": True} if x.get("est") else {}), **({"hold": True} if x.get("hold") else {}),
                      **({"nød": True} if x.get("nød") else {}),
                      **{k: x[k] for k in ("wind", "loss", "sun", "sun_kw", "ude_faktor") if x.get(k) is not None}} for x in hrs],
            # timer med anslået pris (samme time dagen før), til de rigtige priser kommer (0.47.0)
            "est_from": _ts_local(next((x["ts"] for x in hrs if x.get("est")), None)),
            "kind": p.get("kind") or "hydronic", "caps": p.get("caps") or None, "e_min": p.get("e_min"), "e_max": p.get("e_max"),
            "evne": p.get("evne"),
            "rooms_forecast": p.get("rooms"),
            "rooms_check": self.coordinator.rooms_check or None,
            "rooms_planned": p.get("rooms_planned"),
            "rooms_band": p.get("rooms_band"), "cautious": p.get("cautious"), "safety": p.get("safety"),
            "fresh_pct_today": m.get("fresh_pct_today"),
            "følere": _sensors(self.src),
            "boost_until": p.get("boost_until"), "boost_delta": p.get("boost_delta"), "red_allowance": p.get("red_allowance"), "preload": p.get("preload"),
            "preload_window": (lambda w: {"fra": _ts_local(w["from"]), "til": _ts_local(w["to"]), "blokering_fra": _ts_local(w["block_from"]),
                                          "blokering_til": _ts_local(w["block_to"]), "kwh": w["kwh"]} if w else None)(p.get("preload_window")),
            "flow_boost": (lambda b: {"grader": b["k"], "rum": b["rooms"], "siden": _ts_local(b["t"])} if b else None)(p.get("flow_boost")),
            "flow_raise": p.get("flow_raise"),
            # Økonomiens valg af effekt (0.70.0): rolig drift mod fuld effekt i billigere timer – og gulvets lager, det er regnet med
            "effekt": p.get("power"), "gulv": p.get("floor"), "metode": p.get("metode"),
            # Prioriteten og hvad hvert trin ville vælge lige nu (pris og virkning) – tom liste: alle trin giver samme plan
            "prioritet": ({"valgt": p.get("priority"),
                           "trin": [{**{k: v for k, v in c.items() if k != "ts"}, "kl": _ts_local(c.get("ts"))} for c in p.get("choices") or []]}
                          if p.get("priority") else None),
            "røde_perioder": [{"fra": _ts_local(a), "til": _ts_local(b)} for a, b in spans] or None,
            "max_pause": p.get("max_pause"), "comfort_offset": p.get("comfort_offset"), "economy": p.get("economy"), "vind": p.get("vind"), "sol": p.get("sol"),
            "history": [{"t": _ts_local(int(k)), "plan": v["p"], "price": v["pr"], "blocked": v["b"]}
                        for k, v in sorted((self.coordinator.plan_log.get(self.src.sid) or {}).items(), key=lambda kv: int(kv[0]))[-48:]],
        }


class PlanValueSensor(SourceEntity, SensorEntity):
    """Planens fremløb i denne time (tom når planen ikke varmer)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState, key: str, field: str, unit: str | None, prec: int) -> None:
        super().__init__(coordinator, s, key)
        self.field = field
        self._attr_native_unit_of_measurement = unit
        self._attr_suggested_display_precision = prec

    @property
    def _next(self) -> dict[str, Any] | None:
        p = self.coordinator.plans.get(self.src.sid) or {}
        h = _now_hour(p) or {}
        return next((x for x in p.get("hours") or [] if x.get(self.field) is not None and x["ts"] >= (h.get("ts") or 0)), None)

    @property
    def native_value(self) -> float | None:
        # Varmer planen ikke nu, vises næste planlagte værdi (attributterne siger fra hvornår)
        x = self._next
        return x.get(self.field) if x else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        h = _now_hour(self.coordinator.plans.get(self.src.sid) or {}) or {}
        x = self._next
        return {"varmer_nu": bool(h.get("heat_kw")), "gælder_fra": _ts_local(x["ts"]) if x else None}


class PlanCostSensor(SourceEntity, SensorEntity):
    """Planens forventede elpris for hele planperioden."""

    _attr_native_unit_of_measurement = "kr"
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "plan_cost")

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.plans.get(self.src.sid) or {}).get("cost_kr")

    _unrecorded_attributes = frozenset({"i_går_timer", "sammenligning"})

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self.coordinator.plans.get(self.src.sid) or {}
        y = dict(self.coordinator.yesterday.get(self.src.sid) or {})
        hrs = y.pop("timer", None)
        return {"heat_kwh": p.get("heat_kwh"), "el_kwh": p.get("el_kwh"), "demand_kwh": p.get("demand_kwh"),
                "horizon_h": self.coordinator.plan_meta.get("horizon_h"), "i_går": y or None, "i_går_timer": hrs,
                # Varmemodel mod jævn drift og jævn drift med pause kl. 17–21: hvad samme varme havde kostet
                "sammenligning": self.coordinator.compare_view(self.src)}


class PriceZoneSensor(VarmemodelEntity, SensorEntity):
    """Rød, gul og grøn lige nu efter Varmemodels egen regel (0.47.0): døgnets billigste tredjedel grøn, dyreste rød, og
    over prisloftet altid rød (også et enkelt kvarter). Attributterne har zonerne for i dag og i morgen og kvartererne over
    loftet, så andre automationer (opvasker, ladning, pumper) kan bruge samme regel."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["green", "yellow", "red"]

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "price_zone")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Zonen skifter på kvarteret – også mellem planens gennemregninger (et @callback, så det kører i hændelsesløkken)
        @callback
        def _tick(_now: Any) -> None:
            self.async_write_ha_state()

        self.async_on_remove(async_track_time_change(self.hass, _tick, minute=[0, 15, 30, 45], second=1))

    @property
    def native_value(self) -> str | None:
        return self.coordinator.zone_now()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        now = time.time()
        codes = c.zone_codes
        today = dt_util.now().date()
        def day_str(d: Any) -> str | None:
            hrs = sorted(t for t in codes if dt_util.as_local(dt_util.utc_from_timestamp(t)).date() == d)
            return "".join(codes[t] for t in hrs) or None
        nc = next_change(codes, c.over_cap_q, now)
        return {
            "schedule": schedule_string(codes),
            "today": day_str(today), "tomorrow": day_str(today + timedelta(days=1)),
            "next_change": _ts_local(nc[0]) if nc else None, "next_zone": nc[1] if nc else None,
            "price_cap": c.price_cap(),
            "quarters_over_cap": [_ts_local(q) for q in sorted(c.over_cap_q)],
            "quarters_over_cap_ahead": c.over_cap_count(now),
            "used_by_plan": c.zones_used,
            "rule": "cheapest third of the day green, most expensive third red, above the price cap red",
            "block_entity": c.conf.get(CONF_BLOCK_ENTITY),
        }


class SeasonSensor(VarmemodelEntity, SensorEntity):
    """Fyringssæsonen (0.47.0): »heating« eller »neutral« efter døgnets middel i vejrudsigten (hysterese og et døgns ventetid)
    – og om der varmes efter »Drift«."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["heating", "neutral"]

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "season")

    @property
    def native_value(self) -> str | None:
        return self.coordinator.season().get("state")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        st = c.season()
        pending = st.get("raw") != st.get("state") and st.get("raw_since")
        return {"døgnets_middel": st.get("mean"), "siden": _ts_local(st.get("since")),
                "skifter": ({"til": st.get("raw"), "kl": _ts_local(float(st["raw_since"]) + 86400)} if pending else None),
                "under": c.setting("season_on_below"), "over": c.setting("season_off_above"),
                "drift": c.operating_mode(), "varmer": c.heating_season()}


class OutdoorMeanSensor(VarmemodelEntity, SensorEntity):
    """Ude, snit de næste 24 timer efter vejrudsigten (0.50.2) – det tal, fyringssæsonen vurderes på (attributten
    ``døgnets_middel``). Har vejrudsigten under 12 timer, er det udeføleren nu. Egen sensor, så tallet har historik og kan
    vises i kort og grafer."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "outdoor_24h")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.season().get("mean")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"vejrudsigtens_timer": self.coordinator.season().get("timer")}


class MeasuresSensor(VarmemodelEntity, SensorEntity):
    """Energitiltag fra kalenderen med varmetabet før og efter (antal tiltag med resultat)."""

    # Listen er over de 16 KB, Home Assistant gemmer af en attribut (0.97.0) – og tallene regnes om hver nat
    _unrecorded_attributes = frozenset({"tiltag", "ændringer", "log"})
    _attr_native_unit_of_measurement = None

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "measures")

    @property
    def native_value(self) -> int:
        return sum(1 for m in self.coordinator.measures if (m.get("tavle") or {}).get("status") in ("ok", "foreløbig"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        from .const import CONF_MEASURES_CALENDAR

        last = self.coordinator.runs[-1] if self.coordinator.runs else {}
        return {"kalender": self.coordinator.conf.get(CONF_MEASURES_CALENDAR), "beregnet": _ts_local(last.get("at")),
                "tiltag": self.coordinator.measures or None,
                # (0.99.0) alt, der blev ændret – tiltag, indstillinger, udgaver – målt før/efter pr. dato og varmekilde, og selve loggen
                "ændringer": self.coordinator.change_rows or None,
                "log": [{**x, "t": _ts_local(x["t"]), "tekst": t} for x, t in zip(self.coordinator.changes[-60:], change_text(self.coordinator.changes[-60:]))]}


class ScoreboardSensor(VarmemodelEntity, SensorEntity):
    """Måletavlen (0.90.0): gårsdagens kroner til varme – og døgnets fem tal pr. varmekilde og rum som attributter."""

    _unrecorded_attributes = frozenset({"i_går", "uge", "døgn"})  # lageret har dem i over et år
    _attr_native_unit_of_measurement = "kr"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "scoreboard")

    @property
    def native_value(self) -> float | None:
        y = (self.coordinator.board_view or {}).get("i_går") or {}
        # elpatronen med (0.97.0): den er en del af gårsdagens varmeregning, men sidder ikke på varmepumpens måler
        kr = [k for x in (y.get("kilder") or {}).values() if x.get("kr") is not None for k in (x["kr"], (x.get("elpatron") or {}).get("kr") or 0.0)]
        return round(sum(kr), 1) if kr else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self.coordinator.board_view or {}
        return {"i_går": v.get("i_går"), "uge": v.get("uge"),
                # døgnene enkeltvis: kun varmekilderne og rummenes samlede gradtimer under gulvet (rummene står i »i_går« og »uge«)
                "døgn": [{"dato": d["dato"], "kilder": d["kilder"],
                          "under_gt": round(sum(r["under_fri_gt"] + r["under_rød_gt"] for r in d["rum"].values()), 1)}
                         for d in v.get("døgn") or []]}


class RoomForecastSensor(RoomEntity, SensorEntity):
    """Det, rummodellen for 6 timer siden forudsagde for nu. Historikken viser, om forudsigelserne holder."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = "°C"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: VarmemodelCoordinator, room: dict[str, Any]) -> None:
        super().__init__(coordinator, room, "room_forecast")
        self.room_name = room.get("name") or room["key"]

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.rooms_check.get(self.room_name) or {}).get("ventet")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        k = self.coordinator.rooms_check.get(self.room_name) or {}
        return {"målt": k.get("målt"), "afvigelse": k.get("afvigelse"), "status": k.get("status"), "grænse": k.get("grænse"), "afviger": k.get("flag"),
                "ventet_med_plan": k.get("ventet_med_plan"), "grundlag": k.get("grundlag")}


class CommandSensor(SourceEntity, SensorEntity):
    """Anbefalet styring: hvad en automation bør sende nu, efter reglerne der skåner varmepumpen.

    Tællerne pr. døgn viser, hvor mange skrivninger og tænd/sluk-skift planen giver."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["heat", "off"]

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "command")

    @property
    def _c(self) -> dict[str, Any]:
        return self.coordinator.commands.get(self.src.sid) or {}

    @property
    def native_value(self) -> str | None:
        c = self._c
        return None if not c else ("heat" if c.get("on") else "off")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self._c
        since = c.get("since_onoff")
        return {
            # Vandbåren: fremløbsmålet. Luft-luft: setpunkt.
            "flow_setpoint": c.get("flow") if self.src.kind == SOURCE_HYDRONIC else None,
            # Fremløbet efter start følger husets prioritet: »lavest« (økonomi og balance søger det laveste fremløb) eller »plan«
            "flow_mode": self.coordinator.flow_mode(self.src) if self.src.kind == SOURCE_HYDRONIC else None,
            # Søg laveste fremløb: mål, plan, status, grund, rummenes margen/tendens, lært pr. ude-bånd og log
            "flow_search": self.coordinator.flow_search(self.src) if self.src.kind == SOURCE_HYDRONIC else None,
            # Kompressoren kører siden (fra historikken, så en genstart ikke nulstiller »stabil drift«)
            "compressor_on_since": _ts_local(cs) if (cs := (self.coordinator.air.get(f"hydro:{self.src.sid}") or {}).get("comp_since")) else None,
            "compressor_checked": _ts_local(ck) if (ck := (self.coordinator.air.get(f"hydro:{self.src.sid}") or {}).get("comp_checked")) else None,
            "setpoint": c.get("setpoint"), "fan_mode": c.get("fan_mode"), "preset": c.get("preset"), "step": c.get("step"),
            "reason": c.get("reason"),
            "since": _ts_local(since) if since and since > 0 else None,
            # styringens binding (0.47.0): holder den on/off ud over planens ønske, til hvornår (mindstetiderne)
            "bound_until": _bound_until(c, since, self.src.kind == SOURCE_HYDRONIC),
            "writes_today": c.get("writes", 0), "switches_today": c.get("flips", 0), "heat_in_blocked_today": c.get("blocked_on", 0),
            "written_today": self.coordinator.written_today(self.src),
            # varmer i en blokeret periode efter Varmemodels egen regel (balance/komfort: et rum er for langt under gulvet)
            "red_hold": bool(c.get("red_hold")),
            "within_limits": c.get("flips", 0) <= 8 and c.get("blocked_on", 0) == 0,
        }


class AirStepSensor(SourceEntity, SensorEntity):
    """Luft-luft-stigen: trinnet nu, trinene (blæser og setpunkt) med lært forbrug, margen og forvarmning pr. rum."""

    _attr_icon = "mdi:stairs"

    def __init__(self, coordinator: VarmemodelCoordinator, s: SourceState) -> None:
        super().__init__(coordinator, s, "air_step")

    @property
    def _v(self) -> dict[str, Any]:
        return (self.coordinator.air.get(self.src.sid) or {}).get("view") or {}

    @property
    def native_value(self) -> int | None:
        return self._v.get("trin")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self._v)

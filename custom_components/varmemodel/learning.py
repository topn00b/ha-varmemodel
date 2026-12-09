"""Opsamling og kalibrering – en del af koordinatoren (0.48.0: delt op efter ansvar).

Opsamling og den natlige kalibrering: timerne, varmekildens tal og rummodellerne.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from dataclasses import replace
from functools import partial
import logging
from math import cos, radians, sin, sqrt
import time
from collections.abc import Callable
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import State
from homeassistant.util import dt as dt_util

from . import aggregate as agg
from .air_control import band
from .calibration import (
    Fit,
    Hour,
    RoomHour,
    Slot,
    START_KEEP_DAYS,
    blocks_ready_at,
    calibrate,
    daily_cop,
    heat_days,
    daily_el,
    detect_airing,
    unit_stops,
    fit_cop_loss,
    fit_cop_steady,
    fit_lift,
    fit_room,
    pick_history,
    fit_start_loss,
    guard,
    pool_out_gain,
    share_ready_at,
    start_runs,
    steady_slots,
    sun_factor,
    validate_room,
)
from .common import SourceState, _day_base, _num, _ts, _ts_local_iso
from .derived import flow_lpm
from .const import (
    BACKFILL_DAYS,
    CALIBRATION_HOUR,
    CALIBRATION_MINUTE,
    CALIB_VERSION,
    CONF_COMFORT_OFFSET,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW,
    CONF_EL_POWER,
    CONF_ELECTRICITY,
    CONF_ELECTRICITY_BACKUP,
    CONF_FLOW,
    CONF_FLOW_RATE,
    CONTROL_HOUR_VERSION,
    CONF_ASSIST,
    CONF_ASSIST_SPEED,
    CONF_FLOW_TARGET,
    CONF_OUTDOOR_BACKUP,
    OUTDOOR_BACKUP_MIN_HOURS,
    CONF_LOOP_METER_DT,
    CONF_LOOP_METER_VOLUME,
    LOOP_METER_FRESH_S,
    CONF_PIPE_HP_IN,
    CONF_PIPE_HP_OUT,
    HEAT_FLOW_MIN_LPM,
    HEAT_UNIT_DAYS,
    HEAT_UNIT_MIN_HOURS,
    HEAT_UNIT_MIN_KWH,
    HEAT_UNIT_RANGE,
    WATER_KJ_PER_L_K,
    CONF_HEAT,
    CONF_OUTDOOR,
    CONF_PLANT_ROOM,
    CONF_RETURN,
    CONF_UNIT_TEMP,
    CONF_UNIT_TEMP_ATTR,
    CONF_WEATHER,
    CONF_WINDOW_DAYS,
    DEFAULT_WINDOW_DAYS,
    ROOM_HISTORY_DAYS,
    ROOM_HOLD_DAYS,
    MODE_FROZEN,
    SOURCE_HYDRONIC,
)

_LOGGER = logging.getLogger(__name__)
AIRING_REDO_DAYS = 9  # så mange døgn regnes udluftningen igen med reglen fra 0.51.0 (5-minutters statistik gemmes ca. 10)


class Learning:
    """Opsamling og den natlige kalibrering: timerne, varmekildens tal og rummodellerne."""

    async def async_collect(self) -> None:
        """Opsummér time for time: varmekildernes kompressor, varmt vand, afrimning og
        enhedstemperatur samt husets vejr, udluftning og telestater. Hentes fra HA's historik,
        så huller efter en genstart fyldes op igen (historikken gemmes typisk 10–14 dage)."""
        now = time.time()
        end = agg.hour_start(now)
        earliest = end - BACKFILL_DAYS * 86400
        if self._room_temps():
            # 0.51.0: udluftningen regnes igen for de seneste døgn med den nye regel (et fald lige efter, at luft-luft-enheden
            # stoppede, er ikke en udluftning) – kun den; timernes andre tal røres ikke
            redo = sorted(int(k) for k, v in self.collected.items() if "airchk2" not in v and end - AIRING_REDO_DAYS * 86400 <= int(k) < end)
            if redo:
                res = await get_instance(self.hass).async_add_executor_job(
                    self._airing_sync, dt_util.utc_from_timestamp(redo[0]), dt_util.utc_from_timestamp(redo[-1] + agg.HOUR), redo)
                for k, v in res.items():
                    self.collected.setdefault(str(k), {}).update(v)
        starts = []
        for s in self.sources.values():
            done = [int(k) for k in s.collected]
            starts.append(max(done) + agg.HOUR if done else earliest)
        done = [int(k) for k in self.collected]
        starts.append(max(done) + agg.HOUR if done else earliest)
        need = (["ws"] if self._id(CONF_WEATHER) else []) + (["airchk"] if self._room_temps() else []) + \
            (["vchk"] if any(r["valve"] for r in self.rooms_cfg) else []) + \
            (["vschk"] if any(r.get("always_open") and not r["valve"] for r in self.rooms_cfg) else [])
        missing = [int(k) for k, v in self.collected.items() if any(n not in v for n in need) and int(k) >= earliest]
        # 0.62.0: rørfølernes varme time for time – timer uden den regnes igen (så langt historikken rækker)
        for s in self.sources.values():
            if self._pipes(s):
                missing += [int(k) for k, v in s.collected.items() if "qp" not in v and int(k) >= earliest]
        # 0.84.0: styringens tal time for time – timer uden dem regnes igen (så langt historikken rækker)
        for s in self.sources.values():
            if self._control_eids(s):
                missing += [int(k) for k, v in s.collected.items() if (v.get("c") or {}).get("v") != CONTROL_HOUR_VERSION and int(k) >= earliest]
        start = max(min(starts + ([min(missing)] if missing else [])), earliest)
        if start >= end:
            self._heat_check()  # også efter en genstart, hvor timerne allerede er opsamlet
            return
        house, per_source = await get_instance(self.hass).async_add_executor_job(self._collect_sync, start, end)
        for k, v in house.items():
            self.collected.setdefault(str(k), {}).update(v)
        for sid, rows in per_source.items():
            s = self.sources[sid]
            for k, v in rows.items():
                s.collected.setdefault(str(k), {}).update(v)
        self._heat_check()

    def _pipes(self, s: SourceState) -> bool:
        """Kilden har rørfølere ved varmepumpen og flow: varmen regnes af dem (0.62.0)."""
        return s.kind == SOURCE_HYDRONIC and all(s.eid(k) for k in (CONF_PIPE_HP_OUT, CONF_PIPE_HP_IN, CONF_FLOW_RATE, CONF_COMPRESSOR))

    def _heat_check(self) -> None:
        """Varmemålingens tjek dag for dag (``heat_days``): LG's varme mod rørfølernes for de samme minutter. Et brud (en
        målekæde har ændret sig) giver én besked – det er en ledetråd til en fejl – og dagen bruges ikke til læring."""
        today = dt_util.now().date().isoformat()
        for s in self.sources.values():
            if not self._pipes(s):
                continue
            per: dict[str, list[float]] = {}
            for k, v in s.collected.items():
                qp, ql = _num(v.get("qp")), _num(v.get("ql"))
                if qp is None or ql is None:
                    continue
                d = dt_util.as_local(dt_util.utc_from_timestamp(int(k))).date().isoformat()
                if d < today:
                    x = per.setdefault(d, [0.0, 0.0])
                    x[0] += ql
                    x[1] += qp
            s.heat_days = heat_days([(d, x[0], x[1]) for d, x in sorted(per.items())])
            key = f"varmemaaling:{s.sid}"
            cutoff = (dt_util.now().date() - timedelta(days=7)).isoformat()
            bad = [d for d, v in s.heat_days.items() if not v["ok"] and d >= cutoff]
            if bad:
                b = s.heat_days[bad[-1]]
                before = [v for d, v in s.heat_days.items() if v["ok"] and d < bad[0]]
                pct = lambda v: f"{v * 100:.0f} %"  # noqa: E731
                self._drift_msg(key, "Varme: LG's varme passer ikke med rørfølerne",
                                f"{s.name}: LG's egne følere viser {pct(b['vp_rør'])} af rørfølernes varme – en målekæde har ændret sig.",
                                f"{s.name}: LG's egne følere (flow × ud − ind) og rørfølerne ved varmepumpen måler det samme vand, så "
                                f"forholdet mellem dem plejer at ligge fast"
                                + (f" ({pct(before[-1]['niveau'])} før {bad[0]})" if before else "") + ".\n\n"
                                + "".join(f"- {d}: LG {v['kwh_lg']} kWh varme, rør {v['kwh_rør']} kWh varme ({pct(v['vp_rør'])})"
                                          f"{'' if v['ok'] else ' – brud'}\n" for d, v in list(s.heat_days.items())[-6:])
                                + "\nVarmemodel lærer af rørfølernes varme og springer brud-dagene over. LG's egne tal vises som før "
                                "(COP med LG-følere) – forskellen er en ledetråd: en føler, der sidder løst eller er flyttet, eller "
                                "et flow, der ikke passer.")
            else:
                self._drift_clear(key)

    def _airing_sync(self, a: datetime, b: datetime, hours: list[int]) -> dict[int, dict[str, Any]]:
        """Udluftning pr. time: de rum, der faldt mindst 0,3 °C på et kvarter – undtagen lige efter, at rummets
        luft-luft-enhed stoppede eller skruede ned (0.51.0: ved enheden blev ellers halvdelen af timerne udeladt af rummets
        model – netop afkølingen efter et stop, som planen skal kende i røde perioder)."""
        out: dict[int, dict[str, Any]] = {h: {"airchk": 1, "airchk2": 1, "air": []} for h in hours}
        indoor = self._room_temps()
        five = statistics_during_period(self.hass, a - timedelta(hours=1), b, set(indoor), "5minute", {"temperature": "°C"}, {"mean"})
        pw = {sid: pe for sid, src in self.sources.items() if src.kind != SOURCE_HYDRONIC and (pe := src.eid(CONF_EL_POWER))}
        stops: dict[str, list[float]] = {}
        if pw:
            ps = statistics_during_period(self.hass, a - timedelta(hours=1), b, set(pw.values()), "5minute", {"power": "W"}, {"mean"})
            stops = {sid: unit_stops([(_ts(x["start"]), _num(x.get("mean"))) for x in ps.get(pe, [])]) for sid, pe in pw.items()}
        excuse = {r["key"]: sorted(t for sid in {r.get("source"), *(r.get("extra_sources") or [])} for t in stops.get(sid, []))
                  for r in self.rooms_cfg}
        for eid in indoor:
            pts = [(int(_ts(x["start"])), _num(x.get("mean"))) for x in five.get(eid, [])]
            for h in detect_airing([(t, v) for t, v in pts if v is not None], excuse=excuse.get(eid)):
                if h in out and eid not in out[h]["air"]:
                    out[h]["air"].append(eid)
        return out

    def _control_eids(self, s: SourceState) -> dict[str, str]:
        """Entiteterne, styringen virker gennem (0.84.0): luft-luft: klimaentiteten og ventilationen (med hastighed);
        vandbåren: fremløbsmålet. Deres tilstand gemmes time for time (``c`` i kildens timer), fordi Home Assistant kun
        gemmer den i 10–14 døgn – og uden den kan stigen, ventilationen og løftet ikke læres over en hel vinter."""
        if s.kind == SOURCE_HYDRONIC:
            return {k: v for k, v in {"target": s.conf.get(CONF_FLOW_TARGET)}.items() if v}
        return {k: v for k, v in {"climate": self.air_climate(s), "vent": s.conf.get(CONF_ASSIST),
                                  "vent_speed": s.conf.get(CONF_ASSIST_SPEED)}.items() if v}

    def _collect_sync(self, start: float, end: float) -> tuple[dict[int, dict[str, Any]], dict[str, dict[int, dict[str, Any]]]]:
        a, b = dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end)
        hours = range(int(start), int(end), agg.HOUR)
        house: dict[int, dict[str, Any]] = {h: {} for h in hours}
        per_source: dict[str, dict[int, dict[str, Any]]] = {sid: {h: {} for h in hours} for sid in self.sources}

        def changes(eid: str) -> list[State]:
            # Alle opdateringer (også når kun en attribut ændrer sig, fx setpunktet)
            res = history.get_significant_states(self.hass, a, b, [eid], include_start_time_state=True, significant_changes_only=False)
            return [s for s in res.get(eid, []) if isinstance(s, State)]

        def onoff(eid: str) -> list[tuple[float, bool]]:
            return [(s.last_changed.timestamp(), s.state == "on") for s in changes(eid) if s.state not in ("unknown", "unavailable")]

        def attr_series(eid: str, attr: str | None, zero: float, off_is_none: bool) -> list[tuple[float, float | None]]:
            pts = []
            for s in changes(eid):
                v = None if off_is_none and s.state == "off" else (_num(s.attributes.get(attr)) if attr else _num(s.state))
                pts.append((s.last_updated.timestamp(), None if v is None else v - zero))
            return pts

        # ---- varmekilderne
        comp_iv_hyd: list[tuple[float, float]] | None = None
        hyd = self.hydronic
        for sid, src in self.sources.items():
            out = per_source[sid]
            ivs: dict[str, list[tuple[float, float]]] = {}
            first: dict[str, float] = {}
            for key, short in ((CONF_COMPRESSOR, "comp"), (CONF_DHW, "dhw"), (CONF_DEFROST, "df")):
                if eid := src.eid(key):
                    ch = onoff(eid)
                    for h, (mins, n) in agg.on_minutes(ch, start, end).items():
                        out[h][short] = mins
                        out[h][short + "_n"] = n
                    ivs[short] = agg.intervals(ch, end)
                    if ch:
                        first[short] = min(t for t, _ in ch)
                    if key == CONF_COMPRESSOR and hyd is not None and sid == hyd.sid:
                        comp_iv_hyd = agg.intervals(ch, end)
            if self._pipes(src) and "comp" in ivs:
                # 0.62.0: varmen time for time af rørfølerne – og af LG's egne følere for de samme minutter (til tjekket) –
                # mens kompressoren kører eller afrimer, uden varmt vand (som COP-sammenligningen). Timer før kompressorens
                # historik er None (ukendt), ikke 0
                fl = [(x.last_updated.timestamp(), flow_lpm(_num(x.state), x.attributes.get("unit_of_measurement")))
                      for x in changes(src.eid(CONF_FLOW_RATE))]

                def nums(eid: str | None) -> list[tuple[float, float | None]]:
                    return [(x.last_updated.timestamp(), _num(x.state)) for x in changes(eid)] if eid else []

                prod, skip = ivs["comp"] + ivs.get("df", []), ivs.get("dhw", [])
                pipe = agg.heat_by_hour(fl, nums(src.eid(CONF_PIPE_HP_OUT)), nums(src.eid(CONF_PIPE_HP_IN)), prod, skip, start, end,
                                        WATER_KJ_PER_L_K, HEAT_FLOW_MIN_LPM)
                lg = (agg.heat_by_hour(fl, nums(src.eid(CONF_FLOW)), nums(src.eid(CONF_RETURN)), prod, skip, start, end,
                                       WATER_KJ_PER_L_K, HEAT_FLOW_MIN_LPM) if src.eid(CONF_FLOW) and src.eid(CONF_RETURN) else {})
                known = first.get("comp", end)

                def cover(r: dict[str, float] | None, h: int) -> float | None:
                    if r is None or h < known:
                        return None
                    return round(r["q"], 3) if r["prod"] == 0 or r["min"] >= 0.9 * r["prod"] else None

                for h in hours:
                    out[h]["qp"] = cover(pipe.get(h), h)
                    out[h]["ql"] = cover(lg.get(h), h)
            # 0.84.0: styringens tal – setpunkt, blæser, ventilation og fremløbsmål – time for time
            ctl = self._control_eids(src)
            if ctl:
                dead, off_words = ("unknown", "unavailable"), ("off", "fra", "0", "false", "slukket")
                cc: dict[int, dict[str, Any]] = {h: {} for h in hours}
                if eid := ctl.get("climate"):
                    sts = [x for x in changes(eid) if x.state not in dead]
                    for h, m in agg.minutes_per_hour(agg.intervals([(x.last_updated.timestamp(), x.state != "off") for x in sts], end), start, end).items():
                        if h in cc and sts:
                            cc[h]["on"] = m
                    for h, v in agg.step_mean([(x.last_updated.timestamp(), None if x.state == "off" else _num(x.attributes.get("temperature")))
                                               for x in sts], start, end, 0.0).items():
                        if h in cc:
                            cc[h]["sp"] = v  # middel over de minutter, den var tændt – også i en time med få af dem
                    for mode in sorted({str(x.attributes.get("fan_mode")) for x in sts if x.state != "off" and x.attributes.get("fan_mode")}):
                        iv = agg.intervals([(x.last_updated.timestamp(), x.state != "off" and str(x.attributes.get("fan_mode")) == mode)
                                            for x in sts], end)
                        for h, m in agg.minutes_per_hour(iv, start, end).items():
                            if h in cc and m > 0:
                                cc[h].setdefault("fan", {})[mode] = m
                if eid := ctl.get("vent"):
                    sts = [x for x in changes(eid) if x.state not in dead]
                    for h, m in agg.minutes_per_hour(agg.intervals([(x.last_updated.timestamp(), x.state.lower() not in off_words) for x in sts], end),
                                                     start, end).items():
                        if h in cc and sts:
                            cc[h]["von"] = m
                if eid := ctl.get("vent_speed"):
                    for h, v in agg.step_mean([(x.last_updated.timestamp(), _num(x.state)) for x in changes(eid)], start, end, 0.0).items():
                        if h in cc:
                            cc[h]["vsp"] = v
                if eid := ctl.get("target"):
                    pts = [(x.last_updated.timestamp(), _num(x.attributes.get("temperature")) if eid.startswith("climate.") else _num(x.state))
                           for x in changes(eid) if x.state not in dead]
                    for h, v in agg.step_mean(pts, start, end, 0.0).items():
                        if h in cc:
                            cc[h]["tg"] = v
                for h in hours:
                    out[h]["c"] = {**cc[h], "v": CONTROL_HOUR_VERSION}
            if eid := src.eid(CONF_UNIT_TEMP):
                for h, v in agg.step_mean(attr_series(eid, src.conf.get(CONF_UNIT_TEMP_ATTR) or None, 0.0, False), start, end).items():
                    out[h]["ut"] = v

        # ---- vejr
        if eid := self._id(CONF_WEATHER):
            ws, wu, wv, cc, uv, rh = [], [], [], [], [], []
            for st in changes(eid):
                wa = st.attributes
                t = st.last_updated.timestamp()
                speed = _num(wa.get("wind_speed"))
                if speed is not None:
                    unit = str(wa.get("wind_speed_unit") or "km/h")
                    speed = speed / 3.6 if unit == "km/h" else speed * 0.44704 if unit == "mph" else speed / 1.944 if unit == "kn" else speed
                bearing = _num(wa.get("wind_bearing"))
                ws.append((t, speed))
                # Vinden kommer FRA bearing; vektoren peger mod hvor den kommer fra
                wu.append((t, None if speed is None or bearing is None else speed * sin(radians(bearing))))
                wv.append((t, None if speed is None or bearing is None else speed * cos(radians(bearing))))
                cc.append((t, _num(wa.get("cloud_coverage"))))
                uv.append((t, _num(wa.get("uv_index"))))
                rh.append((t, _num(wa.get("humidity"))))
            for key, series in (("ws", ws), ("wu", wu), ("wv", wv), ("cc", cc), ("uv", uv), ("rh", rh)):
                for h, v in agg.step_mean(series, start, end).items():
                    if h in house:
                        house[h][key] = v

        # ---- udluftning: et rum faldt mindst 0,3 °C på et kvarter (5-minutters statistik, ca. 10 dage tilbage)
        if self._room_temps():
            for h, v in self._airing_sync(a, b, list(hours)).items():
                house[h].update(v)

        # ---- telestater: minutter åben mens den vandbårne varmepumpes kompressor kørte
        valves = [r for r in self.rooms_cfg if r["valve"]]
        if valves:
            for h in house:
                house[h]["vchk"] = 1
            for r in valves:
                ch = []
                for st in changes(r["valve"]):
                    if st.state in ("unknown", "unavailable"):
                        continue
                    if r["valve"].split(".", 1)[0] == "climate":
                        is_open = st.attributes.get("hvac_action") == "heating"
                    else:
                        is_open = st.state in ("on", "open", "opening")
                    ch.append((st.last_updated.timestamp(), is_open))
                v_iv = agg.intervals(ch, end)
                if comp_iv_hyd is not None:
                    v_iv = agg.intersect(v_iv, comp_iv_hyd)
                for h, mins in agg.minutes_per_hour(v_iv, start, end).items():
                    if h in house:
                        house[h].setdefault("v", {})[r["key"]] = mins

        # ---- rum uden telestat (»altid åben«): simuleret kald på varme (0.46.0) – de minutter, rummet var under gulvet +
        # båndet, mens kompressoren kørte: det, en telestat ville have gjort. Kun til oversigten over kredsenes åbne-andel
        # (rummets kreds er stadig altid åben i varmefordelingen)
        virt = [r for r in self.rooms_cfg if r.get("always_open") and not r["valve"]]
        if virt:
            band = self.setting(CONF_COMFORT_OFFSET)
            for h in house:
                house[h]["vschk"] = 1
            for r in virt:
                # gulvets forløb (indstillingen kan være ændret undervejs) – ellers det faste gulv
                # hjælperen – eller Varmemodels eget tal for rummet (0.47.0: dets egen entitet har historikken)
                if fe := (r["min_entity"] or self._floor_eids.get(r["key"])):
                    floors = [(st.last_updated.timestamp(), v) for st in changes(fe) if (v := _num(st.state)) is not None]
                else:
                    floors = [(start, v)] if (v := self.room_floor(r, vacation=False)) is not None else []
                if not floors:
                    continue
                ch = []
                k = 0
                for st in changes(r["key"]):
                    t = _num(st.state)
                    if t is None:
                        continue
                    ts = st.last_updated.timestamp()
                    while k + 1 < len(floors) and floors[k + 1][0] <= ts:
                        k += 1
                    ch.append((ts, t < floors[k][1] + band))
                v_iv = agg.intervals(ch, end)
                if comp_iv_hyd is not None:
                    v_iv = agg.intersect(v_iv, comp_iv_hyd)
                for h, mins in agg.minutes_per_hour(v_iv, start, end).items():
                    if h in house:
                        house[h].setdefault("vs", {})[r["key"]] = mins
        return house, per_source

    async def async_calibrate(self) -> None:
        try:
            await self.async_collect()
            hours_by_source = await get_instance(self.hass).async_add_executor_job(self._hours_sync)
            results: dict[str, dict[str, Fit]] = {}
            # Kildernes tal følger driften og regnes af vinduet; rummene får hele historikken at vælge af (0.83.0)
            hours_all = hours_by_source
            since = (dt_util.utcnow().replace(minute=0, second=0, microsecond=0).timestamp()
                     - int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS) * 86400)
            hours_by_source = {sid: [h for h in hs if h.ts >= since] for sid, hs in hours_all.items()}
            for sid, s in self.sources.items():
                hours = hours_by_source.get(sid, [])
                s.last_hours = hours
                if s.kind == SOURCE_HYDRONIC:
                    # Timer, hvor Varmemodel selv satte fremløbet, tæller ikke med i husets eget fremløb (planens loft)
                    fits = await self.hass.async_add_executor_job(
                        partial(calibrate, hours, *self.plant(), flow_skip=self._flow_own(s)))
                    steady, loss, lift, starts, plan_fit = await get_instance(self.hass).async_add_executor_job(self._steady_sync, s)
                    fits["cop_steady"], fits["cop_loss"] = steady, loss
                    if plan_fit is not None:
                        # COP-modellen i planens egen varmeenhed (0.76.0): lært af rørfølernes varme portion for portion
                        fits["cop_plan"] = plan_fit
                    # Hvad en start koster (0.75.0): de målte starter lægges til de gemte (i hovedtråden), og tallet er
                    # medianen over dem alle
                    s.starts.update(starts)
                    cut = time.time() - START_KEEP_DAYS * 86400
                    s.starts = {k: v for k, v in s.starts.items() if int(k) >= cut}
                    fits["start_loss"] = fit_start_loss(self._good_starts(s))
                    if getattr(s, "heat_unit", None) is not None:
                        fits["heat_unit"] = s.heat_unit  # rørfølernes varme ÷ varmemålerens (0.71.0)
                    if lift:
                        # Opvarmningen: løftet (fremløbsmål − retur) → effekt, lært af husets egne portioner
                        self.air.setdefault(f"hydro:{sid}", {})["lift"] = {"t": round(time.time()), "tabel": lift}
                else:
                    fits = {}
                results[sid] = fits
            room_hours: dict[str, list[RoomHour]] = {}
            out_gains: dict[str, dict[str, Any]] = {}
            room_fits = await self.hass.async_add_executor_job(self._rooms_fit, hours_all, room_hours, out_gains, since)
            for sid, g in out_gains.items():
                # Luft-luft: varme pr. kWh el efter udetemperaturen (0.71.0) – kildens tal, som rummenes modeller er regnet med
                share = round(100 * g["data_share"])
                results[sid]["out_gain"] = Fit(
                    round(100 * g["gain"], 2), g["rooms"], source="fit",
                    extra={"reference_ude": g["ref"], "målingernes_vægt_pct": share, "standardtal_pct_pr_grad": round(100 * g["prior"], 2),
                           "målingernes_skøn_pct_pr_grad": None if g["data_gain"] is None else round(100 * g["data_gain"], 2),
                           "målingernes_usikkerhed": None if g["data_se"] is None else round(100 * g["data_se"], 2),
                           "rum": g["room_probes"] or None,
                           "value_is": "% mere varme pr. kWh el for hver grad varmere ude (i forhold til ved referencen)"},
                    note=("" if share >= 50 else
                          f"mest standardtallet: husets målinger tæller {share} %" + (" (rummene er uenige)" if g["rooms"] > 1 else "")))
        except Exception as err:  # noqa: BLE001 – vis fejlen i status i stedet for at stoppe
            _LOGGER.exception("Kalibrering fejlede")
            self.status, self.status_note = "error", str(err)
            self._notify()
            return
        now = time.time()
        day_of = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
        today = dt_util.now().date()
        yday = [(today - timedelta(days=1)).isoformat()]
        week = [(today - timedelta(days=i)).isoformat() for i in range(1, 8)]
        changed: list[str] = []
        n_ok = n_all = 0
        for sid, s in self.sources.items():
            fits = results[sid]
            hours = s.last_hours
            s.fits = {k: f.as_dict() for k, f in fits.items()}
            st = fits.get("cop_steady")
            if s.kind == SOURCE_HYDRONIC:
                hu = self.heat_factor(s, fits.get("heat_unit"))  # timernes varme er rørfølernes: modellen i samme enhed
                if (pf := fits.get("cop_plan")) is not None and pf.value is not None:
                    st, hu = pf, 1.0  # … og er modellen lært i den enhed (0.76.0), bruges den, som den er
                s.daily = {
                    "yesterday": daily_cop(hours, day_of, st, yday, hu),
                    "week": daily_cop(hours, day_of, st, week, hu),
                    "days": [daily_cop(hours, day_of, st, [(today - timedelta(days=i)).isoformat()], hu) for i in range(1, 15)],
                }
            else:
                s.daily = {"yesterday": daily_el(hours, day_of, yday), "week": daily_el(hours, day_of, week)}
                if s.daily["yesterday"]:
                    try:
                        s.daily["yesterday"].update(self._el_normal(s, hours, day_of, today))
                    except Exception:  # noqa: BLE001 – en visning må aldrig vælte kalibreringen
                        _LOGGER.debug("%s: normalt forbrug kunne ikke regnes", s.name, exc_info=True)
            for key in fits:
                self._accept(s, key, fits[key], now)
                if s.accepted.get(key, {}).get("guard") not in (None, "ok", "ny", "beholdt (ingen ny værdi)"):
                    changed.append(f"{s.name}: {key}")
            n_ok += sum(1 for f in fits.values() if f.source == "fit")
            n_all += len(fits)
        for eid, f in room_fits.items():
            prev = self.rooms.get(eid)
            if self.mode == MODE_FROZEN and prev:
                continue
            # Ny modelopbygning (andre varmekilder eller nabozoner end sidst) er en ny model – ingen ±10 %-grænse
            pe = (prev or {}).get("extra") or {}
            # Ny regnemetode (CALIB_VERSION) eller ny opbygning er en ny model – den gamle ±10 %-grænse gælder ikke
            new_shape = f.value is not None and prev is not None and (prev.get("v") != CALIB_VERSION or
                set((pe.get("sources") or {})) != set((f.extra.get("sources") or {}))
                or set((pe.get("neighbours") or {})) != set((f.extra.get("neighbours") or {}))
                # luft-luft-kildens kører-led (0.43.0) kommer til eller forsvinder: også en ny opbygning
                or any(("run" in ((pe.get("sources") or {}).get(k) or {})) != ("run" in (v or {}))
                       for k, v in (f.extra.get("sources") or {}).items())
                # varmen pr. kWh el efter udetemperaturen (0.71.0) kommer til eller forsvinder: kildens tal betyder noget andet
                or any(("out_gain" in ((pe.get("sources") or {}).get(k) or {})) != ("out_gain" in (v or {}))
                       for k, v in (f.extra.get("sources") or {}).items())
                # rummets eget vindled (0.43.0) kommer til eller forsvinder
                or (pe.get("wind_k_per_ms") is None) != (f.extra.get("wind_k_per_ms") is None))
            if new_shape:
                value, note = f.value, "ny model (ny regnemetode, varmekilder eller naboer ændret)"
            else:
                value, note = guard(f.value, _day_base(prev, now)[0] if f.value is not None else (prev.get("value") if prev else None),
                                    (f.t_out_min, f.t_out_max),
                                    (prev.get("t_out_min"), prev.get("t_out_max")) if prev else (None, None))
            keep_prev = note.startswith("begrænset") or f.value is None
            # (0.88.0) Vagten må ikke holde en model fast, når den nye forudsiger bedre: tallet, vagten måler på (afkølingen),
            # kan flytte sig meget, uden at forudsigelsen gør det – og en model holdt i ugevis lærer ikke af husets ændringer.
            # Den nye model (lært uden de seneste døgn) og den holdte afprøves på de samme døgn; den nye tages, når den er
            # sikkert bedre (samme margen som ``pick_history``: 2 standardfejl).
            ho = (f.extra or {}).get("afprøvet_uden") if f.value is not None else None
            if keep_prev and ho and prev and prev.get("value") is not None and eid in room_hours:
                tail = [h for h in room_hours[eid] if h.ts >= ho["fra"]]
                vh = await self.hass.async_add_executor_job(validate_room, tail, Fit(prev["value"], extra=dict(pe)))
                if vh is not None and ho["rmse"] < vh["rmse"] - 2 * vh["rmse"] / sqrt(2 * max(vh["n"], 1)):
                    keep_prev, value = False, f.value
                    note = f"ny model: forudsiger de seneste {ROOM_HOLD_DAYS} døgn bedre ({ho['rmse']:.2f} mod {vh['rmse']:.2f} °C)"
                elif vh is not None:
                    f.extra["vagt_afprøvet"] = {"ny": ho["rmse"], "holdt": vh["rmse"], "døgn": ROOM_HOLD_DAYS}
            extra = dict(pe) if keep_prev else f.extra
            if keep_prev and (f.extra or {}).get("vagt_afprøvet"):
                extra["vagt_afprøvet"] = f.extra["vagt_afprøvet"]
            if keep_prev and prev and prev.get("value") is not None:
                # Vagten holder hele den forrige model (værdi og koefficienter sammen), så den hænger sammen med sig selv
                value = prev["value"]
            if keep_prev and value is not None and eid in room_hours:
                # Vagten beholder den forrige model: afprøv den, der faktisk bruges, så præcisionen passer til den
                for k in ("validated_6h_k", "validated_bias_6h_k", "validated_windows", "validated_off_6h_k", "validated_off_bias_6h_k",
                          "validated_off_windows"):
                    extra.pop(k, None)
                val = await self.hass.async_add_executor_job(validate_room, room_hours[eid], Fit(value, extra=extra))
                if val is not None:
                    extra.update(validated_6h_k=val["rmse"], validated_bias_6h_k=val["bias"], validated_windows=val["n"])
                    if off := val.get("off"):
                        extra.update(validated_off_6h_k=off["rmse"], validated_off_bias_6h_k=off["bias"], validated_off_windows=off["n"])
            self.rooms[eid] = {"v": CALIB_VERSION if not keep_prev else (prev or {}).get("v"),
                               "value": value, "guard": note, "n": f.n, "r2": None if f.r2 is None else round(f.r2, 2),
                               "t_out_min": f.t_out_min, "t_out_max": f.t_out_max, "note": f.note,
                               "fitted_at": now if f.value is not None else (prev or {}).get("fitted_at"), "extra": extra,
                               "anchor": (_day_base(prev, now)[1] if not new_shape else None) or {"v": value, "t": round(now)}}
        self.room_heat = self._room_heat(hours_by_source)
        self.yesterday = self._yesterday(day_of, yday[0])
        try:
            self.measures = await self._measures(room_hours)
        except Exception:  # noqa: BLE001 – tiltag må ikke vælte kalibreringen
            _LOGGER.exception("Før/efter for tiltag fejlede")
        n_hours = max((len(s.last_hours) for s in self.sources.values()), default=0)
        if not self.sources:
            self.status, self.status_note = "waiting", "tilføj en varmekilde"
        else:
            self.status = "frozen" if self.mode == MODE_FROZEN else ("ok" if n_ok == n_all else "partial" if n_ok else "insufficient")
            self.status_note = f"{n_ok} af {n_all} tal kunne regnes ud af {n_hours} timer"
        try:
            self.waiting = self._waiting(results, room_fits, now)
        except Exception:  # noqa: BLE001 – en visning må aldrig vælte kalibreringen
            _LOGGER.debug("Hvad der mangler kunne ikke regnes", exc_info=True)
            self.waiting = []
        ends = [x["ventes_ts"] for x in self.waiting]
        if self.status == "partial" and ends and all(ends):
            self.status_note += f" – alt er lært ca. {dt_util.as_local(dt_util.utc_from_timestamp(max(ends))).strftime('%-d/%-m')}"
        self.runs.append({"at": now, "hours": n_hours, "fitted": n_ok, "limited": changed, "status": self.status, "note": self.status_note})
        self._sw_cal = getattr(self, "_sw", "")  # tallene er nu regnet med denne udgave
        try:
            await self.async_save_archive()  # før det daglige lager: timer forlader først lageret, når arkivet har dem
        except Exception:  # noqa: BLE001 – arkivet må ikke vælte kalibreringen (timerne bliver i lageret i overlappet)
            _LOGGER.exception("Arkivet med de ældre opsamlede timer kunne ikke skrives")
        await self._save()
        self._notify()

    def _el_normal(self, s: SourceState, hours: list[Hour], day_of: Any, today: Any) -> dict[str, Any]:
        """I går mod normalt for en luft-luft-kilde (0.49.0, brugeren 30/11-2026: »[luft-luft-varmepumpen] bruger mere strøm end normalt – det
        skal vi være i kontrol med«): planens el for døgnet (planloggen) og det normale for udetemperaturen – medianen af kWh el
        pr. graddøgn (20 °C − ude) for de 14 døgn før, gange gårsdagens graddøgn."""
        yday = (today - timedelta(days=1)).isoformat()
        y = daily_el(hours, day_of, [yday]) or {}
        pl = self.plan_log.get(s.sid) or {}
        planned = sum(float(v.get("p") or 0.0) for k, v in pl.items() if day_of(int(k)) == yday)
        ratios = []
        for i in range(2, 16):
            d = daily_el(hours, day_of, [(today - timedelta(days=i)).isoformat()])
            if d and d.get("hours", 0) >= 20 and d.get("t_out_mean") is not None and 20 - d["t_out_mean"] > 2:
                ratios.append(d["el_kwh"] / (20 - d["t_out_mean"]))
        out: dict[str, Any] = {"planlagt": round(planned, 1) if pl else None}
        if len(ratios) >= 5 and y.get("t_out_mean") is not None and y.get("el_kwh") is not None:
            normal = sorted(ratios)[len(ratios) // 2] * max(0.0, 20 - y["t_out_mean"])
            out.update(normalt=round(normal, 1), normalt_af_døgn=len(ratios),
                       afvigelse_pct=round(100 * (y["el_kwh"] - normal) / normal) if normal > 0.5 else None)
        return out

    def _next_calibration(self, t: float) -> float:
        """Den første natlige kalibrering på eller efter ``t`` (lokal tid)."""
        d = dt_util.as_local(dt_util.utc_from_timestamp(t))
        c = d.replace(hour=CALIBRATION_HOUR, minute=CALIBRATION_MINUTE, second=0, microsecond=0)
        if c.timestamp() < t:
            c = (c + timedelta(days=1)).replace(hour=CALIBRATION_HOUR, minute=CALIBRATION_MINUTE)
        return c.timestamp()

    def _waiting(self, results: dict[str, dict[str, Fit]], room_fits: dict[str, Fit], now: float) -> list[dict[str, Any]]:
        """Hvad mangler, og hvornår ventes det (0.48.0, brugeren 30/11-2026: »hvor længe der forventes at gå, inden alt er i
        synk«): varmekildernes tal, der ikke kunne regnes ud endnu, og rummenes sol. Tidspunktet er den natlige kalibrering,
        der første gang har data nok – regnet af tallenes egne krav, når data kommer som hidtil."""
        out: list[dict[str, Any]] = []
        for sid, s in self.sources.items():
            for key, f in (results.get(sid) or {}).items():
                if f.source == "fit":
                    continue
                w = (f.extra or {}).get("wait") or {}
                t = (self._next_calibration(blocks_ready_at(int(w["have"]), int(w["need"]), int(w["block_hours"]), w.get("last"), now))
                     if w.get("need") else None)
                out.append({"kilde": s.name, "tal": key, "mangler": f.note or None,
                            **({"har": w["have"], "af": w["need"], "enhed": (f"perioder à {w['block_hours'] // 24} døgn" if w['block_hours'] % 24 == 0 else f"perioder à {w['block_hours']} t")} if w.get("need") else {}),
                            "ventes": _ts_local_iso(t) if t else None, "ventes_ts": t})
        # Rummenes sol: med i rummodellen, når over halvdelen af rummets timer har vejrdata
        sun = [(int(f.extra["sun_hours"]), int(f.extra["room_hours"])) for f in room_fits.values()
               if f.value is not None and (f.extra or {}).get("sun_k_per_clear_hour") is None and f.extra.get("room_hours")
               and f.extra.get("sun_hours") is not None and f.extra["sun_hours"] <= 0.5 * f.extra["room_hours"]]
        if sun:
            ts = [x for x in (share_ready_at(h, n, int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS) * 24, now) for h, n in sun) if x]
            t = self._next_calibration(max(ts)) if ts else None
            out.append({"kilde": "rum", "tal": "sun", "mangler": "vejrdata i for få af rummenes timer", "rum": len(sun),
                        "har": round(100 * min(h / n for h, n in sun)), "af": 50, "enhed": "% af timerne",
                        "ventes": _ts_local_iso(t) if t else None, "ventes_ts": t})
        return out

    def _accept(self, s: SourceState, key: str, fit: Fit, now: float) -> None:
        prev = s.accepted.get(key)
        if self.mode == MODE_FROZEN and prev:
            return
        if key in ("cop_steady", "cop_plan") and (fit.extra or {}).get("knots") and not ((prev or {}).get("extra") or {}).get("knots"):
            # COP-modellen har skiftet form (0.76.0: en kurve over el-effekten i stedet for et led pr. kW varme). Den gamle
            # models tal kan ikke blandes med den nye – den nye gælder straks, uden ±10 %-grænsen mod den gamle
            prev = None
        if key in ("cop_loss", "out_gain", "min_power", "start_loss") or (key == "floor" and fit.value is not None):
            # Ekstra el er en måling (målt mod målt), ikke en model: ingen ±10 %-grænse. Det samme gælder varmepumpens laveste
            # stabile effekt (0.73.0): den laveste effekt, den har holdt i hele timer. Gulvets lager (0.70.0) er tre tal, der
            # hører sammen og findes på et net af værdier – de følger tilpasningen, når den er god nok (ellers beholdes de).
            # Luft-luft-kildens varme pr. kWh el efter ude (0.71.0) er det tal, rummenes modeller er regnet med – det er
            # allerede vejet mod standardtallet, så det er roligt nok i sig selv
            prev = None
        prev_v = prev.get("value") if prev else None
        prev_rng = (prev.get("t_out_min"), prev.get("t_out_max")) if prev else (None, None)
        base_v, anchor = _day_base(prev, now) if fit.value is not None else (prev_v, (prev or {}).get("anchor"))
        value, note = guard(fit.value, base_v, (fit.t_out_min, fit.t_out_max), prev_rng)
        if value is None:
            return
        lo = min((x for x in (fit.t_out_min, prev_rng[0]) if x is not None), default=None)
        hi = max((x for x in (fit.t_out_max, prev_rng[1]) if x is not None), default=None)
        s.accepted[key] = {
            "value": round(value, 4),
            "fit_value": fit.value,
            "guard": note,
            "source": fit.source if fit.value is not None else "beholdt",
            "n": fit.n,
            "r2": None if fit.r2 is None else round(fit.r2, 3),
            "rmse": None if fit.rmse is None else round(fit.rmse, 4),
            "t_out_min": lo,
            "t_out_max": hi,
            "fitted_at": now if fit.value is not None else (prev or {}).get("fitted_at"),
            "extra": (prev or {}).get("extra", {}) if note.startswith("begrænset") else (fit.extra or (prev or {}).get("extra", {})),
            "note": fit.note,
            "anchor": anchor or {"v": round(value, 4), "t": round(now)},
        }

    def _hours_sync(self) -> dict[str, list[Hour]]:
        """Timestatistik for hver varmekilde, med husets ude-, inde- og vejrdata."""
        days = int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS)
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - timedelta(days=days)
        outdoor = self._id(CONF_OUTDOOR)
        # 0.83.0: rummene må lære af mere end vinduet (``pick_history``) – så der læses så langt tilbage, som udeføleren har
        # timer (uden den kan en time ikke bruges). Kildernes egne tal regnes stadig af vinduet (``async_calibrate``)
        backups = [e for e in (self.conf.get(CONF_OUTDOOR_BACKUP) or []) if e and e != outdoor]
        if outdoor:
            old = statistics_during_period(self.hass, end - timedelta(days=ROOM_HISTORY_DAYS), start, {outdoor, *backups}, "hour",
                                           {"temperature": "°C"}, {"mean"})
            first = min((_ts(x["start"]) for lst in old.values() for x in lst if _num(x.get("mean")) is not None), default=None)
            if first is not None:
                start = dt_util.utc_from_timestamp(first)
        plant = self._id(CONF_PLANT_ROOM)
        want = set(self._room_temps()) | set(self._neighbour_temps()) | ({outdoor} if outdoor else set()) | ({plant} if plant else set())
        want |= set(backups)
        for s in self.sources.values():
            want |= {s.eid(k) for k in (CONF_HEAT, CONF_ELECTRICITY, CONF_ELECTRICITY_BACKUP, CONF_FLOW, CONF_RETURN)} - {None}
        stats = statistics_during_period(self.hass, start, end, want, "hour", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        rows: dict[int, dict[str, Any]] = {}
        for stat_id, lst in stats.items():
            for x in lst:
                rows.setdefault(int(_ts(x["start"])), {})[stat_id] = x
        # Supplerende elmåler: faktor = hovedmåler ÷ supplerende i timer hvor begge har data
        for s in self.sources.values():
            main, bak = s.eid(CONF_ELECTRICITY), s.eid(CONF_ELECTRICITY_BACKUP)
            if not bak:
                s.el_backup = {}
                continue
            pairs = [(_num((r.get(main) or {}).get("change")), _num((r.get(bak) or {}).get("change"))) for r in rows.values()]
            both = [(m, b) for m, b in pairs if m is not None and b is not None and m >= 0 and b >= 0]
            sb = sum(b for _, b in both)
            ratio = (sum(m for m, _ in both) / sb) if len(both) >= 48 and sb > 1 else 1.0
            s.el_backup = {"factor": round(ratio, 3), "overlap_hours": len(both), "used_hours": 0}
        # 0.71.0: én varmeenhed – rørfølernes varme ÷ varmemålerens i de fælles timer (se ``HEAT_UNIT_*``)
        unit: dict[str, float] = {}
        first = end.timestamp() - HEAT_UNIT_DAYS * 86400
        for sid, s in self.sources.items():
            s.heat_unit = None
            heat = s.eid(CONF_HEAT)
            if not (self._pipes(s) and heat):
                continue
            hd = getattr(s, "heat_days", None) or {}
            qp_sum = qm_sum = 0.0
            n = 0
            for ts, r in rows.items():
                sc = s.collected.get(str(ts)) or {}
                qp, qm = _num(sc.get("qp")), _num((r.get(heat) or {}).get("change"))
                if ts < first or qp is None or qm is None or qp < 0.1 or qm < 0.1 or (sc.get("dhw") or 0) > 0:
                    continue
                if not (hd.get(dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()) or {}).get("ok", True):
                    continue
                qp_sum, qm_sum, n = qp_sum + qp, qm_sum + qm, n + 1
            ex = {"timer": n, "kwh_rør": round(qp_sum, 1), "kwh_måler": round(qm_sum, 1), "døgn": HEAT_UNIT_DAYS,
                  "value_is": "rørfølernes varme ÷ varmemålerens i de samme timer (uden varmt vand)"}
            if n < HEAT_UNIT_MIN_HOURS or qp_sum < HEAT_UNIT_MIN_KWH:
                s.heat_unit = Fit(None, n, extra=ex, note="for få timer med varme fra både rørfølere og varmemåler")
            elif not HEAT_UNIT_RANGE[0] <= (ratio := qp_sum / qm_sum) <= HEAT_UNIT_RANGE[1]:
                s.heat_unit = Fit(None, n, extra={**ex, "forhold": round(ratio, 3)},
                                  note=f"rørfølere og varmemåler er for uenige ({ratio:.2f}) – en af målekæderne er forkert")
            else:
                s.heat_unit = Fit(round(ratio, 4), n, source="fit", extra=ex)
            unit[sid] = self.heat_factor(s, s.heat_unit)
        # 0.85.0: supplerende udefølere – forskellen til udeføleren i de fælles timer, og den, der følger den bedst, forrest
        fill: list[tuple[str, float]] = []
        self.outdoor_backup = {}
        for b in backups:
            d = [m - o for r in rows.values()
                 if (m := _num((r.get(outdoor) or {}).get("mean"))) is not None and (o := _num((r.get(b) or {}).get("mean"))) is not None]
            info: dict[str, Any] = {"fælles_timer": len(d), "timer_brugt": 0}
            if len(d) >= OUTDOOR_BACKUP_MIN_HOURS:
                off = sum(d) / len(d)
                info.update(forskel=round(off, 2), spredning=round((sum((x - off) ** 2 for x in d) / len(d)) ** 0.5, 2))
                fill.append((b, off))
            else:
                info["note"] = f"for få fælles timer med udeføleren (kræver {OUTDOOR_BACKUP_MIN_HOURS})"
            self.outdoor_backup[b] = info
        fill.sort(key=lambda x: self.outdoor_backup[x[0]]["spredning"])

        def t_out_of(r: dict[str, Any]) -> float | None:
            if (v := _num((r.get(outdoor) or {}).get("mean")) if outdoor else None) is not None:
                return v
            for b, off in fill:
                if (o := _num((r.get(b) or {}).get("mean"))) is not None:
                    self.outdoor_backup[b]["timer_brugt"] += 1
                    return o + off
            return None

        indoor = self._indoor_for_mean()
        self._room_t = {}
        out: dict[str, list[Hour]] = {sid: [] for sid in self.sources}
        for ts in sorted(rows):
            r = rows[ts]
            t_out = t_out_of(r)

            def val(eid: str | None, fld: str) -> float | None:
                return _num((r.get(eid) or {}).get(fld)) if eid else None

            tin = [v for v in (val(i, "mean") for i in indoor) if v is not None]
            self._room_t[ts] = {i: val(i, "mean") for i in set(self._room_temps()) | set(self._neighbour_temps())}
            c = self.collected.get(str(ts), {})
            for sid, s in self.sources.items():
                sc = s.collected.get(str(ts), {})
                e = val(s.eid(CONF_ELECTRICITY), "change")
                if e is None and s.el_backup:
                    b = val(s.eid(CONF_ELECTRICITY_BACKUP), "change")
                    if b is not None:
                        e = b * s.el_backup["factor"]
                        s.el_backup["used_hours"] += 1
                # 0.62.0: rørfølernes varme går forud for varmemåleren (LG), og en brud-dag bruges ikke (``_heat_check``)
                q, q_src = val(s.eid(CONF_HEAT), "change"), None
                if (qp := _num(sc.get("qp"))) is not None:
                    q, q_src = qp, "rør"
                elif q is not None and sid in unit:
                    q *= unit[sid]  # kun varmemåleren kendes: dens varme i rørfølernes enhed (0.71.0) – stadig med varmt vand
                hd = getattr(s, "heat_days", None) or {}
                if hd and not (hd.get(dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()) or {}).get("ok", True):
                    q, q_src = None, None
                out[sid].append(Hour(
                    ts=ts, q=q, q_src=q_src, e=e, t_out=t_out,
                    t_in=sum(tin) / len(tin) if tin and len(tin) >= max(1, len(indoor) // 2) else None,
                    t_flow=val(s.eid(CONF_FLOW), "mean"), t_ret=val(s.eid(CONF_RETURN), "mean"),
                    comp=sc.get("comp"), dhw=sc.get("dhw"), defrost=sc.get("df_n"), 
                    wind=c.get("ws"), wind_u=c.get("wu"), wind_v=c.get("wv"), cloud=c.get("cc"), uv=c.get("uv"), humidity=c.get("rh"),
                    t_plant=val(plant, "mean"),
                ))
        # Varmecentralens snit de seneste 7 døgn (planen regner med det, fordi rummet ændrer sig langsomt)
        week = [_num((rows[ts].get(plant) or {}).get("mean")) for ts in sorted(rows)[-168:]] if plant else []
        week = [v for v in week if v is not None]
        self.plant_week = round(sum(week) / len(week), 2) if week else None
        # Målefejl (spring i måleren) sorteres fra
        return {sid: [h for h in hs if not ((h.q or 0) > 15 or (h.e or 0) > 8 or (h.q or 0) < -0.5)] for sid, hs in out.items()}

    def heat_factor(self, s: SourceState, fit: Fit | None = None) -> float:
        """Én varmeenhed (0.71.0, se ``HEAT_UNIT_*``): det, varmemålerens varme – og COP-modellen, der er lært af den – ganges
        med for at stå i timernes enhed (rørfølernes). ``fit``: nattens eget bud, ellers det godkendte tal. 1 uden rørfølere
        og før tallet er lært."""
        if not self._pipes(s):
            return 1.0
        v = fit.value if fit is not None and fit.value is not None else (s.accepted.get("heat_unit") or {}).get("value")
        return float(min(HEAT_UNIT_RANGE[1], max(HEAT_UNIT_RANGE[0], v))) if v else 1.0

    def _good_slots(self, s: SourceState) -> list[Slot]:
        """Kildens portioner i stabil drift – uden dage med brud i varmemålingen (0.71.0, ``heat_days``): dér er en af
        målekæderne forkert, så dagens portioner tæller ikke i COP-modellen, ligesom dagens timer ikke tæller i resten af
        læringen."""
        hd = getattr(s, "heat_days", None) or {}
        day = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
        return [Slot(int(k), *v) for k, v in s.slots.items() if not hd or (hd.get(day(int(k))) or {}).get("ok", True)]

    def _good_starts(self, s: SourceState) -> list[list[float]]:
        """Kildens målte starter – uden dage med brud i varmemålingen (som ``_good_slots``)."""
        hd = getattr(s, "heat_days", None) or {}
        day = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
        return [v for k, v in s.starts.items() if not hd or (hd.get(day(int(k))) or {}).get("ok", True)]

    def _steady_sync(self, s: SourceState) -> tuple[Fit, Fit, list[list[float]], dict[str, list[float]], Fit | None]:
        """5-minutters portioner fra de seneste 14 dage lægges til de gemte; COP regnes på alle. Derefter i svaret: løftet
        (fremløbsmål − retur) → effekt for de portioner, hvor returen og målet kendes (tom uden returføler eller mål), de
        målte starter og – for en kilde med rørfølere – COP-modellen i planens egen varmeenhed (0.76.0, ellers None)."""
        heat, el, flow, comp_id = s.eid(CONF_HEAT), s.eid(CONF_ELECTRICITY), s.eid(CONF_FLOW), s.eid(CONF_COMPRESSOR)
        out = self._id(CONF_OUTDOOR)
        if not (heat and el and out and flow and comp_id):
            note = "kræver varme, el, ude, fremløb og kompressor"
            return Fit(None, 0, note=note), Fit(None, 0, note=note), [], {}, None
        end = dt_util.utcnow()
        start = end - timedelta(days=BACKFILL_DAYS)
        ret_id = s.eid(CONF_RETURN)
        stats = statistics_during_period(self.hass, start, end, {heat, el, out, flow} | ({ret_id} if ret_id else set()), "5minute",
                                         {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        five: dict[int, dict[str, float | None]] = {}
        for stat_id, key, fld in ((heat, "q", "change"), (el, "e", "change"), (out, "t_out", "mean"), (flow, "t_flow", "mean")):
            for x in stats.get(stat_id, []):
                five.setdefault(int(_ts(x["start"])), {})[key] = _num(x.get(fld))
        ret5 = {int(_ts(x["start"])): v for x in (stats.get(ret_id, []) if ret_id else []) if (v := _num(x.get("mean"))) is not None}

        def ivs(key: str) -> list[tuple[float, float]]:
            eid = s.eid(key)
            if not eid:
                return []
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(eid, []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]
            return agg.intervals(ch, end.timestamp())

        comp, defrost, dhw = ivs(CONF_COMPRESSOR), ivs(CONF_DEFROST), ivs(CONF_DHW)

        def series(eid: str | None, conv: Callable[[float | None], float | None] | None = None) -> list[tuple[float, float | None]]:
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True,
                                                 significant_changes_only=False, no_attributes=True) if eid else {}
            pts = [(max(x.last_updated, start).timestamp(), _num(x.state)) for x in res.get(eid, []) if isinstance(x, State)]
            # korte udfald (følere, der melder sig ud i sekunder) broes, så de ikke koster hele portionen
            return agg.bridge([(t, conv(v)) for t, v in pts] if conv else pts)

        def unit_of(eid: str | None) -> str:
            return str(getattr(self.hass.states.get(eid or ""), "attributes", {}).get("unit_of_measurement") or "").strip().lower()

        # Portionens varme i planens enhed (0.76.0): rørfølerne minut for minut, når kilden har dem (også efter stoppet,
        # hvor pumpen flytter rørenes varme ind – det bruger startens pris). Og kontrolmålingen: en energimåler i
        # gulvkredsen, regnet af dens egne tællere. Begge er tillæg – mangler de, står portionen med varmemålerens varme alene
        q5: dict[int, float | None] = {}
        qr5: dict[int, float | None] = {}
        pipes = self._pipes(s)
        try:
            if pipes:
                unit = unit_of(s.eid(CONF_FLOW_RATE))
                q5 = agg.heat_by_slot(series(s.eid(CONF_FLOW_RATE), lambda v: flow_lpm(v, unit)), series(s.eid(CONF_PIPE_HP_OUT)),
                                      series(s.eid(CONF_PIPE_HP_IN)), start.timestamp(), end.timestamp(), 300,
                                      WATER_KJ_PER_L_K, HEAT_FLOW_MIN_LPM)
            if (ve := s.eid(CONF_LOOP_METER_VOLUME)) and (de := s.eid(CONF_LOOP_METER_DT)):
                litres = 1000.0 if unit_of(ve) in ("m³", "m3") else 1.0
                qr5 = agg.meter_heat_by_slot(series(ve, lambda v: None if v is None else v * litres), series(de),
                                             start.timestamp(), end.timestamp(), 300, WATER_KJ_PER_L_K, LOOP_METER_FRESH_S)
        except Exception:  # noqa: BLE001 – et tillæg; kalibreringen må ikke vælte på det
            _LOGGER.debug("%s: portionernes varme i planens enhed kunne ikke regnes", s.name, exc_info=True)
        for sl in steady_slots(five, comp, defrost, dhw):
            qp, qr = q5.get(sl.ts), qr5.get(sl.ts)
            s.slots[str(sl.ts)] = [round(sl.q, 4), round(sl.e, 4), round(sl.t_out, 2), round(sl.t_flow, 2), sl.run_min,
                                   None if qp is None else round(qp, 4), None if qr is None else round(qr, 4)]
        good = self._good_slots(s)
        steady = fit_cop_steady(good)
        # Planens COP-model (0.76.0): samme tilpasning, men på portionernes varme i planens enhed – så bruges den, som den
        # er, uden omregning med ét fælles forhold (forholdet mellem de to målinger er ikke det samme ved alle effekter)
        in_plan = [replace(x, q=x.qp) for x in good if x.qp is not None and x.qp > 0] if pipes else []
        plan_fit = fit_cop_steady(in_plan) if pipes else None
        lift: list[list[float]] = []
        try:
            # Løftet → effekt bruges mod planens varme: i timernes enhed (rørfølernes), ikke varmemålerens – portionens egen
            # måling i den enhed, når den findes, ellers varmemålerens omregnet
            hu = self.heat_factor(s, getattr(s, "heat_unit", None))
            lift = fit_lift([replace(x, q=x.qp if x.qp is not None and x.qp > 0 else x.q * hu) for x in good if x.ts in ret5],
                            ret5, self._target_series_sync(s, start, end))
        except Exception:  # noqa: BLE001 – løftet er et tillæg; kalibreringen må ikke vælte på det
            _LOGGER.debug("%s: løftet kunne ikke læres", s.name, exc_info=True)
        starts: dict[str, list[float]] = {}
        try:
            # Hvad en start koster (0.75.0): opstart og efterløb mod kørslens egen stabile drift. Varmen i planens enhed:
            # rørfølernes minut for minut (også efter stoppet, hvor pumpen flytter rørenes varme ind), ellers varmemålerens
            e5 = {t: r.get("e") for t, r in five.items()}
            starts = {str(k): v for k, v in start_runs(q5 if pipes else {t: r.get("q") for t, r in five.items()},
                                                       e5, comp, defrost, dhw, end.timestamp()).items()}
        except Exception:  # noqa: BLE001 – startens pris er et tillæg; kalibreringen må ikke vælte på den
            _LOGGER.debug("%s: startens pris kunne ikke måles", s.name, exc_info=True)
        return steady, fit_cop_loss(steady, five, comp, defrost, dhw), lift, starts, plan_fit

    def _target_series_sync(self, s: SourceState, start: datetime, end: datetime) -> list[tuple[float, float]]:
        """Fremløbsmålet, som det har stået i varmepumpen: trinserie [(tid, °C)] fra historikken (climate: attributten
        temperature; tal-entitet: tilstanden). Tom uden mål-entitet."""
        eid = s.conf.get(CONF_FLOW_TARGET)
        if not eid:
            return []
        res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
        out: list[tuple[float, float]] = []
        for x in res.get(eid, []):
            if not isinstance(x, State) or x.state in ("unknown", "unavailable"):
                continue
            v = _num(x.attributes.get("temperature")) if eid.startswith("climate.") else _num(x.state)
            if v is not None and (not out or out[-1][1] != v):
                out.append((x.last_updated.timestamp(), float(v)))
        return out

    def _source_input(self, s: SourceState, h: Hour) -> float | None:
        """Hvad en varmekilde gav huset i timen: varme hvis den måles (uden varmt vand), ellers el."""
        if h.q_src == "rør":  # rørfølernes varme er allerede uden varmt vand (0.62.0)
            return max(h.q, 0.0) if h.q is not None else None
        if s.eid(CONF_HEAT):
            if h.q is None:
                return None
            return max(h.q, 0.0) * (1 - min(h.dhw or 0.0, 60.0) / 60)
        return None if h.e is None else max(h.e, 0.0)

    def _label(self, eid: str) -> str:
        """Læsbart navn på en føler: rummets navn, hvis føleren er et rum, ellers entitetens navn."""
        for r in self.rooms_cfg:
            if r["key"] == eid and r["name"]:
                return r["name"]
        st = self.hass.states.get(eid)
        return st.name if st else eid

    def _rooms_fit(self, hours_by_source: dict[str, list[Hour]], keep: dict[str, list[RoomHour]] | None = None,
                   gains: dict[str, dict[str, Any]] | None = None, since: float | None = None) -> dict[str, Fit]:
        """Én model pr. rum med alle varmekilder som input. Timer med udluftning i rummet udelades.

        ``keep`` får rummenes timer med, så en model, vagten beholder, kan afprøves bagefter. ``gains`` får hver luft-luft-
        kildes varme pr. kWh el efter udetemperaturen (0.71.0, se ``_out_gains``) – rummenes modeller regnes med den.

        ``since`` (0.83.0): vinduets start, når ``hours_by_source`` rækker længere tilbage. Alt regnes som før af vinduet –
        men hvert rum må lære af en længere historik, når den forudsiger de seneste døgn bedre (``pick_history``)."""
        if not self.sources:
            return {}
        idx = {sid: {h.ts: h for h in hs} for sid, hs in hours_by_source.items()}
        first = next(iter(self.sources))
        base = hours_by_source.get(first, [])
        run_keys = {x.name for x in self.sources.values() if x.kind != SOURCE_HYDRONIC}
        data: dict[str, list[RoomHour]] = {}
        for room in self.rooms_cfg:
            eid = room["key"]
            # Rummet lærer af sin egen varmekilde og de valgte ekstra kilder; uden valg af alle kilder.
            # (Kilder der kører på samme tider kan ikke skilles ad af data alene.)
            if room.get("source") in self.sources:
                allowed = {room["source"], *[x for x in room.get("extra_sources") or [] if x in self.sources]}
            else:
                allowed = set(self.sources)
            rh = []
            for h in base:
                c = self.collected.get(str(h.ts), {})
                inputs = {s.name: self._source_input(s, idx[sid].get(h.ts) or Hour(ts=h.ts)) for sid, s in self.sources.items() if sid in allowed}
                rt = self._room_t.get(h.ts) or {}
                nb = {self._label(n): rt.get(n) for n in room.get("neighbours") or []}
                rh.append(RoomHour(ts=h.ts, t_room=rt.get(eid), t_out=h.t_out, sun=sun_factor(h),
                                   aired=eid in (c.get("air") or []), inputs=inputs, neighbours=nb or None, wind=c.get("ws")))
            data[eid] = rh
        full = data
        if since is not None:
            hours_by_source = {sid: [h for h in hs if h.ts >= since] for sid, hs in hours_by_source.items()}
            data = {eid: [h for h in rh if h.ts >= since] for eid, rh in full.items()}
        og = self._out_gains(hours_by_source, data, run_keys)
        if gains is not None:
            gains.update(og)
        by_name = {self.sources[sid].name: (g["gain"], g["ref"]) for sid, g in og.items()}
        out: dict[str, Fit] = {}
        for room in self.rooms_cfg:
            eid = room["key"]
            rh = data[eid]
            use, hist = rh, None
            if since is not None and len(full[eid]) > len(rh):
                try:
                    use, hist = pick_history(full[eid], partial(fit_room, run_keys=run_keys, out_gain=by_name or None),
                                             int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS) * 24, ROOM_HOLD_DAYS * 24)
                except Exception:  # noqa: BLE001 – valget af historik må ikke vælte kalibreringen: så gælder vinduet
                    _LOGGER.debug("%s: historikkens længde kunne ikke afprøves", room.get("name"), exc_info=True)
                if hist is None:
                    use = rh
            out[eid] = fit_room(use, run_keys=run_keys, out_gain=by_name or None)
            if hist is not None:
                out[eid].extra["historik"] = hist
            if keep is not None:
                keep[eid] = rh
            # (0.88.0) Den samme model lært uden de seneste døgn og afprøvet på dem: det, vagten på ±10 % måler en ny model
            # mod, før den holder den forrige (se ``async_calibrate``)
            if out[eid].value is not None and use:
                cut = use[-1].ts - ROOM_HOLD_DAYS * 86400
                try:
                    f_tr = fit_room([h for h in use if h.ts < cut], run_keys=run_keys, out_gain=by_name or None)
                    v_tr = validate_room([h for h in rh if h.ts >= cut], f_tr) if f_tr.value is not None else None
                except Exception:  # noqa: BLE001 – afprøvningen må ikke vælte kalibreringen
                    v_tr = None
                if v_tr is not None:
                    out[eid].extra["afprøvet_uden"] = {"rmse": v_tr["rmse"], "n": v_tr["n"], "fra": cut}
            # Ærlig præcision: modellen afprøvet 6 timer frem med målt tilførsel, som planen og tjekket bruger den
            if (val := validate_room(rh, out[eid])) is not None:
                out[eid].extra["validated_6h_k"] = val["rmse"]
                out[eid].extra["validated_bias_6h_k"] = val["bias"]
                if off := val.get("off"):
                    # Afprøvet i vinduer uden varme (fx røde perioder): her viser det sig, om den gratis varme er reel
                    out[eid].extra.update(validated_off_6h_k=off["rmse"], validated_off_bias_6h_k=off["bias"], validated_off_windows=off["n"])
                out[eid].extra["validated_windows"] = val["n"]
        return out

    def _out_gains(self, hours_by_source: dict[str, list[Hour]], data: dict[str, list[RoomHour]],
                   run_keys: set[str]) -> dict[str, dict[str, Any]]:
        """Hver luft-luft-kildes varme pr. kWh el efter udetemperaturen (0.71.0): {kilde-id: {gain, ref, data_share, …}}.

        Referencen er den udetemperatur, kildens el er brugt ved (vægtet med el). Hvert af kildens egne rum giver et skøn
        (``fit_room`` med ``probe``), og ``pool_out_gain`` vejer dem sammen med standardtallet. En kilde uden el i
        perioden får intet tal (faktoren er så 1)."""
        out: dict[str, dict[str, Any]] = {}
        for sid, s in self.sources.items():
            if s.kind == SOURCE_HYDRONIC or s.eid(CONF_HEAT):
                continue  # kun kilder, der måles på el: en målt varme har allerede udetemperaturen i sig
            pts = [(v, h.t_out) for h in hours_by_source.get(sid, [])
                   if h.t_out is not None and (v := self._source_input(s, h)) is not None and v > 0]
            tot = sum(v for v, _t in pts)
            if tot <= 0:
                continue
            ref = round(sum(v * t for v, t in pts) / tot, 2)
            probes: dict[str, dict[str, float]] = {}
            for room in self.rooms_cfg:
                if room.get("source") != sid or room["key"] not in data:
                    continue
                try:
                    f = fit_room(data[room["key"]], run_keys=run_keys, probe={s.name: ref})
                except Exception:  # noqa: BLE001 – et rums skøn må ikke vælte kalibreringen: så tæller rummet ikke med
                    _LOGGER.debug("%s: skøn over varme pr. kWh el efter ude kunne ikke regnes", room.get("name"), exc_info=True)
                    continue
                if f.value is not None and (pr := (f.extra.get("out_probe") or {}).get(s.name)):
                    probes[room["name"] or room["key"]] = pr
            out[sid] = {**pool_out_gain([(p["gain"], p["se"]) for p in probes.values()]), "ref": ref,
                        "room_probes": {k: {"pct_pr_grad": round(100 * p["gain"], 1), "usikkerhed": round(100 * p["se"], 1)}
                                        for k, p in probes.items()}}
        return out

    def _room_heat(self, hours_by_source: dict[str, list[Hour]]) -> dict[str, dict[str, Any]]:
        """Hver vandbåren varmekildes varme fordelt på dens rum time for time efter (kredsstørrelse ×
        minutter åben mens kompressoren kørte). Altid åbne kredse tæller med alle kompressorminutter."""
        out: dict[str, dict[str, Any]] = {}
        for sid, src in self.sources.items():
            if src.kind != SOURCE_HYDRONIC:
                continue
            rooms = [r for r in self.rooms_cfg if (r["valve"] or r["always_open"]) and self.room_source(r) is src]
            if rooms:
                out.update(self._split_heat(src, rooms, hours_by_source.get(sid, [])))
        return out

    def _split_heat(self, hyd: SourceState, rooms: list[dict[str, Any]], hours: list[Hour]) -> dict[str, dict[str, Any]]:
        day_of = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
        today = dt_util.now().date()
        days7 = {(today - timedelta(days=i)).isoformat() for i in range(1, 8)}
        yday = (today - timedelta(days=1)).isoformat()
        acc = {r["key"]: {"week": 0.0, "yday": 0.0, "open_h": 0.0, "drops": 0, "days": set()} for r in rooms}
        weight = {r["key"]: r["weight"] for r in rooms}
        valve_seen = False
        for h in hours:
            c = self.collected.get(str(h.ts), {})
            if "vchk" not in c and any(r["valve"] for r in rooms):
                continue
            valve_seen = True
            d = day_of(h.ts)
            if d in days7:
                for r in rooms:
                    acc[r["key"]]["days"].add(d)
            if d not in days7 or not h.q or h.q <= 0 or (h.dhw or 0) > 0:
                continue
            comp = (hyd.collected.get(str(h.ts)) or {}).get("comp", 60.0)
            w = {r["key"]: r["weight"] * (comp if r["always_open"] else (c.get("v") or {}).get(r["key"], 0.0)) for r in rooms}
            tot = sum(w.values())
            for k, v in w.items():
                share = h.q * v / tot if tot > 0 else 0.0
                acc[k]["week"] += share
                acc[k]["open_h"] += v / weight[k] / 60
                if d == yday:
                    acc[k]["yday"] += share
        # brat afkøling (døre, udluftning) pr. døgn ud fra opsamlerens markeringer
        for k, v in self.collected.items():
            if day_of(int(k)) not in days7:
                continue
            for eid in v.get("air") or []:
                prev = self.collected.get(str(int(k) - 3600), {})
                if eid in acc and eid not in (prev.get("air") or []):
                    acc[eid]["drops"] += 1
        tot_week = sum(a["week"] for a in acc.values())
        return {
            k: {"kwh_per_day": round(a["week"] / max(1, len(a["days"])), 2), "yesterday_kwh": round(a["yday"], 2),
                "share_pct": round(a["week"] / tot_week * 100, 1) if tot_week > 0 else None,
                "open_hours_per_day": round(a["open_h"] / max(1, len(a["days"])), 1),
                "sudden_drops_per_day": round(a["drops"] / max(1, len(a["days"])), 1), "days": len(a["days"]),
                "valve_data": valve_seen, "source": hyd.name}
            for k, a in acc.items()
        }

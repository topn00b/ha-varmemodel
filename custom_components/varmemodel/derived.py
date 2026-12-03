"""Det, Varmemodel selv regner af de rå følere – en del af koordinatoren (0.53.0).

Brugeren 30/11-2026: »selve varmemodellen skal kunne stå af sig selv, kun tilføjet data og entities« – og »det er
ligemeget om det er en kontrol via modbus/esp-32/cloud service/API«. Det, dashboardet før viste fra husets egne skabeloner,
regnes nu her af de valgte entiteter (uanset hvordan de kommer ind i Home Assistant):

- varmen af flow × ΔT (varmeeffekt i kW og varme i kWh) – når der ikke er en varmemåler
- fremløbet ved varmt vand og fremløbet over tanken (den seneste kørsel)
- varmeprisen pr. kWh varme: timens elpris ÷ Varmemodels egen lærte COP for timen
- udluftningsrådet af rummenes fugt, udeluftens fugt, varmeprisen og rød pris
- luft-luft-enhedens afrimninger i dag (af effekten – enheden melder dem ikke selv)
"""

from __future__ import annotations

from datetime import datetime, timedelta
import math
import statistics
import time
from typing import Any

from homeassistant.util import dt as dt_util

from .common import SourceState, _num
from .const import (
    AIRING_DROP_G,
    AIRING_GAIN_NOW,
    AIRING_GAIN_SOON,
    AIRING_KWH_PER_K,
    AIRING_RED_MARGIN,
    AIRING_RH_NOW,
    AIRING_RH_SOON,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW,
    CONF_DHW_TARGET,
    CONF_DHW_TEMP,
    CONF_FLOW,
    CONF_ELECTRICITY,
    CONF_FLOW_RATE,
    CONF_LOOP_METER_DT,
    CONF_LOOP_METER_ENERGY,
    CONF_LOOP_METER_VOLUME,
    LOOP_METER_FRESH_S,
    CONF_OUTDOOR,
    CONF_PIPE_HP_IN,
    CONF_PIPE_HP_OUT,
    CONF_PUMP_RUNNING,
    CONF_RETURN,
    CONF_WEATHER,
    HEAT_FLOW_MIN_LPM,
    HEAT_MAX_STEP_S,
    SOURCE_HYDRONIC,
    WATER_KJ_PER_L_K,
)


def abs_humidity(t: float, rh: float) -> float:
    """Luftens absolutte fugt (g/m³) ved temperaturen t (°C) og den relative fugt rh (%) – Magnus-formlen."""
    return 216.7 * (rh / 100 * 6.112 * math.exp(17.62 * t / (243.12 + t))) / (273.15 + t)


def flow_lpm(value: float | None, unit: str | None) -> float | None:
    """Flowet i liter pr. minut, uanset om føleren måler L/min, L/h eller m³/h."""
    if value is None:
        return None
    u = (unit or "L/min").replace(" ", "").lower()
    if u in ("l/h", "lph"):
        return value / 60.0
    if u in ("m³/h", "m3/h"):
        return value * 1000.0 / 60.0
    return value


def airing_advice(rh: float | None, gain: float | None, since_min: float, red: bool, margin: float | None) -> str:
    """Udluftningsrådet (samme regler som husets skabelon fra 21/11-2026): ukendt, luftet, luft_ud, vent, fugtig_ude eller ok."""
    if rh is None or gain is None:
        return "ukendt"
    if since_min < 60:
        return "luftet"
    if rh >= AIRING_RH_NOW and gain >= AIRING_GAIN_NOW:
        return "luft_ud"
    if since_min < 180:
        return "luftet"
    if rh >= AIRING_RH_SOON and gain >= AIRING_GAIN_SOON:
        return "vent" if red and margin is not None and margin < AIRING_RED_MARGIN else "luft_ud"
    if rh >= AIRING_RH_SOON:
        return "fugtig_ude"
    return "ok"


def _f1(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


class Derived:
    """Varmemodels egne afledte målinger (blandes ind i koordinatoren)."""

    # ------------------------------------------------------------------ varmen af flow × ΔT
    def heat_kw_now(self, s: SourceState) -> float | None:
        """Varmeeffekten nu (kW varme) = flow (L/min) ÷ 60 × 4,186 × (fremløb − retur). 0, når pumpen står eller flowet er
        under HEAT_FLOW_MIN_LPM; negativ under en afrimning (varmen tages fra vandet). None uden flow eller temperaturer."""
        fe = s.eid(CONF_FLOW_RATE)
        if not fe:
            return None
        st = self.hass.states.get(fe)
        lpm = flow_lpm(self._state_num(fe), st.attributes.get("unit_of_measurement") if st else None)
        t_out, t_in = self._state_num(s.eid(CONF_FLOW) or ""), self._state_num(s.eid(CONF_RETURN) or "")
        if lpm is None or t_out is None or t_in is None:
            return None
        pump = s.eid(CONF_PUMP_RUNNING)
        if pump and ((ps := self.hass.states.get(pump)) is None or ps.state != "on"):
            return 0.0
        if lpm < HEAT_FLOW_MIN_LPM:
            return 0.0
        return round(lpm / 60.0 * WATER_KJ_PER_L_K * (t_out - t_in), 3)

    def heat_tick(self, s: SourceState, now: float | None = None) -> None:
        """Varmen lægges sammen (venstre sum, som Home Assistants integrationshjælper): effekten fra sidste gang × tiden siden,
        højst HEAT_MAX_STEP_S – et hul i målingerne (fx en genstart) tæller ikke som drift."""
        now = time.time() if now is None else now
        st = self.air.setdefault(f"heatflow:{s.sid}", {})
        kw = self.heat_kw_now(s)
        t0, k0 = _num(st.get("t")), _num(st.get("kw"))
        if t0 is not None and k0 is not None:
            dt = min(max(0.0, now - t0), HEAT_MAX_STEP_S)
            st["total"] = round(float(st.get("total") or 0.0) + k0 * dt / 3600.0, 5)
        # Rørfølernes varme som tæller (0.62.0, opvarmningens loft måler effekten af den): kun mens kompressoren kører eller
        # afrimer, som COP-sammenligningen
        kr0 = _num(st.get("kw_rør"))
        if t0 is not None and kr0 is not None:
            st["rør"] = round(float(st.get("rør") or 0.0) + kr0 * min(max(0.0, now - t0), HEAT_MAX_STEP_S) / 3600.0, 5)
        kr = self.central_kw_now(s)
        st["kw_rør"] = None if kr is None else (0.0 if self._producing(s) is False else kr)
        st["t"], st["kw"] = now, kw
        self.cop_compare_tick(s, now)

    # ------------------------------------------------------------------ tre COP'er side om side (0.58.0, 0.59.0)
    def _lpm(self, s: SourceState) -> float | None:
        fe = s.eid(CONF_FLOW_RATE)
        if not fe:
            return None
        st = self.hass.states.get(fe)
        return flow_lpm(self._state_num(fe), st.attributes.get("unit_of_measurement") if st else None)

    def central_kw_now(self, s: SourceState) -> float | None:
        """Varmen af varmecentralens rørfølere ved varmepumpen (kW varme): varmepumpens flow × (rør ud − rør ind). Gælder,
        uanset om bypassen ved bufferen er åben – det er det vand, der går gennem varmepumpen. None uden rørfølere."""
        po, pi = s.eid(CONF_PIPE_HP_OUT), s.eid(CONF_PIPE_HP_IN)
        lpm = self._lpm(s)
        if not (po and pi) or lpm is None:
            return None
        to, ti = self._state_num(po), self._state_num(pi)
        if to is None or ti is None:
            return None
        if lpm < HEAT_FLOW_MIN_LPM:
            return 0.0
        return round(lpm / 60.0 * WATER_KJ_PER_L_K * (to - ti), 3)

    def meter_kw_now(self, s: SourceState) -> float | None:
        """Gulvkredsens energimåler (kW varme), kun når dens måling er frisk (et nyt telegram, ikke et genstartstal)."""
        m = self.loop_meter(s)  # type: ignore[attr-defined]
        return float(m["kw"]) if m and not m.get("gammel") and m.get("kw") is not None else None

    COP_KINDS = ("lg", "central", "måler")

    def meter_counters(self, s: SourceState) -> dict[str, Any] | None:
        """Energimålerens tællere (0.64.0): volumen i liter, energi i kWh, ΔT i K og telegrammets tid. None uden volumentæller.
        Tiden er None, når tallet kun er sat igen ved en genstart (ikke et nyt telegram)."""
        ve = s.eid(CONF_LOOP_METER_VOLUME)
        if not ve or (vs := self.hass.states.get(ve)) is None:
            return None
        v = _num(vs.state)
        if v is None:
            return None
        u = str(vs.attributes.get("unit_of_measurement") or "").strip().lower()
        v_l = v * 1000.0 if u in ("m³", "m3") else v
        t = max(vs.last_reported.timestamp() if getattr(vs, "last_reported", None) else 0.0, vs.last_updated.timestamp())
        if t < self._started + 60:  # type: ignore[attr-defined]
            t = None
        kwh = None
        if ee := s.eid(CONF_LOOP_METER_ENERGY):
            es = self.hass.states.get(ee)
            if es is not None and (e := _num(es.state)) is not None:
                eu = str(es.attributes.get("unit_of_measurement") or "").strip()
                kwh = e * 1000.0 if eu == "MWh" else e / 1000.0 if eu == "Wh" else e
        dtk = self._state_num(s.eid(CONF_LOOP_METER_DT) or "")
        if dtk is None:
            m = self.loop_meter(s)  # type: ignore[attr-defined]
            dtk = _num((m or {}).get("dt"))
        return {"v": v_l, "kwh": kwh, "dt": dtk, "t": t}

    def _meter_interval_tick(self, s: SourceState, st: dict[str, Any], now: float, el: float | None, dhw: bool) -> None:
        """Energimålerens varme mellem to telegrammer (0.64.0): litrene × ΔT (snit af de to telegrammer) × 4,186. Alt vand,
        der er løbet imellem, kommer med – ikke kun øjebliksbilledet. El for samme tidsrum. Intervaller med varmt vand eller
        længere end LOOP_METER_FRESH_S tæller ikke i COP'en; »q_alle« tæller alle intervaller til kontrollen mod energitælleren."""
        mc = self.meter_counters(s)
        if mc is None or mc["t"] is None:
            return
        mv = st.get("mv") or {}
        mv["vv"] = bool(mv.get("vv")) or dhw
        t0 = _num(mv.get("t"))
        if t0 is not None and mc["t"] <= t0:
            st["mv"] = mv
            return
        if t0 is not None and 0 < mc["t"] - t0 <= LOOP_METER_FRESH_S:
            v0, d0 = _num(mv.get("v")), _num(mv.get("dt"))
            dts = [x for x in (d0, mc["dt"]) if x is not None]
            if v0 is not None and dts and 0.0 <= mc["v"] - v0 < 5000.0:
                q = (mc["v"] - v0) * WATER_KJ_PER_L_K * max(0.0, sum(dts) / len(dts)) / 3600.0
                st["q_alle"] = round(float(st.get("q_alle") or 0.0) + q, 4)
                e0 = _num(mv.get("el"))
                de_ = el - e0 if el is not None and e0 is not None and 0.0 <= el - e0 < 5.0 else None
                if not mv["vv"] and de_ is not None:
                    a = st.setdefault("måler", {"q": 0.0, "e": 0.0, "min": 0.0})
                    a["q"] = round(float(a["q"]) + q, 4)
                    a["e"] = round(float(a["e"]) + de_, 4)
                    a["min"] = round(float(a["min"]) + (mc["t"] - t0) / 60.0, 1)
        if mc["kwh"] is not None and _num(st.get("m0")) is None:
            st["m0"] = mc["kwh"]
        if mc["kwh"] is not None:
            st["m1"] = mc["kwh"]
        st["mv"] = {"t": mc["t"], "v": mc["v"], "dt": mc["dt"], "el": el, "vv": dhw}

    def _producing(self, s: SourceState) -> bool | None:
        """Kompressoren kører eller afrimer. None uden kompressorføler."""
        ce = s.eid(CONF_COMPRESSOR)
        if not ce or (cs := self.hass.states.get(ce)) is None or cs.state not in ("on", "off"):
            return None
        if cs.state == "on":
            return True
        de = s.eid(CONF_DEFROST)
        return bool(de and (ds := self.hass.states.get(de)) is not None and ds.state == "on")

    def cop_compare_tick(self, s: SourceState, now: float | None = None) -> None:
        """Tre slags varme mod samme elmåler: varmepumpens egne følere, varmecentralens rørfølere og energimåleren. Hver COP
        regnes over de minutter, dens varme var kendt (el for de samme minutter). Minutter med varmt vand tælles ikke. Døgnet
        nulstilles ved midnat; gårsdagen gemmes."""
        now = time.time() if now is None else now
        st = self.air.setdefault(f"copcmp4:{s.sid}", {})
        loc = dt_util.as_local(dt_util.utc_from_timestamp(now))
        day = loc.date().isoformat()
        if st.get("day") != day:
            if st.get("day"):
                st["igår"] = {k: st.get(k) for k in ("day", "fra", "q_alle", "m0", "m1", *self.COP_KINDS)}
            # energitælleren: døgnet starter ved sidste kendte stand (m1), så tællerens døgn og den talte varme dækker det samme
            st.update({"day": day, "fra": loc.isoformat(timespec="minutes"), "q_alle": 0.0, "m0": st.get("m1"),
                       **{k: {"q": 0.0, "e": 0.0, "min": 0.0} for k in self.COP_KINDS}})
        el = self._state_num(s.eid(CONF_ELECTRICITY) or "")
        dhw = (de := s.eid(CONF_DHW)) is not None and (z := self.hass.states.get(de)) is not None and z.state == "on"
        t0, e0 = _num(st.get("t")), _num(st.get("el"))
        vol = bool(s.eid(CONF_LOOP_METER_VOLUME))
        if vol:
            self._meter_interval_tick(s, st, now, el, dhw)
        if t0 is not None and not st.get("vv"):
            dt = min(max(0.0, now - t0), HEAT_MAX_STEP_S)
            de_ = el - e0 if el is not None and e0 is not None and 0.0 <= el - e0 < 5.0 else None
            for k in self.COP_KINDS:
                if k == "måler" and vol:
                    continue  # 0.64.0: energimålerens varme tælles pr. telegram af volumentælleren
                kw = _num((st.get("kw") or {}).get(k))
                if kw is None or de_ is None:
                    continue
                a = st[k]
                a["q"] = round(float(a["q"]) + kw * dt / 3600.0, 4)
                a["e"] = round(float(a["e"]) + de_, 4)
                a["min"] = round(float(a["min"]) + dt / 60.0, 1)
        lg, central = self.heat_kw_now(s), self.central_kw_now(s)
        if self._producing(s) is False:
            # kompressoren står (og ingen afrimning): ingen varme laves – stillestående vand ved følerne er ikke varme
            lg, central = (0.0 if lg is not None else None), (0.0 if central is not None else None)
        st.update({"t": now, "vv": dhw, "kw": {"lg": lg, "central": central, "måler": self.meter_kw_now(s)}})
        if el is not None:
            st["el"] = el

    def cop_compare(self, s: SourceState) -> dict[str, Any] | None:
        """Til visning: i dag og i går – for hver slags varme kWh varme, kWh el, minutter og COP."""
        st = self.air.get(f"copcmp4:{s.sid}") or {}
        if s.kind != SOURCE_HYDRONIC or not st:
            return None

        def one(d: dict[str, Any] | None) -> dict[str, Any] | None:
            if not d:
                return None
            out: dict[str, Any] = {"dato": d.get("day"), "fra": d.get("fra")}
            for k in self.COP_KINDS:
                a = d.get(k) or {}
                e = float(a.get("e") or 0.0)
                out[k] = {"kwh_varme": round(float(a.get("q") or 0.0), 2), "kwh_el": round(e, 2), "minutter": round(float(a.get("min") or 0.0)),
                          "cop": round(float(a.get("q") or 0.0) / e, 2) if e >= 0.2 else None}
            # 0.64.0: energitællerens døgn mod den talte varme (alle intervaller, også med varmt vand)
            m0, m1 = _num(d.get("m0")), _num(d.get("m1"))
            if m0 is not None and m1 is not None and d.get("q_alle") is not None:
                out["tæller"] = {"kwh_varme": round(m1 - m0, 1), "talt": round(float(d.get("q_alle") or 0.0), 2)}
            return out if any(out[k]["cop"] is not None for k in self.COP_KINDS) else None

        m = self.loop_meter(s)  # type: ignore[attr-defined]
        return {"i_dag": one(st), "i_går": one(st.get("igår")), "nu_kw": st.get("kw"),
                # energimålerens sidste rigtige telegram – er det gammelt, er dens tal ikke et nutidsbillede
                "måler_sidst": dt_util.as_local(dt_util.utc_from_timestamp(m["t"])).isoformat(timespec="minutes") if m and m.get("t") else None,
                "måler_gammel": bool(m.get("gammel")) if m else None,
                "forklaring": {"lg": "varmepumpens egne følere: flow × (ud − ind), trin på ca. 0,8 K",
                               "central": "varmecentralens rørfølere ved varmepumpen: flow × (rør ud − rør ind)",
                               "måler": ("gulvkredsens energimåler: liter mellem to telegrammer × ΔT – alt vand, der er løbet imellem"
                                         if s.eid(CONF_LOOP_METER_VOLUME) else "gulvkredsens energimåler – kun minutter med et friskt telegram"),
                               "tæller": "energimålerens egen tæller (hele kWh) mod den talte varme – skal følges ad over et døgn"}}

    def heat_flow_state(self, s: SourceState) -> dict[str, Any]:
        st = self.air.get(f"heatflow:{s.sid}") or {}
        return {"kw": _num(st.get("kw")), "total": float(st.get("total") or 0.0)}

    # ------------------------------------------------------------------ varmt vand: fremløbet og fremløbet over tanken
    def dhw_flow_tick(self, s: SourceState, now: float | None = None) -> None:
        """Den seneste varmtvandskørsel: fremløbet og fremløbet over tanken, mens varmepumpen laver varmt vand (og ved stop),
        det højeste fremløb, start og slut og tallene ved slut. Imellem kørslerne står de sidste tal."""
        now = time.time() if now is None else now
        st = self.air.setdefault(f"dhwflow:{s.sid}", {})
        ds = self.hass.states.get(s.eid(CONF_DHW) or "")
        on = ds is not None and ds.state == "on"
        was = bool(st.get("on"))
        frem, tank = self._state_num(s.eid(CONF_FLOW) or ""), self._state_num(s.eid(CONF_DHW_TEMP) or "")
        iso = dt_util.as_local(dt_util.utc_from_timestamp(now)).isoformat()
        if on and not was:
            st.update(start=iso, slut=None, højeste=None, fremløb_ved_slut=None, tank_ved_slut=None)
        if on or was:
            if frem is not None:
                st["flow"] = round(frem, 1)
            if tank is not None:
                st["tank"] = round(tank, 1)
            if frem is not None and tank is not None:
                st["over"] = round(frem - tank, 1)
            if on and frem is not None:
                st["højeste"] = round(max(frem, _num(st.get("højeste")) or frem), 1)
        if was and not on:
            st.update(slut=iso, fremløb_ved_slut=frem, tank_ved_slut=tank)
        st["on"] = on

    def _dhw_flow_backfill_sync(self, s: SourceState, days: int = 7) -> dict[str, Any] | None:
        """Den seneste afsluttede varmtvandskørsel fra historikken (de rå følere) – så tallene står der med det samme, også før
        Varmemodel selv har set en kørsel (0.53.1: ellers var »Fremløb ved varmt vand« tom til næste kørsel)."""
        from homeassistant.components.recorder import history

        ds_e, fl_e, tk_e = s.eid(CONF_DHW), s.eid(CONF_FLOW), s.eid(CONF_DHW_TEMP)
        if not ds_e or not fl_e:
            return None
        end = dt_util.utcnow()
        res = history.get_significant_states(self.hass, end - timedelta(days=days), end, [e for e in (ds_e, fl_e, tk_e) if e],
                                             include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        runs: list[tuple[float, float]] = []
        cur: float | None = None
        for x in res.get(ds_e, []):
            t = x.last_changed.timestamp()
            if x.state == "on" and cur is None:
                cur = t
            elif x.state in ("off",) and cur is not None:
                runs.append((cur, t))
                cur = None
        if not runs:
            return None
        a, b = runs[-1]

        def series(e: str | None) -> list[tuple[float, float]]:
            return [(x.last_changed.timestamp(), v) for x in res.get(e or "", []) if (v := _num(x.state)) is not None]

        def at(ser: list[tuple[float, float]], t: float) -> float | None:
            v = None
            for ts, val in ser:
                if ts > t:
                    break
                v = val
            return v

        fl, tk = series(fl_e), series(tk_e)
        f_end, t_end = at(fl, b), at(tk, b)
        inside = [v for ts, v in fl if a <= ts <= b] + ([f_end] if f_end is not None else [])
        iso = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).isoformat()  # noqa: E731
        return {"start": iso(a), "slut": iso(b), "højeste": round(max(inside), 1) if inside else None,
                "flow": round(f_end, 1) if f_end is not None else None, "tank": round(t_end, 1) if t_end is not None else None,
                "over": round(f_end - t_end, 1) if f_end is not None and t_end is not None else None,
                "fremløb_ved_slut": f_end, "tank_ved_slut": t_end, "on": False, "fra_historik": True}

    async def async_dhw_flow_backfill(self) -> None:
        """Ved start: kilder uden en kendt varmtvandskørsel får den seneste fra historikken."""
        from homeassistant.components.recorder import get_instance

        for s in self.sources.values():
            st = self.air.get(f"dhwflow:{s.sid}") or {}
            if s.kind != SOURCE_HYDRONIC or st.get("slut") or st.get("on") or not s.eid(CONF_DHW) or not s.eid(CONF_FLOW):
                continue
            v = await get_instance(self.hass).async_add_executor_job(self._dhw_flow_backfill_sync, s)
            if v and not (self.air.get(f"dhwflow:{s.sid}") or {}).get("on"):
                self.air[f"dhwflow:{s.sid}"] = v

    def dhw_flow_state(self, s: SourceState) -> dict[str, Any]:
        st = dict(self.air.get(f"dhwflow:{s.sid}") or {})
        tg = s.eid(CONF_DHW_TARGET)
        st["mål"] = self._dhw_target_of(self.hass.states.get(tg)) if tg else None
        return st

    # ------------------------------------------------------------------ varmeprisen
    def heat_price(self, s: SourceState, now: float | None = None) -> dict[str, Any]:
        """Varmeprisen (kr pr. kWh varme) time for time: timens elpris ÷ Varmemodels lærte COP for timen (ved planens effekt,
        ellers den laveste, ved timens udetemperatur og med rimens faktor) – den COP, planen selv regner med."""
        now = time.time() if now is None else now
        rows = []
        for h in (self.plans.get(s.sid) or {}).get("hours") or []:
            cop, pr = _num(h.get("cop_ref")), _num(h.get("price"))
            if cop and cop > 0 and pr is not None and h["ts"] + 3600 > now:
                rows.append({"t": dt_util.as_local(dt_util.utc_from_timestamp(h["ts"])).strftime("%Y-%m-%dT%H"), "el": round(pr, 3),
                             "ude": h.get("t_out"), "cop": round(cop, 2), "varme": round(pr / cop, 3)})
        return {"now": rows[0]["varme"] if rows else None, "timer": rows}

    def heat_price_cheap(self) -> float | None:
        """Snittet af den billigste tredjedel af timernes varmepris (den første vandbårne kilde) – det, en udluftning koster."""
        s = next((x for x in self.sources.values() if x.kind == SOURCE_HYDRONIC), None)
        v = sorted(r["varme"] for r in self.heat_price(s)["timer"]) if s else []
        if not v:
            return None
        k = max(1, len(v) // 3)
        return sum(v[:k]) / k

    # ------------------------------------------------------------------ udluftningsrådet
    def airing_tick(self, now: float | None = None) -> None:
        """Udluftningsrådet hvert 5. min. af rummenes temperatur og fugt (rum med en fugtføler), udeluftens temperatur og fugt
        (vejrudsigten), gulvene, rød pris og varmeprisen. En udluftning registreres, når husets absolutte fugt (medianen af
        rummene – et bad med et brusebad flytter den ikke) falder mindst AIRING_DROP_G g/m³ på 30 min."""
        now = time.time() if now is None else now
        rooms = [r for r in self.rooms_cfg if r.get("humidity")]
        st = self.air.setdefault("airing", {})
        if not rooms:
            st.clear()
            return
        vals: list[tuple[str, float, float, float, float | None]] = []
        for r in rooms:
            t, rh = self._state_num(r["key"]), self._state_num(r["humidity"])
            if t is None or rh is None or not 0 < rh <= 100:
                continue
            fl = self.room_floor(r)
            vals.append((r["name"] or r["key"], t, rh, abs_humidity(t, rh), (t - fl) if fl is not None else None))
        w = self.hass.states.get(self.conf.get(CONF_WEATHER) or "")
        hu = _num(w.attributes.get("humidity")) if w else None
        tu = self._state_num(self.conf.get(CONF_OUTDOOR) or "")
        if tu is None and w is not None:
            tu = _num(w.attributes.get("temperature"))
        ude = abs_humidity(tu, hu) if tu is not None and hu is not None and 0 < hu <= 100 else None
        top = max(vals, key=lambda x: x[2]) if vals else None
        house = statistics.median([x[3] for x in vals]) if len(vals) >= 3 else None
        t_in = statistics.median([x[1] for x in vals]) if len(vals) >= 3 else None
        low = min((x for x in vals if x[4] is not None), key=lambda x: x[4], default=None)
        hist = [*(st.get("hist") or []), *([round(house, 2)] if house is not None else [])][-7:]
        drop = (max(hist[:-1]) - hist[-1]) if len(hist) >= 4 else 0.0
        last = dt_util.as_local(dt_util.utc_from_timestamp(now)).isoformat() if drop >= AIRING_DROP_G else st.get("sidst")
        since = (now - dt_util.parse_datetime(last).timestamp()) / 60 if last and dt_util.parse_datetime(last) else 9999.0
        red = self.zone_now() == "red" if hasattr(self, "zone_now") else False
        kwh = round(AIRING_KWH_PER_K * (t_in - tu), 1) if t_in is not None and tu is not None else 0.0
        cheap = self.heat_price_cheap()
        gain = (top[3] - ude) if top is not None and ude is not None else None
        advice = airing_advice(top[2] if top else None, gain, since, red, low[4] if low else None)
        kr = round(kwh * cheap, 1) if cheap is not None else None
        text = self._airing_text(advice, top, ude, kwh, kr, last, since, red, low, tu)
        st.update(hist=hist, sidst=last, raad=advice, tekst=text, rh=round(top[2]) if top else None, rum=top[0] if top else None,
                  inde_g=round(top[3], 1) if top else None, ude_g=round(ude, 1) if ude is not None else None, kwh=kwh, kr=kr,
                  gevinst=round(gain, 1) if gain is not None else None, laveste_margen=round(low[4], 1) if low else None,
                  laveste_rum=low[0] if low else None, rum_med_fugt=len(vals))

    @staticmethod
    def _airing_text(advice: str, top: Any, ude: float | None, kwh: float, kr: float | None, last: str | None,
                     since: float, red: bool, low: Any, tu: float | None) -> str:
        """Rådet som tekst til kortet (samme ordlyd som husets skabelon)."""
        if advice == "ukendt" or top is None:
            return "🪟 Udluftning: mangler fugtdata"
        tal = (f"Fugtigst: {top[0]} {int(top[2])} % · inde {_f1(top[3])} g/m³ · ude {_f1(ude) if ude is not None else '–'} g/m³")
        pris = f"koster ca. {_f1(kwh)} kWh varme" + (f" ≈ {_f1(kr)} kr" if kr is not None else "")
        if advice == "luft_ud":
            return f"**🪟 Luft ud: {'5' if (tu or 0) < 0 else '5–10'} min gennemtræk**{' (kort – rød pris)' if red else ''}\n{tal} · {pris}"
        if advice == "vent":
            return f"**🪟 Vent med at lufte ud** til rød er slut: {low[0]} er kun {_f1(low[4])} °C over gulvet.\n{tal}"
        if advice == "luftet":
            ts = dt_util.parse_datetime(last) if last else None
            nxt = dt_util.as_local(datetime.fromtimestamp(ts.timestamp() + 3 * 3600, tz=ts.tzinfo)).strftime("%H:%M") if ts else "–"
            at = dt_util.as_local(ts).strftime("%H:%M") if ts else "–"
            return (f"🪟 Luftet ud kl. {at} – næste tidligst kl. {nxt}{' (eller før, hvis fugten når 70 %)' if since >= 60 else ''}\n{tal}")
        if advice == "fugtig_ude":
            return f"🪟 Fugtigt inde ({int(top[2])} % i {top[0]}), men udeluften er også fugtig – udluftning hjælper ikke meget\n{tal}"
        return f"🪟 Fugt normal for årstiden ({int(top[2])} % i {top[0]}) – ingen grund til at lufte ud"

    # ------------------------------------------------------------------ luft-luft: afrimninger i dag
    def air_defrosts_today(self, s: SourceState, now: float | None = None) -> dict[str, Any]:
        """Luft-luft-enhedens afrimninger i dag (siden midnat), læst af effekten (``power_defrosts``): antal, tidspunkter og
        den seneste. Enheden melder dem ikke selv; uden effektmåler er der ingen tal."""
        now = time.time() if now is None else now
        d = (self.air.get(s.sid) or {}).get("defrost") or {}
        midnight = dt_util.start_of_local_day(dt_util.as_local(dt_util.utc_from_timestamp(now))).timestamp()
        lst = [x for x in d.get("list") or [] if x and x[0] >= midnight]
        times = [dt_util.as_local(dt_util.utc_from_timestamp(x[0])).strftime("%H:%M") for x in lst]
        return {"n": len(lst) if d else None, "tider": times, "seneste": times[-1] if times else None}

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
    CONF_DHW,
    CONF_DHW_TARGET,
    CONF_DHW_TEMP,
    CONF_FLOW,
    CONF_ELECTRICITY,
    CONF_FLOW_RATE,
    CONF_LOOP_RETURN,
    CONF_LOOP_SUPPLY,
    CONF_OUTDOOR,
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
        st["t"], st["kw"] = now, kw
        self.cop_compare_tick(s, now)

    # ------------------------------------------------------------------ to COP'er side om side (0.58.0)
    def manifold_kw_now(self, s: SourceState) -> tuple[float | None, str | None]:
        """Varmen målt ved fordeleren (kW varme) og hvor den kommer fra: varmemålerens effekt, når dens måling er frisk – ellers
        varmepumpens flow × (fordelerens fremløb − retur), hvilket kun passer, når alt vandet går gennem gulvkredsen (lukket
        T-stykke mod bufferen). (None, None) uden følere."""
        m = self.loop_meter(s)  # type: ignore[attr-defined]
        if m and not m.get("gammel") and m.get("kw") is not None:
            return float(m["kw"]), "varmemåler"
        fe, sup, ret = s.eid(CONF_FLOW_RATE), s.eid(CONF_LOOP_SUPPLY), s.eid(CONF_LOOP_RETURN)
        if not (fe and sup and ret):
            return None, None
        st = self.hass.states.get(fe)
        lpm = flow_lpm(self._state_num(fe), st.attributes.get("unit_of_measurement") if st else None)
        ts, tr = self._state_num(sup), self._state_num(ret)
        if lpm is None or ts is None or tr is None:
            return None, None
        if lpm < HEAT_FLOW_MIN_LPM:
            return 0.0, "fordeler"
        return round(lpm / 60.0 * WATER_KJ_PER_L_K * (ts - tr), 3), "fordeler"

    def cop_compare_tick(self, s: SourceState, now: float | None = None) -> None:
        """Samme el, samme minutter, to slags varme: varmepumpens egne følere (flow × ud − ind) og fordeleren (varmemåleren eller
        flow × fordelerens ΔT). Rumvarme alene – minutter med varmt vand tælles ikke. Døgnet nulstilles ved midnat; gårsdagen
        gemmes."""
        now = time.time() if now is None else now
        st = self.air.setdefault(f"copcmp:{s.sid}", {})
        day = dt_util.as_local(dt_util.utc_from_timestamp(now)).date().isoformat()
        if st.get("day") != day:
            if st.get("day") and float(st.get("e") or 0.0) > 0.2:
                st["igår"] = {k: st.get(k) for k in ("day", "fra", "e", "q_lg", "q_fd", "min_måler", "min_fordeler")}
            st.update({"day": day, "fra": dt_util.as_local(dt_util.utc_from_timestamp(now)).isoformat(timespec="minutes"),
                       "e": 0.0, "q_lg": 0.0, "q_fd": 0.0, "min_måler": 0.0, "min_fordeler": 0.0})
        el = self._state_num(s.eid(CONF_ELECTRICITY) or "")
        dhw = (de := s.eid(CONF_DHW)) is not None and (z := self.hass.states.get(de)) is not None and z.state == "on"
        t0 = _num(st.get("t"))
        if t0 is not None and not st.get("vv"):
            dt = min(max(0.0, now - t0), HEAT_MAX_STEP_S)
            k_lg, k_fd = _num(st.get("kw_lg")), _num(st.get("kw_fd"))
            if k_lg is not None and k_fd is not None:
                st["q_lg"] = round(float(st["q_lg"]) + k_lg * dt / 3600.0, 4)
                st["q_fd"] = round(float(st["q_fd"]) + k_fd * dt / 3600.0, 4)
                key = "min_måler" if st.get("kilde") == "varmemåler" else "min_fordeler"
                st[key] = round(float(st[key]) + dt / 60.0, 1)
                e0 = _num(st.get("el"))
                if el is not None and e0 is not None and 0.0 <= el - e0 < 5.0:
                    st["e"] = round(float(st["e"]) + (el - e0), 4)
        k_fd, kilde = self.manifold_kw_now(s)
        st.update({"t": now, "kw_lg": self.heat_kw_now(s), "kw_fd": k_fd, "kilde": kilde, "vv": dhw})
        if el is not None:
            st["el"] = el

    def cop_compare(self, s: SourceState) -> dict[str, Any] | None:
        """Sammenligningen til visning: i dag og i går, hver med kWh el og begge COP'er."""
        st = self.air.get(f"copcmp:{s.sid}") or {}

        def one(d: dict[str, Any] | None) -> dict[str, Any] | None:
            if not d or float(d.get("e") or 0.0) < 0.2:
                return None
            e = float(d["e"])
            return {"dato": d.get("day"), "fra": d.get("fra"), "kwh_el": round(e, 2),
                    "lg_kwh_varme": round(float(d.get("q_lg") or 0.0), 2), "lg_cop": round(float(d.get("q_lg") or 0.0) / e, 2),
                    "fordeler_kwh_varme": round(float(d.get("q_fd") or 0.0), 2),
                    "fordeler_cop": round(float(d.get("q_fd") or 0.0) / e, 2),
                    "minutter_varmemåler": round(float(d.get("min_måler") or 0.0)),
                    "minutter_fordeler_følere": round(float(d.get("min_fordeler") or 0.0))}

        if s.kind != SOURCE_HYDRONIC or not st:
            return None
        return {"i_dag": one(st), "i_går": one(st.get("igår")), "kilde_nu": st.get("kilde")}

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

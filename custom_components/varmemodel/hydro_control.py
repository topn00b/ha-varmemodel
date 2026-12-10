"""Den vandbårne kilde – en del af koordinatoren (0.48.0: delt op efter ansvar).

Den vandbårne kilde: tænd/sluk, fremløbet (søg laveste, værn, opvarmningens loft), isvagt og hold i rød.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial
import logging
from math import ceil
from statistics import median
import time
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import State, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import aggregate as agg
from .air_control import band
from .calibration import (
    ICE_REF_DAYS,
    Slot,
    defrost_cost,
    frost_cycles,
    frost_fade,
    frost_points,
    ice_watch,
    kw_at,
    lift_for,
    lift_levels,
    steady_slots,
)
from .command import Command, FLOW_HOLD, MIN_GAP, SLACK, step
from .common import (
    HOLD_S,
    ONOFF_RETRY_S,
    ONOFF_VERIFY_S,
    STARTUP_GRACE_S,
    SourceState,
    _band_txt,
    _clock_hm,
    _dk_txt,
    _k_txt,
    _next_replan,
    _num,
    _ts,
    _ts_local_iso,
    after_red,
    comp_stops,
    learn_start_k,
    start_flow,
    start_k_from_log,
)
from .const import (
    AIR_PRIORITY,
    ANTI_STOP_GAP,
    APPR_EVAL_S,
    APPR_NEED,
    APPR_PLAN_KW,
    APPR_SLEW_K,
    APPR_SLEW_S,
    APPR_TRIM_MAX,
    APPR_TRIM_S,
    COLLECT_KEEP_DAYS,
    CONF_BOOST_ENTITY,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW,
    CONF_DHW_TEMP,
    CONF_ELECTRICITY,
    CONF_FLOW,
    CONF_FLOW_TARGET,
    CONF_HEAT,
    CONF_LOOP_METER_FLOW,
    CONF_LOOP_METER_POWER,
    CONF_LOOP_METER_RETURN,
    CONF_LOOP_METER_SUPPLY,
    CONF_LOOP_PUMP,
    CONF_LOOP_PUMP_SWITCH,
    CONF_LOOP_RETURN,
    CONF_LOOP_SUPPLY,
    CONF_ONOFF_FALLBACK,
    CONF_ONOFF_TARGET,
    CONF_OUTDOOR,
    CONF_RED_ALLOWANCE,
    CONF_RETURN,
    DHW_AFTER_S,
    DHW_SHIFT_S,
    EXP_EVAL_S,
    EXP_FAIL_BLOCK_S,
    EXP_SETTLE_S,
    EXP_TRY_AFTER_S,
    EXP_UNDER_K,
    EXP_UP_AFTER_S,
    FLOW_DOWN_HOLD_S,
    FLOW_MAX_WRITES,
    FLOW_SWITCH,
    HYDRO_MAX_FLIPS,
    HYDRO_SWITCH,
    LIVE_RETURN_K,
    LOOP_ALERT_S,
    LOOP_METER_FRESH_S,
    LOW_DOWN_HOLD,
    LOW_DOWN_MARGIN,
    LOW_LEARN_HOLD,
    LOW_RESERVE,
    LOW_UP_HOLD,
    LOW_URGENT_HOLD,
    NEUTRAL_BAND_K,
    NEUTRAL_MAX_AGE,
    NEUTRAL_SETTLE_S,
    NODELTA_K,
    NODELTA_MAX_K,
    NODELTA_S,
    PART_GUARD_K,
    RED_HOLD_HYST,
    RESERVE_LAG_S,
    SOFT_FLOOR,
    SOFT_OVER_RETURN_K,
    SOFT_STEP_K,
    SOURCE_HYDRONIC,
    SOURCE_MISSING_S,
    START_K_DECAY,
    START_K_MAX,
    START_PHASE_S,
    START_WAIT_S,
    START_WAIT_STEP_S,
    WATER_KJ_PER_L_K,
)
from .planner import FLOW_MAX as FLOW_MAX_C, PRIORITY_NAMES, PlanHour, SourceModel

_LOGGER = logging.getLogger(__name__)


class HydroControl:
    """Den vandbårne kilde: tænd/sluk, fremløbet (søg laveste, værn, opvarmningens loft), isvagt og hold i rød."""

    def _ice_sync(self, s: SourceState) -> tuple[dict[str, list[float]], dict[str, Any]] | None:
        """Isvagten for en vandbåren kilde: portionerne i stabil drift fra de seneste to døgn (nye), og de seneste
        driftscyklussers ydelse vurderet mod husets egne tidligere (``frost_cycles``/``ice_watch``). Afrimningerne det
        seneste døgn følger med til visningen."""
        heat, el, flow, comp_id, df_id = (s.eid(k) for k in (CONF_HEAT, CONF_ELECTRICITY, CONF_FLOW, CONF_COMPRESSOR, CONF_DEFROST))
        out = self._id(CONF_OUTDOOR)
        if not (heat and el and out and flow and comp_id and df_id):
            return None
        end = dt_util.utcnow()
        start = end - timedelta(hours=48)
        stats = statistics_during_period(self.hass, start, end, {heat, el, out, flow}, "5minute", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        five: dict[int, dict[str, float | None]] = {}
        for stat_id, key, fld in ((heat, "q", "change"), (el, "e", "change"), (out, "t_out", "mean"), (flow, "t_flow", "mean")):
            for x in stats.get(stat_id, []):
                five.setdefault(int(_ts(x["start"])), {})[key] = _num(x.get(fld))

        def ivs(key: str) -> list[tuple[float, float]]:
            eid = s.eid(key)
            if not eid:
                return []
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(eid, []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]
            return agg.intervals(ch, end.timestamp())

        defrost = ivs(CONF_DEFROST)
        new = {str(sl.ts): [round(sl.q, 4), round(sl.e, 4), round(sl.t_out, 2), round(sl.t_flow, 2), sl.run_min]
               for sl in steady_slots(five, ivs(CONF_COMPRESSOR), defrost, ivs(CONF_DHW))}
        now = end.timestamp()
        rows = {**dict(s.slots), **new}  # øjebliksbillede af de gemte + de nye
        slots = [Slot(int(k), *v) for k, v in rows.items() if int(k) >= now - (ICE_REF_DAYS + 1) * 86400]
        cycles = frost_cycles(slots, (s.accepted.get("cop_steady") or {}).get("extra"))
        w = ice_watch(cycles, now, (self.air.get(f"ice:{s.sid}") or {}).get("hold"))
        w["fade"] = frost_fade([c for c in cycles if c["t"] >= now - ICE_REF_DAYS * 86400])
        day = [(a, b) for a, b in defrost if b >= now - 86400]
        gaps = [y[0] - x[0] for x, y in zip(day, day[1:]) if y[0] - x[0] < 4 * 3600]  # længere ophold er pauser, ikke rim
        w["defrost"] = {"n": len(day), "gap_min": round(median(gaps) / 60) if gaps else None,
                        "dur_min": round(median(b - a for a, b in day) / 60, 1) if day else None, "last": round(day[-1][1]) if day else None}
        # Hvad en afrimning tager fra gulvvandet (varmemåleren tæller ikke baglæns): regnes for de afrimninger, der ikke
        # allerede er regnet – kun deres minutter hentes fra historikken
        ret = s.eid(CONF_RETURN)
        known = (self.air.get(f"ice:{s.sid}") or {}).get("defq") or {}
        fresh = [(a, b) for a, b in defrost if b <= now - 360 and str(round(a)) not in known]
        w["defrost_new"] = []
        if ret and fresh:
            a0, b0 = min(a for a, _ in fresh) - 900, max(b for _, b in fresh) + 600
            res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(a0), dt_util.utc_from_timestamp(b0), [flow, ret],
                                                 include_start_time_state=True, significant_changes_only=False, no_attributes=True)
            ser = {e: [(max(z.last_updated.timestamp(), a0), v) for z in res.get(e, []) if (v := _num(z.state)) is not None] for e in (flow, ret)}
            cost = {str(x["t"]): x for x in defrost_cost(fresh, ser[flow], ser[ret], five)}
            # afrimninger, der ikke kunne regnes (fx lige efter varmt vand), huskes også – ellers hentes de igen hvert kvarter
            w["defrost_new"] = [cost.get(str(round(a)), {"t": round(a), "q": None}) for a, _ in fresh]
        w["updated"] = round(now)
        return new, w

    def _ice_follow(self, s: SourceState) -> None:
        """Isvagtens hukommelse og besked: grænserne for »lavt« holdes fast, mens et løb af lave cyklusser varer (ellers
        flyttede en lang tilisning selv grænsen), og der sendes én besked, når det har varet usædvanligt længe."""
        w = s.ice or {}
        st = self.air.setdefault(f"ice:{s.sid}", {})
        # Rimens pris: hvad afrimningerne tager fra gulvvandet (de seneste 30 døgn; medianen bruges)
        dq = st.setdefault("defq", {})
        for x in w.pop("defrost_new", None) or []:
            dq[str(x["t"])] = [x.get("q"), x.get("min")]
        for k in [k for k in dq if int(k) < time.time() - ICE_REF_DAYS * 86400]:
            dq.pop(k, None)
        vals = sorted(v[0] for v in dq.values() if v and v[0] is not None)
        day0 = time.time() - 86400
        last = [v[0] for k, v in dq.items() if int(k) >= day0 and v and v[0] is not None]
        if w.get("defrost") is not None:
            w["defrost"].update(q=round(median(vals), 3) if len(vals) >= 3 else None, q_n=len(vals),
                                q_day=round(sum(last), 2) if last else None, q_day_n=len(last))
        if w.get("status") in ("watch", "ice") and w.get("bounds"):
            st["hold"] = w["bounds"]
        elif w.get("status") in ("ok", "learning"):
            st.pop("hold", None)
        key = f"is:{s.sid}"
        if w.get("status") == "ice":
            b, df = w["bounds"], w.get("defrost") or {}
            pct = lambda v: f"{v * 100:.0f} %" if v is not None else "–"  # noqa: E731
            self._drift_msg(key, "Varme: varmepumpen kan være ved at ise til",
                            f"{s.name} har ydet usædvanligt lidt i {w['low_hours']:.0f} timer – se efter is på udedelen.",
                            f"{s.name} har haft {w['low_run']} driftscyklusser i træk med usædvanligt lav ydelse siden "
                            f"{_clock_hm(w['since'])} ({w['low_hours']:.0f} timer).\n\n"
                            f"- Lige efter en afrimning yder den {pct(w.get('ren'))} af det, husets egen model venter "
                            f"(normalt {pct(b.get('ren_normal'))}, lavt under {pct(b.get('ren_low'))}).\n"
                            f"- Over hele cyklussen: {pct(w.get('snit'))} (normalt {pct(b.get('snit_normal'))}, lavt under {pct(b.get('snit_low'))}).\n"
                            f"- Afrimninger det seneste døgn: {df.get('n', 0)}"
                            + (f", ca. hver {df['gap_min']}. minut" if df.get("gap_min") else "")
                            + (f", {_dk_txt(str(df['dur_min']))} min. ad gangen" if df.get("dur_min") else "") + ".\n\n"
                            "Sådan ser det ud i tallene, når afrimningen ikke får lamelfladen ren. Se efter is eller sne på "
                            "udedelens lameller. Beskeden kommer én gang; isvagten på anlæg-kortet viser, når ydelsen er normal igen.")
        elif w.get("status") == "ok":
            self._drift_clear(key)

    def _frost_points(self, s: SourceState) -> list[tuple[float, float]]:
        """Rimens pris til planen (``frost_points``): afrimninger pr. kWh varme for hvert udebånd (kalibreringen) × det, en
        afrimning tager fra gulvvandet (isvagtens måling). Tom, før begge dele er lært.

        Tom også, når timernes varme er rørfølernes (0.71.0): de måler vandet minut for minut, også mens varmepumpen afrimer
        og tager varme fra gulvvandet – så rimens pris står allerede i den varme, huset, rummene og planen regner med.
        Faktoren retter kun en varmemåler, der ikke tæller baglæns. (Efterprøvet på huset bag integrationen: med faktoren
        oven i rørfølernes varme faldt planens COP ca. 1,5 % for meget pr. grad koldere; uden den passede hældningen.)"""
        if self._pipes(s):
            return []
        ex = (s.accepted.get("defrost") or {}).get("extra") or {}
        return frost_points(ex.get("per_kwh"), ex.get("per_kwh_all"), ((s.ice or {}).get("defrost") or {}).get("q"))

    def flow_mode(self, s: SourceState) -> str:
        """Fremløbet efter start følger husets prioritet: økonomi og balance søger det laveste fremløb, der holder rummene
        over gulvet (»lavest« – aldrig under gulvenes neutrale retur + løftet); komfort skriver planens fremløb direkte
        (»plan«). Uden rum med en grænse er der intet at søge efter – så gælder planens fremløb også."""
        if self.priority() == "comfort":
            return "plan"
        for r in self.rooms_cfg:
            if self.room_source(r) is s and r["in_plan"] and self.room_floor(r) is not None:
                return "lavest"
        return "plan"

    def _flow_max(self, s: SourceState) -> float:
        """Det højeste fremløbsmål, varmepumpen kan sættes til (dens eget maksimum, aflæst af entiteten)."""
        st = self.hass.states.get(s.conf.get(CONF_FLOW_TARGET) or "")
        hi = _num(st.attributes.get("max_temp", st.attributes.get("max"))) if st is not None else None
        return float(min(FLOW_MAX_C, hi) if hi is not None else FLOW_MAX_C)

    def _flow_top(self, s: SourceState, model: SourceModel, target: float) -> float:
        """Det højeste fremløb, det giver mening at planlægge med: det, varmepumpens største effekt giver gennem gulvet –
        aldrig over det, fremløbsmålet kan sættes til (varmepumpens eget maksimum). Lært og aflæst, ingen fast grænse."""
        top = self._flow_max(s)
        if model.emission_kw_k > 0:
            top = min(top, target + model.p_max / model.emission_kw_k)
        return float(top)

    def _red_hold(self, s: SourceState, rooms: list[tuple[float, float]], blocked: bool, now: float) -> bool:
        """Varme i en blokeret (rød) periode på balance og komfort (0.46.0, brugeren 29/11-2026: »økonomi må leve med det,
        balance må tænde«): når et af kildens rum er målt mere end »må gå under gulvet i røde timer« under sit gulv, må
        kilden varme, til alle rum er RED_HOLD_HYST over den grænse igen. Aldrig på økonomi og aldrig i et kvarter over
        prisloftet. ``rooms``: (målt temperatur, gulv) for kildens rum med gulv."""
        st = self.air.setdefault(f"redhold:{s.sid}", {})
        prio = self.air_setting(s, AIR_PRIORITY) if s.kind != SOURCE_HYDRONIC else self.priority()
        capped = int(now // 900 * 900) in self.over_cap_q
        # Nødtime (0.91.0): efter den længste tid uden varme gælder reglen også på økonomi og over prisloftet
        if not blocked or not rooms or ((prio == "economy" or capped) and not self.emergency_now(now)):
            st.clear()
            return False
        allow = self.setting(CONF_RED_ALLOWANCE)
        worst = min(t - (t_min - allow) for t, t_min in rooms)
        if st.get("on"):
            if worst >= RED_HOLD_HYST:
                st.clear()
        elif worst < 0:
            st.update(on=True, since=round(now))
        return bool(st.get("on"))

    def red_hold_on(self, s: SourceState) -> bool:
        return bool((self.air.get(f"redhold:{s.sid}") or {}).get("on"))

    def _floor_rooms(self, s: SourceState) -> list[tuple[float, float]]:
        """(målt temperatur, gulv) for kildens rum, der er med i planen og har både måling og gulv."""
        out = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s or not r["in_plan"]:
                continue
            t, held = self._held_num(r["key"])
            t_min = self.room_floor(r)
            if t is not None and t_min is not None:
                out.append((t, t_min))
        return out

    def _hold_hours(self, s: SourceState, hours: list[PlanHour]) -> set[int] | None:
        """De blokerede timer, hvor kilden må varme for at holde rummene (balance og komfort): alle blokerede timer uden
        kvarterer over prisloftet. None på økonomi."""
        prio = self.air_setting(s, AIR_PRIORITY) if s.kind != SOURCE_HYDRONIC else self.priority()
        if prio == "economy":
            return None
        cap_h = {int(q // 3600 * 3600) for q in self.over_cap_q}
        return {h.ts for h in hours if h.blocked and h.ts not in cap_h}

    def _hydro_blocked(self, s: SourceState, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Blokeret lige nu for den vandbårne kilde – men ikke, mens »jeg fryser« gælder: den manuelle tilsidesættelse varmer
        også i rød og over prisloftet (0.45.0). Og ikke, mens kilden holder rummene i rød på balance/komfort (0.46.0) – målt
        eller efter planens hold-time (0.48.0)."""
        if (self.plans.get(s.sid) or {}).get("boost") or self.red_hold_on(s) or self._plan_hold(cur, now):
            return False
        return self._blocked_now(cur, now)

    def _plan_hold(self, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Timen nu er en af planens hold-timer (0.48.0): planen varmer i en blokeret time for at holde rummene – kun på
        balance og komfort og aldrig i et kvarter over prisloftet. Gulvet er langsomt, så planen begynder, før et rum når
        grænsen; den målte regel (``_red_hold``) er stadig med som reserve."""
        now = time.time() if now is None else now
        return bool(cur and cur.get("hold") and (cur.get("heat_kw") or 0) > 0
                    and (self.emergency_now(now) or (self.priority() != "economy" and int(now // 900 * 900) not in self.over_cap_q)))

    def emergency_now(self, now: float | None = None) -> bool:
        """Timen nu er en nødtime (se ``common.emergency_hours``)."""
        now = time.time() if now is None else now
        return int(now // 3600 * 3600) in self.emergency_h

    def _blocked_now(self, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Blokeret lige nu for en vandbåren kilde: timen er blokeret i planen, »Blokering lige nu« siger det, eller klokken
        ligger i de røde kvarterer i en delvist fri time (gælder også uden en »Blokering lige nu«-entitet)."""
        return bool(cur and cur.get("blocked")) or self.live_blocked() or self.in_red_part(cur, now)

    async def _on_block_now(self, event: Any) -> None:
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or (old is not None and old.state == new.state):
            return
        await self._on_replan(dt_util.now())

    @callback
    def _on_hydro_state(self, event: Any) -> None:
        """Kompressor, afrimning, varmt vand eller fremløb skiftede på en vandbåren kilde: notér rigtige skift (et Modbus-
        udfald via »utilgængelig« er intet skift) og skriv fremløbsmålet om 5 s, når opstartsløft eller stopværn skal ændre
        det – varmepumpen genstarter typisk 3 min. efter et stop, og planlægningen kører kun hvert kvarter."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or new.state == old.state:
            return
        if new.state in ("unavailable", "unknown") or old.state in ("unavailable", "unknown"):
            return
        eid = event.data.get("entity_id")
        now = time.time()
        for s in self.sources.values():
            if not s.conf.get(CONF_FLOW_TARGET):
                continue
            hs = self.air.setdefault(f"hydro:{s.sid}", {})
            kick = False
            self._neutral_sample(s, hs, now)
            if eid in (s.eid(CONF_LOOP_SUPPLY), s.eid(CONF_LOOP_RETURN), s.eid(CONF_LOOP_PUMP), s.eid(CONF_LOOP_PUMP_SWITCH)):
                continue
            if eid == s.eid(CONF_COMPRESSOR):
                hs["comp_on_t" if new.state == "on" else "comp_off_t"] = now
                kick = True
            elif eid == s.eid(CONF_DEFROST):
                if new.state == "off":
                    hs["df_off_t"] = now
                kick = True
            elif eid == s.eid(CONF_DHW):
                if new.state == "off":
                    hs["dhw_off_t"] = now
                kick = True
            elif eid == s.eid(CONF_FLOW):
                g, _why = self._guard_value(s, hs)
                tgt = self._target_now(s)
                kick = g is not None and tgt is not None and g >= tgt + 1
            if kick and self.flow_mode(s) == "lavest" and s.sid not in self._refresh_pending:
                self._refresh_pending.add(s.sid)
                async_call_later(self.hass, 5, partial(self._flow_refresh, s.sid))

    async def _flow_refresh(self, sid: str, _now: Any = None) -> None:
        """Skriv fremløbsmålet nu efter et skift (opstartsløft/stopværn) – samme regler som planlægningen."""
        self._refresh_pending.discard(sid)
        s = self.sources.get(sid)
        if s is None or self._stopped:
            return
        full = bool(s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{sid}.{HYDRO_SWITCH}"))
        if not (full or self.settings.get(f"{sid}.{FLOW_SWITCH}")):
            return
        try:
            async with self._replan_lock:
                hours = (self.plans.get(sid) or {}).get("hours") or []
                h0 = int(time.time() // 3600 * 3600)
                cur = next((x for x in hours if x.get("ts") == h0), None)
                await self._flow_apply(s, hours, self._hydro_blocked(s, cur))
            self._notify()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("%s: fremløbet kunne ikke opdateres efter et skift", s.name, exc_info=True)

    def _guard_value(self, s: SourceState, hs: dict[str, Any]) -> tuple[float | None, str | None]:
        """Varmemodel bestemmer start og stop – varmepumpens egen termostat skal ikke nå at stoppe kompressoren:
        • opstart (kompressoren står i varme, de første START_PHASE_S efter start, under en afrimning og START_PHASE_S efter):
          mindst retur + startløftet – varmepumpen kører lavt flow i opstarten, så fremløbet skyder over målet
        • drift (kompressoren kører, ikke lige efter afrimning): mindst fremløbet − ANTI_STOP_GAP, så fremløbet aldrig når
          målet + varmepumpens stopmargen (ca. 4 °C) – heller ikke på laveste effekt
        Intet under eller lige efter varmt vand. Returnerer (mindste mål, »opstart«/»stopværn«) eller (None, None)."""
        now = time.time()
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        if comp is None or comp.state not in ("on", "off"):
            return None, None
        dhw = self.hass.states.get(s.eid(CONF_DHW) or "")
        if (dhw is not None and dhw.state == "on") or now - (_num(hs.get("dhw_off_t")) or 0) < DHW_AFTER_S:
            return None, None
        dfs = self.hass.states.get(s.eid(CONF_DEFROST) or "")
        df_on = dfs is not None and dfs.state == "on"
        df_age = now - (_num(hs.get("df_off_t")) or 0)
        on = comp.state == "on"
        on_t = max(_num(hs.get("comp_on_t")) or 0, _num(hs.get("comp_since")) or 0) if on else 0
        start = (not on) or now - on_t < START_PHASE_S or df_on or df_age < START_PHASE_S
        vals: list[tuple[float, str]] = []
        if start and (v := start_flow(self._ret_start(s, hs), self._start_k(hs), SOFT_OVER_RETURN_K, SOFT_FLOOR)) is not None:
            vals.append((v, "opstart"))
        if on and not df_on and df_age >= 300 and (out := self._state_num(s.eid(CONF_FLOW))) is not None:
            vals.append((float(ceil(out - ANTI_STOP_GAP - 1e-9)), "stopværn"))
        if not vals:
            return None, None
        return max(vals)

    @staticmethod
    def _heat_since(st: Any) -> float:
        """Hvornår varmepumpen sidst blev sat i varme (fremløbsmålets entitet skiftede tilstand)."""
        return st.last_changed.timestamp()

    def _start_wait(self, s: SourceState, hs: dict[str, Any], st: Any, dom: str, want: float, pre_start: bool) -> float:
        """Startvagt (0.89.3): er der bestilt varme, og er kompressoren ikke startet efter ``START_WAIT_S``, hæves målet
        1 °C ad gangen, til den starter – uanset søgningens mål og loftet over returen.

        Varmepumpen starter først kompressoren, når vandet er et stykke under målet. Efter en lang pause kan retur +
        startløftet ligge for tæt på vandets temperatur: så cirkulerer pumpen, og de billige timer går uden varme (målt
        9/12-2026: tændt kl. 00:02 med mål 24 °C og vand på 21,6 °C – kompressoren startede kl. 02:02, da vandet var faldet
        til 20,8 °C; i de 43 andre starter på 12 døgn startede den inden for 2 min., én gang efter 14). Varmt vand, afrimning
        og tiden lige efter tæller ikke som ventetid. Når kompressoren kører, gælder opstartsløft og stopværn som før."""
        now = time.time()
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        busy = any((x := self.hass.states.get(s.eid(k) or "")) is not None and x.state == "on" for k in (CONF_DHW, CONF_DEFROST))
        heat = st.state == "heat" if dom == "climate" else bool((self.commands.get(s.sid) or {}).get("on"))
        if pre_start or not heat or busy or comp is None or comp.state != "off":
            hs.pop("start_wait", None)
            return want
        since = max(self._heat_since(st) if dom == "climate" else float((self.commands.get(s.sid) or {}).get("since_onoff") or now),
                    *(_num(hs.get(k)) or 0.0 for k in ("comp_off_t", "dhw_off_t", "df_off_t")))
        w = hs.get("start_wait") or {}
        if now - since < START_WAIT_S:
            hs.pop("start_wait", None)
            return want
        cur = self._target_now(s)
        if not w:
            w = {"fra": round(since), "mål": float(cur if cur is not None else want), "t": 0.0}
        if now - float(w["t"]) >= START_WAIT_STEP_S:
            w["mål"], w["t"] = min(self._flow_max(s), max(float(w["mål"]), float(cur if cur is not None else want)) + 1.0), now
        hs["start_wait"] = w
        if w["mål"] > want:
            hs["guard"] = {"mål": w["mål"], "grund": "kompressoren er ikke startet"}
            return float(w["mål"])
        return want

    async def _flow_apply(self, s: SourceState, hours: list[dict[str, Any]], blocked: bool, pre_start: bool = False) -> None:
        """Skriv planens fremløbsmål til varmepumpen (P1: Varmemodel styrer kun fremløbet; tænd/sluk og termostater
        styres stadig andetsteds). Kun når varmepumpen står i varme-tilstand, aldrig i blokerede timer, kun ved en
        ændring på mindst 1 °C og højst FLOW_MAX_WRITES gange pr. døgn. Uden planlagt varme nu bruges næste planlagte
        fremløb, så en varmepumpe, der startes af anden styring, kører med planens lave fremløb."""
        if self._stopped:
            return
        eid = s.conf.get(CONF_FLOW_TARGET)
        st = self.hass.states.get(eid) if eid else None
        if st is None or st.state in ("unavailable", "unknown") or blocked:
            return
        dom = eid.split(".", 1)[0]
        if dom == "climate" and st.state != "heat" and not pre_start:
            return  # fremløbsmålet virker kun i varme-tilstand (auto følger varmepumpens egen kurve); før en start skrives det dog
        hx = next((x for x in hours if x.get("flow") is not None and not x.get("blocked")), None)
        want = hx["flow"] if hx is not None else None
        cmd = self.commands.get(s.sid) or {}
        if cmd.get("flow") is not None:
            want = cmd["flow"]
        if want is None:
            return
        # Kun en del af gulvet er åbent i timen (0.68.0): planens fremløb er det, den del skal have for at tage varmepumpens
        # laveste effekt – det gælder frem for søgningens mål, som er lært med hele gulvet
        # – og har planen på økonomi valgt mere end den rolige effekt i timen, fordi det er billigere (0.70.0, ``fuld``), er
        # planens fremløb det, den effekt kræver med gulvet, som det står: det gælder også frem for søgningens mål
        part_flow = float(hx["flow"]) if hx is not None and (hx.get("åben") or hx.get("fuld")) else None
        # Fremløbet efter start følger husets prioritet (flow_mode): økonomi og balance søger det laveste fremløb, der holder
        # rummene – så kompressoren ikke går til fuld effekt mod et koldt gulv (bedre COP, færre afrimninger i kulde);
        # komfort skriver planens fremløb direkte
        hs = self.air.setdefault(f"hydro:{s.sid}", {})
        if self.flow_mode(s) == "lavest" and (pre_start or st.state == "heat" or dom != "climate"):
            plan_now = want
            if part_flow is not None:
                hs["low_part"] = {"flow": part_flow, **{k_: hx[k_] for k_ in ("åben", "fuld") if hx.get(k_)}}
            else:
                hs.pop("low_part", None)
            # Planens effekt i timen (0.73.0): opvarmningens løft følger den ned, når planen har lagt mindre end prioritetens.
            # Ikke med kun en del af gulvet åbent: tabellen løft → effekt er lært med hele gulvet (samme løft giver da mindre)
            if hx is not None and hx.get("effekt") and not hx.get("åben") and cmd.get("flow") is None:
                hs["plan_kw"] = float(hx["effekt"])
            else:
                hs.pop("plan_kw", None)
            want = await self._low_flow(s, hs, hs.get("low_loft") or want, pre_start)
            goal = want
            if hs.get("low_raise") and plan_now is not None:
                goal = max(want, min(plan_now, hs.get("low_top") or hs.get("low_loft") or plan_now))  # planens forvarmning går forud
            if part_flow is not None:
                goal = max(goal, part_flow)
            # Opvarmningen: målet nås i den takt, prioriteten giver – fremløbet følger returen op (økonomi: varmepumpens rolige
            # område; balance: midt imellem; komfort: målet direkte). Dækker trinnets effekt ikke husets behov med god margen,
            # bestemmer rummene (søgningen) selv – så sulter et lavt trin aldrig huset
            lim = self._lift_cap(s, hs, goal)
            appr = hs.get("appr")
            if lim is not None and appr is not None:
                held = min(goal, lim) if appr.get("dækker") else max(want, min(goal, lim))
                if (b := self._neutral_floor(hs)) is not None:
                    held = max(held, min(b, goal))  # opvarmningens loft går aldrig under bunden (gulvenes neutrale retur)
                appr["aktiv"] = held < goal - 0.5
                goal = held
            elif appr is not None:
                appr["aktiv"] = False  # returen kendes ikke: intet loft denne gang
            want = goal
            # Opstartsløft og stopværn: varmepumpens egen termostat må ikke nå at stoppe kompressoren (start/stop slider).
            # Søgningens mål er stadig det laveste, der holder rummene; værnet løfter kun det, der skrives – aldrig over loftet
            if pre_start:
                g, why = start_flow(self._ret_start(s, hs), self._start_k(hs), SOFT_OVER_RETURN_K, SOFT_FLOOR), "opstart"
            else:
                g, why = self._guard_value(s, hs)
            hs["guard"] = None
            cap = max(hs.get("low_loft") or plan_now or want, want)
            if part_flow is not None:
                # delvist åbent gulv: planens fremløb er regnet, ikke målt – værnet må følge fremløbet lidt over det
                cap = max(cap, min(self._flow_max(s), part_flow + PART_GUARD_K))
            if g is not None and min(g, cap) > want:
                want = min(g, cap)
                hs["guard"] = {"mål": want, "grund": why}
                if (why == "opstart" and appr is not None and appr.get("v") is not None
                        and time.time() - (_num(hs.get("start_t")) or 0) <= START_PHASE_S + 300):
                    # Startens løft tæller med i loftet, så målet ikke falder, når opstarten er slut. Løftet efter en
                    # afrimning tæller ikke – ellers ville loftet krybe en grad op for hver afrimning
                    if want > appr["v"]:
                        appr["v"], appr["v_t"] = want, round(time.time())
            if appr is not None and appr.get("aktiv"):
                self._appr_later(s)  # returen stiger, mens gulvet varmes: følg den
        elif hs.get("low") is not None or hs.get("guard") or hs.get("appr") or hs.get("low_part") or hs.get("plan_kw"):
            # Planens fremløb gælder (komfort, eller ingen rum at søge efter): søgningens tilstand lægges væk, så et senere
            # skift tilbage begynder forfra ved returen
            if hs.get("low") is not None:
                hs["low_last"] = hs["low"]
            hs["low"], hs["guard"] = None, None
            hs.pop("appr", None)
            hs.pop("low_part", None)
            hs.pop("plan_kw", None)
        want = self._start_wait(s, hs, st, dom, want, pre_start)
        a = st.attributes
        lo, hi = _num(a.get("min_temp", a.get("min"))), _num(a.get("max_temp", a.get("max")))
        # Entitetens trin (fx hele grader – nogle varmepumper runder ellers et halvt fremløbsmål ned); uden trin: hele grader
        stp = _num(a.get("target_temp_step", a.get("step"))) or 1.0
        want = float(min(max(round(want / stp) * stp, lo if lo is not None else 20.0), hi if hi is not None else 45.0))
        cur = _num(a.get("temperature")) if dom == "climate" else _num(st.state)
        f = self.air.setdefault(f"flow:{s.sid}", {})
        day = dt_util.now().date().isoformat()
        if f.get("day") != day:
            f["day"], f["writes"] = day, 0
        if cur is not None and abs(cur - want) < 1.0:
            return
        last, loft = f.get("last") or {}, _num(hs.get("low_loft"))
        if (cur is not None and want < cur and not pre_start and last.get("up")
                and not (loft is not None and cur > loft + 0.25)  # over loftet: ned med det samme
                and time.time() - float(last.get("t") or 0.0) < FLOW_DOWN_HOLD_S):
            # 0.48.0: et løft (værn, opstart, et rum under gulvet) står mindst FLOW_DOWN_HOLD_S, før målet går ned igen
            return
        if f["writes"] >= FLOW_MAX_WRITES:
            _LOGGER.warning("%s: over %s skrivninger af fremløbet i dag – Varmemodel holder pause", s.name, FLOW_MAX_WRITES)
            return
        try:
            if dom == "climate":
                await self.hass.services.async_call("climate", "set_temperature", {"entity_id": eid, "temperature": want}, blocking=True)
            else:
                await self.hass.services.async_call(dom, "set_value", {"entity_id": eid, "value": want}, blocking=True)
            f["writes"] += 1
            f["last"] = {"t": time.time(), "flow": want, "up": cur is not None and want > cur}
            f["hist"] = (f.get("hist") or [])[-39:] + [[round(time.time()), want]]  # målet på et givent tidspunkt (korte kørsler)
            self._notify()  # »seneste« på kontakten med det samme – ellers ser vagten et nyt mål mod en gammel skrivning
        except Exception:  # noqa: BLE001
            _LOGGER.exception("%s: kunne ikke skrive fremløbet", s.name)

    async def _control_hydro(self, s: SourceState, hours: list[dict[str, Any]], now: float, h0: int) -> None:
        """Anbefalet styring for en vandbåren kilde: planens ønske for timen nu omsat efter reglerne, der skåner varmepumpen
        (command.py), og skrevet til varmepumpen, når Varmemodel styrer den. ``hours`` er planens timer – en frisk plan eller
        den seneste gode, når planlægningen fejler."""
        sid = s.sid
        try:
            self._flow_own(s, now)  # perioderne med Varmemodels eget fremløb føres her, så et skift på kontakten ses inden for et kvarter
        except Exception:  # noqa: BLE001 – bogføring må aldrig stoppe styringen
            _LOGGER.debug("%s: perioderne med eget fremløb kunne ikke føres", s.name, exc_info=True)
        try:
            hs = self.air.setdefault(f"hydro:{sid}", {})
            self._neutral_sample(s, hs, now)
            self._loop_watch(s, hs, now)
            self._source_watch(s, now)
        except Exception:  # noqa: BLE001 – en vagt må aldrig stoppe styringen
            _LOGGER.debug("%s: vagten for gulvkreds og følere fejlede", s.name, exc_info=True)
        cur = next((x for x in hours if x.get("ts") == h0), None)
        season = self.heating_season()
        hold = season and self._red_hold(s, self._floor_rooms(s), self._blocked_now(cur, now) and not (self.plans.get(sid) or {}).get("boost"), now)
        # Uden for fyringssæsonen (eller »Drift« slukket/køling) varmes der ikke: som en blokering – sluk straks (0.47.0)
        blocked = self._hydro_blocked(s, cur, now) or not season
        cmd = step(Command.load(self.commands.get(sid)), now, dt_util.now().date().isoformat(),
                   bool(cur and cur["heat_kw"] > 0) or hold, (round(cur["flow"]) if cur and cur.get("flow") is not None else None), blocked)
        # »red_hold« fortæller en vagt udefra (fx Rød vagt), at varmen i rød er tilladt: målt eller efter planens hold-time
        self.commands[sid] = {**cmd.dump(), "red_hold": bool(hold or (season and self._plan_hold(cur, now)))}
        full = bool(s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{sid}.{HYDRO_SWITCH}"))
        if full:
            await self._hydro_apply(s, cmd.on, blocked, hours)
        if s.conf.get(CONF_FLOW_TARGET) and (full or self.settings.get(f"{sid}.{FLOW_SWITCH}")):
            await self._flow_apply(s, hours, blocked)

    def _onoff_states(self, s: SourceState) -> dict[str, bool]:
        """Tænd/sluk-entiteterne, der svarer lige nu (den primære først, så reserven): entitet → tændt."""
        out: dict[str, bool] = {}
        for eid in (s.conf.get(CONF_ONOFF_TARGET), s.conf.get(CONF_ONOFF_FALLBACK)):
            st = self.hass.states.get(eid) if eid else None
            if st is not None and st.state not in ("unavailable", "unknown"):
                out[eid] = st.state != "off"
        return out

    def _wrong_mode(self, eid: str) -> bool:
        """Tændt, men ikke i varme-tilstand (fx »auto« efter en reserve-styring eller betjening på varmepumpen): fremløbsmålet
        gælder kun i varme-tilstand, så den skal tilbage dertil. Kun for entiteter, der har tilstanden »heat«."""
        st = self.hass.states.get(eid)
        return bool(st and st.state not in ("heat", "off", "unavailable", "unknown") and "heat" in (st.attributes.get("hvac_modes") or []))

    def _hydro_later(self, s: SourceState, delay: float) -> None:
        """Styr kilden igen om lidt efter den gældende kommando: tjek, at en tænd/sluk slog igennem, eller prøv igen, når
        ingen tænd/sluk-entitet svarede under en blokering. Højst ét ventende tjek pr. kilde."""
        sid = s.sid
        if self._stopped or self._hydro_pending.get(sid):
            return

        async def _again(_now: Any) -> None:
            self._hydro_pending.pop(sid, None)
            if self._stopped or not self.settings.get(f"{sid}.{HYDRO_SWITCH}"):
                return
            try:
                async with self._replan_lock:
                    now = time.time()
                    hours = (self.plans.get(sid) or {}).get("hours") or []
                    cur = next((x for x in hours if x.get("ts") == int(now // 3600 * 3600)), None)
                    blocked = self._hydro_blocked(s, cur, now)
                    await self._hydro_apply(s, bool((self.commands.get(sid) or {}).get("on")), blocked, hours, recheck=True)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("%s: tjek af tænd/sluk fejlede", s.name, exc_info=True)

        self._hydro_pending[sid] = async_call_later(self.hass, delay, _again)

    async def _hydro_apply(self, s: SourceState, want_on: bool, blocked: bool, hours: list[dict[str, Any]],
                           recheck: bool = False) -> None:
        """Tænd (varme) og sluk den vandbårne varmepumpe efter den anbefalede styring (mindst 60 min. tændt, 30 min. slukket,
        højst én ændring pr. 15 min. – reglerne i command.py). Blokeret: sluk straks. Højst HYDRO_MAX_FLIPS skift pr. døgn.

        Er der to tænd/sluk-entiteter (fx lokal Modbus og producentens sky), skrives der til den første, der svarer. Efter
        ONOFF_VERIFY_S tjekkes det (``recheck``), at varmepumpen står som ønsket; viser en af dem det modsatte, får den
        kommandoen direkte – så en sky, der er nede, ikke kan holde varmen kørende under en blokering."""
        if self._stopped:
            return
        states = self._onoff_states(s)
        h = self.air.setdefault(f"hydro:{s.sid}", {})
        if not states:
            # Ingen tænd/sluk-entitet svarer. Under en blokering skal varmepumpen stoppes, så snart en af dem svarer igen
            # – ikke først ved næste planlægning
            if blocked:
                self._hydro_later(s, ONOFF_RETRY_S)
            return
        day = dt_util.now().date().isoformat()
        if h.get("day") != day:
            h["day"], h["flips"] = day, 0
        if blocked:
            want_on = False
        wrong = [e for e, on in states.items() if on != want_on or (want_on and self._wrong_mode(e))]
        if not wrong:
            if recheck:
                h["recheck_n"] = 0
                self._drift_clear(f"onoff:{s.sid}")
            return
        eid, is_on = next(iter(states.items()))  # den primære, hvis den svarer – ellers reserven
        if (eid not in wrong and not blocked and len(states) > 1
                and time.time() - float((h.get("last") or {}).get("t") or 0.0) < RESERVE_LAG_S):
            # 0.48.0: den primære står som ønsket, og reserven (fx producentens sky) viser først skiftet nogle minutter
            # senere – ingen ekstra kommando dertil (30/11-2026: skyen fik et unødigt »tænd« ca. 2 min. efter hver start).
            # I en blokering skrives der stadig ad alle veje, så en vagt, der læser reserven, ser det med det samme
            if recheck:
                h["recheck_n"] = 0
                self._drift_clear(f"onoff:{s.sid}")
            return
        if recheck or is_on == want_on:
            # Kommandoen er givet, men en af entiteterne viser stadig det modsatte (fx nåede skyen ikke varmepumpen):
            # skriv direkte til den. Det er ikke et nyt skift – ingen ny start og intet nyt skift i dagens tælling.
            for e in wrong:
                try:
                    await self.hass.services.async_call("climate", "set_hvac_mode",
                                                        {"entity_id": e, "hvac_mode": "heat" if want_on else "off"}, blocking=True)
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("%s: kunne ikke skrive til %s", s.name, e, exc_info=True)
            txt = "tændt" if want_on else "slukket"
            _LOGGER.warning("%s: %s stod ikke som ønsket (%s) – skrevet direkte", s.name, ", ".join(wrong), txt)
            h["fallback"] = {"t": round(time.time()), "entiteter": wrong, "on": want_on}
            if recheck:
                h["recheck_n"] = (h.get("recheck_n") or 0) + 1
                if h["recheck_n"] >= 3:
                    self._drift_msg(f"onoff:{s.sid}", "Varme: varmepumpen følger ikke tænd/sluk",
                                    f"{s.name} står ikke {txt} efter {h['recheck_n']} forsøg.",
                                    f"{s.name} skulle være {txt}, men {', '.join(wrong)} viser det modsatte efter "
                                    f"{h['recheck_n']} forsøg. Tjek varmepumpen og forbindelsen til den.")
                    return
            self._hydro_later(s, ONOFF_VERIFY_S)
            return
        if h["flips"] >= HYDRO_MAX_FLIPS and not want_on and not blocked:
            # Loftet skåner kompressoren mod mange korte kørsler: efter loftet slukker Varmemodel kun ved blokering – men
            # tænder stadig, så huset aldrig står uden varme resten af døgnet (kodegennemgang 23/11)
            _LOGGER.warning("%s: over %s tænd/sluk i dag – Varmemodel slukker kun ved blokering resten af døgnet", s.name,
                            HYDRO_MAX_FLIPS)
            return
        if want_on:
            # Ny start: søger kilden det laveste fremløb, skrives det lave mål FØR tænding, så varmepumpen ikke de første
            # minutter går mod et gammelt mål
            h.update(start_t=time.time(), low=None, low_t=None, start_short=0, start_ok=False)
            if self.flow_mode(s) == "lavest" and s.conf.get(CONF_FLOW_TARGET):
                try:
                    await self._flow_apply(s, hours, False, pre_start=True)
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Kunne ikke skrive fremløbet før tænding", exc_info=True)
        try:
            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat" if want_on else "off"},
                                                blocking=True)
            h["flips"] += 1
            h["last"] = {"t": time.time(), "on": want_on}
            h["recheck_n"] = 0
            if blocked:
                # Blokering: sluk ad alle veje med det samme. Reserven (fx producentens sky) viser først skiftet efter flere
                # minutter, og tjekket om ONOFF_VERIFY_S ville skrive til den alligevel – så sent, at et sikkerhedsnet udefra
                # (»ingen varme under en blokering i 5 min.«) kan nå at se den som tændt, når den primære svarer langsomt
                for e in wrong:
                    if e != eid:
                        try:
                            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": e, "hvac_mode": "off"},
                                                                blocking=True)
                        except Exception:  # noqa: BLE001
                            _LOGGER.warning("%s: kunne ikke slukke via %s", s.name, e, exc_info=True)
            self._hydro_later(s, ONOFF_VERIFY_S)
            self._notify()
            if not want_on:
                if h.get("low") is not None:
                    h["low_last"] = h["low"]  # næste plan og start regner med det sidste fungerende mål
                h["start_t"], h["low"] = None, None
                h.pop("appr", None)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("%s: kunne ikke %s varmepumpen", s.name, "tænde" if want_on else "slukke")
            if want_on:
                h["start_t"] = None
            return
        if want_on and s.conf.get(CONF_FLOW_TARGET):
            # Varmepumpen går i varme-tilstand om lidt: skriv planens fremløb, så den ikke kører på et gammelt mål
            async def _later(_now: Any) -> None:
                await self._flow_apply(s, hours, False)
            async_call_later(self.hass, 120, _later)

    def _low_rooms_sync(self, s: SourceState) -> list[dict[str, Any]]:
        """Kildens rum i planen: margen over gulvet nu og målt tendens (°C/t) de seneste 2 timer."""
        rooms = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s or not r["in_plan"]:
                continue
            t_min = self.room_floor(r)
            t = self._state_num(r["key"])
            if t_min is None or t is None:
                continue
            rooms.append({"navn": r["name"] or r["key"], "e": r["key"], "t": t, "gulv": t_min, "margen": round(t - t_min, 2)})
        if not rooms:
            return rooms
        end = dt_util.utcnow()
        start = end - timedelta(hours=2)
        res = history.get_significant_states(self.hass, start, end, [x["e"] for x in rooms], include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        for x in rooms:
            pts = [(max(z.last_updated, start).timestamp(), v) for z in res.get(x["e"], []) if (v := _num(z.state)) is not None]
            if len(pts) >= 2 and pts[-1][0] - pts[0][0] >= 3600:
                # Mindste kvadraters hældning (følerens 0,1-trin udjævnes), inkl. værdien nu
                pts.append((end.timestamp(), x["t"]))
                n = len(pts)
                mt = sum(p[0] for p in pts) / n
                mv = sum(p[1] for p in pts) / n
                den = sum((p[0] - mt) ** 2 for p in pts)
                x["tendens"] = round(sum((p[0] - mt) * (p[1] - mv) for p in pts) / den * 3600, 3) if den > 0 else 0.0
            else:
                x["tendens"] = 0.0
            x["om_3t"] = round(x["margen"] + 3 * x["tendens"], 2)
        return rooms

    def _neutral_sample(self, s: SourceState, hs: dict[str, Any], now: float) -> None:
        """Gulvenes neutrale retur: fordelerens retur, når gulvkredsen har cirkuleret mindst NEUTRAL_SETTLE_S uden at få varme
        (kompressoren står, eller den laver varmt vand) og ind og retur ligger inden for NEUTRAL_BAND_K – så hverken giver eller
        tager vandet varme. Under stabil drift noteres også, hvornår gulvkredsen ikke får varmen: ind − retur under NODELTA_K
        (``nodelta_since``), eller gulvkredsens pumpe står (``pumpoff_since``)."""
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        dhw = self.hass.states.get(s.eid(CONF_DHW) or "")
        dfs = self.hass.states.get(s.eid(CONF_DEFROST) or "")
        comp_on = comp is not None and comp.state == "on"
        dhw_on = dhw is not None and dhw.state == "on"
        df_on = dfs is not None and dfs.state == "on"
        steady = comp_on and not dhw_on and not df_on and now - comp.last_changed.timestamp() >= START_PHASE_S
        pump_t = 0.0
        p_on, p_since = self.loop_pump(s)
        if p_on is not None:
            if p_on is False and steady:
                # Varmepumpen kører stabilt, men gulvkredsens pumpe står: varmen når ikke ud i gulvene
                hs.setdefault("pumpoff_since", now)
            else:
                hs.pop("pumpoff_since", None)
            if not p_on:
                for k in ("nodelta_since", "nodelta_raised", "loop_live"):
                    hs.pop(k, None)
                return
            pump_t = p_since or 0.0
        sup, ret = self._loop_num(s.eid(CONF_LOOP_SUPPLY)), self._loop_num(s.eid(CONF_LOOP_RETURN))
        if sup is None or ret is None:
            for k in ("nodelta_since", "nodelta_raised", "loop_live"):
                hs.pop(k, None)
            return
        hs["loop"] = {"ind": round(sup, 2), "retur": round(ret, 2), "t": round(now)}
        if dhw_on:
            free_t: float | None = dhw.last_changed.timestamp()
        elif comp is not None and comp.state == "off":
            free_t = comp.last_changed.timestamp()
        else:
            free_t = None
        if free_t is not None and not df_on and now - max(free_t, pump_t) >= NEUTRAL_SETTLE_S and abs(sup - ret) <= NEUTRAL_BAND_K:
            hs["neutral"] = {"v": round(ret, 1), "t": round(now), "via": "varmt vand" if dhw_on else "off", "ind": round(sup, 1)}
            lg = hs.setdefault("neutral_log", [])
            if not lg or now - lg[-1][0] >= 900:
                lg.append([round(now), round(ret, 1)])
                hs["neutral_log"] = lg[-96:]
        if steady:
            # Under stabil drift: fordelerens retur lige nu – bunden følger gulvene op, mens de varmes
            hs["loop_live"] = {"retur": round(ret, 2), "t": round(now)}
        else:
            hs.pop("loop_live", None)
        if steady and sup - ret < NODELTA_K:
            hs.setdefault("nodelta_since", now)
            hs["nodelta_k"] = round(sup - ret, 2)
        else:
            hs.pop("nodelta_since", None)
            hs.pop("nodelta_raised", None)

    def _loop_watch(self, s: SourceState, hs: dict[str, Any], now: float) -> None:
        """Gulvkredsen får ikke varmen, mens varmepumpen kører stabilt: én besked, når det har varet LOOP_ALERT_S. Et højere
        fremløb hjælper ikke, når vandet ikke kommer rundt – det er pumpen, en ventil eller termostaterne, der skal ses på."""
        key = f"loop:{s.sid}"
        nd, po = _num(hs.get("nodelta_since")), _num(hs.get("pumpoff_since"))
        if nd is None and po is None:
            self._drift_clear(key)
            return
        if po is not None and now - po >= LOOP_ALERT_S:
            mins = round((now - po) / 60)
            self._drift_msg(key, "Varme: gulvkredsen får ingen varme",
                            f"{s.name} har kørt i {mins} min., men gulvkredsens pumpe står.",
                            f"{s.name}: kompressoren har kørt i {mins} min., men gulvkredsens pumpe kører ikke – varmen når ikke ud i "
                            "gulvene. Tjek, at mindst én kreds er åben (termostaterne), og at cirkulationspumpen kører.")
        elif nd is not None and now - nd >= LOOP_ALERT_S:
            mins = round((now - nd) / 60)
            up = _num(hs.get("nodelta_raised")) or 0
            did = (f" Varmemodel har hævet fremløbet {_k_txt(up)} °C uden virkning og hæver ikke mere af den grund." if up
                   else "")
            self._drift_msg(key, "Varme: gulvkredsen får ingen varme",
                            f"{s.name} kører, men gulvkredsens fremløb er kun {_k_txt(hs.get('nodelta_k') or 0)} °C over returen.",
                            f"{s.name}: i {mins} min. har gulvkredsens fremløb kun ligget {_k_txt(hs.get('nodelta_k') or 0)} °C over "
                            f"returen, selv om kompressoren kører – gulvene får næsten ingen varme.{did} Tjek cirkulationspumpen "
                            "og ventilerne ved fordeleren.")

    def _source_watch(self, s: SourceState, now: float) -> None:
        """Varmekildens følere svarer ikke (fx forbindelsen til varmepumpen): én besked, når det har varet SOURCE_MISSING_S.
        Det er de entiteter, Varmemodel læser og skriver, mens den styrer – energimålerne bruges kun til læringen."""
        key = f"sensors:{s.sid}"
        if now - self._started < STARTUP_GRACE_S:
            return
        keys = (CONF_FLOW, CONF_RETURN, CONF_COMPRESSOR, CONF_DEFROST, CONF_DHW, CONF_DHW_TEMP, CONF_FLOW_TARGET, CONF_ONOFF_TARGET)
        gone: dict[str, float] = {}
        for eid in dict.fromkeys(e for k in keys if (e := s.eid(k))):
            st = self.hass.states.get(eid)
            if st is None:
                gone[eid] = self._started
            elif st.state in ("unavailable", "unknown"):
                gone[eid] = st.last_changed.timestamp()
        late = {e: t for e, t in gone.items() if now - t >= SOURCE_MISSING_S}
        if not late:
            if not gone:
                self._drift_clear(key)  # først når alle svarer igen: et enkelt blink sender ikke en ny besked
            return
        since = min(late.values())
        names = [(st.name if (st := self.hass.states.get(e)) is not None else e) for e in late]
        self._drift_msg(key, "Varme: varmepumpens følere svarer ikke",
                        f"{s.name}: {len(late)} {'føler' if len(late) == 1 else 'følere'} har ikke svaret siden kl. {_clock_hm(since)}.",
                        f"{s.name}: {', '.join(names)} har ikke svaret siden kl. {_clock_hm(since)}. Varmemodel kan ikke se "
                        "varmepumpens drift og kan ikke styre fremløbet præcist; varmepumpen kører videre på sit seneste mål. Tjek "
                        "forbindelsen til varmepumpen (fx gatewayen eller integrationen, følerne kommer fra).")

    @staticmethod
    def _neutral(hs: dict[str, Any], now: float | None = None) -> float | None:
        """Den seneste gode måling af gulvenes neutrale retur (højst NEUTRAL_MAX_AGE gammel)."""
        n = hs.get("neutral") or {}
        if n.get("v") is None or (now or time.time()) - (_num(n.get("t")) or 0) > NEUTRAL_MAX_AGE:
            return None
        return float(n["v"])

    def _neutral_floor(self, hs: dict[str, Any], now: float | None = None) -> float | None:
        """Søgningens bund: gulvenes neutrale retur + løftet (SOFT_OVER_RETURN_K) – under det køler vandet gulvene. Under
        stabil drift desuden mindst fordelerens retur lige nu + LIVE_RETURN_K: bunden følger gulvene op, mens de varmes, og
        ned igen ved næste måling af den neutrale retur."""
        now = now or time.time()
        vals = []
        if (n := self._neutral(hs, now)) is not None:
            vals.append(n + SOFT_OVER_RETURN_K)
        live = hs.get("loop_live") or {}
        if live.get("retur") is not None and now - (_num(live.get("t")) or 0) <= 1800:
            vals.append(float(live["retur"]) + LIVE_RETURN_K)
        return float(round(max(vals))) if vals else None

    def _floor_source(self, hs: dict[str, Any]) -> str | None:
        """Hvad bunden kommer fra lige nu (til visning)."""
        n, live = self._neutral(hs), hs.get("loop_live") or {}
        a = n + SOFT_OVER_RETURN_K if n is not None else None
        b = float(live["retur"]) + LIVE_RETURN_K if live.get("retur") is not None and time.time() - (_num(live.get("t")) or 0) <= 1800 else None
        if a is None and b is None:
            return None
        return "fordelerens retur nu + 1 °C" if b is not None and (a is None or b > a) else "neutral retur + 3 °C"

    def _ret_start(self, s: SourceState, hs: dict[str, Any]) -> float | None:
        """Returen, en start regnes fra: varmepumpens retur – men aldrig under gulvenes neutrale retur. Efter stilstand har
        vandet i udedelen og rørene udenfor kølet sig, så varmepumpens egen føler viser langt under det, gulvene giver."""
        r, n = self._state_num(s.eid(CONF_RETURN)), self._neutral(hs)
        if r is None:
            return n
        return max(r, n) if n is not None else r

    def _low_cap(self, s: SourceState, hs: dict[str, Any], t_out: float | None) -> float | None:
        """Fremløbet, planen skal regne med under »søg laveste«: målet nu; ellers lært laveste for udetemperaturen, det sidste
        mål eller retur + SOFT_OVER_RETURN_K (det, næste start begynder ved)."""
        b = self._neutral_floor(hs)
        lift = (lambda v: max(v, b) if b is not None else v)  # noqa: E731 – aldrig under gulvenes neutrale retur + løftet
        if hs.get("low") is not None:
            return float(hs["low"])
        if (e := (hs.get("exp") or {}).get(band(t_out) or "?")) is not None:
            return lift(float((e.get("trial") or e)["v"]))  # næste start begynder på erfaringen (eller prøven) for udetemperaturen
        if hs.get("low_loft") is not None:
            return lift(float(hs["low_loft"]))  # intet lært for udetemperaturen endnu: næste start begynder på loftet
        if hs.get("low_last") is not None:
            return lift(float(hs["low_last"]))
        v = start_flow(self._ret_start(s, hs), SOFT_OVER_RETURN_K, SOFT_OVER_RETURN_K, SOFT_FLOOR)
        return lift(v) if v is not None else b

    def _energy_kwh(self, eid: str | None) -> float | None:
        """Energimålerens stand i kWh (Wh og MWh regnes om)."""
        st = self.hass.states.get(eid) if eid else None
        v = _num(st.state) if st else None
        if st is None or v is None:
            return None
        unit = str(st.attributes.get("unit_of_measurement") or "kWh").lower()
        return v / 1000 if unit == "wh" else v * 1000 if unit == "mwh" else v

    def _lift_levels(self, s: SourceState) -> dict[str, Any] | None:
        """Prioritetens løft under opvarmning (``calibration.lift_levels``) ud fra husets lærte tabel løft → effekt; None,
        før tabellen er lært."""
        table = ((self.air.get(f"hydro:{s.sid}") or {}).get("lift") or {}).get("tabel") or []
        a = s.accepted
        return lift_levels(table, _num((a.get("min_power") or {}).get("value")), _num((a.get("max_power") or {}).get("value")))

    def _lift_cap(self, s: SourceState, hs: dict[str, Any], goal: float) -> float | None:
        """Opvarmningens loft over det skrevne fremløb: returen + prioritetens løft. None = intet loft: komfort, »jeg fryser«,
        eller løftet er ikke lært.

        Loftet følger returen (0.78.0): op med det samme, mens gulvet varmes – og ned igen, når returen falder, højst
        ``APPR_SLEW_K`` °C pr. ``APPR_SLEW_S`` (et kort dyk flytter ikke målet; under og lige efter afrimning og varmt vand
        læses returen slet ikke). Før stod loftet, hvor det var nået: efter et udsving, der selv havde varmet returen, lå målet
        så 4–5 °C over returen, og varmepumpen gik op i effekt igen (7/12-2026). Løftet selv går højst ``APPR_SLEW_K`` °C op
        pr. ``APPR_SLEW_S``, når planen lægger mere effekt i timen – ned følger det planen straks.

        Tilstanden står i ``hs["appr"]``: ``v`` (loftet), ``løft``/``kw`` (trinnets), ``løft_nu`` (løftet, der gælder nu – på
        vej op mod trinnets), ``trim`` (ekstra grader, fordi den målte
        effekt lå under varmepumpens laveste stabile – pumpen kan køre langsomt, så samme løft giver mindre), ``dækker``
        (trinnets effekt dækker husets behov nu med ``APPR_NEED`` i margen – ellers bestemmer rummene), ``plan`` (løftet
        følger planens effekt i timen, som er lavere end prioritetens) og ``aktiv``."""
        prio = self.priority()
        lv = (self._lift_levels(s) or {}).get(prio) if prio != "comfort" else None
        full = _num((hs.get("low_part") or {}).get("fuld"))
        table = (hs.get("lift") or {}).get("tabel") or []
        plan = False
        if lv is not None and full:
            # Planen har valgt mere end den rolige effekt i timen, fordi det er billigere (0.70.0): løftet følger planens
            # effekt – når tabellen ikke så højt, er der intet loft (målet direkte)
            lf = lift_for(table, full)
            lv = None if lf is None else {"løft": max(lv["løft"], float(ceil(lf - 1e-6))), "kw": max(lv["kw"], round(full, 2))}
        elif (lv is not None and (pk := _num(hs.get("plan_kw"))) and pk < lv["kw"] - APPR_PLAN_KW
              and (lf := lift_for(table, pk)) is not None and lf < lv["løft"] - 1e-9):
            # Planen har lagt mindre end prioritetens effekt i timen (0.73.0) – fx varmepumpens laveste effekt i en time
            # mellem to kørsler, så den ikke skal stoppe og starte: løftet følger planens effekt ned (ikke under tabellens
            # laveste grad). Planen regner om på rummenes målte temperaturer og lægger selv mere i timen, når et rum mangler
            # varme – derfor gælder loftet også rummenes egne hævninger (``dækker``)
            lv, plan = {"løft": round(lf, 1), "kw": round(kw_at(table, lf) or pk, 2)}, True
        boost = self.hass.states.get(self._id(CONF_BOOST_ENTITY) or "")
        if lv is None or (boost is not None and boost.state == "on"):
            hs.pop("appr", None)
            return None
        now = time.time()
        a = hs.get("appr") or {}
        if a.get("start_t") != hs.get("start_t"):
            a = {"start_t": hs.get("start_t"), "trim": 0}  # ny start: forfra
        a.setdefault("trim", 0)
        if a.get("løft") is not None and abs(lv["løft"] - a["løft"]) > 1e-9:
            # Et nyt trin (planens effekt i en ny time): den målte effekt hører til det gamle – mål forfra. Er trinnet sat
            # ned, følger loftet med ned ved næste måling af returen (ellers falder det aldrig)
            a["q"] = []
            a.pop("kw_målt", None)
            if lv["løft"] < a["løft"]:
                a["ned"] = True
            else:
                a.pop("ned", None)
        # Løftet, der gælder nu: planen kan skifte mening om timens effekt fra runde til runde, og et spring på flere grader i
        # målet får varmepumpen til selv at gå op i effekt og skyde over. Op går det derfor stille og roligt; ned følger det
        # planen straks, og et nyt valg af prioritet (brugerens) gælder med det samme
        eff_l = _num(a.get("løft_nu"))
        if eff_l is None or a.get("trin") != prio or lv["løft"] < eff_l + 1e-9:
            if eff_l is None or abs(lv["løft"] - eff_l) > 1e-9:
                a["løft_t"] = round(now)
            eff_l = lv["løft"]
        else:
            room = APPR_SLEW_K * min(max(now - (_num(a.get("løft_t")) or now), 0.0), APPR_SLEW_S) / APPR_SLEW_S
            nxt = round(min(lv["løft"], eff_l + room), 2)
            if nxt > eff_l:
                eff_l, a["løft_t"] = nxt, round(now)
        a["løft_nu"] = eff_l
        ret = self._state_num(s.eid(CONF_RETURN))
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        dhw = self.hass.states.get(s.eid(CONF_DHW) or "")
        dfs = self.hass.states.get(s.eid(CONF_DEFROST) or "")
        # under og lige efter varmt vand og afrimning siger returen intet om gulvet
        busy = ((dhw is not None and dhw.state == "on") or now - (_num(hs.get("dhw_off_t")) or 0) < DHW_AFTER_S
                or (dfs is not None and dfs.state == "on") or now - (_num(hs.get("df_off_t")) or 0) < DHW_AFTER_S)
        running = comp.state == "on" if comp is not None else True  # uden kompressorføler: regn med drift, mens der styres
        smp = a.setdefault("q", [])
        # 0.62.0: effekten måles af rørfølerne (Varmemodels egen tæller), ellers af varmemåleren
        q = _num((self.air.get(f"heatflow:{s.sid}") or {}).get("rør")) if self._pipes(s) else self._energy_kwh(s.eid(CONF_HEAT))
        p_min = _num((s.accepted.get("min_power") or {}).get("value"))
        if running and not busy and q is not None:
            old = next((x for x in reversed(smp) if now - x[0] >= APPR_TRIM_S), None)
            smp.append([round(now), q])
            del smp[:-8]
            if old is not None and q >= old[1]:
                kw = (q - old[1]) / ((now - old[0]) / 3600)
                a["kw_målt"] = round(kw, 2)
                # (følger løftet planens lave effekt, rettes der ikke: planen ser selv, hvad rummene får)
                if (p_min and kw < p_min and a.get("aktiv") and not plan and a["trim"] < APPR_TRIM_MAX
                        and now - (_num(a.get("trim_t")) or 0) >= APPR_TRIM_S):
                    a["trim"] += 1
                    a["trim_t"] = round(now)
                    smp.clear()
        else:
            smp.clear()  # afrimning, varmt vand eller stop: målingen begynder forfra
            a.pop("kw_målt", None)
        v = _num(a.get("v"))
        if not running:
            # Før starten viser varmepumpens føler vandet, der har stået koldt i udedelen: regn fra gulvenes neutrale retur
            ret = self._ret_start(s, hs)
        if ret is not None and not busy and (running or v is None):
            cand = ret + eff_l + (0 if plan else a["trim"])
            vt = _num(a.get("v_t"))
            if v is None or a.pop("ned", None) or cand >= v or vt is None:
                v, a["v_t"] = cand, round(now)
            else:
                # Returen er faldet: loftet følger med ned, så løftet – og dermed effekten – bliver ved at være planens
                nxt = round(max(cand, v - APPR_SLEW_K * min(max(now - vt, 0.0), APPR_SLEW_S) / APPR_SLEW_S), 2)
                if nxt < v:
                    v, a["v_t"] = nxt, round(now)
        need = _num(hs.get("need_kw"))
        kw_nu = kw_at(table, eff_l) if eff_l < lv["løft"] - 1e-9 else None
        a.update(v=None if v is None else round(v, 2), løft=lv["løft"], kw=lv["kw"], trin=prio, mål=goal, retur=ret, t=round(now),
                 kw_nu=None if kw_nu is None else round(kw_nu, 2),
                 dækker=plan or need is None or lv["kw"] >= need * APPR_NEED, fuld=bool(full), plan=plan)
        hs["appr"] = a
        return v

    def _appr_later(self, s: SourceState) -> None:
        """Under opvarmningen følger fremløbet returen: skriv det igen om lidt (højst ét ventende kald pr. kilde)."""
        key = f"appr:{s.sid}"
        if self._stopped or self._hydro_pending.get(key):
            return

        async def _again(_now: Any) -> None:
            self._hydro_pending.pop(key, None)
            await self._flow_refresh(s.sid)

        self._hydro_pending[key] = async_call_later(self.hass, APPR_EVAL_S, _again)

    def _target_at(self, s: SourceState, t: float) -> float | None:
        """Fremløbsmålet, der stod i varmepumpen på tidspunktet t (Varmemodels egne skrivninger; ellers målet nu)."""
        before = [v for ts, v in (self.air.get(f"flow:{s.sid}") or {}).get("hist") or [] if ts <= t]
        return float(before[-1]) if before else self._target_now(s)

    @staticmethod
    def _start_k(hs: dict[str, Any]) -> float:
        """Startløftet over returen: det lærte (korte kørsler i opstarten), aldrig under standarden."""
        return max(_num(hs.get("start_k")) or SOFT_OVER_RETURN_K, SOFT_OVER_RETURN_K)

    def _target_now(self, s: SourceState) -> float | None:
        """Fremløbsmålet, der står i varmepumpen nu (climate: attributten temperature; number: tilstanden)."""
        st = self.hass.states.get(s.conf.get(CONF_FLOW_TARGET) or "")
        if st is None:
            return None
        return _num(st.attributes.get("temperature")) if st.domain == "climate" else _num(st.state)

    def _comp_on_since_sync(self, s: SourceState) -> float | None:
        """Hvornår kompressoren sidst gik fra slukket til tændt (de seneste 8 timer); None, når den er slukket.
        Utilgængelig/ukendt (fx under en genstart) springes over, så en genstart ikke tæller som en ny start."""
        comp = s.eid(CONF_COMPRESSOR)
        if not comp:
            return None
        end = dt_util.utcnow()
        start = end - timedelta(hours=8)
        res = history.get_significant_states(self.hass, start, end, [comp], include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        since, last = None, None
        for z in res.get(comp, []):
            if z.state in ("unavailable", "unknown"):
                continue
            if z.state == "on" and last != "on":
                since = max(z.last_changed, start).timestamp()
            last = z.state
        return since if last == "on" else None

    def _comp_stops_sync(self, s: SourceState, since: float) -> list[dict[str, Any]]:
        """Kompressorstop siden ``since`` uden varmt vand eller afrimning (se ``comp_stops``) – historikken hentes fra 30 min.
        før, så en afrimning eller kompressorstart lige før vinduet ses, og returen ved kompressorstart kan læses."""
        comp, dhw, df, ret = s.eid(CONF_COMPRESSOR), s.eid(CONF_DHW), s.eid(CONF_DEFROST), s.eid(CONF_RETURN)
        if not comp:
            return []
        ids = [e for e in (comp, dhw, df, ret) if e]
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(since - 1800), dt_util.utcnow(), ids,
                                             include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        rows = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ids}
        return comp_stops(rows, comp, dhw, df, since, ret)

    def _short_valid_sync(self, s: SourceState, t: float) -> bool | None:
        """Er kompressorstoppet på tidspunktet ``t`` (stadig) en kort kørsel efter den gældende klassifikation? None, når
        historikken ikke rækker så langt tilbage."""
        comp, dhw, df = s.eid(CONF_COMPRESSOR), s.eid(CONF_DHW), s.eid(CONF_DEFROST)
        if not comp:
            return None
        ids = [e for e in (comp, dhw, df) if e]
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(t - 1800), dt_util.utc_from_timestamp(t + 600),
                                             ids, include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        rows = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ids}
        if not any(abs(x - t) < 2 and v == "off" for x, v in rows.get(comp) or []):
            return None  # stoppet findes ikke i historikken (ryddet): intet at dømme ud fra
        return any(abs(x["t"] - t) < 2 and x["run"] is not None and x["run"] <= START_PHASE_S
                   for x in comp_stops(rows, comp, dhw, df, t - 60))

    def _short_undo(self, s: SourceState, hs: dict[str, Any]) -> None:
        """Den senest lærte korte kørsel var ingen kort kørsel: startløftet tilbage til det, der gjaldt før den. Før 0.25.1
        blev løftet før ikke gemt – så læses det af søgningens log (løftet ved den seneste start); kan det ikke findes,
        beholdes løftet (det falder af sig selv for hver start, der kommer igennem opstarten)."""
        sl = hs.get("short_last") or {}
        k, n = _num(sl.get("løft_før")), int(sl.get("antal") or 1)
        if k is None and sl.get("t") is not None:
            # Løftet ved den seneste start: alle korte kørsler siden da regnes fra
            k = start_k_from_log(hs.get("low_log") or [], float(sl["t"]), bool(hs.get("start_ok")), SOFT_OVER_RETURN_K)
            n = int(hs.get("start_short") or 0)
        old = self._start_k(hs)
        hs["short_last"] = None
        hs["start_short"] = max(0, int(hs.get("start_short") or 0) - n)
        if k is not None:
            hs["start_k"] = round(min(max(k, SOFT_OVER_RETURN_K), START_K_MAX), 2)
        _LOGGER.info("%s: den senest lærte korte kørsel tæller ikke længere som kort kørsel – startløft %s → %s °C",
                     s.name, _k_txt(old), _k_txt(self._start_k(hs)))

    async def _low_flow(self, s: SourceState, hs: dict[str, Any], plan: float, pre_start: bool = False) -> float:
        """Fremløbet efter erfaring (0.49.0, brugeren 30/11-2026: »hvis erfaring siger loft 34, så gå efter 34 og stille og
        roligt få erfaringer for 1 grad mindre, så data giver kvaliteten til beslutninger«). Gulvet viser en ændring først
        efter ca. 3 timer, så målet flyttes ikke frem og tilbage inden for en kørsel:

        - hver kørsel starter på erfaringen for udetemperaturens 5-graders bånd – uden erfaring på loftet (det lærte fremløb
          + margen). På økonomi og balance når det skrevne mål stadig erfaringen i rolige trin fra returen (opvarmningen)
        - målet holdes hele kørslen; det hæves 1 °C, når et rum har været under grænsen i EXP_UP_AFTER_S uden at være på vej
          op, og fremløbet står ved erfaringen (ligger opvarmningens rolige trin under den, er det ikke erfaringen, der holder
          rummet nede) – og erfaringen for båndet hæves med
        - har erfaringen holdt rummene i EXP_TRY_AFTER_S drift – regnet fra EXP_SETTLE_S efter den blev sat, så gulvet har vist
          den – prøves 1 °C mindre. Holder prøven rummene i EXP_EVAL_S drift (efter samme ventetid), er den den nye erfaring;
          ellers tilbage, og værdien prøves først igen efter EXP_FAIL_BLOCK_S
        - en times drift tæller (0.49.1), når erfaringen er det øverste, der står i varmepumpen – også mens opvarmningens rolige
          trin ligger under den – og intet rum er under grænsen og faldende. Ellers kunne den næsten aldrig samles: 23.–30/11
          fulgte målet retur + 3 °C i 60–80 % af de 7–15 varmetimer i døgnet, og alle rum lå sjældent over gulvet på én gang
        - aldrig over loftet (``plan``) og aldrig under gulvenes neutrale retur + løftet (bunden)
        Kompressorstop efter længere drift (målet er under varmepumpens laveste ydelse) hæver stadig målet – og erfaringen.
        Erfaringen gælder hele gulvet (0.68.0): i en time, hvor kun en del af gulvet er åbent (``hs["low_part"]``), står planens
        fremløb i varmepumpen. Så læres der intet – hverken op (et stop eller et koldt rum siger intet om hele gulvet) eller
        ned (timerne tæller ikke som holdt). Timer, hvor løftet følger planens lave effekt (0.73.0), tæller heller ikke som
        holdt."""
        now = time.time()
        self._neutral_sample(s, hs, now)
        t_out = self._state_num(self._id(CONF_OUTDOOR))
        bk = band(t_out) or "?"
        exp = hs.setdefault("exp", {})
        bund = self._neutral_floor(hs)
        k = self._start_k(hs)

        def clamp(v: float) -> float:
            return float(min(max(v, SOFT_FLOOR, bund if bund is not None else SOFT_FLOOR), plan))

        e = exp.get(bk)
        if e is None:
            e = exp[bk] = {"v": clamp(float(round(plan))), "since": round(now), "held_s": 0.0, "src": "loft"}
        if hs.get("low") is None or pre_start:
            trial = e.get("trial")
            v = clamp(float(trial["v"] if trial else e["v"]))
            hs.update(low=v, low_t=now, start_t=hs.get("start_t") or now, low_step=0.0, low_tick=now,
                      low_status="prøver" if trial else "start", under_since={},
                      low_why=(f"prøver {v:.0f} °C ved {_band_txt(bk)} ude (erfaringen er {e['v']:.0f} °C)" if trial
                               else f"erfaringen ved {_band_txt(bk)} ude: {v:.0f} °C" + (" (loftet – intet lært endnu)" if e.get("src") == "loft" else ""))
                      + (f" (opstartsløft retur + {_k_txt(k)} °C, lært af varmepumpens opstart)" if k > SOFT_OVER_RETURN_K else ""))
            self._low_log(hs, now, hs["low"], plan, hs["low_why"])
            return min(plan, hs["low"])
        try:
            rooms = await get_instance(self.hass).async_add_executor_job(self._low_rooms_sync, s)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Fremløb efter erfaring: rummene kunne ikke læses", exc_info=True)
            rooms = []
        hs["low_rooms"] = rooms
        since = now - (hs.get("low_t") or 0)
        low, step, why, status = hs["low"], 0.0, None, "holder"
        win0 = max(now - 1800, (hs.get("start_t") or now) + 300)
        try:
            stops = await get_instance(self.hass).async_add_executor_job(self._comp_stops_sync, s, win0)
            stops_ok = True
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Fremløb efter erfaring: kompressorstop kunne ikke læses", exc_info=True)
            stops, stops_ok = [], False
        short = [x for x in stops if x["run"] is not None and x["run"] <= START_PHASE_S]
        # Stop efter længere drift (ikke opstart, ikke lige efter en afrimning) siden målet sidst blev ændret: målet er under
        # varmepumpens laveste ydelse. Et helt nyt stop dømmes først, når varmt vand har haft tid til at melde tændt
        long_ = [x for x in stops if not (x["run"] is not None and x["run"] <= START_PHASE_S) and x.get("df") != "efter"
                 and x["t"] >= (hs.get("low_t") or 0) and x["t"] <= now - DHW_SHIFT_S]
        hs["low_stops"] = len(long_)
        seen = _num(hs.get("short_seen")) or 0
        if stops_ok and hs.get("short_last") and seen >= win0 and not any(abs(x["t"] - seen) < 2 for x in short):
            # Den senest lærte korte kørsel er ingen kort kørsel alligevel (varmt vand meldte tændt lige efter stoppet)
            self._short_undo(s, hs)
            k = self._start_k(hs)
        new = [x for x in short if x["t"] > seen]
        if new:
            # Kort kørsel (stop i opstarten): lær løftet over returen ved den start – målet hæves ikke (det er opstarten,
            # ikke rummene, der kræver mere)
            for x in new:
                x["mål"] = self._target_at(s, x["t"])
            k_before = k
            k = learn_start_k(k, new, SOFT_OVER_RETURN_K)
            last = max(new, key=lambda x: x["t"])
            hs.update(start_k=k, start_short=(hs.get("start_short") or 0) + len(new), short_seen=last["t"],
                      short_last={"t": round(last["t"]), "min": round(last["run"] / 60, 1), "mål": last.get("mål"),
                                  "retur": last.get("ret0"), "efter_afrimning": last.get("df") == "efter",
                                  "løft_før": k_before, "antal": len(new)})
        elif (k > SOFT_OVER_RETURN_K and not hs.get("start_ok") and not hs.get("start_short") and hs.get("start_t")
              and (cs := hs.get("comp_since")) and cs >= hs["start_t"] - 60 and now - cs >= START_PHASE_S):
            k = hs["start_k"] = round(max(SOFT_OVER_RETURN_K, k - START_K_DECAY), 2)
            hs["start_ok"] = True
        # Rummene mod gulvet: der varmes nu, og mens der må varmes, er grænsen gulvet på alle prioriteter (0.49.2 – økonomiens
        # tal gælder kun i røde timer). Et rum tæller først som for koldt, når det har været under i EXP_UP_AFTER_S uden at være
        # på vej op
        us = hs.setdefault("under_since", {})
        for x in rooms:
            if x["margen"] < -EXP_UNDER_K and x["tendens"] <= 0.02:
                us.setdefault(x["navn"], round(now))
            else:
                us.pop(x["navn"], None)
        for nm in [n for n in us if n not in {x["navn"] for x in rooms}]:
            us.pop(nm, None)
        cold = [x for x in rooms if x["navn"] in us and now - us[x["navn"]] >= EXP_UP_AFTER_S]
        trial = e.get("trial")
        cur_v = float((trial or e)["v"])
        # Står fremløbet ved erfaringen (eller prøven)? Ligger det skrevne mål under (opvarmningens rolige trin), er det ikke
        # erfaringen, der holder et koldt rum nede – så hæves den ikke, og en prøve dømmes ikke
        wrote = self._target_now(s)
        binding = wrote is None or wrote >= min(cur_v, low) - 0.5
        hs["exp_binding"] = binding
        nodelta_step = False
        part = bool(hs.get("low_part"))
        if long_ and low < plan and not part:
            status = "hæver"
            if since >= LOW_URGENT_HOLD:
                step, why = 1.0, "kompressoren stoppede efter længere drift – målet var under varmepumpens laveste ydelse"
                e["v"], e["since"], e["held_s"], e["src"] = clamp(max(e["v"], low + 1.0)), round(now), 0.0, "lært"
                e.pop("trial", None)
        elif cold and binding and not part:
            x = min(cold, key=lambda r: r["margen"])
            status = "hæver"
            if since >= EXP_UP_AFTER_S:
                why = f"{x['navn']} har været under grænsen i {round((now - us[x['navn']]) / 60)} min. og er ikke på vej op"
                if trial:
                    # Prøven holdt ikke: tilbage til erfaringen, og den lavere værdi prøves ikke igen foreløbig
                    e.setdefault("fail", {})[f"{trial['v']:.0f}"] = round(now)
                    e.pop("trial", None)
                    step = max(1.0, e["v"] - low)
                    why += f" – {trial['v']:.0f} °C holdt ikke; tilbage til erfaringen {e['v']:.0f} °C"
                else:
                    step = 1.0
                    e["v"], e["src"] = clamp(low + 1.0), "lært"
                e["since"], e["held_s"] = round(now), 0.0
        elif ((nd := _num(hs.get("nodelta_since"))) is not None and now - nd >= NODELTA_S
              and (_num(hs.get("nodelta_raised")) or 0) < NODELTA_MAX_K):
            # Højst NODELTA_MAX_K i alt: hjælper et højere fremløb ikke, er det ikke fremløbet, der mangler (se _loop_watch)
            status = "hæver"
            if since >= LOW_URGENT_HOLD:
                step, why = 1.0, (f"gulvkredsen får næsten ingen varme (fordeler ind − retur {_k_txt(hs.get('nodelta_k') or 0)} °C i "
                                  f"{round((now - nd) / 60)} min.)")
                nodelta_step = True
        else:
            # Erfaringen samles: kun den tid, hvor det skrevne mål er erfaringens (eller prøvens), gulvet har haft tid til at
            # vise det, og alle rum holder grænsen. Planens forvarmning, et værn eller opvarmningens loft tæller ikke
            cur = trial or e
            dt_ = min(max(0.0, now - float(hs.get("low_tick") or now)), 900.0)
            # Erfaringen er det øverste i varmepumpen: planens forvarmning eller et værn over den tæller ikke; opvarmningens
            # rolige trin under den gør (0.49.1)
            # – og heller ikke timer, hvor løftet følger planens lave effekt (0.73.0): der er det planen, ikke erfaringen, der
            # holder fremløbet nede, så timerne siger intet om, hvor lavt fremløbet kan stå, når huset skal have mere
            own = (not hs.get("low_raise") and not part and not (hs.get("appr") or {}).get("plan") and abs(low - cur["v"]) < 0.5
                   and (wrote is None or wrote <= cur["v"] + 0.5))
            settled = now - float(cur.get("since") or now) >= EXP_SETTLE_S
            # Intet rum er under grænsen og faldende (et rum, der ligger under, men ikke falder, viser ikke, at fremløbet er
            # for lavt – det står i rummenes tabel)
            ok = bool(rooms) and not any(x["margen"] < -EXP_UNDER_K and x["tendens"] < -0.02 for x in rooms)
            if own and settled and ok:
                cur["held_s"] = round(float(cur.get("held_s") or 0.0) + dt_)
            if trial:
                status = "prøver"
                if float(trial.get("held_s") or 0.0) >= EXP_EVAL_S:
                    e.update(v=float(trial["v"]), since=round(now), held_s=0.0, src="lært")
                    e.pop("trial", None)
                    status, why = "lært", f"{trial['v']:.0f} °C holdt rummene i {EXP_EVAL_S // 3600} timers drift – ny erfaring ved {_band_txt(bk)} ude"
            elif float(e.get("held_s") or 0.0) >= EXP_TRY_AFTER_S:
                nv = e["v"] - 1.0
                failed = _num((e.get("fail") or {}).get(f"{nv:.0f}"))
                if nv >= (bund if bund is not None else SOFT_FLOOR) - 0.05 and not (failed and now - failed < EXP_FAIL_BLOCK_S):
                    e["trial"] = {"v": nv, "since": round(now), "held_s": 0.0}
                    e["held_s"] = 0.0
                    step = nv - low
                    status = "prøver"
                    why = f"erfaringen {e['v']:.0f} °C har holdt rummene i {EXP_TRY_AFTER_S // 3600} timers drift – prøver {nv:.0f} °C"
        hs["low_tick"] = now
        if not step and low > plan + 0.05:
            # Loftet er kommet under målet (ny kalibrering eller andet vejr): målet følger med ned, uanset rummene
            step, why = plan - low, f"loftet er sænket til {_k_txt(plan)} °C – målet følger med"
        if bund is not None and low + step < bund - 0.05:
            # Under gulvenes neutrale retur + løftet køler vandet gulvene i stedet for at varme dem: målet løftes straks dertil
            step, status = bund - low, "hæver"
            why = f"under bunden {_k_txt(bund)} °C ({self._floor_source(hs)}) – lavere køler vandet gulvene"
        new_v = clamp(low + step)
        hs["low_step"] = 0.0
        if step and new_v != low:
            if step > 0 and new_v < low:
                why = f"loftet er sænket til {_k_txt(plan)} °C – målet følger med ({why})"
            hs.update(low=new_v, low_t=now, low_why=why, low_hold_since=now, low_step=new_v - low)
            if nodelta_step and new_v > low:
                hs["nodelta_raised"] = (_num(hs.get("nodelta_raised")) or 0) + (new_v - low)
            self._low_log(hs, now, new_v, plan, why)
        elif why and status == "lært":
            hs["low_why"] = why
            self._low_log(hs, now, low, plan, why)
        hs["low_status"] = status
        try:
            self._who_tick(hs, now, status, rooms, cold, [], bool(long_), nodelta_step)
        except Exception:  # noqa: BLE001 – bogføring må aldrig stoppe styringen
            _LOGGER.debug("Hvem bestemmer fremløbet: kunne ikke føres", exc_info=True)
        return min(plan, hs["low"])

    def _who_tick(self, hs: dict[str, Any], now: float, status: str, rooms: list[dict[str, Any]], cold: list[dict[str, Any]],
                  going: list[dict[str, Any]], stops: bool, loop: bool) -> None:
        """Hvem bestemmer fremløbet, og hvilken regel er i brug (0.47.0): minutterne siden sidst lægges til døgnets tal – det
        rum, der holder søgningen oppe (under gulvet, på vej under det, eller tættest på det, mens den holder), og reglen
        (værn, opstart, forvarmning, opvarmning, søgningens hæv/hold/sænk). Kun mens søgningen kører; højst 20 min. ad gangen."""
        last = _num(hs.get("who_t"))
        hs["who_t"] = round(now)
        if last is None or not 0 < now - last <= 1200:
            return
        mins = (now - last) / 60
        if (hs.get("guard") or {}).get("grund") == "opstart" or status == "start":
            who, rule = "opstart og bund", "opstartsløft"
        elif hs.get("guard"):
            who, rule = "opstart og bund", "stopværn"
        else:
            bind = (min(cold, key=lambda r: r["margen"]) if cold else going[0] if going else
                    min(rooms, key=lambda r: r["om_3t"]) if rooms else None)
            who = bind["navn"] if bind else "ukendt"
            if (hs.get("appr") or {}).get("aktiv"):
                rule = "opvarmning"
            elif hs.get("low_part"):
                rule = "delvist åbent gulv" if hs["low_part"].get("åben") else "mere effekt (billigere)"
            elif hs.get("low_raise"):
                rule = "forvarmning"
            elif stops:
                rule = "stop efter drift"
            elif loop:
                rule = "gulvkreds uden varme"
            else:
                rule = {"hæver": "hæver", "loft": "ved loftet", "prøver": "prøver 1 °C mindre"}.get(status, "erfaring")
        day = dt_util.now().date().isoformat()
        w = hs.setdefault("who", {})
        d = w.setdefault(day, {"rum": {}, "regel": {}})
        d["rum"][who] = round(float(d["rum"].get(who) or 0.0) + mins, 1)
        d["regel"][rule] = round(float(d["regel"].get(rule) or 0.0) + mins, 1)
        for k in sorted(w)[:-14]:
            del w[k]

    def who_decides(self, s: SourceState) -> dict[str, Any] | None:
        """»Hvem bestemmer fremløbet« pr. døgn og for de seneste 7 døgn, i procent af søgningens driftstid (0.47.0)."""
        w = (self.air.get(f"hydro:{s.sid}") or {}).get("who") or {}
        if not w:
            return None
        def pct(d: dict[str, float]) -> dict[str, int]:
            tot = sum(d.values())
            return {k: round(100 * v / tot) for k, v in sorted(d.items(), key=lambda kv: -kv[1])} if tot > 0 else {}
        days = sorted(w)
        wk: dict[str, dict[str, float]] = {"rum": {}, "regel": {}}
        for dd in days[-7:]:
            for part in ("rum", "regel"):
                for k, v in (w[dd].get(part) or {}).items():
                    wk[part][k] = wk[part].get(k, 0.0) + v
        return {"døgn": [{"dag": dd, "timer": round(sum((w[dd].get("rum") or {}).values()) / 60, 1), "rum": pct(w[dd].get("rum") or {}),
                          "regel": pct(w[dd].get("regel") or {})} for dd in days],
                "uge": {"timer": round(sum(wk["rum"].values()) / 60, 1), "rum": pct(wk["rum"]), "regel": pct(wk["regel"])}}

    @staticmethod
    def _low_log(hs: dict[str, Any], t: float, v: float, plan: float, why: str | None) -> None:
        hs.setdefault("low_log", []).append([round(t), v, plan, why])
        hs["low_log"] = hs["low_log"][-96:]

    def flow_search(self, s: SourceState) -> dict[str, Any] | None:
        """Visning af »søg laveste fremløb«: mål nu, loft, status i klart sprog, rummet der bestemmer, lært og loggen."""
        hs = self.air.get(f"hydro:{s.sid}") or {}
        if self.flow_mode(s) != "lavest":
            return None
        now = time.time()
        # Rummenes margen fra målingen nu (0.47.0): søgningen læser rummene, når den regner, men teksten må ikke blive stående
        # med en gammel måling (29/11: »Stue er 0,2 °C under gulvet« i 3 timer, mens stuen målte 20,1–20,3 °C)
        rooms = []
        for x in hs.get("low_rooms") or []:
            r = next((r for r in self.rooms_cfg if r["key"] == x.get("e")), None)
            t, fl = self._state_num(x.get("e")), (self.room_floor(r) if r else None)
            if t is not None and fl is not None:
                m = round(t - fl, 2)
                x = {**x, "t": t, "gulv": fl, "margen": m, "om_3t": round(m + 3 * float(x.get("tendens") or 0.0), 2)}
            rooms.append(x)
        # Under grænsen nu og ikke på vej op (0.49.0): hæves først, når det har stået på i EXP_UP_AFTER_S
        us = hs.get("under_since") or {}
        cold = [x for x in rooms if x["navn"] in us]
        status = hs.get("low_status") or "start"
        holds = {"hæver": LOW_URGENT_HOLD if hs.get("low_stops") else EXP_UP_AFTER_S}
        nxt = (hs.get("low_t") or 0) + holds.get(status, 0)
        nxt_txt = dt_util.as_local(dt_util.utc_from_timestamp(nxt)).strftime("%H:%M") if status in holds and nxt > now else None
        bind = min(rooms, key=lambda x: x["om_3t"]) if rooms else None
        sts = self._onoff_states(s)
        off = bool(sts) and not next(iter(sts.values()))
        low = hs.get("low")
        loft = _num(hs.get("low_loft"))
        if status == "hæver" and low is not None and loft is not None and low >= loft - 0.05:
            # Rummene beder om mere, men målet står ved loftet: der kommer ingen hævning – sig det, som det er
            status, nxt_txt = "loft", None
        cap = low if low is not None else self._low_cap(s, hs, self._state_num(self._id(CONF_OUTDOOR)))
        # Næste planlagte start (første varmetime, der ikke er blokeret)
        start_at = None
        if off:
            for x in (self.plans.get(s.sid) or {}).get("hours") or []:
                if x.get("heat_kw") and not x.get("blocked") and x.get("ts", 0) + 3600 > now:
                    # Rød med kvarterer: er planens starttime rød i de første kvarterer (fx 10:00–10:15), starter den først bagefter
                    start_at = after_red(max(x["ts"], now), self.red_spans)
                    break
        f = lambda v: f"{v:.0f}" if v is not None else "–"  # noqa: E731
        k = float(hs.get("low_raise") or 0.0)
        sk = self._start_k(hs)
        sk_txt = f"; opstarten løftes til retur + {_k_txt(sk)} °C, lært af varmepumpens opstart" if sk > SOFT_OVER_RETURN_K else ""
        base = low if low is not None else cap or 0
        eff = min(base + k, hs.get("low_top") or hs.get("low_loft") or 99) if k else None
        # Forvarmningen, som den faktisk står: loftet kan klippe den – fx når søgningen selv har hævet sit mål, siden planen
        # regnede (planen regner igen ved næste kvarter)
        k = max(0.0, float(round(eff - base))) if eff is not None else 0.0
        eff = eff if k else None
        # Opvarmningen: loftet (retur + prioritetens løft) holder det skrevne mål under planens/søgningens, til gulvet er med
        ap = hs.get("appr") if not off else None
        ap_on = bool(ap and ap.get("aktiv") and ap.get("v") is not None)
        goal_full = eff if eff is not None else base
        # Delvist åbent gulv (0.68.0): planens fremløb for den åbne del står i varmepumpen, og søgningen lærer ikke imens
        lp = hs.get("low_part") if not off else None
        part_on = bool(lp and lp.get("flow") is not None and float(lp["flow"]) > float(goal_full) + 0.5)
        if part_on:
            goal_full = eff = float(lp["flow"])
        if ap_on:
            eff = min(float(goal_full), float(ap["v"]))
        g = hs.get("guard") if not off else None
        if g and g.get("mål") is not None:
            eff = max(eff or 0, g["mål"])
        # Erfaringen for udetemperaturens bånd (0.49.0)
        bk = band(self._state_num(self._id(CONF_OUTDOOR))) or "?"
        ex = (hs.get("exp") or {}).get(bk) or {}
        tr = ex.get("trial") or None
        held_h = round(float((tr or ex).get("held_s") or 0.0) / 3600, 1)
        need_h = (EXP_EVAL_S if tr else EXP_TRY_AFTER_S) / 3600
        exp_txt = (f"Prøver {f(tr['v'])} °C (erfaringen er {f(ex.get('v'))} °C ved {_band_txt(bk)} ude): holdt {held_h:.1f} af {need_h:.0f} timers drift"
                   if tr else (f"Erfaringen ved {_band_txt(bk)} ude er {f(ex.get('v'))} °C"
                               + (" (loftet – intet lært endnu)" if ex.get("src") == "loft" else "")
                               + f": holdt {held_h:.1f} af {need_h:.0f} timers drift, før 1 °C mindre prøves") if ex else "")
        if off:
            when = dt_util.as_local(dt_util.utc_from_timestamp(start_at)).strftime("%H:%M") if start_at else None
            text = (f"{s.name}: off. Næste start {'kl. ' + when if when else 'når planen varmer'} på erfaringen ca. {f(cap)} °C{sk_txt}.")
        elif status == "start":
            text = f"Starter på erfaringen {f(low)} °C{sk_txt} – målet holdes, og rummene vurderes over timer, ikke minutter."
        elif status == "prøver":
            text = f"{exp_txt}. Kommer et rum under grænsen i en time, mens fremløbet står ved prøven, går målet tilbage."
            if cold and not hs.get("exp_binding", True):
                x = min(cold, key=lambda r: r["margen"])
                text += (f" {x['navn']} er {abs(x['margen']):.1f} °C under gulvet, men opvarmningen er endnu ikke nået op på prøven, "
                         f"så det tæller ikke imod den.")
        elif status == "lært":
            text = f"{hs.get('low_why') or 'Ny erfaring'}."
        elif status == "loft":
            x = min(cold, key=lambda r: r["margen"]) if cold else bind
            why = (f"{x['navn']} er {abs(x['margen']):.1f} °C under gulvet og ikke på vej op ({x['tendens']:+.2f} °C/t)" if cold
                   else f"{x['navn']} er på vej under gulvet (om 3 t ca. {x['om_3t']:+.1f} °C)" if x else "rummene beder om mere")
            # Hvorfor søgningen ikke går over loftet, står i kortets »Sådan virker det« – her kun status
            text = f"Holder loftet {f(min(low, loft))} °C – {why}."
        elif status == "hæver" and hs.get("low_stops") and hs.get("low_step"):
            text = f"Hævet til {f(low)} °C – {hs.get('low_why') or 'kompressoren stoppede'}."
        elif status == "hæver" and hs.get("low_stops"):
            text = (f"Hæver til {f((low or 0) + 1)} °C{' kl. ' + nxt_txt if nxt_txt else ''} – kompressoren stoppede efter længere drift: "
                    f"målet var under varmepumpens laveste ydelse.")
        elif status == "hæver" and cold:
            x = min(cold, key=lambda r: r["margen"])
            t0 = _num(us.get(x["navn"]))
            text = (f"Hæver til {f((low or 0) + 1)} °C{' kl. ' + nxt_txt if nxt_txt else ''}, hvis det står på – {x['navn']} er {abs(x['margen']):.1f} °C "
                    f"under gulvet{f' (i {round((now - t0) / 60)} min.)' if t0 else ''} og ikke på vej op ({x['tendens']:+.2f} °C/t).")
        elif cold and not hs.get("exp_binding", True):
            x = min(cold, key=lambda r: r["margen"])
            text = (f"Holder {f(low)} °C – {x['navn']} er {abs(x['margen']):.1f} °C under gulvet, men opvarmningen er endnu ikke "
                    f"nået op på erfaringen, så det tæller ikke imod den. {exp_txt}.")
        elif cold:
            x = min(cold, key=lambda r: r["margen"])
            text = (f"Holder {f(low)} °C – {x['navn']} er {abs(x['margen']):.1f} °C under gulvet; målet hæves først, når det har stået på i "
                    f"{EXP_UP_AFTER_S // 60} min. (et bad eller en udluftning skal ikke styre fremløbet). {exp_txt}.")
        elif bind:
            text = f"Holder {f(low)} °C – {bind['navn']} er tættest på gulvet ({bind['margen']:+.1f} °C). {exp_txt}."
        else:
            text = f"Holder {f(low)} °C. {exp_txt}."
        if k and not off:
            text = f"Forvarmer: {f(goal_full)} °C (søgningens {f(low)} °C + {k:.0f} °C) – ellers holder rummene ikke gennem næste blokering. " + text
        if part_on and lp.get("åben"):
            text = (f"Kun {round(100 * float(lp.get('åben') or 0))} % af gulvet er åbent: {f(goal_full)} °C "
                    f"(søgningens {f(low)} °C gælder hele gulvet og lærer ikke imens). ") + text
        elif part_on:
            text = (f"Økonomi: planen har valgt {_k_txt(lp.get('fuld') or 0)} kW i timen (mere effekt i de billige timer): højst "
                    f"{f(goal_full)} °C (søgningens {f(low)} °C lærer ikke imens). ") + text
        if ap_on and text.startswith("Holder "):
            # opvarmningen holder det skrevne mål lavere: »Holder 35 °C« passer ikke, mens varmepumpen kører 30 (gennemgang 1/12-2026)
            text = "Søgningens mål " + text[len("Holder "):]
        # Løftet er på vej op mod trinnets (0.78.0: højst 1 °C pr. kvarter): vis det, der gælder nu – og hvor det er på vej hen
        ln = _num(ap.get("løft_nu")) if ap_on else None
        rising = ln is not None and ln < ap["løft"] - 0.05
        l_now, kw_now = (ln, ap.get("kw_nu") or ap["kw"]) if rising else ((ap or {}).get("løft"), (ap or {}).get("kw"))
        way = f" (på vej mod + {_k_txt(ap['løft'])} °C, højst {_k_txt(APPR_SLEW_K)} °C pr. kvarter)" if rising else ""
        if ap_on and ap.get("plan"):
            # planen har lagt mindre end prioritetens effekt i timen (0.73.0)
            text = (f"Opvarmning (planens effekt i timen): retur + {_k_txt(l_now)} °C{way} ≈ {_k_txt(kw_now)} kW, "
                    f"op mod {f(goal_full)} °C. Nu {f(ap['v'])} °C. ") + text
        elif ap_on:
            trim = f" (heraf +{ap['trim']} °C: effekten lå under den laveste stabile)" if ap.get("trim") else ""
            text = (f"Opvarmning ({PRIORITY_NAMES.get(ap.get('trin'), ap.get('trin'))}): retur + {_k_txt(l_now + (ap.get('trim') or 0))} °C"
                    f"{way}{trim} ≈ {_k_txt(kw_now)} kW, op mod {f(goal_full)} °C. Nu {f(ap['v'])} °C. ") + text
        if g and g.get("grund") == "opstart":
            text = f"Opstartsløft: {f(g['mål'])} °C (søgningens {f(low)} °C) – retur + {_k_txt(sk)} °C, til flowet er oppe efter starten. " + text
        elif g and g.get("grund") == "stopværn":
            text = (f"Stopværn: {f(g['mål'])} °C (søgningens {f(low)} °C) – fremløbet er tæt på varmepumpens stopgrænse; målet følger med, "
                    f"så kompressoren kører videre. ") + text
        # Målet, der står i varmepumpen nu, og hvornår det ønskede når frem: planens fremløb (fx forvarmning) ændres højst hvert
        # kvarter (kommandoens hold) ved næste planlægning; opstartsløft og stopværn skrives straks
        lg = self._target_now(s)
        want_now = eff if eff is not None else (low if low is not None else cap)
        when_txt = None
        if not off and lg is not None and want_now is not None and abs(float(want_now) - lg) >= 1:
            c = self.commands.get(s.sid) or {}
            t_ok = now if (g and g.get("mål") is not None and g["mål"] >= float(want_now)) else max(
                now, float(c.get("since_flow") or 0) + FLOW_HOLD - SLACK, float(c.get("last_change") or 0) + MIN_GAP - SLACK)
            when_txt = dt_util.as_local(dt_util.utc_from_timestamp(_next_replan(t_ok))).strftime("%H:%M")
        # Gulvenes neutrale retur og søgningens bund (neutral retur + løftet)
        nr_raw = hs.get("neutral") or {}
        nr = self._neutral(hs, now)
        bund = self._neutral_floor(hs)
        if bund is not None and low is not None and not off and low <= bund + 0.05 and not (k or ap_on or g):
            text = f"{text} Målet står ved bunden ({self._floor_source(hs)})."
        loop = hs.get("loop") or {}
        nd = _num(hs.get("nodelta_since"))
        neutral_view = {"v": nr, "målt": _ts_local_iso(nr_raw["t"]) if nr_raw.get("t") else None,
                        "via": nr_raw.get("via"), "alder_min": round((now - nr_raw["t"]) / 60) if nr_raw.get("t") else None,
                        "for_gammel": nr is None and nr_raw.get("v") is not None, "seneste": nr_raw.get("v"),
                        "log": (hs.get("neutral_log") or [])[-48:]} if (s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN)) else None
        return {
            "neutral_retur": neutral_view, "bund": bund, "bund_fra": self._floor_source(hs),
            "fordeler": ({"ind": loop.get("ind"), "retur": loop.get("retur"),
                          "forskel": round(loop["ind"] - loop["retur"], 2) if loop.get("ind") is not None and loop.get("retur") is not None else None,
                          "uden_varme_min": round((now - nd) / 60) if nd is not None else None} if loop else None),
            "aktiv": low is not None and bool(hs.get("start_t")) and not off,
            "slukket": off, "mål": low if low is not None else cap, "loft": hs.get("low_loft"), "forvarmer": k or None, "mål_nu": eff,
            "plan": (self.commands.get(s.sid) or {}).get("flow"), "status": "slukket" if off else status,
            "tekst": _dk_txt(text), "grund": _dk_txt(hs.get("low_why") or ""), "næste_ændring": _ts_local_iso(nxt) if nxt_txt else None,
            "bestemmer": bind["navn"] if bind and not off else None, "kompressorstop": hs.get("low_stops") or 0,
            "startløft": round(sk, 1), "korte_kørsler": hs.get("start_short") or 0, "værn": g or None,
            "sidste_korte": hs.get("short_last"), "mål_vp": lg, "mål_kl": when_txt,
            "næste_start": dt_util.as_local(dt_util.utc_from_timestamp(start_at)).strftime("%H:%M") if off and start_at else None,
            "rum": [{k: x.get(k) for k in ("navn", "t", "gulv", "margen", "tendens", "om_3t")} for x in rooms],
            "lært": {b: e["v"] for b, e in (hs.get("exp") or {}).items() if e.get("src") == "lært"},
            "erfaring": {b: {"v": e.get("v"), "kilde": e.get("src"), "holdt_timer": round(float(e.get("held_s") or 0.0) / 3600, 1),
                             "prøve": ({"v": e["trial"]["v"], "holdt_timer": round(float(e["trial"].get("held_s") or 0.0) / 3600, 1)}
                                       if e.get("trial") else None),
                             "holdt_ikke": sorted((e.get("fail") or {}).keys()) or None}
                         for b, e in (hs.get("exp") or {}).items()},
            "log": (hs.get("low_log") or [])[-48:],
            "opvarmning": self._appr_view(s, hs, ap, goal_full if ap_on else None),
        }

    def _appr_view(self, s: SourceState, hs: dict[str, Any], ap: dict[str, Any] | None, goal: float | None) -> dict[str, Any] | None:
        """Opvarmningen til visning: prioritetens løft og effekt (lært), tabellen løft → effekt, og hvad der gælder lige nu."""
        lv = self._lift_levels(s)
        lift = hs.get("lift") or {}
        if not lift.get("tabel"):
            return None
        return {
            "trin": self.priority(), "lært": _ts_local_iso(lift["t"]) if lift.get("t") else None, "tabel": lift["tabel"],
            "valg": {k: (lv or {}).get(k) for k in ("economy", "balance")}, "fuld": (lv or {}).get("fuld"),
            "aktiv": bool(ap and ap.get("aktiv")), "loft_nu": (ap or {}).get("v"), "løft": (ap or {}).get("løft"),
            # løftet, der gælder nu: på vej op mod trinnets, højst APPR_SLEW_K °C pr. APPR_SLEW_S (0.78.0)
            "løft_nu": (ap or {}).get("løft_nu"),
            "kw": (ap or {}).get("kw"), "trim": (ap or {}).get("trim") or 0, "kw_målt": (ap or {}).get("kw_målt"),
            "mål": goal, "rummene_bestemmer": bool(ap and ap.get("dækker") is False), "behov_kw": hs.get("need_kw"),
            # Økonomiens valg af effekt (0.70.0): rolig drift eller fuld effekt i de billigste timer – og om timen nu er en af dem
            "effekt": (self.plans.get(s.sid) or {}).get("power"), "fuld_nu": bool(ap and ap.get("fuld")),
            # løftet følger planens effekt i timen, som er lavere end prioritetens (0.73.0)
            "plan_nu": bool(ap and ap.get("plan")),
        }

    def hydro_control(self, s: SourceState) -> bool:
        return bool(self.settings.get(f"{s.sid}.{HYDRO_SWITCH}"))

    async def async_set_hydro_control(self, s: SourceState, on: bool) -> None:
        self.settings[f"{s.sid}.{HYDRO_SWITCH}"] = bool(on)
        await self._save()
        await self.async_replan()

    def flow_control(self, s: SourceState) -> bool:
        return bool(self.settings.get(f"{s.sid}.{FLOW_SWITCH}"))

    def _steers_flow(self, s: SourceState) -> bool:
        """Sætter Varmemodel selv fremløbet for kilden? (fremløbskontakten, eller fuld styring med tænd/sluk)"""
        return bool(s.conf.get(CONF_FLOW_TARGET) and (self.settings.get(f"{s.sid}.{FLOW_SWITCH}")
                    or (s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{s.sid}.{HYDRO_SWITCH}"))))

    def _flow_own(self, s: SourceState, now: float | None = None) -> list[tuple[float, float | None]]:
        """Perioderne, hvor Varmemodel selv har sat fremløbet (fra, til – til = None: stadig); gemmes med varmekilden.
        De timer tæller ikke med, når husets eget fremløb læres (``fit_flow``) – ellers lærer loftet af det fremløb, det
        selv har holdt nede. Første gang, mens styringen allerede er i gang (opdatering fra en ældre version), regnes
        perioden fra søgningens første logpunkt eller den ældste gemte skrivning."""
        now = time.time() if now is None else now
        f = self.air.setdefault(f"flow:{s.sid}", {})
        own = f.get("own")
        on = self._steers_flow(s)
        if not isinstance(own, list):
            own = []
            if on:
                hs = self.air.get(f"hydro:{s.sid}") or {}
                first = [_num(x[0]) for x in (hs.get("low_log") or [])[:1] + (f.get("hist") or [])[:1]
                         if isinstance(x, (list, tuple)) and x]
                own.append([min([x for x in first if x] + [now]), None])
        elif on and (not own or own[-1][1] is not None):
            own.append([now, None])
        elif not on and own and own[-1][1] is None:
            own[-1][1] = now
        keep = now - COLLECT_KEEP_DAYS * 86400
        f["own"] = own = [x for x in own if x[1] is None or x[1] >= keep]
        return [(float(a), None if b is None else float(b)) for a, b in own]

    async def async_set_flow_control(self, s: SourceState, on: bool) -> None:
        self.settings[f"{s.sid}.{FLOW_SWITCH}"] = bool(on)
        await self._save()
        await self.async_replan()

    def _loop_num(self, eid: str | None) -> float | None:
        """Fordelerens fremløb/retur (0.47.0): rørfølere falder ofte kort ud – den sidst kendte gyldige værdi bruges i højst
        HOLD_S, og urimelige værdier (under 1 °C eller fra 85 °C) springes over. Så kan de rå følere vælges direkte."""
        if not eid:
            return None
        v = self._state_num(eid)
        now = time.time()
        if v is not None and 1.0 < v < 85.0:  # 85 °C og derover: en rørføler, der fejler (fx en DS18B20 ved opstart)
            self.last_known[eid] = [v, now]
            return v
        lk = self.last_known.get(eid)
        return float(lk[0]) if lk and now - float(lk[1]) <= HOLD_S else None

    def loop_meter(self, s: SourceState) -> dict[str, Any] | None:
        """Gulvkredsens varmemåler (0.57.0): flow (L/min), effekt (kW) og ΔT regnet af dem (effekt ÷ (flow × 4,186/60)), når
        målingen er højst LOOP_METER_FRESH_S gammel. None uden måler; {"gammel": True, ...} med den sidste måling, når den er
        for gammel."""
        fe = s.eid(CONF_LOOP_METER_FLOW)
        if not fe:
            return None
        from .derived import flow_lpm  # noqa: PLC0415
        fs = self.hass.states.get(fe)
        if fs is None or fs.state in ("unavailable", "unknown"):
            return {"gammel": True}
        flow = flow_lpm(_num(fs.state), fs.attributes.get("unit_of_measurement"))
        t = max(fs.last_reported.timestamp() if getattr(fs, "last_reported", None) else 0.0, fs.last_updated.timestamp())
        kw = None
        if pe := s.eid(CONF_LOOP_METER_POWER):
            ps = self.hass.states.get(pe)
            if ps is not None:
                v = _num(ps.state)
                if v is not None:
                    kw = v / 1000.0 if str(ps.attributes.get("unit_of_measurement") or "").strip() == "W" else v
        dt = kw / (flow * WATER_KJ_PER_L_K / 60.0) if kw is not None and flow and flow > 0.5 else None
        tmp = {k: (_num(z.state) if (z := self.hass.states.get(e)) is not None else None) if (e := s.eid(c)) else None
               for k, c in (("ind", CONF_LOOP_METER_SUPPLY), ("retur", CONF_LOOP_METER_RETURN))}
        # 0.58.1: ved en genstart sætter Home Assistant målerens sidste tal igen (fx fra MQTT) – det er ikke et nyt telegram.
        # 0.59.1: tiden for det sidste rigtige telegram huskes, så »sidst kl.« også er rigtig efter en genstart
        key = f"meter_t:{s.sid}"
        if t < self._started + 60:  # type: ignore[attr-defined]
            t_real = _num(self.air.get(key))  # type: ignore[attr-defined]
        else:
            t_real = t
            self.air[key] = round(t)  # type: ignore[attr-defined]
        return {"flow": round(flow, 2) if flow is not None else None, "kw": round(kw, 2) if kw is not None else None,
                "dt": round(dt, 2) if dt is not None else None, **tmp, "t": round(t_real) if t_real else None,
                "gammel": t_real is None or t < self._started + 60 or time.time() - t_real > LOOP_METER_FRESH_S}  # type: ignore[attr-defined]

    def loop_meter_ids(self, s: SourceState) -> list[str]:
        return [e for c in (CONF_LOOP_METER_FLOW, CONF_LOOP_METER_POWER, CONF_LOOP_METER_SUPPLY, CONF_LOOP_METER_RETURN) if (e := s.eid(c))]

    def loop_pump(self, s: SourceState) -> tuple[bool | None, float | None]:
        """Gulvkredsens pumpe (0.47.0): den valgte føler – ellers, når kildens rum har telestater, kører den, når mindst én er
        åben (en pumpe, der stopper, når alle kredse er lukket). Giver (kører, siden); (None, None) uden noget at gå efter."""
        if pe := s.eid(CONF_LOOP_PUMP) or s.eid(CONF_LOOP_PUMP_SWITCH):
            ps = self.hass.states.get(pe)
            if ps is None or ps.state in ("unavailable", "unknown"):
                return None, None
            return ps.state == "on", ps.last_changed.timestamp()
        vs = [self.hass.states.get(r["valve"]) for r in self.rooms_cfg if r.get("valve") and self.room_source(r) is s]
        vs = [v for v in vs if v is not None and v.state not in ("unavailable", "unknown")]
        if not vs:
            return None, None
        opn = [v for v in vs if v.state in ("on", "open", "heat", "heating")]
        if opn:
            return True, min(v.last_changed.timestamp() for v in opn)
        return False, max(v.last_changed.timestamp() for v in vs)

"""Varmt vand – en del af koordinatoren (0.48.0: delt op efter ansvar).

Varmt vand: planen for tanken, skrivningen til varmepumpen, elpatronen og vagten på virkningen.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial
import logging
import time
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import State, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import aggregate as agg
from .common import ONOFF_VERIFY_S, SourceState, _dk_txt, _num, _ts
from .const import (
    BATH_NOW,
    CONF_COMPRESSOR,
    CONF_DHW,
    CONF_DHW_BOOST,
    CONF_DHW_FALLBACK,
    CONF_DHW_HEATER,
    CONF_DHW_HEATER_POWER,
    CONF_WATER_METER,
    CONF_DHW_SWITCH,
    CONF_DHW_TARGET,
    CONF_DHW_TEMP,
    CONF_ELECTRICITY,
    CONF_OUTDOOR,
    CONF_PLANT_ROOM,
    DHW_CONTROL,
    DHW_FINISH_CHECK_S,
    DHW_FINISH_GAP,
    DHW_FINISH_MAX_S,
    DHW_FINISH_RISE,
    DHW_FINISH_START_S,
    DHW_FINISH_WAIT_S,
    DHW_GAP_MAX,
    DHW_MAX_WRITES,
    DHW_PRIORITY,
    DHW_TIMES,
    DHW_WATCH_AFTER_RUN_S,
    DHW_WATCH_S,
    PRIORITY_DEFAULT,
)
from .dhw import (
    DhwHour,
    TankModel,
    _at as _at_series,
    finishing,
    heater_energy,
    learn_tank,
    merge_runs,
    plan_dhw,
    run_pause,
)
from .planner import PRIORITIES, PlanHour

_LOGGER = logging.getLogger(__name__)


class DhwControl:
    """Varmt vand: planen for tanken, skrivningen til varmepumpen, elpatronen og vagten på virkningen."""

    def _dhw_learn_sync(self, s: SourceState) -> dict[str, Any] | None:
        """Tankens model lært af de seneste ti døgns målinger (``dhw.learn_tank``): tanktemperaturen, varmepumpens
        opvarmninger, målet i varmepumpen og elmåleren."""
        tank, dhw, tgt, el, comp = (s.eid(k) for k in (CONF_DHW_TEMP, CONF_DHW, CONF_DHW_TARGET, CONF_ELECTRICITY, CONF_COMPRESSOR))
        heat_e, heat_p, wm = s.eid(CONF_DHW_HEATER), s.eid(CONF_DHW_HEATER_POWER), s.eid(CONF_WATER_METER)
        if not tank:
            return None
        end = dt_util.utcnow()
        start = end - timedelta(days=10)
        out_e = self._id(CONF_OUTDOOR)
        ids = [e for e in (tank, dhw, tgt, comp, heat_e, heat_p, wm, out_e) if e]
        res = history.get_significant_states(self.hass, start, end, ids, include_start_time_state=True, significant_changes_only=False)
        temps = [(z.last_updated.timestamp(), v) for z in res.get(tank, []) if isinstance(z, State) and (v := _num(z.state)) is not None]
        ch = [(z.last_changed.timestamp(), z.state == "on") for z in res.get(dhw, []) if isinstance(z, State) and z.state not in ("unknown", "unavailable")] if dhw else []
        hp_runs = agg.intervals(ch, end.timestamp()) if ch else []
        water = [(z.last_changed.timestamp(), v) for z in res.get(wm, []) if isinstance(z, State) and (v := _num(z.state)) is not None] if wm else []
        runs = hp_runs
        h_on: list[tuple[float, bool]] = []
        if heat_e:
            # Elpatronen er med i opvarmningerne (0.47.0): den kan varme alene (varmepumpen starter ikke over sin egen grænse)
            # eller tage toppen, når varmepumpen er stoppet – og dens el er med i prisen pr. grad
            h_on = [(z.last_changed.timestamp(), z.state == "on") for z in res.get(heat_e, []) if isinstance(z, State)
                    and z.state not in ("unknown", "unavailable")]
            runs = merge_runs(hp_runs + (agg.intervals(h_on, end.timestamp()) if h_on else []))
        targets = []
        plain = bool(tgt) and tgt.split(".", 1)[0] in ("sensor", "number", "input_number")  # ellers står målet i attributten temperature
        for z in res.get(tgt, []) if tgt else []:
            if isinstance(z, State) and (v := _num(z.state) if plain else _num(z.attributes.get("temperature"))) is not None:
                targets.append((z.last_updated.timestamp(), v))
        cum: list[tuple[float, float]] = []
        if el and runs:
            st = statistics_during_period(self.hass, start, end, {el}, "5minute", {"energy": "kWh"}, {"change"})
            tot = 0.0
            for x in st.get(el, []):
                cum.append((_ts(x["start"]), tot))
                tot += max(0.0, _num(x.get("change")) or 0.0)
            if h_on and cum:
                pw = None
                if heat_p:
                    unit_kw = str((self.hass.states.get(heat_p).attributes.get("unit_of_measurement") if self.hass.states.get(heat_p) else "W") or "W").lower() == "kw"
                    pw = [(z.last_updated.timestamp(), v if unit_kw else v / 1000) for z in res.get(heat_p, [])
                          if isinstance(z, State) and (v := _num(z.state)) is not None]
                hcum = heater_energy(h_on, pw, self.setting("dhw_heater_kw"), end.timestamp())
                cum = [(t, round(v + (_at_series(hcum, t) or 0.0), 4)) for t, v in cum]
        plant = self._state_num(self._id(CONF_PLANT_ROOM)) if self._id(CONF_PLANT_ROOM) else None
        prev = (self.air.get(f"dhw:{s.sid}") or {}).get("model")
        m = learn_tank(temps, runs, lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).hour, plant if plant is not None else 20.0,
                       targets=targets or None, el=cum or None, prev=TankModel.from_dict(prev) if prev else None,
                       gap_runs=hp_runs if heat_e else None, water=water or None,
                       out=[(z.last_updated.timestamp(), v) for z in res.get(out_e, []) if isinstance(z, State) and (v := _num(z.state)) is not None]
                       if out_e else None)
        if comp and runs:
            # Pausen i rumvarmen, når en opvarmning slutter (kompressoren står ved skiftet tilbage)
            cc = [(z.last_changed.timestamp(), z.state == "on") for z in res.get(comp, []) if isinstance(z, State) and z.state not in ("unknown", "unavailable")]
            if (pz := run_pause(runs, agg.intervals(cc, end.timestamp()) if cc else [])) is not None:
                m.pause = pz
        return {**m.as_dict(), "t": round(end.timestamp())}

    def _dhw_heater_on(self, s: SourceState) -> bool:
        """Elpatronen i tanken er tændt lige nu (kun med en valgt elpatron-føler)."""
        st = self.hass.states.get(s.eid(CONF_DHW_HEATER) or "")
        return st is not None and st.state == "on"

    def _dhw_heater_kw(self, s: SourceState) -> float:
        """Elpatronens effekt (kW): effektmåleren, når der er valgt en, ellers »Elpatronens effekt«."""
        if (pe := s.eid(CONF_DHW_HEATER_POWER)) and (st := self.hass.states.get(pe)) and (v := _num(st.state)) is not None:
            return max(0.0, v if str(st.attributes.get("unit_of_measurement") or "W").lower() == "kw" else v / 1000)
        return self.setting("dhw_heater_kw")

    def _dhw_heater_tick(self, s: SourceState, now: float, on: bool) -> dict[str, Any] | None:
        """Elpatronens el i dag (kWh el): effekten siden sidste gennemregning lagt til, mens den var tændt (0.47.0). Den
        regnes ved hvert skift af elpatronen og hver gennemregning, så den sidst kendte effekt gælder til næste gang."""
        if not s.eid(CONF_DHW_HEATER):
            return None
        st = self.air.setdefault(f"heater:{s.sid}", {})
        day = dt_util.now().date().isoformat()
        t, p = _num(st.get("t")), _num(st.get("kw"))
        if t is not None and p is not None and 0 < now - t < 3 * 3600:
            inc = p * (now - t) / 3600
            st["kwh"] = round(float(st.get("kwh") or 0.0) + inc, 3)
            st["total"] = round(float(st.get("total") or 0.0) + inc, 4)  # tælleren »Elpatron el« (0.51.0) nulstilles aldrig
        if st.get("day") != day:
            st.update(day=day, kwh=0.0, runs=0)
        if on and not st.get("on"):
            st["runs"] = int(st.get("runs") or 0) + 1
            st["since"] = round(now)
        kw = self._dhw_heater_kw(s) if on else 0.0
        st.update(t=round(now, 1), kw=round(kw, 3), on=on)
        return {"on": on, "kw": round(kw, 2), "kwh_today": round(float(st.get("kwh") or 0.0), 2), "runs_today": int(st.get("runs") or 0),
                "since": st.get("since") if on else None, "measured": bool(s.eid(CONF_DHW_HEATER_POWER))}

    def dhw_energy_tick(self, s: SourceState, now: float | None = None) -> None:
        """Varmt vands el som tæller (0.51.0): elmålerens stigning, mens varmepumpen laver varmt vand, lægges til. Regnes ved
        hvert skift af elmåleren, varmt vand og elpatronen, så hvert stykke tid hører til den tilstand, det begyndte i – som
        en HA-skabelon med effekten, mens varmt vand er on. Elpatronen tælles for sig (den sidder ikke på varmepumpens måler)."""
        now = time.time() if now is None else now
        st = self.air.setdefault(f"dhwe:{s.sid}", {})
        v = self._state_num(s.eid(CONF_ELECTRICITY) or "")
        ds = self.hass.states.get(s.eid(CONF_DHW) or "")
        if v is not None:
            last = _num(st.get("m"))
            if last is not None and st.get("on") and 0.0 <= v - last < 5.0:
                st["vp"] = round(float(st.get("vp") or 0.0) + v - last, 4)
            st["m"], st["on"] = v, ds is not None and ds.state == "on"
        if s.eid(CONF_DHW_HEATER):
            self._dhw_heater_tick(s, now, self._dhw_heater_on(s))

    def dhw_energy(self, s: SourceState) -> dict[str, float]:
        """Tællerne (kWh el): varmepumpens el til varmt vand og elpatronens el."""
        st = self.air.get(f"dhwe:{s.sid}") or {}
        return {"vp": float(st.get("vp") or 0.0), "heater": float((self.air.get(f"heater:{s.sid}") or {}).get("total") or 0.0)}

    def dhw_priority(self) -> str:
        """Varmt vands egen prioritet (økonomi – balance – komfort)."""
        v = self.settings.get(DHW_PRIORITY)
        return v if v in PRIORITIES else PRIORITY_DEFAULT

    async def async_set_dhw_priority(self, option: str) -> None:
        self.settings[DHW_PRIORITY] = option
        await self._save()
        await self.async_replan()

    def dhw_time(self, key: str) -> str:
        return str(self.settings.get(key) or dict(DHW_TIMES)[key])

    async def async_set_dhw_time(self, key: str, value: str) -> None:
        self.settings[key] = value
        await self._save()
        await self.async_replan()

    def _dhw_use(self) -> list[bool] | None:
        """Brugstiden for varmt vand som 24 timer på døgnet, når brugeren har sat den (fra ≠ til); ellers None = den lærte."""
        try:
            a, b = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in (self.dhw_time("dhw_use_start"), self.dhw_time("dhw_use_end")))
        except (ValueError, IndexError):
            return None
        if a == b:
            return None
        # en time er brugstid, når den rører perioden (fra kl. 06:30 tæller timen kl. 06 med)
        return [(lambda lo, hi: (a < hi and b > lo) if a < b else (hi > a or lo < b))(h * 60, h * 60 + 60) for h in range(24)]

    def dhw_control(self, s: SourceState) -> bool:
        return bool(self.settings.get(f"{s.sid}.{DHW_CONTROL}"))

    async def async_set_dhw_control(self, s: SourceState, on: bool) -> None:
        self.settings[f"{s.sid}.{DHW_CONTROL}"] = bool(on)
        await self._save()
        await self.async_replan()

    @staticmethod
    def _dhw_target_of(st: State | None) -> float | None:
        """Målet for varmt vand, som en entitet viser det (føler/tal: tilstanden; climate/water_heater: temperature)."""
        if st is None:
            return None
        return _num(st.state) if st.domain in ("sensor", "number", "input_number") else _num(st.attributes.get("temperature"))

    def _dhw_seen(self, sw_e: str | None, tg_e: str | None = None) -> tuple[bool | None, float | None]:
        """Varmt vand, som entiteterne viser det: (til/fra, mål). None = ukendt (mangler eller svarer ikke).
        Uden egen mål-entitet læses målet fra til/fra-entiteten (en water_heater har begge dele)."""
        sw = self.hass.states.get(sw_e or "")
        on = None if sw is None or sw.state in ("unknown", "unavailable") else (
            sw.state not in ("off", "idle") if sw.domain in ("water_heater", "climate") else sw.state == "on")
        tg = self.hass.states.get(tg_e or "") if tg_e else (sw if sw is not None and sw.domain in ("water_heater", "climate") else None)
        return on, self._dhw_target_of(tg)

    async def _dhw_plan(self, s: SourceState, hours: list[PlanHour], now: float) -> None:
        """Planen for varmt vand: med en tankføler læres tanken af målingerne, og opvarmningerne lægges i de billigste
        frie timer, så tanken holder »mindst« i brugstiden – også gennem en lang blokering, så godt det kan lade sig gøre.
        Ved siden af vises, hvad varmepumpen faktisk står på. Planen skrives kun til varmepumpen, når »Varmemodel styrer
        varmt vand« er slået til (``_dhw_apply``)."""
        tank_e = s.eid(CONF_DHW_TEMP)
        if not tank_e or not hours:
            self.dhw.pop(s.sid, None)
            return
        self._dhw_hours[s.sid] = hours
        st = self.air.setdefault(f"dhw:{s.sid}", {})
        if not st.get("model") or now - float((st.get("model") or {}).get("t") or 0) > 86400 or "pause" not in st["model"]:
            # Læres ved første plan og derefter en gang i døgnet (og igen, når modellen er fra en ældre udgave)
            m = await get_instance(self.hass).async_add_executor_job(self._dhw_learn_sync, s)
            if m:
                st["model"] = m
        tank = self._state_num(tank_e)
        if tank is None:
            self.dhw[s.sid] = {**(self.dhw.get(s.sid) or {}), "tank": None, "updated": now}
            return
        model = TankModel.from_dict(st.get("model"))
        t_min, t_normal, t_high = (self.setting(k) for k in ("dhw_min", "dhw_normal", "dhw_high"))
        if s.eid(CONF_DHW_BOOST):
            boost_st = self.hass.states.get(s.eid(CONF_DHW_BOOST) or "")
            boost = boost_st is not None and boost_st.state == "on"
        else:
            boost = self.flag(BATH_NOW, s)  # Varmemodels egen »Bad nu« (0.47.0), der slår sig selv fra
        run_min = max(1.0, (t_normal - t_min) / model.heat) if model.heat > 0 else 30.0  # en almindelig opvarmnings længde

        def blocked(h: PlanHour) -> bool:
            # en delvist fri time kan bruges, når den frie del ligger først og er lang nok til en opvarmning
            return h.blocked or (h.free < 1 and (h.free_end or h.free * 60 < run_min))

        hrs = [DhwHour(ts=h.ts, price=h.price, blocked=blocked(h), hour=dt_util.as_local(dt_util.utc_from_timestamp(h.ts)).hour, t_out=h.t_out) for h in hours
               if h.ts + 3600 > now]
        if not hrs:
            return
        frac0 = min(1.0, max(0.0, (hrs[0].ts + 3600 - now) / 3600))
        use = self._dhw_use()
        prio = self.dhw_priority()
        # Varmepumpen nu: til/fra og målet, så planen kan sammenlignes med det, der står i varmepumpen
        on, tg_v = self._dhw_seen(s.eid(CONF_DHW_SWITCH), s.eid(CONF_DHW_TARGET))
        run_st = self.hass.states.get(s.eid(CONF_DHW) or "")
        # en opvarmning i gang regnes færdig til det mål, varmepumpen står på – også når varmepumpen selv er stoppet, men
        # tanken stadig stiger mod målet (fx en elpatron, der tager toppen over kompressorens egen grænse, 0.44.3: uden det
        # slukkede Varmemodel varmt vand ved 42 °C, tre sekunder efter kompressoren stoppede, og målet 45 °C blev aldrig nået)
        hp_on = run_st is not None and run_st.state == "on"
        # Elpatronen alene er også en opvarmning (0.47.0): 30/11-2026 kl. 06:17 startede varmepumpen ikke (tanken lå over dens
        # egen startgrænse), elpatronen tog over efter sine 10 minutter – og Varmemodel slukkede ved planens slut kl. 06:47
        # midt i opvarmningen, ved 42,4 °C mod målet 45 °C
        heater_on = self._dhw_heater_on(s)
        run_on = hp_on or heater_on
        heater = self._dhw_heater_tick(s, now, heater_on)
        fin = finishing(st.get("fin"), run_on, on, tank, tg_v, now, DHW_FINISH_GAP, DHW_FINISH_RISE, DHW_FINISH_WAIT_S, DHW_FINISH_MAX_S,
                        DHW_FINISH_START_S)
        if run_on or fin:
            st["last_run"] = round(now)  # til vagten: en pause lige efter en opvarmning er ikke en fejl
        if fin:
            st["fin"] = fin
        else:
            st.pop("fin", None)
        tail = bool(fin) and not run_on  # varmepumpen er stoppet, men tanken kører færdig
        if tail and not self._stopped and not self._dhw_pending.get(f"r:{s.sid}"):
            # se til tanken igen om lidt: stiger den stadig?
            self._dhw_pending[f"r:{s.sid}"] = async_call_later(self.hass, DHW_FINISH_CHECK_S, partial(self._dhw_refresh, s.sid))
        going = tg_v if ((run_on or tail) and on and tg_v is not None and tg_v > tank) else None
        plan = await self.hass.async_add_executor_job(
            partial(plan_dhw, hrs, tank, model, t_min, t_normal, t_high, prio, boost, frac0, use, going))
        actual = None if on is None else ("off" if not on else "high" if tg_v is not None and tg_v >= t_high - 0.25 and t_high > t_normal else "normal")
        ctl = self.dhw_control(s)
        self.dhw[s.sid] = {"plan": plan, "tank": tank, "model": st.get("model"), "learned": bool(model.hours or model.runs),
                           "limits": {"min": t_min, "normal": t_normal, "high": t_high}, "boost": boost, "priority": prio,
                           "running": going is not None, "tail": tail and going is not None, "stalled": st.get("stalled"),
                           "use": plan.get("use"), "use_set": use is not None, "control": ctl,
                           "actual": {"state": actual, "target": tg_v}, "agree": None if actual is None else actual == plan["state"],
                           "writes": st.get("writes") if st.get("day") == dt_util.now().date().isoformat() else 0, "last": st.get("last"),
                           "fallback": st.get("fallback"), "heater": heater,
                           # den del af hver time, varmt vand tager fra rumvarmen (opvarmningen + pausen omkring den) – kun når
                           # Varmemodel selv styrer varmt vand, ellers er det ikke denne plan, der kører
                           "busy": ({x["ts"]: round(min(0.9, (x["min"] + model.pause) / 60), 2) for x in plan["hours"] if x["run"]} if ctl else {}),
                           "updated": now}

    async def _dhw_write_onoff(self, eid: str, on: bool) -> None:
        """Varmt vand til/fra på en entitet: kontakt (til/fra) eller water_heater (driftstilstand)."""
        dom = eid.split(".", 1)[0]
        if dom == "water_heater":
            st = self.hass.states.get(eid)
            modes = [m for m in (st.attributes.get("operation_list") or [] if st else []) if m != "off"]
            mode = "off" if not on else ("heat_pump" if "heat_pump" in modes or not modes else modes[0])
            await self.hass.services.async_call("water_heater", "set_operation_mode", {"entity_id": eid, "operation_mode": mode}, blocking=True)
        else:
            await self.hass.services.async_call(dom, "turn_on" if on else "turn_off", {"entity_id": eid}, blocking=True)

    def _dhw_clamp(self, eid: str | None, target: float | None) -> float | None:
        """Målet holdt inden for det, entiteten tager imod (min_temp/max_temp eller min/max) – ellers ville et mål uden for
        området blive skrevet igen og igen."""
        st = self.hass.states.get(eid or "")
        if target is None or st is None:
            return target
        lo, hi = (_num(st.attributes.get(k)) for k in (("min", "max") if st.domain in ("number", "input_number") else ("min_temp", "max_temp")))
        return min(max(target, lo if lo is not None else target), hi if hi is not None else target)

    async def _dhw_write_target(self, eid: str, target: float) -> bool:
        """Varmt vands mål på en entitet, der kan skrives til (climate, water_heater, number); en føler kan ikke."""
        dom = eid.split(".", 1)[0]
        if dom in ("climate", "water_heater"):
            await self.hass.services.async_call(dom, "set_temperature", {"entity_id": eid, "temperature": target}, blocking=True)
        elif dom in ("number", "input_number"):
            await self.hass.services.async_call(dom, "set_value", {"entity_id": eid, "value": target}, blocking=True)
        else:
            return False
        return True

    def _dhw_later(self, s: SourceState, delay: float) -> None:
        """Tjek varmt vand igen om lidt: slog skrivningen igennem? Højst ét ventende tjek pr. kilde."""
        sid = s.sid
        if self._stopped or self._dhw_pending.get(sid):
            return

        async def _again(_now: Any) -> None:
            self._dhw_pending.pop(sid, None)
            if self._stopped:
                return
            try:
                async with self._replan_lock:
                    await self._dhw_apply(s, time.time(), recheck=True)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("%s: tjek af varmt vand fejlede", s.name, exc_info=True)

        self._dhw_pending[sid] = async_call_later(self.hass, delay, _again)

    async def _dhw_apply(self, s: SourceState, now: float, recheck: bool = False) -> None:
        """Skriv planens varmt vand til varmepumpen, når »Varmemodel styrer varmt vand« er slået til.

        Fra / til med mål: først målet, så til – som man ville gøre det i hånden. I en blokering (også et dyrt kvarter lige
        nu) er det fra, medmindre »bad nu« er tændt. En opvarmning, der er i gang, får lov at køre færdig, når planen
        skifter til fra uden for en blokering (et stop midt i den er endnu et kompressorstop). Der skrives kun ved en
        forskel; ``ONOFF_VERIFY_S`` efter tjekkes det (``recheck``), og står varmepumpen ikke som ønsket – eller svarer den
        primære entitet ikke – skrives der til reserven (fx producentens sky)."""
        if self._stopped or not self.dhw_control(s):
            return
        d = self.dhw.get(s.sid) or {}
        plan = d.get("plan")
        sw_e, tg_e, fb_e = s.eid(CONF_DHW_SWITCH), s.eid(CONF_DHW_TARGET), s.eid(CONF_DHW_FALLBACK)
        if not plan or not sw_e:
            return
        if recheck:
            # Efter en skrivning: vis det, varmepumpen står på nu – ikke det, den stod på, da planen blev lagt (0.44.0:
            # »Varmepumpen: on (højt) – planen er en anden« stod i op til et kvarter, efter Varmemodel selv havde slukket)
            on2, tg2 = self._dhw_seen(sw_e, tg_e)
            lim = d.get("limits") or {}
            th, tn = lim.get("high"), lim.get("normal")
            act2 = None if on2 is None else ("off" if not on2 else "high" if tg2 is not None and th is not None and tn is not None
                                             and tg2 >= th - 0.25 and th > tn else "normal")
            d["actual"], d["agree"] = {"state": act2, "target": tg2}, (None if act2 is None else act2 == plan["state"])
            self._notify()
        st = self.air.setdefault(f"dhw:{s.sid}", {})
        day = dt_util.now().date().isoformat()
        if st.get("day") != day:
            st["day"], st["writes"] = day, 0
        want, target = plan["state"], plan["target"]
        first = (plan.get("hours") or [{}])[0]
        blocked = (self.live_blocked() or bool(first.get("blocked"))) and not d.get("boost")
        if blocked:
            want, target = "off", None
        run_st = self.hass.states.get(s.eid(CONF_DHW) or "")
        hp_running = run_st is not None and run_st.state == "on"
        running = hp_running or self._dhw_heater_on(s)  # elpatronen alene er også en opvarmning i gang (0.47.0)
        writable = ("climate", "water_heater", "number", "input_number")

        def diff(on_now: bool | None, cur_t: float | None, t_eid: str) -> tuple[bool, bool, float | None]:
            """(sluk nu, tænd nu, mål der skal skrives) set fra én entitets side."""
            off_now = want == "off" and on_now is not False and (blocked or not running)  # en opvarmning i gang kører færdig uden for en blokering
            on_needed = want != "off" and on_now is not True
            g = self._dhw_clamp(t_eid, target) if want != "off" and t_eid.split(".", 1)[0] in writable else None
            return off_now, on_needed, g if g is not None and (cur_t is None or abs(cur_t - g) >= 0.5) else None

        on_now, cur_t = self._dhw_seen(sw_e, tg_e)
        self._dhw_watch(s, st, d, want, cur_t if cur_t is not None else target, on_now, running or bool(d.get("tail")), blocked, now,
                        hp_running)
        ok = on_now is not None
        # målet kan kun skrives til en entitet, der kan sættes (en føler viser det kun)
        off_now, on_needed, t_needed = diff(on_now, cur_t, tg_e or sw_e)
        if ok and not (off_now or on_needed or t_needed is not None):
            st.pop("retry", None)
            return
        if st.get("writes", 0) >= DHW_MAX_WRITES:
            if not st.get("stopped"):
                st["stopped"] = True
                _LOGGER.warning("%s: over %s skrivninger til varmt vand i dag – Varmemodel holder pause til i morgen", s.name, DHW_MAX_WRITES)
            return
        st.pop("stopped", None)
        wrote: list[str] = []
        via = "primary"
        try:
            if ok and not recheck:
                if off_now:
                    await self._dhw_write_onoff(sw_e, False)
                    wrote.append("off")
                if t_needed is not None and await self._dhw_write_target(tg_e or sw_e, t_needed):
                    wrote.append(f"mål {t_needed:.0f} °C")
                if on_needed:
                    await self._dhw_write_onoff(sw_e, True)
                    wrote.append("on")
            elif fb_e:
                # Tjekket viser, at varmepumpen ikke står som ønsket – eller den primære entitet svarer ikke: skriv til
                # reserven, hvis den heller ikke viser det ønskede
                via = "fallback"
                f_on, f_t = self._dhw_seen(fb_e)
                f_off, f_onn, f_tn = diff(f_on, f_t, fb_e)
                if f_tn is not None and await self._dhw_write_target(fb_e, f_tn):
                    wrote.append(f"reserve: mål {f_tn:.0f} °C")
                if f_off or f_onn:
                    await self._dhw_write_onoff(fb_e, want != "off")
                    wrote.append("reserve: til" if want != "off" else "reserve: fra")
                if wrote:
                    st["fallback"] = {"t": round(now), "state": want}
                    _LOGGER.warning("%s: varmt vand stod ikke som ønsket (%s) – skrevet via reserven", s.name, want)
            elif not st.get("retry"):
                st["retry"] = round(now)
                _LOGGER.warning("%s: varmt vand står ikke som ønsket (%s), og der er ingen reserve at skrive til", s.name, want)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("%s: kunne ikke skrive varmt vand (%s)", s.name, want, exc_info=True)
        if wrote:
            st["writes"] = st.get("writes", 0) + len(wrote)
            st["last"] = {"t": round(now), "state": want, "target": target, "wrote": wrote, "via": via}
            d["writes"], d["last"], d["fallback"] = st["writes"], st["last"], st.get("fallback")
            self._notify()  # »seneste skrivning« på føleren med det samme
        if not recheck:
            self._dhw_later(s, ONOFF_VERIFY_S)

    def _dhw_watch(self, s: SourceState, st: dict[str, Any], d: dict[str, Any], want: str, target: float | None,
                   on_now: bool | None, running: bool, blocked: bool, now: float, hp_running: bool | None = None) -> None:
        """Vagt på virkningen (0.45.0): varmt vand er slået til med et mål over tanken, men varmepumpen varmer ikke, og
        tanken stiger ikke. Efter DHW_WATCH_S sendes én driftsbesked, og kortet viser det. Når varmepumpen så går i gang,
        rettes tankens startgrænse til det, der blev set – så planen ved, hvor langt ned tanken skal, før der kan varmes.

        29/11-2026 stod varmt vand »on« i fire timer uden opvarmning, fordi varmepumpens egen startgrænse lå under tanken,
        og kortet viste, at alt var i orden."""
        key = f"dhw:{s.sid}"
        tank = self._state_num(s.eid(CONF_DHW_TEMP))
        stalled = st.get("stalled")
        if running:
            if stalled and hp_running is not False and tank is not None and target is not None and isinstance(st.get("model"), dict):
                # nu gik den i gang: så langt under målet skulle tanken altså ned (kun varmepumpen selv – elpatronen
                # siger intet om varmepumpens startgrænse)
                seen = min(DHW_GAP_MAX, round(target - tank + 0.2, 1))
                if seen > float(st["model"].get("gap") or 0.0):
                    st["model"] = {**st["model"], "gap": seen, "gap_t": round(now - 600)}
                    _LOGGER.info("%s: varmt vand gik først i gang %.1f °C under målet – startgrænsen er rettet", s.name, seen)
            st.pop("wait", None)
            st.pop("stalled", None)
            d.pop("stalled", None)
            self._drift_clear(key)
            return
        waiting = (want != "off" and on_now is True and not blocked and tank is not None and target is not None
                   and tank < target - DHW_FINISH_GAP and now - float(st.get("last_run") or 0.0) > DHW_WATCH_AFTER_RUN_S)
        if not waiting:
            st.pop("wait", None)
            if want == "off" or on_now is False:
                st.pop("stalled", None)
                d.pop("stalled", None)
            return
        w = st.get("wait")
        if not w or tank >= float(w["tank"]) + DHW_FINISH_RISE:
            st["wait"] = {"t": round(now), "tank": tank}  # begynder at vente – eller tanken stiger: noget varmer
            return
        if now - float(w["t"]) < DHW_WATCH_S or stalled:
            return
        st["stalled"] = d["stalled"] = {"t": w["t"], "tank": round(tank, 1), "target": target}
        mins = round((now - float(w["t"])) / 60)
        self._drift_msg(key, "Varmt vand: varmepumpen varmer ikke",
                        _dk_txt(f"Varmt vand har været slået til i {mins} min., men tanken står på {tank:.1f} °C."),
                        _dk_txt(f"{s.name}: varmt vand har været slået til i {mins} min. med målet {target:.0f} °C, men varmepumpen "
                                f"varmer ikke, og tanken står på {tank:.1f} °C. Varmepumpens egen startgrænse ligger formentlig "
                                f"lavere. Tjek dens indstillinger for varmt vand, hvis tanken skal varmes nu."))
        self._notify()

    @callback
    def _on_dhw_state(self, event: Any) -> None:
        """»Bad nu« skifter, eller en opvarmning begynder/slutter: læg planen for varmt vand igen og skriv den."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or new.state == old.state or new.state in ("unavailable", "unknown") or old.state in ("unavailable", "unknown"):
            return
        eid = event.data.get("entity_id")
        for s in self.sources.values():
            key = f"r:{s.sid}"  # højst én ventende ny plan pr. kilde (afmeldes ved stop sammen med tjekkene)
            if (eid in (s.eid(CONF_DHW_BOOST), s.eid(CONF_DHW), s.eid(CONF_DHW_HEATER)) and s.eid(CONF_DHW_TEMP)
                    and not self._dhw_pending.get(key) and not self._stopped):
                self._dhw_pending[key] = async_call_later(self.hass, 3, partial(self._dhw_refresh, s.sid))

    @callback
    def _on_dhw_tank(self, event: Any) -> None:
        """Tanken krydser »mindst« nedad: læg planen for varmt vand igen og skriv den med det samme (0.44.1: 29/11-2026 tømte
        flere bade tanken fra 50 til 14 °C på et kvarter, og opvarmningen begyndte først ved næste faste gennemregning)."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or self._stopped:
            return
        a, b = _num(old.state), _num(new.state)
        if a is None or b is None or b >= a:
            return
        eid = event.data.get("entity_id")
        for s in self.sources.values():
            t_min = ((self.dhw.get(s.sid) or {}).get("limits") or {}).get("min")
            key = f"r:{s.sid}"
            if s.eid(CONF_DHW_TEMP) == eid and t_min is not None and a >= t_min > b and not self._dhw_pending.get(key):
                self._dhw_pending[key] = async_call_later(self.hass, 3, partial(self._dhw_refresh, s.sid))

    async def _dhw_refresh(self, sid: str, _now: Any = None) -> None:
        self._dhw_pending.pop(f"r:{sid}", None)
        s = self.sources.get(sid)
        hours = self._dhw_hours.get(sid)
        if s is None or self._stopped or not hours:
            return
        try:
            async with self._replan_lock:
                now = time.time()
                await self._dhw_plan(s, hours, now)
                await self._dhw_apply(s, now)
            self._notify()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("%s: varmt vand kunne ikke planlægges efter et skift", s.name)

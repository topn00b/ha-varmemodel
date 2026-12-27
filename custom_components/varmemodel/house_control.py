"""Huset omkring varmekilderne (0.47.0): termostaterne, cirkulationen efter et stop og fyringssæsonen.

Før lå det som automationer i Home Assistant. Nu bor det i Varmemodel, så en installation kun skal pege på enheder og
følere: rummenes termostater (climate), fordelerens fremløb og retur og varmepumpens tænd/sluk.

- **Termostaterne følger Varmemodel:** mens varmepumpen varmer, står hvert rums termostat på gulv + båndet + 0,5 °C
  (+ »jeg fryser«), så kredsene er åbne, og fremløbet styrer – planen stopper selv ved gulv + bånd, og telestaten er kun
  sikkerheden (0.61.0). Er varmepumpen slukket, åbnes de (gulv + »åbnes med«), så gulvkredsens pumpe kan cirkulere vandet.
  En termostat står aldrig under gulvet (0.61.0: før lukkedes de på termostatens laveste, når cirkulationen var slut –
  formålsløst, nu hvor Varmemodel styrer pumpen).
- **Cirkulation efter stop:** varmepumpen slukket i mindst 30 min., og fordelerens ind − retur under grænsen i et stykke
  tid (gulvet giver ikke mere) – eller den længste tid er gået: så er cirkulationen slut.
- **Gulvkredsens pumpe (0.57.0, valgfri kontakt):** kører, mens varmepumpens egen pumpe eller kompressoren kører og 10 min.
  efter (restvarmen ud i gulvet), og under cirkulation efter et stop – ellers slukket. Ukendt kompressor: pumpen tændes (den sikre side).
- **Fyringssæsonen:** døgnets middeltemperatur i vejrudsigten under »fyringssæson under« giver fyringssæson, over
  »… over« ingen – og et skift skal have stået et døgn. »Drift« kan låse den (varme, slukket, køling). Uden for
  fyringssæsonen varmer Varmemodel ikke: varmepumperne slukkes én gang, og termostaterne står på gulvet.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    AIR_SWITCH,
    CIRC_SWITCH,
    CONF_COMFORT_OFFSET,
    CONF_COMPRESSOR,
    CONF_FLOW_RATE,
    CONF_LOOP_PUMP_SWITCH,
    PUMP_OFF_TEST,
    PUMP_TEST,
    CONF_LOOP_RETURN,
    CONF_LOOP_SUPPLY,
    CONF_PUMP_RUNNING,
    HYDRO_SWITCH,
    IM_COLD,
    LOOP_PUMP_FLOW_MIN,
    LOOP_PUMP_RUN_ON_S,
    LOOP_PUMP_SETTLE_MAX_S,
    LOOP_PUMP_SETTLE_S,
    OPERATING_MODE,
    OPERATING_MODES,
    SEASON_DEBOUNCE_S,
    SOURCE_HYDRONIC,
    THERMO_MAX_WRITES,
    THERMO_SWITCH,
)

_LOGGER = logging.getLogger(__name__)

CIRC_MIN_OFF_S = 1800  # cirkulationen dømmes tidligst så længe efter, varmepumpen slukkede
THERMO_MARGIN_K = 0.5  # termostaten står så meget over gulv + bånd, mens varmepumpen varmer: planens loft er gulv + bånd (0.61.0)


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def season_step(st: dict[str, Any], mean_24h: float | None, on_below: float, off_above: float, now: float,
                debounce: float = SEASON_DEBOUNCE_S) -> dict[str, Any]:
    """Fyringssæsonen som tilstand: 'heating' eller 'neutral'. Den rå vurdering skifter med hysterese (under ``on_below``
    fyring, over ``off_above`` ingen, imellem uændret); tilstanden følger først, når den rå har stået ``debounce`` sekunder.
    Uden vejrudsigt bevares alt."""
    st = dict(st or {})
    st.setdefault("state", "heating")
    st.setdefault("raw", st["state"])
    st.setdefault("raw_since", now)
    if mean_24h is not None:
        st["mean"] = round(mean_24h, 1)
        raw = "heating" if mean_24h < on_below else "neutral" if mean_24h > off_above else st["raw"]
        if raw != st["raw"]:
            st["raw"], st["raw_since"] = raw, now
    if st["raw"] != st["state"] and now - float(st["raw_since"]) >= debounce:
        st["state"], st["since"] = st["raw"], now
    return st


def circulation_step(st: dict[str, Any], on: bool | None, dt: float | None, stop_dt: float, stop_s: float, max_s: float,
                     now: float) -> dict[str, Any]:
    """Cirkulationen efter et stop: ``stopped`` sættes, når varmepumpen har været slukket i mindst CIRC_MIN_OFF_S, og
    fordelerens ind − retur (``dt``) har ligget under ``stop_dt`` i ``stop_s`` sekunder – eller når den har været slukket i
    ``max_s`` (0 = ingen grænse). Varmepumpen tændt: alt nulstilles. Ukendt tænd/sluk: uændret. Et udfald på føleren
    bruger den sidst kendte forskel, så nedtællingen ikke starter forfra."""
    st = dict(st or {})
    if on is None:
        return st
    if on:
        return {}
    st.setdefault("off_since", now)
    if dt is not None:
        st["dt"] = round(dt, 2)
    d = _num(st.get("dt"))
    if d is not None and d < stop_dt:
        st.setdefault("low_since", now)
    else:
        st.pop("low_since", None)
    off = now - float(st["off_since"])
    if not st.get("stopped"):
        low = st.get("low_since")
        if (low is not None and now - float(low) >= stop_s and off >= CIRC_MIN_OFF_S) or (max_s > 0 and off >= max_s):
            st["stopped"], st["stopped_at"] = True, round(now)
            st["why"] = "max" if not (low is not None and now - float(low) >= stop_s) else "dt"
    return st


def own_flow(off_at: float | None, flow_at: float | None, now: float) -> bool:
    """Er flowet gennem varmepumpen vand, som gulvkredsens pumpe selv satte i gang, før den stoppede (``off_at``)? Ja, når det
    blev målt (``flow_at``) før stoppet eller inden for LOOP_PUMP_SETTLE_S efter. Uden det tænder pumpen sig selv igen: 121
    gange på 14 døgn i et hus med bypass (0.100.4). Efter LOOP_PUMP_SETTLE_MAX_S gælder det flow, der står."""
    return (off_at is not None and flow_at is not None
            and flow_at - off_at < LOOP_PUMP_SETTLE_S and now - off_at < LOOP_PUMP_SETTLE_MAX_S)


def pump_wanted(comp: str | None, comp_since: float | None, source_on: bool | None, circ: dict[str, Any] | None,
                circ_on: bool, now: float, run_on_s: float = LOOP_PUMP_RUN_ON_S, hp_pump: str | None = None,
                hp_flow: float | None = None, loop_on: bool = False) -> tuple[bool, str]:
    """Skal gulvkredsens pumpe køre? Giver (kør, hvorfor). Kompressoren kører → ja; stoppet for under ``run_on_s`` → ja
    (restvarmen); varmepumpen slukket og cirkulationen efter stoppet ikke slut → ja; ukendt kompressor → ja (den sikre
    side); ellers nej. Kører varmepumpens egen cirkulationspumpe (``hp_pump`` = "on"), kører gulvkredsens pumpe også –
    så de to pumper i serie aldrig presser mod hinanden (0.57.2). Det samme, når varmepumpen har flow (``hp_flow`` over
    LOOP_PUMP_FLOW_MIN) – det følger den faktiske pumpe bedre end dens status (0.57.3). Men kun, mens gulvkredsens pumpe
    står (``loop_on`` falsk): med bypassen åben trækker den selv vand gennem varmepumpen, og det flow må ikke holde den
    tændt (0.59.3) – eller tænde den igen, mens vandet løber ud efter et stop (``own_flow``)."""
    if hp_flow is not None and hp_flow > LOOP_PUMP_FLOW_MIN and not loop_on:
        return True, "flow i varmepumpen"
    if hp_pump == "on":
        return True, "varmepumpens pumpe kører"
    if comp not in ("on", "off"):
        return True, "kompressor ukendt"
    if comp == "on":
        return True, "kompressoren kører"
    if comp_since is not None and now - comp_since < run_on_s:
        return True, "efterløb"
    if circ_on and source_on is False and not (circ or {}).get("stopped"):
        return True, "cirkulation efter stop"
    return False, "ingen varme at fordele"


def thermostat_target(floor: float, on: bool, heating: bool, band: float, boost: float, open_k: float,
                      t_min: float, t_max: float, step: float, margin: float = THERMO_MARGIN_K, shuts: bool = True) -> float:
    """Termostatens mål: varmepumpen varmer → gulv + bånd + ``margin`` (+ »jeg fryser«); slukket → gulv + »åbnes med«;
    uden for fyringssæsonen → gulvet. Aldrig under gulvet (0.61.0). Rundet op til termostatens trin og holdt inden for
    dens grænser (højst 30 °C).

    ``shuts=False`` (0.71.2): rummets kreds står altid åben, så termostaten styrer ingen ventil – den skal hverken holde
    kredsen åben, mens der varmes, eller åbne den for cirkulationen bagefter. Den står på rummets gulv (+ »jeg fryser« i
    fyringssæsonen) og kalder derfor kun på varme, når rummet reelt er under sit mål."""
    if not heating:
        v = floor
    elif not shuts:
        v = floor + boost
    elif on:
        v = floor + band + margin + boost
    else:
        v = floor + max(open_k, 0.0)
    v = math.ceil(v / step - 1e-9) * step if step > 0 else v
    return max(t_min, min(t_max, 30.0, v))


class HouseControl:
    """Blandes ind i koordinatoren: bruger dens hass, indstillinger, rum og kilder."""

    # ---- fyringssæson og drift
    def operating_mode(self) -> str:
        v = self.settings.get(OPERATING_MODE)
        return v if v in OPERATING_MODES else "auto"

    async def async_set_operating_mode(self, option: str) -> None:
        was = self.heating_season()
        self.settings[OPERATING_MODE] = option
        if was and not self.heating_season():
            self._season_ended = True
        await self._save()
        await self.async_replan()
        await self._house_tick()

    def season(self) -> dict[str, Any]:
        return self.air.get("season") or {"state": "heating"}

    def heating_season(self) -> bool:
        """Må der varmes? »Drift«: varme = altid, slukket/køling = aldrig, auto = fyringssæsonen."""
        mode = self.operating_mode()
        if mode == "heating":
            return True
        if mode in ("off", "cooling"):
            return False
        return self.season().get("state") != "neutral"

    def _season_update(self, fc: dict[int, float], h0: int, t_now: float | None, now: float) -> None:
        temps = [fc[h0 + k * 3600] for k in range(24) if h0 + k * 3600 in fc]
        mean = sum(temps) / len(temps) if len(temps) >= 12 else t_now
        was = self.heating_season()
        self.air["season"] = season_step(self.air.get("season") or {}, mean, self.setting("season_on_below"),
                                         self.setting("season_off_above"), now)
        self.air["season"]["timer"] = len(temps) if len(temps) >= 12 else 0  # vejrudsigtens timer i snittet (0 = udeføleren nu)
        if was and not self.heating_season():
            self._season_ended = True
            _LOGGER.info("Varmemodel: fyringssæsonen er slut (døgnets middel %.1f °C) – varmen slukkes", mean if mean is not None else float("nan"))

    async def _season_cleanup(self) -> None:
        """Fyringssæsonen er lige slut: luft-luft-varmepumper, Varmemodel styrer, slukkes én gang (en køling får lov at stå).
        Den vandbårne slukkes af styringen selv (uden for sæsonen er alt blokeret), og termostaterne går til gulvet."""
        for s in self.sources.values():
            if s.kind == SOURCE_HYDRONIC or not self.air_setting(s, AIR_SWITCH):
                continue
            clim = self.air_climate(s)
            st = self.hass.states.get(clim) if clim else None
            if st is not None and st.state not in ("off", "cool", "dry", "fan_only", "unavailable", "unknown"):
                try:
                    await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": clim, "hvac_mode": "off"}, blocking=True)
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("%s: kunne ikke slukkes ved fyringssæsonens slutning", s.name)

    # ---- tænd/sluk og cirkulation
    def source_on(self, s: Any) -> bool | None:
        """Varmepumpen varmer (tænd/sluk-entiteten, den primære først); None, når ingen svarer."""
        sts = self._onoff_states(s)
        return next(iter(sts.values())) if sts else None

    def circulation(self, s: Any) -> dict[str, Any]:
        return self.air.get(f"circ:{s.sid}") or {}

    def _circ_update(self, s: Any, now: float) -> None:
        if not (s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN)) or not self.settings.get(f"{s.sid}.{CIRC_SWITCH}", True):
            self.air.pop(f"circ:{s.sid}", None)
            return
        a, b = self._loop_num(s.eid(CONF_LOOP_SUPPLY)), self._loop_num(s.eid(CONF_LOOP_RETURN))
        dt = a - b if a is not None and b is not None else None
        before = bool(self.circulation(s).get("stopped"))
        st = circulation_step(self.circulation(s), self.source_on(s), dt, self.setting("circulation_stop_dt"),
                              self.setting("circulation_stop_min") * 60, self.setting("circulation_max_h") * 3600, now)
        self.air[f"circ:{s.sid}"] = st
        if st.get("stopped") and not before:
            _LOGGER.info("%s: cirkulationen efter stoppet er slut (%s) – gulvkredsens pumpe stopper", s.name,
                         "gulvet giver ikke mere" if st.get("why") == "dt" else "længste tid nået")

    # ---- termostaterne
    def thermostat_rooms(self, s: Any) -> list[dict[str, Any]]:
        return [r for r in self.rooms_cfg if r.get("thermostat") and self.room_source(r) is s]

    def thermostat_plan(self, s: Any) -> list[dict[str, Any]]:
        """Hvert rums termostat: målet nu, og hvad den står på."""
        out = []
        on = self.source_on(s)
        heating = self.heating_season()
        band = self.setting(CONF_COMFORT_OFFSET)
        boost = self.setting("boost_delta") if self.flag(IM_COLD) else 0.0
        open_k = self.setting("thermostat_open")
        for r in self.thermostat_rooms(s):
            floor = self.room_floor(r)
            st = self.hass.states.get(r["thermostat"])
            if floor is None or st is None or st.state in ("unavailable", "unknown"):
                out.append({"rum": r["name"], "e": r["thermostat"], "mål": None, "står": None})
                continue
            at = st.attributes
            t_min, t_max = _num(at.get("min_temp")) or 5.0, _num(at.get("max_temp")) or 35.0
            stp = _num(at.get("target_temp_step")) or 0.5
            # »altid åben«: ingen telestat at holde åben – termostaten viser kun, om rummet er under sit mål (0.71.2)
            shuts = not r.get("always_open")
            tgt = thermostat_target(floor, bool(on), heating, band, boost, open_k, t_min, t_max, stp, shuts=shuts)
            out.append({"rum": r["name"], "e": r["thermostat"], "mål": tgt, "står": _num(at.get("temperature")), "gulv": floor,
                        **({} if shuts else {"åben": True})})
        return out

    async def _thermostats_apply(self, s: Any) -> None:
        """Skriv målene til termostaterne, der står forkert – én ad gangen med 3 s imellem (skyen bag dem tåler ikke
        mange kald på en gang), højst THERMO_MAX_WRITES pr. termostat pr. døgn. Kører i baggrunden."""
        if not self.settings.get(f"{s.sid}.{THERMO_SWITCH}") or self.source_on(s) is None:
            return
        task = self._thermo_tasks.get(s.sid)
        if task is not None and not task.done():
            return

        async def _run() -> None:
            day = dt_util.now().date().isoformat()
            w = self.air.setdefault(f"thermo:{s.sid}", {})
            if w.get("day") != day:
                w.clear()
                w["day"] = day
            for x in self.thermostat_plan(s):
                if self._stopped:
                    return
                if x["mål"] is None or x["står"] is None or abs(x["står"] - x["mål"]) < 0.25:
                    continue  # står den ikke på noget kendt (fx slukket), skrives der ikke i blinde (0.48.0)
                n = int((w.get("n") or {}).get(x["e"]) or 0)
                if n >= THERMO_MAX_WRITES:
                    continue
                try:
                    await self.hass.services.async_call("climate", "set_temperature", {"entity_id": x["e"], "temperature": x["mål"]},
                                                        blocking=True)
                    w.setdefault("n", {})[x["e"]] = n + 1
                    w["last"] = {"t": round(time.time()), "e": x["e"], "mål": x["mål"]}
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("%s: termostaten %s kunne ikke sættes til %s °C", s.name, x["e"], x["mål"])
                await asyncio.sleep(3)

        self._thermo_tasks[s.sid] = self.hass.async_create_background_task(_run(), f"varmemodel_thermostats_{s.sid}")

    def pump_state(self, s: Any) -> dict[str, Any]:
        return self.air.get(f"pump:{s.sid}") or {}

    def hp_flow(self, s: Any) -> float | None:
        """Flowet gennem varmepumpen i L/min (indstillingen »vandets flow gennem varmepumpen«), None uden."""
        fe = s.eid(CONF_FLOW_RATE)
        st = self.hass.states.get(fe) if fe else None
        if st is None:
            return None
        from .derived import flow_lpm  # noqa: PLC0415
        return flow_lpm(_num(st.state), st.attributes.get("unit_of_measurement"))

    async def _pump_apply(self, s: Any, now: float | None = None) -> None:
        """Gulvkredsens pumpe (0.57.0): tænd/sluk kontakten efter ``pump_wanted`` – kun med »Varmemodel styrer
        varmepumpen« slået til, og kun når kontakten svarer."""
        sw = s.eid(CONF_LOOP_PUMP_SWITCH)
        if not sw:
            return
        now = time.time() if now is None else now
        cst = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        comp = cst.state if cst is not None else None
        since = cst.last_changed.timestamp() if cst is not None else None
        circ_on = bool(self.settings.get(f"{s.sid}.{CIRC_SWITCH}", True)) and bool(s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN))
        hps = self.hass.states.get(s.eid(CONF_PUMP_RUNNING) or "")
        st = self.hass.states.get(sw)
        cur = st.state if st is not None else None
        fs = self.hass.states.get(s.eid(CONF_FLOW_RATE) or "")
        own = cur == "on" or own_flow(st.last_changed.timestamp() if st is not None else None,
                                      fs.last_reported.timestamp() if fs is not None else None, now)
        want, why = pump_wanted(comp, since, self.source_on(s), self.circulation(s), circ_on, now,
                                hp_pump=hps.state if hps is not None else None, hp_flow=self.hp_flow(s), loop_on=own)
        test = self.flag(PUMP_TEST, s)
        off_test = self.flag(PUMP_OFF_TEST, s)
        if test:
            want, why = True, "test (knap)"
        elif off_test:
            # 0.65.0: brugerens forsøg – pumpen står, også mens varmepumpen kører (varmepumpens egen pumpe trækker alene)
            want, why = False, "slukket (test)"
        ctl = bool(self.settings.get(f"{s.sid}.{HYDRO_SWITCH}"))
        prev = self.pump_state(s)
        rec = {"ønsket": want, "hvorfor": why, "står": cur, "styrer": ctl, "skrevet": prev.get("skrevet"),
               **({"test": True} if test or (prev.get("test") and cur == "on" and not want) else {}),
               **({"sluk_test": True} if off_test else {})}
        # Tænd må den altid (to pumper i serie skal ikke presse mod hinanden); sluk kun, når Varmemodel styrer – eller når
        # det var testen, der tændte den (0.62.1)
        if cur in ("on", "off") and (cur == "on") != want and (ctl or want or prev.get("test") or off_test):
            try:
                await self.hass.services.async_call(sw.split(".")[0], "turn_on" if want else "turn_off", {"entity_id": sw}, blocking=True)
                rec["skrevet"] = {"t": round(now), "til": "on" if want else "off", "hvorfor": why}
                _LOGGER.info("%s: gulvkredsens pumpe %s (%s)", s.name, "tændt" if want else "slukket", why)
            except Exception:  # noqa: BLE001
                _LOGGER.warning("%s: gulvkredsens pumpe %s kunne ikke %s", s.name, sw, "tændes" if want else "slukkes")
        self.air[f"pump:{s.sid}"] = rec

    async def _house_tick(self, now: float | None = None) -> None:
        """Hvert 5. minut og ved varmepumpens tænd/sluk: cirkulationen og termostaterne for hver vandbåren kilde."""
        now = time.time() if now is None else now
        for s in self.sources.values():
            if s.kind != SOURCE_HYDRONIC:
                continue
            try:
                self._circ_update(s, now)
                await self._thermostats_apply(s)
                await self._pump_apply(s, now)
            except Exception:  # noqa: BLE001 – huset omkring må aldrig vælte planen
                _LOGGER.exception("%s: termostater/cirkulation fejlede", s.name)
        if getattr(self, "_season_ended", False):
            self._season_ended = False
            await self._season_cleanup()

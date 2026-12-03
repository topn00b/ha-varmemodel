"""Husets knapper og gulve – en del af koordinatoren (0.48.0: delt op efter ansvar).

Husets knapper og gulve (0.47.0): kontakterne (rød, jeg fryser, ferie), rummenes gulve og overtagelsen af hjælpere.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from .common import SourceState, _num
from .const import (
    BATH_NOW,
    PUMP_OFF_TEST,
    PUMP_TEST,
    PUMP_TEST_H,
    CONF_BLOCK_ENTITY,
    CONF_BLOCK_NOW_ENTITY,
    CONF_BLOCK_NOW_STATES,
    CONF_BOOST_ENTITY,
    CONF_DHW_BOOST,
    CONF_PRICE_CAP_ENTITY,
    CONF_PRICE_ENTITY,
    CONF_ROOM_MIN_ENTITY,
    IM_COLD,
    RED_BLOCKS,
    ROOM_FLOOR,
    SUBENTRY_ROOM,
    SUBENTRY_SOURCE,
    TIMED_SWITCHES,
    VACATION,
    VACATION_FLOOR_MIN,
)

_LOGGER = logging.getLogger(__name__)


class HouseSettings:
    """Husets knapper og gulve (0.47.0): kontakterne (rød, jeg fryser, ferie), rummenes gulve og overtagelsen af hjælpere."""

    def flag(self, key: str, s: SourceState | None = None) -> bool:
        """Husets (eller en kildes) kontakt, fx »Rød: ingen varme«. En kontakt med udløb (»Jeg fryser«, »Bad nu«) er on, til
        dens timer er gået."""
        k = f"{s.sid}.{key}" if s is not None else key
        if (hours := self._timed_hours(key)) is not None:
            since = _num(self.settings.get(f"{k}_since"))
            return since is not None and time.time() < since + hours * 3600
        return bool(self.settings.get(k))

    def flag_since(self, key: str, s: SourceState | None = None) -> float | None:
        k = f"{s.sid}.{key}" if s is not None else key
        return _num(self.settings.get(f"{k}_since")) if self.flag(key, s) else None

    def _timed_hours(self, key: str) -> float | None:
        if key == BATH_NOW:
            return self.setting("dhw_boost_hours")
        if key in (PUMP_TEST, PUMP_OFF_TEST):
            return PUMP_TEST_H
        return self.setting(TIMED_SWITCHES[key]) if key in TIMED_SWITCHES else None

    async def async_set_flag(self, key: str, on: bool, s: SourceState | None = None) -> None:
        k = f"{s.sid}.{key}" if s is not None else key
        if self._timed_hours(key) is not None:
            if on:
                self.settings[f"{k}_since"] = round(time.time())
            else:
                self.settings.pop(f"{k}_since", None)
        else:
            self.settings[k] = bool(on)
        await self._save()
        await self.async_replan()
        await self._house_tick()

    def _expire_flags(self, now: float) -> bool:
        """Kontakter med udløb, hvis tid er gået, slås fra (gemmes ved næste gennemregning). True = noget udløb."""
        gone = False
        timed = (*TIMED_SWITCHES, BATH_NOW, PUMP_TEST, PUMP_OFF_TEST)
        for k in [k for k in self.settings if k.endswith("_since")]:
            base = k[: -len("_since")]
            key = base.split(".", 1)[1] if "." in base else base
            if key not in timed:
                continue  # kun kontakterne med udløb – andre indstillinger røres ikke
            hours = self._timed_hours(key)
            since = _num(self.settings.get(k))
            if hours is None or since is None or now >= since + hours * 3600:
                self.settings.pop(k, None)
                gone = True
        return gone

    def helpers_to_take_over(self) -> list[str]:
        """De hjælpere i Home Assistant, Varmemodel kan overtage (0.47.0): rummenes gulve, prisloftet, »jeg fryser«, »bad nu«
        og en tidsplan-entitet med røde timer (Varmemodel regner selv zonerne af prisen)."""
        out = [r["min_entity"] for r in self.rooms_cfg if r.get("min_entity") and r.get("subentry_id")]
        for k in (CONF_PRICE_CAP_ENTITY, CONF_BOOST_ENTITY):
            if self.conf.get(k):
                out.append(self.conf[k])
        if self.conf.get(CONF_PRICE_ENTITY):
            out += [self.conf[k] for k in (CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY) if self.conf.get(k)]
        out += [s.eid(CONF_DHW_BOOST) for s in self.sources.values() if s.eid(CONF_DHW_BOOST)]
        return out

    async def async_take_over_helpers(self) -> list[str]:
        """Overtag hjælperne (knappen »Overtag hjælperne«): værdierne nu bliver Varmemodels egne tal og kontakter, og
        hjælperne fjernes fra opsætningen – i én opdatering, så integrationen kun genindlæses én gang. Røde timer fra en
        tidsplan-entitet afløses af Varmemodels egne zoner med »Rød: ingen varme« slået til."""
        hass, entry = self.hass, self.entry
        done: list[str] = []
        subs: list[tuple[Any, dict[str, Any]]] = []
        for sid, sub in entry.subentries.items():
            data = dict(sub.data)
            if sub.subentry_type == SUBENTRY_ROOM and (eid := data.pop(CONF_ROOM_MIN_ENTITY, None)):
                if (v := self._state_num(eid)) is not None:
                    self.settings[f"{sid}.{ROOM_FLOOR}"] = v
                subs.append((sub, data))
                done.append(eid)
            elif sub.subentry_type == SUBENTRY_SOURCE and (eid := data.pop(CONF_DHW_BOOST, None)):
                st = hass.states.get(eid)
                if st is not None and st.state == "on":
                    self.settings[f"{sid}.{BATH_NOW}_since"] = round(st.last_changed.timestamp())
                subs.append((sub, data))
                done.append(eid)
        new_data, new_opts = dict(entry.data), dict(entry.options)
        conf = {**new_data, **new_opts}
        if eid := conf.get(CONF_PRICE_CAP_ENTITY):
            if (v := self._state_num(eid)) is not None:
                self.settings["price_cap"] = v
            done.append(eid)
        if eid := conf.get(CONF_BOOST_ENTITY):
            st = hass.states.get(eid)
            if st is not None and st.state == "on":
                self.settings[f"{IM_COLD}_since"] = round(st.last_changed.timestamp())
            done.append(eid)
        drop = [CONF_PRICE_CAP_ENTITY, CONF_BOOST_ENTITY]
        if conf.get(CONF_PRICE_ENTITY) and (conf.get(CONF_BLOCK_ENTITY) or conf.get(CONF_BLOCK_NOW_ENTITY)):
            self.settings[RED_BLOCKS] = True
            done += [conf[k] for k in (CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY) if conf.get(k)]
            drop += [CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY, CONF_BLOCK_NOW_STATES]
        for d in (new_data, new_opts):
            for k in drop:
                d.pop(k, None)
        if not done:
            return []
        await self._save(force=True)
        self._bulk_until = time.time() + 30  # opdateringerne herunder skal ikke genindlæse hver for sig
        for sub, data in subs:
            hass.config_entries.async_update_subentry(entry, sub, data=data)
        hass.config_entries.async_update_entry(entry, data=new_data, options=new_opts)
        _LOGGER.info("Varmemodel har overtaget hjælperne: %s", ", ".join(done))
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return done

    def room_floor(self, r: dict[str, Any], vacation: bool = True) -> float | None:
        """Rummets gulv (°C): en valgt hjælper (læses som før), ellers Varmemodels eget tal for rummet (0.47.0), ellers det
        sidst sete fra hjælperen (så værdien følger med, når hjælperen fjernes fra opsætningen), ellers opsætningens faste tal.
        Under »Ferie« er gulvet »Ferie sænker gulvene med« lavere, dog aldrig under VACATION_FLOOR_MIN."""
        seen = self.air.setdefault("floors_seen", {})
        v: float | None = None
        if r.get("min_entity"):
            v = self._state_num(r["min_entity"])
            if v is not None and seen.get(r["key"]) != v:
                seen[r["key"]] = v
        else:
            sid = r.get("subentry_id")
            v = _num(self.settings.get(f"{sid}.{ROOM_FLOOR}")) if sid else None
            if v is None:
                v = _num(seen.get(r["key"]))
            if v is None:
                v = _num(r.get("min"))
        if v is not None and vacation and self.flag(VACATION):
            v = max(VACATION_FLOOR_MIN, v - self.setting("vacation_drop")) if v > VACATION_FLOOR_MIN else v
        return v

    async def async_set_room_floor(self, r: dict[str, Any], value: float) -> None:
        """Sæt rummets gulv: i den valgte hjælper, når der er en – ellers Varmemodels eget tal."""
        if eid := r.get("min_entity"):
            dom = eid.split(".", 1)[0]
            if dom in ("input_number", "number"):
                await self.hass.services.async_call(dom, "set_value", {"entity_id": eid, "value": value}, blocking=True)
            return
        if sid := r.get("subentry_id"):
            self.settings[f"{sid}.{ROOM_FLOOR}"] = float(value)
            await self._save()
            await self.async_replan()
            await self._house_tick()

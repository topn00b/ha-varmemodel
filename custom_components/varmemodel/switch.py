"""Kontakt pr. luft-luft-kilde: Varmemodel styrer varmepumpen (fra = kun anbefaling)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VarmemodelConfigEntry
import time as _time

from .const import BATH_NOW, PUMP_OFF_TEST, CIRC_SWITCH, CONF_LOOP_PUMP_SWITCH, PUMP_TEST, CONF_BOOST_ENTITY, CONF_DHW_BOOST, CONF_LOOP_RETURN, CONF_LOOP_SUPPLY, IM_COLD, SOURCE_HYDRONIC, THERMO_SWITCH, HOUSE_SWITCHES, AIR_BOOST, AIR_SWITCH, AIR_VENT_RED, AIR_VENT_SWITCH, CONF_ASSIST, CONF_DHW_SWITCH, CONF_DHW_TEMP, CONF_FLOW_TARGET, CONF_ONOFF_TARGET, DHW_CONTROL, FLOW_SWITCH, HYDRO_SWITCH
from .entity import VarmemodelEntity
from .sensor import SourceEntity


async def async_setup_entry(hass: HomeAssistant, entry: VarmemodelConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    hyd = any(x.kind == SOURCE_HYDRONIC for x in c.sources.values())
    # »Jeg fryser« for huset kun med en vandbåren kilde og uden en valgt hjælper (0.47.0)
    async_add_entities([HouseSwitch(c, k) for k in HOUSE_SWITCHES if k != IM_COLD or (hyd and not c.conf.get(CONF_BOOST_ENTITY))])
    for sid, s in c.sources.items():
        if s.kind == SOURCE_HYDRONIC:
            ents = []
            if c.thermostat_rooms(s):
                ents.append(SourceFlagSwitch(c, s, THERMO_SWITCH, False))
            if s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN):
                ents.append(SourceFlagSwitch(c, s, CIRC_SWITCH, True))
            if s.eid(CONF_DHW_TEMP) and not s.eid(CONF_DHW_BOOST):
                ents.append(SourceTimedSwitch(c, s, BATH_NOW))
            if s.eid(CONF_LOOP_PUMP_SWITCH):
                ents.append(SourceTimedSwitch(c, s, PUMP_TEST))  # 0.62.1: kør gulvkredsens pumpe nu (test), højst 1 time
                ents.append(SourceTimedSwitch(c, s, PUMP_OFF_TEST))  # 0.65.0: sluk gulvkredsens pumpe nu (test), højst 1 time
            if ents:
                async_add_entities(ents, config_subentry_id=sid)
        if c.air_climate(s):
            async_add_entities([AirControlSwitch(c, s), AirBoostSwitch(c, s)], config_subentry_id=sid)
            if s.conf.get(CONF_ASSIST):
                async_add_entities([AirVentSwitch(c, s), AirVentSwitch(c, s, AIR_VENT_RED)], config_subentry_id=sid)
        else:
            if s.conf.get(CONF_FLOW_TARGET):
                async_add_entities([FlowControlSwitch(c, s)], config_subentry_id=sid)
            if s.conf.get(CONF_ONOFF_TARGET):
                async_add_entities([HydroControlSwitch(c, s)], config_subentry_id=sid)
            if s.eid(CONF_DHW_TEMP) and s.eid(CONF_DHW_SWITCH):
                async_add_entities([DhwControlSwitch(c, s)], config_subentry_id=sid)


class HouseSwitch(VarmemodelEntity, SwitchEntity):
    """Husets egne valg som kontakter (0.47.0), fx »Rød: ingen varme«."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: Any, key: str) -> None:
        super().__init__(coordinator, key)
        self.key = key

    @property
    def is_on(self) -> bool:
        return self.coordinator.flag(self.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        hours = self.coordinator._timed_hours(self.key)
        return {"until": _until(self.coordinator.flag_since(self.key), hours)} if hours is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_flag(self.key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_flag(self.key, False)


class SourceFlagSwitch(SourceEntity, SwitchEntity):
    """En vandbåren kildes valg som kontakt (0.47.0): »Varmemodel styrer termostaterne«, »Cirkulation efter stop«."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: Any, s: Any, key: str, default: bool) -> None:
        super().__init__(coordinator, s, key)
        self.key, self.default = key, default

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.settings.get(f"{self.src.sid}.{self.key}", self.default))

    async def _set(self, on: bool) -> None:
        self.coordinator.settings[f"{self.src.sid}.{self.key}"] = on
        await self.coordinator._save()
        await self.coordinator.async_replan()
        await self.coordinator._house_tick()
        self.coordinator._notify()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class SourceTimedSwitch(SourceEntity, SwitchEntity):
    """»Bad nu« pr. vandbåren kilde (0.47.0): varmt vand »højt« med det samme – slår sig selv fra efter »Bad nu gælder højst«.
    »Test gulvkredsens pumpe« (0.62.1): pumpen kører nu, uanset planen – slår sig selv fra efter en time."""

    def __init__(self, coordinator: Any, s: Any, key: str) -> None:
        super().__init__(coordinator, s, key)
        self.key = key

    @property
    def is_on(self) -> bool:
        return self.coordinator.flag(self.key, self.src)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        since = self.coordinator.flag_since(self.key, self.src)
        return {"until": _until(since, self.coordinator._timed_hours(self.key))}

    async def async_turn_on(self, **kwargs: Any) -> None:
        # 0.65.0: »tænd« og »sluk« af gulvkredsens pumpe udelukker hinanden – den nye afløser den gamle
        other = {PUMP_TEST: PUMP_OFF_TEST, PUMP_OFF_TEST: PUMP_TEST}.get(self.key)
        if other and self.coordinator.flag(other, self.src):
            self.coordinator.settings.pop(f"{self.src.sid}.{other}_since", None)
        await self.coordinator.async_set_flag(self.key, True, self.src)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_flag(self.key, False, self.src)


def _until(since: float | None, hours: float | None) -> str | None:
    from homeassistant.util import dt as dt_util

    if since is None or hours is None:
        return None
    return dt_util.as_local(dt_util.utc_from_timestamp(since + hours * 3600)).isoformat()


class AirControlSwitch(SourceEntity, SwitchEntity):
    """Til: Varmemodel skriver tænd/sluk, blæser og setpunkt til klimaentiteten. Fra: kun anbefaling."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: Any, s: Any) -> None:
        super().__init__(coordinator, s, AIR_SWITCH)

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.air_setting(self.src, AIR_SWITCH))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_air(self.src, AIR_SWITCH, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_air(self.src, AIR_SWITCH, False)


class AirVentSwitch(AirControlSwitch):
    """Ventilationens kontakter. »Varmemodel styrer ventilationen« – til: Varmemodel tænder og slukker ventilationen, der
    fordeler varmen, og sætter dens hastighed (højst »Ventilation maks.« dag/nat); fra: ventilationen styres andetsteds –
    Varmemodel viser kun, hvad den ville gøre. »Kører også i blokerede timer« (0.74.0) – til: ventilationen flytter
    den varme, der er ved enheden, også i blokerede timer; fra: slukket i blokerede timer (undtagen »Jeg fryser«)."""

    def __init__(self, coordinator: Any, s: Any, key: str = AIR_VENT_SWITCH) -> None:
        SourceEntity.__init__(self, coordinator, s, key)
        self.key = key

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.air_setting(self.src, self.key))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_air(self.src, self.key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_air(self.src, self.key, False)


class AirBoostSwitch(SourceEntity, SwitchEntity):
    """»Jeg fryser«: øverste trin (powerful, hvis varmepumpen har det) – også i blokerede timer – i højst
    »Jeg fryser gælder højst« timer; slår selv fra bagefter."""

    _attr_icon = "mdi:snowflake-thermometer"

    def __init__(self, coordinator: Any, s: Any) -> None:
        super().__init__(coordinator, s, AIR_BOOST)

    @property
    def is_on(self) -> bool:
        return self.coordinator.air_boost_active(self.src)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_air(self.src, AIR_BOOST, _time.time())

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_air(self.src, AIR_BOOST, 0)


class FlowControlSwitch(SourceEntity, SwitchEntity):
    """Vandbåren: Varmemodel skriver fremløbsmålet (tænd/sluk og termostater styres stadig andetsteds)."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: Any, s: Any) -> None:
        super().__init__(coordinator, s, FLOW_SWITCH)

    @property
    def is_on(self) -> bool:
        return self.coordinator.flow_control(self.src)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        f = self.coordinator.air.get(f"flow:{self.src.sid}") or {}
        return {"skrivninger_i_dag": f.get("writes", 0), "seneste": f.get("last")}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_flow_control(self.src, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_flow_control(self.src, False)


class HydroControlSwitch(SourceEntity, SwitchEntity):
    """Vandbåren: Varmemodel tænder og slukker varmepumpen og skriver fremløbet (termostater og varmt vand styres andetsteds)."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: Any, s: Any) -> None:
        super().__init__(coordinator, s, HYDRO_SWITCH)

    @property
    def is_on(self) -> bool:
        return self.coordinator.hydro_control(self.src)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        h = self.coordinator.air.get(f"hydro:{self.src.sid}") or {}
        return {"skift_i_dag": h.get("flips", 0), "seneste": h.get("last")}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_hydro_control(self.src, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_hydro_control(self.src, False)


class DhwControlSwitch(SourceEntity, SwitchEntity):
    """Vandbåren: Varmemodel styrer varmt vand – skriver planens fra / normalt / højt til varmepumpen (mål først, så til),
    aldrig til i en blokering (undtagen »bad nu«). Fra: planen er kun en anbefaling."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:water-boiler-auto"

    def __init__(self, coordinator: Any, s: Any) -> None:
        super().__init__(coordinator, s, DHW_CONTROL)

    @property
    def is_on(self) -> bool:
        return self.coordinator.dhw_control(self.src)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dhw_control(self.src, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dhw_control(self.src, False)

"""»Mangler data«: tændt, når en rum- eller udeføler har været væk i over 30 min.

Imens kører planen videre på forudsigelsen (udeføleren: vejrudsigten). Hvert manglende datapunkt får også en
reparation i Home Assistant, så det kan udbedres hurtigst muligt."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VarmemodelConfigEntry
from .coordinator import VarmemodelCoordinator
from .entity import VarmemodelEntity


async def async_setup_entry(hass: HomeAssistant, entry: VarmemodelConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    async_add_entities([MissingDataSensor(c)])
    from .const import CONF_LOOP_RETURN, CONF_LOOP_SUPPLY, SOURCE_HYDRONIC  # noqa: PLC0415
    from .sensor import SourceEntity  # noqa: PLC0415

    class CirculationStopped(SourceEntity, BinarySensorEntity):
        """Cirkulationen efter et stop er slut (0.47.0): gulvet giver ikke mere (eller den længste tid er gået), og
        termostaterne er lukket, til varmepumpen starter igen."""

        def __init__(self, s) -> None:  # noqa: ANN001
            super().__init__(c, s, "circulation_stopped")

        @property
        def is_on(self) -> bool:
            return bool(c.circulation(self.src).get("stopped"))

        @property
        def extra_state_attributes(self) -> dict[str, Any]:
            from homeassistant.util import dt as dt_util  # noqa: PLC0415

            st = c.circulation(self.src)
            ts = lambda v: dt_util.as_local(dt_util.utc_from_timestamp(float(v))).isoformat() if v else None  # noqa: E731
            return {"slukket_siden": ts(st.get("off_since")), "fordeler_dt": st.get("dt"), "lav_siden": ts(st.get("low_since")),
                    "stoppet_kl": ts(st.get("stopped_at")), "grund": st.get("why"),
                    "termostater": c.thermostat_plan(self.src) or None}

    class LoopPumpRunning(SourceEntity, BinarySensorEntity):
        """Gulvkredsens pumpe kører (0.47.0) – regnet af telestaterne, når der ikke er valgt en føler for pumpen."""

        _attr_device_class = BinarySensorDeviceClass.RUNNING

        def __init__(self, s) -> None:  # noqa: ANN001
            super().__init__(c, s, "loop_pump_running")

        @property
        def is_on(self) -> bool | None:
            return c.loop_pump(self.src)[0]

    ents = [CirculationStopped(s) for s in c.sources.values()
            if s.kind == SOURCE_HYDRONIC and s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN)]
    from .const import CONF_LOOP_PUMP  # noqa: PLC0415

    ents += [LoopPumpRunning(s) for s in c.sources.values()
             if s.kind == SOURCE_HYDRONIC and not s.eid(CONF_LOOP_PUMP) and any(r.get("valve") and c.room_source(r) is s for r in c.rooms_cfg)]
    for e in ents:
        async_add_entities([e], config_subentry_id=e.src.sid)


class MissingDataSensor(VarmemodelEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: VarmemodelCoordinator) -> None:
        super().__init__(coordinator, "missing_data")

    @property
    def is_on(self) -> bool:
        md = self.coordinator.missing_data
        return bool(md.get("rum") or md.get("udeføler"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        md = self.coordinator.missing_data
        return {"rum": md.get("rum") or {}, "udeføler": md.get("udeføler")}

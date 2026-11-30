"""Planens indstillinger som tal: maks. pause, komfort, »jeg fryser« og hvor meget rum må falde i blokerede timer.

Indstillingerne påvirker kun planen. Varmemodel styrer ikke selv noget."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VarmemodelConfigEntry
from .const import ROOM_FLOOR, ROOM_FLOOR_RANGE, CONF_PRICE_ENTITY, CONF_DHW_HEATER, CONF_DHW_TEMP, DHW_HEATER_SETTINGS, DHW_SETTINGS, SETTINGS, SOURCE_HYDRONIC
from .coordinator import VarmemodelCoordinator
from .entity import VarmemodelEntity


async def async_setup_entry(hass: HomeAssistant, entry: VarmemodelConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    pu = None
    if (pe := c.conf.get(CONF_PRICE_ENTITY)) and (pst := hass.states.get(pe)):
        pu = pst.attributes.get("unit_of_measurement")
    async_add_entities([SettingNumber(c, *(s[:4] + ((pu or s[4]),) + s[5:]) if s[0] == "price_cap" else s) for s in SETTINGS])
    # Varmt vand: brugerens tre temperaturer – kun når en vandbåren kilde har en tankføler
    if any(s.kind == SOURCE_HYDRONIC and s.eid(CONF_DHW_TEMP) for s in c.sources.values()):
        async_add_entities([SettingNumber(c, *s) for s in DHW_SETTINGS])
    # Rummenes gulve (0.47.0): Varmemodels egne tal – eller den valgte hjælper, når der er en (så skrives der til den)
    from .sensor import RoomEntity  # noqa: PLC0415

    class RoomFloorNumber(RoomEntity, NumberEntity):
        _attr_mode = NumberMode.BOX
        _attr_native_min_value, _attr_native_max_value, _attr_native_step = ROOM_FLOOR_RANGE
        _attr_native_unit_of_measurement = "°C"

        def __init__(self, room) -> None:  # noqa: ANN001
            super().__init__(c, room, ROOM_FLOOR)
            self.room = room

        async def async_added_to_hass(self) -> None:
            await super().async_added_to_hass()
            c._floor_eids[self.room["key"]] = self.entity_id

        @property
        def native_value(self) -> float | None:
            return c.room_floor(self.room, vacation=False)

        @property
        def extra_state_attributes(self) -> dict:
            v = c.room_floor(self.room)
            return {"hjælper": self.room.get("min_entity"), "gælder_nu": v, "ferie": c.flag("vacation")}

        async def async_set_native_value(self, value: float) -> None:
            await c.async_set_room_floor(self.room, value)
            self.async_write_ha_state()

    for r in c.rooms_cfg:
        # rum i planen – eller med et gulv (et rum uden for planen og uden gulv har intet at sætte)
        if r.get("subentry_id") and c.room_source(r) is not None and (r["in_plan"] or c.room_floor(r, vacation=False) is not None):
            async_add_entities([RoomFloorNumber(r)], config_subentry_id=r["subentry_id"])
    # Elpatronens effekt – kun når en elpatron er valgt (0.47.0)
    if any(s.kind == SOURCE_HYDRONIC and s.eid(CONF_DHW_HEATER) for s in c.sources.values()):
        async_add_entities([SettingNumber(c, *s) for s in DHW_HEATER_SETTINGS])


class SettingNumber(VarmemodelEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: VarmemodelCoordinator, key: str, lo: float, hi: float, step: float, unit: str, _default: float) -> None:
        super().__init__(coordinator, key)
        self.key = key
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self) -> float:
        return self.coordinator.setting(self.key)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_setting(self.key, value)

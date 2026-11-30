"""Valg: lær løbende eller fastfrys tallene."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VarmemodelConfigEntry
from homeassistant.const import EntityCategory

from .const import OPERATING_MODE, OPERATING_MODES, SOURCE_HYDRONIC, AIR_SELECTS, AIR_VENT_SELECTS, CONF_ASSIST, CONF_DHW_TEMP, DHW_PRIORITY, MODE_CALIBRATED, MODE_FROZEN, PRIORITY
from .entity import VarmemodelEntity
from .planner import PRIORITIES


async def async_setup_entry(hass: HomeAssistant, entry: VarmemodelConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    async_add_entities([ModeSelect(c, "mode"), PrioritySelect(c, PRIORITY), OperatingModeSelect(c, OPERATING_MODE)])
    if any(s.eid(CONF_DHW_TEMP) for s in c.sources.values() if not c.air_climate(s)):
        async_add_entities([DhwPrioritySelect(c, DHW_PRIORITY)])
    from .sensor import SourceEntity  # noqa: PLC0415 – undgår cirkulær import

    class AirSelect(SourceEntity, SelectEntity):
        """Maks. blæser dag/nat og lamellerne – valgene læses fra klimaentiteten."""

        _attr_entity_category = EntityCategory.CONFIG

        def __init__(self, s, key) -> None:  # noqa: ANN001
            super().__init__(c, s, key)
            self.key = key

        @property
        def options(self) -> list[str]:
            return c.air_options(self.src, self.key)

        @property
        def current_option(self) -> str | None:
            v = c.air_setting(self.src, self.key)
            return v if v in self.options else None

        async def async_select_option(self, option: str) -> None:
            await c.async_set_air(self.src, self.key, option)

    for sid, s in c.sources.items():
        if c.air_climate(s):
            async_add_entities([AirSelect(s, k) for k in AIR_SELECTS], config_subentry_id=sid)
            if s.conf.get(CONF_ASSIST):
                async_add_entities([AirSelect(s, k) for k in AIR_VENT_SELECTS], config_subentry_id=sid)


class OperatingModeSelect(VarmemodelEntity, SelectEntity):
    """Husets drift (0.47.0): auto (fyringssæsonen afgør), varme, slukket eller køling (Varmemodel varmer ikke)."""

    _attr_options = list(OPERATING_MODES)

    @property
    def current_option(self) -> str:
        return self.coordinator.operating_mode()

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_operating_mode(option)


class ModeSelect(VarmemodelEntity, SelectEntity):
    _attr_options = [MODE_CALIBRATED, MODE_FROZEN]

    @property
    def current_option(self) -> str:
        return self.coordinator.mode

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_mode(option)


class PrioritySelect(VarmemodelEntity, SelectEntity):
    """Husets prioritet: økonomi – balance – komfort. Planen regner selv ud, hvad hvert trin koster og giver, og vælger
    efter det (ingen prisgrænser) – trinnenes valg lige nu står i »Plan nu« (prioritet). Prioriteten bestemmer også
    fremløbet efter start for vandbårne kilder: økonomi og balance søger det laveste fremløb, komfort bruger planens."""

    _attr_options = list(PRIORITIES)

    @property
    def current_option(self) -> str:
        return self.coordinator.priority()

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_priority(option)


class DhwPrioritySelect(VarmemodelEntity, SelectEntity):
    """Varmt vands egen prioritet: økonomi (kun »normalt«) – balance (også »højt« før en lang blokering) – komfort
    (tanken holdes tæt på »normalt« i brugstiden og aldrig under »mindst«)."""

    _attr_options = list(PRIORITIES)

    @property
    def current_option(self) -> str:
        return self.coordinator.dhw_priority()

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_dhw_priority(option)

"""Vagternes adfærd (0.98.0): de to skabeloner kørt som rigtige automationer, minut for minut, mod efterlignede entiteter.

Sikkerhedsnettet ligger uden for Varmemodel, så en fejl i det ses først den dag, det skal bruges. Her er to varmekilder med
hver sin vagt og Rød vagt – og en enkel »Varmemodel«, der tænder og slukker efter ønske, når den har styringen."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import shutil

import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

BPS = Path(__file__).parent.parent / "blueprints" / "automation" / "varmemodel"
SRC = ("gulv", "loft")
SWITCH = {k: f"switch.{k}_styrer" for k in SRC}
CLIMATE = {k: f"climate.{k}" for k in SRC}


def at(h: int, m: int = 0) -> dt.datetime:
    return dt.datetime(2026, 1, 12, h, m, tzinfo=dt_util.get_time_zone("Europe/Copenhagen"))


def _instances() -> list[dict]:
    out = []
    for k in SRC:
        common = {"source_name": k, "zone_sensor": "sensor.zone", "im_cold": f"switch.{k}_fryser", "control_switches": [SWITCH[k]],
                  "state_helper": f"input_text.{k}_vagt", "notify_service": "notify.telefon", "language": "da"}
        out.append({"id": f"roed_{k}", "alias": f"Rød vagt {k}", "use_blueprint": {"path": "varmemodel/red_guard.yaml", "input": {
            **common, "climates": [CLIMATE[k]], "recommended_sensor": f"sensor.{k}_anbefalet"}}})
        out.append({"id": f"vagt_{k}", "alias": f"Vagt {k}", "use_blueprint": {"path": "varmemodel/guard.yaml", "input": {
            **common, "plan_sensor": f"sensor.{k}_plan", "count_helper": f"input_number.{k}_retur", "season_sensor": "sensor.saeson",
            "schedule_helper": "input_text.roede_timer",
            "outdoor_sensor": "sensor.ude", "emergency_climate": [CLIMATE[k]], "emergency_temperature": 30}}})
    return out


class House:
    """Entiteterne, de tjenester vagterne kalder, og en »Varmemodel«, der kan gå i stå (``alive``) eller forsvinde (``gone``)."""

    def __init__(self, hass: HomeAssistant, freezer) -> None:  # noqa: ANN001
        self.h, self.fz = hass, freezer
        self.alive = True
        self.want = lambda t, k: False  # planen vil varme
        self.hold = lambda t, k: False  # … og må i rød (»red_hold« på den anbefalede styring)
        self.red = lambda t: False
        self.schedule: str | None = None  # prissensorens timer: »timeindeks|koder«
        self.writes: list[str] = []  # det, der blev skrevet til vagternes fælles hjælper
        self.messages: list[str] = []
        self.minutes: dict[str, list[dt.datetime]] = {k: [] for k in SRC}
        for domain, service in (("switch", "turn_on"), ("switch", "turn_off"), ("input_text", "set_value"), ("input_number", "set_value"),
                                ("climate", "set_hvac_mode"), ("climate", "set_temperature"), ("persistent_notification", "create"),
                                ("notify", "telefon")):
            hass.services.async_register(domain, service, self._service)

    def set(self, eid: str, state: object, **attrs: object) -> None:
        old = self.h.states.get(eid)
        self.h.states.async_set(eid, str(state), {**(old.attributes if old else {}), **attrs})

    def state(self, eid: str) -> str:
        return self.h.states.get(eid).state

    async def _service(self, call: ServiceCall) -> None:
        ids = call.data.get("entity_id") or []
        for e in [ids] if isinstance(ids, str) else ids:
            if self.state(e) == "unavailable":
                continue
            if call.domain == "switch":
                self.set(e, "on" if call.service == "turn_on" else "off")
            elif call.domain in ("input_text", "input_number"):
                self.set(e, call.data["value"])
                if e == "input_text.roede_timer":
                    self.writes.append(call.data["value"])
            elif call.service == "set_hvac_mode":
                self.set(e, call.data["hvac_mode"])
            else:
                self.set(e, self.state(e), temperature=call.data["temperature"])
        if call.domain == "notify":
            self.messages.append(call.data["message"])

    def fresh(self) -> None:
        for k in SRC:
            self.set(f"sensor.{k}_plan", "idle", updated=dt_util.utcnow().isoformat(), inputs_ok=True)

    def model(self, t: dt.datetime) -> None:
        if self.state("sensor.zone") == "unavailable":
            return
        self.set("sensor.zone", "red" if self.red(t) else "green", **({"schedule": self.schedule} if self.schedule else {}))
        if self.alive and t.minute in (2, 17, 32, 47):
            self.fresh()
        for k in SRC if self.alive and t.minute % 5 == 2 else ():
            self.set(f"sensor.{k}_anbefalet", "on", red_hold=self.hold(t, k))
            if self.state(SWITCH[k]) == "on":
                self.set(CLIMATE[k], "heat" if self.want(t, k) else "off")

    def gone(self) -> None:
        """Integrationen er væk: alle dens entiteter er utilgængelige."""
        for e in ("sensor.zone", "sensor.saeson", *(x for k in SRC for x in (SWITCH[k], f"switch.{k}_fryser", f"sensor.{k}_plan", f"sensor.{k}_anbefalet"))):
            self.h.states.async_set(e, "unavailable")

    async def run(self, start: dt.datetime, end: dt.datetime, extra=None) -> None:  # noqa: ANN001
        self.fz.move_to(start)
        self.fresh()
        t = start
        while t <= end:
            self.fz.move_to(t)
            self.model(t)
            if extra:
                extra(t)
            await self.h.async_block_till_done()
            async_fire_time_changed(self.h, t)
            await self.h.async_block_till_done()
            for k in SRC:
                if self.state(CLIMATE[k]) == "heat":
                    self.minutes[k].append(t)
            t += dt.timedelta(minutes=1)

    def heated(self, k: str, a: dt.datetime, b: dt.datetime) -> int:
        return sum(1 for t in self.minutes[k] if a <= t < b)


@pytest.fixture
async def house(hass: HomeAssistant, freezer, tmp_path):  # noqa: ANN001, ANN201
    target = tmp_path / "blueprints" / "automation" / "varmemodel"
    target.mkdir(parents=True)
    for name in ("guard.yaml", "red_guard.yaml"):
        shutil.copyfile(BPS / name, target / name)
    hass.config.config_dir = str(tmp_path)
    await hass.config.async_set_time_zone("Europe/Copenhagen")
    freezer.move_to(at(8))
    x = House(hass, freezer)
    x.set("sensor.zone", "green")
    x.set("input_text.roede_timer", "unknown")
    x.set("sensor.saeson", "heating", varmer=True)
    x.set("sensor.ude", 2.0)
    for k in SRC:
        x.set(SWITCH[k], "on")
        x.set(CLIMATE[k], "off", temperature=25.0)
        x.set(f"switch.{k}_fryser", "off")
        x.set(f"input_text.{k}_vagt", "normal")
        x.set(f"input_number.{k}_retur", 0)
        x.set(f"sensor.{k}_anbefalet", "off", red_hold=False)
    x.fresh()
    assert await async_setup_component(hass, "automation", {"automation": _instances()})
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids("automation")) == 4
    yield x
    await hass.services.async_call("automation", "turn_off", {"entity_id": hass.states.async_entity_ids("automation")}, blocking=True)
    await hass.async_block_till_done()


async def test_heat_in_red_without_permission_is_switched_off(house: House) -> None:
    house.red = lambda t: 10 <= t.hour < 12
    house.want = lambda t, k: False

    def outside(t: dt.datetime) -> None:
        if at(10, 3) <= t < at(10, 4):
            house.alive = False  # Varmemodel når ikke frem, og nogen tænder varmepumpen
            house.set(CLIMATE["gulv"], "heat")
        if t == at(10, 20):
            house.alive = True

    await house.run(at(9, 50), at(11, 0), outside)
    assert house.heated("gulv", at(10), at(12)) == 5 and house.heated("loft", at(10), at(12)) == 0
    assert any("varmede i rød" in m for m in house.messages)
    assert house.state(SWITCH["gulv"]) == "on" and house.state("input_text.gulv_vagt") == "normal"  # styringen er givet tilbage efter 30 min.


async def test_allowed_heat_in_red_is_left_alone_whatever_the_priority(house: House) -> None:
    """Nødvarmen efter den længste tid uden varme kører også på økonomi – Rød vagt slukkede den efter fem minutter, igen og
    igen, fordi den kun troede på tilladelsen (»red_hold«) ved balance og komfort."""
    house.red = lambda t: 10 <= t.hour < 14
    house.want = house.hold = lambda t, k: k == "gulv" and at(11) <= t < at(13)
    await house.run(at(9, 50), at(13, 10))
    assert house.heated("gulv", at(11), at(13)) >= 115 and not house.messages
    assert house.state(SWITCH["gulv"]) == "on" and house.state("input_number.gulv_retur") == "0"


async def test_i_am_cold_is_left_alone(house: House) -> None:
    house.red = lambda t: 10 <= t.hour < 12
    house.want = lambda t, k: k == "loft" and at(10) <= t < at(11)
    house.set("switch.loft_fryser", "on")
    await house.run(at(9, 50), at(11, 10))
    assert house.heated("loft", at(10), at(11)) >= 55 and not house.messages


async def test_a_plan_that_stops_gives_emergency_heat_and_hands_back(house: House) -> None:
    def stop(t: dt.datetime) -> None:
        house.alive = not at(10) <= t < at(11, 30)

    await house.run(at(9, 50), at(12, 30), stop)
    # sidste plan kl. 9:47 (kørslen begynder med en frisk 9:50) → nøddrift fra kl. 10:40, på nød-temperaturen
    assert house.heated("gulv", at(9, 50), at(10, 35)) == 0 and house.heated("gulv", at(10, 45), at(11, 30)) == 45
    assert house.h.states.get(CLIMATE["gulv"]).attributes["temperature"] == 30.0
    assert house.state(SWITCH["gulv"]) == "on" and house.state("input_text.gulv_vagt") == "normal" and house.state("input_number.gulv_retur") == "1"


async def test_without_the_integration_the_guard_heats_but_not_in_the_evening_peak(house: House) -> None:
    await house.run(at(15), at(21, 30), lambda t: house.gone() if t == at(15) else None)
    assert house.heated("loft", at(15), at(15, 15)) == 0  # det første kvarter kan være en genstart
    assert house.heated("loft", at(15, 25), at(17)) == 95 and house.heated("loft", at(17, 5), at(20, 55)) == 0
    assert house.heated("loft", at(21, 5), at(21, 30)) == 25


def _codes(red: set[int], hours: int = 24) -> str:
    return f"{int(at(0).timestamp() // 3600)}|" + "".join("r" if h in red else "y" for h in range(hours))


async def test_the_guard_remembers_the_red_hours_without_the_integration(house: House) -> None:
    """Er Varmemodel væk, er prissensoren det også. Vagten har selv skrevet timerne ned og varmer ikke i rød – heller ikke uden
    for kl. 17–21, som den før gik ud fra (halvdelen af de røde timer lå andre steder)."""
    house.red = lambda t: t.hour in (10, 11)
    house.schedule = _codes({10, 11})
    house.want = lambda t, k: True
    await house.run(at(8, 50), at(13, 0), lambda t: house.gone() if t == at(9, 30) else None)
    assert house.writes == [_codes({10, 11})]  # skrevet én gang, ikke hvert femte minut
    for k in SRC:
        assert house.heated(k, at(9, 50), at(10)) == 10  # nøddriften er i gang
        assert house.heated(k, at(10, 1), at(12)) == 0, k
        assert house.heated(k, at(12, 1), at(13)) == 59
    # kl. 17–21 er ikke rød den dag: der varmes
    await house.run(at(16, 50), at(18, 0))
    assert house.heated("gulv", at(17), at(18)) == 60


async def test_old_red_hours_are_not_trusted(house: House) -> None:
    """De nedskrevne timer rækker højst til i morgen. Er de løbet ud, gælder kl. 17–21 igen."""
    house.set("input_text.roede_timer", f"{int(at(0).timestamp() // 3600) - 48}|" + "y" * 48)
    await house.run(at(15), at(18, 0), lambda t: house.gone() if t == at(15) else None)
    assert house.heated("loft", at(15, 25), at(17)) == 95 and house.heated("loft", at(17, 5), at(18)) == 0

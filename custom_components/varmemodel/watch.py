"""Følervagten (0.97.0): hvilke følere der måler lige nu – koblingen mellem ``pulse`` og huset.

Alt, der læser en temperatur, spørger ``_state_num``: er føleren tavs, er svaret »ingen måling«, præcis som når den er
utilgængelig – så holdt værdi, forudsigelse, »Mangler data« og beskeden virker ens for begge slags udfald.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.util import dt as dt_util

from . import pulse
from .common import HOLD_S, _num
from .const import CONF_OUTDOOR, CONF_PLANT_ROOM

_LOGGER = logging.getLogger(__name__)


class Watch:
    """Blandes ind i koordinatoren; bruger dens rum, følere og sidst kendte værdier."""

    pulse: dict[str, dict[str, Any]]
    _skip_spans: list[tuple[float, float]]  # »ignorer« i tiltags-kalenderen: perioder, der ikke skal læres af

    def _watched(self) -> list[str]:
        """De temperaturer, planen og rummodellerne hviler på: rummene, deres naboer, udeføleren og varmecentralen."""
        ids = [*self._room_temps(), *self._neighbour_temps(), self._id(CONF_OUTDOOR), self._id(CONF_PLANT_ROOM)]
        return [e for e in dict.fromkeys(ids) if e and e.startswith("sensor.")]

    def _pulse_rows_sync(self, ids: list[str]) -> dict[str, list[tuple[float, float]]]:
        """Følernes ændringer i historikken (én føler ad gangen, så hukommelsen holdes nede)."""
        end = dt_util.utcnow()
        out: dict[str, list[tuple[float, float]]] = {}
        for eid in ids:
            res = history.get_significant_states(self.hass, end - timedelta(days=pulse.KEEP_DAYS), end, [eid], include_start_time_state=False,
                                                 significant_changes_only=False, no_attributes=True)
            out[eid] = [(z.last_updated.timestamp(), v) for z in res.get(eid, []) if (v := _num(z.state)) is not None]
        return out

    async def pulse_seed(self, now: float) -> None:
        """Første gang en føler ses: pulsen regnes af historikken, så en tavs føler findes med det samme."""
        todo = [e for e in self._watched() if e not in self.pulse]
        if not todo:
            return
        try:
            rows = await get_instance(self.hass).async_add_executor_job(self._pulse_rows_sync, todo)
        except Exception:  # noqa: BLE001 – uden historik læres pulsen fra nu af
            _LOGGER.debug("Følernes puls kunne ikke regnes af historikken", exc_info=True)
            rows = {}
        day_of = lambda ts: self._local_day(int(ts))  # noqa: E731
        self.pulse.update(await self.hass.async_add_executor_job(
            lambda: {eid: pulse.seed(rows.get(eid) or [], now, day_of, HOLD_S) for eid in todo}))

    async def pulse_round(self, now: float) -> None:
        """Hver planrunde: har følerne meldt siden sidst, og hvem har tiet for længe? Må aldrig vælte planlægningen."""
        try:
            await self.pulse_seed(now)
            for eid in self._watched():
                st = self.hass.states.get(eid)
                if st is None or (v := _num(st.state)) is None:
                    continue
                p = self.pulse[eid]
                was = p.get("silent")
                pulse.see(p, v, round(st.last_reported.timestamp()), now, self._local_day(int(now)), HOLD_S, self._started)
                if p["silent"]:
                    # forudsigelsen regner frem fra den sidste rigtige måling – ikke fra den sidste aflæsning
                    self.last_known[eid] = [v, p["r"]]
                    if not was:
                        _LOGGER.warning("%s har ikke meldt i %.1f timer (den plejer højst %.1f) – regnes som væk", eid,
                                        (now - p["r"]) / 3600, (pulse.limit(p, HOLD_S) or 0) / pulse.FACTOR / 3600)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Følernes puls kunne ikke opdateres")

    def quiet_now(self, eid: str) -> bool:
        """Føleren er tavs, og der er ikke kommet en ny værdi siden sidste runde."""
        p = self.pulse.get(eid)
        if not p or not p.get("silent"):
            return False
        st = self.hass.states.get(eid)
        return st is None or round(st.last_reported.timestamp()) <= p["r"] or _num(st.state) == p.get("v")

    def not_learned(self, eid: str | None, ts: float) -> bool:
        """Timen skal ikke læres af for denne føler: den var tavs, eller perioden er mærket »ignorer« i kalenderen."""
        mid = ts + 1800
        return pulse.quiet_at(self.pulse.get(eid or ""), mid) or any(a <= mid < b for a, b in self._skip_spans)

    def quiet_spans(self, eids: list[str | None]) -> list[tuple[float, float]]:
        """Perioder, hvor en af følerne var tavs (en åben periode rækker til nu)."""
        out: list[tuple[float, float]] = []
        for p in (self.pulse.get(e or "") for e in eids):
            if p:
                out += [(a, b) for a, b in p.get("s") or []] + ([(p["r"], time.time())] if p.get("silent") else [])
        return out

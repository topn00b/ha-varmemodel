"""Pris og zoner – en del af koordinatoren (0.48.0: delt op efter ansvar).

Pris og zoner: prisloftet, rød/gul/grøn lige nu og prisværnet.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.util import dt as dt_util

from .common import _num, _ts_local_iso
from .const import (
    CONF_BLOCK_NOW_ENTITY,
    CONF_BLOCK_NOW_STATES,
    CONF_PRICE_CAP_ENTITY,
    DEFAULT_BLOCK_NOW_STATES,
    PRICE_HOLD_S,
    PRICE_REF_START_S,
)
from .inputs import price_deviation
from .zones import zone_at

_LOGGER = logging.getLogger(__name__)


class Pricing:
    """Pris og zoner: prisloftet, rød/gul/grøn lige nu og prisværnet."""

    def price_cap(self) -> float | None:
        """Prisloftet i kr pr. kWh el: Varmemodels eget tal »Prisloft« (0.47.0; 0 = intet loft) – eller en valgt tal-hjælper,
        når der er valgt en i opsætningen (None, når den ikke har et tal)."""
        if eid := self._id(CONF_PRICE_CAP_ENTITY):
            st = self.hass.states.get(eid)
            return _num(st.state) if st else None
        v = self.setting("price_cap")
        return v if v > 0 else None

    def zone_now(self, now: float | None = None) -> str | None:
        """Zonen lige nu efter Varmemodels egen regel: »green«, »yellow« eller »red« (None uden priser)."""
        return zone_at(self.zone_codes, self.over_cap_q, time.time() if now is None else now)

    @staticmethod
    def _local_day(ts: int) -> str:
        return dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()

    def over_cap_count(self, now: float | None = None) -> int:
        """Kvarterer over prisloftet fra det igangværende kvarter og frem (i dag og i morgen, så langt priserne rækker)."""
        now = time.time() if now is None else now
        return sum(1 for q in self.over_cap_q if q >= now - 900)

    def live_blocked(self) -> bool:
        """Blokeret lige nu af »Blokering lige nu«-entiteten (fx et prisloft pr. kvarter), ud over timeplanens blokeringer.
        Uden den – og med Varmemodels egne zoner – er et kvarter over prisloftet blokeret lige nu (0.47.0)."""
        eid = self._id(CONF_BLOCK_NOW_ENTITY)
        if not eid:
            return self.zones_used and int(time.time() // 900 * 900) in self.over_cap_q
        st = self.hass.states.get(eid) if eid else None
        if st is None:
            return False
        states = {x.strip().lower() for x in str(self.conf.get(CONF_BLOCK_NOW_STATES) or DEFAULT_BLOCK_NOW_STATES).split(",") if x.strip()}
        return str(st.state).strip().lower() in states

    def in_red_part(self, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Klokken ligger i de røde kvarterer i en delvist fri time (planens time ``cur`` har en fri del)."""
        if cur and cur.get("free") is not None:
            t = time.time() if now is None else now
            return any(a <= t < b for a, b in self.red_spans)
        return False

    def _price_guard(self, eid: str, prices: dict[int, float], qprices: dict[int, float], h0: int,
                     now: float) -> tuple[dict[int, float], dict[int, float], dict[str, Any] | None]:
        """Prisen skal være på plads, før planen bygger på den (0.45.0).

        Kendte timers pris ændrer sig ikke. Afviger den friske liste tydeligt fra den, planen sidst blev lagt på (29/11-2026:
        priskilden gav i et kvarter efter en genstart priser uden tariffer, 1,55 mod 2,18 kr, og prisloftet så ingen
        kvarterer over loftet), holdes de kendte priser – kun for de timer, der er kendt – i højst PRICE_HOLD_S. Derefter
        er den nye liste den rigtige (fx ændrede tariffer). Giver (timepriser, kvarterspriser, hvad der holdes)."""
        ref = self.air.get("price_ref") or {}
        same = ref.get("e") == eid
        ref_h = {int(k): float(v) for k, v in (ref.get("h") or {}).items()} if same else {}
        ref_q = {int(k): float(v) for k, v in (ref.get("q") or {}).items()} if same else {}
        dev = price_deviation({k: v for k, v in prices.items() if k >= h0}, ref_h)
        if dev is not None:
            since = self._price_hold_since = self._price_hold_since or now
            if now - since <= PRICE_HOLD_S:
                return ({k: ref_h[k] for k in prices if k in ref_h}, {k: ref_q[k] for k in qprices if k in ref_q},
                        {"siden": _ts_local_iso(since), "afvigelse_pct": round(dev * 100)})
            _LOGGER.warning("Prislisten har afveget %.0f %% fra den kendte i over %s min. – den nye bruges nu", dev * 100, PRICE_HOLD_S // 60)
        self._price_hold_since = None
        # De kendte priser føres videre, når den friske liste stemmer med dem. Uden kendte priser (første gang) gemmes listen
        # først et stykke tid efter start: lige efter en genstart kan kilden selv være ufuldstændig
        if prices and (ref_h or now - self._started >= PRICE_REF_START_S):
            self.air["price_ref"] = {"e": eid, "t": round(now), "h": {str(k): round(v, 4) for k, v in prices.items() if k >= h0 - 3600},
                                     "q": {str(k): round(v, 4) for k, v in qprices.items() if k >= h0 - 3600}}
        return prices, qprices, None

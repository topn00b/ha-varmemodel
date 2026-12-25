"""Måletavlens kobling til huset (0.90.0): læser det, runden allerede ved, og lægger det i lageret – styrer intet.

Hver planrunde: timens bestilling pr. varmekilde, rummene mod deres gulve, forudsagt mod målt, starter og skrivninger.
Hver time, når de målte timer er hentet: det leverede lægges til, og måletavlen regnes om.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import ledger, scoreboard
from .const import CONF_OUTDOOR, CONF_PRICE_ENTITY
from .common import _num, _ts
from .const import CONF_ELECTRICITY, CONF_ELECTRICITY_BACKUP, CONF_HEAT, DOMAIN, SOURCE_HYDRONIC

_LOGGER = logging.getLogger(__name__)

WEEK_DAYS = 7
DELIVERED_DAYS = 4  # så langt tilbage hentes de målte timer hver time (planloggen rækker 3 døgn)
BACKFILL_DAYS = 45  # døgn før lagerets begyndelse, der regnes af timestatistikken (til før/efter for ældre tiltag)


class Board:
    """Blandes ind i koordinatoren; bruger dens kilder, rum, planlog og tællere."""

    ledger: dict[str, Any]
    board_view: dict[str, Any] | None

    def _board_sources(self) -> dict[str, dict[str, Any]]:
        return {sid: {"name": s.name, "heat": s.kind == SOURCE_HYDRONIC} for sid, s in self.sources.items()}

    def ledger_round(self, now: float, h0: int) -> None:
        """Rundens øjebliksbillede i lageret. Må aldrig vælte planlægningen."""
        try:
            self._ledger_round(now, h0)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Måletavlens lager kunne ikke opdateres")

    def _ledger_round(self, now: float, h0: int) -> None:
        led = self.ledger
        day = dt_util.now().date().isoformat()
        first = not led["h"]
        for sid, s in self.sources.items():
            log = self.plan_log.get(sid) or {}
            # Første gang: planloggens døgn lægges ind, så måletavlen har noget at vise med det samme
            for k in (sorted(log) if first else [str(h0)]):
                if (x := log.get(k)) is not None:
                    ledger.note_order(led, int(k), sid, x.get("p"), x.get("e"), x.get("pr"), bool(x.get("b")))
            ledger.note_day(led, day, sid, writes=self.written_today(s))
            if s.kind == SOURCE_HYDRONIC:
                if (s.health or {}).get("date") == day and s.health.get("starter") is not None:
                    ledger.note_day(led, day, sid, starts=int(s.health["starter"]))
            elif (clim := self.air_climate(s)) and (st := self.hass.states.get(clim)) and st.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                ledger.note_on(led, day, sid, st.state != "off")
        for r in self.rooms_cfg:
            s = self.room_source(r)
            t = self._state_num(r["key"])
            if s is None or t is None:
                continue
            blocked = bool(((self.plan_log.get(s.sid) or {}).get(str(h0)) or {}).get("b"))
            ledger.note_room(led, now, r["name"] or r["key"], t, self.room_floor(r), blocked)
        for name, c in (self.rooms_check or {}).items():
            plan, got = c.get("ventet_med_plan"), c.get("målt")
            ledger.note_check(led, h0, name, c.get("afvigelse"), got - plan if plan is not None and got is not None else None)
        ledger.prune(led, now)
        if first or self.board_view is None:
            self.board_view = self.board_view or {}
            self.hass.async_create_task(self.async_ledger_hours())

    def _heater_ids(self) -> dict[str, str]:
        """Elpatronens tæller pr. varmekilde (Varmemodels egen entitet »Elpatron el«) – dem, der har en."""
        reg = er.async_get(self.hass)
        ids = {sid: reg.async_get_entity_id("sensor", DOMAIN, self._own_uid(s, "dhw_heater_energy")) for sid, s in self.sources.items()}
        return {sid: e for sid, e in ids.items() if e}

    def _outdoor_sync(self) -> dict[int, float]:
        """Udetemperaturen pr. time de seneste døgn (timestatistikkens middel) – til døgnets graddage."""
        eid = self._id(CONF_OUTDOOR)
        if not eid:
            return {}
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        stats = statistics_during_period(self.hass, end - timedelta(days=DELIVERED_DAYS), end, {eid}, "hour", None, {"mean"})
        return {int(_ts(x["start"])): v for x in stats.get(eid) or [] if (v := _num(x.get("mean"))) is not None}

    def _backfill_sync(self, first_day: str, heaters: dict[str, str]) -> dict[str, dict[str, Any]]:
        """Døgnene før lagerets begyndelse, regnet af timestatistikken (0.92.0): el og pris pr. varmekilde, rummene mod deres
        nuværende gulve og udetemperaturen. Uden bestilling (ingen »leveret mod bestilt«) og uden blokeringer (alle timer
        under gulvet tælles som frie). Giver dato → døgnets rå summer, mærket ``bf``."""
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - timedelta(days=BACKFILL_DAYS)
        price, out = self._id(CONF_PRICE_ENTITY), self._id(CONF_OUTDOOR)
        rooms = [(r, s) for r in self.rooms_cfg if (s := self.room_source(r)) is not None and self.room_floor(r) is not None]
        e_ids = ({s.eid(k) for s in self.sources.values() for k in (CONF_ELECTRICITY, CONF_ELECTRICITY_BACKUP)} | set(heaters.values())) - {None}
        m_ids = {x for x in (price, out) if x} | {r["key"] for r, _s in rooms}
        chg = statistics_during_period(self.hass, start, end, e_ids, "hour", {"energy": "kWh"}, {"change"})
        mean = statistics_during_period(self.hass, start, end, m_ids, "hour", None, {"mean", "state"})
        col = lambda st, eid, k: {int(_ts(x["start"])): v for x in st.get(eid or "") or [] if (v := _num(x.get(k))) is not None}  # noqa: E731
        # en prisentitet uden middel i statistikken (tæller-statistik): timens sidste værdi – det sidste kvarters pris (0.92.1)
        pr, ot = col(mean, price, "mean") or col(mean, price, "state"), col(mean, out, "mean")
        tmp = ledger.new()
        # døgnets tællere (starter, skrivninger) står i lageret, også når døgnets timer er væk
        tmp["d"] = {d: {"s": x["s"]} for d, x in self.ledger["d"].items() if x.get("s")}
        for sid, s in self.sources.items():
            el, bak = col(chg, s.eid(CONF_ELECTRICITY), "change"), col(chg, s.eid(CONF_ELECTRICITY_BACKUP), "change")
            factor = float((s.el_backup or {}).get("factor") or 1.0)
            for ts in sorted(set(el) | set(bak)):
                e = el.get(ts, bak[ts] * factor if ts in bak else None)
                if e is None or not 0 <= e <= 8 or self._local_day(ts) >= first_day:
                    continue
                # uden pris (før prisentiteten havde statistik): prisen 0 og mærket, så kun el pr. graddag bruges
                ledger._hour(tmp, ts)["s"][sid] = {"m": round(e, 3), "pr": pr.get(ts, 0.0), "np": ts not in pr}
            for ts, h in col(chg, heaters.get(sid), "change").items():
                if ts in pr and 0 <= h <= 8:
                    ledger.note_delivered(tmp, ts, sid, None, None, h)
        for r, _s in rooms:
            floor = float(self.room_floor(r))
            for ts, t in col(mean, r["key"], "mean").items():
                if self._local_day(ts) < first_day:
                    ledger._hour(tmp, ts)["r"][r["name"] or r["key"]] = {
                        "n": 1.0, "u": round(max(0.0, floor - t), 3), "ut": 1.0 if t < floor else 0.0, "lo": round(t - floor, 2), "f": floor, "b": False}
        for ts, t in ot.items():
            ledger.note_out(tmp, ts, t)
        res: dict[str, dict[str, Any]] = {}
        srcs = self._board_sources()
        for day in sorted({self._local_day(int(k)) for k in tmp["h"]}):
            raw = scoreboard.day_raw(tmp, day, self._local_day, srcs)
            if raw is None:
                continue
            hrs = [h for k, h in tmp["h"].items() if self._local_day(int(k)) == day]
            for sid, info in srcs.items():
                c = (raw["kilder"].get(info["name"]) or {}).get("c")
                if c is not None and any((h["s"].get(sid) or {}).get("np") for h in hrs):
                    c["priced"] = False
            res[day] = {**raw, "bf": ledger.BACKFILL_FORM}
        return res

    def _delivered_sync(self, heaters: dict[str, str]) -> dict[str, dict[int, tuple[float | None, ...]]]:
        """Det leverede de seneste døgn pr. kilde og time: (kWh varme til rummene, kWh el, elpatronens kWh el) – af
        timestatistikken og de opsamlede timer, på samme måde som kalibreringens timer (rørfølernes varme går forud for
        varmemåleren)."""
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        ids = ({s.eid(k) for s in self.sources.values() for k in (CONF_ELECTRICITY, CONF_ELECTRICITY_BACKUP, CONF_HEAT)} | set(heaters.values())) - {None}
        stats = statistics_during_period(self.hass, end - timedelta(days=DELIVERED_DAYS), end, ids, "hour", {"energy": "kWh"}, {"change"})
        chg = {eid: {int(_ts(x["start"])): _num(x.get("change")) for x in lst} for eid, lst in stats.items()}
        out: dict[str, dict[int, tuple[float | None, ...]]] = {}
        for sid, s in self.sources.items():
            el, bak, heat = (chg.get(s.eid(k) or "") or {} for k in (CONF_ELECTRICITY, CONF_ELECTRICITY_BACKUP, CONF_HEAT))
            factor = float((s.el_backup or {}).get("factor") or 1.0)
            hz = chg.get(heaters.get(sid) or "") or {}
            rows: dict[int, tuple[float | None, ...]] = {}
            for ts in sorted(set(el) | set(bak) | set(heat)):
                e = el.get(ts)
                if e is None and bak.get(ts) is not None:
                    e = bak[ts] * factor
                q = None
                if s.kind == SOURCE_HYDRONIC:
                    sc = s.collected.get(str(ts)) or {}
                    if (qp := _num(sc.get("qp"))) is not None:
                        q = qp
                    elif heat.get(ts) is not None:
                        # varmemåleren har varmt vand med; bestillingen er rumvarme
                        q = heat[ts] * self.heat_factor(s) * (1 - min(float(sc.get("dhw") or 0.0), 60.0) / 60)
                if (q or 0) > 15 or (e or 0) > 8 or (q or 0) < -0.5:
                    continue  # spring i en måler
                h = hz.get(ts)
                rows[ts] = (q, e, h if h is not None and 0 <= h <= 8 else None)
            out[sid] = rows
        return out

    async def async_ledger_hours(self) -> None:
        """De målte timer lægges til bestillingerne, og måletavlen regnes om. Må aldrig vælte opsamlingen."""
        try:
            heaters = self._heater_ids()
            got = await get_instance(self.hass).async_add_executor_job(self._delivered_sync, heaters)
            led = self.ledger
            for sid, rows in got.items():
                for ts, (q, e, h) in rows.items():
                    ledger.note_delivered(led, ts, sid, q, e, h)
            for ts, t in (await get_instance(self.hass).async_add_executor_job(self._outdoor_sync)).items():
                ledger.note_out(led, ts, t)
            today = dt_util.now().date()
            # Døgnene før lagerets timer regnes én gang i døgnet af statistikken – lagerets egne hele døgn overskrives aldrig
            if led["h"] and led.get("bf") != f"{today.isoformat()}:3":
                first = min(self._local_day(int(k)) for k in led["h"])
                for day, raw in (await get_instance(self.hass).async_add_executor_job(self._backfill_sync, first, heaters)).items():
                    if scoreboard.replaces((led["d"].get(day) or {}).get("sc"), raw):
                        led["d"].setdefault(day, {})["sc"] = raw
                led["bf"] = f"{today.isoformat()}:3"
            self.board_view = scoreboard.board(
                led, today.isoformat(), (today - timedelta(days=1)).isoformat(),
                [(today - timedelta(days=i)).isoformat() for i in range(WEEK_DAYS, 0, -1)], self._local_day, self._board_sources(),
                (today - timedelta(days=DELIVERED_DAYS)).isoformat())
            self._change_rows()
            self._notify()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Måletavlen kunne ikke regnes")

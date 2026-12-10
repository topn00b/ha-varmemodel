"""Tal til visning – en del af koordinatoren (0.48.0: delt op efter ansvar).

Tal til visning: i går, i dag, driftstal, sammenligning og før/efter for tiltag.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
import time
from typing import Any

from homeassistant.components.recorder import history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import State
from homeassistant.util import dt as dt_util

from . import aggregate as agg
from . import beforeafter
from .calibration import Fit, Hour, cop_today, fit_heat_loss
from .common import SourceState, _num, _ts, _ts_local_iso, day_health
from .const import (
    CMP_CAL_RANGE,
    CMP_KEEP_DAYS,
    CMP_MIN_HOURS,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW,
    CONF_ELECTRICITY,
    CONF_FLOW,
    CONF_HEAT,
    CONF_MEASURES_CALENDAR,
    CONF_OUTDOOR,
    CONF_WINDOW_DAYS,
    DEFAULT_WINDOW_DAYS,
    LEARN_IGNORE_WORDS,
    SOURCE_HYDRONIC,
)
from .planner import SourceModel, compare_even


class Stats:
    """Tal til visning: i går, i dag, driftstal, sammenligning og før/efter for tiltag."""

    def _health_sync(self, s: SourceState) -> dict[str, Any] | None:
        """Dagens driftstal for en vandbåren kilde: fra historikken (``day_health``) plus Varmemodels egne tællere."""
        comp, dhw, df = s.eid(CONF_COMPRESSOR), s.eid(CONF_DHW), s.eid(CONF_DEFROST)
        if not comp:
            return None
        since = dt_util.start_of_local_day().timestamp()
        ids = [e for e in (comp, dhw, df) if e]
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(since - 1800), dt_util.utcnow(), ids,
                                             include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        rows = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ids}
        d = day_health(rows, comp, dhw, df, since, time.time())
        day = dt_util.now().date().isoformat()
        hs, fl = self.air.get(f"hydro:{s.sid}") or {}, self.air.get(f"flow:{s.sid}") or {}
        d.update({"date": day, "tænd_sluk_skrevet": hs.get("flips") if hs.get("day") == day else 0,
                  "fremløb_skrevet": fl.get("writes") if fl.get("day") == day else 0,
                  "plan_frisk_pct": self.plan_stats.get("pct") if self.plan_stats.get("day") == day else None})
        return d

    def _today_sync(self, s: SourceState) -> dict[str, Any] | None:
        heat, el, flow, comp_id = s.eid(CONF_HEAT), s.eid(CONF_ELECTRICITY), s.eid(CONF_FLOW), s.eid(CONF_COMPRESSOR)
        out = self._id(CONF_OUTDOOR)
        if not (heat and el and out and flow and comp_id):
            return None
        end = dt_util.utcnow()
        start = dt_util.as_utc(dt_util.start_of_local_day())
        stats = statistics_during_period(self.hass, start, end, {heat, el, out, flow}, "5minute", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        five: dict[int, dict[str, float | None]] = {}
        for stat_id, key, fld in ((heat, "q", "change"), (el, "e", "change"), (out, "t_out", "mean"), (flow, "t_flow", "mean")):
            for x in stats.get(stat_id, []):
                five.setdefault(int(_ts(x["start"])), {})[key] = _num(x.get(fld))

        def ivs(key: str) -> list[tuple[float, float]]:
            eid = s.eid(key)
            if not eid:
                return []
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(eid, []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]
            return agg.intervals(ch, end.timestamp())

        st = s.accepted.get("cop_steady") or {}
        steady = Fit(st.get("value"), extra=st.get("extra") or {}) if st.get("value") is not None else None
        d = cop_today(five, ivs(CONF_COMPRESSOR), ivs(CONF_DEFROST), ivs(CONF_DHW), steady)
        if d is not None:
            d["date"] = dt_util.now().date().isoformat()
            d["updated"] = dt_util.now().isoformat(timespec="minutes")
        return d

    def _yesterday(self, day_of: Callable[[int], str], day: str) -> dict[str, dict[str, Any]]:
        """Gårsdagen time for time: det planlagte (ved timens start) mod det, der faktisk skete."""
        out: dict[str, dict[str, Any]] = {}
        for sid, s in self.sources.items():
            log = self.plan_log.get(sid) or {}
            hrs = [h for h in s.last_hours if day_of(h.ts) == day]
            if s.kind != SOURCE_HYDRONIC or not hrs:
                continue
            planned = [log.get(str(h.ts)) for h in hrs]
            known = [(h, x) for h, x in zip(hrs, planned) if x is not None]
            q = lambda h: max(h.q or 0.0, 0.0)  # noqa: E731
            e = lambda h: max(h.e or 0.0, 0.0)  # noqa: E731
            out[sid] = {
                "dato": day, "timer_med_plan": len(known), "timer_i_alt": len(hrs),  # »timer« er listen nedenfor (før overskrev den antallet)
                "plan_varme_kwh": round(sum(x["p"] for _, x in known), 1),
                "plan_el_kwh": round(sum(x.get("e", 0.0) for _, x in known), 1),
                "plan_kr": round(sum(x.get("e", 0.0) * x["pr"] for _, x in known), 1),
                "faktisk_varme_kwh": round(sum(q(h) for h, _ in known), 1),
                "faktisk_varme_uden_vv_kwh": round(sum(q(h) * (1 - min(h.dhw or 0.0, 60.0) / 60) for h, _ in known), 1),
                "faktisk_el_kwh": round(sum(e(h) for h, _ in known), 1),
                "faktisk_kr": round(sum(e(h) * x["pr"] for h, x in known), 1),
                "faktisk_varme_i_rød_kwh": round(sum(q(h) for h, x in known if x["b"]), 1),
                "timer": [{"t": _ts_local_iso(h.ts), "plan": x["p"], "faktisk": round(q(h), 2), "blokeret": x["b"]} for h, x in known],
            }
        return out

    def _compare_update(self, s: SourceState, model: SourceModel, target: float) -> None:
        """Oversigten »Varmemodel mod jævn drift«: for hvert afsluttet døgn med priser i planloggen regnes, hvad samme varme
        havde kostet leveret jævnt – og jævnt med pause kl. 17–21 – mod det, Varmemodels drift faktisk kostede (målt el × timens
        pris). Kun timer uden varmt vand, ens for alle tre. Én række pr. døgn, regnet én gang og gemt i ``CMP_KEEP_DAYS`` døgn."""
        log = self.plan_log.get(s.sid) or {}
        if not s.last_hours or not log:
            return
        store = self.air.setdefault(f"cmp:{s.sid}", {})
        today = dt_util.now().date().isoformat()
        days: dict[str, list[tuple[int, float, float, float, float]]] = {}
        done: set[str] = set()  # døgn, hvis sidste time er med i målingerne (døgnet er helt)
        for h in s.last_hours:
            loc = dt_util.as_local(dt_util.utc_from_timestamp(h.ts))
            d = loc.date().isoformat()
            if d >= today or d in store:
                continue
            if loc.hour == 23:
                done.add(d)
            x = log.get(str(h.ts))
            if x is None or h.q is None or h.e is None or h.t_out is None or (h.dhw or 0) > 0 or _num(x.get("pr")) is None:
                continue
            days.setdefault(d, []).append((loc.hour, max(h.q, 0.0), h.t_out, float(x["pr"]), max(h.e, 0.0)))
        for d, rows in days.items():
            if d not in done or len(rows) < CMP_MIN_HOURS:
                continue
            c = compare_even([r[:4] for r in rows], model, target)
            if c is not None:
                store[d] = {**c, "el_kwh": round(sum(r[4] for r in rows), 2), "kr": round(sum(r[4] * r[3] for r in rows), 2),
                            "ude": round(sum(r[2] for r in rows) / len(rows), 1)}
        for d in sorted(store)[:-CMP_KEEP_DAYS]:
            del store[d]

    def compare_view(self, s: SourceState) -> dict[str, Any] | None:
        """Oversigten til visning: i går, de seneste 7 og 30 døgn (summer over de døgn, der er regnet) og døgnene enkeltvis.

        0.71.0: de to jævne er modelregnede, Varmemodels egen drift er målt – så de skal stå på samme fod. Hvert døgn justeres
        de jævne med den faktor, der får samme model til at ramme den målte el på Varmemodels egne timer det døgn (målt el ÷
        modellens el, ``faktor``). Det fjerner en skæv COP-model eller varmemåling fra sammenligningen – den rammer alle tre
        ens – og gør ældre døgn (regnet med en ældre model) sammenlignelige med nye. ``model_kr`` er modellen uden justering."""
        raw = self.air.get(f"cmp:{s.sid}") or {}
        if not raw:
            return None

        def cal(r: dict[str, Any]) -> dict[str, Any]:
            e, m = _num(r.get("el_kwh")), _num(r.get("model_el_kwh"))
            f = min(CMP_CAL_RANGE[1], max(CMP_CAL_RANGE[0], e / m)) if e and m and e > 0 and m > 0 else 1.0
            return {**r, "faktor": round(f, 3), **{k: round(float(r[k]) * f, 2) for k in ("jævn_kr", "pause_kr", "jævn_el_kwh", "pause_el_kwh")
                                                   if _num(r.get(k)) is not None}}

        store = {d: cal(r) for d, r in raw.items()}
        today = dt_util.now().date()
        keys = ("varme_kwh", "el_kwh", "kr", "model_kr", "jævn_kr", "pause_kr", "jævn_el_kwh", "pause_el_kwh")

        def span(n: int) -> dict[str, Any] | None:
            ds = [d for d in sorted(store) if d >= (today - timedelta(days=n)).isoformat()]
            if not ds:
                return None
            el, mel = (sum(float(raw[d].get(k) or 0.0) for d in ds) for k in ("el_kwh", "model_el_kwh"))
            return {"dage": len(ds), "fra": ds[0], "til": ds[-1], **{k: round(sum(float(store[d].get(k) or 0.0) for d in ds), 1) for k in keys},
                    "faktor": round(el / mel, 3) if el > 0 and mel > 0 else None}

        y = (today - timedelta(days=1)).isoformat()
        return {"i_går": {"dato": y, **store[y]} if y in store else None, "uge": span(7), "måned": span(30),
                "døgn": [{"dato": d, **{k: store[d].get(k) for k in ("timer", "ude", *keys, "faktor")}} for d in sorted(store)[-14:]],
                "metode": "samme varme (rumvarme, timer uden varmt vand) leveret på tre måder: Varmemodels faktiske drift (målt el × timens "
                          "pris), jævnt over døgnet og jævnt med pause kl. 17–21 – de to sidste regnet, som planen regner (husets "
                          "COP-model ved timens udetemperatur og fremløb, med gulvet som lager) og justeret døgn for døgn, så samme "
                          "model rammer den målte el på Varmemodels egne timer (faktor); model_kr er modellen uden justering"}

    def measure_source(self, text: str) -> SourceState | None:
        """Hvilken varmekilde (etage) et tiltag gælder: kildens navn i titel/beskrivelse, ellers etage-ord, ellers den vandbårne."""
        t = (text or "").lower()
        for s in self.sources.values():
            if s.name and s.name.lower() in t:
                return s
        # Et rums navn i teksten: rummets varmekilde (fx »termostat i <rum>« → rummets etage)
        for r in sorted(self.rooms_cfg, key=lambda x: -len(x.get("name") or "")):
            if r.get("name") and r["name"].lower() in t and (rs := self.room_source(r)) is not None:
                return rs
        air = next((s for s in self.sources.values() if s.kind != SOURCE_HYDRONIC), None)
        if air and any(w in t for w in ("1. sal", "1.sal", "første sal", "overetage", "1st floor", "upstairs")):
            return air
        return self.hydronic

    def _zone_hours(self, s: SourceState, room_hours: dict[str, list[Any]] | None) -> list[Hour]:
        """Kildens timer med kildens egen tilførsel (varme, eller el for luft-luft) og etagens temperatur (snit af dens rum)."""
        zone: dict[int, list[float]] = {}
        for r in self.rooms_cfg:
            if self.room_source(r) is s:
                for rh in (room_hours or {}).get(r["key"]) or []:
                    if rh.t_room is not None:
                        zone.setdefault(rh.ts, []).append(rh.t_room)
        out = []
        for h in s.last_hours:
            q = self._source_input(s, h)
            zt = zone.get(h.ts)
            out.append(replace(h, q=q, t_in=(sum(zt) / len(zt)) if zt else (h.t_in if s.kind == SOURCE_HYDRONIC else None)))
        return out

    async def _measures(self, room_hours: dict[str, list[Any]] | None = None) -> list[dict[str, Any]]:
        """Før/efter for hvert energitiltag i kalenderen, for den etage (varmekilde) tiltaget gælder.

        Vandbåren kilde: etagens varmetab (W/K) fra den målte varme. Luft-luft: etagens el pr. grad (W el/K) – varmen
        måles ikke, men ændringen i % viser, om tiltaget virker (så længe COP er nogenlunde den samme)."""
        cal = self._id(CONF_MEASURES_CALENDAR)
        if not cal or self.hydronic is None:
            return []
        days = int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS)
        end = dt_util.now()
        resp = await self.hass.services.async_call(
            "calendar", "get_events", {"start_date_time": end - timedelta(days=days), "end_date_time": end},
            target={"entity_id": cal}, blocking=True, return_response=True)
        events = ((resp or {}).get(cal) or {}).get("events") or []
        zh: dict[str, list[Hour]] = {}
        out = []
        # Måletavlens døgn (0.92.0): før/efter på de tal, huset styres efter – kroner pr. graddag, timer under gulvet, leveret
        today = end.date().isoformat()
        score_days = {d: x["sc"] for d, x in (self.ledger.get("d") or {}).items() if x.get("sc") and d < today}
        ev_days: list[tuple[str, str]] = []
        for ev in events:
            if any(w in f"{ev.get('summary') or ''} {ev.get('description') or ''}".lower() for w in LEARN_IGNORE_WORDS):
                continue  # en periode, der skal ignoreres i læringen – ikke et energitiltag
            src = self.measure_source(f"{ev.get('summary') or ''} {ev.get('description') or ''}") or self.hydronic
            if src.sid not in zh:
                zh[src.sid] = self._zone_hours(src, room_hours)
            hours = zh[src.sid]
            d = dt_util.parse_datetime(str(ev.get("start"))) or None
            if d is None:
                dd = dt_util.parse_date(str(ev.get("start")))
                d = datetime.combine(dd, datetime.min.time(), dt_util.get_default_time_zone()) if dd else None
            if d is None:
                continue
            ts = d.timestamp()
            before = [h for h in hours if h.ts < ts]
            after = [h for h in hours if h.ts >= ts + 86400]
            pw, pg = self.plant()
            fb = await self.hass.async_add_executor_job(partial(fit_heat_loss, before, plant_w_k=pw, ground=pg))
            fa = await self.hass.async_add_executor_job(partial(fit_heat_loss, after, plant_w_k=pw, ground=pg))
            chg = round((fa.value - fb.value) / fb.value * 100, 1) if fa.value and fb.value else None
            out.append({"navn": ev.get("summary"), "dato": d.date().isoformat(), "kilde": src.name,
                        "enhed": "W/K" if src.kind == SOURCE_HYDRONIC else "W el/K", "før_w_k": fb.value and round(fb.value, 1),
                        "efter_w_k": fa.value and round(fa.value, 1), "ændring_pct": chg,
                        "dage_før": round(len(before) / 24), "dage_efter": round(len(after) / 24),
                        "forklaringsgrad_før": fb.r2 and round(fb.r2, 2), "forklaringsgrad_efter": fa.r2 and round(fa.r2, 2),
                        "note": None if chg is not None else "for lidt data",  # kravet (ca. 16 døgn på hver side) står i kortets forklaring
                        "tavle": beforeafter.compare(score_days, d.date().isoformat(), src.name,
                                                     [r["name"] or r["key"] for r in self.rooms_cfg if self.room_source(r) is src])})
            ev_days.append((d.date().isoformat(), str(ev.get("summary") or "")))
        # Tiltag tæt på hinanden kan ikke skilles ad: nævn de andre inden for tre døgn
        for row, (day, name) in zip(out, ev_days):
            near = [n for dd, n in ev_days if n != name and abs((datetime.fromisoformat(dd) - datetime.fromisoformat(day)).days) <= 3]
            if near:
                row["tavle"]["samtidig"] = len(near)
        return out

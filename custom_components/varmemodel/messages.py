"""Beskeder – en del af koordinatoren (0.48.0: delt op efter ansvar).

Beskeder: varsler forud, driftsbeskeder og hvem der får dem.
"""

from __future__ import annotations

from datetime import datetime
import logging
import time
from typing import Any

from homeassistant.util import dt as dt_util

from .common import SourceState, _clock, _dk_txt, _hhmm, _ts_local_iso
from .const import (
    CONF_NOTIFY,
    CONF_NOTIFY_URL,
    EVENT_VARSEL,
    RED_DAY_H,
    VARSEL_CLEAR,
    VARSEL_COOLDOWN,
    VARSEL_MIN,
    VARSEL_UNUSUAL,
    VARSEL_URGENT,
    VARSEL_WORSE,
)

_LOGGER = logging.getLogger(__name__)


class Messages:
    """Beskeder: varsler forud, driftsbeskeder og hvem der får dem."""

    def _varsel_check(self, s: SourceState, plan: dict[str, Any]) -> dict[str, Any] | None:
        """Kildens kandidater til besked forud: rum, der forudsiges mindst VARSEL_MIN °C under grænsen og mindst
        VARSEL_UNUSUAL °C koldere end rummets sædvanlige dårlige dag – nye, eller mindst VARSEL_WORSE °C værre end sidst
        varslet. Et rum, der ikke længere er et problem (under VARSEL_CLEAR), glemmes, så et nyt problem senere varsles igen.
        Markerer intet som varslet (det gør _varsel_all, når beskeden faktisk sendes)."""
        st = self.air.setdefault(f"varsel:{s.sid}", {})
        known: dict[str, float] = st.setdefault("rum", {})
        base: dict[str, float] = st.get("base") or {}
        by_room = {x["rum"]: x for x in plan.get("problems") or []}
        for name in list(known):
            if name not in by_room or by_room[name]["under"] < VARSEL_CLEAR:
                known.pop(name)
        cur = {n: x for n, x in by_room.items() if x["under"] >= VARSEL_MIN
               and (base.get(n) is None or x["temp"] - x["grænse"] < base[n] - VARSEL_UNUSUAL)}
        new = [n for n in cur if n not in known]
        worse = [n for n in cur if n in known and cur[n]["under"] >= known[n] + VARSEL_WORSE]
        if not new and not worse:
            return None
        return {"s": s, "plan": plan, "cur": cur, "new": new, "worse": worse, "base": base}

    def _varsel_all(self, plans: dict[str, dict[str, Any]], now: float) -> None:
        """Besked forud – én samlet for huset (alle varmekilder) og højst én pr. VARSEL_COOLDOWN; et nyt problem, der begynder
        inden for VARSEL_URGENT, sendes dog straks (der er stadig tid til at gøre noget). Hændelsen EVENT_VARSEL bærer en
        færdig tekst (dansk) og data, så en automation kan sende den videre (fx til telefonen)."""
        cands = [c for sid, pl in plans.items() if (src := self.sources.get(sid)) is not None
                 for c in [self._varsel_check(src, pl)] if c]
        if not cands:
            return
        g = self.air.setdefault("varsel", {})
        # Nødbesked: kun et nyt, usædvanligt problem, der begynder inden for VARSEL_URGENT (lange røde dage har deres egen besked
        # én gang pr. døgn), og højst én pr. VARSEL_COOLDOWN
        urgent = []
        for c in cands:
            # Kun et problem, der ligger fremme: et, der allerede er begyndt (fx midt i en blokering), giver ingen besked –
            # den kom ellers aften efter aften, mens intet kunne gøres (0.45.0)
            un = [n for n in c["new"] if 0 < c["cur"][n]["fra_ts"] - now < VARSEL_URGENT]
            if un:
                urgent.append({**c, "new": un, "worse": [], "cur": {n: c["cur"][n] for n in un}})
        cands = urgent
        if not cands or now - float(g.get("t") or 0) < VARSEL_COOLDOWN:
            return
        parts, rows_all, last, warn_cant, raises = [], [], now, False, []
        for c in cands:
            s, cur, base = c["s"], c["cur"], c["base"]
            for n in c["new"] + c["worse"]:
                self.air[f"varsel:{s.sid}"]["rum"][n] = cur[n]["under"]
            rows = sorted(cur.values(), key=lambda x: (x["fra_ts"], -x["under"]))
            items = []
            for x in rows:
                usual = f", normalt ned til {x['grænse'] + base[x['rum']]:.1f}" if base.get(x["rum"]) is not None else ""
                items.append(f"- {x['rum']} {x['temp']:.1f} °C {_clock(x['ts'])} (grænse {x['grænse']:.1f}{usual}"
                             + (f", under fra {_clock(x['fra_ts'])}" if x["fra_ts"] < x["ts"] else "") + ")")
                rows_all.append({"kilde": s.name, **x})
            parts.append(f"{s.name}:\n" + "\n".join(items))
            last = max([last] + [x["ts"] + 3600 for x in rows])
            warn_cant |= any("kan ikke dækkes" in w for w in c["plan"].get("warnings") or [])
            if c["plan"].get("flow_raise"):
                raises.append(f"{s.name} hæver allerede fremløbet {c['plan']['flow_raise']:.0f} °C.")
        reds = [(a, b) for a, b in self.red_spans if b > now and a < last]
        extra = []
        if reds:
            extra.append("Blokeret " + ", ".join(f"{_clock(a)}–{dt_util.as_local(dt_util.utc_from_timestamp(b)).strftime('%H:%M')}"
                                                 for a, b in reds) + ".")
        if warn_cant:
            extra.append("Planen kan ikke dække behovet i de frie timer.")
        extra += raises
        text = _dk_txt("\n\n".join(parts) + ("\n\n" + " ".join(extra) if extra else "")).strip()
        first = min(rows_all, key=lambda x: x["fra_ts"])
        short = _dk_txt(", ".join(dict.fromkeys(x["rum"] for x in rows_all)) + f" under grænsen fra {_clock(first['fra_ts'])}.")
        g.update(t=round(now), tekst=text)
        self._varsel_send({
            "titel": "Varme: problem inden for 3 timer", "type": "snart", "kort": short,
            "kilde": " og ".join(c["s"].name for c in cands), "nye": [n for c in cands for n in c["new"]],
            "værre": [n for c in cands for n in c["worse"]], "tekst": text,
            "problemer": [{"kilde": x["kilde"], "rum": x["rum"], "kl": _ts_local_iso(x["ts"]), "fra": _ts_local_iso(x["fra_ts"]),
                           "temp": x["temp"], "grænse": x["grænse"], "under": x["under"], "blokeret": x["blokeret"]} for x in rows_all],
            "blokeret": [{"fra": _ts_local_iso(a), "til": _ts_local_iso(b)} for a, b in reds],
        })

    def _red_day_msg(self, plans: dict[str, dict[str, Any]], now: float) -> None:
        """Lang rød dag (brugerens regel): røde timer pr. døgn talt pr. kvarter (rød zone og prisloft). Over RED_DAY_H er der
        noget at være opmærksom på – én besked pr. døgn, så snart det er kendt (typisk når morgendagens priser kommer), og
        før døgnets første røde kvarter. Den nævner de røde perioder og planens laveste temperaturer for døgnets rum, og
        de rum markeres som varslet (ingen nødbesked bagefter for det samme)."""
        g = self.air.setdefault("varsel", {})
        if "dage" not in g and not self._red_q:
            return  # lige efter en genstart: de røde kvarterer er ikke læst endnu – første kørsel venter (ellers blev kendte dage sendt)
        first_run = "dage" not in g
        sent: list[str] = g.setdefault("dage", [])
        today = dt_util.now().date()
        per_day: dict[str, list[int]] = {}
        for q in sorted(self._red_q):
            per_day.setdefault(dt_util.as_local(dt_util.utc_from_timestamp(q)).date().isoformat(), []).append(q)
        for d, qs in sorted(per_day.items()):
            hrs = len(qs) / 4
            if hrs <= RED_DAY_H or d in sent:
                continue
            if first_run:
                sent.append(d)  # kendte dage ved første kørsel: ingen besked (brugeren kender dem allerede)
                continue
            if d < today.isoformat() or (d == today.isoformat() and min(qs) <= now):
                continue  # døgnet er gået i gang – beskeden skulle være kommet før
            day_end = max(qs) + 900
            spans = [(a, b) for a, b in self.red_spans if a < day_end and b > min(qs)]
            span_txt = ", ".join(f"{dt_util.as_local(dt_util.utc_from_timestamp(a)).strftime('%H:%M')}–"
                                 f"{dt_util.as_local(dt_util.utc_from_timestamp(b)).strftime('%H:%M')}" for a, b in spans)
            label = {0: "I dag", 1: "I morgen", 2: "I overmorgen"}.get((datetime.fromisoformat(d).date() - today).days, d)
            items, rows = [], []
            for sid, pl in plans.items():
                src = self.sources.get(sid)
                if src is None:
                    continue
                st = self.air.setdefault(f"varsel:{sid}", {})
                base = st.get("base") or {}
                mine = [x for x in pl.get("problems") or [] if x["under"] >= VARSEL_MIN
                        and min(qs) - 6 * 3600 <= x["ts"] <= day_end + 6 * 3600]
                for x in sorted(mine, key=lambda x: -x["under"]):
                    usual = f", normalt ned til {x['grænse'] + base[x['rum']]:.1f}" if base.get(x["rum"]) is not None else ""
                    items.append(f"- {x['rum']} {x['temp']:.1f} °C {_clock(x['ts'])} (grænse {x['grænse']:.1f}{usual})")
                    st.setdefault("rum", {})[x["rum"]] = x["under"]
                    rows.append({"kilde": src.name, **x})
            # Lang tekst (Home Assistants notifikationer, markdown) og kort tekst (telefonen)
            text = _dk_txt(f"{label}: {hrs:g} røde timer ({span_txt}).\n\n"
                           + ("Planen forventer:\n" + "\n".join(items) if items else "Planen forventer, at rummene holder."))
            worst = max(rows, key=lambda x: x["under"]) if rows else None
            short = _dk_txt(f"{hrs:g} røde timer ({span_txt}). "
                            + (f"{len(rows)} rum under grænsen – værst {worst['rum']} {worst['temp']:.1f} °C." if worst
                               else "Rummene forventes at holde."))
            sent.append(d)
            g["dage"] = sent[-10:]
            self._varsel_send({
                "titel": f"Varme: lang rød dag {label.lower()}", "type": "rød_dag", "kilde": "Huset", "dato": d, "røde_timer": hrs,
                "tekst": text, "kort": short, "nye": [], "værre": [],
                "problemer": [{"kilde": x["kilde"], "rum": x["rum"], "kl": _ts_local_iso(x["ts"]), "fra": _ts_local_iso(x["fra_ts"]),
                               "temp": x["temp"], "grænse": x["grænse"], "under": x["under"], "blokeret": x["blokeret"]} for x in rows],
                "blokeret": [{"fra": _ts_local_iso(a), "til": _ts_local_iso(b)} for a, b in spans],
            })

    def _emergency_msg(self, plans: dict[str, dict[str, Any]]) -> None:
        """Nødvarme (0.91.0): én besked, når en plan lægger varme i nødtimer – det er usædvanligt. Ny besked først, når
        nødvarmen har været væk af planerne igen."""
        rows = [(self.sources[sid].name, x) for sid, pl in plans.items() if sid in self.sources
                for x in pl.get("hours") or [] if x.get("nød") and (x.get("heat_kw") or 0) > 0]
        if not rows:
            self._drift_clear("nød")
            return
        first = min(x["ts"] for _n, x in rows)
        names = " og ".join(dict.fromkeys(n for n, _x in rows))
        kr = sum(float(x.get("cost") or 0.0) for _n, x in rows)
        self._drift_msg("nød", "Varme: nødvarme i blokerede timer", _dk_txt(f"{names}: nødvarme fra {_clock(first)}."),
                        _dk_txt(f"Blokeringen varer længere end den længste tid uden varme. {names} varmer i {len(rows)} af de "
                                f"blokerede timer fra {_clock(first)} – kun nok til at holde rummene på gulvet minus det, de må "
                                f"gå under i røde timer, og i de billigste af timerne. Ventet pris: ca. {kr:.1f} kr."))

    def _drift_msg(self, key: str, titel: str, kort: str, tekst: str) -> None:
        """Én driftsbesked pr. hændelse: samme nøgle sender først igen, når fejlen har været væk (``_drift_clear``)."""
        g = self.air.setdefault("varsel", {}).setdefault("drift", {})
        if g.get(key):
            return
        g[key] = round(time.time())
        self._varsel_send({"titel": titel, "type": "drift", "kort": kort, "tekst": tekst, "kilde": "Varmemodel",
                                                "nye": [], "værre": [], "problemer": [], "blokeret": []})

    def _varsel_send(self, data: dict[str, Any]) -> None:
        """En besked fra Varmemodel (0.47.0): hændelsen ``varmemodel_varsel`` som før (til egne automationer) – og, når der er
        valgt modtagere i opsætningen, sendt direkte: en vedvarende besked i Home Assistant og en kort besked til hver valgt
        notify-tjeneste (med et link til fanen, når der er valgt en side)."""
        self.hass.bus.async_fire(EVENT_VARSEL, data)
        targets = [t for t in (self.conf.get(CONF_NOTIFY) or []) if t]
        if not targets:
            return
        title = str(data.get("titel") or "Varmemodel")
        nid = f"varmemodel_{data.get('type') or 'varsel'}_{data.get('dato') or ''}"
        self.hass.async_create_task(self.hass.services.async_call(
            "persistent_notification", "create", {"notification_id": nid, "title": title, "message": str(data.get("tekst") or data.get("kort") or "")}))
        self._notify_targets(targets, title, f"{data.get('kort') or 'Se detaljer.'} Detaljer i Home Assistant.", data.get("tag"))

    def _notify_targets(self, targets: list[str], title: str | None, message: str, tag: str | None = None) -> None:
        url = self.conf.get(CONF_NOTIFY_URL) or None
        for t in targets:
            dom, _, svc = str(t).partition(".")
            if dom != "notify" or not svc:
                continue
            extra: dict[str, Any] = {}
            if url:
                extra.update(clickAction=url, url=url)
            if tag:
                extra["tag"] = tag
            payload: dict[str, Any] = {"message": message, **({"title": title} if title else {}), **({"data": extra} if extra else {})}
            self.hass.async_create_task(self._notify_call(svc, payload))

    async def _notify_call(self, svc: str, payload: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call("notify", svc, payload, blocking=True)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Varmemodel: beskeden kunne ikke sendes med notify.%s", svc)

    def _missing_msg(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """»Mangler data« som besked (0.47.0): når et rum eller udeføleren falder ud (også når flere falder ud), og beskeden
        fjernes igen fra telefonen, når alt måler."""
        targets = [t for t in (self.conf.get(CONF_NOTIFY) or []) if t]
        if not targets:
            return
        b_r, a_r = set((before.get("rum") or {})), set((after.get("rum") or {}))
        new = sorted(a_r - b_r) + (["udeføleren"] if after.get("udeføler") and not before.get("udeføler") else [])
        if new:
            parts = []
            for name, x in (after.get("rum") or {}).items():
                t = x.get("sidste_måling")
                parts.append(f"{name} (sidste måling {_hhmm(t)})" if t else f"{name} (aldrig målt)")
            if after.get("udeføler"):
                parts.append("udeføleren")
            self._notify_targets(targets, "Varmemodel mangler data",
                                 f"{', '.join(parts)} måler ikke. Varmemodel bruger forudsigelsen imens. Tjek føleren (batteri, forbindelse).",
                                 "varmemodel_mangler_data")
        elif (b_r or before.get("udeføler")) and not (a_r or after.get("udeføler")):
            mob = [t for t in targets if str(t).startswith("notify.mobile_app_")]
            self._notify_targets(mob, None, "clear_notification", "varmemodel_mangler_data")

    def _drift_clear(self, key: str) -> None:
        ((self.air.get("varsel") or {}).get("drift") or {}).pop(key, None)

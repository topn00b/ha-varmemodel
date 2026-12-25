"""Ændringsloggens kobling til huset (0.99.0): opdager ændrede indstillinger og nye udgaver – og måler dem før/efter.

Ét sted: hver gang indstillingerne gemmes, holdes de op mod det, de var sidst. Så kommer en ny indstilling med af sig selv.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import beforeafter, changes
from .const import AIR_BOOST, BATH_NOW, IM_COLD, PUMP_OFF_TEST, PUMP_TEST, ROOM_FLOOR

_LOGGER = logging.getLogger(__name__)

ACTIONS = {AIR_BOOST, BATH_NOW, IM_COLD, PUMP_TEST, PUMP_OFF_TEST}  # handlinger med udløb – ikke indstillinger
SEED_DAYS = 14  # første gang: så langt tilbage, Home Assistants historik normalt rækker
DOMAINS = ("number", "select", "switch", "time")


def setting_names() -> dict[str, str]:
    """Indstillingernes danske navne (kortene er på dansk) – af integrationens egen oversættelse."""
    ent = json.loads((Path(__file__).parent / "translations" / "da.json").read_text(encoding="utf-8")).get("entity") or {}
    return {k: v["name"] for dom in DOMAINS for k, v in (ent.get(dom) or {}).items() if v.get("name")}


class ChangeLog:
    """Blandes ind i koordinatoren; bruger dens indstillinger, kilder, rum, tiltag og måletavlens døgn."""

    changes: list[dict[str, Any]]
    change_rows: list[dict[str, Any]]
    _settings_seen: dict[str, Any]
    _names: dict[str, str]

    def _named(self, key: str) -> tuple[str, str | None]:
        """Indstillingens navn og varmekilden, den gælder (None = hele huset)."""
        owner, _, k = key.rpartition(".")
        name = self._names.get(k) or k.replace("_", " ").capitalize()
        if owner in self.sources:
            return name, self.sources[owner].name
        if owner and (r := next((x for x in self.rooms_cfg if x.get("subentry_id") == owner), None)) is not None:
            s = self.room_source(r)
            return f"{r['name'] or r['key']}: {'gulv' if k == ROOM_FLOOR else name}", s.name if s else None
        return name, None

    def _note_settings(self) -> None:
        """Hold indstillingerne op mod det, de var sidst. Må aldrig stoppe, at de gemmes."""
        try:
            was, now = self._settings_seen, dict(self.settings)
            for k in [k for k in {**was, **now} if was.get(k) != now.get(k)]:
                if not k.endswith("_since") and k.rpartition(".")[2] not in ACTIONS:
                    name, src = self._named(k)
                    changes.note(self.changes, time.time(), "indstilling", name, was.get(k), now.get(k), src)
            self._settings_seen = now
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Ændringsloggen kunne ikke føres")

    def _note_version(self, seen: str | None) -> None:
        if seen and self._sw:
            changes.note(self.changes, time.time(), "udgave", "Varmemodel", seen, self._sw)

    def _changes_sync(self, ids: dict[str, str]) -> list[tuple[float, str, str, str]]:
        """(tid, indstilling, fra, til) for hvert skift i historikken. ``ids``: entitet → indstilling."""
        end = dt_util.utcnow()
        res = history.get_significant_states(self.hass, end - timedelta(days=SEED_DAYS), end, list(ids), include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        out = []
        for eid, key in ids.items():
            vals = [(z.last_updated.timestamp(), z.state) for z in res.get(eid, []) if z.state not in ("unavailable", "unknown")]
            out += [(b[0], key, a[1], b[1]) for a, b in zip(vals, vals[1:]) if a[1] != b[1]]
        return sorted(out)

    async def seed_changes(self, _now: Any = None) -> None:
        """Første gang: loggen begynder med det, Home Assistants historik husker af egne indstillinger."""
        try:
            pre = f"{self.entry.entry_id}_"
            floors = {f"{ROOM_FLOOR}_{r['key']}": f"{r.get('subentry_id')}.{ROOM_FLOOR}" for r in self.rooms_cfg}  # gulvet er navngivet efter føleren
            ids: dict[str, str] = {}
            for e in er.async_entries_for_config_entry(er.async_get(self.hass), self.entry.entry_id):
                key = e.unique_id.removeprefix(pre)
                owner = next((sid for sid in self.sources if key.startswith(f"{sid}_")), None)
                key = floors.get(key) or (f"{owner}.{key.removeprefix(owner + '_')}" if owner else key)
                if e.domain in DOMAINS and key.rpartition(".")[2] not in ACTIONS:
                    ids[e.entity_id] = key
            rows = await get_instance(self.hass).async_add_executor_job(self._changes_sync, ids) if ids else []
            log: list[dict[str, Any]] = []
            first = self.changes[0]["t"] if self.changes else time.time()
            for t, key, a, b in rows:
                if t < first:
                    name, src = self._named(key)
                    changes.note(log, t, "indstilling", name, a, b, src)
            self.changes[:0] = log
            self._change_rows()
            self._notify()
        except Exception:  # noqa: BLE001 – uden historik begynder loggen nu
            _LOGGER.exception("Ændringsloggen kunne ikke begynde med historikken")

    def _change_rows(self) -> None:
        """Før/efter på måletavlens døgn – én række pr. dato og varmekilde med alt, der blev ændret dén dag."""
        today = dt_util.now().date().isoformat()
        days = {d: x["sc"] for d, x in (self.ledger.get("d") or {}).items() if x.get("sc") and d < today}
        rows: dict[tuple[str, str], dict[str, list[str]]] = {}
        for m in self.measures:
            rows.setdefault((m["dato"], m["kilde"]), {"tiltag": [], "ændret": []})["tiltag"].append(m["navn"])
        for k, xs in changes.group(self.changes, lambda t: self._local_day(int(t)), [s.name for s in self.sources.values()]).items():
            if left := changes.net(xs):
                rows.setdefault(k, {"tiltag": [], "ændret": []})["ændret"] = changes.text(left)
        n = lambda r: len(r["tiltag"]) + len(r["ændret"])  # noqa: E731
        out = []
        for (day, name), r in sorted(rows.items(), reverse=True):
            d0 = date.fromisoformat(day)
            near = sum(n(x) for (d, s), x in rows.items() if s == name and d != day and abs((date.fromisoformat(d) - d0).days) <= beforeafter.WINDOW)
            rooms = [x["name"] or x["key"] for x in self.rooms_cfg if (s := self.room_source(x)) is not None and s.name == name]
            out.append({"dato": day, "kilde": name, **r, "andre": near, "tavle": beforeafter.compare(days, day, name, rooms)})
        self.change_rows = out

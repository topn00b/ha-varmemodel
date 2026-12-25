"""Diagnostik: kalibreringen og anonymiserede timetal (relative tider, ingen entitets-id'er)."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
import re
from typing import Any

from homeassistant.core import HomeAssistant

from . import VarmemodelConfigEntry
from .planner import air_plan_input_dump, plan_input_dump


def _aliases(c: Any) -> dict[str, str]:
    """Opsætningens navne → rum_1, kilde_1, nabo_1 … (de samme numre som i resten af filen)."""
    out = {(r["name"] or r["key"]): f"rum_{i + 1}" for i, r in enumerate(c.rooms_cfg)}
    out.update({r["key"]: f"rum_{i + 1}" for i, r in enumerate(c.rooms_cfg)})
    out.update({s.name: f"kilde_{i + 1}" for i, s in enumerate(c.sources.values())})
    nbs = dict.fromkeys(c._label(n) for r in c.rooms_cfg for n in r.get("neighbours") or [])  # noqa: SLF001
    for n in nbs:
        out.setdefault(n, f"nabo_{sum(v.startswith('nabo_') for v in out.values()) + 1}")
    return out


def _anonymous(x: Any, names: dict[str, str], pat: re.Pattern[str]) -> Any:
    """Alle navne skiftet ud – også som nøgler og inde i tekster (længste navn først, og kun som hele ord)."""
    if is_dataclass(x) and not isinstance(x, type):
        x = asdict(x)
    if isinstance(x, dict):
        return {_anonymous(k, names, pat): _anonymous(v, names, pat) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_anonymous(v, names, pat) for v in x]
    return pat.sub(lambda m: names[m.group(0)], x) if isinstance(x, str) else x


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: VarmemodelConfigEntry) -> dict[str, Any]:
    c = entry.runtime_data

    def r(v: float | None, n: int = 2) -> float | None:
        return None if v is None else round(v, n)

    out: dict[str, Any] = {
        "house_roles": sorted(k for k, v in {**entry.data, **entry.options}.items() if v and k not in ("name", "migrated_source")),
        "rooms": len(c.rooms_cfg),
        "mode": c.mode,
        "status": c.status,
        "runs": c.runs[-10:],
        "rooms_fit": {f"rum_{i + 1}": c.rooms.get(rm["key"]) for i, rm in enumerate(c.rooms_cfg)},
        "sources": {},
    }
    for i, s in enumerate(c.sources.values()):
        t0 = s.last_hours[-1].ts if s.last_hours else 0
        out["sources"][f"kilde_{i + 1}"] = {
            "type": s.kind,
            "roles": sorted(k for k, v in s.conf.items() if v and k not in ("name", "legacy_ids")),
            "accepted": s.accepted,
            "fits": s.fits,
            # Timer med tid som "timer før seneste time" – kan bruges som testdata uden personlige oplysninger
            "hours": [
                {"h": (h.ts - t0) // 3600, "q": r(h.q), "e": r(h.e), "t_out": r(h.t_out, 1), "t_in": r(h.t_in, 1),
                 "t_flow": r(h.t_flow, 1), "t_ret": r(h.t_ret, 1), "comp": r(h.comp, 0), "dhw": r(h.dhw, 0),
                 "defrost": h.defrost}
                for h in s.last_hours
            ],
        }
        if (pi := c.plan_inputs.get(s.sid)) is not None:
            # Den seneste plans input (anonymiseret) – genkøres med tools/replay_plan.py
            hours, model, rooms, target, kw = pi
            out["sources"][f"kilde_{i + 1}"]["plan_input"] = plan_input_dump(hours, model, rooms, target, **kw)
        elif (ai := c.air_plan_inputs.get(s.sid)) is not None:
            # Luft-luft (0.71.0): genkøres med planner.air_plan_from_dump
            hours, rooms, e_min, e_max, kw = ai
            out["sources"][f"kilde_{i + 1}"]["plan_input"] = air_plan_input_dump(hours, rooms, e_min, e_max, **kw)
    # 0.97.0: navnene stod som nøgler i rummodellerne og de lærte tal – filen er lavet til at blive delt
    names = _aliases(c)
    pat = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?!\w)")
    return _anonymous(out, names, pat) if names else out

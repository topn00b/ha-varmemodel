"""Vind og sol i planen – en del af koordinatoren (0.48.0: delt op efter ansvar).

Vejret i planen: vind og sol, når tallene er lært og sikre.
"""

from __future__ import annotations

from typing import Any

from .calibration import sun_terms
from .common import _num
from .const import SOURCE_HYDRONIC, SUN_HOUSE_MAX_KW, SUN_MIN_T, WIND_LOSS_RANGE, WIND_MAX_PCT, WIND_MIN_T
from .inputs import wind_loss_factor
from .planner import PlanHour


class Weather:
    """Vejret i planen: vind og sol, når tallene er lært og sikre."""

    def wind_model(self) -> dict[str, Any]:
        """Husets lærte vindeffekt til planen, fra den vandbårne kildes kalibrering (målt varme): {"brugt": True,
        "pct_pr_ms", "usikkerhed", "middel_ms"} – eller {"brugt": False, "grund"}. Bruges først, når tallet er regnet ud af
        data, er positivt, højst WIND_MAX_PCT % pr. m/s og mindst WIND_MIN_T gange sin usikkerhed."""
        for s in self.sources.values():
            if s.kind != SOURCE_HYDRONIC:
                continue
            a = s.accepted.get("wind_effect") or {}
            v = _num(a.get("value"))
            ex = a.get("extra") or {}
            se, mean = _num(ex.get("wind_pct_se")), _num(ex.get("wind_mean_ms"))
            if v is None or a.get("source") not in ("fit", "beholdt"):
                return {"brugt": False, "grund": a.get("note") or "endnu ikke lært"}
            if not 0 < v <= WIND_MAX_PCT:
                return {"brugt": False, "pct_pr_ms": v, "grund": "uden for det rimelige område"}
            if se is None or v < WIND_MIN_T * se:
                return {"brugt": False, "pct_pr_ms": v, "usikkerhed": se, "grund": "for usikkert endnu"}
            if mean is None:
                return {"brugt": False, "pct_pr_ms": v, "grund": "mangler kalibreringens middelvind"}
            return {"brugt": True, "pct_pr_ms": v, "usikkerhed": se, "middel_ms": mean}
        return {"brugt": False, "grund": "ingen vandbåren kilde"}

    def _apply_wind(self, hours: list[PlanHour], fw: dict[int, float]) -> dict[str, Any]:
        """Vinden ind i planens timer: varmetabets faktor pr. time ud fra vejrudsigtens vind og husets lærte vindeffekt
        (1 ved kalibreringens middelvind). Uden et brugbart vindtal eller uden vind i udsigten er alt som før."""
        wm = self.wind_model()
        for h in hours:
            # Vejrudsigtens vind i alle timer: rum med deres egen vindfølsomhed bruger den, også uden husets vindtal (0.43.0)
            h.wind = fw.get(h.ts)
        if not wm.get("brugt"):
            return wm
        lo, hi = WIND_LOSS_RANGE
        n = 0
        for h in hours:
            v = fw.get(h.ts)
            if v is None:
                continue
            h.wind = v
            h.loss = round(wind_loss_factor(v, wm["pct_pr_ms"], wm["middel_ms"], lo, hi), 4)
            n += 1
        return {**wm, "timer": n}

    def sun_model(self) -> dict[str, Any]:
        """Husets gratis varme fra solen til planen (fra vejr-fittet sammen med vindtallet): {"brugt": True, "kw_klar",
        "usikkerhed", "snit"} – eller {"brugt": False, "grund"}. Bruges, når tallet er positivt, højst SUN_HOUSE_MAX_KW og
        mindst SUN_MIN_T gange sin usikkerhed."""
        for s in self.sources.values():
            if s.kind != SOURCE_HYDRONIC:
                continue
            a = s.accepted.get("wind_effect") or {}
            ex = a.get("extra") or {}
            kw, se, mean = _num(ex.get("sun_kw_clear")), _num(ex.get("sun_kw_se")), _num(ex.get("sun_mean"))
            if kw is None or a.get("source") not in ("fit", "beholdt"):
                return {"brugt": False, "grund": "endnu ikke lært"}
            if not 0 < kw <= SUN_HOUSE_MAX_KW:
                return {"brugt": False, "kw_klar": kw, "grund": "uden for det rimelige område"}
            if se is None or kw < SUN_MIN_T * se:
                return {"brugt": False, "kw_klar": kw, "usikkerhed": se, "grund": "for usikkert endnu"}
            if mean is None:
                return {"brugt": False, "kw_klar": kw, "grund": "mangler kalibreringens gennemsnitlige sol"}
            return {"brugt": True, "kw_klar": kw, "usikkerhed": se, "snit": mean}
        return {"brugt": False, "grund": "ingen vandbåren kilde"}

    def room_sun(self, ex: dict[str, Any]) -> tuple[float, float, float]:
        """Et rums sol til planen ud fra rummodellen – samme regel som afprøvningen (``calibration.sun_terms``)."""
        return sun_terms(ex)

    def _apply_sun(self, hours: list[PlanHour], fs: dict[int, float]) -> dict[str, Any]:
        """Solen ind i planens timer: vejrudsigtens sol pr. time (til rummenes sol-led) og husets gratis varme fra solen i
        forhold til normalen (kW). Uden sikre tal er alt som før."""
        hm = self.sun_model()
        rooms = [r["name"] or r["key"] for r in self.rooms_cfg if self.room_sun((self.rooms.get(r["key"]) or {}).get("extra") or {})[0] > 0]
        if not hm.get("brugt") and not rooms:
            return {"hus": False, "rum": [], "grund": hm.get("grund"), **({"kw_klar": hm["kw_klar"]} if "kw_klar" in hm else {})}
        for h in hours:
            v = fs.get(h.ts)
            h.sun = v
            if hm.get("brugt") and v is not None:
                h.sun_kw = round(hm["kw_klar"] * (v - hm["snit"]), 3)
        return {"hus": bool(hm.get("brugt")), "rum": rooms, **({"kw_klar": hm["kw_klar"]} if "kw_klar" in hm else {}),
                **({} if hm.get("brugt") else {"grund": hm.get("grund")}), "timer": sum(1 for h in hours if h.sun is not None)}

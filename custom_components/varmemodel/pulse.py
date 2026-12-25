"""Følernes puls (0.97.0): en føler, der er holdt op med at melde, men stadig viser sit sidste tal.

Home Assistant beholder en følers værdi, når den tier (fladt batteri, uden for rækkevidde). Tallet ligner en måling, men er
det ikke. Hvor længe en føler plejer at tie, er forskelligt – nogle melder hvert minut, andre kun, når temperaturen ændrer
sig – så det læres for hver føler af dens egne pauser.

Rene funktioner på én ordbog pr. føler: ``v`` seneste værdi, ``r`` hvornår den sidst meldte, ``d`` døgnets længste pause
(dato → sekunder), ``s`` perioder, hvor den var tavs ([fra, til]), ``silent`` tavs nu.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

KEEP_DAYS = 14  # så mange døgns længste pauser huskes (døgn med meldinger – en tavs føler glemmer ikke sin puls)
MIN_DAYS = 5  # så mange skal være set, før en pause kan være for lang
# Tavs er længere end FACTOR gange den næstlængste af døgnenes længste pauser. Den næstlængste, så én lang tavshed ikke
# gør føleren til en, der plejer at tie. Faktoren er prøvet på 12 følere i 14 døgn: 2,5 fangede en død føler efter 5 timer
# uden falske alarmer, da pauserne var lært; 2,0 gav to.
FACTOR = 2.5
RESTART_S = 300  # samme værdi skrevet så tæt på en start er den gemte værdi, ikke en melding
KEEP_SPANS = 60


def limit(p: dict[str, Any], hold: float) -> float | None:
    """Så længe må føleren tie (sekunder) – None, til dens pauser er kendt. Aldrig under ``hold``."""
    longest = sorted((p.get("d") or {}).values(), reverse=True)
    return max(hold, FACTOR * longest[1]) if len(longest) >= MIN_DAYS else None


def _longest(p: dict[str, Any], day: str, gap: float) -> None:
    p["d"][day] = max(p["d"].get(day, 0), round(gap))


def _judge(p: dict[str, Any], now: float, hold: float) -> None:
    lim = limit(p, hold)
    p["silent"] = lim is not None and now - p["r"] > lim


def see(p: dict[str, Any], value: float, reported: float, now: float, day: str, hold: float, started: float = 0.0) -> None:
    """Én runde: føleren viser ``value`` og meldte sidst ``reported``. ``started``: hvornår Home Assistant startede."""
    if p.get("r") is None:
        p.update(v=value, r=reported, d={}, s=[], silent=False)
        return
    restored = value == p.get("v") and abs(reported - started) < RESTART_S
    if reported > p["r"] and not restored:
        if p.get("silent"):
            p["s"] = [*p["s"], [p["r"], reported]][-KEEP_SPANS:]
        _longest(p, day, reported - p["r"])
        for d in sorted(p["d"])[:-KEEP_DAYS]:
            del p["d"][d]
        p.update(v=value, r=reported)
    _judge(p, now, hold)


def seed(rows: list[tuple[float, float]], now: float, day_of: Callable[[float], str], hold: float) -> dict[str, Any]:
    """Pulsen af historikken: (tidspunkt, værdi), ældste først. Historikken husker kun ændringer, så pauserne er den tid,
    værdien stod stille – i overkanten for en føler, der gentager sin værdi; det retter sig, når den ses direkte."""
    pts: list[tuple[float, float]] = []
    for ts, v in rows:
        if not pts or v != pts[-1][1]:
            pts.append((ts, v))
    if not pts:
        return {}
    p: dict[str, Any] = {"v": pts[-1][1], "r": pts[-1][0], "d": {}, "s": [], "silent": False}
    gaps = [(a[0], b[0]) for a, b in zip(pts, pts[1:])]
    for a, b in gaps:
        _longest(p, day_of(b), b - a)
    p["d"] = {d: p["d"][d] for d in sorted(p["d"])[-KEEP_DAYS:]}
    if (lim := limit(p, hold)) is not None:
        p["s"] = [[a, b] for a, b in gaps if b - a > lim]
    _judge(p, now, hold)
    return p


def quiet_at(p: dict[str, Any] | None, ts: float) -> bool:
    """Var føleren tavs på tidspunktet – så er dens tal der ikke en måling."""
    if not p:
        return False
    return any(a < ts < b for a, b in p.get("s") or []) or bool(p.get("silent") and ts > p["r"])

"""Rød, gul og grøn regnet af prisen (0.47.0) – ren Python, så reglen kan afprøves alene.

Reglen: hvert døgn (lokal dato) deles i tredjedele efter timeprisen – den billigste tredjedel er grøn, den midterste gul og
den dyreste rød. En time, hvor prisen ligger over prisloftet, er altid rød, og et kvarter over loftet er rødt lige nu.
Varmemodel planlægger efter det og viser zonen som en føler, så andre automationer kan bruge samme regel.
"""

from __future__ import annotations

from collections.abc import Callable

ZONE_NAMES = {"g": "green", "y": "yellow", "r": "red"}


def zone_codes(prices: dict[int, float], day_of: Callable[[int], str], cap: float | None = None) -> dict[int, str]:
    """Zonen pr. time ('g', 'y' eller 'r') ud fra timepriserne (unix-sekunder → pris). Hvert døgn rangeres for sig (lige
    priser i tidsrækkefølge); ``int(n/3)`` billigste er grønne, op til ``int(2n/3)`` gule, resten røde. Over ``cap``: rød."""
    by: dict[str, list[int]] = {}
    for ts in sorted(prices):
        by.setdefault(day_of(ts), []).append(ts)
    out: dict[int, str] = {}
    for tss in by.values():
        n = len(tss)
        third, two = int(n / 3), int(n * 2 / 3)
        pos = {t: i for i, t in enumerate(sorted(tss, key=lambda t: (prices[t], t)))}
        for t in tss:
            if cap is not None and prices[t] > cap:
                out[t] = "r"
            else:
                p = pos[t]
                out[t] = "g" if p < third else ("y" if p < two else "r")
    return out


def keep_days(new: dict[int, str], old: dict[int, str], day_of: Callable[[int], str]) -> dict[int, str]:
    """Et døgn rangeres kun af et helt døgn (0.100.2). Kender prislisten færre af døgnets timer end sidst – den begynder ved nu,
    eller de kendte priser holdes lige efter en genstart – gælder zonerne fra det fulde døgn (alle døgnets timer, så det også
    huskes til næste runde). Ellers blev de timer, der var tilbage, delt i tredjedele for sig: en gul time blev rød, og en rød
    kunne blive gul."""
    days: dict[str, dict[int, str]] = {}
    for t, z in old.items():
        days.setdefault(day_of(t), {})[t] = z
    out = dict(new)
    for d in {day_of(t) for t in new}:
        if len(days.get(d) or {}) > sum(1 for t in new if day_of(t) == d):
            out.update(days[d])
    return out


def schedule_string(codes: dict[int, str]) -> str | None:
    """Zonerne som 'TIMEINDEKS|koder' (timer siden 1970 i UTC, én kode pr. time) – samme form som en tidsplan-entitet, så
    automationer, der læser den form, kan bruge Varmemodels zoner. Kun det sammenhængende stykke fra første time."""
    if not codes:
        return None
    ts = sorted(codes)
    start = ts[0] // 3600
    s = ""
    for t in ts:
        if t // 3600 != start + len(s):
            break
        s += codes[t]
    return f"{start}|{s}"


def parse_schedule(s: str | None) -> dict[int, str]:
    """'TIMEINDEKS|koder' tilbage til zonen pr. time (til at huske zonerne hen over en genstart)."""
    if not s or "|" not in s:
        return {}
    a, c = s.split("|", 1)
    try:
        start = int(a)
    except ValueError:
        return {}
    return {(start + i) * 3600: ch for i, ch in enumerate(c) if ch in ZONE_NAMES}


def zone_at(codes: dict[int, str], over_cap_q: set[int], t: float) -> str | None:
    """Zonen på tidspunktet ``t``: rød i et kvarter over prisloftet, ellers timens zone (None uden pris for timen)."""
    if int(t // 900 * 900) in over_cap_q:
        return "red"
    c = codes.get(int(t // 3600 * 3600))
    return ZONE_NAMES.get(c) if c else None


def next_change(codes: dict[int, str], over_cap_q: set[int], now: float, max_h: int = 48) -> tuple[int, str] | None:
    """Det næste kvarter, hvor zonen skifter, og zonen dér (None, hvis den ikke skifter, så langt zonerne er kendt)."""
    q = int(now // 900 * 900)
    cur = zone_at(codes, over_cap_q, now)
    for k in range(1, max_h * 4 + 1):
        t = q + k * 900
        z = zone_at(codes, over_cap_q, t)
        if z is None:
            return None
        if z != cur:
            return t, z
    return None

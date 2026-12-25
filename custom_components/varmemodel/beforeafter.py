"""Før og efter et tiltag på måletavlens tal (0.92.0) – ren regning af døgnenes rå summer (``scoreboard.day_raw``).

Tre tal, som er dem huset styres efter: kroner (og kWh el) pr. graddag for tiltagets varmekilde, timer under gulvet pr.
døgn for dens rum, og leveret mod bestilt. Døgnene før er de seneste op til ``WINDOW`` døgn før tiltagets dato, døgnene
efter de første op til ``WINDOW`` døgn efter; selve dagen er ikke med. Graddage retter for vejret – ikke for vind og sol.

Støjgrænsen (0.99.0): samme regning lagt på alle husets andre datoer giver også udslag. En virkning kan først ses, når den er
større end det dobbelte af deres spredning – ellers er svaret »kan ikke ses endnu«, uanset hvad procenten siger.
"""

from __future__ import annotations

from datetime import date, timedelta
from statistics import pstdev
from typing import Any

WINDOW = 14  # døgn på hver side
MIN_DAYS = 3  # under det vises intet
FULL_DAYS = 7  # under det er tallene foreløbige
MIN_GD = 1.0  # graddage i alt på en side, før »pr. graddag« giver mening
NOISE_MIN = 15  # så mange andre datoer skal regningen kunne lægges på, før støjen er kendt


def _side(days: dict[str, dict[str, Any]], which: list[str], source: str, rooms: list[str]) -> dict[str, Any]:
    kr = el = gd = gd_kr = 0.0
    n = n_kr = 0
    best = snit = paid = 0.0
    ordered = got = 0.0
    room: dict[str, dict[str, Any]] = {}
    for d in which:
        raw = days[d]
        s = (raw.get("kilder") or {}).get(source) or {}
        g = raw.get("gd") if (raw.get("gd_n") or 0) >= 20 else None
        c = s.get("c")
        if c is not None and g is not None:
            n += 1
            el += c["el"]
            gd += g
            if c.get("kr") is not None and c.get("priced", True):
                n_kr += 1
                kr += c["kr"]
                gd_kr += g
                best, snit, paid = best + c["el_billigst"], snit + c["el_snit"], paid + c["kr"]
        if s.get("timer"):
            ordered, got = ordered + s["bestilt"], got + s["leveret"]
        for name in rooms:
            r = (raw.get("rum") or {}).get(name)
            if not r or not r.get("timer"):
                continue
            x = room.setdefault(name, {"døgn": 0.0, "t": 0.0, "lo": None})
            x["døgn"] += r["timer"] / 24
            x["t"] += r["t_fri"] + r["t_rød"]
            if r.get("lo") is not None:
                x["lo"] = r["lo"] if x["lo"] is None else min(x["lo"], r["lo"])
    return {"døgn": n, "døgn_kr": n_kr,
            "el_gd": el / gd if gd >= MIN_GD else None, "kr_gd": kr / gd_kr if gd_kr >= MIN_GD and n_kr >= MIN_DAYS else None,
            "fanget": 100 * (snit - paid) / (snit - best) if snit - best > 0.05 else None,
            "leveret": 100 * got / ordered if ordered > 0.5 else None,
            "rum": {k: {"t": v["t"] / v["døgn"], "lo": v["lo"]} for k, v in room.items() if v["døgn"] >= MIN_DAYS}}


def _pair(a: float | None, b: float | None, nd: int) -> dict[str, Any] | None:
    if a is None or b is None:
        return None
    return {"før": round(a, nd), "efter": round(b, nd), "pct": round(100 * (b - a) / a) if abs(a) > 1e-9 else None}


def noise(days: dict[str, dict[str, Any]], source: str, before: int, after: int) -> dict[str, int | None]:
    """Støjgrænsen i % for el og kroner pr. graddag: det dobbelte af spredningen, når samme regning – med lige så mange døgn på
    hver side – lægges på alle datoer i ``days``. None, når der er for få datoer til at kende den."""
    ds = sorted(days)
    got: dict[str, list[float]] = {"el_gd": [], "kr_gd": []}
    for i in range(before, len(ds) - after):
        a, b = _side(days, ds[i - before:i], source, []), _side(days, ds[i + 1:i + 1 + after], source, [])
        for k, v in got.items():
            if a[k] and b[k] is not None:
                v.append(100 * (b[k] - a[k]) / a[k])
    return {k: max(1, round(2 * pstdev(v))) if len(v) >= NOISE_MIN else None for k, v in got.items()}


def compare(days: dict[str, dict[str, Any]], day: str, source: str, rooms: list[str]) -> dict[str, Any]:
    """Før/efter for et tiltag den ``day`` (ISO-dato). ``days``: dato → døgnets rå summer; ``rooms``: kildens rum."""
    d0 = date.fromisoformat(day)
    lo, hi = (d0 - timedelta(days=WINDOW)).isoformat(), (d0 + timedelta(days=WINDOW)).isoformat()
    before = sorted(d for d in days if lo <= d < day)
    after = sorted(d for d in days if day < d <= hi)
    a, b = _side(days, before, source, rooms), _side(days, after, source, rooms)
    n = min(a["døgn"], b["døgn"])
    out: dict[str, Any] = {"døgn_før": a["døgn"], "døgn_efter": b["døgn"],
                           "status": "for få døgn" if n < MIN_DAYS else ("foreløbig" if n < FULL_DAYS else "ok")}
    if n < MIN_DAYS:
        return out
    out.update(el_gd=_pair(a["el_gd"], b["el_gd"], 2), kr_gd=_pair(a["kr_gd"], b["kr_gd"], 2),
               fanget=_pair(a["fanget"], b["fanget"], 0), leveret=_pair(a["leveret"], b["leveret"], 0),
               rum={k: {"under_t": _pair(a["rum"][k]["t"], b["rum"][k]["t"], 1),
                        "laveste": _pair(a["rum"][k]["lo"], b["rum"][k]["lo"], 1)} for k in rooms if k in a["rum"] and k in b["rum"]})
    lim = noise(days, source, len(before), len(after))
    for k, g in lim.items():
        if out[k] is not None:
            out[k]["grænse"] = g
    el = out["el_gd"]
    out["dom"] = ("kan ikke måles" if el is None or el["pct"] is None else "støjen kendes ikke endnu" if lim["el_gd"] is None
                  else "kan ses" if abs(el["pct"]) > lim["el_gd"] else "kan ikke ses endnu")
    return out

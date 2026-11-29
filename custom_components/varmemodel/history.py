"""Historik for gulvkredsen og rummene (0.42.0): flow regnet af varmen, nat for nat og før/efter for ændringer.

Gulvkredsens flow måles ikke direkte. Det regnes af varmebalancen: varmen i timen (kWh varme pr. time = kW) går til gulvkredsen
og = flow × 4,18 kJ/(kg·K) × (fordelerens fremløb − retur). Kun timer med rolig drift tæller: kompressoren kørte hele timen, ingen
varmt vand, højst få minutters afrimning, gulvkredsens pumpe kørte (når den er valgt), hver telestat var helt åben eller helt
lukket, kompressoren kørte også hele timen før (ingen opstart), og ΔT og varmen er store nok til, at følernes usikkerhed
ikke fylder for meget.

Nætterne (kl. 21 → 06) er grundlaget for at se en ændring: hvert rums stigning over natten og stigningen i forhold til rummenes
snit (så en koldere nat med mere varme ikke ligner en forbedring), telestaternes åbne timer og flowet pr. mønster af åbne kredse.
Før/efter for en ændring sammenligner op til fire nætter på hver side (median, så én skæv nat ikke afgør det).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median
from typing import Any

WATER_KJ_KGK = 4.18
COMP_MIN, PUMP_MIN, VALVE_OPEN, VALVE_SHUT = 57.0, 57.0, 55.0, 5.0  # minutter i timen
DHW_MAX, DEFROST_MAX = 1.0, 4.0  # minutter i timen
MIN_DT, MIN_Q = 1.5, 2.0  # K over fordeleren og kWh varme i timen
NIGHT_FROM, NIGHT_TO = 21, 6  # lokal tid
COMPARE_NIGHTS = 4
COMPARE_DAYS = 4  # flowet: timer op til så mange døgn på hver side af ændringen


def loop_flow(q_kwh: float, dt: float) -> float:
    """Gulvkredsens flow i L/min ud fra timens varme (kWh = kW i en hel time) og fordelerens ΔT (1 L vand ≈ 1 kg)."""
    return q_kwh / (WATER_KJ_KGK * dt) * 60


def pattern_label(closed: list[str]) -> str:
    """Mønstret af kredse til visning: »alle åbne«, »Kontor lukket«, »Kontor og Soveværelse lukket« …"""
    if not closed:
        return "alle åbne"
    if len(closed) == 1:
        return f"{closed[0]} lukket"
    return f"{', '.join(closed[:-1])} og {closed[-1]} lukket"


def steady_flows(rows: list[dict[str, Any]], valves: list[tuple[str, str]], min_dt: float = MIN_DT, min_q: float = MIN_Q) -> list[dict[str, Any]]:
    """Flow i timer med rolig drift. ``rows``: pr. time {"ts", "q", "sup", "ret", "comp", "dhw", "df", "pump", "v"} (minutter;
    ``pump`` None = ingen pumpe valgt; ``v`` = minutter hver telestat var åben, mens kompressoren kørte). ``valves``: (nøgle,
    navn) for rummene med telestat. Giver {"ts", "flow", "mønster", "lukket", "dt", "q"} pr. gyldig time."""
    out: list[dict[str, Any]] = []
    by_ts = {r["ts"]: r for r in rows}
    for r in rows:
        q, sup, ret = r.get("q"), r.get("sup"), r.get("ret")
        if q is None or sup is None or ret is None:
            continue
        dt = sup - ret
        if q < min_q or dt < min_dt:
            continue
        if (r.get("comp") or 0) < COMP_MIN or (r.get("dhw") or 0) > DHW_MAX or (r.get("df") or 0) > DEFROST_MAX:
            continue
        # Også timen før skal have kørt hele vejen: i timen efter en start er de udglattede følere bagud, og ΔT er for lille
        if ((by_ts.get(r["ts"] - 3600) or {}).get("comp") or 0) < COMP_MIN:
            continue
        if r.get("pump") is not None and r["pump"] < PUMP_MIN:
            continue
        v = r.get("v") or {}
        closed: list[str] = []
        ok = True
        for key, name in valves:
            m = v.get(key)
            if m is None or VALVE_SHUT < m < VALVE_OPEN:
                ok = False
                break
            if m <= VALVE_SHUT:
                closed.append(name)
        if not ok:
            continue
        out.append({"ts": r["ts"], "flow": round(loop_flow(q, dt), 1), "mønster": pattern_label(closed), "lukket": closed,
                    "dt": round(dt, 2), "q": round(q, 2)})
    return out


def typical_flows(flows: list[dict[str, Any]], since: float, min_hours: int = 2) -> dict[str, dict[str, Any]]:
    """Median-flow pr. mønster fra ``since`` (mindst ``min_hours`` timer): {mønster: {"flow", "timer"}}."""
    by: dict[str, list[float]] = {}
    for f in flows:
        if f["ts"] >= since:
            by.setdefault(f["mønster"], []).append(f["flow"])
    return {k: {"flow": round(median(v), 1), "timer": len(v)} for k, v in by.items() if len(v) >= min_hours}


def nights(room_t: dict[int, dict[str, float | None]], q_h: dict[int, float | None], t_out: dict[int, float | None],
           valve_min: dict[int, dict[str, float]], rooms: list[tuple[str, str]], valves: list[tuple[str, str]],
           flows: list[dict[str, Any]], first: datetime, last: datetime) -> list[dict[str, Any]]:
    """Nat for nat (kl. 21 → 06) fra ``first`` til ``last`` (lokale datoer for nattens start).

    ``room_t``: timens middeltemperatur pr. rum (nøgle → °C) pr. time (timens start, unix-sekunder). Starten er timen før
    kl. 21 (20–21), slutningen timen før kl. 06 (05–06). ``q_h``/``t_out``: varme (kWh) og ude (°C) pr. time; ``valve_min``:
    minutter åben pr. telestat pr. time. ``rooms``/``valves``: (nøgle, navn). Giver pr. nat {"nat", "fra", "til", "kwh", "ude",
    "stigning", "rel", "åben_t", "flow"} – rel = rummets stigning minus snittet af rummenes stigning."""
    out: list[dict[str, Any]] = []
    day = first
    while day.date() <= last.date():
        start = day.replace(hour=NIGHT_FROM, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=1)).replace(hour=NIGHT_TO)
        s_ts, e_ts = int(start.timestamp()), int(end.timestamp())
        hrs = list(range(s_ts, e_ts, 3600))
        a, b = room_t.get(s_ts - 3600) or {}, room_t.get(e_ts - 3600) or {}
        rise = {name: round(b[k] - a[k], 2) for k, name in rooms if a.get(k) is not None and b.get(k) is not None}
        qs = [q_h.get(t) for t in hrs]
        if len(rise) >= 2 and all(q is not None for q in qs):
            m = sum(rise.values()) / len(rise)
            uo = [t_out.get(t) for t in hrs if t_out.get(t) is not None]
            opn = {name: round(sum((valve_min.get(t) or {}).get(k) or 0.0 for t in hrs) / 60, 1) for k, name in valves}
            fl = typical_flows([f for f in flows if s_ts <= f["ts"] < e_ts], s_ts, 1)
            out.append({"nat": start.date().isoformat(), "fra": s_ts, "til": e_ts, "kwh": round(sum(qs), 1),
                        "ude": round(sum(uo) / len(uo), 1) if uo else None, "stigning": rise,
                        "rel": {k: round(v - m, 2) for k, v in rise.items()}, "åben_t": opn,
                        "flow": {k: v["flow"] for k, v in fl.items()}})
        day = day + timedelta(days=1)
    return out


def open_shares(rows: list[dict[str, Any]], valves: list[tuple[str, str]], day_of: Any, days: int = 14,
                week: int = 7, virtual: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """Kredsenes åbne-andel (0.45.0): så stor en del af den tid, varmepumpen leverede rumvarme, kaldte rummets telestat på
    varme – pr. døgn og samlet for de seneste ``week`` døgn. Kredse, der skal følges ad, bør ligge nogenlunde ens; en kreds,
    der næsten altid er lukket, får mere, end rummet bruger, og en, der altid er åben, bestemmer fremløbet.

    ``rows`` som til ``steady_flows`` (``comp``/``dhw`` i minutter, ``v`` = minutter hver telestat var åben, mens
    kompressoren kørte). ``day_of``: funktion fra timens start til lokal dato (ISO). Timer med under 5 minutters rumvarme
    tæller ikke. Giver {"døgn": [{"dag", "timer", "rum": {navn: %}}], "uge": {"timer", "rum": {navn: %}}}.

    ``virtual`` (0.46.0): rum uden telestat (kredsen er altid åben). Rækkernes ``vs`` har de minutter, rummet var under
    gulvet + båndet, mens kompressoren kørte – det, en telestat ville have kaldt. De regnes som de andre og nævnes i
    "simuleret", så kortet kan mærke dem."""
    valves = [*valves, *(virtual or [])]
    vkeys = {k for k, _n in virtual or []}
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        mins = (r.get("comp") or 0.0) - (r.get("dhw") or 0.0)
        if mins < 5:
            continue
        a = by.setdefault(day_of(r["ts"]), {"min": 0.0, "v": {}})
        a["min"] += mins
        v, vs = r.get("v") or {}, r.get("vs") or {}
        for key, name in valves:
            x = vs.get(key) if key in vkeys else v.get(key)
            if x is not None:
                a["v"][name] = a["v"].get(name, 0.0) + min(float(x), mins)
    keys = sorted(by)[-days:]
    out = [{"dag": d, "timer": round(by[d]["min"] / 60, 1), "rum": {n: round(100 * m / by[d]["min"]) for n, m in by[d]["v"].items()}}
           for d in keys]
    wk = keys[-week:]
    tot = sum(by[d]["min"] for d in wk)
    names = [name for _key, name in valves]
    uge = {n: round(100 * sum(by[d]["v"].get(n, 0.0) for d in wk) / tot) for n in names if any(n in by[d]["v"] for d in wk)} if tot > 0 else {}
    return {"døgn": out, "uge": {"timer": round(tot / 60, 1), "rum": uge},
            "simuleret": [n for k, n in virtual or [] if n in uge]}


def _med(vals: list[float]) -> float | None:
    return round(median(vals), 2) if vals else None


def compare(ts: float, night_rows: list[dict[str, Any]], flows: list[dict[str, Any]], n: int = COMPARE_NIGHTS,
            days: int = COMPARE_DAYS) -> dict[str, Any]:
    """Før/efter for en ændring kl. ``ts``: op til ``n`` hele nætter på hver side (en nat, ændringen ligger midt i, tæller
    ikke) og flowet pr. mønster i timerne op til ``days`` døgn på hver side. Medianer."""
    before = [x for x in night_rows if x["til"] <= ts][-n:]
    after = [x for x in night_rows if x["fra"] >= ts][:n]
    names = sorted({k for x in before + after for k in x["rel"]})
    rum = {}
    for k in names:
        rb, ra = [x["rel"][k] for x in before if k in x["rel"]], [x["rel"][k] for x in after if k in x["rel"]]
        ob, oa = [x["åben_t"][k] for x in before if k in x.get("åben_t", {})], [x["åben_t"][k] for x in after if k in x.get("åben_t", {})]
        rum[k] = {"rel_før": _med(rb), "rel_efter": _med(ra), "åben_før": _med(ob), "åben_efter": _med(oa)}
    fb = typical_flows([f for f in flows if ts - days * 86400 <= f["ts"] < ts], ts - days * 86400)
    fa = typical_flows([f for f in flows if ts <= f["ts"] < ts + days * 86400], ts)
    flow = {k: {"før": (fb.get(k) or {}).get("flow"), "efter": (fa.get(k) or {}).get("flow"),
                "timer_før": (fb.get(k) or {}).get("timer", 0), "timer_efter": (fa.get(k) or {}).get("timer", 0)}
            for k in sorted(set(fb) | set(fa))}
    return {"nætter_før": len(before), "nætter_efter": len(after), "rum": rum, "flow": flow}

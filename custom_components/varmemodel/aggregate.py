"""Time-for-time opsummering af tilstandsændringer (ren Python).

Bruges både til at fylde opsamleren op fra historikken ved første opstart og
til den løbende opsamling. Tider er unix-sekunder; timer starter på hele
UTC-timer (Danmark ligger på hele timer, så det passer også lokalt).
"""

from __future__ import annotations

from bisect import bisect_right

HOUR = 3600


def hour_start(ts: float) -> int:
    return int(ts // HOUR * HOUR)


def on_minutes(changes: list[tuple[float, bool]], start: float, end: float) -> dict[int, tuple[float, int]]:
    """Minutter tændt og antal starter pr. time for en on/off-serie.

    ``changes`` er (tid, tændt) sorteret efter tid; tilstanden før første
    ændring regnes som slukket, medmindre første punkt ligger før ``start``.
    """
    out: dict[int, list[float]] = {}
    for h in range(hour_start(start), int(end), HOUR):
        out[h] = [0.0, 0]
    state = False
    t_prev = start
    for t, on in sorted(changes):
        if t <= start:
            state = on
            continue
        if t >= end:
            break
        if state:
            _add_on(out, t_prev, t)
        if on and not state:
            h = hour_start(t)
            if h in out:
                out[h][1] += 1
        state, t_prev = on, t
    if state:
        _add_on(out, t_prev, end)
    return {h: (round(v[0] / 60, 2), int(v[1])) for h, v in out.items()}


def _add_on(out: dict[int, list[float]], a: float, b: float) -> None:
    t = a
    while t < b:
        h = hour_start(t)
        nxt = min(b, h + HOUR)
        if h in out:
            out[h][0] += nxt - t
        t = nxt


def step_mean(changes: list[tuple[float, float | None]], start: float, end: float, min_share: float = 0.5) -> dict[int, float]:
    """Tidsvægtet middel pr. time for en trinvis værdi (fx et setpunkt). Timer, hvor værdien er kendt i mindre end
    ``min_share`` af timen, udelades."""
    acc: dict[int, list[float]] = {}
    val: float | None = None
    t_prev = start
    pts = sorted(changes)
    for t, v in pts:
        if t <= start:
            val = v
            continue
        if t >= end:
            break
        _add_val(acc, t_prev, t, val)
        val, t_prev = v, t
    _add_val(acc, t_prev, end, val)
    return {h: round(s / w, 3) for h, (s, w) in acc.items() if w > 0 and w >= HOUR * min_share}


def _add_val(acc: dict[int, list[float]], a: float, b: float, v: float | None) -> None:
    if v is None:
        return
    t = a
    while t < b:
        h = hour_start(t)
        nxt = min(b, h + HOUR)
        s = acc.setdefault(h, [0.0, 0.0])
        s[0] += v * (nxt - t)
        s[1] += nxt - t
        t = nxt


def intervals(changes: list[tuple[float, bool]], end: float) -> list[tuple[float, float]]:
    """Perioder hvor en on/off-serie var tændt."""
    out: list[tuple[float, float]] = []
    cur: float | None = None
    for t, on in sorted(changes):
        if on and cur is None:
            cur = t
        elif not on and cur is not None:
            out.append((cur, t))
            cur = None
    if cur is not None:
        out.append((cur, end))
    return out


def intersect(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Fællesmængde af to lister med perioder."""
    out = []
    for x, y in a:
        for p, q in b:
            lo, hi = max(x, p), min(y, q)
            if hi > lo:
                out.append((lo, hi))
    return sorted(out)


def minutes_per_hour(iv: list[tuple[float, float]], start: float, end: float) -> dict[int, float]:
    """Minutter pr. time dækket af perioderne."""
    out: dict[int, float] = {h: 0.0 for h in range(hour_start(start), int(end), HOUR)}
    for a, b in iv:
        _acc = {}
        t = max(a, start)
        while t < min(b, end):
            h = hour_start(t)
            nxt = min(min(b, end), h + HOUR)
            if h in out:
                out[h] += (nxt - t) / 60
            t = nxt
    return {h: round(v, 2) for h, v in out.items()}


def _step_at(series: tuple[list[float], list[float | None]], t: float) -> float | None:
    """Trinseriens værdi i t (den seneste værdi på eller før t)."""
    i = bisect_right(series[0], t) - 1
    return series[1][i] if i >= 0 else None


def _inside(iv: list[tuple[float, float]], starts: list[float], t: float) -> bool:
    i = bisect_right(starts, t) - 1
    return i >= 0 and iv[i][0] <= t < iv[i][1]


def bridge(points: list[tuple[float, float | None]], max_gap: float = 600.0) -> list[tuple[float, float | None]]:
    """En trinserie, hvor korte udfald er broet (0.75.0): mangler føleren i højst ``max_gap`` sekunder, gælder den
    seneste måling, til den næste kommer. Varer udfaldet længere – eller er der ingen måling før – står det som ukendt."""
    pts = sorted(points, key=lambda p: p[0])
    out: list[tuple[float, float | None]] = []
    i = 0
    while i < len(pts):
        t, v = pts[i]
        if v is not None:
            out.append((t, v))
            i += 1
            continue
        j = i
        while j < len(pts) and pts[j][1] is None:
            j += 1
        if not (out and out[-1][1] is not None and j < len(pts) and pts[j][0] - t <= max_gap):
            out.append((t, None))
        i = j
    return out


def heat_by_slot(flow: list[tuple[float, float | None]], hot: list[tuple[float, float | None]], cold: list[tuple[float, float | None]],
                 start: float, end: float, slot: int = 300, kj: float = 4.186, min_lpm: float = 5.0) -> dict[int, float | None]:
    """Varme pr. ``slot`` sekunder (kWh) = flow (L/min) ÷ 60 × ``kj`` × (varm − kold), lagt sammen minut for minut (venstre
    sum) – uanset om kompressoren kører, så efterløbet efter et stop også står der (0.75.0). Et minut med flow under
    ``min_lpm`` tæller 0 (pumpen står). Mangler en af de tre målinger i et minut, er hele portionen ukendt (None)."""
    def ser(x: list[tuple[float, float | None]]) -> tuple[list[float], list[float | None]]:
        x = sorted(x, key=lambda p: p[0])
        return [p[0] for p in x], [p[1] for p in x]

    fs, hs, cs = ser(flow), ser(hot), ser(cold)
    out: dict[int, float | None] = {}
    t = float(int(start) // slot * slot)
    while t + slot <= end:
        q: float | None = 0.0
        for m in range(0, slot, 60):
            f, a, b = _step_at(fs, t + m), _step_at(hs, t + m), _step_at(cs, t + m)
            if f is None or a is None or b is None:
                q = None
                break
            if f >= min_lpm:
                q += f / 60.0 * kj * (a - b) * min(60, slot - m) / 3600.0
        out[int(t)] = None if q is None else round(q, 5)
        t += slot
    return out


def meter_heat_by_slot(vol: list[tuple[float, float | None]], dt: list[tuple[float, float | None]], start: float, end: float,
                       slot: int = 300, kj: float = 4.186, fresh: float = 900.0) -> dict[int, float | None]:
    """En energimålers varme pr. ``slot`` sekunder (kWh) af dens egne tællere (0.76.0): litrene mellem to telegrammer × ΔT
    (snit af de to) × ``kj``, fordelt jævnt over tiden imellem – samme regnestykke som den løbende optælling. ``vol``:
    volumentælleren i liter som (tid, stand), ``dt``: målerens ΔT i K som (tid, værdi). Et ophold længere end ``fresh``
    mellem to telegrammer er ukendt tid; en portion er kun kendt, når hele den er dækket af telegrammer."""
    v = sorted((t, x) for t, x in vol if x is not None)
    d = sorted((t, x) for t, x in dt if x is not None)
    ds = ([t for t, _ in d], [x for _, x in d])
    heat: dict[int, float] = {}
    cover: dict[int, float] = {}
    for (t0, v0), (t1, v1) in zip(v, v[1:]):
        if not 0 < t1 - t0 <= fresh or not 0.0 <= v1 - v0 < 5000.0:
            continue
        dd = [x for x in (_step_at(ds, t0 + 1), _step_at(ds, t1 + 1)) if x is not None]  # +1 s: samme telegram, to entiteter
        if not dd:
            continue
        q = (v1 - v0) * kj * max(0.0, sum(dd) / len(dd)) / 3600.0
        a = t0
        while a < t1:
            k = int(a // slot * slot)
            b = min(t1, k + slot)
            heat[k] = heat.get(k, 0.0) + q * (b - a) / (t1 - t0)
            cover[k] = cover.get(k, 0.0) + (b - a)
            a = b
    out: dict[int, float | None] = {}
    t = int(start) // slot * slot
    while t + slot <= end:
        out[t] = round(heat[t], 5) if cover.get(t, 0.0) >= slot - 1 else None
        t += slot
    return out


def heat_by_hour(flow: list[tuple[float, float | None]], hot: list[tuple[float, float | None]], cold: list[tuple[float, float | None]],
                 producing: list[tuple[float, float]], skip: list[tuple[float, float]], start: float, end: float,
                 kj: float = 4.186, min_lpm: float = 5.0) -> dict[int, dict[str, float]]:
    """Varme time for time (kWh) = flow (L/min) ÷ 60 × ``kj`` × (varm − kold), lagt sammen minut for minut (venstre sum),
    kun i perioderne ``producing`` (kompressoren kører eller afrimer) og uden for ``skip`` (varmt vand) – samme regnestykke
    som COP-sammenligningen (0.62.0). Et minut med flow under ``min_lpm`` tæller 0 (pumpen står). Giver pr. time:
    ``q`` (kWh varme), ``min`` (minutter med data) og ``prod`` (minutter, der skulle regnes)."""
    def ser(x: list[tuple[float, float | None]]) -> tuple[list[float], list[float | None]]:
        x = sorted(x, key=lambda p: p[0])
        return [p[0] for p in x], [p[1] for p in x]

    fs, hs, cs = ser(flow), ser(hot), ser(cold)
    prod = sorted(producing)
    merged: list[tuple[float, float]] = []
    for a, b in prod:  # overlappende perioder (kompressor og afrimning) lægges sammen
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    ps = [a for a, _ in merged]
    sk = sorted(skip)
    ss = [a for a, _ in sk]
    out: dict[int, dict[str, float]] = {}
    t = float(int(start) // 60 * 60)
    while t < end:
        h = hour_start(t)
        r = out.setdefault(h, {"q": 0.0, "min": 0.0, "prod": 0.0})
        if _inside(merged, ps, t) and not _inside(sk, ss, t):
            r["prod"] += 1
            f, a, b = _step_at(fs, t), _step_at(hs, t), _step_at(cs, t)
            if f is not None and a is not None and b is not None:
                r["min"] += 1
                if f >= min_lpm:
                    r["q"] += f / 60.0 * kj * (a - b) / 60.0
        t += 60
    return {h: {"q": round(v["q"], 4), "min": v["min"], "prod": v["prod"]} for h, v in out.items()}

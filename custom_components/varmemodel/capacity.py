"""Kildens evne (0.100.0): det el, en luft-luft-varmepumpe bruger på en hel time, den kører – lært af dens egne timer.

Enheden er en termostat: er luften ved den varm nok, skruer den selv ned, uanset hvilket trin stigen beder om. Stigens »watt
pr. trin« siger derfor ikke, hvad den kan give i en bestemt time. Bestiller planen efter dem, lover den rummene varme, der
ikke kommer – og regner prisen for højt. Det, enheden bruger i hele driftstimer, følger udetemperaturen (det, rummene ved den
taber), og det er det, planen må regne med.

Om den kan mere, afgør målingerne: i de timer, planen bad om klart mere – kom der mere? Så er det planens højeste. Kom der
ikke, er timen on eller off. Er der aldrig bedt om mere ved den udetemperatur, vides det ikke, og stigens tal gælder, til det
er prøvet.

Rene funktioner uden Home Assistant. En række er ``[timens start, udetemperatur, kWh el, bestilt kWh el eller None]``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

FULL_MIN = 58.0  # minutter: en hel driftstime
BEFORE_MIN = 30.0  # … og timen før kørte den også mindst så længe (den første time efter en start er en opvarmning)
EL_MIN = 0.05  # kWh el: under det kørte varmepumpen ikke, selv om den stod på varme
WINDOWS = (2.0, 3.0, 5.0)  # °C omkring timens udetemperatur – det smalleste vindue med timer nok bruges
MIN_N, LAST_N = 8, 24  # så mange timer skal der til – og kun de seneste bruges, så en ændret indstilling slår igennem
MORE, MORE_N = 1.25, 3  # »bad om mere«: så meget over det typiske, i mindst så mange timer
GOT = 1.1  # »fik mere«: så meget over det typiske – ellers er det støj, og timen er on eller off
KEEP = 600  # rækker, der gemmes


def full_hours(on: Mapping[int, float], el: Mapping[int, float], out: Mapping[int, float],
               asked: Mapping[int, float] | None = None) -> list[list[Any]]:
    """De hele driftstimer med måling: ``on`` minutter pr. time, ``el`` kWh, ``out`` udetemperatur og ``asked`` bestilt kWh."""
    return [[ts, round(float(out[ts]), 1), round(float(el[ts]), 3), (asked or {}).get(ts)] for ts in sorted(on)
            if on[ts] >= FULL_MIN and (on.get(ts - 3600) or 0.0) >= BEFORE_MIN and el.get(ts) is not None and out.get(ts) is not None
            and el[ts] > EL_MIN][-KEEP:]


def merge(old: Iterable[Any], new: Iterable[Any]) -> list[list[Any]]:
    """De gemte rækker med de nye lagt til. Et kendt »bestilt« beholdes: lageret har kun bestillingerne i 14 døgn."""
    rows = {int(x[0]): list(x) for x in old if isinstance(x, (list, tuple)) and len(x) == 4}
    for x in new:
        had = rows.get(int(x[0]))
        rows[int(x[0])] = [*x[:3], x[3] if x[3] is not None else had[3] if had else None]
    return [rows[k] for k in sorted(rows)][-KEEP:]


def band(rows: Iterable[Any], t_out: float) -> tuple[float, float | None] | None:
    """(typisk, højeste) kWh el i en time ved udetemperaturen. Højeste er None, når der aldrig er bedt om mere dér; det hele er
    None, når der er set for få timer i nærheden af den."""
    rows = sorted(rows, key=lambda x: x[0])
    mean = lambda v: sum(v) / len(v)  # noqa: E731
    for w in WINDOWS:
        near = [x for x in rows if abs(float(x[1]) - t_out) <= w][-LAST_N:]
        if len(near) < MIN_N:
            continue
        typ = mean([float(x[2]) for x in near])
        more = [float(x[2]) for x in near if x[3] is not None and float(x[3]) > MORE * typ]
        rest = [float(x[2]) for x in near if x[3] is None or float(x[3]) <= MORE * typ]
        low = mean(rest) if len(rest) >= MORE_N else typ
        if len(more) < MORE_N:
            return round(low, 3), None
        high = mean(more)
        return (round(low, 3), round(high, 3)) if high >= GOT * low else (round(typ, 3), round(typ, 3))
    return None


def bands(rows: Iterable[Any], outs: Iterable[float], fallback: tuple[float, float]) -> list[tuple[float, float]] | None:
    """Evnen for hver af planens timer; ``fallback`` (stigens tal) dér, hvor intet er lært. None, når intet er lært."""
    rows, seen = list(rows), {}
    out: list[tuple[float, float]] = []
    for u in outs:
        k = round(float(u) * 2) / 2
        if k not in seen:
            seen[k] = band(rows, k)
        b = seen[k]
        out.append(fallback if b is None else (b[0], max(b[0], fallback[1] if b[1] is None else b[1])))
    return out if any(seen.values()) else None

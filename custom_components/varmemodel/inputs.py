"""Læsning af priser, blokerede timer og vejrudsigt fra entiteter (ren Python, kan testes)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from .planner import PlanHour

TIME_KEYS = ("start", "t", "time", "hour", "datetime", "start_time")
VALUE_KEYS = ("el", "value", "price", "total", "price_kwh", "kr")
LIST_ATTRS = ("timer", "prices", "forecast", "data", "raw_today", "raw_tomorrow", "today", "tomorrow")


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def parse_time(v: Any, parse_local: Callable[[str], datetime | None]) -> int | None:
    """Unix-sekunder for et tidspunkt: datetime, ISO-tekst eller 'YYYY-MM-DDTHH' (lokal tid)."""
    if isinstance(v, datetime):
        return int(v.timestamp())
    if isinstance(v, (int, float)):
        return int(v / 1000 if v > 1e11 else v)
    if isinstance(v, str):
        s = v.strip()
        if len(s) == 13 and s[10] == "T":
            s += ":00"
        d = parse_local(s)
        return int(d.timestamp()) if d else None
    return None


def _price_items(attrs: dict[str, Any], attr: str | None, parse_local: Callable[[str], datetime | None]) -> list[tuple[int, float]]:
    """Prislistens rækker som (unix-sekunder, pris). Finder selv listen og nøglerne."""
    lists: list[Any] = []
    if attr:
        lists = [attrs.get(attr)]
    else:
        lists = [attrs.get(k) for k in LIST_ATTRS if isinstance(attrs.get(k), list)]
    out: list[tuple[int, float]] = []
    for lst in lists:
        for item in lst or []:
            if not isinstance(item, dict):
                continue
            tk = next((k for k in TIME_KEYS if k in item), None)
            vk = next((k for k in VALUE_KEYS if k in item and _num(item[k]) is not None), None)
            if tk is None or vk is None:
                continue
            ts = parse_time(item[tk], parse_local)
            if ts is None:
                continue
            out.append((ts, _num(item[vk])))
    return out


def hourly_prices(attrs: dict[str, Any], attr: str | None, parse_local: Callable[[str], datetime | None]) -> dict[int, float]:
    """Pris pr. hel time (snit af kvartersværdier). Finder selv listen og nøglerne."""
    acc: dict[int, list[float]] = {}
    for ts, v in _price_items(attrs, attr, parse_local):
        acc.setdefault(ts // 3600 * 3600, []).append(v)
    return {h: sum(v) / len(v) for h, v in acc.items()}


def price_deviation(fresh: dict[int, float], ref: dict[int, float], min_common: int = 4, tol: float = 0.03) -> float | None:
    """Afviger den friske prisliste fra den kendte på de timer, begge har?

    Kendte timers pris ændrer sig ikke: priserne er fastlagt dagen før. Gør de det alligevel – fx fordi priskilden lige
    efter en genstart giver priser uden tariffer – er listen ikke til at stole på endnu. Giver medianen af den relative
    afvigelse (0,25 = 25 %), når den er over ``tol``; ellers None (også når der er færre end ``min_common`` fælles timer)."""
    common = [k for k in fresh if k in ref]
    if len(common) < min_common:
        return None
    devs = sorted(abs(fresh[k] - ref[k]) / max(0.05, abs(ref[k])) for k in common)
    med = devs[len(devs) // 2]
    return med if med > tol else None


def quarter_prices(attrs: dict[str, Any], attr: str | None, parse_local: Callable[[str], datetime | None]) -> dict[int, float]:
    """Pris pr. kvarter, når prislisten har kvartersværdier (flere rækker i samme time) – ellers tom."""
    acc: dict[int, list[float]] = {}
    for ts, v in _price_items(attrs, attr, parse_local):
        acc.setdefault(ts // 900 * 900, []).append(v)
    if len({q // 3600 for q in acc}) == len(acc):
        return {}  # højst én række pr. time: timepriser
    return {q: sum(v) / len(v) for q, v in acc.items()}


def blocked_hours(state: str, attrs: dict[str, Any], codes: list[str], parse_local: Callable[[str], datetime | None]) -> dict[int, bool]:
    """Blokerede timer fra en tidsplan-entitet.

    To formater: tilstanden 'TIMEINDEKS|koder' (timer siden 1970 i UTC, én kode pr.
    time, fx 'ggyrr…'), eller en attributliste med tid og værdi (værdien i ``codes``
    = blokeret)."""
    out: dict[int, bool] = {}
    if "|" in (state or ""):
        a, c = state.split("|", 1)
        try:
            start = int(a)
        except ValueError:
            start = None
        if start is not None:
            for i, ch in enumerate(c):
                out[(start + i) * 3600] = ch in codes
            return out
    for k in LIST_ATTRS:
        lst = attrs.get(k)
        if not isinstance(lst, list):
            continue
        for item in lst:
            if not isinstance(item, dict):
                continue
            tk = next((x for x in TIME_KEYS if x in item), None)
            vk = next((x for x in ("zone", "state", "value", "blocked") if x in item), None)
            if tk is None or vk is None:
                continue
            ts = parse_time(item[tk], parse_local)
            if ts is not None:
                out[ts // 3600 * 3600] = str(item[vk]) in codes or item[vk] is True
    return out


def hourly_forecast(items: list[dict[str, Any]], parse_local: Callable[[str], datetime | None]) -> dict[int, float]:
    """Udetemperatur pr. time fra weather.get_forecasts (type hourly)."""
    out: dict[int, float] = {}
    for f in items or []:
        ts = parse_time(f.get("datetime"), parse_local)
        t = _num(f.get("temperature"))
        if ts is not None and t is not None:
            out[ts // 3600 * 3600] = t
    return out


_SPEED = {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "kn": 1 / 1.944, "kt": 1 / 1.944, "ft/s": 0.3048}


def to_ms(v: float | None, unit: str | None) -> float | None:
    """Vindhastighed i m/s fra vejr-entitetens enhed (km/h, m/s, mph, kn, ft/s, Beaufort). Ukendt enhed: None."""
    if v is None:
        return None
    u = str(unit or "km/h").strip()
    if u.lower() == "beaufort":
        return 0.836 * max(v, 0.0) ** 1.5
    f = _SPEED.get(u.lower())
    return v * f if f is not None else None


def hourly_wind(items: list[dict[str, Any]], parse_local: Callable[[str], datetime | None], unit: str | None) -> dict[int, float]:
    """Vind (m/s) pr. time fra weather.get_forecasts (type hourly) i vejr-entitetens enhed."""
    out: dict[int, float] = {}
    for f in items or []:
        ts = parse_time(f.get("datetime"), parse_local)
        v = to_ms(_num(f.get("wind_speed")), unit)
        if ts is not None and v is not None and v >= 0:
            out[ts // 3600 * 3600] = round(v, 2)
    return out


def hourly_sun(items: list[dict[str, Any]], parse_local: Callable[[str], datetime | None]) -> dict[int, float]:
    """Sol pr. time fra weather.get_forecasts (type hourly), som kalibreringen regner den: 1 − skydække/100 i dagslys
    (UV-indeks over 0), 0 om natten. En time uden skydække eller UV i udsigten er ukendt (mangler i resultatet)."""
    out: dict[int, float] = {}
    for f in items or []:
        ts = parse_time(f.get("datetime"), parse_local)
        cc, uv = _num(f.get("cloud_coverage")), _num(f.get("uv_index"))
        if ts is None or cc is None or uv is None:
            continue
        out[ts // 3600 * 3600] = round(max(0.0, min(1.0, 1 - cc / 100)), 3) if uv > 0 else 0.0
    return out


def wind_loss_factor(v: float | None, pct: float, mean: float, lo: float = 0.85, hi: float = 1.25) -> float:
    """Varmetabets faktor i en time med vinden ``v`` (m/s): (1 + w·v) ÷ (1 + w·middel), w = ``pct``/100 pr. m/s.

    Husets varmetab er lært ved kalibreringens gennemsnitlige vind (``mean``), så faktoren er 1 ved den vind, over 1 i
    blæst og under 1 i stille vejr – begrænset til [lo, hi]. Uden vind i udsigten: 1."""
    if v is None:
        return 1.0
    w = pct / 100
    return max(lo, min(hi, (1 + w * v) / (1 + w * mean)))


EST_HORIZON_H = 24  # timer frem, planen mindst ser – manglende priser anslås med samme time dagen før (0.47.0)


def build_hours(h0: int, prices: dict[int, float], forecast: dict[int, float], blocks: dict[int, bool], t_now: float | None,
                horizon: int, safety_hours: int = 24, est_hours: int = EST_HORIZON_H) -> tuple[list[PlanHour], bool]:
    """Planens timer fra nu (UTC-timer).

    Mangler prisen for én enkelt time (fx når uret stilles tilbage, og to lokale timer
    hedder det samme), bruges snittet af nabotimerne. Når priserne slutter (morgendagens kommer først ved middagstid),
    anslås resten op til ``est_hours`` timer frem med samme time et døgn før (eller to) – og blokeringen med den – så planen
    om formiddagen ser hen over midnat (0.47.0: 29/11 gav 25 af 33 planer kl. 08–12 ingen varme, fordi planen sluttede ved
    midnat, og behovet efter midnat ikke var med). Timerne er mærket ``est``. Mangler alle priser, laves en nødplan
    med flad pris, så rummene stadig holdes varme (anden værdi = True)."""
    t_def = t_now if t_now is not None else 5.0
    hours: list[PlanHour] = []
    for k in range(horizon):
        ts = h0 + k * 3600
        p = prices.get(ts)
        est = False
        b = blocks.get(ts)
        if p is None:
            prev = hours[-1].price if hours else prices.get(ts - 3600)
            nxt = prices.get(ts + 3600)
            if prev is not None and nxt is not None:
                p = (prev + nxt) / 2
            elif not hours and nxt is not None:
                p = nxt
            elif hours and k < est_hours and (src := next((ts - d * 86400 for d in (1, 2) if ts - d * 86400 in prices), None)) is not None:
                p, est = prices[src], True
                if b is None:
                    b = blocks.get(src)
            else:
                break
        hours.append(PlanHour(ts=ts, price=p, t_out=forecast.get(ts, t_def), blocked=bool(b), est=est))
    if hours:
        return hours, False
    return [PlanHour(ts=h0 + k * 3600, price=1.0, t_out=forecast.get(h0 + k * 3600, t_def), blocked=bool(blocks.get(h0 + k * 3600, False)))
            for k in range(safety_hours)], True

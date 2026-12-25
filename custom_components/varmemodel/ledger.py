"""Lageret (0.90.0): time for time det, der blev bestilt, leveret, målt og forudsagt – ét sted, uafhængigt af planlæggerne.

Første del af opdelingen i dele med hver sin opgave: lageret gemmer kun, måletavlen (``scoreboard``) regner kun, og ingen af
dem kender Home Assistant. Alt er rene funktioner på én ordbog, så det samme kan køres på gemte døgn.

Ordbogen: ``{"h": {timens start: {"s": {kilde: …}, "r": {rum: …}}}, "d": {dato: {"s": {kilde: …}, "sc": døgnets tal}},
"on": {kilde: tændt sidst set}}``.

Pr. kilde og time: ``p`` bestilt (kWh varme for en vandbåren kilde, kWh el for luft-luft), ``pe`` bestilt el, ``pr`` pris
(kr pr. kWh el), ``b`` blokeret, ``q`` leveret varme (uden varmt vand), ``m`` målt el, ``hz`` elpatronens el (den sidder
ikke på varmepumpens måler).
Pr. rum og time: ``n`` vægt (timer med måling), ``u`` gradtimer under gulvet, ``ut`` tid under gulvet, ``lo`` laveste afstand
til gulvet, ``f`` gulvet, ``b`` blokeret, ``d`` rummodellens fejl 6 timer frem (målt − ventet med den varme, der kom) og
``dp`` målt − det, planen ventede.
"""

from __future__ import annotations

from typing import Any

HOUR_KEEP_DAYS = 14  # timerne i detaljer
DAY_KEEP_DAYS = 400  # døgnets tal
SAMPLE_MIN_S = 300  # mindst så længe mellem to målinger af samme rum
SAMPLE_MAX_H = 0.5  # en måling tæller højst for så lang tid
SAMPLE_FIRST_H = 0.25  # timens første måling (planen lægges hvert kvarter)
BACKFILL_FORM = 2  # formen af et døgn regnet af statistikken (``bf``)


def new() -> dict[str, Any]:
    return {"h": {}, "d": {}, "on": {}}


def tidy(led: Any) -> dict[str, Any]:
    """Det gemte lager med alle dele på plads (tomt, hvis intet er gemt)."""
    led = led if isinstance(led, dict) else {}
    for k in ("h", "d", "on"):
        if not isinstance(led.get(k), dict):
            led[k] = {}
    for x in led["d"].values():
        # Døgn regnet af statistikken gemte før 0.97.0 rummets laveste temperatur, hvor lagerets egne gemmer afstanden til gulvet
        sc = x.get("sc") if isinstance(x, dict) else None
        if sc and sc.get("bf") is True:
            for r in (sc.get("rum") or {}).values():
                if r.get("lo") is not None and r.get("gulv") is not None:
                    r["lo"] = round(float(r["lo"]) - float(r["gulv"]), 2)
            sc["bf"] = BACKFILL_FORM
    return led


def _hour(led: dict[str, Any], ts: float) -> dict[str, Any]:
    h = led["h"].setdefault(str(int(ts)), {})
    h.setdefault("s", {})
    h.setdefault("r", {})
    return h


def note_order(led: dict[str, Any], ts: int, sid: str, p: float | None, pe: float | None, price: float | None, blocked: bool) -> None:
    """Timens bestilling for en kilde – den første plan i timen gælder (det, der var lovet ved timens start)."""
    x = _hour(led, ts)["s"].setdefault(sid, {})
    if "p" in x or p is None:
        return
    x.update(p=round(float(p), 3), pe=round(float(pe), 3) if pe is not None else None,
             pr=round(float(price), 4) if price is not None else None, b=bool(blocked))


def note_delivered(led: dict[str, Any], ts: int, sid: str, q: float | None, el: float | None, heater: float | None = None) -> None:
    """Det målte for en time, der allerede har en bestilling (timer uden lægges ikke til)."""
    x = ((led["h"].get(str(int(ts))) or {}).get("s") or {}).get(sid)
    if x is None:
        return
    if q is not None:
        x["q"] = round(max(float(q), 0.0), 3)
    if el is not None:
        x["m"] = round(max(float(el), 0.0), 3)
    if heater is not None:
        x["hz"] = round(max(float(heater), 0.0), 3)


def note_room(led: dict[str, Any], now: float, name: str, t: float, floor: float | None, blocked: bool) -> None:
    """En måling af et rum mod sit gulv, vægtet med tiden siden den forrige (så ekstra planrunder ikke tæller dobbelt)."""
    h0 = int(now // 3600 * 3600)
    r = _hour(led, h0)["r"].setdefault(name, {"n": 0.0, "u": 0.0, "ut": 0.0, "ts": 0})
    last = float(r.get("ts") or 0)
    if now - last < SAMPLE_MIN_S:
        return
    w = min((now - last) / 3600, SAMPLE_MAX_H) if last >= h0 else SAMPLE_FIRST_H
    r["ts"] = round(now)
    r["n"] = round(float(r["n"]) + w, 4)
    r["b"] = bool(blocked)
    if floor is None:
        return
    gap = t - floor
    r["f"] = round(float(floor), 2)
    r["lo"] = round(gap if r.get("lo") is None else min(float(r["lo"]), gap), 2)
    if gap < 0:
        r["u"] = round(float(r["u"]) - gap * w, 4)
        r["ut"] = round(float(r["ut"]) + w, 4)


def note_out(led: dict[str, Any], ts: int, t_out: float | None) -> None:
    """Timens udetemperatur (til graddagene) – kun for timer, lageret allerede har."""
    h = led["h"].get(str(int(ts)))
    if h is not None and t_out is not None:
        h["o"] = round(float(t_out), 2)


def note_check(led: dict[str, Any], ts: int, name: str, dev: float | None, dev_plan: float | None) -> None:
    """Forudsagt mod målt for et rum, 6 timer frem (én gang i timen)."""
    r = ((led["h"].get(str(int(ts))) or {}).get("r") or {}).get(name)
    if r is None or "d" in r:
        return
    if dev is not None:
        r["d"] = round(float(dev), 2)
    if dev_plan is not None:
        r["dp"] = round(float(dev_plan), 2)


def note_day(led: dict[str, Any], day: str, sid: str, starts: int | None = None, writes: int | None = None, own: int | None = None) -> None:
    """Døgnets tællere for en kilde: det højeste, der er set (tællerne nulstilles ved midnat)."""
    x = led["d"].setdefault(day, {}).setdefault("s", {}).setdefault(sid, {})
    if starts is not None:
        x["st"] = max(int(x.get("st") or 0), int(starts))
    if writes is not None:
        x["w"] = max(int(x.get("w") or 0), int(writes))
    if own is not None:  # varmepumpens egne stop (den stopper og starter selv, mens Varmemodel har den tændt)
        x["eg"] = max(int(x.get("eg") or 0), int(own))


def note_on(led: dict[str, Any], day: str, sid: str, on: bool) -> None:
    """En kilde uden egen starttæller: en start er et skift fra off til on mellem to runder."""
    was = led["on"].get(sid)
    led["on"][sid] = bool(on)
    if on and was is False:
        x = led["d"].setdefault(day, {}).setdefault("s", {}).setdefault(sid, {})
        x["st"] = int(x.get("st") or 0) + 1
    else:
        led["d"].setdefault(day, {}).setdefault("s", {}).setdefault(sid, {}).setdefault("st", 0)


def prune(led: dict[str, Any], now: float) -> None:
    """Timerne holdes i ``HOUR_KEEP_DAYS`` døgn, døgnets tal i ``DAY_KEEP_DAYS``."""
    cut = now - HOUR_KEEP_DAYS * 86400
    for k in [k for k in led["h"] if int(k) < cut]:
        del led["h"][k]
    for d in sorted(led["d"])[:-DAY_KEEP_DAYS]:
        del led["d"][d]

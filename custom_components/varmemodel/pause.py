"""Pausen (0.100.3): hvorfor planen er off lige nu.

Planens begrundelse forklarer hele døgnet. Den, der ser »off« i en grøn time, spørger om noget mindre: hvorfor ikke nu? Svaret
er, at den næste kørsel er billigere, eller at rummene er varme nok så længe – og om de holder gulvet, til varmen har virket.
Der siges kun det, planens egne tal kan bære; kan de ikke bære noget, siges der ikke noget.

Ren funktion uden Home Assistant. Den læser den færdige plan og ændrer intet i den.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

UNDER = 0.05  # °C: mindre end det, en føler kan vise, er ikke under gulvet


def _heat_per_el(h: Mapping[str, Any]) -> float:
    """Varmen pr. kWh el i timen – COP, når kilden måles på varme, ellers udetemperaturens faktor. Til at holde to timer op mod hinanden."""
    return float(h.get("cop") or h.get("cop_ref") or h.get("ude_faktor") or 1.0)


def why_off(hours: Sequence[Mapping[str, Any]], ts: int, rooms: Mapping[str, Sequence[float]],
            floors: Mapping[str, float]) -> dict[str, Any] | None:
    """Hvorfor planen er off i timen ``ts``. ``rooms``: rummenes forudsigelse time for time, ``floors``: de samme rums gulv.

    - ``pris``: det, den næste kørsel betaler pr. kWh el i snit – kun når både strømmen og varmen er billigere dér end nu.
      ``anslået``: kørslen ligger i timer, hvis pris ikke er kendt endnu
    - ``holder``: alle rum holder gulvet fra nu, og til kørslen er slut. Ellers ``rum`` og ``temp``: det, der kommer længst under

    None: planen varmer, timen er blokeret, eller tallene kan ikke bære et svar."""
    i = next((k for k, h in enumerate(hours) if h["ts"] == ts), None)
    if i is None or hours[i]["heat_kw"] > 0 or hours[i]["blocked"]:
        return None
    a = next((k for k in range(i + 1, len(hours)) if hours[k]["heat_kw"] > 0), None)
    b = len(hours) if a is None else next((k for k in range(a, len(hours)) if hours[k]["heat_kw"] <= 0), len(hours))
    out: dict[str, Any] = {}
    if a is not None:
        now, run = hours[i], hours[a:b]
        el = [h["heat_kw"] / (h.get("cop") or 1.0) for h in run]  # luft-luft: planens tal er el i forvejen
        kr = sum(e * h["price"] for e, h in zip(el, run))
        price = kr / sum(el)
        if price < now["price"] and kr / sum(e * _heat_per_el(h) for e, h in zip(el, run)) < now["price"] / _heat_per_el(now):
            out["pris"] = round(price, 3)
            if any(h.get("est") for h in run):
                out["anslået"] = True
    low = min(((t - floors[r], r, t) for r in floors for t in (rooms.get(r) or [])[i:b]), default=None)
    if low is not None:
        out["holder"] = low[0] >= -UNDER
        if not out["holder"]:
            out |= {"rum": low[1], "temp": round(low[2], 1)}
    return out or None

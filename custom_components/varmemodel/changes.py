"""Ændringsloggen (0.99.0): hvad blev ændret, hvornår, og fra hvad til hvad – så produktet selv kan vise, hvad en ændring gav.

Tiltag i huset står i kalenderen; her står det, der ellers ikke efterlader spor: en ændret indstilling og en ny udgave.
Rene funktioner på én liste: ``{"t": tid, "art": "indstilling" | "udgave", "hvad": navn, "fra": …, "til": …, "kilde": navn | None}``
(uden kilde gælder ændringen hele huset).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

MERGE_S = 600  # skift af det samme så tæt på hinanden er én ændring (brugeren prøver sig frem)
KEEP_DAYS = 400  # som måletavlens døgn
WORDS = {"economy": "økonomi", "balance": "balance", "comfort": "komfort", True: "on", False: "off", None: "standard", "": "–"}


def note(log: list[dict[str, Any]], now: float, art: str, hvad: str, fra: Any, til: Any, kilde: str | None = None) -> None:
    """Én linje pr. ændring. Skift inden for ``MERGE_S`` samles (første »fra«, sidste »til«); frem og tilbage går ud."""
    if fra == til:
        return
    for i in range(len(log) - 1, -1, -1):
        x = log[i]
        if now - x["t"] > MERGE_S:
            break
        if (x["art"], x["hvad"], x.get("kilde")) == (art, hvad, kilde):
            x.update(til=til, t=round(now))
            if x["fra"] == til:
                log.pop(i)
            return
    log.append({"t": round(now), "art": art, "hvad": hvad, "fra": fra, "til": til, "kilde": kilde})
    while log and log[0]["t"] < now - KEEP_DAYS * 86400:
        log.pop(0)


def group(log: list[dict[str, Any]], day_of: Callable[[float], str], sources: list[str]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Ændringerne pr. dato og varmekilde, ældste først – det, før/efter kan måles på. Husets ændringer gælder alle kilder."""
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for x in log:
        for s in [x["kilde"]] if x.get("kilde") else sources:
            out.setdefault((day_of(x["t"]), s), []).append(x)
    return dict(sorted(out.items()))


def net(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flere skift af det samme som ét: fra det første til det sidste. Er det stillet tilbage, er der ingen ændring."""
    out: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    for x in rows:
        k = (x["art"], x["hvad"], x.get("kilde"))
        out[k] = {**out[k], "til": x["til"], "t": x["t"]} if k in out else dict(x)
    return [x for x in out.values() if x["fra"] != x["til"]]


def text(rows: list[dict[str, Any]]) -> list[str]:
    """Ændringerne i ord: »Højeste setpunkt 22,0 → 21,5«."""
    def v(x: Any, art: str) -> str:
        if isinstance(x, (bool, type(None))) or (isinstance(x, str) and x in WORDS):
            return WORDS[x]
        s = str(x)
        return s.replace(".", ",") if art == "indstilling" and s.replace(".", "", 1).replace("-", "", 1).isdigit() else s

    return [f"{x['hvad']} {v(x['fra'], x['art'])} → {v(x['til'], x['art'])}" for x in rows]

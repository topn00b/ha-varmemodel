"""Måletavlen (0.90.0): døgnets fem tal, regnet af lageret (``ledger``) – ren regning, ingen styring.

1. Kroner og fanget pris-timing pr. varmekilde · 2. gradtimer under gulvet pr. rum (frie og blokerede timer hver for sig) ·
3. bestilt mod leveret pr. varmekilde · 4. forudsagt mod målt pr. rum (6 timer frem) · 5. starter og skrivninger.

»Fanget« er den del af afstanden fra døgnets gennemsnitspris til det billigst mulige, der er hentet. Det billigst mulige
er døgnets eget timeforbrug lagt om, så den største time ligger i den billigste time, den næststørste i den næstbilligste
og så videre: 100 % = bedre kunne de samme timer ikke ligge, 0 % = som jævnt over døgnet. Aldrig over 100 %.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

MIN_HOURS = 20  # et døgn tæller, når så mange timer har pris og målt el
MIN_EL = 0.2  # kWh el – under det giver pris pr. kWh ingen mening
GD_BASE = 17.0  # graddage: så mange °C under denne udetemperatur, i snit over døgnet
MIN_SPREAD = 0.01  # kr – døgnets snit minus de billigste timer; under det er der intet at fange


def capture(rows: list[tuple[float, float]]) -> dict[str, float] | None:
    """Døgnets el og pris-timing af (kWh el, kr pr. kWh el) pr. time: el, kr, og hvad samme el havde kostet til døgnets
    gennemsnitspris og lagt billigst muligt. None for et ufuldstændigt døgn."""
    if len(rows) < MIN_HOURS:
        return None
    el = sum(e for e, _ in rows)
    kr = sum(e * p for e, p in rows)
    avg = sum(p for _, p in rows) / len(rows)
    # 0.90.1: det billigst mulige med samme timeforbrug – største time i billigste time (før: snittet af lige så mange
    # billige timer, som kilden kørte i; det kunne slås, når de største timer lå i de allerbilligste, og gav over 100 %)
    best = sum(e * p for e, p in zip(sorted((e for e, _ in rows), reverse=True), sorted(p for _, p in rows)))
    return {"el": el, "kr": kr, "el_snit": el * avg, "el_billigst": best}


def _money(c: dict[str, float]) -> dict[str, Any]:
    el, kr = c["el"], c["kr"]
    out: dict[str, Any] = {"el_kwh": round(el, 2), "kr": round(kr, 2)}
    if el >= MIN_EL:
        spread = (c["el_snit"] - c["el_billigst"]) / el
        out.update(betalt=round(kr / el, 2), snit=round(c["el_snit"] / el, 2), billigst=round(c["el_billigst"] / el, 2),
                   fanget_pct=round(100 * (c["el_snit"] - kr) / (c["el_snit"] - c["el_billigst"])) if spread > MIN_SPREAD else None)
    return out


def _source_day(hours: list[dict[str, Any]], heat: bool) -> dict[str, Any]:
    """Én kildes døgn af dens timer i lageret (``heat``: bestillingen er varme, ellers el)."""
    c = capture([(float(x["m"]), float(x["pr"])) for x in hours if x.get("m") is not None and x.get("pr") is not None])
    got = "q" if heat else "m"
    both = [(float(x["p"]), float(x[got])) for x in hours if x.get("p") is not None and x.get(got) is not None]
    # 0.97.0: elpatronens el for sig – den sidder ikke på varmepumpens måler
    hz = [(float(x["hz"]), float(x.get("pr") or 0.0)) for x in hours if x.get("hz") is not None]
    return {"c": c, "bestilt": sum(p for p, _ in both), "leveret": sum(g for _, g in both), "timer": len(both),
            "elpatron": {"el": sum(e for e, _ in hz), "kr": sum(e * p for e, p in hz), "døgn": 1} if hz else None}


def _room_day(hours: list[dict[str, Any]]) -> dict[str, Any]:
    """Ét rums døgn af dets timer i lageret (hver time vejer én time, uanset hvor mange målinger den fik)."""
    out: dict[str, Any] = {"timer": 0, "gt_fri": 0.0, "gt_rød": 0.0, "t_fri": 0.0, "t_rød": 0.0, "lo": None, "gulv": None, "fejl": 0.0, "n6": 0}
    for r in hours:
        n = float(r.get("n") or 0)
        if n <= 0 or r.get("f") is None:
            continue
        out["timer"] += 1
        k = "rød" if r.get("b") else "fri"
        out[f"gt_{k}"] += float(r.get("u") or 0) / n
        out[f"t_{k}"] += float(r.get("ut") or 0) / n
        out["gulv"] = r["f"]
        if r.get("lo") is not None:
            out["lo"] = r["lo"] if out["lo"] is None else min(out["lo"], r["lo"])
    for r in hours:
        if r.get("d") is not None:
            out["fejl"] += abs(float(r["d"]))
            out["n6"] += 1
    return out


def day_raw(led: dict[str, Any], day: str, day_of: Callable[[int], str], sources: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Døgnets rå summer (kan lægges sammen over flere døgn). ``sources``: kilde → {"name", "heat"}. None uden timer."""
    hrs = [h for k, h in led.get("h", {}).items() if day_of(int(k)) == day]
    if not hrs:
        return None
    cnt = (led.get("d", {}).get(day) or {}).get("s") or {}
    src: dict[str, Any] = {}
    for sid, info in sources.items():
        mine = [h["s"][sid] for h in hrs if sid in (h.get("s") or {})]
        if mine:
            src[info["name"]] = {**_source_day(mine, bool(info.get("heat"))), "heat": bool(info.get("heat")),
                                 "starter": (cnt.get(sid) or {}).get("st"), "skrivninger": (cnt.get(sid) or {}).get("w"),
                                 "egne_stop": (cnt.get(sid) or {}).get("eg"), "døgn": 1}
    names = sorted({n for h in hrs for n in (h.get("r") or {})})
    rooms = {n: _room_day([h["r"][n] for h in hrs if n in (h.get("r") or {})]) for n in names}
    out = [float(h["o"]) for h in hrs if h.get("o") is not None]
    return {"dato": day, "kilder": src, "rum": {n: r for n, r in rooms.items() if r["timer"] or r["n6"]},
            # døgnets graddage (0.92.0) – til »pr. graddag« i før/efter for tiltag; ``gd_n``: timer med udetemperatur
            "gd": round(sum(max(0.0, GD_BASE - t) for t in out) / 24, 3), "gd_n": len(out)}


def replaces(own: dict[str, Any] | None, stat: dict[str, Any]) -> bool:
    """Om et døgn regnet af statistikken (``stat``) skal stå i stedet for det gemte: når intet er gemt, når det gemte selv er
    af statistikken – eller når lagerets eget døgn mangler el og kroner, og statistikken har dem (et døgn, der blev skåret
    over før 0.97.0, eller hvor lageret begyndte midt på dagen)."""
    if not own or not own.get("kilder") or own.get("bf"):
        return True
    has = lambda raw: any(s.get("c") for s in raw["kilder"].values())  # noqa: E731
    return has(stat) and not has(own)


def add(a: dict[str, Any] | None, b: dict[str, Any]) -> dict[str, Any]:
    """To døgns rå summer lagt sammen."""
    if a is None:
        return {"kilder": {k: dict(v) for k, v in b["kilder"].items()}, "rum": {k: dict(v) for k, v in b["rum"].items()}}
    for name, s in b["kilder"].items():
        t = a["kilder"].get(name)
        if t is None:
            a["kilder"][name] = dict(s)
            continue
        if s["c"] is not None:
            t["c"] = {k: (t["c"] or {}).get(k, 0.0) + v for k, v in s["c"].items() if k != "priced"}
        for k in ("bestilt", "leveret", "timer", "døgn"):
            t[k] += s[k]
        for k in ("starter", "skrivninger", "egne_stop"):
            if s.get(k) is not None:
                t[k] = (t.get(k) or 0) + s[k]
        if hz := s.get("elpatron"):
            t["elpatron"] = {k: (t.get("elpatron") or {}).get(k, 0) + v for k, v in hz.items()}
    for name, r in b["rum"].items():
        t = a["rum"].get(name)
        if t is None:
            a["rum"][name] = dict(r)
            continue
        for k in ("timer", "gt_fri", "gt_rød", "t_fri", "t_rød", "fejl", "n6"):
            t[k] += r[k]
        t["gulv"] = r["gulv"] if r["gulv"] is not None else t["gulv"]
        if r["lo"] is not None:
            t["lo"] = r["lo"] if t["lo"] is None else min(t["lo"], r["lo"])
    return a


def show(raw: dict[str, Any]) -> dict[str, Any]:
    """Rå summer til visning: afrundede tal pr. kilde og pr. rum."""
    src = {}
    for name, s in raw["kilder"].items():
        # et døgn regnet af statistikken uden pris (``priced`` False): kun el
        money = {} if s["c"] is None else (_money(s["c"]) if s["c"].get("priced", True) else {"el_kwh": round(s["c"]["el"], 2)})
        x: dict[str, Any] = {**money, "enhed": "kWh varme" if s["heat"] else "kWh el",
                             "timer": s["timer"], "starter": s["starter"], "skrivninger": s["skrivninger"], "egne_stop": s.get("egne_stop"),
                             "elpatron": {"el_kwh": round(hz["el"], 2), "kr": round(hz["kr"], 2), "døgn": hz["døgn"]} if (hz := s.get("elpatron")) else None}
        if s["timer"]:
            x.update(bestilt=round(s["bestilt"], 1), leveret=round(s["leveret"], 1),
                     leveret_pct=round(100 * s["leveret"] / s["bestilt"]) if s["bestilt"] > 0.05 else None)
        src[name] = x
    rooms = {name: {"gulv": r["gulv"], "timer": r["timer"], "under_fri_gt": round(r["gt_fri"], 1), "under_rød_gt": round(r["gt_rød"], 1),
                    "under_fri_t": round(r["t_fri"], 1), "under_rød_t": round(r["t_rød"], 1), "laveste": r["lo"],
                    "fejl_6t": round(r["fejl"] / r["n6"], 2) if r["n6"] else None, "n_6t": r["n6"]}
             for name, r in raw["rum"].items()}
    return {"kilder": src, "rum": rooms}


def board(led: dict[str, Any], today: str, yesterday: str, week: list[str], day_of: Callable[[int], str],
          sources: dict[str, dict[str, Any]], since: str) -> dict[str, Any]:
    """Måletavlen til visning: i går, de seneste døgn samlet (``week``: datoerne) og døgnene enkeltvis. Afsluttede døgn fra
    ``since`` regnes om (deres målinger kan stadig komme) og gemmes i lageret (``sc``); ældre døgn står, som de blev regnet.
    0.97.0: et ældre døgn blev før regnet om af de timer, der var tilbage, mens lageret beskar dem time for time efter 14
    døgn – så endte dets gemte tal som summen af den sidste time."""
    for day in sorted({day_of(int(k)) for k in led.get("h", {})}):
        if day >= today or (day < since and (led["d"].get(day) or {}).get("sc")):
            continue
        if (raw := day_raw(led, day, day_of, sources)) is not None:
            led["d"].setdefault(day, {})["sc"] = raw
    done = {d: x["sc"] for d, x in led.get("d", {}).items() if x.get("sc") and d < today}
    total: dict[str, Any] | None = None
    used = [d for d in week if d in done]
    for d in used:
        total = add(total, done[d])
    return {"i_går": {"dato": yesterday, **show(done[yesterday])} if yesterday in done else None,
            "uge": {"døgn": len(used), "fra": used[0], "til": used[-1], **show(total)} if total is not None else None,
            "døgn": [{"dato": d, **show(done[d])} for d in sorted(done)[-14:]]}

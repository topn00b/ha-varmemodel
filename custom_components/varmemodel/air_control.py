"""Styring af en luft-luft-varmepumpe: en stige af trin (ren Python, ingen Home Assistant).

Stigen: for hver temperatur (setpunkt) alle blæsere fra den laveste til den højeste, brugeren tillader (maks. blæser dag
eller nat, min. blæser) – først blæserne på den laveste temperatur, så på den næste osv. Temperaturerne måles fra føleren
ved enheden (laveste trin ligger så langt under den, at varmepumpen kører på sin laveste effekt uden selv at stoppe), og
setpunktet følger føleren – så et trin er et bestemt arbejde for varmepumpen, ikke en bestemt temperatur.
Planen siger, om der skal varmes; stigen siger, hvor hårdt:

- op, når et rum er under sit gulv (+ forvarmning før en blokering): først blæseren et trin op; står den på højeste, en
  temperatur op – stadig på højeste blæser (rummet mangler varme nu, så blæseren sættes ikke ned for at prøve sig frem)
- ned, når alle rum har overskud: ét trin ad gangen gennem alle blæsere på temperaturen, før temperaturen sættes ned –
  så stigen finder den kombination af temperatur og blæser, der lige netop holder rummene
- et trin, der lige har vist sig ikke at være nok, prøves ikke igen med det samme
- ellers mod planens el-mål for timen: det trin, der dækker planens varme for mindst el (lært forbrug og virkning pr. trin)
- start på det trin, der sidst holdt rummene ved samme udetemperatur (lært pr. 5 °C)

Brugeren vælger, hvor meget blæseren må larme (maks. blæser dag og nat), hvor lavt den må gå (min. blæser – fx når et
fjernt rum ikke får del i varmen ved lav blæser) og stigens højeste setpunkt. Intet forskydes kunstigt.

Virkningen, der er lært på ét trin, deles med de andre (``eff_lookup``): et trin uden egne målinger bruger de andre
blæseres tal for samme temperatur (»delt«), og mangler også de, et skøn mellem de nærmeste lærte temperaturer (»skøn«).
Forbruget deles ikke (0.52.0): det læres pr. blæser og setpunkt af trinnets egne målinger (``w_own``) – blæserne trækker
op til 300 W forskelligt ved samme temperatur, så et lånt tal ville være et gæt.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
import math
from statistics import median
from typing import Any

from .const import (
    AIR_LIFT_KEEP,
    AIR_LIFT_MAX,
    AIR_LIFT_MIN,
    AIR_PRE_BLOCK_MIN,
    AIR_REST_MIN_OFF,
    AIR_RUN_ROOM,
    AIR_STOP_KEEP,
    AIR_STOP_MARGIN,
    AIR_STOP_MIN_N,
    AIR_STOP_NEAR,
)

UP_EVERY = 900  # højst ét trin op pr. kvarter
DOWN_HOLD = 1800  # alle rum over ned-margenen så længe, før et trin ned
DOWN_GAP = 2700  # og trinnet skal have holdt så længe
LEARN_HOLD = 3600  # et trin, der har holdt rummene så længe, huskes for udetemperaturen
W_SETTLE = 900  # forbrug pr. trin læres først, når trinnet har holdt så længe
W_WEIGHT = 0.1  # ny måling vægter 10 % (glidende middel)
W_MIN_N = 3  # så mange målinger, før et trins forbrug bruges (0.52.0)


@dataclass
class Step:
    fan: str | None  # blæserhastighed (None = varmepumpens »quiet«)
    setpoint: float
    preset: str | None = None


POWERFUL = "powerful"  # varmepumpens preset for mere luft: øverste »blæser« på stigen, kun på vej op


def down_from(ladder: list[Step], i: int) -> int:
    """Trinnet ned fra ``i``: det næste lavere – men aldrig et powerful-trin (det larmer; det bruges kun på vej op)."""
    j = i - 1
    while j > 0 and ladder[j].preset == POWERFUL:
        j -= 1
    return max(0, j)


def fan_options(fan_modes: list[str] | None) -> list[str]:
    """Blæserhastighederne fra laveste til højeste (uden »auto«)."""
    return [f for f in (fan_modes or []) if f.lower() != "auto"]


def build_ladder(fans: list[str], cap: str | None, sp_min: float, sp_max: float, sp_step: float,
                 quiet: bool = False, floor: str | None = None, few: bool = False) -> list[Step]:
    """Trinene: for hver temperatur fra ``sp_min`` til ``sp_max`` alle blæsere fra laveste (evt. »quiet«) til ``cap``.

    ``cap`` = »powerful«: alle blæsere og øverst på hver temperatur højeste blæser med varmepumpens »powerful« – den
    bruges kun på vej op (``choose_step`` springer den over på vej ned: den larmer).

    ``floor``: den laveste blæser, stigen må bruge (min. blæser). Blæserne under den – og »quiet« – udgår. Ligger den over
    ``cap`` (fx om natten), vinder ``cap``: støjgrænsen er brugerens udtrykkelige valg, og stigen er så kun temperaturer.

    ``few`` (0.48.0, stigen med få niveauer): kun den laveste og den højeste blæser (+ powerful) på hver temperatur, og
    toppen (``sp_max``) er altid med, også når spændet ikke går op i trinnet."""
    pw = cap == POWERFUL and bool(fans)
    if cap in fans:
        fans = fans[: fans.index(cap) + 1]
    if floor in fans:
        fans, quiet = fans[fans.index(floor):], False
    elif floor is not None and floor != "quiet" and fans:
        fans, quiet = fans[-1:], False  # min. blæser ligger over maks.: kun maks.
    row: list[tuple[str | None, str | None]] = ([(None, "quiet")] if quiet else []) + [(f, None) for f in fans]
    if few and len(row) > 2:
        row = [row[0], row[-1]]  # laveste og højeste blæser – de mellemste gav næsten samme effekt
    if pw:
        row.append((fans[-1], POWERFUL))
    if not row:
        row = [(None, None)]
    sps, sp, step = [sp_min], sp_min, max(0.1, sp_step)
    while sp + step <= sp_max + 1e-6:
        sp = round(sp + step, 2)
        sps.append(sp)
    if few and sps[-1] < sp_max - 1e-6:
        sps.append(round(sp_max, 2))  # toppen er altid med
    return [Step(f, x, p) for x in sps for f, p in row]


def top_of(ladder: list[Step], i: int) -> int:
    """Det højeste trin (højeste blæser) på samme temperatur som trin ``i``."""
    while i + 1 < len(ladder) and ladder[i + 1].setpoint == ladder[i].setpoint:
        i += 1
    return i


def up_from(ladder: list[Step], i: int) -> int:
    """Trinnet op fra ``i``, når et rum mangler varme: blæseren et trin op – og fra højeste blæser den næste temperatur,
    stadig på højeste blæser (de lavere blæsere på den nye temperatur prøves først på vej ned)."""
    if i + 1 >= len(ladder):
        return i
    return i + 1 if ladder[i + 1].setpoint == ladder[i].setpoint else top_of(ladder, i + 1)


def locate(rungs: list[tuple[str, float]], fan: str, level: float, order: list[str]) -> int | None:
    """Det trin på stigen, der svarer til (blæser, niveau) – også når stigen er bygget om (nat/dag, min. blæser, toppen):
    nærmeste niveau, og dér den højeste blæser, der ikke er højere end den ønskede (ellers stigens laveste).
    ``rungs``: (blæser eller »quiet«, niveau) i stigens rækkefølge. ``order``: blæserne fra laveste til højeste."""
    if not rungs:
        return None
    lv = min({r[1] for r in rungs}, key=lambda x: (abs(x - level), x))
    rank = {f: k for k, f in enumerate(order)}
    want = rank.get(fan, len(order))
    at = [(rank.get(f, len(order)), i) for i, (f, l) in enumerate(rungs) if l == lv]
    below = [x for x in at if x[0] <= want]
    return (max(below) if below else min(at))[1]


def is_night(minute_of_day: int, start: str, end: str) -> bool:
    """Ligger klokken (minutter efter midnat) i natten fra ``start`` til ``end`` (»HH:MM«, kan gå over midnat)?"""
    def m(s: str) -> int:
        h, mm = (s or "0:0").split(":")[:2]
        return int(h) * 60 + int(mm)
    a, b = m(start), m(end)
    return a <= minute_of_day < b if a < b else (minute_of_day >= a or minute_of_day < b)


def preload_per_room(plan: list[dict[str, Any]], forecast: dict[str, list[float]], max_k: float,
                     ahead: int = 4, min_len: int = 2) -> tuple[dict[str, float], str | None]:
    """Forvarmning før en blokering: planens forventede fald i hvert rum under blokeringen (højst ``max_k``).

    Gælder en blokering på mindst ``min_len`` timer, der begynder 1–``ahead`` timer fremme. Indeks i ``plan`` og
    ``forecast`` følger hinanden (time 0 = denne time; forudsigelsen er ved udgangen af hver time).
    """
    n = len(plan)
    s = next((i for i in range(1, min(ahead, n - 1) + 1) if plan[i].get("blocked")), None)
    if s is None:
        return {}, None
    e = s
    while e + 1 < n and plan[e + 1].get("blocked"):
        e += 1
    if e - s + 1 < min_len:
        return {}, None
    out: dict[str, float] = {}
    for room, fc in forecast.items():
        if len(fc) > e and s >= 1:
            out[room] = round(min(max_k, max(0.0, fc[s - 1] - min(fc[s:e + 1]))), 2)
    return out, f"{s}–{e + 1}"


def target_step(ladder_w: list[float | None], target_w: float | None) -> int | None:
    """Det laveste trin, hvis lærte forbrug (W) dækker målet. None uden mål eller med under to lærte trin."""
    known = [(i, w) for i, w in enumerate(ladder_w) if w is not None]
    if target_w is None or len(known) < 2:
        return None
    if target_w <= 0:
        return 0
    hit = next((i for i, w in known if w >= target_w), None)
    return hit if hit is not None else known[-1][0]


def choose_step(cur: int | None, n: int, margins: dict[str, float], down_ok: bool, now: float,
                changed: float, down_since: float | None, start: int | None = None,
                target: int | None = None, up_every: int = UP_EVERY, rising: dict[str, float] | None = None,
                min_rise: float = 0.2, rise_txt: str = "", up_to: int | None = None,
                floor: int | None = None, down_to: int | None = None) -> tuple[int, float, float | None, str]:
    """Næste trin. ``margins``: rum → målt − (gulv + forvarmning). ``down_ok``: alle rum over gulv + usikkerhed.
    ``target``: trinnet der dækker planens el-mål (None = ukendt). ``up_to``: trinnet op herfra, når et rum mangler varme
    (``up_from``; ellers det næste). ``floor``: det laveste trin, der ikke lige har vist sig at være for lidt – der gås
    først under det, når overskuddet har holdt dobbelt så længe. Giver (trin, ændret, ned-siden, grund)."""
    top = max(0, n - 1)
    nxt = min(top, up_to) if up_to is not None and cur is not None and up_to > cur else None
    if cur is None:
        cur = min(top, start if start is not None else 0)
        return cur, now, None, f"starter på trin {cur}" + (" (lært for udetemperaturen)" if start is not None else "")
    cur = min(cur, top)
    if not margins:
        return cur, changed, None, "ingen rum med gulv – holder trinnet"
    low = min(margins, key=lambda r: margins[r])
    if margins[low] < 0:
        if cur >= top:
            return cur, changed, None, f"{low} er under gulvet – øverste trin"
        r = (rising or {}).get(low) if rising is not None else None
        if r is not None and r >= min_rise:
            # Rolig: trinnet virker – rummet stiger nok, så det får lov at holde
            return cur, changed, None, f"{low} er {abs(margins[low]):.1f} °C under gulvet, men stiger {r:.2f} °C/t på trin {cur}{rise_txt} – holder"
        if now - changed >= up_every:
            to = nxt if nxt is not None else cur + 1
            how = "et trin op" if to == cur + 1 else "et trin op: næste temperatur på højeste blæser"
            if r is not None:
                return to, now, None, f"{low} er {abs(margins[low]):.1f} °C under gulvet og stiger kun {r:+.2f} °C/t – {how}"
            return to, now, None, f"{low} er {abs(margins[low]):.1f} °C under gulvet – {how}"
        return cur, changed, None, f"{low} er under gulvet – venter (højst ét trin pr. {'kvarter' if up_every <= 900 else 'halve time'})"
    if target is not None and target > cur:
        if now - changed >= up_every:
            # mod planens mål: blæseren først, så temperaturen – men aldrig forbi målet
            return (min(nxt, target) if nxt is not None else cur + 1), now, None, f"mod planens el-mål (trin {target}) – et trin op"
        return cur, changed, None, f"mod planens el-mål (trin {target}) – venter"
    if down_ok and (target is None or target < cur):
        ds = down_since if down_since is not None else now
        dn = down_to if down_to is not None and down_to < cur else cur - 1
        if cur > 0 and now - ds >= DOWN_HOLD and now - changed >= DOWN_GAP:
            if floor is not None and dn < floor and now - changed < 2 * DOWN_GAP:
                return cur, changed, ds, f"rummene har overskud, men trin {dn} var ikke nok for lidt siden – venter med at prøve det igen"
            return dn, now, None, ("mod planens el-mål – et trin ned" if target is not None
                                        else "alle rum over gulv + usikkerhed i 30 min. – et trin ned")
        return cur, changed, ds, "rummene har overskud – venter med at gå ned"
    return cur, changed, None, "rummene holder – trinnet holdes" + (f" (planens el-mål: trin {target})" if target is not None else "")


def learn_w(learned: dict[str, float], step: int, watt: float) -> dict[str, float]:
    """Forbrug pr. trin (W) som glidende middel – målt, ikke forskudt."""
    k = str(step)
    old = learned.get(k)
    new = dict(learned)
    new[k] = round(watt if old is None else old * (1 - W_WEIGHT) + watt * W_WEIGHT)
    return new


def band(t_out: float | None) -> str | None:
    """Udetemperaturens 5-graders bånd (fx 0 for 0–4,9 °C, −5 for −5–−0,1 °C)."""
    if t_out is None:
        return None
    return str(int(t_out // 5 * 5))


EFF_HOLD = 2700  # virkning pr. trin læres først, når trinnet har kørt så længe (gulv og luft er faldet til ro)
EFF_DECAY = 0.98  # ældre målinger vægter lidt mindre
EFF_MIN_N = 8  # så mange kvarterer, før et trins virkning bruges


def room_gain(t_prev: float, t_now: float, hours: float, t_out: float, cool_per_hk: float, free_per_h: float,
              neighbours: list[tuple[Any, ...]]) -> float:
    """Den del af rummets temperaturændring, varmepumpen står for: målt ændring minus det, rummet ville have
    gjort uden den (afkøling mod ude, gratis varme som opdrift fra etagen under, varme fra naborum)."""
    passive = hours * (free_per_h - cool_per_hk * (t_prev - t_out) + sum(nb[0] * (nb[1] - t_prev) for nb in neighbours))
    return (t_now - t_prev) - passive


def eff_update(eff: dict[str, list[float]], label: str, gain: float, kwh: float) -> dict[str, list[float]]:
    """Læg et kvarters varme (°C, snit af rummene) og el (kWh) til trinnets sum. Giver en ny ordbog."""
    new = {k: list(v) for k, v in eff.items()}
    g, e, n = new.get(label, [0.0, 0.0, 0.0])
    new[label] = [round(g * EFF_DECAY + gain, 4), round(e * EFF_DECAY + kwh, 4), n + 1]
    return new


def eff_per_kwh(eff: dict[str, list[float]], label: str) -> float | None:
    """°C pr. kWh el for trinnet (None før der er nok målinger)."""
    v = eff.get(label)
    if not v or v[2] < EFF_MIN_N or v[1] <= 0:
        return None
    return v[0] / v[1]


def efficient_step(ladder_w: list[float | None], ladder_eff: list[float | None], target_w: float | None) -> int | None:
    """Det trin, der giver planens varme for mindst el: blandt trin med lært forbrug og virkning vælges det med
    lavest forbrug, hvis varme (W × virkning) dækker planens varme (mål-W × gennemsnitlig virkning).
    None, før mindst to trin har begge dele."""
    known = [(i, w, e) for i, (w, e) in enumerate(zip(ladder_w, ladder_eff)) if w is not None and e is not None and e > 0]
    if target_w is None or len(known) < 2:
        return None
    avg = sum(e for _, _, e in known) / len(known)
    need = target_w * avg
    ok = [(w, i) for i, w, e in known if w * e >= need]
    return min(ok)[1] if ok else max(known, key=lambda x: x[1] * x[2])[0]


# Stigen efter data (0.50.0 – brugeren 30/11-2026: »modellen må gennemskue om powerful og lavere setpunkt er bedre end
# højere setpunkt og high«): trinene sorteres efter den varme, de giver de rum, der mangler den. Blæsernes målte varme pr.
# rum viser, hvilken blæser der når et fjernt rum; trinets lærte forbrug viser, hvad det koster.
# 0.50.1 (brugeren samme dag: »Det er noget et større datagrundlag er nødt til at beslutte, baseret på fakta og ikke noget vi
# tror, eller har set i en kortere usammenlignelig periode«): kun det, data viser sikkert, flytter stigen – en blæser skal være
# målt på flere døgn, og kun den del af en forskel, der er større end målingernes usikkerhed, tæller.
NEED_TIE_K = 0.1  # er intet rum under målet, deler rummene inden for følernes opløsning af det koldeste vægten
FACT_DAYS = 3  # en blæsers varme i et rum tæller først, når den er målt på så mange forskellige døgn …
FACT_SE = 2.0  # … og kun den del af forskellen fra rummets fælles middel, der er større end så mange standardfejl (ca. 95 %)
FACT_DECAY = 0.995  # ældre kvarterer vægter langsomt mindre (hukommelse ca. 200 kvarterers drift)
AIR_WARMUP_S = 3600  # den første time efter en start lærer stigen ikke af: opvarmningen efter et stop er ikke sammenlignelig


def need_weights(margins: dict[str, float]) -> dict[str, float]:
    """Hvor meget hvert rum vejer, når trinenes varme sammenlignes: rummene under målet efter hvor meget de mangler; er intet
    rum under, det rum, der er tættest på (vægten deles inden for ``NEED_TIE_K``)."""
    if not margins:
        return {}
    under = {r: -m for r, m in margins.items() if m < 0}
    if under:
        tot = sum(under.values())
        return {r: v / tot for r, v in under.items()}
    lo = min(margins.values())
    near = [r for r, m in margins.items() if m <= lo + NEED_TIE_K + 1e-9]
    return {r: 1 / len(near) for r in near}


def _stat_full(v: list[float] | None) -> list[float]:
    """Statistikken med alle otte felter. Tal lært før 0.100.5 har ikke timerne og Σ varme²/time: kvartererne er kendt (og
    vægtet som de andre), og forbruget pr. time giver det sidste."""
    if not v or len(v) < 6:
        return [0.0, 0.0, 0, 0.0, 0, -1, 0.0, 0.0]
    if len(v) >= 8:
        return list(v[:8])
    h = 0.25 * (1.0 - FACT_DECAY ** float(v[2])) / (1.0 - FACT_DECAY)
    return [*v[:6], h, v[3] * v[1] / h if h > 0 else 0.0]


def stat_update(st: dict[str, list[float]], key: str, gain: float, kwh: float, day: int, h: float = 0.25) -> dict[str, list[float]]:
    """Læg et kvarters varme i rummet (°C) og el (kWh) til statistikken for ``key``: [Σ varme, Σ el, kvarterer, Σ varme²/el,
    døgn, sidste døgn, Σ timer, Σ varme²/time] – vægtet med ``FACT_DECAY``. ``day`` er døgnets nummer; døgn tæller
    forskellige døgn med målinger. ``h``: målingens længde i timer (0.100.5)."""
    new = {k: list(v) for k, v in st.items()}
    g, e, n, q, d, last, hh, qh = _stat_full(new.get(key))
    new[key] = [round(g * FACT_DECAY + gain, 5), round(e * FACT_DECAY + kwh, 5), int(n) + 1,
                round(q * FACT_DECAY + (gain * gain / kwh if kwh > 0 else 0.0), 6), int(d) + (1 if int(day) != int(last) else 0), int(day),
                round(hh * FACT_DECAY + h, 5), round(qh * FACT_DECAY + (gain * gain / h if h > 0 else 0.0), 6)]
    return new


def stat_mean_se(v: list[float] | None) -> tuple[float, float, int, int] | None:
    """(middel °C pr. kWh el, standardfejl, kvarterer, døgn) for en statistik fra ``stat_update`` – None uden el."""
    if not v or len(v) < 6 or v[1] <= 0:
        return None
    m = v[0] / v[1]
    var = max(0.0, v[3] / v[1] - m * m)
    n_eff = max(1.0, min(float(v[2]), 2.0 / (1.0 - FACT_DECAY)))
    return m, (var / n_eff) ** 0.5, int(v[2]), int(v[4])


def stat_per_hour(v: list[float] | None) -> tuple[float, float, float] | None:
    """(°C pr. driftstime, standardfejl, kWh el pr. time) for en statistik fra ``stat_update`` – det, luftstrømmen bringer ud
    til rummet i timen (0.100.5). None uden drift."""
    g, e, n, _q, _d, _l, h, qh = _stat_full(v)
    if h <= 0 or e <= 0:
        return None
    m = g / h
    n_eff = max(1.0, min(float(n), 2.0 / (1.0 - FACT_DECAY)))
    return m, (max(0.0, qh / h - m * m) / n_eff) ** 0.5, e / h


def _measured_fans(stats: dict[str, dict[str, list[float]]], fans: Iterable[str], room: str) -> dict[str, tuple[float, float, float]]:
    """Blæserne med grundlag i rummet (mindst ``EFF_MIN_N`` kvarterer på mindst ``FACT_DAYS`` døgn): ``stat_per_hour`` for hver."""
    out: dict[str, tuple[float, float, float]] = {}
    for f in fans:
        v = (stats.get(f) or {}).get(room)
        r = stat_per_hour(v)
        if v and r and v[2] >= EFF_MIN_N and v[4] >= FACT_DAYS:
            out[f] = r
    return out


def air_reach(stats: dict[str, dict[str, list[float]]], room: str) -> dict[str, Any] | None:
    """Hvilken blæser når rummet bedst, og hvilken mindst (°C pr. driftstime) – og er forskellen større end usikkerheden?
    Til kortet (0.100.5). None, når færre end to blæsere er målt nok."""
    q = _measured_fans(stats, stats, room)
    if len(q) < 2:
        return None
    hi, lo = max(q, key=lambda f: q[f][0]), min(q, key=lambda f: q[f][0])
    return {"bedst": hi, "bedst_c_t": round(q[hi][0], 3), "mindst": lo, "mindst_c_t": round(q[lo][0], 3),
            "sikker": q[hi][0] - q[lo][0] > FACT_SE * (q[hi][1] ** 2 + q[lo][1] ** 2) ** 0.5}


def fan_facts(stats: dict[str, dict[str, list[float]]], fans: list[str], room: str) -> dict[str, float] | None:
    """Blæsernes varme i rummet (°C pr. kWh el) – kun det, data viser sikkert. Blæsere med mindst ``EFF_MIN_N`` kvarterer på
    mindst ``FACT_DAYS`` døgn sammenlignes med rummets fælles middel over dem: en blæsers eget tal tæller, når forskellen er
    større end ``FACT_SE`` standardfejl – ellers det fælles. En blæser uden det grundlag regnes højst så god som den dårligste
    målte – den er ikke bevist bedre. None, når færre end to blæsere har grundlaget – så er der intet at vælge imellem på fakta.

    Sammenligningen er pr. driftstime (0.100.5 – brugeren 29/12-2026: »det er et spørgsmål om airflow«): det, der når et fjernt
    rum, er luftstrømmen, og forbruget svinger så meget fra kvarter til kvarter, at forskellen drukner pr. kWh el. Svaret er
    stadig pr. kWh el (ved blæserens eget forbrug), så trinene regnes med deres el som før. Uden sikker forskel er alle ens.
    (Før 0.100.5 talte kun det af forskellen, der lå ud over usikkerheden: så lidt blev der tilbage, at 10 W mere eller mindre
    på et trin vendte rækkefølgen.)"""
    q = _measured_fans(stats, fans, room)
    if len(q) < 2:
        return None
    full = {f: _stat_full(stats[f][room]) for f in q}
    pooled = sum(v[0] for v in full.values()) / sum(v[6] for v in full.values())
    out: dict[str, float] = {}
    for f, (m, se, _k) in q.items():
        out[f] = m if abs(m - pooled) > FACT_SE * se else pooled
    if max(out.values()) - min(out.values()) > 1e-9:
        out = {f: x / q[f][2] for f, x in out.items()}
    else:
        same = sum(v[0] for v in full.values()) / sum(v[1] for v in full.values())
        out = {f: same for f in q}
    worst = min(out.values())
    for f in fans:
        out.setdefault(f, worst)
    return out


def fact_weights(margins: dict[str, float], stats: dict[str, dict[str, list[float]]],
                 fans: list[str], unit: Collection[str] = ()) -> tuple[dict[str, float], dict[str, dict[str, float] | None]]:
    """Rummenes vægte og blæsernes fakta til stigens rækkefølge (0.89.4). Først de rum, der mangler mest (``need_weights``).
    Viser data ingen forskel mellem blæserne dér (fx rummet ved enheden), afgør de øvrige rum, enheden varmer for, og hvor
    forskellen er målt – så stigens rækkefølge ikke skifter, hver gang et andet rum er tættest på sit mål.

    ``unit`` (0.100.5): rummet ved enheden. Det får sin varme på alle blæsere – mest på de lave, for så bliver den dér. Det
    vælger derfor kun blæseren, når det er det eneste rum, der mangler varme; ellers afgør de rum, luften skal ud til."""
    far = {r: m for r, m in margins.items() if r not in unit}
    if far and not (min(far.values()) >= 0 > min(margins.values())):
        margins = far

    def split(m: dict[str, float]) -> tuple[dict[str, float], dict[str, dict[str, float] | None]]:
        w = need_weights(m)
        return w, {r: fan_facts(stats, fans, r) for r in w}

    def differs(f: dict[str, float] | None) -> bool:
        return bool(f) and max(f.values()) - min(f.values()) > 1e-9

    weights, facts = split(margins)
    if not any(differs(f) for f in facts.values()):
        rest = {r: m for r, m in margins.items() if r not in weights and differs(fan_facts(stats, fans, r))}
        if rest:
            return split(rest)
    return weights, facts


def far_fan(weights: dict[str, float], facts: dict[str, dict[str, float] | None], stats: dict[str, dict[str, list[float]]],
            fans: list[str]) -> str | None:
    """Blæseren, der bringer mest varme pr. driftstime ud til de rum, der vejer (0.100.5) – af det, data viser sikkert
    (``fan_facts``). None, når der ingen sikker forskel er."""
    def reach(f: str) -> float:
        return sum(wt * (facts.get(r) or {}).get(f, 0.0) * ((stat_per_hour((stats.get(f) or {}).get(r)) or (0.0, 0.0, 0.0))[2])
                   for r, wt in weights.items())

    if not any(fr and max(fr.values()) - min(fr.values()) > 1e-9 for fr in facts.values()):
        return None
    return max(fans, key=reach, default=None)


def monotone(ys: list[float]) -> list[float]:
    """Den nærmeste ikke-faldende række (nabotal, der bryder rækkefølgen, puljes): forbruget på samme blæser stiger med
    temperaturen – en højere temperatur får aldrig varmepumpen til at bruge mindre, så målinger, der siger andet, er taget
    under forskellige forhold."""
    blocks: list[list[float]] = []
    for y in ys:
        blocks.append([float(y), 1.0])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s_, c_ = blocks.pop()
            blocks[-1][0] += s_
            blocks[-1][1] += c_
    out: list[float] = []
    for s_, c_ in blocks:
        out += [s_ / c_] * int(c_)
    return out


def useful_heat(w: float | None, eff: float | None, fan: str, facts: dict[str, dict[str, float] | None],
                weights: dict[str, float]) -> float | None:
    """Den varme (°C pr. time), trinnet giver de rum, der mangler den: trinnets el (kWh el/t) × varmen i hvert rum pr. kWh el.
    For et rum med fakta om blæserne (``fan_facts``) bruges blæserens tal dér; ellers trinnets virkning (snit af rummene). Et
    rum, der blev koldere end ventet (negativ virkning), får 0. None uden lært forbrug eller virkning."""
    if w is None or w <= 0 or not weights:
        return None
    tot = 0.0
    for r, wt in weights.items():
        fr = facts.get(r)
        e = fr.get(fan) if fr else None
        if e is None:
            e = eff
        if e is None:
            return None
        tot += wt * max(0.0, e)
    return w / 1000 * tot


RATIO_GAIN = 0.05  # så meget mere varme pr. kWh el skal et højere trin give, før et lavere trin udgår (som planens 5 %)


def useful_ladder(ws: list[float], heat: list[float]) -> list[int]:
    """Trinene (indeks) i stigens rækkefølge efter data: stigende varme til de rum, der mangler den (ved lige varme lavest
    forbrug) – uden de trin, et andet trin slår på både forbrug og varme (mere el for mindre varme dér)."""
    idx = sorted(range(len(ws)), key=lambda k: (heat[k], ws[k]))
    keep = [k for k in idx
            if not any(j != k and ws[j] <= ws[k] and heat[j] >= heat[k] and (ws[j] < ws[k] or heat[j] > heat[k]) for j in idx)]
    # (0.89.0) Slukket er også et trin: planen vælger timerne, så et trin, der giver mindre varme, er kun billigere, hvis det
    # også giver mindst lige så meget varme pr. kWh el som et højere. Gør det ikke det (mindst ``RATIO_GAIN`` dårligere), er
    # det højere trin i kortere tid billigere for samme varme – trinnet udgår, så stigen ikke går »ned« til det
    ratio = lambda k: heat[k] / ws[k] if ws[k] > 0 else 0.0  # noqa: E731
    return [k for k in keep
            if not any(heat[j] > heat[k] and ratio(j) > ratio(k) * (1 + RATIO_GAIN) for j in keep)]


def useful_target(ws: list[float], heat: list[float], target_w: float | None) -> int | None:
    """Planens trin på stigen efter data: planens el × trinenes gennemsnitlige varme pr. kWh el er den varme, planen regner
    med; det laveste trin, der giver den, vælges (ellers det øverste). Et trin, der når de rigtige rum, klarer det for mindre
    el."""
    if target_w is None or not heat:
        return None
    if target_w <= 0:
        return 0
    per = [h / (w / 1000) for w, h in zip(ws, heat) if w > 0]
    if not per:
        return None
    need = target_w / 1000 * sum(per) / len(per)
    return next((k for k, h in enumerate(heat) if h >= need - 1e-9), len(heat) - 1)


def steepest_up(ws: list[float], heat: list[float], cur: int) -> int | None:
    """Op fra ``cur``, når et rum mangler varme: det trin, der giver det mest ekstra varme pr. ekstra watt – så springes trin
    over, der næsten ikke giver rummet mere (fx en højere temperatur på en blæser, der ikke når derhen)."""
    best, slope = None, 0.0
    for j in range(cur + 1, len(heat)):
        dh = heat[j] - heat[cur]
        if dh <= 1e-9:
            continue
        s_ = dh / max(ws[j] - ws[cur], 1.0)
        if best is None or s_ > slope + 1e-12:
            best, slope = j, s_
    return best


def best_ratio(ws: list[float], heat: list[float]) -> int | None:
    """Trinnet med mest varme til de rum, der mangler den, pr. kWh el (ved lige: lavest forbrug, så det tidligste på stigen)."""
    cand = [(round(heat[k] / (ws[k] / 1000), 4), -ws[k], -k) for k in range(len(heat)) if ws[k] > 0]
    return -max(cand)[2] if cand else None


VENT_FIT_OUTLIER = 0.25  # °C: en måling tættere på resten end det er aldrig udskud (følerens trin på 0,1 °C i begge ender og lidt til)


def vent_fit(samples: list[tuple[float, float, float]]) -> dict[str, float] | None:
    """Ventilationens virkning i et rum, lært af målinger: (hastighed, forskel × tid i °C·t = luften ved enheden minus rummet i
    snit over målingen gange dens længde, rest i °C = rummets målte ændring minus det, rummodellen venter uden ventilation).

    Varmen, et rum får fra luften ved enheden, følger forskellen: rest = (l + k · hastighed) · forskel × tid. ``l`` er det,
    rummodellens eget nabo-led skal rettes med (fx en dør, der nu er lukket), ``k`` er det, hvert hastighedstrin lægger til
    (begge pr. time pr. °C forskel). Mindste kvadrater gennem nul med to led – på ændringen i °C, ikke på °C pr. time: følerens
    trin (0,1 °C) fylder det samme i en kort og en lang måling. Målinger, der stikker voldsomt ud (en dør på klem,
    udluftning), kasseres én gang: mere end 3 × spredningen fra medianen, dog mindst ``VENT_FIT_OUTLIER`` °C – ét trin på
    føleren er selve målingen, ikke udskud. Giver l, k, deres standardfejl, antal målinger i alt og med ventilationen
    kørende, og resten (°C pr. måling). None, når hastigheden ikke har varieret – så kan de to led ikke skilles ad."""

    def solve(rows: list[tuple[float, float, float]]) -> tuple[float, float, float, float, float] | None:
        s11 = sum(d * d for _, d, _ in rows)
        s12 = sum(v * d * d for v, d, _ in rows)
        s22 = sum(v * v * d * d for v, d, _ in rows)
        det = s11 * s22 - s12 * s12
        if len(rows) < 4 or det <= 1e-9 * max(s11 * s22, 1e-12):
            return None
        b1 = sum(d * y for _, d, y in rows)
        b2 = sum(v * d * y for v, d, y in rows)
        lam, k = (b1 * s22 - b2 * s12) / det, (b2 * s11 - b1 * s12) / det
        var = sum((y - (lam + k * v) * d) ** 2 for v, d, y in rows) / (len(rows) - 2)
        return lam, k, (var * s22 / det) ** 0.5, (var * s11 / det) ** 0.5, var ** 0.5

    rows = [(float(v), float(d), float(y)) for v, d, y in samples]
    first = solve(rows)
    if first is None:
        return None
    res = [y - (first[0] + first[1] * v) * d for v, d, y in rows]
    md = median(res)
    lim = max(3 * 1.4826 * median([abs(x - md) for x in res]), VENT_FIT_OUTLIER)
    kept = [r for r, x in zip(rows, res) if abs(x - md) <= lim]
    fit = solve(kept) or first
    used = kept if fit is not first else rows
    return {"l": round(fit[0], 4), "k": round(fit[1], 5), "se_l": round(fit[2], 4), "se_k": round(fit[3], 5), "rest": round(fit[4], 3),
            "n": len(used), "n_til": sum(1 for v, _, _ in used if v > 0), "udskud": len(rows) - len(used)}


def vent_fit_ok(fit: dict[str, float] | None, min_n: int, min_se: float) -> bool:
    """Må den lærte virkning bruges? Nok målinger med ventilationen kørende, og virkningen pr. hastighedstrin sikkert over nul
    (har hastigheden ikke varieret nok, er usikkerheden stor – så bruges tallet ikke)."""
    return bool(fit and fit.get("n_til", 0) >= min_n and fit.get("k", 0.0) > 0 and fit["k"] >= min_se * fit.get("se_k", 1e9))


def vent_state(fit: dict[str, Any] | None, min_n: int, min_se: float) -> str:
    """Hvor langt er læringen for et rum (0.77.0)? »læres«: for få målinger med ventilationen kørende – virkningen kendes
    ikke. »sikker«: virkningen pr. hastighedstrin er sikkert over nul. »usikker«: nok målinger, virkningen er over nul, men
    ikke sikkert – så bruges tallet, som det er. »ingen«: nok målinger, og ventilationen har ikke varmet rummet (virkningen
    er nul eller under) – det er også et måleresultat, ikke manglende viden."""
    if not fit or fit.get("n_til", 0) < min_n:
        return "læres"
    if vent_fit_ok(fit, min_n, min_se):
        return "sikker"
    return "usikker" if fit.get("k", 0.0) > 0 else "ingen"


def vent_now(samples: list[tuple[float, float, float]], k: float, min_n: int, min_dd: float) -> tuple[float, float, int] | None:
    """Døren, som den står nu (0.77.0): rettelsen til rummodellens nabo-led (``l`` i ``vent_fit``) for de seneste målinger
    alene, med virkningen pr. hastighedstrin (``k``) holdt fast på det, alle målingerne har lært. Giver (l, standardfejl,
    antal) – None, når vinduet har for få målinger eller for lidt forskel til, at koblingen kan ses."""
    rows = [(float(d), float(y) - k * float(v) * float(d)) for v, d, y in samples]
    sdd = sum(d * d for d, _ in rows)
    if len(rows) < max(min_n, 2) or sdd < min_dd:
        return None
    lam = sum(d * y for d, y in rows) / sdd
    var = sum((y - lam * d) ** 2 for d, y in rows) / (len(rows) - 1)
    return lam, (var / sdd) ** 0.5, len(rows)


def vent_now_recent(rows: list[tuple[float, float, float, float]], end: float, windows: tuple[float, ...], k: float,
                    min_n: int, min_dd: float) -> tuple[float, float, int] | None:
    """Døren nu af det korteste vindue (sekunder før ``end``), der har målinger nok (0.82.2): en dør, der er åbnet eller
    lukket for et par timer siden, ses, uden at timerne før blandes ind. ``rows``: (hastighed, forskel × tid, rest, tid)."""
    for w in sorted(windows):
        nu = vent_now([(v, d, y) for v, d, y, t in rows if t >= end - w], k, min_n, min_dd)
        if nu is not None:
            return nu
    return None


VENT_SPRING_STEP = 0.1  # °C: følerens trin – spredningen på et målt spring regnes aldrig mindre end det


def vent_spring(values: list[float], min_n: int) -> dict[str, Any] | None:
    """Springet i rummets føler, når ventilationen starter (0.77.0): medianen af det, føleren flyttede sig i den første time
    efter hvert start (og det modsatte af, hvad den gjorde efter hvert stop), ud over den jævne virkning. Negativt: føleren
    falder, når ventilationen går i gang – den rører luften rundt, og kold luft ved gulvet eller vinduet når føleren.
    »spring_sikker«: målt ved mindst ``min_n`` start/stop og mindst 2 standardfejl fra nul. None uden målinger."""
    if not values:
        return None
    md = median(values)
    spread = max(1.4826 * median([abs(x - md) for x in values]), VENT_SPRING_STEP)
    return {"spring": round(md, 2), "spring_n": len(values),
            "spring_sikker": len(values) >= min_n and abs(md) >= 2 * spread / len(values) ** 0.5}


def vent_spring_parts(events: list[tuple[float, float, float]]) -> dict[str, Any] | None:
    """Springet i to dele (0.78.0): det, føleren flytter sig, når ventilationen tænder eller slukker (``a``), og for hvert
    hastighedstrin, den skifter (``b``) – spring = a · Δtænd + b · Δhastighed. ``events``: (Δtænd: +1 start, −1 stop, 0 et
    hastighedsskift; Δhastighed: ny − gammel, slukket = 0; det målte spring i den første time).

    Hvorfor to dele: omrøringen følger ikke hastigheden jævnt – målt flytter et skift mellem høj og lav hastighed næsten ikke
    føleren, mens et start/stop flytter den omkring en grad. Talt ens ville hastighedsskiftene trække springet mod nul.
    Mindste kvadrater med én robust runde (en hændelse mere end 3 spredninger fra de andre tages ud). None, når de to dele
    ikke kan skilles ad: ingen start/stop, eller alle hændelser ligger på samme linje (fx kun start/stop på én hastighed) –
    så gælder medianen af start/stop (``vent_spring``), som før."""
    rows = [(float(o), float(v), float(j)) for o, v, j in events]

    def fit(rs: list[tuple[float, float, float]]) -> tuple[float, float, float, float, float, float] | None:
        soo, svv, sov = sum(o * o for o, _v, _j in rs), sum(v * v for _o, v, _j in rs), sum(o * v for o, v, _j in rs)
        det = soo * svv - sov * sov
        if len(rs) < 3 or det <= 1e-6 * max(soo * svv, 1e-9):
            return None
        soj, svj = sum(o * j for o, _v, j in rs), sum(v * j for _o, v, j in rs)
        return (soj * svv - svj * sov) / det, (svj * soo - soj * sov) / det, soo, svv, sov, det

    f = fit(rows)
    if f is None:
        return None
    res = [j - f[0] * o - f[1] * v for o, v, j in rows]
    scale = max(1.4826 * median([abs(x) for x in res]), VENT_SPRING_STEP)
    keep = [r for r, e in zip(rows, res) if abs(e) <= 3 * scale]
    if len(keep) < len(rows) and (f2 := fit(keep)) is not None:
        rows, f = keep, f2
        res = [j - f[0] * o - f[1] * v for o, v, j in rows]
        scale = max(1.4826 * median([abs(x) for x in res]), VENT_SPRING_STEP)
    a_, b_, soo, svv, sov, det = f
    var = scale * scale
    return {"spring_a": round(a_, 3), "spring_b": round(b_, 4), "spring_n": len(rows),
            "spring_cov": [round(var * svv / det, 5), round(-var * sov / det, 6), round(var * soo / det, 7)]}


def spring_at(fit: dict[str, Any] | None, top: float | None, min_n: int) -> tuple[float | None, bool]:
    """Springet i rummets føler ved en start på hastigheden ``top`` – og om det er sikkert (målt ved mindst ``min_n``
    hændelser og mindst 2 standardfejl fra nul). Er de to dele lært (``vent_spring_parts``), lægges de sammen for netop den
    hastighed; ellers gælder det, der er målt ved start/stop (``vent_spring``)."""
    if not fit:
        return None, False
    if fit.get("spring_a") is not None and top is not None:
        caa, cab, cbb = fit["spring_cov"]
        j = fit["spring_a"] + fit["spring_b"] * top
        se = max(caa + 2 * top * cab + top * top * cbb, 0.0) ** 0.5
        return round(j, 2), fit.get("spring_n", 0) >= min_n and abs(j) >= 2 * se
    return fit.get("spring"), bool(fit.get("spring_sikker"))


def vent_helps(k: float, top: float, diff: float, spring: float, hours: float) -> bool:
    """Gavner ventilationen rummet inden for ``hours`` timer (0.77.0)? Det, den højeste tilladte hastighed giver (``k`` pr.
    trin × forskellen til luften ved enheden × tiden), skal være mere end det, føleren springer ned ved start – ellers står
    rummet koldere med ventilationen end uden. Spørgsmålet er det samme, mens den kører: stopper den, kommer springet tilbage."""
    return spring + max(k, 0.0) * top * max(diff, 0.0) * hours > 0


def vent_speed_need(loss: float, rise: float, diff: float, k0: float, k: float) -> float | None:
    """Den hastighed, ventilationen skal køre med: rummet taber ``loss`` °C/t af sig selv (uden luften ved enheden) og skal stige
    ``rise`` °C/t; luften ved enheden er ``diff`` °C varmere end rummet. Koblingen, der skal til, er (loss + rise) / diff pr.
    time pr. °C; uden ventilation er den ``k0``, og hvert hastighedstrin lægger ``k`` til. None, når luften ved enheden ikke er
    varmere end rummet, eller virkningen pr. trin ikke er over nul (så kan ventilationen ikke hjælpe rummet)."""
    if diff <= 0 or k <= 0:
        return None
    return ((loss + rise) / diff - k0) / k


def vent_speed_pick(need: float, cur: int | None, top: int, hyst: float) -> int:
    """Hastighedstrinnet for et behov (decimaltal): op med det samme, ned først når behovet er ``hyst`` trin under det næste
    trin ned – ellers skifter ventilatoren frem og tilbage. Altid 1–``top``."""
    up = math.ceil(need - 1e-9)
    if cur is None or cur <= 0 or up > cur:
        pick = up
    else:
        down = math.ceil(need + hyst - 1e-9)
        pick = down if down < cur else cur
    return max(1, min(int(top), pick))


def power_defrosts(points: list[tuple[float, float]], run_w: float, off_w: float | None = None) -> list[tuple[float, float, float]]:
    """Afrimninger for en luft-luft-varmepumpe uden afrimningsføler, læst af el-effekten: (start, slut, laveste W).

    En afrimning ses som et kort dyk midt i driften. Varmepumpen kører (mindst ``run_w`` i de ti minutter før), effekten
    falder til under halvdelen af det, den lige har trukket, i 1–12 minutter, og den kører videre inden for ti minutter
    bagefter. Et stop, fordi rummet er varmt nok, varer længere eller følges ikke af drift – det tæller ikke. Falder
    effekten helt ned til det, varmepumpen bruger slukket (``off_w``, den laveste effekt der er set), er det en kort
    slukning og ingen afrimning; dyk lige efter hinanden regnes som ét.
    ``points``: (tidspunkt, W) i tidsrækkefølge; regnes på minutgennemsnit, så enkelte udfald ikke bliver til dyk."""
    mins: dict[int, list[float]] = {}
    for t, w in points:
        mins.setdefault(int(t // 60), []).append(w)
    ks = sorted(mins)
    mean = {k: sum(v) / len(v) for k, v in mins.items()}
    low = {k: min(v) for k, v in mins.items()}
    dips: list[list[float]] = []  # [første minut, sidste minut, laveste W]
    i = 0
    while i < len(ks):
        k = ks[i]
        before = sorted(mean[x] for x in ks[max(0, i - 10):i] if k - x <= 10)
        base = before[len(before) // 2] if len(before) >= 5 else 0.0
        if base < run_w or mean[k] >= 0.5 * base:
            i += 1
            continue
        j = i
        while j < len(ks) and mean[ks[j]] < 0.5 * base and ks[j] - k <= 12:
            j += 1
        after = [mean[x] for x in ks[j:j + 10] if x - ks[j - 1] <= 10]
        if ks[j - 1] - k + 1 <= 12 and j < len(ks) and after and max(after) >= run_w:
            lo = min(low[x] for x in ks[i:j])
            if dips and k - dips[-1][1] <= 3:  # lige efter det forrige dyk: samme hændelse
                dips[-1][1], dips[-1][2] = ks[j - 1], min(dips[-1][2], lo)
            else:
                dips.append([k, ks[j - 1], lo])
        i = max(j, i + 1)
    stop = None if off_w is None else off_w + 15.0  # så tæt på slukket-effekten er varmepumpen slukket, ikke i afrimning
    return [(a * 60.0, (b + 1) * 60.0, lo) for a, b, lo in dips if stop is None or lo > stop]


def self_stops(points: list[tuple[float, float]], run_w: float, idle_w: float,
               on_spans: list[tuple[float, float]], changes: list[float]) -> list[tuple[float, float | None]]:
    """Kompressorens egne stop midt i driften, læst af el-effekten: (stop, i gang igen – eller None).

    Varmepumpen kører (mindst ``run_w`` i fire af de seks minutter før), effekten falder til det, den bruger uden
    kompressor (højst ``idle_w``) i mindst et helt minut, og styringen har ikke bedt om det: klimaentiteten stod på varme
    fra ti minutter før til to minutter efter (``on_spans``), og hverken setpunkt, blæser eller tilstand blev ændret de
    sidste fem minutter (``changes``). Det er varmepumpens egen termostat: der er varmt nok ved dens føler til det
    setpunkt, den har fået – og så starter og stopper den selv, indtil setpunktet hæves eller den bliver slukket.
    ``points``: (tidspunkt, W) i tidsrækkefølge; minutter uden målinger holder den sidste værdi."""
    if not points:
        return []
    mins: dict[int, list[float]] = {}
    for t, w in points:
        mins.setdefault(int(t // 60), []).append(w)
    k0, k1 = min(mins), max(mins)
    mean: dict[int, float] = {}
    last = points[0][1]
    for k in range(k0, k1 + 1):
        if k in mins:
            mean[k] = sum(mins[k]) / len(mins[k])
            last = mins[k][-1]
        else:
            mean[k] = last
    out: list[tuple[float, float | None]] = []
    k = k0 + 6
    while k <= k1:
        if mean[k] > idle_w or mean[k - 1] <= idle_w or sum(1 for x in range(k - 6, k) if mean[x] >= run_w) < 4:
            k += 1
            continue
        t = k * 60.0
        j = k
        while j <= k1 and mean[j] < run_w:
            j += 1
        if (any(a <= t - 600 and b >= t + 120 for a, b in on_spans)
                and not any(t - 300 <= c <= t + 60 for c in changes)):
            out.append((t, j * 60.0 if j <= k1 else None))
        k = max(j, k + 1)
    return out


def stop_depth(samples: list[float], keep: int = AIR_STOP_KEEP, min_n: int = AIR_STOP_MIN_N) -> float | None:
    """Dybden: så langt under føleren ved enheden stod setpunktet, da varmepumpen selv stoppede – det næstlaveste af de
    seneste stop (ét skævt stop flytter den ikke). None, til der er set nok."""
    v = sorted(samples[-keep:])
    return round(v[1], 2) if len(v) >= max(2, min_n) else None


def ladder_below(depth: float | None, default: float) -> float:
    """Stigens laveste trin under føleren ved enheden: dybden minus en margen, rundet ned til halve grader – og aldrig
    længere nede end ``default`` (det aftalte tal, til dybden er lært)."""
    if depth is None:
        return default
    return max(0.0, min(default, math.floor((depth - AIR_STOP_MARGIN) * 2 + 1e-9) / 2))


def jet_lift(drops: list[float], keep: int = AIR_LIFT_KEEP) -> float:
    """Løftet: så meget varmere måler en føler, mens varmepumpen kører, fordi dens egen luft rammer den – medianen af
    følerens fald det første kvarter efter de seneste stop. Under ``AIR_LIFT_MIN`` er det almindelig afkøling: 0."""
    v = drops[-keep:]
    if not v:
        return 0.0
    m = float(median(v))
    return round(min(m, AIR_LIFT_MAX), 2) if m >= AIR_LIFT_MIN else 0.0


def jet_share(on: bool, since: float, now: float, settle: float) -> float:
    """Hvor meget af løftet føleren har nu (0–1): det bygges op det første kvarter efter en start og forsvinder det første
    kvarter efter et stop. ``since``: tidspunktet for den seneste start eller det seneste stop."""
    x = min(1.0, max(0.0, (now - since) / settle)) if settle > 0 else 1.0
    return x if on else 1.0 - x


def rest_at_top(on: bool, ref: float | None, top: float, depth: float | None, lift: float,
                need: bool, paused_s: float | None = None) -> tuple[bool, float | None, float | None]:
    """Pause i stedet for varmepumpens egne stop (0.72.0): (pause, grænsen ved føleren, temperaturen den må starte ved).

    Stigens højeste setpunkt er brugerens valg. Er føleren ved enheden nået ``depth`` over det, stopper varmepumpen selv –
    og starter igen efter få minutter, igen og igen. Så holder styringen en rigtig pause i stedet: den slukker lige før
    (``AIR_STOP_NEAR``) og starter først, når der er plads til en lang kørsel – føleren skal være faldet så meget, at den
    også efter varmepumpens eget løft (``lift``) ligger ``AIR_RUN_ROOM`` under grænsen.
    Mangler et rum varme (``need``), begynder ingen pause: stigen går op, og de øverste trin kører videre. Men en pause, der
    er i gang (``paused_s``: sekunder siden den begyndte), holder mindst ``AIR_REST_MIN_OFF`` (0.78.0): et rum, der vipper
    om sin grænse, ophævede ellers pausen et kvarter senere, og varmepumpen startede efter en halv time – til en kort
    kørsel. Varmen er den samme (grænsen ved enheden bestemmer, hvor meget den kan aflevere); starterne bliver færre. Er
    føleren faldet til startgrænsen, må den starte før. Uden lært dybde eller føler ved enheden kendes grænsen ikke – så
    styres der som før."""
    if ref is None or depth is None:
        return False, None, None
    limit = round(top + depth - AIR_STOP_NEAR, 2)
    start = round(limit - lift - AIR_RUN_ROOM, 2)
    if on:
        return (not need and ref >= limit - 1e-9), limit, start
    if ref <= start + 1e-9:
        return False, limit, start
    if need:
        return (paused_s is not None and paused_s < AIR_REST_MIN_OFF), limit, start
    return True, limit, start


def block_too_close(now: float, starts: list[float], min_s: float = AIR_PRE_BLOCK_MIN) -> float | None:
    """Den kommende blokering, når en start nu ikke når en rigtig kørsel, før varmepumpen skal slukkes igen (0.78.0: mindre
    end ``min_s`` sekunder væk) – ellers None. ``starts``: tidspunkterne, hvor blokeringer begynder."""
    nb = min((float(x) for x in starts if x > now), default=None)
    return nb if nb is not None and nb - now < min_s else None


def split_label(label: str) -> tuple[str, float, str, str | None] | None:
    """Et trins navn delt op: »HighMid +0.5|vent til@0« → (blæser, setpunkt over gulvet, ventilation, ude-bånd)."""
    core, _, band = label.partition("@")
    core, _, vent = core.partition("|")
    fan, sep, off = core.rpartition(" +")
    try:
        return (fan, float(off), f"|{vent}" if vent else "", band or None) if sep else None
    except ValueError:
        return None


def _between(pts: dict[float, float], x: float) -> float | None:
    """Værdien ved ``x`` mellem de nærmeste kendte punkter (lineært; uden for området den nærmeste)."""
    if not pts:
        return None
    ks = sorted(pts)
    if x <= ks[0]:
        return pts[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if x <= b:
            return pts[a] + (pts[b] - pts[a]) * (x - a) / (b - a) if b > a else pts[b]
    return pts[ks[-1]]


def w_key(fan: str, setpoint: float, band: str | None = None) -> str:
    """Nøglen for et trins forbrug: blæser og niveau (»HighMid|0.5«), evt. med udebåndet (»HighMid|0.5@0«).

    0.89.1: ``setpoint`` er trinnets niveau – setpunktets afstand til føleren ved enheden, som stigens trin er navngivet
    efter. Stigen flytter setpunkterne med føleren (0.72.0), så et fast setpunkt er ikke længere ét trin: forbruget på
    »22,0 °C« blandede timer med setpunktet over og under føleren, og et setpunkt, stigen ikke havde stået på før, var
    aldrig lært. Det følgende er historien bag 0.52.0 (pr. blæser og setpunkt), da setpunkterne lå fast:

    Brugeren 30/11-2026: »find en løsning der er datadrevet«. 14 døgns målinger af en luft-luft-varmepumpe: blæser og
    setpunkt forklarede forbruget lige så godt som blæser og setpunktets afstand til føleren (51 % mod 50 % af variationen),
    men med langt færre celler – og afstanden var størst lige efter en start, hvor der næsten aldrig blev lært. Så et trin er
    det, brugeren ser: en blæser på en temperatur."""
    return f"{fan}|{float(setpoint):.1f}" + (f"@{band}" if band is not None else "")


def w_own(w: dict[str, float], n: dict[str, int], fan: str, setpoint: float,
          band: str | None = None) -> tuple[float | None, str | None, int]:
    """Et trins forbrug (W), kilden og antal målinger: kun trinnets egne målinger – i udebåndet, ellers ved alle
    udetemperaturer – og først med mindst W_MIN_N målinger. Intet lånes fra andre blæsere eller temperaturer (det ville være
    et gæt); mangler tallet, er trinnet ikke lært endnu (None)."""
    for k in ([w_key(fan, setpoint, band)] if band is not None else []) + [w_key(fan, setpoint)]:
        if w.get(k) is not None and int(n.get(k) or 0) >= W_MIN_N:
            return float(w[k]), "trin", int(n[k])
    return None, None, int(n.get(w_key(fan, setpoint)) or 0)


def w_count(n: dict[str, int], key: str, add: int = 1) -> dict[str, int]:
    """Antal målinger bag et trins forbrug (til ``w_own`` og kortet)."""
    return {**n, key: int(n.get(key) or 0) + add}


def eff_lookup(eff: dict[str, list[float]], fan: str, off: float, vkey: str = "", band: str | None = None,
               fans: set[str] | None = None) -> tuple[float | None, str | None, int]:
    """Et trins virkning (°C pr. kWh el), hvor tallet kommer fra, og hvor mange kvarterer det bygger på.

    Rækkefølge: trinnets egne målinger (med ventilationens tilstand; i udebåndet, ellers alle) → »delt«: samme setpunkt
    over gulvet med andre blæsere (samme ventilation; i udebåndet, ellers alle; til sidst uanset ventilation) → »skøn«
    mellem de nærmeste lærte setpunkter. Hvert led kræver EFF_MIN_N kvarterer."""
    own = f"{fan} +{off:.1f}{vkey}"
    for k in ([f"{own}@{band}"] if band is not None else []) + [own]:
        if (v := eff_per_kwh(eff, k)) is not None:
            return v, "trin", int(eff[k][2])
    # summer pr. (setpunkt, ventilation, i udebåndet?) over blæserne
    per: dict[tuple[float, str, bool], list[float]] = {}
    for k, v in eff.items():
        s = split_label(k)
        if s is None or (fans is not None and s[0] not in fans) or not (s[3] is None or s[3] == band):
            continue
        acc = per.setdefault((s[1], s[2], s[3] is not None), [0.0, 0.0, 0.0])
        acc[0], acc[1], acc[2] = acc[0] + v[0], acc[1] + v[1], acc[2] + v[2]

    def val(keys: list[tuple[float, str, bool]]) -> tuple[float, int] | None:
        g = sum(per[k][0] for k in keys if k in per)
        e = sum(per[k][1] for k in keys if k in per)
        n = sum(per[k][2] for k in keys if k in per)
        return (g / e, int(n)) if n >= EFF_MIN_N and e > 0 else None

    o = round(off, 1)
    vents = sorted({k[1] for k in per})
    for keys in ([(o, vkey, True)], [(o, vkey, False)], [(o, v, False) for v in vents]):
        if (r := val(keys)) is not None:
            return r[0], "delt", r[1]
    pts = {x: r[0] for x in sorted({k[0] for k in per}) if (r := val([(x, v, False) for v in vents])) is not None}
    est = _between(pts, o)
    return (est, "skøn", 0) if est is not None else (None, None, 0)

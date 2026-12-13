"""Kalibrering: regner husets og varmepumpens tal ud af målte timer.

Rene funktioner uden Home Assistant, så de kan testes med kunstige data.

En time (``Hour``) indeholder det, der er målt i den time:
  q        varme leveret, kWh (= gennemsnitlig kW)
  e        el brugt, kWh
  t_out    udetemperatur, middel
  t_in     indetemperatur (snit af rummene), middel
  t_flow   fremløb, middel (valgfri)
  t_ret    retur, middel (valgfri)
  comp     minutter kompressoren kørte (valgfri, fra opsamleren)
  dhw      minutter med varmt vand (valgfri)
  defrost  antal afrimninger der startede (valgfri)

Alle tal kommer ud som ``Fit`` med værdi, datagrundlag (n), hvor godt det
passer (r2), og hvilket udetemperatur-område det er målt i. Er der for få
data, bruges ``source="fallback"`` og værdien er None – så må kalderen bruge
sidste gode værdi eller en standard.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import deque
from dataclasses import dataclass, field
from math import exp, floor, sqrt
from statistics import median
from typing import Any

from .const import (
    AIR_RUN_KWH,
    OFF_MIN_WINDOWS,
    OUT_FACTOR_RANGE,
    OUT_GAIN_MIN_T,
    OUT_GAIN_PRIOR,
    OUT_GAIN_PRIOR_SE,
    OUT_GAIN_RANGE,
    OUT_GAIN_ROOM_SE_MIN,
    OUT_GAIN_SE_INFLATE,
    ROOM_SUN_MIN_HOURS,
    SUN_MIN_T,
    SUN_ROOM_MAX,
    WIND_ROOM_COVER,
    WIND_ROOM_MAX,
    WIND_ROOM_MIN_T,
    WIND_ROOM_SHARE,
)


DEFAULT_GROUND = 9.0  # jordtemperatur i ca. 1–2 m dybde, °C


@dataclass
class Hour:
    ts: int  # unix-sekunder, timens start (UTC)
    q: float | None = None
    e: float | None = None
    t_out: float | None = None
    t_in: float | None = None
    t_flow: float | None = None
    t_ret: float | None = None
    comp: float | None = None
    dhw: float | None = None
    defrost: float | None = None
    wind: float | None = None  # m/s, middel
    wind_u: float | None = None  # vindvektor øst-vest (m/s), til middelretning
    wind_v: float | None = None  # vindvektor nord-syd (m/s)
    cloud: float | None = None  # skydække %, middel
    uv: float | None = None  # UV-indeks, middel (> 0 = dagslys)
    humidity: float | None = None  # relativ luftfugtighed ude, % (styrer afrimning)
    t_plant: float | None = None  # varmecentralens rumtemperatur (uopvarmet kælder/teknikrum), °C
    q_src: str | None = None  # »rør«: ``q`` er rørfølernes varme uden varmt vand (0.62.0); None: varmemåleren (med varmt vand)


@dataclass
class Fit:
    value: float | None
    n: int = 0
    r2: float | None = None
    rmse: float | None = None
    t_out_min: float | None = None
    t_out_max: float | None = None
    source: str = "fallback"  # fit | fallback
    extra: dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "n": self.n,
            "r2": self.r2,
            "rmse": self.rmse,
            "t_out_min": self.t_out_min,
            "t_out_max": self.t_out_max,
            "source": self.source,
            "extra": self.extra,
            "note": self.note,
        }


# Grænser for hvornår en måling er brugbar
MIN_COMP_FULL = 45.0  # minutter kompressor for "fuld driftstime"
MAX_FLOW_SPACE_HEATING = 40.0  # over det er det typisk varmt vand
COP_LIMITS = (1.0, 7.5)  # timer udenfor er målefejl
MIN_Q_NO_COMP = 2.5  # kWh: fuld driftstime, når kompressordata mangler
PRIOR_COP_PER_K_FLOW = -0.08  # ca. −2,5 % pr. grad fremløb ved COP ~3,2
COP_REF_KW = 4.0  # effekten, COP-modellens værdi står ved – og den, et utydeligt effektled holdes fast ved


# ---------------------------------------------------------------- hjælpere
def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    i = (len(s) - 1) * q
    lo, hi = int(i), min(int(i) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (i - lo)


def theil_sen(x: list[float], y: list[float]) -> tuple[float, float] | None:
    """Robust linje y = a + b·x (median af alle hældninger)."""
    n = len(x)
    if n < 3:
        return None
    slopes = [
        (y[j] - y[i]) / (x[j] - x[i])
        for i in range(n)
        for j in range(i + 1, n)
        if abs(x[j] - x[i]) > 1e-9
    ]
    if not slopes:
        return None
    b = median(slopes)
    a = median(yi - b * xi for xi, yi in zip(x, y))
    return a, b


def _r2_rmse(y: list[float], pred: list[float]) -> tuple[float | None, float | None]:
    if len(y) < 2:
        return None, None
    my = sum(y) / len(y)
    ss = sum((v - my) ** 2 for v in y)
    se = sum((v - p) ** 2 for v, p in zip(y, pred))
    return (1 - se / ss if ss > 0 else None), sqrt(se / len(y))


def ols(rows: list[list[float]], y: list[float]) -> tuple[list[float], list[float]] | None:
    """Mindste kvadraters metode med standardfejl. rows = [[1, x1, x2..], ...]."""
    n, k = len(rows), len(rows[0]) if rows else 0
    if n <= k:
        return None
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    xty = [sum(r[i] * v for r, v in zip(rows, y)) for i in range(k)]
    inv = _invert(xtx)
    if inv is None:
        return None
    beta = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    res = [v - sum(b * x for b, x in zip(beta, r)) for r, v in zip(rows, y)]
    s2 = sum(r * r for r in res) / (n - k)
    se = [sqrt(max(inv[i][i] * s2, 0.0)) for i in range(k)]
    return beta, se


def wls_cluster(rows: list[list[float]], y: list[float], w: list[float], cluster: list[Any]) -> tuple[list[float], list[float]] | None:
    """Vægtet mindste kvadrater med standardfejl, der tager højde for at målinger
    i samme klynge (fx samme kompressorkørsel) ikke er uafhængige."""
    res = wls_cluster_cov(rows, y, w, cluster)
    return None if res is None else (res[0], [sqrt(max(res[1][i][i], 0.0)) for i in range(len(res[0]))])


def wls_cluster_cov(rows: list[list[float]], y: list[float], w: list[float], cluster: list[Any]) -> tuple[list[float], list[list[float]]] | None:
    """Som ``wls_cluster``, men med hele kovariansen – til usikkerheden på en sum af led (fx COP ved et bestemt driftspunkt)."""
    k = len(rows[0]) if rows else 0
    if len(rows) <= k:
        return None
    xtwx = [[sum(wi * r[i] * r[j] for r, wi in zip(rows, w)) for j in range(k)] for i in range(k)]
    xtwy = [sum(wi * r[i] * v for r, v, wi in zip(rows, y, w)) for i in range(k)]
    inv = _invert(xtwx)
    if inv is None:
        return None
    beta = [sum(inv[i][j] * xtwy[j] for j in range(k)) for i in range(k)]
    groups: dict[Any, list[float]] = {}
    for r, v, wi, g in zip(rows, y, w, cluster):
        e = v - sum(b * x for b, x in zip(beta, r))
        acc = groups.setdefault(g, [0.0] * k)
        for i in range(k):
            acc[i] += wi * r[i] * e
    meat = [[sum(u[i] * u[j] for u in groups.values()) for j in range(k)] for i in range(k)]
    g = len(groups)
    corr = g / (g - 1) if g > 1 else 1.0
    cov = [[corr * sum(inv[i][a] * meat[a][b] * inv[b][j] for a in range(k) for b in range(k)) for j in range(k)] for i in range(k)]
    return beta, cov


def _invert(m: list[list[float]]) -> list[list[float]] | None:
    n = len(m)
    a = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-12:
            return None
        a[c], a[p] = a[p], a[c]
        pv = a[c][c]
        a[c] = [v / pv for v in a[c]]
        for r in range(n):
            if r != c:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [row[n:] for row in a]


def _range(vals: list[float]) -> tuple[float | None, float | None]:
    return (round(min(vals), 1), round(max(vals), 1)) if vals else (None, None)


def _space_heating(h: Hour, need_full: bool = True) -> bool:
    """Ren rumopvarmning: kompressoren kørte (næsten) hele timen, ikke varmt vand."""
    if h.dhw is not None and h.dhw > 0:
        return False
    if h.dhw is None and h.t_flow is not None and h.t_flow > MAX_FLOW_SPACE_HEATING:
        return False
    if need_full and h.comp is not None and h.comp < MIN_COMP_FULL:
        return False
    # Uden kompressordata (fx før opsamlingen startede) kan opstartstimer ikke
    # skilles fra: kræv så så meget varme, at det må have været en fuld time.
    if need_full and h.comp is None and (h.q is None or h.q < MIN_Q_NO_COMP):
        return False
    return True


# ---------------------------------------------------------------- varmetab
def fit_heat_loss(hours: list[Hour], block_hours: int = 48, min_blocks: int = 8, min_spread: float = 4.0,
                  plant_w_k: float = 0.0, ground: float = DEFAULT_GROUND) -> Fit:
    """Husets varmetab H (W/K) og gratis varme G (W) fra blokke af 48 timer.

    Gennemsnitlig varmeeffekt = H·(inde − ude) − G. Blokke på 48 timer,
    fordi gulvet gemmer varme fra dag til dag. Timer med varmt vand trækkes
    fra, når opsamleren ved hvornår der blev lavet varmt vand.

    Varmecentral (uopvarmet rum med installationen): dens tab til jorden,
    ``plant_w_k``·(rum − jord), er spildvarme fra installationen. Varmemåleren
    tæller det med, så det trækkes fra, før husets eget varmetab fittes.
    Tabet er fast (fra rummets opbygning). Med få data kan det ikke skilles
    fra husets tab, fordi begge følger udetemperaturen.
    """
    plant_known = [h.t_plant for h in hours if h.t_plant is not None]
    t_plant_typical = median(plant_known) if plant_known else None
    # Mangler indetemperaturen (fx før rumfølerne fik statistik), bruges husets
    # typiske indetemperatur – huset holdes tæt på den samme temperatur.
    known = [h.t_in for h in hours if h.t_in is not None]
    t_in_typical = median(known) if known else None
    blocks: dict[int, list[Hour]] = {}
    assumed = 0
    for h in hours:
        if h.q is None or h.t_out is None:
            continue
        if h.t_in is None:
            if t_in_typical is None:
                continue
            h = Hour(**{**h.__dict__, "t_in": t_in_typical})
            assumed += 1
        blocks.setdefault(h.ts // (block_hours * 3600), []).append(h)
    x: list[float] = []
    y: list[float] = []
    touts: list[float] = []
    plant_kw: list[float] = []
    plant_t: list[float] = []
    dhw_corrected = 0
    for hs in blocks.values():
        if len(hs) < block_hours * 0.9:
            continue
        clean = [h for h in hs if not (h.dhw is not None and h.dhw > 0)]
        dhw_corrected += len(hs) - len(clean)
        if len(clean) < len(hs) * 0.7:
            continue
        tp = [h.t_plant if h.t_plant is not None else t_plant_typical for h in hs]
        tp_mean = sum(tp) / len(tp) if plant_w_k > 0 and None not in tp else None
        loss_kw = plant_w_k / 1000 * (tp_mean - ground) if tp_mean is not None else 0.0
        x.append(sum(h.t_in - h.t_out for h in hs) / len(hs))
        y.append(sum(max(h.q or 0.0, 0.0) for h in clean) / len(clean) - loss_kw)
        touts.append(sum(h.t_out for h in hs) / len(hs))
        plant_kw.append(loss_kw)
        if tp_mean is not None:
            plant_t.append(tp_mean)
    lo, hi = _range(touts)
    if len(x) < min_blocks or (max(x) - min(x) if x else 0) < min_spread:
        return Fit(None, len(x), t_out_min=lo, t_out_max=hi, note="for få blokke eller for lille spredning i udetemperatur")
    ab = theil_sen(x, y)
    if ab is None or ab[1] <= 0:
        return Fit(None, len(x), t_out_min=lo, t_out_max=hi, note="ingen sammenhæng mellem varme og temperaturforskel")
    a, b = ab
    r2, rmse = _r2_rmse(y, [a + b * v for v in x])
    return Fit(
        round(b * 1000, 1), len(x), r2, rmse and round(rmse, 3), lo, hi, "fit",
        {"gains_w": round(-a * 1000, 0), "block_hours": block_hours, "dhw_hours_removed": dhw_corrected,
         "hours_with_assumed_indoor": assumed, "indoor_assumed": round(t_in_typical, 1) if t_in_typical else None,
         **({"plant_room_w_k": plant_w_k, "ground_temp": ground,
             "plant_room_temp": round(sum(plant_t) / len(plant_t), 1),
             "plant_room_loss_kwh_day": round(24 * sum(plant_kw) / len(plant_kw), 2),
             "plant_room_free_fit": _plant_free_fit(x, [yy + pk for yy, pk in zip(y, plant_kw)], plant_t, ground)}
            if plant_t else {})},
    )


def _plant_free_fit(x: list[float], y: list[float], tp: list[float], ground: float) -> dict[str, Any]:
    """Kun til diagnose: husets og varmecentralens tab fittet frit (mindste kvadraters metode).

    Bruges først, når der er nok data: mange blokke, frost og varmecentralen svinger
    uafhængigt af udetemperaturen (lav korrelation med husets temperaturforskel).
    """
    n = len(x)
    z = [t - ground for t in tp]
    if n < 4 or len(z) != n:
        return {"n": n, "usable": False, "note": "for få blokke"}
    mx, mz, my = sum(x) / n, sum(z) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    szz = sum((c - mz) ** 2 for c in z)
    sxz = sum((a - mx) * (c - mz) for a, c in zip(x, z))
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    szy = sum((c - mz) * (b - my) for c, b in zip(z, y))
    corr = sxz / (sxx * szz) ** 0.5 if sxx > 0 and szz > 0 else None
    det = sxx * szz - sxz ** 2
    spread = max(tp) - min(tp)
    if det <= 1e-9:
        return {"n": n, "usable": False, "correlation": corr and round(corr, 2), "note": "varmecentralen svinger ikke nok"}
    bh = (szz * sxy - sxz * szy) / det
    bz = (sxx * szy - sxz * sxy) / det
    usable = n >= 40 and spread >= 3 and corr is not None and abs(corr) < 0.7 and 0 <= bz * 1000 <= 40
    return {"n": n, "house_w_k": round(bh * 1000, 1), "plant_room_w_k": round(bz * 1000, 1),
            "correlation": corr and round(corr, 2), "plant_spread_k": round(spread, 1), "usable": usable,
            "note": "kan bruges" if usable else "kun diagnose: kræver ≥ 40 blokke, ≥ 3 K spredning og |korrelation| < 0,7"}


# ---------------------------------------------------------------- COP
# ---------------------------------------------------------------- gulvets afgivelse
def fit_emission(hours: list[Hour], min_n: int = 20) -> Fit:
    """K = varme ÷ (fremløb − rum) i timer med ren rumopvarmning (kW pr. grad).

    Værdien er 25 %-fraktilen (den forsigtige ende: gulvet tager varme
    lettere imod, når det er koldt efter en pause).
    """
    ks, touts, kw = [], [], []
    for h in hours:
        if None in (h.q, h.t_flow, h.t_in, h.t_out) or h.q < 1.5 or not _space_heating(h):
            continue
        d = h.t_flow - h.t_in
        if d <= 5:
            continue
        ks.append(h.q / d)
        touts.append(h.t_out)
        if h.t_ret is not None and (h.t_flow + h.t_ret) / 2 - h.t_in > 3:
            kw.append(h.q / ((h.t_flow + h.t_ret) / 2 - h.t_in))
    lo, hi = _range(touts)
    if len(ks) < min_n:
        return Fit(None, len(ks), t_out_min=lo, t_out_max=hi, note="for få driftstimer med fremløb")
    return Fit(
        round(quantile(ks, 0.25), 3), len(ks), None, None, lo, hi, "fit",
        {"median": round(median(ks), 3), "p75": round(quantile(ks, 0.75), 3),
         "median_water_mean": round(median(kw), 3) if kw else None,
         "value_is": "25 %-fraktil af varme ÷ (fremløb − rum)"},
    )


# ---------------------------------------------------------------- effekt
LOW_POWER_N = 3  # så mange hele timer skal varmepumpen have holdt en effekt, før den regnes for stabil


def fit_power(hours: list[Hour], min_n: int = 20) -> tuple[Fit, Fit]:
    """Maks. effekt (90 %-fraktil af fulde driftstimer) og laveste stabile effekt.

    Laveste stabile effekt (0.73.0) er den laveste effekt, kompressoren har holdt i hele timer med ren rumvarme: den
    ``LOW_POWER_N``. laveste time, så en enkelt eller to timer (en målefejl, et udfald) ikke bestemmer. Timer med afrimning
    eller en umulig COP tæller ikke. Det er en måling af, hvad varmepumpen kan – ikke af, hvordan den plejer at blive kørt.
    Før var tallet 10 %-fraktilen af de hele timer: den fulgte styringens egen drift. Kørte styringen aldrig lavt, steg
    tallet – og med det planens mindste portion og det rolige område – selv om varmepumpen kunne gå meget længere ned."""
    full = [h for h in hours if h.q is not None and h.q > 0.3 and _space_heating(h)
            and (h.comp is None or h.comp >= 55)]
    q = [h.q for h in full]
    lo, hi = _range([h.t_out for h in full if h.t_out is not None])
    if len(q) < min_n:
        f = Fit(None, len(q), t_out_min=lo, t_out_max=hi, note="for få fulde driftstimer")
        return f, Fit(None, len(q), t_out_min=lo, t_out_max=hi, note=f.note)
    pmax = Fit(round(quantile(q, 0.9), 2), len(q), None, None, lo, hi, "fit", {"value_is": "90 %-fraktil af varme i fulde driftstimer"})
    # Laveste effekt kræver kompressordata – ellers kan en halv driftstime ligne lav effekt
    known = [h for h in full if h.comp is not None]
    if len(known) < min_n:
        return pmax, Fit(None, len(known), t_out_min=lo, t_out_max=hi, note="for få timer med kompressordata")
    qk = [h.q for h in known]
    klo, khi = _range([h.t_out for h in known if h.t_out is not None])
    low = sorted((h for h in known if not (h.defrost and h.defrost > 0)
                  and (h.e is None or (h.e > 0 and COP_LIMITS[0] <= h.q / h.e <= COP_LIMITS[1]))), key=lambda h: h.q)
    if len(low) < min_n:
        return pmax, Fit(None, len(low), t_out_min=klo, t_out_max=khi, note="for få hele timer uden afrimning")
    at = low[LOW_POWER_N - 1]
    pmin = Fit(round(at.q, 2), len(low), None, None, klo, khi, "fit",
               {"el_kw": round(at.e, 2) if at.e is not None else None, "typisk_lav_kw": round(quantile(qk, 0.1), 2),
                "value_is": f"den laveste effekt, kompressoren har holdt i mindst {LOW_POWER_N} hele timer med ren rumvarme"})
    return pmax, pmin


# ---------------------------------------------------------------- lært fremløb
def fit_flow(hours: list[Hour], min_n: int = 24, min_spread: float = 3.0,
             skip: list[tuple[float, float | None]] | None = None) -> Fit:
    """Det fremløb, huset selv har brugt til rumvarme: fremløb = værdi (ved 0 °C ude) + hældning·ude.

    Kun timer med ren rumopvarmning (kompressoren kørte hele timen, ikke varmt vand). Planen bruger det som
    loft for fremløbet (lavt og jævnt) – modellens egen linje lært af målinger.

    ``skip``: perioder (fra, til – til = None: stadig), hvor styringen selv satte fremløbet. De timer tæller ikke med:
    en linje lært af dem er styringens eget ekko, og loftet falder lidt for hver kalibrering (25/11-2026: 35,4 → 34,4 °C
    ved 0 °C ude på to døgn, mens et rum lå under sit gulv). Er der for få timer tilbage, beholdes den seneste værdi.
    """
    own = list(skip or [])
    s0 = [h for h in hours if h.t_flow is not None and h.t_out is not None and _space_heating(h)]
    s = [h for h in s0 if not any(a < h.ts + 3600 and (b is None or b > h.ts) for a, b in own)]
    left_out = len(s0) - len(s)
    x = [h.t_out for h in s]
    y = [h.t_flow for h in s]
    lo, hi = _range(x)
    if len(s) < min_n or (max(x) - min(x) if x else 0) < min_spread:
        return Fit(None, len(s), t_out_min=lo, t_out_max=hi,
                   note=("for få timer uden egen styring af fremløbet – den seneste værdi beholdes" if left_out
                         else "for få timer eller for lille spredning i udetemperatur"))
    ab = theil_sen(x, y)
    if ab is None:
        return Fit(None, len(s), t_out_min=lo, t_out_max=hi, note="kunne ikke tilpasses")
    a, b = ab
    r2, rmse = _r2_rmse(y, [a + b * v for v in x])
    extra: dict[str, Any] = {"slope": round(b, 3), "formula": "fremløb = værdi + hældning·ude (målt ved ren rumvarme)"}
    if left_out:
        extra["own_control_hours_left_out"] = left_out  # timer med styringens eget fremløb, der ikke tæller med
    return Fit(round(a, 2), len(s), r2, rmse and round(rmse, 2), lo, hi, "fit", extra)


# ---------------------------------------------------------------- gulvet som lager
FLOOR_C = (0.5, 0.75, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 14.0, 20.0, 30.0)  # kWh varme pr. °C
FLOOR_H = (0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.8, 1.0, 1.5, 2.0)  # kW pr. °C
FLOOR_KP = (0.3, 4.0)  # °C fremløb pr. kW straks: uden for det er tilpasningen ikke fysisk
FLOOR_WARMUP_H = 48  # så mange timer skal gulvets tilstand have at bygge sig op i, før en time tæller
FLOOR_BETTER = 0.9  # lageret skal ramme fremløbet mindst så meget bedre end ligevægtsformlen (typisk fejl)
FLOOR_MAX_N = 150  # de seneste så mange fulde driftstimer bruges: anlægget, som det står nu (pumper, ventiler, følere)


def floor_series(hours: list[Hour]) -> tuple[list[float], list[bool], list[Hour | None]]:
    """Rumvarmen time for time uden huller (kWh, uden varmt vand), om timen er kendt, og timens måling (None i et hul)."""
    by = {h.ts: h for h in hours}
    if not by:
        return [], [], []
    q: list[float] = []
    known: list[bool] = []
    rows: list[Hour | None] = []
    for ts in range(min(by), max(by) + 1, 3600):
        h = by.get(ts)
        v = None if h is None or h.q is None else max(h.q, 0.0)
        if v is not None and h is not None and h.q_src != "rør" and h.dhw:
            v *= 1 - min(h.dhw, 60.0) / 60  # varmemåleren tæller varmt vand med: den del går ikke i gulvet
        q.append(v or 0.0)
        known.append(v is not None)
        rows.append(h)
    return q, known, rows


def floor_mid(q: list[float], c: float, h: float) -> list[float]:
    """Gulvets temperatur over rummet midt i hver time (°C), når det får ``q`` kWh varme pr. time: et lager med
    kapaciteten ``c`` (kWh pr. °C), der afgiver ``h`` kW pr. °C, det er varmere end rummet. Begynder ved 0."""
    k, k2 = exp(-h / c), exp(-h / (2 * c))
    out, x = [], 0.0
    for v in q:
        u = v / h
        out.append(u + (x - u) * k2)
        x = u + (x - u) * k
    return out


def fit_floor(hours: list[Hour], min_n: int = 60) -> Fit:
    """Gulvet som lager (0.70.0): fremløb = rum + gulvets temperatur over rummet + kp · effekt.

    Varmen lægges i gulvet, og fremløbet følger gulvets temperatur – ikke timens effekt alene. Ligevægtsformlen (fremløb =
    rum + effekt ÷ afgivelse) passer kun på lange, rolige kørsler: en kraftig time mod et koldt gulv får et alt for højt
    fremløb, en lang kørsel et for lavt. Her læres tre tal af husets egne fulde driftstimer:
    - ``c``: gulvets varmekapacitet (kWh varme pr. °C)
    - ``h``: gulvets afgivelse til rummet (kW pr. °C, gulvet er varmere end rummet)
    - ``kp``: °C fremløb pr. kW i timen selv (vandets løft over varmepumpen + rørenes overgang til gulvet)
    Gulvets temperatur regnes time for time af al den varme, det har fået; ``c`` og ``h`` findes ved at prøve et net af
    værdier og forfine omkring det bedste, ``kp`` ved mindste kvadrater – på de seneste ``FLOOR_MAX_N`` fulde timer, så
    tallene følger anlægget, som det står nu. De bruges kun, når de rammer det målte fremløb tydeligt bedre end
    ligevægtsformlen (``FLOOR_BETTER``) – ellers er der intet lager at se i målingerne (værdien 0), og planen regner som
    før. Med for få fulde timer beholdes de tal, der er lært."""
    q, known, rows = floor_series(hours)
    pts: list[int] = []
    gap = FLOOR_WARMUP_H  # timer siden sidste hul (begyndelsen tæller som et hul)
    for i, h in enumerate(rows):
        gap = gap - 1 if known[i] else FLOOR_WARMUP_H
        if (gap <= 0 and h is not None and None not in (h.q, h.t_flow, h.t_in, h.t_out) and h.q >= 1.5 and _space_heating(h)
                and (h.comp is None or h.comp >= 55) and h.t_flow - h.t_in > 3):
            pts.append(i)
    pts = pts[-FLOOR_MAX_N:]
    lo, hi = _range([rows[i].t_out for i in pts])  # type: ignore[union-attr]
    if len(pts) < min_n:
        return Fit(None, len(pts), t_out_min=lo, t_out_max=hi, note="for få fulde driftstimer med fremløb og rumtemperatur")
    y = [rows[i].t_flow - rows[i].t_in for i in pts]  # type: ignore[union-attr,operator]
    p = [q[i] for i in pts]
    spp = sum(v * v for v in p)

    def err(c: float, h: float) -> tuple[float, float]:
        x = floor_mid(q, c, h)
        kp = sum((yy - x[i]) * v for yy, i, v in zip(y, pts, p)) / spp
        return sqrt(sum((yy - x[i] - kp * v) ** 2 for yy, i, v in zip(y, pts, p)) / len(pts)), kp

    best: tuple[float, float, float, float] | None = None  # (fejl, c, h, kp)

    def look(cs: tuple[float, ...] | list[float], hs: tuple[float, ...] | list[float]) -> None:
        nonlocal best
        for c in cs:
            for h in hs:
                e, kp = err(c, h)
                if FLOOR_KP[0] <= kp <= FLOOR_KP[1] and (best is None or e < best[0] - 1e-9):
                    best = (e, c, h, kp)

    look(FLOOR_C, FLOOR_H)
    if best is not None:
        for step in (1.2, 1.08):  # forfin omkring det bedste
            _e, c0, h0, _kp = best
            look([c0 / step, c0, c0 * step], [h0 / step, h0, h0 * step])
    # Ligevægtsformlen på de samme timer: fremløb − rum = effekt ÷ afgivelse
    k_ss = sum(yy * v for yy, v in zip(y, p)) / spp
    e_ss = sqrt(sum((yy - k_ss * v) ** 2 for yy, v in zip(y, p)) / len(pts))
    if best is None or best[0] > FLOOR_BETTER * e_ss:
        # Et svar, ikke en mangel: 0 = intet lager at se (fx radiatorer) – planen regner fremløbet som i ligevægt
        return Fit(0.0, len(pts), None, round(e_ss, 2), lo, hi, "fit",
                   {"rmse_steady": round(e_ss, 2), "steady_k_per_kw": round(k_ss, 2),
                    "value_is": "0 = intet lager at se i målingerne: fremløbet regnes som i ligevægt"},
                   "gulvets lager kan ikke ses i målingerne: fremløbet følger effekten lige så godt")
    e, c, h, kp = best
    return Fit(round(c, 2), len(pts), None, round(e, 2), lo, hi, "fit",
               {"c": round(c, 3), "h": round(h, 3), "kp": round(kp, 3), "tau_h": round(c / h, 1), "rmse_steady": round(e_ss, 2),
                "steady_k_per_kw": round(k_ss, 2), "value_is": "gulvets varmekapacitet (kWh varme pr. °C)",
                "formula": "fremløb = rum + gulvets temperatur over rummet + kp·effekt(kW); gulvet: c·dT/dt = varme − h·T"})


# ---------------------------------------------------------------- afrimning
DEFROST_BANDS = (0.0, 3.0, 6.0)  # udetemperaturens bånd til afrimningsstatistikken (°C)
FROST_MIN_KWH = 20.0  # så meget varme skal et bånd have, før dets afrimninger pr. kWh bruges


def fit_defrost(hours: list[Hour], min_comp_hours: float = 10.0) -> Fit:
    """Afrimninger pr. kompressortime, i alt og fordelt på ude og effekt – og pr. kWh varme for hvert udebånd
    (``per_kwh``: båndets middel-ude, afrimninger pr. kWh varme og varmen, det bygger på), som planen bruger til rimens
    pris (``frost_points``)."""
    s = [h for h in hours if h.comp is not None and h.comp > 0 and h.defrost is not None and h.t_out is not None]
    comp_h = sum(h.comp for h in s) / 60
    lo, hi = _range([h.t_out for h in s])
    if comp_h < min_comp_hours:
        return Fit(None, len(s), t_out_min=lo, t_out_max=hi, note="for få kompressortimer med afrimningsdata")
    bins: dict[str, list[float]] = {}
    for h in s:
        tb = "under 0" if h.t_out < 0 else "0–3" if h.t_out < 3 else "3–6" if h.t_out < 6 else "over 6"
        pb = "lav" if (h.q or 0) < 3.5 else "høj"
        b = bins.setdefault(f"{tb} °C, {pb} effekt", [0.0, 0.0])
        b[0] += h.comp / 60
        b[1] += h.defrost
    # Pr. kWh varme: rimen følger varmen, der hentes ud af luften – ikke klokken. Kun timer med målt varme.
    kb: dict[int, list[float]] = {}
    for h in s:
        if h.q is None or h.q <= 0:
            continue
        b = kb.setdefault(sum(1 for x in DEFROST_BANDS if h.t_out >= x), [0.0, 0.0, 0.0])
        b[0] += h.q
        b[1] += h.defrost
        b[2] += h.t_out * h.q
    per_kwh = [{"t_out": round(v[2] / v[0], 1), "per_kwh": round(v[1] / v[0], 3), "kwh": round(v[0], 1)}
               for _k, v in sorted(kb.items()) if v[0] >= FROST_MIN_KWH]
    q_all = sum(v[0] for v in kb.values())
    return Fit(
        round(sum(h.defrost for h in s) / comp_h, 3), len(s), None, None, lo, hi, "fit",
        {"comp_hours": round(comp_h, 1),
         "per_bin": {k: {"comp_hours": round(v[0], 1), "per_hour": round(v[1] / v[0], 2) if v[0] else None} for k, v in sorted(bins.items())},
         "per_kwh": per_kwh, "per_kwh_all": round(sum(v[1] for v in kb.values()) / q_all, 3) if q_all > 0 else None,
         "value_is": "afrimninger pr. kompressortime"},
    )


def _mean_between(series: list[tuple[float, float]], a: float, b: float) -> float | None:
    """Tidsvægtet middel af en trappeserie (tidspunkt, værdi) i [a, b). None uden en værdi ved a."""
    cur: float | None = None
    t, tot = a, 0.0
    for ts, v in series:
        if ts <= a:
            cur = v
            continue
        if ts >= b:
            break
        if cur is None:
            return None
        tot += cur * (ts - t)
        t, cur = ts, v
    if cur is None:
        return None
    return (tot + cur * (b - t)) / (b - a)


def defrost_cost(defrosts: list[tuple[float, float]], flow: list[tuple[float, float]], ret: list[tuple[float, float]],
                 five: dict[int, dict[str, float | None]], tail: int = 300) -> list[dict[str, float]]:
    """Hvad hver afrimning tager fra gulvvandet (kWh varme) – uden flowmåler.

    Under en afrimning vender varmepumpen kredsen: fremløbet er koldere end returen, og varmen til at smelte rimen tages
    fra vandet. Varmemåleren tæller ikke baglæns, så den varme ses ikke i nogen COP. Den regnes her af vandets flow ×
    (frem − retur): flowet skønnes af varmeeffekten ÷ (frem − retur) i de to 5-min.-portioner lige før afrimningen
    (``five``: portionens start → {"q": kWh varme}), og (frem − retur) lægges sammen fra afrimningens start, til fremløbet
    igen er varmere end returen (højst ``tail`` sekunder efter). ``flow``/``ret``: (tidspunkt, °C) som de er målt.
    Afrimninger uden brugbar drift lige før (fx efter varmt vand) eller med for få målinger springes over.
    Giver pr. afrimning: ``t`` (start), ``min`` (varighed), ``q`` (kWh varme taget fra vandet) og ``flow`` (l/min, skønnet)."""
    out: list[dict[str, float]] = []
    c = 4.186 / 60  # kW pr. (l/min · K)
    for t0, t1 in defrosts:
        p0 = int(t0 // 300) * 300
        est = []
        for a in (p0 - 300, p0 - 600):
            q = (five.get(a) or {}).get("q")
            f, r = _mean_between(flow, a, a + 300), _mean_between(ret, a, a + 300)
            if q is not None and f is not None and r is not None and f - r > 1.0 and q * 12 > 0.5:
                est.append(q * 12 / ((f - r) * c))
        if not est:
            continue
        lpm = median(est)
        # (frem − retur) fra afrimningens start, til fremløbet igen er varmest
        pts = sorted({t0, *(ts for ts, _ in flow if t0 < ts < t1 + tail), *(ts for ts, _ in ret if t0 < ts < t1 + tail)})
        if len(pts) < 4:
            continue
        integ, end = 0.0, t1 + tail
        for a, b in zip(pts, [*pts[1:], t1 + tail]):
            f, r = _mean_between(flow, a, b), _mean_between(ret, a, b)
            if f is None or r is None:
                continue
            if a >= t1 and f - r > 0:
                end = a
                break
            integ += (f - r) * (b - a)
        q_def = -lpm * c * integ / 3600
        if 0 < q_def < 3:
            out.append({"t": round(t0), "min": round((t1 - t0) / 60, 1), "q": round(q_def, 3), "flow": round(lpm, 1), "til": round(end)})
    return out


def frost_points(per_kwh: list[dict[str, float]] | None, per_kwh_all: float | None, def_q: float | None) -> list[tuple[float, float]]:
    """Rimens pris til planen: for hvert udebånd, hvor meget af den målte varme huset reelt får i forhold til gennemsnittet
    – (ude, faktor), sorteret efter ude.

    Hver afrimning tager ``def_q`` kWh varme fra gulvvandet, som varmemåleren ikke trækker fra. Husets og rummenes
    modeller er lært af den målte varme og har derfor gennemsnittets rim med i sig; faktoren er forskellen til det:
    (1 − afrimninger pr. kWh i båndet × def_q) ÷ (1 − afrimninger pr. kWh i alt × def_q). Under 1 i rimvejr (timen giver
    mindre end målt og koster mere pr. kWh, huset får), over 1 i mildt vejr. Tom liste, før tallene er lært."""
    if not per_kwh or per_kwh_all is None or not def_q or def_q <= 0:
        return []
    base = 1 - min(0.5, per_kwh_all * def_q)
    return sorted((float(b["t_out"]), round((1 - min(0.5, float(b["per_kwh"]) * def_q)) / base, 4)) for b in per_kwh)


# ---------------------------------------------------------------- afkøling
def fit_cooling(hours: list[Hour], min_run: int = 3, min_runs: int = 3) -> Fit:
    """Tidskonstant τ (timer): hvor hurtigt rummene falder uden varme.

    I en pause falder rummet med (inde − ude)/τ grader i timen. Pauser =
    sammenhængende timer med under 0,1 kWh varme.
    """
    runs: list[list[Hour]] = []
    cur: list[Hour] = []
    for h in sorted(hours, key=lambda h: h.ts):
        if h.q is not None and h.q < 0.1 and h.t_in is not None and h.t_out is not None and (not cur or h.ts - cur[-1].ts == 3600):
            cur.append(h)
            continue
        if len(cur) >= min_run:
            runs.append(cur)
        cur = [h] if h.q is not None and h.q < 0.1 and h.t_in is not None and h.t_out is not None else []
    if len(cur) >= min_run:
        runs.append(cur)
    rates, touts = [], []
    for r in runs:
        drop = (r[0].t_in - r[-1].t_in) / (len(r) - 1)
        dt = sum(h.t_in - h.t_out for h in r) / len(r)
        if dt > 3:
            rates.append(drop / dt)
            touts += [h.t_out for h in r]
    lo, hi = _range(touts)
    if len(rates) < min_runs:
        return Fit(None, len(rates), t_out_min=lo, t_out_max=hi, note="for få pauser uden varme")
    m = median(rates)
    if m <= 0:
        return Fit(None, len(rates), t_out_min=lo, t_out_max=hi, note="rummene faldt ikke i pauserne (sol, eftervarme)")
    return Fit(round(1 / m, 0), len(rates), None, None, lo, hi, "fit",
               {"k_per_hour_at_20k": round(20 * m, 3), "value_is": "tidskonstant i timer"})


# ---------------------------------------------------------------- samlet
def calibrate(hours: list[Hour], plant_w_k: float = 0.0, ground: float = DEFAULT_GROUND,
              flow_skip: list[tuple[float, float | None]] | None = None) -> dict[str, Fit]:
    """Alle varmekildens tal. ``flow_skip``: perioder, hvor styringen selv satte fremløbet (se ``fit_flow``)."""
    pmax, pmin = fit_power(hours)
    wind = fit_weather(hours)
    wind.extra["sectors"] = fit_wind_sectors(hours)
    return {
        "wind_effect": wind,
        "heat_loss": fit_heat_loss(hours, plant_w_k=plant_w_k, ground=ground),
        "emission": fit_emission(hours),
        "max_power": pmax,
        "min_power": pmin,
        "flow_learned": fit_flow(hours, skip=flow_skip),
        "floor": fit_floor(hours),
        "defrost": fit_defrost(hours),
        "cooling": fit_cooling(hours),
    }


def guard(new: float | None, prev: float | None, new_range: tuple[float | None, float | None],
          prev_range: tuple[float | None, float | None], limit: float = 0.10, cold_limit: float = 0.30) -> tuple[float | None, str]:
    """Begræns hvor meget et tal må flytte sig pr. kalibrering.

    Normalt højst ±10 %. Er der kommet målinger fra koldere vejr end før
    (mindst 2 grader under det hidtil laveste), må tallet flytte sig ±30 %,
    så modellen hurtigt lærer, når det bliver rigtig koldt.
    """
    if new is None:
        return prev, "beholdt (ingen ny værdi)"
    if prev is None or prev == 0:
        return new, "ny"
    colder = new_range[0] is not None and prev_range[0] is not None and new_range[0] < prev_range[0] - 2
    lim = cold_limit if colder else limit
    lo, hi = sorted((prev * (1 - lim), prev * (1 + lim)))
    if lo <= new <= hi:
        return new, "koldere vejr" if colder else "ok"
    return round(max(lo, min(hi, new)), 6), f"begrænset til ±{round(lim * 100)} %"


# ---------------------------------------------------------------- COP i stabil drift (5-minutters portioner)
@dataclass
class Slot:
    """Fem minutters drift efter mindst 10 minutter med kompressoren i gang."""

    ts: int
    q: float
    e: float
    t_out: float
    t_flow: float
    run_min: float
    # 0.76.0: portionens varme i planens enhed (rørfølerne, når kilden har dem) og målt med kontrolmåleren (en
    # energimåler i gulvkredsen) – None, når den måling mangler for portionen
    qp: float | None = None
    qr: float | None = None


def steady_slots(
    five: dict[int, dict[str, float | None]],
    comp: list[tuple[float, float]],
    defrost: list[tuple[float, float]],
    dhw: list[tuple[float, float]],
    wait: int = 600,
    min_e: float = 0.02,
) -> list[Slot]:
    """Byg portioner: start 10 min efter kompressorstart (eller efter en afrimning),
    tag 5 minutter ad gangen, indtil den afrimer, laver varmt vand eller stopper.

    ``five`` er {portionens start: {"q", "e", "t_out", "t_flow"}} fra 5-minutters statistik.
    """
    def hit(a: float, b: float, ivs: list[tuple[float, float]]) -> bool:
        return any(x < b and y > a for x, y in ivs)

    segs: list[tuple[float, float]] = []
    for a, b in comp:
        st = a
        for x, y in sorted(d for d in defrost if d[0] < b and d[1] > a):
            segs.append((st, x))
            st = y
        segs.append((st, b))
    out: list[Slot] = []
    for a, b in segs:
        t = int(-(-(a + wait) // 300) * 300)
        while t + 300 <= b:
            if hit(t, t + 300, defrost) or hit(t, t + 300, dhw):
                break
            r = five.get(t) or {}
            q, e, u, f = r.get("q"), r.get("e"), r.get("t_out"), r.get("t_flow")
            if None not in (q, e, u, f) and e >= min_e and q > 0:
                out.append(Slot(t, q, e, u, f, round((t - a) / 60, 1)))
            t += 300
    return out


# COP efter effekt (0.76.0). Hvor hårdt varmepumpen kører, flytter COP'en – men ikke som en ret linje: en fast del af
# elforbruget (pumpe, blæser, styring) fylder mest ved lav effekt, og kompressoren er mindst effektiv i toppen. Den læres
# derfor som en kurve med knæk over EL-effekten. El måles præcist; det gør varmen ikke. Lægges effektleddet på den målte
# varme, står varmens støj på begge sider af ligningen (COP = varme ÷ el), og en støjende portion ligner »høj effekt og høj
# COP«: i huset bag integrationen gav det et positivt effektled (+5 % pr. kW), som ramte varmen 13–18 % for højt ved høj
# effekt på dage, modellen ikke havde set. Kurvens knæk lægges efter husets egne portioner, ikke efter faste effekter.
CURVE_KNOTS = 5  # højst så mange knæk
CURVE_Q = (0.04, 0.96)  # de yderste knæk: el-effektens fraktiler over portionerne – der, hvor varmepumpen jævnligt kører
CURVE_MIN_RUNS = 5.0  # et knæk bruges, når det hviler på mindst så mange kørsler (effektivt antal, vægtet efter el)
CURVE_MIN_GAP = 0.05  # kW el: tættere end det er to knæk ikke to forskellige effekter
REF_DAY_TOL = 0.15  # kontrolmålerens døgn tæller, når dens forhold til planens varme ligger så tæt på de øvrige døgns
REF_MIN_DAYS = 3  # … og der er mindst så mange døgn at sammenligne


def curve_at(knots: Any, x: float) -> float:
    """Kurvens værdi ved x: ret linje mellem knækkene [(x, y), …] (stigende x), fladt uden for de yderste."""
    if not knots:
        return 0.0
    if x <= knots[0][0]:
        return knots[0][1]
    for k0, k1 in zip(knots, knots[1:]):
        if x <= k1[0]:
            return k0[1] + (k1[1] - k0[1]) * (x - k0[0]) / (k1[0] - k0[0]) if k1[0] > k0[0] else k1[1]
    return knots[-1][1]


def curve_cop(base: float, p: float, knots: Any, low: float = 1.2) -> float:
    """COP for ``p`` kW varme, når COP = ``base`` + kurven(el-effekt), og el-effekten selv er p ÷ COP.

    Kurven står i el-effekt (``knots`` = [(kW el, tillæg til COP), …]), planen regner i varme. På hvert stykke mellem to knæk
    er COP en ret linje i el-effekten, så el-effekten for en given varme er roden i en andengradsligning – regnet nøjagtigt,
    ikke ved gentagelse. Uden for de yderste knæk er tillægget det yderste knæks."""
    if not knots:
        return max(low, base)
    c0 = max(low, base + knots[0][1])
    if p <= knots[0][0] * c0:
        return c0
    for k0, k1 in zip(knots, knots[1:]):
        c1 = max(low, base + k1[1])
        if p <= k1[0] * c1:
            sl = (k1[1] - k0[1]) / (k1[0] - k0[0]) if k1[0] > k0[0] else 0.0
            k = base + k0[1] - sl * k0[0]  # COP = k + sl·el på stykket
            if abs(sl) < 1e-9:
                return max(low, k)
            disc = k * k + 4.0 * sl * p
            e = (-k + sqrt(disc)) / (2.0 * sl) if disc >= 0 else k1[0]
            return max(low, k + sl * min(max(e, k0[0]), k1[0]))
    return max(low, base + knots[-1][1])


def curve_of(extra: dict[str, Any] | None) -> tuple[tuple[float, float], ...]:
    """Kurvens knæk (kW el, tillæg til COP) i en lært COP-model – tom, når modellen er uden kurve."""
    return tuple((float(k["el"]), float(k["d"])) for k in ((extra or {}).get("knots") or []))


def model_cop(extra: dict[str, Any], t_out: float, t_flow: float, kw: float, el_kw: float | None = None) -> float:
    """Modellens COP i stabil drift (``fit_cop_steady``) ved ``kw`` kW varme – i modellens egen varmeenhed. Kendes
    el-effekten (``el_kw``, fx for en målt portion), bruges den direkte i kurven; ellers findes den af varmen. En ældre
    model uden kurve regnes, som den blev lært (effektled pr. kW varme)."""
    base = float(extra.get("a") or 0.0) + float(extra.get("b") or 0.0) * t_out + float(extra.get("c") or 0.0) * t_flow
    curve = curve_of(extra)
    if not curve:
        return max(1.2, base + float(extra.get("d") or 0.0) * kw)
    return max(1.2, base + curve_at(curve, el_kw)) if el_kw is not None else curve_cop(base, kw, curve)


def _hat(knots: list[float], x: float) -> list[float]:
    """Vægtene på kurvens knæk for el-effekten x: delt mellem de to naboknæk, hele vægten på det yderste uden for dem."""
    out = [0.0] * len(knots)
    if len(knots) == 1 or x <= knots[0]:
        out[0] = 1.0
    elif x >= knots[-1]:
        out[-1] = 1.0
    else:
        j = bisect_left(knots, x)
        f = (x - knots[j - 1]) / (knots[j] - knots[j - 1])
        out[j - 1], out[j] = 1.0 - f, f
    return out


def _curve_knots(el: list[float], k: int) -> list[float] | None:
    """k knæk ved el-effektens fraktiler (ét knæk: medianen). None, når to knæk falder oven i hinanden."""
    e = sorted(el)
    if k == 1:
        return [e[len(e) // 2]]
    lo, hi = CURVE_Q
    kn = [e[round((lo + (hi - lo) * j / (k - 1)) * (len(e) - 1))] for j in range(k)]
    return kn if all(y - x >= CURVE_MIN_GAP for x, y in zip(kn, kn[1:])) else None


def _eff_runs(w: list[float], hats: list[list[float]], cl: list[Any], j: int) -> float:
    """Så mange kørsler hviler knæk j reelt på: (Σ vægt)² ÷ Σ vægt² over kørslernes vægt på knækket – én lang kørsel, der
    bærer det hele, tæller som én."""
    acc: dict[Any, float] = {}
    for wi, h, g in zip(w, hats, cl):
        if h[j] > 0:
            acc[g] = acc.get(g, 0.0) + wi * h[j]
    s2 = sum(v * v for v in acc.values())
    return sum(acc.values()) ** 2 / s2 if s2 > 0 else 0.0


def fit_cop_steady(slots: list[Slot], min_n: int = 100, min_runs: int = 20) -> Fit:
    """COP i stabil drift = b·ude + c·fremløb + kurven(el-effekt) (uden opstart og afrimning).

    Portionerne vægtes efter el (så modellens varme for den målte el er den målte varme), og usikkerheden regnes pr.
    kompressorkørsel – portioner fra samme kørsel ligner hinanden og er ikke uafhængige målinger. Fremløbsleddet c bruges
    kun, hvis det er tydeligt negativt (mindst 2 standardfejl); ellers standardværdi.

    Kurven (0.76.0, se ``CURVE_*``): op til ``CURVE_KNOTS`` knæk ved el-effektens fraktiler, færre, når et knæk ikke hviler
    på ``CURVE_MIN_RUNS`` kørsler – med ét knæk er der ingen effektafhængighed. ``a`` er kurvens niveau ved portionernes
    typiske el-effekt (medianen); knækkene står som tillæg til det. Har portionerne en kontrolmåling (``Slot.qr``, fx en
    energimåler i gulvkredsen), står dens forhold til portionernes varme ved hvert knæk – i forhold til forholdet i alt.
    """
    s = [x for x in slots if COP_LIMITS[0] <= x.q / x.e <= COP_LIMITS[1]]
    lo, hi = _range([x.t_out for x in s])
    cl = [round(x.ts - x.run_min * 60, -2) for x in s]
    runs = set(cl)
    if len(s) < min_n or len(runs) < min_runs:
        return Fit(None, len(s), t_out_min=lo, t_out_max=hi, note="for få kørsler i stabil drift")
    y = [x.q / x.e for x in s]
    w = [x.e for x in s]
    el = [x.e * 12 for x in s]  # 5 minutter → kW el
    found = None
    for k in range(CURVE_KNOTS, 0, -1):
        kn = _curve_knots(el, k)
        if kn is None:
            continue
        hats = [_hat(kn, v) for v in el]
        eff = [_eff_runs(w, hats, cl, j) for j in range(k)]
        if k > 1 and min(eff) < CURVE_MIN_RUNS:
            continue
        res = wls_cluster_cov([[x.t_out, x.t_flow, *h] for x, h in zip(s, hats)], y, w, cl)
        if res:
            found = (kn, hats, eff, res)
            break
    if found is None:
        return Fit(None, len(s), t_out_min=lo, t_out_max=hi, note="kunne ikke tilpasses")
    kn, hats, eff, ((b, c, *g), cov) = found
    sc = sqrt(max(cov[1][1], 0.0))
    c_source = "fit"
    if not (c < 0 and sc < abs(c) / 2):
        r2 = wls_cluster_cov([[x.t_out, *h] for x, h in zip(s, hats)], [v - PRIOR_COP_PER_K_FLOW / 2 * x.t_flow for v, x in zip(y, s)], w, cl)
        if r2:
            c_source = "prior"
            c = PRIOR_COP_PER_K_FLOW / 2
            (b, *g), c2 = r2
            # fremløbsleddet står fast: kovariansen får en tom række og søjle på dets plads
            cov = [[0.0 if 1 in (i, j) else c2[i - (i > 1)][j - (j > 1)] for j in range(len(c2) + 1)] for i in range(len(c2) + 1)]
    a = curve_at(list(zip(kn, g)), median(el))
    curve = [(x, v - a) for x, v in zip(kn, g)]
    # Niveau: planen går fra varme til el (el = varme ÷ COP), tilpasningen fra el til varme. Skalér, så modellens el for
    # portionernes varme = den målte el (energivægtet, samme som COP i dag).
    m0 = [curve_cop(a + b * x.t_out + c * x.t_flow, x.q * 12, curve) for x in s]
    level = sum(x.q / m for x, m in zip(s, m0)) / sum(x.e for x in s)
    a, b, c = a * level, b * level, c * level
    curve = [(x, v * level) for x, v in curve]
    pred = [a + b * x.t_out + c * x.t_flow + curve_at(curve, v) for x, v in zip(s, el)]
    r2v, rmse = _r2_rmse(y, pred)
    cop_ref = a + b * 5 + c * 33
    sw = sum(w)
    t_ref = sum(wi * x.t_out for wi, x in zip(w, s)) / sw  # portionernes udetemperatur (vægtet efter el)
    # Kontrolmålingen: dens varme ÷ portionernes, døgn for døgn – et døgn langt fra de øvrige er en måler, der ikke målte
    # det samme vand (fx en omløbsventil, der stod åben), og tælles ikke
    ref_all, ref_ok = None, set()
    days: dict[int, list[float]] = {}
    for x in s:
        if x.qr is not None and x.qr > 0:
            d = days.setdefault(x.ts // 86400, [0.0, 0.0])
            d[0] += x.qr
            d[1] += x.q
    if len(days) >= REF_MIN_DAYS:
        mid = median(v[0] / v[1] for v in days.values())
        ref_ok = {d for d, v in days.items() if abs(v[0] / v[1] / mid - 1) <= REF_DAY_TOL}
        if len(ref_ok) >= REF_MIN_DAYS:
            ref_all = sum(days[d][0] for d in ref_ok) / sum(days[d][1] for d in ref_ok)
    knots: list[dict[str, Any]] = []
    for j, (x, v) in enumerate(curve):
        hw = [wi * h[j] for wi, h in zip(w, hats)]
        # trinnets egne portioner: dem, der ligger nærmere dette knæk end naboerne – deres fremløb er trinnets fremløb
        own = [(wi, z) for wi, z, h in zip(w, s, hats) if h[j] >= 0.5] or list(zip(hw, s))
        flow = sum(wi * z.t_flow for wi, z in own) / sum(wi for wi, _ in own)
        cop = a + b * t_ref + c * flow + v
        lin = [t_ref, flow] + [1.0 if i == j else 0.0 for i in range(len(curve))]  # trinnets COP som sum af modellens led
        var = sum(lin[i] * cov[i][k2] * lin[k2] for i in range(len(lin)) for k2 in range(len(lin)))
        row = {"el": round(x, 2), "d": round(v, 4), "se": round(sqrt(max(var, 0.0)) * level, 3), "kørsler": round(eff[j], 1),
               "n": len(own), "kw": round(x * cop, 2), "fremløb": round(flow, 1),
               # COP ved dette trin, som varmepumpen har kørt det: med trinnets eget fremløb, ved den fælles udetemperatur
               "cop": round(cop, 2)}
        if ref_all:
            # kun trinnets egne portioner (nærmere dette knæk end naboerne): kontrollen skal være målt VED effekten
            rs = [(hi_, z) for hi_, z, h in zip(hw, s, hats)
                  if h[j] >= 0.5 and z.qr is not None and z.qr > 0 and z.ts // 86400 in ref_ok]
            ra = {}
            for hi_, z in rs:
                ra[round(z.ts - z.run_min * 60, -2)] = ra.get(round(z.ts - z.run_min * 60, -2), 0.0) + hi_
            s2 = sum(u * u for u in ra.values())
            n_eff = sum(ra.values()) ** 2 / s2 if s2 > 0 else 0.0
            den = sum(hi_ * z.q / z.e for hi_, z in rs)
            if n_eff >= 1 and den > 0:
                row["kontrol"] = round(sum(hi_ * z.qr / z.e for hi_, z in rs) / den / ref_all, 3)
                row["kontrol_kørsler"] = round(n_eff, 1)
        knots.append(row)
    return Fit(
        round(a + c * 35.0, 3), len(s), r2v, rmse and round(rmse, 3), lo, hi, "fit",
        {"a": round(a, 4), "b": round(b, 4), "c": round(c, 4), "d": 0.0, "c_source": c_source,
         "c_se_per_run": round(sc, 4), "c_ci95": [round(c - 1.96 * sc, 3), round(c + 1.96 * sc, 3)],
         "knots": knots, "el_ref": round(median(el), 2), "ude_ref": round(t_ref, 1),
         "kontrol": None if not ref_all else {"forhold": round(ref_all, 3), "døgn": len(ref_ok), "døgn_udeladt": len(days) - len(ref_ok)},
         "runs": len(runs), "level_factor": round(level, 4),
         "per_k_flow_pct": round(-c / cop_ref * 100, 1),
         "formula": "COP = a + b·ude + c·fremløb + kurven(el-effekt i kW)",
         "value_is": "COP i stabil drift ved 0 °C ude, 35 °C fremløb og varmepumpens typiske el-effekt",
         "method": "5-minutters portioner fra 10 min efter start til afrimning, varmt vand eller stop; vægtet efter el; "
                   "effektens virkning som en kurve over el-effekten med knæk ved portionernes fraktiler; usikkerhed pr. kørsel"},
    )


def plan_cop(extra: dict[str, Any], loss: float = 1.0, unit: float = 1.0) -> tuple[float, float, float, float]:
    """Planens COP-model (a, b, c, d) af den lærte i stabil drift (``fit_cop_steady``): COP = a + b·ude + c·fremløb – plus
    kurven over el-effekten (``plan_curve``), når modellen har den.

    Effektens virkning står i kurven (0.76.0). En ældre model uden kurve havde et effektled pr. kW varme; det var lagt på den
    målte varme og derfor skævt (se ``CURVE_*``) – det holdes fast ved ``COP_REF_KW``, så niveauet passer, og d er altid 0.
    Fremløbsleddet må aldrig være positivt. ``loss``: faktoren for tabet ved opstart og afrimning (under 1). ``unit``:
    varmen i planens enhed ÷ modellens."""
    a, b, c, d = (float(extra.get(k, v)) for k, v in (("a", 3.0), ("b", 0.15), ("c", -0.04), ("d", 0.0)))
    if not extra.get("knots"):
        a += d * COP_REF_KW
    return loss * unit * a, loss * unit * b, loss * unit * min(c, 0.0), 0.0


def plan_curve(extra: dict[str, Any], loss: float = 1.0, unit: float = 1.0) -> tuple[tuple[float, float], ...]:
    """Planens kurve over el-effekten: [(kW el, tillæg til COP), …] – tom uden kurve (eller med kun ét knæk).

    Planens el er den stabile drifts el ÷ ``loss`` (tabet ved opstart og afrimning lagt på), så knækkene flytter med; og
    tillægget står i planens varmeenhed (× ``unit``) med tabet trukket fra (× ``loss``) som resten af modellen."""
    curve = curve_of(extra)
    if len(curve) < 2 or loss <= 0:
        return ()
    return tuple((x / loss, loss * unit * v) for x, v in curve)


HEAT_DAY_TOL = 0.15  # LG ÷ rør må flytte sig så meget fra niveauet, før dagen er et brud (0.62.0)
HEAT_DAY_MIN_KWH = 3.0  # en dag vurderes først med så meget varme fra rørfølerne


def heat_days(days: list[tuple[str, float, float]], tol: float = HEAT_DAY_TOL, min_kwh: float = HEAT_DAY_MIN_KWH) -> dict[str, dict[str, Any]]:
    """Varmemålingens tjek dag for dag (0.62.0). ``days`` = [(dag, kWh varme LG, kWh varme rør)], ældste først, kun hele dage.

    Forholdet LG ÷ rør er normalt stabilt (de måler samme vand). Flytter det sig mere end ``tol`` fra niveauet (medianen af
    de seneste gode dage), er det et brud: en af målekæderne har ændret sig, og dagen bruges ikke til læring. Ligger to
    brud-dage i træk inden for ``tol`` af hinanden, er det et nyt, stabilt niveau: den anden dag er god igen. Dage med under
    ``min_kwh`` varme vurderes ikke."""
    out: dict[str, dict[str, Any]] = {}
    good: list[float] = []
    prev_bad: float | None = None
    for day, ql, qp in days:
        if qp < min_kwh or ql <= 0:
            continue
        r = ql / qp
        ref = median(good[-5:]) if good else None
        if ref is None or abs(r / ref - 1) <= tol:
            ok, prev_bad = True, None
        elif prev_bad is not None and abs(r / prev_bad - 1) <= tol:
            ok, prev_bad, good = True, None, []  # nyt niveau
        else:
            ok, prev_bad = False, r
        if ok:
            good.append(r)
        out[day] = {"vp_rør": round(r, 2), "ok": ok, "niveau": round(median(good[-5:]), 2) if good else round(ref or r, 2),
                    "kwh_rør": round(qp, 1), "kwh_lg": round(ql, 1)}
    return out


def fit_cop_loss(steady: Fit, five: dict[int, dict[str, float | None]], comp: list[tuple[float, float]],
                 defrost: list[tuple[float, float]], dhw: list[tuple[float, float]]) -> Fit:
    """Ekstra el ved opstart, afrimning og standby over de seneste 14 dage – samme regnestykke som
    COP i dag (``cop_today``), bare over hele perioden: rumvarmens COP mod den målte stabile drift.

    Værdien er andelen af el, der går ud over, hvad stabil drift ville have brugt til samme varme:
    1 − COP(rumvarme) ÷ COP(stabil drift). Modellens afvigelse står for sig i ``extra``.
    """
    d = cop_today(five, comp, defrost, dhw, steady)
    if d is None or d["loss_start_defrost_pct"] is None:
        return Fit(None, 0, note="for lidt drift")
    return Fit(d["loss_start_defrost_pct"], d["steady_minutes"] // 5, None, None,
               steady.t_out_min if steady else None, steady.t_out_max if steady else None, "fit",
               {"cop_space_heating": d["cop_without_dhw"], "cop_steady_measured": d["cop_steady"],
                "cop_steady_model": d["expected_steady"], "steady_vs_model_pct": d["steady_vs_model_pct"],
                "kwh_heat": d["heat_kwh"], "kwh_el": d["el_kwh"],
                "value_is": "% ekstra el mod målt stabil drift for samme varme (opstart, afrimning og standby)"})


# Hvad en start koster (0.75.0). En kørsel er kompressorens perioder med højst ``START_PAUSE`` sekunder imellem – en
# afrimning deler den ikke. Opstarten er de første ``START_WAIT`` sekunder (som i ``steady_slots``), efterløbet de
# ``START_AFTER`` sekunder efter stoppet, hvor pumpen flytter rørenes varme ind i huset. Tallet bruges efter
# ``START_MIN_N`` målte starter, og en kørsel tæller først, når den har ``START_MIN_STEADY`` kWh el i stabil drift at
# måle sin egen COP på.
START_PAUSE = 1200
START_WAIT = 600
START_AFTER = 900
START_MIN_N = 5
START_MIN_STEADY = 0.3
START_KEEP_DAYS = 30  # så længe gemmes en målt start: tallet følger med, når rør og pumper bygges om
START_COP_RANGE = (1.0, 10.0)  # en kørsel med en COP uden for det er en målefejl, ikke en start


def start_runs(q5: dict[int, float | None], e5: dict[int, float | None], comp: list[tuple[float, float]],
               defrost: list[tuple[float, float]], dhw: list[tuple[float, float]], end: float,
               pause: int = START_PAUSE, wait: int = START_WAIT, after: int = START_AFTER) -> dict[int, list[float]]:
    """Husets starter, målt én for én: {kørslens start: [ekstra el i alt, i opstarten, i efterløbet, kørslens COP]}.

    For hver kørsel med mindst ``pause`` sekunders stilstand før og efter: el og varme fra 2 minutter før start til
    ``wait`` efter (opstarten) og fra stoppet til ``after`` efter (efterløbet), sat mod hvad den samme varme havde kostet
    ved kørslens egen COP i stabil drift (rumvarme, uden afrimninger og varmt vand): ekstra el = el − varme ÷ COP (kWh
    el). Efterløbet er som regel negativt: varmen i rørene kommer huset til gode uden kompressor. En kørsel, der
    begynder eller slutter med varmt vand, tæller ikke.

    ``q5``/``e5``: varme og el (kWh) pr. 5 minutter – varmen i planens enhed (rørfølernes, når kilden har dem)."""
    def tot(d: dict[int, float | None], a: int, b: int) -> float | None:
        s = 0.0
        for t in range(a, b, 300):
            v = d.get(t)
            if v is None:
                return None
            s += v
        return s

    def hit(a: float, b: float, ivs: list[tuple[float, float]]) -> bool:
        return any(x < b and y > a for x, y in ivs)

    runs: list[list[tuple[float, float]]] = []
    for a, b in sorted(comp):
        if runs and a - runs[-1][-1][1] < pause:
            runs[-1].append((a, b))
        else:
            runs.append([(a, b)])
    known = [t for t, v in e5.items() if v is not None]
    out: dict[int, list[float]] = {}
    if not known:
        return out
    first = min(known)
    for run in runs:
        a, b = run[0][0], run[-1][1]
        s0, s1 = int((a - 120) // 300 * 300), int(-(-(a + wait) // 300) * 300)
        t0, t1 = int(b // 300 * 300), int(-(-(b + after) // 300) * 300)
        # stilstanden før og efterløbet skal ligge i målingerne – og ingen afrimning eller varmt vand i opstarten, i den
        # sidste halve time før stoppet eller i efterløbet (varmt vand midt i kørslen gør ikke noget: de portioner er
        # bare ikke med i kørslens stabile drift)
        if (a - pause < first or t1 > end or hit(s0, s1, dhw) or hit(b - 1800, t1, dhw)
                or hit(s0, s1, defrost) or hit(t0, t1, defrost)):
            continue
        qs = es = 0.0
        for x, y in run:
            st = x
            for dx, dy in [*sorted(d for d in [*defrost, *dhw] if d[0] < y and d[1] > x), (y, y)]:
                t = int(-(-(st + wait) // 300) * 300)
                while t + 300 <= min(dx, y):
                    q, e = q5.get(t), e5.get(t)
                    if q is not None and e is not None and e > 0 and t >= s1:
                        qs, es = qs + q, es + e
                    t += 300
                st = max(st, dy)
        if es < START_MIN_STEADY or not START_COP_RANGE[0] <= qs / es <= START_COP_RANGE[1]:
            continue
        cop = qs / es
        q0, e0, q1, e1 = tot(q5, s0, s1), tot(e5, s0, s1), tot(q5, t0, t1), tot(e5, t0, t1)
        if q0 is None or e0 is None or q1 is None or e1 is None:
            continue
        x0, x1 = e0 - q0 / cop, e1 - q1 / cop
        out[int(a)] = [round(x0 + x1, 4), round(x0, 4), round(x1, 4), round(cop, 3)]
    return out


def fit_start_loss(rows: list[list[float]], min_n: int = START_MIN_N) -> Fit:
    """Hvad en start koster i el ud over stabil drift (kWh el) – medianen over husets målte starter (``start_runs``).
    Aldrig under 0: er der intet at måle, koster en start ingenting i planen."""
    xs = [float(r[0]) for r in rows if r and r[0] is not None]
    n = len(xs)
    if n < min_n:
        return Fit(None, n, note=f"for få målte starter ({n} af {min_n}) – en start tæller med 20 minutters stilstand før og efter")
    med = quantile(xs, 0.5) or 0.0
    return Fit(round(max(0.0, med), 3), n, None, None, None, None, "fit",
               {"starter": n, "median": round(med, 3), "nedre": round(quantile(xs, 0.25) or 0.0, 3),
                "øvre": round(quantile(xs, 0.75) or 0.0, 3),
                "opstart": round(quantile([float(r[1]) for r in rows], 0.5) or 0.0, 3),
                "efterløb": round(quantile([float(r[2]) for r in rows], 0.5) or 0.0, 3),
                "cop_stabil": round(quantile([float(r[3]) for r in rows], 0.5) or 0.0, 2),
                "value_is": "kWh el en start koster ud over stabil drift (opstart og efterløb) – median over husets starter"})


def cop_today(five: dict[int, dict[str, float | None]], comp: list[tuple[float, float]],
              defrost: list[tuple[float, float]], dhw: list[tuple[float, float]], steady: Fit | None) -> dict[str, Any] | None:
    """COP fra 5-minutters portioner (i dag eller en hel periode): samlet, uden varmt vand, stabil drift
    (ekspertmetoden: fra 10 min efter start/afrimning til afrimning, varmt vand eller stop) og hvad tabet skyldes.

    Alle energier er kWh: ``q`` = kWh varme, ``e`` = kWh el.
    """
    def hit(a: float, b: float, ivs: list[tuple[float, float]]) -> bool:
        return any(x < b and y > a for x, y in ivs)

    q = e = qv = ev = 0.0
    for t, r in five.items():
        qq, ee = r.get("q"), r.get("e")
        if qq is None or ee is None:
            continue
        q += max(qq, 0.0)
        e += max(ee, 0.0)
        if hit(t, t + 300, dhw):
            qv += max(qq, 0.0)
            ev += max(ee, 0.0)
    if e < 0.2:
        return None
    sl = steady_slots(five, comp, defrost, dhw)
    qs, es = sum(x.q for x in sl), sum(x.e for x in sl)
    cop = q / e
    q_sh, e_sh = q - qv, e - ev
    cop_sh = q_sh / e_sh if e_sh > 0.2 else None
    cop_st = qs / es if es > 0.1 else None
    exp = None
    if steady is not None and steady.value is not None and sl:
        exp = qs / sum(x.q / model_cop(steady.extra, x.t_out, x.t_flow, x.q * 12, x.e * 12) for x in sl)
    return {
        "heat_kwh": round(q, 2), "el_kwh": round(e, 2), "cop": round(cop, 2),
        "dhw_heat_kwh": round(qv, 2), "dhw_el_kwh": round(ev, 2),
        "cop_without_dhw": None if cop_sh is None else round(cop_sh, 2),
        "cop_steady": None if cop_st is None else round(cop_st, 2),
        "steady_minutes": len(sl) * 5,
        # Ekstra el ved opstart, afrimning og standby: rumvarmens COP mod målt stabil drift i samme periode
        "loss_start_defrost_pct": None if cop_sh is None or cop_st is None else round((1 - cop_sh / cop_st) * 100, 1),
        # Varmt vands træk på dagens COP
        "dhw_effect_pct": None if cop_sh is None else round((1 - cop / cop_sh) * 100, 1),
        "expected_steady": None if exp is None else round(exp, 2),
        "steady_vs_model_pct": None if exp is None or cop_st is None else round((cop_st / exp - 1) * 100, 1),
    }


# ---------------------------------------------------------------- isvagt
# Isvagten sammenligner varmepumpens seneste driftscyklusser med husets egne tidligere – ikke med faste grænser for ydelsen.
# Tallene her er de eneste valg: hvor langt tilbage »normalt« regnes, hvad »lavt« vil sige i forhold til det, og hvor længe
# det skal vare, før det vises og meldes.
ICE_REF_DAYS = 30  # husets egne cyklusser så langt tilbage er sammenligningen
ICE_RECENT_H = 12  # … bortset fra de seneste timer (dem, der vurderes)
ICE_MIN_REF = 20  # så mange tidligere cyklusser skal der til, før noget kan kaldes lavt
ICE_LOW_Q = 0.1  # lav: ringere end ni ud af ti tidligere cyklusser
ICE_WATCH_N = 3  # så mange lave cyklusser i træk vises som »følg«
ICE_ALARM_H = 6.0  # så mange driftstimer med lave cyklusser i træk giver besked (en tilisning faldt jævnt i ca. 30 timer)


def frost_cycles(slots: list[Slot], cop: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Driftscyklusser ud fra portionerne i stabil drift: fra 10 min. efter en start eller afrimning til næste afrimning,
    varmt vand eller stop.

    For hver cyklus: start (``t``, afrimningens slut eller kompressorstart), slut (``til``), længde (``min``), ude, kW og
    ydelsen i forhold til husets egen COP-model (``cop``: a, b, c, d fra ``fit_cop_steady``):
    - ``ren``: de første 15 min. – fladen lige efter afrimningen. Får afrimningen den ikke ren, er den lav fra starten.
    - ``slut``: de sidste 10 min. – så meget rim nåede at sætte sig.
    - ``snit``: hele cyklussen.
    Cyklusser med under tre portioner (15 min.) tæller ikke."""
    if not cop or cop.get("a") is None:
        return []
    rows = sorted((s for s in slots if s.e > 0 and COP_LIMITS[0] <= s.q / s.e <= COP_LIMITS[1]), key=lambda s: s.ts)
    out: list[dict[str, Any]] = []
    cur: list[Slot] = []

    def close() -> None:
        if len(cur) < 3:
            return
        r = [(x.q / x.e) / model_cop(cop, x.t_out, x.t_flow, x.q * 12, x.e * 12) for x in cur]
        out.append({"t": int(cur[0].ts - cur[0].run_min * 60), "til": int(cur[-1].ts + 300), "min": round(cur[-1].run_min + 5),
                    "ude": round(sum(x.t_out for x in cur) / len(cur), 1), "kw": round(sum(x.q for x in cur) * 12 / len(cur), 1),
                    "ren": round(median(r[:3]), 3), "slut": round(median(r[-2:]), 3), "snit": round(median(r), 3), "n": len(cur),
                    # rå COP (varme ÷ el) i de første 15 og de sidste 10 min. – faldet frem mod afrimningen, som det betales
                    "cop_ren": round(sum(x.q for x in cur[:3]) / sum(x.e for x in cur[:3]), 2),
                    "cop_slut": round(sum(x.q for x in cur[-2:]) / sum(x.e for x in cur[-2:]), 2)})

    for s in rows:
        if cur and (s.ts - cur[-1].ts != 300 or s.run_min < cur[-1].run_min):
            close()
            cur = []
        cur.append(s)
    close()
    return out


def ice_watch(cycles: list[dict[str, Any]], now: float, hold: dict[str, Any] | None = None) -> dict[str, Any]:
    """Isvagten: er varmepumpens seneste cyklusser usædvanligt svage i forhold til husets egne tidligere?

    »Lav« er en cyklus, hvis rene flade (``ren``) eller hele forløb (``snit``) er ringere end ni ud af ti af de tidligere
    cyklusser (de seneste ``ICE_REF_DAYS`` døgn, uden de seneste ``ICE_RECENT_H`` timer). Enkelte lave cyklusser er
    almindelige – tung rim en fugtig aften klarer afrimningen selv. Det usædvanlige er, at det bliver ved:
    - ``watch``: mindst ``ICE_WATCH_N`` lave cyklusser i træk,
    - ``ice``: lave cyklusser i træk i mindst ``ICE_ALARM_H`` driftstimer – fladen bliver ikke ren. Pauser tæller ikke med:
      er varmepumpen iset til, er den det også efter en rød periode, og timerne lægges sammen hen over pausen,
    - ``ok`` ellers, og ``learning``, mens der er for få tidligere cyklusser at sammenligne med.
    ``hold``: grænserne fra et løb af lave cyklusser, der er i gang (``bounds`` fra forrige kald) – de holdes fast, til løbet
    er slut, så en lang tilisning ikke selv flytter grænsen for, hvad der er lavt."""
    ref = [c for c in cycles if now - ICE_REF_DAYS * 86400 <= c["t"] < now - ICE_RECENT_H * 3600]
    last = cycles[-1] if cycles else None
    out: dict[str, Any] = {"status": "learning", "ref_n": len(ref), "low_run": 0, "low_hours": 0.0, "since": None, "bounds": None,
                           "ren": last["ren"] if last else None, "snit": last["snit"] if last else None,
                           "slut": last["slut"] if last else None, "latest": last["til"] if last else None, "cycles": cycles[-8:]}
    bounds = hold
    if not bounds:
        if len(ref) < ICE_MIN_REF:
            return out
        ren, snit = sorted(c["ren"] for c in ref), sorted(c["snit"] for c in ref)
        bounds = {"ren_low": ren[int(len(ren) * ICE_LOW_Q)], "snit_low": snit[int(len(snit) * ICE_LOW_Q)],
                  "ren_normal": round(median(ren), 3), "snit_normal": round(median(snit), 3)}
    run: list[dict[str, Any]] = []
    for c in reversed(cycles):
        if not (c["ren"] < bounds["ren_low"] or c["snit"] < bounds["snit_low"]):
            break
        run.append(c)
    run.reverse()
    hours = sum(c["til"] - c["t"] for c in run) / 3600  # driftstimer i løbet
    status = "ice" if len(run) >= ICE_WATCH_N and hours >= ICE_ALARM_H else "watch" if len(run) >= ICE_WATCH_N else "ok"
    out.update(status=status, low_run=len(run), low_hours=round(hours, 1), since=run[0]["t"] if run else None, bounds=bounds)
    return out


def frost_fade(cycles: list[dict[str, Any]], min_n: int = 6) -> dict[str, Any] | None:
    """Faldet i ydelse frem mod afrimningen: fra de første 15 min. af en cyklus (ren flade) til de sidste 10 min. (»slut«),
    delt i husets rolige og hårde cyklusser (under/over median-effekten) – så det kan ses, hvad hård drift koster undervejs,
    ikke kun ved selve afrimningen. Kun cyklusser på mindst 30 min. i rimvejr (under ``FADE_T_OUT`` °C ude).
    None, før der er ``min_n`` cyklusser i hver gruppe."""
    cs = [c for c in cycles if c.get("min", 0) >= 30 and c.get("ude") is not None and c["ude"] < FADE_T_OUT
          and c.get("cop_ren") and c.get("cop_slut") is not None and c.get("kw")]
    if len(cs) < 2 * min_n:
        return None
    mid = median(c["kw"] for c in cs)
    calm, hard = [c for c in cs if c["kw"] <= mid], [c for c in cs if c["kw"] > mid]
    if len(calm) < min_n or len(hard) < min_n:
        return None

    def grp(g: list[dict[str, Any]]) -> dict[str, Any]:
        return {"n": len(g), "kw": round(median(c["kw"] for c in g), 1), "min": round(median(c["min"] for c in g)),
                "cop_ren": round(median(c["cop_ren"] for c in g), 2), "cop_slut": round(median(c["cop_slut"] for c in g), 2),
                "fald_pct": round(100 * median(1 - c["cop_slut"] / c["cop_ren"] for c in g), 1)}

    return {"grænse_kw": round(mid, 1), "rolig": grp(calm), "hård": grp(hard)}


# ---------------------------------------------------------------- opvarmningen: løft → effekt
# Varmepumpen regulerer selv fremløbet til målet. Hvor højt målet står over returen (løftet), er derfor det håndtag, der
# bestemmer effekten: lille løft = rolig drift, stort løft = alt, hvad den kan. Sammenhængen læres af husets egne portioner.
LIFT_MIN_N = 8  # så mange portioner skal en hel grad have, før den tæller
LIFT_MIN_BANDS = 4  # så mange grader skal være målt, før løftet bruges
ECO_RANGE = 0.5  # det rolige område: så stor en del af varmepumpens effektområde (fra den laveste effekt, den holder, til den største)
LIFT_FULL = 0.95  # »alt, hvad den kan«: det laveste løft, der giver så stor en del af den største målte effekt
FADE_T_OUT = 3.0  # rimvejr: under så mange °C ude sætter rimen sig


def _step_at(series: list[tuple[float, float]], t: float) -> float | None:
    """Trinseriens værdi på tidspunktet ``t`` (den seneste ændring før eller på ``t``); None før den første."""
    lo, hi = 0, len(series)
    while lo < hi:
        mid = (lo + hi) // 2
        if series[mid][0] <= t:
            lo = mid + 1
        else:
            hi = mid
    return series[lo - 1][1] if lo else None


def fit_lift(slots: list[Slot], ret: dict[int, float], target: list[tuple[float, float]],
             min_n: int = LIFT_MIN_N, min_bands: int = LIFT_MIN_BANDS) -> list[list[float]]:
    """Løftet → effekt: median kW varme for hver hel grad, fremløbsmålet stod over returen, i stabil drift.

    ``ret``: returens 5-minutters snit {portionens start: °C}; ``target``: fremløbsmålet som trinserie [(tid, °C)], sorteret.
    Portioner, hvor målet blev ændret undervejs, tæller ikke. Tabellen [[løft, kW, antal], …] gøres voksende – et større
    løft giver aldrig mindre effekt; nabograder, der bryder det, får deres fælles (vægtede) effekt – så den kan læses begge
    veje. Tom, når færre end ``min_bands`` grader er målt."""
    by: dict[int, list[float]] = {}
    for s in slots:
        r, sp = ret.get(s.ts), _step_at(target, s.ts)
        if r is None or sp is None or _step_at(target, s.ts + 299) != sp:
            continue
        by.setdefault(round(sp - r), []).append(s.q * 12)
    rows = [[float(k), float(median(v)), len(v)] for k, v in sorted(by.items()) if len(v) >= min_n and k >= 1]
    if len(rows) < min_bands:
        return []
    blocks = [[i, i, r[1] * r[2], r[2]] for i, r in enumerate(rows)]  # [første række, sidste række, sum, antal]
    i = 0
    while i < len(blocks) - 1:
        if blocks[i][2] / blocks[i][3] > blocks[i + 1][2] / blocks[i + 1][3] + 1e-9:
            a, b = blocks[i], blocks.pop(i + 1)
            blocks[i] = [a[0], b[1], a[2] + b[2], a[3] + b[3]]
            i = max(i - 1, 0)
        else:
            i += 1
    out: list[list[float]] = []
    for a, b, tot, n in blocks:
        out += [[rows[j][0], round(tot / n, 2), int(rows[j][2])] for j in range(int(a), int(b) + 1)]
    return out


def lift_for(table: list[list[float]], kw: float) -> float | None:
    """Det laveste løft, der giver ``kw`` (lineært mellem de målte grader); None, når tabellen ikke når så højt."""
    if not table:
        return None
    if kw <= table[0][1]:
        return float(table[0][0])
    for (l0, k0, _n0), (l1, k1, _n1) in zip(table, table[1:]):
        if k1 >= kw:
            return float(l0 + (l1 - l0) * (kw - k0) / (k1 - k0)) if k1 > k0 else float(l1)
    return None


def kw_at(table: list[list[float]], lift: float) -> float | None:
    """Effekten ved et løft (lineært mellem de målte grader, fladt uden for dem)."""
    if not table:
        return None
    if lift <= table[0][0]:
        return float(table[0][1])
    for (l0, k0, _n0), (l1, k1, _n1) in zip(table, table[1:]):
        if lift <= l1:
            return float(k0 + (k1 - k0) * (lift - l0) / (l1 - l0))
    return float(table[-1][1])


def lift_levels(table: list[list[float]], p_min: float | None, p_max: float | None) -> dict[str, Any] | None:
    """Prioritetens løft under opvarmning – så hårdt må varmepumpen presses på vej mod planens fremløb:

    - økonomi: det rolige område – den nederste halvdel (``ECO_RANGE``) af varmepumpens effektområde: løftet, der giver
      effekten midt mellem den laveste, den holder stabilt (``p_min``), og den største (``p_max``). Det er det højeste,
      økonomi kører med uden videre; planen må lægge mindre (ned til den laveste effekt), og mere kun, når det er billigere.
    - balance: midt imellem den effekt og varmepumpens største.
    - komfort: intet loft – målet direkte (står ikke i svaret).
    Løft i hele grader (varmepumpens trin). None, når tabellen ikke er lært, eller roligt og fuldt ikke kan skelnes.

    (Før 0.73.0 var det rolige område 15 % over den laveste stabile effekt – dengang lært som den lave ende af, hvordan
    varmepumpen plejede at køre. Nu er den laveste effekt varmepumpens egen, og det rolige område er sat ud fra dens
    spændvidde; for et typisk anlæg er det samme løft som før.)"""
    if not table or not p_min or not p_max:
        return None
    top = table[-1][1]
    full = next(r[0] for r in table if r[1] >= LIFT_FULL * top)
    eco_kw = p_min + ECO_RANGE * max(p_max - p_min, 0.0)
    le = lift_for(table, eco_kw)
    if le is None:
        return None
    le = max(float(round(le)), table[0][0])
    if le >= full:
        return None
    out: dict[str, Any] = {"economy": {"løft": le, "kw": round(kw_at(table, le) or 0.0, 2)}, "fuld": {"løft": full, "kw": round(top, 2)}}
    lb = lift_for(table, (eco_kw + max(p_max, eco_kw)) / 2)
    if lb is not None:
        lb = max(float(round(lb)), le + 1)
        if lb < full:
            out["balance"] = {"løft": lb, "kw": round(kw_at(table, lb) or 0.0, 2)}
    return out


# ---------------------------------------------------------------- COP pr. døgn
def daily_cop(hours: list[Hour], day_of, steady: Fit | None, days: list[str], unit: float = 1.0) -> dict[str, Any] | None:
    """Varme ÷ el for de givne døgn (lokal dato via ``day_of(ts)``).

    Giver også COP uden varmt vand og hvad den stabile COP-model forventede for
    den samme varme, ved timernes ude- og fremløbstemperatur. ``unit``: COP-modellen er lært af varmemålerens varme;
    er timernes varme rørfølernes, ganges modellen med forholdet mellem dem, så de to står i samme enhed (0.71.0).
    """
    hs = [h for h in hours if day_of(h.ts) in days and h.q is not None and h.e is not None]
    if not hs:
        return None
    q = sum(max(h.q, 0.0) for h in hs)
    e = sum(max(h.e, 0.0) for h in hs)
    sp = [h for h in hs if not (h.dhw or 0) > 0 and not (h.dhw is None and (h.t_flow or 0) > MAX_FLOW_SPACE_HEATING)]
    qs = sum(max(h.q, 0.0) for h in sp)
    es = sum(max(h.e, 0.0) for h in sp)
    exp = None
    if steady is not None and steady.value is not None:
        w = [(h.q, unit * model_cop(steady.extra, h.t_out, h.t_flow, h.q / unit)) for h in sp
             if h.q and h.q > 0.3 and h.t_out is not None and h.t_flow is not None]
        if w:
            exp = sum(x for x, _ in w) / sum(x / max(1.2, m) for x, m in w)
    cop = q / e if e > 0.5 else None
    cop_sp = qs / es if es > 0.5 else None
    return {
        "days": days,
        "heat_kwh": round(q, 1),
        "el_kwh": round(e, 1),
        "cop": None if cop is None else round(cop, 2),
        "cop_without_dhw": None if cop_sp is None else round(cop_sp, 2),
        "dhw_hours": sum(1 for h in hs if (h.dhw or 0) > 0),
        "expected_steady": None if exp is None else round(exp, 2),
        "vs_steady_pct": None if exp is None or cop_sp is None else round((cop_sp / exp - 1) * 100, 1),
        "t_out_mean": round(sum(h.t_out for h in hs if h.t_out is not None) / max(1, sum(1 for h in hs if h.t_out is not None)), 1),
        "hours": len(hs),
    }


# ---------------------------------------------------------------- vejr: vind og sol
SECTORS = ["N", "NØ", "Ø", "SØ", "S", "SV", "V", "NV"]


def wind_sector(u: float, v: float) -> str | None:
    """Retning vinden kommer FRA, ud fra middel-vindvektoren (u = fra øst, v = fra nord)."""
    from math import atan2, degrees, hypot

    if hypot(u, v) < 0.5:
        return None
    b = (degrees(atan2(u, v)) + 360) % 360
    return SECTORS[int(((b + 22.5) % 360) // 45)]


def sun_factor(h: Hour) -> float | None:
    """1 = klar himmel i dagslys, 0 = nat eller helt overskyet."""
    if h.cloud is None or h.uv is None:
        return None
    return (1 - h.cloud / 100) if h.uv > 0 else 0.0


def fit_weather(hours: list[Hour], block_hours: int = 48, min_blocks: int = 15, min_wind_sd: float = 1.0) -> Fit:
    """Varmetab med vind og sol: varme = H·ΔT·(1 + w·vind) − G − S·sol (48-timers blokke).

    Værdien er w i % ekstra varmetab pr. m/s vind. Solens gratis varme S (kW ved
    klar himmel i dagslys) ligger i attributterne.
    """
    known = [h.t_in for h in hours if h.t_in is not None]
    t_in_typ = median(known) if known else None
    blocks: dict[int, list[Hour]] = {}
    for h in hours:
        if h.q is None or h.t_out is None or h.wind is None or sun_factor(h) is None or (h.t_in is None and t_in_typ is None):
            continue
        blocks.setdefault(h.ts // (block_hours * 3600), []).append(h)
    rows, y, winds, touts, suns = [], [], [], [], []
    for hs in blocks.values():
        if len(hs) < block_hours * 0.9:
            continue
        dt = [(h.t_in if h.t_in is not None else t_in_typ) - h.t_out for h in hs]
        q = sum(max(h.q, 0.0) for h in hs if not (h.dhw or 0) >= 30) / len(hs)
        w = sum(h.wind for h in hs) / len(hs)
        sun = sum(sun_factor(h) for h in hs) / len(hs)
        d = sum(dt) / len(dt)
        rows.append([d, d * w, -1.0, -sun])
        y.append(q)
        winds.append(w)
        suns.append(sun)
        touts += [h.t_out for h in hs]
    lo, hi = _range(touts)
    if len(rows) < min_blocks:
        # Til »hvornår ventes det« (0.48.0): blokkene ligger fast i tiden, og den seneste kan være i gang
        last = max(blocks) if blocks else None
        wait = {"have": len(rows), "need": min_blocks, "block_hours": block_hours,
                "last": [last * block_hours * 3600, len(blocks[last])] if last is not None else None}
        return Fit(None, len(rows), t_out_min=lo, t_out_max=hi, note=f"samler vejrdata – kræver {min_blocks} blokke à {block_hours} t",
                   extra={"wait": wait})
    mw = sum(winds) / len(winds)
    sd = sqrt(sum((w - mw) ** 2 for w in winds) / len(winds))
    if sd < min_wind_sd:
        return Fit(None, len(rows), t_out_min=lo, t_out_max=hi, note="for lidt variation i vindstyrke endnu")
    res = ols(rows, y)
    if not res:
        return Fit(None, len(rows), t_out_min=lo, t_out_max=hi, note="kunne ikke tilpasses")
    (h_, hw, g, sg), (se_h, se_hw, _, se_s) = res
    if h_ <= 0:
        return Fit(None, len(rows), t_out_min=lo, t_out_max=hi, note="ingen sammenhæng")
    pred = [sum(b * x for b, x in zip((h_, hw, g, sg), r)) for r in rows]
    r2, rmse = _r2_rmse(y, pred)
    return Fit(
        round(hw / h_ * 100, 2), len(rows), r2, rmse and round(rmse, 3), lo, hi, "fit",
        {"heat_loss_calm_w_k": round(h_ * 1000, 1), "wind_pct_se": round(se_hw / h_ * 100, 2),
         "sun_kw_clear": round(sg, 2), "sun_kw_se": round(se_s, 2), "gains_w": round(g * 1000, 0),
         "wind_mean_ms": round(mw, 1), "sun_mean": round(sum(suns) / len(suns), 3), "value_is": "% ekstra varmetab pr. m/s vind"},
    )


def blocks_ready_at(have: int, need: int, block_hours: int, last: list[int] | tuple[int, int] | None, now: float,
                    share: float = 0.9) -> float:
    """Hvornår de manglende blokke er samlet (0.48.0). Blokkene ligger fast i tiden (fra 1970 i UTC), og en blok tæller, når
    mindst ``share`` af dens timer har data. Den igangværende blok tæller med, medmindre den allerede mangler for meget.
    ``last``: (start, timer med data) for den seneste blok. Giver slutningen af den sidste blok, der mangler."""
    if have >= need:
        return now
    b = block_hours * 3600
    cur = int(now // b)
    got = int(last[1]) if last and int(last[0]) // b == cur else 0
    lost = (now - cur * b) / 3600 - got > block_hours * (1 - share) + 1
    return float((cur + (1 if lost else 0) + need - have) * b)


def share_ready_at(have: int, total: int, window_h: int, now: float, share: float = 0.5) -> float | None:
    """Hvornår mere end ``share`` af rummets timer har vejrdata (0.48.0). Der kommer én time med data til pr. time; er
    vinduet fuldt (``window_h``), falder den ældste time samtidig ud – ellers vokser vinduet med."""
    if total <= 0:
        return None
    if have > share * total:
        return now
    x = (floor(share * total) + 1 - have) if total >= window_h - 24 else (floor((share * total - have) / (1 - share)) + 1)
    return now + max(1, x) * 3600


def fit_wind_sectors(hours: list[Hour], min_hours: int = 6) -> dict[str, Any]:
    """Afkøling i pauser uden varme pr. vindretning (grader i timen ved 20 graders forskel)."""
    by: dict[str, list[float]] = {}
    sh = sorted(hours, key=lambda h: h.ts)
    for a, b in zip(sh, sh[1:]):
        if b.ts - a.ts != 3600 or None in (a.q, b.q, a.t_in, b.t_in, b.t_out, b.wind_u, b.wind_v):
            continue
        if a.q > 0.05 or b.q > 0.05:
            continue
        dt = (a.t_in + b.t_in) / 2 - b.t_out
        sec = wind_sector(b.wind_u, b.wind_v)
        if dt < 5 or sec is None:
            continue
        by.setdefault(sec, []).append((a.t_in - b.t_in) / dt * 20)
    return {k: {"hours": len(v), "k_per_hour_at_20k": round(median(v), 3) if len(v) >= min_hours else None}
            for k, v in sorted(by.items(), key=lambda kv: SECTORS.index(kv[0]))}


# ---------------------------------------------------------------- rummodel
@dataclass
class RoomHour:
    ts: int
    t_room: float | None
    t_out: float | None
    q: float | None = None  # varme til huset i timen (kWh), når der kun er én varmekilde
    sun: float | None = None  # 0–1, klar himmel i dagslys
    aired: bool = False  # udluftning markeret i denne time
    inputs: dict[str, float | None] | None = None  # kWh pr. varmekilde (varme eller el)
    neighbours: dict[str, float | None] | None = None  # temperatur i nabozoner (fx kælder, trappeopgang)
    wind: float | None = None  # vind, m/s (middel i timen) – til rummets egen vindfølsomhed (0.43.0)


def _inp(h: RoomHour, k: str) -> float | None:
    return h.inputs.get(k) if h.inputs is not None else h.q


def run_frac(v: float | None) -> float:
    """Andel af timen en luft-luft-enhed kørte, ud fra timens el (kWh): 1 fra AIR_RUN_KWH og op, delvist under."""
    return 0.0 if v is None else min(1.0, max(v, 0.0) / AIR_RUN_KWH)


def out_factor(gain: float | None, ref: float | None, t_out: float | None) -> float:
    """Varme pr. kWh el i forhold til ved ``ref`` grader ude (0.71.0): 1 + gain·(ude − ref), inden for OUT_FACTOR_RANGE.
    1, når tallet eller udetemperaturen ikke kendes."""
    if not gain or ref is None or t_out is None:
        return 1.0
    return min(OUT_FACTOR_RANGE[1], max(OUT_FACTOR_RANGE[0], 1.0 + gain * (t_out - ref)))


def pool_out_gain(probes: list[tuple[float, float]]) -> dict[str, Any]:
    """En luft-luft-kildes varme pr. kWh el efter udetemperaturen (pr. °C) ud fra rummenes skøn og standardtallet.

    ``probes``: [(skøn pr. °C, usikkerhed)] – ét pr. rum ved kilden (``fit_room`` med ``probe``). Rummene vejes med deres
    usikkerhed (aldrig sikrere end standardtallet) plus deres indbyrdes uenighed (er de uenige, ved ingen af dem det), og det
    samlede skøn vejes sammen med standardtallet OUT_GAIN_PRIOR ± OUT_GAIN_PRIOR_SE. ``data_share`` er målingernes vægt i
    resultatet (0–1)."""
    pts = [(g, max(se * OUT_GAIN_SE_INFLATE, OUT_GAIN_ROOM_SE_MIN)) for g, se in probes if se and se > 0]
    out: dict[str, Any] = {"gain": OUT_GAIN_PRIOR, "data_share": 0.0, "rooms": len(pts), "data_gain": None, "data_se": None,
                           "prior": OUT_GAIN_PRIOR}
    if not pts:
        return out
    w = [1 / se ** 2 for _g, se in pts]
    mean = sum(wi * g for wi, (g, _se) in zip(w, pts)) / sum(w)
    tau2 = 0.0
    if len(pts) > 1:
        q = sum(wi * (g - mean) ** 2 for wi, (g, _se) in zip(w, pts))
        c = sum(w) - sum(wi * wi for wi in w) / sum(w)
        tau2 = max(0.0, (q - (len(pts) - 1)) / c) if c > 0 else 0.0
    w2 = [1 / (se ** 2 + tau2) for _g, se in pts]
    d = sum(wi * g for wi, (g, _se) in zip(w2, pts)) / sum(w2)
    dw, pw = sum(w2), 1 / OUT_GAIN_PRIOR_SE ** 2
    gain = (OUT_GAIN_PRIOR * pw + d * dw) / (pw + dw)
    out.update(gain=round(min(OUT_GAIN_RANGE[1], max(OUT_GAIN_RANGE[0], gain)), 4), data_share=round(dw / (pw + dw), 2),
               data_gain=round(d, 4), data_se=round(sqrt(1 / dw), 4))
    return out


def fit_room(hours: list[RoomHour], block: int = 6, step: int = 3, min_blocks: int = 40, min_coverage: float = 0.6,
             run_keys: frozenset[str] | set[str] = frozenset(), out_gain: dict[str, tuple[float, float]] | None = None,
             probe: dict[str, float] | None = None) -> Fit:
    """Hvordan et rum opfører sig, lært af historikken (blokke à 6 timer).

    Temperaturændring over blokken = Σ_kilder (a·kWh nu + a2·kWh de foregående 6
    timer) + b·(ude − rum)·timer + c (gratis varme) [+ s·sol] [+ Σ_naboer n·(nabo − rum)·timer].
    Hver varmekilde får sin egen virkning, så modellen selv finder ud af, hvem der
    varmer rummet. En kilde med data i hele perioden (mindst 60 % af blokkene) er
    altid med. En nyere kilde tages med, så snart der er blokke nok med data fra
    alle kilder, og den har en tydelig virkning på netop dette rum (mindst 2
    standardfejl) – ellers bruges hele perioden uden den.
    Blokke med udluftning udelades, og afvigere (over 3× den typiske afvigelse)
    sorteres fra, før der tilpasses igen.

    Luft-luft-kilder (``run_keys``, 0.43.0) får et led mere: timer, enheden kørte (``run_frac``). Blæseren flytter varm
    luft også på de lave trin, og den varme følger ikke kWh el – uden leddet ender den i den gratis varme, og rummene
    forudsiges at holde meget bedre, end de gør, når enheden er slukket.

    Varme pr. kWh el efter udetemperaturen (0.71.0): med ``out_gain`` = {kilde: (pr. °C, reference)} ganges kildens el i
    hver time med ``out_factor`` – en luft-luft-varmepumpe giver mere varme pr. kWh el, jo varmere det er ude. Tallene står
    så i kildens koefficienter (``out_gain``/``out_ref``), og alle, der bruger modellen, ganger på samme måde.
    ``probe`` = {kilde: reference} giver i stedet rummets eget skøn over tallet (``extra["out_probe"]``: pr. °C og
    usikkerhed) til ``pool_out_gain`` – modellen fra en sådan tilpasning bruges ikke.

    Værdien er rummets afkøling i °C pr. time ved 20 graders forskel mellem inde
    og ude – det tal falder, når rummet bliver bedre isoleret.
    """
    og = out_gain or {}

    def eff(h: RoomHour, k: str) -> float:
        v = max(_inp(h, k), 0.0)
        return v * out_factor(*og[k], h.t_out) if k in og else v

    hs = sorted(hours, key=lambda h: h.ts)
    idx = {h.ts: h for h in hs}
    keys = sorted({k for h in hs for k in (h.inputs or {})}) if any(h.inputs is not None for h in hs) else ["q"]
    cands = []
    aired_blocks = 0
    for i in range(block, len(hs) - block + 1, step):
        cur = [idx.get(hs[i].ts + k * 3600) for k in range(block)]
        prev = [idx.get(hs[i].ts - (block - k) * 3600) for k in range(block)]
        if None in cur or None in prev:
            continue
        if any(h.aired for h in cur):
            aired_blocks += 1
            continue
        if any(h.t_out is None or h.t_room is None for h in cur) or prev[-1].t_room is None:
            continue
        cands.append((cur, prev))
    cover = {k: sum(1 for cur, prev in cands if all(_inp(h, k) is not None for h in cur + prev)) / max(1, len(cands)) for k in keys}
    dense = [k for k in keys if cover[k] >= min_coverage]
    sparse = sorted((k for k in keys if k not in dense and cover[k] > 0), key=lambda k: -cover[k])
    n_sun = sum(1 for h in hs if h.sun is not None)
    # Lang historik (0.83.0) rækker længere tilbage end vejrdata: solen læres da af timerne med vejrdata, og timer uden får et
    # led for sig (antal timer uden vejrdata i blokken), så de stadig lærer rummets øvrige tal (0.87.1)
    sun_gap = n_sun <= len(hs) * 0.5 and n_sun >= ROOM_SUN_MIN_HOURS
    use_sun = n_sun > len(hs) * 0.5 or sun_gap
    nkeys = sorted({k for h in hs for k in (h.neighbours or {})})
    ncover = {k: sum(1 for cur, _ in cands if all((h.neighbours or {}).get(k) is not None for h in cur)) / max(1, len(cands)) for k in nkeys}
    ndense = [k for k in nkeys if ncover[k] >= min_coverage]
    nsparse = sorted((k for k in nkeys if k not in ndense and ncover[k] > 0), key=lambda k: -ncover[k])

    def fit(use: list[str], nuse: list[str]) -> dict[str, Any] | None:
        rows, y, touts, blocks = [], [], [], []
        elig = [(cur, prev) for cur, prev in cands
                if not any(_inp(h, k) is None for k in use for h in cur + prev)
                # Med sol i modellen tæller kun blokke med vejrdata – en time uden data er ikke »ingen sol« (0.41.0)
                and not (use_sun and not sun_gap and any(h.sun is None for h in cur))
                and not any((h.neighbours or {}).get(k) is None for k in nuse for h in cur)]
        # Rummets egen vindfølsomhed (0.43.0), når vinden er kendt i mindst WIND_ROOM_COVER af de brugbare blokke (og mindst
        # min_blocks) – så læres modellen af de blokke, der har vind (0.43.2: 30 % i stedet for halvdelen; vinden samles først
        # fra en senere dato end rummenes øvrige data, og på 1. sal var vindens virkning tydelig på de nyeste uger)
        nwind = sum(1 for cur, _ in elig if all(h.wind is not None for h in cur))
        use_wind = nwind >= max(min_blocks, WIND_ROOM_COVER * len(elig))
        for cur, prev in elig:
            if use_wind and any(h.wind is None for h in cur):
                continue
            r: list[float] = []
            for k in use:
                r += [sum(eff(h, k) for h in cur), sum(eff(h, k) for h in prev)]
            r += [sum(h.t_out - cur[0].t_room for h in cur), 1.0]
            if use_sun:
                r.append(sum(h.sun or 0.0 for h in cur))
            for k in nuse:
                r.append(sum(h.neighbours[k] - cur[0].t_room for h in cur))
            for k in use:
                if k in run_keys:
                    r.append(sum(run_frac(_inp(h, k)) for h in cur))
            for k in use:
                if probe and k in probe:
                    r.append(sum(max(_inp(h, k), 0.0) * (h.t_out - probe[k]) for h in cur))  # el × grader over referencen
            if sun_gap:
                r.append(float(sum(1 for h in cur if h.sun is None)))  # timer uden vejrdata: deres sol står i dette led
            if use_wind:
                r.append(sum(h.wind * (h.t_out - cur[0].t_room) for h in cur))  # ekstra afkøling pr. m/s – står sidst
            rows.append(r)
            blocks.append(cur)
            # Ændringen over de samme 6 timer, som tilførslen er summeret over (fra timen før blokken til dens sidste time).
            # Før 0.10.0 dækkede ændringen kun 5 timer, så alle rum blev forudsagt ca. 17 % for langsomt.
            y.append(cur[-1].t_room - prev[-1].t_room)
            touts += [h.t_out for h in cur]
        if len(rows) < min_blocks:
            return None
        res = ols(rows, y)
        if not res:
            return None
        beta, _ = res
        resid = [v - sum(b * x for b, x in zip(beta, r)) for r, v in zip(rows, y)]
        mad = median(abs(e) for e in resid) or 1e-6
        keep = [k for k, e in enumerate(resid) if abs(e) <= 3 * 1.4826 * mad]
        rows2, y2 = [rows[k] for k in keep], [y[k] for k in keep]
        res = ols(rows2, y2)
        if not res:
            return None
        beta, se = res
        pred = [sum(bb * x for bb, x in zip(beta, r)) for r in rows2]
        r2, rmse = _r2_rmse(y2, pred)
        sc = 2 * len(use) + 2  # solens søjle: efter kilderne, afkølingen og den gratis varme
        sun_mean = sum(r[sc] for r in rows2) / (len(rows2) * block) if use_sun and rows2 else None
        if sun_gap and rows2:
            known = [h.sun for k in keep for h in blocks[k] if h.sun is not None]
            sun_mean = sum(known) / len(known) if known else None
        wind_mean = None
        if use_wind:
            kept = [blocks[k] for k in keep]
            wind_mean = sum(h.wind for cur in kept for h in cur) / (len(kept) * block) if kept else None
        return {"use": use, "nuse": nuse, "beta": beta, "se": se, "n": len(rows2), "r2": r2, "rmse": rmse, "outliers": len(rows) - len(keep),
                "touts": touts, "sun_mean": sun_mean, "rk": [k for k in use if k in run_keys], "wind": use_wind, "wind_mean": wind_mean,
                "pk": [k for k in use if probe and k in probe]}

    best = fit(dense, ndense) if dense else None
    added: list[str] = []
    for k in sparse:
        base_use = (best or {}).get("use", dense)
        cand = fit(base_use + [k], (best or {}).get("nuse", ndense))
        if cand is None:
            continue
        i = 2 * cand["use"].index(k)
        tot = cand["beta"][i] + cand["beta"][i + 1]
        se_tot = sqrt(cand["se"][i] ** 2 + cand["se"][i + 1] ** 2) or 1e-9
        if best is None or (tot > 0 and tot / se_tot >= 2):
            best = cand
            added.append(k)
    # Nabozoner med kortere historik tages med, når de har en tydelig virkning (mindst 2 standardfejl)
    for k in nsparse:
        if best is None:
            break
        cand = fit(best["use"], best["nuse"] + [k])
        if cand is None:
            continue
        j = 2 * len(cand["use"]) + 2 + (1 if use_sun else 0) + cand["nuse"].index(k)
        if cand["se"][j] > 0 and abs(cand["beta"][j] / cand["se"][j]) >= 2:
            best = cand
            added.append(k)
    # (0.96.0) En nabozone kan ikke køle rummet, når den er varmere: en negativ kobling er en sammenblanding (fx en ventilation,
    # der samtidig varmer naboen og køler rummet), ikke fysik. Den tages ud, og der regnes igen – den mest negative først
    neg_nb: list[str] = []
    while best is not None and best["nuse"]:
        j0 = 2 * len(best["use"]) + 2 + (1 if use_sun else 0)
        worst = min(range(len(best["nuse"])), key=lambda i: best["beta"][j0 + i])
        if best["beta"][j0 + worst] >= 0:
            break
        k = best["nuse"][worst]
        cand = fit(best["use"], [x for x in best["nuse"] if x != k])
        if cand is None:
            break
        best = cand
        neg_nb.append(k)
    use = (best or {}).get("use", [])
    nuse = (best or {}).get("nuse", [])
    skipped = [k for k in keys if k not in use]
    # Timer med vejrdata (solen kommer først med, når over halvdelen af rummets timer har dem) – til »hvornår« (0.48.0)
    base_extra = {"aired_blocks_skipped": aired_blocks, "sources_too_little_data": skipped, "sun_hours": n_sun, "room_hours": len(hs),
                  **({"neighbours_negative_dropped": neg_nb} if neg_nb else {}),
                  **({"sun_gap": True} if sun_gap else {})}
    if best is None:
        return Fit(None, 0, note="for få blokke à 6 timer endnu" if keys else "ingen varmekilde", extra=base_extra)
    beta, se, rmse = best["beta"], best["se"], best["rmse"]
    lo, hi = _range(best["touts"])
    n_src = 2 * len(use)
    b, c = beta[n_src], beta[n_src + 1]
    s = beta[n_src + 2] if use_sun else None
    nb0 = n_src + 2 + (1 if use_sun else 0)
    neighbours = {k: {"per_h_k": round(beta[nb0 + i], 4), "se": round(se[nb0 + i], 4),
                      "k_per_hour_at_5k": round(beta[nb0 + i] * 5, 3)} for i, k in enumerate(nuse)}
    # Rummets vind (0.43.0): b er afkølingen i stille vejr, bw det ekstra pr. m/s; værdien er afkølingen ved blokkenes snitvind
    bw = beta[-1] if best.get("wind") else None
    se_w = se[-1] if best.get("wind") else None
    wm = best.get("wind_mean")
    b_eff = b + (bw * wm if bw is not None and wm is not None else 0.0)
    if b_eff <= 0:
        return Fit(None, best["n"], best["r2"], rmse, lo, hi, note="rummet falder ikke med kulden – for lidt data", extra=base_extra)
    per_source = {k: {"now": round(beta[2 * i], 4), "delayed": round(beta[2 * i + 1], 4),
                      "total": round(beta[2 * i] + beta[2 * i + 1], 4), "se_now": round(se[2 * i], 4)} for i, k in enumerate(use)}
    nr0 = nb0 + len(nuse)  # luft-luft-kildernes kører-led står sidst
    for i, k in enumerate(best.get("rk") or []):
        per_source[k]["run"] = round(beta[nr0 + i], 4)  # °C pr. time, enheden kører (ud over kWh el)
        per_source[k]["se_run"] = round(se[nr0 + i], 4)
    for k in use:
        if k in og:
            per_source[k]["out_gain"], per_source[k]["out_ref"] = round(og[k][0], 4), round(og[k][1], 2)
    # Rummets eget skøn over varmen pr. kWh el efter udetemperaturen: leddets tal delt med virkningen pr. kWh el
    np0 = nr0 + len(best.get("rk") or [])
    out_probe: dict[str, dict[str, float]] = {}
    for i, k in enumerate(best.get("pk") or []):
        a, se_a = beta[2 * use.index(k)], se[2 * use.index(k)]
        g, se_g = beta[np0 + i], se[np0 + i]
        if a > 0 and se_a > 0 and a / se_a >= OUT_GAIN_MIN_T and se_g > 0:
            out_probe[k] = {"gain": round(g / a, 4), "se": round(sqrt(se_g ** 2 + (g / a * se_a) ** 2) / a, 4)}
    first = per_source[use[0]]
    return Fit(
        round(b_eff * 20, 3), best["n"], best["r2"], rmse and round(rmse, 2), lo, hi, "fit",
        {"time_constant_h": round(1 / b_eff, 0),
         "heat_now_k_per_kwh": first["now"], "heat_delayed_k_per_kwh": first["delayed"],
         "sources": per_source,
         "sources_added_recent": added or None,
         "neighbours": neighbours or None, **({"neighbours_negative_dropped": neg_nb} if neg_nb else {}),
         "free_heat_k_per_day": round(c * 24 / block, 2),
         "sun_k_per_clear_hour": None if s is None else round(s, 3),
         "sun_se": None if s is None else round(se[n_src + 2], 4),
         "sun_mean_per_hour": None if best.get("sun_mean") is None else round(best["sun_mean"], 3),
         # ekstra afkøling (°C/t ved 20 K) pr. m/s vind over/under snittet, dens usikkerhed og snitvinden
         "wind_k_per_ms": None if bw is None else round(bw * 20, 4), "wind_se": None if se_w is None else round(se_w * 20, 4),
         "wind_mean_ms": None if wm is None or bw is None else round(wm, 2),
         "accuracy_6h_k": rmse and round(rmse, 2),
         "aired_blocks_skipped": aired_blocks, "outliers_skipped": best["outliers"], "sources_too_little_data": skipped or None,
         "sun_hours": n_sun, "room_hours": len(hs), **({"sun_gap": True} if sun_gap else {}),
         **({"out_probe": out_probe} if probe else {}),
         "value_is": "°C pr. time rummet falder ved 20 graders forskel mellem inde og ude"},
    )


AIRING_EXCUSE_S = 1800  # et fald fra 30 min. før til 30 min. efter, at rummets luft-luft-enhed stoppede, er enheden (0.51.0)


def pick_history(hours: list[RoomHour], fit_fn: Any, base_h: int, hold_h: int) -> tuple[list[RoomHour], dict[str, Any] | None]:
    """Hvor lang historik rummet skal lære af (0.83.0): den, der forudsiger de seneste ``hold_h`` timer bedst.

    Mere data er kun bedre, når huset er det samme som dengang. Det afgøres ikke af datoer, men af en prøve: modellen læres
    på vinduet (``base_h`` timer), det dobbelte, det firedobbelte … og hele historikken – hver gang uden de seneste
    ``hold_h`` timer – og afprøves på dem, som planen bruger den (``validate_room``, 6 timer frem). En længere historik
    vælges kun, når den rammer sikkert bedre end den hidtil bedste (mindst 2 standardfejl på fejlen, ca. fejl ÷ √(2 × antal
    afprøvninger)); ellers gælder vinduet som før. Giver (timerne, der skal læres af,
    {dage, prøvet: {dage: fejl}, afprøvet_på_døgn}) – None som andet led, når der ikke er mere historik end vinduet, eller
    vinduet ikke kan afprøves."""
    got = [h.ts for h in hours if h.t_room is not None and h.t_out is not None]
    if not got:
        return hours, None
    end = max(h.ts for h in hours)
    base = [h for h in hours if h.ts > end - base_h * 3600]
    span = int((end - min(got)) // 3600) + 1
    if span < base_h * 1.25 or base_h <= 2 * hold_h:
        return base, None
    cut = end - hold_h * 3600
    test = [h for h in hours if h.ts > cut - 8 * 3600]  # med de timer før, afprøvningen starter fra
    cands, c = [base_h], base_h * 2
    while c < span:
        cands.append(c)
        c *= 2
    cands.append(span)
    tried: dict[int, float | None] = {}
    best, best_err = base_h, None
    for c in cands:
        f = fit_fn([h for h in hours if end - c * 3600 < h.ts <= cut])
        v = validate_room(test, f) if f.value is not None else None
        tried[c] = v["rmse"] if v else None
        if c == base_h:
            if v is None:
                return base, None
            best_err = v["rmse"]
        elif v is not None and v["rmse"] < best_err - 2 * best_err / sqrt(2 * max(v["n"], 1)):
            best, best_err = c, v["rmse"]
    return ([h for h in hours if h.ts > end - best * 3600],
            {"dage": round(best / 24), "prøvet": {str(round(k / 24)): e for k, e in tried.items()}, "afprøvet_på_døgn": round(hold_h / 24)})


def detect_airing(five_min: list[tuple[int, float]], drop: float = 0.3, window: int = 900, after: int = 3 * 3600,
                  excuse: list[float] | None = None) -> set[int]:
    """Timer (start) der skal udelades pga. udluftning: rummet faldt mindst ``drop``
    grader inden for ``window`` sekunder. Timerne indtil ``after`` sekunder efter markeres. Et fald, der begynder højst
    AIRING_EXCUSE_S fra et af tidspunkterne i ``excuse`` (rummets luft-luft-enhed stoppede eller skruede ned, 0.51.0), er
    enheden og ikke en udluftning."""
    pts = sorted(five_min)
    ex = sorted(excuse or [])
    hours: set[int] = set()
    for i, (t, v) in enumerate(pts):
        for t2, v2 in pts[i + 1:]:
            if t2 - t > window:
                break
            if v - v2 >= drop:
                j = bisect_left(ex, t - AIRING_EXCUSE_S)
                if not (j < len(ex) and ex[j] <= t + AIRING_EXCUSE_S):
                    h = t // 3600 * 3600
                    for k in range(0, after + 3600, 3600):
                        hours.add(h + k)
                break
    return hours


def unit_stops(power: list[tuple[float, float | None]], hi: float = 150.0, frac: float = 0.4, look: int = 1200) -> list[float]:
    """Tidspunkter, hvor en luft-luft-enhed stoppede eller skruede kraftigt ned (0.51.0): effekten (fx 5-minutters middel,
    W) faldt til højst ``frac`` af det højeste i de foregående ``look`` sekunder, og det højeste var mindst ``hi`` W.
    Ét tidspunkt pr. fald."""
    out: list[float] = []
    win: deque[tuple[float, float]] = deque()  # (t, v) med faldende v: det højeste i vinduet står først
    for t, v in sorted((t, v) for t, v in power if v is not None):
        while win and win[0][0] < t - look:
            win.popleft()
        if win and win[0][1] >= hi and v <= frac * win[0][1] and (not out or t - out[-1] > look):
            out.append(t)
        while win and win[-1][1] <= v:
            win.pop()
        win.append((t, v))
    return out


def daily_el(hours: list[Hour], day_of, days: list[str]) -> dict[str, Any] | None:
    """El pr. døgn for en varmekilde uden varmemåler (fx luft-luft)."""
    hs = [h for h in hours if day_of(h.ts) in days and h.e is not None]
    if not hs:
        return None
    touts = [h.t_out for h in hs if h.t_out is not None]
    return {"days": days, "el_kwh": round(sum(max(h.e, 0.0) for h in hs), 2),
            "t_out_mean": round(sum(touts) / len(touts), 1) if touts else None, "hours": len(hs)}


def sun_terms(ex: dict[str, Any]) -> tuple[float, float, float]:
    """Et rums sol, som planen bruger den (0.41.0): (°C pr. time med klar sol, gennemsnitlig sol pr. time, tillæg til den
    gratis varme pr. time). Et sikkert sol-led (positivt, højst SUN_ROOM_MAX, mindst SUN_MIN_T gange usikkerheden) bruges time
    for time; et usikkert lægges som gennemsnit i den gratis varme, så snittet stadig passer; uden sol-led ligger solen
    allerede i den gratis varme."""
    def num(v: Any) -> float | None:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None
    sk, se, mean = num(ex.get("sun_k_per_clear_hour")), num(ex.get("sun_se")), num(ex.get("sun_mean_per_hour"))
    if sk is None or mean is None:
        return 0.0, 0.0, 0.0
    if 0 < sk <= SUN_ROOM_MAX and se is not None and sk >= SUN_MIN_T * se:
        return sk, mean, 0.0
    return 0.0, 0.0, sk * mean


def wind_terms(ex: dict[str, Any], value: float | None = None) -> tuple[float, float]:
    """Et rums vind, som planen bruger den (0.43.0): (ekstra afkøling pr. time pr. grad pr. m/s, rummets snitvind). Kun et sikkert
    vindled (positivt, højst WIND_ROOM_MAX °C/t ved 20 K pr. m/s, mindst WIND_ROOM_MIN_T gange usikkerheden) – ellers (0, 0):
    rummets afkøling er allerede afkølingen ved snitvinden.

    ``value`` (rummets afkøling ved 20 K og snitvind): vinden må højst stå for WIND_ROOM_SHARE af den (0.44.0) – ellers ville
    et rum, hvor tallene ikke kan skille vind fra resten, slet ikke køle i stille vejr og dobbelt i blæst."""
    def num(v: Any) -> float | None:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None
    w, se, mean = num(ex.get("wind_k_per_ms")), num(ex.get("wind_se")), num(ex.get("wind_mean_ms"))
    if w is None or mean is None or se is None or not 0 < w <= WIND_ROOM_MAX or w < WIND_ROOM_MIN_T * se:
        return 0.0, 0.0
    if value is not None and value > 0 and mean > 0:
        w = min(w, WIND_ROOM_SHARE * value / mean)
    return w / 20, mean


def validate_room(hours: list[RoomHour], fit: Fit, window: int = 6, step: int = 3, min_windows: int = 20,
                  off_window: int = 4) -> dict[str, Any] | None:
    """Rummodellen afprøvet, som planen bruger den: 6 timer frem fra den målte starttemperatur med den målte tilførsel.

    Giver en ærlig præcision (afvigere tæller med) og en eventuel skævhed. Solen regnes som i planen (``sun_terms``) med den
    målte sol i timen. Tidsvinduer med udluftning eller manglende data springes over.

    Desuden (0.43.0) afprøvet i ``off_window`` timer, hvor kilderne stod (fx røde perioder): ``off`` = præcision, skævhed og
    antal vinduer. En negativ skævhed her betyder, at rummet falder hurtigere uden varme, end modellen tror."""
    ex = fit.extra or {}
    if fit.value is None or not ex.get("sources"):
        return None
    cool = fit.value / 20
    sun_k, sun_mean, sun_free = sun_terms(ex)
    free = float(ex.get("free_heat_k_per_day") or 0.0) / 24 + sun_free
    srcs = {k: (float(v.get("now") or 0.0), float(v.get("delayed") or 0.0)) for k, v in ex["sources"].items()}
    runs = {k: float(v.get("run") or 0.0) for k, v in ex["sources"].items()}
    outs = {k: (v.get("out_gain"), v.get("out_ref")) for k, v in ex["sources"].items()}  # varme pr. kWh el efter ude (0.71.0)
    nbs = {k: float(v.get("per_h_k") or 0.0) for k, v in (ex.get("neighbours") or {}).items()}
    wk, wmean = wind_terms(ex, fit.value)
    by = {h.ts: h for h in hours}

    def run(t0: int, w: int, need_off: bool) -> float | None:
        """Afvigelsen (målt − forudsagt) efter ``w`` timer: fra timen før ``t0`` (start) med tilførslen i timerne t0 … t0+w−1
        til den sidste af dem – samme opstilling som læringen (0.43.0: før var tilførslen forskudt én time). None, når data
        mangler (eller kilderne kørte, når ``need_off``)."""
        start = by.get(t0 - 3600)
        hrs = [by.get(t0 + k * 3600) for k in range(w)]
        prev = [by.get(t0 + (k - window) * 3600) for k in range(w)]
        if start is None or start.t_room is None or any(h is None or h.t_room is None or h.aired for h in hrs) or any(h is None for h in prev):
            return None
        t = start.t_room
        for h, hp in zip(hrs, prev):
            qs = [(_inp(h, s), _inp(hp, s)) for s in srcs]
            tn = [(h.neighbours or {}).get(n) for n in nbs]
            if h.t_out is None or any(a is None or b is None for a, b in qs) or any(x is None for x in tn):
                return None
            if need_off and any(max(a, 0.0) > 0.02 for a, _b in qs):
                return None
            ck = cool + (wk * ((h.wind if h.wind is not None else wmean) - wmean) if wk else 0.0)
            t = (t + sum(an * max(a, 0.0) * out_factor(*outs[s], h.t_out) + ad * max(b, 0.0) * out_factor(*outs[s], hp.t_out)
                         for (s, (an, ad)), (a, b) in zip(srcs.items(), qs)) + ck * (h.t_out - t) + free
                 + sun_k * (h.sun if h.sun is not None else sun_mean)
                 + sum(runs[s] * run_frac(a) for s, (a, _b) in zip(srcs, qs))
                 + sum(kk * (x - t) for kk, x in zip(nbs.values(), tn)))
        return hrs[-1].t_room - t

    ts_all = sorted(by)
    errs = [e for t0 in ts_all[::step] if (e := run(t0, window, False)) is not None]
    errs_off = [e for t0 in ts_all if (e := run(t0, off_window, True)) is not None]  # alle starttimer: vinduerne er få
    if len(errs) < min_windows:
        return None
    n = len(errs)
    out = {"rmse": round(sqrt(sum(e * e for e in errs) / n), 2), "bias": round(sum(errs) / n, 2), "n": n}
    if len(errs_off) >= OFF_MIN_WINDOWS:
        m = len(errs_off)
        out["off"] = {"rmse": round(sqrt(sum(e * e for e in errs_off) / m), 2), "bias": round(sum(errs_off) / m, 2), "n": m}
    return out

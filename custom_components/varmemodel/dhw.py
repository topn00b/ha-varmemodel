"""Varmt vand: tankens model lært af målinger, og en plan for hvornår der skal varmes.

Ren regning uden Home Assistant, så den kan afprøves alene. Tanken beskrives med få tal, der alle læres af husets egne
målinger (``learn_tank``): tabet i ro, forbruget time for time på døgnet, hvor hurtigt varmepumpen varmer tanken, hvad en
grad koster i el, og hvor langt under målet tanken skal være, før varmepumpen går i gang. Planen (``plan_dhw``) lægger
opvarmningerne i de billigste frie timer, så tanken holder brugerens mindste-temperatur – også gennem en lang blokering,
så godt det kan lade sig gøre.

De eneste faste tal er brugerens egne tre temperaturer (mindst, normalt, højt); alt andet er lært.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any

GRID = 0.1  # °C: planens opløsning for tanktemperaturen (følerens)
USE_MIN = 0.1  # °C: en time på døgnet, hvor forbruget i gennemsnit tager mindst så meget (følerens opløsning), er brugstid
LOSS_WIN, LOSS_MIN = 6, 4  # timer: vinduet, tabet i ro måles over, og det korteste rolige stræk, der tæller
T_LO, T_HI = 5.0, 70.0  # planens temperaturområde
# El pr. °C mod udetemperaturen (0.78.1): mindst så mange opvarmninger over mindst så mange °C ude; gemt i højst så mange døgn
EL_OUT_MIN_N, EL_OUT_MIN_SPAN, EL_OUT_DAYS, EL_OUT_KEEP = 12, 5.0, 120, 300
EL_OUT_MAX = 2.0  # planen regner højst med dobbelt/halv el pr. °C af den grund


@dataclass
class TankModel:
    """Tanken, som målingerne viser den. Standardværdierne bruges kun, til der er data nok (``learned`` siger, hvad der er lært)."""

    loss: float = 0.02  # andel af (tank − omgivelser), tanken taber pr. time i ro
    amb: float = 20.0  # omgivelsernes temperatur (°C)
    draw: list[float] = field(default_factory=lambda: [0.0] * 24)  # forventet fald fra forbrug pr. time på døgnet (°C)
    heat: float = 0.3  # °C pr. minut under en opvarmning
    el: float = 0.12  # kWh el pr. °C
    gap: float = 5.0  # varmepumpen starter en opvarmning, når tanken ligger mindst så meget under målet (°C)
    # Vagten har set, at varmepumpen først gik i gang længere nede end startgrænsen (fx efter en ændring på dens eget panel):
    # startgrænsen er rettet til det, der blev set, og kun opvarmninger efter dette tidspunkt tæller for den (0.45.0)
    gap_t: float = 0.0
    pause: float = 10.0  # minutter uden rumvarme omkring en opvarmning (kompressoren står ved skiftet til og fra varmt vand)
    hours: int = 0  # timer i ro, tab og forbrug er lært af
    runs: int = 0  # opvarmninger, opvarmning, el og startgrænse er lært af
    dry: int = 0  # rolige vinduer uden vandforbrug ifølge vandmåleren, tabet er lært af (0 = uden vandmåler, 0.56.0)
    # Udetemperaturen (0.78.1): el pr. °C ændrer sig med så stor en andel pr. °C ude omkring ``el_ref`` (negativ = billigere
    # i mildt vejr). 0 = ikke lært: bruges kun, når opvarmningerne selv viser det sikkert (se ``el_out_fit``).
    el_out: float = 0.0
    el_ref: float = 0.0
    el_n: int = 0  # opvarmninger, sammenhængen er lært af
    # de opvarmninger, varmepumpen har lavet alene: (tidspunkt, ude, kWh el pr. °C) – gemt, så vejret når at skifte
    obs: list[list[float]] = field(default_factory=list)

    def use(self) -> list[bool]:
        """Brugstiden: de timer på døgnet, hvor der bruges varmt vand (lært af tankens fald). Før noget er lært: alle."""
        return [d >= USE_MIN for d in self.draw] if self.hours else [True] * 24

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["draw"] = [round(x, 2) for x in self.draw]
        return d

    def el_at(self, t_out: float | None) -> float:
        """kWh el pr. °C ved udetemperaturen ``t_out`` – det lærte tal, når udetemperaturen ikke er kendt eller ikke lært."""
        if t_out is None or not self.el_out:
            return self.el
        return self.el * min(EL_OUT_MAX, max(1 / EL_OUT_MAX, 1 + self.el_out * (t_out - self.el_ref)))

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> TankModel:
        d = d or {}
        m = cls(**{k: d[k] for k in ("loss", "amb", "heat", "el", "gap", "gap_t", "pause", "hours", "runs", "dry", "el_out", "el_ref", "el_n") if d.get(k) is not None})
        if isinstance(d.get("draw"), list) and len(d["draw"]) == 24:
            m.draw = [float(x) for x in d["draw"]]
        if isinstance(d.get("obs"), list):
            m.obs = [[float(v) for v in x[:3]] for x in d["obs"] if isinstance(x, (list, tuple)) and len(x) >= 3]
        return m


def el_out_fit(obs: list[list[float]]) -> tuple[float, float, int]:
    """El pr. °C mod udetemperaturen, lært af opvarmningerne selv: (andel pr. °C ude, udetemperaturen i midten, antal).

    En ret linje gennem (ude, kWh el pr. °C) med én runde, hvor det, der ligger mere end tre spredninger fra linjen, tages
    ud (en opvarmning, hvor nogen brugte vand imens). Bruges kun, når der er mindst ``EL_OUT_MIN_N`` opvarmninger over
    mindst ``EL_OUT_MIN_SPAN`` °C ude, og hældningen er mindst to standardfejl fra nul – ellers (0, 0, antal)."""
    pts = [(x[1], x[2]) for x in obs if x[2] > 0]
    fit = None
    for _round in range(2):
        n = len(pts)
        if n < EL_OUT_MIN_N or max(p[0] for p in pts) - min(p[0] for p in pts) < EL_OUT_MIN_SPAN:
            return 0.0, 0.0, n
        mx, my = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
        sxx = sum((p[0] - mx) ** 2 for p in pts)
        b = sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx
        res = [p[1] - my - b * (p[0] - mx) for p in pts]
        sd = (sum(r * r for r in res) / max(1, n - 2)) ** 0.5
        fit = (b, mx, my, sd / sxx ** 0.5, n)
        keep = [p for p, r in zip(pts, res) if abs(r) <= 3 * sd + 1e-9]
        if len(keep) == n:
            break
        pts = keep
    b, mx, my, se, n = fit
    if my <= 0 or abs(b) < 2 * se:
        return 0.0, 0.0, n
    return round(b / my, 4), round(mx, 1), n


def _at(series: list[tuple[float, float]], t: float) -> float | None:
    """Seriens seneste værdi på tidspunktet ``t`` (serien er i tidsrækkefølge)."""
    v = None
    for ts, x in series:
        if ts > t:
            break
        v = x
    return v


def learn_tank(temps: list[tuple[float, float]], runs: list[tuple[float, float]], hour_of: Any, amb: float = 20.0,
               targets: list[tuple[float, float]] | None = None, el: list[tuple[float, float]] | None = None,
               prev: TankModel | None = None, gap_runs: list[tuple[float, float]] | None = None,
               water: list[tuple[float, float]] | None = None, out: list[tuple[float, float]] | None = None) -> TankModel:
    """Tankens model ud fra målinger.

    ``temps``: (tidspunkt, tanktemperatur) i tidsrækkefølge. ``runs``: (start, slut) for varmepumpens opvarmninger.
    ``hour_of``: funktion fra tidspunkt til lokal time på døgnet (0–23). ``targets``: (tidspunkt, mål) når målet ændres.
    ``el``: (tidspunkt, kWh) fra en elmåler, der tæller op. ``prev``: den forrige model – det, der ikke kan læres nu, beholdes.
    ``gap_runs``: de opvarmninger, varmepumpen selv startede (startgrænsen læres kun af dem – en elpatron kan gå i gang tæt
    på målet); uden dem gælder ``runs``. ``water``: (tidspunkt, samlet forbrug) fra husets vandmåler, der tæller op.

    Med en vandmåler (0.56.0) tæller kun timer, hvor måleren stod stille i timen og timen før (koldt vand, der er løbet
    ind, når først føleren lidt efter), med i tabets vinduer, og tabet er medianen af dem: vinduerne er rolige, så den
    laveste fjerdedel ville undervurdere tabet. Står måleren stille i hele perioden, er den formentlig død og bruges ikke.

    ``out`` (0.78.1): (tidspunkt, udetemperatur). De opvarmninger, varmepumpen lavede alene, gemmes med udetemperaturen
    (``obs``, højst ``EL_OUT_DAYS`` døgn), og el pr. °C mod ude læres af dem (``el_out_fit``).

    - Tab og forbrug: for hver hel time uden opvarmning (og uden for timen efter en – føleren er forsinket) ses på
      faldet. Tabet i ro læres af vinduer på seks sammenhængende rolige timer (glidende, en time ad gangen; et kortere
      stræk på mindst fire timer tæller som ét vindue) – over så lang tid udlignes det, at en føler står stille i timevis
      og så falder et hak: faldet over vinduet som andel af tankens overtemperatur. Vinduer uden forbrug falder mindst, så
      tabet er den fjerdedel af vinduerne, der falder mindst. Det, en time på døgnet i gennemsnit falder mere end tabet, er
      forbruget i den time – og timer med målbart forbrug er brugstiden (``TankModel.use``).
    - Opvarmning: stigningen fra start til det højeste inden for ti minutter efter slut (føleren er forsinket), pr. minut
      og pr. kWh el. Startgrænsen er det mindste, tanken har ligget under målet, da en opvarmning gik i gang."""
    m = TankModel(**{**asdict(prev), "amb": amb}) if prev else TankModel(amb=amb)
    if len(temps) < 2:
        return m
    busy = [(a - 300, b + 3600) for a, b in runs]  # opvarmningen og timen efter (føleren er forsinket, tanken blander sig)
    t0 = int(temps[0][0] // 3600 + 1) * 3600
    rows: list[tuple[int, int, float, float]] = []  # (timens start, lokal time, fald, overtemperatur)
    wv = [v for _t, v in water or []]
    meter = bool(wv) and max(wv) - min(wv) > 0
    wet: set[int] = set()  # timer med vandforbrug i timen eller timen før
    if meter:
        prev_v = None
        for ts_, v in water or []:
            if prev_v is not None and v > prev_v:
                hh = int(ts_ // 3600) * 3600
                wet.update((hh, hh + 3600))
            prev_v = v
    h = t0
    while h + 3600 <= temps[-1][0]:
        if not any(a < h + 3600 and b > h for a, b in busy):
            x, y = _at(temps, h), _at(temps, h + 3600)
            if x is not None and y is not None and x - amb > 2:
                rows.append((h, int(hour_of(h)), x - y, (x + y) / 2 - amb))
        h += 3600
    # Vinduer på LOSS_WIN sammenhængende rolige timer (glidende; et kortere stræk på mindst LOSS_MIN timer er ét vindue):
    # fald pr. overtemperatur over vinduet
    wins: list[float] = []
    cur: list[tuple[int, int, float, float]] = []
    for r in [*(x for x in rows if x[0] not in wet), None]:
        if r is not None and (not cur or r[0] - cur[-1][0] == 3600):
            cur.append(r)
            continue
        if len(cur) >= LOSS_MIN:
            n_ = min(LOSS_WIN, len(cur))
            for j in range(len(cur) - n_ + 1):
                w_ = cur[j:j + n_]
                if (o_ := sum(x[3] for x in w_)) > 0:
                    wins.append(sum(x[2] for x in w_) / o_)
        cur = [r] if r is not None else []
    if len(rows) >= 12 and wins:
        wins.sort()
        # uden vandmåler den fjerdedel af vinduerne, der falder mindst; med den medianen af de tørre vinduer
        m.loss = round(max(0.0, wins[len(wins) // 2 if meter else (len(wins) - 1) // 4]), 4)
        m.dry = len(wins) if meter else 0
        by: dict[int, list[float]] = {}
        for _ts, hr, d, over in rows:
            by.setdefault(hr, []).append(d - m.loss * over)
        m.draw = [round(max(0.0, sum(by[k]) / len(by[k])), 2) if by.get(k) else 0.0 for k in range(24)]
        m.hours = len(rows)
    rates, els, gaps = [], [], []
    new_obs: list[list[float]] = []
    for a, b in runs:
        if b - a < 300:
            continue
        x = _at(temps, a)
        after = [v for ts, v in temps if b <= ts <= b + 600]
        y = max(after) if after else _at(temps, b)
        own = gap_runs is None or any(abs(a - ga) < 600 for ga, _gb in gap_runs)  # startet af varmepumpen selv
        if own and x is not None and targets and (g := _at(targets, a + 60)) is not None and g - x >= 1 and a >= m.gap_t:
            gaps.append(g - x)  # også når tanken ikke steg (nogen brugte vand imens): opvarmningen gik i gang ved den afstand
        if x is None or y is None or y - x < 2:
            continue
        rates.append((y - x) / ((b - a) / 60))
        if el:
            e0, e1 = _at(el, a), _at(el, b + 300)
            if e0 is not None and e1 is not None and e1 > e0:
                els.append((e1 - e0) / (y - x))
                # varmepumpen alene (ingen elpatron lagt sammen med kørslen): med udetemperaturen midt i opvarmningen
                alone = gap_runs is None or any(abs(a - ga) < 600 and abs(b - gb) < 600 for ga, gb in gap_runs)
                if out and alone and (to := _at(out, (a + b) / 2)) is not None:
                    new_obs.append([round(a), round(to, 1), round((e1 - e0) / (y - x), 4)])
    if rates:
        m.heat = round(median(rates), 3)
        m.runs = len(rates)
    if els:
        m.el = round(median(els), 3)
    if out:
        last = max((x[0] for x in new_obs), default=temps[-1][0])
        old = [x for x in m.obs if x[0] > last - EL_OUT_DAYS * 86400 and not any(abs(x[0] - y[0]) < 600 for y in new_obs)]
        m.obs = sorted(old + new_obs)[-EL_OUT_KEEP:]
        m.el_out, m.el_ref, m.el_n = el_out_fit(m.obs)
    if gaps:
        # Opvarmninger, der lægges om natten, starter altid langt under målet – det mindste, der er set, er derfor kun en
        # øvre grænse for varmepumpens egen startgrænse: den sættes aldrig op af den grund (hverken over den forrige eller
        # over standarden)
        m.gap = round(min(min(gaps), m.gap), 1)
    return m


def merge_runs(runs: list[tuple[float, float]], gap: float = 120.0) -> list[tuple[float, float]]:
    """Opvarmninger lagt sammen, når de overlapper eller ligger tættere end ``gap`` sekunder (varmepumpen og elpatronen i
    samme opvarmning – elpatronen kommer typisk nogle minutter efter og kan køre videre, når varmepumpen er stoppet)."""
    out: list[list[float]] = []
    for a, b in sorted(runs):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def heater_energy(on: list[tuple[float, bool]], power: list[tuple[float, float]] | None, kw: float, end: float) -> list[tuple[float, float]]:
    """Elpatronens el som en tæller (tidspunkt, kWh lagt sammen) ud fra dens til/fra og – når der er en – effektmåleren
    (kW); uden måler regnes med ``kw``, mens den er tændt. Et punkt ved hvert skift, så tælleren kan læses med ``_at``."""
    ev = sorted([(t, "s", 1.0 if v else 0.0) for t, v in on] + [(t, "p", p) for t, p in (power or [])])
    tot, last_t, is_on, p_now = 0.0, None, False, (None if power else kw)
    out: list[tuple[float, float]] = []
    for t, kind, v in [*ev, (end, "e", 0.0)]:
        if last_t is not None and is_on and p_now is not None and t > last_t:
            tot += p_now * (t - last_t) / 3600
        last_t = t
        if kind == "s":
            is_on = v > 0
        elif kind == "p":
            p_now = v
        out.append((t, round(tot, 4)))
    return out


def run_pause(runs: list[tuple[float, float]], comp_on: list[tuple[float, float]]) -> float | None:
    """Minutter, kompressoren står, når en opvarmning af varmt vand slutter, og rumvarmen skal i gang igen – medianen over
    opvarmningerne (kun dem, hvor kompressoren kom i gang igen inden for et kvarter; ellers var der ingen rumvarme at
    vende tilbage til). ``comp_on``: (start, slut) for kompressorens driftsperioder. None = intet at lære af."""
    out: list[float] = []
    for a, b in runs:
        if b - a < 300:
            continue
        if any(x < b - 30 and y > b + 30 for x, y in comp_on):
            out.append(0.0)  # kompressoren kørte videre hen over skiftet
            continue
        nxt = min((x for x, _y in comp_on if b - 30 <= x <= b + 900), default=None)
        if nxt is not None:
            out.append(max(0.0, nxt - b) / 60)
    return round(median(out), 1) if out else None


@dataclass
class DhwHour:
    ts: int  # timens start, unix-sekunder
    price: float  # kr pr. kWh el
    blocked: bool  # ingen opvarmning i timen (fx rød)
    hour: int  # lokal time på døgnet (til forbruget)
    t_out: float | None = None  # forventet udetemperatur i timen (0.78.1) – el pr. °C følger den, når det er lært


def finishing(fin: dict[str, Any] | None, run_on: bool, on: bool | None, tank: float, target: float | None, now: float,
              gap: float = 0.25, rise: float = 0.3, wait: float = 360.0, max_s: float = 3600.0,
              start_wait: float = 1200.0) -> dict[str, Any] | None:
    """Kører en opvarmning stadig færdig, efter varmepumpen selv er stoppet (0.44.3)?

    Varmepumpens kompressor kan have sin egen grænse under målet, og en elpatron tager resten. Varmepumpen melder da
    opvarmningen slut, mens tanken stadig stiger. ``fin`` følger tanken: {"t0": varmepumpen stoppede, "t": seneste stigning,
    "tank": tanken dér, "s": opvarmningen begyndte}. Mens varmepumpen varmer (``run_on``), huskes tanken. Bagefter er
    opvarmningen i gang, så længe tanken stiger mindst ``rise`` mellem to tjek – til målet er nået (inden for ``gap``),
    tanken ikke er steget i ``wait`` sekunder, eller der er gået ``max_s``. En elpatron kan komme med forsinkelse efter
    opvarmningens start: derfor er opvarmningen aldrig færdig før ``start_wait`` sekunder efter starten (0.45.0 – stopper
    kompressoren efter få minutter, står tanken ellers stille længere end ``wait``, før elpatronen kommer).
    Giver den nye tilstand; None = helt færdig (eller varmt vand er slået fra)."""
    if not on or target is None:
        return None
    if run_on:
        # samme opvarmning fortsætter: behold dens starttid; en ny begynder, når den forrige var slut eller ingen fandtes
        s0 = fin.get("s") if fin and fin.get("t0") is None else None
        return {"t0": None, "t": now, "tank": tank, "s": s0 if s0 is not None else now}
    if not fin or tank >= target - gap:
        return None
    t0 = fin.get("t0") or now
    if now - t0 > max_s:
        return None
    if tank >= float(fin.get("tank") or 0.0) + rise:
        return {**fin, "t0": t0, "t": now, "tank": tank}
    if now - float(fin.get("t") or 0.0) > wait and now - float(fin.get("s") or t0) > start_wait:
        return None
    return {**fin, "t0": t0}


def plan_dhw(hours: list[DhwHour], tank: float, m: TankModel, t_min: float, t_normal: float, t_high: float,
             priority: str = "balance", boost: bool = False, frac0: float = 1.0, use: list[bool] | None = None,
             running: float | None = None) -> dict[str, Any]:
    """Planen for varmt vand: hvilke timer der varmes og til hvilket mål, så tanken holder ``t_min`` billigst muligt.

    Varmepumpen varmer selv tanken, når varmt vand er slået til, og tanken ligger mindst ``m.gap`` under målet – planen
    vælger derfor for hver time: fra, »normalt« (``t_normal``) eller »højt« (``t_high``). Først holdes tanken over
    grænsen så godt, det kan lade sig gøre (færrest gradtimer under), dernæst billigst – aldrig i blokerede timer.
    Det giver af sig selv en opvarmning tæt på en lang blokering, så tanken går fuld ind i den. Grænsen gælder det, der
    er i tanken, når timen begynder (efter en eventuel opvarmning): et bad må gerne tage tanken under grænsen – så varmes
    den i næste frie time – men den skal ikke stå kold, når nogen vil i bad.

    Grænsen gælder kun i brugstiden – ``use`` (24 timer på døgnet, fra brugerens indstilling), ellers den lærte
    (``m.use()``): om natten, hvor ingen bruger vand, må tanken gerne være kold – så varmes den tæt på morgenen i stedet
    for om aftenen. Når brugstiden begynder (en time i brugstiden efter en uden for), skal tanken være klar, før timen
    begynder – en opvarmning i selve timen kommer for sent til den, der står først op.

    ``priority``: økonomi varmer kun til »normalt«; balance må også bruge »højt« (fx lige før en blokering, tanken ellers
    ikke kan holde igennem); komfort holder desuden tanken tæt på »normalt« i brugstiden (grænsen er »normalt« minus
    varmepumpens startgrænse) og på ``t_min`` resten af døgnet, så der altid er varmt vand.
    ``boost``: »højt« nu, også i en blokeret time.
    ``frac0``: den del af den første time, der er tilbage.
    Uden for brugstiden varmes der ikke, undtagen i timen lige før brugstiden begynder (og med ``boost``).
    ``running``: målet for en opvarmning, der er i gang lige nu – den regnes færdig i den første time (medmindre timen er
    blokeret eller uden for brugstiden), i stedet for at planen tror, at varmepumpen ikke ville gå i gang så tæt på målet.

    Resultat: ``state`` (fra/normalt/højt nu), ``hours`` (pr. time: mål, om der varmes, minutter, kWh el, kr, tanken ved
    timens start – efter en eventuel opvarmning – og ved timens slut), næste opvarmning, tankens laveste punkt ved en
    times start og hvor mange timer den begynder under ``t_min``."""
    n = len(hours)
    learned_use = use is None
    use = m.use() if use is None else use
    # Grænsen time for time: i brugstiden »mindst« (komfort: tæt på »normalt«); uden for brugstiden ingen (komfort: »mindst«)
    bars = [(max(t_min, t_normal - m.gap) if priority == "comfort" else t_min) if use[h.hour] else (t_min if priority == "comfort" else T_LO)
            for h in hours]
    # Brugstiden begynder: tanken skal være klar ved timens start (før en opvarmning i timen) – ikke for den første time,
    # den er allerede i gang
    ready = [i > 0 and use[h.hour] and not use[(h.hour - 1) % 24] for i, h in enumerate(hours)]
    # Uden for brugstiden varmes der ikke – kun i timen lige før brugstiden begynder, så tanken er klar til den, der står
    # først op (og med »bad nu«). Ellers kunne planen varme om aftenen for at ramme varmepumpens startgrænse senere.
    may = [use[h.hour] or use[(h.hour + 1) % 24] or not any(use) for h in hours]
    bar = t_min  # det, der står i tanken over »mindst« ved periodens slutning, har værdi
    allowed = [t_normal] if priority == "economy" else [t_normal, t_high]
    k = lambda t: int(round((min(max(t, T_LO), T_HI) - T_LO) / GRID))  # noqa: E731
    val = lambda i: T_LO + i * GRID  # noqa: E731
    size = k(T_HI) + 1

    def step(i: int, t: float, g: float | None) -> tuple[float, float, float, float]:
        """Tanken gennem time ``i`` med målet ``g``: (temperatur ved timens slut, minutter opvarmning, kWh el, temperaturen
        til rådighed i timen – efter en eventuel opvarmning, før tab og forbrug)."""
        mins = kwh = 0.0
        if g is not None and t < g and (t <= g - m.gap + 1e-9 or (i == 0 and going)):
            mins, kwh, t = (g - t) / m.heat if m.heat > 0 else 0.0, (g - t) * m.el_at(hours[i].t_out), g
        f = frac0 if i == 0 else 1.0
        return t - f * (m.loss * max(0.0, t - m.amb) + m.draw[hours[i].hour]), mins, kwh, t

    # en opvarmning i gang regnes færdig – men ikke uden for brugstiden: dér slås varmt vand fra, og rumvarmen rider på
    # den varme, varmepumpen allerede har lavet (en opvarmning, der ikke skulle være startet)
    going = running is not None and bool(hours) and not hours[0].blocked and may[0] and not boost

    def acts(i: int) -> list[float | None]:
        if i == 0 and boost:
            return [t_high]
        if i == 0 and going:
            return [running]
        return [None] if hours[i].blocked or not may[i] else [None, *allowed]

    # Baglæns: for hver time og tanktemperatur den bedste fortsættelse – først færrest gradtimer under grænsen, så billigst
    INF = (float("inf"), float("inf"))
    # Det, der står i tanken, når perioden slutter, er ikke spildt – og det, der mangler, skal varmes bagefter: begge dele
    # regnes til periodens billigste pris. Ellers ville planen varme så tidligt som muligt (mindst løft nu) i stedet for
    # så sent som muligt (mindst tab), og skubbe regningen ud over periodens kant
    # (0.78.1: i kr pr. °C, så en mild time ikke ser billigere ud end det, tanken er værd bagefter)
    cheap = min((h.price * m.el_at(h.t_out) for h in hours if not h.blocked), default=0.0)
    # Det, der står over grænsen, er kun det værd, der er tilbage af det, når vandet næste gang bruges (tabet i ro i timerne
    # frem til næste brugstime efter perioden) – ellers stod en opvarmning i periodens sidste billige time lige med ingen
    end_h = (hours[-1].hour + 1) % 24 if hours else 0
    wait = next((j for j in range(24) if use[(end_h + j) % 24]), 0)
    keep = (1 - min(max(m.loss, 0.0), 0.5)) ** wait
    nxt: list[tuple[float, float]] = [(0.0, round(-(val(s) - bar) * cheap * (keep if val(s) > bar else 1.0), 3)) for s in range(size)]
    choice: list[list[float | None]] = []
    for i in range(n - 1, -1, -1):
        cur: list[tuple[float, float]] = [INF] * size
        pick: list[float | None] = [None] * size
        for s in range(size):
            t = val(s)
            for g in acts(i):
                if g is not None and t > g - m.gap + 1e-9 and not (i == 0 and (boost or going)):
                    continue  # varmepumpen ville ikke gå i gang
                t1, _mins, kwh, avail = step(i, t, g)
                tail = nxt[k(t1)]
                # manko i tiendedele grader (følerens opløsning): en tank, der mangler mindre end det, mangler intet
                c = (round(round(max(0.0, bars[i] - (t if ready[i] else avail)), 1) + tail[0], 3), round(kwh * hours[i].price + tail[1], 3))
                if c < cur[s]:
                    cur[s], pick[s] = c, g
        nxt = cur
        choice.append(pick)
    choice.reverse()
    # Forlæns fra tankens temperatur nu – på samme opløsning som baglæns, så planen er den, der blev regnet som den bedste
    t = tank
    rows: list[dict[str, Any]] = []
    for i in range(n):
        t = val(k(t))
        g = choice[i][k(t)]
        before = t
        t, mins, kwh, avail = step(i, t, g)
        rows.append({"ts": hours[i].ts, "target": g, "run": kwh > 0, "min": round(mins), "el": round(kwh, 2),
                     "kr": round(kwh * hours[i].price, 2), "start": round(before if ready[i] else avail, 1), "tank": round(t, 1),
                     "blocked": hours[i].blocked, "use": use[hours[i].hour]})
    first = rows[0] if rows else None
    state = "off" if not first or first["target"] is None else ("high" if first["target"] >= t_high - 1e-9 and t_high > t_normal else "normal")
    used = [x for x in rows if x["use"]]
    low = min(used or rows, key=lambda x: x["start"]) if rows else None  # det laveste, tanken er, når vandet bruges
    under = [x for x in used if x["start"] < t_min - 1e-9]
    nxt_run = next((x for x in rows if x["run"]), None)
    return {
        "state": state, "target": first["target"] if first else None, "hours": rows,
        "next_run": {"ts": nxt_run["ts"], "target": nxt_run["target"], "min": nxt_run["min"], "el": nxt_run["el"], "kr": nxt_run["kr"]} if nxt_run else None,
        "lowest": {"ts": low["ts"], "tank": low["start"]} if low else None,
        "under_hours": len(under), "under_from": under[0]["ts"] if under else None,
        "el": round(sum(x["el"] for x in rows), 2), "kr": round(sum(x["kr"] for x in rows), 2), "runs": sum(1 for x in rows if x["run"]),
        "use": [h for h in range(24) if use[h]] if (m.hours or not learned_use) else None,
    }

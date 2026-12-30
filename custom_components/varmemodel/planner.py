"""Planlægger: hvornår og hvor meget en vandbåren varmekilde skal varme de næste timer.

Rene funktioner uden Home Assistant. Alle tal kommer fra kalibreringen:

1. Behov pr. time = (H·(mål − ude) − G) / 1000 kWh  (husets varmetab H, gratis varme G).
2. Varmen fordeles som "vandfyldning": hver portion lægges i den time, hvor den
   koster mindst el (pris ÷ COP). COP = a + b·ude + c·fremløb + d·effekt, så høj
   effekt i én time bliver dyrere end jævn effekt i flere – det giver lav og lang
   drift, når prisen tillader det. Blokerede timer (fx rød pris) bruges aldrig.
   Første portion i en time er mindst den laveste effekt, varmepumpen kan holde.
3. Hvert rum forudsiges time for time med sin rummodel. Kommer et rum under
   sin min. + usikkerhed, lægges der varme i den billigste time før.
4. Pauser længere end den valgte grænse brydes med den billigste time i pausen.
5. Fremløb = mål + effekt ÷ gulvets afgivelse – eller, når gulvets lager er lært (0.70.0, ``SourceModel.floor``):
   mål + gulvets temperatur over rummet (af den varme, der er lagt i det) + effekt × det lærte løft. Så koster en kraftig
   time mod et koldt gulv det, den koster, og en lang kørsel bliver dyrere time for time.
6. Økonomi (0.70.0): planen lægges med varmepumpens rolige effekt som loft og prøver så selv, om mere effekt i billigere
   timer giver en billigere plan med rummene holdt lige så godt – kun da bruges den (trin 3d i ``_plan_once``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from .calibration import curve_cop, out_factor
from .const import AIR_RUN_KWH


@dataclass
class PlanHour:
    ts: int  # timens start, unix-sekunder (UTC)
    price: float  # kr pr. kWh el
    t_out: float  # forventet udetemperatur
    blocked: bool = False  # fx rød pris: ingen varme
    # Timens prisfarve, når den er kendt: 'g' grøn, 'y' gul, 'r' rød (0.81.0). På økonomi er de gule timer de dyre
    # (brugeren 7/12-2026: »i økonomi er de gule timer de dyre – rød er no-go«): varmen købes i de grønne.
    zone: str = ""
    # Delvist fri time: kun ``free`` af timen kan bruges – resten er blokerede kvarterer i den ene ende. Den frie del ligger
    # først i timen (fortsætter timen før) eller sidst (``free_end``: fortsætter ind i timen efter) og bruges kun sammen med
    # den nabotime, så varmepumpen aldrig starter for at blive stoppet kort efter.
    free: float = 1.0
    free_end: bool = False
    # Den igangværende time (0.98.0): det, der er tilbage af den til ny varme (se ``hour_left``). En start midt i timen skal
    # fortsætte ind i den næste – ellers slukkes varmepumpen igen efter få minutter.
    left: float = 1.0
    # Vind (0.40.0): varmetabets faktor i timen – 1 ved husets gennemsnitlige vind i kalibreringen, over 1 i blæst, under 1
    # i stille vejr. Ganges på husets varmetab og rummenes afkøling mod ude. ``wind`` er vejrudsigtens vind (m/s, til visning).
    loss: float = 1.0
    wind: float | None = None
    # Sol (0.41.0): vejrudsigtens sol i timen (0 = nat eller helt overskyet, 1 = klar himmel i dagslys) til rummenes lærte
    # sol-led, og husets gratis varme fra solen i forhold til normalen (kW: over 0 i solskin, under 0 når det er overskyet)
    sun: float | None = None
    sun_kw: float = 0.0
    # Anslået time (0.47.0): prisen er endnu ikke kendt (morgendagens kommer først ved middagstid) og er sat til samme time
    # dagen før – så planen ser hen over midnat, også om formiddagen
    est: bool = False
    # Nødtime (0.91.0): en blokeret time, der ligger efter »Længst uden varme i blokerede timer« i en sammenhængende
    # blokering – også over prisloftet og på økonomi. Her må planen varme, men kun for at holde nødgulvet: rummets gulv
    # minus »må gå under gulvet i røde timer«, uden margen. Varmen lægges i de billigste nødtimer før behovet.
    emergency: bool = False


@dataclass
class PlanRoom:
    name: str
    t_now: float
    t_min: float
    heat_now: float  # °C pr. kWh i samme time (fra rummodellen, 6-timers blokke)
    heat_delayed: float  # °C pr. kWh 6 timer senere (gulvets forsinkelse)
    cool_per_hk: float  # °C pr. time pr. grad (ude − rum)
    free_per_h: float = 0.0  # gratis varme °C pr. time
    margin: float = 0.3  # usikkerhed (°C) – rummet skal holdes over min + margin
    accuracy: float = 0.0  # rummodellens ærlige præcision (°C) uden loft – tjekkets afvigelsesgrænse
    # Nabozoner: (°C pr. time pr. grad, naboens temperatur nu[, naboens navn[, naboens forudsigelse time for time[,
    # koblingen time for time]]]). Det femte led (0.78.1) afløser det faste tal i forudsigelsen, når koblingen ikke er
    # den samme i alle timer – fx ventilationen, der kun må køre langsomt om natten.
    # Er naboen et rum i samme simulering (navnet), følger dens temperatur med time for time; ellers bruges dens egen
    # forudsigelse (fx fra en anden varmekildes plan), og først derefter temperaturen nu som fast værdi (0.45.0 – før
    # stod naboen stille på temperaturen nu i hele perioden, så rum ved siden af en luft-luft-pumpe blev regnet 1–2,5 °C
    # for varme, når pumpen stod i en blokering)
    neighbours: list[tuple[Any, ...]] = field(default_factory=list)
    held: bool = False  # temperaturen er ikke målt nu: den sidst kendte eller forudsagt (føleren er væk)
    estimated: bool = False  # føleren har været væk i over 30 min.: temperaturen er forudsagt fra sidste måling
    t_max: float | None = None  # loft: planen varmer aldrig så meget, at rummet kommer over (luft-luft)
    # Loftet er varmepumpens eget (0.100.4): termostaten holder det, mens den kører. Så stopper det ikke planen, når et rum,
    # varmepumpen selv når, er under sit gulv – timens el er målt, mens termostaten holdt igen
    cap_own: bool = False
    share: float | None = None  # rummets målte andel af kildens varme i gennemsnit over ugen (0–1); None = altid sin faste andel
    # Rummets telestat lukker kredsen ved denne temperatur, mens der varmes (det, termostaten står på); None = altid åben
    t_close: float | None = None
    # Varmt nok (0.68.0): over denne temperatur (gulv + bånd) mangler rummet ikke varme. Er kredsen åben, får det den alligevel.
    t_full: float | None = None
    # Kredsens størrelse i forhold til de andre (0.68.0) – samme vægt, som målingen fordeler varmen efter, når kredsene er
    # åbne. None = ukendt: så regnes kredsen lige så stor som rummets andel
    weight: float | None = None
    sun_per_h: float = 0.0  # °C pr. time med klar sol (rummets lærte sol-led, 0.41.0); 0 = solen ligger i den gratis varme
    sun_mean: float = 0.0  # kalibreringens gennemsnitlige sol pr. time – bruges, når timen ikke har sol i vejrudsigten
    run_per_h: float = 0.0  # °C pr. time, rummets luft-luft-kilde kører (0.43.0) – ud over virkningen pr. kWh el
    # Rummets egen vind (0.43.0): ekstra afkøling pr. time pr. grad pr. m/s over/under rummets snitvind. Med den bruges ikke
    # husets fælles vindfaktor (``loss``) for rummet – rummet har sin egen
    wind_k: float = 0.0
    wind_mean: float = 0.0
    # Rummets skævhed (0.61.0): målt − ventet over 6 timer som glidende snit (K pr. time). Lægges til forudsigelsen og
    # aftager lineært over BIAS_FADE_H timer – modellen rettes, hvor den rammer skævt, men planen bygger ikke langt frem på det
    bias_per_h: float = 0.0
    # Ventilationens rum (0.69.0): rummet får kildens varme gennem ventilationen fra dette rum (rummet ved enheden – navnet
    # på et rum i samme plan). Set fra varmepumpen er det aldrig koldere end luften dér minus ``VENT_LIFT``: er der varmt nok
    # ved enheden, er resten ventilationens opgave, og rummet får ikke varmepumpen til at varme mere. None = varmes direkte
    via: str | None = None
    # Det, rummet kræver af luften ved enheden (0.78.0): så meget varmere end rummets eget krav skal luften dér være, time
    # for time – lært af ventilationens virkning (rummets tab ved gulvet delt med koblingen ved den hastighed, ventilationen
    # må køre med i timen). Tom = det faste ``VENT_LIFT``. ``via_jet``: det, kildens egen luft løfter føleren ved enheden,
    # mens den kører (planens temperaturer er uden det – kravet er lært af føleren, som den viser). ``via_cap``: varmere
    # kan luften ved enheden ikke blive (varmepumpen stopper selv) – er den dér, kan varmepumpen ikke gøre mere for rummet
    via_lift: list[float] = field(default_factory=list)
    via_jet: float = 0.0
    via_cap: float | None = None
    # Luft-luft: varme pr. kWh el efter udetemperaturen (0.71.0). Kildens el ganges i hver time med
    # 1 + ``out_gain``·(ude − ``out_ref``) (``calibration.out_factor``) – tallene er dem, rummets model er lært med.
    # 0 = ingen faktor (vandbårne kilder måles på varme, som allerede har udetemperaturen i sig)
    out_gain: float = 0.0
    out_ref: float = 0.0


@dataclass
class SourceModel:
    heat_loss_w_k: float  # H
    gains_w: float = 0.0  # G
    p_max: float = 6.0  # kW varme
    p_min: float = 2.0  # kW varme – laveste stabile
    cop: tuple[float, float, float, float] = (3.0, 0.15, -0.04, 0.0)  # a, b, c, d
    # COP efter effekt som husets egen kurve (0.76.0): [(kW el, tillæg til COP), …] – se ``calibration.fit_cop_steady``.
    # COP = a + b·ude + c·fremløb + kurven(el-effekt), og el-effekten er selv varme ÷ COP (``calibration.curve_cop``).
    # Tom: effektens virkning er det rette led d (pr. kW varme).
    cop_curve: tuple[tuple[float, float], ...] = ()
    emission_kw_k: float = 0.25  # gulvets afgivelse
    flow_c0: float = 34.0  # lært fremløb ved 0 °C ude (ren rumvarme)
    flow_slope: float = -0.6  # lært fremløb: ændring pr. °C ude
    # Rimens pris: (ude, faktor) – så meget af den målte varme huset reelt får ved den udetemperatur i forhold til
    # gennemsnittet (afrimningerne tager varme fra gulvvandet, som varmemåleren ikke trækker fra). Tom = 1 overalt.
    frost: tuple[tuple[float, float], ...] = ()
    # Gulvet som lager (0.70.0): (kapacitet kWh varme pr. °C, afgivelse til rummet kW pr. °C, °C fremløb pr. kW straks).
    # Fremløbet i en time = rum + gulvets temperatur over rummet (den varme, der er lagt i det) + effekt × det sidste tal.
    # None: fremløbet regnes som i ligevægt (rum + effekt ÷ gulvets afgivelse) – for højt i korte og kraftige kørsler.
    floor: tuple[float, float, float] | None = None
    # Hvad en start koster i el ud over stabil drift (kWh el, 0.75.0) – målt på husets egne starter
    # (``calibration.start_runs``). None: ikke lært endnu, så tæller en start ``START_KR`` i søgningen.
    start_kwh: float | None = None


@dataclass
class Plan:
    hours: list[dict[str, Any]] = field(default_factory=list)
    rooms: dict[str, list[float]] = field(default_factory=dict)
    demand_kwh: float = 0.0
    heat_kwh: float = 0.0
    el_kwh: float = 0.0
    cost_kr: float = 0.0
    reason: str = ""
    warnings: list[str] = field(default_factory=list)
    preload: dict[str, Any] | None = None
    deficit: float = 0.0  # største forudsagte manko under planens grænse (°C, 0 = alle rum holder)
    # Rum, der forudsiges under grænsen (til besked forud): rum, ts (laveste), temp, grænse, under, fra_ts (første time under), blokeret
    problems: list[dict[str, Any]] = field(default_factory=list)
    trimmed_kwh: float = 0.0  # varme skåret fra husets behov, fordi rummene forudsiges at holde uden
    flow_raise: float = 0.0  # så mange °C er fremløbsgrænsen hævet, fordi rummene ellers forudsiges under grænsen  # første forvarmning: fra/til, blokeringen den dækker og mængden
    # Hvad hvert trin af prioriteten ville vælge (til visning): trin, hævet (°C), kr, kwh, el_kwh og rummet, der afgør det
    # (rum, snit = gennemsnitlig manko, under/temp/ts = det laveste punkt, timer under grænsen) – tom, når alle rum holder,
    # eller fremløbet ikke kan hæves
    choices: list[dict[str, Any]] = field(default_factory=list)
    # Økonomiens valg af effekt (0.70.0, se ``make_plan``): valg (»rolig«/»fuld«), kw (den rolige effekt), rolig og fuld
    # (kr, timer, kwh, el_kwh for hver plan), spar (kr, fuld mod rolig) og grund, når fuld effekt ikke bruges
    power: dict[str, Any] | None = None
    # Luft-luft-planens valg af måde (0.71.0, se ``make_air_plan``): valg (»billigst«/»behov«), billigst og behov (kr, kwh,
    # timer for hver plan), spar (kr, behov mod billigst) og grund
    method: dict[str, Any] | None = None
    # Timerne, hvor et rum, luft-luft-varmepumpen selv når, forudsiges under sit gulv – og de blokerede (0.100.4)
    lacking: set[int] = field(default_factory=set)


STEP = 0.25  # kWh pr. portion
PRELOAD_MAX = 1.0  # forvarmning: højst så mange °C ekstra krav sidst i en lang blokering
AIR_STEP = 0.1  # kWh el pr. portion for luft-luft
# Så meget varmere end rummets mål skal luften ved enheden være, før ventilationen kan løfte et rum derop (det, ventilationen
# selv kræver for at starte). Et ventilationsrum (``PlanRoom.via``) kalder kun på varmepumpen, når luften er koldere end det
VENT_LIFT = 1.0
FLOW_MIN, FLOW_MAX = 25.0, 45.0  # fremløbsmål, varmepumpen kan sætte
PART_MIN = 0.05  # mindste åbne del af gulvet, der regnes med (så fremløbet for en næsten lukket fordeler ikke deler med nul)
LOOP_GAIN_MAX = 5.0  # et rum får højst så mange gange sin gennemsnitlige andel af varmen, når kun få kredse er åbne


def _mg(r: PlanRoom, i: int) -> float:
    """Rummets krav over gulvet i time i: modellens usikkerhed, der vokser fra 0 nu til den fulde (6-timers) præcision.

    Komfort er et bånd – rummene må svinge op til »komfort« over gulvet – ikke et mål planen køber varme for at nå."""
    return r.margin * min(1.0, (i + 1) / 6)


def _wind_out(h: PlanHour) -> dict[str, float]:
    """Vejret i planens time til visning: vejrudsigtens vind (m/s) og varmetabets faktor, når den afviger fra 1, samt sol
    (0–1) og husets gratis varme fra solen i forhold til normalen (kW), når de er med i planen."""
    return {**({"wind": round(h.wind, 1)} if h.wind is not None else {}),
            **({"loss": round(h.loss, 3)} if abs(h.loss - 1) >= 0.0005 else {}),
            **({"sun": round(h.sun, 2)} if h.sun is not None else {}),
            **({"sun_kw": round(h.sun_kw, 2)} if abs(h.sun_kw) >= 0.005 else {})}


def flow_for(m: SourceModel, p: float, target: float, part: float = 1.0) -> float:
    """Fremløbsmålet for p kW varme: rummål + p ÷ gulvets afgivelse, begrænset og rundet til 0,5 °C.

    ``part`` (0.68.0): den del af gulvet, der er åben (0–1). En mindre del skal have varmere vand for at tage samme effekt."""
    em = m.emission_kw_k * min(1.0, max(part, PART_MIN))
    f = target + (p / em if em > 0 else 0.0)
    return round(2 * max(FLOW_MIN, min(FLOW_MAX, f))) / 2


def _preload_window(hours: list[PlanHour], q: list[float], label: Callable[[int], str],
                    red_spans: list[tuple[int, int]] | None = None) -> tuple[list[float], dict[str, Any] | None, str | None]:
    """Opvarmning før rød: de sammenhængende timer med varme lige op til den første blokering.

    Giver varmen time for time (0 uden for vinduet), vinduet (fra/til, blokeringen og mængden) og en tekst.
    ``red_spans``: de røde perioder med kvarterer [(fra, til)] – blokeringens start og slut vises så præcist (fx 06:30–10:15),
    selvom planen regner i hele timer.
    """
    n = len(hours)
    pq = [0.0] * n

    def blk(i: int) -> bool:
        """Blokeret – eller en delvist fri time uden varme: dens røde kvarterer hører til blokeringen ved siden af."""
        return hours[i].blocked or (hours[i].free < 1.0 and q[i] <= 1e-9)

    first = next((i for i in range(n) if blk(i)), None)
    if not first or q[first - 1] <= 1e-9:
        return pq, None, None
    a = first - 1
    while a > 0 and q[a - 1] > 1e-9 and not blk(a - 1):
        a -= 1
    e = first
    while e + 1 < n and blk(e + 1):
        e += 1
    for i in range(a, first):
        pq[i] = q[i]
    w = {"from": hours[a].ts, "to": hours[first].ts, "block_from": hours[first].ts, "block_to": hours[e].ts + 3600,
         "kwh": round(sum(q[a:first]), 2)}
    last = hours[first - 1]
    if last.free < 1.0 and not last.free_end:
        # vinduets sidste time er delvist fri: det røde begynder, hvor dens frie del slutter
        w["to"] = w["block_from"] = last.ts + round(last.free * 3600)
    ov = [(x, y) for x, y in red_spans or [] if x < w["block_to"] and y > w["block_from"]]
    if ov:
        w["block_from"], w["block_to"] = min(x for x, _ in ov), max(y for _, y in ov)
        # Blokeringen begynder inde i vinduets sidste time (delvist fri time): opvarmningen slutter, når den begynder
        w["to"] = max(w["from"], min(w["to"], w["block_from"]))
    clk = lambda ts: label(ts).split("kl. ")[-1]  # noqa: E731
    return pq, w, f"opvarmer {label(w['from'])}–{clk(w['to'])} før blokeringen {clk(w['block_from'])}–{clk(w['block_to'])}"


FLOW_BOOST_MAX = 5  # fremløb for lavt: højst så mange °C over grænsen
# Prioritet (økonomi – balance – komfort): hvor meget af det opnåelige planen køber, når et rum forudsiges under sin grænse,
# og et højere fremløb kan rette det (forvarmning før en blokering, genopvarmning efter). Der er ingen prisgrænser: planen
# regner alle hævninger igennem – op til det, varmepumpen kan yde – og vælger den laveste, der når trinnets andel af det, der
# kan hentes. Et rum, der kan bringes helt op til sin grænse, bringes derop på alle trin.
PRIORITIES = ("economy", "balance", "comfort")
PRIORITY_SHARE = {"economy": 0.0, "balance": 0.5, "comfort": 1.0}
PRIORITY_NAMES = {"economy": "økonomi", "balance": "balance", "comfort": "komfort"}
# Økonomi og effekt (0.70.0, brugeren 6/12-2026: »Økonomi må godt køre mange timer ved lav effekt, hvis varme kWh/kr kan
# forsvare det og det forbedrer økonomien i forhold til f.eks. at køre fuld gas i de 8 billigste timer«). Planen lægges
# med varmepumpens rolige effekt som loft og prøver så mere effekt i billigere timer; holder den rummene lige så godt for
# mindst så meget mindre, bruges den. Er den først valgt, holdes den, så længe den sparer ``FULL_KEEP`` af kravet (ellers
# skifter planen frem og tilbage om småpenge – men den kører heller ikke hårdere for ingenting)
FULL_GAIN_KR, FULL_GAIN_SHARE = 1.0, 0.05
FULL_KEEP = 0.5
# Mere effekt i de billige timer vælges for rummenes skyld, når den fjerner mindst så mange gradtimer under gulvet (0.86.0)
SHORT_GAIN = 0.5
# Når søgningen efter en billigere fordeling sammenligner to planer, ses rummene så mange timer længere frem end planens
# egne timer (0.73.0): gulvets forsinkede varme fra de sidste timer virker først efter planens slutning – uden det ser
# varme sidst i planen gratis ud at flytte frem, og en plan, der tømmer sine sidste timer, ser billigere ud, end den er
TAIL_H = 6
# En start koster: de første minutter giver mindre varme for strømmen, og rørene skal varmes op igen. Når planen søger
# en billigere fordeling, tæller hver start det, huset selv har målt (0.75.0: ``SourceModel.start_kwh`` kWh el til
# timens pris) – og en pause på højst ``GAP_MAX_H`` timer mellem to kørsler lukkes med varmepumpens laveste effekt,
# når det er billigere end starten. ``START_KR`` gælder kun, indtil huset har målt sine egne starter (0.73.0)
START_KR = 1.0
GAP_MAX_H = 3
# Så mange gennemregninger af rummene må forsøget højst bruge pr. plan (typisk 100–250; ca. 0,4 ms stykket): løber det
# tør, gælder den bedste plan, der er fundet indtil da
FULL_SIM_BUDGET = 1500
TEMP_RES = 0.1  # °C: rumfølernes opløsning – mindre forskelle regnes ikke som en virkning
# Gulvvarme er langsom (op mod 5–6 timer, før en ændring kan mærkes): reserven venter 6 timer og ændrer højst hver 6. time
FLOW_LOW_OPEN_S = 6 * 3600
FLOW_BOOST_STEP_S = 6 * 3600


def flow_boost_step(prev: dict[str, Any] | None, now: float, rooms_low: list[str]) -> dict[str, Any]:
    """Reserve, når modellen tager fejl: hæv fremløbsgrænsen 1 °C, når et rum er under sit gulv og under det,
    modellen ventede, mens termostaten har kaldt på varme i mindst 6 timer. Gulvet er langsomt, så der går
    mindst 6 timer mellem hvert trin – op og ned.

    ``prev``/resultat: {"k": °C over grænsen, "t": sidste ændring, "rooms": rummene der kalder}.
    """
    k, t = int((prev or {}).get("k", 0)), float((prev or {}).get("t", 0.0))
    if rooms_low:
        if k == 0:
            k, t = 1, now
        elif now - t >= FLOW_BOOST_STEP_S and k < FLOW_BOOST_MAX:
            k, t = k + 1, now
    elif k > 0 and now - t >= FLOW_BOOST_STEP_S:
        k, t = k - 1, now
    return {"k": k, "t": t, "rooms": sorted(rooms_low)}


def frost_factor(m: SourceModel, t_out: float) -> float:
    """Rimens faktor ved udetemperaturen: lineært mellem de lærte bånd, fladt uden for dem; 1 uden lærte tal."""
    pts = m.frost
    if not pts:
        return 1.0
    if t_out <= pts[0][0]:
        return pts[0][1]
    for (a, x), (b, y) in zip(pts, pts[1:]):
        if t_out <= b:
            return x + (y - x) * (t_out - a) / (b - a) if b > a else y
    return pts[-1][1]


def cop_at(m: SourceModel, base: float, p: float) -> float:
    """COP ved ``p`` kW varme, når udetemperaturens og fremløbets led er lagt sammen i ``base``: husets kurve over
    el-effekten, når den er lært – ellers det rette effektled."""
    return curve_cop(base, p, m.cop_curve) if m.cop_curve else max(1.2, base + m.cop[3] * p)


def _cop(m: SourceModel, t_out: float, p: float, target: float, part: float = 1.0) -> float:
    a, b, c, _d = m.cop
    return cop_at(m, a + b * t_out + c * flow_for(m, p, target, part), p)


def _el(m: SourceModel, t_out: float, p: float, target: float, part: float = 1.0) -> float:
    return p / _cop(m, t_out, p, target, part) if p > 0 else 0.0


def floor_state(q_hist: list[float], floor: tuple[float, float, float], x0: float | None = None) -> float:
    """Gulvets temperatur over rummet (°C) efter timerne i ``q_hist`` (kWh varme pr. time, ældste først) – se
    ``SourceModel.floor``. Gulvet er et lager: varmen lægges i det og afgives til rummet i den takt, det er varmere end
    rummet. ``x0``: temperaturen før den første time; None = ligevægt for timernes gennemsnit."""
    c, h, _kp = floor
    if c <= 0 or h <= 0:
        return 0.0
    k = math.exp(-h / c)
    x = (sum(max(v, 0.0) for v in q_hist) / len(q_hist) / h if q_hist else 0.0) if x0 is None else float(x0)
    for v in q_hist:
        u = max(v, 0.0) / h
        x = u + (x - u) * k
    return x


def hour_left(now: float, h0: float, since_on: float | None) -> float:
    """Den del af timen fra ``h0``, der kan give varme (1 = hele timen). Har varmepumpen kørt siden timens start, er intet
    tabt; ellers mangler tiden, til den startede (``since_on``) – eller til nu. I hele kvarterer, så timens første runde
    (to minutter over) regner med hele timen."""
    lost = (now if since_on is None else since_on) - h0
    return 1.0 - max(0, min(3, int(lost // 900))) / 4


def cheap_hours(hours: list[PlanHour], free: list[int]) -> set[int]:
    """De billige af de frie timer på økonomi: periodens billigste tredjedel af de frie timer – og aldrig en gul time, når
    timernes farve er kendt (0.81.1: farven gives døgn for døgn, så en grøn time sidst på aftenen kan koste det dobbelte af
    nattens – den er ikke billig, når natten er med i planen). Er ingen af dem grønne, gælder tredjedelen alene."""
    if not free:
        return set()
    bp = sorted(hours[i].price for i in free)
    third = {i for i in free if hours[i].price <= bp[(len(bp) + 2) // 3 - 1] + 1e-9}
    return {i for i in third if hours[i].zone != "y"} or third


def allowance(economy: float, red_allowance: float, blocked: bool) -> float:
    """Så langt rummet må gå under gulvet i timen. Kun i en blokeret time: økonomiens tal (kun sat på økonomi) og tallet for
    røde timer – det største af de to, ikke summen (0.45.0: 1,5 + 1,0 gav 2,5 °C under gulvet i rød, uden at det stod nogen
    steder). Mens der må varmes, er grænsen gulvet (0.49.2 – brugeren 30/11-2026: »Imens der må varmes skal gulvet rammes i
    alle rum«; økonomiens tal er en afvejning, så planen ikke forvarmer for meget før en lang rød periode)."""
    return max(economy, red_allowance) if blocked else 0.0


def emergency_floor(t_min: float, red_allowance: float) -> float:
    """Nødgulvet (brugeren 10/12-2026): rummets gulv minus »må gå under gulvet i røde timer« – uden økonomiens større tal,
    uden usikkerhed og uden det, rummet ellers må svinge over gulvet. Nødvarmen sigter præcis herpå."""
    return t_min - max(0.0, red_allowance)


def hold_pick(hours: list[PlanHour], bad: int, cands: list[int]) -> int | None:
    """Timen, varmen lægges i, når et rum ventes under grænsen i den blokerede time ``bad``: blandt ``cands`` (tilladte
    timer, der ikke er fulde) i samme sammenhængende blokering. I en nødtime den billigste (ved samme pris den nærmeste):
    alle nødtimer er dyre, så prisen bestemmer. Ellers den nærmeste før – som hidtil på balance og komfort."""
    first = bad
    while first > 0 and hours[first - 1].blocked:
        first -= 1
    run = [k for k in cands if first <= k <= bad]
    if not run:
        return None
    if hours[bad].emergency:
        return min(run, key=lambda k: (hours[k].price, bad - k))
    return max(run)


def hold_note(hours: list[PlanHour], held: set[int], allow: float, red_allowance: float) -> str:
    """Planens tekst om varme i blokerede timer – nødvarme (efter den længste tid uden varme) nævnes for sig."""
    em = sum(1 for i in held if hours[i].emergency)
    out = []
    if len(held) > em:
        out.append(f"varmer i {len(held) - em} blokerede timer, så rummene højst går {allow:.1f} °C under gulvet")
    if em:
        out.append(f"nødvarme i {em} blokerede timer efter den længste tid uden varme: kun nok til at holde rummene "
                   f"{max(0.0, red_allowance):.1f} °C under gulvet, i de billigste af timerne")
    return " – ".join(out)


def blocks_of(hours: list[PlanHour]) -> list[tuple[int, int]]:
    """De blokerede perioder som (første, sidste) time."""
    out: list[tuple[int, int]] = []
    for i, h in enumerate(hours):
        if h.blocked:
            if out and out[-1][1] == i - 1:
                out[-1] = (out[-1][0], i)
            else:
                out.append((i, i))
    return out


BIAS_FADE_H = 24  # rummets skævhed aftager lineært til 0 over så mange timer af forudsigelsen (0.61.0)
BIAS_W = 0.1  # rummets skævhed: den nyeste times vægt i det glidende snit (opdateres én gang i timen)
BIAS_CAP = 0.6  # K over 6 timer: én time trækker højst så meget (fx en udluftning eller en åben dør)
NB_MAX_PULL = 0.5  # naboernes samlede træk pr. time (Σk) må højst være så stort – ellers skaleres det, så ét timeskridt er stabilt


VIA_MET = 99.0  # et ventilationsrum, varmepumpen ikke kan gøre mere for (luften ved enheden er på sit loft): mangler intet, set fra den


def via_lift_at(r: PlanRoom, i: int) -> float:
    """Så meget varmere end rummets krav skal luften ved enheden være i time ``i`` (se ``PlanRoom.via_lift``)."""
    return r.via_lift[min(i, len(r.via_lift) - 1)] if r.via_lift else VENT_LIFT


def via_seen(t: float, unit: float, lift: float, cap: float | None) -> float:
    """Et ventilationsrums temperatur, set fra varmepumpen: aldrig koldere end luften ved enheden minus det, rummet kræver
    af den (``lift``). Er luften dér på sit loft (``cap``), kan varmepumpen ikke gøre mere – så mangler rummet intet, set
    fra den (``VIA_MET``); resten er ventilationens opgave, og rummets egen temperatur vises stadig, som den er."""
    if cap is not None and unit >= cap - 1e-9:
        return max(t, VIA_MET)
    return max(t, unit - lift)


def seen_now(r: PlanRoom, rooms: list[PlanRoom]) -> float:
    """Rummets temperatur nu, set fra varmepumpen: et ventilationsrum (``via``) er aldrig koldere end luften ved enheden
    minus det, rummet kræver af den (lært – ellers ``VENT_LIFT``). Andre rum – og et ventilationsrum, hvis rum ved enheden
    ikke er med – er deres egen temperatur."""
    unit = next((x.t_now for x in rooms if r.via and x.name == r.via and x is not r), None)
    return r.t_now if unit is None else via_seen(r.t_now, unit, via_lift_at(r, 0), r.via_cap)


def nb_k(nb: tuple[Any, ...], i: int) -> float:
    """Koblingen til en nabo i time ``i``: time for time, når den er givet (femte led), ellers det faste tal."""
    ks = nb[4] if len(nb) > 4 else None
    return float(ks[min(i, len(ks) - 1)]) if ks else nb[0]


def neighbour_pull(r: PlanRoom, t: float, i: int, start: dict[str, float]) -> float:
    """Naboernes træk på rummet i time ``i`` (°C): Σ k × (naboens temperatur ved timens begyndelse − rummets).

    Naboens temperatur: et rum i samme simulering følger med (``start``); ellers naboens egen forudsigelse (slutningen af
    timen før, time 0 = temperaturen nu); ellers temperaturen nu som fast værdi."""
    if not r.neighbours:
        return 0.0
    ks = sum(abs(nb_k(nb, i)) for nb in r.neighbours)
    f = NB_MAX_PULL / ks if ks > NB_MAX_PULL else 1.0
    pull = 0.0
    for nb in r.neighbours:
        k, tn = nb_k(nb, i), nb[1]
        name = nb[2] if len(nb) > 2 else None
        series = nb[3] if len(nb) > 3 else None
        if name is not None and name in start:
            tn = start[name]
        elif series and i > 0:
            tn = series[min(i, len(series)) - 1]
        pull += k * f * (tn - t)
    return pull


def bias_step(b: float, dev: float, w: float = BIAS_W, cap: float = BIAS_CAP) -> float:
    """Rummets skævhed (K over 6 timer, 0.61.0): glidende snit af målt − ventet, hvor »ventet« er rummodellen uden
    rettelsen, regnet med den varme, kilden faktisk gav. Én afvigelse tæller højst ``cap``."""
    return round((1 - w) * b + w * max(-cap, min(cap, dev)), 3)


class Loops:
    """Gulvkredsene bag en plan (0.68.0): hvilke er åbne, hvor meget af gulvet er det, og hvor meget af varmen får hvert rum.

    Samme regnskab som målingen af rummenes varmeandele: mens varmepumpen kører, deles varmen mellem de åbne kredse efter
    deres størrelse (``weight``). Et rums ``share`` er dets gennemsnitlige andel over ugen – også de timer, kredsen stod
    lukket – og det er den, rummodellens »grader pr. kWh« er lært med. Står nogle kredse lukket, får de åbne tilsvarende
    mere: rummets varme = kildens varme × (rummets del af de åbne kredse ÷ rummets gennemsnitlige andel). Sådan går vandet
    i virkeligheden til de kredse, der er åbne, og ingen varme forsvinder i regnestykket.

    Et rum med lukketemperatur (``t_close``) er lukket, når det står på eller over den; et rum uden er altid åbent. Uden
    vægte regnes kredsene lige så store som deres andele. Rum uden andel er ikke med (de får altid deres faste del)."""

    def __init__(self, rooms: list[PlanRoom]) -> None:
        self.rooms = [r for r in rooms if r.share]
        tot = sum(r.share or 0.0 for r in self.rooms)
        by_weight = bool(self.rooms) and all(r.weight and r.weight > 0 for r in self.rooms)
        size = {r.name: float((r.weight if by_weight else r.share) or 0.0) for r in self.rooms}
        s_tot = sum(size.values())
        self.phi = {k: v / s_tot for k, v in size.items()}  # rummets del af hele gulvet
        self.avg = {r.name: (r.share or 0.0) / tot for r in self.rooms}  # rummets gennemsnitlige andel af varmen
        # Den del af gulvet, der typisk er åben, mens der varmes – det gulv, den lærte afgivelse (kW pr. °C) gælder for.
        # Rummet, der oftest er åbent, viser det: dets andel ÷ dets del af gulvet (for et altid åbent rum præcis 1 ÷ den
        # typiske del). Uden vægte: 1
        self.ref = 1.0 / max(max((self.avg[k] / self.phi[k] for k in self.phi), default=1.0), 1.0)
        # Kun når et rum kan lukke eller være varmt nok, er der noget at afgøre
        self.gated = any(r.t_close is not None or r.t_full is not None for r in self.rooms)

    def state(self, temps: dict[str, float], up: float = 0.0) -> tuple[float, float, dict[str, float]]:
        """Kredsene, når rummene står på ``temps`` (lukketemperaturen hævet ``up``): (den åbne del af hele gulvet, den åbne
        del i forhold til det typiske – højst 1, {rum: faktor på kildens varme}). Lukkede rum står ikke i faktorerne."""
        if not self.rooms:
            return 1.0, 1.0, {}
        open_ = [r for r in self.rooms if r.t_close is None or temps[r.name] < r.t_close + up]
        part = sum(self.phi[r.name] for r in open_)
        if part <= 0:
            return 0.0, 0.0, {}
        return part, min(1.0, part / self.ref), {r.name: min(LOOP_GAIN_MAX, self.phi[r.name] / part / self.avg[r.name])
                                                  for r in open_}


def simulate_rooms(rooms: list[PlanRoom], hours: list[PlanHour], q: list[float], past_q: list[float] | None = None,
                   close_raise: list[float] | None = None) -> dict[str, list[float]]:
    """Forudsagt temperatur ved udgangen af hver time for hvert rum.

    Termostater: et rum med målt varmeandel (``share``) og lukketemperatur (``t_close``) får ingen varme, mens det er
    over lukketemperaturen; varmen går i de åbne kredse efter deres størrelse (se ``Loops``, 0.68.0 – før fik rum uden
    telestat altid kun deres faste del, så den lukkede del af varmen forsvandt i regnestykket, og de blev regnet for
    kolde, når de andre lukkede). Rum uden andel får altid deres faste del.
    ``close_raise``: pr. time så mange °C over lukketemperaturen (»jeg fryser« hæver den med målet, 0.67.0)."""
    past = list(past_q or [0.0] * 6)[-6:]
    past = [0.0] * (6 - len(past)) + past
    temps = {r.name: r.t_now for r in rooms}
    out: dict[str, list[float]] = {r.name: [] for r in rooms}
    given: dict[str, list[float]] = {r.name: [] for r in rooms}  # den varme rummet faktisk fik pr. time (efter ventil)
    loops = Loops(rooms)
    for i, h in enumerate(hours):
        up = close_raise[i] if close_raise and i < len(close_raise) else 0.0
        gain = loops.state(temps, up)[2]  # de åbne kredses faktor på kildens varme (lukkede: ingen)
        start = dict(temps)  # alle rums temperatur ved timens begyndelse: naboerne læses herfra, så rækkefølgen er ligegyldig
        for r in rooms:
            t = temps[r.name]
            qe = q[i] * gain.get(r.name, 0.0) if r.share else q[i]
            # Luft-luft (0.71.0): varmen pr. kWh el følger udetemperaturen i timen (historikken før planen regnes som den er)
            qf = qe * out_factor(r.out_gain, r.out_ref, h.t_out) if r.out_gain else qe
            q_delay = given[r.name][i - 6] if i >= 6 else past[i]
            ck = (r.cool_per_hk + r.wind_k * ((h.wind if h.wind is not None else r.wind_mean) - r.wind_mean)) if r.wind_k else r.cool_per_hk * h.loss
            t = (t + r.heat_now * qf + r.heat_delayed * q_delay + ck * (h.t_out - t) + r.free_per_h
                 + r.sun_per_h * (h.sun if h.sun is not None else r.sun_mean)
                 + (r.run_per_h * min(1.0, max(qe, 0.0) / AIR_RUN_KWH) if r.run_per_h else 0.0)
                 + (r.bias_per_h * max(0.0, 1 - i / BIAS_FADE_H) if r.bias_per_h else 0.0)
                 + neighbour_pull(r, t, i, start))
            given[r.name].append(qf)
            temps[r.name] = t
            out[r.name].append(round(t, 2))
    return out


def estimate_room(r: PlanRoom, t0: float, ts0: float, end: float, q5: dict[int, float], out5: dict[int, float],
                  t_out: float) -> float:
    """Rummets temperatur ved ``end``, regnet frem fra sidste måling ``t0`` (kl. ``ts0``) i 5-minutters trin.

    Samme rummodel som planen: varme nu pr. kWh i trinnet, gulvets forsinkede varme fra 6 timer før, afkøling mod
    ude, gratis varme og naboer (timeleddene × 5/60). ``q5`` er kWh pr. 5-minutters trin (trinnets start, sekunder),
    ``out5`` udetemperaturen pr. trin (ellers ``t_out``). Et trin uden måling af tilførslen tæller som 0 kWh."""
    step = 300
    t, ts = t0, ts0
    while ts < end - 1:
        b = int(ts // step * step)
        nxt = min(b + step, end)
        f = (nxt - ts) / step  # andel af trinnet: det første og det sidste kan være delvise
        q = max(q5.get(b, 0.0), 0.0) * f
        qd = max(q5.get(b - 6 * 3600, 0.0), 0.0) * f
        h = f * step / 3600
        run = min(1.0, q / (AIR_RUN_KWH * f * step / 3600)) if r.run_per_h and f > 0 else 0.0
        if r.out_gain:  # luft-luft: varmen pr. kWh el følger udetemperaturen (0.71.0); »kører«-leddet regnes af el som den er
            q *= out_factor(r.out_gain, r.out_ref, out5.get(b, t_out))
            qd *= out_factor(r.out_gain, r.out_ref, out5.get(b - 6 * 3600, t_out))
        t = (t + r.heat_now * q + r.heat_delayed * qd
             + (r.cool_per_hk * (out5.get(b, t_out) - t) + r.free_per_h + r.bias_per_h + r.sun_per_h * r.sun_mean + r.run_per_h * run
                + sum(nb[0] * (nb[1] - t) for nb in r.neighbours)) * h)
        ts = nxt
    return t


def make_plan(hours: list[PlanHour], model: SourceModel, rooms: list[PlanRoom], target: float,
              max_pause: int = 0, past_q: list[float] | None = None,
              label: Callable[[int], str] | None = None, boost: float = 0.0, boost_hours: int = 0,
              red_allowance: float = 0.0, preload: float = 0.0, flow_margin: float | None = None, comfort: float = 0.0,
              economy: float = 0.0, flow_raise_max: int = FLOW_BOOST_MAX,
              red_spans: list[tuple[int, int]] | None = None, running: bool | None = None,
              priority: str = "economy", flow_raise_free: int = 0, busy: list[float] | None = None,
              hold_hours: list[int] | set[int] | None = None, flow_top: float | None = None,
              floor_x: float | None = None, calm_kw: float | None = None, full_prev: bool = False,
              dear: float | None = None) -> Plan:
    """Planen. Forudsiger modellen, at et rum kommer under planens grænse, fordi fremløbsgrænsen holder varmen nede,
    regnes planen igennem med grænsen hævet 1 °C ad gangen (højst ``flow_raise_max``, som kalderen sætter efter det,
    varmepumpen kan yde) – i god tid, da gulvet er langsomt. ``priority`` (økonomi – balance – komfort) afgør, hvilken
    hævning der vælges (se ``raise_choices``); de tre trins valg står i ``choices``, så prisen og virkningen kan vises.

    ``flow_raise_free``: så mange af graderne hører til almindelig drift (op til fremløbsloftet, når planen regner med et
    lavere mål fra en søgning efter laveste fremløb): dem bruger alle trin, når de hjælper.
    ``running``: varmekilden kører lige nu (afgør, om en delvist fri første time kan fortsætte kørslen); None = ukendt, så
    bruges den målte varme i timen før.
    ``busy``: den del af hver time (0–1), varmekilden bruger på andet end rumvarme – varmt vand. Timen rummer så tilsvarende
    mindre rumvarme (ved samme effekt), men er ellers en almindelig time.
    ``hold_hours`` (0.48.0): de blokerede timer, hvor der må varmes for at holde rummene (ikke over prisloftet). Bruges kun
    på balance og komfort – samme regel som styringen og luft-luft-planen.
    ``flow_top`` (0.68.0): det højeste fremløb, varmepumpen kan køre med (det, kalderen også lader planen hæve til). Er kun
    en del af gulvet åbent, kan varmepumpen køre, så længe den del kan tage dens laveste effekt ved det fremløb.

    ``floor_x`` (0.70.0): gulvets temperatur over rummet nu (``floor_state``). Med den og ``model.floor`` regnes fremløbet
    time for time af den varme, der er lagt i gulvet – ellers som i ligevægt.
    ``calm_kw`` (0.70.0): økonomiens rolige effekt. På økonomi lægges planen med den som loft (mange timer ved lav effekt).
    Derefter prøves det, om varmen i planens dyreste timer kan købes billigere ved mere effekt i billigere timer – op til
    ``model.p_max``; fremløbet følger med, og det står i prisen. Det bruges, når rummene holder lige så godt, og planen
    bliver mindst ``FULL_GAIN_KR`` og ``FULL_GAIN_SHARE`` billigere – eller, når det blev valgt sidst (``full_prev``), så
    længe den er billigere. Timerne over den rolige effekt mærkes ``fuld`` (kW), og valget står i ``Plan.power``. Kræver
    gulvet som lager: uden det kan høj effekt ikke prissættes ærligt."""
    full_kw = None
    if calm_kw is not None and priority == "economy" and not boost > 0 and calm_kw < model.p_max - 0.05:
        full_kw, model = model.p_max, replace(model, p_max=max(model.p_min, calm_kw))
    return _make_plan(hours, model, rooms, target, max_pause, past_q, label, boost, boost_hours, red_allowance, preload,
                      flow_margin, comfort, economy, flow_raise_max, red_spans, running, priority, flow_raise_free, busy,
                      hold_hours, flow_top, floor_x, full_kw, full_prev, dear)


def _make_plan(hours: list[PlanHour], model: SourceModel, rooms: list[PlanRoom], target: float, max_pause: int,
               past_q: list[float] | None, label: Callable[[int], str] | None, boost: float, boost_hours: int,
               red_allowance: float, preload: float, flow_margin: float | None, comfort: float, economy: float,
               flow_raise_max: int, red_spans: list[tuple[int, int]] | None, running: bool | None, priority: str,
               flow_raise_free: int, busy: list[float] | None, hold_hours: list[int] | set[int] | None,
               flow_top: float | None, floor_x: float | None = None, full_kw: float | None = None,
               full_prev: bool = False, dear: float | None = None) -> Plan:
    """Planen med den hævning af fremløbet, prioriteten vælger (se ``make_plan``)."""
    args = (hours, model, rooms, target, max_pause, past_q, label, boost, boost_hours, red_allowance, preload, comfort, economy)
    hold = set(hold_hours) if hold_hours and priority in ("balance", "comfort") else None

    def _once(*a: Any, **k: Any) -> Plan:  # noqa: ANN401
        return _plan_once(*a, **({"busy": busy} if busy and any(busy) else {}), flow_top=flow_top,
                          prio=PRIORITY_NAMES.get(priority, ""), floor_x=floor_x,
                          full_kw=full_kw, full_prev=full_prev, dear=dear, **k)
    base = _once(*args, flow_margin, red_spans=red_spans, running=running, hold_hours=hold)
    if flow_margin is None or base.deficit <= 0.05 or flow_raise_max <= 0:
        return base
    plans = [base]
    for k in range(1, flow_raise_max + 1):
        p = _once(*args, flow_margin + k, red_spans=red_spans, running=running, hold_hours=hold)
        plans.append(p)
        if p.deficit <= 0.05:
            break  # alle rum holder: flere grader giver intet
        if model.emission_kw_k > 0 and all((model.flow_c0 + model.flow_slope * h.t_out + flow_margin + k - target)
                                           * model.emission_kw_k >= model.p_max for h in hours):
            break  # grænsen ligger over det fremløb, varmepumpens største effekt giver: flere grader ændrer intet
    ks = raise_choices(plans, flow_raise_free)
    k = ks.get(priority, ks["economy"])
    best = plans[k]
    best.flow_raise = float(k)
    best.choices = _choice_rows(plans, ks)
    if k:
        # Rummet, der får mest ud af hævningen – målt som gennemsnitlig manko i de timer, det er under grænsen
        names, _worst, mean, _hrs = _short([base, best])
        rum = max(names, key=lambda r: mean[0][r] - mean[1][r])
        kr = best.cost_kr - base.cost_kr
        # Trinnet nævnes, når det har betydning (de tre trin vælger ikke det samme)
        why = f"{PRIORITY_NAMES.get(priority, priority)}, " if len(set(ks.values())) > 1 else ""
        best.reason += (f" – fremløbsgrænsen hævet {k} °C ({why}{kr:+.1f} kr)"
                        + (", så rummene forudsiges at holde" if best.deficit <= 0.05
                           else f": rummene holder ikke helt, men det hjælper ({rum} i snit {mean[0][rum] - mean[1][rum]:.2f} °C"
                                " mindre under grænsen)"))
    return best


def _short(plans: list[Plan]) -> tuple[list[str], list[dict[str, float]], list[dict[str, float]], dict[str, int]]:
    """Rummenes manko i hver plan: navne, største manko, gennemsnitlig manko og timerne, gennemsnittet er taget over.

    Gennemsnittet er gradtimerne under grænsen delt med det største antal timer, rummet er under i nogen af planerne –
    samme nævner for alle planer, så de kan sammenlignes. Det måler både dybde og varighed: et rum, der er under sit gulv
    lige nu, kan ingen plan rette i den første time, men en plan, der henter det hurtigere ind, har færre gradtimer."""
    names = sorted({x["rum"] for p in plans for x in p.problems})
    rows = [{x["rum"]: x for x in p.problems} for p in plans]
    hrs = {r: max(1, max(int(x[r].get("timer", 1)) for x in rows if r in x)) for r in names}
    worst = [{r: (float(x[r]["under"]) if r in x else 0.0) for r in names} for x in rows]
    mean = [{r: (float(x[r].get("gh", x[r]["under"])) / hrs[r] if r in x else 0.0) for r in names} for x in rows]
    return names, worst, mean, hrs


def raise_choices(plans: list[Plan], free: int = 0) -> dict[str, int]:
    """Hvilken hævning af fremløbsgrænsen hvert trin af prioriteten vælger (indeks i ``plans``: 0 = ingen, 1 = +1 °C …).

    Der er ingen prisgrænser. For hvert rum, der forudsiges under sin grænse, ses på den gennemsnitlige manko i de timer,
    rummet er under (se ``_short``): uden hævning og det bedste, nogen hævning kan give.
    - Et rum, hævningerne ikke flytter mindst følernes opløsning (fx en svag kreds, eller et rum der er koldt lige nu og
      hentes lige hurtigt ind uanset), bestemmer ikke.
    - Et rum, en hævning kan bringe helt op til grænsen, bringes derop på alle trin.
    - Ellers køber trinnet sin andel af det, der kan hentes: økonomi intet, balance halvdelen, komfort det hele.
    Der vælges den laveste hævning, der når det for alle rum inden for en halv opløsning (ellers den, der kommer tættest
    på) – aldrig en, der gør huset koldere end uden hævning (det værste rum eller summen). De første ``free`` grader er
    almindelig drift op til loftet: dem bruger alle trin, så langt de hjælper."""
    names, worst, mean, _hrs = _short(plans)
    tol = TEMP_RES / 2
    tot0 = sum(mean[0].values())
    ok = [k for k in range(len(plans))
          if k == 0 or (plans[k].deficit <= plans[0].deficit + 1e-9 and sum(mean[k].values()) <= tot0 + 1e-9)]

    def pick(cands: list[int], start: int, share: float) -> int:
        """Den laveste hævning blandt ``cands``, der fra ``start`` henter ``share`` af det, de kan give hvert rum."""
        goal: dict[str, float | None] = {}
        for r in names:
            gain = mean[start][r] - min(mean[k][r] for k in cands)
            if gain < TEMP_RES - 1e-9:
                continue  # ingen målbar virkning for rummet
            # None: rummet kan holde sin grænse – så skal det; ellers trinnets andel af det, der kan hentes
            goal[r] = None if any(worst[k][r] <= tol for k in cands) else mean[start][r] - share * gain

        def miss(k: int) -> float:
            return round(sum(max(0.0, worst[k][r] - tol) if g is None else max(0.0, mean[k][r] - g - tol)
                             for r, g in goal.items()), 6)

        return min(cands, key=lambda k: (miss(k), k))

    k_e = pick([k for k in ok if k <= free], 0, 1.0)  # almindelig drift: det bedste, loftet kan give
    beyond = [k for k in ok if k >= k_e]
    return {name: pick(beyond, k_e, share) for name, share in PRIORITY_SHARE.items()}


def _choice_rows(plans: list[Plan], ks: dict[str, int]) -> list[dict[str, Any]]:
    """De tre trins valg til visning: hævning, pris, varme og el – og rummet, der afgør det (det, der vinder mest mellem
    økonomi og komfort; ellers det koldeste i forhold til sin grænse) med temperatur og tidspunkt i hver plan."""
    names, _worst, mean, _hrs = _short(plans)
    if not names:
        return []
    lo, hi = mean[ks["economy"]], mean[ks["comfort"]]
    rum = max(names, key=lambda r: (round(lo[r] - hi[r], 2), lo[r]))
    rows = []
    for name in PRIORITIES:
        p = plans[ks[name]]
        x = next((y for y in p.problems if y["rum"] == rum), None)
        rows.append({"trin": name, "hævet": ks[name], "kr": p.cost_kr, "kwh": p.heat_kwh, "el_kwh": p.el_kwh, "rum": rum,
                     "snit": round(mean[ks[name]][rum], 2),  # gennemsnitlig manko i de timer, rummet er under (det, der vælges efter)
                     "under": x["under"] if x else 0.0, "temp": x["temp"] if x else None, "ts": x["ts"] if x else None,
                     "timer": int(x.get("timer", 1)) if x else 0})
    return rows


def replay_el(model: SourceModel, target: float, rows: list[tuple[float, float]], x0: float | None = None) -> list[float]:
    """El (kWh) time for time for varmen i ``rows`` = [(kWh varme til huset, ude °C), …] – timer i rækkefølge, ældste først –
    regnet som planen selv regner den (``make_plan``): COP ved timens udetemperatur og fremløb, med rimens faktor, og med
    gulvet som lager, når det er lært (fremløbet følger den varme, der er lagt i gulvet, og timens effekt) – ellers
    fremløbet i ligevægt for timens effekt. Under varmepumpens laveste effekt kører den i ryk ved den effekt.

    Bruges, hvor planens pris for varme skal lægges på andre timer end planens egne (0.71.0: oversigten mod jævn drift),
    så de regner ens. ``x0``: gulvets temperatur over rummet før den første time; None = ligevægt for timernes snit."""
    slab = model.floor if model.floor and min(model.floor) > 0 else None
    if slab:
        s_c, s_h, s_kp = slab
        s_k, s_k2 = math.exp(-s_h / s_c), math.exp(-s_h / (2 * s_c))
        c_a, c_b, c_c, c_d = model.cop
        x = float(x0) if x0 is not None else (sum(max(q, 0.0) for q, _ in rows) / len(rows) / s_h if rows else 0.0)
    out: list[float] = []
    for q, t_out in rows:
        q = max(q, 0.0)
        fg = frost_factor(model, t_out)
        pw = max(q / fg, model.p_min)  # effekten, mens der varmes
        if not slab:
            out.append(q / fg / _cop(model, t_out, pw, target) if q > 0 else 0.0)
            continue
        u = q / s_h
        if q > 0:
            flow = max(FLOW_MIN, min(FLOW_MAX, target + u + (x - u) * s_k2 + s_kp * pw))
            out.append(q / fg / cop_at(model, c_a + c_b * t_out + c_c * flow, pw))
        else:
            out.append(0.0)
        x = u + (x - u) * s_k
    return out


def compare_even(rows: list[tuple[int, float, float, float]], model: SourceModel, target: float,
                 pause: tuple[int, int] = (17, 21)) -> dict[str, Any] | None:
    """Samme varme leveret på tre måder – hvad havde elen kostet? Til oversigten »Varmemodel mod jævn drift«.

    ``rows``: døgnets timer i rækkefølge som (lokal time 0–23, kWh varme i timen, ude °C, pris kr pr. kWh el).
    - ``model``: husets COP-model brugt på de faktiske timer – viser, hvor godt modellen rammer det målte
    - ``jævn``: varmen delt ligeligt på alle timerne (en varmepumpe, der bare holder temperaturen)
    - ``pause``: jævnt på timerne uden for ``pause`` (slukket kl. 17–21, hvor tariffen typisk er højest)
    El regnes, som planen regner den (``replay_el``, 0.71.0): husets COP ved timens udetemperatur og fremløb – med gulvet
    som lager, når det er lært, så en kraftig time mod et koldt gulv ikke regnes dyrere, end den er – dog mindst
    varmepumpens laveste effekt (under den kører den i ryk ved den effekt) – og med rimens faktor. De tre begynder med
    samme gulv (ligevægt for døgnets snit). None uden varme eller uden timer uden for pausen."""
    n = len(rows)
    q_tot = sum(max(r[1], 0.0) for r in rows)
    free = sum(1 for r in rows if not pause[0] <= r[0] < pause[1])
    if not n or not free or q_tot <= 0:
        return None

    def tot(ps: list[float]) -> tuple[float, float]:
        e = replay_el(model, target, [(p, r[2]) for p, r in zip(ps, rows)])
        return round(sum(e), 2), round(sum(x * r[3] for x, r in zip(e, rows)), 2)

    own = tot([max(r[1], 0.0) for r in rows])
    even = tot([q_tot / n] * n)
    off = tot([0.0 if pause[0] <= r[0] < pause[1] else q_tot / free for r in rows])
    return {"timer": n, "varme_kwh": round(q_tot, 1), "model_el_kwh": own[0], "model_kr": own[1], "jævn_el_kwh": even[0],
            "jævn_kr": even[1], "pause_el_kwh": off[0], "pause_kr": off[1], "pause": list(pause)}


def merge_choices(eco: Plan, full: Plan, comfort: Plan | None = None) -> list[dict[str, Any]]:
    """De tre trins valg, når økonomi regnes med sin egen (lavere) effekt: økonomi-rækken fra ``eco`` (planen med varmepumpens
    rolige effekt som loft), balance og komfort fra ``full`` (planen med den fulde effekt). En plan uden egne valg (alle rum
    holder, eller en hævning ændrer intet) giver en række af planen selv. Tom, når planerne er ens og uden valg.

    ``comfort`` (0.68.0): komfortens egen plan – hver række kommer fra en plan regnet med sit eget trin."""
    com = comfort if comfort is not None else full
    if (not eco.choices and not full.choices and not com.choices
            and all(abs(eco.cost_kr - x.cost_kr) < 0.05 and abs(eco.deficit - x.deficit) < 0.05 for x in (full, com))):
        return []
    # Samme rum i alle tre rækker, så de kan sammenlignes: det, der afgør valget mellem balance og komfort – ellers økonomis
    rum = next((c["rum"] for c in (full.choices or com.choices or eco.choices)), None)
    if rum is None:
        worst = max(eco.problems + full.problems + (com.problems if com is not full else []), key=lambda y: y["under"], default=None)
        rum = worst["rum"] if worst else None

    def row(p: Plan, name: str) -> dict[str, Any]:
        r = next((x for x in p.choices if x["trin"] == name and x["rum"] == rum), None)
        if r is not None:
            return r
        x = next((y for y in p.problems if y["rum"] == rum), None)
        return {"trin": name, "hævet": int(p.flow_raise or 0), "kr": p.cost_kr, "kwh": p.heat_kwh, "el_kwh": p.el_kwh, "rum": rum,
                "snit": round(float(x.get("gh", x["under"])) / max(1, int(x.get("timer", 1))), 2) if x else 0.0,
                "under": x["under"] if x else 0.0, "temp": x["temp"] if x else None, "ts": x["ts"] if x else None,
                "timer": int(x.get("timer", 1)) if x else 0}

    return [row(eco, "economy"), row(full, "balance"), row(com, "comfort")]


def _plan_once(hours: list[PlanHour], model: SourceModel, rooms: list[PlanRoom], target: float,
              max_pause: int = 0, past_q: list[float] | None = None,
              label: Callable[[int], str] | None = None, boost: float = 0.0, boost_hours: int = 0,
              red_allowance: float = 0.0, preload: float = 0.0, comfort: float = 0.0, economy: float = 0.0,
              flow_margin: float | None = None, red_spans: list[tuple[int, int]] | None = None,
              running: bool | None = None, busy: list[float] | None = None, hold_hours: set[int] | None = None,
              flow_top: float | None = None, prio: str = "",
              floor_x: float | None = None, full_kw: float | None = None, full_prev: bool = False,
              dear: float | None = None) -> Plan:
    """Planen for de givne timer. ``target`` er den indetemperatur behovet regnes ud fra.

    ``boost`` (»jeg fryser«) hæver målet og rummenes min. i de første ``boost_hours`` timer.
    ``red_allowance``: så meget må et rum falde under sit min. i blokerede timer.
    ``preload``: bevidst forvarmning – i blokerede timer hæves rummenes krav med så mange °C pr. 6 timer inde
    i blokeringen (højst ``PRELOAD_MAX``). Jo længere gulvene skal være slukket, jo mere lades de op før.
    """
    n = len(hours)
    plan = Plan()
    if n == 0:
        plan.reason = "ingen timer at planlægge"
        return plan

    def limit(r: PlanRoom, i: int) -> float:
        """Laveste tilladte temperatur for rummet ved udgangen af time i."""
        return r.t_min + (boost if i < boost_hours else 0.0) - allowance(economy, red_allowance, hours[i].blocked)

    # Forvarmning: kravet stiger med antal timer inde i en blokering (time 1 i en blokering: preload/6 osv.)
    pre: list[float] = []
    run = 0
    for h in hours:
        run = run + 1 if h.blocked else 0
        pre.append(min(PRELOAD_MAX, max(preload, 0.0) * run / 6))

    tail = [replace(hours[-1], ts=hours[-1].ts + 3600 * (k + 1)) for k in range(TAIL_H)]

    def sim_tail() -> dict[str, list[float]]:
        """Rummene med planens varme, som den står – og ``TAIL_H`` timer efter planens slutning uden varme (vejret som i den
        sidste time). Bruges, når søgningen sammenligner to planer (se ``TAIL_H``)."""
        return simulate_rooms(rooms, hours + tail, q + [0.0] * TAIL_H, past_q, cr)

    def floor_at(r: PlanRoom, i: int) -> float:
        """Rummets krav ved udgangen af time i (gulv + usikkerhed + forvarmning) – efter planens slutning som i dens sidste time."""
        j = min(i, n - 1)
        return limit(r, j) + _mg(r, i) + pre[j]

    demand = [max(0.0, (model.heat_loss_w_k * h.loss * (target + (boost if i < boost_hours else 0.0) - h.t_out) - model.gains_w) / 1000
                  - h.sun_kw)
              for i, h in enumerate(hours)]
    plan.demand_kwh = round(sum(demand), 2)
    q = [0.0] * n
    # Timens frie del (0 = blokeret, 1 = hel time). En delvist fri time rummer kun den del af effekten og kan kun bruges
    # som fortsættelse af nabotimen på den frie side (se ``usable``). Af den igangværende time er kun resten tilbage: ligger
    # den frie del først i timen, er noget af den allerede gået (0.98.0).
    fr = [0.0 if h.blocked else min(1.0, max(0.0, min(h.free, h.left) if h.free_end or h.free >= 1.0 else h.free - (1.0 - h.left)))
          for h in hours]
    # Varmt vand tager en del af timen (``busy``): den del af den frie tid, der er tilbage til rumvarme, bærer energien –
    # samme effekt i kortere tid. Timen er stadig en almindelig time (ingen krav om nabotime som for delvist frie timer).
    av = [fr[i] * (1.0 - min(0.9, max(0.0, busy[i]))) if busy and i < len(busy) else fr[i] for i in range(n)]
    # Rimens pris: i rimvejr får huset mindre af den målte varme (afrimningerne tager varme fra gulvvandet) – timen
    # rummer tilsvarende mindre og koster mere pr. kWh, huset får. Planens varme (``q``) er den, huset får.
    fg = [frost_factor(model, h.t_out) for h in hours]
    free = [i for i in range(n) if fr[i] > 0]
    # Kører varmen lige nu? Det afgør, om en delvist fri første time er en fortsættelse (ukendt: målt varme i timen før)
    ran_before = running if running is not None else (bool(past_q) and past_q[-1] > 1e-9)

    def usable(i: int) -> bool:
        """En delvist fri time kan kun bruges, når nabotimen på den frie side varmer (samme kørsel) – og resten af den
        igangværende time kun, når varmepumpen kører, eller den næste time også varmer."""
        if fr[i] >= 1.0:
            return True
        if hours[i].left < 1.0 and hours[i].free >= 1.0:
            return ran_before or (i + 1 < n and q[i + 1] > 1e-9)
        j = i + 1 if hours[i].free_end else i - 1
        return ran_before if j < 0 else (j < n and q[j] > 1e-9)

    def orphans() -> list[int]:
        """Delvist frie timer med varme, hvis nabotime ikke (længere) varmer."""
        return [i for i in free if fr[i] < 1.0 and q[i] > 0 and not usable(i)]

    # Kredsene ved timens start (sættes af ``floors``): den åbne del i forhold til det gulv, den lærte afgivelse gælder for
    # (1 = det typiske gulv eller mere) – og den åbne del af hele gulvet (til teksten)
    fo = [1.0] * n
    fp = [1.0] * n

    # Gulvet som lager (0.70.0, se ``SourceModel.floor``): timens fremløb følger den varme, der er lagt i gulvet, og timens
    # egen effekt – ikke effekten alene. Målt på husets egne timer rammer ligevægtsformlen (rum + effekt ÷ afgivelse) kun
    # lange, rolige kørsler: en kraftig time mod et koldt gulv regnes alt for dyr, og en lang kørsel for billig.
    # ``xs``: gulvets temperatur over rummet ved hver times start med planens varme, som den står. ``down``: hvad én kWh
    # varme mere i timen koster i de senere varmetimer (kr), fordi gulvet så er varmere, når de kører.
    slab = model.floor if model.floor and floor_x is not None and min(model.floor) > 0 else None
    xs = [0.0] * n
    down = [0.0] * n
    if slab:
        s_c, s_h, s_kp = slab
        s_k, s_k2 = math.exp(-s_h / s_c), math.exp(-s_h / (2 * s_c))
        c_a, c_b, c_c, c_d = model.cop

    def slab_flow(i: int, e: float, pw: float) -> float:
        """Timens fremløb (urundet) for ``e`` kWh varme ved effekten ``pw``: rum + gulvets temperatur midt i timen + effekt ×
        løftet. Er kun en del af gulvet åbent, går varmen i den del: den bliver hurtigere varm og skal have varmere vand."""
        part = max(fo[i], PART_MIN)
        u = e / (s_h * part)
        return max(FLOW_MIN, min(FLOW_MAX, target + u + (xs[i] - u) * s_k2 + s_kp * pw / part))

    def slab_cop(i: int, e: float, pw: float) -> float:
        return cop_at(model, c_a + c_b * hours[i].t_out + c_c * slab_flow(i, e, pw), pw)

    def slab_update() -> None:
        """Gulvets temperatur time for time med planens varme – og hvad mere varme i en time koster i de senere timer."""
        if not slab:
            return
        x = float(floor_x or 0.0)
        for i in range(n):
            xs[i] = x
            u = q[i] / (s_h * max(fo[i], PART_MIN))
            x = u + (x - u) * s_k
        t = 0.0  # de senere timers følsomhed (kr pr. °C varmere gulv ved timens start), aftagende med afstanden
        for i in range(n - 1, -1, -1):
            down[i] = t * (1 - s_k) / (s_h * max(fo[i], PART_MIN))
            w = 0.0
            if q[i] > 0 and av[i] > 0:
                pw = q[i] / (av[i] * fg[i])
                cop = slab_cop(i, q[i], pw)
                if cop > 1.2 and FLOW_MIN < slab_flow(i, q[i], pw) < FLOW_MAX:
                    w = hours[i].price * q[i] / fg[i] / cop ** 2 * -c_c * s_k2
            t = w + s_k * t

    def el(i: int, e: float) -> float:
        """El (kWh) for ``e`` kWh varme i time i. I en delvist fri time leveres varmen på den frie del – ved højere effekt.
        Er kun en del af gulvet åbent, regnes der med det varmere vand, den del skal have."""
        if e <= 0:
            return 0.0
        if slab:
            return e / fg[i] / slab_cop(i, e, e / (av[i] * fg[i]))
        return av[i] * _el(model, hours[i].t_out, e / (av[i] * fg[i]), target, fo[i])

    # Lavt og jævnt: fremløbet må højst ligge ``flow_margin`` °C over det lærte fremløb ved timens
    # udetemperatur. Det begrænser effekten pr. time, så varmen spredes over flere timer (højere COP, færre afrimninger).
    em = model.emission_kw_k
    top = min(FLOW_MAX, flow_top) if flow_top is not None else FLOW_MAX  # det højeste fremløb, varmepumpen kan køre med
    lim = [top] * n  # timens fremløbsgrænse i almindelig drift
    pcap = [model.p_max] * n
    if flow_margin is not None and em > 0:
        for i, h in enumerate(hours):
            lim[i] = model.flow_c0 + model.flow_slope * h.t_out + flow_margin
            pcap[i] = min(model.p_max, max(model.p_min, (lim[i] - target) * em))

    # Gulvene tager kun varme gennem åbne kredse (0.60.0 – brugeren 2/12-2026: »at køre varmepumpen for et rum som allerede er
    # over måltemp virker som fråds«). Står rummene med telestat ved deres lukketemperatur (gulv + bånd), kan kun de åbne
    # kredse tage varme. Det er fysik, ikke en regel (0.68.0 – brugeren 6/12-2026, efter at telestaterne var taget af de
    # store kredse: planen ventede et døgn og lod et rum gå under gulvet, fordi tre små, varme rum stod lukket):
    # - Varmepumpen kan ikke gå under sin laveste effekt. En mindre del af gulvet tager den kun med varmere vand:
    #   fremløb = rum + effekt ÷ (gulvets afgivelse × den åbne del). Det koster COP, og det står i timens pris – så planen
    #   selv vejer en billig time med en del af gulvet mod en dyr time med hele gulvet.
    # - Kan den åbne del ikke tage den laveste effekt, selv ved det højeste fremløb, varmepumpen kan køre med, kører den i
    #   korte ture (2/12: kun badet åbent, 0,2 kW i gulvet, 38–40 °C og ture på 10–20 min). Sådan en time får ingen varme –
    #   heller ikke for et enkelt rum under sit krav (0.61.0, brugeren 2/12: »bedre at acceptere, hvis et enkelt rum er under,
    #   og af økonomihensyn lukke for varmeproduktionen«). Varmen kommer, når flere kredse åbner.
    # Hele gulvet åbent: som altid – den laveste effekt må bruges, også når fremløbsgrænsen giver mindre.
    # - Rum uden telestat får varmen, også når de er varme nok (over gulv + bånd, ``t_full``).
    # Uden målte andele gælder intet af det (ingen viden om kredsene).
    loops = Loops(rooms)
    gated = loops.gated
    p_top = [model.p_max]  # den største effekt, planen må lægge i en time (hæves i trin 3d: økonomi og effekt)
    gate = [True] * n

    def room_for(i: int) -> float:
        """Så mange kW kan gulvet få i time i: hele gulvet som før; en del af gulvet det, den del tager ved timens
        fremløbsgrænse – dog altid varmepumpens laveste effekt (den kan ikke gå lavere; fremløbet bliver så højere)."""
        if fo[i] >= 1.0 - 1e-9 or em <= 0:
            return pcap[i]
        return min(p_top[0], max(model.p_min, fo[i] * (lim[i] - target) * em))

    def can_take(f: float, i: int) -> bool:
        """Kan den åbne del af gulvet tage varmepumpens laveste effekt ved det højeste fremløb?"""
        if f >= 1.0 - 1e-9:
            return True
        if em <= 0:
            return f * model.p_max >= model.p_min - 1e-9
        return f * (max(top, lim[i]) - target) * em >= model.p_min - 1e-9

    def starts(sim: dict[str, list[float]], i: int) -> dict[str, float]:
        """Rummenes temperatur ved begyndelsen af time i."""
        return {r.name: (sim[r.name][i - 1] if i > 0 else r.t_now) for r in rooms}

    # »Jeg fryser« (0.67.0, brugeren 6/12-2026): en manuel tilsidesættelse – i dens timer flytter lukketemperaturen med
    # målet, og reglen om for få åbne kredse gælder ikke (før stod varmepumpen stille, selv med »jeg fryser« slået til)
    cr = [boost if i < boost_hours else 0.0 for i in range(n)] if boost > 0 and boost_hours > 0 else None

    def floors(sim: dict[str, list[float]]) -> list[bool]:
        """Pr. time: kan gulvene tage varmepumpens laveste effekt ved timens start? Sætter også den åbne del (``fo``), som
        timens rum, fremløb og pris regnes af (se ``Loops``)."""
        if not gated:
            return [True] * n
        out = []
        for i in range(n):
            st, up = starts(sim, i), (cr[i] if cr else 0.0)
            fp[i], fo[i], _gain = loops.state(st, up)
            # »jeg fryser« er en manuel tilsidesættelse: dens timer er aldrig lukkede (0.67.0)
            out.append(bool(cr and cr[i] > 0) or can_take(fo[i], i))
        return out

    def reaches(r: PlanRoom, sim: dict[str, list[float]], j: int) -> bool:
        """Varme i time j når rummet: dets kreds er åben ved timens start (rum uden telestat: altid)."""
        return not (r.share and r.t_close is not None and starts(sim, j)[r.name] >= r.t_close + (cr[j] if cr else 0.0))

    def drop_closed() -> float:
        """Fjern varmen i timer, hvor gulvene ikke kan tage den – forfra, da en senere time kan åbne, når en tidligere
        falder væk – og skær en time ned til det, den åbne del af gulvet kan tage. Giver den fjernede varme (kWh)."""
        gone = 0.0
        for _ in range(2 * n + 2):
            g = floors(simulate_rooms(rooms, hours, q, past_q, cr))
            i = next((k for k in range(n) if q[k] > 0 and fr[k] > 0
                      and (not g[k] or q[k] > room_for(k) * av[k] * fg[k] + 1e-9)), None)
            if i is None:
                gate[:] = g
                break
            left = room_for(i) * av[i] * fg[i] if g[i] else 0.0
            gone += q[i] - left
            q[i] = left
            for j in orphans():
                gone += q[j]
                q[j] = 0.0
        return gone

    def add_cost(i: int, amount: float) -> float:
        """Ekstra el-pris (kr) for at lægge ``amount`` kWh mere i time i."""
        p0, p1 = q[i], q[i] + amount
        if p1 > room_for(i) * av[i] * fg[i] + 1e-9:
            return float("inf")
        return hours[i].price * (el(i, p1) - el(i, p0)) + amount * down[i]

    def add_cheapest(cands: list[int], amount_left: float) -> float:
        """Læg en portion i den billigste kandidat-time. Giver mængden tilbage (0 = ingen plads)."""
        best, best_c, best_a = None, float("inf"), 0.0
        slab_update()
        for i in cands:
            if not usable(i) or not gate[i]:
                continue
            a = max(STEP, model.p_min * av[i] * fg[i]) if q[i] == 0 else STEP
            c = add_cost(i, a) / a
            if c < best_c:
                best, best_c, best_a = i, c, a
        if best is None:
            return 0.0
        q[best] += best_a
        return best_a

    def effect(r: PlanRoom, sim: dict[str, list[float]], j: int, i: int) -> float:
        """Så mange °C hæver én kWh varme i time j rummet ved udgangen af time i – rummodellens egne led: varmen i samme
        time og gulvets forsinkede varme 6 timer senere, begge aftagende med rummets afkøling, og den del af varmen,
        rummets kreds får, som kredsene står i time j."""
        f = 1.0
        if r.share:
            f = loops.state(starts(sim, j), cr[j] if cr else 0.0)[2].get(r.name, 0.0)
        if r.out_gain:
            f *= out_factor(r.out_gain, r.out_ref, hours[j].t_out)
        keep = min(1.0, max(0.0, 1.0 - r.cool_per_hk))
        e = r.heat_now * keep ** (i - j)
        if i - j >= 6:
            e += r.heat_delayed * keep ** (i - j - 6)
        return f * e

    def add_best(cands: list[int], r: PlanRoom, i_bad: int, sim: dict[str, list[float]]) -> float:
        """Læg en portion i den time, hvor den hæver rummet ``r`` ved udgangen af time ``i_bad`` billigst (kr pr. °C) – ikke
        i den billigste time pr. kWh (0.73.0). Et gulv giver en stor del af varmen flere timer senere: varme lige før, rummet
        mangler den, virker kun lidt, så den billigste time pr. kWh kan være den dyreste pr. grad. Giver mængden tilbage
        (0 = ingen plads, eller ingen time når rummet i tide)."""
        best, best_c, best_a = None, float("inf"), 0.0
        slab_update()
        for i in cands:
            if not usable(i) or not gate[i]:
                continue
            e = effect(r, sim, i, i_bad)
            if e <= 1e-9:
                continue
            a = max(STEP, model.p_min * av[i] * fg[i]) if q[i] == 0 else STEP
            c = add_cost(i, a) / (a * e)
            if c < best_c:
                best, best_c, best_a = i, c, a
        if best is None:
            return 0.0
        q[best] += best_a
        return best_a

    # 2) vandfyldning til husets behov – kun i timer, hvor gulvene kan tage varmen (regnet uden ny varme)
    if gated and rooms:
        gate[:] = floors(simulate_rooms(rooms, hours, q, past_q, cr))
    need = sum(demand)
    guard = 0
    while sum(q) < need - 1e-6 and guard < 2000:
        guard += 1
        if not add_cheapest(free, need - sum(q)):
            # Lukkede gulve er ikke mangel på timer: rummene er varme nok – det ses i rummenes forudsigelse
            if all(gate[i] for i in free):
                plan.warnings.append("behovet kan ikke dækkes i de frie timer")
            break
    closed_kwh = drop_closed() if gated and rooms else 0.0

    # 3) rummene: kommer et rum under min + usikkerhed, lægges varme i den frie time før, hvor den hæver rummet billigst
    #    (kr pr. °C på det tidspunkt, rummet mangler den – ``add_best``, 0.73.0; før: den billigste time pr. kWh).
    #    Kan en time ikke rettes (fx rød lige nu, eller timerne før er fulde), springes netop den time
    #    over, og tjekket fortsætter – så der stadig varmes op før næste blokering. Husets behov i de
    #    blokerede timer må flyttes frem; derudover kan hvert rum højst kræve 10 kWh ekstra, så ét svagt
    #    rum ikke trækker hele planen. Ved samme pris pr. grad lægges varmen så sent som muligt før behovet.
    #    Usikkerheden er en forsikring (0.79.0, brugeren 7/12-2026: »ja, byg det«): på økonomi købes den kun i periodens
    #    billigste tredjedel af de frie timer – husets grønne zone. Selve gulvet (og forvarmningen før en blokering) holdes
    #    i enhver fri time. Før blev der varmet i dyre timer for et rum, der i forvejen blev forudsagt over sit gulv
    #    (7/12: 3,8 kr kl. 21–23 for at hæve et rum 0,03 °C).
    skip: set[tuple[str, int]] = set()
    extra: dict[str, float] = {}
    over: dict[int, float] = {}  # trin 3d: timer over den rolige effekt (kW, mens der varmes)
    power: dict[str, Any] | None = None
    cap = 10.0 + sum(d for d, h in zip(demand, hours) if h.blocked)
    insure = prio == PRIORITY_NAMES["economy"] and not boost > 0
    cheap = cheap_hours(hours, free) if insure and free else set(free)
    unins: set[str] = set()  # rum, hvis margen ikke blev købt, fordi der ikke var en billig time i tide
    # (0.80.0) Økonomi venter på de billige timer: et rum må i en dyr time gå så langt under gulvet som i en rød time
    # (brugerens eget tal), før der købes varme i en dyr time. Gulvet er stadig kravet – varmen til det købes i de billige
    # timer, også på forhånd, så rummet holder gennem de dyre.
    # (0.87.0, brugeren 9/12-2026: »systemet er nødt til at kunne spille, hvor bolden ligger«) De dyre timer har deres eget
    # tal (``dear``): holder planen ikke rummene, købes varmen i de dyre timer. Uden tallet gælder tallet for røde timer.
    dip = (max(economy, red_allowance) if dear is None else max(0.0, dear)) if insure else 0.0
    dips: set[str] = set()

    def low_at(r: PlanRoom, i: int) -> float:
        """Det, rummet mindst skal holde, når varmen kun kan købes i en dyr time."""
        j = min(i, n - 1)
        return hard_at(r, i) - (0.0 if hours[j].blocked else dip)

    def hard_at(r: PlanRoom, i: int) -> float:
        """Kravet uden usikkerheden: gulvet (og forvarmningen) – efter planens slutning som i dens sidste time."""
        j = min(i, n - 1)
        return limit(r, j) + pre[j]

    def fill_rooms(hard_only: bool = False) -> None:
        """``hard_only``: kun selve gulvet (uden usikkerheden) – brugt, når de billige timer får mere effekt (0.86.0)."""
        for _ in range(1500):
            sim = simulate_rooms(rooms, hours, q, past_q, cr)
            worst: tuple[int, PlanRoom] | None = None
            for r in rooms:
                for i, t in enumerate(sim[r.name]):
                    if t < limit(r, i) + (0.0 if hard_only else _mg(r, i)) + pre[i] - (1e-9 if hard_only else 0.0) and (r.name, i) not in skip:
                        if worst is None or i < worst[0]:
                            worst = (i, r)
                        break
            if worst is None:
                break
            i_bad, r = worst
            if extra.get(r.name, 0.0) >= cap:
                skip.update((r.name, k) for k in range(i_bad, n))
                continue
            if gated:
                gate[:] = floors(sim)
            soft = insure and sim[r.name][i_bad] >= hard_at(r, i_bad) - 1e-9  # kun usikkerheden mangler
            wait = insure and not soft and sim[r.name][i_bad] >= low_at(r, i_bad) - 1e-9  # under gulvet, men inden for det tilladte
            # ``hard_only``: den ekstra effekt lægges kun i de billige timer – også for et rum, der er længere nede
            added = add_best([j for j in reversed(free)
                              if j <= i_bad and reaches(r, sim, j) and (not (soft or wait or hard_only) or j in cheap)],
                             r, i_bad, sim)
            if added:
                extra[r.name] = extra.get(r.name, 0.0) + added
            else:
                skip.add((r.name, i_bad))
                if soft:
                    unins.add(r.name)
                elif wait:
                    dips.add(r.name)

    fill_rooms()

    if gated and rooms:
        closed_kwh += drop_closed()

    # 3b) skær overskud væk: husets behov er kun et udgangspunkt. Holder rummene sig over kravet uden en portion
    #     (fordi de er varme nu, eller gulvet har varme gemt), fjernes den – dyreste først. Så sænkes effekten og
    #     dermed fremløbet, når modellen forudser, at rummene klarer sig med mindre. Uden rummodeller: intet skæres.
    if rooms:
        def need_ok(sim2: dict[str, list[float]], base: dict[str, list[float]], hour: int) -> bool:
            # (0.79.0) en portion i en dyr time skal kun holde gulvet – usikkerheden købes i de billige timer
            req = floor_at if hour in cheap else low_at
            return all(t >= req(r, i) - 1e-6 or t >= b - 1e-6
                       for r in rooms for i, (t, b) in enumerate(zip(sim2[r.name], base[r.name])))

        def after_cut(i: int) -> float:
            """Timens varme uden sin sidste portion – en time på laveste effekt falder helt væk."""
            return q[i] - STEP if q[i] - STEP >= model.p_min * av[i] * fg[i] - 1e-9 else 0.0

        def cut_gain(i: int) -> float:
            """Kr pr. kWh varme, der spares ved at tage timens sidste portion (pris × el for den, inkl. lavere COP ved højere
            fremløb). Står timen på laveste effekt, falder hele timen væk – så er det timens gennemsnitspris, der spares
            (0.68.0: før blev den vægtet som en sidste portion, så en billig time på laveste effekt kunne ryge før en dyr)."""
            lo = after_cut(i)
            return hours[i].price * (el(i, q[i]) - el(i, lo)) / (q[i] - lo) + down[i]

        sim = simulate_rooms(rooms, hours, q, past_q, cr)
        for _ in range(400):
            # Dyreste varme først
            slab_update()
            cands = sorted((i for i in free if q[i] > 0), key=lambda i: -cut_gain(i))
            cut = False
            for i in cands:
                old = q[i]
                q[i] = after_cut(i)
                # Falder nabotimen væk, falder den delvist frie time med (den kan ikke stå alene)
                gone = {j: q[j] for j in orphans()}
                for j in gone:
                    q[j] = 0.0
                sim2 = simulate_rooms(rooms, hours, q, past_q, cr)
                if need_ok(sim2, sim, i):
                    sim, cut = sim2, True
                    plan.trimmed_kwh = round(plan.trimmed_kwh + old - q[i] + sum(gone.values()), 2)
                    break
                q[i] = old
                for j, v in gone.items():
                    q[j] = v
            if not cut:
                break
        if insure:
            fill_rooms()  # det, de dyre timer bar af usikkerheden, købes i de billige timer, når de ligger i tide

        # 3d) Økonomi og effekt (0.70.0, brugeren 6/12-2026: »Økonomi må godt køre mange timer ved lav effekt, hvis varme
        #     kWh/kr kan forsvare det og det forbedrer økonomien i forhold til f.eks. at køre fuld gas i de 8 billigste
        #     timer«). Planen ovenfor holder varmepumpen i sit rolige område. Her prøves det time for time, dyreste først:
        #     kan timens varme købes billigere i andre timer? Timen tages ud, og rummene fyldes op igen i de billigste
        #     timer før det sted, de mangler varmen. Byttet beholdes kun, når planen bliver billigere, og rummene holder
        #     lige så godt. Først inden for den rolige effekt (den rolige plan, så billig den kan blive); derefter op til
        #     varmepumpens fulde effekt og uden fremløbsloft – fremløbet følger effekten og gulvets temperatur, og det står
        #     i prisen. Fuld effekt bruges kun, når den sparer nok mod den rolige plan (``FULL_GAIN_KR``/``FULL_GAIN_SHARE``)
        if full_kw is not None and slab and full_kw > model.p_max + 0.05:
            def total() -> float:
                slab_update()
                return sum(hours[i].price * el(i, q[i]) for i in free if q[i] > 0)

            def start_cost() -> float:
                """Det, planens starter koster (kr): husets målte ekstra el pr. start til prisen i den time, kørslen
                begynder – eller ``START_KR`` pr. start, indtil tallet er lært. En kørsel, der fortsætter fra nu, er
                ingen start."""
                c, on = 0.0, ran_before
                for i, v in enumerate(q):
                    if v > 1e-9 and not on:
                        c += START_KR if model.start_kwh is None else model.start_kwh * hours[i].price
                    on = v > 1e-9
                return c

            def score() -> float:
                """Det, søgningen gør mindst: planens pris og starternes pris (``start_cost``) – så to korte kørsler med
                en pause imellem ikke vælges frem for én lang, når starten koster mere end det sparede."""
                return total() + start_cost()

            budget = [FULL_SIM_BUDGET]

            def refill(base: dict[str, list[float]]) -> bool:
                """Læg varme i de billigste timer før, til rummene holder lige så godt som i ``base``."""
                for _ in range(120):
                    budget[0] -= 1
                    if budget[0] < 0:
                        return False
                    sim2 = sim_tail()
                    bad: tuple[int, PlanRoom] | None = None
                    for r in rooms:
                        for i, (t, b) in enumerate(zip(sim2[r.name], base[r.name])):
                            if t < floor_at(r, i) - 1e-6 and t < b - 1e-6:
                                if bad is None or i < bad[0]:
                                    bad = (i, r)
                                break
                    if gated:
                        gate[:] = floors(sim2)
                    if bad is None:
                        # varmen skal også kunne være i gulvene, som kredsene så står
                        return not orphans() and not any(q[k] > 0 and (not gate[k] or q[k] > room_for(k) * av[k] * fg[k] + 1e-9)
                                                         for k in free)
                    if not add_best([j for j in reversed(free) if j <= bad[0] and reaches(bad[1], sim2, j)], bad[1], bad[0], sim2):
                        return False
                return False

            def lump(k: int) -> float:
                """Den mindste varme, timen kan have (varmepumpens laveste effekt i timens frie del)."""
                return max(STEP, model.p_min * av[k] * fg[k])

            def gaps() -> list[tuple[int | None, list[int], int]]:
                """Korte pauser mellem to kørsler: (timen før – None, når kørslen fortsætter fra nu –, pausens timer, timen
                efter). Kun pauser på højst ``GAP_MAX_H`` hele, frie timer, hvor gulvene kan tage varmen."""
                out: list[tuple[int | None, list[int], int]] = []
                i = 0
                while i < n:
                    if q[i] > 1e-9 or not (i == 0 and ran_before or i > 0 and q[i - 1] > 1e-9):
                        i += 1
                        continue
                    j = i
                    while j < n and q[j] <= 1e-9:
                        j += 1
                    hole = list(range(i, j))
                    if (j < n and len(hole) <= GAP_MAX_H
                            and all(fr[k] >= 1.0 and av[k] > 0 and gate[k] and lump(k) <= room_for(k) * av[k] * fg[k] + 1e-9
                                    for k in hole)):
                        out.append((i - 1 if i > 0 else None, hole, j))
                    i = j
                return out

            def shave(base: dict[str, list[float]], keep: set[int]) -> None:
                """Tag de dyreste portioner ud igen, så længe rummene holder lige så godt som i ``base`` – uden at slukke en
                time (det ville give en ny pause) og uden at røre timerne i ``keep``."""
                for _ in range(80):
                    slab_update()
                    cut = False
                    for i in sorted((k for k in free if k not in keep and q[k] - STEP >= lump(k) - 1e-9), key=lambda k: -cut_gain(k)):
                        budget[0] -= 1
                        if budget[0] < 0:
                            return
                        q[i] -= STEP
                        if need_ok(sim_tail(), base, i):
                            cut = True
                            break
                        q[i] += STEP
                    if not cut:
                        return

            def improve() -> float:
                """Flyt varme fra de dyreste timer til billigere, og luk korte pauser mellem to kørsler, så længe planen bliver
                billigere (pris + starternes pris, ``start_cost``). Giver planens pris (kr)."""
                for _ in range(60):
                    budget[0] -= 1
                    if budget[0] < 0:
                        break
                    base = sim_tail()
                    if gated:
                        gate[:] = floors(base)
                    kr0 = score()
                    moved = False
                    for j in sorted((i for i in free if q[i] > 0), key=lambda i: -cut_gain(i)):
                        snap = list(q)
                        # Hele timen, halvdelen eller den sidste portion (0.73.0): varmen lægges tilbage i hele portioner,
                        # så én portion kan se dyr ud at flytte, selv om hele timen er billigere et andet sted
                        low = model.p_min * av[j] * fg[j]
                        half = snap[j] - STEP * max(1, round((snap[j] - low) / STEP / 2))
                        best_q, best_kr = None, kr0 - 0.01
                        for left in sorted({0.0, half if half >= low - 1e-9 else 0.0, after_cut(j)}):
                            q[:] = snap
                            q[j] = left
                            for o in orphans():
                                q[o] = 0.0
                            if refill(base) and (kr := score()) < best_kr:
                                best_q, best_kr = list(q), kr
                        q[:] = snap
                        if best_q is not None:
                            q[:] = best_q
                            moved = True
                            break
                    if not moved:
                        # En kort pause mellem to kørsler lukkes med varmepumpens laveste effekt; varmen tages fra de to
                        # nabotimer og derefter fra de dyreste portioner, så rummene får det samme (0.73.0)
                        for a, hole, b in gaps():
                            snap = list(q)
                            need = 0.0
                            for k in hole:
                                q[k] = lump(k)
                                need += q[k]
                            for k in (b, a):
                                if k is not None and need > 1e-9:
                                    take = min(need, STEP * int((q[k] - lump(k)) / STEP + 1e-9))
                                    q[k] -= take
                                    need -= take
                            if gated:
                                gate[:] = floors(sim_tail())
                            if refill(base):
                                shave(base, set(hole))
                                if not orphans() and score() < kr0 - 0.01:
                                    moved = True
                                    break
                            q[:] = snap
                    if not moved:
                        break
                if gated:
                    gate[:] = floors(simulate_rooms(rooms, hours, q, past_q, cr))
                return total()

            def row(kr: float) -> dict[str, Any]:
                return {"kr": round(kr, 1), "timer": sum(1 for v in q if v > 0), "kwh": round(sum(q), 1)}

            calm_kr = improve()
            q_calm, pcap_calm, lim_calm, calm_row = list(q), list(pcap), list(lim), row(calm_kr)
            dips_calm = set(dips)
            p_top[0], pcap[:], lim[:] = full_kw, [full_kw] * n, [top] * n

            def short() -> float:
                """Gradtimer under selve gulvet (uden usikkerheden) i planens timer."""
                sim = simulate_rooms(rooms, hours, q, past_q, cr)
                return sum(max(0.0, hard_at(r, i) - t) for r in rooms for i, t in enumerate(sim[r.name]))

            # (0.86.0, brugeren 9/12-2026: »i nat har der været billige timer … men temperaturen er koldere allerede på vej
            # ind i de dyrere«) Rum, der venter under gulvet på de billige timer, fordi de billige timer er fyldt op til den
            # rolige effekt, får her mere effekt i de billige timer. At gå under gulvet er kun for de dyre timer – de billige
            # skal bruges helt, før et rum sendes koldt ind i de dyre.
            short_calm = short_full = short() if dips else 0.0
            if dips:
                was = set(dips)
                skip.difference_update({x for x in skip if x[0] in was})
                dips.clear()
                if gated:
                    gate[:] = floors(simulate_rooms(rooms, hours, q, past_q, cr))
                fill_rooms(hard_only=True)
                short_full = short()
            full_kr = improve()
            if dips:
                short_full = short()
            holds = short_calm - short_full >= SHORT_GAIN

            def calm_cap(i: int) -> float:
                """Så meget må timen rumme i den rolige plan (kW), som kredsene står nu."""
                if fo[i] >= 1.0 - 1e-9 or em <= 0:
                    return pcap_calm[i]
                return min(model.p_max, max(model.p_min, fo[i] * (lim_calm[i] - target) * em))

            over = {i: q[i] / (av[i] * fg[i]) for i in free if q[i] > calm_cap(i) * av[i] * fg[i] + 0.05}
            if not over and full_kr < calm_kr - 0.01:
                # søgningen fandt en billigere plan, som holder sig inden for den rolige effekt: den er den rolige plan
                q_calm, calm_kr, calm_row = list(q), full_kr, row(full_kr)
            spar = calm_kr - full_kr
            # Valget fra sidste plan holdes, så længe mere effekt sparer det halve af kravet (0.73.0 – før: enhver gevinst,
            # så en nat blev kørt hårdere for 0,2 kr)
            need_kr = max(FULL_GAIN_KR, FULL_GAIN_SHARE * calm_kr) * (FULL_KEEP if full_prev else 1.0)
            power = {"kw": round(model.p_max, 2), "rolig": calm_row, "spar": round(spar, 1),
                     "fuld": {**row(full_kr), "timer_fuld": len(over), "kw": round(max(over.values(), default=0.0), 2)}}
            if dips or holds:
                power["under_gulv"] = {"rolig": round(short_calm, 1), "fuld": round(short_full, 1)}
            if over and holds:
                # mere effekt i de billige timer holder rummene tættere på gulvet: det er kravet, ikke en besparelse
                power["valg"], power["holder"] = "fuld", True
            elif over and spar >= max(need_kr, 0.05):
                power["valg"] = "fuld"
            else:
                if holds or short_full > short_calm + 1e-6:
                    dips.clear()
                    dips.update(dips_calm)
                power["valg"] = "rolig"
                power["grund"] = ("mere effekt i billigere timer gør ikke planen billigere" if not over or spar < 0.05
                                  else f"mere effekt i {len(over)} {'time' if len(over) == 1 else 'timer'} ville kun spare "
                                       f"{spar:.1f} kr (under {need_kr:.1f} kr)")
                q[:], over = q_calm, {}
                p_top[0], pcap[:], lim[:] = model.p_max, pcap_calm, lim_calm
                if gated:
                    gate[:] = floors(simulate_rooms(rooms, hours, q, past_q, cr))

    # 4) for lange pauser brydes med pausens billigste frie time – billigst, som planen selv regner varmens pris (0.71.0:
    #    timens COP med gulvets tilstand og rimens faktor, ikke ligevægtsformlen)
    if max_pause > 0:
        for _ in range(50):
            run, hit = 0, None
            for i in range(n):
                if q[i] > 0 or fr[i] < 1.0:  # blokeret eller delvist fri: tæller ikke som pause og brydes ikke
                    run = 0
                    continue
                run += 1
                if run > max_pause:
                    gap = [j for j in range(i - run + 1, i + 1) if not hours[j].blocked and av[j] > 0]
                    if not gap:
                        break
                    slab_update()
                    hit = min(gap, key=lambda j: hours[j].price * el(j, model.p_min))
                    break
            if hit is None:
                break
            q[hit] = max(q[hit], model.p_min)

    for i in orphans():  # sikkerhedsnet: en delvist fri time står aldrig alene
        q[i] = 0.0

    # 3c) Hold i blokerede timer (0.48.0 – balance og komfort, samme regel som styringen og luft-luft-planen): forudsiges et
    #     rum under grænsen (gulvet minus »røde timer«) i en blokeret time, hvor der må varmes, lægges varmepumpens laveste
    #     effekt i timen selv – eller i den nærmeste tilladte blokerede time før den, så gulvet når at give varmen. Det kommer
    #     efter forvarmningen: varme før en blokering er billigere end varme i den.
    #     Nødtimer (0.91.0, ``PlanHour.emergency``): efter den længste tid uden varme må der varmes i resten af blokeringen –
    #     også over prisloftet og på økonomi – men kun til nødgulvet, og i de billigste nødtimer før behovet.
    held: set[int] = set()

    def may_hold(j: int) -> bool:
        return hours[j].blocked and (hours[j].emergency or bool(hold_hours and hours[j].ts in hold_hours))

    def hold_lim(r: PlanRoom, i: int) -> float:
        return emergency_floor(r.t_min, red_allowance) + (boost if i < boost_hours else 0.0) if hours[i].emergency else limit(r, i)

    if rooms and any(may_hold(i) for i in range(n)):
        sim = simulate_rooms(rooms, hours, q, past_q, cr)
        dead: set[tuple[int, int]] = set()
        lost: set[int] = set()
        for _ in range(12 * n):
            bad = min((i for r in rooms for i, t in enumerate(sim[r.name])
                       if may_hold(i) and i not in lost and t < hold_lim(r, i)), default=None)
            if bad is None:
                break
            j = hold_pick(hours, bad, [k for k in range(bad + 1) if may_hold(k) and q[k] < model.p_max - 1e-9 and (bad, k) not in dead])
            if j is None:
                if not hours[bad].emergency:
                    break
                lost.add(bad)  # nødtimen kan ikke nås (for sent eller fuldt): de senere timer skal stadig holdes
                continue
            old, old_fr, old_av = q[j], fr[j], av[j]
            if old <= 0:
                fr[j] = hours[j].left
                av[j] = fr[j] * (1.0 - min(0.9, max(0.0, busy[j]))) if busy and j < len(busy) else fr[j]
            q[j] = min(model.p_max * hours[j].left, old + (max(STEP, model.p_min * hours[j].left) if old <= 0 else 2 * STEP))
            sim2 = simulate_rooms(rooms, hours, q, past_q, cr)
            if min(sim2[r.name][bad] - sim[r.name][bad] for r in rooms if sim[r.name][bad] < hold_lim(r, bad)) < 0.005:
                q[j], fr[j], av[j] = old, old_fr, old_av  # varmen når ikke rummet: intet at hente i rød
                if not hours[bad].emergency:
                    break
                dead.add((bad, j))  # nødtime: prøv den næstbilligste
                continue
            sim = sim2
            held.add(j)

    # 5) resultat time for time. Der advares kun, når et rum ventes under selve min. (ikke min. + usikkerhed).
    plan.rooms = simulate_rooms(rooms, hours, q, past_q, cr)
    lab = label or (lambda ts: f"om {(ts - hours[0].ts) // 3600} t")
    def lim5(r: PlanRoom, j: int) -> float:
        """Planens grænse i resultatet: gulvet – på økonomi det tilladte under gulvet i en dyr time (0.80.0)."""
        return limit(r, j) - (dip if dip and not hours[j].blocked and j not in cheap else 0.0)

    for r in rooms:
        s = plan.rooms[r.name]
        k = min(range(n), key=lambda j: s[j] - lim5(r, j))
        if s[k] < lim5(r, k):
            plan.warnings.append(f"{r.name}: {s[k]:.1f} °C {lab(hours[k].ts)} er under planens grænse ({lim5(r, k):.1f})")
            plan.deficit = max(plan.deficit, round(lim5(r, k) - s[k], 2))
            first = next((j for j in range(n) if s[j] < lim5(r, j)), k)
            short = [max(0.0, lim5(r, j) - s[j]) for j in range(n)]
            # gh: gradtimer under grænsen i hele perioden, timer: antal timer under – dybde og varighed (til prioriteten)
            plan.problems.append({"rum": r.name, "ts": hours[k].ts, "temp": round(s[k], 1), "grænse": round(lim5(r, k), 1),
                                  "under": round(lim5(r, k) - s[k], 2), "fra_ts": hours[first].ts, "blokeret": bool(hours[k].blocked),
                                  "gh": round(sum(short), 2), "timer": sum(1 for v in short if v > 0)})
    shut = floors(plan.rooms) if gated else [True] * n
    slab_update()
    pq, plan.preload, pre_txt = _preload_window(hours, q, lab, red_spans)
    for i, h in enumerate(hours):
        p = round(q[i], 2)  # kWh varme i timen (= kW i en hel time)
        # effekten, mens der varmes (højere i en delvist fri time, en time med varmt vand og i rimvejr)
        pw = p / (av[i] * fg[i]) if p > 0 else 0.0
        # kun en del af gulvet er åbent: det varmere vand, den del skal have, står i timens fremløb og COP (0.68.0)
        part = fo[i] if gated and fo[i] < 1.0 - 1e-9 else 1.0
        if slab:
            # gulvet som lager (0.70.0): fremløb og COP af gulvets temperatur i timen og timens effekt
            flow = round(2 * slab_flow(i, q[i], pw)) / 2 if p > 0 else None
            cop = slab_cop(i, q[i], pw) * fg[i] if p > 0 else None
            cop_ref = cop if cop else slab_cop(i, model.p_min, model.p_min) * fg[i]
        else:
            flow = flow_for(model, pw, target, part) if p > 0 else None
            # COP for den varme, huset får: i rimvejr skal varmepumpen lave mere, end huset får (faktoren)
            cop = _cop(model, h.t_out, pw, target, part) * fg[i] if p > 0 else None
            # COP, hvis varmepumpen varmer i timen (0.53.0, til varmeprisen): planens effekt, ellers dens laveste
            cop_ref = cop if cop else _cop(model, h.t_out, model.p_min, target) * fg[i]
        e_el = p / cop if cop else 0.0
        plan.hours.append({"ts": h.ts, "heat_kw": p, "flow": flow,
                           "price": round(h.price, 3), "t_out": round(h.t_out, 1), "blocked": h.blocked, **({"est": True} if h.est else {}),
                           "cop": round(cop, 2) if cop else None, "cop_ref": round(cop_ref, 2), "cost": round(e_el * h.price, 2),
                           "preload": round(pq[i], 2), **({"free": round(fr[i], 2)} if 0 < fr[i] < 1 else {}),
                           **({"dhw": round(1 - av[i] / fr[i], 2)} if fr[i] > 0 and av[i] < fr[i] - 1e-9 else {}),
                           **({"frost": round(fg[i], 3)} if abs(fg[i] - 1) >= 0.005 else {}),
                           **({"hold": True} if i in held else {}), **({"nød": True} if i in held and h.emergency else {}),
                           **({"fuld": round(pw, 2)} if i in over and p > 0 else {}),
                           # effekten, mens der varmes (0.73.0): den, styringen holder varmepumpen på i timen
                           **({"effekt": round(max(pw, model.p_min), 2)} if p > 0 else {}),
                           **({"åben": round(fp[i], 2)} if p > 0 and part < 1.0 else {}),
                           **({"lukket": True} if not shut[i] and fr[i] > 0 and p == 0 else {}), **_wind_out(h)})
        plan.heat_kwh += p
        plan.el_kwh += e_el
        plan.cost_kr += e_el * h.price
    plan.heat_kwh, plan.el_kwh, plan.cost_kr = round(plan.heat_kwh, 1), round(plan.el_kwh, 1), round(plan.cost_kr, 1)
    plan.power = power
    on = sum(1 for x in plan.hours if x["heat_kw"] > 0)
    # Forvarmning: hvornår der varmes op til en senere blokering (de timer, rummene ellers ville komme under kravet)
    notes: list[str] = []
    if pre_txt:
        notes.append(pre_txt)
    clk = lambda ts: lab(ts).split("kl. ")[-1]  # noqa: E731
    first_shut = next((i for i in range(n) if not shut[i] and fr[i] > 0), None)
    if first_shut is not None:
        last_shut = first_shut
        while last_shut + 1 < n and not shut[last_shut + 1] and fr[last_shut + 1] > 0:
            last_shut += 1
        # Et rum under gulvet imens accepteres (0.61.0): varmepumpen kører ikke for få åbne kredse
        under = [r.name for r in rooms if any(plan.rooms[r.name][j] < r.t_min - 1e-9 for j in range(first_shut, last_shut + 1))]
        span = f"venter {lab(hours[first_shut].ts)}–{clk(hours[last_shut].ts + 3600)}: "
        low = f"; {', '.join(under)} går under gulvet imens – det accepteres" if under else ""
        pct = round(100 * max(fp[first_shut:last_shut + 1]))
        notes.append(span + f"kredsene står ved telestaternes lukketemperatur – de åbne ({pct} % af gulvet) kan ikke tage "
                     f"varmepumpens laveste effekt ({model.p_min:.2f} kW), heller ikke ved det højeste fremløb" + low)
    # Varme med kun en del af gulvet åbent (0.68.0): sig hvor meget, og hvad det gør ved fremløbet
    some = [i for i, x in enumerate(plan.hours) if x.get("åben")]
    if some:
        a = b = some[0]
        while b + 1 in some:
            b += 1
        notes.append(f"{lab(hours[a].ts)}–{clk(hours[b].ts + 3600)} er {round(100 * min(plan.hours[j]['åben'] for j in range(a, b + 1)))} % "
                     f"af gulvet åbent: fremløb ca. {max(plan.hours[j]['flow'] for j in range(a, b + 1)):.0f} °C (regnet med i prisen)")
    if closed_kwh >= 0.5:
        notes.append(f"{closed_kwh:.1f} kWh varme ikke lagt i timer, hvor gulvene ikke kan tage den")
    if plan.trimmed_kwh >= 0.5:
        notes.append(f"{plan.trimmed_kwh:.1f} kWh varme skåret fra, fordi rummene forudsiges at holde uden")
    if dips:
        notes.append(f"{' og '.join(sorted(dips))} må gå op til {dip:.1f} °C under gulvet, til de billige timer kommer (økonomi)")
    if unins - dips:
        # (0.79.0) sig det, når et rum står tættere på gulvet end usikkerheden, fordi der ikke var en billig time i tide
        notes.append(f"{' og '.join(sorted(unins - dips))} holdes på gulvet uden sikkerhedsmargen: den købes kun i de billigste timer")
    if held:
        notes.append(hold_note(hours, held, allowance(economy, red_allowance, True), red_allowance))
    if power:
        k = power["fuld"]["timer_fuld"]
        notes.append(f"økonomi: mere effekt i {k} {'time' if k == 1 else 'timer'} (op til {power['fuld']['kw']:.1f} kW), så rummene "
                     f"er varme, før de dyre timer kommer: {power['under_gulv']['fuld']:.1f} gradtimer under gulvet mod "
                     f"{power['under_gulv']['rolig']:.1f} med rolig drift (højst {power['kw']:.1f} kW: {power['rolig']['kr']} kr mod "
                     f"{power['fuld']['kr']} kr)" if power.get("holder")
                     else f"økonomi: mere effekt i {k} {'time' if k == 1 else 'timer'} (op til {power['fuld']['kw']:.1f} kW) er "
                     f"{power['spar']:.1f} kr billigere end rolig drift (højst {power['kw']:.1f} kW i {power['rolig']['timer']} timer: "
                     f"{power['rolig']['kr']} kr)" if power["valg"] == "fuld"
                     else f"økonomi: rolig drift (højst {power['kw']:.1f} kW) er billigst: {power['grund']}")
    plan.reason = (f"{on} timer, {plan.heat_kwh} kWh varme for ca. {plan.cost_kr} kr" + "".join(" – " + x for x in notes)
                   + (" – " + "; ".join(plan.warnings) if plan.warnings else ""))
    return plan


# Stigens lærte virkning (°C pr. kWh el pr. trin) er få målinger pr. trin, og de støjer: et trin kan komme ud negativt eller
# med en tyvendedel af nabotrinnets (6/12-2026: planen regnede 0,7 kW el for næsten ingen varme, fyldte alle frie timer og
# forudsagde alligevel 17 °C – og trak naborummenes forudsigelse i den anden kildes plan med ned). Planen bruger derfor
# kun det, målingerne kan bære (0.68.0):
# - et højere trin giver ikke MERE varme pr. kWh el end et lavere – trin, der siger det, lægges sammen med naboerne (snit)
# - virkningen på et trin er mindst halvdelen og højst det dobbelte af virkningen midt i området
# - mere el giver aldrig mindre varme: hver ekstra kWh el giver mindst halvdelen af virkningen midt i området
EFF_REL_MIN, EFF_REL_MAX = 0.5, 2.0


def eff_heat(curve: list[tuple[float, float]] | None, e_min: float, e_max: float) -> Callable[[float], float] | None:
    """El pr. time → varme i rummodellernes enhed (kWh el ved virkningen midt mellem ``e_min`` og ``e_max``) ud fra stigens
    lærte virkning pr. trin [(kW el, °C pr. kWh el)]. None, når der er under tre trin, eller målingerne ikke viser, at de
    høje trin giver mindre pr. kWh el end de lave – så regnes el og varme ens."""
    by_kw: dict[float, list[float]] = {}
    for k, e in curve or []:
        if k is not None and e is not None and float(k) > 0:
            by_kw.setdefault(round(float(k), 3), []).append(float(e))
    xs = sorted(by_kw)
    if len(xs) < 3:
        return None
    blocks: list[list[float]] = []  # [sum, antal] – nabotrin, hvor det højere siger mere pr. kWh el, puljes
    for x in xs:
        blocks.append([sum(by_kw[x]) / len(by_kw[x]), 1.0])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] < blocks[-1][0] / blocks[-1][1]:
            s_, c_ = blocks.pop()
            blocks[-1][0] += s_
            blocks[-1][1] += c_
    es = [b[0] / b[1] for b in blocks for _ in range(round(b[1]))]

    def at(x: float) -> float:  # lineært mellem trinene, fladt udenfor
        if x <= xs[0]:
            return es[0]
        for k in range(1, len(xs)):
            if x <= xs[k]:
                return es[k - 1] + (es[k] - es[k - 1]) * (x - xs[k - 1]) / (xs[k] - xs[k - 1])
        return es[-1]

    ref = at((e_min + e_max) / 2)
    if ref <= 0 or es[0] <= es[-1] + 1e-9:
        return None
    rel = [min(EFF_REL_MAX, max(EFF_REL_MIN, e / ref)) for e in es]
    heat = [xs[0] * rel[0]]
    for k in range(1, len(xs)):
        heat.append(max(xs[k] * rel[k], heat[-1] + EFF_REL_MIN * (xs[k] - xs[k - 1])))

    def heat_of(x: float) -> float:
        if x <= xs[0]:
            return x * rel[0]
        for k in range(1, len(xs)):
            if x <= xs[k]:
                return heat[k - 1] + (heat[k] - heat[k - 1]) * (x - xs[k - 1]) / (xs[k] - xs[k - 1])
        return max(x * rel[-1], heat[-1] + EFF_REL_MIN * (x - xs[-1]))

    return heat_of


# Luft-luft-planens to måder at lægge varmen på (0.71.0, se ``make_air_plan``): »tæt på behovet« bruges, når den holder rummene
# lige så godt og er mindst AIR_NEAR_GAIN_KR kr og AIR_NEAR_GAIN_SHARE billigere end »billigste timer først« (var den valgt
# sidst: når den overhovedet er billigere – så skifter planen ikke frem og tilbage). AIR_NEAR_SIM_BUDGET: så mange
# simuleringer må valget af timer koste; derefter lægges resten efter prisen.
AIR_NEAR_GAIN_KR, AIR_NEAR_GAIN_SHARE = 0.5, 0.03
AIR_NEAR_SIM_BUDGET = 3000
# Et stop og en ny start i samme frie periode regnes til så mange kr (slid og opstartstab, 0.72.0): kører varmepumpen, og
# skal den i gang igen før næste blokering, kører den videre på laveste effekt, når det højst koster så meget mere
AIR_START_KR = 1.0


def make_air_plan(hours: list[PlanHour], rooms: list[PlanRoom], e_min: float = 0.3, e_max: float = 1.0,
                  past_q: list[float] | None = None, label: Callable[[int], str] | None = None,
                  preload: float = 0.0, comfort: float = 0.0, red_allowance: float = 0.0, economy: float = 0.0,
                  eff_curve: list[tuple[float, float]] | None = None, red_spans: list[tuple[int, int]] | None = None,
                  hold_hours: set[int] | None = None, near_prev: bool = False, running: bool = False,
                  e_band: list[tuple[float, float]] | None = None, dear: float | None = None) -> Plan:
    """Plan for en luft-luft-varmepumpe: regnet på to måder, og den billigste, der holder rummene, bruges (0.71.0).

    ``dear`` (0.100.4): så meget må et rum gå under gulvet i de dyre timer på økonomi – husets eget tal, som i den vandbårne
    plan. None: tallet for de røde timer.

    ``e_band`` (0.100.0): kildens evne time for time – (typisk, højeste) kWh el, den har brugt i hele driftstimer ved timens
    udetemperatur (``capacity``). Med den bestiller planen aldrig mere, end varmepumpen har vist, den kan bruge; uden den
    gælder ``e_min``/``e_max`` i alle timer.

    ``running`` (0.72.0): varmepumpen kører nu. Huller mellem to kørsler i samme frie periode – også fra »kører nu« til
    planens næste kørsel – fyldes med laveste effekt, når det er billigere end at stoppe og starte igen (``_air_join_runs``).

    »Billigste timer først« lægger hver portion i den billigste frie time før behovet – også når den ligger mange timer før.
    Det er rigtigt, når varmen skal gemmes hen over en blokering, men varme lagt længe før behovet er delvist væk, når den
    skal bruges. »Tæt på behovet« lægger portionen, hvor den dækker mest af det, rummene mangler, pr. krone – det giver lav
    effekt i mange timer, når prisen ikke svinger nok til at betale for tabet (brugeren 6/12-2026: »økonomi må godt køre
    mange timer ved lav effekt, hvis varme kWh/kr kan forsvare det … en generel design holdning«). Hvilken der er billigst,
    afhænger af priserne, blokeringerne og vejret – så planen regner begge og vælger (se ``AIR_NEAR_GAIN_KR``).
    ``near_prev``: »tæt på behovet« blev valgt sidst. ``Plan.method`` viser valget med begge planers tal."""
    kw: dict[str, Any] = dict(past_q=past_q, label=label, preload=preload, comfort=comfort, red_allowance=red_allowance,
                              economy=economy, eff_curve=eff_curve, red_spans=red_spans, hold_hours=hold_hours, e_band=e_band, dear=dear)
    a = _air_plan_once(hours, rooms, e_min, e_max, **kw)
    if not a.hours or a.el_kwh <= 0:
        return a
    b = _air_plan_once(hours, rooms, e_min, e_max, near=True, **kw)
    short = lambda p: sum(float(x.get("under") or 0.0) for x in p.problems)  # noqa: E731 – så langt er rummene under grænsen
    sa, sb = short(a), short(b)
    spar = round(a.cost_kr - b.cost_kr, 1)
    limit = 0.05 if near_prev else max(AIR_NEAR_GAIN_KR, AIR_NEAR_GAIN_SHARE * a.cost_kr)
    tal = lambda p: {"kr": p.cost_kr, "kwh": p.el_kwh, "timer": sum(1 for x in p.hours if x["heat_kw"] > 0)}  # noqa: E731
    if sb < sa - 0.05:
        pick, grund = b, "varmen tæt på behovet holder rummene bedre"
    elif sb > sa + 0.05:
        pick, grund = a, "billigste timer først holder rummene bedre"
    elif spar >= limit - 1e-9:
        pick, grund = b, f"varmen tæt på behovet er {spar:.1f} kr billigere end billigste timer først"
    else:
        pick = a
        grund = ("billigste timer først er billigst" if spar <= 0 else
                 f"varmen tæt på behovet ville kun spare {spar:.1f} kr (under {limit:.1f} kr)")
    pick.method = {"valg": "behov" if pick is b else "billigst", "billigst": tal(a), "behov": tal(b), "spar": spar, "grund": grund}
    if pick is b:
        head, _, rest = pick.reason.partition(" – ")
        pick.reason = f"{head} – {grund}" + (f" – {rest}" if rest else "")
    pick, seed = _air_bridge(pick, hours, rooms, e_min, e_max, pick is b, kw, running)
    return _air_join_runs(pick, hours, rooms, e_min, e_max, bool(pick.method and pick.method["valg"] == "behov"),
                          grund if (pick.method or {}).get("valg") == "behov" else None, kw, running, seed)


def _over_cap(rooms: list[PlanRoom], alt: Plan, pick: Plan) -> bool:
    """Kommer et rum over sit loft (eller længere over) i ``alt`` end i ``pick``? Et loft, varmepumpen selv holder
    (``PlanRoom.cap_own``), tæller kun, når ingen af de rum, den når, er under deres gulv i timen."""
    return any(t > r.t_max + 1e-6 and t > b_ + 1e-6 and not (r.cap_own and j in pick.lacking) for r in rooms if r.t_max is not None
               for j, (t, b_) in enumerate(zip(alt.rooms.get(r.name) or [], pick.rooms.get(r.name) or [])))


def _air_bridge(pick: Plan, hours: list[PlanHour], rooms: list[PlanRoom], e_min: float, e_max: float, near: bool,
                kw: dict[str, Any], running: bool) -> tuple[Plan, dict[int, float]]:
    """En kort pause er ingen pause (0.100.0): kører varmepumpen nu, og har planen varme i den næste time, kører den også
    resten af denne. Planen regnes om hvert kvarter, og to næsten lige gode timer kan bytte plads fra gang til gang – så blev
    varmepumpen slukket og tændt igen efter 30–45 minutter. Varmen er ikke spildt: der skal mindre til bagefter.

    Ikke når et rum så kommer over sit loft (der er ikke plads til varmen – så er det en rigtig pause), og ikke hen over en
    blokering. Giver planen og det el, der ligger fast i den første time (til ``_air_join_runs``)."""
    if not running or len(hours) < 2 or hours[0].blocked or hours[1].blocked:
        return pick, {}
    if pick.hours[0]["heat_kw"] > 0 or pick.hours[1]["heat_kw"] <= 0:
        return pick, {}
    seed = {0: _air_low(kw, 0, e_min)}
    alt = _air_plan_once(hours, rooms, e_min, e_max, near=near, seed=seed, **kw)
    if _over_cap(rooms, alt, pick):
        return pick, {}
    alt.method = {**(pick.method or {}), "bro": round(alt.cost_kr - pick.cost_kr, 1)}
    head, _, rest = alt.reason.partition(" – ")
    alt.reason = f"{head} – kører videre til næste time i stedet for en kort pause" + (f" – {rest}" if rest else "")
    return alt, seed


def _air_low(kw: dict[str, Any], i: int, e_min: float) -> float:
    """Det, varmepumpen typisk bruger i time ``i``, når den kører (evnen, ellers laveste el pr. time)."""
    e_band = kw.get("e_band")
    return float(e_band[i][0]) if e_band and i < len(e_band) else e_min


def air_starts(q: list[float], hours: list[PlanHour], running: bool = False) -> int:
    """Antal starter i en plan (el pr. time): en time med varme efter en time uden – eller efter en blokering. Kører
    varmepumpen nu (``running``), er varme i den første time ingen start."""
    n, on = 0, running
    for j, x in enumerate(q):
        if hours[j].blocked:
            on = False
            continue
        if x > 0 and not on:
            n += 1
        on = x > 0
    return n


def _air_gap(q: list[float], hours: list[PlanHour], running: bool) -> tuple[int, int] | None:
    """Det første hul i driften: frie timer uden varme mellem to kørsler (eller mellem »kører nu« og den næste kørsel)
    uden en blokering imellem – (første time, første time med varme efter hullet)."""
    on, j, n = running, 0, len(q)
    while j < n:
        if hours[j].blocked or q[j] > 0:
            on = not hours[j].blocked
            j += 1
            continue
        k = j
        while k < n and not hours[k].blocked and q[k] <= 0:
            k += 1
        if on and k < n and not hours[k].blocked:
            return j, k
        on, j = False, k
    return None


def gap_text(idx: Iterable[int], hours: list[PlanHour], lab: Callable[[int], str]) -> str:
    """Timerne som tidsrum: »kl. 12–13 og i morgen kl. 06–07« – ét for hver sammenhængende række (0.100.6)."""
    spans: list[list[int]] = []
    for j in sorted(idx):
        if spans and j == spans[-1][1] + 1:
            spans[-1][1] = j
        else:
            spans.append([j, j])
    txt = [f"{lab(hours[a].ts)}–{lab(hours[b].ts + 3600).split('kl. ')[-1]}" for a, b in spans]
    return txt[0] if len(txt) == 1 else ", ".join(txt[:-1]) + " og " + txt[-1]


def _air_join_runs(pick: Plan, hours: list[PlanHour], rooms: list[PlanRoom], e_min: float, e_max: float, near: bool,
                   grund: str | None, kw: dict[str, Any], running: bool, base: dict[int, float] | None = None) -> Plan:
    """Sammenhængende drift (0.72.0 – brugeren 7/12-2026: varmepumpen »tænder og slukker hele tiden, det er dårligt for
    den – stigen skal finde et fornuftigt leje at holde den nødvendige temperatur, særligt hvis strømmen er billig«).

    Har planen et hul mellem to kørsler i samme frie periode – eller kører varmepumpen nu, og planen vil stoppe den og
    starte den igen før næste blokering – regnes planen også med varmepumpen på laveste effekt gennem hullet. Varmen er ikke
    spildt (rummene er varmere, så der skal mindre til bagefter), og hvert stop med ny start koster slid og opstartstab
    (``AIR_START_KR``). Koster det højst så meget mere pr. sparet start, og holder rummene mindst lige så godt uden at
    komme over deres loft, bruges den plan. Et hul, der er dyrere at fylde end det, er en rigtig pause – så står
    varmepumpen stille i timer, ikke i minutter. ``Plan.method["fortsat"]`` viser, hvad der blev fyldt."""
    q0 = [float(h["heat_kw"]) for h in pick.hours]
    if not q0 or _air_gap(q0, hours, running) is None:
        return pick
    short = lambda p: sum(float(x.get("under") or 0.0) for x in p.problems)  # noqa: E731
    s0, n0 = short(pick), air_starts(q0, hours, running)
    seed: dict[int, float] = dict(base or {})
    best: tuple[Plan, float, int, dict[int, float]] | None = None
    cur = q0
    for _ in range(len(q0)):
        gap = _air_gap(cur, hours, running)
        if gap is None:
            break
        seed = {**seed, **{j: _air_low(kw, j, e_min) for j in range(gap[0], gap[1])}}
        alt = _air_plan_once(hours, rooms, e_min, e_max, near=near, seed=seed, **kw)
        cur = [float(h["heat_kw"]) for h in alt.hours]
        extra = round(alt.cost_kr - pick.cost_kr, 1)
        if extra > AIR_START_KR * n0 + 1e-9:
            break  # dyrere end alle planens starter tilsammen: flere fyldte huller kan ikke betale sig
        over = _over_cap(rooms, alt, pick)
        saved = n0 - air_starts(cur, hours, running)
        if saved > 0 and not over and short(alt) <= s0 + 0.05 and extra <= AIR_START_KR * saved + 1e-9:
            best = (alt, extra, saved, dict(seed))
    if best is None:
        return pick
    alt, extra, saved, used = best
    used = {j: v for j, v in used.items() if j not in (base or {})} or used
    lab = kw.get("label") or (lambda ts: f"om {(ts - hours[0].ts) // 3600} t")
    a_, b_ = min(used), max(used) + 1
    alt.method = {**(pick.method or {}), "fortsat": {"fra_ts": hours[a_].ts, "til_ts": hours[a_].ts + (b_ - a_) * 3600,
                                                     "timer": len(used), "ekstra_kr": extra, "sparede_starter": saved,
                                                     "start_kr": AIR_START_KR}}
    why = (f"kører uden stop {gap_text(used, hours, lab)} på laveste effekt: "
           + (f"{saved} stop med ny start ville kun spare {extra:.1f} kr" if extra > 0
              else "det koster ikke mere end at stoppe og starte igen"))
    head, _, rest = alt.reason.partition(" – ")
    alt.reason = head + (f" – {grund}" if grund else "") + f" – {why}" + (f" – {rest}" if rest else "")
    return alt


def _air_plan_once(hours: list[PlanHour], rooms: list[PlanRoom], e_min: float = 0.3, e_max: float = 1.0,
                   past_q: list[float] | None = None, label: Callable[[int], str] | None = None,
                   preload: float = 0.0, comfort: float = 0.0, red_allowance: float = 0.0, economy: float = 0.0,
                   eff_curve: list[tuple[float, float]] | None = None, red_spans: list[tuple[int, int]] | None = None,
                   hold_hours: set[int] | None = None, near: bool = False, seed: dict[int, float] | None = None,
                   e_band: list[tuple[float, float]] | None = None, dear: float | None = None) -> Plan:
    """Plan for en luft-luft-varmepumpe i kWh el pr. time (rummodellerne lærer grader pr. kWh el).

    ``e_band`` (0.100.0): laveste og højeste el for hver time for sig – det, kilden har vist, den kan (se ``make_air_plan``).

    ``seed`` (0.72.0): el, der ligger fast i bestemte timer, før planen lægger resten (time → kWh el; blokerede timer springes
    over) – bruges til at regne planen med varmepumpen kørende videre på laveste effekt (``_air_join_runs``).

    ``near`` (0.71.0): portionen lægges ikke i den billigste time før behovet, men i den time, hvor den dækker mest af det,
    rummene mangler (i alle planens timer), pr. krone – se ``make_air_plan``.

    Grænserne (0.49.2): mens der må varmes, gulvet (+ usikkerhed); i den sidste frie time før en blokering gulvet + det,
    rummet falder i blokeringen, højst ``comfort`` over gulvet; i blokeringen gulvet minus det største af ``economy`` og
    ``red_allowance``. Efter en blokering varmes rummet op fra blokeringens slut – timerne, mens det er på vej op, er ikke et
    problem, og de hentes ikke ind med mere forvarmning før blokeringen.

    ``hold_hours`` (0.46.0): de blokerede timer, hvor der må varmes for at holde rummene højst ``red_allowance`` under
    gulvet (balance og komfort – ikke på økonomi, og ikke timer over prisloftet). Planen lægger kun det nødvendige dér, efter
    at de frie timer er brugt, og mærker timerne med »hold«.

    ``eff_curve``: stigens lærte virkning [(kW el, °C pr. kWh el)] pr. trin. Med mindst tre punkter regner planen med, at
    de høje trin giver mindre varme pr. kWh el: rummene får el × virkning (i forhold til virkningen midt i området), og en
    portion lægges i den time, hvor den giver mest varme pr. krone – så spredes varmen over flere timer på lavere trin,
    når det kan betale sig (lært, ikke en fast regel). Målingerne støjer, så kun det, de kan bære, bruges (``eff_heat``).

    Varmen måles ikke, så der er intet husbehov at fordele. Planen varmer kun så meget, at rummene holder
    gulv + komfort + usikkerhed (+ forvarmning i blokerede timer), i de billigste frie timer før behovet
    (ved samme pris så sent som muligt), og aldrig så meget, at et rum kommer over sit loft (``t_max``).
    Rum uden gulv (``t_min`` −99, ikke med i planen) har kun loft. Der varmes aldrig i blokerede timer.
    ``e_min``/``e_max``: laveste og højeste el pr. time, når varmepumpen kører.

    Udetemperaturen (0.71.0): en luft-luft-varmepumpe giver mere varme pr. kWh el, jo varmere det er ude. Rummenes modeller
    har tallet med (``PlanRoom.out_gain``), så forudsigelsen regner hver times el om efter timens udetemperatur – og en portion
    lægges i den time, hvor den giver mest varme pr. krone: en mild eftermiddagstime kan slå en lidt billigere frostnat.
    Timerne får ``ude_faktor`` (varme pr. kWh el i forhold til ved referencen).

    Ventilationens rum (``PlanRoom.via``, 0.69.0 – brugeren 6/12-2026: et rum bag en lukket dør »bør ikke i sig selv kunne få
    varmepumpen til at skrue op«, når der er varmt, hvor den selv når hen): de måles ved enheden. Set fra varmepumpen er
    rummet aldrig koldere end luften ved enheden minus ``VENT_LIFT`` – planen varmer kun for det, til luften dér er varm nok
    til at forsyne det. Resten er ventilationens opgave; rummets egen forudsigelse vises stadig, som den er.

    Det lærte krav (0.78.0): har rummet sit eget krav til luften ved enheden (``PlanRoom.via_lift``, time for time – lært
    af ventilationens virkning, så natten med lav hastighed kræver varmere luft end dagen), bruges det i stedet for det
    faste tal. Luften ved enheden regnes, som føleren viser den: med kildens egen luft i de timer, den kører
    (``via_jet``). Og kan luften dér ikke blive varmere (``via_cap``), mangler rummet intet, set fra varmepumpen – planen
    siger det i begrundelsen i stedet for at lægge varme, der ikke kan afleveres.
    """
    n = len(hours)
    plan = Plan()
    if n == 0:
        plan.reason = "ingen timer at planlægge"
        return plan
    pre: list[float] = []
    run = 0
    for h in hours:
        run = run + 1 if h.blocked else 0
        pre.append(min(PRELOAD_MAX, max(preload, 0.0) * run / 6))
    known = e_band is not None and len(e_band) == n
    low = [float(b[0]) for b in e_band] if known and e_band else [e_min] * n
    top = [max(float(b[0]), float(b[1])) for b in e_band] if known and e_band else [e_max] * n
    part = lambda j: low[j] if q[j] == 0 else min(AIR_STEP, top[j] - q[j])  # noqa: E731 – den næste portion i timen
    q = [0.0] * n
    for j, v in (seed or {}).items():
        if 0 <= j < n and not hours[j].blocked:
            q[j] = min(max(float(v), 0.0), top[j])
    free = [i for i, h in enumerate(hours) if not h.blocked]
    planned = [r for r in rooms if r.t_min > -50]
    capped = [r for r in rooms if r.t_max is not None]
    names = {r.name for r in rooms}
    via = {r.name: r.via for r in planned if r.via and r.via != r.name and r.via in names}
    via_room = {r.name: r for r in planned if r.name in via}
    heat_of = eff_heat(eff_curve, e_min, e_max)
    use_eff = heat_of is not None
    # Varme pr. kWh el efter timens udetemperatur (kildens tal: det samme i alle dens rum)
    og = next(((r.out_gain, r.out_ref) for r in planned + rooms if r.out_gain), None)
    fo = [out_factor(og[0], og[1], h.t_out) if og else 1.0 for h in hours]

    def qe(x: float) -> float:
        """El omsat til rummenes enhed: el × virkning i forhold til virkningen midt i området."""
        return heat_of(x) if heat_of is not None and x > 0 else x

    def sim_q() -> dict[str, list[float]]:
        return simulate_rooms(rooms, hours, [qe(x) for x in q], past_q)

    def seen(sim: dict[str, list[float]]) -> dict[str, list[float]]:
        """Rummenes temperaturer, set fra varmepumpen: ventilationens rum er aldrig koldere end luften ved enheden minus
        det, rummet kræver af den (se ``PlanRoom.via`` og ``via_seen``). Luften ved enheden er med kildens egen luft i de
        timer, planen lader den køre."""
        if not via:
            return sim
        out = dict(sim)
        for k, v in via.items():
            r = via_room[k]
            # Er rummet ved enheden så varmt, at føleren med kildens egen luft er på sit loft, kan varmepumpen ikke gøre mere
            # for rummet – uanset om den kører i timen eller holder pause (derfor måles loftet her uden kildens egen luft)
            top_u = None if r.via_cap is None else r.via_cap - r.via_jet
            out[k] = [max(t, VIA_MET) if top_u is not None and u >= top_u - 1e-9
                      else via_seen(t, u + (r.via_jet if q[i] > 0 else 0.0), via_lift_at(r, i), None)
                      for i, (t, u) in enumerate(zip(sim[k], sim[v]))]
        return out

    blocks = blocks_of(hours)
    # Den frie periode efter en blokering (0.49.2): for hver fri time den første frie time efter blokeringen før den
    after: list[int | None] = []
    run_from: int | None = None
    for i, h in enumerate(hours):
        if h.blocked:
            run_from = None
        elif i > 0 and hours[i - 1].blocked:
            run_from = i
        after.append(None if h.blocked else run_from)

    # Økonomi (0.81.0, brugeren 7/12-2026: »i økonomi er de gule timer de dyre – rød er no-go« og »det giver da ikke så meget
    # mening at køre fuld varme på imens at det stadig er relativt dyrt«): varmen købes i periodens billigste tredjedel af de
    # frie timer – aldrig i en gul. I de øvrige frie timer – de dyre – må rummet gå så langt under gulvet, som huset siger
    # (``dear``, 0.100.4 – før tallet for røde timer), og usikkerheden købes ikke dér. Samme regel som den vandbårne plan.
    _free = [i for i in range(n) if not hours[i].blocked]
    cheap_h = cheap_hours(hours, _free) if economy > 0 and _free else set(_free)

    def is_dear(i: int) -> bool:
        return economy > 0 and not hours[i].blocked and i not in cheap_h

    def under(i: int) -> float:
        """Så langt rummet må gå under gulvet i timen: røde timer (brugerens tal) og – på økonomi – de dyre."""
        # i en dyr time: husets tal for de dyre timer – ikke økonomiens større tal, som kun gælder de røde
        if is_dear(i):
            return red_allowance if dear is None else max(0.0, dear)
        return allowance(economy, red_allowance, hours[i].blocked)

    def need(r: PlanRoom, i: int) -> float:
        # Brugerens valg: i blokerede (røde) timer må rummet gå op til ``red_allowance`` under gulvet for at spare
        # usikkerheden købes ikke i en dyr time – heller ikke for den første billige time lige efter (dens varme ville ligge
        # i den dyre time før)
        return r.t_min + (0.0 if is_dear(i) or (i > 0 and is_dear(i - 1)) else _mg(r, i)) + pre[i] - under(i)

    def floor_at(r: PlanRoom, i: int) -> float:
        return r.t_min - under(i)

    def pre_targets(sim: dict[str, list[float]]) -> dict[tuple[str, int], float]:
        """Forvarmning før en blokering (0.49.2 – brugeren 30/11-2026: »inden rød forvarmes til +1 (der er en variabel til
        det)«): i den sidste frie time før blokeringen skal rummet op over gulvet med det, det falder i blokeringen (plus
        planens usikkerhed) – højst »rum må svinge over gulvet med« (``comfort``). Mere forvarmes der ikke: det, rummet falder
        ud over det, er det, økonomiens og de røde timers tal tillader."""
        out: dict[tuple[str, int], float] = {}
        if comfort <= 0:
            return out
        for s0, e0 in blocks:
            j = s0 - 1
            if j < 0 or hours[j].blocked:
                continue
            for r in planned:
                t = sim[r.name]
                drop = max(0.0, t[j] - min(t[s0:e0 + 1]))
                out[(r.name, j)] = r.t_min + min(comfort, drop + _mg(r, j))
        return out

    def need_at(r: PlanRoom, i: int, tg: dict[tuple[str, int], float]) -> float:
        n_ = need(r, i)
        return max(n_, tg[(r.name, i)]) if (r.name, i) in tg else n_

    def recovering(r: PlanRoom, s: list[float]) -> set[int]:
        """Timerne efter en blokering, hvor rummet er på vej op til gulvet igen: fra blokeringens slut til den første time, det
        er oppe. Når rummet ikke kommer op, før den frie periode slutter, er timerne et problem som før."""
        out: set[int] = set()
        for _s0, e0 in blocks:
            j = b = e0 + 1
            while j < n and not hours[j].blocked and s[j] < floor_at(r, j) - 0.05:
                j += 1
            if j > b and j < n and not hours[j].blocked:
                out.update(range(b, j))
        return out

    direct = [r for r in planned if r.name not in via and not r.cap_own]

    def lacks(sim: dict[str, list[float]], j: int) -> bool:
        """Er et rum, varmepumpen selv når, under sit gulv i timen (ikke kun under usikkerheden) – eller er timen blokeret?"""
        return hours[j].blocked or any(sim[r.name][j] < floor_at(r, j) - 0.05 for r in direct)

    def new_over_cap(sim: dict[str, list[float]], base: dict[str, list[float]]) -> bool:
        """Kommer et rum over loftet (eller længere over) end uden den nye portion? Et loft, varmepumpen selv holder, er
        ingen grund til at stoppe, mens et rum mangler varme (se ``PlanRoom.cap_own``)."""
        return any(t > r.t_max + 1e-6 and t > b + 1e-6 and not (r.cap_own and lacks(base, j))
                   for r in capped for j, (t, b) in enumerate(zip(sim[r.name], base[r.name])))

    skip: set[tuple[str, int]] = set()
    full: set[int] = set()
    sim = sim_q()
    budget = [AIR_NEAR_SIM_BUDGET]

    def lack(v: dict[str, list[float]], tg: dict[tuple[str, int], float]) -> float:
        """Det, rummene tilsammen mangler i planens timer (°C·timer under behovet), set fra varmepumpen."""
        return sum(max(0.0, need_at(x, i, tg) - t) for x in planned for i, t in enumerate(v[x.name]) if (x.name, i) not in skip)

    def mcost(j: int) -> float:
        """Pris pr. varmeenhed for den næste portion i time j: prisen delt med varmen pr. kWh el ved timens udetemperatur
        (0.71.0) og – når stigens virkning er lært – ved det trin, portionen lander på."""
        if not use_eff:
            return hours[j].price / fo[j]
        a = part(j)
        gain = (qe(q[j] + a) - qe(q[j])) / a if a > 0 else 0.0
        return hours[j].price / max(gain * fo[j], 0.05)

    for _ in range(800):
        tg = pre_targets(sim)
        view = seen(sim)
        worst: tuple[int, PlanRoom] | None = None
        for r in planned:
            for i, t in enumerate(view[r.name]):
                if t < need_at(r, i, tg) and (r.name, i) not in skip:
                    if worst is None or i < worst[0]:
                        worst = (i, r)
                    break
        if worst is None:
            break
        i_bad, r = worst
        # På vej op efter en blokering (rummet har ikke været oppe siden): kun timerne efter blokeringen kan hjælpe – mere
        # forvarmning før den er netop det, økonomiens/rødts tal skal spare (0.49.2). Så varmes der fra blokeringens slut
        b = after[i_bad]
        lo = b if b is not None and all(view[r.name][j] < need_at(r, j, tg) for j in range(b, i_bad)) else 0
        # Billigste frie time før behovet; ved samme pris den seneste (stabil sortering af en omvendt liste)
        cands = sorted((j for j in reversed(free) if lo <= j <= i_bad and j not in full and q[j] < top[j] - 1e-9), key=mcost)
        if near and len(cands) > 1 and budget[0] > 0:
            # Tæt på behovet: varme lagt længe før behovet er delvist væk, når den skal bruges (rummets afkøling og naboerne
            # afgør hvor meget) – så portionen lægges, hvor den dækker mest af det, rummene mangler, pr. krone. Ved lige
            # meget gælder prisrækkefølgen
            lack0 = lack(view, tg)
            score: dict[int, float] = {}
            for j in cands:
                a = part(j)
                q[j] += a
                got = lack0 - lack(seen(sim_q()), tg)
                q[j] -= a
                budget[0] -= 1
                score[j] = a * hours[j].price / got if got > 1e-4 else float("inf")
            if min(score.values()) < float("inf"):
                cands.sort(key=lambda j: score[j])
        added = False
        # Et ventilationsrum med et lært krav (0.78.0): luften ved enheden er varmest, mens varmepumpen kører – så timen selv
        # prøves først. En portion, der ikke flytter noget for rummet i den time, lægges ikke – og heller ikke en, der varmer
        # rummet ved enheden yderligere i en time, hvor det allerede er på sit loft: dér stopper varmepumpen selv, så varmen
        # kan ikke gemmes til senere. Varme, der er der i forvejen, tæller, som den er
        by_air = r.name in via and (bool(r.via_lift) or r.via_jet > 0 or r.via_cap is not None)
        top_u = r.via_cap - r.via_jet if by_air and r.via_cap is not None else None
        if by_air and i_bad in cands and q[i_bad] == 0:
            cands = [i_bad, *(j for j in cands if j != i_bad)]
        for j in cands:
            a = part(j)
            q[j] += a
            sim2 = sim_q()
            if capped and new_over_cap(sim2, sim):
                q[j] -= a
                full.add(j)
                continue
            if by_air and (seen(sim2)[r.name][i_bad] <= view[r.name][i_bad] + 1e-9
                           or (top_u is not None and any(y >= top_u - 1e-9 and x > y + 1e-9
                                                         for x, y in zip(sim2[via[r.name]], sim[via[r.name]])))):
                q[j] -= a
                continue
            sim, added = sim2, True
            break
        if not added:
            skip.add((r.name, i_bad))

    # Hold i blokerede timer (balance og komfort): falder et rum under grænsen i en blokeret time, lægges det nødvendige i
    # timen selv – ellers i den nærmeste tilladte blokerede time før den
    # Nødtimer (0.91.0, ``PlanHour.emergency``): som i den vandbårne plan – kun til nødgulvet, billigste nødtimer først.
    held: set[int] = set()

    def may_hold(j: int) -> bool:
        return hours[j].blocked and (hours[j].emergency or bool(hold_hours and hours[j].ts in hold_hours))

    def hold_lim(r: PlanRoom, i: int) -> float:
        return emergency_floor(r.t_min, red_allowance) if hours[i].emergency else floor_at(r, i)

    if any(may_hold(i) for i in range(n)):
        dead: set[tuple[int, int]] = set()
        lost: set[int] = set()
        for _ in range(4 * n):
            view = seen(sim)
            bad = min((i for r in planned for i, t in enumerate(view[r.name])
                       if may_hold(i) and i not in lost and t < hold_lim(r, i) - 0.05), default=None)
            if bad is None:
                break
            j = hold_pick(hours, bad, [k for k in range(bad + 1) if may_hold(k) and q[k] < top[k] - 1e-9 and (bad, k) not in dead])
            if j is None:
                if not hours[bad].emergency:
                    break
                lost.add(bad)
                continue
            a = part(j)
            q[j] += a
            sim2 = sim_q()
            if capped and new_over_cap(sim2, sim):
                q[j] -= a
                if not hours[bad].emergency:
                    break
                dead.add((bad, j))
                continue
            sim = sim2
            held.add(j)
    plan.rooms = sim  # rummenes egne forudsigelser, som de er
    plan.lacking = {j for j in range(n) if lacks(sim, j)}
    view = seen(sim)  # … og som varmepumpen ser dem: det er dem, den står til ansvar for
    lab = label or (lambda ts: f"om {(ts - hours[0].ts) // 3600} t")
    back: dict[str, int] = {}
    left: list[str] = []  # ventilationens rum, der forudsiges under gulvet i en fri time, mens der er varmt nok ved enheden
    at_cap: list[PlanRoom] = []  # … og dem, hvor luften ved enheden ikke kan blive varm nok (den er på sit loft)
    for r in planned:
        s, own = view[r.name], sim[r.name]
        rec = recovering(r, s)
        if rec and r.name not in via:
            j = min(rec)
            while j + 1 in rec:
                j += 1
            back[r.name] = j + 1  # første time, rummet er oppe igen efter den første blokering
        if r.name in via and (low_j := [j for j in range(n) if not hours[j].blocked and own[j] < floor_at(r, j) - 0.05 <= s[j]]):
            # kræver rummet varmere luft ved enheden, end den kan blive? Så er det loftet dér, der sætter grænsen
            if r.via_cap is not None and any(floor_at(r, j) + via_lift_at(r, j) > r.via_cap + 1e-9 for j in low_j):
                at_cap.append(r)
            else:
                left.append(r.name)
        rest = [j for j in range(n) if j not in rec]
        if not rest:
            continue
        k = min(rest, key=lambda j: s[j] - floor_at(r, j))
        if s[k] < floor_at(r, k) - 0.05:  # under følernes 0,1 °C er ikke et problem (»17,5 er under 17,5«)
            al = allowance(economy, red_allowance, hours[k].blocked)
            plan.warnings.append(f"{r.name}: {own[k]:.1f} °C {lab(hours[k].ts)} er under "
                                 + (f"grænsen {floor_at(r, k):.1f} °C (gulvet {r.t_min:.1f} må gå {al:.1f} under)" if al
                                    else f"gulvet ({r.t_min:.1f})")
                                 + (f", og der er ikke varmt nok ved enheden ({r.via}) til at forsyne det" if r.name in via else ""))
            first = next((j for j in rest if s[j] < floor_at(r, j)), k)
            # (et ventilationsrum: temperaturen er rummets egen; »under« er det, varmepumpen mangler – luften ved enheden)
            plan.problems.append({"rum": r.name, "ts": hours[k].ts, "temp": round(own[k], 1), "grænse": round(floor_at(r, k), 1),
                                  "under": round(floor_at(r, k) - s[k], 2), "fra_ts": hours[first].ts, "blokeret": bool(hours[k].blocked)})
    notes: list[str] = []
    for r in capped:
        if r.t_now > r.t_max:
            notes.append(f"{r.name} er over loftet ({r.t_now:.1f} mod {r.t_max:.1f} °C) – varmer ikke, før det er faldet")
    both = lambda nm: nm[0] if len(nm) == 1 else ", ".join(nm[:-1]) + " og " + nm[-1]  # noqa: E731
    if back:
        notes.append(f"efter blokeringen er {both(sorted(back))} på gulvet igen {lab(hours[max(back.values())].ts + 3600)}")
    if left:
        # (uden tankestreg: kortet deler begrundelsen i punkter ved dem)
        notes.append(f"{both(sorted(left))} forudsiges under gulvet, men der er varmt nok ved enheden: ventilationens opgave")
    if at_cap:
        # det højeste krav blandt rummene – og det, luften ved enheden højst kan blive (uden tankestreg, se ovenfor)
        req = max(r.t_min + max(r.via_lift or [VENT_LIFT]) for r in at_cap)
        cap_t = min(r.via_cap for r in at_cap if r.via_cap is not None)
        notes.append(f"{both(sorted(r.name for r in at_cap))} forudsiges under gulvet: kræver op til {req:.1f} °C ved enheden, "
                     f"men luften dér kan højst blive {cap_t:.1f} °C (højeste setpunkt)")
    sp =(min(r.t_max for r in capped) - 0.5) if capped else None
    pq, plan.preload, pre_txt = _preload_window(hours, q, lab, red_spans)
    for i, h in enumerate(hours):
        e = round(q[i], 2)
        setpoint = None
        if e > 0:
            setpoint = sp if sp is not None else round(2 * (max((need(r, i) for r in planned), default=21.0) + 1.0)) / 2
        plan.hours.append({"ts": h.ts, "heat_kw": e, "el_kw": e, "flow": None, "setpoint": setpoint,
                           "price": round(h.price, 3), "t_out": round(h.t_out, 1), "blocked": h.blocked, "cop": None, **({"est": True} if h.est else {}),
                           **({"dyr": True} if is_dear(i) else {}),
                           "cost": round(e * h.price, 2), "preload": round(pq[i], 2), "hold": i in held,
                           **({"nød": True} if i in held and h.emergency else {}), **_wind_out(h),
                           **({"ude_faktor": round(fo[i], 2)} if og else {})})
        plan.el_kwh += e
        plan.cost_kr += e * h.price
    plan.el_kwh = round(plan.el_kwh, 1)
    plan.heat_kwh = plan.el_kwh  # luft-luft: varmen måles ikke – tallene er el
    plan.cost_kr = round(plan.cost_kr, 1)
    on = sum(1 for x in plan.hours if x["heat_kw"] > 0)
    if pre_txt:
        notes.insert(0, pre_txt)
    if held:
        notes.append(hold_note(hours, held, red_allowance, red_allowance))
    plan.reason = (f"{on} timer, {plan.el_kwh} kWh el for ca. {plan.cost_kr} kr" + "".join(" – " + x for x in notes)
                   + (" – " + "; ".join(plan.warnings) if plan.warnings else ""))
    return plan


def _hours_dump(hours: list[PlanHour]) -> list[dict[str, Any]]:
    t0 = hours[0].ts if hours else 0
    return [{"h": (h.ts - t0) // 3600, "price": h.price, "t_out": h.t_out, "blocked": h.blocked,
             **({"free": h.free, "free_end": h.free_end} if h.free < 1 else {}), **({"left": h.left} if h.left < 1 else {}),
             **({"loss": h.loss} if h.loss != 1 else {}), **({"wind": h.wind} if h.wind is not None else {}),
             **({"sun": h.sun} if h.sun is not None else {}), **({"sun_kw": h.sun_kw} if h.sun_kw else {}),
             **({"zone": h.zone} if h.zone else {}), **({"est": True} if h.est else {}),
             **({"emergency": True} if h.emergency else {})} for h in hours]


def _hours_load(rows: list[dict[str, Any]]) -> list[PlanHour]:
    return [PlanHour(ts=int(x["h"]) * 3600, price=x["price"], t_out=x["t_out"], blocked=bool(x["blocked"]),
                     free=float(x.get("free", 1.0)), free_end=bool(x.get("free_end", False)), left=float(x.get("left", 1.0)),
                     loss=float(x.get("loss", 1.0)), wind=x.get("wind"), sun=x.get("sun"),
                     sun_kw=float(x.get("sun_kw", 0.0)), zone=str(x.get("zone", "")),
                     emergency=bool(x.get("emergency", False))) for x in rows]


def _rooms_dump(rooms: list[PlanRoom]) -> list[dict[str, Any]]:
    """Rummene uden navne: rum_1, rum_2 … Naboer, der er rum i samme plan, peger på dem; andre hedder nabo_1, nabo_2 …
    (navnet bruges kun til at finde naboen i samme simulering, så planen er den samme)."""
    alias = {r.name: f"rum_{i + 1}" for i, r in enumerate(rooms)}
    other: dict[str, str] = {}

    def nb(x: tuple[Any, ...]) -> list[Any]:
        y = list(x)
        if len(y) > 2 and y[2] is not None:
            y[2] = alias.get(y[2]) or other.setdefault(y[2], f"nabo_{len(other) + 1}")
        return y

    return [{**asdict(r), "name": alias[r.name], "via": alias.get(r.via) if r.via else None,
             "neighbours": [nb(x) for x in r.neighbours]} for r in rooms]


def _rooms_load(rows: list[dict[str, Any]]) -> list[PlanRoom]:
    return [PlanRoom(**{**r, "neighbours": [tuple(n) for n in r.get("neighbours") or []]}) for r in rows]


def _kw_dump(kw: dict[str, Any], t0: int) -> dict[str, Any]:
    spans = kw.get("red_spans")
    return {**{k: v for k, v in kw.items() if k not in ("label", "red_spans", "hold_hours")},
            "red_spans": [[a - t0, b - t0] for a, b in spans] if spans else None,
            **({"hold_hours": sorted(x - t0 for x in kw["hold_hours"])} if kw.get("hold_hours") else {})}


def plan_input_dump(hours: list[PlanHour], model: SourceModel, rooms: list[PlanRoom], target: float, **kw: Any) -> dict[str, Any]:
    """Planens input som JSON uden personlige oplysninger: timerne som »timer fra nu«, rummene som rum_1, rum_2 …
    Bruges i diagnostikken, så en plan kan genkøres uden for huset (``plan_from_dump``, tools/replay_plan.py)."""
    return {"hours": _hours_dump(hours), "model": asdict(model), "rooms": _rooms_dump(rooms), "target": target,
            "kw": _kw_dump(kw, hours[0].ts if hours else 0)}


def air_plan_input_dump(hours: list[PlanHour], rooms: list[PlanRoom], e_min: float, e_max: float, **kw: Any) -> dict[str, Any]:
    """Luft-luft-planens input som JSON uden personlige oplysninger (0.71.0) – genkøres med ``air_plan_from_dump``."""
    return {"hours": _hours_dump(hours), "rooms": _rooms_dump(rooms), "e_min": e_min, "e_max": e_max,
            "kw": _kw_dump(kw, hours[0].ts if hours else 0)}


def air_plan_from_dump(d: dict[str, Any], **override: Any) -> Plan:
    """Genkør en luft-luft-plan fra ``air_plan_input_dump`` (tiderne starter ved 0). ``override`` erstatter enkelte argumenter."""
    kw = dict(d.get("kw") or {})
    spans = kw.pop("red_spans", None)
    kw["red_spans"] = [(a, b) for a, b in spans] if spans else None
    if kw.get("hold_hours"):
        kw["hold_hours"] = set(kw["hold_hours"])
    for k in ("eff_curve", "e_band"):
        if kw.get(k):
            kw[k] = [tuple(x) for x in kw[k]]
    e_min, e_max = (float(override.pop(k, d[k])) for k in ("e_min", "e_max"))
    kw.update(override)
    return make_air_plan(_hours_load(d["hours"]), _rooms_load(d["rooms"]), e_min, e_max, **kw)


def plan_from_dump(d: dict[str, Any], **override: Any) -> Plan:
    """Genkør en plan fra ``plan_input_dump`` (tiderne starter ved 0). ``override`` erstatter enkelte argumenter,
    fx ``flow_margin`` eller ``flow_raise_max`` – til at afprøve en ændring mod en rigtig situation."""
    model = SourceModel(**{**d["model"], "cop": tuple(d["model"]["cop"]),
                           "cop_curve": tuple((float(x), float(v)) for x, v in d["model"].get("cop_curve") or ()),
                           "floor": tuple(d["model"]["floor"]) if d["model"].get("floor") else None})
    kw = dict(d.get("kw") or {})
    spans = kw.pop("red_spans", None)
    kw["red_spans"] = [(a, b) for a, b in spans] if spans else None
    max_pause = int(kw.pop("max_pause", 0) or 0)
    kw.update(override)
    return make_plan(_hours_load(d["hours"]), model, _rooms_load(d["rooms"]), d["target"], max_pause, **kw)

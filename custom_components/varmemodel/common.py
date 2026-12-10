"""Fælles for koordinatoren og dens dele (0.48.0): kildens tilstand, små hjælpere og konstanter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import ceil
import re
import time
from typing import Any

from homeassistant.util import dt as dt_util

from .calibration import Hour
from .const import (
    DF_VALVE_S,
    DHW_SHIFT_S,
    GUARD_DAY_S,
    PARTIAL_FREE_MIN,
    RESTART_S,
    START_K_DECAY,
    START_K_MAX,
    START_PHASE_S,
    SUN_NOTE_KWH,
    VARSEL_PCT,
    WIND_NOTE_MIN,
)

STORE_VERSION = 1
# Opsamlede felter der hører til en bestemt varmekilde (resten hører til huset)
# Rum- og udeføler: den sidst kendte værdi bruges i op til 30 min. (fx når en skytjeneste er kortvarigt nede).
# Derefter forudsiges rummet fra sidste måling med den målte tilførsel (udeføleren: vejrudsigten), og »Mangler data« slår til.
HOLD_S = 30 * 60
EST_MARGIN_MAX = 1.0  # forudsagte rum: usikkerheden vokser med rummets præcision pr. 6 timer uden måling, højst 1 °C
STARTUP_GRACE_S = 10 * 60  # ingen »Mangler data« de første 10 min. efter start (forudsigelsen bruges dog)
START_INPUT_WAIT_S = 120  # efter start: så længe ventes der på pris- og blokeringsentiteterne, før der planlægges uden dem
ONOFF_VERIFY_S = 180  # så længe efter en tænd/sluk tjekkes det, at varmepumpen står som ønsket (ellers den anden entitet)
ONOFF_RETRY_S = 60  # ingen tænd/sluk-entitet svarer under en blokering: prøv igen efter så længe
PLAN_FAIL_MSG_S = 15 * 60  # planlægningen har fejlet så længe: én besked
SOURCE_FIELDS = ("comp", "comp_n", "dhw", "dhw_n", "df", "df_n", "ut")


def _ts(v: Any) -> float:
    return v.timestamp() if isinstance(v, datetime) else float(v)


def _lvl(x: float) -> float:
    """Et trins niveau (°C i forhold til føleren ved enheden) med én decimal – og aldrig »-0.0« i trinnets navn."""
    return round(x, 1) + 0.0


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


@dataclass
class SourceState:
    """Alt der hører til én varmekilde."""

    sid: str
    name: str
    kind: str
    conf: dict[str, Any]
    legacy_ids: bool = False
    collected: dict[str, dict[str, float]] = field(default_factory=dict)
    accepted: dict[str, dict[str, Any]] = field(default_factory=dict)
    fits: dict[str, dict[str, Any]] = field(default_factory=dict)
    slots: dict[str, list[float]] = field(default_factory=dict)
    starts: dict[str, list[float]] = field(default_factory=dict)  # husets målte starter (``start_runs``, 0.75.0)
    daily: dict[str, Any] = field(default_factory=dict)
    today: dict[str, Any] = field(default_factory=dict)  # dagens COP, regnes hver time
    health: dict[str, Any] = field(default_factory=dict)  # dagens driftstal (starter, korte kørsler, afrimninger …)
    ice: dict[str, Any] = field(default_factory=dict)  # isvagten: de seneste cyklussers ydelse mod husets egne tidligere
    last_hours: list[Hour] = field(default_factory=list)
    heat_days: dict[str, dict[str, Any]] = field(default_factory=dict)  # varmemålingens tjek dag for dag (0.62.0, ``heat_days``)
    el_backup: dict[str, Any] = field(default_factory=dict)  # faktor og timer for den supplerende elmåler
    heat_unit: Any = None  # nattens bud på rørfølernes varme ÷ varmemålerens (``Fit``, 0.71.0) – None uden rørfølere

    def eid(self, key: str) -> str | None:
        return self.conf.get(key) or None

    def as_store(self) -> dict[str, Any]:
        return {"collected": self.collected, "accepted": self.accepted, "fits": self.fits, "slots": self.slots, "starts": self.starts,
                "daily": self.daily,
                "today": {"t": round(time.time()), "v": self.today, "h": self.health, "i": self.ice}}

    def load(self, d: dict[str, Any]) -> None:
        self.collected = d.get("collected", {})
        self.accepted = d.get("accepted", {})
        self.fits = d.get("fits", {})
        self.slots = d.get("slots", {})
        self.starts = d.get("starts", {})
        self.daily = d.get("daily", {})
        # Dagens tal vises straks efter en genstart eller genindlæsning (regnes ellers først efter halvandet minut)
        td = d.get("today") or {}
        if (td.get("v") or td.get("h")) and dt_util.as_local(dt_util.utc_from_timestamp(float(td.get("t") or 0))).date() == dt_util.now().date():
            self.today = td.get("v") or {}
            self.health = td.get("h") or {}
            self.ice = td.get("i") or {}
        # 0.7.0: timemodellen for COP er fjernet; 0.8.0: LG's varmekurve er erstattet af det lærte fremløb
        for k in ("cop", "curve"):
            self.accepted.pop(k, None)
            self.fits.pop(k, None)


def _clock_hm(ts: float) -> str:
    """Lokalt klokkeslæt med minutter, fx '13:47'."""
    return dt_util.as_local(dt_util.utc_from_timestamp(ts)).strftime("%H:%M")


def _clock(ts: int) -> str:
    """Lokal klokkeslæt til planens advarsler, fx 'kl. 23'."""
    d = dt_util.as_local(dt_util.utc_from_timestamp(ts))
    days = (d.date() - dt_util.now().date()).days
    return {0: "", 1: "i morgen ", 2: "i overmorgen "}.get(days, d.strftime("%d/%m ")) + d.strftime("kl. %H") + (d.strftime(":%M") if d.minute else "")


def wind_note(hours: list[dict[str, Any]]) -> str:
    """Planens begrundelse om vinden: den time, hvor vinden flytter varmetabet mest (mindst WIND_NOTE_MIN) – ellers intet."""
    lw = [x for x in hours if "loss" in x]
    if not lw:
        return ""
    mx = max(lw, key=lambda x: x["loss"])
    mn = min(lw, key=lambda x: x["loss"])
    if mx["loss"] - 1 >= WIND_NOTE_MIN:
        return (f" – vind: op til +{round((mx['loss'] - 1) * 100)} % varmetab {_clock(mx['ts'])} ({mx.get('wind', 0):.0f} m/s, "
                "planen regner med det)")
    if 1 - mn["loss"] >= WIND_NOTE_MIN:
        return f" – stille vejr: ned til −{round((1 - mn['loss']) * 100)} % varmetab (planen regner med det)"
    return ""


def sun_note(hours: list[dict[str, Any]]) -> str:
    """Planens begrundelse om solen: husets gratis varme fra solen i planens timer i forhold til normalen (mindst SUN_NOTE_KWH)."""
    tot = sum(x.get("sun_kw") or 0.0 for x in hours)
    if tot >= SUN_NOTE_KWH:
        return f" – sol: ca. {tot:.1f} kWh varme mere fra solen end normalt (planen regner med det)"
    if tot <= -SUN_NOTE_KWH:
        return f" – overskyet: ca. {-tot:.1f} kWh varme mindre fra solen end normalt (planen regner med det)"
    return ""


def quarter_starts(items: list[Any], parse: Callable[[str], datetime | None]) -> set[int]:
    """Kvarterernes start (unix-sekunder, rundet ned til kvarteret) fra en liste af starttider."""
    out: set[int] = set()
    for x in items:
        d = parse(str(x))
        if d is not None:
            out.add(int(d.timestamp() // 900 * 900))
    return out


def partial_hour(k: int, red_q: set[int]) -> tuple[float, bool] | None:
    """Delvist fri time: de blokerede kvarterer i timen ``k`` ligger samlet i den ene ende, og mindst PARTIAL_FREE_MIN
    kvarterer er frie. Giver (fri del af timen, den frie del ligger sidst) – rødt fra 06:30 → (0.5, False), rødt til 21:30 →
    (0.5, True). None for hele timer, og når de frie kvarterer er for få eller ligger delt."""
    b = [k + j * 900 in red_q for j in range(4)]
    nfree = b.count(False)
    if nfree < PARTIAL_FREE_MIN or nfree == 4:
        return None
    if not any(b[:nfree]):
        return nfree / 4, False
    if not any(b[4 - nfree:]):
        return nfree / 4, True
    return None


def spans_from_quarters(quarters: set[int]) -> list[tuple[int, int]]:
    """Sammenhængende perioder [(fra, til)] af kvarterer, fx {06:30, 06:45, 07:00} → [(06:30, 07:15)]."""
    out: list[tuple[int, int]] = []
    for q in sorted(quarters):
        if out and out[-1][1] == q:
            out[-1] = (out[-1][0], q + 900)
        else:
            out.append((q, q + 900))
    return out


def after_red(ts: float, spans: list[tuple[int, int]]) -> float:
    """Første tidspunkt fra ``ts``, der ikke ligger i en rød periode (perioderne er sorterede og slået sammen)."""
    for a, b in spans:
        if a <= ts < b:
            ts = b
    return ts


def emergency_hours(blocked: set[int], after_h: float) -> set[int]:
    """Nødtimerne (0.91.0): de blokerede timer (timens start, unix-sekunder), der ligger efter ``after_h`` timer i en
    sammenhængende blokering. De første ``after_h`` timer fravælger huset varmen på grund af prisen; derefter må der
    varmes, lige nok til nødgulvet. 0 = aldrig (ingen nødvarme)."""
    out: set[int] = set()
    run, prev = 0, None
    for ts in sorted(blocked):
        run = run + 1 if prev is not None and ts - prev == 3600 else 1
        prev = ts
        if after_h > 0 and run > after_h:
            out.add(ts)
    return out


def over_cap_quarters(qprices: dict[int, float], cap: float) -> set[int]:
    """Kvarterer (start i unix-sekunder), hvor prisen ligger over prisloftet – strengt over, som brugerens egen regel."""
    return {int(q) // 900 * 900 for q, p in qprices.items() if p is not None and p > cap}


def quarter_counts(quarters: set[int]) -> dict[int, int]:
    """Antal kvarterer pr. time (timens start i unix-sekunder)."""
    cnt: dict[int, int] = {}
    for q in quarters:
        k = int(q // 3600 * 3600)
        cnt[k] = cnt.get(k, 0) + 1
    return cnt


def quarter_block_counts(items: list[Any], parse: Callable[[str], datetime | None]) -> dict[int, int]:
    """Antal blokerede kvarterer pr. time (timens start i unix-sekunder) fra en liste af kvarterernes starttider."""
    cnt: dict[int, int] = {}
    for x in items:
        d = parse(str(x))
        if d is not None:
            k = int(d.timestamp() // 3600 * 3600)
            cnt[k] = cnt.get(k, 0) + 1
    return cnt


def comp_stops(rows: dict[str, list[tuple[float, str]]], comp: str, dhw: str | None, df: str | None, since: float,
               ret: str | None = None, starts: list[float] | None = None) -> list[dict[str, Any]]:
    """Kompressorstop (tændt → slukket) fra ``since``. Pr. stop: tidspunkt ``t``; ``run`` = sekunder siden opstarten
    begyndte (kompressorstart eller afrimningens slut, det seneste – efter en afrimning kører varmepumpen opstart igen;
    None når starten ligger før data); ``ret0`` = returen ved den start (None uden data); ``df`` = »efter«, når stoppet kom
    inden for 10 min. efter en afrimning.

    Tæller ikke: 4-vejsventilens skift (1 min. før til 5 min. efter en afrimnings start og DF_VALVE_S efter dens slut), stop
    under afrimning eller varmt vand, 3 min. efter varmt vand og skiftet til varmt vand (stoppet kommer først: kompressoren
    står nogle minutter, og varmt vand melder tændt op til DHW_SHIFT_S efter – 25/11: stoppet kl. 02:02:04, varmt vand
    02:02:08, og otte minutter efter en afrimning blev det til en »kort kørsel«, der lærte et for højt startløft).

    ``rows`` er historikken pr. entitet [(tid, tilstand)] – gerne fra 30 min. før ``since``. Første række pr. entitet er
    tilstanden ved forespørgslens start (tidsstemplet = start) og er intet skift: før 0.17.3 blev en sådan »slukket« på
    afrimningen læst som »afrimningen sluttede lige« og skjulte stop i vinduets første 10 min. Utilgængelig/ukendt springes
    over (et Modbus-udfald er hverken stop eller afrimning).

    ``starts`` (en liste) fyldes med de rigtige kompressorstarter fra ``since``: en genstart inden for RESTART_S efter et stop,
    der ikke tæller (ventilskift, afrimning, varmt vand), er samme kørsel og ikke en ny start."""
    ev: list[tuple[float, str, str | None, str]] = []
    for e in (comp, dhw, df):
        if not e:
            continue
        prev: str | None = None
        for t, v in sorted(rows.get(e) or [], key=lambda r: r[0]):
            if v in ("unavailable", "unknown") or v == prev:
                continue
            ev.append((t, e, prev, v))
            prev = v
    ev.sort(key=lambda r: r[0])
    df_on = [t for t, e, p, v in ev if e == df and p is not None and v == "on"]
    df_off = [t for t, e, p, v in ev if e == df and p == "on" and v == "off"]
    dhw_off = [t for t, e, p, v in ev if e == dhw and p == "on" and v == "off"]
    dhw_on = [t for t, e, p, v in ev if e == dhw and p is not None and v == "on"]
    rv = sorted((t, x) for t, v in (rows.get(ret) or [] if ret else []) if (x := _num(v)) is not None)
    st: dict[str, str] = {}
    on_t: float | None = None
    out: list[dict[str, Any]] = []
    last_real: bool | None = None  # det seneste stop talte (None: intet stop i data endnu)
    last_off = 0.0
    for t, e, p, v in ev:
        if e == comp and v == "on":
            # En genstart kort efter et stop, der ikke tæller, er samme kørsel (ventilskift, afrimning, varmt vand)
            if p is not None and starts is not None and t >= since and (last_real is not False or t - last_off > RESTART_S):
                starts.append(t)
            on_t = t if p is not None else None  # tændt allerede ved datastart: længden er ukendt
        elif e == comp and p == "on" and v == "off":
            last_real, last_off = False, t
            if st.get(dhw or "") != "on" and st.get(df or "") != "on":
                valve = any(-60 <= x - t <= 300 for x in df_on) or any(0 <= t - x <= DF_VALVE_S for x in df_off)
                shift = any(0 <= t - x <= 180 for x in dhw_off) or any(0 <= x - t <= DHW_SHIFT_S for x in dhw_on)
                if not valve and not shift:
                    last_real = True
                    if t >= since:
                        dfe = [x for x in df_off if x <= t]
                        t0 = max((x for x in (on_t, dfe[-1] if dfe else None) if x is not None), default=None)
                        r0 = [x for tt, x in rv if tt <= t0] if t0 is not None else []
                        out.append({"t": t, "run": (t - t0) if t0 is not None else None, "ret0": r0[-1] if r0 else None,
                                    "df": "efter" if dfe and t - dfe[-1] <= 600 else None})
            on_t = None
        st[e] = v
    return out


def day_health(rows: dict[str, list[tuple[float, str]]], comp: str, dhw: str | None, df: str | None, since: float,
               now: float) -> dict[str, Any]:
    """Dagens driftstal fra historikken (fra ``since``): kompressorstarter (uden genstarten efter et ventilskift, en afrimning
    eller varmt vand), stop og korte kørsler (stop inden for START_PHASE_S efter en start eller afrimning – uden ventilskift,
    afrimning og varmt vand, se ``comp_stops``),
    afrimninger, varmt vand-kørsler og kompressorens driftstid. Første række pr. entitet er tilstanden ved datastart og
    er intet skift; utilgængelig/ukendt springes over."""
    def real(e: str | None) -> list[tuple[float, str | None, str]]:
        out, prev = [], None
        for t, v in sorted(rows.get(e) or [] if e else [], key=lambda r: r[0]):
            if v in ("unavailable", "unknown") or v == prev:
                continue
            out.append((t, prev, v))
            prev = v
        return out

    def turned_on(e: str | None) -> int | None:
        return sum(1 for t, p, v in real(e) if p is not None and v == "on" and t >= since) if e else None

    on_s, t_on = 0.0, None
    for t, _p, v in real(comp):
        if v == "on":
            t_on = max(t, since)
        elif t_on is not None:
            on_s += max(0.0, t - t_on) if t > since else 0.0
            t_on = None
    if t_on is not None:
        on_s += max(0.0, now - t_on)
    starts: list[float] = []
    stops = comp_stops(rows, comp, dhw, df, since, starts=starts)
    return {"starter": len(starts), "stop": len(stops),
            "korte_kørsler": sum(1 for x in stops if x["run"] is not None and x["run"] <= START_PHASE_S),
            "afrimninger": turned_on(df), "varmt_vand": turned_on(dhw), "drift_min": round(on_s / 60)}


def learn_start_k(k: float, short: list[dict[str, Any]], k_min: float, k_max: float = START_K_MAX) -> float:
    """Startløftet over returen, som opstarten kræver: en kort kørsel ved målet ``mål`` med returen ``ret0`` ved starten
    viser, at løftet skal være over mål − ret0 – lær mål − ret0 + 1 K (målets trin). Aldrig under ``k_min`` eller over
    ``k_max``; et løft, der allerede er højere, beholdes."""
    for x in short:
        if x.get("mål") is not None and x.get("ret0") is not None:
            k = max(k, x["mål"] - x["ret0"] + 1.0)
    return round(min(max(k, k_min), k_max), 2)


def flow_cap_note(hours: list[dict[str, Any]], warnings: list[str], p_max: float) -> str:
    """Tillæg til planens begrundelse, når behovet ikke kan dækkes i de frie timer, og det er planens fremløb (loftet eller
    søgningens mål) – ikke varmepumpen – der holder effekten nede: så bestemmer fremløbet, hvor meget varme de frie timer
    kan give, og kun en hævning efter »Prioritet« giver mere."""
    kw = [x["heat_kw"] / (x.get("free") or 1.0) for x in hours if x.get("heat_kw")]
    if "behovet kan ikke dækkes i de frie timer" not in warnings or not kw or max(kw) >= p_max - 0.3:
        return ""
    fl = max((x["flow"] for x in hours if x.get("heat_kw") and x.get("flow") is not None), default=None)
    return (f" – {'med planens fremløb' if fl is None else f'ved {fl:.0f} °C fremløb'} tager gulvet højst {max(kw):.1f} kW pr. time "
            f"(varmepumpen kan {p_max:.1f} kW)")


def start_k_from_log(log: list[Any], t: float, decayed: bool, k_default: float) -> float | None:
    """Startløftet, der gjaldt ved den seneste start før tidspunktet ``t``, læst af søgningens log (rækker [tid, mål,
    plan, tekst]): startlinjen nævner løftet, når det er over standarden. ``decayed``: starten er siden kommet igennem
    opstarten, så løftet er sænket én gang. None uden en startlinje."""
    for row in reversed(log):
        if isinstance(row, (list, tuple)) and len(row) >= 4 and (_num(row[0]) or 0) <= t and str(row[3]).startswith("start:"):
            m = re.search(r"opstartsløft retur \+ (\d+(?:[.,]\d+)?)", str(row[3]))
            k = float(m.group(1).replace(",", ".")) if m else k_default
            return round(max(k_default, k - START_K_DECAY), 2) if decayed and k > k_default else k
    return None


def start_flow(ret: float | None, k: float, k_default: float, floor: float) -> float | None:
    """Fremløbsmålet ved start: retur + startløftet, mindst ``floor``. Med et lært løft (over standarden) rundes op –
    opstarten har vist, at en halv grad for lidt får kompressoren til at stoppe; standarden rundes som før."""
    if ret is None:
        return None
    v = ret + k
    return float(max(ceil(v - 1e-9) if k > k_default else round(v), floor))


def usual_margin(daily_mins: list[float], floor: float | None, pct: float = VARSEL_PCT, min_days: int = 5) -> float | None:
    """Rummets sædvanlige laveste margen over gulvet: ``pct``-fraktilen af døgnenes laveste temperatur minus gulvet (en
    almindelig dårlig dag). None uden gulv eller med for få døgn."""
    if floor is None or len(daily_mins) < min_days:
        return None
    vals = sorted(v - floor for v in daily_mins)
    return round(vals[min(len(vals) - 1, int(len(vals) * pct))], 2)


def _next_replan(ts: float, minutes: tuple[int, ...] = (2, 17, 32, 47)) -> float:
    """Første planlægning (minut 2, 17, 32 eller 47) på eller efter ``ts``."""
    d = dt_util.as_local(dt_util.utc_from_timestamp(ts)).replace(second=0, microsecond=0)
    for h in (0, 1, 2):
        for m in minutes:
            c = d.replace(minute=m) + timedelta(hours=h)
            if c.timestamp() >= ts:
                return c.timestamp()
    return ts


def _k_txt(k: float) -> str:
    """Startløftet som tekst: hele grader uden decimal, ellers én decimal (dansk komma sættes af _dk_txt)."""
    return f"{k:.0f}" if abs(k - round(k)) < 0.05 else f"{k:.1f}"


def _day_base(prev: dict[str, Any] | None, now: float) -> tuple[float | None, dict[str, Any] | None]:
    """Værnets udgangspunkt (0.45.0): tallet ved døgnets første kalibrering – ikke ved den forrige.

    Værnet på ±10 % gjaldt pr. kalibrering. Med flere kalibreringer samme døgn (én efter hver opdatering: 13 den 29/11-2026)
    kunne et tal flytte sig langt mere end 10 % på en dag. Nu måles alle kalibreringer inden for GUARD_DAY_S mod det samme
    udgangspunkt (``anchor``); først derefter flytter udgangspunktet med. Giver (udgangspunkt, anker at gemme)."""
    if not prev:
        return None, None
    a = prev.get("anchor")
    if a and a.get("v") is not None and now - float(a.get("t") or 0.0) < GUARD_DAY_S:
        return float(a["v"]), a
    v = prev.get("value")
    return v, ({"v": v, "t": round(now)} if v is not None else None)


def _dk_txt(t: str) -> str:
    """Tal i dansk skrivemåde i en tekst: decimalkomma og minus (−), fx »+0.2 og -0.08« → »+0,2 og −0,08«; −0,0 → ±0,0."""
    t = re.sub(r"(?<=\d)\.(?=\d)", ",", t)
    t = re.sub(r"(?<![\w])-(?=\d)", "−", t)
    return re.sub(r"[−+]0,0(?![\d])", "±0,0", t)


def _band_txt(bk: str) -> str:
    """Ude-båndets nøgle som tekst, fx »−5…0 °C«."""
    try:
        lo = int(bk)
    except (TypeError, ValueError):
        return "ukendt ude"
    return f"{lo}…{lo + 5} °C".replace("-", "−")


def _ts_local_iso(ts: float) -> str:
    return dt_util.as_local(dt_util.utc_from_timestamp(ts)).isoformat()


def _hhmm(iso: str | None) -> str:
    """Kort lokal tid til beskeder: »HH:MM« i dag, ellers »d/m HH:MM«."""
    d = dt_util.parse_datetime(iso) if iso else None
    if d is None:
        return "–"
    d = dt_util.as_local(d)
    return d.strftime("%H:%M") if d.date() == dt_util.now().date() else f"{d.day}/{d.month} {d:%H:%M}"

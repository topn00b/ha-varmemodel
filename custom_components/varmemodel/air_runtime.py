"""Luft-luft – en del af koordinatoren (0.48.0: delt op efter ansvar).

Luft-luft: stigen, ventilationen, skrivningen til klimaentiteten, planen og det lærte pr. trin.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from collections.abc import Sequence
import logging
import math
from statistics import median
import time
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import aggregate as agg, capacity, ledger

from .air_control import (
    AIR_WARMUP_S,
    FACT_DAYS,
    EFF_HOLD,
    LEARN_HOLD,
    POWERFUL,
    W_MIN_N,
    W_SETTLE,
    air_reach,
    band,
    best_ratio,
    block_too_close,
    build_ladder,
    choose_step,
    down_from,
    eff_lookup,
    eff_per_kwh,
    eff_update,
    efficient_step,
    fact_weights,
    fan_options,
    far_fan,
    is_night,
    jet_lift,
    jet_share,
    ladder_below,
    learn_w,
    locate,
    monotone,
    power_defrosts,
    preload_per_room,
    rest_at_top,
    room_gain,
    self_stops,
    split_label,
    spring_at,
    stat_mean_se,
    stat_per_hour,
    stat_update,
    steepest_up,
    stop_depth,
    target_step,
    top_of,
    up_from,
    useful_heat,
    useful_ladder,
    useful_target,
    vent_fit,
    vent_fit_ok,
    vent_helps,
    vent_now_recent,
    vent_speed_need,
    vent_speed_pick,
    vent_spring,
    vent_spring_parts,
    vent_state,
    w_count,
    w_key,
    w_own,
)
from .command import Command, step
from .common import SourceState, _clock, _clock_hm, _dk_txt, _lvl, _num, _ts, _ts_local_iso, wind_note
from .const import (
    AIR_ANCHOR_BELOW,
    AIR_ANCHOR_HYST,
    AIR_BOOST,
    AIR_CYC_BF_DAYS,
    AIR_CYC_HOURS,
    AIR_CYC_VERSION,
    AIR_ECONOMY,
    AIR_ECONOMY_HOUSE,
    AIR_ECONOMY_STEPS,
    AIR_EFF_AIRING_DROP,
    AIR_EFF_BACKFILL_DAYS,
    AIR_EFF_BF_VERSION,
    AIR_W_BF_VERSION,
    AIR_LADDER_SP_STEP,
    AIR_LADDER_VERSION,
    AIR_LIFT_AFTER,
    AIR_LIFT_MIN_RUN,
    AIR_CAP_DAYS,
    AIR_CAP_EVERY,
    AIR_MIN_OFF,
    AIR_PLAN_OFF,
    AIR_MIN_ON,
    AIR_PRIORITY,
    AIR_REF,
    AIR_REF_MAX,
    AIR_REF_MAX_OFF,
    AIR_REF_UNIT,
    AIR_PRE_BLOCK_MIN,
    AIR_REST_MIN_OFF,
    AIR_REST_MIN_ON,
    AIR_SOFT_MIN_RISE,
    AIR_SOFT_SHARE,
    AIR_SOFT_UP_EVERY,
    AIR_SPAN,
    AIR_SP_LOW,
    AIR_SP_TOP,
    AIR_START_MAP,
    AIR_STOP_GUARD,
    AIR_STOP_KEEP,
    AIR_STOP_MIN_DEPTH,
    AIR_SWITCH,
    AIR_TIMES,
    AIR_VENT_DAY,
    AIR_VENT_FIT_DAYS,
    AIR_VENT_FIT_EVERY,
    AIR_VENT_FIT_MIN_N,
    AIR_VENT_FIT_SE,
    AIR_VENT_FIT_SETTLE,
    AIR_VENT_FIT_WINDOW,
    AIR_VENT_FIT_WINDOW_MAX,
    AIR_VENT_HOLD,
    AIR_VENT_MIN_GAIN,
    AIR_VENT_NIGHT,
    AIR_VENT_NOW_MIN_DD,
    AIR_VENT_NOW_MIN_N,
    AIR_VENT_NOW_S,
    AIR_VENT_NOW_WINDOWS,
    AIR_VENT_RECOVER_H,
    AIR_VENT_RED,
    AIR_ROOMS,
    AIR_ROOMS_MAX,
    AIR_ROOMS_NONE,
    AIR_STOP_NEAR,
    AIR_VENT_ROOMS,
    AIR_VENT_SPEED,
    AIR_VENT_SPEED_HYST,
    AIR_VENT_SPEED_MAX,
    AIR_VENT_SPEED_NEED,
    AIR_VENT_SPRING_MIN,
    AIR_VENT_SPRING_DV,
    VENT_FC_HOURS,
    AIR_VENT_SPRING_S,
    AIR_VENT_SWITCH,
    CONF_ASSIST,
    CONF_ASSIST_SPEED,
    CONF_BOOST_HOURS,
    CONF_CLIMATE,
    CONF_COMFORT_OFFSET,
    CONF_DEAR_ALLOWANCE,
    CONF_DEFROST,
    CONF_ELECTRICITY,
    CONF_EL_POWER,
    CONF_MEASURES_CALENDAR,
    CONF_OUTDOOR,
    CONF_RED_ALLOWANCE,
    CONF_UNIT_TEMP,
    CONF_UNIT_TEMP_ATTR,
    DOMAIN,
    LEARN_IGNORE_WORDS,
    PRIORITY_DEFAULT,
    SOURCE_HYDRONIC,
    UNCHANGED,
    VENT_WORDS,
)
from .history import open_shares
from .planner import PRIORITIES, VENT_LIFT, PlanHour, PlanRoom, make_air_plan, seen_now, via_lift_at

_LOGGER = logging.getLogger(__name__)


class AirControl:
    """Luft-luft: stigen, ventilationen, skrivningen til klimaentiteten, planen og det lærte pr. trin."""

    def _air_defrost_sync(self, s: SourceState) -> dict[str, Any] | None:
        """Det seneste døgns afrimninger for en luft-luft-varmepumpe uden afrimningsføler, læst af el-effekten
        (``power_defrosts``). »Kører« er halvdelen af det laveste lærte trin; slukket-effekten er den laveste, der er set."""
        peid = s.conf.get(CONF_EL_POWER)
        a = self.air.get(s.sid) or {}
        end = dt_util.utcnow()
        res = history.get_significant_states(self.hass, end - timedelta(hours=24), end, [peid], include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        pts = [(z.last_updated.timestamp(), v) for z in res.get(peid, []) if (v := _num(z.state)) is not None]
        if len(pts) < 60:
            return None
        mins: dict[int, list[float]] = {}
        for ts, w in pts:
            mins.setdefault(int(ts // 60), []).append(w)
        off = min([sum(v) / len(v) for v in mins.values()] + ([float(a["p_off"])] if a.get("p_off") is not None else []))
        learned = [float(v) for v in ((a.get("wsp") or a.get("w")) or {}).values() if _num(v)]
        d = power_defrosts(pts, 0.5 * min(learned) if learned else 150.0, off)
        return {"p_off": round(off, 1),
                "defrost": {"n": len(d), "last": round(d[-1][1]) if d else None, "t": round(end.timestamp()),
                            "list": [[round(x), round(y), round(z)] for x, y, z in d[-48:]]}}

    def air_climate(self, s: SourceState) -> str | None:
        """Luft-luft-kildens klimaentitet: den valgte, ellers den på samme enhed som enhedens føler eller elmåler."""
        if s.kind == SOURCE_HYDRONIC:
            return None
        if eid := s.conf.get(CONF_CLIMATE):
            return eid
        reg = er.async_get(self.hass)
        for key in (CONF_UNIT_TEMP, CONF_ELECTRICITY):
            eid = s.conf.get(key)
            if not eid:
                continue
            if eid.startswith("climate."):
                return eid
            e = reg.async_get(eid)
            if e and e.device_id:
                for x in er.async_entries_for_device(reg, e.device_id):
                    if x.domain == "climate":
                        return x.entity_id
        return None

    def _vent_decide(self, s: SourceState, a: dict[str, Any], show: list[Any], pre: dict[str, float], blocked: bool, boost: bool,
                     night: bool, g: float | None, now: float, t_out: float | None = None) -> dict[str, Any]:
        """Skal ventilationen køre nu – og med hvilken hastighed? (se _air_step)."""
        sel = str(self.air_setting(s, AIR_VENT_ROOMS) or "")
        names = [x.strip() for x in sel.split("+") if x.strip()]
        # (0.78.0) et rum, kilden ikke skal varme for (»Varmer for«), betjenes stadig af ventilationen – efter sit rigtige gulv:
        # den flytter kun den varme, der allerede er ved enheden
        floors = self._air_floors(s)
        # (0.81.0: altid efter det rigtige gulv – også i en dyr time på økonomi, hvor planens grænse er lavere)
        rooms = [replace(r, t_min=floors[r.name]) if r.name in floors and (r.t_min <= -50 or a.get("dyr_dip")) else r
                 for r in show if r.name in names]
        rooms = [r for r in rooms if r.t_min > -50]
        maks = self.air_setting(s, AIR_VENT_NIGHT if night else AIR_VENT_DAY)
        running = bool(self.air_assist(s))
        red = bool(self.air_setting(s, AIR_VENT_RED))
        vs = a.setdefault("vent", {})
        res: dict[str, Any] = {"styrer": bool(self.air_setting(s, AIR_VENT_SWITCH)), "rum": names, "nat": night, "maks": maks,
                               "maks_dag": self.air_setting(s, AIR_VENT_DAY), "maks_nat": self.air_setting(s, AIR_VENT_NIGHT), "kører": running,
                               "rød": red, "valg": self.air_setting(s, AIR_VENT_SPEED),
                               # (0.78.3) rummene, som de står nu, til kortets tabel
                               "rum_nu": {r.name: {"t": round(r.t_now, 1), "gulv": r.t_min} for r in rooms}}
        if not rooms or g is None:
            res.update(til=False, grund="ingen rum eller føler ved enheden")
            return res
        # Kun de rum, ventilationen kan hjælpe, kalder på den (0.77.0): et rum, hvor den målt ikke varmer – eller hvor føleren
        # springer mere ned ved start, end ventilationen når at give – står ikke varmere af, at den kører
        rooms, nohelp = self._vent_helped(a, rooms, g, _num(maks))
        if nohelp:
            res["hjælper_ikke"] = nohelp
        if not rooms:
            why = "ventilationen hjælper ikke " + ", ".join(f"{n} ({w})" for n, w in nohelp.items())
            if running and now - float(vs.get("t", 0.0)) < AIR_VENT_HOLD and not blocked:
                res.update(til=True, grund=f"{why} – venter (skifter højst hvert {AIR_VENT_HOLD // 60}. minut)")
            else:
                res.update(til=False, grund=why)
            res.update(self._vent_speed(s, a, [], pre, g, t_out, _num(maks), running, boost))
            return res
        under = min(r.t_now - r.t_min - pre.get(r.name, 0.0) for r in rooms)
        forvarm = any(pre.get(r.name, 0.0) > 0 for r in rooms)
        coldest = min(r.t_now for r in rooms)
        need = under < 0 or (running and under < 0.3) or (forvarm and under < 0.5)
        warm = g >= coldest + (VENT_LIFT / 2 if running else VENT_LIFT)
        # Mens varmepumpen er blokeret (0.74.0 – brugeren 7/12-2026: »en nødvendighed at ventilationen kører mere«): ventilationen
        # må flytte den varme, der allerede er ved enheden, så længe luften dér er varmere end rummet. Kan slås fra (AIR_VENT_RED)
        want = need and warm and (not blocked or boost or red)
        if not need:
            why = f"rummene har varme nok (koldeste {under:+.1f} °C fra gulvet{' + forvarmning' if forvarm else ''})".replace("-", "−")
        elif not warm:
            why = (f"føleren ved enheden ({g:.1f} °C) er ikke varmere end det koldeste rum ({coldest:.1f} °C) + "
                   f"{VENT_LIFT / 2 if running else VENT_LIFT:.1f}")
        elif blocked and not (boost or red):
            why = "blokeret – slukket"
        else:
            why = f"et rum skal bruge varme ({under:+.1f} °C fra gulvet{' + forvarmning' if forvarm else ''})".replace("-", "−")
            if blocked and not boost:
                why += " – flytter varmen ved enheden, mens varmepumpen er blokeret"
        spd = self._vent_speed(s, a, rooms, pre, g, t_out, _num(maks), running, boost)
        # (0.95.0 – brugeren 13/12-2026: »kun køre, hvis den gør en forskel, og i princippet så lidt som muligt«)
        # Ventilationen skaber ingen varme, den flytter gangens. Uden varme til enheden (blokeret eller slukket) flytter den kun
        # det, rummet ved enheden kan undvære – det er selv under sit gulv, er der intet at flytte. Og den kører kun, når den
        # målt giver det rum, der skal bruge varme, mindst AIR_VENT_MIN_GAIN °C/t ved den valgte hastighed
        if want and not boost:
            st = self.hass.states.get(self.air_climate(s) or "")
            no_heat = blocked or (st is not None and st.state == "off")
            ref_name = self._air_ref(s)[1]
            rc = next((x for x in self.rooms_cfg if self.room_source(x) is s and (x["name"] or x["key"]) == ref_name), None)
            g_floor = self.room_floor(rc) if rc is not None else None
            fits = (a.get("vent_fit") or {}).get("rum") or {}
            v = _num(spd.get("hastighed"))
            gains = {r.name: max(0.0, float(fits[r.name]["k"])) * v * (g - r.t_now) for r in rooms
                     if v and r.name in fits and vent_state(fits[r.name], AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE) in ("sikker", "usikker")
                     and r.t_now - r.t_min - pre.get(r.name, 0.0) < 0.5}
            res["giver"] = {n: round(x, 3) for n, x in gains.items()} or None
            if no_heat and g_floor is not None and g < g_floor:
                want = False
                why = (f"ingen varme til enheden, og {ref_name} ({_dk_txt(f'{g:.1f}')} °C) er selv under sit gulv "
                       f"({_dk_txt(f'{g_floor:.1f}')} °C) – flytter ikke varme, der ikke er")
            # (efter behov er hastigheden allerede den laveste, der holder rummet – den gør netop forskellen)
            elif gains and spd.get("hastighed_efter") != "behov" \
                    and len(gains) == sum(1 for r in rooms if r.t_now - r.t_min - pre.get(r.name, 0.0) < 0.5) \
                    and max(gains.values()) < AIR_VENT_MIN_GAIN:
                want = False
                why = (f"gør ingen forskel: højst +{max(gains.values()):.2f} °C/t ved hastighed {v:.0f} "
                       f"(kører fra +{AIR_VENT_MIN_GAIN:.2f})").replace(".", ",")
        if want != running and not (blocked and not want) and now - float(vs.get("t", 0.0)) < AIR_VENT_HOLD:
            want, why = running, f"{why} – venter (skifter højst hvert {AIR_VENT_HOLD // 60}. minut)"
        res.update(til=want, grund=why, under=round(under, 2), **spd)
        return res

    @staticmethod
    def _vent_helped(a: dict[str, Any], rooms: list[Any], g: float, top: float | None) -> tuple[list[Any], dict[str, str]]:
        """De rum, ventilationen kan hjælpe (0.77.0) – og hvorfor ikke de øvrige (til status og kort). Et rum tæller ikke, når
        der er målinger nok, og ventilationen ikke har varmet det (``vent_state`` = »ingen«), eller når føleren sikkert
        springer mere ned ved start, end den højeste tilladte hastighed når at give på ``AIR_VENT_RECOVER_H`` (``vent_helps``).
        Et rum, hvor virkningen endnu læres, tæller med som før."""
        fits = (a.get("vent_fit") or {}).get("rum") or {}
        out: list[Any] = []
        why: dict[str, str] = {}
        for r in rooms:
            f = fits.get(r.name)
            state = vent_state(f, AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE)
            if state == "ingen":
                why[r.name] = "målt: ingen virkning"
            elif (f and state != "læres" and top is not None and (sp := spring_at(f, max(1.0, top), AIR_VENT_SPRING_MIN))[1]
                  and sp[0] < 0 and not vent_helps(f["k"], max(1.0, top), g - r.t_now, sp[0], AIR_VENT_RECOVER_H)):
                # (0.78.0) springet ved netop den højeste tilladte hastighed: tænd/sluk-delen + delen pr. hastighedstrin
                why[r.name] = (f"føleren falder {abs(sp[0]):.1f} °C, når ventilationen starter – mere, end den giver på "
                               f"{AIR_VENT_RECOVER_H:.0f} time").replace(".", ",")
            else:
                out.append(r)
        return out, why

    def vent_coupling(self, s: SourceState, name: str) -> tuple[str, float, float, list[float]] | None:
        """Et ventilationsrums kobling til luften ved enheden, som den er nu (0.77.0) – til rummets forudsigelse: (føleren ved
        enheden, rettelsen til rummodellens nabo-led – døren, som den har stået de seneste timer – og det, ventilationen
        lægger til med den hastighed, den kører med nu; begge pr. time pr. °C). None for andre rum, og før noget er lært.

        Fjerde led (0.78.1): det, ventilationen lægger til time for time fra denne time (``VENT_FC_HOURS`` timer) – nattens
        og dagens højeste hastighed er ikke den samme. Kører den på timens grænse nu, regnes den på grænsen i hver time;
        kører den lavere (efter behov), regnes hastigheden nu, dog aldrig over timens grænse. Står den, er det 0."""
        if not s.conf.get(CONF_ASSIST):
            return None
        names = {x.strip() for x in str(self.air_setting(s, AIR_VENT_ROOMS) or "").split("+") if x.strip()}
        f = (((self.air.get(s.sid) or {}).get("vent_fit") or {}).get("rum") or {}).get(name)
        ref = self._air_ref(s)[2]
        if name not in names or not f or not ref:
            return None
        v = 0.0
        if self.air_assist(s):
            sp = s.conf.get(CONF_ASSIST_SPEED)
            v = (self._state_num(sp) or 0.0) if sp else 1.0
        kf = max(0.0, float(f["k"])) if vent_state(f, AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE) in ("sikker", "usikker") else 0.0
        ns, ne = str(self.air_setting(s, "air_night_start")), str(self.air_setting(s, "air_night_end"))
        h0 = int(time.time() // 3600 * 3600)
        tops = []
        for j in range(VENT_FC_HOURS):
            lt = dt_util.as_local(dt_util.utc_from_timestamp(h0 + j * 3600))
            tops.append(_num(self.air_setting(s, AIR_VENT_NIGHT if is_night(lt.hour * 60 + lt.minute, ns, ne) else AIR_VENT_DAY)))
        at_top = v > 0 and tops[0] is not None and v >= tops[0] - 1e-9
        speeds = [0.0 if v <= 0 else v if tp is None else tp if at_top else min(v, tp) for tp in tops]
        return ref, float(f.get("l_brug", f["l"])), kf * v, [round(kf * x, 5) for x in speeds]

    def _vent_speed(self, s: SourceState, a: dict[str, Any], rooms: list[Any], pre: dict[str, float], g: float, t_out: float | None,
                    top: float | None, running: bool, boost: bool) -> dict[str, Any]:
        """Ventilationens hastighed (0.74.0): efter behov ud fra den lærte virkning – ellers den højeste tilladte (dag/nat).

        For hvert rum, der skal bruge varme (under gulvet + forvarmning, eller i båndet lige over, mens ventilationen kører):
        rummets eget tab nu (rummodellen: afkøling mod ude, gratis varme, andre naborum) plus det, det skal stige for at være
        oppe ved gulvet på ``AIR_VENT_RECOVER_H`` – delt med forskellen til luften ved enheden er den kobling, der skal til.
        Koblingen uden ventilation og det, hvert hastighedstrin lægger til, er lært af husets egne kvarterer (``vent_fit``).
        Det højeste behov blandt rummene bestemmer; aldrig over brugerens højeste hastighed. Er virkningen ikke lært sikkert
        for et af rummene, køres den højeste tilladte – som før. »holder_ved« er den hastighed, der netop holder hvert rum,
        hvor det er nu; »holder_gulvet_ved« den, der holder det på dets gulv med luften ved enheden, som den er nu (det tal,
        den højeste hastighed for dag og nat kan vælges efter)."""
        if top is None:
            return {}
        top_i = max(1, int(top))
        fits = (a.get("vent_fit") or {}).get("rum") or {}
        meta = {m["navn"]: m for m in self._air_rooms_meta(s)}
        ref_eid = self._air_ref(s)[2]
        cur = self._state_num(s.conf.get(CONF_ASSIST_SPEED) or "") if running else None
        holds: dict[str, float | None] = {}
        floors: dict[str, float | None] = {}
        air: dict[str, dict[str, float | None]] = {}
        tops = {key: x for key, e in (("dag", AIR_VENT_DAY), ("nat", AIR_VENT_NIGHT)) if (x := _num(self.air_setting(s, e))) is not None}
        needs: list[float] = []
        unknown = False
        for r in rooms:
            margin = r.t_now - r.t_min - pre.get(r.name, 0.0)
            drives = margin < (0.5 if pre.get(r.name, 0.0) > 0 else 0.3)
            f, m = fits.get(r.name), meta.get(r.name)
            # »læres«: virkningen kendes ikke – den højeste tilladte, som før. Ellers bruges tallet, som det er målt (0.77.0:
            # også når det endnu er usikkert)
            if t_out is None or m is None or f is None or vent_state(f, AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE) not in ("sikker", "usikker"):
                unknown = unknown or drives
                continue
            diff = g - r.t_now
            nbs = [(k, x) for k, e in m["nb"] if e != ref_eid and (x := self._state_num(e)) is not None]

            def loss_at(t: float, nbs: list[tuple[float, float]] = nbs, m: dict[str, Any] = m) -> float:
                """Rummets eget tab (°C/t) ved temperaturen t – uden luften ved enheden."""
                return m["cool"] * (t - t_out) - m["free"] - sum(k * (x - t) for k, x in nbs)

            # koblingen uden ventilation: rummodellens nabo-led rettet med døren, som den har stået de seneste timer (0.77.0)
            k0 = max(0.0, sum(k for k, e in m["nb"] if e == ref_eid) + f.get("l_brug", f["l"]))
            hold = vent_speed_need(loss_at(r.t_now), 0.0, diff, k0, f["k"])
            holds[r.name] = None if hold is None else round(max(hold, 0.0), 1)
            at_floor = vent_speed_need(loss_at(r.t_min), 0.0, g - r.t_min, k0, f["k"])
            floors[r.name] = None if at_floor is None else round(max(at_floor, 0.0), 1)
            # … og den luft ved enheden, der holder rummet på dets gulv ved den højeste tilladte hastighed om dagen og om
            # natten (0.77.1) – det tal, det højeste setpunkt og de to grænser kan vælges efter. Samme regnestykke som
            # hastigheden, løst for luften i stedet: rummets tab ved gulvet delt med koblingen ved den hastighed
            for key, tp in tops.items():
                cpl = k0 + max(f["k"], 0.0) * max(tp, 0.0)
                air.setdefault(r.name, {})[key] = None if cpl <= 0 else round(r.t_min + max(loss_at(r.t_min), 0.0) / cpl, 1)
            if drives and (x := vent_speed_need(loss_at(r.t_now), max(0.0, -margin) / AIR_VENT_RECOVER_H, diff, k0, f["k"])) is not None:
                needs.append(x)
        out: dict[str, Any] = {"holder_ved": holds or None, "holder_gulvet_ved": floors or None, "kræver_luft": air or None,
                               "luft_nu": round(g, 1)}
        if boost:
            out.update(hastighed=top_i, hastighed_efter="jeg fryser")
        elif self.air_setting(s, AIR_VENT_SPEED) == AIR_VENT_SPEED_MAX:
            out.update(hastighed=top_i, hastighed_efter="altid højeste")
        elif unknown or not needs:
            out.update(hastighed=top_i, hastighed_efter="højeste – virkningen er ikke lært endnu" if unknown else "højeste")
        else:
            out.update(hastighed=vent_speed_pick(max(needs), None if cur is None else int(cur), top_i, AIR_VENT_SPEED_HYST),
                       hastighed_efter="behov", behov=round(max(needs), 1))
        return out

    async def _vent_apply(self, s: SourceState, v: dict[str, Any]) -> None:
        """Ventilationen til/fra og dens hastighed (den valgte, ellers den højeste tilladte) – kun det, der ikke allerede står sådan."""
        mode_e, sp_e = s.conf.get(CONF_ASSIST), s.conf.get(CONF_ASSIST_SPEED)
        mst = self.hass.states.get(mode_e or "")
        if mst is None or mst.state in ("unknown", "unavailable"):
            return
        want = bool(v.get("til"))
        a = self.air.setdefault(s.sid, {}).setdefault("vent", {})
        dom = mode_e.split(".", 1)[0]
        spd = _num(v.get("hastighed"))
        spd = _num(v.get("maks")) if spd is None else spd
        if want and sp_e and spd is not None and _num((self.hass.states.get(sp_e) or mst).state) != spd:
            await self.hass.services.async_call(sp_e.split(".", 1)[0], "set_value", {"entity_id": sp_e, "value": spd}, blocking=True)
        if bool(self.air_assist(s)) == want:
            return
        if dom in ("select", "input_select"):
            opts = mst.attributes.get("options") or []
            pick = next((o for o in opts if o.lower() in (("on", "til") if want else ("off", "fra"))), None)
            if pick is None:
                return
            await self.hass.services.async_call(dom, "select_option", {"entity_id": mode_e, "option": pick}, blocking=True)
        else:
            await self.hass.services.async_call(dom if dom in ("fan", "switch", "input_boolean", "light") else "homeassistant",
                                                "turn_on" if want else "turn_off", {"entity_id": mode_e}, blocking=True)
        a["t"] = time.time()
        _LOGGER.info("%s: ventilation %s (%s)", s.name, "til" if want else "fra", v.get("grund"))

    def _vent_via(self, s: SourceState, names: list[str]) -> tuple[str, set[str]] | None:
        """Ventilationens rum (0.69.0): (rummet ved enheden, de rum ventilationen henter varmen til) – når Varmemodel styrer
        ventilationen, den svarer, og føleren ved enheden er et af kildens rum i planen (ellers kendes luften ved enheden ikke
        time for time). De rum får varmen gennem ventilationen: varmepumpen skal kun holde luften ved enheden varm nok til at
        forsyne dem (``PlanRoom.via``). Ellers None – så står varmepumpen selv for rummene, som før."""
        if not self.air_setting(s, AIR_VENT_SWITCH) or self.air_assist(s) is None:
            return None
        ref = self.air_setting(s, AIR_REF)
        if not ref or ref == AIR_REF_UNIT or ref not in names:
            return None
        sel = str(self.air_setting(s, AIR_VENT_ROOMS) or "")
        rooms = ({x.strip() for x in sel.split("+") if x.strip()} & set(names)) - {ref}
        return (str(ref), rooms) if rooms else None

    def _via_need(self, s: SourceState, a: dict[str, Any], show: list[PlanRoom], vv: tuple[str, set[str]],
                  hours: list[PlanHour]) -> dict[str, dict[str, Any]]:
        """Det, ventilationens rum kræver af luften ved enheden, time for time (0.78.0) – til ``PlanRoom.via_lift``/
        ``via_jet``/``via_cap``.

        Et rum, kilden skal varme for, holdes kun på sit gulv, når luften ved enheden er varm nok til, at ventilationen kan
        bære rummets tab: tabet ved gulvet (rummodellen, med timens udetemperatur) delt med koblingen – døren, som den har
        stået de seneste timer, plus det, ventilationen lægger til ved den højeste hastighed, den må køre med i timen (dag/nat).
        Det er samme regnestykke som kortets »Kræver ved enheden«. Aldrig under ``VENT_LIFT`` (ventilationen starter først,
        når luften er så meget varmere end rummet). ``via_cap`` er det, luften ved enheden kan blive: stigens højeste
        setpunkt plus dybden, hvor varmepumpen stopper selv – kræver rummet mere, kan varmepumpen ikke gøre mere for det
        (planen og stigen stopper dér, og planen siger det). Hjælper ventilationen målt ikke rummet, regnes kun døren. Er
        virkningen ikke lært, gælder det faste tal, som før."""
        ref_name, names = vv
        ref_eid = self._air_ref(s)[2]
        fits = (a.get("vent_fit") or {}).get("rum") or {}
        meta = {m["navn"]: m for m in self._air_rooms_meta(s)}
        cst = self.hass.states.get(self.air_climate(s) or "")
        depth, _n = self._air_depth(a)
        cap = None if cst is None else round(self._air_top(s, cst.attributes, run=True) + (depth - AIR_STOP_NEAR if depth is not None else 0.0), 2)
        base = {"via_jet": round(self._air_lift(a, ref_eid), 2), "via_cap": cap}
        ns, ne = str(self.air_setting(s, "air_night_start")), str(self.air_setting(s, "air_night_end"))
        tops = {True: _num(self.air_setting(s, AIR_VENT_NIGHT)) or 0.0, False: _num(self.air_setting(s, AIR_VENT_DAY)) or 0.0}
        g = next((r.t_now for r in show if r.name == ref_name), None)
        rooms = [r for r in show if r.name in names and r.t_min > -50]
        helped = {nt: {x.name for x in self._vent_helped(a, rooms, g, tp)[0]} for nt, tp in tops.items()} if g is not None else None
        out: dict[str, dict[str, Any]] = {}
        for r in rooms:
            f, m = fits.get(r.name), meta.get(r.name)
            state = vent_state(f, AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE) if f else "læres"
            if f is None or m is None or state == "læres":
                out[r.name] = dict(base)
                continue
            nbs = [(k, x) for k, e in m["nb"] if e != ref_eid and (x := self._state_num(e)) is not None]
            k0 = max(0.0, sum(k for k, e in m["nb"] if e == ref_eid) + f.get("l_brug", f["l"]))
            kf = max(float(f["k"]), 0.0) if state in ("sikker", "usikker") else 0.0
            hi = 20.0  # (uden kobling kan rummet ikke holdes fra enheden: et tal, loftet ved enheden altid er under)
            lifts: list[float] = []
            for h in hours:
                lt = dt_util.as_local(dt_util.utc_from_timestamp(h.ts))
                night = is_night(lt.hour * 60 + lt.minute, ns, ne)
                fan = kf * tops[night] if helped is None or r.name in helped[night] else 0.0
                loss = m["cool"] * (r.t_min - h.t_out) - m["free"] - sum(k * (x - r.t_min) for k, x in nbs)
                lifts.append(round(min(hi, max(VENT_LIFT, max(loss, 0.0) / (k0 + fan) if k0 + fan > 0 else hi)), 2))
            out[r.name] = {**base, "via_lift": lifts}
        return out

    def air_assist(self, s: SourceState) -> bool | None:
        """Kører ventilationen, der fordeler varmen? None uden en valgt ventilation."""
        eid = s.conf.get(CONF_ASSIST)
        st = self.hass.states.get(eid) if eid else None
        if st is None or st.state in ("unknown", "unavailable"):
            return None
        on = st.state.lower() not in ("off", "fra", "0", "false", "slukket")
        if on and (sp := s.conf.get(CONF_ASSIST_SPEED)):
            v = self._state_num(sp)
            on = v is not None and v > 0
        return on

    def air_options(self, s: SourceState, key: str) -> list[str]:
        """Valgmuligheder for en luft-luft-indstilling, læst fra klimaentiteten."""
        st = self.hass.states.get(self.air_climate(s) or "")
        a = st.attributes if st else {}
        if key in ("air_fan_day", "air_fan_night"):
            # »powerful« (varmepumpens preset) som øverste valg: så bruger stigen den på vej op – aldrig på vej ned
            return [*fan_options(a.get("fan_modes")), *([POWERFUL] if POWERFUL in (a.get("preset_modes") or []) else [])] or ["–"]
        if key == "air_fan_min":
            # laveste trin kan være varmepumpens »quiet« – så står den først
            return [*(["quiet"] if "quiet" in (a.get("preset_modes") or []) else []), *fan_options(a.get("fan_modes"))] or ["–"]
        if key == AIR_PRIORITY:
            return list(PRIORITIES)
        if key == AIR_ECONOMY:
            return [AIR_ECONOMY_HOUSE, *AIR_ECONOMY_STEPS]
        if key == "air_swing_v":
            return [UNCHANGED, *(a.get("swing_modes") or [])]
        if key == "air_swing_h":
            return [UNCHANGED, *(a.get("swing_horizontal_modes") or [])]
        if key == AIR_REF:
            # føleren ved enheden: dens egen, eller føleren i et af kildens rum (det, varmepumpen hænger i)
            return [AIR_REF_UNIT, *[r["name"] or r["key"] for r in self.rooms_cfg if self.room_source(r) is s]]
        if key == AIR_VENT_ROOMS:
            # alle kombinationer af kildens rum (uden rummet ved enheden – det er dér, varmen hentes fra)
            ref = self.air_setting(s, AIR_REF)
            names = [r["name"] or r["key"] for r in self.rooms_cfg if self.room_source(r) is s and (r["name"] or r["key"]) != ref][:5]
            out = []
            for m in range(1, 1 << len(names)):
                out.append(" + ".join(n for k, n in enumerate(names) if m >> k & 1))
            return sorted(out, key=lambda x: (-x.count("+"), x)) or ["–"]
        if key == AIR_ROOMS:
            # alle kombinationer af kildens rum i planen – flest rum først (alle = standard) – og »ingen«
            names = self._air_room_names(s)[:AIR_ROOMS_MAX]
            out = [" + ".join(n for k, n in enumerate(names) if m >> k & 1) for m in range(1, 1 << len(names))]
            return [*sorted(out, key=lambda x: (-x.count(" + "), x)), AIR_ROOMS_NONE]
        if key == AIR_VENT_SPEED:
            return [AIR_VENT_SPEED_NEED, AIR_VENT_SPEED_MAX]
        if key in (AIR_VENT_DAY, AIR_VENT_NIGHT):
            sp = self.hass.states.get(s.conf.get(CONF_ASSIST_SPEED) or "")
            if sp is None:
                return ["til"]
            lo, hi = _num(sp.attributes.get("min")), _num(sp.attributes.get("max"))
            lo, hi = max(1, int(lo or 1)), int(hi or 4)
            return [str(k) for k in range(lo, hi + 1)]
        if key in (AIR_SP_TOP, AIR_SP_LOW, AIR_REF_MAX):
            lo, hi, stp = float(a.get("min_temp") or 16), float(a.get("max_temp") or 30), float(a.get("target_temp_step") or 0.5)
            return [*([AIR_REF_MAX_OFF] if key == AIR_REF_MAX else []), *(f"{lo + k * stp:.1f}" for k in range(int(round((hi - lo) / stp)) + 1))]
        return []

    def air_setting(self, s: SourceState, key: str) -> Any:
        """En luft-luft-indstilling for kilden (gemt i Varmemodel), ellers standarden."""
        v = self.settings.get(f"{s.sid}.{key}")
        if key == AIR_ROOMS:
            # det gemte valg som en gyldig valgmulighed: rummene i opsætningens rækkefølge. Intet valgt endnu – eller ingen af
            # de valgte rum findes længere (omdøbt) – er alle rum, som før
            names = self._air_room_names(s)[:AIR_ROOMS_MAX]
            if v == AIR_ROOMS_NONE or not names:
                return AIR_ROOMS_NONE
            base = [n for n in names if n in self._air_room_default(s)] or names
            picked = {x.strip() for x in str(v).split(" + ")} if v is not None else set(base)
            return " + ".join([n for n in names if n in picked] or base)
        if key == AIR_SP_LOW:
            # brugerens valg – men aldrig under rummenes højeste gulv (hæves gulvene, følger det laveste setpunkt med)
            # (0.79.0, brugeren 7/12-2026: »frit valg på setpunkterne«) brugerens valg gælder, som det er – uden et valg er det
            # rummenes højeste gulv
            low = _num(v) if _num(v) is not None else self._air_floor_base(s)
            return f"{low:.1f}" if low is not None else None
        if v is not None:
            return v
        if key in (AIR_SWITCH, AIR_VENT_SWITCH):
            return False
        if key == AIR_VENT_RED:
            return True  # ventilationen flytter kun varme, der allerede er ved enheden
        if key == AIR_VENT_SPEED:
            return AIR_VENT_SPEED_NEED
        if key == AIR_VENT_ROOMS:
            return self.air_options(s, key)[0]  # alle rum
        if key in (AIR_VENT_DAY, AIR_VENT_NIGHT):
            o = self.air_options(s, key)
            return o[-1] if key == AIR_VENT_DAY else o[0]
        for k, dflt in AIR_TIMES:
            if k == key:
                return dflt
        if key == AIR_PRIORITY:
            # til 0.28 hed valget »Opstart« (rolig/hurtig): rolig = balance, hurtig = komfort
            return AIR_START_MAP.get(self.settings.get(f"{s.sid}.air_start"), PRIORITY_DEFAULT)
        if key == "air_fan_min":
            return self.air_options(s, "air_fan_min")[0]  # laveste: ingen grænse
        if key == AIR_REF:
            return AIR_REF_UNIT
        if key == AIR_ECONOMY:
            return AIR_ECONOMY_HOUSE
        if key == AIR_SP_TOP:
            return self._air_top_default(s)
        if key == AIR_REF_MAX:
            return AIR_REF_MAX_OFF
        cst = self.hass.states.get(self.air_climate(s) or "")
        fans = fan_options((cst.attributes if cst else {}).get("fan_modes")) or ["–"]
        if key == "air_fan_day":
            return fans[-1]
        if key == "air_fan_night":
            return fans[-2] if len(fans) > 1 else fans[-1]
        return UNCHANGED

    def _air_room_names(self, s: SourceState) -> list[str]:
        """De rum, kilden kan varme for (»Varmer for«), i opsætningens rækkefølge: dem, der tæller med i planen, og (0.78.2)
        dem, der har et gulv uden at tælle med – fx rummet ved enheden, der skal være varmt nok til at forsyne de andre."""
        return [r["name"] or r["key"] for r in self.rooms_cfg
                if self.room_source(r) is s and (r["in_plan"] or self.room_floor(r, vacation=False) is not None)]

    def _air_room_default(self, s: SourceState) -> list[str]:
        """Standarden for »Varmer for«: de rum, der tæller med i planen i opsætningen – som før valget fandtes."""
        return [r["name"] or r["key"] for r in self.rooms_cfg if self.room_source(r) is s and r["in_plan"]]

    def air_heats(self, s: SourceState, name: str) -> bool:
        """Skal kilden varme for rummet? (»Varmer for«, 0.78.0). Et rum, der er valgt fra, vises og læres som før – og
        ventilationen betjener det stadig efter sit eget valg – men det kalder ikke på varmepumpen."""
        names = self._air_room_names(s)
        if name not in names[:AIR_ROOMS_MAX]:
            return name in self._air_room_default(s)
        opt = self.air_setting(s, AIR_ROOMS)
        return opt != AIR_ROOMS_NONE and name in str(opt).split(" + ")

    def _air_floors(self, s: SourceState) -> dict[str, float]:
        """Gulvet i hvert af kildens rum i planen – uanset om kilden varmer for rummet (til ventilationen)."""
        return {(r["name"] or r["key"]): t for r in self.rooms_cfg
                if self.room_source(r) is s and r["in_plan"] and (t := self.room_floor(r)) is not None}

    def _air_floor_base(self, s: SourceState) -> float | None:
        """Det højeste gulv blandt de rum, kilden betjener, som setpunkt (afrundet til klimaentitetens trin og inden for
        dens grænser): så varmt skal der mindst være ved enheden, før rummene kan holde deres gulv. None uden rum med gulv."""
        st = self.hass.states.get(self.air_climate(s) or "")
        a = st.attributes if st else {}
        lo, hi, stp = float(a.get("min_temp") or 16), float(a.get("max_temp") or 30), float(a.get("target_temp_step") or 0.5)
        floors = []
        for r in self.rooms_cfg:
            if self.room_source(r) is s and (r["in_plan"] or self.air_heats(s, r["name"] or r["key"])):
                t = self.room_floor(r)
                if t is not None:
                    floors.append(t)
        return min(hi, max(lo, round(max(floors) / stp) * stp)) if floors else None

    def _air_top_default(self, s: SourceState) -> str:
        """Stigens højeste setpunkt, når brugeren ikke har valgt et: rummenes højeste gulv + AIR_SPAN (inden for
        klimaentitetens grænser) – som teksten i valglisten."""
        st = self.hass.states.get(self.air_climate(s) or "")
        hi = float((st.attributes if st else {}).get("max_temp") or 30)
        base = self._air_floor_base(s)
        return f"{min(hi, (base if base is not None else 20.0) + AIR_SPAN):.1f}"

    def _air_ref(self, s: SourceState, attrs: Any = None) -> tuple[float | None, str, str | None]:
        """Føleren ved enheden, som stigens temperaturer måles fra: (temperatur, navn, entitet med historik).

        Brugerens valg: føleren i et af kildens rum (det, varmepumpen hænger i) – ellers enhedens egen føler (den valgte
        entitet, eller klimaentitetens egen temperatur; så er entiteten None). Er rummets føler væk, bruges enhedens."""
        sel = self.air_setting(s, AIR_REF)
        if sel and sel != AIR_REF_UNIT:
            r = next((x for x in self.rooms_cfg if self.room_source(x) is s and (x["name"] or x["key"]) == sel), None)
            if r is not None:
                v, _held = self._held_num(r["key"])
                if v is not None:
                    return v, str(sel), r["key"]
        if attrs is None:
            st = self.hass.states.get(self.air_climate(s) or "")
            attrs = st.attributes if st else {}
        if (eid := s.eid(CONF_UNIT_TEMP)) and (ust := self.hass.states.get(eid)) is not None:
            attr = s.conf.get(CONF_UNIT_TEMP_ATTR) or ("current_temperature" if eid.startswith("climate.") else None)
            v = _num(ust.attributes.get(attr)) if attr else _num(ust.state)
            if v is not None:
                return v, AIR_REF_UNIT, None if attr else eid
        return _num(attrs.get("current_temperature")), AIR_REF_UNIT, None

    def _air_top(self, s: SourceState, attrs: Any, run: bool = False) -> float:
        """Stigens højeste setpunkt: brugerens valg inden for det, varmepumpen kan sættes til.

        ``run`` (0.82.1): det højeste setpunkt, varmepumpen må *holdes i gang* med – efter »Varmest ved enheden«, når det er
        valgt (aldrig under »Højeste setpunkt«). Brugeren 8/12-2026: valget er en accept af, at der bliver varmt ved enheden,
        uden at varmepumpen stoppes i sit arbejde – ikke en højere stige. Så stigen klatrer stadig højst til »Højeste
        setpunkt«; kun laveste trin (som følger føleren) og pausens grænse må gå op til det accepterede."""
        lo, hi = float(attrs.get("min_temp") or 16), float(attrs.get("max_temp") or 30)
        top_v = _num(self.air_setting(s, AIR_SP_TOP))
        if not run:
            return min(hi, max(lo, top_v if top_v is not None else hi))
        user = min(hi, max(lo, top_v if top_v is not None else hi))
        # (0.82.0) »Varmest ved enheden«: brugeren vælger, hvad føleren dér højst må vise – setpunktet følger af det. Varmepumpen
        # stopper selv ``dybden`` over sit setpunkt, så højeste setpunkt = valget minus dybden (rundet ned til hele trin).
        # Uden lært dybde kendes sammenhængen ikke: så gælder »Højeste setpunkt«.
        ref_max = _num(self.air_setting(s, AIR_REF_MAX))
        depth = self._air_depth(self.air.get(s.sid) or {})[0] if ref_max is not None else None
        if ref_max is not None and depth is not None:
            stp = float(attrs.get("target_temp_step") or 0.5)
            return min(hi, max(lo, user, math.floor((ref_max - depth + AIR_STOP_NEAR) / stp + 1e-9) * stp))
        return user

    @staticmethod
    def _air_depth(a: dict[str, Any], fan: str | None = None) -> tuple[float | None, int]:
        """Dybden (se ``stop_depth``) og antal stop bag den. Stigens almindelige blæsere deler termostat og regnes
        sammen; powerful og quiet er forudindstillinger med deres egen opførsel og regnes hver for sig."""
        st = (a.get("cyc") or {}).get("stop") or {}
        own = fan in (POWERFUL, "quiet")
        rows = sorted(x for f_, v in st.items() if (f_ == fan if own else f_ not in (POWERFUL, "quiet")) for x in v)
        vals = [float(d) for _t, d in rows]
        return stop_depth(vals), len(vals[-AIR_STOP_KEEP:])

    @staticmethod
    def _air_lift(a: dict[str, Any], eid: str | None) -> float:
        """Løftet ved en føler (se ``jet_lift``): så meget varmere måler den, mens varmepumpen kører."""
        rows = ((a.get("cyc") or {}).get("fald") or {}).get(eid or "") or []
        return jet_lift([float(d) for _t, d in rows])

    def _air_cycle_sync(self, clim: str, peid: str, eids: list[str], ref_eid: str | None, start: float, end: float,
                        run_w: float, idle_w: float) -> dict[str, Any]:
        """Varmepumpens egne stop og følernes fald efter et stop, læst af historikken (0.72.0).

        ``stop``: [tidspunkt, blæser, setpunktets afstand under føleren ved enheden] for hvert stop, varmepumpen selv
        lavede, mens den var tændt (``self_stops``) – føleren er ``ref_eid``, ellers klimaentitetens egen temperatur.
        ``fald``: for hver føler [tidspunkt, fald] det første kvarter efter, at varmepumpen blev slukket efter mindst
        AIR_LIFT_MIN_RUN i drift og stod slukket hele kvarteret: det, dens egen luft løfter føleren, mens den kører."""
        import bisect

        utc = dt_util.utc_from_timestamp
        ents = list(dict.fromkeys(e for e in [ref_eid, *eids] if e))
        res = history.get_significant_states(self.hass, utc(start), utc(end), [clim], include_start_time_state=True,
                                             significant_changes_only=False)
        resn = history.get_significant_states(self.hass, utc(start), utc(end), [peid, *ents], include_start_time_state=True,
                                              significant_changes_only=False, no_attributes=True)
        pts = [(max(z.last_updated.timestamp(), start), v) for z in resn.get(peid, []) if (v := _num(z.state)) is not None]
        ser = {e: [(z.last_updated.timestamp(), v) for z in resn.get(e, []) if (v := _num(z.state)) is not None] for e in ents}
        tix = {e: [t for t, _ in v] for e, v in ser.items()}

        def num(e: str, t: float) -> float | None:
            i = bisect.bisect_right(tix.get(e, []), t) - 1
            return ser[e][i][1] if i >= 0 else None

        spans: list[tuple[float, float]] = []
        changes: list[float] = []
        states: list[tuple[float, str | None, float | None, float | None]] = []  # (tid, blæser, setpunkt, egen føler)
        prev: Any = None
        on_t: float | None = None
        for z in res.get(clim, []):
            if z.state not in ("heat", "off"):
                continue  # utilgængelig e.l.: sidste kendte tilstand gælder
            t, atr = max(z.last_updated.timestamp(), start), z.attributes or {}
            pm = atr.get("preset_mode")
            fan = "quiet" if pm == "quiet" else POWERFUL if pm == POWERFUL else atr.get("fan_mode")
            key = (z.state, _num(atr.get("temperature")), fan)
            if prev is not None and key != prev:
                changes.append(t)
            prev = key
            if z.state == "heat" and on_t is None:
                on_t = t
            elif z.state != "heat" and on_t is not None:
                spans.append((on_t, t))
                on_t = None
            states.append((t, None if z.state != "heat" else str(fan) if fan else None, key[1], _num(atr.get("current_temperature"))))
        closed = list(spans)
        if on_t is not None:
            spans.append((on_t, end + 3600.0))  # stadig tændt
        st_t = [x[0] for x in states]
        stops: list[list[Any]] = []
        for t, _back in self_stops(pts, run_w, idle_w, spans, changes):
            i = bisect.bisect_right(st_t, t) - 1
            if t > end - 180 or i < 0:
                continue  # de sidste minutter kan stadig vise sig at være et stop fra styringen
            _t, fan, sp, own = states[i]
            rf = num(ref_eid, t) if ref_eid else own
            if fan and sp is not None and rf is not None:
                stops.append([round(t), fan, round(rf - sp, 2)])
        drops: dict[str, list[list[Any]]] = {e: [] for e in ents}
        nxt = [a_ for a_, _b in spans[1:]] + [end + 3600.0]
        for (a_, b_), n_ in zip(closed, nxt):
            if b_ > end - AIR_LIFT_AFTER or b_ - a_ < AIR_LIFT_MIN_RUN or n_ - b_ < AIR_LIFT_AFTER - 60:
                continue
            for e in ents:
                v0, v1 = num(e, b_), num(e, min(b_ + AIR_LIFT_AFTER, n_))
                if v0 is not None and v1 is not None:
                    drops[e].append([round(b_), round(v0 - v1, 2)])
        return {"stop": stops, "fald": drops}

    async def _air_cycle_learn(self, s: SourceState, clim: str, now: float) -> None:
        """Hold det lærte om jævn drift ved lige: varmepumpens egne stop (dybden) og følernes fald efter et stop (løftet).
        Første gang – og når metoden eller føleren ved enheden ændres – fra de seneste døgns historik, derefter de seneste
        timer hvert kvarter. Nye hændelser lægges til; de gamle beholdes, også når styringen siden undgår stoppene."""
        peid = s.conf.get(CONF_EL_POWER)
        if not peid:
            return
        a = self.air.setdefault(s.sid, {})
        _ref, _name, ref_eid = self._air_ref(s)
        c = a.get("cyc") or {}
        fresh = c.get("v") != AIR_CYC_VERSION or c.get("ref") != ref_eid
        if fresh:
            c = {"v": AIR_CYC_VERSION, "ref": ref_eid, "stop": {}, "fald": {}}
        elif now - float(c.get("t") or 0) < 600:
            return
        eids = [r["key"] for r in self.rooms_cfg if self.room_source(r) is s]
        learned = [float(v) for v in ((a.get("wsp") or a.get("w")) or {}).values() if _num(v)]
        low = min(learned) if learned else 300.0
        off = float(a["p_off"]) if a.get("p_off") is not None else 5.0
        span = AIR_CYC_BF_DAYS * 86400 if fresh else AIR_CYC_HOURS * 3600
        res = await get_instance(self.hass).async_add_executor_job(
            self._air_cycle_sync, clim, peid, eids, ref_eid, now - span, now, 0.5 * low, max(off + 15.0, 0.15 * low))
        # (0.97.0) Alle varmepumpens egne stop tælles på måletavlen; kun dem målt mod en føler, der lever, siger noget om dybden
        seen = [t for t in c.get("egne") or [] if t > now - 2 * 86400]
        for t, _fan, _d in res["stop"]:
            if t > now - 2 * 86400 and (not seen or t > seen[-1] + 60):
                seen.append(t)
        c["egne"] = seen
        per_day: dict[str, int] = {}
        for t in seen:
            per_day[self._local_day(int(t))] = per_day.get(self._local_day(int(t)), 0) + 1
        for day, n in per_day.items():
            ledger.note_day(self.ledger, day, s.sid, own=n)
        quiet = self.quiet_spans([ref_eid])
        dead = lambda t: any(x < t < y for x, y in quiet)  # noqa: E731
        for fan in list(c["stop"]):
            c["stop"][fan] = [r for r in c["stop"][fan] if not dead(r[0])]
        for t, fan, d in res["stop"]:
            rows = c["stop"].setdefault(fan, [])
            if d >= AIR_STOP_MIN_DEPTH and not dead(t) and (not rows or t > rows[-1][0] + 60):
                rows.append([t, d])
                del rows[:-AIR_STOP_KEEP]
        for e, new in res["fald"].items():
            rows = c["fald"].setdefault(e, [])
            for t, d in new:
                if not rows or t > rows[-1][0] + 60:
                    rows.append([t, d])
            del rows[:-6]
        c["t"] = round(now)
        a["cyc"] = c

    @staticmethod
    def _air_migrate(a: dict[str, Any]) -> None:
        """Ny opbygning af stigen (eller en anden føler ved enheden): trinenes navne skifter betydning, så det lærte –
        forbrug, virkning, starttrin – samles forfra (historikken læses igen), og stigen starter fra en frisk tilstand."""
        if a.get("lad_v") == AIR_LADDER_VERSION:
            return
        for k in ("w", "eff", "start", "room_eff", "room_stats", "eff_curve", "soft_cap_w", "soft_tested", "step", "rung", "anchor",
                  "cmd", "not_enough", "bf", "bf_eff", "bf_eff_info", "act", "e", "tp", "run_since"):
            a.pop(k, None)
        a["lad_v"] = AIR_LADDER_VERSION

    def _rise_sync(self, rooms: dict[str, str], seconds: int = 1800) -> dict[str, float]:
        """Rummenes målte stigning (°C/t) de seneste ``seconds`` (mindste kvadrater, inkl. værdien nu)."""
        end = dt_util.utcnow()
        start = end - timedelta(seconds=seconds)
        res = history.get_significant_states(self.hass, start, end, list(rooms.values()), include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        out: dict[str, float] = {}
        for name, eid in rooms.items():
            pts = [(max(z.last_updated, start).timestamp(), v) for z in res.get(eid, []) if (v := _num(z.state)) is not None]
            now_v = self._state_num(eid)
            if now_v is not None:
                pts.append((end.timestamp(), now_v))
            if len(pts) >= 2 and pts[-1][0] - pts[0][0] >= seconds * 0.6:
                n = len(pts)
                mt, mv = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
                den = sum((p[0] - mt) ** 2 for p in pts)
                out[name] = round(sum((p[0] - mt) * (p[1] - mv) for p in pts) / den * 3600, 3) if den > 0 else 0.0
        return out

    def air_boost_active(self, s: SourceState) -> bool:
        """»Jeg fryser« for kilden: slået til for under »jeg fryser gælder højst« timer siden."""
        since = float(self.settings.get(f"{s.sid}.{AIR_BOOST}") or 0)
        return since > 0 and time.time() - since < self.setting(CONF_BOOST_HOURS) * 3600

    async def async_set_air(self, s: SourceState, key: str, value: Any) -> None:
        if key == AIR_REF and value != self.air_setting(s, AIR_REF):
            # en anden føler ved enheden: trinenes niveauer måles fra den, så det lærte samles forfra
            self.air.setdefault(s.sid, {}).pop("lad_v", None)
        self.settings[f"{s.sid}.{key}"] = value
        await self._save()
        await self.async_replan()

    def _air_step(self, s: SourceState, clim: str, p: Any, show: list[PlanRoom], on: bool, blocked: bool, now: float,
                  p_w: float | None = None, shift: float = 0.0, pause: str | None = None) -> dict[str, Any]:
        """Stigen for en luft-luft-kilde: hvilket trin (blæser + setpunkt) planens »varme« skal køre på.

        Rummene måles mod gulvet, mens der må varmes – også på økonomi (0.49.2: økonomiens tal gælder kun i røde timer;
        0.49.0 målte mod gulvet minus økonomiens tal, så rummene kunne ligge 2 °C under gulvet i de frie timer). Før en
        blokering mod gulvet + det, rummet falder i blokeringen, højst »rum må svinge over gulvet med«.

        Lærer samtidig forbrug pr. trin og starttrin pr. udetemperatur ud fra det, der faktisk kører –
        også når Varmemodel ikke selv styrer (så tallene er klar, når den gør)."""
        st = self.hass.states.get(clim)
        attrs = st.attributes if st else {}
        fans = fan_options(attrs.get("fan_modes"))
        quiet = "quiet" in (attrs.get("preset_modes") or [])
        lt = dt_util.now()
        night = is_night(lt.hour * 60 + lt.minute, str(self.air_setting(s, "air_night_start")), str(self.air_setting(s, "air_night_end")))
        cap = self.air_setting(s, "air_fan_night" if night else "air_fan_day")
        if cap == POWERFUL and POWERFUL not in (attrs.get("preset_modes") or []):
            cap = fans[-1] if fans else None  # varmepumpen har ikke (længere) powerful: højeste blæser
        # Stigens temperaturer måles fra føleren ved enheden: laveste trin ligger AIR_ANCHOR_BELOW under den (varmepumpens
        # laveste effekt – længere nede stopper og starter den selv), og setpunkterne følger føleren, så et trin er et
        # bestemt arbejde for varmepumpen og ikke en bestemt temperatur. Toppen er brugerens valg (standard: rummenes
        # højeste gulv + AIR_SPAN).
        a = self.air.setdefault(s.sid, {})
        self._air_migrate(a)
        stp = float(attrs.get("target_temp_step") or 0.5)
        lo = float(attrs.get("min_temp") or 16)
        top = self._air_top(s, attrs)
        top_run = self._air_top(s, attrs, run=True)  # (0.82.1) laveste trin må følge føleren op til det accepterede
        ref, ref_name, ref_eid = self._air_ref(s, attrs)
        # Laveste trin (0.72.0): det aftalte tal (AIR_ANCHOR_BELOW), til husets egne målinger viser, hvor langt under føleren
        # setpunktet kan stå, før varmepumpen selv stopper (dybden) – så holdes laveste trin en margen fra den. Flyttes
        # føleren, eller ændres luftstrømmen, følger tallet med
        depth, depth_n = self._air_depth(a)
        below = ladder_below(depth, AIR_ANCHOR_BELOW) if ref is not None else 0.0
        floors = [r.t_min for r in show if r.t_min > -50]
        # Stigens laveste setpunkt – modstykket til toppen: brugerens valg, men aldrig under rummenes højeste gulv. Der
        # skal mindst være så varmt ved enheden, som de rum, den betjener, skal holde – ellers kan de ikke nå deres gulv.
        # (0.79.0: brugerens valg gælder frit – uden et valg er det rummenes højeste gulv)
        low_u = _num(self.settings.get(f"{s.sid}.{AIR_SP_LOW}"))
        low_v = [x for x in [low_u if low_u is not None else (round(max(floors) / stp) * stp if floors else None)] if x is not None]
        sp_low = min(top, max(lo, max(low_v))) if low_v else None
        if ref is None:
            # ingen føler ved enheden: fra rummenes højeste gulv
            anchor = round((max(floors) if floors else 20.0) / stp) * stp
        else:
            # ankeret flytter først, når føleren er gået et stykke forbi afrundingens grænse (ellers skifter setpunktet
            # frem og tilbage om et halvt trin)
            want_a, prev_a = ref - below, a.get("anchor")
            anchor = prev_a if prev_a is not None and abs(want_a - prev_a) <= stp / 2 + AIR_ANCHOR_HYST else round(want_a / stp) * stp
            if depth is not None:
                # … men aldrig så tæt på dybden, at varmepumpen selv stopper: så et setpunkt op
                while ref - anchor > depth - AIR_STOP_GUARD and anchor < top_run:
                    anchor += stp
        anchor = round(anchor, 2)
        a["anchor"] = anchor
        # Stigen starter aldrig under det laveste setpunkt, og spændet regnes derfra: ellers bliver trin under det laveste
        # til kopier (samme setpunkt og blæser) og toppen kun ankeret + spændet (gangen 18,5 → 19,5–20,0 i stedet for 19,5–22,5)
        base = max(anchor, sp_low) if sp_low is not None else anchor
        sp_min = round(min(max(lo, base), top_run), 2)
        sp_max = max(sp_min, min(top, base + AIR_SPAN))
        fmin = self.air_setting(s, "air_fan_min")
        ladder = build_ladder(fans, cap, sp_min, sp_max, max(stp, AIR_LADDER_SP_STEP), quiet, fmin if fmin in fans else None, few=True)
        prio = self.air_setting(s, AIR_PRIORITY)
        prio = prio if prio in PRIORITIES else PRIORITY_DEFAULT
        # Trin navngives efter blæser og niveau: setpunktets afstand til føleren ved enheden (laveste trin = −AIR_ANCHOR_BELOW).
        # Navnet følger trinnet, når setpunktet flytter med føleren – så det lærte hører til trinnet, uanset hvor varmt der er
        level = lambda sp: _lvl(float(sp) - anchor - below)  # noqa: E731
        rel = lambda fan, sp: f"{fan} +{level(sp):.1f}"  # noqa: E731
        label = lambda x: rel(x.preset or x.fan, x.setpoint)  # noqa: E731
        names = [label(x) for x in ladder]
        idx_of = {n_: k for k, n_ in enumerate(names)}
        rungs = [(x.preset or x.fan or "", level(x.setpoint)) for x in ladder]
        order = ["quiet", *fans, POWERFUL]

        def find(lab: Any) -> int | None:
            """Trinnets plads på stigen nu (stigen bygges om ved nat/dag, min. blæser og toppen): det samme trin, ellers det nærmeste."""
            if not isinstance(lab, str):
                return None
            if lab in idx_of:
                return idx_of[lab]
            sl_ = split_label(lab)
            return locate(rungs, sl_[0], sl_[1], order) if sl_ else None
        # Forvarmning før en blokering (0.49.2 – brugeren 30/11-2026: »inden rød forvarmes til +1«): det, rummet falder i
        # blokeringen, højst »rum må svinge over gulvet med«. Det, det falder ud over det, er økonomiens/rødts tal (før: faldet
        # minus de røde timers tal)
        pre, blk = preload_per_room([{"blocked": h["blocked"]} for h in p.hours], p.rooms, self.setting(CONF_COMFORT_OFFSET))
        pre = {k: v for k, v in pre.items() if v > 0}
        meas = [r for r in show if r.t_min > -50 and not r.held]
        if shift:
            # Hold i rød (balance/komfort, 0.46.0): rummene måles mod grænsen i røde timer (gulvet minus ``shift``), uden
            # forvarmning – der varmes kun, til de er oppe ved den igen
            pre = {}
            meas = [replace(r, t_min=r.t_min - shift) for r in meas]
        # Rummenes egen margen: målt − (gulv + forvarmning)
        room_m = {r.name: round(r.t_now - r.t_min - pre.get(r.name, 0.0), 2) for r in meas}
        # Ventilationens rum måles ved enheden (0.69.0 – brugeren 6/12-2026: et rum bag en lukket dør »bør ikke i sig selv
        # kunne få varmepumpen til at skrue op«, når der er varmt, hvor den selv når hen). Sådan et rum får varmen gennem
        # ventilationen fra rummet ved enheden, så set fra varmepumpen er det aldrig koldere end luften dér minus VENT_LIFT.
        # Er rummet koldere end det, er dets behov et krav til luften ved enheden (rummets krav + VENT_LIFT): stigen går efter
        # rummet ved enheden – dets temperatur, tendens og forudsigelse. At flytte varmen ind er ventilationens opgave
        t_of = {x.name: x.t_now for x in show}
        via_of = {x.name: str(x.via) for x in meas if x.via}
        # (margenen ved enheden: luften dér − det, rummet kræver af den – rummets krav + det lærte løft, ellers VENT_LIFT;
        # 0.78.0 – dog aldrig mere, end luften ved enheden kan blive)
        via_req = {r.name: round(min(r.t_min + pre.get(r.name, 0.0) + via_lift_at(r, 0), r.via_cap if r.via_cap is not None else 99.0), 2)
                   for r in meas if r.via and r.via != r.name and r.via in t_of}
        via_m = {n_: round(t_of[via_of[n_]] - v_, 2) for n_, v_ in via_req.items()}
        at_unit = {r.name: str(r.via) for r in meas if r.name in via_m and via_m[r.name] > room_m[r.name]}  # tæller ved enheden nu
        seen_m = {**room_m, **{n_: via_m[n_] for n_ in at_unit}}  # rummenes margen, set fra varmepumpen
        margins: dict[str, float] = {}  # det, stigen går efter: pr. rum, varmepumpen selv skal varme
        m_room: dict[str, str] = {}  # … og det rum, hver margen kommer fra (rummet selv, eller et af ventilationens)
        for r in meas:
            key = at_unit.get(r.name, r.name)
            if key not in margins or seen_m[r.name] < margins[key]:
                margins[key], m_room[key] = seen_m[r.name], r.name
        pre_m = {k_: pre.get(n_, 0.0) for k_, n_ in m_room.items()}  # forvarmningen, der er regnet med i margenen
        unit_for = {u_: sorted(n_ for n_, v_ in at_unit.items() if v_ == u_) for u_ in set(at_unit.values())}
        rise_all = self._air_rise.get(s.sid) or {}

        def ahead(r: PlanRoom) -> float:
            """Rummets margen om en time med den målte tendens (kun et fald tæller) – set fra varmepumpen."""
            own_ = room_m[r.name] + min(0.0, rise_all.get(r.name, 0.0))
            if r.name not in via_m:
                return own_
            return max(own_, via_m[r.name] + min(0.0, rise_all.get(str(r.via), 0.0)))

        # Ned kun når alle rum er over gulv + forvarmning + rummodellens egen usikkerhed (ingen fast margen)
        down_ok = bool(meas) and all(seen_m[r.name] >= r.margin for r in meas)
        if prio == "economy" and meas:
            # Økonomi prøver hele tiden et trin lavere, så længe varmepumpen skal køre: når alle rum er over målet (gulv +
            # forvarmning) og – med den målte tendens – stadig er det om en time. Rummodellens usikkerhed som margen er for
            # forsigtig her: et trin, der viser sig at være for lidt, gås der op fra igen (og det prøves ikke straks igen)
            down_ok = all(seen_m[r.name] >= 0 and ahead(r) >= 0 for r in meas)
        t_out = p.hours[0]["t_out"] if p.hours else None
        b = band(t_out)
        starts = a.setdefault("start", {})
        w_l, w_n = a.get("wsp") or {}, a.get("wsp_n") or {}
        el_now = p.hours[0].get("el_kw") if p.hours else None
        eff_l = a.get("eff", {})
        vent = self.air_assist(s)
        vkey = "" if vent is None else ("|vent til" if vent else "|vent fra")
        # Pr. udetemperatur-bånd (5 °C): ved kulde trækker samme trin mere og giver mindre varme pr. kWh el.
        # Uden nok data i båndet bruges trinets samlede tal (alle udetemperaturer).
        bkey = f"@{b}" if b is not None else ""
        # Virkningen, der er lært på ét trin, deles med de andre: nat og dag har hver sin maks. blæser og dermed hver sine
        # trin, men samme setpunkt over gulvet. Uden egne målinger bruges de andre blæseres tal (»delt«), ellers et skøn mellem
        # de nærmeste lærte setpunkter (»skøn«). Kun stigens egne blæsere deles (ikke fx »Auto« fra en anden styring).
        # Forbruget (0.52.0 – brugeren 30/11-2026: »find en løsning der er datadrevet«): pr. blæser og setpunkt, kun af
        # trinnets egne målinger (``w_own``) – blæserne trækker op til 300 W forskelligt ved samme temperatur
        own = {*fans, "quiet"}
        fo = lambda x: (x.preset or x.fan or "", level(x.setpoint))  # noqa: E731
        wl3 = [w_own(w_l, w_n, x.preset or x.fan or "", level(x.setpoint), b) for x in ladder]
        wl = [(v, src) for v, src, _n in wl3]
        lw = [v for v, _src in wl]
        # Virkningen læres pr. ventilations-tilstand: ventilationen ændrer, hvor meget af varmen rummene får
        el_ = [eff_lookup(eff_l, *fo(x), vkey, b, own) for x in ladder]
        le = [v for v, _src, _n in el_]
        # Lært virkning pr. trin (kW el, °C pr. kWh el) til planen – alle trin (kun egne eller delte tal: et skøn mellem to
        # setpunkter er ikke en måling)
        eff_pts = sorted({(round(lw[k] / 1000, 3), round(le[k], 4)) for k in range(min(len(lw), len(le)))
                          if lw[k] and le[k] and wl[k][1] != "skøn" and el_[k][1] != "skøn"})
        # Stigen efter data (0.50.0 – brugeren 30/11-2026: »modellen må gennemskue om powerful og lavere setpunkt er bedre end
        # højere setpunkt og high«): er forbrug og virkning lært på alle trin, og er mindst to blæsere målt i de rum, der
        # mangler varme, sorteres trinene efter den varme, de giver dé rum pr. time (blæserens målte varme i rummet × trinets
        # el). Trin, et andet slår på både forbrug og varme, udgår. Så går stigen op og ned i den rækkefølge, og planens trin er
        # det billigste, der giver planens varme – også powerful, når data siger, at det når et fjernt rum bedst. Ellers den
        # faste stige: blæseren op før temperaturen, powerful kun på vej op
        # 0.50.1: kun fakta – en blæsers varme i et rum tæller først, når den er målt på flere døgn, og kun den del af forskellen
        # mellem blæserne, der er større end usikkerheden (``fan_facts``). Forbruget på samme blæser regnes stigende med
        # temperaturen (målinger, der siger andet – fx fra opvarmningen efter et stop – puljes)
        room_stats = a.get("room_stats") or {}
        fan_of = [x.preset or x.fan or "" for x in ladder]
        fans_l = list(dict.fromkeys(fan_of))
        near = {ref_name, *via_of.values()}  # rummet ved enheden – det, varmepumpen hænger i
        weights, facts = fact_weights(margins, room_stats, fans_l, near)
        mw: list[float | None] = list(lw)
        for f_ in fans_l:
            ks = sorted((k for k in range(len(ladder)) if fan_of[k] == f_ and lw[k] is not None), key=lambda k: ladder[k].setpoint)
            for k, v_ in zip(ks, monotone([float(lw[k] or 0.0) for k in ks])):
                mw[k] = round(v_)
        w_of = {f_: [float(mw[k] or 0.0) for k in range(len(ladder)) if fan_of[k] == f_ and mw[k]] for f_ in fans_l}
        w_fan = {f_: sum(v_) / len(v_) for f_, v_ in w_of.items() if v_}
        heat = [useful_heat(mw[k], le[k], fan_of[k], facts, weights, w_fan.get(fan_of[k])) for k in range(len(ladder))]
        spread = {r: round(max(f_.values()) - min(f_.values()), 3) for r, f_ in facts.items() if f_}
        w_miss = [k for k in range(len(ladder)) if wl[k][1] != "trin"]
        w_ok = not w_miss
        by_data = any(v > 1e-9 for v in spread.values()) and all(h is not None for h in heat) and w_ok
        if not weights:
            data_wait = None
        elif not any(facts.values()):
            # (kun de rum, hvis varme pr. blæser læres – ikke rummet ved enheden, når det står for ventilationens rum)
            lrn = sorted(set(weights) & set(room_m))
            data_wait = (f"venter på data: mindst to blæsere målt i {FACT_DAYS} døgn i " + " og ".join(lrn)) if lrn else None
        elif not any(v > 1e-9 for v in spread.values()):
            data_wait = "ingen forskel mellem blæserne ud over usikkerheden i " + " og ".join(sorted(weights))
        elif not w_ok:
            # hvilke trin, der mangler (blæser og temperatur) – de læres, når den faste stige kører dem (et kvarter efter skiftet)
            miss_txt = ", ".join(f"{fan_of[k]} {ladder[k].setpoint:.1f} °C".replace(".", ",") for k in w_miss[:4])
            data_wait = (f"forbruget er ikke målt på {miss_txt}" + (f" og {len(w_miss) - 4} trin mere" if len(w_miss) > 4 else "")
                         + f" (mindst {W_MIN_N} målinger)")
        else:
            data_wait = None
        n_all = len(ladder)
        if by_data:
            keep = useful_ladder([float(mw[k] or 0.0) for k in range(n_all)], [float(heat[k] or 0.0) for k in range(n_all)])
            ladder, wl, lw, mw = [ladder[k] for k in keep], [wl[k] for k in keep], [lw[k] for k in keep], [mw[k] for k in keep]
            wl3 = [wl3[k] for k in keep]
            el_, le, heat = [el_[k] for k in keep], [le[k] for k in keep], [heat[k] for k in keep]
            names = [label(x) for x in ladder]
            idx_of = {n_: k for k, n_ in enumerate(names)}
            rungs = [(x.preset or x.fan or "", level(x.setpoint)) for x in ladder]
            hw, hh = [float(v or 0.0) for v in mw], [float(v or 0.0) for v in heat]
            tgt = useful_target(hw, hh, el_now * 1000 if el_now else None)
            top_at = lambda k: k  # noqa: E731 – rækkefølgen er data: ingen »højeste blæser på temperaturen«
        else:
            hw, hh = [], []
            top_at = lambda k: top_of(ladder, k)  # noqa: E731
            # Mest varme pr. kWh el, når trinenes virkning er lært (egne eller delte målinger – et skøn mellem to setpunkter
            # er for løst til at vælge mellem trin på); ellers laveste trin, hvis forbrug dækker planens el
            real = [k for k in range(len(ladder)) if wl[k][1] in ("trin", "delt") and el_[k][1] in ("trin", "delt")]
            tgt = efficient_step([lw[k] if k in real else None for k in range(len(ladder))],
                                 [le[k] if k in real else None for k in range(len(ladder))], el_now * 1000 if el_now else None)
            if tgt is None:
                tgt = target_step(lw, el_now * 1000 if el_now else None)
            if tgt is not None and ladder[tgt].preset == POWERFUL:
                # planens mål er aldrig powerful på den faste stige (det bruges kun på vej op, når et rum er under gulvet):
                # højeste blæser på samme temperatur
                tgt = max(0, tgt - 1)
        # Det, stigen kan køre på (målt), er planens el pr. time (0.72.0: det laveste; 0.89.2: også det højeste) – af de trin,
        # stigen faktisk bruger (efter data: uden de fravalgte). Før regnede planen med et lavere trin, end stigen kørte, og
        # med mere, end stigen kunne give, når den var kort
        w_meas = [float(v) for v, src in wl if v and src == "trin"]
        a["low_w"] = round(min(w_meas)) if w_meas else None
        a["top_w"] = round(max(w_meas)) if w_meas else None
        boost = self.air_boost_active(s)
        if boost:
            i, changed, down_since, reason = len(ladder) - 1, now, None, "jeg fryser – øverste trin"
        elif on and not blocked:
            # Starttrinnet er måske lært med en anden maks. blæser (nat/dag): så det nærmeste på denne stige
            start = find(starts.get(b)) if b else None
            start_learned = start is not None
            if start is None:
                # uden et lært starttrin: højeste blæser på planens temperatur (ellers på den laveste) – en start
                # begynder ikke på en lav blæser
                start = top_at(tgt if tgt is not None else 0)
                start_free = tgt is None  # intet at gå efter: økonomi og balance begynder på midten
            else:
                start_free = False
            prev = find(a.get("rung")) if a.get("on") else None
            n_steps, up_every, rising = len(ladder), None, None
            min_rise, rise_txt = AIR_SOFT_MIN_RISE, ""
            if prio != "comfort":
                # Økonomi og balance (før: »rolig opstart«): højst ét trin pr. halve time – også når et rum er under
                # gulvet (så tager det 30–60 min. længere). Kun »Jeg fryser« bruger øverste trin.
                # Rolig opstart: start højst midt på stigen, hold hvert trin 30 min., og gå kun op, hvis det kolde rum
                # ikke stiger mindst AIR_SOFT_MIN_RISE °C/t (målt) – så prøves et trin af, før der skrues op
                # Lært virkning pr. trin (kW el, °C pr. kWh el) til planen; med mindst tre lærte trin vælger planen selv
                # lavere trin og flere timer, og den faste midte bruges ikke
                # (kun trin med egne eller delte tal – et skøn mellem to setpunkter er ikke en måling)
                a["eff_curve"] = eff_pts
                learned = len(a["eff_curve"]) >= 3
                # (midten er højeste blæser på den midterste temperatur – en start begynder ikke på en lav blæser. Den findes
                # efter niveau, ikke efter plads: skærer toppen stigen af, er midten stadig samme arbejde for varmepumpen –
                # eller stigens øverste trin, hvis den ikke når så højt)
                mid_i = locate(rungs, rungs[-1][0], _lvl(AIR_SPAN * AIR_SOFT_SHARE - below), order)
                # planen har brug for mere end midten for at nå gulvet (se _air_plan): så er midten ikke et loft
                mid = len(ladder) - 1 if learned or mid_i is None or a.get("plan_uncapped") else mid_i
                if tgt is not None:
                    tgt = min(tgt, mid)
                # Bund: under gulvet køres aldrig under planens trin (dets forbrug dækker planens varme) – lavere trin kan ikke
                # følge med varmetabet (fx et rum med stort varmetab), så de prøves ikke. På højeste blæser: et rum, der
                # mangler varme, skal ikke have blæseren sat ned.
                under = bool(margins) and min(margins.values()) < 0
                floor_step = min(mid, top_at(tgt)) if (tgt is not None and under) else None
                start = mid if start_free else min(start, mid)
                if floor_step is not None:
                    start = max(start, floor_step)
                a["soft_cap_w"] = lw[mid] if mid < len(lw) else None  # planen regner med midterste trin pr. time
                up_every = AIR_SOFT_UP_EVERY
                rising = rise_all
                if prio == "economy" and margins:
                    # Økonomi: trinnet holdes, så længe det koldeste rum stiger mindst så hurtigt, som planen selv regner
                    # med i den kommende time (planen har valgt timer og mængde efter pris) – aldrig strengere end balance
                    fc = p.rooms.get(min(margins, key=lambda r: margins[r])) or []
                    if len(fc) >= 2:
                        min_rise, rise_txt = round(min(AIR_SOFT_MIN_RISE, max(0.0, fc[1] - fc[0])), 2), " (planen regner med det)"
                # Højere end det afprøvede: gå ned til midten (eller det trin, der er vist nødvendigt) og prøv det i 30 min.
                tested = find(a.get("soft_tested"))
                ceiling = max(mid, tested) if tested is not None else mid
                if prev is not None and prev > ceiling:
                    prev = ceiling
                    a["changed"] = now
                    a["soft_note"] = f"rolig opstart: prøver trin {ceiling} i 30 min., før der skrues op"
                elif prev is not None and floor_step is not None and prev < floor_step:
                    prev = floor_step
                    a["changed"] = now
                    a["soft_note"] = f"rummene er under gulvet – prøver planens trin {floor_step} i 30 min."
            # En start, hvor alle rum er under gulvet (fx efter en lang blokering): direkte på højeste blæser (powerful, når den
            # er tilladt nu) på stigens laveste temperatur – ikke ét trin pr. halve time op fra midten
            if prio == "economy" and down_ok:
                # økonomi: er alle rum over målet, er planens el-mål ikke en bund – der prøves et trin lavere
                tgt = None
                if prev is None:
                    # … og en start begynder på laveste trin (0.72.0): der skal holdes, ikke hentes ind – et højere trin
                    # varmer blot hurtigere op ved enheden og giver en kortere kørsel
                    start, start_learned = 0, False
                    a["soft_note"] = "rummene har overskud: laveste trin"
            if by_data and prev is None and start is not None and any(margins.get(r, 0.0) < 0 for r in weights):
                # (0.100.5) mangler et rum varme, begynder kørslen på den blæser, der når det bedst – starttrinnet er lært af
                # det, der kørte, ikke af, hvor varmen kom hen
                far_f = far_fan(weights, facts, list(dict.fromkeys(x.preset or x.fan or "" for x in ladder)))
                k_far = next((k for k, x in enumerate(ladder) if far_f and (x.preset or x.fan or "") == far_f), None)
                if k_far is not None and k_far > start:
                    start, start_learned = k_far, False
                    a["soft_note"] = f"starter på {far_f}: den når bedst ud til {' og '.join(sorted(weights))}"
            if prev is None and margins and all(v < 0 for v in margins.values()):
                if by_data:
                    # efter data: det trin, der giver rummene mest varme pr. kWh el (aldrig under det lærte starttrin)
                    start = max(start if (start_learned and start is not None) else 0, best_ratio(hw, hh) or 0)
                else:
                    start = top_of(ladder, start if (start_learned and start is not None) else 0)  # (den lærte starttemperatur)
                if up_every:
                    a["soft_note"] = ("alle rum er under gulvet – starter på det trin, der giver dem mest varme pr. kWh el" if by_data
                                      else "alle rum er under gulvet – starter på højeste blæser")
            # Et trin, der lige har vist sig ikke at være nok (et rum under gulvet, der ikke steg), prøves ikke igen med det
            # samme: der gås først ned til det, når overskuddet har holdt dobbelt så længe
            ne = find(a.get("not_enough"))
            floor_i = None if ne is None else min(len(ladder) - 1, ne + 1)
            i, changed, down_since, reason = choose_step(prev, n_steps, margins, down_ok,
                                                         now, float(a.get("changed", 0.0)), a.get("down_since"), start, tgt,
                                                         up_to=(None if prev is None else steepest_up(hw, hh, prev) if by_data
                                                                else up_from(ladder, prev)), floor=floor_i,
                                                         down_to=(None if prev is None else max(0, prev - 1) if by_data
                                                                  else down_from(ladder, prev)),
                                                         **({"up_every": up_every, "rising": rising, "min_rise": min_rise, "rise_txt": rise_txt}
                                                            if up_every else {}))
            if not start_learned:
                reason = reason.replace(" (lært for udetemperaturen)", "")
            low_ = min(margins, key=lambda r: margins[r]) if margins else None
            if low_ is not None and m_room[low_] != low_ and margins[low_] < 0:
                # det laveste er luften ved enheden, målt mod det, ventilationens rum skal have: sig det, som det er
                lift_ = via_req[m_room[low_]] - next(r.t_min for r in meas if r.name == m_room[low_]) - pre_m.get(low_, 0.0)
                what = (f"for kold til at forsyne {' og '.join(unit_for[low_])} ("
                        + ("grænsen i røde timer" if shift else "gulv + forvarmning" if pre_m.get(low_) else "gulv")
                        + (f" + {lift_:.0f} °C)" if abs(lift_ - round(lift_)) < 0.05 else f" + {lift_:.1f} °C)"))
                reason = reason.replace(" °C under gulvet", f" °C {what}").replace(f"{low_} er under gulvet", f"{low_} er {what}")
            if by_data and prev is not None and i is not None and i != prev:
                # sig, hvad data valgte: blæser og temperatur, og hvad det giver de rum, der mangler varme
                x_ = ladder[i]
                rooms_ = sorted(weights, key=lambda r: -weights[r])
                reason = (reason.replace("et trin op: næste temperatur på højeste blæser", "et trin op")
                          + f" → {x_.preset or x_.fan} på {_dk_txt(f'{x_.setpoint:.1f}')} °C: ca. {_dk_txt(f'{hh[i]:.2f}')} °C/t til "
                          + " og ".join(rooms_[:2]) + f" for {hw[i]:.0f} W")
            if not by_data and i is not None and ladder[i].preset == POWERFUL and (not margins or min(margins.values()) >= 0):
                # den faste stige: powerful kun, mens et rum er under gulvet – ellers højeste blæser på samme temperatur
                i, changed = i - 1, now
                reason = f"{reason} – ingen rum under gulvet: powerful slås fra"
            if reason.endswith("øverste trin") and sp_max >= top - 1e-6 and base + AIR_SPAN > top + 1e-6:
                # stigen er skåret af ved brugerens højeste setpunkt: sig det, så grænsen kan findes og flyttes
                reason += f" (stigens højeste setpunkt, {top:.1f} °C)"
            if prev is not None and i is not None:
                if i > prev and margins and min(margins.values()) < 0:
                    a["not_enough"] = names[min(prev, len(names) - 1)]
                elif i < prev and floor_i is not None and i < floor_i:
                    a["not_enough"] = None  # overskuddet blev ved: trinnet prøves igen
            if up_every:
                if prev is not None and i is not None and i > prev:
                    a["soft_tested"] = names[min(i, len(names) - 1)]  # trinnet under var ikke nok: dette trin er vist nødvendigt
                elif margins and min(margins.values()) >= 0:
                    a["soft_tested"] = None  # rummene er nået op: næste gang prøves fra midten igen
                if note := a.pop("soft_note", None):
                    reason = f"{note} – {reason}"
        else:
            i, changed, down_since = find(a.get("rung")), float(a.get("changed", 0.0)), None
            reason = "blokeret – slukket" if blocked else pause or "planen varmer ikke nu"
        a.update(on=bool((on and not blocked) or boost), step=i, changed=changed, down_since=down_since)
        if i is not None:
            a["rung"] = names[min(i, len(names) - 1)]  # trinnet huskes ved navn: stigen bygges om ved nat/dag og når føleren flytter
        if not a["on"]:
            a["soft_tested"] = a["not_enough"] = None  # ny start prøver fra midten igen
        if a["on"] and not boost and i is not None and margins and min(margins.values()) >= 0 and not pre and b and now - changed >= LEARN_HOLD:
            starts[b] = label(ladder[min(i, len(ladder) - 1)])
        # Det trin, der faktisk kører nu (matches på blæser og setpunkt), og forbruget pr. trin ud fra elmåleren
        act, wk = None, None
        if st is not None and st.state == "heat":
            nm = ("quiet" if (quiet and attrs.get("preset_mode") == "quiet")
                  else POWERFUL if attrs.get("preset_mode") == POWERFUL else attrs.get("fan_mode"))
            sp_a, cmd = _num(attrs.get("temperature")), a.get("cmd")
            if cmd and nm == cmd[0] and sp_a is not None and abs(sp_a - float(cmd[1])) < 0.01:
                act = cmd[2]  # det trin, stigen selv har sat – også når setpunktet siden er fulgt med føleren
            elif sp_a is not None and ref is not None:
                act = f"{nm} +{_lvl(round((sp_a - ref) / stp) * stp):.1f}"  # sat af andre: setpunktets afstand til føleren nu
            else:
                act = rel(nm, sp_a if sp_a is not None else sp_min)
            if nm and sp_a is not None and (sl_w := split_label(act)) is not None:
                # (0.89.1) forbruget læres pr. blæser og trinnets niveau – setpunktets afstand til føleren ved enheden, som
                # stigens trin selv er navngivet efter. Stigen flytter setpunkterne med føleren, så et fast setpunkt er ikke
                # det samme trin fra time til time (før: pr. blæser og setpunkt, 0.52.0)
                wk = w_key(str(nm), sl_w[1])
        if act != (a.get("act") or [None])[0]:
            a["act"] = [act, now]
        if wk != (a.get("wk") or [None])[0]:
            a["wk"] = [wk, now]
        # Hvor længe varmepumpen har kørt (0.50.1): den første time efter en start læres der ikke – opvarmningen efter et
        # stop er ikke sammenlignelig med drift (fx powerful på laveste temperatur målt til 810 W ved starterne efter rødt)
        if act is None:
            a["run_since"] = None
        elif not a.get("run_since"):
            a["run_since"] = now
        warm = bool(a.get("run_since")) and now - float(a["run_since"]) >= AIR_WARMUP_S
        e_eid = s.eid(CONF_ELECTRICITY)
        e_now = self._state_num(e_eid)
        unit = str((self.hass.states.get(e_eid).attributes if e_eid and self.hass.states.get(e_eid) else {}).get("unit_of_measurement") or "kWh")
        prev_e = a.get("e")
        df = s.eid(CONF_DEFROST)
        defrosting = bool(df and (x := self.hass.states.get(df)) and x.state == "on")
        if (prev_e and 600 <= now - prev_e[1] <= 1300 and not defrosting
                and (p_w is not None or (e_now is not None and prev_e[0] is not None and e_now >= prev_e[0]))):
            # Effektmåleren (W, snit af kvarteret) er præcis; energimåleren er grov (fx 0,1 kWh) og bruges kun uden den
            if p_w is not None:
                kwh, w_meas = p_w * (now - prev_e[1]) / 3.6e6, p_w
            else:
                kwh = (e_now - prev_e[0]) / (1000.0 if unit.lower() == "wh" else 1.0)
                w_meas = kwh * 3600 / (now - prev_e[1]) * 1000
            # Forbrug pr. blæser og setpunkt (0.52.0): når indstillingen har holdt et kvarter før målingen – også den første
            # time efter en start. 14 døgns målinger viste ingen fast forskel på den første time og senere, når trinnet har
            # holdt et kvarter; før blev de trin, stigen bruger lige efter rød, aldrig lært (de bruges kun i den første time)
            if (wk and len(prev_e) > 4 and prev_e[4] == wk and now - float(a["wk"][1]) >= W_SETTLE + (now - prev_e[1])
                    and w_meas > 50):
                wsp, wn = learn_w(a.get("wsp") or {}, wk, w_meas), w_count(a.get("wsp_n") or {}, wk)
                if b is not None:
                    kb = f"{wk}@{b}"
                    wsp, wn = learn_w(wsp, kb, w_meas), w_count(wn, kb)
                a["wsp"], a["wsp_n"] = wsp, wn
            # Virkning: rummenes temperaturændring ud over afkøling og opdrift, pr. kWh el (kun når trinnet har kørt længe)
            tp = a.get("tp") or {}
            if (act and prev_e[2] == act and kwh > 0.02 and warm and now - a["act"][1] >= EFF_HOLD + (now - prev_e[1])
                    and t_out is not None and (len(prev_e) < 4 or prev_e[3] == vkey)):
                gains = [room_gain(tp[r.name], r.t_now, (now - prev_e[1]) / 3600, t_out, r.cool_per_hk, r.free_per_h, r.neighbours)
                         for r in meas if r.name in tp]
                if gains:
                    g_, k_ = sum(gains) / len(gains), act + (prev_e[3] if len(prev_e) > 3 else "")
                    a["eff"] = eff_update(a.get("eff", {}), k_, g_, kwh)
                    if bkey:
                        a["eff"] = eff_update(a["eff"], k_ + bkey, g_, kwh)
                    # Pr. rum og blæser: grundlaget for at lære, hvilken blæser et fjernt rum har brug for
                    if (sl := split_label(act)) is not None:
                        re_ = a.setdefault("room_eff", {})
                        rs_ = a.setdefault("room_stats", {})
                        day = dt_util.as_local(dt_util.utc_from_timestamp(now)).date().toordinal()
                        for r_, gr in zip([r for r in meas if r.name in tp], gains):
                            re_[sl[0]] = eff_update(re_.get(sl[0], {}), r_.name, gr, kwh)
                            # med usikkerhed og døgn: det, stigen efter data må bygge på (``fan_facts``)
                            rs_[sl[0]] = stat_update(rs_.get(sl[0], {}), r_.name, gr, kwh, day, (now - prev_e[1]) / 3600)
        a["e"] = [e_now, now, act, vkey, wk] if (e_now is not None or p_w is not None) else None
        a["tp"] = {r.name: r.t_now for r in meas}
        w = a.get("w", {})
        cur = ladder[min(i, len(ladder) - 1)] if i is not None else None
        if shift:
            # Hold i rød: rummene er målt mod grænsen i røde timer, ikke mod gulvet
            reason = _dk_txt((reason or "").replace("under gulvet", f"under grænsen i røde timer (gulvet minus {shift:.1f} °C)"))
        if pre and margins and all(margins[r] + pre_m.get(r, 0.0) >= 0 for r in margins):
            # Rummene er over deres gulv, men under kravet før en blokering (gulv + forvarmning): sig det, som det er (0.44.0)
            reason = (reason or "").replace("rummene er under gulvet", "rummene mangler forvarmning før blokeringen").replace(
                "er under gulvet", "mangler forvarmning før blokeringen")
        # Ventilationens rum, der mangler varme, mens der er varmt nok ved enheden: sig, hvorfor der ikke skrues op for dem
        handed = sorted(n_ for n_ in at_unit if room_m[n_] < 0 <= seen_m[n_])
        if handed and not blocked:
            reason = (f"{reason or ''} – {' og '.join(handed)} mangler varme, men der er varmt nok ved enheden "
                      f"({t_of[at_unit[handed[0]]]:.1f} °C): ventilationens opgave")
        a["view"] = {"klima": clim, "trin": i, "mål_trin": tgt, "el_mål_w": round(el_now * 1000) if el_now else None, "nat": night, "maks_blæser": cap,
                     "min_blæser": fmin if fmin in fans else None, "prioritet": prio,
                     "styrer": bool(self.air_setting(s, AIR_SWITCH)), "grund": _dk_txt(reason),
                     # margen: rummenes egen (målt − gulv − forvarmning). ved_enheden: ventilationens rum, der måles ved
                     # enheden nu – luften dér minus (rummets krav + VENT_LIFT); det er den, stigen går efter for dem
                     "kører_nu": act, "blokering": blk, "forvarmning": pre or None, "margen": room_m or None,
                     "ved_enheden": {n_: {"rum": at_unit[n_], "margen": seen_m[n_], "kræver": via_req[n_]} for n_ in sorted(at_unit)} or None,
                     # (0.78.0) de rum, kilden varmer for (»Varmer for«) – de øvrige vises og læres, men kalder ikke på varme
                     "varmer_for": sorted(r.name for r in show if r.t_min > -50),
                     "ude_bånd": b,
                     # føleren ved enheden, som trinenes temperaturer måles fra, og stigens grænser
                     "føler": ref_name if ref is not None else None, "føler_temp": None if ref is None else round(ref, 1),
                     "laveste_under_føleren": below if ref is not None else None, "top": top, "laveste": sp_low,
                     # jævn drift (0.72.0): dybden (så langt under føleren stopper varmepumpen selv; antal stop bag tallet) og
                     # løftet (så meget varmere måler føleren ved enheden, mens den kører)
                     "stopper_selv_under_føleren": depth, "stop_målt": depth_n or None,
                     "løft_ved_enheden": self._air_lift(a, ref_eid) or None,
                     "top_entitet_valg": self.air_setting(s, AIR_SP_TOP),
                     # det trin, der senest viste sig ikke at være nok (prøves ikke igen med det samme)
                     "ikke_nok": find(a.get("not_enough")) if a.get("on") else None,
                     # forbrug: trinnets egne målinger pr. blæser og setpunkt (w_kilde »trin«, ellers ikke målt endnu) og hvor mange;
                     # w_brugt: det tal, stigen efter data regner med, når samme blæser på en højere temperatur er målt lavere (puljet)
                     # virkning_kilde: »trin« (egne målinger), »delt« (samme temperatur med andre blæsere) eller »skøn« (mellem temperaturer)
                     # niveau: setpunktets afstand til føleren ved enheden (det, trinnet beder varmepumpen om)
                     "trin_liste": [{"trin": k, "blæser": x.preset or x.fan, "setpunkt": x.setpoint, "niveau": rungs[k][1],
                                     "w": None if wl[k][0] is None else round(wl[k][0]), "w_kilde": wl[k][1], "w_målinger": wl3[k][2],
                                     **({"w_brugt": round(mw[k])} if by_data and mw[k] is not None and wl[k][0] is not None
                                        and round(mw[k]) != round(wl[k][0]) else {}),
                                     "grader_pr_kwh_el": None if el_[k][0] is None else round(el_[k][0], 3), "virkning_kilde": el_[k][1],
                                     "målinger": el_[k][2], **({"varme_c_t": round(hh[k], 3)} if by_data else {})}
                                    for k, x in enumerate(ladder)],
                     # stigen efter data (0.50.0): de rum, trinene er sorteret efter (vægt), og hvor mange trin der er fravalgt
                     "efter_data": ({"rum": {r: round(v, 2) for r, v in weights.items()}, "trin_i_alt": n_all,
                                     "fravalgt": n_all - len(ladder),
                                     # den sikre forskel mellem bedste og dårligste blæser pr. rum (°C pr. driftstime)
                                     "forskel": {r: v for r, v in spread.items() if v > 1e-9}} if by_data else None),
                     "venter_på_data": data_wait,
                     "rum_pr_blæser": self._room_fan_view(a.get("room_eff") or {}, room_stats, order),
                     # (0.100.5) hvilken blæser når ud til hvert rum, varmepumpen selv varmer? Rummet ved enheden er ikke med (dér
                     # bliver varmen på lav blæser), og ventilationens rum heller ikke: de vælger ikke blæseren
                     "luftstrøm": {r.name: x for r in meas if r.name not in {*near, *via_of} and (x := air_reach(room_stats, r.name))} or None,
                     "ventilation": None if vent is None else ("til" if vent else "fra"),
                     "ventilation_entitet": s.conf.get(CONF_ASSIST), "ventilation_hastighed_entitet": s.conf.get(CONF_ASSIST_SPEED),
                     "ventilation_virkning_pct": self._vent_effect(a.get("eff", {})),
                     "ventilation_virkning": self._vent_fit_view(s, a.get("vent_fit")),
                     "starttrin": dict(starts), "skiftet": _ts_local_iso(changed) if changed else None,
                     # afrimninger det seneste døgn, læst af el-effekten (ingen afrimningsføler på luft-luft)
                     **({"afrimninger_24t": df_["n"], "seneste_afrimning": _ts_local_iso(df_["last"]) if df_.get("last") else None,
                         "afrimninger": [{"start": _ts_local_iso(x), "min": round((y - x) / 60), "laveste_w": z} for x, y, z in df_.get("list") or []]}
                        if (df_ := a.get("defrost")) else {})}
        out: dict[str, Any] = {"step": i}
        a["view"]["løftet_til_laveste"] = None
        if a["on"] and cur is not None:
            sp_out = cur.setpoint
            if sp_low is not None and sp_out < sp_low:
                # Trinnets eget setpunkt ligger under stigens laveste (føleren ved enheden er kold, fx efter en lang
                # blokering): setpunktet holdes på det laveste. Trinnet er det samme; når føleren er nået op, tager
                # trinnets eget setpunkt over.
                sp_out = sp_low
                a["view"]["løftet_til_laveste"] = sp_low
                a["view"]["grund"] = f"{a['view']['grund']} – setpunktet holdes på stigens laveste setpunkt ({_dk_txt(f'{sp_low:.1f}')} °C)"
            out.update(setpoint=sp_out, fan_mode=cur.fan, preset=cur.preset)
            # det, stigen har sat: sådan kendes trinnet igen på klimaentiteten ved næste kvarter (navnet er det, der
            # faktisk køres – også når setpunktet er løftet til gulvet)
            a["cmd"] = [cur.preset or cur.fan, sp_out, rel(cur.preset or cur.fan, sp_out)]
        # Ventilationen, der fordeler varmen (fx fra gangen ind i værelserne): kører, når et af dens rum skal bruge varme –
        # under gulvet (plus forvarmning før en blokering), stopper først 0,3 °C over (0,5 °C mens planen forvarmer) – og
        # føleren ved enheden er varmere end det koldeste af dem (1 °C for at starte, 0,5 °C for at blive ved). Hastigheden
        # efter behov ud fra den lærte virkning (0.74.0, ``_vent_speed``), højst brugerens højeste for kildens nat/dag.
        # Blokeret: kører videre på den varme, der er ved enheden (kan slås fra – så slukket, undtagen »Jeg fryser«).
        # Skifter højst hvert AIR_VENT_HOLD sek.
        if s.conf.get(CONF_ASSIST):
            out["vent"] = self._vent_decide(s, a, show, pre, blocked, boost, night,
                                            ref if ref is not None else _num(attrs.get("current_temperature")), now, t_out)
            a["view"]["ventilation_styring"] = out["vent"]
        presets = attrs.get("preset_modes") or []
        if boost:
            out.update(on=True, preset="powerful" if "powerful" in presets else out.get("preset"))
        a["view"]["jeg_fryser"] = boost
        return out

    @staticmethod
    def _room_fan_view(room_eff: dict[str, dict[str, list[float]]],
                       stats: dict[str, dict[str, list[float]]] | None = None, order: Sequence[str] = ()) -> dict[str, dict[str, Any]] | None:
        """Rummenes varme pr. kWh el for hver blæser – så det kan ses, om et fjernt rum får del i varmen. Med statistikken
        (0.50.1): middel, usikkerhed (± 2 standardfejl), kvarterer og døgn – det, stigen må bygge på (se ``fan_facts``).
        Ellers de løbende tal (°C pr. kWh el og antal kvarterer). ``order``: blæserne fra lav til høj."""
        if stats:
            out: dict[str, dict[str, Any]] = {}
            for fan, rooms in sorted(stats.items(), key=lambda x: order.index(x[0]) if x[0] in order else -1):
                for room, v in rooms.items():
                    if (r := stat_mean_se(v)) is not None:
                        t = stat_per_hour(v)
                        out.setdefault(fan, {})[room] = {"grader_pr_kwh_el": round(r[0], 3), "usikkerhed": round(2 * r[1], 3),
                                                          "målinger": r[2], "døgn": r[3],
                                                          **({"grader_pr_time": round(t[0], 3), "usikkerhed_t": round(2 * t[1], 3),
                                                              "kwh_pr_time": round(t[2], 2)} if t else {})}
            return out or None
        out = {fan: {room: {"grader_pr_kwh_el": round(v[0] / v[1], 3), "målinger": int(v[2])} for room, v in rooms.items() if v[1] > 0}
               for fan, rooms in room_eff.items()}
        return {k: v for k, v in out.items() if v} or None

    @staticmethod
    def _vent_effect(eff: dict[str, list[float]]) -> float | None:
        """Hvor meget mere varme rummene får pr. kWh el med ventilationen kørende (%), over trin målt begge veje."""
        ratios = []
        for k in eff:
            if k.endswith("|vent til"):
                base = k[: -len("|vent til")]
                on, off = eff_per_kwh(eff, k), eff_per_kwh(eff, base + "|vent fra")
                if on is not None and off is not None and off > 0:
                    ratios.append(on / off)
        return round((sum(ratios) / len(ratios) - 1) * 100) if ratios else None

    def _capacity_sync(self, s: SourceState, start: float, end: float) -> tuple[dict[int, float], dict[int, float]]:
        """El (kWh) og udetemperatur time for time af timestatistikken: effektmålerens middel, ellers energimålerens stigning
        (den er ofte for grov til en enkelt time)."""
        power, energy, out = s.conf.get(CONF_EL_POWER), s.eid(CONF_ELECTRICITY), self._id(CONF_OUTDOOR)
        a, b = dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end)
        col = lambda st, eid, k, f: {int(_ts(x["start"])): v / f for x in st.get(eid or "") or [] if (v := _num(x.get(k))) is not None}  # noqa: E731
        mean = statistics_during_period(self.hass, a, b, {x for x in (power, out) if x}, "hour", {"power": "W", "temperature": "°C"}, {"mean"})
        el = col(mean, power, "mean", 1000.0)
        if not el and energy:
            el = col(statistics_during_period(self.hass, a, b, {energy}, "hour", {"energy": "kWh"}, {"change"}), energy, "change", 1.0)
        return el, col(mean, out, "mean", 1.0)

    async def _capacity_learn(self, s: SourceState, now: float) -> None:
        """Kildens hele driftstimer (0.100.0) – læses af statistikken et par gange i døgnet og lægges til de gemte."""
        a = self.air.setdefault(s.sid, {})
        had = a.get("evne") or {}
        if now - float(had.get("t") or 0.0) < AIR_CAP_EVERY:
            return
        end = now // 3600 * 3600
        el, out = await get_instance(self.hass).async_add_executor_job(self._capacity_sync, s, end - AIR_CAP_DAYS * 86400, end)
        on = {int(k): float(m) for k, v in s.collected.items() if (m := _num((v.get("c") or {}).get("on"))) is not None}
        asked = {int(k): float(p) for k, v in self.ledger["h"].items() if (p := _num(((v.get("s") or {}).get(s.sid) or {}).get("p"))) is not None}
        a["evne"] = {"t": round(now), "rows": capacity.merge(had.get("rows") or [], capacity.full_hours(on, el, out, asked))}

    def _power_mean_sync(self, eid: str, start: float, end: float) -> float | None:
        """Snit af eleffekten (W) i perioden fra 5-minutters statistik."""
        st = statistics_during_period(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), {eid}, "5minute",
                                      None, {"mean"})
        vals = [v for x in st.get(eid, []) if (v := _num(x.get("mean"))) is not None]
        return sum(vals) / len(vals) if vals else None

    async def _calendar_spans(self, start: float, end: float) -> list[tuple[float, float, str]]:
        """Tiltags-kalenderens begivenheder i perioden: (start, slut, tekst med små bogstaver)."""
        cal = self._id(CONF_MEASURES_CALENDAR)
        if not cal:
            return []
        try:
            resp = await self.hass.services.async_call(
                "calendar", "get_events", {"start_date_time": dt_util.utc_from_timestamp(start), "end_date_time": dt_util.utc_from_timestamp(end)},
                target={"entity_id": cal}, blocking=True, return_response=True)
        except Exception:  # noqa: BLE001
            return []
        out = []
        for ev in ((resp or {}).get(cal) or {}).get("events") or []:
            a, b = dt_util.parse_datetime(str(ev.get("start"))), dt_util.parse_datetime(str(ev.get("end")))
            if a is None:  # heldags: hele døgnet
                d = dt_util.parse_date(str(ev.get("start")))
                a = datetime.combine(d, datetime.min.time(), dt_util.get_default_time_zone()) if d else None
                b = a + timedelta(days=1) if a else None
            if a is not None and b is not None:
                out.append((a.timestamp(), b.timestamp(), f"{ev.get('summary') or ''} {ev.get('description') or ''}".lower()))
        return out

    async def _learn_skip_windows(self, start: float, end: float) -> list[tuple[float, float]]:
        """Perioder, læringen skal springe over: begivenheder i tiltags-kalenderen med »ignorer« (fx en dørtest)."""
        return [(a, b) for a, b, text in await self._calendar_spans(start, end) if any(w in text for w in LEARN_IGNORE_WORDS)]

    async def _vent_learn(self, s: SourceState, now: float) -> None:
        """Lær ventilationens virkning i dens rum af historikken (0.74.0, se ``_vent_fit_sync``): højst ``AIR_VENT_FIT_DAYS`` døgn
        tilbage, og kun efter den seneste ændring af ventilationen i tiltags-kalenderen (en begivenhed med et af ``VENT_WORDS`` –
        fx at ventilatoren er vendt: det, der er målt før, gælder ikke længere). Perioder med »ignorer« springes over."""
        a = self.air.setdefault(s.sid, {})
        prev = a.get("vent_fit") or {}
        vent, out_eid, ref_eid = s.conf.get(CONF_ASSIST), self._id(CONF_OUTDOOR), self._air_ref(s)[2]
        names = {x.strip() for x in str(self.air_setting(s, AIR_VENT_ROOMS) or "").split("+") if x.strip()}
        rooms = [m for m in self._air_rooms_meta(s) if m["navn"] in names and m["e"] != ref_eid]
        if not (vent and out_eid and ref_eid and rooms):
            a["vent_fit"] = {"t": round(now), "rum": {}, "note": "kræver en føler i rummet ved enheden, en udeføler og rummenes model"}
            return
        start = now - AIR_VENT_FIT_DAYS * 86400
        spans = await self._calendar_spans(start, now)
        skip = [(x, y) for x, y, text in spans if any(w in text for w in LEARN_IGNORE_WORDS)] + self.quiet_spans([ref_eid, *(m["e"] for m in rooms)])
        changed = max((y for _x, y, text in spans if any(w in text for w in VENT_WORDS) and not any(w in text for w in LEARN_IGNORE_WORDS)),
                      default=None)
        if changed is not None:
            start = max(start, min(changed, now))
        try:
            fit = await get_instance(self.hass).async_add_executor_job(
                self._vent_fit_sync, rooms, ref_eid, out_eid, vent, s.conf.get(CONF_ASSIST_SPEED), start, now, skip)
        except Exception:  # noqa: BLE001 – læringen må aldrig vælte planen: behold det gamle og prøv igen senere
            _LOGGER.exception("%s: ventilationens virkning kunne ikke læres fra historikken", s.name)
            fit = {**prev, "t": round(now)}
        fit["ændret"] = None if changed is None else round(changed)
        a["vent_fit"] = fit

    def _vent_fit_sync(self, rooms: list[dict[str, Any]], ref_eid: str, out_eid: str, vent: str, vent_speed: str | None,
                       start: float, end: float, skip: list[tuple[float, float]]) -> dict[str, Any]:
        """Ventilationens virkning i hvert af dens rum, af historikken (se ``vent_fit``): hastigheden (0 = slukket), forskellen
        mellem luften ved enheden og rummet, og det, rummet gjorde ud over rummodellens forudsigelse uden ventilation (afkøling
        mod ude, gratis varme, naborum).

        En måling er en periode med uændret hastighed: fra hvert skift (plus ``AIR_VENT_FIT_SETTLE`` sekunder) til det næste,
        delt i lige store stykker på højst ``AIR_VENT_FIT_WINDOW_MAX`` og mindst ``AIR_VENT_FIT_WINDOW`` sekunder. De lægges
        altså efter skiftene, ikke efter uret: styringen skifter et par minutter inde i hvert kvarter, og med faste kvarterer
        ville hvert skift koste en måling – og et skift i hvert kvarter dem alle. Temperaturerne er tidsvægtede snit over
        målingen (luften ved enheden svinger med varmepumpens drift), rummets ændring er forskellen mellem dens ender.
        Uden udluftning (rummet falder > AIR_EFF_AIRING_DROP på et kvarter) og uden for perioder med »ignorer«.

        0.77.0: den første time efter, at ventilationen er startet eller stoppet, måles for sig (``vent_spring``): dér kan
        rummets føler springe, fordi luften i rummet røres rundt – det er hverken udluftning eller den jævne virkning. Og
        døren: de seneste målinger (det korteste af ``AIR_VENT_NOW_WINDOWS`` med målinger nok) giver koblingen uden ventilation, som den er nu (``vent_now``).
        Giver {t, fra, rum: {navn: fit}, målinger, skift …}."""
        import bisect

        utc = dt_util.utc_from_timestamp
        ents = list(dict.fromkeys([m["e"] for m in rooms] + [n for m in rooms for _, n in m["nb"]]
                                  + [x for x in (out_eid, vent, vent_speed, ref_eid) if x]))
        res = history.get_significant_states(self.hass, utc(start), utc(end), ents, include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        ser = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ents}
        tix = {e: [t for t, _ in v] for e, v in ser.items()}

        def raw(e: str | None, t: float) -> Any:
            if not e:
                return None
            i = bisect.bisect_right(tix.get(e, []), t) - 1
            return ser[e][i][1] if i >= 0 else None

        def num(e: str | None, t: float) -> float | None:
            return _num(raw(e, t))

        def mean(e: str | None, a: float, b: float) -> float | None:
            """Tidsvægtet snit over [a, b]: den senest meldte værdi gælder, til den næste kommer."""
            cur = num(e, a)
            if cur is None or not e or b <= a:
                return None
            tt, tot, t = tix[e], 0.0, a
            i = bisect.bisect_right(tt, a)
            while i < len(tt) and tt[i] < b:
                tot += cur * (tt[i] - t)
                t = tt[i]
                if (x := _num(ser[e][i][1])) is not None:
                    cur = x
                i += 1
            return (tot + cur * (b - t)) / (b - a)

        def speed(t: float) -> float | None:
            z = raw(vent, t)
            if z is None or z in ("unknown", "unavailable"):
                return None
            if str(z).lower() in ("off", "fra", "0", "false", "slukket"):
                return 0.0
            return num(vent_speed, t) if vent_speed else 1.0

        # perioder med uændret hastighed (tilstand + hastighed): (fra, til, hastighed)
        segs: list[tuple[float, float, float | None]] = []
        t0, v0 = start, speed(start)
        for t in sorted({t for e in (vent, vent_speed) if e for t in tix.get(e, []) if start < t < end}):
            if (v := speed(t)) != v0:
                segs.append((t0, t, v0))
                t0, v0 = t, v
        segs.append((t0, end, v0))
        # start og stop (slukket ↔ kører): tidspunkt og retning (+1 = start)
        flips = [(b0, 1.0 if v > 0 else -1.0) for (_p0, _p1, pv), (b0, _b1, v) in zip(segs, segs[1:])
                 if pv is not None and v is not None and (pv > 0) != (v > 0)]
        # … og store hastighedsskift, mens den kører (0.78.0): tidspunkt → (Δtænd, Δhastighed) for alle springets hændelser
        dv_min = max(2.0, AIR_VENT_SPRING_DV * max((v for _a, _b, v in segs if v), default=0.0))
        moves = {b0: ((1.0 if v > 0 else -1.0) if (pv > 0) != (v > 0) else 0.0, v - pv)
                 for (_p0, _p1, pv), (b0, _b1, v) in zip(segs, segs[1:])
                 if pv is not None and v is not None and ((pv > 0) != (v > 0) or abs(v - pv) >= dv_min)}
        marks = sorted(moves)
        samples: dict[str, list[tuple[float, float, float, float]]] = {m["navn"]: [] for m in rooms}  # (hastighed, forskel × tid, rest, start)
        jumps: dict[str, dict[float, list[tuple[float, float, float, float]]]] = {m["navn"]: {} for m in rooms}  # … pr. start/stop, med timer
        stat = {"målinger": 0, "skift": len(segs) - 1, "udluftning": 0, "ignoreret": 0, "mangler": 0, "start_stop": len(flips),
                "hastighedsskift": len(moves) - len(flips)}
        for a0, a1, v in segs:
            span = a1 - a0 - AIR_VENT_FIT_SETTLE
            if v is None or span < AIR_VENT_FIT_WINDOW:
                continue
            n = math.ceil(span / AIR_VENT_FIT_WINDOW_MAX - 1e-9)
            w = span / n
            sub = w / math.ceil(w / 900 - 1e-9)  # udluftning ses på et kvarter ad gangen
            for j in range(n):
                t = a0 + AIR_VENT_FIT_SETTLE + j * w
                t1 = t + w
                stat["målinger"] += 1
                if any(x <= t1 and y >= t for x, y in skip):
                    stat["ignoreret"] += 1
                    continue
                g, t_out = mean(ref_eid, t, t1), mean(out_eid, t, t1)
                mi = bisect.bisect_right(marks, t) - 1
                flip = (marks[mi],) if mi >= 0 else None
                jump = flip is not None and t - flip[0] < AIR_VENT_SPRING_S  # den første time efter et start/stop eller et stort skift
                for m in rooms:
                    a_, b_, mid = num(m["e"], t), num(m["e"], t1), mean(m["e"], t, t1)
                    if None in (a_, b_, mid, g, t_out):
                        stat["mangler"] += 1
                        continue
                    if not jump:  # et fald lige efter et start er ventilationens eget værk, ikke udluftning
                        u = t
                        while u < t1 - 1 and (num(m["e"], u + sub) or 0.0) - (num(m["e"], u) or 0.0) >= -AIR_EFF_AIRING_DROP:
                            u += sub
                        if u < t1 - 1:
                            stat["udluftning"] += 1
                            continue
                    nb = [(kk, g if e == ref_eid else x) for kk, e in m["nb"] if (x := mean(e, t, t1)) is not None]
                    y = room_gain(mid, mid + (b_ - a_), w / 3600.0, t_out, m["cool"], m["free"], nb)
                    if jump and flip is not None:
                        jumps[m["navn"]].setdefault(flip[0], []).append((v, (g - mid) * w / 3600.0, y, w / 3600.0))
                    else:
                        samples[m["navn"]].append((v, (g - mid) * w / 3600.0, y, t))
        fits: dict[str, dict[str, Any]] = {}
        way = dict(flips)
        for n, rows in samples.items():
            f = vent_fit([(v, d, y) for v, d, y, _t in rows])
            if f is None:
                continue
            # døren nu: de seneste timers målinger alene
            nu = vent_now_recent(rows, end, AIR_VENT_NOW_WINDOWS, f["k"], AIR_VENT_NOW_MIN_N, AIR_VENT_NOW_MIN_DD)
            if nu is not None:
                f.update(l_nu=round(nu[0], 4), se_l_nu=round(nu[1], 4), n_nu=nu[2])
                # … og den bruges, når de seneste timer sikkert afviger fra hele periodens (mindst 2 standardfejl): døren er
                # åbnet eller lukket siden. Ellers gælder hele periodens tal – det er målt på flere målinger og er mere præcist
                if abs(nu[0] - f["l"]) >= 2 * (nu[1] ** 2 + f["se_l"] ** 2) ** 0.5:
                    f["l_brug"] = f["l_nu"]
            # springet: det, føleren gjorde i den første time efter hvert start (og det modsatte efter hvert stop), ud over den
            # jævne virkning – kun start/stop, hvor mindst den halve time er målt
            got = {ft: sum(y - (f["l"] + f["k"] * v) * d for v, d, y, _h in js) for ft, js in jumps[n].items()
                   if sum(h for _v, _d, _y, h in js) * 3600.0 >= AIR_VENT_SPRING_S / 2}
            sp = vent_spring([way[ft] * j for ft, j in got.items() if ft in way], AIR_VENT_SPRING_MIN)
            if sp is not None:
                f.update(sp)
            # … og i to dele, når hændelserne kan skille dem ad (0.78.0): tænd/sluk for sig, hastighedstrin for sig – så tæller
            # nattens og dagens hastighedsskift med, uden at trække et start/stop-spring mod nul
            parts = vent_spring_parts([(moves[ft][0], moves[ft][1], j) for ft, j in got.items()])
            if parts is not None:
                f.update(parts)
            fits[n] = f
        return {"t": round(end), "fra": round(start), **stat, "rum": fits}

    def _vent_fit_view(self, s: SourceState, fit: dict[str, Any] | None) -> dict[str, Any] | None:
        """Den lærte virkning til kortet: pr. rum koblingen til luften ved enheden uden ventilation og pr. hastighedstrin (pr. time
        pr. °C forskel), usikkerheden (± 2 standardfejl), målinger, og om tallet er sikkert nok til at blive brugt."""
        if not fit:
            return None
        ref_eid = self._air_ref(s)[2]
        meta = {m["navn"]: m for m in self._air_rooms_meta(s)}
        rooms = {}
        for n, f in (fit.get("rum") or {}).items():
            nb = sum(k for k, e in (meta.get(n) or {}).get("nb", []) if e == ref_eid)
            now_k = max(0.0, nb + f.get("l_brug", f["l"]))
            rooms[n] = {"pr_trin": f["k"], "usikkerhed": round(2 * f["se_k"], 5), "uden_ventilation": round(max(0.0, nb + f["l"]), 4),
                        "målinger": f["n"], "målinger_til": f["n_til"], "sikker": vent_fit_ok(f, AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE),
                        "tilstand": vent_state(f, AIR_VENT_FIT_MIN_N, AIR_VENT_FIT_SE),
                        # Døren (0.77.0): koblingen til luften ved enheden uden ventilation de seneste timer, mod rummodellens
                        # (lært over uger). Under det halve: lukket. Mindst som rummodellens: åben. Ellers på klem
                        "kobling_nu": round(now_k, 4), "kobling_normal": round(nb, 4), "dør_ændret": "l_brug" in f,
                        "dør": None if nb <= 0 else "lukket" if now_k < nb / 2 else "åben" if now_k >= nb else "på klem",
                        # springet ved en start på den højeste tilladte hastighed om dagen (0.78.0: tænd/sluk + pr. trin)
                        "spring": (sp := spring_at(f, _num(self.air_setting(s, AIR_VENT_DAY)), AIR_VENT_SPRING_MIN))[0],
                        "spring_antal": f.get("spring_n"), "spring_sikker": sp[1],
                        "spring_tænd": f.get("spring_a"), "spring_pr_trin": f.get("spring_b")}
        return {"siden": _ts_local_iso(fit["fra"]) if fit.get("fra") else None, "beregnet": _ts_local_iso(fit["t"]) if fit.get("t") else None,
                "ændret_i_kalenderen": _ts_local_iso(fit["ændret"]) if fit.get("ændret") else None, "rum": rooms or None,
                "note": fit.get("note")}

    def _air_rooms_meta(self, s: SourceState) -> list[dict[str, Any]]:
        """Kildens rum med gulv og model til læring fra historikken (afkøling, gratis varme, naborum som entiteter)."""
        out = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s or not r["in_plan"]:
                continue
            t_min = self.room_floor(r)
            fitd = self.rooms.get(r["key"]) or {}
            ex = fitd.get("extra") or {}
            if t_min is None or fitd.get("value") is None:
                continue
            nbs = []
            for nb_name, nb in (ex.get("neighbours") or {}).items():
                if nb_eid := next((n for n in r.get("neighbours") or [] if self._label(n) == nb_name), None):
                    nbs.append((float(nb.get("per_h_k") or 0.0), nb_eid))
            out.append({"navn": r["name"] or r["key"], "e": r["key"], "gulv": t_min, "cool": float(fitd["value"]) / 20,
                        "free": float(ex.get("free_heat_k_per_day") or 0.0) / 24, "nb": nbs})
        return out

    def _air_eff_backfill_sync(self, clim: str, peid: str, rooms: list[dict[str, Any]], ref_eid: str | None, stp: float,
                               out_eid: str | None,
                               vent: str | None, vent_speed: str | None, df: str | None, start: float, end: float,
                               skip: list[tuple[float, float]], ctl: str | None = None,
                               fans: list[str] | None = None) -> tuple[dict[str, list[float]], dict[str, Any], dict[str, dict[str, list[float]]]]:
        """Virkning pr. trin (°C pr. kWh el) fra historikken – samme beregning som den løbende læring: kvarterer, hvor
        trinnet har kørt mindst EFF_HOLD, rummenes stigning ud over afkøling, gratis varme og naborum pr. kWh el.
        Stramme filtre, så der ikke læres forkert: varmepumpen varmer (> 100 W), ingen afrimning (fra 10 min. før til
        15 min. efter), ingen udluftning (et rum falder > AIR_EFF_AIRING_DROP på et kvarter), ventilationen skifter ikke,
        perioder med »ignorer« i kalenderen springes over, og målinger, der stikker voldsomt ud for samme rum og trin,
        kasseres (median ± 3 × MAD). Kun kvarterer, hvor stigen selv styrede (``ctl``: »Varmemodel styrer« til) og
        blæseren stod på et af stigens trin (``fans``; fx ikke »Auto«) – data fra en anden styring er ikke stigens trin.
        0.50.1: powerful er sit eget trin (før talt som blæseren under den), den første time efter en start bruges ikke
        (opvarmningen er ikke sammenlignelig), og rummenes varme pr. blæser samles med usikkerhed og døgn (``stat_update``).
        Giver (virkning, oversigt, rummenes varme pr. blæser)."""
        import bisect
        from statistics import median as _med

        utc = dt_util.utc_from_timestamp
        ents = list(dict.fromkeys([clim] + [m["e"] for m in rooms] + [n for m in rooms for _, n in m["nb"]]
                                  + [x for x in (out_eid, vent, vent_speed, df, ctl, ref_eid) if x]))
        res = history.get_significant_states(self.hass, utc(start), utc(end), ents, include_start_time_state=True,
                                             significant_changes_only=False)
        ser = {e: [(z.last_updated.timestamp(), z) for z in res.get(e, [])] for e in ents}
        tix = {e: [t for t, _ in v] for e, v in ser.items()}

        def at(e: str | None, t: float) -> Any:
            if not e:
                return None
            i = bisect.bisect_right(tix.get(e, []), t) - 1
            return ser[e][i][1] if i >= 0 else None

        def num(e: str | None, t: float) -> float | None:
            z = at(e, t)
            return _num(z.state) if z is not None else None

        # Trinnet (samme navne som stigen: blæser/forudindstilling + setpunktets afstand til føleren ved enheden – et rums
        # føler, ellers klimaentitetens egen temperatur) og hvornår det skiftede
        changes: list[tuple[float, str | None]] = []
        for t, z in ser.get(clim, []):
            atr = z.attributes or {}
            sp = _num(atr.get("temperature"))
            lab = None
            pm = atr.get("preset_mode")
            name = "quiet" if pm == "quiet" else POWERFUL if pm == POWERFUL else atr.get("fan_mode")
            rf = num(ref_eid, t) if ref_eid else _num(atr.get("current_temperature"))
            if (z.state == "heat" and sp is not None and rf is not None
                    and (fans is None or name in ("quiet", POWERFUL) or name in fans)):
                lab = f"{name} +{_lvl(round((sp - rf) / stp) * stp):.1f}"
            if not changes or changes[-1][1] != lab:
                changes.append((t, lab))
        cht = [t for t, _ in changes]
        # starterne: fra slukket (intet trin) til et trin – den første time efter bruges ikke
        run_starts = [t for (t, lab), (_t0, lab0) in zip(changes[1:], changes) if lab0 is None and lab is not None]

        def step(t: float) -> tuple[str | None, float]:
            i = bisect.bisect_right(cht, t) - 1
            return (changes[i][1], changes[i][0]) if i >= 0 else (None, t)

        df_on = [t for t, z in ser.get(df, []) if z.state == "on"] if df else []
        df_off = [t for t, z in ser.get(df, []) if z.state == "off"] if df else []

        def vent_on(t: float) -> bool | None:
            z = at(vent, t)
            if z is None or z.state in ("unknown", "unavailable"):
                return None
            on = z.state.lower() not in ("off", "fra", "0", "false", "slukket")
            if on and vent_speed:
                v = num(vent_speed, t)
                on = v is not None and v > 0
            return on

        st = statistics_during_period(self.hass, utc(start), utc(end), {peid}, "5minute", None, {"mean"})
        pw = {int(_ts(x["start"])): _num(x.get("mean")) for x in st.get(peid, [])}
        segs: list[dict[str, Any]] = []
        stat = {"kvarterer": 0, "afrimning": 0, "udluftning": 0, "ventilation": 0, "ignoreret": 0, "for_kort": 0, "anden_styring": 0,
                "opvarmning": 0}
        t = float(int(start // 900 * 900) + 3600)
        while t + 900 <= end:
            lab, since = step(t)
            lab2, _ = step(t + 899)
            if lab is None or lab2 != lab:
                t += 900
                continue
            stat["kvarterer"] += 1
            c0, c1 = (at(ctl, t), at(ctl, t + 899)) if ctl else (None, None)
            if ctl and not (c0 is not None and c1 is not None and c0.state == "on" and c1.state == "on"):
                stat["anden_styring"] += 1
            elif t - since < EFF_HOLD:
                stat["for_kort"] += 1
            elif (k_ := bisect.bisect_right(run_starts, t) - 1) >= 0 and t - run_starts[k_] < AIR_WARMUP_S:
                stat["opvarmning"] += 1
            elif any(a <= t + 900 and b >= t for a, b in skip):
                stat["ignoreret"] += 1
            elif any(t - 600 <= x <= t + 900 for x in df_on) or any(t - 900 <= x <= t for x in df_off):
                stat["afrimning"] += 1
            else:
                w = [pw.get(int(t + k * 300)) for k in range(3)]
                v0, v1 = vent_on(t), vent_on(t + 899)
                if v0 != v1:
                    stat["ventilation"] += 1
                elif None not in w and min(w) > 100 and (t_out := num(out_eid, t)) is not None:
                    gains, drops = {}, False
                    for m in rooms:
                        a_, b_ = num(m["e"], t), num(m["e"], t + 900)
                        if a_ is None or b_ is None:
                            continue
                        if b_ - a_ < -AIR_EFF_AIRING_DROP:
                            drops = True
                            break
                        nb = [(k, x) for k, e in m["nb"] if (x := num(e, t)) is not None]
                        gains[m["navn"]] = room_gain(a_, b_, 0.25, t_out, m["cool"], m["free"], nb)
                    if drops:
                        stat["udluftning"] += 1
                    elif gains:
                        vk = "" if v0 is None else ("|vent til" if v0 else "|vent fra")
                        segs.append({"t": t, "lab": lab, "vk": vk, "b": band(t_out), "g": gains, "kwh": sum(w) / 3 * 0.25 / 1000})
            t += 900
        # Udskud pr. rum og trin: median ± 3 × MAD (mindst 0,02 °C pr. kWh) – fx et rum med lukket dør
        by: dict[tuple[str, str], list[float]] = {}
        for x in segs:
            for r, g in x["g"].items():
                by.setdefault((r, x["lab"]), []).append(g / x["kwh"])
        lim: dict[tuple[str, str], tuple[float, float]] = {}
        for k, v in by.items():
            if len(v) >= 6:
                md = _med(v)
                lim[k] = (md, 3 * max(_med([abs(y - md) for y in v]), 0.02))
        eff: dict[str, list[float]] = {}
        rstats: dict[str, dict[str, list[float]]] = {}
        kept = outl = 0
        for x in segs:
            if any(abs(g / x["kwh"] - lim[(r, x["lab"])][0]) > lim[(r, x["lab"])][1]
                   for r, g in x["g"].items() if (r, x["lab"]) in lim):
                outl += 1
                continue
            g = sum(x["g"].values()) / len(x["g"])
            k = x["lab"] + x["vk"]
            eff = eff_update(eff, k, g, x["kwh"])
            if x["b"] is not None:
                eff = eff_update(eff, k + f"@{x['b']}", g, x["kwh"])
            if (sl := split_label(x["lab"])) is not None:
                day = dt_util.as_local(utc(x["t"])).date().toordinal()
                for r, gr in x["g"].items():
                    rstats[sl[0]] = stat_update(rstats.get(sl[0], {}), r, gr, x["kwh"], day)
            kept += 1
        stat.update(brugt=kept, udskud=outl, trin=sorted({x["lab"] for x in segs}))
        return eff, stat, rstats

    async def async_air_relearn(self, s: SourceState | None = None) -> None:
        """Lær stigens virkning pr. trin forfra fra historikken (de seneste AIR_EFF_BACKFILL_DAYS døgn)."""
        for src in ([s] if s else [x for x in self.sources.values() if self.air_climate(x)]):
            clim, peid = self.air_climate(src), src.conf.get(CONF_EL_POWER)
            if not clim or not peid:
                continue
            a = self.air.setdefault(src.sid, {})
            rooms = self._air_rooms_meta(src)
            cst = self.hass.states.get(clim)
            atr = cst.attributes if cst else {}
            stp = float(atr.get("target_temp_step") or 0.5)
            ref_eid = self._air_ref(src, atr)[2]
            now = time.time()
            start = now - AIR_EFF_BACKFILL_DAYS * 86400
            skip = await self._learn_skip_windows(start, now) + self.quiet_spans([ref_eid, *(m["e"] for m in rooms)])
            # Kun stigens egne kvarterer: »Varmemodel styrer« for kilden til, og blæseren på et af stigens trin
            from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

            ctl = er.async_get(self.hass).async_get_entity_id("switch", DOMAIN, self._own_uid(src, AIR_SWITCH))
            fans = fan_options(atr.get("fan_modes")) or None
            try:
                eff, stat, rstats = await get_instance(self.hass).async_add_executor_job(
                    self._air_eff_backfill_sync, clim, peid, rooms, ref_eid, stp, self._id(CONF_OUTDOOR), src.conf.get(CONF_ASSIST),
                    src.conf.get(CONF_ASSIST_SPEED), src.eid(CONF_DEFROST), start, now, skip, ctl, fans)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("%s: virkning pr. trin kunne ikke læres fra historikken", src.name)
                a["bf_eff"] = AIR_EFF_BF_VERSION
                continue
            a["eff"] = eff
            a["room_stats"] = rstats  # rummenes varme pr. blæser fra de seneste døgns historik (det store datagrundlag)
            a["bf_eff"] = AIR_EFF_BF_VERSION
            a["bf_eff_info"] = {**stat, "tid": _ts_local_iso(now), "ignorerede_perioder": len(skip)}
            _LOGGER.info("%s: virkning pr. trin lært fra historikken: %s", src.name, a["bf_eff_info"])
        await self._save()
        self._notify()

    def _air_backfill_sync(self, clim: str, peid: str, start: float, end: float, ref_eid: str | None = None,
                           stp: float = 0.5) -> dict[str, list[float]]:
        """Forbrug pr. trin fra historikken (0.52.0): klimaentitetens blæser/forudindstilling og setpunkt og 5-minutters
        effekt. Trin navngives som stigens forbrug (``w_key``: blæser + niveau – setpunktets afstand til føleren ved enheden,
        ``ref_eid``, ellers klimaentitetens egen temperatur; 0.89.1); de første 15 min. efter et skift af indstillingen tæller
        ikke (varmepumpen finder sin effekt). Også den første time efter en start tæller – som i driften."""
        import bisect

        ents = [clim] + ([ref_eid] if ref_eid else [])
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), ents,
                                             include_start_time_state=True, significant_changes_only=False)
        refs = [(z.last_updated.timestamp(), v) for z in res.get(ref_eid, []) if (v := _num(z.state)) is not None] if ref_eid else []
        ref_t = [t for t, _ in refs]
        own: list[tuple[float, float]] = []  # klimaentitetens egen temperatur, når der ikke er en føler ved enheden
        segs: list[tuple[float, float, str, Any, float | None, Any]] = []
        for x in res.get(clim, []):
            at_ = getattr(x, "attributes", {}) or {}
            row = (x.state, at_.get("fan_mode"), _num(at_.get("temperature")), at_.get("preset_mode"))
            ts = x.last_updated.timestamp()
            if (ct := _num(at_.get("current_temperature"))) is not None:
                own.append((ts, ct))
            # hvornår indstillingen (tilstand, blæser, setpunkt, forudindstilling) sidst skiftede – ikke hver opdatering
            since = segs[-1][1] if segs and segs[-1][2:6] == row else ts
            segs.append((ts, since, *row))
        if not any(sta == "heat" and sp is not None for _, _, sta, _, sp, _ in segs):
            return {}
        st = statistics_during_period(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), {peid}, "5minute",
                                      None, {"mean"})
        out: dict[str, list[float]] = {}
        own_t = [t for t, _ in own]
        k = 0
        for x in st.get(peid, []):
            ts, w = _ts(x["start"]), _num(x.get("mean"))
            while k + 1 < len(segs) and segs[k + 1][0] <= ts:
                k += 1
            if w is None or w <= 50 or not segs or segs[k][0] > ts:
                continue
            _t0, since, sta, fan, sp, pre = segs[k]
            if sta != "heat" or sp is None or ts < since + W_SETTLE:
                continue
            name = "quiet" if pre == "quiet" else POWERFUL if pre == POWERFUL else fan
            src, src_t = (refs, ref_t) if ref_eid else (own, own_t)
            j = bisect.bisect_right(src_t, ts) - 1
            if name and j >= 0:
                out.setdefault(w_key(str(name), _lvl(round((sp - src[j][1]) / stp) * stp)), []).append(w)
        return out

    def _air_calls_sync(self, s: SourceState, days: int = 14) -> dict[str, Any] | None:
        """Rummenes varmekald på en luft-luft-kilde (0.49.0, brugeren 30/11-2026: »en tilsvarende statistik af rum der kalder
        på varme for 1. sal, for at se hvor jeg bedst kan investere i isolering«): så stor en del af den tid, kilden varmede,
        var hvert rum under gulvet + båndet – det, en telestat ville have kaldt (samme regning som kredsenes åbne-andel).
        Ved siden af står rummodellernes afkøling og vindens tillæg: de siger mest om, hvor varmen slipper ud."""
        clim = self.air_climate(s)
        rooms = [r for r in self.rooms_cfg if self.room_source(r) is s and r.get("in_plan")]
        if not clim or not rooms:
            return None
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - timedelta(days=days)
        s_ts, e_ts = start.timestamp(), end.timestamp()
        floor_ids = {r["key"]: (r.get("min_entity") or self._floor_eids.get(r["key"])) for r in rooms}
        ids = list({clim, *[r["key"] for r in rooms], *[f for f in floor_ids.values() if f]})
        res = history.get_significant_states(self.hass, start, end, ids, include_start_time_state=True, significant_changes_only=False)

        def changes(eid: str | None) -> list[State]:
            return [x for x in res.get(eid or "", []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]

        on_iv = agg.intervals([(x.last_changed.timestamp(), x.state in ("heat", "heat_cool")) for x in changes(clim)], e_ts)
        on_min = agg.minutes_per_hour(on_iv, s_ts, e_ts)
        band_k = self.setting(CONF_COMFORT_OFFSET)
        per: dict[str, dict[int, float]] = {}
        nums: dict[str, dict[str, Any]] = {}
        for r in rooms:
            name = r["name"] or r["key"]
            fe = floor_ids[r["key"]]
            floors = [(x.last_changed.timestamp(), v) for x in changes(fe) if (v := _num(x.state)) is not None] if fe else []
            if not floors and (v := self.room_floor(r, vacation=False)) is not None:
                floors = [(s_ts, v)]
            if not floors:
                continue
            pts: list[tuple[float, bool]] = []
            k = 0
            for x in changes(r["key"]):
                t = _num(x.state)
                if t is None:
                    continue
                ts = x.last_changed.timestamp()
                while k + 1 < len(floors) and floors[k + 1][0] <= ts:
                    k += 1
                pts.append((ts, t < floors[k][1] + band_k))
            per[name] = agg.minutes_per_hour(agg.intersect(agg.intervals(pts, e_ts), on_iv), s_ts, e_ts)
            m = self.rooms.get(r["key"]) or {}
            ex = m.get("extra") or {}
            val, wk = _num(m.get("value")), _num(ex.get("wind_k_per_ms"))
            nums[name] = {"afkøling_20k": val, "tidskonstant_timer": _num(ex.get("time_constant_h")),
                          "vind_pct_pr_ms": round(100 * wk / val, 1) if val and wk is not None and val > 0 else None}
        if not per:
            return None
        rows = [{"ts": h, "comp": m, "dhw": 0.0, "vs": {n: d.get(h, 0.0) for n, d in per.items()}} for h, m in on_min.items()]
        out = open_shares(rows, [], lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat(),
                          virtual=[(n, n) for n in per])
        return {**out, "bånd": band_k, "rum_tal": nums}

    async def _air_apply(self, s: SourceState, clim: str, d: dict[str, Any]) -> None:
        """Skriv anbefalingen til klimaentiteten – kun det, der er forskelligt, og højst 60 skrivninger pr. døgn."""
        if self._stopped:
            return
        st = self.hass.states.get(clim)
        if st is None or st.state in ("unavailable", "unknown"):
            return
        a, at_ = self.air.setdefault(s.sid, {}), st.attributes
        day = dt_util.now().date().isoformat()
        if a.get("wday") != day:
            a["wday"], a["writes"] = day, 0
        calls: list[tuple[str, dict[str, Any]]] = []
        if not d.get("on") or d.get("setpoint") is None:
            if st.state != "off":
                calls.append(("set_hvac_mode", {"hvac_mode": "off"}))
        else:
            if st.state != "heat":
                calls.append(("set_hvac_mode", {"hvac_mode": "heat"}))
            presets = at_.get("preset_modes") or []
            want_preset = d.get("preset") or ("none" if "none" in presets else None)
            if want_preset and want_preset in presets and at_.get("preset_mode") != want_preset:
                calls.append(("set_preset_mode", {"preset_mode": want_preset}))
            if d.get("fan_mode") and want_preset != "quiet" and at_.get("fan_mode") != d["fan_mode"]:
                calls.append(("set_fan_mode", {"fan_mode": d["fan_mode"]}))
            if _num(at_.get("temperature")) != d["setpoint"]:
                calls.append(("set_temperature", {"temperature": d["setpoint"]}))
            for key, attr, svc, field_ in (("air_swing_v", "swing_mode", "set_swing_mode", "swing_mode"),
                                           ("air_swing_h", "swing_horizontal_mode", "set_swing_horizontal_mode", "swing_horizontal_mode")):
                want = self.air_setting(s, key)
                if want and want != UNCHANGED and at_.get(attr) is not None and at_.get(attr) != want:
                    calls.append((svc, {field_: want}))
        for svc, data in calls:
            if a["writes"] >= 60:
                _LOGGER.warning("%s: over 60 skrivninger i dag – Varmemodel holder pause", s.name)
                break
            try:
                await self.hass.services.async_call("climate", svc, {"entity_id": clim, **data}, blocking=True)
                a["writes"] += 1
            except Exception:  # noqa: BLE001
                _LOGGER.exception("%s: kunne ikke sende %s", s.name, svc)
                break

    async def _air_plan(self, s: SourceState, hours: list[PlanHour], now: float, h0: int) -> dict[str, Any]:
        """Plan og anbefalet styring for en luft-luft-kilde: el pr. time, gulv og loft pr. rum, forvarmning før blokeringer."""
        show: list[PlanRoom] = []
        skipped: list[str] = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s:
                continue
            t_min = self.room_floor(r)
            # (0.78.0) kun de rum, kilden skal varme for (»Varmer for«), har et gulv i planen – de øvrige vises og læres
            heats = t_min is not None and self.air_heats(s, r["name"] or r["key"])
            pr = self._plan_room(r, s, t_min if heats else -99.0)
            if pr is None:
                skipped.append(r["name"] or r["key"])
                continue
            show.append(pr)
        # Ventilationens rum måles ved enheden (0.69.0): varmepumpen varmer kun for dem, til luften dér kan forsyne dem –
        # og det, de kræver af luften dér, er lært af ventilationens virkning (0.78.0)
        if (vv := self._vent_via(s, [r.name for r in show])) is not None:
            need_air = self._via_need(s, self.air.setdefault(s.sid, {}), show, vv, hours)
            show = [replace(r, via=vv[0], **need_air.get(r.name, {})) if r.name in vv[1] and r.t_min > -50 else r for r in show]
        # Laveste og højeste el pr. time, når kilden kører (kvartil og 95 %-fraktil af de sidste timer)
        vals = sorted(v for h in s.last_hours if (v := self._source_input(s, h)) is not None and v > 0.08)
        if len(vals) >= 10:
            e_min = max(0.1, vals[len(vals) // 4])
            e_max = max(e_min + 0.2, vals[min(len(vals) - 1, int(len(vals) * 0.95))])
        else:
            e_min, e_max = 0.3, 1.0
        ast = self.air.setdefault(s.sid, {})
        clim = self.air_climate(s)
        # Jævn drift (0.72.0): det lærte om varmepumpens egne stop og følernes løft holdes ved lige fra historikken
        if clim:
            try:
                await self._air_cycle_learn(s, clim, now)
            except Exception:  # noqa: BLE001 – historikken er kun en hjælp: uden den styres der som før
                _LOGGER.exception("%s: varmepumpens egne stop kunne ikke læses fra historikken", s.name)
        # Planens mindste el pr. time er det, varmepumpen trækker en hel time på stigens laveste trin (målt). Kvartilen af de
        # sidste timer ligger under det – den tæller timer med, hvor varmepumpen kun kørte en del af timen – og så lover planen
        # mindre, end der kommer: rummene får overskud, næste plan slukker, og sådan skiftes der frem og tilbage
        if (low_w := _num(ast.get("low_w"))) and low_w / 1000 > e_min:
            e_min = low_w / 1000
            e_max = max(e_max, e_min + 0.2)
        # … og det højeste er stigens øverste trin (0.89.2): planen lover ikke mere, end stigen kan køre – er stigen kort
        # (varmt ved enheden), er det reelt on eller off pr. time
        if low_w and (top_w := _num(ast.get("top_w"))):
            e_min = low_w / 1000
            e_max = max(e_min + 0.05, top_w / 1000)
        # Kildens evne (0.100.0): det, den har brugt i hele driftstimer ved timens udetemperatur – og om den gav mere, når
        # planen bad om det. Enheden er en termostat: stigens tal pr. trin siger ikke, hvad der kommer i en bestemt time
        try:
            await self._capacity_learn(s, now)
        except Exception:  # noqa: BLE001 – uden historik gælder stigens tal som før
            _LOGGER.exception("%s: el pr. driftstime kunne ikke læses fra statistikken", s.name)
        cap_rows = (ast.get("evne") or {}).get("rows") or []
        if (e_band := capacity.bands(cap_rows, [h.t_out for h in hours], (e_min, e_max))) is not None:
            e_min, e_max = min(b[0] for b in e_band), max(b[1] for b in e_band)
        # Rolig opstart: planen må højst regne med loft-trinnets lærte forbrug pr. time (så den lægger flere timer med
        # lavere effekt i stedet for at regne med de øverste trin – og forudsigelserne passer med det, stigen kører)
        curve = [tuple(x) for x in (ast.get("eff_curve") or [])]
        cap_w = ast.get("soft_cap_w")
        e_full = e_max
        capped = e_band is None and self.air_setting(s, AIR_PRIORITY) != "comfort" and bool(cap_w) and len(curve) < 3
        if capped:
            # Nødløsning, indtil stigens virkning pr. trin er lært: planen regner med højst midterste trin
            e_max = max(e_min + 0.05, min(e_max, cap_w / 1000))
        try:
            rq, _ = await get_instance(self.hass).async_add_executor_job(self._recent_sync, s, h0 - 12 * 3600, h0)
        except Exception:  # noqa: BLE001
            rq = {}
        past = [rq.get(h0 - k * 3600, 0.0) for k in range(6, 0, -1)]
        # (0.71.0) planen regnes på to måder – billigste timer først og varmen tæt på behovet – og den billigste, der holder
        # rummene, bruges; ``plan_near`` husker valget, så planen ikke skifter frem og tilbage
        # (0.72.0) Varmepumpens egen luft: en føler, dens luft rammer, måler »løftet« for højt, mens den kører – og falder
        # det samme i kvarteret efter et stop. Planen regner derfor fra temperaturen uden løftet (den, føleren viser, når
        # varmepumpen står): ellers ser rummet varmere ud, mens den kører, planen slukker, føleren falder, planen tænder …
        prev_cmd = Command.load(self.commands.get(s.sid))
        # Kører den? Klimaentitetens tilstand afgør det (styrer Varmemodel ikke, eller er den tændt/slukket ved enheden, er
        # det den, der gælder) – ellers den anbefalede styring. Er de enige, gælder det tidligste tidspunkt: klimaentitetens
        # eget begynder forfra ved en genstart
        cst = self.hass.states.get(clim) if clim else None
        run_on, run_since = bool(prev_cmd.on), prev_cmd.since_onoff
        if cst is not None and cst.state in ("heat", "off"):
            seen = cst.last_changed.timestamp()
            run_since = min(run_since, seen) if (cst.state == "heat") == run_on else seen
            run_on = cst.state == "heat"
        jet = jet_share(run_on, run_since, now, AIR_LIFT_AFTER)
        eid_of = {(r["name"] or r["key"]): r["key"] for r in self.rooms_cfg if self.room_source(r) is s}
        lifts = {r.name: round(self._air_lift(ast, eid_of.get(r.name)) * jet, 2) for r in show if not r.held}
        lifts = {k: v for k, v in lifts.items() if v >= 0.05}
        plan_rooms = [replace(r, t_now=round(r.t_now - lifts[r.name], 2)) if r.name in lifts else r for r in show]
        # »Varmest ved enheden« er også planens loft for rummet ved enheden (0.89.2): planen lægger ikke mere varme, end
        # der er plads til dér – ellers lovede den varme, som pausen ved loftet siden tog fra den. Målt som planen ser
        # rummet: uden varmepumpens egen luft på føleren. Er evnen lært, er timens el målt, mens termostaten holdt igen ved
        # loftet – så er det dens, og det stopper ikke planen, mens et rum er under gulvet (0.100.4; målt: ved loftet kører
        # den jævnt videre uden egne stop). ``rest_at_top`` holder heller ingen pause, mens et rum mangler varme
        ref_max, ref_room = _num(self.air_setting(s, AIR_REF_MAX)), self._air_ref(s)[1]
        if ref_max is not None:
            plan_rooms = [replace(r, cap_own=e_band is not None,
                                  t_max=min(r.t_max if r.t_max is not None else 99.0,
                                            round(ref_max - self._air_lift(ast, eid_of.get(r.name)), 2)))
                          if r.name == ref_room else r for r in plan_rooms]
        pkw = dict(past_q=past, comfort=self.setting(CONF_COMFORT_OFFSET), red_allowance=self.setting(CONF_RED_ALLOWANCE),
                   dear=self.setting(CONF_DEAR_ALLOWANCE), economy=self.economy_for(s),
                   eff_curve=curve if len(curve) >= 3 else None, red_spans=self.red_spans,
                   hold_hours=self._hold_hours(s, hours), near_prev=bool(ast.get("plan_near")), e_band=e_band,
                   # varmepumpen kører nu: huller frem til planens næste kørsel fyldes, når det er billigere end stop og start
                   running=run_on and bool(hours) and not hours[0].blocked)
        mk = lambda em: partial(make_air_plan, hours, plan_rooms, e_min, em, label=_clock, **pkw)  # noqa: E731
        p = await self.hass.async_add_executor_job(mk(e_max))
        ast["plan_uncapped"] = False
        if capped and p.problems and e_full > e_max + 1e-6:
            # Loftet må aldrig koste gulvet: kan rummene ikke nå gulvet (plus margen) med midterste trin – fx før en lang
            # blokering – regnes planen med kildens fulde effekt. Den vælger stadig de billigste timer og går ned, når
            # rummene har overskud; stigen må så også gå over midten
            p2 = await self.hass.async_add_executor_job(mk(e_full))
            if len(p2.problems) <= len(p.problems):
                p, e_max = p2, e_full
                ast["plan_uncapped"] = True
        ast["plan_near"] = (p.method or {}).get("valg") == "behov"
        self.air_plan_inputs[s.sid] = (hours, plan_rooms, e_min, e_max, pkw)  # til diagnostikken: planen kan genkøres uden for huset
        p.reason += wind_note(p.hours)
        ast["dyr_dip"] = 0.0
        if (eco := self.economy_for(s)) > 0:
            # (0.100.4) husets eget tal for de dyre timer, som i den vandbårne plan – før tallet for de røde, så et rum lå 1,0 °C
            # under gulvet, mens varmepumpen holdt pause
            dip = max(0.0, self.setting(CONF_DEAR_ALLOWANCE))
            p.reason += (f" – økonomi: i røde timer må rummene gå {eco:.1f} °C under gulvet, "
                         + (f"i gule {dip:.1f} °C" if dip > 0 else "i gule holdes gulvet") + "; varmen købes i de billigste timer")
            # (0.81.0) I en dyr time går stigen og pausen efter samme grænse som planen – ellers kørte stigen på øverste trin
            # for et rum lige under gulvet, mens planen ventede på de billige timer
            ast["dyr_dip"] = dip if p.hours and p.hours[0].get("dyr") else 0.0
            if ast["dyr_dip"]:
                show = [replace(r, t_min=round(r.t_min - dip, 2)) if r.t_min > -50 else r for r in show]
        plan = {"kind": "air_air", "hours": p.hours, "rooms": p.rooms, "rooms_planned": [r.name for r in show if r.t_min > -50],
                "reason": p.reason, "warnings": p.warnings, "problems": p.problems, "el_kwh": p.el_kwh, "heat_kwh": p.heat_kwh, "cost_kr": p.cost_kr,
                "demand_kwh": None, "target": None, "rooms_skipped": skipped,
                "rooms_held": sorted({r.name for r in show if r.held and not r.estimated}),
                "rooms_estimated": {r.name: {"forudsagt": round(r.t_now, 2), "sidste_måling": _ts_local_iso(float(e["since"])),
                                             "minutter": round((now - float(e["since"])) / 60), "usikkerhed": round(r.margin, 2)}
                                    for r in show if r.estimated
                                    for e in [next((x for x in self.estimates.values() if x["name"] == r.name), None)] if e},
                "rooms_band": {r.name: round(r.margin, 2) for r in show}, "caps": {r.name: r.t_max for r in show if r.t_max is not None},
                "e_min": round(e_min, 2), "e_max": round(e_max, 2), "preload_window": p.preload,
                # (0.100.0) det, kilden kan i timen nu – lært af så mange hele driftstimer
                "evne": {"nu": [round(x, 2) for x in e_band[0]], "ude": round(hours[0].t_out, 1), "timer": len(cap_rows)} if e_band else None,
                "comfort_offset": self.setting(CONF_COMFORT_OFFSET), "red_allowance": self.setting(CONF_RED_ALLOWANCE),
                "economy": self.economy_for(s), "metode": p.method,
                # (0.72.0) det, planen har trukket fra følernes måling: varmepumpens egen luft, mens den kører
                "løft": lifts or None,
                "vind": self.wind_info, "sol": self.sun_info}
        # Anbefalet styring (0.72.0: mindst 60 min. tændt og 30 min. slukket – før 30/15 – og højst én ændring pr. 15 min.):
        # start og stop afgøres i timer, ikke i kvarterer
        cur = p.hours[0] if p.hours and p.hours[0]["ts"] == h0 else None
        blocked_now = bool(cur and cur["blocked"]) or self.live_blocked()
        # Balance og komfort: et rum mere end »røde timer«-tallet under gulvet → varm i blokeringen, til rummene er oppe igen
        hold = self._red_hold(s, [(seen_now(r, show), r.t_min) for r in show if r.t_min > -50 and not r.held], blocked_now, now)
        # Nødtime (0.91.0): planens nødvarme i en blokeret time udføres – også på økonomi og over prisloftet
        em_hold = bool(cur and cur.get("nød") and cur["heat_kw"] > 0 and self.emergency_now(now))
        blocked_now = blocked_now and not hold and not em_hold
        want = bool(cur and cur["heat_kw"] > 0 and (not cur["blocked"] or em_hold))
        # Pause i stedet for varmepumpens egne stop (se ``rest_at_top``): er der så varmt ved enheden, at den selv ville
        # stoppe på stigens højeste setpunkt, slukker styringen og starter først, når der er plads til en lang kørsel
        rest, rest_txt, rest_view = False, None, None
        urgent = hold or self.air_boost_active(s)  # varme i rød og »jeg fryser« venter ikke på en pause
        if cst is not None and want and not blocked_now:
            ref, _rn, ref_eid = self._air_ref(s, cst.attributes)
            top = self._air_top(s, cst.attributes, run=True)
            depth, _n = self._air_depth(ast)
            pre_need, _blk = preload_per_room([{"blocked": h["blocked"]} for h in p.hours], p.rooms, self.setting(CONF_COMFORT_OFFSET))
            need = urgent or any(
                seen_now(r, show) < r.t_min + max(pre_need.get(r.name, 0.0), 0.0) for r in show if r.t_min > -50 and not r.held)
            # En pause, der er i gang, holder mindst AIR_REST_MIN_OFF, også når et rum begynder at mangle varme (0.78.0)
            paused = (now - prev_cmd.since_onoff) if ast.get("rest_on") and not prev_cmd.on and not urgent else None
            rest, limit, start_t = rest_at_top(prev_cmd.on, ref, top, depth, self._air_lift(ast, ref_eid), need, paused)
            held_to = prev_cmd.since_onoff + AIR_REST_MIN_OFF if rest and need and paused is not None else None
            if limit is not None:
                rest_view = {"aktiv": rest, "grænse": limit, "start_ved": start_t, "rum_mangler_varme": need,
                             "holdes_til": _ts_local_iso(held_to) if held_to else None}
            if held_to:
                rest_txt = _dk_txt(f"pause: holdes til kl. {_clock_hm(held_to)} (mindst {AIR_REST_MIN_OFF // 60} min.) – en kortere pause "
                                   f"giver kun en kort kørsel; starter før, hvis føleren ved enheden når {start_t:.1f} °C")
            elif rest:
                rest_txt = _dk_txt(f"pause: varmt nok ved enheden ({ref:.1f} °C) til højeste setpunkt ({top:.1f} °C) – "
                                   f"kan starte igen ved {start_t:.1f} °C")
        want_on = (want and not rest) or hold
        # En start lige før en blokering springes over (0.78.0): varmepumpen når ikke en rigtig kørsel, før den skal slukkes
        # igen – starten slider, og varmen fra de få minutter er lille. Ikke for varme i rød, nødvarme (den ligger midt i en
        # blokering, 0.100.0) og »jeg fryser«
        skip_txt = None
        if want_on and not prev_cmd.on and not urgent and not em_hold:
            nb = block_too_close(now, [h["ts"] for h in p.hours if h["blocked"]] + [x for x, _y in self.red_spans])
            if nb is not None:
                want_on = False
                skip_txt = _dk_txt(f"starter ikke: blokeringen kl. {_clock_hm(nb)} er under {AIR_PRE_BLOCK_MIN // 60} min. væk")
        # Planens eget stop holder mindst en time (0.100.0): to næsten lige gode planer kan skiftes til at ville varme nu, og så
        # blev en pause på en halv time til flere korte kørsler. Nødvarme, varme i rød og »jeg fryser« venter ikke
        own_stop = bool(ast.get("plan_off")) and not urgent and not em_hold
        cmd = step(prev_cmd, now, dt_util.now().date().isoformat(), want_on, None, blocked_now,
                   min_on=AIR_REST_MIN_ON if rest else AIR_MIN_ON, min_off=AIR_PLAN_OFF if own_stop else AIR_MIN_OFF, min_gap=900)
        if cmd.on:
            ast.pop("rest_on", None)
            ast.pop("plan_off", None)
        elif rest:
            ast["rest_on"] = True
        elif prev_cmd.on and not blocked_now:
            ast["plan_off"] = True
        d = cmd.dump()
        d["red_hold"] = hold or em_hold  # også planens nødvarme er tilladt varme i rød (0.98.0) – ellers slukker en vagt udefra den
        d["rest"] = rest_view
        if hold and cmd.on:
            d["reason"] = _dk_txt(f"varmer i rød: et rum er mere end {self.setting(CONF_RED_ALLOWANCE):.1f} °C under gulvet")
        elif rest and not cmd.on:
            d["reason"] = rest_txt
        elif skip_txt and not cmd.on:
            d["reason"] = skip_txt
        # Setpunkt når styringen står på »tændt« – også når den holder sine 30 min., mens planens time er 0
        caps = [r.t_max for r in show if r.t_max is not None]
        sp = cur.get("setpoint") if cur and cur.get("setpoint") is not None else (min(caps) - 0.5 if caps else None)
        d["setpoint"] = sp if cmd.on else None
        if clim:
            try:
                peid = s.conf.get(CONF_EL_POWER)
                p_w = await get_instance(self.hass).async_add_executor_job(self._power_mean_sync, peid, now - 900, now) if peid else None
                a = self.air.setdefault(s.sid, {})
                self._air_migrate(a)
                if peid and a.get("bf_w") != AIR_W_BF_VERSION:
                    # Første gang (og når metoden ændres – 0.52.0: pr. blæser og setpunkt): forbrug pr. trin fra de seneste døgns
                    # historik – det, varmepumpen faktisk har trukket på hver blæser og temperatur. Et trin, der allerede er lært
                    # i driften (mindst W_MIN_N målinger), beholder sit tal
                    try:
                        bf = await get_instance(self.hass).async_add_executor_job(
                            self._air_backfill_sync, clim, peid, now - AIR_EFF_BACKFILL_DAYS * 86400, now,
                            self._air_ref(s)[2], float((cst.attributes if cst else {}).get("target_temp_step") or 0.5))
                    except Exception:  # noqa: BLE001 – historikken er kun en hjælp: stigen kører og lærer uden den
                        _LOGGER.exception("%s: forbrug pr. trin kunne ikke læses fra historikken", s.name)
                        bf = {}
                    # (metoden er ændret: tallene fra den forrige metode har andre nøgler og kasseres)
                    wsp, wn = ({}, {}) if a.get("bf_w") is not None else (dict(a.get("wsp") or {}), dict(a.get("wsp_n") or {}))
                    for k_, v_ in bf.items():
                        if len(v_) >= W_MIN_N and int(wn.get(k_) or 0) < W_MIN_N:
                            wsp[k_], wn[k_] = round(median(v_)), len(v_) + int(wn.get(k_) or 0)
                    a["wsp"], a["wsp_n"], a["bf_w"] = wsp, wn, AIR_W_BF_VERSION
                if peid and a.get("bf_eff") != AIR_EFF_BF_VERSION:
                    # Første gang (og når metoden ændres): virkning pr. trin fra historikken, så stigen ikke skal vente dage
                    await self.async_air_relearn(s)
                if s.conf.get(CONF_ASSIST) and now - float((a.get("vent_fit") or {}).get("t") or 0.0) >= AIR_VENT_FIT_EVERY:
                    # Ventilationens virkning i dens rum (0.74.0): af historikken, regnet om med mellemrum
                    await self._vent_learn(s, now)
                if self.air_setting(s, AIR_PRIORITY) != "comfort":
                    # Økonomi og balance: rummenes målte stigning de seneste 30 min. (prøv trinnet, før der skrues op)
                    rr = {r["name"] or r["key"]: r["key"] for r in self.rooms_cfg if self.room_source(r) is s}
                    try:
                        self._air_rise[s.sid] = await get_instance(self.hass).async_add_executor_job(self._rise_sync, rr, 1800)
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("Rolig opstart: stigning kunne ikke læses", exc_info=True)
                d.update(self._air_step(s, clim, p, show, cmd.on, blocked_now, now, p_w,
                                        shift=self.setting(CONF_RED_ALLOWANCE) if hold else 0.0,
                                        pause=(rest_txt if rest else skip_txt) if not cmd.on else None))
                if (v_ := (self.air.get(s.sid) or {}).get("view")) is not None:
                    v_["pause"] = rest_view
            except Exception:  # noqa: BLE001 – stigen må aldrig vælte planen
                _LOGGER.exception("Luft-luft-stigen fejlede")
        self.commands[s.sid] = d
        if clim and self.air_setting(s, AIR_SWITCH) and self.heating_season():
            # Uden for fyringssæsonen slipper Varmemodel luft-luft-varmepumpen (en køling må stå) – den slukkes én gang,
            # når sæsonen slutter (house_control._season_cleanup)
            await self._air_apply(s, clim, d)
        if d.get("vent") and self.air_setting(s, AIR_VENT_SWITCH):
            try:
                await self._vent_apply(s, d["vent"])
            except Exception:  # noqa: BLE001 – ventilationen må aldrig vælte planen
                _LOGGER.exception("%s: ventilationen kunne ikke styres", s.name)
        return {"plan": plan, "rooms": show, "rq": rq}

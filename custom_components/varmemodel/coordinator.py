"""Huset: opsamling og natlig kalibrering for alle varmekilder og rum."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
import logging
import math
from math import ceil, cos, radians, sin
import asyncio
import re
import time
from statistics import median
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from . import aggregate as agg
from .calibration import (
    ICE_REF_DAYS,
    Fit,
    Hour,
    RoomHour,
    Slot,
    calibrate,
    cop_today,
    daily_cop,
    daily_el,
    detect_airing,
    fit_cop_loss,
    defrost_cost,
    fit_cop_steady,
    frost_points,
    fit_heat_loss,
    fit_lift,
    fit_room,
    frost_cycles,
    frost_fade,
    guard,
    ice_watch,
    lift_levels,
    steady_slots,
    sun_factor,
    sun_terms,
    wind_terms,
    validate_room,
)
from .dhw import DhwHour, TankModel, finishing, heater_energy, learn_tank, merge_runs, plan_dhw, run_pause
from .dhw import _at as _at_series
from .zones import parse_schedule, schedule_string, zone_at, zone_codes
from .house_control import HouseControl
from .air_control import (
    LEARN_HOLD,
    POWERFUL,
    down_from,
    W_SETTLE,
    band,
    build_ladder,
    EFF_HOLD,
    choose_step,
    eff_lookup,
    eff_per_kwh,
    eff_update,
    efficient_step,
    fan_options,
    room_gain,
    target_step,
    is_night,
    learn_w,
    locate,
    power_defrosts,
    preload_per_room,
    split_label,
    top_of,
    up_from,
    w_lookup,
)
from .command import FLOW_HOLD, MIN_GAP, SLACK, Command, step
from .history import compare as hist_compare, nights as hist_nights, open_shares, steady_flows, typical_flows
from .inputs import (
    blocked_hours,
    build_hours,
    hourly_forecast,
    hourly_prices,
    hourly_sun,
    hourly_wind,
    price_deviation,
    quarter_prices,
    wind_loss_factor,
)
from .planner import FLOW_LOW_OPEN_S, FLOW_MAX as FLOW_MAX_C, PRIORITIES, PRIORITY_NAMES, PlanHour, PlanRoom, SourceModel, compare_even, estimate_room, flow_boost_step, make_air_plan, make_plan, merge_choices, simulate_rooms
from .const import (
    AIR_ANCHOR_BELOW,
    AIR_ANCHOR_HYST,
    AIR_BOOST,
    AIR_LADDER_VERSION,
    AIR_REF,
    AIR_REF_UNIT,
    AIR_SPAN,
    AIR_SP_LOW,
    AIR_SP_TOP,
    AIR_SOFT_UP_EVERY,
    AIR_SOFT_MIN_RISE,
    AIR_SOFT_SHARE,
    AIR_ECONOMY,
    AIR_ECONOMY_HOUSE,
    AIR_ECONOMY_STEPS,
    AIR_PRIORITY,
    AIR_START_MAP,
    AIR_SWITCH,
    AIR_VENT_DAY,
    AIR_VENT_HOLD,
    AIR_VENT_NIGHT,
    AIR_VENT_ROOMS,
    AIR_VENT_SWITCH,
    AIR_TIMES,
    CONF_ASSIST,
    CONF_EL_POWER,
    CONF_ASSIST_SPEED,
    CONF_CLIMATE,
    CONF_FLOW_TARGET,
    CONF_ONOFF_FALLBACK,
    CONF_ONOFF_TARGET,
    HYDRO_MAX_FLIPS,
    HYDRO_SWITCH,
    SOFT_FLOOR,
    NEUTRAL_BAND_K,
    NEUTRAL_MAX_AGE,
    NEUTRAL_SETTLE_S,
    LIVE_RETURN_K,
    LOOP_ALERT_S,
    NODELTA_K,
    NODELTA_MAX_K,
    SOURCE_MISSING_S,
    NODELTA_S,
    APPR_EVAL_S,
    APPR_NEED,
    APPR_TRIM_MAX,
    APPR_TRIM_S,
    CMP_KEEP_DAYS,
    CMP_MIN_HOURS,
    PRIORITY,
    PRIORITY_DEFAULT,
    SOFT_OVER_RETURN_K,
    SOFT_START,
    SOFT_STEP_K,
    FLOW_MAX_WRITES,
    FLOW_SWITCH,
    UNCHANGED,
    BACKFILL_DAYS,
    CALIB_VERSION,
    CALIBRATION_HOUR,
    CALIBRATION_MINUTE,
    COLLECT_KEEP_DAYS,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW,
    CONF_DHW_BOOST,
    CONF_DHW_FALLBACK,
    CONF_DHW_SWITCH,
    CONF_DHW_TARGET,
    CONF_DHW_TEMP,
    DHW_CONTROL,
    DHW_FINISH_CHECK_S,
    DHW_FINISH_GAP,
    DHW_FINISH_START_S,
    DHW_GAP_MAX,
    DHW_WATCH_AFTER_RUN_S,
    DHW_WATCH_S,
    GUARD_DAY_S,
    PRICE_HOLD_S,
    PRICE_REF_START_S,
    RED_HOLD_HYST,
    DHW_FINISH_MAX_S,
    DHW_FINISH_RISE,
    DHW_FINISH_WAIT_S,
    DHW_MAX_WRITES,
    DHW_PRIORITY,
    DHW_SETTINGS,
    DHW_HEATER_SETTINGS,
    RED_BLOCKS,
    IM_COLD,
    VACATION,
    VACATION_FLOOR_MIN,
    TIMED_SWITCHES,
    BATH_NOW,
    ROOM_FLOOR,
    CONF_ROOM_THERMOSTAT,
    CONF_NOTIFY,
    CONF_NOTIFY_URL,
    CONF_DHW_HEATER,
    CONF_DHW_HEATER_POWER,
    DHW_TIMES,
    CONF_ELECTRICITY,
    CONF_ELECTRICITY_BACKUP,
    CONF_FLOW,
    CONF_HEAT,
    CONF_INDOOR,
    CONF_LEGACY_IDS,
    CONF_MIGRATED_SOURCE,
    CONF_OUTDOOR,
    CONF_RETURN,
    CONF_LOOP_PUMP,
    CONF_LOOP_RETURN,
    CONF_LOOP_SUPPLY,
    CONF_ROOM_ALWAYS_OPEN,
    CONF_ROOM_IN_PLAN,
    CONF_ROOM_MIN,
    CONF_ROOM_MAX,
    CONF_ROOM_MIN_ENTITY,
    CONF_ROOM_NAME,
    CONF_ROOM_NEIGHBOURS,
    CONF_ROOM_SOURCE,
    CONF_ROOM_EXTRA_SOURCES,
    CONF_ROOM_TEMP,
    CONF_ROOM_VALVE,
    CONF_ROOM_WEIGHT,
    CONF_SOURCE_NAME,
    CONF_SOURCE_TYPE,
    CONF_UNIT_TEMP,
    CONF_UNIT_TEMP_ATTR,
    CONF_WEATHER,
    CONF_WINDOW_DAYS,
    CONF_PRICE_ENTITY,
    CONF_PRICE_ATTR,
    CONF_BLOCK_ENTITY,
    CONF_BLOCK_CODES,
    CONF_BLOCK_NOW_ENTITY,
    CONF_BLOCK_QUARTERS_ENTITY,
    CONF_PRICE_CAP_ENTITY,
    BLOCK_QUARTERS_MIN,
    WIND_LOSS_RANGE,
    HISTORY_DAYS,
    WIND_MAX_PCT,
    WIND_MIN_T,
    WIND_NOTE_MIN,
    SUN_HOUSE_MAX_KW,
    SUN_MIN_T,
    SUN_NOTE_KWH,
    PARTIAL_FREE_MIN,
    LEARN_IGNORE_WORDS,
    AIR_EFF_BACKFILL_DAYS,
    AIR_EFF_BF_VERSION,
    AIR_EFF_AIRING_DROP,
    CONF_BLOCK_NOW_STATES,
    DEFAULT_BLOCK_NOW_STATES,
    LOW_DOWN_HOLD,
    LOW_DOWN_MARGIN,
    LOW_LEARN_HOLD,
    LOW_RESERVE,
    LOW_UP_HOLD,
    LOW_URGENT_HOLD,
    ANTI_STOP_GAP,
    DF_VALVE_S,
    RESTART_S,
    DHW_AFTER_S,
    DHW_SHIFT_S,
    EVENT_VARSEL,
    VARSEL_CLEAR,
    VARSEL_COOLDOWN,
    VARSEL_DAYS,
    VARSEL_MIN,
    VARSEL_PCT,
    VARSEL_UNUSUAL,
    VARSEL_URGENT,
    VARSEL_WORSE,
    RED_DAY_H,
    START_K_DECAY,
    START_K_MAX,
    START_PHASE_S,
    CONF_MAX_PAUSE,
    CONF_COMFORT_OFFSET,
    CONF_BOOST_ENTITY,
    CONF_BOOST_DELTA,
    PLAN_HORIZON_H,
    CONF_BOOST_HOURS,
    CONF_ECONOMY,
    CONF_RED_ALLOWANCE,
    CONF_COLD_CAUTION,
    CONF_MEASURES_CALENDAR,
    CONF_PLANT_ROOM,
    CONF_PLANT_LOSS,
    CONF_GROUND_TEMP,
    DEFAULT_PLANT_LOSS,
    DEFAULT_GROUND_TEMP,
    SETTINGS,
    DEFAULT_WINDOW_DAYS,
    DOMAIN,
    MODE_CALIBRATED,
    MODE_FROZEN,
    SOURCE_HYDRONIC,
    SUBENTRY_ROOM,
    SUBENTRY_SOURCE,
)

_LOGGER = logging.getLogger(__name__)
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
    daily: dict[str, Any] = field(default_factory=dict)
    today: dict[str, Any] = field(default_factory=dict)  # dagens COP, regnes hver time
    health: dict[str, Any] = field(default_factory=dict)  # dagens driftstal (starter, korte kørsler, afrimninger …)
    ice: dict[str, Any] = field(default_factory=dict)  # isvagten: de seneste cyklussers ydelse mod husets egne tidligere
    last_hours: list[Hour] = field(default_factory=list)
    el_backup: dict[str, Any] = field(default_factory=dict)  # faktor og timer for den supplerende elmåler

    def eid(self, key: str) -> str | None:
        return self.conf.get(key) or None

    def as_store(self) -> dict[str, Any]:
        return {"collected": self.collected, "accepted": self.accepted, "fits": self.fits, "slots": self.slots, "daily": self.daily,
                "today": {"t": round(time.time()), "v": self.today, "h": self.health, "i": self.ice}}

    def load(self, d: dict[str, Any]) -> None:
        self.collected = d.get("collected", {})
        self.accepted = d.get("accepted", {})
        self.fits = d.get("fits", {})
        self.slots = d.get("slots", {})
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


class VarmemodelCoordinator(HouseControl):
    """Huset: varmekilder, rum, opsamlede timer og de godkendte tal."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.collected: dict[str, dict[str, Any]] = {}  # husets timer: vejr, udluftning, telestater
        self.sources: dict[str, SourceState] = {}
        self.runs: list[dict[str, Any]] = []
        self.rooms: dict[str, dict[str, Any]] = {}
        self.room_heat: dict[str, dict[str, Any]] = {}
        self.mode: str = MODE_CALIBRATED
        self.status: str = "waiting"
        self.status_note: str = ""
        self._room_t: dict[int, dict[str, float | None]] = {}
        self.plans: dict[str, dict[str, Any]] = {}
        self.plan_inputs: dict[str, tuple] = {}  # seneste input til planen pr. vandbåren kilde (til diagnostikken)
        self.plan_meta: dict[str, Any] = {"updated": None, "inputs_ok": False, "missing": ["ikke planlagt endnu"]}
        self.settings: dict[str, float] = {}
        self.plan_log: dict[str, dict[str, dict[str, Any]]] = {}  # kilde -> timens start -> det planlagte ved timens start
        self.fc_log: dict[str, dict[str, list[float]]] = {}  # timens start -> rum -> forudsigelse lavet da
        # Rummenes seneste forudsigelse (rum -> (timens start, temperatur ved slutningen af hver time)): naborum i en anden
        # varmekildes plan læses herfra, så et rum ved siden af følger naboens forudsigelse og ikke dens temperatur nu (0.45.0)
        self._room_fc: dict[str, tuple[int, list[float]]] = {}
        self.rooms_check: dict[str, dict[str, Any]] = {}
        # Røde perioder med kvarterer [(fra, til)] (timeplanens blokerede timer + blokerede kvarterer) til visning og starttider
        self.red_spans: list[tuple[int, int]] = []
        self._red_q: set[int] = set()
        # Kvarterer over prisloftet (unix-sekunder) og hvor de kom fra: »entitet« (blokerede kvarterer) eller »elprisen«
        # (Varmemodel regner dem selv ud fra prisentitetens kvarterspriser og prisloftet) – til fanen
        self.over_cap_q: set[int] = set()
        # Rød, gul og grøn regnet af Varmemodel selv (0.47.0): zonen pr. time ('g'/'y'/'r') i dag og i morgen
        self.zone_codes: dict[int, str] = {}
        self.zones_used = False  # planen blokerer efter Varmemodels egne zoner (ingen tidsplan-entitet valgt)
        self._floor_eids: dict[str, str] = {}  # rummets egen gulv-entitet (sættes af entiteten selv), til historikken
        self._auto_thermo: dict[str, str] = {}  # rummenes termostater fundet via telestatens enhed (0.47.0)
        self._thermo_tasks: dict[str, Any] = {}  # termostaterne skrives i baggrunden, én kilde ad gangen
        self._season_ended = False
        self._zone_seen: str | None = None  # zonen ved sidste kvarter – et skift lægger planen om (egne zoner)
        self._house_pending: Any = None
        self._bulk_until = 0.0  # »Overtag hjælperne« opdaterer flere underpunkter: genindlæs kun én gang
        self.over_cap_from: str | None = None
        self.wind_info: dict[str, Any] = {"brugt": False, "grund": "ikke planlagt endnu"}  # vinden i planen (0.40.0)
        self.sun_info: dict[str, Any] = {"hus": False, "rum": [], "grund": "ikke planlagt endnu"}  # solen i planen (0.41.0)
        # Historik for gulvkredsen og rummene (0.42.0): flow pr. time, nat for nat og før/efter for ændringer – pr. vandbåren kilde
        self.history_view: dict[str, dict[str, Any]] = {}
        self.yesterday: dict[str, dict[str, Any]] = {}
        self.measures: list[dict[str, Any]] = []
        self.commands: dict[str, dict[str, Any]] = {}
        self.air: dict[str, dict[str, Any]] = {}
        self.plant_week: float | None = None  # luft-luft-styring pr. kilde: trin, lært forbrug og starttrin  # anbefalet styring pr. vandbåren kilde
        self.plan_stats: dict[str, Any] = {}  # andel kvarterer med frisk plan i dag
        self.last_known: dict[str, list[float]] = {}  # føler -> [værdi, tidspunkt]: bro over korte udfald
        self.valve_since: dict[str, float] = {}  # termostaten kalder på varme siden (rummets nøgle)
        self.flow_boost: dict[str, dict[str, Any]] = {}  # fremløb for lavt: °C over grænsen pr. vandbåren kilde
        self.estimates: dict[str, dict[str, Any]] = {}  # rumføler væk i over 30 min. -> forudsagt temperatur nu
        self.dhw: dict[str, dict[str, Any]] = {}  # varmt vand pr. vandbåren kilde: planen (anbefaling), tanken nu og varmepumpens tilstand
        self.missing_data: dict[str, Any] = {}  # datapunkter der har manglet i over 30 min. (»Mangler data«)
        self._started = time.time()
        self.device_ids: dict[str | None, str] = {}  # underpunkt (None = huset) -> enheds-id i HA
        self._listeners: list[Callable[[], None]] = []
        self._stopped = False  # sat ved afmelding/genindlæsning: denne instans styrer og gemmer ikke mere
        self._unsubs: list[CALLBACK_TYPE] = []
        self._replan_lock = asyncio.Lock()
        self._plan_fail_since: float | None = None
        self._hydro_pending: dict[str, Any] = {}  # ventende tjek af tænd/sluk pr. kilde (afmeldes ved stop)
        self._dhw_pending: dict[str, Any] = {}  # ventende tjek af varmt vand pr. kilde (afmeldes ved stop)
        self._dhw_hours: dict[str, list[PlanHour]] = {}  # timerne fra den seneste plan (til en ny plan for varmt vand efter et skift)
        self._input_wait: Any = None
        self._price_hold_since: float | None = None  # den friske prisliste afviger fra den kendte siden da (se _price_guard)
        self._refresh_pending: set[str] = set()  # vandbårne kilder, hvor fremløbet skrives om lidt (efter et skift)
        self._short_checked: set[str] = set()  # vandbårne kilder, hvor den senest lærte korte kørsel er tjekket efter opstart
        self._air_rise: dict[str, dict[str, float]] = {}  # luft-luft: rummenes målte stigning (°C/t) seneste 30 min.  # én planlægning ad gangen (planlagt og »blokering lige nu«)
        self._build_sources()

    # ------------------------------------------------------------ konfiguration
    @property
    def conf(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    def _id(self, key: str) -> str | None:
        return self.conf.get(key) or None

    def _build_sources(self) -> None:
        for sid, s in self.entry.subentries.items():
            if s.subentry_type != SUBENTRY_SOURCE:
                continue
            self.sources[sid] = SourceState(
                sid=sid, name=s.data.get(CONF_SOURCE_NAME, s.title), kind=s.data.get(CONF_SOURCE_TYPE, SOURCE_HYDRONIC),
                conf=dict(s.data), legacy_ids=bool(s.data.get(CONF_LEGACY_IDS)),
            )

    @property
    def hydronic(self) -> SourceState | None:
        """Den vandbårne varmekilde, som telestaterne hører til (den første)."""
        return next((s for s in self.sources.values() if s.kind == SOURCE_HYDRONIC), None)

    @property
    def rooms_cfg(self) -> list[dict[str, Any]]:
        """Rummene: underpunkter af typen rum, ellers rumtemperaturerne fra opsætningen."""
        subs = [(sid, s) for sid, s in self.entry.subentries.items() if s.subentry_type == SUBENTRY_ROOM]
        if subs:
            return [
                {"key": s.data[CONF_ROOM_TEMP], "name": s.data.get(CONF_ROOM_NAME, s.title), "valve": s.data.get(CONF_ROOM_VALVE),
                 "always_open": bool(s.data.get(CONF_ROOM_ALWAYS_OPEN)), "weight": float(s.data.get(CONF_ROOM_WEIGHT) or 1.0),
                 "min_entity": s.data.get(CONF_ROOM_MIN_ENTITY), "min": s.data.get(CONF_ROOM_MIN), "max": s.data.get(CONF_ROOM_MAX),
                 "in_plan": s.data.get(CONF_ROOM_IN_PLAN, True), "neighbours": list(s.data.get(CONF_ROOM_NEIGHBOURS) or []),
                 "source": s.data.get(CONF_ROOM_SOURCE), "extra_sources": list(s.data.get(CONF_ROOM_EXTRA_SOURCES) or []),
                 "thermostat": s.data.get(CONF_ROOM_THERMOSTAT) or self._auto_thermo.get(s.data[CONF_ROOM_TEMP]), "subentry_id": sid}
                for sid, s in subs
            ]
        return [{"key": e, "name": None, "valve": None, "always_open": False, "weight": 1.0, "min_entity": None, "min": None, "max": None,
                 "in_plan": True, "neighbours": [], "source": None, "extra_sources": [], "thermostat": None, "subentry_id": None}
                for e in (self.conf.get(CONF_INDOOR) or [])]

    def room_source(self, room: dict[str, Any]) -> SourceState | None:
        """Varmekilden som rummets termostat/telestat styrer: den valgte, ellers den første vandbårne
        for rum med telestat eller altid åben kreds."""
        if room.get("source") in self.sources:
            return self.sources[room["source"]]
        if room.get("valve") or room.get("always_open"):
            return self.hydronic
        return None

    def _room_temps(self) -> list[str]:
        return list(dict.fromkeys(list(self.conf.get(CONF_INDOOR) or []) + [r["key"] for r in self.rooms_cfg]))

    def _neighbour_temps(self) -> list[str]:
        return list(dict.fromkeys(n for r in self.rooms_cfg for n in r.get("neighbours") or []))

    def _indoor_for_mean(self) -> list[str]:
        """Husets indetemperatur: de valgte rumtemperaturer, ellers rummene der tæller med i planen."""
        return list(self.conf.get(CONF_INDOOR) or []) or [r["key"] for r in self.rooms_cfg if r["in_plan"]]

    # ------------------------------------------------------------ livscyklus
    def _find_thermostats(self) -> dict[str, str]:
        """Rummenes termostater fundet af sig selv (0.47.0): sidder telestaten på en enhed med præcis én klimaentitet (fx en
        rumtermostat, der også melder sin aktuator), er det rummets termostat – så den ikke skal vælges i opsætningen."""
        out: dict[str, str] = {}
        try:
            reg = er.async_get(self.hass)
            for sid, sub in self.entry.subentries.items():
                if sub.subentry_type != SUBENTRY_ROOM or sub.data.get(CONF_ROOM_THERMOSTAT) or not (v := sub.data.get(CONF_ROOM_VALVE)):
                    continue
                ent = reg.async_get(v)
                if ent is None or not ent.device_id:
                    continue
                cl = [x.entity_id for x in er.async_entries_for_device(reg, ent.device_id) if x.domain == "climate" and not x.disabled_by]
                if len(cl) == 1:
                    out[sub.data[CONF_ROOM_TEMP]] = cl[0]
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Termostaterne kunne ikke findes", exc_info=True)
        return out

    async def async_start(self) -> None:
        self._auto_thermo = self._find_thermostats()
        data = await self.store.async_load() or {}
        if "sources" not in data and data.get("collected") is not None:
            data = self._migrate_store_v1(data)
        self.collected = data.get("collected", {})
        self.runs = data.get("runs", [])
        self.mode = data.get("mode", MODE_CALIBRATED)
        self.rooms = data.get("rooms", {})
        self.room_heat = data.get("room_heat", {})
        self.settings = data.get("settings", {})
        for old_key in ("flow_over_curve", "flow_margin"):  # 0.29.0: »Maks. fremløb over det lærte« er fjernet (prioriteten hæver selv)
            self.settings.pop(old_key, None)
        for old_key in [k for k in self.settings if k.endswith(f".{SOFT_START}")]:
            self.settings.pop(old_key, None)  # 0.37.0: »Fremløb efter start« følger prioriteten (flow_mode)
        self.plan_log = data.get("plan_log", {})
        self.fc_log = data.get("fc_log", {})
        self.yesterday = data.get("yesterday", {})
        self.measures = data.get("measures", [])
        self.commands = data.get("commands", {})
        self.air = data.get("air", {})
        for k, v in self.air.items():
            if k.startswith("hydro:") and isinstance(v, dict):
                for old_key in ("starts", "last_soft", "soft", "ramp0", "soft_now"):  # 0.37.0: blød start og dens sammenligning er udgået
                    v.pop(old_key, None)
        self.plant_week = data.get("plant_week")  # varmecentralens snit (7 døgn) – gemmes, så planen har tabet straks efter en genstart
        # Udgaven, tallene sidst blev regnet med: efter en opdatering kalibreres der ved opstart, så en rettelse i
        # kalibreringen virker med det samme og ikke først ved nattens kørsel (0.25.2 rettede det lærte fremløb kl. 06:45,
        # men loftet ville først være flyttet kl. 03:17 – efter aftenens start)
        try:
            self._sw = str((await async_get_integration(self.hass, DOMAIN)).version or "")
        except Exception:  # noqa: BLE001
            self._sw = ""
        # Den gemte udgave er den, der sidst blev kalibreret med – ikke den, der sidst startede: genindlæses indgangen
        # (fx efter en ændring i opsætningen), før opstartens kalibrering har kørt, skal den stadig køre (25/11-2026:
        # en ændret indstilling 2 min. efter en opdatering aflyste kalibreringen, og det nye lærte tal manglede)
        self._sw_cal = str(data.get("sw") or "") if data else self._sw
        updated = bool(data) and self._sw_cal != self._sw
        self.plan_stats = data.get("plan_stats", {})
        self.last_known = data.get("last_known", {})
        for sid, s in self.sources.items():
            s.load((data.get("sources") or {}).get(sid, {}))
        if data and data.get("calib_version") != CALIB_VERSION:
            # Ny regnemetode: tallene regnes forfra (opsamlede timer beholdes)
            for s in self.sources.values():
                s.accepted, s.fits = {}, {}
            self.runs = []
        self._unsubs.append(async_track_time_change(self.hass, self._on_hour, minute=0, second=30))
        self._unsubs.append(
            async_track_time_change(self.hass, self._on_night, hour=CALIBRATION_HOUR, minute=CALIBRATION_MINUTE, second=0)
        )
        self._unsubs.append(async_track_time_change(self.hass, self._on_replan, minute=[2, 17, 32, 47], second=0))
        # Huset omkring kilderne (0.47.0): cirkulation og termostater hvert 5. minut; zonen ved hvert kvarter
        self._unsubs.append(async_track_time_change(self.hass, self._on_house_tick, minute=list(range(0, 60, 5)), second=40))
        self._unsubs.append(async_track_time_change(self.hass, self._on_quarter, minute=[0, 15, 30, 45], second=5))
        # Historikken regnes hver time, når timens statistik er lavet (og lidt efter start)
        self._unsubs.append(async_track_time_change(self.hass, self._on_history, minute=8, second=0))
        self._unsubs.append(async_call_later(self.hass, 150, self._on_history))
        if beid := self._id(CONF_BLOCK_NOW_ENTITY):
            # Blokering lige nu (fx prisloft pr. kvarter): planlæg straks, når den skifter, så varmepumperne følger med
            self._unsubs.append(async_track_state_change_event(self.hass, [beid], self._on_block_now))
        hyd_ids = sorted({e for s in self.sources.values() if s.conf.get(CONF_FLOW_TARGET)
                          for e in (s.eid(CONF_COMPRESSOR), s.eid(CONF_DEFROST), s.eid(CONF_DHW), s.eid(CONF_FLOW),
                                    s.eid(CONF_LOOP_SUPPLY), s.eid(CONF_LOOP_RETURN), s.eid(CONF_LOOP_PUMP)) if e})
        if hyd_ids:
            # Opstart, afrimning og stop: skriv fremløbsmålet straks (før varmepumpen genstarter) – ikke først ved næste kvarter
            self._unsubs.append(async_track_state_change_event(self.hass, hyd_ids, self._on_hydro_state))
        onoff_ids = sorted({e for s in self.sources.values() if s.kind == SOURCE_HYDRONIC
                            for e in (s.conf.get(CONF_ONOFF_TARGET), s.conf.get(CONF_ONOFF_FALLBACK)) if e})
        if onoff_ids:
            # Varmepumpen tænder/slukker: termostater og cirkulation (0.47.0)
            self._unsubs.append(async_track_state_change_event(self.hass, onoff_ids, self._on_onoff))
        dhw_ids = sorted({e for s in self.sources.values() if s.eid(CONF_DHW_TEMP)
                          for e in (s.eid(CONF_DHW_BOOST), s.eid(CONF_DHW), s.eid(CONF_DHW_HEATER)) if e})
        if dhw_ids:
            # »Bad nu« og en opvarmning, der begynder eller slutter: læg planen for varmt vand igen med det samme
            self._unsubs.append(async_track_state_change_event(self.hass, dhw_ids, self._on_dhw_state))
        tank_ids = sorted({s.eid(CONF_DHW_TEMP) for s in self.sources.values() if s.eid(CONF_DHW_TEMP)})
        if tank_ids:
            # Tanken falder under »mindst« (fx flere bade i træk): ny plan med det samme, ikke først ved næste kvarter (0.44.1)
            self._unsubs.append(async_track_state_change_event(self.hass, tank_ids, self._on_dhw_tank))
        self._unsubs.append(async_call_later(self.hass, 45, self._on_replan))
        self._unsubs.append(async_call_later(self.hass, 90, self._on_today))
        self._unsubs.append(async_track_time_change(self.hass, self._on_today, minute=[5, 20, 35, 50], second=0))
        last = self.runs[-1]["at"] if self.runs else 0
        if time.time() - last > 86400 or updated:
            self._unsubs.append(async_call_later(self.hass, 120, self._on_start_delay))
        else:
            self.status = "ok" if any(s.accepted for s in self.sources.values()) else "waiting"

    def _migrate_store_v1(self, data: dict[str, Any]) -> dict[str, Any]:
        """Version 1 havde én varmepumpe: dens opsamlede felter og tal flyttes til den overførte varmekilde."""
        sid = self.conf.get(CONF_MIGRATED_SOURCE)
        house: dict[str, dict[str, Any]] = {}
        src: dict[str, dict[str, Any]] = {}
        for h, v in (data.get("collected") or {}).items():
            house[h] = {k: x for k, x in v.items() if k not in SOURCE_FIELDS}
            src[h] = {k: x for k, x in v.items() if k in SOURCE_FIELDS}
        new = {k: data.get(k) for k in ("runs", "mode", "calib_version", "rooms", "room_heat") if k in data}
        new["collected"] = house
        new["sources"] = {sid: {"collected": src, "accepted": data.get("accepted", {}), "fits": data.get("fits", {}),
                                "slots": data.get("slots", {}), "daily": data.get("daily", {})}} if sid else {}
        return new

    async def async_stop(self) -> None:
        # Først flaget: en planlægning, der stadig kører i denne instans, må ikke tænde/slukke eller skrive bagefter
        # (24/11: en gammel instans tændte luft-vand efter en genindlæsning, mens den nye var slået fra)
        self._stopped = True
        if self._house_pending is not None:
            self._house_pending()
            self._house_pending = None
        for t in self._thermo_tasks.values():
            if t is not None and not t.done():
                t.cancel()
        for u in [*self._unsubs, *self._hydro_pending.values(), *self._dhw_pending.values()]:
            u()
        self._unsubs.clear()
        self._hydro_pending.clear()
        self._dhw_pending.clear()
        self._sync_issues({})
        await self._save(force=True)

    def _data(self) -> dict[str, Any]:
        return {"collected": self.collected, "sources": {sid: s.as_store() for sid, s in self.sources.items()},
                "runs": self.runs[-30:], "mode": self.mode, "calib_version": CALIB_VERSION, "sw": getattr(self, "_sw_cal", getattr(self, "_sw", "")),
                "rooms": self.rooms, "room_heat": self.room_heat, "settings": self.settings, "plan_log": self.plan_log,
                "fc_log": self.fc_log, "yesterday": self.yesterday, "measures": self.measures,
                "commands": self.commands, "plan_stats": self.plan_stats, "last_known": self.last_known, "air": self.air,
                "plant_week": self.plant_week}

    async def _save(self, force: bool = False) -> None:
        if self._stopped and not force:
            return
        await self.store.async_save(self._data())

    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    async def _on_start_delay(self, _now: datetime) -> None:
        await self.async_calibrate()

    async def _on_history(self, _now: datetime | None = None) -> None:
        """Gulvkredsens flow, nætterne og før/efter for ændringerne i kalenderen – regnes forfra hver time."""
        try:
            await self.async_history()
        except Exception:  # noqa: BLE001 – historikken må aldrig vælte resten
            _LOGGER.exception("Historikken kunne ikke regnes")

    async def async_history(self) -> None:
        srcs = [s for s in self.sources.values() if s.kind == SOURCE_HYDRONIC and s.eid(CONF_HEAT)
                and s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN)]
        if not srcs:
            self.history_view = {}
            return
        events: list[dict[str, Any]] = []
        if cal := self._id(CONF_MEASURES_CALENDAR):
            end = dt_util.now()
            try:
                resp = await self.hass.services.async_call(
                    "calendar", "get_events", {"start_date_time": end - timedelta(days=HISTORY_DAYS), "end_date_time": end},
                    target={"entity_id": cal}, blocking=True, return_response=True)
            except Exception:  # noqa: BLE001
                resp = None
            for ev in ((resp or {}).get(cal) or {}).get("events") or []:
                d = dt_util.parse_datetime(str(ev.get("start")))
                if d is None and (dd := dt_util.parse_date(str(ev.get("start")))):
                    d = datetime.combine(dd, datetime.min.time(), dt_util.get_default_time_zone())
                if d is None:
                    continue
                e2 = dt_util.parse_datetime(str(ev.get("end"))) or d
                text = f"{ev.get('summary') or ''} {ev.get('description') or ''}".lower()
                src = self.measure_source(text)
                events.append({"navn": ev.get("summary"), "ts": d.timestamp(), "til": e2.timestamp(),
                               "ignorer": any(w in text for w in LEARN_IGNORE_WORDS), "kilde": src.sid if src else None})
        view = {}
        for s in srcs:
            view[s.sid] = await get_instance(self.hass).async_add_executor_job(self._history_sync, s, sorted(events, key=lambda x: x["ts"]))
        self.history_view = view
        self._notify()

    def _history_sync(self, s: SourceState, events: list[dict[str, Any]]) -> dict[str, Any]:
        """Timedata for kilden og dens rum de seneste HISTORY_DAYS døgn → flow pr. time, nætter og før/efter pr. ændring."""
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - timedelta(days=HISTORY_DAYS)
        # Kildens rum – ikke varmecentralen (fx et uopvarmet teknikrum), som varmes af rørene og ville trække snittet skævt
        plant = self._id(CONF_PLANT_ROOM)
        rooms = [r for r in self.rooms_cfg if r.get("source") == s.sid and r["key"] != plant]
        room_ids = {r["key"] for r in rooms}
        outdoor = self._id(CONF_OUTDOOR)
        sup, ret, heat = s.eid(CONF_LOOP_SUPPLY), s.eid(CONF_LOOP_RETURN), s.eid(CONF_HEAT)
        want = room_ids | {sup, ret, heat} | ({outdoor} if outdoor else set())
        stats = statistics_during_period(self.hass, start, end, want, "hour", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        rows: dict[int, dict[str, Any]] = {}
        for stat_id, lst in stats.items():
            for x in lst:
                rows.setdefault(int(_ts(x["start"])), {})[stat_id] = x
        pump_min: dict[int, float] = {}
        if pe := s.eid(CONF_LOOP_PUMP):
            a = max(start, end - timedelta(days=BACKFILL_DAYS))
            res = history.get_significant_states(self.hass, a, end, [pe], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(pe, []) if isinstance(x, State)
                  and x.state not in ("unknown", "unavailable")]
            pump_min = agg.minutes_per_hour(agg.intervals(ch, end.timestamp()), a.timestamp(), end.timestamp())
        ign = [(e["ts"], max(e["til"], e["ts"] + 3600)) for e in events if e["ignorer"]]
        valves = [(r["key"], r["name"] or r["key"]) for r in rooms if r.get("valve")]
        hrows, room_t, q_h, t_out, vmin = [], {}, {}, {}, {}
        for ts in sorted(rows):
            r = rows[ts]

            def val(eid: str | None, fld: str) -> float | None:
                return _num((r.get(eid) or {}).get(fld)) if eid else None

            sc = s.collected.get(str(ts), {})
            v = (self.collected.get(str(ts), {}) or {}).get("v") or {}
            room_t[ts] = {k: val(k, "mean") for k in room_ids}
            q_h[ts], t_out[ts], vmin[ts] = val(heat, "change"), val(outdoor, "mean"), v
            if any(a <= ts < b for a, b in ign):
                continue  # fx følere i en kop – timen tæller ikke
            hrows.append({"ts": ts, "q": q_h[ts], "sup": val(sup, "mean"), "ret": val(ret, "mean"), "comp": sc.get("comp"),
                          "dhw": sc.get("dhw"), "df": sc.get("df"), "pump": pump_min.get(ts) if pe else None, "v": v,
                          "vs": (self.collected.get(str(ts), {}) or {}).get("vs") or {}})
        flows = steady_flows(hrows, valves)
        first = dt_util.as_local(start) + timedelta(days=1)
        nts = hist_nights(room_t, q_h, t_out, vmin, [(r["key"], r["name"] or r["key"]) for r in rooms], valves, flows,
                          first, dt_util.as_local(end))
        now_ts = end.timestamp()
        last = flows[-1] if flows and flows[-1]["ts"] >= now_ts - 2 * 3600 else None
        # Ændringer for denne kilde (en begivenhed, der nævner en anden kilde – fx luft-luft-enheden – hører ikke til her)
        changes = [{"navn": e["navn"], "tid": _ts_local_iso(e["ts"]), "ignorer": e["ignorer"], **hist_compare(e["ts"], nts, flows)}
                   for e in events if start.timestamp() <= e["ts"] <= now_ts and e.get("kilde") in (None, s.sid)]
        return {"nu": {"flow": last["flow"], "mønster": last["mønster"], "tid": _ts_local_iso(last["ts"]), "dt": last["dt"], "q": last["q"]}
                if last else None,
                "seneste": ({"flow": flows[-1]["flow"], "mønster": flows[-1]["mønster"], "tid": _ts_local_iso(flows[-1]["ts"])} if flows else None),
                "typisk": typical_flows(flows, now_ts - 7 * 86400), "nætter": nts[-14:], "ændringer": changes[-8:],
                "åben": {**open_shares(hrows, valves, lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat(),
                                       virtual=[(r["key"], r["name"] or r["key"]) for r in rooms if r.get("always_open") and not r.get("valve")]),
                         "altid": [r["name"] or r["key"] for r in rooms if r.get("always_open")],
                         "bånd": self.setting(CONF_COMFORT_OFFSET)},
                "timer": len(flows), "fra": _ts_local_iso(start.timestamp())}

    async def _on_night(self, _now: datetime) -> None:
        await self.async_calibrate()

    async def _on_house_tick(self, _now: datetime) -> None:
        if self._stopped:
            return
        await self._house_tick()
        self._notify()

    async def _on_quarter(self, _now: datetime) -> None:
        """Med Varmemodels egne zoner: skifter zonen ved kvarteret (fx et kvarter over prisloftet), lægges planen om med
        det samme – som når en »blokering lige nu«-entitet skifter."""
        if self._stopped or not self.zones_used:
            return
        z = self.zone_now()
        if z != self._zone_seen:
            self._zone_seen = z
            await self._on_replan(dt_util.now())

    @callback
    def _on_onoff(self, event: Any) -> None:
        """Varmepumpens tænd/sluk skiftede: termostater og cirkulation om 35 s (et enkelt fejlaflæst »slukket« må ikke
        flytte termostaterne)."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or new.state == old.state or self._stopped:
            return
        if self._house_pending is not None:
            self._house_pending()
        self._house_pending = async_call_later(self.hass, 35, self._house_later)

    async def _house_later(self, _now: Any) -> None:
        self._house_pending = None
        if not self._stopped:
            await self._house_tick()
            self._notify()

    async def _on_hour(self, _now: datetime) -> None:
        await self.async_collect()
        self.store.async_delay_save(self._data, 300)

    async def _on_today(self, _now: datetime | None) -> None:
        """Dagens COP for hver vandbåren kilde (5-minutters portioner siden midnat), hvert kvarter."""
        for s in self.sources.values():
            if s.kind != SOURCE_HYDRONIC:
                # Luft-luft uden afrimningsføler: afrimningerne læses af el-effekten (til visning og isvagt)
                if s.conf.get(CONF_EL_POWER) and not s.eid(CONF_DEFROST):
                    try:
                        res = await get_instance(self.hass).async_add_executor_job(self._air_defrost_sync, s)
                        if res:
                            self.air.setdefault(s.sid, {}).update(res)
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("Afrimninger for %s kunne ikke læses", s.name)
                continue
            try:
                s.today = await get_instance(self.hass).async_add_executor_job(self._today_sync, s) or {}
            except Exception:  # noqa: BLE001 – en diagnose må ikke vælte resten
                _LOGGER.exception("COP i dag fejlede")
            try:
                s.health = await get_instance(self.hass).async_add_executor_job(self._health_sync, s) or {}
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Dagens driftstal fejlede")
            try:
                res = await get_instance(self.hass).async_add_executor_job(self._ice_sync, s)
                if res:
                    new, s.ice = res
                    s.slots.update(new)  # i hovedtråden: de gemte portioner må ikke ændres, mens de gemmes
                    self._ice_follow(s)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Isvagten fejlede")
        self._notify()

    # ------------------------------------------------------------ varmt vand
    def _dhw_learn_sync(self, s: SourceState) -> dict[str, Any] | None:
        """Tankens model lært af de seneste ti døgns målinger (``dhw.learn_tank``): tanktemperaturen, varmepumpens
        opvarmninger, målet i varmepumpen og elmåleren."""
        tank, dhw, tgt, el, comp = (s.eid(k) for k in (CONF_DHW_TEMP, CONF_DHW, CONF_DHW_TARGET, CONF_ELECTRICITY, CONF_COMPRESSOR))
        heat_e, heat_p = s.eid(CONF_DHW_HEATER), s.eid(CONF_DHW_HEATER_POWER)
        if not tank:
            return None
        end = dt_util.utcnow()
        start = end - timedelta(days=10)
        ids = [e for e in (tank, dhw, tgt, comp, heat_e, heat_p) if e]
        res = history.get_significant_states(self.hass, start, end, ids, include_start_time_state=True, significant_changes_only=False)
        temps = [(z.last_updated.timestamp(), v) for z in res.get(tank, []) if isinstance(z, State) and (v := _num(z.state)) is not None]
        ch = [(z.last_changed.timestamp(), z.state == "on") for z in res.get(dhw, []) if isinstance(z, State) and z.state not in ("unknown", "unavailable")] if dhw else []
        hp_runs = agg.intervals(ch, end.timestamp()) if ch else []
        runs = hp_runs
        h_on: list[tuple[float, bool]] = []
        if heat_e:
            # Elpatronen er med i opvarmningerne (0.47.0): den kan varme alene (varmepumpen starter ikke over sin egen grænse)
            # eller tage toppen, når varmepumpen er stoppet – og dens el er med i prisen pr. grad
            h_on = [(z.last_changed.timestamp(), z.state == "on") for z in res.get(heat_e, []) if isinstance(z, State)
                    and z.state not in ("unknown", "unavailable")]
            runs = merge_runs(hp_runs + (agg.intervals(h_on, end.timestamp()) if h_on else []))
        targets = []
        plain = bool(tgt) and tgt.split(".", 1)[0] in ("sensor", "number", "input_number")  # ellers står målet i attributten temperature
        for z in res.get(tgt, []) if tgt else []:
            if isinstance(z, State) and (v := _num(z.state) if plain else _num(z.attributes.get("temperature"))) is not None:
                targets.append((z.last_updated.timestamp(), v))
        cum: list[tuple[float, float]] = []
        if el and runs:
            st = statistics_during_period(self.hass, start, end, {el}, "5minute", {"energy": "kWh"}, {"change"})
            tot = 0.0
            for x in st.get(el, []):
                cum.append((_ts(x["start"]), tot))
                tot += max(0.0, _num(x.get("change")) or 0.0)
            if h_on and cum:
                pw = None
                if heat_p:
                    unit_kw = str((self.hass.states.get(heat_p).attributes.get("unit_of_measurement") if self.hass.states.get(heat_p) else "W") or "W").lower() == "kw"
                    pw = [(z.last_updated.timestamp(), v if unit_kw else v / 1000) for z in res.get(heat_p, [])
                          if isinstance(z, State) and (v := _num(z.state)) is not None]
                hcum = heater_energy(h_on, pw, self.setting("dhw_heater_kw"), end.timestamp())
                cum = [(t, round(v + (_at_series(hcum, t) or 0.0), 4)) for t, v in cum]
        plant = self._state_num(self._id(CONF_PLANT_ROOM)) if self._id(CONF_PLANT_ROOM) else None
        prev = (self.air.get(f"dhw:{s.sid}") or {}).get("model")
        m = learn_tank(temps, runs, lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).hour, plant if plant is not None else 20.0,
                       targets=targets or None, el=cum or None, prev=TankModel.from_dict(prev) if prev else None,
                       gap_runs=hp_runs if heat_e else None)
        if comp and runs:
            # Pausen i rumvarmen, når en opvarmning slutter (kompressoren står ved skiftet tilbage)
            cc = [(z.last_changed.timestamp(), z.state == "on") for z in res.get(comp, []) if isinstance(z, State) and z.state not in ("unknown", "unavailable")]
            if (pz := run_pause(runs, agg.intervals(cc, end.timestamp()) if cc else [])) is not None:
                m.pause = pz
        return {**m.as_dict(), "t": round(end.timestamp())}

    def _dhw_heater_on(self, s: SourceState) -> bool:
        """Elpatronen i tanken er tændt lige nu (kun med en valgt elpatron-føler)."""
        st = self.hass.states.get(s.eid(CONF_DHW_HEATER) or "")
        return st is not None and st.state == "on"

    def _dhw_heater_kw(self, s: SourceState) -> float:
        """Elpatronens effekt (kW): effektmåleren, når der er valgt en, ellers »Elpatronens effekt«."""
        if (pe := s.eid(CONF_DHW_HEATER_POWER)) and (st := self.hass.states.get(pe)) and (v := _num(st.state)) is not None:
            return max(0.0, v if str(st.attributes.get("unit_of_measurement") or "W").lower() == "kw" else v / 1000)
        return self.setting("dhw_heater_kw")

    def _dhw_heater_tick(self, s: SourceState, now: float, on: bool) -> dict[str, Any] | None:
        """Elpatronens el i dag (kWh el): effekten siden sidste gennemregning lagt til, mens den var tændt (0.47.0). Den
        regnes ved hvert skift af elpatronen og hver gennemregning, så den sidst kendte effekt gælder til næste gang."""
        if not s.eid(CONF_DHW_HEATER):
            return None
        st = self.air.setdefault(f"heater:{s.sid}", {})
        day = dt_util.now().date().isoformat()
        t, p = _num(st.get("t")), _num(st.get("kw"))
        if t is not None and p is not None and 0 < now - t < 3 * 3600:
            st["kwh"] = round(float(st.get("kwh") or 0.0) + p * (now - t) / 3600, 3)
        if st.get("day") != day:
            st.update(day=day, kwh=0.0, runs=0)
        if on and not st.get("on"):
            st["runs"] = int(st.get("runs") or 0) + 1
            st["since"] = round(now)
        kw = self._dhw_heater_kw(s) if on else 0.0
        st.update(t=round(now, 1), kw=round(kw, 3), on=on)
        return {"on": on, "kw": round(kw, 2), "kwh_today": round(float(st.get("kwh") or 0.0), 2), "runs_today": int(st.get("runs") or 0),
                "since": st.get("since") if on else None, "measured": bool(s.eid(CONF_DHW_HEATER_POWER))}

    def dhw_priority(self) -> str:
        """Varmt vands egen prioritet (økonomi – balance – komfort)."""
        v = self.settings.get(DHW_PRIORITY)
        return v if v in PRIORITIES else PRIORITY_DEFAULT

    async def async_set_dhw_priority(self, option: str) -> None:
        self.settings[DHW_PRIORITY] = option
        await self._save()
        await self.async_replan()

    def dhw_time(self, key: str) -> str:
        return str(self.settings.get(key) or dict(DHW_TIMES)[key])

    async def async_set_dhw_time(self, key: str, value: str) -> None:
        self.settings[key] = value
        await self._save()
        await self.async_replan()

    def _dhw_use(self) -> list[bool] | None:
        """Brugstiden for varmt vand som 24 timer på døgnet, når brugeren har sat den (fra ≠ til); ellers None = den lærte."""
        try:
            a, b = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in (self.dhw_time("dhw_use_start"), self.dhw_time("dhw_use_end")))
        except (ValueError, IndexError):
            return None
        if a == b:
            return None
        # en time er brugstid, når den rører perioden (fra kl. 06:30 tæller timen kl. 06 med)
        return [(lambda lo, hi: (a < hi and b > lo) if a < b else (hi > a or lo < b))(h * 60, h * 60 + 60) for h in range(24)]

    def dhw_control(self, s: SourceState) -> bool:
        return bool(self.settings.get(f"{s.sid}.{DHW_CONTROL}"))

    async def async_set_dhw_control(self, s: SourceState, on: bool) -> None:
        self.settings[f"{s.sid}.{DHW_CONTROL}"] = bool(on)
        await self._save()
        await self.async_replan()

    @staticmethod
    def _dhw_target_of(st: State | None) -> float | None:
        """Målet for varmt vand, som en entitet viser det (føler/tal: tilstanden; climate/water_heater: temperature)."""
        if st is None:
            return None
        return _num(st.state) if st.domain in ("sensor", "number", "input_number") else _num(st.attributes.get("temperature"))

    def _dhw_seen(self, sw_e: str | None, tg_e: str | None = None) -> tuple[bool | None, float | None]:
        """Varmt vand, som entiteterne viser det: (til/fra, mål). None = ukendt (mangler eller svarer ikke).
        Uden egen mål-entitet læses målet fra til/fra-entiteten (en water_heater har begge dele)."""
        sw = self.hass.states.get(sw_e or "")
        on = None if sw is None or sw.state in ("unknown", "unavailable") else (
            sw.state not in ("off", "idle") if sw.domain in ("water_heater", "climate") else sw.state == "on")
        tg = self.hass.states.get(tg_e or "") if tg_e else (sw if sw is not None and sw.domain in ("water_heater", "climate") else None)
        return on, self._dhw_target_of(tg)

    async def _dhw_plan(self, s: SourceState, hours: list[PlanHour], now: float) -> None:
        """Planen for varmt vand: med en tankføler læres tanken af målingerne, og opvarmningerne lægges i de billigste
        frie timer, så tanken holder »mindst« i brugstiden – også gennem en lang blokering, så godt det kan lade sig gøre.
        Ved siden af vises, hvad varmepumpen faktisk står på. Planen skrives kun til varmepumpen, når »Varmemodel styrer
        varmt vand« er slået til (``_dhw_apply``)."""
        tank_e = s.eid(CONF_DHW_TEMP)
        if not tank_e or not hours:
            self.dhw.pop(s.sid, None)
            return
        self._dhw_hours[s.sid] = hours
        st = self.air.setdefault(f"dhw:{s.sid}", {})
        if not st.get("model") or now - float((st.get("model") or {}).get("t") or 0) > 86400 or "pause" not in st["model"]:
            # Læres ved første plan og derefter en gang i døgnet (og igen, når modellen er fra en ældre udgave)
            m = await get_instance(self.hass).async_add_executor_job(self._dhw_learn_sync, s)
            if m:
                st["model"] = m
        tank = self._state_num(tank_e)
        if tank is None:
            self.dhw[s.sid] = {**(self.dhw.get(s.sid) or {}), "tank": None, "updated": now}
            return
        model = TankModel.from_dict(st.get("model"))
        t_min, t_normal, t_high = (self.setting(k) for k in ("dhw_min", "dhw_normal", "dhw_high"))
        if s.eid(CONF_DHW_BOOST):
            boost_st = self.hass.states.get(s.eid(CONF_DHW_BOOST) or "")
            boost = boost_st is not None and boost_st.state == "on"
        else:
            boost = self.flag(BATH_NOW, s)  # Varmemodels egen »Bad nu« (0.47.0), der slår sig selv fra
        run_min = max(1.0, (t_normal - t_min) / model.heat) if model.heat > 0 else 30.0  # en almindelig opvarmnings længde

        def blocked(h: PlanHour) -> bool:
            # en delvist fri time kan bruges, når den frie del ligger først og er lang nok til en opvarmning
            return h.blocked or (h.free < 1 and (h.free_end or h.free * 60 < run_min))

        hrs = [DhwHour(ts=h.ts, price=h.price, blocked=blocked(h), hour=dt_util.as_local(dt_util.utc_from_timestamp(h.ts)).hour) for h in hours
               if h.ts + 3600 > now]
        if not hrs:
            return
        frac0 = min(1.0, max(0.0, (hrs[0].ts + 3600 - now) / 3600))
        use = self._dhw_use()
        prio = self.dhw_priority()
        # Varmepumpen nu: til/fra og målet, så planen kan sammenlignes med det, der står i varmepumpen
        on, tg_v = self._dhw_seen(s.eid(CONF_DHW_SWITCH), s.eid(CONF_DHW_TARGET))
        run_st = self.hass.states.get(s.eid(CONF_DHW) or "")
        # en opvarmning i gang regnes færdig til det mål, varmepumpen står på – også når varmepumpen selv er stoppet, men
        # tanken stadig stiger mod målet (fx en elpatron, der tager toppen over kompressorens egen grænse, 0.44.3: uden det
        # slukkede Varmemodel varmt vand ved 42 °C, tre sekunder efter kompressoren stoppede, og målet 45 °C blev aldrig nået)
        hp_on = run_st is not None and run_st.state == "on"
        # Elpatronen alene er også en opvarmning (0.47.0): 30/11-2026 kl. 06:17 startede varmepumpen ikke (tanken lå over dens
        # egen startgrænse), elpatronen tog over efter sine 10 minutter – og Varmemodel slukkede ved planens slut kl. 06:47
        # midt i opvarmningen, ved 42,4 °C mod målet 45 °C
        heater_on = self._dhw_heater_on(s)
        run_on = hp_on or heater_on
        heater = self._dhw_heater_tick(s, now, heater_on)
        fin = finishing(st.get("fin"), run_on, on, tank, tg_v, now, DHW_FINISH_GAP, DHW_FINISH_RISE, DHW_FINISH_WAIT_S, DHW_FINISH_MAX_S,
                        DHW_FINISH_START_S)
        if run_on or fin:
            st["last_run"] = round(now)  # til vagten: en pause lige efter en opvarmning er ikke en fejl
        if fin:
            st["fin"] = fin
        else:
            st.pop("fin", None)
        tail = bool(fin) and not run_on  # varmepumpen er stoppet, men tanken kører færdig
        if tail and not self._stopped and not self._dhw_pending.get(f"r:{s.sid}"):
            # se til tanken igen om lidt: stiger den stadig?
            self._dhw_pending[f"r:{s.sid}"] = async_call_later(self.hass, DHW_FINISH_CHECK_S, partial(self._dhw_refresh, s.sid))
        going = tg_v if ((run_on or tail) and on and tg_v is not None and tg_v > tank) else None
        plan = await self.hass.async_add_executor_job(
            partial(plan_dhw, hrs, tank, model, t_min, t_normal, t_high, prio, boost, frac0, use, going))
        actual = None if on is None else ("off" if not on else "high" if tg_v is not None and tg_v >= t_high - 0.25 and t_high > t_normal else "normal")
        ctl = self.dhw_control(s)
        self.dhw[s.sid] = {"plan": plan, "tank": tank, "model": st.get("model"), "learned": bool(model.hours or model.runs),
                           "limits": {"min": t_min, "normal": t_normal, "high": t_high}, "boost": boost, "priority": prio,
                           "running": going is not None, "tail": tail and going is not None, "stalled": st.get("stalled"),
                           "use": plan.get("use"), "use_set": use is not None, "control": ctl,
                           "actual": {"state": actual, "target": tg_v}, "agree": None if actual is None else actual == plan["state"],
                           "writes": st.get("writes") if st.get("day") == dt_util.now().date().isoformat() else 0, "last": st.get("last"),
                           "fallback": st.get("fallback"), "heater": heater,
                           # den del af hver time, varmt vand tager fra rumvarmen (opvarmningen + pausen omkring den) – kun når
                           # Varmemodel selv styrer varmt vand, ellers er det ikke denne plan, der kører
                           "busy": ({x["ts"]: round(min(0.9, (x["min"] + model.pause) / 60), 2) for x in plan["hours"] if x["run"]} if ctl else {}),
                           "updated": now}

    async def _dhw_write_onoff(self, eid: str, on: bool) -> None:
        """Varmt vand til/fra på en entitet: kontakt (til/fra) eller water_heater (driftstilstand)."""
        dom = eid.split(".", 1)[0]
        if dom == "water_heater":
            st = self.hass.states.get(eid)
            modes = [m for m in (st.attributes.get("operation_list") or [] if st else []) if m != "off"]
            mode = "off" if not on else ("heat_pump" if "heat_pump" in modes or not modes else modes[0])
            await self.hass.services.async_call("water_heater", "set_operation_mode", {"entity_id": eid, "operation_mode": mode}, blocking=True)
        else:
            await self.hass.services.async_call(dom, "turn_on" if on else "turn_off", {"entity_id": eid}, blocking=True)

    def _dhw_clamp(self, eid: str | None, target: float | None) -> float | None:
        """Målet holdt inden for det, entiteten tager imod (min_temp/max_temp eller min/max) – ellers ville et mål uden for
        området blive skrevet igen og igen."""
        st = self.hass.states.get(eid or "")
        if target is None or st is None:
            return target
        lo, hi = (_num(st.attributes.get(k)) for k in (("min", "max") if st.domain in ("number", "input_number") else ("min_temp", "max_temp")))
        return min(max(target, lo if lo is not None else target), hi if hi is not None else target)

    async def _dhw_write_target(self, eid: str, target: float) -> bool:
        """Varmt vands mål på en entitet, der kan skrives til (climate, water_heater, number); en føler kan ikke."""
        dom = eid.split(".", 1)[0]
        if dom in ("climate", "water_heater"):
            await self.hass.services.async_call(dom, "set_temperature", {"entity_id": eid, "temperature": target}, blocking=True)
        elif dom in ("number", "input_number"):
            await self.hass.services.async_call(dom, "set_value", {"entity_id": eid, "value": target}, blocking=True)
        else:
            return False
        return True

    def _dhw_later(self, s: SourceState, delay: float) -> None:
        """Tjek varmt vand igen om lidt: slog skrivningen igennem? Højst ét ventende tjek pr. kilde."""
        sid = s.sid
        if self._stopped or self._dhw_pending.get(sid):
            return

        async def _again(_now: Any) -> None:
            self._dhw_pending.pop(sid, None)
            if self._stopped:
                return
            try:
                async with self._replan_lock:
                    await self._dhw_apply(s, time.time(), recheck=True)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("%s: tjek af varmt vand fejlede", s.name, exc_info=True)

        self._dhw_pending[sid] = async_call_later(self.hass, delay, _again)

    async def _dhw_apply(self, s: SourceState, now: float, recheck: bool = False) -> None:
        """Skriv planens varmt vand til varmepumpen, når »Varmemodel styrer varmt vand« er slået til.

        Fra / til med mål: først målet, så til – som man ville gøre det i hånden. I en blokering (også et dyrt kvarter lige
        nu) er det fra, medmindre »bad nu« er tændt. En opvarmning, der er i gang, får lov at køre færdig, når planen
        skifter til fra uden for en blokering (et stop midt i den er endnu et kompressorstop). Der skrives kun ved en
        forskel; ``ONOFF_VERIFY_S`` efter tjekkes det (``recheck``), og står varmepumpen ikke som ønsket – eller svarer den
        primære entitet ikke – skrives der til reserven (fx producentens sky)."""
        if self._stopped or not self.dhw_control(s):
            return
        d = self.dhw.get(s.sid) or {}
        plan = d.get("plan")
        sw_e, tg_e, fb_e = s.eid(CONF_DHW_SWITCH), s.eid(CONF_DHW_TARGET), s.eid(CONF_DHW_FALLBACK)
        if not plan or not sw_e:
            return
        if recheck:
            # Efter en skrivning: vis det, varmepumpen står på nu – ikke det, den stod på, da planen blev lagt (0.44.0:
            # »Varmepumpen: on (højt) – planen er en anden« stod i op til et kvarter, efter Varmemodel selv havde slukket)
            on2, tg2 = self._dhw_seen(sw_e, tg_e)
            lim = d.get("limits") or {}
            th, tn = lim.get("high"), lim.get("normal")
            act2 = None if on2 is None else ("off" if not on2 else "high" if tg2 is not None and th is not None and tn is not None
                                             and tg2 >= th - 0.25 and th > tn else "normal")
            d["actual"], d["agree"] = {"state": act2, "target": tg2}, (None if act2 is None else act2 == plan["state"])
            self._notify()
        st = self.air.setdefault(f"dhw:{s.sid}", {})
        day = dt_util.now().date().isoformat()
        if st.get("day") != day:
            st["day"], st["writes"] = day, 0
        want, target = plan["state"], plan["target"]
        first = (plan.get("hours") or [{}])[0]
        blocked = (self.live_blocked() or bool(first.get("blocked"))) and not d.get("boost")
        if blocked:
            want, target = "off", None
        run_st = self.hass.states.get(s.eid(CONF_DHW) or "")
        hp_running = run_st is not None and run_st.state == "on"
        running = hp_running or self._dhw_heater_on(s)  # elpatronen alene er også en opvarmning i gang (0.47.0)
        writable = ("climate", "water_heater", "number", "input_number")

        def diff(on_now: bool | None, cur_t: float | None, t_eid: str) -> tuple[bool, bool, float | None]:
            """(sluk nu, tænd nu, mål der skal skrives) set fra én entitets side."""
            off_now = want == "off" and on_now is not False and (blocked or not running)  # en opvarmning i gang kører færdig uden for en blokering
            on_needed = want != "off" and on_now is not True
            g = self._dhw_clamp(t_eid, target) if want != "off" and t_eid.split(".", 1)[0] in writable else None
            return off_now, on_needed, g if g is not None and (cur_t is None or abs(cur_t - g) >= 0.5) else None

        on_now, cur_t = self._dhw_seen(sw_e, tg_e)
        self._dhw_watch(s, st, d, want, cur_t if cur_t is not None else target, on_now, running or bool(d.get("tail")), blocked, now,
                        hp_running)
        ok = on_now is not None
        # målet kan kun skrives til en entitet, der kan sættes (en føler viser det kun)
        off_now, on_needed, t_needed = diff(on_now, cur_t, tg_e or sw_e)
        if ok and not (off_now or on_needed or t_needed is not None):
            st.pop("retry", None)
            return
        if st.get("writes", 0) >= DHW_MAX_WRITES:
            if not st.get("stopped"):
                st["stopped"] = True
                _LOGGER.warning("%s: over %s skrivninger til varmt vand i dag – Varmemodel holder pause til i morgen", s.name, DHW_MAX_WRITES)
            return
        st.pop("stopped", None)
        wrote: list[str] = []
        via = "primary"
        try:
            if ok and not recheck:
                if off_now:
                    await self._dhw_write_onoff(sw_e, False)
                    wrote.append("off")
                if t_needed is not None and await self._dhw_write_target(tg_e or sw_e, t_needed):
                    wrote.append(f"mål {t_needed:.0f} °C")
                if on_needed:
                    await self._dhw_write_onoff(sw_e, True)
                    wrote.append("on")
            elif fb_e:
                # Tjekket viser, at varmepumpen ikke står som ønsket – eller den primære entitet svarer ikke: skriv til
                # reserven, hvis den heller ikke viser det ønskede
                via = "fallback"
                f_on, f_t = self._dhw_seen(fb_e)
                f_off, f_onn, f_tn = diff(f_on, f_t, fb_e)
                if f_tn is not None and await self._dhw_write_target(fb_e, f_tn):
                    wrote.append(f"reserve: mål {f_tn:.0f} °C")
                if f_off or f_onn:
                    await self._dhw_write_onoff(fb_e, want != "off")
                    wrote.append("reserve: til" if want != "off" else "reserve: fra")
                if wrote:
                    st["fallback"] = {"t": round(now), "state": want}
                    _LOGGER.warning("%s: varmt vand stod ikke som ønsket (%s) – skrevet via reserven", s.name, want)
            elif not st.get("retry"):
                st["retry"] = round(now)
                _LOGGER.warning("%s: varmt vand står ikke som ønsket (%s), og der er ingen reserve at skrive til", s.name, want)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("%s: kunne ikke skrive varmt vand (%s)", s.name, want, exc_info=True)
        if wrote:
            st["writes"] = st.get("writes", 0) + len(wrote)
            st["last"] = {"t": round(now), "state": want, "target": target, "wrote": wrote, "via": via}
            d["writes"], d["last"], d["fallback"] = st["writes"], st["last"], st.get("fallback")
            self._notify()  # »seneste skrivning« på føleren med det samme
        if not recheck:
            self._dhw_later(s, ONOFF_VERIFY_S)

    def _dhw_watch(self, s: SourceState, st: dict[str, Any], d: dict[str, Any], want: str, target: float | None,
                   on_now: bool | None, running: bool, blocked: bool, now: float, hp_running: bool | None = None) -> None:
        """Vagt på virkningen (0.45.0): varmt vand er slået til med et mål over tanken, men varmepumpen varmer ikke, og
        tanken stiger ikke. Efter DHW_WATCH_S sendes én driftsbesked, og kortet viser det. Når varmepumpen så går i gang,
        rettes tankens startgrænse til det, der blev set – så planen ved, hvor langt ned tanken skal, før der kan varmes.

        29/11-2026 stod varmt vand »on« i fire timer uden opvarmning, fordi varmepumpens egen startgrænse lå under tanken,
        og kortet viste, at alt var i orden."""
        key = f"dhw:{s.sid}"
        tank = self._state_num(s.eid(CONF_DHW_TEMP))
        stalled = st.get("stalled")
        if running:
            if stalled and hp_running is not False and tank is not None and target is not None and isinstance(st.get("model"), dict):
                # nu gik den i gang: så langt under målet skulle tanken altså ned (kun varmepumpen selv – elpatronen
                # siger intet om varmepumpens startgrænse)
                seen = min(DHW_GAP_MAX, round(target - tank + 0.2, 1))
                if seen > float(st["model"].get("gap") or 0.0):
                    st["model"] = {**st["model"], "gap": seen, "gap_t": round(now - 600)}
                    _LOGGER.info("%s: varmt vand gik først i gang %.1f °C under målet – startgrænsen er rettet", s.name, seen)
            st.pop("wait", None)
            st.pop("stalled", None)
            d.pop("stalled", None)
            self._drift_clear(key)
            return
        waiting = (want != "off" and on_now is True and not blocked and tank is not None and target is not None
                   and tank < target - DHW_FINISH_GAP and now - float(st.get("last_run") or 0.0) > DHW_WATCH_AFTER_RUN_S)
        if not waiting:
            st.pop("wait", None)
            if want == "off" or on_now is False:
                st.pop("stalled", None)
                d.pop("stalled", None)
            return
        w = st.get("wait")
        if not w or tank >= float(w["tank"]) + DHW_FINISH_RISE:
            st["wait"] = {"t": round(now), "tank": tank}  # begynder at vente – eller tanken stiger: noget varmer
            return
        if now - float(w["t"]) < DHW_WATCH_S or stalled:
            return
        st["stalled"] = d["stalled"] = {"t": w["t"], "tank": round(tank, 1), "target": target}
        mins = round((now - float(w["t"])) / 60)
        self._drift_msg(key, "Varmt vand: varmepumpen varmer ikke",
                        _dk_txt(f"Varmt vand har været slået til i {mins} min., men tanken står på {tank:.1f} °C."),
                        _dk_txt(f"{s.name}: varmt vand har været slået til i {mins} min. med målet {target:.0f} °C, men varmepumpen "
                                f"varmer ikke, og tanken står på {tank:.1f} °C. Varmepumpens egen startgrænse ligger formentlig "
                                f"lavere. Tjek dens indstillinger for varmt vand, hvis tanken skal varmes nu."))
        self._notify()

    @callback
    def _on_dhw_state(self, event: Any) -> None:
        """»Bad nu« skifter, eller en opvarmning begynder/slutter: læg planen for varmt vand igen og skriv den."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or new.state == old.state or new.state in ("unavailable", "unknown") or old.state in ("unavailable", "unknown"):
            return
        eid = event.data.get("entity_id")
        for s in self.sources.values():
            key = f"r:{s.sid}"  # højst én ventende ny plan pr. kilde (afmeldes ved stop sammen med tjekkene)
            if (eid in (s.eid(CONF_DHW_BOOST), s.eid(CONF_DHW), s.eid(CONF_DHW_HEATER)) and s.eid(CONF_DHW_TEMP)
                    and not self._dhw_pending.get(key) and not self._stopped):
                self._dhw_pending[key] = async_call_later(self.hass, 3, partial(self._dhw_refresh, s.sid))

    @callback
    def _on_dhw_tank(self, event: Any) -> None:
        """Tanken krydser »mindst« nedad: læg planen for varmt vand igen og skriv den med det samme (0.44.1: 29/11-2026 tømte
        flere bade tanken fra 50 til 14 °C på et kvarter, og opvarmningen begyndte først ved næste faste gennemregning)."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or self._stopped:
            return
        a, b = _num(old.state), _num(new.state)
        if a is None or b is None or b >= a:
            return
        eid = event.data.get("entity_id")
        for s in self.sources.values():
            t_min = ((self.dhw.get(s.sid) or {}).get("limits") or {}).get("min")
            key = f"r:{s.sid}"
            if s.eid(CONF_DHW_TEMP) == eid and t_min is not None and a >= t_min > b and not self._dhw_pending.get(key):
                self._dhw_pending[key] = async_call_later(self.hass, 3, partial(self._dhw_refresh, s.sid))

    async def _dhw_refresh(self, sid: str, _now: Any = None) -> None:
        self._dhw_pending.pop(f"r:{sid}", None)
        s = self.sources.get(sid)
        hours = self._dhw_hours.get(sid)
        if s is None or self._stopped or not hours:
            return
        try:
            async with self._replan_lock:
                now = time.time()
                await self._dhw_plan(s, hours, now)
                await self._dhw_apply(s, now)
            self._notify()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("%s: varmt vand kunne ikke planlægges efter et skift", s.name)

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
        learned = [float(v) for v in (a.get("w") or {}).values() if _num(v)]
        d = power_defrosts(pts, 0.5 * min(learned) if learned else 150.0, off)
        return {"p_off": round(off, 1),
                "defrost": {"n": len(d), "last": round(d[-1][1]) if d else None, "t": round(end.timestamp()),
                            "list": [[round(x), round(y), round(z)] for x, y, z in d[-12:]]}}

    def _ice_sync(self, s: SourceState) -> tuple[dict[str, list[float]], dict[str, Any]] | None:
        """Isvagten for en vandbåren kilde: portionerne i stabil drift fra de seneste to døgn (nye), og de seneste
        driftscyklussers ydelse vurderet mod husets egne tidligere (``frost_cycles``/``ice_watch``). Afrimningerne det
        seneste døgn følger med til visningen."""
        heat, el, flow, comp_id, df_id = (s.eid(k) for k in (CONF_HEAT, CONF_ELECTRICITY, CONF_FLOW, CONF_COMPRESSOR, CONF_DEFROST))
        out = self._id(CONF_OUTDOOR)
        if not (heat and el and out and flow and comp_id and df_id):
            return None
        end = dt_util.utcnow()
        start = end - timedelta(hours=48)
        stats = statistics_during_period(self.hass, start, end, {heat, el, out, flow}, "5minute", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        five: dict[int, dict[str, float | None]] = {}
        for stat_id, key, fld in ((heat, "q", "change"), (el, "e", "change"), (out, "t_out", "mean"), (flow, "t_flow", "mean")):
            for x in stats.get(stat_id, []):
                five.setdefault(int(_ts(x["start"])), {})[key] = _num(x.get(fld))

        def ivs(key: str) -> list[tuple[float, float]]:
            eid = s.eid(key)
            if not eid:
                return []
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(eid, []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]
            return agg.intervals(ch, end.timestamp())

        defrost = ivs(CONF_DEFROST)
        new = {str(sl.ts): [round(sl.q, 4), round(sl.e, 4), round(sl.t_out, 2), round(sl.t_flow, 2), sl.run_min]
               for sl in steady_slots(five, ivs(CONF_COMPRESSOR), defrost, ivs(CONF_DHW))}
        now = end.timestamp()
        rows = {**dict(s.slots), **new}  # øjebliksbillede af de gemte + de nye
        slots = [Slot(int(k), *v) for k, v in rows.items() if int(k) >= now - (ICE_REF_DAYS + 1) * 86400]
        cycles = frost_cycles(slots, (s.accepted.get("cop_steady") or {}).get("extra"))
        w = ice_watch(cycles, now, (self.air.get(f"ice:{s.sid}") or {}).get("hold"))
        w["fade"] = frost_fade([c for c in cycles if c["t"] >= now - ICE_REF_DAYS * 86400])
        day = [(a, b) for a, b in defrost if b >= now - 86400]
        gaps = [y[0] - x[0] for x, y in zip(day, day[1:]) if y[0] - x[0] < 4 * 3600]  # længere ophold er pauser, ikke rim
        w["defrost"] = {"n": len(day), "gap_min": round(median(gaps) / 60) if gaps else None,
                        "dur_min": round(median(b - a for a, b in day) / 60, 1) if day else None, "last": round(day[-1][1]) if day else None}
        # Hvad en afrimning tager fra gulvvandet (varmemåleren tæller ikke baglæns): regnes for de afrimninger, der ikke
        # allerede er regnet – kun deres minutter hentes fra historikken
        ret = s.eid(CONF_RETURN)
        known = (self.air.get(f"ice:{s.sid}") or {}).get("defq") or {}
        fresh = [(a, b) for a, b in defrost if b <= now - 360 and str(round(a)) not in known]
        w["defrost_new"] = []
        if ret and fresh:
            a0, b0 = min(a for a, _ in fresh) - 900, max(b for _, b in fresh) + 600
            res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(a0), dt_util.utc_from_timestamp(b0), [flow, ret],
                                                 include_start_time_state=True, significant_changes_only=False, no_attributes=True)
            ser = {e: [(max(z.last_updated.timestamp(), a0), v) for z in res.get(e, []) if (v := _num(z.state)) is not None] for e in (flow, ret)}
            cost = {str(x["t"]): x for x in defrost_cost(fresh, ser[flow], ser[ret], five)}
            # afrimninger, der ikke kunne regnes (fx lige efter varmt vand), huskes også – ellers hentes de igen hvert kvarter
            w["defrost_new"] = [cost.get(str(round(a)), {"t": round(a), "q": None}) for a, _ in fresh]
        w["updated"] = round(now)
        return new, w

    def _ice_follow(self, s: SourceState) -> None:
        """Isvagtens hukommelse og besked: grænserne for »lavt« holdes fast, mens et løb af lave cyklusser varer (ellers
        flyttede en lang tilisning selv grænsen), og der sendes én besked, når det har varet usædvanligt længe."""
        w = s.ice or {}
        st = self.air.setdefault(f"ice:{s.sid}", {})
        # Rimens pris: hvad afrimningerne tager fra gulvvandet (de seneste 30 døgn; medianen bruges)
        dq = st.setdefault("defq", {})
        for x in w.pop("defrost_new", None) or []:
            dq[str(x["t"])] = [x.get("q"), x.get("min")]
        for k in [k for k in dq if int(k) < time.time() - ICE_REF_DAYS * 86400]:
            dq.pop(k, None)
        vals = sorted(v[0] for v in dq.values() if v and v[0] is not None)
        day0 = time.time() - 86400
        last = [v[0] for k, v in dq.items() if int(k) >= day0 and v and v[0] is not None]
        if w.get("defrost") is not None:
            w["defrost"].update(q=round(median(vals), 3) if len(vals) >= 3 else None, q_n=len(vals),
                                q_day=round(sum(last), 2) if last else None, q_day_n=len(last))
        if w.get("status") in ("watch", "ice") and w.get("bounds"):
            st["hold"] = w["bounds"]
        elif w.get("status") in ("ok", "learning"):
            st.pop("hold", None)
        key = f"is:{s.sid}"
        if w.get("status") == "ice":
            b, df = w["bounds"], w.get("defrost") or {}
            pct = lambda v: f"{v * 100:.0f} %" if v is not None else "–"  # noqa: E731
            self._drift_msg(key, "Varme: varmepumpen kan være ved at ise til",
                            f"{s.name} har ydet usædvanligt lidt i {w['low_hours']:.0f} timer – se efter is på udedelen.",
                            f"{s.name} har haft {w['low_run']} driftscyklusser i træk med usædvanligt lav ydelse siden "
                            f"{_clock_hm(w['since'])} ({w['low_hours']:.0f} timer).\n\n"
                            f"- Lige efter en afrimning yder den {pct(w.get('ren'))} af det, husets egen model venter "
                            f"(normalt {pct(b.get('ren_normal'))}, lavt under {pct(b.get('ren_low'))}).\n"
                            f"- Over hele cyklussen: {pct(w.get('snit'))} (normalt {pct(b.get('snit_normal'))}, lavt under {pct(b.get('snit_low'))}).\n"
                            f"- Afrimninger det seneste døgn: {df.get('n', 0)}"
                            + (f", ca. hver {df['gap_min']}. minut" if df.get("gap_min") else "")
                            + (f", {_dk_txt(str(df['dur_min']))} min. ad gangen" if df.get("dur_min") else "") + ".\n\n"
                            "Sådan ser det ud i tallene, når afrimningen ikke får lamelfladen ren. Se efter is eller sne på "
                            "udedelens lameller. Beskeden kommer én gang; isvagten på anlæg-kortet viser, når ydelsen er normal igen.")
        elif w.get("status") == "ok":
            self._drift_clear(key)

    def _frost_points(self, s: SourceState) -> list[tuple[float, float]]:
        """Rimens pris til planen (``frost_points``): afrimninger pr. kWh varme for hvert udebånd (kalibreringen) × det, en
        afrimning tager fra gulvvandet (isvagtens måling). Tom, før begge dele er lært."""
        ex = (s.accepted.get("defrost") or {}).get("extra") or {}
        return frost_points(ex.get("per_kwh"), ex.get("per_kwh_all"), ((s.ice or {}).get("defrost") or {}).get("q"))

    def _health_sync(self, s: SourceState) -> dict[str, Any] | None:
        """Dagens driftstal for en vandbåren kilde: fra historikken (``day_health``) plus Varmemodels egne tællere."""
        comp, dhw, df = s.eid(CONF_COMPRESSOR), s.eid(CONF_DHW), s.eid(CONF_DEFROST)
        if not comp:
            return None
        since = dt_util.start_of_local_day().timestamp()
        ids = [e for e in (comp, dhw, df) if e]
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(since - 1800), dt_util.utcnow(), ids,
                                             include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        rows = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ids}
        d = day_health(rows, comp, dhw, df, since, time.time())
        day = dt_util.now().date().isoformat()
        hs, fl = self.air.get(f"hydro:{s.sid}") or {}, self.air.get(f"flow:{s.sid}") or {}
        d.update({"date": day, "tænd_sluk_skrevet": hs.get("flips") if hs.get("day") == day else 0,
                  "fremløb_skrevet": fl.get("writes") if fl.get("day") == day else 0,
                  "plan_frisk_pct": self.plan_stats.get("pct") if self.plan_stats.get("day") == day else None})
        return d

    def _today_sync(self, s: SourceState) -> dict[str, Any] | None:
        heat, el, flow, comp_id = s.eid(CONF_HEAT), s.eid(CONF_ELECTRICITY), s.eid(CONF_FLOW), s.eid(CONF_COMPRESSOR)
        out = self._id(CONF_OUTDOOR)
        if not (heat and el and out and flow and comp_id):
            return None
        end = dt_util.utcnow()
        start = dt_util.as_utc(dt_util.start_of_local_day())
        stats = statistics_during_period(self.hass, start, end, {heat, el, out, flow}, "5minute", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        five: dict[int, dict[str, float | None]] = {}
        for stat_id, key, fld in ((heat, "q", "change"), (el, "e", "change"), (out, "t_out", "mean"), (flow, "t_flow", "mean")):
            for x in stats.get(stat_id, []):
                five.setdefault(int(_ts(x["start"])), {})[key] = _num(x.get(fld))

        def ivs(key: str) -> list[tuple[float, float]]:
            eid = s.eid(key)
            if not eid:
                return []
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(eid, []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]
            return agg.intervals(ch, end.timestamp())

        st = s.accepted.get("cop_steady") or {}
        steady = Fit(st.get("value"), extra=st.get("extra") or {}) if st.get("value") is not None else None
        d = cop_today(five, ivs(CONF_COMPRESSOR), ivs(CONF_DEFROST), ivs(CONF_DHW), steady)
        if d is not None:
            d["date"] = dt_util.now().date().isoformat()
            d["updated"] = dt_util.now().isoformat(timespec="minutes")
        return d

    def _plant_loss_w(self) -> float:
        """Varmecentralens tab nu (W) ud fra snittet de seneste 7 døgn."""
        h, g = self.plant()
        t = self.plant_week
        return h * (t - g) if h > 0 and t is not None else 0.0

    def plant(self) -> tuple[float, float]:
        """Varmecentralens faste tab (W/K) og jordtemperatur; 0 W/K uden føler."""
        if not self._id(CONF_PLANT_ROOM):
            return 0.0, DEFAULT_GROUND_TEMP
        return float(self.conf.get(CONF_PLANT_LOSS, DEFAULT_PLANT_LOSS)), float(self.conf.get(CONF_GROUND_TEMP, DEFAULT_GROUND_TEMP))

    def setting(self, key: str) -> float:
        """Planens indstilling: tal-entiteten, ellers opsætningen, ellers standarden."""
        default = next(d for k, *_, d in (*SETTINGS, *DHW_SETTINGS, *DHW_HEATER_SETTINGS) if k == key)
        v = self.settings.get(key, self.conf.get(key))
        try:
            return float(v) if v is not None else float(default)
        except (TypeError, ValueError):
            return float(default)

    async def async_set_setting(self, key: str, value: float) -> None:
        self.settings[key] = value
        await self._save()
        await self.async_replan()
        await self._house_tick()

    def economy_for(self, s: SourceState | None) -> float:
        """Så langt kildens rum må gå under gulvet (°C) – kun på økonomi (0.45.0). En luft-luft-kilde kan have sit eget tal
        (etagen har sine egne vilkår); ellers gælder husets. På balance og komfort er det 0: dér gælder kun tallet for røde
        timer."""
        air = s is not None and s.kind != SOURCE_HYDRONIC
        prio = self.air_setting(s, AIR_PRIORITY) if air else self.priority()
        if prio != "economy":
            return 0.0
        if air and (own := _num(self.settings.get(f"{s.sid}.{AIR_ECONOMY}"))) is not None:
            return own
        return self.setting(CONF_ECONOMY)

    def priority(self) -> str:
        """Husets prioritet (økonomi – balance – komfort): hvor meget af det opnåelige planen køber, når et højere fremløb
        kan holde rummene bedre gennem en blokering (se ``planner.raise_choices``)."""
        v = self.settings.get(PRIORITY)
        return v if v in PRIORITIES else PRIORITY_DEFAULT

    async def async_set_priority(self, option: str) -> None:
        self.settings[PRIORITY] = option
        await self._save()
        await self.async_replan()

    def flow_mode(self, s: SourceState) -> str:
        """Fremløbet efter start følger husets prioritet: økonomi og balance søger det laveste fremløb, der holder rummene
        over gulvet (»lavest« – aldrig under gulvenes neutrale retur + løftet); komfort skriver planens fremløb direkte
        (»plan«). Uden rum med en grænse er der intet at søge efter – så gælder planens fremløb også."""
        if self.priority() == "comfort":
            return "plan"
        for r in self.rooms_cfg:
            if self.room_source(r) is s and r["in_plan"] and self.room_floor(r) is not None:
                return "lavest"
        return "plan"

    def _flow_top(self, s: SourceState, model: SourceModel, target: float) -> float:
        """Det højeste fremløb, det giver mening at planlægge med: det, varmepumpens største effekt giver gennem gulvet –
        aldrig over det, fremløbsmålet kan sættes til (varmepumpens eget maksimum). Lært og aflæst, ingen fast grænse."""
        st = self.hass.states.get(s.conf.get(CONF_FLOW_TARGET) or "")
        hi = _num(st.attributes.get("max_temp", st.attributes.get("max"))) if st is not None else None
        top = min(FLOW_MAX_C, hi) if hi is not None else FLOW_MAX_C
        if model.emission_kw_k > 0:
            top = min(top, target + model.p_max / model.emission_kw_k)
        return float(top)

    async def async_set_mode(self, mode: str) -> None:
        self.mode = mode
        await self._save()
        self._notify()

    # ------------------------------------------------------------ opsamling
    async def async_collect(self) -> None:
        """Opsummér time for time: varmekildernes kompressor, varmt vand, afrimning og
        enhedstemperatur samt husets vejr, udluftning og telestater. Hentes fra HA's historik,
        så huller efter en genstart fyldes op igen (historikken gemmes typisk 10–14 dage)."""
        now = time.time()
        end = agg.hour_start(now)
        earliest = end - BACKFILL_DAYS * 86400
        starts = []
        for s in self.sources.values():
            done = [int(k) for k in s.collected]
            starts.append(max(done) + agg.HOUR if done else earliest)
        done = [int(k) for k in self.collected]
        starts.append(max(done) + agg.HOUR if done else earliest)
        need = (["ws"] if self._id(CONF_WEATHER) else []) + (["airchk"] if self._room_temps() else []) + \
            (["vchk"] if any(r["valve"] for r in self.rooms_cfg) else []) + \
            (["vschk"] if any(r.get("always_open") and not r["valve"] for r in self.rooms_cfg) else [])
        missing = [int(k) for k, v in self.collected.items() if any(n not in v for n in need) and int(k) >= earliest]
        start = max(min(starts + ([min(missing)] if missing else [])), earliest)
        if start >= end:
            return
        house, per_source = await get_instance(self.hass).async_add_executor_job(self._collect_sync, start, end)
        for k, v in house.items():
            self.collected.setdefault(str(k), {}).update(v)
        for sid, rows in per_source.items():
            s = self.sources[sid]
            for k, v in rows.items():
                s.collected.setdefault(str(k), {}).update(v)
        cutoff = now - COLLECT_KEEP_DAYS * 86400
        self.collected = {k: v for k, v in self.collected.items() if int(k) >= cutoff}
        for s in self.sources.values():
            s.collected = {k: v for k, v in s.collected.items() if int(k) >= cutoff}

    def _collect_sync(self, start: float, end: float) -> tuple[dict[int, dict[str, Any]], dict[str, dict[int, dict[str, Any]]]]:
        a, b = dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end)
        hours = range(int(start), int(end), agg.HOUR)
        house: dict[int, dict[str, Any]] = {h: {} for h in hours}
        per_source: dict[str, dict[int, dict[str, Any]]] = {sid: {h: {} for h in hours} for sid in self.sources}

        def changes(eid: str) -> list[State]:
            # Alle opdateringer (også når kun en attribut ændrer sig, fx setpunktet)
            res = history.get_significant_states(self.hass, a, b, [eid], include_start_time_state=True, significant_changes_only=False)
            return [s for s in res.get(eid, []) if isinstance(s, State)]

        def onoff(eid: str) -> list[tuple[float, bool]]:
            return [(s.last_changed.timestamp(), s.state == "on") for s in changes(eid) if s.state not in ("unknown", "unavailable")]

        def attr_series(eid: str, attr: str | None, zero: float, off_is_none: bool) -> list[tuple[float, float | None]]:
            pts = []
            for s in changes(eid):
                v = None if off_is_none and s.state == "off" else (_num(s.attributes.get(attr)) if attr else _num(s.state))
                pts.append((s.last_updated.timestamp(), None if v is None else v - zero))
            return pts

        # ---- varmekilderne
        comp_iv_hyd: list[tuple[float, float]] | None = None
        hyd = self.hydronic
        for sid, src in self.sources.items():
            out = per_source[sid]
            for key, short in ((CONF_COMPRESSOR, "comp"), (CONF_DHW, "dhw"), (CONF_DEFROST, "df")):
                if eid := src.eid(key):
                    ch = onoff(eid)
                    for h, (mins, n) in agg.on_minutes(ch, start, end).items():
                        out[h][short] = mins
                        out[h][short + "_n"] = n
                    if key == CONF_COMPRESSOR and hyd is not None and sid == hyd.sid:
                        comp_iv_hyd = agg.intervals(ch, end)
            if eid := src.eid(CONF_UNIT_TEMP):
                for h, v in agg.step_mean(attr_series(eid, src.conf.get(CONF_UNIT_TEMP_ATTR) or None, 0.0, False), start, end).items():
                    out[h]["ut"] = v

        # ---- vejr
        if eid := self._id(CONF_WEATHER):
            ws, wu, wv, cc, uv, rh = [], [], [], [], [], []
            for st in changes(eid):
                wa = st.attributes
                t = st.last_updated.timestamp()
                speed = _num(wa.get("wind_speed"))
                if speed is not None:
                    unit = str(wa.get("wind_speed_unit") or "km/h")
                    speed = speed / 3.6 if unit == "km/h" else speed * 0.44704 if unit == "mph" else speed / 1.944 if unit == "kn" else speed
                bearing = _num(wa.get("wind_bearing"))
                ws.append((t, speed))
                # Vinden kommer FRA bearing; vektoren peger mod hvor den kommer fra
                wu.append((t, None if speed is None or bearing is None else speed * sin(radians(bearing))))
                wv.append((t, None if speed is None or bearing is None else speed * cos(radians(bearing))))
                cc.append((t, _num(wa.get("cloud_coverage"))))
                uv.append((t, _num(wa.get("uv_index"))))
                rh.append((t, _num(wa.get("humidity"))))
            for key, series in (("ws", ws), ("wu", wu), ("wv", wv), ("cc", cc), ("uv", uv), ("rh", rh)):
                for h, v in agg.step_mean(series, start, end).items():
                    if h in house:
                        house[h][key] = v

        # ---- udluftning: et rum faldt mindst 0,3 °C på et kvarter (5-minutters statistik, ca. 10 dage tilbage)
        indoor = self._room_temps()
        if indoor:
            five = statistics_during_period(self.hass, a - timedelta(hours=1), b, set(indoor), "5minute", {"temperature": "°C"}, {"mean"})
            for h in house:
                house[h]["airchk"] = 1
            for eid in indoor:
                pts = [(int(_ts(x["start"])), _num(x.get("mean"))) for x in five.get(eid, [])]
                for h in detect_airing([(t, v) for t, v in pts if v is not None]):
                    if h in house:
                        house[h].setdefault("air", [])
                        if eid not in house[h]["air"]:
                            house[h]["air"].append(eid)

        # ---- telestater: minutter åben mens den vandbårne varmepumpes kompressor kørte
        valves = [r for r in self.rooms_cfg if r["valve"]]
        if valves:
            for h in house:
                house[h]["vchk"] = 1
            for r in valves:
                ch = []
                for st in changes(r["valve"]):
                    if st.state in ("unknown", "unavailable"):
                        continue
                    if r["valve"].split(".", 1)[0] == "climate":
                        is_open = st.attributes.get("hvac_action") == "heating"
                    else:
                        is_open = st.state in ("on", "open", "opening")
                    ch.append((st.last_updated.timestamp(), is_open))
                v_iv = agg.intervals(ch, end)
                if comp_iv_hyd is not None:
                    v_iv = agg.intersect(v_iv, comp_iv_hyd)
                for h, mins in agg.minutes_per_hour(v_iv, start, end).items():
                    if h in house:
                        house[h].setdefault("v", {})[r["key"]] = mins

        # ---- rum uden telestat (»altid åben«): simuleret kald på varme (0.46.0) – de minutter, rummet var under gulvet +
        # båndet, mens kompressoren kørte: det, en telestat ville have gjort. Kun til oversigten over kredsenes åbne-andel
        # (rummets kreds er stadig altid åben i varmefordelingen)
        virt = [r for r in self.rooms_cfg if r.get("always_open") and not r["valve"]]
        if virt:
            band = self.setting(CONF_COMFORT_OFFSET)
            for h in house:
                house[h]["vschk"] = 1
            for r in virt:
                # gulvets forløb (indstillingen kan være ændret undervejs) – ellers det faste gulv
                # hjælperen – eller Varmemodels eget tal for rummet (0.47.0: dets egen entitet har historikken)
                if fe := (r["min_entity"] or self._floor_eids.get(r["key"])):
                    floors = [(st.last_updated.timestamp(), v) for st in changes(fe) if (v := _num(st.state)) is not None]
                else:
                    floors = [(start, v)] if (v := self.room_floor(r, vacation=False)) is not None else []
                if not floors:
                    continue
                ch = []
                k = 0
                for st in changes(r["key"]):
                    t = _num(st.state)
                    if t is None:
                        continue
                    ts = st.last_updated.timestamp()
                    while k + 1 < len(floors) and floors[k + 1][0] <= ts:
                        k += 1
                    ch.append((ts, t < floors[k][1] + band))
                v_iv = agg.intervals(ch, end)
                if comp_iv_hyd is not None:
                    v_iv = agg.intersect(v_iv, comp_iv_hyd)
                for h, mins in agg.minutes_per_hour(v_iv, start, end).items():
                    if h in house:
                        house[h].setdefault("vs", {})[r["key"]] = mins
        return house, per_source

    # ------------------------------------------------------------ kalibrering
    async def async_calibrate(self) -> None:
        try:
            await self.async_collect()
            hours_by_source = await get_instance(self.hass).async_add_executor_job(self._hours_sync)
            results: dict[str, dict[str, Fit]] = {}
            for sid, s in self.sources.items():
                hours = hours_by_source.get(sid, [])
                s.last_hours = hours
                if s.kind == SOURCE_HYDRONIC:
                    # Timer, hvor Varmemodel selv satte fremløbet, tæller ikke med i husets eget fremløb (planens loft)
                    fits = await self.hass.async_add_executor_job(
                        partial(calibrate, hours, *self.plant(), flow_skip=self._flow_own(s)))
                    steady, loss, lift = await get_instance(self.hass).async_add_executor_job(self._steady_sync, s)
                    fits["cop_steady"], fits["cop_loss"] = steady, loss
                    if lift:
                        # Opvarmningen: løftet (fremløbsmål − retur) → effekt, lært af husets egne portioner
                        self.air.setdefault(f"hydro:{sid}", {})["lift"] = {"t": round(time.time()), "tabel": lift}
                else:
                    fits = {}
                results[sid] = fits
            room_hours: dict[str, list[RoomHour]] = {}
            room_fits = await self.hass.async_add_executor_job(self._rooms_fit, hours_by_source, room_hours)
        except Exception as err:  # noqa: BLE001 – vis fejlen i status i stedet for at stoppe
            _LOGGER.exception("Kalibrering fejlede")
            self.status, self.status_note = "error", str(err)
            self._notify()
            return
        now = time.time()
        day_of = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
        today = dt_util.now().date()
        yday = [(today - timedelta(days=1)).isoformat()]
        week = [(today - timedelta(days=i)).isoformat() for i in range(1, 8)]
        changed: list[str] = []
        n_ok = n_all = 0
        for sid, s in self.sources.items():
            fits = results[sid]
            hours = s.last_hours
            s.fits = {k: f.as_dict() for k, f in fits.items()}
            st = fits.get("cop_steady")
            if s.kind == SOURCE_HYDRONIC:
                s.daily = {
                    "yesterday": daily_cop(hours, day_of, st, yday),
                    "week": daily_cop(hours, day_of, st, week),
                    "days": [daily_cop(hours, day_of, st, [(today - timedelta(days=i)).isoformat()]) for i in range(1, 15)],
                }
            else:
                s.daily = {"yesterday": daily_el(hours, day_of, yday), "week": daily_el(hours, day_of, week)}
            for key in fits:
                self._accept(s, key, fits[key], now)
                if s.accepted.get(key, {}).get("guard") not in (None, "ok", "ny", "beholdt (ingen ny værdi)"):
                    changed.append(f"{s.name}: {key}")
            n_ok += sum(1 for f in fits.values() if f.source == "fit")
            n_all += len(fits)
        for eid, f in room_fits.items():
            prev = self.rooms.get(eid)
            if self.mode == MODE_FROZEN and prev:
                continue
            # Ny modelopbygning (andre varmekilder eller nabozoner end sidst) er en ny model – ingen ±10 %-grænse
            pe = (prev or {}).get("extra") or {}
            # Ny regnemetode (CALIB_VERSION) eller ny opbygning er en ny model – den gamle ±10 %-grænse gælder ikke
            new_shape = f.value is not None and prev is not None and (prev.get("v") != CALIB_VERSION or
                set((pe.get("sources") or {})) != set((f.extra.get("sources") or {}))
                or set((pe.get("neighbours") or {})) != set((f.extra.get("neighbours") or {}))
                # luft-luft-kildens kører-led (0.43.0) kommer til eller forsvinder: også en ny opbygning
                or any(("run" in ((pe.get("sources") or {}).get(k) or {})) != ("run" in (v or {}))
                       for k, v in (f.extra.get("sources") or {}).items())
                # rummets eget vindled (0.43.0) kommer til eller forsvinder
                or (pe.get("wind_k_per_ms") is None) != (f.extra.get("wind_k_per_ms") is None))
            if new_shape:
                value, note = f.value, "ny model (ny regnemetode, varmekilder eller naboer ændret)"
            else:
                value, note = guard(f.value, _day_base(prev, now)[0] if f.value is not None else (prev.get("value") if prev else None),
                                    (f.t_out_min, f.t_out_max),
                                    (prev.get("t_out_min"), prev.get("t_out_max")) if prev else (None, None))
            keep_prev = note.startswith("begrænset") or f.value is None
            extra = dict(pe) if keep_prev else f.extra
            if keep_prev and prev and prev.get("value") is not None:
                # Vagten holder hele den forrige model (værdi og koefficienter sammen), så den hænger sammen med sig selv
                value = prev["value"]
            if keep_prev and value is not None and eid in room_hours:
                # Vagten beholder den forrige model: afprøv den, der faktisk bruges, så præcisionen passer til den
                for k in ("validated_6h_k", "validated_bias_6h_k", "validated_windows", "validated_off_6h_k", "validated_off_bias_6h_k",
                          "validated_off_windows"):
                    extra.pop(k, None)
                val = await self.hass.async_add_executor_job(validate_room, room_hours[eid], Fit(value, extra=extra))
                if val is not None:
                    extra.update(validated_6h_k=val["rmse"], validated_bias_6h_k=val["bias"], validated_windows=val["n"])
                    if off := val.get("off"):
                        extra.update(validated_off_6h_k=off["rmse"], validated_off_bias_6h_k=off["bias"], validated_off_windows=off["n"])
            self.rooms[eid] = {"v": CALIB_VERSION if not keep_prev else (prev or {}).get("v"),
                               "value": value, "guard": note, "n": f.n, "r2": None if f.r2 is None else round(f.r2, 2),
                               "t_out_min": f.t_out_min, "t_out_max": f.t_out_max, "note": f.note,
                               "fitted_at": now if f.value is not None else (prev or {}).get("fitted_at"), "extra": extra,
                               "anchor": (_day_base(prev, now)[1] if not new_shape else None) or {"v": value, "t": round(now)}}
        self.room_heat = self._room_heat(hours_by_source)
        self.yesterday = self._yesterday(day_of, yday[0])
        try:
            self.measures = await self._measures(room_hours)
        except Exception:  # noqa: BLE001 – tiltag må ikke vælte kalibreringen
            _LOGGER.exception("Før/efter for tiltag fejlede")
        n_hours = max((len(s.last_hours) for s in self.sources.values()), default=0)
        if not self.sources:
            self.status, self.status_note = "waiting", "tilføj en varmekilde"
        else:
            self.status = "frozen" if self.mode == MODE_FROZEN else ("ok" if n_ok == n_all else "partial" if n_ok else "insufficient")
            self.status_note = f"{n_ok} af {n_all} tal kunne regnes ud af {n_hours} timer"
        self.runs.append({"at": now, "hours": n_hours, "fitted": n_ok, "limited": changed})
        self._sw_cal = getattr(self, "_sw", "")  # tallene er nu regnet med denne udgave
        await self._save()
        self._notify()

    def _accept(self, s: SourceState, key: str, fit: Fit, now: float) -> None:
        prev = s.accepted.get(key)
        if self.mode == MODE_FROZEN and prev:
            return
        if key == "cop_loss":
            # Ekstra el er en måling (målt mod målt), ikke en model: ingen ±10 %-grænse
            prev = None
        prev_v = prev.get("value") if prev else None
        prev_rng = (prev.get("t_out_min"), prev.get("t_out_max")) if prev else (None, None)
        base_v, anchor = _day_base(prev, now) if fit.value is not None else (prev_v, (prev or {}).get("anchor"))
        value, note = guard(fit.value, base_v, (fit.t_out_min, fit.t_out_max), prev_rng)
        if value is None:
            return
        lo = min((x for x in (fit.t_out_min, prev_rng[0]) if x is not None), default=None)
        hi = max((x for x in (fit.t_out_max, prev_rng[1]) if x is not None), default=None)
        s.accepted[key] = {
            "value": round(value, 4),
            "fit_value": fit.value,
            "guard": note,
            "source": fit.source if fit.value is not None else "beholdt",
            "n": fit.n,
            "r2": None if fit.r2 is None else round(fit.r2, 3),
            "rmse": None if fit.rmse is None else round(fit.rmse, 4),
            "t_out_min": lo,
            "t_out_max": hi,
            "fitted_at": now if fit.value is not None else (prev or {}).get("fitted_at"),
            "extra": (prev or {}).get("extra", {}) if note.startswith("begrænset") else (fit.extra or (prev or {}).get("extra", {})),
            "note": fit.note,
            "anchor": anchor or {"v": round(value, 4), "t": round(now)},
        }

    def _hours_sync(self) -> dict[str, list[Hour]]:
        """Timestatistik for hver varmekilde, med husets ude-, inde- og vejrdata."""
        days = int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS)
        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        start = end - timedelta(days=days)
        outdoor = self._id(CONF_OUTDOOR)
        plant = self._id(CONF_PLANT_ROOM)
        want = set(self._room_temps()) | set(self._neighbour_temps()) | ({outdoor} if outdoor else set()) | ({plant} if plant else set())
        for s in self.sources.values():
            want |= {s.eid(k) for k in (CONF_HEAT, CONF_ELECTRICITY, CONF_ELECTRICITY_BACKUP, CONF_FLOW, CONF_RETURN)} - {None}
        stats = statistics_during_period(self.hass, start, end, want, "hour", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        rows: dict[int, dict[str, Any]] = {}
        for stat_id, lst in stats.items():
            for x in lst:
                rows.setdefault(int(_ts(x["start"])), {})[stat_id] = x
        # Supplerende elmåler: faktor = hovedmåler ÷ supplerende i timer hvor begge har data
        for s in self.sources.values():
            main, bak = s.eid(CONF_ELECTRICITY), s.eid(CONF_ELECTRICITY_BACKUP)
            if not bak:
                s.el_backup = {}
                continue
            pairs = [(_num((r.get(main) or {}).get("change")), _num((r.get(bak) or {}).get("change"))) for r in rows.values()]
            both = [(m, b) for m, b in pairs if m is not None and b is not None and m >= 0 and b >= 0]
            sb = sum(b for _, b in both)
            ratio = (sum(m for m, _ in both) / sb) if len(both) >= 48 and sb > 1 else 1.0
            s.el_backup = {"factor": round(ratio, 3), "overlap_hours": len(both), "used_hours": 0}
        indoor = self._indoor_for_mean()
        self._room_t = {}
        out: dict[str, list[Hour]] = {sid: [] for sid in self.sources}
        for ts in sorted(rows):
            r = rows[ts]

            def val(eid: str | None, fld: str) -> float | None:
                return _num((r.get(eid) or {}).get(fld)) if eid else None

            tin = [v for v in (val(i, "mean") for i in indoor) if v is not None]
            self._room_t[ts] = {i: val(i, "mean") for i in set(self._room_temps()) | set(self._neighbour_temps())}
            c = self.collected.get(str(ts), {})
            for sid, s in self.sources.items():
                sc = s.collected.get(str(ts), {})
                e = val(s.eid(CONF_ELECTRICITY), "change")
                if e is None and s.el_backup:
                    b = val(s.eid(CONF_ELECTRICITY_BACKUP), "change")
                    if b is not None:
                        e = b * s.el_backup["factor"]
                        s.el_backup["used_hours"] += 1
                out[sid].append(Hour(
                    ts=ts, q=val(s.eid(CONF_HEAT), "change"), e=e, t_out=val(outdoor, "mean"),
                    t_in=sum(tin) / len(tin) if tin and len(tin) >= max(1, len(indoor) // 2) else None,
                    t_flow=val(s.eid(CONF_FLOW), "mean"), t_ret=val(s.eid(CONF_RETURN), "mean"),
                    comp=sc.get("comp"), dhw=sc.get("dhw"), defrost=sc.get("df_n"), 
                    wind=c.get("ws"), wind_u=c.get("wu"), wind_v=c.get("wv"), cloud=c.get("cc"), uv=c.get("uv"), humidity=c.get("rh"),
                    t_plant=val(plant, "mean"),
                ))
        # Varmecentralens snit de seneste 7 døgn (planen regner med det, fordi rummet ændrer sig langsomt)
        week = [_num((rows[ts].get(plant) or {}).get("mean")) for ts in sorted(rows)[-168:]] if plant else []
        week = [v for v in week if v is not None]
        self.plant_week = round(sum(week) / len(week), 2) if week else None
        # Målefejl (spring i måleren) sorteres fra
        return {sid: [h for h in hs if not ((h.q or 0) > 15 or (h.e or 0) > 8 or (h.q or 0) < -0.5)] for sid, hs in out.items()}

    # ------------------------------------------------------------ COP i stabil drift
    def _steady_sync(self, s: SourceState) -> tuple[Fit, Fit, list[list[float]]]:
        """5-minutters portioner fra de seneste 14 dage lægges til de gemte; COP regnes på alle. Sidst i svaret: løftet
        (fremløbsmål − retur) → effekt for de portioner, hvor returen og målet kendes (tom uden returføler eller mål)."""
        heat, el, flow, comp_id = s.eid(CONF_HEAT), s.eid(CONF_ELECTRICITY), s.eid(CONF_FLOW), s.eid(CONF_COMPRESSOR)
        out = self._id(CONF_OUTDOOR)
        if not (heat and el and out and flow and comp_id):
            note = "kræver varme, el, ude, fremløb og kompressor"
            return Fit(None, 0, note=note), Fit(None, 0, note=note), []
        end = dt_util.utcnow()
        start = end - timedelta(days=BACKFILL_DAYS)
        ret_id = s.eid(CONF_RETURN)
        stats = statistics_during_period(self.hass, start, end, {heat, el, out, flow} | ({ret_id} if ret_id else set()), "5minute",
                                         {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        five: dict[int, dict[str, float | None]] = {}
        for stat_id, key, fld in ((heat, "q", "change"), (el, "e", "change"), (out, "t_out", "mean"), (flow, "t_flow", "mean")):
            for x in stats.get(stat_id, []):
                five.setdefault(int(_ts(x["start"])), {})[key] = _num(x.get(fld))
        ret5 = {int(_ts(x["start"])): v for x in (stats.get(ret_id, []) if ret_id else []) if (v := _num(x.get("mean"))) is not None}

        def ivs(key: str) -> list[tuple[float, float]]:
            eid = s.eid(key)
            if not eid:
                return []
            res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(eid, []) if isinstance(x, State) and x.state not in ("unknown", "unavailable")]
            return agg.intervals(ch, end.timestamp())

        comp, defrost, dhw = ivs(CONF_COMPRESSOR), ivs(CONF_DEFROST), ivs(CONF_DHW)
        for sl in steady_slots(five, comp, defrost, dhw):
            s.slots[str(sl.ts)] = [round(sl.q, 4), round(sl.e, 4), round(sl.t_out, 2), round(sl.t_flow, 2), sl.run_min]
        cutoff = end.timestamp() - COLLECT_KEEP_DAYS * 86400
        s.slots = {k: v for k, v in s.slots.items() if int(k) >= cutoff}
        steady = fit_cop_steady([Slot(int(k), *v) for k, v in s.slots.items()])
        lift: list[list[float]] = []
        try:
            lift = fit_lift([Slot(int(k), *v) for k, v in s.slots.items() if int(k) in ret5], ret5, self._target_series_sync(s, start, end))
        except Exception:  # noqa: BLE001 – løftet er et tillæg; kalibreringen må ikke vælte på det
            _LOGGER.debug("%s: løftet kunne ikke læres", s.name, exc_info=True)
        return steady, fit_cop_loss(steady, five, comp, defrost, dhw), lift

    def _target_series_sync(self, s: SourceState, start: datetime, end: datetime) -> list[tuple[float, float]]:
        """Fremløbsmålet, som det har stået i varmepumpen: trinserie [(tid, °C)] fra historikken (climate: attributten
        temperature; tal-entitet: tilstanden). Tom uden mål-entitet."""
        eid = s.conf.get(CONF_FLOW_TARGET)
        if not eid:
            return []
        res = history.get_significant_states(self.hass, start, end, [eid], include_start_time_state=True, significant_changes_only=False)
        out: list[tuple[float, float]] = []
        for x in res.get(eid, []):
            if not isinstance(x, State) or x.state in ("unknown", "unavailable"):
                continue
            v = _num(x.attributes.get("temperature")) if eid.startswith("climate.") else _num(x.state)
            if v is not None and (not out or out[-1][1] != v):
                out.append((x.last_updated.timestamp(), float(v)))
        return out

    # ------------------------------------------------------------ rum
    def _source_input(self, s: SourceState, h: Hour) -> float | None:
        """Hvad en varmekilde gav huset i timen: varme hvis den måles (uden varmt vand), ellers el."""
        if s.eid(CONF_HEAT):
            if h.q is None:
                return None
            return max(h.q, 0.0) * (1 - min(h.dhw or 0.0, 60.0) / 60)
        return None if h.e is None else max(h.e, 0.0)

    def _label(self, eid: str) -> str:
        """Læsbart navn på en føler: rummets navn, hvis føleren er et rum, ellers entitetens navn."""
        for r in self.rooms_cfg:
            if r["key"] == eid and r["name"]:
                return r["name"]
        st = self.hass.states.get(eid)
        return st.name if st else eid

    def _rooms_fit(self, hours_by_source: dict[str, list[Hour]], keep: dict[str, list[RoomHour]] | None = None) -> dict[str, Fit]:
        """Én model pr. rum med alle varmekilder som input. Timer med udluftning i rummet udelades.

        ``keep`` får rummenes timer med, så en model, vagten beholder, kan afprøves bagefter."""
        if not self.sources:
            return {}
        idx = {sid: {h.ts: h for h in hs} for sid, hs in hours_by_source.items()}
        first = next(iter(self.sources))
        base = hours_by_source.get(first, [])
        out: dict[str, Fit] = {}
        for room in self.rooms_cfg:
            eid = room["key"]
            # Rummet lærer af sin egen varmekilde og de valgte ekstra kilder; uden valg af alle kilder.
            # (Kilder der kører på samme tider kan ikke skilles ad af data alene.)
            if room.get("source") in self.sources:
                allowed = {room["source"], *[x for x in room.get("extra_sources") or [] if x in self.sources]}
            else:
                allowed = set(self.sources)
            rh = []
            for h in base:
                c = self.collected.get(str(h.ts), {})
                inputs = {s.name: self._source_input(s, idx[sid].get(h.ts) or Hour(ts=h.ts)) for sid, s in self.sources.items() if sid in allowed}
                rt = self._room_t.get(h.ts) or {}
                nb = {self._label(n): rt.get(n) for n in room.get("neighbours") or []}
                rh.append(RoomHour(ts=h.ts, t_room=rt.get(eid), t_out=h.t_out, sun=sun_factor(h),
                                   aired=eid in (c.get("air") or []), inputs=inputs, neighbours=nb or None, wind=c.get("ws")))
            out[eid] = fit_room(rh, run_keys={x.name for x in self.sources.values() if x.kind != SOURCE_HYDRONIC})
            if keep is not None:
                keep[eid] = rh
            # Ærlig præcision: modellen afprøvet 6 timer frem med målt tilførsel, som planen og tjekket bruger den
            if (val := validate_room(rh, out[eid])) is not None:
                out[eid].extra["validated_6h_k"] = val["rmse"]
                out[eid].extra["validated_bias_6h_k"] = val["bias"]
                if off := val.get("off"):
                    # Afprøvet i vinduer uden varme (fx røde perioder): her viser det sig, om den gratis varme er reel
                    out[eid].extra.update(validated_off_6h_k=off["rmse"], validated_off_bias_6h_k=off["bias"], validated_off_windows=off["n"])
                out[eid].extra["validated_windows"] = val["n"]
        return out

    def _room_heat(self, hours_by_source: dict[str, list[Hour]]) -> dict[str, dict[str, Any]]:
        """Hver vandbåren varmekildes varme fordelt på dens rum time for time efter (kredsstørrelse ×
        minutter åben mens kompressoren kørte). Altid åbne kredse tæller med alle kompressorminutter."""
        out: dict[str, dict[str, Any]] = {}
        for sid, src in self.sources.items():
            if src.kind != SOURCE_HYDRONIC:
                continue
            rooms = [r for r in self.rooms_cfg if (r["valve"] or r["always_open"]) and self.room_source(r) is src]
            if rooms:
                out.update(self._split_heat(src, rooms, hours_by_source.get(sid, [])))
        return out

    def _split_heat(self, hyd: SourceState, rooms: list[dict[str, Any]], hours: list[Hour]) -> dict[str, dict[str, Any]]:
        day_of = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()  # noqa: E731
        today = dt_util.now().date()
        days7 = {(today - timedelta(days=i)).isoformat() for i in range(1, 8)}
        yday = (today - timedelta(days=1)).isoformat()
        acc = {r["key"]: {"week": 0.0, "yday": 0.0, "open_h": 0.0, "drops": 0, "days": set()} for r in rooms}
        weight = {r["key"]: r["weight"] for r in rooms}
        valve_seen = False
        for h in hours:
            c = self.collected.get(str(h.ts), {})
            if "vchk" not in c and any(r["valve"] for r in rooms):
                continue
            valve_seen = True
            d = day_of(h.ts)
            if d in days7:
                for r in rooms:
                    acc[r["key"]]["days"].add(d)
            if d not in days7 or not h.q or h.q <= 0 or (h.dhw or 0) > 0:
                continue
            comp = (hyd.collected.get(str(h.ts)) or {}).get("comp", 60.0)
            w = {r["key"]: r["weight"] * (comp if r["always_open"] else (c.get("v") or {}).get(r["key"], 0.0)) for r in rooms}
            tot = sum(w.values())
            for k, v in w.items():
                share = h.q * v / tot if tot > 0 else 0.0
                acc[k]["week"] += share
                acc[k]["open_h"] += v / weight[k] / 60
                if d == yday:
                    acc[k]["yday"] += share
        # brat afkøling (døre, udluftning) pr. døgn ud fra opsamlerens markeringer
        for k, v in self.collected.items():
            if day_of(int(k)) not in days7:
                continue
            for eid in v.get("air") or []:
                prev = self.collected.get(str(int(k) - 3600), {})
                if eid in acc and eid not in (prev.get("air") or []):
                    acc[eid]["drops"] += 1
        tot_week = sum(a["week"] for a in acc.values())
        return {
            k: {"kwh_per_day": round(a["week"] / max(1, len(a["days"])), 2), "yesterday_kwh": round(a["yday"], 2),
                "share_pct": round(a["week"] / tot_week * 100, 1) if tot_week > 0 else None,
                "open_hours_per_day": round(a["open_h"] / max(1, len(a["days"])), 1),
                "sudden_drops_per_day": round(a["drops"] / max(1, len(a["days"])), 1), "days": len(a["days"]),
                "valve_data": valve_seen, "source": hyd.name}
            for k, a in acc.items()
        }

    def _plan_room(self, r: dict[str, Any], s: SourceState, t_min: float, start: float | None = None) -> PlanRoom | None:
        """Rummets model til planen og forudsigelsen (None hvis rummet mangler måling eller model for kilden).

        Har føleren været væk i over 30 min., bruges den forudsagte temperatur (``estimates``). ``start`` giver
        modellen med en bestemt starttemperatur (til at regne rummet frem fra sidste måling)."""
        t_room, held = self._held_num(r["key"])
        est = None
        if start is not None:
            t_room, held = start, True
        elif t_room is None and (est := self.estimates.get(r["key"])) is not None:
            t_room, held = float(est["t"]), True
        fitd = self.rooms.get(r["key"]) or {}
        ex = fitd.get("extra") or {}
        src = (ex.get("sources") or {}).get(s.name)
        if t_room is None or not src or fitd.get("value") is None:
            return None
        nbs = []
        for nb_name, nb in (ex.get("neighbours") or {}).items():
            nb_eid = next((n for n in r.get("neighbours") or [] if self._label(n) == nb_name), None)
            if (tn := self._nb_value(nb_eid)) is not None:
                # Er naboen selv et rum, følger dens temperatur med i forudsigelsen: i samme simulering via navnet, ellers
                # via dens seneste forudsigelse (en anden varmekildes plan). En anden føler (fx et uopvarmet rum uden model) står fast
                is_room = any(rc["key"] == nb_eid for rc in self.rooms_cfg)
                nbs.append((float(nb.get("per_h_k") or 0.0), tn, nb_name if is_room else None, self._nb_series(nb_name) if is_room else None))
        acc = max(float(ex.get("accuracy_6h_k") or 0.3), float(ex.get("validated_6h_k") or 0.0))
        # Usikkerhed = rummodellens afprøvede præcision over 6 timer (data som de er; mindst 0,1 °C for følerens opløsning)
        margin = max(0.1, acc)
        if est is not None:
            # Uden måling vokser usikkerheden: + rummets præcision for hver 6 timer ud over de første 6, højst 1 °C
            blind_h = (time.time() - float(est["since"])) / 3600
            margin = max(margin, min(EST_MARGIN_MAX, margin + acc * max(0.0, blind_h / 6 - 1)))
        sun_k, sun_mean, sun_free = self.room_sun(ex)
        wind_k, wind_mean = wind_terms(ex, _num(fitd.get("value")))
        return PlanRoom(
            name=r["name"] or r["key"], t_now=t_room, t_min=t_min,
            heat_now=float(src.get("now") or 0.0), heat_delayed=float(src.get("delayed") or 0.0),
            run_per_h=float(src.get("run") or 0.0), wind_k=wind_k, wind_mean=wind_mean,
            cool_per_hk=float(fitd["value"]) / 20, free_per_h=float(ex.get("free_heat_k_per_day") or 0.0) / 24 + sun_free,
            sun_per_h=sun_k, sun_mean=sun_mean,
            margin=margin, accuracy=acc, neighbours=nbs, held=held, estimated=est is not None,
            t_max=_num(r.get("max")) if r.get("max") is not None else None,
            # Termostat: målt andel af kildens varme (ventil-data) og lukketemperatur = gulv + bånd (kun vandbårne rum)
            # Kun rum med en rigtig telestat/termostat kan lukke kredsen; »altid åben« får sin andel hele tiden
            share=self._room_share(r, s), t_close=(t_min + self.setting(CONF_COMFORT_OFFSET))
            if s.kind == SOURCE_HYDRONIC and t_min > -50 and self._room_share(r, s) and r.get("valve") and not r.get("always_open") else None,
        )

    def _room_share(self, r: dict[str, Any], s: SourceState) -> float | None:
        """Rummets målte andel af den vandbårne kildes varme (fra ventilernes åbne tid), 0–1; None uden ventil-data."""
        if s.kind != SOURCE_HYDRONIC:
            return None
        rh = (self.room_heat or {}).get(r["key"]) or {}
        pct = _num(rh.get("share_pct"))
        return pct / 100 if rh.get("valve_data") and pct and pct > 0 else None

    def _valve_open_since(self, r: dict[str, Any], now: float) -> float | None:
        """Siden hvornår rummets termostat/telestat har kaldt på varme uafbrudt (None = lukket eller ukendt)."""
        eid = r.get("valve")
        st = self.hass.states.get(eid) if eid else None
        if st is None or st.state in ("unknown", "unavailable"):
            self.valve_since.pop(r["key"], None)
            return None
        is_open = st.attributes.get("hvac_action") == "heating" if eid.split(".", 1)[0] == "climate" else st.state in ("on", "open", "opening")
        if not is_open:
            self.valve_since.pop(r["key"], None)
            return None
        return self.valve_since.setdefault(r["key"], now)

    def _nb_series(self, name: str) -> list[float] | None:
        """Et naborums seneste forudsigelse fra og med denne time (temperaturen ved slutningen af hver time); None uden."""
        fc = self._room_fc.get(name)
        if not fc:
            return None
        h0, series = fc
        skip = int(round((int(time.time() // 3600 * 3600) - h0) / 3600))
        return list(series[skip:]) if 0 <= skip < len(series) else None

    def _keep_fc(self, h0: int, rooms: dict[str, list[float]] | None) -> None:
        """Gem rummenes forudsigelse til naborummenes brug (``_nb_series``)."""
        for name, series in (rooms or {}).items():
            if series:
                self._room_fc[name] = (h0, list(series))

    def _nb_value(self, eid: str | None) -> float | None:
        """Naboens temperatur: målt eller holdt, ellers forudsagt (et rum uden føler), ellers sidst kendte."""
        tn, _ = self._held_num(eid)
        if tn is None and eid:
            if (e := self.estimates.get(eid)) is not None:
                tn = float(e["t"])
            elif lk := self.last_known.get(eid):
                tn = float(lk[0])
        return tn

    def _recent5_sync(self, s: SourceState, start: int, end: int) -> tuple[dict[int, float], dict[int, float]]:
        """Kildens tilførsel (som ``_recent_sync``) og udetemperaturen pr. 5 minutter i [start, end)."""
        heat, outdoor = s.eid(CONF_HEAT) or s.eid(CONF_ELECTRICITY), self._id(CONF_OUTDOOR)
        if not heat:
            return {}, {}
        stats = statistics_during_period(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end),
                                         {x for x in (heat, outdoor) if x}, "5minute", {"energy": "kWh", "temperature": "°C"},
                                         {"change", "mean"})
        q: dict[int, float] = {}
        for x in stats.get(heat, []):
            if (v := _num(x.get("change"))) is not None:
                b = int(_ts(x["start"]))
                dhw = ((s.collected.get(str(b // 3600 * 3600)) or {}).get("dhw") or 0.0) if s.eid(CONF_HEAT) else 0.0
                q[b] = max(v, 0.0) * (1 - min(dhw, 60.0) / 60)
        out = {int(_ts(x["start"])): v for x in (stats.get(outdoor, []) if outdoor else []) if (v := _num(x.get("mean"))) is not None}
        return q, out

    async def _estimate_missing(self, now: float, t_out: float | None) -> None:
        """Rum hvis føler har været væk i over 30 min.: temperaturen nu regnes frem fra sidste måling med den
        tilførsel, kilden faktisk gav. Planen og den anbefalede styring kører så videre på forudsigelsen."""
        todo: dict[str, list[dict[str, Any]]] = {}
        for r in self.rooms_cfg:
            lk = self.last_known.get(r["key"])
            if self._state_num(r["key"]) is not None or not lk or now - float(lk[1]) <= HOLD_S:
                continue
            if (s := self.room_source(r)) is not None:
                todo.setdefault(s.sid, []).append(r)
        est: dict[str, dict[str, Any]] = {}
        for sid, rs in todo.items():
            s = self.sources[sid]
            first = min(float(self.last_known[r["key"]][1]) for r in rs)
            try:
                q5, out5 = await get_instance(self.hass).async_add_executor_job(self._recent5_sync, s, int(first) - 6 * 3600 - 300, int(now))
            except Exception:  # noqa: BLE001 – uden statistik regnes uden tilførsel (rummet køler: planen varmer hellere for meget)
                q5, out5 = {}, {}
            # De seneste 5-minutters tal kommer få minutter forsinket: regn kun frem til det sidste, medmindre de mangler i over 15 min.
            end = now if not q5 or now - (max(q5) + 300) > 900 else min(now, max(q5) + 300)
            for r in rs:
                v0, ts0 = (float(x) for x in self.last_known[r["key"]])
                if (pr := self._plan_room(r, s, -99.0, start=v0)) is None:
                    continue
                t = estimate_room(pr, v0, ts0, end, q5, out5, t_out if t_out is not None else 5.0)
                est[r["key"]] = {"t": round(t, 2), "since": ts0, "name": r["name"] or r["key"]}
        self.estimates = est

    def _flag_missing(self, now: float, outdoor: dict[str, Any] | None) -> None:
        """»Mangler data«: rum- og udeføler der har været væk i over 30 min. Hver får en reparation i HA, så den kan udbedres."""
        rooms: dict[str, dict[str, Any]] = {}
        if now - self._started < STARTUP_GRACE_S:
            return  # lige efter en genstart: andre integrationer (fx en skytjeneste) er måske ikke klar endnu
        for r in self.rooms_cfg:
            eid = r["key"]
            if self._state_num(eid) is not None:
                continue
            lk = self.last_known.get(eid)
            if (lk and now - float(lk[1]) <= HOLD_S) or (not lk and now - self._started <= HOLD_S):
                continue  # kortvarigt væk, eller lige startet: ingen alarm endnu
            e = self.estimates.get(eid)
            rooms[r["name"] or eid] = {
                "føler": eid, "sidste_måling": _ts_local_iso(float(lk[1])) if lk else None,
                "minutter": round((now - float(lk[1])) / 60) if lk else None, "forudsagt": e["t"] if e else None,
                "bruger": "forudsigelsen" if e else "intet – rummet er ikke med i planen",
            }
        before = self.missing_data
        self.missing_data = {"rum": rooms, **({"udeføler": outdoor} if outdoor else {})}
        try:
            self._missing_msg(before, self.missing_data)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Besked om manglende data kunne ikke sendes", exc_info=True)
        want: dict[str, tuple[str, dict[str, str]]] = {}
        for name, x in rooms.items():
            want[x["føler"]] = ("missing_room" if x["forudsagt"] is not None else "missing_room_unplanned",
                                {"name": name, "entity": x["føler"], "since": _hhmm(x["sidste_måling"])})
        if outdoor:
            want[outdoor["føler"]] = ("missing_outdoor", {"entity": outdoor["føler"], "since": _hhmm(outdoor["sidste_måling"])})
        self._sync_issues(want)

    def _sync_issues(self, want: dict[str, tuple[str, dict[str, str]]]) -> None:
        """Én reparation pr. manglende datapunkt; den forsvinder, når føleren måler igen."""
        prefix = f"missing_{self.entry.entry_id}_"
        for eid, (key, ph) in want.items():
            ir.async_create_issue(self.hass, DOMAIN, prefix + eid, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                                  translation_key=key, translation_placeholders=ph)
        for dom, iid in list(ir.async_get(self.hass).issues):
            if dom == DOMAIN and iid.startswith(prefix) and iid[len(prefix):] not in want:
                ir.async_delete_issue(self.hass, DOMAIN, iid)

    def _yesterday(self, day_of: Callable[[int], str], day: str) -> dict[str, dict[str, Any]]:
        """Gårsdagen time for time: det planlagte (ved timens start) mod det, der faktisk skete."""
        out: dict[str, dict[str, Any]] = {}
        for sid, s in self.sources.items():
            log = self.plan_log.get(sid) or {}
            hrs = [h for h in s.last_hours if day_of(h.ts) == day]
            if s.kind != SOURCE_HYDRONIC or not hrs:
                continue
            planned = [log.get(str(h.ts)) for h in hrs]
            known = [(h, x) for h, x in zip(hrs, planned) if x is not None]
            q = lambda h: max(h.q or 0.0, 0.0)  # noqa: E731
            e = lambda h: max(h.e or 0.0, 0.0)  # noqa: E731
            out[sid] = {
                "dato": day, "timer_med_plan": len(known), "timer_i_alt": len(hrs),  # »timer« er listen nedenfor (før overskrev den antallet)
                "plan_varme_kwh": round(sum(x["p"] for _, x in known), 1),
                "plan_el_kwh": round(sum(x.get("e", 0.0) for _, x in known), 1),
                "plan_kr": round(sum(x.get("e", 0.0) * x["pr"] for _, x in known), 1),
                "faktisk_varme_kwh": round(sum(q(h) for h, _ in known), 1),
                "faktisk_varme_uden_vv_kwh": round(sum(q(h) * (1 - min(h.dhw or 0.0, 60.0) / 60) for h, _ in known), 1),
                "faktisk_el_kwh": round(sum(e(h) for h, _ in known), 1),
                "faktisk_kr": round(sum(e(h) * x["pr"] for h, x in known), 1),
                "faktisk_varme_i_rød_kwh": round(sum(q(h) for h, x in known if x["b"]), 1),
                "timer": [{"t": _ts_local_iso(h.ts), "plan": x["p"], "faktisk": round(q(h), 2), "blokeret": x["b"]} for h, x in known],
            }
        return out

    def _compare_update(self, s: SourceState, model: SourceModel, target: float) -> None:
        """Oversigten »Varmemodel mod jævn drift«: for hvert afsluttet døgn med priser i planloggen regnes, hvad samme varme
        havde kostet leveret jævnt – og jævnt med pause kl. 17–21 – mod det, Varmemodels drift faktisk kostede (målt el × timens
        pris). Kun timer uden varmt vand, ens for alle tre. Én række pr. døgn, regnet én gang og gemt i ``CMP_KEEP_DAYS`` døgn."""
        log = self.plan_log.get(s.sid) or {}
        if not s.last_hours or not log:
            return
        store = self.air.setdefault(f"cmp:{s.sid}", {})
        today = dt_util.now().date().isoformat()
        days: dict[str, list[tuple[int, float, float, float, float]]] = {}
        done: set[str] = set()  # døgn, hvis sidste time er med i målingerne (døgnet er helt)
        for h in s.last_hours:
            loc = dt_util.as_local(dt_util.utc_from_timestamp(h.ts))
            d = loc.date().isoformat()
            if d >= today or d in store:
                continue
            if loc.hour == 23:
                done.add(d)
            x = log.get(str(h.ts))
            if x is None or h.q is None or h.e is None or h.t_out is None or (h.dhw or 0) > 0 or _num(x.get("pr")) is None:
                continue
            days.setdefault(d, []).append((loc.hour, max(h.q, 0.0), h.t_out, float(x["pr"]), max(h.e, 0.0)))
        for d, rows in days.items():
            if d not in done or len(rows) < CMP_MIN_HOURS:
                continue
            c = compare_even([r[:4] for r in rows], model, target)
            if c is not None:
                store[d] = {**c, "el_kwh": round(sum(r[4] for r in rows), 2), "kr": round(sum(r[4] * r[3] for r in rows), 2),
                            "ude": round(sum(r[2] for r in rows) / len(rows), 1)}
        for d in sorted(store)[:-CMP_KEEP_DAYS]:
            del store[d]

    def compare_view(self, s: SourceState) -> dict[str, Any] | None:
        """Oversigten til visning: i går, de seneste 7 og 30 døgn (summer over de døgn, der er regnet) og døgnene enkeltvis."""
        store = self.air.get(f"cmp:{s.sid}") or {}
        if not store:
            return None
        today = dt_util.now().date()
        keys = ("varme_kwh", "el_kwh", "kr", "model_kr", "jævn_kr", "pause_kr", "jævn_el_kwh", "pause_el_kwh")

        def span(n: int) -> dict[str, Any] | None:
            ds = [d for d in sorted(store) if d >= (today - timedelta(days=n)).isoformat()]
            if not ds:
                return None
            return {"dage": len(ds), "fra": ds[0], "til": ds[-1], **{k: round(sum(float(store[d].get(k) or 0.0) for d in ds), 1) for k in keys}}

        y = (today - timedelta(days=1)).isoformat()
        return {"i_går": {"dato": y, **store[y]} if y in store else None, "uge": span(7), "måned": span(30),
                "døgn": [{"dato": d, **{k: store[d].get(k) for k in ("timer", "ude", *keys)}} for d in sorted(store)[-14:]],
                "metode": "samme varme (rumvarme, timer uden varmt vand) leveret på tre måder: Varmemodels faktiske drift (målt el × timens "
                          "pris), jævnt over døgnet og jævnt med pause kl. 17–21 – de to sidste regnet med husets COP-model ved timens "
                          "udetemperatur og det fremløb, effekten kræver; model_kr er samme model brugt på Varmemodels egne timer"}

    def measure_source(self, text: str) -> SourceState | None:
        """Hvilken varmekilde (etage) et tiltag gælder: kildens navn i titel/beskrivelse, ellers etage-ord, ellers den vandbårne."""
        t = (text or "").lower()
        for s in self.sources.values():
            if s.name and s.name.lower() in t:
                return s
        # Et rums navn i teksten: rummets varmekilde (fx »termostat i <rum>« → rummets etage)
        for r in sorted(self.rooms_cfg, key=lambda x: -len(x.get("name") or "")):
            if r.get("name") and r["name"].lower() in t and (rs := self.room_source(r)) is not None:
                return rs
        air = next((s for s in self.sources.values() if s.kind != SOURCE_HYDRONIC), None)
        if air and any(w in t for w in ("1. sal", "1.sal", "første sal", "overetage", "1st floor", "upstairs")):
            return air
        return self.hydronic

    def _zone_hours(self, s: SourceState, room_hours: dict[str, list[Any]] | None) -> list[Hour]:
        """Kildens timer med kildens egen tilførsel (varme, eller el for luft-luft) og etagens temperatur (snit af dens rum)."""
        zone: dict[int, list[float]] = {}
        for r in self.rooms_cfg:
            if self.room_source(r) is s:
                for rh in (room_hours or {}).get(r["key"]) or []:
                    if rh.t_room is not None:
                        zone.setdefault(rh.ts, []).append(rh.t_room)
        out = []
        for h in s.last_hours:
            q = self._source_input(s, h)
            zt = zone.get(h.ts)
            out.append(replace(h, q=q, t_in=(sum(zt) / len(zt)) if zt else (h.t_in if s.kind == SOURCE_HYDRONIC else None)))
        return out

    async def _measures(self, room_hours: dict[str, list[Any]] | None = None) -> list[dict[str, Any]]:
        """Før/efter for hvert energitiltag i kalenderen, for den etage (varmekilde) tiltaget gælder.

        Vandbåren kilde: etagens varmetab (W/K) fra den målte varme. Luft-luft: etagens el pr. grad (W el/K) – varmen
        måles ikke, men ændringen i % viser, om tiltaget virker (så længe COP er nogenlunde den samme)."""
        cal = self._id(CONF_MEASURES_CALENDAR)
        if not cal or self.hydronic is None:
            return []
        days = int(self.conf.get(CONF_WINDOW_DAYS) or DEFAULT_WINDOW_DAYS)
        end = dt_util.now()
        resp = await self.hass.services.async_call(
            "calendar", "get_events", {"start_date_time": end - timedelta(days=days), "end_date_time": end},
            target={"entity_id": cal}, blocking=True, return_response=True)
        events = ((resp or {}).get(cal) or {}).get("events") or []
        zh: dict[str, list[Hour]] = {}
        out = []
        for ev in events:
            if any(w in f"{ev.get('summary') or ''} {ev.get('description') or ''}".lower() for w in LEARN_IGNORE_WORDS):
                continue  # en periode, der skal ignoreres i læringen – ikke et energitiltag
            src = self.measure_source(f"{ev.get('summary') or ''} {ev.get('description') or ''}") or self.hydronic
            if src.sid not in zh:
                zh[src.sid] = self._zone_hours(src, room_hours)
            hours = zh[src.sid]
            d = dt_util.parse_datetime(str(ev.get("start"))) or None
            if d is None:
                dd = dt_util.parse_date(str(ev.get("start")))
                d = datetime.combine(dd, datetime.min.time(), dt_util.get_default_time_zone()) if dd else None
            if d is None:
                continue
            ts = d.timestamp()
            before = [h for h in hours if h.ts < ts]
            after = [h for h in hours if h.ts >= ts + 86400]
            pw, pg = self.plant()
            fb = await self.hass.async_add_executor_job(partial(fit_heat_loss, before, plant_w_k=pw, ground=pg))
            fa = await self.hass.async_add_executor_job(partial(fit_heat_loss, after, plant_w_k=pw, ground=pg))
            chg = round((fa.value - fb.value) / fb.value * 100, 1) if fa.value and fb.value else None
            out.append({"navn": ev.get("summary"), "dato": d.date().isoformat(), "kilde": src.name,
                        "enhed": "W/K" if src.kind == SOURCE_HYDRONIC else "W el/K", "før_w_k": fb.value and round(fb.value, 1),
                        "efter_w_k": fa.value and round(fa.value, 1), "ændring_pct": chg,
                        "dage_før": round(len(before) / 24), "dage_efter": round(len(after) / 24),
                        "forklaringsgrad_før": fb.r2 and round(fb.r2, 2), "forklaringsgrad_efter": fa.r2 and round(fa.r2, 2),
                        "note": None if chg is not None else "for lidt data"})  # kravet (ca. 16 døgn på hver side) står i kortets forklaring
        return out

    # ------------------------------------------------------------ planlægning
    def wind_model(self) -> dict[str, Any]:
        """Husets lærte vindeffekt til planen, fra den vandbårne kildes kalibrering (målt varme): {"brugt": True,
        "pct_pr_ms", "usikkerhed", "middel_ms"} – eller {"brugt": False, "grund"}. Bruges først, når tallet er regnet ud af
        data, er positivt, højst WIND_MAX_PCT % pr. m/s og mindst WIND_MIN_T gange sin usikkerhed."""
        for s in self.sources.values():
            if s.kind != SOURCE_HYDRONIC:
                continue
            a = s.accepted.get("wind_effect") or {}
            v = _num(a.get("value"))
            ex = a.get("extra") or {}
            se, mean = _num(ex.get("wind_pct_se")), _num(ex.get("wind_mean_ms"))
            if v is None or a.get("source") not in ("fit", "beholdt"):
                return {"brugt": False, "grund": a.get("note") or "endnu ikke lært"}
            if not 0 < v <= WIND_MAX_PCT:
                return {"brugt": False, "pct_pr_ms": v, "grund": "uden for det rimelige område"}
            if se is None or v < WIND_MIN_T * se:
                return {"brugt": False, "pct_pr_ms": v, "usikkerhed": se, "grund": "for usikkert endnu"}
            if mean is None:
                return {"brugt": False, "pct_pr_ms": v, "grund": "mangler kalibreringens middelvind"}
            return {"brugt": True, "pct_pr_ms": v, "usikkerhed": se, "middel_ms": mean}
        return {"brugt": False, "grund": "ingen vandbåren kilde"}

    def _apply_wind(self, hours: list[PlanHour], fw: dict[int, float]) -> dict[str, Any]:
        """Vinden ind i planens timer: varmetabets faktor pr. time ud fra vejrudsigtens vind og husets lærte vindeffekt
        (1 ved kalibreringens middelvind). Uden et brugbart vindtal eller uden vind i udsigten er alt som før."""
        wm = self.wind_model()
        for h in hours:
            # Vejrudsigtens vind i alle timer: rum med deres egen vindfølsomhed bruger den, også uden husets vindtal (0.43.0)
            h.wind = fw.get(h.ts)
        if not wm.get("brugt"):
            return wm
        lo, hi = WIND_LOSS_RANGE
        n = 0
        for h in hours:
            v = fw.get(h.ts)
            if v is None:
                continue
            h.wind = v
            h.loss = round(wind_loss_factor(v, wm["pct_pr_ms"], wm["middel_ms"], lo, hi), 4)
            n += 1
        return {**wm, "timer": n}

    def sun_model(self) -> dict[str, Any]:
        """Husets gratis varme fra solen til planen (fra vejr-fittet sammen med vindtallet): {"brugt": True, "kw_klar",
        "usikkerhed", "snit"} – eller {"brugt": False, "grund"}. Bruges, når tallet er positivt, højst SUN_HOUSE_MAX_KW og
        mindst SUN_MIN_T gange sin usikkerhed."""
        for s in self.sources.values():
            if s.kind != SOURCE_HYDRONIC:
                continue
            a = s.accepted.get("wind_effect") or {}
            ex = a.get("extra") or {}
            kw, se, mean = _num(ex.get("sun_kw_clear")), _num(ex.get("sun_kw_se")), _num(ex.get("sun_mean"))
            if kw is None or a.get("source") not in ("fit", "beholdt"):
                return {"brugt": False, "grund": "endnu ikke lært"}
            if not 0 < kw <= SUN_HOUSE_MAX_KW:
                return {"brugt": False, "kw_klar": kw, "grund": "uden for det rimelige område"}
            if se is None or kw < SUN_MIN_T * se:
                return {"brugt": False, "kw_klar": kw, "usikkerhed": se, "grund": "for usikkert endnu"}
            if mean is None:
                return {"brugt": False, "kw_klar": kw, "grund": "mangler kalibreringens gennemsnitlige sol"}
            return {"brugt": True, "kw_klar": kw, "usikkerhed": se, "snit": mean}
        return {"brugt": False, "grund": "ingen vandbåren kilde"}

    def room_sun(self, ex: dict[str, Any]) -> tuple[float, float, float]:
        """Et rums sol til planen ud fra rummodellen – samme regel som afprøvningen (``calibration.sun_terms``)."""
        return sun_terms(ex)

    def _apply_sun(self, hours: list[PlanHour], fs: dict[int, float]) -> dict[str, Any]:
        """Solen ind i planens timer: vejrudsigtens sol pr. time (til rummenes sol-led) og husets gratis varme fra solen i
        forhold til normalen (kW). Uden sikre tal er alt som før."""
        hm = self.sun_model()
        rooms = [r["name"] or r["key"] for r in self.rooms_cfg if self.room_sun((self.rooms.get(r["key"]) or {}).get("extra") or {})[0] > 0]
        if not hm.get("brugt") and not rooms:
            return {"hus": False, "rum": [], "grund": hm.get("grund"), **({"kw_klar": hm["kw_klar"]} if "kw_klar" in hm else {})}
        for h in hours:
            v = fs.get(h.ts)
            h.sun = v
            if hm.get("brugt") and v is not None:
                h.sun_kw = round(hm["kw_klar"] * (v - hm["snit"]), 3)
        return {"hus": bool(hm.get("brugt")), "rum": rooms, **({"kw_klar": hm["kw_klar"]} if "kw_klar" in hm else {}),
                **({} if hm.get("brugt") else {"grund": hm.get("grund")}), "timer": sum(1 for h in hours if h.sun is not None)}

    def price_cap(self) -> float | None:
        """Prisloftet i kr pr. kWh el: Varmemodels eget tal »Prisloft« (0.47.0; 0 = intet loft) – eller en valgt tal-hjælper,
        når der er valgt en i opsætningen (None, når den ikke har et tal)."""
        if eid := self._id(CONF_PRICE_CAP_ENTITY):
            st = self.hass.states.get(eid)
            return _num(st.state) if st else None
        v = self.setting("price_cap")
        return v if v > 0 else None

    def flag(self, key: str, s: SourceState | None = None) -> bool:
        """Husets (eller en kildes) kontakt, fx »Rød: ingen varme«. En kontakt med udløb (»Jeg fryser«, »Bad nu«) er on, til
        dens timer er gået."""
        k = f"{s.sid}.{key}" if s is not None else key
        if (hours := self._timed_hours(key)) is not None:
            since = _num(self.settings.get(f"{k}_since"))
            return since is not None and time.time() < since + hours * 3600
        return bool(self.settings.get(k))

    def flag_since(self, key: str, s: SourceState | None = None) -> float | None:
        k = f"{s.sid}.{key}" if s is not None else key
        return _num(self.settings.get(f"{k}_since")) if self.flag(key, s) else None

    def _timed_hours(self, key: str) -> float | None:
        if key == BATH_NOW:
            return self.setting("dhw_boost_hours")
        return self.setting(TIMED_SWITCHES[key]) if key in TIMED_SWITCHES else None

    async def async_set_flag(self, key: str, on: bool, s: SourceState | None = None) -> None:
        k = f"{s.sid}.{key}" if s is not None else key
        if self._timed_hours(key) is not None:
            if on:
                self.settings[f"{k}_since"] = round(time.time())
            else:
                self.settings.pop(f"{k}_since", None)
        else:
            self.settings[k] = bool(on)
        await self._save()
        await self.async_replan()
        await self._house_tick()

    def _expire_flags(self, now: float) -> bool:
        """Kontakter med udløb, hvis tid er gået, slås fra (gemmes ved næste gennemregning). True = noget udløb."""
        gone = False
        timed = (*TIMED_SWITCHES, BATH_NOW)
        for k in [k for k in self.settings if k.endswith("_since")]:
            base = k[: -len("_since")]
            key = base.split(".", 1)[1] if "." in base else base
            if key not in timed:
                continue  # kun kontakterne med udløb – andre indstillinger røres ikke
            hours = self._timed_hours(key)
            since = _num(self.settings.get(k))
            if hours is None or since is None or now >= since + hours * 3600:
                self.settings.pop(k, None)
                gone = True
        return gone

    def helpers_to_take_over(self) -> list[str]:
        """De hjælpere i Home Assistant, Varmemodel kan overtage (0.47.0): rummenes gulve, prisloftet, »jeg fryser«, »bad nu«
        og en tidsplan-entitet med røde timer (Varmemodel regner selv zonerne af prisen)."""
        out = [r["min_entity"] for r in self.rooms_cfg if r.get("min_entity") and r.get("subentry_id")]
        for k in (CONF_PRICE_CAP_ENTITY, CONF_BOOST_ENTITY):
            if self.conf.get(k):
                out.append(self.conf[k])
        if self.conf.get(CONF_PRICE_ENTITY):
            out += [self.conf[k] for k in (CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY) if self.conf.get(k)]
        out += [s.eid(CONF_DHW_BOOST) for s in self.sources.values() if s.eid(CONF_DHW_BOOST)]
        return out

    async def async_take_over_helpers(self) -> list[str]:
        """Overtag hjælperne (knappen »Overtag hjælperne«): værdierne nu bliver Varmemodels egne tal og kontakter, og
        hjælperne fjernes fra opsætningen – i én opdatering, så integrationen kun genindlæses én gang. Røde timer fra en
        tidsplan-entitet afløses af Varmemodels egne zoner med »Rød: ingen varme« slået til."""
        hass, entry = self.hass, self.entry
        done: list[str] = []
        subs: list[tuple[Any, dict[str, Any]]] = []
        for sid, sub in entry.subentries.items():
            data = dict(sub.data)
            if sub.subentry_type == SUBENTRY_ROOM and (eid := data.pop(CONF_ROOM_MIN_ENTITY, None)):
                if (v := self._state_num(eid)) is not None:
                    self.settings[f"{sid}.{ROOM_FLOOR}"] = v
                subs.append((sub, data))
                done.append(eid)
            elif sub.subentry_type == SUBENTRY_SOURCE and (eid := data.pop(CONF_DHW_BOOST, None)):
                st = hass.states.get(eid)
                if st is not None and st.state == "on":
                    self.settings[f"{sid}.{BATH_NOW}_since"] = round(st.last_changed.timestamp())
                subs.append((sub, data))
                done.append(eid)
        new_data, new_opts = dict(entry.data), dict(entry.options)
        conf = {**new_data, **new_opts}
        if eid := conf.get(CONF_PRICE_CAP_ENTITY):
            if (v := self._state_num(eid)) is not None:
                self.settings["price_cap"] = v
            done.append(eid)
        if eid := conf.get(CONF_BOOST_ENTITY):
            st = hass.states.get(eid)
            if st is not None and st.state == "on":
                self.settings[f"{IM_COLD}_since"] = round(st.last_changed.timestamp())
            done.append(eid)
        drop = [CONF_PRICE_CAP_ENTITY, CONF_BOOST_ENTITY]
        if conf.get(CONF_PRICE_ENTITY) and (conf.get(CONF_BLOCK_ENTITY) or conf.get(CONF_BLOCK_NOW_ENTITY)):
            self.settings[RED_BLOCKS] = True
            done += [conf[k] for k in (CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY) if conf.get(k)]
            drop += [CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY, CONF_BLOCK_NOW_STATES]
        for d in (new_data, new_opts):
            for k in drop:
                d.pop(k, None)
        if not done:
            return []
        await self._save(force=True)
        self._bulk_until = time.time() + 30  # opdateringerne herunder skal ikke genindlæse hver for sig
        for sub, data in subs:
            hass.config_entries.async_update_subentry(entry, sub, data=data)
        hass.config_entries.async_update_entry(entry, data=new_data, options=new_opts)
        _LOGGER.info("Varmemodel har overtaget hjælperne: %s", ", ".join(done))
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return done

    def room_floor(self, r: dict[str, Any], vacation: bool = True) -> float | None:
        """Rummets gulv (°C): en valgt hjælper (læses som før), ellers Varmemodels eget tal for rummet (0.47.0), ellers det
        sidst sete fra hjælperen (så værdien følger med, når hjælperen fjernes fra opsætningen), ellers opsætningens faste tal.
        Under »Ferie« er gulvet »Ferie sænker gulvene med« lavere, dog aldrig under VACATION_FLOOR_MIN."""
        seen = self.air.setdefault("floors_seen", {})
        v: float | None = None
        if r.get("min_entity"):
            v = self._state_num(r["min_entity"])
            if v is not None and seen.get(r["key"]) != v:
                seen[r["key"]] = v
        else:
            sid = r.get("subentry_id")
            v = _num(self.settings.get(f"{sid}.{ROOM_FLOOR}")) if sid else None
            if v is None:
                v = _num(seen.get(r["key"]))
            if v is None:
                v = _num(r.get("min"))
        if v is not None and vacation and self.flag(VACATION):
            v = max(VACATION_FLOOR_MIN, v - self.setting("vacation_drop")) if v > VACATION_FLOOR_MIN else v
        return v

    async def async_set_room_floor(self, r: dict[str, Any], value: float) -> None:
        """Sæt rummets gulv: i den valgte hjælper, når der er en – ellers Varmemodels eget tal."""
        if eid := r.get("min_entity"):
            dom = eid.split(".", 1)[0]
            if dom in ("input_number", "number"):
                await self.hass.services.async_call(dom, "set_value", {"entity_id": eid, "value": value}, blocking=True)
            return
        if sid := r.get("subentry_id"):
            self.settings[f"{sid}.{ROOM_FLOOR}"] = float(value)
            await self._save()
            await self.async_replan()
            await self._house_tick()

    def zone_now(self, now: float | None = None) -> str | None:
        """Zonen lige nu efter Varmemodels egen regel: »green«, »yellow« eller »red« (None uden priser)."""
        return zone_at(self.zone_codes, self.over_cap_q, time.time() if now is None else now)

    @staticmethod
    def _local_day(ts: int) -> str:
        return dt_util.as_local(dt_util.utc_from_timestamp(ts)).date().isoformat()

    def over_cap_count(self, now: float | None = None) -> int:
        """Kvarterer over prisloftet fra det igangværende kvarter og frem (i dag og i morgen, så langt priserne rækker)."""
        now = time.time() if now is None else now
        return sum(1 for q in self.over_cap_q if q >= now - 900)

    def live_blocked(self) -> bool:
        """Blokeret lige nu af »Blokering lige nu«-entiteten (fx et prisloft pr. kvarter), ud over timeplanens blokeringer.
        Uden den – og med Varmemodels egne zoner – er et kvarter over prisloftet blokeret lige nu (0.47.0)."""
        eid = self._id(CONF_BLOCK_NOW_ENTITY)
        if not eid:
            return self.zones_used and int(time.time() // 900 * 900) in self.over_cap_q
        st = self.hass.states.get(eid) if eid else None
        if st is None:
            return False
        states = {x.strip().lower() for x in str(self.conf.get(CONF_BLOCK_NOW_STATES) or DEFAULT_BLOCK_NOW_STATES).split(",") if x.strip()}
        return str(st.state).strip().lower() in states

    def in_red_part(self, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Klokken ligger i de røde kvarterer i en delvist fri time (planens time ``cur`` har en fri del)."""
        if cur and cur.get("free") is not None:
            t = time.time() if now is None else now
            return any(a <= t < b for a, b in self.red_spans)
        return False

    def written_today(self, s: SourceState) -> int:
        """Skrivninger til varmepumpen i dag – det, der faktisk er sendt (fremløbsmål og tænd/sluk, eller luft-luft-pumpens
        setpunkt og blæser), ikke antallet af ændringer i anbefalingen (0.45.0: kortet viste 8, hvor der var sendt 30)."""
        day = dt_util.now().date().isoformat()
        if s.kind == SOURCE_HYDRONIC:
            fl, hs = self.air.get(f"flow:{s.sid}") or {}, self.air.get(f"hydro:{s.sid}") or {}
            return int((fl.get("writes") or 0) if fl.get("day") == day else 0) + int((hs.get("flips") or 0) if hs.get("day") == day else 0)
        a = self.air.get(s.sid) or {}
        return int(a.get("writes") or 0) if a.get("wday") == day else 0

    def _red_hold(self, s: SourceState, rooms: list[tuple[float, float]], blocked: bool, now: float) -> bool:
        """Varme i en blokeret (rød) periode på balance og komfort (0.46.0, brugeren 29/11-2026: »økonomi må leve med det,
        balance må tænde«): når et af kildens rum er målt mere end »må gå under gulvet i røde timer« under sit gulv, må
        kilden varme, til alle rum er RED_HOLD_HYST over den grænse igen. Aldrig på økonomi og aldrig i et kvarter over
        prisloftet. ``rooms``: (målt temperatur, gulv) for kildens rum med gulv."""
        st = self.air.setdefault(f"redhold:{s.sid}", {})
        prio = self.air_setting(s, AIR_PRIORITY) if s.kind != SOURCE_HYDRONIC else self.priority()
        capped = int(now // 900 * 900) in self.over_cap_q
        if not blocked or prio == "economy" or capped or not rooms:
            st.clear()
            return False
        allow = self.setting(CONF_RED_ALLOWANCE)
        worst = min(t - (t_min - allow) for t, t_min in rooms)
        if st.get("on"):
            if worst >= RED_HOLD_HYST:
                st.clear()
        elif worst < 0:
            st.update(on=True, since=round(now))
        return bool(st.get("on"))

    def red_hold_on(self, s: SourceState) -> bool:
        return bool((self.air.get(f"redhold:{s.sid}") or {}).get("on"))

    def _floor_rooms(self, s: SourceState) -> list[tuple[float, float]]:
        """(målt temperatur, gulv) for kildens rum, der er med i planen og har både måling og gulv."""
        out = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s or not r["in_plan"]:
                continue
            t, held = self._held_num(r["key"])
            t_min = self.room_floor(r)
            if t is not None and t_min is not None:
                out.append((t, t_min))
        return out

    def _hold_hours(self, s: SourceState, hours: list[PlanHour]) -> set[int] | None:
        """De blokerede timer, hvor kilden må varme for at holde rummene (balance og komfort): alle blokerede timer uden
        kvarterer over prisloftet. None på økonomi."""
        prio = self.air_setting(s, AIR_PRIORITY) if s.kind != SOURCE_HYDRONIC else self.priority()
        if prio == "economy":
            return None
        cap_h = {int(q // 3600 * 3600) for q in self.over_cap_q}
        return {h.ts for h in hours if h.blocked and h.ts not in cap_h}

    def _hydro_blocked(self, s: SourceState, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Blokeret lige nu for den vandbårne kilde – men ikke, mens »jeg fryser« gælder: den manuelle tilsidesættelse varmer
        også i rød og over prisloftet (0.45.0). Og ikke, mens kilden holder rummene i rød på balance/komfort (0.46.0)."""
        if (self.plans.get(s.sid) or {}).get("boost") or self.red_hold_on(s):
            return False
        return self._blocked_now(cur, now)

    def _blocked_now(self, cur: dict[str, Any] | None, now: float | None = None) -> bool:
        """Blokeret lige nu for en vandbåren kilde: timen er blokeret i planen, »Blokering lige nu« siger det, eller klokken
        ligger i de røde kvarterer i en delvist fri time (gælder også uden en »Blokering lige nu«-entitet)."""
        return bool(cur and cur.get("blocked")) or self.live_blocked() or self.in_red_part(cur, now)

    async def _on_block_now(self, event: Any) -> None:
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or (old is not None and old.state == new.state):
            return
        await self._on_replan(dt_util.now())

    @callback
    def _on_hydro_state(self, event: Any) -> None:
        """Kompressor, afrimning, varmt vand eller fremløb skiftede på en vandbåren kilde: notér rigtige skift (et Modbus-
        udfald via »utilgængelig« er intet skift) og skriv fremløbsmålet om 5 s, når opstartsløft eller stopværn skal ændre
        det – varmepumpen genstarter typisk 3 min. efter et stop, og planlægningen kører kun hvert kvarter."""
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or new.state == old.state:
            return
        if new.state in ("unavailable", "unknown") or old.state in ("unavailable", "unknown"):
            return
        eid = event.data.get("entity_id")
        now = time.time()
        for s in self.sources.values():
            if not s.conf.get(CONF_FLOW_TARGET):
                continue
            hs = self.air.setdefault(f"hydro:{s.sid}", {})
            kick = False
            self._neutral_sample(s, hs, now)
            if eid in (s.eid(CONF_LOOP_SUPPLY), s.eid(CONF_LOOP_RETURN), s.eid(CONF_LOOP_PUMP)):
                continue
            if eid == s.eid(CONF_COMPRESSOR):
                hs["comp_on_t" if new.state == "on" else "comp_off_t"] = now
                kick = True
            elif eid == s.eid(CONF_DEFROST):
                if new.state == "off":
                    hs["df_off_t"] = now
                kick = True
            elif eid == s.eid(CONF_DHW):
                if new.state == "off":
                    hs["dhw_off_t"] = now
                kick = True
            elif eid == s.eid(CONF_FLOW):
                g, _why = self._guard_value(s, hs)
                tgt = self._target_now(s)
                kick = g is not None and tgt is not None and g >= tgt + 1
            if kick and self.flow_mode(s) == "lavest" and s.sid not in self._refresh_pending:
                self._refresh_pending.add(s.sid)
                async_call_later(self.hass, 5, partial(self._flow_refresh, s.sid))

    async def _flow_refresh(self, sid: str, _now: Any = None) -> None:
        """Skriv fremløbsmålet nu efter et skift (opstartsløft/stopværn) – samme regler som planlægningen."""
        self._refresh_pending.discard(sid)
        s = self.sources.get(sid)
        if s is None or self._stopped:
            return
        full = bool(s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{sid}.{HYDRO_SWITCH}"))
        if not (full or self.settings.get(f"{sid}.{FLOW_SWITCH}")):
            return
        try:
            async with self._replan_lock:
                hours = (self.plans.get(sid) or {}).get("hours") or []
                h0 = int(time.time() // 3600 * 3600)
                cur = next((x for x in hours if x.get("ts") == h0), None)
                await self._flow_apply(s, hours, self._hydro_blocked(s, cur))
            self._notify()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("%s: fremløbet kunne ikke opdateres efter et skift", s.name, exc_info=True)

    def _varsel_check(self, s: SourceState, plan: dict[str, Any]) -> dict[str, Any] | None:
        """Kildens kandidater til besked forud: rum, der forudsiges mindst VARSEL_MIN °C under grænsen og mindst
        VARSEL_UNUSUAL °C koldere end rummets sædvanlige dårlige dag – nye, eller mindst VARSEL_WORSE °C værre end sidst
        varslet. Et rum, der ikke længere er et problem (under VARSEL_CLEAR), glemmes, så et nyt problem senere varsles igen.
        Markerer intet som varslet (det gør _varsel_all, når beskeden faktisk sendes)."""
        st = self.air.setdefault(f"varsel:{s.sid}", {})
        known: dict[str, float] = st.setdefault("rum", {})
        base: dict[str, float] = st.get("base") or {}
        by_room = {x["rum"]: x for x in plan.get("problems") or []}
        for name in list(known):
            if name not in by_room or by_room[name]["under"] < VARSEL_CLEAR:
                known.pop(name)
        cur = {n: x for n, x in by_room.items() if x["under"] >= VARSEL_MIN
               and (base.get(n) is None or x["temp"] - x["grænse"] < base[n] - VARSEL_UNUSUAL)}
        new = [n for n in cur if n not in known]
        worse = [n for n in cur if n in known and cur[n]["under"] >= known[n] + VARSEL_WORSE]
        if not new and not worse:
            return None
        return {"s": s, "plan": plan, "cur": cur, "new": new, "worse": worse, "base": base}

    def _varsel_all(self, plans: dict[str, dict[str, Any]], now: float) -> None:
        """Besked forud – én samlet for huset (alle varmekilder) og højst én pr. VARSEL_COOLDOWN; et nyt problem, der begynder
        inden for VARSEL_URGENT, sendes dog straks (der er stadig tid til at gøre noget). Hændelsen EVENT_VARSEL bærer en
        færdig tekst (dansk) og data, så en automation kan sende den videre (fx til telefonen)."""
        cands = [c for sid, pl in plans.items() if (src := self.sources.get(sid)) is not None
                 for c in [self._varsel_check(src, pl)] if c]
        if not cands:
            return
        g = self.air.setdefault("varsel", {})
        # Nødbesked: kun et nyt, usædvanligt problem, der begynder inden for VARSEL_URGENT (lange røde dage har deres egen besked
        # én gang pr. døgn), og højst én pr. VARSEL_COOLDOWN
        urgent = []
        for c in cands:
            # Kun et problem, der ligger fremme: et, der allerede er begyndt (fx midt i en blokering), giver ingen besked –
            # den kom ellers aften efter aften, mens intet kunne gøres (0.45.0)
            un = [n for n in c["new"] if 0 < c["cur"][n]["fra_ts"] - now < VARSEL_URGENT]
            if un:
                urgent.append({**c, "new": un, "worse": [], "cur": {n: c["cur"][n] for n in un}})
        cands = urgent
        if not cands or now - float(g.get("t") or 0) < VARSEL_COOLDOWN:
            return
        parts, rows_all, last, warn_cant, raises = [], [], now, False, []
        for c in cands:
            s, cur, base = c["s"], c["cur"], c["base"]
            for n in c["new"] + c["worse"]:
                self.air[f"varsel:{s.sid}"]["rum"][n] = cur[n]["under"]
            rows = sorted(cur.values(), key=lambda x: (x["fra_ts"], -x["under"]))
            items = []
            for x in rows:
                usual = f", normalt ned til {x['grænse'] + base[x['rum']]:.1f}" if base.get(x["rum"]) is not None else ""
                items.append(f"- {x['rum']} {x['temp']:.1f} °C {_clock(x['ts'])} (grænse {x['grænse']:.1f}{usual}"
                             + (f", under fra {_clock(x['fra_ts'])}" if x["fra_ts"] < x["ts"] else "") + ")")
                rows_all.append({"kilde": s.name, **x})
            parts.append(f"{s.name}:\n" + "\n".join(items))
            last = max([last] + [x["ts"] + 3600 for x in rows])
            warn_cant |= any("kan ikke dækkes" in w for w in c["plan"].get("warnings") or [])
            if c["plan"].get("flow_raise"):
                raises.append(f"{s.name} hæver allerede fremløbet {c['plan']['flow_raise']:.0f} °C.")
        reds = [(a, b) for a, b in self.red_spans if b > now and a < last]
        extra = []
        if reds:
            extra.append("Blokeret " + ", ".join(f"{_clock(a)}–{dt_util.as_local(dt_util.utc_from_timestamp(b)).strftime('%H:%M')}"
                                                 for a, b in reds) + ".")
        if warn_cant:
            extra.append("Planen kan ikke dække behovet i de frie timer.")
        extra += raises
        text = _dk_txt("\n\n".join(parts) + ("\n\n" + " ".join(extra) if extra else "")).strip()
        first = min(rows_all, key=lambda x: x["fra_ts"])
        short = _dk_txt(", ".join(dict.fromkeys(x["rum"] for x in rows_all)) + f" under grænsen fra {_clock(first['fra_ts'])}.")
        g.update(t=round(now), tekst=text)
        self._varsel_send({
            "titel": "Varme: problem inden for 3 timer", "type": "snart", "kort": short,
            "kilde": " og ".join(c["s"].name for c in cands), "nye": [n for c in cands for n in c["new"]],
            "værre": [n for c in cands for n in c["worse"]], "tekst": text,
            "problemer": [{"kilde": x["kilde"], "rum": x["rum"], "kl": _ts_local_iso(x["ts"]), "fra": _ts_local_iso(x["fra_ts"]),
                           "temp": x["temp"], "grænse": x["grænse"], "under": x["under"], "blokeret": x["blokeret"]} for x in rows_all],
            "blokeret": [{"fra": _ts_local_iso(a), "til": _ts_local_iso(b)} for a, b in reds],
        })

    def _red_day_msg(self, plans: dict[str, dict[str, Any]], now: float) -> None:
        """Lang rød dag (brugerens regel): røde timer pr. døgn talt pr. kvarter (rød zone og prisloft). Over RED_DAY_H er der
        noget at være opmærksom på – én besked pr. døgn, så snart det er kendt (typisk når morgendagens priser kommer), og
        før døgnets første røde kvarter. Den nævner de røde perioder og planens laveste temperaturer for døgnets rum, og
        de rum markeres som varslet (ingen nødbesked bagefter for det samme)."""
        g = self.air.setdefault("varsel", {})
        if "dage" not in g and not self._red_q:
            return  # lige efter en genstart: de røde kvarterer er ikke læst endnu – første kørsel venter (ellers blev kendte dage sendt)
        first_run = "dage" not in g
        sent: list[str] = g.setdefault("dage", [])
        today = dt_util.now().date()
        per_day: dict[str, list[int]] = {}
        for q in sorted(self._red_q):
            per_day.setdefault(dt_util.as_local(dt_util.utc_from_timestamp(q)).date().isoformat(), []).append(q)
        for d, qs in sorted(per_day.items()):
            hrs = len(qs) / 4
            if hrs <= RED_DAY_H or d in sent:
                continue
            if first_run:
                sent.append(d)  # kendte dage ved første kørsel: ingen besked (brugeren kender dem allerede)
                continue
            if d < today.isoformat() or (d == today.isoformat() and min(qs) <= now):
                continue  # døgnet er gået i gang – beskeden skulle være kommet før
            day_end = max(qs) + 900
            spans = [(a, b) for a, b in self.red_spans if a < day_end and b > min(qs)]
            span_txt = ", ".join(f"{dt_util.as_local(dt_util.utc_from_timestamp(a)).strftime('%H:%M')}–"
                                 f"{dt_util.as_local(dt_util.utc_from_timestamp(b)).strftime('%H:%M')}" for a, b in spans)
            label = {0: "I dag", 1: "I morgen", 2: "I overmorgen"}.get((datetime.fromisoformat(d).date() - today).days, d)
            items, rows = [], []
            for sid, pl in plans.items():
                src = self.sources.get(sid)
                if src is None:
                    continue
                st = self.air.setdefault(f"varsel:{sid}", {})
                base = st.get("base") or {}
                mine = [x for x in pl.get("problems") or [] if x["under"] >= VARSEL_MIN
                        and min(qs) - 6 * 3600 <= x["ts"] <= day_end + 6 * 3600]
                for x in sorted(mine, key=lambda x: -x["under"]):
                    usual = f", normalt ned til {x['grænse'] + base[x['rum']]:.1f}" if base.get(x["rum"]) is not None else ""
                    items.append(f"- {x['rum']} {x['temp']:.1f} °C {_clock(x['ts'])} (grænse {x['grænse']:.1f}{usual})")
                    st.setdefault("rum", {})[x["rum"]] = x["under"]
                    rows.append({"kilde": src.name, **x})
            # Lang tekst (Home Assistants notifikationer, markdown) og kort tekst (telefonen)
            text = _dk_txt(f"{label}: {hrs:g} røde timer ({span_txt}).\n\n"
                           + ("Planen forventer:\n" + "\n".join(items) if items else "Planen forventer, at rummene holder."))
            worst = max(rows, key=lambda x: x["under"]) if rows else None
            short = _dk_txt(f"{hrs:g} røde timer ({span_txt}). "
                            + (f"{len(rows)} rum under grænsen – værst {worst['rum']} {worst['temp']:.1f} °C." if worst
                               else "Rummene forventes at holde."))
            sent.append(d)
            g["dage"] = sent[-10:]
            self._varsel_send({
                "titel": f"Varme: lang rød dag {label.lower()}", "type": "rød_dag", "kilde": "Huset", "dato": d, "røde_timer": hrs,
                "tekst": text, "kort": short, "nye": [], "værre": [],
                "problemer": [{"kilde": x["kilde"], "rum": x["rum"], "kl": _ts_local_iso(x["ts"]), "fra": _ts_local_iso(x["fra_ts"]),
                               "temp": x["temp"], "grænse": x["grænse"], "under": x["under"], "blokeret": x["blokeret"]} for x in rows],
                "blokeret": [{"fra": _ts_local_iso(a), "til": _ts_local_iso(b)} for a, b in spans],
            })

    def _room_base_sync(self, s: SourceState) -> dict[str, float]:
        """Det sædvanlige pr. rum: margen over gulvet på en almindelig dårlig dag de seneste VARSEL_DAYS døgn (VARSEL_PCT-
        fraktilen af døgnenes laveste time, fra langtidsstatistikken) – en dyk, der sker hver uge, er ikke en nyhed."""
        rooms = [r for r in self.rooms_cfg if self.room_source(r) is s and r["in_plan"] and r.get("key")]
        if not rooms:
            return {}
        end = dt_util.as_utc(dt_util.start_of_local_day())
        stats = statistics_during_period(self.hass, end - timedelta(days=VARSEL_DAYS), end, {r["key"] for r in rooms}, "hour", None, {"min"})
        out: dict[str, float] = {}
        for r in rooms:
            floor = self.room_floor(r)
            days: dict[str, float] = {}
            for row in stats.get(r["key"], []):
                v, t = _num(row.get("min")), row.get("start")
                if v is None or t is None:
                    continue
                d = dt_util.as_local(dt_util.utc_from_timestamp(t if isinstance(t, (int, float)) else t.timestamp())).date().isoformat()
                days[d] = min(days.get(d, v), v)
            if (b := usual_margin(list(days.values()), floor)) is not None:
                out[r["name"] or r["key"]] = b
        return out

    def _guard_value(self, s: SourceState, hs: dict[str, Any]) -> tuple[float | None, str | None]:
        """Varmemodel bestemmer start og stop – varmepumpens egen termostat skal ikke nå at stoppe kompressoren:
        • opstart (kompressoren står i varme, de første START_PHASE_S efter start, under en afrimning og START_PHASE_S efter):
          mindst retur + startløftet – varmepumpen kører lavt flow i opstarten, så fremløbet skyder over målet
        • drift (kompressoren kører, ikke lige efter afrimning): mindst fremløbet − ANTI_STOP_GAP, så fremløbet aldrig når
          målet + varmepumpens stopmargen (ca. 4 °C) – heller ikke på laveste effekt
        Intet under eller lige efter varmt vand. Returnerer (mindste mål, »opstart«/»stopværn«) eller (None, None)."""
        now = time.time()
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        if comp is None or comp.state not in ("on", "off"):
            return None, None
        dhw = self.hass.states.get(s.eid(CONF_DHW) or "")
        if (dhw is not None and dhw.state == "on") or now - (_num(hs.get("dhw_off_t")) or 0) < DHW_AFTER_S:
            return None, None
        dfs = self.hass.states.get(s.eid(CONF_DEFROST) or "")
        df_on = dfs is not None and dfs.state == "on"
        df_age = now - (_num(hs.get("df_off_t")) or 0)
        on = comp.state == "on"
        on_t = max(_num(hs.get("comp_on_t")) or 0, _num(hs.get("comp_since")) or 0) if on else 0
        start = (not on) or now - on_t < START_PHASE_S or df_on or df_age < START_PHASE_S
        vals: list[tuple[float, str]] = []
        if start and (v := start_flow(self._ret_start(s, hs), self._start_k(hs), SOFT_OVER_RETURN_K, SOFT_FLOOR)) is not None:
            vals.append((v, "opstart"))
        if on and not df_on and df_age >= 300 and (out := self._state_num(s.eid(CONF_FLOW))) is not None:
            vals.append((float(ceil(out - ANTI_STOP_GAP - 1e-9)), "stopværn"))
        if not vals:
            return None, None
        return max(vals)

    async def _on_replan(self, _now: datetime) -> None:
        try:
            async with self._replan_lock:
                await self.async_replan()
            await self._house_tick()
        except Exception as err:  # noqa: BLE001 – planen må aldrig vælte integrationen
            _LOGGER.exception("Planlægning fejlede")
            # »updated« bevares fra den seneste gode plan, så det kan ses udefra, hvor gammel planen er
            self.plan_meta = {**self.plan_meta, "inputs_ok": False, "missing": [f"fejl: {err}"]}
            await self._control_without_plan(str(err))
            self._notify()
        else:
            self._plan_fail_since = None
            self._drift_clear("plan")

    async def _control_without_plan(self, err: str) -> None:
        """Planlægningen fejlede: styr videre efter den seneste gode plan (dens timer rækker et døgn eller mere), så en
        blokering stadig slukker, og varmen stadig tændes til tiden. Dækker planen ikke timen nu, håndhæves kun blokeringen
        – varmepumpen står ellers, som den stod. Har det varet PLAN_FAIL_MSG_S, sendes én besked."""
        now = time.time()
        if self._plan_fail_since is None:
            self._plan_fail_since = now
        h0 = int(now // 3600 * 3600)
        for sid, s in self.sources.items():
            if s.kind != SOURCE_HYDRONIC:
                continue
            hours = (self.plans.get(sid) or {}).get("hours") or []
            try:
                async with self._replan_lock:
                    if any(x.get("ts") == h0 for x in hours):
                        await self._control_hydro(s, hours, now, h0)
                    elif self.live_blocked() and s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{sid}.{HYDRO_SWITCH}"):
                        await self._hydro_apply(s, False, True, hours)
            except Exception:  # noqa: BLE001 – nødstyringen må heller aldrig vælte integrationen
                _LOGGER.exception("%s: styring uden frisk plan fejlede", s.name)
        if now - self._plan_fail_since >= PLAN_FAIL_MSG_S:
            self._drift_msg("plan", "Varme: planlægningen fejler",
                            "Varmemodel kan ikke lave en ny plan og styrer efter den seneste.",
                            f"Planlægningen har fejlet siden {_clock_hm(self._plan_fail_since)}. Varmemodel styrer efter den seneste "
                            f"gode plan, og en blokering slukker stadig varmen.\n\nFejl: {err}")

    def _drift_msg(self, key: str, titel: str, kort: str, tekst: str) -> None:
        """Én driftsbesked pr. hændelse: samme nøgle sender først igen, når fejlen har været væk (``_drift_clear``)."""
        g = self.air.setdefault("varsel", {}).setdefault("drift", {})
        if g.get(key):
            return
        g[key] = round(time.time())
        self._varsel_send({"titel": titel, "type": "drift", "kort": kort, "tekst": tekst, "kilde": "Varmemodel",
                                                "nye": [], "værre": [], "problemer": [], "blokeret": []})

    def _varsel_send(self, data: dict[str, Any]) -> None:
        """En besked fra Varmemodel (0.47.0): hændelsen ``varmemodel_varsel`` som før (til egne automationer) – og, når der er
        valgt modtagere i opsætningen, sendt direkte: en vedvarende besked i Home Assistant og en kort besked til hver valgt
        notify-tjeneste (med et link til fanen, når der er valgt en side)."""
        self.hass.bus.async_fire(EVENT_VARSEL, data)
        targets = [t for t in (self.conf.get(CONF_NOTIFY) or []) if t]
        if not targets:
            return
        title = str(data.get("titel") or "Varmemodel")
        nid = f"varmemodel_{data.get('type') or 'varsel'}_{data.get('dato') or ''}"
        self.hass.async_create_task(self.hass.services.async_call(
            "persistent_notification", "create", {"notification_id": nid, "title": title, "message": str(data.get("tekst") or data.get("kort") or "")}))
        self._notify_targets(targets, title, f"{data.get('kort') or 'Se detaljer.'} Detaljer i Home Assistant.", data.get("tag"))

    def _notify_targets(self, targets: list[str], title: str | None, message: str, tag: str | None = None) -> None:
        url = self.conf.get(CONF_NOTIFY_URL) or None
        for t in targets:
            dom, _, svc = str(t).partition(".")
            if dom != "notify" or not svc:
                continue
            extra: dict[str, Any] = {}
            if url:
                extra.update(clickAction=url, url=url)
            if tag:
                extra["tag"] = tag
            payload: dict[str, Any] = {"message": message, **({"title": title} if title else {}), **({"data": extra} if extra else {})}
            self.hass.async_create_task(self._notify_call(svc, payload))

    async def _notify_call(self, svc: str, payload: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call("notify", svc, payload, blocking=True)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Varmemodel: beskeden kunne ikke sendes med notify.%s", svc)

    def _missing_msg(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """»Mangler data« som besked (0.47.0): når et rum eller udeføleren falder ud (også når flere falder ud), og beskeden
        fjernes igen fra telefonen, når alt måler."""
        targets = [t for t in (self.conf.get(CONF_NOTIFY) or []) if t]
        if not targets:
            return
        b_r, a_r = set((before.get("rum") or {})), set((after.get("rum") or {}))
        new = sorted(a_r - b_r) + (["udeføleren"] if after.get("udeføler") and not before.get("udeføler") else [])
        if new:
            parts = []
            for name, x in (after.get("rum") or {}).items():
                t = x.get("sidste_måling")
                parts.append(f"{name} (sidste måling {_hhmm(t)})" if t else f"{name} (aldrig målt)")
            if after.get("udeføler"):
                parts.append("udeføleren")
            self._notify_targets(targets, "Varmemodel mangler data",
                                 f"{', '.join(parts)} har ikke målt i over 30 min. Varmemodel bruger forudsigelsen imens. Tjek føleren.",
                                 "varmemodel_mangler_data")
        elif (b_r or before.get("udeføler")) and not (a_r or after.get("udeføler")):
            mob = [t for t in targets if str(t).startswith("notify.mobile_app_")]
            self._notify_targets(mob, None, "clear_notification", "varmemodel_mangler_data")

    def _drift_clear(self, key: str) -> None:
        ((self.air.get("varsel") or {}).get("drift") or {}).pop(key, None)

    def _price_guard(self, eid: str, prices: dict[int, float], qprices: dict[int, float], h0: int,
                     now: float) -> tuple[dict[int, float], dict[int, float], dict[str, Any] | None]:
        """Prisen skal være på plads, før planen bygger på den (0.45.0).

        Kendte timers pris ændrer sig ikke. Afviger den friske liste tydeligt fra den, planen sidst blev lagt på (29/11-2026:
        priskilden gav i et kvarter efter en genstart priser uden tariffer, 1,55 mod 2,18 kr, og prisloftet så ingen
        kvarterer over loftet), holdes de kendte priser – kun for de timer, der er kendt – i højst PRICE_HOLD_S. Derefter
        er den nye liste den rigtige (fx ændrede tariffer). Giver (timepriser, kvarterspriser, hvad der holdes)."""
        ref = self.air.get("price_ref") or {}
        same = ref.get("e") == eid
        ref_h = {int(k): float(v) for k, v in (ref.get("h") or {}).items()} if same else {}
        ref_q = {int(k): float(v) for k, v in (ref.get("q") or {}).items()} if same else {}
        dev = price_deviation({k: v for k, v in prices.items() if k >= h0}, ref_h)
        if dev is not None:
            since = self._price_hold_since = self._price_hold_since or now
            if now - since <= PRICE_HOLD_S:
                return ({k: ref_h[k] for k in prices if k in ref_h}, {k: ref_q[k] for k in qprices if k in ref_q},
                        {"siden": _ts_local_iso(since), "afvigelse_pct": round(dev * 100)})
            _LOGGER.warning("Prislisten har afveget %.0f %% fra den kendte i over %s min. – den nye bruges nu", dev * 100, PRICE_HOLD_S // 60)
        self._price_hold_since = None
        # De kendte priser føres videre, når den friske liste stemmer med dem. Uden kendte priser (første gang) gemmes listen
        # først et stykke tid efter start: lige efter en genstart kan kilden selv være ufuldstændig
        if prices and (ref_h or now - self._started >= PRICE_REF_START_S):
            self.air["price_ref"] = {"e": eid, "t": round(now), "h": {str(k): round(v, 4) for k, v in prices.items() if k >= h0 - 3600},
                                     "q": {str(k): round(v, 4) for k, v in qprices.items() if k >= h0 - 3600}}
        return prices, qprices, None

    def _inputs_pending(self) -> list[str]:
        """Pris- og blokeringsentiteter uden tilstand – lige efter en genstart er de måske ikke gendannet endnu."""
        out = []
        for key in (CONF_PRICE_ENTITY, CONF_BLOCK_ENTITY, CONF_BLOCK_NOW_ENTITY, CONF_BLOCK_QUARTERS_ENTITY):
            eid = self._id(key)
            if eid and ((st := self.hass.states.get(eid)) is None or st.state in ("unavailable", "unknown")):
                out.append(eid)
        return out

    def _parse_local(self, s: str) -> datetime | None:
        d = dt_util.parse_datetime(s)
        if d is None:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt_util.get_default_time_zone())
        return d

    # ------------------------------------------------------------ luft-luft-styring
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
                     night: bool, g: float | None, now: float) -> dict[str, Any]:
        """Skal ventilationen køre nu – og med hvilken hastighed? (se _air_step)."""
        sel = str(self.air_setting(s, AIR_VENT_ROOMS) or "")
        names = [x.strip() for x in sel.split("+") if x.strip()]
        rooms = [r for r in show if r.name in names and r.t_min > -50]
        maks = self.air_setting(s, AIR_VENT_NIGHT if night else AIR_VENT_DAY)
        running = bool(self.air_assist(s))
        vs = a.setdefault("vent", {})
        res: dict[str, Any] = {"styrer": bool(self.air_setting(s, AIR_VENT_SWITCH)), "rum": names, "nat": night, "maks": maks,
                               "maks_dag": self.air_setting(s, AIR_VENT_DAY), "maks_nat": self.air_setting(s, AIR_VENT_NIGHT), "kører": running}
        if not rooms or g is None:
            res.update(til=False, grund="ingen rum eller føler ved enheden")
            return res
        under = min(r.t_now - r.t_min - pre.get(r.name, 0.0) for r in rooms)
        forvarm = any(pre.get(r.name, 0.0) > 0 for r in rooms)
        coldest = min(r.t_now for r in rooms)
        need = under < 0 or (running and under < 0.3) or (forvarm and under < 0.5)
        warm = g >= coldest + (0.5 if running else 1.0)
        want = need and warm and (not blocked or boost)
        if not need:
            why = f"rummene har varme nok (koldeste {under:+.1f} °C over gulvet{' + forvarmning' if forvarm else ''})"
        elif not warm:
            why = f"føleren ved enheden ({g:.1f} °C) er ikke varmere end det koldeste rum ({coldest:.1f} °C) + {0.5 if running else 1.0:.1f}"
        elif blocked and not boost:
            why = "blokeret – slukket"
        else:
            why = f"et rum skal bruge varme ({under:+.1f} °C fra gulvet{' + forvarmning' if forvarm else ''})"
        if want != running and not (blocked and not want) and now - float(vs.get("t", 0.0)) < AIR_VENT_HOLD:
            want, why = running, f"{why} – venter (skifter højst hvert {AIR_VENT_HOLD // 60}. minut)"
        res.update(til=want, grund=why, under=round(under, 2))
        return res

    async def _vent_apply(self, s: SourceState, v: dict[str, Any]) -> None:
        """Ventilationen til/fra og dens hastighed – kun det, der ikke allerede står sådan."""
        mode_e, sp_e = s.conf.get(CONF_ASSIST), s.conf.get(CONF_ASSIST_SPEED)
        mst = self.hass.states.get(mode_e or "")
        if mst is None or mst.state in ("unknown", "unavailable"):
            return
        want = bool(v.get("til"))
        a = self.air.setdefault(s.sid, {}).setdefault("vent", {})
        dom = mode_e.split(".", 1)[0]
        if want and sp_e and (maks := _num(v.get("maks"))) is not None and _num((self.hass.states.get(sp_e) or mst).state) != maks:
            await self.hass.services.async_call(sp_e.split(".", 1)[0], "set_value", {"entity_id": sp_e, "value": maks}, blocking=True)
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
        if key in (AIR_VENT_DAY, AIR_VENT_NIGHT):
            sp = self.hass.states.get(s.conf.get(CONF_ASSIST_SPEED) or "")
            if sp is None:
                return ["til"]
            lo, hi = _num(sp.attributes.get("min")), _num(sp.attributes.get("max"))
            lo, hi = max(1, int(lo or 1)), int(hi or 4)
            return [str(k) for k in range(lo, hi + 1)]
        if key in (AIR_SP_TOP, AIR_SP_LOW):
            lo, hi, stp = float(a.get("min_temp") or 16), float(a.get("max_temp") or 30), float(a.get("target_temp_step") or 0.5)
            if key == AIR_SP_LOW and (base := self._air_floor_base(s)) is not None:
                lo = base  # det laveste setpunkt kan ikke være lavere end det, rummene skal holde
            return [f"{lo + k * stp:.1f}" for k in range(int(round((hi - lo) / stp)) + 1)]
        return []

    def air_setting(self, s: SourceState, key: str) -> Any:
        """En luft-luft-indstilling for kilden (gemt i Varmemodel), ellers standarden."""
        v = self.settings.get(f"{s.sid}.{key}")
        if key == AIR_SP_LOW:
            # brugerens valg – men aldrig under rummenes højeste gulv (hæves gulvene, følger det laveste setpunkt med)
            low = [x for x in (_num(v), self._air_floor_base(s)) if x is not None]
            return f"{max(low):.1f}" if low else None
        if v is not None:
            return v
        if key in (AIR_SWITCH, AIR_VENT_SWITCH):
            return False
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
        cst = self.hass.states.get(self.air_climate(s) or "")
        fans = fan_options((cst.attributes if cst else {}).get("fan_modes")) or ["–"]
        if key == "air_fan_day":
            return fans[-1]
        if key == "air_fan_night":
            return fans[-2] if len(fans) > 1 else fans[-1]
        return UNCHANGED

    def _air_floor_base(self, s: SourceState) -> float | None:
        """Det højeste gulv blandt de rum, kilden betjener, som setpunkt (afrundet til klimaentitetens trin og inden for
        dens grænser): så varmt skal der mindst være ved enheden, før rummene kan holde deres gulv. None uden rum med gulv."""
        st = self.hass.states.get(self.air_climate(s) or "")
        a = st.attributes if st else {}
        lo, hi, stp = float(a.get("min_temp") or 16), float(a.get("max_temp") or 30), float(a.get("target_temp_step") or 0.5)
        floors = []
        for r in self.rooms_cfg:
            if self.room_source(r) is s and r["in_plan"]:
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

    @staticmethod
    def _air_migrate(a: dict[str, Any]) -> None:
        """Ny opbygning af stigen (eller en anden føler ved enheden): trinenes navne skifter betydning, så det lærte –
        forbrug, virkning, starttrin – samles forfra (historikken læses igen), og stigen starter fra en frisk tilstand."""
        if a.get("lad_v") == AIR_LADDER_VERSION:
            return
        for k in ("w", "eff", "start", "room_eff", "eff_curve", "soft_cap_w", "soft_tested", "step", "rung", "anchor", "cmd",
                  "not_enough", "bf", "bf_eff", "bf_eff_info", "act", "e", "tp"):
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
                  p_w: float | None = None, shift: float = 0.0) -> dict[str, Any]:
        """Stigen for en luft-luft-kilde: hvilket trin (blæser + setpunkt) planens »varme« skal køre på.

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
        lo, hi = float(attrs.get("min_temp") or 16), float(attrs.get("max_temp") or 30)
        top_v = _num(self.air_setting(s, AIR_SP_TOP))
        top = min(hi, max(lo, top_v if top_v is not None else hi))
        ref, ref_name, _ref_eid = self._air_ref(s, attrs)
        below = AIR_ANCHOR_BELOW if ref is not None else 0.0
        floors = [r.t_min for r in show if r.t_min > -50]
        # Stigens laveste setpunkt – modstykket til toppen: brugerens valg, men aldrig under rummenes højeste gulv. Der
        # skal mindst være så varmt ved enheden, som de rum, den betjener, skal holde – ellers kan de ikke nå deres gulv.
        low_v = [x for x in (_num(self.settings.get(f"{s.sid}.{AIR_SP_LOW}")), round(max(floors) / stp) * stp if floors else None) if x is not None]
        sp_low = min(top, max(lo, max(low_v))) if low_v else None
        if ref is None:
            # ingen føler ved enheden: fra rummenes højeste gulv
            anchor = round((max(floors) if floors else 20.0) / stp) * stp
        else:
            # ankeret flytter først, når føleren er gået et stykke forbi afrundingens grænse (ellers skifter setpunktet
            # frem og tilbage om et halvt trin)
            want_a, prev_a = ref - below, a.get("anchor")
            anchor = prev_a if prev_a is not None and abs(want_a - prev_a) <= stp / 2 + AIR_ANCHOR_HYST else round(want_a / stp) * stp
        anchor = round(anchor, 2)
        a["anchor"] = anchor
        # Stigen starter aldrig under det laveste setpunkt, og spændet regnes derfra: ellers bliver trin under det laveste
        # til kopier (samme setpunkt og blæser) og toppen kun ankeret + spændet (gangen 18,5 → 19,5–20,0 i stedet for 19,5–22,5)
        base = max(anchor, sp_low) if sp_low is not None else anchor
        sp_min = round(min(max(lo, base), top), 2)
        sp_max = max(sp_min, min(top, base + AIR_SPAN))
        fmin = self.air_setting(s, "air_fan_min")
        ladder = build_ladder(fans, cap, sp_min, sp_max, stp, quiet, fmin if fmin in fans else None)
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
        pre, blk = preload_per_room([{"blocked": h["blocked"]} for h in p.hours], p.rooms, 3.0)
        # Må rummene gå under gulvet i røde timer (brugerens valg), forvarmes der tilsvarende mindre
        allow = self.setting(CONF_RED_ALLOWANCE)
        pre = {k: round(v - allow, 2) for k, v in pre.items() if v - allow > 0}
        meas = [r for r in show if r.t_min > -50 and not r.held]
        if shift:
            # Hold i rød (balance/komfort, 0.46.0): rummene måles mod grænsen i røde timer (gulvet minus ``shift``), uden
            # forvarmning – der varmes kun, til de er oppe ved den igen
            pre = {}
            meas = [replace(r, t_min=r.t_min - shift) for r in meas]
        margins = {r.name: round(r.t_now - r.t_min - pre.get(r.name, 0.0), 2) for r in meas}
        # Ned kun når alle rum er over gulv + forvarmning + rummodellens egen usikkerhed (ingen fast margen)
        down_ok = bool(meas) and all(r.t_now - r.t_min - pre.get(r.name, 0.0) >= r.margin for r in meas)
        if prio == "economy" and meas:
            # Økonomi prøver hele tiden et trin lavere, så længe varmepumpen skal køre: når alle rum er over målet (gulv +
            # forvarmning) og – med den målte tendens – stadig er det om en time. Rummodellens usikkerhed som margen er for
            # forsigtig her: et trin, der viser sig at være for lidt, gås der op fra igen (og det prøves ikke straks igen)
            rise_ = self._air_rise.get(s.sid) or {}
            down_ok = all((m_ := r.t_now - r.t_min - pre.get(r.name, 0.0)) >= 0 and m_ + min(0.0, rise_.get(r.name, 0.0)) >= 0
                          for r in meas)
        t_out = p.hours[0]["t_out"] if p.hours else None
        b = band(t_out)
        starts = a.setdefault("start", {})
        w_l = a.get("w", {})
        el_now = p.hours[0].get("el_kw") if p.hours else None
        eff_l = a.get("eff", {})
        vent = self.air_assist(s)
        vkey = "" if vent is None else ("|vent til" if vent else "|vent fra")
        # Pr. udetemperatur-bånd (5 °C): ved kulde trækker samme trin mere og giver mindre varme pr. kWh el.
        # Uden nok data i båndet bruges trinets samlede tal (alle udetemperaturer).
        bkey = f"@{b}" if b is not None else ""
        # Det, der er lært på ét trin, deles med de andre: nat og dag har hver sin maks. blæser og dermed hver sine trin,
        # men samme setpunkt over gulvet. Uden egne målinger bruges de andre blæseres tal (»delt«), ellers et skøn mellem
        # de nærmeste lærte setpunkter (»skøn«). Kun stigens egne blæsere deles (ikke fx »Auto« fra en anden styring).
        own = {*fans, "quiet"}
        fo = lambda x: (x.preset or x.fan or "", level(x.setpoint))  # noqa: E731
        wl = [w_lookup(w_l, *fo(x), b, own) for x in ladder]
        lw = [v for v, _src in wl]
        # Virkningen læres pr. ventilations-tilstand: ventilationen ændrer, hvor meget af varmen rummene får
        el_ = [eff_lookup(eff_l, *fo(x), vkey, b, own) for x in ladder]
        le = [v for v, _src, _n in el_]
        # Mest varme pr. kWh el, når trinenes virkning er lært (egne eller delte målinger – et skøn mellem to setpunkter er
        # for løst til at vælge mellem trin på); ellers laveste trin, hvis forbrug dækker planens el
        real = [k for k in range(len(ladder)) if wl[k][1] in ("trin", "delt") and el_[k][1] in ("trin", "delt")]
        tgt = efficient_step([lw[k] if k in real else None for k in range(len(ladder))],
                             [le[k] if k in real else None for k in range(len(ladder))], el_now * 1000 if el_now else None)
        if tgt is None:
            tgt = target_step(lw, el_now * 1000 if el_now else None)
        if tgt is not None and ladder[tgt].preset == POWERFUL:
            # planens mål er aldrig powerful (det larmer – det bruges kun på vej op, når et rum er under gulvet): højeste
            # blæser på samme temperatur
            tgt = max(0, tgt - 1)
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
                start = top_of(ladder, tgt if tgt is not None else 0)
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
                a["eff_curve"] = sorted({(round(lw[k] / 1000, 3), round(le[k], 4)) for k in range(min(len(lw), len(le)))
                                         if lw[k] and le[k] and wl[k][1] != "skøn" and el_[k][1] != "skøn"})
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
                floor_step = min(mid, top_of(ladder, tgt)) if (tgt is not None and under) else None
                start = mid if start_free else min(start, mid)
                if floor_step is not None:
                    start = max(start, floor_step)
                a["soft_cap_w"] = lw[mid] if mid < len(lw) else None  # planen regner med midterste trin pr. time
                up_every = AIR_SOFT_UP_EVERY
                rising = self._air_rise.get(s.sid) or {}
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
            if prev is None and margins and all(v < 0 for v in margins.values()):
                start = top_of(ladder, start if (start_learned and start is not None) else 0)  # (den lærte starttemperatur)
                if up_every:
                    a["soft_note"] = "alle rum er under gulvet – starter på højeste blæser"
            # Et trin, der lige har vist sig ikke at være nok (et rum under gulvet, der ikke steg), prøves ikke igen med det
            # samme: der gås først ned til det, når overskuddet har holdt dobbelt så længe
            ne = find(a.get("not_enough"))
            floor_i = None if ne is None else min(len(ladder) - 1, ne + 1)
            i, changed, down_since, reason = choose_step(prev, n_steps, margins, down_ok,
                                                         now, float(a.get("changed", 0.0)), a.get("down_since"), start, tgt,
                                                         up_to=up_from(ladder, prev) if prev is not None else None, floor=floor_i,
                                                         down_to=down_from(ladder, prev) if prev is not None else None,
                                                         **({"up_every": up_every, "rising": rising, "min_rise": min_rise, "rise_txt": rise_txt}
                                                            if up_every else {}))
            if not start_learned:
                reason = reason.replace(" (lært for udetemperaturen)", "")
            if i is not None and ladder[i].preset == POWERFUL and (not margins or min(margins.values()) >= 0):
                # powerful kun, mens et rum er under gulvet – ellers højeste blæser på samme temperatur (det larmer)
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
            reason = "blokeret – slukket" if blocked else "planen varmer ikke nu"
        a.update(on=bool((on and not blocked) or boost), step=i, changed=changed, down_since=down_since)
        if i is not None:
            a["rung"] = names[min(i, len(names) - 1)]  # trinnet huskes ved navn: stigen bygges om ved nat/dag og når føleren flytter
        if not a["on"]:
            a["soft_tested"] = a["not_enough"] = None  # ny start prøver fra midten igen
        if a["on"] and not boost and i is not None and margins and min(margins.values()) >= 0 and not pre and b and now - changed >= LEARN_HOLD:
            starts[b] = label(ladder[min(i, len(ladder) - 1)])
        # Det trin, der faktisk kører nu (matches på blæser og setpunkt), og forbruget pr. trin ud fra elmåleren
        act = None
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
        if act != (a.get("act") or [None])[0]:
            a["act"] = [act, now]
        e_eid = s.eid(CONF_ELECTRICITY)
        e_now = self._state_num(e_eid)
        unit = str((self.hass.states.get(e_eid).attributes if e_eid and self.hass.states.get(e_eid) else {}).get("unit_of_measurement") or "kWh")
        prev_e = a.get("e")
        df = s.eid(CONF_DEFROST)
        defrosting = bool(df and (x := self.hass.states.get(df)) and x.state == "on")
        if (act and prev_e and 600 <= now - prev_e[1] <= 1300 and prev_e[2] == act
                and now - a["act"][1] >= W_SETTLE + (now - prev_e[1]) and not defrosting
                and (p_w is not None or (e_now is not None and prev_e[0] is not None and e_now >= prev_e[0]))):
            # Effektmåleren (W, snit af kvarteret) er præcis; energimåleren er grov (fx 0,1 kWh) og bruges kun uden den
            if p_w is not None:
                kwh, w_meas = p_w * (now - prev_e[1]) / 3.6e6, p_w
            else:
                kwh = (e_now - prev_e[0]) / (1000.0 if unit.lower() == "wh" else 1.0)
                w_meas = kwh * 3600 / (now - prev_e[1]) * 1000
            if w_meas > 50:
                a["w"] = learn_w(learn_w(a.get("w", {}), act, w_meas), act + bkey, w_meas) if bkey else learn_w(a.get("w", {}), act, w_meas)  # type: ignore[arg-type]
            # Virkning: rummenes temperaturændring ud over afkøling og opdrift, pr. kWh el (kun når trinnet har kørt længe)
            tp = a.get("tp") or {}
            if (kwh > 0.02 and now - a["act"][1] >= EFF_HOLD + (now - prev_e[1]) and t_out is not None
                    and (len(prev_e) < 4 or prev_e[3] == vkey)):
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
                        for r_, gr in zip([r for r in meas if r.name in tp], gains):
                            re_[sl[0]] = eff_update(re_.get(sl[0], {}), r_.name, gr, kwh)
        a["e"] = [e_now, now, act, vkey] if (e_now is not None or p_w is not None) else None
        a["tp"] = {r.name: r.t_now for r in meas}
        w = a.get("w", {})
        cur = ladder[min(i, len(ladder) - 1)] if i is not None else None
        if shift:
            # Hold i rød: rummene er målt mod grænsen i røde timer, ikke mod gulvet
            reason = _dk_txt((reason or "").replace("under gulvet", f"under grænsen i røde timer (gulvet minus {shift:.1f} °C)"))
        if pre and margins and all(margins[r] + pre.get(r, 0.0) >= 0 for r in margins):
            # Rummene er over deres gulv, men under kravet før en blokering (gulv + forvarmning): sig det, som det er (0.44.0)
            reason = (reason or "").replace("rummene er under gulvet", "rummene mangler forvarmning før blokeringen").replace(
                "er under gulvet", "mangler forvarmning før blokeringen")
        a["view"] = {"klima": clim, "trin": i, "mål_trin": tgt, "el_mål_w": round(el_now * 1000) if el_now else None, "nat": night, "maks_blæser": cap,
                     "min_blæser": fmin if fmin in fans else None, "prioritet": prio,
                     "styrer": bool(self.air_setting(s, AIR_SWITCH)), "grund": _dk_txt(reason),
                     "kører_nu": act, "blokering": blk, "forvarmning": pre or None, "margen": margins or None,
                     "ude_bånd": b,
                     # føleren ved enheden, som trinenes temperaturer måles fra, og stigens grænser
                     "føler": ref_name if ref is not None else None, "føler_temp": None if ref is None else round(ref, 1),
                     "laveste_under_føleren": below if ref is not None else None, "top": top, "laveste": sp_low,
                     "top_entitet_valg": self.air_setting(s, AIR_SP_TOP),
                     # det trin, der senest viste sig ikke at være nok (prøves ikke igen med det samme)
                     "ikke_nok": find(a.get("not_enough")) if a.get("on") else None,
                     # kilde: »trin« (egne målinger), »delt« (samme temperatur med andre blæsere) eller »skøn« (mellem temperaturer)
                     # niveau: setpunktets afstand til føleren ved enheden (det, trinnet beder varmepumpen om)
                     "trin_liste": [{"trin": k, "blæser": x.preset or x.fan, "setpunkt": x.setpoint, "niveau": rungs[k][1],
                                     "w": wl[k][0], "w_kilde": wl[k][1],
                                     "grader_pr_kwh_el": None if el_[k][0] is None else round(el_[k][0], 3), "virkning_kilde": el_[k][1],
                                     "målinger": el_[k][2]} for k, x in enumerate(ladder)],
                     "rum_pr_blæser": self._room_fan_view(a.get("room_eff") or {}),
                     "ventilation": None if vent is None else ("til" if vent else "fra"),
                     "ventilation_entitet": s.conf.get(CONF_ASSIST), "ventilation_hastighed_entitet": s.conf.get(CONF_ASSIST_SPEED),
                     "ventilation_virkning_pct": self._vent_effect(a.get("eff", {})),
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
        # føleren ved enheden er varmere end det koldeste af dem (1 °C for at starte, 0,5 °C for at blive ved). Højeste
        # hastighed efter kildens nat/dag. Blokeret: slukket, undtagen »Jeg fryser«. Skifter højst hvert AIR_VENT_HOLD sek.
        if s.conf.get(CONF_ASSIST):
            out["vent"] = self._vent_decide(s, a, show, pre, blocked, boost, night, ref if ref is not None else _num(attrs.get("current_temperature")), now)
            a["view"]["ventilation_styring"] = out["vent"]
        presets = attrs.get("preset_modes") or []
        if boost:
            out.update(on=True, preset="powerful" if "powerful" in presets else out.get("preset"))
        a["view"]["jeg_fryser"] = boost
        return out

    @staticmethod
    def _room_fan_view(room_eff: dict[str, dict[str, list[float]]]) -> dict[str, dict[str, Any]] | None:
        """Rummenes varme pr. kWh el for hver blæser (°C pr. kWh el og antal kvarterer) – så det kan ses, om et fjernt rum
        får del i varmen ved lav blæser. Vises fra første måling; bruges ikke til styring endnu."""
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

    async def _flow_apply(self, s: SourceState, hours: list[dict[str, Any]], blocked: bool, pre_start: bool = False) -> None:
        """Skriv planens fremløbsmål til varmepumpen (P1: Varmemodel styrer kun fremløbet; tænd/sluk og termostater
        styres stadig andetsteds). Kun når varmepumpen står i varme-tilstand, aldrig i blokerede timer, kun ved en
        ændring på mindst 1 °C og højst FLOW_MAX_WRITES gange pr. døgn. Uden planlagt varme nu bruges næste planlagte
        fremløb, så en varmepumpe, der startes af anden styring, kører med planens lave fremløb."""
        if self._stopped:
            return
        eid = s.conf.get(CONF_FLOW_TARGET)
        st = self.hass.states.get(eid) if eid else None
        if st is None or st.state in ("unavailable", "unknown") or blocked:
            return
        dom = eid.split(".", 1)[0]
        if dom == "climate" and st.state != "heat" and not pre_start:
            return  # fremløbsmålet virker kun i varme-tilstand (auto følger varmepumpens egen kurve); før en start skrives det dog
        want = next((x["flow"] for x in hours if x.get("flow") is not None and not x.get("blocked")), None)
        cmd = self.commands.get(s.sid) or {}
        if cmd.get("flow") is not None:
            want = cmd["flow"]
        if want is None:
            return
        # Fremløbet efter start følger husets prioritet (flow_mode): økonomi og balance søger det laveste fremløb, der holder
        # rummene – så kompressoren ikke går til fuld effekt mod et koldt gulv (bedre COP, færre afrimninger i kulde);
        # komfort skriver planens fremløb direkte
        hs = self.air.setdefault(f"hydro:{s.sid}", {})
        if self.flow_mode(s) == "lavest" and (pre_start or st.state == "heat" or dom != "climate"):
            plan_now = want
            want = await self._low_flow(s, hs, hs.get("low_loft") or want, pre_start)
            goal = want
            if hs.get("low_raise") and plan_now is not None:
                goal = max(want, min(plan_now, hs.get("low_top") or hs.get("low_loft") or plan_now))  # planens forvarmning går forud
            # Opvarmningen: målet nås i den takt, prioriteten giver – fremløbet følger returen op (økonomi: varmepumpens rolige
            # område; balance: midt imellem; komfort: målet direkte). Dækker trinnets effekt ikke husets behov med god margen,
            # bestemmer rummene (søgningen) selv – så sulter et lavt trin aldrig huset
            lim = self._lift_cap(s, hs, goal)
            appr = hs.get("appr")
            if lim is not None and appr is not None:
                held = min(goal, lim) if appr.get("dækker") else max(want, min(goal, lim))
                if (b := self._neutral_floor(hs)) is not None:
                    held = max(held, min(b, goal))  # opvarmningens loft går aldrig under bunden (gulvenes neutrale retur)
                appr["aktiv"] = held < goal - 0.5
                goal = held
            elif appr is not None:
                appr["aktiv"] = False  # returen kendes ikke: intet loft denne gang
            want = goal
            # Opstartsløft og stopværn: varmepumpens egen termostat må ikke nå at stoppe kompressoren (start/stop slider).
            # Søgningens mål er stadig det laveste, der holder rummene; værnet løfter kun det, der skrives – aldrig over loftet
            if pre_start:
                g, why = start_flow(self._ret_start(s, hs), self._start_k(hs), SOFT_OVER_RETURN_K, SOFT_FLOOR), "opstart"
            else:
                g, why = self._guard_value(s, hs)
            hs["guard"] = None
            cap = max(hs.get("low_loft") or plan_now or want, want)
            if g is not None and min(g, cap) > want:
                want = min(g, cap)
                hs["guard"] = {"mål": want, "grund": why}
                if (why == "opstart" and appr is not None and appr.get("v") is not None
                        and time.time() - (_num(hs.get("start_t")) or 0) <= START_PHASE_S + 300):
                    # Startens løft tæller med i loftet, så målet ikke falder, når opstarten er slut. Løftet efter en
                    # afrimning tæller ikke – ellers ville loftet krybe en grad op for hver afrimning
                    appr["v"] = max(appr["v"], want)
            if appr is not None and appr.get("aktiv"):
                self._appr_later(s)  # returen stiger, mens gulvet varmes: følg den
        elif hs.get("low") is not None or hs.get("guard") or hs.get("appr"):
            # Planens fremløb gælder (komfort, eller ingen rum at søge efter): søgningens tilstand lægges væk, så et senere
            # skift tilbage begynder forfra ved returen
            if hs.get("low") is not None:
                hs["low_last"] = hs["low"]
            hs["low"], hs["guard"] = None, None
            hs.pop("appr", None)
        a = st.attributes
        lo, hi = _num(a.get("min_temp", a.get("min"))), _num(a.get("max_temp", a.get("max")))
        # Entitetens trin (fx hele grader – nogle varmepumper runder ellers et halvt fremløbsmål ned); uden trin: hele grader
        stp = _num(a.get("target_temp_step", a.get("step"))) or 1.0
        want = float(min(max(round(want / stp) * stp, lo if lo is not None else 20.0), hi if hi is not None else 45.0))
        cur = _num(a.get("temperature")) if dom == "climate" else _num(st.state)
        f = self.air.setdefault(f"flow:{s.sid}", {})
        day = dt_util.now().date().isoformat()
        if f.get("day") != day:
            f["day"], f["writes"] = day, 0
        if cur is not None and abs(cur - want) < 1.0:
            return
        if f["writes"] >= FLOW_MAX_WRITES:
            _LOGGER.warning("%s: over %s skrivninger af fremløbet i dag – Varmemodel holder pause", s.name, FLOW_MAX_WRITES)
            return
        try:
            if dom == "climate":
                await self.hass.services.async_call("climate", "set_temperature", {"entity_id": eid, "temperature": want}, blocking=True)
            else:
                await self.hass.services.async_call(dom, "set_value", {"entity_id": eid, "value": want}, blocking=True)
            f["writes"] += 1
            f["last"] = {"t": time.time(), "flow": want}
            f["hist"] = (f.get("hist") or [])[-39:] + [[round(time.time()), want]]  # målet på et givent tidspunkt (korte kørsler)
            self._notify()  # »seneste« på kontakten med det samme – ellers ser vagten et nyt mål mod en gammel skrivning
        except Exception:  # noqa: BLE001
            _LOGGER.exception("%s: kunne ikke skrive fremløbet", s.name)

    async def _control_hydro(self, s: SourceState, hours: list[dict[str, Any]], now: float, h0: int) -> None:
        """Anbefalet styring for en vandbåren kilde: planens ønske for timen nu omsat efter reglerne, der skåner varmepumpen
        (command.py), og skrevet til varmepumpen, når Varmemodel styrer den. ``hours`` er planens timer – en frisk plan eller
        den seneste gode, når planlægningen fejler."""
        sid = s.sid
        try:
            self._flow_own(s, now)  # perioderne med Varmemodels eget fremløb føres her, så et skift på kontakten ses inden for et kvarter
        except Exception:  # noqa: BLE001 – bogføring må aldrig stoppe styringen
            _LOGGER.debug("%s: perioderne med eget fremløb kunne ikke føres", s.name, exc_info=True)
        try:
            hs = self.air.setdefault(f"hydro:{sid}", {})
            self._neutral_sample(s, hs, now)
            self._loop_watch(s, hs, now)
            self._source_watch(s, now)
        except Exception:  # noqa: BLE001 – en vagt må aldrig stoppe styringen
            _LOGGER.debug("%s: vagten for gulvkreds og følere fejlede", s.name, exc_info=True)
        cur = next((x for x in hours if x.get("ts") == h0), None)
        season = self.heating_season()
        hold = season and self._red_hold(s, self._floor_rooms(s), self._blocked_now(cur, now) and not (self.plans.get(sid) or {}).get("boost"), now)
        # Uden for fyringssæsonen (eller »Drift« slukket/køling) varmes der ikke: som en blokering – sluk straks (0.47.0)
        blocked = self._hydro_blocked(s, cur, now) or not season
        cmd = step(Command.load(self.commands.get(sid)), now, dt_util.now().date().isoformat(),
                   bool(cur and cur["heat_kw"] > 0) or hold, (round(cur["flow"]) if cur and cur.get("flow") is not None else None), blocked)
        self.commands[sid] = {**cmd.dump(), "red_hold": hold}
        full = bool(s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{sid}.{HYDRO_SWITCH}"))
        if full:
            await self._hydro_apply(s, cmd.on, blocked, hours)
        if s.conf.get(CONF_FLOW_TARGET) and (full or self.settings.get(f"{sid}.{FLOW_SWITCH}")):
            await self._flow_apply(s, hours, blocked)

    def _onoff_states(self, s: SourceState) -> dict[str, bool]:
        """Tænd/sluk-entiteterne, der svarer lige nu (den primære først, så reserven): entitet → tændt."""
        out: dict[str, bool] = {}
        for eid in (s.conf.get(CONF_ONOFF_TARGET), s.conf.get(CONF_ONOFF_FALLBACK)):
            st = self.hass.states.get(eid) if eid else None
            if st is not None and st.state not in ("unavailable", "unknown"):
                out[eid] = st.state != "off"
        return out

    def _wrong_mode(self, eid: str) -> bool:
        """Tændt, men ikke i varme-tilstand (fx »auto« efter en reserve-styring eller betjening på varmepumpen): fremløbsmålet
        gælder kun i varme-tilstand, så den skal tilbage dertil. Kun for entiteter, der har tilstanden »heat«."""
        st = self.hass.states.get(eid)
        return bool(st and st.state not in ("heat", "off", "unavailable", "unknown") and "heat" in (st.attributes.get("hvac_modes") or []))

    def _hydro_later(self, s: SourceState, delay: float) -> None:
        """Styr kilden igen om lidt efter den gældende kommando: tjek, at en tænd/sluk slog igennem, eller prøv igen, når
        ingen tænd/sluk-entitet svarede under en blokering. Højst ét ventende tjek pr. kilde."""
        sid = s.sid
        if self._stopped or self._hydro_pending.get(sid):
            return

        async def _again(_now: Any) -> None:
            self._hydro_pending.pop(sid, None)
            if self._stopped or not self.settings.get(f"{sid}.{HYDRO_SWITCH}"):
                return
            try:
                async with self._replan_lock:
                    now = time.time()
                    hours = (self.plans.get(sid) or {}).get("hours") or []
                    cur = next((x for x in hours if x.get("ts") == int(now // 3600 * 3600)), None)
                    blocked = self._hydro_blocked(s, cur, now)
                    await self._hydro_apply(s, bool((self.commands.get(sid) or {}).get("on")), blocked, hours, recheck=True)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("%s: tjek af tænd/sluk fejlede", s.name, exc_info=True)

        self._hydro_pending[sid] = async_call_later(self.hass, delay, _again)

    async def _hydro_apply(self, s: SourceState, want_on: bool, blocked: bool, hours: list[dict[str, Any]],
                           recheck: bool = False) -> None:
        """Tænd (varme) og sluk den vandbårne varmepumpe efter den anbefalede styring (mindst 60 min. tændt, 30 min. slukket,
        højst én ændring pr. 15 min. – reglerne i command.py). Blokeret: sluk straks. Højst HYDRO_MAX_FLIPS skift pr. døgn.

        Er der to tænd/sluk-entiteter (fx lokal Modbus og producentens sky), skrives der til den første, der svarer. Efter
        ONOFF_VERIFY_S tjekkes det (``recheck``), at varmepumpen står som ønsket; viser en af dem det modsatte, får den
        kommandoen direkte – så en sky, der er nede, ikke kan holde varmen kørende under en blokering."""
        if self._stopped:
            return
        states = self._onoff_states(s)
        h = self.air.setdefault(f"hydro:{s.sid}", {})
        if not states:
            # Ingen tænd/sluk-entitet svarer. Under en blokering skal varmepumpen stoppes, så snart en af dem svarer igen
            # – ikke først ved næste planlægning
            if blocked:
                self._hydro_later(s, ONOFF_RETRY_S)
            return
        day = dt_util.now().date().isoformat()
        if h.get("day") != day:
            h["day"], h["flips"] = day, 0
        if blocked:
            want_on = False
        wrong = [e for e, on in states.items() if on != want_on or (want_on and self._wrong_mode(e))]
        if not wrong:
            if recheck:
                h["recheck_n"] = 0
                self._drift_clear(f"onoff:{s.sid}")
            return
        eid, is_on = next(iter(states.items()))  # den primære, hvis den svarer – ellers reserven
        if recheck or is_on == want_on:
            # Kommandoen er givet, men en af entiteterne viser stadig det modsatte (fx nåede skyen ikke varmepumpen):
            # skriv direkte til den. Det er ikke et nyt skift – ingen ny start og intet nyt skift i dagens tælling.
            for e in wrong:
                try:
                    await self.hass.services.async_call("climate", "set_hvac_mode",
                                                        {"entity_id": e, "hvac_mode": "heat" if want_on else "off"}, blocking=True)
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("%s: kunne ikke skrive til %s", s.name, e, exc_info=True)
            txt = "tændt" if want_on else "slukket"
            _LOGGER.warning("%s: %s stod ikke som ønsket (%s) – skrevet direkte", s.name, ", ".join(wrong), txt)
            h["fallback"] = {"t": round(time.time()), "entiteter": wrong, "on": want_on}
            if recheck:
                h["recheck_n"] = (h.get("recheck_n") or 0) + 1
                if h["recheck_n"] >= 3:
                    self._drift_msg(f"onoff:{s.sid}", "Varme: varmepumpen følger ikke tænd/sluk",
                                    f"{s.name} står ikke {txt} efter {h['recheck_n']} forsøg.",
                                    f"{s.name} skulle være {txt}, men {', '.join(wrong)} viser det modsatte efter "
                                    f"{h['recheck_n']} forsøg. Tjek varmepumpen og forbindelsen til den.")
                    return
            self._hydro_later(s, ONOFF_VERIFY_S)
            return
        if h["flips"] >= HYDRO_MAX_FLIPS and not want_on and not blocked:
            # Loftet skåner kompressoren mod mange korte kørsler: efter loftet slukker Varmemodel kun ved blokering – men
            # tænder stadig, så huset aldrig står uden varme resten af døgnet (kodegennemgang 23/11)
            _LOGGER.warning("%s: over %s tænd/sluk i dag – Varmemodel slukker kun ved blokering resten af døgnet", s.name,
                            HYDRO_MAX_FLIPS)
            return
        if want_on:
            # Ny start: søger kilden det laveste fremløb, skrives det lave mål FØR tænding, så varmepumpen ikke de første
            # minutter går mod et gammelt mål
            h.update(start_t=time.time(), low=None, low_t=None, start_short=0, start_ok=False)
            if self.flow_mode(s) == "lavest" and s.conf.get(CONF_FLOW_TARGET):
                try:
                    await self._flow_apply(s, hours, False, pre_start=True)
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Kunne ikke skrive fremløbet før tænding", exc_info=True)
        try:
            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat" if want_on else "off"},
                                                blocking=True)
            h["flips"] += 1
            h["last"] = {"t": time.time(), "on": want_on}
            h["recheck_n"] = 0
            if blocked:
                # Blokering: sluk ad alle veje med det samme. Reserven (fx producentens sky) viser først skiftet efter flere
                # minutter, og tjekket om ONOFF_VERIFY_S ville skrive til den alligevel – så sent, at et sikkerhedsnet udefra
                # (»ingen varme under en blokering i 5 min.«) kan nå at se den som tændt, når den primære svarer langsomt
                for e in wrong:
                    if e != eid:
                        try:
                            await self.hass.services.async_call("climate", "set_hvac_mode", {"entity_id": e, "hvac_mode": "off"},
                                                                blocking=True)
                        except Exception:  # noqa: BLE001
                            _LOGGER.warning("%s: kunne ikke slukke via %s", s.name, e, exc_info=True)
            self._hydro_later(s, ONOFF_VERIFY_S)
            self._notify()
            if not want_on:
                if h.get("low") is not None:
                    h["low_last"] = h["low"]  # næste plan og start regner med det sidste fungerende mål
                h["start_t"], h["low"] = None, None
                h.pop("appr", None)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("%s: kunne ikke %s varmepumpen", s.name, "tænde" if want_on else "slukke")
            if want_on:
                h["start_t"] = None
            return
        if want_on and s.conf.get(CONF_FLOW_TARGET):
            # Varmepumpen går i varme-tilstand om lidt: skriv planens fremløb, så den ikke kører på et gammelt mål
            async def _later(_now: Any) -> None:
                await self._flow_apply(s, hours, False)
            async_call_later(self.hass, 120, _later)

    def _low_rooms_sync(self, s: SourceState) -> list[dict[str, Any]]:
        """Kildens rum i planen: margen over gulvet nu og målt tendens (°C/t) de seneste 2 timer."""
        rooms = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s or not r["in_plan"]:
                continue
            t_min = self.room_floor(r)
            t = self._state_num(r["key"])
            if t_min is None or t is None:
                continue
            rooms.append({"navn": r["name"] or r["key"], "e": r["key"], "t": t, "gulv": t_min, "margen": round(t - t_min, 2)})
        if not rooms:
            return rooms
        end = dt_util.utcnow()
        start = end - timedelta(hours=2)
        res = history.get_significant_states(self.hass, start, end, [x["e"] for x in rooms], include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        for x in rooms:
            pts = [(max(z.last_updated, start).timestamp(), v) for z in res.get(x["e"], []) if (v := _num(z.state)) is not None]
            if len(pts) >= 2 and pts[-1][0] - pts[0][0] >= 3600:
                # Mindste kvadraters hældning (følerens 0,1-trin udjævnes), inkl. værdien nu
                pts.append((end.timestamp(), x["t"]))
                n = len(pts)
                mt = sum(p[0] for p in pts) / n
                mv = sum(p[1] for p in pts) / n
                den = sum((p[0] - mt) ** 2 for p in pts)
                x["tendens"] = round(sum((p[0] - mt) * (p[1] - mv) for p in pts) / den * 3600, 3) if den > 0 else 0.0
            else:
                x["tendens"] = 0.0
            x["om_3t"] = round(x["margen"] + 3 * x["tendens"], 2)
        return rooms

    def _neutral_sample(self, s: SourceState, hs: dict[str, Any], now: float) -> None:
        """Gulvenes neutrale retur: fordelerens retur, når gulvkredsen har cirkuleret mindst NEUTRAL_SETTLE_S uden at få varme
        (kompressoren står, eller den laver varmt vand) og ind og retur ligger inden for NEUTRAL_BAND_K – så hverken giver eller
        tager vandet varme. Under stabil drift noteres også, hvornår gulvkredsen ikke får varmen: ind − retur under NODELTA_K
        (``nodelta_since``), eller gulvkredsens pumpe står (``pumpoff_since``)."""
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        dhw = self.hass.states.get(s.eid(CONF_DHW) or "")
        dfs = self.hass.states.get(s.eid(CONF_DEFROST) or "")
        comp_on = comp is not None and comp.state == "on"
        dhw_on = dhw is not None and dhw.state == "on"
        df_on = dfs is not None and dfs.state == "on"
        steady = comp_on and not dhw_on and not df_on and now - comp.last_changed.timestamp() >= START_PHASE_S
        pump_t = 0.0
        p_on, p_since = self.loop_pump(s)
        if p_on is not None:
            if p_on is False and steady:
                # Varmepumpen kører stabilt, men gulvkredsens pumpe står: varmen når ikke ud i gulvene
                hs.setdefault("pumpoff_since", now)
            else:
                hs.pop("pumpoff_since", None)
            if not p_on:
                for k in ("nodelta_since", "nodelta_raised", "loop_live"):
                    hs.pop(k, None)
                return
            pump_t = p_since or 0.0
        sup, ret = self._loop_num(s.eid(CONF_LOOP_SUPPLY)), self._loop_num(s.eid(CONF_LOOP_RETURN))
        if sup is None or ret is None:
            for k in ("nodelta_since", "nodelta_raised", "loop_live"):
                hs.pop(k, None)
            return
        hs["loop"] = {"ind": round(sup, 2), "retur": round(ret, 2), "t": round(now)}
        if dhw_on:
            free_t: float | None = dhw.last_changed.timestamp()
        elif comp is not None and comp.state == "off":
            free_t = comp.last_changed.timestamp()
        else:
            free_t = None
        if free_t is not None and not df_on and now - max(free_t, pump_t) >= NEUTRAL_SETTLE_S and abs(sup - ret) <= NEUTRAL_BAND_K:
            hs["neutral"] = {"v": round(ret, 1), "t": round(now), "via": "varmt vand" if dhw_on else "off", "ind": round(sup, 1)}
            lg = hs.setdefault("neutral_log", [])
            if not lg or now - lg[-1][0] >= 900:
                lg.append([round(now), round(ret, 1)])
                hs["neutral_log"] = lg[-96:]
        if steady:
            # Under stabil drift: fordelerens retur lige nu – bunden følger gulvene op, mens de varmes
            hs["loop_live"] = {"retur": round(ret, 2), "t": round(now)}
        else:
            hs.pop("loop_live", None)
        if steady and sup - ret < NODELTA_K:
            hs.setdefault("nodelta_since", now)
            hs["nodelta_k"] = round(sup - ret, 2)
        else:
            hs.pop("nodelta_since", None)
            hs.pop("nodelta_raised", None)

    def _loop_watch(self, s: SourceState, hs: dict[str, Any], now: float) -> None:
        """Gulvkredsen får ikke varmen, mens varmepumpen kører stabilt: én besked, når det har varet LOOP_ALERT_S. Et højere
        fremløb hjælper ikke, når vandet ikke kommer rundt – det er pumpen, en ventil eller termostaterne, der skal ses på."""
        key = f"loop:{s.sid}"
        nd, po = _num(hs.get("nodelta_since")), _num(hs.get("pumpoff_since"))
        if nd is None and po is None:
            self._drift_clear(key)
            return
        if po is not None and now - po >= LOOP_ALERT_S:
            mins = round((now - po) / 60)
            self._drift_msg(key, "Varme: gulvkredsen får ingen varme",
                            f"{s.name} har kørt i {mins} min., men gulvkredsens pumpe står.",
                            f"{s.name}: kompressoren har kørt i {mins} min., men gulvkredsens pumpe kører ikke – varmen når ikke ud i "
                            "gulvene. Tjek, at mindst én kreds er åben (termostaterne), og at cirkulationspumpen kører.")
        elif nd is not None and now - nd >= LOOP_ALERT_S:
            mins = round((now - nd) / 60)
            up = _num(hs.get("nodelta_raised")) or 0
            did = (f" Varmemodel har hævet fremløbet {_k_txt(up)} °C uden virkning og hæver ikke mere af den grund." if up
                   else "")
            self._drift_msg(key, "Varme: gulvkredsen får ingen varme",
                            f"{s.name} kører, men gulvkredsens fremløb er kun {_k_txt(hs.get('nodelta_k') or 0)} °C over returen.",
                            f"{s.name}: i {mins} min. har gulvkredsens fremløb kun ligget {_k_txt(hs.get('nodelta_k') or 0)} °C over "
                            f"returen, selv om kompressoren kører – gulvene får næsten ingen varme.{did} Tjek cirkulationspumpen "
                            "og ventilerne ved fordeleren.")

    def _source_watch(self, s: SourceState, now: float) -> None:
        """Varmekildens følere svarer ikke (fx forbindelsen til varmepumpen): én besked, når det har varet SOURCE_MISSING_S.
        Det er de entiteter, Varmemodel læser og skriver, mens den styrer – energimålerne bruges kun til læringen."""
        key = f"sensors:{s.sid}"
        if now - self._started < STARTUP_GRACE_S:
            return
        keys = (CONF_FLOW, CONF_RETURN, CONF_COMPRESSOR, CONF_DEFROST, CONF_DHW, CONF_DHW_TEMP, CONF_FLOW_TARGET, CONF_ONOFF_TARGET)
        gone: dict[str, float] = {}
        for eid in dict.fromkeys(e for k in keys if (e := s.eid(k))):
            st = self.hass.states.get(eid)
            if st is None:
                gone[eid] = self._started
            elif st.state in ("unavailable", "unknown"):
                gone[eid] = st.last_changed.timestamp()
        late = {e: t for e, t in gone.items() if now - t >= SOURCE_MISSING_S}
        if not late:
            if not gone:
                self._drift_clear(key)  # først når alle svarer igen: et enkelt blink sender ikke en ny besked
            return
        since = min(late.values())
        names = [(st.name if (st := self.hass.states.get(e)) is not None else e) for e in late]
        self._drift_msg(key, "Varme: varmepumpens følere svarer ikke",
                        f"{s.name}: {len(late)} {'føler' if len(late) == 1 else 'følere'} har ikke svaret siden kl. {_clock_hm(since)}.",
                        f"{s.name}: {', '.join(names)} har ikke svaret siden kl. {_clock_hm(since)}. Varmemodel kan ikke se "
                        "varmepumpens drift og kan ikke styre fremløbet præcist; varmepumpen kører videre på sit seneste mål. Tjek "
                        "forbindelsen til varmepumpen (fx gatewayen eller integrationen, følerne kommer fra).")

    @staticmethod
    def _neutral(hs: dict[str, Any], now: float | None = None) -> float | None:
        """Den seneste gode måling af gulvenes neutrale retur (højst NEUTRAL_MAX_AGE gammel)."""
        n = hs.get("neutral") or {}
        if n.get("v") is None or (now or time.time()) - (_num(n.get("t")) or 0) > NEUTRAL_MAX_AGE:
            return None
        return float(n["v"])

    def _neutral_floor(self, hs: dict[str, Any], now: float | None = None) -> float | None:
        """Søgningens bund: gulvenes neutrale retur + løftet (SOFT_OVER_RETURN_K) – under det køler vandet gulvene. Under
        stabil drift desuden mindst fordelerens retur lige nu + LIVE_RETURN_K: bunden følger gulvene op, mens de varmes, og
        ned igen ved næste måling af den neutrale retur."""
        now = now or time.time()
        vals = []
        if (n := self._neutral(hs, now)) is not None:
            vals.append(n + SOFT_OVER_RETURN_K)
        live = hs.get("loop_live") or {}
        if live.get("retur") is not None and now - (_num(live.get("t")) or 0) <= 1800:
            vals.append(float(live["retur"]) + LIVE_RETURN_K)
        return float(round(max(vals))) if vals else None

    def _floor_source(self, hs: dict[str, Any]) -> str | None:
        """Hvad bunden kommer fra lige nu (til visning)."""
        n, live = self._neutral(hs), hs.get("loop_live") or {}
        a = n + SOFT_OVER_RETURN_K if n is not None else None
        b = float(live["retur"]) + LIVE_RETURN_K if live.get("retur") is not None and time.time() - (_num(live.get("t")) or 0) <= 1800 else None
        if a is None and b is None:
            return None
        return "fordelerens retur nu + 1 °C" if b is not None and (a is None or b > a) else "neutral retur + 3 °C"

    def _ret_start(self, s: SourceState, hs: dict[str, Any]) -> float | None:
        """Returen, en start regnes fra: varmepumpens retur – men aldrig under gulvenes neutrale retur. Efter stilstand har
        vandet i udedelen og rørene udenfor kølet sig, så varmepumpens egen føler viser langt under det, gulvene giver."""
        r, n = self._state_num(s.eid(CONF_RETURN)), self._neutral(hs)
        if r is None:
            return n
        return max(r, n) if n is not None else r

    def _low_cap(self, s: SourceState, hs: dict[str, Any], t_out: float | None) -> float | None:
        """Fremløbet, planen skal regne med under »søg laveste«: målet nu; ellers lært laveste for udetemperaturen, det sidste
        mål eller retur + SOFT_OVER_RETURN_K (det, næste start begynder ved)."""
        b = self._neutral_floor(hs)
        lift = (lambda v: max(v, b) if b is not None else v)  # noqa: E731 – aldrig under gulvenes neutrale retur + løftet
        if hs.get("low") is not None:
            return float(hs["low"])
        if (lr := (hs.get("low_learned") or {}).get(band(t_out) or "?")) is not None:
            return lift(float(lr))
        if hs.get("low_last") is not None:
            return lift(float(hs["low_last"]))
        v = start_flow(self._ret_start(s, hs), SOFT_OVER_RETURN_K, SOFT_OVER_RETURN_K, SOFT_FLOOR)
        return lift(v) if v is not None else b

    def _energy_kwh(self, eid: str | None) -> float | None:
        """Energimålerens stand i kWh (Wh og MWh regnes om)."""
        st = self.hass.states.get(eid) if eid else None
        v = _num(st.state) if st else None
        if st is None or v is None:
            return None
        unit = str(st.attributes.get("unit_of_measurement") or "kWh").lower()
        return v / 1000 if unit == "wh" else v * 1000 if unit == "mwh" else v

    def _lift_levels(self, s: SourceState) -> dict[str, Any] | None:
        """Prioritetens løft under opvarmning (``calibration.lift_levels``) ud fra husets lærte tabel løft → effekt; None,
        før tabellen er lært."""
        table = ((self.air.get(f"hydro:{s.sid}") or {}).get("lift") or {}).get("tabel") or []
        a = s.accepted
        return lift_levels(table, _num((a.get("min_power") or {}).get("value")), _num((a.get("max_power") or {}).get("value")))

    def _lift_cap(self, s: SourceState, hs: dict[str, Any], goal: float) -> float | None:
        """Opvarmningens loft over det skrevne fremløb: returen + prioritetens løft – aldrig lavere end det loft, der allerede
        er nået (returen dykker under en afrimning). None = intet loft: komfort, »jeg fryser«, eller løftet er ikke lært.

        Tilstanden står i ``hs["appr"]``: ``v`` (loftet), ``løft``/``kw`` (trinnets), ``trim`` (ekstra grader, fordi den målte
        effekt lå under varmepumpens laveste stabile – pumpen kan køre langsomt, så samme løft giver mindre), ``dækker``
        (trinnets effekt dækker husets behov nu med ``APPR_NEED`` i margen – ellers bestemmer rummene) og ``aktiv``."""
        prio = self.priority()
        lv = (self._lift_levels(s) or {}).get(prio) if prio != "comfort" else None
        boost = self.hass.states.get(self._id(CONF_BOOST_ENTITY) or "")
        if lv is None or (boost is not None and boost.state == "on"):
            hs.pop("appr", None)
            return None
        now = time.time()
        a = hs.get("appr") or {}
        if a.get("start_t") != hs.get("start_t"):
            a = {"start_t": hs.get("start_t"), "trim": 0}  # ny start: forfra
        a.setdefault("trim", 0)
        ret = self._state_num(s.eid(CONF_RETURN))
        comp = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
        dhw = self.hass.states.get(s.eid(CONF_DHW) or "")
        dfs = self.hass.states.get(s.eid(CONF_DEFROST) or "")
        # under og lige efter varmt vand og afrimning siger returen intet om gulvet
        busy = ((dhw is not None and dhw.state == "on") or now - (_num(hs.get("dhw_off_t")) or 0) < DHW_AFTER_S
                or (dfs is not None and dfs.state == "on") or now - (_num(hs.get("df_off_t")) or 0) < DHW_AFTER_S)
        running = comp.state == "on" if comp is not None else True  # uden kompressorføler: regn med drift, mens der styres
        smp = a.setdefault("q", [])
        q = self._energy_kwh(s.eid(CONF_HEAT))
        p_min = _num((s.accepted.get("min_power") or {}).get("value"))
        if running and not busy and q is not None:
            old = next((x for x in reversed(smp) if now - x[0] >= APPR_TRIM_S), None)
            smp.append([round(now), q])
            del smp[:-8]
            if old is not None and q >= old[1]:
                kw = (q - old[1]) / ((now - old[0]) / 3600)
                a["kw_målt"] = round(kw, 2)
                if (p_min and kw < p_min and a.get("aktiv") and a["trim"] < APPR_TRIM_MAX
                        and now - (_num(a.get("trim_t")) or 0) >= APPR_TRIM_S):
                    a["trim"] += 1
                    a["trim_t"] = round(now)
                    smp.clear()
        else:
            smp.clear()  # afrimning, varmt vand eller stop: målingen begynder forfra
            a.pop("kw_målt", None)
        v = _num(a.get("v"))
        if not running:
            # Før starten viser varmepumpens føler vandet, der har stået koldt i udedelen: regn fra gulvenes neutrale retur
            ret = self._ret_start(s, hs)
        if ret is not None and not busy and (running or v is None):
            cand = ret + lv["løft"] + a["trim"]
            v = cand if v is None else max(v, cand)
        need = _num(hs.get("need_kw"))
        a.update(v=None if v is None else round(v, 1), løft=lv["løft"], kw=lv["kw"], trin=prio, mål=goal, retur=ret, t=round(now),
                 dækker=need is None or lv["kw"] >= need * APPR_NEED)
        hs["appr"] = a
        return v

    def _appr_later(self, s: SourceState) -> None:
        """Under opvarmningen følger fremløbet returen: skriv det igen om lidt (højst ét ventende kald pr. kilde)."""
        key = f"appr:{s.sid}"
        if self._stopped or self._hydro_pending.get(key):
            return

        async def _again(_now: Any) -> None:
            self._hydro_pending.pop(key, None)
            await self._flow_refresh(s.sid)

        self._hydro_pending[key] = async_call_later(self.hass, APPR_EVAL_S, _again)

    def _target_at(self, s: SourceState, t: float) -> float | None:
        """Fremløbsmålet, der stod i varmepumpen på tidspunktet t (Varmemodels egne skrivninger; ellers målet nu)."""
        before = [v for ts, v in (self.air.get(f"flow:{s.sid}") or {}).get("hist") or [] if ts <= t]
        return float(before[-1]) if before else self._target_now(s)

    @staticmethod
    def _start_k(hs: dict[str, Any]) -> float:
        """Startløftet over returen: det lærte (korte kørsler i opstarten), aldrig under standarden."""
        return max(_num(hs.get("start_k")) or SOFT_OVER_RETURN_K, SOFT_OVER_RETURN_K)

    def _target_now(self, s: SourceState) -> float | None:
        """Fremløbsmålet, der står i varmepumpen nu (climate: attributten temperature; number: tilstanden)."""
        st = self.hass.states.get(s.conf.get(CONF_FLOW_TARGET) or "")
        if st is None:
            return None
        return _num(st.attributes.get("temperature")) if st.domain == "climate" else _num(st.state)

    def _comp_on_since_sync(self, s: SourceState) -> float | None:
        """Hvornår kompressoren sidst gik fra slukket til tændt (de seneste 8 timer); None, når den er slukket.
        Utilgængelig/ukendt (fx under en genstart) springes over, så en genstart ikke tæller som en ny start."""
        comp = s.eid(CONF_COMPRESSOR)
        if not comp:
            return None
        end = dt_util.utcnow()
        start = end - timedelta(hours=8)
        res = history.get_significant_states(self.hass, start, end, [comp], include_start_time_state=True,
                                             significant_changes_only=False, no_attributes=True)
        since, last = None, None
        for z in res.get(comp, []):
            if z.state in ("unavailable", "unknown"):
                continue
            if z.state == "on" and last != "on":
                since = max(z.last_changed, start).timestamp()
            last = z.state
        return since if last == "on" else None

    def _comp_stops_sync(self, s: SourceState, since: float) -> list[dict[str, Any]]:
        """Kompressorstop siden ``since`` uden varmt vand eller afrimning (se ``comp_stops``) – historikken hentes fra 30 min.
        før, så en afrimning eller kompressorstart lige før vinduet ses, og returen ved kompressorstart kan læses."""
        comp, dhw, df, ret = s.eid(CONF_COMPRESSOR), s.eid(CONF_DHW), s.eid(CONF_DEFROST), s.eid(CONF_RETURN)
        if not comp:
            return []
        ids = [e for e in (comp, dhw, df, ret) if e]
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(since - 1800), dt_util.utcnow(), ids,
                                             include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        rows = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ids}
        return comp_stops(rows, comp, dhw, df, since, ret)

    def _short_valid_sync(self, s: SourceState, t: float) -> bool | None:
        """Er kompressorstoppet på tidspunktet ``t`` (stadig) en kort kørsel efter den gældende klassifikation? None, når
        historikken ikke rækker så langt tilbage."""
        comp, dhw, df = s.eid(CONF_COMPRESSOR), s.eid(CONF_DHW), s.eid(CONF_DEFROST)
        if not comp:
            return None
        ids = [e for e in (comp, dhw, df) if e]
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(t - 1800), dt_util.utc_from_timestamp(t + 600),
                                             ids, include_start_time_state=True, significant_changes_only=False, no_attributes=True)
        rows = {e: [(z.last_updated.timestamp(), z.state) for z in res.get(e, [])] for e in ids}
        if not any(abs(x - t) < 2 and v == "off" for x, v in rows.get(comp) or []):
            return None  # stoppet findes ikke i historikken (ryddet): intet at dømme ud fra
        return any(abs(x["t"] - t) < 2 and x["run"] is not None and x["run"] <= START_PHASE_S
                   for x in comp_stops(rows, comp, dhw, df, t - 60))

    def _short_undo(self, s: SourceState, hs: dict[str, Any]) -> None:
        """Den senest lærte korte kørsel var ingen kort kørsel: startløftet tilbage til det, der gjaldt før den. Før 0.25.1
        blev løftet før ikke gemt – så læses det af søgningens log (løftet ved den seneste start); kan det ikke findes,
        beholdes løftet (det falder af sig selv for hver start, der kommer igennem opstarten)."""
        sl = hs.get("short_last") or {}
        k, n = _num(sl.get("løft_før")), int(sl.get("antal") or 1)
        if k is None and sl.get("t") is not None:
            # Løftet ved den seneste start: alle korte kørsler siden da regnes fra
            k = start_k_from_log(hs.get("low_log") or [], float(sl["t"]), bool(hs.get("start_ok")), SOFT_OVER_RETURN_K)
            n = int(hs.get("start_short") or 0)
        old = self._start_k(hs)
        hs["short_last"] = None
        hs["start_short"] = max(0, int(hs.get("start_short") or 0) - n)
        if k is not None:
            hs["start_k"] = round(min(max(k, SOFT_OVER_RETURN_K), START_K_MAX), 2)
        _LOGGER.info("%s: den senest lærte korte kørsel tæller ikke længere som kort kørsel – startløft %s → %s °C",
                     s.name, _k_txt(old), _k_txt(self._start_k(hs)))

    async def _low_flow(self, s: SourceState, hs: dict[str, Any], plan: float, pre_start: bool = False) -> float:
        """Søg laveste fremløb: start ved retur + 4 °C (mindst 20 °C) og ændr målet stille og roligt efter rummene –
        +2 K/30 min., når et rum er under gulvet og ikke på vej op; +1 K/t, når et rum er på vej under gulvet inden for
        3 timer; −1 K hver 2. time, når alle rum er mindst 0,5 °C over gulvet og stabile. Aldrig over planens fremløb."""
        now = time.time()
        self._neutral_sample(s, hs, now)
        t_out = self._state_num(self._id(CONF_OUTDOOR))
        bk = band(t_out) or "?"
        learned = (hs.get("low_learned") or {}).get(bk)
        k = self._start_k(hs)
        if hs.get("low") is None or pre_start:
            # Søgningen starter lavt (retur + 3 °C); opstartsløftet (det lærte) lægges kun på det, der skrives i opstarten
            ret = self._ret_start(s, hs)
            v = start_flow(ret, SOFT_OVER_RETURN_K, SOFT_OVER_RETURN_K, SOFT_FLOOR)
            if v is None:
                v = float(round(max(plan - 3 * SOFT_STEP_K, SOFT_FLOOR)))
            nr = self._neutral(hs)
            if (b := self._neutral_floor(hs)) is not None and v < b:
                v = b
            hs.update(low=v, low_t=now, low_hold_since=now, start_t=hs.get("start_t") or now, low_step=0.0,
                      low_status="start", low_why=f"start: retur + {SOFT_OVER_RETURN_K:.0f} °C"
                      + (f" (gulvenes neutrale retur {_k_txt(nr)} °C)" if nr is not None else "")
                      + (f" (opstartsløft retur + {_k_txt(k)} °C, lært af varmepumpens opstart)" if k > SOFT_OVER_RETURN_K else "")
                      + (f" (lært laveste ved {_band_txt(bk)} ude: {learned:.0f} °C – løftes 2 °C pr. kvarter derop)" if learned else ""))
            self._low_log(hs, now, hs["low"], plan, hs["low_why"])
            return min(plan, hs["low"])
        try:
            rooms = await get_instance(self.hass).async_add_executor_job(self._low_rooms_sync, s)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Søg laveste fremløb: rummene kunne ikke læses", exc_info=True)
            rooms = []
        hs["low_rooms"] = rooms
        since = now - (hs.get("low_t") or 0)
        low, step, why, status = hs["low"], 0.0, None, "holder"
        nodelta_step = False
        win0 = max(now - 1800, (hs.get("start_t") or now) + 300)
        try:
            stops = await get_instance(self.hass).async_add_executor_job(self._comp_stops_sync, s, win0)
            stops_ok = True
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Søg laveste fremløb: kompressorstop kunne ikke læses", exc_info=True)
            stops, stops_ok = [], False
        short = [x for x in stops if x["run"] is not None and x["run"] <= START_PHASE_S]
        # Stop efter længere drift (ikke opstart, ikke lige efter en afrimning) siden målet sidst blev ændret: målet er under
        # varmepumpens laveste ydelse – søgningen hæver (stopværnet skulle normalt forhindre dem). Et helt nyt stop dømmes
        # først, når varmt vand har haft tid til at melde tændt (skiftet til varmt vand er intet stop)
        long_ = [x for x in stops if not (x["run"] is not None and x["run"] <= START_PHASE_S) and x.get("df") != "efter"
                 and x["t"] >= (hs.get("low_t") or 0) and x["t"] <= now - DHW_SHIFT_S]
        hs["low_stops"] = len(long_)
        seen = _num(hs.get("short_seen")) or 0
        if stops_ok and hs.get("short_last") and seen >= win0 and not any(abs(x["t"] - seen) < 2 for x in short):
            # Den senest lærte korte kørsel er ingen kort kørsel alligevel (varmt vand meldte tændt lige efter stoppet):
            # løftet tilbage til det, der gjaldt før
            self._short_undo(s, hs)
            k = self._start_k(hs)
        new = [x for x in short if x["t"] > seen]
        if new:
            # Kort kørsel (stop i opstarten): opstarten skød fremløbet over målet + varmepumpens margen, før flowet var oppe –
            # lær løftet over returen ved den start (målet dengang − returen + 1 K). Opstartsløftet bruger det straks;
            # søgningens eget mål hæves ikke (det er opstarten, ikke rummene, der kræver mere)
            for x in new:
                x["mål"] = self._target_at(s, x["t"])
            k_before = k
            k = learn_start_k(k, new, SOFT_OVER_RETURN_K)
            last = max(new, key=lambda x: x["t"])
            hs.update(start_k=k, start_short=(hs.get("start_short") or 0) + len(new), short_seen=last["t"],
                      short_last={"t": round(last["t"]), "min": round(last["run"] / 60, 1), "mål": last.get("mål"),
                                  "retur": last.get("ret0"), "efter_afrimning": last.get("df") == "efter",
                                  "løft_før": k_before, "antal": len(new)})
        elif (k > SOFT_OVER_RETURN_K and not hs.get("start_ok") and not hs.get("start_short") and hs.get("start_t")
              and (cs := hs.get("comp_since")) and cs >= hs["start_t"] - 60 and now - cs >= START_PHASE_S):
            # Starten kom igennem opstarten ved det lærte løft: sænk det lidt, så det prøver lavere igen (fx efter en ændring
            # af varmepumpens flow) – en ny kort kørsel løfter det straks tilbage
            k = hs["start_k"] = round(max(SOFT_OVER_RETURN_K, k - START_K_DECAY), 2)
            hs["start_ok"] = True
        cold = [x for x in rooms if x["margen"] < 0 and x["tendens"] < 0.05]
        going = sorted((x for x in rooms if x["om_3t"] < LOW_RESERVE), key=lambda x: x["om_3t"])
        if long_ and low < plan:
            status = "hæver"
            if since >= LOW_URGENT_HOLD:
                step, why = 1.0, "kompressoren stoppede efter længere drift – målet var under varmepumpens laveste ydelse"
        elif learned and low < learned - 1 and hs.get("low_status") in ("start", "løfter") and not going and not cold:
            if since >= 900:
                step, why, status = 2.0, f"blød start mod lært laveste {learned:.0f} °C", "løfter"
            else:
                status = "løfter"
        elif cold:
            x = min(cold, key=lambda r: r["margen"])
            status = "hæver"
            if since >= LOW_URGENT_HOLD:
                step, why = 2.0, f"{x['navn']} er {abs(x['margen']):.1f} °C under gulvet og ikke på vej op"
        elif going:
            x = going[0]
            status = "hæver"
            if since >= LOW_UP_HOLD:
                step, why = 1.0, f"{x['navn']} er på vej under gulvet (om 3 t ca. {x['om_3t']:+.1f} °C)"
        elif ((nd := _num(hs.get("nodelta_since"))) is not None and now - nd >= NODELTA_S
              and (_num(hs.get("nodelta_raised")) or 0) < NODELTA_MAX_K):
            # Højst NODELTA_MAX_K i alt: hjælper et højere fremløb ikke, er det ikke fremløbet, der mangler (se _loop_watch)
            status = "hæver"
            if since >= LOW_URGENT_HOLD:
                step, why = 1.0, (f"gulvkredsen får næsten ingen varme (fordeler ind − retur {_k_txt(hs.get('nodelta_k') or 0)} °C i "
                                  f"{round((now - nd) / 60)} min.)")
                nodelta_step = True
        elif rooms and all(x["margen"] >= LOW_DOWN_MARGIN and x["tendens"] >= -0.02 for x in rooms):
            status = "sænker"
            if since >= LOW_DOWN_HOLD:
                step, why = -1.0, f"alle rum mindst {LOW_DOWN_MARGIN:.1f} °C over gulvet og stabile"
        bund = self._neutral_floor(hs)
        if bund is not None and low + step < bund - 0.05:
            # Under gulvenes neutrale retur + løftet køler vandet gulvene i stedet for at varme dem: målet løftes straks dertil
            step, status = bund - low, "hæver"
            why = f"under bunden {_k_txt(bund)} °C ({self._floor_source(hs)}) – lavere køler vandet gulvene"
        new = min(max(low + step, SOFT_FLOOR, bund if bund is not None else SOFT_FLOOR), plan)
        hs["low_step"] = 0.0
        if step and new != low:
            if step > 0 and new < low:
                # Loftet er kommet under målet (ny kalibrering eller andet vejr i timen): målet følger loftet ned, selv om
                # rummene beder om mere – loggen skal sige det, ikke ligne en hævning
                why = f"loftet er sænket til {_k_txt(plan)} °C – målet følger med ({why})"
            hs.update(low=new, low_t=now, low_why=why, low_hold_since=now, low_step=new - low)  # det nye mål skal holde 3 t, før det læres
            if nodelta_step and new > low:
                hs["nodelta_raised"] = (_num(hs.get("nodelta_raised")) or 0) + (new - low)
            self._low_log(hs, now, new, plan, why)
        hs["low_status"] = status
        try:
            self._who_tick(hs, now, status, rooms, cold, going, bool(long_), nodelta_step or (status == "hæver" and not cold and not going and not long_))
        except Exception:  # noqa: BLE001 – bogføring må aldrig stoppe styringen
            _LOGGER.debug("Hvem bestemmer fremløbet: kunne ikke føres", exc_info=True)
        if hs.get("low_raise") or hs.get("guard") or (hs.get("appr") or {}).get("aktiv"):
            # Det skrevne mål er ikke søgningens (planens forvarmning, et værn eller opvarmningens loft): så er det ikke
            # søgningens mål, der holder rummene, og det må ikke læres som laveste fungerende fremløb
            hs["low_hold_since"] = now
        # Lært: målet har holdt alle rum over gulvet i 3 timer uden at hæve – laveste fungerende fremløb i dette ude-bånd
        if rooms and all(x["margen"] >= 0 for x in rooms) and now - (hs.get("low_hold_since") or now) >= LOW_LEARN_HOLD:
            lr = hs.setdefault("low_learned", {})
            if lr.get(bk) is None or hs["low"] < lr[bk] or now - hs.get("low_learned_t", 0) > 6 * 3600:
                lr[bk] = hs["low"]
                hs["low_learned_t"] = now
        return min(plan, hs["low"])

    def _who_tick(self, hs: dict[str, Any], now: float, status: str, rooms: list[dict[str, Any]], cold: list[dict[str, Any]],
                  going: list[dict[str, Any]], stops: bool, loop: bool) -> None:
        """Hvem bestemmer fremløbet, og hvilken regel er i brug (0.47.0): minutterne siden sidst lægges til døgnets tal – det
        rum, der holder søgningen oppe (under gulvet, på vej under det, eller tættest på det, mens den holder), og reglen
        (værn, opstart, forvarmning, opvarmning, søgningens hæv/hold/sænk). Kun mens søgningen kører; højst 20 min. ad gangen."""
        last = _num(hs.get("who_t"))
        hs["who_t"] = round(now)
        if last is None or not 0 < now - last <= 1200:
            return
        mins = (now - last) / 60
        if (hs.get("guard") or {}).get("grund") == "opstart" or status == "start":
            who, rule = "opstart og bund", "opstartsløft"
        elif hs.get("guard"):
            who, rule = "opstart og bund", "stopværn"
        else:
            bind = (min(cold, key=lambda r: r["margen"]) if cold else going[0] if going else
                    min(rooms, key=lambda r: r["om_3t"]) if rooms else None)
            who = "ingen (sænker)" if status == "sænker" else (bind["navn"] if bind else "ukendt")
            if (hs.get("appr") or {}).get("aktiv"):
                rule = "opvarmning"
            elif hs.get("low_raise"):
                rule = "forvarmning"
            elif stops:
                rule = "stop efter drift"
            elif loop:
                rule = "gulvkreds uden varme"
            else:
                rule = {"hæver": "hæver", "loft": "ved loftet", "sænker": "sænker", "løfter": "lært laveste"}.get(status, "holder")
        day = dt_util.now().date().isoformat()
        w = hs.setdefault("who", {})
        d = w.setdefault(day, {"rum": {}, "regel": {}})
        d["rum"][who] = round(float(d["rum"].get(who) or 0.0) + mins, 1)
        d["regel"][rule] = round(float(d["regel"].get(rule) or 0.0) + mins, 1)
        for k in sorted(w)[:-14]:
            del w[k]

    def who_decides(self, s: SourceState) -> dict[str, Any] | None:
        """»Hvem bestemmer fremløbet« pr. døgn og for de seneste 7 døgn, i procent af søgningens driftstid (0.47.0)."""
        w = (self.air.get(f"hydro:{s.sid}") or {}).get("who") or {}
        if not w:
            return None
        def pct(d: dict[str, float]) -> dict[str, int]:
            tot = sum(d.values())
            return {k: round(100 * v / tot) for k, v in sorted(d.items(), key=lambda kv: -kv[1])} if tot > 0 else {}
        days = sorted(w)
        wk: dict[str, dict[str, float]] = {"rum": {}, "regel": {}}
        for dd in days[-7:]:
            for part in ("rum", "regel"):
                for k, v in (w[dd].get(part) or {}).items():
                    wk[part][k] = wk[part].get(k, 0.0) + v
        return {"døgn": [{"dag": dd, "timer": round(sum((w[dd].get("rum") or {}).values()) / 60, 1), "rum": pct(w[dd].get("rum") or {}),
                          "regel": pct(w[dd].get("regel") or {})} for dd in days],
                "uge": {"timer": round(sum(wk["rum"].values()) / 60, 1), "rum": pct(wk["rum"]), "regel": pct(wk["regel"])}}

    @staticmethod
    def _low_log(hs: dict[str, Any], t: float, v: float, plan: float, why: str | None) -> None:
        hs.setdefault("low_log", []).append([round(t), v, plan, why])
        hs["low_log"] = hs["low_log"][-96:]

    def flow_search(self, s: SourceState) -> dict[str, Any] | None:
        """Visning af »søg laveste fremløb«: mål nu, loft, status i klart sprog, rummet der bestemmer, lært og loggen."""
        hs = self.air.get(f"hydro:{s.sid}") or {}
        if self.flow_mode(s) != "lavest":
            return None
        now = time.time()
        # Rummenes margen fra målingen nu (0.47.0): søgningen læser rummene, når den regner, men teksten må ikke blive stående
        # med en gammel måling (29/11: »Stue er 0,2 °C under gulvet« i 3 timer, mens stuen målte 20,1–20,3 °C)
        rooms = []
        for x in hs.get("low_rooms") or []:
            r = next((r for r in self.rooms_cfg if r["key"] == x.get("e")), None)
            t, fl = self._state_num(x.get("e")), (self.room_floor(r) if r else None)
            if t is not None and fl is not None:
                m = round(t - fl, 2)
                x = {**x, "t": t, "gulv": fl, "margen": m, "om_3t": round(m + 3 * float(x.get("tendens") or 0.0), 2)}
            rooms.append(x)
        cold = [x for x in rooms if x["margen"] < 0 and x["tendens"] < 0.05]
        status = hs.get("low_status") or "start"
        holds = {"hæver": LOW_URGENT_HOLD if (cold or hs.get("low_stops")) else LOW_UP_HOLD, "sænker": LOW_DOWN_HOLD, "løfter": 900}
        nxt = (hs.get("low_t") or 0) + holds.get(status, 0)
        nxt_txt = dt_util.as_local(dt_util.utc_from_timestamp(nxt)).strftime("%H:%M") if status in holds and nxt > now else None
        bind = min(rooms, key=lambda x: x["om_3t"]) if rooms else None
        sts = self._onoff_states(s)
        off = bool(sts) and not next(iter(sts.values()))
        low = hs.get("low")
        loft = _num(hs.get("low_loft"))
        if status == "hæver" and low is not None and loft is not None and low >= loft - 0.05:
            # Rummene beder om mere, men målet står ved loftet: der kommer ingen hævning – sig det, som det er
            status, nxt_txt = "loft", None
        cap = low if low is not None else self._low_cap(s, hs, self._state_num(self._id(CONF_OUTDOOR)))
        # Næste planlagte start (første varmetime, der ikke er blokeret)
        start_at = None
        if off:
            for x in (self.plans.get(s.sid) or {}).get("hours") or []:
                if x.get("heat_kw") and not x.get("blocked") and x.get("ts", 0) + 3600 > now:
                    # Rød med kvarterer: er planens starttime rød i de første kvarterer (fx 10:00–10:15), starter den først bagefter
                    start_at = after_red(max(x["ts"], now), self.red_spans)
                    break
        f = lambda v: f"{v:.0f}" if v is not None else "–"  # noqa: E731
        k = float(hs.get("low_raise") or 0.0)
        sk = self._start_k(hs)
        sk_txt = f"; opstarten løftes til retur + {_k_txt(sk)} °C, lært af varmepumpens opstart" if sk > SOFT_OVER_RETURN_K else ""
        base = low if low is not None else cap or 0
        eff = min(base + k, hs.get("low_top") or hs.get("low_loft") or 99) if k else None
        # Forvarmningen, som den faktisk står: loftet kan klippe den – fx når søgningen selv har hævet sit mål, siden planen
        # regnede (planen regner igen ved næste kvarter)
        k = max(0.0, float(round(eff - base))) if eff is not None else 0.0
        eff = eff if k else None
        # Opvarmningen: loftet (retur + prioritetens løft) holder det skrevne mål under planens/søgningens, til gulvet er med
        ap = hs.get("appr") if not off else None
        ap_on = bool(ap and ap.get("aktiv") and ap.get("v") is not None)
        goal_full = eff if eff is not None else base
        if ap_on:
            eff = min(float(goal_full), float(ap["v"]))
        g = hs.get("guard") if not off else None
        if g and g.get("mål") is not None:
            eff = max(eff or 0, g["mål"])
        if off:
            when = dt_util.as_local(dt_util.utc_from_timestamp(start_at)).strftime("%H:%M") if start_at else None
            text = (f"{s.name}: off. Næste start {'kl. ' + when if when else 'når planen varmer'} ved ca. {f(cap)} °C"
                    f" (retur + {SOFT_OVER_RETURN_K:.0f} °C eller det sidst fundne mål{sk_txt}).")
        elif status == "start":
            text = f"Starter ved {f(low)} °C (retur + {SOFT_OVER_RETURN_K:.0f} °C{sk_txt}) – rummene vurderes ved næste planlægning."
        elif status == "løfter":
            text = f"Løfter blødt mod det lærte laveste fremløb (+2 °C pr. kvarter). Nu {f(low)} °C."
        elif status == "loft":
            x = min(cold, key=lambda r: r["margen"]) if cold else bind
            why = (f"{x['navn']} er {abs(x['margen']):.1f} °C under gulvet og ikke på vej op ({x['tendens']:+.2f} °C/t)" if cold
                   else f"{x['navn']} er på vej under gulvet (om 3 t ca. {x['om_3t']:+.1f} °C)" if x else "rummene beder om mere")
            # Hvorfor søgningen ikke går over loftet, står i kortets »Sådan virker det« – her kun status
            text = f"Holder loftet {f(min(low, loft))} °C – {why}."
        elif status == "hæver" and hs.get("low_stops") and hs.get("low_step"):
            text = f"Hævet til {f(low)} °C – {hs.get('low_why') or 'kompressoren stoppede'}."
        elif status == "hæver" and hs.get("low_stops"):
            text = (f"Hæver til {f((low or 0) + 1)} °C{' kl. ' + nxt_txt if nxt_txt else ''} – kompressoren stoppede efter længere drift: "
                    f"målet var under varmepumpens laveste ydelse.")
        elif status == "hæver" and cold:
            x = min(cold, key=lambda r: r["margen"])
            text = (f"Hæver til {f((low or 0) + 2)} °C{' kl. ' + nxt_txt if nxt_txt else ''} – {x['navn']} er {abs(x['margen']):.1f} °C "
                    f"under gulvet og ikke på vej op ({x['tendens']:+.2f} °C/t).")
        elif status == "hæver" and bind:
            text = (f"Hæver til {f((low or 0) + 1)} °C{' kl. ' + nxt_txt if nxt_txt else ''}, hvis det fortsætter – {bind['navn']} er på vej "
                    f"under gulvet (om 3 t ca. {bind['om_3t']:+.1f} °C).")
        elif status == "sænker":
            text = f"Sænker til {f((low or 0) - 1)} °C{' kl. ' + nxt_txt if nxt_txt else ''} – alle rum er mindst {LOW_DOWN_MARGIN:.1f} °C over gulvet og stabile."
        elif bind:
            text = f"Holder {f(low)} °C – {bind['navn']} er tættest på gulvet ({bind['margen']:+.1f} °C, om 3 t ca. {bind['om_3t']:+.1f} °C)."
        else:
            text = f"Holder {f(low)} °C."
        if k and not off:
            text = f"Forvarmer: {f(goal_full)} °C (søgningens {f(low)} °C + {k:.0f} °C) – ellers holder rummene ikke gennem næste blokering. " + text
        if ap_on:
            trim = f" (heraf +{ap['trim']} °C: effekten lå under den laveste stabile)" if ap.get("trim") else ""
            text = (f"Opvarmning ({PRIORITY_NAMES.get(ap.get('trin'), ap.get('trin'))}): retur + {_k_txt(ap['løft'] + (ap.get('trim') or 0))} °C"
                    f"{trim} ≈ {_k_txt(ap['kw'])} kW, op mod {f(goal_full)} °C. Nu {f(ap['v'])} °C. ") + text
        if g and g.get("grund") == "opstart":
            text = f"Opstartsløft: {f(g['mål'])} °C (søgningens {f(low)} °C) – retur + {_k_txt(sk)} °C, til flowet er oppe efter starten. " + text
        elif g and g.get("grund") == "stopværn":
            text = (f"Stopværn: {f(g['mål'])} °C (søgningens {f(low)} °C) – fremløbet er tæt på varmepumpens stopgrænse; målet følger med, "
                    f"så kompressoren kører videre. ") + text
        # Målet, der står i varmepumpen nu, og hvornår det ønskede når frem: planens fremløb (fx forvarmning) ændres højst hvert
        # kvarter (kommandoens hold) ved næste planlægning; opstartsløft og stopværn skrives straks
        lg = self._target_now(s)
        want_now = eff if eff is not None else (low if low is not None else cap)
        when_txt = None
        if not off and lg is not None and want_now is not None and abs(float(want_now) - lg) >= 1:
            c = self.commands.get(s.sid) or {}
            t_ok = now if (g and g.get("mål") is not None and g["mål"] >= float(want_now)) else max(
                now, float(c.get("since_flow") or 0) + FLOW_HOLD - SLACK, float(c.get("last_change") or 0) + MIN_GAP - SLACK)
            when_txt = dt_util.as_local(dt_util.utc_from_timestamp(_next_replan(t_ok))).strftime("%H:%M")
        # Gulvenes neutrale retur og søgningens bund (neutral retur + løftet)
        nr_raw = hs.get("neutral") or {}
        nr = self._neutral(hs, now)
        bund = self._neutral_floor(hs)
        if bund is not None and low is not None and not off and low <= bund + 0.05 and not (k or ap_on or g):
            text = f"{text} Målet står ved bunden ({self._floor_source(hs)})."
        loop = hs.get("loop") or {}
        nd = _num(hs.get("nodelta_since"))
        neutral_view = {"v": nr, "målt": _ts_local_iso(nr_raw["t"]) if nr_raw.get("t") else None,
                        "via": nr_raw.get("via"), "alder_min": round((now - nr_raw["t"]) / 60) if nr_raw.get("t") else None,
                        "for_gammel": nr is None and nr_raw.get("v") is not None, "seneste": nr_raw.get("v"),
                        "log": (hs.get("neutral_log") or [])[-48:]} if (s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN)) else None
        return {
            "neutral_retur": neutral_view, "bund": bund, "bund_fra": self._floor_source(hs),
            "fordeler": ({"ind": loop.get("ind"), "retur": loop.get("retur"),
                          "forskel": round(loop["ind"] - loop["retur"], 2) if loop.get("ind") is not None and loop.get("retur") is not None else None,
                          "uden_varme_min": round((now - nd) / 60) if nd is not None else None} if loop else None),
            "aktiv": low is not None and bool(hs.get("start_t")) and not off,
            "slukket": off, "mål": low if low is not None else cap, "loft": hs.get("low_loft"), "forvarmer": k or None, "mål_nu": eff,
            "plan": (self.commands.get(s.sid) or {}).get("flow"), "status": "slukket" if off else status,
            "tekst": _dk_txt(text), "grund": _dk_txt(hs.get("low_why") or ""), "næste_ændring": _ts_local_iso(nxt) if nxt_txt else None,
            "bestemmer": bind["navn"] if bind and not off else None, "kompressorstop": hs.get("low_stops") or 0,
            "startløft": round(sk, 1), "korte_kørsler": hs.get("start_short") or 0, "værn": g or None,
            "sidste_korte": hs.get("short_last"), "mål_vp": lg, "mål_kl": when_txt,
            "næste_start": dt_util.as_local(dt_util.utc_from_timestamp(start_at)).strftime("%H:%M") if off and start_at else None,
            "rum": [{k: x.get(k) for k in ("navn", "t", "gulv", "margen", "tendens", "om_3t")} for x in rooms],
            "lært": hs.get("low_learned") or {}, "log": (hs.get("low_log") or [])[-48:],
            "opvarmning": self._appr_view(s, hs, ap, goal_full if ap_on else None),
        }

    def _appr_view(self, s: SourceState, hs: dict[str, Any], ap: dict[str, Any] | None, goal: float | None) -> dict[str, Any] | None:
        """Opvarmningen til visning: prioritetens løft og effekt (lært), tabellen løft → effekt, og hvad der gælder lige nu."""
        lv = self._lift_levels(s)
        lift = hs.get("lift") or {}
        if not lift.get("tabel"):
            return None
        return {
            "trin": self.priority(), "lært": _ts_local_iso(lift["t"]) if lift.get("t") else None, "tabel": lift["tabel"],
            "valg": {k: (lv or {}).get(k) for k in ("economy", "balance")}, "fuld": (lv or {}).get("fuld"),
            "aktiv": bool(ap and ap.get("aktiv")), "loft_nu": (ap or {}).get("v"), "løft": (ap or {}).get("løft"),
            "kw": (ap or {}).get("kw"), "trim": (ap or {}).get("trim") or 0, "kw_målt": (ap or {}).get("kw_målt"),
            "mål": goal, "rummene_bestemmer": bool(ap and ap.get("dækker") is False), "behov_kw": hs.get("need_kw"),
        }

    def hydro_control(self, s: SourceState) -> bool:
        return bool(self.settings.get(f"{s.sid}.{HYDRO_SWITCH}"))

    async def async_set_hydro_control(self, s: SourceState, on: bool) -> None:
        self.settings[f"{s.sid}.{HYDRO_SWITCH}"] = bool(on)
        await self._save()
        await self.async_replan()

    def flow_control(self, s: SourceState) -> bool:
        return bool(self.settings.get(f"{s.sid}.{FLOW_SWITCH}"))

    def _steers_flow(self, s: SourceState) -> bool:
        """Sætter Varmemodel selv fremløbet for kilden? (fremløbskontakten, eller fuld styring med tænd/sluk)"""
        return bool(s.conf.get(CONF_FLOW_TARGET) and (self.settings.get(f"{s.sid}.{FLOW_SWITCH}")
                    or (s.conf.get(CONF_ONOFF_TARGET) and self.settings.get(f"{s.sid}.{HYDRO_SWITCH}"))))

    def _flow_own(self, s: SourceState, now: float | None = None) -> list[tuple[float, float | None]]:
        """Perioderne, hvor Varmemodel selv har sat fremløbet (fra, til – til = None: stadig); gemmes med varmekilden.
        De timer tæller ikke med, når husets eget fremløb læres (``fit_flow``) – ellers lærer loftet af det fremløb, det
        selv har holdt nede. Første gang, mens styringen allerede er i gang (opdatering fra en ældre version), regnes
        perioden fra søgningens første logpunkt eller den ældste gemte skrivning."""
        now = time.time() if now is None else now
        f = self.air.setdefault(f"flow:{s.sid}", {})
        own = f.get("own")
        on = self._steers_flow(s)
        if not isinstance(own, list):
            own = []
            if on:
                hs = self.air.get(f"hydro:{s.sid}") or {}
                first = [_num(x[0]) for x in (hs.get("low_log") or [])[:1] + (f.get("hist") or [])[:1]
                         if isinstance(x, (list, tuple)) and x]
                own.append([min([x for x in first if x] + [now]), None])
        elif on and (not own or own[-1][1] is not None):
            own.append([now, None])
        elif not on and own and own[-1][1] is None:
            own[-1][1] = now
        keep = now - COLLECT_KEEP_DAYS * 86400
        f["own"] = own = [x for x in own if x[1] is None or x[1] >= keep]
        return [(float(a), None if b is None else float(b)) for a, b in own]

    async def async_set_flow_control(self, s: SourceState, on: bool) -> None:
        self.settings[f"{s.sid}.{FLOW_SWITCH}"] = bool(on)
        await self._save()
        await self.async_replan()

    def _power_mean_sync(self, eid: str, start: float, end: float) -> float | None:
        """Snit af eleffekten (W) i perioden fra 5-minutters statistik."""
        st = statistics_during_period(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), {eid}, "5minute",
                                      None, {"mean"})
        vals = [v for x in st.get(eid, []) if (v := _num(x.get("mean"))) is not None]
        return sum(vals) / len(vals) if vals else None

    async def _learn_skip_windows(self, start: float, end: float) -> list[tuple[float, float]]:
        """Perioder, læringen skal springe over: begivenheder i tiltags-kalenderen med »ignorer« (fx en dørtest)."""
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
            if not any(w in f"{ev.get('summary') or ''} {ev.get('description') or ''}".lower() for w in LEARN_IGNORE_WORDS):
                continue
            a, b = dt_util.parse_datetime(str(ev.get("start"))), dt_util.parse_datetime(str(ev.get("end")))
            if a is None:  # heldags: hele døgnet
                d = dt_util.parse_date(str(ev.get("start")))
                a = datetime.combine(d, datetime.min.time(), dt_util.get_default_time_zone()) if d else None
                b = a + timedelta(days=1) if a else None
            if a is not None and b is not None:
                out.append((a.timestamp(), b.timestamp()))
        return out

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
                               fans: list[str] | None = None) -> tuple[dict[str, list[float]], dict[str, Any]]:
        """Virkning pr. trin (°C pr. kWh el) fra historikken – samme beregning som den løbende læring: kvarterer, hvor
        trinnet har kørt mindst EFF_HOLD, rummenes stigning ud over afkøling, gratis varme og naborum pr. kWh el.
        Stramme filtre, så der ikke læres forkert: varmepumpen varmer (> 100 W), ingen afrimning (fra 10 min. før til
        15 min. efter), ingen udluftning (et rum falder > AIR_EFF_AIRING_DROP på et kvarter), ventilationen skifter ikke,
        perioder med »ignorer« i kalenderen springes over, og målinger, der stikker voldsomt ud for samme rum og trin,
        kasseres (median ± 3 × MAD). Kun kvarterer, hvor stigen selv styrede (``ctl``: »Varmemodel styrer« til) og
        blæseren stod på et af stigens trin (``fans``; fx ikke »Auto«) – data fra en anden styring er ikke stigens trin.
        Giver (virkning, oversigt)."""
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
            name = "quiet" if atr.get("preset_mode") == "quiet" else atr.get("fan_mode")
            rf = num(ref_eid, t) if ref_eid else _num(atr.get("current_temperature"))
            if (z.state == "heat" and sp is not None and rf is not None
                    and (fans is None or name == "quiet" or name in fans)):
                lab = f"{name} +{_lvl(round((sp - rf) / stp) * stp):.1f}"
            if not changes or changes[-1][1] != lab:
                changes.append((t, lab))
        cht = [t for t, _ in changes]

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
        stat = {"kvarterer": 0, "afrimning": 0, "udluftning": 0, "ventilation": 0, "ignoreret": 0, "for_kort": 0, "anden_styring": 0}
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
            kept += 1
        stat.update(brugt=kept, udskud=outl, trin=sorted({x["lab"] for x in segs}))
        return eff, stat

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
            skip = await self._learn_skip_windows(start, now)
            # Kun stigens egne kvarterer: »Varmemodel styrer« for kilden til, og blæseren på et af stigens trin
            from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

            uid = f"{self.entry.entry_id}_{AIR_SWITCH}" if src.legacy_ids else f"{self.entry.entry_id}_{src.sid}_{AIR_SWITCH}"
            ctl = er.async_get(self.hass).async_get_entity_id("switch", DOMAIN, uid)
            fans = fan_options(atr.get("fan_modes")) or None
            try:
                eff, stat = await get_instance(self.hass).async_add_executor_job(
                    self._air_eff_backfill_sync, clim, peid, rooms, ref_eid, stp, self._id(CONF_OUTDOOR), src.conf.get(CONF_ASSIST),
                    src.conf.get(CONF_ASSIST_SPEED), src.eid(CONF_DEFROST), start, now, skip, ctl, fans)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("%s: virkning pr. trin kunne ikke læres fra historikken", src.name)
                a["bf_eff"] = AIR_EFF_BF_VERSION
                continue
            a["eff"] = eff
            a["bf_eff"] = AIR_EFF_BF_VERSION
            a["bf_eff_info"] = {**stat, "tid": _ts_local_iso(now), "ignorerede_perioder": len(skip)}
            _LOGGER.info("%s: virkning pr. trin lært fra historikken: %s", src.name, a["bf_eff_info"])
        await self._save()
        self._notify()

    def _air_backfill_sync(self, clim: str, peid: str, ref_eid: str | None, stp: float, start: float, end: float) -> dict[str, list[float]]:
        """Forbrug pr. trin fra historikken: klimaentitetens blæser/setpunkt/forudindstilling og 5-minutters effekt.

        Trin navngives som stigen: blæser + setpunktets afstand til føleren ved enheden (``ref_eid``: et rums føler eller
        enhedens egen; uden den klimaentitetens egen temperatur), afrundet til setpunktets trin."""
        import bisect

        ents = [clim] + ([ref_eid] if ref_eid else [])
        res = history.get_significant_states(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), ents,
                                             include_start_time_state=True, significant_changes_only=False)
        segs: list[tuple[float, float, str, Any, float | None, Any, float | None]] = []
        for x in res.get(clim, []):
            at_ = getattr(x, "attributes", {}) or {}
            row = (x.state, at_.get("fan_mode"), _num(at_.get("temperature")), at_.get("preset_mode"))
            ts = x.last_updated.timestamp()
            # hvornår indstillingen (tilstand, blæser, setpunkt, forudindstilling) sidst skiftede – ikke hver opdatering
            since = segs[-1][1] if segs and segs[-1][2:6] == row else ts
            segs.append((ts, since, *row, _num(at_.get("current_temperature"))))
        if not any(sta == "heat" and sp is not None for _, _, sta, _, sp, _, _ in segs):
            return {}
        rs = [(z.last_updated.timestamp(), v) for z in res.get(ref_eid, []) if (v := _num(z.state)) is not None] if ref_eid else []
        rt = [t for t, _ in rs]
        st = statistics_during_period(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), {peid}, "5minute",
                                      None, {"mean"})
        out: dict[str, list[float]] = {}
        k = 0
        for x in st.get(peid, []):
            ts, w = _ts(x["start"]), _num(x.get("mean"))
            while k + 1 < len(segs) and segs[k + 1][0] <= ts:
                k += 1
            if w is None or w <= 50 or not segs or segs[k][0] > ts:
                continue
            _t0, since, sta, fan, sp, pre, own = segs[k]
            if sta != "heat" or sp is None or ts < since + W_SETTLE:
                continue
            if ref_eid:
                j = bisect.bisect_right(rt, ts) - 1
                rf = rs[j][1] if j >= 0 else None
            else:
                rf = own
            if rf is None:
                continue
            name = "quiet" if pre == "quiet" else fan
            out.setdefault(f"{name} +{_lvl(round((sp - rf) / stp) * stp):.1f}", []).append(w)
        return out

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

    def _state_num(self, eid: str | None) -> float | None:
        if not eid:
            return None
        st = self.hass.states.get(eid)
        return _num(st.state) if st else None

    def _recent_sync(self, s: SourceState, start: int, end: int) -> tuple[dict[int, float], dict[int, float]]:
        """Det kilden faktisk gav huset time for time i [start, end) fra 5-minutters statistik – varme uden varmt vand,
        eller el, hvis varmen ikke måles (samme som rummodellerne lærer af) – og udetemperaturen."""
        heat, outdoor = s.eid(CONF_HEAT) or s.eid(CONF_ELECTRICITY), self._id(CONF_OUTDOOR)
        want = {x for x in (heat, outdoor) if x}
        if not heat:
            return {}, {}
        stats = statistics_during_period(self.hass, dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end), want,
                                         "5minute", {"energy": "kWh", "temperature": "°C"}, {"change", "mean"})
        q: dict[int, float] = {}
        tsum: dict[int, list[float]] = {}
        for x in stats.get(heat, []):
            if (v := _num(x.get("change"))) is not None:
                h = int(_ts(x["start"]) // 3600 * 3600)
                q[h] = q.get(h, 0.0) + v
        for x in stats.get(outdoor, []) if outdoor else []:
            if (v := _num(x.get("mean"))) is not None:
                tsum.setdefault(int(_ts(x["start"]) // 3600 * 3600), []).append(v)
        for h in list(q):
            dhw = ((s.collected.get(str(h)) or {}).get("dhw") or 0.0) if s.eid(CONF_HEAT) else 0.0
            q[h] = max(q[h], 0.0) * (1 - min(dhw, 60.0) / 60)
        return q, {h: sum(v) / len(v) for h, v in tsum.items()}

    def _loop_num(self, eid: str | None) -> float | None:
        """Fordelerens fremløb/retur (0.47.0): rørfølere falder ofte kort ud – den sidst kendte gyldige værdi bruges i højst
        HOLD_S, og urimelige værdier (under 1 °C eller fra 85 °C) springes over. Så kan de rå følere vælges direkte."""
        if not eid:
            return None
        v = self._state_num(eid)
        now = time.time()
        if v is not None and 1.0 < v < 85.0:  # 85 °C og derover: en rørføler, der fejler (fx en DS18B20 ved opstart)
            self.last_known[eid] = [v, now]
            return v
        lk = self.last_known.get(eid)
        return float(lk[0]) if lk and now - float(lk[1]) <= HOLD_S else None

    def loop_pump(self, s: SourceState) -> tuple[bool | None, float | None]:
        """Gulvkredsens pumpe (0.47.0): den valgte føler – ellers, når kildens rum har telestater, kører den, når mindst én er
        åben (en pumpe, der stopper, når alle kredse er lukket). Giver (kører, siden); (None, None) uden noget at gå efter."""
        if pe := s.eid(CONF_LOOP_PUMP):
            ps = self.hass.states.get(pe)
            if ps is None or ps.state in ("unavailable", "unknown"):
                return None, None
            return ps.state == "on", ps.last_changed.timestamp()
        vs = [self.hass.states.get(r["valve"]) for r in self.rooms_cfg if r.get("valve") and self.room_source(r) is s]
        vs = [v for v in vs if v is not None and v.state not in ("unavailable", "unknown")]
        if not vs:
            return None, None
        opn = [v for v in vs if v.state in ("on", "open", "heat", "heating")]
        if opn:
            return True, min(v.last_changed.timestamp() for v in opn)
        return False, max(v.last_changed.timestamp() for v in vs)

    def _held_num(self, eid: str | None) -> tuple[float | None, bool]:
        """Følerens værdi. Er føleren væk, bruges den sidst kendte værdi i højst HOLD_S (og »holdt« er True)."""
        if not eid:
            return None, False
        v = self._state_num(eid)
        now = time.time()
        if v is not None:
            self.last_known[eid] = [v, now]
            return v, False
        lk = self.last_known.get(eid)
        if lk and now - float(lk[1]) <= HOLD_S:
            return float(lk[0]), True
        return None, False

    async def _air_plan(self, s: SourceState, hours: list[PlanHour], now: float, h0: int) -> dict[str, Any]:
        """Plan og anbefalet styring for en luft-luft-kilde: el pr. time, gulv og loft pr. rum, forvarmning før blokeringer."""
        show: list[PlanRoom] = []
        skipped: list[str] = []
        for r in self.rooms_cfg:
            if self.room_source(r) is not s:
                continue
            t_min = self.room_floor(r)
            pr = self._plan_room(r, s, t_min if (r["in_plan"] and t_min is not None) else -99.0)
            if pr is None:
                skipped.append(r["name"] or r["key"])
                continue
            show.append(pr)
        # Laveste og højeste el pr. time, når kilden kører (kvartil og 95 %-fraktil af de sidste timer)
        vals = sorted(v for h in s.last_hours if (v := self._source_input(s, h)) is not None and v > 0.08)
        if len(vals) >= 10:
            e_min = max(0.1, vals[len(vals) // 4])
            e_max = max(e_min + 0.2, vals[min(len(vals) - 1, int(len(vals) * 0.95))])
        else:
            e_min, e_max = 0.3, 1.0
        # Rolig opstart: planen må højst regne med loft-trinnets lærte forbrug pr. time (så den lægger flere timer med
        # lavere effekt i stedet for at regne med de øverste trin – og forudsigelserne passer med det, stigen kører)
        ast = self.air.get(s.sid) or {}
        curve = [tuple(x) for x in (ast.get("eff_curve") or [])]
        cap_w = ast.get("soft_cap_w")
        e_full = e_max
        capped = self.air_setting(s, AIR_PRIORITY) != "comfort" and bool(cap_w) and len(curve) < 3
        if capped:
            # Nødløsning, indtil stigens virkning pr. trin er lært: planen regner med højst midterste trin
            e_max = max(e_min + 0.05, min(e_max, cap_w / 1000))
        try:
            rq, _ = await get_instance(self.hass).async_add_executor_job(self._recent_sync, s, h0 - 12 * 3600, h0)
        except Exception:  # noqa: BLE001
            rq = {}
        past = [rq.get(h0 - k * 3600, 0.0) for k in range(6, 0, -1)]
        mk = lambda em: partial(make_air_plan, hours, show, e_min, em, past_q=past, label=_clock,  # noqa: E731
                                comfort=self.setting(CONF_COMFORT_OFFSET), red_allowance=self.setting(CONF_RED_ALLOWANCE),
                                economy=self.economy_for(s), eff_curve=curve if len(curve) >= 3 else None, red_spans=self.red_spans,
                                hold_hours=self._hold_hours(s, hours))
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
        p.reason += wind_note(p.hours)
        if (eco := self.economy_for(s)) > 0:
            p.reason += f" – økonomi: rummene må gå {eco:.1f} °C under gulvet"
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
                "comfort_offset": self.setting(CONF_COMFORT_OFFSET), "red_allowance": self.setting(CONF_RED_ALLOWANCE),
                "economy": self.economy_for(s),
                "vind": self.wind_info, "sol": self.sun_info}
        # Anbefalet styring: luft-luft reagerer hurtigt – mindst 30 min. tændt, 15 min. slukket, højst én ændring pr. 15 min.
        cur = p.hours[0] if p.hours and p.hours[0]["ts"] == h0 else None
        blocked_now = bool(cur and cur["blocked"]) or self.live_blocked()
        # Balance og komfort: et rum mere end »røde timer«-tallet under gulvet → varm i blokeringen, til rummene er oppe igen
        hold = self._red_hold(s, [(r.t_now, r.t_min) for r in show if r.t_min > -50 and not r.held], blocked_now, now)
        blocked_now = blocked_now and not hold
        cmd = step(Command.load(self.commands.get(s.sid)), now, dt_util.now().date().isoformat(),
                   bool(cur and cur["heat_kw"] > 0 and not cur["blocked"]) or hold, None, blocked_now, min_on=1800, min_off=900, min_gap=900)
        d = cmd.dump()
        d["red_hold"] = hold
        if hold and cmd.on:
            d["reason"] = _dk_txt(f"varmer i rød: et rum er mere end {self.setting(CONF_RED_ALLOWANCE):.1f} °C under gulvet")
        # Setpunkt når styringen står på »tændt« – også når den holder sine 30 min., mens planens time er 0
        caps = [r.t_max for r in show if r.t_max is not None]
        sp = cur.get("setpoint") if cur and cur.get("setpoint") is not None else (min(caps) - 0.5 if caps else None)
        d["setpoint"] = sp if cmd.on else None
        clim = self.air_climate(s)
        if clim:
            try:
                peid = s.conf.get(CONF_EL_POWER)
                p_w = await get_instance(self.hass).async_add_executor_job(self._power_mean_sync, peid, now - 900, now) if peid else None
                a = self.air.setdefault(s.sid, {})
                self._air_migrate(a)
                if peid and not a.get("bf"):
                    # Første gang: forbrug pr. trin fra de seneste døgns historik (det, varmepumpen faktisk har kørt)
                    cst = self.hass.states.get(clim)
                    catr = cst.attributes if cst else {}
                    try:
                        bf = await get_instance(self.hass).async_add_executor_job(
                            self._air_backfill_sync, clim, peid, self._air_ref(s, catr)[2], float(catr.get("target_temp_step") or 0.5),
                            now - AIR_EFF_BACKFILL_DAYS * 86400, now)
                    except Exception:  # noqa: BLE001 – historikken er kun en hjælp: stigen kører og lærer uden den
                        _LOGGER.exception("%s: forbrug pr. trin kunne ikke læses fra historikken", s.name)
                        bf = {}
                    a["w"] = {**{k: round(median(v)) for k, v in bf.items() if len(v) >= 3}, **(a.get("w") or {})}
                    a["bf"] = True
                if peid and a.get("bf_eff") != AIR_EFF_BF_VERSION:
                    # Første gang (og når metoden ændres): virkning pr. trin fra historikken, så stigen ikke skal vente dage
                    await self.async_air_relearn(s)
                if self.air_setting(s, AIR_PRIORITY) != "comfort":
                    # Økonomi og balance: rummenes målte stigning de seneste 30 min. (prøv trinnet, før der skrues op)
                    rr = {r["name"] or r["key"]: r["key"] for r in self.rooms_cfg if self.room_source(r) is s}
                    try:
                        self._air_rise[s.sid] = await get_instance(self.hass).async_add_executor_job(self._rise_sync, rr, 1800)
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("Rolig opstart: stigning kunne ikke læses", exc_info=True)
                d.update(self._air_step(s, clim, p, show, cmd.on, blocked_now, now, p_w,
                                        shift=self.setting(CONF_RED_ALLOWANCE) if hold else 0.0))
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

    async def async_replan(self) -> None:
        """Ny plan for hver vandbåren varmekilde ud fra priser, røde timer, vejrudsigt og rummene."""
        if self._stopped:
            return
        missing: list[str] = []
        now = time.time()
        if now - self._started < START_INPUT_WAIT_S and (pending := self._inputs_pending()):
            # Lige efter en genstart er pris- og blokeringsentiteterne måske ikke gendannet. En plan uden dem (nødplan, intet
            # blokeret) må hverken styre, logges eller give beskeder – vent, og prøv igen om lidt (24/11-2026: en nødplan
            # efter hver genstart, ca. 40 s før den rigtige)
            self.plan_meta = {**self.plan_meta, "inputs_ok": False, "missing": ["venter efter start på " + ", ".join(pending)]}
            if self._input_wait is None:
                async def _again(_now: Any) -> None:
                    self._input_wait = None
                    await self._on_replan(dt_util.now())
                self._input_wait = async_call_later(self.hass, 15, _again)
                self._unsubs.append(lambda: self._input_wait and self._input_wait())
            self._notify()
            return
        h0 = int(now // 3600 * 3600)
        price_eid = self._id(CONF_PRICE_ENTITY)
        prices: dict[int, float] = {}
        qprices: dict[int, float] = {}
        price_hold: dict[str, Any] | None = None
        cap_q: dict[int, float] = {}  # pris pr. kvarter til prisloftet: kvarterspriserne – eller timeprisen i timens fire kvarterer
        if price_eid and (st := self.hass.states.get(price_eid)):
            prices = hourly_prices(dict(st.attributes), self.conf.get(CONF_PRICE_ATTR) or None, self._parse_local)
            qprices = quarter_prices(dict(st.attributes), self.conf.get(CONF_PRICE_ATTR) or None, self._parse_local)
            prices, qprices, price_hold = self._price_guard(price_eid, prices, qprices, h0, now)
            cap_q = dict(qprices) or {h + j * 900: p for h, p in prices.items() for j in range(4)}
            # Rød, gul og grøn (0.47.0): døgnets billigste tredjedel grøn, dyreste rød, over prisloftet altid rød – regnet af
            # de samme priser, planen bruger (før den aktuelle time eventuelt fyldes ud nedenfor)
            if zc := zone_codes(dict(prices), self._local_day, self.price_cap()):
                self.zone_codes = zc
                self.air["zones"] = schedule_string(zc)
            if h0 not in prices:
                # Listen starter ofte med næste time: brug den nærmeste kendte pris for den aktuelle time
                later = sorted(t for t in prices if t > h0)
                if later:
                    prices[h0] = prices[later[0]]
                elif (cur := _num(st.state)) is not None:
                    prices[h0] = cur
        if not prices:
            missing.append("priser")
        blocks: dict[int, bool] = {}
        red_q: set[int] = set()
        part: dict[int, tuple[float, bool, float | None]] = {}  # delvist frie timer: fri del, fri sidst, prisen i den frie del
        if not self.zone_codes and self.air.get("zones"):
            self.zone_codes = parse_schedule(self.air.get("zones"))  # de sidst kendte zoner, til priserne er der igen
        self.zones_used = False
        if (beid := self._id(CONF_BLOCK_ENTITY)) and (bst := self.hass.states.get(beid)):
            codes = [c.strip() for c in str(self.conf.get(CONF_BLOCK_CODES) or "r").split(",") if c.strip()]
            blocks = blocked_hours(bst.state, dict(bst.attributes), codes, self._parse_local)
            red_q = {int(k) + j * 900 for k, b in blocks.items() if b for j in range(4)}
        elif not beid and self.zone_codes and self.flag(RED_BLOCKS):
            # Ingen tidsplan-entitet og »Rød: ingen varme« slået til: planen blokerer efter Varmemodels egne zoner (0.47.0)
            codes = [c.strip() for c in str(self.conf.get(CONF_BLOCK_CODES) or "r").split(",") if c.strip()]
            blocks = {t: c in codes for t, c in self.zone_codes.items()}
            red_q = {int(k) + j * 900 for k, b in blocks.items() if b for j in range(4)}
            self.zones_used = True
        qs: set[int] | None = None
        if (qeid := self._id(CONF_BLOCK_QUARTERS_ENTITY)) and (qst := self.hass.states.get(qeid)):
            qs = quarter_starts(qst.attributes.get("kvarterer") or [], self._parse_local)
            self.over_cap_from = "entitet"
        elif not self._id(CONF_BLOCK_QUARTERS_ENTITY) and (cap := self.price_cap()) is not None and cap_q:
            # Uden en entitet med kvartererne regner Varmemodel dem selv: de kvarterer, hvor elprisen (inkl. tariffer og
            # afgifter, som prisentiteten giver den) ligger over prisloftet – samme regel som før, nu i Varmemodel (29/11-2026)
            qs = over_cap_quarters(cap_q, cap)
            self.over_cap_from = "elprisen"
        else:
            self.over_cap_from = None
        self.over_cap_q = qs or set()
        if qs is not None:
            # Blokerede kvarterer (fx over et prisloft): en time med mindst BLOCK_QUARTERS_MIN af dem planlægges som blokeret,
            # så varmen lægges før – i stedet for en kørsel, der klippes over midt i timen (24/11-2026)
            for k, n in quarter_counts(qs).items():
                if n >= BLOCK_QUARTERS_MIN:
                    # Ligger de blokerede kvarterer samlet i den ene ende af en ellers fri time, er resten af timen fri for
                    # vandbårne kilder – som fortsættelse af nabotimen, så kørslen ikke klippes en halv time for tidligt
                    # (25/11-2026: rødt fra 06:30, planen stoppede 06:00 efter en hel nats forvarmning)
                    if not blocks.get(k) and (pf := partial_hour(k, qs)):
                        fq = [qprices.get(k + j * 900) for j in range(4) if k + j * 900 not in qs]
                        part[k] = (*pf, sum(fq) / len(fq) if fq and all(x is not None for x in fq) else None)
                    blocks[k] = True
            red_q |= qs
        # Røde perioder med kvarterer: fremtiden altid fra de friske data, fortiden (op til 13 t) huskes hen over midnat
        q_now = int(now // 900 * 900)
        self._red_q = {q for q in self._red_q if now - 13 * 3600 <= q < q_now} | {q for q in red_q if q >= now - 13 * 3600}
        self.red_spans = spans_from_quarters(self._red_q)
        fc: dict[int, float] = {}
        fw: dict[int, float] = {}  # vejrudsigtens vind pr. time (m/s)
        fs: dict[int, float] = {}  # vejrudsigtens sol pr. time (0–1)
        if w := self._id(CONF_WEATHER):
            try:
                resp = await self.hass.services.async_call("weather", "get_forecasts", {"type": "hourly"}, target={"entity_id": w},
                                                          blocking=True, return_response=True)
                items = ((resp or {}).get(w) or {}).get("forecast") or []
                fc = hourly_forecast(items, self._parse_local)
                wst = self.hass.states.get(w)
                fw = hourly_wind(items, self._parse_local, wst.attributes.get("wind_speed_unit") if wst else None)
                fs = hourly_sun(items, self._parse_local)
            except Exception:  # noqa: BLE001
                missing.append("vejrudsigt")
        out_eid = self._id(CONF_OUTDOOR)
        t_now, _ = self._held_num(out_eid)
        out_flag: dict[str, Any] | None = None
        if t_now is None and out_eid and ((lk := self.last_known.get(out_eid)) or now - self._started > HOLD_S):
            # Udeføleren har været væk i over 30 min.: vejrudsigten for timen tager over
            t_now = fc.get(h0)
            out_flag = {"føler": out_eid, "sidste_måling": _ts_local_iso(float(lk[1])) if lk else None,
                        "minutter": round((now - float(lk[1])) / 60) if lk else None, "forudsagt": t_now,
                        "bruger": "vejrudsigten" if t_now is not None else "5 °C (ingen vejrudsigt)"}
        hours, safety = build_hours(h0, prices, fc, blocks, t_now, PLAN_HORIZON_H)
        try:
            self._season_update(fc, h0, t_now, now)  # fyringssæsonen af døgnets middel i vejrudsigten (0.47.0)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Fyringssæsonen kunne ikke vurderes", exc_info=True)
        self.wind_info = self._apply_wind(hours, fw)
        self.sun_info = self._apply_sun(hours, fs)
        await self._estimate_missing(now, t_now)
        # »Jeg fryser«: gælder fra den blev slået til, i højst boost_hours timer. Det er en manuel tilsidesættelse: den varmer
        # huset, også i blokerede timer (brugeren 29/11-2026 – før stoppede den, når næste blokerede periode begyndte)
        boost_on, boost_h, boost_note = False, 0, None
        if self._expire_flags(now):
            await self._save()
        # »Jeg fryser«: en valgt hjælper (som før) – ellers Varmemodels egen kontakt (0.47.0), der slår sig selv fra
        b_since = None
        if (be := self._id(CONF_BOOST_ENTITY)):
            if (bs := self.hass.states.get(be)) and bs.state == "on":
                b_since = bs.last_changed.timestamp()
        else:
            b_since = self.flag_since(IM_COLD)
        if b_since is not None:
            since = b_since
            until = since + self.setting(CONF_BOOST_HOURS) * 3600
            boost_h = max(0, min(len(hours), int(-(-(until - h0) // 3600))))
            boost_on = boost_h > 0
            boost_note = _ts_local_iso(until) if boost_on else "udløbet"
        boost = self.setting(CONF_BOOST_DELTA) if boost_on else 0.0
        offset = self.setting(CONF_COMFORT_OFFSET)
        plans: dict[str, dict[str, Any]] = {}
        air_plans: dict[str, dict[str, Any]] = {}
        for s2 in self.sources.values():
            if s2.kind != SOURCE_HYDRONIC:
                air_plans[s2.sid] = await self._air_plan(s2, hours, now, h0)
                plans[s2.sid] = air_plans[s2.sid]["plan"]
                self._keep_fc(h0, plans[s2.sid].get("rooms"))  # den vandbårne plans rum ved siden af læser dem lige efter
                # Log som for vandbårne kilder: timens plan, pris og blokering (kortets tidslinje og kWh-søjler)
                ah = plans[s2.sid]["hours"]
                alog = self.plan_log.setdefault(s2.sid, {})
                if ah and ah[0]["ts"] == h0 and str(h0) not in alog:
                    alog[str(h0)] = {"p": ah[0]["heat_kw"], "e": ah[0]["heat_kw"], "pr": ah[0]["price"], "b": ah[0]["blocked"]}
                for k in [k for k in alog if int(k) < h0 - 3 * 86400]:
                    del alog[k]
        # Vandbårne kilder: delvist frie timer er ikke blokerede, men rummer kun den frie del (luft-luft holder dem blokerede)
        hh = [replace(h, blocked=False, free=pf[0], free_end=pf[1], price=pf[2] if pf[2] is not None else h.price)
              if h.blocked and (pf := part.get(h.ts)) else h for h in hours]
        if boost_on:
            # … og i timerne med »jeg fryser« er intet blokeret for den vandbårne kilde
            hh = [replace(h, blocked=False, free=1.0, free_end=False) if i < boost_h else h for i, h in enumerate(hh)]
        for sid, s in self.sources.items():
            if s.kind != SOURCE_HYDRONIC:
                continue
            a = s.accepted

            def v(key: str, default: float) -> float:
                x = (a.get(key) or {}).get("value")
                return float(x) if x is not None else default

            st_extra = (a.get("cop_steady") or {}).get("extra") or {}
            # Planen regner med stabil COP; det målte tab ved opstart og afrimning (%, kun et tab – aldrig en gevinst) trækkes fra
            lf = 1 - min(max(v("cop_loss", 0.0), 0.0), 30.0) / 100
            model = SourceModel(
                heat_loss_w_k=v("heat_loss", 90.0),
                # Varmecentralens tab til jorden lægges til husets behov som negativ gratis varme
                gains_w=float(((a.get("heat_loss") or {}).get("extra") or {}).get("gains_w") or 0.0) - self._plant_loss_w(),
                p_max=v("max_power", 6.0), p_min=min(v("min_power", 2.0), v("max_power", 6.0) * 0.8),
                # Til planlægning må høj effekt eller højt fremløb aldrig gøre COP bedre (fysik). Et positivt
                # effektled i kalibreringen skyldes koldt gulv efter pauser (lav retur), ikke effekten selv.
                # Er effektleddet positivt, holdes det fast ved 4 kW (kalibreringens referenceeffekt), så niveauet passer.
                cop=tuple(lf * x for x in (float(st_extra.get("a", 3.0)) + max(float(st_extra.get("d", 0.0)), 0.0) * 4.0, float(st_extra.get("b", 0.15)),
                                           min(float(st_extra.get("c", -0.04)), 0.0), min(float(st_extra.get("d", 0.0)), 0.0))),
                # Gulvets typiske afgivelse (median) – 25 %-fraktilen gav et urealistisk højt fremløb
                emission_kw_k=float(((a.get("emission") or {}).get("extra") or {}).get("median") or v("emission", 0.25)),
                flow_c0=v("flow_learned", 34.0),
                flow_slope=float(((a.get("flow_learned") or {}).get("extra") or {}).get("slope", -0.6)),
                frost=tuple(self._frost_points(s)),
            )
            rooms: list[PlanRoom] = []  # rum med komfortgulv: styrer planen
            show: list[PlanRoom] = []  # alle varmekildens rum: forudsiges og vises
            mins: list[float] = []
            skipped: list[str] = []
            low: list[str] = []
            for r in self.rooms_cfg:
                if self.room_source(r) is not s:
                    continue
                t_min = self.room_floor(r)
                pr = self._plan_room(r, s, t_min if t_min is not None else -99.0)
                if pr is None:
                    skipped.append(r["name"] or r["key"])
                    continue
                show.append(pr)
                if r["in_plan"] and t_min is not None:
                    rooms.append(pr)
                    mins.append(t_min)
                    # Reserve: termostaten har kaldt på varme i 6 timer, og rummet er under gulvet og under det, modellen ventede
                    since = self._valve_open_since(r, now)
                    chk = self.rooms_check.get(pr.name) or {}
                    if (since is not None and now - since >= FLOW_LOW_OPEN_S and not pr.held and pr.t_now < t_min
                            and chk.get("status") == "under"):
                        low.append(pr.name)
            fb = self.flow_boost[sid] = flow_boost_step(self.flow_boost.get(sid), now, low)
            # Koldere end det, modellen er målt ved: forsigtig plan (+ indstillingens % varmetab, +0,2 °C margen i rummene)
            caution = self.setting(CONF_COLD_CAUTION)
            cold_lim = (a.get("heat_loss") or {}).get("t_out_min")
            coldest = min((x.t_out for x in hours), default=None)
            cold = caution > 0 and cold_lim is not None and coldest is not None and coldest < cold_lim - 1
            if cold:
                model.heat_loss_w_k *= 1 + caution / 100
            target = (sum(mins) / len(mins) + offset - self.economy_for(s)) if mins else 20.5
            # Gulvet afgiver varmen fra de seneste 6 timer med forsinkelse: den målte varme går med i forudsigelsen
            try:
                recent_q, recent_out = await get_instance(self.hass).async_add_executor_job(self._recent_sync, s, h0 - 12 * 3600, h0)
            except Exception:  # noqa: BLE001 – uden statistik regnes som før uden de seneste timers varme
                recent_q, recent_out = {}, {}
            past_q = [recent_q.get(h0 - k * 3600, 0.0) for k in range(6, 0, -1)]
            fm, raise_max, raise_free, low_cap = fb["k"], None, 0, None
            hs = self.air.setdefault(f"hydro:{sid}", {})
            # Så højt kan planen hæve fremløbet (prioriteten afgør, hvor meget af det den bruger)
            flow_top = self._flow_top(s, model, target)
            if hours:
                raise_max = max(0, math.ceil(flow_top - (model.flow_c0 + model.flow_slope * hours[0].t_out + fm)))
            if self.flow_mode(s) == "lavest" and hours:
                # Søg laveste fremløb: planen regner med søgningens mål som fremløb (én sandhed for plan, forudsigelser og
                # visning) – loftet er det lærte fremløb + margen, som planen ellers ville bruge
                t0 = hours[0].t_out
                base_f = model.flow_c0 + model.flow_slope * t0
                hs["low_loft"] = round(min(FLOW_MAX_C, max(SOFT_FLOOR, base_f + fm)), 1)
                low_cap = self._low_cap(s, hs, t0)
                if low_cap is not None:
                    low_cap = min(low_cap, hs["low_loft"])
                    # Planen må stadig hæve – helt op til loftet – når flere timer ved søgningens mål ikke kan holde rummene,
                    # fx gennem en lang blokering (forvarmning går forud for søgningen). Før var grænsen 5 °C over
                    # søgningens mål: lige efter en start (retur + 3 °C) kunne planen så slet ikke forvarme (24/11-2026).
                    fm = low_cap - base_f
                    # Op til loftet er almindelig drift (alle trin); derover afgør prioriteten – højst til det fremløb,
                    # varmepumpens største effekt giver
                    raise_free = max(0, math.ceil(hs["low_loft"] - low_cap))
                    hs["low_top"] = round(max(hs["low_loft"], flow_top), 1)
                    raise_max = max(raise_free, math.ceil(hs["low_top"] - low_cap))
                else:
                    hs.pop("low_top", None)
            else:
                hs.pop("low_loft", None)
                hs.pop("low_top", None)
            # Isvagten: bliver lamelfladen ikke ren efter afrimningerne, presses varmepumpen ikke hårdere – planen hæver ikke
            # fremløbet over det almindelige loft, før ydelsen er normal igen (prioriteten gælder ikke så længe)
            if (s.ice or {}).get("status") in ("watch", "ice") and raise_max is not None and raise_max > raise_free:
                raise_max = raise_free
                if hs.get("low_loft") is not None:
                    hs["low_top"] = hs["low_loft"]
                hs["ice_hold"] = True
            else:
                hs.pop("ice_hold", None)
            # Kører kilden nu? (kommandoen står på tændt, eller kompressoren kører) – en delvist fri første time bruges kun
            # som fortsættelse af en kørsel, aldrig til en ny start lige før de røde kvarterer
            comp_st = self.hass.states.get(s.eid(CONF_COMPRESSOR) or "")
            running = bool((self.commands.get(sid) or {}).get("on")) or (comp_st is not None and comp_st.state == "on")
            # Varmt vand planlægges først: de timer, varmepumpen laver varmt vand, rummer mindre rumvarme
            busy = None
            try:
                await self._dhw_plan(s, hh, now)
                bz = (self.dhw.get(sid) or {}).get("busy") or {}
                if bz:
                    busy = [float(bz.get(h.ts, 0.0)) for h in hh]
            except Exception:  # noqa: BLE001 – varmt vand må aldrig vælte varmeplanen
                _LOGGER.exception("%s: planen for varmt vand fejlede", s.name)
            plan_kw = {"past_q": past_q, "boost": boost, "boost_hours": boost_h, "red_allowance": self.setting(CONF_RED_ALLOWANCE),
                       "economy": self.economy_for(s), "comfort": offset, "flow_margin": fm, "red_spans": self.red_spans,
                       "running": running, "priority": self.priority(), "flow_raise_free": raise_free,
                       **({"flow_raise_max": raise_max} if raise_max is not None else {}), **({"busy": busy} if busy else {})}
            # Husets behov lige nu (til opvarmningens loft: dækker trinnets effekt ikke behovet, bestemmer rummene selv)
            if hours:
                hs["need_kw"] = round(max(0.0, (model.heat_loss_w_k * (target - hours[0].t_out) - model.gains_w) / 1000), 2)
            # Opvarmningen: i økonomi holdes varmepumpen i sit rolige område – så regner planen også kun med den effekt
            # (varmen spredes over flere timer og bliver senere færdig). Balance og komfort regner med det, den kan yde.
            lv = self._lift_levels(s) if low_cap is not None else None
            eco_kw = _num(((lv or {}).get("economy") or {}).get("kw"))
            prio = self.priority()
            model_e = (replace(model, p_max=max(model.p_min, eco_kw))
                       if eco_kw and eco_kw < model.p_max - 0.05 and not boost else None)
            use = model_e if model_e is not None and prio == "economy" else model
            pause = int(self.setting(CONF_MAX_PAUSE))

            def _mk(m: SourceModel, pr: str) -> Any:
                return partial(make_plan, hh, m, rooms, target, pause, label=_clock, **{**plan_kw, "priority": pr})

            # Planens input gemmes (kun i hukommelsen) til diagnostikken, så planen kan genkøres uden for huset
            self.plan_inputs[sid] = (hh, use, rooms, target, {**plan_kw, "max_pause": pause})
            p = await self.hass.async_add_executor_job(_mk(use, prio))
            try:
                self._compare_update(s, model, target)
            except Exception:  # noqa: BLE001 – oversigten må aldrig vælte planen
                _LOGGER.debug("%s: oversigten mod jævn drift kunne ikke regnes", s.name, exc_info=True)
            if model_e is not None:
                # De tre trins valg til visning: økonomi regnet med sin egen (rolige) effekt, de to andre med den fulde
                if prio == "economy":
                    p.choices = merge_choices(p, await self.hass.async_add_executor_job(_mk(model, "balance")))
                else:
                    p.choices = merge_choices(await self.hass.async_add_executor_job(_mk(model_e, "economy")), p)
            if low_cap is not None:
                k = float(p.flow_raise or 0.0)
                hs["low_raise"] = k
                for x in p.hours:
                    if x.get("heat_kw") and x.get("flow") is not None:
                        # varmepumpen kører søgningens mål (+ planens forvarmning) i varmetimerne
                        x["flow"] = float(round(min(low_cap + k, hs.get("low_top") or hs["low_loft"])))
                p.reason += (f" – søger laveste fremløb: planen regner med {low_cap:.0f} °C (loft {hs['low_loft']:.0f} °C)"
                             + (f"; forvarmer +{k:.0f} °C, fordi {low_cap:.0f} °C i flere timer ikke holder rummene" if k else ""))
                if use is model_e:
                    p.reason += (f" – økonomi: varmepumpen holdes i sit rolige område (ca. {eco_kw:.1f} kW), så planen regner "
                                 f"kun med den effekt")
            elif sid:
                (self.air.get(f"hydro:{sid}") or {}).pop("low_raise", None)
            if hs.get("ice_hold"):
                p.reason += " – isvagt: lamelfladen bliver ikke ren efter afrimningerne, så fremløbet hæves ikke over loftet, før ydelsen er normal igen"
            fz = [x["frost"] for x in p.hours if x.get("heat_kw") and x.get("frost")]
            if fz and min(fz) < 0.995:
                p.reason += (f" – rim: i de koldeste varmetimer får huset {round((1 - min(fz)) * 100)} % mindre af den målte varme end i "
                             f"gennemsnit (afrimningerne tager varme fra gulvvandet) – planen regner med det")
            p.reason += wind_note(p.hours)
            p.reason += sun_note(p.hours)
            p.reason += flow_cap_note(p.hours, p.warnings, model.p_max)
            if (eco := self.economy_for(s)) > 0:
                p.reason += f" – økonomi: rummene må gå {eco:.1f} °C under gulvet"
            # Log: det planlagte for timen (første plan i timen) og rummenes forudsigelse – til »i går« og »!«
            log = self.plan_log.setdefault(sid, {})
            if p.hours and p.hours[0]["ts"] == h0 and str(h0) not in log:
                x = p.hours[0]
                log[str(h0)] = {"p": x["heat_kw"], "e": round(x["heat_kw"] / x["cop"], 2) if x["cop"] else 0.0,
                                "pr": x["price"], "b": x["blocked"], "f": x["flow"]}
            for k in [k for k in log if int(k) < h0 - 3 * 86400]:
                del log[k]
            # Forudsigelse for alle rum: varmekildens rum med planens varme, luft-luft-kilders rum med
            # samme tilførsel som de seneste 24 timer (de har ingen plan endnu)
            fc_all = simulate_rooms(show, hours, [x["heat_kw"] for x in p.hours], past_q) if show else {}
            measured: dict[str, tuple[dict[int, float], str]] = {r.name: (recent_q, "målt varme") for r in show}
            for s2 in self.sources.values():
                if s2.kind == SOURCE_HYDRONIC:
                    continue
                # Luft-luft-kildens rum: forudsigelsen med dens egen plan (lavet ovenfor)
                ap = air_plans.get(s2.sid) or {}
                air = list(ap.get("rooms") or [])
                if air:
                    fc_all.update({x.name: ap["plan"]["rooms"][x.name] for x in air if x.name in ap["plan"]["rooms"]})
                    rq2 = ap.get("rq") or {}
                    for x in air:
                        measured[x.name] = (rq2, "målt varme" if s2.eid(CONF_HEAT) else "målt el")
                    show += air
            # Rum med holdt temperatur forudsiges og planlægges, men logges og tjekkes ikke (startpunktet er ikke målt nu)
            held = sorted({r.name for r in show if r.held})
            if fc_all and str(h0) not in self.fc_log:
                self.fc_log[str(h0)] = {name: v[:8] for name, v in fc_all.items() if name not in held}
                self.fc_log[str(h0)]["_t0"] = {r.name: round(r.t_now, 2) for r in show if not r.held}
            for k in [k for k in self.fc_log if int(k) < h0 - 8 * 3600]:
                del self.fc_log[k]
            checks: dict[str, dict[str, Any]] = {}
            old_fc = self.fc_log.get(str(h0 - 6 * 3600)) or {}
            t0s = old_fc.get("_t0") or {}
            h6 = [PlanHour(ts=h0 - (6 - k) * 3600, price=0.0, t_out=recent_out.get(h0 - (6 - k) * 3600, t_now if t_now is not None else 0.0))
                  for k in range(6)]
            for r in show:
                f = old_fc.get(r.name) or []
                if len(f) > 5 and not r.held:
                    exp, basis = f[5], "planens varme"
                    rq, label = measured.get(r.name) or ({}, "")
                    if r.name in t0s and rq and all(h.ts in rq and h.ts - 6 * 3600 in rq for h in h6):
                        # Samme rummodel, men med det kilden faktisk gav: tjekker modellen, også når planen ikke blev fulgt.
                        # Naborum regnes med deres forløb de seneste 6 timer (fra temperaturen dengang til nu), ikke med
                        # temperaturen nu i alle seks timer (0.45.0)
                        nbs6: list[tuple[Any, ...]] = []
                        for nb in r.neighbours:
                            t_then = t0s.get(nb[2]) if len(nb) > 2 and nb[2] else None
                            if t_then is not None:
                                t_then = float(t_then)
                                nbs6.append((nb[0], t_then, None, [t_then + (nb[1] - t_then) * (j + 1) / 6 for j in range(6)]))
                            else:
                                nbs6.append((nb[0], nb[1]))
                        exp = simulate_rooms([replace(r, t_now=float(t0s[r.name]), neighbours=nbs6)], h6, [rq[h.ts] for h in h6],
                                             [rq[h.ts - 6 * 3600] for h in h6])[r.name][5]
                        basis = label
                    dev = round(r.t_now - exp, 2)
                    # Afvigelse først ud over 2 × rummets ærlige præcision: margenens loft på 0,6 gælder planen, ikke tjekket
                    hit, lim = max(0.15, r.margin), round(max(0.3, 2 * r.margin, 2 * r.accuracy), 2)
                    checks[r.name] = {"ventet": exp, "ventet_med_plan": f[5], "grundlag": basis, "målt": round(r.t_now, 2), "afvigelse": dev,
                                      "grænse": lim, "status": "ramt" if abs(dev) <= hit else ("over" if dev > 0 else "under"), "flag": abs(dev) > lim}
            self.rooms_check = checks
            self._keep_fc(h0, fc_all)
            if cold:
                note = (f"koldere end det kalibrerede område ({coldest:.0f} °C mod {cold_lim:.0f} °C) – "
                        f"planen er forsigtig (+{caution:.0f} % varmetab)")
                p.warnings.append(note)
                p.reason += " – " + note
            if safety:
                p.warnings.append("nødplan uden priser: flad pris, rummene holdes over komfortgulvet")
                p.reason = "Nødplan uden priser: " + p.reason
            plans[sid] = {"hours": p.hours, "rooms": fc_all, "rooms_planned": [r.name for r in rooms], "cautious": cold, "safety": safety,
                          "vind": self.wind_info, "sol": self.sun_info,
                          "rooms_band": {r.name: round(r.margin, 2) for r in show}, "demand_kwh": p.demand_kwh, "heat_kwh": p.heat_kwh,
                          "el_kwh": p.el_kwh, "cost_kr": p.cost_kr, "reason": p.reason, "warnings": p.warnings,
                          "problems": p.problems, "target": round(target, 1), "rooms_skipped": skipped,
                          "rooms_held": sorted({r.name for r in show if r.held and not r.estimated}),
                          "rooms_estimated": {r.name: {"forudsagt": round(r.t_now, 2), "sidste_måling": _ts_local_iso(float(e["since"])),
                                                       "minutter": round((now - float(e["since"])) / 60), "usikkerhed": round(r.margin, 2)}
                                              for r in show if r.estimated
                                              for e in [next((x for x in self.estimates.values() if x["name"] == r.name), None)] if e},
                          "boost": boost_on, "boost_until": boost_note,
                          "boost_delta": boost, "red_allowance": self.setting(CONF_RED_ALLOWANCE), "economy": self.economy_for(s),
                          "preload_window": p.preload, "flow_boost": fb if fb["k"] or fb["rooms"] else None, "flow_raise": p.flow_raise or None, "max_pause": int(self.setting(CONF_MAX_PAUSE)), "comfort_offset": offset,
                          "priority": self.priority(), "choices": p.choices}
            hst = self.air.setdefault(f"hydro:{sid}", {})
            try:
                # Kompressoren kører siden … (fra historikken – en genstart nulstiller last_changed, så COP ellers skjules)
                hst["comp_since"] = await get_instance(self.hass).async_add_executor_job(self._comp_on_since_sync, s)
                hst["comp_checked"] = time.time()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Kompressorens starttid kunne ikke læses", exc_info=True)
            if sid not in self._short_checked:
                # Én gang efter opstart: er den senest lærte korte kørsel stadig en kort kørsel efter den gældende
                # klassifikation? (en ny version kan dømme anderledes – fx skiftet til varmt vand fra 0.25.1)
                try:
                    if hst.get("short_last") and (seen := _num(hst.get("short_seen"))):
                        if await get_instance(self.hass).async_add_executor_job(self._short_valid_sync, s, seen) is False:
                            self._short_undo(s, hst)
                    self._short_checked.add(sid)
                except Exception:  # noqa: BLE001 – prøves igen ved næste planlægning
                    _LOGGER.debug("Tjek af den seneste korte kørsel fejlede", exc_info=True)
            await self._control_hydro(s, p.hours, now, h0)
            try:
                await self._dhw_apply(s, now)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("%s: styringen af varmt vand fejlede", s.name)
        self.plans = plans
        today = dt_util.now().date().isoformat()
        for sid, pl in plans.items():
            if (src := self.sources.get(sid)) is not None:
                try:
                    vs = self.air.setdefault(f"varsel:{sid}", {})
                    if vs.get("base_day") != today:
                        # Det sædvanlige regnes én gang i døgnet (langtidsstatistik, timernes laveste)
                        vs["base"] = await get_instance(self.hass).async_add_executor_job(self._room_base_sync, src)
                        vs["base_day"] = today
                except Exception:  # noqa: BLE001 – en besked må aldrig vælte planlægningen
                    _LOGGER.debug("%s: det sædvanlige kunne ikke regnes", src.name, exc_info=True)
        try:
            self._red_day_msg(plans, now)  # først: døgnets besked markerer sine rum, så der ikke følger en nødbesked
            self._varsel_all(plans, now)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Besked forud kunne ikke laves", exc_info=True)
        self._flag_missing(now, out_flag)
        if len(hours) < 6:
            missing.append("for få timer med pris")
        # P2: andel af dagens kvarterer med en frisk plan med alle input
        day = dt_util.now().date().isoformat()
        ps = self.plan_stats if self.plan_stats.get("day") == day else {"day": day, "fresh": 0, "start": now}
        if not missing:
            ps["fresh"] = ps.get("fresh", 0) + 1
        start = max(float(ps.get("start", now)), dt_util.start_of_local_day().timestamp())
        ps["pct"] = round(min(100.0, 100.0 * ps["fresh"] / (int((now - start) // 900) + 1)), 1)
        self.plan_stats = ps
        self.plan_meta = {"updated": now, "inputs_ok": not missing, "missing": missing, "horizon_h": len(hours),
                          "blocked_known": bool(blocks), "fresh_pct_today": ps["pct"], "safety": safety, "price_hold": price_hold}
        self.store.async_delay_save(self._data, 600)
        self._notify()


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
        return (f" – vind: op til +{round((mx['loss'] - 1) * 100)} % varmetab {_clock(mx['ts'])} ({mx.get('wind', 0):.0f} m/s) "
                "– planen regner med det")
    if 1 - mn["loss"] >= WIND_NOTE_MIN:
        return f" – stille vejr: ned til −{round((1 - mn['loss']) * 100)} % varmetab – planen regner med det"
    return ""


def sun_note(hours: list[dict[str, Any]]) -> str:
    """Planens begrundelse om solen: husets gratis varme fra solen i planens timer i forhold til normalen (mindst SUN_NOTE_KWH)."""
    tot = sum(x.get("sun_kw") or 0.0 for x in hours)
    if tot >= SUN_NOTE_KWH:
        return f" – sol: ca. {tot:.1f} kWh varme mere fra solen end normalt – planen regner med det"
    if tot <= -SUN_NOTE_KWH:
        return f" – overskyet: ca. {-tot:.1f} kWh varme mindre fra solen end normalt – planen regner med det"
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

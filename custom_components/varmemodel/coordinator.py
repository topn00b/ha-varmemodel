"""Huset: opsamling og natlig kalibrering for alle varmekilder og rum."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
import logging
import math
import time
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

from . import aggregate as agg, ledger
from .air_runtime import AirControl
from .board import Board
from .calibration import plan_cop, plan_curve, wind_terms
from .changelog import ChangeLog, setting_names
from .common import (
    EST_MARGIN_MAX,
    HOLD_S,
    ONOFF_RETRY_S,
    ONOFF_VERIFY_S,
    PLAN_FAIL_MSG_S,
    SOURCE_FIELDS,
    STARTUP_GRACE_S,
    START_INPUT_WAIT_S,
    STORE_VERSION,
    SourceState,
    _band_txt,
    _clock,
    _clock_hm,
    _day_base,
    _dk_txt,
    _hhmm,
    _k_txt,
    _lvl,
    _next_replan,
    _num,
    _ts,
    _ts_local_iso,
    after_red,
    comp_stops,
    day_health,
    flow_cap_note,
    learn_start_k,
    emergency_hours,
    over_cap_quarters,
    partial_hour,
    quarter_block_counts,
    quarter_counts,
    quarter_starts,
    spans_from_quarters,
    start_flow,
    start_k_from_log,
    sun_note,
    usual_margin,
    wind_note,
)
from .const import (
    AIR_ECONOMY,
    AIR_PRIORITY,
    BACKFILL_DAYS,
    BLOCK_QUARTERS_MIN,
    CALIBRATION_HOUR,
    CALIBRATION_MINUTE,
    ARCHIVE_OVERLAP_DAYS,
    CALIB_VERSION,
    COLLECT_KEEP_DAYS,
    CONF_BLOCK_CODES,
    CONF_BLOCK_ENTITY,
    CONF_BLOCK_NOW_ENTITY,
    CONF_BLOCK_QUARTERS_ENTITY,
    CONF_BOOST_DELTA,
    CONF_BOOST_ENTITY,
    CONF_BOOST_HOURS,
    CONF_COLD_CAUTION,
    CONF_COMFORT_OFFSET,
    CONF_COMPRESSOR,
    CONF_DEFROST,
    CONF_DHW,
    CONF_DHW_BOOST,
    CONF_DHW_HEATER,
    CONF_DHW_TEMP,
    CONF_ECONOMY,
    CONF_ELECTRICITY,
    CONF_EL_POWER,
    CONF_FLOW,
    CONF_FLOW_RATE,
    CONF_FLOW_TARGET,
    CONF_GROUND_TEMP,
    CONF_HEAT,
    CONF_INDOOR,
    CONF_LEGACY_IDS,
    CONF_LOOP_PUMP,
    CONF_LOOP_PUMP_SWITCH,
    CONF_LOOP_RETURN,
    CONF_LOOP_SUPPLY,
    CONF_MAX_PAUSE,
    CONF_MEASURES_CALENDAR,
    CONF_MIGRATED_SOURCE,
    CONF_ONOFF_FALLBACK,
    CONF_ONOFF_TARGET,
    CONF_OUTDOOR,
    CONF_PLANT_LOSS,
    CONF_PLANT_ROOM,
    CONF_PRICE_ATTR,
    CONF_PRICE_ENTITY,
    CONF_PUMP_RUNNING,
    CONF_DEAR_ALLOWANCE,
    CONF_RED_ALLOWANCE,
    CONF_ROOM_ALWAYS_OPEN,
    CONF_ROOM_EXTRA_SOURCES,
    CONF_ROOM_HUMIDITY,
    CONF_ROOM_IN_PLAN,
    CONF_ROOM_MAX,
    CONF_ROOM_MIN,
    CONF_ROOM_MIN_ENTITY,
    CONF_ROOM_NAME,
    CONF_ROOM_NEIGHBOURS,
    CONF_ROOM_SOURCE,
    CONF_ROOM_TEMP,
    CONF_ROOM_THERMOSTAT,
    CONF_ROOM_VALVE,
    CONF_ROOM_WEIGHT,
    CONF_SOURCE_NAME,
    CONF_SOURCE_TYPE,
    CONF_WEATHER,
    DEFAULT_GROUND_TEMP,
    DEFAULT_PLANT_LOSS,
    DHW_HEATER_SETTINGS,
    DHW_SETTINGS,
    DOMAIN,
    FLOOR_HIST_H,
    FULL_FLOW_K,
    HISTORY_DAYS,
    HYDRO_SWITCH,
    IM_COLD,
    LEARN_IGNORE_WORDS,
    LOOP_PUMP_FLOW_MIN,
    MODE_CALIBRATED,
    PLAN_HORIZON_H,
    PRIORITY,
    PRIORITY_DEFAULT,
    RED_BLOCKS,
    SETTINGS,
    SOFT_FLOOR,
    SOFT_START,
    SOURCE_HYDRONIC,
    SUBENTRY_ROOM,
    SUBENTRY_SOURCE,
    THERMO_SWITCH,
    VARSEL_DAYS,
)
from .derived import Derived
from .dhw_control import DhwControl
from .history import compare as hist_compare, nights as hist_nights, open_shares, steady_flows, typical_flows
from .house_control import THERMO_MARGIN_K, HouseControl
from .house_settings import HouseSettings
from .hydro_control import HydroControl
from .inputs import blocked_hours, build_hours, hourly_forecast, hourly_prices, hourly_sun, hourly_wind, quarter_prices
from .learning import Learning
from .messages import Messages
from .planner import (
    FLOW_LOW_OPEN_S,
    FLOW_MAX as FLOW_MAX_C,
    PRIORITIES,
    PlanHour,
    PlanRoom,
    SourceModel,
    bias_step,
    estimate_room,
    floor_state,
    flow_boost_step,
    hour_left,
    make_plan,
    merge_choices,
    simulate_rooms,
)
from .pricing import Pricing
from .stats import Stats
from .watch import Watch
from .weather import Weather
from .zones import keep_days, parse_schedule, schedule_string, zone_codes

_LOGGER = logging.getLogger(__name__)


class VarmemodelCoordinator(HouseControl, HouseSettings, Pricing, Weather, Learning, Stats, Board, Messages, DhwControl, HydroControl, AirControl,
                            Derived, Watch, ChangeLog):
    """Huset: varmekilder, rum, opsamlede timer og de godkendte tal."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        # 0.84.0: de ældre opsamlede timer og portioner i en fil for sig (se ``ARCHIVE_OVERLAP_DAYS``)
        self.archive: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.arkiv")
        self._archived = 0
        self.collected: dict[str, dict[str, Any]] = {}  # husets timer: vejr, udluftning, telestater
        self.sources: dict[str, SourceState] = {}
        self.runs: list[dict[str, Any]] = []
        self.rooms: dict[str, dict[str, Any]] = {}
        self.room_heat: dict[str, dict[str, Any]] = {}
        self.mode: str = MODE_CALIBRATED
        self.status: str = "waiting"
        self.status_note: str = ""
        self.waiting: list[dict[str, Any]] = []  # tal og sol, der endnu ikke er lært, og hvornår de ventes (0.48.0)
        self._room_t: dict[int, dict[str, float | None]] = {}
        self.outdoor_backup: dict[str, dict[str, Any]] = {}  # supplerende udefølere: forskel, spredning og timer brugt (0.85.0)
        self.plans: dict[str, dict[str, Any]] = {}
        self.plan_inputs: dict[str, tuple] = {}  # seneste input til planen pr. vandbåren kilde (til diagnostikken)
        self.air_plan_inputs: dict[str, tuple] = {}  # … og pr. luft-luft-kilde (0.71.0)
        self.plan_meta: dict[str, Any] = {"updated": None, "inputs_ok": False, "missing": ["ikke planlagt endnu"]}
        self.settings: dict[str, float] = {}
        self.plan_log: dict[str, dict[str, dict[str, Any]]] = {}  # kilde -> timens start -> det planlagte ved timens start
        self.fc_log: dict[str, dict[str, list[float]]] = {}  # timens start -> rum -> forudsigelse lavet da
        self.ledger: dict[str, Any] = ledger.new()  # måletavlens lager (0.90.0): bestilt, leveret, målt og forudsagt time for time
        self.board_view: dict[str, Any] | None = None  # måletavlen til visning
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
        self.emergency_h: set[int] = set()  # nødtimerne (timens start): blokerede timer efter den længste tid uden varme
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
        self.pulse: dict[str, dict[str, Any]] = {}  # føler -> hvor længe den plejer at tie, og om den er tavs nu (0.97.0)
        self._skip_spans: list[tuple[float, float]] = []
        self.changes: list[dict[str, Any]] = []  # ændringsloggen: indstillinger og udgaver (0.99.0)
        self.change_rows: list[dict[str, Any]] = []  # … og deres før/efter, samlet pr. dato og varmekilde
        self._settings_seen: dict[str, Any] = {}
        self._names: dict[str, str] = {}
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

    def _own_uid(self, s: SourceState, key: str) -> str:
        """Det unikke id for en af Varmemodels egne entiteter på en varmekilde (kilden fra version 1 beholdt sine)."""
        return f"{self.entry.entry_id}_{key}" if s.legacy_ids else f"{self.entry.entry_id}_{s.sid}_{key}"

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
                 "thermostat": s.data.get(CONF_ROOM_THERMOSTAT) or self._auto_thermo.get(s.data[CONF_ROOM_TEMP]), "subentry_id": sid,
                 "humidity": s.data.get(CONF_ROOM_HUMIDITY)}
                for sid, s in subs
            ]
        return [{"key": e, "name": None, "valve": None, "always_open": False, "weight": 1.0, "min_entity": None, "min": None, "max": None,
                 "in_plan": True, "neighbours": [], "source": None, "extra_sources": [], "thermostat": None, "subentry_id": None,
                 "humidity": None}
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
        rumtermostat, der også melder sin aktuator), er det rummets termostat – så den ikke skal vælges i opsætningen.

        0.71.1: rummets temperatur- og fugtføler tæller på samme måde. Et rum, hvor telestaten er taget af (kredsen står altid
        åben), har stadig sin termostat – den skal have sit mål skrevet som de andre, så den viser, om rummet kalder på varme
        (brugeren 6/12-2026: »hvis den har en termostat man kan sætte, så skal den sættes«). Via følerne findes kun
        termostater til rum ved en vandbåren kilde, og en varmekildes egen klimaentitet er aldrig et rums termostat."""
        out: dict[str, str] = {}
        try:
            reg = er.async_get(self.hass)

            def climates(vals: Any) -> set[str]:
                return {x for v in vals for x in (v if isinstance(v, (list, tuple)) else [v]) if isinstance(x, str) and x.startswith("climate.")}

            own = climates(self.conf.values())
            for sub in self.entry.subentries.values():
                if sub.subentry_type != SUBENTRY_ROOM:
                    own |= climates(sub.data.values())
            for sub in self.entry.subentries.values():
                d = sub.data
                if sub.subentry_type != SUBENTRY_ROOM or d.get(CONF_ROOM_THERMOSTAT):
                    continue
                src = self.sources.get(d.get(CONF_ROOM_SOURCE))
                if src is None and (d.get(CONF_ROOM_VALVE) or d.get(CONF_ROOM_ALWAYS_OPEN)):
                    src = self.hydronic
                via_sensor = [d.get(CONF_ROOM_TEMP), d.get(CONF_ROOM_HUMIDITY)] if src is not None and src.kind == SOURCE_HYDRONIC else []
                for eid, skip in [(d.get(CONF_ROOM_VALVE), set())] + [(x, own) for x in via_sensor]:
                    ent = reg.async_get(eid) if eid else None
                    if ent is None or not ent.device_id:
                        continue
                    cl = [x.entity_id for x in er.async_entries_for_device(reg, ent.device_id)
                          if x.domain == "climate" and not x.disabled_by and x.entity_id not in skip]
                    if len(cl) == 1:
                        out[d[CONF_ROOM_TEMP]] = cl[0]
                        break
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
        self.ledger = ledger.tidy(data.get("ledger"))
        self.yesterday = data.get("yesterday", {})
        self.measures = data.get("measures", [])
        self.commands = data.get("commands", {})
        self.air = data.get("air", {})
        # De sidst regnede historiktal (gulvkredsen, kredsenes åbne-andel, nætterne, ændringerne, rummenes varmekald) vises straks
        # efter en genstart, til de er regnet forfra (0.53.1 – før manglede afsnittene i kortet de første minutter)
        self.history_view = dict(self.air.get("history_view") or {})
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
        self.waiting = data.get("waiting") or []
        self.last_known = data.get("last_known", {})
        self.pulse = data.get("pulse") or {}
        self._names = await self.hass.async_add_executor_job(setting_names)
        self._settings_seen = dict(self.settings)
        self.changes = data.get("changes") or []
        self._note_version(data.get("sw_seen") or data.get("sw"))
        if data and "changes" not in data:
            self._unsubs.append(async_call_later(self.hass, 240, self.seed_changes))
        for sid, s in self.sources.items():
            s.load((data.get("sources") or {}).get(sid, {}))
        try:
            old = await self.archive.async_load() or {}
        except Exception:  # noqa: BLE001 – et ulæseligt arkiv må ikke stoppe integrationen: de nyeste timer er i lageret
            _LOGGER.exception("Arkivet med de ældre opsamlede timer kunne ikke læses")
            old = {}
        for k, v in (old.get("collected") or {}).items():
            self.collected.setdefault(k, v)
        for sid, s in self.sources.items():
            o = (old.get("sources") or {}).get(sid) or {}
            for k, v in (o.get("collected") or {}).items():
                s.collected.setdefault(k, v)
            for k, v in (o.get("slots") or {}).items():
                s.slots.setdefault(k, v)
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
                                    s.eid(CONF_LOOP_SUPPLY), s.eid(CONF_LOOP_RETURN), s.eid(CONF_LOOP_PUMP), s.eid(CONF_LOOP_PUMP_SWITCH)) if e})
        if hyd_ids:
            # Opstart, afrimning og stop: skriv fremløbsmålet straks (før varmepumpen genstarter) – ikke først ved næste kvarter
            self._unsubs.append(async_track_state_change_event(self.hass, hyd_ids, self._on_hydro_state))
        onoff_ids = sorted({e for s in self.sources.values() if s.kind == SOURCE_HYDRONIC
                            for e in (s.conf.get(CONF_ONOFF_TARGET), s.conf.get(CONF_ONOFF_FALLBACK),
                                      # gulvkredsens pumpe følger kompressoren (0.57.0)
                                      s.eid(CONF_COMPRESSOR) if s.eid(CONF_LOOP_PUMP_SWITCH) else None,
                                      s.eid(CONF_PUMP_RUNNING) if s.eid(CONF_LOOP_PUMP_SWITCH) else None) if e})
        if onoff_ids:
            # Varmepumpen tænder/slukker: termostater og cirkulation (0.47.0)
            self._unsubs.append(async_track_state_change_event(self.hass, onoff_ids, self._on_onoff))
        flow_ids = sorted({e for s in self.sources.values() if s.eid(CONF_LOOP_PUMP_SWITCH) and (e := s.eid(CONF_FLOW_RATE))})
        if flow_ids:
            # Flow i varmepumpen: gulvkredsens pumpe tændes straks – ikke om 35 s (0.57.3)
            self._unsubs.append(async_track_state_change_event(self.hass, flow_ids, self._on_hp_flow))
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
            # Seneste kalibrerings status og tekst gælder stadig (0.48.0: »delvis – 9 af 10 tal …« forsvandt ved en genstart)
            if self.runs and self.runs[-1].get("status") in ("ok", "partial", "insufficient", "frozen"):
                self.status, self.status_note = self.runs[-1]["status"], self.runs[-1].get("note") or ""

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

    def _archive_data(self, now: float) -> dict[str, Any]:
        """De opsamlede timer og portioner, der er ældre end det daglige lagers døgn – de gemmes for sig og slettes aldrig."""
        cut = now - COLLECT_KEEP_DAYS * 86400
        old = lambda d: {k: v for k, v in d.items() if int(k) < cut}  # noqa: E731
        return {"collected": old(self.collected),
                "sources": {sid: {"collected": old(s.collected), "slots": old(s.slots)} for sid, s in self.sources.items()}}

    async def async_save_archive(self) -> None:
        """Skriv arkivet, når der er kommet timer til (ved kalibreringen – ikke ved hver gemning)."""
        data = self._archive_data(time.time())
        n = len(data["collected"]) + sum(len(x["collected"]) + len(x["slots"]) for x in data["sources"].values())
        if n and n != self._archived and not self._stopped:
            await self.archive.async_save(data)
            self._archived = n

    def _data(self) -> dict[str, Any]:
        # de ældste timer ligger i arkivet (med nogle døgns overlap, så intet tabes mellem to skrivninger af det)
        cut = time.time() - (COLLECT_KEEP_DAYS + ARCHIVE_OVERLAP_DAYS) * 86400
        new = lambda d: {k: v for k, v in d.items() if int(k) >= cut}  # noqa: E731
        return {"collected": new(self.collected),
                "sources": {sid: {**s.as_store(), "collected": new(s.collected), "slots": new(s.slots)} for sid, s in self.sources.items()},
                "runs": self.runs[-30:], "mode": self.mode, "calib_version": CALIB_VERSION, "sw": getattr(self, "_sw_cal", getattr(self, "_sw", "")),
                "rooms": self.rooms, "room_heat": self.room_heat, "settings": self.settings, "plan_log": self.plan_log,
                "fc_log": self.fc_log, "ledger": self.ledger, "yesterday": self.yesterday, "measures": self.measures,
                "commands": self.commands, "plan_stats": self.plan_stats, "last_known": self.last_known, "pulse": self.pulse, "air": self.air,
                "changes": self.changes, "sw_seen": getattr(self, "_sw", ""),
                "plant_week": self.plant_week, "waiting": self.waiting}

    async def _save(self, force: bool = False) -> None:
        if self._stopped and not force:
            return
        self._note_settings()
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
            await self.async_dhw_flow_backfill()  # den seneste varmtvandskørsel, til Varmemodel selv har set en (0.53.1)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Den seneste varmtvandskørsel kunne ikke læses fra historikken")
        try:
            await self.async_history()
        except Exception:  # noqa: BLE001 – historikken må aldrig vælte resten
            _LOGGER.exception("Historikken kunne ikke regnes")

    async def async_history(self) -> None:
        srcs = [s for s in self.sources.values() if s.kind == SOURCE_HYDRONIC and s.eid(CONF_HEAT)
                and s.eid(CONF_LOOP_SUPPLY) and s.eid(CONF_LOOP_RETURN)]
        airs = [s for s in self.sources.values() if s.kind != SOURCE_HYDRONIC and self.air_climate(s)]
        if not srcs and not airs:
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
        for s in airs:
            # Rummenes varmekald på luft-luft-kilden (0.49.0): samme regning som kredsenes åbne-andel, uden telestater
            try:
                view[s.sid] = {"kald": await get_instance(self.hass).async_add_executor_job(self._air_calls_sync, s)}
            except Exception:  # noqa: BLE001 – en visning må aldrig vælte resten
                _LOGGER.debug("%s: rummenes varmekald kunne ikke regnes", s.name, exc_info=True)
        self.history_view = view
        self.air["history_view"] = view  # gemmes, så kortet har tallene med det samme efter næste genstart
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
        if pe := s.eid(CONF_LOOP_PUMP) or s.eid(CONF_LOOP_PUMP_SWITCH):
            a = max(start, end - timedelta(days=BACKFILL_DAYS))
            res = history.get_significant_states(self.hass, a, end, [pe], include_start_time_state=True, significant_changes_only=False)
            ch = [(x.last_changed.timestamp(), x.state == "on") for x in res.get(pe, []) if isinstance(x, State)
                  and x.state not in ("unknown", "unavailable")]
            pump_min = agg.minutes_per_hour(agg.intervals(ch, end.timestamp()), a.timestamp(), end.timestamp())
        ign = [(e["ts"], max(e["til"], e["ts"] + 3600)) for e in events if e["ignorer"]]
        valves = [(r["key"], r["name"] or r["key"]) for r in rooms if r.get("valve")]
        hrows, room_t, q_h, t_out, vmin = [], {}, {}, {}, {}
        hu = self.heat_factor(s)
        for ts in sorted(rows):
            r = rows[ts]

            def val(eid: str | None, fld: str) -> float | None:
                return _num((r.get(eid) or {}).get(fld)) if eid else None

            sc = s.collected.get(str(ts), {})
            v = (self.collected.get(str(ts), {}) or {}).get("v") or {}
            room_t[ts] = {k: val(k, "mean") for k in room_ids}
            # varmemålerens varme i timernes enhed (0.71.0, ``heat_factor``) – flowet regnes mod rørfølernes temperaturer
            qm = val(heat, "change")
            q_h[ts], t_out[ts], vmin[ts] = (None if qm is None else qm * hu), val(outdoor, "mean"), v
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
        # Varmemodels egne målinger (0.53.0): varmen af flow × ΔT lægges sammen mindst hvert 5. min., og udluftningsrådet
        for s in self.sources.values():
            if s.kind == SOURCE_HYDRONIC and s.eid(CONF_FLOW_RATE):
                self.heat_tick(s)
        try:
            self.airing_tick()
        except Exception:  # noqa: BLE001 – et råd må ikke vælte resten
            _LOGGER.exception("Udluftningsrådet fejlede")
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
    def _on_hp_flow(self, event: Any) -> None:
        """Flowet gennem varmepumpen ændrede sig: har den flow, og står gulvkredsens pumpe, tændes den med det samme."""
        if self._stopped:
            return
        eid = event.data.get("entity_id")
        for s in self.sources.values():
            if s.eid(CONF_FLOW_RATE) != eid or not (sw := s.eid(CONF_LOOP_PUMP_SWITCH)):
                continue
            f = self.hp_flow(s)
            ps = self.hass.states.get(sw)
            if f is not None and f > LOOP_PUMP_FLOW_MIN and ps is not None and ps.state == "off":
                self.hass.async_create_task(self._pump_apply(s))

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
        await self.async_ledger_hours()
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
        """Så langt kildens rum må gå under gulvet (°C) i røde timer – kun på økonomi (0.45.0). En luft-luft-kilde kan have sit
        eget tal (etagen har sine egne vilkår); ellers gælder husets. På balance og komfort er det 0: dér gælder kun tallet for
        røde timer. Mens der må varmes, gælder gulvet (0.49.2, se ``planner.allowance``)."""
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

    async def async_set_mode(self, mode: str) -> None:
        self.mode = mode
        await self._save()
        self._notify()

    # ------------------------------------------------------------ rum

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
        # Et ventilationsrum (0.77.0): koblingen til luften ved enheden er ikke rummodellens gennemsnit over uger, men døren,
        # som den har stået de seneste timer, plus det, ventilationen lægger til med den hastighed, den kører med nu
        vent = self.vent_coupling(s, r["name"] or r["key"]) if s.kind != SOURCE_HYDRONIC else None
        for nb_name, nb in (ex.get("neighbours") or {}).items():
            nb_eid = next((n for n in r.get("neighbours") or [] if self._label(n) == nb_name), None)
            if (tn := self._nb_value(nb_eid)) is not None:
                # Er naboen selv et rum, følger dens temperatur med i forudsigelsen: i samme simulering via navnet, ellers
                # via dens seneste forudsigelse (en anden varmekildes plan). En anden føler (fx et uopvarmet rum uden model) står fast
                is_room = any(rc["key"] == nb_eid for rc in self.rooms_cfg)
                per = float(nb.get("per_h_k") or 0.0)
                per_h: list[float] | None = None
                if vent is not None and nb_eid == vent[0]:
                    door = max(0.0, per + vent[1])
                    per = door + vent[2]
                    # (0.78.1) ventilationens hastighed time for time (nattens og dagens grænse) – kun når den ikke er ens
                    if len(set(vent[3])) > 1:
                        per_h = [round(door + x, 5) for x in vent[3]]
                nbs.append((per, tn, nb_name if is_room else None, self._nb_series(nb_name) if is_room else None, *([per_h] if per_h else [])))
        acc = max(float(ex.get("accuracy_6h_k") or 0.3), float(ex.get("validated_6h_k") or 0.0))
        # Usikkerhed = rummodellens afprøvede præcision over 6 timer (data som de er; mindst 0,1 °C for følerens opløsning)
        margin = max(0.1, acc)
        if est is not None:
            # Uden måling vokser usikkerheden: + rummets præcision for hver 6 timer ud over de første 6, højst 1 °C
            blind_h = (time.time() - float(est["since"])) / 3600
            margin = max(margin, min(EST_MARGIN_MAX, margin + acc * max(0.0, blind_h / 6 - 1)))
        sun_k, sun_mean, sun_free = self.room_sun(ex)
        wind_k, wind_mean = wind_terms(ex, _num(fitd.get("value")))
        # Rummets skævhed (0.61.0): rettes løbende for rum ved den vandbårne kilde (se tjekket i planen)
        b6 = _num(((self.air.get("bias") or {}).get(r["name"] or r["key"]) or {}).get("b")) if s.kind == SOURCE_HYDRONIC else None
        share = self._room_share(r, s)
        shuts = bool(r.get("valve") and not r.get("always_open"))  # en rigtig telestat/termostat, der kan lukke kredsen
        band_top = (t_min + self.setting(CONF_COMFORT_OFFSET)) if s.kind == SOURCE_HYDRONIC and t_min > -50 else None
        return PlanRoom(
            weight=float(r.get("weight") or 1.0) if share else None,
            name=r["name"] or r["key"], t_now=t_room, t_min=t_min,
            heat_now=float(src.get("now") or 0.0), heat_delayed=float(src.get("delayed") or 0.0),
            run_per_h=float(src.get("run") or 0.0), wind_k=wind_k, wind_mean=wind_mean,
            out_gain=float(src.get("out_gain") or 0.0), out_ref=float(src.get("out_ref") or 0.0),
            cool_per_hk=float(fitd["value"]) / 20, free_per_h=float(ex.get("free_heat_k_per_day") or 0.0) / 24 + sun_free,
            sun_per_h=sun_k, sun_mean=sun_mean, bias_per_h=(b6 or 0.0) / 6,
            margin=margin, accuracy=acc, neighbours=nbs, held=held, estimated=est is not None,
            t_max=_num(r.get("max")) if r.get("max") is not None else None,
            # Kredsene (kun vandbårne rum med målt andel af kildens varme): et rum med en rigtig telestat/termostat lukker
            # kredsen ved det, termostaten står på, mens der varmes; »altid åben« får sin del hele tiden. Over gulv + bånd er
            # rummet varmt nok (0.68.0): er kredsen åben, kommer varmen alligevel, men rummet tæller ikke som et, der mangler
            # den, når planen afgør, om varmepumpen skal køre (prioriteten afgør, hvor meget af varmen der skal mangles)
            share=share, t_close=self._close_temp(r, s, t_min) if share and shuts and band_top is not None else None,
            t_full=band_top if share else None,
        )

    def _close_temp(self, r: dict[str, Any], s: SourceState, t_min: float) -> float:
        """Temperaturen, hvor rummets telestat lukker kredsen, mens varmepumpen varmer. Stiller Varmemodel termostaterne, står
        de på gulv + bånd + margen (``thermostat_target`` – telestaten er kun sikkerheden); ellers gælder termostatens eget
        mål. Ukendt: gulv + bånd."""
        top = t_min + self.setting(CONF_COMFORT_OFFSET)
        eid = r.get("thermostat")
        if eid and self.settings.get(f"{s.sid}.{THERMO_SWITCH}"):
            return top + THERMO_MARGIN_K
        st = self.hass.states.get(eid) if eid else None
        sp = _num(st.attributes.get("temperature")) if st is not None else None
        return sp if sp is not None and sp > t_min else top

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
        hu = self.heat_factor(s) if s.eid(CONF_HEAT) else 1.0  # varmemålerens varme i timernes enhed (0.71.0)
        for x in stats.get(heat, []):
            if (v := _num(x.get("change"))) is not None:
                b = int(_ts(x["start"]))
                dhw = ((s.collected.get(str(b // 3600 * 3600)) or {}).get("dhw") or 0.0) if s.eid(CONF_HEAT) else 0.0
                q[b] = max(v, 0.0) * (1 - min(dhw, 60.0) / 60) * hu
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

    # ------------------------------------------------------------ planlægning

    def written_today(self, s: SourceState) -> int:
        """Skrivninger til varmepumpen i dag – det, der faktisk er sendt (fremløbsmål og tænd/sluk, eller luft-luft-pumpens
        setpunkt og blæser), ikke antallet af ændringer i anbefalingen (0.45.0: kortet viste 8, hvor der var sendt 30)."""
        day = dt_util.now().date().isoformat()
        if s.kind == SOURCE_HYDRONIC:
            fl, hs = self.air.get(f"flow:{s.sid}") or {}, self.air.get(f"hydro:{s.sid}") or {}
            return int((fl.get("writes") or 0) if fl.get("day") == day else 0) + int((hs.get("flips") or 0) if hs.get("day") == day else 0)
        a = self.air.get(s.sid) or {}
        return int(a.get("writes") or 0) if a.get("wday") == day else 0

    def _room_base_sync(self, s: SourceState) -> dict[str, float]:
        """Det sædvanlige pr. rum: margen over gulvet på en almindelig dårlig dag de seneste VARSEL_DAYS døgn (VARSEL_PCT-
        fraktilen af døgnenes laveste time, fra langtidsstatistikken) – en dyk, der sker hver uge, er ikke en nyhed."""
        # Alle kildens rum med et gulv – også dem uden for planen, som kilden varmer for: planen kan melde dem alle (0.97.0)
        rooms = [r for r in self.rooms_cfg if self.room_source(r) is s and r.get("key") and self.room_floor(r) is not None]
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
                t = t if isinstance(t, (int, float)) else t.timestamp()
                if self.not_learned(r["key"], t):
                    continue  # føleren var tavs: tallet er ikke en måling
                d = dt_util.as_local(dt_util.utc_from_timestamp(t)).date().isoformat()
                days[d] = min(days.get(d, v), v)
            if (b := usual_margin(list(days.values()), floor)) is not None:
                out[r["name"] or r["key"]] = b
        return out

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

    def _state_num(self, eid: str | None) -> float | None:
        if not eid:
            return None
        st = self.hass.states.get(eid)
        return _num(st.state) if st and not self.quiet_now(eid) else None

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
        hu = self.heat_factor(s) if s.eid(CONF_HEAT) else 1.0  # varmemålerens varme i timernes enhed (0.71.0)
        for h in list(q):
            dhw = ((s.collected.get(str(h)) or {}).get("dhw") or 0.0) if s.eid(CONF_HEAT) else 0.0
            q[h] = max(q[h], 0.0) * (1 - min(dhw, 60.0) / 60) * hu
        # 0.62.0: rørfølernes varme (uden varmt vand), hvor timen er opsamlet – den samme varme, rummodellerne lærer af
        for h in range(int(start) // 3600 * 3600, int(end), 3600):
            if (qp := _num((s.collected.get(str(h)) or {}).get("qp"))) is not None:
                q[h] = max(qp, 0.0)
        return q, {h: sum(v) / len(v) for h, v in tsum.items()}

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
        await self.pulse_round(now)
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
                # Kender listen kun resten af døgnet, gælder zonerne fra det hele – de huskes hen over en genstart (0.100.2)
                self.zone_codes = keep_days(zc, parse_schedule(self.air.get("zones")) or self.zone_codes, self._local_day)
                self.air["zones"] = schedule_string(self.zone_codes)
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
        # Nødtimer (0.91.0): blokeringens længde tælles hen over »nu« – de forløbne timer fra lageret (og de røde kvarterer).
        # Grænsen er husets ene tal for »længst uden varme« (0.91.1): det samme, som bryder lange pauser i frie timer
        past_b = {int(t) for t, row in (self.ledger.get("h") or {}).items()
                  if int(t) < h0 and any((x or {}).get("b") for x in (row.get("s") or {}).values())}
        past_b |= {k for k, c in quarter_counts({q for q in self._red_q if q < h0}).items() if c >= 4}
        self.emergency_h = emergency_hours(past_b | {h.ts for h in hours if h.blocked}, self.setting(CONF_MAX_PAUSE))
        for h in hours:
            h.emergency = h.blocked and h.ts in self.emergency_h
        for h in hours:  # timens farve (0.81.0): på økonomi købes varmen i de grønne timer
            h.zone = self.zone_codes.get(h.ts, "")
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

            # Én varmeenhed (0.71.0): planens varme er timernes (rørfølernes, når kilden har dem). Er COP-modellen lært i den
            # enhed (0.76.0, ``cop_plan``), bruges den, som den er; ellers er den lært af varmemålerens varme og omregnes med
            # forholdet mellem de to, så planens el står i den målte enhed
            in_plan = (a.get("cop_plan") or {}).get("value") is not None and bool(((a.get("cop_plan") or {}).get("extra") or {}).get("knots"))
            st_extra = (a.get("cop_plan" if in_plan else "cop_steady") or {}).get("extra") or {}
            # Planen regner med stabil COP; det målte tab ved opstart og afrimning (%, kun et tab – aldrig en gevinst) trækkes fra
            lf = 1 - min(max(v("cop_loss", 0.0), 0.0), 30.0) / 100
            hu = 1.0 if in_plan else self.heat_factor(s)
            model = SourceModel(
                heat_loss_w_k=v("heat_loss", 90.0),
                # Varmecentralens tab til jorden lægges til husets behov som negativ gratis varme
                gains_w=float(((a.get("heat_loss") or {}).get("extra") or {}).get("gains_w") or 0.0) - self._plant_loss_w(),
                p_max=v("max_power", 6.0), p_min=min(v("min_power", 2.0), v("max_power", 6.0) * 0.8),
                # COP efter ude, fremløb og effekt, som huset har målt den – effekten som en kurve over el-effekten (0.76.0)
                cop=plan_cop(st_extra, lf, hu), cop_curve=plan_curve(st_extra, lf, hu),
                # Gulvets typiske afgivelse (median) – 25 %-fraktilen gav et urealistisk højt fremløb
                emission_kw_k=float(((a.get("emission") or {}).get("extra") or {}).get("median") or v("emission", 0.25)),
                flow_c0=v("flow_learned", 34.0),
                flow_slope=float(((a.get("flow_learned") or {}).get("extra") or {}).get("slope", -0.6)),
                frost=tuple(self._frost_points(s)),
                # Gulvet som lager (0.70.0): lært af husets egne timer – uden det regnes fremløbet som i ligevægt
                floor=(lambda fx: (float(fx["c"]), float(fx["h"]), float(fx["kp"]))
                       if all(_num(fx.get(k)) and float(fx[k]) > 0 for k in ("c", "h", "kp")) else None)(
                           (a.get("floor") or {}).get("extra") or {}),
                # Hvad en start koster i el (0.75.0): husets egen måling – uden den gælder planens faste startpris
                start_kwh=_num((a.get("start_loss") or {}).get("value")),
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
            # (0.49.2: økonomiens tal trækkes ikke fra – det gælder kun i røde timer, og dér står rummenes grænser i planen)
            target = (sum(mins) / len(mins) + offset) if mins else 20.5
            # Gulvet afgiver varmen fra de seneste 6 timer med forsinkelse: den målte varme går med i forudsigelsen
            try:
                recent_q, recent_out = await get_instance(self.hass).async_add_executor_job(
                    self._recent_sync, s, h0 - FLOOR_HIST_H * 3600, h0)
            except Exception:  # noqa: BLE001 – uden statistik regnes som før uden de seneste timers varme
                recent_q, recent_out = {}, {}
            past_q = [recent_q.get(h0 - k * 3600, 0.0) for k in range(6, 0, -1)]
            # Gulvets temperatur over rummet nu (0.70.0): regnet af de seneste to døgns varme – planens fremløb følger den
            floor_x = (round(floor_state([recent_q.get(h0 - k * 3600, 0.0) for k in range(FLOOR_HIST_H, 0, -1)], model.floor), 2)
                       if model.floor is not None and recent_q else None)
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
            cmd_on = bool((self.commands.get(sid) or {}).get("on"))
            running = cmd_on or (comp_st is not None and comp_st.state == "on")
            # (0.98.0) … og står den stille, er kun resten af den igangværende time tilbage til ny varme
            since_on = (_num(self.commands[sid].get("since_onoff")) if cmd_on else comp_st.last_changed.timestamp()) if running else None
            hp = [replace(hh[0], left=hour_left(now, h0, since_on)), *hh[1:]] if hh and hh[0].ts == h0 else hh
            # Varmt vand planlægges først: de timer, varmepumpen laver varmt vand, rummer mindre rumvarme
            busy = None
            try:
                await self._dhw_plan(s, hh, now)
                bz = (self.dhw.get(sid) or {}).get("busy") or {}
                if bz:
                    busy = [float(bz.get(h.ts, 0.0)) for h in hh]
            except Exception:  # noqa: BLE001 – varmt vand må aldrig vælte varmeplanen
                _LOGGER.exception("%s: planen for varmt vand fejlede", s.name)
            # Blokerede timer, hvor der må varmes for at holde rummene på balance og komfort – ikke over prisloftet (0.48.0)
            cap_h = {int(x // 3600 * 3600) for x in self.over_cap_q}
            # flow_top: varmepumpens eget maksimum – er kun en del af gulvet åbent, kan den køre, så længe den del kan tage
            # dens laveste effekt ved det fremløb (0.68.0)
            plan_kw = {"past_q": past_q, "boost": boost, "boost_hours": boost_h, "red_allowance": self.setting(CONF_RED_ALLOWANCE),
                       "flow_top": self._flow_max(s),
                       "hold_hours": [h.ts for h in hh if h.blocked and h.ts not in cap_h],
                       "economy": self.economy_for(s), "dear": self.setting(CONF_DEAR_ALLOWANCE), "comfort": offset, "flow_margin": fm, "red_spans": self.red_spans,
                       "running": running, "priority": self.priority(), "flow_raise_free": raise_free,
                       **({"flow_raise_max": raise_max} if raise_max is not None else {}), **({"busy": busy} if busy else {}),
                       **({"floor_x": floor_x} if floor_x is not None else {})}
            # Husets behov lige nu (til opvarmningens loft: dækker trinnets effekt ikke behovet, bestemmer rummene selv)
            if hours:
                hs["need_kw"] = round(max(0.0, (model.heat_loss_w_k * (target - hours[0].t_out) - model.gains_w) / 1000), 2)
            # Opvarmningen: i økonomi holdes varmepumpen i sit rolige område – så regner planen også kun med den effekt
            # (varmen spredes over flere timer og bliver senere færdig). Balance og komfort regner med det, den kan yde.
            lv = self._lift_levels(s) if low_cap is not None else None
            eco_kw = _num(((lv or {}).get("economy") or {}).get("kw"))
            prio = self.priority()
            calm = bool(eco_kw and eco_kw < model.p_max - 0.05 and not boost)
            pause = int(self.setting(CONF_MAX_PAUSE))
            # Økonomi og effekt (0.70.0): planen lægges med den rolige effekt som loft og prøver så selv, om mere effekt i
            # billigere timer er billigere (``make_plan``: calm_kw). Under isvagten holdes varmepumpen i det rolige område.
            # ``full_prev``: valget fra sidste plan, så planen ikke skifter frem og tilbage om småpenge
            m_eco = model
            if calm and hs.get("ice_hold"):
                m_eco = replace(model, p_max=max(model.p_min, eco_kw))
            elif calm:
                plan_kw["calm_kw"] = eco_kw
            eco_prev = prio == "economy" and bool(hs.get("eco_full"))

            def _mk(pr: str) -> Any:
                return partial(make_plan, hp, m_eco if pr == "economy" else model, rooms, target, pause, label=_clock,
                               **{**plan_kw, "priority": pr, "full_prev": eco_prev and pr == prio})

            # Planens input gemmes (kun i hukommelsen) til diagnostikken, så planen kan genkøres uden for huset
            self.plan_inputs[sid] = (hp, m_eco if prio == "economy" else model, rooms, target,
                                     {**plan_kw, "max_pause": pause, "full_prev": eco_prev})
            p = await self.hass.async_add_executor_job(_mk(prio))
            if prio == "economy" and p.power is not None:
                hs["eco_full"] = p.power.get("valg") == "fuld"
            else:
                hs.pop("eco_full", None)
            try:
                self._compare_update(s, model, target)
            except Exception:  # noqa: BLE001 – oversigten må aldrig vælte planen
                _LOGGER.debug("%s: oversigten mod jævn drift kunne ikke regnes", s.name, exc_info=True)
            if calm:
                # De tre trins valg til visning: økonomi regnet med sin egen (rolige) effekt, de to andre med den fulde –
                # hver med sit eget trin (0.68.0: trinene afgør også, hvor meget af varmen der skal gå til rum, som mangler den)
                alt = {pr: p if pr == prio else await self.hass.async_add_executor_job(_mk(pr)) for pr in PRIORITIES}
                p.choices = merge_choices(alt["economy"], alt["balance"], alt["comfort"])
            if low_cap is not None:
                k = float(p.flow_raise or 0.0)
                hs["low_raise"] = k
                for x in p.hours:
                    if x.get("heat_kw") and x.get("flow") is not None:
                        # varmepumpen kører søgningens mål (+ planens forvarmning) i varmetimerne
                        f_low = float(round(min(low_cap + k, hs.get("low_top") or hs["low_loft"])))
                        # … men er kun en del af gulvet åbent, tager den del først varmepumpens laveste effekt ved planens
                        # (højere) fremløb: så gælder det (0.68.0). Det samme i en time, hvor planen på økonomi har valgt mere
                        # end den rolige effekt, fordi det er billigere (0.70.0): fremløbet følger effekten – med én grad
                        # at gå på, så det er løftet over returen (planens effekt), der bestemmer, ikke målet
                        if x.get("fuld"):
                            x["flow"] = max(f_low, min(self._flow_max(s), float(math.ceil(x["flow"] - 1e-6)) + FULL_FLOW_K))
                        else:
                            x["flow"] = max(f_low, float(math.ceil(x["flow"] - 1e-6))) if x.get("åben") else f_low
                p.reason += (f" – søger laveste fremløb: planen regner med {low_cap:.0f} °C (loft {hs['low_loft']:.0f} °C)"
                             + (f"; forvarmer +{k:.0f} °C, fordi {low_cap:.0f} °C i flere timer ikke holder rummene" if k else ""))
                if calm and prio == "economy" and p.power is None:
                    # uden gulvets lager-tal kan høj effekt ikke prissættes ærligt: den rolige effekt gælder
                    p.reason += (f" – økonomi: varmepumpen holdes i sit rolige område (ca. {eco_kw:.1f} kW), så planen regner "
                                 f"kun med den effekt")
            elif sid:
                (self.air.get(f"hydro:{sid}") or {}).pop("low_raise", None)
            if hs.get("ice_hold"):
                p.reason += " – isvagt: lamelfladen bliver ikke ren efter afrimningerne, så fremløbet hæves ikke over loftet, før ydelsen er normal igen"
            fz = [x["frost"] for x in p.hours if x.get("heat_kw") and x.get("frost")]
            if fz and min(fz) < 0.995:
                p.reason += (f" – rim: i de koldeste varmetimer får huset {round((1 - min(fz)) * 100)} % mindre af den målte varme end i "
                             f"gennemsnit, fordi afrimningerne tager varme fra gulvvandet (planen regner med det)")
            p.reason += wind_note(p.hours)
            p.reason += sun_note(p.hours)
            p.reason += flow_cap_note(p.hours, p.warnings, model.p_max)
            if (eco := self.economy_for(s)) > 0:
                p.reason += f" – økonomi: i røde timer må rummene gå {eco:.1f} °C under gulvet"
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
            hyd_names = {x.name for x in show}  # kildens egne rum (luft-luft-rummene lægges til nedenfor)
            fc_all = simulate_rooms(show, hours, [x["heat_kw"] for x in p.hours], past_q,
                                    [boost if i < boost_h else 0.0 for i in range(len(hours))] if boost else None) if show else {}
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
            # Samme rummodel, men med det kilden faktisk gav: tjekker modellen, også når planen ikke blev fulgt. Naborum regnes
            # med deres forløb de seneste 6 timer (fra temperaturen dengang til nu), ikke med temperaturen nu i alle seks
            # timer (0.45.0)
            six: dict[str, tuple[PlanRoom, list[float], list[float], str]] = {}
            for r in show:
                rq, label = measured.get(r.name) or ({}, "")
                if (len(old_fc.get(r.name) or []) > 5 and not r.held and r.name in t0s and rq
                        and all(h.ts in rq and h.ts - 6 * 3600 in rq for h in h6)):
                    nbs6: list[tuple[Any, ...]] = []
                    for nb in r.neighbours:
                        t_then = t0s.get(nb[2]) if len(nb) > 2 and nb[2] else None
                        if t_then is not None:
                            t_then = float(t_then)
                            nbs6.append((nb[0], t_then, None, [t_then + (nb[1] - t_then) * (j + 1) / 6 for j in range(6)]))
                        else:
                            nbs6.append((nb[0], nb[1]))
                    six[r.name] = (replace(r, t_now=float(t0s[r.name]), neighbours=nbs6), [rq[h.ts] for h in h6],
                                   [rq[h.ts - 6 * 3600] for h in h6], label)
            # Kildens egne rum regnes sammen, så kredsene er med som i planen (0.68.0): står nogle telestater lukket, får de åbne
            # kredse mere. Regnet rum for rum ville den forskel ende i rummenes skævhed – og blive talt to gange i planen
            own6 = [x for name, x in six.items() if name in hyd_names]
            joint = simulate_rooms([x[0] for x in own6], h6, own6[0][1], own6[0][2]) if own6 else {}
            joint_raw = (simulate_rooms([replace(x[0], bias_per_h=0.0) for x in own6], h6, own6[0][1], own6[0][2])
                         if any(x[0].bias_per_h for x in own6) else joint)
            for r in show:
                f = old_fc.get(r.name) or []
                if len(f) > 5 and not r.held:
                    exp, basis = f[5], "planens varme"
                    if r.name in joint:
                        exp, basis = joint[r.name][5], six[r.name][3]
                        # Skævheden (0.61.0): målt − modellen uden rettelsen, med den varme kilden gav – én gang i timen
                        bst = self.air.setdefault("bias", {}).setdefault(r.name, {"b": 0.0, "n": 0})
                        if bst.get("h") != h0:
                            bst.update(b=bias_step(float(bst.get("b") or 0.0), r.t_now - joint_raw[r.name][5]),
                                       n=int(bst.get("n") or 0) + 1, h=h0)
                    elif r.name in six:
                        r6, q6, qp6, basis = six[r.name]
                        exp = simulate_rooms([r6], h6, q6, qp6)[r.name][5]
                    dev = round(r.t_now - exp, 2)
                    # Afvigelse først ud over 2 × rummets ærlige præcision: margenens loft på 0,6 gælder planen, ikke tjekket
                    hit, lim = max(0.15, r.margin), round(max(0.3, 2 * r.margin, 2 * r.accuracy), 2)
                    checks[r.name] = {"ventet": exp, "ventet_med_plan": f[5], "grundlag": basis, "målt": round(r.t_now, 2), "afvigelse": dev,
                                      **({"skævhed": round(r.bias_per_h * 6, 2)} if r.bias_per_h else {}),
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
                          "priority": self.priority(), "choices": p.choices, "power": p.power,
                          "floor": ({"x": floor_x, "c": model.floor[0], "h": model.floor[1], "kp": model.floor[2]}
                                    if model.floor is not None and floor_x is not None else None)}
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
            self._emergency_msg(plans)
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
        self.ledger_round(now, h0)  # måletavlens lager: rundens øjebliksbillede (ændrer ingen styring)
        self.store.async_delay_save(self._data, 600)
        self._notify()

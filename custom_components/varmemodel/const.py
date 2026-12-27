"""Konstanter for Varmemodel."""

from __future__ import annotations

DOMAIN = "varmemodel"

CONF_NAME = "name"
CONF_HEAT = "heat_energy"
CONF_ELECTRICITY = "electricity_energy"
CONF_ELECTRICITY_BACKUP = "electricity_backup"  # supplerende/ældre elmåler, bruges hvor hovedmåleren mangler data
CONF_OUTDOOR = "outdoor_temp"
CONF_INDOOR = "indoor_temps"
# Supplerende udefølere (0.85.0): ældre følere, der har timestatistik fra før husets udeføler. Timer uden udeføleren får
# deres temperatur + den middelforskel, der er målt i de fælles timer; den føler, der følger udeføleren bedst, går forrest
CONF_OUTDOOR_BACKUP = "outdoor_temp_backup"
OUTDOOR_BACKUP_MIN_HOURS = 168  # så mange fælles timer kræves, før en supplerende føler bruges
CONF_FLOW = "flow_temp"
CONF_RETURN = "return_temp"
CONF_COMPRESSOR = "compressor"
CONF_DEFROST = "defrost"
CONF_LOOP_SUPPLY = "loop_supply_temp"  # gulvkredsens fremløb ved fordeleren (valgfri) – til gulvenes neutrale retur
CONF_LOOP_RETURN = "loop_return_temp"  # gulvkredsens retur ved fordeleren (valgfri)
CONF_LOOP_PUMP = "loop_pump"  # gulvkredsens pumpe kører (valgfri)
CONF_LOOP_PUMP_SWITCH = "loop_pump_switch"  # valgfri: kontakten, der tænder gulvkredsens pumpe – Varmemodel styrer den (0.57.0)
CONF_LOOP_METER_FLOW = "loop_meter_flow"  # valgfri: varmemålerens flow i gulvkredsen (L/min, L/h eller m³/h) – 0.57.0
CONF_LOOP_METER_POWER = "loop_meter_power"  # valgfri: varmemålerens effekt i gulvkredsen (kW eller W) – 0.57.0
CONF_LOOP_METER_SUPPLY = "loop_meter_supply_temp"  # valgfri: varmemålerens fremløbstemperatur i gulvkredsen – 0.57.1
CONF_LOOP_METER_RETURN = "loop_meter_return_temp"  # valgfri: varmemålerens returtemperatur i gulvkredsen – 0.57.1
CONF_LOOP_METER_VOLUME = "loop_meter_volume"  # valgfri: varmemålerens volumentæller (m³ eller L) – varmen regnes af litrene mellem to telegrammer (0.64.0)
CONF_LOOP_METER_ENERGY = "loop_meter_energy"  # valgfri: varmemålerens energitæller (kWh) – døgnets kontrol af den regnede varme (0.64.0)
CONF_LOOP_METER_DT = "loop_meter_dt"  # valgfri: varmemålerens ΔT (K, fx 0,01 K) – mere præcis end fremløb − retur i hele grader (0.64.0)
LOOP_PUMP_FLOW_MIN = 6.0  # L/min: over dette har varmepumpen flow (LG melder 5,0 uden flow) – gulvkredsens pumpe tændes straks (0.57.3)
LOOP_PUMP_RUN_ON_S = 600  # gulvkredsens pumpe kører så længe efter, kompressoren stoppede (restvarmen ud i gulvet)
LOOP_PUMP_SETTLE_S = 10  # så længe løber vandet højst videre, efter gulvkredsens pumpe stoppede (målt: i ro efter 4–6 s) (0.100.4)
LOOP_PUMP_SETTLE_MAX_S = 60  # derefter gælder det flow, der står, også hvis det blev målt lige efter stoppet (måleren melder kun ændringer)
LOOP_METER_FRESH_S = 900  # en varmemålers måling er gyldig så længe (en trådløs måler sender typisk hvert 2.–5. min.)
CONF_PIPE_HP_OUT = "pipe_hp_out"  # valgfri rørføler: vandet ud af varmepumpen, før T-stykket/bufferen (0.51.0)
CONF_PIPE_HP_IN = "pipe_hp_in"  # valgfri rørføler: vandet tilbage ind i varmepumpen (0.51.0)
CONF_FLOW_RATE = "flow_rate"  # valgfri: vandets flow gennem varmepumpen (L/min, L/h eller m³/h) – så regner Varmemodel varmen selv (0.53.0)
CONF_PUMP_RUNNING = "pump_running"  # valgfri: varmepumpens cirkulationspumpe kører (on/off) – uden den: flowet alene
CONF_DHW = "dhw"
CONF_DHW_TEMP = "dhw_temp"  # varmtvandstankens temperatur (°C) – med den lærer Varmemodel tanken og lægger en plan for varmt vand
CONF_DHW_SWITCH = "dhw_switch"  # varmt vand til/fra på varmepumpen (til sammenligning med planen)
CONF_DHW_TARGET = "dhw_target"  # varmt vands måltemperatur på varmepumpen (til sammenligning og til varmepumpens startgrænse)
CONF_DHW_BOOST = "dhw_boost"  # »bad nu«: varmt vand til »højt« med det samme, også i en blokeret time
CONF_DHW_HEATER = "dhw_heater"  # valgfri: elpatronen i tanken kører (binær føler) – en opvarmning kan være elpatronen alene (0.47.0)
CONF_DHW_HEATER_POWER = "dhw_heater_power"  # valgfri: elpatronens effekt (W); uden den regnes med »Elpatronens effekt«
CONF_WATER_METER = "water_meter"  # valgfri: husets vandmåler (tæller op) – tankens tab læres kun, mens den står stille (0.56.0)
CONF_DHW_FALLBACK = "dhw_fallback"  # reserve for varmt vand til/fra og mål (fx producentens sky, når den primære er lokal)
DHW_CONTROL = "dhw_control"  # kontakt: Varmemodel styrer varmt vand (fra = kun anbefaling)
DHW_PRIORITY = "dhw_priority"  # varmt vands egen prioritet: økonomi – balance – komfort
DHW_TIMES = (("dhw_use_start", "00:00"), ("dhw_use_end", "00:00"))  # brugstiden: fra–til (ens = hele døgnet / det lærte)
DHW_MAX_WRITES = 48  # sikring mod en løbsk løkke: højst så mange skrivninger til varmt vand pr. døgn
# Efter varmepumpens egen opvarmning (0.44.3): stiger tanken stadig mod målet (fx en elpatron, der tager toppen over
# varmepumpens egen grænse), er opvarmningen stadig i gang og får lov at køre færdig
DHW_FINISH_GAP = 0.25  # så tæt på målet er opvarmningen færdig (°C)
DHW_FINISH_RISE = 0.3  # tanken skal stige mindst så meget mellem to tjek for at tælle som »stiger« (°C)
DHW_FINISH_WAIT_S = 360  # uden stigning så længe varmer intet længere
DHW_FINISH_MAX_S = 3600  # og aldrig længere end det efter varmepumpens stop
DHW_FINISH_CHECK_S = 120  # tjek tanken igen så ofte, mens den kører færdig
DHW_FINISH_START_S = 1200  # … og aldrig færdig før så længe efter opvarmningens start: en elpatron kan komme med forsinkelse (0.45.0)
# Vagt på virkningen (0.45.0): varmt vand er slået til, men varmepumpen varmer ikke, og tanken stiger ikke – fx fordi
# varmepumpens egen startgrænse ligger lavere end tanken. Efter DHW_WATCH_S: én besked, og startgrænsen i tankens model
# flyttes ned til det, der er set. En pause efter en opvarmning (varmepumpens egen ventetid) tæller ikke.
DHW_WATCH_S = 1200
DHW_WATCH_AFTER_RUN_S = 3600
# Balance og komfort må varme i en blokeret (rød) periode, når et rum er mere end »må gå under gulvet i røde timer« under
# sit gulv (brugeren 29/11-2026: »økonomi må leve med det, balance må tænde«). Varmen holder, til alle rum er så meget over
# den grænse igen. Aldrig over prisloftet, og aldrig på økonomi (0.46.0)
RED_HOLD_HYST = 0.3
GUARD_DAY_S = 20 * 3600  # kalibreringens værn (±10 %) gælder pr. døgn: flere kalibreringer inden for så længe måles mod den første (0.45.0)
PRICE_REF_START_S = 1200  # de første priser efter en start gemmes først som »kendte« efter så længe (kilden kan mangle tariffer lige efter start)
PRICE_HOLD_S = 1800  # afviger den friske prisliste fra den kendte, holdes de kendte priser højst så længe – så er den nye rigtig (0.45.0)
DHW_GAP_MAX = 20.0  # startgrænsen kan højst læres så langt under målet (°C)
CONF_WINDOW_DAYS = "window_days"
CONF_WEATHER = "weather"

DEFAULT_NAME = "Varmepumpe"
DEFAULT_WINDOW_DAYS = 60
# Rummenes sol med lang historik (0.87.1): er der vejrdata i under halvdelen af rummets timer, men i mindst så mange (halvdelen
# af standardvinduet), læres solen af timerne med vejrdata, og timerne uden får deres eget led i stedet for at blive kasseret
ROOM_SUN_MIN_HOURS = DEFAULT_WINDOW_DAYS * 24 // 2
# Rummenes historik (0.83.0): hvert rum må lære af mere end vinduet, når det forudsiger de seneste døgn bedre (se
# ``calibration.pick_history``). Så langt tilbage læses timestatistikken højst, og så mange døgn holdes ude til afprøvningen
ROOM_HISTORY_DAYS = 1100
ROOM_HOLD_DAYS = 14
COLLECT_KEEP_DAYS = 120  # så mange døgn af de opsamlede timer ligger i det daglige lager – ældre timer flyttes til arkivet
# Arkivet (0.84.0): de opsamlede timer og portioner slettes aldrig. De ældre end COLLECT_KEEP_DAYS gemmes i en fil for sig,
# der kun skrives ved kalibreringen (det daglige lager skrives ofte og skal være lille). De nyeste døgn af arkivets timer
# bliver også liggende i det daglige lager, så intet tabes, hvis arkivet ikke når at blive skrivet
ARCHIVE_OVERLAP_DAYS = 3
CONTROL_HOUR_VERSION = 2  # styringens tal pr. time (``c``): timer med en ældre udgave regnes igen, så langt historikken rækker
BACKFILL_DAYS = 14

MODE_CALIBRATED = "calibrated"
MODE_FROZEN = "frozen"

# Rækkefølge og enheder for kalibreringstallene (nøgle → enhed)
FIT_KEYS: dict[str, str | None] = {
    "heat_loss": "W/K",
    "cop_steady": None,
    "cop_loss": "%",
    "start_loss": "kWh",
    "emission": "kW/K",
    "max_power": "kW",
    "min_power": "kW",
    "flow_learned": "°C",
    "floor": "kWh/K",
    "defrost": None,
    "cooling": "h",
    "wind_effect": "%",
}

# Luft-luft-kildernes kalibreringstal (0.71.0): varme pr. kWh el efter udetemperaturen (% pr. °C)
AIR_FIT_KEYS: dict[str, str | None] = {"out_gain": "%"}

# Vandbårne kilder med rørfølere (0.71.0): rørfølernes varme ÷ varmemålerens – se ``HEAT_UNIT_*``
PIPE_FIT_KEYS: dict[str, str | None] = {"heat_unit": None}

# Én varmeenhed (0.71.0). Timernes varme er rørfølernes, når kilden har dem (0.62.0), mens COP-modellen læres af
# varmemålerens 5-minutters portioner. Måler de to ikke ens, regner planen sin el i den forkerte enhed: i huset bag
# integrationen viste varmemåleren ca. 89 % af rørfølernes varme, og planens el lå tilsvarende ca. 10 % over den målte.
# Forholdet læres af de seneste døgns timer uden varmt vand (dage med brud i målekæden tæller ikke) og omregner COP-modellen
# til timernes enhed, hvor de to mødes: i planen og i døgnets forventede COP. Timer, hvor varmen kun kendes fra
# varmemåleren, omregnes med samme tal – så alt, der læres af timerne, står i én enhed.
HEAT_UNIT_DAYS = 14  # så mange døgn tilbage læres forholdet af
HEAT_UNIT_MIN_HOURS = 24  # så mange fælles timer skal der til …
HEAT_UNIT_MIN_KWH = 20.0  # … med så meget varme (rørfølerne)
HEAT_UNIT_RANGE = (0.7, 1.4)  # uden for det er en af målekæderne forkert – så bruges tallet ikke

# Øges når selve regnemetoden ændres: så regnes tallene forfra uden ±10 %-grænsen
CALIB_VERSION = 5

CALIBRATION_HOUR = 3
CALIBRATION_MINUTE = 17

# Rum (underpunkter)
SUBENTRY_ROOM = "room"
CONF_ROOM_NAME = "name"
CONF_ROOM_TEMP = "temperature"
CONF_ROOM_MIN_ENTITY = "minimum_entity"
CONF_ROOM_MIN = "minimum"
CONF_ROOM_MAX = "maximum"  # loft: luft-luft-planen varmer aldrig rummet over dette
CONF_ROOM_VALVE = "valve"
CONF_ROOM_ALWAYS_OPEN = "always_open"
CONF_ROOM_WEIGHT = "loop_weight"
CONF_ROOM_IN_PLAN = "in_plan"
CONF_ROOM_SOURCE = "heat_source"  # varmekilden som rummets termostat/telestat styrer (underpunkt-id)
CONF_ROOM_EXTRA_SOURCES = "extra_sources"  # andre varmekilder, der også kan varme rummet direkte
CONF_ROOM_NEIGHBOURS = "neighbours"  # nabozoner (temperaturfølere), fx kælder eller trappeopgang

# Varmekilder (underpunkter)
SUBENTRY_SOURCE = "source"
CONF_SOURCE_NAME = "name"
CONF_SOURCE_TYPE = "source_type"
SOURCE_HYDRONIC = "hydronic"  # luft-vand / vandbåren
SOURCE_AIR_AIR = "air_air"  # luft-luft
CONF_UNIT_TEMP = "unit_temp"  # luft-luft: enhedens egen føler (entitet)
CONF_UNIT_TEMP_ATTR = "unit_temp_attribute"
CONF_LEGACY_IDS = "legacy_ids"  # den varmekilde, der kom fra version 1, beholder sine entitets-id'er
CONF_MIGRATED_SOURCE = "migrated_source"

# Felter der hører til en vandbåren varmekilde (flyttes fra huset ved opgradering fra version 1)
HYDRONIC_KEYS = (
    "electricity_energy", "heat_energy", "flow_temp", "return_temp", "compressor", "defrost", "dhw",
)

# Planlægger (huset)
CONF_PRICE_ENTITY = "price_entity"
CONF_PRICE_ATTR = "price_attribute"
CONF_BLOCK_ENTITY = "block_entity"
CONF_BLOCK_CODES = "block_codes"
CONF_BLOCK_NOW_ENTITY = "block_now_entity"  # blokering lige nu (fx et prisloft pr. kvarter) ud over timeplanen
CONF_BLOCK_NOW_STATES = "block_now_states"  # entitetens tilstande, der blokerer (kommasepareret)
DEFAULT_BLOCK_NOW_STATES = "rød, red, r, on"
CONF_BLOCK_QUARTERS_ENTITY = "block_quarters_entity"  # blokerede kvarterer (attribut »kvarterer«: liste af starttider)
CONF_PRICE_CAP_ENTITY = "price_cap_entity"  # prisloftet (tal-hjælper, kr pr. kWh el), som de blokerede kvarterer regnes efter – vises og ændres i fanen
BLOCK_QUARTERS_MIN = 2
# Vind i planen (0.40.0): husets lærte »ekstra varmetab pr. m/s« bruges først, når det er regnet ud af data (15 blokke à 48 t),
# er positivt, højst WIND_MAX_PCT og mindst WIND_MIN_T gange sin usikkerhed. Faktoren pr. time begrænses til WIND_LOSS_RANGE.
WIND_MAX_PCT = 8.0
WIND_MIN_T = 2.0
WIND_LOSS_RANGE = (0.85, 1.25)
WIND_NOTE_MIN = 0.03  # planens begrundelse nævner vinden, når den flytter varmetabet mindst 3 % i en time
# Sol i planen (0.41.0): et rums lærte sol-led (°C pr. time med klar sol) og husets gratis varme ved klar himmel (kW) bruges, når de
# er positive, rimelige (højst SUN_ROOM_MAX / SUN_HOUSE_MAX_KW) og mindst SUN_MIN_T gange deres usikkerhed. Ellers lægges solens
# gennemsnit i rummets gratis varme, så snittet stadig passer. Begrundelsen nævner solen fra SUN_NOTE_KWH kWh varme i planen.
SUN_ROOM_MAX = 1.0
SUN_HOUSE_MAX_KW = 6.0
SUN_MIN_T = 2.0
SUN_NOTE_KWH = 0.5
# Luft-luft i rummodellen (0.43.0): at enheden kører (blæseren flytter varm luft, også på lave trin) er sit eget led ved siden af
# kWh el – ellers ender den varme i rummets »gratis varme«, og rummene forudsiges at holde meget bedre, når enheden er slukket
# (fx i røde perioder). En time tæller som »kørte« med AIR_RUN_KWH kWh el eller mere (delvist under det).
AIR_RUN_KWH = 0.15
# Luft-luft: varme pr. kWh el efter udetemperaturen (0.71.0). En luft-luft-varmepumpe giver mere varme pr. kWh el, jo varmere
# det er ude. Rummodellen ganger derfor kildens el med 1 + tal·(ude − reference), hvor referencen er den udetemperatur, kildens
# el typisk er brugt ved (så rummenes tal pr. kWh el beholder deres betydning). Tallet læres af rummene ved kilden – men kun så
# langt, de er enige: hvert rums skøn vejes med sin usikkerhed (ganget med OUT_GAIN_SE_INFLATE, fordi blokkene overlapper) og
# rummenes indbyrdes uenighed, og det samlede skøn vejes sammen med et fysisk standardtal (OUT_GAIN_PRIOR ± OUT_GAIN_PRIOR_SE
# pr. °C – datablade for luft-luft-varmepumper: COP ca. 3 ved −7 °C og 4,5–5 ved +7 °C). Et rums skøn regnes aldrig sikrere end
# standardtallet (OUT_GAIN_ROOM_SE_MIN: rummets tal kan også dække over andet end udetemperaturen, fx at varmepumpen kører
# på højere trin i kulde) – ét rum kan altså højst tælle det halve. Støj i ét rum kan derfor ikke flytte planen. Faktoren holdes
# inden for OUT_FACTOR_RANGE.
OUT_GAIN_PRIOR = 0.025
OUT_GAIN_PRIOR_SE = 0.01
OUT_GAIN_RANGE = (0.0, 0.05)
OUT_GAIN_SE_INFLATE = 1.5
OUT_GAIN_ROOM_SE_MIN = 0.01
OUT_GAIN_MIN_T = 2.0  # rummets virkning pr. kWh el skal være mindst så mange gange sin usikkerhed, før rummets skøn tæller med
OUT_FACTOR_RANGE = (0.6, 1.5)
OFF_MIN_WINDOWS = 8  # så mange 4-timers vinduer uden varme skal der være, før afprøvningen uden varme vises
# Rummets egen vindfølsomhed (0.43.0): ekstra afkøling (°C/t ved 20 K) pr. m/s – bruges i planen, når den er positiv, højst
# WIND_ROOM_MAX og mindst WIND_ROOM_MIN_T gange usikkerheden
WIND_ROOM_MAX = 0.15
WIND_ROOM_MIN_T = 2.0
WIND_ROOM_COVER = 0.3  # vindens dækning af rummets brugbare blokke, før vindleddet læres (af blokkene med vind)
WIND_ROOM_SHARE = 0.5  # vinden må højst stå for så stor en del af rummets afkøling ved snitvinden
# Historik (0.42.0): gulvkredsens flow, nætterne og før/efter for ændringerne i kalenderen regnes over så mange døgn
HISTORY_DAYS = 21
# En sådan time er delvist fri for vandbårne kilder, når de blokerede kvarterer ligger samlet i den ene ende og mindst så
# mange kvarterer er frie: den frie del bruges som fortsættelse af nabotimen (fx rødt fra 06:30 → varme til 06:30)
PARTIAL_FREE_MIN = 2
LEARN_IGNORE_WORDS = ("ignorer", "ignore")  # kalender-begivenheder med disse ord springes over i læringen (og er ikke tiltag)
AIR_EFF_BACKFILL_DAYS = 14  # stigens virkning pr. trin læres også fra så mange dages historik
AIR_EFF_BF_VERSION = 4  # tilbagefyldningen køres igen automatisk, når metoden ændres (4: powerful for sig, rummenes varme pr. blæser)
AIR_W_BF_VERSION = 2  # forbrug pr. trin fra historikken køres igen, når metoden ændres (1: pr. blæser og setpunkt, 0.52.0; 2: pr. blæser og niveau, 0.89.1)
AIR_EFF_AIRING_DROP = 0.3  # et rum, der falder mere end så mange °C på et kvarter, er luftet ud – kvarteret bruges ikke  # en time med så mange blokerede kvarterer planlægges som blokeret (ellers klippes kørslen over)
# Søg laveste fremløb (»lavest«): hold målet lavt og ændr det stille og roligt efter rummenes margen og tendens
LOW_URGENT_HOLD = 1800  # et rum under gulvet og ikke på vej op: +2 K højst hver halve time
LOW_UP_HOLD = 3600  # et rum på vej under gulvet inden for 3 timer: +1 K højst hver time
LOW_DOWN_HOLD = 7200  # alle rum med god margen og stabile: −1 K højst hver anden time
LOW_DOWN_MARGIN = 0.5  # °C over gulvet, alle rum skal have, før der sænkes
LOW_RESERVE = 0.1  # °C over gulvet, rummet skal holde om 3 timer (målt tendens)
LOW_LEARN_HOLD = 10800  # målet har holdt rummene i 3 timer uden at hæve: lært som laveste fungerende fremløb
# Fremløbet efter erfaring (0.49.0, brugeren 30/11-2026): gulvet viser en ændring efter ca. 3 timer, så målet flyttes ikke frem
# og tilbage inden for en kørsel. Det starter på erfaringen for udetemperaturen og prøver stille og roligt 1 °C mindre
EXP_SETTLE_S = 3 * 3600  # så længe efter en ændring, før rummene siger noget om det nye mål
EXP_TRY_AFTER_S = 6 * 3600  # så mange timers drift skal erfaringen have holdt rummene, før 1 °C mindre prøves
EXP_EVAL_S = 3 * 3600  # så mange timers drift skal en prøve holde rummene (efter EXP_SETTLE_S), før den er den nye erfaring
EXP_FAIL_BLOCK_S = 3 * 86400  # en værdi, der ikke holdt, prøves først igen efter så længe
EXP_UP_AFTER_S = 3600  # et rum under grænsen så længe og ikke på vej op: målet og erfaringen 1 °C op – højst én gang i timen
EXP_UNDER_K = 0.1  # under grænsen = mere end så meget under (følernes opløsning); et bad eller en udluftning når sjældent en time
# Startløft: nogle varmepumper kører lavt flow de første minutter efter kompressorstart (fx fast flow-tilstand), så
# fremløbet skyder over målet + varmepumpens egen margen, og kompressoren stopper efter få minutter. Løftet over returen,
# som starten skal have, læres af de korte kørsler (målet − returen ved kompressorstart + 1 K)
START_PHASE_S = 1200  # et stop inden for så mange sekunder efter kompressorstart er en kort kørsel (opstarten)
START_WAIT_S = 600  # startvagt: så længe efter bestilt varme uden kompressor, før målet hæves (målt: den starter ellers inden for 2 min.)
START_WAIT_STEP_S = 300  # … og så længe mellem hver grad
START_K_MAX = 10.0  # højst så meget lært startløft over returen
START_K_DECAY = 0.25  # en start, der kommer igennem opstarten, sænker det lærte løft så meget (prøver lavere igen)
# Varmemodel bestemmer start og stop – varmepumpens egen termostat skal ikke nå at stoppe kompressoren (start/stop slider)
ANTI_STOP_GAP = 2.0  # stopværn: mens kompressoren kører, holdes målet højst så meget under fremløbet (stop ved ca. målet + 4 °C)
# Delvist åbent gulv (0.68.0): planens fremløb for timen er regnet af kredsenes andele, ikke målt – stopværnet må følge
# fremløbet så meget over det, før varmepumpens egen termostat får lov at stoppe kompressoren
PART_GUARD_K = 3.0
# Økonomi og effekt (0.70.0): i en time, hvor planen har valgt mere end den rolige effekt, står målet så mange °C over planens
# fremløb – så det er løftet over returen (planens effekt), der bestemmer, og ikke målet, når gulvet er lidt varmere end regnet
FULL_FLOW_K = 1.0
FLOOR_HIST_H = 48  # så mange timers varme regnes gulvets temperatur af (gulvets hukommelse er nogle få timer)
DF_VALVE_S = 120  # et stop så kort efter en afrimning er 4-vejsventilens skift – intet rigtigt stop
RESTART_S = 600  # en genstart så kort efter et stop, der ikke tæller (ventilskift, afrimning, varmt vand), er samme kørsel
DHW_SHIFT_S = 120  # et stop højst så længe før varmt vand melder tændt er skiftet til varmt vand – intet rigtigt stop
DHW_AFTER_S = 600  # efter varmt vand er kredsen varm og fremløbet ustabilt: intet opstartsløft eller stopværn så længe
# Besked forud: hændelsen »varmemodel_varsel«, når planen forudser et rum under sin grænse (fx en lang blokering)
EVENT_VARSEL = "varmemodel_varsel"
VARSEL_MIN = 0.2  # varsles, når et rum forudsiges mindst så meget under grænsen
VARSEL_WORSE = 0.5  # og igen, hvis det bliver så meget værre end sidst varslet (planen bliver ofte lidt værre, når horisonten vokser)
VARSEL_COOLDOWN = 6 * 3600  # højst én samlet besked så ofte (brugeren: "2 x 2 beskeder indenfor 30 min – det virker af meget")
VARSEL_URGENT = 3 * 3600  # undtagen et nyt problem, der begynder inden for så kort tid
# Lang rød dag (brugerens regel): over så mange røde timer i et døgn (røde kvarterer / 4 – rød zone og prisloft) er der noget at
# være opmærksom på – én besked pr. døgn, så snart det er kendt. Rum-beskeden er derefter kun en nødbesked (nyt problem snart)
RED_DAY_H = 8.0
VARSEL_CLEAR = 0.1  # under så lidt (eller ikke under) er problemet væk – et nyt varsles igen
# Kun det usædvanlige: rummets sædvanlige laveste (en almindelig dårlig dag de seneste VARSEL_DAYS døgn) – besked kun, når planen
# forudser mindst VARSEL_UNUSUAL °C koldere end det (brugeren: "ikke beskeder hver dag på noget jeg godt ved")
VARSEL_DAYS = 14
VARSEL_UNUSUAL = 0.3
VARSEL_PCT = 0.2  # fraktilen af døgnenes laveste margen over gulvet, der regnes som »sædvanlig dårlig dag«
CONF_MAX_PAUSE = "max_pause"
CONF_COMFORT_OFFSET = "comfort_offset"
CONF_BOOST_ENTITY = "boost_entity"
CONF_BOOST_DELTA = "boost_delta"
PLAN_HORIZON_H = 48
CONF_BOOST_HOURS = "boost_hours"
CONF_RED_ALLOWANCE = "red_allowance"
CONF_ECONOMY = "economy"
CONF_DEAR_ALLOWANCE = "dear_allowance"
CONF_COLD_CAUTION = "cold_caution"
PRIORITY = "priority"  # husets prioritet: økonomi – balance – komfort (valg-entitet; trinnene står i planner.PRIORITIES)
PRIORITY_DEFAULT = "balance"
# Husets kontakter (0.47.0): valg, der hører til huset og ikke til en enkelt varmekilde
RED_BLOCKS = "red_blocks"  # Varmemodels egne røde timer blokerer varmen (»rød = intet kører«); uden: zonerne vises kun
IM_COLD = "im_cold"  # »Jeg fryser« for huset (den vandbårne kilde) – Varmemodels egen kontakt med udløb efter »Jeg fryser gælder højst«
VACATION = "vacation"  # ferie: rummenes gulve sænkes med »Ferie sænker gulvene med« (aldrig under VACATION_FLOOR_MIN)
VACATION_FLOOR_MIN = 10.0
HOUSE_SWITCHES = (RED_BLOCKS, IM_COLD, VACATION)
TIMED_SWITCHES = {IM_COLD: "boost_hours"}  # kontakter, der slår sig selv fra: indstillingen med antal timer
PUMP_TEST = "loop_pump_test"  # pr. vandbåren kilde med pumpekontakt: kør gulvkredsens pumpe nu (test) – slår sig selv fra (0.62.1)
PUMP_OFF_TEST = "loop_pump_off_test"  # pr. vandbåren kilde med pumpekontakt: sluk gulvkredsens pumpe nu (test), også mens varmepumpen kører – slår sig selv fra (0.65.0)
PUMP_TEST_H = 1.0  # testen af gulvkredsens pumpe slår sig selv fra efter så mange timer
BATH_NOW = "bath_now"  # »Bad nu« pr. vandbåren kilde med tankføler – Varmemodels egen kontakt med udløb efter »Bad nu gælder højst«
CONF_ROOM_HUMIDITY = "humidity"  # valgfri: rummets luftfugtighed (%) – til udluftningsrådet (0.53.0)
CONF_ROOM_THERMOSTAT = "thermostat"  # rummets termostat (climate) – Varmemodel sætter den, når »styrer termostaterne« er on
THERMO_SWITCH = "thermostat_control"  # pr. vandbåren kilde: Varmemodel styrer rummenes termostater
CIRC_SWITCH = "circulation_stop"  # pr. vandbåren kilde: cirkulation efter et stop, til gulvet ikke giver mere (så lukkes)
THERMO_MAX_WRITES = 48  # pr. termostat pr. døgn
OPERATING_MODE = "operating_mode"  # husets drift: auto (fyringssæsonen afgør), varme, slukket, køling
OPERATING_MODES = ("auto", "heating", "off", "cooling")
SEASON_DEBOUNCE_S = 24 * 3600  # et skift i fyringssæsonen skal have stået så længe
ROOM_FLOOR = "room_floor"  # rummets eget gulv (0.47.0: Varmemodels tal – før en hjælper i Home Assistant)
ROOM_FLOOR_RANGE = (5.0, 30.0, 0.5)
CONF_NOTIFY = "notify"  # modtagere af Varmemodels beskeder (notify-tjenester, fx notify.mobile_app_telefon) – 0.47.0
CONF_NOTIFY_URL = "notify_url"  # siden beskeden åbner (fx /dashboard-varme)
CONF_MEASURES_CALENDAR = "measures_calendar"
CONF_PLANT_ROOM = "plant_room"
CONF_PLANT_LOSS = "plant_room_loss"
CONF_GROUND_TEMP = "ground_temp"
DEFAULT_PLANT_LOSS = 30.0
DEFAULT_GROUND_TEMP = 9.0
# Planens indstillinger (tal-entiteter): nøgle, min, maks, trin, enhed, standard
SETTINGS = (
    # Længst uden varme (timer, 0 = ingen grænse): en længere pause i frie timer brydes med pausens billigste time – og en
    # blokering, der varer længere, får nødtimer (0.91.1, brugeren 10/12-2026: ét tal, ikke to): kun nok varme til nødgulvet
    ("max_pause", 0, 24, 1, "h", 0),
    ("comfort_offset", 0, 3, 0.5, "°C", 1.0),
    ("boost_delta", 0, 5, 0.5, "°C", 1.0),
    ("boost_hours", 1, 12, 1, "h", 5),
    ("red_allowance", 0, 3, 0.5, "°C", 0.0),
    # Økonomi: i røde timer må rummene gå op til så meget under gulvet (0.49.2: mens der må varmes, gælder gulvet)
    ("economy", 0, 3, 0.25, "°C", 0.0),
    # Økonomi (0.87.0): i dyre timer, hvor der må varmes, må rummene gå så meget under gulvet, mens planen venter på de
    # billige timer. 0 = gulvet holdes i alle timer, hvor der må varmes (0.80.0–0.86.1 brugte tallet for røde timer)
    ("dear_allowance", 0, 3, 0.1, "°C", 0.0),
    # Koldere end varmetabet er målt ved: + så mange % varmetab (og +0,2 °C margen i rummene); 0 = slået fra
    ("cold_caution", 0, 30, 1, "%", 10),
    # Prisloftet (0.47.0: Varmemodels eget tal – før en hjælper i Home Assistant): kvarterer over det er røde; 0 = intet loft
    ("price_cap", 0, 20, 0.05, "kr/kWh", 0.0),
    ("vacation_drop", 0, 10, 0.5, "°C", 5.0),  # ferie: så meget lavere gulve
    ("thermostat_open", 0, 10, 0.5, "°C", 5.0),  # termostaterne åbnes så meget over gulvet, når varmepumpen er slukket
    ("circulation_stop_dt", 0, 2, 0.1, "°C", 0.3),  # cirkulationen er slut, når fordelerens ind − retur er under dette …
    ("circulation_stop_min", 5, 60, 5, "min", 20),  # … så længe
    ("circulation_max_h", 0, 8, 0.5, "h", 4),  # eller når varmepumpen har været slukket så længe (0 = ingen grænse)
    ("season_on_below", 5, 20, 0.5, "°C", 16.0),  # fyringssæson, når døgnets middel i vejrudsigten er under dette …
    ("season_off_above", 5, 25, 0.5, "°C", 18.0),  # … og ingen, når det er over dette (et skift skal stå et døgn)
    # Lavt og jævnt: højst så mange °C over det fremløb, modellen har lært huset bruger ved timens udetemperatur
)

# Varmt vand (tal-entiteter, kun når en vandbåren kilde har en tankføler): brugerens tre temperaturer – alt andet om tanken
# læres af målinger (dhw.learn_tank)
DHW_SETTINGS = (
    ("dhw_min", 25, 55, 0.5, "°C", 40.0),  # mindst: så varm skal tanken være, når en time begynder
    ("dhw_normal", 30, 60, 0.5, "°C", 45.0),  # normalt: målet for en almindelig opvarmning
    ("dhw_high", 35, 65, 0.5, "°C", 50.0),  # højt: »bad nu« (altid) og opfyldning før en lang blokering (ikke på økonomi)
    ("dhw_boost_hours", 1, 12, 1, "h", 3),  # »Bad nu« slår sig selv fra efter så mange timer
)
# Elpatronen (kun når en vandbåren kilde har en elpatron valgt): dens effekt, når der ikke er en effektmåler (en elpatron
# trækker sin mærkeeffekt, så længe den er tændt)
DHW_HEATER_SETTINGS = (("dhw_heater_kw", 0, 10, 0.05, "kW", 3.0),)

# Luft-luft-styring (pr. varmekilde, kun når der er en klimaentitet): tal, valg, tider og kontakten
CONF_CLIMATE = "climate"
CONF_EL_POWER = "el_power"  # luft-luft: eleffekt (W) – til forbrug pr. trin (energimålere er for grove pr. kvarter)
CONF_ASSIST = "assist_fan"  # luft-luft: ventilation der fordeler varmen (til/fra-tilstand)
CONF_ASSIST_SPEED = "assist_fan_speed"  # valgfri: dens hastighed (0 = står)
# De rum, kilden skal varme for (0.78.0 – brugeren 7/12-2026: »en multiple choice dropdown hvor jeg vælger de rum [den] skal
# varme nødvendigt op med de tilgængelige midler … jeg vil gerne kunne vælge til og fra«). Valget er en kombination af
# kildens rum (som ventilationens rum); de øvrige vises og læres som før, men kalder ikke på varme. »none« = ingen rum
AIR_ROOMS = "air_rooms"
AIR_ROOMS_NONE = "none"
AIR_ROOMS_MAX = 5  # så mange rum kan vælges til og fra (alle kombinationer er valgmuligheder); rum ud over dem er altid med
AIR_SELECTS = ("air_priority", "air_fan_min", "air_fan_day", "air_fan_night", "air_swing_v", "air_swing_h", "air_ref", "air_sp_low", "air_sp_top", "air_ref_max",
               "air_economy", AIR_ROOMS)
# Luft-luft-kildens eget tal for »økonomi: må gå under gulvet med« (0.45.0): »house« = som huset, ellers °C
AIR_ECONOMY = "air_economy"
AIR_ECONOMY_HOUSE = "house"
AIR_ECONOMY_STEPS = ("0.0", "0.5", "1.0", "1.5", "2.0", "2.5", "3.0")
AIR_VENT_SWITCH = "air_vent_control"  # Varmemodel styrer ventilationen, der fordeler varmen (kræver en valgt ventilation)
AIR_VENT_ROOMS = "air_vent_rooms"  # de rum, ventilationen henter varme til (fx to værelser)
AIR_VENT_DAY = "air_vent_day"  # ventilationens højeste hastighed om dagen (efter kildens nat/dag)
AIR_VENT_NIGHT = "air_vent_night"  # … og om natten
AIR_VENT_RED = "air_vent_red"  # ventilationen må også køre, mens varmepumpen er blokeret: den flytter den varme, der er ved enheden
AIR_VENT_SPEED = "air_vent_speed"  # hastigheden: efter behov (den lærte virkning) eller altid den højeste tilladte
AIR_VENT_SPEED_NEED, AIR_VENT_SPEED_MAX = "need", "max"
AIR_VENT_SELECTS = (AIR_VENT_ROOMS, AIR_VENT_SPEED, AIR_VENT_DAY, AIR_VENT_NIGHT)
# Ventilationens virkning (0.74.0) læres af husets egne kvarterer: hvor meget mere et rum følger luften ved enheden for hvert
# hastighedstrin. Kun historik efter den seneste ændring af ventilationen i tiltags-kalenderen (``VENT_WORDS``)
AIR_VENT_FIT_DAYS = 10  # … højst så mange døgn tilbage
AIR_VENT_FIT_EVERY = 3600  # … og regnet om så tit (sekunder; hver time fra 0.77.0, så en dør, der åbnes eller lukkes, ses samme aften)
AIR_VENT_FIT_MIN_N = 16  # så mange målinger med ventilationen kørende, før tallet bruges
AIR_VENT_FIT_WINDOW = 780  # sekunder: en måling er mindst så lang en periode med uændret hastighed – kortere end styringens
# kvarter, så et skift i hvert kvarter stadig giver en måling pr. kvarter
AIR_VENT_FIT_WINDOW_MAX = 1800  # … og højst så lang: en længere periode deles i lige store målinger
AIR_VENT_FIT_SETTLE = 60  # sekunder efter et skift, før en måling begynder (ventilatoren er oppe i fart)
AIR_VENT_FIT_SE = 2.0  # … og virkningen pr. hastighedstrin skal være mindst så mange standardfejl over nul
AIR_VENT_RECOVER_H = 1.0  # et rum under sit gulv skal være oppe igen på så mange timer (samme horisont som stigens »om en time«)
AIR_VENT_SPEED_HYST = 0.5  # hastigheden sættes først ned, når behovet er et halvt trin under det næste trin ned (ellers skifter den frem og tilbage)
# Døren (0.77.0): koblingen til luften ved enheden uden ventilation, som den har været de seneste timer – et rum med åben dør
# følger gangen, et med lukket dør gør næsten ikke. Vinduet er et valg mellem hurtigt og sikkert: på kortere tid drukner
# koblingen i følerens trin (0,1 °C). De seneste timers tal bruges kun, når det sikkert afviger fra hele periodens
AIR_VENT_NOW_S = 6 * 3600
# Døren nu (0.82.2): det korteste af disse vinduer, der har målinger nok, afgør det – en dør, der blev åbnet for to timer
# siden, skal ikke vente på, at de lukkede timer før er gledet ud af seks timers gennemsnit
AIR_VENT_NOW_WINDOWS = (2 * 3600, 3 * 3600, 4 * 3600, AIR_VENT_NOW_S)
AIR_VENT_NOW_MIN_N = 5  # … mindst så mange målinger i vinduet
AIR_VENT_NOW_MIN_DD = 0.5  # … og så meget forskel × tid i alt (sum af kvadrater, (°C·t)²): uden forskel kan koblingen ikke ses
# Springet (0.77.0): når ventilationen starter eller stopper, kan rummets føler flytte sig med det samme – luften i rummet
# røres rundt (kold luft ved gulvet når føleren), eller den falder til ro igen. Den første time efter hvert start/stop måles
# for sig og hører ikke med til den jævne virkning pr. hastighedstrin
AIR_VENT_SPRING_S = 3600
VENT_FC_HOURS = 48  # så mange timer frem regnes ventilationens hastighed time for time i rummenes forudsigelse (0.78.1)
# Springet måles også ved store hastighedsskift (0.78.0): mindst så stor en del af den højeste hastighed, der er kørt (og
# mindst 2 trin) – fx skiftet mellem dagens og nattens højeste hastighed. Den første time efter sådan et skift er springets,
# ikke en måling af den jævne virkning; mindre skift (styringen efter behov flytter et par trin ad gangen) måles som før
AIR_VENT_SPRING_DV = 0.5
AIR_VENT_SPRING_MIN = 3  # springet bruges, når det er målt ved mindst så mange start/stop
VENT_WORDS = ("ventilation", "ventilator")  # en begivenhed i tiltags-kalenderen med et af ordene: ventilationen er ændret
AIR_VENT_MIN_GAIN = 0.05  # °C/t: ventilationen kører kun, når den giver det koldeste rum, der skal bruge varme, mindst så meget (0.95.0)
AIR_VENT_HOLD = 300  # sekunder: ventilationen skifter højst så tit (ellers kører den til/fra, når et rum ligger på gulvet)
AIR_REF = "air_ref"  # føleren ved enheden, som stigens temperaturer måles fra: enhedens egen eller et af kildens rum
# Varmest ved enheden (0.82.0, brugeren 8/12-2026: »en dropdown, så jeg kan skrue på hvor varmt jeg vil acceptere at gangen
# bliver for at kunne få tilstrækkelig varme i de andre rum«): det, føleren ved enheden højst må vise, i rummets egne
# grader. Valgt: stigens højeste setpunkt regnes ud af det (minus den lærte dybde). »setpoint« = efter »Højeste setpunkt«.
AIR_REF_MAX = "air_ref_max"
AIR_REF_MAX_OFF = "setpoint"
AIR_REF_UNIT = "enheden"  # valget »enhedens egen føler«
AIR_SP_TOP = "air_sp_top"  # stigens højeste setpunkt (°C) – standard: rummenes højeste gulv + AIR_SPAN
AIR_SP_LOW = "air_sp_low"  # stigens laveste setpunkt (°C) – aldrig under rummenes højeste gulv: der skal mindst være så varmt ved enheden, som de rum, den betjener, skal holde
AIR_ANCHOR_BELOW = 1.5  # stigens laveste trin ligger så langt under føleren ved enheden: varmepumpen kører på sin laveste effekt (længere nede stopper og starter den selv)
AIR_ANCHOR_HYST = 0.1  # ankeret flytter først, når føleren er så langt forbi afrundingens grænse (ellers skifter setpunktet frem og tilbage)
# Jævn drift (0.72.0 – brugeren 7/12-2026: varmepumpen »tænder og slukker hele tiden, det er dårligt for den – stigen skal
# finde et fornuftigt leje at holde den nødvendige temperatur«). Tre ting læres af husets egne målinger i stedet for faste tal:
# hvor langt under føleren setpunktet kan stå, før varmepumpen selv stopper (»dybden«), hvor meget dens egen luft løfter
# følerne, mens den kører (»løftet«), og hvad den trækker på laveste trin (planens mindste el pr. time).
AIR_MIN_ON = 3600  # en start kører mindst så længe (før 30 min.)
AIR_MIN_OFF = 1800  # et stop varer mindst så længe (før 15 min.)
AIR_PLAN_OFF = 3600  # … og har planen selv valgt at stoppe (ikke en blokering, ikke for varmt ved enheden), mindst en time (0.100.0)
AIR_REST_MIN_ON = 1800  # … men er der varmt nok ved enheden (den ville stoppe selv), må pausen komme efter en halv time
# En pause ved toppen holder mindst så længe, også når et rum begynder at mangle varme imens (0.78.0): et rum, der vipper om
# sin grænse, gav ellers pauser på en halv time og korte kørsler. Er føleren faldet til startgrænsen, må den starte før
AIR_REST_MIN_OFF = 3600
# Kildens evne (0.100.0, ``capacity``): el pr. hel driftstime læses af timestatistikken så langt tilbage og så tit
AIR_CAP_DAYS, AIR_CAP_EVERY = 45, 6 * 3600
# En start så tæt på en blokering springes over (0.78.0): varmepumpen når ikke en rigtig kørsel, før den skal slukkes igen
AIR_PRE_BLOCK_MIN = 1800
AIR_STOP_MIN_N = 3  # så mange af varmepumpens egne stop skal være set, før dybden regnes for lært
AIR_STOP_KEEP = 12  # dybden regnes af de seneste så mange stop (det næstlaveste: ét skævt stop flytter den ikke)
AIR_STOP_MIN_DEPTH = 0.5  # et stop med setpunktet mindre end så langt under føleren er ikke termostaten (afrimning, udfald)
AIR_STOP_MARGIN = 0.4  # stigens laveste trin holdes mindst så langt fra dybden (rundet ned til halve grader)
AIR_STOP_GUARD = 0.15  # … og laveste trin flyttes et setpunkt op, når føleren er nået så tæt på dybden
AIR_STOP_NEAR = 0.1  # på stigens højeste setpunkt: pause, når føleren er så tæt på dybden (i stedet for at den stopper selv)
AIR_RUN_ROOM = 0.5  # en start kræver så meget plads under den grænse, efter at varmepumpens egen luft har løftet føleren
AIR_LIFT_AFTER = 900  # løftet: følerens fald så længe efter et stop
AIR_LIFT_MIN_RUN = 1200  # … efter mindst så lang en kørsel
AIR_LIFT_KEEP = 3  # løftet er medianen af de seneste så mange stop – få, så en flyttet føler slår hurtigt igennem
AIR_LIFT_MIN = 0.3  # et mindre fald end det er almindelig afkøling, ikke varmepumpens luft
AIR_LIFT_MAX = 2.0
AIR_CYC_VERSION = 1  # historikken læses forfra, når metoden ændres
AIR_CYC_BF_DAYS = 5  # første gang: så mange døgn af historikken
AIR_CYC_HOURS = 6  # derefter: de seneste så mange timer, hvert kvarter
# Stigen med få niveauer (0.48.0): temperaturerne i hele grader – halve grader gav næsten samme effekt (29/11-2026: forbruget
# pr. trin lå mellem 322 og 1160 W uden orden, og kun powerful gav mærkbart mere) – og kun laveste og højeste blæser (+ powerful)
AIR_LADDER_SP_STEP = 1.0
AIR_SPAN = 3.0  # stigens temperaturer: fra laveste trin og så mange °C op (højst til stigens top)
AIR_LADDER_VERSION = 2  # stigens opbygning: ændres den, skifter trinenes navne betydning, og det lærte samles forfra
AIR_PRIORITY = "air_priority"  # luft-luft-kildens prioritet: økonomi – balance – komfort (afløser »Opstart« rolig/hurtig)
AIR_START_MAP = {"rolig": "balance", "hurtig": "comfort"}  # den gamle »Opstart« (til 0.28) oversat til prioritet
AIR_SOFT_UP_EVERY = 1800  # økonomi og balance: højst ét trin op pr. halve time
AIR_SOFT_SHARE = 0.5  # økonomi og balance: start højst midt på stigen (fx trin 6 af 0–11), til virkningen pr. trin er lært
AIR_SOFT_MIN_RISE = 0.2  # balance: et rum under gulvet, der stiger mindst så meget (°C/t) på trinnet, får ikke et trin mere (økonomi: planens egen stigning, højst dette)
AIR_TIMES = (("air_night_start", "22:00"), ("air_night_end", "07:00"))
AIR_SWITCH = "air_control"
AIR_BOOST = "air_boost"
CONF_FLOW_TARGET = "flow_target"  # vandbåren: entiteten Varmemodel skriver fremløbsmålet til (climate eller number)
FLOW_SWITCH = "flow_control"  # vandbåren: Varmemodel styrer fremløbet (tænd/sluk og termostater styres stadig andetsteds)
FLOW_MAX_WRITES = 96  # sikring mod en løbsk løkke; justering af fremløbet skåner ikke noget – tænd/sluk gør
# Efter et løft af fremløbsmålet går det tidligst så længe efter ned igen (0.48.0). Værn og søgning vippede målet ±1 °C
# inden for få minutter (30/11-2026: 10 af de seneste 40 skrivninger vendte inden for 10 min.). Op går stadig med det samme
FLOW_DOWN_HOLD_S = 600
# Reserven til tænd/sluk (fx producentens sky) viser et skift først nogle minutter efter den primære (LG's sky hvert 5. min.).
# Så længe efter Varmemodels eget skift skrives der ikke til reserven, når den primære står som ønsket (0.48.0)
RESERVE_LAG_S = 600
CONF_ONOFF_TARGET = "onoff_target"  # vandbåren: entiteten Varmemodel tænder (varme) og slukker (fx varmepumpens climate)
CONF_ONOFF_FALLBACK = "onoff_fallback"  # vandbåren: reserve for tænd/sluk (fx producentens sky, når den primære er lokal – eller omvendt)
HYDRO_SWITCH = "hydro_control"  # vandbåren: Varmemodel styrer tænd/sluk og fremløb
HYDRO_MAX_FLIPS = 10
# Fremløbet efter start følger husets prioritet (0.37.0; før et eget valg »Fremløb efter start«): økonomi og balance søger det
# laveste fremløb, der holder rummene over gulvet; komfort skriver planens fremløb direkte (coordinator.flow_mode)
SOFT_START = "soft_start"  # det udgåede valg – navnet bruges kun til at rydde den gamle entitet og indstilling væk
SOFT_STEP_K = 2.0  # uden kendt retur begynder søgningen 3 × så meget under loftet
SOFT_OVER_RETURN_K = 3.0  # søgningen begynder så meget over returen (brugeren: 4 var for hårdt)
SOFT_FLOOR = 20.0  # og aldrig under dette fremløb
# Gulvenes neutrale retur: returen ved fordeleren, når gulvkredsen cirkulerer uden at få varme (kompressoren står eller laver
# varmt vand) og ind og retur er ens. Søgningens mål går aldrig under den + SOFT_OVER_RETURN_K – under den køler vandet gulvene
NEUTRAL_SETTLE_S = 600  # gulvkredsen skal have cirkuleret så længe uden varme, før returen er gulvenes egen
NEUTRAL_BAND_K = 0.3  # fordelerens ind og retur skal ligge så tæt (vandet hverken giver eller tager varme)
NEUTRAL_MAX_AGE = 24 * 3600  # så længe bruges den seneste gode måling
LIVE_RETURN_K = 1.0  # under drift: målet mindst fordelerens retur lige nu + så meget (bunden følger gulvene op, mens de varmes)
NODELTA_K = 0.3  # under drift: fordelerens ind − retur under dette …
NODELTA_S = 1200  # … så længe = gulvkredsen får næsten ingen varme – målet hæves 1 °C
NODELTA_MAX_K = 3.0  # … højst så mange grader i alt: hjælper det ikke, er det ikke fremløbet, der mangler (pumpe, ventil)
LOOP_ALERT_S = 3600  # gulvkredsen uden varme så længe, mens varmepumpen kører: besked
SOURCE_MISSING_S = 600  # varmekildens følere uden svar så længe: besked (fx forbindelsen til varmepumpen)
# Opvarmningen (prioriteten bestemmer, hvor hårdt varmepumpen presses på vej mod planens fremløb – se calibration.lift_levels)
APPR_EVAL_S = 300  # mens loftet holder fremløbet nede, følges returen så tit
APPR_TRIM_S = 840  # effekten måles over så lang tid, før løftet rettes (og så længe mellem to rettelser)
APPR_TRIM_MAX = 2  # højst så mange grader lægges på løftet, når den målte effekt ligger under varmepumpens laveste stabile
APPR_NEED = 1.25  # trinnets effekt skal dække husets behov nu med så meget, før loftet også gælder rummenes egne hævninger
APPR_PLAN_KW = 0.25  # planens effekt i timen skal ligge så meget under prioritetens, før løftet følger planen ned (en portion)
# Stille og roligt (0.78.0): løftet over returen går højst APPR_SLEW_K °C op pr. APPR_SLEW_S, når planen lægger mere effekt i
# timen (et spring på flere grader får varmepumpen til selv at gå op i effekt og skyde over målet) – og falder returen,
# følger loftet med ned i samme takt (et kort dyk flytter ikke målet)
APPR_SLEW_K = 1.0
APPR_SLEW_S = 900
# Oversigten »Varmemodel mod jævn drift«
CMP_MIN_HOURS = 18  # så mange timer af et døgn skal have pris og måling (uden varmt vand), før døgnet regnes
CMP_KEEP_DAYS = 62  # så mange døgn gemmes
CMP_CAL_RANGE = (0.6, 1.6)  # døgnets justering af de modelregnede (målt el ÷ modellens el) holdes inden for det (0.71.0)
UNCHANGED = "uændret"


# 0.53.0 – Varmemodel står alene (brugeren 30/11-2026: »selve varmemodellen skal kunne stå af sig selv, kun tilføjet data og
# entities«): det, dashboardet viste fra egne skabeloner, regner Varmemodel nu selv af de rå følere
WATER_KJ_PER_L_K = 4.186  # vandets varmefylde (kJ pr. liter og K): varmen = flow × ΔT × 4,186
HEAT_FLOW_MIN_LPM = 5.0  # under så meget flow (L/min) regnes ingen varme – målerens støj, når pumpen står
HEAT_MAX_STEP_S = 300  # varmen lægges sammen mindst hvert 5. min; et hul i målingerne (fx en genstart) tæller højst så længe
AIRING_DROP_G = 0.5  # en udluftning: husets absolutte fugt falder mindst så meget (g/m³) på 30 min. (normalt < 0,15)
AIRING_RH_NOW = 70.0  # så fugtigt (% i det fugtigste rum) – luft ud, når udeluften er mindst AIRING_GAIN_NOW g/m³ tørrere
AIRING_GAIN_NOW = 2.0
AIRING_RH_SOON = 67.0  # så fugtigt – luft ud, når udeluften er mindst AIRING_GAIN_SOON g/m³ tørrere (i rød: vent, hvis et rum er tæt på gulvet)
AIRING_GAIN_SOON = 3.0
AIRING_KWH_PER_K = 0.12  # én udluftning (5–10 min. gennemtræk) koster ca. så meget varme pr. grad mellem inde og ude (kWh varme/K)
AIRING_RED_MARGIN = 0.5  # i rød: vent med at lufte ud, når et rum er mindre end så meget over sit gulv

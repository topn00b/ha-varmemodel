# Varmemodel

Varmemodel regner din varmepumpes og dit hus' tal ud af dine egne målinger i Home Assistant. Tallene skal erstatte de faste værdier, der ellers sidder i automationer og skabeloner.

Varmemodel lærer huset af dine egne målinger, lægger en plan efter elprisen og – når du slår det til – styrer varmepumperne, varmt vand, rummenes termostater og cirkulationen selv. Alt, der får det til at virke, bor i integrationen; Home Assistant skal kun give den enheder, følere og målepunkter. Hvert tal viser, hvor det kommer fra: hvor mange målinger det bygger på, hvor godt det passer, hvilket udetemperatur-område det er målt i, og hvornår det sidst blev regnet ud.

## Hvad den regner ud

| Sensor | Hvad | Hvordan |
|---|---|---|
| Varmetab | W pr. grad (inde − ude), plus gratis varme i W | Varme pr. 48 timer mod temperaturforskellen. Blokke på 48 timer, fordi gulve gemmer varme fra dag til dag. Timer med varmt vand trækkes fra. |
| COP-reference A0/W35 (stabil drift) | COP = a + b·ude + c·fremløb + kurven(el-effekt) | Et **referencepunkt** (0 °C ude, 35 °C fremløb og varmepumpens typiske el-effekt – som databladenes A0/W35), ikke det anlægget kører ved, så tallet kan sammenlignes over tid uanset vejret. Niveauet skaleres, så modellens el for portionernes varme = den målte el (`level_factor`). Bruges af planen, ganget med (1 − ekstra el ved opstart, afrimning og standby). 5-minutters portioner: tidligst 10 min efter kompressorstart (eller efter en afrimning) og indtil den afrimer, laver varmt vand eller stopper. Portionerne vægtes efter el, og usikkerheden regnes pr. kompressorkørsel. Fremløbsleddet bruges kun, hvis det er tydeligt (mindst 2 standardfejl). **Effektens virkning er en kurve over el-effekten** (0.76.0): op til 5 knæk, lagt efter portionernes egne el-effekter (fraktilerne 4 %–96 %), færre, når et knæk ikke hviler på mindst 5 kørsler. Har kilden rørfølere, læres den samme model også af rørfølernes varme portion for portion – planens egen enhed – og det er den, planen bruger (attributten `planens_model`). Portionerne gemmes i 120 dage. |
| Ekstra el ved opstart, afrimning og standby | % | Samme regnestykke som COP i dag, over de seneste dage med 5-minutters statistik (HA gemmer den 10 dage): 1 − COP for rumvarme ÷ målt COP i stabil drift i samme periode = andelen af el ud over, hvad stabil drift ville have brugt til samme varme. Varmen fra opstartsminutterne tæller fuldt med – kun den ekstra el er tab. Modellens afvigelse fra den målte stabile drift står i attributterne. Planen ganger den stabile COP med (1 − tabet). |
| Ekstra el pr. start (0.75.0) | kWh el | Hvad en start koster ud over stabil drift, målt på husets egne starter: el og varme i opstarten (fra 2 minutter før start til 10 minutter efter) og i efterløbet (15 minutter efter stoppet, hvor pumpen flytter rørenes varme ind) sættes mod kørslens egen COP i stabil drift – ekstra el = el − varme ÷ COP. Varmen måles i planens enhed (rørfølernes, når kilden har dem). Kun kørsler med mindst 20 minutters stilstand før og efter tæller, og ikke dem, der begynder eller slutter med varmt vand; en genstart efter en afrimning er samme kørsel. Følere, der falder ud i højst 10 minutter, broes med den seneste måling (0.75.1). Værdien er medianen over de seneste 30 dages starter og bruges efter 5. Planen regner med den, når den vælger mellem én lang og to korte kørsler. |
| COP i dag | kWh varme ÷ kWh el | Siden midnat, regnes hvert kvarter fra 5-minutters portioner. Attributterne deler op: varmt vand (kWh varme/el og træk i %), COP uden varmt vand, stabil drift efter samme metode som ovenfor, ekstra el ved opstart, afrimning og standby i % (samme regnestykke som 14-dages-sensoren), og hvad den stabile model forventede. |
| COP i går / seneste 7 døgn | varme ÷ el | Det rå regnestykke: kWh varme delt med kWh el. Attributterne viser også COP uden varmt vand, hvad den stabile COP-model forventede for samme vejr og fremløb, og de seneste 14 døgn. |
| Gulvets afgivelse | kW pr. grad fremløb over rum | 25 %-fraktilen af varme ÷ (fremløb − rum) i driftstimer. |
| Maks. effekt / laveste målte effekt | kW | 90 %-fraktilen af varmen i fulde driftstimer / den laveste effekt, kompressoren har holdt i mindst 3 hele timer med ren rumvarme (uden afrimning). Den laveste er varmepumpens egen – ikke den lave ende af, hvordan den plejer at blive kørt (0.73.0). |
| Lært fremløb ved 0 °C ude | °C, plus hældning | Målt fremløb ved ren rumvarme mod udetemperatur. |
| Gulvets varmelager (0.70.0) | kWh varme pr. °C, plus afgivelse (kW pr. °C) og °C fremløb pr. kW | Fremløb = rum + gulvets temperatur over rummet + effekt × løftet; gulvets temperatur regnes time for time af den varme, det har fået. De tre tal findes på de seneste 150 fulde driftstimer og bruges kun, når de rammer det målte fremløb mindst 10 % bedre end fremløb = rum + effekt ÷ afgivelse (ellers 0: intet lager at se). |
| Varme: rørfølere ÷ varmemåler (0.71.0) | forhold | Rørfølernes varme ÷ varmemålerens i de seneste 14 døgns timer uden varmt vand (mindst 24 timer og 20 kWh varme; dage med brud i varmemålingen tæller ikke). Timernes varme er rørfølernes, COP-modellen er lært af varmemåleren – planen ganger modellen med forholdet, så dens el står i den målte enhed. Kun kilder med rørfølere og flow; uden for 0,7–1,4 bruges tallet ikke. |
| Afrimninger pr. kompressortime | i alt og pr. udetemperatur og effekt | Talt time for time. Kun rapport. |
| Luft-luft: varme pr. kWh el, pr. grad varmere ude (0.71.0) | % pr. °C | Standardtallet 2,5 % vejet sammen med rummenes egne skøn (hvert med usikkerhed; ét rum tæller højst som standardtallet, uenige rum tæller mindre). Altid 0–5 %. Rummenes modeller og planen regner kildens el × (1 + tal × (ude − reference)). |
| Vind: ekstra varmetab pr. m/s | % | Varmetab med vind og sol: varme = H·ΔT·(1 + w·vind) − G − S·sol over 48-timers blokke. Attributterne viser solens gratis varme ved klar himmel, varmetabet i stille vejr og afkølingen i pauser pr. vindretning. Kræver vejr-entitet og ca. 30 dages opsamlede vejrdata. |
| Afkølingstid | timer | Hvor hurtigt rummene falder i pauser uden varme. |
| *Rum* afkøling (én pr. rum) | °C pr. time ved 20 graders forskel | Hvor hurtigt rummet falder, når der ikke kommer varme. Tallet falder, når rummet isoleres bedre, så det kan bruges til at se effekten af energitiltag. Lært af blokke på 6 timer: opvarmning pr. kWh nu og forsinket (gulvet), gratis varme (mennesker, madlavning) og sol. **Udluftning holdes ude**: timer efter et brat fald (≥ 0,3 °C på et kvarter) bruges ikke, og afvigere sorteres fra. Attributterne viser præcisionen over 6 timer. |
| Kalibrering | status | ok, delvis, for få data, fastfrosset eller fejl. |

Hver nat kl. 03:17 regnes alle tal ud igen af de seneste 60 dages timestatistik. Antallet af dage kan ændres. Knappen **Kalibrér nu** gør det med det samme.

### Sikkerhed mod selvforstærkning

- En varmekildes tal må højst flytte sig **±10 %** pr. kalibrering.
- Når der kommer målinger fra mindst 2 grader **koldere** vejr end før, må det flytte sig **±30 %**, så modellen lærer hurtigt, når vinteren kommer.
- Et rums model følger nattens beregning (0.97.0). Den og den forrige afprøves på de seneste 14 døgn, og kun en, der forudsiger sikkert dårligere, holdes tilbage – så står det på rummets tal, hvornår den brugte model er lært, og hvad nattens gav.
- Er der for få data, beholdes den sidste gode værdi.
- Tilstanden **Fastfrosset** stopper al læring, f.eks. når tallene bruges til styring.

## Installation

1. Tilføj `https://github.com/topn00b/ha-varmemodel` som brugerdefineret repository i HACS (kategori *Integration*).
2. Installér **Varmemodel** og genstart Home Assistant.
3. Gå til *Indstillinger → Enheder og tjenester → Tilføj integration → Varmemodel*.

## Kom godt i gang

1. **Huset:** vælg udeføleren, vejrudsigten og elprisen (en føler med timepriser eller kvarterspriser i attributterne, gerne inkl. tariffer og afgifter). Vil du have beskeder på telefonen, så vælg dens notify-tjeneste under *Send beskeder til*.
2. **Varmekilder:** tilføj hver varmepumpe som underpunkt med dens elmåler – og for luft-vand gerne varmemåleren, fremløb/retur, kompressor, afrimning, varmt vand (tankføler, kontakt og mål) og elpatronen, hvis tanken har en. Fordelerens fremløb og retur – og gerne rørfølerne ved varmepumpen – kan være de rå følere: Varmemodel holder selv den sidste gode værdi, når en føler falder kort ud, og udstiller dem til kort og grafer.
3. **Rum:** tilføj hvert rum med dets temperaturføler og telestat. Sidder telestaten – eller rummets temperatur- eller fugtføler – på samme enhed som rummets termostat, finder Varmemodel termostaten selv (også i et rum uden telestat, hvor kredsen står altid åben).
4. **Gulve og knapper er Varmemodels egne:** hvert rum får tallet *Gulv*; huset får *Prisloft*, *Rød: ingen varme*, *Ferie*, *Jeg fryser* og *Drift* (auto, varme, off, køling), og varmt vand får *Bad nu*. Har du hjælpere i Home Assistant til det fra en ældre opsætning, overtager knappen **Overtag hjælperne** dem med deres værdier i ét hug.
5. **Slå styringen til** på kortet, når planen har kørt et par dage: *Varmemodel styrer varmepumpen*, *… fremløb*, *… varmt vand*, *… termostaterne* og for luft-luft *Varmemodel styrer*.
6. **Vagten:** importér skabelonen `blueprints/automation/varmemodel/guard.yaml` (én automation pr. varmekilde). Den ligger uden for Varmemodel og kører nøddrift, hvis planen går i stå. Giv hver vagt sin egen tæller, og giv dem en fælles teksthjælper til de røde timer, så de også kender dem, når Varmemodel er væk.

**Rød, gul og grøn (0.47.0):** Varmemodel regner selv zonerne af prisen: døgnets billigste tredjedel er grøn, den dyreste tredjedel rød, og alt over prisloftet er rødt (også et enkelt kvarter). Føleren *Priszone* viser zonen og har attributterne `schedule` (`TIMEINDEKS|koder`), `today`, `tomorrow`, `next_change` og `quarters_over_cap`, så opvasker, ladning og pumper kan bruge samme regel. Med *Rød: ingen varme* slået til blokerer de røde timer varmen.

**Fyringssæson og drift (0.47.0):** døgnets middeltemperatur i vejrudsigten under *Fyringssæson under* (16 °C) giver fyringssæson, over *Ingen fyringssæson over* (18 °C) ingen; et skift skal have stået et døgn. *Drift* kan låse det. Uden for fyringssæsonen varmer Varmemodel ikke: den vandbårne varmepumpe slukkes, en luft-luft-varmepumpe slukkes én gang (en køling får lov at stå), og termostaterne står på gulvet.

**Termostater og cirkulation (0.47.0, 0.61.0):** med *Varmemodel styrer termostaterne* står hvert rums termostat på gulv + båndet + 0,5 °C (+ *Jeg fryser*), mens varmepumpen varmer – planen stopper selv ved gulv + bånd, så kredsene er åbne, og fremløbet styrer. Er den slukket, åbnes de (gulv + *Termostater åbnes med*), så gulvkredsens pumpe cirkulerer vandet; når fordelerens ind − retur har været under *Cirkulation slut under fordelerens ΔT* i et stykke tid (tidligst 30 min. efter stoppet) – eller *Cirkulation højst* er gået – stopper pumpen. En termostat står aldrig under gulvet. Et rum, der er *altid åben* (ingen telestat), har ingen ventil at holde åben: dets termostat står på rummets gulv (+ *Jeg fryser*) og kalder derfor kun på varme, når rummet reelt er under sit mål (0.71.2). *Ferie* sænker alle gulve med *Ferie sænker gulvene med*.

**Elpatronen (0.47.0):** vælg dens tilstand (og gerne effekt) på varmekilden. En opvarmning med elpatronen alene kører så færdig til målet, og dens el tæller med i prisen pr. grad og vises pr. døgn.

## Opsætning

Opbygningen er **huset** med **varmekilder** og **rum** som underpunkter. Rummene lærer selv, hvilke varmekilder der varmer dem, og hvor meget.

**Huset**: udetemperatur (påkrævet), vejr (valgfrit, fx Met.no), antal dage i kalibreringen.

**Varmekilde** (*Tilføj varmekilde*), to typer:

| Felt | Luft-vand / vandbåren | Luft-luft |
|---|---|---|
| El (kWh, samlet) | påkrævet | påkrævet |
| Supplerende elmåler (fx skyen) | valgfrit | valgfrit – bruges hvor hovedmåleren mangler data, skaleret til hovedmålerens niveau |
| Varme leveret (kWh, samlet) | anbefalet | – |
| Fremløb / retur | valgfrit | – |
| Kompressor / afrimning / varmt vand | valgfrit | kompressor / afrimning valgfrit |
| Gulvkredsens fremløb / retur ved fordeleren og dens pumpe | valgfrit – giver gulvenes neutrale retur (0.35.0) | – |
| Enhedens egen føler (entitet + attribut) | – | valgfrit, fx `current_temperature` |

En luft-vand-kilde får alle kalibreringstallene herunder. En luft-luft-kilde uden varmemåler får el pr. døgn, og rummene lærer, hvor mange grader de får pr. kWh el.

Sensorer med energi og temperatur skal have langtidsstatistik (`state_class`). Det tjekker opsætningen. On/off-sensorer og attributter (kompressor, afrimning, varmt vand, setpunkt, vejr) gemmer Home Assistant ikke som langtidsstatistik. Integrationen opsummerer dem derfor selv time for time og gemmer dem i 120 dage. Ved første opstart fyldes de seneste 14 dage op fra historikken.

Opgraderer du fra 0.2, flyttes opsætningen automatisk: varmepumpen bliver husets første varmekilde, og dens sensorer beholder entitets-id'er og historik.

## Rum

Tilføj hvert rum som et underpunkt (*Tilføj rum* på integrationen):

| Felt | Eksempel | Bruges til |
|---|---|---|
| Navn | Stue | enhedens navn |
| Temperaturføler | `sensor.rum_1` | rummodellen |
| Min.-temperatur (entitet eller fast) | `input_number.rum_1_min` | planlægningen |
| Telestat / ventil | `binary_sensor.rum_1_ventil` | fordeling af husets varme på rummene |
| Kredsen er altid åben | til/fra | fx et badeværelse uden telestat |
| Relativ kredsstørrelse | 1 | kredsens andel af varmen, når den er åben. Brug helst flowet fra fordelerens flowmåler (L/min) eller slangens længde i meter – samme enhed for alle rum |
| Varmekilde | Luft-vand | den varmekilde, som rummets termostat eller telestat styrer (planen og fordelingen af varme bruger den; modellen lærer stadig af alle kilder) |
| Andre varmekilder | | kilder der også varmer rummet direkte. Rummet lærer kun af sin egen og disse kilder; varme fra andre rum læres via nabozoner (kilder der kører på samme tider kan ikke skilles ad af data alene) |
| Tæller med i planen | til/fra | rum der vises og læres, men ikke styres efter (fx en kælder) |
| Nabozoner | `sensor.kaelder`, `sensor.trappe` | tilstødende zoner; modellen lærer, hvor meget varme der går imellem |

Hvert rum får sin egen enhed med **Afkøling** (med hvor mange grader rummet får pr. kWh fra hver varmekilde, og hvor meget naboerne betyder) (se ovenfor) og, hvis der er telestat eller altid åben kreds, **Varme** i kWh pr. døgn (snit af 7 døgn). Varmen er husets målte varme fordelt time for time efter kredsstørrelse × minutter åben, mens kompressoren kørte. Attributterne viser andel af gulvvarmen, timer åben med varme og **brat afkøling pr. døgn** (døre, udluftning).

## Planlæggeren

For hver vandbåren varmekilde laves en plan for de næste op til 36 timer, hvert kvarter. Planen **styrer ingenting** – den udgives som sensorer, som en automation kan følge.

**Husets indstillinger** (*Konfigurer* på integrationen):

| Felt | Eksempel | Betydning |
|---|---|---|
| Elpris | `sensor.pris` | entitet med en liste af tid og pris pr. kvarter eller time **inkl. tariffer og afgifter** – fx [Energi Data Service](https://github.com/MTrab/energidataservice) med automatiske tariffer og kvartersopløsning (attributterne `raw_today`/`raw_tomorrow` læses direkte) |
| Blokerede timer | `sensor.zoner` + kode `r` | timer hvor der aldrig varmes, fx dyreste pris. Format »TIMEINDEKS\|koder« eller en liste |
| »Jeg fryser« | `input_boolean.jeg_fryser` | hæver rummenes mål, så planen lægger mere varme – aldrig i blokerede timer |
| Kalender med energitiltag | `calendar.energitiltag` | før/efter-beregning af varmetabet |

**Sådan regnes planen:**

1. **Behov** pr. time = varmetab × (mål − forventet ude) − gratis varme.
2. Varmen lægges i portioner i de timer, hvor den koster mindst el (pris ÷ COP). COP regnes af udetemperatur, fremløb og effekt, som huset har målt dem – om lav, jævn drift eller kort, hård drift er billigst, afgøres af målingerne (0.73.0). Hver time med varme får mindst den laveste effekt, varmepumpen kan holde.
3. **Rummene forudsiges** time for time med rummodellerne (varme nu og forsinket, afkøling, gratis varme, nabozoner). Kommer et rum under min. + sin usikkerhed, lægges der varme i den time før, hvor den hæver rummet billigst (kr pr. °C – et gulv giver en stor del af varmen seks timer senere, så den billigste time pr. kWh kan være den dyreste pr. grad). Den forsinkede del af de første 6 timer kommer fra den målte varme i de seneste 6 timer, fordi gulvet afgiver den med forsinkelse.
4. For lange pauser brydes med den billigste time.
5. **Fremløbsmål** = mål + effekt ÷ gulvets typiske afgivelse (medianen), begrænset til 25–45 °C og rundet til 0,5 °C. Varmepumpen sættes i heat-tilstand og får fremløbsmålet direkte. Den anbefalede styring giver fremløbsmålet (`flow_setpoint`); det ændres højst én gang i timen og med mindst 1 °C.

**Indstillinger (tal-entiteter på huset):** *Maks. pause uden gulvvarme*, *Komfort over min.*, *»Jeg fryser« hæver målet*, *»Jeg fryser« gælder højst* (timer), *Må falde under min. i blokerede timer*, *Forsigtighed ved kulde* (%) og *(fjernet i 0.10.0)* (°C). De påvirker kun planen.

**Forsigtighed ved kulde:** er vejrudsigten mere end 1 °C koldere end det laveste, varmetabet er målt ved, regnes der med så mange % større varmetab, og rummenes margen hæves 0,2 °C. Standard er 10 %, og 0 slår det fra.

**Luft-luft i planen:** en luft-luft-varmepumpe får sin egen plan i kWh el pr. time, fordi rummene lærer grader pr. kWh el. Varmen måles ikke, så der er intet husbehov at fordele. Planen varmer kun så meget, at rummene holder gulv + komfort + usikkerhed (+ forvarmning før blokeringer), i de billigste timer før behovet. Der varmes aldrig i blokerede timer, og aldrig så meget, at et rum kommer over sit loft. Loftet sættes pr. rum som *Maks.-temperatur (loft)* i rummets opsætning; er et rum allerede over loftet, varmes der ikke, før det er faldet. Kilden får sensorerne *Plan nu*, *Plan pris* og *Anbefalet styring*. Den anbefalede styring holder mindst 60 min. tændt og 30 min. slukket – en time, når planen selv har valgt at stoppe (0.100.0) – og viser et setpunkt (loftet minus 0,5 °C), som enheden selv regulerer efter. Hvor meget el en time kan tage, lærer planen af kildens egne hele driftstimer ved samme udetemperatur (*evnen*, 0.100.0, se nedenfor); indtil der er mindst otte, gælder stigens målte trin.

**Evnen (0.100.0):** en luft-luft-varmepumpe er en termostat. Er luften ved den varm nok, skruer den selv ned, uanset hvilket trin stigen beder om – så »watt pr. trin« siger ikke, hvad der kommer i en bestemt time. Planen regner derfor med det, kilden har brugt i de seneste hele driftstimer ved samme udetemperatur. Om den kan mere, afgør målingerne: bad planen om klart mere (over 25 %), og kom der mere, er det planens højeste; kom der ikke mere, er timen on eller off. Er der aldrig bedt om mere ved den temperatur, prøves det med stigens tal. Timerne læses af timestatistikken (45 døgn, et par gange i døgnet) og kan ses på *Plan nu* (`evne`) og på luft-luft-fanen under el pr. time (0.100.1).

**Varmecentral (valgfri):** vælg rumføleren i et uopvarmet rum (kælder/teknikrum), som kun varmes af tab fra varmeinstallationen. Rummets tab til jorden, *varmetab (W/K)* × (rum − jordtemperatur), er spildvarme, som varmemåleren tæller med. Det trækkes fra, før husets eget varmetab fittes, og planen lægger det til behovet med rummets snit de seneste 7 døgn. Tabet holdes fast (sæt det ud fra U·A for vægge, gulv og dør), fordi det ikke kan skilles fra husets tab med få data. Et frit fit af begge vises som diagnose (`plant_room_free_fit`) og markeres brugbart først ved ≥ 40 blokke, ≥ 3 K spredning og |korrelation| < 0,7. Et varmere teknikrum betyder mere tab; bedre isolerede rør og beholdere sænker det.

**Lavt og jævnt (standard):** fremløbet må højst ligge på det fremløb, modellen har lært huset bruger ved timens udetemperatur. Det begrænser effekten pr. time, så varmen spredes over flere timer ved lavere effekt. Det giver lavere fremløb, højere COP, færre afrimninger og færre start/stop. Hvor meget planen må hæve over det, afgør *Prioritet* (se nedenfor) – indstillingen *Maks. fremløb over det lærte* er fjernet i 0.29.0. Det lærte fremløb er husets eget: timer, hvor Varmemodel selv satte fremløbet (*Styr fremløb* eller fuld styring), tæller ikke med – ellers lærer loftet af det fremløb, det selv har holdt nede, og falder lidt for hver nat (0.25.2). Er der for få timer uden egen styring, beholdes den seneste værdi. Efter en opdatering kalibreres der ved opstart, så en rettelse virker med det samme (0.26.0). Kan behovet ikke dækkes i de frie timer, fordi fremløbet holder effekten under varmepumpens største, står det i planens begrundelse (»ved 34 °C fremløb tager gulvet højst 3,9 kW pr. time (varmepumpen kan 5,7 kW)«).

**Kun den varme rummene behøver:** husets behov (varmetab × (mål − ude)) er kun udgangspunktet. Forudsiger rummodellerne, at rummene holder sig over kravet med mindre – fordi de er varme nu, eller gulvet har varme gemt – skæres overskuddet væk, dyreste portion først. Det giver lavere effekt og dermed lavere fremløb. Begrundelsen siger, hvor meget der er skåret. Uden rummodeller skæres intet.

**Fremløb for lavt – forudsigende:** gulvvarme er langsom (5–6 timer, før en ændring kan mærkes), så planen venter ikke på, at rummene bliver kolde. Forudsiger rummodellerne, at et rum kommer under planens grænse, fordi fremløbsgrænsen holder varmen nede (typisk sidst i en lang blokering, eller når rummene skal hentes ind bagefter), regner planen sig selv igennem med grænsen hævet 1 °C ad gangen – op til det fremløb, varmepumpens lærte største effekt giver gennem gulvet, og aldrig over det, varmepumpens fremløbsmål kan sættes til. Hvilken hævning den bruger, afgør **Prioritet** (se nedenfor). Hævningen og dens pris står i begrundelsen (»fremløbsgrænsen hævet 1 °C (balance, +5,4 kr)«) og i attributten `flow_raise`.

**Prioritet: økonomi – balance – komfort (0.26.0):** ét valg for huset (valg-entiteten *Prioritet*, på anlæg-kortet som dropdown). Der er ingen prisgrænser i koden: planen har regnet alle hævninger igennem og ved for hver af dem, hvad den koster, og hvor meget tættere rummene kommer på deres grænse. Virkningen måles pr. rum som den gennemsnitlige manko i de timer, rummet er under sin grænse – både dybde og varighed, så det tæller, at et koldt rum hentes hurtigere ind, og ikke kun hvor koldt det bliver.
- *Økonomi:* den billigste plan. Fremløbet hæves kun, når et rum derved kan holde sin grænse helt (grænsen er dit krav).
- *Balance* (standard): halvdelen af det, der kan hentes.
- *Komfort:* alt, der kan hentes – altid mindst lige så meget som balance.
- Et rum, hævningerne ikke flytter mere end følernes opløsning på 0,1 °C (fx en svag kreds), bestemmer ikke, og der vælges den laveste hævning, der når trinnets mål inden for en halv opløsning. En hævning, der gør huset koldere end uden, vælges aldrig.
- Under »søg laveste fremløb« er graderne op til loftet almindelig drift på alle trin; over loftet afgør prioriteten.
- »Plan nu« har attributten `prioritet` med de tre trins valg lige nu (`hævet`, `kr`, `kwh`, rummet der afgør det, dets laveste temperatur, tidspunkt og timer under grænsen). Anlæg-kortet viser dem som en lille tabel ved dropdownen, så man kan se, hvad et trin koster, før man vælger det. Holder rummene, er listen tom – så giver alle tre trin samme plan.

**Opvarmning efter prioritet (0.30.0):** prioriteten bestemmer også, *hvordan* planens fremløb nås – hvor hårdt varmepumpen presses, mens gulvet er koldt. Varmepumpen regulerer selv fremløbet til målet, så det, der bestemmer effekten, er **løftet**: hvor højt målet står over returen. Sammenhængen læres af husets egne 5-minutters portioner i stabil drift (median kW varme for hver hel grad løft, mindst 8 portioner pr. grad og 4 grader målt; den kræver returføler, varmemåler og et fremløbsmål, Varmemodel skriver).
- *Økonomi:* varmepumpens rolige område – løftet, der giver effekten midt i dens område (mellem den laveste, den holder stabilt, og den største; 0.73.0 – før: 15 % over den laveste). Højere giver flere afrimninger og bruges kun, når det er billigere. Planen regner i økonomi kun med den effekt, så den spreder varmen over flere timer og bliver senere færdig – og prioritetens tabel viser økonomi med sin egen effekt ved siden af de to andre.
- *Balance:* midt imellem den effekt og varmepumpens største.
- *Komfort:* målet direkte – varmepumpen yder alt, hvad den kan, til gulvet er med.
- Målet skrives som retur + løftet og følger returen op, mens gulvet varmes (hvert 5. minut, mens loftet holder det nede); det falder ikke, når returen dykker under en afrimning, og flyttes ikke under og lige efter varmt vand. Opstartsløft og stopværn gælder stadig, og opstartens mål tæller med, så målet ikke falder, når opstarten er slut.
- Ligger den målte effekt et kvarter under den laveste stabile (pumpen kan køre langsomt, så samme løft giver mindre), lægges 1 °C på løftet – højst 2.
- Har planen lagt mindre end prioritetens effekt i timen (0.73.0) – fx varmepumpens laveste effekt i en time mellem to kørsler, så den ikke skal stoppe og starte – følger løftet planens effekt ned (ikke under tabellens laveste grad, og ikke med kun en del af gulvet åbent). Loftet gælder da også rummenes egne hævninger: planen regner om på de målte temperaturer og lægger selv mere i timen, når et rum mangler varme. Løftet rettes ikke efter den målte effekt imens, og timerne tæller ikke i erfaringen for det laveste fremløb.
- Loftet gælder også søgningens egne hævninger (rum under gulvet), så længe trinnets effekt dækker husets behov lige nu med en fjerdedel i margen. Gør den ikke det, bestemmer rummene selv – et lavt trin sulter aldrig huset. »Jeg fryser« fjerner loftet.
- Før tabellen er lært, kører alle trin som før. Anlæg-kortet viser de tre trins løft og effekt, hvad der gælder nu, og den lærte tabel (»Lært: løft → effekt«); attributten `flow_search.opvarmning` har det samme.

**Fremløb for lavt – reserve:** tager modellen fejl, så et rum er under sit gulv *og* under det, modellen ventede, mens termostaten eller telestaten har kaldt på varme uafbrudt i 6 timer, hæves fremløbsgrænsen 1 °C. Der går mindst 6 timer mellem hvert trin (højst +5 °C), og den sænkes igen 1 °C pr. 6 timer. Vises som advarsel på kortet og i attributten `flow_boost`.

**Opvarmning før blokeringer:** rummodellerne forudser selv, hvor meget hvert rum falder i en blokering, og planen lægger varme før, så rummene holder gulv + komfort + deres egen usikkerhed hele vejen igennem. Der er ingen fast forvarmning (fjernet i 0.10.0). Begrundelsen og kortet viser opvarmningen før rød.

**Søg laveste fremløb (0.16.0; følger husets prioritet fra 0.37.0):** fremløbet efter start er ikke længere et eget valg – det følger *Prioritet*. På **økonomi** og **balance** søger Varmemodel det laveste fremløb, der holder rummene (kræver mindst ét rum med en mindste-temperatur på kilden); på **komfort** skrives planens fremløb direkte, og søgningen er slået fra. Kortet viser under *Prioritet*, hvad der gælder nu. Under søgningen starter varmepumpen ved retur + 3 °C (mindst 20 °C) og holder målet lavt, så længe rummene holder sig over gulvet. Målet ændres stille og roligt efter rummenes margen og målte tendens (2 timer): +1 °C pr. time, når et rum er på vej under gulvet inden for 3 timer; +2 °C pr. halve time, når et rum er under gulvet og ikke på vej op; +1 °C, når kompressoren stopper (målet er under varmepumpens laveste ydelse); −1 °C hver anden time, når alle rum er mindst 0,5 °C over gulvet og stabile – aldrig over loftet (det lærte fremløb + margen). Beder et rum om mere, mens målet står ved loftet, viser kortet »ved loftet« og siger, at loftet holder, i stedet for at love en hævning (0.25.2). **Planen regner med søgningens mål** (én sandhed): forudsigelser, »ventet«, banner og anlægsboks passer med det, der faktisk kører, og planen lægger flere timer med lavt fremløb. **Forvarmning går forud:** kan flere timer ved søgningens mål ikke holde rummene gennem en blokering, hæver planen fremløbet – op til loftet på alle trin af *Prioritet* (også lige efter en start, hvor søgningen begynder lavt – 0.24.1), og over loftet så langt, prioriteten køber (0.26.0) – vist som »forvarmer«; søgningen selv går aldrig over loftet og fortsætter bagefter. Et mål, der har holdt alle rum over gulvet i 3 timer, gemmes som *lært laveste fremløb* for udetemperaturen (5 °C-bånd). **Bund ved gulvenes neutrale retur (0.35.0):** med fordelerens fremløb og retur (og evt. gulvkredsens pumpe) lærer Varmemodel *gulvenes neutrale retur*: fordelerens retur, når gulvkredsen har cirkuleret mindst 10 min. uden at få varme (kompressoren står eller laver varmt vand) og ind og retur ligger inden for 0,3 °C. Så er det gulvenes egen varme, der kommer tilbage – varmt vand er en god anledning, og det sker hver dag. Søgningens mål går aldrig under den neutrale retur + 3 °C; under den køler vandet gulvene i stedet for at varme dem. Starten regnes også fra den neutrale retur, ikke fra varmepumpens egen føler, som efter stilstand viser vandet, der har stået koldt i udedelen og rørene udenfor. Under stabil drift følger bunden gulvene op: mindst fordelerens retur lige nu + 1 °C (0.35.2) – og ned igen ved næste måling af den neutrale retur. Under drift hæves målet 1 °C, når fordelerens ind − retur er under 0,3 °C i 20 min. (gulvkredsen får næsten ingen varme). Sensoren *Gulvenes neutrale retur* viser den seneste gode måling; den bruges i et døgn. Uden fordelerens følere virker søgningen som før. Anlæg-kortet viser status i klart sprog, mål/målt/loft, en graf 12 timer tilbage og frem (målt fremløb og retur, målet, planens timer, kompressor i drift, blokerede timer), det lærte og »Sådan virker det«; i rumlisten viser en pil rummets tendens, og ◆ markerer rummet, der bestemmer.

**Besked forud (0.19–0.20):** Varmemodel fyrer hændelsen `varmemodel_varsel` med færdige tekster – `titel`, `kort` (én linje til telefonen) og `tekst` (detaljer, markdown, til Home Assistants notifikationer) – og data (`type`, `kilde`, `problemer`, `blokeret`, ved lange røde dage også `dato` og `røde_timer`) – send den videre med en automation (se nedenfor). Tre slags (driftsbeskeder har `type: drift` – planlægningen fejler, eller varmepumpen følger ikke tænd/sluk – og kommer én gang pr. hændelse):
- **Lang rød dag** (`type: rød_dag`): røde timer pr. døgn talt pr. kvarter (blokerede timer og blokerede kvarterer, fx over et prisloft). Over 8 røde timer er der noget at være opmærksom på – **én besked pr. døgn**, så snart det er kendt (typisk når morgendagens priser kommer) og før døgnets første røde kvarter. Den nævner de røde perioder og planens laveste temperaturer for de rum, der forudsiges under grænsen, med »normalt ned til« (rummets sædvanlige laveste). Dage, der allerede er kendt, når funktionen tages i brug, springes over.
- **Problem inden for 3 timer** (`type: snart`): en nødbesked, når planen forudser et nyt, usædvanligt problem, der begynder inden for 3 timer – et rum mindst 0,2 °C under grænsen og mindst 0,3 °C koldere end dets sædvanlige dårlige dag (20 %-fraktilen af døgnenes laveste time minus gulvet, 14 døgns langtidsstatistik, regnet én gang i døgnet). Én samlet besked for huset, højst én pr. 6 timer, ingen gentagelser; rum, der allerede stod i døgnets besked, varsles ikke igen.
Plan-sensoren har attributten `problemer` (samme rum som advarslerne).

```yaml
- alias: Varmemodel – besked forud
  triggers:
    - trigger: event
      event_type: varmemodel_varsel
  actions:
    - action: persistent_notification.create
      data:
        notification_id: "varmemodel_{{ trigger.event.data.type }}_{{ trigger.event.data.dato | default('') }}"
        title: "{{ trigger.event.data.titel }}"
        message: "{{ trigger.event.data.tekst }}"
    - action: notify.notify
      data:
        title: "{{ trigger.event.data.titel }}"
        message: "{{ trigger.event.data.kort }} Detaljer i Home Assistant."
  mode: queued
```

**Varmemodel bestemmer start og stop (0.17.3–0.18.0):** start/stop slider på kompressoren, så varmepumpens egen termostat skal ikke nå at stoppe den – kun Varmemodels plan tænder og slukker. Nogle varmepumper kører lavt flow i opstarten (fx i fast flow-tilstand: ca. 9 L/min de første 7 min., fuldt flow efter ca. 17 min. – ved hver start, efter hver afrimning og efter et stop). Så skyder fremløbet 7–8 °C over returen, og kompressoren stopper ved målet + sin egen margen (ca. 4 °C) efter 4–6 min. – en kort kørsel fulgt af en pause. To værn lægges oven på søgningens mål (søgningens mål er stadig det laveste, der holder rummene, og det er det, planen regner med):
- *Opstartsløft:* når kompressoren står i varme, de første 20 min. efter en start og under og 20 min. efter en afrimning skrives mindst retur + *startløftet* (rundet op). Startløftet læres af korte kørsler (stop inden for 20 min. efter en start eller afrimning): målet, der stod i varmepumpen dengang, minus returen ved starten + 1 °C (mindst 3, højst 10 °C). En start, der kommer igennem opstarten, sænker det 0,25 °C, så det prøver lavere igen (fx efter en ændring af varmepumpens flow). Viser en lært kort kørsel sig ikke at være en (varmt vand meldte tændt lige efter stoppet – det var skiftet til varmt vand), går løftet tilbage til det, der gjaldt før; den senest lærte tjekkes også én gang efter hver opstart (0.25.1).
- *Stopværn:* mens kompressoren kører (ikke under eller lige efter afrimning eller varmt vand), holdes målet højst 2 °C under fremløbet, så fremløbet aldrig når stopgrænsen – heller ikke på laveste effekt, hvor huset ikke kan tage hele ydelsen. Målet følger kun fremløbet op, aldrig over loftet.
- Målet skrives straks, når kompressoren stopper eller starter, en afrimning begynder eller slutter, eller fremløbet nærmer sig stopgrænsen – ikke først ved næste kvarters planlægning (varmepumpen genstarter typisk 3 min. efter et stop). Et Modbus-udfald (»utilgængelig«) er intet skift.
- Et stop efter længere drift (ikke opstart) hæver stadig søgningens mål 1 °C efter en halv time.
Attributten `flow_search` viser `værn` (opstart/stopværn og målet), `startløft`, `korte_kørsler`, `sidste_korte`, `mål_vp` (målet, der står i varmepumpen nu) og `mål_kl` (hvornår et nyt mål når frem – planens fremløb ændres højst hvert kvarter, ved næste planlægning); kortet viser »Mål i varmepumpen« som det, der faktisk står i varmepumpen, med fx »→ 35 °C kl. 13:47 · forvarmer« som undertekst (0.18.1). Rettet i 0.17.3: tællingen af kompressorstop læste historikkens første række (tilstanden ved forespørgslens start) som »afrimningen sluttede lige« og overså stop i vinduets første 10 min.

**Lær stigen fra historikken (0.17.0):** luft-luft-stigens virkning pr. trin (°C pr. kWh el) læres også fra de seneste 14 døgns historik – med samme beregning som den løbende læring og stramme filtre: kun kvarterer, hvor trinnet har kørt mindst 45 min. og varmepumpen varmer; ingen afrimning, ingen udluftning (et rum falder > 0,3 °C på et kvarter), ingen skift i ventilationen; enkeltmålinger, der stikker voldsomt ud for samme rum og trin, kasseres (median ± 3 × MAD). Kun kvarterer, hvor stigen selv styrede (*Varmemodel styrer* til) og blæseren stod på et af stigens trin (ikke »Auto«), bruges – data fra en anden styring er ikke stigens trin. Perioder med ordet *ignorer* i tiltags-kalenderen (fx en dørtest) springes over – og tælles ikke som energitiltag. Køres automatisk første gang; knappen *Lær stigen fra historikken* kører den igen.

**Prisloft i fanen (0.30.0):** regnes de blokerede kvarterer efter et prisloft i din egen tal-hjælper, kan den vælges i opsætningen (*Prisloft (tal-hjælper)*). Så viser anlæg-kortet loftet som en dropdown (0,25 kr-trin), der skriver til hjælperen, og hvor mange kvarterer der ligger over det – så tallet ikke er gemt.

**Varmemodel mod jævn drift (0.30.0):** hvad havde den samme varme kostet, hvis varmepumpen bare havde kørt jævnt? For hvert afsluttet døgn med priser i planloggen gemmes én række: Varmemodels faktiske drift (målt el × timens pris), varmen lagt jævnt over døgnet, og jævnt med varmepumpen slukket kl. 17–21. De to jævne regnes med husets egen COP-model ved timens udetemperatur og det fremløb, effekten kræver – dog mindst varmepumpens laveste effekt (under den kører den i ryk) – og med rimens faktor. Kun rumvarme i timer uden varmt vand, ens for alle tre, og kun døgn med mindst 18 sådanne timer. Som kontrol står også, hvad samme model giver for Varmemodels egne timer. Attributten `sammenligning` på *Planens pris* har i går, de seneste 7 og 30 døgn og døgnene enkeltvis (62 døgn gemmes); anlæg-kortet viser det i boksen *Varmemodel mod jævn drift*. Jævn drift holder rummene varmere om dagen – oversigten sammenligner kun prisen for den samme varme. **0.71.0:** de to jævne regnes med planens egen formel (gulvet som lager) og justeres døgn for døgn, så samme model rammer den målte el på Varmemodels egne timer – se 0.71.0 herunder.

**0.82.1:** »Varmest ved enheden« er en accept, ikke en højere stige: stigen klatrer stadig højst til »Højeste setpunkt«. Valget lader kun laveste trin følge føleren op – så varmepumpen ikke stoppes, mens den arbejder – og flytter grænsen for pausen.

**0.82.2:** Ventilationens rum: døren udledes af det korteste vindue med målinger nok (2–6 timer) i stedet for altid seks timer under ét – en dør, der blev åbnet om morgenen, ses nu efter et par timer. Kortenes brede tabeller husker rulningen, også når Home Assistant bygger kortet forfra.

**0.83.0:** Rummene vælger selv, hvor lang historik de lærer af. Mere data er kun bedre, når huset er det samme som dengang – så det afgøres af en prøve i stedet for en dato: rummets model læres på vinduet (»Dage med data i kalibreringen«), det dobbelte, det firedobbelte … og hele timestatistikken, hver gang uden de seneste 14 døgn, og afprøves på dem. En længere historik bruges kun, når den forudsiger sikkert bedre (2 standardfejl); valget og de afprøvede længder står i rummets `historik`. Varmekildernes egne tal (effekt, afgivelse, COP) følger driften og regnes stadig af vinduet. Der læses så langt tilbage, som udeføleren har timestatistik (højst 1100 døgn).

**0.84.0:** Intet af det, Varmemodel samler op, slettes længere. De opsamlede timer (vejr, udluftning, telestater, kompressor, rørfølernes varme) og portionerne til COP blev før slettet efter 120 døgn; nu flyttes de ældre til et arkiv i en fil for sig, der skrives ved kalibreringen og læses ved start. Og styringens tal gemmes time for time (`c` i kildens timer): luft-luft-enhedens minutter tændt, setpunkt og minutter pr. blæsertrin, ventilationens minutter og hastighed, og den vandbårne varmepumpes fremløbsmål – Home Assistant gemmer selv kun de tilstande i 10–14 døgn. De seneste 14 døgn hentes fra historikken ved første kørsel.

**0.84.1:** Styringens tal pr. time: setpunkt, hastighed og fremløbsmål gemmes også for en time, hvor enheden kun var tændt (eller værdien kun kendt) i en mindre del af den.

**0.85.0:** Supplerende udefølere. Har huset ældre udefølere med timestatistik fra før den valgte udeføler, kan de vælges under huset. Timer uden udeføleren får deres temperatur plus den middelforskel, der er målt i de fælles timer (mindst 168); den føler, der følger udeføleren bedst (mindst spredning), bruges først. Så kan rummene afprøve ældre vintre i valget af historik (0.83.0). Forskel, spredning og antal timer brugt står i kalibreringens attribut `følere`.

**0.86.0:** De billige timer bruges helt, før et rum går koldt ind i de dyre. På økonomi må et rum gå under gulvet i de dyre timer (tallet for blokerede timer), og varmen købes i periodens billigste tredjedel. Var de timer fyldt til den rolige effekt, blev rummet under gulvet – også på vej ind i de dyre timer. Nu får de billige timer mere effekt, når det fjerner mindst 0,5 gradtimer under gulvet; planen siger det og viser gradtimerne og prisen for begge. 0.86.1: den ekstra effekt lægges kun i de billige timer – også for et rum, der er længere under gulvet end det tilladte.

**0.87.0:** De dyre timer har deres eget tal: »Økonomi: må gå under gulvet i dyre timer med« (standard 0 °C). Fra 0.80.0 brugte økonomi tallet for røde timer også i de dyre timer, hvor der må varmes – så huset kunne ligge under gulvet et helt døgn, når prisen var flad. Nu købes varmen i de dyre timer, når rummene ellers ikke holder gulvet; et tal over 0 lader dem vente så langt under gulvet på de billige timer.

**0.87.1:** Solen bliver i rummodellen med lang historik. Valgte et rum en historik, der rækker længere tilbage end vejrdata, faldt andelen af timer med vejrdata under halvdelen, og solen blev taget ud. Nu læres solen af timerne med vejrdata, når der er mindst 720 af dem, og timerne uden får deres eget led. Kildens kort viser enhedens forvalg (fx powerful) som blæser, når det er valgt – som stigen gør.

**0.88.0:** Vagten på ±10 % holder ikke længere en rummodel fast, når en ny forudsiger bedre. Tallet, vagten måler på (afkølingen), kan flytte sig meget, uden at forudsigelsen gør det, og en holdt model blev holdt, til den nye lå inden for 10 %. Nu læres den nye model også uden de seneste 14 døgn og afprøves på dem sammen med den holdte; den nye tages, når den er sikkert bedre (2 standardfejl). Ellers holdes den forrige, og begge tal gemmes i modellen (`vagt_afprøvet`).

**0.89.0:** Luft-luft-stigen efter data regner nu slukket med som et trin. Planen vælger timerne, så et lavere trin er kun billigere, hvis det giver rummene mindst lige så meget varme pr. kWh el som et højere. Giver det mindst 5 % mindre, udgår det: samme varme fås billigere på det højere trin i kortere tid. Før gik stigen »ned« til en lavere blæser for at spare få watt, selv om rummet, der skulle have varmen, fik markant mindre af den pr. kWh el.

**0.89.1:** En luft-luft-stiges forbrug læres nu pr. blæser og niveau (setpunktets afstand til føleren ved enheden) i stedet for pr. blæser og fast setpunkt. Stigen flytter setpunkterne med føleren, så et fast setpunkt var ikke det samme trin fra time til time, og et setpunkt, stigen ikke havde stået på før, var aldrig lært – så faldt stigen tilbage til den faste rækkefølge. Forbruget læses om fra historikken ved første kørsel.

**0.89.2:** Luft-luft-planen regner med det, stigen faktisk kan køre: laveste og højeste el pr. time er stigens laveste og øverste lærte trin (uden de trin, data har valgt fra). Er stigen kort, fordi der er varmt ved enheden, er det reelt on eller off pr. time, og planen lover ikke mere. »Varmest ved enheden« er nu også planens loft for rummet ved enheden, så planen ikke lægger varme, som pausen ved loftet siden tager fra den.

**0.89.3:** Startvagt for den vandbårne varmepumpe. Er der bestilt varme, og er kompressoren ikke startet efter 10 minutter (uden varmt vand eller afrimning), hæves fremløbsmålet 1 °C hvert 5. minut, til den starter. Efter en lang pause kunne retur + startløftet ligge så tæt på vandets temperatur, at varmepumpen kun cirkulerede – målt én gang til to timer uden varme i nattens billige timer.

**0.89.4:** Luft-luft-stigens rækkefølge efter data skifter ikke længere, når et andet rum bliver det, der er tættest på sit mål. Viser målingerne ingen forskel mellem blæserne i det rum (typisk rummet ved enheden), afgør de øvrige rum, enheden varmer for, og hvor forskellen er målt. Før faldt stigen tilbage til den faste rækkefølge.

**0.90.0:** Måletavle (på fanen Hus og i den nye entitet »Måletavle«): hvert døgn regnes fem tal – kroner og fanget pris-timing pr. varmekilde, timer og gradtimer under gulvet pr. rum (frie og blokerede timer hver for sig), bestilt mod leveret pr. varmekilde, rummodellens fejl 6 timer frem og starter og skrivninger. Tallene kommer fra et nyt lager, der time for time gemmer det, planen lovede ved timens start, det målte og rummenes afstand til gulvet (timerne i 14 døgn, døgnets tal i et år). Lageret og måletavlen er rene regnestykker uden kendskab til Home Assistant og ændrer ingen styring; de er første skridt i en opdeling af integrationen i dele med hver sin opgave.

**0.90.1:** Måletavlens »fanget« kan ikke længere vise over 100 %: det billigst mulige er nu døgnets eget timeforbrug med den største time lagt i den billigste time (før: snittet af lige så mange billige timer, som varmekilden kørte i).

**0.91.0:** Nødvarme i lange blokeringer. Nyt tal »Længst uden varme i blokerede timer« (standard 12 timer, 0 = aldrig): de første timer af en sammenhængende blokering fravælger huset varmen på grund af prisen, som hidtil. Varer blokeringen længere, er resten nødtimer – også over prisloftet og på økonomi: planen må varme dér, men kun nok til at holde nødgulvet (rummets gulv minus »må gå under gulvet i røde timer«, uden margen), og i de billigste nødtimer før behovet. Gælder både den vandbårne plan og luft-luft-planen, styringen følger planens nødtimer, og der sendes én besked, når nødvarme kommer i planen. Forvarmningen før blokeringen er uændret og kommer stadig først.

**0.91.1:** Ét tal i stedet for to: »Længst uden varme i blokerede timer« fra 0.91.0 er fjernet igen, og »Maks. pause uden gulvvarme« hedder nu »Længst uden varme« og bestemmer begge dele – hvornår en lang pause i frie timer brydes, og hvornår en lang blokering får nødtimer. 0 = ingen grænse (og ingen nødvarme).

**0.92.0:** Før og efter tiltag måles nu på måletavlens tal (fanen Energitiltag): kroner og kWh el pr. graddag for tiltagets varmekilde, timer under gulvet pr. døgn for dens rum og leveret mod bestilt – op til 14 døgn før og efter datoen, mindst 3 døgn på hver side (foreløbig under 7). Døgn før måletavlen begyndte regnes af timestatistikken (op til 45 døgn tilbage; uden bestilling og med rummenes nuværende gulve). Tiltag inden for tre døgn af hinanden mærkes, fordi de ikke kan skilles ad. Det gamle varmetab før og efter (W/K) står i et fold-ud-afsnit.

**0.92.1:** Før og efter tiltag: døgnene før måletavlen fik ingen pris, når prisentitetens statistik er uden middel (en tæller-statistik) – nu bruges timens sidste værdi, så kroner pr. graddag også regnes for dem.

**0.97.0:** Det, der måles, skal passe.

- **Måletavlens døgn står fast.** Lagerets timer beskæres efter 14 døgn, og måletavlen regnede de gamle døgn om af de timer, der var tilbage – så endte et døgn som summen af sin sidste time. Nu regnes et døgn kun om, mens dets målinger kan komme (4 døgn). Døgn, der nåede at blive skåret over, regnes igen af timestatistikken (el, kroner og rum; uden bestilt mod leveret).
- **En føler, der tier, er væk.** Se »Følere der tier« under planlæggeren. Første gang læres pauserne af historikken, så en føler, der allerede har været tavs, findes – og de timer læres der ikke af.
- **Rummene følger nattens model.** Vagten på ±10 % målte på afkølingen, som hopper fra nat til nat, uden at forudsigelsen gør det; den kunne holde et rum på samme model i uger. Nu måler den på forudsigelsen. Afprøvet dag for dag på 23 nætter og 11 rum (4.216 forudsigelser af døgn, ingen model havde set): fejlen et døgn frem 0,83 mod 0,88 °C, bedre eller ens i alle rum.
- **Elpatronen står på måletavlen** med egen linje og tæller med i gårsdagens kroner. **Varmepumpens egne stop** står ved siden af de starter, Varmemodel har bestilt.
- »Ignorer« i tiltags-kalenderen gælder også rummodellerne. Beskeden om et koldt rum kommer kun ved det usædvanlige – også for rum, der ikke tæller med i planen. Diagnostikfilen har ingen navne fra opsætningen. `tools/replay_plan.py` kan også køre en luft-luft-plan.

**0.98.0:** Planen ved, hvad klokken er – og nødvarmen får lov at køre.

- **Den igangværende time er kun resten af timen.** Planen lagde varme i den, som om den var hel, så varmepumpen kunne starte få minutter før en rød periode og blive slukket igen. Står den stille midt i timen, regnes der nu kun med de kvarterer, der er tilbage, og en start skal fortsætte ind i den næste time. Kører den allerede, er intet ændret.
- **Rød vagt respekterer nødvarmen på alle prioriteter.** Efter den længste tid uden varme giver planen nødvarme, også på økonomi, men skabelonen troede kun på tilladelsen (*red_hold* på *Anbefalet styring*) ved balance og komfort – og luft-luft-kilden meldte den ikke. Skabelonen spørger ikke længere om prioriteten: **importér den igen**, så får dine vagter rettelsen.
- Begge vagter prøves nu minut for minut som rigtige automationer: varme i rød uden lov, nødvarme, »jeg fryser«, en plan der går i stå, og integrationen helt væk. Vagtens besked siger, at låsen slipper ved midnat – det gør den.
- Planlæggeren er af med resterne af vente-reglen (slået fra i 0.80.0).

**0.99.0:** Varmemodel viser selv, hvad der blev ændret – og om det kan ses.

- **Ændringslog.** En ændret indstilling og en ny udgave noteres med tid, fra og til, uden at du gør noget. Første gang begynder loggen med det, Home Assistants historik husker (normalt de seneste to uger). Den står på fanen Energitiltag.
- **Før og efter – for alt, der blev ændret.** Tabellen har nu én række pr. dato og varmekilde: tiltagene fra kalenderen, indstillingerne og udgaverne, målt sammen på måletavlens døgn. Det, der blev stillet tilbage samme dag, tæller ikke.
- **Kan det ses?** Samme regning lagt på husets øvrige datoer giver også udslag, uden at noget blev ændret. Er virkningen ikke større end det dobbelte af deres spredning, står der »kan ikke ses endnu« og hvor stor husets egen støj er. Procenterne får kun farve, når de er større. Før var de røde og grønne fra tredje døgn.

**0.100.0:** Luft-luft: planen bestiller det, varmepumpen kan bruge – og en kort pause er ingen pause.

- **Evnen læres af egne timer.** Planen kunne bestille fire gange så meget el i de billigste timer, som enheden brugte. Så lovede den rummene varme, der ikke kom, og regnede prisen for højt. Genafspillet på 14 gemte døgn rammer bestillingen 91 % mod 80 %, og forudsigelsen for rummet ved enheden bliver bedre (0,50 mod 0,58 °C seks timer frem).
- **Ingen korte pauser.** Planen regnes om hvert kvarter, og to næsten lige gode timer kan bytte plads. Kører varmepumpen, og er der varme i den næste time, kører den også resten af denne. Vælger planen selv at stoppe, holder pausen mindst en time. Blokeringer, pausen ved toppen, nødvarme og »jeg fryser« er som før.
- **Nødvarmen kan starte når som helst i timen.** »Ingen start lige før en blokering« gjaldt også midt i en blokering, så nødvarmen ventede til næste time, hvis den kom i den sidste halvdel.
- **Zonerne regnes kun af hele døgn (0.100.2).** Gav priskilden lige efter en genstart priser uden tariffer, holdt Varmemodel de kendte priser – men kun fra den aktuelle time. Resten af døgnet blev så delt i grøn, gul og rød for sig, så en gul time kunne blive rød og en rød gul. Nu gælder det fulde døgns zoner, til priserne er på plads.
- **Off – og hvorfor (0.100.3).** Står planen på off i en time, der ikke er rød, siger boksen øverst på anlæg-kortet nu grunden: »venter på billigere strøm: i snit 0,28 kr mod 0,61 nu, og rummene holder grænsen« – eller »rummene er varme nok«. Prisen er det, den næste kørsel betaler i snit. »ca.« betyder, at dens timer ikke har fået deres rigtige pris endnu. Kommer et rum under sit gulv, før kørslen er slut, står det der i stedet. *Plan nu* har tallene i attributten `pause`. Styringen er den samme.
- **Gulvkredsens pumpe tænder ikke sig selv igen (0.100.4).** Når Varmemodel slukker pumpen, løber vandet videre i nogle sekunder, og med en åben bypass viser varmepumpens flowmåler det. Det så ud, som om varmepumpens egen pumpe kørte, og så blev gulvkredsens tændt igen – i et hus 121 gange på 14 døgn, målt. Nu tæller et flow først, når det er målt mindst 10 s efter stoppet. Kører varmepumpens egen pumpe, tændes gulvkredsens som før.
- **Mangler et rum varme, står varmepumpen ikke stille (0.100.4).** Luft-luft: et rum kunne ligge en grad under sit gulv i en gul time, mens varmepumpen holdt pause. Planen brugte tallet for de røde timer også i de gule, selv om de dyre timer har haft deres eget tal siden 0.87.0 (standard 0 °C: gulvet holdes). Nu gælder det også luft-luft – i planen, på stigen og i pausen. Og er der varmt ved enheden, stopper det ikke planen, så længe et rum, varmepumpen selv når, er under sit gulv: »Varmest ved enheden« holdes af termostaten, og målt på et hus kører varmepumpen jævnt videre dér uden egne stop. Genafspillet på 14 gemte døgn: 29 starter mod 34, ingen stop uden for de røde timer, mens rummet manglede varme (før 6), 16 % færre gradtimer under gulvet og 2 % mere for strømmen.
- **Luftstrømmen afgør, hvor langt varmen når (0.100.5).** Luft-luft: på lav blæser bliver varmen ved enheden, og et fjernt rum får mest på powerful. Modellen havde målt det, men sammenlignede blæserne pr. kWh el, hvor forskellen druknede i, at forbruget svinger – og lod så rummet ved enheden vælge, og dér er lav blæser bedst. Powerful forsvandt fra stigen, mens det fjerne rum manglede varme. Nu sammenlignes blæserne pr. driftstime, rummet ved enheden vælger kun, når det er det eneste, der mangler varme, og en start begynder på den blæser, der når det kolde rum bedst. Kortet viser det synligt under **»Hvor langt når varmen?«**: °C pr. driftstime i hvert rum på hver blæser, og hvilken der vælges. Målt i et hus over tre uger: 0,30 °C i timen på powerful mod 0,21 på High i det fjerne rum – og 0,19 mod 0,45 ved enheden.
- **Watt afgør ikke, hvilken blæser der når rummet (0.100.6).** Var der kun ét temperaturtrin tilbage på stigen, og brugte blæserne næsten det samme dér, kunne ti watt vende rækkefølgen, så powerful alligevel udgik, mens det fjerne rum var koldt. Nu holdes blæserne op mod hinanden på det, der når rummet i timen; el afgør kun mellem trin på samme blæser. Og planens »kører uden stop« nævner hvert tidsrum for sig, når der er flere.
- **Luftfugtigheden står ved temperaturen (0.100.7).** Rummenes felter på anlæg-kortet er højere og viser fugten (»RF 63 %«) ved siden af temperaturen – på telefon og bred skærm, for begge slags varmekilder. Sidder der en fugtføler i samme enhed som temperaturføleren, findes den af sig selv; ellers vælges den på rummet. Et tryk viser historikken.
- **Vagten husker de røde timer (skabelonen – importér den igen).** Er Varmemodel væk, er prissensoren det også, og nøddriften gik ud fra, at rød er kl. 17–21. Med den nye, valgfri teksthjælper *Red hours* skriver vagten selv timerne ned, mens Varmemodel kører, og varmer ikke i dem bagefter. Alle vagter kan dele den. Tælleren *Returns today* skal hver vagt derimod have for sig selv: deler de den, låser den ene varmekilde den anden.

**0.82.0:** Ny valgliste for en luft-luft-kilde: **»Varmest ved enheden«** – hvor varmt der højst må blive ved føleren ved enheden, i rummets egne grader. Stigens højeste setpunkt regnes ud af valget (minus den lærte dybde), så varmepumpen kan holde rummet ved enheden varmt nok til at forsyne de rum, den varmer for gennem ventilationen – uden at brugeren skal oversætte det til et setpunkt. Uden valg gælder »Højeste setpunkt« som før.

**0.81.1:** De billige timer på økonomi er periodens billigste tredjedel af de frie timer – og aldrig en gul. (0.81.0 regnede alle grønne timer som billige; farven gives døgn for døgn, så en grøn aftentime kunne koste det dobbelte af nattens.)

**0.81.0:** **På økonomi er de gule timer de dyre.** Planen kender nu timens farve: varmen købes i de grønne timer (uden farver: periodens billigste tredjedel af de frie timer). Det gælder også luft-luft: i en gul time må rummene gå det almindelige tal for røde timer under gulvet, usikkerheden købes ikke dér, og stigen går ikke på øverste trin for et rum, der kun ligger lidt under gulvet – den venter på de grønne timer. Balance og komfort er uændrede.

**0.80.0:** **Huset varmes med de billigste kWh.** Reglen om, at varmepumpen venter, når for lidt af varmen går til rum, der mangler den, er væk for alle trin: den lukkede nattens billigste timer, fordi rummene var varme nok, og varmen måtte købes dyrere bagefter. I stedet afgør prisen det. På økonomi købes varmen til gulvet i periodens billigste tredjedel af de frie timer – også på forhånd, så rummene holder gennem de dyre – og i en dyr time må et rum gå så langt under gulvet som i en rød time (brugerens eget tal), før der købes varme dér. Er tallet 0, holdes gulvet i enhver fri time, som før.

**0.79.0:** **Usikkerheden er en forsikring, der købes billigt.** På økonomi lægges rummodellens usikkerhed kun oven på gulvet i periodens billigste tredjedel af de frie timer; selve gulvet (og forvarmningen før en blokering) holdes i enhver fri time. Før blev der varmet i dyre timer for et rum, der i forvejen blev forudsagt over sit gulv. Balance og komfort er uændrede. **Luft-luft:** »Laveste setpunkt« kan vælges frit (før: aldrig under rummenes højeste gulv); uden et valg er det stadig det højeste gulv.

**0.78.5:** prisstrimlen viser nuancer: inden for hver farve er den billigste time lysest og den dyreste mørkest (spændet står i fold-ud-teksten).

**0.78.4:** ventilationens tilstand, luften ved enheden og luften ved ventilatoren står som egne rækker øverst i afsnittet.

**0.78.3:** ventilationens rum vises som en tabel i kortet – en række pr. rum: temperatur og gulv, døren, hvilken hastighed der holder gulvet, hvad rummet kræver af luften ved enheden, og følerens spring ved start.

**0.78.2:** »Varmer for« viser også rum, der har et gulv uden at tælle med i planen – fx rummet ved enheden, der skal være varmt nok til at forsyne de andre. De er ikke valgt som standard.

**0.78.1:** to småting i planerne. **Ventilationens hastighed time for time:** et ventilationsrums forudsigelse regner nu med nattens og dagens højeste hastighed i hver time (før: hastigheden lige nu i hele perioden) – så natten med lav hastighed ses, før den kommer. **Varmt vand og udetemperaturen:** el pr. °C læres mod udetemperaturen af de opvarmninger, varmepumpen har lavet alene (gemt i op til 120 døgn), og planen regner med vejrudsigten, når opvarmningerne selv viser sammenhængen sikkert (mindst 12 opvarmninger over mindst 5 °C ude, hældningen mindst to standardfejl fra nul) – indtil da som før.

**0.78.0:** vælg selv, hvilke rum en luft-luft-varmepumpe skal varme for – og roligere drift.

- **»Varmer for« (flervalg):** under *Styring* i luft-luft-kildens indstillinger sættes et hak ved de rum, varmepumpen skal holde på deres gulv med det, den har – sin egen varme og ventilationen. Alle rum er valgt som standard. Et rum, der vælges fra, vises og læres som før, og ventilationen betjener det stadig efter sit eget valg (»Henter varme til«), men det får ikke varmepumpen til at varme – hverken i planen eller på stigen. Valget gemmes i `select.<kilde>_heats_rooms` (alle kombinationer af kildens første fem rum, og »ingen rum«).
- **Et valgt ventilationsrum kræver den luft ved enheden, der målt holder det på gulvet** – time for time, i stedet for det faste »gulv + 1 °C«: rummets tab ved gulvet delt med koblingen (døren, som den står, plus ventilationen ved den højeste hastighed, den må køre med i timen). Natten med lav hastighed kræver derfor varmere luft end dagen. Luften regnes, som føleren viser den – med varmepumpens egen luft, mens den kører. Kan luften ved enheden ikke blive varm nok (stigens højeste setpunkt plus dybden, hvor varmepumpen stopper selv), lægger planen ikke varme, der ikke kan afleveres: begrundelsen siger »kræver op til X °C ved enheden, men luften dér kan højst blive Y °C (højeste setpunkt)«. Kortet viser kravet i linjen »måles ved …«. Er virkningen ikke lært, gælder det faste tal, som før.
- **Luft-luft: pausen ved toppen holder mindst 1 time.** Et rum, der vipper om sin grænse, ophævede pausen et kvarter senere og gav korte kørsler. Nu holder en pause, der er i gang, mindst en time – medmindre føleren ved enheden falder til startgrænsen. Varme i røde timer og »jeg fryser« venter ikke. Og en start under 30 min. før en blokering springes over.
- **Luft-vand: stille og roligt.** Lægger planen mere effekt i den igangværende time, går målets løft over returen højst 1 °C op pr. kvarter (et spring på flere grader fik varmepumpen til selv at gå op i effekt og skyde over målet); ned følger det straks. Og loftet over returen følger returen ned igen – højst 1 °C pr. kvarter – så et udsving, der selv varmer returen, ikke efterlader målet deroppe. Status viser »retur + 3 °C (på vej mod + 5 °C, højst 1 °C pr. kvarter)«.
- **Ventilationens spring læres i to dele:** det, selve starten flytter rummets føler, og det, hvert hastighedstrin flytter den – målt ved start, stop og store hastighedsskift (mindst halvdelen af den højeste hastighed, fx mellem dagens og nattens grænse). Den første time efter et stort skift tæller ikke i den jævne virkning. Attributter: `spring_tænd` og `spring_pr_trin` under `ventilation_virkning.rum`; `spring` er springet ved en start på dagens højeste hastighed.

**0.77.1:** kortet viser, hvor varm luften ved enheden skal være for at holde hvert ventilationsrum på dets gulv ved den højeste tilladte hastighed om dagen og om natten (»Kræver ved enheden«) – så det højeste setpunkt og de to grænser kan vælges efter målte tal. Attribut: `ventilation_styring.kræver_luft` og `luft_nu` på *Trin på stigen*.

**0.77.0:** ventilationens rum – døren og føleren læses af målingerne.
- **Døren (udledt, ingen dørføler):** et rum med åben dør følger luften ved enheden, et med lukket dør gør næsten ikke. De seneste 6 timers målinger giver koblingen, som den er nu; den bruges, når den sikkert afviger fra hele periodens (mindst 2 standardfejl) – i ventilationens hastighed og i rummets forudsigelse (sammen med det, ventilationen lægger til, mens den kører). Kortet viser »lukket«, »på klem« eller »åben«. Læringen regnes om hver time (før hver 3.).
- **Springet ved start og stop:** blæses luften ind ved gulvet, røres rummets luft rundt, og føleren kan falde med det samme (og komme tilbage, når ventilationen stopper). Den første time efter hvert start/stop måles nu for sig – før blev den kasseret som udluftning eller udskud, og rummet stod som »læres endnu«. Springet vises i kortet og bruges, når det er målt ved mindst 3 start/stop.
- **»Ingen virkning« er et måleresultat:** er der målinger nok, og har ventilationen ikke varmet rummet – eller springer føleren mere ned ved start, end den højeste tilladte hastighed giver på en time – kalder rummet ikke på ventilationen. Før kørte den på højeste hastighed for et rum, den ikke kunne hjælpe. Er virkningen over nul, men endnu usikker, bruges tallet, som det er.

**0.76.0:** COP efter effekt er en målt kurve – »lavt og længe« bekræftes af målingerne, ikke af en formel.
- **Fejlen:** effektleddet fra 0.73.0 var lagt på den målte varme. Varmens støj står på begge sider af COP = varme ÷ el, så en støjende portion ligner »høj effekt og høj COP« – og leddet blev positivt af støjen alene. På dage, modellen ikke havde set, ramte den varmen 13–18 % for højt ved høj effekt og ca. 7 % for lavt midt i området. Planen regnede derfor fuld effekt for god og rolig drift for dårlig.
- **Nu:** effektens virkning læres som en kurve over **el-effekten** (el måles præcist) med knæk, hvor husets egne portioner ligger – ikke en ret linje og ikke faste effekter. Hvert trin viser, hvor mange kørsler det hviler på, og sin usikkerhed. Planen regner med kurven: el-effekten for en given varme findes nøjagtigt (en andengradsligning pr. stykke), ikke ved gentagelse.
- **I planens egen varmeenhed:** har kilden rørfølere, læres modellen af rørfølernes varme portion for portion og bruges, som den er – før blev varmemålerens model ganget med ét fælles forhold, men forholdet mellem de to målinger er ikke det samme ved alle effekter. Løftet → effekt (*Opvarmning efter prioritet*) bruger samme portioner.
- **Kontrol med en energimåler:** har gulvkredsen en energimåler med volumentæller og ΔT, regnes dens varme for de samme portioner (liter mellem to telegrammer × ΔT), og kortet viser for hvert trin, om den er enig med planens varmemåling – og hvor den endnu ikke har målt. Døgn, hvor måleren ikke målte det samme vand (fx en åben omløbsventil), tælles ikke.
- **I huset bag integrationen** (14 døgn, 90 kørsler, ved 2 °C ude, hvert trin ved sit eget fremløb): 1,5 kW varme COP 3,4 ± 0,10 · 3,7 kW 3,55 ± 0,05 · 4,0 kW 3,2 · 4,6 kW 3,1 · 6,5 kW 3,1 ± 0,07. Bedst lige under midten af området; den laveste effekt ligger ca. 4 % under (inden for usikkerheden) – det lavere fremløb (27 mod 31 °C) opvejer næsten, at det faste elforbrug fylder mere – og fra 4 kW og op ca. 10–13 % under. Energimåleren er enig med rørfølerne inden for få procent fra 3,7 kW og op (lidt mere varme midt i området, lidt mindre i toppen) og har ikke målt ved det laveste trin endnu.
- **Kortet** viser kurven under *COP efter effekt* (★ = bedste trin); den findes som attributten `knots` på *COP-reference* (og `planens_model.knots`).

**0.75.0:** en start koster det, huset selv har målt.
- **Startens pris er en måling.** Søgningen efter en billigere fordeling talte 1 kr pr. start – et fast tal. Nu måles hver start: el og varme i opstarten og i efterløbet sat mod kørslens egen stabile drift (se *Ekstra el pr. start*). I huset bag integrationen: ca. 0,05 kWh el pr. start (12 starter, den midterste halvdel 0,00–0,11), altså 0,1–0,2 kr efter timens pris – en tiendedel til en femtedel af det faste tal. Med varmepumpens egne følere måles næsten intet (0,02): det meste af prisen er rørene mellem varmepumpen og huset, der skal varmes op igen.
- **Planen bruger tallet til timens pris:** en start i en dyr time koster mere end i en billig. Indtil huset har målt 5 starter, gælder det faste tal fra 0.73.0.
- **Kortet** viser tallet under *Effektivitet* (»En start koster«), og det findes som føleren *Ekstra el pr. start*.
- **0.75.1:** rørfølere, der melder sig ud i få sekunder, kostede hele målingen af en start (i huset bag integrationen halvdelen af starterne). Udfald på højst 10 minutter broes nu med den seneste måling.

**0.74.0:** ventilationen, der fordeler varmen, kører efter sin målte virkning – og også i blokerede timer.
- **Virkningen læres pr. rum:** hvor meget mere rummet følger luften ved enheden for hvert hastighedstrin (se *Ventilationens virkning læres af målingerne*). Før stod ventilationen altid på den højeste tilladte hastighed, og om natten kunne det være en hastighed, der slet ikke kan holde rummet.
- **Hastighed efter behov**, højst *maks. dag/nat* – eller »altid højeste« (*Ventilation hastighed*).
- **Kører også, når varmepumpen er blokeret:** den flytter den varme, der allerede er ved enheden. Kan slås fra.
- **Kortet** viser for hvert rum, hvilken hastighed der holder dets gulv med luften ved enheden nu. Linjen »Med ventilation … % varme pr. kWh el« er væk fra kortet (tallet findes stadig på trin-føleren).

**0.73.0:** lavt og længe eller kort og hårdt – afgjort af målingerne, ikke af en antagelse.
- *(Rettet i 0.76.0: effektleddet herunder var skævt af støjen i varmemålingen – se dér.)*
- **COP efter effekt, som den er målt.** Planen brugte ikke et positivt effektled (»høj effekt må aldrig gøre COP bedre«), så lav effekt blev regnet billigere, end den er. En varmepumpe har et fast forbrug til cirkulationspumpe, blæser og styring, og kompressoren er mindst effektiv på sit laveste: i huset bag integrationen er COP den samme ved 1,7 og 4 kW, selv om fremløbet er 6–8 °C lavere, og den målte el lå 11 % over planens ved den laveste effekt. Nu bruges effektleddet, når det er tydeligt (mindst 2 standardfejl fra nul, regnet pr. kørsel); ellers holdes det fast ved 4 kW som før.
- **Laveste stabile effekt er varmepumpens egen.** Før: 10 %-fraktilen af de hele driftstimer – den lave ende af, hvordan styringen plejede at køre den. Kørte styringen aldrig lavt, steg tallet, og med det planens mindste portion. Nu: den laveste effekt, kompressoren har holdt i mindst 3 hele timer med ren rumvarme (uden afrimning). Tallet er en måling og følger kalibreringen uden ±10 %-grænsen.
- **Det rolige område** (økonomi) er midten af varmepumpens effektområde – mellem den laveste effekt og den største – i stedet for 15 % over den laveste. For et anlæg, der har kørt i det rolige område, er det samme løft som før.
- **Varmen lægges, hvor den hæver rummet billigst.** Mangler et rum varme, lagde planen den i den billigste time før (kr pr. kWh). Et gulv giver en stor del af varmen seks timer senere, så den billigste time pr. kWh kan være den dyreste pr. grad. Nu vælges timen efter kr pr. °C i rummet på det tidspunkt, det mangler varmen.
- **En start koster.** Søgningen efter en billigere fordeling tæller 1 kr pr. start (fra 0.75.0: husets egen måling) og lukker en pause på højst 3 timer mellem to kørsler med varmepumpens laveste effekt, når det er billigere end et stop og en start. Den flytter hele og halve timer, ikke kun én portion. Når to planer sammenlignes, ses rummene 6 timer længere frem end planen, så varme sidst i planen ikke ser gratis ud at flytte – og finder søgningen en billigere plan inden for den rolige effekt, er det den, der er den rolige plan.
- **Mere effekt holdes ikke for småpenge.** Var mere effekt valgt sidst, blev den holdt, så længe den sparede noget. Nu skal den spare mindst halvdelen af kravet (1 kr og 5 %).
- **Styringen følger planens effekt.** Planens timer har `effekt` (kW, mens der varmes). Har planen lagt mindre end prioritetens effekt i timen, følger løftet over returen planen ned – se *Opvarmning efter prioritet*.
- **Efterprøvet** med husets egne tal i lukket sløjfe (planen regnet om hver time i 10 døgn, rummenes model som facit, samme priser hvert døgn): samme pris som før (inden for 1 %), 12 starter mod 19, og rummene kommer ikke så tæt på deres gulv. Lavt og længe sparer altså ikke noget i sig selv – timens pris afgør det – men planen regner nu rigtigt på det og kører lavt, hvor det sparer en start.

**0.72.0:** jævn drift for luft-luft – færre start og stop. Varmepumpens egne stop og følernes fald efter et stop læses af historikken (de seneste 5 døgn første gang, derefter løbende). Stigens laveste trin lægges efter det (*dybden*), planen regner uden varmepumpens egen luft på føleren (*løftet*) og med det laveste trins målte forbrug som mindste el pr. time, kørsler hænges sammen, når et stop og en ny start ikke kan betale sig (1 kr pr. start), og når der er for varmt ved enheden til *Højeste setpunkt*, holder Varmemodel én lang pause i stedet for varmepumpens mange korte. Mindste tider er nu 60 min. tændt og 30 min. slukket. Se *Jævn drift* under luft-luft-styringen.

**0.71.2:** termostaten i et rum uden telestat viser behovet. Et rum, der er *altid åben*, har ingen ventil, som termostaten skal holde åben, mens der varmes, eller åbne for cirkulationen bagefter. Stod den som de andre (gulv + bånd + 0,5 °C, og gulv + *Termostater åbnes med*, når varmepumpen er slukket), kaldte den på varme næsten hele tiden og sagde ikke noget. Nu står den på rummets gulv (+ *Jeg fryser*), så »kalder på varme« betyder, at rummet er under sit mål. Rum med telestat er uændrede, og kortet skriver *(altid åben)* ved de termostater, der kun viser behovet. Planen og varmefordelingen bruger ikke termostatens kald for de rum – kun rummets temperatur.

**0.71.1:** et rum uden telestat beholder sin termostat. Rummets termostat blev kun fundet via telestatens enhed – så et rum, hvor telestaten er taget ud af opsætningen (kredsen står altid åben), mistede sin termostat og fik ikke længere sit mål skrevet. Nu findes den også via rummets temperatur- eller fugtføler, når føleren sidder på en enhed med præcis én klimaentitet, og den får sit mål skrevet – så den viser, om rummet kalder på varme (fra 0.71.2: rummets gulv). Via følerne findes kun termostater til rum ved en vandbåren kilde, og en varmekildes egen klimaentitet er aldrig et rums termostat. En termostat valgt i opsætningen går stadig forud.

**0.71.0:** luft-luft regner med udetemperaturen og vælger selv mellem to måder at lægge varmen på – og luft-vand-planens el står i samme enhed som den målte.
- **Luft-luft: varme pr. kWh el følger udetemperaturen.** En luft-luft-varmepumpe giver mere varme pr. kWh el, når det er mildt ude. Før regnede rummenes modeller og planen med samme virkning i alle timer, og planen valgte timer efter elprisen alene. Nu ganges kildens el med 1 + tal × (ude − reference), holdt inden for 0,6–1,5. Referencen er den udetemperatur, strømmen typisk er brugt ved. Tallet (% mere varme pr. °C varmere ude) er standardtallet 2,5 % vejet sammen med rummenes egne skøn: hvert rum giver et skøn med usikkerhed, ét rum tæller højst som standardtallet, og er rummene uenige, tæller de mindre. Tallet ligger altid mellem 0 og 5 %. Planen vælger timer efter elpris ÷ varme pr. kWh el, så en mild time vinder over en kold til samme pris. Ny føler *Varme pr. kWh el, pr. grad varmere ude* (reference, målingernes vægt og rummenes skøn); planens timer har `ude_faktor`.
- **Luft-luft-planen regnes på to måder og vælger den billigste, der holder rummene.** »Billigste timer først« lægger varmen i de billigste timer før behovet – godt, når der er røde perioder at varme op til. »Tæt på behovet« lægger hver portion dér, hvor den dækker mest af rummenes mangel pr. krone – godt, når varmen ellers når at sive ud, inden den skal bruges. Den plan, der holder rummene bedst, vinder altid. Holder de lige godt, vælges »tæt på behovet«, når den sparer mindst 0,5 kr og 3 % (enhver besparelse, hvis den blev valgt sidst – så planen ikke skifter frem og tilbage om småpenge). Anlæg-kortet viser begge under *Planen: billigste timer eller tæt på behovet?*; planens føler har attributten `metode`.
- **Luft-vand: én varmeenhed.** Har kilden rørfølere, er timernes varme deres (0.62.0), mens COP-modellen læres af varmemålerens 5-minutters portioner. Måler de to ikke ens, står planens el i den forkerte enhed. Forholdet – rørfølernes varme ÷ varmemålerens i de seneste 14 døgns timer uden varmt vand, uden dage med brud – læres nu hver nat og ganges på COP-modellen i planen og i døgnets forventede COP. Timer, hvor kun varmemåleren kendes, omregnes med samme tal, og løftet → effekt og gulvkredsens flow-historik står i samme enhed. Ny føler *Varme: rørfølere ÷ varmemåler*; tallet står også på kilde-kortet. Uden rørfølere er intet ændret. (I huset bag integrationen viste varmemåleren ca. 89 % af rørfølernes varme, og planens el lå tilsvarende ca. 10 % over den målte.)
- **Rimens faktor bruges ikke oven i rørfølernes varme.** Rørfølerne måler også, mens varmepumpen afrimer – varmen, afrimningen tager fra gulvvandet, er allerede trukket fra i den varme, huset, rummene og planen regner med. Faktoren retter kun en varmemåler, der ikke tæller baglæns. (Efterprøvet på husets timer: med faktoren oven i faldt planens COP ca. 1,5 % for meget pr. grad koldere; uden den passede hældningen.)
- **Dage med brud i varmemålingen tæller ikke i COP-modellen** – som de i forvejen ikke tæller i resten af læringen.
- **Varmemodel mod jævn drift regner som planen – og på samme fod.** De to jævne regnes med planens egen formel (gulvet som lager, når det er lært), og de justeres døgn for døgn med den faktor, der får samme model til at ramme den målte el på Varmemodels egne timer. Før var Varmemodels drift målt og de jævne modelregnede, så en model, der regnede for meget el, gjorde besparelsen for stor. Faktoren står i oversigten (`faktor`), og `model_kr` er modellen uden justering. En for lang pause brydes nu også i den time, planen selv regner billigst (med gulvets tilstand og rimens faktor). Varmeprisen fulgte allerede planens timer.
- **Diagnostik.** Luft-luft-planens input (`plan_input`) er med, anonymt, og kan genkøres med `air_plan_from_dump`. Nabozoners navne er nu anonyme i begge planers input.

**0.70.0:** gulvet som varmelager – og økonomi vejer selv rolig drift mod mere effekt.
- **Planen regner med gulvet som lager.** Før var timens fremløb rum + effekt ÷ gulvets afgivelse – som om gulvet straks stod i ligevægt. Det passer kun på lange, rolige kørsler: en kraftig time mod et koldt gulv blev regnet alt for dyr, og en lang kørsel for billig. Nu er fremløbet rum + gulvets temperatur over rummet + effekt × et lært løft, og gulvets temperatur regnes time for time af den varme, der er lagt i det (de seneste to døgns målte varme og planens egen). Mere varme i en time koster derfor også noget i de timer, der kommer efter – gulvet er varmere, når de kører – og det står i timens pris. I et hus ramte den nye formel det målte fremløb med 1,7 °C i typisk fejl mod 2,7 °C; den gamle regnede el til timer ved 5 kW ca. 18 procentpoint for højt i forhold til timer ved 3,5 kW, den nye lige meget for alle effekter.
- **Tallene læres af huset selv.** Kalibreringen finder gulvets varmekapacitet (kWh varme pr. °C), dets afgivelse til rummet (kW pr. °C) og °C fremløb pr. kW af de seneste 150 fulde driftstimer (kompressoren hele timen, uden varmt vand). De bruges kun, når de rammer det målte fremløb mindst 10 % bedre end den gamle formel – ellers er der intet lager at se (fx radiatorer), tallet er 0, og planen regner som før. Ny føler *Gulvets varmelager*; tallene står også på kilde-kortet under *Anlæg*.
- **Økonomi: mange timer ved lav effekt – når det er det billigste.** Økonomi lægger stadig planen med varmepumpens rolige effekt som loft. Derefter prøver planen selv, time for time og dyreste først, om timens varme kan købes billigere i andre timer: timen tages ud, og rummene fyldes op igen i de billigste timer før det sted, de mangler varmen. Et bytte beholdes kun, når planen bliver billigere, og rummene holder lige så godt. Først inden for den rolige effekt – derefter op til varmepumpens fulde effekt og uden fremløbsloft (fremløbet følger effekten og gulvets temperatur, og det står i prisen). Mere effekt bruges kun, når den sparer mindst 1 kr og 5 % mod den rolige plan (blev den valgt i sidste plan, er enhver besparelse nok – så planen ikke skifter frem og tilbage om småpenge). Planens begrundelse siger, hvad der blev valgt og hvorfor: »økonomi: mere effekt i 3 timer (op til 5,1 kW) er 2,4 kr billigere end rolig drift (højst 3,7 kW i 9 timer: 31,1 kr)« eller »økonomi: rolig drift (højst 3,7 kW) er billigst: mere effekt i billigere timer gør ikke planen billigere«.
- **Styringen følger planen i de timer.** En time med mere end den rolige effekt er mærket `fuld` med effekten. I den står planens fremløb + 1 °C i varmepumpen, og løftet over returen er det, den lærte tabel giver for planens effekt (når tabellen ikke så højt: intet loft). Søgningen efter laveste fremløb lærer intet imens. Timen efter gælder søgningens mål og økonomiens løft igen.
- **Synligt.** Anlæg-kortets *Opvarmning efter prioritet* viser regnestykket: rolig drift mod mere effekt i timer, kWh varme og kr, og hvad der blev valgt. Planens føler har attributterne `effekt` (valget og de to rækker) og `gulv` (gulvets temperatur over rummet nu og de tre lærte tal).
- **Uden lærte tal er alt som før.** Det samme gælder, når der ikke er målt varme de seneste to døgn (gulvets temperatur kendes ikke), under isvagten (varmepumpen holdes i det rolige område) og med »jeg fryser«. Balance og komfort regner som altid med det, varmepumpen kan yde – nu også med gulvet som lager. *Varmemodel mod jævn drift* og varmeprisen regner stadig med den gamle formel.

**0.69.0:** ventilationens rum måles ved enheden (luft-luft).
- **Et rum bag en lukket dør får ikke længere varmepumpen til at skrue op.** De rum, ventilationen henter varme til (*Ventilation til rum*), får varmen fra rummet ved enheden – varmepumpen når dem ikke selv. Før talte de som alle andre rum: var et af dem under gulvet, gik stigen op (helt til øverste trin), og planen varmede for det, selv om der var varmt ved enheden og i de rum, varmepumpen selv når. Nu står varmepumpen kun for luften ved enheden: set fra den er et ventilationsrum aldrig koldere end luften ved enheden minus 1 °C (det, ventilationen selv kræver for at starte). Er der mindst 1 °C varmere ved enheden end det, rummet skal holde (gulvet, plus forvarmningen før en blokering), er resten ventilationens opgave. I et hus med to værelser bag lukkede døre skyldtes 10 af stigens 31 trin op på seks døgn kun et af værelserne, mens der var 21–22,5 °C ved enheden.
- **Er der for koldt ved enheden til at forsyne rummet, tæller behovet stadig** – som et krav til rummet ved enheden. Stigen går efter dets temperatur, tendens og forudsigelse og siger det, som det er (»… er 0,3 °C for kold til at forsyne … (gulv + 1 °C) – et trin op«).
- **Planen, stigen og »hold i rød« bruger samme regel.** Mangler et ventilationsrum varme, uden at der skrues op, står grunden i stigen (»… mangler varme, men der er varmt nok ved enheden: ventilationens opgave«) og i planens begrundelse. Rummets egen forudsigelse, dets loft og ventilationens styring er uændret. I stigens attributter er `margen` stadig rummenes egen; `ved_enheden` viser de rum, der måles ved enheden lige nu, og margenen dér.
- **Gælder, når** *Varmemodel styrer ventilationen* er slået til, ventilationen svarer, og *Føler ved enheden* er et af kildens rum (ikke »enheden«). Ellers står varmepumpen selv for rummene som før – også for rum, der ikke er valgt under *Ventilation til rum*.

**0.68.0:** planen regner med den del af gulvet, der er åben.
- **Fysikken afløser reglen om for få åbne kredse.** Varmepumpen kan ikke gå under sin laveste effekt. En mindre del af gulvet tager den kun med varmere vand: fremløb = rum + effekt ÷ (gulvets afgivelse × den åbne del). Det højere fremløb og den lavere COP står i timens pris, så planen selv vejer en billig time med en del af gulvet mod en dyr time med hele gulvet. Først når den åbne del ikke kan tage den laveste effekt ved det højeste fremløb, varmepumpen kan sættes til, bruges timen ikke (»venter kl. …: … kan ikke tage varmepumpens laveste effekt, heller ikke ved det højeste fremløb«). Før blev timen kasseret, så snart et par små rum med telestat stod lukket – også når de store kredse uden telestat sagtens kunne tage varmen.
- **Kredsene regnes som i målingen.** Mens varmepumpen kører, deles varmen mellem de åbne kredse efter deres størrelse (»kredsens vægt«) – samme regnskab, som rummenes varmeandele er målt med. Lukker nogle kredse, får de åbne tilsvarende mere, og ingen varme forsvinder i forudsigelsen. Et rum med telestat er lukket ved det, termostaten står på, mens der varmes (gulv + bånd + 0,5); et rum uden er altid åbent. Rumtjekket (målt mod ventet over 6 timer) regner kildens rum sammen på samme måde.
- **Varmt nok er gulv + bånd – prioriteten afgør resten.** Rum uden telestat får varmen, også når de er varme nok. Derfor ser planen på, hvor meget af timens varme der går til rum under gulv + bånd: økonomi kræver mindst halvdelen, balance en fjerdedel, komfort intet. Er det mindre, venter varmepumpen (»venter kl. …: rummene er varme nok – kun 17 % af varmen ville gå til rum, der mangler den (økonomi kræver 50 %)«), og et enkelt lille rum under gulvet accepteres på økonomi og balance. Reglen er til for økonomiens skyld og gælder kun, når det er billigere at vente: planen regnes også uden den, og holder den rummene lige så godt for mindst 10 % (og 1 kr) mindre – fordi de billige timer ellers går, mens rummene er varme nok, og varmen må købes dyrere bagefter – varmes der, mens strømmen er billig, og gulvene gemmer varmen (»varmer, mens rummene er varme nok: 8.2 kr billigere end at vente«). Så ender økonomi ikke dyrere end komfort. De tre trins rækker under »Prioritet« regnes med hvert sit trin.
- **Luft-luft: stigens lærte virkning kan ikke længere vælte planen.** Virkningen pr. trin er få målinger og støjer (et trin kan komme ud negativt). Planen bruger kun det, målingerne kan bære: trin, der siger mere varme pr. kWh el end et lavere trin, puljes; virkningen er mindst halvdelen og højst det dobbelte af virkningen midt i området; mere el giver aldrig mindre varme. Før kunne støjen få planen til at regne det øverste trin for næsten ingen varme, fylde alle frie timer og alligevel forudsige kolde rum – og trække naborummenes forudsigelse i den anden kildes plan med ned.
- **Styringen følger planen i timer med delvist åbent gulv.** Er kun en del af gulvet åbent, står planens fremløb i varmepumpen (timen er mærket `åben` med den åbne del). Søgningen efter laveste fremløb gælder hele gulvet og lærer intet imens; stopværnet må følge fremløbet 3 °C over planens tal.

**0.62.1:** isvagten, COP-modellen og løftet → effekt regner igen på varmepumpens egne følere (som før 0.62.0) – isvagten handler om varmepumpen selv. Ny knap *Test gulvkredsens pumpe* (vises også ved kortets knapper som »Test pumpe 2«, når gulvkredsens pumpe har en kontakt): pumpen kører nu, uanset planen, og knappen slår sig selv fra efter en time – så slukkes pumpen igen. Cirkulationens linje under indstillingerne siger »pumpen står« (termostaterne lukkes ikke længere).

**0.62.0:** én varmekilde til læringen.
- **Rørfølernes varme:** med rørfølere ved varmepumpen og varmepumpens flow regner Varmemodel varmen time for time selv: flow × (rør ud − rør ind), mens kompressoren kører eller afrimer, uden varmt vand – samme regnestykke som COP-sammenligningen. Husets og rummenes læring, rumtjekket (og dermed skævheden) og opvarmningens loft bruger den (isvagten, COP-modellen og løftet: se 0.62.1). Varmetælleren (*Varme leveret*) og COP'en med varmepumpens egne følere vises som før.
- **Tjek dag for dag:** varmepumpens egne følere og rørfølerne måler det samme vand, så forholdet mellem dem ligger normalt fast. Flytter det sig over 15 % fra niveauet, er dagen et brud: en målekæde har ændret sig (en føler, der sidder løst eller er flyttet, eller et flow, der ikke passer). Dagen bruges ikke til læring, og der kommer én besked med tallene. Ligger to dage i træk på samme nye niveau, gælder det. Eksempel: 0,89–1,00 i fem døgn, så 2,89 (rørfølerne flyttet) og 0,57 – begge dage springes over.
- Gulvkredsens energimåler bruges ikke i læringen: den sidder på gulvkredsen og ser hverken varmt vand eller bufferen. Den står i COP-sammenligningen.

**0.61.1:** gulvkredsens flow (»målt … L/min · … kW«) står på det smalle kort til venstre for røret under pumpen – før løb teksten ind i pumpens ramme og ud over kortets kant. På det brede kort er feltet bredere.

**0.61.0:** tre rettelser efter en gennemgang af hele styringen.
- **Ét rum under gulvet starter ikke varmepumpen:** kan de åbne kredse ikke tage varmepumpens laveste effekt, bruges timen ikke – heller ikke for et enkelt rum under sit krav (0.60.0's undtagelse er fjernet). Varmen kommer, når flere kredse åbner, og planen skriver, hvilke rum der går under gulvet imens (»… går under gulvet imens – det accepteres«).
- **Termostaterne står 0,5 °C over båndet, mens varmepumpen varmer** (gulv + bånd + 0,5), så kredsene er åbne, og fremløbet styrer. Planen stopper stadig selv ved gulv + bånd – telestaten er kun sikkerheden. En termostat står aldrig under gulvet: når cirkulationen efter et stop er slut, stopper gulvkredsens pumpe, men termostaterne bliver stående (før gik de til termostatens laveste).
- **Rummenes skævhed rettes løbende:** hver time går målt − ventet over 6 timer (rummodellen med den varme, kilden faktisk gav) med 10 % ind i et glidende snit pr. rum (højst 0,6 K pr. time). Forudsigelsen får skævheden lagt til, aftagende over 24 timer, så planen ikke bygger langt frem på den. Rumtjekket viser den som `skævhed`.

**0.60.0:** planen varmer kun, når gulvene kan tage imod. Står rummene med telestat ved deres lukketemperatur (gulv + bånd), og kan de åbne kredse ikke tage varmepumpens laveste effekt, bruges timen ikke – medmindre et rum er under sit krav (et reelt behov). Før kunne varmepumpen køre for ét altid åbent rum, der allerede var over målet, i korte ture med 38–40 °C fremløb. Varme til et rums krav lægges kun i timer, hvor rummets kreds er åben. Planen skriver ventetiden (»venter kl. …«), og timerne er markeret `lukket`.

**0.59.3:** gulvkredsens pumpe holdes ikke tændt af det flow, den selv trækker gennem varmepumpen (bypass ved bufferen åben); »flow i varmepumpen« tænder den kun, når den står.

**0.59.2:** COP-sammenligningen tæller ingen varme, mens kompressoren står (kun afrimning tæller) – stillestående vand ved rørfølerne i en pause blev før talt som negativ varme. Den smalle »Energi i dag« har luft mellem titel og tal.

**0.59.1:** de tre COP'er står med navn (LG-følere, rørfølere VP, energimåler) – på det brede kort i egen boks under diagrammet. Er energimålerens tal gammelt, står det nedtonet med »sidst kl.« (også flowet og målerens temperaturer ved fordeleren); tiden for det sidste rigtige telegram huskes over en genstart.

**0.59.0:** tre COP'er side om side (»COP i dag« → `cop_sammenligning`, og linjen under »Energi i dag«): varmepumpens egne følere (flow × ud − ind), varmecentralens rørfølere ved varmepumpen (flow × rør ud − rør ind – gælder også med åben bypass) og gulvkredsens energimåler (kun minutter med et friskt telegram). Hver regnes over de minutter, dens varme var kendt, mod el fra de samme minutter; varmt vand tælles ikke. Afløser 0.58.0's »fordeler«-tal.

**0.58.1:** efter en genstart tæller varmemålerens gamle tal (som Home Assistant sætter igen, fx fra MQTT) ikke som en frisk måling – først det næste telegram.

**0.58.0:** to COP'er side om side under »Energi i dag« og i »COP i dag« (attributten `cop_sammenligning`): samme el og samme minutter uden varmt vand, men varmen regnet to veje – af varmepumpens egne følere (flow × ud − ind) og ved fordeleren (gulvkredsens varmemåler, når dens måling er frisk, ellers varmepumpens flow × fordelerens fremløb − retur). Fordelerens tal passer kun, når alt vandet går gennem gulvkredsen (fx lukket T-stykke mod bufferen). I dag og i går.

**0.57.3:** gulvkredsens pumpe tændes straks, når der er flow gennem varmepumpen (over 6 L/min; indstillingen »vandets flow gennem varmepumpen«), og slukkes ikke, så længe flowet er der. Varmepumpens pumpe kan køre videre i flere minutter, efter dens status siger slukket – flowet viser det. At tænde pumpen sker også, når »Varmemodel styrer varmepumpen« er slået fra; at slukke den kun, når den er slået til.

**0.57.2:** gulvkredsens pumpe kører også, når varmepumpens egen cirkulationspumpe kører (indstillingen »varmepumpens cirkulationspumpe kører«). Så presser to pumper i serie aldrig mod hinanden, fx når en kortslutning mod bufferen lukkes.

**0.57.1:** varmemålerens temperaturer og straks-opdatering. To nye valgfri indstillinger: **gulvkredsens varmemåler – fremløb og retur**. Anlæg-kortet viser dem som »måler … °C« ved fordelerens fremløb (B) og retur (C), ved siden af rørfølerne. »Gulvkredsens flow« opdateres nu ved hvert telegram fra måleren, så kortets »målt … kW« ikke halter efter.

**0.57.0:** gulvkredsens pumpe og varmemåler. To nye valgfri indstillinger på den vandbårne kilde. **Gulvkredsens pumpe – kontakt** (fx en Shelly): med »Varmemodel styrer varmepumpen« slået til kører pumpen, mens kompressoren kører og 10 min. efter, og under cirkulation efter et stop – ellers er den slukket. Kan Varmemodel ikke se kompressoren, tændes pumpen. Hvorfor pumpen står, som den gør, står i attributten `pumpe` på »Gulvkredsens flow«. **Gulvkredsens varmemåler – flow og effekt**: så længe målingen er højst 15 min. gammel, er »Gulvkredsens flow« det målte flow, anlæg-kortet viser »målt … L/min · … kW« ved pumpen, og »ΔT hus« regnes af målerens effekt og flow. Ellers bruges skønnet fra varmebalancen som før.

**0.56.0:** tankens tab uden vandforbrug. Ny valgfri indstilling på den vandbårne kilde: **husets vandmåler** (en måler, der tæller liter eller m³ op). Med den læres tankens tab kun i timer, hvor måleren stod stille i timen og timen før, og tabet er medianen af de rolige vinduer i stedet for den fjerdedel, der falder mindst. Antallet af vinduer står i tankens model (`tab_uden_vandforbrug`) og i teksten på anlæg-kortet. En måler, der står stille i alle ti døgn, bruges ikke.

**0.55.1:** pris og plan i én visning. Boksen »Rød, gul og grøn · prisloft« er samlet med tidslinjen øverst i anlæg-kortet: prisloftet (dropdown), næste skift og kvarterer over loftet står i tidslinjens overskrift, prisstriben er farvet efter husets zone, og forklaringen af farverne ligger i fold-ud'en sammen med planens begrundelse.

**0.55.0:** resten af tekstgennemgangen, gulvkredsen i fremløbsgrafen og vagterne som skabeloner.
- **Gulvkredsen står:** når alle telestater er lukket, kan varmen ikke komme ud i huset, og varmepumpen savtakker i sin egen kreds (varmer op, stopper, køler af, starter igen). Fremløbsgrafen viser nu de perioder med grå baggrund, og advarslen hedder »Gulvkredsen står – alle telestater er lukket« i stedet for »Varmepumpen følger ikke planen«.
- **Færre gentagelser:** Hus-kortets plan viser kun, om planen er frisk og har sine input (resten står i anlæg-kortet); »COP i dag« og vinden står ikke længere på Varmekilde-kortet; »Målt ud / ind« er væk fra Fremløb (pillerne viser det); opvarmningens fold-ud hedder bare »Opvarmning efter prioritet«; »Lige nu: grøn« er erstattet af »Næste skift«; ventilationens »on« står én gang.
- **Klarere tekst:** stigens forklaring er 5 korte punkter; »n=31« for antal målinger (parentesen er kun afstanden til føleren); »kører nu: powerful, setpunkt 21,0 °C«; planens el-mål i kW el; »COP 3,0 (forv. 3,1)«; »perioder à 2 døgn« i stedet for »blokke à 48 t«; »Ekstra varmetab, når det er koldere end målt« (før »Forsigtighed ved kulde«); »Søgningens mål« i stedet for »Holder«, mens opvarmningen holder målet lavere.
- **Rækkefølge:** Anlæg: Fremløb → Varmt vand → Prioritet → Prisloft → Indstillinger → Isvagt → Jævn drift. Energitiltag: tiltagene først.
- **Kortindstilling `legend: false`** skjuler tegnforklaringen (fx på alle kort undtagen det nederste på en fane).
- **Vagterne som skabeloner:** `guard.yaml` kan nu sætte flere klimaenheder i nøddrift (fx skyen og den lokale Modbus), læser fyringssæsonens `varmer` og kan skrive beskederne på dansk. Ny `red_guard.yaml`: Rød vagt – slukker en varmekilde, der varmer i rød uden »Jeg fryser« (balance/komfort med `red_hold` undtaget). Begge ligger uden for Varmemodel med vilje: de skal virke, også når Varmemodel ikke gør.

**0.54.0:** kortenes tekst gennemgået (31 rettelser) og en funktionsliste, så afsnit ikke forsvinder.
- Forkerte tekster rettet: »må gå … under gulvet« gælder kun røde timer (ellers holdes gulvet); »kWh varme skåret fra« i stedet for »mindre end husets behov«; »højt« for varmt vand gælder altid ved *Bad nu*; formlen for gulvkredsens flow; »højst … °C på vej mod« i stedet for to slags »loft«.
- Ens enheder og ord: »kWh varme«/»kWh el« overalt, tændt/slukket som »on«/»off«, datoer som »8/12«.
- Gentagelser fjernet (W og kWh el/t på stigen, kildens navn i hver række, tom fremløbskolonne, *Jeg fryser off* to gange, planlinjen to gange).
- `tools/expected_sections.json` + `node tools/render_check.js <hassdump.json> --expect tools/expected_sections.json`: hvert korts afsnit skal stadig være der; et afsnit, der fjernes med vilje, rettes i listen i samme commit.

**0.53.1:** intet forsvinder efter en genstart (brugeren 30/11-2026: »Nu mangler telestater oversigten« – lige efter en genstart).
- De sidst regnede historiktal (gulvkredsen, kredsenes åbne-andel, nætterne, ændringerne og rummenes varmekald) gemmes og vises straks ved næste start, til de er regnet forfra.
- *Fremløb ved varmt vand* og *Fremløb over tank* får den seneste varmtvandskørsel fra historikken (de rå følere), indtil Varmemodel selv har set en.

**0.53.0:** Varmemodel står alene – det, dashboardet viste fra husets egne skabeloner, regner Varmemodel nu selv af de valgte entiteter, uanset om de kommer via Modbus, ESP32, en cloud-tjeneste eller et API (brugeren 30/11-2026: »selve varmemodellen skal kunne stå af sig selv, kun tilføjet data og entities«).
- **Varmen af flow × ΔT:** valgfri *Vandets flow gennem varmepumpen* (L/min, L/h eller m³/h) og *Cirkulationspumpen kører* på en vandbåren kilde. Så regner Varmemodel varmeeffekten (kW varme) og varmen (kWh varme, lagt sammen som Home Assistants integrationshjælper) – uden varmemåler eller skabelon. 0, når pumpen står eller flowet er under 5 L/min; negativ under en afrimning (varmen tages fra vandet).
- **Fremløb ved varmt vand** og **Fremløb over tank:** den seneste varmtvandskørsel – fremløbet og fremløbet minus tanken under kørslen, bagefter de sidste tal (start, slut, højeste fremløb, tallene ved slut og varmt vands mål).
- **Varmepris:** kr pr. kWh varme = timens elpris ÷ Varmemodels lærte COP for timen – planens egen COP (udetemperatur, fremløb, effekt og rim), ved planens effekt eller den laveste. Timerne frem står i `timer`. Ingen COP-model at holde ved lige.
- **Udluftning:** rådet (luft ud, vent, luftet, fugtigt ude, ok) af rummenes fugt (ny valgfri *Fugtføler* på rummet), udeluftens fugt fra vejrudsigten, gulvene, rød pris og varmeprisen. En udluftning registreres, når husets fugt (medianen af rummene, så et brusebad ikke tæller) falder mindst 0,5 g/m³ på 30 min. Teksten står i båndet på anlæg-kortet.
- **Afrimninger i dag** for en luft-luft-enhed uden afrimningsføler, læst af effekten (et kort dyk midt i driften).
- **Kortet** bruger Varmemodels egne målinger, når kortet ikke selv har valgt andet: varmeeffekten, udluftningsrådet og afrimningerne i dag. Kortenes egne valg (»nu / om 3 t«-knapperne og åbne afsnit) huskes i browserfanen, også når Home Assistant bygger kortene forfra (brugeren: »fanerne hopper tilbage når man navigerer rundt«).

**0.52.0:** luft-luft-stigens forbrug læres pr. blæser og setpunkt – af data, ikke lånt – og prisfarverne følger husets zone (brugeren 30/11-2026: »Ret fejl og find en løsning der er datadrevet« og »Nu kører vi både grøn og gul zone?«).
- **Forbrug pr. blæser og setpunkt:** et trin er det, du ser i stigen: en blæser på en temperatur. 14 døgns målinger af en luft-luft-varmepumpe viste, at blæser og setpunkt forklarer forbruget lige så godt som blæser og setpunktets afstand til føleren (51 % mod 50 % af variationen) – men med langt færre celler, så hvert trin har flere målinger. Trinene læres fra de seneste 14 døgns historik ved første start (et trin, der allerede er lært i driften, beholder sit tal).
- **Også lige efter en start:** forbruget læres, når indstillingen har holdt et kvarter – også den første time efter en start. Før blev de trin, stigen bruger lige efter en rød periode, aldrig lært (de bruges kun i den første time), så stigen efter data kunne aldrig komme i gang efter rødt. Målingerne viste ingen fast forskel på den første time og senere, når trinnet har holdt et kvarter. Rummenes varme pr. blæser læres stadig ikke den første time.
- **Intet lånes:** et trin uden egne målinger låner ikke længere de andre blæseres tal på samme temperatur (»delt«) eller et skøn mellem temperaturerne – blæserne trækker op til 300 W forskelligt ved samme temperatur. Et trin bruges først med mindst 3 målinger; indtil da kører den faste stige (som lærer trinet på et kvarter), og kortet siger, hvilke trin der mangler. Trinlisten viser antallet af målinger (`w_målinger`) og det tal, stigen efter data regner med, når samme blæser er målt lavere på en højere temperatur (`w_brugt`, puljet).
- **Prisfarverne:** prisstrimlen og luft-luft-kortets kWh el pr. time farves efter husets egen zone (grøn/gul/rød, samme som boksen øverst og planen). Før farvede strimlen selv efter tredjedele af alle viste priser i dag og i morgen tilsammen, så en billig morgendag gjorde aftenens grønne timer gule. Boksen øverst skriver zonen på dansk.
- **Mobil:** tryk eller hold på en time, en søjle eller et punkt i kortene, og teksten (fx timens pris) står over fingeren; glid hen over timerne for at se dem efter hinanden. På pc er det stadig musens hover-tekst.

**0.51.0:** rørfølerne og varmt vands el som Varmemodels egne følere – og udluftningsfilteret ved luft-luft-enheden (brugeren 30/11-2026: »Ja gå i gang« på det, der manglede fra gennemgangen).
- **Rørfølerne:** valgfri *Rørføler: varmepumpen ud* og *… ind* på luft-vand. Varmemodel udstiller alle fire rørfølere (varmepumpen ud, fordeler ind, fordeler retur, varmepumpen ind) holdt over korte udfald – den sidste gyldige værdi i op til 30 min., og urimelige værdier som 85 °C springes over – og forskellene i K: ΔT fordeler, ΔT varmepumpe, fremløbs- og returblanding. Anlæg-kortet bruger dem af sig selv, når A–D ikke er sat i kortet. Så behøver kort og grafer ingen egne skabeloner.
- **Varmt vand el og Elpatron el:** tællere i kWh el. Den første er varmepumpens el, mens den laver varmt vand, plus elpatronen; den anden er elpatronen alene. Til statistik pr. døgn.
- **Udluftning ved luft-luft-enheden:** et fald, der begynder fra 30 min. før til 30 min. efter, at rummets luft-luft-enhed stoppede eller skruede ned til højst 40 % (fra mindst 150 W), er enheden og ikke en udluftning. Ved enheden blev ellers halvdelen af timerne udeladt af rummets model – netop afkølingen efter et stop, som planen skal kende i røde perioder. Udluftningen regnes igen for de seneste 9 døgn ved første start.

**0.50.2:** ude, snit de næste 24 timer, som egen sensor (brugeren 30/11-2026: »Jeg mangler 24h ude gennemsnit«).
- **Sensoren** *Ude, snit næste 24 t* (`outdoor_24h`): middel af vejrudsigtens næste 24 timer – samme tal, som fyringssæsonen vurderes på (attributten `døgnets_middel`). Har vejrudsigten under 12 timer, er det udeføleren nu (`vejrudsigtens_timer` = 0). Den har historik og kan vises i grafer.
- **Anlæg-kortet** viser den i ude-boksen som »snit 24 t« ved siden af »ude nu« uden opsætning. Boksen viser højst tre tal, så der er plads til én ekstra føler fra `extra`.

**0.50.1:** stigen efter data bygger kun på fakta (brugeren 30/11-2026: »Det er noget et større datagrundlag er nødt til at beslutte, baseret på fakta og ikke noget vi tror, eller har set i en kortere usammenlignelig periode«).
- **Større datagrundlag:** rummenes varme pr. blæser læses fra de seneste 14 døgns historik. Det sker med de samme stramme filtre som virkningen pr. trin: ingen afrimning, udluftning, skift i ventilationen eller anden styring, og udskud kasseres. Bagefter lærer stigen videre løbende.
- **Sikkert:** en blæser tæller først i et rum, når den er målt i mindst 8 kvarterer på mindst 3 døgn.
- **Kun reelle forskelle:** blæserne sammenlignes med rummets fælles middel, og kun den del af forskellen, der er større end usikkerheden (2 standardfejl), tæller.
- **Ikke-målte blæsere:** en blæser uden det grundlag regnes højst så god som den dårligste målte.
- **Sammenligneligt:** den første time efter en start lærer stigen ikke af, hverken forbrug eller varme, for opvarmningen efter et stop er ikke drift. Powerful er nu sit eget trin i historikken; før blev det talt som højeste blæser. Forbruget på samme blæser regnes stigende med temperaturen: målinger, der siger andet, er taget under forskellige forhold og puljes.
- **Indtil fakta er der:** den faste stige. Kortet siger, hvad den venter på, og tabellen »Rummenes varme pr. kWh el for hver blæser« viser usikkerhed, kvarterer og døgn.

**0.50.0:** stigen efter data (brugeren 30/11-2026: »modellen må gennemskue om powerful og lavere setpunkt er bedre end højere setpunkt og high«).
- **Hvad den ser på:** blæsernes målte varme i hvert rum pr. kWh el (»Rummenes varme pr. kWh el for hver blæser«) og hvert trins lærte forbrug. Et trin giver et rum varme = trinnets el × blæserens varme i rummet.
- **Hvilke rum:** de rum, der er under målet (gulv + forvarmning), vægtet efter hvor meget de mangler. Er intet rum under, tæller det koldeste (rum inden for 0,1 °C af det deler).
- **Rækkefølgen:** trinene sorteres efter den varme, de giver dé rum. Trin, som et andet trin slår på både forbrug og varme, fravælges. Op går til det trin, der giver mest ekstra varme pr. ekstra watt; ned går ét trin ned i rækkefølgen. Planens trin er det billigste, der giver planens varme. Powerful er et trin som de andre: den faste regel »powerful kun på vej op« gælder ikke længere, når data bestemmer.
- **Eksempel med lærte tal fra 30/11:** High giver det fjerne rum 0,05 °C pr. kWh el, powerful 0,74. Er det rum koldest, går stigen fra High direkte til powerful, ikke til High på en højere temperatur. Er et af de nære rum koldest (High 0,70 mod powerful 0,63), bliver det High.
- **Hvornår:** når forbrug og virkning er lært (egne eller delte målinger) på alle trin, og mindst to blæsere har 8 kvarterer i de rum, der mangler varme. Ellers kører den faste stige som før.
- **Kortet:** trin-listen står i dataenes rækkefølge med varmen pr. time til de kolde rum. Overskriften viser, hvilke rum der sorteres efter, og hvor mange trin der er fravalgt.

**0.49.2:** økonomiens tal gælder kun i røde timer (brugeren 30/11-2026: »Imens der må varmes skal gulvet rammes i alle rum og inden rød forvarmes til +1«). 0.45.0–0.49.1 lod rummene ligge op til økonomiens tal under gulvet hele døgnet. Den 30/11 planlagde luft-luft-kilden 1. sals rum til 18,4–18,9 °C hele natten mod gulvet 19,5.
- **Mens der må varmes:** grænsen er gulvet på alle prioriteter, i planen og på stigen. Stigen måler igen rummene mod gulvet på økonomi; 0.49.0 målte mod gulvet minus økonomiens tal.
- **Før en blokering:** rummet forvarmes med det, det falder i blokeringen, højst »rum må svinge over gulvet med« (fx 1,0 °C). Både planen (sidste frie time før blokeringen) og stigen (1–4 timer før) gør det.
- **I blokeringen:** rummet må gå ned til gulvet minus det største af økonomiens tal og »må gå under gulvet i røde timer«. Tallene bestemmer altså kun, hvor langt rummet må falde i rød, ikke hvor meget der forvarmes.
- **Efter en blokering:** rummet varmes op fra blokeringens slut. Timerne, mens det er på vej op, er ikke et problem, og planen henter dem ikke ind med mere forvarmning før blokeringen. Planens tekst siger, hvornår rummene er på gulvet igen.
- **Den vandbårne kilde:** erfaringens »for koldt« og »holdt« måles også mod gulvet. Husets behov regnes heller ikke længere med økonomiens tal trukket fra. Husets økonomi-tal står på 0, så intet ændres for huset i dag.
- **Navnene:** »Økonomi: må gå under gulvet i røde timer med«. Entitets-id'erne er de samme.

**0.49.1:** erfaringen kan nu faktisk samles. I 0.49.0 talte en time kun, når målet stod præcis på erfaringen, og alle rum lå over gulvet på én gang. Det skete næsten aldrig: 23.–30/11 fulgte målet retur + 3 °C i 60–80 % af de 7–15 varmetimer i døgnet.
- **Hvad der tæller:** en times drift tæller nu, når erfaringen er det øverste i varmepumpen – også mens opvarmningens rolige trin ligger under den – og intet rum er under grænsen og faldende.
- **Hvad der stadig ikke tæller:** planens forvarmning og et værn over erfaringen.
- **Hvad der kan forventes:** med samme data som i ugen 23.–30/11 tæller ca. 9 af 11 varmetimer i døgnet. Hvis rummene holder, prøves 1 °C mindre ca. hver 1.–2. døgn pr. udebånd.
- **Hæv og afvis prøve kun, når fremløbet er ved erfaringen:** erfaringen hæves, og en prøve dømmes, kun når fremløbet står ved den. Ligger opvarmningens rolige trin under, er det ikke erfaringen, der holder rummet nede.
- **Loftet:** er loftet kommet under målet, følger målet altid med ned.

**0.49.0:**
- **Fremløb efter erfaring** (brugeren 30/11-2026: »hvis erfaring siger loft 34, så gå efter 34 og stille og roligt få erfaringer for 1 grad mindre«). Gulvet viser en ændring først efter ca. 3 timer, så målet flyttes ikke længere frem og tilbage inden for en kørsel. Det erstatter »søg laveste«, som justerede på minutter:
  - Hver kørsel starter på erfaringen for udetemperaturens 5-graders bånd. Uden erfaring starter den på loftet (det lærte fremløb + margen).
  - Målet holdes hele kørslen. På økonomi og balance når det skrevne mål stadig erfaringen i rolige trin fra returen, og kun opad.
  - Målet hæves 1 °C, når et rum har været under grænsen i en time uden at være på vej op. Erfaringen hæves med. Et bad eller en udluftning gør det sjældent.
  - Har erfaringen holdt rummene i 6 timers drift, prøves 1 °C mindre. Tiden tæller først 3 timer efter, at målet blev sat, så gulvet har nået at vise det. Holder prøven i 3 timers drift, er den den nye erfaring. Ellers går målet tilbage, og værdien prøves først igen efter 3 døgn.
  - Kompressorstop efter længere drift hæver stadig målet. Det gør gulvenes neutrale retur + løftet (bunden) og loftet også. Kortet viser erfaringen, prøven, og hvor mange timer den har holdt.
- **Stigen på økonomi bruger planens grænse:** rummene måles mod gulvet minus kildens økonomi-tal, ligesom i planen. Ellers indhentede stigen med fuld kraft det, planen havde sagt var i orden. Den 28/11 kørte den powerful med 1,2–1,4 kWh el/t lige efter de røde perioder mod planens 0,7–1,0.
- **Rummenes varmekald på luft-luft-kilden** (fanen Energitiltag): hvor stor en del af kildens driftstid hvert rum var under gulvet + båndet. Det er samme regning som kredsenes åbne-andel. Rummodellens afkøling (°C/t ved 20 K) og vindens tillæg (% pr. m/s) står ved siden af, så det ses, hvor isolering og tætning har mest at hente.
- **I går mod normalt:** el-føleren for i går har planens el og det normale for udetemperaturen. Det normale er medianen af kWh el pr. graddøgn de 14 døgn før. Kortet viser det, og over 30 % mere end normalt giver ⚠️.

**0.48.0:**
- **Færre skrivninger:** reserven til tænd/sluk (fx producentens sky) får ikke længere en ekstra kommando lige efter Varmemodels eget skift, når den primære (fx Modbus) allerede står som ønsket. Skyen viser skiftet først nogle minutter senere. I en blokering skrives der stadig ad alle veje.
- **Fremløbet vipper ikke:** efter et løft går fremløbsmålet tidligst 10 min. efter ned igen. Op går stadig med det samme, og et mål over loftet sænkes straks.
- **Termostater:** en termostat, der ikke viser sit mål (fx slukket), får ikke skrivninger i blinde.
- **Hold-timer i luft-vands plan:** på balance og komfort lægger planen varme i de blokerede timer, hvor et rum ellers kom mere end *røde timer*-tallet under gulvet – samme regel som luft-luft. Gulvet er langsomt, så planen begynder i god tid, og styringen følger planens hold-timer. Den målte regel er stadig med som reserve. På økonomi og over prisloftet varmes der aldrig i blokerede timer.
- **Stigen med få niveauer:** luft-luft-stigen har temperaturer i hele grader og kun den laveste og den højeste blæser (+ powerful). Halve grader og de mellemste blæsere gav næsten samme effekt. Med to blæsere og powerful er det 9 trin i stedet for 15, og der skrives sjældnere til enheden.
- **Hvad mangler, og hvornår:** *Status* har attributten `venter` med de tal, der ikke kunne regnes ud endnu, og rummenes sol. Hvert punkt viser, hvad det mangler, og den natlige kalibrering, hvor det ventes, regnet ud fra tallets egne krav. Fx: vind og sol for huset, 10 af 15 blokke à 48 t. Kortet viser punkterne under *Varmemodel: delvis*. Status og tekst bevares hen over en genstart.
- **Koden er delt op efter ansvar:** varmt vand, den vandbårne kilde, luft-luft, opsamling og kalibrering, visning, beskeder, pris, vejr og husets knapper ligger i hver sin fil. Adfærden er uændret.

**0.47.1:** føleren *Priszone* opdateres ved hvert kvarter i hændelsesløkken (0.47.0 skrev en fejl i loggen hvert kvarter); rørfølere på 85 °C og derover springes over; rum uden for planen og uden gulv får intet *Gulv*-tal; knappen *Overtag hjælperne* forsvinder, når der ikke er mere at overtage.

**Rettelser og visning (0.47.0):**
- Planen ser mindst et døgn frem: indtil morgendagens priser kommer, anslås de med samme time dagen før (mærket »anslået« på kortet).
- Elpatronen alene var ikke en opvarmning: 30/11 kl. 06:47 slukkede Varmemodel midt i en opvarmning ved 42,4 °C. Nu kører den færdig.
- »Søg laveste«-teksten bruger målingen nu – ikke den, søgningen sidst regnede på.
- *Hvem bestemmer fremløbet*: det rum, der holder søgningen oppe, og reglerne i brug, pr. døgn og 7 døgn (attributten `bestemmer` på gulvkredsens føler, vist på Energitiltag).
- Styringens binding står i planen: fx »styring: on til kl. 12:48 (holder mindst 60 min. tændt)«.

**Prioriteten bestemmer, hvad der sker i blokerede timer (0.46.0):**
- **Økonomi** varmer aldrig i en blokeret periode. Rummene må falde.
- **Balance og komfort** må varme i en blokeret periode, når et rum er målt mere end »Må gå under gulvet i røde timer med« under sit gulv – til rummet er 0,3 °C over den grænse igen. Aldrig i et kvarter over prisloftet. Planen lægger det nødvendige i de blokerede timer og mærker dem »hold«.
- Den anbefalede styring har attributten `red_hold`, så en ekstern vagt kan se, at varmen i en blokeret periode er Varmemodels egen.
- **Kredsenes åbne-andel** viser også rum uden telestat, simuleret: hvor stor en del af tiden rummet var under gulvet + båndet, altså hvor meget en telestat ville have kaldt.
- Planens tekst om et rum under grænsen viser den grænse, der gælder.

**Rettelser efter en uafhængig gennemgang (0.45.0):**
- **Forudsigelsen følger naborummene.** Et naborum, der selv er et rum i Varmemodel, regnes med sin egen forudsigelse time for time – ikke med temperaturen nu i hele perioden. Rum ved siden af en luft-luft-pumpe blev før regnet 1–2,5 °C for varme, når pumpen stod i en blokering. Afprøvet mod fire røde aftener: fejlen ved blokeringens slutning faldt fra 1,05 til 0,57 °C.
- **Under gulvet: det største tal gælder.** »Økonomi: må gå under gulvet med« og »Må gå under gulvet i røde timer med« lægges ikke længere sammen. Økonomi-tallet gælder kun på prioriteten økonomi, og en luft-luft-kilde kan have sit eget tal. Kortet viser, hvad tallene giver.
- **»Jeg fryser« er en manuel tilsidesættelse.** Den gælder i alle sine timer og varmer også i blokerede timer og over prisloftet.
- **Varmt vand har en vagt på virkningen.** Er varmt vand slået til, uden at varmepumpen varmer, og uden at tanken stiger i 20 minutter, kommer der én driftsbesked, og kortet viser det. Når varmepumpen går i gang, rettes tankens startgrænse til det, der blev set. En opvarmning er aldrig færdig før 20 minutter efter starten, så en forsinket elpatron når at komme med.
- **Kendte priser holdes.** Afviger priskildens liste fra de kendte timers pris (fx uden tariffer lige efter en genstart), bruger planen de sidst kendte priser i op til 30 minutter.
- **Beskeder kun om det, der ligger fremme.** Et problem, der allerede er begyndt, giver ingen besked.
- **Kalibreringens værn gælder pr. døgn.** Flere kalibreringer samme døgn måles mod tallet ved døgnets første.
- **Kredsenes åbne-andel** på *Energitiltag*: så stor en del af tiden med rumvarme kaldte hver telestat på varme, pr. døgn og for de seneste syv døgn.
- Kortene viser de skrivninger, der faktisk er sendt til varmepumpen i dag.

**Gennemgang af visningen (0.44.0):**
- Advarslen »følger ikke planen« måles mod den anbefalede styring, så Varmemodels egne mindste tænd- og sluktider ikke giver en advarsel.
- Hver ændring på *Energitiltag* er et fold-ud med forskellen i overskriften.
- Varmepumpens status og varmt vand vises som on/off. Husets noter viser **fed** tekst. Prioriteten er en dropdown på hus-kortet.
- Rumkortet viser luft-luft-kildens »°C/t når den kører« og »over 1000 t«, når tidskonstanten ikke kan måles.
- Stigens begrundelse skelner mellem »under gulvet« og »mangler forvarmning før blokeringen«.
- Det viste varmt vand opdateres efter Varmemodels egen skrivning.
- Rummets vindled må højst stå for halvdelen af rummets afkøling ved snitvinden.
- **0.44.1:** falder tanken under »mindst« (fx flere bade i træk), lægges planen for varmt vand igen med det samme – ikke først ved næste kvarter.
- **0.44.2:** klokkeslæt i indstillingerne (fx nat begynder/slutter) er dropdowns med hele timer i stedet for tidsfelter. Et rum, der er varmere end ventet, er en oplysning og ikke en advarsel. Det faste led i varmebehovet vises som »Varme ud over varmetabet«, når det er et forbrug.
- **0.44.3:** en opvarmning af varmt vand er i gang, så længe tanken stadig stiger mod målet – også efter varmepumpen selv er stoppet. Har kompressoren sin egen grænse under målet, og tager en elpatron resten, slukker Varmemodel ikke længere, før målet er nået (eller tanken har stået stille i 6 minutter).

**Luft-luft i rummodellen (0.43.0):** for rum med en luft-luft-kilde lærer rummodellen et led mere: timer, enheden kørte (el ≥ 0,15 kWh i timen tæller som en hel time). Blæseren flytter varm luft også på de lave trin, og den varme følger ikke kWh el.
- **Uden leddet** endte varmen i rummets »gratis varme«. Så blev rummene forudsagt til at holde meget bedre, når enheden stod, fx i røde perioder, og planen forvarmede for lidt. Med leddet er den gratis varme reel, og planen varmer op før lange blokeringer (op til fuld effekt). Kan rummene ikke holde gulvet minus rød-tillægget, siger den det.
- **Afprøvningen** tester nu også modellen i 4 timer uden varme. Attributterne `uden_varme_præcision_4_timer`, `uden_varme_skævhed_4_timer` og `uden_varme_vinduer` viser resultatet, og rumkortet viser ⚠ ved mindst 0,3 °C skævhed.
- **Afprøvningen** følger desuden læringens opstilling: starten er timen før tilførslen. Før var tilførslen forskudt én time.
- **Anlægskortet** viser gulvkredsens flow ved pumpen.
- **Rummets egen vind (0.43.1, 0.43.2):** når vinden er kendt i mindst 30 % af et rums brugbare blokke, lærer rummodellen rummets ekstra afkøling pr. m/s (`vind_afkøling_pr_ms`, °C/t ved 20 K, og `vind_snit_ms`).
  - Afkølingen i modellen er afkølingen ved rummets snitvind. Planen regner vejrudsigtens vind med time for time for det rum. Husets fælles vindfaktor bruges så ikke for rummet.
  - Leddet bruges kun, når det er positivt, højst 0,15 og mindst dobbelt så stort som usikkerheden.

**Gulvkreds og ændringer (0.42.0):** med fordelerens fremløb og retur valgt på en vandbåren kilde (og en varmemåler) får kilden sensoren *Gulvkredsens flow* (L/min).
- **Flowet** regnes af varmebalancen: varmen i timen ÷ (4,18 × fremløb − retur). Det regnes kun i timer med rolig drift: kompressoren kørte hele timen, intet varmt vand, højst få minutters afrimning, gulvkredsens pumpe kørte, hver telestat var helt åben eller lukket, og der var mindst 1,5 °C over fordeleren.
- **Sensoren** viser den seneste rolige time (ukendt, når den er over to timer gammel). Attributterne har:
  - `typisk`: flow pr. mønster af åbne kredse over 7 døgn, fx »alle åbne« og »Soveværelse lukket«
  - `nætter`: kl. 21 → 06 i 14 nætter, med varme, ude, hvert rums stigning og stigningen i forhold til rummenes snit, telestaternes åbne timer og flowet pr. mønster
  - `ændringer`: før/efter for hver begivenhed i tiltagskalenderen. Det er medianer af op til fire hele nætter på hver side og flowet pr. mønster fire døgn på hver side.
- **Begivenheder med »ignorer«** (fx følere i en kop) tæller ikke med i flowet.
- **Fra 0.42.1:**
  - Timen efter en opstart tæller ikke, fordi kompressoren også skal have kørt hele timen før.
  - Varmecentralen (*Rum med varmecentralen*) er ikke med i rummenes snit.
  - En begivenhed, der nævner en anden kilde, vises ikke under denne kilde.
- **Kortet** *Energitiltag* viser flowet nu, en graf over nætterne med ændringerne som nummererede streger og en før/efter-tabel pr. ændring.
- Alt regnes forfra hver time ud fra HA's timestatistik (21 døgn).

**Sol i planen (0.41.0):** vejrudsigtens skydække og UV giver solen time for time, regnet som i kalibreringen: 1 − skydække/100 i dagslys og 0 om natten.
- **Rummene:** et rum med et sikkert lært sol-led (°C pr. time med klar sol) får solen med i forudsigelsen time for time. Sikkert betyder positivt, højst 1 °C pr. time og mindst dobbelt så stort som usikkerheden. Et usikkert sol-led lægges som gennemsnit i rummets gratis varme, så snittet stadig passer.
- **Huset:** når husets *gratis varme fra solen ved klar himmel* (kW, fra vejr-fittet) er lært og sikkert, trækkes solen i forhold til normalen fra varmebehovet. Solrige timer kræver mindre varme, og overskyede timer og nætter lidt mere.
- **Læring:** sol-leddet læres kun af blokke med vejrdata, så en time uden data tæller ikke som »ingen sol«. Afprøvningen af rummodellen regner solen med på samme måde.
- **Visning:** *Plan nu* har attributten `sol` (`hus`, `rum`, `kw_klar` eller `grund`), og planens timer har `sun` og `sun_kw`. Begrundelsen nævner solen fra 0,5 kWh varme over eller under normalen.

**Vind i planen (0.40.0):** når husets *ekstra varmetab pr. m/s vind* er lært (15 blokke à 48 timer med vejrdata), regner planen vejrudsigtens vind med. Hver time får en varmetabsfaktor (1 + w·vind) ÷ (1 + w·middelvind), hvor w er det lærte tal, og middelvinden er kalibreringens gennemsnit. Ved husets normale vind er faktoren 1, i blæst over 1 og i stille vejr under 1, begrænset til 0,85–1,25. Faktoren ganges på husets varmebehov og rummenes afkøling mod ude for alle varmekilder. Tallet bruges kun, når det er positivt, højst 8 % pr. m/s og mindst dobbelt så stort som sin usikkerhed. *Plan nu* har attributten `vind` (`brugt`, `pct_pr_ms`, `middel_ms` eller `grund`), og planens timer har `wind` (m/s) og `loss` (faktoren). Begrundelsen nævner vinden, når den flytter varmetabet mindst 3 % i en time, og kortet viser »i planen« ved tallet.

**Kvarterer over prisloftet uden ekstra sensor (0.39.0):** er der valgt et prisloft (*Prisloft (tal-hjælper)*), men ingen entitet med blokerede kvarterer, regner Varmemodel selv kvartererne ud: dem, hvor elprisen (prisentitetens kvarterspriser – eller timeprisen i alle timens fire kvarterer) ligger strengt over loftet. Planen behandler dem præcis som kvartererne fra en entitet (en time med mindst 2 er blokeret, delvist frie timer, røde perioder), og fanen viser antallet. Status-føleren har attributten `prisloft` med `kvarterer` (fra det igangværende kvarter og frem) og `regnet_af` (`elprisen` eller `entitet`). Med en prisentitet inkl. tariffer, fx Energi Data Service, er der så ikke brug for egne skabeloner til pris og prisloft.

**Blokerede kvarterer (0.16.5):** vælg en sensor med attributten `kvarterer` (starttider for blokerede kvarterer, fx over et prisloft). En time med mindst 2 af dem planlægges som blokeret, så varmen lægges i timerne før – i stedet for en kørsel, der klippes over midt i timen. *Blokering lige nu* stopper stadig varmen præcist i de enkelte kvarterer. **Delvist frie timer (0.25.0):** ligger de blokerede kvarterer samlet i den ene ende af timen, og er mindst to kvarterer frie (rødt fra 06:30 eller rødt til 21:30), bruger en vandbåren kilde den frie del – men kun som fortsættelse af nabotimen på den frie side, så varmepumpen ikke stopper en halv time før blokeringen efter en hel nats forvarmning og aldrig starter for en halv times skyld. Timen har `free` (fx 0,5) i planen, varmen i den er timens kWh ved samme effekt og fremløb som nabotimen, prisen er de frie kvarterers (når prislisten har kvarterspriser), *næste stop* og opvarmningsvinduet viser det røde kvarter (06:30), og styringen er blokeret i de røde kvarterer – også uden en *Blokering lige nu*-entitet. Luft-luft-kilder regner stadig hele timen som blokeret. Rødt vises med kvarterer (0.17.2): *Plan nu* har attributten `røde_perioder` (timeplanens blokerede timer + de blokerede kvarterer, fx 06:30–10:15), kortet viser rød start og slut med minutter og tegner rødt pr. kvarter i fremløbsgrafen, og *næste start* flyttes forbi et rødt kvarter (planens time kl. 10, men 10:00–10:15 rødt → start 10:15).

**Blokering lige nu (0.15.0):** ud over timeplanen (*Blokeringsentitet*) kan en entitet blokere lige nu – fx en prisstatus, der er rød, når kvarterets pris er over et loft. Varmepumperne slukkes/startes ikke, mens den står i en af *Blokerende tilstande*, og planen regnes straks igen, når den skifter.

**Prioritet, luft-luft (0.29.0; før »Opstart« rolig/hurtig, 0.16.0):** hver luft-luft-kilde har samme valg som huset og varmt vand – *økonomi*, *balance* eller *komfort* – så kompromiset vælges ens alle tre steder. Det afgør, hvor hårdt stigen går til, når et rum er under sit gulv:
- **Komfort** (før *hurtig*): et trin op hvert kvarter, til rummet er over gulvet.
- **Balance** (før *rolig*, standard): stigen starter ved planens trin (det trin, hvis lærte forbrug dækker planens varme) – højst midt på stigen, til virkningen pr. trin er lært – og kører aldrig under planens trin, mens et rum er under gulvet. Hvert trin holdes mindst en halv time, og der går kun et trin op, når det koldeste rum under gulvet ikke stiger mindst 0,2 °C/t (målt de seneste 30 min.). Et højere trin, der ikke er afprøvet, sættes ned og prøves først.
- **Økonomi:** som balance, men trinnet holdes, så længe det koldeste rum stiger mindst så hurtigt, som planen selv regner med i den kommende time (planen har valgt timer og mængde efter pris) – aldrig strengere end balance. Rummet kommer senere op, for mindre el.

Planen bruger stigens lærte virkning pr. trin (°C pr. kWh el): giver de høje trin mindre varme pr. kWh el, spreder den varmen over flere timer på lavere trin (mindre el); indtil mindst tre trin er lært (med egne eller delte tal – ikke skøn), regner den for økonomi og balance med højst midterste trin. *Jeg fryser* bruger altid øverste trin. Et gammelt valg oversættes selv (rolig = balance, hurtig = komfort), og den gamle entitet fjernes.

**Blød start (0.14.0–0.36):** udgået i 0.37.0. Valget *Fremløb efter start* (fra / til / test / søg laveste) og sammenligningen af bløde og almindelige starter er fjernet: fremløbet efter start følger nu husets prioritet (se *Søg laveste fremløb*), og opvarmningens løft over returen har afløst den faste rampe på 2 °C pr. kvarter.

**Varmemodel styrer varmepumpen (vandbåren, 0.13.0):** vælg også *Tænd/sluk* (varmepumpens climate-entitet) i opsætningen. Så får kilden kontakten *Varmemodel styrer varmepumpen*: Varmemodel tænder (varme) og slukker efter den anbefalede styring (mindst 60 min. tændt, 30 min. slukket, højst én ændring pr. 15 min., slukker straks i blokerede timer, højst 10 skift pr. døgn) og skriver fremløbet. Termostater, varmt vand og cirkulation styres fortsat af egne automationer; slå din egen tænd/sluk-automation fra, mens kontakten er til, og lad en vagt slå kontakten fra og din automation til ved fejl.

**Isvagt (0.27.0):** en luft-vand-varmepumpe kan ise til, når afrimningerne ikke får lamelfladen ren – så vokser isen fra gang til gang, og til sidst sidder den i en isblok. Føleren *Isvagt* (på en vandbåren kilde med kompressor- og afrimningsføler) holder øje med det ud fra de samme 5-minutters portioner som COP i stabil drift:
- En **driftscyklus** går fra en afrimning eller start til den næste afrimning, varmt vand eller stop. For hver cyklus måles ydelsen i procent af husets egen COP-model (samme udetemperatur, fremløb og effekt): *ren flade* de første 15 minutter, *sidst* de sidste 10 minutter, når rimen har sat sig, og *snit* over hele cyklussen.
- Der er ingen fast grænse for ydelsen: en cyklus er **lav**, når den rene flade eller snittet er ringere end ni ud af ti af husets egne cyklusser de seneste 30 døgn (uden de seneste 12 timer). Enkelte lave cyklusser er almindelige – tung rim en fugtig aften klarer afrimningen selv.
- Det usædvanlige er, at det bliver ved: tre lave i træk vises som `watch` (»følg«), og lave cyklusser i træk i seks driftstimer er `ice` (»is?«). Pauser tæller ikke med – er varmepumpen iset til, er den det også efter en rød periode. Mens et løb af lave cyklusser varer, holdes grænserne fast, så en lang tilisning ikke selv flytter grænsen for, hvad der er lavt.
- Ved `ice` sendes én driftsbesked (`varmemodel_varsel`, `type: drift`) med tallene; en ny sendes først, når ydelsen har været normal igen.
- Attributterne har de seneste cyklusser (`start`, `min`, `ude`, `kw`, `ren_pct`, `slut_pct`, `snit_pct`, `lav`), husets normale og lave niveau, antal lave i træk og døgnets afrimninger (antal, typisk afstand og varighed). Anlæg-kortet viser det i boksen *Isvagt*.
- **Rimens pris (0.29.0):** under en afrimning vender varmepumpen kredsen og tager varmen til at smelte rimen fra gulvvandet – fremløbet er koldere end returen. Varmemåleren tæller ikke baglæns, så den varme ses ikke i nogen COP. Isvagten måler den for hver afrimning uden flowmåler: vandets flow skønnes af varmeeffekten ÷ (frem − retur) lige før afrimningen, og (frem − retur) lægges sammen, til fremløbet igen er varmest (kræver *Returtemperatur*). Medianen over de seneste 30 døgn (`afrimning_tager_kwh_varme`) og døgnets sum (`rim_24t_kwh_varme`) står på isvagten. Kalibreringen lærer, hvor mange afrimninger der er pr. kWh varme i hvert udebånd (under 0, 0–3, 3–6, over 6 °C; bånd med under 20 kWh varme tæller ikke). Sammen giver de planens faktor (`rim_faktor`): hvor meget af den målte varme huset reelt får ved udetemperaturen i forhold til gennemsnittet – husets og rummenes modeller er lært af den målte varme og har gennemsnittets rim med i sig. I rimvejr rummer en time tilsvarende mindre og koster mere pr. kWh, huset får (planens timer har `frost`, og `cop` er for den varme, huset får); i mildt vejr omvendt. Der er ingen faste tal i det.
- **Faldet frem mod afrimningen (0.30.0):** det dyre er ikke kun selve afrimningen, men at ydelsen falder, mens rimen sætter sig. Isvagten viser den rå COP de første 15 minutter af en cyklus mod de sidste 10, delt i husets rolige og hårde cyklusser (under/over median-effekten, kun rimvejr og cyklusser på mindst 30 min., mindst 6 i hver gruppe) – attributten `ydelse_mod_afrimning` og en linje i boksen *Isvagt*.
- **Isvagten holder igen (0.29.0):** står isvagten på `watch` eller `ice`, hæver planen ikke fremløbet over det almindelige loft, uanset *Prioritet* – en flade, der ikke bliver ren, skal ikke presses hårdere. Det står i planens begrundelse og på isvagten (`fremløb_holdes`), og det slipper af sig selv, når ydelsen er normal igen.
- Regnes hvert kvarter. I et hus, hvor varmepumpen frøs til i februar 2026, faldt ydelsen jævnt i ca. 30 timer før optøningen – så længe i forvejen kan det ses.
- **Luft-luft uden afrimningsføler (0.27.1):** afrimningerne læses af el-effekten – et kort dyk midt i driften, hvor effekten falder til under halvdelen i 1–12 minutter, og varmepumpen kører videre bagefter. En kort slukning (helt ned på den effekt, varmepumpen bruger slukket) og et stop, fordi rummet er varmt nok, tæller ikke. Trin-føleren har `afrimninger_24t`, `seneste_afrimning` og `afrimninger` (start, minutter, laveste W), og luft-luft-kortet viser antallet. Kræver en effektføler (W) på varmekilden.

**Varmt vand (0.28.0; styring 0.29.0):** vælg *Varmtvandstankens temperatur* på den vandbårne kilde, så lærer Varmemodel tanken og lægger en plan for varmt vand. Føleren *Varmt vand* viser planen (`off`, `normal`, `high`) ved siden af det, varmepumpen faktisk står på. Planen er en anbefaling, indtil kontakten *Varmemodel styrer varmt vand* slås til.
- **Tanken læres af målingerne** (de seneste ti døgn, en gang i døgnet): tabet i ro (som andel af tankens overtemperatur – lært af sammenhængende blokke på fire rolige timer, og ikke af timen lige efter en opvarmning, hvor føleren halter), forbruget time for time på døgnet, hvor hurtigt varmepumpen varmer tanken (°C pr. minut), hvad en grad koster i el, hvor langt under målet tanken skal være, før varmepumpen går i gang (startgrænsen), og hvor længe kompressoren står, når en opvarmning slutter (pausen). Til der er data nok, regnes der med standardtal – attributten `tank_model` viser, hvad der er lært og af hvor meget.
- **Brugstiden (0.29.0):** grænsen »mindst« gælder kun, når vandet bruges. Brugstiden læres af tankens fald (timer på døgnet med målbart forbrug) – eller sættes med *Varmt vand bruges fra* og *til* (står de ens, bruges den lærte). Uden for brugstiden må tanken gerne være kold: der varmes ikke om aftenen til en nat, hvor ingen bruger vand, men tæt på morgenen – og tanken er klar, *før* brugstiden begynder, ikke først efter en opvarmning i selve timen.
- **Planen** vælger for hver time fra, »normalt« eller »højt«: først så tanken er mindst *Varmt vand: mindst*, når en time i brugstiden begynder (et bad må gerne tage den under – så varmes den i næste frie time), dernæst billigst – aldrig i blokerede timer. Det giver af sig selv en opvarmning tæt på en lang blokering, så tanken går fuld ind i den. Det, der står i tanken ved periodens slutning, regnes ikke som spildt – og det, der mangler, regnes som en regning, der kommer bagefter.
- **De eneste faste tal er dine egne tre temperaturer** (tal-entiteter, standard 40 / 45 / 50 °C): *mindst*, *normalt* og *højt*. **Varmt vand har sin egen prioritet** (*Varmt vand prioritet*, 0.29.0): økonomi varmer kun til »normalt«; balance må også bruge »højt« (fx lige før en blokering, tanken ellers ikke kan holde igennem, eller når det samlet er billigere at fylde mere på i en billig time); komfort holder desuden tanken tæt på »normalt« i brugstiden og aldrig under »mindst« – heller ikke om natten.
- **»Bad nu«** (valgfri entitet): mens den er tændt, er varmt vand »højt« med det samme – også i en blokeret time.
- **Styringen (0.29.0):** med *Varmemodel styrer varmt vand* slået til skrives planen til varmepumpen – målet først, så til; kun ved en forskel. Det kræver *Varmt vand til/fra på varmepumpen* og en *måltemperatur*, der kan sættes (climate, water heater eller tal – en føler viser kun målet). Målet holdes inden for det, entiteten tager imod. I en blokering (også et dyrt kvarter lige nu) er varmt vand fra – undtagen »bad nu«. En opvarmning, der er i gang, får lov at køre færdig, når planen skifter til fra uden for en blokering; planen regner den færdig i stedet for at melde »fra« midt i den. Tre minutter efter en skrivning tjekkes det, at varmepumpen står som ønsket; gør den ikke det – eller svarer den første entitet ikke – skrives der til *reserven* (fx producentens sky), hvis den heller ikke viser det ønskede. Højst 48 skrivninger i døgnet. »Bad nu« og en opvarmning, der begynder eller slutter, giver en ny plan med det samme.
- **Varmeplanen regner med varmt vand (0.29.0):** når Varmemodel styrer varmt vand, lægges planen for varmt vand først, og de timer, hvor varmepumpen laver varmt vand, rummer tilsvarende mindre rumvarme (opvarmningens minutter plus pausen bagefter) – planens timer har så `dhw` (andelen af timen).
- Attributterne har planen time for time (`mål`, `varmer`, minutter, kWh el, kr, tanken ved timens start og slut, `brugstid`), næste opvarmning, tankens laveste punkt i brugstiden, timer under »mindst«, `brugstid` (timerne) og `brugstid_sat`, `styrer`, `seneste_skrivning`, `reserve_brugt` og den lærte model. Anlæg-kortet viser det i boksen *Varmt vand*, hvor prioriteten, styringen, de tre temperaturer og brugstiden også kan rettes.

**Dagens driftstal (0.24.0):** *COP i dag* har attributten `drift`: `starter` (kompressorstarter siden midnat – genstarten inden for 10 min. efter et ventilskift, en afrimning eller varmt vand er samme kørsel og tælles ikke, 0.25.0), `stop` og `korte_kørsler` (stop inden for 20 min. efter en start eller afrimning – uden ventilskift, afrimning og varmt vand; skiftet til varmt vand, hvor kompressoren står 3–4 min., og varmt vand melder tændt op til 2 min. efter stoppet, er heller intet stop, 0.25.1), `afrimninger`, `varmt_vand`, `drift_min` (kompressorens driftstid) samt Varmemodels egne skrivninger (`tænd_sluk_skrevet`, `fremløb_skrevet`) og `plan_frisk_pct`. Anlæg-kortet viser dem under varmepumpen: »i dag: 3 starter · 0 korte kørsler · 5 afrimninger · drift 9 t 20 min« – korte kørsler fremhæves, fordi start/stop slider på kompressoren.

**Robust styring (0.22.0):**
- **To veje til tænd/sluk:** vælg også *Tænd/sluk – reserve* (en anden climate-entitet for samme varmepumpe, fx lokal Modbus som primær og producentens sky som reserve). Varmemodel skriver til den første, der svarer. Tre minutter efter en tænd/sluk tjekkes det, at varmepumpen står som ønsket; viser en af entiteterne det modsatte, får den kommandoen direkte. Ved en blokering slukkes der ad begge veje med det samme (0.25.1) – en sky viser først skiftet efter flere minutter, og et sikkerhedsnet udefra må ikke nå at se varmepumpen som tændt. Efter tre forgæves tjek kommer der én besked. Svarer ingen af dem under en blokering, prøves der igen hvert minut.
- **Tilbage til varme-tilstand:** står varmepumpen tændt i en anden tilstand (fx »auto« efter en reserve-styring), sættes den tilbage til varme – fremløbsmålet gælder kun dér.
- **Efter en genstart** venter planlægningen op til 2 minutter på pris- og blokeringsentiteterne. En plan uden dem (nødplan, intet blokeret) styrer, logges og varsler ikke i den tid.
- **Får gulvkredsen ikke varmen** (0.37.0, kræver gulvkredsens følere): ligger fordelerens fremløb under 0,3 °C over returen i 20 min. under stabil drift, hæves målet 1 °C ad gangen – højst 3 °C i alt. Varer det en time, eller står gulvkredsens pumpe, mens kompressoren kører, kommer der én besked (`type: drift`): så er det pumpen, en ventil eller termostaterne, der skal ses på – ikke fremløbet.
- **Svarer varmekildens følere ikke** (0.37.0): har fremløb, retur, kompressor, afrimning, varmt vand eller de entiteter, Varmemodel skriver til, været utilgængelige i 10 min. (fx forbindelsen til varmepumpen), kommer der én besked (`type: drift`). En ny sendes først, når alle har svaret igen. Kortet viser dem under »Svarer ikke«.
- **Fejler planlægningen,** styres der videre efter den seneste gode plan (dens timer rækker et døgn eller mere), og en blokering slukker stadig. `updated` bevares, så en vagt kan se, hvor gammel planen er. Har det varet et kvarter, kommer der én besked (`type: drift`).

**Varmemodel styrer fremløbet (vandbåren, 0.12.0):** vælg *Fremløbsmål* (fx varmepumpens climate-entitet) i varmekildens opsætning. Så får kilden kontakten *Varmemodel styrer fremløb*. Når den er til, skriver Varmemodel planens fremløbsmål – kun når varmepumpen står i varme-tilstand, aldrig i blokerede timer, kun ved en ændring på mindst 1 °C og højst hvert kvarter (loft 96 pr. døgn som sikring). Tænd/sluk og termostater styres stadig af din egen automation (trin P1 i en gradvis overtagelse). Uden planlagt varme lige nu bruges planens næste fremløb, så en varmepumpe, der startes af anden styring, kører lavt.

**Energitiltag pr. etage (0.11.1):** skriv varmekildens navn, et rums navn eller »1. sal« i kalender-begivenhedens titel eller beskrivelse, så måles tiltaget på den etage. Vandbåren kilde: etagens varmetab (W/K) fra den målte varme. Luft-luft: etagens el pr. grad (W el/K) – varmen måles ikke, men ændringen i % viser, om tiltaget virker. Uden etage måles på den vandbårne kilde.

**Økonomi-knappen (0.13.1):** *Økonomi: må gå under gulvet med* (0–3 °C) accepterer, at rummene altid må ligge op til så meget under deres gulv. Planen køber så mindre varme, ved lavere effekt og dermed lavere fremløb – modellen finder selv det laveste fremløb, der holder rummene inden for det accepterede. Begrundelsen viser valget. Forbrug og virkning pr. luft-luft-trin læres nu også pr. 5 °C udetemperatur (samlede tal bruges, til et bånd har data).

**Økonomi-valg (0.10.2):** *Må gå under gulvet i røde timer med* gælder nu både vandbårne og luft-luft-kilder. Sæt den fx til 0,5 °C, så accepterer du, at rummene bliver op til så meget koldere end gulvet i blokerede timer – til gengæld købes der mindre (dyr) varme før, og luft-luft-stigen forvarmer tilsvarende mindre.

**Data som de er (0.10.0):** usikkerheden i et rum er rummodellens afprøvede præcision over 6 timer (mindst 0,1 °C) – ingen faste tillæg ved dårlig model eller kulde. Komfort er et bånd (0.11.0): *Rum må svinge over gulvet med* er, hvor meget rummene må ligge over gulvet – ikke et mål, planen køber varme for at nå (det gjorde planen 50 % dyrere uden mere komfort). Kravet er gulv + rummodellens usikkerhed, der vokser fra 0 i timen nu til den fulde 6-timers præcision. Rummodellerne regner ændringen over de samme 6 timer som tilførslen (før blev alle rum forudsagt ca. 17 % for langsomt), og vagten holder en rummodel samlet (værdi og koefficienter). En rummodel regnet med en ældre metode erstattes uden ±10 %-grænsen.

**»Jeg fryser«** gælder fra den slås til, i højst det valgte antal timer. Det er en manuel tilsidesættelse: den varmer huset, også i blokerede timer og over prisloftet (0.45.0).

**Log og kontrol:**
- Ved hver times start gemmes, hvad planen sagde for timen.
- Næste nat sammenlignes gårsdagen: planlagt mod faktisk varme, el, kroner og varme i blokerede timer (attributten *i_går* på *Plan pris*).
- Hvert rums forudsigelse fra 6 timer før sammenlignes med den målte temperatur. Afviger den mere end 2 × rummets præcision (mindst 0,3 °C), markeres rummet (attributten *rooms_check* på *Plan nu*). Koldere end ventet peger på en åben dør eller et vindue; varmere end ventet på ekstra varme fra sol, mennesker eller en varmekilde, der kører uden om planen.

**Anbefalet styring (sensor pr. vandbåren kilde):** viser, hvad en automation bør sende nu, efter regler der skåner varmepumpen. Den styrer ikke selv noget.

Reglerne:
- aldrig varme i blokerede timer; slukker straks
- mindst 60 min. tændt og 30 min. slukket (luft-luft: en time, når planen selv har valgt at stoppe)
- højst én ændring pr. 15 min.
- fremløbsmålet holdes mindst 15 minutter og ændres med mindst 1 °C

Attributterne tæller pr. døgn skrivninger, tænd/sluk-skift og varme i blokerede timer. *within_limits* er sand, når der er højst 8 tænd/sluk-skift og ingen varme i blokerede timer (justering af fremløbet skåner ikke noget).

**Nødplan:** mangler elprisen helt, planlægges med flad pris, så rummene stadig holdes over komfortgulvet. Det står i begrundelsen, og *inputs_ok* er falsk.

**Tjek af forudsigelsen:** hver time tjekkes rummene mod det, rummodellen forudsagde for 6 timer siden.
- Det *ventede* regnes fra rummets temperatur dengang med den varme, der faktisk kom (*grundlag: målt varme*). For rum på en luft-luft-kilde uden varmemåler bruges den målte el (*målt el*). Så tjekkes modellen også, når planen ikke blev fulgt, fx mens en automation styrer efter noget andet.
- Planens egen forudsigelse står som *ventet_med_plan*.
- Status er *ramt*, *over* eller *under*. Afviger et rum mere end grænsen, vises det som afvigelse.
- *Ramt* er inden for rummets margen. *Grænsen* er 2 × rummets ærlige præcision, dvs. den største af fittets og den afprøvede. Margenens loft på 0,6 °C gælder kun planen, så et svagt rum (fx ±1,2 °C) ikke giver falske afvigelser.

**Følere der tier (0.97.0):** en føler med fladt batteri beholder sit sidste tal i Home Assistant, så den ser frisk ud. Varmemodel lærer, hvor længe hver føler plejer at tie mellem to meldinger. Har den tiet over 2,5 gange så længe som den næstlængste af de seneste døgns længste pauser (mindst 30 min.), regnes den som væk – fra den sidste melding. De tavse timer læres der ikke af, og de tælles ikke på måletavlen.

**Følere der falder ud:** svarer en rum- eller udeføler ikke, bruges den sidst kendte værdi i op til 30 min. Korte udfald, fx når en skytjeneste er nede et øjeblik, giver ingen alarm. Rummet står under *rooms_held* på *Plan nu*.

**Over 30 min. uden måling tager forudsigelsen over:**
- Rummets temperatur regnes frem fra sidste måling i 5-minutters trin med den samme rummodel som planen. Den bygger på den varme eller el, kilden faktisk gav (5-minutters statistik), udetemperaturen og naboerne.
- Planen og *Anbefalet styring* kører videre på forudsigelsen. Rummet står under *rooms_estimated* med forudsagt temperatur, sidste måling, minutter og usikkerhed.
- Usikkerheden vokser, jo længere rummet er uden måling. For hver 6 timer ud over de første 6 lægges rummets præcision til, dog højst til 1 °C. Planen varmer derfor hellere lidt for meget end for lidt.
- Udeføleren erstattes af vejrudsigten for den aktuelle time.
- Imens logges og tjekkes rummets forudsigelse ikke, fordi startpunktet ikke er målt.

**Mangler data** (problem-sensor på huset) slår til, så det kan udbedres hurtigst muligt:
- Den er tændt, så længe et datapunkt har manglet i over 30 min. De første 10 min. efter en genstart slår den ikke til, fordi andre integrationer måske ikke er klar endnu. Attributterne viser hvert rum og udeføleren med føler, sidste måling, minutter og det, planen bruger i stedet.
- Hvert manglende datapunkt får også en reparation under *Indstillinger → System → Reparationer*. Den forsvinder af sig selv, når føleren måler igen.
- Brug sensoren i en automation, hvis du vil have besked på telefonen.
- Kortene viser rummet med »≈« og en linje under afvigelser.
- Et rum, der aldrig har målt eller ikke har en rummodel endnu, kan ikke forudsiges. Det udelades og står under *rooms_skipped*.

**Huller og sommertid:**
- Planen regner i UTC-timer.
- Mangler prisen for én enkelt time, bruges snittet af nabotimerne. Det sker fx, når uret stilles tilbage, og to lokale timer hedder det samme.
- Nye priser, typisk kl. 13, kommer med ved næste planlægning, senest efter 15 min.

**Frisk plan:** *fresh_pct_today* på *Plan nu* er den andel af dagens kvarterer, der havde en frisk plan med alle input.

**Usikkerhed:** *rooms_band* på *Plan nu* er ± usikkerheden for hvert rums forudsigelse.

**Energitiltag:** Vælg en kalender under *Konfigurer*. Hver begivenhed er et tiltag. Ved kalibreringen regnes varmetabet for sig før og efter datoen (dagen selv udelades). Det kræver ca. 16 døgn på hver side. Resultatet ses på sensoren *Energitiltag*.

**Sensorer pr. varmekilde:** *Plan nu* (varme / slukket / blokeret, med effekt, fremløb, pris, grund, næste start/stop, hele planen og rummenes forudsigelse i attributterne), *Plan fremløb* og *Plan pris* (forventet elpris for perioden).

Til planlægning bruges COP-formlen fra *COP i stabil drift*. Effektens virkning er husets egen kurve over el-effekten (0.76.0): en varmepumpe har et fast forbrug til cirkulationspumpe, blæser og styring, som fylder mest på det laveste, og kompressoren er mindst effektiv i toppen – så COP er typisk bedst midt i området. En ældre model uden kurve regnes uden effektled (holdt fast ved 4 kW). Et højere fremløb må aldrig gøre COP bedre.

## Kort til dashboardet

**Mindre tekst (0.38.0):** kortene viser status, tal og valg; forklaringer (»Sådan virker …«, »Sådan er det regnet«, planens begrundelse, tegnforklaringen) ligger i fold-ud under hver boks. Gentagelser er fjernet (fx brugstiden for varmt vand og ventilationen i stigen), prioritetstabellen bliver til én linje, når alle tre trin giver samme plan, og planens indstillinger på hus-kortet er dropdowns.

**Opdatering af kortene (0.22.2):** efter en opdatering kører en åben browser eller app stadig de gamle kort, til siden genindlæses. Kortene tjekker selv integrationens version og viser så en linje øverst: »Kortene er opdateret til … – tryk her for at genindlæse«. Kortene tegnes kun om, når indholdet har ændret sig, og brede tabeller beholder deres rulleposition.

Integrationen leverer seks kort, som selv finder Varmemodels entiteter (Hus → varmekilde → rum). Tilføj dem med *Tilføj kort* eller i YAML:

| Kort | Viser |
|---|---|
| `custom:varmemodel-anlaeg-card` | anlægget nu: varmekilde, kredsløb, rum, planen på en tidslinje og afvigelser |
| `custom:varmemodel-rum-card` | rummene: målt, forudsagt for 6 timer siden (ramt, over eller under), de næste timer og rummodellens tal |
| `custom:varmemodel-kilde-card` | varmekildernes tal: effektivitet, COP for 14 døgn, bygning og anlæg |
| `custom:varmemodel-tiltag-card` | energitiltag: hvilke rum taber varmen hurtigst, vaner, vind og før/efter |
| `custom:varmemodel-hus-card` | status, planen og planens indstillinger (dropdowns) |
| `custom:varmemodel-plan-card` | rummene på din plantegning farvet efter temperatur, nu og de næste timer |

Kortene tilføjes automatisk som dashboard-ressource, så de også indlæses i mobilappen. Har du dashboards i YAML-tilstand, skal du selv tilføje `/varmemodel/varmemodel-cards.js` som ressource af typen *module*.

**Pålidelighed:** sikre tal står som de er, foreløbige har »≈« foran, usikre er nedtonede, manglende er »–«. Tryk på et tal for detaljer. Følere, der falder kortvarigt ud, vises med seneste kendte værdi i op til 30 min.

**Anlægskortet** tegnes efter dit anlæg. Alt er valgfrit:

```yaml
type: custom:varmemodel-anlaeg-card
buffer: true          # buffertank i returen
bypass: true          # kortslutning (T-stykke) mellem fremløb og retur
dry_run: true         # planen styrer ikke endnu
zone: sensor.price_level        # prisniveau (rød/gul/grøn)
price: sensor.electricity_price # elpris nu
extra:                # ekstra temperaturer i ude-boksen (boksen viser højst tre tal: ude nu, snit 24 t og én ekstra)
  - name: Kælder
    entity: sensor.basement_temperature
notes:                # tekst fra en entitet, fx et udluftningsråd
  - entity: sensor.airing_advice
    attribute: text
flags:                # vises i prisfeltet, når entiteten har tilstanden
  - entity: input_boolean.circulation_stopped
    state: "on"
    text: Cirkulation stoppet
alerts:               # egne afvigelser
  - entity: automation.heating
    state: "off"
    text: Varmeautomatikken er slukket
  - entity: input_text.heating_watchdog   # `not`: alt andet end de nævnte tilstande; {state} sætter tilstanden ind
    not: normal
    text: "Vagten: {state}"
actions:              # knapper (slår til/fra)
  - entity: input_boolean.im_cold
    name: Jeg fryser
sources:
  Heat pump:          # varmekildens navn i Varmemodel
    climate: climate.heat_pump
    heat_power: sensor.heat_power       # varmeeffekt nu (kW eller W)
    el_power: sensor.heat_pump_power    # eleffekt nu (kW eller W)
    flow_rate: sensor.flow_rate         # L/min
    tank: sensor.hot_water_temperature
    pump: input_select.pump_speed       # cirkulationspumpe efter kortslutningen
    pump_running: binary_sensor.pump_running
    a: sensor.pipe_heat_pump_out        # følere: A varmepumpe ud, B manifold ind,
    b: sensor.pipe_manifold_in          #         C manifold retur, D varmepumpe ind
    c: sensor.pipe_manifold_return
    d: sensor.pipe_heat_pump_in
  Air to air:
    climate: climate.air_to_air
    el_power: sensor.air_to_air_power
```

Med `source: <varmekildens navn>` viser kortet kun den varmekilde: dens rum, plan, tidslinje og afvigelser. Så kan anlægget deles op i én visning pr. varmepumpe eller etage. En luft-luft-kilde tegnes med varmepumpen til venstre og rummene ved siden af.

**Dashboard på ét klik:** opret et nyt dashboard i HA, vælg »Rediger → Rå konfiguration« og skriv `strategy: {type: custom:varmemodel}`. Varmemodel bygger dashboardet ud fra det, den kender: én fane pr. varmekilde (anlæg, plan, afvigelser og indstillinger), rum, varmekilder, energitiltag og hus. Kort-indstillinger for en bestemt kilde kan gives under `sources: {<navn>: {...}}`. »Tag kontrol« i HA gør dashboardet til almindelig konfiguration, man selv kan rette i.

**Luft-luft-styring (stigen):** har en luft-luft-kilde en klimaentitet – valgt i opsætningen eller fundet på samme enhed som enhedens føler – får den sine egne indstillinger, der vises som dropdowns i kildens fane:

| Entitet | Hvad |
|---|---|
| *Jeg fryser* (kontakt) | øverste trin (powerful, hvis varmepumpen har det) – også i blokerede timer – i højst »Jeg fryser gælder højst« timer; slår selv fra |
| *Varmemodel styrer* (kontakt) | fra = kun anbefaling (standard). Til = Varmemodel skriver tænd/sluk, blæser og setpunkt til klimaentiteten (højst 60 skrivninger pr. døgn). Slå egne automationer for varmepumpen fra først. |
| *Prioritet* (valg) | økonomi – balance – komfort: hvor hårdt stigen går til, når et rum er under gulvet (se ovenfor) |
| *Min. blæser* (valg, 0.29.0) | den laveste blæser, stigen må bruge – fx når et fjernt rum ikke får del i varmen ved lav blæser. Trinene under den (og *quiet*) udgår; standard er den laveste (ingen grænse). Ligger den over *Maks. blæser* (fx om natten), vinder maks., og stigen er kun setpunkter |
| *Maks. blæser dag / nat* (valg) | hvor meget den må larme – hastighederne læses fra klimaentiteten |
| *Føler ved enheden* (valg, 0.31.0) | føleren, stigens temperaturer måles fra: enhedens egen (standard) eller føleren i et af kildens rum – vælg det rum, varmepumpen hænger i, hvis dets føler sidder tæt på den (mange enheder melder kun hele grader) |
| *Laveste setpunkt* (valg, 0.31.1) | stigens bund – modstykket til toppen. Standard og laveste mulige: det højeste gulv blandt de rum, kilden betjener; der skal mindst være så varmt ved enheden, som rummene skal holde |
| *Højeste setpunkt* (valg, 0.31.0) | stigens top. Standard: rummenes højeste gulv + 3 °C |
| *Nat begynder / slutter* (tid) | standard 22:00–07:00 |
| *Lameller op/ned og side* (valg) | »uændret« eller en fast stilling |
| *Varmemodel styrer ventilationen* (kontakt, 0.33.0) | med en valgt ventilation, der fordeler varmen: Varmemodel tænder og slukker den og sætter hastigheden. Fra = kun visning |
| *Ventilation til rum* (valg, 0.33.0) | de rum, ventilationen henter varme til (fx to værelser). Fra 0.69.0 måles de ved enheden: varmepumpen skruer ikke op for dem, når der er varmt nok ved enheden til at forsyne dem |
| *Ventilation maks. dag / nat* (valg, 0.33.0) | højeste hastighed – nat og dag følger kildens *Nat begynder/slutter* |
| *Ventilation hastighed* (valg, 0.74.0) | »efter behov«: det laveste trin, der holder rummene, ud fra den målte virkning (standard) – eller »altid højeste« |
| *Ventilation kører også i blokerede timer* (kontakt, 0.74.0) | til (standard): ventilationen flytter den varme, der er ved enheden, også i blokerede timer. Fra: slukket i blokerede timer |

**Forbrug pr. trin (0.12.1):** vælg luft-luft-kildens *Eleffekt* (W) i opsætningen – energimålere er for grove pr. kvarter. Trinene navngives efter blæser og niveau – setpunktets afstand til føleren ved enheden (fx »High +0,5« og »Mid +-1,0«) – så det lærte hører til trinnet, uanset hvor varmt der er. Første gang fyldes forbruget pr. trin ud fra de seneste 14 døgns historik (det, varmepumpen faktisk har kørt).

**Ventilation (0.33.0):** kører, når et af dens rum er under gulvet (plus forvarmning før en blokering) og føleren ved enheden er mindst 1 °C varmere end det koldeste af dem (0,5 °C for at blive ved); stopper, når rummene er 0,3 °C over (0,5 °C mens planen forvarmer). Hastigheden vælges efter behov (0.74.0, se nedenfor), højst *maks. dag* eller *maks. nat* efter kildens nat. I blokerede timer kører den videre på den varme, der er ved enheden (kan slås fra – så er den slukket, undtagen *Jeg fryser*). Den skifter højst hvert 5. minut. **Powerful** (0.34.0): vælg »powerful« som *Maks. blæser dag* eller *nat*. Så ligger varmepumpens powerful øverst på hver temperatur (højeste blæser + powerful) og læres som de andre trin – men den bruges kun på vej op; på vej ned springer stigen den over (den larmer).

**Stigen måles fra føleren ved enheden (0.31.0):** en luft-luft-varmepumpe er sin egen termostat – den arbejder efter, hvor langt setpunktet ligger fra den temperatur, den selv ser, ikke efter setpunktet i sig selv. Setpunkter langt under dens egen temperatur giver derfor alle det samme (laveste effekt – og endnu længere nede stopper og starter den selv), og setpunkter målt fra rummenes gulv betyder noget forskelligt alt efter, hvor varmt der er ved enheden. Derfor måles stigens temperaturer fra *Føler ved enheden*: laveste trin ligger 1,5 °C under føleren (varmepumpens laveste effekt uden egne stop – fra 0.72.0 målt i huset, se *Jævn drift*), hvert trin en halv grad højere (op til 3 °C over laveste trin og aldrig over *Højeste setpunkt*), og setpunkterne følger føleren – stiger den en halv grad, flytter hele stigen med. Så er et trin et bestemt arbejde for varmepumpen, og forbruget pr. trin er en egenskab ved trinnet. Start og stop bestemmer planen. Uden en føler ved enheden måles trinene fra rummenes højeste gulv.

**Jævn drift (0.72.0):** en luft-luft-varmepumpe slides af at starte og stoppe. Fire ting holder den i gang i lange kørsler, alle lært af husets egne målinger (kræver *El-effekt* på kilden – uden den styres der som før):
- **Dybden – stigens laveste trin.** Varmepumpens egne stop læses af el-effekten: den falder til det, enheden bruger uden kompressor, mens klimaentiteten står på varme, og uden at setpunkt, blæser eller tilstand er ændret. For hvert stop gemmes, hvor langt setpunktet stod under føleren ved enheden. Det næstlaveste af de seneste 12 er *dybden*: så langt under føleren stopper varmepumpen selv. Laveste trin holdes mindst 0,4 °C fra dybden (i halve grader, højst 1,5 °C under føleren), og setpunktet flyttes et hak op, før afstanden når dybden. Til der er målt tre stop, bruges 1,5 °C. Flyttes føleren, eller ændres luftstrømmen, følger tallet med.
- **Løftet – varmepumpens egen luft.** En føler, som varmepumpens luft rammer, måler for højt, mens den kører, og falder brat, når den stopper. Faldet det første kvarter efter et stop (medianen af de seneste tre) er følerens *løft*. Mens varmepumpen kører, regner planen fra målingen uden løftet (det bygges op og forsvinder over et kvarter) – ellers ser rummet varmere ud, planen slukker, føleren falder, og planen tænder igen.
- **Sammenhængende kørsler.** Planens mindste el pr. time er det, stigens laveste trin er målt til (før: en kvartil af de seneste timers forbrug, som også talte timer med stop – så lovede planen mindre, end der kom). Kører varmepumpen, og vil planen stoppe den og starte den igen før næste blokering, fylder planen hullet med laveste effekt, når det højst koster 1 kr pr. sparet start, og intet rum kommer over sit loft (planens `metode.fortsat`). En start holdes mindst 60 min. og et stop mindst 30 min. (før 30 og 15).
- **Pause ved toppen.** Er der så varmt ved enheden, at varmepumpen selv ville stoppe på *Højeste setpunkt* (føleren ≥ højeste setpunkt + dybden), slukker Varmemodel lige før og starter først, når der er plads til en lang kørsel: føleren skal ned på grænsen − løftet − 0,5 °C. Mangler et rum varme (under gulvet, forvarmning, *Jeg fryser* eller varme i rød), holdes ingen pause – så går stigen op. En varmepumpe kan ikke køre under sin laveste effekt: i mildt vejr må temperaturen ved enheden enten stige, eller også holdes der pauser. Vil du have den til at køre uden pauser, så hæv *Højeste setpunkt*.
- På økonomi begynder en start på laveste trin, når rummene har overskud: der skal holdes, ikke hentes ind.

Trin-føleren viser tallene: `stopper_selv_under_føleren` (dybden), `stop_målt`, `løft_ved_enheden` og `pause` (grænsen og temperaturen, den må starte ved); planen viser `løft` pr. rum.

**Stigens trin, op og ned (0.31.0):** stigen har alle blæsere (fra *Min. blæser* til *Maks. blæser*) på hver temperatur – først blæserne på den laveste temperatur, så på den næste osv.
- **Op**, når et rum er under sit gulv: først blæseren et trin op; står den på højeste, den næste temperatur – stadig på højeste blæser (rummet mangler varme nu, så blæseren sættes ikke ned for at prøve sig frem).
- **Ned**, når alle rum har overskud: ét trin ad gangen gennem alle blæsere på temperaturen, før temperaturen falder en halv grad (fx 20,5 High → 20,5 HighMid → 20,5 Mid → 20,0 High → …) – så stigen finder den kombination af temperatur og blæser, der lige netop holder rummene.
- Et trin, der lige har vist sig ikke at være nok (et rum under gulvet, der ikke steg), prøves ikke igen med det samme: der gås først ned til det, når overskuddet har holdt dobbelt så længe (90 min. på trinnet) – eller efter et stop.
- Trinnet huskes som blæser + niveau, så det findes igen, når stigen bygges om (nat/dag, min. blæser, toppen).
- **Laveste setpunkt (0.31.1):** setpunktet sættes aldrig under *Laveste setpunkt* – og det kan ikke vælges lavere end det højeste gulv blandt de rum, kilden betjener: rummene kan ikke blive varmere end luften, de får varmen fra. Er føleren ved enheden kold (fx efter en lang blokering), ligger trinnets eget setpunkt under det, og setpunktet holdes så på det laveste – varmepumpen arbejder hårdt, til der er varmt nok ved enheden, og derefter tager trinnets eget setpunkt over. Trinnet er det samme hele vejen; forbruget læres på det niveau, der faktisk køres.

**Mest varme pr. kWh el uden ekstra følere:** for hvert trin lærer Varmemodel, hvor meget rummene stiger pr. kWh el – målt ændring minus det, rummet ville have gjort uden varmepumpen (afkøling mod ude, gratis varme som opdrift fra etagen under, naborum). Det læres kun, når trinnet har kørt i mindst 45 min. Når to eller flere trin er lært, vælger stigen det trin, der dækker planens varme for mindst el – og svarer dermed selv på, om lav blæser i mange timer eller høj i få er billigst. Kortet viser virkningen pr. trin i % af det bedste.

**Trinene deler, hvad de lærer (0.29.0):** et trin uden egne målinger bruger de andre blæseres tal for samme temperatur (niveau) – forbrug og virkning lægges sammen på tværs af blæsere (i udetemperaturens bånd, ellers alle; virkningen til sidst også uanset ventilation) – og mangler også de, et skøn mellem de nærmeste lærte setpunkter. Egne målinger går altid forud, og kun stigens egne blæsere deles (ikke fx »Auto« fra en anden styring). Valget af det trin, der giver mest varme pr. kWh el, bruger kun egne og delte tal – et skøn er for løst at vælge mellem trin på; skønnet bruges til at finde det laveste trin, hvis forbrug dækker planens el, og til visningen. Det samme gælder starttrinnet: er det lært med en anden maks. blæser, starter stigen på samme setpunkt over gulvet. Trin-føleren viser kilden for hvert tal (`w_kilde`, `virkning_kilde`: `trin`, `delt` eller `skøn`), og kortet mærker dem »(delt)« og »(skøn)«. Føleren har også `rum_pr_blæser`: hvert rums varme pr. kWh el for hver blæser (samles fra 0.29.0) – grundlaget for at se, om et fjernt rum får del i varmen ved lav blæser, og senere for at lære *Min. blæser*.

**Ventilation der fordeler varmen:** vælg den (og evt. dens hastighed) i luft-luft-kildens opsætning.

**Ventilationens virkning læres af målingerne (0.74.0).** Det, et rum får fra luften ved enheden, følger forskellen mellem de to: jo varmere luft og jo højere hastighed, jo mere. Af historikken læres to tal pr. rum – koblingen til luften ved enheden uden ventilation (rummodellens nabo-led rettet, fx fordi en dør nu er lukket) og det, hvert hastighedstrin lægger til (pr. time pr. °C forskel). En måling er 13 minutter med uændret hastighed, lagt fra hvert skift (ikke efter uret, så styringens egne skift ikke koster målinger), uden udluftning og uden for perioder med »ignorer« i tiltags-kalenderen; højst 10 døgn tilbage, og regnet om hver time. Tallet bruges, når der er mindst 16 målinger med ventilationen kørende – før det køres den højeste tilladte hastighed. Det kræver, at *Føler ved enheden* er et af kildens rum, en udeføler og rummenes egen model.
- **Tilstanden pr. rum (0.77.0):** »læres« (for få målinger), »sikker« (virkningen pr. trin mindst 2 standardfejl over nul), »usikker« (over nul, men ikke sikkert – tallet bruges, som det er) og »ingen« (nok målinger, og ventilationen har ikke varmet rummet). Kun rum, ventilationen kan hjælpe, kalder på den.
- **Døren (0.77.0):** koblingen uden ventilation regnes også for de seneste 6 timers målinger alene (mindst 5 målinger og nok forskel til luften ved enheden), med virkningen pr. trin holdt fast. Afviger den sikkert fra hele periodens (mindst 2 standardfejl), er døren åbnet eller lukket siden – så bruges de seneste timers tal. Kortets ord: under halvdelen af rummodellens kobling (lært over uger) er »lukket«, mindst som den er »åben«, ellers »på klem«. Rummets forudsigelse bruger samme kobling plus det, ventilationen lægger til med den hastighed, den kører med nu.
- **Springet (0.77.0):** den første time efter, at ventilationen er startet eller stoppet, tæller ikke i den jævne virkning og sorteres ikke fra som udluftning. Det, føleren flyttede sig i den time ud over den jævne virkning (med modsat fortegn efter et stop), er springet: medianen over alle start/stop, brugt når der er mindst 3, og den er mindst 2 standardfejl fra nul. Et rum, hvor springet ned er større end det, den højeste tilladte hastighed giver på en time, står koldere med ventilationen end uden – og kalder ikke på den. Attributterne står under `ventilation_virkning.rum` på *Trin på stigen*: `tilstand`, `dør`, `kobling_nu`, `kobling_normal`, `spring`, `spring_antal`, `spring_sikker`; `ventilation_styring.hjælper_ikke` siger hvorfor, når et rum ikke tæller.
- **Hastighed efter behov:** rummets eget tab nu (afkøling mod ude, gratis varme, andre naborum) plus det, det skal stige for at være oppe ved sit gulv på en time, delt med forskellen til luften ved enheden, er den kobling, der skal til. Varmemodel vælger det laveste trin, der giver den – aldrig over *maks. dag/nat*. Op går det med det samme; ned først, når behovet er et halvt trin under det næste trin ned. Er et rum langt under gulvet, bliver det den højeste tilladte.
- **Kortet viser, hvad der skal til:** den hastighed, der holder hvert rum på dets gulv med luften ved enheden, som den er nu – eller at det kræver varmere luft, end der er. Så kan *maks. dag* og *maks. nat* vælges ud fra, hvad de koster i varme, og ikke kun i støj.
- **Ændres ventilationen** (vendes ventilatoren, flyttes en kanal), så skriv det i tiltags-kalenderen med ordet »ventilation« eller »ventilator« i teksten: virkningen læres da forfra fra det tidspunkt, for det, der er målt før, gælder ikke længere.
- **I blokerede timer** er varmepumpen slukket, men luften ved enheden er stadig varm et stykke tid. Ventilationen flytter den varme ind i rummene, så længe luften dér er varmere end rummet (samme grænser som ellers). Giver det ikke nok i forhold til ventilatorens eget forbrug, kan det slås fra med kontakten.

Resten regner modellen selv: trinnet følger planens el-mål for timen (planen har valgt timer og mængde efter pris), og der gås kun ned, når alle rum er over gulv + forvarmning + rummodellens egen usikkerhed.

Tempoet: Når planen siger varme, går stigen ét trin op pr. kvarter (komfort; økonomi og balance: pr. halve time, se *Prioritet*), mens et rum er under sit gulv (+ forvarmning før en blokering, regnet som planens forventede fald i rummet), og ét trin ned, når alle rum har været over gulvet + margen i 30 min., og trinnet har holdt i 45 min. Starttrinnet huskes pr. 5 °C udetemperatur, og forbruget pr. trin læres af elmåleren ud fra det, der faktisk kører – også mens Varmemodel kun anbefaler. Sensoren *Trin på stigen* viser trinene, det lærte forbrug, margen og forvarmning pr. rum.

**Luft-luft med plantegning:** med `source` sat til en luft-luft-kilde og `floor` (samme format som én etage i plantegningskortet) vises etagen som en »bento-plan«: rummene som kort placeret som på tegningen (rækker efter indhold, ikke cm). Hvert kort viser temperaturen, en kurve med de sidste 12 timer og forudsigelsen 6 timer frem (stiplet), gulvet (tryk for at rette) og retningen om 3 timer. Kortets farve glider fra blå (under gulvet) over grøn til rød (over loftet). Varmepumpen står som et mærke i sit rum og drejer, mens den varmer. På smal skærm bliver kortene til to kolonner. Til venstre står varmepumpen med valgfrie `stats`, kWh el pr. time (24 timer tilbage farvet efter pris, planen 12 timer frem stiplet) og pr. døgn, og valgfrit `steps`: hvad hvert trin gør og dets lærte forbrug.

```yaml
type: custom:varmemodel-anlaeg-card
source: Air to air
floor: {name: 1st floor, width: 700, height: 500, rooms: [...], units: [...]}
stats:
  - {name: Control, entity: input_select.control}
  - {name: Defrosts today, entity: sensor.defrosts_today}
steps:
  entity: input_number.step          # trin nu
  learned: sensor.watt_per_step      # lært forbrug pr. trin i en attribut
  learned_attribute: w               # {"0": 180, "1": 260, ...} i W
  labels: [quiet 20 °C, Low 20 °C, Mid 20 °C, High 20 °C]
sources:
  Air to air:
    climate: climate.air_to_air
    el_power: sensor.air_to_air_power
    defrost: binary_sensor.air_to_air_defrost   # valgfri
```

Live COP vises kun i stabil drift (kompressoren har kørt i 10 min., ingen afrimning eller varmt vand) og sammenlignes med den forventede fra *COP i stabil drift*. Er den mere end 0,5 under i 30 min., markeres det.

**Plantegningskortet** virker uden opsætning: så vises rummene som farvede felter pr. varmekilde. Med en plantegning tegner det rummene efter din tegning og farver dem efter temperaturen i forhold til rummets gulv og loft: blå under gulvet, lyseblå tæt på, grøn godt, gul tæt på loftet og rød over. Knapperne viser forudsigelsen om 3, 6 og 12 timer, og et tryk på et rum åbner føleren. Koordinaterne er i cm og kan tages fra en salgstegning. Med `source` vises varmekildens plan time for time og den anbefalede styring under tegningen. Det gør kortet til et anlægskort for netop den varmepumpe.

```yaml
type: custom:varmemodel-plan-card
title: 1. sal
source: Luft-luft          # valgfri: varmekildens plan og anbefalede styring
hours: [0, 3, 6, 12]
floors:
  - name: 1. sal
    width: 720             # cm
    height: 900
    rooms:
      - name: Værelse 1    # rummets navn i Varmemodel
        rect: [0, 0, 280, 325]          # x, y, bredde, højde
      - name: Gang
        points: [[280, 0], [420, 0], [420, 520], [280, 520]]
      - room: Gang         # samme rum, kun farve (fx trappeopgang)
        rect: [0, 325, 280, 105]
      - label: Teknik      # ikke et rum: gråt
        rect: [145, 520, 430, 150]
    doors:
      - [280, 235, 280, 275]            # åbning: x1, y1, x2, y2
    units:
      - name: Varmepumpe
        x: 25
        y: 378
        to: [[330, 378], [330, 470]]    # luftens vej (pil); flere veje med paths
      - name: vent.
        x: 350
        y: 30
        entity: select.ventilator_tilstand   # en anden enhed: grøn med bevægelse, når den kører (0.38.1)
        speed: number.ventilator_hastighed  # valgfri: hastigheden vises i boksen
        paths: [[[235, 30]], [[470, 30]]]
```

Har du en tegning som billede (fx fra en salgsopstilling), så læg den i `/config/www` og angiv `image: /local/stueplan.png` på etagen. Brug billedets mål (cm) som `width` og `height`, og tegn rummene som simple firkanter ovenpå (`room_opacity` styrer gennemsigtigheden). En føler kan placeres med `sensor: [x, y]` på rummet.

**Rumkortet** grupperer efter varmekilde eller efter dine egne grupper:

```yaml
type: custom:varmemodel-rum-card
compact: true
groups:
  - name: Stueplan
    rooms: [Stue, Køkken]
```

## Sådan læser du tallene

Alle tal er **målt i dit eget hus**. De bliver bedre, jo længere integrationen har kørt, og hvert tal fortæller selv, hvor sikkert det er.

### Hvornår kan man stole på et tal?

Hver sensor har attributter, der viser datagrundlaget:

| Attribut | Betydning | Tommelfingerregel |
|---|---|---|
| `målinger` / `blokke` | hvor mange timer, portioner eller blokke tallet bygger på | under ca. 50 = foreløbigt |
| `forklaringsgrad` (R²) | hvor stor en del af udsvingene modellen forklarer (0–1) | over 0,6 = godt, under 0,3 = usikkert |
| `præcision_6_timer` | rummets typiske fejl, når det forudsiges 6 timer frem (°C) | under ±0,3 °C = godt |
| `præcision_6_timer_afprøvet` | samme, men afprøvet ærligt: modellen køres 6 timer frem fra den målte temperatur med den målte tilførsel, hver 3. time i hele perioden, uden at sortere afvigere fra. Den største af de to bruges som rummets usikkerhed i planen og tjekket. Bremser ±10 %-grænsen tallet, beholdes den forrige model, og det er den, der afprøves | tæt på `præcision_6_timer` = modellen holder; meget større = fittet er for optimistisk |
| `skævhed_6_timer_afprøvet` | middelfejlen i afprøvningen (målt − ventet) | nær 0 = ingen skævhed; plus = rummet bliver varmere end ventet |
| `ude_fra` / `ude_til` | udetemperatur-området tallet er målt i | gælder ikke uden for området – fx før første frost |
| `begrænsning` | om vagten har holdt tallet tilbage i nat | »begrænset« (varmekilder) = tallet er på vej mod en ny værdi; »holdt« (rum) = nattens model forudsagde dårligere end den forrige |
| `kilde` | `fit` = beregnet i nat, `beholdt` = sidste gode værdi | |
| `note` | hvorfor et tal mangler, fx »for få blokke endnu« | |

### Varmekilde: luft-vand

| Sensor | Enhed | Sådan læses den | Typisk |
|---|---|---|---|
| **Varmetab** | W/K | Husets varmetab pr. grad mellem inde og ude. 100 W/K betyder 2,4 kWh varme i døgnet pr. grad. **Lavere er bedre.** Falder tallet efter fx efterisolering, virkede det. Attributten `gains_w` er gratis varme (mennesker, el-apparater, sol) i W. | 60–250 W/K |
| **COP-reference A0/W35 (stabil drift)** | – | Varme ÷ el, når varmepumpen kører stabilt, regnet ud ved referencepunktet 0 °C ude, 35 °C fremløb og varmepumpens typiske el-effekt, så tallet kan sammenlignes over tid. Attributterne `a`, `b`, `c` er formlen: COP = a + b·ude + c·fremløb + kurven(el-effekt). `knots` er kurven: for hvert trin `el` (kW el), `d` (tillæg til COP), `kw` (kW varme), `fremløb`, `cop` (COP ved trinnet, som det er kørt, ved `ude_ref`), `se` (usikkerhed), `kørsler` – og `kontrol`, når en energimåler har målt ved trinnet (dens forhold til portionernes varme i forhold til forholdet i alt). `planens_model` er samme model i planens egen varmeenhed (rørfølerne). `per_k_flow_pct` = hvor mange % COP stiger pr. grad lavere fremløb. `c_source` = `prior`: fremløbets virkning er endnu ikke målbar, og en standardværdi bruges. | 2–4 |
| **Ekstra el ved opstart, afrimning og standby** | % | Andelen af el ud over, hvad stabil drift ville have brugt til samme varme (målt mod målt, samme periode). Stiger typisk i frostvejr. | 0–15 % |
| **Ekstra el pr. start** | kWh | Det, en start koster i el ud over stabil drift: de første minutter giver mindre varme for strømmen, og rørene skal varmes op igen. Attributterne: antal målte starter, opstarten og efterløbet hver for sig, og den midterste halvdel af målingerne. | 0–0,3 kWh |
| **COP i dag** | – | kWh varme ÷ kWh el siden midnat, opdateret hvert kvarter. Attributterne: varmt vand, COP uden varmt vand, stabil drift, ekstra el i %, og hvad modellen forventede. | 2–5 |
| **COP i går** / **seneste 7 døgn** | – | Det rå regnestykke: kWh varme ÷ kWh el. Attributterne viser COP uden varmt vand og `forventet_stabil_cop`. `forskel_fra_stabil_pct` = hvor meget dårligere dagen var end stabil drift. `seneste_14_døgn` er en liste til grafer. | 2–5 |
| **Gulvets afgivelse** | kW/K | Hvor mange kW gulvet afgiver pr. grad fremløb over rumtemperaturen. Højt = gulvet kan klare sig med lavt fremløb. | 0,1–0,5 |
| **Maks. effekt** / **Laveste målte effekt** | kW | Største varmeeffekt i fulde driftstimer (90 %-fraktil) og den laveste, kompressoren har holdt i mindst 3 hele timer. Den laveste viser, hvor lavt den kan modulere, før den begynder at starte og stoppe. | |
| **Lært fremløb ved 0 °C ude** | °C | Det fremløb, huset har brugt ved ren rumvarme (kompressoren hele timen, ikke varmt vand), ved 0 °C ude. `slope` = ændring pr. grad ude (negativ). Bruges som loft i »lavt og jævnt«. | 30–40 °C |
| **Gulvets varmelager** | kWh/K | Hvor meget varme gulvet gemmer pr. grad (`c`). `h` = hvad gulvet afgiver til rummet pr. grad, det er varmere end rummet (kW/K); `kp` = °C fremløb pr. kW i timen selv; `tau_h` = gulvets tidskonstant i timer; `rmse_steady` = typisk fejl, når fremløbet regnes af effekten alene. 0 = intet lager at se i målingerne. Planen regner timens fremløb og pris med det. | 1–10 kWh/K |
| **Varme: rørfølere ÷ varmemåler** | – | Hvor meget mere (over 1) eller mindre (under 1) varme rørfølerne måler end varmepumpens egen varmemåler i de samme timer. Planens COP er ganget med tallet, indtil COP-modellen er lært i planens egen enhed (0.76.0, `planens_model` på *COP-reference*). `timer`, `kwh_rør` og `kwh_måler` viser grundlaget. Flytter tallet sig brat, har en af målekæderne ændret sig (se beskeden om varmemålingen). | 0,9–1,15 |
| **Afrimninger pr. kompressortime** | – | Gennemsnit. `per_bin` viser det fordelt på udetemperatur og høj/lav effekt – lav effekt afrimer typisk sjældnere. | 0–1,5 |
| **Afkølingstid** | timer | Husets tidskonstant: hvor længe det tager at tabe varmen uden opvarmning. Lang = tungt hus med stor varmekapacitet. | 50–500 t |
| **Vind: ekstra varmetab pr. m/s** | % | Hvor mange % varmetabet stiger pr. m/s vind. `sun_kw_clear` = solens gratis varme ved klar himmel. `sectors` = afkøling pr. vindretning – hvilken side af huset er mest utæt. Kræver ca. 30 dages vejrdata. | 1–5 %/(m/s) |

### Varmekilde: luft-luft

| Sensor | Enhed | Sådan læses den |
|---|---|---|
| **El i går** / **El pr. døgn, 7 døgn** | kWh | Elforbruget. `supplerende_måler_faktor` = hvor meget den supplerende måler skaleres for at ramme hovedmåleren (fx 1,3 = skyen måler 30 % for lavt). |

| **Varme pr. kWh el, pr. grad varmere ude** | % | Hvor meget mere varme en kWh el giver for hver grad, det er varmere ude. `reference_ude` = den udetemperatur, strømmen typisk er brugt ved; `målingernes_vægt_pct` = hvor meget husets egne målinger tæller mod standardtallet; `rum` = hvert rums eget skøn med usikkerhed. |

Varmen fra en luft-luft-varmepumpe kan ikke måles direkte. Rummene lærer i stedet, hvor mange grader de får pr. kWh el (se *Varmes af* herunder).

### Rum

| Sensor / attribut | Enhed | Sådan læses den |
|---|---|---|
| **Afkøling** | °C/t | Hvor mange grader rummet falder i timen uden varme ved 20 graders forskel til ude. **Lavere er bedre.** Tallet falder, når rummet isoleres eller tætnes. Det er tallet, du skal se på før og efter et energitiltag. |
| `varmekilder_grader_pr_kwh` | °C/kWh | Hvor mange grader rummet stiger pr. kWh fra hver varmekilde (luft-luft: pr. kWh el). Højt = kilden varmer rummet godt. `varmekilder_detaljer` deler det op i *nu* og *forsinket* (gulvvarme afgiver varmen over flere timer). |
| `nabozoner` | °C/t ved 5 °C forskel | Hvor meget en nabozone trækker rummet mod sin temperatur. Fx 0,10 = er kælderen 5 °C varmere, stiger rummet 0,1 °C i timen af den grund. |
| `gratis_varme_grader_pr_døgn` | °C/døgn | Varme fra mennesker, madlavning og el-apparater. |
| `sol_grader_pr_klar_time` | °C | Solens bidrag i en klar time. |
| `tidskonstant_timer` | timer | Rummets egen afkølingstid. |
| `udeladt_udluftning` | blokke | Blokke uden for modellen pga. brat fald (udluftning, døre). |
| **Varme** | kWh/døgn | Rummets del af den vandbårne varme (snit af 7 døgn), fordelt efter telestatens åbningstid × kredsstørrelse. **Kun så præcis som kredsstørrelserne** – angiv flow eller længde. `andel_af_gulvvarmen_pct` er rummets andel, `brat_afkøling_pr_døgn` er døre og udluftning. |

### Eksempler

- **Efterisolering af et rum:** Notér rummets *Afkøling* før. Efter 2–3 uger skal tallet være lavere ved samme `forklaringsgrad`.
- **En dør der står åben:** Høj `brat_afkøling_pr_døgn` i et rum peger på en dør eller vane.
- **Lavere fremløb:** *COP i stabil drift* `per_k_flow_pct` viser gevinsten pr. grad.
- **En varm kælder:** En nabozone med stor værdi betyder, at varmen går mellem rummene.

## Diagnostik

Diagnostikfilen indeholder kalibreringen og de brugte timer med tid som "timer før seneste time". Den indeholder ingen entitets-id'er.

**Genkør en plan (0.23.0):** diagnostikken har også den seneste plans input for hver vandbåren kilde (`plan_input`): timerne som "timer fra nu" med pris, udetemperatur og blokering, kildens model, rummene som `rum_1`, `rum_2` … og planens indstillinger. Planen kan genkøres uden for huset:

```
python tools/replay_plan.py diagnostik.json
python tools/replay_plan.py diagnostik.json --sæt flow_raise_max=0
```

Den første linje viser varme, el, pris, største manko og hævet fremløb. Med `--sæt` kan enkelte argumenter ændres, så en rettelse kan afprøves mod en rigtig situation, før den installeres.

## Planer

- **0.4–0.5 (her):** Planlæggeren for vandbårne varmekilder, indstillinger, log, rumkontrol og før/efter. Senere: luft-luft i planen.
- **0.5:** Gulvkomfort, sikkerhedsnet og en blueprint til at udføre planen.

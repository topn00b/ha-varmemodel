"""Varmt vand: tankens model lært af målinger, og planen for hvornår der varmes."""

from __future__ import annotations

from custom_components.varmemodel.dhw import DhwHour, TankModel, finishing, learn_tank, plan_dhw

M = TankModel(loss=0.02, amb=20.0, draw=[0.0] * 7 + [4.0] + [0.0] * 11 + [3.0] + [0.0] * 4, heat=0.3, el=0.12, gap=3.0)


def hrs(n: int = 24, price=lambda i: 2.0, blocked=lambda i: False, start_hour: int = 0) -> list[DhwHour]:
    return [DhwHour(ts=i * 3600, price=price(i), blocked=blocked(i), hour=(start_hour + i) % 24) for i in range(n)]


def test_tank_model_is_learned_from_measurements() -> None:
    """Tab i ro, forbrug time for time, opvarmning pr. minut, el pr. grad og varmepumpens startgrænse læres af målingerne:
    ti døgn med tab 2 % af overtemperaturen pr. time, bad kl. 7 (4 °C) og kl. 19 (3 °C) og en opvarmning hver nat kl. 3."""
    temps: list[tuple[float, float]] = []
    runs: list[tuple[float, float]] = []
    el: list[tuple[float, float]] = []
    t, kwh, ts = 44.0, 100.0, 0.0
    for day in range(10):
        for hour in range(24):
            first = 0
            if hour == 3:  # opvarmning til 45 °C: 0,3 °C pr. minut, 0,12 kWh el pr. °C
                mins = (45.0 - t) / 0.3
                runs.append((ts, ts + mins * 60))
                el.append((ts, kwh))
                kwh += (45.0 - t) * 0.12
                el.append((ts + mins * 60, kwh))
                temps.append((ts, t))
                t = 45.0
                temps.append((ts + mins * 60 + 120, t))  # føleren er et par minutter om det
                first = int((mins * 60 + 120) // 300) + 1
            for k in range(first, 12):  # hvert 5. minut
                temps.append((ts + k * 300, round(t - (0.02 * (t - 20.0) + (4.0 if hour == 7 else 3.0 if hour == 19 else 0.0)) * k / 12, 3)))
            t -= 0.02 * (t - 20.0) + (4.0 if hour == 7 else 3.0 if hour == 19 else 0.0)
            ts += 3600
    temps.sort()
    m = learn_tank(temps, runs, lambda x: int(x // 3600) % 24, 20.0, targets=[(0.0, 45.0)], el=el)
    assert abs(m.loss - 0.02) < 0.002 and m.hours > 150 and m.runs == 10
    assert abs(m.draw[7] - 4.0) < 0.3 and abs(m.draw[19] - 3.0) < 0.3 and max(m.draw[h] for h in range(24) if h not in (7, 19)) < 0.2
    assert abs(m.heat - 0.3) < 0.03 and abs(m.el - 0.12) < 0.01
    assert m.gap == 2.4  # den første nats opvarmning gik i gang 2,4 °C under målet: startgrænsen er højst det
    # opvarmninger, der altid starter langt under målet, siger intet om startgrænsen – standarden står
    far = learn_tank([(0.0, 35.0), (1800.0, 35.0), (2100.0, 45.0), (2700.0, 45.0)], [(0.0, 1800.0)], lambda x: 0, 20.0, targets=[(0.0, 45.0)])
    assert far.gap == 5.0 and far.runs == 1 and abs(far.heat - 10 / 30) < 0.01
    # det, der ikke kan læres af så lidt, beholdes fra den forrige model
    m2 = learn_tank([(0.0, 42.0), (1500.0, 42.0), (1800.0, 45.0), (2400.0, 45.0)], [(0.0, 1500.0)], lambda x: 0, 20.0, targets=[(0.0, 45.0)], prev=m)
    assert m2.gap == 2.4 and m2.loss == m.loss and m2.draw == m.draw and m2.runs == 1
    assert TankModel.from_dict(m.as_dict()).as_dict() == m.as_dict()
    assert learn_tank([], [], lambda x: 0).hours == 0  # ingen målinger: standardmodellen


def test_dhw_plan_keeps_the_tank_above_minimum_cheaply() -> None:
    """Uden blokeringer: tanken holdes over »mindst« hele døgnet med så få og billige opvarmninger som muligt – kun til
    »normalt«, og kun i timer, hvor varmepumpen faktisk ville gå i gang (tanken ligger under målet minus startgrænsen)."""
    h = hrs(24, price=lambda i: 1.0 if i in (2, 3) else 3.0)
    p = plan_dhw(h, 41.0, M, 40.0, 45.0, 50.0, "economy")
    runs = [x for x in p["hours"] if x["run"]]
    assert runs and all(x["target"] == 45.0 for x in runs)
    assert runs[0]["ts"] in (2 * 3600, 3 * 3600)  # den billige nat – tanken holder dertil
    # Morgenbadet kl. 7 tager tanken under »mindst« (42,6 → 38,1 °C): det må det gerne – den varmes igen i timen efter, så
    # den ikke står kold, når den næste vil i bad. Der købes ingen ekstra opvarmning til »højt« for at undgå det.
    assert p["under_hours"] == 0 and all(x["start"] >= 40.0 for x in p["hours"]) and p["hours"][7]["tank"] < 40.0
    assert p["hours"][8]["run"] and p["hours"][8]["target"] == 45.0 and p["lowest"]["tank"] >= 40.0
    # balance må også bruge »højt«: den fylder mere på i den billige nat, når det samlet bliver billigere end at varme
    # igen i en dyr time – aldrig dyrere end økonomi, og tanken holder stadig
    bal = plan_dhw(h, 41.0, M, 40.0, 45.0, 50.0, "balance")
    assert bal["under_hours"] == 0 and bal["kr"] <= p["kr"] and any(x["target"] == 50.0 for x in bal["hours"] if x["ts"] in (2 * 3600, 3 * 3600))
    assert p["state"] == "off" and p["next_run"]["ts"] == runs[0]["ts"] and p["runs"] == len(runs)
    assert abs(runs[0]["el"] - (45.0 - 40.2) * 0.12) < 0.15 and runs[0]["min"] == round(runs[0]["el"] / 0.12 / 0.3)
    assert abs(p["kr"] - sum(x["kr"] for x in p["hours"])) < 0.02
    # varm tank: ingen opvarmning, før den er nødvendig – og aldrig, mens tanken ligger tættere på målet end startgrænsen
    warm = plan_dhw(hrs(6), 44.5, M, 40.0, 45.0, 50.0, "economy")
    assert warm["runs"] == 0 and warm["state"] == "off" and warm["next_run"] is None
    # kold tank nu: varm straks
    cold = plan_dhw(hrs(6), 36.0, M, 40.0, 45.0, 50.0, "economy")
    assert cold["state"] == "normal" and cold["target"] == 45.0 and cold["hours"][0]["run"] and cold["hours"][0]["min"] == 30


def test_dhw_plan_before_a_long_block_and_priority() -> None:
    """En lang blokering (kl. 6–21): opvarmningen lægges tæt på blokeringen, så tanken går fuld ind i den. Økonomi varmer
    kun til »normalt«; balance må bruge »højt« lige før, når tanken ellers ikke kan holde igennem; komfort holder desuden
    tanken tæt på »normalt« i de frie timer. Der varmes aldrig i en blokeret time."""
    h = hrs(24, blocked=lambda i: 6 <= i < 21)
    eco, bal, com = (plan_dhw(h, 43.0, M, 40.0, 45.0, 50.0, x) for x in ("economy", "balance", "comfort"))
    for p in (eco, bal, com):
        assert not any(x["run"] for x in p["hours"] if x["blocked"])
    last = lambda p: max(x["ts"] for x in p["hours"] if x["run"] and x["ts"] < 6 * 3600)  # noqa: E731
    assert last(eco) == 5 * 3600 and all(x["target"] == 45.0 for x in eco["hours"] if x["run"])
    assert any(x["target"] == 50.0 for x in bal["hours"] if x["run"] and x["ts"] < 6 * 3600)
    assert bal["under_hours"] < eco["under_hours"] and bal["lowest"]["tank"] > eco["lowest"]["tank"]
    assert com["runs"] >= bal["runs"] and com["under_hours"] <= bal["under_hours"]
    assert eco["under_from"] is not None and eco["under_from"] >= 6 * 3600
    # blokeret nu og kold tank: der kan ikke varmes – planen siger det
    blk = plan_dhw(hrs(4, blocked=lambda i: True), 35.0, M, 40.0, 45.0, 50.0, "balance")
    assert blk["state"] == "off" and blk["runs"] == 0 and blk["under_hours"] == 4 and blk["under_from"] == 0
    # »Bad nu«: højt med det samme, også i en blokeret time
    boost = plan_dhw(hrs(4, blocked=lambda i: True), 35.0, M, 40.0, 45.0, 50.0, "economy", boost=True)
    assert boost["state"] == "high" and boost["target"] == 50.0 and boost["hours"][0]["run"] and boost["hours"][0]["tank"] > 45
    assert plan_dhw([], 40.0, M, 40.0, 45.0, 50.0)["state"] == "off"


def test_tank_may_be_cold_outside_the_hours_of_use() -> None:
    """Brugstiden: grænsen »mindst« gælder kun, når vandet bruges. Om aftenen kl. 21 med en lunken tank varmes der ikke
    til natten – opvarmningen lægges tæt på morgenen, så varmen ikke står og taber sig natten over. Komfort holder
    tanken over »mindst« hele døgnet."""
    use = [6 <= h < 21 for h in range(24)]
    h = hrs(12, start_hour=21)  # kl. 21 → kl. 9
    eco = plan_dhw(h, 39.5, M, 40.0, 45.0, 50.0, "economy", use=use)
    runs = [x for x in eco["hours"] if x["run"]]
    # kl. 5: sidste time før brugstiden (lige priser: mindst tab) – tanken er klar kl. 6, ikke først efter en opvarmning
    # i selve timen; kl. 8 varmes der igen efter morgenbadet
    assert eco["state"] == "off" and [x["ts"] for x in runs] == [8 * 3600, 11 * 3600]
    assert eco["hours"][9]["start"] >= 44.0 and not eco["hours"][9]["run"]
    assert eco["under_hours"] == 0 and eco["use"] == list(range(6, 21))
    assert eco["hours"][0]["use"] is False and eco["hours"][9]["use"] is True
    # tankens laveste punkt tælles i brugstiden – ikke natten, hvor den gerne må være kold
    assert eco["lowest"]["ts"] >= 9 * 3600 and min(x["start"] for x in eco["hours"][:8]) < 40.0
    # uden brugstid (hele døgnet): der varmes med det samme
    allday = plan_dhw(h, 39.5, M, 40.0, 45.0, 50.0, "economy", use=[True] * 24)
    assert allday["state"] == "normal" and allday["hours"][0]["run"]
    # uden for brugstiden varmes der ikke – heller ikke i komfort – kun i timen lige før brugstiden (klar kl. 6)
    com = plan_dhw(h, 39.5, M, 40.0, 45.0, 50.0, "comfort", use=use)
    assert com["state"] == "off" and not any(x["run"] for x in com["hours"][:8])
    assert all(x["start"] >= 40.0 for x in com["hours"][9:])
    # en lang blokering næste dag (fra kl. 7:30) flytter ikke opvarmningen til aftenen: kl. 21 er uden for brugstiden
    blk = plan_dhw(hrs(12, start_hour=21, blocked=lambda i: i >= 10), 38.7, M, 40.0, 45.0, 50.0, "economy", use=use)
    assert [x["ts"] for x in blk["hours"] if x["run"]][:1] == [8 * 3600] and blk["hours"][9]["start"] >= 44.0
    # en opvarmning, der er gået i gang uden for brugstiden, stoppes: rumvarmen rider på den varme, der allerede er lavet
    run = plan_dhw(h, 38.7, M, 40.0, 45.0, 50.0, "economy", use=use, running=45.0)
    assert run["state"] == "off" and not run["hours"][0]["run"]
    # »bad nu« varmer altid
    assert plan_dhw(h, 38.7, M, 40.0, 45.0, 50.0, "economy", boost=True, use=use)["state"] == "high"
    # den lærte brugstid: timerne med målbart forbrug; før noget er lært: hele døgnet
    m = TankModel(draw=[0.0] * 7 + [4.0] + [0.05] * 11 + [3.0] + [0.0] * 4, hours=200)
    assert [i for i, u in enumerate(m.use()) if u] == [7, 19] and all(TankModel().use())
    lrn = plan_dhw(hrs(12, start_hour=21), 39.5, m, 40.0, 45.0, 50.0, "economy")
    assert lrn["use"] == [7, 19] and lrn["state"] == "off"


def test_a_run_in_progress_is_counted_to_its_end() -> None:
    """En opvarmning, der er i gang, regnes færdig i den første time – ellers ville planen tro, at varmepumpen ikke går i
    gang så tæt på målet, og melde »fra« midt i den. I en blokeret time gælder det ikke."""
    off = plan_dhw(hrs(6), 43.5, M, 40.0, 45.0, 50.0, "economy")
    assert off["state"] == "off" and not off["hours"][0]["run"]
    on = plan_dhw(hrs(6), 43.5, M, 40.0, 45.0, 50.0, "economy", running=45.0)
    assert on["state"] == "normal" and on["target"] == 45.0 and on["hours"][0]["run"] and on["hours"][0]["min"] == 5
    blk = plan_dhw(hrs(6, blocked=lambda i: i == 0), 43.5, M, 40.0, 45.0, 50.0, "economy", running=45.0)
    assert blk["state"] == "off" and not blk["hours"][0]["run"]


def test_pause_after_a_run_is_learned_from_the_compressor() -> None:
    from custom_components.varmemodel.dhw import run_pause

    runs = [(0.0, 1800.0), (90000.0, 91800.0)]
    # kompressoren stopper ved skiftet tilbage og starter igen 6 og 4 minutter efter
    assert run_pause(runs, [(-600.0, 1805.0), (2160.0, 5000.0), (89000.0, 91800.0), (92040.0, 95000.0)]) == 5.0
    assert run_pause(runs[:1], [(-600.0, 5000.0)]) == 0.0  # kørte videre hen over skiftet
    assert run_pause(runs[:1], [(-600.0, 1800.0)]) is None  # ingen rumvarme bagefter: intet at lære
    assert run_pause([(0.0, 120.0)], [(-600.0, 5000.0)]) is None  # for kort til at være en opvarmning


def test_heating_keeps_going_while_the_tank_still_rises() -> None:
    """Varmepumpen stopper ved sin egen grænse under målet, og en elpatron tager resten: opvarmningen er i gang, så længe
    tanken stiger mod målet – til målet er nået, tanken står stille længe nok, eller der er gået for lang tid."""
    # mens varmepumpen varmer, huskes tanken og opvarmningens start
    f = finishing(None, True, True, 40.0, 45.0, 1000.0)
    assert f == {"t0": None, "t": 1000.0, "tank": 40.0, "s": 1000.0}
    f = finishing(f, True, True, 41.0, 45.0, 1060.0)
    assert f == {"t0": None, "t": 1060.0, "tank": 41.0, "s": 1000.0}  # samme opvarmning: starten beholdes
    # varmepumpen stopper ved 42: tanken er steget siden sidst → kører færdig, og stoppet tidsstemples
    f = finishing(f, False, True, 42.0, 45.0, 1100.0)
    assert f == {"t0": 1100.0, "t": 1100.0, "tank": 42.0, "s": 1000.0}
    # to minutter senere er den steget igen
    f = finishing(f, False, True, 42.6, 45.0, 1220.0)
    assert f == {"t0": 1100.0, "t": 1220.0, "tank": 42.6, "s": 1000.0}
    # en lille stigning tæller ikke, men der ventes endnu
    f2 = finishing(f, False, True, 42.7, 45.0, 1340.0)
    assert f2 == f
    # ingen stigning i 6 minutter – men opvarmningen begyndte for under 20 min. siden: elpatronen kan stadig komme (0.45.0)
    assert finishing(f, False, True, 42.7, 45.0, 1220.0 + 361) == f
    # … først når begge dele er gået, varmer intet længere
    assert finishing(f, False, True, 42.7, 45.0, 1000.0 + 1201) is None
    assert finishing(f, False, True, 42.7, 45.0, 1220.0 + 361, start_wait=0.0) is None
    # målet nået (inden for 0,25 °C): færdig
    assert finishing(f, False, True, 44.8, 45.0, 1340.0) is None
    # aldrig længere end en time efter varmepumpens stop – også selv om tanken stiger
    assert finishing({"t0": 1100.0, "t": 4600.0, "tank": 43.0, "s": 1000.0}, False, True, 44.0, 45.0, 4701.0) is None
    # en ny opvarmning efter en afsluttet: ny start
    assert finishing(f, True, True, 41.0, 45.0, 9000.0)["s"] == 9000.0
    # uden en opvarmning forud, uden mål eller med varmt vand slået fra: ingenting
    assert finishing(None, False, True, 42.0, 45.0, 1100.0) is None
    assert finishing(f, False, True, 42.0, None, 1100.0) is None and finishing(f, False, False, 42.0, 45.0, 1100.0) is None


def test_start_threshold_only_learns_from_runs_after_a_correction() -> None:
    """Har vagten set, at varmepumpen først gik i gang længere nede (``gap_t``), tæller kun opvarmninger efter det for
    startgrænsen – ellers ville en gammel opvarmning fra før en ændring på varmepumpens panel trække den op igen."""
    temps = [(i * 60.0, 39.0 if i < 100 else 34.0 if i < 400 else 44.0) for i in range(600)]
    runs = [(60 * 10.0, 60 * 40.0), (60 * 300.0, 60 * 330.0)]  # gammel start ved 39, ny start ved 34
    targets = [(0.0, 45.0)]
    old = learn_tank(temps, runs, lambda ts: 0, targets=targets, prev=TankModel(gap=11.0))
    assert old.gap == 6.0  # uden rettelse: det mindste, der er set
    new = learn_tank(temps, runs, lambda ts: 0, targets=targets, prev=TankModel(gap=11.0, gap_t=60 * 200.0))
    assert new.gap == 11.0 and new.gap_t == 60 * 200.0  # kun den nye opvarmning tæller (45 − 34 = 11)
    assert TankModel.from_dict(new.as_dict()).gap_t == 60 * 200.0


def test_heater_runs_merge_and_energy() -> None:
    """Elpatronen i opvarmningerne (0.47.0): varmepumpens og elpatronens kørsler lægges sammen, elpatronens el regnes af
    effekten (eller mærkeeffekten), og startgrænsen læres kun af varmepumpens egne starter."""
    from custom_components.varmemodel.dhw import heater_energy, merge_runs

    assert merge_runs([(0, 1200), (600, 2400), (2450, 3000), (5000, 5600)]) == [(0, 3000), (5000, 5600)]
    # uden måler: 3 kW i 20 min. = 1 kWh
    cum = heater_energy([(0, False), (600, True), (1800, False)], None, 3.0, 3600)
    assert abs(cum[-1][1] - 1.0) < 1e-6
    # med måler: 2,8 kW de første 10 min., 2,9 de næste 10
    cum = heater_energy([(600, True), (1800, False)], [(600, 2.8), (1200, 2.9)], 3.0, 3600)
    assert abs(cum[-1][1] - (2.8 + 2.9) / 6) < 1e-3
    # en elpatron, der går i gang tæt på målet, lærer ikke varmepumpen en lille startgrænse
    temps = [(t, 44.0 + (t - 1000) / 600 if t >= 1000 else 44.0) for t in range(0, 4000, 60)]
    m = learn_tank(temps, [(1000, 1600)], lambda ts: 12, 20.0, targets=[(0, 45.0)], gap_runs=[])
    assert m.gap == 5.0
    m = learn_tank(temps, [(1000, 1600)], lambda ts: 12, 20.0, targets=[(0, 45.0)])
    assert m.gap == 1.0


def test_tank_loss_with_water_meter_uses_only_dry_hours() -> None:
    """Med husets vandmåler (0.56.0) tæller kun timer uden vandforbrug (og timen efter) med i tabet, og tabet er medianen:
    to døgn med tab 2 % pr. time og et lille, jævnt forbrug (0,3 °C) i hver anden time om dagen kl. 8–20. Uden måler
    ligner de rolige dagtimer tab og trækker det op; med måleren rammer tabet de 2 %."""
    temps: list[tuple[float, float]] = []
    water: list[tuple[float, float]] = [(0.0, 1000.0)]
    t, vol, ts = 50.0, 1000.0, 0.0
    for h in range(72):
        hour = h % 24
        use = 8 <= hour <= 20 and hour % 2 == 0
        for k in range(12):
            temps.append((ts + k * 300, round(t - (0.02 * (t - 20.0) + (0.3 if use else 0.0)) * k / 12, 4)))
        t -= 0.02 * (t - 20.0) + (0.3 if use else 0.0)
        if use:
            vol += 10.0
            water.append((ts + 1800, vol))
        ts += 3600
    temps.append((ts, t))
    dry = learn_tank(temps, [], lambda x: int(x // 3600) % 24, 20.0, water=water)
    assert abs(dry.loss - 0.02) < 0.001 and dry.dry > 0
    # en død måler (står stille hele perioden) bruges ikke
    dead = learn_tank(temps, [], lambda x: int(x // 3600) % 24, 20.0, water=[(0.0, 5.0), (ts, 5.0)])
    assert dead.dry == 0
    assert TankModel.from_dict(dry.as_dict()).dry == dry.dry


def test_el_per_degree_follows_the_outdoor_temperature_when_the_runs_show_it() -> None:
    """0.78.1: el pr. °C læres mod udetemperaturen af de opvarmninger, varmepumpen har lavet alene – og bruges kun, når
    de viser det sikkert (nok opvarmninger, nok forskel i vejret, hældningen mindst to standardfejl fra nul)."""
    from custom_components.varmemodel.dhw import el_out_fit

    obs = [[i * 86400.0, -4.0 + i, 0.40 - 0.012 * i + (0.004 if i % 2 else -0.004)] for i in range(14)]  # −4 … 9 °C ude
    rel, ref, n = el_out_fit(obs)
    assert n == 14 and abs(ref - 2.5) < 0.01 and -0.045 < rel < -0.03  # ca. −3,7 % pr. °C omkring 2,5 °C ude
    assert el_out_fit(obs[:8])[:2] == (0.0, 0.0)  # for få opvarmninger
    assert el_out_fit([[x[0], 2.0 + 0.1 * i, x[2]] for i, x in enumerate(obs)])[:2] == (0.0, 0.0)  # samme vejr hele tiden
    assert el_out_fit([[x[0], x[1], 0.32 + (0.03 if i % 2 else -0.03)] for i, x in enumerate(obs)])[:2] == (0.0, 0.0)  # kun støj
    # én opvarmning, hvor nogen brugte vand imens, flytter ikke tallet
    assert abs(el_out_fit([*obs, [99.0, 3.0, 1.5]])[0] - rel) < 0.004

    m = TankModel(el=0.32, el_out=rel, el_ref=ref)
    assert m.el_at(None) == 0.32 and m.el_at(ref) == 0.32 and m.el_at(ref + 5) < 0.27 and m.el_at(ref - 5) > 0.37
    assert TankModel(el=0.32).el_at(-10.0) == 0.32  # ikke lært: samme tal uanset vejret
    assert m.el_at(60.0) == 0.16 and TankModel.from_dict(m.as_dict()).el_out == rel

    # planen: to lige dyre timer – den milde vælges, når sammenhængen er lært; uden den den sene (mindst tab)
    # (tanken når grænsen i time 2; time 1 er mild)
    hrs = [DhwHour(ts=i * 3600, price=1.0, blocked=False, hour=i, t_out=8.0 if i == 1 else -2.0) for i in range(6)]
    use = [True] * 24
    warm = plan_dhw(hrs, 40.6, TankModel(el=0.32, el_out=rel, el_ref=ref, loss=0.02, hours=1), 40.0, 50.0, 55.0, use=use)
    flat = plan_dhw(hrs, 40.6, TankModel(el=0.32, loss=0.02, hours=1), 40.0, 50.0, 55.0, use=use)
    runs = lambda p: [i for i, x in enumerate(p["hours"]) if x["run"]]  # noqa: E731
    assert runs(warm) == [1] and runs(flat) == [2]
    assert sum(x["el"] for x in warm["hours"]) < 0.9 * sum(x["el"] for x in flat["hours"])
    # en tank, der ikke mangler noget, varmes ikke, bare fordi en time er mild
    assert not runs(plan_dhw(hrs, 49.0, TankModel(el=0.32, el_out=rel, el_ref=ref, loss=0.005, hours=1), 40.0, 50.0, 55.0, use=use))

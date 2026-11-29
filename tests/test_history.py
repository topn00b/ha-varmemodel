"""Historik for gulvkredsen og rummene (0.42.0): flow af varmebalancen, nætter og før/efter for ændringer."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from custom_components.varmemodel.history import compare, loop_flow, nights, open_shares, pattern_label, steady_flows, typical_flows

V = [("sensor.gang", "Gang"), ("sensor.kontor", "Kontor"), ("sensor.sov", "Soveværelse")]


def _row(ts, q=3.6, sup=30.0, ret=27.0, comp=60.0, dhw=0.0, df=0.0, pump=60.0, v=None):
    return {"ts": ts, "q": q, "sup": sup, "ret": ret, "comp": comp, "dhw": dhw, "df": df, "pump": pump,
            "v": v if v is not None else {"sensor.gang": 60.0, "sensor.kontor": 60.0, "sensor.sov": 60.0}}


def test_flow_and_patterns() -> None:
    """3,6 kWh varme på en time og 3 K over fordeleren = 17,2 L/min; mønstret navngives efter de lukkede kredse."""
    assert abs(loop_flow(3.6, 3.0) - 17.22) < 0.01
    assert pattern_label([]) == "alle åbne" and pattern_label(["Kontor"]) == "Kontor lukket"
    assert pattern_label(["Gang", "Kontor", "Soveværelse"]) == "Gang, Kontor og Soveværelse lukket"


def test_steady_flows_keeps_only_calm_hours() -> None:
    """Kun timer med rolig drift tæller: hele timen kompressor (også timen før – ingen opstart) og pumpe, intet varmt vand,
    lidt afrimning, telestater helt åbne eller lukkede, ΔT og varme store nok. Uden valgt pumpe (None) springes pumpekravet over."""
    rows = [{**_row(-3600), "q": None}, _row(0), _row(3600, comp=50.0), _row(7200), _row(10800, dhw=10.0), _row(14400, df=8.0),
            _row(18000, pump=30.0), _row(21600, v={"sensor.gang": 60.0, "sensor.kontor": 30.0, "sensor.sov": 0.0}),
            _row(25200, sup=28.0, ret=27.0), _row(28800, q=1.0),
            _row(32400, v={"sensor.gang": 60.0, "sensor.kontor": 60.0, "sensor.sov": 0.0}), _row(36000, pump=None), {**_row(39600), "q": None}]
    f = steady_flows(rows, V)
    assert [x["ts"] for x in f] == [0, 32400, 36000]  # 7200 er timen efter en kort kørsel (opstart)
    assert f[0]["mønster"] == "alle åbne" and f[1]["mønster"] == "Soveværelse lukket" and f[1]["lukket"] == ["Soveværelse"]
    assert f[0]["flow"] == 17.2 and f[0]["dt"] == 3.0
    t = typical_flows(f, 0, min_hours=1)
    assert t["alle åbne"] == {"flow": 17.2, "timer": 2} and t["Soveværelse lukket"]["timer"] == 1
    assert typical_flows(f, 0) == {"alle åbne": {"flow": 17.2, "timer": 2}}


def _nights_fixture():
    """Fire nætter: før ændringen stiger Gang 0,3 og Kontor 0,7 (snit 0,5); efter stiger Gang 0,7 og Kontor 0,3."""
    tz = timezone(timedelta(hours=1))
    first = datetime(2026, 11, 20, 12, tzinfo=tz)
    room_t, q_h, t_out, vmin, rows = {}, {}, {}, {}, []
    change = datetime(2026, 11, 22, 13, 30, tzinfo=tz).timestamp()
    for d in range(4):
        start = datetime(2026, 11, 20 + d, 21, tzinfo=tz)
        s_ts = int(start.timestamp())
        after = s_ts >= change
        g, k = (0.7, 0.3) if after else (0.3, 0.7)
        room_t[s_ts - 3600] = {"sensor.gang": 20.0, "sensor.kontor": 19.5}
        room_t[s_ts + 8 * 3600] = {"sensor.gang": 20.0 + g, "sensor.kontor": 19.5 + k}
        for h in range(9):
            ts = s_ts + h * 3600
            q_h[ts], t_out[ts] = 3.5, 2.0
            vmin[ts] = {"sensor.gang": 60.0, "sensor.kontor": 60.0 if h < (3 if after else 6) else 0.0}
            rows.append(_row(ts, sup=30.0, ret=27.0 if not after else 26.8,
                             v={"sensor.gang": 60.0, "sensor.kontor": vmin[ts]["sensor.kontor"], "sensor.sov": 0.0}))
    flows = steady_flows(rows, V)
    nts = nights(room_t, q_h, t_out, vmin, [("sensor.gang", "Gang"), ("sensor.kontor", "Kontor")], V[:2], flows,
                 first, first + timedelta(days=3))
    return nts, flows, change


def test_nights_relative_rise_valve_hours_and_flow() -> None:
    """Nat for nat: varme, ude, stigning, stigning i forhold til snittet, telestaternes åbne timer og flowet pr. mønster."""
    nts, _flows, _change = _nights_fixture()
    assert [x["nat"] for x in nts] == ["2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23"]
    n0 = nts[0]
    assert n0["kwh"] == 31.5 and n0["ude"] == 2.0 and n0["stigning"] == {"Gang": 0.3, "Kontor": 0.7}
    assert n0["rel"] == {"Gang": -0.2, "Kontor": 0.2} and n0["åben_t"] == {"Gang": 9.0, "Kontor": 6.0}
    assert n0["flow"]["Soveværelse lukket"] == 17.2 and n0["flow"]["Kontor og Soveværelse lukket"] == 17.2
    assert nts[3]["rel"] == {"Gang": 0.2, "Kontor": -0.2} and nts[3]["åben_t"]["Kontor"] == 3.0


def test_compare_before_and_after_a_change() -> None:
    """Før/efter: hele nætter på hver side (natten med ændringen midt i tæller ikke), medianer pr. rum og flow pr. mønster."""
    nts, flows, change = _nights_fixture()
    c = compare(change, nts, flows)
    assert c["nætter_før"] == 2 and c["nætter_efter"] == 2  # 20/11 og 21/11 før; 22/11 og 23/11 efter (ændring 22/11 kl. 13:30)
    assert c["rum"]["Gang"] == {"rel_før": -0.2, "rel_efter": 0.2, "åben_før": 9.0, "åben_efter": 9.0}
    assert c["rum"]["Kontor"]["åben_før"] == 6.0 and c["rum"]["Kontor"]["åben_efter"] == 3.0
    fa = c["flow"]["Soveværelse lukket"]
    assert fa["før"] == 17.2 and fa["efter"] == round(3.6 / (4.18 * 3.2) * 60, 1) and fa["timer_før"] >= 2 and fa["timer_efter"] >= 2
    # En ændring uden nætter efter: kun før
    c2 = compare(nts[-1]["til"] + 3600, nts, flows)
    assert c2["nætter_efter"] == 0 and c2["rum"]["Gang"]["rel_efter"] is None


def test_open_share_per_loop_and_day() -> None:
    """Kredsenes åbne-andel (0.45.0): telestatens åbne minutter i procent af kompressorens rumvarme-minutter, pr. døgn og
    samlet for de seneste syv – varmt vand tæller ikke som rumvarme, og timer næsten uden drift tæller ikke."""
    day = lambda ts: f"2026-11-{20 + int(ts // 86400):02d}"  # noqa: E731
    rows = []
    for d in range(3):
        for h in range(4):
            ts = d * 86400 + h * 3600
            rows.append(_row(ts, comp=60.0, dhw=30.0 if h == 0 else 0.0,
                             v={"sensor.gang": 60.0, "sensor.kontor": 30.0 if d < 2 else 0.0, "sensor.sov": None if d == 0 else 15.0}))
    rows.append(_row(3 * 86400, comp=3.0, v={"sensor.gang": 3.0}))  # næsten ingen drift: tæller ikke
    out = open_shares(rows, V, day)
    assert [x["dag"] for x in out["døgn"]] == ["2026-11-20", "2026-11-21", "2026-11-22"]
    d0, d1, d2 = out["døgn"]
    # 3,5 timers rumvarme pr. døgn (én time har 30 min. varmt vand); Gang er åben hele tiden (højst rumvarme-minutterne)
    assert d0["timer"] == 3.5 and d0["rum"] == {"Gang": 100, "Kontor": 57} and "Soveværelse" not in d0["rum"]
    assert d1["rum"] == {"Gang": 100, "Kontor": 57, "Soveværelse": 29} and d2["rum"]["Kontor"] == 0
    assert out["uge"]["timer"] == 10.5 and out["uge"]["rum"] == {"Gang": 100, "Kontor": 38, "Soveværelse": 19}
    assert open_shares([], V, day) == {"døgn": [], "uge": {"timer": 0.0, "rum": {}}, "simuleret": []}
    # Et rum uden telestat (altid åben): simuleret kald fra rækkernes »vs« (minutter under gulv + bånd, mens kompressoren kørte)
    for r in rows:
        r["vs"] = {"sensor.bad": 45.0}
    sim = open_shares(rows, V, day, virtual=[("sensor.bad", "Bad")])
    assert sim["simuleret"] == ["Bad"] and sim["uge"]["rum"]["Bad"] == 79 and sim["døgn"][0]["rum"]["Bad"] == 79
    assert sim["uge"]["rum"]["Gang"] == 100  # de rigtige telestater er uændrede

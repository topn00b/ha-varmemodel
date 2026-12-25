"""Ændringsloggen og støjgrænsen (0.99.0): produktet skal selv vise, hvad der blev ændret, og om det kan ses."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math

from custom_components.varmemodel import beforeafter, changes

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc).timestamp()


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def test_a_change_is_one_line_with_from_and_to():
    log: list[dict] = []
    changes.note(log, T0, "indstilling", "Højeste setpunkt", "22.0", "21.0", "Loft")
    changes.note(log, T0 + 60, "indstilling", "Højeste setpunkt", "21.0", "21.5", "Loft")  # prøver sig frem: samles
    changes.note(log, T0 + 90, "indstilling", "Højeste setpunkt", "22.0", "23.0", "Kvist")  # en anden kilde
    changes.note(log, T0 + 7200, "indstilling", "Højeste setpunkt", "21.5", "22.0", "Loft")
    assert [(x["fra"], x["til"], x["kilde"]) for x in log] == [("22.0", "21.5", "Loft"), ("22.0", "23.0", "Kvist"), ("21.5", "22.0", "Loft")]
    # frem og tilbage inden for ti minutter er ingen ændring, og det samme igen heller ikke
    changes.note(log, T0 + 9000, "indstilling", "Prioritet", "economy", "comfort")
    changes.note(log, T0 + 9100, "indstilling", "Prioritet", "comfort", "economy")
    changes.note(log, T0 + 9200, "udgave", "Varmemodel", "1.0", "1.0")
    assert len(log) == 3


def test_changes_are_grouped_by_day_and_source():
    log: list[dict] = []
    changes.note(log, T0, "indstilling", "Højeste setpunkt", "22.0", "21.0", "Loft")
    changes.note(log, T0 + 3600, "udgave", "Varmemodel", "1.0", "1.1")  # gælder hele huset: begge kilder
    changes.note(log, T0 + 86400, "indstilling", "Bad: gulv", "20.0", "20.5", "Gulvvarme")
    g = changes.group(log, _day, ["Gulvvarme", "Loft"])
    assert list(g) == [("2026-01-05", "Gulvvarme"), ("2026-01-05", "Loft"), ("2026-01-06", "Gulvvarme")]
    assert [x["hvad"] for x in g[("2026-01-05", "Loft")]] == ["Højeste setpunkt", "Varmemodel"]
    assert changes.text(g[("2026-01-05", "Loft")]) == ["Højeste setpunkt 22,0 → 21,0", "Varmemodel 1.0 → 1.1"]
    assert changes.text([{"art": "indstilling", "hvad": "Prioritet", "fra": "economy", "til": "comfort"},
                         {"art": "indstilling", "hvad": "Rød: ingen varme", "fra": True, "til": False}]) == [
        "Prioritet økonomi → komfort", "Rød: ingen varme on → off"]


def test_a_day_is_measured_on_what_it_ended_with():
    """Før/efter måles på hele døgn: det, der blev stillet tilbage samme dag, er ingen ændring – loggen har det stadig."""
    log: list[dict] = []
    for i, (a, b) in enumerate((("22.0", "21.0"), ("21.0", "22.0"))):
        changes.note(log, T0 + i * 3600, "indstilling", "Højeste setpunkt", a, b, "Loft")
    for i, (a, b) in enumerate((("7", "10"), ("10", "5"))):
        changes.note(log, T0 + i * 3600, "indstilling", "Ventilation maks. dag", a, b, "Loft")
    assert len(log) == 4
    assert changes.text(changes.net(log)) == ["Ventilation maks. dag 7 → 5"] and changes.net(log[:2]) == [] and log[0]["til"] == "21.0"


def _days(n: int, el, gd=lambda i: 10.0 + 3 * math.sin(i / 5)) -> dict:  # noqa: ANN001
    out = {}
    for i in range(n):
        e, g = el(i), gd(i)
        c = {"el": e * g, "kr": 2 * e * g, "el_snit": 2.4 * e * g, "el_billigst": 1.6 * e * g}
        out[(date(2026, 1, 1) + timedelta(days=i)).isoformat()] = {
            "kilder": {"Gulvvarme": {"c": c, "bestilt": 40.0, "leveret": 38.0, "timer": 24}}, "rum": {}, "gd": g, "gd_n": 24}
    return out


def test_before_after_says_whether_it_can_be_seen():
    """Samme regning på husets egne døgn uden ændring giver også udslag. Først når virkningen er større, kan den ses."""
    noisy = lambda i: 1.0 + 0.08 * math.sin(i * 2.3)  # noqa: E731
    day = (date(2026, 1, 1) + timedelta(days=30)).isoformat()
    r = beforeafter.compare(_days(60, noisy), day, "Gulvvarme", [])
    lim = r["el_gd"]["grænse"]
    assert 1 <= lim <= 15 and abs(r["el_gd"]["pct"]) <= lim and r["dom"] == "kan ikke ses endnu"
    # en rigtig besparelse på 30 % fra dagen: den kan ses
    r = beforeafter.compare(_days(60, lambda i: noisy(i) * (0.7 if i > 30 else 1.0)), day, "Gulvvarme", [])
    assert r["el_gd"]["pct"] <= -28 and r["dom"] == "kan ses"
    # for kort historik til at kende husets støj: det siges, i stedet for at gætte
    r = beforeafter.compare(_days(18, noisy), (date(2026, 1, 1) + timedelta(days=9)).isoformat(), "Gulvvarme", [])
    assert r["el_gd"]["grænse"] is None and r["dom"] == "støjen kendes ikke endnu"

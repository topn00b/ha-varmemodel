"""Kortenes tekster: kortene tegnes i node af et opdigtet hus, og det, der står, læses.

Tegningen er den samme som ``tools/render_check.js`` laver af et rigtigt dashboard før hver udgivelse."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node er ikke installeret")

NOW = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
AT = lambda h: (NOW + timedelta(hours=h)).isoformat()  # noqa: E731


def box(tmp_path: Path, state: str = "off", price: str = "0.61", kind: str = "Luft-vand", **plan: Any) -> str:
    """Teksten i boksen øverst på anlæg-kortet: zone, pris og plan."""
    ent = {"status": "hus", "plan_now": "kilde"}
    states = [{"entity_id": "sensor.status", "state": "ok", "attributes": {}},
              {"entity_id": "sensor.plan_now", "state": state, "attributes": {"plan": [], **plan}},
              {"entity_id": "sensor.pris", "state": price, "attributes": {}},
              {"entity_id": "sensor.zone", "state": "green", "attributes": {}}]
    dump = [states, {"entities": [{"ei": f"sensor.{k}", "pl": "varmemodel", "di": d, "tk": k} for k, d in ent.items()]},
            [{"id": "hus", "name": "Hus"}, {"id": "kilde", "name": "Kilde", "via_device_id": "hus", "model": kind}],
            {"views": [{"title": "Varme", "cards": [{"type": "custom:varmemodel-anlaeg-card", "price": "sensor.pris", "zone": "sensor.zone"}]}]}]
    (tmp_path / "dump.json").write_text(json.dumps([{"result": x} for x in dump]), encoding="utf-8")
    res = subprocess.run([NODE, ROOT / "tools" / "render_check.js", tmp_path / "dump.json", "--html", tmp_path / "ud.json"],  # noqa: S603
                         capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    html = next(x["html"] for x in json.loads((tmp_path / "ud.json").read_text(encoding="utf-8")) if x["type"].endswith("anlaeg-card"))
    return re.sub(r"<[^>]*>", " ", re.search(r'<div class="sub">(.*?)</div>', html)[1]).strip()


def test_the_box_says_why_the_heat_is_off(tmp_path: Path) -> None:
    """Off i en grøn time: prisen, der ventes på, mod den, der står øverst i boksen – og om rummene holder imens."""
    t = box(tmp_path, next_on=AT(0), pause={"pris": 0.2785, "holder": True})
    assert t.endswith(" · venter på billigere strøm: i snit 0,28 kr mod 0,61 nu, og rummene holder grænsen") and t.startswith("Plan: off · start kl. ")


def test_a_guessed_price_is_shown_as_one(tmp_path: Path) -> None:
    t = box(tmp_path, next_on=AT(0), pause={"pris": 0.2785, "anslået": True, "holder": True})
    assert t.endswith(" · venter på billigere strøm: i snit ca. 0,28 kr mod 0,61 nu, og rummene holder grænsen")


def test_the_room_that_goes_under_is_named(tmp_path: Path) -> None:
    t = box(tmp_path, next_on=AT(0), pause={"pris": 0.2785, "holder": False, "rum": "Rum <1>", "temp": 19.6})
    assert t.endswith(" · venter på billigere strøm: i snit 0,28 kr mod 0,61 nu, men Rum &lt;1&gt; kommer under grænsen (19,6 °C)")


def test_never_a_price_that_is_not_lower_than_the_one_shown(tmp_path: Path) -> None:
    """Planen regner med timens pris, boksen viser kvarterets. Er kvarteret billigere end den næste kørsel, er prisen ikke grunden."""
    t = box(tmp_path, price="0.28", next_on=AT(0), pause={"pris": 0.2785, "holder": True})
    assert "strøm" not in t and t.endswith(" · rummene er varme nok så længe")


def test_warm_enough_is_a_reason_of_its_own(tmp_path: Path) -> None:
    assert box(tmp_path, next_on=AT(0), pause={"holder": True}).endswith(" · rummene er varme nok så længe")
    assert box(tmp_path, pause={"holder": True}) == "Plan: off · rummene er varme nok"
    # holder de ikke, og er det ikke prisen, siger boksen ikke noget, den ikke ved
    assert box(tmp_path, pause={"holder": False, "rum": "Rum 1", "temp": 19.6}) == "Plan: off"


def test_nothing_is_added_while_heating_or_blocked(tmp_path: Path) -> None:
    assert box(tmp_path, state="heat", heat_kw=2.0, pause=None) == "Plan: on 2,0 kW"
    assert box(tmp_path, state="blocked", pause=None) == "Plan: blokeret"
    assert box(tmp_path) == "Plan: off"  # en ældre integration uden »pause«


def test_the_same_for_an_air_source(tmp_path: Path) -> None:
    """Luft-luft har samme boks. Varmer den op før rød, står det der i forvejen – så er »varme nok« ikke grunden."""
    t = box(tmp_path, kind="Luft-luft", next_on=AT(0), pause={"pris": 0.2785, "holder": True})
    assert t.endswith(" · venter på billigere strøm: i snit 0,28 kr mod 0,61 nu, og rummene holder grænsen")
    pre = {"fra": AT(1), "til": AT(2), "blokering_fra": AT(2), "blokering_til": AT(5), "kwh": 0.4}
    t = box(tmp_path, kind="Luft-luft", next_on=AT(1), preload_window=pre, pause={"holder": True})
    assert "opvarmning før rød" in t and "varme nok" not in t


def reach(tmp_path: Path, steps: tuple[str, ...] = ("HighMid", "powerful"), **step: Any) -> str:
    """Teksten i afsnittet »Hvor langt når varmen?« på luft-luft-fanen – tom, når det ikke er der."""
    fan = lambda x, y: {"Loft": {"grader_pr_kwh_el": 0.8, "grader_pr_time": x, "usikkerhed_t": 0.03, "målinger": 90, "døgn": 9},  # noqa: E731
                        "Repos": {"grader_pr_kwh_el": 0.6, "grader_pr_time": y, "usikkerhed_t": 0.05, "målinger": 90, "døgn": 9}}
    att = {"trin": 0, "føler": "Repos", "maks_blæser": "powerful",
           "trin_liste": [{"trin": k, "blæser": f, "setpunkt": 21.0, "niveau": 0.0, "w": 300 + 50 * k} for k, f in enumerate(steps)],
           "rum_pr_blæser": {"HighMid": fan(0.25, 0.20), "High": fan(0.21, 0.45), "powerful": fan(0.30, 0.19)},
           "luftstrøm": {"Loft": {"bedst": "powerful", "bedst_c_t": 0.302, "mindst": "High", "mindst_c_t": 0.208, "sikker": True}}, **step}
    ent = {"status": "hus", "plan_now": "kilde", "air_step": "kilde"}
    states = [{"entity_id": "sensor.status", "state": "ok", "attributes": {}},
              {"entity_id": "sensor.plan_now", "state": "heat", "attributes": {"plan": [], "kind": "air_air"}},
              {"entity_id": "sensor.air_step", "state": "0", "attributes": att}]
    dump = [states, {"entities": [{"ei": f"sensor.{k}", "pl": "varmemodel", "di": d, "tk": k} for k, d in ent.items()]},
            [{"id": "hus", "name": "Hus"}, {"id": "kilde", "name": "Kvistpumpen", "via_device_id": "hus", "model": "Luft-luft"}],
            {"views": [{"title": "Varme", "cards": [{"type": "custom:varmemodel-anlaeg-card", "source": "Kvistpumpen"}]}]}]
    (tmp_path / "dump.json").write_text(json.dumps([{"result": x} for x in dump]), encoding="utf-8")
    res = subprocess.run([NODE, ROOT / "tools" / "render_check.js", tmp_path / "dump.json", "--html", tmp_path / "ud.json"],  # noqa: S603
                         capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    html = " ".join(x["html"] for x in json.loads((tmp_path / "ud.json").read_text(encoding="utf-8")) if x["type"].endswith("anlaeg-card"))
    m = re.search(r'<div class="b" data-s="reach">(.*?)<!--/reach-->', html, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", m[1])).replace(" :", ":").strip() if m else ""


def test_the_card_shows_how_far_the_heat_reaches(tmp_path: Path) -> None:
    """0.100.5 (brugeren 29/12-2026: »det burde modellen både vise og have lært«): synligt på kortet, ikke i en fold-ud."""
    t = reach(tmp_path)
    assert t.startswith("Hvor langt når varmen?") and "HighMid High powerful" in t
    assert re.search(r"Loft 0,25 °C ±0,03 0,21 °C ±0,03 0,30 °C ±0,03", t) and re.search(r"Repos \(ved enheden\) 0,20 °C ±0,05 0,45 °C", t)
    assert "Loft får mest på powerful: 0,30 °C i timen mod 0,21 på High. Mangler rummet varme, vælges powerful." in t
    # blæseren er ikke tilladt nu: det står der
    t = reach(tmp_path, ("HighMid", "High"), **{"maks_blæser": "High"})
    assert "Maks. blæser er sat til High, så powerful bruges ikke nu." in t
    # forskellen er ikke større end usikkerheden
    t = reach(tmp_path, luftstrøm={"Loft": {"bedst": "powerful", "bedst_c_t": 0.26, "mindst": "High", "mindst_c_t": 0.24, "sikker": False}})
    assert "Loft: ingen sikker forskel mellem blæserne endnu." in t
    # tal fra før 0.100.5 har ikke varmen pr. time: intet afsnit
    assert reach(tmp_path, rum_pr_blæser={"High": {"Loft": {"grader_pr_kwh_el": 0.8, "målinger": 9}}}) == ""


def drawings(tmp_path: Path, kind: str = "Luft-vand", room: dict[str, Any] | None = None, devices: tuple[str, ...] = ("foeler", "foeler")) -> list[str]:
    """Anlæg-kortet, bred og smal: et rum, hvis temperatur og fugt kommer fra hver sin entitet på de to enheder."""
    ent = {"status": "hus", "plan_now": "kilde", "room": "rum"}
    states = [{"entity_id": "sensor.status", "state": "ok", "attributes": {}},
              {"entity_id": "sensor.plan_now", "state": "heat", "attributes": {"plan": [], "kind": "hydronic" if kind == "Luft-vand" else "air_air"}},
              {"entity_id": "sensor.room", "state": "0.4", "attributes": {"temperaturføler": "sensor.temp", "i_plan": True, "gulv": 20.0, **(room or {})}},
              {"entity_id": "sensor.temp", "state": "21.4", "attributes": {"device_class": "temperature"}},
              {"entity_id": "sensor.fugt", "state": "63.4", "attributes": {"device_class": "humidity"}},
              {"entity_id": "sensor.fugt_valgt", "state": "58", "attributes": {"device_class": "humidity"}}]
    ents = [{"ei": f"sensor.{k}", "pl": "varmemodel", "di": d, "tk": k} for k, d in ent.items()]
    ents += [{"ei": "sensor.temp", "pl": "x", "di": devices[0]}, {"ei": "sensor.fugt", "pl": "x", "di": devices[1]}, {"ei": "sensor.fugt_valgt", "pl": "x", "di": "andet"}]
    dump = [states, {"entities": ents},
            [{"id": "hus", "name": "Hus"}, {"id": "kilde", "name": "Kilde", "via_device_id": "hus", "model": kind},
             {"id": "rum", "name": "Alrum", "via_device_id": "kilde", "model": "Rum"}, {"id": "foeler", "name": "Føler"}, {"id": "andet", "name": "Andet"}],
            {"views": [{"title": "Varme", "cards": [{"type": "custom:varmemodel-anlaeg-card", "source": "Kilde"}]}]}]
    (tmp_path / "dump.json").write_text(json.dumps([{"result": x} for x in dump]), encoding="utf-8")
    res = subprocess.run([NODE, ROOT / "tools" / "render_check.js", tmp_path / "dump.json", "--html", tmp_path / "ud.json"],  # noqa: S603
                         capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    return [x["html"] for x in json.loads((tmp_path / "ud.json").read_text(encoding="utf-8")) if x["type"].endswith("anlaeg-card")]


@pytest.mark.parametrize("kind", ["Luft-vand", "Luft-luft"])
def test_the_rooms_humidity_stands_by_the_temperature(tmp_path: Path, kind: str) -> None:
    """0.100.7 (brugeren 31/12-2026: »Kan der komme RF på ved temperaturene«): fugten fra den samme føler som temperaturen
    findes af sig selv; et tryk åbner dens historik."""
    out = drawings(tmp_path, kind)
    assert len(out) >= 2  # bred og smal
    for html in out:
        assert "Alrum" in html and re.search(r'data-e="sensor\.fugt"[^>]*>RF 63 %<', html), html[:200]


def test_the_chosen_humidity_sensor_comes_first(tmp_path: Path) -> None:
    for html in drawings(tmp_path, room={"fugtføler": "sensor.fugt_valgt"}):
        assert re.search(r'data-e="sensor\.fugt_valgt"[^>]*>RF 58 %<', html) and "RF 63 %" not in html


def test_no_humidity_without_a_sensor(tmp_path: Path) -> None:
    for html in drawings(tmp_path, devices=("foeler", "andet")):
        assert "Alrum" in html and "RF " not in html


def test_the_tiles_never_overlap(tmp_path: Path) -> None:
    """Felterne blev højere: rammerne om rummene må ikke ligge oven i hinanden, og ingen tekst må stå uden for sin ramme."""
    for html in drawings(tmp_path):
        boxes = [tuple(float(x) for x in m) for m in re.findall(r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)" rx="8" class="room"', html)]
        assert boxes and boxes[0][3] >= 74
        x, y, w, ht = boxes[0]
        inside = [float(m[1]) for m in re.findall(r'<text x="([\d.]+)" y="([\d.]+)"', html) if x <= float(m[0]) <= x + w and y <= float(m[1]) <= y + ht]
        assert len(inside) >= 5 and max(inside) <= y + ht - 4

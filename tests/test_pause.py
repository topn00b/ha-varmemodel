"""Hvorfor er varmen off lige nu? Planen siger det selv – og kun det, dens egne tal kan bære."""

from __future__ import annotations

from custom_components.varmemodel.pause import why_off

H = 3600


def plan(*rows: tuple[float, float], **every: float) -> list[dict]:
    """[(elpris, varme)] time for time fra klokken 0."""
    return [{"ts": i * H, "price": p, "heat_kw": q, "blocked": False, **every} for i, (p, q) in enumerate(rows)]


def test_waits_for_the_cheaper_run_and_says_what_it_pays() -> None:
    """Grøn time til 0,61 kr, og natten koster det halve: prisen er den, kørslen betaler – de timer, der varmes mest, vejer mest."""
    hs = plan((0.61, 0), (0.80, 0), (0.32, 1.0), (0.26, 3.0), (0.60, 0))
    assert why_off(hs, 0, {"Rum 1": [21.0, 20.8, 20.6, 20.5, 20.9]}, {"Rum 1": 20.0}) == {"pris": 0.275, "holder": True}


def test_a_dearer_next_run_is_not_waiting_for_the_price() -> None:
    """Opvarmning lige før rød koster mere end nu: så er grunden, at rummene er varme nok – ikke prisen."""
    hs = plan((0.77, 0), (0.82, 2.0), (2.1, 0))
    assert why_off(hs, 0, {"Rum 1": [21.0, 21.2, 20.9]}, {"Rum 1": 20.0}) == {"holder": True}


def test_cheaper_power_that_gives_dearer_heat_is_not_the_reason() -> None:
    """Strømmen er 3 % billigere, men varmepumpen giver en tredjedel mindre varme for den."""
    hs = plan((0.60, 0), (0.58, 2.0))
    hs[0]["cop_ref"], hs[1]["cop_ref"], hs[1]["cop"] = 4.5, 3.0, 3.0
    assert why_off(hs, 0, {}, {}) is None
    hs[1]["cop_ref"] = hs[1]["cop"] = 4.4
    assert why_off(hs, 0, {}, {})["pris"] == 0.58
    # luft-luft: varmen pr. kWh el følger udetemperaturen
    air = plan((0.60, 0), (0.58, 0.4))
    air[0]["ude_faktor"], air[1]["ude_faktor"] = 1.1, 0.9
    assert why_off(air, 0, {}, {}) is None


def test_names_the_room_that_goes_furthest_under() -> None:
    """Rummene holder kun, når de alle gør det – ellers siges det, hvilket der kommer længst under, og hvor koldt det bliver."""
    hs = plan((0.61, 0), (0.30, 2.0), (0.30, 2.0))
    rooms = {"Rum 1": [21.0, 20.4, 20.3], "Rum 2": [20.1, 19.7, 19.8], "Rum 3": [19.9, 19.84, 19.9]}
    floors = {"Rum 1": 20.0, "Rum 2": 20.0, "Rum 3": 20.0}
    assert why_off(hs, 0, rooms, floors) == {"pris": 0.3, "holder": False, "rum": "Rum 2", "temp": 19.7}
    # under det, en føler kan vise, er ikke under
    assert why_off(hs, 0, {"Rum 1": [20.0, 19.96, 20.0]}, {"Rum 1": 20.0})["holder"] is True


def test_judges_the_rooms_until_the_run_is_over() -> None:
    """Gulvet er langsomt: det laveste punkt kommer, efter at varmen er tændt. Det, der sker bagefter, hører ikke til denne pause."""
    hs = plan((0.61, 0), (0.30, 2.0), (0.30, 2.0), (0.90, 0))
    assert why_off(hs, 0, {"Rum 1": [21.0, 20.5, 19.5, 20.5]}, {"Rum 1": 20.0})["holder"] is False
    assert why_off(hs, 0, {"Rum 1": [21.0, 20.5, 20.1, 19.0]}, {"Rum 1": 20.0})["holder"] is True
    # … og er timen skiftet, siden planen blev lagt, tæller den, der er gået, heller ikke
    assert why_off(plan((0.5, 0), (0.61, 0), (0.30, 2.0)), H, {"Rum 1": [19.0, 20.5, 20.4]}, {"Rum 1": 20.0})["holder"] is True


def test_a_guessed_price_is_marked() -> None:
    """Før morgendagens priser kommer, regner planen med dagens. Så er prisen et skøn, og det skal kunne ses."""
    hs = plan((0.61, 0), (0.30, 2.0), (0.28, 2.0))
    hs[2]["est"] = True
    assert why_off(hs, 0, {}, {}) == {"pris": 0.29, "anslået": True}


def test_no_run_ahead() -> None:
    """Ingen varme i hele planen: rummene er varme nok – hvis de er det."""
    hs = plan((0.61, 0), (0.30, 0))
    assert why_off(hs, 0, {"Rum 1": [22.0, 21.8]}, {"Rum 1": 20.0}) == {"holder": True}
    assert why_off(hs, 0, {"Rum 1": [22.0, 19.0]}, {"Rum 1": 20.0})["holder"] is False


def test_nothing_to_explain() -> None:
    """Varmer planen, er timen blokeret, eller er der ingen plan for timen, er der ikke noget at forklare."""
    assert why_off(plan((0.61, 2.0), (0.30, 2.0)), 0, {}, {}) is None
    assert why_off([{**plan((0.61, 0))[0], "blocked": True}], 0, {}, {}) is None
    assert why_off([], 0, {}, {}) is None
    assert why_off(plan((0.61, 0)), 5 * H, {}, {}) is None
    # hverken pris eller rum at sige noget om: så siges der ikke noget
    assert why_off(plan((0.61, 0), (0.61, 1.0)), 0, {}, {}) is None

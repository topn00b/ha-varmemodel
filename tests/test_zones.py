"""Rød, gul og grøn regnet af prisen (0.47.0)."""

from __future__ import annotations

from custom_components.varmemodel.zones import next_change, parse_schedule, schedule_string, zone_at, zone_codes

DAY = 1_800_000_000 // 86400 * 86400


def _day(ts: int) -> str:
    return str((ts - DAY) // 86400)


def test_thirds_of_each_day_and_the_cap() -> None:
    """Døgnets billigste tredjedel grøn, den midterste gul, den dyreste rød – hvert døgn for sig; over loftet altid rød;
    lige priser rangeres i tidsrækkefølge (som skabelonen i Home Assistant gjorde)."""
    prices = {DAY + k * 3600: float(k) for k in range(24)} | {DAY + 86400 + k * 3600: 10.0 + (23 - k) for k in range(24)}
    z = zone_codes(prices, _day)
    assert "".join(z[DAY + k * 3600] for k in range(24)) == "g" * 8 + "y" * 8 + "r" * 8
    assert "".join(z[DAY + 86400 + k * 3600] for k in range(24)) == "r" * 8 + "y" * 8 + "g" * 8
    z = zone_codes(prices, _day, cap=12.0)
    assert z[DAY + 12 * 3600] == "y" and z[DAY + 13 * 3600] == "r" and all(z[DAY + 86400 + k * 3600] == "r" for k in range(12))
    flat = zone_codes({DAY + k * 3600: 1.0 for k in range(6)}, _day)
    assert [flat[DAY + k * 3600] for k in range(6)] == ["g", "g", "y", "y", "r", "r"]


def test_schedule_now_and_next_change() -> None:
    codes = {DAY + k * 3600: c for k, c in enumerate("ggyyrr")}
    s = schedule_string(codes)
    assert s == f"{DAY // 3600}|ggyyrr" and parse_schedule(s) == codes and parse_schedule("x") == {}
    assert zone_at(codes, set(), DAY + 100) == "green" and zone_at(codes, {DAY}, DAY + 100) == "red"
    assert zone_at(codes, set(), DAY + 7 * 3600) is None
    assert next_change(codes, set(), DAY + 100) == (DAY + 2 * 3600, "yellow")
    assert next_change(codes, {DAY + 900}, DAY + 100) == (DAY + 900, "red")

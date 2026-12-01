"""Vagten som skabelon (0.47.0): blueprintet kan læses af Home Assistant, og alle !input peger på et erklæret input."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.blueprint import models, schemas
from homeassistant.util.yaml import load_yaml
from homeassistant.util.yaml.objects import Input

BPS = Path(__file__).parent.parent / "blueprints" / "automation" / "varmemodel"


def _inputs(o):  # noqa: ANN001, ANN202
    if isinstance(o, Input):
        yield o.name
    elif isinstance(o, dict):
        for v in o.values():
            yield from _inputs(v)
    elif isinstance(o, list):
        for v in o:
            yield from _inputs(v)


import pytest


@pytest.mark.parametrize("name", ["guard.yaml", "red_guard.yaml"])
def test_guard_blueprint_is_valid(name: str) -> None:
    data = load_yaml(str(BPS / name))
    bp = models.Blueprint(data, expected_domain="automation", schema=schemas.BLUEPRINT_SCHEMA)
    declared = set(bp.inputs)
    used = set(_inputs({k: v for k, v in data.items() if k != "blueprint"}))
    assert used and used <= declared and declared <= used
    assert bp.metadata["source_url"].endswith(name)
